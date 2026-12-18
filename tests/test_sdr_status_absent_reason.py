# SPDX-License-Identifier: MIT
"""`sdr_status` 没有活跃设备时必须带出管理器已知的失败原因。

背景：管理器会写 `last_connect_notice`（为什么没连上/沿用了哪台）与
`last_conflict`（切换/释放冲突），但 `sdr_status` 旧实现只回一句
「没有已连接的设备」，模型据此会说「没插设备」。与 `sdr_list_devices`
的 notes 同族：查不到 ≠ 没有。本文件钉住四件事：
  - 有原因 → 原句 + 原因 + 「不等于没插设备」+ 下一步；
  - 无原因 → 保持原句（确实没连过/没尝试）；
  - 有后端但未连接 → 连接行带 status.error；
  - 已连接 → 连接行不带错误，最近的失败另起「最近错误:」一行。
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


def test_connected_error_goes_to_its_own_line():
    """已连接时「最近一次失败」要单独成行，但不许塞进连接行。

    `SDRStatus.error` 的契约是「最近一次 setter 失败/回读失败」，成功设置或重新
    读到数据就会清空；连着却有非空 error 就是「刚才那次没成功」。旧实现只在未
    连接时显示它，已连接时整句丢掉——查 status 的人看不到失败，而把它写成
    「连接: 是（上一次设置未生效）」又会把设置失败说成链路问题，两句都不对。
    """
    text = _format_status(SDRStatus(connected=True, error="上一次设置未生效"))
    lines = text.splitlines()
    assert "连接: 是" in lines
    assert any(l.startswith("最近错误: 上一次设置未生效") for l in lines)
    assert "连接: 是（" not in text


def test_connected_without_error_has_no_error_line():
    assert "最近错误" not in _format_status(SDRStatus(connected=True))


def test_disconnected_error_is_not_duplicated():
    """未连接时原因只在连接行出现一次；不另起「最近错误」行。"""
    text = _format_status(SDRStatus(connected=False, error="读失败: 句柄已失效"))
    assert "连接: 否（读失败: 句柄已失效）" in text
    assert "最近错误" not in text
