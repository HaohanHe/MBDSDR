# SPDX-License-Identifier: MIT
"""Behavior tests for the agent-facing two-stage pointing service.

The device callbacks here are test-only; production has no default simulator.
"""
from __future__ import annotations

import pytest

from mbdsdr_ai.pointing_session import PointingSession
from mbdsdr_ai.pointing_tools import (
    POINTING_TOOLS, PointingToolService, register_pointing_tools,
)
from mbdsdr_ai.sky_pointing_pipeline import SolveOutcome
from mbdsdr_ai.tool_registry import ToolRegistry


REQUEST = {
    "target_name": "M31",
    "ra_hours": 0.7123,
    "dec_deg": 41.269,
    "az_deg": 80.0,
    "el_deg": 35.0,
}


class DeviceCallbacks:
    """Small stateful callback double matching PointingSession's real API."""

    def __init__(self):
        self.coarse_moves = []
        self.fine_moves = []
        self.abort_calls = 0
        self.coarse_aligned = False
        self.pose_valid = False
        self.fine_slewing = True
        self.stop_result = True
        self.solves = 0
        self.solve_outcome = None

    def session(self):
        return PointingSession(
            mount_capabilities=lambda: {"can_slew_radec": True},
            coarse_point=self.coarse_point,
            coarse_status=self.coarse_status,
            fine_slew=self.fine_slew,
            fine_status=self.fine_status,
            verify=self.verify,
            abort=self.abort,
        )

    def coarse_point(self, az, el):
        self.coarse_moves.append((az, el))
        return {"dispatched": True, "ok": True}

    def coarse_status(self):
        return {"aligned": self.coarse_aligned, "pose_valid": self.pose_valid,
                "pose_source": "test"}

    def fine_slew(self, ra, dec):
        self.fine_moves.append((ra, dec))
        return {"dispatched": True, "ok": True}

    def fine_status(self):
        return {"slewing": self.fine_slewing}

    def verify(self):
        self.solves += 1
        if self.solve_outcome is not None:
            return self.solve_outcome
        return SolveOutcome(ok=True, residual_deg=0.1, matched_stars=12,
                            az_deg=80.0, alt_deg=35.0)

    def abort(self):
        self.abort_calls += 1
        return {"dispatched": self.stop_result, "ok": self.stop_result,
                "errors": [] if self.stop_result else ["设备未确认停止"]}


def service_for(device):
    return PointingToolService(lambda request: device.session())


def started(service, **overrides):
    result = service.start({**REQUEST, **overrides})
    assert result.success, result.error
    return result.data["task_id"]


def approve(service, task_id, phase):
    return service.approve({"task_id": task_id, "phase": phase})


def test_start_is_prehardware_and_requires_task_id():
    service = PointingToolService()
    result = service.start(REQUEST)
    assert result.success
    task_id = result.data["task_id"]
    assert result.data["stage"] == "await_coarse_approval"
    assert service._session is None  # noqa: SLF001 - proves no construction/motion

    poll = service.poll({"task_id": task_id})
    assert poll.success
    assert poll.data["stage"] == "await_coarse_approval"
    assert poll.data["aligned"] is False

    missing = service.poll({})
    assert not missing.success
    assert missing.error == "bad_request"

    empty = PointingToolService().poll({})
    assert empty.error == "session_required"

    wrong = service.poll({"task_id": "stale"})
    assert wrong.error == "session_mismatch"


def test_approve_without_injected_real_factory_fails_closed():
    service = PointingToolService()
    task_id = started(service)
    result = approve(service, task_id, "coarse")
    assert not result.success
    assert result.error == "hardware_unavailable"
    assert service._session is None  # noqa: SLF001


