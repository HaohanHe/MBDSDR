# SPDX-License-Identifier: MIT
"""Agent and MCP headset command tools use the same fixed, gated queue."""
from __future__ import annotations

import json
import time

from mbdsdr_ai.core.mcp_server import (MCPToolSet, _TOOL_DOMAIN,
                                       _build_tool_table, tool_domain_view,
                                       unmapped_tool_names)
from mbdsdr_ai.device_gateway import DeviceGateway
from mbdsdr_ai.headset_command import COMMAND_SCHEMA, HeadsetCommandRegistry
from mbdsdr_ai.headset_tools import (HEADSET_DOMAIN, HEADSET_TOOLS,
                                     register_headset_tools)
from mbdsdr_ai.tool_registry import ToolRegistry
from mbdsdr_ai.tx_guard import get_tx_gate


def _token():
    return get_tx_gate().arm(ttl_s=60)


def test_agent_catalog_schema_and_domain():
    registry = ToolRegistry()
    commands = HeadsetCommandRegistry()
    register_headset_tools(registry, commands)
    assert set(HEADSET_TOOLS) <= set(registry.get_tool_names())
    assert registry.is_write_tool("headset_send_command") is True
    assert registry.is_write_tool("headset_command_status") is False
    assert registry.is_write_tool("headset_command_history") is False
    for name in HEADSET_TOOLS:
        assert registry.tools[name]["category"] == HEADSET_DOMAIN
    mcp_tools = {tool["name"]: tool for tool in _build_tool_table()}
    assert set(HEADSET_TOOLS) <= set(mcp_tools)
    assert mcp_tools["headset_send_command"]["write"] is True
    assert all(_TOOL_DOMAIN[name] == HEADSET_DOMAIN for name in HEADSET_TOOLS)
    assert set(HEADSET_TOOLS) <= set(tool_domain_view()[HEADSET_DOMAIN])
    assert unmapped_tool_names() == []


def test_send_requires_confirmation_and_then_tracks_ack():
    now = [1000.0]
    commands = HeadsetCommandRegistry(now=lambda: now[0], ttl_s=30,
                                      dispatch_timeout_s=5)
    registry = ToolRegistry()
    register_headset_tools(registry, commands)

    denied = registry.call("headset_send_command", {
        "command_id": "cmd-1", "action": "headset.point_target",
        "arguments": {"target_id": "sensitive-target"},
    })
    assert not denied.success
    assert denied.error == "manual_gate_required"
    assert commands.audit() == []

    accepted = registry.call("headset_send_command", {
        "command_id": "cmd-1", "action": "headset.point_target",
        "arguments": {"target_id": "sensitive-target"},
        "confirm_token": _token(),
    })
    assert accepted.success, accepted.to_dict()
    assert accepted.data["command"]["schema"] == COMMAND_SCHEMA
    assert accepted.data["command"]["command_id"] == "cmd-1"

    status = registry.call("headset_command_status", {"command_id": "cmd-1"})
    assert status.success and status.data["status"] == "queued"
    duplicate = registry.call("headset_send_command", {
        "command_id": "cmd-1", "action": "headset.point_target",
        "arguments": {"target_id": "sensitive-target"},
        "confirm_token": _token(),
    })
    assert not duplicate.success and duplicate.error == "duplicate_command"

    assert commands.next("headset-session")[1]["command"]["attempts"] == 1
    assert commands.ack("headset-session", {
        "command_id": "cmd-1", "status": "succeeded",
        "result": {"secret": "sensitive-result"}, "error": None,
    })[0] == 200
    status = registry.call("headset_command_status", {"command_id": "cmd-1"})
    assert status.success and status.data["status"] == "succeeded"

    history = registry.call("headset_command_history", {"limit": 20})
    assert history.success and history.data["count"] >= 3
    raw = json.dumps(history.data, ensure_ascii=False)
    assert "sensitive-target" not in raw
    assert "sensitive-result" not in raw


