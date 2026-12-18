# SPDX-License-Identifier: MIT
"""录音库对话框（M4）：列出 / 回放 / 移入回收站。

## 为什么需要它

在此之前桌面只有「录音」与「回放」两颗按钮：回放要用户在文件框里自己找
路径，录过什么、哪段是中止的半成品、文件还在不在，全靠记忆。
``mbdsdr_ai/recording_library.py`` 早就把索引/核对/回收站写好了，但
desktop 里零引用（``PRD-现状对照.md`` §2 第 19 行）。

## 诚实边界

* **删除 = 移入 ``_trash/``**，不是物理删除；对话框明确写出这一点。
* 回收站可单独查看并显式恢复；原路径已有文件时拒绝覆盖，恢复后按磁盘
  事实重新标注完整/损坏状态。
* **迁移 = 复制到副本库**，先展示源/目标、数量与容量预演；源文件和源索引
  不移动、不删除、不覆盖，目标与源库互相包含时拒绝执行。
* 文件已不存在的条目照样列出并标「文件不存在」，回放按钮置灰并说明原因。
* 空目录/目录不存在时给出人话，不显示伪造的示例条目。
* 首次打开若还没有 ``library.json``，会调用 ``reconcile(apply=True)``
  把磁盘上的录音纳入索引——只写索引与留痕，**不移动/不删除任何录音文件**。
* 回放只把路径交给主窗口的现有回放链（``_replay_selected_path``），
  本对话框不读 IQ、不造数据。
"""
from __future__ import annotations

import logging
import os
import sys

logger = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QTime, QUrl, Signal  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

_STATE_ZH = {
    "ok": "正常",
    "incomplete": "未完成",
    "truncated": "被截断",
    "corrupt": "疑似损坏",
    "missing": "文件不存在",
    "duplicate": "重复条目",
    "trashed": "已移入回收站",
}

#: 这些状态仍可回放（文件在，只是可能不完整）；missing/duplicate 不在此列。
_REPLAYABLE = ("ok", "incomplete", "truncated")


def state_text(state: str) -> str:
    return _STATE_ZH.get(str(state or ""), str(state or "未知"))


def format_duration(seconds) -> str:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "—"
    if value < 0 or value != value or value == float("inf"):
        return "—"
    if value >= 3600:
        return f"{value / 3600:.1f} h"
    if value >= 60:
        return f"{value / 60:.1f} min"
    if value < 1:
        # 短录音按 ms 报，避免 0.004 s 被四舍五入成「0.0 s」看起来像空文件
        return f"{value * 1000:.0f} ms"
    return f"{value:.1f} s"


def format_size(size_bytes) -> str:
    try:
        value = int(size_bytes)
    except (TypeError, ValueError):
        return "—"
    if value < 0:
        return "—"
    for unit, scale in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if value >= scale:
            return f"{value / scale:.1f} {unit}"
    return f"{value} B"


def _start_time_text(entry: dict) -> str:
    raw = str(entry.get("start_time") or "").strip()
    if not raw:
        return "—"
    return raw.replace("T", " ")[:19]


