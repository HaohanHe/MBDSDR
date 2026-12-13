# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 真实日月行星位置模块
=====================================
依据公开天文历表与行星位置方法，用 skyfield/astropy 独立实现。

采用的公开天文要点：
- 太阳在日心系原点；地心太阳位置 = -地球日心位置。
- 行星位置优先用 JPL 数值星历（DE4xx 系列）；星历不可用时回退到
  VSOP87 级数展开 / 月球简化理论。
- 地球位置 = EMB（地月质心） - 月球位置 * mu_m/(1+mu_m)（mu_m≈0.0123）。
- 月球位置可用 ELP2000-82B 理论。
- J2000 地心赤道矢量 = (行星日心 - 观测者日心 + 光行差修正)。
- 月相被照亮比例 = 0.5 * (1 - cos(日月距角))；月处相位角 ≈ 180° - 距角。
- 行星被照亮比例 = 0.5 * (1 + cos(相位角))；相位角由日-行星-地球三边
  余弦定理给出（cos χ = (r_helio² + Δ² - R²) / (2 · r_helio · Δ)）。
- 光行时修正：lightTimeDays = 距离_AU / (光速_km/s * 86400)，
  再按 t - lightTime 重算位置；光行差修正 = lightTime * 观测者速度。

本模块用 skyfield（JPL DE421 星历）作为首选后端——比手写 VSOP87 级数更可靠、
精度更高；当 .bsp 星历不可用时，自动 fallback 到 astropy builtin
（其内部即 VSOP87 级数 + 月球简化理论）。

时间参数兼容 new_spacetime.py TimeEngine：接受 skyfield Time、unix 时间戳、
datetime 或 JD。

Stellarium 仅作为技术参考与致谢，本模块未包含其源代码。
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import threading
import time as _time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# ── 常量 ──────────────────────────────────────────────

AU_KM = 149597870.7          # 1 AU 公里数（IAU）
SPEED_OF_LIGHT_KM_S = 299792.458
J2000_JD = 2451545.0

# ── de421.bsp 星历自动下载 ──────────────────────────────
# JPL DE421 星历：覆盖 1900-2050，行星位置亚角秒级精度。
# 缓存目录与官方下载地址。下载在后台 daemon 线程进行，不阻塞导入/GUI。
EPHEMERIS_DIR = os.path.expanduser("~/.mbdsdr/ephemeris")
DE421_FILENAME = "de421.bsp"
DE421_PATH = os.path.join(EPHEMERIS_DIR, DE421_FILENAME)
DE421_URL = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de421.bsp"
DE421_URL_MIRROR = "https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de421.bsp"
# 完整 de421.bsp 约 17MB；小于 10MB 视为不完整/损坏。
DE421_MIN_BYTES = 10 * 1024 * 1024

# 各后端精度标注（arcsec = 角秒）。
# - de421_bsp : JPL 数值星历，行星位置亚角秒级 (< 0.1 arcsec)，月球约 0.01 arcsec。
# - vsop87    : VSOP87 级数 + 月球简化理论，太阳 ~1 arcsec，月球 ~10 arcsec。
_BACKEND_PRECISION = {
    "de421_bsp": "DE421 数值星历: 行星位置 <0.1 arcsec (亚角秒), 月球 ~0.01 arcsec",
    "vsop87_astropy": "VSOP87 级数回退: 太阳 ~1 arcsec, 月球 ~10 arcsec",
    "none": "无可用历表",
}

# 行星名 → skyfield/astropy 名称映射
_PLANET_NAMES = {
    "mercury":   ("mercury",   "水星"),
    "venus":     ("venus",     "金星"),
    "earth":     ("earth",     "地球"),
    "mars":      ("mars",      "火星"),
    "jupiter":   ("jupiter",   "木星"),
    "saturn":    ("saturn",    "土星"),
    "uranus":    ("uranus",    "天王星"),
    "neptune":   ("neptune",   "海王星"),
}

# 太阳角半径（度）在 1 AU 处：约 16.0' = 0.2667°
_SUN_ANGULAR_RADIUS_AT_1AU_DEG = 0.26667
# 月球角半径（度）在平均距离 384400 km 处：约 16.0'
_MOON_ANGULAR_RADIUS_MEAN_DEG = 0.2513

# ── 数据结构 ──────────────────────────────────────────

@dataclass
class BodyPosition:
    """天体位置结果。"""
    name: str
    ra_deg: float          # 赤经（度，J2000/视）
    dec_deg: float         # 赤纬（度）
    az_deg: float          # 方位角（度，0=北，顺时针）
    alt_deg: float         # 仰角（度）
    distance_au: Optional[float] = None   # 距离（AU）
    distance_km: Optional[float] = None   # 距离（公里）
    phase_angle_deg: Optional[float] = None   # 相位角（度，太阳-天体-观测者夹角）
    illumination: Optional[float] = None       # 被照亮比例 [0,1]
    angular_diameter_deg: Optional[float] = None  # 角直径（度）
    backend: str = "unknown"   # "de421_bsp" / "vsop87_astropy[回退]" / "none"
    precision: str = ""        # 当前后端精度说明（arcsec）

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "ra_deg": round(self.ra_deg, 6),
            "dec_deg": round(self.dec_deg, 6),
            "az_deg": round(self.az_deg, 4),
            "alt_deg": round(self.alt_deg, 4),
            "distance_au": round(self.distance_au, 8) if self.distance_au is not None else None,
            "distance_km": round(self.distance_km, 2) if self.distance_km is not None else None,
            "phase_angle_deg": round(self.phase_angle_deg, 3) if self.phase_angle_deg is not None else None,
            "illumination": round(self.illumination, 4) if self.illumination is not None else None,
            "angular_diameter_deg": round(self.angular_diameter_deg, 4) if self.angular_diameter_deg is not None else None,
            "backend": self.backend,
            "precision": self.precision,
        }


