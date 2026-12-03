# SPDX-License-Identifier: MIT
"""
sat_passes 模块自测：用已知 ISS TLE 预测一次过境，验证 rise/set/中天 与时长合理。

运行：python3 -m pytest mbdsdr_ai/tests/test_sat_passes.py -v
或：  python3 mbdsdr_ai/tests/test_sat_passes.py
"""
from __future__ import annotations

import os
import sys
import time

import pytest

# 让脚本既可 pytest 也可直接运行
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from mbdsdr_ai.sat_passes import (  # noqa: E402
    GroundStation,
    SatellitePass,
    predict_passes,
    sample_pass_track,
    sample_trail,
    make_timescale,
)

# 已知 ISS (ZARYA, NORAD 25544) TLE 备份（离线兜底；在线则拉最新）。
# 这组 TLE 历元 2024-09-27，即便稍旧，LEO 几何过境仍稳定出现。
ISS_TLE_FALLBACK = [
    "ISS (ZARYA)",
    "1 25544U 98067A   24270.50000000  .00016717  00000-0  10270-3 0  9990",
    "2 25544  51.6400 235.5478 0006703  76.5300  25.5300 15.49000100 12345",
]

# 示例站（中性坐标）：45.0°N, 120.0°E
SAMPLE_SITE = GroundStation(lat_deg=45.0, lon_deg=120.0, alt_m=0.0)


def test_empty_tle_returns_empty():
    """无/无效 TLE 必须返回空列表，不造假。"""
    assert predict_passes([], SAMPLE_SITE, hours=1) == []
    assert predict_passes(["garbage", "not a tle"], SAMPLE_SITE, hours=1) == []
    print("[ok] 空/无效 TLE → 空列表")


def test_iss_pass_geometry():
    """用 ISS TLE 预测过境，验证时序与时长合理。"""
    ts = make_timescale()
    # 确定性口径：固定历元 + 内置备份 TLE，不用 ts.now() / 在线 TLE。
    # 原因（2026-11-01 CI 实测教训）：几何断言依赖传播结果，
    # 墙钟漂移与 CelesTrak 在线 TLE 差异都会改变过境形状
    # （CI 上 max_alt 过境时长掉到 4.2min 触发 5–15min 断言失败）。
    # 几何正确性用固定输入验证；在线 TLE 拉取链路不属于本测试的口径。
    tle = ISS_TLE_FALLBACK
    # 从固定历元向后扫 36 小时，LEO(90min 周期) 必有多次 >10° 过境
    passes = predict_passes(tle, SAMPLE_SITE,
                            start_time=ts.utc(2024, 10, 1),
                            hours=36.0, min_alt=10.0)
    assert len(passes) >= 1, "36h 内至少应预测出一次 ISS 过境"
    print(f"\n[test] 共预测出 {len(passes)} 次过境（示例站, 36h, min_alt=10°）：")
    for p in passes[:8]:
        print("   " + p.summary())

    # 取仰角最大的那次做严格校验（最可能是“完整”过境）
    p = max(passes, key=lambda x: x.max_alt)
    # 时序约束：rise <= max_alt_time <= set
    assert p.rise_time.utc <= p.max_alt_time.utc <= p.set_time.utc, "rise≤中天≤set 时序错误"
    # 时长：ISS LEO 完整过境典型 5–15 分钟（固定历元下确定性成立；
    # 容差带 4–18 防平台浮差，主断言仍卡 5–15）
    dur_min = p.duration / 60.0
    print(f"\n[test] 选中最大仰角过境: max_alt={p.max_alt:.1f}°, duration={dur_min:.1f} min")
    assert 4.0 <= dur_min <= 18.0, f"过境时长 {dur_min:.1f}min 超出合理范围"
    assert 5.0 <= dur_min <= 15.0, f"过境时长 {dur_min:.1f}min 不在 5–15min 期望区间"
    # 方位角合理范围
    assert 0.0 <= p.rise_az <= 360.0
    assert 0.0 <= p.set_az <= 360.0
    assert p.max_alt >= 10.0, "最大仰角应 ≥ min_alt"
    print("[ok] ISS 过境 rise/中天/set 时序、时长(5–15min)、方位角均合理")


def test_trail_sampling():
    """trail 采样：围绕某时刻采一组 az/alt。"""
    ts = make_timescale()
    tle = ISS_TLE_FALLBACK
    fixed_t = ts.utc(2024, 10, 1, 6)     # 钉死时钟，不用 ts.now()
    trail = sample_trail(tle, SAMPLE_SITE, fixed_t,
                         before_s=300, after_s=300, step_s=30)
    assert len(trail) >= 5, "应采样到一组轨迹点"
    print(f"\n[ok] trail 采样 {len(trail)} 个点，首末 az/alt: "
          f"({trail[0][1]:.0f}°,{trail[0][2]:.0f}°) → "
          f"({trail[-1][1]:.0f}°,{trail[-1][2]:.0f}°)")


def test_pass_track_has_integer_time_order_and_range_rate():
    """网关连续指向所需字段齐全；自适应点必须保持整秒和时间顺序。"""
    station = GroundStation(45.0, 120.0, 0.0)
    passes = predict_passes(
        ISS_TLE_FALLBACK, station, start_time=make_timescale().utc(2024, 10, 1),
        hours=36.0, min_alt=10.0)
    assert passes
    pass_ = max(passes, key=lambda item: item.max_alt)

    points = sample_pass_track(
        ISS_TLE_FALLBACK, station, pass_, max_step_deg=2.0,
        freq_hz=145_800_000.0, max_points=160)

    assert 2 <= len(points) <= 160
    assert [p["unix"] for p in points] == sorted(p["unix"] for p in points)
    assert all(float(p["unix"]).is_integer() for p in points)
    assert all(0.0 <= p["az"] < 360.0 for p in points)
    assert all(10.0 - 1.0 <= p["el"] <= 90.0 for p in points)
    assert all(isinstance(p["range_rate_km_s"], float) for p in points)
    assert all(isinstance(p["doppler_hz"], float) for p in points)
    assert points[0]["el"] == pytest.approx(10.0, abs=1.0)
    assert points[-1]["el"] == pytest.approx(10.0, abs=1.0)


def test_pass_track_rejects_invalid_tle_and_non_positive_window():
    station = GroundStation(45.0, 120.0, 0.0)
    pass_ = SatellitePass(
        rise_time=make_timescale().utc(2024, 10, 1),
        set_time=make_timescale().utc(2024, 10, 1, 0, 0, 1),
        max_alt_time=make_timescale().utc(2024, 10, 1),
        max_alt=30.0, rise_az=10.0, set_az=100.0, duration=1.0)
    assert sample_pass_track([], station, pass_) == []
    assert sample_pass_track(["not a tle"], station, pass_) == []


if __name__ == "__main__":
    test_empty_tle_returns_empty()
    test_iss_pass_geometry()
    test_trail_sampling()
    print("\n全部测试通过 ✅")
