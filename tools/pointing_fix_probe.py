#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""复现指向修复的改前/改后误差表（只读，不写产品数据）。

用法（需要 python-sgp4 + skyfield + numpy）::

    python tools/pointing_fix_probe.py

对比两条链路：
- old: 网关 ``sample_pass_track(num_points=24)`` + App ``Long`` 截断 + az/el 线性插值；
- new: 网关 ``sample_pass_track(max_step_deg=2.0)``（整秒、自适应角步长）
       + 头显 ``PassTrack.pointAt`` 球面插值。

基准：skyfield 对同一 TLE/站址/时刻的 topocentric alt/az。站址固定为
39.9042N/116.4074E/44m（中性示例），窗口为 2026-12-01T00:00Z 起 48 小时，
min_alt=10°，与 design/pointing-accuracy.md 的口径一致。TLE 为文件内只读快照。
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from skyfield.api import EarthSatellite, load, wgs84  # noqa: E402

from mbdsdr_ai.sat_passes import (  # noqa: E402
    GroundStation,
    predict_passes,
    sample_pass_track,
    PASS_TRACK_MAX_STEP_DEG,
)

TLES = [
    ("ISS (ZARYA)",
     "1 25544U 98067A   26334.87779108  .00004122  00000+0  81088-4 0  9992",
     "2 25544  51.6310 195.1610 0007423  82.3738 277.8093 15.49664959597597"),
    ("NOAA 19",
     "1 33591U 09005A   26334.89384153 -.00000002  00000+0  22632-4 0  9995",
     "2 33591  98.9357  45.7381 0012759 279.0223  80.9505 14.13496082918037"),
    ("CSS (TIANHE)",
     "1 48274U 21035A   26334.50299390  .00013447  00000+0  16604-3 0  9999",
     "2 48274  41.4710  31.2381 0009306 324.7165  35.3057 15.59862325319145"),
]
LAT, LON, ALT_M = 39.9042, 116.4074, 44.0
START = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()

_TS = load.timescale()
_TOPO = wgs84.latlon(LAT, LON, elevation_m=ALT_M)
_EARTH = {name: EarthSatellite(l1, l2, name, _TS) for name, l1, l2 in TLES}


def ref(name: str, unix: int) -> tuple[float, float]:
    t = _TS.from_datetime(datetime.fromtimestamp(unix, tz=timezone.utc))
    alt, az, _ = (_EARTH[name] - _TOPO).at(t).altaz()
    return az.degrees, alt.degrees