def test_two_stage_approval_and_real_solve_required_for_alignment():
    device = DeviceCallbacks()
    service = service_for(device)
    task_id = started(service)

    wrong_phase = approve(service, task_id, "fine")
    assert wrong_phase.error == "wrong_stage"
    assert device.coarse_moves == []

    coarse = approve(service, task_id, "coarse")
    assert coarse.success, coarse.error
    assert coarse.data["stage"] == "coarse_settling"
    assert device.coarse_moves == [(80.0, 35.0)]

    # No valid pose yet: remains settling and cannot advance to fine approval.
    settling = service.poll({"task_id": task_id})
    assert settling.data["stage"] == "coarse_settling"

    device.coarse_aligned = True
    device.pose_valid = True
    settled = service.poll({"task_id": task_id})
    assert settled.data["stage"] == "await_fine_approval"

    repeat = approve(service, task_id, "coarse")
    assert repeat.error == "wrong_stage"
    assert len(device.coarse_moves) == 1

    fine = approve(service, task_id, "fine")
    assert fine.success, fine.error
    assert fine.data["stage"] == "fine_settling"
    assert device.fine_moves

    device.fine_slewing = False
    verifying = service.poll({"task_id": task_id})
    assert verifying.data["stage"] == "verifying"
    aligned = service.poll({"task_id": task_id})
    assert aligned.data["stage"] == "aligned"
    assert aligned.data["aligned"] is True
    assert aligned.data["residual_deg"] == pytest.approx(0.1)
    assert device.solves == 1


def test_failed_solve_cannot_be_approved_as_aligned():
    device = DeviceCallbacks()
    device.solve_outcome = SolveOutcome(
        ok=False, error="sky_unavailable", reason="没有可用天空解算")
    service = service_for(device)
    task_id = started(service)
    approve(service, task_id, "coarse")
    device.coarse_aligned = True
    device.pose_valid = True
    service.poll({"task_id": task_id})
    approve(service, task_id, "fine")
    device.fine_slewing = False
    service.poll({"task_id": task_id})  # FINE_SETTLING -> VERIFYING
    result = service.poll({"task_id": task_id})
    assert not result.success
    assert result.data["stage"] == "failed"
    assert result.data["aligned"] is False
    assert result.error == "sky_unavailable"


def test_active_and_failed_tasks_cannot_be_overwritten():
    device = DeviceCallbacks()
    service = service_for(device)
    first = started(service, max_coarse_polls=1)
    blocked = service.start(REQUEST)
    assert blocked.error == "session_active"
    assert blocked.data["task_id"] == first

    approve(service, first, "coarse")
    # Exhaust the explicit poll cap to enter FAILED without private mutation.
    failed = service.poll({"task_id": first})
    assert failed.data["stage"] == "failed"
    assert failed.error == "coarse_timeout"
    assert service.start(REQUEST).error == "session_active"

    device.stop_result = False
    abort = service.abort({"task_id": first})
    assert abort.error == "abort_failed"
    assert abort.data["device_may_still_move"] is True
    assert abort.data["stop_confirmed"] is False
    assert service.start(REQUEST).error == "session_active"

    device.stop_result = True
    confirmed = service.abort({"task_id": first})
    assert confirmed.success
    assert confirmed.data["stage"] == "aborted"
    assert confirmed.data["stop_confirmed"] is True
    assert confirmed.data["abort_acknowledged"] is True
    assert confirmed.data["stationary_confirmed"] is False
    assert confirmed.data["device_may_still_move"] is True
    assert "尚未回读机械停稳" in confirmed.data["message"]
    second = started(service)
    assert second != first


def test_prehardware_abort_does_not_claim_device_stop():
    service = PointingToolService()
    task_id = started(service)
    result = service.abort({"task_id": task_id})
    assert result.success
    assert result.data["stage"] == "aborted"
    assert result.data["stop_confirmed"] is True
    assert result.data["abort_acknowledged"] is False
    assert result.data["stationary_confirmed"] is None
    assert result.data["device_may_still_move"] is False
    assert "尚未构造硬件会话" in result.data["message"]
    assert service.start(REQUEST).success


def test_start_rejects_non_json_numbers_and_fractional_poll_limits():
    service = PointingToolService()
    for overrides in ({"ra_hours": True}, {"dec_deg": "41.2"},
                      {"max_coarse_polls": 1.5}, {"max_fine_polls": True}):
        result = service.start({**REQUEST, **overrides})
        assert result.error == "bad_request", overrides
        assert service._request is None  # noqa: SLF001


