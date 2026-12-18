# SPDX-License-Identifier: MIT
"""mbdsdr_ai.satellite.tracker 确定性单测。（合成向量，非硬件 / NOT HARDWARE）

对照 SatDump tracking/ + passes/（docs/learn/satdump.md §8-§9）：
  1. SGP4 传播：用固定 TLE + 固定时刻，卫星位置与 skyfield 参考解误差 <1km；
  2. 站心量：仰角/方位/距离落在物理合理区间；
  3. AOS/LOS 预测：在 TLE 有效窗口内预测过境，aos<los<max_el_t 在其间，max_el>0；
  4. 多普勒：AOS（接近）doppler>0、LOS（远离）doppler<0 的符号规律；
  5. next_pass_countdown 结构正确。

运行：pytest tests/test_satellite_tracker.py -v
"""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.satellite import (  # noqa: E402
    GroundStation, SatelliteTracker, PassPredictor,
    auto_detect_satellite, tune_command, DOWNLINK_FREQUENCIES,
)

# 固定历史 TLE（NOAA-19，epoch 2024-01-01 12:00 UTC）。测试时间取 epoch 后 ~12h，
# TLE 有效，传播结果确定。
TLE_L1 = ("1 33591U 09005A   24001.50000000  .00000300  00000-0  16087-3 0  9990")
TLE_L2 = ("2 33591  99.1900 312.3500 0014200  80.0000 280.0000 14.11715000458920")
# 2024-01-02 00:00:00 UTC
T_TEST = 1704153600.0
# ISS（多链路星）：同一历元，用来钉「多下行不默默取第一条」的口径。
ISS_L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  30303-3 0  9993"
ISS_L2 = "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.49309023 42596"
EXAMPLE_SITE = GroundStation(10.0, 20.0, 0.0, "Example")


@pytest.fixture(scope="module")
def tracker():
    return SatelliteTracker("NOAA-19", TLE_L1, TLE_L2, norad=33591)


def test_sgp4_position_regression(tracker):
    """SGP4 传播：硬编码回归值（与 skyfield 参考解一致），容差 1km。"""
    st = tracker.position_at(T_TEST, EXAMPLE_SITE)
    assert st is not None
    # 回归值：skyfield 同 TLE/时刻、中性站址 10/20 得 range=13133.146km,
    # el=-73.821°, az=344.006°。
    assert st["range_km"] == pytest.approx(13133.15, abs=1.0)     # <1 km
    assert st["elevation"] == pytest.approx(-73.82, abs=0.1)
    assert st["azimuth"] == pytest.approx(344.01, abs=0.1)
    # NOAA-19 轨道高度 ~850km
    assert 800 < st["altitude_km"] < 900


