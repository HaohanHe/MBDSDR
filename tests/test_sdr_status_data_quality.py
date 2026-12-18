# SPDX-License-Identifier: MIT
"""`sdr_status` 必须报数据质量：丢样 / 欠读 / 缓冲水位。

背景：`SDRStatus.dropped_samples`、`underruns`、`buffer_level/fill/capacity`
是「连着、也有读数，但数据在掉」的唯一证据（半速源丢样、环形缓冲被覆盖、
读侧跟不上）。旧工具一项都不输出，模型就会把频谱当可靠读数解释。本文件钉住：
  - 全零/未知时不占位（旧回执不变）；
  - 丢样、欠读各自成句；
  - 缓冲水位带未读/容量；只有水位没有容量时只写水位。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_clean_status_has_no_data_line():
    text = _format_status(SDRStatus(connected=True))
    assert "数据:" not in text


def test_dropped_samples_are_reported():
    text = _format_status(SDRStatus(connected=True, dropped_samples=650564))
    assert "丢弃 650,564 样点" in text


def test_underruns_are_reported():
    text = _format_status(SDRStatus(connected=True, underruns=3))
    assert "欠读 3 次" in text


def test_buffer_level_with_fill_and_capacity():
    text = _format_status(SDRStatus(
        connected=True, buffer_level="low", buffer_fill=12288,
        buffer_capacity=65536))
    assert "缓冲 low（未读 12,288/65,536）" in text


def test_buffer_level_without_capacity_still_reported():
    text = _format_status(SDRStatus(connected=True, buffer_level="empty"))
    assert "缓冲 empty" in text
    assert "未读" not in text
