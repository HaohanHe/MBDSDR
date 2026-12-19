# SPDX-License-Identifier: MIT
"""桌面收听健康：声卡流中途停止（拔耳机/驱动停流）须如实提示并切回静音解调。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import desktop.main_window as mw  # noqa: E402
from mbdsdr_ai.audio_out import AudioPlayer  # noqa: E402


def test_audio_player_is_playing_reflects_stream_active_flag():
    p = AudioPlayer(sample_rate=48000)
    p.available = True

    class _Stream:
        active = True

    stream = _Stream()
    p._stream = stream
    assert p.is_playing is True
    stream.active = False  # 设备被拔/驱动停流：PortAudio 把流置为非 active
    assert p.is_playing is False
    # 旧测试用无 active 属性的哑对象：保持「非 None 即播放」兼容语义。
    p._stream = object()
    assert p.is_playing is True
    p._stream = None
    assert p.is_playing is False


class _Bar:
    def __init__(self):
        self.messages: list[tuple[str, int]] = []

    def showMessage(self, msg, timeout=0):
        self.messages.append((msg, timeout))


class _Player:
    def __init__(self, available=True, playing=False, with_is_playing=True):
        self.available = available
        self.stopped = 0
        if with_is_playing:
            self.is_playing = playing

    def stop(self):
        self.stopped += 1


class _W:
    def __init__(self, player, state="listen"):
        self._audio_player = player
        self._listen_state = state
        self.applied: list[str] = []
        self._bar = _Bar()

    def _apply_listen_state(self, state):
        self.applied.append(state)
        self._listen_state = state

    def statusBar(self):
        return self._bar


def test_dead_stream_notifies_and_switches_to_muted_once():
    p = _Player(available=True, playing=False)
    w = _W(p)
    mw.MainWindow._check_audio_stream_health(w)
    assert p.stopped == 1
    assert w.applied == ["muted"]
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[-1]
    assert "音频输出已中断" in msg and "下一步" in msg
    assert timeout == mw.MSG_IMPORTANT

    # 再次 tick 不重复提示。
    w._listen_state = "listen"
    mw.MainWindow._check_audio_stream_health(w)
    assert len(w._bar.messages) == 1
    assert p.stopped == 1


def test_healthy_stream_clears_dead_flag_and_idle_is_untouched():
    p = _Player(available=True, playing=True)
    w = _W(p)
    w._audio_stream_dead = True
    mw.MainWindow._check_audio_stream_health(w)
    assert w._audio_stream_dead is False
    assert w._bar.messages == []
    assert p.stopped == 0

    p2 = _Player(available=True, playing=False)
    w2 = _W(p2, state="idle")
    mw.MainWindow._check_audio_stream_health(w2)
    assert p2.stopped == 0 and w2._bar.messages == []


def test_player_without_is_playing_keeps_legacy_behavior():
    p = _Player(available=True, playing=False, with_is_playing=False)
    w = _W(p)
    mw.MainWindow._check_audio_stream_health(w)
    assert p.stopped == 0 and w._bar.messages == []


def test_health_tick_invokes_audio_health_check():
    src = (_ROOT / "desktop" / "main_window.py").read_text(encoding="utf-8")
    assert "self._check_audio_stream_health(); backend = self._active_sdr_backend" in src

def test_audio_output_switch_failure_is_reported_not_swallowed():
    class _FailSwitchPlayer:
        def __init__(self):
            self.preferred_device = None
            self._stream = object()  # 已播放态会触发 stop/start 热切换
            self.stop_calls = 0

        def stop(self):
            self.stop_calls += 1
            raise RuntimeError("device busy")

        def start(self):
            raise AssertionError("stop 抛错后不应继续 start")

    w = _W(_FailSwitchPlayer())
    mw.MainWindow._on_audio_output_changed(w, 7)
    assert w._audio_player.stop_calls == 1
    assert w._audio_output_device == 7
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[0]
    assert "切换音频输出失败" in msg and "下一步" not in msg
    assert "详情见日志" in msg
    assert timeout == mw.MSG_IMPORTANT

