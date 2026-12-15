# SPDX-License-Identifier: MIT
"""`sdr_status` 的硬件带宽必须写清「自动 / 单位 / 无效」，不许拼出「自动 Hz」。

背景：`SDRStatus.bandwidth_hz` 是**设备射频带宽**（`set_bandwidth` 下发，0=自动），
不是解调/VFO 带宽。旧状态行写 `带宽: 自动 Hz`（把「自动」当数字再拼单位）或
`带宽: 2400000 Hz`（让模型自己做除法），且与解调带宽同名，容易被当成 VFO 宽度。
本文件钉住：
  - 0 → 「自动」，不再出现「自动 Hz」；
  - ≥1 MHz → 3 位小数 MHz；≥1 kHz → 1 位小数 kHz；<1 kHz → 整数 Hz；
  - None/负数/NaN/Inf/非数字 → 「—」，不拿 0 或「自动」冒充读数。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_zero_bandwidth_means_auto_without_unit():
    text = _format_status(SDRStatus(connected=True))
    assert "硬件带宽: 自动" in text
    assert "自动 Hz" not in text


def test_mhz_bandwidth_has_three_decimals():
    text = _format_status(SDRStatus(connected=True, bandwidth_hz=2_400_000))
    assert "硬件带宽: 2.400 MHz" in text


def test_khz_bandwidth_has_one_decimal():
    text = _format_status(SDRStatus(connected=True, bandwidth_hz=12_500))
    assert "硬件带宽: 12.5 kHz" in text


def test_sub_kilo_bandwidth_stays_in_hz():
    text = _format_status(SDRStatus(connected=True, bandwidth_hz=500))
    assert "硬件带宽: 500 Hz" in text


def test_threshold_keeps_precision_in_its_band():
    """999 999 Hz 仍在 kHz 档：不因为接近阈值就换成 MHz 的精度。"""
    text = _format_status(SDRStatus(connected=True, bandwidth_hz=999_999))
    assert "硬件带宽: 1000.0 kHz" in text


def test_invalid_bandwidth_is_not_faked():
    for value in (None, -1, float("nan"), float("inf"), "250k", True):
        text = _format_status(SDRStatus(connected=True, bandwidth_hz=value))
        assert "硬件带宽: —" in text, value
