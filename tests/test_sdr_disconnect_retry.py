# SPDX-License-Identifier: MIT
"""桌面 SDR「关闭结果未知」态：周期重试关闭，确认释放后恢复自动重连。"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import pytest  # noqa: E402

import desktop.main_window as mw  # noqa: E402


@pytest.fixture(autouse=True)
def _online(monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)


class _FakeTimer:
    def __init__(self):
        self.active = False
        self.started_ms = None
        self.timeout = SimpleNamespace(connect=lambda _fn: None)

    def isActive(self):
        return self.active

    def setSingleShot(self, _value):
        pass

    def start(self, ms):
        self.active = True
        self.started_ms = ms


class _Bar:
    def __init__(self):
        self.messages: list[tuple[str, int]] = []

    def showMessage(self, msg, timeout=0):
        self.messages.append((msg, timeout))


class _W:
    def __init__(self, pending=None):
        self._sdr_disconnect_unknown = dict(pending or {})
        self._sdr_disconnect_retry_timer = _FakeTimer()
        self._bar = _Bar()
        self.scheduled_reconnect = 0

    def statusBar(self):
        return self._bar

    def _schedule_sdr_reconnect(self):
        self.scheduled_reconnect += 1

    def _schedule_sdr_disconnect_retry(self, delay_ms: int = 5000):
        return mw.MainWindow._schedule_sdr_disconnect_retry(self, delay_ms)

    def _block_for_sdr_disconnect_retry(self):
        return mw.MainWindow._block_for_sdr_disconnect_retry(self)


def test_no_pending_unknown_does_not_schedule_retry():
    w = _W()
    assert mw.MainWindow._block_for_sdr_disconnect_retry(w) is False
    assert w._sdr_disconnect_retry_timer.active is False


def test_pending_unknown_blocks_and_schedules_5s_retry():
    w = _W({1: object()})
    assert mw.MainWindow._block_for_sdr_disconnect_retry(w) is True
    assert w._sdr_disconnect_retry_timer.active is True
    assert w._sdr_disconnect_retry_timer.started_ms == 5000
    # 已排程时不重复启动新计时。
    w._sdr_disconnect_retry_timer.started_ms = 123
    assert mw.MainWindow._block_for_sdr_disconnect_retry(w) is True
    assert w._sdr_disconnect_retry_timer.started_ms == 123


def test_retry_success_releases_and_resumes_auto_reconnect():
    w = _W({1: object()})

    def retry_ok():
        w._sdr_disconnect_unknown.clear()
        return True

    w._retry_sdr_disconnects = retry_ok
    mw.MainWindow._on_sdr_disconnect_retry_timeout(w)
    assert w.scheduled_reconnect == 1
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[0]
    assert "已确认释放" in msg and timeout == mw.MSG_NORMAL


def test_retry_failure_keeps_occupancy_notifies_throttled_and_reschedules():
    w = _W({1: object()})
    w._retry_sdr_disconnects = lambda: False
    # 第一次失败：重要提示 + 继续排程。
    w._sdr_disconnect_retry_timer.active = False
    mw.MainWindow._on_sdr_disconnect_retry_timeout(w)
    assert w.scheduled_reconnect == 0
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[0]
    assert "关闭结果仍未知" in msg and "5 秒后自动重试关闭" in msg
    assert timeout == mw.MSG_IMPORTANT
    assert w._sdr_disconnect_retry_timer.active is True
    assert w._sdr_disconnect_retry_timer.started_ms == 5000

    # 30 秒内再次失败不重复刷状态栏，但仍会排程重试。
    w._sdr_disconnect_retry_timer.active = False
    mw.MainWindow._on_sdr_disconnect_retry_timeout(w)
    assert len(w._bar.messages) == 1
    assert w._sdr_disconnect_retry_timer.active is True


def test_disconnect_backend_failure_schedules_retry_and_keeps_owner():
    w = _W()
    w._sdr_arbitration_lock = threading.Lock()

    class _BadBackend:
        def __init__(self):
            self.calls = 0

        def disconnect(self):
            self.calls += 1
            raise RuntimeError("device busy")

    backend = _BadBackend()
    ok = mw.MainWindow._disconnect_sdr_backend(w, backend, why="测试")
    assert ok is False
    assert w._sdr_disconnect_unknown[id(backend)] is backend
    assert w._sdr_disconnect_retry_timer.active is True
    assert w._sdr_disconnect_retry_timer.started_ms == 5000
