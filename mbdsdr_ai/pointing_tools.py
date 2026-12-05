# SPDX-License-Identifier: MIT
"""Agent/MCP adapter for the two-stage pointing session.

The service deliberately separates task creation from hardware construction:
``pointing_start`` only records a request and ``pointing_poll`` only queries or
verifies the current state.  A real session factory is invoked on the first
approval, so merely planning a target cannot move a mount.  Callers must inject
a factory built from real gimbal/mount/frame providers; the default is fail
closed and never creates a simulated device.
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any, Callable, Dict, Mapping, Optional

from .error_catalog import suggestion as error_suggestion
from .pointing_session import (PointingRequest, PointingSession,
                               PointingStage)
from .tool_registry import ToolRegistry, ToolResult

POINTING_DOMAIN = "指向会话"
POINTING_TOOLS = (
    "pointing_start",
    "pointing_approve",
    "pointing_poll",
    "pointing_abort",
)

_ACTIVE_STAGES = frozenset({
    PointingStage.AWAIT_COARSE_APPROVAL,
    PointingStage.COARSE_SETTLING,
    PointingStage.AWAIT_FINE_APPROVAL,
    PointingStage.FINE_SETTLING,
    PointingStage.VERIFYING,
})
_START_FIELDS = (
    "target_name", "ra_hours", "dec_deg", "az_deg", "el_deg",
    "coarse_tolerance_deg", "residual_tolerance_deg",
    "max_coarse_polls", "max_fine_polls",
)


class PointingToolService:
    """One physical pointing task at a time; all methods are thread-safe."""

    def __init__(self, session_factory: Optional[Callable[[PointingRequest], PointingSession]] = None):
        self._session_factory = session_factory
        self._session: Optional[PointingSession] = None
        self._request: Optional[PointingRequest] = None
        self._task_id = ""
        self._prehardware_aborted = False
        self._lock = threading.RLock()

    def set_session_factory(self, factory: Callable[[PointingRequest], PointingSession]) -> None:
        """Inject/replace the real hardware session factory for subsequent tasks."""
        if not callable(factory):
            raise TypeError("session_factory 必须可调用")
        with self._lock:
            self._session_factory = factory

    @staticmethod
    def _result(name: str, ok: bool, data: Dict[str, Any], args: Mapping[str, Any]) -> ToolResult:
        error = str(data.get("error") or "")
        payload = dict(data)
        payload.setdefault("ok", ok)
        return ToolResult(
            success=ok,
            tool_name=name,
            args=dict(args),
            content=json.dumps(payload, ensure_ascii=False, default=str),
            data=payload,
            error=error,
            next_step="" if ok else error_suggestion(error),
        )

    def _snapshot_data(self, data: Dict[str, Any]) -> Dict[str, Any]:
        if self._task_id:
            data["task_id"] = self._task_id
        if self._request is not None:
            data.setdefault("target_name", self._request.target_name)
        data.setdefault("session_configured", self._session_factory is not None)
        return data

    def _error(self, name: str, args: Mapping[str, Any], code: str,
               message: str, **extra: Any) -> ToolResult:
        data = {"error": code, "message": message, **extra}
        return self._result(name, False, self._snapshot_data(data), args)

    def _require_task(self, name: str, args: Mapping[str, Any]) -> Optional[ToolResult]:
        task_id = str(args.get("task_id") or "").strip()
        if not self._task_id or self._request is None:
            return self._error(name, args, "session_required", "当前没有指向任务；请先 pointing_start。")
        if not task_id:
            return self._error(name, args, "bad_request", "task_id 不能为空。")
        if task_id != self._task_id:
            return self._error(name, args, "session_mismatch",
                               "task_id 与当前指向会话不一致；请先 pointing_poll 读取当前任务。",
                               current_task_id=self._task_id)
        return None

    def start(self, args: dict) -> ToolResult:
        name = "pointing_start"
        args = dict(args or {})
        with self._lock:
            stage = self._current_stage()
            if self._request is not None and stage in _ACTIVE_STAGES:
                return self._error(
                    name, args, "session_active",
                    "已有活动指向任务；先查询/完成或中止并确认设备停止后再新建。",
                    stage=stage.value)
            if stage is PointingStage.FAILED:
                return self._error(
                    name, args, "session_active",
                    "上一任务失败且设备停止状态尚未确认；请先 pointing_abort，"
                    "只有设备确认后才能新建任务。",
                    stage=stage.value)
            # ALIGNED and ABORTED are explicit terminal states.  A replacement
            # still starts at AWAIT_COARSE_APPROVAL and cannot move immediately.
            try:
                raw_name = args["target_name"]
                if not isinstance(raw_name, str):
                    raise ValueError("target_name 必须是字符串")
                numeric = {}
                for key in ("ra_hours", "dec_deg", "az_deg", "el_deg",
                            "coarse_tolerance_deg", "residual_tolerance_deg"):
                    value = args.get(key, 5.0 if key == "coarse_tolerance_deg" else None)
                    if key == "residual_tolerance_deg" and value is None:
                        value = 0.5
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise ValueError(f"{key} 必须是 JSON 数字")
                    numeric[key] = float(value)
                polls = {}
                for key, default in (("max_coarse_polls", 40), ("max_fine_polls", 40)):
                    value = args.get(key, default)
                    if isinstance(value, bool) or not isinstance(value, int):
                        raise ValueError(f"{key} 必须是正整数")
                    polls[key] = value
                request = PointingRequest(
                    target_name=raw_name.strip(), **numeric, **polls)
            except (KeyError, TypeError, ValueError) as exc:
                return self._error(name, args, "bad_request", f"指向请求不合法：{exc}")

            # Keep the old terminal session untouched until a replacement is
            # explicitly cleared by abort().  start itself never touches hardware.
            self._request = request
            self._session = None
            self._prehardware_aborted = False
            self._task_id = f"point-{uuid.uuid4().hex}"
            return self._result(name, True, self._snapshot_data({
                "ok": True,
                "task_id": self._task_id,
                "stage": PointingStage.AWAIT_COARSE_APPROVAL.value,
                "message": "任务已建立，尚未连接或驱动设备；批准粗指向后才会下发运动。",
                "request": {key: getattr(request, key) for key in _START_FIELDS},
                "next_action": "pointing_approve phase=coarse",
            }), args)

    def approve(self, args: dict) -> ToolResult:
        name = "pointing_approve"
        args = dict(args or {})
        with self._lock:
            task_id = str(args.get("task_id") or "").strip()
            rejection = self._require_task(name, args)
            if rejection is not None:
                return rejection
            phase = str(args.get("phase") or "").strip().lower()
            if phase not in ("coarse", "fine"):
                return self._error(name, args, "bad_request",
                                   "phase 必须是 coarse 或 fine，且与当前等待阶段一致。")
            expected = (PointingStage.AWAIT_COARSE_APPROVAL if phase == "coarse"
                        else PointingStage.AWAIT_FINE_APPROVAL)
            stage = self._current_stage()
            if stage is not expected:
                return self._error(
                    name, args, "wrong_stage",
                    f"当前阶段 {stage.value} 不允许批准 {phase}。",
                    stage=stage.value, expected_stage=expected.value)
            if self._session_factory is None:
                return self._error(
                    name, args, "hardware_unavailable",
                    "未注入真实云台/赤道仪/解算器会话工厂；拒绝模拟指向或宣称运动。",
                    stage=stage.value)
            if phase == "coarse" and self._session is None:
                try:
                    self._session = self._session_factory(self._request)
                except Exception as exc:
                    return self._error(name, args, "driver_exception",
                                       f"真实指向会话构造失败：{type(exc).__name__}: {exc}")
                # The factory is expected to return a fresh idle session.  Do
                # not accept a shared session carrying another task's state.
                if self._session.snapshot().stage is not PointingStage.IDLE:
                    self._session = None
                    return self._error(name, args, "session_active",
                                       "硬件工厂返回了非 idle 会话，拒绝覆盖其它任务。")
                try:
                    self._session.start(self._request)
                except Exception as exc:
                    self._session = None
                    self._prehardware_aborted = True
                    return self._error(name, args, "driver_exception",
                                       f"指向会话启动失败，未批准运动：{type(exc).__name__}: {exc}")
            assert self._session is not None
            snapshot = (self._session.approve_coarse() if phase == "coarse"
                        else self._session.approve_fine())
            data = snapshot.to_dict()
            data["approved_task_id"] = task_id
            data["approved_phase"] = phase
            return self._snapshot_result(name, args, data)

    def poll(self, args: dict) -> ToolResult:
        name = "pointing_poll"
        args = dict(args or {})
        with self._lock:
            rejection = self._require_task(name, args)
            if rejection is not None:
                return rejection
            if self._session is None:
                return self._snapshot_result(name, args, {
                    "stage": (PointingStage.ABORTED.value if self._prehardware_aborted
                              else PointingStage.AWAIT_COARSE_APPROVAL.value),
                    "aligned": False,
                    "message": ("任务已在设备运动前取消。" if self._prehardware_aborted
                                else "等待人工批准粗指向；尚未连接或驱动设备。"),
                })
            snapshot = self._session.poll()
            return self._snapshot_result(name, args, snapshot.to_dict())

    def abort(self, args: dict) -> ToolResult:
        name = "pointing_abort"
        args = dict(args or {})
        with self._lock:
            # abort is the safe exit from failed/terminal tasks too.  Require
            # the current ID so a stale caller cannot stop a newer task.
            rejection = self._require_task(name, args)
            if rejection is not None:
                return rejection
            previous_stage = self._current_stage()
            repeat_abort = previous_stage is PointingStage.ABORTED
            already_aligned = previous_stage is PointingStage.ALIGNED
            if self._session is None:
                self._prehardware_aborted = True
                data = {
                    "stage": PointingStage.ABORTED.value,
                    "aligned": False,
                    "message": ("任务此前已在设备运动前取消；本次未构造硬件会话。"
                                if repeat_abort else
                                "任务尚未构造硬件会话或下发运动，已直接取消。"),
                }
            elif already_aligned:
                # PointingSession.abort() treats ALIGNED as a no-op.  Do not
                # relabel that no-op as a newly confirmed hardware stop.
                data = self._session.snapshot().to_dict()
                data["message"] = ("任务已对准；未重复下发 abort，本回执不是"
                                   "新的设备停止确认。如需停止其它运动请使用"
                                   " mount_abort/gimbal_stop。")
            else:
                snapshot = self._session.abort()
                data = snapshot.to_dict()
            aborted = data.get("stage") == PointingStage.ABORTED.value
            hardware = self._session is not None
            # PointingSession.abort() acknowledges the stop request; the
            # existing desktop adapter does not yet read back slewing=False.
            # Keep stop_confirmed as the legacy "abort callback succeeded"
            # signal, but never equate it with a verified stationary mount.
            data["stop_confirmed"] = aborted
            data["abort_acknowledged"] = aborted and hardware
            data["device_stop_confirmed"] = aborted and hardware
            data["stationary_confirmed"] = False if hardware else None
            data["device_may_still_move"] = hardware and not already_aligned
            data["hardware_session_constructed"] = hardware
            if repeat_abort:
                data["repeat_abort"] = True
            if already_aligned:
                data["already_aligned"] = True
            elif aborted:
                separator = "" if str(data.get("message", "")).endswith(("。", "；")) else "；"
                data["message"] += (separator + "此前已确认 Abort，本次未重复下发。"
                                    if repeat_abort else
                                    separator + ("可建立新任务，但机械未回读停稳前"
                                                  "不得重新 slew；新任务仍需人工批准。"))
                if hardware:
                    data["message"] += "Abort 已获确认，但尚未回读机械停稳。"
            elif not aborted:
                data["device_may_still_move"] = True
            return self._snapshot_result(name, args, data)

    def _current_stage(self) -> PointingStage:
        if self._session is not None:
            return self._session.snapshot().stage
        if self._request is None:
            return PointingStage.IDLE
        return (PointingStage.ABORTED if self._prehardware_aborted
                else PointingStage.AWAIT_COARSE_APPROVAL)

    def _snapshot_result(self, name: str, args: Mapping[str, Any],
                         data: Dict[str, Any]) -> ToolResult:
        stage = str(data.get("stage") or "")
        ok = (not data.get("error")
              and stage not in (PointingStage.FAILED.value,))
        # A residual-too-large result is a completed verification, not a
        # successful alignment.  Keep success=False unless aligned=True.
        if stage == PointingStage.ALIGNED.value:
            ok = data.get("aligned") is True
        payload = self._snapshot_data(data)
        if data.get("error"):
            payload.setdefault("message", data.get("message") or data["error"])
        return self._result(name, ok, payload, args)


def _schema(properties: Dict[str, Any], required: list[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


def register_pointing_tools(registry: ToolRegistry,
                            service: Optional[PointingToolService] = None
                            ) -> PointingToolService:
    """Register the four tools on an agent registry.

    MCP uses the same service through ``pointing_service(controller)``; this
    function only handles the agent-side registry and does not perform a second
    confirmation check inside handlers.
    """
    service = service or PointingToolService()
    number = {"type": "number"}
    integer = {"type": "integer"}
    task_id = {"type": "string", "description": "pointing_start 返回的任务 ID"}
    confirm_token = {"type": "string", "description": "外部确认通道签发的一次性 token"}
    specs = {
        "pointing_start": (
            "建立两级指向任务并等待人工粗指向批准；只登记目标，不连接或驱动设备。"
            "RA 用小时，Az/Dec/El 用度。已有活动或未确认处置的终态任务时拒绝覆盖。",
            _schema({
                "target_name": {"type": "string"},
                "ra_hours": number, "dec_deg": number,
                "az_deg": number, "el_deg": number,
                "coarse_tolerance_deg": number,
                "residual_tolerance_deg": number,
                "max_coarse_polls": integer, "max_fine_polls": integer,
            }, ["target_name", "ra_hours", "dec_deg", "az_deg", "el_deg"]),
            service.start, False),
        "pointing_approve": (
            "人工批准当前 task 的 coarse 或 fine 阶段。coarse 首次批准才构造真实"
            "硬件会话并下发粗指向；fine 批准要求支架能力与真实解算流程。"
            "必须携带绑定 task_id/phase 的一次性确认 token。",
            _schema({"task_id": task_id,
                     "phase": {"type": "string", "enum": ["coarse", "fine"]},
                     "confirm_token": confirm_token},
                    ["task_id", "phase"]),
            service.approve, True),
        "pointing_poll": (
            "只读查询/推进当前指向状态：轮询设备完成/停止状态，并在 VERIFYING "
            "阶段执行一次已注入的真实图像解算。不会发起新的粗指向或精调运动；"
            "只有有限残差不超过容差时 aligned=true。",
            _schema({"task_id": task_id}, ["task_id"]), service.poll, False),
        "pointing_abort": (
            "中止当前指向任务。设备未确认时返回 abort_failed 并明确警告可能仍在"
            "运动；确认后也必须继续回读是否停稳。task_id 防止误中止新任务。",
            _schema({"task_id": task_id}, ["task_id"]), service.abort, True),
    }
    for name, (description, parameters, handler, write) in specs.items():
        registry.register(name, description, parameters, handler,
                          category=POINTING_DOMAIN, write=write,
                          parallel_safe=False)
    return service
