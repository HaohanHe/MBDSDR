# SPDX-License-Identifier: MIT
"""`sdr_status` 要标出文件回放源的采样率/频率是元数据还是默认值。

背景：`FileIQBackend` 对裸 cu8/cf32/cs16/npy/csv 没有 rate/freq 可读，内部按构造
默认值 2.4 MS/s / 100 MHz 工作。上一轮把 `open_iq_file` 的回执修诚实了，但
`sdr_status`（以及读 status 的桌面面板）看到的仍是 `频率: 100.000 MHz` /
`采样率: 2.400 MS/s`，看不出这是默认值——同一条红线换个入口又漏一次。

本文件钉住：文件源的四类来源（sidecar / wav_header / explicit / default）在状态
文本里各有一句注记；设备源（来源空串）不被加注。
"""
from __future__ import annotations

import json
import wave

import numpy as np

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_backend import FileIQBackend
from mbdsdr_ai.sdr_status import SDRStatus


def _cu8(path, n=2048):
    raw = np.zeros(n * 2, dtype=np.uint8)
    raw[0::2] = 127
    raw[1::2] = 128
    raw.tofile(path)


def _status_of(be):
    assert be.connect() is True
    return mod._format_status(be.status)


def test_defaults_are_labelled_in_status(tmp_path):
    f = tmp_path / "a.cu8"
    _cu8(f)
    text = _status_of(FileIQBackend(str(f)))
    assert "频率: 100.000 MHz（默认值，非文件元数据）" in text
    assert "采样率: 2.400 MS/s（默认值，非文件元数据）" in text


def test_sidecar_values_are_labelled_as_file_metadata(tmp_path):
    f = tmp_path / "b.cu8"
    _cu8(f)
    (tmp_path / "b.cu8.json").write_text(json.dumps({
        "format": "cu8", "sample_rate": 1_024_000.0, "center_freq": 145_000_000.0,
    }), encoding="utf-8")
    text = _status_of(FileIQBackend(str(f)))
    assert "频率: 145.000 MHz（文件元数据）" in text
    assert "采样率: 1.024 MS/s（文件元数据）" in text
    assert "默认值" not in text


def test_wav_header_rate_is_labelled_but_freq_default(tmp_path):
    f = tmp_path / "c.wav"
    with wave.open(str(f), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(48_000)
        wf.writeframes(np.zeros(2048, dtype=np.int16).tobytes())
    text = _status_of(FileIQBackend(str(f)))
    assert "采样率: 0.048 MS/s（wav 头）" in text
    assert "频率: 100.000 MHz（默认值，非文件元数据）" in text


def test_explicit_args_are_labelled(tmp_path):
    f = tmp_path / "d.cu8"
    _cu8(f)
    text = _status_of(FileIQBackend(str(f), sample_rate=2_000_000,
                                    center_freq=7_100_000))
    assert "频率: 7.100 MHz（打开时显式指定）" in text
    assert "采样率: 2.000 MS/s（打开时显式指定）" in text


def test_device_status_has_no_file_notes():
    text = mod._format_status(SDRStatus(connected=True))
    assert "文件元数据" not in text
    assert "默认值，非" not in text
    assert "采样率: —" in text
