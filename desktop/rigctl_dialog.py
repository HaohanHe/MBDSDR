# SPDX-License-Identifier: MIT
"""Hamlib ``rigctld`` 电台控制对话框（通用 CAT 生态桥）。

通过本机/局域网运行的 Hamlib rigctld（默认 127.0.0.1:4532）的文本协议控制
电台：一次覆盖 rigctld 支持的 Icom/Yaesu/Kenwood/Elecraft/Xiegu 等型号，也能
与 WSJT-X / FLRig / fldigi 共用同一 rigctld。通信全部委托给
``mbdsdr_ai.rigctl.RigCtlClient``；连接失败/超时/非 0 RPRT 都显示中文原因
与下一步，绝不假装成功。
"""
from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from mbdsdr_ai.rigctl import (
    DEFAULT_RIGCTLD_HOST, DEFAULT_RIGCTLD_PORT, RigCtlClient, RigCtlError,
)

_log = logging.getLogger(__name__)
__all__ = ["RigCtlDialog", "open_rigctl_dialog"]

_MODES = ("USB", "LSB", "CW", "CWR", "AM", "FM", "RTTY", "DIGU", "DIGL")

#: 本次运行内记住上次使用的 rigctld 主机/端口，重开对话框无需重填。
_LAST_ENDPOINT = {"host": DEFAULT_RIGCTLD_HOST, "port": DEFAULT_RIGCTLD_PORT}


