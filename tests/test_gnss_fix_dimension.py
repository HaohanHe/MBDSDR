# SPDX-License-Identifier: MIT
"""GSA 定位维度（1=无 / 2=2D / 3=3D）必须随 fix 一路带到回执与面板（第 257 轮）。

背景：``serial_gnss`` 一直解析 GSA 的 mode2，但只喂给天空图（``rf_sky_view``
画「3D/2D/无」），fix 快照里没有这一项。于是：

  - 2D 解（只有平面约束）时，GGA 里的高度是接收机原始值（常见为上次 3D 的
    残值或 0），回执/面板却照样按「GGA 海拔，MSL」展示，等于把猜的高度当实测；
  - 没有 GSA / GSA 停更时无从区分「3D」与「不知道」，展示层只能默认当 3D。

本文件钉住：维度随 GSA 更新、失鲜即清空（不沿用旧结论）、两条快照入口同形、
回执与面板按维度改口径（2D 明确「无高程约束」）。
"""
from __future__ import annotations

import os
import sys
import time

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
from mbdsdr_ai.gnss_monitor import RealGNSSMonitor  # noqa: E402
from mbdsdr_ai.serial_gnss import (  # noqa: E402
    NMEAParser, SerialGNSSReader, nmea_checksum)

GGA_BODY = "GNGGA,072545.00,1000.0000,N,02000.0000,E,1,09,0.9,150.0,M,0.0,M,,"
RMC_BODY = "GPRMC,072545.00,A,1000.0000,N,02000.0000,E,5.0,30.0,240926,,A"
# GSA mode2：2=2D / 3=3D；PDOP/HDOP/VDOP
GSA_2D_BODY = "GNGSA,A,2,01,02,03,,,,,,,,,2.1,1.2,1.5"
GSA_3D_BODY = "GNGSA,A,3,01,02,03,04,,,,,,,,2.1,1.2,1.5"
GSA_3D_BD_BODY = "BDGSA,A,3,201,202,203,204,,,,,,,,2.1,1.2,1.5"


def _feed(reader: SerialGNSSReader, *bodies: str) -> None:
    parser = NMEAParser()
    for body in bodies:
        rec = parser.parse(f"${body}*{nmea_checksum(body):02X}")
        assert rec is not None, f"合成语句解析失败: {body}"
        reader._merge(rec)


class _FixReader:
    def __init__(self, reader: SerialGNSSReader):
        self._reader = reader

    def get_fix(self) -> dict:
        return self._reader.get_fix()

    def is_connected(self) -> bool:
        return True


def _reader(*bodies: str) -> SerialGNSSReader:
    reader = SerialGNSSReader()
    _feed(reader, *bodies)
    return reader


def _monitor(reader: SerialGNSSReader) -> RealGNSSMonitor:
    monitor = RealGNSSMonitor()
    monitor._reader = _FixReader(reader)
    monitor._publishing = True
    return monitor


# ---------------------------------------------------------------- 解析/融合


@pytest.mark.parametrize("gsa_body,dim", [(GSA_2D_BODY, 2), (GSA_3D_BODY, 3)])
def test_fix_carries_gsa_dimension(gsa_body, dim):
    fix = _reader(GGA_BODY, RMC_BODY, gsa_body).get_fix()
    assert fix["latitude"] == pytest.approx(10.0)
    assert fix["fix_type"] == dim


def test_fix_dimension_takes_best_across_talkers():
    fix = _reader(GGA_BODY, RMC_BODY, GSA_2D_BODY, GSA_3D_BD_BODY).get_fix()
    assert fix["fix_type"] == 3


def test_fix_without_gsa_leaves_dimension_unknown():
    fix = _reader(GGA_BODY, RMC_BODY).get_fix()
    assert fix["latitude"] == pytest.approx(10.0)
    # 没有 GSA → 维度未知（None），不许默认成 3D。
    assert fix["fix_type"] is None


def test_stale_gsa_clears_dimension_but_keeps_position():
    reader = _reader(GGA_BODY, RMC_BODY, GSA_3D_BODY)
    reader._gsa_time = time.time() - 30.0  # GSA 停更 30 s，GGA/RMC 仍新鲜
    fix = reader.get_fix()
    assert fix["fix_type"] is None
    assert fix["latitude"] == pytest.approx(10.0)


def test_gsa_getter_uses_same_rule():
    reader = _reader(GGA_BODY, GSA_2D_BODY, GSA_3D_BD_BODY)
    assert reader.get_gsa()["fix_type"] == 3


