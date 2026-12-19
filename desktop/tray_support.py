# SPDX-License-Identifier: MIT
"""桌面最小化到系统托盘：关闭窗口不结束 SDR/GNSS 常驻会话。

行为边界（诚实、不偷偷断波、不挡退出）：

* 仅当系统托盘可用、当前没有 TX 发射/正在录音，且本次关闭不是用户从菜单
  或托盘主动选「退出」时，才把窗口隐藏到托盘并保持 SDR/GNSS/网关继续运行；
* 托盘可用性/创建失败一律回退到既有 closeEvent 收尾路径（不吞异常、
  不假装已最小化）；
* 托盘菜单提供「显示主窗口」「退出 MBDSDR」；退出走完整 closeEvent 收尾；
* 发射中/录音中关窗仍按既有确认框处理，绝不在后台静默继续发射/录一半。
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

TRAY_TOOLTIP = "MBDSDR · SDR/GNSS 保持在线"
HIDE_STATUS_TEXT = (
    "已最小化到托盘：SDR/GNSS 保持在线；右键托盘图标选择「退出 MBDSDR」可真正退出"
)


def close_blocks_tray(window) -> bool:
    """发射/录音进行中关窗必须先确认，不能直接缩到托盘。"""
    return (
        getattr(window, "_tx_session", None) is not None
        or bool(getattr(window, "_recording", False))
    )


def should_hide_to_tray(window, *, tray_available: bool) -> bool:
    if not tray_available:
        return False
    if bool(getattr(window, "_tray_quit_requested", False)):
        return False
    if close_blocks_tray(window):
        return False
    return True


def tray_available() -> bool:
    try:
        from PySide6.QtWidgets import QSystemTrayIcon
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception:
        return False


class TrayController:
    """持有 QSystemTrayIcon 与菜单；可在测试中用假对象替换 ensure_tray。"""

    def __init__(self, window):
        self.window = window
        self._tray = None
        self._menu = None

    def ensure(self):
        if self._tray is not None:
            return self._tray
        from PySide6.QtWidgets import QMenu, QSystemTrayIcon

        window = self.window
        tray = QSystemTrayIcon(window.windowIcon(), window)
        tray.setToolTip(TRAY_TOOLTIP)
        menu = QMenu(window)
        show_action = menu.addAction("显示主窗口")
        show_action.triggered.connect(self.show_window)
        quit_action = menu.addAction("退出 MBDSDR")
        quit_action.triggered.connect(self.request_quit)
        tray.setContextMenu(menu)
        try:
            tray.activated.connect(self._on_activated)
        except Exception:
            pass
        tray.show()
        self._tray = tray
        self._menu = menu
        return tray

    def show_window(self) -> None:
        try:
            self.window.showNormal()
            self.window.raise_()
            self.window.activateWindow()
        except Exception as exc:  # noqa: BLE001 - 恢复窗口失败不影响常驻
            logger.warning("从托盘恢复主窗口失败: %s", exc)

    def _on_activated(self, reason) -> None:
        try:
            from PySide6.QtWidgets import QSystemTrayIcon
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                self.show_window()
        except Exception:
            pass

    def hide_to_tray(self) -> bool:
        try:
            self.window.hide()
        except Exception as exc:  # noqa: BLE001 - 隐藏失败必须回退真实关闭
            logger.warning("隐藏主窗口到托盘失败: %s", exc)
            return False
        try:
            self.window.statusBar().showMessage(HIDE_STATUS_TEXT, 8000)
        except Exception:
            pass
        return True

    def request_quit(self) -> None:
        self.window._tray_quit_requested = True
        try:
            self.window.close()
        finally:
            # 如果关闭被发射/录音确认框取消，复位标记，下次 X 仍可缩托盘。
            self.window._tray_quit_requested = False


def ensure_tray(window):
    controller = getattr(window, "_tray_controller", None)
    if controller is None:
        try:
            controller = TrayController(window)
            setattr(window, "_tray_controller", controller)
        except Exception as exc:  # noqa: BLE001 - 托盘不可用按无托盘处理
            logger.warning("创建系统托盘支持失败: %s", exc)
            return None
    try:
        controller.ensure()
    except Exception as exc:  # noqa: BLE001 - 不因托盘异常卡住关闭
        logger.warning("初始化系统托盘失败: %s", exc)
        return None
    return controller


def maybe_hide_to_tray(window) -> bool:
    if not should_hide_to_tray(window, tray_available=tray_available()):
        return False
    controller = ensure_tray(window)
    if controller is None:
        return False
    return bool(controller.hide_to_tray())
