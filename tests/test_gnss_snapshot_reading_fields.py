# SPDX-License-Identifier: MIT
"""GNSS 快照必须把「海拔/速度/航向/GNSS UTC/定位质量」投递出去（第 256 轮）。

背景：``sdr_get_gps`` 的描述从第 1 版就承诺「经纬度、海拔、速度、航向、
卫星数、HDOP、定位质量、UTC 时间」，但真实链路上：

  - ``RealGNSSMonitor.get_position()`` 的 ``GNSSPosition`` 没有 ``fix_quality``
    字段，质量位在监视器这一层就丢了；
  - ``RuntimeSources.snapshot()["gnss"]`` 不含 ``fix_quality`` / ``alt_m`` /
    ``speed_kmh`` / ``course_deg`` / ``utc_datetime``；
  - 于是``定位质量``一行在真实路径上永远不出现（只在手搓快照的单元测试里绿），
    海拔/速度/航向/UTC 则根本没有数据源；
  - 面板的 ``fix_dict`` 来自主窗口硬编码 ``fix_quality: 0``，上一轮接入质量
    文案后会在「已定位」旁边挂出「质量码 0（接收机报无有效定位）」。

本文件用合成 NMEA 走完整链路（parser → merge → get_fix → GNSSPosition →
snapshot → 工具文本），钉住两条入口（监视器对象 / record_fix）同形，
以及面板以快照里的接收机原话为准、不拿占位 0 当结论。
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

from mbdsdr_ai import runtime_sources as rs  # noqa: E402
from mbdsdr_ai.gnss_monitor import RealGNSSMonitor  # noqa: E402
from mbdsdr_ai.serial_gnss import (  # noqa: E402
    NMEAParser, SerialGNSSReader, nmea_checksum)

# GGA fix_quality=4（RTK 固定）、海拔 150.0 m（MSL）、9 颗、HDOP 0.9
GGA_RTK_BODY = "GNGGA,072545.00,1000.0000,N,02000.0000,E,4,09,0.9,150.0,M,0.0,M,,"
# RMC 有效 A：5.0 节 → 9.26 km/h、航向 30.0°、日期 24/09/2026
RMC_BODY = "GPRMC,072545.00,A,1000.0000,N,02000.0000,E,5.0,30.0,240926,,A"
# 无定位：GGA quality=0、RMC 状态 V
NOFIX_GGA_BODY = "GNGGA,072546.00,,,,,0,00,,,M,,M,,"
NOFIX_RMC_BODY = "GNRMC,072546.00,V,,,,,,,240926,,N"


def _feed(reader: SerialGNSSReader, *bodies: str) -> None:
    parser = NMEAParser()
    for body in bodies:
        rec = parser.parse(f"${body}*{nmea_checksum(body):02X}")
        assert rec is not None, f"合成语句解析失败: {body}"
        reader._merge(rec)


class _FixReader:
    """最小 reader 替身：把 get_fix() 透传给 RealGNSSMonitor。"""

    def __init__(self, reader: SerialGNSSReader):
        self._reader = reader

    def get_fix(self) -> dict:
        return self._reader.get_fix()

    def is_connected(self) -> bool:
        return True


def _monitor(*bodies: str) -> RealGNSSMonitor:
    reader = SerialGNSSReader()
    _feed(reader, *bodies)
    monitor = RealGNSSMonitor()
    monitor._reader = _FixReader(reader)
    # 不往进程级 runtime_sources 发布：本文件只验证投影，避免跨用例污染。
    monitor._publishing = True
    return monitor


def test_position_carries_fix_quality():
    pos = _monitor(GGA_RTK_BODY, RMC_BODY).get_position()
    assert pos.source == "real"
    assert pos.fix_quality == 4
    assert pos.speed == pytest.approx(9.26, abs=1e-3)
    assert pos.course == pytest.approx(30.0)


def test_snapshot_publishes_reading_fields():
    snap = rs.RuntimeSources(gnss=_monitor(GGA_RTK_BODY, RMC_BODY)).snapshot()
    gnss = snap["gnss"]
    assert gnss["fix"] is True
    assert gnss["fix_quality"] == 4
    assert gnss["alt_m"] == pytest.approx(150.0)
    assert gnss["speed_kmh"] == pytest.approx(9.26, abs=1e-3)
    assert gnss["course_deg"] == pytest.approx(30.0)
    # GNSS UTC 来自 NMEA（hhmmss+ddmmyy），不是本机收报时刻。
    assert gnss["utc_datetime"] == "2026-09-24T07:25:45Z"
    assert gnss["last_update_utc"] != gnss["utc_datetime"]


def test_snapshot_keeps_receiver_zero_quality_without_fix():
    snap = rs.RuntimeSources(
        gnss=_monitor(NOFIX_GGA_BODY, NOFIX_RMC_BODY)).snapshot()
    gnss = snap["gnss"]
    assert gnss["fix"] is False
    # 接收机明确报 0 与「没报」是两件事：0 要照实发布。
    assert gnss["fix_quality"] == 0
    # 无定位时海拔/速度/航向/UTC 一律不给（不拿断开前的旧读数冒充当前）。
    assert gnss["alt_m"] is None
    assert gnss["speed_kmh"] is None
    assert gnss["course_deg"] is None
    assert gnss["utc_datetime"] is None


def test_record_fix_entry_has_same_shape():
    """天空图入口（record_fix）与监视器入口投影出的字段必须一致。"""
    src = rs.RuntimeSources()
    src.record_fix({
        "source": "real", "latitude": 10.0, "longitude": 20.0,
        "altitude_m": 88.5, "satellites": 11, "hdop": 0.7,
        "fix_quality": 5, "speed_kmh": 2.5, "course_deg": 90.0,
        "utc_datetime": "2026-12-16T01:02:03Z",
        "timestamp": 1_764_140_400.0,
    })
    gnss = src.snapshot()["gnss"]
    assert gnss["fix"] is True
    assert gnss["fix_quality"] == 5
    assert gnss["alt_m"] == pytest.approx(88.5)
    assert gnss["speed_kmh"] == pytest.approx(2.5)
    assert gnss["course_deg"] == pytest.approx(90.0)
    assert gnss["utc_datetime"] == "2026-12-16T01:02:03Z"


def test_get_gps_reports_promised_fields(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    live = rs.RuntimeSources(gnss=_monitor(GGA_RTK_BODY, RMC_BODY))
    monkeypatch.setattr(rs, "get_runtime_sources", lambda: live)
    text = mod._get_gps(None)
    assert "海拔 150.0 m（GGA 海拔，MSL）" in text
    assert "速度 9.3 km/h" in text
    assert "航向 30.0°" in text
    assert "UTC 2026-09-24T07:25:45Z" in text
    assert "定位质量 RTK 固定" in text


def test_get_gps_says_missing_instead_of_zero(monkeypatch):
    from mbdsdr_ai import sdr_tools as mod

    class _Snap:
        def snapshot(self):
            return {"gnss": {"connected": True, "fix": True, "lat_deg": 10.0,
                             "lon_deg": 20.0, "satellites": 9, "hdop": 0.9,
                             "fix_quality": None, "alt_m": None,
                             "speed_kmh": None, "course_deg": None,
                             "utc_datetime": None, "antenna": "unknown"}}

    monkeypatch.setattr(rs, "get_runtime_sources", lambda: _Snap())
    text = mod._get_gps(None)
    assert "海拔 —（该帧未给 GGA 海拔）" in text
    assert "速度/航向 —（该帧 RMC 没有可用运动字段）" in text
    assert "UTC —（本帧未给完整日期时间）" in text
    # 缺测不许印成 0 m / 0 km/h。
    assert "海拔 0.0 m" not in text
    assert "速度 0.0 km/h" not in text


def _panel(snapshot_gnss):
    from PySide6.QtWidgets import QApplication
    from desktop.status_panel import StatusPanel

    QApplication.instance() or QApplication(sys.argv)
    return StatusPanel(runtime_snapshot_provider=lambda: {"gnss": snapshot_gnss})


_FIX = {"source": "real", "latitude": 10.0, "longitude": 20.0,
        "altitude_m": 12.5, "satellites": 9, "hdop": 0.9}


def test_panel_prefers_snapshot_quality_over_placeholder():
    """主窗口 fix_dict 里恒为 0 的占位值不得盖掉接收机原话。"""
    panel = _panel({"fix_quality": 4})
    panel.update_gnss({**_FIX, "fix_quality": 0})
    text = panel.gps_fix.text()
    assert "已定位" in text
    assert "RTK 固定" in text
    assert "质量码 0" not in text


def test_panel_reports_receiver_zero_quality():
    panel = _panel({"fix_quality": 0})
    panel.update_gnss(_FIX)
    assert "质量码 0（接收机报无有效定位）" in panel.gps_fix.text()


def test_panel_falls_back_when_snapshot_has_no_quality_key():
    panel = _panel({})
    panel.update_gnss({**_FIX, "fix_quality": 5})
    assert "RTK 浮动" in panel.gps_fix.text()
