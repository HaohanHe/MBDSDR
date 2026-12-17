# SPDX-License-Identifier: MIT
"""桌面侧主动值守规则引擎测试（纯 Python，固定时钟，无设备/无网络）。"""
import json
import os
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from mbdsdr_ai.proactive_briefing import (  # noqa: E402
    ACTION_OPEN_SETTINGS,
    ACTION_OPEN_SKY,
    ACTION_OPEN_SPECTRUM,
    ACTION_RECONNECT,
    ProactiveBriefingEngine,
    next_pass_from_tle,
    pass_to_briefing,
    receiver_state_from_controller,
    refresh_engine,
    station_ready_from_sources,
)


class _Clock:
    def __init__(self, now):
        self.now = float(now)

    def __call__(self):
        return self.now


class _FakeTime:
    def __init__(self, unix):
        self._unix = float(unix)

    def utc_datetime(self):
        return datetime.fromtimestamp(self._unix, tz=timezone.utc)


def _ids(items):
    return [s.id for s in items]


def test_reconnect_rule_states_and_toggle():
    clock = _Clock(1_000_000)
    eng = ProactiveBriefingEngine(clock=clock)
    eng.set_station_ready(True)

    # 未配置地址 → 不提示重连
    eng.set_receiver(configured=False, connected=False)
    assert ACTION_RECONNECT not in [s.action for s in eng.poll()]

    # 已配置未连接 → 建议重连
    eng.set_receiver(configured=True, connected=False, host="192.168.1.50", port=1234)
    s = [x for x in eng.poll() if x.action == ACTION_RECONNECT]
    assert len(s) == 1
    assert s[0].id == "reconnect_receiver"
    assert s[0].host == "192.168.1.50" and s[0].port == 1234
    assert "192.168.1.50:1234" in s[0].detail

    # 握手期（connecting）不提示；退避重连中（reconnecting）仍提示
    eng.set_receiver(configured=True, connected=False, state="connecting", host="h", port=1)
    assert ACTION_RECONNECT not in [x.action for x in eng.poll()]
    eng.set_receiver(configured=True, connected=False, state="reconnecting", host="h", port=1)
    assert ACTION_RECONNECT in [x.action for x in eng.poll()]

    # 已连接 → 不提示
    eng.set_receiver(configured=True, connected=True, state="connected", host="h", port=1)
    assert ACTION_RECONNECT not in [x.action for x in eng.poll()]

    # 关闭分项开关 → 不提示
    eng2 = ProactiveBriefingEngine(clock=clock, receiver_watch=False)
    eng2.set_station_ready(True)
    eng2.set_receiver(configured=True, connected=False, host="h", port=1)
    assert ACTION_RECONNECT not in [x.action for x in eng2.poll()]

    # 总开关关闭 → 不产生可见建议也不记留痕
    eng3 = ProactiveBriefingEngine(clock=clock, enabled=False)
    eng3.set_receiver(configured=True, connected=False, host="h", port=1)
    assert eng3.poll() == []
    assert eng3.audit == ()


def test_station_missing_dismiss_restore_and_audit():
    clock = _Clock(2_000)
    eng = ProactiveBriefingEngine(clock=clock)
    suggestions = eng.poll()
    assert [s.action for s in suggestions] == [ACTION_OPEN_SETTINGS]
    assert [e.kind for e in eng.audit] == ["proposed"]
    assert eng.audit[0].action == ACTION_OPEN_SETTINGS

    # 忽略后不再提示
    assert eng.dismiss("station_missing") is True
    assert eng.poll() == []
    assert eng.audit[0].kind == "dismissed"
    # 重复忽略无效
    assert eng.dismiss("station_missing") is False

    # 条件恢复（站址就绪）→ 忽略清除；再缺失 → 重新提醒并记新提议
    eng.set_station_ready(True)
    assert eng.poll() == []
    clock.now = 3_000
    eng.set_station_ready(False)
    again = eng.poll()
    assert [s.action for s in again] == [ACTION_OPEN_SETTINGS]
    proposed = [e for e in eng.audit if e.kind == "proposed"]
    assert len(proposed) == 2
    assert proposed[0].at_unix == 3_000


