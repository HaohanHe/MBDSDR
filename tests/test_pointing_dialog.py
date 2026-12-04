# SPDX-License-Identifier: MIT
"""P1-10 桌面对话框：人工确认、参数收集与关闭前 Abort。"""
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

import pytest
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from desktop.pointing_dialog import PointingDialog  # noqa: E402
from mbdsdr_ai.pointing_session import (  # noqa: E402
    PointingRequest, PointingSession, PointingSnapshot, PointingStage,
)
from shortcuts import BY_ID  # noqa: E402


class FakeRunner:
    def __init__(self):
        self.alive = False
        self.commands = []
        self.requests = []

    def is_alive(self):
        return self.alive

    def start(self, request):
        self.requests.append(request)
        self.alive = True
        return True

    def approve_coarse(self):
        self.commands.append("coarse")

    def approve_fine(self):
        self.commands.append("fine")

    def abort(self):
        self.commands.append("abort")
        self.alive = False


def _session():
    return PointingSession(
        mount_capabilities=lambda: {"can_slew_radec": True},
        coarse_point=lambda az, el: {"dispatched": True},
        coarse_status=lambda: {"aligned": True, "pose_valid": True},
        fine_slew=lambda ra, dec: {"dispatched": True},
        fine_status=lambda: {"slewing": False},
        verify=lambda: None,
        abort=lambda: {"dispatched": True},
    )


def _dialog(runner=None, initial=None):
    calls = []

    def factory(request, **kwargs):
        calls.append((request, kwargs))
        return _session()

    dialog = PointingDialog(factory, initial_context=initial, runner=runner)
    dialog.frame_edit.setText("frame.png")
    return dialog, calls


def test_dialog_prefills_target_and_does_not_call_factory_before_start():
    dialog, calls = _dialog(initial={
        "target_name": "NOAA 19", "ra_hours": 12.0, "dec_deg": 10.0,
        "az_deg": 120.0, "el_deg": 30.0,
    })
    assert dialog.target_edit.text() == "NOAA 19"
    assert dialog.ra_spin.value() == 12.0
    assert dialog.az_spin.value() == 120.0
    assert calls == []
    assert not dialog.start_btn.isEnabled()
    assert dialog._preview_ok is False
    assert not dialog.coarse_btn.isEnabled()
    assert not dialog.fine_btn.isEnabled()
    dialog.close()


def _allow_start(dialog):
    dialog._preview_ok = True
    dialog.start_btn.setEnabled(True)


def test_start_collects_parameters_and_two_approvals_are_explicit():
    runner = FakeRunner()
    dialog, calls = _dialog(runner=runner)
    dialog.target_edit.setText("target")
    dialog.ra_spin.setValue(1.0)
    dialog.dec_spin.setValue(2.0)
    dialog.az_spin.setValue(3.0)
    dialog.el_spin.setValue(4.0)
    dialog.capture_edit.setText("2026-01-02T03:04:05Z")
    # 帧/时刻变化会使旧预览失效；模拟“全部参数确认后预览通过”必须在编辑之后。
    _allow_start(dialog)
    dialog.start()
    assert len(calls) == 1
    request, kwargs = calls[0]
    assert request.target_name == "target"
    assert kwargs["frame_path"] == "frame.png"
    assert kwargs["frame_source"] == "file"
    assert kwargs["camera_index"] == 0
    assert kwargs["captured_at"].isoformat() == "2026-01-02T03:04:05+00:00"
    assert runner.commands == []
    assert not dialog.start_btn.isEnabled()
    assert dialog.coarse_btn.isEnabled()

    dialog._apply_snapshot(PointingSnapshot(
        PointingStage.AWAIT_FINE_APPROVAL, "coarse done"))
    dialog._approve_fine()
    assert runner.commands == ["fine"]


