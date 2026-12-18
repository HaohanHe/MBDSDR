# SPDX-License-Identifier: MIT
"""`sdr_open_iq_file` 不许把构造默认值（2.4MHz / 100MHz）当文件元数据报出来。

背景：`FileIQBackend.__init__` 的 `sample_rate=2_400_000`、`center_freq=100_000_000`
是构造默认值；工具旧实现又把这两个数当参数传进去，于是「文件里没写速率/频点」与
「文件写的就是这两个数」在回执里长得一模一样：
    `采样率: 2.40 MS/s，中心频率: 100.000 MHz`
而 cu8/cf32/cs16/npy/csv 这些裸流本身不带任何速率/频点元数据。

本文件钉住来源可辨：sidecar / wav 头 / 显式传参 → 不出告警；谁都没给 →
`警告: … 是默认值（文件无 sidecar、也未显式传参），不代表真实录制参数`。
"""
from __future__ import annotations

import json
import wave

import numpy as np

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_backend import FileIQBackend


class _Mgr:
    """只实现 open_iq_file/get_active 的最小管理器（与真管理器同签名转发）。"""

    def __init__(self):
        self.backend = None

    def open_iq_file(self, path, sample_rate=None, center_freq=None,
                     loop=True, fmt=None):
        be = FileIQBackend(path, sample_rate, center_freq, loop, fmt)
        if not be.connect():
            self.backend = None
            return None
        self.backend = be
        return be

    def get_active(self):
        return self.backend


def _cu8(path, n=2048):
    raw = np.zeros(n * 2, dtype=np.uint8)
    raw[0::2] = 127
    raw[1::2] = 128
    raw.tofile(path)


def test_no_sidecar_no_args_warns_defaults(tmp_path):
    f = tmp_path / "a.cu8"
    _cu8(f)
    res = mod._tool_open_iq_file(_Mgr(), {"path": str(f)})
    assert res.success is True
    assert "采样率: 2.400 MS/s" in res.content
    assert "警告: " in res.content
    assert "采样率 2.400 MS/s、中心频率 100.000 MHz 是默认值" in res.content
    assert "不代表真实录制参数" in res.content


def test_sidecar_values_are_not_warned(tmp_path):
    f = tmp_path / "b.cu8"
    _cu8(f)
    (tmp_path / "b.cu8.json").write_text(json.dumps({
        "format": "cu8", "sample_rate": 1_024_000.0, "center_freq": 145_000_000.0,
    }), encoding="utf-8")
    res = mod._tool_open_iq_file(_Mgr(), {"path": str(f)})
    assert "采样率: 1.0 MS/s" in res.content or "1.024 MS/s" in res.content
    assert "中心频率: 145.000 MHz" in res.content
    assert "警告" not in res.content


def test_explicit_args_are_not_warned(tmp_path):
    f = tmp_path / "c.cu8"
    _cu8(f)
    res = mod._tool_open_iq_file(_Mgr(), {
        "path": str(f), "sample_rate_hz": 2_000_000, "center_freq_hz": 7_100_000})
    assert "中心频率: 7.100 MHz" in res.content
    assert "警告" not in res.content


def test_wav_header_rate_is_truth_but_freq_warns(tmp_path):
    f = tmp_path / "d.wav"
    with wave.open(str(f), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(48_000)
        wf.writeframes(np.zeros(2048, dtype=np.int16).tobytes())
    res = mod._tool_open_iq_file(_Mgr(), {"path": str(f)})
    assert "采样率: 0.048 MS/s" in res.content
    assert "警告: 中心频率 100.000 MHz 是默认值" in res.content
    assert "采样率" not in res.content.split("警告: ")[1]


def test_playback_info_reports_sources(tmp_path):
    f = tmp_path / "e.cu8"
    _cu8(f)
    be = FileIQBackend(str(f))
    assert be.connect() is True
    info = be.playback_info()
    assert info["sample_rate_source"] == "default"
    assert info["center_freq_source"] == "default"

    be2 = FileIQBackend(str(f), sample_rate=1_000_000)
    assert be2.connect() is True
    info2 = be2.playback_info()
    assert info2["sample_rate_source"] == "explicit"
    assert info2["center_freq_source"] == "default"
