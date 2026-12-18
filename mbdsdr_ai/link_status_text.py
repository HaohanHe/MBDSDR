# SPDX-License-Identifier: MIT
"""
MBDSDR — 把 `/status` 的 SDR / GNSS 段写成一句人话
==================================================

桌面配对对话框（以及任何要展示链路状态的 Python 入口）共用这一份：

`/status` 已经是「SDR 与 GNSS 此刻到底连没连、数据多旧、定位多旧、天线有没有
短路」的唯一事实源，本模块只负责**照它说**——不重新探测、不补默认值、不猜。

口径（与头显 `GatewayFormat`、手机端摘要同一套）：

- 整段缺失 → 「未接入」，不说「未连接」：没拿到快照不是连接失败；
  若 `/status.missing` 里有该段的原因（provider 抛错），把原因一并写出来，
  不把「读不到」说成「没配」；
- 数据/定位年龄照实写；负数是时钟回拨，不夹成 0；
- 天线 ``open``/``short`` 带「检查馈线与接头」，``unknown`` 不占位；
- 时基只认 ``pps``/``nmea``/``ntp``/``none``；旧别名 ``gnss``→nmea、
  ``system``→none 按 :mod:`mbdsdr_ai.gnss_timestamps` 的文档归一；
- 只读已知字段：经纬度/海拔等**不进**这句文本（状态信封本身也不带）。

纯函数、无 Qt、无硬件依赖，可单测。
"""

import math
from typing import Any, Dict, Optional

# 时基级别 → 一句人话（与 gnss_timestamps.TIME_SOURCE_PRECISION 同一套命名）。
_TIME_SOURCE_TEXT = {
    "pps": "GNSS-PPS",
    "nmea": "GNSS-NMEA",
    "ntp": "NTP",
    "none": "本机时钟（未授时）",
    "unknown": "时基来源未知",
}
# 旧口径别名：只读兼容，不再产生新值。
_TIME_SOURCE_ALIASES = {"gnss": "nmea", "system": "none"}

# 天线状态 → 一句人话；unknown/缺测不占位（写了反而像读数）。
_ANTENNA_TEXT = {
    "ok": "天线正常",
    "open": "天线开路（检查馈线与接头）",
    "short": "天线短路（检查馈线与接头）",
}

SDR_MISSING_TEXT = "SDR 链路：未接入（未提供硬件快照）"
GNSS_MISSING_TEXT = "GNSS 链路：未接入（未提供 GNSS 快照）"


def _seconds_text(value: Any) -> Optional[str]:
    """秒数→「6」「1.5」；非有限值返回 None（不拿 0 冒充读数）。"""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return None
    if seconds == int(seconds) and abs(seconds) < 1e9:
        return str(int(seconds))
    return f"{seconds:.1f}"


def _age_segment(value: Any, label: str) -> Optional[str]:
    """「距上次数据 6 s」；满 60 s 换分钟（「距上次定位 12 分钟」）。

    ≥60 s 用分钟是为了读得出来：一条「距上次定位 1800 s」在状态行里既占宽
    又要用户自己除。取整口径与头显 `StationFormat.fixAgeText` 一致，**向下
    取整**（119 s 仍是「1 分钟」），三端看到的是同一个数。

    负值是时钟回拨：照实写秒数并注明，不夹成 0、也不换算成分钟——原文更
    利于排查是哪一侧的时钟在退。
    """
    text = _seconds_text(value)
    if text is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return f"{label} {text} s（负值：时钟回拨）"
    if seconds >= 60.0:
        return f"{label} {int(seconds // 60)} 分钟"
    return f"{label} {text} s"


#: 定位年龄超过这个秒数才算「不是刚定位」：NMEA 常见 1 Hz，连漏 5 句说明
#: 串口出来的已经不是新解（监视器仍会吐出最后一个 fix）。
FIX_STALE_S = 5.0

#: NMEA GGA `fix_quality` → 一句口径（NMEA-0183 字段 6 的公开定义）。
#: 6/7/8 不是卫星解算结果（航位推算/人工/仿真），和真实定位一样只写「已定位」
#: 就是把非卫星解当成定位；0 表示接收机明确说「无效」。
FIX_QUALITY_TEXT = {
    0: "质量码 0（接收机报无有效定位）",
    1: "GPS",
    2: "DGPS",
    3: "PPS",
    4: "RTK 固定",
    5: "RTK 浮动",
    6: "航位推算（非卫星解算）",
    7: "人工输入（非卫星解算）",
    8: "仿真数据（非真实定位）",
}

#: 这些质量码的坐标不是卫星解算出来的，上屏要降级成警告色。
FIX_QUALITY_NON_SATELLITE = frozenset({6, 7, 8})


