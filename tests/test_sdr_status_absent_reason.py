# SPDX-License-Identifier: MIT
"""`sdr_status` 没有活跃设备时必须带出管理器已知的失败原因。

背景：管理器会写 `last_connect_notice`（为什么没连上/沿用了哪台）与
`last_conflict`（切换/释放冲突），但 `sdr_status` 旧实现只回一句
「没有已连接的设备」，模型据此会说「没插设备」。与 `sdr_list_devices`
的 notes 同族：查不到 ≠ 没有。本文件钉住四件事：
  - 有原因 → 原句 + 原因 + 「不等于没插设备」+ 下一步；
  - 无原因 → 保持原句（确实没连过/没尝试）；
  - 有后端但未连接 → 连接行带 status.error；
  - 已连接 → 仍是「连接: 是」，不掺错误。
"""
from __future__ import annotations

from mbdsdr_ai.sdr_status import SDRStatus
from mbdsdr_ai.sdr_tools import _absent_device_reason, _format_status


class _Mgr:
    def __init__(self, notice="", conflict=""):
        self.last_connect_notice = notice
        self.last_conflict = conflict


def test_absent_with_reason_is_not_plain_no_device():
    text = _format_status(None, "激活 RTL-SDR 失败: LIBUSB_ERROR_ACCESS(-3)（设备被占用）")
    assert "没有已连接的设备" in text
    assert "LIBUSB_ERROR_ACCESS" in text
    assert "不等于「没插设备」" in text
    assert "sdr_list_devices" in text


def test_absent_without_reason_keeps_old_wording():
    text = _format_status(None)
    assert text == "没有已连接的设备"


def test_blank_reason_is_treated_as_no_reason():
    assert _format_status(None, "   ") == "没有已连接的设备"


def test_notice_preferred_over_conflict():
    mgr = _Mgr(notice="未找到记录的设备，按枚举顺序连接了 0", conflict="旧源未释放")
    assert _absent_device_reason(mgr) == "未找到记录的设备，按枚举顺序连接了 0"
    mgr2 = _Mgr(conflict="旧源 0 未完全释放")
    assert _absent_device_reason(mgr2) == "旧源 0 未完全释放"


def test_plain_manager_without_attrs_returns_empty():
    class _Bare:
        pass

    assert _absent_device_reason(_Bare()) == ""


def test_disconnected_backend_shows_link_error():
    text = _format_status(SDRStatus(connected=False, error="读失败: 句柄已失效"))
    assert "连接: 否（读失败: 句柄已失效）" in text


def test_connected_backend_not_polluted_by_stale_error():
    text = _format_status(SDRStatus(connected=True, error="上一次设置未生效"))
    assert "连接: 是" in text
    assert "上一次设置未生效" not in text
