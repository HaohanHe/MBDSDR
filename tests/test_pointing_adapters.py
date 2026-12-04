# SPDX-License-Identifier: MIT
"""指向生产适配器：真实接口形状、曝光时刻诚实性与 Abort 聚合。"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from desktop import pointing_adapters as adapters
from mbdsdr_ai.mount import MountCapabilities, MountPosition
from mbdsdr_ai.pointing_session import PointingRequest, PointingStage
from mbdsdr_ai.sky_pointing_pipeline import SolveOutcome


class FakeGimbal:
    _pose_valid = True
    _pose_source = "rotctld"

    def __init__(self):
        self.stopped = False

    def point_to(self, az, el):
        return {"dispatched": True, "pose_valid": True, "aligned": True}

    def read_pose(self):
        from mbdsdr_ai.gimbal import GimbalPose
        return GimbalPose(120.0, 30.0)

    def stop(self):
        self.stopped = True
        return {"ok": True}


class FakeMount:
    def __init__(self):
        self.slewed = None
        self.aborted = False

    def capabilities(self):
        return MountCapabilities(can_slew_radec=True, can_abort=True)

    def position(self):
        return MountPosition(ra_deg=180.0, dec_deg=10.0, source="model", slewing=False)

    def slew_to_radec(self, ra, dec):
        self.slewed = (ra, dec)

    def abort_slew(self):
        self.aborted = True


class FakeFrames:
    def capture(self):
        return adapters.CapturedFrame(
            np.zeros((8, 8), dtype=np.uint8),
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc), "exif")


def _session(monkeypatch, frames=None, mount=None):
    captured = {}

    def solve(image, camera, az, el, lat, lon, at, solver=None):
        captured.update(camera=camera, az=az, el=el, lat=lat, lon=lon,
                        at=at, solver=solver, shape=image.shape)
        return SolveOutcome(ok=True, residual_deg=0.1, matched_stars=5)

    monkeypatch.setattr(adapters, "solve_from_frame", solve)
    session = adapters.build_pointing_session(
        request=PointingRequest("target", 12.0, 10.0, 120.0, 30.0),
        gimbal=FakeGimbal(), mount=mount or FakeMount(),
        frame_provider=frames or FakeFrames(),
        site_provider=lambda: (10.0, 20.0), fov_deg=2.0)
    return session, captured


def test_adapters_drive_full_cycle_and_use_frame_exposure_time(monkeypatch):
    session, captured = _session(monkeypatch)
    session.start(PointingRequest("target", 12.0, 10.0, 120.0, 30.0))
    session.approve_coarse()
    assert session.poll().stage is PointingStage.AWAIT_FINE_APPROVAL
    session.approve_fine()
    session.poll()
    snap = session.poll()
    assert snap.stage is PointingStage.ALIGNED
    assert captured["at"] == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert captured["camera"].fov_deg == 2.0
    assert captured["solver"] == "builtin"
    assert captured["shape"] == (8, 8)


def test_missing_frame_is_structured_failure_not_wall_clock(monkeypatch):
    class Missing:
        def capture(self):
            raise adapters.FrameError("capture_time_missing", "no exposure time")

    session, captured = _session(monkeypatch, frames=Missing())
    session.start(PointingRequest("target", 12.0, 10.0, 120.0, 30.0))
    session.approve_coarse()
    session.poll()
    session.approve_fine()
    session.poll()
    snap = session.poll()
    assert snap.stage is PointingStage.FAILED
    assert snap.error == "capture_time_missing"
    assert captured == {}


def test_abort_attempts_both_devices_even_when_mount_fails(monkeypatch):
    class BrokenMount(FakeMount):
        def abort_slew(self):
            raise RuntimeError("mount offline")

    gimbal = FakeGimbal()
    mount = BrokenMount()
    session = adapters.build_pointing_session(
        request=PointingRequest("target", 12.0, 10.0, 120.0, 30.0),
        gimbal=gimbal, mount=mount, frame_provider=FakeFrames(),
        site_provider=lambda: (10.0, 20.0), fov_deg=2.0)
    session.start(PointingRequest("target", 12.0, 10.0, 120.0, 30.0))
    session.approve_coarse()
    snap = session.abort()
    assert gimbal.stopped is True
    assert snap.error == "abort_failed"
    assert "mount offline" in snap.message


def test_image_without_exif_does_not_use_file_mtime(tmp_path):
    from PIL import Image
    path = tmp_path / "frame.png"
    Image.new("L", (8, 8), 0).save(path)
    provider = adapters.ImageFileFrameProvider(str(path))
    with pytest.raises(adapters.FrameError) as caught:
        provider.capture()
    assert caught.value.code == "capture_time_missing"


def test_explicit_capture_time_is_labeled_operator(tmp_path):
    from PIL import Image
    path = tmp_path / "frame.png"
    Image.new("L", (8, 8), 0).save(path)
    at = datetime(2026, 2, 3, 4, 5, 6)
    frame = adapters.ImageFileFrameProvider(str(path), captured_at=at).capture()
    assert frame.captured_at == at.replace(tzinfo=timezone.utc)
    assert frame.time_source == "operator"
    assert frame.image.size == (8, 8)


def test_opencv_provider_reads_one_frame_and_releases(monkeypatch):
    released = []
    indices = []

    class Capture:
        def isOpened(self):
            return True

        def read(self):
            return True, np.zeros((4, 5, 3), dtype=np.uint8)

        def release(self):
            released.append(True)

    def video_capture(index):
        indices.append(index)
        return Capture()

    fake = SimpleNamespace(
        VideoCapture=video_capture, COLOR_BGR2GRAY=1,
        cvtColor=lambda frame, code: frame[:, :, 0],
    )
    monkeypatch.setitem(sys.modules, "cv2", fake)
    frame = adapters.OpenCVFrameProvider(camera_index=2).capture()
    assert indices == [2]
    assert released == [True]
    assert frame.image.shape == (4, 5)
    assert frame.time_source == "camera_wallclock"
    assert frame.captured_at.tzinfo == timezone.utc


def test_opencv_provider_releases_after_read_failure(monkeypatch):
    released = []

    class Capture:
        def isOpened(self):
            return True

        def read(self):
            return False, None

        def release(self):
            released.append(True)

    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(
        VideoCapture=lambda index: Capture()))
    with pytest.raises(adapters.FrameError) as caught:
        adapters.OpenCVFrameProvider().capture()
    assert caught.value.code == "camera_read_failed"
    assert released == [True]


def test_opencv_missing_is_honest_optional_dependency_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "cv2", None)
    with pytest.raises(adapters.FrameError) as caught:
        adapters.OpenCVFrameProvider().capture()
    assert caught.value.code == "opencv_missing"
