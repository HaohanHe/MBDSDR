# SPDX-License-Identifier: MIT
"""
MBDSDR AI - 真实串口 GNSS 接入（骨架）
======================================

把真实 GNSS 模块（USB-TTL / USB-CDC，输出 NMEA-0183）接到本软件：

- ``NMEAParser``      : 解析 GGA/RMC/GSA/GSV/VTG/ZDA/GLL/GST/TXT 全语句，兼容多星座
                         talker 前缀 GP/GL/GA/GB/BD/GN（含北斗 BDGGA/GBGSV），
                         GSV 多帧按 talker 聚合，带 NMEA XOR 校验和验证。
- ``SerialGNSSReader``: 后台线程读串口、逐行解析、维护最新 fix；``auto_detect()``
                        扫描 Windows COM* / Linux /dev/ttyUSB*,/dev/ttyACM* 与
                        常见波特率，读到合法 NMEA 即锁定；断线自动热插拔重连。
                        无设备返回 None 不崩溃。
- ``NTRIPClient``     : 连 NTRIP caster（HTTP GET + Basic Auth），把 RTCM3 原始字节
                        通过回调吐出。接口打通即可，不在此解算 RTCM。

红线：无真实定位数据时 ``get_fix()`` 返回 ``source="none"``、坐标为 None，
绝不造假坐标。

本模块依据公开标准独立实现：
- NMEA-0183 standard field layout（GGA/RMC/GSA/GSV/VTG/ZDA 字段顺序）
- talker ID 含义（公开约定）：GP=GPS / GL=GLONASS / GA=Galileo / GB=BeiDou / GN=组合
- NTRIP client：HTTP GET mountpoint + Basic Auth，收到 200 后持续转发 RTCM3 字节流

direwolf / RTKLIB 仅作为技术参考与致谢，本模块未包含其源代码。
"""

from __future__ import annotations

import os
import logging
import threading
import time
import socket
import base64
import math
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Callable, List, Tuple

logger = logging.getLogger(__name__)

try:
    import serial  # pyserial 3.5+
    from serial.tools import list_ports
    _SERIAL_AVAILABLE = True
except Exception as e:  # pragma: no cover - 无 pyserial 时退化，不影响 import
    serial = None  # type: ignore
    list_ports = None  # type: ignore
    _SERIAL_AVAILABLE = False
    logger.debug("pyserial 不可用，GNSS 串口功能降级（模块仍可导入）: %s", e)


# 常见 GNSS 波特率（来源：NMEA-0183 / 各模块默认波特率表）。
# ATGM336H / UBlox NEO-M8N 默认 9600，故 9600 排首位；RTK 模块常配 38400/115200。
DEFAULT_BAUDRATES = [9600, 38400, 115200, 57600, 4800]

# auto_detect 探测窗口参数：
# - 每个 端口×波特率 组合至少读 _AUTODETECT_PORT_WINDOW 秒（GNSS 模块上电 / CH340 枚举有延迟）
# - 窗口内累计收到至少 _AUTODETECT_MIN_NMEA 条“$ 开头且校验和正确”的语句才算命中
# - 所有组合扫描总时长硬上限 _AUTODETECT_TOTAL_BUDGET 秒，避免 UI 启动卡死
_AUTODETECT_PORT_WINDOW = 1.5
_AUTODETECT_MIN_NMEA = 3
_AUTODETECT_TOTAL_BUDGET = 15.0
_AUTODETECT_READ_CHUNK = 0.2  # 单次 readline 阻塞上限（秒），便于在窗口内循环计数

# GSV 多帧聚合：同一 talker 的一帧序列若超过 _GSV_AGG_TIMEOUT 秒未收齐最后一帧，
# 丢弃不完整缓冲，避免天空图把半截帧当成完整卫星列表而闪烁。
_GSV_AGG_TIMEOUT = 2.0

# fix / 天空图统一使用 10s 新鲜度；各类观测另有独立时间戳，不能被 GSV/GSA 续命。
_NMEA_MAX_AGE = 10.0

# 多星座 talker 前缀（公开约定；BD=北斗部分厂商私有前缀）
TALKER_IDS = ("GP", "GL", "GA", "GB", "BD", "GN")

# NMEA 语句类型（去掉 2 位 talker 后的 3 字母类型）
KNOWN_SENTENCE_TYPES = ("GGA", "RMC", "GSA", "GSV", "VTG", "ZDA",
                        "GLL", "GST", "TXT")

# GPTXT 里的天线状态词（大小写/多余空格由 _parse_antenna_status 归一）。
# 只认这三种明确状态，其余文本一律 unknown——不拿“没有告警”冒充“天线正常”。
_ANTENNA_STATUS_TOKENS = (
    ("ANTENNA OPEN", "open"),
    ("ANTENNA SHORT", "short"),
    ("ANTENNA OK", "ok"),
)

# antenna_text 只保留原文前 80 字：够定位问题，又不把整段厂商文本塞进快照。
_ANTENNA_TEXT_LIMIT = 80

# auto_detect 优先探测的 GNSS 关键字（出现在 description/manufacturer 中即优先）
_GNSS_KEYWORDS = (
    "gps", "gnss", "u-blox", "ublox", "neo-m", "neo-6", "neo-7", "neo-8",
    "m8n", "m8t", "m8g", "max-m", "lea-", "atgm", "quectel", "lc29",
    "ag3335", "ag3325", "mt333", "sirf", "simcom", "l76", "cam-m8",
)

# 常见 USB-TTL 芯片关键字（仅用于端口识别信息展示，不影响解析）
_USB_TTL_CHIPS = ("ch340", "ch341", "cp2102", "cp210", "ft232", "ft231x",
                  "pl2303", "pl230", "ch9102")


# ============================================================
# NMEA 解析
# ============================================================

def nmea_checksum(body: str) -> int:
    """计算 NMEA 校验和：'$' 与 '*' 之间所有字符逐字节 XOR。

    （依据 NMEA-0183 standard 的 XOR 校验和算法）
    """
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return cs & 0xFF


