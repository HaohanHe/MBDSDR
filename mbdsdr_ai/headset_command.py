# SPDX-License-Identifier: MIT
"""Authenticated desktop-to-headset command queue.

Wire contract (all timestamps are Unix seconds)::

    POST /command
    Authorization: Bearer <desktop-operator-token>
    {"schema": "mbdsdr.headset-command/1", "command_id": "...",
     "action": "headset.point_target", "arguments": {"target_id": "..."},
     "issued_at": 1760000000.0}

    GET /command/next?session_id=<paired-headset-device-id>
    Authorization: Bearer <paired-headset-token>

    POST /command/ack
    Authorization: Bearer <paired-headset-token>
    {"command_id": "...", "status": "accepted|succeeded|failed",
     "result": {}, "error": null}

``session_id`` is the paired headset's ``device.id``.  Commands are consumed by
one headset at a time.  A dispatch claim expires after ``dispatch_timeout_s`` so
a disconnected headset cannot strand a command; the next poll may redeliver it.
Delivery is therefore at-least-once within the command TTL, never exactly-once.

Durability boundary: records, idempotency tombstones, claims, and audit events
are process memory only.  A gateway restart loses them.  In particular, a client
must not replay an old ``command_id`` after restart expecting server-side
deduplication; crash-safe exactly-once execution requires a persistent command
ledger and is intentionally not claimed here.  Retention is bounded by
``max_pending``, ``max_known``, and ``max_audit``.

Audit events contain only timestamps, command/action identifiers, and lifecycle
status.  Tokens, arguments, results, and raw headset error text are never
recorded.
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "COMMAND_SCHEMA",
    "COMMAND_NEXT_SCHEMA",
    "COMMAND_ACTIONS",
    "COMMAND_ARGUMENT_SCHEMAS",
    "DEFAULT_COMMAND_TTL_S",
    "MAX_COMMAND_FUTURE_SKEW_S",
    "DEFAULT_DISPATCH_TIMEOUT_S",
    "HeadsetCommandRegistry",
    "CommandValidationError",
]

COMMAND_SCHEMA = "mbdsdr.headset-command/1"
COMMAND_NEXT_SCHEMA = "mbdsdr.headset-command-next/1"
DEFAULT_COMMAND_TTL_S = 30.0
MAX_COMMAND_FUTURE_SKEW_S = 5.0
DEFAULT_DISPATCH_TIMEOUT_S = 10.0
MAX_COMMAND_BYTES = 16 * 1024
MAX_ID_LEN = 128
MAX_KNOWN_COMMANDS = 4096
MAX_AUDIT_EVENTS = 1024

COMMAND_ARGUMENT_SCHEMAS: Dict[str, Tuple[frozenset[str], frozenset[str]]] = {
    "headset.point_target": (frozenset({"target_id"}), frozenset({"target_id"})),
    "headset.select_site": (frozenset({"site_id"}), frozenset({"site_id"})),
    "headset.start_pass": (frozenset({"pass_id"}), frozenset({"pass_id"})),
    "headset.open_workbench": (frozenset(), frozenset()),
}
COMMAND_ACTIONS = tuple(COMMAND_ARGUMENT_SCHEMAS)
_ACK_STATES = frozenset({"accepted", "succeeded", "failed"})
_TERMINAL_STATES = frozenset({"succeeded", "failed", "expired"})


class CommandValidationError(ValueError):
    """The command or acknowledgement does not match the fixed contract."""


def _identifier(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CommandValidationError(f"{field_name} must be a non-empty string")
    text = value.strip()
    if len(text) > MAX_ID_LEN or any(ord(ch) < 32 for ch in text):
        raise CommandValidationError(
            f"{field_name} must be <= {MAX_ID_LEN} characters and contain no control characters")
    return text


def _finite_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandValidationError(f"{field_name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise CommandValidationError(f"{field_name} must be a finite number")
    return number


def _validate_json_value(value: Any, field_name: str) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CommandValidationError(f"{field_name} must not contain NaN/Inf")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_value(item, field_name)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CommandValidationError(f"{field_name} object keys must be strings")
            _validate_json_value(item, field_name)
        return
    raise CommandValidationError(f"{field_name} must be JSON-serializable")


def _validate_arguments(action: str, value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise CommandValidationError("arguments must be a JSON object")
    _validate_json_value(value, "arguments")
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CommandValidationError("arguments must be JSON-serializable") from exc
    if len(encoded) > MAX_COMMAND_BYTES:
        raise CommandValidationError(f"arguments exceed {MAX_COMMAND_BYTES} bytes")
    allowed, required = COMMAND_ARGUMENT_SCHEMAS[action]
    keys = set(value)
    if keys - allowed:
        raise CommandValidationError(
            f"arguments for {action} must only contain {sorted(allowed)}")
    if required - keys:
        raise CommandValidationError(
            f"arguments for {action} require {sorted(required)}")
    out = dict(value)
    for key in required:
        out[key] = _identifier(out[key], f"arguments.{key}")
    return out


def validate_command(payload: Any, now: float, *,
                     ttl_s: float = DEFAULT_COMMAND_TTL_S,
                     max_future_skew_s: float = MAX_COMMAND_FUTURE_SKEW_S
                     ) -> Dict[str, Any]:
    """Validate and normalize the exact ``mbdsdr.headset-command/1`` envelope."""
    if not isinstance(payload, dict):
        raise CommandValidationError("command must be a JSON object")
    required = {"schema", "command_id", "action", "arguments", "issued_at"}
    if set(payload) != required:
        raise CommandValidationError(
            f"command fields must be exactly {sorted(required)}")
    if payload.get("schema") != COMMAND_SCHEMA:
        raise CommandValidationError(f"schema must be {COMMAND_SCHEMA}")
    command_id = _identifier(payload.get("command_id"), "command_id")
    action = payload.get("action")
    if not isinstance(action, str) or action not in COMMAND_ARGUMENT_SCHEMAS:
        raise CommandValidationError(
            f"action must be one of {list(COMMAND_ACTIONS)}")
    arguments = _validate_arguments(action, payload.get("arguments"))
    issued_at = _finite_number(payload.get("issued_at"), "issued_at")
    if issued_at <= 0:
        raise CommandValidationError("issued_at must be positive Unix seconds")
    age = now - issued_at
    if age < -max_future_skew_s:
        raise CommandValidationError(
            f"issued_at is more than {max_future_skew_s:g}s in the future")
    if age > ttl_s:
        raise CommandValidationError("command has expired")
    return {
        "schema": COMMAND_SCHEMA,
        "command_id": command_id,
        "action": action,
        "arguments": arguments,
        "issued_at": issued_at,
        "expires_at": issued_at + ttl_s,
    }


def validate_ack(payload: Any) -> Dict[str, Any]:
    """Validate the exact acknowledgement envelope without retaining payloads."""
    if not isinstance(payload, dict):
        raise CommandValidationError("ack must be a JSON object")
    if set(payload) != {"command_id", "status", "result", "error"}:
        raise CommandValidationError(
            "ack fields must be exactly ['command_id', 'error', 'result', 'status']")
    command_id = _identifier(payload.get("command_id"), "command_id")
    status = payload.get("status")
    if not isinstance(status, str) or status not in _ACK_STATES:
        raise CommandValidationError("status must be accepted/succeeded/failed")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise CommandValidationError("result must be a JSON object")
    _validate_json_value(result, "result")
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CommandValidationError("result must be JSON-serializable") from exc
    if len(encoded) > MAX_COMMAND_BYTES:
        raise CommandValidationError(f"result exceeds {MAX_COMMAND_BYTES} bytes")
    error = payload.get("error")
    if status == "failed":
        if not isinstance(error, str) or not error.strip():
            raise CommandValidationError("failed ack requires a non-empty error string")
        if len(error) > 512:
            raise CommandValidationError("error must be <= 512 characters")
    elif error is not None:
        raise CommandValidationError("error must be null unless status is failed")
    return {"command_id": command_id, "status": status}


@dataclass
class _Record:
    command: Dict[str, Any]
    state: str = "queued"
    claimed_by: Optional[str] = None
    claimed_at: Optional[float] = None
    attempts: int = 0
    acked_at: Optional[float] = None


class HeadsetCommandRegistry:
    """Thread-safe, bounded, in-memory command state machine."""

    def __init__(self, *, now: Callable[[], float] = time.time,
                 ttl_s: float = DEFAULT_COMMAND_TTL_S,
                 max_future_skew_s: float = MAX_COMMAND_FUTURE_SKEW_S,
                 dispatch_timeout_s: float = DEFAULT_DISPATCH_TIMEOUT_S,
                 max_pending: int = 256,
                 max_known: int = MAX_KNOWN_COMMANDS,
                 max_audit: int = MAX_AUDIT_EVENTS):
        self._now = now
        self._ttl_s = float(ttl_s)
        self._max_future_skew_s = float(max_future_skew_s)
        self._dispatch_timeout_s = float(dispatch_timeout_s)
        self._max_pending = max(1, int(max_pending))
        self._max_known = max(1, int(max_known))
        self._max_audit = max(1, int(max_audit))
        if self._ttl_s <= 0 or self._dispatch_timeout_s <= 0:
            raise ValueError("TTL and dispatch timeout must be positive")
        self._cond = threading.Condition()
        self._records: "OrderedDict[str, _Record]" = OrderedDict()
        self._audit: List[Dict[str, Any]] = []

    def submit(self, payload: Any) -> Tuple[int, Dict[str, Any]]:
        """Return ``(http_status, response)``; duplicate IDs are always rejected."""
        with self._cond:
            now = float(self._now())
            self._expire_locked(now)
            if isinstance(payload, dict) and isinstance(payload.get("command_id"), str):
                candidate = payload["command_id"].strip()
                existing = self._records.get(candidate)
                if existing is not None:
                    if existing.state == "expired":
                        return 410, {
                            "ok": False, "error": "command_expired",
                            "reason": "command_id already expired; use a new command_id",
                        }
                    return 409, {
                        "ok": False, "error": "duplicate_command",
                        "reason": "command_id was already accepted; use a new command_id",
                    }
            try:
                command = validate_command(
                    payload, now, ttl_s=self._ttl_s,
                    max_future_skew_s=self._max_future_skew_s)
            except CommandValidationError as exc:
                if str(exc) == "command has expired" and isinstance(payload, dict):
                    command_id = payload.get("command_id")
                    if isinstance(command_id, str) and command_id.strip():
                        command_id = command_id.strip()
                        if command_id not in self._records:
                            self._remember_locked(command_id, _Record({
                                "schema": COMMAND_SCHEMA,
                                "command_id": command_id,
                                "action": payload.get("action"),
                                "arguments": {},
                                "issued_at": payload.get("issued_at"),
                                "expires_at": 0.0,
                            }, state="expired"))
                            self._audit_locked(now, "expired", command_id,
                                               payload.get("action"))
                    return 410, {
                        "ok": False, "error": "command_expired",
                        "reason": "command TTL elapsed before acceptance",
                    }
                return 400, {"ok": False, "error": "bad_command", "reason": str(exc)}
            command_id = command["command_id"]
            if now >= command["expires_at"]:
                self._remember_locked(command_id, _Record(command, state="expired"))
                self._audit_locked(now, "expired", command_id, command["action"])
                return 410, {
                    "ok": False, "error": "command_expired",
                    "reason": "command TTL elapsed before acceptance",
                }
            pending = sum(not self._is_terminal(record)
                          for record in self._records.values())
            if pending >= self._max_pending:
                return 503, {
                    "ok": False, "error": "command_backlog_full",
                    "reason": f"pending command limit {self._max_pending} reached",
                }
            self._remember_locked(command_id, _Record(command))
            self._audit_locked(now, "queued", command_id, command["action"])
            self._cond.notify_all()
            return 201, {
                "ok": True,
                "command": self._public(command),
                "recovery": "process_memory_only",
            }

    def next(self, session_id: Any) -> Tuple[int, Dict[str, Any]]:
        """Claim the oldest visible command, redelivering stale disconnect claims."""
        session_id = _identifier(session_id, "session_id")
        with self._cond:
            now = float(self._now())
            self._expire_locked(now)
            for record in self._records.values():
                if self._is_terminal(record):
                    continue
                if record.state == "dispatched":
                    if (record.claimed_at is not None
                            and now - record.claimed_at < self._dispatch_timeout_s):
                        if record.claimed_by == session_id:
                            return 200, {
                                "schema": COMMAND_NEXT_SCHEMA,
                                "command": self._public(record.command, record.attempts),
                            }
                        continue
                    record.state = "queued"
                    record.claimed_by = None
                    record.claimed_at = None
                    self._audit_locked(now, "redeliver", record.command["command_id"],
                                       record.command["action"])
                if record.state != "queued":
                    continue
                record.state = "dispatched"
                record.claimed_by = session_id
                record.claimed_at = now
                record.attempts += 1
                self._audit_locked(now, "dispatched", record.command["command_id"],
                                   record.command["action"])
                return 200, {
                    "schema": COMMAND_NEXT_SCHEMA,
                    "command": self._public(record.command, record.attempts),
                }
            return 200, {"schema": COMMAND_NEXT_SCHEMA, "command": None}

    def ack(self, session_id: Any, payload: Any) -> Tuple[int, Dict[str, Any]]:
        """Apply the ack state machine; raw result/error are validated then discarded."""
        session_id = _identifier(session_id, "session_id")
        try:
            ack = validate_ack(payload)
        except CommandValidationError as exc:
            return 400, {"ok": False, "error": "bad_ack", "reason": str(exc)}
        with self._cond:
            now = float(self._now())
            self._expire_locked(now)
            record = self._records.get(ack["command_id"])
            if record is None:
                return 404, {
                    "ok": False, "error": "command_not_found",
                    "reason": "unknown command_id",
                }
            if record.state == "expired":
                return 410, {
                    "ok": False, "error": "command_expired",
                    "reason": "command expired before acknowledgement",
                }
            if record.state == "queued" or record.claimed_by != session_id:
                return 409, {
                    "ok": False, "error": "command_not_dispatched",
                    "reason": "only the headset holding the active dispatch claim may ack",
                }
            if record.state in _TERMINAL_STATES:
                if record.state == ack["status"]:
                    return 200, {
                        "ok": True, "duplicate_ack": True,
                        "command_id": record.command["command_id"], "status": record.state,
                    }
                return 409, {
                    "ok": False, "error": "invalid_ack_transition",
                    "reason": f"command is already {record.state}",
                }
            if record.state == "accepted" and ack["status"] == "accepted":
                return 200, {
                    "ok": True, "duplicate_ack": True,
                    "command_id": record.command["command_id"], "status": record.state,
                }
            record.state = ack["status"]
            record.acked_at = now
            self._audit_locked(now, ack["status"], record.command["command_id"],
                               record.command["action"])
            self._cond.notify_all()
            return 200, {
                "ok": True, "duplicate_ack": False,
                "command_id": record.command["command_id"], "status": record.state,
            }

    def status(self, command_id: str) -> Tuple[int, Dict[str, Any]]:
        command_id = _identifier(command_id, "command_id")
        with self._cond:
            now = float(self._now())
            self._expire_locked(now)
            record = self._records.get(command_id)
            if record is None:
                return 404, {"ok": False, "error": "command_not_found"}
            return 200, {
                "ok": True,
                "command_id": command_id,
                "action": record.command.get("action"),
                "status": record.state,
                "attempts": record.attempts,
                "expires_at": record.command.get("expires_at"),
            }

    def audit(self) -> List[Dict[str, Any]]:
        with self._cond:
            return [dict(event) for event in self._audit]

    @staticmethod
    def _is_terminal(record: _Record) -> bool:
        return record.state in _TERMINAL_STATES

    @staticmethod
    def _public(command: Dict[str, Any], attempts: int = 0) -> Dict[str, Any]:
        return {**dict(command), "attempts": attempts}

    def _remember_locked(self, command_id: str, record: _Record) -> None:
        self._records[command_id] = record
        self._records.move_to_end(command_id)
        while len(self._records) > self._max_known:
            self._records.popitem(last=False)

    def _audit_locked(self, now: float, event: str, command_id: str,
                      action: Any) -> None:
        self._audit.append({
            "at": now,
            "event": event,
            "command_id": command_id,
            "action": action if isinstance(action, str) else None,
        })
        if len(self._audit) > self._max_audit:
            del self._audit[:len(self._audit) - self._max_audit]

    def _expire_locked(self, now: float) -> None:
        for record in self._records.values():
            if self._is_terminal(record):
                continue
            if now >= float(record.command.get("expires_at", 0.0)):
                record.state = "expired"
                record.claimed_by = None
                record.claimed_at = None
                self._audit_locked(now, "expired", record.command["command_id"],
                                   record.command.get("action"))
        self._cond.notify_all()
