# SPDX-License-Identifier: MIT
"""MainWindow 卫星接收任务接线：意图→状态机→既有硬件入口。"""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from main_window import MainWindow  # noqa: E402


class _Status:
    def __init__(self):
        self.messages = []

    def showMessage(self, text, *args):
        self.messages.append(text)


def _window(events, *, sdr=True):
    w = MainWindow.__new__(MainWindow)
    w._sat_reception = None
    w._sat_reception_last_result = None
    w._active_sdr_backend = object() if sdr else None
    w._recording = False
    w._record_file_path = None
    w._record_segments = []
    w._sat_tracking = False
    w._gimbal_follow = False
    w.sky_view = None
    w._status = _Status()
    w.statusBar = lambda: w._status

    def mark(name, result=None):
        def fn(*args):
            events.append((name, *args))
            return result if result is not None else True
        return fn

    w._reception_start_tracking = mark("start_tracking")
    w._reception_stop_tracking = mark("stop_tracking")
    w._reception_start_gimbal = mark("start_gimbal")
    w._reception_stop_gimbal = mark("stop_gimbal")
    w._reception_start_recording = mark("start_recording")
    w._reception_stop_recording = mark("stop_recording", {
        "path": r"D:\recordings\pass.iq", "segments": 1, "complete": True,
        "sidecar": r"D:\recordings\pass.iq.json",
        "sample_rate_hz": 1_000_000.0, "sidecar_error": ""})
    w._reception_start_live_decode = mark("start_live_decode")
    w._reception_stop_live_decode = mark("stop_live_decode")
    w._reception_decode_iq = mark("decode_iq")
    return w


def test_start_reception_uses_archive_and_existing_callbacks():
    events = []
    w = _window(events)
    res = w._start_satellite_reception(
        "NOAA 19", 137.1e6, follow_gimbal=True, record=True, decode=True)
    assert res["ok"] is True, res
    assert w._sat_reception.active is True
    names = [e[0] for e in events]
    assert names.index("start_tracking") < names.index("start_gimbal")
    assert names.index("start_gimbal") < names.index("start_recording")
    assert names.index("start_recording") < names.index("start_live_decode")
    assert ("start_tracking", "NOAA 19", 137.1e6) in events


def test_start_reception_without_real_sdr_is_refused():
    events = []
    w = _window(events, sdr=False)
    res = w._start_satellite_reception("NOAA 19", 137.1e6)
    assert res["ok"] is False
    assert res["code"] == "no_sdr"
    assert events == []


def test_multi_link_satellite_requires_explicit_mode():
    events = []
    w = _window(events)
    res = w._start_satellite_reception("ISS (ZARYA)", 145.8e6)
    assert res["ok"] is False
    assert res["code"] == "downlink_unavailable"
    assert {c["mode"] for c in res["choices"]} == {"nfm", "packet", "sstv"}
    assert events == []


def test_iss_sstv_link_passes_declared_fm_demod_to_controller():
    """目录里的 ISS SSTV 链路声明 demod=fm，主窗必须原样交给控制器。"""
    events = []
    w = _window(events)
    res = w._start_satellite_reception(
        "ISS (ZARYA)", 145.8e6, link_mode="sstv")
    assert res["ok"] is True, res
    assert w._sat_reception._decode_mode == "sstv"
    assert w._sat_reception._decode_demod == "fm"
    assert w._sat_reception._decode_offset_hz is None
    assert [e[0] for e in events] == ["start_tracking", "start_recording"]


def test_qo100_requires_actual_carrier_parameters():
    events = []
    w = _window(events)
    res = w._start_satellite_reception("QO-100", 10.48975e9,
                                       link_mode="qo100_nb")
    assert res["ok"] is False
    assert res["code"] == "carrier_parameters_required"
    assert events == []


def test_catalog_declared_bfo_reaches_the_controller(monkeypatch):
    """目录里声明了 carrier_offset_hz，主窗要原样交给控制器（SSB-SSTV 用）。

    BFO 是**某条链路**的属性（转发器/多普勒零点），不是全局设置；只在目录
    声明时才传，没声明就 None，控制器据此如实拒绝自动解码。
    """
    from mbdsdr_ai import sat_links as SL

    link = {"mode": "sstv", "demod": "usb", "freq_hz": 145.8e6,
            "carrier_offset_hz": -1234.5, "direction": "downlink"}
    monkeypatch.setattr(
        SL, "find_tuning_options",
        lambda _name: {"entry": {"_link_name": "fake"}, "downlinks": [link]})
    events = []
    w = _window(events)
    res = w._start_satellite_reception("FAKE SAT", 145.8e6)
    assert res["ok"] is True, res
    assert w._sat_reception._decode_demod == "usb"
    assert w._sat_reception._decode_offset_hz == -1234.5


