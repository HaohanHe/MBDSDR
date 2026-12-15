# SPDX-License-Identifier: MIT
"""`sdr_connect` 失败文案：不许同义反复，也不许把「枚举失败」说成「没有设备」。

背景：旧实现在管理器没留失败原因时写 `连接失败：连接失败`（同义反复），
枚举抛错时又把 `devices=[]` 与「本机确实没有设备」混成一句话——模型会据此
断言「没插设备」。本文件钉住三态：
  - 有原因 → 原句照写，不出现「没有留下失败原因」；
  - 无原因 + 枚举为空 → 说「没有留下失败原因」+「当前未枚举到任何设备」；
  - 枚举抛错 → 说「枚举设备时出错」+「不要据此断言设备不存在」。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools
from mbdsdr_ai.config import ConfigStore


class _Mgr:
    def __init__(self, notice="", conflict="", devices=None, enum_error=""):
        self.last_connect_notice = notice
        self.last_conflict = conflict
        self._devices = devices or []
        self._enum_error = enum_error

    def connect(self, target):
        return False

    def get_active(self):
        return None

    def list_devices(self):
        if self._enum_error:
            raise RuntimeError(self._enum_error)
        return list(self._devices)


def _store(tmp_path):
    return ConfigStore(str(tmp_path / "config.json"))


def test_reason_is_used_verbatim(tmp_path):
    mgr = _Mgr(notice="激活 RTL-SDR 失败: LIBUSB_ERROR_ACCESS(-3)（设备被占用）")
    res = sdr_tools._sdr_connect(mgr, "dev0", store=_store(tmp_path))
    assert res.success is False
    assert "LIBUSB_ERROR_ACCESS" in res.content
    assert "没有留下失败原因" not in res.content
    assert "连接失败：连接失败" not in res.content


def test_no_reason_is_not_tautology(tmp_path):
    mgr = _Mgr()
    res = sdr_tools._sdr_connect(mgr, "dev0", store=_store(tmp_path))
    assert "连接失败：连接失败" not in res.content
    assert "没有留下失败原因" in res.content
    assert "当前未枚举到任何设备" in res.content


def test_enum_failure_is_not_reported_as_no_device(tmp_path):
    mgr = _Mgr(notice="连接被拒", enum_error="usb backend crashed")
    res = sdr_tools._sdr_connect(mgr, "dev0", store=_store(tmp_path))
    assert "枚举设备时出错" in res.content
    assert "usb backend crashed" in res.content
    assert "不要据此断言设备不存在" in res.content
    assert "当前未枚举到任何设备" not in res.content


def test_devices_are_listed_for_next_step(tmp_path):
    mgr = _Mgr(notice="连接被拒", devices=[
        {"name": "假设备A", "device_id": "fake_a"},
        {"name": "假设备B", "device_id": "fake_b"},
    ])
    res = sdr_tools._sdr_connect(mgr, "dev0", store=_store(tmp_path))
    assert "假设备A（fake_a）" in res.content
    assert "请显式传 device_id" in res.content
