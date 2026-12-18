# SPDX-License-Identifier: MIT
"""
MBDSDR 桌面端 Dock 布局管理器
==============================

在已有 QMainWindow / QDockWidget / QTabWidget 之上升级出 CarWith 风格的布局
系统。**不推倒重来**：它不重建面板，只重新安排既有面板的停靠关系、弹性比例与
折叠窄条。

设计原则（流体布局，不写死像素）：
  * 分区用 stretch factor + min/max size 表达，不用 setSizes([固定值])。
  * 首次打开的比例只是"可被用户拖动改变并持久化(QSettings)"的初始建议。
  * 分隔条 handle 4px；双击 handle 复位到 token 比例。
  * 副窗可折叠成 36px 图标窄条（只显示图标，点击展开）。
  * 浮动 QDockWidget 套 24px 大圆角 + 半透明深色底（QSS 来自 tokens）。

三个布局预设：
  * focus    —— 全屏频谱 + 右侧 36px 图标窄条（控制/状态/AI 点图标展开）
  * analysis —— 中央频谱 + 右侧天空模式(弹性比例) + 底部控制条
  * grid     —— 频谱 / 天空模式 / 控制 / 状态 多区分栏

红线：不造数据；布局只动几何与可见性，不改任何业务信号。
"""

from __future__ import annotations

import os
import time
import logging
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QSettings, QEvent, QObject, QByteArray
from PySide6.QtWidgets import (
    QDockWidget, QWidget, QVBoxLayout, QPushButton, QLabel,
    QMainWindow, QTabWidget, QSplitter,
)

from tokens import tokens
from panel_registry import registry, AREA_CENTER, AREA_RIGHT, AREA_BOTTOM
from layout_store import (
    LayoutStore, layout_store, BUILTIN_LAYOUTS,
    _qbyte_to_b64, _b64_to_qbyte,
)

logger = logging.getLogger("mbdsdr.dock_layout")


def _has_tab_api(tab) -> bool:
    """QTabWidget 与 RightColumn 最小兼容接口的共同判据。

    不能用 ``isinstance(QTabWidget)``：右栏是 QScrollArea，却长期提供
    count/widget/tabText/tabData/currentIndex 等兼容方法。按类型排除它会让
    右栏布局捕获与恢复静默退化成空字典。
    """
    return tab is not None and all(
        callable(getattr(tab, name, None))
        for name in ("count", "widget", "tabText", "tabBar",
                     "currentIndex", "setCurrentIndex"))

# 中文显示名 -> 内置构建方法后缀（与工具栏下拉一致）
BUILTIN_LABELS = {"专注": "focus", "分析": "analysis", "网格": "grid"}


# ----------------------------------------------------------------------
# 分隔条双击复位事件过滤器
# ----------------------------------------------------------------------
class _SplitterResetFilter(QObject):
    """双击 QSplitter handle 时回调 owner.reset_splitters()。"""

    def __init__(self, owner: "DockLayoutManager") -> None:
        super().__init__()
        self._owner = owner

    def eventFilter(self, obj, event):  # noqa: N802 (Qt 命名)
        if event.type() == QEvent.MouseButtonDblClick:
            try:
                self._owner.reset_splitters()
            except Exception as exc:
                logger.debug("双击分隔条复位失败: %s", exc)
            return True
        return False


