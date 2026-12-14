# SPDX-License-Identifier: MIT
"""卫星地面轨迹 / 覆盖圈 + 时空要素地图（复用公用 ``OsmMapView.add_layer``）。

本控件只做「把 :mod:`mbdsdr_ai.ground_track` 算好的点画到公用地图上」，
不重复任何轨道/椭球计算。图层：``sat_footprint``（覆盖圈）、
``observing_sites``（内置台址/公众点打点，坐标源 :mod:`mbdsdr_ai.astronomy.
observing_sites`）、``sat_ground_track``（轨迹 + 星下点）、
``spacetime_features``（地面对象 + 此刻圈内高亮 + 时间角标，见
:mod:`spacetime_map_layer`）。轨迹跨日界线按段绘制，不横穿整图。

活的地面态势（2026-11-16）：
  * 多颗真实 TLE 卫星（:meth:`update_constellation`），覆盖圈/轨迹按
    :class:`~mbdsdr_ai.spacetime_features.TemporalBus` 广播时刻整体重算——
    时间一拖，圈跟着走；
  * 位置中枢（:mod:`mbdsdr_ai.position_service`）的 ADS-B 等真实移动目标
    自动进要素集合，没有数据源就一个点不画；
  * TLE 出处与新鲜度如实进摘要（celestrak / injected + 历元年龄），
    取不到真 TLE 就诚实空态，**不画合成根数**。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from tokens import tokens as _tok

logger = logging.getLogger(__name__)

try:  # 公用地图（缺 QtNetwork 时降级为提示，不影响面板其余功能）
    from osm_map import OsmMapView
except ImportError:  # pragma: no cover
    OsmMapView = None  # type: ignore

try:  # 时空要素层：PySide6 不全时静默降级，原地图功能不受影响
    from spacetime_map_layer import (
        SpacetimeFeatureLayer, footprint_from_satellite)
except ImportError:  # pragma: no cover
    try:
        from desktop.spacetime_map_layer import (  # type: ignore
            SpacetimeFeatureLayer, footprint_from_satellite)
    except ImportError:
        SpacetimeFeatureLayer = None  # type: ignore
        footprint_from_satellite = None  # type: ignore

from mbdsdr_ai.ground_track import (
    ground_track, satellite_footprint, satellite_situation)
from mbdsdr_ai.orbit import TLEUnavailableError
# 可见门只有一个来源（sat_passes）；不在地图控件里再写一份 5.0。
from mbdsdr_ai.sat_passes import VISIBLE_MIN_ALT_DEG

_t = _tok()

#: 多星配色：色弱友好（Okabe–Ito 系），且每颗星必配文字标签，
#: 分辨不依赖红绿差异（用户色弱，颜色只是辅助通道）。
_SAT_COLORS = ("#E69F00", "#56B4E9", "#009E73", "#CC79A7",
               "#F0E442", "#0072B2", "#D55E00")

#: 单星摘要的既有格式（tests/test_sat_ground_map.py 钉住「覆盖半径」）。
_SINGLE_SUMMARY = ("星下点 {lat:.3f}°, {lon:.3f}° · "
                   "覆盖半径 {radius:.0f} km（仰角 ≥ {elev:.0f}°）")


class SatelliteGroundMap(QWidget):
    """星下点 + 地面轨迹 + 覆盖圈 + 时空要素的地图控件（默认 180px 高）。"""

    #: 点中地面对象时把详情交给上层（不自己塞控件）；参数 text/suggestion/level
    feature_detail = Signal(str, str, str)

    def __init__(self, parent: Optional[QWidget] = None,
                 online: bool = True):
        super().__init__(parent)
        self._track: Dict[str, Any] = {}
        self._footprint: Dict[str, Any] = {}
        self._error = ""
        self._summary = ""
        self.spacetime_layer = None
        # 多星态势：每个元素是 ground_track.satellite_situation 的返回值。
        self._sats: List[Dict[str, Any]] = []
        self._tle_errors: List[str] = []
        self._last_params: Optional[Dict[str, Any]] = None
        self._busy = False
        self._unsubscribe_time = None
        self._unsubscribe_pos = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if OsmMapView is None:  # pragma: no cover
            self.view = None
            layout.addWidget(QLabel("地图不可用（本机 Qt 缺 QtNetwork）", self))
            return
        self.view = OsmMapView(self, online=online)
        self.view.setMinimumHeight(180)
        self.view.add_layer("sat_footprint", self._paint_footprint)
        # 台址/公众点垫在卫星轨迹下面：轨迹才是主角，点是参照物。
        self.view.add_layer("observing_sites", self._paint_sites)
        self.view.add_layer("sat_ground_track", self._paint_track)
        layout.addWidget(self.view)
        # 详情抽屉：点中地面对象才展开（工程读数不占主面），「收起」= 返回。
        self._detail_frame = QFrame(self)
        self._detail_frame.setObjectName("mapDetailDrawer")
        self._detail_frame.setVisible(False)
        drawer_row = QHBoxLayout(self._detail_frame)
        drawer_row.setContentsMargins(8, 4, 8, 4)
        self._detail_label = QLabel("", self._detail_frame)
        self._detail_label.setWordWrap(True)
        self._detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        drawer_row.addWidget(self._detail_label, 1)
        self._detail_close = QPushButton("收起", self._detail_frame)
        self._detail_close.setCursor(Qt.PointingHandCursor)
        self._detail_close.clicked.connect(self._detail_frame.hide)
        drawer_row.addWidget(self._detail_close, 0, Qt.AlignTop)
        layout.addWidget(self._detail_frame)
        if SpacetimeFeatureLayer is not None:
            try:
                from mbdsdr_ai.spacetime_features import get_ground_features
                self.spacetime_layer = SpacetimeFeatureLayer(
                    self.view, get_ground_features(),
                    detail_cb=self._emit_feature_detail)
            except Exception as exc:  # pragma: no cover - 要素层缺失不拖累原地图
                logger.debug("时空要素层初始化失败，原地图继续可用: %s", exc)
                self.spacetime_layer = None
        self._attach_buses()
        # Qt 对象销毁时自动退订（Python 侧 __del__ 不保证时机）。
        self.destroyed.connect(lambda *_: self.shutdown())

    # ---------------------------------------------------------------- 接线
    def _attach_buses(self) -> None:
        """订阅时间广播（圈随时刻重算）与位置中枢（真实移动目标进图）。"""
        try:
            from mbdsdr_ai.spacetime_features import get_temporal_bus
            self._unsubscribe_time = get_temporal_bus().subscribe(
                self._on_temporal_context)
        except Exception as exc:  # pragma: no cover
            logger.debug("时间广播订阅失败，覆盖圈不随时刻重算: %s", exc)
            self._unsubscribe_time = None
        try:
            from mbdsdr_ai.position_service import get_position_service
            svc = get_position_service()
            self._unsubscribe_pos = svc.subscribe(self._on_position_report)
            # 晚订阅也要吃到现在的位置：中枢不回放，图自己补种子，
            # 否则「先上报、后开图」时图上永远是空的。
            for rep in svc.all_latest():
                self._on_position_report(rep)
        except Exception as exc:  # pragma: no cover
            logger.debug("位置中枢订阅失败，移动目标不进图: %s", exc)
            self._unsubscribe_pos = None

    def shutdown(self) -> None:
        """退订所有总线（可重入；面板销毁时经 destroyed 自动调用）。"""
        for name in ("_unsubscribe_time", "_unsubscribe_pos"):
            fn = getattr(self, name, None)
            setattr(self, name, None)
            if fn is not None:
                try:
                    fn()
                except Exception as exc:
                    logger.debug("总线退订失败（%s），面板销毁后由总线侧兜底: %s",
                                 name, exc)
        layer = self.spacetime_layer
        self.spacetime_layer = None
        if layer is not None:
            try:
                layer.close()
            except Exception as exc:
                logger.debug("要素层关闭失败，随控件析构回收: %s", exc)

    def _on_temporal_context(self, ctx) -> None:
        """时间广播：按广播时刻整体重算覆盖圈/轨迹（不移动视图）。"""
        if self._busy or not self._last_params:
            return
        at = float(getattr(ctx, "at_unix", 0.0) or 0.0)
        if at <= 0.0:
            return  # 诚实空态广播（unknown）：不取「好看的时刻」重算
        params = dict(self._last_params)
        self._update_many(when_unix=at, recenter=False, **params)

    def _on_position_report(self, report) -> None:
        """位置中枢 → 要素集合：真实移动目标上图；没位置的报告不收。"""
        try:
            from mbdsdr_ai.position_service import get_position_service
            from mbdsdr_ai.spacetime_features import (
                get_ground_features, upsert_position_report)
            svc = get_position_service()
            upsert_position_report(
                report, track=tuple(svc.track(report.source)),
                ttl_s=svc.ttl_s, collection=get_ground_features())
            if self.spacetime_layer is not None:
                self.spacetime_layer.refresh()
            elif self.view is not None:
                self.view.update()
        except Exception as exc:  # pragma: no cover - 上报异常不拖累地图
            logger.debug("位置上报入图失败（来源 %s）: %s",
                         getattr(report, "source", "?"), exc)

    def _emit_feature_detail(self, text: str, suggestion: str,
                             level: str) -> None:
        """详情进抽屉（展开才见），同时保留信号给上层提示行。"""
        try:
            body = text if not suggestion else f"{text}｜{suggestion}"
            self._detail_label.setText(body)
            self._detail_frame.setVisible(True)
        except RuntimeError:  # pragma: no cover - 控件已销毁
            pass
        self.feature_detail.emit(text, suggestion, level)

    # ---------------------------------------------------------------- 数据
    def update_satellite(self, name: str,
                         when_unix: Optional[float] = None,
                         minutes: float = 90.0,
                         min_elevation_deg: float = VISIBLE_MIN_ALT_DEG,
                         recenter: bool = True) -> bool:
        """重算并重绘单星（多星入口是 :meth:`update_constellation`）。"""
        return self.update_constellation(
            [name], when_unix=when_unix, minutes=minutes,
            min_elevation_deg=min_elevation_deg, primary=name,
            recenter=recenter)

    def update_constellation(self, names: Sequence[str],
                             when_unix: Optional[float] = None,
                             minutes: float = 90.0,
                             min_elevation_deg: float = VISIBLE_MIN_ALT_DEG,
                             primary: Optional[str] = None,
                             tle_map: Optional[Dict[str, Tuple[str, str]]] = None,
                             recenter: bool = True) -> bool:
        """多颗真实 TLE 卫星的覆盖圈 + 轨迹一次算清；返回是否有任何一颗成功。

        * ``primary``：摘要与「圈内查询」用的主星（缺省第一颗成功的）；
        * ``tle_map``：测试/离线钉扎用的显式 TLE 注入（source 记 injected）；
        * 部分失败：画成功的，失败名单进 :attr:`error_text`，不吞不编；
        * 全部失败：诚实空态（单星旧契约：error 含异常名、summary 为空）。
        """
        return self._update_many(
            names=list(names), when_unix=when_unix, minutes=minutes,
            min_elevation_deg=min_elevation_deg, primary=primary,
            tle_map=dict(tle_map) if tle_map else None, recenter=recenter)

    def _update_many(self, names: List[str],
                     when_unix: Optional[float] = None,
                     minutes: float = 90.0,
                     min_elevation_deg: float = VISIBLE_MIN_ALT_DEG,
                     primary: Optional[str] = None,
                     tle_map: Optional[Dict[str, Tuple[str, str]]] = None,
                     recenter: bool = True) -> bool:
        self._busy = True
        try:
            return self._update_many_inner(
                names, when_unix, minutes, min_elevation_deg,
                primary, tle_map, recenter)
        finally:
            self._busy = False

    def _update_many_inner(self, names: List[str],
                           when_unix: Optional[float],
                           minutes: float,
                           min_elevation_deg: float,
                           primary: Optional[str],
                           tle_map: Optional[Dict[str, Tuple[str, str]]],
                           recenter: bool) -> bool:
        sats: List[Dict[str, Any]] = []
        errors: List[str] = []
        for name in names:
            try:
                sats.append(satellite_situation(
                    name, when_unix=when_unix, minutes=minutes,
                    min_elevation_deg=min_elevation_deg,
                    tle=(tle_map or {}).get(name)))
            except (TLEUnavailableError, KeyError, RuntimeError,
                    ValueError) as exc:
                errors.append(f"{name}: {type(exc).__name__}: {exc}")

        self._sats = sats
        self._tle_errors = errors
        if not sats:
            # 诚实空态：写明原因，不画假轨迹（单星旧契约逐字保留）。
            self._track = {}
            self._footprint = {}
            self._error = "; ".join(errors) if errors else "未提供卫星名单"
            self._summary = ""
            self._publish_footprint(None, None)
            if self.view is not None:
                self.view.update()
            return False

        chosen = None
        if primary:
            for sit in sats:
                if sit["name"] == primary:
                    chosen = sit
                    break
        if chosen is None:
            chosen = sats[0]
        for i, sit in enumerate(sats):
            sit["color"] = _SAT_COLORS[i % len(_SAT_COLORS)]
        self._track = chosen["track"]
        self._footprint = chosen["footprint"]
        self._error = "; ".join(errors)
        self._publish_footprint(self._footprint, chosen["at_unix"])

        sub = self._footprint["subpoint"]
        summary = _SINGLE_SUMMARY.format(
            lat=sub.lat_deg, lon=sub.lon_deg,
            radius=self._footprint["radius_km"], elev=min_elevation_deg)
        if len(sats) > 1:
            summary += f" · {len(sats)} 星"
        summary += f" · TLE {_format_tle_state(sats)}"
        if errors:
            summary += f" · {len(errors)} 星取不到（{self._error[:80]}）"
        self._summary = summary

        self._last_params = {
            "names": list(names), "minutes": float(minutes),
            "min_elevation_deg": float(min_elevation_deg),
            "primary": primary or chosen["name"],
            "tle_map": dict(tle_map) if tle_map else None,
        }
        if self.view is not None:
            if recenter:
                self.view.set_view(sub.lat_deg, sub.lon_deg, 2)
            self.view.update()
        return True

    def _publish_footprint(self, footprint: Optional[Dict[str, Any]],
                           when_unix: Optional[float]) -> None:
        """覆盖圈交给时空要素层做「此刻谁在圈内」的查询并画到画布上。

        面板可能先于主窗时间广播出现，故在 bus 尚无历史时按当前时间引擎
        发布一次（唯一时间事实源仍是 ``get_time_engine()``）。
        """
        layer = self.spacetime_layer
        if layer is None or footprint_from_satellite is None:
            return
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            from mbdsdr_ai.spacetime_features import get_temporal_bus
            bus = get_temporal_bus()
            if bus.last is None:
                bus.publish_from_engine(get_time_engine())
            layer.set_footprint(
                footprint_from_satellite(footprint, when_unix=when_unix))
        except Exception as exc:  # pragma: no cover - 要素层异常不拖累原地图
            logger.debug("星下点覆盖圈发布失败，本帧不画足迹: %s", exc)

    @property
    def error_text(self) -> str:
        return self._error

    @property
    def summary_text(self) -> str:
        return self._summary

    @property
    def constellation(self) -> Tuple[Dict[str, Any], ...]:
        """当前各星态势（只读快照），顺序与成功计算的名单一致。"""
        return tuple(self._sats)

    # ---------------------------------------------------------------- 绘制
    def _paint_footprint(self, painter: QPainter, project) -> None:
        for sit in self._sats:
            base = QColor(sit.get("color") or _t.status_color("warning"))
            outline = QPen(base, 1.4, Qt.DashLine)
            fill = QColor(base)
            fill.setAlpha(38)
            painter.setPen(outline)
            painter.setBrush(QBrush(fill))
            ring = sit["footprint"].get("ring") or []
            for chunk in _split_lonlat(ring, closed=True):
                if len(chunk) < 3:
                    continue
                poly = QPolygonF([project(lat, lon) for lat, lon in chunk])
                painter.drawPolygon(poly)
        painter.setBrush(Qt.NoBrush)

    def _paint_track(self, painter: QPainter, project) -> None:
        for sit in self._sats:
            color = QColor(sit.get("color") or _t.status_color("success"))
            segments: List[List[Any]] = sit["track"].get("segments") or []
            if segments:
                painter.setPen(QPen(color, 1.8))
                for seg in segments:
                    if len(seg) < 2:
                        continue
                    poly = QPolygonF([project(p.lat_deg, p.lon_deg)
                                      for p in seg])
                    painter.drawPolyline(poly)

        for sit in self._sats:
            sub = sit["footprint"].get("subpoint")
            if sub is None:
                continue
            pos = project(sub.lat_deg, sub.lon_deg)
            color = QColor(sit.get("color") or _t.status_color("danger"))
            painter.setPen(QPen(color, 1.5))
            painter.setBrush(QBrush(color))
            painter.drawEllipse(pos, 4.0, 4.0)
            painter.setBrush(Qt.NoBrush)
            painter.drawLine(QPointF(pos.x() - 8.0, pos.y()),
                             QPointF(pos.x() + 8.0, pos.y()))
            painter.drawLine(QPointF(pos.x(), pos.y() - 8.0),
                             QPointF(pos.x(), pos.y() + 8.0))
            # 标星名（不是坐标读数）：读数在摘要/详情里，图上只留识别名。
            _draw_tag(painter, QPointF(pos.x() + 10.0, pos.y() - 10.0),
                      str(sit.get("name") or ""), color)

    def _paint_sites(self, painter: QPainter, project) -> None:
        """内置台址/公众点打点：科研=空心方，公众=实心圆。

        形状 + 文字双通道，分辨不依赖颜色（色弱口径）。名字只在放大到
        能分开时画：低缩放下 6 个名字会叠成一团，点本身仍然可见。
        坐标来自 ``observing_sites.SITES``（每条带 source_url），本层不
        另存一份坐标，也不写「大概位置」。
        """
        try:
            from mbdsdr_ai.astronomy.observing_sites import SITES
        except Exception as exc:  # pragma: no cover - 数据模块缺失不拖累地图
            logger.debug("台址数据模块不可用，本帧不打点: %s", exc)
            return
        try:
            _z = getattr(self.view, "zoom", 3)
            zoom = int(_z() if callable(_z) else _z)
        except Exception as exc:  # pragma: no cover
            logger.debug("地图缩放读取失败，按国内视角 3 级绘制: %s", exc)
            zoom = 3
        white = QColor(255, 255, 255, 215)
        for site in SITES:
            public = site.access == "public"
            color = QColor(_t.status_color("success" if public
                                           else "warning"))
            if not color.isValid():  # pragma: no cover - 主题缺 token
                color = QColor("#009E73" if public else "#E69F00")
            pos = project(site.lat_deg, site.lon_deg)
            painter.setPen(QPen(white, 1.1))
            painter.setBrush(QBrush(color) if public else Qt.NoBrush)
            if public:
                painter.drawEllipse(pos, 4.0, 4.0)
            else:
                painter.drawRect(QRectF(pos.x() - 3.5, pos.y() - 3.5,
                                        7.0, 7.0))
            if zoom >= 5:
                _draw_tag(painter, QPointF(pos.x() + 9.0, pos.y() - 9.0),
                          site.name_zh, color)
        painter.setBrush(Qt.NoBrush)


def _draw_tag(painter: QPainter, pos: QPointF, text: str,
              color: QColor) -> None:
    """小标签：深色垫底 + 主题色文字，压在瓦片上也读得出。"""
    if not text:
        return
    fm = painter.fontMetrics()
    w = fm.horizontalAdvance(text) + 8
    h = fm.height() + 4
    rect_x, rect_y = pos.x() - 3.0, pos.y() - fm.ascent() - 2.0
    painter.save()
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(12, 16, 24, 170)))
    painter.drawRect(int(rect_x), int(rect_y), int(w), int(h))
    painter.setPen(QPen(color))
    painter.drawText(QPointF(pos.x() + 1.0, pos.y()), text)
    painter.restore()


def _format_tle_state(sats: List[Dict[str, Any]]) -> str:
    """TLE 出处与新鲜度的人话摘要：只陈述事实，不美化。"""
    sources: Dict[str, int] = {}
    ages: List[str] = []
    for sit in sats:
        src = str(sit.get("tle_source") or "unknown")
        sources[src] = sources.get(src, 0) + 1
        fresh = sit.get("tle_freshness") or {}
        age = fresh.get("age_days")
        status = fresh.get("status") or "none"
        ages.append(f"{status}" if age is None else f"{status} {age:.1f}天")
    src_text = ", ".join(f"{k}×{v}" for k, v in sorted(sources.items()))
    return f"{src_text}（{'/'.join(ages)}）" if ages else src_text


def _split_lonlat(points: List[Tuple[float, float]],
                  closed: bool = False) -> List[List[Tuple[float, float]]]:
    """按经度跳变 >180° 切段；``closed`` 时去掉重复的闭合点再切。

    切开的每段都**不能再把首点追加到尾部**：跨日界线的覆盖圈会切成两段，
    每段首末都贴着同一侧边缘，由 QPolygonF 自动闭合成短边；若把首点追加
    回去，等经纬/墨卡托地图上会从一端的 ±180 连到另一端，画出一条横穿
    全图的假边（2026-11-17 实测）。
    """
    src = list(points)
    if closed and len(src) > 1 and src[0] == src[-1]:
        src = src[:-1]
    chunks: List[List[Tuple[float, float]]] = []
    current: List[Tuple[float, float]] = []
    for lat, lon in src:
        if current and abs(lon - current[-1][1]) > 180.0:
            chunks.append(current)
            current = []
        current.append((lat, lon))
    if current:
        chunks.append(current)
    return chunks
