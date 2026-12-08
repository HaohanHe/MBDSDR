# SPDX-License-Identifier: MIT
"""卫星接收计划：从逐星档案生成可执行步骤，不碰硬件、不猜参数。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "tests" / "fixtures"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from tle_samples import NOAA19_TLE, TEST_TLE  # noqa: E402

METEOR_TLE = TEST_TLE["METEOR M2"]

from mbdsdr_ai.sat_reception import build_reception_plan  # noqa: E402

START = 1790371200.0  # 2026-09-26T00:00:00Z，固定几何，不绑墙钟
STATION = {"observer_lat": 40.39417, "observer_lon": 117.575, "observer_alt_m": 50.0}


def _plan(name="NOAA 19", **kw):
    params = dict(STATION, start_unix=START, hours_ahead=24.0,
                  min_elevation_deg=5.0)
    params.update(kw)
    return build_reception_plan(name, **params)


def test_noaa_plan_selects_archive_downlink_and_apt_decoder():
    plan = _plan(tle_line1=NOAA19_TLE[0], tle_line2=NOAA19_TLE[1])
    assert plan["ok"] is True, plan["blockers"]
    assert plan["satellite"]["norad_cat_id"] == 33591
    assert plan["downlink"]["freq_hz"] == 137_100_000.0
    assert plan["downlink"]["mode"] == "apt"
    assert plan["receiver"]["demod_mode"] == "WFM"
    assert plan["decoder"]["tool"] == "sdr_decode_noaa_apt"
    assert plan["decoder"]["params"]["freq_mhz"] == 137.1
    assert plan["pass"]["status"] == "ok"
    tools = [s["tool"] for s in plan["steps"]]
    assert tools.index("sky_track_satellite") < tools.index("sdr_record_start")
    assert tools.index("sdr_record_stop") < tools.index("sdr_decode_noaa_apt")
    assert plan["safety"]["transmit_authorized"] is False


def test_meteor_plan_selects_lrpt_iq_decoder_and_symbol_sample_rate():
    plan = _plan("METEOR M2", tle_line1=METEOR_TLE[0], tle_line2=METEOR_TLE[1])
    assert plan["ok"] is True, plan["blockers"]
    assert plan["downlink"]["mode"] == "lrpt"
    assert plan["downlink"]["baud"] == 72000
    assert plan["receiver"]["sample_rate_hz"] == 288000
    assert plan["decoder"]["tool"] == "meteor_lrpt_decode_iq"
    assert plan["decoder"]["params"]["sample_rate"] == 288000
    assert plan["decoder"]["params"]["sps"] == 4
    assert plan["decoder"]["params"]["iq_path"] == "{{recording.path}}"


def test_multiple_downlinks_require_explicit_choice():
    plan = _plan("ISS (ZARYA)")
    assert plan["ok"] is False
    assert "ambiguous_downlink" in {b["code"] for b in plan["blockers"]}
    assert plan["downlink"] is None
    assert {c["mode"] for c in plan["downlink_choices"]} == {"nfm", "packet", "sstv"}

    chosen = _plan("ISS (ZARYA)", link_mode="packet")
    assert chosen["ok"] is True, chosen["blockers"]
    assert chosen["downlink"]["freq_hz"] == 145_825_000.0
    assert chosen["downlink"]["mode"] == "packet"


def test_qo100_does_not_invent_carrier_parameters(monkeypatch):
    calls = []

    def no_tle(*a, **kw):
        calls.append((a, kw))
        raise AssertionError("GEO needs_tle=false 不应查询 TLE")

    monkeypatch.setattr("mbdsdr_ai.sat_reception.orbit.fetch_tle_record", no_tle)
    plan = _plan("QO-100", link_mode="usb")
    assert calls == []
    assert plan["ok"] is False
    codes = {b["code"] for b in plan["blockers"]}
    assert "carrier_parameters_required" in codes
    assert plan["decoder"] is None
    assert any("载波" in b["message"] for b in plan["blockers"])


@pytest.mark.parametrize("link_mode", ["qo_100_nb", "qo100_nb"])
def test_qo100_profile_aliases_select_link_but_keep_carrier_blocker(link_mode):
    plan = _plan("QO-100", link_mode=link_mode)
    assert plan["downlink"]["profile"] == "qo_100_nb"
    assert plan["decoder"] is None
    assert "carrier_parameters_required" in {
        b["code"] for b in plan["blockers"]}


def test_missing_station_is_blocker_not_default_city(monkeypatch):
    monkeypatch.setattr("mbdsdr_ai.sat_reception.station_from_config",
                        lambda: __import__("mbdsdr_ai.station", fromlist=["StationFix"]).StationFix(source="none"))
    plan = build_reception_plan("NOAA 19", start_unix=START,
                                tle_line1=NOAA19_TLE[0], tle_line2=NOAA19_TLE[1])
    assert plan["ok"] is False
    assert "station_untrusted" in {b["code"] for b in plan["blockers"]}
    assert plan["station"]["trusted"] is False


def test_time_basis_failure_never_falls_back_to_wall_clock(monkeypatch):
    def boom():
        raise RuntimeError("engine offline")

    monkeypatch.setattr("mbdsdr_ai.sat_reception.get_time_engine", boom)
    plan = build_reception_plan(
        "NOAA 19", **STATION, tle_line1=NOAA19_TLE[0], tle_line2=NOAA19_TLE[1])
    assert plan["ok"] is False
    assert "time_basis_unavailable" in {b["code"] for b in plan["blockers"]}
    assert plan["pass"]["status"] == "unavailable"


def test_missing_local_tle_is_offline_blocker(monkeypatch):
    calls = []

    def no_cache(catnr, **kw):
        calls.append((catnr, kw))
        raise RuntimeError("no local TLE")

    monkeypatch.setattr("mbdsdr_ai.sat_reception.orbit.fetch_tle_record", no_cache)
    from mbdsdr_ai import sat_tracker
    monkeypatch.setattr(sat_tracker, "_BUILTIN_TLES", [])
    plan = _plan()
    assert plan["ok"] is False
    assert "tle_unavailable" in {b["code"] for b in plan["blockers"]}
    assert calls and all(kw.get("allow_network") is False for _, kw in calls)


def test_explicit_tle_bypasses_cache_and_marks_source(monkeypatch):
    def must_not_call(*a, **kw):
        raise AssertionError("显式 TLE 不应再读缓存")

    monkeypatch.setattr("mbdsdr_ai.sat_reception.orbit.fetch_tle_record", must_not_call)
    plan = _plan(tle_line1=NOAA19_TLE[0], tle_line2=NOAA19_TLE[1])
    assert plan["ok"] is True, plan["blockers"]
    assert plan["orbit"]["tle"]["source"] == "explicit"


def test_agent_tool_is_registered_read_only_and_returns_plan():
    from mbdsdr_ai.sdr_tools import register_sdr_tools
    from mbdsdr_ai.tool_registry import ToolRegistry

    class _FakeAgent:
        tool_registry = ToolRegistry()

    register_sdr_tools(_FakeAgent())
    res = _FakeAgent.tool_registry.call(
        "satellite_receive_plan",
        dict(STATION, satellite_name="NOAA 19", start_unix=START,
             tle_line1=NOAA19_TLE[0], tle_line2=NOAA19_TLE[1]))
    assert res.success is True
    assert res.data["ok"] is True
    assert res.data["decoder"]["tool"] == "sdr_decode_noaa_apt"


def test_mcp_surface_domain_and_read_only_flag():
    from mbdsdr_ai.core.mcp_server import MCPToolSet, _TOOL_DOMAIN

    assert _TOOL_DOMAIN.get("satellite_receive_plan") == "卫星链路"
    full = MCPToolSet().tools_list_result({"detail": "schema"})[0]
    tools = {t["name"]: t for dom in full["domains"] for t in dom["tools"]}
    assert "satellite_receive_plan" in tools
    assert tools["satellite_receive_plan"]["write"] is False



# ---------------------------------------------------------------- 全目录覆盖
# 云端 2026-12 改了逐星档案（QO-100 改 usb/raw + LNB，新增 ASRTU-1/静安梦想星）。
# 这里对**每一条链路**跑一遍计划，钉死「换星只换配置」：新增星/新模式若没有
# 接收器映射，本测试立刻红，不再只靠 QO-100 一个样本。
_CATALOG = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "sat_links.json").read_text("utf-8"))

#: mode → 接收机解调方式（与 _receiver_decoder 的登记表一致）。
_MODE_DEMOD = {
    "apt": "WFM", "lrpt": "IQ", "nfm": "NFM", "fm": "FM",
    "bpsk": "IQ", "packet": "IQ", "usb": "USB", "raw": "IQ", "cw": "USB",
    "sstv": "NFM",
}


def test_sstv_maps_explicit_demod_and_blocks_when_missing():
    """SSTV 解调必须由链路声明：FM→NFM、USB→USB；缺声明不下发参数。"""
    from mbdsdr_ai.sat_reception import _receiver_decoder

    base = {"mode": "sstv", "freq_hz": 145_800_000.0, "demod": "fm"}
    receiver, decoder, blockers = _receiver_decoder(base, {"duration_s": 300})
    assert receiver["demod_mode"] == "NFM"
    assert decoder["tool"] == "sdr_decode_sstv"
    assert decoder["params"]["demod"] == "fm"
    assert blockers == []

    usb_receiver, usb_decoder, usb_blockers = _receiver_decoder(
        dict(base, demod="usb"), {})
    assert usb_receiver["demod_mode"] == "USB"
    assert usb_decoder["params"]["demod"] == "usb"
    # SSB 缺偏移：计划必须阻断，不能按 0 Hz 猜。
    assert {b["code"] for b in usb_blockers} == {"sstv_offset_required"}
    assert "offset_hz" not in usb_decoder["params"]

    _, lsb_decoder, lsb_blockers = _receiver_decoder(dict(base, demod="lsb"), {})
    assert lsb_decoder["params"]["demod"] == "lsb"
    assert {b["code"] for b in lsb_blockers} == {"sstv_offset_required"}

    _, offset_decoder, offset_blockers = _receiver_decoder(
        dict(base, demod="usb", carrier_offset_hz=1200.0), {})
    assert offset_decoder["params"]["offset_hz"] == 1200.0
    assert offset_blockers == []

    missing = {k: v for k, v in base.items() if k != "demod"}
    receiver, decoder, blockers = _receiver_decoder(missing, {})
    assert receiver["demod_mode"] is None
    assert decoder is None
    assert {b["code"] for b in blockers} == {"sstv_demod_required"}


def _catalog_cases():
    for key, entry in _CATALOG.items():
        if key.startswith("_"):
            continue
        name = entry.get("norad_name") or entry.get("display_name") or key
        seen = set()
        for link in entry.get("links") or []:
            mode = str(link.get("mode") or "").lower()
            if not mode or mode in seen:
                continue
            seen.add(mode)
            yield key, name, mode, link


@pytest.mark.parametrize("key,name,mode,link", list(_catalog_cases()),
                         ids=lambda v: str(v) if isinstance(v, str) else "")
def test_every_catalog_link_gets_a_receiver_mapping(key, name, mode, link):
    plan = build_reception_plan(name, start_unix=START, hours_ahead=24.0,
                                min_elevation_deg=5.0, link_mode=mode, **STATION)
    assert plan["downlink"] is not None, (key, mode, plan["blockers"])
    assert plan["receiver"]["demod_mode"] is not None, (key, mode)
    codes = {b["code"] for b in plan["blockers"]}
    if key == "qo_100":
        # GEO 线性转发器：载波中心不是唯一信号，必须显式阻断。
        assert plan["receiver"]["demod_mode"] == "IQ"
        assert "carrier_parameters_required" in codes
        assert plan["decoder"] is None
        return
    if mode == "sstv":
        # SSTV 的解调方式来自链路显式声明，不按体制统一假设。
        expected = {"fm": "NFM", "usb": "USB", "lsb": "LSB"}[link["demod"]]
    else:
        expected = _MODE_DEMOD[mode]
    assert plan["receiver"]["demod_mode"] == expected, (key, mode)
    if mode in ("apt", "lrpt"):
        assert plan["decoder"] and plan["decoder"]["tool"]
    elif mode in ("bpsk", "packet", "raw"):
        assert plan["decoder"]["tool"] == "sdr_analyze_recording"
    elif mode in ("nfm", "fm", "usb", "cw"):
        assert plan["decoder"] is None


@pytest.mark.parametrize("key,name,mode,link", list(_catalog_cases()),
                         ids=lambda v: str(v) if isinstance(v, str) else "")
def test_every_catalog_link_is_frequency_identifiable(key, name, mode, link):
    from mbdsdr_ai import sat_links as SL

    hits = SL.identify_by_freq(float(link["freq_hz"]), tolerance_hz=1_000.0)
    assert any(h["_link_name"] == key for h in hits), (key, mode, link["freq_hz"])
