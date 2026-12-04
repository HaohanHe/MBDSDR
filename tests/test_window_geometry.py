# SPDX-License-Identifier: MIT
"""P2-04：跨屏/跨 DPI 窗口几何恢复的确定性回归。"""
from __future__ import annotations

import ast
from pathlib import Path

from desktop.window_geometry import (
    make_window_state, reconcile_window_geometry, restore_window_geometry,
)

_ROOT = Path(__file__).resolve().parents[1]

_PRIMARY = {"name": "primary", "x": 0, "y": 0, "width": 1920, "height": 1080,
            "dpr": 1.0}
_SECONDARY = {"name": "secondary", "x": 1920, "y": 120, "width": 2560,
              "height": 1440, "dpr": 1.5}


def test_same_secondary_screen_keeps_relative_position():
    saved = make_window_state(2300, 260, 1200, 800, screen=_SECONDARY)
    got = restore_window_geometry(saved, [_PRIMARY, _SECONDARY],
                                  fallback_screen="primary")
    assert got.screen_name == "secondary"
    assert (got.x, got.y, got.width, got.height) == (2300, 260, 1200, 800)
    assert got.migrated is False


def test_dpi_change_scales_size_and_relative_offset():
    saved = make_window_state(2300, 260, 1200, 800, screen=_SECONDARY)
    saved["dpr"] = 1.0
    current = dict(_SECONDARY, dpr=2.0, height=1800)
    got = restore_window_geometry(saved, [_PRIMARY, current],
                                  fallback_screen="primary")
    assert got.dpr_scale == 2.0
    assert (got.width, got.height) == (2400, 1600)
    assert (got.x, got.y) == (2080, 320)


def test_removed_secondary_screen_falls_back_to_primary_center():
    saved = make_window_state(2300, 260, 1200, 800, screen=_SECONDARY)
    got = restore_window_geometry(saved, [_PRIMARY], fallback_screen="primary")
    assert got.screen_name == "primary"
    assert got.migrated is True
    assert got.reason == "offscreen_fallback"
    # 副屏 DPR=1.5 -> 主屏 1.0：窗口 1200×800 按 2/3 缩为 800×533，
    # 在 1920×1080 可用区居中即 (560, 273)。
    assert (got.width, got.height) == (800, 533)
    assert (got.x, got.y) == (560, 273)


def test_legacy_state_without_screen_name_uses_intersection():
    got = restore_window_geometry(
        {"x": 2300, "y": 260, "width": 1200, "height": 800},
        [_PRIMARY, _SECONDARY], fallback_screen="primary")
    assert got.screen_name == "secondary"
    assert got.migrated is True
    assert got.reason == "intersection_migration"


def test_window_larger_than_screen_is_fully_visible_without_large_minimum():
    got = restore_window_geometry(
        {"x": -5000, "y": -5000, "width": 4000, "height": 3000},
        [{"name": "small", "x": 0, "y": 0, "width": 640, "height": 480,
          "dpr": 1.0}], fallback_screen="small")
    assert got.width <= 614 and got.height <= 441
    assert 0 <= got.x <= 640 - got.width
    assert 0 <= got.y <= 480 - got.height


def test_corrupt_dpr_and_nonfinite_size_do_not_create_huge_window():
    got = restore_window_geometry(
        {"x": 10, "y": 10, "width": float("nan"), "height": float("inf"),
         "dpr": -3.0, "screen": "primary"},
        [_PRIMARY], fallback_screen="primary")
    assert (got.width, got.height) == (1400, 900)
    assert got.dpr_scale == 1.0


def test_reconcile_moves_window_after_its_screen_is_removed():
    got = reconcile_window_geometry(
        5000, 300, 1200, 800, raw_screens=[_PRIMARY],
        current_screen="secondary")
    assert got.screen_name == "primary"
    assert 0 <= got.x <= 1920 - got.width
    assert 0 <= got.y <= 1080 - got.height


