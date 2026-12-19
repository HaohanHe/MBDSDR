# SPDX-License-Identifier: MIT
"""桌面端单实例保护。

登录自启动（工具菜单「开机自动启动」）与用户手动双击可能同时发生；两个
MBDSDR 进程同时抢占同一个 SDR / GNSS 串口只会互相拆台。这里用操作系统
文件锁（Windows ``msvcrt.locking`` / POSIX ``fcntl.flock``）保证只有一个
实例持锁；进程退出（哪怕崩溃）时锁由内核自动释放，不会留下永久死锁。

拿不到锁的原因只区分「已有实例在运行」（返回 ``None``）；锁文件本身打不开
等环境问题按 fail-open 处理（不让单实例保护反而把应用拦在门外）。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

DEFAULT_NAME = "mbdsdr-desktop"


class SingleInstanceGuard:
    """持有独占文件锁；``release()`` 或进程退出时释放。"""

    def __init__(self, path: Path, handle) -> None:
        self.path = path
        self._handle = handle

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            if sys.platform.startswith("win"):
                import msvcrt

                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                try:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                handle.close()
            except OSError:
                pass


def _lock_path(name: str, lock_dir: Optional[str]) -> Path:
    base = Path(lock_dir) if lock_dir else Path(tempfile.gettempdir())
    return base / f"{name}.lock"


def acquire_single_instance(
    *, name: str = DEFAULT_NAME, lock_dir: Optional[str] = None
) -> Optional[SingleInstanceGuard]:
    """尝试取得单实例锁；已有实例持锁时返回 ``None``。

    锁文件/系统调用出现非「已被占用」的环境异常时 fail-open 返回一个
    空守卫（不持锁也不拦启动）。
    """
    path = _lock_path(name, lock_dir)
    try:
        handle = open(path, "a+b")
    except OSError as exc:  # noqa: BLE001 - fail-open，不拦启动
        print(f"[mbdsdr] 单实例锁文件不可用，跳过保护: {exc}", file=sys.stderr)
        return SingleInstanceGuard(path, None)
    try:
        if sys.platform.startswith("win"):
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                handle.close()
                return None
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                return None
    except Exception as exc:  # noqa: BLE001 - 平台模块缺失等 fail-open
        print(f"[mbdsdr] 单实例锁不可用，跳过保护: {exc}", file=sys.stderr)
        try:
            handle.close()
        except OSError:
            pass
        return SingleInstanceGuard(path, None)
    return SingleInstanceGuard(path, handle)


def ensure_single_instance_or_exit(
    *,
    name: str = DEFAULT_NAME,
    lock_dir: Optional[str] = None,
    message_box: Optional[Callable[[str, str], None]] = None,
) -> SingleInstanceGuard:
    """持有单实例锁；已有实例运行时弹出「已在运行」提示并 ``SystemExit(0)``。"""
    guard = acquire_single_instance(name=name, lock_dir=lock_dir)
    if guard is not None:
        return guard
    title = "MBDSDR 已在运行"
    text = (
        "检测到另一个 MBDSDR 实例正在运行（可能是登录自启动拉起的）。"
        "请切换到已打开的窗口使用，不要重复启动，以免抢占 SDR / GNSS 设备。"
    )
    if message_box is not None:
        try:
            message_box(title, text)
        except Exception:  # noqa: BLE001 - 提示失败也要退出
            pass
    else:
        print(f"{title}: {text}", file=sys.stderr)
    raise SystemExit(0)