def test_aligned_abort_does_not_claim_new_stop_confirmation():
    device = DeviceCallbacks()
    service = service_for(device)
    task_id = started(service)
    approve(service, task_id, "coarse")
    device.coarse_aligned = True
    device.pose_valid = True
    service.poll({"task_id": task_id})
    approve(service, task_id, "fine")
    device.fine_slewing = False
    service.poll({"task_id": task_id})
    service.poll({"task_id": task_id})
    stops_before = device.abort_calls

    result = service.abort({"task_id": task_id})
    assert result.success
    assert result.data["stage"] == "aligned"
    assert result.data["already_aligned"] is True
    assert result.data["stop_confirmed"] is False
    assert result.data["device_stop_confirmed"] is False
    assert device.abort_calls == stops_before


def test_registry_exposes_schemas_and_write_grades():
    from scripts import ai_tool_consistency as atc

    registry = ToolRegistry()
    service = register_pointing_tools(registry)
    assert isinstance(service, PointingToolService)
    assert set(POINTING_TOOLS) <= set(registry.tools)
    assert registry.is_write_tool("pointing_approve")
    assert not registry.is_write_tool("pointing_start")
    assert not registry.is_write_tool("pointing_poll")
    assert registry.is_write_tool("pointing_abort")

    report = atc.scan_registry(registry)
    pointing_issues = [issue for issue in report["fatal"] + report["drift"]
                       if issue.get("tool", "").startswith("pointing_")]
    assert not pointing_issues, pointing_issues

    approved = registry.call_from_model({
        "id": "call-1", "type": "function",
        "function": {"name": "pointing_approve",
                      "arguments": {"task_id": "missing", "phase": "coarse"}},
    })
    assert not approved.success
    assert approved.error == "manual_gate_required"


def test_mcp_gate_binds_approval_and_shares_agent_task(tmp_path, monkeypatch):
    from mbdsdr_ai.agent import MBDSDRAgent
    from mbdsdr_ai.config import AgentConfig
    from mbdsdr_ai.core.mcp_server import MCPToolSet
    import mbdsdr_ai.tx_guard as tx_guard
    from mbdsdr_ai.tx_guard import (issue_confirmation, reset_tx_audit,
                                    reset_tx_gate)

    original_audit = tx_guard.get_tx_audit()
    original_gate = tx_guard.get_tx_gate()
    # reset_*() rebind process globals; monkeypatch restores the exact original
    # instances after this test instead of leaving a deleted tmp audit path or
    # replacing another test's already-armed gate with a fresh object.
    monkeypatch.setattr(tx_guard, "_AUDIT", original_audit)
    monkeypatch.setattr(tx_guard, "_GATE", original_gate)
    monkeypatch.setenv("MBDSDR_TX_AUDIT_PATH",
                       str(tmp_path / "pointing_tx_audit.jsonl"))
    reset_tx_audit()
    reset_tx_gate()
    agent = MBDSDRAgent(AgentConfig(api_key=""))
    mcp = MCPToolSet(agent)
    try:
        started_result = mcp.call_tool("pointing_start", dict(REQUEST))
        assert started_result["ok"] is True
        task_id = started_result["task_id"]
        # Agent and MCP must operate on the same task, not independent stores.
        assert agent.pointing_tools._task_id == task_id  # noqa: SLF001

        gated = mcp.call_tool("pointing_approve", {
            "task_id": task_id, "phase": "coarse"})
        assert gated["code"] == "manual_gate_required"
        assert agent.pointing_tools._session is None  # noqa: SLF001

        token = issue_confirmation("pointing_approve", {
            "task_id": task_id, "phase": "coarse"})
        wrong_phase = mcp.call_tool("pointing_approve", {
            "task_id": task_id, "phase": "fine", "confirm_token": token})
        assert wrong_phase["code"] == "manual_gate_required"

        token = issue_confirmation("pointing_approve", {
            "task_id": task_id, "phase": "coarse"})
        approved = mcp.call_tool("pointing_approve", {
            "task_id": task_id, "phase": "coarse", "confirm_token": token})
        assert approved["ok"] is False
        assert approved["error"] == "hardware_unavailable"
        assert approved["task_id"] == task_id
        assert "approved_phase" not in approved

        # The token was consumed by the outer gate even though the real factory
        # was absent; a retry must require fresh authorization.
        reused = mcp.call_tool("pointing_approve", {
            "task_id": task_id, "phase": "coarse", "confirm_token": token})
        assert reused["code"] == "manual_gate_required"
    finally:
        mcp.controller = None
        reset_tx_gate()
        reset_tx_audit()
