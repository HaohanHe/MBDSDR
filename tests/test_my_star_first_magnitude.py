# SPDX-License-Identifier: MIT
"""``first_magnitude_v1`` 制品与 A1–A8 断言。

口径来自 design/tool-spec-star-card.md §2：HYG v4.1、J2000、V<1.5、
同一恒星系统（0.2° 或策展别名）取最亮成员，结果必须恰为 21 颗。
"""

from __future__ import annotations

import copy
import json
import os

import pytest

from mbdsdr_ai.skyengine import my_star as ms
from mbdsdr_ai.skyengine.star_catalog import get_catalog

_ADHARA = 33492       # V=1.50，不得进入 V<1.5 名单
_TOLIMAN = 71453      # 半人马座 α B，与 71456 角距 < 0.2°
_FAKE = 999999


@pytest.fixture(scope="module")
def catalog():
    return get_catalog()


@pytest.fixture()
def payload():
    with open(ms.FIRST_MAGNITUDE_ARTIFACT_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _codes(result):
    return [a["id"] for a in result["assertions"] if not a["ok"]]


def _failed(result):
    return [a["id"] for a in result.get("failed_assertions", []) if not a["ok"]]


# ---------------------------------------------------------------------------
# 制品本身
# ---------------------------------------------------------------------------
def test_artifact_matches_spec_list(payload, catalog):
    assert payload["list_id"] == ms.LIST_ID
    assert payload["count"] == 21
    assert payload["threshold_vmag"] == 1.5
    assert payload["threshold_op"] == "<"
    assert payload["dedupe_deg"] == 0.2
    assert payload["catalog_sha256"] == catalog.meta["data_sha256"]
    assert payload["star_ids"] == ms.EXPECTED_STAR_IDS


def test_artifact_passes_all_assertions(catalog, payload):
    result = ms.sky_first_magnitude(catalog=catalog, payload=payload)
    assert result["ok"] is True
    assert result["count"] == 21
    assert [a["id"] for a in result["assertions"]] == [
        "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"]
    assert all(a["ok"] for a in result["assertions"])
    assert result["class_note"] == "historical_label"
    assert result["altitude_model"] == "geometric_no_refraction"


def test_build_is_deterministic(catalog):
    first = ms.build_first_magnitude_v1(catalog)
    second = ms.build_first_magnitude_v1(catalog)
    assert first == second
    assert ms.content_sha256(first) == ms.FIRST_MAGNITUDE_V1_CONTENT_SHA256


# ---------------------------------------------------------------------------
# A1–A7：构建期/加载期断言
# ---------------------------------------------------------------------------
def test_a1_missing_star_fails(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["star_ids"].pop()
    broken["count"] -= 1
    result = ms.sky_first_magnitude(
        catalog=catalog, payload=broken, enforce_pinned=False)
    assert result["ok"] is False
    assert result["error"] == "list_assertion_failed"
    assert "A1" in _failed(result)


def test_a2_unknown_hyg_id_fails(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["star_ids"][-1] = _FAKE
    result = ms.sky_first_magnitude(
        catalog=catalog, payload=broken, enforce_pinned=False)
    assert result["error"] == "list_assertion_failed"
    assert "A2" in _failed(result)


def test_a3_adhara_is_rejected(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["star_ids"][-1] = _ADHARA
    result = ms.sky_first_magnitude(
        catalog=catalog, payload=broken, enforce_pinned=False)
    assert "A3" in _failed(result)


def test_a4_toliman_is_rejected(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["star_ids"][-1] = _TOLIMAN
    result = ms.sky_first_magnitude(
        catalog=catalog, payload=broken, enforce_pinned=False)
    assert "A4" in _failed(result)


def test_a5_missing_chinese_names_fails(payload, catalog):
    assertions = ms.validate_first_magnitude_list(
        payload, catalog,
        name_tables={"by_hyg": {}, "culture": {}},
        enforce_pinned=False)
    by_id = {a["id"]: a["ok"] for a in assertions}
    assert by_id["A5"] is False


def test_a7_catalog_sha_mismatch_fails(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["catalog_sha256"] = "0" * 64
    result = ms.sky_first_magnitude(
        catalog=catalog, payload=broken, enforce_pinned=False)
    assert "A7" in _failed(result)


def test_a8_same_list_id_different_content_is_conflict(payload, catalog):
    broken = copy.deepcopy(payload)
    broken["threshold_vmag"] = 1.5001   # A1–A7 仍过，但内容已变
    result = ms.sky_first_magnitude(catalog=catalog, payload=broken)
    assert result["ok"] is False
    assert result["error"] == "list_conflict"
    assert "A8" in _failed(result)


# ---------------------------------------------------------------------------
# 运行时行为：制品缺失 -> list_unavailable，不现算
# ---------------------------------------------------------------------------
def test_missing_artifact_returns_list_unavailable(tmp_path):
    result = ms.sky_first_magnitude(path=str(tmp_path / "nope.json"))
    assert result["ok"] is False
    assert result["error"] == "list_unavailable"


def test_corrupt_artifact_returns_list_unavailable(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    result = ms.sky_first_magnitude(path=str(path))
    assert result["ok"] is False
    assert result["error"] == "list_unavailable"


def test_artifact_file_exists_in_repo():
    assert os.path.isfile(ms.FIRST_MAGNITUDE_ARTIFACT_PATH)
