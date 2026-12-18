# SPDX-License-Identifier: MIT
"""
sky_resolver.py — 星表/行星/深空/卫星的统一解析与反查层
=======================================================

这一层把仓内已有的几套目录接到同一条坐标链上，回答四类问题：

1. 某个名字是什么（恒星 / 行星 / 月球 / 太阳 / 深空天体 / 卫星）；
2. 当前时刻、给定站点，天上有什么（按星等/仰角过滤）；
3. 给定一个指向（方位角/仰角），反查最近的星/行星/深空/卫星；
4. 目标在给定时刻的地平坐标与可见性。

坐标链不另造：J2000 -> 岁差/章动 -> 当地地平 全部复用
:mod:`mbdsdr_ai.celestial_geometry`；行星/月球复用
:mod:`mbdsdr_ai.astronomy.planets`；深空复用
:mod:`mbdsdr_ai.astronomy.dso`；恒星复用
:mod:`mbdsdr_ai.skyengine.star_catalog`。本模块只做查询、过滤与反查。

输出全部是 JSON 友好的普通 dict/list（numpy 标量已转 float/int），
上层界面/agent 可直接消费。卫星解析依赖 TLE；离线无缓存时如实返回
``degraded``，绝不编造轨道。
"""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .celestial_geometry import (
    GroundStation,
    altaz_to_j2000,
    azalt_from_vec,
    azalt_from_vec_many,
    j2000_to_altaz,
    j2000_to_altaz_many,
    vec_from_azalt,
    vec_from_radec,
)
# 禁网判定用叶子模块的公开名：orbit 并没有保留 `_network_disabled` 别名，
# 旧写法 `from .orbit import _network_disabled` 一直抛 ImportError 并被吞掉，
# 结果「可见卫星」永远返回空、天气模块的离线判定永远为 False。
from .net_policy import network_disabled

logger = logging.getLogger(__name__)

__all__ = [
    "PLANET_ZH",
    "SUN_ZH",
    "MOON_ZH",
    "now_unix",
    "make_station",
    "resolve_object",
    "object_info",
    "visible_objects",
    "visible_satellites_now",
    "resolve_pointing",
    "angular_separation_deg",
]

#: 行星英文名 -> 中文名（与 astronomy.planets.compute_all 的键一致）
PLANET_ZH: Dict[str, str] = {
    "mercury": "水星",
    "venus": "金星",
    "mars": "火星",
    "jupiter": "木星",
    "saturn": "土星",
    "uranus": "天王星",
    "neptune": "海王星",
}
SUN_ZH = "太阳"
MOON_ZH = "月球"

#: 中文/常用别名 -> 规范名
_ALIASES: Dict[str, str] = {
    "sun": "sun", "solar": "sun", "太阳": "sun",
    "moon": "moon", "luna": "moon", "月球": "moon", "月亮": "moon",
    "mercury": "mercury", "水星": "mercury",
    "venus": "venus", "金星": "venus",
    "mars": "mars", "火星": "mars",
    "jupiter": "jupiter", "木星": "jupiter",
    "saturn": "saturn", "土星": "saturn",
    "uranus": "uranus", "天王星": "uranus",
    "neptune": "neptune", "海王星": "neptune",
    "iss": "ISS (ZARYA)", "国际空间站": "ISS (ZARYA)",
    "noaa19": "NOAA 19", "noaa 19": "NOAA 19",
}

_STAR_CACHE: Dict[str, Any] = {"catalog": None, "error": ""}
_ZH_NAME_CACHE: Dict[str, Any] = {"index": None, "by_hyg": None, "by_hip": None,
                                  "by_name": None, "error": ""}


def now_unix(when_unix: Optional[float] = None) -> float:
    """统一时间口径：显式 Unix 秒优先，否则 TimeEngine（模拟时刻优先）。"""
    if when_unix is not None:
        return float(when_unix)
    try:
        from .new_spacetime import get_time_engine
        return float(get_time_engine().now_unix())
    except Exception as e:  # noqa: BLE001 - 引擎不可用时退墙钟
        # 墙钟 = 未校时口径：能出数但必须留痕，否则「模拟时刻」静默失效。
        logger.debug("时基引擎不可用，now_unix 退墙钟: %s", e)
        return time.time()


def _jd_from_unix(unix_s: float) -> float:
    return float(unix_s) / 86400.0 + 2440587.5


def _norm360(x: float) -> float:
    return float(x) % 360.0


def _norm180(x: float) -> float:
    x = (float(x) + 180.0) % 360.0 - 180.0
    return x


