# SPDX-License-Identifier: MIT
"""T3 云台机械限位契约测试（纯 Python，不连接硬件）。"""
from __future__ import annotations

import math

import pytest

from mbdsdr_ai.gimbal import (
    GimbalController,
    GimbalPose,
    GimbalStatus,
    resolve_gimbal_target,
)


def test_default_limits_keep_legacy_normalization_and_clamp():
    status = GimbalStatus()
    target, clamped, notes = resolve_gimbal_target(-10.0, 100.0, status)
    assert target.azimuth == pytest.approx(350.0)
    assert target.elevation == pytest.approx(90.0)
    assert clamped["elevation"]["limits"] == [0.0, 90.0]
    assert clamped["azimuth"]["normalized"] == pytest.approx(350.0)
    assert notes


def test_configured_limits_are_applied_and_disclosed():
    ctrl = GimbalController()
    sent = []
    ctrl.use_board(lambda method, params: sent.append((method, params)) or {"ok": True})
    limits = ctrl.set_limits(30.0, 60.0, 10.0, 20.0)
    assert limits == {"az_min": 30.0, "az_max": 60.0,
                      "el_min": 10.0, "el_max": 20.0}

    result = ctrl.point_to(100.0, 30.0)
    assert result["target_az"] == pytest.approx(60.0)
    assert result["target_el"] == pytest.approx(20.0)
    assert result["requested_az"] == pytest.approx(100.0)
    assert result["requested_el"] == pytest.approx(30.0)
    assert result["clamped"]["azimuth"]["limits"] == [30.0, 60.0]
    assert result["clamped"]["elevation"]["limits"] == [10.0, 20.0]
    assert "已夹到" in result["note"]
    assert sent == [("gimbal_set", {"az": 60.0, "el": 20.0})]


@pytest.mark.parametrize("limits", [
    (-1.0, 60.0, 0.0, 90.0),
    (60.0, 30.0, 0.0, 90.0),
    (0.0, 361.0, 0.0, 90.0),
    (0.0, 360.0, -1.0, 90.0),
    (0.0, 360.0, 20.0, 10.0),
    (0.0, 360.0, 0.0, 91.0),
    (float("nan"), 360.0, 0.0, 90.0),
])
def test_invalid_limit_ranges_are_rejected(limits):
    ctrl = GimbalController()
    with pytest.raises(ValueError):
        ctrl.set_limits(*limits)


def test_non_finite_target_is_rejected_not_guessed():
    ctrl = GimbalController()
    with pytest.raises(ValueError):
        ctrl.point_to(float("nan"), 10.0)
    with pytest.raises(ValueError):
        ctrl.point_to(10.0, float("inf"))


def test_satellite_alignment_uses_applied_limited_target():
    ctrl = GimbalController()
    ctrl.set_limits(30.0, 60.0, 10.0, 20.0)
    ctrl.set_pose_provider(lambda: GimbalPose(azimuth=60.0, elevation=20.0))
    result = ctrl.point_to_satellite(100.0, 30.0, beamwidth_deg=10.0)
    assert result["target_az"] == pytest.approx(60.0)
    assert result["target_el"] == pytest.approx(20.0)
    assert result["pose_valid"] is True
    assert result["aligned"] is True


def test_sweep_records_applied_angles_and_deduplicates_limit_clamps():
    ctrl = GimbalController()
    sent = []
    ctrl.use_board(lambda method, params: sent.append((method, params)) or {"ok": True})
    ctrl.set_limits(30.0, 60.0, 10.0, 20.0)
    result = ctrl.sweep_azimuth(0.0, 90.0, step=20.0, elevation=30.0,
                                settle_sec=0.0,
                                rssi_provider=lambda: -50.0)
    assert [s["az"] for s in result["samples"]] == [30.0, 40.0, 60.0]
    assert [s["el"] for s in result["samples"]] == [20.0, 20.0, 20.0]
    assert [s["requested_az"] for s in result["samples"]] == [0.0, 40.0, 60.0]
    assert result["applied_elevation"] == pytest.approx(20.0)
    assert [params["az"] for _method, params in sent] == [30.0, 40.0, 60.0]


def test_manual_sweep_also_uses_limits():
    ctrl = GimbalController()
    ctrl.use_manual()
    ctrl.set_limits(30.0, 60.0, 10.0, 20.0)
    result = ctrl.sweep_azimuth(0.0, 90.0, step=20.0, elevation=30.0)
    assert [s["az"] for s in result["samples"]] == [30.0, 40.0, 60.0]
    assert all(s["rssi"] is None for s in result["samples"])
    assert result["manual"] is True


def test_sweep_rejects_non_finite_step():
    ctrl = GimbalController()
    with pytest.raises(ValueError):
        ctrl.sweep_azimuth(step=float("inf"))
    assert math.isfinite(ctrl.status.az_max)
