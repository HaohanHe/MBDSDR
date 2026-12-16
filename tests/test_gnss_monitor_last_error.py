# SPDX-License-Identifier: MIT
"""RealGNSSMonitor.last_error：透传 reader 最近失败原因；无 reader/异常安全回落 None。

（2026-12-17 常驻在线修复批：主窗 GNSS 自动探测失败时用 last_error 补 detail。）
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from mbdsdr_ai.gnss_monitor import RealGNSSMonitor  # noqa: E402


class _Reader:
    def __init__(self, last_error=None):
        self.last_error = last_error


class _BoomReader:
    @property
    def last_error(self):
        raise RuntimeError("boom")


def test_last_error_passes_through_reader_error():
    m = RealGNSSMonitor()
    m._reader = _Reader("PermissionError: COM4 busy")
    assert m.last_error == "PermissionError: COM4 busy"


def test_last_error_none_and_exception_safe():
    m = RealGNSSMonitor()
    m._reader = None
    assert m.last_error is None
    m._reader = _Reader(None)
    assert m.last_error is None
    m._reader = _Reader("")
    assert m.last_error is None
    m._reader = _BoomReader()
    assert m.last_error is None


if __name__ == "__main__":
    test_last_error_passes_through_reader_error()
    test_last_error_none_and_exception_safe()
    print("PASS test_gnss_monitor_last_error")