@dataclass
class GroundStation:
    """地面站（观测者位置）。"""
    latitude_deg: float
    longitude_deg: float
    height_m: float = 0.0

    @classmethod
    def from_observer(cls, obs: Any) -> "GroundStation":
        """从 astronomy.Observer 构造。"""
        return cls(
            latitude_deg=float(obs.latitude_deg),
            longitude_deg=float(obs.longitude_deg),
            height_m=float(obs.height_m),
        )


# ── de421.bsp 下载与加载 ──────────────────────────────

def _file_valid(path: str) -> bool:
    """检查本地缓存 .bsp 是否存在且大小达标（> 10MB）。"""
    try:
        return os.path.isfile(path) and os.path.getsize(path) >= DE421_MIN_BYTES
    except OSError:
        return False


def _network_disabled() -> bool:
    """与 TLE 链路同一离线门（叶子模块 net_policy，无反向依赖）。"""
    try:
        from .net_policy import network_disabled
    except ImportError:  # 独立脚本运行
        from net_policy import network_disabled
    return network_disabled()


def download_de421(timeout: int = 60) -> Optional[str]:
    """下载（或复用本地缓存）de421.bsp，返回本地路径；失败返回 None，不抛异常。

    - 若 ``~/.mbdsdr/ephemeris/de421.bsp`` 已存在且 > 10MB，直接返回路径（不重复下载）。
    - 否则下载到同目录的 ``.part`` 临时文件，成功后原子重命名为 ``de421.bsp``。
    - 主地址失败自动尝试镜像；任意异常都会清理临时文件并返回 None。
    - ``timeout`` 为单条连接超时（秒），默认 60s；DNS/连接阶段另有 5s 墙钟余量。

    ``MBDSDR_OFFLINE=1`` 时：本地缓存仍可直接复用（离线可用）；无缓存则
    **不发起任何请求**，返回 None——由调用方如实报告「降级到本地近似历表」。
    """
    os.makedirs(EPHEMERIS_DIR, exist_ok=True)
    target = os.path.join(EPHEMERIS_DIR, DE421_FILENAME)

    # 缓存命中：直接返回（离线也成立）
    if _file_valid(target):
        return target

    if _network_disabled():
        return None

    tmp = target + ".part"
    headers = {"User-Agent": "mbdsdr-ephemeris/1.0 (+https://github.com)"}
    for url in (DE421_URL, DE421_URL_MIRROR):
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
            req = urllib.request.Request(url, headers=headers)
            # 硬截止覆盖 DNS 阶段：urllib 的 timeout 不管 getaddrinfo
            try:
                from .orbit import _bounded_urlopen
            except ImportError:  # 独立脚本运行
                from orbit import _bounded_urlopen
            resp = _bounded_urlopen(req, float(timeout), float(timeout) + 5.0)
            with resp, open(tmp, "wb") as f:
                shutil.copyfileobj(resp, f, length=1024 * 256)
            # 下载完整性校验
            if not _file_valid(tmp):
                raise IOError(
                    f"下载文件过小: {os.path.getsize(tmp) if os.path.exists(tmp) else 0} bytes"
                )
            os.replace(tmp, target)  # 原子重命名
            return target
        except Exception as e:
            # 多地址回退：每个地址失败都要能看出是网络、校验还是写盘，
            # 否则最终只表现为「下载失败」四个字。
            logger.debug("DE421 从 %s 下载失败，尝试下一个地址: %s", url, e)
            # 清理临时文件，继续尝试下一个地址
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            continue
    return None


def load_de421_bsp(path: str) -> Optional["_EphemerisHandle"]:
    """加载 .bsp 星历，返回统一句柄；失败返回 None。

    优先用 skyfield（完整视位置/光行差/章动处理）；skyfield 不可用时
    退到 jplephem 直接读 SPK（仅 ICRS 地心矢量，精度仍为亚角秒，但
    不做大气/光行差修正）。
    """
    handle = _EphemerisHandle()
    try:
        from skyfield.api import Loader
        loader = Loader(os.path.dirname(path) or EPHEMERIS_DIR)
        eph = loader(os.path.basename(path))
        ts = loader.timescale()
        handle.engine = "skyfield"
        handle.ts = ts
        handle.eph = eph
        for key in ("sun", "moon", "mercury", "venus", "mars",
                    "jupiter", "saturn", "earth"):
            # skyfield 1.54 起 de421 的外行星只剩质心名（"jupiter barycenter"），
            # 1.53 会把 "jupiter" 自动解析到质心。按"本名 → 质心名"双键探测，
            # 两个版本通吃，不写死版本号。
            for name in (key, f"{key} barycenter"):
                try:
                    handle.planets[key] = eph[name]
                    break
                except Exception as e:
                    logger.debug("星历缺少天体键 %s（试 %s）: %s", key, name, e)
                    continue
        return handle
    except Exception as e:
        # skyfield 路线整体失败时仍会尝试 jplephem：这里留痕，
        # 避免「两条路线都失败」只剩最后一条的日志。
        logger.debug("skyfield 加载星历 %s 失败，改用 jplephem: %s", path, e)

    # fallback: jplephem 直接加载
    try:
        from jplephem.spk import SPK
        handle.engine = "jplephem"
        handle.spk = SPK.open(path)
        return handle
    except Exception as e:
        # 星历打不开会让所有天体位置降级，调用方有权知道是路径/格式/依赖哪一类。
        logger.warning("打开星历 %s 失败：%s: %s", path, type(e).__name__, e)
        return None


# NAIF 整数天体 ID（jplephem 直接读 SPK 时使用）
_JPLEPHEM_IDS = {
    "sun": 10, "mercury": 1, "venus": 2, "earth": 399,
    "mars": 4, "jupiter": 5, "saturn": 6, "uranus": 7, "neptune": 8,
    "moon": 301,
}


# ── 后端懒加载 ─────────────────────────────────────────

@dataclass
class _EphemerisHandle:
    """一次成功加载后的星历句柄（引擎无关）。"""
    engine: Optional[str] = None     # "skyfield" | "jplephem"
    ts: Any = None                   # skyfield timescale
    eph: Any = None                  # skyfield ephemeris
    planets: Dict[str, Any] = field(default_factory=dict)
    spk: Any = None                  # jplephem SPK


