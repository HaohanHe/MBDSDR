# SPDX-License-Identifier: MIT
"""P2-02 JSON 天空导览（观测会话）纯内核。

导览是**数据**，不是脚本语言：只允许 ``select/goto/wait/set_rate/label``
五种步骤。执行状态由显式 ``start_unix``、注入的目标解析器和真实时长驱动，
任意时刻可用 ``state_at`` 确定性重演；暂停/取消只停止推进，不篡改状态。

本模块不导入 Qt、不打开硬件、不联网、不写文件。goto 复用
:class:`mbdsdr_ai.sky_interaction.GotoAnimation`，时间复用
:class:`mbdsdr_ai.new_spacetime.TimeEngine`。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .new_spacetime import TimeEngine
from .sky_interaction import GotoAnimation, ViewState

SCHEMA = "mbdsdr.sky-tour/1"
MAX_TOUR_STEPS = 1000
MAX_TARGETS = 1000
MAX_WAIT_SECONDS = 86400.0
MAX_GOTO_MS = 60000.0
MAX_RATE = 3600.0
MIN_FOV_DEG = 0.5
MAX_FOV_DEG = 180.0

TargetResolver = Callable[[str, float, float], Mapping[str, Any]]
CancelToken = Callable[[], bool]


class TourValidationError(ValueError):
    """导览 JSON 不符合 schema；``step_index`` 为 None 表示文档级错误。"""

    def __init__(self, reason: str, *, code: str = "invalid_tour",
                 step_index: Optional[int] = None):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.step_index = step_index

    def payload(self) -> Dict[str, Any]:
        return {"error": self.code, "reason": self.reason,
                "step_index": self.step_index}


class TourExecutionError(RuntimeError):
    """导览结构合法，但执行时目标解析失败或定位越界。"""

    def __init__(self, reason: str, *, code: str = "execution_failed",
                 step_index: Optional[int] = None):
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.step_index = step_index

    def payload(self) -> Dict[str, Any]:
        return {"error": self.code, "reason": self.reason,
                "step_index": self.step_index}


@dataclass(frozen=True)
class TourTarget:
    name: str
    az_deg: float
    alt_deg: float
    fov_deg: Optional[float] = None
    label: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "az_deg": self.az_deg,
                "alt_deg": self.alt_deg, "fov_deg": self.fov_deg,
                "label": self.label}


@dataclass(frozen=True)
class TourStep:
    index: int
    op: str
    target: Optional[str] = None
    duration_s: float = 0.0
    rate: Optional[float] = None
    text: Optional[str] = None
    fov_deg: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"index": self.index, "op": self.op, "target": self.target,
                "duration_s": self.duration_s, "rate": self.rate,
                "text": self.text, "fov_deg": self.fov_deg}


@dataclass(frozen=True)
class TourDocument:
    title: str
    start_unix: float
    start_rate: float
    initial_view: ViewState
    targets: Dict[str, TourTarget]
    steps: tuple[TourStep, ...]
    step_starts_s: tuple[float, ...] = field(init=False)
    step_ends_s: tuple[float, ...] = field(init=False)
    total_duration_s: float = field(init=False)

    def __post_init__(self) -> None:
        starts: List[float] = []
        ends: List[float] = []
        cursor = 0.0
        for step in self.steps:
            starts.append(cursor)
            cursor += step.duration_s
            ends.append(cursor)
        object.__setattr__(self, "step_starts_s", tuple(starts))
        object.__setattr__(self, "step_ends_s", tuple(ends))
        object.__setattr__(self, "total_duration_s", cursor)

    def step_table(self) -> List[Dict[str, Any]]:
        rows = []
        for step, start, end in zip(
                self.steps, self.step_starts_s, self.step_ends_s):
            row = step.as_dict()
            row.update({"start_s": start, "end_s": end})
            rows.append(row)
        return rows


@dataclass(frozen=True)
class TourSnapshot:
    requested_s: float
    elapsed_s: float
    unix_s: float
    rate: float
    view: Dict[str, float]
    selected: Optional[str]
    target: Optional[Dict[str, Any]]
    label: str
    active_step: Optional[int]
    completed_steps: tuple[int, ...]
    completed: bool

    def as_dict(self) -> Dict[str, Any]:
        return {
            "requested_s": self.requested_s,
            "elapsed_s": self.elapsed_s,
            "unix_s": self.unix_s,
            "rate": self.rate,
            "view": dict(self.view),
            "selected": self.selected,
            "target": self.target,
            "label": self.label,
            "active_step": self.active_step,
            "completed_steps": list(self.completed_steps),
            "completed": self.completed,
        }


def _unknown(mapping: Mapping[str, Any], allowed: Sequence[str], *,
             step_index: Optional[int] = None) -> None:
    extra = sorted(set(mapping) - set(allowed))
    if extra:
        where = f"步骤 {step_index}" if step_index is not None else "文档"
        raise TourValidationError(
            f"{where} 含未知字段：{', '.join(extra)}",
            code="unknown_field", step_index=step_index)


def _number(value: Any, name: str, *, low: Optional[float] = None,
            high: Optional[float] = None, step_index: Optional[int] = None,
            allow_zero: bool = True) -> float:
    if isinstance(value, bool):
        raise TourValidationError(
            f"{name} 必须是数字，不能是布尔值",
            code="invalid_number", step_index=step_index)
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise TourValidationError(
            f"{name} 必须是有限数字", code="invalid_number",
            step_index=step_index) from None
    if not math.isfinite(out):
        raise TourValidationError(
            f"{name} 必须是有限数字", code="non_finite",
            step_index=step_index)
    if low is not None and out < low:
        raise TourValidationError(
            f"{name} 小于下限 {low}", code="out_of_range",
            step_index=step_index)
    if high is not None and out > high:
        raise TourValidationError(
            f"{name} 大于上限 {high}", code="out_of_range",
            step_index=step_index)
    if not allow_zero and out == 0.0:
        raise TourValidationError(
            f"{name} 必须大于 0", code="out_of_range",
            step_index=step_index)
    return out


def _text(value: Any, name: str, *, max_len: int = 200,
          step_index: Optional[int] = None, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TourValidationError(
            f"{name} 必须是字符串", code="invalid_text",
            step_index=step_index)
    out = value.strip()
    if not allow_empty and not out:
        raise TourValidationError(
            f"{name} 不能为空", code="empty_text", step_index=step_index)
    if len(out) > max_len:
        raise TourValidationError(
            f"{name} 超过 {max_len} 字符", code="text_too_long",
            step_index=step_index)
    return out


def _parse_target(name: str, raw: Mapping[str, Any], *,
                  step_index: Optional[int] = None) -> TourTarget:
    _unknown(raw, ("az_deg", "alt_deg", "fov_deg", "label"),
             step_index=step_index)
    name = _text(name, "目标名", max_len=128, step_index=step_index)
    az = _number(raw.get("az_deg"), "az_deg", low=0.0, high=360.0,
                 step_index=step_index)
    alt = _number(raw.get("alt_deg"), "alt_deg", low=-90.0, high=90.0,
                  step_index=step_index)
    fov_raw = raw.get("fov_deg")
    fov = None if fov_raw is None else _number(
        fov_raw, "fov_deg", low=MIN_FOV_DEG, high=MAX_FOV_DEG,
        step_index=step_index)
    label_raw = raw.get("label")
    label = None if label_raw is None else _text(
        label_raw, "目标 label", max_len=200, step_index=step_index)
    return TourTarget(name=name, az_deg=az % 360.0, alt_deg=alt,
                      fov_deg=fov, label=label)


def parse_tour(raw: Any) -> TourDocument:
    """严格校验并归一化导览 JSON；不执行、不修改输入。"""
    if not isinstance(raw, dict):
        raise TourValidationError("导览根必须是 JSON object", code="root_type")
    _unknown(raw, ("schema", "title", "start_unix", "start_rate",
                   "view", "targets", "steps"))
    if raw.get("schema") != SCHEMA:
        raise TourValidationError(
            f"schema 必须是 {SCHEMA}", code="schema_mismatch")
    if "start_unix" not in raw:
        raise TourValidationError(
            "缺少 start_unix；导览必须显式锚定 UTC，不能读墙钟",
            code="missing_start_unix")
    start_unix = _number(raw["start_unix"], "start_unix",
                         low=-62135596800.0, high=253402300799.0)
    start_rate = _number(raw.get("start_rate", 1.0), "start_rate",
                         low=-MAX_RATE, high=MAX_RATE)
    title = _text(raw.get("title", "未命名导览"), "title", max_len=200,
                  allow_empty=True) or "未命名导览"

    view_raw = raw.get("view", {})
    if not isinstance(view_raw, dict):
        raise TourValidationError("view 必须是 JSON object", code="view_type")
    _unknown(view_raw, ("az_deg", "alt_deg", "fov_deg"))
    view = ViewState(
        center_az=_number(view_raw.get("az_deg", 0.0), "view.az_deg",
                          low=0.0, high=360.0) % 360.0,
        center_alt=_number(view_raw.get("alt_deg", 90.0), "view.alt_deg",
                           low=-90.0, high=90.0),
        fov_deg=_number(view_raw.get("fov_deg", 120.0), "view.fov_deg",
                        low=MIN_FOV_DEG, high=MAX_FOV_DEG),
    )

    targets_raw = raw.get("targets", {})
    if not isinstance(targets_raw, dict):
        raise TourValidationError("targets 必须是 JSON object",
                                  code="targets_type")
    if len(targets_raw) > MAX_TARGETS:
        raise TourValidationError(
            f"targets 超过 {MAX_TARGETS} 个", code="too_many_targets")
    targets: Dict[str, TourTarget] = {}
    for name, target_raw in targets_raw.items():
        if not isinstance(target_raw, dict):
            raise TourValidationError(
                f"目标 {name!r} 必须是 JSON object", code="target_type")
        target = _parse_target(str(name), target_raw)
        targets[target.name] = target

    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list):
        raise TourValidationError("steps 必须是 JSON array", code="steps_type")
    if len(steps_raw) > MAX_TOUR_STEPS:
        raise TourValidationError(
            f"steps 超过 {MAX_TOUR_STEPS} 个", code="too_many_steps")

    steps: List[TourStep] = []
    for index, item in enumerate(steps_raw):
        if not isinstance(item, dict):
            raise TourValidationError(
                f"步骤 {index} 必须是 JSON object", code="step_type",
                step_index=index)
        op = item.get("op")
        if op not in ("select", "goto", "wait", "set_rate", "label"):
            raise TourValidationError(
                f"步骤 {index} 的 op 不支持：{op!r}",
                code="unknown_op", step_index=index)
        if op in ("select", "goto"):
            _unknown(item, ("op", "target", "duration_ms", "fov_deg")
                     if op == "goto" else ("op", "target"),
                     step_index=index)
            target = _text(item.get("target"), "target", max_len=128,
                           step_index=index)
            duration_s = 0.0
            fov = None
            if op == "goto":
                duration_s = _number(
                    item.get("duration_ms", 200.0), "duration_ms",
                    low=0.0, high=MAX_GOTO_MS, step_index=index) / 1000.0
                if item.get("fov_deg") is not None:
                    fov = _number(item["fov_deg"], "fov_deg",
                                  low=MIN_FOV_DEG, high=MAX_FOV_DEG,
                                  step_index=index)
            steps.append(TourStep(index=index, op=op, target=target,
                                  duration_s=duration_s, fov_deg=fov))
        elif op == "wait":
            _unknown(item, ("op", "seconds"), step_index=index)
            seconds = _number(item.get("seconds"), "seconds",
                              low=0.0, high=MAX_WAIT_SECONDS,
                              allow_zero=False, step_index=index)
            steps.append(TourStep(index=index, op=op, duration_s=seconds))
        elif op == "set_rate":
            _unknown(item, ("op", "rate"), step_index=index)
            rate = _number(item.get("rate"), "rate",
                           low=-MAX_RATE, high=MAX_RATE, step_index=index)
            steps.append(TourStep(index=index, op=op, rate=rate))
        else:  # label
            _unknown(item, ("op", "text"), step_index=index)
            text = _text(item.get("text"), "text", max_len=200,
                         step_index=index)
            steps.append(TourStep(index=index, op=op, text=text))

    return TourDocument(title=title, start_unix=start_unix,
                        start_rate=start_rate, initial_view=view,
                        targets=targets, steps=tuple(steps))


def _view_dict(view: ViewState) -> Dict[str, float]:
    return {"center_az": float(view.center_az),
            "center_alt": float(view.center_alt),
            "fov_deg": float(view.fov_deg),
            "rotation": float(view.rotation)}


class TourRunner:
    """确定性导览执行器。

    ``state_at`` 可从初始状态重演任意真实时刻；``advance`` 只推进一个虚拟
    真实时钟。暂停/取消不会写入导览文档，也不会碰全局 TimeEngine。
    """

    def __init__(self, document: TourDocument,
                 resolver: Optional[TargetResolver] = None,
                 cancel_token: Optional[CancelToken] = None):
        self.document = document
        self.resolver = resolver
        self.cancel_token = cancel_token
        self.elapsed_s = 0.0
        self.status = "ready"

    def _resolve(self, name: str, unix_s: float,
                 rate: float) -> TourTarget:
        if name in self.document.targets:
            return self.document.targets[name]
        if self.resolver is None:
            raise TourExecutionError(
                f"目标 {name!r} 不存在，且未提供目标解析器",
                code="target_not_found")
        try:
            raw = self.resolver(name, unix_s, rate)
        except Exception as exc:  # noqa: BLE001 - 外部解析器错误统一封装
            raise TourExecutionError(
                f"目标 {name!r} 解析失败：{exc}",
                code="target_resolution_failed") from exc
        if not isinstance(raw, Mapping):
            raise TourExecutionError(
                f"目标 {name!r} 解析器必须返回 mapping",
                code="target_resolution_failed")
        try:
            return _parse_target(name, raw)
        except TourValidationError as exc:
            raise TourExecutionError(
                f"目标 {name!r} 解析结果非法：{exc.reason}",
                code="target_resolution_failed") from exc

    def state_at(self, requested_s: float) -> TourSnapshot:
        """返回真实 ``requested_s`` 秒处的确定性状态；超出导览末端时冻结。"""
        requested = _number(requested_s, "requested_s", low=0.0)
        elapsed = min(requested, self.document.total_duration_s)
        engine = TimeEngine()
        engine.set_unix(self.document.start_unix)
        engine.set_rate(self.document.start_rate)
        view = self.document.initial_view.copy()
        selected: Optional[str] = None
        target: Optional[TourTarget] = None
        label = self.document.title
        completed: List[int] = []
        active: Optional[int] = None
        cursor = 0.0

        for step in self.document.steps:
            if elapsed + 1e-12 < cursor:
                break
            if step.op in ("select", "goto"):
                assert step.target is not None
                resolved = self._resolve(step.target, engine.now_unix(),
                                         engine.get_rate())
                target = resolved
                selected = resolved.name
                if step.op == "select":
                    completed.append(step.index)
                    continue
                anim = GotoAnimation(
                    view, resolved.az_deg, resolved.alt_deg,
                    target_fov=(step.fov_deg if step.fov_deg is not None
                                else resolved.fov_deg),
                    duration_ms=step.duration_s * 1000.0)
                local = max(0.0, elapsed - cursor)
                if local + 1e-12 >= step.duration_s:
                    engine.tick(step.duration_s)
                    view, _done = anim.step(step.duration_s * 1000.0)
                    cursor += step.duration_s
                    completed.append(step.index)
                    continue
                engine.tick(local)
                view, _done = anim.step(local * 1000.0)
                active = step.index
                break

            if step.op == "set_rate":
                assert step.rate is not None
                engine.set_rate(step.rate)
                completed.append(step.index)
                continue
            if step.op == "label":
                label = step.text or label
                completed.append(step.index)
                continue

            # wait：真实时间流逝，模拟时间按当前倍率推进。
            local = max(0.0, elapsed - cursor)
            if local + 1e-12 >= step.duration_s:
                engine.tick(step.duration_s)
                cursor += step.duration_s
                completed.append(step.index)
                continue
            engine.tick(local)
            active = step.index
            break

        done = active is None and len(completed) == len(self.document.steps)
        return TourSnapshot(
            requested_s=requested,
            elapsed_s=elapsed,
            unix_s=engine.now_unix(),
            rate=engine.get_rate(),
            view=_view_dict(view),
            selected=selected,
            target=target.as_dict() if target is not None else None,
            label=label,
            active_step=active,
            completed_steps=tuple(completed),
            completed=done,
        )

    def advance(self, real_dt_s: float,
                cancel_token: Optional[CancelToken] = None) -> TourSnapshot:
        dt = _number(real_dt_s, "real_dt_s", low=0.0)
        if self.status in ("paused", "cancelled", "completed"):
            return self.state()
        token = cancel_token or self.cancel_token
        if token is not None and token():
            self.status = "cancelled"
            return self.state()
        self.status = "running"
        remaining = dt
        snap = self.state()
        while remaining > 0.0 and self.status == "running":
            chunk = min(0.1, remaining)
            self.elapsed_s = min(self.document.total_duration_s,
                                 self.elapsed_s + chunk)
            remaining -= chunk
            snap = self.state()
            if snap.completed:
                self.status = "completed"
                break
            # 取消检查放在推进一个 tick **之后**：token 在第 N 次询问时才
            # 生效，已流逝的 N-1 个 0.1s 是真实发生过的，不能回滚成 0。
            if token is not None and token():
                self.status = "cancelled"
                break
        return snap

    def pause(self) -> TourSnapshot:
        if self.status not in ("completed", "cancelled"):
            self.status = "paused"
        return self.state()

    def resume(self) -> TourSnapshot:
        if self.status not in ("completed", "cancelled"):
            self.status = "running"
        return self.state()

    def cancel(self) -> TourSnapshot:
        self.status = "cancelled"
        return self.state()

    def seek(self, seconds: float) -> TourSnapshot:
        snap = self.state_at(seconds)
        self.elapsed_s = snap.elapsed_s
        self.status = "completed" if snap.completed else "ready"
        return snap

    def seek_step(self, index: int) -> TourSnapshot:
        """定位到指定步骤**完成后**的状态；用于按步骤回放。"""
        if isinstance(index, bool) or not isinstance(index, int):
            raise TourExecutionError("step 必须是整数", code="invalid_step")
        if index < 0 or index >= len(self.document.steps):
            raise TourExecutionError(
                f"step 越界：{index}；有效范围 0..{len(self.document.steps)-1}",
                code="step_out_of_range", step_index=index)
        return self.seek(self.document.step_ends_s[index])

    def state(self) -> TourSnapshot:
        return self.state_at(self.elapsed_s)


__all__ = [
    "SCHEMA", "MAX_TOUR_STEPS", "MAX_WAIT_SECONDS", "MAX_RATE",
    "TourValidationError", "TourExecutionError", "TourTarget", "TourStep",
    "TourDocument", "TourSnapshot", "TourRunner", "parse_tour",
]
