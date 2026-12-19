# SPDX-License-Identifier: MIT
"""
MBDSDR 新时空差异化面板
==========================

把三块能力整合进一个 QWidget：

  1. AMR 实时调制识别 —— 大字号显示当前调制方式、置信度进度条、
     带宽 / 峰数 / SNR / 中心偏移一行指标；外部通过
     :meth:`NewSpacetimePanel.update_iq` 喂 IQ，或
     :meth:`NewSpacetimePanel.update_amr_result` 直接给结果。
  2. 卫星过境时间线 + 授时 —— 授时状态行（GNSS/NTP/未同步，颜色区分）、
     观测站经纬度/海拔输入框（不预设任何城市坐标）、"刷新过境"按钮同步拉
     TLE 并计算未来过境；过境表格列出升起/中天/落下/最大仰角/持续/多普勒。
  3. 频率-轨道关系图 —— 自绘 QWidget 散点图：X 轨道高度(km)，
     Y 下行频率(MHz)，每颗卫星一个点并标注名称。

设计约束（硬红线）：
- 原生 PySide6，图表全部自绘，不引入 matplotlib / pyqtgraph。
- 构造函数不联网、不连硬件、不做任何阻塞调用，offscreen 可秒级实例化。
- 观测站坐标由用户 / GNSS 填入，绝不硬编码任何城市。
- 面板本身不主动拉 IQ；"开始分析"只是一个状态标记。
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import datetime, timezone
from typing import List, Optional

import numpy as np

logger = logging.getLogger(__name__)

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QSize, Signal
from PySide6.QtGui import (
    QPainter, QPen, QBrush, QColor, QPalette, QFont,
)
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox, QLabel,
    QDoubleSpinBox, QPushButton, QProgressBar, QTableWidget,
    QTableWidgetItem, QHeaderView, QSizePolicy, QLineEdit,
)

# ---------------------------------------------------------------------------
# 后端模块导入（兼容从仓库根 / desktop/ 两种方式运行）
# ---------------------------------------------------------------------------
try:
    from mbdsdr_ai.new_spacetime_tle import (
        TLEManager, TLEEntry, DEFAULT_SATELLITES,
    )
    from mbdsdr_ai.new_spacetime_amr import (
        AMRStreamAnalyzer, AMRStreamResult,
    )
    from mbdsdr_ai.new_spacetime_timeline import (
        TimelineEngine, SatellitePass, PassPoint,
        TimeSyncStatus, FreqOrbitPoint,
    )
except ImportError:  # pragma: no cover - 直接以脚本方式运行时
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from mbdsdr_ai.new_spacetime_tle import (  # type: ignore
        TLEManager, TLEEntry, DEFAULT_SATELLITES,
    )
    from mbdsdr_ai.new_spacetime_amr import (  # type: ignore
        AMRStreamAnalyzer, AMRStreamResult,
    )
    from mbdsdr_ai.new_spacetime_timeline import (  # type: ignore
        TimelineEngine, SatellitePass, PassPoint,
        TimeSyncStatus, FreqOrbitPoint,
    )

# 带宽读数唯一口径（≥1 kHz 一位小数 kHz，≥1 MHz 三位小数 MHz）。
from readouts import format_bandwidth_hz  # noqa: E402

# 采样步长引用 sat_passes 的单一事实源（不在本面板另写 60/2 之类字面量）。
from mbdsdr_ai.sat_passes import PASS_COARSE_STEP_S, grid_manifest  # noqa: E402


# 以包方式从仓库根 import（如 import desktop.new_spacetime_panel）时本目录不在
# sys.path 上，把 desktop/ 补进去，保证 tokens 等兄弟模块可解析（与 main.py 一致）。
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from tokens import tokens; from themes import qss_font_size

# 过境筛选门只从 settings 读取（与天空图同一组入口，见 docs/settings-inventory.md）。
try:
    from settings import (
        PASS_LOW_ELEVATION_FLOOR_DEG,
        effective_pass_min_elevation_deg,
        effective_pass_visibility_gate_deg,
        effective_pass_window_hours,
        effective_show_low_elevation_passes,
    )
except ImportError:  # pragma: no cover - 兼容 desktop 目录直接上 sys.path
    from .settings import (  # type: ignore
        PASS_LOW_ELEVATION_FLOOR_DEG,
        effective_pass_min_elevation_deg,
        effective_pass_visibility_gate_deg,
        effective_pass_window_hours,
        effective_show_low_elevation_passes,
    )

# 站址只读口径：显式 (0,0)/海上坐标照常算，但必须把 warning 展示给用户。
from mbdsdr_ai.station import station_from_user, trust_for_calculation  # noqa: E402

# ---------------------------------------------------------------------------
# 配色：一律从 tokens 的深色语义色取（CarWith dark）
# ---------------------------------------------------------------------------
# 历史：本面板 2026-10 是浅色主题写的（米白卡片 + 深灰字），整机换深色后
# 整块面板变成一张白纸戳在右栏里；卡片内还混着写死的黑底徽章。现在统一
# 映射到深色语义色，图表（网格/轴字/散点）与 QSS 用同一组常量。
_t = tokens()
COLOR_CARD = _t.COLORS["card_1"]           # 卡片
COLOR_TEXT = _t.COLORS["gray_100"]         # 文字主色
COLOR_TEXT_SEC = _t.COLORS["gray_200"]     # 文字次色
COLOR_BORDER = _t.COLORS["gray_400"]       # 边框/网格
COLOR_PRIMARY = _t.COLORS["accent"]        # 强调
COLOR_SUCCESS = _t.COLORS["success"]       # 同步 / 成功
COLOR_DANGER = _t.COLORS["danger"]         # 未同步 / 警示

_NO_SIGNAL_TEXT = "未检测到信号"
_NO_OBSERVER_HINT = (
    "未设置观测地点：点上方「更改地点…」搜索城市、地图点选或手填经纬度")
_NA = "--"


class _SortKeyItem(QTableWidgetItem):
    """按 UserRole 排序键比较的表格项。

    过境表左列是「卫星名\\n升起→中天→落下」混排文本，按字面排序会得到字母序
    而不是过境时间序；右列「45.0°\\n12.0 分」同理。排序键统一走 UserRole。
    """

    def __lt__(self, other) -> bool:  # noqa: D105 - Qt 排序钩子
        mine = self.data(Qt.UserRole)
        theirs = other.data(Qt.UserRole)
        if mine is None or theirs is None:
            return QTableWidgetItem.__lt__(self, other)
        try:
            return mine < theirs
        except TypeError:
            return QTableWidgetItem.__lt__(self, other)


# ===========================================================================
# 区域 3：频率-轨道关系自绘散点图
# ===========================================================================
class FreqOrbitChart(QWidget):
    """X=轨道高度(km)，Y=下行频率(MHz) 的自绘散点图。

    纯 QPainter 绘制，不依赖任何第三方绘图库。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("freqOrbitChart")
        self._points: List[FreqOrbitPoint] = []
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # 卡片白底，保证独立实例化时背景正确
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(QPalette.Window, QColor(COLOR_CARD))
        self.setPalette(pal)

    def sizeHint(self) -> QSize:  # noqa: D401 - Qt 虚函数
        return QSize(360, 220)

    def set_data(self, points: Optional[List[FreqOrbitPoint]]) -> None:
        """设置散点数据并触发重绘。None 视作空。"""
        self._points = list(points or [])
        self.update()

    def plottable_points(self) -> List[FreqOrbitPoint]:
        """可绘制的点：频率未知（``None``）的不进入绘制循环。

        未知频率不是 0 MHz；若照画会落在 Y=0 的坐标 0 处，与真实频点混淆。
        """
        return [p for p in self._points if p.frequency_mhz is not None]

    def has_data(self) -> bool:
        return len(self.plottable_points()) > 0

    # ------------------------------------------------------------------
    def _draw_empty_frame(self, painter: QPainter) -> None:
        """空态骨架：极淡的绘图区 + 5×5 网格 + 轴名。

        只画「这里是一张图」的几何，不画任何假数据点。
        """
        plot = self.rect().adjusted(48, 18, -16, -30)
        if plot.width() < 20 or plot.height() < 20:
            return
        faint = QColor(COLOR_BORDER)
        faint.setAlpha(40)
        pen = QPen(faint)
        pen.setWidth(1)
        painter.setPen(pen)
        painter.drawRect(plot)
        for i in range(1, 5):
            gx = plot.left() + plot.width() * i / 5.0
            painter.drawLine(QPointF(gx, plot.top()), QPointF(gx, plot.bottom()))
            gy = plot.top() + plot.height() * i / 5.0
            painter.drawLine(QPointF(plot.left(), gy), QPointF(plot.right(), gy))

        # 轴名是正文级信息，不是水印：旧实现 setAlpha(60) 把 gray_200 压到
        # 1.45:1（对 card_1），空图时「轨道高度 / MHz」等于没写。次色全不透明。
        painter.setPen(QColor(COLOR_TEXT_SEC))
        f = painter.font()
        f.setPointSize(8)
        painter.setFont(f)
        painter.drawText(QRectF(plot.left(), plot.bottom() + 18,
                                plot.width(), 16),
                         Qt.AlignHCenter | Qt.AlignTop, "轨道高度 (km)")
        painter.drawText(QRectF(plot.left() - 44, plot.top() - 2, 40, 16),
                         Qt.AlignRight | Qt.AlignVCenter, "MHz")

    def paintEvent(self, event):  # noqa: D401 - Qt 虚函数
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(COLOR_CARD))

        points = self.plottable_points()
        # 无数据：先画一层极淡的坐标骨架，再写清「为什么空、下一步做什么」。
        # 284px 高的纯黑卡片读起来像渲染坏了——和瀑布空态同一口径。
        if not points:
            self._draw_empty_frame(painter)
            if self._points:
                title = "暂无频率数据"
                hint = "已算到过境，但没有可用的下行频率"
            else:
                title = "暂无过境数据"
                hint = "设好观测站后点「刷新过境」，按 TLE 计算未来过境"
            f = painter.font()
            f.setPointSize(9)
            painter.setFont(f)
            painter.setPen(QColor(COLOR_TEXT_SEC))
            painter.drawText(self.rect().adjusted(0, -12, 0, -12),
                             Qt.AlignCenter, title)
            f.setPointSize(8)
            painter.setFont(f)
            painter.setPen(QColor(COLOR_TEXT_SEC))
            painter.drawText(self.rect().adjusted(12, 14, -12, 14),
                             Qt.AlignHCenter | Qt.AlignVCenter, hint)
            painter.end()
            return

        # 绘图区边距
        left, top, right, bottom = 48, 18, 16, 30
        plot = self.rect().adjusted(left, top, -right, -bottom)
        if plot.width() < 20 or plot.height() < 20:
            painter.end()
            return

        xs = [p.altitude_km for p in points]
        ys = [p.frequency_mhz for p in points]
        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)
        # 防止零范围除零
        if xmax - xmin < 1e-6:
            xmax = xmin + 1.0
        if ymax - ymin < 1e-6:
            ymax = ymin + 1.0
        xpad = (xmax - xmin) * 0.08
        ypad = (ymax - ymin) * 0.12
        xmin -= xpad
        xmax += xpad
        ymin -= ypad
        ymax += ypad

        def sx(x: float) -> float:
            return plot.left() + (x - xmin) / (xmax - xmin) * plot.width()

        def sy(y: float) -> float:
            return plot.bottom() - (y - ymin) / (ymax - ymin) * plot.height()

        # 网格 + 边框（#C8C0B4）
        grid_pen = QPen(QColor(COLOR_BORDER))
        grid_pen.setWidth(1)
        painter.setPen(grid_pen)
        painter.drawRect(plot)
        for i in range(1, 5):
            gx = plot.left() + plot.width() * i / 5.0
            painter.drawLine(QPointF(gx, plot.top()), QPointF(gx, plot.bottom()))
            gy = plot.top() + plot.height() * i / 5.0
            painter.drawLine(QPointF(plot.left(), gy), QPointF(plot.right(), gy))

        # 坐标轴刻度文字（#5B7B8C）
        text_pen = QPen(QColor(COLOR_TEXT))
        painter.setPen(text_pen)
        tick_font = painter.font()
        tick_font.setPointSize(8)
        painter.setFont(tick_font)
        painter.drawText(QRectF(plot.left() - 44, plot.top() - 2, 40, 16),
                         Qt.AlignRight | Qt.AlignVCenter, f"{ymax:.0f}")
        painter.drawText(QRectF(plot.left() - 44, plot.bottom() - 14, 40, 16),
                         Qt.AlignRight | Qt.AlignVCenter, f"{ymin:.0f}")
        painter.drawText(QRectF(plot.left(), plot.bottom() + 3, 70, 16),
                         Qt.AlignLeft | Qt.AlignTop, f"{xmin:.0f} km")
        painter.drawText(QRectF(plot.right() - 70, plot.bottom() + 3, 70, 16),
                         Qt.AlignRight | Qt.AlignTop, f"{xmax:.0f} km")
        painter.drawText(QRectF(plot.left(), plot.bottom() + 18, plot.width(), 16),
                         Qt.AlignHCenter | Qt.AlignTop, "轨道高度 (km)")

        # 数据点（#C4845C）
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor(COLOR_PRIMARY)))
        r = 5.0
        for p in points:
            cx, cy = sx(p.altitude_km), sy(p.frequency_mhz)
            painter.drawEllipse(QPointF(cx, cy), r, r)

        # 点标注名称（#5B7B8C）
        painter.setPen(text_pen)
        for p in points:
            cx, cy = sx(p.altitude_km), sy(p.frequency_mhz)
            painter.drawText(QRectF(cx + 8, cy - 9, 110, 16),
                             Qt.AlignLeft | Qt.AlignVCenter, p.name)

        painter.end()