class DockLayoutManager:
    """管理 QDockWidget 布局、预设切换、折叠窄条与状态持久化。"""

    #: 内置布局显示名（向后兼容常量）。实际可用布局以 list_layouts() 为准。
    PRESETS = ("专注", "分析", "网格")

    def __init__(self, main_window: QMainWindow,
                 store: Optional[LayoutStore] = None) -> None:
        self.mw = main_window
        self.t = tokens()
        self._reset_filter = _SplitterResetFilter(self)
        # 布局持久化仓库（可注入，便于 offscreen 测试）
        self.store: LayoutStore = store or layout_store()
        # 运行态：天空模式面板按需从中央 Tab 移到右侧 Dock（可移回）
        self._sky_dock: Optional[QDockWidget] = None
        self._sky_in_dock: bool = False
        # 当前布局显示名（持久化到 layout_store + QSettings）
        self.current_preset: str = BUILTIN_LAYOUTS[0]
        # 折叠窄条（36px 图标条），按需创建
        self._strip: Optional[QWidget] = None
        self._strip_buttons: Dict[str, QPushButton] = {}
        #: 最近一次 save_state 的可见失败原因；成功时为 None。GUI 无控制台，
        #: 至少留一条可查询状态 + warning 日志，不许把「写盘失败」吞成无事发生。
        self.last_save_error: Optional[str] = None
        #: 最近一次从 layouts.json 读到的损坏/读失败说明；启动时贴状态栏后保留，
        #: 便于没有控制台的 GUI 事后查询。
        self.last_load_error: Optional[str] = None

    # ------------------------------------------------------------------
    # 引用便捷访问
    # ------------------------------------------------------------------
    @property
    def left_tab(self) -> Optional[QTabWidget]:
        return getattr(self.mw, "left_tab", None)

    @property
    def docks(self) -> Dict[str, QDockWidget]:
        out: Dict[str, QDockWidget] = {}
        for pid in ("control", "status", "ai"):
            d = getattr(self.mw, f"{pid}_dock", None)
            if d is not None:
                out[pid] = d
        return out

    # ------------------------------------------------------------------
    # 折叠窄条（36px 图标条）
    # ------------------------------------------------------------------
    def build_collapse_strip(self) -> QWidget:
        """创建右侧 36px 图标窄条（只显示图标，点击展开对应 Dock）。"""
        if self._strip is not None:
            return self._strip
        strip = QWidget()
        strip.setObjectName("collapseStrip")
        strip.setFixedWidth(self.t.SIZE["collapse_strip"])  # 触控图标条，固定宽合理
        lay = QVBoxLayout(strip)
        lay.setContentsMargins(0, 8, 0, 8)
        lay.setSpacing(4)
        for pid, dock in self.docks.items():
            spec = registry().get(pid)
            icon = spec.icon if spec else "•"
            btn = QPushButton(icon)
            btn.setObjectName("stripIcon")
            btn.setFixedSize(self.t.RADIUS["circle_sm"] - 28,
                             self.t.RADIUS["circle_sm"] - 28)
            btn.setToolTip((f"{spec.name}面板：点击显示或隐藏"
                            if spec else f"{pid} 面板：点击显示或隐藏"))
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, p=pid: self._on_strip_icon(p, checked))
            lay.addWidget(btn, 0, Qt.AlignHCenter)
            self._strip_buttons[pid] = btn
        lay.addStretch(1)
        self._strip = strip
        return strip

    def _on_strip_icon(self, pid: str, checked: bool) -> None:
        """窄条图标点击：展开/折叠对应 Dock。"""
        dock = self.docks.get(pid)
        if dock is None:
            return
        dock.setVisible(checked)
        if checked:
            dock.raise_()

    # ------------------------------------------------------------------
    # 天空模式在 Tab / 右侧 Dock 之间搬运（流体侧栏用）
    # ------------------------------------------------------------------
    def _ensure_sky_dock(self) -> QDockWidget:
        """把 self.mw.sky_view 包进一个 QDockWidget（懒创建，可重复调用）。"""
        if self._sky_dock is not None:
            return self._sky_dock
        sky = getattr(self.mw, "sky_view", None)
        dock = QDockWidget("星象仪模式", self.mw)
        dock.setObjectName("skyDock")
        dock.setWidget(sky)
        dock.setFeatures(QDockWidget.DockWidgetMovable
                        | QDockWidget.DockWidgetFloatable
                        | QDockWidget.DockWidgetClosable)
        self._sky_dock = dock
        return dock

    def _move_sky_to_right(self) -> None:
        """把 sky_view 从中央 Tab 移到右侧 Dock 区域（弹性 40%）。"""
        if self._sky_in_dock:
            return
        tab = self.left_tab
        if tab is not None:
            for i in range(tab.count()):
                if self._tab_key(tab, i) == "rf_sky":
                    tab.removeTab(i)
                    break
        dock = self._ensure_sky_dock()
        dock.setVisible(True)
        # 右侧 control/status/ai 在新三栏布局下是 QScrollArea（非 QDockWidget），
        # splitDockWidget 只接受 QDockWidget；筛掉非真实 dock 的项。
        right_docks = [d for d in self.docks.values()
                       if isinstance(d, QDockWidget) and not d.isFloating()]
        if right_docks:
            self.mw.splitDockWidget(right_docks[0], dock, Qt.Vertical)
        else:
            self.mw.addDockWidget(Qt.RightDockWidgetArea, dock)
        self._sky_in_dock = True

    def _move_sky_to_tab(self) -> None:
        """把 sky_view 搬回中央 Tab。"""
        if not self._sky_in_dock:
            return
        tab = self.left_tab
        sky = getattr(self.mw, "sky_view", None)
        if tab is not None and sky is not None:
            # 插入到"频谱"之后
            idx = 1 if tab.count() > 0 else 0
            tab.insertTab(idx, sky, "星象仪模式")
            # 稳定身份，别用译文（tabData 在 QTabBar 上，不在 QTabWidget）
            tab.tabBar().setTabData(idx, "rf_sky")
        if self._sky_dock is not None:
            self._sky_dock.setVisible(False)
        self._sky_in_dock = False

    # ------------------------------------------------------------------
    # 布局列表 / 切换 / 保存 / 删除
    # ------------------------------------------------------------------
    def list_layouts(self) -> List[str]:
        """所有可用布局名：内置（专注/分析/网格）在前 + 用户自定义在后。"""
        try:
            return self.store.list_presets()
        except Exception as exc:  # noqa: BLE001
            logger.debug("布局清单读取失败，回落内置布局清单: %s", exc)
            return list(BUILTIN_LAYOUTS)

    def is_builtin(self, name: str) -> bool:
        try:
            return self.store.is_builtin(name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("内置布局判定失败（%s），按名称回退: %s", name, exc)
            return name in BUILTIN_LAYOUTS

    def apply_preset(self, name: str) -> None:
        """切换布局。内置走构建方法；用户预设从 store 读 data 恢复。失败不崩。"""
        if name not in self.list_layouts():
            return
        self.current_preset = name
        try:
            method_suffix = BUILTIN_LABELS.get(name)
            if method_suffix:
                getattr(self, f"_preset_{method_suffix}")()
            else:
                data = self.store.get_preset_data(name)
                if data:
                    self.apply_layout_data(data)
        except Exception:  # noqa: BLE001
            # 布局失败绝不能拖垮主窗口
            logger.warning("应用布局 %s 失败", name, exc_info=True)
        self._style_floating_docks()
        self._attach_splitter_reset()

    # ------------------------------------------------------------------
    # 布局状态抓取 / 恢复（用户自定义布局的核心）
    # ------------------------------------------------------------------
    def capture_layout(self) -> Dict:
        """抓取当前完整布局状态，返回可 JSON 序列化字典。

        含：QMainWindow.saveState + 三栏 splitter 状态/尺寸 + 左/右栏 Tab 顺序与
        当前索引 + 各面板（Tab 页签）可见性。
        """
        out: Dict = {}
        # QMainWindow 停靠状态（QDockWidget 体系；新三栏布局下通常为空但无害）
        try:
            out["qmain_state"] = _qbyte_to_b64(self.mw.saveState())
        except Exception as exc:  # noqa: BLE001
            logger.debug("主窗口停靠状态快照失败，记空状态: %s", exc)
            out["qmain_state"] = ""
        # 三栏主 splitter
        sp = getattr(self.mw, "_main_splitter", None)
        if isinstance(sp, QSplitter):
            try:
                out["splitter_state"] = _qbyte_to_b64(sp.saveState())
            except Exception as exc:  # noqa: BLE001
                logger.debug("三栏 splitter 状态快照失败，记空: %s", exc)
                out["splitter_state"] = ""
            try:
                out["splitter_sizes"] = [int(s) for s in sp.sizes()]
            except Exception as exc:  # noqa: BLE001
                logger.debug("三栏尺寸读取失败，记空列表: %s", exc)
                out["splitter_sizes"] = []
        else:
            out["splitter_state"] = ""
            out["splitter_sizes"] = []
        # 左栏 Tab（顺序 + 当前索引）
        lt = self.left_tab
        if isinstance(lt, QTabWidget):
            out["left_tab_order"] = [self._tab_key(lt, i)
                                     for i in range(lt.count())]
            out["left_tab_index"] = lt.currentIndex()
            out["left_panel_visible"] = self._capture_tab_visible(lt)
        else:
            out["left_tab_order"] = []
            out["left_tab_index"] = 0
            out["left_panel_visible"] = {}
        # 右栏 Tab
        rt = getattr(self.mw, "right_tab", None)
        if _has_tab_api(rt):
            out["right_tab_order"] = [self._tab_key(rt, i)
                                      for i in range(rt.count())]
            out["right_tab_index"] = rt.currentIndex()
            out["right_panel_visible"] = self._capture_tab_visible(rt)
        else:
            out["right_tab_order"] = []
            out["right_tab_index"] = 0
            out["right_panel_visible"] = {}
        return out

    @staticmethod
    def _tab_key(tab: QTabWidget, i: int) -> str:
        """页签的稳定身份：优先 tabData 里的 panel id，回退 tabText。

        红线（沿用 commit 7d3fa3f 的口径：panel id 取代译文 tabText）：
        身份绝不能用译文。语言一切换译文就变，按译文存下的顺序/可见性
        再也对不上，布局恢复就会悄悄丢页签。保留 tabText 回退只为兼容
        旧版落盘文件（它们的 order 里存的是译文）。
        """
        data = tab.tabBar().tabData(i)
        if isinstance(data, str) and data:
            return data
        return tab.tabText(i)

    @staticmethod
    def _capture_tab_visible(tab: QTabWidget) -> Dict[str, bool]:
        # 左 / 右栏 Tab 页签可见性（QTabWidget.isTabVisible: True=可见）
        vis: Dict[str, bool] = {}
        for i in range(tab.count()):
            key = DockLayoutManager._tab_key(tab, i)
            try:
                vis[key] = bool(tab.isTabVisible(i))
            except Exception as exc:  # noqa: BLE001
                logger.debug("页签可见性读取失败（%s），按可见处理: %s", key, exc)
                vis[key] = True
        return vis

    def apply_layout_data(self, data: Dict) -> None:
        """按 capture_layout() 产出的字典恢复布局。失败不崩。"""
        if not isinstance(data, dict):
            return
        # QMainWindow 停靠状态
        try:
            ba = _b64_to_qbyte(data.get("qmain_state", ""))
            if not ba.isEmpty():
                self.mw.restoreState(ba)
        except Exception as exc:  # noqa: BLE001
            logger.debug("停靠状态恢复失败，保持当前布局: %s", exc)
        # 三栏 splitter：优先 setSizes，回退 saveState
        sp = getattr(self.mw, "_main_splitter", None)
        if isinstance(sp, QSplitter):
            sizes = data.get("splitter_sizes") or []
            if sizes and len(sizes) == sp.count():
                try:
                    sp.setSizes([int(s) for s in sizes])
                except Exception as exc:  # noqa: BLE001
                    logger.debug("三栏尺寸恢复失败: %s", exc)
            else:
                st = data.get("splitter_state", "")
                if st:
                    try:
                        sp.restoreState(_b64_to_qbyte(st))
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("三栏状态恢复失败: %s", exc)
        # 左 / 右栏 Tab 顺序 + 当前索引 + 可见性
        self._restore_tab_order(self.left_tab,
                               data.get("left_tab_order", []),
                               data.get("left_tab_index", 0),
                               data.get("left_panel_visible", {}))
        self._restore_tab_order(getattr(self.mw, "right_tab", None),
                               data.get("right_tab_order", []),
                               data.get("right_tab_index", 0),
                               data.get("right_panel_visible", {}))

    # 旧译文别名（改名兼容）：2026-11-03「射频天空」→「天空模式」，
    # 2026-11-05「天空模式」→「星象仪模式」（按原型取证统一）。
    # 老用户落盘的 order/visible 里存的是旧译文，恢复时必须仍能对上稳定 id，
    # 否则升级后布局静默丢失。
    _LEGACY_KEY_ALIAS = {"射频天空": "rf_sky", "天空模式": "rf_sky"}

    @staticmethod
    def _restore_tab_order(tab: Optional[QTabWidget], order, current_index,
                           visible: Dict) -> None:
        if not _has_tab_api(tab) or not order:
            return
        try:
            items = [(DockLayoutManager._tab_key(tab, i), tab.tabText(i), i)
                     for i in range(tab.count())]
            # 同时按稳定 id 与译文建索引：新版落盘存 id，旧版存译文，
            # 两种都要能恢复（否则老用户升级后布局静默丢失）。
            by_key: Dict[str, tuple] = {}
            title_to_key: Dict[str, str] = {}
            for k, t, index in items:
                by_key.setdefault(k, (t, index))
                by_key.setdefault(t, (t, index))  # 译文别名，兼容旧版落盘
                title_to_key.setdefault(t, k)
            move_tab = getattr(tab, "moveTab", None)
            can_move_sections = callable(move_tab) and not isinstance(tab, QTabWidget)
            if can_move_sections:
                # RightColumn.widget(i) 是 body 而不是 section，不能走
                # remove/add；只移动整个 section，并保留原稳定 id。
                remaining = [k for k, _, _ in items]
                ordered_keys = []
                for key in order:
                    key = DockLayoutManager._LEGACY_KEY_ALIAS.get(key, key)
                    hit = by_key.get(key)
                    if hit is None:
                        continue
                    # 旧布局可能存译文；先经双索引归一为稳定 id。
                    stable_key = items[hit[1]][0]
                    if stable_key in remaining:
                        ordered_keys.append(stable_key)
                        remaining.remove(stable_key)
                ordered_keys.extend(remaining)
                for target, key in enumerate(ordered_keys):
                    current = next(
                        i for i in range(tab.count())
                        if DockLayoutManager._tab_key(tab, i) == key)
                    move_tab(current, target)
            else:
                widget_items = [
                    (DockLayoutManager._tab_key(tab, i), tab.tabText(i),
                     tab.widget(i)) for i in range(tab.count())]
                widget_by_key: Dict[str, tuple] = {}
                id_of: Dict[int, str] = {}
                for k, t, w in widget_items:
                    widget_by_key.setdefault(k, (t, w))
                    widget_by_key.setdefault(t, (t, w))
                    id_of[id(w)] = k
                while tab.count():
                    tab.removeTab(0)
                used: set = set()
                for key in order:
                    key = DockLayoutManager._LEGACY_KEY_ALIAS.get(key, key)
                    hit = widget_by_key.get(key)
                    if hit is not None:
                        title, w = hit
                        tab.addTab(w, title)
                        # 归一成稳定 id 写回 tabData：即便落盘里存的是译文，
                        # 恢复后下一次落盘也仍是 id，不会再退化回译文。
                        pid = id_of.get(id(w), key)
                        tab.tabBar().setTabData(tab.count() - 1, pid)
                        used.add(pid)
                for k, t, w in widget_items:
                    if k not in used:
                        tab.addTab(w, t)
                        tab.tabBar().setTabData(tab.count() - 1, k)
            # 可见性恢复（键同样走稳定 id；旧译文键先归一）
            if isinstance(visible, dict):
                vis_norm = {}
                for raw_key, value in visible.items():
                    raw_key = DockLayoutManager._LEGACY_KEY_ALIAS.get(
                        raw_key, raw_key)
                    if raw_key in title_to_key:
                        raw_key = title_to_key[raw_key]
                    vis_norm[raw_key] = value
                for i in range(tab.count()):
                    k = DockLayoutManager._tab_key(tab, i)
                    if k in vis_norm:
                        try:
                            tab.setTabVisible(i, bool(vis_norm[k]))
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("页签可见性恢复失败（%s）: %s", k, exc)
            if (isinstance(current_index, int)
                    and -1 <= current_index < tab.count()):
                tab.setCurrentIndex(current_index)
        except Exception:  # noqa: BLE001
            logger.warning("恢复页签顺序失败", exc_info=True)

    # ------------------------------------------------------------------
    # 用户布局保存 / 删除
    # ------------------------------------------------------------------
    def save_user_layout(self, name: str) -> bool:
        """抓取当前布局并存为用户自定义布局（内置名可被同名自定义覆盖）。"""
        if not name:
            return False
        try:
            data = self.capture_layout()
            ok = self.store.save_preset(name, data)
            if ok:
                self.current_preset = name
                self.store.set_active(name)
            else:
                self.last_save_error = (
                    getattr(self.store, "last_error", None)
                    or f"布局「{name}」未能写入 "
                       f"{getattr(self.store, 'path', 'layouts.json')}")
                logger.warning("%s", self.last_save_error)
                self._notify_store_error(self.last_save_error)
            return ok
        except Exception:  # noqa: BLE001
            logger.warning("保存布局 %s 失败", name, exc_info=True)
            return False

    def delete_user_layout(self, name: str) -> bool:
        """删除用户布局（内置不可删）。"""
        try:
            return self.store.delete_preset(name)
        except Exception as exc:  # noqa: BLE001
            logger.debug("删除用户布局 %s 失败: %s", name, exc)
            return False

    def reset_to_factory(self) -> None:
        """清除所有用户布局，回到首个内置。"""
        try:
            self.store.reset_to_factory()
        except Exception as exc:  # noqa: BLE001
            logger.debug("清空用户布局失败，仍回到首个内置布局: %s", exc)
        self.apply_preset(BUILTIN_LAYOUTS[0])

    def _raise_center_tab(self, panel_id: str) -> None:
        """把中央 Tab 切到稳定身份为 panel_id 的页。

        身份判定与 _tab_key 同口径（panel id 取代译文，红线见 _tab_key）：
        优先 _tab_key 精确匹配（含无 id 页回退 tabText 的情形）；
        仅作兼容再试译文子串匹配。绝不把译文当主身份。
        """
        tab = self.left_tab
        if tab is None:
            return
        for i in range(tab.count()):
            if DockLayoutManager._tab_key(tab, i) == panel_id:
                tab.setCurrentIndex(i)
                return
        # 兼容回退：子串匹配（不区分大小写），服务旧调用习惯
        low = panel_id.lower()
        for i in range(tab.count()):
            if low in tab.tabText(i).lower():
                tab.setCurrentIndex(i)
                return

    def _preset_focus(self) -> None:
        """专注：频谱/天空占主区、收起工程读数，但**不隐藏右栏**。

        旧实现把右栏三个 Dock 全部 setVisible(False)，只留 36px 窄条。新三栏
        布局里右栏是页签容器，全部隐藏后整栏仍是 380px 空白，控制/AI 面板
        直接找不到（用户 2026-11-10：「有的东西没展示全」「AI 面板在哪」）。
        专注只该收注意力，不该把整栏功能藏起来；36px 窄条仅用于真正的
        QDockWidget 老布局。
        """
        self._move_sky_to_tab()
        self._raise_center_tab("spectrum")
        if not any(isinstance(d, QDockWidget) for d in self.docks.values()):
            return
        for pid, dock in self.docks.items():
            dock.setVisible(False)
            if pid in self._strip_buttons:
                self._strip_buttons[pid].setChecked(False)
        # 窄条作为停靠面板加入右侧（QMainWindow 管理其位置）
        strip = self.build_collapse_strip()
        if strip.parent() is None:
            self.mw.addDockWidget(Qt.RightDockWidgetArea, self._wrap_in_dock(strip, "面板"))

    def _preset_analysis(self) -> None:
        """分析：中央频谱 + 右侧天空模式 + 底部控制条。"""
        self._raise_center_tab("spectrum")
        self._move_sky_to_right()
        # 控制/状态/AI 移到底部横向条（仅对真实 QDockWidget 生效；
        # 新三栏布局下它们是右栏 QScrollArea 页签，只切可见性）
        bottom = self.docks.get("control")
        if bottom is not None:
            if isinstance(bottom, QDockWidget):
                self.mw.addDockWidget(Qt.BottomDockWidgetArea, bottom)
            bottom.setVisible(True)
        for pid in ("status", "ai"):
            d = self.docks.get(pid)
            if d is not None:
                d.setVisible(False)
        # sky_dock 与 control 右侧竖向叠
        sky = self._ensure_sky_dock()
        sky.setVisible(True)

    def _preset_grid(self) -> None:
        """网格：频谱 / 天空模式 / 控制 / 状态 多区分栏。"""
        self._raise_center_tab("spectrum")
        self._move_sky_to_right()
        sky = self._ensure_sky_dock()
        sky.setVisible(True)
        # 控制、状态右侧竖向叠放；AI 收起（仅真实 QDockWidget 才停靠/叠放）
        control = self.docks.get("control")
        status = self.docks.get("status")
        if control is not None:
            control.setVisible(True)
            if isinstance(control, QDockWidget):
                self.mw.addDockWidget(Qt.RightDockWidgetArea, control)
        if status is not None:
            status.setVisible(True)
            if isinstance(control, QDockWidget) and isinstance(status, QDockWidget):
                self.mw.splitDockWidget(control, status, Qt.Vertical)
        ai = self.docks.get("ai")
        if ai is not None:
            ai.setVisible(False)

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def _wrap_in_dock(self, widget: QWidget, title: str) -> QDockWidget:
        dock = QDockWidget(title, self.mw)
        dock.setWidget(widget)
        dock.setFeatures(QDockWidget.DockWidgetMovable)
        dock.setObjectName("stripDock")
        dock.setTitleBarWidget(QWidget())  # 窄条不显示标题栏
        dock.setFixedWidth(self.t.SIZE["collapse_strip"])
        return dock

    def _style_floating_docks(self) -> None:
        """浮动 Dock 套大圆角 + 半透明深色底（QSS 已在 tokens，这里补边距）。"""
        for dock in list(self.docks.values()):
            try:
                dock.setContentsMargins(0, 0, 0, 0)
            except Exception as exc:
                logger.debug("浮动 Dock 边距设置失败（随窗口样式兜底）: %s", exc)

    def reset_splitters(self) -> None:
        """双击 handle：把内部频谱 FFT/瀑布 Splitter 复位到 token 默认比例。

        QMainWindow 的 dock 比例由用户拖动决定并持久化，这里只复位频谱区内部的
        垂直 Splitter（SpectrumPanel.reset_splitter 按 tokens RATIO 计算，非死像素）。
        """
        try:
            spec = getattr(self.mw, "spectrum", None)
            if spec is not None and hasattr(spec, "reset_splitter"):
                spec.reset_splitter()
        except Exception as exc:
            logger.debug("频谱分隔条复位失败，保持当前比例: %s", exc)

    def _attach_splitter_reset(self) -> None:
        """给主窗口内所有 QSplitter 的 handle 装双击复位过滤器。

        注意：QDoubleClick 发生在 handle 子控件上，必须 installEventFilter 到
        handle(i) 本身（不是 QSplitter.viewport()，那里收不到 handle 的双击）。
        """
        for sp in self.mw.findChildren(QSplitter):
            try:
                for i in range(sp.count() - 1):
                    h = sp.handle(i)
                    if h is not None:
                        h.installEventFilter(self._reset_filter)
            except Exception as exc:
                logger.debug("分隔条复位过滤器安装失败，该 splitter 双击不复位: %s",
                             exc)

    # ------------------------------------------------------------------
    # 状态持久化（QSettings + layout_store JSON）
    # ------------------------------------------------------------------
    def _notify_store_error(self, message: str) -> None:
        """把布局持久化错误贴到主窗口状态栏（复用既有界面，不新建控件）。

        优先走主窗口的持久化错误入口：除消息外还会挂上「查看诊断 →」，
        提示超时后用户仍知道该去哪查；老窗口没有该方法时退回裸消息。
        """
        try:
            show = getattr(self.mw, "_show_persistence_error_status", None)
            if callable(show):
                show(message, 15000)
                return
            bar = self.mw.statusBar()
            if bar is not None:
                bar.showMessage(message, 15000)
        except Exception:  # noqa: BLE001 - 状态栏不可用时至少留日志
            logger.warning("布局错误无法显示到状态栏：%s", message)

    def _surface_store_error(self) -> bool:
        """store 若记录了读/写失败，贴状态栏并返回 True。

        ``LayoutStore`` 每次操作都重新 ``_load()``，损坏/读失败状态挂在 store
        实例上；这里只在启动恢复与保存失败时把它交给已有状态栏，不新建界面。
        """
        message = getattr(self.store, "last_error", None)
        if not message:
            return False
        self.last_load_error = message
        logger.warning("布局持久化异常：%s", message)
        self._notify_store_error(message)
        return True

    def _store_mtime(self) -> float:
        """layouts.json 的最后修改时间；文件不存在/不可读时返回 0。"""
        try:
            return os.path.getmtime(self.store.path)
        except (OSError, TypeError, AttributeError):
            return 0.0

    def save_state(self) -> bool:
        """落 QSettings（窗口 dock 状态）+ 记录 active 布局名到 layout_store。

        QSettings 每次必写；layout_store 是独立 JSON，旧实现把写盘失败
        ``except: pass`` 静默吞掉 —— 用户切换布局后重启回到旧布局，全程无
        任何提示。现在：失败返回 False 并留 ``last_save_error``；同时在
        QSettings 记时间戳，供 :meth:`restore_state` 判定哪边更新、自动修复。
        """
        s = QSettings("MBDSDR", "Desktop")
        s.setValue("layout_preset", self.current_preset)
        s.setValue("dock_state", self.mw.saveState())
        s.setValue("layout_preset_ts", time.time())
        s.sync()
        self.last_save_error = None
        try:
            ok = self.store.set_active(self.current_preset)
            if ok is False:
                raise OSError("layout_store.set_active 返回 False（原子写失败）")
        except Exception as exc:  # noqa: BLE001
            # store 的 last_error 说明根因（损坏已备份 / 备份失败拒绝写），
            # 比「set_active 返回 False」更能让用户知道该去处理哪个文件。
            self.last_save_error = (
                getattr(self.store, "last_error", None)
                or f"布局名写入 layouts.json 失败（{type(exc).__name__}: {exc}）："
                   "本次布局仍生效，但重启可能回到上一次的布局")
            logger.warning("%s", self.last_save_error)
            self._notify_store_error(self.last_save_error)
            return False
        return True

    def restore_state(self) -> None:
        """从 layout_store 读 active 布局并恢复；QSettings 兜底 + 交叉校验。"""
        s = QSettings("MBDSDR", "Desktop")
        qs_preset = s.value("layout_preset")
        try:
            qs_ts = float(s.value("layout_preset_ts", 0) or 0)
        except (TypeError, ValueError):
            qs_ts = 0.0

        active = None
        try:
            active = self.store.get_active()
        except Exception as exc:  # noqa: BLE001
            logger.debug("活动布局读取失败，按「无活动」处理: %s", exc)
            active = None
        layouts = self.list_layouts()
        if active and active in layouts:
            # QSettings 是「每次必写」的权威通道；JSON 写盘失败时停在旧值。
            # 只有当 QSettings 的时间戳确实比 layouts.json 更新、且两边不一致
            # 时，才判定上次 JSON 写失败：按 QSettings 恢复并顺手回写 JSON。
            # 反之（用户另存布局只写了 JSON）JSON 更新，保持其 active 不被覆盖。
            if (qs_preset in layouts and qs_preset != active and qs_ts > 0
                    and qs_ts > self._store_mtime()):
                logger.warning(
                    "布局状态分叉：QSettings=%r 比 layouts.json(%r) 新，"
                    "判定上次 JSON 写盘失败，按 QSettings 恢复并回写",
                    qs_preset, active)
                active = qs_preset
                try:
                    self.store.set_active(active)
                except Exception:  # noqa: BLE001
                    logger.warning("回写 layouts.json 失败，布局仍按 QSettings 恢复",
                                   exc_info=True)
            self.current_preset = active
        elif qs_preset in layouts:
            self.current_preset = qs_preset
        else:
            self.current_preset = BUILTIN_LAYOUTS[0]
        # 恢复 QMainWindow dock 状态（三栏布局下多数为空，无害）
        state = s.value("dock_state")
        if state is not None:
            try:
                self.mw.restoreState(state)
            except Exception as exc:
                logger.debug("启动恢复停靠状态失败，保持默认骨架: %s", exc)
        # 启动恢复：仅恢复带 data 的用户布局（页签顺序/比例/可见性）。
        # 内置布局不在启动时重跑旧的 strip-dock 构建逻辑（保留三栏默认骨架，
        # 由用户在下拉里手动选择时再走 apply_preset -> _preset_*）。
        data = None
        try:
            data = self.store.get_preset_data(self.current_preset)
        except Exception as exc:  # noqa: BLE001
            logger.debug("启动读取布局数据失败（%s），按无数据处理: %s",
                         self.current_preset, exc)
            data = None
        if data:
            try:
                self.apply_layout_data(data)
            except Exception:  # noqa: BLE001
                logger.warning("启动恢复布局 %s 失败",
                               self.current_preset, exc_info=True)
        # 读盘发生过损坏/读失败：贴到已有状态栏（不新建界面）。
        self._surface_store_error()
