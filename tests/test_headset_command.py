# SPDX-License-Identifier: MIT
"""Fixed headset command contract: auth, schema, dedupe, TTL, ack, disconnect."""
import json
import sys
import time
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry  # noqa: E402
from mbdsdr_ai.headset_command import (  # noqa: E402
    COMMAND_SCHEMA,
    HeadsetCommandRegistry,
)


def _request(gw, method, path, payload=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    status, raw, _ = gw.dispatch(method, path, body, headers)
    return status, json.loads(raw)


def _pair(gw, role="headset", name="headset"):
    status, data = _request(gw, "POST", "/pair", {
        "code": gw.registry.code,
        "device_name": name,
        "role": role,
    })
    assert status == 200, data
    return data


def _command(command_id="cmd-1", action="headset.open_workbench",
             arguments=None, issued_at=1000.0):
    return {
        "schema": COMMAND_SCHEMA,
        "command_id": command_id,
        "action": action,
        "arguments": {} if arguments is None else arguments,
        "issued_at": issued_at,
    }


def _ack(command_id="cmd-1", status="accepted", result=None, error=None):
    return {
        "command_id": command_id,
        "status": status,
        "result": {} if result is None else result,
        "error": error,
    }


@pytest.fixture
def setup():
    now = [1000.0]
    tokens = iter(["headset-token", "lens-token", "headset-token-2"])
    registry = PairingRegistry(
        now=lambda: now[0],
        token_factory=lambda: next(tokens),
    )
    commands = HeadsetCommandRegistry(
        now=lambda: now[0], ttl_s=30.0, dispatch_timeout_s=5.0)
    gw = DeviceGateway(
        registry=registry,
        headset_commands=commands,
        command_operator_token="operator-secret",
    )
    headset = _pair(gw)
    return gw, commands, headset, now


def test_authentication_and_role_boundaries(setup):
    gw, _, headset, _ = setup
    status, data = _request(gw, "POST", "/command", _command())
    assert status == 401 and data["error"] == "operator_unauthorized"
    status, _ = _request(gw, "POST", "/command", _command(), headset["token"])
    assert status == 401
    status, _ = _request(gw, "POST", "/command", _command(), "wrong")
    assert status == 401

    status, _ = _request(gw, "GET", "/command/next?session_id=x")
    assert status == 401
    status, _ = _request(gw, "POST", "/command/ack", _ack())
    assert status == 401
    status, _ = _request(gw, "POST", "/command/ack", _ack(), "bad-token")
    assert status == 401
    lens = _pair(gw, role="lens", name="lens")
    status, data = _request(
        gw, "GET", f"/command/next?session_id={lens['device']['id']}",
        token=lens["token"])
    assert status == 403 and data["error"] == "command_role_denied"
    status, data = _request(
        gw, "GET", f"/command/next?session_id=not-{headset['device']['id']}",
        token=headset["token"])
    assert status == 403 and data["error"] == "session_mismatch"
    status, data = _request(gw, "GET", "/command/next", token=headset["token"])
    assert status == 400 and data["error"] == "session_required"


def test_operator_submit_and_paired_headset_poll_ack(setup):
    gw, _, headset, _ = setup
    status, data = _request(
        gw, "POST", "/command", _command(), "operator-secret")
    assert status == 201 and data["command"]["action"] == "headset.open_workbench"
    session_id = headset["device"]["id"]
    status, data = _request(
        gw, "GET", f"/command/next?session_id={session_id}",
        token=headset["token"])
    assert status == 200 and data["command"]["command_id"] == "cmd-1"
    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="succeeded"),
        headset["token"])
    assert status == 200 and data["status"] == "succeeded"


@pytest.mark.parametrize("action,arguments", [
    ("headset.point_target", {"target_id": "target-1"}),
    ("headset.select_site", {"site_id": "site-1"}),
    ("headset.start_pass", {"pass_id": "pass-1"}),
    ("headset.open_workbench", {}),
])
def test_action_whitelist_and_argument_schemas(setup, action, arguments):
    gw, _, _, _ = setup
    status, data = _request(
        gw, "POST", "/command",
        _command(action=action, arguments=arguments), "operator-secret")
    assert status == 201, data


@pytest.mark.parametrize("payload", [
    _command(action="headset.transmit"),
    _command(action="headset.point_target", arguments={}),
    _command(action="headset.point_target", arguments={"target_id": "x", "extra": 1}),
    _command(arguments=[]),
    _command(issued_at=True),
    _command(issued_at=1005.1),
    {**_command(), "schema": "wrong"},
    {**_command(), "extra": "not-allowed"},
])
def test_bad_schema_whitelist_and_timestamp_are_rejected(setup, payload):
    gw, _, _, _ = setup
    status, data = _request(gw, "POST", "/command", payload, "operator-secret")
    assert status == 400 and data["error"] == "bad_command"


