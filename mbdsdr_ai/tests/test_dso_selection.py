# SPDX-License-Identifier: MIT
"""Full DSO selector LOD, cap, and shared-position tests."""

import numpy as np
import pytest

from mbdsdr_ai.astronomy.dso import DSOCatalog, DSOEntry
from mbdsdr_ai.astronomy.dso_selection import (
    FULL_DSO_MAX_CANDIDATES, select_dso_candidates,
)
from mbdsdr_ai.celestial_geometry import (
    GroundStation, azalt_from_vec, j2000_to_altaz, vec_from_radec,
    vec_from_radec_many,
)


def _entry(name, ra_deg, dec_deg, magnitude, size_arcmin):
    return DSOEntry(
        name=name,
        dso_type="galaxy",
        ra_hours=ra_deg / 15.0,
        dec_deg=dec_deg,
        magnitude=magnitude,
        size_arcmin=size_arcmin,
        constellation="Ori",
    )


def _catalog(entries):
    return DSOCatalog(entries, meta={"data_sha256": "synthetic"})


def test_vec_from_radec_many_matches_scalar():
    ra = np.asarray([0.0, 90.0, 266.4, 359.9])
    dec = np.asarray([0.0, 45.0, -28.94, 89.0])
    batch = vec_from_radec_many(ra, dec)
    for index in range(len(ra)):
        np.testing.assert_allclose(
            batch[index], vec_from_radec(ra[index], dec[index]), atol=1e-12)


def test_full_profile_cap_is_deterministic_and_brightest_first():
    entries = [
        _entry(f"NGC{index + 1}", 0.0, 60.0,
               5.0 + index / 1000.0, 10.0)
        for index in range(600)
    ]
    selection = select_dso_candidates(
        _catalog(entries), GroundStation(20.0, 10.0, 0.0, "fixed"),
        2461000.25, 0.0, 90.0, 120.0, 9.0, 800.0,
        full=True, cap=17)
    assert len(selection.entries) == 17
    assert selection.entries[0].name == "NGC1"
    assert selection.entries[-1].name == "NGC17"
    assert selection.matched_before_cap == 600
    assert selection.omitted == 583
    assert selection.cap == 17
    assert len(selection.az_deg) == len(selection.alt_deg) == 17


def test_default_full_cap_is_explicit():
    entries = [
        _entry(f"NGC{index + 1}", 0.0, 60.0, 5.0, 10.0)
        for index in range(FULL_DSO_MAX_CANDIDATES + 20)
    ]
    selection = select_dso_candidates(
        _catalog(entries), GroundStation(20.0, 10.0, 0.0, "fixed"),
        2461000.25, 0.0, 90.0, 120.0, 9.0, 800.0, full=True)
    assert len(selection.entries) == FULL_DSO_MAX_CANDIDATES
    assert selection.omitted == 20


def test_angular_size_and_unknown_size_lod():
    entries = [
        _entry("NGC1", 0.0, 60.0, 8.0, 10.0),
        _entry("NGC2", 0.0, 60.0, 8.0, 0.001),
        _entry("NGC3", 0.0, 60.0, 6.0, None),
        _entry("NGC4", 0.0, 60.0, 7.5, None),
    ]
    catalog = _catalog(entries)
    station = GroundStation(20.0, 10.0, 0.0, "fixed")
    jd = 2461000.25
    # 4 条条目同在 RA0/Dec60；10° 视场必须以它们的真实几何为中心才包得住，
    # 不能拿天顶当中心（那是 40°+ 的夹角，会把整批都过滤掉）。
    field_az, field_alt = azalt_from_vec(
        j2000_to_altaz(vec_from_radec(0.0, 60.0), station, jd))
    full = select_dso_candidates(
        catalog, station, jd, field_az, field_alt, 10.0, 8.0, 800.0,
        full=True)
    assert {entry.name for entry in full.entries} == {"NGC1", "NGC3"}
    assert full.min_size_arcmin == pytest.approx(0.2625)

    builtin = select_dso_candidates(
        catalog, station, jd, field_az, field_alt, 10.0, 8.0, 800.0,
        full=False)
    assert {entry.name for entry in builtin.entries} == {"NGC1", "NGC2"}


def test_full_profile_excludes_unknown_magnitude():
    catalog = _catalog([
        _entry("NGC1", 0.0, 60.0, 6.0, 10.0),
        _entry("NGC2", 0.0, 60.0, None, 10.0),
    ])
    selection = select_dso_candidates(
        catalog, GroundStation(20.0, 10.0, 0.0, "fixed"),
        2461000.25, 0.0, 90.0, 120.0, 9.0, 800.0, full=True)
    assert [entry.name for entry in selection.entries] == ["NGC1"]


def test_projection_and_radius_callbacks_run_before_cap():
    catalog = _catalog([
        _entry("NGC1", 0.0, 60.0, 5.0, 10.0),
        _entry("NGC2", 0.0, 60.0, 1.0, 10.0),
        _entry("NGC3", 0.0, 60.0, 6.0, 10.0),
        _entry("NGC4", 0.0, 60.0, 8.5, 0.001),
    ])

    def project(az, alt):
        return (np.asarray([10.0, 20.0, 30.0, 40.0]),
                np.asarray([10.0, 20.0, 30.0, 40.0]),
                np.asarray([True, False, True, True]))

    def radius(entries, az, alt):
        return np.asarray([2.0, 2.0, 2.0, 0.1])

    selection = select_dso_candidates(
        catalog, GroundStation(20.0, 10.0, 0.0, "fixed"),
        2461000.25, 0.0, 90.0, 120.0, 9.0, 800.0,
        full=True, cap=1, project_fn=project, radius_fn=radius)
    assert [entry.name for entry in selection.entries] == ["NGC1"]
    assert selection.matched_before_cap == 2
    assert selection.omitted == 1
    np.testing.assert_allclose(selection.screen_x, [10.0])
    np.testing.assert_allclose(selection.screen_y, [10.0])
    np.testing.assert_allclose(selection.radius_px, [2.0])


def test_horizon_gate_and_shared_positions():
    station = GroundStation(20.0, 10.0, 0.0, "fixed")
    jd = 2461000.25
    visible_ra, visible_dec = 83.8, -5.4
    visible_vector = vec_from_radec(visible_ra, visible_dec)
    visible_az, visible_alt = azalt_from_vec(
        j2000_to_altaz(visible_vector, station, jd))
    if visible_alt < 0:
        visible_ra = (visible_ra + 180.0) % 360.0
        visible_dec = -visible_dec
        visible_vector = vec_from_radec(visible_ra, visible_dec)
        visible_az, visible_alt = azalt_from_vec(
            j2000_to_altaz(visible_vector, station, jd))
    below_ra = (visible_ra + 180.0) % 360.0
    below_dec = -visible_dec
    catalog = _catalog([
        _entry("NGC1", visible_ra, visible_dec, 5.0, 10.0),
        _entry("NGC2", below_ra, below_dec, 5.0, 10.0),
    ])
    selection = select_dso_candidates(
        catalog, station, jd, visible_az, visible_alt,
        60.0, 9.0, 800.0, full=True)
    assert [entry.name for entry in selection.entries] == ["NGC1"]
    assert selection.alt_deg[0] == pytest.approx(visible_alt, abs=1e-9)
    assert selection.az_deg[0] == pytest.approx(visible_az, abs=1e-9)
    assert np.all(selection.alt_deg >= 0.0)
