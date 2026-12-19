# SPDX-License-Identifier: MIT
"""桌面单实例保护：第二个实例拿不到锁要明确退出，释放后可再次取得。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

from desktop.single_instance import (  # noqa: E402
    SingleInstanceGuard,
    acquire_single_instance,
    ensure_single_instance_or_exit,
)

pytestmark = pytest.mark.skipif(
    not (sys.platform.startswith("win") or sys.platform.startswith("linux")
         or sys.platform == "darwin"),
    reason="仅验证 Windows/POSIX 文件锁平台",
)


def test_second_acquire_fails_until_first_releases(tmp_path):
    first = acquire_single_instance(name="mbdsdr-test-a", lock_dir=str(tmp_path))
    assert isinstance(first, SingleInstanceGuard)
    assert (tmp_path / "mbdsdr-test-a.lock").exists()

    second = acquire_single_instance(name="mbdsdr-test-a", lock_dir=str(tmp_path))
    assert second is None, "已有实例持锁时第二个实例不得拿到锁"

    first.release()
    third = acquire_single_instance(name="mbdsdr-test-a", lock_dir=str(tmp_path))
    assert isinstance(third, SingleInstanceGuard)
    third.release()


def test_different_names_do_not_block_each_other(tmp_path):
    a = acquire_single_instance(name="mbdsdr-test-b1", lock_dir=str(tmp_path))
    b = acquire_single_instance(name="mbdsdr-test-b2", lock_dir=str(tmp_path))
    try:
        assert isinstance(a, SingleInstanceGuard)
        assert isinstance(b, SingleInstanceGuard)
    finally:
        a.release()
        b.release()


def test_ensure_or_exit_shows_message_and_exits_when_another_instance_runs(tmp_path):
    held = acquire_single_instance(name="mbdsdr-test-c", lock_dir=str(tmp_path))
    assert isinstance(held, SingleInstanceGuard)
    messages = []
    try:
        with pytest.raises(SystemExit) as excinfo:
            ensure_single_instance_or_exit(
                name="mbdsdr-test-c",
                lock_dir=str(tmp_path),
                message_box=lambda title, text: messages.append((title, text)),
            )
        assert excinfo.value.code == 0
        assert len(messages) == 1
        title, text = messages[0]
        assert title == "MBDSDR 已在运行"
        assert "登录自启动" in text and "SDR / GNSS" in text
    finally:
        held.release()

    # 释放后可以正常持有，不弹提示也不退出。
    guard = ensure_single_instance_or_exit(
        name="mbdsdr-test-c",
        lock_dir=str(tmp_path),
        message_box=lambda *_a: (_ for _ in ()).throw(AssertionError("不应弹提示")),
    )
    assert isinstance(guard, SingleInstanceGuard)
    guard.release()


def test_unwritable_lock_path_fails_open(tmp_path):
    # 把 lock_dir 指向一个普通文件：锁文件打不开时应 fail-open，不拦启动。
    blocked = tmp_path / "not_a_dir"
    blocked.write_text("x", encoding="utf-8")
    guard = acquire_single_instance(name="mbdsdr-test-d", lock_dir=str(blocked))
    assert isinstance(guard, SingleInstanceGuard)
    guard.release()


def test_main_entry_acquires_single_instance_before_qt_startup():
    src = (_ROOT / "desktop" / "main.py").read_text(encoding="utf-8")
    assert "ensure_single_instance_or_exit as _ensure_single_instance" in src
    # 位置必须在 QApplication 构造之前，避免双开时先抢 Qt/设备初始化。
    pos_guard = src.index("_ensure_single_instance(message_box=_show_native_message)")
    pos_qt = src.index("app = QApplication(sys.argv)")
    assert pos_guard < pos_qt
