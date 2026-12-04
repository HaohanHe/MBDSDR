# SPDX-License-Identifier: MIT
"""P2-03 严格光学可见性：仰角 + 明确受晒，未知不冒充可见。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from mbdsdr_ai import orbit, sdr_tools, sky_satellites
from mbdsdr_ai.sat_illumination import optical_visibility


def _state(name, elevation, sunlit, az=0.0):
    return {
        "satellite": name,
        "elevation": float(elevation),
        "azimuth": float(az),
        "range_km": 500.0,
        "range_rate_kms": 0.5,
        "altitude_km": 400.0,
        "sunlit": sunlit,
    }


@pytest.mark.parametrize("elevation,sunlit,threshold,expected", [
    (5.0, True, 10.0, False),
    (5.0, None, 10.0, False),
    (20.0, True, 10.0, True),
    (20.0, False, 10.0, False),
    (20.0, None, 10.0, None),
    (float("nan"), True, 10.0, None),
    (None, True, 10.0, None),
])
def test_optical_visibility_tri_state(elevation, sunlit, threshold, expected):
    assert optical_visibility(elevation, sunlit,
                              min_elevation_deg=threshold) is expected


def test_optical_visibility_rejects_non_finite_threshold():
    with pytest.raises(ValueError):
        optical_visibility(20.0, True, min_elevation_deg=float("inf"))


def test_orbit_visible_satellites_strict_mode(monkeypatch):
    states = {
        "SUNLIT": _state("SUNLIT", 30.0, True),
        "UMBRA": _state("UMBRA", 25.0, False),
        "UNKNOWN": _state("UNKNOWN", 20.0, None),
        "LOW": _state("LOW", 5.0, True),
    }
    monkeypatch.setattr(orbit, "builtin_satellite_names", lambda _kind: list(states))
    monkeypatch.setattr(orbit, "compute_satellite_state",
                        lambda name, *_a, **_k: dict(states[name]))

    normal = orbit.visible_satellites(10.0, 20.0, min_elevation=10.0,
                                      satellite_type="all", when=123.0)
    assert [s["satellite"] for s in normal] == ["SUNLIT", "UMBRA", "UNKNOWN"]
    assert [s["optical_visible"] for s in normal] == [True, False, None]

    strict = orbit.visible_satellites(10.0, 20.0, min_elevation=10.0,
                                      satellite_type="all", when=123.0,
                                      require_sunlit=True)
    assert [s["satellite"] for s in strict] == ["SUNLIT"]
    assert strict[0]["optical_visible"] is True


def test_identify_satellites_strict_mode_does_not_trust_injected_filter():
    raw = [
        _state("SUNLIT", 45.0, True),
        _state("UMBRA", 45.0, False),
        _state("UNKNOWN", 45.0, None),
    ]
    result = sky_satellites.identify_satellites(
        0.0, 45.0, 90.0, 123.0, 10.0, 20.0,
        require_sunlit=True, visible_fn=lambda *_a, **_k: raw)
    assert result["matched"] is True
    assert [s["name"] for s in result["satellites"]] == ["SUNLIT"]
    assert result["satellites"][0]["optical_visible"] is True
    assert result["query"]["require_sunlit"] is True


def test_sdr_sky_tool_exposes_and_uses_strict_mode(monkeypatch):
    fix = SimpleNamespace(lat=10.0, lon=20.0, alt_m=0.0)
    monkeypatch.setattr(sdr_tools, "_resolve_station_args",
                        lambda *_a, **_k: (fix, {"trusted": True}))
    monkeypatch.setattr(sdr_tools, "_physics_now", lambda _args: 123.0)
    monkeypatch.setattr(sdr_tools, "_utc_local", lambda _t: ("UTC", "LOCAL"))
    captured = {}

    def fake_visible(*_args, **kwargs):
        captured.update(kwargs)
        return [_state("SUNLIT", 30.0, True)]

    monkeypatch.setattr(orbit, "visible_satellites", fake_visible)
    text = sdr_tools._satellite_sky_view({
        "latitude": 10.0, "longitude": 20.0,
        "require_sunlit": True, "timestamp": 123.0,
    })
    assert captured["require_sunlit"] is True
    assert "光学可见过滤: 开启（仅明确受晒）" in text
    assert "光学可见: 是" in text
