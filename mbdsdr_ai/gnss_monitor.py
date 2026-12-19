# SPDX-License-Identifier: MIT
"""
MBDSDR AI - GNSS 干扰监测模块
=============================

基于 SDR 的 GNSS 频带干扰监测与分类。
学术创新点：利用廉价 RTL-SDR 实现 L1/L2/L5 频带实时干扰监测，
AI 自动分类干扰类型（连续波/窄带/宽带/chirp），辅助干扰源定位。

参考：
- 张云等. 基于软件无线电的GNSS干扰和多径监测系统设计[J]. 电讯技术
- Kozhaya et al. Unveiling Starlink for PNT[J]. NAVIGATION, 2025

GNSS 频带：
- GPS L1: 1575.42 MHz
- GPS L2: 1227.60 MHz
- GPS L5: 1176.45 MHz
- BDS B1: 1561.098 MHz
- BDS B2: 1207.140 MHz
- BDS B3: 1268.520 MHz
"""

import logging
import numpy as np
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

logger = logging.getLogger(__name__)


class InterferenceType(Enum):
    """干扰类型枚举。"""
    NONE = "none"           # 无干扰
    CW = "cw"               # 连续波干扰
    NARROWBAND = "nb"       # 窄带干扰
    WIDEBAND = "wb"         # 宽带干扰
    CHIRP = "chirp"         # 线性调频干扰
    PULSE = "pulse"         # 脉冲干扰
    UNKNOWN = "unknown"     # 未知干扰


@dataclass
class GNSSBandResult:
    """单个 GNSS 频带监测结果。"""
    band_name: str           # 频带名称（L1/L2/L5/B1/B2/B3）
    center_freq_hz: float    # 中心频率
    bandwidth_hz: float      # 监测带宽
    # 字段名沿用历史 *_dbm 以兼容消费方；实际是相对读数 dB（归一化 PSD
    # |I/Q|²/Hz 的 dB 比值），**不是 dBm**，不可按绝对功率换算或标 dBm。
    power_dbm: float = 0.0   # 平均功率（相对读数 dB，非 dBm）
    noise_floor_dbm: float = 0.0  # 噪声基底（相对读数 dB，非 dBm）
    inr_db: float = 0.0      # 干扰噪声比（dB）
    peak_freq_hz: float = 0.0  # 峰值频率
    peak_power_dbm: float = 0.0  # 峰值功率（相对读数 dB，非 dBm）
    interference_type: InterferenceType = InterferenceType.NONE
    confidence: float = 0.0  # 分类置信度（0-1）
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class InterferenceAlert:
    """干扰告警。"""
    band_name: str
    interference_type: str
    inr_db: float
    peak_freq_hz: float
    severity: str            # low/medium/high/critical
    recommendation: str     # 处理建议
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# GNSS 频带定义
GNSS_BANDS = {
    "L1": {
        "center_freq_hz": 1575.42e6,
        "bandwidth_hz": 2.046e6,  # GPS L1 C/A 信号带宽
        "systems": ["GPS L1", "BDS B1", "Galileo E1"],
    },
    "L2": {
        "center_freq_hz": 1227.60e6,
        "bandwidth_hz": 2.046e6,
        "systems": ["GPS L2", "BDS B2"],
    },
    "L5": {
        "center_freq_hz": 1176.45e6,
        "bandwidth_hz": 20.46e6,
        "systems": ["GPS L5", "BDS B2a", "Galileo E5a"],
    },
    "B1": {
        "center_freq_hz": 1561.098e6,
        "bandwidth_hz": 4.092e6,
        "systems": ["BDS B1"],
    },
    "B2": {
        "center_freq_hz": 1207.140e6,
        "bandwidth_hz": 24.0e6,
        "systems": ["BDS B2"],
    },
    "B3": {
        "center_freq_hz": 1268.52e6,
        "bandwidth_hz": 16.368e6,
        "systems": ["BDS B3"],
    },
}