class _EphemerisBackend:
    """统一的历表后端封装。

    启动流程（不阻塞）：
      1. 若本地 ``~/.mbdsdr/ephemeris/de421.bsp`` 已存在且完整，立即加载为高精度后端；
      2. 否则先用 astropy builtin（VSOP87 级数）初始化可用后端，同时在 daemon 线程
         后台下载 de421.bsp；下载完成后通过 :meth:`_hot_swap_to_bsp` 热切换到高精度。

    后端名 :pyattr:`backend_name`：
      - ``de421_bsp``            : JPL DE421 数值星历（亚角秒精度）
      - ``vsop87_astropy[回退]`` : VSOP87 级数回退（太阳 ~1'', 月球 ~10''）
      - ``none``                  : 无可用历表
    """

    def __init__(self, auto_download: bool = True) -> None:
        self.kind: str = "none"          # "de421_bsp" | "vsop87_astropy" | "none"
        self._engine: Optional[str] = None
        self._handle: Optional[_EphemerisHandle] = None
        self._astropy = None             # astropy 模块引用
        self._lock = threading.RLock()
        self._download_thread: Optional[threading.Thread] = None
        self.last_download_error: str = ""   # 下载失败/离线原因（供诊断与 UI）
        self._init()
        if auto_download:
            self._maybe_start_background_download()

    # -- 初始化 ----------------------------------------------------

    def _init(self) -> None:
        # 1) 本地已有完整 de421.bsp → 直接加载高精度
        if _file_valid(DE421_PATH):
            handle = load_de421_bsp(DE421_PATH)
            if handle is not None:
                self._apply_handle(handle)
                return
        # 2) fallback: astropy builtin（VSOP87 级数，离线可用）
        self._init_astropy()

    def _init_astropy(self) -> None:
        try:
            import astropy
            import astropy.coordinates
            import astropy.units
            from astropy.time import Time as AstropyTime
            self._astropy = {
                "coord": astropy.coordinates,
                "units": astropy.units,
                "Time": AstropyTime,
            }
            with astropy.coordinates.solar_system_ephemeris.set("builtin"):
                t = AstropyTime("2025-01-01T00:00:00")
                astropy.coordinates.get_body("sun", t)
            self.kind = "vsop87_astropy"
        except Exception as e:
            # kind 从 "vsop87_astropy" 掉到 "none" 会影响所有日/月位置，
            # 必须记下是哪一类失败（未装 astropy / 版本不兼容 / 数据不可用）。
            logger.debug("astropy 太阳系星历不可用，降级到内置近似: %s", e)
            self.kind = "none"
            self._astropy = None

    def _apply_handle(self, handle: _EphemerisHandle) -> None:
        """原子地切换到 .bsp 句柄（持锁）。"""
        with self._lock:
            self._handle = handle
            self._engine = handle.engine
            # 兼容旧引用，供 _position_skyfield 使用
            self._sf_ts = handle.ts
            self._sf_eph = handle.eph
            self._sf_planets = handle.planets
            self.kind = "de421_bsp"

    # -- 后台下载与热切换 ------------------------------------------

    def _maybe_start_background_download(self) -> None:
        """若本地无 de421.bsp，启动 daemon 线程后台下载（不阻塞）。

        离线模式下**不启动线程**：无本地星历就用本地近似历表，并把「缺
        de421.bsp + 当前精度」写进 ``last_download_error`` 供 UI/诊断展示。
        """
        with self._lock:
            if self.kind == "de421_bsp":
                return  # 已有高精度后端，无需下载
            if self._download_thread is not None and self._download_thread.is_alive():
                return
            if _network_disabled():
                if not self.last_download_error:
                    self.last_download_error = (
                        "离线模式（MBDSDR_OFFLINE）：本地无 de421.bsp，未发起下载；"
                        "高精度星历不可用，已用本地近似历表（太阳 ~1″、月球 ~10″）")
                return
            th = threading.Thread(
                target=self._download_worker,
                name="de421-download",
                daemon=True,   # 程序退出时不阻塞、不报错
            )
            self._download_thread = th
        th.start()

    def _download_worker(self) -> None:
        try:
            path = download_de421()
        except Exception as e:  # noqa: BLE001 - 后台线程绝不炸进程
            self.last_download_error = f"de421 下载异常（{type(e).__name__}: {e}）"
            path = None
        if not path:
            if not self.last_download_error:
                self.last_download_error = (
                    "de421.bsp 下载失败（网络不可达或校验不通过），沿用本地近似历表")
            return  # 下载失败：保持当前回退后端，不抛异常
        try:
            handle = load_de421_bsp(path)
        except Exception as e:
            # 下载成功但加载失败：文件可能损坏/格式不对，必须留痕。
            logger.debug("下载到 %s 但加载星历失败: %s", path, e)
            handle = None
        if handle is not None:
            self._hot_swap_to_bsp(handle)

    def _hot_swap_to_bsp(self, handle: Optional[_EphemerisHandle] = None) -> None:
        """后台下载完成后调用，把后端从回退热切换到 de421.bsp。

        不传 handle 时会从 :data:`DE421_PATH` 重新加载。
        """
        if handle is None:
            if not _file_valid(DE421_PATH):
                return
            handle = load_de421_bsp(DE421_PATH)
        if handle is not None:
            self._apply_handle(handle)

    # -- 对外属性 --------------------------------------------------

    @property
    def available(self) -> bool:
        """当前是否有高精度（或回退）历表可用。"""
        return self.kind != "none"

    @property
    def backend_name(self) -> str:
        """当前后端名：de421_bsp / vsop87_astropy[回退] / none。"""
        with self._lock:
            if self.kind == "de421_bsp":
                return "de421_bsp"
            if self.kind == "vsop87_astropy":
                return "vsop87_astropy[回退]"
            return "none"

    @property
    def precision_note(self) -> str:
        return _BACKEND_PRECISION.get(self.kind, _BACKEND_PRECISION["none"])

    @property
    def download_in_progress(self) -> bool:
        t = self._download_thread
        return t is not None and t.is_alive()


