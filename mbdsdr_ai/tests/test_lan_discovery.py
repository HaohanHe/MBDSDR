# SPDX-License-Identifier: MIT
"""局域网无感发现（UDP 应答器）测试：真实回环 UDP，无外网、无硬件。"""
import json
import socket
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from mbdsdr_ai.lan_discovery import (  # noqa: E402
    PROBE_BYTES,
    SERVICE_NAME,
    GatewayDiscoveryResponder,
    build_discovery_reply,
    parse_discovery_probe,
)


def test_reply_has_no_secret_fields():
    raw = build_discovery_reply(http_port=8771, name="测试电脑")
    data = json.loads(raw.decode("utf-8"))
    assert data["service"] == SERVICE_NAME
    assert data["http_port"] == 8771
    assert data["name"] == "测试电脑"
    joined = json.dumps(data, ensure_ascii=False).lower()
    for banned in ("code", "token", "secret", "pairing"):
        assert banned not in joined


def test_probe_parser_strict():
    assert parse_discovery_probe(PROBE_BYTES) is True
    assert parse_discovery_probe(b"  MBDSDR_DISCOVER_V1\r\n") is True
    assert parse_discovery_probe(b"MBDSDR_DISCOVER_V2") is False
    assert parse_discovery_probe(b"") is False


def _probe(port: int, payload: bytes = PROBE_BYTES, timeout: float = 1.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(payload, ("127.0.0.1", port))
        data, addr = s.recvfrom(1024)
        return data, addr
    finally:
        s.close()


def test_responder_replies_over_loopback_and_ignores_other_data():
    resp = GatewayDiscoveryResponder(http_port=8771, name="MBDSDR Desktop", bind_host="127.0.0.1", port=0)
    port = resp.start()
    try:
        data, addr = _probe(port)
        assert addr[0] == "127.0.0.1"
        reply = json.loads(data.decode("utf-8"))
        assert reply["service"] == SERVICE_NAME
        assert reply["http_port"] == 8771
        assert reply["pair_path"] == "/pair"
        # 非约定探针不应答（超时即符合预期）
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.25)
        try:
            s.sendto(b"HELLO", ("127.0.0.1", port))
            try:
                got, _ = s.recvfrom(512)
                raise AssertionError(f"unexpected reply: {got!r}")
            except socket.timeout:
                pass
        finally:
            s.close()
    finally:
        resp.stop()


def test_gateway_starts_discovery_only_when_lan_allowed_and_stops_with_it():
    from mbdsdr_ai.device_gateway import DeviceGateway

    gw = DeviceGateway(host="127.0.0.1", port=0, allow_lan=True, discovery_port=0)
    gw.start()
    try:
        assert gw.discovery is not None
        dport = gw.discovery.port
        assert dport > 0
        data, _ = _probe(dport)
        reply = json.loads(data.decode("utf-8"))
        assert reply["http_port"] == gw.port
        assert "code" not in reply and "token" not in reply
    finally:
        assert gw.stop() is True
    assert gw.discovery is None

    gw2 = DeviceGateway(host="127.0.0.1", port=0, allow_lan=False, discovery_port=0)
    gw2.start()
    try:
        assert gw2.discovery is None
    finally:
        gw2.stop()
