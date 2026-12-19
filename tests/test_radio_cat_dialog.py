# SPDX-License-Identifier: MIT
"""电台 CAT 控制对话框：连接/失败人话、读写频率、模式、PTT 与断开释放。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import pytest
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from desktop.radio_cat_dialog import (  # noqa: E402
    RadioCatDialog, open_radio_cat_dialog,
)


class FakeRadio:
    instances: list["FakeRadio"] = []
    ports = ["COM9: Xiegu G106C (COM9)", "COM6: Bluetooth Serial (COM6)"]

    def __init__(self, port="", baudrate=38400, model="auto", civ_addr=None,
                 ptt_method="cat"):
        self.init = dict(port=port, baudrate=baudrate, model=model,
                         civ_addr=civ_addr, ptt_method=ptt_method)
        self.calls: list[tuple] = []
        self.connect_ok = True
        self.read_result = 14074000
        self.set_freq_result = True
        self.set_mode_result = True
        self.ptt_result = True
        self.disconnected = False
        FakeRadio.instances.append(self)

    def list_ports(self):
        return list(self.ports)

    def connect(self, port="", baudrate=38400, model=None):
        self.calls.append(("connect", port, baudrate, model))
        return self.connect_ok

    def disconnect(self):
        self.disconnected = True

    def get_frequency(self):
        self.calls.append(("get_frequency",))
        return self.read_result

    def set_frequency(self, hz):
        self.calls.append(("set_frequency", hz))
        return self.set_freq_result

    def set_mode(self, mode):
        self.calls.append(("set_mode", mode))
        return self.set_mode_result

    def set_ptt(self, on):
        self.calls.append(("set_ptt", on))
        return self.ptt_result


@pytest.fixture(autouse=True)
def _reset():
    from desktop import radio_cat_dialog as rcd
    FakeRadio.instances.clear()
    rcd._LAST_CHOICES.update(port="", model="auto", baud="38400", civ="", ptt="cat")
    yield
    rcd._LAST_CHOICES.update(port="", model="auto", baud="38400", civ="", ptt="cat")


def _dialog() -> RadioCatDialog:
    return RadioCatDialog(radio_factory=FakeRadio)


def test_ports_models_and_controls_initial_state():
    dlg = _dialog()
    assert dlg.port_combo.count() == 2
    assert dlg.model_combo.findData("g106c") >= 0
    assert dlg.ptt_combo.findData("rts") >= 0
    assert dlg.connect_btn.text() == "连接"
    assert not dlg.set_freq_btn.isEnabled()
    assert not dlg.read_freq_btn.isEnabled()
    assert not dlg.set_mode_btn.isEnabled()
    assert not dlg.ptt_btn.isEnabled()
    dlg.close()


def test_empty_port_and_invalid_civ_show_next_step():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("")
    dlg._on_connect()
    assert "未选择串口" in dlg.status_label.text()
    assert "下一步" in dlg.status_label.text()

    dlg.port_combo.setCurrentText("COM9")
    dlg.civ_edit.setText("zz")
    dlg._on_connect()
    assert "CI-V 地址无效" in dlg.status_label.text()
    dlg.close()


def test_connect_failure_is_honest_and_releases_port():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM9")
    dlg.model_combo.setCurrentIndex(dlg.model_combo.findData("g106c"))
    orig = FakeRadio.connect
    FakeRadio.connect = lambda self, **kw: False
    try:
        dlg._on_connect()
    finally:
        FakeRadio.connect = orig
    radio = FakeRadio.instances[-1]
    assert radio.disconnected is True
    text = dlg.status_label.text()
    assert "连接失败" in text and "下一步" in text, text
    assert "0x88" in text and "未真机验证" in text
    assert dlg.connect_btn.text() == "连接"
    assert not dlg.set_freq_btn.isEnabled()
    dlg.close()


def test_connect_success_reads_freq_and_controls_radio():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM9")
    dlg.model_combo.setCurrentIndex(dlg.model_combo.findData("g106c"))
    dlg.civ_edit.setText("0x88")
    dlg.ptt_combo.setCurrentIndex(dlg.ptt_combo.findData("rts"))
    dlg.baud_combo.setCurrentText("19200")
    dlg._on_connect()
    radio = FakeRadio.instances[-1]
    assert radio.init["model"] == "g106c"
    assert radio.init["civ_addr"] == 0x88
    assert radio.init["ptt_method"] == "rts"
    assert radio.init["baudrate"] == 19200
    assert "已连接" in dlg.status_label.text()
    assert dlg.freq_spin.value() == pytest.approx(14.074)
    assert dlg.connect_btn.text() == "断开"
    assert dlg.set_freq_btn.isEnabled()

    dlg.freq_spin.setValue(14.2)
    dlg._on_set_frequency()
    assert ("set_frequency", 14200000) in radio.calls
    assert "已设置频率" in dlg.status_label.text()

    dlg.mode_combo.setCurrentText("CW")
    dlg._on_set_mode()
    assert ("set_mode", "CW") in radio.calls
    assert "已请求模式 CW" in dlg.status_label.text()

    dlg._on_toggle_ptt()
    assert ("set_ptt", True) in radio.calls
    assert "PTT 开" in dlg.status_label.text()
    dlg._on_toggle_ptt()
    assert ("set_ptt", False) in radio.calls
    assert "已停止发射" in dlg.status_label.text()

    dlg._on_connect()  # 断开
    assert radio.disconnected is True
    assert dlg.connect_btn.text() == "连接"
    assert "已断开" in dlg.status_label.text()
    dlg.close()


def test_failures_explain_next_step():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM9")
    dlg._on_connect()
    radio = FakeRadio.instances[-1]
    radio.read_result = None
    dlg._on_read_frequency()
    assert "读取频率失败" in dlg.status_label.text()
    assert "下一步" in dlg.status_label.text()

    radio.set_freq_result = False
    dlg._on_set_frequency()
    assert "设置频率失败" in dlg.status_label.text()
    assert "下一步" in dlg.status_label.text()

    radio.set_mode_result = False
    dlg._on_set_mode()
    assert "设置模式" in dlg.status_label.text()
    assert "下一步" in dlg.status_label.text()

    radio.ptt_result = False
    dlg._on_toggle_ptt()
    assert "PTT 失败" in dlg.status_label.text()
    assert "PTT 开" not in dlg.status_label.text()
    assert dlg.ptt_btn.text() == "发射（PTT 开）"
    dlg.close()


def test_close_with_active_ptt_releases():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM9")
    dlg._on_connect()
    radio = FakeRadio.instances[-1]
    dlg._on_toggle_ptt()
    dlg.close()
    assert ("set_ptt", False) in radio.calls
    assert radio.disconnected is True


def test_audio_record_button_opens_dialog_and_updates_status(monkeypatch):
    import desktop.audio_record_dialog as ard

    opened = []
    monkeypatch.setattr(
        ard, "open_audio_record_dialog",
        lambda parent=None: opened.append(parent) or "dialog")
    dlg = _dialog()
    before = dlg.status_label.text()
    dlg.audio_btn.click()
    assert opened == [dlg]
    assert dlg.status_label.text() != before
    assert "声卡输入录音" in dlg.status_label.text()
    dlg.close()


def test_rigctl_button_opens_dialog_and_updates_status(monkeypatch):
    import desktop.rigctl_dialog as rd

    opened = []
    monkeypatch.setattr(
        rd, "open_rigctl_dialog",
        lambda parent=None: opened.append(parent) or "dialog")
    dlg = _dialog()
    before = dlg.status_label.text()
    dlg.rigctl_btn.click()
    assert opened == [dlg]
    assert dlg.status_label.text() != before
    assert "rigctld" in dlg.status_label.text()
    dlg.close()


def test_choices_remembered_between_dialogs():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM7")
    dlg.model_combo.setCurrentIndex(dlg.model_combo.findData("g106c"))
    dlg.baud_combo.setCurrentText("19200")
    dlg.civ_edit.setText("0x88")
    dlg.ptt_combo.setCurrentIndex(dlg.ptt_combo.findData("rts"))
    dlg.close()
    dlg2 = _dialog()
    assert dlg2.port_combo.currentText() == "COM7"
    assert dlg2.model_combo.currentData() == "g106c"
    assert dlg2.baud_combo.currentText() == "19200"
    assert dlg2.civ_edit.text() == "0x88"
    assert dlg2.ptt_combo.currentData() == "rts"
    dlg2.close()


def test_reject_esc_releases_ptt_and_disconnects():
    dlg = _dialog()
    dlg.port_combo.setCurrentText("COM9")
    dlg._on_connect()
    radio = FakeRadio.instances[-1]
    dlg._on_toggle_ptt()
    dlg.reject()  # 模拟 Esc 取消
    assert ("set_ptt", False) in radio.calls
    assert radio.disconnected is True
    assert dlg.connect_btn.text() == "连接"


def test_open_helper_attaches_to_parent():
    parent = QWidget()
    dlg = open_radio_cat_dialog(parent)
    try:
        assert parent._radio_cat_dialog is dlg
        assert dlg.isVisible() or not dlg.isHidden()
    finally:
        dlg.close()
        parent.close()
