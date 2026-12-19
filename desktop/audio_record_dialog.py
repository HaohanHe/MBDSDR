# SPDX-License-Identifier: MIT
"""声卡输入录音对话框（解调后 RX 音频 → 16-bit PCM WAV）。

典型场景：协谷 G106C 经 DE-19 USB 声卡把解调音频送进电脑，录成 WAV。
所有真实采集都委托给 ``mbdsdr_ai.audio_in``（sounddevice 可选守卫生效：
没装/没设备时如实报错，绝不伪造成功）。录音在后台线程进行，可点「停止」提前收尾。
"""
from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout,
)

from mbdsdr_ai import audio_in

_log = logging.getLogger(__name__)
__all__ = ["AudioRecordDialog", "open_audio_record_dialog"]

_SAMPLE_RATES = ("48000", "44100", "96000", "192000")

#: 本次运行内记住上次使用的设备/采样率/时长/声道/路径，重开对话框回填。
_LAST_AUDIO = {"device": -1, "rate": "48000", "seconds": 5.0,
               "channels": 1, "path": ""}


class _RecordThread(QThread):
    """后台录音线程：调用注入的 record_fn(**kwargs)，结果经信号回 GUI。"""

    finished_result = Signal(dict)

    def __init__(self, record_fn, kwargs: dict, parent=None):
        super().__init__(parent)
        self._record_fn = record_fn
        self._kwargs = kwargs

    def run(self) -> None:  # noqa: N802 (Qt 命名)
        try:
            res = self._record_fn(**self._kwargs)
            if not isinstance(res, dict):
                res = {"ok": False, "path": "", "frames": 0,
                       "sample_rate": self._kwargs.get("sample_rate", 48000),
                       "duration_s": 0.0,
                       "error": "声卡录音后端返回了无法识别的结果"}
        except Exception as exc:  # noqa: BLE001 - 线程边界
            _log.debug("声卡输入录音线程异常: %s", exc)
            res = {"ok": False, "path": "", "frames": 0,
                   "sample_rate": self._kwargs.get("sample_rate", 48000),
                   "duration_s": 0.0,
                   "error": "录音线程异常；请检查声卡设备是否被占用或已拔出后重试"}
        self.finished_result.emit(res)