def classify_interference(
    spectrum_db: np.ndarray,
    freqs_hz: np.ndarray,
    noise_floor_db: float,
    threshold_db: float = 6.0,
) -> Tuple[InterferenceType, float, float, float]:
    """
    基于功率谱特征分类干扰类型。

    参数：
        spectrum_db: 功率谱（dB）
        freqs_hz: 频率轴（Hz）
        noise_floor_db: 噪声基底（dB）
        threshold_db: 检测门限（dB above noise floor）

    返回：
        (干扰类型, 置信度, 峰值频率Hz, 干扰噪声比dB)
    """
    # 1. 找超过门限的频率点
    excess = spectrum_db - noise_floor_db
    above_mask = excess > threshold_db
    above_indices = np.where(above_mask)[0]

    if len(above_indices) == 0:
        return InterferenceType.NONE, 1.0, 0.0, 0.0

    # 2. 计算干扰特征
    peak_idx = np.argmax(spectrum_db)
    peak_freq = freqs_hz[peak_idx]
    peak_power = spectrum_db[peak_idx]
    inr = peak_power - noise_floor_db

    # 3. 计算干扰带宽
    if len(above_indices) > 1:
        # 找连续超门限区间
        diff = np.diff(above_indices)
        breaks = np.where(diff > 3)[0]
        if len(breaks) == 0:
            # 单一连续区间
            occupied_bins = len(above_indices)
        else:
            # 多个区间，取最大的
            segments = np.split(above_indices, breaks + 1)
            occupied_bins = max(len(s) for s in segments)
    else:
        occupied_bins = 1

    total_bins = len(spectrum_db)
    occupied_ratio = occupied_bins / total_bins
    band_width = (freqs_hz[-1] - freqs_hz[0]) * occupied_ratio

    # 4. 分类逻辑
    # CW：单频点超门限（occupied_bins <= 2）
    # NB：窄带（occupied_bins <= total_bins * 0.1）
    # WB：宽带（occupied_bins > total_bins * 0.3）
    # Chirp：需要时间维度信息，这里用频谱展宽近似
    bandwidth_hz = freqs_hz[-1] - freqs_hz[0]

    if occupied_bins <= 2:
        itype = InterferenceType.CW
        confidence = min(0.95, 0.7 + inr / 20.0)
    elif occupied_ratio < 0.1:
        itype = InterferenceType.NARROWBAND
        confidence = min(0.90, 0.6 + inr / 25.0)
    elif occupied_ratio > 0.3:
        itype = InterferenceType.WIDEBAND
        confidence = min(0.85, 0.5 + inr / 30.0)
    else:
        itype = InterferenceType.UNKNOWN
        confidence = 0.5

    return itype, confidence, peak_freq, inr


def monitor_gnss_band(
    iq_samples: np.ndarray,
    center_freq_hz: float,
    sample_rate_hz: float,
    band_name: str = "L1",
) -> GNSSBandResult:
    """
    监测单个 GNSS 频带的干扰情况。

    参数：
        iq_samples: IQ 采样数据（复数，已调谐到中心频率）
        center_freq_hz: 中心频率
        sample_rate_hz: 采样率
        band_name: 频带名称

    返回：
        GNSSBandResult
    """
    # 计算功率谱（Welch 方法）
    n = len(iq_samples)
    nfft = min(4096, n)
    if nfft < 256:
        nfft = 256

    # FFT 功率谱
    fft_data = np.fft.fftshift(np.fft.fft(iq_samples[:nfft], nfft))
    psd = np.abs(fft_data) ** 2 / (nfft * sample_rate_hz)
    psd_db = 10 * np.log10(psd + 1e-12)

    # 频率轴
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / sample_rate_hz))
    freqs_hz = freqs + center_freq_hz

    # 噪声基底估计（中位数，抗峰值）
    noise_floor_db = float(np.median(psd_db))

    # 分类
    itype, confidence, peak_freq, inr = classify_interference(
        psd_db, freqs_hz, noise_floor_db
    )

    # 平均功率
    avg_power_db = float(np.mean(psd_db))

    # 峰值
    peak_idx = np.argmax(psd_db)
    peak_power = float(psd_db[peak_idx])

    return GNSSBandResult(
        band_name=band_name,
        center_freq_hz=center_freq_hz,
        bandwidth_hz=sample_rate_hz,
        power_dbm=avg_power_db,
        noise_floor_dbm=noise_floor_db,
        inr_db=inr,
        peak_freq_hz=peak_freq,
        peak_power_dbm=peak_power,
        interference_type=itype,
        confidence=confidence,
    )


