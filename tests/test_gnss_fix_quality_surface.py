# SPDX-License-Identifier: MIT
"""GNSS 定位质量（NMEA GGA fix_quality）必须能看见：面板、工具回执、快照三处同口径。

背景：`serial_gnss` 一直解析 GGA 第 6 字段（1=GPS / 2=DGPS / 4=RTK固定 / 5=RTK浮动 /
6=DR / 7=人工 / 8=仿真），但
  - 面板只写「已定位」，普通 GPS 与 RTK 固定解看起来一样，6/7/8（不是卫星解算）
    也照样写「已定位」；
  - `sdr_get_gps` 描述承诺「定位质量」，回执里没有这一项；
  - 运行时快照（`runtime_sources`）根本没投递这个字段。

本文件钉住：词汇表（含 0/6/7/8）、快照归一（越界/布尔/非整 → None）、面板文本
（含警告色）、工具回执都按同一份 `link_status_text` 口径说。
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
from mbdsdr_ai import runtime_sources as rs  # noqa: E402


@pytest.mark.parametrize("quality,text", [
    (0, "质量码 0（接收机报无有效定位）"),
    (1, "GPS"),
    (2, "DGPS"),
    (4, "RTK 固定"),
    (5, "RTK 浮动"),
    (6, "航位推算（非卫星解算）"),
    (7, "人工输入（非卫星解算）"),
    (8, "仿真数据（非真实定位）"),
])
def test_quality_vocabulary(quality, text):
    assert lst.fix_quality_note(quality) == text


@pytest.mark.parametrize("bad", [None, "", "x", 9, -1, True, 1.5])
def test_unknown_quality_has_no_note(bad):
    assert lst.fix_quality_note(bad) == ""


def test_non_satellite_marking():
    assert lst.fix_quality_is_non_satellite(6) is True
    assert lst.fix_quality_is_non_satellite(8) is True
    assert lst.fix_quality_is_non_satellite(4) is False
    assert lst.fix_quality_is_non_satellite(None) is False


def test_snapshot_normalizes_quality():
    assert rs._gnss_fix_quality(4) == 4
    assert rs._gnss_fix_quality(0) == 0
    assert rs._gnss_fix_quality("5") == 5
    for bad in (99, -1, True, None, 1.5, "x"):
        assert rs._gnss_fix_quality(bad) is None


def test_gnss_snapshot_carries_quality():
    class _Reader:
        last_error = ""

    class _Monitor:
        _reader = _Reader()

        def connected(self):
            return True

        def port(self):
            return "COM7"

        def get_position(self):
            return {"lat_deg": 10.0, "lon_deg": 20.0, "source": "real",
                    "satellites": 12, "hdop": 0.8, "fix_quality": 5,
                    "timestamp": 1.0}

    src = rs.RuntimeSources()
    src._gnss = _Monitor()
    info = src._read_gnss()
    assert info["fix"] is True
    assert info["fix_quality"] == 5


def test_get_gps_reports_quality(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    class _Snap:
        def snapshot(self):
            return {"gnss": {"connected": True, "fix": True, "lat_deg": 10.0,
                             "lon_deg": 20.0, "satellites": 9, "hdop": 0.9,
                             "port": "COM7", "fix_quality": 4,
                             "antenna": "unknown", "port_error": None}}

    monkeypatch.setattr(rs, "get_runtime_sources", lambda: _Snap())
    text = mod._get_gps(type("M", (), {"gnss": None})())
    assert "定位质量 RTK 固定" in text


def test_get_gps_without_quality_says_nothing(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    class _Snap:
        def snapshot(self):
            return {"gnss": {"connected": True, "fix": True, "lat_deg": 10.0,
                             "lon_deg": 20.0, "satellites": 9, "hdop": 0.9,
                             "port": "COM7", "antenna": "unknown"}}

    monkeypatch.setattr(rs, "get_runtime_sources", lambda: _Snap())
    text = mod._get_gps(type("M", (), {"gnss": None})())
    assert "定位质量" not in text


def test_panel_shows_quality_and_warns_for_non_satellite():
    from PySide6.QtWidgets import QApplication
    from desktop.status_panel import StatusPanel

    QApplication.instance() or QApplication(sys.argv)
    quality = {}

    def _provider():
        return {"gnss": dict(quality)}

    panel = StatusPanel(runtime_snapshot_provider=_provider)
    fix = {"source": "real", "latitude": 10.0, "longitude": 20.0,
           "altitude_m": 12.5, "satellites": 9, "hdop": 0.9}

    quality["fix_quality"] = 5
    panel.update_gnss({**fix, "fix_quality": 0})
    assert "已定位" in panel.gps_fix.text()
    assert "RTK 浮动" in panel.gps_fix.text()
    # 主窗口拼的 fix_dict 里 fix_quality 恒为 0（占位），不得盖掉接收机原话
    assert "质量码 0" not in panel.gps_fix.text()

    quality["fix_quality"] = 8
    panel.update_gnss({**fix, "fix_quality": 0})
    assert "仿真数据（非真实定位）" in panel.gps_fix.text()

    # 快照里没有质量键（老口径/无数据源）才退回调用方给的 fix_dict
    quality.clear()
    panel.update_gnss({**fix, "fix_quality": 5})
    assert "已定位" in panel.gps_fix.text()
    assert "RTK 浮动" in panel.gps_fix.text()

    panel.update_gnss(fix)
    assert "已定位" in panel.gps_fix.text()
    assert "RTK" not in panel.gps_fix.text()
