# SPDX-License-Identifier: MIT
"""Milky Way texture provenance, orientation, and batch-transform tests."""

import numpy as np
import pytest

from mbdsdr_ai.astronomy import milkyway
from mbdsdr_ai.celestial_geometry import (
    GroundStation, altaz_to_j2000, altaz_to_j2000_many,
    radec_from_vec, radec_from_vec_many, vec_from_azalt,
)


def test_texture_metadata_and_hash():
    texture = milkyway.load_milkyway_texture()
    assert texture.rgb.shape == (1024, 2048, 3)
    assert texture.meta["creator"] == "Axel Mellinger"
    assert "proper credit" in texture.meta["license_text"]
    assert texture.meta["projection"] == "equirectangular_j2000_stellarium_v1"
    assert texture.meta["modifications"].startswith("Copied byte-for-byte")


def test_sampler_maps_pixel_centers_exactly():
    texture = milkyway.load_milkyway_texture()
    x, y = 1044, 676
    ra = (0.25 - (x + 0.5) / texture.width) * 360.0 % 360.0
    dec = (0.5 - (y + 0.5) / texture.height) * 180.0
    sampled = milkyway.sample_milkyway(texture, ra, dec)
    np.testing.assert_allclose(sampled, texture.rgb[y, x], atol=1e-6)


def test_sampler_wraps_longitude_and_clamps_poles():
    texture = milkyway.load_milkyway_texture()
    np.testing.assert_allclose(
        milkyway.sample_milkyway(texture, 0.0, 10.0),
        milkyway.sample_milkyway(texture, 360.0, 10.0), atol=1e-6)
    x = 123
    ra = (0.25 - (x + 0.5) / texture.width) * 360.0 % 360.0
    np.testing.assert_allclose(
        milkyway.sample_milkyway(texture, ra, 90.0),
        texture.rgb[0, x], atol=1e-6)
    np.testing.assert_allclose(
        milkyway.sample_milkyway(texture, ra, -90.0),
        texture.rgb[-1, x], atol=1e-6)


def test_daylight_suppression_is_continuous():
    assert milkyway.brightness_factor(0.0) == pytest.approx(0.65)
    assert milkyway.brightness_factor(1.0) == 0.0
    assert 0.0 < milkyway.brightness_factor(0.5) < 0.65
    assert milkyway.brightness_factor(float("nan")) == 0.0


def test_batch_inverse_matches_scalar_chain():
    station = GroundStation(20.0, 10.0, 0.0, "fixed")
    jd = 2461000.25
    vectors = np.asarray([
        vec_from_azalt(0.0, 0.0),
        vec_from_azalt(90.0, 30.0),
        vec_from_azalt(210.0, 65.0),
    ])
    batch = altaz_to_j2000_many(vectors, station, jd)
    for source, converted in zip(vectors, batch):
        np.testing.assert_allclose(
            converted, altaz_to_j2000(source, station, jd), atol=1e-10)
    ra, dec = radec_from_vec_many(batch)
    for vector, ra_deg, dec_deg in zip(batch, ra, dec):
        expected_ra, expected_dec = radec_from_vec(vector)
        assert ra_deg == pytest.approx(expected_ra, abs=1e-9)
        assert dec_deg == pytest.approx(expected_dec, abs=1e-9)
    zero_ra, zero_dec = radec_from_vec_many(np.zeros((1, 3)))
    assert zero_ra[0] == 0.0 and zero_dec[0] == 0.0


def test_loader_rejects_sha_mismatch(tmp_path):
    corrupt = tmp_path / "milkyway.png"
    corrupt.write_bytes(b"not the licensed texture")
    with pytest.raises(milkyway.MilkyWayUnavailable, match="SHA-256"):
        milkyway.load_milkyway_texture(str(corrupt))
