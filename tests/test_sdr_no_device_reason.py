# SPDX-License-Identifier: MIT
"""没有可用 SDR 后端时，工具必须把「为什么没连上」交给模型。

背景：`sdr_status` / `sdr_list_devices` / `sdr_connect` 都已经能带出
`last_connect_notice` / `last_conflict`，但频谱分析与读频这两个最常用的入口
仍只回一句「设备未连接」。模型据此会建议「插一根 SDR」，而真实原因可能是
「上一台还没释放」或「libusb 被占用」。本文件钉住：
  - 有原因 → 原因进文案，并明说「查不到不等于没插设备」+ 下一步；
  - 无原因 → 保留朴素提示（不臆造原因）；
  - 读频工具同时保持 `success=False` / `error=not_connected`。
"""
from __future__ import annotations

import pytest

from mbdsdr_ai import sdr_tools as st
from mbdsdr_ai.sdr_tools import _get_frequency_result, _spectrum_analyze


class _Mgr:
    def __init__(self, notice="", conflict=""):
        self.last_connect_notice = notice
        self.last_conflict = conflict

    def get_active(self):
        return None


def test_spectrum_analyze_without_device_carries_reason():
    mgr = _Mgr(notice="激活 RTL-SDR 失败: LIBUSB_ERROR_ACCESS(-3)（设备被占用）")
    text = _spectrum_analyze(mgr, None, {})
    assert text.startswith("错误: 设备未连接")
    assert "LIBUSB_ERROR_ACCESS" in text
    assert "不等于没插设备" in text
    assert "sdr_list_devices" in text


def test_frequency_without_device_carries_reason():
    r = _get_frequency_result(_Mgr(conflict="旧源 0 未完全释放"))
    assert r.success is False
    assert r.error == "not_connected"
    assert "旧源 0 未完全释放" in r.content


def test_without_any_reason_keeps_plain_hint():
    text = _spectrum_analyze(_Mgr(), None, {})
    assert text == ("错误: 设备未连接，无法做频谱分析；"
                    "先 sdr_connect 或 sdr_open_iq_file")


_REASON = "激活 RTL-SDR 失败: LIBUSB_ERROR_ACCESS(-3)（设备被占用）"


@pytest.mark.parametrize("fn", [
    st._spectrum_screenshot,
    st._spectrum_find_signals,
    st._spectrum_center_offset,
    st._spectrum_text,
])
def test_spectrum_family_carries_reason(fn):
    """频谱族其余入口（截图/找信号/中心偏移/文本）同口径带原因。"""
    text = fn(_Mgr(notice=_REASON), None, {})
    assert text.startswith("错误: 设备未连接")
    assert "LIBUSB_ERROR_ACCESS" in text


def test_record_start_carries_reason_and_empty_sidecar():
    text, data = st._record_start(_Mgr(notice=_REASON), {})
    assert data == {}
    assert "LIBUSB_ERROR_ACCESS" in text


@pytest.mark.parametrize("fn", [
    st._identify_modulation,
    st._detect_fhss,
    st._measure_signal,
    st._ai_sweep,
    st._ai_find_center,
])
def test_analysis_family_carries_reason(fn):
    """分析族（识别/跳频/测量/AI 扫频/找中心）同口径带原因。"""
    text = fn(_Mgr(notice=_REASON), None, {})
    assert text.startswith("错误: 设备未连接")
    assert "LIBUSB_ERROR_ACCESS" in text


@pytest.mark.parametrize("fn", [st._iq_correct, st._demodulate])
def test_processing_family_carries_reason(fn):
    """校正/解调两个入口（签名无 spec）同样带原因。"""
    text = fn(_Mgr(notice=_REASON), {})
    assert text.startswith("错误: 设备未连接")
    assert "LIBUSB_ERROR_ACCESS" in text


def test_decode_tools_carry_reason_in_failure_envelope():
    for fn in (st._adsb_decode_tool, st._rds_decode_tool):
        r = fn(_Mgr(notice=_REASON), {})
        assert r.success is False
        assert "LIBUSB_ERROR_ACCESS" in r.content


def test_noaa_apt_keeps_offline_hint_alongside_reason():
    r = st._noaa_apt_decode_tool(_Mgr(notice=_REASON), {})
    assert r.success is False
    assert "LIBUSB_ERROR_ACCESS" in r.content
    assert "input_path" in r.content


def test_wfm_stereo_keeps_offline_hint_alongside_reason():
    r = st._wfm_stereo_tool(_Mgr(notice=_REASON), {})
    assert r.success is False
    assert "LIBUSB_ERROR_ACCESS" in r.content
    assert "input_path" in r.content


def test_listen_fm_carries_reason_without_dangling_punctuation():
    r = st._listen_fm_tool(_Mgr(notice=_REASON),
                           {"action": "start", "freq_mhz": 100.0})
    assert r.success is False
    assert "LIBUSB_ERROR_ACCESS" in r.content
    # 旧文案出现过「，。」这种拼接残留，改文案时别把它带回来
    assert "，。" not in r.content