def make_station(latitude_deg: float, longitude_deg: float,
                 altitude_m: float = 0.0) -> GroundStation:
    """构造统一地面站（注意 GroundStation 参数顺序是 lon, lat）。"""
    return GroundStation(longitude_deg=float(longitude_deg),
                         latitude_deg=float(latitude_deg),
                         elevation_m=float(altitude_m))


# ---------------------------------------------------------------------------
# 延迟加载 / 名称缓存
# ---------------------------------------------------------------------------
def _get_catalog():
    if _STAR_CACHE["catalog"] is not None or _STAR_CACHE["error"]:
        return _STAR_CACHE["catalog"]
    try:
        from .skyengine.star_catalog import get_catalog
        _STAR_CACHE["catalog"] = get_catalog()
    except Exception as e:  # noqa: BLE001 - 数据缺失时如实降级
        _STAR_CACHE["error"] = f"星表不可用: {e}"
        _STAR_CACHE["catalog"] = None
    return _STAR_CACHE["catalog"]


def _get_zh_names() -> Dict[str, Any]:
    """中文星名索引（HIP/HYG -> 中文名，以及中文别名 -> 记录）。"""
    if _ZH_NAME_CACHE["index"] is not None or _ZH_NAME_CACHE["error"]:
        return _ZH_NAME_CACHE
    try:
        from .skyengine.xingguan import load_xingguan_star_names
        idx = load_xingguan_star_names()
        by_name: Dict[str, Any] = {}
        for rec in idx.by_hip.values():
            keys = [rec.zh_name, *rec.alt_names]
            for k in keys:
                k = str(k or "").strip().lower()
                if k and k not in by_name:
                    by_name[k] = rec
        _ZH_NAME_CACHE.update(index=idx, by_hyg=idx.by_hyg_id, by_hip=idx.by_hip,
                              by_name=by_name, error="")
    except Exception as e:  # noqa: BLE001 - 中文名只是增强，不是硬依赖
        logger.debug("中文星名索引不可用（按无中文名继续）: %s", e)
        _ZH_NAME_CACHE.update(index=None, by_hyg=None, by_hip=None,
                              by_name=None, error=f"中文星名不可用: {e}")
    return _ZH_NAME_CACHE


def _star_zh(hyg_id: int, hip: int) -> str:
    zh = _get_zh_names()
    rec = None
    if zh.get("by_hyg"):
        rec = zh["by_hyg"].get(int(hyg_id))
    if rec is None and zh.get("by_hip"):
        rec = zh["by_hip"].get(int(hip))
    return str(getattr(rec, "zh_name", "") or "") if rec else ""


# ---------------------------------------------------------------------------
# 天体位置
# ---------------------------------------------------------------------------
def _sun_radec(jd: float) -> Tuple[float, float]:
    """太阳地心赤经/赤纬（J2000 近似，与 dso.recommend_dso 同一公式）。"""
    from .astronomy.planets import _ecliptic_to_equatorial
    T = (jd - 2451545.0) / 36525.0
    sun_lon = _norm360(280.46646 + 36000.76983 * T)
    return _ecliptic_to_equatorial(sun_lon, 0.0)


def _radec_to_altaz(ra_deg: float, dec_deg: float, station: GroundStation,
                    jd: float) -> Tuple[float, float]:
    v = j2000_to_altaz(vec_from_radec(float(ra_deg), float(dec_deg)),
                       station, jd)
    return azalt_from_vec(v)


def _altaz_to_radec(az_deg: float, alt_deg: float, station: GroundStation,
                   jd: float) -> Tuple[float, float]:
    from .celestial_geometry import radec_from_vec
    v = altaz_to_j2000(vec_from_azalt(float(az_deg), float(alt_deg)),
                       station, jd)
    return radec_from_vec(v)


