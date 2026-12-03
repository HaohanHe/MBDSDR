# SPDX-License-Identifier: MIT
"""统一观测会话行为测试：不依赖真实硬件，不把测试替身当成实测能力。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pytest

from mbdsdr_ai.core.mcp_server import (MCPToolSet, ToolCallGate, _TOOL_DOMAIN,
                                       _build_tool_table, tool_domain_view,
                                       unmapped_tool_names)
from mbdsdr_ai.observation_session import (OBSERVATION_DOMAIN, OBSERVATION_TOOLS,
                                           ObservationSession, SessionState,
                                           ToolExecutor, register_observation_tools)
from mbdsdr_ai.tool_policy import ToolPolicy
from mbdsdr_ai.tool_registry import ToolRegistry, ToolResult
from mbdsdr_ai.tx_guard import get_tx_gate


def _token():
    return get_tx_gate().arm(ttl_s=60)


def _identified(tmp_path, **kwargs):
    registry = ToolRegistry()
    session = ObservationSession(registry, **kwargs)
    register_observation_tools(registry, session)
    result = registry.call("observation_identify_target", {
        "azimuth_deg": 120.0, "elevation_deg": 30.0, "frequency_hz": 137_000_000.0,
    })
    assert result.success
    assert session.state is SessionState.IDENTIFIED
    return registry, session


class _GimbalDouble:
    """仅记录指令是否到达，不提供任何真实姿态或对准结论。"""
    def __init__(self, dispatched=True):
        self.status = SimpleNamespace(connected=True)
        self.dispatched = dispatched
        self.calls = []

    def point_to(self, az, el):
        self.calls.append((az, el))
        return {"dispatched": self.dispatched, "pose_valid": False,
                "aligned": False, "error": "" if self.dispatched else "未确认"}


class _BackendDouble:
    def __init__(self, samples=True):
        self.status = SimpleNamespace(connected=True, gain_db=0.0)
        self.device = SimpleNamespace(name="test-double", device_type="test")
        self.samples = samples
        self.frequencies = []

    def set_frequency(self, hz):
        self.frequencies.append(hz)
        return True

    def get_sample_rate(self):
        return 8000.0

    def read_samples(self, n):
        return np.full(min(n, 128), 0.1 + 0.0j, dtype=np.complex64) if self.samples else None


class _SDRDouble:
    def __init__(self, backend):
        self._backend = backend

    def is_connected(self):
        return True


def _pointed(tmp_path, *, gimbal=None, samples=True):
    registry, session = _identified(tmp_path, gimbal=gimbal or _GimbalDouble(),
                                    sdr=_SDRDouble(_BackendDouble(samples)))
    result = registry.call("observation_point_target", {"confirm_token": _token()})
    assert result.success
    assert session.state is SessionState.POINTED
    return registry, session


def test_observation_catalog_schema_and_domain():
    registry = ToolRegistry()
    register_observation_tools(registry, ObservationSession(registry))
    assert set(OBSERVATION_TOOLS) <= set(registry.get_tool_names())
    for name in OBSERVATION_TOOLS:
        tool = registry.tools[name]
        assert tool["category"] == OBSERVATION_DOMAIN
        if name != "observation_identify_target":
            assert "confirm_token" in tool["definition"]["function"]["parameters"]["properties"]
        assert registry.is_write_tool(name) is (name != "observation_identify_target")
    mcp_names = {t["name"] for t in _build_tool_table()}
    assert set(OBSERVATION_TOOLS) <= mcp_names
    assert all(_TOOL_DOMAIN[n] == OBSERVATION_DOMAIN for n in OBSERVATION_TOOLS)
    assert unmapped_tool_names() == []
    assert set(OBSERVATION_TOOLS) <= set(tool_domain_view()[OBSERVATION_DOMAIN])


def test_identify_requires_real_target_information():
    registry = ToolRegistry()
    session = ObservationSession(registry)
    register_observation_tools(registry, session)
    result = registry.call("observation_identify_target", {"satellite_name": "not-a-satellite"})
    assert not result.success
    assert result.error == "target_not_identified"
    assert session.state is SessionState.FAILED
    assert not session.target


def test_missing_hardware_is_explicit_and_does_not_advance(tmp_path):
    registry, session = _identified(tmp_path)
    result = registry.call("observation_point_target", {"confirm_token": _token()})
    assert not result.success and result.error == "hardware_unavailable"
    assert session.state is SessionState.FAILED
    assert "云台" in result.content


def test_point_requires_prior_identification(tmp_path):
    registry = ToolRegistry()
    session = ObservationSession(registry)
    register_observation_tools(registry, session)
    result = registry.call("observation_point_target", {"confirm_token": _token()})
    assert not result.success and result.error == "invalid_session_state"


def test_point_requires_confirmation_before_hardware(tmp_path):
    gimbal = _GimbalDouble()
    registry, session = _identified(tmp_path, gimbal=gimbal)
    denied = registry.call("observation_point_target", {"arm_manual": True})
    assert not denied.success and denied.error == "manual_gate_required"
    assert denied.data["gated"] is True
    assert gimbal.calls == []
    allowed = registry.call("observation_point_target", {"confirm_token": _token()})
    assert allowed.success, allowed.to_dict()
    assert session.state is SessionState.POINTED
    assert gimbal.calls == [(120.0, 30.0)]
    assert allowed.data["pointing"]["pose_valid"] is False


def test_point_backend_rejection_is_not_success(tmp_path):
    registry, session = _identified(tmp_path, gimbal=_GimbalDouble(False))
    result = registry.call("observation_point_target", {"confirm_token": _token()})
    assert not result.success and result.error == "pointing_failed"
    assert session.state is SessionState.FAILED


def test_record_gate_runs_before_any_file_or_hardware_side_effect(tmp_path):
    backend = _BackendDouble()
    registry, session = _pointed(tmp_path, gimbal=_GimbalDouble())
    session.sdr = _SDRDouble(backend)
    path = tmp_path / "blocked"
    result = registry.call("observation_tune_and_record", {
        "output_path": str(path), "duration_s": 0.1,
    })
    assert not result.success and result.error == "manual_gate_required"
    assert backend.frequencies == []
    assert not list(tmp_path.glob("blocked*"))


def test_record_no_samples_fails_without_product(tmp_path):
    registry, session = _pointed(tmp_path, samples=False)
    result = registry.call("observation_tune_and_record", {
        "output_path": str(tmp_path / "empty"), "duration_s": 0.1,
        "confirm_token": _token(),
    })
    assert not result.success and result.error == "no_samples"
    assert session.state is SessionState.FAILED
    assert session.artifacts == {}


def test_record_real_file_then_decode_failure_is_honest(tmp_path):
    registry, session = _pointed(tmp_path)
    recorded = registry.call("observation_tune_and_record", {
        "output_path": str(tmp_path / "capture"), "duration_s": 0.1,
        "confirm_token": _token(),
    })
    assert recorded.success
    assert session.state is SessionState.RECORDED
    artifacts = session.artifacts
    assert artifacts["samples"] > 0
    assert artifacts["audio_path"]
    from pathlib import Path
    assert Path(artifacts["iq_path"]).stat().st_size > 0
    assert Path(artifacts["audio_path"]).stat().st_size > 0
    # 测试替身只产生恒定 IQ，不含 APT 同步：真实解码器必须拒绝，不能兜底出图。
    decoded = registry.call("observation_decode_product", {
        "decode_kind": "apt", "confirm_token": _token(),
    })
    assert not decoded.success and decoded.error == "decode_failed"
    assert session.state is SessionState.FAILED


def test_decode_completion_and_missing_product(tmp_path):
    registry, session = _pointed(tmp_path)
    missing = registry.call("observation_decode_product", {
        "decode_kind": "sstv", "confirm_token": _token(),
    })
    assert not missing.success and missing.error == "product_unavailable"

    # 文件存在性是前置条件；仅创建空文件，不伪造解码样本。
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"")
    session.artifacts["audio_path"] = str(audio)
    session.decoder = lambda kind, args: {"success": True, "mode": "test-double"}
    decoded = registry.call("observation_decode_product", {
        "decode_kind": "sstv", "confirm_token": _token(),
    })
    assert decoded.success
    assert session.state is SessionState.COMPLETE
    assert session.artifacts["product"]["mode"] == "test-double"


def test_executor_gates_atomic_registry_writes():
    registry = ToolRegistry()
    calls = []
    registry.register("sdr_set_frequency", "test write", {
        "type": "object", "properties": {"frequency_hz": {"type": "number"}},
        "required": ["frequency_hz"],
    }, lambda args: calls.append(args) or ToolResult(True, "ok"), category="sdr", write=True)
    executor = ToolExecutor(registry, ToolCallGate(policy=ToolPolicy(), source="test"))
    denied = executor.call("sdr_set_frequency", {"frequency_hz": 100e6})
    assert not denied.success and calls == []
    allowed = executor.call("sdr_set_frequency", {
        "frequency_hz": 100e6, "confirm_token": _token(),
    })
    assert allowed.success and len(calls) == 1


def test_executor_observation_path_consumes_token_once(tmp_path):
    gimbal = _GimbalDouble()
    registry, session = _identified(tmp_path, gimbal=gimbal)
    executor = ToolExecutor(registry, ToolCallGate(policy=ToolPolicy(), source="test"))
    session.executor = executor
    result = executor.call("observation_point_target", {"confirm_token": _token()})
    assert result.success, result.to_dict()
    assert gimbal.calls == [(120.0, 30.0)]
    assert session.state is SessionState.POINTED


def test_mcp_observation_no_hardware_envelope():
    toolset = MCPToolSet()
    out = toolset.call_tool("observation_identify_target", {
        "azimuth_deg": 120.0, "elevation_deg": 30.0, "frequency_hz": 137e6,
    })
    assert out.success
    assert json.loads(out.content)["state"] == "identified"
    denied = toolset.call_tool("observation_point_target", {})
    assert denied["ok"] is False and denied["outcome"] == "gated"
    gated = toolset.call_tool("observation_point_target", {"confirm_token": _token()})
    assert not gated.success and "云台" in gated.content
