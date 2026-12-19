# SPDX-License-Identifier: MIT
"""桌面接收管线 demod_failed / squelch_state → 状态栏人话提示（含限流/代数/恢复）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import desktop.main_window as mw  # noqa: E402


class _Bar:
    def __init__(self):
        self.messages: list[tuple[str, int]] = []

    def showMessage(self, msg, timeout=0):
        self.messages.append((msg, timeout))


class _FakeWindow:
    def __init__(self):
        self._pipeline = object()
        self._bar = _Bar()
        self._last_demod_failed_notice_at = 0.0

    def statusBar(self):
        return self._bar


def test_pipeline_signals_are_wired_in_main_window_source():
    src = (_ROOT / "desktop" / "main_window.py").read_text(encoding="utf-8")
    assert "pipe.demod_failed.connect" in src
    assert "pipe.squelch_state.connect" in src


def test_demod_failed_shows_human_message_without_exception_class_and_is_throttled():
    w = _FakeWindow()
    mw.MainWindow._on_pipeline_demod_failed(
        w, w._pipeline, "音频处理/写卡失败（NFM）：OSError: device gone")
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[-1]
    assert "音频处理/写卡失败（NFM）" in msg
    assert "下一步" in msg
    assert "OSError" not in msg and "device gone" not in msg
    assert timeout == mw.MSG_IMPORTANT

    # 3 秒内重复失败不刷屏。
    mw.MainWindow._on_pipeline_demod_failed(
        w, w._pipeline, "VFO 处理失败（NFM）：ValueError: bad block")
    assert len(w._bar.messages) == 1

    # 超过限流窗口后再次提示；内部错误同样只显示人话头，不甩异常类名。
    w._last_demod_failed_notice_at -= 5.0
    mw.MainWindow._on_pipeline_demod_failed(
        w, w._pipeline, "解调线程内部错误（NFM）：RuntimeError: boom")
    msg2, _ = w._bar.messages[-1]
    assert "解调线程内部错误（NFM）" in msg2
    assert "RuntimeError" not in msg2 and "boom" not in msg2

    # 旧管线迟到信号不得污染状态栏。
    before = len(w._bar.messages)
    mw.MainWindow._on_pipeline_demod_failed(w, object(), "旧管线失败（AM）：x")
    assert len(w._bar.messages) == before


def test_squelch_failure_is_visible_and_recovery_is_confirmed_once():
    w = _FakeWindow()
    mw.MainWindow._on_pipeline_squelch_state(
        w, w._pipeline, "静噪基线标定失败（音频块不可判）")
    assert len(w._bar.messages) == 1
    msg, timeout = w._bar.messages[-1]
    assert "静噪基线标定失败" in msg and "下一步" in msg
    assert timeout == mw.MSG_IMPORTANT

    # 正常标定中/成功状态不刷状态栏，除非刚从失败恢复。
    mw.MainWindow._on_pipeline_squelch_state(w, w._pipeline, "静噪基线标定中")
    assert len(w._bar.messages) == 1
    mw.MainWindow._on_pipeline_squelch_state(
        w, w._pipeline, "静噪基线已标定（NFM，-60.0 dB）")
    assert len(w._bar.messages) == 2
    rec, timeout2 = w._bar.messages[-1]
    assert "静噪基线已恢复" in rec and timeout2 == mw.MSG_NORMAL

    mw.MainWindow._on_pipeline_squelch_state(
        w, w._pipeline, "静噪基线已标定（NFM，-61.0 dB）")
    assert len(w._bar.messages) == 2  # 恢复提示只发一次

    before = len(w._bar.messages)
    mw.MainWindow._on_pipeline_squelch_state(
        w, object(), "静噪基线标定失败（旧管线）")
    assert len(w._bar.messages) == before