def angular_separation_deg(ra1: float, dec1: float,
                           ra2: float, dec2: float) -> float:
    """两个赤道坐标的球面角距（度）。"""
    r1, d1 = math.radians(ra1), math.radians(dec1)
    r2, d2 = math.radians(ra2), math.radians(dec2)
    cos_sep = (math.sin(d1) * math.sin(d2)
               + math.cos(d1) * math.cos(d2) * math.cos(r2 - r1))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def _planet_records(jd: float) -> List[Dict[str, Any]]:
    from .astronomy.planets import compute_all
    out: List[Dict[str, Any]] = []
    try:
        planets = compute_all(jd)
    except Exception as exc:  # noqa: BLE001 - 行星历表缺失时保留恒星/DSO
        # 行星算不出来 ≠ 天上没有行星：上层仍会列出恒星/深空，日志说明缺的是行星
        logger.debug("sky_resolver 行星历表计算失败（只保留恒星/DSO）: %s", exc)
        return out
    for name, p in planets.items():
        if name == "moon":
            kind, zh = "moon", MOON_ZH
        else:
            kind, zh = "planet", PLANET_ZH.get(name, name)
        out.append({
            "kind": kind,
            "name": name,
            "name_zh": zh,
            "ra_deg": float(p.ra_deg),
            "dec_deg": float(p.dec_deg),
            "magnitude": float(p.magnitude),
            "distance_au": float(p.distance_au),
            "angular_diameter_arcsec": float(p.angular_diameter_arcsec),
        })
    try:
        ra, dec = _sun_radec(jd)
        out.append({
            "kind": "sun", "name": "sun", "name_zh": SUN_ZH,
            "ra_deg": float(ra), "dec_deg": float(dec),
            "magnitude": -26.74, "distance_au": 1.0,
            "angular_diameter_arcsec": 1919.0,
        })
    except Exception as e:  # noqa: BLE001
        # 太阳没算出来就不进清单（其余行星照常给）；留痕区分「太阳历表缺」与「没画」。
        logger.debug("太阳位置计算失败（记录中略去 sun）: %s", e)
    return out


def _dso_records():
    try:
        from .astronomy.dso import load_dso_catalog
        return load_dso_catalog()
    except Exception as e:  # noqa: BLE001 - DSO 缺失不阻断恒星/行星
        logger.debug("深空目录不可用（DSO 段留空）: %s", e)
        return None


def _with_altaz(rec: Dict[str, Any], station: Optional[GroundStation],
                jd: float) -> Dict[str, Any]:
    out = dict(rec)
    if station is not None:
        az, alt = _radec_to_altaz(rec["ra_deg"], rec["dec_deg"], station, jd)
        out["az_deg"] = round(az, 4)
        out["alt_deg"] = round(alt, 4)
        out["visible"] = bool(alt > 0.0)
    return out


# ---------------------------------------------------------------------------
# 名字解析
# ---------------------------------------------------------------------------
def _canonical_name(query: str) -> str:
    q = str(query or "").strip()
    low = q.lower()
    if low in _ALIASES:
        return _ALIASES[low]
    for key, val in _ALIASES.items():
        if len(key) >= 4 and key in low:
            return val
    return q


def _find_star(query: str) -> Optional[Dict[str, Any]]:
    cat = _get_catalog()
    if cat is None:
        return None
    st = cat.find_by_name(query)
    if st is None:
        # HIP/HYG 编号直查（如 "HIP 32349"），用公开数组+公开 dataclass 组装
        m = re.match(r"^\s*(HIP|HYG)\s*(\d+)\s*$", query, re.IGNORECASE)
        if m:
            num = int(m.group(2))
            arr = cat.hip if m.group(1).upper() == "HIP" else cat.hyg_id
            idx = np.nonzero(np.asarray(arr) == num)[0]
            if len(idx):
                from .skyengine.star_catalog import CatalogStar
                i = int(idx[0])
                st = CatalogStar(
                    hyg_id=int(cat.hyg_id[i]), hip=int(cat.hip[i]),
                    name=str(cat.name[i]), con=str(cat.con[i]),
                    spect=str(cat.spect[i]), ra_deg=float(cat.ra_deg[i]),
                    dec_deg=float(cat.dec_deg[i]), vmag=float(cat.vmag[i]),
                    bv=float(cat.bv[i]), dist_pc=float(cat.dist_pc[i]))
    if st is not None:
        return {
            "kind": "star", "name": st.name or f"HIP {st.hip}",
            "name_zh": _star_zh(st.hyg_id, st.hip),
            "ra_deg": float(st.ra_deg), "dec_deg": float(st.dec_deg),
            "magnitude": float(st.vmag), "constellation": st.con,
            "spectral_type": st.spect, "hip": int(st.hip),
            "hyg_id": int(st.hyg_id), "distance_pc": float(st.dist_pc),
        }
    # 中文名/别名 -> HIP -> 星表
    zh = _get_zh_names()
    rec = (zh.get("by_name") or {}).get(str(query).strip().lower())
    if rec is None:
        return None
    idx = None
    try:
        idx = np.nonzero(cat.hip == int(rec.hip))[0]
    except Exception as e:  # noqa: BLE001
        # 星表定位失败 → 下面走「按中文名记录的坐标」分支；留痕便于分辨两种路径。
        logger.debug("按 HIP 定位星表失败（改用中文名记录坐标）: %s", e)
        idx = None
    if idx is None or len(idx) == 0:
        # 中文名有记录但星表里没有对应 HIP：按记录坐标返回（若可用）
        if rec.mapped and getattr(rec, "ra_deg", None) is not None:
            return {
                "kind": "star", "name": f"HIP {rec.hip}",
                "name_zh": rec.zh_name,
                "ra_deg": float(rec.ra_deg), "dec_deg": float(rec.dec_deg),
                "magnitude": float(rec.vmag) if rec.vmag is not None else None,
                "constellation": rec.con, "hip": int(rec.hip),
            }
        return None
    i = int(idx[0])
    return {
        "kind": "star",
        "name": str(cat.name[i]) or f"HIP {int(cat.hip[i])}",
        "name_zh": rec.zh_name or _star_zh(int(cat.hyg_id[i]), int(cat.hip[i])),
        "ra_deg": float(cat.ra_deg[i]), "dec_deg": float(cat.dec_deg[i]),
        "magnitude": float(cat.vmag[i]), "constellation": str(cat.con[i]),
        "spectral_type": str(cat.spect[i]), "hip": int(cat.hip[i]),
        "hyg_id": int(cat.hyg_id[i]), "distance_pc": float(cat.dist_pc[i]),
    }


