# SPDX-License-Identifier: MIT
"""可插拔传输层：HTTP 与 BLE 同帧接口；BLE 分片/CRC/乱序/重连用 mock 真跑。"""
import itertools
import json
import os
import sys
import time
import uuid

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry  # noqa: E402
from mbdsdr_ai.device_transport import (  # noqa: E402
    BLE_GATT_SPEC,
    BLE_SERVICE_UUID,
    BLE_UUID_COMMAND_RX,
    BLE_UUID_POSE_TX,
    BLE_UUID_RECEIPT_TX,
    BLE_UUID_TIME_SYNC,
    FLAG_FRAGMENTED,
    TYPE_COMMAND,
    TYPE_POSE,
    TYPE_RECEIPT,
    BleFrameTransport,
    Frame,
    FrameDecoder,
    FrameTransport,
    HttpFrameTransport,
    MockBleBackend,
    ReconnectPolicy,
    TransportProtocolError,
    command_from_frame,
    decode_packet,
    encode_frame,
    frame_age_ms,
    frame_for_command,
    frame_for_pose,
    is_frame_stale,
    reconnect,
)

OPERATOR = "op-ble-test"


def _gw():
    tokens = (f"tok-{i}" for i in itertools.count(1))
    registry = PairingRegistry(
        code_factory=lambda: "123456",
        token_factory=lambda: next(tokens),
    )
    return DeviceGateway(registry=registry,
                         command_operator_token=OPERATOR)


def _pair(gw, role="headset"):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": role,
                    "role": role}).encode())
    assert status == 200
    return json.loads(raw)


# ---------------------------------------------------------------- GATT/帧

def test_gatt_uuids_are_valid_and_complete():
    values = [BLE_SERVICE_UUID, BLE_UUID_COMMAND_RX, BLE_UUID_RECEIPT_TX,
              BLE_UUID_POSE_TX, BLE_UUID_TIME_SYNC]
    assert len(set(values)) == len(values)
    for value in values:
        assert uuid.UUID(value).version == 4
    spec = BLE_GATT_SPEC["characteristics"]
    assert set(spec) == set(values[1:])
    assert "write" in spec[BLE_UUID_COMMAND_RX]["properties"]
    assert "notify" in spec[BLE_UUID_RECEIPT_TX]["properties"]


def test_frame_fragmentation_round_trip_with_out_of_order_chunks():
    payload = bytes(range(256)) * 2
    frame = Frame(type=TYPE_COMMAND, seq=7, timestamp_ms=1_700_000_000_000,
                  payload=payload)
    packets = encode_frame(frame, mtu=40)
    assert len(packets) > 1
    assert decode_packet(packets[0]).flags & FLAG_FRAGMENTED

    decoder = FrameDecoder()
    rebuilt = None
    for packet in reversed(packets):  # 乱序到达
        rebuilt = decoder.feed(packet) or rebuilt
    assert rebuilt is not None
    assert rebuilt.payload == payload
    assert rebuilt.type == TYPE_COMMAND and rebuilt.seq == 7
    assert rebuilt.timestamp_ms == frame.timestamp_ms


def test_crc_and_magic_errors_are_visible():
    frame = Frame(type=TYPE_COMMAND, seq=1, timestamp_ms=1,
                  payload=b"hello")
    packet = bytearray(encode_frame(frame, mtu=64)[0])
    packet[-1] ^= 0xFF
    with pytest.raises(TransportProtocolError, match="CRC32"):
        decode_packet(bytes(packet))

    corrupt = bytearray(encode_frame(frame, mtu=64)[0])
    corrupt[0] = 0x00
    with pytest.raises(TransportProtocolError, match="CRC32"):
        decode_packet(bytes(corrupt))


def test_duplicate_fragment_and_duplicate_frame_are_ignored():
    frame = Frame(type=TYPE_POSE, seq=3, timestamp_ms=42,
                  payload=b"x" * 200)
    packets = encode_frame(frame, mtu=40)
    decoder = FrameDecoder()
    assert decoder.feed(packets[0]) is None
    assert decoder.feed(packets[0]) is None  # 重复片
    assert decoder.duplicate_packets == 1
    rebuilt = None
    for packet in packets[1:]:
        rebuilt = decoder.feed(packet) or rebuilt
    assert rebuilt is not None and rebuilt.payload == frame.payload
    assert decoder.feed(packets[0]) is None  # 整帧重复
    assert decoder.duplicate_frames == 1


def test_incomplete_reassembly_expires():
    now = [0]
    frame = Frame(type=TYPE_COMMAND, seq=9, timestamp_ms=1,
                  payload=b"y" * 100)
    packets = encode_frame(frame, mtu=40)
    decoder = FrameDecoder(clock_ms=lambda: now[0],
                           reassembly_timeout_ms=100)
    now[0] = 1_000
    assert decoder.feed(packets[0]) is None
    now[0] = 2_000
    assert decoder.expire() == 1
    assert decoder.dropped_incomplete == 1


