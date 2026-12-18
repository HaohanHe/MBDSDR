# SPDX-License-Identifier: MIT
"""
test_sky_layer.py — 天文/定位/指向计算层行为测试

覆盖（全部离线，不联网）：
  - 星表/行星/深空/卫星名字解析；
  - 当前可见天体批量坐标链与过滤；
  - 给定指向反查恒星（往返一致性）；
  - GNSS GSV 聚合与航向估计；
  - 多参考 Kabsch 姿态解算；
  - 云量评分与注入式天气源；
  - 今晚观测计划（注入天气）；
  - 云台指向解算与既有天文链一致；
  - 时间基准 NTP 注入校时；
  - 工具注册与 handler 返回形状。
"""

from __future__ import annotations

import math
import time
from datetime import date

import numpy as np
import pytest

from mbdsdr_ai import gnss_orientation, pointing_solver, sky_resolver, sky_weather
from mbdsdr_ai.celestial_geometry import (
    GroundStation,
    azalt_from_vec,
    j2000_to_altaz,
    vec_from_radec,
)
from mbdsdr_ai.time_baseline import TimeBaseline
from mbdsdr_ai.tool_registry import ToolRegistry
from mbdsdr_ai.sky_layer_tools import register_sky_layer_tools

LAT = 39.9
LON = 116.4
ALT = 50.0
T = 1764600000.0  # 固定测试时刻，保证可重复


@pytest.fixture(scope="module")
def station():
    return GroundStation(longitude_deg=LON, latitude_deg=LAT, elevation_m=ALT)


# ── 1. 名字解析 ────────────────────────────────────────────────
def test_resolve_bright_star_and_dso():
    star = sky_resolver.resolve_object("Sirius", latitude_deg=LAT,
                                       longitude_deg=LON, when_unix=T)
    assert star["found"] and star["kind"] == "star"
    assert star["object"]["ra_deg"] == pytest.approx(101.287, abs=0.05)
    assert "alt_deg" in star["object"] and "az_deg" in star["object"]

    dso = sky_resolver.resolve_object("M31", latitude_deg=LAT,
                                      longitude_deg=LON, when_unix=T)
    assert dso["found"] and dso["kind"] == "dso"
    assert dso["object"]["name"] == "M31"


def test_resolve_star_by_hip_number():
    r = sky_resolver.resolve_object("HIP 32349", latitude_deg=LAT,
                                    longitude_deg=LON, when_unix=T)
    assert r["found"] and r["kind"] == "star"
    assert r["object"]["ra_deg"] == pytest.approx(101.287, abs=0.1)


def test_resolve_planet_chinese_alias():
    jup = sky_resolver.resolve_object("木星", latitude_deg=LAT,
                                      longitude_deg=LON, when_unix=T)
    assert jup["found"] and jup["kind"] == "planet"
    assert jup["object"]["name"] == "jupiter"


def test_resolve_unknown_returns_honest_false():
    r = sky_resolver.resolve_object("definitely-not-an-object-xyz",
                                    latitude_deg=LAT, longitude_deg=LON,
                                    when_unix=T)
    assert r["found"] is False
    assert r["object"] is None


# ── 2. 可见天体 ────────────────────────────────────────────────
def test_visible_objects_bounded_and_above_horizon():
    v = sky_resolver.visible_objects(LAT, LON, ALT, when_unix=T,
                                     mag_limit=4.0, min_alt_deg=10.0,
                                     max_count=7)
    assert v["total"] > 0
    assert len(v["objects"]) <= 7
    assert v["catalog_available"] is True
    for obj in v["objects"]:
        assert obj["alt_deg"] >= 10.0
    assert v["counts"]["stars"] > 0


# ── 3. 指向反查（往返） ────────────────────────────────────────
def test_resolve_pointing_finds_star(station):
    ra, dec = 101.287, -16.716  # Sirius
    v = j2000_to_altaz(vec_from_radec(ra, dec), station, _jd(T))
    az, alt = azalt_from_vec(v)
    res = sky_resolver.resolve_pointing(az, alt, LAT, LON, ALT, when_unix=T,
                                        tolerance_deg=0.5, mag_limit=6.5,
                                        max_matches=5)
    assert res["best"] is not None
    assert res["best"]["kind"] == "star"
    assert res["best"]["separation_deg"] < 0.01
    assert res["j2000"]["ra_deg"] == pytest.approx(ra, abs=0.01)
    assert res["j2000"]["dec_deg"] == pytest.approx(dec, abs=0.01)


def test_resolve_pointing_empty_when_no_match():
    res = sky_resolver.resolve_pointing(0.0, -80.0, LAT, LON, ALT,
                                        when_unix=T, tolerance_deg=0.01)
    assert res["matches"] == []
    assert res["best"] is None


