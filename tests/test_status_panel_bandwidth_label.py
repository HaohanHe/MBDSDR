# SPDX-License-Identifier: MIT
"""状态面板的带宽行必须写「硬件带宽」，因为读数是设备射频带宽。

背景：`SDRStatus.bandwidth_hz` 是 `set_bandwidth` 下发的**设备射频带宽**
（0=自动），面板却把它标成「解调带宽:」——与解调/VFO 带宽（`desktop/mode_registry`
那套、`main_window._vfo_bw`）同名不同物。控制面板的 tooltip 早就写明两者不同，
面板标签与 AI 回执（`sdr_status` 的「硬件带宽:」）必须同一叫法。
本文件钉住（offscreen）：
  - 射频带宽行的标签是「硬件带宽:」，不再出现「解调带宽:」；
  - 读数仍按 readouts 口径：2.4 MHz → 2.400 MHz，0 → 自动（不写 0 Hz）。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from desktop.status_panel import StatusPanel  # noqa: E402
from mbdsdr_ai.sdr_status import SDRStatus  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


def _labels(panel):
    return [w.text() for w in panel.findChildren(QLabel)]


def test_bandwidth_row_is_labelled_hardware():
    panel = StatusPanel()
    texts = _labels(panel)
    assert "硬件带宽:" in texts
    assert "解调带宽:" not in texts


def test_value_still_uses_single_formatter():
    class _Backend:
        def __init__(self, status):
            self._status = status

        def get_status(self):
            return self._status

    panel = StatusPanel()
    panel.update_from_backend(
        _Backend(SDRStatus(connected=True, bandwidth_hz=2_400_000)))
    assert panel.rx_bw.text().startswith("2.400 MHz")

    panel.update_from_backend(
        _Backend(SDRStatus(connected=True, bandwidth_hz=0)))
    assert panel.rx_bw.text().startswith("自动")
