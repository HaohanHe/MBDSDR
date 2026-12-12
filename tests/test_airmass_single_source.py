# SPDX-License-Identifier: MIT
"""Airmass 单一公式源：两个入口共用同一个 Kasten-Young 实现。

`mbdsdr_ai.atmosphere.airmass`（消光链：地平线以下返回 0）与
`mbdsdr_ai.astronomy.compute_airmass`（指向/可见性：地平线及以下返回 99）
的地平线口径不同——那是调用方语义，不是物理公式。> 0° 的数值必须逐位
相同，否则两份独立公式会随其中一份改动而悄悄漂移。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.atmosphere import airmass, kasten_young_airmass  # noqa: E402
from mbdsdr_ai.astronomy import compute_airmass  # noqa: E402


@pytest.mark.parametrize(
    "alt", [0.1, 1.0, 5.0, 10.0, 30.0, 45.0, 60.0, 89.0, 90.0])
def test_both_entry_points_agree_above_horizon(alt):
    """同一公式：两入口在地平线以上必须逐位相等（不是 approx 对拍）。"""
    assert airmass(alt) == compute_airmass(alt)


def test_core_exposes_the_raw_formula_before_caller_clamping():
    # 天顶：公式本体略小于 1，夹取由调用方各自做。
    assert kasten_young_airmass(90.0) < 1.0
    assert airmass(90.0) == 1.0
    assert compute_airmass(90.0) == 1.0
    # 地平线：公式本体约 38（Kasten-Young 公开值约 38），两入口按各自口径处理。
    assert 30.0 < kasten_young_airmass(0.0) < 50.0
    assert airmass(0.0) == kasten_young_airmass(0.0)
    assert compute_airmass(0.0) == 99.0


@pytest.mark.parametrize("alt", [-2.0, -5.0, -90.0])
def test_below_horizon_semantics_stay_caller_specific(alt):
    """口径决策：消光链欠地平线不计消光（0）；指向/可见性给极大（99）。"""
    assert airmass(alt) == 0.0
    assert compute_airmass(alt) == 99.0


def test_sub_horizon_band_clamps_to_horizon_in_extinction_chain():
    """-2°..0° 的消光链按地平线值算：不给 0，也不外推出更大的 airmass。"""
    assert airmass(-0.1) == pytest.approx(kasten_young_airmass(0.0))
    assert compute_airmass(-0.1) == 99.0
