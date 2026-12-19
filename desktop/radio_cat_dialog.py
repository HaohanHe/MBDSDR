# SPDX-License-Identifier: MIT
"""电台 CAT 控制对话框（ICOM CI-V / Yaesu / Kenwood / 协谷 G106C）。

串口收发全部委托给 ``mbdsdr_ai.radio_control.RadioCAT``；本对话框只做参数收集、
结果显示与关闭时释放资源。失败不隐藏：串口打不开 / 无电台应答 / NAK 都显示
人话 + 下一步。协谷 G106C 的 CI-V 子集与 RTS/DTR 控 PTT 属于协议兼容实现，
尚未在真实硬件上验证，界面在提示中明确标注。
"""
from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout,
)

from mbdsdr_ai.radio_control import RadioCAT

_log = logging.getLogger(__name__)

__all__ = ["RadioCatDialog", "open_radio_cat_dialog"]

_BAUD_RATES = ("9600", "19200", "38400", "57600", "115200")
_PTT_CHOICES = (
    ("cat", "协议命令（默认）"),
    ("rts", "RTS 线"),
    ("dtr", "DTR 线"),
)
_MODES = ("USB", "LSB", "CW", "CWR", "AM", "FM", "RTTY")
_UNTESTED_MODELS = ("g106c", "xiegu_g106c")

#: 本次运行内记住上次使用的端口/型号/波特率/CI-V/PTT，重开对话框回填。
_LAST_CHOICES = {"port": "", "model": "auto", "baud": "38400",
                 "civ": "", "ptt": "cat"}


