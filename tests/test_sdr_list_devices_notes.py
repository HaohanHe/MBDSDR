# SPDX-License-Identifier: MIT
"""`sdr_list_devices` 必须把「查不了」与「没有设备」分开。

背景：`DeviceManager.list_devices(notes=...)` 能给出后端不可用/枚举抛错的真实
原因（SoapySDR 没装、驱动拒绝打开…）。工具旧实现只 `json.dumps(mgr.list_devices())`，
空表时模型只能读到 `[]`，于是会说「没有 SDR 设备」——把「查不了」谎报成
「没有硬件」。本文件钉住三件事：
  - 空表 + 有原因 → success=False + 原因进 content（模型去修环境，不是换棒）；
  - 空表 + 无原因 → success=True + `[]`（确实没插）；
  - 有设备 / 老替身（无 notes 出参）→ 仍是纯 JSON 列表。
"""
from __future__ import annotations

import json

from mbdsdr_ai.sdr_tools import _tool_list_devices


class _WithNotes:
    def __init__(self, devices, notes):
        self._devices = devices
        self._notes = notes

    def list_devices(self, notes=None):
        if notes is not None:
            notes.extend(self._notes)
        return list(self._devices)


class _Legacy:
    def list_devices(self):  # 老替身：没有 notes 出参
        return []


def test_empty_with_reason_is_failure_not_empty_list():
    r = _tool_list_devices(_WithNotes([], ["SoapySDR 不可用（未安装）"]), {})
    assert r.success is False
    assert r.error == "sdr_enum_unavailable"
    assert "SoapySDR 不可用" in r.content
    assert "不等于没有设备" in r.content


def test_empty_without_reason_is_real_empty_list():
    r = _tool_list_devices(_WithNotes([], []), {})
    assert r.success is True
    assert json.loads(r.content) == []


def test_devices_still_return_plain_json_list():
    devices = [{"device_id": "0", "name": "RTL-SDR"}]
    r = _tool_list_devices(_WithNotes(devices, []), {})
    assert r.success is True
    assert json.loads(r.content) == devices


def test_legacy_manager_without_notes_still_works():
    r = _tool_list_devices(_Legacy(), {})
    assert r.success is True
    assert json.loads(r.content) == []
