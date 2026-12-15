# SPDX-License-Identifier: MIT
"""`sdr_record_stop` 不许把「没生成文件」写成「文件: / 大小 0.0 KB」。

背景：旧实现 `path = backend.stop_recording()` 后直接
`size = os.path.getsize(path) if os.path.exists(path) else 0`，于是
  - 后端没给路径（空串）→ 回执是「文件: ⏎ 大小: 0.0 KB」，像写成功了一份空文件；
  - 录制线程建不出文件（目录不可写/盘满/中途断开）→ 同样回「大小: 0.0 KB」，
    并且把不可用的 `recording_path` 交给工作流当解码输入；
  - 定时录制/防爆盘自己收尾后再来停 → 只说「没有正在进行的录制」，
    刚那份文件的路径反而丢了（路径是查得出来的事实）。
本文件钉住这四类回执：成功才给路径，失败要 `错误:` 开头并说清哪一步没成。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_status import SDRStatus


class _Backend:
    def __init__(self, recording=True, recording_path="", stop_returns=None):
        self.status = SDRStatus(connected=True, recording=recording,
                                recording_path=recording_path)
        self._stop_returns = stop_returns
        self.stop_calls = 0

    def stop_recording(self):
        self.stop_calls += 1
        if self._stop_returns is not None:
            return self._stop_returns
        path = self.status.recording_path
        self.status.recording = False
        self.status.recording_path = ""
        return path


class _Mgr:
    def __init__(self, backend):
        self._backend = backend

    def get_active(self):
        return self._backend


def test_stop_reports_real_file_size(tmp_path):
    f = tmp_path / "a.cu8"
    f.write_bytes(b"\x01" * 4096)
    backend = _Backend(recording=True, recording_path=str(f))
    text, data = mod._record_stop(_Mgr(backend))
    assert text.startswith("录制已停止")
    assert str(f) in text
    assert "4.0 KB" in text
    assert data == {"recording_path": str(f)}
    assert backend.stop_calls == 1


def test_empty_path_is_an_error_not_an_empty_success():
    backend = _Backend(recording=True, recording_path="", stop_returns="")
    text, data = mod._record_stop(_Mgr(backend))
    assert text.startswith("错误: 录制已停止")
    assert "没有给出文件路径" in text
    assert "0.0 KB" not in text
    assert data == {}


def test_missing_file_is_an_error_and_not_handed_to_pipeline(tmp_path):
    missing = str(tmp_path / "never_created.cu8")
    backend = _Backend(recording=True, recording_path=missing,
                       stop_returns=missing)
    text, data = mod._record_stop(_Mgr(backend))
    assert text.startswith("错误: 录制已停止，但文件没有生成")
    assert missing in text
    assert "0.0 KB" not in text
    assert data == {}
    assert "sdr_status" in text


def test_zero_byte_file_is_an_error(tmp_path):
    f = tmp_path / "empty.cu8"
    f.write_bytes(b"")
    backend = _Backend(recording=True, recording_path=str(f),
                       stop_returns=str(f))
    text, data = mod._record_stop(_Mgr(backend))
    assert text.startswith("错误: 录制已停止，文件是 0 字节")
    assert str(f) in text
    assert data == {}


def test_auto_stopped_recording_still_reports_its_path(tmp_path):
    f = tmp_path / "timed.cu8"
    f.write_bytes(b"\x00" * 2048)
    backend = _Backend(recording=False, recording_path=str(f))
    text, data = mod._record_stop(_Mgr(backend))
    assert text.startswith("没有正在进行的录制（已自行结束")
    assert str(f) in text
    assert data == {"recording_path": str(f)}
    assert backend.stop_calls == 0


def test_nothing_recording_and_no_path():
    backend = _Backend(recording=False, recording_path="")
    assert mod._record_stop(_Mgr(backend)) == ("没有正在进行的录制", {})


def test_no_backend_is_not_a_failure():
    assert mod._record_stop(_Mgr(None)) == ("没有正在进行的录制", {})
