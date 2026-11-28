# SPDX-License-Identifier: MIT
"""QO-100 NB/WB 接收剖面的公开接口验收。"""
import json
import math
from pathlib import Path

import pytest

from mbdsdr_ai import sat_profile as SP
from mbdsdr_ai.acquisition import register_acquisition_tools
from mbdsdr_ai.tool_registry import ToolRegistry

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
PROFILE_NAMES = ("qo_100_nb", "qo_100_wb")
RX_NAMES = {"qo_100_nb": "QO-100-NB", "qo_100_wb": "QO-100-WB"}


def _profile_table():
    return json.loads((DATA_DIR / "sat_profiles.json").read_text(encoding="utf-8"))


@pytest.fixture()
def sat_tools():
    registry = ToolRegistry()
    SP.register_tool_registry(registry)
    return registry


@pytest.fixture()
def rx_tools():
    registry = ToolRegistry()
    register_acquisition_tools(registry)
    return registry


def test_qo100_profiles_are_discoverable_and_loadable(sat_tools):
    listed = sat_tools.call("sat_profile_list", {})
    assert listed.success
    assert set(PROFILE_NAMES) <= set(listed.data["profiles"])
    for name in PROFILE_NAMES:
        loaded = sat_tools.call("sat_profile_load", {"name": name})
        assert loaded.success, name
        assert loaded.data == SP.load_sat_profile(name)


def test_qo100_ranges_bandwidths_midpoints_and_provenance():
    table = _profile_table()
    for name in PROFILE_NAMES:
        profile = table[name]
        assert profile["source"] == "AMSAT Live Linear Satellites"
        assert profile["source_url"] == "https://www.amsat.org/live-linear-satellites/"
        assert profile["source_retrieved_at"] == "2026-11-25T02:51:18Z"
        assert "未做 OTA" in profile["honesty"] and "真机" in profile["honesty"]
        assert profile["orbit"] == "GEO"
        assert profile["band"] == "S/X"
        assert profile["pointing"] == "固定指向"
        assert profile["needs_tle"] is False
        for direction in ("uplink", "downlink"):
            link = profile[direction]
            low, high = link["freq_range_hz"]
            assert low < high
            assert high - low == link["bandwidth_hz"]
            assert link["freq_hz"] == (low + high) / 2
    assert table["qo_100_nb"]["downlink"]["spectrum_sense"] == "non_inverted"
    assert "ssb" in table["qo_100_nb"]["downlink"]["modulation"]
    assert "cw" in table["qo_100_nb"]["downlink"]["modulation"]
    assert "dvbs2_s2x" in table["qo_100_wb"]["downlink"]["modulation"]
    assert "datv" in table["qo_100_wb"]["downlink"]["modulation"]


def test_qo100_has_no_unified_frame_layout_or_fixed_carrier_parameters():
    layouts = json.loads((DATA_DIR / "frame_layouts.json").read_text(encoding="utf-8"))
    for name in PROFILE_NAMES:
        profile = SP.load_sat_profile(name)
        assert profile["frame_layout"] is None
        assert "没有统一帧布局" in profile["frame_layout_note"]
        assert "符号率" in profile["carrier_parameters_note"]
        assert "FEC" in profile["carrier_parameters_note"]
        assert "MODCOD" in profile["carrier_parameters_note"]
        assert profile["frame_layout"] not in layouts
        assert "coding" not in profile["downlink"]
        assert not {"sym_rate", "baud", "fec", "modcod"} & profile["downlink"].keys()


def test_qo100_rx_profiles_exact_lookup_and_ambiguous_prefix(rx_tools):
    table = _profile_table()
    for profile_name, rx_name in RX_NAMES.items():
        configured = table[profile_name]
        result = rx_tools.call("sat_rx_profile", {"name": rx_name})
        assert result.success, rx_name
        assert result.data["name"] == rx_name
        assert result.data["downlink_mhz"] == configured["downlink"]["freq_hz"] / 1e6
        assert result.data["uplink_mhz"] == configured["uplink"]["freq_hz"] / 1e6
        for field in ("band", "orbit", "pointing", "geo_longitude_deg",
                      "altitude_km", "needs_tle"):
            assert result.data[field] == configured[field]
        assert "未做 OTA" in result.data["notes"]
    ambiguous = rx_tools.call("sat_rx_profile", {"name": "QO-100"})
    assert ambiguous.success
    assert set(ambiguous.data["matches"]) == set(RX_NAMES.values())
    assert "更具体" in ambiguous.content


def test_qo100_geo_pointing_from_neutral_site_needs_no_tle(rx_tools):
    table = _profile_table()
    for profile_name, rx_name in RX_NAMES.items():
        configured = table[profile_name]
        assert configured["needs_tle"] is False
        result = rx_tools.call("geo_pointing", {
            "observer_lat_deg": 0.0,
            "observer_lon_deg": 0.0,
            "satellite": rx_name,
        })
        assert result.success, rx_name
        for field in ("azimuth_deg", "elevation_deg", "range_m"):
            assert math.isfinite(result.data[field])
        assert 0.0 <= result.data["azimuth_deg"] < 360.0
        assert -90.0 <= result.data["elevation_deg"] <= 90.0
        assert result.data["range_m"] > 0.0
        assert result.data["sat_longitude_deg"] == configured["geo_longitude_deg"]
        assert result.data["sat_altitude_km"] == configured["altitude_km"]


def test_qo100_rx_chain_args_do_not_invent_carrier_or_frame_parameters():
    for name in PROFILE_NAMES:
        profile = SP.load_sat_profile(name)
        args = SP.profile_to_rx_chain_args(profile)
        assert args == {"scheme": profile["downlink"]["modulation"]}
        assert not {"asm_word", "use_viterbi", "g1", "g2", "use_descramble",
                    "sym_rate", "baud", "fec", "modcod"} & args.keys()
