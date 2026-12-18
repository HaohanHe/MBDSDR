# SPDX-License-Identifier: MIT
"""打开 IQ 文件失败必须带真实原因，不许猜成「格式不支持或文件损坏」。

背景：`SDRBackendManager.open_iq_file` 在 `FileIQBackend.connect()` 失败时直接
`return None`，不记任何原因；`sdr_open_iq_file` 工具只能猜「格式不支持或文件损坏」。
两种情形处理动作完全不同（长度不足 vs 采样参数不匹配），猜错就把用户引向换文件。
本文件钉住：
  - 管理器把 `status.error` 原句写进 `last_connect_notice`（带前缀）；
  - 工具优先照写该原因（含旧源未释放的 `last_conflict`）；
  - 两者都没有时明说「没有留下失败原因（这不等于文件损坏）」并给显式参数提示。
"""
from __future__ import annotations

import types

import pytest

from mbdsdr_ai import sdr_backend as sb
from mbdsdr_ai import sdr_tools
from mbdsdr_ai.sdr_status import SDRStatus


class _FakeFileIQ:
    error = "不是有效的 IQ 文件：长度 0 字节（至少需要一帧 cu8）"

    def __init__(self, path, sample_rate, center_freq, loop, fmt):
        self.device = types.SimpleNamespace(device_id="iqfile:x", name="IQ 文件")
        self.status = SDRStatus(connected=False, error=self.error)

    def connect(self):
        return False

    def disconnect(self):
        pass


@pytest.fixture()
def manager(monkeypatch):
    monkeypatch.setattr(sb.SDRBackendManager, "_discover", lambda self: None)
    monkeypatch.setattr(sb, "FileIQBackend", _FakeFileIQ)
    mgr = sb.SDRBackendManager()
    mgr.active_backend = None
    return mgr


def test_manager_records_why_open_failed(manager):
    assert manager.open_iq_file("x.cu8") is None
    notice = manager.last_connect_notice
    assert notice.startswith("打开 IQ 文件失败：")
    assert "长度 0 字节" in notice


def test_tool_reports_manager_reason(monkeypatch, tmp_path):
    path = tmp_path / "x.cu8"
    path.write_bytes(b"")

    class _Mgr:
        last_connect_notice = "打开 IQ 文件失败：不是有效的 IQ 文件：长度 0 字节"
        last_conflict = ""

        def open_iq_file(self, *a, **kw):
            return None

    res = sdr_tools._tool_open_iq_file(_Mgr(), {"path": str(path)})
    assert res.success is False
    assert "长度 0 字节" in res.content
    assert "文件损坏" not in res.content


def test_tool_reports_conflict_when_no_notice(monkeypatch, tmp_path):
    path = tmp_path / "y.cu8"
    path.write_bytes(b"")

    class _Mgr:
        last_connect_notice = ""
        last_conflict = "旧源 rtl:0 未完全释放，已取消切换到 IQ 文件 y.cu8"

        def open_iq_file(self, *a, **kw):
            return None

    res = sdr_tools._tool_open_iq_file(_Mgr(), {"path": str(path)})
    assert "旧源 rtl:0 未完全释放" in res.content


def test_tool_without_reason_does_not_blame_the_file(monkeypatch, tmp_path):
    path = tmp_path / "z.cu8"
    path.write_bytes(b"")

    class _Mgr:
        last_connect_notice = ""
        last_conflict = ""

        def open_iq_file(self, *a, **kw):
            return None

    res = sdr_tools._tool_open_iq_file(_Mgr(), {"path": str(path)})
    assert "没有留下失败原因" in res.content
    assert "这不等于文件损坏" in res.content
    assert "format=cu8/cfile/cs16/npy" in res.content
