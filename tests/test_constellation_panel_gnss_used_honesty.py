# SPDX-License-Identifier: MIT
"""星群图状态行：「没收到 GSA」不等于「参与定位 0 颗」（第 259 轮）。

`desktop/constellation_panel.py` 旧文案在 `sats` 非空时一律写
「参与定位 N 颗」，而 N 来自 GSA 的 `satellites_used`。模块不吐 GSA（或不带
GSA 的入口）时 `used` 为空，于是状态行写「参与定位 0 颗」——读起来就是
「一颗都没参与，所以没定位」，与同一屏上已经给出的经纬度自相矛盾；tooltip 里
「实心=参与定位，半透明=仅可见」的图例也把「不知道」说成了「未参与」。

本文件钉住：无 GSA 时写「未知（无 GSA）」并说明图例失效；有 GSA 时报真实颗数，
并把定位维度（3D/2D/无/未知）写进 tooltip。
"""
from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from desktop.constellation_panel import (  # noqa: E402
    _gnss_status_detail, _gnss_status_text)


def _sat(prn, cons="GPS", talker="GP"):
    return {"prn": prn, "constellation": cons, "talker": talker,
            "elevation": 40.0, "azimuth": 120.0, "snr_db": 35.0}


SATS = [_sat(1), _sat(3), _sat(33, "BeiDou", "GB")]


# ------------------------------------------------------------------ 状态行


def test_without_gsa_used_is_unknown_not_zero():
    text = _gnss_status_text(SATS, set(), True, has_gsa=False)
    assert "可见 3 颗" in text
    assert "参与定位未知（无 GSA）" in text
    assert "参与定位 0 颗" not in text


def test_with_gsa_reports_real_count():
    used = {("GPS", 1), ("BeiDou", 33)}
    text = _gnss_status_text(SATS, used, True, has_gsa=True)
    assert "参与定位 2 颗" in text


def test_with_gsa_but_none_listed_is_zero():
    # GSA 在场且明说没有星参与 → 0 颗是接收机的结论，照实写。
    text = _gnss_status_text(SATS, set(), True, has_gsa=True)
    assert "参与定位 0 颗" in text


def test_no_sats_keeps_existing_empty_states():
    assert _gnss_status_text([], set(), False) == "GNSS 未连接 · 无可见卫星"
    assert _gnss_status_text([], set(), True) == "GNSS 已连接 · 暂无可见卫星"
    assert "串口开着但没数据" in _gnss_status_text(
        [], set(), False, "COM6 打开但无数据")


# ------------------------------------------------------------------ tooltip


def test_detail_without_gsa_explains_legend_is_void():
    detail = _gnss_status_detail(SATS, set(), has_gsa=False)
    assert "参与定位未知（未收到 GSA）" in detail
    assert "不区分是否参与解算" in detail
    assert "实心=参与定位" not in detail


@pytest.mark.parametrize("fix_type,text", [
    (3, "固定 3D"), (2, "固定 2D"), (1, "固定 无"), (None, "固定 未知"),
])
def test_detail_reports_dimension(fix_type, text):
    detail = _gnss_status_detail(SATS, {("GPS", 1)}, has_gsa=True,
                                 fix_type=fix_type)
    assert text in detail
    assert "参与定位 1 颗" in detail


# ------------------------------------------------------------------ 面板接线


def test_panel_wiring_passes_gsa_presence():
    from PySide6.QtWidgets import QApplication
    from desktop.constellation_panel import ConstellationPanel

    QApplication.instance() or QApplication(sys.argv)
    panel = ConstellationPanel()
    frames = [{"talker": "GP", "sats": [
        {"id": 1, "elevation": 40.0, "azimuth": 120.0, "snr_db": 35.0},
        {"id": 3, "elevation": 20.0, "azimuth": 80.0, "snr_db": 28.0},
    ]}]

    panel.update_gnss(frames, None, True)
    assert "参与定位未知（无 GSA）" in panel.gnss_status.text()
    assert "未收到 GSA" in panel.gnss_status.toolTip()

    gsa = {"GP": {"talker": "GP", "fix_type": 3,
                  "satellites_used": [1]}, "fix_type": 3}
    panel.update_gnss(frames, gsa, True)
    assert "参与定位 1 颗" in panel.gnss_status.text()
    assert "固定 3D" in panel.gnss_status.toolTip()