def _find_dso(query: str) -> Optional[Dict[str, Any]]:
    cat = _dso_records()
    if cat is None:
        return None
    entry = cat.get(query)
    if entry is None:
        low = str(query).strip().lower()
        for e in cat:
            names = [e.name, e.name_en, e.zh_name, *e.aliases_en, *e.aliases_zh]
            if any(str(n).strip().lower() == low for n in names if n):
                entry = e
                break
    if entry is None:
        return None
    return {
        "kind": "dso", "name": entry.name,
        "name_zh": entry.zh_name, "name_en": entry.name_en,
        "aliases_en": list(entry.aliases_en), "aliases_zh": list(entry.aliases_zh),
        "dso_type": entry.dso_type, "catalog_type": entry.catalog_type,
        "ra_deg": float(entry.ra_deg), "dec_deg": float(entry.dec_deg),
        "magnitude": (float(entry.magnitude)
                      if entry.magnitude is not None else None),
        "size_arcmin": (float(entry.size_arcmin)
                        if entry.size_arcmin is not None else None),
        "constellation": entry.constellation,
    }


def _find_planet(query: str, jd: float) -> Optional[Dict[str, Any]]:
    canon = _canonical_name(query)
    for rec in _planet_records(jd):
        if rec["name"].lower() == canon.lower() or rec["name_zh"] == canon:
            return dict(rec)
    return None


def _find_satellite(query: str) -> Optional[Dict[str, Any]]:
    from .orbit import BUILTIN_SATS
    canon = _canonical_name(query)
    if canon in BUILTIN_SATS:
        return {"kind": "satellite", "name": canon,
                "norad": int(BUILTIN_SATS[canon]), "name_zh": ""}
    upper = canon.upper()
    for name, norad in BUILTIN_SATS.items():
        if name.upper() == upper or upper in name.upper():
            return {"kind": "satellite", "name": name,
                    "norad": int(norad), "name_zh": ""}
    return None