class RadioCatDialog(QDialog):
    """电台 CAT 控制：连接串口 → 读写频率 / 设置模式 / 收发 PTT。"""

    def __init__(self, parent=None, radio_factory=RadioCAT):
        super().__init__(parent)
        self._factory = radio_factory
        self._radio: Optional[RadioCAT] = None
        self._ptt_on = False
        self._conn_desc = ""
        self.setWindowTitle("电台 CAT 控制")
        self.setMinimumWidth(460)
        self._build_ui()
        self._refresh_ports()
        self._restore_last_choices()
        self._apply_connected_ui(False)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hint = QLabel(
            "通过串口 CAT 控制外接电台（协谷 G106C 走 CI-V 子集）。"
            "G106C 与 RTS/DTR 控 PTT 为协议兼容实现，尚未在真机验证；"
            "发射前请确认频率与操作许可，测试后立即松开 PTT。")
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        model_row = QHBoxLayout()
        self.model_combo = QComboBox(self)
        for key, cfg in RadioCAT.RADIO_MODELS.items():
            desc = str(cfg.get("desc") or key)
            label = f"{desc}（{key}）" if key != "auto" else desc
            self.model_combo.addItem(label, key)
        model_row.addWidget(self.model_combo, 1)
        form.addRow("电台型号", model_row)

        port_row = QHBoxLayout()
        self.port_combo = QComboBox(self)
        self.port_combo.setEditable(True)
        self.port_combo.setInsertPolicy(QComboBox.NoInsert)
        self.port_combo.lineEdit().setPlaceholderText("如 COM4 / /dev/ttyUSB0")
        port_row.addWidget(self.port_combo, 1)
        self.refresh_ports_btn = QPushButton("刷新", self)
        self.refresh_ports_btn.setToolTip("重新枚举本机串口（插拔 USB 线后点此）")
        self.refresh_ports_btn.clicked.connect(self._on_refresh_ports_clicked)
        port_row.addWidget(self.refresh_ports_btn)
        form.addRow("串口", port_row)

        self.baud_combo = QComboBox(self)
        for b in _BAUD_RATES:
            self.baud_combo.addItem(b)
        self.baud_combo.setCurrentText("38400")
        form.addRow("波特率", self.baud_combo)

        self.civ_edit = QLineEdit(self)
        self.civ_edit.setPlaceholderText("留空=自动探测；协谷 G106C 可填 0x88 或 0xE0")
        form.addRow("CI-V 地址（十六进制）", self.civ_edit)

        self.ptt_combo = QComboBox(self)
        for key, label in _PTT_CHOICES:
            self.ptt_combo.addItem(label, key)
        form.addRow("PTT 方式", self.ptt_combo)

        root.addLayout(form)

        conn_row = QHBoxLayout()
        self.connect_btn = QPushButton("连接", self)
        self.connect_btn.clicked.connect(self._on_connect)
        conn_row.addWidget(self.connect_btn)
        conn_row.addStretch(1)
        root.addLayout(conn_row)

        freq_row = QHBoxLayout()
        self.freq_spin = QDoubleSpinBox(self)
        self.freq_spin.setDecimals(6)
        self.freq_spin.setRange(0.1, 150.0)
        self.freq_spin.setSingleStep(0.001)
        self.freq_spin.setValue(14.074)
        self.freq_spin.setSuffix(" MHz")
        self.freq_spin.setToolTip("设置前请确认频率在当前电台允许的波段内")
        freq_row.addWidget(self.freq_spin, 1)
        self.read_freq_btn = QPushButton("读取频率", self)
        self.read_freq_btn.setToolTip("连接后可用：向电台读取当前频率（需电台应答）")
        self.read_freq_btn.clicked.connect(self._on_read_frequency)
        freq_row.addWidget(self.read_freq_btn)
        self.set_freq_btn = QPushButton("设置频率", self)
        self.set_freq_btn.setToolTip("写入电台并等待 ACK；NAK/无应答视为失败")
        self.set_freq_btn.clicked.connect(self._on_set_frequency)
        freq_row.addWidget(self.set_freq_btn)
        root.addLayout(freq_row)

        mode_row = QHBoxLayout()
        self.mode_combo = QComboBox(self)
        for m in _MODES:
            self.mode_combo.addItem(m)
        mode_row.addWidget(self.mode_combo, 1)
        self.set_mode_btn = QPushButton("设置模式", self)
        self.set_mode_btn.setToolTip("连接后可用：把所选模式写入电台并等待应答")
        self.set_mode_btn.clicked.connect(self._on_set_mode)
        mode_row.addWidget(self.set_mode_btn)
        self.ptt_btn = QPushButton("发射（PTT 开）", self)
        self.ptt_btn.setToolTip("点击开启 PTT，再点一次松开；断开或关闭窗口会尝试释放 PTT")
        self.ptt_btn.clicked.connect(self._on_toggle_ptt)
        mode_row.addWidget(self.ptt_btn)
        root.addLayout(mode_row)

        aux_row = QHBoxLayout()
        self.audio_btn = QPushButton("声卡输入录音...", self)
        self.audio_btn.setToolTip(
            "打开声卡输入录音（如 G106C 经 DE-19 声卡送来的解调音频）；"
            "未接声卡或未装 sounddevice 时如实报错")
        self.audio_btn.clicked.connect(self._on_open_audio_record)
        aux_row.addWidget(self.audio_btn)
        self.rigctl_btn = QPushButton("Hamlib rigctld...", self)
        self.rigctl_btn.setToolTip(
            "打开 Hamlib rigctld 控制（通用 CAT 生态，默认 127.0.0.1:4532；"
            "需外部先启动 rigctld）")
        self.rigctl_btn.clicked.connect(self._on_open_rigctl)
        aux_row.addWidget(self.rigctl_btn)
        aux_row.addStretch(1)
        root.addLayout(aux_row)

        self.status_label = QLabel("未连接。选择串口与型号后点「连接」。", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    # ------------------------------------------------------------- helpers
    def _restore_last_choices(self) -> None:
        if _LAST_CHOICES["port"]:
            self.port_combo.setCurrentText(_LAST_CHOICES["port"])
        idx = self.model_combo.findData(_LAST_CHOICES["model"])
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        self.baud_combo.setCurrentText(_LAST_CHOICES["baud"])
        self.civ_edit.setText(_LAST_CHOICES["civ"])
        pidx = self.ptt_combo.findData(_LAST_CHOICES["ptt"])
        if pidx >= 0:
            self.ptt_combo.setCurrentIndex(pidx)

    def _remember_choices(self) -> None:
        _LAST_CHOICES["port"] = self.port_combo.currentText().strip()
        _LAST_CHOICES["model"] = str(self.model_combo.currentData() or "auto")
        _LAST_CHOICES["baud"] = self.baud_combo.currentText()
        _LAST_CHOICES["civ"] = self.civ_edit.text().strip()
        _LAST_CHOICES["ptt"] = str(self.ptt_combo.currentData() or "cat")

    def _selected_port(self) -> str:
        text = self.port_combo.currentText().strip()
        if not text:
            return ""
        # 列表项形如 "COM4: USB-SERIAL CH340 (COM4)"，取冒号前设备名。
        return text.split(":", 1)[0].strip()

    def _parse_civ_addr(self) -> tuple[Optional[int], Optional[str]]:
        text = self.civ_edit.text().strip().lower()
        if not text:
            return None, None
        if text.startswith("0x"):
            text = text[2:]
        try:
            value = int(text, 16)
        except ValueError:
            return None, "CI-V 地址无效：请填十六进制（如 0x88 / 0xE0），或留空自动探测。"
        if not 1 <= value <= 0xFF:
            return None, "CI-V 地址超出范围：应为 0x01–0xFF，或留空自动探测。"
        return value, None

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #d9534f;" if error else "")
        if error:
            _log.debug("radio cat dialog status(error): %s", text)

    def _apply_connected_ui(self, connected: bool) -> None:
        self.connect_btn.setText("断开" if connected else "连接")
        for w in (self.read_freq_btn, self.set_freq_btn, self.set_mode_btn,
                  self.ptt_btn, self.freq_spin, self.mode_combo):
            w.setEnabled(connected)
        for w in (self.model_combo, self.port_combo, self.refresh_ports_btn,
                  self.baud_combo, self.civ_edit, self.ptt_combo):
            w.setEnabled(not connected)

    def _on_refresh_ports_clicked(self) -> None:
        self._refresh_ports(announce=True)

    def _refresh_ports(self, *, announce: bool = False) -> None:
        current = self.port_combo.currentText().strip()
        ports: list[str] = []
        try:
            ports = self._factory().list_ports()
        except Exception as exc:  # noqa: BLE001
            _log.debug("枚举串口失败: %s", exc)
        self.port_combo.clear()
        for item in ports:
            self.port_combo.addItem(str(item), str(item).split(":", 1)[0].strip())
        if current:
            self.port_combo.setCurrentText(current)
        elif self.port_combo.count() == 1:
            self.port_combo.setCurrentIndex(0)
        if announce:
            n = self.port_combo.count()
            self._set_status(
                f"已刷新串口：发现 {n} 个。"
                + ("选择串口后点「连接」；没有你的设备时请检查 USB 线与驱动后重试。"
                   if n else "未发现串口：请插好电台 USB 线、确认驱动已装后点「刷新」重试，或手动输入串口名。"))

    def _set_ptt_button(self, on: bool) -> None:
        self._ptt_on = on
        self.ptt_btn.setText("停止发射（PTT 关）" if on else "发射（PTT 开）")

    # -------------------------------------------------------------- actions
    def _on_open_rigctl(self) -> None:
        try:
            from desktop.rigctl_dialog import open_rigctl_dialog
        except ImportError:  # 裸导入 desktop 目录上下文
            from rigctl_dialog import open_rigctl_dialog
        open_rigctl_dialog(self)
        self._set_status("已打开「Hamlib rigctld 控制」（需外部先启动 rigctld 再连接）")

    def _on_open_audio_record(self) -> None:
        try:
            from desktop.audio_record_dialog import open_audio_record_dialog
        except ImportError:  # 裸导入 desktop 目录上下文
            from audio_record_dialog import open_audio_record_dialog
        open_audio_record_dialog(self)
        self._set_status("已打开「声卡输入录音」（与 CAT 串口独立；关闭录音窗口不影响连接）")

    def _on_connect(self) -> None:
        if self._radio is not None:
            self._disconnect()
            return
        port = self._selected_port()
        if not port:
            self._set_status(
                "连接失败：未选择串口。下一步：插好电台 USB 线后点「刷新」，"
                "在下拉框选择或手动输入对应串口（如 COM4）。", error=True)
            return
        civ_addr, civ_err = self._parse_civ_addr()
        if civ_err:
            self._set_status(civ_err, error=True)
            return
        model_key = str(self.model_combo.currentData() or "auto")
        ptt_method = str(self.ptt_combo.currentData() or "cat")
        baud = int(self.baud_combo.currentText())
        self._remember_choices()
        try:
            radio = self._factory(
                port=port, baudrate=baud, model=model_key,
                civ_addr=civ_addr, ptt_method=ptt_method)
        except Exception as exc:  # noqa: BLE001
            _log.debug("创建 RadioCAT 失败: %s", exc)
            self._set_status(
                "连接失败：无法初始化电台串口控制。下一步：重新安装完整串口依赖后重试。",
                error=True)
            return
        self._set_status(f"正在连接 {port}（{baud} bps）…")
        try:
            ok = bool(radio.connect(port=port, baudrate=baud, model=model_key))
        except Exception as exc:  # noqa: BLE001
            _log.debug("RadioCAT.connect 异常: %s", exc)
            ok = False
        if not ok:
            try:
                radio.disconnect()
            except Exception:  # noqa: BLE001
                pass
            hint = ("确认电台已开机、USB/CH342 驱动正常、串口未被其他软件占用、"
                    "波特率与 CI-V 地址正确后重试")
            if model_key in _UNTESTED_MODELS:
                hint += "；协谷 G106C 可尝试留空或填 0x88 / 0xE0（协议兼容实现，未真机验证）"
            self._set_status("连接失败：串口打不开或电台未应答。下一步：" + hint,
                             error=True)
            return
        self._radio = radio
        self._set_ptt_button(False)
        self._apply_connected_ui(True)
        desc = str(RadioCAT.RADIO_MODELS.get(model_key, {}).get("desc") or model_key)
        self._conn_desc = f"{desc} @ {port}（{baud} bps）"
        self._set_status(f"已连接：{self._conn_desc}")
        self._on_read_frequency()

    def _disconnect(self) -> None:
        radio = self._radio
        self._radio = None
        if radio is not None:
            if self._ptt_on:
                try:
                    radio.set_ptt(False)
                except Exception:  # noqa: BLE001
                    pass
            try:
                radio.disconnect()
            except Exception as exc:  # noqa: BLE001
                _log.debug("RadioCAT.disconnect 异常: %s", exc)
        self._set_ptt_button(False)
        self._apply_connected_ui(False)
        self._conn_desc = ""
        self._set_status("已断开串口。")

    def _on_read_frequency(self) -> None:
        if self._radio is None:
            self._set_status("未连接。下一步：先选择串口并点「连接」。", error=True)
            return
        try:
            freq = self._radio.get_frequency()
        except Exception as exc:  # noqa: BLE001
            _log.debug("CAT 读频异常: %s", exc)
            freq = None
        if freq is None:
            self._set_status(
                "读取频率失败：电台无应答。下一步：检查串口线与 CI-V 地址后断开重连；"
                "G106C 可尝试地址 0x88 或 0xE0。", error=True)
            return
        self.freq_spin.setValue(freq / 1e6)
        prefix = f"已连接：{self._conn_desc}；" if self._conn_desc else ""
        self._set_status(f"{prefix}当前频率 {freq / 1e6:.6f} MHz")

    def _on_set_frequency(self) -> None:
        if self._radio is None:
            self._set_status("未连接。下一步：先选择串口并点「连接」。", error=True)
            return
        freq_hz = int(round(self.freq_spin.value() * 1e6))
        try:
            ok = bool(self._radio.set_frequency(freq_hz))
        except Exception as exc:  # noqa: BLE001
            _log.debug("CAT 写频异常: %s", exc)
            ok = False
        if not ok:
            self._set_status(
                "设置频率失败：电台拒绝或无应答。下一步：确认该频率在电台允许的"
                "波段/模式下，并检查 CI-V 地址后重试。", error=True)
            return
        self._set_status(f"已设置频率 {freq_hz / 1e6:.6f} MHz")

    def _on_set_mode(self) -> None:
        if self._radio is None:
            self._set_status("未连接。下一步：先选择串口并点「连接」。", error=True)
            return
        mode = self.mode_combo.currentText()
        try:
            ok = bool(self._radio.set_mode(mode))
        except Exception as exc:  # noqa: BLE001
            _log.debug("CAT 设模式异常: %s", exc)
            ok = False
        if not ok:
            self._set_status(
                f"设置模式 {mode} 失败：电台拒绝或无应答。下一步：确认该模式被当前"
                "电台支持后重试。", error=True)
            return
        self._set_status(f"已请求模式 {mode}")

    def _on_toggle_ptt(self) -> None:
        if self._radio is None:
            self._set_status("未连接。下一步：先选择串口并点「连接」。", error=True)
            return
        want = not self._ptt_on
        try:
            ok = bool(self._radio.set_ptt(want))
        except Exception as exc:  # noqa: BLE001
            _log.debug("CAT PTT 异常: %s", exc)
            ok = False
        if want:
            if not ok:
                self._set_ptt_button(False)
                self._set_status(
                    "PTT 失败：电台拒绝或无应答。下一步：确认电台处于允许发射状态，"
                    "RTS/DTR 方式需串口线引出对应控制线后重试。", error=True)
                return
            self._set_ptt_button(True)
            self._set_status(
                "已请求发射（PTT 开）。请确认频率/呼号合法，测试后立即点「停止发射」。",
                error=True)
        else:
            self._set_ptt_button(False)
            if ok:
                self._set_status("已停止发射（PTT 关）。")
            else:
                self._set_status(
                    "PTT 释放失败：电台未应答。请立即手动松开 PTT 或关闭电台。",
                    error=True)

    # ------------------------------------------------------------ lifecycle
    def reject(self) -> None:  # noqa: N802 (Qt 命名)
        """Esc / X 取消路径也释放 PTT 与串口（不能只靠 closeEvent）。"""
        self._remember_choices()
        if self._radio is not None:
            self._disconnect()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        self._remember_choices()
        if self._radio is not None:
            self._disconnect()
        super().closeEvent(event)


def open_radio_cat_dialog(parent=None) -> RadioCatDialog:
    """打开（或重新打开）CAT 控制对话框，并挂在父窗口上防提前回收。"""
    old = getattr(parent, "_radio_cat_dialog", None) if parent is not None else None
    if old is not None:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
    dlg = RadioCatDialog(parent)
    if parent is not None:
        parent._radio_cat_dialog = dlg
    dlg.show()
    return dlg
