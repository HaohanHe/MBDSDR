# SPDX-License-Identifier: MIT
"""天空图「固定: …」与空态文案：没收到 GSA 不等于「无定位」（第 258 轮）。

背景：``rf_sky_view`` 卡片旧写法 ``{3:"3D",2:"2D"}.get(self._gnss_fix_type, "无")``
把「没收到 GSA」（0）与「接收机明确报无定位」（1）画成同一个「无」。不少模块
默认不吐 GSA，于是明明已定位（GGA/RMC 有坐标、面板也在报经纬度），天空图卡片
却说「固定: 无」。同一张卡片的空态又把「没有 GSV」写成「GNSS 未连接」——
串口可能连着，只是模块没开 GSV。

本文件钉住：短标签词汇（3D/2D/无/未知）与卡片取值，空态文案不再声称连接状态。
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

from mbdsdr_ai import link_status_text as lst  # noqa: E402


@pytest.mark.parametrize("value,text", [(3, "3D"), (2, "2D"), (1, "无")])
def test_short_labels(value, text):
    assert lst.fix_dimension_short(value) == text


@pytest.mark.parametrize("bad", [None, 0, 4, -1, True, 2.5, "x", ""])
def test_unreported_dimension_is_unknown_not_absent(bad):
    # 「没报」与「接收机报无定位(1)」必须分开：缺测不许画成「无」。
    assert lst.fix_dimension_short(bad) == lst.FIX_DIM_UNKNOWN_SHORT


def test_short_label_unknown_is_configurable():
    assert lst.fix_dimension_short(None, unknown="—") == "—"


def _view():
    from PySide6.QtWidgets import QApplication
    from desktop.rf_sky_view import RFSkyView

    QApplication.instance() or QApplication(sys.argv)
    return RFSkyView()


@pytest.mark.parametrize("fix_type,text", [
    (3, "3D"), (2, "2D"), (1, "无"), (0, "未知"), (None, "未知"),
])
def test_card_fix_text(fix_type, text):
    v = _view()
    v._gnss_fix_type = fix_type
    assert v._gnss_fix_text() == text


def test_fix_text_reads_state_not_constant():
    v = _view()
    v._gnss_fix_type = 0
    assert v._gnss_fix_text() == "未知"
    v._gnss_fix_type = 3
    assert v._gnss_fix_text() == "3D"


def test_no_data_text_does_not_claim_disconnected():
    from desktop.rf_sky_view import _GNSS_NO_DATA_TEXT as text

    assert "GSV" in text
    assert "未连接" not in text
