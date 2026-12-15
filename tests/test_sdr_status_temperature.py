# SPDX-License-Identifier: MIT
"""`sdr_status` 兑现描述里的「温度」，但绝不拿 0.0 冒充读数。

背景：工具描述一直写着「…录音状态/温度」，实现却从没输出过温度；
`SDRStatus.device_temp` 默认 0.0 表示「没读到」，写成 `温度: 0.0 ℃`
就是编造读数（U-02 同一条红线）。本文件钉住：
  - 读到正温度 → 输出一位小数；
  - 0.0 / None / NaN / Inf → 不出温度行（旧回执不变）。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_positive_temperature_is_shown():
    text = _format_status(SDRStatus(connected=True, device_temp=31.56))
    assert "温度: 31.6 ℃" in text


def test_default_zero_is_not_faked_as_reading():
    text = _format_status(SDRStatus(connected=True))
    assert "温度" not in text


def test_none_and_non_finite_are_not_shown():
    for value in (None, float("nan"), float("inf"), -3.0):
        text = _format_status(SDRStatus(connected=True, device_temp=value))
        assert "温度" not in text, value
