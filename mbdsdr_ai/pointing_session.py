# SPDX-License-Identifier: MIT
"""望远镜两级指向闭环（P1-10）。

状态机只编排既有积木，不直接联网、不读墙钟、不操作 Qt：

    云台粗指向（度级、人工确认）
        → 赤道仪精调（能力位通过后、再次人工确认）
        → 图像解算残差（唯一「已对准」证据）

设备回读的 ``aligned`` 只能证明粗指向阶段完成；赤道仪的 ``model`` /
``commanded`` 位置也不是机械真值。最终 ``aligned=True`` 只允许来自
``SolveOutcome.ok`` 且有限 ``residual_deg <= tolerance_deg``。

调用方按 UI 定时器节奏调用 ``poll()``；所有等待均以显式 poll 上限约束，
不把墙钟或 sleep 藏进状态机。设备与解算器通过构造函数注入，测试可完全离线。
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Mapping, Optional

from .sky_pointing_pipeline import SolveOutcome

logger = logging.getLogger(__name__)


class PointingStage(str, Enum):
    IDLE = "idle"
    AWAIT_COARSE_APPROVAL = "await_coarse_approval"
    COARSE_SETTLING = "coarse_settling"
    AWAIT_FINE_APPROVAL = "await_fine_approval"
    FINE_SETTLING = "fine_settling"
    VERIFYING = "verifying"
    ALIGNED = "aligned"
    FAILED = "failed"
    ABORTED = "aborted"


@dataclass(frozen=True)
class PointingRequest:
    """一次指向任务的目标。RA 使用小时，其余角度使用度。"""

    target_name: str
    ra_hours: float
    dec_deg: float
    az_deg: float
    el_deg: float
    coarse_tolerance_deg: float = 5.0
    residual_tolerance_deg: float = 0.5
    max_coarse_polls: int = 40
    max_fine_polls: int = 40

    def __post_init__(self) -> None:
        if (not isinstance(self.target_name, str) or not self.target_name.strip()):
            raise ValueError("target_name 必须是非空字符串")
        bounds = (
            ("ra_hours", self.ra_hours, 0.0, 24.0),
            ("dec_deg", self.dec_deg, -90.0, 90.0),
            ("az_deg", self.az_deg, 0.0, 360.0),
            ("el_deg", self.el_deg, -90.0, 90.0),
            ("coarse_tolerance_deg", self.coarse_tolerance_deg, 0.01, 180.0),
            ("residual_tolerance_deg", self.residual_tolerance_deg, 0.0, 180.0),
        )
        for name, value, low, high in bounds:
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{name} 必须在 [{low:g}, {high:g}]，实得 {value!r}")
        for name, value in (("max_coarse_polls", self.max_coarse_polls),
                            ("max_fine_polls", self.max_fine_polls)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} 必须是正整数")


@dataclass(frozen=True)
class PointingSnapshot:
    """可序列化状态快照；``details`` 只放回调返回的原始诊断字段。"""

    stage: PointingStage
    message: str
    aligned: bool = False
    residual_deg: Optional[float] = None
    error: str = ""
    target_name: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage.value,
            "message": self.message,
            "aligned": self.aligned,
            "residual_deg": self.residual_deg,
            "error": self.error,
            "target_name": self.target_name,
            "details": dict(self.details),
        }


class PointingSession:
    """一次任务一台设备；终态后调用 ``reset()`` 才能开始新任务。"""

    def __init__(
        self,
        *,
        mount_capabilities: Callable[[], Mapping[str, Any]],
        coarse_point: Callable[[float, float], Mapping[str, Any]],
        coarse_status: Callable[[], Mapping[str, Any]],
        fine_slew: Callable[[float, float], Mapping[str, Any]],
        fine_status: Callable[[], Mapping[str, Any]],
        verify: Callable[[], SolveOutcome],
        abort: Callable[[], Mapping[str, Any]],
    ):
        self._mount_capabilities = mount_capabilities
        self._coarse_point = coarse_point
        self._coarse_status = coarse_status
        self._fine_slew = fine_slew
        self._fine_status = fine_status
        self._verify = verify
        self._abort = abort
        self._request: Optional[PointingRequest] = None
        self._snapshot = PointingSnapshot(PointingStage.IDLE, "尚未开始指向任务")
        self._coarse_polls = 0
        self._fine_polls = 0
        self._verification_started = False

    def snapshot(self) -> PointingSnapshot:
        return self._snapshot

    def reset(self) -> PointingSnapshot:
        """放弃当前任务并回到 idle；不代替设备 Abort。"""
        self._request = None
        self._coarse_polls = self._fine_polls = 0
        self._verification_started = False
        self._snapshot = PointingSnapshot(PointingStage.IDLE, "尚未开始指向任务")
        return self._snapshot

    def start(self, request: PointingRequest) -> PointingSnapshot:
        if self._snapshot.stage not in (PointingStage.IDLE, PointingStage.ALIGNED,
                                        PointingStage.FAILED, PointingStage.ABORTED):
            return self._set(PointingStage.FAILED, "已有指向任务未结束，拒绝覆盖",
                             error="session_active")
        if not isinstance(request, PointingRequest):
            return self._set(PointingStage.FAILED, "指向请求类型错误",
                             error="bad_request")
        self._request = request
        self._coarse_polls = self._fine_polls = 0
        self._verification_started = False
        return self._set(
            PointingStage.AWAIT_COARSE_APPROVAL,
            f"等待人工确认：云台粗指向 {request.target_name} "
            f"(Az {request.az_deg:g}°, El {request.el_deg:g}°)",
            target_name=request.target_name,
        )

    def approve_coarse(self) -> PointingSnapshot:
        if self._snapshot.stage is not PointingStage.AWAIT_COARSE_APPROVAL:
            return self._wrong_stage("approve_coarse", PointingStage.AWAIT_COARSE_APPROVAL)
        assert self._request is not None
        try:
            result = _mapping(self._coarse_point(self._request.az_deg,
                                                 self._request.el_deg),
                              "coarse_point")
        except Exception as exc:
            logger.debug("云台粗指向回调失败，已写入 FAILED 快照: %s", exc)
            return self._callback_failed("coarse_point", exc)
        if result.get("dispatched") is not True:
            return self._set(PointingStage.FAILED, "云台未确认执行粗指向指令",
                             error="coarse_not_dispatched", details=result,
                             target_name=self._request.target_name)
        self._coarse_polls = 0
        return self._set(PointingStage.COARSE_SETTLING,
                         "云台指令已下发，等待粗指向完成",
                         details=result, target_name=self._request.target_name)

    def approve_fine(self) -> PointingSnapshot:
        if self._snapshot.stage is not PointingStage.AWAIT_FINE_APPROVAL:
            return self._wrong_stage("approve_fine", PointingStage.AWAIT_FINE_APPROVAL)
        assert self._request is not None
        try:
            caps = _mapping(self._mount_capabilities(), "mount_capabilities")
        except Exception as exc:
            logger.debug("读取赤道仪能力回调失败，已写入 FAILED 快照: %s", exc)
            return self._callback_failed("mount_capabilities", exc)
        if caps.get("can_slew_radec") is not True:
            return self._set(PointingStage.FAILED,
                             "赤道仪未声明 CanSlew，拒绝精调",
                             error="mount_capability_missing", details=caps,
                             target_name=self._request.target_name)
        try:
            result = _mapping(self._fine_slew(self._request.ra_hours,
                                              self._request.dec_deg), "fine_slew")
        except Exception as exc:
            logger.debug("赤道仪精调回调失败，已写入 FAILED 快照: %s", exc)
            return self._callback_failed("fine_slew", exc)
        if result.get("dispatched") is not True and result.get("ok") is not True:
            return self._set(PointingStage.FAILED, "赤道仪未确认执行精调指令",
                             error="fine_not_dispatched", details=result,
                             target_name=self._request.target_name)
        self._fine_polls = 0
        self._verification_started = False
        return self._set(PointingStage.FINE_SETTLING,
                         "赤道仪精调指令已下发，等待运动停止",
                         details=result, target_name=self._request.target_name)

    def poll(self) -> PointingSnapshot:
        stage = self._snapshot.stage
        if stage is PointingStage.COARSE_SETTLING:
            return self._poll_coarse()
        if stage is PointingStage.FINE_SETTLING:
            return self._poll_fine()
        if stage is PointingStage.VERIFYING:
            return self._verify_once()
        return self._snapshot

    def abort(self) -> PointingSnapshot:
        if self._snapshot.stage in (PointingStage.IDLE, PointingStage.ALIGNED,
                                    PointingStage.ABORTED):
            return self._snapshot
        try:
            result = _mapping(self._abort(), "abort")
        except Exception as exc:
            logger.debug("Abort 回调失败，设备可能仍在运动，已写入 FAILED 快照: %s", exc)
            return self._set(PointingStage.FAILED,
                             f"Abort 调用失败，设备可能仍在运动：{exc}",
                             error="abort_failed")
        if result.get("dispatched") is not True and result.get("ok") is not True:
            message = "Abort 未被设备确认，设备可能仍在运动"
            errors = result.get("errors")
            if isinstance(errors, (list, tuple)) and errors:
                detail = "；".join(str(item)[:300] for item in errors[:3])
                if detail:
                    message += f"：{detail}"
            return self._set(PointingStage.FAILED, message,
                             error="abort_failed", details=result)
        return self._set(PointingStage.ABORTED, "设备已确认 Abort；是否停稳需回读复核",
                         details=result)

    def _poll_coarse(self) -> PointingSnapshot:
        assert self._request is not None
        self._coarse_polls += 1
        try:
            status = _mapping(self._coarse_status(), "coarse_status")
        except Exception as exc:
            logger.debug("读取粗指向状态回调失败，已写入 FAILED 快照: %s", exc)
            return self._callback_failed("coarse_status", exc)
        if status.get("aligned") is True and status.get("pose_valid") is True:
            return self._set(PointingStage.AWAIT_FINE_APPROVAL,
                             "粗指向已完成；等待人工确认赤道仪精调",
                             details=status, target_name=self._request.target_name)
        if self._coarse_polls >= self._request.max_coarse_polls:
            return self._set(PointingStage.FAILED, "粗指向等待超时，未进入精调",
                             error="coarse_timeout", details=status,
                             target_name=self._request.target_name)
        return self._set(PointingStage.COARSE_SETTLING,
                         f"等待云台粗指向完成（{self._coarse_polls}/"
                         f"{self._request.max_coarse_polls}）",
                         details=status, target_name=self._request.target_name)

    def _poll_fine(self) -> PointingSnapshot:
        assert self._request is not None
        self._fine_polls += 1
        try:
            status = _mapping(self._fine_status(), "fine_status")
        except Exception as exc:
            logger.debug("读取精调状态回调失败，已写入 FAILED 快照: %s", exc)
            return self._callback_failed("fine_status", exc)
        if status.get("slewing") is False:
            self._verification_started = False
            return self._set(PointingStage.VERIFYING,
                             "赤道仪已停止运动，开始图像解算残差验证",
                             details=status, target_name=self._request.target_name)
        if self._fine_polls >= self._request.max_fine_polls:
            return self._set(PointingStage.FAILED, "赤道仪精调等待超时，未做对准结论",
                             error="fine_timeout", details=status,
                             target_name=self._request.target_name)
        return self._set(PointingStage.FINE_SETTLING,
                         f"等待赤道仪停止运动（{self._fine_polls}/"
                         f"{self._request.max_fine_polls}）",
                         details=status, target_name=self._request.target_name)

    def _verify_once(self) -> PointingSnapshot:
        if self._verification_started:
            return self._snapshot
        self._verification_started = True
        assert self._request is not None
        try:
            outcome = self._verify()
        except Exception as exc:
            logger.debug("图像解算回调异常，已写入 FAILED 快照: %s", exc)
            return self._set(PointingStage.FAILED, f"图像解算异常：{exc}",
                             error="solver_exception",
                             target_name=self._request.target_name)
        if not isinstance(outcome, SolveOutcome):
            return self._set(PointingStage.FAILED,
                             "解算回调必须返回 SolveOutcome",
                             error="bad_solver_result",
                             target_name=self._request.target_name)
        residual = _finite(outcome.residual_deg)
        if not outcome.ok or residual is None:
            return self._set(PointingStage.FAILED,
                             outcome.reason or "图像解算未给出有效残差",
                             error=outcome.error or "residual_missing",
                             target_name=self._request.target_name,
                             details={"matched_stars": outcome.matched_stars})
        aligned = residual <= self._request.residual_tolerance_deg
        message = (f"已对准：图像解算残差 {residual:g}° ≤ "
                   f"{self._request.residual_tolerance_deg:g}°" if aligned else
                   f"未对准：图像解算残差 {residual:g}° > "
                   f"{self._request.residual_tolerance_deg:g}°")
        return self._set(PointingStage.ALIGNED if aligned else PointingStage.FAILED,
                         message, aligned=aligned, residual=residual,
                         error="" if aligned else "residual_too_large",
                         target_name=self._request.target_name,
                         details={"matched_stars": outcome.matched_stars,
                                  "solved_az_deg": outcome.az_deg,
                                  "solved_alt_deg": outcome.alt_deg})

    def _callback_failed(self, callback: str, exc: Exception) -> PointingSnapshot:
        return self._set(PointingStage.FAILED, f"{callback} 调用失败：{exc}",
                         error=f"{callback}_failed")

    def _wrong_stage(self, action: str, expected: PointingStage) -> PointingSnapshot:
        return self._set(self._snapshot.stage,
                         f"当前状态 {self._snapshot.stage.value} 不能执行 {action}；"
                         f"需要 {expected.value}",
                         error="wrong_stage", residual=self._snapshot.residual_deg)

    def _set(self, stage: PointingStage, message: str, *, aligned: bool = False,
             residual: Optional[float] = None, error: str = "",
             target_name: str = "", details: Optional[Mapping[str, Any]] = None) -> PointingSnapshot:
        self._snapshot = PointingSnapshot(
            stage=stage, message=message, aligned=aligned,
            residual_deg=residual, error=error,
            target_name=target_name or (self._request.target_name if self._request else ""),
            details=dict(details or {}),
        )
        return self._snapshot


def _mapping(value: Any, source: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{source} 必须返回 Mapping，实得 {type(value).__name__}")
    return dict(value)


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None
