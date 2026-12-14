# SPDX-License-Identifier: MIT
"""
右栏：一根可滚动的纵向长列（SDR++ 侧栏形态）
=============================================

用户 2026-11-10 对着 SDR++ 截图裁决：右栏是「一根竖列、可以滚动」的侧栏，
不是十几个页签一次只显示一个。SDR++ 的左栏就是分组标题 + 展开内容连续堆叠、
滚轮上下扫；这里复刻同一形态：

  * QScrollArea 里纵向堆叠 RightSection（标题可点折叠/展开）
  * 仍然保留 QTabWidget 的最小 API（count/widget/tabText/setCurrentIndex/
    currentChanged/addTab/removeTab/insertTab/tabBar 兼容壳），
    让布局持久化、浮动面板、下拉导航这些既有代码不必分叉成两套。

默认只展开第一节（控制）：其余节折叠成一行标题，看一眼就知道有什么、
点一下展开。全部默认展开会让 19 个面板同时跑数据 tap（ADSB/APRS 轮询等），
既费电又违背「一次只关心一件事」的产品直觉；而且折叠节的 body 不参与
最小宽计算，只展开控制节时整栏才能真的落在 320 宽里（状态面板 4 列网格
的 minimumSizeHint 是 368，一展开就把右栏顶出横向滚动条）。
"""

from __future__ import annotations

import logging
from typing import List, Optional

from PySide6.QtCore import (
    Qt, Signal, QTimer, QRectF, QPoint, QPointF, QEvent,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QMenu, QScrollArea, QSizePolicy, QToolButton,
    QVBoxLayout, QWidget,
)

logger = logging.getLogger(__name__)

try:
    from tokens import tokens as _tokens
except Exception as exc:  # pragma: no cover - 以 desktop 包方式导入时
    logger.debug("tokens 不可用，右栏退回内置配色: %s", exc)
    _tokens = None  # type: ignore

try:  # PySide6 自带 shiboken6；纯静态检查环境下可能没有
    import shiboken6 as _shiboken
except Exception as exc:  # pragma: no cover
    logger.debug("shiboken6 不可用，_alive 退化为「不做存活判定」: %s", exc)
    _shiboken = None  # type: ignore


def _alive(obj) -> bool:
    """Qt 对象在 C++ 侧是否还活着（未被 delete）。

    `_sync_container_height` 是用 ``QTimer.singleShot(0, ...)`` 排队到下一轮事件
    循环执行的延迟回调；排队期间窗口可能已经被关掉、面板可能已经被移除。
    PySide6 仍会把这条排队消息派给 Python 槽，而任何对已删 C++ 对象的属性访问
    都会抛 ``RuntimeError: Internal C++ object already deleted``。

    2026-12-12 全量跑根套件时，正是这条排队回调让「面板销毁」用例判红
    （`_sync_container_height` → ``section.body().layout()``）。错不在那条用例：
    延迟回调必须自己确认对象还活着。
    """
    if obj is None:
        return False
    if _shiboken is None:
        return True
    try:
        return bool(_shiboken.isValid(obj))
    except Exception as exc:  # pragma: no cover - 已删对象上 isValid 也可能抛
        logger.debug("shiboken.isValid 抛异常，按「对象已死」处理: %s", exc)
        return False

#: 节标题的固定行高（像素）。SDR++ 侧栏的分组标题就是一条 24px 的灰字行。
_SECTION_HEADER_H = 24

#: 手风琴记忆的存储键（W48 / D-10）。登记在 desktop/config_schema.py
#: （exposed=False 的内部键），由 DesktopSettings 统一落盘；不再用 QSettings：
#: 后者在 PySide6 6.12 的两参构造器下恒定走 Windows 注册表，测试隔离形同虚设。
_EXPANDED_KEY = "right_column_expanded_section"


def _section_colors() -> dict:
    if _tokens is None:
        return {"text_primary": "#ffffff", "gray_200": "#939393",
                "card_2": "#2b2c2f", "accent": "#919cac"}
    return _tokens().COLORS


