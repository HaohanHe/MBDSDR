# SPDX-License-Identifier: MIT
"""Synthetic algorithm fixtures only; no claim of real hardware measurements."""

import math
import time

import numpy as np
import pytest

from mbdsdr_ai.sensor_hub import (
    CalibrationState, ImuSample, PhonePoseSample, PoseFuser, SensorHub,
    body_to_enu_vector, enu_to_phone_pose, phone_pose_to_enu, phone_pose_to_sky,
    quaternion_conjugate, rotate_vector,
)


NOW = time.time()
CALIBRATED = CalibrationState(True, True, True)


def imu(ts=NOW, device="phone", accel=(0, 0, 9.80665),
        gyro=(0, 0, 0), mag=(0, 25, 0), frame="android_device"):
    return ImuSample(device, ts, accel, gyro, mag, frame)


def yaw_quaternion(degrees):
    # Internal body +x forward -> ENU north at zero; positive yaw turns east.
    h = math.radians(degrees) + math.pi / 2
    return (math.cos(h/2), 0, 0, math.sin(h/2))


def test_empty_hub_has_no_pose_or_calibration_claim():
    hub = SensorHub()
    assert hub.get_device("lens", "missing") is None
    assert hub.select_role("lens") is None
    assert hub.get_active_pose() is None
    assert PoseFuser().update() is None