def test_sgp4_crosscheck_skyfield(tracker):
    """skyfield 独立参考解对比 <1km；只有网络/时标数据缺失才跳过。

    skyfield 声明在 requirements.txt 里：导入失败是本仓依赖回归，直接红。
    只有 ``Loader.timescale()`` 去网上取 IERS 时标时的 OSError 才是环境缺失；
    装配期间其它异常（API 误用、我们自己的调用写错）不接，直接红。
    """
    from skyfield.api import Loader, EarthSatellite, wgs84
    import datetime
    import tempfile
    try:
        loader = Loader(tempfile.mkdtemp(prefix="sf_"))
        ts = loader.timescale()
    except OSError as exc:
        pytest.skip(
            f"缺：联网可取的 skyfield/IERS 时标数据（Loader.timescale 失败："
            f"{type(exc).__name__}）"
            f"｜可跑：联网后重跑，或把 IERS 时标文件预置到 ~/.skyfield 后重跑"
            f"｜区分：只有 OSError（网络/文件不可达）才跳过；平台/代码侧装配异常"
            f"一律直接红，不会落到这条 skip")
    sat = EarthSatellite(TLE_L1, TLE_L2, "N19", ts)
    dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=T_TEST)
    t = ts.utc(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    gs = wgs84.latlon(EXAMPLE_SITE.lat, EXAMPLE_SITE.lon, EXAMPLE_SITE.alt_km * 1000)
    obs = (sat - gs).at(t)
    el, az, _ = obs.altaz()
    st = tracker.position_at(T_TEST, EXAMPLE_SITE)
    assert st["range_km"] == pytest.approx(obs.distance().km, abs=1.0)
    assert st["elevation"] == pytest.approx(el.degrees, abs=0.1)
    assert st["azimuth"] == pytest.approx(az.degrees, abs=0.2)


def test_doppler_sign_and_magnitude(tracker):
    """多普勒公式：shift = -v_los/c * f；量级 ~±2kHz（LEO）。"""
    d = tracker.doppler_at(T_TEST, EXAMPLE_SITE, 137.1e6)
    assert d is not None
    assert "doppler_shift_hz" in d
    assert abs(d["doppler_shift_hz"]) < 5000  # LEO 多普勒典型 ±几 kHz
    # 符号：range_rate>0（远离）→ shift<0；符号由当前站址实时计算。
    v = d["range_rate_kms"]
    expected_sign = -np.sign(v) if abs(v) > 1e-6 else 0
    if expected_sign != 0:
        assert np.sign(d["doppler_shift_hz"]) == expected_sign


def test_aos_los_prediction(tracker):
    """PassPredictor：在 TLE 有效窗口内找过境，结构正确。"""
    pp = PassPredictor(tracker, EXAMPLE_SITE)
    # 从 2024-01-02 00:00 UTC 起预测 6 小时
    passes = pp.predict(hours=6.0, min_el_deg=0.0, t_start=T_TEST)
    assert len(passes) >= 1, "6h 内至少应有一次过境"
    for p in passes:
        assert p["aos"] < p["los"]
        assert p["max_el"] > 0
        # 中天时间落在 AOS/LOS 之间
        assert p["aos"] <= p["max_el_t"] <= p["los"]
        assert p["duration_s"] > 0
        assert 0 <= p["aos_az"] < 360
        assert 0 <= p["los_az"] < 360


def test_predictor_min_elevation_filter(tracker):
    """min_el 过滤：max_el 应 >= 阈值。"""
    pp = PassPredictor(tracker, EXAMPLE_SITE)
    passes = pp.predict(hours=12.0, min_el_deg=30.0, t_start=T_TEST)
    for p in passes:
        assert p["max_el"] >= 30.0


def test_next_pass_countdown(tracker):
    pp = PassPredictor(tracker, EXAMPLE_SITE)
    cd = pp.next_pass_countdown(hours=6.0, min_el_deg=0.0)
    # 从真实 now 起；可能无过境（返回 None）也可能有
    if cd is not None:
        assert cd["seconds_to_aos"] >= 0
        assert "pass" in cd


def test_auto_detect_satellite():
    """按下行频率识别卫星（对照 decoder.cpp:115-153）。"""
    assert auto_detect_satellite(137.1e6)["name"] == "NOAA-19"
    assert auto_detect_satellite(137.9125e6)["name"] == "NOAA-18"
    assert auto_detect_satellite(137.62e6)["name"] == "NOAA-15"
    assert auto_detect_satellite(100.0e6) is None


def test_tune_command(tracker):
    """与 rf_sky_view 联动：调谐频率 = 下行 + 多普勒。"""
    out = tune_command(tracker, EXAMPLE_SITE, t_unix=T_TEST)
    assert out["base_freq_hz"] == DOWNLINK_FREQUENCIES["NOAA-19"]
    assert abs(out["tuned_freq_hz"] - out["base_freq_hz"]) < 5000
    # 单链路：模式与歧义标记都要如实给，界面据此选解调方式。
    assert out["link_mode"] == "apt"
    # 目录没给 apt 声明调制：原样空串，界面按模式名映射，不在这里编。
    assert out["link_demod"] == ""
    assert out["link_ambiguous"] is False
    assert out["link_note"] == ""


def test_tune_command_carries_declared_demod():
    """目录里写了 `demod` 的链路要原样带出来（SSTV 链路写的是 fm）。

    界面上一轮的解调映射只认模式名，`sstv` 不含调制信息，只能掉进频率
    启发式；把声明带出来，解调才有第一手依据。
    """
    iss = SatelliteTracker("ISS (ZARYA)", ISS_L1, ISS_L2, norad=25544)
    out = tune_command(iss, EXAMPLE_SITE, t_unix=T_TEST)
    demods = {o["mode"]: o.get("demod") for o in out["link_options"]}
    assert demods["sstv"] == "fm"
    # 第一条（nfm）没声明，就是空串——不替它补一个。
    assert out["link_demod"] == ""


def test_tune_command_honours_picked_link():
    """用户挑定了某条下行（按频点认）就按它调，不再"按第一条"。

    按频点而不是按模式名：ASRTU-1 有两条 bpsk，按模式选会再次变成替人挑。
    """
    iss = SatelliteTracker("ISS (ZARYA)", ISS_L1, ISS_L2, norad=25544)
    out = tune_command(iss, EXAMPLE_SITE, t_unix=T_TEST,
                       link_hz=145_825_000.0)
    assert out["base_freq_hz"] == pytest.approx(145.825e6)
    assert out["link_mode"] == "packet"
    assert out["link_ambiguous"] is False
    assert out["link_note"] == ""
    # 容差 1 kHz：按 MHz 四位小数回填也能命中。
    near = tune_command(iss, EXAMPLE_SITE, t_unix=T_TEST,
                        link_hz=145_825_400.0)
    assert near["base_freq_hz"] == pytest.approx(145.825e6)
    # 对不上（目录刷新/老回执）→ 回落默认路径并如实说「按第一条」。
    stale = tune_command(iss, EXAMPLE_SITE, t_unix=T_TEST,
                         link_hz=100_000_000.0)
    assert stale["base_freq_hz"] == pytest.approx(145.8e6)
    assert stale["link_ambiguous"] is True
    assert stale["link_note"]


def test_tune_command_flags_multi_link_but_keeps_tuning():
    """多链路星（ISS）仍给出可调频点，但必须说明「按第一条在调、还有别的」。"""
    iss = SatelliteTracker("ISS (ZARYA)", ISS_L1, ISS_L2, norad=25544)
    out = tune_command(iss, EXAMPLE_SITE, t_unix=T_TEST)
    assert out["base_freq_hz"] == pytest.approx(145.8e6)
    assert out["link_mode"] == "nfm"
    assert out["link_ambiguous"] is True
    assert "3 条公开下行" in out["link_note"]
    assert "sstv" in out["link_note"]
    assert len(out["link_options"]) == 3


def test_tune_command_tle_spelling_resolves_via_catalog():
    """天空视图目录名（"NOAA 19" 带空格）此前在两表里都查不到 → 调到该星失效。

    现在 sat_links 目录归一化匹配先行，同星异拼必须解析成功且频点正确。
    """
    tr_space = SatelliteTracker("NOAA 19", TLE_L1, TLE_L2)
    out = tune_command(tr_space, EXAMPLE_SITE, t_unix=T_TEST)
    assert "error" not in out
    assert out["base_freq_hz"] == pytest.approx(137.1e6)
    # 未知星仍如实报错（不猜频率）
    tr_unknown = SatelliteTracker("NOT A SAT", TLE_L1, TLE_L2)
    out_unknown = tune_command(tr_unknown, EXAMPLE_SITE, t_unix=T_TEST)
    assert "error" in out_unknown
