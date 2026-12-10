# SPDX-License-Identifier: MIT
"""Phone bridge: capture upload route + Agent read-side tools (synthetic frames)."""
import base64
import hashlib
import io
import json
import time

from PIL import Image

from mbdsdr_ai.core.mcp_server import _TOOL_DOMAIN, _build_tool_table
from mbdsdr_ai.device_gateway import DeviceGateway
from mbdsdr_ai.phone_bridge_tools import (PHONE_BRIDGE_DOMAIN, PHONE_BRIDGE_TOOLS,
                                          PhoneBridgeTools)
from mbdsdr_ai.tx_guard import issue_confirmation


def _jpeg():
    image = Image.new("RGB", (96, 72), (12, 34, 56))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=80)
    return buffer.getvalue()


def _capture_payload(frame_id, raw, now=None):
    return {
        "schema": "mbdsdr.camera-capture/1",
        "frame_id": frame_id,
        "captured_at_utc": time.time() if now is None else now,
        "time_basis": "app_clock_mid_take_picture",
        "capture_window_ms": 120.0,
        "timestamp_uncertainty_ms": 60.0,
        "camera": {
            "name": "system-camera",
            "lens_direction": "unknown",
            "lens_type": "unknown",
            "sensor_orientation_deg": None,
        },
        "lens": {
            "scene": "standard",
            "requested_zoom": 1.0,
            "applied_zoom": 1.0,
            "min_zoom": 1.0,
            "max_zoom": 1.0,
            "zoom_readback": False,
            "optical_confirmed": False,
        },
        "image": {
            "mime": "image/jpeg",
            "encoding": "base64",
            "width_px": 96,
            "height_px": 72,
            "source_width_px": 96,
            "source_height_px": 72,
            "byte_length": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "downscaled": False,
            "jpeg_quality": 80,
            "data": base64.b64encode(raw).decode("ascii"),
        },
    }


def _pair(gw):
    status, body, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": gw.registry.code, "device_name": "phone",
                    "role": "lens"}).encode("utf-8"), {})
    assert status == 200, body
    paired = json.loads(body)
    return paired["device"]["id"], paired["token"]


def _upload(gw, token, frame_id, raw):
    payload = {"schema": "mbdsdr.camera-capture/1",
               "capture": _capture_payload(frame_id, raw)}
    return gw.dispatch("POST", "/capture",
                       json.dumps(payload).encode("utf-8"),
                       {"Authorization": f"Bearer {token}"})


def _imu(device_id):
    return {
        "schema": "mbdsdr.sensor-imu/1",
        "device_id": device_id,
        "timestamp": time.time(),
        "accel": [0, 0, 9.80665],
        "gyro": [0, 0, 0],
        "mag": [0, 25, 0],
        "axis_frame": "android_device",
        "calibration": {"accelerometer": True, "gyroscope": True,
                        "magnetometer": True},
    }


