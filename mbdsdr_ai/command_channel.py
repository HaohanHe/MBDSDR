# SPDX-License-Identifier: MIT
"""下行展示命令通道：电脑/agent → 头显，带 TTL、限频、失败回执与长轮询。

和 `/status` 的关系
===================
`/status` 是头显对桌面**状态快照**的只读轮询，已经存在且保持原样。
本模块是另一条单向通道：桌面 agent 把「展示原语」推进来，头显用
`/commands/next` 长轮询取走、`/commands/ack` 回执。两者不共用队列、
不互相嵌套，也不把命令塞进 `/status` 回执——避免再造一套与状态轮询
冲突的隐式轮询。

交付语义（有意保守）
====================
* **去重**：生产端同一 `cmd_id` 重复提交只入队一次，第二次回 `duplicate=true`。
* **顺序**：服务端按接收顺序分配 `seq`；`next` 永远按 `seq` 升序返回。
* **至少一次**：未回执的命令会被再次返回（带 `attempts`），直到 ack 或 TTL 到期。
* **TTL**：默认 5 s，夹在 100 ms..60 s；到期后不再下发，生产端状态里
  出现 `status=expired` 的失败回执。
* **限频**：生产端令牌桶（默认容量 8、8 个/秒）；超限回 `rate_limited`
  与 `retry_after_ms`，不入队。
* **失败回执**：头显 ack `applied`/`failed`；`failed` 必须带原因。生产端
  可用状态查询看到每条命令的回执与原因。

纯内存、可注入时钟；线程安全，供 `device_gateway.py` 与测试复用。
"""
from __future__ import annotations

import json
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

__all__ = [
    "COMMAND_SCHEMA",
    "COMMAND_WAIT_SCHEMA",
    "COMMAND_ACK_SCHEMA",
    "COMMAND_STATUS_SCHEMA",
    "DISPLAY_PRIMITIVES",
    "DEFAULT_COMMAND_TTL_MS",
    "MAX_COMMAND_TTL_MS",
    "CommandChannel",
    "CommandValidationError",
]

#: 单条下行展示命令信封。
COMMAND_SCHEMA = "mbdsdr.display-command/1"
#: 长轮询空回执（超时也是正常回执，不伪造命令）。
COMMAND_WAIT_SCHEMA = "mbdsdr.command-wait/1"
#: 头显回执。
COMMAND_ACK_SCHEMA = "mbdsdr.command-ack/1"
#: 生产端查询状态（待下发 + 回执）。
COMMAND_STATUS_SCHEMA = "mbdsdr.command-status/1"

#: agent 可编排的展示原语，与头显渲染层一一对应。
DISPLAY_PRIMITIVES = ("scene", "focus", "panel", "label", "arc", "audio", "guide")

DEFAULT_COMMAND_TTL_MS = 5_000
MIN_COMMAND_TTL_MS = 100
MAX_COMMAND_TTL_MS = 60_000
MAX_COMMAND_BYTES = 16 * 1024
MAX_CMD_ID_LEN = 128
MAX_WAIT_MS = 10_000
MAX_LIMIT = 32
DEFAULT_RATE_CAPACITY = 8
DEFAULT_RATE_REFILL_PER_S = 8.0


class CommandValidationError(ValueError):
    """命令信封/原语不合法；消息直接进 400 的 reason。"""


