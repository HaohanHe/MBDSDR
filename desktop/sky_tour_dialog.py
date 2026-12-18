# SPDX-License-Identifier: MIT
"""P2-02 桌面 JSON 天空导览播放器。

对话框只负责“播放、暂停、停止、按步骤定位”，每一步的快照由
:class:`mbdsdr_ai.sky_tour.TourRunner` 确定性产生；主窗口通过回调把快照
应用到 TimeEngine 与天空视图。关闭对话框时发出 ``closed``，主窗口恢复
进入导览前的时刻/倍率。
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QVBoxLayout,
)

from mbdsdr_ai.sky_tour import TourDocument, TourRunner, TourSnapshot

__all__ = ["SkyTourDialog"]

#: TourRunner 内部状态记号 → 中文界面标签；未知记号不直接把英文透给用户。
_STATUS_LABELS = {
    "ready": "就绪",
    "running": "播放中",
    "paused": "已暂停",
    "cancelled": "已停止",
    "completed": "已完成",
}


class SkyTourDialog(QDialog):
    snapshot_changed = Signal(object)
    closed = Signal()

    def __init__(self, document: TourDocument, parent=None,
                 on_snapshot: Optional[Callable[[TourSnapshot], None]] = None,
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(parent)
        self.document = document
        self._runner = TourRunner(document)
        self._clock = clock
        self._last_tick = clock()
        self._on_snapshot = on_snapshot
        self.setWindowTitle("JSON 天空导览")
        self.resize(560, 420)
        self._build_ui()
        self._load_steps()
        self._refresh()
        self._emit(self._runner.state())

    # ------------------------------------------------------------------ #
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        self.title_label = QLabel(self.document.title, self)
        self.title_label.setObjectName("skyTourTitle")
        lay.addWidget(self.title_label)

        self.steps = QListWidget(self)
        self.steps.setObjectName("skyTourSteps")
        self.steps.itemClicked.connect(self._on_step_clicked)
        lay.addWidget(self.steps, 1)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.play_btn = QPushButton("播放", self)
        self.play_btn.setObjectName("skyTourPlay")
        self.play_btn.clicked.connect(self.play)
        controls.addWidget(self.play_btn)

        self.pause_btn = QPushButton("暂停", self)
        self.pause_btn.setObjectName("skyTourPause")
        self.pause_btn.clicked.connect(self.pause)
        controls.addWidget(self.pause_btn)

        self.stop_btn = QPushButton("停止", self)
        self.stop_btn.setObjectName("skyTourStop")
        self.stop_btn.clicked.connect(self.stop)
        controls.addWidget(self.stop_btn)
        controls.addStretch(1)
        lay.addLayout(controls)

        self.status = QLabel("", self)
        self.status.setObjectName("skyTourStatus")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

        self.setStyleSheet(
            "QDialog { background-color: #14161c; }"
            "QLabel { background: transparent; }"
            "QLabel#skyTourTitle { color: #e8eaf0; font-size: 15px;"
            " font-weight: 600; }"
            "QLabel#skyTourStatus { color: #8f95a3; font-size: 12px; }"
            "QListWidget { background: #1b1e26; color: #d3d7e0;"
            " border: 1px solid #3a4254; border-radius: 8px; }"
            "QPushButton { background: #1b1e26; color: #d3d7e0;"
            " border: 1px solid #6A7284; border-radius: 8px; padding: 6px 14px; }"
            "QPushButton:hover { border-color: #8f95a3; }"
            "QPushButton:disabled { color: #5b6478; }"
            "QPushButton#skyTourPlay { background: #2b6cf6;"
            " border-color: #2b6cf6; color: white; font-weight: 600; }"
        )

    def _load_steps(self) -> None:
        self.steps.clear()
        for row in self.document.step_table():
            detail = row["op"]
            if row.get("target") is not None:
                detail += f" · {row['target']}"
            if row.get("rate") is not None:
                detail += f" · rate={row['rate']:g}"
            if row.get("text") is not None:
                detail += f" · {row['text']}"
            item = QListWidgetItem(
                f"{row['index']:>3}  {row['start_s']:>8.3f}s  {detail}", self.steps)
            item.setData(Qt.ItemDataRole.UserRole, row["index"])

    # ------------------------------------------------------------------ #
    def _emit(self, snapshot: TourSnapshot) -> None:
        if self._on_snapshot is not None:
            self._on_snapshot(snapshot)
        self.snapshot_changed.emit(snapshot)

    def _refresh(self) -> None:
        snap = self._runner.state()
        total = self.document.total_duration_s
        active = snap.active_step
        if active is None:
            current = "—（点下方步骤或「播放」开始）"
        else:
            current = f"{active} · {self.document.steps[active].op}"
        status_label = _STATUS_LABELS.get(self._runner.status, "状态未知")
        self.status.setText(
            f"{snap.label} · {snap.elapsed_s:.2f} / {total:.2f}s · "
            f"当前步骤 {current} · 倍率 {snap.rate:g} · 状态 {status_label}")
        self.play_btn.setEnabled(self._runner.status != "running")
        self.pause_btn.setEnabled(self._runner.status == "running")
        if self.steps.currentItem() is None and self.document.steps:
            self.steps.setCurrentRow(0)

    def play(self) -> None:
        if self._runner.status == "completed":
            self._runner.seek(0.0)
        self._last_tick = self._clock()
        self._runner.resume()
        self._timer.start()
        self._refresh()

    def pause(self) -> None:
        self._timer.stop()
        self._runner.pause()
        self._refresh()

    def stop(self) -> None:
        self._timer.stop()
        self._runner.cancel()
        snap = self._runner.seek(0.0)
        self._emit(snap)
        self._refresh()

    def _on_step_clicked(self, item: QListWidgetItem) -> None:
        self._timer.stop()
        index = int(item.data(Qt.ItemDataRole.UserRole))
        snap = self._runner.seek_step(index)
        self._emit(snap)
        self._refresh()

    def _on_tick(self) -> None:
        now = self._clock()
        dt = max(0.0, now - self._last_tick)
        self._last_tick = now
        snap = self._runner.advance(dt)
        self._emit(snap)
        self._refresh()
        if snap.completed:
            self._timer.stop()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        self.closed.emit()
        super().closeEvent(event)
