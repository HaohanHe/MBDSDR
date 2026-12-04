# SPDX-License-Identifier: MIT
"""P1-08 桌面观测档案导出入口的静态接线契约。"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _main_window_class():
    tree = ast.parse((ROOT / "desktop" / "main_window.py").read_text(
        encoding="utf-8"))
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == "MainWindow")


def _methods(cls):
    return {node.name: node for node in cls.body
            if isinstance(node, ast.FunctionDef)}


def _calls(node):
    return {ast.unparse(call.func) for call in ast.walk(node)
            if isinstance(call, ast.Call)}


def _qaction_texts(cls):
    return {call.args[0].value for call in ast.walk(cls)
            if isinstance(call, ast.Call)
            and ast.unparse(call.func) == "QAction"
            and call.args and isinstance(call.args[0], ast.Constant)}


def test_main_window_has_observation_export_entry_and_atomic_writers():
    cls = _main_window_class()
    methods = _methods(cls)
    method = methods["_export_observation_archive_dialog"]
    calls = _calls(method)
    assert "load_record" in calls
    assert "record.validate_for_export" in calls
    assert "record.write_csv" in calls and "record.write_json" in calls
    assert "QFileDialog.getSaveFileName" in calls
    assert "record.evidence" in {
        ast.unparse(node.value) for node in ast.walk(method)
        if isinstance(node, ast.FormattedValue)}
    assert "导出观测档案..." in _qaction_texts(cls)
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "self._bind_shortcut"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "export_observation_action"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "file.export_observation"
        for node in ast.walk(cls))
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "export_observation_action.triggered.connect"
        and node.args and ast.unparse(node.args[0]) == "self._export_observation_archive_dialog"
        for node in ast.walk(cls))


def test_shortcut_registry_includes_export():
    import sys
    sys.path.insert(0, str(ROOT / "desktop"))
    from shortcuts import BY_ID
    assert BY_ID["file.export_observation"].label == "导出观测档案..."
