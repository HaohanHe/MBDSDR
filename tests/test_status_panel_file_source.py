# SPDX-License-Identifier: MIT
"""状态面板要按 status 的来源字段标出「文件元数据 / 默认值」，不能一律写「设定值」。

背景：面板的频率行固定用「设定值」、采样率行固定用「设备报告」。对 IQ 文件回放源
这两个都不成立——频率来自 sidecar 或构造默认值，采样率也可能只是 2.4 MS/s 默认值。
`sdr_status` 工具面已按 `frequency_source`/`sample_rate_source` 分四类标注，面板
（读同一份 status）不跟就是同一条红线在第二个入口漏。

本文件钉住（offscreen）：
  - 文件源 default → 面板写「默认值，非文件元数据」；
  - 文件源 sidecar → 「文件元数据」；wav_header → 「wav 头」；explicit → 「打开时指定」；
  - 设备侧来源不变：request → 「设定值」、readback → 「设备报告」、空 → 旧标签。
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

from PySide6.QtWidgets import QApplication  # noqa: E402

from desktop.status_panel import StatusPanel  # noqa: E402
from mbdsdr_ai.sdr_status import SDRStatus  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


class _Backend:
    def __init__(self, status):
        self._status = status

    def get_status(self):
        return self._status


def _panel(status):
    panel = StatusPanel()
    panel.update_from_backend(_Backend(status))
    return panel


def test_file_defaults_are_not_reported_as_device():
    panel = _panel(SDRStatus(
        connected=True, frequency_hz=100_000_000.0, sample_rate_hz=2_400_000.0,
        frequency_source="default", sample_rate_source="default"))
    assert panel.rx_freq.text() == "100.000000 MHz（默认值，非文件元数据）"
    assert panel.rx_srate.text() == "2.400 MS/s（默认值，非文件元数据）"
    assert "设备报告" not in panel.rx_srate.text()


def test_file_sidecar_is_labelled_as_metadata():
    panel = _panel(SDRStatus(
        connected=True, frequency_hz=145_000_000.0, sample_rate_hz=1_024_000.0,
        frequency_source="sidecar", sample_rate_source="sidecar"))
    assert panel.rx_freq.text() == "145.000000 MHz（文件元数据）"
    assert panel.rx_srate.text() == "1.024 MS/s（文件元数据）"


def test_wav_header_rate_and_explicit_freq():
    panel = _panel(SDRStatus(
        connected=True, frequency_hz=7_100_000.0, sample_rate_hz=48_000.0,
        frequency_source="explicit", sample_rate_source="wav_header"))
    assert panel.rx_srate.text() == "0.048 MS/s（wav 头）"
    assert panel.rx_freq.text() == "7.100000 MHz（打开时指定）"


def test_device_sources_stay_unchanged():
    panel = _panel(SDRStatus(connected=True, frequency_hz=98_000_000.0,
                             sample_rate_hz=2_400_000.0,
                             frequency_source="request"))
    assert panel.rx_freq.text() == "98.000000 MHz（设定值）"
    assert panel.rx_srate.text() == "2.400 MS/s（设备报告）"

    panel = _panel(SDRStatus(connected=True, frequency_hz=98_000_000.0,
                             sample_rate_hz=2_400_000.0,
                             frequency_source="readback"))
    assert panel.rx_freq.text() == "98.000000 MHz（设备报告）"


def test_signal_group_frequency_uses_same_source():
    panel = _panel(SDRStatus(connected=True, frequency_hz=100_000_000.0,
                             frequency_source="default"))
    assert panel.freq_value.text() == "100.000000 MHz（默认值，非文件元数据）"
