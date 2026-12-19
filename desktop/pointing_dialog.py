# SPDX-License-Identifier: MIT
"""P1-10 望远镜指向对话框。

对话框只收集目标/设备/相机帧参数并呈现状态；所有设备调用由
``PointingRunner`` 在后台执行。两次物理动作分别需要用户点击确认，关闭进行中的
任务前必须先请求 Abort 并等到设备终态，避免 worker 向已销毁的 Qt 对象发信号。
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

from datetime import datetime
from typing import Callable, Optional

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from mbdsdr_ai.pointing_runner import PointingRunner
from mbdsdr_ai.pointing_session import PointingRequest, PointingSession, PointingStage

_log = logging.getLogger(__name__)

__all__ = ["PointingDialog"]


class _FramePreviewWorker(QObject):
    finished = Signal(object, object, int)
    failed = Signal(str, int)

    def __init__(self, provider, generation: int):
        super().__init__()
        self._provider = provider
        self._generation = generation

    def run(self) -> None:
        try:
            import numpy as np
            from mbdsdr_ai.star_detect import detect_stars
            frame = self._provider.capture()
            array = np.asarray(frame.image)
            if array.ndim != 2 or array.size < 1:
                raise ValueError("验证帧必须是二维灰度图像")
            image = QImage(array.data, array.shape[1], array.shape[0],
                           array.strides[0], QImage.Format_Grayscale8).copy()
            detected = detect_stars(array)
            self.finished.emit(image, {
                "captured_at": frame.captured_at.isoformat(),
                "time_source": frame.time_source,
                "width": int(array.shape[1]), "height": int(array.shape[0]),
                "stars": len(detected.centroids),
                "detect_ok": detected.ok,
                "detect_error": detected.error,
                "detect_reason": detected.reason,
            }, self._generation)
        except Exception as exc:
            logger.warning("验证帧预览失败: %s: %s", type(exc).__name__, exc)
            self.failed.emit("预览帧获取或星点检测出错（原因见诊断日志）。",
                             self._generation)


class PointingDialog(QDialog):
    snapshot_received = Signal(object)

    def __init__(self, session_factory: Callable[..., PointingSession], parent=None,
                 initial_context: Optional[dict] = None, runner=None):
        super().__init__(parent)
        self._session_factory = session_factory
        self._initial = dict(initial_context or {})
        self._runner = runner
        self._session: Optional[PointingSession] = None
        self._started = False
        self._preview_ok = False
        self._preview_generation = 0
        self._preview_thread: Optional[QThread] = None
        self._preview_worker: Optional[_FramePreviewWorker] = None
        self._preview_qimage: Optional[QImage] = None
        self._close_requested = False
        self.setWindowTitle("望远镜指向闭环")
        self.resize(650, 560)
        self._build_ui()
        self.snapshot_received.connect(self._apply_snapshot)
        self._refresh_buttons(PointingStage.IDLE)
        self.start_btn.setEnabled(False)

    # ------------------------------------------------------------------ #
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        warning = QLabel(
            "此操作会真实驱动云台和赤道仪。粗指向与精调必须分别确认；"
            "只有图像解算残差达标才会显示“已对准”。", self)
        warning.setObjectName("pointingWarning")
        warning.setWordWrap(True)
        lay.addWidget(warning)

        form = QFormLayout()
        form.setSpacing(6)
        self.target_edit = QLineEdit(self)
        self.target_edit.setObjectName("pointingTarget")
        self.target_edit.setText(str(self._initial.get("target_name") or ""))
        form.addRow("目标", self.target_edit)

        self.ra_spin = self._double(0.0, 24.0, 6)
        self.dec_spin = self._double(-90.0, 90.0, 6)
        self.az_spin = self._double(0.0, 360.0, 6)
        self.el_spin = self._double(-90.0, 90.0, 6)
        self.fov_spin = self._double(0.01, 180.0, 4, 2.0)
        self.target_edit.setPlaceholderText("例如 NOAA 19 或自定义目标名")
        self.ra_spin.setValue(float(self._initial.get("ra_hours") or 0.0))
        self.dec_spin.setValue(float(self._initial.get("dec_deg") or 0.0))
        self.az_spin.setValue(float(self._initial.get("az_deg") or 0.0))
        self.el_spin.setValue(float(self._initial.get("el_deg") or 0.0))
        form.addRow("赤经（小时）", self.ra_spin)
        form.addRow("赤纬（度）", self.dec_spin)
        form.addRow("方位角（度）", self.az_spin)
        form.addRow("高度角（度）", self.el_spin)
        form.addRow("相机视场（度）", self.fov_spin)

        self.host_edit = QLineEdit(str(self._initial.get("host") or "127.0.0.1"), self)
        self.port_spin = QSpinBox(self)
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(self._initial.get("port") or 11111))
        self.device_spin = QSpinBox(self)
        self.device_spin.setRange(0, 999)
        self.device_spin.setValue(int(self._initial.get("device_id") or 0))
        form.addRow("Alpaca 主机", self.host_edit)
        form.addRow("Alpaca 端口", self.port_spin)
        form.addRow("设备编号", self.device_spin)

        self.frame_source_combo = QComboBox(self)
        self.frame_source_combo.setObjectName("pointingFrameSource")
        self.frame_source_combo.addItem("图像文件", "file")
        self.frame_source_combo.addItem("实时相机（OpenCV）", "camera")
        self.frame_source_combo.currentIndexChanged.connect(self._sync_frame_source)
        form.addRow("验证帧来源", self.frame_source_combo)

        frame_row = QHBoxLayout()
        self.frame_edit = QLineEdit(self)
        self.frame_edit.setObjectName("pointingFrame")
        self.frame_edit.setPlaceholderText("选择一帧夜空图像；留空采集时刻则读取 EXIF")
        self.browse_btn = QPushButton("选择图像…", self)
        self.browse_btn.setObjectName("pointingBrowse")
        self.browse_btn.clicked.connect(self._browse_frame)
        frame_row.addWidget(self.frame_edit, 1)
        frame_row.addWidget(self.browse_btn)
        form.addRow("验证帧", frame_row)

        self.camera_index_spin = QSpinBox(self)
        self.camera_index_spin.setObjectName("pointingCameraIndex")
        self.camera_index_spin.setRange(0, 99)
        self.camera_index_spin.setValue(0)
        self.camera_index_spin.setEnabled(False)
        self.camera_index_spin.setToolTip(
            "选「实时相机（OpenCV）」作为验证帧来源后才可用")
        form.addRow("相机编号", self.camera_index_spin)

        self.capture_edit = QLineEdit(self)
        self.capture_edit.setObjectName("pointingCaptureTime")
        self.capture_edit.setPlaceholderText("留空使用 EXIF；或输入 2026-01-02T03:04:05Z")
        form.addRow("采集时刻（UTC）", self.capture_edit)
        lay.addLayout(form)

        self.preview_btn = QPushButton("预览验证帧", self)
        self.preview_btn.setObjectName("pointingPreview")
        self.preview_btn.clicked.connect(self._start_preview)
        lay.addWidget(self.preview_btn)
        self.preview_label = QLabel("尚未预览；开始前必须通过帧预览。", self)
        self.preview_label.setObjectName("pointingPreviewImage")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(170)
        self.preview_label.setStyleSheet(
            "background: #050608; border: 1px solid #3a4254; border-radius: 6px;")
        lay.addWidget(self.preview_label)
        self.preview_info = QLabel("", self)
        self.preview_info.setObjectName("pointingPreviewInfo")
        self.preview_info.setWordWrap(True)
        lay.addWidget(self.preview_info)

        self.status_label = QLabel("尚未开始。请核对目标与设备参数。", self)
        self.status_label.setObjectName("pointingStatus")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label, 1)

        buttons = QHBoxLayout()
        self.start_btn = QPushButton("开始指向", self)
        self.start_btn.setObjectName("pointingStart")
        self.start_btn.clicked.connect(self.start)
        self.coarse_btn = QPushButton("确认云台粗指向", self)
        self.coarse_btn.setObjectName("pointingApproveCoarse")
        self.coarse_btn.clicked.connect(self._approve_coarse)
        self.fine_btn = QPushButton("确认赤道仪精调", self)
        self.fine_btn.setObjectName("pointingApproveFine")
        self.fine_btn.clicked.connect(self._approve_fine)
        self.abort_btn = QPushButton("Abort", self)
        self.abort_btn.setObjectName("pointingAbort")
        self.abort_btn.clicked.connect(self._abort)
        self.close_btn = QPushButton("关闭", self)
        self.close_btn.setObjectName("pointingClose")
        self.close_btn.clicked.connect(self.close)
        for button in (self.start_btn, self.coarse_btn, self.fine_btn,
                       self.abort_btn, self.close_btn):
            buttons.addWidget(button)
        lay.addLayout(buttons)

        self.frame_source_combo.currentIndexChanged.connect(
            lambda *_args: self._invalidate_preview())
        self.frame_edit.textChanged.connect(lambda *_args: self._invalidate_preview())
        self.capture_edit.textChanged.connect(lambda *_args: self._invalidate_preview())
        self.camera_index_spin.valueChanged.connect(
            lambda *_args: self._invalidate_preview())

        self.setStyleSheet(
            "QDialog { background-color: #14161c; }"
            "QLabel { background: transparent; color: #d3d7e0; }"
            "QLabel#pointingWarning { color: #e6c46a; font-size: 12px; }"
            "QLabel#pointingStatus { color: #b8c0d0; font-size: 13px; }"
            "QLineEdit, QSpinBox, QDoubleSpinBox { background: #1b1e26;"
            " color: #e8eaf0; border: 1px solid #3a4254; border-radius: 6px;"
            " padding: 4px; }"
            "QPushButton { background: #1b1e26; color: #d3d7e0;"
            " border: 1px solid #6A7284; border-radius: 8px; padding: 6px 12px; }"
            "QPushButton:hover { border-color: #8f95a3; }"
            "QPushButton:disabled { color: #5b6478; }"
            "QPushButton#pointingStart, QPushButton#pointingApproveCoarse,"
            "QPushButton#pointingApproveFine { background: #2b6cf6;"
            " border-color: #2b6cf6; color: white; font-weight: 600; }"
            "QPushButton#pointingAbort { border-color: #c65a5a; color: #f0a0a0; }"
        )

    def _double(self, low: float, high: float, decimals: int,
                value: float = 0.0) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self)
        spin.setRange(low, high)
        spin.setDecimals(decimals)
        spin.setValue(value)
        return spin

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._started or (self._runner is not None and self._runner.is_alive()):
            return
        if not self._preview_ok:
            QMessageBox.warning(
                self, "尚未通过帧预览",
                "请先预览验证帧，并确认检测到足够星点；预览失败时禁止驱动机械。")
            return
        try:
            request = PointingRequest(
                target_name=self.target_edit.text().strip(),
                ra_hours=self.ra_spin.value(), dec_deg=self.dec_spin.value(),
                az_deg=self.az_spin.value(), el_deg=self.el_spin.value(),
            )
            frame_source = str(self.frame_source_combo.currentData())
            if frame_source == "file" and not self.frame_edit.text().strip():
                raise ValueError("请选择用于图像残差验证的相机帧")
            captured_at = (self._parse_capture_time(self.capture_edit.text())
                           if frame_source == "file" else None)
            session = self._session_factory(
                request, frame_path=self.frame_edit.text().strip(),
                frame_source=frame_source, camera_index=self.camera_index_spin.value(),
                captured_at=captured_at, host=self.host_edit.text().strip(),
                port=self.port_spin.value(), device_id=self.device_spin.value(),
                fov_deg=self.fov_spin.value(),
            )
            if not isinstance(session, PointingSession):
                raise TypeError("session_factory 必须返回 PointingSession")
        except ValueError as exc:
            QMessageBox.warning(self, "无法开始指向", str(exc))
            return
        except TypeError as exc:
            _log.exception("指向会话构造内部错误: %s", exc)
            QMessageBox.warning(
                self, "无法开始指向",
                "内部错误，未能创建指向会话。"
                "下一步：检查相机帧来源后重试，或查看桌面日志。")
            return
        self._session = session
        self._started = True
        if self._runner is None:
            self._runner = PointingRunner(session, self.snapshot_received.emit)
        self._set_form_enabled(False)
        self.preview_btn.setEnabled(False)
        self._refresh_buttons(PointingStage.AWAIT_COARSE_APPROVAL)
        self._runner.start(request)

    def _browse_frame(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择夜空验证帧", "", "图像 (*.png *.jpg *.jpeg *.tif *.tiff)")
        if path:
            self.frame_edit.setText(path)

    def _invalidate_preview(self) -> None:
        if self._started:
            return
        self._preview_generation += 1
        self._preview_ok = False
        self._preview_qimage = None
        self.preview_label.setText("验证帧参数已变化，请重新预览。")
        self.preview_info.setText("")
        self.preview_btn.setEnabled(self._preview_thread is None)
        self.start_btn.setEnabled(False)

    def _start_preview(self) -> None:
        if self._started or self._preview_thread is not None:
            return
        try:
            from desktop.pointing_adapters import make_frame_provider
            source = str(self.frame_source_combo.currentData())
            captured_at = (self._parse_capture_time(self.capture_edit.text())
                           if source == "file" else None)
            provider = make_frame_provider(
                frame_path=self.frame_edit.text().strip(), frame_source=source,
                camera_index=self.camera_index_spin.value(), captured_at=captured_at)
        except Exception as exc:
            # 取帧源建不起来时由 _on_preview_failed 在界面如实报错并保持
            # 预览不可用，这里只补一条可复现的调试线索。
            _log.debug("验证帧取帧源构建失败，预览保持不可用: %s", exc)
            self._on_preview_failed(str(exc), self._preview_generation)
            return
        self._preview_generation += 1
        generation = self._preview_generation
        self._preview_ok = False
        self._preview_qimage = None
        self.preview_label.setText("正在后台采集验证帧…")
        self.preview_info.setText("")
        self.preview_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        thread = QThread(self)
        worker = _FramePreviewWorker(provider, generation)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_preview_finished)
        worker.failed.connect(self._on_preview_failed)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._preview_cleanup)
        self._preview_thread = thread
        self._preview_worker = worker
        thread.start()

    def _on_preview_finished(self, image: QImage, info: dict, generation: int) -> None:
        if generation != self._preview_generation:
            return
        from mbdsdr_ai.sky_solve import MIN_SOLVE_STARS
        self._preview_qimage = QImage(image)
        self._update_preview_pixmap()
        enough = bool(info.get("detect_ok") and int(info.get("stars") or 0) >= MIN_SOLVE_STARS)
        self._preview_ok = enough
        self.start_btn.setEnabled(enough)
        self.preview_info.setText(
            f"{info['width']}×{info['height']} · 星点 {info['stars']} · "
            f"采集时刻 {info['captured_at']} · 来源 {info['time_source']}\n"
            + (f"检测通过（解算至少需要 {MIN_SOLVE_STARS} 颗星）。" if enough else
               f"检测未通过：{info.get('detect_error') or '星点不足'} · "
               f"{info.get('detect_reason') or ''}；禁止开始机械指向。"))

    def _on_preview_failed(self, message: str, generation: int) -> None:
        if generation != self._preview_generation:
            return
        self._preview_ok = False
        self._preview_qimage = None
        self.preview_label.setText("验证帧预览失败")
        self.preview_info.setText(f"{message}\n禁止开始机械指向。")
        self.preview_btn.setEnabled(self._preview_thread is None)
        self.start_btn.setEnabled(False)

    def _preview_cleanup(self) -> None:
        self._preview_thread = None
        self._preview_worker = None
        self.preview_btn.setEnabled(not self._started)
        if self._close_requested:
            QTimer.singleShot(0, self.close)

    def _update_preview_pixmap(self) -> None:
        if self._preview_qimage is None:
            return
        size = self.preview_label.size()
        pixmap = QPixmap.fromImage(self._preview_qimage).scaled(
            max(1, size.width() - 8), max(1, size.height() - 8),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        self.preview_label.setPixmap(pixmap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview_pixmap()

    def _sync_frame_source(self) -> None:
        is_file = self.frame_source_combo.currentData() == "file"
        self.frame_edit.setEnabled(is_file)
        self.browse_btn.setEnabled(is_file)
        self.capture_edit.setEnabled(is_file)
        self.camera_index_spin.setEnabled(not is_file)
        if is_file:
            self.camera_index_spin.setToolTip(
                "选「实时相机（OpenCV）」作为验证帧来源后才可用")
        else:
            self.camera_index_spin.setToolTip(
                "实时相机的设备编号；0 通常是内置或第一台 USB 相机，"
                "多台时按系统枚举顺序选择")

    @staticmethod
    def _parse_capture_time(text: str) -> Optional[datetime]:
        text = text.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"采集时刻不是合法 ISO 8601：{text!r}") from exc

    def _approve_coarse(self) -> None:
        if self._runner is not None:
            self._runner.approve_coarse()
            self.coarse_btn.setEnabled(False)

    def _approve_fine(self) -> None:
        if self._runner is not None:
            self._runner.approve_fine()
            self.fine_btn.setEnabled(False)

    def _abort(self) -> None:
        if self._runner is not None:
            self.status_label.setText("已请求 Abort，等待设备确认；确认前窗口保持打开。")
            self._runner.abort()

    def _apply_snapshot(self, snapshot) -> None:
        self._refresh_buttons(snapshot.stage)
        residual = ("—" if snapshot.residual_deg is None
                    else f"{snapshot.residual_deg:.3f}°")
        self.status_label.setText(
            f"{snapshot.stage.value} · {snapshot.message}\n残差：{residual}")
        if snapshot.details:
            import json
            self.status_label.setText(
                self.status_label.text() + "\n" +
                json.dumps(snapshot.details, ensure_ascii=False, default=str))

    def _refresh_buttons(self, stage: PointingStage) -> None:
        terminal = stage in (PointingStage.ALIGNED, PointingStage.FAILED,
                             PointingStage.ABORTED)
        self.start_btn.setEnabled(not self._started)
        self.coarse_btn.setEnabled(stage is PointingStage.AWAIT_COARSE_APPROVAL)
        self.fine_btn.setEnabled(stage is PointingStage.AWAIT_FINE_APPROVAL)
        self.abort_btn.setEnabled(self._started and not terminal)

    def _set_form_enabled(self, enabled: bool) -> None:
        for widget in (self.target_edit, self.ra_spin, self.dec_spin,
                       self.az_spin, self.el_spin, self.fov_spin,
                       self.host_edit, self.port_spin, self.device_spin,
                       self.frame_source_combo, self.frame_edit,
                       self.capture_edit, self.browse_btn, self.camera_index_spin):
            widget.setEnabled(enabled)
        if enabled:
            self._sync_frame_source()

    def closeEvent(self, event) -> None:
        if self._preview_thread is not None:
            self._close_requested = True
            self.status_label.setText("验证帧仍在后台采集；完成后才能关闭窗口。")
            event.ignore()
            return
        if self._runner is not None and self._runner.is_alive():
            self._runner.abort()
            self.status_label.setText(
                "已请求 Abort。设备终态确认前不能关闭，避免后台任务失去接收者。")
            event.ignore()
            return
        super().closeEvent(event)
