# SPDX-License-Identifier: MIT
"""`sdr_get_gps` 必须报「定位来自哪个串口」——换错口是最常见的「连上却没定位」。

背景：同一台机常有多个候选串口（本机 `COM6`/`COM7` 都是蓝牙串口描述），
只写「已连接」或只给经纬度，模型无法判断这条解是不是那根天线的，也无法
把「换一个口再试」作为下一步。快照本来就有 `gnss.port`，旧实现一个字没报。
本文件钉住：
  - 已定位 → 带「端口 COM6」；
  - 已连接·等待定位 → 端口写在括号里，天线告警仍并存；
  - 端口缺失/空白/非字符串 → 不占位（不写「端口 None」）。
"""
from __future__ import annotations

from mbdsdr_ai import runtime_sources as rs_mod
from mbdsdr_ai.sdr_tools import _get_gps


class _FakeSources:
    def __init__(self, gnss):
        self._gnss = gnss

    def snapshot(self):
        return {"gnss": self._gnss}


def _use(monkeypatch, gnss):
    monkeypatch.setattr(
        rs_mod, "get_runtime_sources", lambda: _FakeSources(gnss))


def test_fix_reports_port(monkeypatch):
    _use(monkeypatch, {
        "connected": True, "fix": True, "lat_deg": 1.0, "lon_deg": 2.0,
        "satellites": 9, "hdop": 1.1, "port": "COM6",
    })
    out = _get_gps(None)
    assert "端口 COM6" in out
    assert "卫星 9 颗" in out


def test_waiting_fix_reports_port_and_antenna(monkeypatch):
    _use(monkeypatch, {
        "connected": True, "fix": False, "port": "COM7", "antenna": "open",
    })
    out = _get_gps(None)
    assert "搜索中" in out
    assert "端口 COM7" in out
    assert "天线开路" in out


def test_missing_port_does_not_occupy(monkeypatch):
    _use(monkeypatch, {
        "connected": True, "fix": True, "lat_deg": 1.0, "lon_deg": 2.0,
        "satellites": 4, "hdop": 2.0,
    })
    assert "端口" not in _get_gps(None)
    _use(monkeypatch, {
        "connected": True, "fix": False, "port": "   ",
    })
    assert "端口" not in _get_gps(None)


def test_waiting_fix_without_port_keeps_old_wording(monkeypatch):
    _use(monkeypatch, {"connected": True, "fix": False})
    assert "GPS 定位: 搜索中（已连接，等待定位）" in _get_gps(None)