def test_camera_source_disables_file_fields_and_skips_exif_time():
    runner = FakeRunner()
    dialog, calls = _dialog(runner=runner)
    dialog.frame_edit.clear()
    dialog.frame_source_combo.setCurrentIndex(1)
    dialog.camera_index_spin.setValue(3)
    assert not dialog.frame_edit.isEnabled()
    assert dialog.camera_index_spin.isEnabled()
    dialog.target_edit.setText("target")
    _allow_start(dialog)
    dialog.start()
    request, kwargs = calls[0]
    assert request.target_name == "target"
    assert kwargs["frame_source"] == "camera"
    assert kwargs["camera_index"] == 3
    assert kwargs["captured_at"] is None


def test_preview_success_requires_minimum_stars_and_change_invalidates():
    dialog, _ = _dialog()
    generation = dialog._preview_generation
    image = QImage(8, 8, QImage.Format_Grayscale8)
    image.fill(0)
    dialog._on_preview_finished(image, {
        "width": 8, "height": 8, "stars": 3, "detect_ok": True,
        "detect_error": "", "detect_reason": "",
        "captured_at": "2026-01-02T03:04:05+00:00", "time_source": "exif",
    }, generation)
    assert dialog._preview_ok is False  # 少于解算所需星点
    assert not dialog.start_btn.isEnabled()
    assert "星点不足" in dialog.preview_info.text()

    dialog._on_preview_finished(image, {
        "width": 8, "height": 8, "stars": 12, "detect_ok": True,
        "detect_error": "", "detect_reason": "",
        "captured_at": "2026-01-02T03:04:05+00:00", "time_source": "exif",
    }, generation)
    assert dialog._preview_ok is True
    assert dialog.start_btn.isEnabled()
    dialog.frame_edit.setText("other.png")
    assert dialog._preview_ok is False
    assert not dialog.start_btn.isEnabled()


def test_preview_failure_blocks_start():
    dialog, calls = _dialog()
    dialog._on_preview_failed("camera_read_failed", dialog._preview_generation)
    assert dialog._preview_ok is False
    assert not dialog.start_btn.isEnabled()
    assert "禁止开始机械指向" in dialog.preview_info.text()
    assert calls == []


def test_close_while_worker_alive_requests_abort_and_stays_open():
    runner = FakeRunner()
    runner.alive = True
    dialog, _ = _dialog(runner=runner)
    assert dialog.close() is False
    assert runner.commands == ["abort"]
    runner.alive = False
    assert dialog.close() is True


def test_capture_time_parser_refuses_bad_iso():
    with pytest.raises(ValueError):
        PointingDialog._parse_capture_time("not-a-time")
    assert PointingDialog._parse_capture_time("") is None


def _main_window_class():
    tree = ast.parse((_ROOT / "desktop" / "main_window.py").read_text(
        encoding="utf-8"))
    return next(node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == "MainWindow")


def test_main_window_has_real_pointing_entry_and_factory():
    cls = _main_window_class()
    methods = {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}
    assert {"_open_pointing_dialog", "_make_pointing_session"} <= set(methods)
    calls = {ast.unparse(call.func) for call in ast.walk(cls)
             if isinstance(call, ast.Call)}
    assert "PointingDialog" in calls
    assert "AlpacaMount" in calls
    assert "build_pointing_session" in calls
    assert "make_frame_provider" in calls
    qactions = {call.args[0].value for call in ast.walk(cls)
                if isinstance(call, ast.Call)
                and ast.unparse(call.func) == "QAction"
                and call.args and isinstance(call.args[0], ast.Constant)}
    assert "望远镜指向闭环..." in qactions
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "self._bind_shortcut"
        and len(node.args) == 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "pointing_action"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "tools.pointing"
        for node in ast.walk(cls))
    assert any(
        isinstance(node, ast.Call)
        and ast.unparse(node.func) == "pointing_action.triggered.connect"
        and node.args and ast.unparse(node.args[0]) == "self._open_pointing_dialog"
        for node in ast.walk(cls))
    assert BY_ID["tools.pointing"].label == "望远镜指向闭环..."
