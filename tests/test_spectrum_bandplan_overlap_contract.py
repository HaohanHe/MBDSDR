# SPDX-License-Identifier: MIT
"""P1-03 频段重叠提示的纯函数与 UI 接线契约（不导入 Qt）。"""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import Dict, List, Tuple

_ROOT = Path(__file__).resolve().parents[1]
_SOURCE = _ROOT / "desktop" / "spectrum_widget.py"
_BANDPLAN = _ROOT / "desktop" / "bandplan.json"
_HELPERS = ("_band_matches", "_band_entry_tip_text", "_band_overlap_tip_text")


def _tree() -> ast.Module:
    return ast.parse(_SOURCE.read_text(encoding="utf-8"), filename=str(_SOURCE))


def _helpers() -> dict:
    tree = _tree()
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in _HELPERS]
    assert {n.name for n in nodes} == set(_HELPERS)
    namespace = {
        "math": math,
        "Dict": Dict,
        "List": List,
        "Tuple": Tuple,
        "format_frequency_range_hz": lambda start, stop: f"{start}-{stop}",
    }
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, str(_SOURCE), "exec"), namespace)
    return namespace


def _method(tree: ast.Module, name: str) -> ast.FunctionDef:
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == name)
    return fn


def _calls(fn: ast.FunctionDef) -> set[str]:
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                out.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                out.add(node.func.attr)
    return out


def test_real_bandplan_overlap_order_and_text():
    ns = _helpers()
    bands = json.loads(_BANDPLAN.read_text(encoding="utf-8"))["bands"]
    matches = ns["_band_matches"](bands, 145.9e6)
    assert [b["label"] for _i, b in matches[:2]] == \
        ["业余卫星上行", "2m 业余"]
    text = ns["_band_overlap_tip_text"](bands, 145.9e6)
    assert text.index("业余卫星上行") < text.index("2m 业余")


def test_three_item_cap_and_exact_plus_n():
    ns = _helpers()
    bands = [
        {"label": "W", "start_hz": 100, "stop_hz": 500},
        {"label": "N", "start_hz": 200, "stop_hz": 300},
        {"label": "M", "start_hz": 150, "stop_hz": 350},
        {"label": "X", "start_hz": 180, "stop_hz": 320},
        {"label": "Y", "start_hz": 190, "stop_hz": 310},
    ]
    lines = ns["_band_overlap_tip_text"](bands, 250).splitlines()
    assert [line.split(" · ")[0] for line in lines[:3]] == ["N", "Y", "X"]
    assert lines[3] == "+2"


def test_hover_and_click_paths_use_aggregate_formatter():
    tree = _tree()
    hover = _method(tree, "mouseMoveEvent")
    release = _method(tree, "mouseReleaseEvent")
    assert "_band_overlap_tip_text" in _calls(hover)
    assert "_band_overlap_tip_text" in _calls(release)
    assert "_band_tip_text" not in _calls(hover)
    assert "_band_tip_text" not in _calls(release)


def test_narrowest_selection_reuses_pure_overlap_selector():
    tree = _tree()
    assert "_band_matches" in _calls(_method(tree, "_band_at"))
    state = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.ClassDef) and n.name == "_PlotState")
    assigned = {t.id if isinstance(t, ast.Name) else t.attr
                for n in ast.walk(state)
                if isinstance(n, (ast.Assign, ast.AnnAssign))
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                if isinstance(t, (ast.Name, ast.Attribute))}
    assert "bandplan_hover_matches" in assigned