class AudioRecordDialog(QDialog):
    """声卡输入录音：设备刷新 / 采样率 / 时长 / 声道 / 输出路径 / 开始与停止。"""

    def __init__(self, parent=None, devices_fn=None, record_fn=None):
        super().__init__(parent)
        self._devices_fn = devices_fn or audio_in.list_input_devices
        self._record_fn = record_fn or audio_in.record_wav
        self._worker: _RecordThread | None = None
        self._stop_event: threading.Event | None = None
        self._last_result: dict | None = None
        self._started_mono = 0.0
        self._tick = QTimer(self)
        self._tick.setInterval(200)
        self._tick.timeout.connect(self._on_tick)
        self.setWindowTitle("声卡输入录音")
        self.setMinimumWidth(480)
        self._build_ui()
        self._refresh_devices(initial=True)
        self._restore_last_choices()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hint = QLabel(
            "录声卡输入设备上的解调后音频（例如协谷 G106C 经 DE-19 声卡送来的 RX 音频），"
            "保存为 16-bit PCM WAV；默认落到 ~/.mbdsdr/recordings。"
            "未安装 sounddevice 或无输入设备时会如实报错，不会伪造录音成功。")
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        dev_row = QHBoxLayout()
        self.device_combo = QComboBox(self)
        dev_row.addWidget(self.device_combo, 1)
        self.refresh_btn = QPushButton("刷新", self)
        self.refresh_btn.setToolTip("重新枚举声卡输入设备（接上 DE-19 / 声卡后点此）")
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        dev_row.addWidget(self.refresh_btn)
        form.addRow("输入设备", dev_row)

        self.rate_combo = QComboBox(self)
        for r in _SAMPLE_RATES:
            self.rate_combo.addItem(r)
        form.addRow("采样率 (Hz)", self.rate_combo)

        self.seconds_spin = QDoubleSpinBox(self)
        self.seconds_spin.setDecimals(1)
        self.seconds_spin.setRange(0.5, 300.0)
        self.seconds_spin.setValue(5.0)
        self.seconds_spin.setSuffix(" 秒")
        self.seconds_spin.setToolTip("录制时长 0.5–300 秒；点「停止」可提前结束并保留已采内容")
        form.addRow("时长", self.seconds_spin)

        self.channels_combo = QComboBox(self)
        self.channels_combo.addItem("单声道 (1)", 1)
        self.channels_combo.addItem("双声道 (2)", 2)
        form.addRow("声道", self.channels_combo)

        self.path_edit = QLineEdit(self)
        self.path_edit.setPlaceholderText("留空自动命名到 ~/.mbdsdr/recordings/audio_in_时间戳.wav")
        form.addRow("输出 WAV 路径（可选）", self.path_edit)

        root.addLayout(form)

        btn_row = QHBoxLayout()
        self.record_btn = QPushButton("开始录音", self)
        self.record_btn.setToolTip("按所选设备/采样率/时长开始录音（后台线程采集）")
        self.record_btn.clicked.connect(self._on_record)
        btn_row.addWidget(self.record_btn)
        self.stop_btn = QPushButton("停止", self)
        self.stop_btn.setToolTip("录音进行中才能停止；停止后已采到的帧会正常写入 WAV")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._on_stop)
        btn_row.addWidget(self.stop_btn)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    # ------------------------------------------------------------- helpers
    def _restore_last_choices(self) -> None:
        idx = self.device_combo.findData(int(_LAST_AUDIO["device"]))
        if idx >= 0:
            self.device_combo.setCurrentIndex(idx)
        self.rate_combo.setCurrentText(_LAST_AUDIO["rate"])
        self.seconds_spin.setValue(float(_LAST_AUDIO["seconds"]))
        cidx = self.channels_combo.findData(int(_LAST_AUDIO["channels"]))
        if cidx >= 0:
            self.channels_combo.setCurrentIndex(cidx)
        self.path_edit.setText(_LAST_AUDIO["path"])

    def _remember_choices(self) -> None:
        data = self.device_combo.currentData()
        _LAST_AUDIO["device"] = int(data if data is not None else -1)
        _LAST_AUDIO["rate"] = self.rate_combo.currentText()
        _LAST_AUDIO["seconds"] = float(self.seconds_spin.value())
        _LAST_AUDIO["channels"] = int(self.channels_combo.currentData() or 1)
        _LAST_AUDIO["path"] = self.path_edit.text().strip()

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #d9534f;" if error else "")

    def _refresh_devices(self, *, initial: bool = False) -> int:
        try:
            devices = self._devices_fn() or []
        except Exception as exc:  # noqa: BLE001
            _log.debug("枚举声卡输入设备失败: %s", exc)
            devices = []
        self.device_combo.clear()
        self.device_combo.addItem("系统默认输入设备", -1)
        for d in devices:
            try:
                idx = int(d.get("index", -1))
                name = str(d.get("name") or f"device-{idx}")
                ch = int(d.get("max_input_channels", 0) or 0)
                sr = float(d.get("default_samplerate", 0.0) or 0.0)
            except Exception:  # noqa: BLE001
                continue
            label = f"{name} #{idx}"
            if ch:
                label += f" · {ch} 进"
            if sr:
                label += f" · {sr:.0f} Hz"
            self.device_combo.addItem(label, idx)
        n = self.device_combo.count() - 1
        if not initial:
            if n > 0:
                self._set_status(f"已刷新声卡输入设备：发现 {n} 个（默认设备仍可选）。")
            else:
                self._set_status(
                    "已刷新声卡输入设备：未发现带输入通道的设备。下一步：检查声卡/DE-19 "
                    "连接与驱动，或安装 sounddevice 后再点「刷新」；也可直接用默认设备尝试。",
                    error=True)
        elif n == 0:
            self._set_status(
                "未发现独立的声卡输入设备；仍可尝试「系统默认输入设备」，"
                "若 sounddevice 未安装会如实报错。")
        return n

    def _on_refresh_clicked(self) -> None:
        self._refresh_devices(initial=False)

    # -------------------------------------------------------------- actions
    def _on_record(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._stop_event = threading.Event()
        kwargs = {
            "device_index": int(self.device_combo.currentData() if
                                self.device_combo.currentData() is not None else -1),
            "seconds": float(self.seconds_spin.value()),
            "sample_rate": int(self.rate_combo.currentText()),
            "channels": int(self.channels_combo.currentData() or 1),
            "out_path": self.path_edit.text().strip() or None,
            "stop_event": self._stop_event,
        }
        self._remember_choices()
        self._set_recording_ui(True)
        self._started_mono = time.monotonic()
        self._tick.start()
        self._set_status("正在录音… 已录 0.0 秒（可点「停止」提前结束）")
        worker = _RecordThread(self._record_fn, kwargs, self)
        worker.finished_result.connect(self._on_result)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _set_recording_ui(self, recording: bool) -> None:
        self.record_btn.setEnabled(not recording)
        self.stop_btn.setEnabled(recording)
        for w in (self.device_combo, self.refresh_btn, self.rate_combo,
                  self.seconds_spin, self.channels_combo, self.path_edit):
            w.setEnabled(not recording)

    def _on_tick(self) -> None:
        if self._worker is None or not self._worker.isRunning():
            self._tick.stop()
            return
        elapsed = max(0.0, time.monotonic() - self._started_mono)
        self._set_status(f"正在录音… 已录 {elapsed:.1f} 秒（可点「停止」提前结束）")

    def _on_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        self._set_status("正在停止录音并写入 WAV…")

    def _on_result(self, res: dict) -> None:
        self._last_result = res
        if res.get("ok"):
            dur = float(res.get("duration_s", 0.0) or 0.0)
            path = str(res.get("path") or "")
            self._set_status(f"录音完成：{dur:.1f} 秒，{path}")
        else:
            err = str(res.get("error") or "未知原因")
            self._set_status(
                f"录音失败：{err}。下一步：确认设备与采样率可用、未被其他程序占用后重试。",
                error=True)

    def _on_worker_finished(self) -> None:
        self._tick.stop()
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        self._set_recording_ui(False)

    # ------------------------------------------------------------ lifecycle
    def reject(self) -> None:  # noqa: N802 (Qt 命名)
        """Esc / X 取消路径也停表并请求停止录音。"""
        self._remember_choices()
        self._tick.stop()
        if self._stop_event is not None:
            self._stop_event.set()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        self._remember_choices()
        self._tick.stop()
        if self._stop_event is not None:
            self._stop_event.set()
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.wait(2000)
        super().closeEvent(event)


def open_audio_record_dialog(parent=None) -> AudioRecordDialog:
    """打开（或重新打开）声卡输入录音对话框。"""
    old = getattr(parent, "_audio_record_dialog", None) if parent is not None else None
    if old is not None:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
    dlg = AudioRecordDialog(parent)
    if parent is not None:
        parent._audio_record_dialog = dlg
    dlg.show()
    return dlg