def resolve_object(name: str, *, latitude_deg: Optional[float] = None,
                   longitude_deg: Optional[float] = None,
                   altitude_m: float = 0.0,
                   when_unix: Optional[float] = None,
                   include_satellites: bool = True) -> Dict[str, Any]:
    """按名字解析任意天体。

    返回 ``{"found": bool, "query": str, "kind": str|None, "object": dict|None,
    "time_unix": float, "notes": [...]}``。若给了站点，object 里会补
    ``az_deg/alt_deg/visible``。卫星只在内置 TLE 表内；离线取不到 TLE 时
    仍可解析出卫星身份，但位置字段留空并写明原因。
    """
    query = str(name or "").strip()
    if not query:
        return {"found": False, "query": query, "kind": None, "object": None,
                "error": "名称为空，请提供恒星/行星/深空/卫星名"}
    t = now_unix(when_unix)
    jd = _jd_from_unix(t)
    station = (make_station(latitude_deg, longitude_deg, altitude_m)
               if latitude_deg is not None and longitude_deg is not None else None)
    notes: List[str] = []

    obj: Optional[Dict[str, Any]] = None
    for finder in (lambda: _find_planet(query, jd),
                   lambda: _find_star(query),
                   lambda: _find_dso(query),
                   (lambda: _find_satellite(query)) if include_satellites else (lambda: None)):
        try:
            obj = finder()
        except Exception as e:  # noqa: BLE001 - 单个目录失败不影响其它目录
            logger.debug("可见天体：目录查询失败: %s", e)
            notes.append(f"目录查询失败: {e}")
            obj = None
        if obj:
            break

    if obj is None:
        return {"found": False, "query": query, "kind": None, "object": None,
                "time_unix": t, "notes": notes,
                "error": f"未找到天体 {query!r}；可尝试英文 proper 名、M/NGC 编号、"
                         f"行星中文名或内置卫星名"}

    if obj["kind"] == "satellite":
        if latitude_deg is None or longitude_deg is None:
            notes.append("未提供观测者坐标，仅返回卫星身份；"
                         "位置需 observer_lat/observer_lon")
        else:
            result = _satellite_state(obj["name"], latitude_deg, longitude_deg,
                                      altitude_m, t)
            if result is None:
                notes.append("卫星 TLE 不可用（离线且无缓存），仅返回身份，不位置")
            else:
                obj.update(result)
    elif station is not None:
        obj = _with_altaz(obj, station, jd)

    return {"found": True, "query": query, "kind": obj["kind"], "object": obj,
            "time_unix": t, "notes": notes}


#: 兼容：object_info 与 resolve_object 同义
def object_info(name: str, **kwargs) -> Dict[str, Any]:
    return resolve_object(name, **kwargs)


def _satellite_state(name: str, lat: Optional[float], lon: Optional[float],
                     alt_m: float, t: float) -> Optional[Dict[str, Any]]:
    if lat is None or lon is None:
        return None
    try:
        from .orbit import compute_satellite_state
        st = compute_satellite_state(name, float(lat), float(lon),
                                     float(alt_m), when=float(t))
    except Exception as e:  # noqa: BLE001 - TLE/网络不可用时诚实降级
        logger.debug("卫星状态不可用（%s，按无坐标返回）: %s", name, e)
        return None
    if st is None:
        return None
    return {
        "az_deg": round(float(st["azimuth"]), 4),
        "alt_deg": round(float(st["elevation"]), 4),
        "visible": bool(st["elevation"] > 0.0),
        "range_km": float(st["range_km"]),
        "range_rate_kms": float(st["range_rate_kms"]),
        "altitude_km": float(st["altitude_km"]),
        "sunlit": st.get("sunlit"),
        "tle_epoch": st.get("epoch", ""),
    }


