# SPDX-License-Identifier: MIT
"""Task 106：GNSS 天线告警落到状态面板 GPS 组（offscreen）。

``fix_dict`` 不带天线状态，面板每秒直接读同一份运行时快照
（``get_runtime_sources().snapshot()["gnss"]["antenna"]``）。本文件钉四件事：

1. real fix + ``antenna=open`` → 「定位」行含「天线开路」，用 warning token；
2. real fix + ``antenna=ok`` → 不出现告警词，仍是成功色「已定位」；
3. 无 fix + ``antenna=open`` → 仍「未连接」，不因天线告警变成“已定位”；
   已连接但等不到定位时则写成「已连接 · 等待定位 · 天线开路」（warning 色）；
4. 快照读取抛异常 → 面板不抛，按原样显示「已定位」；
5. real 但坐标缺失/非有限/越界 → 「已连接 · 等待定位」并清坐标；
6. 注入的当前后端快照优先于健康全局单例。
"""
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

from PySide6.QtWidgets import QApplication  # noqa: E402

import mbdsdr_ai.runtime_sources as runtime_sources  # noqa: E402
from desktop.status_panel import StatusPanel  # noqa: E402
from desktop.tokens import tokens  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

_FIX = {
    "source": "real",
    "latitude": 10.0,
    "longitude": 20.0,
    "altitude_m": 12.5,
    "satellites": 9,
    "hdop": 0.9,
    "timestamp": 1700000000,
}

_ALARM_WORDS = ("开路", "短路")


class _Snap:
    """最小快照替身：只给面板要读的 ``gnss.antenna``。"""

    def __init__(self, antenna):
        self._antenna = antenna

    def snapshot(self):
        return {"gnss": {"antenna": self._antenna}}


def _patch_antenna(monkeypatch, state):
    monkeypatch.setattr(
        runtime_sources, "get_runtime_sources", lambda: _Snap(state))


