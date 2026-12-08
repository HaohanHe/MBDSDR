# SPDX-License-Identifier: MIT
"""SSTV cf32 IQ 解调入口（``decode_sstv_iq``）的确定性回归。

合成组首式 Robot36 音频 -> FM 调制为 cf32 IQ -> 解调并出图。
这是 DSP/接线证据，**不是 SSTV OTA 验收**：仓库没有真实 SSTV 空中样本。
"""
import json
import os
import sys

import numpy as np
import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

FS = 48000
RX_SR = 96000.0
FDEV = 5000.0


def _segments_to_audio(segments):
    """segments: [(dur_ms, freq_hz)] -> 48 kHz 单声道音频。"""
    out = []
    phase = 0.0
    for dur_ms, f0 in segments:
        n = int(round(dur_ms / 1000.0 * FS))
        dphi = 2 * np.pi * f0 / FS
        ph = phase + np.cumsum(np.full(n, dphi))
        out.append(np.sin(ph))
        phase = ph[-1]
    return np.concatenate(out).astype(np.float32)


def _vis_header(vis_code):
    segs = [(300.0, 1200.0), (10.0, 1900.0), (30.0, 1200.0)]
    ones = 0
    for b in range(7):
        bit = (vis_code >> b) & 1
        ones += bit
        segs.append((30.0, 1100.0 if bit else 1300.0))
    segs.append((30.0, 1100.0 if ones % 2 else 1300.0))
    segs.append((30.0, 1200.0))
    return segs


def _grouped_robot36_audio(period_ms=300.0, n_groups=120):
    """组首式 Robot36：每组 9ms 同步 + porch + Y0 + Cb + Y1 + Cr。"""
    sync_ms, porch_ms = 9.0, 3.0
    uv = (period_ms - sync_ms - porch_ms) / 6.0
    y = 2.0 * uv
    segs = []
    for _ in range(n_groups):
        segs += [
            (sync_ms, 1200.0), (porch_ms, 1500.0),
            (y / 2, 2200.0), (y / 2, 1500.0),   # Y0: 左亮右暗
            (uv, 1900.0),                       # Cb: 中性
            (y / 2, 1500.0), (y / 2, 2200.0),   # Y1: 反相
            (uv, 1900.0),                       # Cr: 中性
        ]
    return _segments_to_audio(_vis_header(8) + segs)


def _fm_modulate(audio):
    from math import gcd
    from scipy.signal import resample_poly

    up, down = int(RX_SR), FS
    g = gcd(up, down)
    audio_rx = resample_poly(audio.astype(np.float64), up // g, down // g)
    phase_inc = 2 * np.pi * FDEV * audio_rx / RX_SR
    return np.exp(1j * np.cumsum(phase_inc)).astype(np.complex64)


@pytest.fixture(scope="module")
def robot36_iq(tmp_path_factory):
    iq = _fm_modulate(_grouped_robot36_audio())
    d = tmp_path_factory.mktemp("sstv_iq")
    path = d / "sstv_capture.cf32"
    iq.tofile(str(path))
    (d / "sstv_capture.cf32.json").write_text(
        json.dumps({"sample_rate": RX_SR, "format": "cf32", "complete": True}),
        encoding="utf-8")
    return path


def test_decode_sstv_iq_fm_robot36(robot36_iq, tmp_path):
    from mbdsdr_ai.decoders import decode_sstv_iq

    out = decode_sstv_iq(str(robot36_iq), output_dir=str(tmp_path), demod="fm")

    assert "error" not in out, out.get("error")
    assert out["mode"] == "Robot 36", out
    assert out.get("layout") == "grouped"
    assert out["rows_decoded"] >= 200
    assert out["input_kind"] == "iq"
    assert out["demod"] == "fm"
    assert out["sample_rate_hz"] == RX_SR
    assert os.path.getsize(out["output_path"]) > 1000


def test_decode_sstv_iq_requires_explicit_demod(robot36_iq, tmp_path):
    from mbdsdr_ai.decoders import decode_sstv_iq

    out = decode_sstv_iq(str(robot36_iq), output_dir=str(tmp_path))

    assert "demod=fm/usb/lsb" in out["error"]


def test_decode_sstv_iq_ssb_requires_offset(robot36_iq, tmp_path):
    from mbdsdr_ai.decoders import decode_sstv_iq

    out = decode_sstv_iq(str(robot36_iq), output_dir=str(tmp_path), demod="usb")

    assert "offset_hz" in out["error"]


def test_decode_sstv_iq_rejects_wav(tmp_path):
    from mbdsdr_ai.decoders import decode_sstv_iq

    path = tmp_path / "already_audio.wav"
    path.write_bytes(b"RIFF")

    out = decode_sstv_iq(str(path), demod="fm")

    assert "只接受原始 IQ" in out["error"]


def test_decode_sstv_iq_rejects_missing_rate(tmp_path):
    from mbdsdr_ai.decoders import decode_sstv_iq

    path = tmp_path / "capture.cf32"
    path.write_bytes(b"\0" * 64)

    out = decode_sstv_iq(str(path), demod="fm")

    assert "缺少可信 sample_rate" in out["error"]


def _sstv_tool_registry():
    from mbdsdr_ai.satellite_rx import register_satellite_rx_tools
    from mbdsdr_ai.tool_registry import ToolRegistry

    reg = ToolRegistry()
    register_satellite_rx_tools(reg, None)
    return reg


def test_sdr_sstv_receive_tool_honours_declared_fm(robot36_iq, tmp_path):
    """工具层把显式 demod=fm 交给 decode_sstv_iq，而不是只走旧 NFM 猜测。"""
    reg = _sstv_tool_registry()
    r = reg.call("sdr_sstv_receive", {
        "input_path": str(robot36_iq),
        "demod": "fm",
        "sstv_mode": "auto",
        "output_path": str(tmp_path / "tool_fm.png"),
    })

    assert r.success is True, r.content
    assert r.data["demod"] == "fm"
    assert r.data["mode"] == "Robot 36"
    assert os.path.getsize(r.data["output_path"]) > 1000


def test_sdr_sstv_receive_tool_blocks_ssb_without_offset(robot36_iq, tmp_path):
    reg = _sstv_tool_registry()
    r = reg.call("sdr_sstv_receive", {
        "input_path": str(robot36_iq),
        "demod": "usb",
        "output_path": str(tmp_path / "tool_usb.png"),
    })

    assert r.success is False
    assert "offset_hz" in r.content
