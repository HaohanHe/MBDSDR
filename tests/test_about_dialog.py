# SPDX-License-Identifier: MIT
"""桌面「关于 MBDSDR」对话框：原说明文字保留 + 图标连点 9 下鸣谢彩蛋。"""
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

from desktop.about_dialog import (  # noqa: E402
    AboutDialog, EASTER_EGG_CLICKS, EGG_CREDITS,
)
from desktop import about_dialog as ad  # noqa: E402


def test_about_dialog_keeps_original_copy():
    dlg = AboutDialog()
    text = dlg.body.text()
    assert "MBDSDR - AI 定义无线电" in text
    assert "OpenNGC" in text and "CC BY-SA 4.0" in text
    assert "MCP" in text
    assert "呼号" in text
    assert "版本 v" in text
    assert dlg.logo.pixmap() is not None and not dlg.logo.pixmap().isNull()
    dlg.close()


def test_logo_nine_clicks_shows_credit_easter_egg(monkeypatch):
    captured = []
    monkeypatch.setattr(
        ad.QMessageBox, "information",
        lambda _parent, title, body: captured.append((title, body)))
    dlg = AboutDialog()
    for _ in range(EASTER_EGG_CLICKS - 1):
        dlg.logo.clicked.emit()
    assert captured == []
    dlg.logo.clicked.emit()
    assert len(captured) == 1
    title, body = captured[0]
    assert "73" in title
    for callsign in ("BI4MIB", "BG2MKF", "BG2NPH"):
        assert callsign in body
    assert EGG_CREDITS in body

    # 计数已清零：再点 8 下不弹，第 9 下再弹。
    for _ in range(EASTER_EGG_CLICKS - 1):
        dlg.logo.clicked.emit()
    assert len(captured) == 1
    dlg.logo.clicked.emit()
    assert len(captured) == 2
    dlg.close()


def test_show_about_dialog_attaches_to_parent():
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    dlg = ad.show_about_dialog(parent)
    try:
        assert parent._about_dialog is dlg
        assert dlg.windowTitle() == "关于 MBDSDR"
    finally:
        dlg.close()
        parent.close()
