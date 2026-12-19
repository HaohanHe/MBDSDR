# SPDX-License-Identifier: MIT
"""
MBDSDR 书签管理器面板（desktop/bookmark_panel.py）
=================================================

把内核 ``mbdsdr_ai.bookmark_manager.BookmarkManager`` 接成可停靠面板：
分组树 / 书签列表 / 搜索 / 添加当前频率 / 编辑删除 / CSV 导入导出 / 找最近。
点击书签 → 发 ``tune_requested(freq_hz, mode, bandwidth_hz)``，主窗口真正调谐。

红线：
  * 持久化到 ``~/.mbdsdr/bookmarks.json``（内核负责，包目录可注入便于测试）。
  * **不预存任何地区电台**——初始列表为空，全部由用户添加/导入。
  * 无硬件也能用（管理书签是离线功能）；点书签时主窗口自行判断是否已连接。
"""
from __future__ import annotations

import logging
import os
from typing import Optional, Callable, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem,
    QListWidget, QListWidgetItem, QLineEdit, QPushButton, QLabel,
    QInputDialog, QMessageBox, QFileDialog, QHeaderView, QGroupBox,
    QComboBox, QFormLayout,
)

from mode_registry import get as _get_mode

# 频率读数唯一口径（6 位小数 MHz = 1 Hz），面板不再就地拼小数位。
from readouts import format_frequency_hz

logger = logging.getLogger(__name__)

try:  # pragma: no cover
    from mbdsdr_ai.bookmark_manager import BookmarkManager, Bookmark
    _KERNEL_AVAILABLE = True
    _KERNEL_IMPORT_ERR = ""
except Exception as _e:  # noqa: BLE001
    BookmarkManager = None  # type: ignore
    Bookmark = None  # type: ignore
    _KERNEL_AVAILABLE = False
    _KERNEL_IMPORT_ERR = str(_e)

try:  # pragma: no cover - 失败消息整形（clean_exc 战役先例），缺失时退化原文
    from mbdsdr_ai.tool_registry import clean_exc as _clean_exc
except Exception as exc:  # noqa: BLE001
    logger.debug("clean_exc 不可用，失败消息退化为原文: %s", exc)

    def _clean_exc(e):  # type: ignore[misc]
        return str(e)


# 分组树：只建空壳，不带任何频点（红线）
BOOKMARK_GROUPS = [
    ("aviation", "航空"),
    ("marine", "海事"),
    ("ham", "业余"),
    ("broadcast", "广播"),
    ("satellite", "卫星"),
    ("custom", "自定义"),
]
_GROUP_LABEL = dict(BOOKMARK_GROUPS)
_GROUP_KEY = {v: k for k, v in BOOKMARK_GROUPS}

#: 书签列表一次最多渲染的行数。「搜索」框每敲一个键都会走 ``refresh_list``，
#: 渲染开销跟随命中行数：同机实测 250 行 3.7 ms、500 行 11 ms、1000 行
#: 18.7 ms、5000 行 194 ms、20000 行 2608 ms。取 500（≈11 ms/键，低于
#: 一帧），超出部分不静默丢：状态栏明说还有多少条没显示。
#: 复跑入口：``scripts/repro/2026-11-14-list-render-baseline.py --only bookmark``。
MAX_RENDERED_BOOKMARKS = 500


