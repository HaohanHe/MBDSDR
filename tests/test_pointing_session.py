# SPDX-License-Identifier: MIT
"""P1-10 指向闭环状态机：人工门、能力位、残差终判与 Abort。"""
from __future__ import annotations

import math

import pytest

from mbdsdr_ai.pointing_session import PointingRequest, PointingSession, PointingStage
from mbdsdr_ai.sky_pointing_pipeline import SolveOutcome


class Rig:
    def __init__(self):
        self.calls = []
        self.coarse = {"dispatched": True, "aligned": True, "pose_valid": True}
        self.caps = {"can_slew_radec": True}
        self.fine = {"ok": True}
        self.fine_status = {"slewing": False, "source": "model"}
        self.outcome = SolveOutcome(ok=True, residual_deg=0.2, within_tolerance=True,
                                    matched_stars=8, az_deg=120.0, alt_deg=30.0)
        self.abort_result = {"dispatched": True}
        self.session = PointingSession(
            mount_capabilities=lambda: self._record("caps", self.caps),
            coarse_point=lambda az, el: self._record("coarse", self.coarse),
            coarse_status=lambda: self._record("coarse_status", self.coarse),
            fine_slew=lambda ra, dec: self._record("fine", self.fine),
            fine_status=lambda: self._record("fine_status", self.fine_status),
            verify=lambda: self._record("verify", self.outcome),
            abort=lambda: self._record("abort", self.abort_result),
        )

    def _record(self, name, value):
        self.calls.append(name)
        return value

    def start(self, **kwargs):
        values = dict(target_name="NOAA 19", ra_hours=12.0, dec_deg=10.0,
                      az_deg=120.0, el_deg=30.0)
        values.update(kwargs)
        return self.session.start(PointingRequest(**values))

    def to_fine_approval(self):
        self.start()
        self.session.approve_coarse()
        return self.session.poll()


def test_no_device_action_before_two_human_approvals():
    rig = Rig()
    snap = rig.start()
    assert snap.stage is PointingStage.AWAIT_COARSE_APPROVAL
    assert rig.calls == []
    rig.session.approve_coarse()
    assert rig.calls == ["coarse"]
    snap = rig.session.poll()
    assert snap.stage is PointingStage.AWAIT_FINE_APPROVAL
    assert rig.calls == ["coarse", "coarse_status"]
    rig.session.approve_fine()
    assert rig.calls == ["coarse", "coarse_status", "caps", "fine"]


def test_mount_capability_missing_blocks_fine_motion():
    rig = Rig()
    rig.caps = {"can_slew_radec": False}
    rig.to_fine_approval()
    snap = rig.session.approve_fine()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "mount_capability_missing"
    assert "fine" not in rig.calls


def test_coarse_requires_real_pose_and_aligned_true():
    rig = Rig()
    rig.start()
    rig.session.approve_coarse()
    rig.coarse = {"aligned": True, "pose_valid": False}
    assert rig.session.poll().stage is PointingStage.COARSE_SETTLING
    rig.coarse = {"aligned": False, "pose_valid": True}
    assert rig.session.poll().stage is PointingStage.COARSE_SETTLING
    assert rig.session.snapshot().stage is not PointingStage.AWAIT_FINE_APPROVAL


def test_only_image_residual_can_declare_aligned():
    rig = Rig()
    rig.to_fine_approval()
    rig.session.approve_fine()
    assert rig.session.poll().stage is PointingStage.VERIFYING
    snap = rig.session.poll()
    assert snap.stage is PointingStage.ALIGNED
    assert snap.aligned is True and snap.residual_deg == 0.2
    assert rig.calls[-1] == "verify"


def test_model_position_and_solver_flag_do_not_override_residual():
    rig = Rig()
    rig.to_fine_approval()
    rig.session.approve_fine()
    rig.session.poll()
    rig.outcome = SolveOutcome(ok=True, residual_deg=0.8, within_tolerance=True,
                               matched_stars=8)
    snap = rig.session.poll()
    assert snap.stage is PointingStage.FAILED
    assert snap.aligned is False
    assert snap.error == "residual_too_large"
    assert rig.fine_status["source"] == "model"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), None])
def test_nonfinite_or_missing_residual_never_aligned(bad):
    rig = Rig()
    rig.to_fine_approval()
    rig.session.approve_fine()
    rig.session.poll()
    rig.outcome = SolveOutcome(ok=True, residual_deg=bad)
    snap = rig.session.poll()
    assert snap.stage is PointingStage.FAILED
    assert snap.aligned is False
    assert snap.error == "residual_missing"


def test_poll_limits_are_explicit_and_deterministic():
    rig = Rig()
    rig.start(max_coarse_polls=2)
    rig.session.approve_coarse()
    rig.coarse = {"aligned": False, "pose_valid": True}
    assert rig.session.poll().stage is PointingStage.COARSE_SETTLING
    snap = rig.session.poll()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "coarse_timeout"
    assert rig.calls.count("coarse_status") == 2


def test_fine_timeout_does_not_claim_alignment():
    rig = Rig()
    rig.start(max_fine_polls=1)
    rig.session.approve_coarse()
    rig.session.poll()
    rig.fine_status = {"slewing": True}
    rig.session.approve_fine()
    snap = rig.session.poll()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "fine_timeout"
    assert "verify" not in rig.calls


def test_verification_runs_once_per_fine_cycle():
    rig = Rig()
    rig.to_fine_approval()
    rig.session.approve_fine()
    rig.session.poll()
    rig.session.poll()
    rig.session.poll()
    assert rig.calls.count("verify") == 1


def test_abort_confirmed_is_terminal_and_blocks_late_poll():
    rig = Rig()
    rig.start()
    rig.session.approve_coarse()
    snap = rig.session.abort()
    assert snap.stage is PointingStage.ABORTED
    count = len(rig.calls)
    assert rig.session.poll().stage is PointingStage.ABORTED
    assert len(rig.calls) == count


def test_abort_failure_warns_motion_may_continue():
    rig = Rig()
    rig.start()
    rig.session.approve_coarse()
    rig.abort_result = {"dispatched": False}
    snap = rig.session.abort()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "abort_failed"
    assert "可能仍在运动" in snap.message


def test_callback_exception_is_structured_failure():
    rig = Rig()
    rig.start()

    def broken(_az, _el):
        raise RuntimeError("device gone")

    rig.session._coarse_point = broken
    snap = rig.session.approve_coarse()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "coarse_point_failed"
    assert "device gone" in snap.message


def test_request_validation_rejects_nonfinite_and_bad_limits():
    for kwargs in ({"ra_hours": math.nan}, {"dec_deg": 91.0},
                   {"az_deg": -1.0}, {"max_coarse_polls": 0}):
        with pytest.raises(ValueError):
            Rig().start(**kwargs)
