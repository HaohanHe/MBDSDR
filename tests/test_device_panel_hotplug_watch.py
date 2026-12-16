# SPDX-License-Identifier: MIT
"""设备常驻在线：自动恢复策略开启期间，设备面板隐藏也继续热插拔轮询。

默认口径不变（面板不可见即停表，没开启的功能不在后台烧 CPU）；只有主窗在
自动重连启用 / 用户手动连接时调 ``set_hotplug_watch(True)``，用户断开或
策略关闭时关掉。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(isolated_profile):
    yield


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication(sys.argv)


def test_hidden_panel_polls_only_when_watch_enabled():
    app = _app()
    import desktop.device_panel as dp

    panel = dp.DevicePanel()
    try:
        panel._hotplug_timer.stop()
        panel._first_enum_timer.stop()
        assert panel._hotplug_watch_always is False

        # 主窗/面板都从未显示过（测试构造期）：只记住意图不启计时器，不在事件循环里枚举真实 USB
        panel.set_hotplug_watch(True)
        assert panel._hotplug_timer.isActive() is False
        assert panel._hotplug_watch_always is True
        panel.set_hotplug_watch(False)

        panel.show()
        app.processEvents()
        panel._first_enum_timer.stop()
        assert panel._hotplug_timer.isActive(), "面板可见时默认轮询热插拔"

        panel.hide()
        app.processEvents()
        assert panel._hotplug_timer.isActive() is False, "默认口径：隐藏即停表"

        panel.set_hotplug_watch(True)
        assert panel._hotplug_timer.isActive(), "自动恢复期间隐藏也保持轮询"
        panel._hotplug_timer.stop()

        panel.set_hotplug_watch(False)
        assert panel._hotplug_timer.isActive() is False
        assert panel._hotplug_watch_always is False
    finally:
        panel.close()


def test_main_window_toggles_watch_via_inline_calls():
    """主窗在 wanted=True / 用户断开 / 策略重载三处切换热插拔常驻。"""
    src = open(
        os.path.join(_ROOT, "desktop", "main_window.py"), encoding="utf-8"
    ).read()
    assert src.count("set_hotplug_watch(True)") >= 2
    assert "set_hotplug_watch(False)" in src
    assert "set_hotplug_watch(bool(policy.get(\"enabled\"))" in src
