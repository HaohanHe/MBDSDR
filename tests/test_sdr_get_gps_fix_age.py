# SPDX-License-Identifier: MIT
"""`sdr_get_gps` 必须报「这条定位有多旧」（`fix_age_s`），新鲜时不占位。

背景：串口还连着、NMEA 却不再更新时，监视器仍会吐出最后一个 fix——不回执
年龄，这条一小时前的旧解读起来和刚定位一模一样。桌面一句话版、手机、头显
都已按 `fix_age_s` 报（`link_status_text._age_segment` 是唯一口径），AI 侧
的 `sdr_get_gps` 独缺这一行。本文件钉住：
  - 新鲜（≤5 s）不占位，旧回执不变；
  - 12.5 s / 90 s 如实写秒/分钟，并说明「不是刚定位」；
  - 负值是时钟回拨，照写负值、不夹成 0、不叠「不是刚定位」；
  - None/bool/非数字/NaN 不编读数；
  - 天线告警与年龄共存。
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


def _fix(**extra):
    data = {
        "connected": True, "fix": True,
        "lat_deg": 1.0, "lon_deg": 2.0, "satellites": 9, "hdop": 1.1,
    }
    data.update(extra)
    return data


def test_fresh_fix_does_not_occupy(monkeypatch):
    _use(monkeypatch, _fix(fix_age_s=0.4))
    out = _get_gps(None)
    assert "距上次定位" not in out
    assert "GPS 定位: 1.00000, 2.00000" in out


def test_stale_seconds_are_reported(monkeypatch):
    _use(monkeypatch, _fix(fix_age_s=12.5))
    out = _get_gps(None)
    assert "距上次定位 12.5 s（不是刚定位）" in out


def test_stale_minutes_are_reported(monkeypatch):
    _use(monkeypatch, _fix(fix_age_s=90))
    out = _get_gps(None)
    assert "距上次定位 1 分钟（不是刚定位）" in out


def test_negative_age_is_clock_rollback_not_zero(monkeypatch):
    _use(monkeypatch, _fix(fix_age_s=-3))
    out = _get_gps(None)
    assert "距上次定位 -3 s（负值：时钟回拨）" in out
    assert "不是刚定位" not in out


def test_unknown_age_values_are_not_faked(monkeypatch):
    for value in (None, True, "12", float("nan"), float("inf")):
        _use(monkeypatch, _fix(fix_age_s=value))
        out = _get_gps(None)
        assert "距上次定位" not in out, value
        assert "1.00000" in out, value


def test_antenna_warning_and_age_coexist(monkeypatch):
    _use(monkeypatch, _fix(fix_age_s=30, antenna="open"))
    out = _get_gps(None)
    assert "距上次定位 30 s（不是刚定位）" in out
    assert "天线开路" in out
