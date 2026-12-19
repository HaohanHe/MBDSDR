# SPDX-License-Identifier: MIT
"""桌面端去裸异常收尾：失败文案给「下一步」，不再把异常原文直接抛给用户。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

import pytest
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


def test_module_panel_capability_summary_failure_has_next_step(monkeypatch):
    from module_panel import ModulePanel
    import mbdsdr_ai.device_capabilities as caps

    def _boom(_d):
        raise RuntimeError("capability table exploded")

    monkeypatch.setattr(caps, "summarize_device", _boom)
    p = ModulePanel()
    p._show_device_info({"driver": "rtlsdr"})
    text = p.device_info.text()
    assert "下一步" in text, text
    assert "exploded" not in text and "RuntimeError" not in text, text
    p.close()


def test_bookmark_kernel_unavailable_is_humanized(monkeypatch):
    from bookmark_panel import BookmarkPanel
    import bookmark_panel as bp

    monkeypatch.setattr(bp, "_KERNEL_AVAILABLE", False)
    monkeypatch.setattr(bp, "_KERNEL_IMPORT_ERR", "No module named 'mbdsdr_ai.bookmarks'")
    p = BookmarkPanel()
    text = p.status_label.text()
    assert "书签内核不可用" in text, text
    assert "下一步" in text, text
    assert "No module named" not in text, text
    p.close()


def test_satellite_decode_failure_has_next_step():
    from satellite_image_panel import SatelliteImagePanel

    p = SatelliteImagePanel()
    p._on_apt_decode_result({"error": "bad stream"})
    text = p.stats_label.text()
    assert "APT 解码失败" in text and "下一步" in text, text
    p._on_sstv_decode_result({"error": "bad stream"})
    text = p.stats_label.text()
    assert "SSTV 解码失败" in text and "下一步" in text, text
    p.close()


def test_settings_start_failure_permission_is_chinese():
    import errno
    from settings_panel import ServiceSettingsPanel

    text = ServiceSettingsPanel._start_failure_text(
        "Web 服务", OSError(errno.EACCES, "Permission denied"), 8080)
    assert "Permission denied" not in text, text
    assert "无权限绑定该端口" in text and "8080" in text, text


def test_weather_decode_error_dialog_has_next_step(monkeypatch):
    from desktop import weather_panel as wp

    captured = []
    monkeypatch.setattr(
        wp.QMessageBox, "critical",
        lambda _parent, _title, text: captured.append(text))
    p = wp.WeatherPanel()
    p._on_failed("读取失败: 文件不存在")
    assert captured and "下一步" in captured[0], captured
    assert "读取失败" in captured[0], captured
    p.close()
