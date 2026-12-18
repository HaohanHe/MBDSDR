# SPDX-License-Identifier: MIT
"""`sdr_switch_device` 失败必须带真实原因，不许默认「设备不存在或无法打开」。

背景：切换内部会走一遍 connect，失败时后端留下 `last_connect_notice`；旧实现
只看 `last_conflict`，拿不到就写死「设备不存在或无法打开」——把「没记录」
当成「查过了」，模型会据此断言设备不存在。本文件钉住：
  - `last_connect_notice` 优先于 `last_conflict`；
  - 两者都空 → 明说「没有留下失败原因（这不等于设备不存在）」；
  - 旧源未释放时仍追加「先重试 sdr_disconnect」；
  - 成功路径照旧「已切换到: <名字>」。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_tools import _switch_device_result


class _Device:
    def __init__(self, name, device_id):
        self.name = name
        self.device_id = device_id


class _Backend:
    def __init__(self, name="假设备A", device_id="fake_a"):
        self.device = _Device(name, device_id)


class _Mgr:
    def __init__(self, ok=False, active=None, notice="", conflict="",
                 needs_cleanup=False):
        self._ok = ok
        self._active = active
        self.last_connect_notice = notice
        self.last_conflict = conflict
        self._needs = needs_cleanup

    def switch_device(self, device_id):
        return self._ok

    def get_active(self):
        return self._active

    def _backend_needs_cleanup(self, backend):
        return self._needs


def test_connect_notice_is_preferred_over_conflict():
    mgr = _Mgr(notice="激活 RTL-SDR 失败: LIBUSB_ERROR_ACCESS(-3)（设备被占用）",
               conflict="旧源 0 未完全释放")
    res = _switch_device_result(mgr, "dev0")
    assert res.success is False
    assert "LIBUSB_ERROR_ACCESS" in res.content
    assert "旧源 0 未完全释放" not in res.content


def test_conflict_is_used_when_no_notice():
    mgr = _Mgr(conflict="旧源 0 未完全释放")
    res = _switch_device_result(mgr, "dev0")
    assert "旧源 0 未完全释放" in res.content


def test_no_reason_is_not_a_claim_about_the_device():
    mgr = _Mgr()
    res = _switch_device_result(mgr, "dev0")
    assert "没有留下失败原因" in res.content
    assert "设备不存在或无法打开" not in res.content
    assert "sdr_list_devices" in res.content


def test_pending_cleanup_keeps_its_own_advice():
    mgr = _Mgr(conflict="切换过程中断", active=_Backend(), needs_cleanup=True)
    res = _switch_device_result(mgr, "dev0")
    assert "尚未确认释放并保留" in res.content
    assert "sdr_disconnect" in res.content


def test_success_path_unchanged():
    mgr = _Mgr(ok=True, active=_Backend("假设备B", "fake_b"))
    res = _switch_device_result(mgr, "fake_b")
    assert res.success is True
    assert res.content == "已切换到: 假设备B"
