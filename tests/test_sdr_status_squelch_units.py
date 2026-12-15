# SPDX-License-Identifier: MIT
"""`sdr_status` 的静噪读数必须按「谁在生效」标口径，不许给余量刻度戴 dBFS 帽子。

背景：`SDRStatus.squelch_db` 是**余量刻度**（-100≈0 dB、-50≈6 dB、-20≈16 dB），
不是绝对 dBFS。旧状态行写 `静噪: -50.0 dB`，模型会当成 -50 dBFS 去解释。
桌面 `desktop/status_panel.py:_fmt_squelch` 早就按来源分支了，AI 回执没有。
本文件钉住：
  - 从未设置（none）→ 说清「默认 -150 = 完全开门，不是 dBFS」；
  - 桌面余量 → 带换算后的余量 dB，不出现 dBFS；
  - C++ 自动/手动 → 只有真下发的绝对门才标 dBFS，没回读就直说；
  - NaN/Inf 不编读数。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_unset_squelch_is_not_labelled_dbfs():
    text = _format_status(SDRStatus(connected=True))
    assert "静噪: 未设置" in text
    assert "完全开门" in text
    assert "静噪: -150.0 dB" not in text


def test_desktop_margin_is_converted_not_relabelled():
    text = _format_status(SDRStatus(
        connected=True, squelch_db=-50.0, squelch_applied_by="desktop-margin"))
    assert "6 dB 余量" in text
    assert "桌面生效" in text
    assert "dBFS" not in text


def test_cpp_auto_is_named_not_numeric():
    text = _format_status(SDRStatus(connected=True, squelch_applied_by="cpp-auto"))
    assert "自动（底噪 +8 dB，C++ 内核）" in text
    assert "dBFS" not in text


def test_cpp_manual_with_threshold_is_dbfs():
    text = _format_status(SDRStatus(
        connected=True, squelch_applied_by="cpp-manual",
        squelch_threshold_dbfs=-42.7))
    assert "-43 dBFS（C++ 手动门）" in text


def test_cpp_manual_without_readback_says_so():
    text = _format_status(SDRStatus(
        connected=True, squelch_applied_by="cpp-manual"))
    assert "C++ 手动门（门限未回读）" in text
    assert "dBFS" not in text


def test_volume_survives_on_the_same_line():
    text = _format_status(SDRStatus(connected=True, volume=0.25))
    assert "音量: 25%" in text


def test_non_finite_squelch_is_not_faked():
    for value in (float("nan"), float("inf")):
        text = _format_status(SDRStatus(
            connected=True, squelch_db=value,
            squelch_applied_by="desktop-margin"))
        assert "静噪: 未设置（余量刻度，不是 dBFS）" in text, value
