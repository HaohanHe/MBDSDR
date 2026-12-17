# SPDX-License-Identifier: MIT
"""Agent tools for the authenticated desktop-to-headset command queue."""
from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Callable, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .headset_command import (COMMAND_ACTIONS, COMMAND_SCHEMA,
                              CommandValidationError, HeadsetCommandRegistry)
from .tool_registry import ToolRegistry, ToolResult

HEADSET_DOMAIN = "头显编排"
HEADSET_TOOLS = (
    "headset_send_command",
    "headset_command_status",
    "headset_command_history",
    "headset_latest_pointing",
)


class HeadsetCommandTools:
    def __init__(self, commands: Optional[HeadsetCommandRegistry] = None,
                 gate: Any = None, *, now: Optional[Callable[[], float]] = None,
                 gateway_url: Optional[str] = None,
                 operator_token: Optional[str] = None,
                 http_timeout_s: float = 2.0):
        self.commands = commands or HeadsetCommandRegistry()
        if gate is None:
            from .core.mcp_server import ToolCallGate
            gate = ToolCallGate(source="headset_tools")
        self.gate = gate
        self._now = now or getattr(self.commands, "_now", time.time)
        self.gateway_url = (gateway_url or os.getenv("MBDSDR_DEVICE_GATEWAY_URL", "")).strip().rstrip("/")
        self.operator_token = (operator_token or os.getenv("MBDSDR_HEADSET_OPERATOR_TOKEN", "")).strip()
        self.http_timeout_s = float(http_timeout_s)

    @staticmethod
    def _result(name: str, success: bool, data: Dict[str, Any],
                args: dict) -> ToolResult:
        return ToolResult(
            success=success, tool_name=name, args=args,
            content=json.dumps(data, ensure_ascii=False, default=str), data=data,
            error="" if success else str(data.get("error") or "headset_command_failed"),
            next_step="" if success else "检查头显连接、命令状态与外部确认后重试。",
        )

    def _request(self, method: str, path: str, payload: Optional[dict] = None
                 ) -> Optional[tuple[int, Dict[str, Any]]]:
        # 桌面主窗先构造 Agent、后由「多设备网关」对话框启动网关并导出 env，
        # 因此构造时为空时每次请求回退读 env，避免工具永远停在「未配置」。
        base = (self.gateway_url or os.getenv(
            "MBDSDR_DEVICE_GATEWAY_URL", "")).strip().rstrip("/")
        token = (self.operator_token or os.getenv(
            "MBDSDR_HEADSET_OPERATOR_TOKEN", "")).strip()
        if not base:
            return None
        if not token:
            return 503, {"ok": False, "error": "gateway_not_configured",
                         "message": "MBDSDR_HEADSET_OPERATOR_TOKEN is required"}
        body = None if payload is None else json.dumps(
            payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = Request(
            base + path, data=body, method=method,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self.http_timeout_s) as response:
                raw = response.read(64 * 1024)
                status = response.status
        except HTTPError as exc:
            raw = exc.read(64 * 1024)
            status = exc.code
        except (URLError, TimeoutError, OSError):
            return 502, {"ok": False, "error": "gateway_unreachable",
                         "message": "设备网关不可达；请检查地址、网络与网关进程。"}
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return 502, {"ok": False, "error": "bad_gateway_response",
                         "message": "设备网关返回了无法解析的响应。"}
        if not isinstance(data, dict):
            return 502, {"ok": False, "error": "bad_gateway_response",
                         "message": "设备网关响应必须是 JSON 对象。"}
        return status, data

    def submit(self, args: dict) -> tuple[int, Dict[str, Any]]:
        issued_at = args.get("issued_at", self._now())
        payload = {
            "schema": COMMAND_SCHEMA,
            "command_id": args.get("command_id") or f"headset-{uuid.uuid4().hex}",
            "action": args.get("action"),
            "arguments": args.get("arguments", {}),
            "issued_at": issued_at,
        }
        remote = self._request("POST", "/command", payload)
        if remote is not None:
            return remote
        return self.commands.submit(payload)

    def get_status(self, command_id: str) -> tuple[int, Dict[str, Any]]:
        remote = self._request("GET", "/command/status?" + urlencode({"command_id": command_id}))
        if remote is not None:
            return remote
        try:
            return self.commands.status(command_id)
        except CommandValidationError as exc:
            return 400, {"ok": False, "error": "bad_command_id", "reason": str(exc)}

    def get_history(self, limit: int) -> tuple[int, Dict[str, Any]]:
        remote = self._request("GET", "/command/history?" + urlencode({"limit": limit}))
        if remote is not None:
            return remote
        events = self.commands.audit()[-limit:]
        return 200, {"ok": True, "events": events, "count": len(events)}

    def latest_pointing(self) -> tuple[int, Dict[str, Any]]:
        """读取头显最近一次「一指」指向结果；只读，不做本机兜底。"""
        remote = self._request("GET", "/pointing")
        if remote is not None:
            return remote
        return 503, {"ok": False, "error": "gateway_not_configured",
                     "message": "指向回传只存在于设备网关进程内，"
                                "请设置 MBDSDR_DEVICE_GATEWAY_URL"}

    def send(self, args: dict) -> ToolResult:
        name = "headset_send_command"
        args = dict(args or {})
        rejection, _ = self.gate.check(name, args, True, domain=HEADSET_DOMAIN)
        if rejection:
            data = dict(rejection)
            if data.get("gated"):
                data["message"] = data.get("error") or "写操作被拒绝"
                data["error"] = "manual_gate_required"
            data.update({"outcome": "gated", "gated": True})
            return self._result(name, False, data, args)
        status, data = self.submit(args)
        return self._result(name, 200 <= status < 300,
                            {**data, "http_status": status}, args)

    def status(self, args: dict) -> ToolResult:
        name = "headset_command_status"
        args = dict(args or {})
        command_id = args.get("command_id")
        if not isinstance(command_id, str) or not command_id.strip():
            return self._result(name, False, {
                "error": "bad_command_id", "http_status": 400,
                "message": "command_id must be a non-empty string",
            }, args)
        status, data = self.get_status(command_id)
        return self._result(name, status == 200, {**data, "http_status": status}, args)

    def history(self, args: dict) -> ToolResult:
        name = "headset_command_history"
        args = dict(args or {})
        limit = args.get("limit", 50)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            return self._result(name, False, {
                "error": "bad_history_limit", "http_status": 400,
                "message": "limit must be an integer in [1, 200]",
            }, args)
        status, data = self.get_history(limit)
        return self._result(name, status == 200, {**data, "http_status": status}, args)

    def pointing(self, args: dict) -> ToolResult:
        name = "headset_latest_pointing"
        args = dict(args or {})
        status, data = self.latest_pointing()
        return self._result(name, status == 200, {**data, "http_status": status}, args)


def register_headset_tools(registry: ToolRegistry, commands: HeadsetCommandRegistry,
                           gate: Any = None, *, gateway_url: Optional[str] = None,
                           operator_token: Optional[str] = None) -> HeadsetCommandTools:
    tools = HeadsetCommandTools(commands, gate, gateway_url=gateway_url,
                                operator_token=operator_token)
    common = {"confirm_token": {"type": "string",
                                "description": "外部确认通道签发的一次性 token"}}
    registry.register(
        "headset_send_command",
        "向已配对 PICO 头显提交一条命令并返回 command_id；写操作需外部确认。"
        "提交不代表头显已执行，请用 headset_command_status 查询回执。",
        {"type": "object", "properties": {
            "action": {"type": "string", "enum": list(COMMAND_ACTIONS)},
            "arguments": {"type": "object"},
            "command_id": {"type": "string", "description": "省略时生成唯一 ID"},
            "issued_at": {"type": "number", "description": "Unix 秒；省略时取当前时间"},
            **common,
        }, "required": ["action"]},
        tools.send, category=HEADSET_DOMAIN, write=True,
    )
    registry.register(
        "headset_command_status",
        "读取头显命令的队列/派发/回执状态；只读，不包含参数、result 或原始错误。",
        {"type": "object", "properties": {
            "command_id": {"type": "string"},
        }, "required": ["command_id"]},
        tools.status, category=HEADSET_DOMAIN, write=False,
    )
    registry.register(
        "headset_command_history",
        "读取脱敏头显命令生命周期审计；不包含 token、参数、result 或原始错误。",
        {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        }},
        tools.history, category=HEADSET_DOMAIN, write=False,
    )
    registry.register(
        "headset_latest_pointing",
        "读取头显最近一次「一指」指向结果（目标、方位/高度、站址与捕获时刻）；"
        "只读，不代替融合位姿，也不会把过期结果说成当前指向。",
        {"type": "object", "properties": {}},
        tools.pointing, category=HEADSET_DOMAIN, write=False,
    )
    return tools