# ---------------------------------------------------------------- 快照投递


@pytest.mark.parametrize("bad", [None, 0, 4, -1, True, 1.5, "x"])
def test_dimension_normalization(bad):
    assert rs._gnss_fix_type(bad) is None


def test_dimension_normalization_keeps_receiver_words():
    assert rs._gnss_fix_type(1) == 1
    assert rs._gnss_fix_type(2) == 2
    assert rs._gnss_fix_type("3") == 3


def test_snapshot_publishes_dimension_from_monitor():
    snap = rs.RuntimeSources(
        gnss=_monitor(_reader(GGA_BODY, RMC_BODY, GSA_2D_BODY))).snapshot()
    assert snap["gnss"]["fix_type"] == 2


def test_snapshot_publishes_dimension_from_record_fix():
    src = rs.RuntimeSources()
    src.record_fix({
        "source": "real", "latitude": 10.0, "longitude": 20.0,
        "satellites": 9, "hdop": 0.9, "fix_type": 3,
        "timestamp": 1_764_140_400.0,
    })
    assert src.snapshot()["gnss"]["fix_type"] == 3


# ---------------------------------------------------------------- 文案与回执


@pytest.mark.parametrize("dim,text", [
    (1, "接收机报无定位（GSA 模式 1）"),
    (2, "2D 定位（无高程约束）"),
    (3, "3D 定位"),
])
def test_dimension_vocabulary(dim, text):
    assert lst.fix_dimension_note(dim) == text


@pytest.mark.parametrize("bad", [None, 0, 4, True, 2.5, "x", ""])
def test_unknown_dimension_has_no_note(bad):
    assert lst.fix_dimension_note(bad) == ""


def _snap(monkeypatch, gnss):
    class _Snap:
        def snapshot(self):
            return {"gnss": gnss}

    monkeypatch.setattr(rs, "get_runtime_sources", lambda: _Snap())


_BASE = {"connected": True, "fix": True, "lat_deg": 10.0, "lon_deg": 20.0,
         "satellites": 9, "hdop": 0.9, "fix_quality": 1, "alt_m": 150.0,
         "speed_kmh": 2.0, "course_deg": 90.0,
         "utc_datetime": "2026-09-24T07:25:45Z", "antenna": "unknown"}


def test_get_gps_reports_3d(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    _snap(monkeypatch, {**_BASE, "fix_type": 3})
    text = mod._get_gps(None)
    assert "定位模式 3D 定位" in text
    assert "海拔 150.0 m（GGA 海拔，MSL）" in text


def test_get_gps_marks_2d_altitude_as_not_solved(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    _snap(monkeypatch, {**_BASE, "fix_type": 2})
    text = mod._get_gps(None)
    assert "定位模式 2D 定位（无高程约束）" in text
    assert "海拔 150.0 m（GGA 原始值，2D 解无高程约束）" in text
    assert "GGA 海拔，MSL" not in text


def test_get_gps_says_nothing_without_gsa(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    _snap(monkeypatch, dict(_BASE))
    text = mod._get_gps(None)
    assert "定位模式" not in text


# ---------------------------------------------------------------- 面板


def _panel(snapshot_gnss):
    from PySide6.QtWidgets import QApplication
    from desktop.status_panel import StatusPanel

    QApplication.instance() or QApplication(sys.argv)
    return StatusPanel(runtime_snapshot_provider=lambda: {"gnss": snapshot_gnss})


_FIX = {"source": "real", "latitude": 10.0, "longitude": 20.0,
        "altitude_m": 12.5, "satellites": 9, "hdop": 0.9}


def test_panel_shows_2d_and_relabels_altitude():
    panel = _panel({"fix_type": 2})
    panel.update_gnss(_FIX)
    assert "2D 定位（无高程约束）" in panel.gps_fix.text()
    assert "2D 解无高程约束" in panel.gps_alt.text()


def test_panel_shows_3d_without_downgrading_altitude():
    panel = _panel({"fix_type": 3})
    panel.update_gnss(_FIX)
    assert "3D 定位" in panel.gps_fix.text()
    assert "GGA 海拔，MSL" in panel.gps_alt.text()


def test_panel_falls_back_when_snapshot_has_no_dimension():
    panel = _panel({})
    panel.update_gnss({**_FIX, "fix_type": 2})
    assert "2D 定位（无高程约束）" in panel.gps_fix.text()