# ── 4. GNSS ────────────────────────────────────────────────────
def test_gnss_sky_view_aggregates_constellations():
    lines = [
        "$GPGSV,1,1,02,01,45,120,40,02,20,200,30",
        "$GBGSV,1,1,02,05,60,180,35,06,15,090,28",
    ]
    view = gnss_orientation.gnss_sky_view(lines)
    assert view["total"] == 4
    assert view["constellations"]["GPS"]["count"] == 2
    assert view["constellations"]["北斗"]["count"] == 2
    names = {s["constellation"] for s in view["satellites"]}
    assert names == {"GPS", "北斗"}


def test_gnss_checksum_validation():
    from mbdsdr_ai.serial_gnss import nmea_checksum
    body = "GPGSV,1,1,02,01,45,120,40,02,20,200,30"
    good = f"${body}*{nmea_checksum(body):02X}"
    assert gnss_orientation.gnss_sky_view([good])["total"] == 2
    bad = good[:-2] + "00"
    view = gnss_orientation.gnss_sky_view([bad])
    assert view["total"] == 0
    assert view["skipped_lines"] == 1


def test_estimate_heading_circular_mean():
    matches = [
        {"gnss_az_deg": 135.0, "device_az_deg": 105.0, "snr_db": 40},
        {"gnss_az_deg": 200.0, "device_az_deg": 170.0, "snr_db": 35},
    ]
    res = gnss_orientation.estimate_heading_from_matches(matches)
    assert res["ok"] is True
    assert res["yaw_deg"] == pytest.approx(30.0, abs=1e-6)
    assert res["n"] == 2


def _Rz(yaw, pitch, roll):
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    Rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]], dtype=float)
    Ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]], dtype=float)
    Rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]], dtype=float)
    return Rz @ Ry @ Rx


def _azalt_from_vec(v):
    az = math.degrees(math.atan2(v[1], v[0])) % 360.0
    alt = math.degrees(math.asin(max(-1.0, min(1.0, v[2]))))
    return az, alt


def test_orientation_from_two_references_recovers_euler():
    yaw, pitch, roll = 30.0, 5.0, 2.0
    R = _Rz(math.radians(yaw), math.radians(pitch), math.radians(roll))
    world = [
        (135.0, 40.0), (210.0, 25.0), (20.0, 60.0),
    ]
    pairs = []
    for az, el in world:
        a = math.radians(az)
        e = math.radians(el)
        b = np.array([math.cos(e) * math.cos(a),
                      math.cos(e) * math.sin(a),
                      math.sin(e)])
        dev = R.T @ b  # 设备系向量
        daz, del_ = _azalt_from_vec(dev)
        pairs.append({"true_az_deg": az, "true_el_deg": el,
                      "device_az_deg": daz, "device_el_deg": del_})
    res = gnss_orientation.orientation_from_reference(pairs)
    assert res["ok"] is True
    assert res["n"] == 3
    assert res["yaw_deg"] == pytest.approx(30.0, abs=0.05)
    assert res["pitch_deg"] == pytest.approx(5.0, abs=0.05)
    assert res["roll_deg"] == pytest.approx(2.0, abs=0.05)
    assert res["rms_error_deg"] < 0.01


def test_orientation_from_gnss_view_pairs_by_id():
    lines = [
        "$GPGSV,1,1,02,01,45,120,40,02,20,200,30",
        "$GBGSV,1,1,02,05,60,180,35,06,15,090,28",
    ]
    view = gnss_orientation.gnss_sky_view(lines)
    # 设备系测得方位 = 真实方位 - 30°（即设备相对北偏了 -30°）
    measured = [
        {"id": 1, "constellation": "GPS", "az_deg": 90.0, "alt_deg": 45.0},
        {"id": 5, "constellation": "北斗", "az_deg": 150.0, "alt_deg": 60.0},
    ]
    res = gnss_orientation.orientation_from_gnss_view(view, measured)
    assert res["ok"] is True
    assert res["matched"] == 2
    assert res["yaw_deg"] == pytest.approx(30.0, abs=0.01)


# ── 5. 天气评分与注入源 ────────────────────────────────────────
def test_weather_score_monotonic_in_cloud():
    clear = sky_weather.score_observing_hour({"cloud_cover": 0.0,
                                              "precipitation_probability": 0.0})
    overcast = sky_weather.score_observing_hour({"cloud_cover": 100.0,
                                                 "precipitation_probability": 90.0})
    assert clear["score"] == pytest.approx(100.0)
    assert overcast["score"] < 30.0
    assert overcast["grade"] == "bad"
    assert overcast["reasons"]


