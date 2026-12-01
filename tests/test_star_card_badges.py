# SPDX-License-Identifier: MIT
"""四级内容徽标校验器：13 条机检码、象征词表门、通过/拒绝示例。"""

from __future__ import annotations

import pytest

from mbdsdr_ai.star_card import (
    BADGE_LABELS,
    validate_star_card,
    validate_units,
)

_COMPUTED = {
    "text": "织女一", "content_class": "computed",
    "source": "HYG v4.1", "method": "catalog", "epoch": "J2000",
}


def _codes(result):
    return {v["code"] for v in result["violations"]}


# ---------------------------------------------------------------------------
# 通过示例（§5.5）
# ---------------------------------------------------------------------------
def test_computed_copy_item_passes():
    result = validate_units([dict(_COMPUTED)])
    assert result["ok"] is True


def test_computed_field_item_passes():
    unit = {"key": "vmag", "value": 0.03, "unit": "mag",
            "source": "HYG v4.1", "method": "catalog", "epoch": "J2000",
            "content_class": "computed"}
    assert validate_units([unit])["ok"] is True


def test_symbolic_with_optin_and_disclaimer_passes():
    unit = {"text": "这段内容是可选的象征表达。", "content_class": "symbolic",
            "opt_in": True, "disclaimer": "非天文结论，仅为象征表达。"}
    assert validate_units([unit])["ok"] is True


# ---------------------------------------------------------------------------
# 13 条校验码逐条触发
# ---------------------------------------------------------------------------
def test_badge_missing():
    assert "BADGE_MISSING" in _codes(validate_units([{"text": "织女一"}]))


def test_badge_invalid():
    assert "BADGE_INVALID" in _codes(
        validate_units([{"text": "x", "content_class": "fact"}]))


def test_badge_order():
    card = {
        "content": [{"role": "title", "text": "标题",
                     "content_class": "cultural", "author": "a",
                     "license": "CC"}],
        "render": [
            {"role": "title", "text": "标题"},
            {"role": "badge", "content_class": "cultural"},
        ],
    }
    assert "BADGE_ORDER" in _codes(validate_star_card(card))


def test_fact_slot_non_fact():
    unit = {"key": "vmag", "value": 0.03, "unit": "mag",
            "content_class": "cultural"}
    assert "FACT_SLOT_NON_FACT" in _codes(validate_units([unit]))


def test_computed_no_source():
    assert "COMPUTED_NO_SOURCE" in _codes(
        validate_units([{"text": "织女一", "content_class": "computed"}]))


def test_measured_no_time():
    unit = {"text": "实测", "content_class": "measured", "source": "GNSS"}
    assert "MEASURED_NO_TIME" in _codes(validate_units([unit]))


def test_cultural_no_source():
    assert "CULTURAL_NO_SOURCE" in _codes(
        validate_units([{"text": "传说", "content_class": "cultural"}]))


def test_symbolic_no_optin():
    unit = {"text": "这颗星会带来好运", "content_class": "symbolic",
            "disclaimer": "非天文结论"}
    assert "SYMBOLIC_NO_OPTIN" in _codes(validate_units([unit]))


def test_symbolic_no_disclaimer():
    unit = {"text": "象征内容", "content_class": "symbolic", "opt_in": True,
            "disclaimer": "仅供娱乐"}
    assert "SYMBOLIC_NO_DISCLAIMER" in _codes(validate_units([unit]))


def test_mixed_class():
    unit = {"content_class": "computed", "fields": [
        {"key": "vmag", "value": 0.03, "unit": "mag",
         "content_class": "cultural", "source": "x", "method": "y",
         "epoch": "J2000"},
    ]}
    codes = _codes(validate_units([unit]))
    assert "MIXED_CLASS" in codes


def test_number_no_source():
    unit = {"text": "全天 21 颗一等星", "content_class": "computed",
            "source": "HYG v4.1", "method": "catalog", "epoch": "J2000"}
    assert "NUMBER_NO_SOURCE" in _codes(validate_units([unit]))


def test_unknown_unit():
    unit = {"key": "vmag", "value": 0.03, "unit": "亮",
            "content_class": "computed", "source": "HYG",
            "method": "catalog", "epoch": "J2000"}
    assert "UNKNOWN_UNIT" in _codes(validate_units([unit]))


def test_badge_title_prefix():
    card = {
        "content": [{"role": "title", "text": "标题",
                     "content_class": "cultural", "author": "a",
                     "license": "CC"}],
        "render_text": "标题" + BADGE_LABELS["cultural"],
    }
    assert "BADGE_TITLE_PREFIX" in _codes(validate_star_card(card))


# ---------------------------------------------------------------------------
# §5.5 拒绝示例：文案里的事实与命定话术
# ---------------------------------------------------------------------------
def test_rejection_example_fate_text():
    unit = {"text": "这颗星会带来好运", "content_class": "symbolic"}
    codes = _codes(validate_units([unit]))
    assert "SYMBOLIC_NO_OPTIN" in codes
    assert "SYMBOLIC_NO_DISCLAIMER" in codes


def test_rejection_example_fact_in_lyric():
    unit = {"text": "属于你的星，星等 0.03。", "content_class": "computed",
            "source": "HYG v4.1", "method": "catalog", "epoch": "J2000"}
    assert "NUMBER_NO_SOURCE" in _codes(validate_units([unit]))


# ---------------------------------------------------------------------------
# 象征词表门：即使 opt-in + 免责也不放行命定式文案
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("word", [
    "运势", "桃花", "财运", "水逆", "命中注定", "前世",
    "守护星", "能量场", "磁场决定", "宇宙选中",
])
def test_symbolic_wordlist_rejects_even_when_opted_in(word):
    unit = {"text": f"这是关于{word}的描述", "content_class": "symbolic",
            "opt_in": True, "disclaimer": "非天文结论，仅为象征表达。"}
    result = validate_units([unit])
    assert result["ok"] is False
    assert "SYMBOLIC_NO_OPTIN" in _codes(result)


def test_fate_word_cannot_be_laundered_as_cultural():
    # 文化叙事里写命定话术不在象征词表门内，但「我的星」文案约束会拦。
    from mbdsdr_ai.skyengine.my_star import validate_my_star_copy
    result = validate_my_star_copy("此刻，织女一注定守护你。",
                                   visibility="night")
    assert "MS_NO_FATE" in [v["code"] for v in result["violations"]]


# ---------------------------------------------------------------------------
# 数字必须挂口径字段
# ---------------------------------------------------------------------------
def test_number_matches_calibration_field():
    card = {
        "list": {"count": 21, "threshold_vmag": 1.5, "dedupe_deg": 0.2},
        "content": [{
            "text": "此刻，全天 21 颗一等星", "content_class": "computed",
            "source": "HYG v4.1", "method": "catalog", "epoch": "J2000",
        }],
    }
    assert validate_star_card(card)["ok"] is True


def test_built_card_passes_all_badges(resolve_result):
    from mbdsdr_ai.star_card import build_star_card
    card = build_star_card(resolve_result)
    result = validate_star_card(card)
    assert result["ok"] is True, result
    assert result["violations"] == []


@pytest.fixture(scope="module")
def resolve_result():
    from mbdsdr_ai.skyengine import my_star as ms
    return ms.resolve_my_star({
        "list_id": ms.LIST_ID,
        "lat_deg": 39.9, "lon_deg": 116.4, "elev_m": 50.0,
        "site_source": "gnss", "accuracy_m": 8.0,
        "at_utc": "2026-07-15T13:00:00Z",
    })
