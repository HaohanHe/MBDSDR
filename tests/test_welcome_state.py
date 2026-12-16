# SPDX-License-Identifier: MIT
"""X7：首启欢迎一次性标记模块的行为测试（不构造 Qt 窗口）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

import welcome_state  # noqa: E402


def test_marker_lives_next_to_settings_file(tmp_path):
    settings_path = str(tmp_path / "desktop_settings.json")
    assert welcome_state.welcome_marker_path(settings_path) == str(
        tmp_path / welcome_state.MARKER_NAME)


def test_done_transitions_and_is_sticky(tmp_path):
    settings_path = str(tmp_path / "cfg" / "desktop_settings.json")
    assert welcome_state.welcome_done(settings_path) is False
    assert welcome_state.mark_welcome_done(settings_path) is True
    assert welcome_state.welcome_done(settings_path) is True
    # 二次写入幂等
    assert welcome_state.mark_welcome_done(settings_path) is True


def test_mark_on_unwritable_path_returns_false_without_raising(tmp_path):
    # 目标路径的父级是一个已存在的文件 → 建目录失败，只能返回 False，不能抛。
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    settings_path = str(blocker / "desktop_settings.json")
    assert welcome_state.welcome_done(settings_path) is False
    assert welcome_state.mark_welcome_done(settings_path) is False
