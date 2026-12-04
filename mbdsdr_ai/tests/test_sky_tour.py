# SPDX-License-Identifier: MIT
"""P2-02 JSON 天空导览纯内核契约测试（不导入 Qt）。"""
from __future__ import annotations

import copy
import math

import pytest

from mbdsdr_ai.sky_tour import (
    MAX_TOUR_STEPS,
    SCHEMA,
    TourExecutionError,
    TourRunner,
    TourValidationError,
    parse_tour,
)


def _raw():
    return {
        "schema": SCHEMA,
        "title": "测试导览",
        "start_unix": 1767225600.0,
        "start_rate": 1.0,
        "view": {"az_deg": 10.0, "alt_deg": 20.0, "fov_deg": 120.0},
        "targets": {
            "iss": {"az_deg": 100.0, "alt_deg": 40.0, "fov_deg": 60.0},
        },
        "steps": [
            {"op": "select", "target": "iss"},
            {"op": "goto", "target": "iss", "duration_ms": 1000.0},
            {"op": "wait", "seconds": 2.0},
            {"op": "set_rate", "rate": 60.0},
            {"op": "wait", "seconds": 1.0},
            {"op": "label", "text": "加速等待"},
        ],
    }


def test_five_step_kinds_execute_deterministically():
    doc = parse_tour(_raw())
    runner = TourRunner(doc)
    assert doc.total_duration_s == pytest.approx(4.0)

    at_zero = runner.state_at(0.0)
    assert at_zero.selected == "iss"
    assert at_zero.completed_steps == (0,)
    assert at_zero.view["center_az"] == pytest.approx(10.0)

    mid = runner.state_at(0.5)
    assert mid.active_step == 1
    assert 10.0 < mid.view["center_az"] < 100.0
    # 中心指向走最短大圆（SLERP），中途高度可以高于两个端点——这是几何事实，
    # 不是 overshoot；这里只钉住「确实在飞行途中、且不越出天顶」。
    assert 20.0 < mid.view["center_alt"] <= 90.0

    after_goto = runner.state_at(1.0)
    assert after_goto.view["center_az"] == pytest.approx(100.0)
    assert after_goto.view["center_alt"] == pytest.approx(40.0)
    assert after_goto.view["fov_deg"] == pytest.approx(60.0)

    before_rate = runner.state_at(3.0)
    assert before_rate.rate == pytest.approx(60.0)
    assert before_rate.unix_s == pytest.approx(doc.start_unix + 3.0)

    final = runner.state_at(4.0)
    assert final.completed is True
    assert final.active_step is None
    assert final.label == "加速等待"
    assert final.unix_s == pytest.approx(doc.start_unix + 63.0)
    assert final.as_dict() == runner.state_at(4.0).as_dict()


def test_state_beyond_end_freezes_at_final_state():
    doc = parse_tour(_raw())
    runner = TourRunner(doc)
    end = runner.state_at(doc.total_duration_s).as_dict()
    later = runner.state_at(doc.total_duration_s + 1000.0).as_dict()
    assert later["elapsed_s"] == end["elapsed_s"]
    assert later["unix_s"] == end["unix_s"]
    assert later["view"] == end["view"]


def test_unknown_target_uses_injected_resolver_and_receives_time_rate():
    raw = _raw()
    raw["targets"] = {}
    doc = parse_tour(raw)
    calls = []

    def resolve(name, unix_s, rate):
        calls.append((name, unix_s, rate))
        return {"az_deg": 210.0, "alt_deg": 30.0, "fov_deg": 90.0}

    snap = TourRunner(doc, resolver=resolve).state_at(1.0)
    assert calls and calls[0][0] == "iss"
    assert calls[0][1] == pytest.approx(doc.start_unix)
    assert calls[0][2] == pytest.approx(1.0)
    assert snap.view["center_az"] == pytest.approx(210.0)
    assert snap.view["center_alt"] == pytest.approx(30.0)