_backend: Optional[_EphemerisBackend] = None


def _get_backend() -> _EphemerisBackend:
    global _backend
    if _backend is None:
        _backend = _EphemerisBackend()
    return _backend


# ── 时间/站址归一化 ────────────────────────────────────

def _normalize_time(t: Any) -> Tuple[float, Any]:
    """
    把多种时间输入归一化为 (unix_seconds, astropy_Time_or_None)。

    接受：
    - float/int: unix 时间戳
    - datetime (aware): 直接用
    - datetime (naive): 当作 UTC
    - skyfield Time: 取 .utc_iso 或 .tt
    - JD (float > 2400000): 当作儒略日
    """
    if t is None:
        return _time.time(), None

    # skyfield Time
    if hasattr(t, "utc_iso"):
        try:
            dt = t.utc_datetime()
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp(), None
        except Exception as e:
            # 掉到后面的分支会改用 utc_iso/tt 解析：口径变了要留痕。
            logger.debug("skyfield Time.utc_datetime() 失败，改走备用解析: %s", e)

    # datetime
    if isinstance(t, datetime):
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return t.timestamp(), None

    # 数值
    if isinstance(t, (int, float)):
        v = float(t)
        # JD 判断：儒略日典型范围 2400000~2500000（≈2.4e6）；
        # unix 时间戳 ≈1.7e9。阈值取 1e8 区分两者。
        if 2000000.0 <= v <= 3000000.0:
            unix = (v - 2440587.5) * 86400.0
            return unix, None
        return v, None

    raise TypeError(f"不支持的时间类型: {type(t)}")


def _normalize_station(station: Any) -> GroundStation:
    """归一化地面站输入。"""
    if isinstance(station, GroundStation):
        return station
    # astronomy.Observer
    if hasattr(station, "latitude_deg") and hasattr(station, "longitude_deg"):
        return GroundStation.from_observer(station)
    # (lat, lon) 或 (lat, lon, elev)
    if isinstance(station, (tuple, list)):
        lat = float(station[0])
        lon = float(station[1])
        elev = float(station[2]) if len(station) > 2 else 0.0
        return GroundStation(lat, lon, elev)
    # dict
    if isinstance(station, dict):
        return GroundStation(
            latitude_deg=float(station.get("latitude_deg", station.get("lat", 0.0))),
            longitude_deg=float(station.get("longitude_deg", station.get("lon", 0.0))),
            height_m=float(station.get("height_m", station.get("elev_m", 0.0))),
        )
    raise TypeError(f"不支持的地面站类型: {type(station)}")


def _make_topos(station: GroundStation):
    """skyfield Topos 构造的版本兼容层。

    skyfield 1.53 的 kwarg 名是 latitude_deg/longitude_deg，1.54 起改名为
    latitude_degrees/longitude_degrees（旧名直接移除，报 TypeError）。
    CI 钉 1.53、开发机可能是 1.54——按签名探测而非写死版本号：先试新名，
    TypeError 再回退旧名，两个版本都真跑通，绝不 mock。
    """
    from skyfield.api import Topos

    try:
        return Topos(
            latitude_degrees=station.latitude_deg,
            longitude_degrees=station.longitude_deg,
            elevation_m=station.height_m,
        )
    except TypeError:
        return Topos(
            latitude_deg=station.latitude_deg,
            longitude_deg=station.longitude_deg,
            elevation_m=station.height_m,
        )


# ── skyfield 后端实现 ──────────────────────────────────

def _position_skyfield(body_key: str, t_unix: float,
                       station: GroundStation) -> Optional[BodyPosition]:
    be = _get_backend()
    if be._engine != "skyfield":
        return None

    ts = be._sf_ts
    eph = be._sf_eph
    body = be._sf_planets.get(body_key)
    if body is None:
        return None

    # unix → skyfield Time
    t = ts.utc(datetime.fromtimestamp(t_unix, tz=timezone.utc))
    observer = eph["earth"] + _make_topos(station)

    # astrometric().apparent() 给出视位置（含光行差、章动、岁差）
    astrometric = observer.at(t).observe(body)
    apparent = astrometric.apparent()
    ra_deg, dec_deg, distance_au = apparent.radec()
    ra_deg = ra_deg._degrees
    dec_deg = dec_deg._degrees
    distance_au = float(distance_au.au)

    # Alt/Az。skyfield 1.53 的 altaz() 返回带 .alt/.az 的命名元组，1.54 起
    # 是裸 tuple——统一用解包口径（与 sat_passes.py 既有写法一致，双版本通吃）。
    alt, az, _dist = apparent.altaz()
    alt_deg = float(alt.degrees)
    az_deg = float(az.degrees)

    # 距离公里
    distance_km = distance_au * AU_KM

    return BodyPosition(
        name=body_key,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        az_deg=az_deg,
        alt_deg=alt_deg,
        distance_au=distance_au,
        distance_km=distance_km,
        backend="de421_bsp",
    )


def moon_illum_from_elongation(elong_deg: float) -> float:
    """月相被照亮比例：illum = 0.5 * (1 - cos(日月距角))。

    距角 = 从地球看「太阳—月球」的角距：0°=新月，90°=上下弦，180°=满月。
    月处相位角 ≈ 180° - 距角（三角近似；月球距离变化带来的误差远小于 0.1°）。
    这是本仓**唯一**一处月相照度实现，三个历表后端都调用它。
    """
    elong = max(0.0, min(180.0, float(elong_deg)))
    return 0.5 * (1.0 - math.cos(math.radians(elong)))


def moon_phase_angle_from_elongation(elong_deg: float) -> float:
    """月处相位角（度）≈ 180° - 日月距角。"""
    return 180.0 - max(0.0, min(180.0, float(elong_deg)))


