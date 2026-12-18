# SPDX-License-Identifier: MIT
"""`sdr_status` 必须说明频率读数来源与采样率/带宽切换瞬态。

背景：`SDRStatus.frequency_source` 区分「request=只下发了请求值，设备未回执」
与「readback=刚从驱动回读」；旧工具只打印 `频率: 98.000 MHz`，会把请求值当成
设备实际频率（仓内明令禁止「把 request 冒充设备频率」）。另外
`retune_state/retune_error` 记录切换进行中/失败，模型看不到就会在切换失败后
继续按旧采样率解释频谱。本文件钉住：
  - request / readback 各有注记，未观测不注（不猜成回读）；
  - 切换进行中给已耗时；失败给原因；idle/completed 不占位。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_request_frequency_is_labelled_as_request():
    text = _format_status(SDRStatus(connected=True, frequency_source="request"))
    assert "频率: 98.000 MHz（请求值，设备未回执）" in text


def test_readback_frequency_is_labelled_as_readback():
    text = _format_status(SDRStatus(connected=True, frequency_source="readback"))
    assert "（设备回读）" in text


def test_unobserved_frequency_has_no_note():
    text = _format_status(SDRStatus(connected=True))
    assert "频率: 98.000 MHz\n" in text + "\n"
    assert "请求值" not in text and "设备回读" not in text


def test_retune_in_progress_shows_elapsed():
    text = _format_status(SDRStatus(
        connected=True, retune_state="switching", retune_kind="sample_rate",
        retune_elapsed_ms=12.6))
    assert "切换: 采样率进行中（已 13 ms）" in text


def test_retune_failure_carries_reason():
    text = _format_status(SDRStatus(
        connected=True, retune_state="failed", retune_kind="bandwidth",
        retune_error="驱动拒绝该带宽"))
    assert "切换: 带宽失败（驱动拒绝该带宽）" in text


def test_idle_or_completed_retune_does_not_occupy():
    for state in ("idle", "completed", ""):
        text = _format_status(SDRStatus(connected=True, retune_state=state))
        assert "切换:" not in text
