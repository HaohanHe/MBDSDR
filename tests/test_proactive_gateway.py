# SPDX-License-Identifier: MIT
"""桌面网关 /proactive 主动值守只读建议（纯规则 + 真实 dispatch 路由）。"""
import json
import time

import pytest

from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry
from mbdsdr_ai.proactive_briefing import ProactiveBriefingEngine
from mbdsdr_ai.proactive_gateway import PROACTIVE_SCHEMA, build_proactive_payload

NOW = 1_800_000_000.0


def _status(*, station=True, sdr=None):
    return {
        "schema": "mbdsdr.desktop-status/1",
        "at_utc": "2026-12-18T00:00:00Z",
        "authority": "desktop",
        "station": ({"lat_deg": 40.0, "lon_deg": 116.0, "alt_m": 0.0}
                    if station else None),
        "sdr": sdr,
        "gnss": None,
        "missing": [],
    }


def _passes(rise, set_, max_alt=40.0, name="ISS"):
    return {
        "schema": "mbdsdr.sat-passes/1",
        "source": "sgp4",
        "count": 1,
        "returned": 1,
        "passes": [{
            "name": name,
            "rise_unix": rise,
            "set_unix": set_,
            "peak_unix": (rise + set_) / 2.0,
            "max_alt_deg": max_alt,
        }],
    }


def _actions(payload):
    return [s.get("action") for s in payload.get("suggestions", [])]


def test_station_missing_suggests_open_settings():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    payload = build_proactive_payload(
        engine, status=_status(station=False, sdr=None), passes=None, now_unix=NOW)
    assert payload["schema"] == PROACTIVE_SCHEMA
    assert payload["readonly"] is True
    assert "open_settings" in _actions(payload)
    assert any("没有本站位置" in s.get("title", "")
               for s in payload["suggestions"])


def test_configured_disconnected_receiver_suggests_reconnect():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    sdr = {"configured": True, "connected": False, "host": "192.168.1.50", "port": 1234}
    payload = build_proactive_payload(
        engine, status=_status(sdr=sdr), passes=None, now_unix=NOW)
    assert "reconnect_receiver" in _actions(payload)
    item = next(s for s in payload["suggestions"]
                if s["action"] == "reconnect_receiver")
    assert item["host"] == "192.168.1.50" and item["port"] == 1234


def test_reconnecting_receiver_still_suggests():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    sdr = {"configured": True, "connected": False, "host": "192.168.1.50",
           "port": 1234, "reconnect": {"enabled": True, "stopped_reason": ""}}
    payload = build_proactive_payload(
        engine, status=_status(sdr=sdr), passes=None, now_unix=NOW)
    assert "reconnect_receiver" in _actions(payload)


def test_soon_pass_suggests_open_sky_marked_offline():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    payload = build_proactive_payload(
        engine,
        status=_status(sdr=None),
        passes=_passes(NOW + 300, NOW + 900, 40.0, "ISS"),
        now_unix=NOW,
    )
    sky = [s for s in payload["suggestions"] if s["action"] == "open_sky"]
    assert len(sky) == 1
    assert sky[0]["pass_offline"] is True
    assert sky[0]["pass_name"] == "ISS"
    assert "离线星历·可能偏差" in sky[0]["detail"]


def test_ended_and_far_passes_do_not_suggest():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    ended = build_proactive_payload(
        engine,
        status=_status(sdr=None),
        passes=_passes(NOW - 900, NOW - 60),
        now_unix=NOW,
    )
    assert "open_sky" not in _actions(ended)

    engine2 = ProactiveBriefingEngine(clock=lambda: NOW)
    far = build_proactive_payload(
        engine2,
        status=_status(sdr=None),
        passes=_passes(NOW + 7200, NOW + 7600),
        now_unix=NOW,
    )
    assert "open_sky" not in _actions(far)


def test_engine_dismiss_suppresses_suggestion_until_condition_returns():
    engine = ProactiveBriefingEngine(clock=lambda: NOW)
    payload = build_proactive_payload(engine, status=_status(station=False, sdr=None),
                                      passes=None, now_unix=NOW)
    assert any(s["action"] == "open_settings" for s in payload["suggestions"])
    assert engine.dismiss("station_missing") is True
    again = build_proactive_payload(engine, status=_status(station=False, sdr=None),
                                    passes=None, now_unix=NOW)
    assert "open_settings" not in _actions(again)


def test_gateway_dispatch_proactive_requires_paired_token_and_returns_suggestions():
    codes = iter(["111111"])
    tokens = iter(["tok-1"])
    registry = PairingRegistry(code_factory=lambda: next(codes, "999999"),
                               token_factory=lambda: next(tokens, "tX"))
    gw = DeviceGateway(
        host="127.0.0.1", port=0, registry=registry,
        status_provider=lambda: _status(
            sdr={"configured": True, "connected": False,
                 "host": "192.168.1.50", "port": 1234}),
        passes_provider=lambda: _passes(time.time() + 300, time.time() + 900),
    )
    res = registry.pair("111111", "测试手机", "handheld")
    assert res.get("ok") is True
    token = res["token"]

    status, body, _ctype = gw.dispatch("GET", "/proactive")
    assert status == 401
    assert json.loads(body)["ok"] is False

    status, body, _ctype = gw.dispatch(
        "GET", "/proactive", headers={"Authorization": f"Bearer {token}"})
    assert status == 200
    data = json.loads(body)
    assert data["schema"] == PROACTIVE_SCHEMA
    assert data["readonly"] is True
    assert data["authority"] == "desktop"
    actions = [s["action"] for s in data["suggestions"]]
    assert "reconnect_receiver" in actions

    status, body, _ctype = gw.dispatch(
        "POST", "/proactive", headers={"Authorization": f"Bearer {token}"})
    assert status == 405


def test_health_lists_proactive_endpoint():
    gw = DeviceGateway(host="127.0.0.1", port=0)
    status, body, _ctype = gw.dispatch("GET", "/health")
    assert status == 200
    data = json.loads(body)
    assert data["proactive"]["schema"] == PROACTIVE_SCHEMA
    assert data["proactive"]["readonly"] is True
