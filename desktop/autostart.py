# SPDX-License-Identifier: MIT
"""登录后自动启动 MBDSDR —— 让 SDR / GNSS 接收机「插上就实时在线」。

只写**当前用户**的启动项，不需要管理员权限，也不改系统级服务：
  * Windows：``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`` 的 ``MBDSDR`` 值；
  * Linux：``~/.config/autostart/mbdsdr.desktop``（XDG Autostart）；
  * macOS：``~/Library/LaunchAgents/com.mbdsdr.desktop.plist``。

对外只有两个入口：:func:`is_enabled` 与 :func:`set_enabled`。失败一律返回
可读的中文原因 + 下一步，不把异常类名甩给用户；测试可用关键字参数注入
平台/家目录/假 winreg，绝不碰真机注册表。
"""
from __future__ import annotations

import os
import plistlib
import sys
from pathlib import Path
from typing import Any, Optional, Tuple

APP_ID = "MBDSDR"
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LINUX_AUTOSTART_REL = (".config", "autostart", "mbdsdr.desktop")
MAC_LAUNCH_AGENT_REL = ("Library", "LaunchAgents", "com.mbdsdr.desktop.plist")
MAC_LABEL = "com.mbdsdr.desktop"


def launch_command() -> list[str]:
    """返回登录自启时应执行的命令行（与当前运行方式一致）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    exe = sys.executable or "python"
    if sys.platform.startswith("win"):
        # 登录自启不该弹黑框：同目录有 pythonw.exe 就用它。
        cand = Path(exe).with_name("pythonw.exe")
        if cand.exists():
            exe = str(cand)
    script = Path(__file__).resolve().parent / "run_gui.pyw"
    return [exe, str(script)]


def _resolve_platform(platform: Optional[str]) -> str:
    if platform is not None:
        return platform
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return "unsupported"


def _home(home: Optional[str]) -> Path:
    if home:
        return Path(home)
    return Path.home()


def _exec_quote(arg: str) -> str:
    """按 freedesktop Desktop Entry 规则给 Exec 参数加引号。"""
    if arg and not any(ch in arg for ch in ' \t\n"\'\\><~|&;$*?#()`'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _linux_path(home: Optional[str]) -> Path:
    return _home(home).joinpath(*LINUX_AUTOSTART_REL)


def _mac_path(home: Optional[str]) -> Path:
    return _home(home).joinpath(*MAC_LAUNCH_AGENT_REL)


def _winreg_default():
    if not sys.platform.startswith("win"):
        return None
    try:
        import winreg  # type: ignore

        return winreg
    except ImportError:
        return None


def _win_query(winreg: Any) -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0,
                            winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, APP_ID)
        return str(value or "")
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def _win_set(winreg: Any, command: str) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, APP_ID, 0, winreg.REG_SZ, command)


def _win_delete(winreg: Any) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_ID)
    except FileNotFoundError:
        return


def _reason(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "权限不足"
    if isinstance(exc, FileNotFoundError):
        return "目标目录不存在"
    if isinstance(exc, OSError):
        return "写入启动项失败"
    return "未知错误"


def is_enabled(*, platform: Optional[str] = None, home: Optional[str] = None,
               winreg_mod: Any = None) -> bool:
    """当前用户是否已登记 MBDSDR 登录自启。任何读失败都按「未开启」处理。"""
    plat = _resolve_platform(platform)
    try:
        if plat == "win":
            wr = winreg_mod if winreg_mod is not None else _winreg_default()
            if wr is None:
                return False
            return bool(_win_query(wr).strip())
        if plat == "linux":
            return _linux_path(home).is_file()
        if plat == "darwin":
            return _mac_path(home).is_file()
    except Exception:  # noqa: BLE001 - 只读查询失败时保守返回 False
        return False
    return False


def set_enabled(enabled: bool, *, platform: Optional[str] = None,
                home: Optional[str] = None,
                winreg_mod: Any = None) -> Tuple[bool, str]:
    """开启/关闭登录自启，返回 ``(ok, 中文反馈)``。

    成功文案说明「下一次登录」才生效；失败文案带下一步，不假报成功。
    """
    plat = _resolve_platform(platform)
    if plat == "unsupported":
        return (False, "当前系统不支持自动登记登录启动项。下一步：手动把 MBDSDR 启动脚本加入系统的自启动列表。")
    try:
        if plat == "win":
            wr = winreg_mod if winreg_mod is not None else _winreg_default()
            if wr is None:
                return (False, "当前系统无法访问用户启动项。下一步：手动把 MBDSDR 快捷方式放进系统启动文件夹。")
            if enabled:
                cmd = launch_command()
                _win_set(wr, " ".join(f'"{a}"' if " " in a else a for a in cmd))
                return (True, "已开启开机自动启动：下次登录 Windows 会自动打开 MBDSDR，让 SDR 与 GNSS 接收机保持在线。")
            _win_delete(wr)
            return (True, "已关闭开机自动启动：下次登录 Windows 不再自动打开 MBDSDR。")
        if plat == "linux":
            path = _linux_path(home)
            if enabled:
                path.parent.mkdir(parents=True, exist_ok=True)
                exec_line = " ".join(_exec_quote(a) for a in launch_command())
                path.write_text(
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    f"Name={APP_ID}\n"
                    "Comment=MBDSDR 桌面观测站（SDR + GNSS 实时在线）\n"
                    f"Exec={exec_line}\n"
                    "Terminal=false\n"
                    "X-GNOME-Autostart-enabled=true\n",
                    encoding="utf-8",
                )
                return (True, "已开启开机自动启动：下次登录桌面会自动打开 MBDSDR，让 SDR 与 GNSS 接收机保持在线。")
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return (True, "已关闭开机自动启动：下次登录桌面不再自动打开 MBDSDR。")
        if plat == "darwin":
            path = _mac_path(home)
            if enabled:
                path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "Label": MAC_LABEL,
                    "ProgramArguments": launch_command(),
                    "RunAtLoad": True,
                    "KeepAlive": False,
                }
                with open(path, "wb") as fh:
                    plistlib.dump(payload, fh)
                return (True, "已开启开机自动启动：下次登录 macOS 会自动打开 MBDSDR，让 SDR 与 GNSS 接收机保持在线。")
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return (True, "已关闭开机自动启动：下次登录 macOS 不再自动打开 MBDSDR。")
    except Exception as exc:  # noqa: BLE001 - 统一人话 + 下一步
        action = "开启" if enabled else "关闭"
        if isinstance(exc, OSError):
            return (False, f"开机自动启动{action}失败：{_reason(exc)}。下一步：检查当前用户启动项目录/注册表是否可写后重试。")
        return (False, f"开机自动启动{action}失败。下一步：检查当前用户启动项是否被安全软件拦截后重试。")
    return (False, "当前系统不支持自动登记登录启动项。下一步：手动把 MBDSDR 启动脚本加入系统的自启动列表。")