def monitor_all_gnss_bands(
    iq_by_band: Dict[str, np.ndarray],
    sample_rate_hz: float,
) -> List[GNSSBandResult]:
    """
    监测所有 GNSS 频带。

    参数：
        iq_by_band: {band_name: iq_samples}，每个频带的IQ数据
        sample_rate_hz: 采样率

    返回：
        各频带监测结果列表
    """
    results = []
    for band_name, iq in iq_by_band.items():
        if band_name in GNSS_BANDS:
            center = GNSS_BANDS[band_name]["center_freq_hz"]
        else:
            center = 0.0
        result = monitor_gnss_band(iq, center, sample_rate_hz, band_name)
        results.append(result)
    return results


def generate_interference_alerts(
    results: List[GNSSBandResult],
    inr_warning_db: float = 10.0,
    inr_critical_db: float = 20.0,
) -> List[InterferenceAlert]:
    """
    从监测结果生成干扰告警。

    参数：
        results: 各频带监测结果
        inr_warning_db: 告警门限（dB）
        inr_critical_db: 严重门限（dB）

    返回：
        干扰告警列表
    """
    alerts = []
    for r in results:
        if r.interference_type == InterferenceType.NONE:
            continue

        if r.inr_db >= inr_critical_db:
            severity = "critical"
        elif r.inr_db >= inr_warning_db:
            severity = "high"
        elif r.inr_db >= 3.0:
            severity = "medium"
        else:
            severity = "low"

        # 处理建议
        if r.interference_type == InterferenceType.CW:
            rec = f"窄带连续波干扰，建议调谐避开 {r.peak_freq_hz/1e6:.3f} MHz，或使用窄带陷波滤波器"
        elif r.interference_type == InterferenceType.NARROWBAND:
            rec = "窄带干扰，建议使用GP全向天线检测方位，切换八木天线测向定位干扰源"
        elif r.interference_type == InterferenceType.WIDEBAND:
            rec = "宽带干扰，可能来自邻道设备或大功率发射机，建议检查周边电磁环境"
        else:
            rec = "检测到未知干扰，建议持续监测并记录频谱数据"

        alerts.append(InterferenceAlert(
            band_name=r.band_name,
            interference_type=r.interference_type.value,
            inr_db=r.inr_db,
            peak_freq_hz=r.peak_freq_hz,
            severity=severity,
            recommendation=rec,
        ))

    return alerts


def interference_direction_finding(
    rssi_by_azimuth: Dict[float, float],
) -> Dict[str, Any]:
    """
    基于 RSSI-方位角数据估算干扰源方向。
    （GP全向天线检测到干扰 → 切换八木天线扫描 → RSSI最强方向即干扰源方向）

    参数：
        rssi_by_azimuth: {方位角度: RSSI 相对读数（dB，单位随 SDR 后端）}

    返回：
        干扰源方向估算
    """
    if not rssi_by_azimuth:
        return {"error": "无数据"}

    angles = np.array([float(a) for a in rssi_by_azimuth.keys()])
    rssi = np.array([float(v) for v in rssi_by_azimuth.values()])

    # 找 RSSI 最强方向
    peak_idx = np.argmax(rssi)
    peak_angle = angles[peak_idx]
    peak_rssi = rssi[peak_idx]

    # 质心法精化（加权平均）
    weights = np.maximum(0, rssi - np.median(rssi))
    if np.sum(weights) > 0:
        refined_angle = np.average(angles, weights=weights)
    else:
        refined_angle = peak_angle

    # 对称性检查（区分主瓣和镜像）
    sorted_angles = np.sort(angles)
    symmetric_angle = (peak_angle + 180) % 360

    return {
        "estimated_direction_deg": round(float(refined_angle), 1),
        "peak_rssi_dbm": round(float(peak_rssi), 1),
        "confidence": "high" if np.max(rssi) - np.median(rssi) > 10 else "medium",
        "note": "八木天线RSSI扫描质心法定位，建议多角度验证",
        "symmetric_check": f"对称方向 {symmetric_angle:.0f}° 需验证排除镜像",
    }


# ============================================================
# 真实串口 GNSS 定位封装（骨架，等真硬件调试）
# ------------------------------------------------------------
# 与上面的 SDR 干扰监测解耦：这里只负责从串口 GNSS 模块读 NMEA，
# 给上层（状态面板 / 天空图）提供一个干净的 get_position()。
# 无真实定位时 source="none"、坐标为 None，绝不造假。
# 解析/串口细节见 mbdsdr_ai/serial_gnss.py。
# ============================================================