def fix_quality_note(value: Any) -> str:
    """定位质量注记（如「RTK 浮动」）；缺测/非 0..8 返回空串（不猜成 GPS）。

    只认整数（含整值浮点）：``None``/空串是「没报」，与 ``0``（报了但无效）
    必须分开——前者不占位，后者要明说接收机否认了这次定位。
    """
    if isinstance(value, bool):
        return ""
    try:
        quality = int(value)
    except (TypeError, ValueError):
        return ""
    if isinstance(value, float) and not value.is_integer():
        return ""
    return FIX_QUALITY_TEXT.get(quality, "")


def fix_quality_is_non_satellite(value: Any) -> bool:
    """质量码是否属于「不是卫星解算」那一档（6/7/8）。"""
    if isinstance(value, bool):
        return False
    try:
        return int(value) in FIX_QUALITY_NON_SATELLITE
    except (TypeError, ValueError):
        return False


#: NMEA GSA `mode2` → 一句口径（公开定义：1=无定位 / 2=2D / 3=3D）。
#: 2D 解只约束平面，GGA 里的高度不是解算高程——不说这一句，用户会把接收机
#: 猜的高度当成当前高程；1 是接收机明确说「没有定位」，与「没报」不同。
FIX_DIM_TEXT = {
    1: "接收机报无定位（GSA 模式 1）",
    2: "2D 定位（无高程约束）",
    3: "3D 定位",
}


def fix_dimension_note(value: Any) -> str:
    """定位维度注记（如「2D 定位（无高程约束）」）；缺测/非 1..3 返回空串。"""
    if isinstance(value, bool):
        return ""
    try:
        dim = int(value)
    except (TypeError, ValueError):
        return ""
    if isinstance(value, float) and not value.is_integer():
        return ""
    return FIX_DIM_TEXT.get(dim, "")


#: 天空图卡片这类窄位置的短标签（与 ``FIX_DIM_TEXT`` 同源同判据）。
#: 只有 GSA 明说 1 才是「无（定位）」；0/None 是「没收到 GSA」，一律「未知」——
#: 旧实现把两者都画成「无」，于是不吐 GSA 的模块明明已定位，卡片却说没定位。
FIX_DIM_SHORT = {1: "无", 2: "2D", 3: "3D"}
FIX_DIM_UNKNOWN_SHORT = "未知"


def fix_dimension_short(value: Any, unknown: str = FIX_DIM_UNKNOWN_SHORT) -> str:
    """定位维度短标签：3/2/1 → ``3D``/``2D``/``无``；没报（0/None/垃圾值）→ unknown。"""
    if isinstance(value, bool) or value is None:
        return unknown
    if isinstance(value, float) and not value.is_integer():
        return unknown
    try:
        dim = int(value)
    except (TypeError, ValueError):
        return unknown
    return FIX_DIM_SHORT.get(dim, unknown)