def test_legacy_state_without_dpr_keeps_logical_size():
    got = restore_window_geometry(
        {"x": 2300, "y": 260, "width": 1200, "height": 800,
         "screen": "secondary"},
        [_PRIMARY, _SECONDARY], fallback_screen="primary")
    assert got.dpr_scale == 1.0
    assert (got.width, got.height) == (1200, 800)


def test_reconcile_uses_previous_dpr_for_runtime_scale_change():
    current = dict(_SECONDARY, dpr=2.0, height=1800)
    got = reconcile_window_geometry(
        2300, 260, 1200, 800, raw_screens=[_PRIMARY, current],
        current_screen="secondary", saved_dpr=1.0)
    assert got.dpr_scale == 2.0
    assert (got.x, got.y, got.width, got.height) == (2080, 320, 2400, 1600)


def test_main_window_does_not_reference_removed_qt_screen_events():
    source = (_ROOT / "desktop" / "main_window.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    removed = {"ScreenAdded", "ScreenRemoved", "ScreenGeometryChange"}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr in removed
                and isinstance(node.value, ast.Name) and node.value.id == "QEvent"):
            raise AssertionError(f"仍访问已移除的 QEvent.{node.attr}（行 {node.lineno}）")
    from PySide6.QtCore import QEvent
    assert not hasattr(QEvent, "ScreenAdded")
    assert not hasattr(QEvent, "ScreenRemoved")


def _main_window_ast():
    return ast.parse((_ROOT / "desktop" / "main_window.py").read_text(
        encoding="utf-8"))


def _main_window_class():
    tree = _main_window_ast()
    return next(n for n in tree.body
                if isinstance(n, ast.ClassDef) and n.name == "MainWindow")


def _floating_panel_ast():
    return ast.parse((_ROOT / "desktop" / "floating_panel.py").read_text(
        encoding="utf-8"))


def test_main_window_uses_geometry_kernel_and_restores_window_states():
    imports = {alias.name for node in ast.walk(_main_window_ast())
               if isinstance(node, ast.ImportFrom)
               and node.module == "desktop.window_geometry"
               for alias in node.names}
    assert {"restore_window_geometry", "reconcile_window_geometry"} <= imports
    cls = _main_window_class()
    methods = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
    assert "_reconcile_window_to_screen" in methods
    calls = {ast.unparse(call.func) for call in ast.walk(cls)
             if isinstance(call, ast.Call)}
    assert {"self.showMaximized", "self.showFullScreen",
            "gui_app.screenAdded.connect", "gui_app.screenRemoved.connect"} <= calls
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) in {
            "gui_app.screenAdded.connect", "gui_app.screenRemoved.connect"}
        and node.args
        and ast.unparse(node.args[0]) == "self._schedule_window_screen_reconcile"
        for node in ast.walk(cls))
    assert any(
        isinstance(node, ast.Attribute)
        and ast.unparse(node) == "QEvent.DevicePixelRatioChange"
        for node in ast.walk(cls))
    assert any(
        isinstance(node, ast.Dict)
        and any(isinstance(key, ast.Constant) and key.value == "fullscreen"
                and isinstance(value, ast.Call)
                and ast.unparse(value.func) == "self.isFullScreen"
                for key, value in zip(node.keys, node.values))
        for node in ast.walk(cls))

    floating_tree = _floating_panel_ast()
    floating_imports = {alias.name for node in ast.walk(floating_tree)
                        if isinstance(node, ast.ImportFrom)
                        and node.module == "desktop.window_geometry"
                        for alias in node.names}
    assert {"restore_window_geometry", "reconcile_window_geometry"} <= floating_imports
    assert any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name == "fit_to_screen"
               for node in ast.walk(floating_tree))
    floating_calls = {ast.unparse(call.func) for call in ast.walk(floating_tree)
                      if isinstance(call, ast.Call)}
    assert {"restore_window_geometry", "reconcile_window_geometry"} <= floating_calls
    assert any(isinstance(node, ast.Constant) and isinstance(node.value, str)
               and "/window_state" in node.value
               for node in ast.walk(floating_tree))
