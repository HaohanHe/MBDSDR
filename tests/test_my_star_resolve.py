# SPDX-License-Identifier: MIT
"""``resolve_my_star`` 的确定性、全序平局与十个错误码。"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest

from mbdsdr_ai.celestial_geometry import (
    GroundStation,
    altaz_to_j2000,
    radec_from_vec,
    vec_from_azalt,
)
from mbdsdr_ai.skyengine import my_star as ms

_UTC = dt.timezone.utc
_AT = "2026-07-15T13:00:00Z"


def _jd():
    return ms.utc_to_jd(dt.datetime(2026, 7, 15, 13, 0, tzinfo=_UTC))


def _j2000_for_altaz(az_deg, alt_deg):
    """反解坐标链：给定地平 alt/az，求 J2000 RA/Dec（与 resolve 同一链）。"""
    station = GroundStation(0.0, 0.0, 0.0)
    vector = altaz_to_j2000(vec_from_azalt(az_deg, alt_deg), station,
                            _jd(), _jd())
    return radec_from_vec(vector)


class FakeCatalog:
    """只提供 resolve 需要的只读字段（鸭子类型，非 StarCatalog 子类）。"""

    def __init__(self, rows, sha="c" * 64):
        self.meta = {"data_sha256": sha, "source": "HYG v4.1"}
        self.hyg_id = np.asarray([r["hyg_id"] for r in rows], dtype=np.int32)
        self.ra_deg = np.asarray([r["ra_deg"] for r in rows], dtype=float)
        self.dec_deg = np.asarray([r["dec_deg"] for r in rows], dtype=float)
        self.vmag = np.asarray([r["vmag"] for r in rows], dtype=float)
        self.dist_pc = np.asarray([r.get("dist_pc", 10.0) for r in rows],
                                  dtype=float)
        self.name = np.asarray([r["proper"] for r in rows])
        self.con = np.asarray([r.get("con", "Tst") for r in rows])


def _fillers(start_id=100, count=19, alt=-30.0):
    spacing = 360.0 / (count + 2)   # 不允许首尾在 0/360 处重合
    rows = []
    for i in range(count):
        ra, dec = _j2000_for_altaz(i * spacing, alt)
        rows.append({"hyg_id": start_id + i, "ra_deg": ra, "dec_deg": dec,
                     "vmag": 1.4, "proper": f"Filler{i}", "con": "Tst"})
    return rows


def _synthetic(rows):
    rows = list(rows) + _fillers(count=21 - len(rows))
    sha = "c" * 64
    catalog = FakeCatalog(rows, sha=sha)
    payload = {
        "schema": ms.LIST_SCHEMA,
        "list_id": ms.LIST_ID,
        "catalog": "HYG v4.1",
        "catalog_sha256": sha,
        "epoch": "J2000",
        "threshold_vmag": 1.5,
        "threshold_op": "<",
        "dedupe_deg": 0.2,
        "count": 21,
        "star_ids": [r["hyg_id"] for r in rows],
        "generated_utc": "2026-12-01T00:00:00Z",
    }
    names = {"by_hyg": {r["hyg_id"]: f"名{r['hyg_id']}" for r in rows},
             "culture": {}}
    return catalog, payload, names


def _run(catalog, payload, names, **overrides):
    base = {
        "list_id": ms.LIST_ID,
        "lat_deg": 0.0,
        "lon_deg": 0.0,
        "elev_m": 0.0,
        "site_source": "manual",
        "at_utc": _AT,
    }
    base.update(overrides)
    return ms.resolve_my_star(
        base, catalog=catalog, list_payload=payload,
        list_enforce_pinned=False, list_name_tables=names)


def _tie_catalog(vmag_a=1.0, vmag_b=1.0):
    # 两颗星都反解到 alt=30°，方位差 180°：高度严格相同，只能靠 vmag/hyg_id。
    ra_a, dec_a = _j2000_for_altaz(90.0, 30.0)
    ra_b, dec_b = _j2000_for_altaz(270.0, 30.0)
    rows = [
        {"hyg_id": 10, "ra_deg": ra_a, "dec_deg": dec_a,
         "vmag": vmag_a, "proper": "TieA", "con": "Tst"},
        {"hyg_id": 20, "ra_deg": ra_b, "dec_deg": dec_b,
         "vmag": vmag_b, "proper": "TieB", "con": "Tst"},
    ]
    return _synthetic(rows)


def _alt_catalog():
    # alt 80 vs 70：较暗但更高的星必须胜出。
    ra_hi, dec_hi = _j2000_for_altaz(0.0, 80.0)
    ra_lo, dec_lo = _j2000_for_altaz(0.0, 70.0)
    rows = [
        {"hyg_id": 30, "ra_deg": ra_hi, "dec_deg": dec_hi, "vmag": 1.4,
         "proper": "High", "con": "Tst"},
        {"hyg_id": 40, "ra_deg": ra_lo, "dec_deg": dec_lo, "vmag": 0.1,
         "proper": "BrightLow", "con": "Tst"},
    ]
    return _synthetic(rows)


# ---------------------------------------------------------------------------
# 真实星表夹具（§8.1）
# ---------------------------------------------------------------------------
def _real_payload(lat, lon, at=_AT, **extra):
    payload = {
        "list_id": ms.LIST_ID,
        "lat_deg": lat,
        "lon_deg": lon,
        "elev_m": 50.0,
        "site_source": "gnss",
        "accuracy_m": 8.0,
        "at_utc": at,
    }
    payload.update(extra)
    return payload


def test_beijing_fixture_matches_spec():
    result = ms.resolve_my_star(_real_payload(39.9, 116.4))
    assert result["ok"] is True
    assert result["star"]["hyg_id"] == 90979
    assert result["star"]["proper"] == "Vega"
    assert result["star"]["name_zh"] == "织女一"
    assert result["star"]["constellation"] == "Lyr"
    assert result["snapshot"]["az_deg"] == pytest.approx(81.1, abs=0.05)
    assert result["snapshot"]["alt_deg"] == pytest.approx(63.3, abs=0.05)
    assert result["snapshot"]["sun_alt_deg"] == pytest.approx(-12.9, abs=0.05)
    assert result["snapshot"]["margin_deg"] == pytest.approx(6.9, abs=0.1)
    assert result["snapshot"]["visibility"] == "twilight"
    assert result["snapshot"]["boundary_case"] is False
    assert result["snapshot"]["altitude_model"] == "geometric_no_refraction"


@pytest.mark.parametrize("lat,lon,at,hyg_id", [
    (39.9, 116.4, _AT, 90979),
    (31.23, 121.47, _AT, 90979),
    (45.8, 126.53, _AT, 90979),
    (23.13, 113.26, _AT, 69451),
    (24.88, 102.83, _AT, 69451),
    (43.83, 87.62, _AT, 69451),
    (-33.87, 151.21, "2026-07-15T11:00:00Z", 80519),
])
def test_site_table_matches_spec(lat, lon, at, hyg_id):
    result = ms.resolve_my_star(_real_payload(lat, lon, at=at))
    assert result["ok"] is True
    assert result["star"]["hyg_id"] == hyg_id


def test_same_input_same_output_and_hash():
    payload = _real_payload(39.9, 116.4)
    first = ms.resolve_my_star(payload)
    for _ in range(5):
        again = ms.resolve_my_star(payload)
        assert again["star"]["hyg_id"] == first["star"]["hyg_id"]
        assert again["inputs_sha256"] == first["inputs_sha256"]


def test_different_site_can_change_star():
    beijing = ms.resolve_my_star(_real_payload(39.9, 116.4))
    guangzhou = ms.resolve_my_star(_real_payload(23.13, 113.26))
    assert beijing["star"]["hyg_id"] != guangzhou["star"]["hyg_id"]
    assert beijing["inputs_sha256"] != guangzhou["inputs_sha256"]


def test_daylight_is_ok_not_error():
    result = ms.resolve_my_star(_real_payload(39.9, 116.4,
                                              at="2026-07-15T04:00:00Z"))
    assert result["ok"] is True
    assert result["snapshot"]["visibility"] == "day"


# ---------------------------------------------------------------------------
# 全序平局：alt desc -> vmag asc -> hyg_id asc（不允许随机/哈希）
# ---------------------------------------------------------------------------
def test_tie_breaks_by_hyg_id_deterministically():
    catalog, payload, names = _tie_catalog()
    for _ in range(50):
        result = _run(catalog, payload, names)
        assert result["ok"] is True
        assert result["star"]["hyg_id"] == 10
        assert result["snapshot"]["margin_deg"] == pytest.approx(0.0)
        assert result["snapshot"]["boundary_case"] is True


def test_tie_breaks_by_vmag_before_hyg_id():
    catalog, payload, names = _tie_catalog(vmag_a=1.2, vmag_b=0.8)
    result = _run(catalog, payload, names)
    assert result["star"]["hyg_id"] == 20


def test_alt_desc_primary_beats_brightness():
    catalog, payload, names = _alt_catalog()
    result = _run(catalog, payload, names)
    assert result["star"]["hyg_id"] == 30


def test_method_b_uses_pose_direction():
    catalog, payload, names = _alt_catalog()
    pose = {"az_deg": 0.0, "alt_deg": 90.0, "accuracy_deg": 1.0,
            "at_utc": _AT}
    result = _run(catalog, payload, names, method="view_ray_nearest_v1",
                  pose=pose)
    assert result["ok"] is True
    assert result["star"]["hyg_id"] == 30
    assert result["snapshot"]["pose_used"]["accuracy_deg"] == 1.0


# ---------------------------------------------------------------------------
# 十个错误码
# ---------------------------------------------------------------------------
def _assert_error(payload, code, **kwargs):
    result = ms.resolve_my_star(payload, **kwargs)
    assert result["ok"] is False, result
    assert result["error"] == code, result
    assert "star" not in result
    return result


def test_unknown_list():
    _assert_error({**_real_payload(39.9, 116.4), "list_id": "nope"},
                  "unknown_list")


def test_invalid_argument_type_range_enum():
    _assert_error(_real_payload(91.0, 116.4), "invalid_argument")
    _assert_error(_real_payload(39.9, 116.4, min_alt_deg=70), "invalid_argument")
    _assert_error(_real_payload(39.9, 116.4, fallback_alt_deg=20,
                                min_alt_deg=15), "invalid_argument")
    _assert_error({**_real_payload(39.9, 116.4),
                   "site_source": "gps"}, "invalid_argument")
    _assert_error({"list_id": ms.LIST_ID, "lat_deg": 39.9, "lon_deg": 116.4,
                   "site_source": "gnss", "at_utc": _AT}, "invalid_argument")
    _assert_error({**_real_payload(39.9, 116.4), "vmag": 0.03},
                  "invalid_argument")
    _assert_error({**_real_payload(39.9, 116.4), "user_id": "u1"},
                  "invalid_argument")


def test_invalid_time():
    _assert_error(_real_payload(39.9, 116.4, at="not-a-time"), "invalid_time")
    _assert_error(_real_payload(39.9, 116.4, at="2026-07-15"), "invalid_time")
    _assert_error(_real_payload(39.9, 116.4, at="1999-12-31T23:59:59Z"),
                  "invalid_time")
    _assert_error(_real_payload(39.9, 116.4, at="2100-01-01T00:00:01Z"),
                  "invalid_time")


def test_no_site():
    _assert_error({"list_id": ms.LIST_ID, "site_source": "default",
                   "at_utc": _AT}, "no_site")


def test_unknown_method():
    _assert_error(_real_payload(39.9, 116.4, method="random_pick"),
                  "unknown_method")


def test_pose_unavailable():
    _assert_error(_real_payload(39.9, 116.4, method="view_ray_nearest_v1"),
                  "pose_unavailable")
    _assert_error(_real_payload(
        39.9, 116.4, method="view_ray_nearest_v1",
        pose={"az_deg": 0, "alt_deg": 90, "accuracy_deg": 8,
              "at_utc": _AT}), "pose_unavailable")


def test_stale_pose():
    _assert_error(_real_payload(
        39.9, 116.4, method="view_ray_nearest_v1",
        pose={"az_deg": 0, "alt_deg": 90, "accuracy_deg": 1,
              "at_utc": "2026-07-15T12:59:50Z"}), "stale_pose")


def test_no_candidate_does_not_pick_below_horizon():
    rows = _fillers(count=21, alt=-30.0)
    catalog, payload, names = _synthetic(rows)
    result = _run(catalog, payload, names)
    assert result["ok"] is False
    assert result["error"] == "no_candidate"
    assert "star" not in result


def test_list_conflict_is_reported_for_drifted_artifact():
    import copy
    import json

    with open(ms.FIRST_MAGNITUDE_ARTIFACT_PATH, "r", encoding="utf-8") as fh:
        artifact = json.load(fh)
    broken = copy.deepcopy(artifact)
    broken["threshold_vmag"] = 1.5001
    result = ms.resolve_my_star(
        _real_payload(39.9, 116.4), list_payload=broken)
    assert result["ok"] is False
    assert result["error"] == "list_conflict"


def test_list_unavailable_does_not_recompute():
    catalog, payload, names = _tie_catalog()
    broken = dict(payload)
    broken["count"] = 20
    broken["star_ids"] = broken["star_ids"][:-1]
    result = ms.resolve_my_star(
        _real_payload(0.0, 0.0), catalog=catalog, list_payload=broken,
        list_enforce_pinned=False, list_name_tables=names)
    assert result["ok"] is False
    assert result["error"] == "list_unavailable"
    assert "star" not in result


# ---------------------------------------------------------------------------
# §3.8 文案机检（通过/拒绝示例）
# ---------------------------------------------------------------------------
def test_my_star_copy_passes_qualifier():
    result = ms.validate_my_star_copy(
        "此刻，在北京，离你头顶最近的一等星是织女一。",
        visibility="night", site_source="gnss")
    assert result["ok"] is True


def test_my_star_copy_rejects_fate_and_unqualified_facts():
    fate = ms.validate_my_star_copy("织女一注定守护你。", visibility="night")
    assert "MS_NO_FATE" in [v["code"] for v in fate["violations"]]
    assert "MS_QUALIFIER" in [v["code"] for v in fate["violations"]]

    facts = ms.validate_my_star_copy(
        "此刻，属于你的星，星等 0.03。", visibility="night")
    assert "MS_NO_STAR_ATTR" in [v["code"] for v in facts["violations"]]


def test_my_star_copy_requires_visibility_note():
    result = ms.validate_my_star_copy("此刻，头顶最近的是织女一。",
                                      visibility="twilight")
    assert "MS_VISIBILITY" in [v["code"] for v in result["violations"]]