class BookmarkPanel(QWidget):
    """书签管理器：分组 + 列表 + 搜索 + CRUD + CSV + nearest。"""

    tune_requested = Signal(float, str, float)  # (freq_hz, mode, bandwidth_hz)

    def __init__(self, config_dir: Optional[str] = None, parent=None):
        super().__init__(parent)
        self._config_dir = config_dir
        self._mgr = None
        self._current_group: Optional[str] = None  # None = 全部
        self._current_freq_provider: Optional[Callable[[], float]] = None
        self._build_ui()
        self._init_manager()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        # 搜索
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索名称 / 模式 / 分组…")
        self.search_box.textChanged.connect(self.refresh_list)
        root.addWidget(self.search_box)

        body = QHBoxLayout()

        # 左：分组树
        self.group_list = QListWidget()
        all_item = QListWidgetItem("全部")
        self.group_list.addItem(all_item)
        for key, label in BOOKMARK_GROUPS:
            self.group_list.addItem(QListWidgetItem(f"{label}"))
        self.group_list.setCurrentRow(0)
        self.group_list.currentRowChanged.connect(self._on_group_changed)
        self.group_list.setMaximumWidth(110)
        body.addWidget(self.group_list)

        # 右：书签列表
        right = QVBoxLayout()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["名称", "频率(MHz)", "模式", "带宽(kHz)"])
        self.tree.setColumnWidth(0, 150)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        # itemActivated = 双击或回车：键盘用户选一行按回车就能调谐，
        # 不必非用鼠标双击（itemDoubleClicked 只覆盖鼠标）。
        self.tree.itemActivated.connect(self._on_item_double_clicked)
        self.tree.itemSelectionChanged.connect(self._sync_selection_actions)
        right.addWidget(self.tree, stretch=1)

        # 操作按钮行
        ops = QHBoxLayout()
        self.add_btn = QPushButton("添加当前频率")
        self.add_btn.clicked.connect(self._on_add_current)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.setToolTip("先在列表里选中一条书签")
        self.edit_btn.clicked.connect(self._on_edit)
        self.del_btn = QPushButton("删除")
        self.del_btn.setToolTip("先在列表里选中一条书签")
        self.del_btn.clicked.connect(self._on_delete)
        self.nearest_btn = QPushButton("最近书签")
        self.nearest_btn.setToolTip(
            "在当前频率附近找最近的一条书签并直接调过去（不改动已有书签）")
        self.nearest_btn.clicked.connect(self._on_nearest)
        for b in (self.add_btn, self.edit_btn, self.del_btn, self.nearest_btn):
            ops.addWidget(b)
        right.addLayout(ops)

        io_row = QHBoxLayout()
        self.import_btn = QPushButton("导入 CSV")
        self.import_btn.clicked.connect(self._on_import_csv)
        self.export_btn = QPushButton("导出 CSV")
        self.export_btn.clicked.connect(self._on_export_csv)
        io_row.addWidget(self.import_btn)
        io_row.addWidget(self.export_btn)
        right.addLayout(io_row)

        self.status_label = QLabel("")
        self.status_label.setObjectName("hintLabel")
        right.addWidget(self.status_label)
        body.addLayout(right, stretch=1)

        root.addLayout(body, stretch=1)

    # ------------------------------------------------------------ 初始化
    def _init_manager(self):
        if not _KERNEL_AVAILABLE:
            self.status_label.setText("书签内核不可用：书签存储模块未能加载。下一步：重新安装完整依赖后重开「书签」面板；已有书签文件未改动。"); logger.debug("书签内核导入失败: %s", _KERNEL_IMPORT_ERR)
            self._set_ops_enabled(False)
            return
        try:
            self._mgr = BookmarkManager(config_dir=self._config_dir) \
                if self._config_dir is not None else BookmarkManager()
        except Exception as e:  # noqa: BLE001
            logger.debug("书签管理模块初始化失败（%s）: %s",
                         self._config_dir or "用户配置目录", e)
            self._mgr = None
            where = str(self._config_dir) if self._config_dir is not None \
                else "用户配置目录"
            self.status_label.setText(
                f"书签加载失败：{where}（{_clean_exc(e)}）。"
                "已有书签未被改动；请检查该目录是否可读写，"
                "然后关闭并重开「书签」面板重试；"
                "仍失败请备份后删除书签文件再重启。")
            self._set_ops_enabled(False)
            return
        self.refresh_list()

    def _set_ops_enabled(self, en: bool):
        self._ops_enabled = en
        for b in (self.add_btn, self.edit_btn, self.del_btn,
                  self.nearest_btn, self.import_btn, self.export_btn):
            b.setEnabled(en)
        self._sync_selection_actions()

    def _sync_selection_actions(self):
        """编辑/删除只对选中项可用；没选中就置灰并留提示（不许点了没反应）。"""
        has_sel = self._selected() is not None
        ops = getattr(self, "_ops_enabled", True)
        self.edit_btn.setEnabled(ops and has_sel)
        self.del_btn.setEnabled(ops and has_sel)

    # ------------------------------------------------------------ 外部接线
    def set_current_freq_provider(self, fn: Callable[[], float]):
        """主窗口注入：返回当前中心频率 Hz（用于"添加当前频率"）。"""
        self._current_freq_provider = fn

    # ------------------------------------------------------------ 列表
    def _on_group_changed(self, row: int):
        if row <= 0:
            self._current_group = None
        else:
            label = self.group_list.item(row).text() if row < self.group_list.count() else None
            self._current_group = _GROUP_KEY.get(label)
        self.refresh_list()

    def refresh_list(self):
        self.tree.clear()
        if self._mgr is None:
            return
        q = self.search_box.text().strip()
        try:
            items: List = self._mgr.search(q) if q else self._mgr.all()
        except Exception as exc:  # noqa: BLE001
            logger.debug("书签列表读取失败（关键字 %r），按空列表呈现: %s", q, exc)
            items = []
        matched = [bm for bm in items
                   if not self._current_group
                   or (bm.group or "") == self._current_group]
        for bm in matched[:MAX_RENDERED_BOOKMARKS]:
            it = QTreeWidgetItem([
                bm.name or "(未命名)",
                f"{bm.frequency_hz/1e6:.4f}",
                bm.modulation,
                f"{bm.bandwidth_hz/1e3:.1f}",
            ])
            it.setData(0, Qt.UserRole, self._bookmark_to_dict(bm))
            self.tree.addTopLevelItem(it)
        hidden = max(0, len(matched) - MAX_RENDERED_BOOKMARKS)
        if hidden:
            self.status_label.setText(
                f"显示前 {MAX_RENDERED_BOOKMARKS} 条，另有 {hidden} 条未显示："
                "输入关键词缩小范围")
        else:
            self.status_label.setText(f"{self.tree.topLevelItemCount()} 条书签")
        self._sync_selection_actions()

    @staticmethod
    def _bookmark_to_dict(bm) -> dict:
        return {
            "frequency_hz": int(bm.frequency_hz),
            "name": bm.name,
            "modulation": bm.modulation,
            "bandwidth_hz": int(bm.bandwidth_hz),
            "group": bm.group or "",
        }

    def _selected(self) -> Optional[dict]:
        it = self.tree.currentItem()
        if it is None:
            return None
        return it.data(0, Qt.UserRole)

    # ------------------------------------------------------------ 操作
    def _warn_action_failed(self, title: str, what: str, exc, next_step: str):
        """操作失败的统一三段式：发生了什么 / 原因 / 下一步。

        只报异常原文等于让用户自己猜该干什么；这里把「未落盘、原数据还在」
        和可执行的下一步一并写死，五个写操作共用同一口径。
        """
        QMessageBox.warning(
            self, title,
            f"{what}\n原因：{_clean_exc(exc)}\n下一步：{next_step}")

    def _on_add_current(self):
        if self._mgr is None:
            return
        freq = 0.0
        if self._current_freq_provider is not None:
            try:
                freq = float(self._current_freq_provider())
            except Exception as exc:  # noqa: BLE001
                logger.debug("当前频率读取失败，按 0 处理（提示手输）: %s", exc)
                freq = 0.0
        if freq <= 0:
            QMessageBox.information(self, "添加书签", "无当前频率（未连接 SDR 或未调谐）。\n"
                                    "可手动输入频率。")
        name, ok = QInputDialog.getText(self, "添加书签", "名称：",
                                        text="")
        if not ok:
            return
        # 频率对话框自身不做范围夹值：QInputDialog.getDouble 会在关闭前把
        # 7000 改写成 6000，用户只看到结果、看不到过程（B2）。这里放宽控件
        # 边界，由下面的显式校验提示重输，绝不静默落库一个被改过的频率。
        freq_mhz = freq/1e6 if freq > 0 else 100.0
        while True:
            freq_mhz, ok = QInputDialog.getDouble(
                self, "添加书签", "频率 (MHz, 0.001–6000)：",
                value=freq_mhz, min=-1e9, max=1e9, decimals=6)
            if not ok:
                return
            if 0.001 <= freq_mhz <= 6000.0:
                break
            QMessageBox.warning(
                self, "频率超出范围",
                f"{freq_mhz:g} MHz 超出书签可用范围 0.001–6000 MHz。\n"
                "请重新输入（这次的值未保存）。")
        group_label = _GROUP_LABEL.get(self._current_group, "自定义")
        group_label, ok = QInputDialog.getItem(
            self, "添加书签", "分组：",
            [l for _, l in BOOKMARK_GROUPS], [l for _, l in BOOKMARK_GROUPS].index(group_label)
            if group_label in dict(BOOKMARK_GROUPS).values() else 5, False)
        if not ok:
            return
        mode, ok = QInputDialog.getItem(
            self, "添加书签", "解调模式：",
            # 可选模式来自 mode_registry；保持原 UX 顺序，未注册的自动剔除
            [m for m in ["NFM", "WFM", "AM", "USB", "LSB", "CW", "DIG"] if _get_mode(m)],
            0, False)
        if not ok:
            return
        bm = Bookmark(
            frequency_hz=int(round(freq_mhz * 1e6)),
            name=name or "(未命名)",
            modulation=mode,
            bandwidth_hz=12_500 if mode in ("NFM", "DIG") else
                         200_000 if mode == "WFM" else 8_000,
            group=_GROUP_KEY.get(group_label, "custom"),
        )
        try:
            self._mgr.add(bm)
        except Exception as e:  # noqa: BLE001
            self._warn_action_failed(
                "添加失败", f"书签「{bm.name}」未写入。", e,
                "检查 bookmarks.json 所在目录是否可读写（~/.mbdsdr），"
                "确认后重试；已有书签不受影响。")
        self.refresh_list()

    def _on_edit(self):
        sel = self._selected()
        if sel is None:
            return
        name, ok = QInputDialog.getText(self, "编辑书签", "名称：",
                                        text=sel["name"])
        if not ok:
            return
        if not name.strip():
            # 清空名称 ≠ 取消改名：旧实现把空串落库，列表里那行变成空白，
            # 用户会以为自己只是没改。空名不接受，原名原样保留。
            QMessageBox.warning(
                self, "名称不能为空",
                "名称不能为空，书签未修改。\n如需改名请填写新名称。")
            return
        try:
            self._mgr.update(sel["frequency_hz"], name=name)
        except Exception as e:  # noqa: BLE001
            self._warn_action_failed(
                "编辑失败", f"书签「{sel['name']}」未修改，原名保持不变。", e,
                "检查 bookmarks.json 所在目录是否可读写（~/.mbdsdr），"
                "确认后重试。")
        self.refresh_list()

    def _on_delete(self):
        sel = self._selected()
        if sel is None:
            return
        # 破坏性操作口径（docs/ux-audit.md「确认框默认按钮口径」）：
        # 默认按钮必须是「否」，回车不能等于删除；正文写明后果与不可撤销。
        if QMessageBox.question(
                self, "删除书签",
                f"删除书签「{sel['name']}」"
                f"（{format_frequency_hz(sel['frequency_hz'])}）？\n"
                "此操作不能撤销，确认后立即写入 bookmarks.json。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            self._mgr.remove(sel["frequency_hz"], sel["name"])
        except Exception as e:  # noqa: BLE001
            self._warn_action_failed(
                "删除失败", f"书签「{sel['name']}」仍在，未从 bookmarks.json 删除。", e,
                "检查 bookmarks.json 是否被其他程序占用或目录不可写，"
                "确认后重试。")
        self.refresh_list()

    def _on_nearest(self):
        """找当前频率附近的书签（BookmarkManager 无 nearest，这里扫描 all()）。"""
        if self._mgr is None:
            return
        freq = 0.0
        if self._current_freq_provider is not None:
            try:
                freq = float(self._current_freq_provider())
            except Exception as exc:  # noqa: BLE001
                logger.debug("最近书签：当前频率读取失败，按 0 处理: %s", exc)
                freq = 0.0
        if freq <= 0:
            QMessageBox.information(
                self, "最近书签",
                "还不知道当前频率（设备未连接或未调谐）。\n"
                "先连接并调谐到任意频率，再点「最近书签」。")
            return
        best = None
        best_d = float("inf")
        for bm in self._mgr.all():
            d = abs(bm.frequency_hz - freq)
            if d < best_d:
                best_d = d
                best = bm
        if best is None:
            QMessageBox.information(
                self, "最近书签",
                "还没有任何书签。\n先用「添加当前频率」记一条，或导入 CSV。")
            return
        QMessageBox.information(
            self, "最近书签",
            f"{best.name} @ {format_frequency_hz(best.frequency_hz)}\n"
            f"距当前 {best_d/1e3:.1f} kHz · 模式 {best.modulation}")
        self._emit_tune(self._bookmark_to_dict(best))

    def _on_import_csv(self):
        if self._mgr is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入书签 CSV", "", "CSV (*.csv);;所有文件 (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
            n = self._mgr.import_csv_text(text)
        except Exception as e:  # noqa: BLE001
            self._warn_action_failed(
                "导入失败", "未导入任何书签。", e,
                "确认文件是 UTF-8 文本且每行含频率/名称/模式"
                "（可先「导出」一份 CSV 作格式模板），再重新导入。")
            return
        self.refresh_list()
        QMessageBox.information(self, "导入完成", f"导入 {n} 条书签。")

    def _on_export_csv(self):
        if self._mgr is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出书签 CSV", "bookmarks.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            text = self._mgr.export_csv_text()
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as e:  # noqa: BLE001
            self._warn_action_failed(
                "导出失败", "书签文件未写出，原书签数据不受影响。", e,
                "换一个有写权限的目录或文件名后重试；"
                "若目标文件正被占用，请关闭后再导出。")
            return
        QMessageBox.information(self, "导出完成", f"已写出 {path}")

    def _on_item_double_clicked(self, item, _col):
        d = item.data(0, Qt.UserRole)
        if d:
            self._emit_tune(d)

    def _emit_tune(self, d: dict):
        self.tune_requested.emit(
            float(d["frequency_hz"]), d.get("modulation", "NFM"),
            float(d.get("bandwidth_hz", 12_500)))
