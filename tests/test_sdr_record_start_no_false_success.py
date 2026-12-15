# SPDX-License-Identifier: MIT
"""`sdr_record_start` 不许假成功：后端没开录就不能回「开始录制」。

背景：`_record_start` 旧实现忽略 `backend.start_recording()` 的返回值，照样回
「开始录制 / 路径: 新文件」。而该后端方法在「未连接」与「已经在录」两种情况下
都返回 False——已经在录时文件其实还写在旧路径上，回执却把新路径当成真值，
后续 `recording_path` 会被直接喂给解码步骤。本文件钉住：
  - 真开录 → 回「开始录制」并带 recording_path；
  - 已在录 → `错误:` 开头 + 当前文件路径 + 先 stop 的下一步，且不谎报新路径；
  - 启动失败 → `错误:` 开头 + 后端原因（没有原因时明说「未给出原因」）。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_status import SDRStatus


class _Backend:
    def __init__(self, started=True, recording=False, recording_path="",
                 error=""):
        self._started = started
        self.status = SDRStatus(
            connected=True, recording=recording,
            recording_path=recording_path, error=error)
        self.started_calls = []

    def get_frequency(self):
        return 98_000_000.0

    def get_sample_rate(self):
        return 2_400_000.0

    def start_recording(self, path, duration=0, fmt="cf32", gain=1.0,
                        decimation=1):
        self.started_calls.append(path)
        return self._started


class _Mgr:
    def __init__(self, backend):
        self._backend = backend

    def get_active(self):
        return self._backend


def _run(monkeypatch, tmp_path, backend, args=None):
    monkeypatch.setattr(mod.os.path, "expanduser", lambda p: str(tmp_path))
    text, data = mod._record_start(_Mgr(backend), args or {})
    return text, data


def test_started_recording_reports_new_path(monkeypatch, tmp_path):
    backend = _Backend(started=True)
    text, data = _run(monkeypatch, tmp_path, backend,
                      {"save_path": str(tmp_path / "a.cu8")})
    assert text.startswith("开始录制")
    assert data["recording_path"] == str(tmp_path / "a.cu8")


def test_already_recording_is_an_error_not_a_success(monkeypatch, tmp_path):
    backend = _Backend(started=False, recording=True,
                       recording_path="/old/b.cu8")
    text, data = _run(monkeypatch, tmp_path, backend,
                      {"save_path": str(tmp_path / "new.cu8")})
    assert text.startswith("错误: 已在录制中")
    assert "/old/b.cu8" in text
    assert "sdr_record_stop" in text
    assert "开始录制" not in text
    assert data == {}


def test_start_failure_carries_backend_reason(monkeypatch, tmp_path):
    backend = _Backend(started=False, error="写盘失败: 磁盘已满")
    text, data = _run(monkeypatch, tmp_path, backend,
                      {"save_path": str(tmp_path / "c.cu8")})
    assert text.startswith("错误: 录制启动失败")
    assert "磁盘已满" in text
    assert data == {}


def test_start_failure_without_reason_says_so(monkeypatch, tmp_path):
    backend = _Backend(started=False, error="")
    text, _ = _run(monkeypatch, tmp_path, backend,
                   {"save_path": str(tmp_path / "d.cu8")})
    assert "未给出原因" in text
    assert "开始录制" not in text
