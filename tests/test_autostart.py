# SPDX-License-Identifier: MIT
"""开机自动启动：Windows 用户 Run 项 / Linux XDG autostart / macOS LaunchAgent。

全部走注入的假 winreg 与临时家目录，不碰真机注册表或真实启动目录。
"""
from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

from desktop import autostart  # noqa: E402


class _FakeWinReg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values: dict[str, str] = {}
        self.fail_set = None
        self.created_paths: list[str] = []

    class _Ctx:
        def __init__(self, store):
            self._store = store

        def __enter__(self):
            return self._store

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path, reserved, access):
        return self._Ctx(self.values)

    def CreateKeyEx(self, root, path, reserved, access):
        self.created_paths.append(path)
        return self._Ctx(self.values)

    def QueryValueEx(self, store, name):
        if name not in store:
            raise FileNotFoundError(name)
        return store[name], self.REG_SZ

    def SetValueEx(self, store, name, reserved, typ, value):
        if self.fail_set is not None:
            raise self.fail_set
        store[name] = value

    def DeleteValue(self, store, name):
        if name not in store:
            raise FileNotFoundError(name)
        del store[name]


def test_launch_command_uses_gui_entry_and_hides_console_pythonw_when_present():
    cmd = autostart.launch_command()
    assert len(cmd) >= 2
    assert cmd[-1].endswith("run_gui.pyw")
    assert Path(cmd[-1]).is_file()
    if sys.platform.startswith("win"):
        exe = Path(cmd[0])
        if (exe.parent / "pythonw.exe").exists():
            assert exe.name.lower() == "pythonw.exe"


def test_linux_enable_disable_roundtrip(tmp_path):
    home = str(tmp_path)
    assert autostart.is_enabled(platform="linux", home=home) is False
    ok, msg = autostart.set_enabled(True, platform="linux", home=home)
    assert ok is True and "下次登录" in msg
    entry = tmp_path / ".config" / "autostart" / "mbdsdr.desktop"
    assert entry.is_file()
    text = entry.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in text
    assert "Exec=" in text and "run_gui.pyw" in text
    assert "X-GNOME-Autostart-enabled=true" in text
    assert autostart.is_enabled(platform="linux", home=home) is True

    ok2, msg2 = autostart.set_enabled(False, platform="linux", home=home)
    assert ok2 is True and "不再" in msg2
    assert not entry.exists()
    assert autostart.is_enabled(platform="linux", home=home) is False
    # 重复关闭不报错、不假报失败
    ok3, _ = autostart.set_enabled(False, platform="linux", home=home)
    assert ok3 is True


def test_linux_failure_is_honest_with_next_step(tmp_path):
    blocked = tmp_path / "not_a_dir"
    blocked.write_text("x", encoding="utf-8")
    ok, msg = autostart.set_enabled(True, platform="linux", home=str(blocked))
    assert ok is False
    assert "失败" in msg and "下一步" in msg
    assert "NotADirectoryError" not in msg and "FileExistsError" not in msg
    assert autostart.is_enabled(platform="linux", home=str(blocked)) is False


def test_macos_enable_disable_roundtrip(tmp_path):
    home = str(tmp_path)
    ok, msg = autostart.set_enabled(True, platform="darwin", home=home)
    assert ok is True and "下次登录" in msg
    plist_path = tmp_path / "Library" / "LaunchAgents" / "com.mbdsdr.desktop.plist"
    assert plist_path.is_file()
    payload = plistlib.loads(plist_path.read_bytes())
    assert payload["Label"] == autostart.MAC_LABEL
    assert payload["RunAtLoad"] is True
    assert payload["ProgramArguments"][-1].endswith("run_gui.pyw")
    assert autostart.is_enabled(platform="darwin", home=home) is True

    ok2, _ = autostart.set_enabled(False, platform="darwin", home=home)
    assert ok2 is True
    assert not plist_path.exists()
    assert autostart.is_enabled(platform="darwin", home=home) is False


def test_windows_fake_registry_enable_disable_and_failure():
    fake = _FakeWinReg()
    assert autostart.is_enabled(platform="win", winreg_mod=fake) is False
    ok, msg = autostart.set_enabled(True, platform="win", winreg_mod=fake)
    assert ok is True and "下次登录" in msg
    assert autostart.WIN_RUN_KEY in fake.created_paths
    assert "run_gui.pyw" in fake.values[autostart.APP_ID]
    assert autostart.is_enabled(platform="win", winreg_mod=fake) is True

    ok2, _ = autostart.set_enabled(False, platform="win", winreg_mod=fake)
    assert ok2 is True
    assert autostart.APP_ID not in fake.values
    assert autostart.is_enabled(platform="win", winreg_mod=fake) is False

    fake.fail_set = PermissionError("denied")
    ok3, msg3 = autostart.set_enabled(True, platform="win", winreg_mod=fake)
    assert ok3 is False
    assert "权限不足" in msg3 and "下一步" in msg3
    assert "PermissionError" not in msg3
    assert autostart.is_enabled(platform="win", winreg_mod=fake) is False


