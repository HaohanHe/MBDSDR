# SPDX-License-Identifier: MIT
"""RMC 解析：空字段不是 0，状态 V 不展示（可能是上一次的）坐标。

背景（两个独立缺陷，同一类红线）：
  1. `new_spacetime.parse_gnss_rmc` 把空的 speed/course 字段填成 `0.0`，工具回执
     显示「速度: 0.0 节 = 0.0 km/h」——把「这一句没给」说成「静止」。
     `serial_gnss._parse_rmc` 早已按 None 处理，两个解析器口径相反。
  2. status=V（导航数据不可信）时旧实现仍返回经纬度（不少模块此时填的是上一次的
     解），工具先写「定位状态: 无效」再列出坐标，用户会当当前站址用。

本文件钉住：layer 层（parse_gnss_rmc）与工具层（gnss_parse_rmc）都按「缺测=—」，
V 状态不给坐标；有效句子的数值照常。
"""
from __future__ import annotations

from mbdsdr_ai import sdr_tools as mod
from mbdsdr_ai.new_spacetime import parse_gnss_rmc

# 有效定位、但速度/航向字段为空（真实模块在静止或未解算速度时会这样发）。
_VALID_NO_SPEED = "$GNRMC,072545.00,A,1000.0000,N,02000.0000,E,,,010126,,,A*6A"
# 状态 V：字段里还带着上一次的经纬度。
_INVALID_WITH_COORDS = "$GNRMC,072545.00,V,1000.0000,N,02000.0000,E,,,010126,,,N*7B"


def test_valid_rmc_idle_speed_is_none_not_zero():
    info = parse_gnss_rmc(_VALID_NO_SPEED)
    assert info is not None and info["valid"] is True
    assert info["speed_knots"] is None
    assert info["speed_kmh"] is None
    assert info["course_deg"] is None


def test_invalid_rmc_drops_coordinates():
    info = parse_gnss_rmc(_INVALID_WITH_COORDS)
    assert info is not None and info["valid"] is False
    assert info["latitude"] is None and info["longitude"] is None
    # 时间仍可解析（授时链路只认 valid，不拿它当站址）
    assert info["utc_time"] is not None


def test_tool_reply_says_dash_for_missing_speed():
    text = mod._gnss_parse_rmc({"nmea": _VALID_NO_SPEED})
    assert "定位状态: 有效" in text
    assert "速度: —（该句未给速度字段）" in text
    assert "航向: —（该句未给航向字段）" in text
    assert "0.0 节" not in text


def test_tool_reply_hides_stale_coordinates_for_invalid_fix():
    text = mod._gnss_parse_rmc({"nmea": _INVALID_WITH_COORDS})
    assert "定位状态: 无效" in text
    assert "纬度: 10.000000" not in text
    assert "经纬度: —（状态 V" in text


def test_tool_reply_still_shows_real_numbers():
    nmea = "$GNRMC,072545.00,A,1000.0000,N,02000.0000,E,5.0,90.0,010126,,,A*68"
    text = mod._gnss_parse_rmc({"nmea": nmea})
    assert "速度: 5.0 节 = 9.3 km/h" in text
    assert "航向: 90.0°" in text


def test_bad_sentence_still_reports_parse_failure():
    assert mod._gnss_parse_rmc({"nmea": "not nmea"}).startswith("RMC 解析失败")