def _utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """tz-aware UTC datetime → ISO-8601 串；None 原样返回 None。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _rmc_utc_datetime(utc_time: str, date_str: str) -> Optional[datetime]:
    """RMC 的 hhmmss.ss + ddmmyy → UTC datetime。

    直接复用 :mod:`mbdsdr_ai.gnss_timestamps` 的合并规则（含 yy 世纪归并、
    字段合法性校验），不另造一套解析；任一字段缺失/非法返回 None
    （绝不拿接收时刻或当天日期冒充）。
    """
    try:
        from .gnss_timestamps import combine_nmea_time_date
    except ImportError:  # pragma: no cover - 包外直接运行时降级
        from gnss_timestamps import combine_nmea_time_date  # type: ignore
    return combine_nmea_time_date(utc_time or "", date_str or "")


def _parse_antenna_status(text: str) -> str:
    """从 GPTXT 文本提取天线状态：``open``/``short``/``ok``/``unknown``。

    容错：大小写不敏感、连续空白/制表符按单个空格归一。同一文本出现多个
    状态词时取最先出现的一个；找不到返回 ``unknown``（不编造“正常”）。
    """
    norm = " ".join(str(text or "").upper().split())
    best: Optional[Tuple[int, str]] = None
    for token, status in _ANTENNA_STATUS_TOKENS:
        idx = norm.find(token)
        if idx < 0:
            continue
        if best is None or idx < best[0]:
            best = (idx, status)
    return best[1] if best is not None else "unknown"


def _ddmm_to_deg(value: str, hemi: str, is_latitude: bool) -> Optional[float]:
    """NMEA 角度 ddmm.mmmm（纬度）/ dddmm.mmmm（经度）→ 十进制度。

    南纬 S / 西经 W 取负。空字段返回 None。
    """
    if not value:
        return None
    try:
        if is_latitude:
            deg = int(value[0:2])
            minute = float(value[2:])
        else:
            deg = int(value[0:3])
            minute = float(value[3:])
    except (ValueError, IndexError):
        return None
    deg = deg + minute / 60.0
    if hemi == "S" or hemi == "W":
        deg = -deg
    return deg


class NMEAParser:
    """解析单行 NMEA-0183 语句，成功返回 dict，失败返回 None。

    每条语句 dict 至少包含 ``talker``、``sentence``（如 'GGA'）；
    具体字段见各 parse_* 实现。

    GSV 多帧聚合：内部按 ``(talker, total_messages)`` 缓冲各帧，收到最后一帧时合并返回
    完整 sats 列表（dict 带 ``aggregated=True``）；中间帧返回 None。
    若某 talker 的一帧序列超过 ``_GSV_AGG_TIMEOUT`` 秒仍未收齐最后一帧，
    丢弃不完整缓冲（避免返回半截卫星列表导致天空图闪烁）。
    """

    def __init__(self):
        # GSV 多帧缓冲：key = (talker, total_messages)，value =
        #   {"frames": [已收到的 frame dict, ...], "ts": 收到首帧的 monotonic 时间}
        self._gsv_buf: Dict[Tuple[str, int], Dict[str, Any]] = {}

    def _gsv_sweep_stale(self, now: Optional[float] = None) -> None:
        """丢弃超过 _GSV_AGG_TIMEOUT 仍未收齐的 GSV 缓冲（防半截帧残留）。"""
        now = time.time() if now is None else now
        stale = [k for k, v in self._gsv_buf.items()
                 if now - v.get("ts", now) > _GSV_AGG_TIMEOUT]
        for k in stale:
            self._gsv_buf.pop(k, None)

    def parse(self, line: str) -> Optional[Dict[str, Any]]:
        line = (line or "").strip()
        if not line.startswith("$"):
            return None

        # 校验和：$...*HH
        if "*" not in line:
            return None
        body, checksum_hex = line[1:].split("*", 1)
        checksum_hex = checksum_hex.strip()
        try:
            expected = int(checksum_hex, 16)
        except ValueError:
            return None
        if nmea_checksum(body) != expected:
            return None

        fields = body.split(",")
        head = fields[0]  # e.g. GNGGA / GPGGA / BDGGA
        if len(head) < 5:
            return None

        talker = head[0:2]
        stype = head[2:5]
        if talker not in TALKER_IDS:
            return None

        try:
            if stype == "GGA":
                return self._parse_gga(talker, fields)
            if stype == "RMC":
                return self._parse_rmc(talker, fields)
            if stype == "GSA":
                return self._parse_gsa(talker, fields)
            if stype == "GSV":
                return self._parse_gsv(talker, fields)
            if stype == "VTG":
                return self._parse_vtg(talker, fields)
            if stype == "ZDA":
                return self._parse_zda(talker, fields)
            if stype == "GLL":
                return self._parse_gll(talker, fields)
            if stype == "GST":
                return self._parse_gst(talker, fields)
            if stype == "TXT":
                return self._parse_txt(talker, fields)
        except (ValueError, IndexError):
            return None
        return None

    # ---- GGA: 定位数据（经纬度/高度/卫星数/HDOP） ----
    # $GNGGA,hhmmss.ss,llll.ll,a,yyyyy.yy,a,q,nn,hdop,alt,M,geoid,M,,*CC
    def _parse_gga(self, talker: str, f: List[str]) -> Dict[str, Any]:
        def _f(i: int) -> Optional[float]:
            try:
                return float(f[i]) if f[i] != "" else None
            except (ValueError, IndexError):
                return None

        return {
            "talker": talker, "sentence": "GGA",
            "utc_time": f[1] if len(f) > 1 else "",
            "latitude": _ddmm_to_deg(f[2], f[3], True) if len(f) > 3 else None,
            "longitude": _ddmm_to_deg(f[4], f[5], False) if len(f) > 5 else None,
            "fix_quality": int(f[6]) if len(f) > 6 and f[6].isdigit() else 0,  # 0=无,1=GPS,2=DGPS,4=RTK固定,5=RTK浮动
            "satellites": int(f[7]) if len(f) > 7 and f[7].isdigit() else 0,
            "hdop": _f(8),
            "altitude_m": _f(9),
        }

    # ---- RMC: 推荐最小定位（时间/日期/速度/航向/状态） ----
    # $GNRMC,hhmmss.ss,A,llll.ll,a,yyyyy.yy,a,knots,course,ddmmyy,,,a*CC
    def _parse_rmc(self, talker: str, f: List[str]) -> Dict[str, Any]:
        def _f(i: int) -> Optional[float]:
            try:
                return float(f[i]) if f[i] != "" else None
            except (ValueError, IndexError):
                return None

        status = f[2] if len(f) > 2 else "V"
        valid = status == "A"
        # status=V 明确表示"导航数据不可信"。不少模块在 V 状态仍把**上一次**
        # 的经纬度填进字段（字段非空但定位已丢）；解析层必须掐掉，否则下游
        # 会把旧站址当当前站址，整张星图/过境预测按错位置算。
        lat = _ddmm_to_deg(f[3], f[4], True) if valid and len(f) > 4 else None
        lon = _ddmm_to_deg(f[5], f[6], False) if valid and len(f) > 6 else None
        knots = _f(7)
        return {
            "talker": talker, "sentence": "RMC",
            "utc_time": f[1] if len(f) > 1 else "",
            "status": status,                 # A=有效 V=无效
            "valid": valid,
            "latitude": lat,
            "longitude": lon,
            "speed_knots": knots,
            # 空字段不是 0 节：缺值必须留 None，不许把"不知道"显示成静止。
            "speed_kmh": None if knots is None else knots * 1.852,
            "course_deg": _f(8),
            "date": f[9] if len(f) > 9 else "",
        }

    # ---- GSA: 精度因子 + 参与定位的卫星号/定位模式 ----
    # $GNGSA,A,1,nn,nn,...,1.0,1.0,1.0*CC  (mode1 M/A, mode2 1=no/2=2D/3=3D)
    def _parse_gsa(self, talker: str, f: List[str]) -> Dict[str, Any]:
        sat_ids = [x for x in f[3:15] if x.strip() != ""]
        mode2 = int(f[2]) if len(f) > 2 and f[2].isdigit() else 1
        return {
            "talker": talker, "sentence": "GSA",
            "mode": f[1] if len(f) > 1 else "",       # M=手动 A=自动
            "fix_type": mode2,                          # 1=无 2=2D 3=3D
            "satellites_used": [int(x) for x in sat_ids if x.isdigit()],
            "pdop": float(f[15]) if len(f) > 15 and f[15] else None,
            "hdop": float(f[16]) if len(f) > 16 and f[16] else None,
            "vdop": float(f[17]) if len(f) > 17 and f[17] else None,
        }

    # ---- GSV: 可见卫星（可能多帧，按 talker+总帧数 聚合） ----
    # $xxGSV,total_messages,message_number,satellites_in_view,sv,elev,az,snr,...*CC
    # 每个星座（GP=GPS / GB|BD=北斗 / GL=GLONASS / GA=Galileo）独立发多帧 GSV。
    # 聚合 key = (talker, total_messages)：
    #   - message_number==1            → 该 talker 新序列开始，清空旧缓冲；
    #   - message_number<total          → 追加进缓冲，暂不返回（中间帧）；
    #   - message_number==total         → 收齐，合并全部缓冲帧后返回完整 sats。
    # 若一帧序列超过 _GSV_AGG_TIMEOUT 秒未收齐，sweep 丢弃半截缓冲，绝不返回部分帧。
    # 北斗 GBGSV 卫星 PRN 可能 >32，按整数正常解析。
    def _parse_gsv(self, talker: str, f: List[str]) -> Optional[Dict[str, Any]]:
        sats = []
        # 每 4 字段一组：id, elev, az, snr
        i = 4
        while i + 3 < len(f):
            sid, elev, az, snr = f[i], f[i + 1], f[i + 2], f[i + 3]
            if sid:
                sats.append({
                    "id": int(sid) if sid.lstrip("-").isdigit() else sid,
                    "elevation": float(elev) if elev else None,
                    "azimuth": float(az) if az else None,
                    "snr_db": float(snr) if snr else None,
                })
            i += 4
        total = int(f[1]) if len(f) > 1 and f[1].isdigit() else 0
        num = int(f[2]) if len(f) > 2 and f[2].isdigit() else 0
        frame = {
            "talker": talker, "sentence": "GSV",
            "total_messages": total,
            "message_number": num,
            "satellites_in_view": int(f[3]) if len(f) > 3 and f[3].isdigit() else 0,
            "sats": sats,
            "aggregated": False,
        }
        # 先清扫过期的半截缓冲（可能某 talker 掉帧后再也收不到末帧）
        self._gsv_sweep_stale()
        # 单帧（total<=1）直接返回，不进聚合缓冲
        if total <= 1:
            return frame
        # 多帧：按 (talker, total) 分组缓冲
        key: Tuple[str, int] = (talker, total)
        now = time.time()
        if num <= 1:
            # 新一帧序列开始：重置该 talker 该总帧数的缓冲（防上轮丢帧脏数据）
            self._gsv_buf[key] = {"frames": [frame], "ts": now}
        else:
            entry = self._gsv_buf.get(key)
            if entry is None:
                # 错过了第 1 帧（例如读取中途启动）：以当前帧为新起点继续收，
                # 收齐末帧后合并手上已有帧，不空返也不报错。
                entry = {"frames": [], "ts": now}
                self._gsv_buf[key] = entry
            entry["frames"].append(frame)
        if num >= total:
            # 收到最后一帧：合并该 talker 缓冲的全部帧为完整 sats 列表
            all_sats: List[Dict[str, Any]] = []
            buffered = self._gsv_buf.pop(key, {"frames": [frame]})["frames"]
            for fr in buffered:
                all_sats.extend(fr.get("sats", []))
            agg = dict(frame)
            agg["sats"] = all_sats
            agg["aggregated"] = True
            agg["message_number"] = num
            agg["total_messages"] = total
            return agg
        # 中间帧：数据未齐，暂不返回
        return None

    # ---- GLL: 地理坐标（经纬度 + UTC 时间 + 状态） ----
    # $GNGLL,llll.ll,a,yyyyy.yy,a,hhmmss.ss,a[,m]*CC
    def _parse_gll(self, talker: str, f: List[str]) -> Dict[str, Any]:
        status = f[6] if len(f) > 6 else "V"
        return {
            "talker": talker, "sentence": "GLL",
            "latitude": _ddmm_to_deg(f[1], f[2], True) if len(f) > 2 else None,
            "longitude": _ddmm_to_deg(f[3], f[4], False) if len(f) > 4 else None,
            "utc_time": f[5] if len(f) > 5 else "",
            "valid": status == "A",
            "status": status,
        }

    # ---- GST: GNSS 伪距噪声统计（误差椭圆/各轴标准差） ----
    # $GNGST,hhmmss.ss,rms,major,minor,orient,lat_sig,lon_sig,alt_sig*CC
    # 空字段一律 None。
    def _parse_gst(self, talker: str, f: List[str]) -> Dict[str, Any]:
        def _f(i: int) -> Optional[float]:
            try:
                return float(f[i]) if len(f) > i and f[i] != "" else None
            except ValueError:
                return None
        return {
            "talker": talker, "sentence": "GST",
            "utc_time": f[1] if len(f) > 1 else "",
            "rms_std": _f(2),
            "major_sigma": _f(3),
            "minor_sigma": _f(4),
            "orient": _f(5),
            "lat_sigma": _f(6),
            "lon_sigma": _f(7),
            "alt_sigma": _f(8),
        }

    # ---- TXT: u-blox/厂商文本语句（BDTXT 等），不崩溃即可 ----
    # $--TXT,...任意逗号分隔文本...*CC
    def _parse_txt(self, talker: str, f: List[str]) -> Dict[str, Any]:
        # 把 f[1:] 全部拼成文本（TXT 载荷本身可能含逗号）
        text = (",".join(f[1:]) if len(f) > 1 else "").strip()
        rec: Dict[str, Any] = {
            "talker": talker, "sentence": "TXT",
            "text": text,
        }
        status = _parse_antenna_status(text)
        if status != "unknown":
            # 只在确实出现状态词时才带字段：普通厂商文本不冒充天线状态。
            rec["antenna"] = status
            rec["antenna_text"] = text[:_ANTENNA_TEXT_LIMIT]
        return rec

    # ---- VTG: 航迹角 + 地面速度 ----
    # $GNVTG,c,T,m,M,k,K,N*CC
    def _parse_vtg(self, talker: str, f: List[str]) -> Dict[str, Any]:
        def _f(i: int) -> Optional[float]:
            try:
                return float(f[i]) if f[i] != "" else None
            except (ValueError, IndexError):
                return None
        # VTG 标准：$--VTG,course_T,T,course_M,M,speed_knots,N,speed_kmh,K
        # body 已去掉 '$'，fields[0]=GNVTG，故 course=f[1], knots=f[5], kmh=f[7]
        return {
            "talker": talker, "sentence": "VTG",
            "course_deg": _f(1),
            "speed_kmh": _f(7),
            "speed_knots": _f(5),
        }

    # ---- ZDA: 日期/时间（含闰秒，高精度授时用） ----
    # $GNZDA,hhmmss.ss,dd,mm,yyyy,ltzh,ltzs*CC
    def _parse_zda(self, talker: str, f: List[str]) -> Dict[str, Any]:
        dt = None
        try:
            if len(f) > 4 and f[1] and f[2] and f[3] and f[4]:
                hh = int(f[1][0:2]); mm = int(f[1][2:4]); ss = int(float(f[1][4:]))
                dt = datetime(int(f[4]), int(f[3]), int(f[2]),
                              hh, mm, ss, tzinfo=timezone.utc)
        except (ValueError, IndexError):
            dt = None
        return {
            "talker": talker, "sentence": "ZDA",
            "datetime_utc": dt,
            "raw_time": f[1] if len(f) > 1 else "",
        }


# ============================================================
# 串口读取
# ============================================================

#: 会**自愈**的失败原因前缀：链路一恢复就必须清掉，否则面板会一直挂着
#: 上一段会话的「重连失败/串口静默」。只清本类自己造的两类；`start()` 的
#: 打开失败（PermissionError 等）由 start() 自己重置，不在这里顺手抹掉。
_TRANSIENT_ERROR_PREFIXES = ("串口 ", "重连 ")


class SerialGNSSReader:
    """后台线程读串口 NMEA，维护最新 fix 状态。

    用法::

        r = SerialGNSSReader()
        info = r.auto_detect()          # 找不到返回 None
        if info: r.start(info["port"], info["baudrate"])
        fix = r.get_fix()               # 无数据 source="none"
        r.stop()
    """

    def __init__(self, parser: Optional[NMEAParser] = None):
        self.parser = parser or NMEAParser()
        self._ser = None  # type: ignore
        self._thread: Optional[threading.Thread] = None
        self._lifecycle_lock = threading.Lock()
        self._running = threading.Event()
        self._stop_requested = threading.Event()
        self._lock = threading.Lock()
        self._port: Optional[str] = None
        self._baudrate: Optional[int] = None
        # 端口是否由 auto_detect 选出的：拔插导致系统改号（COM5→COM7）时，
        # 重连应重新自动探测；用户显式指定的端口永远不被自动探测覆盖。
        self._port_autodetected = False
        # 最近一次 start() 打开失败的原因（类型: 消息）。诊断脚本据此把
        # 「被占用 PermissionError 13」与「本机没有该口」区分开，而不是统一
        # 报成一句无信息量的 False。
        self.last_error: Optional[str] = None
        # 停止是硬件生命周期操作：读线程超时或 close 失败都必须显式暴露，
        # 不能让调用方把“已请求停止”误当成“串口已释放”。
        self.last_stop_error: Optional[str] = None
        self._close_error: Optional[str] = None
        self._close_retry: List[Any] = []
        # 行缓冲：批量读进来的原始字节先攒着，再按 \n 切行（见 _read_loop）
        self._buf = b""
        # 累计收到的**原始字节数**（自对象创建起，跨重连不清零）。
        # 只给诊断用：它把「一个字节都没来」（选错口/没上电）与「字节来了但
        # 没有一条合法 NMEA」（波特率不符/不是 NMEA 设备）分成两种结论——
        # 这两类故障用户要做的事完全不同。不参与任何定位/授时判定。
        self.rx_bytes = 0
        # 热插拔状态
        self._connected = False          # 串口真正打开且近期有数据
        self._data_timeout = 5.0         # 连续无数据超过此秒数视为断线
        self._reconnect_interval = 2.0   # 重连尝试间隔（秒）
        # 最新融合状态
        self._fix: Dict[str, Any] = self._empty_fix()
        # 各类观测的独立墙钟新鲜度。_fix["timestamp"] 只表示“最近有合法 NMEA”，
        # 供连接/天空图使用；GGA、RMC、UTC 必须各自过期，不能被 GSV/GSA 续命。
        self._gga_time: Optional[float] = None
        # GSA 的定位维度（1/2/3）有自己的一份观测时刻：GSA 停止更新后
        # 维度必须跟着失鲜，不能拿十秒前的「3D」给当前的 2D 解背书。
        self._gsa_time: Optional[float] = None
        # GSV/GSA 按 talker 各自记墙钟：GGA/RMC 等其他语句继续到达时，
        # 停发的某星座星图/用星标记也必须跟着过期，不能被别的语句续命。
        self._gsv_times: Dict[str, float] = {}
        self._gsa_times: Dict[str, float] = {}
        self._rmc_time: Optional[float] = None
        self._motion_time: Optional[float] = None
        self._rmc_utc_time: Optional[float] = None
        self._zda_utc_time: Optional[float] = None
        # 完整 UTC 缓存：ZDA 与 RMC 各存一份，融合时 ZDA 优先；断线重连清空，
        # 避免上一段会话的旧日期继续冒充当前 UTC。
        self._zda_dt: Optional[datetime] = None
        self._rmc_dt: Optional[datetime] = None
        # 最近一条**原始** RMC 语句（不含 CR/LF）。
        #
        # 为什么保留原文：新时空面板的授时状态要判断"这条 RMC 有效吗"，
        # 而有效性（A/V 标志位）在解析成 fix 之后就丢了——fix 里只剩
        # "有没有经纬度"。不保留原文就只剩两条路：让面板去猜（伪造），
        # 或者让面板永远显示"未同步"（现在的 bug）。
        # 所以这里存原文，让面板用**真语句**判断，而不是用一堆已解析字段
        # 拼一条假 NMEA 出来。
        self._last_rmc: Optional[str] = None
        # 最新 GSV/GSA 缓存：供天空图绘制真实卫星天空图
        # _latest_gsv: talker -> 最近一次聚合完成的 GSV frame（sats 完整列表）
        self._latest_gsv: Dict[str, Dict[str, Any]] = {}
        # _latest_gsa: talker -> 该星座最新 GSA 数据
        #   GP=GPS / BD|GB=北斗 / GL=GLONASS / GA=Galileo 分别独立存储，互不覆盖。
        #   get_gsa() 返回该 dict，并在顶层合并所有星座的 used PRN 供天空图高亮。
        self._latest_gsa: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _empty_fix() -> Dict[str, Any]:
        return {
            "source": "none",
            "latitude": None, "longitude": None, "altitude_m": None,
            "satellites": None, "hdop": None,
            # GSA 的 mode2（1=无 / 2=2D / 3=3D）；没收到 GSA 时为 None。
            # 2D 解只有平面约束，GGA 里的高度不是解算高程——不把它写出来，
            # 用户就会把「接收机猜的高度」当成当前高程。
            "fix_type": None,
            "speed_kmh": None, "course_deg": None,
            "utc_time": None, "fix_quality": 0,
            # 完整 UTC（ZDA 优先，其次 RMC 日期+时间）；只有 hhmmss 时为 None。
            "utc_datetime": None, "date": None,
            "gst": None,
            # 天线状态：只有 GPTXT 明确报出 OPEN/SHORT/OK 才有值，
            # 否则 unknown（不拿“没收到告警”冒充“天线正常”）。
            "antenna": "unknown", "antenna_text": None,
            "timestamp": None,
        }

    @staticmethod
    def _discover_by_id_ports() -> List[Dict[str, Any]]:
        """补充扫描 Linux ``/dev/serial/by-id/``（按 USB 序列号的稳定设备标识）。

        CH340/CP2102 等 USB-TTL 在此目录下有符号链接，比 ``/dev/ttyUSBx`` 更稳定
        （插拔后 ttyUSBx 编号可能漂移，by-id 名不变）。目录不存在/无权限时返回 []。
        """
        out: List[Dict[str, Any]] = []
        base = "/dev/serial/by-id"
        try:
            for name in os.listdir(base):
                path = os.path.join(base, name)
                if os.path.exists(path):
                    out.append({
                        "device": path,
                        "description": "usb-serial by-id",
                        "manufacturer": "",
                        "hwid": name,
                        "usb_ttl_chip": None,
                    })
        except OSError:
            pass
        return out

    @staticmethod
    def list_candidate_ports() -> List[Dict[str, Any]]:
        """枚举候选串口，返回带描述信息的字典列表。

        每项 ::

            {"device": "/dev/ttyUSB0",
             "description": "USB-SERIAL CH340",
             "manufacturer": "QinHeng",
             "hwid": "USB VID:PID=1A86:7523 ..."}

        自动识别 CH340/CP2102/FT232/PL2303 等常见 USB-TTL 芯片（description
        或 manufacturer 命中关键字即视为已知芯片）。同时合并 ``/dev/serial/by-id``
        下的稳定符号链接（按 realpath 去重，避免重复探测同一物理口）。
        无 pyserial 返回 []。
        """
        ports: List[Dict[str, Any]] = []
        seen_realpaths: set = set()
        if _SERIAL_AVAILABLE and list_ports is not None:
            try:
                for p in list_ports.comports():
                    desc = (p.description or "")
                    mfr = (p.manufacturer or "")
                    rp = os.path.realpath(p.device)
                    seen_realpaths.add(rp)
                    ports.append({
                        "device": p.device,
                        "description": desc,
                        "manufacturer": mfr,
                        "hwid": (p.hwid or ""),
                        "usb_ttl_chip": next(
                            (chip for chip in _USB_TTL_CHIPS
                             if chip in (desc + " " + mfr).lower()),
                            None),
                    })
            except Exception as e:
                # 枚举失败按「没有候选口」处理，但必须留痕：
                # 否则「本机确实没有 GNSS」与「枚举接口坏了」不可区分。
                logger.debug("枚举串口设备失败，候选列表可能不完整: %s", e)
        # 追加 /dev/serial/by-id 符号链接（realpath 去重）
        for info in SerialGNSSReader._discover_by_id_ports():
            if os.path.realpath(info["device"]) in seen_realpaths:
                continue
            seen_realpaths.add(os.path.realpath(info["device"]))
            ports.append(info)
        return ports

    @staticmethod
    def list_candidate_port_devices() -> List[str]:
        """向后兼容：仅返回设备名（如 '/dev/ttyUSB0'）字符串列表。"""
        return [p["device"] for p in SerialGNSSReader.list_candidate_ports()]

    @staticmethod
    def _is_gnss_port(info: Dict[str, Any]) -> bool:
        desc = (info.get("description", "") + " " + info.get("manufacturer", "")).lower()
        return any(k in desc for k in _GNSS_KEYWORDS)

    @classmethod
    def auto_detect(cls, baudrates: Optional[List[int]] = None,
                    read_timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """扫描所有候选串口 × 波特率，读到足够合法 NMEA 即锁定。

        - 每个 端口×波特率 组合读取窗口至少 ``_AUTODETECT_PORT_WINDOW``（1.5s）：
          GNSS 模块上电、CH340 枚举后才开始吐 NMEA，窗口太短会漏检。
        - 命中判据：窗口内累计收到至少 ``_AUTODETECT_MIN_NMEA``（3）条
          “``$`` 开头且校验和正确”的 NMEA 语句——单条可能是上电残留/乱码误判。
        - 所有组合扫描总时长硬上限 ``_AUTODETECT_TOTAL_BUDGET``（15s），
          到点立即放弃，避免 UI 启动卡死。
        - 优先探测 description/manufacturer 命中 GNSS 关键字的端口。

        返回 {"port":..., "baudrate":...}；无设备/无合法 NMEA 返回 None，
        不阻塞、不抛异常、不返回假数据。
        """
        if not _SERIAL_AVAILABLE:
            return None
        baudrates = baudrates or list(DEFAULT_BAUDRATES)
        window = float(read_timeout) if read_timeout else _AUTODETECT_PORT_WINDOW
        if window < _AUTODETECT_PORT_WINDOW:
            window = _AUTODETECT_PORT_WINDOW  # 探测窗口下限 1.5s
        infos = cls.list_candidate_ports()
        if not infos:
            return None
        # GNSS 相关端口排前面（sort 稳定，保持其余顺序）
        infos.sort(key=lambda info: 0 if cls._is_gnss_port(info) else 1)
        parser = NMEAParser()
        budget_deadline = time.time() + _AUTODETECT_TOTAL_BUDGET
        for info in infos:
            if time.time() >= budget_deadline:
                break
            port = info["device"]
            for baud in baudrates:
                if time.time() >= budget_deadline:
                    break
                ser = None
                try:
                    # 单次 readline 阻塞短一点，便于在窗口内循环累计合法语句数
                    ser = serial.Serial(port, baud, timeout=_AUTODETECT_READ_CHUNK)
                    win_deadline = time.time() + window
                    valid = 0
                    while time.time() < win_deadline:
                        raw = ser.readline()
                        if not raw:
                            continue  # 本 chunk 超时，继续等到窗口结束
                        try:
                            line = raw.decode("ascii", errors="ignore")
                        except Exception as e:
                            logger.debug("探测期 NMEA 行解码失败，跳过该行: %s", e)
                            continue
                        if line.startswith("$") and parser.parse(line) is not None:
                            valid += 1
                            if valid >= _AUTODETECT_MIN_NMEA:
                                return {"port": port, "baudrate": baud}
                except Exception as e:
                    # 端口被占用/无权限/非 GNSS：试下一个，但原因要留痕，
                    # 否则「全部探测失败」与「本机没有 GNSS」不可区分。
                    logger.debug("探测 %s@%s 失败：%s: %s",
                                 port, baud, type(e).__name__, e)
                finally:
                    if ser is not None:
                        try:
                            ser.close()
                        except Exception as e:
                            logger.debug("探测结束后关闭 %s 失败: %s", port, e)
        return None

    def _open_serial(self, port: str, baudrate: int):
        """打开串口（抽出成方法便于自测时 mock 重连状态机）。"""
        return serial.Serial(port, baudrate, timeout=1.0)

    def start(self, port: Optional[str] = None, baudrate: Optional[int] = None):
        """打开串口并启动后台读取线程。

        - ``port`` 为 None / 空串：先 ``auto_detect()`` 扫描所有候选口×波特率；
        - ``port`` 指定（如 Windows "COM10"）：直接打开该口；``baudrate`` 缺省用 9600。
        打开失败（占用/无权限/不存在）返回 False，不抛异常。
        """
        with self._lifecycle_lock:
            # A previous loop may still be in read()/finally after stop() timed
            # out. It must be fully dead before a replacement serial exists.
            self._running.clear()
            if not self._close_ser():
                self.last_error = (self._close_error
                                   or "previous GNSS serial did not close")
                return False
            if self._thread is not None and not self._join_thread(self._thread):
                self.last_error = "previous GNSS read thread is still stopping"
                return False
            # 空串 / 纯空格视为未指定 → auto_detect
            autodetected = False
            if isinstance(port, str) and port.strip() == "":
                port = None
            if port is None:
                info = self.auto_detect()
                if info is None:
                    self.last_error = "自动探测未找到任何可用串口"
                    return False
                port, baudrate = info["port"], info["baudrate"]
                autodetected = True
            elif baudrate is None:
                # 用户指定了串口号但没给波特率：CH340 GNSS 模块默认 9600
                baudrate = 9600
            self.last_error = None
            try:
                self._ser = self._open_serial(port, baudrate)
            except Exception as exc:
                self._ser = None
                self.last_error = f"{type(exc).__name__}: {exc}"
                return False
            keep_auto = (port == self._port and self._port_autodetected)
            self._port, self._baudrate = port, baudrate
            self._port_autodetected = autodetected or keep_auto
            self._connected = True
            self._stop_requested.clear()
            self._running.set()
            self._thread = threading.Thread(target=self._read_loop, daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        """请求停止并限时等待；返回 False 表示硬件关闭尚未确认。

        兼容旧调用方：返回值可忽略。但 Monitor/关窗路径必须消费该结果，
        不能把超时或 ``close()`` 异常当作已释放。
        """
        with self._lifecycle_lock:
            self._running.clear()
            self._stop_requested.set()
            # Detach/close first so a blocked read can wake, then give the loop
            # a bounded chance to finish its finally block.
            self._close_ser()
            thread_pending = False
            if self._thread is not None:
                thread_pending = not self._join_thread(self._thread)
            with self._lock:
                close_error = self._close_error
                close_pending = bool(self._close_retry)
            errors = []
            if thread_pending:
                errors.append("GNSS read thread is still stopping")
            if close_pending or close_error:
                errors.append(close_error or "GNSS serial close is unconfirmed")
            self.last_stop_error = "; ".join(errors) or None
            return self.last_stop_error is None

    def _join_thread(self, thread: threading.Thread) -> bool:
        """Join one loop briefly; drop its reference only after it is dead."""
        if thread is threading.current_thread():
            return False
        thread.join(timeout=1.5)
        if thread.is_alive():
            return False
        if self._thread is thread:
            self._thread = None
        return True

    def is_connected(self) -> bool:
        """返回串口是否真正打开且在读数据（后台线程维护状态）。"""
        return self._running.is_set() and self._connected

    def _clear_transient_error(self) -> None:
        """链路恢复（又读到数据）后清掉会自愈的原因，不让旧话术常驻面板。"""
        err = self.last_error
        if err and err.startswith(_TRANSIENT_ERROR_PREFIXES):
            self.last_error = None

    @property
    def port(self) -> Optional[str]:
        """**实际打开**的串口名（自动探测时是探测结果，不是调用方传的 None）。

        UI 要显示"连到哪个口"，不能显示"自动识别"——那是过程不是事实。
        """
        return self._port

    @property
    def baudrate(self) -> Optional[int]:
        """实际生效的波特率（自动探测时是探测命中值）。"""
        return self._baudrate

    def _close_ser(self) -> bool:
        """Detach/reset the session and close every known handle.

        Close failures remain queued for a later stop/start retry and are
        reported to lifecycle callers. Closing outside ``_lock`` lets a blocked
        driver wake the reader without deadlocking state publication.
        """
        with self._lock:
            handles = self._close_retry
            self._close_retry = []
            ser = self._ser
            if ser is not None:
                handles.append(ser)
            self._ser = None
            self._connected = False
            self._buf = b""
            self._fix = self._empty_fix()
            self._gga_time = None
            self._gsa_time = None
            self._gsv_times.clear()
            self._gsa_times.clear()
            self._rmc_time = None
            self._motion_time = None
            self._rmc_utc_time = None
            self._zda_utc_time = None
            self._zda_dt = None
            self._rmc_dt = None
            self._last_rmc = None
            self._latest_gsv.clear()
            self._latest_gsa.clear()
            # A partially aggregated GSV sequence belongs to the old session too.
            gsv_buf = getattr(self.parser, "_gsv_buf", None)
            if gsv_buf is not None:
                gsv_buf.clear()
        # Close only detached handles: delayed cleanup must never close or
        # erase a replacement serial installed after the lock was released.
        failed = []
        errors = []
        for handle in handles:
            try:
                handle.close()
            except Exception as exc:  # noqa: BLE001 - failure is returned below
                failed.append(handle)
                errors.append(f"{type(exc).__name__}: {exc}")
        with self._lock:
            self._close_retry.extend(failed)
            self._close_error = "; ".join(errors) or None
        return not failed

    def _reconnect(self) -> bool:
        """后台线程内重连：每隔 _reconnect_interval 秒尝试重开当前 port/baud。

        无限重试直到成功或 ``stop()`` 被调用（热插拔场景下用户可能随时插上模块）。
        返回 True=重连成功可继续读；False=被 stop() 打断。
        """
        while self._running.is_set():
            # A dedicated stop event makes the retry delay interruptible;
            # waiting on _running itself would return immediately while set.
            if self._stop_requested.wait(self._reconnect_interval):
                return False
            if not self._running.is_set():
                return False
            re_port, re_baud = self._port, self._baudrate
            try:
                opened = self._open_serial(re_port, re_baud)  # type: ignore[arg-type]
            except Exception as e:
                # 重连是无限重试：不刷屏，但 ``last_error`` 必须带原因——
                # UI/诊断只认这个字段，留空会让「模块没插」与「口被占用」
                # 在面板上是同一行字（batch BG 红线：探不出来 ≠ 确认没插）。
                self.last_error = (f"重连 {re_port}@{re_baud} 失败："
                                   f"{type(e).__name__}: {e}")
                logger.debug("重连 %s@%s 失败，等待下次重试: %s",
                             re_port, re_baud, e)
                opened = None
            if (opened is None and self._port_autodetected
                    and not self._stop_requested.is_set()):
                # 自动探测来的端口：旧口号打不开时重新探测一次，找到谁就用谁
                # （Windows 拔插重枚举可能改号）；用户显式指定的端口不在此列。
                try:
                    info = self.auto_detect()
                except Exception:
                    info = None
                if info is not None:
                    try:
                        opened = self._open_serial(info["port"], info["baudrate"])
                        re_port, re_baud = info["port"], info["baudrate"]
                    except Exception:
                        opened = None
            if opened is None:
                with self._lock:
                    self._ser = None
                    self._connected = False
                continue
            # Opening a USB/serial device can block. Admission and publication
            # must be atomic with cancellation: a late handle is closed, never
            # installed into an already stopped reader.
            with self._lock:
                cancelled = (not self._running.is_set()
                             or self._stop_requested.is_set())
                if not cancelled:
                    self._ser = opened
                    self._connected = True
                    self._port = re_port
                    self._baudrate = re_baud
            if cancelled:
                try:
                    opened.close()
                except Exception as exc:  # noqa: BLE001
                    with self._lock:
                        self._close_retry.append(opened)
                        self._close_error = f"{type(exc).__name__}: {exc}"
                return False
            return True
        return False

    def _read_loop(self):
        """后台读循环：读 NMEA → 合并；断线自动重连，不阻塞调用方。

        整个循环体设有终止边界：正常读异常仍走热插拔重连，但解析/合并等
        意外异常必须留下阶段化错误、关闭串口并清理运行状态，不能静默死线程。
        """
        stage = "init"
        try:
            last_data = time.time()
            while self._running.is_set():
                if self._ser is None:
                    # 断线态：进入重连循环（无限重试直到成功或 stop）
                    stage = "reconnect"
                    self._connected = False
                    if not self._reconnect():
                        break
                    last_data = time.time()
                    continue
                stage = "read"
                try:
                    # 批量读 + 行切分：pyserial 的 readline() 是逐字节 C 调用
                    # （一行 NMEA ~80 B），9600 波特 10 行/s 意味着后台线程每秒
                    # 要进 800 次 read。实测这会让 GUI 主线程每帧多等 ~100 ms
                    # （GIL 争用），星象仪拖到 8 fps。改成"有多少收多少"后
                    # read 调用降到 ~10 次/s，主线程不再被串口拖住。
                    # 只实现 readline 的替身（测试里的 MockSerial）走回退分支。
                    ser = self._ser
                    try:
                        waiting = int(getattr(ser, "in_waiting", 0) or 0)
                        raw = ser.read(waiting or 1)
                    except AttributeError:
                        raw = ser.readline()
                except Exception as e:
                    # 读异常（拔线/USB 断开）→ 关掉，进入重连
                    logger.debug("读串口异常，关闭句柄进入重连: %s", e)
                    stage = "close"
                    self._close_ser()
                    continue
                if not raw:
                    # read 超时（timeout=1s 返回空）：检查是否长时间无数据
                    stage = "timeout"
                    if time.time() - last_data > self._data_timeout:
                        stage = "close"
                        # 端口**开着**却一个字节都不吐（选错口/波特率不符/
                        # 模块没上电）：这既不是「没插」也不是「打不开」，
                        # 必须留一条能给用户指路的原因，否则面板只剩
                        # 「未连接」，用户会去查一根其实插好的线。
                        self.last_error = (
                            f"串口 {self._port} 已打开，但 {self._data_timeout:g} s "
                            "内没有收到任何数据：检查波特率/接线，或该口不是 "
                            "GNSS 模块（scripts/gnss_diag.py 可逐段定位）")
                        logger.debug("GNSS 串口静默超时（%s@%s），关闭句柄进入重连",
                                     self._port, self._baudrate)
                        self._close_ser()
                    continue
                stage = "buffer"
                last_data = time.time()
                self._connected = True
                self.rx_bytes += len(raw)
                self._clear_transient_error()
                self._buf += raw
                # 只处理完整行；半行留在缓冲里等下一批。缓冲上限防御：
                # 若对端一直不发 \n（非 NMEA 设备/波特率不匹配），截断避免无限增长。
                if len(self._buf) > 65536 and b"\n" not in self._buf:
                    self._buf = b""
                while b"\n" in self._buf:
                    raw_line, self._buf = self._buf.split(b"\n", 1)
                    stage = "decode"
                    try:
                        line = raw_line.decode("ascii", errors="ignore")
                    except Exception as e:
                        logger.debug("读线程单行解码失败，跳过该行: %s", e)
                        continue
                    stage = "parse"
                    rec = self.parser.parse(line)
                    if rec is not None:
                        # RMC 原文留一份：面板授时判断需要 A/V 标志位，
                        # 那是解析成 fix 之后就丢失的信息（见 _last_rmc 注释）。
                        if rec.get("sentence") == "RMC":
                            stage = "rmc_cache"
                            with self._lock:
                                self._last_rmc = line.strip()
                        stage = "merge"
                        self._merge(rec)
        except Exception as exc:
            self.last_error = (f"read_loop/{stage}: {type(exc).__name__}: {exc}")
            logger.exception("GNSS 读线程终止（stage=%s）：%s: %s",
                             stage, type(exc).__name__, exc)
        finally:
            # 先关串口再放行 _running，避免调用方看到 False 后立刻 start，
            # 被旧线程的收尾关闭新串口。
            try:
                self._close_ser()
            finally:
                self._running.clear()
                self._connected = False

    def _merge(self, rec: Dict[str, Any]):
        """把单条语句合并进最新 fix 状态。"""
        with self._lock:
            now = time.time()
            f = self._fix
            f["source"] = "real"
            f["timestamp"] = now
            s = rec.get("sentence")
            if s == "GGA":
                self._gga_time = now
                quality = rec.get("fix_quality", 0) or 0
                f["fix_quality"] = quality
                f["satellites"] = rec.get("satellites", f["satellites"])
                f["hdop"] = rec.get("hdop", f["hdop"])
                if (quality > 0 and rec.get("latitude") is not None
                        and rec.get("longitude") is not None):
                    f["latitude"] = rec["latitude"]
                    f["longitude"] = rec["longitude"]
                    f["altitude_m"] = rec.get("altitude_m")
                else:
                    # 明确无定位（quality=0 或字段空）：**清空**上一帧坐标。
                    # 旧实现只在"新值非 None"时覆盖，于是失锁后 fix 里一直
                    # 挂着最后一次有效站址，而 timestamp 却被 GSV/GSA 不断
                    # 续命 → 上游读成"当前站址"，星图/过境按错位置算。
                    f["latitude"] = None
                    f["longitude"] = None
                    f["altitude_m"] = None
                    f["gst"] = None
            elif s == "RMC":
                self._rmc_time = now
                if rec.get("utc_time"):
                    self._rmc_utc_time = now
                if (rec.get("valid") and rec.get("latitude") is not None
                        and rec.get("longitude") is not None):
                    f["latitude"] = rec["latitude"]
                    f["longitude"] = rec["longitude"]
                else:
                    # status=V 同 GGA quality=0：宁可短暂丢站址，不拿旧位置
                    # 冒充实时定位（高度来自 GGA，位置无效时一并清）。
                    f["latitude"] = None
                    f["longitude"] = None
                    f["altitude_m"] = None
                    f["gst"] = None
                if rec.get("valid"):
                    # Only a valid RMC with actual motion fields may refresh
                    # motion freshness. V=字段里的旧速度/航向一律不可信。
                    speed = rec.get("speed_kmh")
                    course = rec.get("course_deg")
                    f["speed_kmh"] = speed
                    f["course_deg"] = course
                    if speed is not None or course is not None:
                        self._motion_time = now
                else:
                    f["speed_kmh"] = None
                    f["course_deg"] = None
                f["utc_time"] = rec.get("utc_time")
                # RMC 自带 ddmmyy 日期：与 hhmmss 合并出完整 UTC（ZDA 在场时
                # 仍以 ZDA 为准，见下方统一取值）。日期非法/缺失 → 保持 None。
                self._rmc_dt = _rmc_utc_datetime(rec.get("utc_time", ""),
                                                 rec.get("date", ""))
            elif s == "ZDA":
                # ZDA 自带完整年月日时分：授时优先级最高。
                dt = rec.get("datetime_utc")
                if isinstance(dt, datetime):
                    self._zda_dt = dt
                    self._zda_utc_time = now
            elif s == "VTG":
                self._motion_time = now
                if rec.get("speed_kmh") is not None:
                    f["speed_kmh"] = rec["speed_kmh"]
                if rec.get("course_deg") is not None:
                    f["course_deg"] = rec["course_deg"]
            elif s == "GST":
                # GST 是「本历元接收机自报的伪距噪声统计」（1σ，米）。只在
                # 当前确实有坐标时接收：没有定位的历元，误差数字没有含义，
                # 留着旧值会被读成"当前精度"。
                if f.get("latitude") is not None and \
                        f.get("longitude") is not None:
                    f["gst"] = dict(rec)
                else:
                    f["gst"] = None
            elif s == "GSV":
                # 只缓存聚合完成（或单帧）的完整 GSV；中间帧 parser 已返回 None
                talker = rec.get("talker")
                if talker:
                    self._latest_gsv[talker] = dict(rec)
                    self._gsv_times[talker] = now
            elif s == "GSA":
                # 按 talker 分别存储：GP GSA 是 GPS 用星，BD GSA 是北斗用星……
                # 不同星座的 GSA 互不覆盖，get_gsa() 再合并 used PRN。
                talker = rec.get("talker")
                if talker:
                    self._latest_gsa[talker] = dict(rec)
                    self._gsa_time = now
                    self._gsa_times[talker] = now
                    # 维度取「最能代表当前定位」的一档（3D>2D>无），与
                    # get_gsa() 顶层 fix_type 同一份实现，不另写一条比较链。
                    best = self._best_fix_type_locked(now)
                    f["fix_type"] = best or None
            elif s == "TXT":
                # 天线状态以**最新一条**带状态词的 GPTXT 为准：
                # OPEN/SHORT 告警之后收到 OK 必须清除，不能被旧语句钉住。
                antenna = str(rec.get("antenna") or "").strip().lower()
                if antenna in ("open", "short", "ok"):
                    f["antenna"] = antenna
                    f["antenna_text"] = rec.get("antenna_text")

    def _best_fix_type_locked(self, now: Optional[float] = None) -> int:
        """GSA 维度取最高精度：3D(3) > 2D(2) > 无(1/0)；没有新鲜 GSA 返回 0。

        调用方必须已持有 ``self._lock``。只统计按 talker 仍新鲜的 GSA：
        某星座停发 GSA 后，它的旧维度不得给当前定位背书。
        """
        if now is None:
            now = time.time()
        best = 0
        for talker, rec in self._latest_gsa.items():
            if not self._fresh(self._gsa_times.get(talker), now):
                continue
            ft = rec.get("fix_type", 0) or 0
            if ft > best:
                best = ft
        return best

    @staticmethod
    def _fresh(timestamp: Optional[float], now: float) -> bool:
        """观测墙钟新鲜度；时钟回拨时保守判旧，不无限续命。"""
        return (timestamp is not None
                and 0.0 <= now - timestamp <= _NMEA_MAX_AGE)

    def get_fix(self) -> Dict[str, Any]:
        """返回按观测类型分别过滤新鲜度后的最新 fix 快照。

        最近 10s 无任何合法 NMEA 时返回 ``source="none"``。仍有新 NMEA 时
        ``source`` 可为 ``"real"``，但过期的 GGA 高度/卫星/HDOP、过期位置与
        过期 UTC 必须清空；GSV/GSA 只能刷新连接和天空图的新鲜度。
        """
        with self._lock:
            now = time.time()
            ts = self._fix["timestamp"]
            if not self._fresh(ts, now):
                return self._empty_fix()

            fix = dict(self._fix)
            gga_fresh = self._fresh(self._gga_time, now)
            rmc_fresh = self._fresh(self._rmc_time, now)
            if not self._fresh(self._gsa_time, now):
                # GSA 停更 → 维度未知（None），不沿用上一次的 2D/3D 结论。
                fix["fix_type"] = None
            else:
                # 某个星座的 GSA 停发时，不能拿它的旧维度代表当前定位。
                best = self._best_fix_type_locked(now)
                fix["fix_type"] = best or None
            if not gga_fresh:
                fix["altitude_m"] = None
                fix["satellites"] = None
                fix["hdop"] = None
                fix["fix_quality"] = 0
            if not (gga_fresh or rmc_fresh):
                fix["latitude"] = None
                fix["longitude"] = None
                fix["altitude_m"] = None
                fix["gst"] = None
            if not self._fresh(self._motion_time, now):
                fix["speed_kmh"] = None
                fix["course_deg"] = None

            # RMC 与 ZDA 各自计时；ZDA 仍保持既有授时优先级，ZDA 过期后
            # 才回退到仍新鲜的 RMC，避免旧缓存无限冒充当前 UTC。
            rmc_utc_fresh = self._fresh(self._rmc_utc_time, now)
            zda_utc_fresh = self._fresh(self._zda_utc_time, now)
            dt = None
            if zda_utc_fresh and self._zda_dt is not None:
                dt = self._zda_dt
            elif rmc_utc_fresh:
                dt = self._rmc_dt
            fix["utc_time"] = (fix.get("utc_time") or None) \
                if rmc_utc_fresh else None
            fix["utc_datetime"] = _utc_iso(dt)
            fix["date"] = dt.strftime("%d%m%y") if dt is not None else None
            return fix

    def _gsv_stale(self) -> bool:
        """天空图整体新鲜度：读线程在跑但连续 >10s 无任何合法 NMEA 时过期。

        每个 talker 的 GSV/GSA 另有独立墙钟（``_gsv_times`` / ``_gsa_times``），
        即使 GGA/RMC 持续到达，停发的星座也会单独过期。未启动线程时不算
        stale（兼容直接 _merge 的单元测试/喂数据场景）。
        """
        return (self._running.is_set() and self._fix["timestamp"] is not None
                and not self._fresh(self._fix["timestamp"], time.time()))

    def get_last_rmc(self) -> Optional[str]:
        """最近一条原始 RMC 语句（已去 CR/LF）；从未收到返回 None。

        给"授时状态"用：RMC 的 A/V 标志位是"这句话可不可信"的唯一凭据，
        解析成 fix 之后就丢了。调用方拿到原文自己判，不要拿一堆已解析字段
        拼一条假 NMEA 出来——那是伪造观测。

        与 ``get_fix()`` 的过期口径不同：这里**不做 10s 过期判断**，
        由调用方结合 ``get_fix()["timestamp"]`` 自己决定。理由是本方法只
        回答"最后一句长什么样"，不回答"现在还有效吗"。
        """
        with self._lock:
            return self._last_rmc

    def get_gsv_frames(self) -> List[Dict[str, Any]]:
        """返回各 talker 最新一帧（聚合后）GSV 的列表，供天空图绘制卫星位置。

        每项 :: {"talker": "GP"/"GL"/"GA"/"GB"/"GN",
                 "sats": [{"id":prn, "elevation":deg, "azimuth":deg, "snr_db":dB}, ...]}

        无数据 / 数据过期时返回 []，绝不造假卫星。
        """
        with self._lock:
            if self._gsv_stale():
                return []
            now = time.time()
            return [dict(fr) for talker, fr in self._latest_gsv.items()
                    if self._fresh(self._gsv_times.get(talker), now)]

    def get_gsa(self) -> Dict[str, Any]:
        """返回按 talker ID 分组的 GSA 数据，供天空图标记“定位中”卫星。

        返回 dict ::

            {
              "GP": {"talker":"GP", "fix_type":3, "mode":"A",
                     "satellites_used":[1,2,3], "prns":[1,2,3],
                     "pdop":..,"hdop":..,"vdop":..},
              "BD": {...}, "GL": {...}, "GA": {...},
              # 顶层合并字段（兼容天空图 update_gnss_satellites 的扁平读法）：
              "satellites_used": [1,2,3,33],   # 所有星座 used PRN 合并去重
              "fix_type": 3,                   # 最能代表当前定位的 fix_type
            }

        无 GSA 数据时返回空 dict ``{}``（falsy），绝不返回 None 或假数据。
        """
        with self._lock:
            if self._gsv_stale() or not self._latest_gsa:
                return {}
            now = time.time()
            fresh_gsa = {
                talker: rec for talker, rec in self._latest_gsa.items()
                if self._fresh(self._gsa_times.get(talker), now)
            }
            if not fresh_gsa:
                return {}
            out: Dict[str, Any] = {}
            used: List[int] = []
            for talker, rec in fresh_gsa.items():
                g = dict(rec)
                prns = list(rec.get("satellites_used", []) or [])
                g["prns"] = prns  # 任务约定的字段名别名
                out[talker] = g
                used.extend(prns)
            # 顶层合并 used PRN（去重、保序），供天空图直接高亮
            seen = set()
            merged_used: List[int] = []
            for p in used:
                if p not in seen:
                    seen.add(p)
                    merged_used.append(p)
            out["satellites_used"] = merged_used
            out["fix_type"] = self._best_fix_type_locked(now)
            return out


# ============================================================
# NTRIP Client（骨架：HTTP GET 收 RTCM3，回调原始字节）
# ============================================================

class NTRIPClient:
    """连接 NTRIP caster，拉取 RTCM3 差分数据流。

    NTRIP client 流程：
      1. TCP 连接 host:port（默认 2101）
      2. ``GET /<mountpoint> HTTP/1.0\r\nHost: ..\r\nAuthorization: Basic ..\r\n\r\n``
      3. 收到 ``ICY 200`` / ``HTTP/1.0 200`` 后，后续即为 RTCM3 字节流，
         通过 ``on_data(raw: bytes)`` 回调吐出（本模块不解算 RTCM）。
    """

    def __init__(self, host: str, port: int = 2101, mountpoint: str = "",
                 user: str = "", password: str = "",
                 on_data: Optional[Callable[[bytes], None]] = None,
                 timeout: float = 10.0):
        self.host = host
        self.port = port
        self.mountpoint = mountpoint
        self.user = user
        self.password = password
        self.on_data = on_data
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = threading.Event()

    def connect(self) -> bool:
        """建立连接并发送 GET 请求；返回是否握手成功。"""
        try:
            self._sock = socket.create_connection((self.host, self.port),
                                                  timeout=self.timeout)
        except OSError:
            return False

        path = "/" + self.mountpoint if self.mountpoint else "/"
        req = f"GET {path} HTTP/1.0\r\nHost: {self.host}\r\n"
        if self.user:
            token = base64.b64encode(
                f"{self.user}:{self.password}".encode()).decode()
            req += f"Authorization: Basic {token}\r\n"
        req += "User-Agent: MBDSDR/1.0\r\nAccept: */*\r\n\r\n"
        try:
            self._sock.sendall(req.encode())
            # 读 HTTP 响应头（到 \r\n\r\n）
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = self._sock.recv(256)
                if not chunk:
                    break
                buf += chunk
            head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", "ignore")
            if "200" not in head.split("\r\n", 1)[0]:
                # 401/404/403 等
                self.close()
                return False
        except OSError:
            self.close()
            return False

        self._running.set()
        self._thread = threading.Thread(target=self._recv_loop, daemon=True)
        self._thread.start()
        return True

    def _recv_loop(self):
        """握手成功后持续接收 RTCM3 字节流并回调。"""
        try:
            self._sock.settimeout(5.0)  # type: ignore
            while self._running.is_set() and self._sock is not None:
                try:
                    data = self._sock.recv(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                if self.on_data is not None:
                    try:
                        self.on_data(data)
                    except Exception as e:
                        # 消费方回调抛错不该拖垮收数线程，但必须进日志：
                        # 静默吞掉会把「消费方 bug」伪装成「链路没数据」。
                        logger.warning("GNSS TCP 数据回调异常（已隔离，链路继续）: %s", e)
        finally:
            self.close()

    def close(self):
        self._running.clear()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception as e:
                logger.debug("关闭 GNSS TCP socket 失败: %s", e)
            self._sock = None


# ============================================================
# 自测：合成 NMEA 数据（无硬件即可跑）
# ============================================================

if __name__ == "__main__":
    p = NMEAParser()

    def check(name, cond):
        print(f"  [{'OK' if cond else 'FAIL'}] {name}")
        assert cond, name

    # 一条合法 GGA（校验和手算）。构造：body 异或 = ?
    def make(body):
        cs = nmea_checksum(body)
        return f"${body}*{cs:02X}"

    # --- 1. 校验和 ---
    gga_body = "GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,"
    gga = make(gga_body)
    r = p.parse(gga)
    print("GGA:", gga)
    check("GGA 解析成功", r is not None and r["sentence"] == "GGA")
    check("GGA 纬度≈10.0", r and abs(r["latitude"] - 10.0) < 1e-4)
    check("GGA 经度≈20.0", r and abs(r["longitude"] - 20.0) < 1e-4)
    check("GGA 卫星=9", r and r["satellites"] == 9)
    check("GGA 高度=150", r and abs(r["altitude_m"] - 150.0) < 1e-6)
    check("GGA fix_quality=1", r and r["fix_quality"] == 1)

    # 错误校验和应被拒
    bad = gga[:-3] + "00"
    check("坏校验和被拒", p.parse(bad) is None)

    # --- 2. RMC（南纬/西经负号） ---
    rmc_body = "GNRMC,072545.00,A,3351.1111,S,11820.2222,W,10.5,45.0,010126,,A"
    rmc = p.parse(make(rmc_body))
    print("RMC:", make(rmc_body))
    check("RMC 南纬为负", rmc and rmc["latitude"] < 0)
    check("RMC 西经为负", rmc and rmc["longitude"] < 0)
    check("RMC speed_kmh≈19.45", rmc and abs(rmc["speed_kmh"] - 10.5 * 1.852) < 1e-3)
    check("RMC valid", rmc and rmc["valid"] is True)

    # --- 3. GSA / VTG / ZDA ---
    check("GSA", p.parse(make("GNGSA,A,3,01,02,03,,,,,,,,,,1.0,0.8,0.9")) is not None)
    check("VTG", p.parse(make("GNVTG,45.0,T,,M,10.5,N,19.4,K")) is not None)
    zda = p.parse(make("GNZDA,072545.00,24,09,2026,,"))
    check("ZDA", zda is not None and zda["datetime_utc"] is not None)

    # --- 3b. GLL 地理坐标语句 ---
    gll = p.parse(make("GNGLL,1000.0000,N,02000.0000,E,072545.00,A"))
    print("GLL:", make("GNGLL,1000.0000,N,02000.0000,E,072545.00,A"))
    check("GLL sentence", gll and gll["sentence"] == "GLL")
    check("GLL 纬度≈10.0", gll and abs(gll["latitude"] - 10.0) < 1e-4)
    check("GLL 经度≈20.0", gll and abs(gll["longitude"] - 20.0) < 1e-4)
    check("GLL utc_time", gll and gll["utc_time"] == "072545.00")
    check("GLL valid=True", gll and gll["valid"] is True)
    gll_v = p.parse(make("GNGLL,1000.0000,N,02000.0000,E,072545.00,V"))
    check("GLL status=V 时 valid=False", gll_v and gll_v["valid"] is False)

    # --- 3c. GST 伪距噪声统计 ---
    gst = p.parse(make("GNGST,072545.00,1.0,2.0,1.0,30.0,0.8,0.6,5.0"))
    print("GST:", make("GNGST,072545.00,1.0,2.0,1.0,30.0,0.8,0.6,5.0"))
    check("GST sentence", gst and gst["sentence"] == "GST")
    check("GST rms_std=1.0", gst and gst["rms_std"] == 1.0)
    check("GST major_sigma=2.0", gst and gst["major_sigma"] == 2.0)
    check("GST minor_sigma=1.0", gst and gst["minor_sigma"] == 1.0)
    check("GST orient=30.0", gst and gst["orient"] == 30.0)
    check("GST lat_sigma=0.8", gst and gst["lat_sigma"] == 0.8)
    check("GST lon_sigma=0.6", gst and gst["lon_sigma"] == 0.6)
    check("GST alt_sigma=5.0", gst and gst["alt_sigma"] == 5.0)
    gst_empty = p.parse(make("GNGST,072545.00,,,,,,,"))
    check("GST 空字段为 None", gst_empty and gst_empty["major_sigma"] is None
          and gst_empty["alt_sigma"] is None)

    # --- 3d. GSV 多帧聚合（按 talker 分组） ---
    pg = NMEAParser()
    f1 = pg.parse(make("GNGSV,3,1,11,01,88,045,42,02,45,120,38"))
    f2 = pg.parse(make("GNGSV,3,2,11,03,40,200,30"))
    f3 = pg.parse(make("GNGSV,3,3,11,04,30,300,25"))
    check("GSV 中间帧返回 None", f1 is None and f2 is None)
    check("GSV 末帧聚合返回 dict", f3 is not None and f3["aggregated"] is True)
    check("GSV 聚合出 4 颗卫星", f3 and len(f3["sats"]) == 4)
    check("GSV 聚合含 PRN=4", f3 and any(s["id"] == 4 for s in f3["sats"]))
    # 单帧 GSV 直接返回（不聚合）
    gsv1 = pg.parse(make("GNGSV,1,1,4,01,80,040,40"))
    check("GSV 单帧直接返回 aggregated=False", gsv1 and gsv1["aggregated"] is False
          and len(gsv1["sats"]) == 1)
    # 不同 talker 分组互不干扰：北斗 GBGSV 多帧
    pb = NMEAParser()
    b1 = pb.parse(make("GBGSV,2,1,6,211,80,040,40,212,50,100,35"))
    b2 = pb.parse(make("GBGSV,2,2,6,213,30,200,20"))
    check("GBGSV 中间帧 None", b1 is None)
    check("GBGSV 末帧聚合 3 颗（PRN>32 正常）", b2 and b2["aggregated"] is True
          and len(b2["sats"]) == 3 and any(s["id"] == 211 for s in b2["sats"]))

    # --- 3d2. GP GSV 三帧完整聚合（验收：收齐才返回完整列表） ---
    pgps = NMEAParser()
    g1 = pgps.parse(make("GPGSV,3,1,8,01,88,045,42"))
    g2 = pgps.parse(make("GPGSV,3,2,8,02,45,120,38"))
    g3 = pgps.parse(make("GPGSV,3,3,8,03,30,200,25"))
    check("GP GSV 帧1/2 不返回（未收齐）", g1 is None and g2 is None)
    check("GP GSV 帧3 收齐返回 3 颗", g3 and g3["aggregated"] is True
          and len(g3["sats"]) == 3
          and [s["id"] for s in g3["sats"]] == [1, 2, 3])

    # --- 3d3. GSV 超时：半截缓冲超 2s 被丢弃，不返回部分帧 ---
    pto = NMEAParser()
    t1 = pto.parse(make("GPGSV,2,1,6,01,80,040,40"))
    t2 = pto.parse(make("GPGSV,2,2,6,02,40,100,30"))  # 正常收齐 -> 2 颗
    check("超时用例前置：2 帧收齐=2 颗", t2 and len(t2["sats"]) == 2)
    pin = NMEAParser()
    pin.parse(make("GPGSV,3,1,9,11,80,040,40"))   # 帧1
    r_mid = pin.parse(make("GPGSV,3,2,9,12,40,100,30"))  # 帧2
    check("半截序列中间帧不返回", r_mid is None)
    # 把缓冲时间戳拨到 999 秒前，模拟超过 _GSV_AGG_TIMEOUT 未收齐
    pin._gsv_buf[("GP", 3)]["ts"] = time.time() - 999
    r_last = pin.parse(make("GPGSV,3,3,9,13,20,200,25"))  # 迟到的末帧
    # 半截缓冲已被丢弃：末帧单独成帧，只剩 1 颗（而非错误地拼出 3 颗）
    check("超时丢弃半截缓冲，不返回部分帧", r_last and len(r_last["sats"]) == 1
          and r_last["sats"][0]["id"] == 13)

    # --- 3e. BDTXT 文本语句（不崩溃） ---
    txt = p.parse(make("BDTXT,01,01,01,HW U-BLOX 8 READY"))
    check("BDTXT 解析为 TXT", txt and txt["sentence"] == "TXT"
          and "U-BLOX" in txt["text"])

    # --- 4. 多星座 talker 前缀（含北斗 BD/GB） ---
    check("BDGGA 北斗前缀", p.parse(make("BDGGA,072545.00,1000.00,N,02000.00,E,1,9,0.9,150.0,M,,,,"))["sentence"] == "GGA")
    check("GBGSV 北斗", p.parse(make("GBGSV,1,1,4,01,80,040,40")) is not None)
    check("GPRMC GPS", p.parse(make("GPRMC,072545.00,A,1000.00,N,02000.00,E,0,0,010126,,A")) is not None)
    check("GAGAL Galileo 拒绝非NMEA", p.parse("hello world") is None)

    # --- 5. SerialGNSSReader.get_fix 无设备默认 none ---
    rd = SerialGNSSReader()
    fix = rd.get_fix()
    check("无串口 get_fix source=none", fix["source"] == "none" and fix["latitude"] is None)
    check("无串口 get_fix 坐标全 None", fix["latitude"] is None
          and fix["longitude"] is None and fix["altitude_m"] is None)
    check("无串口 is_connected()=False", rd.is_connected() is False)

    # --- 5b. GSA 多星座：GP GSA + BD GSA 分别存储，used PRN 合并 ---
    rg = SerialGNSSReader()
    gsa_gp = p.parse(make("GPGSA,A,3,01,02,03,,,,,,,,,,1.2,0.9,0.6"))
    gsa_bd = p.parse(make("BDGSA,A,3,31,32,,,,,,,,,,,,1.5,1.0,0.8"))
    assert gsa_gp and gsa_bd
    rg._merge(gsa_gp)
    rg._merge(gsa_bd)
    gsa_out = rg.get_gsa()
    check("get_gsa 按 talker 分组含 GP/BD", "GP" in gsa_out and "BD" in gsa_out)
    check("GP GSA used PRN=[1,2,3]", gsa_out.get("GP", {}).get("satellites_used") == [1, 2, 3])
    check("BD GSA used PRN=[31,32]", gsa_out.get("BD", {}).get("satellites_used") == [31, 32])
    check("GP fix_type=3", gsa_out.get("GP", {}).get("fix_type") == 3)
    check("顶层合并 used PRN=[1,2,3,31,32]", gsa_out.get("satellites_used") == [1, 2, 3, 31, 32])
    check("顶层合并 fix_type=3", gsa_out.get("fix_type") == 3)
    # 无 GSA 数据时返回空 dict
    rg_empty = SerialGNSSReader()
    check("无 GSA get_gsa 返回 {}", rg_empty.get_gsa() == {})
    check("无 GSV get_gsv_frames 返回 []", rg_empty.get_gsv_frames() == [])

    # --- 6. auto_detect 在无设备环境返回 None 不崩溃 ---
    res = SerialGNSSReader.auto_detect()
    check("无设备 auto_detect 返回 None", res is None)

    # --- 6b. list_candidate_ports 向后兼容 ---
    devs = SerialGNSSReader.list_candidate_port_devices()
    check("list_candidate_port_devices 返回字符串列表", isinstance(devs, list))
    infos = SerialGNSSReader.list_candidate_ports()
    check("list_candidate_ports 返回 dict 列表", isinstance(infos, list))

    # --- 7. 热插拔重连状态机（mock 串口，无真实硬件） ---
    class _Disconnect(Exception):
        pass

    class _FakeSerial:
        def __init__(self, script):
            self._script = list(script)
            self.closed = False

        def readline(self):
            if self._script:
                item = self._script.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            return b""  # 模拟 readline 超时

        def close(self):
            self.closed = True

    gga_line = make(
        "GNGGA,072545.00,1000.00,N,02000.00,E,1,9,0.9,150.0,M,,,,"
    ).encode("ascii")

    rd2 = SerialGNSSReader()
    rd2._reconnect_interval = 0.02   # 加快测试
    rd2._data_timeout = 1.0         # 测试窗口内不触发超时断线
    opens = {"n": 0}

    def fake_open(port, baud):
        opens["n"] += 1
        # 重连后给一个稳定串口（一帧 GGA，之后静默）
        return _FakeSerial([gga_line])

    rd2._open_serial = fake_open
    rd2._port = "/dev/fake"
    rd2._baudrate = 9600
    # 首连：读到一帧 GGA 后抛异常模拟拔线
    rd2._ser = _FakeSerial([gga_line, _Disconnect("unplugged")])
    rd2._connected = True
    rd2._running.set()
    rd2._thread = threading.Thread(target=rd2._read_loop, daemon=True)
    rd2._thread.start()

    time.sleep(0.6)  # 等：首帧合并 → 断线 → 重连 → 重连后首帧合并
    fix2 = rd2.get_fix()
    check("拔线后自动重连并恢复 fix", fix2["source"] == "real"
          and fix2["latitude"] is not None)
    check("重连至少发生一次", opens["n"] >= 1)
    check("重连后 is_connected()=True", rd2.is_connected() is True)
    rd2.stop()
    time.sleep(0.1)
    check("stop() 后 is_connected()=False", rd2.is_connected() is False)

    print("\nserial_gnss self-test PASSED")
