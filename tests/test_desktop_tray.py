# SPDX-License-Identifier: MIT
"""桌面最小化到托盘：空闲缩托盘保常驻、发射/录音/主动退出走原收尾。"""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tray_support as ts  # noqa: E402


class _Win:
    def __init__(self):
        self._tx_session = None
        self._recording = False
        self._tray_quit_requested = False
        self.status = []
        self.hidden = 0

    def hide(self):
        self.hidden += 1

    def statusBar(self):
        return SimpleNamespace(showMessage=lambda msg, timeout=0: self.status.append((msg, timeout)))


class _FakeTray:
    def __init__(self):
        self.hide_calls = 0

    def ensure(self):
        return self

    def hide_to_tray(self):
        self.hide_calls += 1
        return True


def test_should_hide_to_tray_only_when_idle_and_available():
    w = _Win()
    assert ts.should_hide_to_tray(w, tray_available=True) is True
    assert ts.should_hide_to_tray(w, tray_available=False) is False
    w._tx_session = object()
    assert ts.should_hide_to_tray(w, tray_available=True) is False
    w._tx_session = None
    w._recording = True
    assert ts.should_hide_to_tray(w, tray_available=True) is False
    w._recording = False
    w._tray_quit_requested = True
    assert ts.should_hide_to_tray(w, tray_available=True) is False


def test_tx_or_recording_blocks_tray_and_keeps_real_close_path(monkeypatch):
    monkeypatch.setattr(ts, "tray_available", lambda: True)
    w = _Win()
    tray = _FakeTray()
    w._tray_controller = tray
    w._tx_session = object()
    assert ts.maybe_hide_to_tray(w) is False
    assert tray.hide_calls == 0
    w._tx_session = None
    w._recording = True
    assert ts.maybe_hide_to_tray(w) is False
    assert tray.hide_calls == 0


def test_idle_close_hides_to_tray_and_keeps_session(monkeypatch):
    monkeypatch.setattr(ts, "tray_available", lambda: True)
    w = _Win()
    tray = _FakeTray()
    w._tray_controller = tray
    assert ts.maybe_hide_to_tray(w) is True
    assert tray.hide_calls == 1


def test_request_quit_bypasses_tray_and_resets_flag_on_abort():
    w = _Win()
    seen = []

    def _close():
        seen.append(w._tray_quit_requested)

    w.close = _close
    ctrl = ts.TrayController(w)
    ctrl.request_quit()
    assert seen == [True]
    assert w._tray_quit_requested is False


def test_close_event_ignores_before_teardown_when_hiding_to_tray():
    from desktop.main_window import MainWindow

    calls = []

    class _Event:
        ignored = False

        def ignore(self):
            self.ignored = True

    fake = SimpleNamespace(
        _maybe_hide_to_tray_for_close=lambda: calls.append("tray") or True)
    ev = _Event()
    MainWindow.closeEvent(fake, ev)
    assert calls == ["tray"]
    assert ev.ignored is True
