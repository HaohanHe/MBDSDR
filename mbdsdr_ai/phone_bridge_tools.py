# SPDX-License-Identifier: MIT
"""Agent tools for the phone bridge (sensor snapshots + camera frames).

The phone uploads raw IMU/pose and still frames to the DeviceGateway.  These
tools are the desktop Agent's read side: they never fabricate a sample when the
gateway is unreachable, and the frame download is a gated write because it
creates a local file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .tool_registry import ToolRegistry, ToolResult

PHONE_BRIDGE_DOMAIN = "观测会话"
PHONE_BRIDGE_TOOLS = (
    "phone_sensor_snapshot",
    "phone_capture_list",
    "phone_capture_fetch",
)
_SAFE_FRAME_ID = re.compile(r"[^A-Za-z0-9._-]")


class PhoneBridgeTools:
    def __init__(self, gate: Any = None, *, gateway_url: Optional[str] = None,
                 operator_token: Optional[str] = None,
                 http_timeout_s: float = 5.0,
                 output_dir: Optional[str] = None,
                 now: Optional[Callable[[], float]] = None):
        if gate is None:
            from .core.mcp_server import ToolCallGate
            gate = ToolCallGate(source="phone_bridge_tools")
        self.gate = gate
        self.gateway_url = (
            gateway_url or os.getenv("MBDSDR_DEVICE_GATEWAY_URL", "")
        ).strip().rstrip("/")
        self.operator_token = (
            operator_token
            or os.getenv("MBDSDR_DEVICE_OPERATOR_TOKEN", "")
            or os.getenv("MBDSDR_HEADSET_OPERATOR_TOKEN", "")
        ).strip()
        self.http_timeout_s = float(http_timeout_s)
        self.output_dir = Path(output_dir or "~/.mbdsdr/captures").expanduser()
        self._now = now or time.time

    # ---------------------------------------------------------------- results
    @staticmethod
    def _result(name: str, success: bool, data: Dict[str, Any],
                args: dict) -> ToolResult:
        return ToolResult(
            success=success, tool_name=name, args=args,
            content=json.dumps(data, ensure_ascii=False, default=str),
            data=data,
            error="" if success else str(data.get("error") or "phone_bridge_failed"),
            next_step="" if success else (
                "检查手机端配对、MBDSDR_DEVICE_GATEWAY_URL 与 operator token 后重试。"),
        )

    def _resolved(self) -> tuple[str, str]:
        """构造后 env 才被网关对话框写入：每次请求动态回退读 env。"""
        base = (self.gateway_url or os.getenv(
            "MBDSDR_DEVICE_GATEWAY_URL", "")).strip().rstrip("/")
        token = (self.operator_token
                 or os.getenv("MBDSDR_DEVICE_OPERATOR_TOKEN", "")
                 or os.getenv("MBDSDR_HEADSET_OPERATOR_TOKEN", "")).strip()
        return base, token

    def _headers(self) -> Optional[Dict[str, str]]:
        _base, token = self._resolved()
        if not token:
            return None
        return {"Authorization": f"Bearer {token}",
                "Accept": "application/json"}

    # ---------------------------------------------------------------- transport
    def _get_json(self, path: str) -> Optional[tuple[int, Dict[str, Any]]]:
        base, token = self._resolved()
        if not base or not token:
            return None
        request = Request(base + path, method="GET",
                          headers={"Authorization": f"Bearer {token}",
                                   "Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.http_timeout_s) as response:
                raw = response.read(1024 * 1024)
                status = response.status
        except HTTPError as exc:
            raw = exc.read(1024 * 1024)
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

    def _get_bytes(self, path: str) -> Optional[tuple[int, bytes, str, str]]:
        base, token = self._resolved()
        if not base or not token:
            return None
        request = Request(base + path, method="GET",
                          headers={"Authorization": f"Bearer {token}",
                                   "Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.http_timeout_s) as response:
                raw = response.read(4 * 1024 * 1024)
                status = response.status
                mime = response.headers.get("Content-Type", "")
        except HTTPError as exc:
            raw = exc.read(4 * 1024 * 1024)
            status = exc.code
            mime = ""
        except (URLError, TimeoutError, OSError):
            return 502, b"", "", "gateway_unreachable"
        return status, raw, mime, ""

    # ---------------------------------------------------------------- read tools
    def snapshot(self) -> Dict[str, Any]:
        remote = self._get_json("/sensors")
        if remote is None:
            return {"ok": False, "error": "gateway_not_configured",
                    "message": ("需要 MBDSDR_DEVICE_GATEWAY_URL 与 "
                                "MBDSDR_DEVICE_OPERATOR_TOKEN")}
        status, data = remote
        if status != 200:
            return {**data, "http_status": status}
        return {**data, "http_status": status}

    def list_captures(self, limit: int) -> Dict[str, Any]:
        remote = self._get_json("/captures?" + urlencode({"limit": limit}))
        if remote is None:
            return {"ok": False, "error": "gateway_not_configured",
                    "message": ("需要 MBDSDR_DEVICE_GATEWAY_URL 与 "
                                "MBDSDR_DEVICE_OPERATOR_TOKEN")}
        status, data = remote
        return {**data, "http_status": status}

    def fetch_capture(self, frame_id: str, output_dir: Optional[str] = None
                      ) -> Dict[str, Any]:
        if not isinstance(frame_id, str) or not frame_id.strip():
            return {"ok": False, "error": "bad_frame_id",
                    "message": "frame_id 必须是非空字符串"}
        frame_id = frame_id.strip()
        if len(frame_id) > 128:
            return {"ok": False, "error": "bad_frame_id",
                    "message": "frame_id 不能超过 128 字符"}
        listed = self.list_captures(32)
        if listed.get("http_status") != 200:
            return listed
        row = next((c for c in listed.get("captures", [])
                    if c.get("frame_id") == frame_id), None)
        if row is None:
            return {"ok": False, "error": "capture_not_found",
                    "message": "网关内存中没有该帧（未收到或已被淘汰）",
                    "http_status": 404}
        remote = self._get_bytes("/captures/" + quote(frame_id, safe=""))
        if remote is None:
            return {"ok": False, "error": "gateway_not_configured",
                    "message": ("需要 MBDSDR_DEVICE_GATEWAY_URL 与 "
                                "MBDSDR_DEVICE_OPERATOR_TOKEN")}
        status, raw, mime, transport_error = remote
        if transport_error:
            return {"ok": False, "error": transport_error,
                    "message": "设备网关不可达；请检查地址、网络与网关进程。"}
        if status != 200:
            return {"ok": False, "error": "capture_fetch_failed",
                    "message": f"网关返回 HTTP {status}", "http_status": status}
        image = row.get("image") or {}
        expected_len = image.get("byte_length")
        expected_sha = image.get("sha256")
        if isinstance(expected_len, int) and len(raw) != expected_len:
            return {"ok": False, "error": "capture_length_mismatch",
                    "message": (f"帧长度不一致：网关元数据 {expected_len}，"
                                f"实收 {len(raw)}")}
        digest = hashlib.sha256(raw).hexdigest()
        if isinstance(expected_sha, str) and digest != expected_sha:
            return {"ok": False, "error": "capture_sha256_mismatch",
                    "message": "帧内容与网关元数据 sha256 不一致"}
        target_dir = Path(output_dir).expanduser() if output_dir else self.output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        safe = _SAFE_FRAME_ID.sub("_", frame_id)
        ext = ".png" if str(image.get("mime")) == "image/png" else ".jpg"
        target = target_dir / f"{safe}{ext}"
        fd, tmp_name = tempfile.mkstemp(dir=str(target_dir), suffix=".part")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            os.replace(tmp_name, target)
        finally:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        return {"ok": True, "frame_id": frame_id, "path": str(target),
                "bytes": len(raw), "sha256": digest,
                "mime": mime or image.get("mime") or "image/jpeg",
                "captured_at_utc": row.get("captured_at_utc"),
                "device_id": row.get("device_id"),
                "http_status": status}

    # ---------------------------------------------------------------- tool form
    def snapshot_tool(self, args: dict) -> ToolResult:
        name = "phone_sensor_snapshot"
        data = self.snapshot()
        return self._result(name, data.get("http_status") == 200, data, dict(args or {}))

    def list_tool(self, args: dict) -> ToolResult:
        name = "phone_capture_list"
        args = dict(args or {})
        limit = args.get("limit", 8)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 32:
            data = {"ok": False, "error": "bad_limit", "http_status": 400,
                    "message": "limit 必须是 1..32 的整数"}
            return self._result(name, False, data, args)
        data = self.list_captures(limit)
        return self._result(name, data.get("http_status") == 200, data, args)

    def fetch_tool(self, args: dict) -> ToolResult:
        name = "phone_capture_fetch"
        args = dict(args or {})
        rejection, _ = self.gate.check(name, args, True,
                                       domain=PHONE_BRIDGE_DOMAIN)
        if rejection:
            data = dict(rejection)
            if data.get("gated"):
                data["message"] = data.get("error") or "写操作被拒绝"
                data["error"] = "manual_gate_required"
            data.update({"outcome": "gated", "gated": True})
            return self._result(name, False, data, args)
        data = self.fetch_capture(args.get("frame_id", ""),
                                  args.get("output_dir"))
        return self._result(name, bool(data.get("ok")), data, args)


def register_phone_bridge_tools(registry: ToolRegistry, gate: Any = None, *,
                                gateway_url: Optional[str] = None,
                                operator_token: Optional[str] = None
                                ) -> PhoneBridgeTools:
    tools = PhoneBridgeTools(gate, gateway_url=gateway_url,
                             operator_token=operator_token)
    common = {"confirm_token": {"type": "string",
                                "description": "外部确认通道签发的一次性 token"}}
    registry.register(
        "phone_sensor_snapshot",
        "读取已配对手机经 DeviceGateway 上报的最新 IMU/姿态快照（含新鲜度、"
        "校准边界与置信度说明）；只读，不返回原始加速度/陀螺/磁力计数组。",
        {"type": "object", "properties": {}},
        tools.snapshot_tool, category=PHONE_BRIDGE_DOMAIN, write=False,
    )
    registry.register(
        "phone_capture_list",
        "列出 DeviceGateway 内存中最新的手机相机帧元数据（帧 id、时间戳、"
        "尺寸、sha256、镜头说明）；只读，不返回图像字节。",
        {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 32},
        }},
        tools.list_tool, category=PHONE_BRIDGE_DOMAIN, write=False,
    )
    registry.register(
        "phone_capture_fetch",
        "按 frame_id 取回手机相机原图并落盘，校验长度与 sha256 后返回本地路径；"
        "写文件属写操作，需外部确认 token。",
        {"type": "object", "properties": {
            "frame_id": {"type": "string"},
            "output_dir": {"type": "string",
                           "description": "省略时写 ~/.mbdsdr/captures"},
            **common,
        }, "required": ["frame_id"]},
        tools.fetch_tool, category=PHONE_BRIDGE_DOMAIN, write=True,
    )
    return tools