def _moon_phase_from_elongation(elong_deg: float) -> Tuple[float, float]:
    """距角 → (月处相位角, 被照亮比例)。三个后端共用的唯一换算入口。"""
    elong = max(0.0, min(180.0, float(elong_deg)))
    return (moon_phase_angle_from_elongation(elong),
            moon_illum_from_elongation(elong))


def _planet_cos_phase(r_helio_au: float, delta_au: float,
                      r_sun_au: float) -> float:
    """行星相位角余弦：日-行星-地球三角形的余弦定理。

    三边：SP = ``r_helio_au``（日心到行星）、PE = ``delta_au``（行星到
    地球/观测者）、SE = ``r_sun_au``（日心到地球）。相位角 χ 是行星处
    ∠SPE：``cos χ = (r_helio² + Δ² - R²) / (2 · r_helio · Δ)``。

    历史缺陷（2026-11-05 修）：旧实现把 ``r_p`` 与 ``r_geo`` 都填成地心
    距离，三角形退化成 ``cos χ = R/(2Δ)``——内行星（Δ<R/2）被夹到 1
    （恒报满相），外行星（Δ>R/2）报 0.53–0.87 的假「半亮」。
    本函数要求三个边长都为正（退化立即报错，不静默兜底）。
    这是本仓**唯一**一处行星相位几何，三个历表后端都调它。
    """
    for label, value in (("r_helio", r_helio_au), ("delta", delta_au),
                         ("r_sun", r_sun_au)):
        if not (float(value) > 0.0):
            raise ValueError(f"三角形边长必须为正：{label}={value}")
    cos_chi = (r_helio_au * r_helio_au + delta_au * delta_au
               - r_sun_au * r_sun_au) / (2.0 * r_helio_au * delta_au)
    # 三边近共线时余弦可能越界 1e-9，夹到定义域 [-1, 1]（几何定义域，非数值补丁）
    return max(-1.0, min(1.0, cos_chi))


def planet_phase_angle_from_geometry(r_helio_au: float, delta_au: float,
                                     r_sun_au: float) -> float:
    """行星相位角（度）：χ = acos(cos χ)，χ=0 全亮、χ=180° 全暗。"""
    return math.degrees(math.acos(_planet_cos_phase(r_helio_au, delta_au,
                                                    r_sun_au)))


def planet_illum_from_geometry(r_helio_au: float, delta_au: float,
                               r_sun_au: float) -> float:
    """行星被照亮比例：``illum = 0.5 * (1 + cos χ)``。

    与月相家族同名同规格：唯一实现，三后端共用。注意符号是 **+cos**——
    行星相位角 0° 时全亮（如外行星合日/冲日近共线），与月相（距角 0°
    为新月、用 1-cos）语义相反。
    """
    return 0.5 * (1.0 + _planet_cos_phase(r_helio_au, delta_au, r_sun_au))


def _planet_phase_from_geometry(r_helio_au: float, delta_au: float,
                                r_sun_au: float) -> Tuple[float, float]:
    """三边 → (相位角, 被照亮比例)。三后端共用的唯一换算入口。"""
    return (planet_phase_angle_from_geometry(r_helio_au, delta_au, r_sun_au),
            planet_illum_from_geometry(r_helio_au, delta_au, r_sun_au))


def _moon_phase_skyfield(t_unix: float, station: GroundStation,
                         moon_pos: BodyPosition) -> Tuple[float, float]:
    """计算（月处相位角, 被照亮比例）：先取日月距角，再走统一换算。

    注意：地心太阳/月球矢量夹角是**距角**（0°=新月、180°=满月），
    不是月处相位角；两者相差 180°，照度方向不能拿距角直接套 (1+cos)/2。
    """
    be = _get_backend()
    ts = be._sf_ts
    eph = be._sf_eph
    t = ts.utc(datetime.fromtimestamp(t_unix, tz=timezone.utc))
    observer = eph["earth"] + _make_topos(station)

    # 地心太阳方向（单位矢量）
    sun = eph["sun"]
    earth = eph["earth"]
    sun_geo = earth.at(t).observe(sun).apparent()
    sun_vec = sun_geo.position.au  # 地心→太阳 (AU)

    # 地心月球方向
    moon = eph["moon"]
    moon_geo = earth.at(t).observe(moon).apparent()
    moon_vec = moon_geo.position.au  # 地心→月球 (AU)

    # 日月距角：地心看太阳与月球的角距（0°=新月，180°=满月）。
    dot = sum(a * b for a, b in zip(moon_vec, sun_vec))
    moon_norm = math.sqrt(sum(a * a for a in moon_vec))
    sun_norm = math.sqrt(sum(a * a for a in sun_vec))
    cos_elong = max(-1.0, min(1.0, dot / (moon_norm * sun_norm)))
    elongation = math.degrees(math.acos(cos_elong))
    return _moon_phase_from_elongation(elongation)


# ── jplephem 后端实现（skyfield 不可用时的 .bsp 直接读取）───

def _unix_to_jd(t_unix: float) -> float:
    """unix 秒 → 儒略日（UT）。"""
    return 2440587.5 + t_unix / 86400.0


def _gmst_deg(jd_ut: float) -> float:
    """近似格林尼治平恒星时（度）。口径 B：IAU 1982 简化式。

    与 atmosphere._gmst_deg 同式；与口径 A 差 0.000018"–0.000222"。
    本模块是中性站演示链，保留原式。
    """
    t = (jd_ut - 2451545.0) / 36525.0
    gmst = (280.46061837
            + 360.98564736629 * (jd_ut - 2451545.0)
            + 0.000387933 * t * t
            - t * t * t / 38710000.0)
    return gmst % 360.0


def _icrs_xyz_to_radec_deg(x_km: float, y_km: float, z_km: float
                           ) -> Tuple[float, float, float]:
    """ICRS 直角坐标（km）→ (ra_deg, dec_deg, distance_au)。"""
    r = math.sqrt(x_km * x_km + y_km * y_km + z_km * z_km)
    ra = math.degrees(math.atan2(y_km, x_km)) % 360.0
    dec = math.degrees(math.asin(max(-1.0, min(1.0, z_km / r))))
    return ra, dec, r / AU_KM


