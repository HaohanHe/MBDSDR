# SPDX-License-Identifier: MIT
"""`read_samples()` 返回 None 不能一律说「该设备不支持 IQ 样本」。

背景：None 至少有三种来源——设备本身不出 IQ（SI4732）、链路停流/掉线、读超时。
旧回执（频谱分析/找信号/测偏移/调制识别/跳频/测信号/IQ 校正/解调等 12 处）
一律说「该设备不支持 IQ 样本」，后两种会把用户引去换设备，而真正要做的是查线。
本文件钉住：
  - 能力位 `device.supports_iq=False` → 才说「不支持 IQ」；
  - 支持 IQ 但读不到 → 说清「不是不支持 IQ」并带链路状态/最近错误/数据年龄；
  - 什么都没有时仍给下一步，不猜原因；
  - 工具入口 `_spectrum_analyze` 真的用上这套文案。
"""
from __future__ import annotations

from types import SimpleNamespace

from mbdsdr_ai import sdr_tools
from mbdsdr_ai.sdr_status import SDRStatus


def _backend(supports_iq=True, **status_kw):
    return SimpleNamespace(
        device=SimpleNamespace(name="假设备", device_id="fake",
                               supports_iq=supports_iq),
        status=SDRStatus(connected=True, **status_kw),
    )


def test_device_without_iq_says_unsupported():
    text = sdr_tools._iq_read_failure(_backend(supports_iq=False))
    assert "不支持 IQ 样本输出" in text
    assert "SI4732" in text


def test_link_fault_is_not_reported_as_unsupported():
    text = sdr_tools._iq_read_failure(_backend(
        link_state="stale", error="读设备失败: 无数据（设备拔出或连接断开）",
        last_data_age_s=1.5))
    assert "读取 IQ 样本失败" in text
    assert "不是「不支持 IQ」" in text
    assert "读停顿" in text
    assert "设备拔出或连接断开" in text
    assert "最近数据 1.5 s 前" in text
    assert "不支持 IQ 样本输出" not in text


def test_unknown_reason_still_gives_next_step():
    text = sdr_tools._iq_read_failure(_backend())
    assert "读取 IQ 样本失败" in text
    assert "sdr_status" in text
    assert "不支持 IQ 样本输出" not in text


def test_spectrum_analyze_uses_shared_wording():
    class _Mgr:
        def get_active(self):
            be = _backend(link_state="stale", error="读停顿",
                          last_data_age_s=3.0)
            be.read_samples = lambda n: None
            be.get_frequency = lambda: 98_000_000.0
            be.get_sample_rate = lambda: 2_400_000.0
            return be

    text = sdr_tools._spectrum_analyze(_Mgr(), None, {})
    assert "读取 IQ 样本失败" in text
    assert "不支持 IQ 样本输出" not in text