def test_unsupported_platform_reports_honestly():
    ok, msg = autostart.set_enabled(True, platform="plan9")
    assert ok is False and "下一步" in msg
    assert autostart.is_enabled(platform="plan9") is False


def test_main_window_toggle_reverts_check_on_failure_and_reports(monkeypatch):
    from desktop import autostart as real_autostart

    import desktop.main_window as mw

    MainWindow = mw.MainWindow

    class _Action:
        def __init__(self):
            self.checked = True
            self.blocked = []

        def blockSignals(self, flag):
            self.blocked.append(flag)

        def setChecked(self, value):
            self.checked = value

    class _Bar:
        def __init__(self):
            self.messages = []

        def showMessage(self, msg, timeout=0):
            self.messages.append((msg, timeout))

    class _FakeWindow:
        def __init__(self):
            self._autostart_action = _Action()
            self._bar = _Bar()

        def statusBar(self):
            return self._bar

    warnings = []
    monkeypatch.setattr(mw.QMessageBox, "warning",
                        lambda *a, **k: warnings.append(a))
    monkeypatch.setattr(real_autostart, "set_enabled",
                        lambda on: (False, "开机自动启动开启失败：权限不足。下一步：检查后重试。"))
    w = _FakeWindow()
    MainWindow._on_toggle_autostart(w, True)
    assert w._autostart_action.checked is False  # 勾选被回退，不装成已开启
    assert w._autostart_action.blocked == [True, False]
    assert "下一步" in w._bar.messages[-1][0]
    assert warnings and warnings[0][1] == "开机自动启动"

    monkeypatch.setattr(real_autostart, "set_enabled",
                        lambda on: (True, "已开启开机自动启动：下次登录 Windows 会自动打开 MBDSDR。"))
    w2 = _FakeWindow()
    MainWindow._on_toggle_autostart(w2, True)
    assert w2._autostart_action.checked is True
    assert "已开启" in w2._bar.messages[-1][0]

    monkeypatch.setattr(real_autostart, "is_enabled", lambda: True)
    assert MainWindow._autostart_is_enabled(_FakeWindow()) is True
    monkeypatch.setattr(real_autostart, "is_enabled",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert MainWindow._autostart_is_enabled(_FakeWindow()) is False

def test_tools_menu_syncs_autostart_check_without_firing_toggle(monkeypatch):
    import desktop.main_window as mw

    from desktop import autostart as real_autostart

    class _Action:
        def __init__(self, checked):
            self.checked = checked
            self.blocked = []
            self.set_calls = 0

        def isChecked(self):
            return self.checked

        def blockSignals(self, flag):
            self.blocked.append(flag)

        def setChecked(self, value):
            self.checked = value
            self.set_calls += 1

    class _W:
        def __init__(self, checked):
            self._autostart_action = _Action(checked)

        def _autostart_is_enabled(self):
            return mw.MainWindow._autostart_is_enabled(self)

    # 外部状态：登记已开启，但菜单里仍是旧勾选 → 静默改为勾上，不触发 toggled。
    monkeypatch.setattr(real_autostart, "is_enabled", lambda: True)
    w = _W(False)
    mw.MainWindow._sync_autostart_action(w)
    assert w._autostart_action.checked is True
    assert w._autostart_action.set_calls == 1
    assert w._autostart_action.blocked == [True, False]

    # 状态已经一致：不重复 setChecked。
    mw.MainWindow._sync_autostart_action(w)
    assert w._autostart_action.set_calls == 1

    # 外部被关掉：菜单取消勾选。
    monkeypatch.setattr(real_autostart, "is_enabled", lambda: False)
    w2 = _W(True)
    mw.MainWindow._sync_autostart_action(w2)
    assert w2._autostart_action.checked is False
    assert w2._autostart_action.blocked == [True, False]

    # 没有菜单动作时安全返回（构造早/测试替身）。
    class _Bare:
        pass
    mw.MainWindow._sync_autostart_action(_Bare())