# ---------------------------------------------------------------------------
# 当前可见天体
# ---------------------------------------------------------------------------
def visible_objects(latitude_deg: float, longitude_deg: float,
                    altitude_m: float = 0.0,
                    when_unix: Optional[float] = None,
                    mag_limit: float = 5.5,
                    min_alt_deg: float = 10.0,
                    max_count: int = 60,
                    include_stars: bool = True,
                    include_planets: bool = True,
                    include_dso: bool = True,
                    dso_mag_limit: float = 8.0) -> Dict[str, Any]:
    """当前时刻地平线以上、亮于 ``mag_limit`` 的天体列表。

    - 恒星：整张 HYG 星表按星等裁剪后批量做坐标链，再按仰角过滤；
    - 行星/月球/太阳：Meeus 低精度历表；
    - 深空：Messier/NGC 亮天体，星等未知的条目不会声称可见；
    - 结果按“星等越亮、仰角越高”排序，``max_count`` 截断时如实标注。

    不联网、不调用卫星 TLE（卫星用 :func:`visible_satellites_now` 单独取）。
    """
    t = now_unix(when_unix)
    jd = _jd_from_unix(t)
    station = make_station(latitude_deg, longitude_deg, altitude_m)
    items: List[Dict[str, Any]] = []
    notes: List[str] = []
    counts = {"stars": 0, "planets": 0, "dso": 0, "solar": 0}
    catalog_available = False

    if include_stars:
        cat = _get_catalog()
        if cat is None:
            notes.append(_STAR_CACHE.get("error") or "星表不可用")
        else:
            catalog_available = True
            try:
                sel = np.nonzero(np.asarray(cat.vmag) <= float(mag_limit))[0]
                if len(sel):
                    ra = np.radians(np.asarray(cat.ra_deg[sel], dtype=float))
                    dec = np.radians(np.asarray(cat.dec_deg[sel], dtype=float))
                    vecs = np.column_stack([
                        np.cos(dec) * np.sin(ra),
                        np.sin(dec),
                        -np.cos(dec) * np.cos(ra),
                    ])
                    vv = j2000_to_altaz_many(vecs, station, jd)
                    az_arr, alt_arr = azalt_from_vec_many(vv)
                    keep = alt_arr >= float(min_alt_deg)
                    for k in np.nonzero(keep)[0]:
                        i = int(sel[k])
                        hip = int(cat.hip[i])
                        hyg = int(cat.hyg_id[i])
                        items.append({
                            "kind": "star",
                            "name": str(cat.name[i]) or f"HIP {hip}",
                            "name_zh": _star_zh(hyg, hip),
                            "ra_deg": float(cat.ra_deg[i]),
                            "dec_deg": float(cat.dec_deg[i]),
                            "magnitude": float(cat.vmag[i]),
                            "constellation": str(cat.con[i]),
                            "hip": hip, "hyg_id": hyg,
                            "az_deg": round(float(az_arr[k]), 3),
                            "alt_deg": round(float(alt_arr[k]), 3),
                            "visible": True,
                        })
                    counts["stars"] = len(items)
            except Exception as e:  # noqa: BLE001 - 星表损坏时保留其它目录
                logger.debug("可见天体：恒星批量计算失败: %s", e)
                notes.append(f"恒星批量计算失败: {e}")

    if include_planets:
        try:
            for rec in _planet_records(jd):
                rec = _with_altaz(rec, station, jd)
                if rec.get("alt_deg", -90.0) < float(min_alt_deg):
                    continue
                if rec["kind"] in ("sun", "moon"):
                    counts["solar"] += 1
                else:
                    counts["planets"] += 1
                items.append(rec)
        except Exception as e:  # noqa: BLE001
            logger.debug("可见天体：行星/月球计算失败: %s", e)
            notes.append(f"行星/月球计算失败: {e}")

    if include_dso:
        cat_dso = _dso_records()
        if cat_dso is None:
            notes.append("深空目录不可用")
        else:
            try:
                for e in cat_dso:
                    if e.magnitude is None or float(e.magnitude) > float(dso_mag_limit):
                        continue
                    rec = {
                        "kind": "dso", "name": e.name,
                        "name_zh": e.zh_name, "name_en": e.name_en,
                        "dso_type": e.dso_type,
                        "ra_deg": float(e.ra_deg), "dec_deg": float(e.dec_deg),
                        "magnitude": float(e.magnitude),
                        "size_arcmin": (float(e.size_arcmin)
                                        if e.size_arcmin is not None else None),
                        "constellation": e.constellation,
                    }
                    rec = _with_altaz(rec, station, jd)
                    if rec.get("alt_deg", -90.0) < float(min_alt_deg):
                        continue
                    counts["dso"] += 1
                    items.append(rec)
            except Exception as e:  # noqa: BLE001
                logger.debug("可见天体：深空目录计算失败: %s", e)
                notes.append(f"深空目录计算失败: {e}")

    # 太阳/月球即使很亮也照常列出；排序看“是否适合观测”而非纯亮度
    def _sort_key(it: Dict[str, Any]):
        kind_rank = {"moon": 0, "planet": 1, "sun": 2, "dso": 3, "star": 4}.get(
            it.get("kind", "star"), 5)
        mag = it.get("magnitude")
        mag = 99.0 if mag is None else float(mag)
        return (kind_rank, mag, -float(it.get("alt_deg", 0.0)))

    items.sort(key=_sort_key)
    total = len(items)
    truncated = total > int(max_count)
    if truncated:
        items = items[:int(max_count)]

    return {
        "time_unix": t,
        "time_utc": _iso_utc(t),
        "station": {"latitude_deg": float(latitude_deg),
                    "longitude_deg": float(longitude_deg),
                    "altitude_m": float(altitude_m)},
        "limits": {"mag_limit": float(mag_limit),
                   "min_alt_deg": float(min_alt_deg),
                   "dso_mag_limit": float(dso_mag_limit),
                   "max_count": int(max_count)},
        "catalog_available": catalog_available,
        "counts": counts,
        "total": total,
        "truncated": truncated,
        "objects": items,
        "notes": notes,
    }


