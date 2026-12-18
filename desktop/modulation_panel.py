# SPDX-License-Identifier: MIT
"""
MBDSDR 自动调制识别面板（desktop/modulation_panel.py）
=====================================================

把内核 ``mbdsdr_ai.analysis.modulation_classifier.ModulationClassifier``
接成结果卡片：点「识别信号」→ 从真实后端读 N 个样点 IQ → 规则决策树识别
调制类型/置信度/建议解调链/符号率提示 → 卡片展示。点「应用」自动设置模式+带宽。

红线：
  * 无后端时按钮置灰、显「未连接，无法识别」，绝不造假识别结果。
  * 只读真实 ``read_samples()``；识别失败显示原因，不编造调制类型。
"""
from __future__ import annotations

import time
from typing import Optional

import numpy as np

from constants import DEFAULT_SAMPLE_RATE_HZ
from readouts import format_bandwidth_hz; from themes import font_scale

import logging

logger = logging.getLogger(__name__)

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QPushButton, QLabel,
    QProgressBar, QListWidget, QListWidgetItem, QFormLayout,
)

try:  # pragma: no cover
    from mbdsdr_ai.analysis.modulation_classifier import ModulationClassifier
    _KERNEL_AVAILABLE = True
    _KERNEL_IMPORT_ERR = ""
except Exception as _e:  # noqa: BLE001
    logger.debug("调制识别内核不可用，面板降级: %s", _e)
    ModulationClassifier = None  # type: ignore
    _KERNEL_AVAILABLE = False
    _KERNEL_IMPORT_ERR = str(_e)

try:  # pragma: no cover - 失败消息整形（clean_exc 战役先例），缺失时退化原文
    from mbdsdr_ai.tool_registry import clean_exc as _clean_exc
except Exception as exc:  # noqa: BLE001
    logger.debug("clean_exc 不可用，失败消息退回原文: %s", exc)

    def _clean_exc(e):  # type: ignore[misc]
        return str(e)


# 内核调制名 -> 桌面解调模式 + 默认带宽建议
_MOD_TO_MODE = {
    "FM": ("NFM", 12_500.0),
    "AM": ("AM", 8_000.0),
    "OOK": ("DIG", 20_000.0),
    "ASK": ("DIG", 20_000.0),
    "FSK": ("DIG", 20_000.0),
    "PSK": ("DIG", 20_000.0),
    "QAM": ("DIG", 50_000.0),
    "NOISE": ("NFM", 12_500.0),
    "UNKNOWN": ("NFM", 12_500.0),
}


class _IdentifyWorker(QThread):
    """后台读真 IQ + 识别；无后端直接 failed，不造假。"""

    done = Signal(object)   # ModulationResult 或 dict
    failed = Signal(str)

    def __init__(self, backend, n_samples: int = 16384, parent=None):
        super().__init__(parent)
        self._backend = backend
        self._n = int(n_samples)

    def run(self):
        if not _KERNEL_AVAILABLE:
            self.failed.emit(f"识别内核不可用: {_KERNEL_IMPORT_ERR}")
            return
        be = self._backend
        if be is None or not callable(getattr(be, "read_samples", None)):
            self.failed.emit("未连接 SDR，无法识别")
            return
        try:
            sr = float(be.get_sample_rate())
        except Exception as exc:  # noqa: BLE001
            logger.debug("采样率读取失败，按默认采样率处理: %s", exc)
            sr = float(DEFAULT_SAMPLE_RATE_HZ)
        try:
            iq = be.read_samples(self._n)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"读取 IQ 失败: {_clean_exc(e)}")
            return
        if iq is None or len(iq) < 64:
            self.failed.emit("读取到空 IQ")
            return
        try:
            iq = np.asarray(iq, dtype=np.complex128)
            clf = ModulationClassifier()
            result = clf.classify(iq, sr)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"识别失败: {_clean_exc(e)}")
            return
        self.done.emit(result)