def test_pass_suggestion_window_offline_and_toggle():
    now = 1_700_000_000.0
    clock = _Clock(now)
    eng = ProactiveBriefingEngine(clock=clock)
    eng.set_station_ready(True)

    # 5 分钟后升起、12 分钟后落下 → 15 分钟窗口内提示
    eng.update_next_pass(
        {"name": "ISS (ZARYA)", "rise_unix": now + 300, "set_unix": now + 720, "max_alt": 42.4},
        offline=False,
    )
    s = [x for x in eng.poll() if x.action == ACTION_OPEN_SKY]
    assert len(s) == 1
    assert s[0].pass_name == "ISS (ZARYA)"
    assert s[0].pass_offline is False
    assert "最高仰角 42°" in s[0].detail
    assert "离线星历·可能偏差" not in s[0].detail
    assert s[0].id == "pass_ISS (ZARYA)_%d" % int((now + 300) * 1000)

    # 同一场从离线切在线（或反之）会刷新建议与标记
    eng.update_next_pass(
        {"name": "ISS (ZARYA)", "rise_unix": now + 300, "set_unix": now + 720, "max_alt": 42.4},
        offline=True,
    )
    s = [x for x in eng.poll() if x.action == ACTION_OPEN_SKY]
    assert s[0].pass_offline is True
    assert s[0].detail.endswith("离线星历·可能偏差")

    # 窗口外（16 分钟后）不提示；已落下不提示
    eng.update_next_pass(
        {"name": "ISS (ZARYA)", "rise_unix": now + 960, "set_unix": now + 1500, "max_alt": 30},
    )
    assert ACTION_OPEN_SKY not in [x.action for x in eng.poll()]
    eng.update_next_pass(
        {"name": "OLD", "rise_unix": now - 900, "set_unix": now - 10, "max_alt": 30},
    )
    assert ACTION_OPEN_SKY not in [x.action for x in eng.poll()]

    # 站址不就绪 / 关闭过境提醒 → 不提示
    eng.update_next_pass(
        {"name": "ISS", "rise_unix": now + 60, "set_unix": now + 600, "max_alt": 20},
    )
    eng.set_station_ready(False)
    assert ACTION_OPEN_SKY not in [x.action for x in eng.poll()]
    eng.set_station_ready(True)
    eng.pass_reminders = False
    assert ACTION_OPEN_SKY not in [x.action for x in eng.poll()]


def test_pass_to_briefing_duck_typed_sat_pass():
    sat = SimpleNamespace(
        sat_name="NOAA 19",
        rise_time=_FakeTime(1_700_000_300),
        set_time=_FakeTime(1_700_000_900),
        max_alt=33.0,
    )
    info = pass_to_briefing(sat)
    assert info["name"] == "NOAA 19"
    assert info["rise_unix"] == 1_700_000_300
    assert info["set_unix"] == 1_700_000_900
    assert info["max_alt"] == 33.0
    assert pass_to_briefing(sat, name="override")["name"] == "override"


def test_signal_activity_observe_dedupe_dismiss_and_new_event():
    clock = _Clock(5_000)
    eng = ProactiveBriefingEngine(clock=clock)
    eng.set_station_ready(True)
    assert eng.poll() == []

    # 首次显式上报 → 生成信号建议；同键重复上报被忽略
    assert eng.observe_activity(
        frequency_hz=145_800_000, mode="nfm", level_dbfs=-48.2, source="scan", epoch_unix=100
    ) is True
    assert eng.observe_activity(
        frequency_hz=145_800_000, mode="nfm", level_dbfs=-48.2, source="scan", epoch_unix=100
    ) is False
    s = eng.poll()
    assert [x.action for x in s] == [ACTION_OPEN_SPECTRUM]
    assert s[0].signal_freq_hz == 145_800_000
    assert s[0].detail == "145.8000 MHz · NFM · -48.2 dBFS"

    sid = s[0].id
    assert eng.dismiss(sid) is True
    assert ACTION_OPEN_SPECTRUM not in [x.action for x in eng.poll()]

    # 新活动（新 epoch）→ 重新提醒
    assert eng.observe_activity(
        frequency_hz=144_800_000, mode="wfm", level_dbfs=-39.0, source="squelch", epoch_unix=200
    ) is True
    s = eng.poll()
    assert [x.action for x in s] == [ACTION_OPEN_SPECTRUM]
    assert s[0].signal_freq_hz == 144_800_000
    assert s[0].id != sid

    # 关闭信号提醒 → 不提示
    eng.signal_reminders = False
    assert ACTION_OPEN_SPECTRUM not in [x.action for x in eng.poll()]


