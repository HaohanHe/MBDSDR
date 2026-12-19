# SPDX-License-Identifier: MIT
"""声卡输入录音对话框：设备刷新、成功/失败人话、线程收尾与父窗口挂载。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import pytest
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from desktop.audio_record_dialog import AudioRecordDialog, open_audio_record_dialog  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_audio_choices():
    from desktop import audio_record_dialog as ard
    ard._LAST_AUDIO.update(device=-1, rate="48000", seconds=5.0, channels=1, path="")
    yield
    ard._LAST_AUDIO.update(device=-1, rate="48000", seconds=5.0, channels=1, path="")


def _wait_done(dlg: AudioRecordDialog, timeout: float = 3.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if dlg._worker is None and dlg._last_result is not None:
            return
        time.sleep(0.01)
    raise AssertionError("录音线程未在超时内结束")


def _devices():
    return [
        {"index": 2, "name": "DE-19 USB Audio", "max_input_channels": 1,
         "default_samplerate": 48000.0},
        {"index": 5, "name": "USB PnP Sound Device", "max_input_channels": 2,
         "default_samplerate": 44100.0},
    ]


def test_devices_listed_including_default_and_refresh_has_feedback():
    dlg = AudioRecordDialog(devices_fn=_devices)
    assert dlg.device_combo.count() == 3  # 默认 + 2 个设备
    assert dlg.device_combo.itemData(0) == -1
    assert "DE-19 USB Audio" in dlg.device_combo.itemText(1)
    assert not dlg.stop_btn.isEnabled()
    assert "停止" in dlg.stop_btn.toolTip()
    before = dlg.status_label.text()
    dlg.refresh_btn.click()
    assert dlg.status_label.text() != before
    assert "发现 2 个" in dlg.status_label.text()
    dlg.close()


def test_record_success_updates_status_and_result():
    calls = []

    def fake_record(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "path": "/tmp/audio_in_test.wav", "frames": 48000,
                "sample_rate": kwargs["sample_rate"], "duration_s": 1.0,
                "error": ""}

    dlg = AudioRecordDialog(devices_fn=_devices, record_fn=fake_record)
    dlg.device_combo.setCurrentIndex(1)  # DE-19 #2
    dlg.seconds_spin.setValue(1.0)
    dlg.rate_combo.setCurrentText("48000")
    dlg.path_edit.setText("/tmp/audio_in_test.wav")
    dlg.record_btn.click()
    _wait_done(dlg)
    assert len(calls) == 1
    kw = calls[0]
    assert kw["device_index"] == 2
    assert kw["seconds"] == 1.0
    assert kw["sample_rate"] == 48000
    assert kw["channels"] == 1
    assert kw["out_path"] == "/tmp/audio_in_test.wav"
    assert dlg._last_result["ok"] is True
    text = dlg.status_label.text()
    assert "录音完成" in text and "/tmp/audio_in_test.wav" in text
    assert dlg.record_btn.isEnabled()
    assert not dlg.stop_btn.isEnabled()
    dlg.close()


def test_recording_status_shows_elapsed_timer():
    import threading

    gate = threading.Event()

    def slow_record(**kwargs):
        gate.wait(timeout=2.0)
        return {"ok": True, "path": "/tmp/slow.wav", "frames": 1,
                "sample_rate": 48000, "duration_s": 0.1, "error": ""}

    dlg = AudioRecordDialog(devices_fn=_devices, record_fn=slow_record)
    dlg.record_btn.click()
    time.sleep(0.25)
    app.processEvents()
    text = dlg.status_label.text()
    assert "正在录音" in text and "已录" in text, text
    assert not dlg.record_btn.isEnabled()
    assert dlg.stop_btn.isEnabled()
    assert not dlg.device_combo.isEnabled() and not dlg.rate_combo.isEnabled()
    assert not dlg.seconds_spin.isEnabled() and not dlg.path_edit.isEnabled()
    gate.set()
    _wait_done(dlg)
    assert dlg.record_btn.isEnabled() and not dlg.stop_btn.isEnabled()
    assert dlg.device_combo.isEnabled() and dlg.rate_combo.isEnabled()
    dlg.close()


def test_record_failure_and_exception_are_humanized():
    dlg = AudioRecordDialog(
        devices_fn=_devices,
        record_fn=lambda **k: {"ok": False, "path": "", "frames": 0,
                               "sample_rate": 48000, "duration_s": 0.0,
                               "error": "未采到音频数据（设备无输入或格式不匹配）"})
    dlg.record_btn.click()
    _wait_done(dlg)
    text = dlg.status_label.text()
    assert "录音失败" in text and "下一步" in text
    assert "设备无输入" in text

    def boom(**k):
        raise RuntimeError("portaudio exploded")

    dlg._last_result = None
    dlg._record_fn = boom
    dlg.record_btn.click()
    _wait_done(dlg)
    text = dlg.status_label.text()
    assert "录音失败" in text and "下一步" in text
    assert "portaudio exploded" not in text
    dlg.close()


def test_choices_remembered_between_dialogs():
    dlg = AudioRecordDialog(devices_fn=_devices)
    dlg.device_combo.setCurrentIndex(2)  # USB PnP Sound Device #5
    dlg.rate_combo.setCurrentText("44100")
    dlg.seconds_spin.setValue(12.5)
    dlg.channels_combo.setCurrentIndex(1)  # 双声道
    dlg.path_edit.setText("/tmp/fixed.wav")
    dlg.close()
    dlg2 = AudioRecordDialog(devices_fn=_devices)
    assert dlg2.device_combo.currentData() == 5
    assert dlg2.rate_combo.currentText() == "44100"
    assert dlg2.seconds_spin.value() == 12.5
    assert dlg2.channels_combo.currentData() == 2
    assert dlg2.path_edit.text() == "/tmp/fixed.wav"
    dlg2.close()


def test_reject_esc_requests_stop_and_keeps_choices():
    dlg = AudioRecordDialog(devices_fn=_devices)
    dlg.rate_combo.setCurrentText("96000")
    dlg._stop_event = __import__("threading").Event()
    dlg.reject()
    assert dlg._stop_event.is_set()
    assert not dlg._tick.isActive()


def test_open_helper_attaches_to_parent():
    parent = QWidget()
    dlg = open_audio_record_dialog(parent)
    try:
        assert parent._audio_record_dialog is dlg
        assert dlg.windowTitle() == "声卡输入录音"
    finally:
        dlg.close()
        parent.close()
