# SPDX-License-Identifier: MIT
"""PointingRunner：人工命令队列、后台线程与终态回收。"""
from __future__ import annotations

import threading

from mbdsdr_ai.pointing_runner import PointingRunner
from mbdsdr_ai.pointing_session import PointingRequest, PointingSession, PointingStage
from mbdsdr_ai.sky_pointing_pipeline import SolveOutcome


def _request():
    return PointingRequest("target", 1.0, 2.0, 3.0, 4.0)


def _session(calls):
    return PointingSession(
        mount_capabilities=lambda: calls.append("caps") or {"can_slew_radec": True},
        coarse_point=lambda az, el: calls.append("coarse") or {"dispatched": True},
        coarse_status=lambda: calls.append("coarse_status") or {
            "aligned": True, "pose_valid": True},
        fine_slew=lambda ra, dec: calls.append("fine") or {"dispatched": True},
        fine_status=lambda: calls.append("fine_status") or {"slewing": False},
        verify=lambda: calls.append("verify") or SolveOutcome(
            ok=True, residual_deg=0.1, matched_stars=5),
        abort=lambda: calls.append("abort") or {"dispatched": True},
    )


def test_runner_requires_two_approvals_and_finishes_off_main_thread():
    calls = []
    stages = []
    coarse_ready = threading.Event()
    fine_ready = threading.Event()
    aligned = threading.Event()

    def emit(snapshot):
        stages.append(snapshot.stage)
        if snapshot.stage is PointingStage.AWAIT_COARSE_APPROVAL:
            coarse_ready.set()
        elif snapshot.stage is PointingStage.AWAIT_FINE_APPROVAL:
            fine_ready.set()
        elif snapshot.stage is PointingStage.ALIGNED:
            aligned.set()

    runner = PointingRunner(_session(calls), emit, poll_interval_s=0.01)
    assert runner.start(_request()) is True
    assert coarse_ready.wait(2.0)
    assert calls == []
    runner.approve_coarse()
    assert fine_ready.wait(2.0)
    assert "fine" not in calls
    runner.approve_fine()
    assert aligned.wait(2.0)
    runner.join(2.0)
    assert not runner.is_alive()
    assert calls == ["coarse", "coarse_status", "caps", "fine",
                     "fine_status", "verify"]
    assert stages[-1] is PointingStage.ALIGNED


def test_abort_while_awaiting_approval_never_moves_hardware():
    calls = []
    waiting = threading.Event()
    aborted = threading.Event()

    def emit(snapshot):
        if snapshot.stage is PointingStage.AWAIT_COARSE_APPROVAL:
            waiting.set()
        elif snapshot.stage is PointingStage.ABORTED:
            aborted.set()

    runner = PointingRunner(_session(calls), emit, poll_interval_s=0.01)
    runner.start(_request())
    assert waiting.wait(2.0)
    runner.abort()
    assert aborted.wait(2.0)
    runner.join(2.0)
    assert calls == ["abort"]


def test_device_callback_runs_on_worker_not_caller_thread():
    calls = []
    caller = threading.get_ident()
    fine_ready = threading.Event()
    aligned = threading.Event()

    def emit(snapshot):
        if snapshot.stage is PointingStage.AWAIT_FINE_APPROVAL:
            fine_ready.set()
        elif snapshot.stage is PointingStage.ALIGNED:
            aligned.set()

    session = _session(calls)
    original = session._coarse_point

    def coarse(az, el):
        calls.append(("thread", threading.get_ident()))
        return original(az, el)

    session._coarse_point = coarse
    runner = PointingRunner(session, emit, poll_interval_s=0.01)
    runner.start(_request())
    runner.approve_coarse()
    assert fine_ready.wait(2.0)
    runner.approve_fine()
    assert aligned.wait(2.0)
    runner.join(2.0)
    assert ("thread", caller) not in calls
    assert any(isinstance(item, tuple) and item[0] == "thread" and item[1] != caller
               for item in calls)


def test_runner_can_be_reused_after_terminal_state():
    calls = []
    done = threading.Event()

    def emit(snapshot):
        if snapshot.stage is PointingStage.AWAIT_COARSE_APPROVAL:
            runner.approve_coarse()
        elif snapshot.stage is PointingStage.AWAIT_FINE_APPROVAL:
            runner.approve_fine()
        elif snapshot.stage is PointingStage.ALIGNED:
            done.set()

    runner = PointingRunner(_session(calls), emit, poll_interval_s=0.01)
    assert runner.start(_request())
    assert done.wait(2.0)
    runner.join(2.0)
    done.clear()
    assert runner.start(_request())
    assert done.wait(2.0)
    runner.join(2.0)
    assert calls.count("verify") == 2
