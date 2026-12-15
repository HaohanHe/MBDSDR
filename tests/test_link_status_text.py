# SPDX-License-Identifier: MIT
"""
tests/test_link_status_text.py
==============================
`/status` 的 SDR / GNSS 段 → 一句人话（桌面配对对话框常显的那两行）。

钉住的口径（与头显 `GatewayFormat`、手机摘要同一套）：
  - 整段缺失说「未接入」，不说「未连接」——没拿到快照不是连接失败；
  - 只有配置没有实时快照时不许写「已连接」；
  - 数据/定位年龄照实写，负数是时钟回拨、不夹成 0，非有限值不占位；
  - 天线开/短路带「检查馈线与接头」，unknown 不占位；
  - 时基旧别名（gnss/system）按文档归一；只读已知字段，经纬度不进这句文本。

运行：
    python -m pytest tests/test_link_status_text.py -q
"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from mbdsdr_ai.link_status_text import (  # noqa: E402
    GNSS_MISSING_TEXT,
    SDR_MISSING_TEXT,
    gnss_status_line,
    sdr_status_line,
)


class TestSdrLine:
    def test_missing_section_says_not_connected_not_failure(self):
        assert sdr_status_line(None) == SDR_MISSING_TEXT
        assert sdr_status_line({}) != SDR_MISSING_TEXT  # 空对象 ≠ 未接入
        assert "未接入" in SDR_MISSING_TEXT
        assert "未连接" not in SDR_MISSING_TEXT

    def test_missing_reason_is_carried_instead_of_saying_not_configured(self):
        """provider 抛错时 /status 把原因放进 missing：要带出来。"""
        line = sdr_status_line(
            None, ["sdr.live: RuntimeError: 快照读不到", "gnss"])
        assert "未接入" in line and "RuntimeError" in line
        assert "快照读不到" in line

    def test_connected_with_device_and_data_age(self):
        line = sdr_status_line({
            "connected": True, "device": "RTL-SDR", "data_age_s": 6.0,
        })
        assert line.startswith("SDR 链路：已连接")
        assert "设备 RTL-SDR" in line
        assert "距上次数据 6 s" in line

    def test_stalled_is_said_not_hidden(self):
        line = sdr_status_line({"connected": True, "stalled": True})
        assert "已停流" in line
        assert not line.rstrip().endswith("：")  # 没原因就不补冒号

    def test_stalled_carries_read_reason(self):
        """停流原因是可诊断信息，一句话版不能只写「已停流」。"""
        line = sdr_status_line({
            "connected": True, "stalled": True,
            "last_read_reason": "读超时（5 s 没有新样本）",
        })
        assert "已停流（连着但没数据）：读超时（5 s 没有新样本）" in line

    def test_disconnected_keeps_reason(self):
        line = sdr_status_line({
            "connected": False, "reason": "对端关闭连接",
        })
        assert line.startswith("SDR 链路：未连接")
        assert "对端关闭连接" in line

    def test_config_only_never_claims_connected(self):
        line = sdr_status_line({
            "rtl_tcp": {"host": "127.0.0.1", "port": 1234},
            "lease_active": False,
        })
        assert "仅配置" in line
        assert "已连接" not in line

    def test_negative_age_is_clock_rollback(self):
        line = sdr_status_line({"connected": True, "data_age_s": -3.0})
        assert "距上次数据 -3 s" in line
        assert "时钟回拨" in line

    @pytest.mark.parametrize("age, want", [
        (59.9, "距上次数据 59.9 s"),
        (60.0, "距上次数据 1 分钟"),
        (119.9, "距上次数据 1 分钟"),   # 向下取整，与头显同一口径
        (600.0, "距上次数据 10 分钟"),
        (3600.0, "距上次数据 60 分钟"),  # 不升小时：三端都停在分钟
    ])
    def test_long_age_switches_to_minutes(self, age, want):
        line = sdr_status_line({"connected": True, "data_age_s": age})
        assert want in line

    def test_negative_age_stays_seconds_even_when_large(self):
        """时钟回拨不换算成分钟：排查要看原文秒数。"""
        line = sdr_status_line({"connected": True, "data_age_s": -180.0})
        assert "距上次数据 -180 s" in line
        assert "时钟回拨" in line

    @pytest.mark.parametrize("age", [None, float("nan"), float("inf"), "abc"])
    def test_bad_age_is_omitted(self, age):
        line = sdr_status_line({"connected": True, "data_age_s": age})
        assert "距上次数据" not in line

    def test_reconnect_states(self):
        stopped = sdr_status_line({
            "connected": False,
            "reconnect": {"enabled": True, "stopped_reason": "达到重试上限"},
        })
        assert "重连已停（达到重试上限）" in stopped
        waiting = sdr_status_line({
            "connected": False,
            "reconnect": {"enabled": True, "attempts": 2, "next_retry_in_s": 5},
        })
        assert "重连第 2 次" in waiting and "5 s 后重试" in waiting
        disabled = sdr_status_line({
            "connected": False, "reconnect": {"enabled": False, "attempts": 2},
        })
        assert "重连" not in disabled

    def test_reconnect_last_error_is_shown_and_truncated(self):
        """重连一直失败时要说原因，长原因截断但保留开头（用户能认出来）。"""
        line = sdr_status_line({
            "connected": False,
            "reconnect": {"enabled": True, "attempts": 3,
                          "next_retry_in_s": 2,
                          "last_error": "OSError: [Errno 13] Access is denied"},
        })
        assert "重连第 3 次" in line
        assert "最近错误：OSError" in line
        assert "Access is denied" in line

        long_line = sdr_status_line({
            "connected": False,
            "reconnect": {"enabled": True, "attempts": 1,
                          "last_error": "X" * 200},
        })
        assert "…" in long_line
        assert "X" * 100 not in long_line, "长原因必须截断，别撑爆一行"

    def test_reconnect_error_alone_is_enough_to_report(self):
        """只有 last_error、没有次数/等待时也要报（不能吞掉「为什么」。"""
        line = sdr_status_line({
            "connected": False,
            "reconnect": {"enabled": True, "last_error": "TimeoutError: 打开超时"},
        })
        assert "等待重连" in line and "TimeoutError" in line


class TestGnssLine:
    def test_missing_section(self):
        assert gnss_status_line(None) == GNSS_MISSING_TEXT
        assert gnss_status_line(None, ["sdr"]) == GNSS_MISSING_TEXT
        with_reason = gnss_status_line(None, ["gnss: TimeoutError: 串口无响应"])
        assert "未接入" in with_reason and "TimeoutError" in with_reason

    def test_full_fix_line(self):
        line = gnss_status_line({
            "connected": True, "port": "COM7", "fix": True, "fix_age_s": 1.5,
            "satellites": 9, "hdop": 0.9, "antenna": "ok",
            "time_source": "gnss",
        })
        assert line.startswith("GNSS 链路：已连接")
        assert "端口 COM7" in line
        assert "定位有效" in line
        assert "距上次定位 1.5 s" in line
        assert "9 颗卫星" in line
        assert "HDOP 0.9" in line
        assert "天线正常" in line
        # 旧别名 gnss → nmea（与 gnss_timestamps 文档一致）
        assert "时基 GNSS-NMEA" in line

    @pytest.mark.parametrize("age, want", [
        (59.0, "距上次定位 59 s"),
        (60.0, "距上次定位 1 分钟"),
        (1800.0, "距上次定位 30 分钟"),
    ])
    def test_long_fix_age_switches_to_minutes(self, age, want):
        line = gnss_status_line({"connected": True, "fix": True,
                                 "fix_age_s": age})
        assert want in line

    def test_no_fix_and_short_antenna_are_actionable(self):
        line = gnss_status_line({
            "connected": True, "fix": False, "antenna": "short",
            "time_source": "none",
        })
        assert "无定位" in line
        assert "天线短路（检查馈线与接头）" in line
        assert "本机时钟（未授时）" in line

    def test_unknown_antenna_does_not_take_space(self):
        line = gnss_status_line({"connected": True, "fix": True,
                                 "antenna": "unknown"})
        assert "天线" not in line

    def test_disconnected_keeps_reason(self):
        line = gnss_status_line({
            "connected": False, "reason": "串口拔出", "time_source": "system",
        })
        assert line.startswith("GNSS 链路：未连接")
        assert "串口拔出" in line
        assert "本机时钟（未授时）" in line

    def test_disconnected_keeps_port_error(self):
        """口开着却没数据时，一句话版也要说出来（与面板同一细分）。"""
        reason = ("串口 COM6 已打开，但 5 s 内没有收到任何数据：检查波特率/接线，"
                  "或该口不是 GNSS 模块")
        line = gnss_status_line({
            "connected": False, "reason": "GNSS 未连接",
            "port_error": reason, "time_source": "system",
        })
        assert "串口 COM6 已打开" in line
        assert line.index("GNSS 未连接") < line.index("串口 COM6 已打开"), (
            "先说结论再说原因，避免句子读起来像「开着」")

    def test_connected_ignores_port_error(self):
        """已连接时不贴旧的串口错误（自愈后不该继续吓人）。"""
        line = gnss_status_line({
            "connected": True, "fix": True, "port_error": "旧的串口错误",
        })
        assert "旧的串口错误" not in line

    def test_empty_port_error_is_ignored(self):
        line = gnss_status_line({"connected": False, "port_error": "   "})
        assert line.startswith("GNSS 链路：未连接")
        assert line.count("·") == 0 or "  " not in line

    def test_coordinates_never_leak_into_text(self):
        line = gnss_status_line({
            "connected": True, "fix": True,
            "lat_deg": 45.123, "lon_deg": 120.456, "alt_m": 88.0,
        })
        assert "45.123" not in line and "120.456" not in line
        assert "88" not in line.replace("GNSS 链路", "")

    @pytest.mark.parametrize("value", [3.7, 0.5, -1])
    def test_fractional_or_negative_satellites_are_omitted(self, value):
        """卫星数是计数：小数是上游塞错字段，负数无效——都不许占位。"""
        line = gnss_status_line({
            "connected": True, "fix": True, "satellites": value,
        })
        assert "颗卫星" not in line

    def test_integral_float_satellites_render_without_fraction(self):
        line = gnss_status_line({
            "connected": True, "fix": True, "satellites": 9.0,
        })
        assert "9 颗卫星" in line
        assert "9.0" not in line

    @pytest.mark.parametrize("value", [0, 0.0, -0.3, float("nan"),
                                       float("inf"), float("-inf")])
    def test_nonphysical_hdop_is_omitted(self, value):
        """HDOP 定义域 (0, +∞)：0/负数/NaN/Inf 写出来比不写更误导。"""
        line = gnss_status_line({
            "connected": True, "fix": True, "hdop": value,
        })
        assert "HDOP" not in line
