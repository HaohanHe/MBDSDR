# SPDX-License-Identifier: MIT
"""P1-08 桌面观测档案导出入口的静态接线契约。"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_main_window_has_observation_export_entry_and_atomic_writers():
    source = (ROOT / "desktop" / "main_window.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
    assert "_export_observation_archive_dialog" in methods
    method = ast.get_source_segment(source, methods["_export_observation_archive_dialog"])
    assert "load_record" in method
    assert "validate_for_export" in method
    assert "write_csv" in method and "write_json" in method
    assert "record.evidence" in method
    assert "QFileDialog.getSaveFileName" in method
    assert 'QAction("导出观测档案...", self)' in source
    assert 'self._bind_shortcut(export_observation_action, "file.export_observation")' in source
    assert "export_observation_action.triggered.connect" in source


def test_shortcut_registry_and_generated_table_include_export():
    import sys
    sys.path.insert(0, str(ROOT / "desktop"))
    from shortcuts import BY_ID
    assert BY_ID["file.export_observation"].label == "导出观测档案..."
    table = (ROOT / "docs" / "shortcuts.md").read_text(encoding="utf-8")
    assert "`file.export_observation`" in table