def test_duplicate_command_id_is_rejected_and_not_requeued(setup):
    gw, _, headset, _ = setup
    first = _request(gw, "POST", "/command", _command(), "operator-secret")
    second = _request(gw, "POST", "/command", _command(), "operator-secret")
    assert first[0] == 201
    assert second[0] == 409 and second[1]["error"] == "duplicate_command"
    session_id = headset["device"]["id"]
    _, batch = _request(
        gw, "GET", f"/command/next?session_id={session_id}",
        token=headset["token"])
    _, empty = _request(
        gw, "GET", f"/command/next?session_id={session_id}",
        token=headset["token"])
    # Same active claim is redelivered, but there is still only one record.
    assert batch["command"]["command_id"] == "cmd-1"
    assert empty["command"]["command_id"] == "cmd-1"
    assert empty["command"]["attempts"] == 1
    assert _request(
        gw, "POST", "/command/ack", _ack(status="succeeded"),
        headset["token"])[0] == 200
    status, data = _request(
        gw, "POST", "/command", _command(), "operator-secret")
    assert status == 409 and data["error"] == "duplicate_command"


def test_expired_submit_and_expired_ack_are_explicit(setup):
    gw, commands, headset, now = setup
    status, data = _request(
        gw, "POST", "/command", _command(issued_at=now[0] - 31),
        "operator-secret")
    assert status == 410 and data["error"] == "command_expired"
    status, data = _request(
        gw, "POST", "/command", _command(issued_at=now[0] - 31),
        "operator-secret")
    assert status == 410 and data["error"] == "command_expired"

    assert _request(gw, "POST", "/command", _command("cmd-2"),
                    "operator-secret")[0] == 201
    now[0] += 31
    status, data = _request(
        gw, "GET", f"/command/next?session_id={headset['device']['id']}",
        token=headset["token"])
    assert status == 200 and data["command"] is None
    status, data = _request(
        gw, "POST", "/command/ack", _ack("cmd-2", "succeeded"),
        headset["token"])
    assert status == 410 and data["error"] == "command_expired"
    assert commands.status("cmd-2")[1]["status"] == "expired"


def test_ack_state_machine_and_conflicts(setup):
    gw, _, headset, _ = setup
    assert _request(gw, "POST", "/command", _command(),
                    "operator-secret")[0] == 201
    status, data = _request(
        gw, "POST", "/command/ack", _ack(), headset["token"])
    assert status == 409 and data["error"] == "command_not_dispatched"
    session_id = headset["device"]["id"]
    assert _request(gw, "GET", f"/command/next?session_id={session_id}",
                    token=headset["token"])[0] == 200

    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="accepted"), headset["token"])
    assert status == 200 and data["status"] == "accepted"
    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="accepted"), headset["token"])
    assert status == 200 and data["duplicate_ack"] is True
    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="succeeded"), headset["token"])
    assert status == 200 and data["status"] == "succeeded"
    status, data = _request(
        gw, "POST", "/command/ack",
        _ack(status="failed", error="late failure"), headset["token"])
    assert status == 409 and data["error"] == "invalid_ack_transition"

    status, data = _request(
        gw, "POST", "/command/ack", _ack("cmd-2", "succeeded"), headset["token"])
    assert status == 404 and data["error"] == "command_not_found"
    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="failed"), headset["token"])
    assert status == 400 and data["error"] == "bad_ack"


def test_disconnect_claim_expires_and_command_is_redelivered(setup):
    gw, _, headset, now = setup
    assert _request(gw, "POST", "/command", _command(),
                    "operator-secret")[0] == 201
    session_id = headset["device"]["id"]
    _, first = _request(
        gw, "GET", f"/command/next?session_id={session_id}",
        token=headset["token"])
    assert first["command"]["attempts"] == 1
    now[0] += 6
    _, second = _request(
        gw, "GET", f"/command/next?session_id={session_id}",
        token=headset["token"])
    assert second["command"]["attempts"] == 2

    other = _pair(gw, name="headset-2")
    now[0] += 6
    _, third = _request(
        gw, "GET", f"/command/next?session_id={other['device']['id']}",
        token=other["token"])
    assert third["command"]["attempts"] == 3
    status, data = _request(
        gw, "POST", "/command/ack", _ack(status="succeeded"), headset["token"])
    assert status == 409 and data["error"] == "command_not_dispatched"
    status, _ = _request(
        gw, "POST", "/command/ack", _ack(status="succeeded"), other["token"])
    assert status == 200