def _radec_to_altaz(ra_deg: float, dec_deg: float, jd_ut: float,
                    lon_deg: float, lat_deg: float) -> Tuple[float, float]:
    """赤道坐标 → 地平坐标（地心近似，忽略周日视差，够用作回退）。"""
    lst = (_gmst_deg(jd_ut) + lon_deg) % 360.0
    ha = math.radians(lst - ra_deg)
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)
    sin_alt = (math.sin(dec) * math.sin(lat)
               + math.cos(dec) * math.cos(lat) * math.cos(ha))
    alt = math.degrees(math.asin(max(-1.0, min(1.0, sin_alt))))
    # az: 0=北，顺时针
    y = -math.sin(ha) * math.cos(dec)
    x = (math.sin(dec) * math.cos(lat)
         - math.cos(dec) * math.sin(lat) * math.cos(ha))
    az = math.degrees(math.atan2(y, x)) % 360.0
    return alt, az


def _jplephem_geo_vector(spk: Any, body_id: int, jd: float) -> Tuple[float, float, float]:
    """返回 body 相对地心的 ICRS 矢量（km）。自动处理 EMB/地球链。

    jplephem 的下标语义是 ``spk[center, target].compute(jd) = target - center``；
    DE421 的段 (3,301)/(3,399) 表示月球/地球相对 EMB，写成 ``spk[301, 3]``
    会直接 KeyError（历史实现把 center/target 写反，jplephem 后端因此整条
    不可用）。
    """
    earth_id = 399
    ssb = 0
    emb_id = 3

    def _try(center: int, target: int):
        try:
            return spk[center, target].compute(jd)
        except Exception as e:
            # 缺段是 DE421 的正常情形（靠链式兜底），但要能看到缺的是哪一段：
            # 历史实现把 center/target 写反时，这里就是唯一的线索。
            logger.debug("jplephem 段 %s->%s 不可用: %s", center, target, e)
            return None

    if body_id == earth_id:
        return (0.0, 0.0, 0.0)
    v = _try(earth_id, body_id)          # target(body) - center(earth)
    if v is not None:
        return tuple(float(c) for c in v)  # type: ignore[return-value]
    # 链：(body - EMB) + (EMB - SSB) - (earth - SSB)
    body_ssb = _try(ssb, body_id)
    earth_ssb = _try(ssb, earth_id)
    emb = _try(ssb, emb_id)
    if earth_ssb is None:
        e_emb = _try(emb_id, earth_id)
        if emb is None:
            raise ValueError("无法定位地球（既无 0→399 也无 0→3 段）")
        earth_ssb = tuple(a + b for a, b in zip(emb, e_emb)) if e_emb is not None else emb
    if body_ssb is None:
        b_emb = _try(emb_id, body_id)
        if emb is None or b_emb is None:
            raise ValueError(f"无法定位天体 {body_id}")
        body_ssb = tuple(a + b for a, b in zip(emb, b_emb))
    return tuple(float(b - e) for b, e in zip(body_ssb, earth_ssb))  # type: ignore[return-value]


def _position_jplephem(body_key: str, t_unix: float,
                        station: GroundStation) -> Optional[BodyPosition]:
    """jplephem 引擎：ICRS 地心矢量 → RA/Dec/距离 → 近似 Alt/Az。"""
    be = _get_backend()
    if be._engine != "jplephem":
        return None
    spk = be._handle.spk
    body_id = _JPLEPHEM_IDS.get(body_key)
    if body_id is None:
        return None
    jd = _unix_to_jd(t_unix)
    try:
        v = _jplephem_geo_vector(spk, body_id, jd)
    except Exception as e:
        # 返回 None 会让该天体整条缺失；调用方只看到「算不出来」，
        # 所以要把 body_id 与原因写清楚（缺段 / 文件坏了 / ID 不在本表）。
        logger.debug("jplephem 取 %s(id=%s) 地心矢量失败: %s", body_key, body_id, e)
        return None
    ra, dec, dist_au = _icrs_xyz_to_radec_deg(*v)
    alt, az = _radec_to_altaz(ra, dec, jd, station.longitude_deg, station.latitude_deg)
    return BodyPosition(
        name=body_key,
        ra_deg=ra, dec_deg=dec, az_deg=az, alt_deg=alt,
        distance_au=dist_au, distance_km=dist_au * AU_KM,
        backend="de421_bsp",
    )


def _moon_phase_jplephem(t_unix: float, station: GroundStation,
                         moon_pos: BodyPosition) -> Tuple[float, float]:
    """jplephem 引擎月相：用真实地心太阳/月球矢量取距角，再走统一换算。"""
    be = _get_backend()
    spk = be._handle.spk
    jd = _unix_to_jd(t_unix)
    sun_v = _jplephem_geo_vector(spk, 10, jd)
    moon_v = _jplephem_geo_vector(spk, 301, jd)
    dot = sum(a * b for a, b in zip(sun_v, moon_v))
    mn = math.sqrt(sum(a * a for a in moon_v))
    sn = math.sqrt(sum(a * a for a in sun_v))
    cos_elong = max(-1.0, min(1.0, dot / (mn * sn)))
    elongation = math.degrees(math.acos(cos_elong))
    return _moon_phase_from_elongation(elongation)


# ── astropy builtin 后端实现 ───────────────────────────