def _fake_open_meteo(lat, lon):
    times = []
    clouds = []
    for h in range(48):
        from datetime import datetime, timedelta, timezone
        t = datetime(2026, 12, 1, 0, tzinfo=timezone.utc) + timedelta(hours=h)
        times.append(t.strftime("%Y-%m-%dT%H:%M"))
        clouds.append(5.0)
    return {"hourly": {"time": times, "cloud_cover": clouds,
                       "precipitation_probability": [0.0] * 48,
                       "visibility": [30000.0] * 48,
                       "relative_humidity_2m": [60.0] * 48,
                       "wind_speed_10m": [5.0] * 48}}


def test_fetch_weather_injected_source():
    wx = sky_weather.fetch_weather(LAT, LON, fetcher=_fake_open_meteo)
    assert wx["available"] is True
    assert len(wx["hourly"]) == 48
    assert wx["hourly"][0]["unix"] > 0


def test_plan_observing_night_with_injected_weather():
    wx = sky_weather.fetch_weather(LAT, LON, fetcher=_fake_open_meteo)
    plan = sky_weather.plan_observing_night(
        LAT, LON, altitude_m=ALT, local_date=date(2026, 12, 1),
        when_unix=T, weather=wx, max_targets=5, include_satellites=False)
    assert plan["verdict"] in ("good", "marginal")
    assert plan["night_window"]["start_unix"] < plan["night_window"]["end_unix"]
    assert plan["best_window"] is not None
    assert plan["observe_reference_unix"] > 0
    assert isinstance(plan["targets"], list)


# ── 6. 指向解算 ────────────────────────────────────────────────
def _jd(unix_s):
    return float(unix_s) / 86400.0 + 2440587.5


def test_pointing_solver_matches_celestial_chain(station):
    ra, dec = 101.287, -16.716
    v = j2000_to_altaz(vec_from_radec(ra, dec), station, _jd(T))
    az_ref, alt_ref = azalt_from_vec(v)

    res = pointing_solver.solve_pointing(
        {"ra_deg": ra, "dec_deg": dec},
        {"latitude_deg": LAT, "longitude_deg": LON, "altitude_m": ALT},
        when_unix=T)
    assert res["ok"] is True
    assert res["horizontal"]["az_deg"] == pytest.approx(az_ref, abs=1e-3)
    assert res["horizontal"]["alt_deg"] == pytest.approx(alt_ref, abs=1e-3)
    assert res["command"]["rotctld_line"].startswith("P ")
    assert res["visibility"]["above_horizon"] == (alt_ref > 0)


def test_pointing_solver_altaz_roundtrip(station):
    az, alt = 135.0, 45.0
    res = pointing_solver.solve_pointing(
        {"az_deg": az, "alt_deg": alt},
        {"latitude_deg": LAT, "longitude_deg": LON, "altitude_m": ALT},
        when_unix=T)
    assert res["equatorial"]["ra_deg"] is not None
    assert res["equatorial"]["dec_deg"] is not None
    assert res["mount"]["type"] == "altaz"
    assert res["command"]["gimbal"]["servo_us_az"] is not None
    assert res["visibility"]["reachable"] is True


def test_pointing_solver_reports_unreachable():
    res = pointing_solver.solve_pointing(
        {"az_deg": 10.0, "alt_deg": 10.0},
        {"latitude_deg": LAT, "longitude_deg": LON, "altitude_m": ALT},
        when_unix=T, limits={"alt_min_deg": 30.0})
    assert res["visibility"]["reachable"] is False
    assert res["notes"]


# ── 7. 时间基准 ────────────────────────────────────────────────
def test_time_baseline_ntp_injection_and_failure_keeps_offset():
    tb = TimeBaseline()
    ok = tb.sync_ntp(ntp_fn=lambda *a, **k: {
        "reachable": True, "local_clock_skew_s": 2.5,
        "round_trip_s": 0.1})
    assert ok["ok"] is True
    assert tb.offset_s == pytest.approx(2.5)
    assert tb.uncertainty_s == pytest.approx(0.05)
    assert tb.now_unix() - time.time() == pytest.approx(2.5, abs=0.3)

    fail = tb.sync_ntp(ntp_fn=lambda *a, **k: {
        "reachable": False, "error": "unreachable"})
    assert fail["ok"] is False
    assert tb.offset_s == pytest.approx(2.5)  # 失败不改基准


def test_time_baseline_gnss_sync():
    tb = TimeBaseline()
    local = time.time()
    res = tb.sync_gnss(local + 1.25, local_unix=local, uncertainty_s=0.01)
    assert res["ok"] is True
    assert tb.source == "gnss"
    assert tb.offset_s == pytest.approx(1.25, abs=1e-6)


