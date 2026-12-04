# SPDX-License-Identifier: MIT
"""P2-02 天空导览只读 CLI 契约测试（直接调 main，不起子进程/Qt）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_CLI = _ROOT / "scripts" / "sky_tour.py"


def _cli():
    spec = importlib.util.spec_from_file_location("sky_tour_cli", _CLI)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _raw():
    return {
        "schema": "mbdsdr.sky-tour/1",
        "title": "CLI 导览",
        "start_unix": 1767225600.0,
        "targets": {"iss": {"az_deg": 100.0, "alt_deg": 40.0}},
        "steps": [
            {"op": "select", "target": "iss"},
            {"op": "goto", "target": "iss", "duration_ms": 1000.0},
            {"op": "wait", "seconds": 1.0},
            {"op": "set_rate", "rate": 60.0},
            {"op": "label", "text": "完成"},
        ],
    }


def _write(tmp_path, raw=None):
    path = tmp_path / "tour.sky-tour.json"
    path.write_text(json.dumps(raw or _raw(), ensure_ascii=False),
                    encoding="utf-8")
    return path


def test_default_lists_steps_and_validate_is_read_only(tmp_path, capsys):
    path = _write(tmp_path)
    before = path.read_bytes()
    assert _cli().main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "idx" in out and "select" in out and "goto" in out
    assert "steps=5" in out
    assert _cli().main([str(path), "--validate"]) == 0
    assert "OK schema=mbdsdr.sky-tour/1" in capsys.readouterr().out
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_json_at_and_step_locations(tmp_path, capsys):
    path = _write(tmp_path)
    assert _cli().main([str(path), "--at", "1", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["snapshot"]["view"]["center_az"] == pytest.approx(100.0)
    assert payload["snapshot"]["active_step"] == 2

    assert _cli().main([str(path), "--step", "3", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["snapshot"]["rate"] == pytest.approx(60.0)
    assert payload["snapshot"]["elapsed_s"] == pytest.approx(2.0)


def test_bad_json_and_bad_step_return_structured_error(tmp_path, capsys):
    path = tmp_path / "bad.json"
    path.write_text("{", encoding="utf-8")
    assert _cli().main([str(path), "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "json_invalid"

    path = _write(tmp_path)
    assert _cli().main([str(path), "--step", "99", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "step_out_of_range"


def test_unknown_op_and_conflicting_location_are_rejected(tmp_path, capsys):
    raw = _raw()
    raw["steps"][0]["op"] = "eval"
    path = _write(tmp_path, raw)
    assert _cli().main([str(path), "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "unknown_op"
    assert payload["step_index"] == 0

    path = _write(tmp_path, _raw())
    assert _cli().main([str(path), "--at", "1", "--step", "2"]) == 2
    assert "不能同时使用" in capsys.readouterr().out