def sep(az1: float, el1: float, az2: float, el2: float) -> float:
    e1, a1, e2, a2 = map(math.radians, (el1, az1, el2, az2))
    c = math.sin(e1) * math.sin(e2) + math.cos(e1) * math.cos(e2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def vec(az: float, el: float) -> tuple[float, float, float]:
    a, e = math.radians(az), math.radians(el)
    return (math.sin(a) * math.cos(e), math.sin(e), -math.cos(a) * math.cos(e))


def linear(track, unix: int) -> tuple[float, float]:
    if unix <= track[0][0]:
        return track[0][1], track[0][2]
    if unix >= track[-1][0]:
        return track[-1][1], track[-1][2]
    for i in range(1, len(track)):
        b = track[i]
        if unix <= b[0]:
            a = track[i - 1]
            span = b[0] - a[0]
            if span <= 0:
                return b[1], b[2]
            f = (unix - a[0]) / span
            d = b[1] - a[1]
            if d > 180.0:
                d -= 360.0
            if d < -180.0:
                d += 360.0
            return ((a[1] + d * f) % 360.0 + 360.0) % 360.0, a[2] + (b[2] - a[2]) * f
    return track[-1][1], track[-1][2]


def slerp(track, unix: int) -> tuple[float, float]:
    if unix <= track[0][0]:
        return track[0][1], track[0][2]
    if unix >= track[-1][0]:
        return track[-1][1], track[-1][2]
    for i in range(1, len(track)):
        b = track[i]
        if unix <= b[0]:
            a = track[i - 1]
            span = b[0] - a[0]
            if span <= 0:
                return b[1], b[2]
            f = (unix - a[0]) / span
            v1, v2 = vec(a[1], a[2]), vec(b[1], b[2])
            dot = max(-1.0, min(1.0, float(np.dot(v1, v2))))
            if dot > 0.999999:
                v = np.asarray(v1) + f * (np.asarray(v2) - np.asarray(v1))
            elif dot < -0.999999:
                v = np.asarray(v1)
            else:
                om = math.acos(dot)
                s = math.sin(om)
                v = (math.sin((1 - f) * om) / s) * np.asarray(v1) + \
                    (math.sin(f * om) / s) * np.asarray(v2)
            v = v / np.linalg.norm(v)
            el = math.degrees(math.asin(max(-1.0, min(1.0, float(v[1])))))
            az = (math.degrees(math.atan2(float(v[0]), -float(v[2]))) % 360.0 + 360.0) % 360.0
            return az, el
    return track[-1][1], track[-1][2]


def stats(errors: list[float]) -> dict:
    a = np.asarray(errors, dtype=float)
    return {
        "n": int(a.size),
        "p50": round(float(np.percentile(a, 50)), 4),
        "p90": round(float(np.percentile(a, 90)), 4),
        "p99": round(float(np.percentile(a, 99)), 4),
        "max": round(float(a.max()), 4),
        "gt_0.5": round(float(np.mean(a > 0.5)), 4),
        "gt_1.0": round(float(np.mean(a > 1.0)), 4),
    }


def track_of(name: str, station: GroundStation, pass_, new: bool):
    l1, l2 = [(l1, l2) for n, l1, l2 in TLES if n == name][0]
    if new:
        pts = sample_pass_track([l1, l2], station, pass_,
                                max_step_deg=PASS_TRACK_MAX_STEP_DEG)
    else:
        pts = sample_pass_track([l1, l2], station, pass_, num_points=24)
    return [(int(p["unix"]), p["az"], p["el"]) for p in pts]


def compare(name: str, station: GroundStation, pass_, new: bool) -> tuple[dict, int]:
    track = track_of(name, station, pass_, new)
    fn = slerp if new else linear
    errs = []
    for unix in range(track[0][0], track[-1][0] + 1):
        ra, re = ref(name, unix)
        az, el = fn(track, unix)
        errs.append(sep(az, el, ra, re))
    return stats(errs), len(track)


def main() -> None:
    station = GroundStation(LAT, LON, ALT_M)
    per_sat_old, per_sat_new = {}, {}
    all_old, all_new = [], []
    counts_old, counts_new = [], []
    overhead = None
    for name, l1, l2 in TLES:
        passes = predict_passes([l1, l2], station, start_unix=START,
                                hours=48.0, min_alt=10.0)
        old_rows, new_rows = [], []
        for p in passes:
            if p.max_alt >= 70.0 and name.startswith("ISS"):
                if overhead is None or p.max_alt > overhead.max_alt:
                    overhead = p
            so, no = compare(name, station, p, new=False)
            sn, nn = compare(name, station, p, new=True)
            old_rows.append(so)
            new_rows.append(sn)
            counts_old.append(no)
            counts_new.append(nn)
            all_old.extend([so["max"]])
            all_new.extend([sn["max"]])
        # 汇总时按样本重算，而不是对每 pass 的分位数再平均。
        per_sat_old[name] = old_rows
        per_sat_new[name] = new_rows

    # 全窗口逐秒误差（与 design/pointing-accuracy.md 同口径）。
    old_all_errs, new_all_errs = [], []
    for name, l1, l2 in TLES:
        passes = predict_passes([l1, l2], station, start_unix=START,
                                hours=48.0, min_alt=10.0)
        for p in passes:
            for new, sink in ((False, old_all_errs), (True, new_all_errs)):
                track = track_of(name, station, p, new)
                fn = slerp if new else linear
                for unix in range(track[0][0], track[-1][0] + 1):
                    ra, re = ref(name, unix)
                    az, el = fn(track, unix)
                    sink.append(sep(az, el, ra, re))

    overhead_rows = {}
    if overhead is not None:
        for new, label in ((False, "old_24pt_linear"), (True, "new_adaptive_slerp")):
            track = track_of("ISS (ZARYA)", station, overhead, new)
            fn = slerp if new else linear
            errs = []
            for unix in range(track[0][0], track[-1][0] + 1):
                ra, re = ref("ISS (ZARYA)", unix)
                az, el = fn(track, unix)
                errs.append(sep(az, el, ra, re))
            overhead_rows[label] = {
                "stats": stats(errs),
                "points": len(track),
                "span_s": track[-1][0] - track[0][0],
                "max_alt_deg": round(float(overhead.max_alt), 2),
            }

    print(json.dumps({
        "inputs": {
            "station": {"lat_deg": LAT, "lon_deg": LON, "alt_m": ALT_M},
            "window_start_utc": "2026-12-01T00:00:00Z",
            "window_hours": 48,
            "min_alt_deg": 10.0,
            "new_max_step_deg": PASS_TRACK_MAX_STEP_DEG,
        },
        "all_passes": {
            "old_24pt_linear": stats(old_all_errs),
            "new_adaptive_slerp": stats(new_all_errs),
            "points_per_pass_old": {
                "min": min(counts_old), "max": max(counts_old),
                "mean": round(sum(counts_old) / len(counts_old), 1),
            },
            "points_per_pass_new": {
                "min": min(counts_new), "max": max(counts_new),
                "mean": round(sum(counts_new) / len(counts_new), 1),
            },
        },
        "single_overhead_iss_pass": overhead_rows,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
