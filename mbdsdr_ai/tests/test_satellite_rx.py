# SPDX-License-Identifier: MIT
"""卫星接收会话测试：计划/诊断/SSTV-IQ 桥/工具注册与缺硬件降级。

全部离线：不连硬件、不联网；LEO 状态用注入值，避免依赖 TLE 下载。
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from mbdsdr_ai.satellite_rx import (  # noqa: E402
    _downconvert,
    decode_sstv_from_iq,
    demodulate_to_audio,
    diagnose_reception,
    geostationary_azel,
    load_catalog_entry,
    measure_iq,
    plan_reception,
    register_satellite_rx_tools,
)
from mbdsdr_ai.tool_registry import ToolRegistry  # noqa: E402


# ---------------------------------------------------------------- 目录

def test_catalog_has_user_named_satellites():
    asrtu = load_catalog_entry("ASRTU-1")
    assert "阿斯图友谊号" in asrtu["display_name"]
    freqs = [link["freq_hz"] for link in asrtu["links"]]
    assert 435_400_000.0 in freqs
    assert 436_210_000.0 in freqs

    jingan = load_catalog_entry("静安梦想星")
    assert [link["freq_hz"] for link in jingan["links"]] == [
        435_175_000.0, 435_500_000.0]
    assert jingan["links"][0]["mode"] == "cw"


def test_unknown_satellite_lists_available():
    with pytest.raises(ValueError) as exc:
        load_catalog_entry("不存在的星")
    assert "可用" in str(exc.value)
    assert "qo_100" in str(exc.value)


# ---------------------------------------------------------------- 计划

def test_qo100_plan_uses_lnb_if_and_flags_missing_hardware():
    plan = plan_reception("qo_100", latitude=30.0, longitude=25.9)
    assert plan["orbit_class"] == "geo"
    assert plan["rf_hz"] == pytest.approx(10_489_500_000.0)
    assert plan["if_hz"] == pytest.approx(739_500_000.0)
    assert plan["tuning_hz"] == pytest.approx(739_500_000.0)
    assert plan["spectral_inversion"] is False
    assert plan["mode"] == "usb"
    assert plan["doppler_hz"] == 0.0
    # 窄带 SSB 不应把 500kHz 转发器通带当成单信号带宽
    assert plan["bandwidth_hz"] == pytest.approx(2_700.0)
    assert plan["pointing"]["azimuth_deg"] == pytest.approx(180.0, abs=1.0)
    assert plan["pointing"]["elevation_deg"] == pytest.approx(55.0, abs=1.5)
    assert plan["hardware"]["status"] == "blocked"
    assert any("LNB" in m["item"] for m in plan["hardware"]["missing"])


def test_qo100_below_horizon_is_blocking_error():
    plan = plan_reception("qo_100", latitude=39.9, longitude=116.4)
    assert plan["pointing"]["elevation_deg"] < 0
    assert any("地平线" in e for e in plan["errors"])


def test_lnb_inversion_flips_sideband():
    if_hz, inversion, mode = _downconvert(1_000_000_000.0, 1_100_000_000.0, "usb")
    assert if_hz == pytest.approx(100_000_000.0)
    assert inversion is True
    assert mode == "lsb"


def test_leo_plan_with_injected_state_applies_doppler_to_if():
    plan = plan_reception(
        "NOAA 19", mode="apt", latitude=30.0, longitude=120.0,
        state={"azimuth": 120.0, "elevation": 35.0,
               "range_km": 900.0, "range_rate_kms": -2.0})
    # 接近（距离减小）→ 接收频率上移
    assert plan["doppler_hz"] > 0
    assert plan["tuning_hz"] == pytest.approx(plan["rf_hz"] + plan["doppler_hz"], abs=1.0)
    assert plan["demod_backend"] == "NFM"
    assert plan["hardware"]["status"] == "degraded"
    assert any("137MHz" in m["item"] for m in plan["hardware"]["missing"])


def test_geostationary_azel_geometry():
    p = geostationary_azel(30.0, 25.9, 25.9)
    assert p["azimuth_deg"] == pytest.approx(180.0, abs=0.5)
    assert 50.0 < p["elevation_deg"] < 60.0
    assert p["visible"] is True
    assert p["range_km"] == pytest.approx(36_780, rel=0.01)


# ---------------------------------------------------------------- 诊断

def test_diagnose_low_elevation_and_noise():
    d = diagnose_reception(snr_db=0.5, elevation_deg=1.5,
                           expected_bw_hz=12_500)
    codes = {i["code"] for i in d["issues"]}
    assert "below_horizon" in codes
    assert "no_signal" in codes
    assert d["ok"] is False


def test_diagnose_clipping_and_doppler():
    d = diagnose_reception(snr_db=12.0, elevation_deg=40.0,
                           expected_bw_hz=12_500, doppler_shift_hz=20_000,
                           doppler_applied=False, clipped=True, gain_db=45)
    codes = {i["code"] for i in d["issues"]}
    assert "adc_clipping" in codes
    assert "doppler_not_applied" in codes
    assert any("降低" in a for a in d["next_actions"])


def test_diagnose_bandwidth_and_decode_failure():
    d = diagnose_reception(snr_db=15.0, expected_bw_hz=40_000,
                           occupied_bw_hz=400_000, sample_rate_hz=40_000,
                           decode_kind="apt", decode_ok=False,
                           decode_reason="no_line_sync")
    codes = {i["code"] for i in d["issues"]}
    assert "bandwidth_too_wide" in codes
    assert "sample_rate_too_low" in codes
    assert "decode_failed" in codes


def test_diagnose_insufficient_data_is_honest():
    d = diagnose_reception()
    assert d["ok"] is True
    assert d["issues"][0]["code"] == "insufficient_data"
    assert "不要把" not in d["issues"][0]["fix"]  # 只描述动作，不给空泛承诺


# ---------------------------------------------------------------- IQ / SSTV

def test_measure_iq_finds_tone():
    sr = 240_000.0
    n = int(sr * 0.5)
    t = np.arange(n) / sr
    rng = np.random.default_rng(7)
    iq = (0.5 * np.exp(1j * 2 * np.pi * 1_000 * t)
          + 0.001 * (rng.standard_normal(n) + 1j * rng.standard_normal(n)))
    m = measure_iq(iq, sr, expected_bw_hz=5_000)
    assert m["snr_db"] > 20
    assert m["clipped"] is False
    assert m["occupied_bw_hz"] < 10_000


def test_demodulate_fm_tone_via_iq_bridge():
    sr = 240_000.0
    n = int(sr * 1.0)
    t = np.arange(n) / sr
    audio = 0.5 * np.sin(2 * np.pi * 400.0 * t)
    phase = 2 * np.pi * 5_000.0 * np.cumsum(audio) / sr
    iq = np.exp(1j * phase)
    out, out_sr = demodulate_to_audio(iq, sr, "sstv")
    # 窄带解调链统一输出 48k 音频（SSTV 解码器内部再重采样）
    assert out_sr == pytest.approx(48_000.0)
    spec = np.abs(np.fft.rfft(out))
    freqs = np.fft.rfftfreq(len(out), 1.0 / out_sr)
    peak = freqs[np.argmax(spec[10:]) + 10]
    assert peak == pytest.approx(400.0, abs=25.0)


def test_sstv_from_noise_fails_without_fabricating_image(tmp_path):
    sr = 240_000.0
    rng = np.random.default_rng(11)
    n = int(sr * 2)
    noise = 0.01 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    out = tmp_path / "noise.png"
    res = decode_sstv_from_iq(noise, sr, str(out), mode="auto")
    assert res.get("success") is False
    assert not out.exists()


# ---------------------------------------------------------------- 工具注册

def _registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_satellite_rx_tools(reg, None)
    return reg


def test_tools_registered_and_plan_callable():
    reg = _registry()
    for name in ("sat_rx_plan", "sat_rx_diagnose", "sdr_lnb_receive",
                 "sdr_sstv_receive", "sat_rx_session"):
        assert name in reg.tools
    r = reg.call("sat_rx_plan", {"satellite": "qo_100",
                                 "latitude": 30.0, "longitude": 25.9})
    assert r.success is True
    assert r.data["if_hz"] == pytest.approx(739_500_000.0)


def test_plan_tool_unknown_satellite_is_readable_error():
    reg = _registry()
    r = reg.call("sat_rx_plan", {"satellite": "Not A Sat"})
    assert r.success is False
    assert "未知卫星" in r.content


def test_lnb_tool_without_hardware_explains_missing_lnb():
    reg = _registry()
    r = reg.call("sdr_lnb_receive", {"satellite": "qo_100"})
    assert r.success is False
    assert "LNB" in r.content
    assert "规划" in r.content
    assert r.data["error"] == "hardware_unavailable"


def test_session_receive_without_hardware_is_readable():
    reg = _registry()
    r = reg.call("sat_rx_session", {"action": "receive", "satellite": "noaa_19",
                                    "mode": "apt", "latitude": 30.0,
                                    "longitude": 120.0})
    assert r.success is False
    assert "SDR" in r.content or "硬件" in r.content


def test_session_invalid_action_rejected_by_schema():
    reg = _registry()
    r = reg.call("sat_rx_session", {"action": "launch", "satellite": "qo_100"})
    assert r.success is False
