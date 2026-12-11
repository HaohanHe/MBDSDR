# SPDX-License-Identifier: MIT
"""Authenticated raw sensor ingestion and sanitized snapshot contract."""
import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import mbdsdr_ai.device_gateway as gateway_module  # noqa: E402
from mbdsdr_ai.device_gateway import (  # noqa: E402
    DeviceGateway,
    build_desktop_status_provider,
    build_station_panorama_provider,
    build_station_passes_provider,
)


def _request(gw, method, path, payload=None, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    status, raw, _ = gw.dispatch(method, path, body, headers)
    return status, json.loads(raw)


def _pair(gw, role="lens", name="phone"):
    status, data = _request(gw, "POST", "/pair", {
        "code": gw.registry.code,
        "device_name": name,
        "role": role,
    })
    assert status == 200, data
    return data


def _calibration(magnetometer=True):
    return {
        "accelerometer": True,
        "gyroscope": True,
        "magnetometer": magnetometer,
    }


def _imu(device_id, timestamp=None, **overrides):
    payload = {
        "schema": "mbdsdr.sensor-imu/1",
        "device_id": device_id,
        "timestamp": time.time() if timestamp is None else timestamp,
        "accel": [0, 0, 9.80665],
        "gyro": [0, 0, 0],
        "mag": [0, 25, 0],
        "axis_frame": "android_device",
        "calibration": _calibration(),
    }
    payload.update(overrides)
    return payload


def _pose(device_id, timestamp=None, **overrides):
    payload = {
        "schema": "mbdsdr.sensor-pose/1",
        "device_id": device_id,
        "timestamp": time.time() if timestamp is None else timestamp,
        "quaternion": [1, 0, 0, 0],
        "axis_frame": "android_device",
        "world_frame": "enu",
        "position_enu": [1, 2, 3],
        "magnetic_declination_deg": None,
        "calibration": _calibration(),
    }
    payload.update(overrides)
    return payload


class _FakeGNSSReader:
    def __init__(self, fix):
        self.fix = fix
        self.started = None
        self.stopped = False

    def start(self, port, baudrate):
        self.started = (port, baudrate)
        return True

    def stop(self):
        self.stopped = True

    def is_connected(self):
        return True

    def get_fix(self):
        return dict(self.fix)


def test_serial_gnss_drives_station_and_sanitized_status(monkeypatch):
    fix = {
        "source": "real",
        "latitude": 43.78684,
        "longitude": 126.62899,
        "altitude_m": 214.1,
        "satellites": 13,
        "hdop": 1.8,
        "fix_quality": 1,
        "timestamp": time.time(),
    }
    reader = _FakeGNSSReader(fix)
    monkeypatch.setattr(gateway_module, "SerialGNSSReader", lambda: reader)

    gnss = gateway_module.build_serial_gnss_runtime("COM3", 9600)
    assert reader.started == ("COM3", 9600)
    station = gnss["station"]
    status_source = gnss["runtime_sources_provider"]

    assert station() == (43.78684, 126.62899, 214.1)
    status = build_desktop_status_provider(
        station, runtime_sources_provider=status_source,
        site_source="gnss")()
    snapshot = status
    assert snapshot["station"]["lat_deg"] == 43.78684
    assert snapshot["station"]["source_kind"] == "gnss"
    assert snapshot["gnss"]["connected"] is True
    assert snapshot["gnss"]["fix"] is True
    assert snapshot["gnss"]["port"] == "COM3"
    assert snapshot["gnss"]["satellites"] == 13
    assert snapshot["gnss"]["hdop"] == 1.8
    assert "lat_deg" not in snapshot["gnss"]
    assert "lon_deg" not in snapshot["gnss"]


def test_status_station_source_kind_is_strict_three_state():
    """/status 的站址来源与 /panorama 同口径：手填不能被读成 GNSS 定位。"""
    station = lambda: (43.78684, 126.62899, 214.1)  # noqa: E731

    for declared, expected in (("gnss", "gnss"),
                               (" MANUAL ", "manual"),
                               ("preview", "none"),
                               ("", "none")):
        status = build_desktop_status_provider(
            station, site_source=declared)()
        assert status["station"]["source_kind"] == expected

    # 没有来源入口（老调用点）一律 none：默认值不能是 gnss。
    assert build_desktop_status_provider(station)()["station"]["source_kind"] \
        == "none"
    # 站址缺失时不给 source_kind，避免「没有站址但有来源」这种半截信封。
    missing = build_desktop_status_provider(
        lambda: (None, None, None), site_source="gnss")()
    assert missing["station"] is None
    assert "station" in missing["missing"]


def test_site_source_provider_is_reread_on_every_request():
    """运行中切换站址来源必须立刻反映，不能停在网关启动那一刻。"""
    station = lambda: (43.78684, 126.62899, 214.1)  # noqa: E731
    kind = {"value": "manual"}

    panorama = build_station_panorama_provider(
        station, site_source=lambda: kind["value"])
    assert panorama()["site"]["source_kind"] == "manual"
    kind["value"] = "gnss"
    assert panorama()["site"]["source_kind"] == "gnss"

    status = build_desktop_status_provider(station, site_source=lambda: kind["value"])
    assert status()["station"]["source_kind"] == "gnss"
    kind["value"] = "config"          # 不认识的值 → none，不冒充
    assert status()["station"]["source_kind"] == "none"
    assert panorama()["site"]["source_kind"] == "none"

    def boom():
        raise RuntimeError("读不到来源")

    assert build_desktop_status_provider(
        station, site_source=boom)()["station"]["source_kind"] == "none"


def test_panorama_snapshot_uses_real_site_and_marks_missing_weather():
    data = gateway_module._panorama_now(
        43.78684, 126.62899, 214.1, False, site_note="GNSS COM3",
        site_source="gnss")

    assert data["schema"] == "mbdsdr.sky-panorama/1"
    assert data["site"]["lat_deg"] == 43.78684
    assert data["site"]["lon_deg"] == 126.62899
    assert data["site"]["alt_m"] == 214.1
    assert data["site"]["source"] == "GNSS COM3"
    # 新客户端只认严格三态；说明文字保留在 source 里做兼容，不参与判断。
    assert data["site"]["source_kind"] == "gnss"
    assert isinstance(data["sun"]["alt_deg"], float)
    assert data["weather"]["known"] is False
    assert data["tonight"]["index"]["known"] is False
    assert "cloud_cover" in data["missing"]
    assert "kp_index" in data["missing"]
    assert data["visible"]["total"] >= 0


def test_panorama_report_and_visible_share_simulated_jd(monkeypatch):
    import mbdsdr_ai.new_spacetime as spacetime
    import mbdsdr_ai.sky_resolver as sky_resolver
    import mbdsdr_ai.sky_tools as sky_tools

    jd = 2461000.25

    class _Engine:
        def tick(self):
            return None

        def now_jd(self):
            return jd

    captured = {}

    def _fake_build(lat, lon, **kwargs):
        captured.update(kwargs)
        return {"site": {}, "missing": [], "weather": {}, "space_weather": {}}

    def _fake_visible(lat, lon, **kwargs):
        captured["visible_when_unix"] = kwargs["when_unix"]
        return {"total": 0, "counts": {}, "objects": [], "notes": []}

    monkeypatch.setattr(spacetime, "get_time_engine", lambda: _Engine())
    monkeypatch.setattr(sky_tools, "build_panorama", _fake_build)
    monkeypatch.setattr(sky_resolver, "visible_objects", _fake_visible)

    data = gateway_module._panorama_now(
        10.0, 20.0, 30.0, False, site_note="模拟站")
    expected = spacetime.jd_to_utc(jd)
    assert captured["at"] == expected
    assert captured["jd"] == jd
    assert captured["visible_when_unix"] == expected.timestamp()
    assert data["site"]["source"] == "模拟站"
    # 没声明来源就不猜：默认 none（头显显示「来源未知」）。
    assert data["site"]["source_kind"] == "none"


def test_site_source_kind_is_normalized_and_never_fakes_gnss():
    assert gateway_module._normalize_site_source_kind("GNSS") == "gnss"
    assert gateway_module._normalize_site_source_kind(" manual ") == "manual"
    assert gateway_module._normalize_site_source_kind("none") == "none"
    assert gateway_module._normalize_site_source_kind("桌面权威端") == "none"
    assert gateway_module._normalize_site_source_kind(None) == "none"


def test_missing_gnss_fix_never_falls_back_to_default_station(monkeypatch):
    empty = {
        "source": "none", "latitude": None, "longitude": None,
        "altitude_m": None, "satellites": None, "hdop": None,
        "fix_quality": 0, "timestamp": None,
    }
    reader = _FakeGNSSReader(empty)
    monkeypatch.setattr(gateway_module, "SerialGNSSReader", lambda: reader)
    gnss = gateway_module.build_serial_gnss_runtime("COM3", 9600)

    panorama = build_station_panorama_provider(gnss["station"])
    try:
        panorama()
    except RuntimeError as exc:
        assert "未配置站址" in str(exc)
    else:
        raise AssertionError("缺 GNSS fix 时 /panorama 必须失败，不能回退示例站")


def test_station_passes_use_gnss_site_and_missing_fix_fails(monkeypatch):
    seen = []

    def fake_compute(tle_file, **kwargs):
        seen.append((tle_file, kwargs))
        return {"station": {
            "lat_deg": kwargs["lat"], "lon_deg": kwargs["lon"],
            "alt_m": kwargs["alt_m"]}, "passes": []}

    monkeypatch.setattr(gateway_module, "_compute_passes_payload", fake_compute)
    site = {"value": (45.0, 120.0, 214.0)}
    provider = build_station_passes_provider(
        "demo.tle", lambda: site["value"], hours=36.0)

    data = provider()
    assert data["station"] == {"lat_deg": 45.0, "lon_deg": 120.0,
                               "alt_m": 214.0}
    assert seen[0][0] == "demo.tle"
    assert seen[0][1]["hours_v"] == 36.0

    site["value"] = (None, None, None)
    try:
        provider()
    except RuntimeError as exc:
        assert "未配置站址" in str(exc)
    else:
        raise AssertionError("缺 GNSS fix 时 /passes 不得回退默认站")
    assert len(seen) == 1, "缺站址时不得继续计算"


def test_fuse_without_pointing_module_returns_honest_invalid_envelope(monkeypatch):
    gateway = DeviceGateway()
    monkeypatch.setitem(sys.modules, "mbdsdr_ai.sky_pointing", None)

    result = gateway.fuse_now(now_utc=1_700_000_000.0)

    assert result["schema"] == "mbdsdr.pose-fusion/1"
    assert result["valid"] is False
    assert result["az_deg"] is None
    assert result["alt_deg"] is None
    assert result["reason"] == "fusion_unavailable"


def test_imu_ingestion_produces_fresh_pose_and_sanitized_snapshot():
    gw = DeviceGateway()
    paired = _pair(gw)
    device_id = paired["device"]["id"]
    token = paired["token"]

    status, data = _request(gw, "POST", "/sensor/imu", _imu(device_id), token)
    assert status == 200, data
    assert data["accepted"] is True
    assert data["device"]["fresh"] is True
    assert data["device"]["pose"]["source"] == "imu"
    assert data["device"]["pose"]["position_enu"] is None
    assert "orientation-only" in " ".join(data["device"]["notes"])

    status, snapshots = _request(gw, "GET", "/sensors", token=token)
    assert status == 200
    assert snapshots["devices"][0]["device_id"] == device_id
    raw = json.dumps(snapshots)
    assert token not in raw
    assert '"accel"' not in raw
    assert '"gyro"' not in raw
    assert '"mag"' not in raw


def test_phone_pose_preserves_position_and_calibration_boundary():
    gw = DeviceGateway()
    paired = _pair(gw, role="eyepiece", name="eyepiece")
    device_id = paired["device"]["id"]
    token = paired["token"]

    status, data = _request(
        gw, "POST", "/sensor/pose",
        _pose(device_id, calibration=_calibration(magnetometer=False)), token)
    assert status == 200, data
    pose = data["device"]["pose"]
    assert pose["source"] == "phone"
    assert pose["position_enu"] == [1, 2, 3]
    assert pose["high_confidence"] is False
    assert data["device"]["calibration"]["magnetometer"] is False

    pose_at = time.time() + 0.01
    status, data = _request(
        gw, "POST", "/sensor/pose",
        _pose(device_id, timestamp=pose_at,
             calibration=_calibration(magnetometer=True)), token)
    assert status == 200, data
    assert data["device"]["calibration"]["magnetometer"] is True
    assert data["device"]["pose"]["high_confidence"] is False

    imu_at = time.time() + 0.02
    status, data = _request(
        gw, "POST", "/sensor/imu",
        _imu(device_id, timestamp=imu_at), token)
    assert status == 200, data
    assert data["device"]["pose"]["high_confidence"] is True


def test_sensor_routes_require_auth_and_reject_bad_envelopes():
    gw = DeviceGateway()
    paired = _pair(gw)
    device_id = paired["device"]["id"]
    token = paired["token"]

    assert _request(gw, "POST", "/sensor/imu", _imu(device_id))[0] == 401
    assert _request(gw, "GET", "/sensors", token="wrong")[0] == 401
    assert _request(gw, "POST", "/sensor/imu",
                    _imu("other-device"), token)[0] == 400
    assert _request(gw, "POST", "/sensor/imu",
                    _imu(device_id, schema="wrong"), token)[0] == 400
    stale_at = time.time() - 301
    assert _request(gw, "POST", "/sensor/imu",
                    _imu(device_id, timestamp=stale_at), token)[0] == 400
    assert _request(gw, "POST", "/sensor/imu",
                    _imu(device_id, accel=None, gyro=None, mag=None), token)[0] == 400
    assert _request(gw, "POST", "/sensor/pose",
                    _pose(device_id, quaternion=[0, 0, 0, 0]), token)[0] == 400


def test_out_of_order_samples_are_rejected_without_replacing_pose():
    gw = DeviceGateway()
    paired = _pair(gw)
    device_id = paired["device"]["id"]
    token = paired["token"]
    now = time.time()

    assert _request(gw, "POST", "/sensor/imu", _imu(device_id, now), token)[0] == 200
    status, data = _request(
        gw, "POST", "/sensor/imu", _imu(device_id, now - 1), token)
    assert status == 400
    assert "out-of-order" in data["reason"]