@pytest.mark.parametrize("field", ["accel", "gyro", "mag"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_imu_rejects_nonfinite(field, bad):
    values = {"accel": (0, 0, 9.8), "gyro": (0, 0, 0), "mag": (0, 25, 0)}
    values[field] = (bad, 0, 0)
    with pytest.raises(ValueError):
        imu(**values)


@pytest.mark.parametrize("kwargs", [
    {"timestamp": 0}, {"timestamp": -1}, {"timestamp": float("nan")},
    {"accel": (0, 0)}, {"gyro": (0, 0, 51)}, {"mag": (0, 2001, 0)},
    {"axis_frame": "unknown"}, {"accel": (True, 0, 9.8)},
])
def test_imu_rejects_bad_units_shapes_timestamps_and_axes(kwargs):
    with pytest.raises(ValueError):
        ImuSample(**{"device_id": "phone", "timestamp": NOW, **kwargs})


@pytest.mark.parametrize("q", [(0, 0, 0, 0), (2, 0, 0, 0),
                                (float("nan"), 0, 0, 1), (1, 0, 0)])
def test_phone_pose_rejects_bad_quaternion(q):
    with pytest.raises(ValueError):
        PhonePoseSample("phone", NOW, q)


@pytest.mark.parametrize("kwargs", [
    {"world_frame": "gps"}, {"axis_frame": "flipped"},
    {"position_enu": (0, float("inf"), 0)},
    {"magnetic_declination_deg": 181},
])
def test_phone_pose_rejects_bad_frame_and_position(kwargs):
    with pytest.raises(ValueError):
        PhonePoseSample("phone", NOW, (1, 0, 0, 0), **kwargs)


def test_android_axes_are_converted_once_and_vectors_match():
    # Android +z (out of screen) becomes internal -z (down), flat screen up.
    sample = imu(accel=(0, 0, 9.80665))
    assert sample.accel == pytest.approx((0, 0, -9.80665))
    internal = imu(accel=(0, 0, -9.80665), mag=(-25, 0, 0), frame="enu_body")
    assert sample.accel == pytest.approx(internal.accel)
    assert sample.mag == pytest.approx(internal.mag)


def test_uncalibrated_mag_is_never_high_confidence_or_calibrated():
    fuser = PoseFuser()
    for n in range(20):
        result = fuser.update(imu(NOW + n * 0.02))
    assert result.calibration.magnetometer is False
    assert result.high_confidence is False
    assert result.confidence <= 0.35


def test_calibrated_static_observation_is_high_confidence():
    fuser = PoseFuser()
    for n in range(30):
        result = fuser.update(imu(NOW + n * 0.02), calibration=CALIBRATED)
    assert result.high_confidence
    assert result.calibration.magnetometer
    assert result.yaw_observed
    assert result.confidence >= 0.75


def test_distorted_magnetic_outlier_is_rejected_not_celebrated():
    fuser = PoseFuser()
    result = fuser.update(imu(mag=(0, 400, 0)), calibration=CALIBRATED)
    assert result.magnetic_distortion_suspected
    assert not result.high_confidence
    assert not result.yaw_observed


def test_large_accel_inconsistency_lowers_confidence():
    result = PoseFuser().update(imu(accel=(9.8, 0, 0)), calibration=CALIBRATED)
    assert result.confidence <= 0.30
    assert not result.high_confidence


def test_hub_stale_pose_is_withheld_but_last_sample_is_inspectable():
    hub = SensorHub(max_age_s=1.0)
    hub.ingest_imu("lens", imu(), CALIBRATED)
    now = time.monotonic()
    fresh = hub.get_device("lens", "phone", now=now)
    assert fresh.fresh and fresh.pose is not None
    assert fresh.pose.position_enu is None
    assert any("orientation-only" in note for note in fresh.notes)
    stale = hub.get_device("lens", "phone", now=now + 2.0)
    assert not stale.fresh and stale.pose is None
    assert stale.latest_imu is not None


def test_hub_rejects_out_of_order_and_future_samples():
    # NOW is fixed at collection time; a long full-suite run can make NOW+60
    # past the wall-clock future gate. Use an execution-time timestamp here.
    now = time.time()
    hub = SensorHub()
    hub.ingest_imu("lens", imu(now), CALIBRATED)
    with pytest.raises(ValueError, match="out-of-order"):
        hub.ingest_imu("lens", imu(now - 1))
    with pytest.raises(ValueError, match="future"):
        hub.ingest_imu("lens", imu(now + 60))


def test_hub_multi_device_selection_and_source_provenance():
    hub = SensorHub()
    hub.ingest_phone_pose("eyepiece", PhonePoseSample(
        "head", NOW, (1, 0, 0, 0), position_enu=(1, 2, 3)), CALIBRATED)
    hub.ingest_imu("lens", imu(device="scope"), CALIBRATED)
    assert hub.get_active_pose().device_id == "scope"  # default lens role
    head = hub.select_role("eyepiece")
    assert head.device_id == "head"
    assert head.pose.source == "phone"
    assert head.pose.position_enu == (1, 2, 3)
    scope = hub.select_role("lens")
    assert scope.device_id == "scope"
    assert scope.pose.source == "imu"
    assert hub.get_active_pose().device_id == "scope"


def test_hub_device_role_cannot_change_silently():
    hub = SensorHub()
    hub.ingest_imu("lens", imu())
    hub.ingest_imu("handheld", imu())
    assert hub.get_device("lens", "phone") is not None
    assert hub.get_device("handheld", "phone") is None
    hub.remove_device("phone")
    assert hub.get_device("lens", "phone") is None


def test_phone_pose_to_sky_and_declination_are_explicit():
    sky = phone_pose_to_sky((1, 0, 0, 0))  # Android identity, flat screen up.
    assert sky["azimuth_frame"] == "magnetic_or_model_north"
    assert sky["elevation_deg"] == pytest.approx(90)
    assert any("unknown" in note for note in sky["notes"])
    north = phone_pose_to_sky((1, 0, 0, 0), axis_frame="enu_body",
                              boresight_body=(0, 1, 0),
                              magnetic_declination_deg=10,
                              angular_accuracy_deg=3)
    assert north["azimuth_deg"] == pytest.approx(10)
    assert north["elevation_deg"] == pytest.approx(0, abs=1e-9)
    assert north["azimuth_frame"] == "true_north"
    assert any("3 degrees" in note for note in north["notes"])


def test_android_pose_conversion_matches_independent_vector_rotation():
    q_android = yaw_quaternion(37)
    q_enu = phone_pose_to_enu(q_android)
    for vector in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (0.2, -0.3, 0.4)):
        expected = rotate_vector(q_android, vector)
        actual = rotate_vector(q_enu, body_to_enu_vector(vector, "android_device"))
        assert actual == pytest.approx(expected)


@pytest.mark.parametrize("frame", ["android_device", "enu_body"])
@pytest.mark.parametrize("world", ["enu", "ned"])
def test_coordinate_quaternion_roundtrip(frame, world):
    q = yaw_quaternion(37)
    converted = phone_pose_to_enu(q, frame, world)
    restored = enu_to_phone_pose(converted, frame, world)
    assert abs(float(np.dot(q, restored))) == pytest.approx(1)
    # Restoring the original rotation must reproduce the same ENU rotation.
    assert abs(float(np.dot(converted, phone_pose_to_enu(restored, frame, world)))) == pytest.approx(1)


def test_gyro_integration_matches_known_rotation():
    fuser = PoseFuser()
    fuser.update(imu(gyro=(0, 0, 0), mag=None, frame="enu_body"), calibration=CALIBRATED)
    for n in range(1, 51):
        result = fuser.update(imu(NOW + n * 0.01, gyro=(0, 0, math.pi / 2), mag=None,
                                  frame="enu_body"), calibration=CALIBRATED)
    # Half a second at pi/2 rad/s is 45 degrees: forward turns left.
    direction = rotate_vector(result.quaternion, (1, 0, 0))
    assert direction == pytest.approx((math.sqrt(0.5), math.sqrt(0.5), 0), abs=2e-3)


def test_android_axis_conversion_matches_vector_roundtrip():
    q = yaw_quaternion(20)
    converted = phone_pose_to_enu(q)
    restored = enu_to_phone_pose(converted)
    for vector in ((1, 0, 0), (0, 0, 1), (0.2, -0.3, 0.4)):
        assert rotate_vector(restored, vector) == pytest.approx(rotate_vector(q, vector))


def test_same_role_multiple_devices_selects_freshest():
    hub = SensorHub()
    hub.ingest_imu("lens", imu(device="old"), CALIBRATED)
    hub.ingest_phone_pose("lens", PhonePoseSample(
        "new", NOW + 0.01, (1, 0, 0, 0), position_enu=(1, 2, 3)), CALIBRATED)
    selected = hub.select_role("lens")
    assert selected.device_id == "new"
    assert selected.pose.position_enu == (1, 2, 3)


def test_phone_fusion_initializes_to_observation():
    phone = PhonePoseSample("phone", NOW, yaw_quaternion(45))
    result = PoseFuser().update(phone=phone)
    assert rotate_vector(result.quaternion, (1, 0, 0)) == pytest.approx(
        rotate_vector(phone_pose_to_enu(phone.quaternion), (1, 0, 0)))