from dataclasses import dataclass as _dc
from typing import Optional as _Opt

try:
    from .serial_gnss import SerialGNSSReader
except Exception as e:  # pragma: no cover - 包外直接运行/缺 pyserial 时降级
    logger.debug("相对导入 SerialGNSSReader 失败，改按包外路径导入: %s", e)
    try:
        from serial_gnss import SerialGNSSReader  # type: ignore
    except Exception as e2:  # pragma: no cover - 两条路都失败即无串口能力
        logger.warning("GNSS 串口读取器不可用（pyserial 缺失或模块未安装）: %s", e2)
        SerialGNSSReader = None  # type: ignore


@_dc
class GNSSPosition:
    """一次真实 GNSS 定位快照。无数据时 source='none'、坐标为 None。"""
    source: str = "none"            # "real" / "none"
    lat: _Opt[float] = None
    lon: _Opt[float] = None
    alt: _Opt[float] = None
    sats: _Opt[int] = None
    hdop: _Opt[float] = None
    # NMEA GGA 第 6 字段（1=GPS / 4=RTK固定 / 5=RTK浮动 / 6=DR…）。
    # 缺测给 None、接收机明确报 0 也给 0：两件事不能混。丢了它，上层只能
    # 一律当「已定位」，普通 GPS 与 RTK 固定解看起来一模一样。
    fix_quality: _Opt[int] = None
    # NMEA GSA 的 mode2（1=无 / 2=2D / 3=3D）；没收到 GSA 时为 None。
    # 2D 解没有高程约束，展示层据此把「高度」降级说明——丢了它就只能当 3D。
    fix_type: _Opt[int] = None
    speed: _Opt[float] = None       # km/h
    course: _Opt[float] = None       # 度
    utc_time: _Opt[str] = None
    # 完整 UTC（ISO-8601，带 UTC 时区）与 ddmmyy 日期；只有 hhmmss 时为 None。
    # 授时链据此判断"能不能锚定日期"，不许拿当天日期硬拼。
    utc_datetime: _Opt[str] = None
    date: _Opt[str] = None
    # 天线状态：由 GPTXT 明文告警解析而来；没收到明确状态时为 unknown。
    antenna: str = "unknown"         # "open" / "short" / "ok" / "unknown"
    antenna_text: _Opt[str] = None
    timestamp: _Opt[float] = None


def _publish_runtime_fix(fix: Dict[str, Any]) -> None:
    """把**原始 fix 字典**交给进程级运行时数据源（时间/站址/快照）。

    接线点：``RealGNSSMonitor.get_position()`` 是桌面每秒轮询的**单一入口**
    （``desktop/main_window._poll_gnss``），在这里发布是为了不改 UI 轮询代码。
    数据仍来自同一个 reader 的 ``get_fix()``——这不是第二套数据源。
    这里刻意做**延迟 import**，避免 ``gnss_monitor`` 与 ``runtime_sources``
    在模块加载期互相依赖；任何失败（模块缺失、时间引擎异常等）都吞掉，
    绝不影响 ``get_position()`` 的返回值。
    """
    try:
        try:
            from .runtime_sources import get_runtime_sources
        except ImportError:  # 包外直接运行时降级
            from runtime_sources import get_runtime_sources  # type: ignore
        get_runtime_sources().record_fix(fix)
    except Exception as e:
        # 发布失败不影响 get_position() 的返回值（本函数就该吞），但必须留痕：
        # 否则「GNSS 有 fix 而运行时源没更新」会永远查不到原因。
        logger.debug("GNSS fix 发布到运行时源失败（本次不更新）: %s", e)


