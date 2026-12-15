# SPDX-License-Identifier: MIT
"""分析录制文件：sidecar 缺失/缺键时不许静默按默认值出报告。

背景：`_analyze_recording` 旧实现 `metadata.get("sample_rate_hz", 2400000.0)` 与
`metadata.get("center_hz", 0.0)`——
  - 没有 sidecar 时（外部工具录的、或本仓 sidecar 写失败）**一句提示都没有**，
    报告直接写「采样率: 2.40 MS/s」，用户会当成真实录制参数；
  - 只认 `sample_rate_hz`/`center_hz`，而录制线程写的是 `center_freq`+`sample_rate`，
    外部工具的 sidecar 键名也各不相同，命中不了就静默按默认值。

本文件钉住：真实键名可读、旧键名可读、缺 sidecar/缺键时报告自带 `警告:` 且说明
「不代表真实录制参数」，坏的 sidecar 仍走原来的「sidecar 无法解析」文案。
"""
from __future__ import annotations

import json

import numpy as np

from mbdsdr_ai import sdr_tools as mod


def _write_cu8(path, n=2048):
    raw = np.zeros(n * 2, dtype=np.uint8)
    raw[0::2] = 127  # I 居中
    raw[1::2] = 128
    raw.tofile(path)


def test_real_sidecar_keys_give_true_params(tmp_path):
    f = tmp_path / "a.cu8"
    _write_cu8(f)
    (tmp_path / "a.cu8.json").write_text(json.dumps({
        "format": "cu8", "sample_rate": 2_400_000.0, "center_freq": 98_000_000.0,
    }), encoding="utf-8")
    report = mod._analyze_recording({"file_path": str(f), "correct_iq": False})
    assert "中心频率: 98.000 MHz" in report
    assert "0.85 ms" not in report  # 采样率别被默认值带偏
    assert "警告:" not in report


def test_legacy_sidecar_keys_still_work(tmp_path):
    f = tmp_path / "b.cu8"
    _write_cu8(f)
    (tmp_path / "b.cu8.json").write_text(json.dumps({
        "sample_rate_hz": 1_024_000, "center_hz": 101_500_000,
    }), encoding="utf-8")
    report = mod._analyze_recording({"file_path": str(f), "correct_iq": False})
    assert "中心频率: 101.500 MHz" in report
    assert "警告:" not in report


def test_missing_sidecar_warns_about_defaults(tmp_path):
    f = tmp_path / "c.cu8"
    _write_cu8(f)
    report = mod._analyze_recording({"file_path": str(f), "correct_iq": False})
    assert "警告: 未找到 sidecar 元数据" in report
    assert "采样率 2.40 MHz" in report
    assert "中心频率 0 Hz" in report
    assert "不代表真实录制参数" in report
    assert "sample_rate_hz" in report and "center_freq_hz" in report


def test_sidecar_without_rate_keys_warns(tmp_path):
    f = tmp_path / "d.cu8"
    _write_cu8(f)
    (tmp_path / "d.cu8.json").write_text(json.dumps({"format": "cu8"}),
                                         encoding="utf-8")
    report = mod._analyze_recording({"file_path": str(f), "correct_iq": False})
    assert "警告: sidecar 未记录" in report
    assert "采样率 2.40 MHz" in report
    assert "不代表真实录制参数" in report


def test_corrupt_sidecar_keeps_old_wording(tmp_path):
    f = tmp_path / "e.cu8"
    _write_cu8(f)
    (tmp_path / "e.cu8.json").write_text("{坏 json", encoding="utf-8")
    report = mod._analyze_recording({"file_path": str(f), "correct_iq": False})
    assert "警告: sidecar 无法解析" in report
    assert "以下采样率/中心频率为默认值" in report