def _iso_utc(unix_s: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(unix_s), timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC")


def visible_satellites_now(latitude_deg: float, longitude_deg: float,
                           altitude_m: float = 0.0,
                           when_unix: Optional[float] = None,
                           min_elevation_deg: float = 5.0,
                           satellite_type: str = "all") -> Dict[str, Any]:
    """当前时刻地平线以上的内置卫星（真 SGP4 + TLE）。

    TLE 需要联网或本地缓存；离线且无缓存时返回空列表 + ``degraded``
    说明，不编造轨道。
    """
    t = now_unix(when_unix)
    try:
        from .orbit import visible_satellites
        sats = visible_satellites(float(latitude_deg), float(longitude_deg),
                                  float(altitude_m),
                                  min_elevation=float(min_elevation_deg),
                                  satellite_type=str(satellite_type),
                                  when=float(t))
    except Exception as e:  # noqa: BLE001
        logger.debug("可见卫星计算失败（返回空清单 + 原因）: %s", e)
        return {"time_unix": t, "satellites": [], "count": 0,
                "degraded": [{"reason": "satellite_unavailable",
                              "detail": str(e)}]}
    out = []
    for s in sats:
        out.append({
            "kind": "satellite", "name": s.get("satellite"),
            "az_deg": round(float(s.get("azimuth", 0.0)), 3),
            "alt_deg": round(float(s.get("elevation", 0.0)), 3),
            "range_km": float(s.get("range_km", 0.0)),
            "range_rate_kms": float(s.get("range_rate_kms", 0.0)),
            "sunlit": s.get("sunlit"),
            "visible": bool(s.get("elevation", 0.0) > 0.0),
            "tle_epoch": s.get("epoch", ""),
        })
    degraded = []
    if network_disabled():
        degraded.append({"reason": "offline",
                         "detail": "离线模式：仅本地 TLE 缓存参与计算"})
    if not out and not degraded:
        degraded.append({"reason": "no_satellite_above_threshold",
                         "detail": "当前没有内置卫星高于给定仰角；也可能是 TLE 未缓存"})
    return {"time_unix": t, "time_utc": _iso_utc(t),
            "min_elevation_deg": float(min_elevation_deg),
            "satellite_type": satellite_type,
            "satellites": out, "count": len(out), "degraded": degraded}


# ---------------------------------------------------------------------------
# 指向反查
# ---------------------------------------------------------------------------
def resolve_pointing(az_deg: float, alt_deg: float,
                     latitude_deg: float, longitude_deg: float,
                     altitude_m: float = 0.0,
                     when_unix: Optional[float] = None,
                     tolerance_deg: float = 2.0,
                     mag_limit: float = 6.5,
                     include_dso: bool = True,
                     include_planets: bool = True,
                     include_satellites: bool = False,
                     max_matches: int = 8) -> Dict[str, Any]:
    """给定地平指向，反查最可能的天体（恒星/行星/月球/太阳/深空/卫星）。

    先在指向处把 Alt/Az 反变换到 J2000 赤道坐标，再用球面角距在
    星表/行星/深空里找锥内目标；卫星按当时 Alt/Az 单独比较。
    返回按角距升序的 ``matches``，以及 ``best``（锥内最近者或 None）。
    """
    t = now_unix(when_unix)
    jd = _jd_from_unix(t)
    station = make_station(latitude_deg, longitude_deg, altitude_m)
    ra0, dec0 = _altaz_to_radec(az_deg, alt_deg, station, jd)
    matches: List[Dict[str, Any]] = []
    notes: List[str] = []

    if include_planets:
        try:
            for rec in _planet_records(jd):
                sep = angular_separation_deg(ra0, dec0, rec["ra_deg"],
                                             rec["dec_deg"])
                if sep <= float(tolerance_deg):
                    m = dict(rec)
                    m["separation_deg"] = round(sep, 4)
                    m["az_deg"] = round(float(az_deg), 4)
                    m["alt_deg"] = round(float(alt_deg), 4)
                    matches.append(m)
        except Exception as e:  # noqa: BLE001
            logger.debug("指向反查：行星反查失败: %s", e)
            notes.append(f"行星反查失败: {e}")

    cat = _get_catalog()
    if cat is None:
        notes.append(_STAR_CACHE.get("error") or "星表不可用")
    else:
        try:
            sel = np.nonzero(np.asarray(cat.vmag) <= float(mag_limit))[0]
            if len(sel):
                ra = np.radians(np.asarray(cat.ra_deg[sel], dtype=float))
                dec = np.radians(np.asarray(cat.dec_deg[sel], dtype=float))
                # 指向单位向量（与 vec_from_radec 同一约定）
                pv = np.array([
                    math.cos(math.radians(dec0)) * math.sin(math.radians(ra0)),
                    math.sin(math.radians(dec0)),
                    -math.cos(math.radians(dec0)) * math.cos(math.radians(ra0)),
                ])
                vecs = np.column_stack([
                    np.cos(dec) * np.sin(ra),
                    np.sin(dec),
                    -np.cos(dec) * np.cos(ra),
                ])
                dot = np.clip(vecs @ pv, -1.0, 1.0)
                sep_arr = np.degrees(np.arccos(dot))
                for k in np.nonzero(sep_arr <= float(tolerance_deg))[0]:
                    i = int(sel[k])
                    hip = int(cat.hip[i])
                    hyg = int(cat.hyg_id[i])
                    matches.append({
                        "kind": "star",
                        "name": str(cat.name[i]) or f"HIP {hip}",
                        "name_zh": _star_zh(hyg, hip),
                        "ra_deg": float(cat.ra_deg[i]),
                        "dec_deg": float(cat.dec_deg[i]),
                        "magnitude": float(cat.vmag[i]),
                        "constellation": str(cat.con[i]),
                        "hip": hip, "hyg_id": hyg,
                        "separation_deg": round(float(sep_arr[k]), 4),
                        "az_deg": round(float(az_deg), 4),
                        "alt_deg": round(float(alt_deg), 4),
                    })
        except Exception as e:  # noqa: BLE001
            logger.debug("指向反查：恒星反查失败: %s", e)
            notes.append(f"恒星反查失败: {e}")

    if include_dso:
        cat_dso = _dso_records()
        if cat_dso is not None:
            try:
                for e in cat_dso:
                    sep = angular_separation_deg(ra0, dec0, e.ra_deg, e.dec_deg)
                    if sep <= float(tolerance_deg):
                        matches.append({
                            "kind": "dso", "name": e.name,
                            "name_zh": e.zh_name, "name_en": e.name_en,
                            "dso_type": e.dso_type,
                            "ra_deg": float(e.ra_deg), "dec_deg": float(e.dec_deg),
                            "magnitude": (float(e.magnitude)
                                          if e.magnitude is not None else None),
                            "size_arcmin": (float(e.size_arcmin)
                                            if e.size_arcmin is not None else None),
                            "constellation": e.constellation,
                            "separation_deg": round(sep, 4),
                            "az_deg": round(float(az_deg), 4),
                            "alt_deg": round(float(alt_deg), 4),
                        })
            except Exception as e:  # noqa: BLE001
                logger.debug("指向反查：深空反查失败: %s", e)
                notes.append(f"深空反查失败: {e}")

    if include_satellites:
        try:
            from .orbit import BUILTIN_SATS, compute_satellite_state
            for name in BUILTIN_SATS:
                st = compute_satellite_state(name, float(latitude_deg),
                                             float(longitude_deg),
                                             float(altitude_m), when=float(t))
                if st is None:
                    continue
                sep = _angular_sep_altaz(az_deg, alt_deg, st["azimuth"],
                                         st["elevation"])
                if sep <= float(tolerance_deg):
                    matches.append({
                        "kind": "satellite", "name": name,
                        "az_deg": round(float(st["azimuth"]), 4),
                        "alt_deg": round(float(st["elevation"]), 4),
                        "range_km": float(st["range_km"]),
                        "sunlit": st.get("sunlit"),
                        "separation_deg": round(sep, 4),
                    })
        except Exception as e:  # noqa: BLE001 - TLE 不可用时要诚实说明
            logger.debug("指向反查：卫星反查不可用: %s", e)
            notes.append(f"卫星反查不可用: {e}")

    matches.sort(key=lambda m: (float(m.get("separation_deg", 999.0)),
                                float(m.get("magnitude") or 99.0)))
    matches = matches[:int(max_matches)]
    return {
        "time_unix": t,
        "time_utc": _iso_utc(t),
        "pointing": {"az_deg": float(az_deg), "alt_deg": float(alt_deg)},
        "j2000": {"ra_deg": round(float(ra0), 6), "dec_deg": round(float(dec0), 6)},
        "station": {"latitude_deg": float(latitude_deg),
                    "longitude_deg": float(longitude_deg),
                    "altitude_m": float(altitude_m)},
        "tolerance_deg": float(tolerance_deg),
        "matches": matches,
        "best": matches[0] if matches else None,
        "notes": notes,
    }


def _angular_sep_altaz(az1: float, alt1: float, az2: float, alt2: float) -> float:
    """两个地平坐标的球面角距（度）。"""
    a1, e1 = math.radians(az1), math.radians(alt1)
    a2, e2 = math.radians(az2), math.radians(alt2)
    cos_sep = (math.sin(e1) * math.sin(e2)
               + math.cos(e1) * math.cos(e2) * math.cos(a2 - a1))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))