class RealGNSSMonitor:
    """封装 SerialGNSSReader，向上层暴露 get_position()。

    用法::
        m = RealGNSSMonitor()
        m.start()                  # auto_detect；找不到设备也不崩
        m.start("COM10", 9600)     # Windows 下显式指定 CH340 串口号/波特率
        pos = m.get_position()     # GNSSPosition；无 fix 时 source="none"
        m.stop()

    三种 UI 状态由 is_connected() + get_position() 共同判定：
      - ``is_connected()==False``                 → 串口未开（显示“未连接”）；
      - 已连接但 ``pos.lat is None``               → 正在搜星（显示“搜索中/N 星”）；
      - 已连接且 ``pos.lat`` 有值                   → 已定位。
    """

    def __init__(self, port: Optional[str] = None, baudrate: Optional[int] = None):
        self.port = port
        self.baudrate = baudrate
        self._reader = SerialGNSSReader() if SerialGNSSReader is not None else None
        self._started = False
        self.last_stop_error: Optional[str] = None
        # 防重入：运行时快照可能回读 get_position()，避免发布 → 快照 → 发布
        # 无限递归。也记录上次是否发布过 real fix，用于"断开"边沿。
        self._publishing = False
        self._published_real = False

    def start(self, port: Optional[str] = None,
              baudrate: Optional[int] = None) -> bool:
        """打开串口并启动后台 NMEA 读取线程。

        - ``port`` 为 None / 空串时走 ``SerialGNSSReader.auto_detect()`` 自动扫描；
          Windows 下可传 "COM10"（CH340 USB 转串口 GNSS 接收器）。
        - ``baudrate`` 默认 9600（ATGM336H / u-blox NEO-M8N 默认波特率）。
        - 找不到设备 / 端口被占用 / 无权限时返回 False，不抛异常、不崩 UI。
        """
        if self._reader is None:
            self._started = False
            return False
        p = port if port is not None else self.port
        b = baudrate if baudrate is not None else self.baudrate
        # 空串 / 纯空格视为“未指定”→ auto_detect
        if isinstance(p, str) and p.strip() == "":
            p = None
        try:
            self._started = bool(self._reader.start(p, b))
        except Exception as e:  # noqa: BLE001 - 启动失败由返回值暴露
            logger.debug("GNSS reader.start() 抛错，按启动失败返回: %s", e)
            self._started = False
        if self._started:
            self.last_stop_error = None
            # 记**实际生效**的口/波特率：自动探测时 p 是 None，UI 拿
            # self.port 显示"自动识别"等于没告诉用户连到哪儿。
            self.port = getattr(self._reader, "port", None) or p
            self.baudrate = getattr(self._reader, "baudrate", None) or b
        return self._started

    def stop(self) -> bool:
        """停止读取；返回 False 表示关闭超时或失败，不可宣称已释放。"""
        stopped = True
        if self._reader is not None:
            try:
                result = self._reader.stop()
                # 旧 reader/测试替身可能没有返回值；None 沿用历史成功语义。
                stopped = result is not False
                if stopped:
                    self.last_stop_error = None
                else:
                    self.last_stop_error = (
                        getattr(self._reader, "last_stop_error", None)
                        or "GNSS reader shutdown is unconfirmed")
            except Exception as exc:  # noqa: BLE001 - 失败由状态暴露
                stopped = False
                self.last_stop_error = f"{type(exc).__name__}: {exc}"
        else:
            self.last_stop_error = None
        self._started = False
        return stopped

    @property
    def is_connected(self) -> bool:
        """串口是否真正打开且在读 NMEA（后台读线程维护状态）。

        拔线 / 长时间无数据时由 reader 内部置 False 并重连；这里只读不阻塞。
        reader 不可用 / 异常时一律返回 False，绝不向上抛。
        """
        if self._reader is None:
            return False
        try:
            return bool(self._reader.is_connected())
        except Exception as e:  # noqa: BLE001 - 状态读取只读不抛
            logger.debug("读取 GNSS 连接态失败，按未连接返回: %s", e)
            return False

    @property
    def reader_available(self) -> bool:
        """底层串口读取器是否可用（False = 缺 pyserial 等依赖，重试也不会成功）。"""
        return self._reader is not None

    @property
    def started(self) -> bool:
        """本次会话是否已调用过 start()（不管底层串口当前是否在线）。"""
        return self._started

    @property
    def last_error(self) -> Optional[str]:
        """最近一次打开/读取失败原因（reader 未提供或正常时为 None）。"""
        if self._reader is None:
            return None
        try:
            value = getattr(self._reader, "last_error", None)
            return str(value) if value else None
        except Exception:
            return None

    def get_position(self) -> GNSSPosition:
        """返回最新定位。无串口/无 fix 时 source='none'，坐标全 None。

        这是桌面每秒轮询的**单一入口**（``main_window._poll_gnss``）：real fix
        会顺带 best-effort 发布给 ``runtime_sources``，让时间引擎/站址/快照
        与状态面板、天空图看到同一份数据，不必在 ``main_window`` 里二次转发。
        """
        if self._reader is None:
            return GNSSPosition(source="none")
        try:
            fix = self._reader.get_fix()
        except Exception as e:  # noqa: BLE001 - 读定位失败按丢失处理
            logger.debug("读取 GNSS fix 失败，按无定位处理: %s", e)
            self._publish_lost()
            return GNSSPosition(source="none")
        if not fix or fix.get("source") != "real":
            self._publish_lost()
            return GNSSPosition(source="none")
        pos = GNSSPosition(
            source="real",
            lat=fix.get("latitude"),
            lon=fix.get("longitude"),
            alt=fix.get("altitude_m"),
            sats=fix.get("satellites"),
            hdop=fix.get("hdop"),
            fix_quality=fix.get("fix_quality"),
            fix_type=fix.get("fix_type"),
            speed=fix.get("speed_kmh"),
            course=fix.get("course_deg"),
            utc_time=fix.get("utc_time"),
            utc_datetime=fix.get("utc_datetime"),
            date=fix.get("date"),
            antenna=str(fix.get("antenna") or "unknown").strip().lower()
            or "unknown",
            antenna_text=fix.get("antenna_text"),
            timestamp=fix.get("timestamp"),
        )
        self._publish_fix(fix)
        return pos

    def _publish_fix(self, fix: Dict[str, Any]) -> None:
        """发布一次 fix（best-effort）；``_publishing`` 防快照回读造成递归。"""
        if self._publishing:
            return
        self._publishing = True
        try:
            payload = dict(fix)
            # reader 的 fix 字典只带观测，不带「从哪个串口来的」。不补这一项，
            # 一旦有 fix，快照会走 _read_fix_record 并把 port 显示成 null
            # ——连接着却报不出端口，与 connected=true 自相矛盾。
            if (str(payload.get("source") or "") == "real"
                    and payload.get("port") is None and self.port):
                payload["port"] = self.port
            _publish_runtime_fix(payload)
            self._published_real = str(fix.get("source") or "") == "real"
        finally:
            self._publishing = False

    def _publish_lost(self) -> None:
        """real → none 的**边沿**发布一次“未连接”，不每轮重复回退。

        复用 ``record_fix`` 的既有语义：时间回系统时钟、站址恢复接线前的手动/
        配置值（不标 gnss），用户手填站址不会被清掉。只在从 real 变为无 fix
        的那一次调用，既让快照如实反映断开，又避免每秒重置。
        """
        if not self._published_real:
            return
        self._publish_fix({"source": "none", "connected": False})

    # -- 天空图卫星分布（GSV/GSA）透传 -------------------------------------
    def get_gsv_frames(self):
        """透传 reader.get_gsv_frames()：各星座最新可见卫星列表；无数据 []。"""
        if self._reader is None:
            return []
        try:
            return self._reader.get_gsv_frames()
        except Exception as e:  # noqa: BLE001 - 天空图数据缺失按空表返回
            logger.debug("读取 GNSS GSV 帧失败，按空表返回: %s", e)
            return []

    def get_last_rmc(self):
        """最近一条原始 RMC 语句；无串口/未收到返回 None。

        用途单一：给"授时状态"判断 A/V 标志位。**不要**拿它当定位来源
        （定位走 ``get_position()``，那里才是融合后的最新 fix）。
        """
        if self._reader is None:
            return None
        try:
            return self._reader.get_last_rmc()
        except Exception as e:  # noqa: BLE001 - 授时判定降级为无 RMC
            logger.debug("读取最近 RMC 失败，按无数据返回: %s", e)
            return None

    def get_gsa(self):
        """透传 reader.get_gsa()：最新 GSA（used 卫星 / 定位模式）；无数据 None。"""
        if self._reader is None:
            return None
        try:
            return self._reader.get_gsa()
        except Exception as e:  # noqa: BLE001 - GSA 缺失按无数据返回
            logger.debug("读取 GNSS GSA 失败，按无数据返回: %s", e)
            return None
