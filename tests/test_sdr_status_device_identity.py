# SPDX-License-Identifier: MIT
"""`sdr_status` 必须说明这份状态是哪台设备的。

背景：多设备切换后，`频率/增益/RSSI` 长得一样，模型分不清 A 的读数还是 B 的。
`_active_device_label(mgr)` 给出「名字（device_id）」；取不到就空串，状态里
不出现该行（不猜、不编）。本文件钉住：
  - 有活跃设备 → 「设备: 名字（device_id）」；
  - 只有名字/只有 id → 照实写；
  - 无活跃设备 / 取属性抛错 → 不出该行。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _active_device_label, _format_status


class _Dev:
    def __init__(self, name="", device_id=""):
        self.name = name
        self.device_id = device_id


class _Backend:
    def __init__(self, device):
        self.device = device


class _Mgr:
    def __init__(self, backend=None, boom=False):
        self._backend = backend
        self._boom = boom

    def get_active(self):
        if self._boom:
            raise RuntimeError("后端正在清理")
        return self._backend


def test_device_line_shows_name_and_id():
    label = _active_device_label(_Mgr(_Backend(_Dev("RTL-SDR", "0"))))
    assert label == "RTL-SDR（0）"
    text = _format_status(SDRStatus(connected=True), "", label)
    assert "设备: RTL-SDR（0）" in text


def test_name_only_or_id_only_is_verbatim():
    assert _active_device_label(_Mgr(_Backend(_Dev("HackRF")))) == "HackRF"
    assert _active_device_label(_Mgr(_Backend(_Dev("", "0")))) == "0"


def test_no_active_backend_has_no_device_line():
    label = _active_device_label(_Mgr(None))
    assert label == ""
    assert "设备:" not in _format_status(SDRStatus(connected=True), "", label)


def test_backend_error_does_not_break_status():
    assert _active_device_label(_Mgr(boom=True)) == ""
