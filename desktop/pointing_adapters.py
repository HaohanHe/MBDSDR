# SPDX-License-Identifier: MIT
"""指向闭环的生产适配器（无 Qt，供桌面 worker 使用）。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Protocol

from mbdsdr_ai.gimbal import GimbalPose
from mbdsdr_ai.mount import AlpacaMount
from mbdsdr_ai.pointing_session import PointingRequest, PointingSession
from mbdsdr_ai.sky_pointing_pipeline import (
    CameraParams, SolveOutcome, solve_from_frame)


class FrameError(RuntimeError):
    """相机帧不可用；``code`` 供 UI/日志分类。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class FrameProvider(Protocol):
    def capture(self) -> "CapturedFrame": ...


@dataclass(frozen=True)
class CapturedFrame:
    image: Any
    captured_at: datetime
    time_source: str


class ImageFileFrameProvider:
    """从图像文件取一帧；只认 EXIF 曝光时刻或操作者显式时刻。

    文件 mtime 可能只是复制/下载时间，**不能**当曝光时刻。没有可信时刻时
    拒绝解算，而不是拿当前墙钟补齐。
    """

    def __init__(self, path: str, *, captured_at: Optional[datetime] = None):
        self.path = Path(path)
        self._captured_at = captured_at

    def capture(self) -> CapturedFrame:
        try:
            from PIL import Image
        except ImportError as exc:
            raise FrameError("pillow_missing", "读取相机帧需要 Pillow") from exc
        try:
            with Image.open(self.path) as source:
                image = source.convert("L")
                exif = source.getexif()
        except OSError as exc:
            raise FrameError("frame_read_failed", f"相机帧读取失败：{exc}") from exc
        if image.width < 1 or image.height < 1:
            raise FrameError("bad_image", "相机帧尺寸为空")
        if self._captured_at is not None:
            return CapturedFrame(image, _utc(self._captured_at), "operator")
        raw = exif.get(36867) if exif else None  # DateTimeOriginal
        if not raw:
            raise FrameError(
                "capture_time_missing",
                "图像缺 EXIF 曝光时刻；请在指向窗口显式填写采集时刻，"
                "文件修改时间不作为曝光时间")
        try:
            at = datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S")
        except ValueError as exc:
            raise FrameError("capture_time_invalid",
                             f"EXIF 曝光时刻无法解析：{raw!r}") from exc
        return CapturedFrame(image, at.replace(tzinfo=timezone.utc), "exif")


class OpenCVFrameProvider:
    """后台单帧相机提供者：打开、读取一帧、立即释放。

    只用于一次指向验证，不维持常驻采集。采集时刻取实际读帧后的 UTC 墙钟并标注
    ``camera_wallclock``；这不是模拟时刻，也不能替代设备时钟同步。
    """

    def __init__(self, camera_index: int = 0):
        if isinstance(camera_index, bool) or not isinstance(camera_index, int) or camera_index < 0:
            raise ValueError("camera_index 必须是非负整数")
        self.camera_index = camera_index

    def capture(self) -> CapturedFrame:
        try:
            import cv2
        except ImportError as exc:
            raise FrameError(
                "opencv_missing",
                "实时相机取帧需要可选依赖 opencv-python-headless；"
                "可改选图像文件，或安装 pointing extra") from exc
        capture = None
        try:
            capture = cv2.VideoCapture(self.camera_index)
            if not capture.isOpened():
                raise FrameError("camera_open_failed",
                                 f"相机 {self.camera_index} 打开失败")
            ok, frame = capture.read()
            if not ok or frame is None:
                raise FrameError("camera_read_failed",
                                 f"相机 {self.camera_index} 未返回有效帧")
            captured_at = datetime.now(timezone.utc)
            try:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            except Exception as exc:
                raise FrameError("camera_convert_failed",
                                 f"相机帧转灰度失败：{exc}") from exc
            if gray.size < 1:
                raise FrameError("bad_image", "相机帧尺寸为空")
            return CapturedFrame(gray, captured_at, "camera_wallclock")
        except FrameError:
            raise
        except Exception as exc:
            raise FrameError("camera_exception", f"相机采集异常：{exc}") from exc
        finally:
            if capture is not None:
                capture.release()


def make_frame_provider(*, frame_path: str, frame_source: str,
                        camera_index: int = 0,
                        captured_at: Optional[datetime] = None) -> FrameProvider:
    """对话框预览与正式会话共用的帧提供者工厂。"""
    if frame_source == "camera":
        return OpenCVFrameProvider(camera_index=camera_index)
    if frame_source == "file":
        if not frame_path:
            raise FrameError("frame_path_missing", "未选择验证帧文件")
        return ImageFileFrameProvider(frame_path, captured_at=captured_at)
    raise FrameError("bad_frame_source", f"未知验证帧来源：{frame_source!r}")


def build_pointing_session(
    *,
    request: PointingRequest,
    gimbal: Any,
    mount: AlpacaMount,
    frame_provider: FrameProvider,
    site_provider: Callable[[], tuple[float, float]],
    fov_deg: float,
) -> PointingSession:
    """把既有 GimbalController / AlpacaMount / 解算器接到状态机。"""

    def coarse_status() -> Dict[str, Any]:
        pose = gimbal.read_pose()
        valid = bool(getattr(gimbal, "_pose_valid", False))
        target = GimbalPose(azimuth=request.az_deg, elevation=request.el_deg)
        aligned = bool(valid and pose.aligned(
            target, az_tolerance=request.coarse_tolerance_deg,
            el_tolerance=request.coarse_tolerance_deg))
        return {
            "aligned": aligned,
            "pose_valid": valid,
            "pose_source": getattr(gimbal, "_pose_source", "") if valid else "",
            "az_deg": pose.azimuth,
            "el_deg": pose.elevation,
        }

    def fine_status() -> Dict[str, Any]:
        position = mount.position()
        return {**asdict(position), "slewing": bool(position.slewing)}

    def verify() -> SolveOutcome:
        try:
            frame = frame_provider.capture()
        except FrameError as exc:
            return SolveOutcome(ok=False, error=exc.code, reason=str(exc))
        height, width = frame.image.shape[:2]
        lat, lon = site_provider()
        return solve_from_frame(
            frame.image,
            CameraParams(width_px=width, height_px=height, fov_deg=fov_deg),
            request.az_deg, request.el_deg, lat, lon, frame.captured_at,
            solver="builtin",
        )

    def abort() -> Dict[str, Any]:
        errors = []
        try:
            stopped = gimbal.stop()
            if stopped.get("ok") is not True:
                errors.append(f"云台停机未确认：{stopped}")
        except Exception as exc:
            errors.append(f"云台停机异常：{exc}")
        try:
            mount.abort_slew()
        except Exception as exc:
            errors.append(f"赤道仪 Abort 异常：{exc}")
        return {"ok": not errors, "dispatched": not errors,
                "errors": errors}

    return PointingSession(
        mount_capabilities=lambda: asdict(mount.capabilities()),
        coarse_point=lambda az, el: gimbal.point_to(az, el),
        coarse_status=coarse_status,
        fine_slew=lambda ra, dec: _fine_slew(mount, ra, dec),
        fine_status=fine_status,
        verify=verify,
        abort=abort,
    )


def _fine_slew(mount: AlpacaMount, ra_hours: float, dec_deg: float) -> Dict[str, Any]:
    mount.slew_to_radec(ra_hours, dec_deg)
    return {"dispatched": True, "ok": True, "mode": "radec"}


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise FrameError("capture_time_invalid", "采集时刻必须是 datetime")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