class _SectionHeader(QToolButton):
    """节标题行：左对齐标题 + 折叠箭头（展开时左侧一条强调竖线）。

    QToolButton 的文字恒居中，QSS 的 text-align 对 QToolButton 不生效；
    而 SDR++ 侧栏的分组标题是「一行靠左的灰字 + 分隔线」。之前它吃
    ``QToolButton:checked`` 的全局样式，展开态变成一块带边框的亮色大按钮
    ——整栏看起来像被一个控件占满（2026-11-11 实拍）。这里自己画：无边框、
    无圆角、只有悬停时一层极淡底色。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("rightSectionHeader")
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(_SECTION_HEADER_H)
        self.setAttribute(Qt.WA_Hover, True)

    # 悬停/按下都要重画（自定义绘制不经过 QStyle，不会自动刷新）。
    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        c = _section_colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        rect = self.rect()
        expanded = self.isChecked()
        if self.underMouse() or self.isDown():
            bg = QColor(c.get("card_2", "#2b2c2f"))
            bg.setAlpha(150)
            p.fillRect(rect, bg)
        if expanded:
            accent = QColor(c.get("accent", "#919cac"))
            accent.setAlpha(200)
            p.fillRect(QRectF(rect.left(), rect.top() + 5, 2.0,
                              rect.height() - 10), accent)

        f = QFont(self.font())
        f.setPointSize(9)
        f.setBold(True)
        p.setFont(f)
        color = QColor(c.get("text_primary", "#ffffff") if expanded
                       else c.get("gray_200", "#939393"))
        if self.underMouse():
            color = QColor(c.get("text_primary", "#ffffff"))
        p.setPen(QPen(color, 1))
        fm = p.fontMetrics()
        baseline = rect.center().y() + fm.ascent() / 2.0 - 1.0
        arrow = "▾" if expanded else "▸"
        x = rect.left() + 7.0
        p.drawText(QPointF(x, baseline), arrow)
        x += fm.horizontalAdvance(arrow) + 6.0
        text = fm.elidedText(self.text(), Qt.ElideRight,
                             max(0.0, rect.right() - x - 8.0))
        p.drawText(QPointF(x, baseline), text)


class RightSection(QWidget):
    """右栏中的一节：可折叠标题 + 内容体。"""

    #: 展开状态变化。用信号而不是只靠 header.toggled：setCurrentIndex /
    #: setTabText 等程序化路径也会调用 set_expanded，而 set_expanded 会
    #: blockSignals 再 setChecked——toggled 不发，长列就收不到「内容高度变了」。
    expanded_changed = Signal(bool)

    def __init__(self, title: str, body: QWidget, parent: Optional[QWidget] = None,
                 expanded: bool = False):
        super().__init__(parent)
        self._title = str(title)
        self._body = body
        self._expanded = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.header = _SectionHeader(self)
        self.header.toggled.connect(self.set_expanded)
        lay.addWidget(self.header)
        self._line = QFrame(self)
        self._line.setObjectName("rightSectionLine")
        self._line.setFrameShape(QFrame.HLine)
        self._line.setFrameShadow(QFrame.Plain)
        self._line.setFixedHeight(1)
        self._line.setStyleSheet(
            "QFrame#rightSectionLine { border: none;"
            " border-top: 1px solid rgba(255,255,255,0.10); }")
        lay.addWidget(self._line)

        body.setParent(self)
        lay.addWidget(body)
        self.set_expanded(expanded)

    # ------------------------------------------------------------------
    def title(self) -> str:
        return self._title

    def body(self) -> QWidget:
        return self._body

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        changed = self._expanded != expanded
        self._expanded = expanded
        self._body.setVisible(expanded)
        self.header.blockSignals(True)
        self.header.setChecked(expanded)
        self.header.blockSignals(False)
        # 箭头由 _SectionHeader 自己画（▾ 展开 / ▸ 收起），文本只存标题。
        self.header.setText(self._title)
        self._sync_header_accessibility()
        self.header.update()
        # 只在状态真的变化时发信号：setTabText 会为了刷新标题重新调
        # set_expanded(现值)，若无条件 emit，切语言时每改一个标题都会被
        # 手风琴当成「用户展开了这一节」，把别的节全部收起。
        if changed:
            self.expanded_changed.emit(expanded)

    def _sync_header_accessibility(self) -> None:
        """读屏信息跟随展开态（D-10 裁定：accessibleName + checked 一致）。

        QToolButton 是 checkable，``checked`` 已经由 set_expanded 同步；但
        读屏软件念的是 accessibleName/Description——只报标题不报「展开还是
        收起」，用户就得靠试。这里把状态写进 Description，并在标题变化
        （setTabText / 切语言）时一起刷新。
        """
        state = "已展开" if self._expanded else "已收起"
        self.header.setAccessibleName(self._title)
        self.header.setAccessibleDescription(
            f"右栏分组「{self._title}」，{state}。回车或空格切换。")


class _TabBarShim:
    """QTabBar 兼容壳：只为 tabData / hide 这几个既有调用点存在。

    纵向长列没有真正的页签条，但布局持久化与浮动面板用 tabData 存稳定 id，
    这里把这层语义保留下来，避免主窗分叉出「页签模式/长列模式」两套代码。
    """

    def __init__(self, owner: "RightColumn"):
        self._owner = owner

    def tabData(self, index: int):
        return self._owner.tabData(index)

    def setTabData(self, index: int, data) -> None:
        self._owner.setTabData(index, data)

    # 以下在 QTabWidget 时代有意义的调用，在长列里是合法空操作。
    def hide(self) -> None:
        pass

    def show(self) -> None:
        pass

    def setUsesScrollButtons(self, _on: bool) -> None:
        pass

    def setElideMode(self, _mode) -> None:
        pass

    def setExpanding(self, _on: bool) -> None:
        pass


class RightColumn(QScrollArea):
    """可滚动的纵向面板长列（QTabWidget 最小兼容 API）。"""

    currentChanged = Signal(int)
    #: 节的数量、顺序或标题发生变化；外部导航菜单据此同步，避免残留旧动作。
    structureChanged = Signal()

    def __init__(self, parent: Optional[QWidget] = None, settings=None):
        super().__init__(parent)
        #: 配置源：显式注入优先，否则取宿主窗口的 settings（主窗口唯一实例）。
        #: 见 :meth:`_resolved_settings`；都没有时不持久化（纯内存默认）。
        self._settings = settings
        self.setObjectName("rightColumnScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        self._container = QWidget()
        self._container.setObjectName("rightColumnBody")
        self._lay = QVBoxLayout(self._container)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)
        self._lay.addStretch(1)
        self.setWidget(self._container)

        self._sections: List[RightSection] = []
        self._titles: List[str] = []
        self._data: List[object] = []
        self._current = -1
        self._tabbar = _TabBarShim(self)
        # 手风琴（D-10 用户裁定 A）：默认单展开，同一时刻最多一节展开。
        # 「全部展开」是用户显式动作，允许短暂多开，用这个标志绕开互斥。
        self._suspend_accordion = False
        self._restored = False
        # 「全部折叠 / 全部展开」两个显式动作（右键菜单，不做隐藏快捷键）。
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

    # ------------------------------------------------------------------ 注册
    def addTab(self, widget: QWidget, title: str) -> int:
        return self.insertTab(self.count(), widget, title)

    def insertTab(self, index: int, widget: QWidget, title: str) -> int:
        index = max(0, min(int(index), self.count()))
        # 只展开第一节（控制）：折叠节的 body 不参与最小宽计算，
        # 整栏才能落在 320 宽里而不出横向滚动条。
        section = RightSection(title, widget, expanded=(index == 0))
        section.expanded_changed.connect(
            lambda on, s=section: self._on_section_expanded(s, on))
        # 用户点节标题 = 切节（W47）：旧滚动位置对新内容没有意义，先归零。
        # 程序化路径（setCurrentIndex / 跳到分组 / 浮动面板归位）走的是
        # 「展开并滚到目标节」，那条路不能归零，否则目标节被甩到视口外。
        section.header.clicked.connect(
            lambda _checked=False, s=section: self._on_section_clicked(s))
        self._sections.insert(index, section)
        self._titles.insert(index, str(title))
        self._data.insert(index, None)
        self._lay.insertWidget(index, section)
        if index <= self._current:
            self._current += 1
        self.structureChanged.emit()
        return index

    def _sync_container_height(self) -> None:
        """把容器最小高对齐到内容 sizeHint，并让滚动上限真的跟上。

        QScrollArea（widgetResizable）只保证容器不低于 minimumSizeHint；而
        每个面板的 minimumSizeHint 常常远小于 sizeHint（内部 QTextEdit /
        日志区带 stretch），于是一节展开时布局只按最小值分配高度，面板底部
        的控件被裁掉半行——2026-11-11 实拍 AI 面板「显示执行步骤」只剩上半截。
        容器最小高 = 布局 sizeHint 之后，面板拿到它想要的高度，滚动条负责其余。

        三个坑（2026-11-11 实测，展开末节后上限恒 414、`setValue(689)` 只能
        落到 414、末节标题停在视口 y=275）：
          * 布局 sizeHint 有缓存：body 刚显示时各节 layout 没重算，`_lay` 仍
            报旧高度（714），拿它设最小高等于没设——先把每节 layout 失效并
            激活一次，把新展开的内容算进去；
          * 容器被拉高后不会自己重排，各节仍按旧高度挤压（两条各 525 的节
            被压成 275，正文被裁）——显式 resize 到目标高后再激活一次布局；
          * QScrollArea 只在**自己**收到 LayoutRequest 时重算滚动范围，容器的
            minimumHeight 变化传不到它那里，上限就停在旧值——显式补一条事件，
            否则展开末节后末几节永远顶不到视口顶部。
        """
        if not _alive(self) or not _alive(self._container) or not _alive(self._lay):
            # 排队到下一轮事件循环时整栏可能已经被销毁（关窗/移除节）；
            # 继续访问 C++ 对象只会抛 RuntimeError（见 `_alive` 的说明）。
            return
        for section in list(self._sections):
            if not _alive(section):
                continue
            try:
                body = section.body()
            except RuntimeError:
                continue
            if not _alive(body):
                continue
            # 面板内部还有折叠（如设置页 6 组）：只失效节布局不够，节布局会拿
            # body 自己的 layout 缓存（实测设置页 6 组全展开后 body.sizeHint
            # 已是 8726，节高仍停在 1528，右栏不跟着长）。body 布局也失效一次，
            # 高度才真的算进去。
            body_lay = body.layout()
            if body_lay is not None:
                body_lay.invalidate()
                body_lay.activate()
            sec_lay = section.layout()
            if sec_lay is not None:
                sec_lay.invalidate()
                sec_lay.activate()
        lay = self._lay
        lay.invalidate()
        lay.activate()
        target = lay.sizeHint().height()
        if abs(self._container.minimumHeight() - target) >= 2:
            self._container.setMinimumHeight(target)
        # 容器拉高/压矮后重排一次：只改 minimumHeight 时布局仍按旧高度分配。
        self._container.resize(self._container.width(),
                               max(target, self.viewport().height()))
        lay.invalidate()
        lay.activate()
        # QScrollArea 不监听容器的 LayoutRequest（中间隔着 viewport），显式通知。
        QApplication.sendEvent(self, QEvent(QEvent.LayoutRequest))

    def moveTab(self, from_index: int, to_index: int) -> None:
        """移动整个 section，不像 QTabWidget 重建那样拆出 body。

        布局恢复会按保存顺序逐项搬移；当前节跟随同一控件，避免用户正在看的
        面板在重排后突然切到另一节。
        """
        if (not 0 <= from_index < len(self._sections)
                or not 0 <= to_index < len(self._sections)
                or from_index == to_index):
            return
        current_section = (None if self._current == -1
                           else self._sections[self._current])
        previous_current = self._current
        section = self._sections.pop(from_index)
        title = self._titles.pop(from_index)
        data = self._data.pop(from_index)
        self._sections.insert(to_index, section)
        self._titles.insert(to_index, title)
        self._data.insert(to_index, data)
        self._lay.removeWidget(section)
        self._lay.insertWidget(to_index, section)
        self._current = (-1 if current_section is None
                         else self._sections.index(current_section))
        if self._current != previous_current:
            self.currentChanged.emit(self._current)
        self.structureChanged.emit()
        QTimer.singleShot(0, self._sync_container_height)

    def removeTab(self, index: int) -> None:
        if not (0 <= index < len(self._sections)):
            return
        section = self._sections.pop(index)
        self._titles.pop(index)
        self._data.pop(index)
        body = section.body()
        # 与 QTabWidget.removeTab 同语义：只脱管，不删控件（可能被浮动窗接管）
        body.setParent(None)
        self._lay.removeWidget(section)
        section.setParent(None)
        section.hide()
        if index == self._current:
            self._current = (min(index, self.count() - 1)
                             if self.count() else -1)
        elif index < self._current:
            self._current -= 1
        self.structureChanged.emit()
        QTimer.singleShot(0, self._sync_container_height)

    # ------------------------------------------------------------------ 查询
    def count(self) -> int:
        return len(self._sections)

    def widget(self, index: int) -> Optional[QWidget]:
        if 0 <= index < len(self._sections):
            return self._sections[index].body()
        return None

    def tabText(self, index: int) -> str:
        if 0 <= index < len(self._titles):
            return self._titles[index]
        return ""

    def setTabText(self, index: int, text: str) -> None:
        if not (0 <= index < len(self._sections)):
            return
        self._titles[index] = str(text)
        self._sections[index]._title = str(text)
        self._sections[index].set_expanded(
            self._sections[index].is_expanded())
        self.structureChanged.emit()

    def tabData(self, index: int):
        if 0 <= index < len(self._data):
            return self._data[index]
        return None

    def setTabData(self, index: int, data) -> None:
        if 0 <= index < len(self._data):
            self._data[index] = data

    def tabBar(self) -> _TabBarShim:
        return self._tabbar

    def setTabVisible(self, index: int, visible: bool) -> None:
        """面板菜单勾选：整节显示/隐藏（不删控件，可随时再开）。"""
        if 0 <= index < len(self._sections):
            self._sections[index].setVisible(bool(visible))
            if not visible and index == self._current:
                self.setCurrentIndex(-1)
            QTimer.singleShot(0, self._sync_container_height)

    def isTabVisible(self, index: int) -> bool:
        if 0 <= index < len(self._sections):
            return not self._sections[index].isHidden()
        return False

    # ------------------------------------------------------------------ 导航
    def currentIndex(self) -> int:
        return self._current

    def scroll_to_top(self) -> None:
        """把纵向滚动位置复位到 0（W47「回到顶部」的行为入口）。"""
        self.verticalScrollBar().setValue(0)

    def _on_section_clicked(self, section: "RightSection") -> None:
        """用户点了节标题（切节）→ 滚动位置归零。

        改前实测（HEAD）：滚到第 6 节后点标题，滚动条停在原值
        （gap-right-column #4，最坏 10,149 px，目标标题直接被切在视口外）。
        这里只复位滚动位置，不动任何尺寸/颜色/分组顺序。
        """
        if section not in self._sections:
            return
        self.scroll_to_top()

    # ------------------------------------------------------- 手风琴（W48 / D-10）
    def _on_section_expanded(self, section: "RightSection", expanded: bool) -> None:
        """展开互斥：同一时刻最多一节展开（D-10 用户裁定 A）。

        用户 2026-11-11 裁定：默认单展开，展开第二节时第一节自动收起；
        「全部折叠 / 全部展开」是仅有的两个显式动作，不做 Ctrl 叠加这类
        隐藏交互；展开状态跨会话记住上次那一节。
        """
        if expanded and not self._suspend_accordion:
            for other in self._sections:
                if other is not section and other.is_expanded():
                    other.set_expanded(False)
            self._remember_expanded(section)
        # 几何要在手风琴收起其它节之后才算得准，等一帧。
        QTimer.singleShot(0, self._sync_container_height)

    def _section_key(self, index: int) -> str:
        """节的稳定身份：优先 tabData（面板 id），没有就用标题。

        不用下标：右栏增删节（面板菜单开关）后下标会漂，记住的节会错位。
        也不用译文兜底成唯一身份——tabData 由 main_window 按 attr_name 写入，
        语言切换不变。
        """
        data = self.tabData(index)
        if isinstance(data, str) and data:
            return data
        return self.tabText(index)

    def _remember_expanded(self, section: "RightSection") -> None:
        """把「当前展开的是哪一节」写进设置（W48 / D-10）。

        键登记在 config_schema.py（exposed=False）：走 DesktopSettings 的
        防抖落盘与校验，不再用 QSettings 另开一套存储。全部折叠是临时查看
        动作，不写入记忆——记住的是「上次展开的节」，不是「上次全关」。
        """
        try:
            index = self._sections.index(section)
        except ValueError:
            return
        settings = self._resolved_settings()
        if settings is None:
            return
        settings.set(_EXPANDED_KEY, self._section_key(index))

    def _resolved_settings(self):
        """显式注入优先；否则取宿主（主窗口）的 settings 实例。

        主窗口在构建右栏之前就 ``self.settings = DesktopSettings.load()``，
        这里读的是同一个实例（内存值即时可见，不依赖 500ms 防抖落盘）。
        """
        if self._settings is not None:
            return self._settings
        return getattr(self.window(), "settings", None)

    def _restore_expanded(self) -> None:
        """跨会话恢复上次展开的那一节（用户 2026-11-11 裁定）。

        坏值口径：设置里是空白、类型不可读、或指向已不存在的节（面板菜单
        关过某个面板 / 旧版本 id）时，**只展开首节**——绝不因为一个坏字符串
        把整列 20 节全展开，也不静默全折叠让用户以为面板丢了。
        """
        settings = self._resolved_settings()
        if settings is None or self.count() == 0:
            return
        want = settings.get(_EXPANDED_KEY)
        want = "" if want is None else str(want).strip()
        target = -1
        if want:
            for index in range(self.count()):
                if self._section_key(index) == want:
                    target = index
                    break
        if target < 0:
            target = 0
        # 恢复也要绕过手风琴互斥：先收其它节再展开目标，避免两次记忆写入。
        self._suspend_accordion = True
        try:
            for index, section in enumerate(self._sections):
                section.set_expanded(index == target)
        finally:
            self._suspend_accordion = False
        self._sync_container_height()

    def showEvent(self, event):
        super().showEvent(event)
        # 只在首次显示时恢复：此后再 show 不应把用户当前的选择改掉。
        if not self._restored:
            self._restored = True
            if self._current < 0:
                self._restore_expanded()

    def _show_context_menu(self, pos) -> None:
        """右键：两个显式动作——全部折叠 / 全部展开（不做隐藏快捷键）。"""
        menu = QMenu(self)
        expand_act = menu.addAction("全部展开")
        collapse_act = menu.addAction("全部折叠")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen is expand_act:
            self.expand_all(True)
        elif chosen is collapse_act:
            self.expand_all(False)

    def setCurrentIndex(self, index: int) -> None:
        if index == -1:
            # QTabWidget 的 -1 表示无当前页；长列初始也是这个状态。
            changed = self._current != -1
            self._current = -1
            if changed:
                self.currentChanged.emit(-1)
            return
        if not (0 <= index < len(self._sections)):
            return
        section = self._sections[index]
        section.set_expanded(True)
        changed = index != self._current
        self._current = index
        # 先同步激活布局并滚到目标节：即使用户点的是当前节（重复跳转），
        # 也必须立刻回到该节顶部并给出可观察反馈。随后一帧再移交焦点、
        # 校准展开后的滚动上限；焦点造成的滚动会被 _reveal_section 纠正。
        self._reveal_section(section)
        # 一帧后再移交焦点/校准滚动：排队期间窗口可能已关、节可能已被移走，
        # 因此两个回调都先自检对象是否还活着（同 `_sync_container_height`）。
        QTimer.singleShot(
            0, lambda s=section: _alive(s) and self._focus_section(s))
        QTimer.singleShot(
            0, lambda s=section: _alive(s) and self._reveal_section(s))
        if changed:
            self.currentChanged.emit(index)

    def _first_focusable_in(self, root: QWidget) -> Optional[QWidget]:
        """``root`` 子树里按焦点链顺序的第一颗可聚焦控件。

        沿整圈找、不「遇到非子树控件就停」：主窗口重建 Tab 顺序后，
        子树在焦点环里可能与别的控件交错（这是为了让底坞排在整条右栏
        之后的代价），早停会把「有控件」误判成「没有」。
        """
        members = set(root.findChildren(QWidget))
        if not members:
            return None
        w = root.nextInFocusChain()
        for _ in range(20000):
            if w is None or w is root:
                break
            if (w in members and w.isVisible() and w.isEnabled()
                    and (w.focusPolicy() & Qt.TabFocus)):
                return w
            w = w.nextInFocusChain()
        return None

    def _focus_section(self, section: "RightSection") -> None:
        """程序化跳节后把键盘焦点移交到目标节（普查「中 10」）。

        只做纯逻辑移交，不碰绘制：目标控件是节内第一个可聚焦子控件
        （标准控件自己会画焦点框）；节里没有可聚焦控件时退回节标题。
        不因此修改 ``_SectionHeader.paintEvent`` —— 焦点可见性属于视觉，
        仍归 FZ-04。

        例外：焦点已经在目标节内时**不抢**。AI 提问路径会先把文本灌进
        ``ai_panel.input_field`` 并 setFocus，再调 ``_show_right_tab_of``；
        这里若无条件 setFocus，会把光标从输入框拽到节里第一个控件。
        """
        if not self.isVisible():
            return
        current = QApplication.focusWidget()
        if current is not None and (current is section
                                    or section.isAncestorOf(current)):
            return
        target = None
        if section.is_expanded():
            target = self._first_focusable_in(section.body())
        (target or section.header).setFocus(Qt.OtherFocusReason)

    def _reveal_section(self, section: "RightSection", _attempt: int = 0) -> None:
        """程序化跳转的落点：把该节标题顶到视口顶部（W46 / P1-01）。

        `ensureWidgetVisible(s, 0, 8)` 只做「最小滚动」，实测两处失真
        （真 MainWindow、1366×768、视口 562）：
          * 目标节已经在视口里露出一条边时它一帧都不动 → 跳「控制」后
            标题 y=−281，被切在视口上方；
          * 目标节比视口高时它只把标题压到视口**底边** → y=529/562，
            正文全在视口外，等于跳过去只看到一条标题。
        这里直接按标题的内容坐标设滚动值（超上限贴底），跳完标题完整可见。
        滚动上限要等容器 resize 事件处理完才变大，首帧可能还没跟上，这时
        下一帧再补一次（最多补 2 次）。
        """
        if not _alive(self) or not _alive(section) or not _alive(self._container):
            # 首帧之后的重试是排队执行的：那时整栏/该节可能已经不在了
            # （关窗、移除节）。见 `_alive` 的说明。
            return
        self._sync_container_height()
        lay = self._container.layout()
        if lay is not None:
            lay.activate()
        bar = self.verticalScrollBar()
        y = int(section.mapTo(self._container, QPoint(0, 0)).y())
        bar.setValue(max(0, y))
        if _attempt < 2 and bar.maximum() < y:
            QTimer.singleShot(
                0, lambda s=section, n=_attempt + 1: self._reveal_section(s, n))

    # ------------------------------------------------------------------ 折叠
    def expand_all(self, expanded: bool = True) -> None:
        """两个显式动作之一：全部展开 / 全部折叠（W48）。

        这是用户主动要求的多开，不在手风琴互斥范围内——用 _suspend_accordion
        绕开 `_on_section_expanded`，否则每展开一节就把前一节收起，最终只剩
        最后一节，按钮等于没反应。全部折叠后同样同步一次容器高度，滚动上限
        随之变小。
        """
        self._suspend_accordion = True
        try:
            for section in self._sections:
                section.set_expanded(bool(expanded))
        finally:
            self._suspend_accordion = False
        self._sync_container_height()
