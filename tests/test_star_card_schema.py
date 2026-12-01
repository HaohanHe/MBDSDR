# SPDX-License-Identifier: MIT
"""星卡 schema、保存/读回与 §4.3 十条失效判定。"""

from __future__ import annotations

import copy
import json

import pytest

from mbdsdr_ai.skyengine import my_star as ms
from mbdsdr_ai.skyengine.star_catalog import get_catalog
from mbdsdr_ai.star_card import (
    CARD_SCHEMA,
    build_star_card,
    evaluate_star_card,
    get_star_card,
    load_star_card,
    save_star_card,
    validate_star_card,
)

_AT = "2026-07-15T13:00:00Z"


@pytest.fixture(scope="module")
def catalog():
    return get_catalog()


@pytest.fixture(scope="module")
def resolve_result():
    return ms.resolve_my_star({
        "list_id": ms.LIST_ID,
        "lat_deg": 39.9,
        "lon_deg": 116.4,
        "elev_m": 50.0,
        "site_source": "gnss",
        "accuracy_m": 8.0,
        "at_utc": _AT,
    })


@pytest.fixture()
def card(resolve_result):
    return build_star_card(resolve_result)


# ---------------------------------------------------------------------------
# schema 与保存
# ---------------------------------------------------------------------------
def test_built_card_schema(card):
    assert card["schema"] == CARD_SCHEMA
    assert card["card_id"] == "sc-20260715T1300Z-90979"
    assert card["status"] == "active"
    assert card["list"]["count"] == 21
    assert card["method"]["tie_break"] == ms.TIE_BREAK
    assert card["observer"]["site_source"] == "gnss"
    assert card["star"]["hyg_id"] == 90979
    assert card["snapshot"]["altitude_model"] == "geometric_no_refraction"
    assert card["verify"]["inputs_sha256"]
    assert validate_star_card(card)["ok"] is True


def test_save_load_and_get_active(card, tmp_path):
    path = save_star_card(card, directory=str(tmp_path))
    loaded = load_star_card(path)
    assert loaded == json.loads(json.dumps(card))
    result = get_star_card(path, recompute=False)
    assert result["ok"] is True
    assert result["status"] == "active"
    assert result["reasons"] == []
    assert result["display_snapshot"] is True


def test_get_with_real_catalog_recomputes_and_matches(card, catalog):
    result = get_star_card(card, catalog=catalog)
    assert result["status"] == "active"
    assert "recompute_mismatch" not in result["reasons"]
    assert result["display_snapshot"] is True


def test_save_is_idempotent_by_card_id(card, tmp_path):
    path1 = save_star_card(card, directory=str(tmp_path))
    changed = copy.deepcopy(card)
    changed["snapshot"]["alt_deg"] = 60.0
    path2 = save_star_card(changed, directory=str(tmp_path))
    assert path1 == path2
    assert load_star_card(path2)["snapshot"]["alt_deg"] == 60.0
    assert len([p for p in tmp_path.iterdir() if p.suffix == ".json"]) == 1


def test_save_rejects_badge_violation(card, tmp_path):
    broken = copy.deepcopy(card)
    broken["content"][0].pop("content_class")
    with pytest.raises(ValueError):
        save_star_card(broken, directory=str(tmp_path))


# ---------------------------------------------------------------------------
# 十条失效判定（用显式 context，逐条独立）
# ---------------------------------------------------------------------------
def _evaluate(card, **context):
    return evaluate_star_card(card, context)


def test_schema_invalid(card):
    broken = copy.deepcopy(card)
    broken.pop("schema")
    result = _evaluate(broken)
    assert result["status"] == "invalid"
    assert result["reasons"] == ["schema_invalid"]
    assert result["display_snapshot"] is False


def test_missing_required_field(card):
    broken = copy.deepcopy(card)
    broken.pop("star")
    result = _evaluate(broken)
    assert result["status"] == "invalid"
    assert result["reasons"] == ["missing_star"]
    assert result["display_snapshot"] is False


def test_stale_catalog_keeps_snapshot(card):
    result = _evaluate(card, catalog_sha256="f" * 64)
    assert result["status"] == "stale"
    assert "stale_catalog" in result["reasons"]
    assert result["display_snapshot"] is True
    assert result["card"]["snapshot"] == card["snapshot"]


def test_stale_method(card):
    result = _evaluate(card, method_known=False)
    assert result["status"] == "stale"
    assert "stale_method" in result["reasons"]
    assert result["display_snapshot"] is True


def test_list_unavailable(card):
    result = _evaluate(card, list_available=False)
    assert result["status"] == "stale"
    assert "list_unavailable" in result["reasons"]
    assert result["display_snapshot"] is True
    assert result["recompute_allowed"] is False


def test_star_out_of_list(card):
    result = _evaluate(card, list_star_ids=[32263, 30365])
    assert result["status"] == "stale"
    assert "star_out_of_list" in result["reasons"]


def test_low_accuracy_flag_is_active(card):
    modified = copy.deepcopy(card)
    modified["observer"]["accuracy_m"] = 3000.0
    result = _evaluate(
        modified,
        catalog_sha256=modified["provenance"]["catalog_sha256"],
        list_available=True,
        list_star_ids=[90979],
    )
    assert result["status"] == "active"
    assert "low_accuracy" in result["reasons"]
    assert result["display_snapshot"] is True


def test_recompute_mismatch(card):
    result = _evaluate(card, recompute_hyg_id=32263)
    assert result["status"] == "active"
    assert "recompute_mismatch" in result["reasons"]
    assert result["display_snapshot"] is True


def test_below_horizon_now(card):
    result = _evaluate(card, star_alt_deg_now=-10.0)
    assert result["status"] == "active"
    assert "below_horizon_now" in result["reasons"]


def test_invalid_time(card):
    broken = copy.deepcopy(card)
    broken["observer"]["at_utc"] = "2200-01-01T00:00:00Z"
    result = _evaluate(broken)
    assert result["status"] == "invalid"
    assert "invalid_time" in result["reasons"]
    assert result["display_snapshot"] is False


# ---------------------------------------------------------------------------
# 星表升级后读旧卡：快照仍在，但标 stale
# ---------------------------------------------------------------------------
def test_catalog_upgrade_does_not_delete_card(card, tmp_path, catalog):
    path = save_star_card(card, directory=str(tmp_path))
    upgraded = copy.deepcopy(card)
    upgraded["provenance"]["catalog_sha256"] = "0" * 64
    path2 = save_star_card(upgraded, directory=str(tmp_path))
    result = get_star_card(path2, catalog=catalog, recompute=False)
    assert result["status"] == "stale"
    assert "stale_catalog" in result["reasons"]
    assert result["display_snapshot"] is True
    assert result["card"]["snapshot"]["alt_deg"] == card["snapshot"]["alt_deg"]
    assert result["card"]["star"]["hyg_id"] == 90979
    assert path == path2