class ModulationPanel(QWidget):
    """自动调制识别结果卡片。"""

    apply_demod_requested = Signal(str, float)  # (mode, bandwidth_hz)
    # 向上层 re-emit 识别结果，供主窗口状态栏回显 / 可选自动切模式。
    done = Signal(object)    # ModulationResult 或 dict
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._backend = None
        self._connected = False
        self._worker: Optional[_IdentifyWorker] = None
        self._last = None  # 最近一次识别结果
        #: 最近一次识别的失败原因。``QThread.finished`` 会在 _on_failed 之后
        #: 调 _refresh_state，若不留这一份，失败文案会立刻被改写成「就绪」，
        #: 用户看到的是「点了没反应」而不是「这次没识别成」。
        self._last_failure: Optional[str] = None
        #: 最近一次识别的终态文案（成功/失败共用）。失败侧有 _last_failure
        #: 兜底，成功侧的「识别完成」此前没有保留字段，
        #: ``QThread.finished`` 触发的 _refresh_state 会把它改写成「就绪」。
        #: 两者都留，刷新只负责回显，不再产生结论。
        self._terminal_status: str = ""
        #: Esc 取消识别：读 IQ/分类那一步不可中断，但结果必须作废，
        #: 不能让用户按了 Esc 之后又跳出一份"识别完成"。
        self._cancel_requested = False
        self._build_ui()
        self._refresh_state()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        box = QGroupBox("自动调制识别 (AMR)")
        v = QVBoxLayout(box)
        row = QHBoxLayout()
        self.identify_btn = QPushButton("识别信号")
        self.identify_btn.clicked.connect(self._on_identify_clicked)
        row.addWidget(self.identify_btn)
        row.addStretch()
        v.addLayout(row)

        self.mod_label = QLabel("--")
        self.mod_label.setAlignment(Qt.AlignCenter)
        f = self.mod_label.font()
        f.setPointSizeF(22 * font_scale())
        f.setBold(True)
        self.mod_label.setFont(f)
        v.addWidget(self.mod_label)

        conf_row = QHBoxLayout()
        conf_row.addWidget(QLabel("置信度"))
        self.conf_bar = QProgressBar()
        self.conf_bar.setRange(0, 100)
        self.conf_bar.setValue(0)
        # 没有识别结果时不能显示 "0%"：0% 是一个**测量值**（"识别了但完全没
        # 把握"），与"还没识别/未连接"是两件事。空态统一显示 "—"。
        self.conf_bar.setFormat("—")
        conf_row.addWidget(self.conf_bar, stretch=1)
        self.conf_val = QLabel("--")
        conf_row.addWidget(self.conf_val)
        v.addLayout(conf_row)

        form = QFormLayout()
        self.bw_label = QLabel("--")
        self.sr_hint_label = QLabel("--")
        form.addRow("建议带宽", self.bw_label)
        form.addRow("符号率提示", self.sr_hint_label)
        v.addLayout(form)

        v.addWidget(QLabel("建议解调链（点击应用）"))
        self.suggest_list = QListWidget()
        # itemActivated = 双击或回车：键盘用户按回车即可应用建议解调链。
        self.suggest_list.itemActivated.connect(self._on_apply_clicked)
        # 空态占位：未识别时右侧是一整块 250px 的无字黑框，看着像加载失败。
        self.suggest_hint = QLabel("识别成功后在这里列出\n可双击应用的解调链")
        self.suggest_hint.setObjectName("hintLabel")
        self.suggest_hint.setAlignment(Qt.AlignCenter)
        self.suggest_hint.setWordWrap(True)
        v.addWidget(self.suggest_hint, stretch=1)
        v.addWidget(self.suggest_list, stretch=1)
        self.suggest_list.setVisible(False)

        self.apply_btn = QPushButton("应用该解调链")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._on_apply_clicked)
        v.addWidget(self.apply_btn)

        self.status_label = QLabel("未连接")
        self.status_label.setObjectName("hintLabel")
        v.addWidget(self.status_label)
        root.addWidget(box, stretch=1)

    # ------------------------------------------------------------ 外部接线
    def set_backend(self, backend):
        self._backend = backend
        self._refresh_state()

    def set_sdr_connected(self, connected: bool):
        self._connected = bool(connected)
        self._refresh_state()

    def _refresh_state(self):
        ready = bool(self._connected and self._backend is not None
                     and _KERNEL_AVAILABLE)
        working = self._worker is not None and self._worker.isRunning()
        self.identify_btn.setEnabled(ready and not working)
        if not _KERNEL_AVAILABLE:
            self.identify_btn.setToolTip("识别内核不可用，暂时无法识别")
        elif not self._connected or self._backend is None:
            self.identify_btn.setToolTip("未连接 SDR，无法识别；先连接设备")
        elif working:
            self.identify_btn.setToolTip(
                "正在识别…请稍候，完成后会在下方列出建议解调链")
        else:
            self.identify_btn.setToolTip(
                "识别当前信号的调制方式，结果与建议解调链会列在下方")
        if not ready:
            # 断开后「应用」必须一起置灰：旧识别结果还在，但后端已不在，
            # 点「应用」只会回一句"已应用解调"——那是假应用。
            self.apply_btn.setEnabled(False)
        if not ready:
            self.apply_btn.setToolTip(
                "未连接 SDR，无法应用；先连接设备并识别信号")
        elif working:
            self.apply_btn.setToolTip(
                "正在识别…请稍候，识别完成后才能应用解调链")
        elif self.apply_btn.isEnabled():
            self.apply_btn.setToolTip(
                "应用当前识别到的解调链（先看下方预览）")
        else:
            self.apply_btn.setToolTip(
                "先点「识别信号」得到结果后才能应用")
        if not _KERNEL_AVAILABLE:
            self.status_label.setText("识别内核不可用")
        elif not ready:
            self.status_label.setText("未连接，无法识别")
        elif working:
            self.status_label.setText("识别中…，请稍候")
        elif self._last_failure:
            # 失败文案必须留在明面上：先说没做成什么，再说现在能做什么。
            self.status_label.setText(self._failure_text())
        else:
            # 终态（识别完成 / 识别没有完成）只在这里回显：
            # 线程结束后的刷新不得把它改写成「就绪」。
            self.status_label.setText(
                self._terminal_status or "就绪：对准信号后点「识别信号」")

    def _failure_text(self) -> str:
        """失败落地文案（唯一一份，_on_failed 与 _refresh_state 共用）。"""
        return (f"识别没有完成：{self._last_failure}。"
                "现在可以：确认设备已连接、调好频率后点「识别信号」重试。")

    # ------------------------------------------------------------------ slots
    def cancel_identify(self) -> bool:
        """取消进行中的识别；返回 True 表示确有一轮识别被取消。

        QThread 里是同步读 IQ + 分类，无法从外部中断；这里只保证
        结果作废、按钮立刻恢复，迟到结果不会覆盖「已取消」的结论。
        """
        w = self._worker
        if w is None or not w.isRunning():
            return False
        self._cancel_requested = True
        self._last_failure = None
        self._terminal_status = "已取消识别（本次结果作废）"
        self.status_label.setText(self._terminal_status)
        self.identify_btn.setEnabled(True)
        return True

    def _on_identify_clicked(self):
        if self._worker is not None and self._worker.isRunning():
            # 已在识别：幂等忽略重复点击，但必须留下可见反馈——
            # 静默 return 会让用户以为是「点了没反应」。
            self.status_label.setText("识别中…，请稍候")
            return
        self.status_label.setText("识别中…，请稍候")
        self._cancel_requested = False  # 新一轮识别，上一轮的取消标记作废
        self._last_failure = None  # 新一轮识别开始，上一次的失败结论作废
        self._terminal_status = ""  # 上一轮的终态（含「识别完成」）也作废
        self.identify_btn.setEnabled(False)
        # 新一轮识别先把上一轮的数字清成 "—"：识别中点着上一条的
        # 「95% NFM」会被读成当前信号的结果，属于拿旧读数冒充实时。
        self.conf_bar.setFormat("—")
        self.conf_bar.setValue(0)
        self.conf_val.setText("--")
        self.mod_label.setText("--")
        self.bw_label.setText("--")
        self.sr_hint_label.setText("--")
        self.suggest_list.clear()
        self.suggest_list.setVisible(False)
        self.suggest_hint.setVisible(True)
        self.apply_btn.setEnabled(False)
        self._worker = _IdentifyWorker(self._backend, parent=self)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._refresh_state)
        self._worker.start()

    def _on_done(self, result):
        if self._cancel_requested:
            # Esc 已取消：迟到结果作废，不能把卡片重新填成"识别完成"
            self._cancel_requested = False
            self.status_label.setText(self._terminal_status)
            return
        self._last = result
        mod = getattr(result, "modulation", "?")
        conf = float(getattr(result, "confidence", 0.0))
        bw = float(getattr(result, "bandwidth", 0.0))
        sym = getattr(result, "symbol_rate_hint", None)
        suggestions = list(getattr(result, "suggestions", []) or [])

        self.mod_label.setText(str(mod))
        self.conf_bar.setFormat("%p%")
        self.conf_bar.setValue(int(conf * 100))
        self.conf_val.setText(f"{conf*100:.0f}%")
        self.bw_label.setText(format_bandwidth_hz(bw, zero_text="--"))
        self.sr_hint_label.setText(
            f"{sym/1e3:.1f} kBd" if sym else "--")
        self.suggest_list.clear()
        for s in suggestions:
            self.suggest_list.addItem(QListWidgetItem(str(s)))
        has_suggest = bool(suggestions)
        self.suggest_list.setVisible(has_suggest)
        self.suggest_hint.setVisible(not has_suggest)
        self.apply_btn.setEnabled(True)
        self._last_failure = None
        self._terminal_status = "识别完成"
        self.status_label.setText(self._terminal_status)
        self.done.emit(result)

    def _on_failed(self, msg: str):
        if self._cancel_requested:
            self._cancel_requested = False
            self.status_label.setText(self._terminal_status)
            return
        # 失败必须落地成「看得见的结论 + 可做的下一步」，不能只写进一行
        # 随后又被 QThread.finished → _refresh_state 覆盖回「就绪」。
        self._last_failure = str(msg)
        self._terminal_status = self._failure_text()
        self.status_label.setText(self._terminal_status)
        self.apply_btn.setEnabled(False)
        self.failed.emit(msg)

    def _on_apply_clicked(self, *_):
        if self._last is None:
            return
        mod = getattr(self._last, "modulation", "UNKNOWN")
        bw = float(getattr(self._last, "bandwidth", 0.0))
        mode, default_bw = _MOD_TO_MODE.get(mod, ("NFM", 12_500.0))
        # 带宽建议：内核估出的占用带宽非空则用它，否则用模式默认值
        apply_bw = bw if bw and bw > 100 else default_bw
        # 强 FM 且带宽 > 100 kHz → 大概率 WFM 广播
        if mod == "FM" and bw > 100_000:
            mode = "WFM"
        self.apply_demod_requested.emit(mode, float(apply_bw))
        self.status_label.setText(f"已请求应用：{mode} / {apply_bw/1e3:.1f} kHz")
