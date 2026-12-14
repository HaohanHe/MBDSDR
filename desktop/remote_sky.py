# SPDX-License-Identifier: MIT
"""把桌面当前天空视图投影成只读远端快照。

本模块是 GUI 与 HTTP 之间的边界：调用方必须在 GUI 线程构造快照，HTTP
线程只能读取主窗缓存的副本。快照只含视角、天体坐标和必要的射频字段，
不含录音、IQ、呼号、精确站址或任何控制入口。
"""
from __future__ import annotations

import logging
import math
from typing import Any, Dict, Iterable, List, Mapping

logger = logging.getLogger(__name__)

SCHEMA = "mbdsdr.sky-view/1"
DEFAULT_MAX_STARS = 1200
DEFAULT_MAX_OBJECTS = 500


def _number(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


def _star_rows(selection, limit: int) -> tuple:
    if selection is None:
        return [], 0, 0, 0, "star_catalog_unavailable"
    total = int(len(selection))
    visible: List[tuple] = []
    below_horizon = 0
    for i in range(total):
        az = _number(selection.az_deg[i])
        alt = _number(selection.alt_deg[i])
        mag = _number(selection.vmag[i])
        if az is None or alt is None or alt < 0.0:
            below_horizon += 1
            continue
        # StarSelection 为绘制顺序按暗→亮排列；远程预算不能取原序前 N，
        # 否则限额时最先丢掉亮星。消光后的 eff_mag 优先，缺测退回 vmag。
        eff = _number(getattr(selection, "eff_mag", None)[i]) \
            if getattr(selection, "eff_mag", None) is not None else mag
        brightness = eff if eff is not None else (mag if mag is not None else math.inf)
        visible.append((brightness, i, az, alt, mag))

    visible.sort(key=lambda item: (item[0], item[1]))
    budget = max(0, int(limit))
    rows: List[Dict[str, Any]] = []
    for _brightness, i, az, alt, mag in visible[:budget]:
        rows.append({
            "name": _text(selection.name[i]),
            "hip": int(selection.hip[i]) if _number(selection.hip[i]) is not None else None,
            "az_deg": round(az, 5),
            "alt_deg": round(alt, 5),
            "mag": None if mag is None else round(mag, 3),
        })
    omitted = max(0, len(visible) - len(rows))
    return rows, total, below_horizon, omitted, ""


def _planet_rows(sky, gs, jd: float) -> List[Dict[str, Any]]:
    from mbdsdr_ai.celestial_geometry import (
        azalt_from_vec, j2000_to_altaz, vec_from_radec)

    rows: List[Dict[str, Any]] = []
    try:
        positions = sky._planet_positions(jd)
    except Exception as exc:
        logger.debug("行星位置计算失败，快照里不带行星行: %s", exc)
        return rows
    for key, pos in positions.items():
        try:
            az, alt = azalt_from_vec(j2000_to_altaz(
                vec_from_radec(float(pos.ra_deg), float(pos.dec_deg)), gs, jd))
        except Exception as exc:
            logger.debug("行星 %s 坐标换算失败，跳过该行: %s", key, exc)
            continue
        if not math.isfinite(az) or not math.isfinite(alt) or alt < 0.0:
            continue
        mag = _number(getattr(pos, "magnitude", None))
        rows.append({
            "name": str(key), "type": "planet",
            "az_deg": round(float(az), 5), "alt_deg": round(float(alt), 5),
            "mag": None if mag is None else round(mag, 3),
            "visible": True,
        })
    return rows


def _body_row(name: str, obj_type: str, raw: Mapping[str, Any]) -> Dict[str, Any]:
    az = _number(raw.get("az_deg", raw.get("az")))
    alt = _number(raw.get("alt_deg", raw.get("alt")))
    return {
        "name": name, "type": obj_type,
        "az_deg": None if az is None else round(az, 5),
        "alt_deg": None if alt is None else round(alt, 5),
        "mag": _number(raw.get("magnitude", raw.get("mag"))),
        "visible": bool(alt is not None and az is not None and alt >= 0.0),
    }


def _object_rows(objects: Iterable[Any], limit: int) -> tuple:
    rows: List[Dict[str, Any]] = []
    total = 0
    for obj in objects:
        total += 1
        if len(rows) >= max(0, int(limit)):
            continue
        az = _number(getattr(obj, "azimuth_deg", None))
        alt = _number(getattr(obj, "elevation_deg", None))
        if az is None or alt is None or alt < 0.0 or not getattr(obj, "visible", True):
            continue
        frequency = _number(getattr(obj, "frequency_hz", None))
        strength = _number(getattr(obj, "signal_strength_db", None))
        optical = getattr(obj, "optical_visible", None)
        sunlit = getattr(obj, "sunlit", None)
        rows.append({
            "name": _text(getattr(obj, "name", "")),
            "type": _text(getattr(obj, "obj_type", "custom")) or "custom",
            "az_deg": round(az, 5), "alt_deg": round(alt, 5),
            "frequency_hz": frequency,
            "signal_strength_db": strength,
            "optical_visible": optical if isinstance(optical, bool) else None,
            "sunlit": sunlit if isinstance(sunlit, bool) else None,
            "sunlit_status": _text(getattr(obj, "sunlit_status", "")) or None,
            "visible": True,
        })
    return rows, total


def build_sky_snapshot(sky, *, max_stars: int = DEFAULT_MAX_STARS,
                       max_objects: int = DEFAULT_MAX_OBJECTS) -> Dict[str, Any]:
    """在 GUI 线程调用；缺站址/星表时返回明确错误信封，不造天空。"""
    gs = sky._ground_station()
    if gs is None:
        return {"ok": False, "schema": SCHEMA, "error": "site_required",
                "reason": "桌面尚未设置观测站，未生成远程天空"}
    jd = float(sky._current_jd())
    if not math.isfinite(jd):
        return {"ok": False, "schema": SCHEMA, "error": "invalid_time",
                "reason": "桌面时间引擎未提供有限儒略日"}

    selection = sky._star_selection_cached(gs, jd)
    stars, star_total, stars_below_horizon, stars_omitted, star_error = _star_rows(
        selection, max_stars)
    objects, object_total = _object_rows(
        getattr(sky, "_objects", ()), max_objects)
    bodies = _planet_rows(sky, gs, jd)
    for name, obj_type, raw in (
            ("Sun", "sun", getattr(sky, "_sun", None) or {}),
            ("Moon", "moon", getattr(sky, "_moon", None) or {})):
        row = _body_row(name, obj_type, raw)
        if row["visible"]:
            bodies.append(row)

    view = sky.view_state
    observer = getattr(sky, "_observer", None) or {}
    return {
        "ok": True,
        "schema": SCHEMA,
        "at_unix": round((jd - 2440587.5) * 86400.0, 3),
        "view": {
            "center_az": round(float(view.center_az) % 360.0, 5),
            "center_alt": round(float(view.center_alt), 5),
            "fov_deg": round(float(view.fov_deg), 5),
            "rotation": round(float(getattr(view, "rotation", 0.0)), 5),
        },
        "site": {
            "configured": True,
            "note": _text(getattr(sky, "_site_note", "")),
            "source": _text(observer.get("source", "")),
        },
        "source": _text(getattr(sky, "_data_source", "none")),
        "stars": stars,
        "bodies": bodies,
        "objects": objects,
        "counts": {
            "stars": len(stars), "stars_available": star_total,
            "stars_above_horizon": max(0, star_total - stars_below_horizon),
            "stars_below_horizon": stars_below_horizon,
            "stars_omitted": stars_omitted,
            "bodies": len(bodies), "objects": len(objects),
            "objects_available": object_total,
            "objects_omitted": max(0, object_total - len(objects)),
        },
        "missing": ([star_error] if star_error else []),
        "read_only": True,
        "capabilities": {"control": False, "recording_upload": False},
    }


__all__ = ["SCHEMA", "build_sky_snapshot"]