def test_audit_omits_tokens_arguments_results_and_raw_errors(setup):
    gw, commands, headset, _ = setup
    payload = _command(
        action="headset.point_target",
        arguments={"target_id": "sensitive-target"})
    assert _request(gw, "POST", "/command", payload,
                    "operator-secret")[0] == 201
    session_id = headset["device"]["id"]
    _request(gw, "GET", f"/command/next?session_id={session_id}",
             token=headset["token"])
    _request(
        gw, "POST", "/command/ack",
        _ack(status="failed", result={"secret": "sensitive-result"},
             error="sensitive-error"),
        headset["token"])
    audit = json.dumps(commands.audit(), ensure_ascii=False)
    assert "dispatched" in audit and "failed" in audit
    for secret in ("operator-secret", "headset-token", "sensitive-target",
                   "sensitive-result", "sensitive-error"):
        assert secret not in audit


def test_method_errors_and_memory_only_recovery_boundary(setup):
    gw, commands, headset, _ = setup
    status, data = _request(gw, "GET", "/command", token="operator-secret")
    assert status == 405 and data["error"] == "method_not_allowed"
    assert _request(gw, "POST", "/command", _command(),
                    "operator-secret")[0] == 201
    restarted = HeadsetCommandRegistry(now=lambda: 1000.0)
    status, data = restarted.status("cmd-1")
    assert status == 404 and data["error"] == "command_not_found"
    assert commands.audit()


def test_operator_status_history_and_unknown_route_boundaries(setup):
    gw, _, headset, _ = setup
    assert _request(gw, "GET", "/command/status?command_id=cmd-1")[0] == 401
    assert _request(gw, "GET", "/command/status?command_id=cmd-1",
                    token="wrong")[0] == 401
    status, data = _request(gw, "GET", "/command/status", token="operator-secret")
    assert status == 400 and data["error"] == "bad_command_id"
    status, data = _request(gw, "GET", "/command/history?limit=0",
                            token="operator-secret")
    assert status == 400 and data["error"] == "bad_history_limit"

    assert _request(gw, "POST", "/command", _command(),
                    "operator-secret")[0] == 201
    status, data = _request(gw, "GET", "/command/status?command_id=cmd-1",
                            token="operator-secret")
    assert status == 200 and data["status"] == "queued"
    status, data = _request(gw, "GET", "/command/history?limit=10",
                            token="operator-secret")
    assert status == 200 and data["count"] == 1
    assert "arguments" not in data["events"][0]

    status, data = _request(gw, "POST", "/command/unknown", _ack(),
                            headset["token"])
    assert status == 404 and data["error"] == "not_found"

def _pointing(now=None, **overrides):
    payload = {
        "schema": "mbdsdr.headset-pointing/1",
        "marker_id": "m-1-star:Vega",
        "target_name": "Vega",
        "display_name": "织女星",
        "kind": "STAR",
        "az_deg": 123.5,
        "alt_deg": 42.0,
        "ra_deg": 279.2,
        "dec_deg": 38.8,
        "mag": 0.03,
        "captured_at_unix": time.time() if now is None else now,
        "site_lat_deg": 40.0,
        "site_lon_deg": 116.4,
        "source_hand": "RIGHT",
        "note": "pointing",
    }
    payload.update(overrides)
    return payload


def test_headset_pointing_upload_is_readable_by_operator(setup):
    gw, _, headset, _ = setup
    status, data = _request(gw, "POST", "/pointing", _pointing(), headset["token"])
    assert status == 200, data
    assert data["pointing"]["target_name"] == "Vega"
    assert data["pointing"]["device_id"] == headset["device"]["id"]

    status, data = _request(gw, "GET", "/pointing", token="operator-secret")
    assert status == 200
    assert data["schema"] == "mbdsdr.headset-pointing-list/1"
    row = data["pointings"][0]
    assert row["alt_deg"] == 42.0 and row["fresh"] is True
    assert "token" not in json.dumps(data)

    assert _request(gw, "GET", "/pointing")[0] == 401
    assert _request(gw, "GET", "/pointing", token=headset["token"])[0] == 401


def test_headset_pointing_rejects_wrong_role_and_bad_envelope(setup):
    gw, _, headset, _ = setup
    lens = _pair(gw, role="lens", name="lens")
    status, data = _request(gw, "POST", "/pointing", _pointing(), lens["token"])
    assert status == 403 and data["error"] == "bad_pointing"

    status, data = _request(
        gw, "POST", "/pointing", _pointing(alt_deg=-1.0), headset["token"])
    assert status == 400 and "alt_deg" in data["reason"]
    captured_at = time.time() - 3600.0
    status, data = _request(
        gw, "POST", "/pointing", _pointing(now=captured_at), headset["token"])
    assert status == 400 and "captured_at_unix" in data["reason"]
    status, data = _request(
        gw, "POST", "/pointing", _pointing(extra=1), headset["token"])
    assert status == 400 and "未知字段" in data["reason"]