def test_invalid_catalog_bfo_is_dropped_not_guessed(monkeypatch):
    """目录写了 NaN/布尔/字符串：一律 None（猜错会解出一张"很真"的错图）。"""
    from mbdsdr_ai import sat_links as SL

    for bad in (float("nan"), True, "abc"):
        link = {"mode": "sstv", "demod": "usb", "freq_hz": 145.8e6,
                "carrier_offset_hz": bad, "direction": "downlink"}
        monkeypatch.setattr(
            SL, "find_tuning_options",
            lambda _name, _l=link: {"entry": {"_link_name": "fake"},
                                    "downlinks": [_l]})
        w = _window([])
        res = w._start_satellite_reception("FAKE SAT", 145.8e6)
        assert res["ok"] is True, res
        assert w._sat_reception._decode_offset_hz is None, bad


def test_qo100_profile_key_is_accepted_without_bypassing_carrier_gate():
    events = []
    w = _window(events)
    res = w._start_satellite_reception("QO-100", 10.48975e9,
                                       link_mode="qo_100_nb")
    assert res["ok"] is False
    assert res["code"] == "carrier_parameters_required"
    assert events == []


def test_stop_reception_returns_recording_and_resets_button():
    events = []
    w = _window(events)
    assert w._start_satellite_reception("NOAA 19", 137.1e6)["ok"]
    events.clear()
    res = w._stop_satellite_reception("user_stop")
    assert res["ok"] is True
    assert res["recording_path"] == r"D:\recordings\pass.iq"
    assert [e[0] for e in events] == [
        "stop_live_decode", "stop_recording", "stop_tracking"]
    assert w._sat_reception.active is False


def test_execute_sky_receive_action_passes_options():
    events = []
    w = _window(events)
    w._sky_selected_name = lambda: "NOAA 19"
    w._compute_tune = lambda: {"base_freq_hz": 137.1e6}
    w._start_satellite_reception = lambda *a, **kw: (
        events.append(("mission", a, kw)) or {"ok": True, "status": "DONE"})
    res = w._execute_sky_action({
        "action": "receive", "satellite": "NOAA 19", "on": True,
        "frequency_hz": 137.1e6,
        "follow_gimbal": True, "record": True, "decode": True})
    assert res["ok"] is True
    assert events[0][0] == "mission"
    assert events[0][2]["follow_gimbal"] is True


def test_execute_sky_receive_action_preserves_decode_warnings():
    events = []
    w = _window(events)
    w._sky_selected_name = lambda: "ISS (ZARYA)"
    warning = "SSTV 仅录制，未自动解码"
    w._start_satellite_reception = lambda *a, **kw: {
        "ok": True, "status": "DONE", "code": "receiving",
        "decode_status": "recorded_only", "warnings": [warning]}
    res = w._execute_sky_action({
        "action": "receive", "satellite": "ISS (ZARYA)", "on": True,
        "frequency_hz": 145.8e6, "record": True, "decode": True})
    assert res["warnings"] == [warning]
    assert res["decode_status"] == "recorded_only"


def test_execute_sky_stop_preserves_recording_and_decode_status():
    events = []
    w = _window(events)
    w._sky_selected_name = lambda: "NOAA 19"
    warning = "录制已保存；本次任务尚未自动解码"
    w._stop_satellite_reception = lambda reason: {
        "ok": True, "status": "DONE", "recording_path": r"D:\pass.cf32",
        "decode_status": "recorded_only", "warnings": [warning]}
    res = w._execute_sky_action({
        "action": "receive", "satellite": "NOAA 19", "on": False})
    assert res["recording_path"] == r"D:\pass.cf32"
    assert res["decode_status"] == "recorded_only"
    assert res["warnings"] == [warning]


def test_real_stop_entry_displays_recording_only_warning():
    events = []
    w = _window(events)
    w._resolve_reception_link = lambda *a, **kw: (
        {"mode": "sstv", "freq_hz": 145.8e6}, [], "", "")
    w._start_satellite_reception("ISS (ZARYA)", 145.8e6, decode=True)
    w._status.messages.clear()
    w._stop_satellite_reception("user_stop")
    assert any(r"D:\recordings\pass.iq" in message and "尚未自动解码" in message
               for message in w._status.messages)


def test_tracking_stop_ends_active_reception():
    events = []
    w = _window(events)
    assert w._start_satellite_reception("NOAA 19", 137.1e6)["ok"]
    events.clear()
    w._stop_satellite_tracking()
    assert w._sat_reception.active is False
    assert "stop_recording" in [e[0] for e in events]
    assert "stop_tracking" in [e[0] for e in events]


def test_reception_stop_recording_reads_and_validates_disk_sidecar(tmp_path):
    events = []
    w = _window(events)
    del w._reception_stop_recording
    iq = tmp_path / "pass.iq"
    iq.write_bytes(b"")
    sidecar = tmp_path / "pass.iq.json"
    sidecar.write_text(json.dumps({
        "sample_rate": 1_000_000, "complete": True}), encoding="utf-8")
    w._record_file_path = str(iq)
    w._record_segments = [{
        "path": str(iq), "sidecar": str(sidecar), "sample_rate": 1_000_000.0,
        "complete": True, "sidecar_error": ""}]
    w._apply_recording = lambda on: events.append(("apply_record", on))
    info = w._reception_stop_recording()
    assert info["segments"] == 1
    assert info["complete"] is True
    assert info["sample_rate_hz"] == 1_000_000.0
    assert info["sidecar_error"] == ""


