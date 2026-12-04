# SPDX-License-Identifier: MIT
"""P2-03 桌面状态卡：受晒与光学可见三态同屏，未知不冒充可见。"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from rf_sky_view import (  # noqa: E402
    RFSkyView,
    SkyObject,
    optical_visibility_label,
)


def _view() -> RFSkyView:
    v = RFSkyView()
    v.resize(760, 760)
    v.set_observer(40.39417, 117.575, 0.0)
    return v


def _obj(optical, sunlit=True, obj_type="satellite") -> SkyObject:
    return SkyObject(name="NOAA 19", azimuth_deg=180.0, elevation_deg=45.0,
                     obj_type=obj_type, sunlit=sunlit,
                     optical_visible=optical)


def _card_row(v: RFSkyView, obj: SkyObject) -> QImage:
    v._build_selected_info(obj)
    img = QImage(v.width(), v.height(), QImage.Format_ARGB32)
    img.fill(QColor(0, 0, 0))
    p = QPainter(img)
    try:
        v._draw_info_overlay(p)
    finally:
        p.end()
    card_y = v.height() - RFSkyView.INFO_CARD_H - 12
    return img.copy(64, card_y + 226, 180, 20)


def _diff(a: QImage, b: QImage) -> int:
    return sum(1 for y in range(a.height()) for x in range(a.width())
               if a.pixelColor(x, y) != b.pixelColor(x, y))


def test_optical_visibility_label_is_strict_tri_state():
    assert optical_visibility_label(True) == "可见"
    assert optical_visibility_label(False) == "不可见"
    assert optical_visibility_label(None) == "未知"
    assert optical_visibility_label(True, "signal") == "—"


def test_backend_optical_visibility_flows_into_selected_info():
    v = _view()
    try:
        for value in (True, False, None):
            v._build_selected_info(_obj(value))
            assert (v._selected_info or {}).get("optical_visible") is value
    finally:
        v.close()


def test_status_card_distinguishes_optical_states_with_same_sunlight():
    v = _view()
    try:
        visible = _card_row(v, _obj(True))
        hidden = _card_row(v, _obj(False))
        unknown = _card_row(v, _obj(None))
    finally:
        v.close()
    assert _diff(visible, hidden) > 2
    assert _diff(visible, unknown) > 2
    assert _diff(hidden, unknown) > 2
