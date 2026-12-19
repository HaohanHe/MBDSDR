# SPDX-License-Identifier: MIT
"""「关于 MBDSDR」对话框：展示图标/版本/许可与数据来源，并带 9 连点彩蛋。

原实现是 QMessageBox.about 纯文本；改为自定义对话框以便图标可点：
连点应用图标 9 下弹出鸣谢彩蛋（BI4MIB / BG2MKF / BG2NPH）。
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QVBoxLayout,
)

__all__ = ["AboutDialog", "EASTER_EGG_CLICKS", "EGG_CREDITS"]

EASTER_EGG_CLICKS = 9
EGG_CREDITS = "BI4MIB · BG2MKF · BG2NPH"

_ABOUT_HTML = (
    "<h3>MBDSDR - AI 定义无线电</h3>"
    "<p>版本 v{version}</p>"
    "<p>开源 MIT 许可的软件定义无线电平台（独立实现）</p>"
    "<p>呼号：在「设置」中配置</p>"
    "<p>对标 GNU Radio / SDR++ / SatDump 等开源项目能力，"
    "独立实现（未包含其源代码）</p>"
    "<p>支持 MCP 工具调用，任意 AI IDE 可直接控制硬件</p>"
    "<p>星象仪模式视图借鉴 Stellarium 设计理念</p>"
    "<hr>"
    "<p>深空数据来自 OpenNGC（CC BY-SA 4.0）；中文名来自 Wikidata（CC0）。"
    "许可说明见 docs/dso-catalog.md。</p>"
    "<p>OpenNGC: "
    "<a href=\"https://github.com/mattiaverga/OpenNGC\">"
    "github.com/mattiaverga/OpenNGC</a><br>"
    "CC BY-SA 4.0: "
    "<a href=\"https://creativecommons.org/licenses/by-sa/4.0/\">"
    "creativecommons.org/licenses/by-sa/4.0/</a></p>"
)


class _ClickableLogo(QLabel):
    """可点击的应用图标标签。"""

    clicked = Signal()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class AboutDialog(QDialog):
    """关于 MBDSDR：图标连点 9 下触发鸣谢彩蛋。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._logo_clicks = 0
        self.setWindowTitle("关于 MBDSDR")
        self.setMinimumWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        head = QHBoxLayout()
        self.logo = _ClickableLogo(self)
        self.logo.setFixedSize(64, 64)
        self.logo.setAlignment(Qt.AlignCenter)
        self.logo.setToolTip("MBDSDR · 空间无线电观测台")
        icon_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")
        pix = QPixmap(icon_path)
        if not pix.isNull():
            self.logo.setPixmap(pix.scaled(
                64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.logo.setText("MBDSDR")
        self.logo.clicked.connect(self._on_logo_clicked)
        head.addWidget(self.logo, 0, Qt.AlignTop)

        version = QApplication.applicationVersion() or "0.2.0"
        self.body = QLabel(_ABOUT_HTML.format(version=version), self)
        self.body.setTextFormat(Qt.RichText)
        self.body.setOpenExternalLinks(True)
        self.body.setWordWrap(True)
        head.addWidget(self.body, 1)
        root.addLayout(head)

        row = QHBoxLayout()
        row.addStretch(1)
        self.close_btn = QPushButton("关闭", self)
        self.close_btn.clicked.connect(self.accept)
        row.addWidget(self.close_btn)
        root.addLayout(row)

    # ------------------------------------------------------------------ 彩蛋
    def _on_logo_clicked(self) -> None:
        self._logo_clicks += 1
        if self._logo_clicks < EASTER_EGG_CLICKS:
            return
        self._logo_clicks = 0
        QMessageBox.information(
            self, "73！来自深空的小彩蛋",
            "感谢一路同行，让 MBDSDR 被听见：\n\n"
            f"{EGG_CREDITS}\n\n"
            "73！（业余无线电里的「致以最美好的祝愿」）")


def show_about_dialog(parent=None) -> AboutDialog:
    """打开关于对话框并挂到父窗口，关闭即释放引用。"""
    dlg = AboutDialog(parent)
    dlg.setAttribute(Qt.WA_DeleteOnClose, True)
    dlg.show()
    if parent is not None:
        parent._about_dialog = dlg
    return dlg
