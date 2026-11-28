# SPDX-License-Identifier: MIT
"""扫描读空不得伪装成“扫完但没信号”。"""

from __future__ import annotations

import time

import numpy as np
import pytest

from mbdsdr_ai.core import SDRController, SDRUserError


class _EmptyReadRadio:
    def __init__(self, samples=None):
        self.samples = samples
        self.frequency_hz = 100_000_000.0
        self.read_calls = 0

    def get_frequency(self):
        return self.frequency_hz

    def set_frequency(self, hz):
        self.frequency_hz = float(hz)
        return True

    def read_samples(self, n):
        self.read_calls += 1
        return self.samples


def _controller(samples=None):
    radio = _EmptyReadRadio(samples)
    controller = SDRController(backend=radio, config_dir=None)
    controller._connected = True
    return controller, radio


def _wait_done(controller, handle):
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if controller._scans[handle]["done"]:
            return
        time.sleep(0.005)
    pytest.fail("扫描线程未在期限内结束")


def test_none_read_is_reported_as_scan_failure():
    controller, radio = _controller(samples=None)
    handle = controller.start_scan(100_000_000.0, 100_001_000.0, 25_000.0)
    _wait_done(controller, handle)

    assert radio.read_calls == 1
    with pytest.raises(SDRUserError, match="read_timeout"):
        controller.get_scan_results(handle)


def test_empty_read_is_reported_as_scan_failure():
    controller, radio = _controller(samples=np.empty(0, dtype=np.complex64))
    handle = controller.start_scan(100_000_000.0, 100_001_000.0, 25_000.0)
    _wait_done(controller, handle)

    assert radio.read_calls == 1
    with pytest.raises(SDRUserError, match="read_timeout"):
        controller.get_scan_results(handle)


def test_mcp_scan_query_reports_read_failure():
    from mbdsdr_ai.core.mcp_server import MCPToolSet

    controller, _ = _controller(samples=None)
    handle = controller.start_scan(100_000_000.0, 100_001_000.0, 25_000.0)
    _wait_done(controller, handle)

    result = MCPToolSet(controller).call_tool("get_scan_results", {"handle": handle})
    assert result.get("ok") is not True
    assert result.get("error")
    assert "read_timeout" in str(result)


def test_valid_iq_still_returns_results():
    samples = np.ones(8192, dtype=np.complex64)
    controller, radio = _controller(samples=samples)
    handle = controller.start_scan(100_000_000.0, 100_001_000.0, 25_000.0)
    _wait_done(controller, handle)

    assert radio.read_calls == 1
    assert isinstance(controller.get_scan_results(handle), list)
    assert controller.get_frequency() == pytest.approx(100_000_000.0)