# ===========================================================================
# 主面板
# ===========================================================================
class NewSpacetimePanel(QWidget):
    #: 用户点「更改地点…」：主窗据此打开地点面板（本面板不自己改站址）
    change_location_requested = Signal()
    """新时空差异化面板：AMR 调制识别 + 卫星过境时间线/授时 + 频率-轨道图。"""

    # 后台刷新结果回到 GUI 线程（显式排队：worker 是普通 Python 线程，直接
    # 调 GUI 会踩 Qt 的线程亲和性规则）。
    refresh_finished = Signal(object)

    def __init__(self, parent: Optional[QWidget] = None, settings=None):
        super().__init__(parent)
        self.setObjectName("newSpacetimePanel")

        # 过境筛选的读取入口（DesktopSettings / dict）；None 时用 schema 默认值。
        self._settings = settings
        # 最近一次刷新实际使用的门（_populate_passes 标注低仰角用）
        self._pass_min_elevation_deg = effective_pass_min_elevation_deg(settings)
        self._pass_visibility_gate_deg = effective_pass_visibility_gate_deg(settings)
        self._pass_show_low = effective_show_low_elevation_passes(settings)
        self._pass_window_hours = effective_pass_window_hours(settings)

        # 已加载的过境（筛选只在显示层隐藏行，不丢原始数据，也不重算过境）
        self._passes: List[SatellitePass] = []
        # 行点击定位命中的过境（供宿主/测试读取）
        self._located_pass: Optional[SatellitePass] = None
        # 倒计时时钟可注入：TimelineEngine 的 rise_time 是 tz-aware UTC，
        # 这里同口径；测试注入固定 now（naive/aware 都支持）。
        self._clock = lambda: datetime.now(timezone.utc)

        # 后端引擎（纯对象，构造不联网）
        self._tle_mgr = TLEManager()
        self._engine = TimelineEngine()
        self._analyzer = AMRStreamAnalyzer()

        self._analyzing = False
        self._gnss_nmea: Optional[str] = None
        # 过境刷新：网络在后台线程，重入保护 + 按钮显式「更新中…」。
        self._refreshing = False
        self._refresh_thread: Optional[threading.Thread] = None
        self.refresh_finished.connect(self._on_refresh_result,
                                      Qt.QueuedConnection)
        # 观测站「是否已配置」用显式状态位，不用坐标值当哨兵：
        # (0,0) 是几内亚湾的真实坐标，必须能正常算过境。None/False = 未配置。
        self._observer_configured = False
        # 站址缓存：由主窗 set_observer 推送。本面板**不再持有可编辑的
        # 坐标控件**——那三个 SpinBox 曾让它成为第二个写入口（填了只影响
        # 本面板过境，天空图不动），见 docs/COORDINATION.md 2026-11-09。
        self._observer_lat: Optional[float] = None
        self._observer_lon: Optional[float] = None
        self._observer_alt_km: float = 0.0

        self._build_ui()
        self._apply_styles()

        # 可选：每 60s 本地刷新授时状态（try_ntp=False，不阻塞网络）。
        # 定时器首次触发在 60s 后，构造函数本身不做任何网络调用。
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(60_000)
        self._sync_timer.timeout.connect(self._refresh_time_sync_local)
        self._sync_timer.start()

        # 「下一次过境」倒计时：1 Hz 只更新一条标签（不逐行铺）；无过境时回调
        # 直接收起标签，构造期不做任何计算。
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._update_next_pass_countdown)
        self._countdown_timer.start()

    def showEvent(self, event):  # noqa: N802 - Qt 命名
        """回到可见时恢复两个定时器，并立即刷一遍，避免等下一拍。"""
        super().showEvent(event)
        if not self._sync_timer.isActive():
            self._sync_timer.start()
        if not self._countdown_timer.isActive():
            self._countdown_timer.start()
        self._refresh_time_sync_local()
        self._update_next_pass_countdown()

    def hideEvent(self, event):  # noqa: N802 - Qt 命名
        """面板收起就停表：60s 授时刷新与 1Hz 倒计时不为看不见的界面烧 CPU。"""
        self._sync_timer.stop()
        self._countdown_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        root.addWidget(self._build_amr_section())
        root.addWidget(self._build_timeline_section())
        root.addWidget(self._build_freq_orbit_section())
        root.addStretch(1)

    # ---- 区域 1：AMR 实时调制识别 ----
    def _build_amr_section(self) -> QGroupBox:
        box = QGroupBox("AMR 实时调制识别")
        box.setObjectName("amrGroup")
        lay = QVBoxLayout(box)
        lay.setSpacing(6)

        # 大字号当前调制方式
        self.amr_mod_label = QLabel(_NO_SIGNAL_TEXT)
        self.amr_mod_label.setObjectName("amrModLabel")
        self.amr_mod_label.setAlignment(Qt.AlignCenter)
        self.amr_mod_label.setStyleSheet(
            f"font-size: {qss_font_size(20)}; font-weight: 700; color: {COLOR_TEXT_SEC};"
            f"padding: 6px;")
        lay.addWidget(self.amr_mod_label)

        # 置信度进度条
        self.amr_conf_bar = QProgressBar()
        self.amr_conf_bar.setRange(0, 100)
        self.amr_conf_bar.setValue(0)
        self.amr_conf_bar.setFormat("置信度 %p%")
        lay.addWidget(self.amr_conf_bar)

        # 一行指标：带宽 / 峰数 / SNR / 中心偏移
        metric_row = QHBoxLayout()
        self.bw_label = self._make_metric("带宽", _NA, metric_row)
        self.peak_label = self._make_metric("峰数", _NA, metric_row)
        self.snr_label = self._make_metric("SNR", _NA, metric_row)
        self.offset_label = self._make_metric("中心偏移", _NA, metric_row)
        lay.addLayout(metric_row)

        # 开始分析按钮（仅置标记，不拉 IQ）
        self.amr_start_btn = QPushButton("开始分析")
        self.amr_start_btn.setCheckable(True)
        self.amr_start_btn.toggled.connect(self._on_amr_toggled)
        lay.addWidget(self.amr_start_btn)

        return box

    @staticmethod
    def _make_metric(caption: str, value: str, row: QHBoxLayout) -> QLabel:
        cap = QLabel(f"{caption}:")
        cap.setStyleSheet(f"color: {COLOR_TEXT_SEC};")
        val = QLabel(value)
        val.setStyleSheet(f"color: {COLOR_TEXT}; font-weight: 600;")
        wrap = QWidget()
        wl = QHBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(cap)
        wl.addWidget(val)
        row.addWidget(wrap)
        return val

    # ---- 区域 2：卫星过境时间线 + 授时 ----
    def _build_timeline_section(self) -> QGroupBox:
        box = QGroupBox("卫星过境时间线 + 授时")
        box.setObjectName("timelineGroup")
        lay = QVBoxLayout(box)
        lay.setSpacing(6)

        # 授时状态行
        self.time_sync_label = QLabel("未同步")
        self.time_sync_label.setObjectName("timeSyncLabel")
        self.time_sync_label.setStyleSheet(
            f"color: {COLOR_DANGER}; font-weight: 600;")
        lay.addWidget(self.time_sync_label)

        # 观测站坐标：**只读**。以前这里是三个 SpinBox，填了只改本面板的
        # 过境计算，主天空图纹丝不动（set_observer 全仓零调用）——等于两个
        # 站址。现在唯一写入口在主窗 set_observer_site()，这里只显示 + 跳转。
        obs_form = QFormLayout()
        self.observer_label = QLabel("未设置")
        self.observer_label.setWordWrap(True)
        self.observer_label.setObjectName("spacetimeObserverLabel")
        self.change_location_btn = QPushButton("更改地点…")
        self.change_location_btn.setToolTip(
            "打开地点面板：搜索城市 / 地图点选 / 手填经纬度"
            "（改完天空、过境、ADS-B 同步）")
        self.change_location_btn.clicked.connect(
            lambda: self.change_location_requested.emit())
        obs_row = QHBoxLayout()
        obs_row.setContentsMargins(0, 0, 0, 0)
        obs_row.addWidget(self.observer_label, 1)
        obs_row.addWidget(self.change_location_btn, 0)
        obs_form.addRow("观测站:", obs_row)
        lay.addLayout(obs_form)

        # 刷新过境按钮
        self.refresh_btn = QPushButton("刷新过境")
        self.refresh_btn.clicked.connect(self.refresh_passes_async)
        lay.addWidget(self.refresh_btn)

        # 筛选口径明示：低于峰值门的过境不会出现在表里（用户必须能看见这条规则）
        self.passes_filter_label = QLabel(
            self._pass_filter_text(self._pass_min_elevation_deg,
                                   self._pass_show_low,
                                   self._pass_window_hours))
        self.passes_filter_label.setObjectName("hintLabel")
        self.passes_filter_label.setWordWrap(True)
        lay.addWidget(self.passes_filter_label)

        # 显示层筛选：只过滤已算出的行（卫星名 / 时刻），不重新算过境、不联网。
        # 无输入时行为与改前一致；输入不匹配时由 _apply_passes_filter 给明确文案。
        self.passes_filter_edit = QLineEdit()
        self.passes_filter_edit.setObjectName("passesFilterEdit")
        self.passes_filter_edit.setPlaceholderText("筛选卫星名或时刻…")
        self.passes_filter_edit.setClearButtonEnabled(True)
        self.passes_filter_edit.textChanged.connect(self._apply_passes_filter)
        lay.addWidget(self.passes_filter_edit)

        # 过境表格：右栏只有 ~300px 宽，7 列曾在屏上挤成「卫(U / 升起(U /
        # 大仰 仪」——表头与单元格都被横向硬切，数字读不出来。改成两行一行的
        # 两列版式：左列卫星名 + 过境时刻（升起→中天→落下 · 最大多普勒），
        # 右列峰值仰角 + 持续。所有数值仍在屏上，一个都没藏进 tooltip。
        self.passes_table = QTableWidget(0, 2)
        self.passes_table.setHorizontalHeaderLabels(
            ["卫星 · 升起→中天→落下 (UTC)", "仰角 / 分"])
        hdr = self.passes_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        self.passes_table.setColumnWidth(1, 76)
        self.passes_table.setWordWrap(True)
        self.passes_table.verticalHeader().setVisible(False)
        self.passes_table.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents)
        self.passes_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.passes_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.passes_table.setMinimumHeight(96)
        # 表头排序：点表头按「升起时刻 / 峰值仰角」排，不按两行混排的字面文本。
        # 行高仍由 resizeRowsToContents 统一决定，不另设固定行高。
        self.passes_table.setSortingEnabled(True)
        hdr.setSortIndicatorShown(True)
        hdr.setSortIndicator(0, Qt.AscendingOrder)
        # 行点击定位：整行选中 + 滚到可见；命中的过境记在 _located_pass。
        self.passes_table.itemClicked.connect(self._on_pass_clicked)
        # 首次打开还没有过境数据：先只显示提示句，刷出结果再展开表格。
        self.passes_table.setVisible(False)
        lay.addWidget(self.passes_table)

        # 空数据提示：说清「为什么空」与「下一步做什么」，不留一块无字黑框。
        self.passes_hint = QLabel(
            "无过境数据：先确认已设观测站，再点「刷新过境」"
            "（需要联网更新 TLE）。")
        self.passes_hint.setWordWrap(True)
        self.passes_hint.setStyleSheet(f"color: {COLOR_TEXT_SEC};")
        self.passes_hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.passes_hint)

        # 「下一次过境」单行倒计时：只此一条，不逐行铺；无过境时整行收起。
        self.next_pass_label = QLabel("")
        self.next_pass_label.setObjectName("nextPassLabel")
        self.next_pass_label.setStyleSheet(
            f"color: {COLOR_TEXT}; font-weight: 600;")
        self.next_pass_label.setWordWrap(True)
        self.next_pass_label.setVisible(False)
        lay.addWidget(self.next_pass_label)

        return box

    # ---- 区域 3：频率-轨道关系图 ----
    def _build_freq_orbit_section(self) -> QGroupBox:
        box = QGroupBox("频率-轨道关系")
        box.setObjectName("freqOrbitGroup")
        lay = QVBoxLayout(box)
        self.chart = FreqOrbitChart()
        lay.addWidget(self.chart)
        return box

    # ---- 面板自身底色；子控件一律交给全局主题（themes.py）----
    def _apply_styles(self) -> None:
        # 只声明面板背景。以前这里把 QGroupBox / QPushButton / QTableWidget
        # 全套又写了一遍浅色值——widget 级样式表不会"被 themes.py 覆盖"，
        # 反而是它盖住全局主题：嵌入右栏后整块面板仍是米白纸片，且 widget
        # 级 QGroupBox 样式会把标题画进边框内侧，卡片顶边被擦出黑缺口
        # （2026-11-11 实拍「新时空」）。全局主题已经有同一组深色规则。
        self.setStyleSheet(
            "QWidget#newSpacetimePanel { background: transparent; }")

    # ==================================================================
    # 区域 1 对外接口
    # ==================================================================
    def update_iq(self, iq: np.ndarray, sample_rate: float,
                  center_freq: float = 0.0) -> None:
        """外部喂一段复基带 IQ，触发一次 AMR 分析并刷新显示。"""
        result = self._analyzer.analyze_iq(iq, sample_rate, center_freq)
        self.update_amr_result(result)

    def update_amr_result(self, result: AMRStreamResult) -> None:
        """直接用一个分析结果刷新 AMR 区域显示。"""
        if result.signal_detected:
            self.amr_mod_label.setText(result.modulation)
            self.amr_mod_label.setStyleSheet(
                f"font-size: {qss_font_size(20)}; font-weight: 700; color: {COLOR_PRIMARY};"
                f"padding: 6px;")
            self.amr_conf_bar.setValue(int(round(max(0.0, min(1.0, result.confidence)) * 100)))
            self.bw_label.setText(
                format_bandwidth_hz(result.bandwidth_hz, zero_text="--"))
            self.peak_label.setText(str(result.peak_count))
            self.snr_label.setText(f"{result.snr_db:.1f} dB")
            self.offset_label.setText(f"{result.center_offset_hz:+.0f} Hz")
        else:
            self.amr_mod_label.setText(_NO_SIGNAL_TEXT)
            self.amr_mod_label.setStyleSheet(
                f"font-size: {qss_font_size(20)}; font-weight: 700; color: {COLOR_TEXT_SEC};"
                f"padding: 6px;")
            self.amr_conf_bar.setValue(0)
            self.bw_label.setText(_NA)
            self.peak_label.setText(_NA)
            self.snr_label.setText(_NA)
            self.offset_label.setText(_NA)

    def _on_amr_toggled(self, checked: bool) -> None:
        """仅切换面板内的分析状态标记；面板本身不主动拉 IQ。"""
        self._analyzing = checked
        self.amr_start_btn.setText("停止分析" if checked else "开始分析")

    # ==================================================================
    # 区域 2 对外接口
    # ==================================================================
    def set_observer(self, lat: Optional[float], lon: Optional[float],
                     alt_km: float = 0.0) -> None:
        """由外部（GNSS / 手动）设置观测站坐标。

        ``lat``/``lon`` 为 ``None`` 表示**未配置**（真实缺省）；``0.0`` 是
        合法坐标（几内亚湾），必须照常计算，不得当占位哨兵。
        """
        configured = lat is not None and lon is not None
        self._observer_configured = bool(configured)
        self._observer_lat = float(lat) if configured else None
        self._observer_lon = float(lon) if configured else None
        self._observer_alt_km = float(alt_km or 0.0)
        label = getattr(self, "observer_label", None)
        if label is not None:
            if configured:
                label.setText(f"{self._observer_lat:.4f}°, "
                              f"{self._observer_lon:.4f}°")
            else:
                label.setText("未设置（天空按未定位空态显示）")

    def set_gnss_nmea(self, nmea: str) -> None:
        """注入一段 GNSS RMC NMEA，本地计算授时状态（不尝试 NTP）。"""
        self._gnss_nmea = nmea
        self._refresh_time_sync_local()

    def _refresh_time_sync_local(self) -> None:
        """本地授时刷新：优先已注入的 GNSS，否则显式"未同步"（不联网）。"""
        status = self._engine.compute_time_sync(
            gnss_nmea=self._gnss_nmea, try_ntp=False)
        self._apply_time_sync(status)

    def _apply_time_sync(self, status: TimeSyncStatus) -> None:
        if status.synchronized:
            src = (status.source or "").upper()
            self.time_sync_label.setText(f"{src} · {status.detail}")
            self.time_sync_label.setStyleSheet(
                f"color: {COLOR_SUCCESS}; font-weight: 600;")
        else:
            self.time_sync_label.setText(status.detail or "未同步")
            self.time_sync_label.setStyleSheet(
                f"color: {COLOR_DANGER}; font-weight: 600;")

    def set_settings(self, settings) -> None:
        """注入/替换配置源；下一次 refresh_passes 起按新设置筛选。"""
        self._settings = settings

    def _resolved_settings(self):
        """显式注入优先；否则取宿主（主窗口）的 settings 实例。

        主窗口用 `self.settings = DesktopSettings.load()` 作为唯一实例，
        设置面板改的就是它（内存值立即生效，不依赖 500ms 防抖落盘）。
        """
        if self._settings is not None:
            return self._settings
        return getattr(self.window(), "settings", None)

    @staticmethod
    def _pass_filter_text(min_elevation_deg: float, show_low: bool,
                          window_hours: int) -> str:
        """列表筛选口径文案（用户必须能一眼看见「按峰值仰角」而非「当前仰角」）。"""
        floor = PASS_LOW_ELEVATION_FLOOR_DEG
        head = f"未来 {window_hours:g} 小时；列表按峰值仰角 ≥ {min_elevation_deg:g}° 筛选"
        if show_low and min_elevation_deg > floor:
            return (f"{head}；「显示低仰角过境」已开启：额外列出 {floor:g}–"
                    f"{min_elevation_deg:g}° 的过境并标注「低仰角」")
        if show_low:
            return (f"{head}；「显示低仰角过境」已开启（当前设置不低于 {floor:g}°，"
                    "没有额外低仰角区间）")
        return (f"{head}（峰值低于该值的过境不列出；要列 {floor:g}–"
                f"{min_elevation_deg:g}° 请打开「显示低仰角过境」）")

    def _begin_refresh(self) -> None:
        self._refreshing = True
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("更新中…")

    def _end_refresh(self) -> None:
        self._refreshing = False
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("刷新过境")

    def refresh_passes(self) -> None:
        """同步计算过境（直接调用方/测试用；按钮走异步入口）。

        峰值筛选门读 settings.effective_pass_*（与天空图过境列表同一组入口）。
        网络与计算都在本线程内完成——GUI 按钮不接这里，见
        :meth:`refresh_passes_async`。
        """
        if self._refreshing:
            return
        self._begin_refresh()
        try:
            inputs = self._snapshot_refresh_inputs()
            self._apply_refresh_result(self._compute_refresh(inputs))
        finally:
            self._end_refresh()

    def refresh_passes_async(self) -> None:
        """按钮入口：TLE 抓取与过境计算放后台线程，GUI 线程不联网。

        重入保护：刷新在跑时再次点击直接忽略；按钮显式「更新中…」。
        结果经 ``refresh_finished`` 排队回 GUI 线程后再更新控件。
        """
        if self._refreshing:
            return
        self._begin_refresh()
        inputs = self._snapshot_refresh_inputs()

        def _work() -> None:
            try:
                result = self._compute_refresh(inputs)
            except Exception as e:  # noqa: BLE001 - 必须带回 GUI 线程说明原因
                logger.debug("过境刷新计算失败，带回错误结果: %s", e)
                result = {"error": f"{type(e).__name__}: {e}"}
            self.refresh_finished.emit(result)

        self._refresh_thread = threading.Thread(
            target=_work, name="spacetime-pass-refresh", daemon=True)
        self._refresh_thread.start()

    def _on_refresh_result(self, result: dict) -> None:
        try:
            if result.get("error"):
                self.passes_hint.setText(f"刷新失败：{result['error']}\n下一步：点「刷新」重试；反复失败请检查网络并在诊断面板查看日志。")
                self.passes_hint.setVisible(True)
                self._populate_passes([])
                self.chart.set_data([])
            else:
                self._apply_refresh_result(result)
        finally:
            self._end_refresh()

    def _snapshot_refresh_inputs(self) -> dict:
        """GUI 线程里把设置/站址拍成纯数据：worker 不碰任何控件。"""
        settings = self._resolved_settings()
        return {
            "min_deg": effective_pass_min_elevation_deg(settings),
            "gate": effective_pass_visibility_gate_deg(settings),
            "show_low": effective_show_low_elevation_passes(settings),
            "window_hours": effective_pass_window_hours(settings),
            "lat": float(self._observer_lat or 0.0),
            "lon": float(self._observer_lon or 0.0),
            "alt_km": float(self._observer_alt_km or 0.0),
            "observer_configured": bool(self._observer_configured),
        }

    def _compute_refresh(self, inputs: dict) -> dict:
        """纯计算（可跑在后台线程）：抓 TLE、算过境、算频率-轨道散点。"""
        base_filter = self._pass_filter_text(
            inputs["min_deg"], inputs["show_low"], inputs["window_hours"])
        out = {
            "min_deg": inputs["min_deg"],
            "show_low": inputs["show_low"],
            "window_hours": inputs["window_hours"],
            "filter_text": base_filter,
            "passes": [],
            "freq_points": [],
            "passes_hint": None,
        }
        # 观测站是过境的必要条件。判定用显式状态位：None/未配置才提示，
        # 绝不能拿 0.0 当哨兵（0.0/0.0 是合法站址）。未配置时不白跑网络请求。
        if not inputs["observer_configured"]:
            out["passes_hint"] = _NO_OBSERVER_HINT
            return out

        # 拉 TLE（失败的卫星跳过，绝不伪造）
        sats: List[tuple] = []
        for name, catnr in DEFAULT_SATELLITES:
            ent = self._tle_mgr.fetch(catnr, name)
            if ent is not None:
                sats.append((ent.name, ent.line1, ent.line2))

        if not sats:
            # 诚实说明"为什么没有"：把抓取链路的失败码/原因/建议原样带到界面，
            # 不再用与 code 无关的固定句子（离线/断网/限流/解析失败各有话术）。
            fails = []
            for name, catnr in DEFAULT_SATELLITES:
                rec = self._tle_mgr.last_failure(catnr)
                if rec:
                    fails.append((name, rec))
            if fails:
                names = "、".join(n for n, _ in fails[:3])
                more = f" 等 {len(fails)} 颗" if len(fails) > 3 else ""
                codes = []
                for _, rec in fails:
                    code = str(rec.get("code") or "tle_unknown")
                    if code not in codes:
                        codes.append(code)
                first = fails[0][1]
                text = (f"未获取 TLE：{names}{more}。"
                        f"{first.get('code')}：{first.get('label')} — "
                        f"{first.get('reason')}；建议：{first.get('action')}")
                if len(codes) > 1:
                    text += f"（本轮共 {len(codes)} 类失败码：{'、'.join(codes)}）"
            else:
                text = ("未获取 TLE：抓取链路未记录失败码/原因（请查 TLE 源健康度与日志）；"
                        "建议：连接网络后重试或导入离线星历。")
            out["passes_hint"] = text
            return out

        gate = inputs["gate"]
        passes = self._engine.compute_passes(
            observer_lat=inputs["lat"], observer_lon=inputs["lon"],
            observer_alt=inputs["alt_km"],
            satellites=sats, hours_ahead=float(inputs["window_hours"]),
            min_elevation=gate, step_sec=PASS_COARSE_STEP_S,
        )
        if not passes:
            # 有 TLE 但确实没有过境：别沿用上一轮"没网络"的旧文案
            out["passes_hint"] = (
                f"未来 {inputs['window_hours']:g} 小时内无过境"
                f"（门限 {gate:g}°"
                + ("，含低仰角" if inputs["show_low"] else "")
                + f"，窗口 {inputs['window_hours']:g} 小时）")
        out["passes"] = passes

        # 站址与 TLE 的疑问必须进提示区（表格与 AI 结果已各自留痕，但用户
        # 最先看的是这一行；只写日志/返回字段等于没提示）。
        station_ev = trust_for_calculation(
            station_from_user(inputs["lat"], inputs["lon"],
                              inputs["alt_km"] * 1000.0))
        lines = []
        if passes:
            lines.append(self._pass_time_basis_line(passes))
        lines.extend(self._pass_warning_lines(passes, station_ev))
        if lines:
            out["filter_text"] = base_filter + "\n" + "\n".join(lines)

        # 顺手刷新频率-轨道散点（无频率数据时频率为 0）
        out["freq_points"] = self._engine.compute_freq_orbit(sats)
        return out

    def _apply_refresh_result(self, result: dict) -> None:
        """GUI 线程：把计算结果落到控件（文案与表格都只在这里更新）。"""
        self._pass_min_elevation_deg = result["min_deg"]
        self._pass_show_low = result["show_low"]
        self._pass_window_hours = result["window_hours"]
        self.passes_filter_label.setText(result["filter_text"])
        if result.get("passes_hint"):
            self.passes_hint.setText(result["passes_hint"])
        self._populate_passes(result["passes"])
        self.chart.set_data(result["freq_points"])

    def _pass_time_basis_line(self, passes: List[SatellitePass]) -> str:
        """标明「这些时刻是怎么算出来的」——来源与精度。

        同一份界面里绝不能出现两种精度却不说明：升起/落在
        TimelineEngine 粗扫网格基础上做 AOS/LOS 二分收敛；未收敛的过境
        退回粗扫网格点并明说；中天时刻与峰值仰角经
        ``sat_passes.refine_culmination`` 的 2 秒细扫校正（与 AI/工具链共用
        同一实现，P1-13）。网格参数只从 ``sat_passes.grid_manifest()`` 取，
        不在界面另写一套「±30 秒 / 7.6°」的旧数字。
        """
        steps = [getattr(p, "sampling_step_s", 0.0) or 0.0 for p in passes]
        # 缺采样步长（0.0）不能说成「0 秒粗扫」——那会把未知精度写成无限准。
        positive = [float(s) for s in steps if float(s) > 0]
        step = max(positive) if positive else PASS_COARSE_STEP_S
        manifest = grid_manifest()
        fine = float(manifest["fine_step_s"])
        culm = float(manifest["culmination_precision_s"])
        cross = float(manifest["crossing_precision_s"])
        refined = [bool(getattr(p, "aos_refined", False)
                        and getattr(p, "los_refined", False)) for p in passes]
        if refined and all(refined):
            rise_set = (f"升起/落下在 {step:g} 秒粗扫基础上经 {cross:g} 秒"
                        f"二分收敛（±{cross:g} 秒）")
        else:
            rise_set = (f"升起/落下在 {step:g} 秒粗扫基础上经 {cross:g} 秒"
                        f"二分收敛；未收敛的过境退回粗扫网格点，"
                        f"按 ≤{step:g} 秒承诺")
        return (f"时刻来源：本面板 TimelineEngine（{rise_set}；"
                f"中天经 {fine:g} 秒细扫校正，约 ±{culm:g} 秒）。"
                "这是预测时刻精度，不是卫星位置精度。")

    def _pass_warning_lines(self, passes: List[SatellitePass],
                            station_ev: dict) -> List[str]:
        """把「用户必须知道但不会自己发现」的两类提醒压成文案行。

        - 站址可疑（显式 (0,0)/海上坐标）：照常计算，但先说清位置可疑；
        - TLE 过期/失效/年龄未知：必须给出年龄、分级和时刻精度口径，
          否则过境列表看起来和新鲜星历一模一样。

        文案不在这里另写：每条过境的 ``accuracy_note`` 已由
        ``tle_integrity.accuracy`` 按年龄判定表给出（≤7 天 / 8–30 /
        31–90 / >90 / 未知），这里只取最严重的一条原文贴上。
        """
        lines: List[str] = []
        sw = (station_ev or {}).get("station_warning")
        if sw:
            lines.append(f"站址提醒：{sw}")

        stale = {}
        for p in passes:
            # 档位判定与标签都在 tle_integrity.tracking_policy 里，本层只读
            # policy 字段（不再 getattr(tle_tier) 后自己比较）。
            if not (getattr(p, "policy", None) or {}).get("stale"):
                continue
            prev = stale.get(p.name)
            if prev is None or ((p.tle_age_days or 0)
                                > (prev.tle_age_days or 0)):
                stale[p.name] = p
        if not stale:
            return lines

        _risk_order = {"low": 0, "moderate": 1, "high": 2, "unusable": 3}
        worst = max(
            stale.values(),
            key=lambda p: (_risk_order.get(getattr(p, "accuracy_risk", ""), -1),
                           p.tle_age_days or 0))
        note = getattr(worst, "accuracy_note", "") or ""
        if not note:
            # 数据层缺文案时宁可显式说缺，也不假装新鲜
            note = "TLE 年龄超过可用范围：轨道不可信，必须刷新星历。"
        names = "、".join(stale.keys())
        lines.append(
            f"TLE 提醒：{len(stale)} 颗（{names}，逐条年龄见卫星名后标注）。"
            f"{note}")
        return lines

    def _populate_passes(self, passes: List[SatellitePass]) -> None:
        self._passes = list(passes)
        self._located_pass = None
        # 排序开着时逐格 setItem 会边填边重排、行号错位：先关，填完再按表头
        # 当前排序方向重排。行高仍由 resizeRowsToContents 统一决定。
        self.passes_table.setSortingEnabled(False)
        self.passes_table.setRowCount(0)
        if not passes:
            # 空表格会留一块 150px 的无字黑框把提示挤到最下面；没有行就干脆
            # 收起表头，只留一句「为什么空、下一步做什么」。
            self.passes_table.setVisible(False)
            self.passes_hint.setVisible(True)
            self.next_pass_label.setVisible(False)
            self.passes_table.setSortingEnabled(True)
            return
        self.passes_table.setRowCount(len(passes))
        for idx, p in enumerate(passes):
            # 低仰角 = 峰值低于用户设置门（只有开关打开时才会进列表）
            low = (self._pass_show_low
                   and p.max_elevation < self._pass_min_elevation_deg)
            name = f"{p.name}（低仰角）" if low else p.name
            policy = getattr(p, "policy", None) or {}
            name += policy.get("display_tag") or ""

            # 左列两行：卫星名 / 过境时刻 + 最大多普勒
            times = (f"{self._fmt_pass_time(p.rise_time, p)} → "
                     f"{self._fmt_pass_time(p.max_time, p)} → "
                     f"{self._fmt_pass_time(p.set_time, p)}"
                     f" · {p.max_doppler_hz / 1000.0:+.1f} kHz")
            item = _SortKeyItem(f"{name}\n{times}")
            item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            # 排序键 = 升起时刻（不是两行混排的字面文本）；点击定位用 UserRole+1
            item.setData(Qt.UserRole, self._pass_sort_key(p.rise_time))
            item.setData(Qt.UserRole + 1, idx)
            item.setToolTip(
                f"{p.name}\n"
                f"升起 {self._fmt_dt(p.rise_time)}\n"
                f"中天 {self._fmt_dt(p.max_time)}\n"
                f"落下 {self._fmt_dt(p.set_time)}\n"
                f"最大仰角 {p.max_elevation:.1f}°\n"
                f"持续 {p.duration_sec / 60.0:.1f} 分钟\n"
                f"最大多普勒 {p.max_doppler_hz:+.0f} Hz（按 TLE 推算）")
            self.passes_table.setItem(idx, 0, item)

            # 右列两行：峰值仰角 / 持续分钟
            right = _SortKeyItem(
                f"{p.max_elevation:.1f}°\n{p.duration_sec / 60.0:.1f} 分")
            right.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            right.setData(Qt.UserRole, float(p.max_elevation))
            right.setData(Qt.UserRole + 1, idx)
            self.passes_table.setItem(idx, 1, right)
        self.passes_table.resizeRowsToContents()
        self.passes_table.setSortingEnabled(True)
        self._apply_passes_filter(self.passes_filter_edit.text())
        self._update_next_pass_countdown()

    @staticmethod
    def _pass_sort_key(dt) -> float:
        """排序键：升起时刻的 epoch 秒；缺时刻排到最后（不伪装成最早）。"""
        if dt is None:
            return float("inf")
        try:
            return float(dt.timestamp())
        except (AttributeError, ValueError, OSError):
            return float("inf")

    def _apply_passes_filter(self, text: str) -> None:
        """按卫星名 / 时刻过滤已算出的行（空白分词，全部命中才显示）。

        空结果必须给明确文案并收起表格：否则用户看到的是「表突然没了」，
        分不清是筛选没命中还是过境刷新失败。
        """
        if not self._passes:
            return
        tokens = [t for t in str(text or "").lower().split() if t]
        visible = 0
        for row in range(self.passes_table.rowCount()):
            label = ""
            for col in range(self.passes_table.columnCount()):
                item = self.passes_table.item(row, col)
                if item is not None:
                    label += " " + item.text().lower()
            hit = all(t in label for t in tokens)
            self.passes_table.setRowHidden(row, not hit)
            if hit:
                visible += 1
        if visible:
            self.passes_table.setVisible(True)
            self.passes_hint.setVisible(False)
            return
        self.passes_table.setVisible(False)
        self.passes_hint.setText(
            f"筛选无结果：没有卫星名或时刻包含「{str(text).strip()}」"
            f"（共 {len(self._passes)} 条过境，清空筛选框可恢复全部）。")
        self.passes_hint.setVisible(True)

    def _on_pass_clicked(self, item: QTableWidgetItem) -> None:
        """行点击定位：整行选中 + 滚到可见，并记录命中的过境。"""
        if item is None:
            return
        row = item.row()
        self.passes_table.selectRow(row)
        self.passes_table.setCurrentCell(row, item.column())
        idx = item.data(Qt.UserRole + 1)
        if isinstance(idx, int) and 0 <= idx < len(self._passes):
            self._located_pass = self._passes[idx]
        self.passes_table.scrollToItem(item, QTableWidget.PositionAtCenter)

    def _update_next_pass_countdown(
            self, now: Optional[datetime] = None) -> None:
        """只显示「下一次过境」（未开始且升起最早那条）的倒计时。

        筛选/排序只影响表格显示，不改变这里的判定；没有未来过境就整行收起，
        绝不逐行铺倒计时。
        """
        upcoming = [p for p in self._passes if p.rise_time is not None]
        if not upcoming:
            self.next_pass_label.setVisible(False)
            return
        current = now if now is not None else self._clock()
        future = []
        for p in upcoming:
            remain = self._remain_seconds(p.rise_time, current)
            if remain is not None and remain > 0:
                future.append((remain, p))
        if not future:
            # 列表里全是已开始的过境：说清「下一步」而不是硬报一个过去时刻
            self.next_pass_label.setText(
                "列表内过境均已开始：点「刷新过境」获取下一轮。")
            self.next_pass_label.setVisible(True)
            return
        remain, nxt = min(future, key=lambda pair: pair[0])
        target = nxt.rise_time.strftime("%m-%d %H:%M:%S")
        hours, rem = divmod(int(remain), 3600)
        minutes, seconds = divmod(rem, 60)
        clock = (f"{hours:d}:{minutes:02d}:{seconds:02d}" if hours
                 else f"{minutes:02d}:{seconds:02d}")
        self.next_pass_label.setText(
            f"下一次过境：{nxt.name} · {clock} 后（{target} UTC）")
        self.next_pass_label.setVisible(True)

    @staticmethod
    def _remain_seconds(rise: datetime, current: datetime) -> Optional[float]:
        """两个时刻的秒差；时区口径不同（naive vs aware）时统一到 rise 口径。"""
        try:
            if rise.tzinfo is None and current.tzinfo is not None:
                current = current.replace(tzinfo=None)
            elif rise.tzinfo is not None and current.tzinfo is None:
                current = current.replace(tzinfo=timezone.utc)
            return (rise - current).total_seconds()
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _pass_crosses_utc_day(p: SatellitePass) -> bool:
        """过境是否跨 UTC 日界（升起与落下落在不同 UTC 日，P1-16）。"""
        rise, st = p.rise_time, p.set_time
        if rise is None or st is None:
            return False
        try:
            return rise.date() != st.date()
        except (AttributeError, ValueError):
            return False

    @classmethod
    def _fmt_pass_time(cls, dt, p: SatellitePass) -> str:
        """跨 UTC 日界的过境逐时刻带日期；同日仍只留时分以免挤爆一行。

        改前一律 ``%H:%M``，跨日条目显示成「23:58 → 00:03 → 00:10」，
        用户无法判断落在哪一天（72 h 窗口下更糟）。窗口内跨日条目占比很低
        （实测 23 条中 1 条），只在该行加日期不会撑破两列版式。
        """
        if cls._pass_crosses_utc_day(p):
            return cls._fmt_dt(dt)
        return cls._fmt_hm(dt)

    @staticmethod
    def _fmt_hm(dt) -> str:
        """只取时分：右栏一行要放三个时刻，带日期会横向挤爆。"""
        if dt is None:
            return _NA
        try:
            return dt.strftime("%H:%M")
        except (AttributeError, ValueError):
            return _NA

    @staticmethod
    def _fmt_dt(dt) -> str:
        if dt is None:
            return _NA
        try:
            return dt.strftime("%m-%d %H:%M")
        except (AttributeError, ValueError):
            return _NA

    def shutdown(self) -> None:
        """关窗收尾：等后台刷新线程退出。

        背景：:meth:`refresh_passes_async` 起的 ``_refresh_thread`` 是
        daemon=True 的 ``threading.Thread``，闭包捕获 ``self``（本 QWidget）。
        若主窗口析构时线程还活着，它会成为本 panel 的最后持有者 → 非 GUI
        线程析构 QWidget → Windows 堆损坏（Task 158 同根因）。这里主动 join，
        让主线程等它自然结束；timeout=35s 覆盖 TLE 联网拉取 + 过境计算上限。
        """
        th = getattr(self, "_refresh_thread", None)
        if th is not None and th.is_alive():
            try:
                th.join(timeout=35.0)
            except Exception as exc:  # noqa: BLE001 - 收尾不许因 join 异常中断
                logger.debug("刷新线程 join 异常，忽略并继续收尾: %s", exc)
