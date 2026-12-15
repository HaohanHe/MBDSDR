# SPDX-License-Identifier: MIT
"""`sdr_status` 必须把链路健康（stale / 最近数据 / 错误类）交给模型。

背景：`SDRStatus` 早就有 `link_state` / `error_category` / `last_data_age_s`，
桌面一句话版、手机摘要、头显摘要都按它们写「已停流（连着但没数据）」。
AI 工具只按 `connected` 输出「连接: 是」——半开链路上 socket 还连着、频率增益
照读，模型据此会说「设备正常」，用户不会去查网线/天线。本文件钉住：
  - stale → 链路行明说「读停顿」，并给最近数据年龄；
  - connected + 有年龄 → 链路正常但年龄照给；
  - 没有任何观测字段 → 不出链路行（旧回执不变，不臆造）；
  - 负年龄 → 说时钟回拨，不夹成 0；
  - error_category 原样带出。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _format_status


def test_stale_link_is_not_reported_as_healthy():
    text = _format_status(SDRStatus(
        connected=True, link_state="stale", error_category="idle",
        last_data_age_s=12.5))
    assert "连接: 是" in text
    assert "链路: 读停顿（连着但没有新数据）（idle）" in text
    assert "最近数据 12.5 s 前" in text


def test_connected_link_reports_data_age():
    text = _format_status(SDRStatus(
        connected=True, link_state="connected", last_data_age_s=0.4))
    assert "链路: 正常，最近数据 0.4 s 前" in text


def test_no_link_fields_keeps_old_receipt():
    text = _format_status(SDRStatus(connected=True))
    assert "链路:" not in text
    assert "连接: 是" in text


def test_negative_age_is_clock_rollback_not_zero():
    text = _format_status(SDRStatus(
        connected=True, link_state="connected", last_data_age_s=-3.0))
    assert "时钟回拨" in text
    assert "-3.0" not in text


def test_unknown_link_state_is_shown_verbatim():
    text = _format_status(SDRStatus(connected=False, link_state="weird"))
    assert "链路: weird" in text


def test_category_without_state_still_occupies():
    text = _format_status(SDRStatus(connected=False, error_category="reset"))
    assert "链路: 未知（reset）" in text
