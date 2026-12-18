# SPDX-License-Identifier: MIT
"""M4 录音库对话框：列出 / 回放 / 移入回收站。

口径（与实现同一份）：
1. 删除 = 移入 ``_trash/``，不是物理删除；对话框必须自己说清楚。
2. 空目录/目录不存在给人话，不显示假条目；回放/删除按钮置灰。
3. 回放只发路径信号，由主窗口现有回放链执行（对话框不读 IQ）。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _make_recording(root, name, n=8):
    from mbdsdr_ai.recorder import IQRecorder

    rec = IQRecorder(str(root / name), sample_rate=1.0e6,
                     center_freq_hz=100.0e6, device="RTL-SDR")
    assert rec.open()
    rec.write(np.ones(n, dtype=np.complex64))
    assert rec.close()
    return str(root / (name + ".sigmf-data"))


def test_format_helpers_do_not_guess():
    from recording_library_dialog import (
        format_duration, format_size, state_text)

    assert state_text("ok") == "正常"
    assert state_text("missing") == "文件不存在"
    assert state_text("weird") == "weird"
    assert format_duration(None) == "—"
    assert format_duration(-1) == "—"
    assert format_duration(3.25) == "3.2 s"
    assert format_duration(0.004) == "4 ms"
    assert format_duration(90) == "1.5 min"
    assert format_duration(7200) == "2.0 h"
    assert format_size(None) == "—"
    assert format_size(512) == "512 B"
    assert format_size(2048) == "2.0 KB"


def test_dialog_lists_real_recording_and_enables_actions(qapp, tmp_path):
    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "one")
    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 0).text() == os.path.basename(data)
        assert dlg.table.item(0, 4).text() == "正常"
        assert dlg.replay_btn.isEnabled() is False  # 未选中
        dlg.table.selectRow(0)
        assert dlg.replay_btn.isEnabled() is True
        assert dlg.trash_btn.isEnabled() is True
        assert "回收站" in dlg.trash_btn.toolTip()
    finally:
        dlg.close()


def test_dialog_replay_emits_path_and_closes(qapp, tmp_path):
    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "two")
    dlg = RecordingLibraryDialog(str(tmp_path))
    got = []
    dlg.replay_requested.connect(got.append)
    try:
        dlg.table.selectRow(0)
        dlg._on_replay()
        assert got == [data]
        assert dlg.result() == dlg.DialogCode.Accepted
    finally:
        dlg.close()


def test_dialog_trash_moves_file_to_trash(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "three")
    dlg = RecordingLibraryDialog(str(tmp_path))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *a, **kw: QMessageBox.StandardButton.Yes)
    try:
        dlg.table.selectRow(0)
        dlg._on_trash()
        assert not os.path.exists(data)
        trash = tmp_path / "_trash"
        assert trash.is_dir()
        moved = [p for p in trash.rglob("*") if p.is_file()]
        assert any(p.name.startswith("three") for p in moved)
        # 刷新后列表为空，按钮回到禁用
        assert dlg.table.rowCount() == 0
        assert dlg.replay_btn.isEnabled() is False
        assert dlg.trash_btn.isEnabled() is False
    finally:
        dlg.close()


def test_dialog_empty_directory_explains_and_disables(qapp, tmp_path):
    from recording_library_dialog import RecordingLibraryDialog

    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        assert dlg.table.rowCount() == 0
        assert dlg.table.isVisibleTo(dlg) is False
        assert dlg.empty_label.isVisibleTo(dlg) is True
        assert "还没有可列出的录音" in dlg.empty_label.text()
        assert dlg.replay_btn.isEnabled() is False
        assert dlg.trash_btn.isEnabled() is False

        before = dlg.status.text()
        dlg.refresh_btn.click()
        assert dlg.status.text() != before
        assert dlg.status.text().startswith("已刷新：共 0 条")
        assert "已核对磁盘：无变化" in dlg.status.text()
    finally:
        dlg.close()


def test_dialog_refresh_failure_is_visible(qapp, tmp_path):
    """目录无效时点击刷新也给出本次操作结果，不静默重复旧状态。"""
    from recording_library_dialog import RecordingLibraryDialog

    dlg = RecordingLibraryDialog(str(tmp_path / "missing"))
    try:
        before = dlg.status.text()
        dlg.refresh_btn.click()
        assert dlg.status.text() != before
        assert dlg.status.text().startswith("刷新未完成：")
        assert "录音目录还不存在" in dlg.status.text()
    finally:
        dlg.close()


def test_dialog_missing_directory_is_honest(qapp, tmp_path):
    from recording_library_dialog import RecordingLibraryDialog

    missing = str(tmp_path / "nope")
    dlg = RecordingLibraryDialog(missing)
    try:
        assert "录音目录还不存在" in dlg.status.text()
        assert dlg.replay_btn.isEnabled() is False
        assert dlg.trash_btn.isEnabled() is False
    finally:
        dlg.close()


def test_dialog_can_restore_recording_from_trash(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "restore-ui")
    dlg = RecordingLibraryDialog(str(tmp_path))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *a, **kw: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **kw: None)
    try:
        dlg.table.selectRow(0)
        dlg._on_trash()
        assert not os.path.exists(data)
        assert dlg.table.rowCount() == 0

        dlg.show_trash_check.setChecked(True)
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 4).text() == "已移入回收站"
        dlg.table.selectRow(0)
        assert dlg.restore_btn.isEnabled() is True
        assert dlg.trash_btn.isEnabled() is False
        assert dlg.migrate_btn.isEnabled() is False
        dlg._on_restore()
        assert os.path.exists(data)
        assert dlg.table.rowCount() == 0  # 已不属于回收站
        assert "已恢复" in dlg.status.text()

        dlg.show_trash_check.setChecked(False)
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 4).text() == "正常"
    finally:
        dlg.close()


def test_dialog_migration_copies_without_touching_source(qapp, tmp_path,
                                                         monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "migrate-me")
    dlg = RecordingLibraryDialog(str(tmp_path))
    dst = tmp_path.parent / (tmp_path.name + "-copy")
    prompts = []
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory",
        lambda *a, **kw: str(dst))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *a, **kw: prompts.append(a[1:]) or
        QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **kw: None)
    tracked = [data, os.path.splitext(data)[0] + ".sigmf-meta",
               str(tmp_path / "library.json")]
    before = {path: open(path, "rb").read() for path in tracked}
    try:
        dlg.migrate_btn.click()
        copied = dst / os.path.basename(data)
        assert copied.is_file()
        assert open(copied, "rb").read() == before[data]
        assert (dst / "library.json").is_file()
        assert {path: open(path, "rb").read() for path in tracked} == before
        assert prompts and "副本预演" in prompts[0][0]
        assert "不移动" in prompts[0][1]
        assert "已导出 1 条" in dlg.status.text()
    finally:
        dlg.close()


def test_dialog_missing_file_row_cannot_replay(qapp, tmp_path):
    from recording_library_dialog import RecordingLibraryDialog

    data = _make_recording(tmp_path, "four")
    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        os.remove(data)
        os.remove(os.path.splitext(data)[0] + ".sigmf-meta")
        dlg.refresh()  # 核对磁盘 → 条目状态 missing
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 4).text() == "文件不存在"
        dlg.table.selectRow(0)
        assert dlg.replay_btn.isEnabled() is False
        assert "文件不存在" in dlg.replay_btn.toolTip()
        # 文件不在了仍可把索引标记为已回收
        assert dlg.trash_btn.isEnabled() is True
    finally:
        dlg.close()


def test_dialog_search_filters_rows_and_maps_selection_to_filtered_entry(
        qapp, tmp_path):
    """搜索只过滤可见行；选中行号映射到筛选后的条目，而非 _entries[0]。"""
    from recording_library_dialog import RecordingLibraryDialog

    _make_recording(tmp_path, "alpha-pass")
    _make_recording(tmp_path, "beta-pass")
    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        assert dlg.table.rowCount() == 2
        assert dlg.search_edit.accessibleName() == "搜索录音库"
        assert dlg.search_edit.isClearButtonEnabled() is True
        entries = list(dlg._entries)
        assert len(entries) == 2
        other, wanted = entries[0], entries[1]
        other_name = os.path.basename(dlg._entry_display_path(other))
        wanted_name = os.path.basename(dlg._entry_display_path(wanted))

        # 大小写不敏感；命中第二个条目，但筛选后它显示在第 0 行
        dlg.search_edit.setText(wanted_name.upper())
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 0).text() == wanted_name
        assert other_name not in dlg.table.item(0, 0).text()
        assert len(dlg._entries) == 2  # 完整列表不变
        assert dlg.status.text().startswith("共 2 条")
        assert "筛选显示 1 / 2 条" in dlg.status.text()
        dlg.table.selectRow(0)
        selected = dlg._selected_entry()
        assert selected is wanted
        assert selected is not other
        assert selected is dlg._row_entries[0]
        assert dlg.replay_btn.isEnabled() is True
        assert dlg.trash_btn.isEnabled() is True

        # 改变筛选范围仍记住原来选中的条目（行号变化但条目不变）
        dlg.search_edit.setText("pass")
        assert dlg.table.rowCount() == 2
        assert dlg._selected_entry() is wanted
        dlg.search_edit.setText(wanted_name)
        assert dlg.table.rowCount() == 1
        assert dlg._selected_entry() is wanted
    finally:
        dlg.close()


def test_dialog_search_no_match_shows_distinct_empty_copy_and_clears(
        qapp, tmp_path):
    """无匹配时隐藏表格并给人话空态；清空搜索恢复全部行与状态。"""
    from recording_library_dialog import RecordingLibraryDialog

    _make_recording(tmp_path, "one")
    _make_recording(tmp_path, "two")
    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        dlg.search_edit.setText("完全不存在的关键词")
        assert dlg.table.rowCount() == 0
        assert dlg.table.isVisibleTo(dlg) is False
        assert dlg.empty_label.isVisibleTo(dlg) is True
        assert "没有匹配「完全不存在的关键词」的录音" in dlg.empty_label.text()
        assert "清空搜索框" in dlg.empty_label.text()
        assert "还没有可列出的录音" not in dlg.empty_label.text()
        assert dlg.status.text().startswith("共 2 条")
        assert "筛选显示 0 / 2 条" in dlg.status.text()
        assert dlg.migrate_btn.isEnabled() is False
        assert dlg.replay_btn.isEnabled() is False
        assert dlg.trash_btn.isEnabled() is False

        dlg.search_edit.clear()
        assert dlg.table.rowCount() == 2
        assert dlg.table.isVisibleTo(dlg) is True
        assert dlg.empty_label.isVisibleTo(dlg) is False
        assert dlg.status.text().startswith("共 2 条")
        assert "筛选显示" not in dlg.status.text()
        assert dlg.migrate_btn.isEnabled() is True
    finally:
        dlg.close()

    # 目录本身没有录音时，搜索也不复用「没有匹配」文案
    empty_root = tmp_path / "empty-sub"
    empty_root.mkdir()
    empty_dlg = RecordingLibraryDialog(str(empty_root))
    try:
        empty_dlg.search_edit.setText("abc")
        assert empty_dlg.table.rowCount() == 0
        assert empty_dlg.table.isVisibleTo(empty_dlg) is False
        assert "还没有可列出的录音" in empty_dlg.empty_label.text()
        assert "没有匹配" not in empty_dlg.empty_label.text()
        assert "筛选显示" not in empty_dlg.status.text()
    finally:
        empty_dlg.close()


def test_dialog_search_matches_notes_and_survives_refresh(qapp, tmp_path):
    """备注可被搜索；刷新后筛选保持生效（状态前缀仍是「已刷新：共 N 条」）。"""
    from mbdsdr_ai.recording_library import RecordingLibrary

    from recording_library_dialog import RecordingLibraryDialog

    _make_recording(tmp_path, "plain-one")
    _make_recording(tmp_path, "plain-two")
    dlg = RecordingLibraryDialog(str(tmp_path))
    try:
        assert dlg.table.rowCount() == 2
        lib = RecordingLibrary(str(tmp_path))
        target = dlg._entries[1]
        updated = lib.update_entry(target["entry_id"], notes="夜间校园测试")
        assert updated.ok
        dlg.refresh()
        assert dlg.table.rowCount() == 2
        assert any(dlg.table.item(r, 5).text() == "夜间校园测试"
                   for r in range(2))

        dlg.search_edit.setText("校园")
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 5).text() == "夜间校园测试"
        assert dlg._selected_entry() is None

        dlg.refresh(announce=True)
        assert dlg.search_edit.text() == "校园"  # 刷新不清空搜索框
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 5).text() == "夜间校园测试"
        assert dlg.status.text().startswith("已刷新：共 2 条")
        assert "筛选显示 1 / 2 条" in dlg.status.text()

        dlg.search_edit.clear()
        assert dlg.table.rowCount() == 2
        assert "筛选显示" not in dlg.status.text()
    finally:
        dlg.close()


def test_dialog_migrate_scope_follows_search_filter(qapp, tmp_path,
                                                    monkeypatch):
    """空搜索未选中仍迁移全部（旧行为）；筛选生效时只迁移可见条目。"""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from recording_library_dialog import RecordingLibraryDialog

    _make_recording(tmp_path, "keep-me")
    _make_recording(tmp_path, "skip-me")
    dlg = RecordingLibraryDialog(str(tmp_path))
    all_dst = tmp_path.parent / (tmp_path.name + "-all-copy")
    filtered_dst = tmp_path.parent / (tmp_path.name + "-filtered-copy")
    dests = iter([all_dst, filtered_dst])
    prompts = []
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *a, **kw: str(next(dests)))
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *a, **kw: prompts.append(a[1:]) or
        QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: None)
    try:
        # 空搜索、未选中：迁移全部
        dlg.migrate_btn.click()
        assert "全部可列出录音" in prompts[0][1]
        assert (all_dst / "keep-me.sigmf-data").is_file()
        assert (all_dst / "skip-me.sigmf-data").is_file()

        # 搜索生效、未选中：只迁移筛选出的条目
        dlg.search_edit.setText("keep-me")
        assert dlg.table.rowCount() == 1
        assert dlg._selected_entry() is None
        assert dlg.migrate_btn.isEnabled() is True
        dlg.migrate_btn.click()
        assert "筛选出" in prompts[1][1]
        assert (filtered_dst / "keep-me.sigmf-data").is_file()
        assert not (filtered_dst / "skip-me.sigmf-data").exists()
        assert "已导出 1 条" in dlg.status.text()
        assert "筛选显示 1 / 2 条" in dlg.status.text()
    finally:
        dlg.close()
