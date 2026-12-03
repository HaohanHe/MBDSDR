# SPDX-License-Identifier: MIT
"""Validated, honest phone/headset sensor ingestion and pointing fusion.

All numerical inputs are injected by a transport (BLE/WiFi); this module does
not read hardware.  Android device axes (x right, y top, z out of screen) are
converted to the internal ENU body frame (x forward, y left, z up).  Output
quaternions rotate that body frame into ENU, ``[w, x, y, z]``.  No sample means
no pose: identity is an algorithm initializer, never a reported measurement.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Literal, Optional

import numpy as np

Role = Literal["lens", "eyepiece", "handheld", "headset"]
AxisFrame = Literal["android_device", "enu_body"]
ROLES: tuple[Role, ...] = ("lens", "eyepiece", "handheld", "headset")


def _number(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite (NaN/Inf rejected)")
    return value


def _timestamp(value: float) -> float:
    value = _number(value, "timestamp")
    if value <= 0:
        raise ValueError("timestamp must be positive Unix seconds")
    return value


def _identity(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _vector(value, name: str, limit: float) -> np.ndarray:
    if not isinstance(value, (tuple, list, np.ndarray)) or len(value) != 3:
        raise ValueError(f"{name} must contain exactly three components")
    out = np.array([_number(v, name) for v in value], dtype=float)
    if np.max(np.abs(out)) > limit:
        raise ValueError(f"{name} exceeds physical limit {limit}")
    return out


def _quaternion(value, name: str = "quaternion") -> np.ndarray:
    if not isinstance(value, (tuple, list, np.ndarray)) or len(value) != 4:
        raise ValueError(f"{name} must contain exactly four components")
    q = np.array([_number(v, name) for v in value], dtype=float)
    norm = float(np.linalg.norm(q))
    if not 0.999 <= norm <= 1.001:
        raise ValueError(f"{name} must be unit length")
    return q / norm


def _frame(value: str) -> None:
    if value not in ("android_device", "enu_body"):
        raise ValueError("unknown axis frame")


def body_to_enu_vector(vector, axis_frame: AxisFrame) -> np.ndarray:
    """Convert a body vector to internal forward/left/up axes."""
    if axis_frame == "android_device":
        x, y, z = vector
        return np.array([-y, -x, -z], dtype=float)
    if axis_frame == "enu_body":
        return np.array(vector, dtype=float)
    raise ValueError("unknown axis frame")


@dataclass(frozen=True)
class ImuSample:
    device_id: str
    timestamp: float
    accel: Optional[tuple[float, float, float]] = None  # m/s^2, includes gravity
    gyro: Optional[tuple[float, float, float]] = None   # rad/s
    mag: Optional[tuple[float, float, float]] = None    # microtesla
    axis_frame: AxisFrame = "android_device"

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_id", _identity(self.device_id, "device_id"))
        object.__setattr__(self, "timestamp", _timestamp(self.timestamp))
        _frame(self.axis_frame)
        for name, limit in (("accel", 200.0), ("gyro", 50.0), ("mag", 2000.0)):
            value = getattr(self, name)
            if value is not None:
                v = body_to_enu_vector(_vector(value, name, limit), self.axis_frame)
                object.__setattr__(self, name, tuple(float(x) for x in v))


@dataclass(frozen=True)
class PhonePoseSample:
    device_id: str
    timestamp: float
    quaternion: tuple[float, float, float, float]
    axis_frame: AxisFrame = "android_device"
    world_frame: Literal["enu", "ned"] = "enu"
    position_enu: Optional[tuple[float, float, float]] = None
    magnetic_declination_deg: Optional[float] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_id", _identity(self.device_id, "device_id"))
        object.__setattr__(self, "timestamp", _timestamp(self.timestamp))
        _frame(self.axis_frame)
        if self.world_frame not in ("enu", "ned"):
            raise ValueError("world_frame must be enu or ned")
        q = _quaternion(self.quaternion)
        object.__setattr__(self, "quaternion", tuple(float(x) for x in q))
        if self.position_enu is not None:
            p = _vector(self.position_enu, "position_enu", 1e8)
            object.__setattr__(self, "position_enu", tuple(float(x) for x in p))
        if self.magnetic_declination_deg is not None:
            d = _number(self.magnetic_declination_deg, "magnetic_declination_deg")
            if not -180 <= d <= 180:
                raise ValueError("magnetic declination out of range")
            object.__setattr__(self, "magnetic_declination_deg", d)


@dataclass(frozen=True)
class CalibrationState:
    accelerometer: bool = False
    gyroscope: bool = False
    magnetometer: bool = False

    def __post_init__(self) -> None:
        for name in ("accelerometer", "gyroscope", "magnetometer"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} calibration must be boolean")


def normalize_quaternion(q) -> np.ndarray:
    return _quaternion(q)


def quaternion_conjugate(q) -> np.ndarray:
    q = _quaternion(q)
    return np.array([q[0], -q[1], -q[2], -q[3]])


def quaternion_multiply(a, b) -> np.ndarray:
    a, b = _quaternion(a), _quaternion(b)
    w1, w2 = float(a[0]), float(b[0])
    v1, v2 = a[1:], b[1:]
    vector = w1 * v2 + w2 * v1 + np.cross(v1, v2)
    return _quaternion(np.concatenate(([w1*w2 - float(np.dot(v1, v2))], vector)))


def rotate_vector(q, vector) -> np.ndarray:
    """Rotate a vector by a quaternion, without assuming vector units."""
    q = _quaternion(q)
    v = _vector(vector, "vector", 1e12)
    u = q[1:]
    return v + 2.0 * (q[0] * np.cross(u, v) + np.cross(u, np.cross(u, v)))


def phone_pose_to_enu(quaternion, axis_frame: AxisFrame = "android_device",
                      world_frame: str = "enu") -> np.ndarray:
    """Convert a phone body->world quaternion to body(ENU axes)->ENU."""
    q = _quaternion(quaternion)
    _frame(axis_frame)
    c = math.sqrt(0.5)
    if world_frame == "ned":
        # ENU body (forward,left,up) -> NED body (forward,right,down).
        # World NED -> ENU is the same pi rotation about (1,1,0)/sqrt(2).
        q = quaternion_multiply((0.0, c, c, 0.0), q)
    elif world_frame != "enu":
        raise ValueError("world_frame must be enu or ned")
    if axis_frame == "android_device":
        # Device -> ENU body is a pi rotation about (1,-1,0)/sqrt(2).
        q = quaternion_multiply(q, (0.0, c, -c, 0.0))
    return q


def enu_to_phone_pose(quaternion, axis_frame: AxisFrame = "android_device",
                      world_frame: str = "enu") -> np.ndarray:
    """Inverse of :func:`phone_pose_to_enu`."""
    q = _quaternion(quaternion)
    _frame(axis_frame)
    c = math.sqrt(0.5)
    if world_frame == "ned":
        q = quaternion_multiply((0.0, -c, -c, 0.0), q)
    elif world_frame != "enu":
        raise ValueError("world_frame must be enu or ned")
    if axis_frame == "android_device":
        q = quaternion_multiply(q, (0.0, c, -c, 0.0))
    return q


def phone_pose_to_sky(quaternion, axis_frame: AxisFrame = "android_device",
                      world_frame: str = "enu",
                      boresight_body: tuple[float, float, float] = (0.0, 0.0, -1.0),
                      magnetic_declination_deg: Optional[float] = None,
                      angular_accuracy_deg: Optional[float] = None,
                      ) -> dict:
    """Project a phone optical axis to azimuth/elevation (pure function).

    ``boresight_body`` is expressed in the internal ENU body frame.  The default
    ``(0, 0, -1)`` is the Android rear-camera ``+z`` axis after body conversion.
    Without magnetic declination, azimuth is referenced to magnetic/model north
    and is labelled as such.  A coarse angular accuracy does not become precise
    by fusion.
    """
    q = phone_pose_to_enu(quaternion, axis_frame, world_frame)
    direction = rotate_vector(q, _vector(boresight_body, "boresight_body", 1.0))
    norm = float(np.linalg.norm(direction))
    if norm < 1e-12:
        raise ValueError("boresight vector is zero")
    east, north, up = direction / norm
    azimuth = math.degrees(math.atan2(east, north)) % 360.0
    elevation = math.degrees(math.atan2(up, math.hypot(east, north)))
    notes = ["Azimuth/elevation describe the optical axis, not a calibrated antenna beam."]
    if magnetic_declination_deg is None:
        notes.append("True declination unavailable: azimuth uses magnetic/model north.")
        azimuth_frame = "magnetic_or_model_north"
    else:
        d = _number(magnetic_declination_deg, "magnetic_declination_deg")
        if not -180 <= d <= 180:
            raise ValueError("magnetic declination out of range")
        azimuth = (azimuth + d) % 360.0
        azimuth_frame = "true_north"
        notes.append("Declination is caller-supplied; spatial magnetic interference is not removed.")
    if angular_accuracy_deg is not None:
        accuracy = _number(angular_accuracy_deg, "angular_accuracy_deg")
        if accuracy < 0:
            raise ValueError("angular accuracy must be non-negative")
        notes.append(f"Reported angular accuracy is at best {accuracy:g} degrees; tilt and mounting errors are additional.")
    else:
        notes.append("Angular accuracy unknown; no high-confidence pointing claim is supported.")
    return {"azimuth_deg": azimuth, "elevation_deg": elevation,
            "azimuth_frame": azimuth_frame, "enu_direction": tuple(direction / norm),
            "notes": notes}


@dataclass(frozen=True)
class FusedOrientation:
    timestamp: float
    quaternion: tuple[float, float, float, float]
    source: str
    confidence: float
    calibration: CalibrationState
    magnetic_distortion_suspected: bool
    high_confidence: bool
    yaw_observed: bool


class PoseFuser:
    """Mahony/Madgwick-style correction + quaternion integration.

    Uncalibrated magnetometer samples may be used as a weak observation but
    cap confidence, disable ``high_confidence`` and never mark mag calibrated.
    """

    def __init__(self, beta: float = 0.15, beta_mag: float = 0.12):
        self.beta = _number(beta, "beta")
        self.beta_mag = _number(beta_mag, "beta_mag")
        if not 0 < self.beta <= 1 or not 0 < self.beta_mag <= 1:
            raise ValueError("filter gains must be in (0, 1]")
        self.q = np.array([1.0, 0.0, 0.0, 0.0])
        self.last_timestamp: Optional[float] = None
        self._distortion = False

    def reset(self) -> None:
        self.q = np.array([1.0, 0.0, 0.0, 0.0])
        self.last_timestamp = None
        self._distortion = False

    def update(self, imu: Optional[ImuSample] = None,
               phone: Optional[PhonePoseSample] = None,
               calibration: Optional[CalibrationState] = None) -> Optional[FusedOrientation]:
        calibration = calibration or CalibrationState()
        if imu is None and phone is None:
            return None
        timestamp = max(s.timestamp for s in (imu, phone) if s is not None)
        dt = 0.0 if self.last_timestamp is None else timestamp - self.last_timestamp
        if dt < 0:
            raise ValueError("fusion samples must be chronological")
        if dt > 1.0:
            self.reset()
            dt = 0.0
        initializing = self.last_timestamp is None
        self.last_timestamp = timestamp
        quality = 0.35 if imu is not None else 0.25
        accel_consistent = True
        gyro = np.zeros(3)
        if imu is not None and imu.gyro is not None:
            gyro = np.array(imu.gyro, dtype=float)
            quality += 0.10 if calibration.gyroscope else 0.03
        if imu is not None and imu.accel is not None:
            accel = np.array(imu.accel, dtype=float)
            norm = float(np.linalg.norm(accel))
            if norm > 1e-6:
                gravity = rotate_vector(quaternion_conjugate(self.q), (0.0, 0.0, 1.0))
                error = np.cross(accel / norm, gravity)
                if np.linalg.norm(error) < 0.5:
                    gyro += self.beta * error
                    quality += 0.10 if calibration.accelerometer else 0.04
                else:
                    accel_consistent = False
                    quality = min(quality, 0.30)
        mag_valid = False
        if imu is not None and imu.mag is not None:
            mag = np.array(imu.mag, dtype=float)
            norm = float(np.linalg.norm(mag))
            # Deliberately broad physical screening, not a calibration claim.
            mag_valid = 10.0 <= norm <= 150.0
            self._distortion = not mag_valid
            if mag_valid:
                world_mag = rotate_vector(self.q, mag)
                horizontal = math.hypot(world_mag[0], world_mag[1])
                if horizontal > 1e-6:
                    measured = math.atan2(world_mag[0], world_mag[1])
                    current = math.atan2(2*(self.q[0]*self.q[3] + self.q[1]*self.q[2]),
                                         1 - 2*(self.q[2]**2 + self.q[3]**2))
                    error = (measured - current + math.pi) % (2*math.pi) - math.pi
                    world_correction = np.array([0.0, 0.0, self.beta_mag * error])
                    gyro += rotate_vector(quaternion_conjugate(self.q), world_correction)
            quality += 0.25 if mag_valid and calibration.magnetometer else 0.02
        if phone is not None:
            # Phone VPS/visual pose is an absolute observation, not gyro drift.
            target = phone_pose_to_enu(phone.quaternion, phone.axis_frame, phone.world_frame)
            dot = float(np.dot(self.q, target))
            if dot < 0:
                target = -target
                dot = -dot
            if initializing:
                self.q = target
            elif dot < 0.9999:
                error = quaternion_multiply(target, quaternion_conjugate(self.q))
                if error[0] < 0:
                    error = -error
                angle = 2.0 * math.acos(min(1.0, error[0]))
                norm = float(np.linalg.norm(error[1:]))
                if norm > 1e-12:
                    gain = 1.0 if initializing else self.beta
                    world_correction = error[1:] / norm * (gain * angle)
                    gyro += rotate_vector(quaternion_conjugate(self.q), world_correction)
            quality += 0.10 if calibration.accelerometer and calibration.gyroscope else 0.04
        if dt > 0 or initializing:
            w, x, y, z = self.q
            gx, gy, gz = gyro
            dq = 0.5 * np.array([-x*gx-y*gy-z*gz, w*gx+y*gz-z*gy,
                                 w*gy-x*gz+z*gx, w*gz+x*gy-y*gx])
            integrated = self.q + dq*dt
            self.q = integrated / float(np.linalg.norm(integrated))
        if not accel_consistent:
            quality = min(quality, 0.30)
        quality = max(0.0, min(0.35 if not calibration.magnetometer else 1.0, quality))
        source = "phone" if phone is not None and imu is None else (
            "phone+imu" if phone is not None else "imu")
        return FusedOrientation(timestamp, tuple(float(v) for v in self.q), source,
                                quality, calibration, self._distortion,
                                quality >= 0.75 and calibration.magnetometer and mag_valid,
                                mag_valid and calibration.magnetometer)

    def reset_calibration(self) -> None:
        self._distortion = False


@dataclass(frozen=True)
class Pose6DoF:
    timestamp: float
    device_id: str
    role: Role
    quaternion: tuple[float, float, float, float]
    position_enu: Optional[tuple[float, float, float]]
    source: str
    confidence: float
    calibration: CalibrationState
    high_confidence: bool
    notes: tuple[str, ...]


@dataclass(frozen=True)
class DeviceSnapshot:
    device_id: str
    role: Role
    fresh: bool
    age_s: Optional[float]
    latest_imu: Optional[ImuSample]
    latest_phone: Optional[PhonePoseSample]
    calibration: CalibrationState
    pose: Optional[Pose6DoF]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class _DeviceState:
    device_id: str
    role: Role
    imu: Optional[ImuSample] = None
    phone: Optional[PhonePoseSample] = None
    calibration: CalibrationState = CalibrationState()
    received_at: float = 0.0
    pose: Optional[Pose6DoF] = None
    notes: tuple[str, ...] = ()
    fuser: PoseFuser = PoseFuser()


class SensorHub:
    """Thread-safe latest-sample cache with explicit freshness and provenance."""

    def __init__(self, max_age_s: float = 1.0, max_future_skew_s: float = 0.25):
        self.max_age_s = _number(max_age_s, "max_age_s")
        self.max_future_skew_s = _number(max_future_skew_s, "max_future_skew_s")
        if self.max_age_s <= 0 or self.max_future_skew_s < 0:
            raise ValueError("invalid freshness limits")
        self._states: dict[str, _DeviceState] = {}
        self._lock = threading.RLock()
        self.active_role: Role = "lens"

    def ingest_imu(self, role: Role, sample: ImuSample,
                   calibration: Optional[CalibrationState] = None) -> None:
        with self._lock:
            self._ingest(role, sample, None, calibration)

    def ingest_phone_pose(self, role: Role, sample: PhonePoseSample,
                          calibration: Optional[CalibrationState] = None) -> None:
        with self._lock:
            self._ingest(role, None, sample, calibration)

    def _ingest(self, role: Role, imu: Optional[ImuSample],
                phone: Optional[PhonePoseSample],
                calibration: Optional[CalibrationState]) -> None:
        if role not in ROLES:
            raise ValueError("unknown device role")
        sample = imu or phone
        assert sample is not None
        if sample.timestamp > time.time() + self.max_future_skew_s:
            raise ValueError("sample timestamp is in the future")
        calibration = calibration or CalibrationState()
        previous = self._states.get(sample.device_id)
        role = previous.role if previous is not None else role
        if previous is not None and sample.timestamp < max(
                s.timestamp for s in (previous.imu, previous.phone) if s is not None):
            raise ValueError("out-of-order sample rejected")
        merged = CalibrationState(
            calibration.accelerometer or (previous.calibration.accelerometer if previous else False),
            calibration.gyroscope or (previous.calibration.gyroscope if previous else False),
            calibration.magnetometer or (previous.calibration.magnetometer if previous else False),
        )
        old_imu = previous.imu if previous else None
        old_phone = previous.phone if previous else None
        imu = imu if imu is not None and (old_imu is None or imu.timestamp >= old_imu.timestamp) else old_imu
        phone = phone if phone is not None and (old_phone is None or phone.timestamp >= old_phone.timestamp) else old_phone
        fuser = previous.fuser if previous else PoseFuser()
        result = fuser.update(imu, phone, merged)
        pose = None
        notes: list[str] = []
        if result is not None:
            position = phone.position_enu if phone is not None else None
            if position is None:
                notes.append("No absolute position: orientation-only output, not measured 6DoF translation.")
            if not merged.magnetometer:
                notes.append("Magnetometer not calibrated: yaw may drift; no high-confidence claim.")
            if result.magnetic_distortion_suspected:
                notes.append("Magnetic magnitude outlier: magnetic observation rejected.")
            if not result.high_confidence:
                notes.append("Confidence below high-confidence threshold.")
            pose = Pose6DoF(result.timestamp, sample.device_id, role,
                            result.quaternion, position, result.source, result.confidence,
                            merged, result.high_confidence, tuple(notes))
        self._states[sample.device_id] = _DeviceState(
            sample.device_id, role, imu, phone, merged, time.monotonic(), pose, tuple(notes), fuser)

    def get_device(self, role: Role, device_id: str,
                   now: Optional[float] = None) -> Optional[DeviceSnapshot]:
        if role not in ROLES:
            raise ValueError("unknown device role")
        with self._lock:
            state = self._states.get(device_id)
            if state is None or state.role != role:
                return None
            now = time.monotonic() if now is None else _number(now, "now")
            age = max(0.0, now - state.received_at)
            fresh = age <= self.max_age_s
            pose = state.pose if fresh else None
            notes = state.notes if fresh else ("No fresh sample; latest pose withheld.",)
            return DeviceSnapshot(state.device_id, role, fresh, age, state.imu,
                                  state.phone, state.calibration, pose, notes)

    def select_role(self, role: Role, now: Optional[float] = None) -> Optional[DeviceSnapshot]:
        if role not in ROLES:
            raise ValueError("unknown device role")
        with self._lock:
            self.active_role = role
            candidates = [self.get_device(role, device_id, now)
                          for device_id, state in self._states.items() if state.role == role]
            candidates = [c for c in candidates if c is not None]
            return max(candidates, key=lambda c: (
                -c.age_s, max((s.timestamp for s in (c.latest_imu, c.latest_phone)
                               if s is not None), default=0.0)), default=None)

    def get_active_pose(self, now: Optional[float] = None) -> Optional[Pose6DoF]:
        snapshot = self.select_role(self.active_role, now)
        return snapshot.pose if snapshot else None

    def remove_device(self, device_id: str) -> None:
        with self._lock:
            self._states.pop(device_id, None)
