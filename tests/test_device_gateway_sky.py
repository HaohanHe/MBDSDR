# SPDX-License-Identifier: MIT
"""P2-06：GET /sky 只读契约与浏览器 CORS。"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry

_DIALOG = open(os.path.join(_ROOT, "desktop", "device_gateway_dialog.py"),
               encoding="utf-8").read()
assert "sky_provider=self._sky_provider" in _DIALOG
assert "sky_provider: Optional" in _DIALOG


def _gateway(provider=None):
    registry = PairingRegistry(
        code_factory=lambda: "123456",
        token_factory=lambda: "tok-sky-1")
    return DeviceGateway(registry=registry, sky_provider=provider)


def _pair(gw):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": "浏览器",
                    "role": "handheld"}).encode())
    assert status == 200
    return json.loads(raw)["token"]


def _get(gw, path, token=None, method="GET"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    status, raw, ctype = gw.dispatch(method, path, b"", headers)
    return status, json.loads(raw), ctype


def test_sky_requires_pairing_and_is_get_only():
    gw = _gateway(lambda: {"ok": True})
    assert _get(gw, "/sky")[0] == 401
    token = _pair(gw)
    assert _get(gw, "/sky", token, method="POST")[0] == 405


def test_sky_returns_provider_snapshot_without_adding_write_surface():
    payload = {"ok": True, "schema": "mbdsdr.sky-view/1",
               "read_only": True, "stars": [], "objects": []}
    gw = _gateway(lambda: payload)
    token = _pair(gw)
    status, data, ctype = _get(gw, "/sky", token)
    assert status == 200 and data == payload
    assert ctype == "application/json"
    assert "start_recording" not in data and "set_frequency" not in data


def test_sky_missing_or_stale_provider_is_503_not_fake_data():
    gw = _gateway()
    token = _pair(gw)
    status, data, _ = _get(gw, "/sky", token)
    assert status == 503 and data["error"] == "sky_unavailable"

    gw = _gateway(lambda: None)
    token = _pair(gw)
    assert _get(gw, "/sky", token)[0] == 503


def test_sky_provider_failure_and_bad_shape_are_visible():
    def boom():
        raise RuntimeError("snapshot failed")
    gw = _gateway(boom)
    token = _pair(gw)
    status, data, _ = _get(gw, "/sky", token)
    assert status == 500 and data["error"] == "sky_failed"
    assert "snapshot failed" in data["reason"]

    gw = _gateway(lambda: [])
    token = _pair(gw)
    status, data, _ = _get(gw, "/sky", token)
    assert status == 500 and data["error"] == "sky_bad_shape"


def test_health_advertises_sky_only_when_provider_exists():
    assert _get(_gateway(), "/health")[1]["sky_view"] is False
    assert _get(_gateway(lambda: {"ok": True}), "/health")[1]["sky_view"] is True


def test_browser_preflight_and_cors_headers():
    gw = _gateway(lambda: {"ok": True})
    base = gw.start()
    try:
        request = urllib.request.Request(
            base + "sky", method="OPTIONS",
            headers={"Origin": "https://viewer.example",
                     "Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": "authorization"})
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 204
            assert response.headers["Access-Control-Allow-Origin"] == "*"
            assert "Authorization" in response.headers[
                "Access-Control-Allow-Headers"]

        token = _pair(gw)
        request = urllib.request.Request(
            base + "sky", headers={"Authorization": f"Bearer {token}",
                                   "Origin": "https://viewer.example"})
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.headers["Access-Control-Allow-Origin"] == "*"
            assert json.loads(response.read())["ok"] is True
    finally:
        gw.stop()
