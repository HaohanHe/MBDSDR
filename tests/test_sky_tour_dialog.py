# SPDX-License-Identifier: MIT
"""P2-02 桌面导览播放器：确定性播放控制与主窗接线。"""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "desktop"))

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from desktop.sky_tour_dialog import SkyTourDialog  # noqa: E402
from mbdsdr_ai.sky_tour import parse_tour  # noqa: E402
from shortcuts import BY_ID  # noqa: E402


def _document():
    return parse_tour({
        "schema": "mbdsdr.sky-tour/1",
        "title": "测试导览",
        "start_unix": 1767225600.0,
        "targets": {"iss": {"az_deg": 100.0, "alt_deg": 40.0}},
        "steps": [
            {"op": "select", "target": "iss"},
            {"op": "goto", "target": "iss", "duration_ms": 1000.0},
            {"op": "wait", "seconds": 1.0},
            {"op": "set_rate", "rate": 60.0},
            {"op": "label", "text": "完成"},
        ],
    })


def test_dialog_play_pause_step_and_stop_are_deterministic():
    clock = {"now": 10.0}
    snapshots = []
    closed = []
    dialog = SkyTourDialog(
        _document(), on_snapshot=lambda s: snapshots.append(s),
        clock=lambda: clock["now"])
    dialog.closed.connect(lambda: closed.append(True))
    try:
        assert snapshots[-1].elapsed_s == 0.0
        dialog.play()
        clock["now"] += 1.0
        dialog._on_tick()
        assert snapshots[-1].elapsed_s == 1.0
        assert snapshots[-1].view["center_az"] == 100.0

        dialog.pause()
        clock["now"] += 1.0
        dialog._on_tick()
        assert snapshots[-1].elapsed_s == 1.0

        dialog.steps.setCurrentRow(3)
        dialog._on_step_clicked(dialog.steps.currentItem())
        assert snapshots[-1].elapsed_s == 2.0
        assert snapshots[-1].rate == 60.0

        dialog.stop()
        assert snapshots[-1].elapsed_s == 0.0
        assert snapshots[-1].rate == 1.0
        dialog.close()
        assert closed == [True]
    finally:
        dialog.close()


def _main_window_class():
    tree = ast.parse((_ROOT / "desktop" / "main_window.py").read_text(
        encoding="utf-8"))
    return next(n for n in tree.body
                if isinstance(n, ast.ClassDef) and n.name == "MainWindow")


def test_main_window_has_real_tour_entry_and_snapshot_application():
    cls = _main_window_class()
    methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
    assert {"_open_sky_tour_dialog", "_apply_sky_tour_snapshot",
            "_restore_sky_tour_time"} <= set(methods)
    calls = {ast.unparse(call.func) for call in ast.walk(cls)
             if isinstance(call, ast.Call)}
    assert "QFileDialog.getOpenFileName" in calls
    assert "SkyTourDialog" in calls
    assert "engine.set_unix" in calls
    qactions = {call.args[0].value for call in ast.walk(cls)
                if isinstance(call, ast.Call)
                and ast.unparse(call.func) == "QAction"
                and call.args and isinstance(call.args[0], ast.Constant)}
    assert "JSON 天空导览..." in qactions
    assert BY_ID["tools.sky_tour"].label == "JSON 天空导览..."
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "self._bind_shortcut"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "tour_action"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "tools.sky_tour"
        for node in ast.walk(cls))
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "tour_action.triggered.connect"
        and node.args and ast.unparse(node.args[0]) == "self._open_sky_tour_dialog"
        for node in ast.walk(cls))
