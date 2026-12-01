# SPDX-License-Identifier: MIT
"""观测站下行命令通道：TTL、限频、去重、乱序、回执与长轮询。

这些用例钉死「agent → 头显」这条单向通道的行为，并反证它没有另造一套
与 `/status` 冲突的轮询：`/commands/next` 独立长轮询，`/status` 的 provider
调用次数不因命令通道变化。
"""
import itertools
import json
import os
import sys
import threading
import time
import urllib.request

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.command_channel import (  # noqa: E402
    COMMAND_SCHEMA,
    CommandChannel,
    CommandValidationError,
)
from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry  # noqa: E402

OPERATOR = "op-secret-token"


def _gw(*, channel=None, **kw):
    tokens = (f"tok-{i}" for i in itertools.count(1))
    registry = PairingRegistry(
        code_factory=lambda: "123456",
        token_factory=lambda: next(tokens),
    )
    return DeviceGateway(registry=registry, command_channel=channel,
                         command_operator_token=OPERATOR, **kw)


def _pair(gw, *, role="headset", name=None):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": name or role,
                    "role": role}).encode())
    assert status == 200, raw
    return json.loads(raw)


def _post_command(gw, payload, token=OPERATOR):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    status, raw, _ = gw.dispatch(
        "POST", "/commands", json.dumps(payload).encode(), headers)
    return status, json.loads(raw)


