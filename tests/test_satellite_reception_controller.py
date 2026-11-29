# SPDX-License-Identifier: MIT
"""桌面卫星接收任务状态机：启动顺序、失败回滚、过境收尾。"""
from __future__ import annotations

import pytest

from desktop.satellite_reception import SatelliteReceptionController


def _controller(events, *, tracking=True, gimbal=True, recording=True,
                live_decode=True, iq_decode=True):
    def mark(name, result=None):
        def fn(*args):
            events.append((name, *args))
            return result if result is not None else True
        return fn

    def stop_record():
        events.append(("stop_recording",))
        return r"D:\recordings\pass.iq"

    return SatelliteReceptionController(
        start_tracking=mark("start_tracking", tracking),
        stop_tracking=mark("stop_tracking"),
        start_gimbal=mark("start_gimbal", gimbal),
        stop_gimbal=mark("stop_gimbal"),
        start_recording=mark("start_recording", recording),
        stop_recording=stop_record,
        start_live_decode=mark("start_live_decode", live_decode),
        stop_live_decode=mark("stop_live_decode"),
        decode_iq=mark("decode_iq", iq_decode),
        status=lambda _msg: None,
    )


def test_start_orders_tracking_gimbal_recording_live_decode():
    events = []
    ctl = _controller(events)
    res = ctl.start("NOAA 19", 137.1e6, follow_gimbal=True,
                    record=True, decode_mode="apt")
    assert res["ok"] is True
    assert ctl.active is True
    names = [e[0] for e in events]
    assert names.index("start_tracking") < names.index("start_gimbal")
    assert names.index("start_gimbal") < names.index("start_recording")
    assert names.index("start_recording") < names.index("start_live_decode")


def test_tracking_failure_stops_before_other_hardware():
    events = []
    ctl = _controller(events, tracking=False)
    res = ctl.start("NOAA 19", 137.1e6, follow_gimbal=True,
                    record=True, decode_mode="apt")
    assert res["ok"] is False
    assert res["failed_step"] == "start_tracking"
    assert [e[0] for e in events] == ["start_tracking"]
    assert ctl.active is False


def test_gimbal_failure_rolls_back_tracking():
    events = []
    ctl = _controller(events, gimbal=False)
    res = ctl.start("NOAA 19", 137.1e6, follow_gimbal=True,
                    record=True, decode_mode="apt")
    assert res["ok"] is False
    assert res["failed_step"] == "start_gimbal"
    assert [e[0] for e in events] == [
        "start_tracking", "start_gimbal", "stop_tracking"]


def test_recording_failure_rolls_back_gimbal_and_tracking():
    events = []
    ctl = _controller(events, recording=False)
    res = ctl.start("NOAA 19", 137.1e6, follow_gimbal=True,
                    record=True, decode_mode="apt")
    assert res["ok"] is False
    assert res["failed_step"] == "start_recording"
    assert [e[0] for e in events] == [
        "start_tracking", "start_gimbal", "start_recording",
        "stop_gimbal", "stop_tracking"]


def test_live_decode_failure_keeps_recording_but_reports_warning():
    events = []
    ctl = _controller(events, live_decode=False)
    res = ctl.start("NOAA 19", 137.1e6, follow_gimbal=False,
                    record=True, decode_mode="apt")
    assert res["ok"] is True
    assert res["warnings"]
    assert ctl.active is True


def test_stop_reverse_order_and_lrpt_offline_decode():
    events = []
    ctl = _controller(events)
    assert ctl.start("METEOR M2", 137.1e6, follow_gimbal=True,
                     record=True, decode_mode="lrpt")["ok"]
    events.clear()
    res = ctl.stop("pass_ended")
    assert res["ok"] is True
    assert res["recording_path"] == r"D:\recordings\pass.iq"
    names = [e[0] for e in events]
    assert names.index("stop_recording") < names.index("stop_gimbal")
    assert names.index("stop_gimbal") < names.index("stop_tracking")
    assert names.index("decode_iq") > names.index("stop_recording")
    assert ("decode_iq", r"D:\recordings\pass.iq") in events
    assert ctl.active is False


def test_manual_stop_does_not_auto_decode_lrpt():
    events = []
    ctl = _controller(events)
    assert ctl.start("METEOR M2", 137.1e6, record=True,
                     decode_mode="lrpt")["ok"]
    events.clear()
    ctl.stop("user_stop")
    assert not any(e[0] == "decode_iq" for e in events)


def test_tracking_stop_ends_reception_once():
    events = []
    ctl = _controller(events)
    assert ctl.start("NOAA 19", 137.1e6, record=True,
                     decode_mode="apt")["ok"]
    events.clear()
    ctl.on_tracking_stopped("pass_ended")
    assert ctl.active is False
    assert sum(e[0] == "stop_recording" for e in events) == 1
    assert sum(e[0] == "stop_tracking" for e in events) == 1


def test_duplicate_start_and_stop_are_idempotent():
    events = []
    ctl = _controller(events)
    assert ctl.start("NOAA 19", 137.1e6, record=True,
                     decode_mode="apt")["ok"]
    events.clear()
    second = ctl.start("NOAA 19", 137.1e6, record=True,
                       decode_mode="apt")
    assert second["ok"] is False
    assert second["code"] == "already_active"
    assert events == []
    assert ctl.stop("user_stop")["ok"]
    events.clear()
    assert ctl.stop("user_stop")["ok"] is False
    assert events == []