def _finite(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _require_text(value: Any, field_name: str, *, max_len: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CommandValidationError(f"{field_name} 必须是非空字符串")
    text = value.strip()
    if len(text) > max_len:
        raise CommandValidationError(f"{field_name} 长度必须 ≤{max_len}")
    return text


def _require_angle(value: Any, field_name: str, lo: float, hi: float) -> float:
    v = _finite(value)
    if v is None or not (lo <= v <= hi):
        raise CommandValidationError(f"{field_name} 必须在 [{lo:g}, {hi:g}]")
    return v


def _validate_primitive(primitive: str, payload: Any) -> Dict[str, Any]:
    """逐原语最小体检；只拒绝会让头显无法安全渲染的输入。"""
    if not isinstance(payload, dict):
        raise CommandValidationError("payload 必须是 JSON 对象")
    data = dict(payload)
    if primitive == "scene":
        data["scene_id"] = _require_text(data.get("scene_id"), "payload.scene_id")
        objects = data.get("objects")
        if objects is not None and not isinstance(objects, list):
            raise CommandValidationError("payload.objects 必须是数组（或省略）")
    elif primitive == "focus":
        data["target"] = _require_text(data.get("target"), "payload.target")
        dur = data.get("duration_ms")
        if dur is not None:
            v = _finite(dur)
            if v is None or not (0 <= v <= 60_000):
                raise CommandValidationError("payload.duration_ms 必须在 [0, 60000]")
            data["duration_ms"] = v
    elif primitive == "panel":
        data["panel_id"] = _require_text(data.get("panel_id"), "payload.panel_id")
        if data.get("title") is not None:
            data["title"] = _require_text(
                data.get("title"), "payload.title", max_len=128)
    elif primitive == "label":
        data["text"] = _require_text(
            data.get("text"), "payload.text", max_len=256)
    elif primitive == "arc":
        data["az_deg"] = _require_angle(data.get("az_deg"), "payload.az_deg", 0.0, 359.999999)
        data["alt_deg"] = _require_angle(data.get("alt_deg"), "payload.alt_deg", -90.0, 90.0)
        radius = data.get("radius_deg", 5.0)
        data["radius_deg"] = _require_angle(
            radius, "payload.radius_deg", 0.01, 180.0)
    elif primitive == "audio":
        clip = data.get("clip") or data.get("url")
        data["clip"] = _require_text(clip, "payload.clip/url", max_len=512)
        gain = data.get("gain_db")
        if gain is not None:
            v = _finite(gain)
            if v is None or not (-60.0 <= v <= 12.0):
                raise CommandValidationError("payload.gain_db 必须在 [-60, 12]")
            data["gain_db"] = v
    elif primitive == "guide":
        if data.get("text") is None and not (
                data.get("az_deg") is not None and data.get("alt_deg") is not None):
            raise CommandValidationError(
                "payload 至少要有 text，或同时有 az_deg/alt_deg")
        if data.get("text") is not None:
            data["text"] = _require_text(
                data.get("text"), "payload.text", max_len=256)
        if data.get("az_deg") is not None:
            data["az_deg"] = _require_angle(
                data.get("az_deg"), "payload.az_deg", 0.0, 359.999999)
        if data.get("alt_deg") is not None:
            data["alt_deg"] = _require_angle(
                data.get("alt_deg"), "payload.alt_deg", -90.0, 90.0)
    else:  # pragma: no cover - 调用前已检查
        raise CommandValidationError(f"不支持的展示原语 {primitive!r}")
    return data


@dataclass
class _Entry:
    command: Dict[str, Any]
    seq: int
    delivered: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    acks: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    expired: bool = False


class CommandChannel:
    """线程安全的下行命令队列（纯内存，可注入时钟）。"""

    def __init__(self, *, clock: Callable[[], float] = time.time,
                 default_ttl_ms: int = DEFAULT_COMMAND_TTL_MS,
                 rate_capacity: int = DEFAULT_RATE_CAPACITY,
                 rate_refill_per_s: float = DEFAULT_RATE_REFILL_PER_S,
                 max_pending: int = 256,
                 monotonic: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._monotonic = monotonic
        self._default_ttl_ms = int(default_ttl_ms)
        self._rate_capacity = max(1, int(rate_capacity))
        self._rate_refill = max(0.001, float(rate_refill_per_s))
        self._max_pending = max(1, int(max_pending))

        self._cond = threading.Condition()
        self._entries: Dict[str, _Entry] = {}
        self._known_ids: Set[str] = set()
        self._receipts: List[Dict[str, Any]] = []
        self._seq = 0
        self._last_acked_seq: Dict[str, int] = {}
        self._tokens = float(self._rate_capacity)
        self._last_refill = float(self._clock())

    # ------------------------------------------------------------- 生产端
    def submit(self, payload: Any,
               target_device_id: Optional[str] = None) -> Dict[str, Any]:
        """入队一条命令。返回 `ok/accepted/duplicate/command` 或稳定错误。"""
        if not isinstance(payload, dict):
            raise CommandValidationError("命令必须是 JSON 对象")
        primitive = str(payload.get("primitive") or "").strip()
        if primitive not in DISPLAY_PRIMITIVES:
            raise CommandValidationError(
                f"primitive 必须是 {'/'.join(DISPLAY_PRIMITIVES)} 之一，"
                f"收到 {primitive!r}")
        raw_id = payload.get("cmd_id")
        if raw_id is None:
            cmd_id = f"cmd-{secrets.token_hex(6)}"
        else:
            if not isinstance(raw_id, str):
                raise CommandValidationError("cmd_id 必须是字符串（或省略）")
            cmd_id = raw_id.strip()
            if not cmd_id or len(cmd_id) > MAX_CMD_ID_LEN:
                raise CommandValidationError(
                    f"cmd_id 必须非空且 ≤{MAX_CMD_ID_LEN} 字符（或省略）")
        raw_ttl = payload.get("ttl_ms", self._default_ttl_ms)
        ttl = _finite(raw_ttl)
        if ttl is None:
            raise CommandValidationError("ttl_ms 必须是有限毫秒数")
        ttl_ms = int(max(MIN_COMMAND_TTL_MS, min(MAX_COMMAND_TTL_MS, ttl)))
        target = target_device_id if target_device_id is not None else payload.get(
            "target_device_id")
        if target is not None:
            if not isinstance(target, str) or not target.strip():
                raise CommandValidationError("target_device_id 必须是非空字符串（或省略）")
            target = target.strip()
            if len(target) > MAX_CMD_ID_LEN:
                raise CommandValidationError(
                    f"target_device_id 长度必须 ≤{MAX_CMD_ID_LEN}")
        body = _validate_primitive(primitive, payload.get("payload"))
        if len(json.dumps({"payload": body}, ensure_ascii=False).encode(
                "utf-8")) > MAX_COMMAND_BYTES:
            raise CommandValidationError(f"命令负载超过 {MAX_COMMAND_BYTES} 字节")

        with self._cond:
            now = float(self._clock())
            self._expire_locked(now)
            if cmd_id in self._known_ids:
                entry = self._entries.get(cmd_id)
                return {
                    "ok": True,
                    "accepted": False,
                    "duplicate": True,
                    "resolved": entry is None or bool(entry.acks),
                    "command": None if entry is None else self._public_locked(entry),
                    "receipts": self._receipts_locked(cmd_id),
                }
            if len(self._entries) >= self._max_pending:
                return {
                    "ok": False,
                    "error": "command_backlog_full",
                    "reason": f"待下发命令已达上限 {self._max_pending} 条，先让头显回执",
                }
            allowed, retry_after_ms = self._take_token_locked(now)
            if not allowed:
                return {
                    "ok": False,
                    "error": "rate_limited",
                    "reason": "下行命令超过频率上限，未入队",
                    "retry_after_ms": retry_after_ms,
                    "rate": self._rate_state_locked(now),
                }
            self._seq += 1
            command = {
                "schema": COMMAND_SCHEMA,
                "cmd_id": cmd_id,
                "seq": self._seq,
                "primitive": primitive,
                "payload": body,
                "ttl_ms": ttl_ms,
                "issued_unix": now,
                "expires_unix": now + ttl_ms / 1000.0,
                "target_device_id": target,
            }
            entry = _Entry(command=command, seq=self._seq)
            self._entries[cmd_id] = entry
            self._known_ids.add(cmd_id)
            self._cond.notify_all()
            return {
                "ok": True,
                "accepted": True,
                "duplicate": False,
                "command": self._public_locked(entry),
            }

    # ------------------------------------------------------------- 消费端
    def next_commands(self, device_id: str, *, limit: int = MAX_LIMIT) -> List[Dict[str, Any]]:
        """取当前未回执、未过期、可见于该设备的命令（按 seq 升序）。"""
        with self._cond:
            return self._next_locked(device_id, limit)

    def wait_next(self, device_id: str, *, wait_ms: int = 0,
                  limit: int = MAX_LIMIT) -> Dict[str, Any]:
        """长轮询：有命令立即回；无命令最多等 `wait_ms`，超时回空信封。"""
        wait_ms = int(max(0, min(MAX_WAIT_MS, wait_ms)))
        deadline = self._monotonic() + wait_ms / 1000.0
        with self._cond:
            while True:
                now = float(self._clock())
                self._expire_locked(now)
                rows = self._next_locked(device_id, limit)
                if rows or wait_ms <= 0:
                    break
                remaining = deadline - self._monotonic()
                if remaining <= 0.0:
                    break
                self._cond.wait(remaining)
            if not rows:
                rows = []
            return {
                "schema": COMMAND_WAIT_SCHEMA,
                "device_id": str(device_id),
                "now_unix": now,
                "timeout": not rows,
                "commands": rows,
            }

    def ack(self, device_id: str, cmd_id: Any, status: Any,
            reason: Any = None) -> Dict[str, Any]:
        """回执一条命令；失败必须带原因，乱序/重复回执都如实记录。"""
        if not isinstance(cmd_id, str) or not cmd_id.strip():
            raise CommandValidationError("cmd_id 必须是非空字符串")
        cmd_id = cmd_id.strip()
        status = str(status or "").strip()
        if status not in ("applied", "failed", "expired"):
            raise CommandValidationError(
                "status 必须是 applied/failed/expired 之一")
        reason_text = None if reason is None else str(reason).strip()
        if status == "failed" and not reason_text:
            raise CommandValidationError("status=failed 必须带 reason")
        if reason_text is not None and len(reason_text) > 256:
            raise CommandValidationError("reason 长度必须 ≤256")

        with self._cond:
            now = float(self._clock())
            self._expire_locked(now)
            entry = self._entries.get(cmd_id)
            if entry is None:
                for receipt in self._receipts_locked(cmd_id):
                    if receipt.get("device_id") == device_id:
                        dup = dict(receipt)
                        dup["duplicate_ack"] = True
                        return dup
                return {
                    "ok": False, "error": "command_expired" if cmd_id in self._known_ids
                    else "command_not_found",
                    "reason": ("命令已过期，不能再回执" if cmd_id in self._known_ids
                               else "没有这条命令"),
                }
            previous = entry.acks.get(str(device_id))
            if previous is not None:
                dup = dict(previous)
                dup["duplicate_ack"] = True
                return dup
            last = self._last_acked_seq.get(device_id)
            out_of_order = last is not None and entry.seq < last
            if last is None or entry.seq > last:
                self._last_acked_seq[device_id] = entry.seq
            receipt = {
                "schema": COMMAND_ACK_SCHEMA,
                "cmd_id": cmd_id,
                "device_id": str(device_id),
                "seq": entry.seq,
                "status": status,
                "reason": reason_text or "",
                "acked_unix": now,
                "out_of_order": out_of_order,
            }
            entry.acks[str(device_id)] = receipt
            self._receipts.append(receipt)
            # 回执即出队；另一条命令仍在队列里，乱序回执不受影响。
            # 广播命令对其它设备仍需可见，故保留到 TTL。
            if entry.command.get("target_device_id") is not None:
                self._entries.pop(cmd_id, None)
            self._cond.notify_all()
            return dict(receipt)

    # ------------------------------------------------------------- 生产端状态
    def status(self, cmd_id: Optional[str] = None) -> Dict[str, Any]:
        with self._cond:
            now = float(self._clock())
            self._expire_locked(now)
            if cmd_id is None:
                pending = [self._public_locked(e) for e in self._entries.values()
                           if not e.acks]
                receipts = list(self._receipts)
            else:
                entry = self._entries.get(cmd_id)
                pending = ([] if entry is None or entry.acks
                           else [self._public_locked(entry)])
                receipts = self._receipts_locked(cmd_id)
            return {
                "schema": COMMAND_STATUS_SCHEMA,
                "now_unix": now,
                "pending": len(pending),
                "commands": pending,
                "receipts": receipts,
                "rate": self._rate_state_locked(now),
            }

    # ------------------------------------------------------------- 内部
    def _visible_to(self, entry: _Entry, device_id: str) -> bool:
        target = entry.command.get("target_device_id")
        return target is None or target == device_id

    def _public_locked(self, entry: _Entry) -> Dict[str, Any]:
        row = dict(entry.command)
        row["acked_by"] = sorted(entry.acks)
        row["delivered_to"] = sorted(entry.delivered)
        return row

    def _next_locked(self, device_id: str, limit: int) -> List[Dict[str, Any]]:
        limit = int(max(1, min(MAX_LIMIT, limit)))
        rows: List[Dict[str, Any]] = []
        for entry in self._entries.values():
            if not self._visible_to(entry, device_id):
                continue
            if device_id in entry.acks:
                continue
            delivery = entry.delivered.get(device_id)
            if delivery is None:
                delivery = {"first_delivered_unix": float(self._clock()),
                            "attempts": 0}
                entry.delivered[device_id] = delivery
            delivery["attempts"] = int(delivery.get("attempts", 0)) + 1
            delivery["last_delivered_unix"] = float(self._clock())
            row = dict(entry.command)
            row["attempts"] = delivery["attempts"]
            row["first_delivered_unix"] = delivery["first_delivered_unix"]
            rows.append(row)
            if len(rows) >= limit:
                break
        rows.sort(key=lambda r: int(r.get("seq") or 0))
        return rows

    def _receipts_locked(self, cmd_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._receipts if r.get("cmd_id") == cmd_id]

    def _expire_locked(self, now: float) -> None:
        for cmd_id, entry in list(self._entries.items()):
            if now >= float(entry.command.get("expires_unix", 0.0)):
                entry.expired = True
                self._entries.pop(cmd_id, None)
                if not any(r.get("cmd_id") == cmd_id
                           and r.get("status") == "expired"
                           for r in self._receipts):
                    self._receipts.append({
                        "schema": COMMAND_ACK_SCHEMA,
                        "cmd_id": cmd_id,
                        "device_id": None,
                        "seq": entry.seq,
                        "status": "expired",
                        "reason": f"TTL 到期（{entry.command.get('ttl_ms')} ms）",
                        "acked_unix": now,
                        "out_of_order": False,
                    })
                self._cond.notify_all()

    def _rate_state_locked(self, now: float) -> Dict[str, Any]:
        return {
            "capacity": self._rate_capacity,
            "tokens": round(self._tokens, 3),
            "refill_per_s": self._rate_refill,
            "retry_after_ms": 0 if self._tokens >= 1.0 else int(
                math.ceil((1.0 - self._tokens) / self._rate_refill * 1000.0)),
            "at_unix": now,
        }

    def _take_token_locked(self, now: float):
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(float(self._rate_capacity),
                           self._tokens + elapsed * self._rate_refill)
        self._last_refill = now
        if self._tokens < 1.0:
            retry_after_ms = int(
                math.ceil((1.0 - self._tokens) / self._rate_refill * 1000.0))
            return False, max(1, retry_after_ms)
        self._tokens -= 1.0
        return True, 0