class RecordingLibraryDialog(QDialog):
    """录音库列表窗口；回放请求只发信号，由主窗口执行。"""

    replay_requested = Signal(str)

    def __init__(self, root: str, parent=None):
        super().__init__(parent)
        self._root = str(root)
        self._entries: list[dict] = []
        #: 当前表格里显示的行对应的条目（搜索为空时与 ``_entries`` 相同）。
        self._row_entries: list[dict] = []
        self._filter_query = ""
        self._show_trashed = False
        self._refresh_stamp = ""
        self.setWindowTitle("录音库")
        self.resize(940, 540)
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        self.path_label = QLabel(self._root)
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet("color:#5B7B8C;font-size:11px;")
        outer.addWidget(self.path_label)

        self.show_trash_check = QCheckBox("显示回收站（可恢复）")
        self.show_trash_check.setToolTip(
            "在列表中显示已移入回收站的条目；恢复前会再次确认且不覆盖原路径")
        self.show_trash_check.toggled.connect(self._on_show_trash_toggled)
        outer.addWidget(self.show_trash_check)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索文件名 / 时间 / 备注 / 状态…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("搜索录音库")
        self.search_edit.setToolTip(
            "按文件名、开始时间、时长、大小、状态、位置或备注筛选当前列表；"
            "只影响列表里显示的行，不改动磁盘上的录音或索引，"
            "清空搜索框即可返回全部")
        self.search_edit.textChanged.connect(self._on_search_changed)
        outer.addWidget(self.search_edit)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["文件", "开始时间", "时长", "大小", "状态", "位置"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._sync_actions)
        outer.addWidget(self.table, 1)

        self.empty_label = QLabel(
            "这个目录里还没有可列出的录音。\n"
            "在主窗口录一段后会出现在这里；已移入回收站的条目不显示。")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setStyleSheet("color:#8A8A8A;")
        outer.addWidget(self.empty_label)

        row = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新 / 核对磁盘")
        self.refresh_btn.setToolTip(
            "重新读取索引并与磁盘核对：新文件纳入、丢文件标出；"
            "只写索引与留痕，不移动/不删除录音")
        self.refresh_btn.clicked.connect(self._on_refresh)
        row.addWidget(self.refresh_btn)

        self.migrate_btn = QPushButton("迁移 / 导出副本…")
        self.migrate_btn.setEnabled(False)
        self.migrate_btn.setToolTip(
            "先显示副本预演，再把选中录音（未选时：无搜索筛选则全部，"
            "有搜索筛选则只含当前筛选出的录音）复制到新目录；"
            "源文件与源索引不移动、不删除、不覆盖")
        self.migrate_btn.clicked.connect(self._on_migrate)
        row.addWidget(self.migrate_btn)

        self.replay_btn = QPushButton("回放到主窗口")
        self.replay_btn.setEnabled(False)
        self.replay_btn.clicked.connect(self._on_replay)
        row.addWidget(self.replay_btn)

        self.trash_btn = QPushButton("移入回收站")
        self.trash_btn.setEnabled(False)
        self.trash_btn.clicked.connect(self._on_trash)
        row.addWidget(self.trash_btn)

        self.restore_btn = QPushButton("恢复选中项")
        self.restore_btn.setEnabled(False)
        self.restore_btn.setToolTip(
            "把选中的回收站录音移回原路径；先确认，遇到已有文件拒绝覆盖")
        self.restore_btn.clicked.connect(self._on_restore)
        row.addWidget(self.restore_btn)

        self.open_btn = QPushButton("打开目录")
        self.open_btn.clicked.connect(self._on_open_dir)
        row.addWidget(self.open_btn)

        row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        outer.addLayout(row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

    # ------------------------------------------------------------------
    def set_root(self, root: str) -> None:
        root = str(root or "")
        if root == self._root:
            return
        self._root = root
        self.path_label.setText(root)
        self.refresh()

    def _on_show_trash_toggled(self, checked: bool) -> None:
        self._show_trashed = bool(checked)
        self.refresh(announce=True)

    def _library(self):
        from mbdsdr_ai.recording_library import RecordingLibrary
        return RecordingLibrary(self._root)

    def _with_refresh_stamp(self, text: str) -> str:
        return (f"{text} · 最近核对 {self._refresh_stamp}"
                if self._refresh_stamp else text)

    def _with_filter_suffix(self, text: str) -> str:
        """搜索生效时在状态后追加「筛选显示 X / Y 条」，不改原有前缀。"""
        if not self._filter_query or not self._entries:
            return text
        return (f"{text} · 筛选显示 {len(self._row_entries)} / "
                f"{len(self._entries)} 条")

    def _set_error(self, text: str, *, announce: bool = False) -> None:
        self._entries = []
        self._row_entries = []
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.empty_label.setText(text)
        self.empty_label.setVisible(True)
        if announce:
            self.status.setText(self._with_filter_suffix(
                f"刷新未完成：{self._refresh_stamp} {text}"))
        else:
            self.status.setText(
                self._with_filter_suffix(self._with_refresh_stamp(text)))
        self.replay_btn.setEnabled(False)
        self.trash_btn.setEnabled(False)
        self.restore_btn.setEnabled(False)
        self.migrate_btn.setEnabled(False)
        self.replay_btn.setToolTip("当前没有可回放的录音；请先选择一条已有录音")
        self.trash_btn.setToolTip("当前没有可操作的录音；请先选择一条已有录音")

    def _on_refresh(self) -> None:
        self.refresh(announce=True)

    def refresh(self, *, announce: bool = False) -> None:
        """重新加载索引并按磁盘核对（首次打开时自动建立索引）。"""
        self.path_label.setText(self._root)
        self._refresh_stamp = QTime.currentTime().toString("HH:mm:ss.zzz")
        self.status.setText("正在核对录音库…")
        if not self._root or not os.path.isdir(self._root):
            self._set_error(
                f"录音目录还不存在：{self._root or '（未设置）'}\n"
                "先在主窗口录一段，或到「设置 → 数据与操作」改录音目录。",
                announce=announce)
            return
        try:
            lib = self._library()
            notes: list[str] = []
            # 每次打开/刷新都核对磁盘：新文件纳入、丢文件标出。只写索引与
            # 留痕，不移动/不删除录音；指纹只读首尾 64 KiB，不整盘吃 IO。
            made = lib.reconcile(apply=True, scan=True)
            if not made.ok:
                self._set_error(f"核对录音库失败：{made.message}",
                                announce=announce)
                return
            summary = made.data.get("summary") or {}
            changed = sum(int(v) for v in summary.values()
                          if isinstance(v, int))
            if changed:
                notes.append(f"已核对磁盘：{changed} 项变化")
            else:
                notes.append("已核对磁盘：无变化")
            listed = lib.list_entries(include_trashed=self._show_trashed)
            if not listed.ok:
                self._set_error(f"读取录音库失败：{listed.message}",
                                announce=announce)
                return
        except Exception as exc:  # noqa: BLE001 - 必须可见
            logger.debug("读取录音库失败: %s", exc)
            self._set_error(
                "读取录音库失败。下一步：点「刷新 / 核对磁盘」重试，"
                "仍失败请查看桌面日志。",
                announce=announce)
            return
        self._entries = [e for e in listed.data.get("entries", [])
                         if isinstance(e, dict)
                         and (not self._show_trashed or e.get("state") == "trashed")]
        self._fill_table()
        base = f"共 {len(self._entries)} 条"
        if notes:
            base += " · " + "；".join(notes)
        self.status.setText(self._with_filter_suffix(self._with_refresh_stamp(
            f"已刷新：{base}" if announce else base)))

    def _entry_display_path(self, entry: dict) -> str:
        if entry.get("state") == "trashed" and entry.get("trash_path"):
            return os.path.normpath(str(entry["trash_path"]))
        try:
            return self._library().entry_path(entry)
        except Exception as exc:
            logger.debug("录音条目取路径失败，显示为空: %s", exc)
            return ""

    @staticmethod
    def _entry_matches(entry: dict, cells: list[str], path: str, name: str,
                       query: str) -> bool:
        """大小写不敏感地匹配行内显示文字与原始备注/文件名/路径。"""
        haystacks = list(cells) + [str(entry.get("notes") or ""), name, path]
        return any(query in str(text).casefold()
                   for text in haystacks if text)

    def _on_search_changed(self, text: str = "") -> None:
        """搜索框变化：只重填表格（不读盘/不改索引），保留能匹配上的选中项。

        搜索只过滤当前列表显示的行；搜索生效且未选中任何行时，「迁移 /
        导出副本」只作用于筛选出的条目（搜索为空时仍是全部），刷新/回收/
        恢复后筛选保持生效。
        """
        self._filter_query = str(text or "").strip().casefold()
        self._fill_table()
        # 保留当前状态文案（如「已恢复 …」），只替换筛选后缀
        base = self.status.text().split(" · 筛选显示 ")[0]
        self.status.setText(self._with_filter_suffix(base))

    def _fill_table(self) -> None:
        current = self._selected_entry()
        selected_id = (str(current.get("entry_id") or "")
                       if current is not None else "")
        query = self._filter_query
        self.table.setRowCount(0)
        self._row_entries = []
        for entry in self._entries:
            path = self._entry_display_path(entry)
            name = os.path.basename(path) if path else "（路径未知）"
            trashed = entry.get("state") == "trashed"
            if trashed:
                location = ("回收站（文件存在）"
                            if path and os.path.exists(path)
                            else "回收站（文件缺失）")
            else:
                location = str(entry.get("notes") or "")
            cells = [
                name,
                _start_time_text(entry),
                format_duration(entry.get("duration_s")),
                format_size(entry.get("size_bytes")),
                state_text(str(entry.get("state") or "")),
                location,
            ]
            if query and not self._entry_matches(entry, cells, path, name,
                                                 query):
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._row_entries.append(entry)
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        if selected_id:
            for row, entry in enumerate(self._row_entries):
                if str(entry.get("entry_id") or "") == selected_id:
                    self.table.selectRow(row)
                    break
        has_rows = self.table.rowCount() > 0
        self.table.setVisible(has_rows)
        self.empty_label.setVisible(not has_rows)
        if not has_rows:
            if self._entries and query:
                self.empty_label.setText(
                    f"没有匹配「{self.search_edit.text().strip()}」的录音。"
                    "清空搜索框可返回全部。")
            else:
                self.empty_label.setText(
                    "回收站里还没有条目。\n取消「显示回收站」可返回正常录音列表。"
                    if self._show_trashed else
                    "这个目录里还没有可列出的录音。\n"
                    "在主窗口录一段后会出现在这里；已移入回收站的条目不显示。")
        self._sync_actions()

    def _selected_entry(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        row = rows[0].row()
        if 0 <= row < len(self._row_entries):
            return self._row_entries[row]
        return None

    def _sync_actions(self) -> None:
        self.migrate_btn.setEnabled(
            not self._show_trashed and bool(self._row_entries)
            and os.path.isdir(self._root or ""))
        self.restore_btn.setEnabled(False)
        entry = self._selected_entry()
        if entry is None:
            self.replay_btn.setEnabled(False)
            self.trash_btn.setEnabled(False)
            self.replay_btn.setToolTip("请先在列表中选择一条录音，再执行回放操作")
            self.trash_btn.setToolTip("请先在列表中选择一条录音，再执行移入回收站操作")
            self.restore_btn.setToolTip("请先选择一条回收站录音，再执行恢复操作")
            return
        state = str(entry.get("state") or "")
        path = self._entry_display_path(entry)
        exists = bool(path) and os.path.exists(path)
        if state == "trashed":
            self.replay_btn.setEnabled(False)
            self.replay_btn.setToolTip("回收站条目不能直接回放；请先恢复到原路径")
            self.trash_btn.setEnabled(False)
            self.trash_btn.setToolTip("该条已经在回收站中，不能再次移入")
            self.restore_btn.setEnabled(exists)
            self.restore_btn.setToolTip(
                "把这条录音移回原路径；遇到已有文件会拒绝覆盖" if exists else
                "回收站文件不存在，无法恢复")
            return
        can_replay = state in _REPLAYABLE and exists
        self.replay_btn.setEnabled(can_replay)
        self.replay_btn.setToolTip(
            "把这条录音交给主窗口回放" if can_replay else
            ("文件不存在，无法回放" if not exists else
             f"状态「{state_text(state)}」不可回放"))
        self.trash_btn.setEnabled(True)
        self.trash_btn.setToolTip("把文件移入 _trash/ 回收站（不是物理删除）")
        self.restore_btn.setToolTip("只有回收站条目可以恢复，请先勾选显示回收站")

    # ------------------------------------------------------------------
    def _on_migrate(self) -> None:
        """先展示副本预演，再调用库层复制；本方法绝不刷新或改写源库。"""
        selected = self._selected_entry()
        # 未选中时：无搜索筛选 = 全部条目（旧行为）；有搜索筛选 = 当前可见的
        # 筛选结果（``_row_entries`` 在筛选为空时就是 ``_entries``）。
        chosen = ([selected] if selected is not None else self._row_entries)
        chosen = [e for e in chosen
                  if e.get("state") not in ("trashed", "duplicate")]
        if not chosen:
            QMessageBox.information(
                self, "无法迁移", "当前选择没有可复制的录音。")
            return
        dest = QFileDialog.getExistingDirectory(
            self, "选择迁移副本的目标目录", os.path.dirname(self._root) or "")
        if not dest:
            return
        dest = os.path.realpath(os.path.abspath(dest))
        root = os.path.realpath(os.path.abspath(self._root))
        try:
            common = os.path.commonpath([root, dest])
        except ValueError:
            common = ""
        if os.path.normcase(common) in {
                os.path.normcase(root), os.path.normcase(dest)}:
            QMessageBox.warning(
                self, "目标目录不可用",
                "目标目录不能是源库本身，也不能位于源库内部或是源库的上级。\n"
                "请选择一个与源库互不包含的目录。")
            return
        try:
            lib = self._library()
            paths = [(e, lib.entry_path(e)) for e in chosen]
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法准备副本", f"没能找到这条录音在库里的位置，副本还没开始复制。下一步：点「刷新 / 核对磁盘」后再试。\n原始信息：{exc}")
            return
        copyable = []
        missing = 0
        total_bytes = 0
        for entry, path in paths:
            try:
                size = os.path.getsize(path)
            except OSError:
                missing += 1
                continue
            copyable.append(entry)
            total_bytes += size
        if not copyable:
            QMessageBox.warning(
                self, "无法迁移", "所选录音的文件都不存在，未创建任何副本。")
            return
        if os.path.exists(os.path.join(dest, lib.filename)):
            QMessageBox.warning(
                self, "目标目录不可用",
                f"目标目录已经有 {lib.filename}。\n"
                "为避免覆盖，请选择一个没有录音库索引的新目录。")
            return
        scope = ("当前选中的录音" if selected is not None else
                 "当前筛选出的录音（搜索生效中）" if self._filter_query else
                 "全部可列出录音")
        answer = QMessageBox.question(
            self, "复制到新目录 · 迁移副本预演",
            f"源库：{self._root}\n"
            f"目标库：{dest}\n"
            f"范围：{scope}\n"
            f"将复制：{len(copyable)} 条，合计 {format_size(total_bytes)}\n"
            f"将跳过：{missing} 条文件不存在\n\n"
            "此操作只复制数据与索引，不移动、不删除、不覆盖源文件或源索引。"
            "目标已有同名文件也会跳过。\n"
            "确认后开始复制吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        entry_ids = [str(e.get("entry_id") or "") for e in copyable]
        try:
            result = lib.export_to(dest, entry_ids=entry_ids)
        except Exception as exc:  # noqa: BLE001
            logger.debug("迁移副本失败: %s", exc)
            self.status.setText(
                f"迁移未完成：下一步：确认目标目录可写、磁盘空间充足后重试。"
                f"原始信息：{exc}")
            QMessageBox.warning(
                self, "迁移未完成",
                "没能写入目标目录（源库未改动）。"
                "下一步：确认目标目录可写、磁盘空间充足后重试。\n"
                f"原始信息：{exc}")
            return
        self.status.setText(self._with_filter_suffix(result.message))
        if result.ok:
            QMessageBox.information(
                self, "副本迁移完成",
                f"{result.message}\n目标库：{dest}\n源库保持不变。")
        else:
            failed = len(result.data.get("failed") or [])
            skipped = len(result.data.get("skipped") or [])
            QMessageBox.warning(
                self, "迁移未完整完成",
                f"{result.message}\n失败 {failed} 条；跳过 {skipped} 条。\n"
                "源库未改动；请检查目标目录和磁盘空间后重试。")

    # ------------------------------------------------------------------
    def _on_replay(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        try:
            path = self._library().entry_path(entry)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法回放", f"没能找到这条录音在库里的位置。下一步：点「刷新 / 核对磁盘」后再试。\n原始信息：{exc}")
            return
        if not os.path.exists(path):
            QMessageBox.warning(
                self, "无法回放", f"文件已不存在：\n{path}\n"
                "可先用「刷新 / 核对磁盘」让索引与实际一致。")
            return
        self.replay_requested.emit(path)
        self.accept()

    def _on_restore(self) -> None:
        entry = self._selected_entry()
        if entry is None or entry.get("state") != "trashed":
            return
        entry_id = str(entry.get("entry_id") or "")
        try:
            lib = self._library()
            trash_path = self._entry_display_path(entry)
            original = lib.entry_path(entry)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "无法恢复", f"没能找到这条录音在库里的位置。下一步：点「刷新 / 核对磁盘」后再试。\n原始信息：{exc}")
            return
        if not trash_path or not os.path.exists(trash_path):
            QMessageBox.warning(
                self, "无法恢复", "回收站文件已不存在，未改动索引。")
            self.refresh()
            return
        answer = QMessageBox.question(
            self, "恢复录音",
            f"把这条录音移回原路径？\n{os.path.basename(trash_path)}\n"
            f"回收站：{trash_path}\n原路径：{original}\n\n"
            "不会物理删除；如果原路径已有文件，将拒绝覆盖。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = lib.restore_entry(entry_id, confirm=True)
        except Exception as exc:  # noqa: BLE001
            logger.debug("恢复录音失败: %s", exc)
            self.status.setText(
                f"恢复未完成：下一步：确认原路径可写后重试。原始信息：{exc}")
            QMessageBox.warning(self, "恢复未完成", f"录音没能移回原路径。下一步：确认原路径可写后重试。\n原始信息：{exc}")
            return
        self.refresh()
        self.status.setText(self._with_filter_suffix(result.message))
        if result.ok:
            QMessageBox.information(self, "恢复完成", result.message)
        else:
            QMessageBox.warning(self, "恢复失败", result.message)

    def _on_trash(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        entry_id = str(entry.get("entry_id") or "")
        try:
            path = self._library().entry_path(entry)
            name = os.path.basename(path)
        except Exception as exc:
            logger.debug("回收站确认框取路径失败，按路径未知展示: %s", exc)
            path, name = "", "（路径未知）"
        answer = QMessageBox.question(
            self, "移入回收站",
            f"把这条录音移入回收站？\n{name}\n"
            f"{path}\n\n"
            "只会移动到录音目录的 _trash/ 下，不会物理删除；"
            "文件已不存在时只改索引。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        res = self._library().trash_entry(entry_id, confirm=True)
        if res.ok:
            self.status.setText(res.message)
        else:
            QMessageBox.warning(self, "移入回收站失败", res.message)
        self.refresh()

    def _on_open_dir(self) -> None:
        if self._root and os.path.isdir(self._root):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._root))
        else:
            QMessageBox.information(self, "打开目录", "录音目录不存在。")