class RigCtlDialog(QDialog):
    """rigctld 控制：连接、读/设频率、设模式、PTT 收发。"""

    def __init__(self, parent=None, client_factory=RigCtlClient):
        super().__init__(parent)
        self._factory = client_factory
        self._client = None
        self._ptt_on = False
        self._conn_desc = ""
        self.setWindowTitle("Hamlib rigctld 控制")
        self.setMinimumWidth(470)
        self._build_ui()
        self._apply_connected_ui(False)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hint = QLabel(
            "通过 Hamlib rigctld 控制电台（默认 127.0.0.1:4532）。"
            "请先在外部启动 rigctld -m <型号> -r <串口>；本窗口不会自动启动它。"
            "发射前请确认频率与操作许可，测试后立即松开 PTT。")
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        host_row = QHBoxLayout()
        self.host_edit = QLineEdit(_LAST_ENDPOINT["host"], self)
        self.host_edit.setPlaceholderText("127.0.0.1 或 rigctld 主机地址")
        host_row.addWidget(self.host_edit, 2)
        self.port_spin = QSpinBox(self)
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(int(_LAST_ENDPOINT["port"]))
        host_row.addWidget(self.port_spin, 1)
        form.addRow("rigctld 主机 / 端口", host_row)
        root.addLayout(form)

        conn_row = QHBoxLayout()
        self.connect_btn = QPushButton("连接", self)
        self.connect_btn.setToolTip("连接 rigctld 并读取当前频率；失败会给出下一步提示")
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
        self.read_freq_btn.setToolTip("连接后可用：向 rigctld 读取当前频率")
        self.read_freq_btn.clicked.connect(self._on_read_frequency)
        freq_row.addWidget(self.read_freq_btn)
        self.set_freq_btn = QPushButton("设置频率", self)
        self.set_freq_btn.setToolTip("连接后可用：经 rigctld 写频率并检查 RPRT")
        self.set_freq_btn.clicked.connect(self._on_set_frequency)
        freq_row.addWidget(self.set_freq_btn)
        root.addLayout(freq_row)

        mode_row = QHBoxLayout()
        self.mode_combo = QComboBox(self)
        for m in _MODES:
            self.mode_combo.addItem(m)
        mode_row.addWidget(self.mode_combo, 1)
        self.read_mode_btn = QPushButton("读取模式", self)
        self.read_mode_btn.setToolTip("连接后可用：向 rigctld 读取当前模式与通带并回填")
        self.read_mode_btn.clicked.connect(self._on_read_mode)
        mode_row.addWidget(self.read_mode_btn)
        self.set_mode_btn = QPushButton("设置模式", self)
        self.set_mode_btn.setToolTip("连接后可用：经 rigctld 写模式并检查 RPRT")
        self.set_mode_btn.clicked.connect(self._on_set_mode)
        mode_row.addWidget(self.set_mode_btn)
        self.read_ptt_btn = QPushButton("读取 PTT", self)
        self.read_ptt_btn.setToolTip("连接后可用：读取电台当前发射状态并同步按钮")
        self.read_ptt_btn.clicked.connect(self._on_read_ptt)
        mode_row.addWidget(self.read_ptt_btn)
        self.ptt_btn = QPushButton("发射（PTT 开）", self)
        self.ptt_btn.setToolTip("连接后可用：切 PTT；断开或关窗会尝试释放")
        self.ptt_btn.clicked.connect(self._on_toggle_ptt)
        mode_row.addWidget(self.ptt_btn)
        root.addLayout(mode_row)

        self.status_label = QLabel("未连接。填写 rigctld 主机/端口后点「连接」。", self)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    # ------------------------------------------------------------- helpers
    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #d9534f;" if error else "")

    def _apply_connected_ui(self, connected: bool) -> None:
        self.connect_btn.setText("断开" if connected else "连接")
        for w in (self.read_freq_btn, self.set_freq_btn, self.read_mode_btn,
                  self.set_mode_btn, self.read_ptt_btn, self.ptt_btn,
                  self.freq_spin, self.mode_combo):
            w.setEnabled(connected)
        for w in (self.host_edit, self.port_spin):
            w.setEnabled(not connected)

    def _set_ptt_button(self, on: bool) -> None:
        self._ptt_on = on
        self.ptt_btn.setText("停止发射（PTT 关）" if on else "发射（PTT 开）")

    def _err_text(self, exc: Exception) -> str:
        if isinstance(exc, RigCtlError):
            return exc.message
        _log.debug("rigctld 对话框异常: %s", exc)
        return ("rigctld 通信异常。下一步：确认 rigctld 仍在运行、主机/端口正确后重新连接。")

    # -------------------------------------------------------------- actions
    def _on_connect(self) -> None:
        if self._client is not None:
            self._disconnect()
            return
        host = self.host_edit.text().strip() or DEFAULT_RIGCTLD_HOST
        port = int(self.port_spin.value())
        _LAST_ENDPOINT["host"] = host
        _LAST_ENDPOINT["port"] = port
        try:
            client = self._factory(host=host, port=port)
        except Exception as exc:  # noqa: BLE001
            self._set_status(
                "连接失败：无法初始化 rigctld 客户端。下一步：检查程序完整性后重试。",
                error=True)
            return
        try:
            client.connect()
        except Exception as exc:  # noqa: BLE001
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            self._set_status("连接失败：" + self._err_text(exc), error=True)
            return
        self._client = client
        self._set_ptt_button(False)
        self._apply_connected_ui(True)
        self._conn_desc = f"rigctld：{host}:{port}"
        self._set_status(f"已连接 {self._conn_desc}")
        self._on_read_frequency()

    def _disconnect(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            if self._ptt_on:
                try:
                    client.set_ptt(False)
                except Exception:  # noqa: BLE001
                    pass
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        self._set_ptt_button(False)
        self._apply_connected_ui(False)
        self._conn_desc = ""
        self._set_status("已断开 rigctld。")

    def _need_client(self) -> bool:
        if self._client is None:
            self._set_status("未连接。下一步：先点「连接」连上 rigctld 再操作。", error=True)
            return False
        return True

    def _on_read_frequency(self) -> None:
        if not self._need_client():
            return
        try:
            hz = self._client.get_frequency()
        except Exception as exc:  # noqa: BLE001
            self._set_status("读取频率失败：" + self._err_text(exc), error=True)
            return
        self.freq_spin.setValue(hz / 1e6)
        prefix = f"已连接 {self._conn_desc}；" if self._conn_desc else ""
        self._set_status(f"{prefix}当前频率 {hz / 1e6:.6f} MHz")

    def _on_set_frequency(self) -> None:
        if not self._need_client():
            return
        hz = int(round(self.freq_spin.value() * 1e6))
        try:
            self._client.set_frequency(hz)
        except Exception as exc:  # noqa: BLE001
            self._set_status("设置频率失败：" + self._err_text(exc), error=True)
            return
        self._set_status(f"已设置频率 {hz / 1e6:.6f} MHz")

    def _on_read_mode(self) -> None:
        if not self._need_client():
            return
        try:
            mode, passband = self._client.get_mode()
        except Exception as exc:  # noqa: BLE001
            self._set_status("读取模式失败：" + self._err_text(exc), error=True)
            return
        idx = self.mode_combo.findText(mode)
        if idx >= 0:
            self.mode_combo.setCurrentIndex(idx)
        self._set_status(f"当前模式 {mode}（通带 {passband} Hz）")

    def _on_set_mode(self) -> None:
        if not self._need_client():
            return
        mode = self.mode_combo.currentText()
        try:
            self._client.set_mode(mode)
        except Exception as exc:  # noqa: BLE001
            self._set_status("设置模式失败：" + self._err_text(exc), error=True)
            return
        self._set_status(f"已请求模式 {mode}")

    def _on_read_ptt(self) -> None:
        if not self._need_client():
            return
        try:
            on = bool(self._client.get_ptt())
        except Exception as exc:  # noqa: BLE001
            self._set_status("读取 PTT 失败：" + self._err_text(exc), error=True)
            return
        self._set_ptt_button(on)
        self._set_status(
            "当前 PTT：发射（TX）——测试后请立即松开" if on else "当前 PTT：接收（RX）",
            error=on)

    def _on_toggle_ptt(self) -> None:
        if not self._need_client():
            return
        want = not self._ptt_on
        try:
            self._client.set_ptt(want)
        except Exception as exc:  # noqa: BLE001
            self._set_ptt_button(False)
            self._set_status(
                ("PTT 失败：" if want else "PTT 释放失败：") + self._err_text(exc),
                error=True)
            return
        self._set_ptt_button(want)
        if want:
            self._set_status(
                "已请求发射（PTT 开）。请确认频率/呼号合法，测试后立即点「停止发射」。",
                error=True)
        else:
            self._set_status("已停止发射（PTT 关）。")

    # ------------------------------------------------------------ lifecycle
    def reject(self) -> None:  # noqa: N802 (Qt 命名)
        """Esc / X 取消路径也释放 PTT 与 rigctld 连接。"""
        host = self.host_edit.text().strip() or DEFAULT_RIGCTLD_HOST
        _LAST_ENDPOINT["host"] = host
        _LAST_ENDPOINT["port"] = int(self.port_spin.value())
        if self._client is not None:
            self._disconnect()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        host = self.host_edit.text().strip() or DEFAULT_RIGCTLD_HOST
        _LAST_ENDPOINT["host"] = host
        _LAST_ENDPOINT["port"] = int(self.port_spin.value())
        if self._client is not None:
            self._disconnect()
        super().closeEvent(event)


def open_rigctl_dialog(parent=None) -> RigCtlDialog:
    """打开（或重新打开）rigctld 控制对话框。"""
    old = getattr(parent, "_rigctl_dialog", None) if parent is not None else None
    if old is not None:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
    dlg = RigCtlDialog(parent)
    if parent is not None:
        parent._rigctl_dialog = dlg
    dlg.show()
    return dlg