def _position_astropy(body_key: str, t_unix: float,
                      station: GroundStation) -> Optional[BodyPosition]:
    be = _get_backend()
    if be.kind != "vsop87_astropy":
        return None
    ap = be._astropy
    coord = ap["coord"]
    units = ap["units"]
    AstropyTime = ap["Time"]

    t = AstropyTime(datetime.fromtimestamp(t_unix, tz=timezone.utc))
    obs_loc = coord.EarthLocation(
        lon=station.longitude_deg * units.deg,
        lat=station.latitude_deg * units.deg,
        height=station.height_m * units.m,
    )

    with coord.solar_system_ephemeris.set("builtin"):
        body = coord.get_body(body_key, t, obs_loc)
        altaz = body.transform_to(coord.AltAz(obstime=t, location=obs_loc))

    ra_deg = float(body.ra.deg)
    dec_deg = float(body.dec.deg)
    az_deg = float(altaz.az.deg)
    alt_deg = float(altaz.alt.deg)
    distance_au = float(body.distance.au)
    distance_km = distance_au * AU_KM

    return BodyPosition(
        name=body_key,
        ra_deg=ra_deg,
        dec_deg=dec_deg,
        az_deg=az_deg,
        alt_deg=alt_deg,
        distance_au=distance_au,
        distance_km=distance_km,
        backend="vsop87_astropy[回退]",
    )


def _moon_phase_astropy(t_unix: float, station: GroundStation,
                        moon_pos: BodyPosition) -> Tuple[float, float]:
    """astropy 后端月相：单位矢量夹角即日月距角，再走统一换算。"""
    be = _get_backend()
    ap = be._astropy
    coord = ap["coord"]
    units = ap["units"]
    AstropyTime = ap["Time"]

    t = AstropyTime(datetime.fromtimestamp(t_unix, tz=timezone.utc))
    obs_loc = coord.EarthLocation(
        lon=station.longitude_deg * units.deg,
        lat=station.latitude_deg * units.deg,
        height=station.height_m * units.m,
    )

    with coord.solar_system_ephemeris.set("builtin"):
        sun = coord.get_body("sun", t, obs_loc)
        moon = coord.get_body("moon", t, obs_loc)

    # 地心方向矢量（用 RA/Dec/距离 转直角坐标）
    def _unit_vec(body):
        ra = math.radians(body.ra.deg)
        dec = math.radians(body.dec.deg)
        return (math.cos(dec) * math.cos(ra),
                math.cos(dec) * math.sin(ra),
                math.sin(dec))

    sun_v = _unit_vec(sun)
    moon_v = _unit_vec(moon)
    dot = sum(a * b for a, b in zip(sun_v, moon_v))
    dot = max(-1.0, min(1.0, dot))
    elongation = math.degrees(math.acos(dot))
    return _moon_phase_from_elongation(elongation)


# ── 行星三角形：三后端各取「真实三边」，公式只在上面一份 ──────

def _planet_distances_skyfield(body_key: str,
                               t_unix: float) -> Optional[Tuple[float, float, float]]:
    """skyfield：日心距、地心距、日地距（AU），均为真实边长。"""
    be = _get_backend()
    if be._engine != "skyfield":
        return None
    eph = be._sf_eph
    body = be._sf_planets.get(body_key)
    if body is None:
        return None
    t = be._sf_ts.utc(datetime.fromtimestamp(t_unix, tz=timezone.utc))
    earth, sun = eph["earth"], eph["sun"]
    r_helio = float(sun.at(t).observe(body).distance().au)
    delta = float(earth.at(t).observe(body).distance().au)
    r_sun = float(earth.at(t).observe(sun).distance().au)
    return r_helio, delta, r_sun


def _planet_distances_jplephem(body_key: str,
                               t_unix: float) -> Optional[Tuple[float, float, float]]:
    """jplephem：由 ICRS 地心矢量（km）取三边，再换算成 AU。"""
    be = _get_backend()
    if be._engine != "jplephem":
        return None
    body_id = _JPLEPHEM_IDS.get(body_key)
    if body_id is None:
        return None
    spk = be._handle.spk
    jd = _unix_to_jd(t_unix)
    planet_geo = _jplephem_geo_vector(spk, body_id, jd)   # 行星 - 地球
    sun_geo = _jplephem_geo_vector(spk, 10, jd)           # 太阳 - 地球

    def _norm_au(v: Tuple[float, float, float]) -> float:
        return math.sqrt(sum(c * c for c in v)) / AU_KM

    helio = tuple(p - s for p, s in zip(planet_geo, sun_geo))  # 行星 - 太阳
    return _norm_au(helio), _norm_au(planet_geo), _norm_au(sun_geo)


def _planet_distances_astropy(body_key: str,
                              t_unix: float) -> Optional[Tuple[float, float, float]]:
    """astropy builtin：由质心直角坐标取三边（AU）。"""
    be = _get_backend()
    if be.kind != "vsop87_astropy":
        return None
    ap = be._astropy
    coord, units, AstropyTime = ap["coord"], ap["units"], ap["Time"]
    t = AstropyTime(datetime.fromtimestamp(t_unix, tz=timezone.utc))

    with coord.solar_system_ephemeris.set("builtin"):
        planet = coord.get_body_barycentric(body_key, t)
        sun = coord.get_body_barycentric("sun", t)
        earth = coord.get_body_barycentric("earth", t)

    def _norm_au(rep) -> float:
        # astropy get_body_barycentric 返回 CartesianRepresentation（有 .xyz）；
        # 老版本/其它封装可能给 SkyCoord（有 .cartesian）。两者都兼容。
        xyz_obj = rep.xyz if hasattr(rep, "xyz") else rep.cartesian.xyz
        xyz = xyz_obj.to_value(units.au)
        return float(math.sqrt(sum(float(c) * float(c) for c in xyz)))

    return (_norm_au(planet - sun), _norm_au(planet - earth),
            _norm_au(sun - earth))


def _planet_illumination(body_key: str,
                         t_unix: float) -> Optional[Tuple[float, float]]:
    """按当前后端取三边，再走唯一几何换算；后端取不到边长时返回 None。"""
    be = _get_backend()
    if be._engine == "skyfield":
        distances = _planet_distances_skyfield(body_key, t_unix)
    elif be._engine == "jplephem":
        distances = _planet_distances_jplephem(body_key, t_unix)
    else:
        distances = _planet_distances_astropy(body_key, t_unix)
    if distances is None:
        return None
    return _planet_phase_from_geometry(*distances)