def test_invalid_action_arguments_and_limits_are_rejected():
    commands = HeadsetCommandRegistry()
    registry = ToolRegistry()
    register_headset_tools(registry, commands)
    cases = (
        ({"action": "headset.transmit", "arguments": {}}, "param_not_in_enum"),
        ({"action": "headset.point_target", "arguments": {}}, "bad_command"),
        ({"action": "headset.point_target", "arguments": {"target_id": "x", "extra": 1}},
         "bad_command"),
        ({"action": "headset.open_workbench", "arguments": []}, "param_type_mismatch"),
    )
    for payload, expected_error in cases:
        result = registry.call("headset_send_command", {
            **payload, "confirm_token": _token(),
        })
        assert not result.success and result.error == expected_error
    assert commands.audit() == []
    for limit, expected_error in ((0, "param_out_of_range"),
                                  (201, "param_out_of_range"),
                                  (True, "param_type_mismatch"),
                                  (1.5, "param_type_mismatch"),
                                  (None, "bad_history_limit")):
        result = registry.call("headset_command_history", {"limit": limit})
        assert not result.success and result.error == expected_error


def test_mcp_send_gate_and_status_share_controller_queue():
    ts = MCPToolSet()
    args = {
        "command_id": "mcp-cmd", "action": "headset.open_workbench",
        "arguments": {}, "issued_at": time.time(),
    }
    denied = ts.call_tool("headset_send_command", args)
    assert denied["gated"] is True
    assert not hasattr(ts.controller, "_headset_commands")

    accepted = ts.call_tool("headset_send_command", {**args, "confirm_token": _token()})
    assert accepted["ok"] is True and accepted["http_status"] == 201
    status = ts.call_tool("headset_command_status", {"command_id": "mcp-cmd"})
    assert status["ok"] is True and status["status"] == "queued"


def test_agent_tools_use_real_gateway_http_queue():
    gateway = DeviceGateway(host="127.0.0.1", port=0,
                            command_operator_token="operator-secret")
    url = gateway.start()
    try:
        registry = ToolRegistry()
        register_headset_tools(
            registry, HeadsetCommandRegistry(), gateway_url=url,
            operator_token="operator-secret",
        )
        sent = registry.call("headset_send_command", {
            "command_id": "http-cmd", "action": "headset.select_site",
            "arguments": {"site_id": "site-1"}, "confirm_token": _token(),
        })
        assert sent.success, sent.to_dict()
        assert gateway.headset_commands.status("http-cmd")[1]["status"] == "queued"

        status = registry.call("headset_command_status", {"command_id": "http-cmd"})
        assert status.success and status.data["status"] == "queued"
        history = registry.call("headset_command_history", {"limit": 10})
        assert history.success and history.data["count"] == 1
        assert "site-1" not in json.dumps(history.data, ensure_ascii=False)
    finally:
        gateway.stop()

def test_headset_pointing_tool_reads_real_gateway_upload():
    import urllib.request

    gateway = DeviceGateway(host="127.0.0.1", port=0,
                            command_operator_token="operator-secret")
    url = gateway.start()
    try:
        paired = gateway.registry.pair(
            gateway.registry.code, device_name="pico", role="headset")
        assert paired["ok"], paired
        token = paired["token"]
        body = {
            "schema": "mbdsdr.headset-pointing/1",
            "marker_id": "m-1-star:Vega",
            "target_name": "star:Vega",
            "display_name": "织女星",
            "kind": "STAR",
            "az_deg": 123.5,
            "alt_deg": 42.0,
            "captured_at_unix": time.time(),
            "site_lat_deg": 40.0,
            "site_lon_deg": 116.4,
            "source_hand": "RIGHT",
        }
        req = urllib.request.Request(
            url + "/pointing", data=json.dumps(body).encode("utf-8"),
            method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            })
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200

        registry = ToolRegistry()
        register_headset_tools(
            registry, HeadsetCommandRegistry(), gateway_url=url,
            operator_token="operator-secret",
        )
        result = registry.call("headset_latest_pointing", {})
        assert result.success, result.to_dict()
        row = result.data["pointings"][0]
        assert row["target_name"] == "star:Vega"
        assert row["fresh"] is True
        assert "token" not in json.dumps(result.data, ensure_ascii=False)
    finally:
        gateway.stop()
