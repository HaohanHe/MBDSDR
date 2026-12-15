# SPDX-License-Identifier: MIT
"""`vfo_select` 失败不许一律说「未找到 VFO」；解调没切过去也不许装作切了。

背景：`SDRBackendManager.vfo_select()` 返回 False 至少有三种来源——vfo_id
不存在、设备拒绝该频率（set_frequency 返回 False）、下发抛异常。工具层旧实现
一律回「切换失败：未找到 VFO "vfo_9"」，后两种会把用户引去翻一个本来存在的
预设；而 `set_demod` 抛异常时旧实现只写日志，照样回「已切换 … 解调=FM」。

本文件钉住四件事：
  - 频率被设备拒绝 → 回执点名「设备拒绝频率」并带后端原因，不提「未找到」；
  - 下发抛异常 → 回执带异常类型，不提「未找到」；
  - 解调下发失败 → 仍算切换成功（频率已生效），但必须带 `警告:` 说明解调没跟上；
  - `vfo_add` 的失败原因不再一律写「频率必须 >0」。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_backend import SDRBackendManager
from mbdsdr_ai.sdr_status import SDRStatus


class _Backend:
    """只实现 vfo_select 会用到的三样：status / set_frequency / set_demod。"""

    def __init__(self, apply_result=True, freq_error="", raise_on_freq=None,
                 raise_on_demod=None):
        self.status = SDRStatus(connected=True, error=freq_error)
        self._apply = apply_result
        self._raise_freq = raise_on_freq
        self._raise_demod = raise_on_demod
        self.demod_calls = []

    def set_frequency(self, hz):
        if self._raise_freq is not None:
            raise self._raise_freq
        return self._apply

    def set_demod(self, mode):
        if self._raise_demod is not None:
            raise self._raise_demod
        self.demod_calls.append(mode)


def _mgr(backend=None, vfos=None):
    """绕过 _discover()（会去碰真硬件）直接构造一个只带 VFO 状态的经理。"""
    m = SDRBackendManager.__new__(SDRBackendManager)
    m.vfos = vfos if vfos is not None else {
        "vfo_1": {"vfo_id": "vfo_1", "name": "本地FM", "frequency_hz": 98_000_000.0,
                  "demod_mode": "FM", "bandwidth_hz": 12500.0, "active": False},
    }
    m._vfo_counter = 1
    m.active_vfo_id = None
    m.active_backend = backend
    m.last_vfo_notice = ""
    return m


def test_select_unknown_id_says_not_found():
    res = mod._vfo_select_tool(_mgr(), {"vfo_id": "vfo_9"})
    assert res.success is False
    assert res.content.startswith("切换失败：")
    assert "未找到 VFO" in res.content
    assert "vfo_list" in res.content


def test_select_refused_frequency_names_the_refusal_not_not_found():
    backend = _Backend(apply_result=False, freq_error="频率超出设备范围: 98.000 MHz")
    res = mod._vfo_select_tool(_mgr(backend), {"vfo_id": "vfo_1"})
    assert res.success is False
    assert "设备拒绝频率 98.000 MHz" in res.content
    assert "频率超出设备范围" in res.content
    assert "未找到" not in res.content


def test_select_refused_without_reason_says_so():
    backend = _Backend(apply_result=False, freq_error="")
    res = mod._vfo_select_tool(_mgr(backend), {"vfo_id": "vfo_1"})
    assert res.success is False
    assert "后端未给出原因" in res.content
    assert "未找到" not in res.content


def test_select_exception_names_exception_type():
    backend = _Backend(raise_on_freq=OSError("LIBUSB_ERROR_ACCESS(-3)"))
    res = mod._vfo_select_tool(_mgr(backend), {"vfo_id": "vfo_1"})
    assert res.success is False
    assert "下发频率 98.000 MHz 异常" in res.content
    assert "OSError" in res.content
    assert "未找到" not in res.content


def test_select_demod_failure_is_reported_as_warning_not_hidden():
    backend = _Backend(raise_on_demod=RuntimeError("解调切换被拒绝"))
    mgr = _mgr(backend)
    res = mod._vfo_select_tool(mgr, {"vfo_id": "vfo_1"})
    assert res.success is True
    assert res.content.startswith("已切换到 VFO")
    assert "警告: " in res.content
    assert "解调模式 FM 未下发成功" in res.content
    # 频率确实切了：active 标记必须落在 vfo_1 上
    assert mgr.active_vfo_id == "vfo_1"


def test_add_nonpositive_frequency_is_judged_by_tool():
    res = mod._vfo_add_tool(_mgr(), {"name": "x", "frequency_hz": 0})
    assert res.success is False
    assert "频率必须大于 0" in res.content


def test_add_failure_uses_manager_reason_not_frequency_guess():
    class _Mgr:
        last_vfo_notice = "添加 VFO 内部错误（KeyError: 'vfos'）；不一定是频率问题"

        def vfo_add(self, *a, **k):
            return None

    res = mod._vfo_add_tool(_Mgr(), {"name": "x", "frequency_hz": 98e6})
    assert res.success is False
    assert "内部错误" in res.content
    assert "频率必须" not in res.content


def test_remove_unknown_id_says_not_found():
    res = mod._vfo_remove_tool(_mgr(), {"vfo_id": "vfo_9"})
    assert res.success is False
    assert res.content.startswith("删除失败：")
    assert "未找到 VFO" in res.content
