# SPDX-License-Identifier: MIT
"""`sdr_status` 必须报「重连次数」与「切换丢弃样点」。

背景：网络源（rtl_tcp/SpyServer）半路掉线后被 `reconnection` 自动拉回，
`link_state` 会重新变回 `connected`、读数照旧——报「链路正常」不算撒谎，
却把「这条链路刚才在抖」抹掉了。`retune_dropped_samples` 同理：切采样率/
带宽时被丢弃的旧样点，是「这次切换真的丢了数据」的唯一痕迹。本文件钉住：
  - 0 次/0 样点不占位（旧回执不变）；
  - 次数与样点如实写，且说明「当前连着不代表没断过」；
  - 非法值（None/负数/非数字）不编读数。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_no_reconnect_has_no_line():
    text = _format_status(SDRStatus(connected=True))
    assert "重连:" not in text


def test_reconnect_count_is_reported():
    text = _format_status(SDRStatus(connected=True, reconnect_count=2))
    assert "重连: 已自动重连 2 次" in text
    assert "当前连着不代表没断过" in text


def test_reconnect_history_survives_disconnect():
    """断开的当下也要留着历史：否则「刚断过几次」这条证据在失败态反而丢了。"""
    text = _format_status(SDRStatus(connected=False, reconnect_count=1))
    assert "已自动重连 1 次" in text


def test_non_positive_or_bad_reconnect_values_are_not_faked():
    for value in (0, -1, None, "abc"):
        text = _format_status(SDRStatus(connected=True, reconnect_count=value))
        assert "重连:" not in text, value


def test_retune_dropped_samples_are_reported():
    text = _format_status(SDRStatus(connected=True, retune_dropped_samples=50))
    assert "数据:" in text
    assert "切换丢弃 50 样点" in text


def test_zero_retune_dropped_is_not_shown():
    text = _format_status(SDRStatus(connected=True))
    assert "切换丢弃" not in text