def test_audit_cap_clear_and_json_dicts():
    clock = _Clock(10_000)
    eng = ProactiveBriefingEngine(clock=clock, audit_cap=3)
    # 连续换站址状态触发多条提议/忽略留痕，验证上限
    eng.set_receiver(configured=True, connected=False, host="a", port=1)
    eng.poll()  # proposed reconnect + proposed station
    eng.dismiss("station_missing")
    eng.dismiss("reconnect_receiver")
    eng.set_receiver(configured=True, connected=False, host="b", port=2)  # 条件未消失，不重复 proposed
    eng.poll()
    assert len(eng.audit) <= 3
    assert all(e.kind in ("proposed", "dismissed") for e in eng.audit)

    eng.clear_audit()
    assert eng.audit == ()

    # 条件先消失（连接成功）再断开 → 旧忽略清除，可再次提议；poll_dicts 可 JSON 序列化
    eng.set_station_ready(True)
    eng.set_receiver(configured=True, connected=True, state="connected")
    eng.poll()
    eng.set_receiver(configured=True, connected=False, host="c", port=3)
    payload = eng.poll_dicts()
    assert payload and payload[0]["action"] == ACTION_RECONNECT
    assert json.loads(json.dumps(payload, ensure_ascii=False))[0]["host"] == "c"


def test_next_pass_from_tle_real_sgp4_and_engine_suggestion():
    """真实 SGP4 过境 → next_pass_from_tle → 规则引擎在窗口内给出「过境即将开始」。"""
    from mbdsdr_ai import sat_tracker

    tle = sat_tracker._BUILTIN_TLES[0]
    station = SimpleNamespace(lat_deg=40.0, lon_deg=-100.0, alt_m=0.0)
    start = 1790340000.0  # 2026-09-25 12:00 UTC，靠近内置快照历元
    info = next_pass_from_tle(tle, station, hours=12.0, start_unix=start, now_unix=start)
    assert info is not None
    assert info["name"]
    assert info["rise_unix"] >= start
    assert info["set_unix"] > info["rise_unix"]
    assert info["max_alt"] > 10.0

    # 起点之后已结束的场次被过滤（只能是更晚的第二场或 None）
    later = next_pass_from_tle(
        tle, station, hours=12.0, start_unix=start, now_unix=info["set_unix"] + 1.0
    )
    assert later is None or later["set_unix"] > info["set_unix"] + 1.0

    # 无 TLE → None，不造假
    assert next_pass_from_tle([], station, hours=6.0, start_unix=start) is None

    # 规则引擎集成：升起前 5 分钟（15 分钟内）→ 过境建议，仍要求 station_ready
    clock = _Clock(info["rise_unix"] - 300.0)
    eng = ProactiveBriefingEngine(clock=clock)
    eng.update_next_pass(info, offline=False)
    assert ACTION_OPEN_SKY not in [s.action for s in eng.poll()]  # 缺站址时不提示过境
    eng.set_station_ready(True)
    sky = [s for s in eng.poll() if s.action == ACTION_OPEN_SKY]
    assert len(sky) == 1
    assert sky[0].pass_name == info["name"]
    assert sky[0].pass_rise_unix == info["rise_unix"]