# ── 8. 工具注册 ────────────────────────────────────────────────
def test_sky_layer_tools_registered_and_callable():
    reg = ToolRegistry()
    register_sky_layer_tools(reg)
    expected = {
        "astro_visible_objects", "astro_resolve_pointing", "astro_object_info",
        "astro_night_plan", "astro_weather", "satellite_pass_windows",
        "gnss_sky_view", "gnss_estimate_heading",
        "orientation_from_reference", "gnss_orientation_chain",
        "pointing_solve",
        "time_baseline_sync", "time_baseline_status",
        "time_baseline_start", "time_baseline_stop", "time_baseline_now",
    }
    assert expected <= set(reg.tools)
    for name in expected:
        desc = reg.tools[name]["definition"]["function"]["description"]
        assert len(desc.strip()) >= 30

    res = reg.call("astro_object_info", {
        "name": "Sirius", "observer_lat": LAT, "observer_lon": LON,
        "when_unix": T,
    })
    assert res.success is True
    assert res.data.get("found") is True

    res2 = reg.call("gnss_sky_view", {
        "lines": ["$GPGSV,1,1,01,01,45,120,40"]})
    assert res2.success is True
    assert res2.data.get("total") == 1


def test_split_user_tle_records():
    from mbdsdr_ai.sky_layer_tools import _split_tle_records
    lines = [
        "SAT-A",
        "1 AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "2 AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "SAT-B",
        "1 BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
        "2 BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
    ]
    recs = _split_tle_records(lines)
    assert len(recs) == 2
    assert recs[0][0] == "SAT-A"
    assert recs[1][0] == "SAT-B"


def test_sky_tools_missing_station_is_honest(monkeypatch):
    from mbdsdr_ai import station as station_mod
    monkeypatch.setattr(station_mod, "station_from_config",
                        lambda *a, **k: station_mod.StationFix(source="none"))
    # 无参数且无配置/观测者时，必须报缺坐标而不是用默认城市
    from mbdsdr_ai import sky_layer_tools
    reg = ToolRegistry()
    sky_layer_tools.register_sky_layer_tools(reg)
    res = reg.call("astro_visible_objects", {})
    assert res.success is False
    assert "observer_lat" in res.content or "观测者" in res.content

def test_visible_satellites_empty_list_carries_reason(monkeypatch):
    """空清单必须带 degraded 说明（不能把「查不到」呈现成「刚好没有」）。

    这条钉住 visible_satellites_now 的收尾分支：轨道层正常返回空列表时，
    degraded 里仍然要有 no_satellite_above_threshold。
    """
    import mbdsdr_ai.orbit as orbit

    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    monkeypatch.setattr(orbit, "visible_satellites", lambda *a, **k: [])

    res = sky_resolver.visible_satellites_now(0.0, 0.0, 0.0,
                                             min_elevation_deg=10.0)
    assert res["count"] == 0 and res["satellites"] == []
    assert any(d.get("reason") == "no_satellite_above_threshold"
               for d in res["degraded"]), res["degraded"]


def test_visible_satellites_uses_public_network_gate(monkeypatch):
    """反证：轨道层能返回数据时，清单不得因「导入私有别名」失败而永远为空。

    2026-12-13 实测缺陷：`from .orbit import _network_disabled` 一直抛
    ImportError，被同一个 try 吞掉后 visible_satellites_now 永远返回
    `satellite_unavailable` 空清单（astro_visible_objects 的 satellites 段
    因此长期为空）。这里用假轨道层证伪「永远空」。
    """
    import mbdsdr_ai.orbit as orbit

    fake = [{"satellite": "ISS", "azimuth": 120.0, "elevation": 35.0,
             "range_km": 420.0, "range_rate_kms": -1.2, "sunlit": True,
             "epoch": "2026-12-13T00:00:00Z"}]
    monkeypatch.setattr(orbit, "visible_satellites", lambda *a, **k: list(fake))
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)

    res = sky_resolver.visible_satellites_now(0.0, 0.0, 0.0,
                                             min_elevation_deg=5.0)
    assert res["count"] == 1, res
    assert res["satellites"][0]["name"] == "ISS"
    assert not any(d.get("reason") == "satellite_unavailable"
                   for d in res["degraded"]), res["degraded"]


def test_visible_satellites_marks_offline_mode(monkeypatch):
    """禁网时清单必须带 offline 说明（离线/无缓存要能区分）。"""
    import mbdsdr_ai.orbit as orbit

    monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    monkeypatch.setattr(orbit, "visible_satellites", lambda *a, **k: [])

    res = sky_resolver.visible_satellites_now(0.0, 0.0, 0.0)
    assert any(d.get("reason") == "offline" for d in res["degraded"]), res

def test_weather_offline_gate_reflects_env(monkeypatch):
    """天气模块的离线门必须真的读环境变量（旧实现恒 False）。

    2026-12-13 实测缺陷：`from .orbit import _network_disabled` 抛 ImportError
    被吞，`_offline()` 永远 False——离线时仍按在线路径走。
    """
    monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    assert sky_weather._offline() is True
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    assert sky_weather._offline() is False
