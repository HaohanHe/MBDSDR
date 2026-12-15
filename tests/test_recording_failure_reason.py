# SPDX-License-Identifier: MIT
"""录制失败原因不能只进 stdout：`status.recording_error` 要能被工具面转述。

背景：`_recording_loop` 线程异常（建不出文件/写盘失败）与 `_write_recording_sidecar`
失败，旧实现各 `print()` 一句就没了。于是 `sdr_record_stop` 只能回「文件没有生成」，
把用户引去猜权限/磁盘；`sdr_status` 也看不见；sidecar 缺失时回放方还以为元数据齐全。

本文件钉住四件事：
  - 录制线程异常写进 `status.recording_error`（含异常类型），且不被 sidecar/收尾覆盖；
  - `sdr_record_stop` 在「文件没生成」「0 字节」时转述该原因；
  - 文件正常但 sidecar 失败时，成功回执追加 `警告:`；
  - `sdr_status` 文本在有原因时出行 `录制异常: …`，没有原因时不出行；
  - 新一轮 `start_recording` 清掉上一轮的失败原因。
"""
from __future__ import annotations

import types

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.sdr_backend import SDRBackend
from mbdsdr_ai.sdr_status import SDRStatus


def _bare_backend(**status_kwargs):
    """绕过 __init__ 造一个只带录制状态的最小后端。"""
    be = SDRBackend.__new__(SDRBackend)
    be.status = SDRStatus(connected=True, **status_kwargs)
    be._recording_stop_event = types.SimpleNamespace(
        is_set=lambda: False, set=lambda: None, clear=lambda: None)
    be._recording_start_time = 0.0
    be._recording_samples_total = 0
    be._recording_max_bytes = 0
    be.read_samples = lambda n: (_ for _ in ()).throw(OSError("LIBUSB_ERROR_NO_DEVICE(-4)"))
    return be


def test_recording_thread_error_is_recorded(tmp_path):
    be = _bare_backend(sample_rate_hz=2_400_000.0,
                       recording=True, recording_path=str(tmp_path / "x.cu8"))
    be._recording_loop(str(tmp_path / "x.cu8"), "cu8", 0, 1.0, 1)
    assert "OSError" in be.status.recording_error
    assert "NO_DEVICE" in be.status.recording_error


def test_stop_reports_backend_reason_when_file_missing(tmp_path):
    missing = str(tmp_path / "never.cu8")
    be = SDRBackend.__new__(SDRBackend)
    be.status = SDRStatus(connected=True, recording=True, recording_path=missing,
                          recording_error="OSError: 目录不可写")
    be.stop_recording = lambda: missing
    text, data = mod._record_stop(_Mgr(be))
    assert text.startswith("错误: 录制已停止，但文件没有生成")
    assert "后端原因: OSError: 目录不可写" in text
    assert data == {}


def test_stop_keeps_honest_unknown_when_no_reason(tmp_path):
    missing = str(tmp_path / "never2.cu8")
    be = SDRBackend.__new__(SDRBackend)
    be.status = SDRStatus(connected=True, recording=True, recording_path=missing)
    be.stop_recording = lambda: missing
    text, _ = mod._record_stop(_Mgr(be))
    assert "后端没把失败原因带回" in text


def test_stop_success_warns_about_sidecar_failure(tmp_path):
    path = tmp_path / "ok.cu8"
    path.write_bytes(b"\x00" * 2048)
    be = SDRBackend.__new__(SDRBackend)
    be.status = SDRStatus(connected=True, recording=True, recording_path=str(path),
                          recording_error="sidecar 元数据写入失败（OSError: 磁盘满）")
    be.stop_recording = lambda: str(path)
    text, data = mod._record_stop(_Mgr(be))
    assert text.startswith("录制已停止")
    assert "警告: sidecar 元数据写入失败" in text
    assert data == {"recording_path": str(path)}


def test_status_text_lists_recording_error_only_when_present():
    with_err = mod._format_status(SDRStatus(connected=True,
                                            recording_error="录制线程异常: OSError"))
    assert "录制异常: 录制线程异常: OSError" in with_err
    without = mod._format_status(SDRStatus(connected=True))
    assert "录制异常" not in without


def test_start_recording_clears_previous_error(tmp_path):
    be = SDRBackend.__new__(SDRBackend)
    be.status = SDRStatus(connected=True, recording_error="上一轮的失败原因")
    be._recording_stop_event = types.SimpleNamespace(
        is_set=lambda: False, set=lambda: None, clear=lambda: None)
    be._recording_format = "cu8"
    be._recording_gain = 1.0
    be._recording_decimation = 1
    be._recording_samples_total = 0
    be._recording_start_time = 0.0
    # 线程体换成空操作：本用例只关心重置，不关心真采数据。
    be._recording_loop = lambda *a, **k: None
    assert be.start_recording(str(tmp_path / "n.cu8"), 0, fmt="cu8") is True
    assert be.status.recording_error == ""


class _Mgr:
    def __init__(self, backend):
        self._backend = backend

    def get_active(self):
        return self._backend
