# SPDX-License-Identifier: MIT
"""多设备网关（M2 内核）：配对、角色、只读端点与位姿上报。

钉死的不变量：
1. 默认只绑回环；绑私有网段必须显式 allow_lan；公网/通配一律拒绝。
2. 未配对只能 `/health` 与 `/pair`；其余 401。
3. 角色不符 / 替别人上报 / 陈旧位姿 / 越界数值一律拒绝并给原因。
4. 没有任何写硬件端点；`/bridge/*` 这类写路径在本网关 404。
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.device_gateway import (  # noqa: E402
    DeviceGateway, PairingRegistry, SdrLeaseRegistry,
    build_desktop_spectrum_provider, build_desktop_status_provider,
    build_station_passes_provider,
    build_tle_passes_provider, parse_tle_groups,
)


def _registry(**kw):
    kw.setdefault("code_factory", lambda: "123456")
    tokens = iter(["tok-lens-1", "tok-eye-1", "tok-hand-1", "tok-head-1",
                   "tok-head-2"])
    kw.setdefault("token_factory", lambda: next(tokens))
    return PairingRegistry(**kw)


def _pair(gw, *, code="123456", name="手机A", role="lens"):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": code, "device_name": name,
                    "role": role}).encode())
    return status, json.loads(raw)


def _get(gw, path, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    status, raw, _ = gw.dispatch("GET", path, b"", headers)
    return status, json.loads(raw)


def _pose(gw, token, device_id, role="lens", **over):
    body = {
        "schema": "sky-pose/1",
        "source": device_id,
        "role": role,
        "t_utc": time.time(),
        "az_deg": 123.4,
        "alt_deg": 45.6,
        "accuracy_deg": 2.5,
        "roll_deg": 0.0,
        "fov_deg": 60.0,
    }
    body.update(over)
    status, raw, _ = gw.dispatch(
        "POST", "/pose", json.dumps(body).encode(),
        {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


# ---------------------------------------------------------------- 绑定地址

@pytest.mark.parametrize("bad", ["0.0.0.0", "::", "8.8.8.8", "example.com"])
def test_bind_rejects_wildcard_public_and_hostname(bad):
    with pytest.raises(ValueError):
        DeviceGateway(host=bad, allow_lan=True)


def test_private_bind_requires_explicit_allow_lan():
    with pytest.raises(ValueError):
        DeviceGateway(host="192.168.1.10")
    gw = DeviceGateway(host="192.168.1.10", allow_lan=True)
    assert gw.host == "192.168.1.10"
    assert DeviceGateway(host="127.0.0.1").host == "127.0.0.1"


# ---------------------------------------------------------------- 配对

def test_health_is_open_and_says_pairing_required():
    gw = DeviceGateway()
    status, d = _get(gw, "/health")
    assert status == 200
    assert d["pairing_required"] is True
    assert "lens" in d["roles"]


def test_wrong_code_and_lockout():
    gw = DeviceGateway(registry=_registry())
    for _ in range(4):
        status, d = _pair(gw, code="000000")
        assert status == 401 and d["code"] == "bad_code"
    status, d = _pair(gw, code="000000")
    assert status == 401
    # 第 6 次（含正确码）进入锁定
    status, d = _pair(gw, code="123456")
    assert status == 429 and d["code"] == "locked"


def test_pair_then_token_works_and_roster_lists_device():
    gw = DeviceGateway(registry=_registry(),
                       panorama_provider=lambda: {"ok": True, "schema": "x"})
    status, d = _pair(gw)
    assert status == 200 and d["ok"] is True
    token = d["token"]
    assert token == "tok-lens-1"
    assert d["device"]["role"] == "lens"

    status, roster = _get(gw, "/roster", token)
    assert status == 200
    assert roster["authority"] == "desktop"
    assert [x["role"] for x in roster["devices"]] == ["lens"]
    assert "token" not in json.dumps(roster)  # 名册不回传凭据

    status, pano = _get(gw, "/panorama", token)
    assert status == 200 and pano["ok"] is True


def test_unpaired_and_bad_token_are_401():
    gw = DeviceGateway(registry=_registry())
    status, d = _get(gw, "/roster")
    assert status == 401 and d["error"] == "unauthorized"
    status, d = _get(gw, "/roster", "nope")
    assert status == 401


def test_bad_role_and_empty_name_rejected():
    gw = DeviceGateway(registry=_registry())
    status, d = _pair(gw, role="admin")
    assert status == 401 and d["code"] == "bad_role"
    status, d = _pair(gw, name="   ")
    assert status == 401 and d["code"] == "bad_name"


def test_token_expiry_and_revoke():
    now = [1000.0]
    reg = _registry(now=lambda: now[0], token_ttl_s=10.0)
    gw = DeviceGateway(registry=reg)
    status, d = _pair(gw)
    assert status == 200
    token = d["token"]
    now[0] += 11.0
    status, _ = _get(gw, "/roster", token)
    assert status == 401
    # 重新配一个并主动吊销
    now[0] += 1.0
    status, d = _pair(gw)
    assert status == 200
    assert reg.revoke(d["token"]) is True
    status, _ = _get(gw, "/roster", d["token"])
    assert status == 401


# ---------------------------------------------------------------- 全景/只读

def test_panorama_without_provider_is_503_not_fake_data():
    gw = DeviceGateway(registry=_registry())
    _, d = _pair(gw)
    status, pano = _get(gw, "/panorama", d["token"])
    assert status == 503
    assert pano["error"] == "panorama_unavailable"
    assert "ok" not in pano or pano.get("ok") is False


def test_provider_exception_is_visible_not_swallowed():
    def boom():
        raise RuntimeError("上游断网")

    gw = DeviceGateway(registry=_registry(), panorama_provider=boom)
    _, d = _pair(gw)
    status, pano = _get(gw, "/panorama", d["token"])
    assert status == 500
    assert "上游断网" in pano["reason"]


def test_no_write_endpoints_exist():
    """配对设备对所有写硬件/改站址路径一律 404——不是逐条鉴权，是根本没端点。"""
    gw = DeviceGateway(registry=_registry())
    _, d = _pair(gw)
    headers = {"Authorization": f"Bearer {d['token']}"}
    attempts = [
        ("POST", "/bridge/invokeTool"),
        ("POST", "/tune"),
        ("POST", "/set_frequency"),
        ("POST", "/gain"),
        ("POST", "/record/start"),
        ("PUT", "/station"),
        ("POST", "/transmit"),
        ("POST", "/sdr/tune"),
        ("POST", "/sdr/gain"),
        ("POST", "/sdr/start"),
        ("POST", "/sdr/stop"),
    ]
    for method, path in attempts:
        status, body, _ = gw.dispatch(method, path, b"{}", headers)
        assert status == 404, f"{method} {path} 不应存在（收到 {status}）"
        assert json.loads(body)["error"] == "not_found"


# ---------------------------------------------------------------- 位姿

def test_pose_requires_lens_or_eyepiece_role():
    gw = DeviceGateway(registry=_registry())
    _, h = _pair(gw, name="手持", role="handheld")
    status, d = _pose(gw, h["token"], h["device"]["id"], role="handheld")
    assert status == 403
    assert "只读" in d["reason"]


def test_pose_validates_source_schema_and_values():
    gw = DeviceGateway(registry=_registry())
    _, d = _pair(gw)
    token, dev = d["token"], d["device"]["id"]
    cases = [
        ({"schema": "bad"}, 400),
        ({"source": "dev-someone-else"}, 403),
        ({"t_utc": time.time() - 1000}, 400),
        ({"az_deg": 360}, 400),
        ({"alt_deg": 91}, 400),
        ({"accuracy_deg": 0}, 400),
        ({"fov_deg": 181}, 400),
    ]
    for override, expect in cases:
        status, body = _pose(gw, token, dev, **override)
        assert status == expect, (override, status, body)


def test_pose_accepts_and_latest_per_device_replaces():
    gw = DeviceGateway(registry=_registry())
    _, lens = _pair(gw, name="镜头", role="lens")
    _, eye = _pair(gw, name="目镜", role="eyepiece")
    status, d = _pose(gw, lens["token"], lens["device"]["id"], role="lens")
    assert status == 200 and d["pose"]["az_deg"] == 123.4
    status, d = _pose(gw, eye["token"], eye["device"]["id"], role="eyepiece",
                      az_deg=200.0, accuracy_deg=0.8)
    assert status == 200
    # 同一设备再报一次：只保留最新
    status, d = _pose(gw, lens["token"], lens["device"]["id"], role="lens",
                      az_deg=130.0)
    assert status == 200
    status, poses = _get(gw, "/poses", lens["token"])
    assert status == 200
    rows = {p["source"]: p for p in poses["poses"]}
    assert set(rows) == {lens["device"]["id"], eye["device"]["id"]}
    assert rows[lens["device"]["id"]]["az_deg"] == 130.0
    assert rows[eye["device"]["id"]]["role"] == "eyepiece"


# ---------------------------------------------------------------- 默认全景 provider

def test_default_provider_uses_build_panorama_and_reports_station(monkeypatch):
    from mbdsdr_ai import sky_tools, space_weather
    from mbdsdr_ai.device_gateway import build_default_panorama_provider

    monkeypatch.setattr(space_weather, "default_station",
                        lambda: (45.0, 120.0))
    seen = {}

    def fake_build(lat, lon, **kw):
        seen.update({"lat": lat, "lon": lon, **kw})
        return {"ok": True, "schema": "mbdsdr.sky-panorama/1"}

    monkeypatch.setattr(sky_tools, "build_panorama", fake_build)
    provider = build_default_panorama_provider(allow_live=False)
    out = provider()
    assert out["schema"] == "mbdsdr.sky-panorama/1"
    assert seen["lat"] == 45.0 and seen["lon"] == 120.0
    assert seen["allow_live"] is False
    assert seen["time_source"] in ("time_engine", "wall_clock")
    assert "设备网关" in seen["site_note"]


def test_default_provider_without_station_raises(monkeypatch):
    from mbdsdr_ai import space_weather
    from mbdsdr_ai.device_gateway import build_default_panorama_provider

    monkeypatch.setattr(space_weather, "default_station", lambda: (None, None))
    provider = build_default_panorama_provider()
    with pytest.raises(RuntimeError):
        provider()


def test_station_provider_reorders_each_call(monkeypatch):
    """桌面换站/GNSS fix 后，/panorama 必须用新站址（不缓存旧坐标）。"""
    from mbdsdr_ai import sky_tools
    from mbdsdr_ai.device_gateway import build_station_panorama_provider

    seen = []

    def fake_build(lat, lon, **kw):
        seen.append((lat, lon, kw.get("alt_m")))
        return {"ok": True}

    monkeypatch.setattr(sky_tools, "build_panorama", fake_build)
    station = {"v": (45.0, 120.0, 10.0)}
    provider = build_station_panorama_provider(
        lambda: station["v"], allow_live=False)
    provider()
    station["v"] = (46.0, 121.0, 20.0)
    provider()
    assert seen == [(45.0, 120.0, 10.0), (46.0, 121.0, 20.0)]
    station["v"] = (None, None, None)
    with pytest.raises(RuntimeError):
        provider()


# ---------------------------------------------------------------- 多机融合
def _pair_two(gw):
    """配对 lens + eyepiece，返回 (lens 配对回执, eyepiece 配对回执)。"""
    _, lens = _pair(gw, name="手机A（镜头）", role="lens")
    _, eye = _pair(gw, name="手机B（目镜）", role="eyepiece")
    return lens, eye


def test_fuse_without_poses_is_invalid_and_says_so():
    gw = DeviceGateway(registry=_registry())
    lens, _ = _pair_two(gw)
    status, d = _get(gw, "/fuse", lens["token"])
    assert status == 200
    assert d["schema"] == "mbdsdr.pose-fusion/1"
    assert d["observations"] == 0
    assert d["valid"] is False
    assert d["az_deg"] is None and d["alt_deg"] is None
    assert "observations 为空" in d["reason"]


def test_fuse_two_fresh_poses_weights_by_accuracy():
    gw = DeviceGateway(registry=_registry())
    lens, eye = _pair_two(gw)
    now = time.time()
    assert _pose(gw, lens["token"], lens["device"]["id"], role="lens",
                 t_utc=now, az_deg=100.0, alt_deg=40.0, accuracy_deg=4.0,
                 fov_deg=40.0)[0] == 200
    assert _pose(gw, eye["token"], eye["device"]["id"], role="eyepiece",
                 t_utc=now, az_deg=110.0, alt_deg=44.0, accuracy_deg=1.0,
                 fov_deg=8.0)[0] == 200

    status, d = _get(gw, "/fuse", lens["token"])
    assert status == 200
    assert d["valid"] is True
    assert d["level"] == "fused"
    assert d["observations"] == 2
    assert len(d["sources"]) == 2
    # 权重 1/acc²：目镜(1°) 权 1.0，镜头(4°) 权 0.0625 → 方位靠近 110°。
    assert 100.0 < d["az_deg"] < 110.0
    assert d["az_deg"] > 105.0
    assert 40.0 < d["alt_deg"] < 44.0
    assert d["accuracy_deg"] < 1.0
    assert d["reason"] == ""


def test_fuse_stale_pose_is_dropped_with_reason(monkeypatch):
    import mbdsdr_ai.device_gateway as gateway_mod

    fixed_now = 1_764_140_400.0
    monkeypatch.setattr(gateway_mod.time, "time", lambda: fixed_now)
    gw = DeviceGateway(registry=_registry())
    lens, _ = _pair_two(gw)
    # /pose 的时钟窗是 ±300 s，但融合的陈旧阈值是 2 s：这里放一条 10 s 前的。
    assert _pose(gw, lens["token"], lens["device"]["id"], role="lens",
                 t_utc=fixed_now - 10.0)[0] == 200
    status, d = _get(gw, "/fuse", lens["token"])
    assert status == 200
    assert d["valid"] is False
    assert d["az_deg"] is None
    assert len(d["dropped"]) == 1
    assert "陈旧" in d["dropped"][0]["reason"]
    assert "没有可用观测" in d["reason"]


def test_fuse_is_read_only_for_handheld_and_requires_token():
    gw = DeviceGateway(registry=_registry())
    _, hand = _pair(gw, name="手持机", role="handheld")
    status, d = _get(gw, "/fuse", hand["token"])
    assert status == 200
    assert d["valid"] is False

    status, d = _get(gw, "/fuse")
    assert status == 401
    assert d["error"] == "unauthorized"


def test_fuse_rejects_non_get():
    gw = DeviceGateway(registry=_registry())
    lens, _ = _pair_two(gw)
    status, raw, _ = gw.dispatch(
        "POST", "/fuse", b"{}", {"Authorization": f"Bearer {lens['token']}"})
    assert status == 405
    assert json.loads(raw)["error"] == "method_not_allowed"


# ---------------------------------------------------------------- 目镜识别（M3.3）
def test_pose_identification_only_for_eyepiece_and_validated():
    gw = DeviceGateway(registry=_registry())
    _, lens = _pair(gw, name="镜头", role="lens")
    _, eye = _pair(gw, name="目镜", role="eyepiece")

    # 镜头机携带识别结果 → 403（不冒充认星）。
    status, d = _pose(
        gw, lens["token"], lens["device"]["id"], role="lens",
        identification={"name": "Vega", "hip": 91262, "separation_deg": 0.2})
    assert status == 403
    assert "eyepiece" in d["reason"]

    # 目镜机合法识别 → 200，/poses 原样读回。
    status, d = _pose(
        gw, eye["token"], eye["device"]["id"], role="eyepiece",
        identification={"name": "织女一", "hip": 91262,
                        "separation_deg": 0.35})
    assert status == 200
    status, poses = _get(gw, "/poses", eye["token"])
    row = poses["poses"][0]
    assert row["identification"] == {
        "name": "织女一", "hip": 91262, "separation_deg": 0.35}

    # 非法识别字段逐条拒绝（不静默截断/补值）。
    cases = [
        {"hip": "91262"},          # 非整数
        {"separation_deg": 181},   # 角距越界
        {},                        # 空对象
    ]
    for bad in cases:
        status, d = _pose(
            gw, eye["token"], eye["device"]["id"], role="eyepiece",
            identification=bad)
        assert status == 400, (bad, status, d)

    # 融合只看朝向：单条目镜观测仍 valid，并保留识别字段在 /poses。
    status, fused = _get(gw, "/fuse", eye["token"])
    assert status == 200
    assert fused["valid"] is True and fused["level"] == "single"


# ---------------------------------------------------------------- 过境预报（M4.1）
_ISS_TLE = (
    "ISS (ZARYA)",
    "1 25544U 98067A   24001.50000000  .00016717  00000-0  30303-3 0  9993",
    "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.49309023 42596",
)


def test_passes_unwired_is_503():
    gw = DeviceGateway(registry=_registry())
    _, lens = _pair(gw)
    status, d = _get(gw, "/passes", lens["token"])
    assert status == 503
    assert d["error"] == "passes_unavailable"


def test_passes_provider_error_and_bad_shape():
    def boom():
        raise RuntimeError("TLE 缺失")

    gw = DeviceGateway(registry=_registry(), passes_provider=boom)
    _, lens = _pair(gw)
    status, d = _get(gw, "/passes", lens["token"])
    assert status == 500 and d["error"] == "passes_failed"
    assert "TLE 缺失" in d["reason"]

    gw2 = DeviceGateway(registry=_registry(), passes_provider=lambda: [])
    _, lens2 = _pair(gw2)
    status, d = _get(gw2, "/passes", lens2["token"])
    assert status == 500 and d["error"] == "passes_bad_shape"


def test_passes_requires_token_and_rejects_post():
    gw = DeviceGateway(
        registry=_registry(),
        passes_provider=lambda: {"schema": "mbdsdr.sat-passes/1", "passes": []})
    status, d = _get(gw, "/passes")
    assert status == 401 and d["error"] == "unauthorized"

    _, lens = _pair(gw)
    status, raw, _ = gw.dispatch(
        "POST", "/passes", b"{}", {"Authorization": f"Bearer {lens['token']}"})
    assert status == 405
    assert json.loads(raw)["error"] == "method_not_allowed"


def test_parse_tle_groups_three_and_two_line():
    text = "\n".join([
        "# 注释行忽略",
        "ISS (ZARYA)", _ISS_TLE[1], _ISS_TLE[2],
        "",
        _ISS_TLE[1], _ISS_TLE[2],          # 无标题的两行组
        "junk line",
    ])
    groups = parse_tle_groups(text)
    assert len(groups) == 2
    assert groups[0] == list(_ISS_TLE)
    assert groups[1] == [_ISS_TLE[1], _ISS_TLE[2]]
    assert parse_tle_groups("nothing here") == []


def test_tle_passes_provider_serializes_real_passes(tmp_path):
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    provider = build_tle_passes_provider(
        str(path), lat=40.0, lon=-100.0, hours=24.0, min_alt=10.0)
    data = provider()

    assert data["schema"] == "mbdsdr.sat-passes/1"
    assert data["source"] == "sgp4"
    assert data["hours"] == 24.0
    assert data["station"] == {"lat_deg": 40.0, "lon_deg": -100.0,
                               "alt_m": 0.0}
    passes = data["passes"]
    # count = 窗口内过境总数（截断前），returned = 这次真正带回来的条数。
    # 拿截断后的长度当 count 会把后面的过境吞掉（客户端会以为今晚只有 3 次）。
    assert data["returned"] == len(passes)
    assert data["count"] >= len(passes)
    # 24h 内 ISS 在该站至少有一次 >=10° 过境。
    assert len(passes) >= 1
    rises = [p["rise_unix"] for p in passes]
    assert rises == sorted(rises)
    keys = {"name", "rise_utc", "set_utc", "peak_utc", "rise_unix",
            "set_unix", "peak_unix", "max_alt_deg", "rise_az_deg",
            "set_az_deg", "duration_s", "sunlit",
            "downlink_hz", "downlink_mode", "downlink_note", "downlink_count",
            "downlink_options", "track", "tle_epoch_utc"}
    for p in passes:
        assert set(p) == keys
        assert p["name"] == "ISS (ZARYA)"
        assert p["rise_unix"] <= p["peak_unix"] <= p["set_unix"]
        assert 10.0 <= p["max_alt_deg"] <= 90.0
        assert 0.0 <= p["rise_az_deg"] < 360.0
        assert 0.0 <= p["set_az_deg"] < 360.0
        assert p["duration_s"] > 0.0
        # ISS 在 sat_links 里有三条公开下行（nfm 145.800 / packet 145.825 /
        # sstv 145.800）：网关不替用户挑一条，频点与模式都给 null，只报条数
        # 与候选。以前悄悄取第一条，等于替人拍板一条可能不对的链路。
        assert p["downlink_hz"] is None
        assert p["downlink_mode"] is None
        assert p["downlink_count"] == 3
        assert "3 条公开下行" in p["downlink_note"]
        assert "packet" in p["downlink_note"]
        # 候选清单：光有「3 条」说不出是哪三条，客户端要靠 options 列出来。
        modes = [o["mode"] for o in p["downlink_options"]]
        assert modes == ["nfm", "packet", "sstv"]
        assert p["downlink_options"][1]["freq_hz"] == 145_825_000.0
        # 连续指向轨：本地 4dd03592 起按角步长自适应采样，过顶加密并封顶
        # 64 点；不再是固定 24 点，但仍须保持 AOS/LOS 与完整物理字段。
        track = p["track"]
        assert 2 <= len(track) <= 64
        times = [s["unix"] for s in track]
        assert times == sorted(times)
        assert track[0]["unix"] >= p["rise_unix"] - 1.0
        assert track[-1]["unix"] <= p["set_unix"] + 1.0
        for s in track:
            assert 0.0 <= s["az"] < 360.0
            assert -90.0 <= s["el"] <= 90.0
            assert s["range_km"] > 0.0
            assert -15.0 < s["range_rate_km_s"] < 15.0
            # 没有选定链路就没有多普勒：不给一个按猜测频点算出的数。
            assert "doppler_hz" not in s
        assert max(s["el"] for s in track) >= 9.0
        # TLE 历元逐条给出（来自各自 TLE 第 1 行），并汇总出「最旧的那条」：
        # 预报精度按最旧 TLE 算，不能只看最新一条。
        assert p["tle_epoch_utc"].endswith("+00:00")
    assert data["tle_epoch_oldest_utc"] is not None
    assert data["tle_epoch_oldest_utc"].endswith("+00:00")
    # 测试 TLE 是历史历元：龄必须是有限正数，不是 0 也不是 None。
    assert isinstance(data["tle_age_hours"], float)
    assert math.isfinite(data["tle_age_hours"])
    assert data["tle_age_hours"] > 0.0


def test_pass_downlink_single_link_is_reported():
    """唯一一条公开下行：频点/模式照实给，条数=1。"""
    from mbdsdr_ai.device_gateway import _pass_downlink

    d = _pass_downlink("NOAA 19")
    assert d["downlink_count"] == 1
    assert d["downlink_hz"] == 137_100_000.0
    assert d["downlink_mode"] == "apt"
    assert d["downlink_options"] == [{"mode": "apt", "freq_hz": 137_100_000.0}]


def test_pass_downlink_multiple_links_are_not_silently_picked():
    """多下行卫星不取第一条：频点/模式 null，只报条数与候选。"""
    from mbdsdr_ai.device_gateway import _pass_downlink

    iss = _pass_downlink("ISS (ZARYA)")
    assert iss["downlink_hz"] is None and iss["downlink_mode"] is None
    assert iss["downlink_count"] == 3
    assert "nfm" in iss["downlink_note"] and "packet" in iss["downlink_note"]

    qo100 = _pass_downlink("QO-100")
    assert qo100["downlink_hz"] is None and qo100["downlink_count"] == 2
    assert "usb" in qo100["downlink_note"]


def test_pass_downlink_unknown_satellite_reports_zero():
    """目录里没有这颗星：三项 null + 条数 0，不猜最近频点。"""
    from mbdsdr_ai.device_gateway import _pass_downlink

    d = _pass_downlink("NOT IN CATALOG 12345")
    assert d == {"downlink_hz": None, "downlink_mode": None,
                 "downlink_note": None, "downlink_count": 0,
                 "downlink_options": []}


def test_track_doppler_only_when_downlink_is_unambiguous(tmp_path, monkeypatch):
    """唯一链路时网关把频点交给轨迹采样算多普勒；正负号跟着 AOS/LOS 走。

    这条钉的是接线（`downlink_hz` → `sample_pass_track(freq_hz=…)`），
    所以把目录查询换成受控的单链路返回，而不是拿 ISS 的多链路去凑。
    """
    from mbdsdr_ai import device_gateway

    monkeypatch.setattr(device_gateway, "_pass_downlink", lambda name: {
        "downlink_hz": 145_800_000.0, "downlink_mode": "nfm",
        "downlink_note": None, "downlink_count": 1,
    })
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    data = device_gateway._compute_passes_payload(
        str(path), lat=40.0, lon=-100.0, alt_m=0.0,
        hours_v=24.0, min_alt_v=10.0, max_items=1)
    track = data["passes"][0]["track"]
    assert 2 <= len(track) <= 64
    for s in track:
        assert -5_000.0 < s["doppler_hz"] < 5_000.0
    # AOS 接近 → 正多普勒；LOS 远离 → 负多普勒（145.8 MHz 的 ISS）。
    assert track[0]["doppler_hz"] > 0.0
    assert track[-1]["doppler_hz"] < 0.0


def test_passes_count_is_total_before_truncation(tmp_path):
    """count 是窗口内总数，returned 是截断后的条数：两者不得混为一谈。"""
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    provider = build_tle_passes_provider(
        str(path), lat=40.0, lon=-100.0, hours=48.0, min_alt=10.0)
    full = provider()
    assert full["count"] >= 2, "前提：48 小时内 ISS 至少两次过境"
    assert full["returned"] == len(full["passes"])

    from mbdsdr_ai.device_gateway import _compute_passes_payload

    truncated = _compute_passes_payload(
        str(path), lat=40.0, lon=-100.0, alt_m=0.0,
        hours_v=48.0, min_alt_v=10.0, max_items=1)
    assert len(truncated["passes"]) == 1
    assert truncated["returned"] == 1
    assert truncated["count"] == full["count"], "截断不得改变总数"
    assert truncated["count"] > truncated["returned"]


def test_tle_passes_provider_rejects_bad_args_and_empty_file(tmp_path):
    with pytest.raises(ValueError):
        build_tle_passes_provider("x", lat=1, lon=2, hours=0)
    with pytest.raises(ValueError):
        build_tle_passes_provider("x", lat=1, lon=2, min_alt=90)
    empty = tmp_path / "empty.txt"
    empty.write_text("# 只有注释\n", encoding="utf-8")
    provider = build_tle_passes_provider(str(empty), lat=1, lon=2)
    with pytest.raises(ValueError):
        provider()
    missing = build_tle_passes_provider(
        str(tmp_path / "missing.txt"), lat=1, lon=2)
    with pytest.raises(FileNotFoundError):
        missing()


def test_passes_tle_epoch_unknown_stays_null(tmp_path, monkeypatch):
    """历元解析不出时三个字段都给 null：不拿「现在」冒充 TLE 历元。"""
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    import mbdsdr_ai.device_gateway as dg

    monkeypatch.setattr(dg, "parse_tle_epoch", lambda line1: None)
    data = dg.build_tle_passes_provider(str(path), lat=40.0, lon=-100.0)()
    assert data["passes"], "前提：历元未知不影响照常预报过境"
    assert all(p["tle_epoch_utc"] is None for p in data["passes"])
    assert data["tle_epoch_oldest_utc"] is None
    assert data["tle_age_hours"] is None


def test_station_passes_provider_reorders_station_each_call(tmp_path):
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    station = {"value": (40.0, -100.0, 0.0)}
    provider = build_station_passes_provider(
        str(path), lambda: station["value"], hours=12.0)

    first = provider()
    assert first["station"] == {"lat_deg": 40.0, "lon_deg": -100.0,
                                "alt_m": 0.0}
    # 换站后下一次请求立即用新坐标（不缓存旧站）。
    station["value"] = (41.5, -99.0, 123.0)
    second = provider()
    assert second["station"] == {"lat_deg": 41.5, "lon_deg": -99.0,
                                 "alt_m": 123.0}


def test_station_passes_provider_missing_station_raises(tmp_path):
    path = tmp_path / "tle.txt"
    path.write_text("\n".join(_ISS_TLE), encoding="utf-8")
    provider = build_station_passes_provider(
        str(path), lambda: (None, None, None))
    with pytest.raises(RuntimeError):
        provider()


def test_stop_reports_half_stopped_server_and_allows_retry():
    """join 超时不能被当成已停止；重试必须还能拿到原 server/thread。"""
    gw = DeviceGateway(registry=_registry())
    calls = []

    class _Server:
        def shutdown(self):
            calls.append("shutdown")

        def server_close(self):
            calls.append("close")

    class _Thread:
        def __init__(self):
            self.attempts = 0

        def join(self, timeout):
            self.attempts += 1
            calls.append(f"join:{self.attempts}")

        def is_alive(self):
            return self.attempts == 1

    server = _Server()
    thread = _Thread()
    gw._server = server
    gw._thread = thread

    assert gw.stop() is False
    assert gw._server is server
    assert gw._thread is thread

    assert gw.stop() is True
    assert gw._server is None
    assert gw._thread is None
    assert calls == ["shutdown", "close", "join:1",
                     "shutdown", "close", "join:2"]


# ---------------------------------------------------------------- socket 冒烟
def test_socket_smoke_health_and_pair():
    gw = DeviceGateway(registry=_registry(),
                       panorama_provider=lambda: {"ok": True,
                                                  "schema": "mbdsdr.sky-panorama/1"})
    base = gw.start()
    try:
        with urllib.request.urlopen(base + "health", timeout=5) as resp:
            health = json.loads(resp.read())
        assert health["service"] == "mbdsdr-device-gateway"

        req = urllib.request.Request(
            base + "pair",
            data=json.dumps({"code": "123456", "device_name": "手机A",
                             "role": "lens"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            paired = json.loads(resp.read())
        assert paired["ok"] is True

        req2 = urllib.request.Request(
            base + "panorama",
            headers={"Authorization": "Bearer " + paired["token"]})
        with urllib.request.urlopen(req2, timeout=5) as resp:
            pano = json.loads(resp.read())
        assert pano["ok"] is True

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "roster", timeout=5)
        assert exc.value.code == 401
    finally:
        gw.stop()


def test_socket_spectrum_snapshot_and_503():
    """`/spectrum` 走真实 HTTP：null bin 原样过线；没有帧时 503。"""
    frame = {"center_freq_hz": 100e6, "sample_rate_hz": 1e6,
             "fft_size": 3, "powers_db": [-90.0, float("nan"), -70.0],
             "source": "live"}
    gw = DeviceGateway(
        registry=_registry(),
        spectrum_provider=build_desktop_spectrum_provider(lambda: frame))
    base = gw.start()
    try:
        req = urllib.request.Request(
            base + "pair",
            data=json.dumps({"code": "123456", "device_name": "头显",
                             "role": "headset"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            paired = json.loads(resp.read())

        auth = urllib.request.Request(
            base + "spectrum",
            headers={"Authorization": "Bearer " + paired["token"]})
        with urllib.request.urlopen(auth, timeout=5) as resp:
            snap = json.loads(resp.read())
        assert snap["schema"] == "mbdsdr.spectrum-snapshot/1"
        assert snap["readonly"] is True and snap["realtime"] is False
        assert snap["powers_db"] == [-90.0, None, -70.0]
        assert snap["finite_bins"] == 2
    finally:
        gw.stop()

    empty = DeviceGateway(registry=_registry(), spectrum_provider=lambda: None)
    base2 = empty.start()
    try:
        req = urllib.request.Request(
            base2 + "pair",
            data=json.dumps({"code": "123456", "device_name": "头显",
                             "role": "headset"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            paired2 = json.loads(resp.read())
        auth2 = urllib.request.Request(
            base2 + "spectrum",
            headers={"Authorization": "Bearer " + paired2["token"]})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(auth2, timeout=5)
        assert exc.value.code == 503
    finally:
        empty.stop()


# ---------------------------------------------------------------- SDR 租约（M4.2）

def _post(gw, path, token, payload=None):
    body = b"" if payload is None else json.dumps(payload).encode()
    status, raw, _ = gw.dispatch(
        "POST", path, body, {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _headset_setup(*, ttl_s=120.0, desktop_busy=None,
                   rtl_tcp=("127.0.0.1", 1234)):
    """配好 lens/eyepiece/handheld/headset，返回 (gw, tokens, clock)。

    tokens 按配对顺序给出；时钟是可变字典，测试可推进过期。
    """
    clock = {"now": 1_000_000.0}
    lease_ids = iter([f"lease-{i}" for i in range(1, 20)])
    reg = SdrLeaseRegistry(ttl_s=ttl_s, now=lambda: clock["now"],
                           lease_factory=lambda: next(lease_ids))
    gw = DeviceGateway(
        registry=_registry(), sdr_lease=reg,
        rtl_tcp_provider=(lambda: rtl_tcp) if rtl_tcp is not None else None,
        desktop_sdr_busy=desktop_busy,
    )
    tokens = {}
    for name, role in (("手机A", "lens"), ("手机B", "eyepiece"),
                       ("手持", "handheld"), ("头显", "headset")):
        status, d = _pair(gw, name=name, role=role)
        assert status == 200 and d["ok"] is True
        tokens[role] = d["token"]
        tokens[f"{role}_id"] = d["device"]["id"]
    return gw, tokens, clock


def test_sdr_lease_not_advertised_without_rtl_tcp():
    gw, tokens, _ = _headset_setup(rtl_tcp=None)
    status, health = _get(gw, "/health")
    assert status == 200 and health["sdr_lease"] is False
    status, d = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 503 and d["error"] == "sdr_not_configured"
    assert "rtl_tcp" in d["reason"]


def test_sdr_lease_denied_for_non_headset_roles():
    gw, tokens, _ = _headset_setup()
    for role in ("lens", "eyepiece", "handheld"):
        status, d = _post(gw, "/sdr/lease", tokens[role])
        assert status == 403 and d["error"] == "sdr_lease_role_denied"
        assert "headset" in d["reason"]
    # 只读查询对任意角色开放，且此时没有租约。
    status, d = _get(gw, "/sdr/lease", tokens["lens"])
    assert status == 200 and d["active"] is False and d["lease"] is None


def test_sdr_lease_grant_conflict_and_release():
    gw, tokens, _ = _headset_setup()
    status, d = _post(gw, "/sdr/lease", tokens["headset"],
                      {"purpose": "头显直连频谱"})
    assert status == 200 and d["ok"] is True and d["exclusive"] is True
    assert d["renewed"] is False
    assert d["rtl_tcp"] == {"host": "127.0.0.1", "port": 1234}
    assert d["lease"]["device_id"] == tokens["headset_id"]
    assert d["lease"]["role"] == "headset"
    assert d["lease"]["purpose"] == "头显直连频谱"
    assert d["lease"]["expires_unix"] == 1_000_000.0 + 120.0
    lease_id = d["lease"]["lease_id"]

    # 持有者可见 rtl_tcp；其它角色只知道「谁占着」。
    status, mine = _get(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and mine["active"] is True
    assert mine["rtl_tcp"] == {"host": "127.0.0.1", "port": 1234}
    status, other = _get(gw, "/sdr/lease", tokens["lens"])
    assert status == 200 and other["active"] is True
    assert "rtl_tcp" not in other
    assert other["lease"]["device_id"] == tokens["headset_id"]

    # 第二台头显：409 冲突；非持有者不能释放。
    status, d2 = _pair(gw, name="头显2", role="headset")
    assert status == 200
    token2 = d2["token"]
    status, conflict = _post(gw, "/sdr/lease", token2)
    assert status == 409 and conflict["error"] == "sdr_leased"
    assert conflict["lease"]["lease_id"] == lease_id
    status, denied = _post(gw, "/sdr/release", token2)
    assert status == 403 and denied["error"] == "not_holder"

    status, released = _post(gw, "/sdr/release", tokens["headset"])
    assert status == 200 and released["released"] is True
    assert released["lease_id"] == lease_id
    status, again = _post(gw, "/sdr/release", tokens["headset"])
    assert status == 409 and again["error"] == "no_lease"
    status, empty = _get(gw, "/sdr/lease", tokens["headset"])
    assert empty["active"] is False and empty["lease"] is None


def test_sdr_lease_renews_for_holder_and_expires():
    gw, tokens, clock = _headset_setup(ttl_s=120.0)
    status, first = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and first["renewed"] is False
    first_id = first["lease"]["lease_id"]
    first_expiry = first["lease"]["expires_unix"]

    clock["now"] += 60.0
    status, renewed = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and renewed["renewed"] is True
    assert renewed["lease"]["lease_id"] == first_id
    assert renewed["lease"]["expires_unix"] > first_expiry

    # 超过 TTL 未续：自动失效，下一位可申请新租约。
    clock["now"] += 121.0
    status, gone = _get(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and gone["active"] is False
    status, again = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and again["renewed"] is False
    assert again["lease"]["lease_id"] != first_id


def test_sdr_lease_refuses_when_desktop_busy():
    gw, tokens, _ = _headset_setup(desktop_busy=lambda: True)
    status, d = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 503 and d["error"] == "sdr_busy_desktop"
    assert "桌面" in d["reason"]

    def broken():
        raise RuntimeError("状态总线不可读")

    gw2, tokens2, _ = _headset_setup(desktop_busy=broken)
    status, d2 = _post(gw2, "/sdr/lease", tokens2["headset"])
    assert status == 503 and d2["error"] == "sdr_busy_unknown"
    assert "状态总线不可读" in d2["reason"]


def test_sdr_lease_has_no_tuning_or_write_endpoints():
    gw, tokens, _ = _headset_setup()
    for path in ("/sdr/tune", "/sdr/gain", "/sdr/start", "/bridge/tune"):
        status, d = _get(gw, path, tokens["headset"])
        assert status == 404 and d["error"] == "not_found"


# ---------------------------------------------------------------- SDR 租约 v2

def _post_raw(gw, path, token, body):
    status, raw, _ = gw.dispatch(
        "POST", path, body, {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def test_sdr_lease_v2_fresh_grant_keeps_v1_status_compatible():
    gw, tokens, _ = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"],
                            {"purpose": "头显直连频谱"})
    assert status == 200 and granted["ok"] is True
    assert granted["schema"] == "mbdsdr.sdr-lease/2"
    assert granted["renewed"] is False and granted["exclusive"] is True
    assert granted["lease"]["device_id"] == tokens["headset_id"]
    assert granted["lease"]["purpose"] == "头显直连频谱"
    assert granted["lease"]["expires_unix"] == 1_000_120.0
    assert granted["rtl_tcp"] == {"host": "127.0.0.1", "port": 1234}

    status, current = _get(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and current["schema"] == "mbdsdr.sdr-lease/1"
    assert current["active"] is True
    assert current["lease"] == granted["lease"]
    assert current["rtl_tcp"] == granted["rtl_tcp"]


def test_sdr_lease_v2_active_lease_without_id_is_rejected_unchanged():
    gw, tokens, _ = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200
    before = _get(gw, "/sdr/lease", tokens["headset"])[1]

    status, rejected = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 409 and rejected["error"] == "sdr_leased"
    assert rejected["lease"]["lease_id"] == granted["lease"]["lease_id"]
    assert _get(gw, "/sdr/lease", tokens["headset"])[1] == before


def test_sdr_lease_v2_matching_id_renews_same_lease_strictly_later():
    gw, tokens, clock = _headset_setup(ttl_s=120.0)
    status, first = _post(gw, "/sdr/lease/v2", tokens["headset"],
                          {"purpose": "首次授权"})
    assert status == 200
    lease_id = first["lease"]["lease_id"]
    first_expiry = first["lease"]["expires_unix"]

    # 即使注入时钟停在同一秒，续租也必须严格延长，而不是原地改写。
    status, renewed = _post(
        gw, "/sdr/lease/v2", tokens["headset"],
        {"renew_lease_id": lease_id, "purpose": "续租授权"})
    assert status == 200 and renewed["schema"] == "mbdsdr.sdr-lease/2"
    assert renewed["ok"] is True and renewed["renewed"] is True
    assert renewed["lease"]["lease_id"] == lease_id
    assert renewed["lease"]["device_id"] == tokens["headset_id"]
    assert renewed["lease"]["granted_utc"] == first["lease"]["granted_utc"]
    assert renewed["lease"]["purpose"] == "续租授权"
    assert renewed["lease"]["expires_unix"] > first_expiry

    clock["now"] += 60.0
    status, renewed = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"renew_lease_id": lease_id})
    assert status == 200 and renewed["renewed"] is True
    assert renewed["lease"]["lease_id"] == lease_id
    assert renewed["lease"]["expires_unix"] == 1_000_180.0


def test_sdr_lease_v2_wrong_device_or_id_is_stale_and_preserves_lease():
    gw, tokens, _ = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200
    before = _get(gw, "/sdr/lease", tokens["headset"])[1]
    _, other = _pair(gw, name="头显2", role="headset")

    for token, supplied in (
            (tokens["headset"], "lease-wrong"),
            (tokens["headset"], "租约-ID"),
            (other["token"], granted["lease"]["lease_id"])):
        status, stale = _post(
            gw, "/sdr/lease/v2", token, {"renew_lease_id": supplied})
        assert status == 409 and stale["error"] == "sdr_lease_stale"
        assert _get(gw, "/sdr/lease", tokens["headset"])[1] == before

    # 拒绝路径不消耗 lease_factory；释放后下一次新授权仍是第二个 ID。
    status, released = _post(
        gw, "/sdr/release/v2", tokens["headset"],
        {"lease_id": granted["lease"]["lease_id"]})
    assert status == 200
    status, fresh = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200 and fresh["lease"]["lease_id"] == "lease-2"


def test_sdr_lease_v2_supplied_id_without_active_lease_never_resurrects():
    gw, tokens, _ = _headset_setup()
    status, stale = _post(
        gw, "/sdr/lease/v2", tokens["headset"],
        {"renew_lease_id": "lease-from-earlier-process"})
    assert status == 409 and stale["error"] == "sdr_lease_stale"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False

    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200 and granted["renewed"] is False
    old_id = granted["lease"]["lease_id"]
    status, released = _post(
        gw, "/sdr/release/v2", tokens["headset"], {"lease_id": old_id})
    assert status == 200
    status, stale = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"renew_lease_id": old_id})
    assert status == 409 and stale["error"] == "sdr_lease_stale"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False


@pytest.mark.parametrize("lease_id", [
    None, "", "   ", 123, 1.5, True, [], {}, "x" * 129,
])
def test_sdr_lease_v2_rejects_malformed_renewal_id_without_mutation(lease_id):
    gw, tokens, _ = _headset_setup()
    status, rejected = _post(
        gw, "/sdr/lease/v2", tokens["headset"],
        {"renew_lease_id": lease_id, "purpose": "不应写入"})
    assert status == 400 and rejected["error"] == "bad_lease_id"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False


@pytest.mark.parametrize("purpose", [7, True, [], {}, "", "   ", "x" * 129])
def test_sdr_lease_v2_rejects_malformed_or_long_purpose(purpose):
    gw, tokens, _ = _headset_setup()
    status, rejected = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"purpose": purpose})
    assert status == 400 and rejected["error"] == "bad_purpose"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False


@pytest.mark.parametrize("body", [
    b"", b"{}", b'{"lease_id": null}', b'{"lease_id": ""}',
    b'{"lease_id": "   "}', b'{"lease_id": 123}', b'{"lease_id": 1.5}',
    b'{"lease_id": true}', b'{"lease_id": []}', b'{"lease_id": {}}',
    b'{"lease_id": "' + b"x" * 129 + b'"}',
])
def test_sdr_release_v2_requires_well_formed_id_and_preserves_lease(body):
    gw, tokens, _ = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200
    before = _get(gw, "/sdr/lease", tokens["headset"])[1]

    status, rejected = _post_raw(gw, "/sdr/release/v2", tokens["headset"], body)
    assert status == 400 and rejected["error"] == "bad_lease_id"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1] == before


def test_sdr_release_v2_wrong_id_preserves_active_lease():
    gw, tokens, clock = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"],
                            {"purpose": "保留此授权"})
    assert status == 200
    before = _get(gw, "/sdr/lease", tokens["headset"])[1]
    clock["now"] += 30.0

    for wrong_id in ("lease-wrong", "租约-ID"):
        status, stale = _post(
            gw, "/sdr/release/v2", tokens["headset"], {"lease_id": wrong_id})
        assert status == 409 and stale["error"] == "sdr_lease_stale"
    after = _get(gw, "/sdr/lease", tokens["headset"])[1]
    assert after["active"] is True
    assert after["lease"] == before["lease"]

    status, released = _post(
        gw, "/sdr/release/v2", tokens["headset"],
        {"lease_id": granted["lease"]["lease_id"]})
    assert status == 200 and released["schema"] == "mbdsdr.sdr-lease/2"
    assert released["ok"] is True and released["released"] is True
    assert released["lease_id"] == granted["lease"]["lease_id"]
    status, again = _post(
        gw, "/sdr/release/v2", tokens["headset"],
        {"lease_id": granted["lease"]["lease_id"]})
    assert status == 409 and again["error"] == "no_lease"


def test_sdr_release_v2_wrong_device_is_not_holder_and_cannot_mutate():
    gw, tokens, _ = _headset_setup()
    status, granted = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200
    before = _get(gw, "/sdr/lease", tokens["headset"])[1]
    _, other = _pair(gw, name="头显2", role="headset")

    status, denied = _post(
        gw, "/sdr/release/v2", other["token"],
        {"lease_id": granted["lease"]["lease_id"]})
    assert status == 403 and denied["error"] == "not_holder"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1] == before


def test_sdr_lease_v2_expiry_and_restart_make_old_id_stale():
    gw, tokens, clock = _headset_setup(ttl_s=120.0)
    status, first = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200
    old_id = first["lease"]["lease_id"]

    clock["now"] += 120.0
    status, stale = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"renew_lease_id": old_id})
    assert status == 409 and stale["error"] == "sdr_lease_stale"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False

    status, fresh = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200 and fresh["renewed"] is False
    assert fresh["lease"]["lease_id"] != old_id

    # 模拟网关重启只保留配对身份、不保留内存租约。
    gw.sdr_leases = SdrLeaseRegistry(
        ttl_s=120.0, now=lambda: clock["now"], lease_factory=lambda: "lease-new")
    status, stale = _post(
        gw, "/sdr/lease/v2", tokens["headset"],
        {"renew_lease_id": fresh["lease"]["lease_id"]})
    assert status == 409 and stale["error"] == "sdr_lease_stale"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False
    status, after_restart = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200 and after_restart["renewed"] is False
    assert after_restart["lease"]["lease_id"] == "lease-new"


def test_sdr_lease_v1_and_v2_mutations_remain_isolated():
    gw, tokens, clock = _headset_setup()
    status, v1 = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and v1["schema"] == "mbdsdr.sdr-lease/1"
    assert v1["renewed"] is False
    lease_id = v1["lease"]["lease_id"]

    status, rejected = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 409 and rejected["error"] == "sdr_leased"
    clock["now"] += 30.0
    status, v2 = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"renew_lease_id": lease_id})
    assert status == 200 and v2["schema"] == "mbdsdr.sdr-lease/2"
    assert v2["renewed"] is True and v2["lease"]["lease_id"] == lease_id
    upgraded_expiry = v2["lease"]["expires_unix"]

    # v2 升级后，v1 不得凭设备身份继续续租或释放。
    clock["now"] += 30.0
    status, v1_again = _post(
        gw, "/sdr/lease", tokens["headset"], {"renew_lease_id": "lease-wrong"})
    assert status == 409 and v1_again["error"] == "sdr_lease_stale"
    status, v1_released = _post(gw, "/sdr/release", tokens["headset"])
    assert status == 409 and v1_released["error"] == "sdr_lease_stale"
    status, active = _get(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and active["active"] is True
    assert active["lease"]["lease_id"] == lease_id
    assert active["lease"]["expires_unix"] == upgraded_expiry

    # 只有绑定同一 ID 的 v2 释放才能结束这条升级租约。
    status, released = _post(
        gw, "/sdr/release/v2", tokens["headset"], {"lease_id": lease_id})
    assert status == 200 and released["schema"] == "mbdsdr.sdr-lease/2"
    assert released["released"] is True and released["lease_id"] == lease_id
    status, stale = _post(
        gw, "/sdr/lease/v2", tokens["headset"], {"renew_lease_id": lease_id})
    assert status == 409 and stale["error"] == "sdr_lease_stale"

    # 反向混用同样 fail closed：v1 不能接管 v2 新租约。
    status, v2_fresh = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 200 and v2_fresh["schema"] == "mbdsdr.sdr-lease/2"
    v2_id = v2_fresh["lease"]["lease_id"]
    status, v1_renewed = _post(gw, "/sdr/lease", tokens["headset"])
    assert status == 409 and v1_renewed["error"] == "sdr_lease_stale"
    status, v1_released = _post(gw, "/sdr/release", tokens["headset"])
    assert status == 409 and v1_released["error"] == "sdr_lease_stale"
    status, active = _get(gw, "/sdr/lease", tokens["headset"])
    assert status == 200 and active["active"] is True
    assert active["lease"]["lease_id"] == v2_id
    status, released = _post(
        gw, "/sdr/release/v2", tokens["headset"], {"lease_id": v2_id})
    assert status == 200 and released["released"] is True


def test_sdr_lease_v2_real_http_roundtrip_preserves_authorization():
    gw, tokens, clock = _headset_setup()
    base = gw.start()
    token = tokens["headset"]

    def post(path, payload):
        request = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())

    try:
        status, first = post("/sdr/lease/v2", {"purpose": "HTTP 回环"})
        assert status == 200
        assert first["schema"] == "mbdsdr.sdr-lease/2"
        assert first["ok"] is True and first["exclusive"] is True
        assert first["renewed"] is False
        lease_id = first["lease"]["lease_id"]
        first_expiry = first["lease"]["expires_unix"]
        assert isinstance(first_expiry, (int, float))

        clock["now"] += 30.0
        status, renewed = post(
            "/sdr/lease/v2", {"renew_lease_id": lease_id})
        assert status == 200 and renewed["renewed"] is True
        assert renewed["lease"]["lease_id"] == lease_id
        assert renewed["lease"]["expires_unix"] > first_expiry

        with pytest.raises(urllib.error.HTTPError) as conflict:
            post("/sdr/release/v2", {"lease_id": "lease-wrong"})
        assert conflict.value.code == 409
        conflict_body = json.loads(conflict.value.read())
        assert conflict_body["error"] == "sdr_lease_stale"

        request = urllib.request.Request(
            base + "/sdr/lease",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            active = json.loads(response.read())
        assert active["active"] is True
        assert active["lease"]["lease_id"] == lease_id

        status, released = post("/sdr/release/v2", {"lease_id": lease_id})
        assert status == 200 and released["released"] is True
        assert released["lease_id"] == lease_id
        with urllib.request.urlopen(request, timeout=5) as response:
            inactive = json.loads(response.read())
        assert inactive["active"] is False and inactive["lease"] is None
    finally:
        gw.stop()


def test_sdr_lease_v2_fresh_grant_keeps_desktop_busy_guard():
    gw, tokens, _ = _headset_setup(desktop_busy=lambda: True)
    status, rejected = _post(gw, "/sdr/lease/v2", tokens["headset"])
    assert status == 503 and rejected["error"] == "sdr_busy_desktop"
    assert _get(gw, "/sdr/lease", tokens["headset"])[1]["active"] is False

    def broken():
        raise RuntimeError("状态总线不可读")

    gw2, tokens2, _ = _headset_setup(desktop_busy=broken)
    status, rejected = _post(gw2, "/sdr/lease/v2", tokens2["headset"])
    assert status == 503 and rejected["error"] == "sdr_busy_unknown"
    assert "状态总线不可读" in rejected["reason"]


def test_sdr_lease_v2_keeps_role_auth_and_method_guards():
    gw, tokens, _ = _headset_setup()
    status, denied = _post(gw, "/sdr/lease/v2", tokens["lens"])
    assert status == 403 and denied["error"] == "sdr_lease_role_denied"
    status, raw, _ = gw.dispatch(
        "GET", "/sdr/lease/v2", b"",
        {"Authorization": f"Bearer {tokens['headset']}"})
    assert status == 405 and json.loads(raw)["error"] == "method_not_allowed"
    status, raw, _ = gw.dispatch(
        "GET", "/sdr/release/v2", b"",
        {"Authorization": f"Bearer {tokens['headset']}"})
    assert status == 405 and json.loads(raw)["error"] == "method_not_allowed"
    status, unauthorized = _post_raw(gw, "/sdr/release/v2", "invalid", b"")
    assert status == 401 and unauthorized["error"] == "unauthorized"


# ---------------------------------------------------------------- /status

def test_status_requires_provider_and_token():
    gw = DeviceGateway(registry=_registry())
    status, d = _get(gw, "/status")
    assert status == 401
    _pair(gw)
    status, d = _get(gw, "/status", "tok-lens-1")
    assert status == 503 and d["error"] == "status_unavailable"
    assert "状态提供者" in d["reason"]


def test_status_returns_provider_payload_and_rejects_post():
    payload = {
        "schema": "mbdsdr.desktop-status/1",
        "authority": "desktop",
        "station": None,
        "sdr": None,
        "missing": ["station", "sdr"],
    }
    gw = DeviceGateway(registry=_registry(), status_provider=lambda: payload)
    _pair(gw)
    status, d = _get(gw, "/status", "tok-lens-1")
    assert status == 200
    assert d["schema"] == "mbdsdr.desktop-status/1"
    assert d["missing"] == ["station", "sdr"]

    status, raw, _ = gw.dispatch(
        "POST", "/status", b"", {"Authorization": "Bearer tok-lens-1"})
    assert status == 405


def test_status_provider_failure_and_shape_are_visible():
    def boom():
        raise RuntimeError("状态板掉线")

    gw = DeviceGateway(registry=_registry(), status_provider=boom)
    _pair(gw)
    status, d = _get(gw, "/status", "tok-lens-1")
    assert status == 500 and d["error"] == "status_failed"
    assert "状态板掉线" in d["reason"]

    gw2 = DeviceGateway(registry=_registry(), status_provider=lambda: ["不是对象"])
    _pair(gw2)
    status, d2 = _get(gw2, "/status", "tok-lens-1")
    assert status == 500 and d2["error"] == "status_bad_shape"


def test_status_provider_builder_marks_missing_and_errors():
    empty = build_desktop_status_provider(lambda: (None, None, None))()
    assert empty["station"] is None and empty["sdr"] is None
    assert empty["gnss"] is None
    assert "station" in empty["missing"] and "sdr" in empty["missing"]
    assert "sdr.live" in empty["missing"] and "gnss" in empty["missing"]
    assert empty["authority"] == "desktop"

    full = build_desktop_status_provider(
        lambda: (45.0, 120.0, 10.0),
        sdr_status_provider=lambda: {
            "rtl_tcp": {"host": "127.0.0.1", "port": 1234},
            "dongle_probed": False,
        })()
    assert full["station"] == {
        "lat_deg": 45.0, "lon_deg": 120.0, "alt_m": 10.0,
        # 未声明来源就是 none：不能默认为 gnss。
        "source_kind": "none"}
    assert full["missing"] == ["sdr.live", "gnss"]
    assert full["sdr"]["rtl_tcp"]["port"] == 1234

    def boom_sdr():
        raise RuntimeError("读不到")

    broken = build_desktop_status_provider(
        lambda: (45.0, 120.0, None), sdr_status_provider=boom_sdr)()
    assert broken["sdr"] is None
    assert any("sdr: RuntimeError: 读不到" in m for m in broken["missing"])

    shape = build_desktop_status_provider(
        lambda: (45.0, 120.0, None), sdr_status_provider=lambda: "x")()
    assert any("必须返回对象" in m for m in shape["missing"])


def test_status_provider_projects_live_hardware_without_coordinates():
    snapshot = {
        "sdr": {
            "connected": True,
            "device": "RTL-SDR",
            "stalled": True,
            "last_read_reason": "读超时",
            "last_update_utc": "2026-11-26T06:00:00Z",
            # 读停顿的时效：客户端没有「拿墙钟减」这道运算，秒数要一并转述。
            "data_age_s": 6.0,
            "reconnect": {"enabled": True, "attempts": 2},
            "reason": "设备读停顿",
        },
        "gnss": {
            "connected": True,
            "port": "COM10",
            "fix": True,
            "lat_deg": 45.0,
            "lon_deg": 120.0,
            "satellites": 8,
            "hdop": 0.8,
            "antenna": "ok",
            "last_update_utc": "2026-11-26T06:00:01Z",
            "fix_age_s": 1.5,
            "port_error": "串口 COM6 已打开，但 5 s 内没有收到任何数据",
            "reason": "GNSS 已连接且定位有效",
        },
    }
    status = build_desktop_status_provider(
        lambda: (45.0, 120.0, 10.0),
        runtime_sources_provider=lambda: snapshot)()
    assert status["sdr"]["connected"] is True
    assert status["sdr"]["stalled"] is True
    assert status["sdr"]["data_age_s"] == 6.0
    assert status["sdr"]["reconnect"]["attempts"] == 2
    assert status["gnss"]["connected"] is True
    assert status["gnss"]["fix"] is True
    assert status["gnss"]["fix_age_s"] == 1.5
    assert status["gnss"]["port_error"] == (
        "串口 COM6 已打开，但 5 s 内没有收到任何数据")
    assert status["gnss"]["port"] == "COM10"
    assert status["gnss"]["satellites"] == 8
    assert "lat_deg" not in status["gnss"]
    assert "lon_deg" not in status["gnss"]
    assert status["missing"] == []


def test_status_provider_marks_runtime_snapshot_failures_without_faking_online():
    def broken():
        raise RuntimeError("硬件快照不可读")

    status = build_desktop_status_provider(
        lambda: (45.0, 120.0, 10.0),
        runtime_sources_provider=broken)()
    assert status["sdr"] is None and status["gnss"] is None
    assert any("sdr.live: RuntimeError: 硬件快照不可读" == item
               for item in status["missing"])
    assert any("gnss: RuntimeError: 硬件快照不可读" == item
               for item in status["missing"])

    malformed = build_desktop_status_provider(
        lambda: (45.0, 120.0, 10.0),
        runtime_sources_provider=lambda: {"sdr": [], "gnss": None})()
    assert malformed["sdr"] is None and malformed["gnss"] is None
    assert "sdr.live: 快照缺 sdr 对象" in malformed["missing"]
    assert "gnss: 快照缺 gnss 对象" in malformed["missing"]


def test_status_provider_keeps_known_disconnect_distinct_from_missing():
    status = build_desktop_status_provider(
        lambda: (45.0, 120.0, 10.0),
        runtime_sources_provider=lambda: {
            "sdr": {
                "connected": False,
                "device": None,
                "stalled": False,
                "reconnect": {"enabled": True, "attempts": 2,
                              "next_retry_in_s": 4.0},
                "reason": "SDR 未连接，等待自动重连",
            },
            "gnss": {
                "connected": True,
                "port": "COM10",
                "fix": False,
                "satellites": 0,
                "hdop": None,
                "antenna": "unknown",
                "last_update_utc": None,
                "reason": "GNSS 已连接，等待有效定位",
            },
        })()
    assert status["sdr"]["connected"] is False
    assert status["sdr"]["reconnect"]["next_retry_in_s"] == 4.0
    assert status["gnss"]["connected"] is True
    assert status["gnss"]["fix"] is False
    assert status["missing"] == []


# ---------------------------------------------------------------- /spectrum

def _frame(**over):
    frame = {
        "center_freq_hz": 100e6,
        "sample_rate_hz": 1e6,
        "fft_size": 3,
        "powers_db": [-90.0, -20.0, -70.0],
        "source": "live",
    }
    frame.update(over)
    return frame


def test_spectrum_requires_provider_and_token():
    gw = DeviceGateway(registry=_registry())
    status, d = _get(gw, "/spectrum")
    assert status == 401
    _pair(gw)
    status, d = _get(gw, "/spectrum", "tok-lens-1")
    assert status == 503 and d["error"] == "spectrum_unavailable"
    assert "频谱快照" in d["reason"]


def test_spectrum_returns_readonly_snapshot():
    provider = build_desktop_spectrum_provider(lambda: _frame())
    gw = DeviceGateway(registry=_registry(), spectrum_provider=provider)
    _pair(gw)
    status, d = _get(gw, "/spectrum", "tok-lens-1")
    assert status == 200
    assert d["schema"] == "mbdsdr.spectrum-snapshot/1"
    assert d["authority"] == "desktop"
    assert d["readonly"] is True and d["realtime"] is False
    assert d["bins"] == 3 and d["fft_size"] == 3
    assert d["freq_start_hz"] == 99.5e6
    assert d["freq_step_hz"] == pytest.approx(1e6 / 3)
    assert d["peak_freq_hz"] == pytest.approx(100e6)
    assert d["peak_power_db"] == -20.0
    assert d["noise_floor_db"] == -70.0
    assert d["age_s"] is None and d["stale"] is None
    assert "不是实时流" in d["note"]

    status, raw, _ = gw.dispatch(
        "POST", "/spectrum", b"", {"Authorization": "Bearer tok-lens-1"})
    assert status == 405


def test_spectrum_none_is_503_and_failures_visible():
    gw = DeviceGateway(registry=_registry(), spectrum_provider=lambda: None)
    _pair(gw)
    status, d = _get(gw, "/spectrum", "tok-lens-1")
    assert status == 503 and d["error"] == "spectrum_unavailable"
    assert "没有可读的频谱帧" in d["reason"]

    def boom():
        raise RuntimeError("读谱失败")

    gw2 = DeviceGateway(registry=_registry(), spectrum_provider=boom)
    _pair(gw2)
    status, d2 = _get(gw2, "/spectrum", "tok-lens-1")
    assert status == 500 and d2["error"] == "spectrum_failed"
    assert "读谱失败" in d2["reason"]

    gw3 = DeviceGateway(registry=_registry(),
                        spectrum_provider=lambda: ["不是对象"])
    _pair(gw3)
    status, d3 = _get(gw3, "/spectrum", "tok-lens-1")
    assert status == 500 and d3["error"] == "spectrum_bad_shape"


def test_spectrum_builder_marks_nan_and_stale():
    provider = build_desktop_spectrum_provider(
        lambda: _frame(powers_db=[-90.0, float("nan"), float("inf"), -60.0],
                       captured_monotonic=time.monotonic() - 10.0,
                       fft_size=4),
        max_age_s=5.0)
    d = provider()
    assert d["powers_db"] == [-90.0, None, None, -60.0]
    assert d["finite_bins"] == 2
    assert d["stale"] is True
    assert d["age_s"] >= 9.0

    # 全 NaN = 没有有效帧，不能当 0 dB 送出去。
    assert build_desktop_spectrum_provider(
        lambda: _frame(powers_db=[float("nan"), float("nan")]))() is None
    assert build_desktop_spectrum_provider(lambda: None)() is None

    with pytest.raises(RuntimeError):
        build_desktop_spectrum_provider(
            lambda: {"center_freq_hz": 100e6, "sample_rate_hz": 0.0,
                     "powers_db": [-90.0]})()