def test_missing_target_and_bad_resolver_result_are_structured_errors():
    raw = _raw()
    raw["targets"] = {}
    doc = parse_tour(raw)
    with pytest.raises(TourExecutionError) as exc:
        TourRunner(doc).state_at(0.0)
    assert exc.value.code == "target_not_found"

    bad = parse_tour(raw)
    with pytest.raises(TourExecutionError) as exc:
        TourRunner(bad, resolver=lambda *_: {"az_deg": float("nan"),
                                             "alt_deg": 0.0}).state_at(0.0)
    assert exc.value.code == "target_resolution_failed"


def test_pause_resume_cancel_and_cancel_token():
    doc = parse_tour(_raw())
    runner = TourRunner(doc)
    runner.advance(0.5)
    runner.pause()
    paused = runner.state().as_dict()
    runner.advance(1.0)
    assert runner.state().as_dict() == paused
    runner.resume()
    runner.advance(0.5)
    assert runner.elapsed_s == pytest.approx(1.0)
    runner.cancel()
    cancelled = runner.state().as_dict()
    runner.advance(1.0)
    assert runner.state().as_dict() == cancelled
    assert runner.status == "cancelled"

    calls = {"n": 0}

    def token():
        calls["n"] += 1
        return calls["n"] >= 2

    other = TourRunner(doc, cancel_token=token)
    other.advance(1.0)
    assert other.status == "cancelled"
    assert other.elapsed_s == pytest.approx(0.1)


def test_seek_by_step_and_seconds():
    doc = parse_tour(_raw())
    runner = TourRunner(doc)
    snap = runner.seek_step(3)
    assert snap.elapsed_s == pytest.approx(3.0)
    assert snap.rate == pytest.approx(60.0)
    assert runner.elapsed_s == pytest.approx(3.0)
    assert runner.seek(0.5).active_step == 1
    with pytest.raises(TourExecutionError) as exc:
        runner.seek_step(99)
    assert exc.value.code == "step_out_of_range"


def test_empty_tour_is_completed_without_side_effects():
    raw = _raw()
    raw["steps"] = []
    doc = parse_tour(raw)
    snap = TourRunner(doc).state_at(0.0)
    assert snap.completed is True
    assert snap.unix_s == pytest.approx(doc.start_unix)
    assert snap.selected is None


@pytest.mark.parametrize("mutate,code", [
    (lambda r: r.update(schema="wrong"), "schema_mismatch"),
    (lambda r: r.pop("start_unix"), "missing_start_unix"),
    (lambda r: r.update(extra=1), "unknown_field"),
    (lambda r: r["steps"][0].update(extra=1), "unknown_field"),
    (lambda r: r["steps"][0].update(op="eval"), "unknown_op"),
    (lambda r: r["steps"][1].update(duration_ms=float("nan")), "non_finite"),
    (lambda r: r["steps"][2].update(seconds=0), "out_of_range"),
    (lambda r: r["steps"][3].update(rate=99999), "out_of_range"),
    (lambda r: r["targets"]["iss"].update(az_deg=361), "out_of_range"),
])
def test_strict_validation_rejects_bad_documents(mutate, code):
    raw = _raw()
    mutate(raw)
    with pytest.raises(TourValidationError) as exc:
        parse_tour(raw)
    assert exc.value.code == code


def test_step_limit_and_input_not_mutated():
    raw = _raw()
    raw["steps"] = [{"op": "label", "text": "x"}] * (MAX_TOUR_STEPS + 1)
    with pytest.raises(TourValidationError) as exc:
        parse_tour(raw)
    assert exc.value.code == "too_many_steps"

    raw = _raw()
    before = copy.deepcopy(raw)
    parse_tour(raw)
    assert raw == before


def test_negative_rate_rewinds_simulation_time():
    raw = _raw()
    raw["steps"] = [
        {"op": "set_rate", "rate": -60.0},
        {"op": "wait", "seconds": 1.0},
    ]
    doc = parse_tour(raw)
    snap = TourRunner(doc).state_at(1.0)
    assert snap.unix_s == pytest.approx(doc.start_unix - 60.0)
    assert math.isfinite(snap.unix_s)
