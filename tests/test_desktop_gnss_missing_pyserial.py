# SPDX-License-Identifier: MIT
"""缺 pyserial 时 GNSS 自动重试必须停止并明说原因，不再无限重连。"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import desktop.main_window as mw  # noqa: E402
from mbdsdr_ai.gnss_monitor import RealGNSSMonitor  # noqa: E402


class _Bar:
    def __init__(self):
        self.messages: list[tuple[str, int]] = []

    def showMessage(self, msg, timeout=0):
        self.messages.append((msg, timeout))


class _Timer:
    def __init__(self):
        self.started = None

    def start(self, ms):
        self.started = ms


class _W:
    def __init__(self, available: bool):
        self._gnss = SimpleNamespace(
            reader_available=available, started=False, port=None, baudrate=None)
        self._gnss_auto_disabled = False
        self._gnss_auto_generation = 1
        self._gnss_auto_tries = 0
        self._gnss_auto_thread = None
        self._gnss_retry_timer = _Timer()
        self._bar = _Bar()

    def statusBar(self):
        return self._bar


def test_reader_available_property_reflects_missing_reader():
    m = RealGNSSMonitor()
    assert m.reader_available is True
    m._reader = None
    assert m.reader_available is False


def test_status_label_explains_missing_pyserial_with_next_step():
    w = _W(available=False)
    label, tip = mw.MainWindow._gnss_reconnect_status(w)
    assert label == "GNSS: 未连接（缺少 pyserial）"
    assert "安装 pyserial" in tip and "手填坐标" in tip


def test_auto_connect_stops_when_reader_unavailable(monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = _W(available=False)
    mw.MainWindow._auto_connect_gnss_async(w)
    assert w._gnss_auto_thread is None
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[0]
    assert "缺少串口组件 pyserial" in msg
    assert "不再反复重试" in msg and "下一步" in msg
    assert timeout == mw.MSG_IMPORTANT


def test_auto_done_failure_does_not_schedule_retry_when_reader_unavailable():
    w = _W(available=False)
    mw.MainWindow._on_gnss_auto_done(w, False, "", 1)
    assert w._gnss_auto_tries == 1
    assert w._gnss_retry_timer.started is None, "缺 pyserial 不得再排程退避重试"

    # 正常有 reader 时仍按退避重试（原行为不变）。
    w2 = _W(available=True)
    mw.MainWindow._on_gnss_auto_done(w2, False, "", 1)
    assert w2._gnss_auto_tries == 1
    assert w2._gnss_retry_timer.started == 1000
