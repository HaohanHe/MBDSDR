# SPDX-License-Identifier: MIT
"""`sdr_set_*` 失败必须带后端写下的真实原因，不许写死或自称「未提供底层原因」。

背景：审计 F13 指出频率失败固定回「超出设备范围」，把总线错误/回滚也说成越界；
采样率失败只有「采样率设置失败」四个字；增益/AGC/带宽走 `_guard_backend_set`
时写「后端 setter 返回 False（未提供底层原因）」——而后端其实把原因写进了
`status.error`。本文件用假管理器拿到注册后的真实 handler，钉住：
  - 频率失败 → 回执含后端原文（含设备上下限），不再写死；
  - 采样率失败 → 回执含后端原文；
  - 增益失败 → 含原因、不含「未提供底层原因」；
  - 解调失败 → 后端有原因照它说；没原因才说「不支持」并列出合法清单。
"""
from __future__ import annotations

import pytest

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import register_sdr_tools


class _Registry:
    def __init__(self):
        self.tools = {}

    def register(self, **kwargs):
        self.tools[kwargs["name"]] = kwargs


class _Agent:
    def __init__(self, mgr):
        self.tool_registry = _Registry()
        self.sdr_manager = mgr


class _Device:
    name = "假设备"
    device_id = "fake"
    device_type = "fake"


class _Backend:
    def __init__(self, error="", result=False):
        self.device = _Device()
        self.status = SDRStatus(connected=True, error=error)
        self._result = result

    def set_frequency(self, hz):
        return self._result

    def set_sample_rate(self, hz):
        return self._result

    def set_gain(self, db):
        return self._result

    def set_demod(self, mode):
        return self._result

    def get_frequency(self):
        return 98_000_000.0


class _Mgr:
    def __init__(self, backend):
        self._backend = backend

    def get_active(self):
        return self._backend


@pytest.fixture()
def make_tools():
    def _make(error="", result=False):
        agent = _Agent(_Mgr(_Backend(error=error, result=result)))
        register_sdr_tools(agent)
        return agent.tool_registry.tools

    return _make


def test_frequency_failure_uses_backend_reason(make_tools):
    tools = make_tools(error="频率 3000.000 MHz 超出设备范围：24.000–1766.000")
    res = tools["sdr_set_frequency"]["handler"]({"frequency_hz": 3e9})
    assert res.success is False
    assert "24.000–1766.000" in res.content
    assert "频率设置失败（超出设备范围）" not in res.content


def test_sample_rate_failure_uses_backend_reason(make_tools):
    tools = make_tools(error="采样率 3.000 MS/s 不在设备支持的档位（最近 2.400 MS/s）")
    res = tools["sdr_set_sample_rate"]["handler"]({"sample_rate_hz": 3_000_000})
    assert res.success is False
    assert "不在设备支持的档位" in res.content


def test_gain_failure_is_not_called_missing_reason(make_tools):
    tools = make_tools(error="增益 80.0 dB 超出设备范围（0–49.6 dB）")
    res = tools["sdr_set_gain"]["handler"]({"gain_db": 80.0})
    assert res.success is False
    assert "0–49.6 dB" in res.content
    assert "未提供底层原因" not in res.content


def test_demod_without_reason_lists_valid_modes(make_tools):
    tools = make_tools()
    res = tools["sdr_set_demod"]["handler"]({"mode": "XYZ"})
    assert res.success is False
    assert "不支持的解调模式: XYZ" in res.content
    assert "可用: FM/AM/SSB/LSB/USB/CW/NFM/WFM/RAW/DIG" in res.content


def test_demod_backend_reason_wins(make_tools):
    tools = make_tools(error="接收链重建失败: device busy")
    res = tools["sdr_set_demod"]["handler"]({"mode": "FM"})
    assert res.success is False
    assert "接收链重建失败" in res.content
    assert "不支持的解调模式" not in res.content
