# SPDX-License-Identifier: MIT
"""桌面端「首启欢迎」的一次性标记与触发（X7）。

设计取舍：
  * 不新增设置项（config_schema 的 settings-inventory / coverage / source-symbol
    守卫链太长），改为在 desktop_settings.json 同目录放一个 ``welcome_seen``
    标记文件——路径派生自 ``settings.default_config_path()``，因此测试的
    ``isolated_profile``（重定向 HOME/APPDATA）自动隔离，不污染真实用户配置。
  * 首启在非 offscreen/minimal 平台且未读过时，等主窗首帧后 600ms 打开既有
    帮助面板的「三步上手」页（非模态、不挡操作）；对话框关闭（含 Esc / X /
    「关闭」按钮，QDialog 均经 finished 信号）即记已读，二次启动不再自动现。
  * 用户随时仍可从「帮助」菜单重看——欢迎只是"先推到你眼前一次"，不是门禁。
"""
from __future__ import annotations

import os
from typing import Optional

MARKER_NAME = "welcome_seen"
_OPEN_DELAY_MS = 600


def welcome_marker_path(settings_path: Optional[str] = None) -> str:
    """标记文件路径：与 desktop_settings.json 同目录。"""
    if not settings_path:
        from settings import default_config_path
        settings_path = default_config_path()
    return os.path.join(os.path.dirname(settings_path), MARKER_NAME)


def welcome_done(settings_path: Optional[str] = None) -> bool:
    try:
        return os.path.exists(welcome_marker_path(settings_path))
    except OSError:
        return False


def mark_welcome_done(settings_path: Optional[str] = None) -> bool:
    """写入已读标记；失败只返回 False，绝不因权限/磁盘问题打断启动或关闭。"""
    try:
        path = welcome_marker_path(settings_path)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("seen\n")
        return True
    except OSError:
        return False


def maybe_show_first_run_welcome(window, app=None) -> bool:
    """主窗 show() 之后调用一次。返回是否真的排程了欢迎面板。

    offscreen / minimal 平台（自动化测试、无头环境）一律不触发；
    已读过不再触发。真正显示前的延迟交给事件循环，避免和启动路径抢首帧。
    """
    try:
        from PySide6.QtWidgets import QApplication
        application = app if app is not None else QApplication.instance()
        if application is None:
            return False
        if str(application.platformName() or "").lower() in ("offscreen", "minimal"):
            return False
        if welcome_done():
            return False
        from PySide6.QtCore import QTimer
        QTimer.singleShot(_OPEN_DELAY_MS, lambda: _open_help_and_mark(window))
        return True
    except Exception:  # noqa: BLE001 - 欢迎失败绝不拦启动
        return False


def _open_help_and_mark(window) -> None:
    try:
        show = getattr(window, "_show_help_panel", None)
        if not callable(show):
            return
        show(0)
        dialog = getattr(window, "_help_dialog", None)
        if dialog is not None:
            dialog.finished.connect(lambda *_args: mark_welcome_done())
    except Exception:  # noqa: BLE001 - 同上，只影响欢迎本身
        return
