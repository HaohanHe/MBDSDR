# SPDX-License-Identifier: MIT
"""
pointing_solver.py — 目标天体 -> 云台/转台指向指令解算
=======================================================

输入可以是：

- 名字（恒星/行星/月球/太阳/深空/内置卫星）；
- 赤道坐标 ``ra_deg`` / ``dec_deg``（J2000）；
- 地平坐标 ``az_deg`` / ``alt_deg``。

输出是上层界面可直接消费的一份“指向单”：当前地平坐标、大气折射/大气质量、
时角/视差角、±1 s 的角速度、机械限位可达性，以及云台指令
（rotctld 文本行、舵机脉宽、相对当前指向的转动量）。

坐标系：赤道<->地平全部复用 :mod:`mbdsdr_ai.celestial_geometry`；
折射/大气质量复用 :mod:`mbdsdr_ai.astronomy`；名字解析复用
:mod:`mbdsdr_ai.sky_resolver`。本模块只做“解算 + 指令生成”，不直接驱动硬件。
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "solve_pointing",
    "DEFAULT_LIMITS",
    "normalize_az",
    "shortest_az_delta",
]

#: 缺省机械限位（度）。旋转器/望远镜通常不允许指向地平以下。
DEFAULT_LIMITS: Dict[str, float] = {
    "alt_min_deg": 0.0,
    "alt_max_deg": 90.0,
    "az_min_deg": 0.0,
    "az_max_deg": 360.0,
}


def normalize_az(az_deg: float) -> float:
    return float(az_deg) % 360.0


def shortest_az_delta(target_az: float, current_az: float) -> float:
    """从当前方位转到目标方位的最短转角（度，正=顺时针）。"""
    return (float(target_az) - float(current_az) + 180.0) % 360.0 - 180.0


def _observer_params(observer: Any) -> Tuple[float, float, float]:
    """从 dict/对象里取 (lat, lon, alt_m)，缺字段抛 ValueError。"""
    if observer is None:
        raise ValueError("缺少观测者位置：请提供 observer={latitude_deg, longitude_deg, altitude_m}")

    def _get(*names):
        if isinstance(observer, dict):
            for n in names:
                if n in observer and observer[n] is not None:
                    return observer[n]
            return None
        for n in names:
            if hasattr(observer, n) and getattr(observer, n) is not None:
                return getattr(observer, n)
        return None

    lat = _get("latitude_deg", "lat_deg", "lat", "latitude")
    lon = _get("longitude_deg", "lon_deg", "lon", "longitude")
    alt = _get("altitude_m", "height_m", "elevation_m", "alt_m", "elevation", "alt")
    if lat is None or lon is None:
        raise ValueError("观测者缺少经纬度：需要 latitude_deg 与 longitude_deg")
    return float(lat), float(lon), float(alt or 0.0)


def _target_from_dict(target: Dict[str, Any], lat: float, lon: float,
                      alt_m: float, t: float) -> Dict[str, Any]:
    """把 dict 目标归一到 {ra_deg, dec_deg} 或 {az_deg, alt_deg}。"""
    def _f(*names):
        for n in names:
            if n in target and target[n] is not None:
                try:
                    return float(target[n])
                except (TypeError, ValueError):
                    pass
        return None

    ra = _f("ra_deg", "ra")
    dec = _f("dec_deg", "dec")
    az = _f("az_deg", "azimuth_deg", "az", "azimuth")
    alt = _f("alt_deg", "altitude_deg", "alt", "elevation_deg", "elevation")

    if ra is not None and dec is not None:
        return {"mode": "equatorial", "ra_deg": ra, "dec_deg": dec,
                "kind": target.get("kind", "custom"),
                "name": target.get("name", "custom"),
                "name_zh": target.get("name_zh", "")}
    if az is not None and alt is not None:
        return {"mode": "altaz", "az_deg": az, "alt_deg": alt,
                "kind": target.get("kind", "custom"),
                "name": target.get("name", "custom"),
                "name_zh": target.get("name_zh", "")}

    name = target.get("name") or target.get("object")
    if name:
        from .sky_resolver import resolve_object
        res = resolve_object(str(name), latitude_deg=lat, longitude_deg=lon,
                             altitude_m=alt_m, when_unix=t)
        if not res.get("found"):
            raise ValueError(res.get("error") or f"无法解析目标 {name!r}")
        obj = res["object"]
        if obj.get("kind") == "satellite":
            if obj.get("az_deg") is None or obj.get("alt_deg") is None:
                raise ValueError(
                    f"卫星 {name!r} 的位置不可用（TLE 离线且无缓存或未过境）")
            return {"mode": "altaz", "az_deg": float(obj["az_deg"]),
                    "alt_deg": float(obj["alt_deg"]),
                    "kind": "satellite", "name": obj.get("name", name),
                    "name_zh": obj.get("name_zh", ""),
                    "range_km": obj.get("range_km"),
                    "range_rate_kms": obj.get("range_rate_kms")}
        if obj.get("ra_deg") is None or obj.get("dec_deg") is None:
            raise ValueError(f"目标 {name!r} 没有可用坐标")
        return {"mode": "equatorial", "ra_deg": float(obj["ra_deg"]),
                "dec_deg": float(obj["dec_deg"]),
                "kind": obj.get("kind", "object"),
                "name": obj.get("name", name),
                "name_zh": obj.get("name_zh", "")}
    raise ValueError("target 需要 name / ra_deg+dec_deg / az_deg+alt_deg 之一")


def solve_pointing(target: Any, observer: Any = None,
                   when_unix: Optional[float] = None,
                   mount: str = "altaz",
                   limits: Optional[Dict[str, Any]] = None,
                   current_az_deg: Optional[float] = None,
                   current_alt_deg: Optional[float] = None,
                   pwm_min_us: float = 500.0,
                   pwm_max_us: float = 2500.0,
                   pressure_hpa: float = 1013.25,
                   temperature_c: float = 10.0,
                   humidity: float = 0.2) -> Dict[str, Any]:
    """解算指向。

    ``mount``: ``altaz``（默认）/ ``equatorial`` / ``dome``。
    ``limits``: 覆盖 :data:`DEFAULT_LIMITS` 中任意字段。
    ``current_az_deg/current_alt_deg``: 给了就附上最短转动量。
    """
    from .celestial_geometry import (
        altaz_to_j2000, azalt_from_vec, radec_from_vec, vec_from_azalt,
        vec_from_radec, j2000_to_altaz,
    )
    from .astronomy import Observer, compute_airmass, compute_refraction, jd_to_lst, unix_to_jd

    lat, lon, alt_m = _observer_params(observer)
    t = float(when_unix) if when_unix is not None else _engine_now()
    jd = unix_to_jd(t)

    station = _geo_station(lat, lon, alt_m)
    if isinstance(target, str):
        tgt = _target_from_dict({"name": target}, lat, lon, alt_m, t)
    elif isinstance(target, dict):
        tgt = _target_from_dict(target, lat, lon, alt_m, t)
    else:
        raise ValueError("target 需为名字字符串或 dict")

    notes: list[str] = []
    if tgt["mode"] == "equatorial":
        ra, dec = float(tgt["ra_deg"]), float(tgt["dec_deg"])
        v = j2000_to_altaz(vec_from_radec(ra, dec), station, jd)
        az, alt = azalt_from_vec(v)
    else:
        az, alt = normalize_az(tgt["az_deg"]), float(tgt["alt_deg"])
        v_eq = altaz_to_j2000(vec_from_azalt(az, alt), station, jd)
        ra, dec = radec_from_vec(v_eq)

    observer_legacy = Observer(latitude_deg=lat, longitude_deg=lon,
                               height_m=alt_m, pressure_hpa=float(pressure_hpa),
                               temperature_c=float(temperature_c),
                               humidity=float(humidity))
    try:
        refraction = float(compute_refraction(alt, observer_legacy))
    except Exception as exc:  # noqa: BLE001 - 极端低仰角时折射模型可能不适用
        # 折射模型在极端仰角不适用：按 0 处理并在 notes 里如实说明，不假装算过
        logger.debug("pointing_solver 折射修正失败 alt=%.3f（按 0 处理）: %s", alt, exc)
        refraction = 0.0
        notes.append("仰角过低，折射修正按 0 处理")
    apparent_alt = alt + refraction
    airmass = float(compute_airmass(alt))

    lst_rad = jd_to_lst(jd, lon)
    lst_deg = math.degrees(lst_rad) % 360.0
    ha = (lst_deg - ra + 180.0) % 360.0 - 180.0
    try:
        ha_r = math.radians(ha)
        lat_r = math.radians(lat)
        dec_r = math.radians(dec)
        parallactic = math.degrees(math.atan2(
            math.sin(ha_r),
            math.tan(lat_r) * math.cos(dec_r) - math.sin(dec_r) * math.cos(ha_r)))
    except Exception as exc:  # noqa: BLE001 - 极区/奇异点
        # 极区/奇异点解不出视差角：给 None（占位），不编一个数出来
        logger.debug("pointing_solver 视差角解算失败 ha=%.3f dec=%.3f（置 None）: %s",
                     ha, dec, exc)
        parallactic = None

    # 角速度：赤道目标按 ±1 s 差分；固定地平目标速度为 0
    if tgt["mode"] == "equatorial":
        az1, alt1 = _altaz_at(ra, dec, station, t - 1.0)
        az2, alt2 = _altaz_at(ra, dec, station, t + 1.0)
        d_alt = alt2 - alt1
        d_az = shortest_az_delta(az2, az1)
    else:
        d_alt = 0.0
        d_az = 0.0

    lim = dict(DEFAULT_LIMITS)
    if limits:
        for k, val in limits.items():
            if k in lim and val is not None:
                lim[k] = float(val)
    mount_type = str(mount or "altaz").lower()
    if mount_type not in ("altaz", "equatorial", "dome"):
        notes.append(f"未知 mount={mount!r}，按 altaz 处理")
        mount_type = "altaz"

    above_horizon = alt > 0.0
    in_alt = lim["alt_min_deg"] <= alt <= lim["alt_max_deg"]
    in_az = _az_in_range(az, lim["az_min_deg"], lim["az_max_deg"])
    reachable = bool(in_alt and in_az)
    if not reachable:
        reasons = []
        if not in_alt:
            reasons.append(f"仰角 {alt:.1f}° 超出机械限位 "
                           f"[{lim['alt_min_deg']:.0f}, {lim['alt_max_deg']:.0f}]")
        if not in_az:
            reasons.append(f"方位 {az:.1f}° 超出机械限位 "
                           f"[{lim['az_min_deg']:.0f}, {lim['az_max_deg']:.0f}]")
        notes.append("；".join(reasons))

    from .gimbal import angle_to_servo_us
    servo_az = None
    servo_el = None
    if mount_type in ("altaz", "dome"):
        servo_az = angle_to_servo_us(normalize_az(az), pwm_min_us, pwm_max_us,
                                     angle_min=0.0, angle_max=360.0)
    if mount_type in ("altaz", "equatorial"):
        servo_el = angle_to_servo_us(max(0.0, min(90.0, alt)), pwm_min_us,
                                     pwm_max_us, angle_min=0.0, angle_max=90.0)

    slew = None
    if current_az_deg is not None or current_alt_deg is not None:
        daz = (shortest_az_delta(az, current_az_deg)
               if current_az_deg is not None else None)
        dele = (alt - float(current_alt_deg)
                if current_alt_deg is not None else None)
        slew = {
            "delta_az_deg": (round(daz, 4) if daz is not None else None),
            "delta_alt_deg": (round(dele, 4) if dele is not None else None),
            "az_wrap": ("clockwise" if daz is not None and daz >= 0 else
                        "counterclockwise" if daz is not None else None),
        }

    command: Dict[str, Any] = {
        "rotctld_line": f"P {normalize_az(az):.2f} {max(0.0, min(90.0, alt)):.2f}",
        "gimbal": {
            "az_deg": round(normalize_az(az), 4),
            "el_deg": round(max(0.0, min(90.0, alt)), 4),
            "servo_us_az": round(servo_az, 1) if servo_az is not None else None,
            "servo_us_el": round(servo_el, 1) if servo_el is not None else None,
            "pwm_min_us": float(pwm_min_us),
            "pwm_max_us": float(pwm_max_us),
        },
        "slew": slew,
    }
    if mount_type == "equatorial":
        command["equatorial_mount"] = {
            "hour_angle_deg": round(ha, 4),
            "dec_deg": round(dec, 4),
            "note": "赤道仪先对极轴，再按 HA/Dec 转动；az/el 仅作监视",
        }
    elif mount_type == "dome":
        command["dome"] = {"azimuth_deg": round(normalize_az(az), 4),
                           "note": "圆顶只跟方位；仰角由望远镜/天线自身决定"}

    return {
        "ok": True,
        "time_unix": t,
        "time_utc": _iso_utc(t),
        "jd": round(jd, 6),
        "lst_deg": round(lst_deg, 5),
        "station": {"latitude_deg": lat, "longitude_deg": lon,
                    "altitude_m": alt_m},
        "target": tgt,
        "horizontal": {
            "az_deg": round(az, 4),
            "alt_deg": round(alt, 4),
            "apparent_alt_deg": round(apparent_alt, 4),
            "refraction_deg": round(refraction, 4),
            "airmass": round(airmass, 4),
        },
        "equatorial": {
            "ra_deg": round(ra, 5),
            "dec_deg": round(dec, 5),
            "hour_angle_deg": round(ha, 4),
            "parallactic_angle_deg": (round(parallactic, 4)
                                      if parallactic is not None else None),
        },
        "rates": {
            "d_alt_deg_per_s": round(d_alt, 6),
            "d_az_deg_per_s": round(d_az, 6),
        },
        "visibility": {
            "above_horizon": above_horizon,
            "reachable": reachable,
            "altitude_limit_ok": bool(in_alt),
            "azimuth_limit_ok": bool(in_az),
        },
        "mount": {"type": mount_type, "limits": lim},
        "command": command,
        "notes": notes,
    }


def _engine_now() -> float:
    try:
        from .new_spacetime import get_time_engine
        return float(get_time_engine().now_unix())
    except Exception as exc:  # noqa: BLE001
        # 时间引擎不可用 → 回退墙钟；记一条，便于区分「引擎时间」与「系统时间」
        logger.debug("pointing_solver 时间引擎不可用（回退墙钟 time.time）: %s", exc)
        return time.time()


def _geo_station(lat: float, lon: float, alt_m: float):
    from .celestial_geometry import GroundStation
    return GroundStation(longitude_deg=lon, latitude_deg=lat,
                         elevation_m=alt_m)


def _altaz_at(ra: float, dec: float, station, unix_s: float) -> Tuple[float, float]:
    from .astronomy import unix_to_jd
    from .celestial_geometry import azalt_from_vec, j2000_to_altaz, vec_from_radec
    v = j2000_to_altaz(vec_from_radec(ra, dec), station, unix_to_jd(unix_s))
    return azalt_from_vec(v)


def _az_in_range(az: float, lo: float, hi: float) -> bool:
    az = float(az) % 360.0
    lo = float(lo)
    hi = float(hi)
    # 整圈（如 0–360）不是“只能指北”，而是任何方位都允许
    if hi - lo >= 360.0:
        return True
    lo %= 360.0
    hi %= 360.0
    if lo <= hi:
        return lo <= az <= hi
    # 跨 0° 的区间，如 [350, 10]
    return az >= lo or az <= hi


def _iso_utc(unix_s: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(unix_s), timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC")