def _get(gw, path, token):
    status, raw, _ = gw.dispatch(
        "GET", path, b"", {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _post_ack(gw, token, payload):
    status, raw, _ = gw.dispatch(
        "POST", "/commands/ack", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _label(cmd_id="c1", text="hello", ttl_ms=5_000, **extra):
    body = {
        "cmd_id": cmd_id,
        "primitive": "label",
        "payload": {"text": text},
        "ttl_ms": ttl_ms,
    }
    body.update(extra)
    return body


# ---------------------------------------------------------------- 鉴权与分离

def test_operator_token_required_and_status_route_stays_separate():
    calls = []

    def status_provider():
        calls.append(1)
        return {"schema": "mbdsdr.desktop-status/1", "at_utc": "2026-12-01T00:00:00Z",
                "authority": "desktop", "station": None, "sdr": None,
                "gnss": None, "missing": []}

    gw = _gw(status_provider=status_provider)
    headset = _pair(gw, role="headset")

    # 设备 token 不能冒充 agent 生产端。
    status, d = _post_command(gw, _label(), token=headset["token"])
    assert status == 401 and d["error"] == "operator_unauthorized"

    # operator token 可以入队。
    status, d = _post_command(gw, _label())
    assert status == 202 and d["accepted"] is True
    assert d["command"]["schema"] == COMMAND_SCHEMA

    # /status 仍然是原来的只读快照，不混入命令。
    status, status_body = _get(gw, "/status", headset["token"])
    assert status == 200 and len(calls) == 1
    assert "commands" not in status_body

    # 命令通道长轮询不触发 /status provider。
    status, waited = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200 and waited["timeout"] is False
    assert waited["commands"][0]["primitive"] == "label"
    assert len(calls) == 1


def test_only_headset_can_consume_commands():
    gw = _gw()
    lens = _pair(gw, role="lens")
    status, d = _get(gw, "/commands/next?wait_ms=0", lens["token"])
    assert status == 403 and d["error"] == "command_role_denied"

    status, d = _post_command(gw, _label(), token=None)
    assert status == 401


# ---------------------------------------------------------------- 超时/唤醒

def test_long_poll_timeout_is_honest_empty_envelope():
    gw = _gw()
    headset = _pair(gw)
    started = time.monotonic()
    status, d = _get(gw, "/commands/next?wait_ms=60", headset["token"])
    elapsed = time.monotonic() - started
    assert status == 200
    assert elapsed >= 0.05
    assert d["timeout"] is True
    assert d["commands"] == []


def test_long_poll_wakes_when_command_arrives():
    gw = _gw()
    headset = _pair(gw)
    out = {}

    def poll():
        out["result"] = _get(gw, "/commands/next?wait_ms=1000",
                             headset["token"])

    worker = threading.Thread(target=poll)
    worker.start()
    time.sleep(0.08)
    assert _post_command(gw, _label(text="pushed"))[0] == 202
    worker.join(timeout=2.0)
    assert not worker.is_alive()
    status, d = out["result"]
    assert status == 200 and d["timeout"] is False
    assert d["commands"][0]["payload"]["text"] == "pushed"


# ---------------------------------------------------------------- TTL

def test_ttl_expiry_removes_command_and_records_failure_receipt():
    now = [1000.0]
    channel = CommandChannel(clock=lambda: now[0])
    gw = _gw(channel=channel)
    headset = _pair(gw)

    status, accepted = _post_command(gw, _label(ttl_ms=100))
    assert status == 202
    status, first = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200 and first["commands"][0]["cmd_id"] == "c1"

    now[0] += 0.2  # 越过 100 ms TTL
    status, second = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200 and second["timeout"] is True
    assert second["commands"] == []

    status, state = _get(gw, "/commands/status", OPERATOR)
    assert status == 200 and state["pending"] == 0
    expired = [r for r in state["receipts"] if r["status"] == "expired"]
    assert len(expired) == 1 and "TTL 到期" in expired[0]["reason"]

    status, ack = _post_ack(gw, headset["token"],
                            {"cmd_id": "c1", "status": "applied"})
    assert status == 410 and ack["error"] == "command_expired"


def test_ttl_is_clamped_to_safe_range():
    gw = _gw()
    _pair(gw)
    status, d = _post_command(gw, _label(ttl_ms=1))
    assert status == 202 and d["command"]["ttl_ms"] == 100
    status, d = _post_command(gw, _label(cmd_id="c2", ttl_ms=999_999))
    assert status == 202 and d["command"]["ttl_ms"] == 60_000


# ---------------------------------------------------------------- 去重/乱序

def test_duplicate_cmd_id_is_deduplicated():
    gw = _gw()
    headset = _pair(gw)
    assert _post_command(gw, _label())[0] == 202
    status, dup = _post_command(gw, _label())
    assert status == 200
    assert dup["duplicate"] is True and dup["accepted"] is False
    status, d = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200 and len(d["commands"]) == 1


def test_out_of_order_acks_are_recorded_without_resurrection():
    gw = _gw()
    headset = _pair(gw)
    assert _post_command(gw, _label("a", "A"))[0] == 202
    assert _post_command(gw, _label("b", "B"))[0] == 202

    status, batch = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200
    assert [c["cmd_id"] for c in batch["commands"]] == ["a", "b"]

    # 先回执后者，再回执前者：两者都应落库，前者标 out_of_order。
    assert _post_ack(gw, headset["token"],
                     {"cmd_id": "b", "status": "applied"})[0] == 200
    status, ack_a = _post_ack(gw, headset["token"],
                              {"cmd_id": "a", "status": "applied"})
    assert status == 200 and ack_a["out_of_order"] is True

    status, d = _get(gw, "/commands/next?wait_ms=0", headset["token"])
    assert status == 200 and d["commands"] == []
    status, state = _get(gw, "/commands/status", OPERATOR)
    assert state["pending"] == 0
    statuses = {(r["cmd_id"], r["status"]) for r in state["receipts"]}
    assert ("a", "applied") in statuses and ("b", "applied") in statuses

    status, again = _post_ack(gw, headset["token"],
                              {"cmd_id": "b", "status": "applied"})
    assert status == 200 and again["duplicate_ack"] is True


# ---------------------------------------------------------------- 限频

def test_rate_limit_returns_429_with_retry_after_and_recovers():
    now = [2000.0]
    channel = CommandChannel(clock=lambda: now[0], rate_capacity=2,
                             rate_refill_per_s=1.0)
    gw = _gw(channel=channel)
    _pair(gw)
    assert _post_command(gw, _label("r1"))[0] == 202
    assert _post_command(gw, _label("r2"))[0] == 202
    status, limited = _post_command(gw, _label("r3"))
    assert status == 429
    assert limited["error"] == "rate_limited"
    assert 900 <= limited["retry_after_ms"] <= 1000

    now[0] += 1.0
    status, recovered = _post_command(gw, _label("r3"))
    assert status == 202 and recovered["accepted"] is True


# ---------------------------------------------------------------- 失败回执

def test_failed_ack_requires_reason_and_is_visible_to_producer():
    gw = _gw()
    headset = _pair(gw)
    assert _post_command(gw, _label())[0] == 202
    _get(gw, "/commands/next?wait_ms=0", headset["token"])

    status, d = _post_ack(gw, headset["token"],
                          {"cmd_id": "c1", "status": "failed"})
    assert status == 400 and d["error"] == "bad_ack"

    status, d = _post_ack(gw, headset["token"],
                          {"cmd_id": "c1", "status": "failed",
                           "reason": "渲染器未就绪"})
    assert status == 200 and d["status"] == "failed"
    assert d["reason"] == "渲染器未就绪"

    status, state = _get(gw, "/commands/status", OPERATOR)
    assert status == 200
    failed = [r for r in state["receipts"] if r["status"] == "failed"]
    assert failed and failed[0]["reason"] == "渲染器未就绪"

    status, missing = _post_ack(gw, headset["token"],
                                {"cmd_id": "nope", "status": "applied"})
    assert status == 404 and missing["error"] == "command_not_found"


# ---------------------------------------------------------------- 原语校验/定向

def test_all_display_primitives_validate_and_round_trip():
    gw = _gw()
    headset = _pair(gw)
    valid = [
        ("scene", {"scene_id": "sky-1"}),
        ("focus", {"target": "m31", "duration_ms": 800}),
        ("panel", {"panel_id": "p1", "title": "光谱"}),
        ("label", {"text": "M31 仙女座星系"}),
        ("arc", {"az_deg": 12.5, "alt_deg": 40.0, "radius_deg": 3.0}),
        ("audio", {"clip": "intro.ogg", "gain_db": -6.0}),
        ("guide", {"text": "向左 3°", "az_deg": 90.0, "alt_deg": 20.0}),
    ]
    for index, (primitive, payload) in enumerate(valid):
        status, d = _post_command(gw, {
            "cmd_id": f"p{index}", "primitive": primitive, "payload": payload,
            "ttl_ms": 5_000,
        })
        assert status == 202, (primitive, d)
    status, batch = _get(gw, "/commands/next?wait_ms=0&limit=32",
                         headset["token"])
    assert status == 200
    assert [c["primitive"] for c in batch["commands"]] == [
        v[0] for v in valid]


@pytest.mark.parametrize("payload", [
    {"primitive": "hologram", "payload": {}},
    {"primitive": "label", "payload": {}},
    {"primitive": "arc", "payload": {"az_deg": 400, "alt_deg": 0}},
    {"primitive": "audio", "payload": {}},
    {"primitive": "guide", "payload": {}},
    {"primitive": "label", "payload": {"text": "x"}, "cmd_id": 7},
    {"primitive": "label", "payload": {"text": "x"}, "ttl_ms": "soon"},
])
def test_bad_commands_are_rejected_with_reason(payload):
    gw = _gw()
    status, d = _post_command(gw, payload)
    assert status == 400 and d["error"] == "bad_command"
    assert d["reason"]


def test_target_device_isolation_and_broadcast():
    gw = _gw()
    first = _pair(gw, role="headset", name="H1")
    second = _pair(gw, role="headset", name="H2")
    status, d = _post_command(gw, _label("targeted"))
    assert status == 202
    # 改写成定向命令：直接走 channel 层更清楚。
    gw.command_channel.status()  # 无副作用
    status, d = _post_command(gw, {
        **_label("only-h1"),
        "target_device_id": first["device"]["id"],
    })
    assert status == 202 and d["command"]["target_device_id"] == first["device"]["id"]

    status, h2 = _get(gw, "/commands/next?wait_ms=0", second["token"])
    assert status == 200
    assert [c["cmd_id"] for c in h2["commands"]] == ["targeted"]
    status, h1 = _get(gw, "/commands/next?wait_ms=0", first["token"])
    assert status == 200
    assert {c["cmd_id"] for c in h1["commands"]} == {"targeted", "only-h1"}


# ---------------------------------------------------------------- 真 HTTP

def test_real_http_long_poll_round_trip():
    gw = _gw()
    headset = _pair(gw)
    base = gw.start()
    try:
        req = urllib.request.Request(
            base + "commands",
            data=json.dumps(_label("http-1", "over-http")).encode(),
            method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {OPERATOR}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 202
            accepted = json.loads(resp.read())
        assert accepted["command"]["cmd_id"] == "http-1"

        req = urllib.request.Request(
            base + "commands/next?wait_ms=0",
            headers={"Authorization": f"Bearer {headset['token']}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            waited = json.loads(resp.read())
        assert waited["timeout"] is False
        assert waited["commands"][0]["payload"]["text"] == "over-http"
    finally:
        gw.stop()


def test_command_validation_error_is_stable():
    channel = CommandChannel()
    with pytest.raises(CommandValidationError):
        channel.submit({"primitive": "nope", "payload": {}})
