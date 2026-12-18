# SPDX-License-Identifier: MIT
"""Pass-capture planning, boundaries, hardware honesty and artifact contracts."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from mbdsdr_ai import pass_capture as pc
from mbdsdr_ai.sat_links import load_sat_link
from mbdsdr_ai.tool_registry import ToolRegistry


def _plan(tmp_path, mode="apt", satellite="NOAA 19", link_index=None):
    return pc.plan_pass_capture(satellite, 100.0, 110.0, str(tmp_path),
                                mode=mode, sample_rate_hz=48000,
                                prepare_s=10, post_s=5,
                                link_index=link_index)


def test_aos_los_boundaries_and_terminal_states():
    window = pc.capture_window(100, 110, prepare_s=10)
    assert pc.state_at(pc.PLANNED, 89.999, window) == pc.PLANNED
    assert pc.state_at(pc.PLANNED, 90, window) == pc.PREPARING
    assert pc.state_at(pc.PREPARING, 95, window) == pc.TRACKING
    assert pc.state_at(pc.TRACKING, 99.999, window) == pc.TRACKING
    assert pc.state_at(pc.TRACKING, 100, window) == pc.RECORDING  # AOS inclusive
    assert pc.state_at(pc.RECORDING, 110, window) == pc.RECORDING  # LOS inclusive
    assert pc.state_at(pc.RECORDING, 110.001, window) == pc.DECODING
    for terminal in (pc.COMPLETE, pc.FAILED, pc.CANCELLED):
        assert pc.state_at(terminal, 200, window) == terminal


def test_invalid_windows_do_not_round_or_guess():
    for aos, los in ((100, 100), (110, 100), (float("nan"), 110),
                     (100, float("inf"))):
        with pytest.raises(ValueError):
            pc.capture_window(aos, los)
    with pytest.raises(ValueError):
        pc.capture_window(100, 110, prepare_s=-1)


def test_doppler_sign_units_and_validation():
    closing = pc.doppler_tuning(137_100_000, -1.0)
    receding = pc.doppler_tuning(137_100_000, 1.0)
    assert closing["doppler_hz"] == pytest.approx(457.316, abs=0.01)
    assert closing["tuning_hz"] > closing["nominal_hz"]
    assert receding["doppler_hz"] == pytest.approx(-457.316, abs=0.01)
    assert receding["tuning_hz"] < receding["nominal_hz"]
    for freq, rate in ((0, 1), (-1, 1), (1, float("nan"))):
        with pytest.raises(ValueError):
            pc.doppler_tuning(freq, rate)


def test_plan_uses_catalog_frequency_and_safe_artifacts(tmp_path):
    plan = _plan(tmp_path)
    expected = load_sat_link("noaa_19")["links"][0]["freq_hz"]
    assert plan["downlink_hz"] == expected == 137_100_000
    assert plan["state"] == pc.PLANNED
    assert plan["artifacts"]["iq_data"].endswith(".sigmf-data")
    assert plan["artifacts"]["audio"].endswith(".wav")
    assert plan["artifacts"]["image"].endswith(".png")
    evil = pc.artifact_paths("../NOAA 19", str(tmp_path), 100, "apt")
    assert ".." not in evil["stem"]
    assert not list(tmp_path.iterdir())  # planning has no filesystem side effects


def test_qo100_is_not_given_fake_leo_pass(tmp_path):
    with pytest.raises(pc.CaptureError, match="GEO"):
        _plan(tmp_path, satellite="QO-100")


def test_multiple_downlinks_require_an_explicit_link_index(tmp_path):
    """多下行卫星不再默默取第一条：整段录制都按这条频点走，取错就白录。"""
    with pytest.raises(pc.CaptureError) as excinfo:
        _plan(tmp_path, satellite="ISS (ZARYA)")
    assert excinfo.value.code == "multiple_links"
    message = str(excinfo.value)
    assert "3 条公开下行" in message
    assert "[2] sstv 145.800 MHz" in message

    # 显式选择：packet 是第二条，频点必须来自目录而不是默认值（raw 不解调，
    # 与任何链路都不矛盾）。
    chosen = _plan(tmp_path, satellite="ISS (ZARYA)", mode="raw", link_index=1)
    assert chosen["downlink_hz"] == 145_825_000.0
    assert chosen["link"]["mode"] == "packet"

    # 索引越界仍是 unknown_link（不夹到端点、不猜最近一条）。
    with pytest.raises(pc.CaptureError) as bad:
        _plan(tmp_path, satellite="ISS (ZARYA)", link_index=9)
    assert bad.value.code == "unknown_link"


def test_qo100_presets_keep_unknowns_explicit(tmp_path):
    entry = load_sat_link("qo_100")
    assert len(entry["links"]) == 2
    modes = {link["mode"]: link for link in entry["links"]}
    assert modes["usb"]["local_oscillator_hz"] == 9_750_000_000
    assert modes["usb"]["bookmark_hz"] == (
        modes["usb"]["freq_hz"] - modes["usb"]["local_oscillator_hz"])
    assert modes["raw"]["bandwidth_hz"] == 8_000_000
    assert modes["raw"]["unknown"]["datv_symbol_rate_hz"] is None
    assert modes["usb"]["unknown"]["ssb_center_offset_hz"] is None
    from mbdsdr_ai.frequency_manager import FrequencyManager
    manager = FrequencyManager(user_path=str(tmp_path / "absent.json"))
    qo = [b for b in manager.bookmarks if b.category == "卫星" and "QO-100" in b.name]
    assert {b.center_hz for b in qo} == {
        modes["usb"]["bookmark_hz"], modes["raw"]["bookmark_hz"]}
    assert {b.mode for b in qo} == {"USB", "RAW"}


class _Clock:
    def __init__(self, values):
        self.values = iter(values)

    def __call__(self):
        return next(self.values)


class _Backend:
    def __init__(self, fail_tune=False, no_samples=False):
        self.status = SimpleNamespace(connected=True, error="")
        self.frequency = 100e6
        self.rate = 1000.0
        self.fail_tune = fail_tune
        self.no_samples = no_samples
        self.tuned = []
        self.gains = []

    def get_frequency(self):
        return self.frequency

    def get_sample_rate(self):
        return self.rate

    def set_frequency(self, hz):
        if self.fail_tune:
            return False
        self.frequency = hz
        self.tuned.append(hz)
        return True

    def set_sample_rate(self, hz):
        self.rate = hz
        return True

    def set_gain(self, value):
        self.gains.append(value)
        return True

    def set_demod(self, mode):
        return True

    def read_samples(self, count):
        return None if self.no_samples else np.ones(count, dtype=np.complex64)


def _manager(backend):
    return SimpleNamespace(active_backend=backend)


def test_execution_tracks_records_and_degrades_apt_honestly(tmp_path):
    plan = _plan(tmp_path)
    backend = _Backend()
    states = []
    clock = _Clock([89, 90, 94.9, 95, 99.9, 100, 105, 109.9, 110, 110.01, 111])
    result = pc.run_pass_capture(
        plan, _manager(backend), now=clock, sleep=lambda _: None,
        predictor=lambda sat, freq, when: {"doppler_shift_hz": -10.0 + when / 100},
        on_state=lambda state, data: states.append(state))
    assert result["success"] is True
    assert result["samples"] > 0
    assert result["state"] == pc.COMPLETE
    assert result["degraded"] is True
    assert result["decode_status"] == "skipped"
    assert "noaa_apt_demod_unavailable" in result["decode_reason"]
    assert pc.RECORDING in states and pc.DECODING in states
    assert backend.tuned[0] == pytest.approx(plan["downlink_hz"] - 9.1)
    assert result["samples"] == 4 * 4800
    assert result["recording_duration_s"] == pytest.approx(0.4)
    assert backend.frequency == 100e6  # original tuning restored
    for key in ("iq_data", "iq_meta", "report"):
        assert result.get(key) or plan["artifacts"][key]
        assert __import__("os").path.getsize(plan["artifacts"][key]) > 0
    report = json.loads(open(plan["artifacts"]["report"], encoding="utf-8").read())
    assert report["samples"] == result["samples"]
    # 复盘只读 report 就能重建「这次收了什么」：链路/频点/采样率/产物 stem/
    # 解码音频来源都在稳定字段里，不用靠调用方另记一份。
    assert report["schema"] == "mbdsdr.pass-capture/1"
    assert report["link_mode"] == "apt"
    assert report["link_freq_hz"] == plan["downlink_hz"]
    assert report["sample_rate_hz"] == plan["sample_rate_hz"]
    assert report["plan_stem"] == plan["artifacts"]["stem"]
    assert report["audio_source"] == "none"  # 这次没有音频可解（APT 缺 IQ→音频阶段）
    assert not __import__("os").path.exists(plan["artifacts"]["image"])
    assert result["image"] is None


def test_execution_requires_explicit_station_for_real_doppler(tmp_path):
    plan = _plan(tmp_path)
    backend = _Backend()
    result = pc.run_pass_capture(plan, _manager(backend), now=lambda: 95)
    assert result["success"] is False
    assert result["errors"][0]["code"] == "station_required"
    assert backend.tuned == []
    assert not list(tmp_path.iterdir())


def test_no_hardware_returns_error_without_creating_files(tmp_path):
    plan = _plan(tmp_path)
    result = pc.run_pass_capture(plan, _manager(None), now=lambda: 95)
    assert result["success"] is False
    assert result["state"] == pc.FAILED
    assert result["errors"][0]["code"] == "hardware_unavailable"
    assert not list(tmp_path.iterdir())


def test_disconnected_backend_and_missed_pass(tmp_path):
    plan = _plan(tmp_path)
    backend = _Backend()
    backend.status.connected = False
    result = pc.run_pass_capture(plan, _manager(backend), now=lambda: 95)
    assert result["errors"][0]["code"] == "hardware_unavailable"
    backend.status.connected = True
    result = pc.run_pass_capture(plan, _manager(backend), now=lambda: 111)
    assert result["errors"][0]["code"] == "pass_missed"
    assert backend.tuned == []


@pytest.mark.parametrize("backend,code", [
    (_Backend(fail_tune=True), "tune_failed"),
    (_Backend(no_samples=True), "no_samples"),
])
def test_runtime_failure_closes_real_artifacts(tmp_path, backend, code):
    plan = _plan(tmp_path)
    clock = _Clock([95, 100])
    result = pc.run_pass_capture(
        plan, _manager(backend), now=clock, sleep=lambda _: None,
        predictor=lambda sat, freq, when: {"doppler_shift_hz": 0})
    assert result["success"] is False
    assert result["errors"][0]["code"] == code
    assert result["decode_status"] == "skipped"
    assert backend.frequency == 100e6
    assert __import__("os").path.getsize(plan["artifacts"]["iq_meta"]) > 0


def test_doppler_failure_does_not_reuse_stale_frequency(tmp_path):
    plan = _plan(tmp_path)
    backend = _Backend()
    result = pc.run_pass_capture(
        plan, _manager(backend), now=lambda: 95, sleep=lambda _: None,
        predictor=lambda sat, freq, when: (_ for _ in ()).throw(RuntimeError("TLE missing")))
    assert result["errors"][0]["code"] == "doppler_unavailable"
    assert result["doppler_hz"] is None
    assert backend.tuned == [100e6]  # only the final restoration touched hardware


def test_hand_edited_plan_must_use_a_catalog_downlink(tmp_path):
    """plan 是 JSON，人手能改：频点不在该星目录里就拒绝执行，不录「名不符实」。"""
    plan = _plan(tmp_path)  # NOAA 19 · apt · 137.100 MHz
    backend = _Backend()

    wrong_freq = dict(plan, downlink_hz=137_500_000.0, tuning_hz=137_500_000.0)
    with pytest.raises(pc.CaptureError) as bad_freq:
        pc.run_pass_capture(wrong_freq, _manager(backend), now=lambda: 95,
                            sleep=lambda _: None)
    assert bad_freq.value.code == "link_not_in_catalog"
    assert "137.500 MHz" in str(bad_freq.value)
    assert "137.100 MHz" in str(bad_freq.value)  # 候选要列出来，别只说「错了」

    wrong_sat = dict(plan, satellite="NOT IN CATALOG 12345")
    with pytest.raises(pc.CaptureError) as bad_sat:
        pc.run_pass_capture(wrong_sat, _manager(backend), now=lambda: 95,
                            sleep=lambda _: None)
    assert bad_sat.value.code == "unknown_satellite"

    # 校验发生在碰硬件之前：两次拒绝都不应产生任何调谐。
    assert backend.tuned == []


def test_capture_mode_must_match_the_link_kind(tmp_path):
    """「录 A 解 B」要被拦下：APT 解调器不能配一条话音/图像之外的链路。"""
    # NOAA 19 只有 apt 链路：用 sstv 捕获模式就是模式与链路自相矛盾。
    with pytest.raises(pc.CaptureError) as mismatch:
        _plan(tmp_path, mode="sstv")
    assert mismatch.value.code == "mode_link_mismatch"
    assert "sstv" in str(mismatch.value) and "apt" in str(mismatch.value)

    # raw 不做解调：任何链路都能录，不算矛盾。
    assert _plan(tmp_path, mode="raw")["mode"] == "raw"
    # fm 话音链路允许用 nfm 解调（AO-91 是 FM 话音）。
    assert _plan(tmp_path, mode="nfm", satellite="AO-91 (FOX-1B)")["link"]["mode"] == "fm"


def test_hand_edited_plan_mode_must_match_the_link_kind(tmp_path):
    """plan 的 mode 也能被改：频点合法但模式不对，执行前就要拒绝。"""
    plan = _plan(tmp_path)  # NOAA 19 · apt
    tampered = dict(plan, mode="sstv")
    backend = _Backend()
    with pytest.raises(pc.CaptureError) as bad:
        pc.run_pass_capture(tampered, _manager(backend), now=lambda: 95,
                            sleep=lambda _: None)
    assert bad.value.code == "mode_link_mismatch"
    assert backend.tuned == []


def test_hand_edited_plan_artifacts_must_stay_in_the_session(tmp_path):
    """产物路径是 JSON 里的字段：不许借别的会话的 IQ，也不许把 stem 改成别的星。"""
    plan = _plan(tmp_path)  # NOAA 19 · apt
    backend = _Backend()

    borrowed = dict(plan, artifacts=dict(plan["artifacts"],
                                        iq_data=str(tmp_path / "borrowed.sigmf-data")))
    with pytest.raises(pc.CaptureError) as bad:
        pc.run_pass_capture(borrowed, _manager(backend), now=lambda: 95,
                            sleep=lambda _: None)
    assert bad.value.code == "artifact_path_mismatch"
    assert "iq_data" in str(bad.value)

    renamed = dict(plan, artifacts=dict(plan["artifacts"],
                                       stem=str(tmp_path / "OTHER_20260101T000000Z_apt")))
    with pytest.raises(pc.CaptureError) as stem_bad:
        pc.run_pass_capture(renamed, _manager(backend), now=lambda: 95,
                            sleep=lambda _: None)
    assert stem_bad.value.code == "artifact_path_mismatch"
    assert "stem" in str(stem_bad.value)

    # 拒绝发生在碰硬件之前。
    assert backend.tuned == []


def test_sstv_execution_writes_real_audio_and_reports_decode_failure(tmp_path):
    plan = _plan(tmp_path, mode="sstv", satellite="ISS (ZARYA)", link_index=2)
    backend = _Backend()
    result = pc.run_pass_capture(
        plan, _manager(backend), now=_Clock([95, 100, 110.01, 111]),
        sleep=lambda _: None,
        predictor=lambda sat, freq, when: {"doppler_shift_hz": 0})
    assert result["success"] is True  # real capture survives downstream no-SSTV
    assert result["decode_status"] == "failed"
    assert result["state"] == pc.COMPLETE
    assert __import__("os").path.getsize(result["audio_path"]) > 44  # WAV header
    assert __import__("os").path.getsize(plan["artifacts"]["iq_data"]) > 0


def test_apt_real_audio_decodes_and_missing_audio_is_skipped(tmp_path):
    plan = _plan(tmp_path)
    missing = pc.decode_capture(plan)
    assert missing["decode_status"] == "skipped"
    assert missing["image"] is None
    from scipy.io import wavfile
    from mbdsdr_ai.noaa_apt_lite import synthesize_test_images, synthesize_apt_audio
    a, b = synthesize_test_images(8)
    audio = synthesize_apt_audio(a, b, fs=24000)
    path = str(tmp_path / "real_fixture.wav")
    wavfile.write(path, 24000, (audio * 32767).astype(np.int16))
    decoded = pc.decode_capture(plan, path)
    assert decoded["decode_status"] == "complete"
    assert decoded["decode"]["apt_present"] is True
    assert __import__("os").path.getsize(decoded["image"]) > 0
    # 外部音频可用，但必须标明「不是本次录制」，别让结果看起来像本会话产物。
    assert decoded["audio_source"] == "external"


def test_decode_marks_whether_audio_belongs_to_the_plan(tmp_path):
    """解码输入是哪份音频要写出来；文件不存在给明确失败，不落到「没同步」。"""
    from scipy.io import wavfile
    from mbdsdr_ai.noaa_apt_lite import synthesize_test_images, synthesize_apt_audio

    plan = _plan(tmp_path)  # NOAA 19 · apt
    a, b = synthesize_test_images(8)
    audio = synthesize_apt_audio(a, b, fs=24000)
    wavfile.write(plan["artifacts"]["audio"], 24000, (audio * 32767).astype(np.int16))

    own = pc.decode_capture(plan, plan["artifacts"]["audio"])
    assert own["decode_status"] == "complete"
    assert own["audio_source"] == "plan"

    missing = pc.decode_capture(plan, str(tmp_path / "nope.wav"))
    assert missing["decode_status"] == "failed"
    assert missing["decode_reason"].startswith("audio_missing:")
    assert missing["image"] is None


def test_sstv_missing_audio_and_raw_capture_degrade(tmp_path):
    sstv = _plan(tmp_path, mode="sstv", satellite="ISS (ZARYA)", link_index=2)
    assert pc.decode_capture(sstv)["decode_reason"] == "audio_required"
    raw = _plan(tmp_path, mode="raw")
    assert pc.decode_capture(raw)["decode_status"] == "skipped"
    assert "not_in_capture_slice" in pc.decode_capture(raw)["decode_reason"]


def test_tool_plan_run_and_domain_registration(tmp_path):
    from mbdsdr_ai.sdr_tools import register_sdr_tools
    from mbdsdr_ai.core.mcp_server import _TOOL_DOMAIN
    assert _TOOL_DOMAIN["sat_pass_capture"] == "卫星链路"

    class Agent:
        tool_registry = ToolRegistry()

    agent = Agent()
    register_sdr_tools(agent)
    assert agent.tool_registry.is_write_tool("sat_pass_capture") is True
    result = agent.tool_registry.call("sat_pass_capture", {
        "action": "plan", "satellite": "NOAA 19", "aos_unix": 100,
        "los_unix": 110, "output_dir": str(tmp_path)})
    assert result.success and result.data["state"] == pc.PLANNED
    no_station = agent.tool_registry.call("sat_pass_capture", {
        "action": "run", "plan": result.data})
    assert not no_station.success
    no_hw = agent.tool_registry.call("sat_pass_capture", {
        "action": "run", "plan": result.data, "latitude": 0, "longitude": 0})
    assert not no_hw.success
    assert no_hw.data["errors"][0]["code"] == "hardware_unavailable"
    from mbdsdr_ai.core.mcp_server import MCPToolSet
    mcp = MCPToolSet().call_tool("sat_pass_capture", {
        "satellite": "NOAA 19", "aos_unix": 100, "los_unix": 110,
        "output_dir": str(tmp_path)})
    assert mcp["state"] == pc.PLANNED
    assert "plan" not in mcp  # MCP plan does not accept/execute a device session