class TestAntennaAlarm:
    def test_disconnected_shows_port_error_and_tooltip(self):
        """口开着却没数据时，未连接要细分并给出完整原因（tooltip）。"""
        reason = ("串口 COM6 已打开，但 5 s 内没有收到任何数据：检查波特率/接线，"
                  "或该口不是 GNSS 模块（scripts/gnss_diag.py 可逐段定位）")
        panel = StatusPanel(runtime_snapshot_provider=lambda: {
            "gnss": {"antenna": "unknown", "port_error": reason},
        })
        panel.update_gnss({"source": "none", "timestamp": None})

        assert "串口开着但没数据" in panel.gps_fix.text()
        assert panel.gps_fix.toolTip() == reason

    def test_disconnected_without_port_error_stays_plain(self):
        """没有原因时保持原样「未连接」，不臆造「口有问题」。"""
        panel = StatusPanel(runtime_snapshot_provider=lambda: {
            "gnss": {"antenna": "unknown", "port_error": None},
        })
        panel.update_gnss({"source": "none", "timestamp": None})

        assert panel.gps_fix.text() == "未连接"
        assert panel.gps_fix.toolTip() == ""

    def test_connected_waiting_fix_ignores_port_error(self):
        """已连接只是等待定位时，不得把旧的 port_error 贴到标题上。"""
        panel = StatusPanel(runtime_snapshot_provider=lambda: {
            "gnss": {"antenna": "unknown", "port_error": "旧的串口错误"},
        })
        panel.update_gnss({"source": "real", "latitude": None,
                           "longitude": None, "timestamp": None})

        assert panel.gps_fix.text() == "已连接 · 等待定位"
        assert panel.gps_fix.toolTip() == ""

    def test_injected_antenna_provider_overrides_healthy_global_singleton(
            self, monkeypatch):
        _patch_antenna(monkeypatch, "ok")
        panel = StatusPanel(runtime_snapshot_provider=lambda: {
            "gnss": {"antenna": "open"},
        })
        panel.update_gnss(dict(_FIX))

        assert panel.gps_fix.text() == "已定位 · 天线开路"
        assert tokens().status_color("warning") in panel.gps_fix.styleSheet()

    @pytest.mark.parametrize("latitude,longitude", [
        (None, 20.0),
        (10.0, None),
        (float("nan"), 20.0),
        (10.0, float("nan")),
        (float("inf"), 20.0),
        (10.0, float("-inf")),
        (90.1, 20.0),
        (-90.1, 20.0),
        (10.0, 180.1),
        (10.0, -180.1),
    ], ids=["null-lat", "null-lon", "nan-lat", "nan-lon", "inf-lat",
            "inf-lon", "lat-high", "lat-low", "lon-high", "lon-low"])
    def test_real_source_without_valid_coordinates_waits_for_fix(
            self, monkeypatch, latitude, longitude):
        _patch_antenna(monkeypatch, "unknown")
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))
        panel.update_gnss(dict(_FIX, latitude=latitude, longitude=longitude))

        assert panel.gps_fix.text() == "已连接 · 等待定位"
        assert panel.gps_lat.text() == "—"
        assert panel.gps_lon.text() == "—"
        assert panel.gps_alt.text() == "—"
        assert panel.gps_sats.text() == "—"
        assert panel.gps_hdop.text() == "—"
        assert panel.gps_error.text() == "—"
        assert panel.gps_signals.text() == "—"

    def test_mcp_real_fix_without_valid_coordinates_waits_for_fix(self):
        panel = StatusPanel()
        panel.on_gps_updated({
            "source": "real", "fix": True, "lat": 10.0,
            "lon": 20.0, "alt": 12.5, "sats": 9, "hdop": 0.9,
        })
        panel.on_gps_updated({
            "source": "real", "fix": True, "lat": None,
            "lon": float("nan"), "alt": 12.5, "sats": 9, "hdop": 0.9,
        })

        assert panel.gps_fix.text() == "已连接 · 等待定位"
        assert panel.gps_lat.text() == "—"
        assert panel.gps_lon.text() == "—"
        assert panel.gps_alt.text() == "—"

    def test_zero_coordinates_are_valid_not_a_missing_value_fallback(self):
        panel = StatusPanel()
        panel.update_gnss({"source": "real", "latitude": 0.0,
                           "longitude": 0.0})

        assert panel.gps_fix.text() == "已定位"
        assert panel.gps_lat.text() == "0.000000"
        assert panel.gps_lon.text() == "0.000000"

    def test_real_source_without_fix_is_connected_but_waiting(self):
        panel = StatusPanel()
        panel.on_gps_updated({
            "source": "real", "fix": False, "lat": 10.0,
            "lon": 20.0,
        })

        assert panel.gps_fix.text() == "已连接 · 等待定位"
        assert panel.gps_lat.text() == "—"
        assert panel.gps_lon.text() == "—"

    def test_open_antenna_appends_alarm_to_fix_label(self, monkeypatch):
        _patch_antenna(monkeypatch, "open")
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))
        text = panel.gps_fix.text()
        assert "天线开路" in text
        # 仍是“已定位”，只是追加告警——不把有 fix 的接收机标成未定位
        assert text.startswith("已定位")
        assert tokens().status_color("warning") in panel.gps_fix.styleSheet()
        # 真实坐标照常上屏，告警不挤掉定位数据
        assert panel.gps_lat.text() == "10.000000"

    def test_short_antenna_appends_alarm_to_fix_label(self, monkeypatch):
        _patch_antenna(monkeypatch, "short")
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))
        assert "天线短路" in panel.gps_fix.text()
        assert tokens().status_color("warning") in panel.gps_fix.styleSheet()

    def test_ok_antenna_shows_plain_fix(self, monkeypatch):
        _patch_antenna(monkeypatch, "ok")
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))
        text = panel.gps_fix.text()
        assert text == "已定位"
        assert not any(w in text for w in _ALARM_WORDS)
        assert tokens().COLORS["success"] in panel.gps_fix.styleSheet()

    def test_unknown_antenna_shows_plain_fix(self, monkeypatch):
        _patch_antenna(monkeypatch, "unknown")
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))
        assert panel.gps_fix.text() == "已定位"
        assert not any(w in panel.gps_fix.text() for w in _ALARM_WORDS)

    def test_no_fix_stays_disconnected_even_with_open_antenna(self, monkeypatch):
        _patch_antenna(monkeypatch, "open")
        panel = StatusPanel()
        panel.update_gnss({"source": "none", "timestamp": 1700000000})
        text = panel.gps_fix.text()
        assert text == "未连接"
        assert "已定位" not in text
        assert not any(w in text for w in _ALARM_WORDS)
        assert panel.gps_lat.text() == "—"

    def test_waiting_fix_with_open_antenna_warns(self, monkeypatch):
        """已连接却等不到定位时，天线开路要和「等待定位」一起说。"""
        _patch_antenna(monkeypatch, "open")
        panel = StatusPanel()
        panel.update_gnss({"source": "real", "latitude": None,
                           "longitude": None, "timestamp": None})
        text = panel.gps_fix.text()
        assert text.startswith("已连接 · 等待定位")
        assert "天线开路" in text
        assert tokens().status_color("warning") in panel.gps_fix.styleSheet()
        # 空态仍是空态：告警不把坐标补成读数
        assert panel.gps_lat.text() == "—"

    def test_waiting_fix_with_short_antenna_warns(self, monkeypatch):
        _patch_antenna(monkeypatch, "short")
        panel = StatusPanel()
        panel.update_gnss({"source": "real", "latitude": None,
                           "longitude": None, "timestamp": None})
        assert "天线短路" in panel.gps_fix.text()

    def test_waiting_fix_with_ok_antenna_stays_plain(self, monkeypatch):
        _patch_antenna(monkeypatch, "ok")
        panel = StatusPanel()
        panel.update_gnss({"source": "real", "latitude": None,
                           "longitude": None, "timestamp": None})
        text = panel.gps_fix.text()
        assert text == "已连接 · 等待定位"
        assert not any(w in text for w in _ALARM_WORDS)

    def test_snapshot_failure_keeps_plain_fix(self, monkeypatch):
        def _boom():
            raise RuntimeError("快照不可用")

        monkeypatch.setattr(runtime_sources, "get_runtime_sources", _boom)
        panel = StatusPanel()
        panel.update_gnss(dict(_FIX))  # 不抛
        text = panel.gps_fix.text()
        assert text == "已定位"
        assert not any(w in text for w in _ALARM_WORDS)
        assert panel.gps_lat.text() == "10.000000"
