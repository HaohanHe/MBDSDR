# SPDX-License-Identifier: MIT
"""rigctld 控制对话框：连接/失败人话、读设频率/模式/PTT、断开与关窗释放。"""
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

from desktop.rigctl_dialog import RigCtlDialog, open_rigctl_dialog  # noqa: E402
from mbdsdr_ai.rigctl import RigCtlError  # noqa: E402


class FakeClient:
    instances: list["FakeClient"] = []

    def __init__(self, host="127.0.0.1", port=4532, **kw):
        self.host = host
        self.port = port
        self.calls: list[tuple] = []
        self.connect_error = None
        self.freq = 14074000
        self.mode = "CW"
        self.passband = 500
        self.mode_error = None
        self.ptt_state = False
        self.ptt_read_error = None
        self.set_freq_error = None
        self.set_mode_error = None
        self.ptt_error = None
        self.closed = False
        FakeClient.instances.append(self)

    def connect(self):
        self.calls.append(("connect",))
        if self.connect_error:
            raise self.connect_error

    def close(self):
        self.closed = True

    def get_frequency(self):
        self.calls.append(("get_frequency",))
        return self.freq

    def get_mode(self):
        self.calls.append(("get_mode",))
        if self.mode_error:
            raise self.mode_error
        return self.mode, self.passband

    def set_frequency(self, hz):
        self.calls.append(("set_frequency", hz))
        if self.set_freq_error:
            raise self.set_freq_error

    def set_mode(self, mode, passband=0):
        self.calls.append(("set_mode", mode, passband))
        if self.set_mode_error:
            raise self.set_mode_error

    def get_ptt(self):
        self.calls.append(("get_ptt",))
        if self.ptt_read_error:
            raise self.ptt_read_error
        return self.ptt_state

    def set_ptt(self, on):
        self.calls.append(("set_ptt", on))
        if self.ptt_error:
            raise self.ptt_error


@pytest.fixture(autouse=True)
def _reset():
    from desktop import rigctl_dialog as rd
    FakeClient.instances.clear()
    rd._LAST_ENDPOINT.update(host="127.0.0.1", port=4532)
    yield
    rd._LAST_ENDPOINT.update(host="127.0.0.1", port=4532)


def _dialog() -> RigCtlDialog:
    return RigCtlDialog(client_factory=FakeClient)


def test_initial_state_disables_controls_with_reason_tooltips():
    dlg = _dialog()
    assert dlg.connect_btn.text() == "连接"
    assert not dlg.read_freq_btn.isEnabled()
    assert not dlg.set_freq_btn.isEnabled()
    assert not dlg.read_mode_btn.isEnabled()
    assert not dlg.set_mode_btn.isEnabled()
    assert not dlg.read_ptt_btn.isEnabled()
    assert not dlg.ptt_btn.isEnabled()
    assert dlg.read_freq_btn.toolTip()
    dlg.close()


def test_connect_failure_is_honest_with_next_step():
    orig = FakeClient.connect

    def fail(self):
        raise RigCtlError(
            "连接 rigctld 127.0.0.1:4532 失败。下一步：确认已启动 rigctld 后重试。")

    FakeClient.connect = fail
    try:
        dlg = _dialog()
        dlg.connect_btn.click()
    finally:
        FakeClient.connect = orig
    text = dlg.status_label.text()
    assert "连接失败" in text and "下一步" in text, text
    assert FakeClient.instances[-1].closed is True
    assert dlg.connect_btn.text() == "连接"
    dlg.close()


def test_connect_and_operations():
    dlg = _dialog()
    dlg.host_edit.setText("192.168.1.9")
    dlg.port_spin.setValue(4533)
    dlg.connect_btn.click()
    c = FakeClient.instances[-1]
    assert (c.host, c.port) == ("192.168.1.9", 4533)
    assert "已连接" in dlg.status_label.text()
    assert dlg.freq_spin.value() == pytest.approx(14.074)
    assert dlg.connect_btn.text() == "断开"

    dlg.freq_spin.setValue(14.2)
    dlg.set_freq_btn.click()
    assert ("set_frequency", 14200000) in c.calls
    assert "已设置频率" in dlg.status_label.text()

    dlg.mode_combo.setCurrentText("LSB")
    dlg.read_mode_btn.click()
    assert ("get_mode",) in c.calls
    assert dlg.mode_combo.currentText() == "CW"  # 回填电台当前模式
    assert "当前模式 CW" in dlg.status_label.text()

    dlg.mode_combo.setCurrentText("CW")
    dlg.set_mode_btn.click()
    assert ("set_mode", "CW", 0) in c.calls
    assert "已请求模式 CW" in dlg.status_label.text()

    c.ptt_state = True
    dlg.read_ptt_btn.click()
    assert ("get_ptt",) in c.calls
    assert dlg.ptt_btn.text().startswith("停止发射")
    assert "当前 PTT：发射" in dlg.status_label.text()
    dlg.ptt_btn.click()  # 从读取到的发射态切回接收
    assert ("set_ptt", False) in c.calls

    dlg.ptt_btn.click()
    assert ("set_ptt", True) in c.calls
    assert "PTT 开" in dlg.status_label.text()
    dlg.ptt_btn.click()
    assert ("set_ptt", False) in c.calls
    assert "已停止发射" in dlg.status_label.text()

    dlg.connect_btn.click()  # 断开
    assert c.closed is True
    assert dlg.connect_btn.text() == "连接"
    dlg.close()


def test_errors_and_close_release_ptt():
    dlg = _dialog()
    dlg.connect_btn.click()
    c = FakeClient.instances[-1]
    c.set_freq_error = RigCtlError("rigctld 拒绝设置频率（RPRT -1）。下一步：换频点重试。")
    dlg.set_freq_btn.click()
    assert "设置频率失败" in dlg.status_label.text()
    assert "RPRT -1" in dlg.status_label.text()
    c.set_mode_error = RuntimeError("boom internals")
    dlg.set_mode_btn.click()
    text = dlg.status_label.text()
    assert "设置模式失败" in text and "下一步" in text
    assert "boom internals" not in text
    c.ptt_error = RigCtlError("rigctld 拒绝 PTT。下一步：确认电台允许发射。")
    dlg.ptt_btn.click()
    assert dlg.ptt_btn.text() == "发射（PTT 开）"
    assert "PTT 失败" in dlg.status_label.text()

    c.ptt_error = None
    dlg.ptt_btn.click()  # on
    dlg.close()
    assert ("set_ptt", False) in c.calls
    assert c.closed is True


def test_host_and_port_remembered_between_dialogs():
    dlg = _dialog()
    dlg.host_edit.setText("10.0.0.5")
    dlg.port_spin.setValue(4539)
    dlg.close()
    dlg2 = _dialog()
    assert dlg2.host_edit.text() == "10.0.0.5"
    assert dlg2.port_spin.value() == 4539
    dlg2.close()


def test_reject_esc_releases_ptt_and_disconnects():
    dlg = _dialog()
    dlg.connect_btn.click()
    c = FakeClient.instances[-1]
    dlg.ptt_btn.click()  # on
    dlg.reject()  # 模拟 Esc 取消
    assert ("set_ptt", False) in c.calls
    assert c.closed is True
    assert dlg.connect_btn.text() == "连接"


def test_open_helper_attaches_to_parent():
    parent = QWidget()
    dlg = open_rigctl_dialog(parent)
    try:
        assert parent._rigctl_dialog is dlg
        assert dlg.windowTitle() == "Hamlib rigctld 控制"
    finally:
        dlg.close()
        parent.close()