# ── 公共 API ──────────────────────────────────────────

def _compute_position(body_key: str, t_unix: float,
                      station: GroundStation) -> Optional[BodyPosition]:
    """按当前引擎派发位置计算（skyfield / jplephem / astropy）。"""
    be = _get_backend()
    if be._engine == "skyfield":
        return _position_skyfield(body_key, t_unix, station)
    if be._engine == "jplephem":
        return _position_jplephem(body_key, t_unix, station)
    return _position_astropy(body_key, t_unix, station)


def _compute_moon_phase(t_unix: float, station: GroundStation,
                         moon_pos: BodyPosition) -> Tuple[float, float]:
    be = _get_backend()
    if be._engine == "skyfield":
        return _moon_phase_skyfield(t_unix, station, moon_pos)
    if be._engine == "jplephem":
        return _moon_phase_jplephem(t_unix, station, moon_pos)
    return _moon_phase_astropy(t_unix, station, moon_pos)


def _stamp_backend(pos: BodyPosition) -> BodyPosition:
    """在结果上标注当前后端名与精度（arcsec）。"""
    be = _get_backend()
    pos.backend = be.backend_name
    pos.precision = be.precision_note
    return pos


def get_sun_position(time: Any, ground_station: Any) -> Optional[BodyPosition]:
    """
    获取太阳视位置。

    太阳日心系原点；地心太阳位置 = -地球日心位置 + 光行差修正。

    参数:
        time: unix 时间戳 / datetime / skyfield Time / JD
        ground_station: GroundStation / Observer / (lat, lon, elev)

    返回:
        BodyPosition 或 None（历表不可用）
    """
    be = _get_backend()
    if not be.available:
        return None

    t_unix, _ = _normalize_time(time)
    station = _normalize_station(ground_station)

    pos = _compute_position("sun", t_unix, station)
    if pos is None:
        return None

    # 太阳角直径：随距离变化
    if pos.distance_au and pos.distance_au > 0:
        pos.angular_diameter_deg = 2.0 * _SUN_ANGULAR_RADIUS_AT_1AU_DEG / pos.distance_au
    pos.phase_angle_deg = 0.0  # 太阳被照亮 100%
    pos.illumination = 1.0
    return _stamp_backend(pos)


def get_moon_position(time: Any, ground_station: Any) -> Optional[BodyPosition]:
    """
    获取月球视位置（含相位、照度、角直径）。

    月球位置用 ELP2000-82B 理论；被照亮比例 = 0.5*(1-cos(日月距角))。

    返回:
        BodyPosition（含 phase_angle_deg, illumination, angular_diameter_deg）
    """
    be = _get_backend()
    if not be.available:
        return None

    t_unix, _ = _normalize_time(time)
    station = _normalize_station(ground_station)

    pos = _compute_position("moon", t_unix, station)
    if pos is None:
        return None
    phase_angle, illumination = _compute_moon_phase(t_unix, station, pos)

    pos.phase_angle_deg = phase_angle
    pos.illumination = illumination

    # 月球角直径：随距离变化（平均 384400 km 时约 0.502°）
    if pos.distance_km and pos.distance_km > 0:
        pos.angular_diameter_deg = 2.0 * _MOON_ANGULAR_RADIUS_MEAN_DEG * (384400.0 / pos.distance_km)

    return _stamp_backend(pos)


def get_planet_position(planet_name: str, time: Any,
                       ground_station: Any) -> Optional[BodyPosition]:
    """
    获取行星视位置。

    优先 JPL DE4xx 星历，不可用时回退 VSOP87 级数；光行时迭代修正。
    相位角/照度由日-行星-地球真实三边（日心距、地心距、日地距）算出，
    换算只在 :func:`planet_illum_from_geometry` 一处。

    参数:
        planet_name: mercury/venus/mars/jupiter/saturn（不区分大小写）
        time: unix 时间戳 / datetime / skyfield Time / JD
        ground_station: GroundStation / Observer / (lat, lon, elev)

    返回:
        BodyPosition 或 None
    """
    be = _get_backend()
    if not be.available:
        return None

    name = planet_name.lower().strip()
    if name not in _PLANET_NAMES:
        raise ValueError(f"不支持的行星: {planet_name}，支持: {list(_PLANET_NAMES.keys())}")

    t_unix, _ = _normalize_time(time)
    station = _normalize_station(ground_station)

    pos = _compute_position(name, t_unix, station)
    if pos is None:
        return None

    # 行星相位角/照度：日-行星-地球真实三角形（三边分别取日心距、
    # 地心距、日地距），再走唯一几何换算。历史实现把行星日心距填成地心距，
    # 三角形退化，行星恒为「满相」——2026-11-05 修，详见 _planet_cos_phase。
    if name != "earth":
        phase = _planet_illumination(name, t_unix)
        if phase is not None:
            pos.phase_angle_deg, pos.illumination = phase

    return _stamp_backend(pos)


def get_backend_info() -> Dict[str, Any]:
    """返回当前历表后端信息（调试用）。"""
    be = _get_backend()
    return {
        "backend": be.backend_name,
        "kind": be.kind,
        "available": be.available,
        "precision": be.precision_note,
        "download_in_progress": be.download_in_progress,
        "ephemeris_path": DE421_PATH if _file_valid(DE421_PATH) else None,
        "planets_loaded": list(be._sf_planets.keys()) if be._engine == "skyfield" else [],
    }


# ── 便捷：地面站参考示例（非默认值）─────────────────────────────
# 中性示例站坐标，仅供测试/演示/手动选用，不指向任何真实默认站址。
# 系统不内置任何默认站址；实际使用时请在 ~/.mbdsdr/config.json
# 设置 ground_station_lat / ground_station_lon，或在调用时显式传入。

# 示例站（中性示例坐标，120°E 标准经线附近）
SAMPLE_SITE = GroundStation(latitude_deg=45.0, longitude_deg=120.0, height_m=200.0)