def test_reception_stop_recording_rejects_rate_mismatch(tmp_path):
    events = []
    w = _window(events)
    del w._reception_stop_recording
    iq = tmp_path / "pass.iq"
    iq.write_bytes(b"")
    sidecar = tmp_path / "pass.iq.json"
    sidecar.write_text(json.dumps({"sample_rate": 2_400_000}), encoding="utf-8")
    w._record_file_path = str(iq)
    w._record_segments = [{
        "path": str(iq), "sidecar": str(sidecar), "sample_rate": 1_000_000.0,
        "complete": True, "sidecar_error": ""}]
    w._apply_recording = lambda on: None
    info = w._reception_stop_recording()
    assert "不一致" in info["sidecar_error"]


def test_reception_stop_recording_reports_all_segments_without_decoding(tmp_path):
    events = []
    w = _window(events)
    del w._reception_stop_recording
    w._record_file_path = str(tmp_path / "second.iq")
    w._record_segments = [{"path": "first.iq"}, {"path": "second.iq"}]
    w._apply_recording = lambda on: None
    info = w._reception_stop_recording()
    assert info["segments"] == 2
    assert info["sample_rate_hz"] == 0.0


class _FakePanel:
    def __init__(self):
        self.calls = []
        self.selected = []

    def select_satellite(self, name):
        self.selected.append(name)
        return True

    def decode_iq_file(self, path, sample_rate_hz=None):
        self.calls.append(("lrpt", path, sample_rate_hz))
        return True

    def decode_apt_iq_file(self, path, *, sample_rate_hz, satellite):
        self.calls.append(("apt", path, sample_rate_hz, satellite))
        return True

    def decode_sstv_iq_file(self, path, *, sample_rate_hz, demod, offset_hz=None):
        if str(demod or "").strip().lower() not in ("fm", "usb", "lsb"):
            return False
        self.calls.append(("sstv", path, sample_rate_hz, demod, offset_hz))
        return True


def test_reception_decode_iq_routes_apt_and_lrpt_with_verified_rate(tmp_path):
    events = []
    w = _window(events)
    del w._reception_decode_iq
    iq = tmp_path / "pass.iq"
    iq.write_bytes(b"")
    panel = _FakePanel()
    w._reception_panel = lambda: panel
    assert w._reception_decode_iq(str(iq), "apt", "NOAA 19", 1_000_000.0)
    assert w._reception_decode_iq(str(iq), "lrpt", "METEOR-M2", 1_000_000.0)
    assert panel.selected == ["NOAA 19", "METEOR-M2"]
    assert panel.calls == [
        ("apt", str(iq), 1_000_000.0, "NOAA 19"),
        ("lrpt", str(iq), 1_000_000.0)]


def test_reception_decode_iq_refuses_unknown_rate_or_missing_file(tmp_path):
    events = []
    w = _window(events)
    del w._reception_decode_iq
    panel = _FakePanel()
    w._reception_panel = lambda: panel
    iq = tmp_path / "pass.iq"
    iq.write_bytes(b"")
    assert not w._reception_decode_iq(str(iq), "apt", "NOAA 19", 0)
    assert not w._reception_decode_iq(str(tmp_path / "missing.iq"), "lrpt",
                                      "METEOR-M2", 1_000_000)
    assert panel.calls == []


def test_reception_decode_iq_routes_sstv_only_with_explicit_demod(tmp_path):
    events = []
    w = _window(events)
    del w._reception_decode_iq
    panel = _FakePanel()
    w._reception_panel = lambda: panel
    iq = tmp_path / "pass.iq"
    iq.write_bytes(b"")

    assert w._reception_decode_iq(
        str(iq), "sstv", "ISS (ZARYA)", 1_000_000.0, "fm")
    assert panel.calls == [
        ("sstv", str(iq), 1_000_000.0, "fm", None)]

    # 未声明调制不得默认按 FM 解调。
    assert not w._reception_decode_iq(
        str(iq), "sstv", "ISS (ZARYA)", 1_000_000.0, "")
    assert len(panel.calls) == 1


def test_frame_tick_stops_mission_when_recording_disappears():
    events = []
    w = _window(events)
    assert w._start_satellite_reception("NOAA 19", 137.1e6)["ok"]
    events.clear()
    w._recording = False
    w._frame_seq = 0
    w._SKY_FRAME_EVERY = 10
    w._update_sky_satellites = lambda: None
    w._on_frame_tick()
    assert w._sat_reception.active is False
    assert "stop_recording" in [e[0] for e in events]