def test_capture_route_stores_frame_and_operator_can_read(tmp_path):
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    raw = _jpeg()
    status, body, _ = _upload(gw, token, "frame-1", raw)
    assert status == 200, body

    operator = {"Authorization": f"Bearer {gw.command_operator_token}"}
    status, body, _ = gw.dispatch("GET", "/captures?limit=4", b"", operator)
    assert status == 200
    captures = json.loads(body)["captures"]
    assert captures[0]["frame_id"] == "frame-1"
    assert captures[0]["device_id"] == device_id
    assert captures[0]["image"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert b'"data"' not in body

    status, fetched, mime = gw.dispatch("GET", "/captures/frame-1", b"", operator)
    assert status == 200 and fetched == raw and "jpeg" in mime

    # operator 不能冒充设备上传。
    status, _, _ = _upload(gw, gw.command_operator_token, "frame-2", raw)
    assert status == 401


def test_operator_can_read_sensors_but_not_write(tmp_path):
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    status, _, _ = gw.dispatch(
        "POST", "/sensor/imu", json.dumps(_imu(device_id)).encode("utf-8"),
        {"Authorization": f"Bearer {token}"})
    assert status == 200
    operator = {"Authorization": f"Bearer {gw.command_operator_token}"}
    status, body, _ = gw.dispatch("GET", "/sensors", b"", operator)
    assert status == 200
    assert json.loads(body)["devices"][0]["device_id"] == device_id


def test_phone_tools_list_and_gated_fetch(tmp_path):
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    raw = _jpeg()
    assert _upload(gw, token, "frame-9", raw)[0] == 200
    gw.dispatch("POST", "/sensor/imu", json.dumps(_imu(device_id)).encode("utf-8"),
                {"Authorization": f"Bearer {token}"})

    tools = PhoneBridgeTools(gateway_url=gw.start(),
                             operator_token=gw.command_operator_token)
    try:
        snapshot = tools.snapshot()
        assert snapshot["http_status"] == 200
        assert snapshot["devices"][0]["fresh"] is True

        listed = tools.list_captures(4)
        assert listed["http_status"] == 200
        assert listed["captures"][0]["frame_id"] == "frame-9"

        gated = tools.fetch_tool({"frame_id": "frame-9",
                                  "output_dir": str(tmp_path)})
        assert not gated.success and gated.data["gated"] is True

        args = {"frame_id": "frame-9", "output_dir": str(tmp_path)}
        token_v = issue_confirmation("phone_capture_fetch", args)
        fetched = tools.fetch_tool({**args, "confirm_token": token_v})
        assert fetched.success, fetched.data
        target = tmp_path / "frame-9.jpg"
        assert target.read_bytes() == raw
    finally:
        gw.stop()


def test_phone_tools_are_registered_in_one_domain():
    table = {t["name"]: t for t in _build_tool_table()}
    for name in PHONE_BRIDGE_TOOLS:
        assert name in table
        assert _TOOL_DOMAIN[name] == PHONE_BRIDGE_DOMAIN
    assert table["phone_capture_fetch"]["write"] is True
    assert table["phone_sensor_snapshot"]["write"] is False


def test_capture_keeps_optional_exif_optics_without_claiming_calibration():
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    raw = _jpeg()
    capture = _capture_payload("frame-optics", raw)
    capture["camera"].update({
        "focal_length_mm": 4.25,
        "focal_length_35mm": 26,
        "horizontal_fov_deg": 67.3,
        "fov_source": "exif_35mm_equivalent",
        "fov_calibrated": False,
    })
    status, body, _ = gw.dispatch(
        "POST", "/capture",
        json.dumps({"schema": "mbdsdr.camera-capture/1",
                    "capture": capture}).encode("utf-8"),
        {"Authorization": f"Bearer {token}"})
    assert status == 200, body

    meta = gw.recent_captures(1)[0]
    camera = meta["camera"]
    assert camera["focal_length_mm"] == 4.25
    assert camera["focal_length_35mm"] == 26
    assert camera["horizontal_fov_deg"] == 67.3
    assert camera["fov_source"] == "exif_35mm_equivalent"
    assert camera["fov_calibrated"] is False


def test_capture_without_optics_reports_unavailable_instead_of_guessing():
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    raw = _jpeg()
    status, body, _ = _upload(gw, token, "frame-no-optics", raw)
    assert status == 200, body

    camera = gw.recent_captures(1)[0]["camera"]
    assert camera["focal_length_mm"] is None
    assert camera["focal_length_35mm"] is None
    assert camera["horizontal_fov_deg"] is None
    assert camera["fov_source"] == "unavailable"
    assert camera["fov_calibrated"] is False


def test_capture_rejects_inconsistent_fov_source():
    gw = DeviceGateway()
    device_id, token = _pair(gw)
    raw = _jpeg()
    capture = _capture_payload("frame-bad-fov", raw)
    capture["camera"].update({
        "horizontal_fov_deg": 67.3,
        "fov_source": "unavailable",
    })
    status, body, _ = gw.dispatch(
        "POST", "/capture",
        json.dumps({"schema": "mbdsdr.camera-capture/1",
                    "capture": capture}).encode("utf-8"),
        {"Authorization": f"Bearer {token}"})
    assert status == 400, body
    assert "一致" in json.loads(body)["reason"]
