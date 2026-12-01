# SPDX-License-Identifier: MIT
"""指向修复验收：过顶误差用例改前必须红、改后必须绿。

两条链路
--------
- 旧链：网关 ``sample_pass_track(num_points=24)`` + App 侧 ``Long`` 截断 +
  方位/高度线性插值。2026-12-01 的量化里它单条 73° ISS 过境 max 2.0°、
  全 48 h max 5.76°，0.5° 门槛不通过。
- 新链：``sample_pass_track(max_step_deg=2.0)``（整秒时间轴、按天球角距自适应）
  + 头显 ``PassTrack.pointAt`` 的球面插值（本文件用逐行等价的 slerp 镜像）。

基准仍是 skyfield（python-sgp4，WGS-72）对同一 TLE/站址/时刻的 topocentric
alt/az，与本仓实现相互独立。TLE 为 Celestrak 只读快照，不联网。
"""
from __future__ import annotations

import math
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("sgp4", reason="指向对拍需要 python-sgp4")
pytest.importorskip("skyfield", reason="指向对拍基准需要 skyfield")

from skyfield.api import EarthSatellite, load, wgs84  # noqa: E402

from mbdsdr_ai.sat_passes import (  # noqa: E402
    GroundStation,
    predict_passes,
    sample_pass_track,
)

ISS_LINE1 = "1 25544U 98067A   26334.87779108  .00004122  00000+0  81088-4 0  9992"
ISS_LINE2 = "2 25544  51.6310 195.1610 0007423  82.3738 277.8093 15.49664959597597"

LAT_DEG = 39.9042
LON_DEG = 116.4074
ALT_M = 44.0
START_UNIX = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()

_TS = load.timescale()
_TOPO = wgs84.latlon(LAT_DEG, LON_DEG, elevation_m=ALT_M)
_ISS = EarthSatellite(ISS_LINE1, ISS_LINE2, "ISS", _TS)


def _ref(unix: int) -> tuple[float, float]:
    t = _TS.from_datetime(datetime.fromtimestamp(unix, tz=timezone.utc))
    alt, az, _ = (_ISS - _TOPO).at(t).altaz()
    return az.degrees, alt.degrees


def _sep_deg(az1: float, el1: float, az2: float, el2: float) -> float:
    e1, a1, e2, a2 = map(math.radians, (el1, az1, el2, az2))
    c = math.sin(e1) * math.sin(e2) + math.cos(e1) * math.cos(e2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _vec(az: float, el: float) -> tuple[float, float, float]:
    a, e = math.radians(az), math.radians(el)
    return (math.sin(a) * math.cos(e), math.sin(e), -math.cos(a) * math.cos(e))


def _legacy_linear(track, unix: int) -> tuple[float, float]:
    """与修复前 ``PassTrack.pointAt`` 逐行等价。"""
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
            delta = b[1] - a[1]
            if delta > 180.0:
                delta -= 360.0
            if delta < -180.0:
                delta += 360.0
            az = ((a[1] + delta * f) % 360.0 + 360.0) % 360.0
            return az, a[2] + (b[2] - a[2]) * f
    return track[-1][1], track[-1][2]


def _slerp(track, unix: int) -> tuple[float, float]:
    """与修复后 ``PassTrack.pointAt`` 等价的球面插值。"""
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
            v1, v2 = _vec(a[1], a[2]), _vec(b[1], b[2])
            dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(v1, v2))))
            if dot > 0.999999:
                v = [v1[k] + (v2[k] - v1[k]) * f for k in range(3)]
            elif dot < -0.999999:
                v = list(v1)
            else:
                omega = math.acos(dot)
                s = math.sin(omega)
                c1 = math.sin((1.0 - f) * omega) / s
                c2 = math.sin(f * omega) / s
                v = [c1 * v1[k] + c2 * v2[k] for k in range(3)]
            length = math.sqrt(sum(x * x for x in v))
            x, y, z = (v[0] / length, v[1] / length, v[2] / length)
            az = (math.degrees(math.atan2(x, -z)) % 360.0 + 360.0) % 360.0
            return az, math.degrees(math.asin(max(-1.0, min(1.0, y))))
    return track[-1][1], track[-1][2]


def _stats(errors):
    errors = sorted(errors)
    n = len(errors)

    def pct(p):
        return errors[min(n - 1, max(0, int(math.ceil(p / 100.0 * n)) - 1))]

    return {"n": n, "p50": pct(50), "p90": pct(90), "max": errors[-1]}


@pytest.fixture(scope="module")
def overhead_pass():
    station = GroundStation(LAT_DEG, LON_DEG, ALT_M)
    passes = predict_passes(
        [ISS_LINE1, ISS_LINE2], station,
        start_unix=START_UNIX, hours=48.0, min_alt=10.0,
    )
    overhead = [p for p in passes if p.max_alt >= 70.0]
    assert overhead, "48 h 窗口里没有 >70° 的 ISS 过境，测试夹具失效"
    return station, max(overhead, key=lambda p: p.max_alt)


def _tracks(overhead_pass):
    station, pass_ = overhead_pass
    legacy_pts = sample_pass_track(
        [ISS_LINE1, ISS_LINE2], station, pass_, num_points=24,
    )
    legacy = [(int(p["unix"]), p["az"], p["el"]) for p in legacy_pts]
    new_pts = sample_pass_track(
        [ISS_LINE1, ISS_LINE2], station, pass_, max_step_deg=2.0,
    )
    new = [(int(p["unix"]), p["az"], p["el"]) for p in new_pts]
    return legacy, new


def test_legacy_24_point_linear_overhead_is_red(overhead_pass):
    legacy, _ = _tracks(overhead_pass)
    errs = []
    for unix in range(legacy[0][0], legacy[-1][0] + 1):
        ref_az, ref_el = _ref(unix)
        az, el = _legacy_linear(legacy, unix)
        errs.append(_sep_deg(az, el, ref_az, ref_el))
    stats = _stats(errs)
    # 这就是修复前的真实包络：必须过不了 0.5° 门槛。
    assert stats["max"] > 0.5, f"旧链过顶 max={stats['max']:.3f}° 应 >0.5°（改前必须红）"


def test_adaptive_spherical_overhead_is_green(overhead_pass):
    _, new = _tracks(overhead_pass)
    # 整秒时间戳：App 的 Long 截断不再引入最多 0.5 s 的时标误差。
    for point in new:
        assert float(point[0]).is_integer()
    assert 30 <= len(new) <= 200, f"自适应采样点数 {len(new)} 不合理（带宽/精度）"
    errs = []
    for unix in range(new[0][0], new[-1][0] + 1):
        ref_az, ref_el = _ref(unix)
        az, el = _slerp(new, unix)
        errs.append(_sep_deg(az, el, ref_az, ref_el))
    stats = _stats(errs)
    assert stats["max"] < 0.2, f"新链过顶 max={stats['max']:.3f}° 应 <0.2°"
    assert stats["p90"] < 0.05, f"新链过顶 P90={stats['p90']:.3f}° 应 <0.05°"


def test_adaptive_sampling_keeps_angular_step_bounded(overhead_pass):
    _, new = _tracks(overhead_pass)
    for a, b in zip(new, new[1:]):
        step = _sep_deg(a[1], a[2], b[1], b[2])
        # 抽稀规则允许跨过阈值的那一秒，因此上界留 2° + 1 s 角速度余量。
        assert step <= 5.0, f"相邻采样 {a[0]}→{b[0]} 角步长 {step:.2f}° 过大"
