# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 真实轨道计算模块 (SGP4)
==========================================
用 sgp4 + 真实 celestrak TLE，替换手写占位 TLE 与经验多普勒近似。

能力：
- 按 CATNR 在线获取真实 TLE（celestrak），本地缓存避免重复联网；
- sgp4 传播得 TEME 位置/速度向量；
- TEME -> ECEF（GMST 旋转）-> 站心 ENU -> 仰角/方位/距离；
- 多普勒用真视线速度（卫星速度向量投影到站星方向），非经验公式。

依据：SGP4/SDP4 标准（Spacetrack Report #3 及 Vallado 等 2006 修订）。
椭球参数统一使用 WGS-72（与 Python sgp4 库默认 legacy 模式一致），避免轨道
WGS-72 / 站心 WGS-84 混用引入的米级系统差。

gpredict 仅作为技术参考与致谢，本模块未包含其源代码。
"""
from __future__ import annotations

import logging
import math
import os
import time
import urllib.request
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any, Optional, Tuple

logger = logging.getLogger(__name__)

try:  # 包内正常路径
    from .sat_illumination import (
        evaluate_illumination, optical_visibility, sun_direction_eci)
    from .time_format import iso_utc_z
    from .gmst import gmst_rad_iau1982
    from .geodesy import WGS72 as _WGS72_ELLIPSOID
except ImportError:  # 脚本 / 直接运行时（mbdsdr_ai 目录已在 sys.path）
    from sat_illumination import (
        evaluate_illumination, optical_visibility, sun_direction_eci)
    from time_format import iso_utc_z
    from gmst import gmst_rad_iau1982
    from geodesy import WGS72 as _WGS72_ELLIPSOID

try:
    from sgp4.api import Satrec, jday
    _HAS_SGP4 = True
except ImportError:  # sgp4 属 satellite 可选依赖组；主链（sdr_tools→orbit）须可无它导入
    Satrec = None  # type: ignore[assignment,misc]
    jday = None  # type: ignore[assignment]
    _HAS_SGP4 = False


def _require_sgp4() -> None:
    """sgp4 缺失时给出可操作的诚实报错（而非 AttributeError: NoneType）。"""
    if not _HAS_SGP4:
        raise ImportError(
            "sgp4 未安装：TLE 传播需要它（pip install 'mbdsdr_ai[satellite]'"
            " 或 pip install sgp4）")

# WGS-72 椭球参数（SGP4/SDP4 标准，Spacetrack Report #3）。
# SGP4 内核全程 WGS-72，站心椭球必须一致，否则 ECEF 站位置与卫星
# TEME→ECEF 旋转后的坐标存在 ~米级系统差。
#
# 椭球唯一真值在 geodesy.WGS72（**米制**定义，a_m / f）；本模块走 km 链，
# 只在这里做一次显式 /1000 换算，禁止再写 6378.135 / 298.26 字面量。
# 口径边界：orbit_dynamics.WGS72_A 是同名但**米制**（a_m），差 1000 倍，
# 两链禁止直接互传（详见 tests/test_physical_constant_registry.py）。
_M_PER_KM = 1000.0
WGS72_A = _WGS72_ELLIPSOID.a_m / _M_PER_KM   # km, WGS-72 赤道半径
WGS72_F = _WGS72_ELLIPSOID.f                 # 无量纲, WGS-72 扁率
WGS72_B = WGS72_A * (1.0 - WGS72_F)          # km, 保持原派生式（逐位不变）
WGS72_E2 = WGS72_F * (2.0 - WGS72_F)         # 无量纲
OMEGA_E = 7.292115e-5       # rad/s, 地球自转角速度 (WGS-72/SGP4 口径)
C_LIGHT_KMPS = 299792.458          # km/s


class TLEUnavailableError(RuntimeError):
    """TLE 不可得（离线无缓存 / 下载失败）。

    调用方应据诚实空态降级（告知用户缺 TLE、建议联网或导入），
    不得据此编造轨道数据。
    """


# 内置卫星 -> NORAD CATNR（真实编号，TLE 在线拉取）
#
# **唯一真值已搬到 `mbdsdr_ai/sat_catalog.BUILTIN_META`**（那里同时带下行频率
# 与类别）。这里保留 `BUILTIN_SATS` 这个名字与顺序，是因为它在多处被引用；
# 但值必须从 sat_catalog 派生，不许再手抄一份编号表——历史上同一份 6 颗星
# 被抄了三遍，改一处漏两处。
#
# 编号必须与真实对象一致（2026-11 校正）：
#   METEOR M2 = 40069（44016 实为 ATLAS 5 CENTAUR DEB 残骸）
#   FENGYUN 3D = 43010（54234 实为 NOAA 21/JPSS-2）
# 三方校验见 tle_integrity.scan_catalog；改动前先跑全目录扫描。
from .sat_catalog import BUILTIN_META as _BUILTIN_META

BUILTIN_SATS: Dict[str, int] = {
    name: meta.catnr for name, meta in _BUILTIN_META.items()
}

# 内置目录的**唯一取数入口**（P0-02 最小收敛）：其它模块（new_spacetime_tle 等）
# 要通过它取清单，不得再各自硬编码一份名字表；筛选口径也只在这里写一次。
SATELLITE_KIND_FILTERS: Dict[str, Tuple[str, ...]] = {
    "weather": ("NOAA", "METEOR", "FENGYUN"),
    "amateur": ("ISS",),
}


def builtin_satellite_names(satellite_type: str = "all") -> List[str]:
    """按类别取内置卫星名（保持 ``BUILTIN_SATS`` 的声明顺序）。

    ``all`` 返回全部；``weather``/``amateur`` 按 ``SATELLITE_KIND_FILTERS``
    的关键词匹配。类别与名字的对应关系只此一处，避免多个调用点各写一套
    ``any(k in name ...)`` 造成「同一颗星在不同入口归到不同组」。
    """
    if satellite_type not in SATELLITE_KIND_FILTERS:
        return list(BUILTIN_SATS)
    keys = SATELLITE_KIND_FILTERS[satellite_type]
    return [n for n in BUILTIN_SATS if any(k in n for k in keys)]


# 过境预测网格与精度档：全部来自 sat_passes 的唯一事实源，orbit 不再自写一套。
# 旧值 bisect=0.25 s 与主链 0.5 s 不一致，而 PASS_ALGORITHM 字符串对外只宣称
# 其中一个值——同一次过境的二分口径在两个面板里成了两个答案。
try:  # 包内正常路径
    from .sat_passes import (
        PASS_BISECT_TOL_S,
        PASS_COARSE_STEP_S,
        PASS_FINE_STEP_S,
    )
except ImportError:  # 脚本 / 直接运行时（mbdsdr_ai 目录已在 sys.path）
    from sat_passes import (
        PASS_BISECT_TOL_S,
        PASS_COARSE_STEP_S,
        PASS_FINE_STEP_S,
    )

PASS_ALGORITHM = (f"sgp4-coarse{PASS_COARSE_STEP_S:g}"
                  f"-fine{PASS_FINE_STEP_S:g}"
                  f"-bisect{PASS_BISECT_TOL_S:g}")

_TLE_CACHE: Dict[str, Tuple[float, Tuple[str, str]]] = {}
_CACHE_DIR = os.path.join(os.path.expanduser("~"), ".mbdsdr", "tle_cache")

#: 测试/嵌入方隔离磁盘缓存的官方环境变量（优先于默认目录）。
TLE_CACHE_DIR_ENV = "MBDSDR_TLE_CACHE_DIR"


def tle_cache_dir() -> str:
    """TLE 磁盘缓存目录的唯一读取入口。

    默认 ``~/.mbdsdr/tle_cache``；``MBDSDR_TLE_CACHE_DIR`` 可覆盖。测试用
    ``monkeypatch.setenv`` 指向 tmp，不再改写本模块私有名。
    """
    override = os.environ.get(TLE_CACHE_DIR_ENV)
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return _CACHE_DIR


_CTX = ssl.create_default_context()

# 网络门（杜绝无限阻塞 / 假造 TLE）：
#   - MBDSDR_OFFLINE=1 时禁网，仅认磁盘缓存，无缓存即诚实抛错。
#     测试/CI/离线环境应设此变量（与 MBDSDR_SETTINGS_DIR 同属环境隔离一族），
#     避免 dry-call/全量套件因联网挂死（2026-10-20 实测 CI 全量 pytest 永久卡死）。
#   - 在线时用 _bounded_urlopen：urllib 的 timeout 不覆盖 getaddrinfo(DNS)，
#     无网/黑洞网络下 DNS 解析可无限阻塞；线程 join 硬截止覆盖含 DNS 的全链路。
_FETCH_TIMEOUT_S = 15.0          # socket 层（连接/读）软超时
_FETCH_HARD_DEADLINE_S = 20.0    # 含 DNS 的墙钟硬截止


# 禁网判定是通用策略，定义在叶子 net_policy；这里直接用公开名。
try:  # 包内正常路径
    from .net_policy import network_allowed, network_disabled
except ImportError:  # 脚本 / 直接运行时（mbdsdr_ai 目录已在 sys.path）
    from net_policy import network_allowed, network_disabled


def _bounded_urlopen(req, timeout_s: float, hard_deadline_s: float):
    """工作线程内 urlopen，join(hard_deadline) 硬截止（覆盖 DNS 阶段）。

    urllib 的 timeout 不约束 getaddrinfo：无网/被黑洞时 DNS 解析无限阻塞，
    是 CI 全量 pytest 永久挂死的真凶。线程 daemon 执行 + join 截止，超时抛
    TimeoutError 交给上层诚实降级（绝不假造 TLE、绝不静默吞掉）。
    """
    import threading

    box: Dict[str, Any] = {}

    def _run() -> None:
        try:
            box["r"] = urllib.request.urlopen(req, timeout=timeout_s, context=_CTX)
        except Exception as e:  # noqa: BLE001 - 原样上抛给调用方
            # 异常会原样上抛（调用方按 TimeoutError/网络错降级），这里只留痕
            logger.debug("orbit TLE 下载线程失败 %s: %s", req.full_url, e)
            box["e"] = e

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(hard_deadline_s)
    if worker.is_alive():
        raise TimeoutError(
            f"TLE 下载超时（>{hard_deadline_s:.0f}s，含 DNS 解析）：{req.full_url}"
        )
    if "e" in box:
        raise box["e"]
    return box["r"]


def _iso_utc(unix_ts: float) -> str:
    """Unix UTC 秒 → ISO-8601 UTC（带 ``Z``、带日期）。

    过境时刻的权威表示：跨日不会丢掉日期，也不依赖本机时区（P1-14）。
    格式本身是 ``time_format.iso_utc_z`` 的事：同一时间戳在
    ``sat_links_fetch`` / ``tle_fetch`` / 本模块三个出口必须逐字节相同。
    """
    return iso_utc_z(unix_ts)


def _gmst_days(jd_ut1: float) -> float:
    """Greenwich 平恒星时（弧度）。口径 A，委托 gmst.gmst_rad_iau1982。

    与 SGP4/TEME 同族。口径 B（简化式）/ C（Capitaine 2003）不在此收敛，
    见 mbdsdr_ai/gmst.py 的口径登记表。
    """
    return gmst_rad_iau1982(jd_ut1)


def wgs72_geodetic_to_ecef_km(lat_deg: float, lon_deg: float,
                              alt_km: float) -> Tuple[float, float, float]:
    """WGS-72 椭球：大地坐标(°,°,km) -> ECEF (km)。与 SGP4/TEME 同族。

    禁止与 ``geodesy.CoordinateConverter.llh_to_ecef_m``（WGS-84、米）
    互相转发；两者差约米级且不会报错。反解见 :func:`wgs72_ecef_km_to_llh`。
    """
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    n = WGS72_A / math.sqrt(1.0 - WGS72_E2 * sin_lat * sin_lat)
    x = (n + alt_km) * cos_lat * math.cos(lon)
    y = (n + alt_km) * cos_lat * math.sin(lon)
    z = (n * (1.0 - WGS72_E2) + alt_km) * sin_lat
    return x, y, z


def wgs72_ecef_km_to_llh(x: float, y: float, z: float
                         ) -> Tuple[float, float, float]:
    """WGS-72 椭球坐标反解：ECEF (km) -> (lat_deg, lon_deg, alt_km)。

    与 ``wgs72_geodetic_to_ecef_km`` 严格互逆；与 WGS-84 的
    ``CoordinateConverter.ecef_to_llh``（米）不是同一条链。
    """
    a = WGS72_A
    e2 = WGS72_E2
    r2 = x * x + y * y
    lon = math.atan2(y, x)
    if r2 < 1e-12:
        lat = math.pi / 2.0 if z >= 0 else -math.pi / 2.0
        return math.degrees(lat), 0.0, abs(z) - WGS72_B
    # Bowring 迭代：与 geodesy.ecef_to_llh 同一算法，仅椭球/单位不同。
    zk = 0.0
    v = a
    zz = z
    while abs(zz - zk) >= 1e-9:       # 1e-9 km = 1 µm
        zk = zz
        sinp = zz / math.sqrt(r2 + zz * zz)
        v = a / math.sqrt(1.0 - e2 * sinp * sinp)
        zz = z + v * e2 * sinp
    lat = math.atan2(zz, math.sqrt(r2))
    h = math.sqrt(r2 + zz * zz) - v
    return math.degrees(lat), math.degrees(lon), h


def _rotate_teme_to_ecef(v: Tuple[float, float, float], gmst: float
                         ) -> Tuple[float, float, float]:
    """TEME -> ECEF：绕 z 轴转 -GMST（供位置与速度共用同一旋转）。"""
    cg, sg = math.cos(-gmst), math.sin(-gmst)
    return (cg * v[0] - sg * v[1], sg * v[0] + cg * v[1], v[2])


def teme_to_ecef_km(r_teme: Tuple[float, float, float], jd_utc: float
                    ) -> Tuple[float, float, float]:
    """WGS-72/TEME 卫星位置 (km) -> ECEF (km)，只做 GMST 旋转。

    星下点/地面轨迹必须走这条（与 SGP4 同族），不要接 WGS-84 的米制链。
    """
    return _rotate_teme_to_ecef(r_teme, _gmst_days(jd_utc))


def tle_epoch_iso(line1: str) -> str:
    """TLE line1 历元（列 19-32，YYDDD.DDDDDDDD）→ ISO UTC 字符串。

    例: "26250.50000000" -> "2026-09-06 12:00:00 UTC"。
    年份按 TLE 惯例折叠（YY<57 -> 20YY，否则 19YY）。
    解析失败返回 ""（调用方如实缺省，不编造历元）。
    """
    try:
        # 统一走 time_basis：两位年份折叠 + 年积日越界拒绝（不静默顺延）
        from .time_basis import tle_epoch_utc
        dt = tle_epoch_utc(line1)
        if dt is None:
            return ""
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (ValueError, IndexError, OverflowError):
        return ""


def _tle_opener(url: str, timeout_s: float, deadline_s: float) -> bytes:
    """把 urllib 请求包成 tle_fetch 需要的 opener（返回原始字节）。"""
    req = urllib.request.Request(url, headers={"User-Agent": "MBDSDR/1.0"})
    return _bounded_urlopen(req, timeout_s, deadline_s).read()


_TLE_FETCHER: Optional[Any] = None


def reset_tle_cache() -> None:
    """清空进程内 TLE 缓存并丢弃已构造的 fetcher（测试/嵌入方官方入口）。"""
    global _TLE_FETCHER
    _TLE_CACHE.clear()
    _TLE_FETCHER = None


def _get_fetcher():
    """单例 TLE 获取器；缓存目录/内存字典用 provider 动态读取。

    provider 形式让测试用 ``MBDSDR_TLE_CACHE_DIR`` + :func:`reset_tle_cache`
    切换隔离环境，不再改写本模块私有名。
    """
    global _TLE_FETCHER
    if _TLE_FETCHER is None:
        from .tle_fetch import FetchPolicy, TleFetcher
        _TLE_FETCHER = TleFetcher(
            opener=_tle_opener,
            cache_dir_provider=lambda: tle_cache_dir(),
            memory_provider=lambda: _TLE_CACHE,
            offline_provider=network_disabled,
            network_allowed_provider=network_allowed,
            clock=time.time,
            error_cls=TLEUnavailableError,
            source="celestrak",
            policy=FetchPolicy(request_timeout_s=_FETCH_TIMEOUT_S,
                               hard_deadline_s=_FETCH_HARD_DEADLINE_S),
        )
    return _TLE_FETCHER


def tle_source_status(now: Optional[float] = None) -> Dict[str, Any]:
    """TLE 源健康度（最近成功/失败、退避剩余、策略）——供诊断与 UI。"""
    return _get_fetcher().health_report(now=now)


def refresh_tle_round(entries, reason: str = "startup",
                      now: Optional[float] = None) -> Dict[str, Any]:
    """跑一轮刷新调度：按 24h 门槛去重、退避期间不重试（P12）。"""
    return _get_fetcher().refresh_round(entries, reason=reason, now=now)


def fetch_tle(catnr: int, max_age_hours: float = 24.0,
              allow_network: Optional[bool] = None) -> Tuple[str, str]:
    """按 CATNR 从 celestrak 拉真实 TLE，内存+磁盘缓存。失败抛异常。

    离线优先：只有显式开启（``MBDSDR_ALLOW_NETWORK=1`` 或本次
    ``allow_network=True``）才会联网；``MBDSDR_OFFLINE`` 始终优先。
    其余情况只认缓存，无可用缓存即抛 TLEUnavailableError——绝不假造
    TLE、绝不无限阻塞。刷新门槛、失败退避与限速由
    :mod:`mbdsdr_ai.tle_fetch` 统一执行。
    """
    rec = _get_fetcher().fetch_record(catnr, max_age_hours=max_age_hours,
                                      allow_network=allow_network)
    return rec["line1"], rec["line2"]


def fetch_tle_record(catnr: int, max_age_hours: float = 24.0,
                     now: Optional[float] = None,
                     allow_network: Optional[bool] = None) -> Dict[str, Any]:
    """按 CATNR 取 TLE 并附带「是否刷新成功」的诚实记录（不静默）。

    与 :func:`fetch_tle` 的区别：取新数据失败时**保留旧缓存值**并在记录里
    标明 ``refresh_status="not_updated"``（附 ``refresh_error``），而不是
    把旧值藏起来或抛错。只有「完全无数据」才抛 TLEUnavailableError。

    返回::

        {"catnr", "name"(line0 对象名), "line1", "line2", "source",
         "fetched_at", "fetched_utc", "refresh_status", "refresh_error",
         "cache_path", "epoch_utc", "age_days", "cache_age_days",
         "stale", "stale_threshold_days", "upstream_source", "provenance"}

    ``refresh_status``: ``memory`` / ``cache``（缓存未过期）/ ``network``
    （本次联网成功）/ ``not_updated``（联网失败、离线或未显式允许联网，
    沿用旧值）。``network_used`` 如实标注本次是否真的发起了网络请求。

    TLE 来历四要素（``upstream_source`` / ``epoch_utc`` / ``fetched_utc`` /
    ``age_days``）由 :func:`mbdsdr_ai.tle_fetch.tle_provenance` 统一计算；
    ``stale`` 只表示「按刷新门槛该重拉了」，不是 ``tle_integrity`` 的
    可用性档位。
    """
    return _get_fetcher().fetch_record(catnr, max_age_hours=max_age_hours,
                                       now=now, allow_network=allow_network)


@dataclass(frozen=True)
class RawSatelliteState:
    """SGP4 单次传播出的原始几何量（WGS-72，km / km/s / 度）。

    这是「卫星在某时刻相对某站」的唯一一份算术：仰角/方位/距离/视线速度/
    星下点都从它派生。``orbit`` 与 ``decoders`` 两条入口只做返回类型转换，
    不再各算一份（旧 decoders 自己内联了 GMST + ECEF + ENU，且把 v_teme
    整个丢掉、多普勒改用经验式——同刻同星与真视线速度可差到 kHz 量级）。
    """

    r_teme_km: Tuple[float, float, float]
    v_teme_kmps: Tuple[float, float, float]
    gmst_rad: float
    r_ecef_km: Tuple[float, float, float]
    v_ecef_kmps: Tuple[float, float, float]
    elevation_deg: float
    azimuth_deg: float
    range_km: float
    #: 视线速度，**远离为正**（与频率偏移符号相反：频率偏移 = -f·v_los/c）。
    range_rate_kms: float


def satellite_raw_state(
    sat: Satrec,
    jd_utc: float,
    observer_lat: float,
    observer_lon: float,
    observer_alt_km: float = 0.0,
) -> Optional[RawSatelliteState]:
    """核心坐标变换：TEME -> ECEF(绕 z 转 -GMST) -> ENU -> 仰角/方位/距离/视线速度。

    路线 (a)：把卫星 TEME 转到 ECEF（与把地面站转到 TEME 互为逆，数学等价）。
    GMST 折叠式见 _gmst_days。

    ``observer_alt_km`` 是**公里**，站址配置存的是米，调用方先 /1000。
    """
    _require_sgp4()
    jd = int(jd_utc)
    fr = jd_utc - jd
    e, r_teme, v_teme = sat.sgp4(jd, fr)
    if e != 0:
        return None
    # TEME(km) -> ECEF：绕 z 轴转 -GMST
    gmst = _gmst_days(jd_utc)
    cg, sg = math.cos(-gmst), math.sin(-gmst)
    rx = cg * r_teme[0] - sg * r_teme[1]
    ry = sg * r_teme[0] + cg * r_teme[1]
    r_ecef = (rx, ry, r_teme[2])
    # 速度：旋转 − Coriolis 项（输运定理 v_ECEF = R·v_TEME − Ω×r）
    # 输运定理 v_ECEF = R·v_TEME − Ω×r：站速项 Ω×r_ECEF = +(ωy,-ωx,0)
    vx = cg * v_teme[0] - sg * v_teme[1]
    vy = sg * v_teme[0] + cg * v_teme[1]
    vx += OMEGA_E * r_ecef[1]    # - (Ω×r)_x = +ω·y
    vy += -OMEGA_E * r_ecef[0]   # - (Ω×r)_y = -ω·x
    v_ecef = (vx, vy, v_teme[2])
    # 站 ECEF（WGS-72 椭球，与 SGP4 一致）
    s_ecef = wgs72_geodetic_to_ecef_km(observer_lat, observer_lon, observer_alt_km)
    # 站心矢量
    rx_s = r_ecef[0] - s_ecef[0]
    ry_s = r_ecef[1] - s_ecef[1]
    rz_s = r_ecef[2] - s_ecef[2]
    dist = math.sqrt(rx_s * rx_s + ry_s * ry_s + rz_s * rz_s)
    if dist <= 0:
        return None
    # 站坐标 ENU 旋转
    lat = math.radians(observer_lat)
    lon = math.radians(observer_lon)
    sin_l, cos_l = math.sin(lat), math.cos(lat)
    sin_b, cos_b = math.sin(lon), math.cos(lon)
    e_east = -sin_b * rx_s + cos_b * ry_s
    e_north = -sin_l * cos_b * rx_s - sin_l * sin_b * ry_s + cos_l * rz_s
    e_up = cos_l * cos_b * rx_s + cos_l * sin_b * ry_s + sin_l * rz_s
    elevation = math.degrees(math.asin(max(-1.0, min(1.0, e_up / dist))))
    azimuth = (math.degrees(math.atan2(e_east, e_north)) + 360.0) % 360.0
    # 视线速度：卫星速度投影到站星方向单位矢量（远离为正）
    los = (rx_s / dist, ry_s / dist, rz_s / dist)
    range_rate = (v_ecef[0] * los[0] + v_ecef[1] * los[1] + v_ecef[2] * los[2])
    return RawSatelliteState(
        r_teme_km=tuple(r_teme),        # type: ignore[arg-type]
        v_teme_kmps=tuple(v_teme),      # type: ignore[arg-type]
        gmst_rad=gmst,
        r_ecef_km=r_ecef,
        v_ecef_kmps=v_ecef,
        elevation_deg=elevation,
        azimuth_deg=azimuth,
        range_km=dist,
        range_rate_kms=range_rate,
    )


def _state_from_satrec(
    sat: Satrec,
    satellite_name: str,
    jd_utc: float,
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    epoch: str = "",
) -> Optional[Dict[str, Any]]:
    """站心状态 dict（orbit 的返回类型壳）：内核几何 + 受晒判定。

    返回键与历史契约一致（``elevation``/``azimuth``/``range_km``/
    ``range_rate_kms``/``altitude_km`` 等），下游 sat_tracker、sdr_tools、
    天空视图都吃这一份。
    """
    raw = satellite_raw_state(sat, jd_utc, observer_lat, observer_lon,
                              observer_alt)
    if raw is None:
        return None
    # 受晒/地影：与天空视图、sat_passes 共用 sat_illumination 的唯一口径
    # （圆锥影，边界 ±2 s）。这里用内核已算出的 TEME 位置，不再二次传播。
    at_unix = (jd_utc - 2440587.5) * 86400.0
    illum = evaluate_illumination(
        raw.r_teme_km, sun_direction_eci(at_unix), at_unix=at_unix)
    r = raw.r_ecef_km
    return {
        "satellite": satellite_name,
        "elevation": raw.elevation_deg,
        "azimuth": raw.azimuth_deg,
        "range_km": raw.range_km,
        "range_rate_kms": raw.range_rate_kms,
        # 历史口径：地心距 - 赤道半径（不是椭球高）。decoders.SatellitePass
        # 的 altitude_km 是 WGS-72 大地高，两者差 ~f·a·sin²φ（ISS 量级 ~9 km）。
        # 两个都被下游钉住（sdr_tools 显示 / ground_track 星下点用例），
        # 不在这笔里统一，见交付说明里的「不合的理由」。
        "altitude_km": math.sqrt(r[0]**2 + r[1]**2 + r[2]**2) - WGS72_A,
        "epoch": epoch,
        "sunlit": illum.sunlit,
        "sunlit_status": illum.status,
        "illumination_model": illum.model,
        "boundary_uncertainty_s": illum.boundary_uncertainty_s,
    }


class TimeBasisUnavailable(RuntimeError):
    """时间引擎不可用：拒绝退回系统时钟继续算。

    位置/过境都是时间的函数。取不到统一时基时退回墙钟，算出来的
    方位角、过境时刻**看起来完全正常**，但对应的是另一个时刻——尤其
    在时间穿梭/快转之后，这是一条会被当成真值读的假答案。宁可显式失败。
    """


def _engine_now_unix() -> float:
    """全链路统一缺省时间：只认 TimeEngine；不可用就抛，绝不退回墙钟。"""
    try:
        from .new_spacetime import get_time_engine
        return float(get_time_engine().now_unix())
    except Exception as exc:  # noqa: BLE001 - 统一转成显式时基故障
        raise TimeBasisUnavailable(
            f"时间引擎不可用（{type(exc).__name__}: {exc}）；不退回系统时钟") from exc


def compute_satellite_state(
    satellite_name: str,
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    when: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """用 sgp4 真传播，返回站坐标下的仰角/方位/距离/视线速度/多普勒。

    Parameters
    ----------
    observer_alt :
        观测站海拔，**公里**——内部 ``wgs72_geodetic_to_ecef_km`` 走 WGS-72、与
        sgp4/TEME 同为 km 量纲。站址配置（``GroundStation`` / ``StationFix``）
        存的是**米**，调用方必须先 ``/1000.0``。传米会把站址抬高 1000 倍：
        仰角错到几十度、升起时刻错到小时级，而高度恰好为 0 时完全看不出来
        （2026-11-09 真机复核抓到的就是这么一处）。

    When:
        unix 秒；缺省取 TimeEngine（模拟时刻优先，未穿越即墙钟）。
        引擎不可用时抛 ``TimeBasisUnavailable``——不退回墙钟，免得把
        另一个时刻的位置当成「现在」返回。
    """
    _require_sgp4()
    # 缺省时刻先于 TLE 解析：时基是「现在」这个问题的前提，引擎坏了就必须
    # 明确报 TimeBasisUnavailable，不能先因离线取不到 TLE 而冒充未知卫星。
    if when is None:
        when = _engine_now_unix()
    catnr = BUILTIN_SATS.get(satellite_name)
    if catnr is None:
        return None
    try:
        line1, line2 = fetch_tle(catnr)
    except Exception as exc:
        # 取不到 TLE → 返回 None（上层如实报「无轨道数据」），不伪造状态；原因留痕
        logger.debug("orbit 取 TLE 失败 catnr=%s: %s", catnr, exc)
        return None
    sat = Satrec.twoline2rv(line1, line2)
    # unix -> UTC 儒略日
    jd_utc = when / 86400.0 + 2440587.5
    return _state_from_satrec(sat, satellite_name, jd_utc,
                              observer_lat, observer_lon, observer_alt,
                              epoch=line1[18:32].strip())


def doppler_correction(
    satellite_name: str,
    nominal_freq_hz: float,
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    when: Optional[float] = None,
) -> Dict[str, Any]:
    """真视线速度多普勒：f_rx = f_tx * (1 - v_los/c)（远离为正）。

    ``when`` 显式 Unix UTC 秒；缺省才用当前时刻。
    """
    _require_sgp4()
    st = compute_satellite_state(satellite_name, observer_lat, observer_lon,
                                 observer_alt, when=when)
    if st is None:
        return {"error": f"无法计算卫星 {satellite_name} 位置（TLE 不可用或不在内置列表）"}
    v_los = st["range_rate_kms"]
    shift = -nominal_freq_hz * v_los / C_LIGHT_KMPS  # 远离时频率降低
    # 数值不做展示性取整：旧实现按 round(..., 4) 输出 MHz（=100 Hz 量化），
    # 工具链拿 corrected_freq_mhz 直接调谐时会偏到 ±50 Hz，且与控制器
    # （decoders.compute_doppler_correction，未取整）对不上。展示层各自
    # 格式化（sdr_tools 用 :.1f / :.6f），契约只保证数值本身。
    return {
        "satellite": satellite_name,
        "nominal_freq_mhz": nominal_freq_hz / 1e6,
        "corrected_freq_mhz": (nominal_freq_hz + shift) / 1e6,
        "doppler_shift_hz": shift,
        "range_rate_kms": v_los,
        "elevation_deg": st["elevation"],
        "azimuth_deg": st["azimuth"],
        "range_km": st["range_km"],
        "epoch": st["epoch"],
        "method": "sgp4-teme-ecef-real-velocity",
    }


def visible_satellites(
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    min_elevation: float = 0.0,
    satellite_type: str = "all",
    when: Optional[float] = None,
    require_sunlit: bool = False,
) -> List[Dict[str, Any]]:
    """列出指定时刻仰角超过阈值的卫星（真 sgp4）。

    ``when`` 为显式 Unix UTC 秒；缺省才用当前时刻。仿真/快转时必须传入，
    否则与 ``sky_view_visible``（TimeEngine 口径）结果分叉。

    ``require_sunlit=True`` 时只保留“仰角达标且明确受晒”的卫星；本影与
    半影/未知都不进入可见列表。默认仍返回仰角命中，但每项新增
    ``optical_visible`` 三态字段，供 UI/Agent 如实标注。
    """
    out = []
    for name in builtin_satellite_names(satellite_type):
        st = compute_satellite_state(name, observer_lat, observer_lon,
                                     observer_alt, when=when)
        if not st:
            continue
        st["optical_visible"] = optical_visibility(
            st.get("elevation"), st.get("sunlit"),
            min_elevation_deg=min_elevation)
        if st["elevation"] >= min_elevation:
            if require_sunlit and st["optical_visible"] is not True:
                continue
            out.append(st)
    out.sort(key=lambda x: x["elevation"], reverse=True)
    return out


def _bisect_threshold(el_fn, t_lo: float, t_hi: float, target: float,
                      tol_s: float = PASS_BISECT_TOL_S, max_iter: int = 40) -> float:
    """二分法求仰角过零（阈值）时刻。

    细扫到 |el|<0.005°。
    这里用时间二分，收敛到 tol_s（0.25s），对 LEO 仰角变化率 ~0.5°/s 即 ~0.125° 精度，
    远好于原固定 30s 步长（±15s、~7° 误差）。
    """
    f_lo = el_fn(t_lo)
    f_hi = el_fn(t_hi)
    if f_lo is None or f_hi is None:
        return t_lo
    # 若两端同侧，直接返回中点（不应发生，调用方保证跨越）
    if (f_lo - target) * (f_hi - target) > 0:
        return 0.5 * (t_lo + t_hi)
    for _ in range(max_iter):
        if t_hi - t_lo < tol_s:
            break
        t_mid = 0.5 * (t_lo + t_hi)
        f_mid = el_fn(t_mid)
        if f_mid is None:
            return t_mid
        if (f_mid - target) * (f_lo - target) <= 0:
            t_hi = t_mid
            f_hi = f_mid
        else:
            t_lo = t_mid
            f_lo = f_mid
    return 0.5 * (t_lo + t_hi)


def _predict_passes_impl(
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    hours: float = 24.0,
    min_elevation: float = 10.0,
    satellite_type: str = "all",
    nominal_freq_hz: Optional[float] = None,
    allow_stale: bool = True,
    start_unix: Optional[float] = None,
    tle_records: Optional[Dict[int, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """过境预测内核：返回 ``(passes, degraded)``。

    ``degraded`` 逐条说明「这颗星为什么没算/为什么不可信」——身份错配
    （编号指向另一颗对象）直接跳过；TLE 过期/失效仍出预报但降精度并标注。

    ``tle_records`` 是**权威覆盖**（按 CATNR 索引）：给了就不联网取数，
    缺失的星如实记 ``tle_unavailable``。验收证据快照靠它把「实跑用的那份
    TLE」原样回放，保证同一份快照复算出的过境与实跑逐场一致。
    """
    _require_sgp4()
    from .tle_integrity import accuracy, freshness, verify_identity
    try:
        from .time_basis import validate_pass_window
    except ImportError:  # 扁平导入（脚本直接 import orbit）
        from time_basis import validate_pass_window

    coarse_step = PASS_COARSE_STEP_S   # 粗扫量级（~0.5min）
    fine_step = PASS_FINE_STEP_S      # pass 内采样步长，找中天/多普勒极值
    # 显式时刻优先（仿真/测试口径）；缺省取 TimeEngine，与天空视图同一时间源
    t0 = _engine_now_unix() if start_unix is None else float(start_unix)
    t_end = t0 + hours * 3600.0
    names = builtin_satellite_names(satellite_type)
    passes: List[Dict[str, Any]] = []
    degraded: List[Dict[str, Any]] = []
    for name in names:
        catnr = BUILTIN_SATS[name]
        if tle_records is not None:
            rec = tle_records.get(catnr)
            if rec is None:
                degraded.append({
                    "satellite": name, "catnr": catnr,
                    "reason": "tle_unavailable",
                    "detail": "注入的 TLE 记录里没有该星（权威覆盖，不联网补齐）",
                })
                continue
        else:
            try:
                rec = fetch_tle_record(catnr)
            except Exception as e:  # noqa: BLE001 - 无数据如实留痕
                # 结论已作为 degraded 条目进返回值（面板可见），日志补同一份
                logger.debug("orbit 取 TLE 记录失败 %s(%s): %s", name, catnr, e)
                degraded.append({
                    "satellite": name, "catnr": catnr,
                    "reason": "tle_unavailable", "detail": str(e)})
                continue
        line1, line2 = rec["line1"], rec["line2"]
        object_name = str(rec.get("name") or "")
        identity = verify_identity(name, object_name)
        if identity["status"] == "mismatch":
            # 红线：编号指向另一颗/另一类对象，绝不拿错轨道算过境
            degraded.append({
                "satellite": name, "catnr": catnr,
                "reason": "identity_mismatch",
                "declared_name": name,
                "object_name": object_name,
                "detail": identity["reason"],
            })
            continue
        fresh = freshness(line1, rec.get("fetched_at"))
        acc = accuracy(fresh)
        if not acc["pass_eligible"] and not allow_stale:
            degraded.append({
                "satellite": name, "catnr": catnr,
                "reason": f"tle_{fresh['tier']}",
                "tle_tier": fresh["tier"],
                "detail": acc["note"],
            })
            continue
        if rec.get("refresh_status") == "not_updated":
            acc = dict(acc, refresh_status="not_updated",
                       refresh_error=rec.get("refresh_error", ""))
        tfmt = "%H:%M:%S" if acc["time_precision_s"] <= 1 else "%H:%M"
        sat = Satrec.twoline2rv(line1, line2)
        epoch_str = line1[18:32].strip()

        def _state_at(t_unix: float) -> Optional[Dict[str, Any]]:
            jd_utc = t_unix / 86400.0 + 2440587.5
            return _state_from_satrec(sat, name, jd_utc,
                                      observer_lat, observer_lon, observer_alt,
                                      epoch=epoch_str)

        def _el_at(t_unix: float) -> Optional[float]:
            st = _state_at(t_unix)
            return st["elevation"] if st else None

        # a) 粗扫：60s 步长记录 (t, el)
        coarse: List[Tuple[float, Optional[float]]] = []
        t = t0
        while t <= t_end:
            coarse.append((t, _el_at(t)))
            t += coarse_step
        # 跳过 sgp4 失效的段
        if all(e is None for _, e in coarse):
            continue

        # b) 找仰角 >= min_elevation 的粗采样段，细扫边界
        i = 0
        n = len(coarse)
        while i < n:
            ti, ei = coarse[i]
            if ei is None or ei < min_elevation:
                i += 1
                continue
            # 上升沿：找前一个 < min_elevation 的点
            j = i
            while j < n and coarse[j][1] is not None and coarse[j][1] >= min_elevation:
                j += 1
            # 本段为 coarse[i:j]（均 >= threshold）。
            # AOS = 在 coarse[i-1] 与 coarse[i] 之间二分（若 i==0 则 rise=ti）
            if i > 0 and coarse[i - 1][1] is not None:
                t_rise = _bisect_threshold(_el_at, coarse[i - 1][0], ti, min_elevation)
            else:
                t_rise = ti
            # LOS = 在 coarse[j-1] 与 coarse[j] 之间二分（若 j==n 则 set=coarse[j-1]）
            if j < n and coarse[j][1] is not None:
                t_set = _bisect_threshold(_el_at, coarse[j - 1][0], coarse[j][0], min_elevation)
            else:
                t_set = coarse[j - 1][0]

            # P11 守卫：负时长/零时长（时钟回跳或输入错乱）丢弃并留痕，
            # 绝不当正常过境输出（口径与 sat_passes 共用 validate_pass_window）。
            window = validate_pass_window(t_rise, t_set)
            if not window["ok"]:
                degraded.append({
                    "satellite": name, "catnr": catnr,
                    "reason": "non_positive_duration",
                    "detail": window["warning"],
                })
                i = j
                continue

            # c) pass 内细采样找最大仰角、方位、多普勒
            seg_states = []
            ts = t_rise
            while ts <= t_set + 1e-6:
                st = _state_at(ts)
                if st is not None:
                    seg_states.append((ts, st))
                ts += fine_step
            if not seg_states:
                i = j
                continue
            max_idx = max(range(len(seg_states)),
                          key=lambda k: seg_states[k][1]["elevation"])
            t_cul, s_cul = seg_states[max_idx]
            s_rise = _state_at(t_rise) or seg_states[0][1]
            s_set = _state_at(t_set) or seg_states[-1][1]
            dop = None
            if nominal_freq_hz and seg_states:
                shifts = [-nominal_freq_hz * s["range_rate_kms"] / C_LIGHT_KMPS
                          for _, s in seg_states]
                dop = {"min_hz": round(min(shifts), 1),
                       "max_hz": round(max(shifts), 1)}
            passes.append({
                "satellite": name,
                # 内部排序键：rise_time 只有 HH:MM:SS，跨午夜按字符串排序会把
                # 明天 05:34 排到今晚 20:48 前面。按真实 epoch 排序，输出前删除。
                "_rise_epoch": t_rise,
                # UTC 规范字段（P1-14）：全链唯一权威时刻，带 Z、带日期。
                # 本地字段仅为兼容旧消费方保留，禁止在 AI/界面文案里当权威值。
                "rise_utc": _iso_utc(t_rise),
                "culmination_utc": _iso_utc(t_cul),
                "set_utc": _iso_utc(t_set),
                "rise_epoch_unix": round(t_rise, 3),
                "culmination_epoch_unix": round(t_cul, 3),
                "set_epoch_unix": round(t_set, 3),
                "time_basis": "utc",
                "legacy_time_fields_tz": "local",
                "rise_time": time.strftime(tfmt, time.localtime(t_rise)),
                "rise_azimuth": round(s_rise["azimuth"], 1),
                "culmination_time": time.strftime(tfmt, time.localtime(t_cul)),
                "max_elevation": round(s_cul["elevation"], 1),
                "culmination_azimuth": round(s_cul["azimuth"], 1),
                "set_time": time.strftime(tfmt, time.localtime(t_set)),
                "set_azimuth": round(s_set["azimuth"], 1),
                "duration_s": round(t_set - t_rise),
                "doppler_hz": dop,
                # 真实性透出：身份、历元、新鲜度、精度风险
                "tle_verified": identity["status"] == "verified",
                "tle_epoch_utc": fresh.get("epoch_utc"),
                "tle_tier": fresh["tier"],
                "tle_tier_label": fresh["label"],
                "tle_age_days": fresh["age_days"],
                "tle_cache_time_utc": (
                    iso_utc_z(rec["fetched_at"])
                    if rec.get("fetched_at") is not None else None),
                "refresh_status": rec.get("refresh_status", "unknown"),
                "refresh_error": rec.get("refresh_error", ""),
                "accuracy_risk": acc["risk"],
                "accuracy_note": acc["note"],
                "time_precision_s": acc["time_precision_s"],
                # 精度档（P1-13）：面板/AI 都读同一份算法与网格声明，
                # 不再各自猜「这个时刻到底准到秒还是准到分」。
                "precision_tier": ("second" if acc["time_precision_s"] <= 1
                                   else "minute"),
                "algorithm": PASS_ALGORITHM,
                "coarse_step_s": coarse_step,
                "fine_step_s": fine_step,
                "bisect_tol_s": PASS_BISECT_TOL_S,
            })
            i = j
    passes.sort(key=lambda p: p["_rise_epoch"])
    for p in passes:
        p.pop("_rise_epoch", None)
    return passes, degraded


def predict_passes(
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    hours: float = 24.0,
    min_elevation: float = 10.0,
    satellite_type: str = "all",
    nominal_freq_hz: Optional[float] = None,
    start_unix: Optional[float] = None,
    tle_records: Optional[Dict[int, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """预测未来 hours 小时内的卫星过境事件（列表兼容接口）。

    ``observer_alt`` 单位是**公里**（与 ``compute_satellite_state`` /
    ``wgs72_geodetic_to_ecef_km`` 同一 WGS-72 km 口径）。站址配置存米，调用方先
    ``/1000.0``——传米会把站址抬到几百公里，仰角与升起时刻全错。

    ``start_unix`` 显式 UTC 秒；缺省取 TimeEngine。引擎不可用时抛
    ``TimeBasisUnavailable``，绝不用墙钟顶替（否则「下一颗什么时候过境」
    会得到一个看似正常、实则对应另一时刻的答案）。

    ``tle_records`` 为 CATNR → 记录 的权威覆盖（证据快照回放用）：给了就
    不联网取数，缺的星记 ``tle_unavailable``。

    自适应粗/细扫描（60s 粗扫 + 二分收敛 + 2s 中天采样）。每条结果都附带
    TLE 身份/历元/新鲜度/精度风险字段；过期或失效时时刻自动降到分钟级。
    """
    return _predict_passes_impl(
        observer_lat, observer_lon, observer_alt, hours,
        min_elevation, satellite_type, nominal_freq_hz,
        start_unix=start_unix, tle_records=tle_records)[0]


def _report_tle_policy(allow_stale: bool) -> Dict[str, Any]:
    """报告层暴露的 TLE 新鲜度阈值快照；唯一真值在 ``tle_integrity``。

    旧实现在 ``predict_passes_report`` 的三条返回路径各写一份
    ``24.0 / 7.0 / 30.0`` 字面量：权威常量一改，报告会静默说谎，而且
    三处必须同时改对。这里用**模块属性**动态读取（不是 ``from ... import``
    绑定值），常量变更或 monkeypatch 都会实时跟随 —— 这是从 QGIS 3.44.15
    「CRS/口径唯一真值 + 常态对拍」学到的治理次序，不是照搬它的坐标栈。

    口径边界（同名 policy 但不同事实源，不许合并）：
    * 本字典 = 新鲜度 tier 的四档阈值报告快照，键集合与数值保持原样；
    * ``desktop/sat_track_panel._tle_policy`` 走 ``tracking_policy()``，
      返回 short_tag / label / severity 等展示与闸门字段；
    * ``builtin_tle_meta.synthetic_tle_policy`` 是合成 TLE 处置策略；
    * ``tle_integrity.age_band`` 是 31-90d / >90d 的**展示五档**，
      不进本字典，调用方要展示档位请直接用 ``age_band``。
    """
    try:
        from . import tle_integrity as _ti
    except ImportError:  # 扁平导入（脚本直接把 mbdsdr_ai 挂进 sys.path）
        import tle_integrity as _ti
    return {
        "allow_stale": bool(allow_stale),
        "fresh_max_hours": _ti.FRESH_MAX_HOURS,
        "usable_max_days": _ti.USABLE_MAX_DAYS,
        "expired_max_days": _ti.EXPIRED_MAX_DAYS,
    }


def predict_passes_report(
    observer_lat: float,
    observer_lon: float,
    observer_alt: float = 0.0,
    hours: float = 24.0,
    min_elevation: float = 10.0,
    satellite_type: str = "all",
    nominal_freq_hz: Optional[float] = None,
    allow_stale: bool = True,
    require_trusted_station: bool = False,
    start_unix: Optional[float] = None,
) -> Dict[str, Any]:
    """过境面板用的完整报告：过境列表 + 被跳过/降级的诚实清单。

    ``allow_stale=False`` 时过期/失效 TLE 默认不参与过境（目录默认口径）；
    无论是否放行，``degraded`` 都会逐条说明原因，调用方不得静默忽略。

    ``require_trusted_station=True`` 时先评站址可信度（P11），口径为**只读/
    计算**：缺坐标/缺省兜底 → 不计算任何过境，``degraded`` 留痕
    ``station_untrusted``；显式 (0,0)/海上坐标照常计算，但把可疑位置原因写进
    ``station.station_warning`` 与 ``degraded`` 的 ``station_warning`` 条目。
    """
    from .station import trust_for_calculation, station_from_user

    station_ev = trust_for_calculation(station_from_user(
        observer_lat, observer_lon, observer_alt))
    if require_trusted_station and not station_ev["trusted"]:
        return {
            "n_passes": 0,
            "passes": [],
            "degraded": [{
                "satellite": "（站址）", "catnr": 0,
                "reason": "station_untrusted",
                "detail": "；".join(station_ev["reasons"]),
            }],
            "station": station_ev,
            "tle_policy": _report_tle_policy(allow_stale),
        }
    try:
        passes, degraded = _predict_passes_impl(
            observer_lat, observer_lon, observer_alt, hours,
            min_elevation, satellite_type, nominal_freq_hz, allow_stale,
            start_unix)
    except TimeBasisUnavailable as exc:
        # 报告层走现有 degraded 通道如实留痕：不返回「0 次过境」的假答案。
        return {
            "n_passes": 0,
            "passes": [],
            "degraded": [{
                "satellite": "（时间基准）", "catnr": 0,
                "reason": "time_basis_unavailable",
                "detail": str(exc),
            }],
            "station": station_ev,
            "tle_policy": _report_tle_policy(allow_stale),
        }
    if station_ev.get("station_warning"):
        # 放宽必须留痕：位置被启发式怀疑也要进降级清单，用户看得见。
        # 放在末尾：站址 warning 是「照常计算但位置可疑」，不该抢掉
        # 首条（首条仍属于真正导致跳过/降级的原因，如 identity_mismatch）。
        degraded = list(degraded) + [{
            "satellite": "（站址）", "catnr": 0,
            "reason": "station_warning",
            "detail": station_ev["station_warning"],
        }]
    return {
        "n_passes": len(passes),
        "passes": passes,
        "degraded": degraded,
        "station": station_ev,
        "tle_policy": _report_tle_policy(allow_stale),
    }
