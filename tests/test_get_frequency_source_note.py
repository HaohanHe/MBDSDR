# SPDX-License-Identifier: MIT
"""`sdr_get_frequency` 的读数必须带来源，不能只给一个裸数字。

背景：`sdr_status` 早已按 `frequency_source` 注明「请求值 / 设备回读 / 文件元数据 /
默认值」，但同一个频率在 `sdr_get_frequency` 里是裸的
`当前频率: 100000000 Hz (100.000 MHz)`——对 IQ 文件回放源的默认值、或只下发未回执
的请求值，模型都会当成「设备实测」。

本文件钉住：四种来源各带对应注记；来源未知（空串）不加注；未连接仍如实报错。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_status import SDRStatus


class _Backend:
    def __init__(self, freq=98_000_000.0, source=""):
        self.status = SDRStatus(connected=True, frequency_hz=freq,
                                frequency_source=source)

    def get_frequency(self):
        return self.status.frequency_hz


class _Mgr:
    def __init__(self, backend):
        self._backend = backend

    def get_active(self):
        return self._backend


def _text(source):
    return mod._get_frequency_result(_Mgr(_Backend(source=source))).content


def test_request_value_is_labelled_not_readback():
    text = _text("request")
    assert text.startswith("当前频率: 98000000 Hz (98.000 MHz)")
    assert "（请求值，设备未回执）" in text


def test_readback_is_labelled_as_device():
    assert "（设备回读）" in _text("readback")


def test_file_source_labels():
    assert "（文件元数据）" in _text("sidecar")
    assert "（默认值，非文件元数据）" in _text("default")


def test_unknown_source_has_no_note():
    text = _text("")
    assert text == "当前频率: 98000000 Hz (98.000 MHz)"


def test_not_connected_is_still_an_error():
    res = mod._get_frequency_result(_Mgr(None))
    assert res.success is False
    assert res.content.startswith("错误: ")
    assert res.error == "not_connected"
