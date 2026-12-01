# SPDX-License-Identifier: MIT
"""模型链路的人工确认条（Qt 无关的状态机与文案）。

背景
----
``mbdsdr_ai.tool_registry.call_from_model`` 对 ``confirm`` / ``hard_gate``
写工具要求外部确认通道签发的一次性 ``confirm_token``。桌面此前只有本地
能力协商（无 API Key 通路）有确认按钮；模型链路拿到的是 ``gated`` 结果，
用户只看到「失败」，没有「要不要执行」的入口。

本模块只负责**可测的纯逻辑**：

* :func:`describe_confirmation` 把工具名 + 参数翻译成用户能判断的四件事：
  要做什么、哪台设备/哪个目标、会持续多久、能不能撤回；
* :func:`pending_confirmations` 从模型这一轮的 ``tool_results`` 里挑出
  ``data.gated`` 的调用（只挑，不改判定）；
* :class:`ConfirmController` 管理 pending → 允许 / 拒绝 / 超时以及
  「已授权 → 已受理·未完成 → 完成/失败」的状态流转。

放行逻辑**不在这里**：真正的 token 由 ``tx_guard.issue_confirmation``
签发、由 ``ToolRegistry.call_from_model`` 校验。本模块的 ``issue_token``
回调仅转调既有桌面确认面，绝不自行拼一个放行条件。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from mbdsdr_ai.tool_registry import (
    WRITE_TOOL_GRADE_CONFIRM,
    WRITE_TOOL_GRADE_HARD_GATE,
    write_tool_grade,
    write_tool_grade_reason,
)
from mbdsdr_ai.tool_results import tool_success
from mbdsdr_ai.tx_guard import action_digest

#: 确认条有效期：与 tx_guard 默认 TTL 一致。超时只失效确认条，不签发 token。
CONFIRM_TIMEOUT_S = 120.0

STATUS_PENDING = "pending"
STATUS_ALLOWED = "allowed"       # token 已签发，执行中
STATUS_ACCEPTED = "accepted"     # 长时动作已受理，尚未完成
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_REJECTED = "rejected"
STATUS_EXPIRED = "expired"

#: 一次性 token 已被消费/不匹配等拒绝码：确认条重新变为可确认。
_RETRYABLE_GATE_CODES = (
    "gate_expired", "gate_token_used", "gate_unknown_token",
    "gate_token_mismatch", "gate_action_mismatch", "gate_revoked",
    "gate_not_armed", "audit_write_failed",
)

_GRADE_LABEL = {
    WRITE_TOOL_GRADE_HARD_GATE: "高危动作（hard_gate）",
    WRITE_TOOL_GRADE_CONFIRM: "写入动作（confirm）",
}

#: 每个工具的「做什么 / 多久 / 能否撤回」。没有专条的走通用描述，
#: 宁可写得保守（不可撤回、单次动作），也不替用户猜一个乐观结论。
_TOOL_UI: Dict[str, Dict[str, str]] = {
    "sky_receive_satellite": {
        "what": "对目标卫星启动接收任务：闭环跟踪调谐，可选云台跟随、"
                "baseband 录音与解码",
        "duration": "持续到过境结束或你点「停止接收」；期间一直占用 SDR/云台",
        "undo": "可撤回：再执行一次 on=false 或点「停止接收」即收尾；"
                "已录文件会保留",
    },
    "sky_track_satellite": {
        "what": "对目标卫星开始闭环跟踪，频率随多普勒修正",
        "duration": "持续到过境结束或你点停止；期间反复调谐并占用接收链",
        "undo": "可撤回：再执行一次 on=false 即停止跟踪",
    },
    "sky_gimbal_follow": {
        "what": "让云台/旋转器按方位仰角持续跟随目标卫星",
        "duration": "持续到过境结束、目标丢失或你点停止；期间云台一直运动",
        "undo": "可撤回：再执行一次 on=false 解锁云台；已发生的机械运动"
                "不能倒回",
    },
    "gimbal_point": {
        "what": "驱动天线/云台指向指定方位与仰角",
        "duration": "单次指向，通常数秒内完成；不会持续跟踪",
        "undo": "可撤回：可再指向安全位置或执行 gimbal_stop；已发生的"
                "机械转动不能倒回",
    },
    "gimbal_track_satellite": {
        "what": "驱动云台持续跟踪卫星",
        "duration": "持续到停止或目标过境结束；期间云台长时间运动",
        "undo": "可撤回：执行 gimbal_stop 或关闭跟踪；已发生的机械转动"
                "不能倒回",
    },
    "gimbal_move": {
        "what": "驱动云台/旋转器物理转动",
        "duration": "单次运动，到目标位置后结束",
        "undo": "可撤回：可再发反向运动或 gimbal_stop；已发生的转动不能倒回",
    },
    "gimbal_stop": {
        "what": "立即停止云台/旋转器运动",
        "duration": "立即生效，单次动作",
        "undo": "安全收尾动作，无需撤回",
    },
    "tc_uplink_transmit": {
        "what": "经卫星上行链路发射 TC 指令",
        "duration": "单次发射，射频发出后立即结束",
        "undo": "不可撤回：射频已发出后无法收回",
    },
    "radio_ptt": {
        "what": "切换电台发射状态（PTT）",
        "duration": "保持到你再次关闭 PTT 为止",
        "undo": "可停止：再次关闭 PTT；但已经发出的射频不能收回",
    },
    "sdr_transmit_cw": {
        "what": "SDR 发射连续波",
        "duration": "单次发射，按工具参数时长结束",
        "undo": "不可撤回：射频已发出后无法收回",
    },
    "sdr_transmit_iq": {
        "what": "SDR 发射任意 IQ 波形",
        "duration": "单次发射，按波形时长结束",
        "undo": "不可撤回：射频已发出后无法收回",
    },
    "sdr_record_start": {
        "what": "开始录制 IQ/baseband",
        "duration": "持续到你停止录制或磁盘/时长上限；会写大文件",
        "undo": "可撤回：停止录制即可；已写文件保留，可手动删除",
    },
    "baseband_save": {
        "what": "把大段 IQ 保存到磁盘",
        "duration": "单次写盘，按数据量耗时",
        "undo": "可撤回：删除输出文件；同名文件可能已被覆盖",
    },
    "satdump_live": {
        "what": "启动 SatDump 实时接收",
        "duration": "持续到停止；期间长时间占用 SDR 并落盘",
        "undo": "可撤回：停止 SatDump 任务；已产生的文件保留",
    },
}


def _first_str(args: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return ""


def _target_text(tool_name: str, args: Dict[str, Any]) -> str:
    """从真实参数提取「哪台设备/哪个目标」；拿不到就明说未指定。"""
    sat = _first_str(args, "satellite_name", "satellite", "sat_name", "target")
    if sat:
        return f"目标卫星：{sat}"
    device = _first_str(args, "device", "device_id", "serial", "driver",
                        "backend", "device_string")
    if device:
        return f"设备：{device}"
    az, el = args.get("azimuth"), args.get("elevation")
    if az is None:
        az, el = args.get("az_deg"), args.get("alt_deg")
    if az is not None or el is not None:
        az_txt = "?" if az is None else str(az)
        el_txt = "?" if el is None else str(el)
        return f"指向：方位 {az_txt}° / 仰角 {el_txt}°"
    freq = args.get("frequency_hz") or args.get("freq_hz")
    if freq is not None:
        try:
            return f"频率：{float(freq) / 1e6:.3f} MHz"
        except (TypeError, ValueError):
            return f"频率：{freq}"
    path = _first_str(args, "path", "output_path", "file_path", "dir")
    if path:
        return f"输出位置：{path}"
    return "对象：当前会话设备/当前选中目标（本次参数未显式指定）"


def describe_confirmation(tool_name: str, args: Optional[Dict[str, Any]],
                          grade: Optional[str] = None) -> Dict[str, Any]:
    """把一次待确认的写动作翻译成用户能判断的说明。

    返回的 ``duration`` / ``undo`` 永远非空；宁可写「单次动作、不可撤回」，
    也不留空让用户自己猜。
    """
    name = str(tool_name or "")
    clean = dict(args or {})
    grade = grade or write_tool_grade(name)
    ui = _TOOL_UI.get(name, {})
    what = ui.get("what") or f"执行工具「{name}」：{write_tool_grade_reason(name)}"
    duration = ui.get("duration") or "单次动作，执行完即结束"
    undo = ui.get("undo") or (
        "不可撤回：这是硬门动作，执行后无法撤销"
        if grade == WRITE_TOOL_GRADE_HARD_GATE else
        "可恢复：执行后可按工具说明停止或改回；已产生的副作用不保证能完全撤销"
    )
    return {
        "tool": name,
        "args": clean,
        "grade": grade,
        "grade_label": _GRADE_LABEL.get(grade, grade),
        "what": what,
        "target": _target_text(name, clean),
        "duration": duration,
        "undo": undo,
        "timeout_s": CONFIRM_TIMEOUT_S,
        "action_digest": action_digest(name, clean),
    }


def _payload_dict(result: Any) -> Dict[str, Any]:
    if result is None:
        return {}
    if hasattr(result, "to_dict"):
        try:
            result = result.to_dict()
        except Exception:  # noqa: BLE001 —— 投影失败按空结果，不伪造内容
            return {}
    return dict(result) if isinstance(result, dict) else {}


def is_gated_result(result: Any) -> bool:
    """工具结果是否由写工具门拦下（``data.gated``）。"""
    payload = _payload_dict(result)
    data = payload.get("data")
    return bool(payload.get("gated")) or bool(
        isinstance(data, dict) and data.get("gated"))


def pending_confirmations(tool_calls: List[Dict[str, Any]],
                          tool_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从模型一轮的调用/结果里挑出被门拦下的动作。

    * 只读结果里的 ``data.gated``，不改门判定；
    * 参数优先用结果回填的 ``args``（门已剔除 token），缺失时解析
      tool_call 的 arguments；
    * 同一动作在同一轮里重复出现只保留一条。
    """
    out: List[Dict[str, Any]] = []
    seen = set()
    for i, tc in enumerate(tool_calls or []):
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name", "") or "")
        if not name:
            continue
        result = tool_results[i] if i < len(tool_results or []) else None
        if not is_gated_result(result):
            continue
        payload = _payload_dict(result)
        args = payload.get("args")
        if not isinstance(args, dict):
            raw = tc.get("arguments")
            if isinstance(raw, dict):
                args = dict(raw)
            elif isinstance(raw, str) and raw.strip():
                import json
                try:
                    parsed = json.loads(raw)
                    args = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    args = {}
            else:
                args = {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        grade = str(data.get("grade") or write_tool_grade(name))
        info = describe_confirmation(name, args, grade=grade)
        key = info["action_digest"]
        if key in seen:
            continue
        seen.add(key)
        out.append(info)
    return out


@dataclass
class ConfirmationRecord:
    """一张确认条的全部状态（UI 只读这个对象渲染）。"""

    request_id: str
    tool: str
    args: Dict[str, Any]
    grade: str
    what: str
    target: str
    duration: str
    undo: str
    action_digest: str
    timeout_s: float
    created_at: float
    deadline: float
    status: str = STATUS_PENDING
    token: str = ""
    action_id: str = ""
    message: str = ""
    result: Dict[str, Any] = field(default_factory=dict)

    def status_text(self) -> str:
        if self.status == STATUS_PENDING:
            return (f"等待确认：允许执行 / 拒绝；{self.timeout_s:.0f} 秒内"
                    "未选择将自动失效（不会执行）")
        if self.status == STATUS_ALLOWED:
            return "已授权，正在执行…"
        if self.status == STATUS_ACCEPTED:
            return "已受理·未完成 —— 执行结果会更新在这张确认条上"
        if self.status == STATUS_COMPLETED:
            return "已完成"
        if self.status == STATUS_FAILED:
            return f"失败：{self.message}" if self.message else "失败（未给出原因）"
        if self.status == STATUS_REJECTED:
            return "已拒绝·未执行。可以重新发起。"
        if self.status == STATUS_EXPIRED:
            return "已超时·未执行。可以重新发起。"
        return self.status


def _reason_of(payload: Dict[str, Any]) -> str:
    for key in ("reason", "error", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class ConfirmController:
    """模型链路确认条状态机（不做放行，只驱动既有 token 门）。

    Parameters
    ----------
    issue_token
        桌面确认面回调，签名 ``(tool, args) -> token``。实现必须转调
        ``tx_guard.issue_confirmation``；本类不生成任何凭据。
    execute
        执行回调，签名 ``(record) -> None``。由桌面在后台线程调用
        ``ToolRegistry.call_from_model``（带 ``record.token``），完成后回调
        :meth:`record_result`。
    on_update
        每次状态变化回调（UI 渲染用）。
    on_message
        需要写进对话的说明（拒绝/超时/签发失败等）。
    """

    def __init__(self, *, issue_token: Callable[[str, Dict[str, Any]], str],
                 execute: Callable[[ConfirmationRecord], None],
                 on_update: Optional[Callable[[ConfirmationRecord], None]] = None,
                 on_message: Optional[Callable[[str], None]] = None,
                 timeout_s: float = CONFIRM_TIMEOUT_S,
                 now: Callable[[], float] = time.monotonic) -> None:
        self._issue_token = issue_token
        self._execute = execute
        self._on_update = on_update
        self._on_message = on_message
        self._timeout_s = float(timeout_s)
        self._now = now
        self._seq = 0
        self._records: Dict[str, ConfirmationRecord] = {}
        self._order: List[str] = []
        self._by_action: Dict[str, str] = {}

    # ------------------------------------------------------------------
    def _emit_update(self, record: ConfirmationRecord) -> None:
        if self._on_update is not None:
            try:
                self._on_update(record)
            except Exception:  # noqa: BLE001 —— 单张卡渲染失败不影响其它确认
                pass

    def _emit_message(self, text: str) -> None:
        if self._on_message is not None:
            try:
                self._on_message(text)
            except Exception:  # noqa: BLE001
                pass

    def _new_record(self, info: Dict[str, Any]) -> ConfirmationRecord:
        self._seq += 1
        now = self._now()
        record = ConfirmationRecord(
            request_id=f"confirm-{self._seq}",
            tool=info["tool"],
            args=dict(info.get("args") or {}),
            grade=info["grade"],
            what=info["what"],
            target=info["target"],
            duration=info["duration"],
            undo=info["undo"],
            action_digest=info["action_digest"],
            timeout_s=self._timeout_s,
            created_at=now,
            deadline=now + self._timeout_s,
        )
        self._records[record.request_id] = record
        self._order.append(record.request_id)
        return record

    def ingest(self, tool_calls: List[Dict[str, Any]],
               tool_results: List[Dict[str, Any]]) -> List[ConfirmationRecord]:
        """登记本轮被门拦下的动作；同动作仍在等待/执行时不重复建卡。"""
        created: List[ConfirmationRecord] = []
        for info in pending_confirmations(tool_calls, tool_results):
            digest = info["action_digest"]
            existing_id = self._by_action.get(digest)
            existing = self._records.get(existing_id or "")
            if existing is not None and existing.status in (
                    STATUS_PENDING, STATUS_ALLOWED, STATUS_ACCEPTED):
                continue
            record = self._new_record(info)
            self._by_action[digest] = record.request_id
            created.append(record)
            self._emit_update(record)
        return created

    # ------------------------------------------------------------------
    def get(self, request_id: str) -> Optional[ConfirmationRecord]:
        return self._records.get(str(request_id))

    def records(self) -> List[ConfirmationRecord]:
        return [self._records[rid] for rid in self._order
                if rid in self._records]

    def pending(self) -> List[ConfirmationRecord]:
        return [r for r in self.records() if r.status == STATUS_PENDING]

    def allow(self, request_id: str) -> Optional[ConfirmationRecord]:
        """用户点「允许执行」：签一次性 token，然后交给执行回调。"""
        record = self._records.get(str(request_id))
        if record is None or record.status != STATUS_PENDING:
            return record
        try:
            token = self._issue_token(record.tool, dict(record.args))
        except Exception as exc:  # noqa: BLE001 —— 签发失败必须不执行
            record.status = STATUS_FAILED
            record.message = (f"确认授权签发失败，本次未执行（"
                              f"{type(exc).__name__}: {exc}）；可以重新发起")
            self._emit_update(record)
            self._emit_message(record.message)
            return record
        if not str(token or "").strip():
            record.status = STATUS_FAILED
            record.message = "确认授权签发为空，本次未执行；可以重新发起"
            self._emit_update(record)
            self._emit_message(record.message)
            return record
        record.token = str(token)
        record.status = STATUS_ALLOWED
        self._emit_update(record)
        try:
            self._execute(record)
        except Exception as exc:  # noqa: BLE001 —— 执行器起不来也算失败
            self._apply_result(record, {
                "success": False,
                "error": f"{type(exc).__name__}: {exc}",
                "content": f"确认后执行失败：{type(exc).__name__}: {exc}",
            })
        return record

    def reject(self, request_id: str) -> Optional[ConfirmationRecord]:
        record = self._records.get(str(request_id))
        if record is None or record.status != STATUS_PENDING:
            return record
        record.status = STATUS_REJECTED
        self._emit_update(record)
        self._emit_message(
            f"已拒绝「{record.tool}」：未执行，也没有向设备下发任何指令。"
            "可以重新发起。")
        return record

    def expire_due(self) -> List[ConfirmationRecord]:
        """把超过有效期的待确认条目置为 expired（不签发 token）。"""
        expired: List[ConfirmationRecord] = []
        now = self._now()
        for record in self.pending():
            if now >= record.deadline:
                record.status = STATUS_EXPIRED
                expired.append(record)
                self._emit_update(record)
                self._emit_message(
                    f"「{record.tool}」确认超时：没有执行，也没有向设备下发"
                    "任何指令。可以重新发起。")
        return expired

    # ------------------------------------------------------------------
    def _apply_result(self, record: ConfirmationRecord,
                      result: Any) -> ConfirmationRecord:
        payload = _payload_dict(result)
        record.result = payload
        ok = tool_success(payload)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        status = str(data.get("status", "") or "").upper()
        if ok and status == "ACCEPTED":
            record.status = STATUS_ACCEPTED
            record.action_id = str(data.get("action_id", "") or "")
        elif ok:
            record.status = STATUS_COMPLETED
        elif (str(payload.get("error", "")) in _RETRYABLE_GATE_CODES
              or str(data.get("reason", "")) in _RETRYABLE_GATE_CODES
              or bool(data.get("gated"))):
            # token 被消费/失配/再次被门拦下：不假装执行过，回到可确认状态。
            record.status = STATUS_PENDING
            record.token = ""
            record.deadline = self._now() + self._timeout_s
            record.message = _reason_of(payload) or "确认授权已失效，请重新确认"
        else:
            record.status = STATUS_FAILED
            record.message = _reason_of(payload) or "执行器未给出原因"
        self._emit_update(record)
        if record.status == STATUS_PENDING:
            self._emit_message(
                f"「{record.tool}」本次未执行：{record.message}。"
                "确认条已恢复为可确认，可以重新点「允许执行」。")
        elif record.status == STATUS_FAILED:
            self._emit_message(
                f"「{record.tool}」执行失败：{record.message}。"
                "可以按原因修正后重新发起。")
        return record

    def record_result(self, request_id: str, result: Any) -> Optional[ConfirmationRecord]:
        record = self._records.get(str(request_id))
        if record is None:
            return None
        return self._apply_result(record, result)

    def record_action_result(self, action_id: str, result: Any) -> Optional[ConfirmationRecord]:
        """天空总线排水结果按 ``action_id`` 回填到对应的确认条。"""
        aid = str(action_id or "")
        if not aid:
            return None
        for record in self.records():
            if record.action_id and record.action_id == aid:
                payload = _payload_dict(result)
                record.result = payload
                ok = bool(payload.get("ok")) if "ok" in payload else bool(
                    tool_success(payload))
                record.status = STATUS_COMPLETED if ok else STATUS_FAILED
                if not ok:
                    record.message = _reason_of(payload) or "执行器未给出原因"
                self._emit_update(record)
                return record
        return None