def fix_age_note(value: Any, stale_after_s: float = FIX_STALE_S) -> str:
    """定位年龄的一句话：新鲜给空串，不新/时钟回拨各给一句。

    AI 的 ``sdr_get_gps`` 与桌面 GPS 面板共用这一句——同一条快照，
    三端不该看到两种说法。负值只报「负值：时钟回拨」，不夹成 0、
    也不叠「不是刚定位」（那是给「旧解」用的，不是给「时钟倒退」用的）。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    seconds = float(value)
    if not math.isfinite(seconds):
        return ""
    text = _age_segment(seconds, "距上次定位")
    if not text:
        return ""
    if seconds < 0:
        return text
    if seconds <= float(stale_after_s):
        return ""
    return f"{text}（不是刚定位）"


def _reconnect_segment(reconnect: Any) -> Optional[str]:
    """重连状态：已停就说原因，在等就说第几次、多久后重试。

    `last_error` 是重连失败的真实原因（网关信封里已放行）；只报「第 N 次」
    等于让用户猜为什么一直连不上，所以一并带上（截断到一句可读长度）。
    """
    if not isinstance(reconnect, dict):
        return None
    stopped = str(reconnect.get("stopped_reason") or "").strip()
    if stopped:
        return f"重连已停（{stopped}）"
    if reconnect.get("enabled") is not True:
        return None
    attempts = reconnect.get("attempts")
    wait = _seconds_text(reconnect.get("next_retry_in_s"))
    error = str(reconnect.get("last_error") or "").strip()
    if attempts is None and wait is None and not error:
        return None
    head = f"重连第 {attempts} 次" if attempts is not None else "等待重连"
    tail = f"，{wait} s 后重试" if wait is not None else ""
    if error:
        if len(error) > 80:
            error = error[:79] + "…"
        tail += f"（最近错误：{error}）"
    return head + tail


def _missing_reason(missing: Any, prefix: str) -> Optional[str]:
    """从 `/status.missing` 里挑出与该段相关的第一条原因。

    网关把 provider 异常收进 `missing`（如 ``sdr.live: RuntimeError: …``），
    此时信封里该段是 null。只说「未接入」会把「读不到」说成「没配」，所以
    有原因就带出来。
    """
    if not isinstance(missing, (list, tuple)):
        return None
    for item in missing:
        text = str(item or "").strip()
        if text.startswith(prefix):
            return text
    return None


def sdr_status_line(sdr: Optional[Dict[str, Any]],
                    missing: Any = None) -> str:
    """`/status.sdr` → 一句「SDR 链路：…」。缺段/缺字都如实说。"""
    if not isinstance(sdr, dict):
        reason = _missing_reason(missing, "sdr")
        return f"SDR 链路：未接入（{reason}）" if reason else SDR_MISSING_TEXT
    connected = sdr.get("connected")
    if connected is True:
        head = "SDR 链路：已连接"
    elif connected is False:
        head = "SDR 链路：未连接"
    else:
        # 只有配置（rtl_tcp/租约）没有实时快照：不许写「已连接」。
        head = "SDR 链路：仅配置（未探测 dongle）"
    parts = [head]
    device = str(sdr.get("device") or "").strip()
    if device:
        parts.append(f"设备 {device}")
    if connected is True:
        if sdr.get("stalled") is True:
            # 「已停流」不是诊断：同一段快照里就有 last_read_reason（前端没数据/
            # 后端读超时…）。桌面状态面板与头显摘要都已写出，手机非紧凑行也带
            # reason，一句话版不能吞掉——空原因时不补冒号。
            read_reason = str(sdr.get("last_read_reason") or "").strip()
            parts.append("已停流（连着但没数据）"
                         + (f"：{read_reason}" if read_reason else ""))
        age = _age_segment(sdr.get("data_age_s"), "距上次数据")
        if age:
            parts.append(age)
    reason = str(sdr.get("reason") or "").strip()
    if reason and connected is not True:
        parts.append(reason)
    reconnect = _reconnect_segment(sdr.get("reconnect"))
    if reconnect:
        parts.append(reconnect)
    return " · ".join(parts)


def gnss_status_line(gnss: Optional[Dict[str, Any]],
                     missing: Any = None) -> str:
    """`/status.gnss` → 一句「GNSS 链路：…」。定位/天线/时基逐项照实。"""
    if not isinstance(gnss, dict):
        reason = _missing_reason(missing, "gnss")
        return f"GNSS 链路：未接入（{reason}）" if reason else GNSS_MISSING_TEXT
    connected = gnss.get("connected")
    if connected is True:
        parts = ["GNSS 链路：已连接"]
    elif connected is False:
        parts = ["GNSS 链路：未连接"]
    else:
        parts = ["GNSS 链路：状态未知"]
    port = str(gnss.get("port") or "").strip()
    if port:
        parts.append(f"端口 {port}")
    fix = gnss.get("fix")
    if fix is True:
        parts.append("定位有效")
    elif fix is False:
        parts.append("无定位")
    age = _age_segment(gnss.get("fix_age_s"), "距上次定位")
    if age:
        parts.append(age)
    satellites = gnss.get("satellites")
    if isinstance(satellites, (int, float)) and not isinstance(satellites, bool):
        # 卫星数是计数，不是测量值：小数（3.7）是上游把浮点字段塞错了，
        # 照抄会捏造「半颗卫星」的精度；负数是无效读数。两者都不占位。
        value = float(satellites)
        if math.isfinite(value) and value >= 0 and value.is_integer():
            parts.append(f"{int(value)} 颗卫星")
    hdop = gnss.get("hdop")
    if isinstance(hdop, (int, float)) and not isinstance(hdop, bool):
        # HDOP 定义域是 (0, +∞)：0 是「非物理完美值」，负数/NaN/Inf 是坏读数。
        # 这类值写出来比不写更误导，直接不占位。
        value = float(hdop)
        if math.isfinite(value) and value > 0:
            text = _seconds_text(value)
            if text is not None:
                parts.append(f"HDOP {text}")
    antenna = _ANTENNA_TEXT.get(str(gnss.get("antenna") or "").strip().lower())
    if antenna:
        parts.append(antenna)
    raw_source = str(gnss.get("time_source") or "").strip().lower()
    source = _TIME_SOURCE_ALIASES.get(raw_source, raw_source)
    if source in _TIME_SOURCE_TEXT:
        parts.append(f"时基 {_TIME_SOURCE_TEXT[source]}")
    reason = str(gnss.get("reason") or "").strip()
    if reason and connected is not True:
        parts.append(reason)
    port_error = str(gnss.get("port_error") or "").strip()
    if port_error and connected is not True:
        # 「未连接」有两种：真的没连，与口开着却收不到数据。后者要查波特率/换口，
        # 前者要插线——面板与手机分开说，这里一句话版也不能混。
        parts.append(port_error)
    return " · ".join(parts)