class _FakeController:
    def __init__(self, connected=False, reconnect_enabled=True, stopped=""):
        self.connected = connected
        self.reconnect_enabled = reconnect_enabled
        self.stopped = stopped

    def is_connected(self):
        return self.connected

    def sdr_reconnect_status(self):
        return {
            "enabled": self.reconnect_enabled,
            "connected": self.connected,
            "attempts": 2,
            "stopped_reason": self.stopped,
        }


class _FakeGnssMonitor:
    def __init__(self, connected, pos):
        self._connected = connected
        self._pos = pos

    def is_connected(self):
        return self._connected

    def get_position(self):
        return self._pos


def test_receiver_state_from_controller_and_refresh_engine():
    clock = _Clock(10_000)
    eng = ProactiveBriefingEngine(clock=clock)
    ctl = _FakeController(connected=False)

    st = receiver_state_from_controller(ctl, host="192.168.1.50", port=1234)
    assert st["configured"] is True
    assert st["connected"] is False
    assert st["state"] == "reconnecting"

    out = refresh_engine(
        eng, controller=ctl, host="192.168.1.50", port=1234, manual_station_ready=True
    )
    assert ACTION_RECONNECT in [s.action for s in out]

    # 已连接 → 不再提示重连
    ctl.connected = True
    out = refresh_engine(
        eng, controller=ctl, host="192.168.1.50", port=1234, manual_station_ready=True
    )
    assert ACTION_RECONNECT not in [s.action for s in out]

    # 未给 host → 不猜地址、不提示重连；gave_up 后仍给人工重连建议
    ctl.connected = False
    ctl.reconnect_enabled = False
    ctl.stopped = "gave_up"
    out = refresh_engine(
        eng, controller=ctl, host="", port=1234, manual_station_ready=True
    )
    assert ACTION_RECONNECT not in [s.action for s in out]
    out = refresh_engine(
        eng, controller=ctl, host="192.168.1.50", port=1234, manual_station_ready=True
    )
    assert ACTION_RECONNECT in [s.action for s in out]

    # 控制器读状态抛异常 → 保守按未连接/未配置，不误报
    class _BadCtl:
        def is_connected(self):
            raise RuntimeError("boom")

    bad = receiver_state_from_controller(_BadCtl(), host="192.168.1.50", port=1234)
    assert bad["connected"] is False and bad["configured"] is False


def test_station_ready_from_gnss_sources_and_offline_pass_flag():
    ok_pos = SimpleNamespace(source="real", lat=10.0, lon=20.0)
    assert station_ready_from_sources(manual_station_ready=True) is True
    assert station_ready_from_sources(
        manual_station_ready=False, gnss_monitor=_FakeGnssMonitor(True, ok_pos)
    ) is True
    assert station_ready_from_sources(
        manual_station_ready=False, gnss_monitor=_FakeGnssMonitor(False, ok_pos)
    ) is False
    assert station_ready_from_sources(
        manual_station_ready=False,
        gnss_monitor=_FakeGnssMonitor(
            True, SimpleNamespace(source="none", lat=None, lon=None)
        ),
    ) is False

    class _BadMon:
        def is_connected(self):
            raise RuntimeError("boom")

    assert station_ready_from_sources(gnss_monitor=_BadMon()) is False

    # refresh_engine 透传 offline 与站址来源；gave_up 后给重连建议 + 离线过境建议
    now = 1_700_000_000.0
    eng = ProactiveBriefingEngine(clock=_Clock(now))
    out = refresh_engine(
        eng,
        controller=_FakeController(
            connected=False, reconnect_enabled=False, stopped="gave_up"
        ),
        host="192.168.1.50",
        port=1234,
        gnss_monitor=_FakeGnssMonitor(True, ok_pos),
        next_pass={
            "name": "ISS (ZARYA)",
            "rise_unix": now + 300,
            "set_unix": now + 720,
            "max_alt": 40.0,
        },
        offline=True,
    )
    sky = [s for s in out if s.action == ACTION_OPEN_SKY]
    assert len(sky) == 1 and sky[0].pass_offline is True
    assert ACTION_RECONNECT in [s.action for s in out]