def test_mtu_too_small_is_rejected():
    with pytest.raises(TransportProtocolError, match="MTU"):
        encode_frame(Frame(type=TYPE_COMMAND, seq=1, timestamp_ms=1,
                           payload=b"x"), mtu=10)


def test_frame_timestamp_age_and_staleness():
    frame = Frame(type=TYPE_POSE, seq=1, timestamp_ms=1_000, payload=b"{}")
    assert frame_age_ms(frame, 61_000) == 60_000
    assert is_frame_stale(frame, max_age_ms=60_000, now_ms_value=61_001) is True
    assert is_frame_stale(frame, max_age_ms=60_000, now_ms_value=60_999) is False


# ---------------------------------------------------------------- BLE 传输

def test_ble_transport_round_trip_both_directions():
    a = MockBleBackend(mtu=40)
    b = MockBleBackend(mtu=40)
    a.pair(b)
    tx = BleFrameTransport(a)
    rx = BleFrameTransport(b)
    tx.open()
    rx.open()
    assert isinstance(tx, FrameTransport) and isinstance(rx, FrameTransport)
    assert tx.kind == "ble" and rx.kind == "ble"

    command = {
        "schema": "mbdsdr.display-command/1",
        "cmd_id": "ble-cmd-1",
        "seq": 4,
        "primitive": "panel",
        "payload": {"panel_id": "p-1", "title": "BLE"},
        "issued_unix": time.time(),
        "ttl_ms": 5_000,
    }
    tx.send_frame(frame_for_command(command))
    got = rx.recv_frame(timeout_s=0.5)
    assert got is not None
    assert command_from_frame(got)["cmd_id"] == "ble-cmd-1"
    assert command_from_frame(got)["payload"]["title"] == "BLE"

    pose = {"schema": "sky-pose/1", "seq": 5, "t_utc": time.time(),
            "az_deg": 10.0, "alt_deg": 20.0}
    rx.send_frame(frame_for_pose(pose))
    back = tx.recv_frame(timeout_s=0.5)
    assert back is not None and back.type == TYPE_POSE
    assert json.loads(back.payload)["az_deg"] == 10.0


def test_reconnect_backoff_with_mock_backend():
    backend = MockBleBackend()
    backend.connect_failures = 2
    transport = BleFrameTransport(backend)
    sleeps = []
    result = reconnect(transport, ReconnectPolicy(max_attempts=5),
                       sleep=sleeps.append)
    assert result["ok"] is True
    assert result["attempts"] == 3
    assert sleeps == [0.25, 0.5]
    assert transport.connected is True


def test_reconnect_exhaustion_reports_failure():
    backend = MockBleBackend()
    backend.connect_failures = 10
    transport = BleFrameTransport(backend)
    sleeps = []
    result = reconnect(transport, ReconnectPolicy(max_attempts=3),
                       sleep=sleeps.append)
    assert result["ok"] is False
    assert result["attempts"] == 3
    assert "mock BLE" in result["error"]
    assert sleeps == [0.25, 0.5]


# ---------------------------------------------------------------- HTTP 同接口

def test_http_transport_round_trip_same_frame_semantics():
    gw = _gw()
    headset = _pair(gw, role="headset")
    base = gw.start()
    try:
        agent = HttpFrameTransport(base, operator_token=OPERATOR)
        viewer = HttpFrameTransport(base, device_token=headset["token"])
        agent.open()
        viewer.open()
        assert isinstance(agent, FrameTransport) and agent.kind == "http"

        command = {
            "schema": "mbdsdr.display-command/1",
            "cmd_id": "http-cmd-1",
            "primitive": "label",
            "payload": {"text": "同接口"},
            "issued_unix": time.time(),
            "ttl_ms": 5_000,
        }
        agent.send_frame(frame_for_command(command))
        got = viewer.recv_frame(timeout_s=0.2)
        assert got is not None
        assert command_from_frame(got)["payload"]["text"] == "同接口"

        ack = {"cmd_id": "http-cmd-1", "status": "applied", "reason": ""}
        viewer.send_frame(Frame(type=TYPE_RECEIPT, seq=1,
                                timestamp_ms=int(time.time() * 1000),
                                payload=json.dumps(ack).encode()))
        state = gw.command_channel.status("http-cmd-1")
        assert state["receipts"][0]["status"] == "applied"
        assert state["receipts"][0]["device_id"] == headset["device"]["id"]
    finally:
        gw.stop()


def test_http_and_ble_share_method_contract():
    expected = {"open", "send_frame", "recv_frame", "close"}
    for cls in (HttpFrameTransport, BleFrameTransport):
        assert expected.issubset(set(dir(cls)))
        assert issubclass(cls, FrameTransport)
