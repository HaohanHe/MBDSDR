# SPDX-License-Identifier: MIT
"""
MBDSDR 天空模式视图 (RF Sky View) — 对照 Stellarium 真实坐标数学
=====================================================================
方位角等距投影 (azimuthal equidistant) 显示卫星实时位置、太阳/月亮、
天线指向、未来过境列表与昼夜背景。

=== 坐标变换链（对照 Stellarium）===

Stellarium (StelCore.cpp:1072 updateTransformMatrices) 的天球变换链:

    J2000 (ICRS)
      --precession P (IAU 2006 P03)          StelCore.cpp:1081
      --nutation N  (IAU 2000B)
    -> 赤道坐标 (当前春分点/赤道, equinox-of-date)
      --Rz(GMST+lon) * Ry(90-lat)             StelObserver.cpp:229
    -> 地平坐标 (az/alt)
      --StelProjector (fisheye/az.eq.dist.)  StelProjectorClasses.cpp:363
    -> 屏幕像素

本模块卫星轨道计算使用 sgp4 标准传播（Vallado），坐标链为:

    sgp4 propagation -> TEME position/velocity (km, km/s)
      --Rz(-GMST)  [WGS-72 地球自转]           orbit.py:_gmst_days
    -> ECEF (地固坐标系)
      --ENU rotation [geodetic -> east/north/up]  orbit.py:geodetic_to_ecef
    -> 站心 ENU -> az/el/range/range_rate

此链与 Stellarium 链的对应关系：
  - TEME (True Equator Mean Equinox) ≈ Stellarium 的 equinox-of-date 赤道系。
    sgp4 直接输出在"当前赤道"下，因此不需要再做 P·N 岁差章动矩阵
    （Stellarium 对恒星/行星需要 P·N 从 J2000 转到 date，卫星不需要）。
  - Rz(GMST+lon)·Ry(90-lat) (Stellarium) ≡ R_ENU·Rz(-GMST) (本模块)。
    两者数学等价：前者从赤道系旋转到地平系，后者从 ECEF 旋转到站心 ENU。

简化项（对照 Stellarium，明确标注影响）:
  1. 极移 (polar motion): 忽略。影响 ~0.1-1 角秒，对 SDR 指向 (<0.1°) 可忽略。
  2. UT1-UTC 差值: 用 UTC 代替 UT1 计算 GMST。影响 <0.9 秒时间 = <0.004° 方位。
  3. 大气折射 (atmospheric refraction): **只加在显示层**。后端历表/轨道仍是
     几何高度；恒星/DSO/行星/太阳/月亮的**绘制位置与视高度读数**经
     display_apparent_alt_deg() 抬升（Stellarium RefractionExtinction.cpp 同款
     分段式，默认 1013.25 hPa / 10 °C）。卫星/过境/天线/热力图/GNSS 保持
     几何高度（指向/跟踪数据），读数处显式标「几何」。地平线本身严格
     alt=0，不随折射移动；日出日落时刻用几何 -0.833° 标准判据（其已含
     折射与视半径），不二次叠加。
  4. 章动 (nutation): sgp4 TEME 已隐含在 date 赤道下，不再叠加 IAU2000B N 矩阵。
  5. WGS-72 vs WGS-84: sgp4 内核用 WGS-72 (a=6378.135km, f=1/298.26)，
     站心坐标也用 WGS-72，保持一致。WGS-84 差异 ~0.5m，对方位无影响。

投影数学（Stellarium StelProjectorClasses.cpp:363-395 fisheye）:
  forward:  h=sqrt(vx²+vy²); f=atan2(h,-vz)/h; x=vx*f, y=vy*f
  backward: a=sqrt(x²+y²);  f=sin(a)/a;       vz=-cos(a)
  实现在 mbdsdr_ai/celestial_geometry.py:AzimuthalEquidistantProjection。

交互模型（Stellarium StelMovementMgr）:
  - 拖拽:   dragView (反投影前后两点 -> panView)  sky_interaction.py
  - 滚轮:   handleMouseWheel (指数 FOV 缩放)      sky_interaction.py
  - 点选:   cleverFind (角距拾取)                  sky_interaction.py
  - 双击:   moveToAltAzi (goto 居中)              sky_interaction.py

时间统一来自 mbdsdr_ai.new_spacetime.get_time_engine()（时间穿梭真实驱动），
不使用系统墙钟做天文计算。

设计风格：低饱和米白纸面 —— 米白 #F5F3EF 纸面、蓝灰 #5B7B8C 主色、
橙 #C4845C 强调色、绿 #6BA89A 真实数据、红 #B85C5C 警告。
字体优先 MiSans，禁用 emoji。

MBDSDR Project - AI定义无线电 - MIT License（独立实现）
呼号由用户在状态栏设置（未设置时角标显“呼号：未设置”），不写死。
"""

import logging
import math
import os
import re
import time
from functools import lru_cache

import numpy as np
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Tuple, Set

from mbdsdr_ai.time_format import resolve_tz_info
from mbdsdr_ai.link_status_text import fix_dimension_short

from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, Signal, QEvent
from PySide6.QtGui import (
    QPainter, QColor, QPen, QBrush, QFont, QFontMetrics,
    QPainterPath, QPolygonF, QTransform,
    QLinearGradient, QRadialGradient, QImage,
    QMouseEvent, QWheelEvent, QResizeEvent, QAction,
)
from PySide6.QtWidgets import QWidget, QFrame, QVBoxLayout, QLabel, QMenu

from constants import cons_of_talker

# 交互控制复用 mbdsdr_ai/sky_interaction.py (Stellarium 视角模型独立重实现):
from mbdsdr_ai.celestial_geometry import (
    AzimuthalEquidistantProjection,
    PerspectiveProjection,
    PROJECTION_INFO,
    StereographicProjection,
    make_projection,
    projection_names,
    GroundStation,
    gmst,
    vec_from_radec,
    vec_from_azalt,
    azalt_from_vec,
    azalt_from_vec_many,
    altaz_to_j2000,
    altaz_to_j2000_many,
    j2000_to_altaz,
    j2000_to_altaz_many,
    radec_from_vec,
    radec_from_vec_many,
)
from mbdsdr_ai.sky_interaction import (
    ViewState,
    SkyInteractionHandler,
    build_view_rotation,
    clip_segment_to_domain,
    direction_is_drawable,
    pick_object,
    sky_to_screen,
    sky_to_screen_many,
    screen_to_sky,
)
from mbdsdr_ai.sky_hud import build_hud as build_sky_hud
from mbdsdr_ai.sky_calibration import load_profile as sky_load_calibration_profile
from mbdsdr_ai.sky_pointing import apply_calibration as sky_apply_calibration
from mbdsdr_ai.sky_pointing import view_params as sky_view_params
from mbdsdr_ai import skyengine
from mbdsdr_ai import dso_orientation
from mbdsdr_ai.sat_catalog import (
    BUILTIN_CATNRS as _SAT_BUILTIN_CATNRS,
)
from mbdsdr_ai.skyengine import stars as _stars
from mbdsdr_ai.skyengine import constellations as _constel
from mbdsdr_ai.skyengine import xingguan as _xingguan
from mbdsdr_ai.skyengine import satellites as _sats
from mbdsdr_ai.skyengine import jtime as _jtime
from mbdsdr_ai.skyengine import twilight as _twilight
# 过境峰值仰角门与采样步长：与 sat_passes 同一事实源（本视图不再私藏 300/30）。
# 注意区分 VISIBLE_MIN_ALT_DEG=5°（当前可见/跟踪门）——本视图过境列表用的是
# 用户设置 effective_pass_min_elevation_deg（默认 10°，「这次过境值不值得列出来」）。
from mbdsdr_ai.sat_passes import (
    PASS_COARSE_STEP_S as _SAT_PASS_COARSE_STEP_S,
    PASS_FINE_STEP_S as _SAT_PASS_FINE_STEP_S,
)

try:
    import settings as _desktop_settings
    from settings import (
        effective_pass_min_elevation_deg,
        effective_pass_visibility_gate_deg,
        effective_pass_window_hours,
        effective_show_low_elevation_passes,
    )
except ImportError:  # pragma: no cover - 兼容 desktop 目录直接上 sys.path
    from . import settings as _desktop_settings  # type: ignore
    from .settings import (  # type: ignore
        effective_pass_min_elevation_deg,
        effective_pass_visibility_gate_deg,
        effective_pass_window_hours,
        effective_show_low_elevation_passes,
    )

from themes import relative_luminance, qss_font_size
from tokens import tokens, ui_font_families, ui_mono_families

#: 天空图没有卫星可画时的空态文案。判据只有「GSV 有没有进来」，而串口可能
#: 连着、只吐 GGA/RMC（有的模块默认关 GSV）——所以只报「没有卫星数据」，
#: 不写「未连接」（那是另一件事，且这里没有连接状态可依据）。
_GNSS_NO_DATA_TEXT = "GNSS 无卫星数据（未收到 GSV）"

_log = logging.getLogger(__name__)

# 触屏手势：双指捏合缩放 FOV + 单指拖动平移视角（Surface/平板）。
try:
    from touch_helpers import PinchZoomMixin
except Exception as exc:  # pragma: no cover
    _log.debug("触屏手势助手不可用，星图退回无捏合缩放: %s", exc)
    PinchZoomMixin = object  # type: ignore

# 情境音效（FR-11）：认出目标时按类别播自制短音；缺 QtMultimedia 时静默降级。
try:
    from situation_sound import SituationSound
except ImportError:  # pragma: no cover - 兼容 desktop 目录直接上 sys.path
    from .situation_sound import SituationSound  # type: ignore


# ============================================================================
# 暮光渐变 hex 表 (S4): 天顶 -> 地平多段 stops
# ============================================================================
# 夜/昼两张等长 stop 表, 按太阳高度驱动的 _sky_brightness b in [0,1]
# 逐 stop 混合。密度高于旧 3-stop 直通 lerp: 低空段更缓, 地平收口更亮,
# 视觉上接近 Stellarium 大气渐变的层次 (机制自研, 色值为公开天光常识)。
_TWILIGHT_NIGHT = [
    (0.00, "#05080F"),
    (0.35, "#0A1220"),
    (0.60, "#122031"),
    (0.80, "#1B2E42"),
    (0.93, "#24384C"),
    (1.00, "#2E4254"),
]
_TWILIGHT_DAY = [
    (0.00, "#3F6E9E"),
    (0.35, "#5E8FB8"),
    (0.60, "#82ACCB"),
    (0.80, "#A5C4DA"),
    (0.93, "#C6D9E6"),
    (1.00, "#DCE7EC"),
]


def _twilight_stops(brightness: float):
    """b=0 纯夜 -> b=1 纯昼 的暮光渐变 stops [(pos, QColor), ...]。"""
    b = max(0.0, min(1.0, float(brightness)))
    stops = []
    for (t1, c1), (_, c2) in zip(_TWILIGHT_NIGHT, _TWILIGHT_DAY):
        q1, q2 = QColor(c1), QColor(c2)
        stops.append((t1, QColor(
            int(q1.red() * (1 - b) + q2.red() * b),
            int(q1.green() * (1 - b) + q2.green() * b),
            int(q1.blue() * (1 - b) + q2.blue() * b))))
    return stops


def sun_glow_strength(sun_alt_deg: float) -> float:
    """日出/日落暖辉强度 0..1（SWE §4「日落方位暖红」的强度包络）。

    梯形帽：太阳贴近地平（alt∈[-6°,+3°]）最强——正是晨昏 reddening  peak；
    向夜侧 (-18° 天文夜) 与昼侧 (+15° 高日) 线性收 0。高日全天空已亮、
    深夜无散射，故两端无暖辉。纯函数，不读墙钟/不依赖 widget，便于断言。
    """
    a = float(sun_alt_deg)
    if a <= -18.0 or a >= 15.0:
        return 0.0
    if a < -6.0:
        return (a + 18.0) / 12.0        # -18→0, -6→1（晨昏渐强）
    if a <= 3.0:
        return 1.0                       # 地平峰区 [-6,+3]
    return 1.0 - (a - 3.0) / 12.0        # +3→1, +15→0（日升渐弱）


# ---------------------------------------------------------------------------
# 月球：可见性门、月相几何与亮区路径（纯函数，绘制层与拾取层共用同一事实源）
# ---------------------------------------------------------------------------
# 月球在地平线以上才画、才可点。绘制门与拾取门查询同一个常量/函数，
# 不各自持有阈值（上一轮「绘制门与拾取门同源」的延续）。
MOON_VISIBLE_MIN_ALT_DEG = 0.0

# 地平线严格是**几何地平** alt=0：折射只抬天体视高度，不抬地平线本身
# （否则等于把地平线一起抬，抵消折射的意义）。方位盘也以这条线为基准。
HORIZON_ALT_DEG = 0.0

# 历表缺失视直径时只画最小位置标记（不编造角直径）。
MOON_UNKNOWN_DIAMETER_RADIUS_PX = 2.0

# 大气消光系数 k 的取值域（单一定义，设置面板 schema 同口径）：
# 0=无消光；0.2=晴朗海平面（stars.EXTINCTION_K 默认）；0.5=雾霾。
EXTINCTION_K_MIN = 0.0
EXTINCTION_K_MAX = 0.5


def moon_visible(alt_deg: Optional[float]) -> bool:
    """月球是否应出现在天空图中（绘制与拾取同一判据）。"""
    try:
        return float(alt_deg) > MOON_VISIBLE_MIN_ALT_DEG
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# 大气折射（**显示层**）：几何高度 -> 视高度
# ---------------------------------------------------------------------------
# 后端（sgp4 轨道、历表）给出的高度角一律是几何高度，这里绝不回写。
# 仅天球对象（恒星/DSO/行星/太阳/月亮）的**绘制位置与视高度读数**用它；
# 卫星/过境/天线/热力图/GNSS 等指向与跟踪数据保持几何（见下方 _display_alt
# 与 _draw_objects 的注释）。
#
# 公式与分段口径对照 Stellarium RefractionExtinction.cpp:154-184（已逐行核）：
#   几何高度 > -3.54°  : Saemundsson (S&T 1986 / Meeus) 全式
#   -5.00° < h <= -3.54: 到 0 的线性过渡（避免分段跳变，Stellarium 同款）
#   h <= -5.00°        : 0（公式不再可信）
# 气压/温度修正因子 P/1010 * 283/(273+T) 与 Stellarium :151 一致。
#
# 默认口径：1013.25 hPa / 10 °C（标准大气，也是本仓 atmosphere.py 的默认值）。
# Stellarium 构造函数默认 1013 hPa/10 °C，与 1013.25 的差异 <0.03%，
# 在 1′ 显示精度下不可见（反见证 tests/test_sky_refraction.py）。
DISPLAY_REFRACTION_PRESSURE_HPA = 1013.25
DISPLAY_REFRACTION_TEMPERATURE_C = 10.0
_DISPLAY_REFR_MIN_GEO_ALT_DEG = -3.54       # Stellarium MIN_GEO_ALTITUDE_DEG
_DISPLAY_REFR_TRANSITION_WIDTH_DEG = 1.46   # Stellarium TRANSITION_WIDTH_GEO_DEG

ALT_FRAME_GEOMETRIC = "几何"
ALT_FRAME_APPARENT = "视(折射)"


def _refraction_scale(pressure_hpa: float, temperature_c: float) -> float:
    """气压/温度修正因子（度/角分口径，已除以 60）。"""
    return (float(pressure_hpa) / 1010.0) * 283.0 / (273.0 + float(temperature_c)) / 60.0


def display_refraction_delta_deg(
        geom_alt_deg: float,
        pressure_hpa: float = DISPLAY_REFRACTION_PRESSURE_HPA,
        temperature_c: float = DISPLAY_REFRACTION_TEMPERATURE_C) -> float:
    """几何高度 -> 视高度的抬升量（度，正值）。

    分段与 Stellarium 前向折射整数段一致；低于 -5° 返回 0。非有限输入
    返回 0（显示层不因缺测产生假抬升）。
    """
    try:
        h = float(geom_alt_deg)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(h):
        return 0.0
    scale = _refraction_scale(pressure_hpa, temperature_c)
    if h > _DISPLAY_REFR_MIN_GEO_ALT_DEG:
        x = math.radians(h + 10.3 / (h + 5.11))
        r = scale * (1.02 / math.tan(x) + 0.0019279)
        return max(0.0, r)
    if h > _DISPLAY_REFR_MIN_GEO_ALT_DEG - _DISPLAY_REFR_TRANSITION_WIDTH_DEG:
        h0 = _DISPLAY_REFR_MIN_GEO_ALT_DEG
        x0 = math.radians(h0 + 10.3 / (h0 + 5.11))
        r0 = scale * (1.02 / math.tan(x0) + 0.0019279)
        t = (h - (h0 - _DISPLAY_REFR_TRANSITION_WIDTH_DEG)) \
            / _DISPLAY_REFR_TRANSITION_WIDTH_DEG
        return max(0.0, r0 * t)
    return 0.0


def display_apparent_alt_deg(
        geom_alt_deg: float,
        pressure_hpa: float = DISPLAY_REFRACTION_PRESSURE_HPA,
        temperature_c: float = DISPLAY_REFRACTION_TEMPERATURE_C) -> float:
    """几何高度（度）-> 视高度（度）。"""
    return float(geom_alt_deg) + display_refraction_delta_deg(
        geom_alt_deg, pressure_hpa, temperature_c)


def display_apparent_alt_many(
        geom_alt_deg,
        pressure_hpa: float = DISPLAY_REFRACTION_PRESSURE_HPA,
        temperature_c: float = DISPLAY_REFRACTION_TEMPERATURE_C) -> np.ndarray:
    """`display_apparent_alt_deg` 的向量化镜像（标量版是事实源）。

    分段/系数与标量版逐字一致；测试对 -90..90° 密集采样逐点对拍。
    非有限输入原样返回（标量版对 NaN 也是 h + 0 = h）。
    """
    h = np.asarray(geom_alt_deg, dtype=float).reshape(-1)
    if h.size == 0:
        return h.copy()
    finite = np.isfinite(h)
    hh = np.where(finite, h, 0.0)
    scale = _refraction_scale(pressure_hpa, temperature_c)
    # h > -3.54°：Saemundsson。先把入参夹到该段，避免 h≈-5.11 时的极点。
    h1 = np.maximum(hh, _DISPLAY_REFR_MIN_GEO_ALT_DEG)
    x = np.radians(h1 + 10.3 / (h1 + 5.11))
    d_saem = np.maximum(0.0, scale * (1.02 / np.tan(x) + 0.0019279))
    # -5° < h <= -3.54°：到 0 的线性过渡（两端用与标量同一条公式）。
    h0 = _DISPLAY_REFR_MIN_GEO_ALT_DEG
    x0 = math.radians(h0 + 10.3 / (h0 + 5.11))
    r_h0 = scale * (1.02 / math.tan(x0) + 0.0019279)
    t = (hh - (h0 - _DISPLAY_REFR_TRANSITION_WIDTH_DEG)) \
        / _DISPLAY_REFR_TRANSITION_WIDTH_DEG
    d_lin = np.maximum(0.0, r_h0 * t)
    delta = np.where(
        hh > h0, d_saem,
        np.where(hh > h0 - _DISPLAY_REFR_TRANSITION_WIDTH_DEG, d_lin, 0.0))
    return np.where(finite, h + delta, h)


def format_alt_pair(geom_alt_deg: float,
                    pressure_hpa: float = DISPLAY_REFRACTION_PRESSURE_HPA,
                    temperature_c: float = DISPLAY_REFRACTION_TEMPERATURE_C,
                    digits: int = 1, compact: bool = False) -> str:
    """读数用「几何 + 视」双标注；两个模型各说各的，不合并成一个数。"""
    g = format_angle_deg(geom_alt_deg, digits=digits)
    a = format_angle_deg(display_apparent_alt_deg(
        geom_alt_deg, pressure_hpa, temperature_c), digits=digits)
    if compact:
        return f"{ALT_FRAME_GEOMETRIC} {g}·视 {a}"
    return f"{ALT_FRAME_GEOMETRIC} {g} / {ALT_FRAME_APPARENT} {a}"


# ---------------------------------------------------------------------------
# 星点笔/刷缓存：一帧有 400+ 种样式（颜色 8 步 × 直径 0.5px × alpha 8 步），
# 实测 QPen/QBrush 的构造占星空层 dots 耗时的一半以上；属性相同即复用。
# 缓存键完全由已量化的绘制属性构成，因此复用不改变任何像素。
# ---------------------------------------------------------------------------
_STAR_STYLE_CACHE_MAX = 4096
_star_pen_cache: Dict[Tuple[int, int, int, int, int], QPen] = {}
_star_brush_cache: Dict[Tuple[int, int, int, int], QBrush] = {}


def _star_pen(r: int, g: int, b: int, width_x2: int, alpha: int) -> QPen:
    """按已量化的样式复用 QPen（RoundCap 圆点笔）。"""
    key = (r, g, b, width_x2, alpha)
    pen = _star_pen_cache.get(key)
    if pen is not None:
        return pen
    if len(_star_pen_cache) >= _STAR_STYLE_CACHE_MAX:
        _star_pen_cache.clear()
    pen = QPen(QColor(r, g, b, alpha))
    pen.setWidthF(max(1.0, width_x2 / 2.0))
    pen.setCapStyle(Qt.RoundCap)
    _star_pen_cache[key] = pen
    return pen


def _star_label_limit_mag(fov_deg: float) -> float:
    """星名标签的视星等上限（按视场自适应）。

    拉远（≥60°）只给 V≤2.0 的具名亮星，避免整屏糊满；放大后逐步放开到
    5.5 等，让窄视场里的具名星也能看到名字。仅对 ``name`` 非空的星生效，
    无名星不编造名字。避让仍由既有 _queue_label 队列统一处理。
    """
    try:
        f = float(fov_deg)
    except (TypeError, ValueError):
        return 2.0
    if f >= 60.0:
        return 2.0
    if f >= 20.0:
        return 3.0
    if f >= 5.0:
        return 4.0
    return 5.5


# 中文**口语常用名** → 专名（搜索别名层）。
# 与 star_culture.json 的分工：那里是星官名（天狼/勾陈一/玉衡），是「读懂」
# 层；这里是大众日常说法（北极星/北斗七星/牛郎星），星表里查不到，但用户
# 就是这么叫的。只收录有明确专名一一对应（或整组）的说法，不猜、不编。
COMMON_STAR_ALIASES: Dict[str, Tuple[str, ...]] = {
    "北极星": ("Polaris",),
    "北斗七星": ("Dubhe", "Merak", "Phecda", "Megrez",
                 "Alioth", "Mizar", "Alkaid"),
    "北斗": ("Dubhe", "Merak", "Phecda", "Megrez",
             "Alioth", "Mizar", "Alkaid"),
    "牛郎星": ("Altair",),
    "牵牛星": ("Altair",),
}


# 类型名显示口径：信息卡/搜索副标题一律中文；目录里没收录的英文类型原样保留，不猜。
_KIND_LABEL_ZH = {
    "Space Station": "空间站",
    "Artificial Satellite": "人造卫星",
    "Weather Satellite": "气象卫星",
    "Amateur Satellite": "业余卫星",
    "Satellite": "卫星",
    "Moon": "月球",
    "Planet": "行星",
    "Star": "恒星",
    "Deep Sky Object": "深空天体",
    "Galaxy": "星系",
    "Nebula": "星云",
    "Cluster": "星团",
    "Cluster Nebula": "星团星云",
    "Double Star": "双星",
    "Supernova Remnant": "超新星遗迹",
    "Open Cluster": "疏散星团",
    "Globular Cluster": "球状星团",
}


def _kind_label_zh(label) -> str:
    """把类型名翻成中文展示；已是中文/未收录的值原样返回。"""
    s = str(label or "").strip()
    if not s:
        return ""
    if s in _KIND_LABEL_ZH:
        return _KIND_LABEL_ZH[s]
    return _KIND_LABEL_ZH.get(s.replace("_", " ").title(), s)


def star_search_terms(text: str) -> Tuple[str, ...]:
    """搜索词归一：返回原词 + 去掉末尾「星」的词（天狼星→天狼）。

    星官名通常不带「星」字（天狼/老人/大角/织女一），而口语常带。只去
    一个后缀、只对中文生效；不把「星星」「卫星」这类词剥成空串。
    """
    q = str(text or "").strip().lower()
    if not q:
        return ()
    if len(q) > 1 and q.endswith("星") and q[-2] not in "星星卫行":
        return (q, q[:-1])
    return (q,)


def common_star_alias_targets(text: str) -> Tuple[str, ...]:
    """搜索词命中的口语常用名对应的专名（无命中返回空）。

    按「完全相等或前缀」匹配别名键："北斗"与"北斗七"都指向北斗七星，
    "极星"不会误中来历不明的目标。
    """
    out: List[str] = []
    for term in star_search_terms(text):
        for alias, members in COMMON_STAR_ALIASES.items():
            if term == alias or alias.startswith(term):
                for nm in members:
                    if nm not in out:
                        out.append(nm)
    return tuple(out)


def star_catalog_status_text(selection, daylight_hidden: bool = False,
                             error: str = "") -> str:
    """状态卡「星表」行的事实文案（截断时如实写 N/M，不静默少画）。

    ``selection`` 为 ``star_catalog.StarSelection``（鸭子类型，测试可注入
    假对象）；``error`` 为加载/取数失败原因；``daylight_hidden`` 为白天
    整层消隐。三种「没有星」的原因分别说清，不和「0 颗」混为一谈。
    """
    if error:
        return str(error)
    if daylight_hidden:
        return "白天·不显示"
    if selection is None:
        return "—"
    try:
        n = int(selection.returned)
        avail = int(selection.available)
        limit = float(selection.limit_mag)
    except Exception as exc:
        _log.debug("星等门统计字段读取失败，按未知显示: %s", exc)
        return "—"
    if bool(getattr(selection, "truncated", False)):
        return f"已按上限显示 {n} / 可用 {avail}"
    if bool(getattr(selection, "beyond_catalog_limit", False)):
        return f"显示 {n} 颗 · 受目录上限 V{limit:.1f}"
    return f"显示 {n} 颗 · 极限 V{limit:.1f}"


def compass_labels() -> List[Tuple[float, str, bool]]:
    """方位盘标签：(az, 文本, 是否基点)。

    N/E/S/W 为基点（大号），其余每 30° 给数字度数（小号），保证"方位盘
    有度数标记"；0°=N，顺时针增（与 format_azimuth 一致）。
    """
    out: List[Tuple[float, str, bool]] = []
    cardinal = {0.0: "N", 90.0: "E", 180.0: "S", 270.0: "W"}
    for az in range(0, 360, 30):
        a = float(az)
        text = cardinal.get(a)
        out.append((a, text if text else f"{az}°", text is not None))
    return out


def moon_phase_cos_alpha(illum: Optional[float]) -> Optional[float]:
    """月相相位角余弦 cos α = 2·illum − 1（illum 为被照亮比例 [0,1]）。

    缺值/非有限返回 None——不拿 0（新月）或 0.5（弦月）冒充缺测。
    """
    if illum is None:
        return None
    try:
        k = float(illum)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(k):
        return None
    return max(-1.0, min(1.0, 2.0 * k - 1.0))


def planet_phase_illumination(phase_angle_deg: Optional[float]
                              ) -> Optional[float]:
    """行星被照亮比例 = 0.5·(1 + cos 相位角)。

    与信息卡同一算式（Meeus 相位角定义），不另立模型；缺测返回 None。
    """
    if phase_angle_deg is None:
        return None
    try:
        ang = float(phase_angle_deg)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(ang):
        return None
    return 0.5 * (1.0 + math.cos(math.radians(ang)))


def sunlit_state_label(sunlit: Optional[bool],
                       obj_type: str = "satellite",
                       status: Optional[str] = None) -> str:
    """受晒状态卡的唯一文案映射（不编造物理状态）。

    优先用后端 ``Illumination.status``（sunlit/umbra/penumbra/unknown）：
    半影不可二值化成「受晒」，必须如实写「半影（部分受照）」。
    没有 status 时退回快照的 ``sunlit`` 三态；None 既可能是后端没有太阳
    数据，也可能是半影——统一显示「未知」，绝不冒充受晒。
    非卫星对象没有受晒语义，显示占位「—」。
    """
    if obj_type != "satellite":
        return "—"
    s = (status or "").strip().lower()
    if s in ("umbra", "eclipse", "shadow"):
        return "地影"
    if s in ("penumbra", "partial"):
        return "半影（部分受照）"
    if s == "sunlit":
        return "受晒"
    if sunlit is True:
        return "受晒"
    if sunlit is False:
        return "地影"
    return "未知（无受晒数据）"


def optical_visibility_label(optical_visible: Optional[bool],
                             obj_type: str = "satellite") -> str:
    """光学可见性三态文案；未知不标「可见」，非卫星无此语义。"""
    if obj_type != "satellite":
        return "—"
    if optical_visible is True:
        return "可见"
    if optical_visible is False:
        return "不可见"
    return "未知"


def sunlit_is_eclipsed(sunlit: Optional[bool],
                       status: Optional[str] = None) -> bool:
    """是否应画「地影」视觉状态：只有本影（umbra / sunlit=False）才画。

    半影（status=penumbra）与 unknown/None **不画**——避免用假阴影表示
    「部分受照」或「无数据」。
    """
    s = (status or "").strip().lower()
    if s in ("penumbra", "partial", "unknown"):
        return False
    if s in ("umbra", "eclipse", "shadow"):
        return True
    return sunlit is False



def _tangent_basis(az_deg: float, alt_deg: float,
                   towards_az_deg: float, towards_alt_deg: float
                   ) -> Optional[Tuple[tuple, tuple, tuple]]:
    """在 (az, alt) 处建立指向目标的切向基 (v0, t_towards, t_perp)。

    方向在 **az/alt 空间的大圆切平面** 上计算，不经过屏幕坐标——"屏幕左右"
    近似只在视图中心成立，月亮跑到别处就会把亮区画反。目标与起点重合或
    对跖时切向不唯一，返回 None（不编造方向）。
    """
    v0 = vec_from_azalt(float(az_deg), float(alt_deg))
    v1 = vec_from_azalt(float(towards_az_deg), float(towards_alt_deg))
    dot = float(v0[0] * v1[0] + v0[1] * v1[1] + v0[2] * v1[2])
    t = (float(v1[0] - dot * v0[0]),
         float(v1[1] - dot * v0[1]),
         float(v1[2] - dot * v0[2]))
    norm = math.sqrt(t[0] ** 2 + t[1] ** 2 + t[2] ** 2)
    if norm < 1e-9:
        return None
    t = (t[0] / norm, t[1] / norm, t[2] / norm)
    # t_perp = v0 × t_towards
    p = (float(v0[1] * t[2] - v0[2] * t[1]),
         float(v0[2] * t[0] - v0[0] * t[2]),
         float(v0[0] * t[1] - v0[1] * t[0]))
    return (tuple(float(x) for x in v0), t, p)


def great_circle_offset_point(az_deg: float, alt_deg: float,
                              towards_az_deg: float, towards_alt_deg: float,
                              step_deg: float
                              ) -> Optional[Tuple[float, float]]:
    """从 (az, alt) 沿大圆朝目标方向走 step_deg 后的地平坐标。

    切向不唯一（重合/对跖）时返回 None。
    """
    basis = _tangent_basis(az_deg, alt_deg, towards_az_deg, towards_alt_deg)
    if basis is None:
        return None
    v0, t, _p = basis
    s = math.radians(float(step_deg))
    c, sn = math.cos(s), math.sin(s)
    v = (c * v0[0] + sn * t[0],
         c * v0[1] + sn * t[1],
         c * v0[2] + sn * t[2])
    return azalt_from_vec(v)


def great_circle_perpendicular_point(az_deg: float, alt_deg: float,
                                     towards_az_deg: float,
                                     towards_alt_deg: float,
                                     step_deg: float
                                     ) -> Optional[Tuple[float, float]]:
    """从 (az, alt) 沿大圆朝 **垂直于目标方向** 走 step_deg 后的地平坐标。

    用于测量月面在切向正交方向上的投影像素尺度（不同投影径向/切向缩放
    可能不同）。切向不唯一时返回 None。
    """
    basis = _tangent_basis(az_deg, alt_deg, towards_az_deg, towards_alt_deg)
    if basis is None:
        return None
    v0, _t, p = basis
    s = math.radians(float(step_deg))
    c, sn = math.cos(s), math.sin(s)
    v = (c * v0[0] + sn * p[0],
         c * v0[1] + sn * p[1],
         c * v0[2] + sn * p[2])
    return azalt_from_vec(v)


def angular_separation_deg(az1_deg: float, alt1_deg: float,
                           az2_deg: float, alt2_deg: float) -> float:
    """两天体在地平坐标下的大圆角距（度）。口径与历表无关，纯几何。

    用 atan2(|v1×v2|, v1·v2) 而不是 acos(v1·v2)：后者在 0° 附近条件数极差，
    单位向量点积的 1 位舍入误差就会放大成 sqrt(2·eps)=2.107e-8 rad，
    即 **1.207e-6°** 的虚假角距——正是「重复点算角距」在 1e-6° 量级上翻红
    的量纲来源（反证见 tests/test_sky_fast_time.py 的
    TestAngularSeparationConditioning + 该文件峰值一致性用例的注释）。叉积模在 0° 与 180°
    两端都良态，且两点完全相同时叉积恒为 0，返回值精确为 0。
    """
    v1 = vec_from_azalt(float(az1_deg), float(alt1_deg))
    v2 = vec_from_azalt(float(az2_deg), float(alt2_deg))
    dot = float(v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2])
    cx = v1[1] * v2[2] - v1[2] * v2[1]
    cy = v1[2] * v2[0] - v1[0] * v2[2]
    cz = v1[0] * v2[1] - v1[1] * v2[0]
    cross = math.sqrt(cx * cx + cy * cy + cz * cz)
    return math.degrees(math.atan2(cross, dot))


# ---------------------------------------------------------------------------
# 恒星：白天消隐 + 晨昏连续压暗
# ---------------------------------------------------------------------------
# -0.833° 是「日落」的标准天文定义：太阳中心低于地平 50′（34′ 大气折射 +
# 16′ 日面半径）。太阳高于该值按白天处理，恒星整层不画。
# 低于该值后**不再一档到底**：天空亮度仍随太阳高度连续变化，极限星等按
# ``skyengine.twilight`` 的背景亮度模型连续压低（晨昏各约 1 小时的真实过程）。
# 2026-11-06 之前只有这一个布尔门，太阳 −1° 时画出「白蓝天空 + 满屏 6.5 等星」
# 的物理不可能画面。模型本身是量级近似，口径与限制写在该模块 docstring 里。
STAR_DAYLIGHT_SUN_ALT_DEG = -0.833


# 银河使用有单独署名授权的全天光学全景；默认关闭，状态卡同时给出来源。
GALAXY_LAYER_NOTE = "未开启·Axel Mellinger"


def stars_hidden_by_daylight(sun_alt_deg: Optional[float]) -> bool:
    """太阳在地平上方（按日落阈值）时恒星整层隐藏（绘制门与拾取门同一判据）。

    太阳高度未知（历表未就绪）返回 False：无法断言是白天，就不假装是。
    """
    if sun_alt_deg is None:
        return False
    try:
        alt = float(sun_alt_deg)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(alt):
        return False
    return alt >= STAR_DAYLIGHT_SUN_ALT_DEG


def sky_phase_word(sun_alt_deg: Optional[float]) -> str:
    """太阳高度 -> 天色用词（标准晨昏分界，不是文学修辞）。

    分界取通行定义：日落 0°(图上含 -0.83° 蒙气差/半径修正)、民用 -6°、
    航海 -12°、天文 -18°。未知返回 "—"，绝不猜"夜"。
    """
    if sun_alt_deg is None:
        return "—"
    try:
        alt = float(sun_alt_deg)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(alt):
        return "—"
    if alt >= 0.0:
        return "白昼"
    if alt >= -6.0:
        return "民用暮光"
    if alt >= -12.0:
        return "航海暮光"
    if alt >= -18.0:
        return "天文暮光"
    return "深夜"


#: 校准档案的文件名；默认与 desktop_settings.json 同目录（用户配置目录）。
SKY_CALIBRATION_FILENAME = "sky_calibration.json"

#: 默认校准档案路径的显式覆盖点（测试/CI 用；生产进程不设即沿用配置目录）。
SKY_CALIBRATION_PATH_ENV = "MBDSDR_SKY_CALIBRATION_PATH"


def default_sky_calibration_path() -> str:
    """返回校准档案的默认绝对路径。

    沿用仓库既有的用户配置目录约定：与 ``settings.default_config_path()``
    （desktop_settings.json）同目录，文件名 ``sky_calibration.json``。
    ``MBDSDR_SKY_CALIBRATION_PATH`` 可显式覆盖整条路径；
    ``MBDSDR_SETTINGS_DIR`` 仍会把整个配置目录改到临时目录（测试兜底，
    保证不会写/读用户真实配置）。
    """
    override = os.environ.get(SKY_CALIBRATION_PATH_ENV)
    if override:
        return override
    # 走 settings 模块属性（而非 import 时绑定的函数），测试对
    # default_config_path 的隔离替换才能一并生效。
    return os.path.join(
        os.path.dirname(_desktop_settings.default_config_path()),
        SKY_CALIBRATION_FILENAME)


def calibration_note(profile: Dict[str, object]) -> str:
    """校准档案 → 界面文案「已校准（YYYY-MM-DD）」。

    日期取 ``verified_utc``；缺失/不可解析再取 ``created_utc``。两者都不
    可用时只说「已校准」——不拿今天冒充校准日期，也不显示偏置数值。
    """
    for key in ("verified_utc", "created_utc"):
        value = profile.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            moment = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        return f"已校准（{moment.year:04d}-{moment.month:02d}-{moment.day:02d}）"
    return "已校准"


def moon_lit_path(cos_alpha: float) -> QPainterPath:
    """单位半径月面亮区路径（局部坐标系: +x 指向太阳, +y 屏幕向下）。

    亮区 = 亮缘半圆 (+x 侧) ∪ 晨昏线半椭圆。晨昏线是月面大圆在视线上的
    投影，半短轴 = |cos α|、长轴 = 1；亮区面积比例恰为 (1+cos α)/2，
    即历表照度 illum——月牙/弦月/凸月/满月四态由同一条几何自动给出。
    """
    c = max(-1.0, min(1.0, float(cos_alpha)))
    path = QPainterPath()
    full = QRectF(-1.0, -1.0, 2.0, 2.0)
    # 亮缘半圆: 从 (0,-1) 经 (+1,0) 到 (0,+1)（+x = 朝向太阳）
    path.arcMoveTo(full, 90.0)
    path.arcTo(full, 90.0, -180.0)
    semi = abs(c)
    if semi < 1e-9:
        path.lineTo(0.0, -1.0)          # 弦月: 晨昏线是过月心的直线
    else:
        term = QRectF(-semi, -1.0, 2.0 * semi, 2.0)
        # 凸月 (c>0) 晨昏线向背阳侧凹；月牙 (c<0) 向向阳侧凸
        path.arcTo(term, 270.0, -180.0 if c >= 0.0 else 180.0)
    path.closeSubpath()
    return path


# 亮星名优先级：数值越小越先占位。亮星名（0.5）必须压过星座名（1.0），
# 普通星名（2.0 + vmag）最后。判定只走 is_prominent_star 一处。
LABEL_PRIORITY_PROMINENT_STAR = 0.5
LABEL_PRIORITY_CONSTELLATION = 1.0
LABEL_PRIORITY_NORMAL_STAR = 2.0
# 亮星门槛：V ≤ 2.0 或带专名（HYG proper）。阈值只此一处。
PROMINENT_STAR_VMAG = 2.0


def is_prominent_star(vmag, proper) -> bool:
    """是否亮星（单一判据）：视星等 ≤ PROMINENT_STAR_VMAG 或带专名。

    专名以星表 ``proper`` 字段为准（空串=无名）；无名暗星不因缺数据被当成
    亮星。非有限星等不参与「够亮」判定，但仍可凭专名入选。
    """
    try:
        m = float(vmag)
    except (TypeError, ValueError):
        m = math.inf
    if math.isfinite(m) and m <= PROMINENT_STAR_VMAG:
        return True
    return bool(str(proper or "").strip())


# 每档标签数量上限（P0..P4）。依据：160° B3 实测队列 55 条、避让保留 40，
# 座名 33 条是最大占用；一屏可读座名约 24，其余名额留给 DSO/星名。
# P1 由卫星/信号/干扰等操作对象与亮星名共用：亮星名实测最多 13 条
# （南半球 120° B3 银心场），旧的 4 条会把 9 条亮星名当卫星限额砍掉，
# 因此放到 20（与普通星名同额）。
LABEL_TIER_CAPS = (5, 20, 24, 12, 20)


def label_tier(priority: float) -> int:
    """标签优先级 -> 档位 P0..P4（0.0 行星 / 0.5 卫星+亮星名 / 1.0 星座 / 1.5 DSO / ≥2 普通星名）。"""
    p = float(priority)
    if p < 0.5:
        return 0
    if p < 1.0:
        return 1
    if p < 1.5:
        return 2
    if p < 2.0:
        return 3
    return 4


#: 宽 FOV 标签分桶网格（列, 行）。见 label_tier_keep 的 spread 参数。
LABEL_SPREAD_GRID = (4, 3)
#: 启用屏幕分桶的 FOV 门。取 65° = 座名渐显上界（CONSTEL_LABEL_FOV[1]）：
#: 再往里就是"盯着某一个座看"，名字本来就该跟着那个座集中，不该摊满屏。
LABEL_SPREAD_MIN_FOV_DEG = 65.0


def _spread_pick(rows, items, cap: int,
                 bounds: Tuple[float, float, float, float]) -> List[int]:
    """宽 FOV 名额分配：按屏幕网格轮转，别把名额全给中心那一圈。

    成因（实测，见 docs/learn/stellarium-constellation-labels.md）：旧逻辑只
    保留"离视场中心最近"的 cap 条，而标签是画在自己的锚点上的——150° 投影下
    中心角距压缩、星座名本就更靠近中心，于是 24 条名额被中心一圈吃光，
    屏幕边缘全空、中心挤成一坨。这里把屏幕划成 LABEL_SPREAD_GRID 个格子，
    每格内按"到格心距离"排序，然后逐轮每格取一条直到 cap：
    条数上限不变，但名字摊到全屏。
    """
    x0, y0, x1, y1 = bounds
    cols, nrows = LABEL_SPREAD_GRID
    cw = max(1.0, (float(x1) - float(x0)) / cols)
    ch = max(1.0, (float(y1) - float(y0)) / nrows)
    cells: Dict[Tuple[int, int], List[Tuple[float, int]]] = {}
    for _d, i in rows:
        pos = items[i][1]
        px, py = float(pos.x()), float(pos.y())
        cx = min(cols - 1, max(0, int((px - float(x0)) // cw)))
        cy = min(nrows - 1, max(0, int((py - float(y0)) // ch)))
        cell_cx = float(x0) + (cx + 0.5) * cw
        cell_cy = float(y0) + (cy + 0.5) * ch
        cells.setdefault((cy, cx), []).append(
            (math.hypot(px - cell_cx, py - cell_cy), i))
    for lst in cells.values():
        lst.sort()
    order = sorted(cells)
    picked: List[int] = []
    r = 0
    while len(picked) < cap:
        progressed = False
        for key in order:
            lst = cells[key]
            if r < len(lst):
                picked.append(lst[r][1])
                progressed = True
                if len(picked) >= cap:
                    break
        if not progressed:
            break
        r += 1
    return picked


def label_tier_keep(items, center_x: float, center_y: float,
                    caps: Tuple[int, ...] = LABEL_TIER_CAPS,
                    bounds: Optional[Tuple[float, float, float, float]] = None,
                    spread: bool = False,
                    spread_tiers: Tuple[int, ...] = (2,)) -> List[int]:
    """按档限流：每档只保留离视场中心最近的 cap 条。

    items: [(priority, pos, lines, color)]，pos 有 x()/y()。同档按距离升序，
    距离相同再按登记顺序（稳定）。这样被丢的是**远处**座名，不是随机或
    按目录顺序硬截断；近处用户正在看的名字不会被远处挤掉。

    spread=True（配合 bounds 屏幕矩形）改走 :func:`_spread_pick` 的屏幕分桶：
    条数上限不变，但名额摊到全屏。只在宽 FOV 用——窄 FOV 下"中心优先"仍然
    是对的语义，调用方按 LABEL_SPREAD_MIN_FOV_DEG 决定。

    spread_tiers 默认只作用于 P2（星座/星官名）：宽 FOV 下唯一会挤满 24 条
    名额的就是这一档（实测 31 区域名），而行星/卫星/星名本来就稀疏且分布
    全屏，改它们的挑选口径没有收益。
    """
    buckets: Dict[int, List[Tuple[float, int]]] = {}
    for i, (prio, pos, _lines, _color) in enumerate(items):
        tier = label_tier(prio)
        d = math.hypot(float(pos.x()) - float(center_x),
                       float(pos.y()) - float(center_y))
        buckets.setdefault(tier, []).append((d, i))
    keep: List[int] = []
    for tier, rows in buckets.items():
        cap = int(caps[tier]) if tier < len(caps) else 0
        if (spread and bounds is not None and cap > 0
                and tier in spread_tiers):
            keep.extend(_spread_pick(rows, items, max(0, cap), bounds))
            continue
        rows.sort(key=lambda r: (r[0], r[1]))
        keep.extend(i for _d, i in rows[:max(0, cap)])
    return sorted(keep)


def label_boxes_keep(items: List[Tuple[float, float, float, float, float]],
                     pad: float = 2.0) -> List[int]:
    """二维标签碰撞剔除（纯函数，便于无头断言）。

    items: [(priority, x0, y0, x1, y1)]，priority 越小越优先；返回保留的下标。
    按优先级（同级按传入顺序）逐个放置，与已放置框（四周各留 pad）相交即剔除。
    星名/座名/行星标签因此在密集天区不互相压字，缩放变密时低优先级先消失。
    """
    order = sorted(range(len(items)), key=lambda i: (items[i][0], i))
    placed: List[Tuple[float, float, float, float]] = []
    keep: List[int] = []
    for i in order:
        _prio, x0, y0, x1, y1 = items[i]
        if any(x0 < px1 + pad and x1 > px0 - pad
               and y0 < py1 + pad and y1 > py0 - pad
               for px0, py0, px1, py1 in placed):
            continue
        placed.append((x0, y0, x1, y1))
        keep.append(i)
    return sorted(keep)


def _traj_alpha(i: int, n: int, base: int = 110,
                fade_frac: float = 0.15) -> int:
    """轨迹第 i 段（共 n 个可见点，n-1 段）的 alpha：两端 fade_frac
    比例段数内线性渐入/渐出，中段恒 base。"""
    if n < 2 or i < 0 or i >= n - 1:
        return 0
    fade = max(1, int(round(n * fade_frac)))
    ramp = min(i + 1, n - 1 - i)
    return int(base * min(1.0, ramp / float(fade)))


def _horizon_crossing(az1: float, el1: float,
                      az2: float, el2: float) -> Tuple[float, float]:
    """两点间 el=0 的穿越点（az 取最短弧插值），用于把轨迹精确截到地平线。

    单纯"过滤掉 el<=0 的点再连线"会在「落下—升起」之间拉出一条横跨天空的
    直弦（实测 10 分钟弧里 ISS 落/升各一次很常见）；这里按仰角线性插值出
    穿越点，两端都补到 el=0，线就不会离开地平线。
    """
    denom = float(el1) - float(el2)
    t = 0.0 if abs(denom) < 1e-12 else float(el1) / denom
    t = max(0.0, min(1.0, t))
    # 方位取最短弧（跨 0/360 时不绕远路）
    d_az = ((float(az2) - float(az1) + 180.0) % 360.0) - 180.0
    az = (float(az1) + t * d_az) % 360.0
    return az, 0.0


def split_visible_track(points: List[Tuple[float, float]]
                        ) -> List[List[Tuple[float, float]]]:
    """把 (az, el) 序列按地平线拆成若干可见段，两段端部补到 el=0。

    返回的每段都满足：所有点 el >= 0，且首尾点（若能穿越）正好在地平线上。
    这样绘制层逐段连线，既不会连出跨天空的直弦，也不会在线离开地平处
    出现"悬空"的端点。
    """
    runs: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    prev: Optional[Tuple[float, float]] = None
    for az, el in points:
        p = (float(az), float(el))
        if p[1] > 0.0:
            if prev is not None and prev[1] <= 0.0:
                if cur:
                    cur.append(_horizon_crossing(cur[-1][0], cur[-1][1],
                                                 p[0], p[1]))
                else:
                    cur.append(_horizon_crossing(prev[0], prev[1], p[0], p[1]))
            cur.append(p)
        else:
            if cur:
                cur.append(_horizon_crossing(cur[-1][0], cur[-1][1],
                                             p[0], p[1]))
                if len(cur) >= 2:
                    runs.append(cur)
                cur = []
        prev = p
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def selection_crosshair_geometry(t: float, base_radius: float = 14.0,
                                 amp: float = 1.6, period: float = 2.0,
                                 dash_sweep: float = 30.0
                                 ) -> Dict[str, object]:
    """选中十字标记的纯几何：4 段 90° 等分圆弧 + 2s 呼吸半径（SWE 同形）。

    时间 t（秒）由调用方注入，不读墙钟——断言可复现（见
    tests/test_selection_crosshair.py）。角度用 Qt drawArc 约定：0°=3 点钟、
    逆时针为正，4 段中心落在 0/90/180/270。返回
    {"radius": 呼吸后半径, "period": 周期, "dashes": [(起始角°, 跨度°)]}。
    """
    r = float(base_radius) + float(amp) * math.sin(
        2.0 * math.pi * float(t) / float(period))
    half = float(dash_sweep) / 2.0
    dashes = [(c - half, float(dash_sweep)) for c in (0.0, 90.0, 180.0, 270.0)]
    return {"radius": r, "period": float(period), "dashes": dashes}


def breathing_ring_radius(t: float, base_radius: float = 16.0,
                          amp: float = 1.6, period: float = 2.0) -> float:
    """月/行星选中标记的呼吸环半径（SWE 同形，2s 一吸一呼）。纯函数、
    时间注入不读墙钟，便于确定性断言。"""
    return float(base_radius) + float(amp) * math.sin(
        2.0 * math.pi * float(t) / float(period))


def observer_alt_m(observer: Optional[Dict[str, float]],
                   default: float = 0.0) -> float:
    """观测站海拔（米），**None 安全**。

    ``dict.get("alt_m", default)`` 只兜「键缺失」，不兜「键存在但值是 None」——
    而 GNSS 只给 RMC 级定位时 ``altitude_m`` 正是 None。``float(None)`` 会直接
    抛 TypeError，``None / 1000.0`` 也是。本函数是全视图唯一的取海拔入口；
    新代码不要再写 ``observer.get("alt_m", 0.0)``。
    """
    if not observer:
        return default
    alt = observer.get("alt_m")
    if alt is None:
        return default
    try:
        val = float(alt)
    except (TypeError, ValueError):
        return default
    return val if math.isfinite(val) else default


def format_observer_chip(observer: Optional[Dict[str, float]]) -> str:
    """左下角观测站读数：有坐标给「10.00°N 20.00°E 50m」，未设置给「未设置」。

    诚实空状态——绝不编造城市/坐标（红线：不写死站址）。纯函数便于确定性断言。
    """
    if not observer:
        return "未设置"
    try:
        lat = float(observer.get("lat"))
        lon = float(observer.get("lon"))
    except (TypeError, ValueError):
        return "未设置"
    ns = "N" if lat >= 0.0 else "S"
    ew = "E" if lon >= 0.0 else "W"
    txt = (f"{format_angle_deg(abs(lat), digits=2)}{ns} "
           f"{format_angle_deg(abs(lon), digits=2)}{ew}")
    alt = observer.get("alt_m")
    if alt is not None:
        try:
            txt += f" {_format_number(float(alt), 0, 'm')}"
        except (TypeError, ValueError):
            pass
    return txt


# ============================================================================
# 屏幕读数格式化：唯一实现（「每个数字的可信度」）
# ----------------------------------------------------------------------------
# 纪律：界面上出现的每个数值都必须经这里格式化，绘制/信息卡/过境面板不再
# 各自拼 f-string。每个函数都写出单位；时间注明 UTC 或本地 + 偏移。
#
# 舍入策略（防「显示精度把误差藏起来」）：
#   * 非零但按显示精度会舍成 0 的量 -> 显示 "<0.1°"（负值 ">-0.1°"），
#     绝不把 0.04° 冒充成 0°；
#   * 百分数在 0/100 边界自动多给一位（99.6% 不显示成 100%，0.04% 不显示
#     成 0.0%），最多补到 4 位小数。
# ============================================================================
AU_KM = 149597870.7

# 16 方位名：方位角语义（N/NE/E…）与度数同时显示，不让人猜 0° 是哪边。
_COMPASS_16 = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
               "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
# 8 方位中文名（人话视轴行用：比 16 方位短，不会撑破卡宽）。
_COMPASS_8_CN = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")


def _round_half_up(value: float, digits: int) -> float:
    """四舍五入（远离零），不随 Python 的 banker's rounding 抖动。"""
    q = 10.0 ** int(digits)
    v = float(value)
    return math.copysign(math.floor(abs(v) * q + 0.5) / q, v)


def compass_point(azimuth_deg: float) -> str:
    """方位角的 16 方位名（0°=N，顺时针）。"""
    az = float(azimuth_deg) % 360.0
    return _COMPASS_16[int((az + 11.25) // 22.5) % 16]


def _format_number(value: float, digits: int, unit: str,
                   signed: bool = False) -> str:
    """数值 + 单位的统一格式化（角度/距离/星等/角径共用这一处）。

    非零却被显示精度舍成 0 时返回 "<precision<unit>"（负值 ">-precision"），
    明确告诉读者「比显示精度还小」，而不是给一个会被误读的 0。
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    d = max(0, int(digits))
    step = 10.0 ** (-d)
    r = _round_half_up(v, d)
    if v != 0.0 and r == 0.0:
        return f"{'>-' if v < 0 else '<'}{step:.{d}f}{unit}"
    if signed:
        return f"{r:+.{d}f}{unit}"
    return f"{r:.{d}f}{unit}"


def format_angle_deg(value: float, digits: int = 1,
                     signed: bool = False) -> str:
    """仰角/相位角/太阳高度等（°）。"""
    return _format_number(value, digits, "°", signed=signed)


def format_azimuth(azimuth_deg: float, digits: int = 1) -> str:
    """方位角：度数 + 16 方位名（例 "210.3° SW"）。0°=北，顺时针。"""
    try:
        az = float(azimuth_deg)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(az):
        return "—"
    wrapped = az % 360.0
    # 359.96° 舍入成 360.0° -> 折回 0.0°（显示成 360.0° 会让人以为越界）
    if _round_half_up(wrapped, digits) >= 360.0:
        wrapped = 0.0
    return f"{format_angle_deg(wrapped, digits)} {compass_point(wrapped)}"


def format_dms_deg(value: float, signed: bool = True,
                   digits: int = 1) -> str:
    """度分秒（赤纬等）：+ 40°42'46.1"。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    sign = "-" if v < 0 else ("+" if signed else "")
    a = abs(v)
    d = int(a)
    rem = (a - d) * 60.0
    m = int(rem)
    s = _round_half_up((rem - m) * 60.0, digits)
    if s >= 60.0:
        s -= 60.0
        m += 1
    if m >= 60:
        m -= 60
        d += 1
    if a > 0.0 and d == 0 and m == 0 and s == 0.0:
        return f"{sign}<{10.0 ** -digits:.{digits}f}\""
    return f"{sign}{d:3d}°{m:02d}'{s:0{3 + digits}.{digits}f}\""


def format_hms_ra(ra_deg: float, digits: int = 1) -> str:
    """赤经时分秒：12h 34m 56.7s。"""
    try:
        v = float(ra_deg)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    h = (v % 360.0) / 15.0
    hh = int(h)
    mm_all = (h - hh) * 60.0
    mm = int(mm_all)
    ss = _round_half_up((mm_all - mm) * 60.0, digits)
    if ss >= 60.0:
        ss -= 60.0
        mm += 1
    if mm >= 60:
        mm -= 60
        hh = (hh + 1) % 24
    if v > 0.0 and hh == 0 and mm == 0 and ss == 0.0:
        return f"<{10.0 ** -digits:.{digits}f}s"
    return f"{hh:02d}h {mm:02d}m {ss:0{3 + digits}.{digits}f}s"


def local_sidereal_time_deg(jd_ut1: float, lon_deg: float) -> float:
    """地方恒星时（度，0..360）。与后端同一 GMST 定义，不另造公式。"""
    return (gmst(float(jd_ut1)) + float(lon_deg)) % 360.0


def format_view_axis(az_deg: float, alt_deg: float) -> str:
    """摄像机视轴读数：AZ（16 方位）+ ALT（几何高度）。

    例 ``AZ 123.4° ESE · ALT 45.0°``。专业数值行只放数值与单位，保证
    240px 卡片里不超宽；中文人话另见 :func:`format_view_axis_human`。
    """
    return f"AZ {format_azimuth(az_deg)} · ALT {format_angle_deg(alt_deg)}"


def _compass_name_8_cn(azimuth_deg: float) -> str:
    """方位角的中文 8 方位名（0°=北，顺时针，每档 45°）。"""
    try:
        az = float(azimuth_deg)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(az):
        return ""
    return _COMPASS_8_CN[int((az % 360.0 + 22.5) // 45.0) % 8]


def _altitude_short_cn(alt_deg: float) -> str:
    """高度角的短档中文名（区间左闭右开，边界值归入上界所在档）。

    < -6° 地平线下；[-6°, 5°) 贴近地平；[5°, 30°) 低空；
    [30°, 60°) 中天；[60°, 85°) 高空；>= 85° 天顶。
    """
    try:
        alt = float(alt_deg)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(alt):
        return ""
    if alt < -6.0:
        return "地平线下"
    for upper, label in ((5.0, "贴近地平"), (30.0, "低空"),
                         (60.0, "中天"), (85.0, "高空")):
        if alt < upper:
            return label
    return "天顶"


def format_view_axis_human(az_deg: float, alt_deg: float) -> str:
    """视轴的人话短句：``朝向东南 · 仰角中天``。

    方位用 8 方位（比 16 方位短），高度用 6 个短档；中文词间不加空格，
    保证最长档（``朝向西南 · 仰角贴近地平``）也不超过卡内 158px。
    非有限值返回空串（不编造方向，由调用方给空态）。
    """
    az_cn = _compass_name_8_cn(az_deg)
    alt_cn = _altitude_short_cn(alt_deg)
    if not az_cn or not alt_cn:
        return ""
    return f"朝向{az_cn} · 仰角{alt_cn}"


def star_catalog_credit_text() -> str:
    """星表来源署名（从 npz meta 读取；缺 meta 时如实说不可用）。"""
    try:
        from mbdsdr_ai.skyengine.star_catalog import get_catalog
        meta = get_catalog().meta
    except Exception as exc:
        _log.debug("星表 meta 不可用，署名写「来源不可用」: %s", exc)
        return "来源不可用"
    src = str(meta.get("source") or "").strip()
    lic = str(meta.get("source_license") or "").strip()
    if not src or not lic:
        return "来源元数据不完整"
    # 显示用短名：保留数据库名与版本，去掉冗余的 "Database" 词。
    src = re.sub(r"\s+Database\b", "", src)
    return f"{src} · {lic}"


def dso_magnitude(entry) -> Optional[float]:
    """DSO 星等；缺失/非有限一律返回 None（不拿 0 顶替）。"""
    try:
        v = getattr(entry, "magnitude", None)
        if v is None:
            return None
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def dso_size_arcmin(entry) -> Optional[float]:
    """DSO 长轴视大小（角分）；缺失/<=0 返回 None（0 在目录里是未测）。"""
    try:
        v = getattr(entry, "size_arcmin", None)
        if v is None:
            return None
        v = float(v)
        if not math.isfinite(v) or v <= 0.0:
            return None
        return v
    except (TypeError, ValueError):
        return None


def dso_distance_ly(entry) -> Optional[float]:
    """DSO 距离（ly）：只认目录视差换算值；缺失/非法/来源不明 → None。"""
    try:
        pc = getattr(entry, "distance_pc", None)
        if pc is None:
            return None
        pc = float(pc)
        source = str(getattr(entry, "distance_source", "") or "")
    except (TypeError, ValueError):
        return None
    if not math.isfinite(pc) or pc <= 0.0 or source != "openngc_parallax":
        return None
    return pc * 3.26156


def format_dso_distance_ly(ly: float) -> str:
    """视差距离只保留两位有效数字（5866.5 → 5900），不假装精确到光年。"""
    try:
        v = float(ly)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v) or v <= 0.0:
        return "—"
    exp = math.floor(math.log10(v))
    step = 10.0 ** (exp - 1)
    rounded = _round_half_up(v / step, 0) * step
    return _format_number(rounded, max(0, 1 - exp), "")


def dso_position_angle(entry) -> Optional[float]:
    """DSO 长轴位置角（度）；缺失/非有限/越界返回 None（不猜）。"""
    try:
        v = getattr(entry, "position_angle_deg", None)
        if v is None:
            return None
        v = float(v)
        return v if math.isfinite(v) and 0.0 <= v < 360.0 else None
    except (TypeError, ValueError):
        return None


AXIS_RATIO_SOURCE_CATALOG = "catalog"
AXIS_RATIO_SOURCE_ESTIMATED = "estimated"
AXIS_RATIO_SOURCE_UNKNOWN = "unknown"


def dso_axis_ratio(entry) -> Optional[float]:
    """星系短轴/长轴轴比；只有长短轴都有值时才非 None。

    单一事实源：优先读数据线的 ``entry.axis_ratio``（仅长短轴都在时为
    minor/major，否则 null）；字段不存在时用 ``size_minor_arcmin /
    size_arcmin`` 推导。任一轴缺失/非法一律 None，不拿 0 或 0.55 冒充。
    """
    try:
        raw = getattr(entry, "axis_ratio", None)
    except Exception as exc:
        _log.debug("轴比字段读取失败，按未声明处理: %s", exc)
        raw = None
    if raw is not None:
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and 0.0 < v <= 1.0 else None
    size = dso_size_arcmin(entry)
    if size is None:
        return None
    try:
        minor = getattr(entry, "size_minor_arcmin", None)
        if minor is None:
            return None
        minor = float(minor)
        if not math.isfinite(minor) or minor <= 0.0:
            return None
        ratio = minor / size
        if ratio <= 0.0 or ratio > 1.0:
            return None
        return ratio
    except (TypeError, ValueError):
        return None


def dso_axis_ratio_source(entry) -> str:
    """轴比来源三态：catalog / estimated / unknown。

    没有轴比值一定是 unknown（不许估计值冒充目录值）。有值时优先采用
    数据线声明的 ``entry.axis_ratio_source``；未声明按 catalog 计——只有
    长短轴都在目录里才推得出轴比。
    """
    ratio = dso_axis_ratio(entry)
    try:
        declared = str(getattr(entry, "axis_ratio_source", "") or "").strip().lower()
    except Exception as exc:
        _log.debug("轴比来源字段读取失败，按未声明处理: %s", exc)
        declared = ""
    if declared == AXIS_RATIO_SOURCE_UNKNOWN:
        return AXIS_RATIO_SOURCE_UNKNOWN
    if declared in (AXIS_RATIO_SOURCE_CATALOG, AXIS_RATIO_SOURCE_ESTIMATED):
        # 声明了来源却没有可用轴比 → 仍是未知，不允许空值挂 estimated。
        return declared if ratio is not None else AXIS_RATIO_SOURCE_UNKNOWN
    return (AXIS_RATIO_SOURCE_CATALOG if ratio is not None
            else AXIS_RATIO_SOURCE_UNKNOWN)


def dso_label_text(entry) -> str:
    """DSO 标签：中文名/常用名优先，缺失退回编号；永不返回空串。"""
    for attr in ("display_name", "zh_name", "name"):
        try:
            val = getattr(entry, attr, None)
        except Exception as exc:
            _log.debug("DSO 名称字段 %s 读取失败，尝试下一个: %s", attr, exc)
            val = None
        if val is None:
            continue
        txt = str(val).strip()
        if txt:
            return txt
    return "深空天体"


def format_distance_km(km: float, digits: int = 2) -> str:
    """站心距离（km）。"""
    return _format_number(km, digits, " km")


def format_distance_ly(ly: float, digits: int = 1) -> str:
    """恒星距离（ly，光年）。"""
    return _format_number(ly, digits, " ly")


def format_distance_au(au: float, digits: int = 3) -> str:
    """行星/太阳距离：AU + 十进制换算（万/亿 km），单位写明不缩写。"""
    try:
        v = float(au)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    km = v * AU_KM
    a = abs(km)
    if a >= 1e8:
        q, unit = 1e8, "亿 km"
    elif a >= 1e4:
        q, unit = 1e4, "万 km"
    else:
        q, unit = 1.0, "km"
    au_txt = _format_number(v, digits, " AU")
    return f"{au_txt} · {km / q:,.1f} {unit}"


def format_magnitude(mag: float, digits: int = 2) -> str:
    """视星等（mag）——单位写在读数里，不只给一个裸数。"""
    return _format_number(mag, digits, " mag")


def format_arcsec(arcsec: float, digits: int = 1) -> str:
    """视直径/角径（″）。至少 1 位小数：1.4″ 不显示成 1″。"""
    return _format_number(arcsec, digits, "″")


def format_arcmin(arcmin: float, digits: int = 1) -> str:
    """视大小（′）。至少 1 位小数：1.4′ 不显示成 1′。"""
    return _format_number(arcmin, digits, "′")


def format_percent(fraction: float, digits: int = 1) -> str:
    """被照亮比例 [0,1] -> 百分数；0/100 边界自动多给一位精度。"""
    try:
        v = float(fraction)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    pct = v * 100.0
    d = max(0, int(digits))
    # 99.6% 不显示成 100%、0.04% 不显示成 0.0%：边界处补精度，最多 4 位。
    while d < 4 and 0.0 < pct < 100.0 \
            and _round_half_up(pct, d) in (0.0, 100.0):
        d += 1
    return f"{_round_half_up(pct, d):.{d}f}%"


def format_speed_kms(value: float, digits: int = 2) -> str:
    """径向速度（km/s）。"""
    return _format_number(value, digits, " km/s", signed=True)


def format_frequency_mhz(hz: float, digits: int = 1) -> str:
    """频率（MHz）。"""
    try:
        return _format_number(float(hz) / 1e6, digits, " MHz")
    except (TypeError, ValueError):
        return "—"


def format_frequency_hz(hz: float, digits: int = 0) -> str:
    """频率/多普勒（Hz，带符号）。"""
    return _format_number(hz, digits, " Hz", signed=True)


def _utc_datetime(when) -> Optional[datetime]:
    """datetime 或 unix 秒 -> 带 UTC tzinfo 的 datetime；缺值返回 None。"""
    if when is None:
        return None
    if isinstance(when, datetime):
        dt = when
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    try:
        return datetime.fromtimestamp(float(when), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def format_utc_time(when, fmt: str = "%H:%M") -> str:
    """UTC 时刻（调用处的行标签必须写明 UTC）。"""
    dt = _utc_datetime(when)
    return "—" if dt is None else dt.strftime(fmt)


def format_utc_datetime(when) -> str:
    """UTC 日期时刻（含 UTC 后缀）。"""
    dt = _utc_datetime(when)
    return "—" if dt is None else dt.strftime("%Y-%m-%d %H:%M UTC")


def format_duration_s(seconds: float) -> str:
    """时间跳转量（带符号）：秒 / 分钟 / 小时，随量级换单位。"""
    try:
        v = float(seconds)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    if abs(v) < 60.0:
        return f"{v:+.0f} 秒"
    if abs(v) < 3600.0:
        return f"{v / 60.0:+.1f} 分钟"
    return f"{v / 3600.0:+.2f} 小时"


def format_local_time(when, tz=None, fmt: str = "%H:%M:%S") -> str:
    """本地时刻 + 明确的 UTC 偏移，例 "03:06:07 (UTC+08:00)"。

    tz 缺省用系统本地时区；偏移由 tzinfo 在该时刻给出，夏令时切换自动正确
    （调用 `astimezone`，不手算固定偏移）。

    系统时区规则不可发现时，时区退到冻结偏移（``resolve_tz_info`` 的
    ``fixed-offset``），此时在读数后追加降级说明——这行时钟不代表跨夏令时
    仍正确，不能让用户误读。
    """
    dt = _utc_datetime(when)
    if dt is None:
        return "—"
    if tz is not None:
        local, note = dt.astimezone(tz), ""
    else:
        res = resolve_tz_info()
        local, note = dt.astimezone(res.tz), res.note
    off = local.utcoffset()
    secs = int((off or timedelta(0)).total_seconds())
    sign = "+" if secs >= 0 else "-"
    mins = abs(secs) // 60
    text = f"{local.strftime(fmt)} (UTC{sign}{mins // 60:02d}:{mins % 60:02d})"
    return f"{text} · {note}" if note else text


def format_satellite_description(alt_deg: float, range_km: float,
                                 range_rate_kms: float) -> str:
    """卫星一句话读数（视图快转重算与 SatelliteTracker 共用同一口径）。"""
    return (f"仰角 {format_angle_deg(alt_deg)} · "
            f"距离 {format_distance_km(range_km)} · "
            f"径向速度 {format_speed_kms(range_rate_kms)}")


# ============================================================================
# 数据类型
# ============================================================================


# ============================================================================
# 行星层 (Stellarium 首屏玩法: 火/木/金等行星标记+标签)
# ============================================================================
# 位置计算复用 mbdsdr_ai/astronomy/planets.py (Meeus 低精度历表, 已入库
# 并对拍 de440s)。样式色值为公开天文常识级配色, 非上游代码。
# zh 为文化对位层主标签; en 进信息卡 aliases。
_PLANET_STYLE: Dict[str, Dict[str, object]] = {
    "mercury": {"zh": "水星", "color": (158, 158, 164)},
    "venus":   {"zh": "金星", "color": (244, 238, 214)},
    "mars":    {"zh": "火星", "color": (221, 112,  80)},
    "jupiter": {"zh": "木星", "color": (235, 215, 178)},
    "saturn":  {"zh": "土星", "color": (240, 226, 158)},
    "uranus":  {"zh": "天王星", "color": (159, 219, 229)},
    "neptune": {"zh": "海王星", "color": (122, 152, 240)},
}


class SkyObject:
    """天空中的对象（卫星/信号源/干扰源/日月）。"""

    def __init__(
        self,
        name: str,
        azimuth_deg: float,
        elevation_deg: float,
        obj_type: str = "satellite",
        frequency_hz: Optional[float] = None,
        signal_strength_db: float = 0.0,
        description: str = "",
        color: str = "",
        sunlit: Optional[bool] = None,
        sunlit_status: Optional[str] = None,
        boundary_uncertainty_s: Optional[float] = None,
        range_rate_kms: Optional[float] = None,
        range_km: Optional[float] = None,
        optical_visible: Optional[bool] = None,
    ):
        self.name = name
        self.azimuth_deg = azimuth_deg  # 方位角 0-360°（北=0，东=90）
        self.elevation_deg = elevation_deg  # 仰角 -90..90°
        self.obj_type = obj_type  # satellite / signal / interferer / sun / moon / custom
        # 下行频率（Hz）：None = 目录未登记。**不是 0 Hz**——0 会被排序/多普勒/
        # 调谐等消费方当成真实频点。所有消费方必须先判 None 再比较大小。
        self.frequency_hz = frequency_hz
        self.signal_strength_db = signal_strength_db
        self.description = description
        self.color = color
        # 受晒状态：True=受晒 / False=地影 / None=后端未提供（或半影不确定）。
        # 本视图**不自己算**物理判据，只消费后端快照字段；None 时按「未知」
        # 显示且不画阴影，绝不把默认值当成受晒。
        self.sunlit = sunlit
        # 后端 Illumination.status 原文（sunlit/umbra/penumbra/unknown）。
        # 有 status 时优先按它显示（半影不可二值化，别压成「受晒」）；
        # 快照未提供时保持 None，状态卡退回 sunlit 三态口径。
        self.sunlit_status = sunlit_status
        # 影边界时间不确定度（秒）：**内部保留、不对用户展示**。用于解释
        # 卫星刚进/出影时三态跳变（相邻两帧状态翻面仍在 ±uncertainty 内
        # 属正常抖动，不是数据错误）。只消费后端快照字段。
        self.boundary_uncertainty_s = boundary_uncertainty_s
        # 站心径向速度 (km/s)：正值 = 远离观测者。None = 未提供（不拿 0 冒充）。
        # 多普勒必须读这个字段，**不要**再从 description 文本里正则抠数字：
        # 文案只保留 2 位小数（10 m/s），437 MHz 上就是 ~14 Hz 量化误差，
        # 且改一次文案就会静默变成 0 Hz。
        self.range_rate_kms = range_rate_kms
        # 站心距离 (km)：同上，**字段优先于从 description 文本里正则抠**。
        # 文案只有 2 位小数且改文案会静默让卡片退回占位；None = 未提供。
        self.range_km = range_km
        # 光学可见性由后端统一判定；None=未知，不能当成可见。
        self.optical_visible = optical_visible
        self.visible = True

    def is_above_horizon(self) -> bool:
        return self.elevation_deg > 0


class AntennaPointing:
    """天线指向状态。

    ``has_pointing`` 是「这个指向是真实测得的」开关：默认 False 表示**没有**
    旋转器/天线指向数据。此时视图不画波束、不画十字指针、状态卡显示「—」，
    而不是拿构造函数的占位值（正北 45°、30° 波束、5 dBi）当真数据画出来。
    只有 ``RFSkyView.set_antenna_pointing()`` 或测试显式构造 ``has_pointing=True``
    时才算已知指向。

    ``pointing_source`` 记录这个角**从哪来**，状态卡按它换标签，绝不混口径：

    - ``"readback"``：IMU/旋转器实测回读 → 「指向(实测)」；
    - ``"simulated"``：模拟服务器回读（协议是回读、机械不是真机）→「指向(模拟)」；
    - ``"command"``：只下发了指令、没有回读 → 「指向(指令)」（指令角不是机械位置）；
    - ``""``：来源未标 → 「指向(几何)」。
    """

    def __init__(
        self,
        azimuth_deg: float = 0.0,
        elevation_deg: float = 45.0,
        beamwidth_deg: float = 30.0,
        gain_dbi: float = 5.0,
        is_tracking: bool = False,
        target_name: str = "",
        has_pointing: bool = False,
        pointing_source: str = "",
    ):
        self.azimuth_deg = azimuth_deg
        self.elevation_deg = elevation_deg
        self.beamwidth_deg = beamwidth_deg
        self.gain_dbi = gain_dbi
        self.is_tracking = is_tracking
        self.target_name = target_name
        self.has_pointing = has_pointing
        self.pointing_source = pointing_source


def antenna_pointing_label(antenna) -> str:
    """状态卡「指向」行标签：按来源分档，不把指令角/模拟回读写成实测。"""
    if not getattr(antenna, "has_pointing", False):
        return "指向(几何)"
    src = str(getattr(antenna, "pointing_source", "") or "")
    return {"readback": "指向(实测)",
            "simulated": "指向(模拟)",
            "command": "指向(指令)"}.get(src, "指向(几何)")


class HeatmapCell:
    """热力图单元格（方位-仰角-信号强度）。

    注意：热力图仅在外部通过 set_heatmap() 喂入真实射频扫描数据时才绘制。
    本模块不生成任何合成热力图。
    """

    def __init__(self, azimuth_deg: float, elevation_deg: float,
                 signal_db: float, weight: float = 1.0):
        self.azimuth_deg = azimuth_deg
        self.elevation_deg = elevation_deg
        self.signal_db = signal_db
        self.weight = weight


# ============================================================================
# TLE 加载（无硬编码 TLE 元素）
# ============================================================================


def _positive_mhz_or_none(value) -> Optional[float]:
    """目录频率（MHz）→ 正数或 None：缺值/空串/非数值/非正数一律「未登记」。

    绝不用 0.0 冒充「没有频率」：0 Hz 会被下游当真实频点参与排序、多普勒、
    调谐与连线计算。``None`` 是本模块唯一认可的「未登记」语义。
    """
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0.0:
        return None
    return f


def _load_user_tle_catalog() -> List[Dict[str, object]]:
    """扫描 ~/.mbdsdr/tle/*.tle，返回用户提供的 TLE 列表。

    每个 .tle 文件为 3 行文本：
      第1行: 卫星名称（可含频率注释，如 "NOAA 15  137.62MHz"）
      第2行: TLE line 1 (以 "1 " 开头)
      第3行: TLE line 2 (以 "2 " 开头)

    返回: [{name, line1, line2, freq_mhz, kind}]
    无法解析的文件跳过。
    """
    catalog: List[Dict[str, object]] = []
    tle_dir = os.path.expanduser("~/.mbdsdr/tle")
    if not os.path.isdir(tle_dir):
        return catalog
    try:
        files = sorted(os.listdir(tle_dir))
    except OSError:
        return catalog
    for fn in files:
        if not fn.endswith(".tle"):
            continue
        try:
            with open(os.path.join(tle_dir, fn), "r", encoding="utf-8") as f:
                lines = [l.rstrip("\r\n") for l in f if l.strip()]
            if len(lines) < 3:
                continue
            name_line = lines[0].strip()
            line1 = lines[1].strip()
            line2 = lines[2].strip()
            if not (line1.startswith("1 ") and line2.startswith("2 ")):
                continue
            # 尝试从名称行解析频率（如 "NOAA 15  137.62MHz"）
            freq_mhz = None
            kind = "custom"
            import re
            m = re.search(r"([\d.]+)\s*MHz", name_line, re.IGNORECASE)
            if m:
                freq_mhz = _positive_mhz_or_none(m.group(1))
            # 去掉频率注释，保留纯名称
            clean_name = re.sub(r"\s*[\d.]+\s*MHz.*$", "", name_line,
                               flags=re.IGNORECASE).strip()
            if not clean_name:
                clean_name = os.path.splitext(fn)[0]
            # TLE 可追溯（真实数据原则）：来源 + 历元（解析失败如实空串）
            from mbdsdr_ai.orbit import tle_epoch_iso as _tle_epoch_iso
            catalog.append({
                "name": clean_name,
                "line1": line1,
                "line2": line2,
                "freq_mhz": freq_mhz,
                "kind": kind,
                "tle_source": f"用户 TLE 文件（~/.mbdsdr/tle/{fn}）",
                "tle_epoch": _tle_epoch_iso(line1),
            })
        except Exception as e:
            # 单条解析失败就跳过会让「加载了 3 条」与「加载了 30 条但坏了 27 条」不可区分。
            _log.warning("跳过无法解析的 TLE：%s: %s", type(e).__name__, e)
            continue
    return catalog


# ---------------------------------------------------------------------------
# 目录名 ↔ CATNR 一致性校验（44016/54234 错配事故的通用防线）
# ---------------------------------------------------------------------------
def _norm_sat_name(name: str) -> str:
    """卫星名归一化：大写 + 去分隔符（空格/连字符/点/括号）。

    'METEOR-M 2' / 'METEOR M2' / 'METEOR-M2' -> 'METEORM2'。
    """
    return "".join(ch for ch in str(name).upper() if ch.isalnum())


def satellite_name_matches(declared: str, tle_line0: str) -> bool:
    """目录声明名与 TLE line0 语义匹配判定。

    归一化后要求**完全相等**——防止串号：
    'METEOR M2'(METEORM2) 只允许匹配 line0 'METEOR-M 2'，
    不匹配 'METEOR-M2 2'(METEORM22) —— 那是另一颗星（44387）。
    """
    a = _norm_sat_name(declared)
    b = _norm_sat_name(tle_line0)
    return bool(a) and a == b


def satellite_catalog_mismatches(meta_table, resolve_line0):
    """扫描目录表，返回 (mismatches, no_data) 两类问题清单（全量，不只第一个）。

    meta_table: {name: {"catnr": int, ...}}
    resolve_line0: callable(catnr) -> str|None  （返回 None = 该编号无数据）
    返回:
      mismatches: [(name, catnr, line0)] —— 有数据但语义不匹配（错配）
      no_data:    [(name, catnr)]        —— 缓存缺该编号（单独归类，不算错配）
    """
    mismatches = []
    no_data = []
    for name, meta in meta_table.items():
        catnr = int(meta["catnr"])
        line0 = resolve_line0(catnr)
        if line0 is None:
            no_data.append((name, catnr))
            continue
        if not satellite_name_matches(name, line0):
            mismatches.append((name, catnr, str(line0).strip()))
    return mismatches, no_data


def _load_celestrak_tle_catalog() -> List[Dict[str, object]]:
    """从 orbit.BUILTIN_SATS 目录 + Celestrak 缓存/在线获取 TLE。

    不硬编码 TLE 元素——只引用 NORAD CATNR，实际轨道数据通过
    orbit.fetch_tle() 从 Celestrak 下载或本地缓存 (~/.mbdsdr/tle_cache/) 读取。
    下载失败的卫星跳过（不造假位置）。
    """
    catalog: List[Dict[str, object]] = []
    try:
        from mbdsdr_ai import orbit
    except Exception as exc:
        _log.debug("卫星轨道内核不可用，星图不带卫星: %s", exc)
        return catalog

    # 目录真值只在 `mbdsdr_ai/sat_catalog.py`：本函数不再抄一份名字/CATNR 表，
    # 只把 `merged_catalog()` 的结果取 TLE 后给绘制层用。
    #
    # CATNR 与名称的一致性由 tests/test_satellite_catnr_identity.py 用
    # 真实 TLE line0 双向钉扎（44016/54234 错配事故的回归锁）：
    #   METEOR M2 = 40069（不是 44016 箭体碎片 ATLAS 5 CENTAUR DEB）；
    #   FENGYUN 3D = 43010（不是 54234 NOAA 21 JPSS-2）。

    # 目录 = 内置基线 + 磁盘缓存里发现的星（`sat_catalog.merged_catalog`）。
    #
    # 这一步是"卫星只有 6 颗"的解药：用户把任意 `<NORAD>.tle` 放进
    # `~/.mbdsdr/tle_cache/` 就算导入，天空图/过境/跟踪都能看到它。
    # 目录里不含 TLE 元素本身（元素有时效），每颗仍走 `orbit.fetch_tle` 取。
    from mbdsdr_ai.sat_catalog import merged_catalog as _merged_sat_catalog

    for entry in _merged_sat_catalog():
        name = entry.name
        catnr = int(entry.catnr)
        try:
            line1, line2 = orbit.fetch_tle(catnr)
        except Exception as exc:
            # Celestrak 不可用且无缓存：跳过此卫星，不造假
            _log.debug("卫星 %s（CATNR %s）取 TLE 失败，跳过: %s", name, catnr, exc)
            continue
        # 下行频点优先取链路目录 sat_links（进了配置，源码表只留兜底）；
        # 缓存发现的星表里没有频率，`entry.freq_mhz` 就是 None——
        # 下游已按 None 处理（`_positive_mhz_or_none` / frequency_hz=None），
        # **不要在这里猜一个 137.x 顶上**：猜错频点会让用户按错频去听。
        # 多链路星（ISS 三条下行）不给单一频点：天际点标签只画星名，
        # 候选与「未替你选」由信息卡说明，避免两个入口给出不同事实。
        freq_mhz = _catalog_freq_mhz(name, entry.freq_mhz)
        builtin = catnr in _SAT_BUILTIN_CATNRS
        catalog.append({
            "name": name,
            "line1": line1,
            "line2": line2,
            "freq_mhz": freq_mhz,
            "kind": entry.kind,
            "tle_source": (
                f"Celestrak CATNR {catnr}（内置基线，在线/缓存）"
                if builtin else
                f"本地缓存 CATNR {catnr}（用户导入 ~/.mbdsdr/tle_cache/）"),
            "tle_epoch": orbit.tle_epoch_iso(line1),
        })
    return catalog


# ============================================================================
# 地景剪影：确定性值噪声多层轮廓（远山地平线 -> 树 -> 平顶房屋）
# ============================================================================

# (seed, base_alt_deg, amp_alt_deg, lattice_deg, octaves, quant_deg)
# 量化步进 >0 的层出平顶（房屋）；0 为自然曲线（山/树）。
_LANDSCAPE_LAYERS = (
    (11, 1.5, 6.0, 45.0, 3, 0.0),    # 远山：低频大起伏
    (37, 0.4, 3.4, 11.0, 3, 0.0),    # 树：中频密起伏
    (53, 0.0, 2.2, 23.0, 2, 0.35),   # 房屋：量化平顶
)


def _hash01(n: int) -> float:
    """整数 -> [0,1) 确定性散列（跨平台稳定，不依赖 hash() 随机化）。"""
    n = (n * 2654435761) % 4294967296
    n = ((n ^ (n >> 15)) * 2246822519) % 4294967296
    n = ((n ^ (n >> 13)) * 3266489917) % 4294967296
    n = n ^ (n >> 16)
    return (n % 1000000) / 1000000.0


@lru_cache(maxsize=2048)
def _landscape_layer_profile(az_deg: float, *, seed: int, base_alt: float,
                             amp_alt: float, lattice_deg: float,
                             octaves: int = 3, quant_deg: float = 0.0) -> float:
    """某方位上该层剪影的仰角（度）。值噪声多倍频叠加，输出 ∈ [base, base+amp]。

    纯函数 + 缓存：地景轮廓固定在屏幕底部/地平系，不随视角转动，同一
    方位/参数的仰角跨帧恒定，没必要每帧重算 363 次噪声。
    """
    total = 0.0
    amp = 1.0
    lat = lattice_deg
    for o in range(octaves):
        x = az_deg / lat
        i = math.floor(x)
        f = x - i
        t = f * f * (3.0 - 2.0 * f)      # smoothstep 插值，格点处一阶连续
        h0 = _hash01(seed * 4096 + o * 131 + i * 101)
        h1 = _hash01(seed * 4096 + o * 131 + (i + 1) * 101)
        total += amp * (h0 + (h1 - h0) * t)
        amp *= 0.5
        lat *= 0.5
    amp_sum = 2.0 - 0.5 ** octaves       # 1 + 0.5 + ... 归一化
    alt = base_alt + amp_alt * total / amp_sum
    if quant_deg > 0.0:
        alt = quant_deg * round(alt / quant_deg)
    return min(alt, 89.0)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    """标准 smoothstep：x≤edge0→0，x≥edge1→1，之间三次 Hermite 平滑。

    edge0 可 > edge1（反向衰减）。基础数学，独立实现（非任何 AGPL 源码）。
    """
    if edge0 == edge1:
        return 0.0 if x < edge0 else 1.0
    t = (float(x) - edge0) / (edge1 - edge0)
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return t * t * (3.0 - 2.0 * t)


def _landscape_alpha(fov_deg: float, center_alt_deg: float) -> float:
    """地景整体不透明度 = alpha_fov × alpha_down（SWE §1 透明度规则）。

    alpha_fov  = smoothstep(1°,20°,fov)：放大到 ~1° 内地景淡出防糊
                 （剪影是粗值噪声，紧 fov 下会糊成黑团），≥20° 全显。
    alpha_down = 0.5 + 0.5·smoothstep(-45°,0°,视线alt)：俯视地下时渐隐到
                 一半（无穷远剪影模型在地平下失效，柔和退化而非硬切）。
    返回 ∈ [0,1]；≤~0 时调用方应整层跳过。
    """
    a_fov = _smoothstep(1.0, 20.0, float(fov_deg))
    a_down = 0.5 + 0.5 * _smoothstep(-45.0, 0.0, float(center_alt_deg))
    return max(0.0, min(1.0, a_fov * a_down))


@lru_cache(maxsize=1)
def _incomplete_asterism_count() -> int:
    """数据层 `unresolved_tokens` 非空的区域/星官个数（数据事实，只算一次）。

    为什么不去数"画的时候跳过了几条折线"：实测那几颗未映射星根本不进
    折线（解析阶段已剔除），按折线跳过计数恒为 0，是死信号。这里读的是
    数据层自己记账的未解析 token，那才是"这一官的数据不全"的事实源。
    地域/星官都算：三台、西咸、积尸、羽林军这类是**数据**缺项，不是缺星。
    """
    try:
        data = _xingguan.get_xingguan()
    except Exception as exc:
        _log.debug("星官数据不可用，未解析计数按 0: %s", exc)
        return 0
    count = 0
    for region in getattr(data, "regions", ()) or ():
        if getattr(region, "unresolved_tokens", ()):
            count += 1
        for xg in getattr(region, "xingguan", ()) or ():
            if getattr(xg, "unresolved_tokens", ()):
                count += 1
    return count


# ============================================================================
# 天空模式视图主组件
# ============================================================================


class RFSkyView(PinchZoomMixin, QWidget, SkyInteractionHandler):
    """
    天空模式视图：方位角等距投影的天空图（天顶居中，地平线为边缘圆）。

    交互由混入类 SkyInteractionHandler 接管（Stellarium 视角模型）：
      - 左键拖拽：反投影平移视角（center_az/center_alt）
      - 滚轮：指数缩放 FOV（30..180°）
      - 左键点击：角距拾取天体
      - 双击：goto 居中到点击方向
    触屏（Surface/平板）：PinchZoomMixin 双指捏合缩放 FOV + 单指拖动平移，
    复用 SkyInteractionHandler 的 view_state.zoom/pan；鼠标模式不变。

    信号：
        object_clicked(SkyObject) - 点击天空对象
        pointing_changed(float, float) - 天线指向改变 (az, el)
    """

    # ---- 快转（|rate|>1）下的一致性参数 --------------------------------
    # 摄像机锁定：指数趋近的时间常数按「真实秒」设计，快转时单帧目标位移
    # 会远超平滑可跟随范围（×300 每帧模拟 10s，LEO 可动 0.5-10°）。此时
    # 改为逐帧直贴（k=1），并一次性诚实提示——不静默改手感，也不让画面
    # 抽搐（滞后 + 追赶振荡）。阈值按单帧目标位移（度）判定，1x 不触发。
    LOCK_SMOOTH_K = 0.25
    LOCK_SMOOTH_MAX_STEP_DEG = 0.25
    # 单帧位移超过它时，直贴也只是「按帧跳进」，提示里如实说明
    LOCK_FAST_SLIDE_STEP_DEG = 25.0

    # 快转下轨迹过期判据：锚点落后当前模拟时刻超过 2 帧的模拟推进即重算。
    TRAJ_FRAME_S = 0.033               # 视图刷新节拍（33ms）
    TRAJ_MIN_STALE_S = 10.0            # 低倍率下限（避免每帧重算）
    TRAJ_MAX_STALE_S = 120.0           # 高倍率上限（≥2 帧，保证不画过期曲线）
    TRAJ_SPAN_S = 600.0                # 未来 10 分钟（与控制器喂入口径一致）
    # 1× 下卫星点重算节拍（4Hz）：外部跟踪器 10s 一拍会让点位落后 5–10°。
    SAT_POS_REFRESH_MS_1X = 250.0

    object_clicked = Signal(object)  # SkyObject
    pointing_changed = Signal(float, float)  # az, el
    # 选中卫星后点「调到该星」：携带实时多普勒校正后的调谐参数。
    # dict: {name, tuned_freq_hz, doppler_shift_hz, base_freq_hz, mode}
    tune_satellite_requested = Signal(dict)
    # 「跟踪」开关：checked 开始 / unchecked 停止卫星闭环跟踪。
    # (on, sat_name, downlink_hz)——downlink_hz 用目录基准下行频点，
    # 多普勒校正是主窗口跟踪环（_sat_track_timer）的职责，这里不越权。
    #: 中国星官图层开关变化（按钮与快捷键共用一条状态，面板据此同步按钮）
    chinese_layer_changed = Signal(bool)
    track_toggled = Signal(bool, str, float)
    # 「云台跟随」开关：checked 后主窗口在同一 500ms 拍内驱动云台指向卫星。
    # 需要先有可用云台后端（ai-sdr-mini 板载 / rotctld），否则按钮置灰。
    gimbal_follow_toggled = Signal(bool)
    # 「接收」任务开关：只表达意图，MainWindow 仍先交给 Agent 协商。
    receive_toggled = Signal(bool)
    # 全天模式开关（立体投影 160°）；主窗口可据此同步按钮文案。
    all_sky_mode_changed = Signal(bool)
    # 点星信息卡上的「问模型」：只把问题送进对话栏，不自动执行、不预制流程。
    question_requested = Signal(str)
    # 未定位空态里的「先看看示例天空」：用户主动点才加载**明确标注过**的
    # 示例站址；默认绝不塞默认坐标冒充"我的位置"。能力位，不是预制向导。
    preview_sky_requested = Signal()
    # 未定位空态里的「📍 地点」：直接开选地点面板（与右上角「地点」同一个
    # 落点），省掉"先退出星象仪找设置"的一跳。
    location_requested = Signal()
    # 夜视开关：天空自身在本控件的 paintEvent 里压红光，但浮层按钮条 / AI
    # 命令栏 / 回复卡都是**子控件**（Qt 里子控件在父 paintEvent 之后才画），
    # 盖不到。主窗口据此把这些浮层也压成红光——否则夜里一点按钮，白底按钮
    # 就在瞳孔上炸开，暗适应白保了。
    night_vision_changed = Signal(bool)
    # 本控件在界面上被看见/被收起。卫星跟踪器据此启停自己的刷新定时器：
    # 星象仪页签没展开时还在跑 sgp4 与过境粗扫，就是拿用户的 CPU 烤火。
    visibility_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)

        # 视图状态
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._rotation = 0.0
        self._show_grid = True
        self._show_compass = True
        self._show_heatmap = False
        self._show_trajectories = True

        # 数据
        self._objects: List[SkyObject] = []
        self._antenna = AntennaPointing()
        self._heatmap: List[HeatmapCell] = []
        self._trajectories: Dict[str, List[Tuple[float, float]]] = {}
        # 轨迹时效锚点（模拟 Unix 秒）：只对带锚点的轨迹生效。
        # 外部只调 set_trajectory(name, points) 的旧语义保持不变（无锚点不重算）。
        self._traj_anchor: Dict[str, float] = {}
        self._traj_span_s: Dict[str, float] = {}
        # 视图侧 TLE -> Satrec 缓存（快转逐帧重算用；TLE 变即失效）
        self._view_satrec_cache: Dict[str, Tuple[str, str, object]] = {}
        # 最近一次按模拟时刻重算卫星位置的时刻（测试与面板一致性对拍用）
        self._sat_positions_unix: Optional[float] = None
        # 1× 下卫星点重算的节流时间戳（monotonic ms；见 _refresh_fast_time_positions）
        self._sat_pos_refresh_ms: float = 0.0

        # === SkyInteractionHandler 所需的宿主属性 ===
        # Stellarium StelProjector 透视投影 (pinhole camera); FOV 0.5..120°。
        # 上限保持 120°：透视投影在 fov→180° 时 tan(fov/2) 发散、screen_scale
        # 趋 0，全天会塌到中心（不是可用的 180° 视图）。星表层本身支持
        # 180° 取数（star_catalog.select_for_view），但绘制层不宣称 180°。
        # 0.5° 下限让内行星圆面真的可分辨：金星最亮时视直径约 60″=0.0167°，
        # 700px 窗口下角半径 ≈ 11.7px（>= 2px 才会走 _draw_planet_disc），
        # 月亮视半径 ≈ 363px。滚轮是等比缩放（每步 ×exp(-0.5)），
        # 120°→0.5° 约 11 步、5°→0.5° 约 5 步，无跳变。
        self.view_state = ViewState(center_alt=90.0, fov_deg=120.0,
                                    min_fov=0.5, max_fov=120.0)
        self.projection = PerspectiveProjection()
        # 两种模式各自记住投影名（用户选了球极看星座，进全天再回来不该被改掉）
        self._pro_projection_name = "perspective"
        self._all_sky_projection_name = "stereographic"
        # 全天模式：独立 ViewState（隔离专业模式的指向/FOV）+ 立体投影。
        # 主视场仍是透视 120° 上限，只有该模式内部允许到 160°。
        self.ALL_SKY_FOV_DEG = 160.0
        self._all_sky_active = False
        self._all_sky_state = ViewState(
            center_alt=90.0, fov_deg=self.ALL_SKY_FOV_DEG,
            min_fov=0.5, max_fov=self.ALL_SKY_FOV_DEG)
        self._all_sky_projection = make_projection(
            self._all_sky_projection_name)
        self._pro_state_backup = None
        self._pro_projection_backup = None
        self.setFocusPolicy(Qt.StrongFocus)
        # 状态卡滚动（内容超过可视高度时）：只动绘制偏移，不改任何数据。
        # 光标在卡内时滚轮滚卡，不在卡内时仍是 FOV 缩放（两套互不抢）。
        self._status_card_scroll = 0.0
        self._status_card_rect = QRectF()
        self._status_card_view_h = float(self.INFO_CARD_H)
        self._immersive_card_rect = QRectF()
        # 沉浸态（星象仪形态）：看天，不看仪表。
        # True 时收掉天线波束、过境列表、"GNSS 未连接"喊话，状态卡退成
        # 三行紧凑卡——星空才铺得开。IDE 形态恒 False，一切照旧。
        self._immersive: bool = False
        self.sky_objects = self._objects
        SkyInteractionHandler.__init__(self)

        # 触屏手势：双指捏合缩放 FOV + 单指拖动平移（PinchZoomMixin 兜底 object 时跳过）
        if PinchZoomMixin is not object and hasattr(self, "init_pinch_zoom"):
            self.init_pinch_zoom()
            try:
                self.pinch_scale_changed.connect(self._on_touch_pinch_zoom)
                self.pan_changed.connect(self._on_touch_pan)
            except Exception as exc:
                _log.debug("触屏手势信号接线失败，退回纯鼠标操作: %s", exc)

        # 图层开关 (Stellarium core.lines / landscapes / atmosphere)
        self._show_atmosphere: bool = True
        self._show_landscape: bool = True
        self._show_eqgrid: bool = False     # 赤道网格 (RA 时圈 + 赤纬圈)
        self._show_azgrid: bool = True      # 方位网格 (self._show_grid 同步)
        # 标签层 / 卫星层 / 夜视模式：工具栏开关共用 layer_state。
        # 银河有真实全天纹理，但默认关闭以保持既有夜空基线。
        self._show_labels: bool = True
        self._show_satellites: bool = True
        self._night_vision: bool = False
        self._show_constellations: bool = True
        self._show_dso: bool = True
        self._dso_profile: str = "builtin"
        self._dso_catalog_cache = None
        self._dso_selection = None
        self._dso_selection_key = None
        self._dso_error: str = ""
        self._show_milkyway: bool = False
        self._milkyway_error: str = ""
        self._milkyway_cache_key = None
        self._milkyway_cache_image: Optional[QImage] = None
        self._show_hud: bool = True
        self._bortle: int = 3
        # 大气消光系数 k：Δm = k / sin(alt)，逐星按各自仰角算（0=无消光）。
        # 与 Bortle 独立：Bortle 定天顶极限星等，k 只压低低仰角天体。
        self._extinction_k: float = float(_stars.EXTINCTION_K)
        # 全天星表取数结果（绘制与拾取共用同一份；None=白天/无站/星表不可用）
        self._star_sel = None
        self._star_catalog_error: str = ""
        # 拾取降级状态位：仅当某次 _find_body_at 在外部数据边界上降级时写入，
        # 由状态卡「拾取」行如实展示；编程错误不写这里（让它抛出去）。
        self._pick_degrade: str = ""

        # 星座/星官图层：只存“开哪些体系”，数据、名称空间全部来自
        # skyengine.constellations / xingguan 的 overlay_layers()，本视图
        # 不自造连线、不合并两套体系的名称。默认仅 IAU 88 座。
        self._constellation_systems: Set[str] = {_constel.SYSTEM_IAU}
        self._constellation_error: str = ""
        # 折线拓扑/锚点按 system_id 首次准备后缓存，跨帧复用（不随 FOV 重建）
        self._constel_prepared: Dict[str, Dict[str, object]] = {}

        # 卫星目录索引 (SatelliteTracker 每帧喂入, 供信息卡/搜索)
        self._sat_catalog: Dict[str, Dict[str, object]] = {}
        # 本帧标签队列：((优先级, 锚点, [(行文本, 小字号, dy), ...], 颜色))。
        # 各层先登记，等全部层画完再统一避让：星名/座名/行星名/卫星块
        # 都不互相压字，且同一卫星的多行标签作为**一个块**整块取舍。
        self._label_items: List[Tuple[float, QPointF,
                                      List[Tuple[str, bool, float]],
                                      QColor]] = []
        # 当前选中天体的完整信息 (信息卡用)
        self._selected_info: Optional[Dict[str, object]] = None
        # 行星/恒星/深空天体选中态 (与 _hovered_object 互斥; 恒星/DSO 批
        # 逐步开放, 批 1 先行星)。body 为 {"kind","key","ra_deg","dec_deg",...}
        self._picked_body: Optional[Dict[str, object]] = None
        self._body_info: Optional[Dict[str, object]] = None
        #: 信息卡对应的 (时刻, 站址) 指纹；跳时/换址后重算，不每帧重扫升降。
        self._body_info_key = None
        # 信号出现点亮的卫星名集合（跟踪闭环下半场：频带里听到它，星就亮）
        self._signal_sats: set = set()
        # HUD 命中区 (绘制时刷新; None = 该控件当前不可点)
        self._info_card_rect: Optional[QRectF] = None
        self._info_close_rect: Optional[QRectF] = None
        # D3 卡内动作按钮命中区（key: tune/track/gimbal，绘制时刷新）
        self._info_action_rects: Dict[str, QRectF] = {}
        self._ask_rect: Optional[QRectF] = None
        self._preview_rect: Optional[QRectF] = None
        self._location_rect: Optional[QRectF] = None
        self._fov_minus_rect: Optional[QRectF] = None
        self._fov_plus_rect: Optional[QRectF] = None
        # 宿主浮层占用的右下区域（星象仪按钮条）。⊖⊕ 与之相交时左移，
        # 否则窗口矮（如 600px 高 + 底部频谱条）时会被浮层盖住又点不到。
        self._hud_avoid_rect: Optional[QRectF] = None

        # 站址口径标注：示例/预览位置时必须一直显式写明，绝不让它被读成
        # "我的位置"。空串 = 站址来自真实 GNSS 或手填，无需额外说明。
        self._site_note: str = ""

        # 数据来源状态
        # "none" = 无观测站位置; "real" = 真实GNSS或手动配置
        self._data_source: str = "none"
        # 卫星轨道计算是否真正连通（TLE+sgp4 至少成功算出一颗）
        self._satellites_connected: bool = False
        # TLE 是否成功加载（区分"无TLE"和"TLE加载但无卫星过境"）
        self._tle_loaded: bool = False

        # 观测站坐标；未定位时为 None
        self._observer: Optional[Dict[str, float]] = None

        # 操作员呼号（由主窗口 set_callsign 从设置注入；空串 = 未设置）
        self._callsign: str = ""

        # 新时空：授时信息
        self._time_info = {
            "utc_time": None,
            "gps_week": 0,
            "gps_tow": 0.0,
            "ntp_server": "",
            "ntp_status": "system",
            "clock_offset_ms": 0.0,
        }

        # 真实天体位置（由 SatelliteTracker 每帧喂入；None=不绘制，不造假）
        self._sun: Optional[Dict[str, float]] = None
        self._moon: Optional[Dict[str, float]] = None
        self._sky_brightness: float = 0.0

        # AR 指向模式（Task 55）：默认关闭。关闭时 paintEvent 不画 HUD，
        # look_at/pan/zoom/pick 的既有路径一行都不改。
        self._sky_pointing_mode: bool = False
        self._sky_pose: Optional[Dict[str, object]] = None
        self._sky_targets: List[object] = []
        self._sky_level: str = "L0"          # 当前绘制级别（手动时为 L4）
        self._sky_pose_level: str = "L0"     # 位姿链路最近一次自报级别
        self._sky_manual_override: bool = False
        self._sky_hud: Optional[Dict[str, object]] = None
        self._sky_hud_error: str = ""
        # 最近一次校准应用失败的原因（成功/未传档案时为空串）。
        self._sky_calibration_error: str = ""
        # 已加载的校准档案（schema v1）与只读展示文案。__init__ 不读盘；
        # 必须由调用方显式调用 load_sky_calibration() 触发（测试会大量
        # 实例化本视图，构造期不碰文件系统）。
        self._sky_calibration_profile: Optional[Dict[str, object]] = None
        self._sky_calibration_note: str = ""
        # 最近一次显式加载失败的原因；保留到下次显式加载，不被普通位姿
        # 帧抹掉（否则首帧就把「档案坏了」的诊断吞了）。
        self._sky_calibration_load_error: str = ""
        # 显式加载过自定义路径的档案：指向模式开启时不再用默认路径覆盖
        # （显式优先）。只在 load_sky_calibration(自定义路径) 时置位。
        self._sky_calibration_explicit: bool = False
        # 准星自动识别的最近一帧缓存（同量化键直接复用，避免每帧重算
        # 星表）；只存最近一帧，不跨站址/时刻累积。
        self._sky_identify_cache: Optional[Dict[str, object]] = None
        # 最近一次准星识别失败的原因（成功/无站址时为空串）。
        self._sky_identify_error: str = ""

        # 显示层折射（只影响天球对象的绘制位置与视高度读数，不回写后端）。
        # 默认口径 1013.25 hPa / 10 °C，可用 set_refraction_params 覆盖。
        self._refraction_enabled: bool = True
        self._refraction_pressure_hpa: float = DISPLAY_REFRACTION_PRESSURE_HPA
        self._refraction_temperature_c: float = DISPLAY_REFRACTION_TEMPERATURE_C

        # 未来过境列表
        self._upcoming_passes: List[Dict[str, float]] = []
        # 情境音效：默认开启、低音量；静音开关在面板底部控制条。
        self._situation_sound = SituationSound()
        # 同一目标 3 秒内只响一次；换目标立即响（准星扫过一条星官时不连响）。
        self._last_sound_key: Optional[Tuple[str, str]] = None
        self._last_sound_ts: float = 0.0
        # 列表口径（供面板标题显示）：峰值门 / 搜索窗口 / 是否含低仰角
        self._pass_gate_deg: Optional[float] = None
        self._pass_window_hours: Optional[float] = None
        self._pass_show_low: bool = False
        # 预测扫描覆盖范围（前 N 颗 / 目录共 M 颗）：M>N 时标题必须写明
        self._pass_scanned: Optional[int] = None
        self._pass_catalog_size: Optional[int] = None

        # === 「调到该星」覆盖按钮（自包含，不依赖 main_window）===
        # 选中带 TLE 的卫星且有观测站时才启用；否则置灰。
        # 按钮旁实时显示多普勒偏移(Hz)。
        from PySide6.QtWidgets import QPushButton
        self._tune_btn = QPushButton("📡 调到该星", self)
        self._tune_btn.setCheckable(False)
        self._tune_btn.setEnabled(False)
        self._tune_btn.setToolTip("按实时多普勒校正调谐到该卫星下行频率")
        self._tune_btn.clicked.connect(self._on_tune_satellite)
        self._doppler_label = QLabel("多普勒 --", self)
        _t = tokens()
        self._doppler_label.setStyleSheet(
            "QLabel { background: " + _t.COLORS["card_2"] + "; color: "
            + _t.text("secondary") + ";"
            " padding:2px 6px; border-radius:3px; font-size:" + qss_font_size(9) + "; }")
        self._tune_btn.setStyleSheet(
            "QPushButton { background: " + _t.COLORS["accent"] + "; color: "
            + _t.COLORS["bg_dark"] + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + _t.COLORS["card_hover"] + "; }"
            "QPushButton:disabled { background: " + _t.COLORS["card_1"] + "; color: "
            + _t.text("disabled") + "; }")
        self._tune_btn.hide()
        self._doppler_label.hide()
        # 「跟踪」开关：checkable。按下后主窗口 500ms 闭环接管调谐
        # （多普勒自动校正 + 仰角<5° 自动停 + 过境后恢复频率）。
        self._track_btn = QPushButton("🎯 跟踪", self)
        self._track_btn.setCheckable(True)
        self._track_btn.setEnabled(False)
        self._track_btn.setToolTip(
            "闭环跟踪：每 500ms 按实时多普勒自动调谐，过境结束自动停止")
        self._track_btn.setStyleSheet(
            "QPushButton { background: " + _t.COLORS["card_2"] + "; color: "
            + _t.text("primary") + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + _t.COLORS["card_hover"] + "; }"
            "QPushButton:checked { background: " + _t.COLORS["success"]
            + "; color: " + _t.COLORS["bg_dark"] + "; }"
            "QPushButton:disabled { background: " + _t.COLORS["card_1"] + "; color: "
            + _t.text("disabled") + "; }")
        self._track_btn.toggled.connect(self._on_track_toggled)
        self._track_btn.hide()
        # 「接收」任务：Agent 协商后由 MainWindow 串起跟踪/录音/解码。
        self._receive_btn = QPushButton("📥 接收", self)
        self._receive_btn.setCheckable(True)
        self._receive_btn.setEnabled(False)
        self._receive_btn.setToolTip(
            "卫星接收任务：闭环跟踪 + baseband 录音 + 对应解码；"
            "过境结束自动收尾（先由 AI 确认真实硬件与下行链路）")
        self._receive_btn.setStyleSheet(
            "QPushButton { background: " + _t.semantic_color("card_2") + "; color: "
            + _t.text("primary") + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + _t.semantic_color("card_hover") + "; }"
            "QPushButton:checked { background: " + _t.semantic_color("accent")
            + "; color: " + _t.semantic_color("bg_dark") + "; }"
            "QPushButton:disabled { background: " + _t.semantic_color("card_1") + "; color: "
            + _t.text("disabled") + "; }")
        self._receive_btn.toggled.connect(self._on_receive_toggled)
        self._receive_btn.hide()
        # 「云台跟随」开关：checkable。未配置后端时置灰 + 诚实 tooltip。
        self._gimbal_btn = QPushButton("🛰 云台", self)
        self._gimbal_btn.setCheckable(True)
        self._gimbal_btn.setEnabled(False)
        self._gimbal_btn.setToolTip(
            "云台跟随：跟踪时同步驱动天线指向（无可用云台后端："
            "连接 ai-sdr-mini 或在 AI 对话里配置 rotctld）")
        #: 指向精度口径（主窗口写入）。不可报时写原因，绝不写「0°」。
        self._gimbal_accuracy_text = ""
        self._gimbal_btn.setStyleSheet(
            "QPushButton { background: " + _t.COLORS["card_2"] + "; color: "
            + _t.text("primary") + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + _t.COLORS["card_hover"] + "; }"
            "QPushButton:checked { background: " + _t.COLORS["light_accent"]
            + "; color: " + _t.COLORS["bg_dark"] + "; }"
            "QPushButton:disabled { background: " + _t.COLORS["card_1"] + "; color: "
            + _t.text("disabled") + "; }")
        self._gimbal_btn.toggled.connect(self._on_gimbal_toggled)
        self._gimbal_btn.hide()
        # 「摄像机锁定」开关：checkable。开启后视图中心每帧贴住选中卫星
        # （Stellarium StelMovementMgr::flagTracking 语义——摄像机跟星走，
        # 星空反向流动；与「跟踪」按钮的多普勒调谐闭环是两套东西）。
        self._camera_btn = QPushButton("📷 摄像机", self)
        self._camera_btn.setCheckable(True)
        self._camera_btn.setEnabled(False)
        self._camera_btn.setToolTip(
            "摄像机锁定：视图始终对准该卫星，星空随时间反向流动；"
            "拖拽/双击接管摄像机自动解锁")
        self._camera_btn.setStyleSheet(
            "QPushButton { background: " + _t.COLORS["card_2"] + "; color: "
            + _t.text("primary") + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + _t.COLORS["card_hover"] + "; }"
            "QPushButton:checked { background: " + _t.COLORS["accent"]
            + "; color: " + _t.COLORS["bg_dark"] + "; }"
            "QPushButton:disabled { background: " + _t.COLORS["card_1"] + "; color: "
            + _t.text("disabled") + "; }")
        self._camera_btn.toggled.connect(self._on_camera_toggled)
        self._camera_btn.hide()
        # 摄像机锁定状态：目标星名（None=自由摄像机）+ 诚实退出通知
        self._camera_lock: Optional[str] = None
        # 最近一次锁定失败的具体原因（站址不可信 / 数据不可用），供诚实提示
        self._lock_denied_reason: Optional[str] = None
        # 显式 (0,0)/海上坐标被计算口径放行时的可读提醒（空=无疑问）
        self._station_warning: str = ""
        self._camera_notice: str = ""
        self._camera_notice_until: float = 0.0
        # 当前已提示过的快转直贴倍率（None=未提示/已复位）；同一倍率只提示一次
        self._lock_snap_rate: Optional[float] = None
        # 上一次锁定目标 (az, el)：用于区分「逐帧目标位移」与「初始捕获跳转」
        self._lock_prev_target: Optional[Tuple[float, float]] = None
        # 待处理的一次性时间跳转（面板「±10m / 跳到此刻」后告知视图）：
        # 下一帧据此决定「目标仍可见→直接贴住并说明」还是「已落地→诚实解锁」
        self._pending_time_jump: Optional[str] = None
        # 选中卫星名（None=未选卫星）；定时器刷新多普勒读数
        self._tune_sat_name: Optional[str] = None
        # 用户在多链路星里挑定的那条下行（Hz）；None=没挑，按目录第一条并在
        # note 里说明。按频点认不按模式名认：有星的两条链路模式名相同。
        self._tune_link_hz: Optional[float] = None
        # 「调到该星」的候选菜单（多链路星才有），复用一个实例，不每次新建。
        self._tune_menu: Optional[QMenu] = None
        # 跟踪环目标星名（跟踪中防止换星残留假状态）
        self._track_target_name: Optional[str] = None
        # 调谐环诚实通知（外部拒启/自动停止时说明「只有视角、未在调谐」）
        self._track_notice: str = ""
        self._track_notice_until: float = 0.0
        # 云台后端是否可用（由主窗口 set_gimbal_available 注入）
        self._gimbal_available = False
        self._tune_refresh_timer = QTimer(self)
        self._tune_refresh_timer.setInterval(2000)
        self._tune_refresh_timer.timeout.connect(self._refresh_tune_doppler)

        # === 真实 GNSS 卫星天空图（NMEA GSV/GSA 驱动）===
        self._gnss_satellites: List[Dict] = []
        self._gnss_sats_used: Set[int] = set()
        self._gnss_connected: bool = False
        self._gnss_fix_type: int = 0
        self._gnss_colors: Dict[str, QColor] = {
            "GPS": QColor(_t.COLORS["accent"]),         # 蓝灰（token accent）
            "BeiDou": QColor(_t.COLORS["light_accent"]),  # 橙（星座标识色）
            "GLONASS": QColor(_t.COLORS["success"]),    # 柔和绿（token success）
            "Galileo": QColor(_t.COLORS["constellation_galileo"]),  # 柔和紫棕
            "未知": QColor(_t.COLORS["gray_300"]),      # 灰
        }

        # 交互状态
        self._dragging = False
        self._last_mouse_pos = QPointF()
        self._hovered_object: Optional[SkyObject] = None

        self._proj = self.projection

        # 颜色（CarWith dark_car 设计 token；天文天空渐变保留功能性配色）
        self._colors = {
            "paper": QColor(_t.COLORS["card_1"]),
            "day_zenith": QColor(_t.COLORS["sky_day_zenith"]),
            "day_horizon": QColor(_t.COLORS["light_bg"]),
            "night_zenith": QColor(_t.COLORS["sky_night_zenith"]),
            "night_horizon": QColor(_t.COLORS["sky_night_horizon"]),
            "primary": QColor(_t.COLORS["gray_200"]),
            "accent": QColor(_t.COLORS["accent"]),
            "good": QColor(_t.COLORS["success"]),        # 绿：真实数据
            "warning": QColor(_t.COLORS["danger"]),      # 红：警告/未连接
            "grid_day": QColor(88, 92, 99, 90),          # gray_400 带 alpha
            "grid_night": QColor(88, 92, 99, 140),
            "horizon_day": QColor(_t.COLORS["gray_300"]),
            "horizon_night": QColor(_t.COLORS["gray_200"]),
            "sat_weather": QColor(_t.COLORS["accent"]),
            "sat_amateur": QColor(_t.COLORS["light_accent"]),  # 橙：业余星标识
            # 地影状态（只消费后端 sunlit 字段，未知不画）：本体压暗 + 暗色虚线描边
            "sat_eclipse": QColor(_t.COLORS["gray_400"]),
            "sat_eclipse_ring": QColor(_t.COLORS["gray_300"]),
            "signal": QColor(_t.COLORS["accent"]),
            "interferer": QColor(_t.COLORS["danger"]),
            "custom": QColor(_t.COLORS["success"]),
            "sun": QColor(_t.COLORS["celestial_sun"]),    # 天文天体色
            "moon": QColor(_t.COLORS["celestial_moon"]),  # 天文天体色
            "antenna": QColor(_t.COLORS["accent"]),
            "antenna_beam": QColor(145, 156, 172, 36),   # accent #919cac 带 alpha
            "heatmap_low": QColor(_t.COLORS["heatmap_low"]),
            "heatmap_mid": QColor(_t.COLORS["heatmap_mid"]),
            "heatmap_high": QColor(_t.COLORS["heatmap_high"]),
        }

        # 字体
        self._font = QFont()
        self._font.setFamilies(ui_font_families())
        self._font.setPointSize(9)

        self._mono_font = QFont()
        self._mono_font.setFamilies(ui_mono_families())
        self._mono_font.setPointSize(9)

        self._gnss_label_font = QFont(self._font)
        self._gnss_label_font.setPointSize(8)

        self.setMouseTracking(True)
        # 天空画布最小高 376（不是正方形 368）：高度链按「天空 −24 + 底坞 −8」
        # 拆两块，合计 −32 到 696 并留 4px；368 会让画布变成 400×368 非方形，
        # 投影与标签密度都会退化。见 docs/research/2026-11-11-gap-layout.md §2.5。
        self.setMinimumSize(400, 376)

        # 搜索框 + 分类下拉 (自包含, 不依赖外部面板)
        self._build_search_widgets()

        # 自动刷新。基准 33ms（30fps）；实际间隔按上一帧实测耗时自适应：
        # 帧耗时超过预算时拉长间隔，避免 30fps 定时器持续把事件循环塞满。
        self._paint_ms_ema = 0.0
        self._pacing_interval_ms = 33
        # 最近一次用户交互（拖/缩/点）的墙钟时刻：交互窗口内保持 30fps，
        # 之后降到空闲节拍——静止的天空没必要每秒重画 30 次（py-spy 实测
        # 旧实现主线程约 100% 在 _draw_stars，等于插着棒子就烤一个核）。
        self._interact_until = 0.0
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._on_refresh_tick)
        self._refresh_timer.start(33)

        # goto 缓动动画（Stellarium 式 moveToAltAzi）：33ms tick 内步进，
        # 墙钟驱动与帧率解耦。None = 无进行中的飞行。
        self._goto_anim = None
        self._goto_start_ms = 0.0
        self._goto_clock = lambda: time.monotonic() * 1000.0
        # 选中标记呼吸时钟（monotonic 秒）；_refresh_timer 30fps 重绘驱动
        # 呼吸动画。留成缝以便测试注入固定时间（不绑墙钟）。
        self._breath_clock = lambda: time.monotonic()

    # --- 显隐与重绘节拍 -------------------------------------------------
    # 星象仪在主窗口里是一个页签：切走后本控件不可见，但 33ms 定时器原先照跑
    # （每帧 update() + 快转时逐帧 sgp4 + 整帧 paint 被调度），把 GUI 线程白烧。
    # 隐藏即停表、显示即按当前自适应间隔恢复——不改变任何画面内容。
    #: 需要在交互时保持 30fps 的事件（之后 1.2s 内仍按 30fps，然后转空闲节拍）。
    _INTERACT_EVENTS = frozenset((
        QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseMove,
        QEvent.Wheel, QEvent.TouchBegin, QEvent.TouchUpdate,
    ))

    def event(self, ev):
        """记下交互时刻；收起搜索后消费原结果行上的双击尾部。"""
        tail = getattr(self, "_search_click_tail", None)
        if tail and ev.type() in (QEvent.MouseButtonPress,
                                  QEvent.MouseButtonRelease,
                                  QEvent.MouseButtonDblClick):
            deadline, rect = tail
            if time.monotonic() <= deadline and rect.contains(ev.position().toPoint()):
                ev.accept()
                return True
            self._search_click_tail = None
        if ev.type() in self._INTERACT_EVENTS:
            self._interact_until = time.monotonic() + self.FRAME_INTERACT_HOLD_S
        return super().event(ev)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._refresh_timer.isActive():
            self._refresh_timer.start(int(self._pacing_interval_ms))
        self.visibility_changed.emit(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._refresh_timer.isActive():
            self._refresh_timer.stop()
        self.visibility_changed.emit(False)

    def _on_refresh_tick(self):
        """33ms 节拍：快转重算位置/轨迹 + 步进 goto 动画 + 摄像机锁定跟随。"""
        self._refresh_fast_time_positions()
        self._step_goto_anim()
        self._apply_camera_lock()
        self._adapt_refresh_interval()
        self.update()

    # 帧预算：上一帧耗时超过该值就认为 30fps 不再可持续。
    FRAME_BUDGET_MS = 20.0
    FRAME_MIN_INTERVAL_MS = 33
    FRAME_MAX_INTERVAL_MS = 250
    #: 无动画、无交互时的重绘间隔（2.5fps）。实测单帧 paint ≈ 57ms（星表/星座/
    #: 方位网格全量重画），30fps 连绘时主线程几乎全耗在这里；而 1× 实时速率下
    #: 星点每秒移动 ≈0.02px，400ms 一帧肉眼无差别。
    FRAME_IDLE_INTERVAL_MS = 400
    #: 交互后继续保持 30fps 的时长（秒），覆盖拖拽/缩放的连贯手感。
    FRAME_INTERACT_HOLD_S = 1.2

    def _sky_busy(self) -> bool:
        """天空当前是否需要连续平滑重绘（动画/跟随/交互窗口/快转）。

        不忙时降到 ``FRAME_IDLE_INTERVAL_MS``：内容不变，只是少画。
        """
        if self._goto_anim is not None or self._camera_lock:
            return True
        if self._selected_info is not None:
            return True
        if time.monotonic() < self._interact_until:
            return True
        try:
            return abs(self._time_rate() - 1.0) > 1e-9
        except Exception as exc:
            _log.debug("时间倍率读取失败，按「忙」处理: %s", exc)
            return True

    def _adapt_refresh_interval(self) -> None:
        """按「是否忙 + 实测帧耗时」调整重绘间隔（只改调度，不改绘制内容）。

        实测：700×700 / 120° 视场单帧 paint ≈ 57 ms，而定时器固定 33 ms
        触发——Qt 会把重绘请求连续排队，GUI 线程约 100% 忙于画天空，其它
        按钮/面板事件被饿死。这里用上一帧耗时的 EMA 定步长：帧便宜时保持
        30fps；帧贵时把间隔拉长到 ``上帧 × 1.35``，给事件循环留出余量。
        动画本身按墙钟推进（goto / 呼吸时钟），拉长间隔只影响刷新频率，
        不改变任何位置或画面内容。
        """
        ema = self._paint_ms_ema
        if not self._sky_busy():
            target = self.FRAME_IDLE_INTERVAL_MS
        elif ema <= 0.0:
            return
        elif ema <= self.FRAME_BUDGET_MS:
            target = self.FRAME_MIN_INTERVAL_MS
        else:
            target = int(min(self.FRAME_MAX_INTERVAL_MS, ema * 1.35))
        # 滞回：变化不足 6ms 不重设定时器，避免逐帧抖动。
        if abs(target - self._pacing_interval_ms) >= 6:
            self._pacing_interval_ms = target
            self._refresh_timer.setInterval(target)

    # ------------------------------------------------------------------ #
    # 快转（|rate|>1）一致性：位置、轨迹、过境面板都要跟当前模拟时刻同拍
    # ------------------------------------------------------------------ #
    def _time_rate(self) -> float:
        """当前时间倍率；取不到引擎时按 1.0（不启用快转分支）。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            return float(get_time_engine().get_rate())
        except Exception as exc:
            _log.debug("时间引擎不可用，倍率按 1.0: %s", exc)
            return 1.0

    def _view_satrec(self, name: str, line1: str, line2: str):
        """视图侧 Satrec 缓存（TLE 行变化即失效，不把旧轨道当新数据）。"""
        hit = self._view_satrec_cache.get(name)
        if hit is not None and hit[0] == line1 and hit[1] == line2:
            return hit[2]
        try:
            from sgp4.api import Satrec
            sat = Satrec.twoline2rv(line1, line2)
        except Exception as exc:
            _log.debug("TLE 解算失败，撤掉该轨迹: %s", exc)
            self._view_satrec_cache.pop(name, None)
            return None
        self._view_satrec_cache[name] = (line1, line2, sat)
        return sat

    def _refresh_fast_time_positions(self) -> None:
        """按当前模拟时刻重算卫星点与过期轨迹（快转逐帧、1× 下 4Hz）。

        为什么 1× 也要走这里：外部 ``SatelliteTracker`` 的默认节拍是 10 s
        （``interval_ms=10000``），ISS 过顶角速度 0.5–1°/s —— 点位最多落后
        5–10°，120° 视场/700px 下 30–60 px，肉眼就是"星点跑在轨迹前面或后面"，
        跳时（+10m）后也要等 10 s 才追上。天空图自己按模拟时刻现算（同一 TLE +
        同一坐标链 ``orbit._state_from_satrec``），1× 下 4Hz 足够，代价是
        每拍几颗 × sgp4 ≈ 0.2 ms。轨迹仍按 ``TRAJ_MIN_STALE_S``(10s) 重算。

        无 TLE/无法解算 → 撤掉该轨迹（宁可不画，不画过期曲线）。
        """
        rate = self._time_rate()
        slow_1x = abs(rate) <= 1.0
        if slow_1x:
            self._lock_snap_rate = None
            now_ms = time.monotonic() * 1000.0
            if now_ms - self._sat_pos_refresh_ms < self.SAT_POS_REFRESH_MS_1X:
                return
        obs = self._observer
        if obs is None or not self._sat_catalog:
            return
        try:
            from mbdsdr_ai import orbit
        except Exception as exc:
            _log.debug("轨道内核不可用，撤掉卫星点与轨迹: %s", exc)
            return
        t_unix = self._engine_unix()
        jd = t_unix / 86400.0 + 2440587.5
        self._sat_positions_unix = t_unix

        # --- 卫星点：只动带真实 TLE 的卫星对象，其余类型原样保留 ---
        for obj in self._objects:
            if getattr(obj, "obj_type", "") != "satellite":
                continue
            meta = self._sat_catalog.get(obj.name)
            if not meta or not meta.get("line1") or not meta.get("line2"):
                continue
            sat = self._view_satrec(obj.name, str(meta["line1"]),
                                    str(meta["line2"]))
            if sat is None:
                obj.visible = False
                continue
            try:
                st = orbit._state_from_satrec(
                    sat, obj.name, jd, obs["lat"], obs["lon"],
                    observer_alt_m(obs) / 1000.0)
            except Exception as exc:
                _log.debug("卫星 %s 状态解算失败，本拍不画: %s", obj.name, exc)
                st = None
            if st is None:
                obj.visible = False
                continue
            alt_d = float(st["elevation"])
            dist_km = float(st["range_km"])
            rr = float(st.get("range_rate_kms", 0.0))
            obj.azimuth_deg = float(st["azimuth"])
            obj.elevation_deg = alt_d
            obj.visible = True
            # 全精度径向速度：绘制/信息卡文案只到 0.01 km/s，多普勒不能吃这个量化
            obj.range_rate_kms = rr
            # 站心距离同口径落字段：信息卡读字段，不再依赖文案正则
            obj.range_km = dist_km
            # 与 SatelliteTracker 喂入的文案同口径（信息卡不因刷新来源而变）
            obj.description = format_satellite_description(alt_d, dist_km, rr)

        # 本拍已把卫星点对齐到模拟时刻：1× 下据此节流下一拍（快转逐帧不节流）
        self._sat_pos_refresh_ms = time.monotonic() * 1000.0

        # --- 轨迹：锚点落后当前模拟时刻超过 ~2 帧模拟推进 → 重算未来 10 分钟 ---
        stale_s = min(self.TRAJ_MAX_STALE_S,
                      max(self.TRAJ_MIN_STALE_S, 2.0 * self.TRAJ_FRAME_S * abs(rate)))
        for name in list(self._trajectories.keys()):
            anchor = self._traj_anchor.get(name)
            if anchor is None or abs(t_unix - anchor) < stale_s:
                continue
            meta = self._sat_catalog.get(name)
            sat = None
            if meta and meta.get("line1") and meta.get("line2"):
                sat = self._view_satrec(name, str(meta["line1"]),
                                        str(meta["line2"]))
            if sat is None:
                # 无法重算 → 不画过期曲线
                self._trajectories.pop(name, None)
                self._traj_anchor.pop(name, None)
                self._traj_span_s.pop(name, None)
                continue
            span = float(self._traj_span_s.get(name, self.TRAJ_SPAN_S))
            step = 60.0
            pts: List[Tuple[float, float]] = []
            k = 0
            while k * step <= span + 1e-6:
                jd_k = (t_unix + k * step) / 86400.0 + 2440587.5
                try:
                    st = orbit._state_from_satrec(
                        sat, name, jd_k, obs["lat"], obs["lon"],
                        observer_alt_m(obs) / 1000.0)
                except Exception as exc:
                    _log.debug("轨迹采样点解算失败，跳过该点: %s", exc)
                    st = None
                if st is not None:
                    pts.append((float(st["azimuth"]), float(st["elevation"])))
                k += 1
            if pts:
                self._trajectories[name] = pts
                self._traj_anchor[name] = t_unix
            else:
                self._trajectories.pop(name, None)
                self._traj_anchor.pop(name, None)
                self._traj_span_s.pop(name, None)

        # --- 过境面板：已过去的峰值不再冒充「未来过境」 ---
        self._upcoming_passes = [
            p for p in self._upcoming_passes
            if float(p.get("peak_unix", t_unix + 1.0)) >= t_unix
        ]

    # ------------------------------------------------------------------ #
    # 摄像机锁定（Stellarium StelMovementMgr::flagTracking 同款语义）
    # ----------------------------------------------------------------------------
    # Stellarium 的做法（reference/stellarium/src/core/StelMovementMgr.cpp）：
    #   - setFlagTracking(true) 要求有选中对象，先 moveToObject 缓动飞入；
    #   - updateMotion 每帧取选中对象的【当前】地平坐标，直接把视图方向
    #     重瞄到它（setViewDirection）——目标静止、星空反向流动；
    #   - 任何用户手动运动（panView/dragView/smoothPan）立即
    #     setFlagTracking(false)：用户永远接管，跟踪不与输入打架。
    # 我们的对应（坐标链与卫星绘制一致：TLE + sgp4，真实数据）：
    #   - _camera_lock 存目标星名；每 33ms tick 用当前时刻重算目标 az/el，
    #     指数趋近把 view_state 中心贴上去（平滑策略见 _apply_camera_lock）；
    #   - 拖拽/触屏平移/双击 goto/重置摄像机 → 立即解锁；
    #   - 目标落地/数据失效 → 诚实解锁并提示，画面不停在无意义角度假跟踪。
    # ------------------------------------------------------------------------
    @property
    def camera_lock_target(self) -> Optional[str]:
        """当前摄像机锁定目标星名；None = 自由摄像机。"""
        return self._camera_lock

    @property
    def track_target_name(self) -> Optional[str]:
        """当前调谐跟踪目标星名；None = 未在跟踪（与摄像机锁定独立）。"""
        return self._track_target_name if self._track_btn.isChecked() else None

    def _track_active_name(self) -> Optional[str]:
        """跟踪环实际目标：勾选态 + 目标名；缺一即视为未跟踪。"""
        if not self._track_btn.isChecked():
            return None
        return self._track_target_name or self._tune_sat_name

    def loop_state_lines(self) -> List[str]:
        """两个环的并排诚实状态（HUD 与状态卡共用，避免两处口径漂移）。

        摄像机锁定与多普勒调谐语义独立：一个开着、另一个没开时必须明说
        「仅视角 / 仅调谐」，不许让界面看起来两个都在跑。
        """
        cam = self._camera_lock
        trk = self._track_active_name()
        lines: List[str] = []
        if cam:
            lines.append(f"摄像机锁定: {cam}")
        elif trk:
            lines.append("摄像机: 未锁定（仅调谐）")
        if trk:
            lines.append(f"调谐跟踪: {trk}")
        elif cam:
            lines.append("调谐跟踪: 未开启（仅视角，未在调谐）")
        return lines

    def picked_camera_lock_row(self, obj_name: Optional[str]):
        """选中卡里的「视角」行（D4）：锁定态必须写进卡片本身。

        状态卡在左下角、信息卡在左上角，用户单看一张卡时无法判断视图是否
        被锁定。三种口径（同一事实源 ``_camera_lock``）：
          * 未锁定 → None（不占行，状态卡已写「未锁定」）；
          * 锁的是本目标 → ``("视角", "锁定 · 天动星静")``；
          * 锁的是别的目标 → ``("视角", "未锁定（锁在 <名字>）")``，
            不许靠「没有这行」去猜。
        """
        cam = self._camera_lock
        if not cam:
            return None
        if obj_name is not None and str(cam) == str(obj_name):
            return ("视角", "锁定 · 天动星静")
        return ("视角", f"未锁定（锁在 {cam}）")

    def set_camera_lock(self, name: Optional[str]) -> bool:
        """设定/解除摄像机锁定。成功锁定返回 True；目标不可解算返回 False。"""
        if name is None:
            self._unlock_camera("")
            return True
        if self._lock_target_azalt(name) is None:
            why = self._lock_denied_reason
            # 站址不可信时如实说原因（与过境预测同一守卫），不笼统报「数据不可用」
            self._camera_notice = (
                f"无法锁定：站址不可信（{why}），拒绝用该站址算卫星位置"
                if why else f"无法锁定：{name} 轨道数据不可用")
            self._camera_notice_until = time.time() + 3.0
            self.update()
            return False
        self._camera_lock = str(name)
        self._lock_snap_rate = None
        self._lock_prev_target = None
        self._pending_time_jump = None
        if getattr(self, "_station_warning", ""):
            # 放宽必须留痕：锁定了，但让用户知道这个位置被启发式怀疑。
            self._camera_notice = f"站址提醒：{self._station_warning}"
            self._camera_notice_until = time.time() + 3.0
        self._sync_camera_btn()
        self.update()
        return True

    def _on_camera_toggled(self, on: bool):
        """按钮开关 → 锁定当前选中卫星 / 解锁。"""
        if on:
            name = self._tune_sat_name or (
                self._hovered_object.name if self._hovered_object else None)
            if not name:
                # 无选中：复位开关，不残留假状态
                self._camera_notice = "无法锁定：未选中卫星或轨道数据不可用"
                self._camera_notice_until = time.time() + 3.0
                self._camera_lock = None
                self._sync_camera_btn()
            elif not self.set_camera_lock(name):
                # set_camera_lock 已按真实原因写入提示（站址不可信/轨道数据
                # 不可用）；这里只复位开关，不覆盖成笼统文案。
                self._camera_lock = None
                self._sync_camera_btn()
        else:
            self._unlock_camera("")

    def _unlock_camera(self, notice: str):
        """解除锁定；notice 非空时显示诚实退出原因（3s 淡出）。"""
        was = self._camera_lock
        self._camera_lock = None
        self._lock_snap_rate = None
        self._lock_prev_target = None
        self._pending_time_jump = None
        if notice and was:
            self._camera_notice = notice
            self._camera_notice_until = time.time() + 3.0
        self._sync_camera_btn()
        self.update()

    def _sync_camera_btn(self):
        """按钮状态与 _camera_lock 对齐（不递归触发 toggled）。"""
        locked = self._camera_lock is not None
        if self._camera_btn.isChecked() != locked:
            self._camera_btn.blockSignals(True)
            self._camera_btn.setChecked(locked)
            self._camera_btn.blockSignals(False)

    def _station_trust_reason(self) -> Optional[str]:
        """站址可信度（复用 mbdsdr_ai.station 的唯一守卫，不另立阈值）。

        摄像机锁定是**只读视图**，用计算口径：显式 (0,0)（几内亚湾）或海上
        坐标照常锁定，但把可疑位置原因存到 ``_station_warning`` 供提示。
        观测站未设置/无来源凭据（真没配）仍返回原因字符串。
        """
        obs = self._observer
        if obs is None:
            return "观测站未设置"
        try:
            from mbdsdr_ai.station import StationFix, trust_for_calculation
            ev = trust_for_calculation(StationFix(
                obs["lat"], obs["lon"], observer_alt_m(obs),
                source="user"))
        except Exception as e:  # noqa: BLE001 - 守卫失败要留痕，不能默认可信
            _log.debug("站址可信度守卫失败，按不可信处理: %s", e)
            return f"站址校验失败（{type(e).__name__}: {e}）"
        if ev["trusted"]:
            self._station_warning = ev.get("station_warning") or ""
            return None
        return "；".join(ev["reasons"]) or "站址不可信"

    def _lock_target_azalt(self, name: str):
        """目标星当前 az/el（与卫星绘制同一坐标链：TLE + sgp4 现算）。

        返回 (az, el)；站址不可信/TLE 缺失/解算失败返回 None（诚实）。
        站址不可信时把具体原因写入 ``_lock_denied_reason``（拒绝用默认站址算）。
        """
        self._lock_denied_reason = None
        reason = self._station_trust_reason()
        if reason is not None:
            self._lock_denied_reason = reason
            return None
        meta = self._sat_catalog.get(name)
        obs = self._observer
        if meta is None or obs is None:
            return None
        line1, line2 = meta.get("line1"), meta.get("line2")
        if not line1 or not line2:
            return None
        try:
            from sgp4.api import Satrec
            from mbdsdr_ai import orbit
            sat = Satrec.twoline2rv(line1, line2)
            st = orbit._state_from_satrec(
                sat, name, self._current_jd(),
                obs["lat"], obs["lon"], observer_alt_m(obs) / 1000.0)
        except Exception as exc:
            _log.debug("锁定目标解算失败，按无目标处理: %s", exc)
            return None
        if st is None:
            return None
        return float(st["azimuth"]), float(st["elevation"])

    def notify_time_jump(self, label: str) -> None:
        """一次性时间跳转（面板 ±10m / 跳到此刻）后由面板调用。

        确定语义（下一帧在 ``_apply_camera_lock`` 里执行）：
          * 目标仍在地平线上 -> 继续锁定，但**直接贴住**新时刻的位置并提示，
            不做「瞬移后缓慢追上」的假跟踪；
          * 目标已落地/轨道失效 -> 诚实解锁并说明是跳转所致；
          * 未锁定时只复位快转直贴提示状态，无其它副作用。
        """
        self._pending_time_jump = str(label)
        self._lock_prev_target = None
        self._lock_snap_rate = None

    def _apply_camera_lock(self):
        """33ms tick：把视图中心贴到锁定目标的当前 az/el。

        平滑策略：指数趋近 center += delta * 0.25（每 tick 33ms）。静止目标
        无稳态误差；运动目标稳态滞后 ≈ 3 倍单帧目标位移（LEO 在 30fps 下
        约 0.1-0.15°，亚度级）；方位角按最短路径。
        快转（|rate|>1）且单帧目标位移超过 LOCK_SMOOTH_MAX_STEP_DEG 时，
        平滑跟随必然跟不上（×300 一帧模拟 10s，目标可动数度到数十度）→
        改为逐帧直贴（k=1），并一次性诚实提示「跟不上，已直贴」；位移超过
        LOCK_FAST_SLIDE_STEP_DEG 时提示画面只能按帧跳进（不改口、不冒充平滑）。
        目标落地（el<0）/数据失效 → 诚实解锁并提示。

        时间跳转（面板一次性跳时）单独处理：目标仍可见就按新时刻直接贴住
        并提示；目标已落地则解锁并说明——不把大跨度跳转伪装成平滑跟踪。
        """
        if self._camera_lock is None:
            self._pending_time_jump = None
            return
        name = self._camera_lock
        jump = self._pending_time_jump
        self._pending_time_jump = None
        res = self._lock_target_azalt(name)
        if res is None:
            why = self._lock_denied_reason
            if why:
                msg = f"摄像机已解锁：站址不可信（{why}），拒绝继续跟踪"
            else:
                msg = f"摄像机已解锁：{name} 轨道数据失效"
            if jump:
                msg += f"（时间跳转 {jump} 后）"
            self._unlock_camera(msg)
            return
        az, el = res
        if el < 0.0:
            msg = (f"摄像机已解锁：时间跳转 {jump} 后 {name} 已落入地平线下"
                   if jump else f"摄像机已解锁：{name} 落入地平线下")
            self._unlock_camera(msg)
            return
        vs = self.view_state
        if jump:
            # 大跨度跳转：锁定语义明确——目标还在天上就继续锁，但直接贴住，
            # 不缓动（缓动会看起来像「瞬移后假装还在慢慢跟」）。
            vs.center_az = az % 360.0
            vs.center_alt = max(-89.9999, min(89.9999, el))
            self._lock_prev_target = (az, el)
            self._lock_snap_rate = None
            self._camera_notice = (
                f"时间跳转 {jump}：{name} 仍在天空 "
                f"{format_angle_deg(el)}，已按新时刻直接贴住并继续锁定")
            self._camera_notice_until = time.time() + 4.0
            return
        d_az = ((az - vs.center_az + 540.0) % 360.0) - 180.0
        d_alt = el - vs.center_alt
        if abs(d_az) < 1e-6 and abs(d_alt) < 1e-6:
            return
        rate = self._time_rate()
        k = self.LOCK_SMOOTH_K
        # 逐帧真实目标位移（首帧/换星后无基准 → 0，不把初始捕获跳转谎报成跟不上）
        prev = self._lock_prev_target
        move_deg = (0.0 if prev is None
                    else angular_separation_deg(prev[0], prev[1], az, el))
        self._lock_prev_target = (az, el)
        if abs(rate) > 1.0:
            step_deg = angular_separation_deg(
                vs.center_az, vs.center_alt, az, el)
            if step_deg > self.LOCK_SMOOTH_MAX_STEP_DEG:
                k = 1.0                       # 逐帧直贴：贴住中心，不滞后
                if move_deg > self.LOCK_SMOOTH_MAX_STEP_DEG:
                    self._note_fast_lock(rate, move_deg)
        vs.center_az = (vs.center_az + d_az * k) % 360.0
        vs.center_alt = max(-89.9999, min(89.9999, vs.center_alt + d_alt * k))

    def _note_fast_lock(self, rate: float, step_deg: float) -> None:
        """快转直贴的一次性诚实提示（同一倍率只提示一次，解锁/换目标复位）。

        不改口成「平滑」：说清楚跟不上（单帧位移多大）、改成了逐帧直贴；
        位移大到直贴也只能按帧跳进时，明确建议降速观察。
        """
        if self._lock_snap_rate == rate:
            return
        self._lock_snap_rate = rate
        label = (f"×{abs(rate):g}" if rate > 0 else f"倒放×{abs(rate):g}")
        text = (f"摄像机跟踪：{label} 快转下单帧目标位移 "
                f"{format_angle_deg(step_deg)}，"
                f"平滑跟随跟不上，已改为逐帧直贴")
        if step_deg > self.LOCK_FAST_SLIDE_STEP_DEG:
            text += "（画面按帧跳进，建议降速观察）"
        self._camera_notice = text
        self._camera_notice_until = time.time() + 4.0

    def goto_animated(self, az_deg: float, alt_deg: float,
                      fov_deg: Optional[float] = None,
                      duration_ms: float = 200.0) -> None:
        """Stellarium 式 goto：带 OutCubic 缓动的居中飞行。

        与帧率解耦（真实墙钟毫秒推进）：帧率波动下终点一致。
        新飞行自然替换旧飞行；拖拽/滚轮/触屏手势会打断（见各事件处理）。
        """
        from mbdsdr_ai.sky_interaction import GotoAnimation
        self._goto_anim = GotoAnimation(self.view_state.copy(),
                                        az_deg, alt_deg, fov_deg,
                                        duration_ms)
        self._goto_start_ms = self._goto_clock()
        self.update()

    def _cancel_goto_anim(self) -> None:
        """打断进行中的 goto 飞行（用户主动接管视角时）。"""
        self._goto_anim = None

    def _step_goto_anim(self) -> None:
        anim = self._goto_anim
        if anim is None:
            return
        vs, done = anim.step(self._goto_clock() - self._goto_start_ms)
        self.view_state = vs
        if done:
            self._goto_anim = None
        self.update()

    # ========================================================================
    # 自包含 UI: 搜索框 / 信息卡 / FOV 显示 (Stellarium 顶栏)
    # ========================================================================
    def _build_search_widgets(self):
        """顶部搜索框 + 分类结果下拉。"""
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import (
            QLineEdit, QListWidget, QListWidgetItem, QStyledItemDelegate)

        class _WrapDelegate(QStyledItemDelegate):
            """行宽交给视图：长文本的默认 sizeHint 会把整行撑出视口。

            水平滚动条已关，撑出去的部分等于看不到；把宽度报成 0 让
            QListView 按 viewport 宽折行，高度仍按真实换行后的行数算。
            """

            def sizeHint(self, option, index):  # noqa: N802 (Qt 命名)
                hint = super().sizeHint(option, index)
                return QSize(0, hint.height())

        self._QLineEdit = QLineEdit
        self._QListWidget = QListWidget
        self._QListWidgetItem = QListWidgetItem
        self._search_edit = QLineEdit(self)
        self._search_edit.setPlaceholderText("搜索天体: ISS / Vega / NOAA…")
        self._search_edit.setMinimumHeight(22)
        self._search_edit.setMaximumHeight(32)
        # 深色输入框：默认 QLineEdit 是白底，压在星空上像贴了张纸；
        # 星象仪底部唤出时尤其刺眼（夜空中间一块白）。
        self._search_edit.setStyleSheet(
            "QLineEdit { background-color: rgba(18,20,26,0.92);"
            " color: #E6EAF2; border: 1px solid rgba(255,255,255,0.34);"
            " border-radius: 8px; padding: 3px 9px; }"
            "QLineEdit:focus { border-color: rgba(120,170,255,0.78); }")
        self._search_edit.textChanged.connect(self._on_search_text)
        self._search_popup = QListWidget(self)
        # 子浮层沿用 _show_search_popup 的视图内坐标；不让 Qt.Popup 抢走
        # 键盘抓取，连续输入和输入法始终留在 QLineEdit。
        self._search_popup.setFocusProxy(self._search_edit)
        self._search_popup.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 长说明折行显示，绝不靠横向滚动/省略号藏字（用户看不到的那截等于没说）。
        self._search_popup.setWordWrap(True)
        self._search_popup.setTextElideMode(Qt.ElideNone)
        self._search_popup.setItemDelegate(_WrapDelegate(self._search_popup))
        self._search_popup.hide()
        self._search_edit.installEventFilter(self)
        # 结果是夜空上的浮层，跟输入框同一套深色；白底黑字会把星辰全压掉。
        self._search_popup.setStyleSheet(
            "QListWidget { background-color: #14161c; color: #D8DEEA;"
            " border: 1px solid rgba(255,255,255,0.34); border-radius: 8px;"
            " padding: 4px; }"
            "QListWidget::item { padding: 5px 8px; border-radius: 6px; }"
            "QListWidget::item:selected {"
            " background-color: rgba(90,140,255,0.38); color: #FFFFFF; }")
        self._search_popup.clicked.connect(self._on_search_picked)
        self._search_results: List[Dict[str, object]] = []
        self._search_click_tail = None
        # 独立浮层表头，不占结果行号；长说明可滚动，输入焦点仍在找星框。
        from PySide6.QtWidgets import QTextEdit
        self._target_header = QTextEdit(self._search_popup)
        self._target_header.setReadOnly(True)
        self._target_header.setFocusPolicy(Qt.NoFocus)
        self._target_header.setTextInteractionFlags(Qt.NoTextInteraction)
        self._target_header.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._target_header.setStyleSheet(
            "QTextEdit { background: #14161c; color: #D8DEEA; border: none; }")
        self._target_header.hide()
        self._target_snapshot = None
        # 只在已有绘制事件中检查快照，不加推荐 timer，不在绘制中计算候选。
        self.installEventFilter(self)

    def eventFilter(self, watched, event):  # noqa: N802 (Qt 命名)
        if watched is self:
            if event.type() in (QEvent.Hide, QEvent.WindowDeactivate):
                self._search_popup.hide()
            elif event.type() == QEvent.Paint:
                self._check_target_snapshot()
        if watched is getattr(self, "_search_edit", None):
            popup = self._search_popup
            if event.type() == QEvent.FocusOut:
                popup.hide()
            elif event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
                key = event.key()
                if (key == Qt.Key_F5 and popup.isVisible()
                        and not self._search_edit.text().strip()):
                    event.accept()
                    if event.type() == QEvent.KeyPress:
                        self._show_target_results()
                    return True
                if key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Return,
                           Qt.Key_Enter, Qt.Key_Escape):
                    # 不把搜索导航键交给天空/时间快捷键。
                    event.accept()
                    if event.type() == QEvent.ShortcutOverride:
                        return True
                    if key == Qt.Key_Escape:
                        if popup.isVisible():
                            popup.hide()
                        else:
                            self.hide_search()
                    elif popup.isVisible() and self._search_results:
                        if key in (Qt.Key_Return, Qt.Key_Enter):
                            self._on_search_picked(popup.currentIndex())
                        else:
                            row = popup.currentRow()
                            step = 1 if key == Qt.Key_Down else -1
                            row = max(0, min(popup.count() - 1, row + step))
                            popup.setCurrentRow(row)
                            popup.scrollToItem(popup.item(row))
                    return True
        return super().eventFilter(watched, event)

    def set_satellite_catalog(self, catalog: List[Dict[str, object]]):
        """SatelliteTracker 喂入当前 TLE 目录, 供信息卡/搜索分类。"""
        self._sat_catalog = {}
        self._view_satrec_cache.clear()
        for e in (catalog or []):
            name = str(e.get("name", ""))
            if not name:
                continue
            line1 = str(e.get("line1", ""))
            norad = _sats.norad_from_tle(line1)
            meta = _sats.SATELLITE_INDEX.get(norad) if norad else None
            self._sat_catalog[name] = {
                "norad": norad,
                "cospar": _sats.cospar_from_tle(line1,
                                                meta.cospar_override if meta else ""),
                "kind": meta.kind if meta else "satellite",
                "kind_label": meta.kind_label if meta else "Artificial Satellite",
                "aliases": list(meta.aliases) if meta else [name],
                "line1": line1,
                "line2": str(e.get("line2", "")),
                "freq_mhz": _positive_mhz_or_none(e.get("freq_mhz")),
                # TLE 可追溯（B2）：来源/历元透传（缺省空串，不编造）
                "tle_source": str(e.get("tle_source", "")),
                "tle_epoch": str(e.get("tle_epoch", "")),
            }
        self.update()

    # ========================================================================
    # 公共 API
    # ========================================================================

    def set_objects(self, objects: List[SkyObject]):
        """设置天空对象列表。"""
        self._objects = objects
        self.sky_objects = objects
        self.update()

    def set_data_source(self, source: str):
        """设置数据来源标注："none" / "real"。"""
        if source not in ("none", "real"):
            source = "none"
        self._data_source = source
        self.update()

    def set_site_note(self, note: str) -> None:
        """站址口径标注（例：「示例位置 · 中性坐标 · 非你的位置」）。

        非空时沉浸卡的位置行与右下角常显它。示例站址只供看天，不能让
        方位/高度读数看起来像是从用户实际位置量出来的；真实 GNSS 或手填
        坐标就位后由主窗口传空串清掉。
        """
        self._site_note = str(note or "").strip()
        self.update()

    def get_site_note(self) -> str:
        return self._site_note

    def set_callsign(self, callsign: str):
        """设置操作员呼号（由主窗口从 desktop_settings.json 注入）。
        仅用于日志/通联标识，天空信息卡不再常驻绘制这一行。

        空串/空白 = 未设置，左下角信息卡显“呼号：未设置”。绝不写死呼号。
        """
        self._callsign = str(callsign or "").strip()
        self.update()

    def set_satellites_connected(self, connected: bool):
        """标记卫星轨道计算是否真正连通（TLE+sgp4 成功）。"""
        self._satellites_connected = bool(connected)
        self.update()

    def set_tle_loaded(self, loaded: bool):
        """标记 TLE 数据是否成功加载。"""
        self._tle_loaded = bool(loaded)
        self.update()

    def set_observer(self, lat: Optional[float], lon: Optional[float],
                     alt: Optional[float] = None):
        """直接设置观测站坐标（替代 GNSS/配置自动检测）。

        None/None 清除观测站，天空图回到"地面站未设置"空状态。
        """
        if lat is None or lon is None:
            self._observer = None
            self.set_data_source("none")
            self._on_station_lost()
        else:
            self._observer = {
                "lat": float(lat),
                "lon": float(lon),
                "alt_m": float(alt) if alt is not None else 0.0,
            }
            if self._data_source == "none":
                self.set_data_source("real")
        self.update()

    def set_antenna_pointing(self, azimuth_deg: float, elevation_deg: float,
                             beamwidth_deg: Optional[float] = None,
                             gain_dbi: Optional[float] = None,
                             is_tracking: bool = False,
                             target_name: str = "",
                             pointing_source: str = "") -> None:
        """注入**真实**天线指向（旋转器/云台/跟踪环），并标记为已知指向。

        这是「波束 + 十字指针 + 状态卡 AZ/EL」唯一的事实来源。没人调用时
        视图一律按「无指向数据」处理：不画占位波束、状态卡写「—」，
        绝不把构造函数的默认值（正北 45°、30° 波束、5 dBi）当真数据。

        ``pointing_source``（``readback`` / ``simulated`` / ``command`` / ``""``）
        决定状态卡标签，见 ``AntennaPointing``：指令角不得标成实测。
        """
        self._antenna = AntennaPointing(
            azimuth_deg=float(azimuth_deg) % 360.0,
            elevation_deg=float(elevation_deg),
            beamwidth_deg=(self._antenna.beamwidth_deg
                           if beamwidth_deg is None else float(beamwidth_deg)),
            gain_dbi=(self._antenna.gain_dbi
                      if gain_dbi is None else float(gain_dbi)),
            is_tracking=bool(is_tracking),
            target_name=str(target_name),
            has_pointing=True,
            pointing_source=str(pointing_source or ""),
        )
        self.update()

    def clear_antenna_pointing(self) -> None:
        """旋转器断开时清除指向：波束/指针消失，状态卡回到「—」。"""
        self._antenna.has_pointing = False
        self._antenna.pointing_source = ""
        self.update()

    def _on_station_lost(self) -> None:
        """站址失效：两个环各自收口，不留单边假状态。

        摄像机锁定依赖站址算 az/el；观测站没了就无法继续，必须解锁并说
        原因。调谐跟踪同理停环（发信号让主窗口停 500ms 轮询与云台）。
        """
        if self._camera_lock is not None:
            self._unlock_camera(
                "摄像机已解锁：观测站未设置或已失效，无法继续跟踪")
        self._stop_track_ui()
        self._stop_gimbal_ui()
        self._update_tune_button()

    def set_gnss_position(self, fix_dict: dict):
        """由真实串口 GNSS fix 驱动观测站坐标与数据来源标注。

        海拔归一化（2026-11-06 修）：``gnss_monitor`` 只给 RMC 级定位时
        ``altitude_m`` 是 **None**（有经纬、无海拔）。此前原样塞进
        ``_observer["alt_m"]``，下游 ``float(None)`` / ``None / 1000.0`` 每帧
        抛 TypeError —— 而 ``_ground_station()`` 被星表/DSO/行星/日月绘制和
        拾取每帧调用，等于整张星图每帧报错。这里统一按海平面 0 m 归一化，
        并在 ``alt_assumed`` 留痕（不冒充"已解算海拔"）。
        """
        source = fix_dict.get("source", "none")
        if source == "real" and fix_dict.get("latitude") is not None \
                and fix_dict.get("longitude") is not None:
            raw_alt = fix_dict.get("altitude_m")
            alt_assumed = raw_alt is None
            self._observer = {
                "lat": float(fix_dict["latitude"]),
                "lon": float(fix_dict["longitude"]),
                "alt_m": 0.0 if alt_assumed else float(raw_alt),
                # 供状态卡/读数如实标注「海拔未解，按 0 m」
                "alt_assumed": alt_assumed,
            }
            self.set_data_source("real")
        else:
            # 用户主动选过「先看看示例天空」时，别让"没插 GNSS"把展示态
            # 打回纯空屏：那是带标注的示例坐标，不是定位结论。真实 GNSS
            # 一旦来 fix，上面的分支会直接覆盖它，主窗口随即清掉标注。
            if self._site_note:
                self.update()
            else:
                self._observer = None
                self.set_data_source("none")
                self._on_station_lost()
        self._record_runtime_fix(fix_dict)

    def _record_runtime_fix(self, fix_dict: dict) -> None:
        """把 fix 交给进程级运行时快照（时间/站址/来源），失败不影响绘制。"""
        try:
            from mbdsdr_ai.runtime_sources import get_runtime_sources
            get_runtime_sources().record_fix(fix_dict)
        except Exception as exc:  # 模块缺失或记录失败都不得打断星图绘制
            _log.debug("运行时快照记录站址失败，星图继续绘制: %s", exc)

    def get_observer(self) -> Optional[Dict[str, float]]:
        return self._observer

    def set_celestial_bodies(self, sun: Optional[Dict[str, float]],
                             moon: Optional[Dict[str, float]],
                             sky_brightness: float):
        """喂入真实太阳/月亮位置与天空亮度因子（由 SatelliteTracker 计算）。"""
        self._sun = sun
        self._moon = moon
        self._sky_brightness = max(0.0, min(1.0, float(sky_brightness)))
        self.update()

    def set_upcoming_passes(self, passes: List[Dict],
                            gate_deg: Optional[float] = None,
                            show_low: bool = False,
                            window_hours: Optional[float] = None,
                            scanned: Optional[int] = None,
                            catalog_size: Optional[int] = None):
        """喂入未来过境列表（rise 时刻 HH:MM:SS(UTC) + max_alt + duration_min）。

        ``gate_deg`` / ``show_low`` / ``window_hours`` 只用于标题口径：列表按
        **峰值仰角** ≥ 门筛选，窗口为用户设置的小时数（1–72h）；低仰角开关
        打开时 5°–用户门的过境会额外列出并标注「低仰角」。

        ``scanned`` / ``catalog_size``：预测只扫 TLE 目录的前 N 颗（24h 粗扫是
        每颗 ~1500 次 sgp4，全目录扫会拖垮 5s 刷新）。目录比 N 大时必须在标题
        里写明「仅扫前 N/M 颗」，否则用户会把"没列出"读成"没有过境"。
        """
        self._upcoming_passes = list(passes)[:12]
        self._pass_gate_deg = gate_deg
        self._pass_window_hours = window_hours
        self._pass_show_low = bool(show_low)
        self._pass_scanned = scanned
        self._pass_catalog_size = catalog_size
        self.update()

    # ------------------------------------------------------------------ #
    # 真实 GNSS 卫星天空图（NMEA GSV/GSA 驱动）
    # ------------------------------------------------------------------ #

    @staticmethod
    def _talker_to_constellation(talker: str, prn: int) -> str:
        """NMEA talker 前缀 -> 星座名（口径见 desktop/constants.cons_of_talker）。"""
        return cons_of_talker(talker, prn)

    def update_gnss_satellites(self, gsv_frames: List[Dict],
                               gsa_frame: Optional[Dict] = None):
        """入口：喂入最新 GSV（可多 talker）与可选 GSA，刷新天空图卫星层。

        无 GSV 数据时标记未连接、不画任何假卫星。
        """
        merged: Dict[Tuple[str, int], Dict] = {}
        for frame in (gsv_frames or []):
            talker = frame.get("talker", "")
            for sat in frame.get("sats", []) or []:
                prn = sat.get("id")
                if not isinstance(prn, int):
                    continue
                el = sat.get("elevation")
                az = sat.get("azimuth")
                if el is None or az is None:
                    continue
                cons = self._talker_to_constellation(talker, prn)
                key = (cons, prn)
                merged[key] = {
                    "prn": prn,
                    "talker": talker,
                    "constellation": cons,
                    "elevation": float(el),
                    "azimuth": float(az),
                    "snr_db": sat.get("snr_db"),
                }
        self._gnss_satellites = list(merged.values())

        self._gnss_sats_used = set()
        self._gnss_fix_type = 0
        if gsa_frame:
            try:
                self._gnss_sats_used = {
                    int(p) for p in (gsa_frame.get("satellites_used") or [])
                    if isinstance(p, int)
                }
            except (TypeError, ValueError):
                self._gnss_sats_used = set()
            try:
                self._gnss_fix_type = int(gsa_frame.get("fix_type") or 0)
            except (TypeError, ValueError):
                self._gnss_fix_type = 0

        self._gnss_connected = len(self._gnss_satellites) > 0
        self.update()

    def _gnss_fix_text(self) -> str:
        """卡片上的「固定: …」：3D/2D/无，**没收到 GSA 时写「未知」**。

        旧实现用 ``{3:"3D",2:"2D"}.get(..., "无")``，把「没收到 GSA」（0）与
        「接收机报无定位」（1）画成同一个「无」——不少模块根本不吐 GSA，于是
        明明已定位，天空图卡片却说没定位。短标签词汇收口在
        ``link_status_text.fix_dimension_short``，不再本文件自写一份映射。
        """
        return fix_dimension_short(self._gnss_fix_type)

    def add_object(self, obj: SkyObject):
        self._objects.append(obj)
        self.sky_objects = self._objects
        self.update()

    def clear_objects(self):
        self._objects.clear()
        self.sky_objects = self._objects
        self.update()

    def set_antenna(self, antenna: AntennaPointing):
        self._antenna = antenna
        self.update()

    def get_antenna(self) -> AntennaPointing:
        return self._antenna

    def set_time_info(self, time_info: dict):
        self._time_info.update(time_info)
        self.update()

    def set_heatmap(self, cells: List[HeatmapCell]):
        """设置热力图单元格。仅当外部喂入真实射频扫描数据时才调用。"""
        self._heatmap = cells
        self._show_heatmap = len(cells) > 0
        self.update()

    def set_trajectory(self, name: str, points: List[Tuple[float, float]],
                       anchor_unix: Optional[float] = None,
                       span_s: float = 600.0):
        """设置卫星轨迹点（az, el）。

        anchor_unix 为这批点的基准模拟时刻：给了锚点后，快转下视图会按当前
        模拟时刻重算（过期曲线不画）。不给锚点 = 旧语义（外部喂入即画，
        视图不自行重算），保持既有调用方行为不变。
        """
        self._trajectories[name] = points
        if anchor_unix is None:
            self._traj_anchor.pop(name, None)
            self._traj_span_s.pop(name, None)
        else:
            self._traj_anchor[name] = float(anchor_unix)
            self._traj_span_s[name] = float(span_s)
        self.update()

    def clear_trajectories(self):
        self._trajectories.clear()
        self._traj_anchor.clear()
        self._traj_span_s.clear()
        self.update()

    def clear(self):
        """清空所有天空图数据（卫星/轨迹/热力图/天体/GNSS），保留视图设置。

        这是外部重置天空图的标准入口。清空后天空图回到空状态提示。
        """
        self._objects.clear()
        self.sky_objects = self._objects
        self._trajectories.clear()
        self._traj_anchor.clear()
        self._traj_span_s.clear()
        self._heatmap.clear()
        self._show_heatmap = False
        self._sun = None
        self._moon = None
        self._sky_brightness = 0.0
        self._upcoming_passes.clear()
        self._gnss_satellites.clear()
        self._gnss_sats_used.clear()
        self._gnss_connected = False
        self._gnss_fix_type = 0
        self._hovered_object = None
        self._signal_sats.clear()
        self._observer = None
        self._data_source = "none"
        self._satellites_connected = False
        self._tle_loaded = False
        self.update()

    def set_sat_signal(self, name: str, present: bool):
        """信号出现点亮：跟踪闭环在频带里听到该星时置 True，星标加辉光。

        无数据/信号消失置 False（调用方负责按 SNR 回差判定），不自主猜测。
        """
        name = str(name)
        if present:
            self._signal_sats.add(name)
        else:
            self._signal_sats.discard(name)
        self.update()

    def set_show_grid(self, show: bool):
        self._show_grid = show
        self.update()

    def set_show_compass(self, show: bool):
        self._show_compass = show
        self.update()

    def set_show_heatmap(self, show: bool):
        self._show_heatmap = show
        self.update()

    def set_show_trajectories(self, show: bool):
        self._show_trajectories = show
        self.update()

    def set_show_eqgrid(self, show: bool):
        """赤道网格（RA 时圈 + 赤纬圈）开关。"""
        self._show_eqgrid = bool(show)
        self.update()

    @property
    def dso_profile(self) -> str:
        return self._dso_profile

    def set_dso_profile(self, profile: str) -> None:
        """切换 DSO 数据 profile；完整目录只在显式选择后加载。"""
        value = str(profile).strip().lower()
        if value not in ("builtin", "full"):
            raise ValueError("DSO profile 只能是 builtin 或 full")
        if value == self._dso_profile:
            return
        self._dso_profile = value
        self._dso_catalog_cache = None
        self._dso_selection = None
        self._dso_selection_key = None
        self._dso_error = ""
        self._body_info_key = None
        if self._picked_body and self._picked_body.get("kind") == "dso":
            self._picked_body = None
            self._body_info = None
        self._status_card_view_h = float(self._status_card_height())
        self.update()

    def _dso_catalog(self):
        from mbdsdr_ai.astronomy import dso as _dso
        if self._dso_profile == "builtin":
            self._dso_error = ""
            return _dso.BUILTIN_CATALOG
        if self._dso_catalog_cache is None:
            try:
                self._dso_catalog_cache = _dso.load_dso_catalog(
                    _dso.FULL_DSO_PATH)
            except (ImportError, OSError, ValueError, TypeError, KeyError) as exc:
                self._dso_error = f"完整 DSO 目录不可用: {type(exc).__name__}"
                raise
        self._dso_error = ""
        return self._dso_catalog_cache

    def _status_card_height(self) -> float:
        return float(self.INFO_CARD_H) + (
            18.0 if self._dso_profile == "full" else 0.0)

    # ---- 图层总入口（对齐原型 skyToolbar 的按钮集合）--------------------
    # 名字固定成原型的 data-tb 语义，UI/测试/以后的 AI 工具都按同一套键说话。
    # milkyway 使用有署名的真实全天纹理，默认关闭，避免改变既有夜空基线。
    LAYER_KEYS = ("orbits", "labels", "atmosphere", "landscape",
                  "constellations", "dso", "milkyway", "azgrid", "eqgrid",
                  "sats", "hud", "night")

    def layer_state(self) -> Dict[str, bool]:
        """当前各图层开关状态（UI 回显与 AI 查询共用同一份事实源）。"""
        return {
            "orbits": bool(self._show_trajectories),
            "labels": bool(self._show_labels),
            "atmosphere": bool(self._show_atmosphere),
            "landscape": bool(self._show_landscape),
            "constellations": bool(self._show_constellations),
            "dso": bool(self._show_dso),
            "milkyway": bool(self._show_milkyway),
            "azgrid": bool(self._show_azgrid and self._show_grid),
            "eqgrid": bool(self._show_eqgrid),
            "sats": bool(self._show_satellites),
            "hud": bool(self._show_hud),
            "night": bool(self._night_vision),
        }

    def set_layer(self, name: str, on: bool) -> bool:
        """按原型键名开关图层，返回实际生效值。

        未知键直接 ValueError：宁可让调用方当场炸，也不静默忽略一个
        「以为开了其实没开」的开关。
        """
        key = str(name)
        on = bool(on)
        if key == "orbits":
            self._show_trajectories = on
        elif key == "labels":
            self._show_labels = on
        elif key == "atmosphere":
            self._show_atmosphere = on
        elif key == "landscape":
            self._show_landscape = on
        elif key == "constellations":
            self._show_constellations = on
        elif key == "dso":
            self._show_dso = on
        elif key == "milkyway":
            self._show_milkyway = on
            self._milkyway_cache_key = None
            self._milkyway_error = ""
        elif key == "hud":
            self._show_hud = on
        elif key == "azgrid":
            self._show_azgrid = on
            self._show_grid = on
        elif key == "eqgrid":
            self._show_eqgrid = on
        elif key == "sats":
            self._show_satellites = on
        elif key == "night":
            self._apply_night_vision(on)
        else:
            raise ValueError(f"未知图层：{name!r}；可用：{self.LAYER_KEYS}")
        self.update()
        return on

    def _apply_night_vision(self, on: bool, *, emit: bool = True) -> None:
        """夜视状态唯一写入口：改状态 + 重绘 + 通知主窗口压下浮层。

        两条入口（图层按钮 ``set_layer("night")`` 与外部 ``set_night_vision``）
        都走这里，状态与信号不会分叉；值没变就不发信号，避免每帧重设特效。
        """
        on = bool(on)
        changed = on != bool(self._night_vision)
        self._night_vision = on
        self.update()
        if changed and emit:
            self.night_vision_changed.emit(on)

    def set_night_vision(self, on: bool) -> None:
        """夜视模式：整幅画面压成单一红光（户外保暗适应）。

        不是滤镜贴图：把画面乘成红通道再把暗部提上来，等于把亮度信息
        全部搬到红光上——屏幕发光以红为主时瞳孔不收缩，这才是夜视仪
        真正在做的事。浮层控件由主窗口按 ``night_vision_changed`` 同步。
        """
        self._apply_night_vision(on)

    def reset_view(self):
        """重置摄像机：回到天顶居中 + FOV=120°，并解除摄像机锁定。

        （「摄像机」 = 用户可见的视图/视角概念；内部标识仍叫 view_state，
        见 _camera_lock 区块的术语映射注释。）
        """
        self._unlock_camera("")
        self.view_state.look_at(0.0, 90.0)
        self.view_state.zoom_to(120.0)
        self._rotation = 0.0
        self.update()

    def enter_horizon_view(self, az_deg: float = 0.0):
        """星象仪模式入口视角：朝地平（与 Stellarium 默认构图一致——
        地景剪影与辉光带入画；天顶俯视留给 RF 全域工具）。

        构图按"天多地少"定：中心仰角 25°、FOV 90°——地平线压到画面下方
        约四分之三处，天上留出 0°–70° 的整片可见天区。地平线以下的地下
        区域再多也是纯黑，不该占掉半屏（旧值 alt=20/FOV=120 时地平线正好
        压在画面正中，星象仪像在半空悬着）。
        """
        self._cancel_goto_anim()
        self.view_state.look_at(float(az_deg) % 360.0, 25.0)
        self.view_state.zoom_to(90.0)
        self.update()

    def set_immersive(self, on: bool) -> None:
        """切换沉浸态（星象仪形态用）。

        沉浸 = 只留星空与必要读数：天线波束、过境列表、"GNSS 未连接"居中
        喊话全部收起，左下状态卡退成三行紧凑卡。退出即原样恢复，不改任何
        数据开关（图层/网格/星表与 IDE 形态共用同一份状态）。
        """
        on = bool(on)
        if on == self._immersive:
            return
        self._immersive = on
        # 搜索框在星象仪里默认收起（顶部要留给 AI 胶囊和天空），但**不是
        # 消失**：按钮条那颗「🔍 找星」和 Ctrl+F 随时能把它唤到画面底部。
        # 藏起来 ≠ 能力不存在——Stellarium 的 SearchDialog 也是按了才出来。
        for attr in ("_search_edit", "_search_popup"):
            wdg = getattr(self, attr, None)
            if wdg is not None:
                try:
                    wdg.setVisible(not on and attr == "_search_edit")
                except RuntimeError:
                    pass
        self._place_search_ui()
        if on:
            try:
                self._search_popup.hide()
            except (AttributeError, RuntimeError):
                pass
        # 收起的浮层不该继续吃鼠标：拾取矩形同步失效，免得点空白处命中
        # 一张看不见的过境表。
        self.update()

    # ---- 搜索框的显隐与几何（两种形态共用同一套搜索链路）----------------
    def _place_search_ui(self) -> None:
        """搜索框位置：IDE 形态贴顶居中；星象仪形态落到底部居中。

        星象仪顶部已经被 AI 胶囊和「今夜 / 时间流速」占了，搜索框再挤上去
        会叠成半行灰字；底部中间是唯一不被信息卡和示例位置标注占用的
        横向通道，和 Stellarium 把搜索框放在可视区下方的做法一致。
        """
        edit = getattr(self, "_search_edit", None)
        if edit is None:
            return
        try:
            if self._immersive:
                w = max(240, min(420, self.width() - 240))
                x = (self.width() - w) // 2
                y = max(56, self.height() - 92)
            else:
                w = min(260, max(120, self.width() - 200))
                x = max(60, (self.width() - w) // 2)
                y = 8
            edit.setGeometry(int(x), int(y), int(w), 26)
        except (RuntimeError, AttributeError):
            pass

    def search_visible(self) -> bool:
        """搜索框当前是否开着（按键路由与测试共用）。"""
        edit = getattr(self, "_search_edit", None)
        try:
            return bool(edit is not None and edit.isVisible())
        except RuntimeError:
            return False

    def reveal_search(self, focus: bool = True) -> bool:
        """唤出搜索框（星象仪「🔍 找星」/ Ctrl+F）；返回是否可用。

        只负责把已有的搜索框抬上来，不新建第二条搜索链——候选、分类图标、
        选中后居中出卡，全部复用 ``_on_search_text`` / ``_on_search_picked``。
        """
        edit = getattr(self, "_search_edit", None)
        if edit is None:
            return False
        try:
            edit.setVisible(True)
            self._place_search_ui()
            edit.raise_()
            if focus:
                edit.setFocus(Qt.ShortcutFocusReason)
                edit.selectAll()
            if not edit.text().strip():
                self._show_target_results()
            self.update()
            return True
        except RuntimeError:
            return False

    def hide_search(self) -> None:
        """收起搜索：星象仪里连输入框一起收；IDE 形态只收结果下拉。"""
        popup = getattr(self, "_search_popup", None)
        try:
            if popup is not None:
                popup.hide()
        except RuntimeError:
            pass
        if self._immersive:
            edit = getattr(self, "_search_edit", None)
            try:
                if edit is not None:
                    edit.hide()
            except RuntimeError:
                pass
        self.update()

    # ========================================================================
    # 时间 / 坐标辅助 (Stellarium observer.tt 儒略日内核)
    # ========================================================================
    def _current_jd(self) -> float:
        """当前儒略日 (UTC)。优先 new_spacetime 时间引擎 (时间穿梭), 否则墙钟。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            eng.tick()
            return _jtime.unix_to_jd(eng.now_unix())
        except Exception as exc:
            _log.debug("时间引擎不可用，儒略日按墙钟: %s", exc)
            return _jtime.unix_to_jd(time.time())

    def _engine_unix(self) -> float:
        """当前模拟 Unix 秒（同 _current_jd 的引擎推进，只取秒数）。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            eng.tick()
            return float(eng.now_unix())
        except Exception as exc:
            _log.debug("时间引擎不可用，模拟秒按墙钟: %s", exc)
            return time.time()

    def _ground_station(self) -> Optional[GroundStation]:
        if self._observer is None:
            return None
        return GroundStation(self._observer["lon"], self._observer["lat"],
                             observer_alt_m(self._observer))

    # ------------------------------------------------------------------ #
    # 搜索 (分类: 空间站 / 人造卫星 / 恒星, 图标区分)
    # ------------------------------------------------------------------ #
    def _show_search_popup(self) -> None:
        """结果下拉贴着输入框弹出；下方放不下就翻到上方。

        星象仪形态搜索框在画面底部，按老代码往下弹会跑到窗口外——
        用户只看见输入框、以为搜坏了。
        """
        popup = getattr(self, "_search_popup", None)
        edit = getattr(self, "_search_edit", None)
        if popup is None or edit is None:
            return
        try:
            popup.setMinimumWidth(edit.width())
            popup.setMaximumWidth(max(edit.width(), 200))
            popup.ensurePolished()
            rows = popup.count()
            row_h = popup.sizeHintForRow(0) if rows else 0
            row_h = row_h if row_h and row_h > 0 else 22
            frame = 2 * popup.frameWidth()
            # 浮层永远不超出视图：窗口矮时先压缩表头，至少保住一行结果。
            max_h = max(frame + row_h, self.height() - 2)
            header_w = max(1, edit.width() - 12)
            header_h = 0
            if not self._target_header.isHidden():
                self._target_header.document().setTextWidth(max(1, edit.width() - 24))
                header_h = int(self._target_header.document().size().height()) + 12
            want_h = min(row_h * min(max(rows, 1), 8) + frame + header_h, max_h)
            header_h = min(header_h, max(0, want_h - frame - row_h))
            if not self._target_header.isHidden():
                self._target_header.setGeometry(6, 6, header_w, header_h)
            popup.setViewportMargins(0, header_h, 0, 0)
            popup.setFixedHeight(want_h)
            below = edit.mapTo(self, edit.rect().bottomLeft())
            above = edit.mapTo(self, edit.rect().topLeft())
            y = below.y()
            if y + want_h > self.height():
                y = max(0, above.y() - want_h)
            y = max(0, min(y, max(0, self.height() - want_h)))
            popup.move(below.x(), y)
            popup.show()
            popup.raise_()
        except RuntimeError:
            pass

    def _target_site_key(self):
        # 包括海拔与预览口径；GNSS 与手动站址路径都在这里校验。
        obs = self._observer or {}
        return tuple(str(obs.get(k)) for k in ("lat", "lon", "alt_m")), self._site_note

    def _check_target_snapshot(self) -> bool:
        """快照最多保留 60 模拟秒；跳时/换址立即失效，选中前再检查。

        与墙钟按倍率推进的差 >2 秒视为跳时（容纳事件派发误差）。
        失效只撤掉旧行，不自动重新推荐；打开入口/F5 才计算下一份。
        """
        snapshot = self._target_snapshot
        if snapshot is None or not self._search_popup.isVisible():
            return False
        jd, site, clock, rate, profile = snapshot
        delta = (self._current_jd() - jd) * 86400.0
        elapsed = time.monotonic() - clock
        if (site == self._target_site_key() and self._time_rate() == rate
                and profile == self._dso_profile
                and abs(delta) < 60.0 and abs(delta - elapsed * rate) < 2.0):
            return True
        self._target_snapshot = None
        self._search_results = []
        self._search_popup.clear()
        tip = self._QListWidgetItem("候选已失效；按 F5 或重新打开找星刷新")
        tip.setFlags(Qt.NoItemFlags)
        self._search_popup.addItem(tip)
        self._target_header.setPlainText(
            "此时目标 · 已失效（时刻、站址或目录 profile 已变化）\n"
            "按 F5 或重新打开找星刷新；下方为旧快照说明，不能选中\n"
            + self._target_header.toPlainText())
        self._show_search_popup()
        return False

    def _show_target_results(self) -> None:
        """按需计算空查询候选，沿用找星的行索引与选中链路。"""
        if not self.isVisible() or not self.search_visible():
            return
        from desktop.sky_target_candidates import build_target_results
        obs = self._observer or {}
        jd = self._current_jd()
        self._target_snapshot = (jd, self._target_site_key(), time.monotonic(),
                                 self._time_rate(), self._dso_profile)
        valid_site = (obs and math.isfinite(obs["lat"]) and math.isfinite(obs["lon"])
                      and -90 <= obs["lat"] <= 90 and -180 <= obs["lon"] <= 180)
        dso_catalog = None
        dso_profile_error = ""
        if self._dso_profile == "full" and valid_site:
            try:
                dso_catalog = self._dso_catalog()
            except (ImportError, OSError, ValueError, TypeError, KeyError,
                    RuntimeError) as exc:
                dso_profile_error = (
                    f"完整 DSO 目录不可用: {type(exc).__name__}: {exc}")
        result = build_target_results(
            jd, obs.get("lat"), obs.get("lon"),
            planet_labels={key: str(style["zh"])
                           for key, style in _PLANET_STYLE.items()},
            dso_catalog=dso_catalog, dso_profile_error=dso_profile_error)
        stamp = format_utc_time(_jtime.jd_to_unix(jd), "%Y-%m-%d %H:%M:%S UTC")
        site = (f"已有站址：纬度 {obs['lat']:.4f}°，经度 {obs['lon']:.4f}°"
                if obs else "未设置观测地点")
        if not valid_site:
            status = "观测地点未设置或无效；请先设置站址"
        elif result.errors:
            status = "部分来源失败" if result.rows else "候选计算失败；请查看来源错误"
        else:
            status = "计算快照" if result.rows else "此时无符合条件的候选"
        self._target_header.setPlainText(
            f"此时目标 · {status}\n{stamp}\n{site}\n"
            + (f"{self._site_note}\n" if self._site_note else "")
            + result.caveat
            + ("\n" + "\n".join(result.errors) if result.errors else ""))
        self._target_header.show()
        self._search_results = result.rows
        self._search_popup.clear()
        for row in result.rows:
            self._search_popup.addItem(self._QListWidgetItem(
                f"{row['label']} · {row['kind_label']}\n{row['sub']}"))
        if result.rows:
            self._search_popup.setCurrentRow(0)
        else:
            tip = self._QListWidgetItem(status)
            tip.setFlags(Qt.NoItemFlags)
            self._search_popup.addItem(tip)
        self._show_search_popup()

    def _on_search_text(self, text: str):
        text = (text or "").strip().lower()
        self._search_results = []
        if not text:
            if self._search_edit.hasFocus():
                self._show_target_results()
            else:
                self._search_popup.hide()
            return
        self._target_header.hide()
        self._target_snapshot = None
        # 1) 卫星: 按名称 + 别名 + NORAD 号匹配
        for name, info in self._sat_catalog.items():
            hay = (name + " " + " ".join(info.get("aliases", [])) + " "
                   + str(info.get("norad") or "")).lower()
            if text in hay:
                zh_kind = _kind_label_zh(info["kind_label"])
                self._search_results.append({
                    "kind": info["kind"], "kind_label": zh_kind,
                    "label": name, "sub": zh_kind,
                    "az": None, "alt": None, "obj_name": name,
                })
        # 2) 恒星: 口语常用名（北极星/北斗七星/天狼星…）先解析成专名，
        #    再搜全天星表 proper 名（83,479 颗里 430 个专名，前缀匹配），
        #    最后叠亮星表的中文星官名（星表没有中文名，读懂层只在亮星表里）。
        #    旧实现只遍历 54 颗 BRIGHT_STARS —— 搜 Sadr / Alcyone 一律 0 结果，
        #    而能力目录写的是「按名称搜索恒星」，属于看得见的能力没接上；
        #    中文口语名（P1-45）同样 0 命中，因为星表里只有西方专名。
        seen_star = set()
        terms = star_search_terms(text)
        alias_names = common_star_alias_targets(text)
        try:
            from mbdsdr_ai.skyengine.star_catalog import get_catalog
            catalog = get_catalog()
            # 别名整组要一颗不漏：Merak/Phecda/Megrez 不在 54 颗亮星表里，
            # 只能从全天星表按专名精确取（北斗七星 = 7 颗，少一颗就是谎报）。
            matches = []
            for nm in alias_names:
                matches.extend(catalog.search_by_name(nm, limit=1)[:1])
            matches.extend(catalog.search_by_name(text, limit=20))
            for cs in matches:
                if cs.name.lower() in seen_star:
                    continue
                seen_star.add(cs.name.lower())
                zh = ""
                c = _stars.star_culture(cs.name)
                if c:
                    zh = c.get("zh", "")
                self._search_results.append({
                    "kind": "star", "kind_label": "恒星",
                    "label": zh if zh else cs.name,
                    "sub": (f"恒星 · {cs.name} · {cs.con}" if zh
                            else f"恒星 · {cs.con}"),
                    "ra": cs.ra_deg, "dec": cs.dec_deg, "vmag": cs.vmag,
                    # 选中卡与定位共用这一条 HYG 结果，不退回旧亮星索引。
                    "name": cs.name, "hyg_id": cs.hyg_id, "hip": cs.hip,
                    "ra_deg": cs.ra_deg, "dec_deg": cs.dec_deg,
                    "bv": cs.bv, "dist_pc": cs.dist_pc,
                    "con": cs.con, "spect": cs.spect,
                })
        except Exception as exc:      # 星表不可用不该让整个搜索失效
            _log.debug("全天星表不可用，只搜亮星表: %s", exc)
            self._camera_notice = (
                f"全天星表不可用（{type(exc).__name__}）：只能搜亮星表")
            self._camera_notice_until = time.time() + 4.0
        for st in _stars.BRIGHT_STARS:
            if st.name.lower() in seen_star:
                continue
            zh = ""
            c = _stars.star_culture(st.name)
            if c:
                zh = c.get("zh", "")
            if (st.name in alias_names
                    or any(t in st.name.lower() for t in terms)
                    or (zh and any(t in zh.lower() for t in terms))):
                self._search_results.append({
                    "kind": "star", "kind_label": "恒星",
                    "label": zh if zh else st.name,
                    "sub": f"恒星 · {st.name}" if zh else "恒星",
                    "ra": st.ra_deg, "dec": st.dec_deg, "vmag": st.vmag,
                    "name": st.name,
                    # 兜底结果也带 hyg_id，选中定位与星图同一自行口径；
                    # 对照表覆盖全部 54 颗亮星（测试复核）。
                    "hyg_id": _stars.BRIGHT_STAR_HYG_IDS.get(st.name),
                })
        # 3) 行星: 西名 + 中文名双匹配 (文化对位层)
        for en, style in _PLANET_STYLE.items():
            zh = str(style["zh"])
            if text in en or text in zh.lower():
                self._search_results.append({
                    "kind": "planet", "kind_label": "行星",
                    "label": f"{zh} {en.capitalize()}", "sub": "行星",
                    "key": en, "zh": zh,
                })
        # 4) 深空: 编号（M/NGC/IC/C）+ 英文名 + 中文名 + 别名。
        #    旧实现只认 M 编号且只做全等匹配，所以 NGC 7000 / 北美洲星云
        #    都搜不到；当前按 profile 在 117 条默认目录与完整 NGC/IC 目录间切换。
        try:
            for e in self._dso_catalog().search(text, limit=12):
                self._search_results.append({
                    "kind": "dso", "kind_label": "深空天体",
                    "label": e.zh_name or e.name,
                    "sub": f"{e.name} · {_kind_label_zh(e.dso_type)}",
                    "key": e.name, "dso_type": e.dso_type,
                    "con": e.constellation,
                })
        except Exception as exc:      # 目录坏掉时明确说，不静默退成「没找到」
            _log.debug("深空目录不可用，仅卫星/恒星/行星可搜: %s", exc)
            self._camera_notice = (
                f"深空目录不可用（{type(exc).__name__}）：仅卫星/恒星/行星可搜")
            self._camera_notice_until = time.time() + 4.0
        # 填充下拉
        self._search_popup.clear()
        for r in self._search_results[:40]:
            icon = {"space_station": "🛰", "satellite": "●",
                    "weather": "◉", "star": "✦", "planet": "◐",
                    "dso": "◎"}.get(r["kind"], "•")
            item = self._QListWidgetItem(f"{icon}  {r['label']}   —   {r['sub']}")
            self._search_popup.addItem(item)
        if self._search_results:
            self._search_popup.setCurrentRow(0)
            # 下拉弹窗跟随搜索框宽度（弹性，不写死像素）
            self._show_search_popup()
        elif text:
            # 没匹配 ≠ 坏了：也把弹窗拉起来，给一条不可选提示，
            # 否则用户只看到搜索框没反应，分不清「没这颗」和「功能挂了」。
            self._search_popup.clear()
            tip = self._QListWidgetItem("无匹配：卫星 / 恒星专名 / 行星 / 深空编号")
            tip.setFlags(Qt.NoItemFlags)
            self._search_popup.addItem(tip)
            self._show_search_popup()

    def _on_search_picked(self, item):
        # 首次激活即收起，后续 Enter/双击释放事件不能重复定位。
        if self._search_popup.isHidden():
            return
        if not self._target_header.isHidden() and not self._check_target_snapshot():
            return
        row = self._search_popup.currentRow()
        current = self._search_popup.currentItem()
        if (row < 0 or row >= len(self._search_results) or current is None
                or not current.flags() & Qt.ItemIsEnabled
                or not current.flags() & Qt.ItemIsSelectable):
            return
        r = self._search_results[row]
        if self.sender() is self._search_popup:
            # 单击即关闭后，原行上的第二击会落到天空；不能再触发天空 goto。
            from PySide6.QtWidgets import QApplication
            rect = self._search_popup.visualItemRect(current)
            rect.moveTopLeft(self._search_popup.viewport().mapTo(self, rect.topLeft()))
            self._search_click_tail = (
                time.monotonic() + QApplication.doubleClickInterval() / 1000.0,
                rect)
        self._search_popup.hide()
        # 卫星 -> 统一选中入口（清 body/发 object_clicked/居中, 不绕过）
        if r["kind"] in ("space_station", "satellite", "weather", "amateur"):
            for obj in self._objects:
                if obj.name == r["obj_name"]:
                    self.on_object_picked(obj)
                    return
        # 恒星 -> 居中 + 选中出卡 (点星即读)
        if r["kind"] == "star" and self._require_station_for_search():
            self.on_body_picked(dict(r, key=r["name"]))
            jd = self._current_jd()
            gs = self._ground_station()
            ra, dec = r["ra"], r["dec"]
            # 搜索定位与星图同一自行口径（J2000 -> jd）；缺 hyg_id/自行表或
            # 查询异常时退回静态 J2000（与含自行最多差 ~0.02°，不宣称）。
            hyg_id = r.get("hyg_id")
            if hyg_id is not None:
                try:
                    from mbdsdr_ai.skyengine import proper_motion
                    table = proper_motion.load_pm_table()
                    if table is not None:
                        pmra, pmdec = proper_motion.pm_for_hyg_ids(
                            np.asarray([int(hyg_id)]), table)
                        ra, dec = proper_motion.propagate_radec_many(
                            float(ra), float(dec), pmra[0], pmdec[0], jd)
                except Exception as exc:
                    _log.debug("自行运动改正不可用，退回 J2000 坐标: %s", exc)
                    ra, dec = r["ra"], r["dec"]
            v = j2000_to_altaz(vec_from_radec(ra, dec), gs, jd)
            from mbdsdr_ai.celestial_geometry import azalt_from_vec
            az, alt = azalt_from_vec(v)
            self.goto_animated(az, alt)
        # 行星 -> 居中 + 选中出信息卡 (Stellarium 搜索行星同款交互)
        if r["kind"] == "planet" and self._require_station_for_search():
            self.on_body_picked({"kind": "planet", "key": r["key"],
                                 "zh": r["zh"]})
            jd = self._current_jd()
            gs = self._ground_station()
            pos = self._planet_positions(jd).get(r["key"])
            if pos is not None:
                from mbdsdr_ai.celestial_geometry import azalt_from_vec
                az, alt = azalt_from_vec(
                    j2000_to_altaz(vec_from_radec(pos.ra_deg, pos.dec_deg),
                                   gs, jd))
                self.goto_animated(az, alt)
        # 梅西耶天体 -> 居中 + 选中出卡 (标记环+角大小)
        if r["kind"] == "dso" and self._require_station_for_search():
            body = {"kind": "dso", "key": r["key"],
                    "dso_type": r.get("dso_type"), "con": r.get("con")}
            e = self._dso_entry(r["key"])
            if e is not None:
                body["ra_deg"], body["dec_deg"] = e.ra_deg, e.dec_deg
            self.on_body_picked(body)
            if e is not None:
                jd = self._current_jd()
                gs = self._ground_station()
                from mbdsdr_ai.celestial_geometry import azalt_from_vec
                az, alt = azalt_from_vec(
                    j2000_to_altaz(vec_from_radec(e.ra_deg, e.dec_deg),
                                   gs, jd))
                self.goto_animated(az, alt)

    # ------------------------------------------------------------------ #
    # 选中信息卡 (Stellarium 规格 10.4)
    # ------------------------------------------------------------------ #
    def _build_selected_info(self, obj: SkyObject) -> None:
        """根据选中卫星构建信息卡字段: NORAD/COSPAR/别名/Dist/RaDec/AzAlt/
        Magnitude(占位)/Visibility(Rise/Set)。无值给占位, 不编造。"""
        info: Dict[str, object] = {
            "title": obj.name, "kind_label": "Satellite",
            "obj_type": obj.obj_type,
            # 受晒状态由后端快照提供；None（无太阳数据/半影）原样保留，
            # 文案映射见 sunlit_state_label()。sunlit_status 为
            # Illumination.status 原文（有则优先，半影不被压成受晒）。
            "sunlit": getattr(obj, "sunlit", None),
            "sunlit_status": getattr(obj, "sunlit_status", None),
            "optical_visible": getattr(obj, "optical_visible", None),
            # 内部字段，不渲染：解释刚进/出影时状态跳变用。
            "boundary_uncertainty_s": getattr(
                obj, "boundary_uncertainty_s", None),
            "norad": None, "cospar": "", "aliases": [],
            # 距离优先读 SkyObject.range_km（sgp4 原值）；description 正则只是
            # 兜底（兼容只喂了文案的外部构造路径），改文案不会让卡片变「—」。
            "dist_km": (obj.range_km
                        if getattr(obj, "range_km", None) is not None
                        else self._parse_distance_km(obj)),
            "az": obj.azimuth_deg, "alt": obj.elevation_deg,
            "ra": None, "dec": None, "mag": None,
            "rise": None, "set": None,
            "downlink_mhz": None, "downlink_mode": "",
            "downlink_note": "",
            "downlink_machine": "",
            "culture": "",
        }
        meta = self._sat_catalog.get(obj.name)
        if meta:
            info["norad"] = meta["norad"]
            info["cospar"] = meta["cospar"]
            info["aliases"] = meta["aliases"]
            info["kind_label"] = meta["kind_label"]
            # TLE 可追溯（B2）：来源 + 历元进信息卡；缺省空串如实缺省
            info["tle_source"] = str(meta.get("tle_source") or "")
            info["tle_epoch"] = str(meta.get("tle_epoch") or "")
        # 链路目录 sat_links：下行频点/体制 + 一句话星性注记（点星即听
        # 的文化层；目录没有的星如实缺省，不编造）。多链路星不写「就是这一条」，
        # 只列候选——卡片上写死第一条，等于替人把链路选了。
        try:
            from mbdsdr_ai import sat_links as _sat_links
            advice = _sat_links.tuning_advice(obj.name)
        except Exception as exc:
            _log.debug("链路目录不可用，信息卡不写下行: %s", exc)
            _sat_links = None
            advice = None
        if advice is not None and advice.get("found"):
            dl = advice["downlink"]
            info["downlink_mhz"] = float(dl["freq_hz"]) / 1e6
            info["downlink_mode"] = dl.get("mode", "")
        if advice is not None and (advice.get("found") or advice.get("ambiguous")):
            entry = advice.get("entry") or {}
            if not info["culture"]:
                info["culture"] = entry.get("culture", "")
            # 机器库数据龄：界面唯一一处状态，失败也只在信息卡说一句
            info["downlink_machine"] = _sat_links.machine_entry_text(entry)
            # 首次用到机器库时补一次后台刷新；离线/已有新鲜缓存则不起线程
            _sat_links.ensure_machine_refresh()
        if advice is not None and advice.get("ambiguous"):
            info["downlink_note"] = " / ".join(
                f"{o.get('mode')} {float(o['freq_hz']) / 1e6:.3f}"
                for o in advice.get("downlink_options") or []
                if isinstance(o.get("freq_hz"), (int, float)))
        # Ra/Dec: 地平 -> 当前赤道 -> J2000
        gs = self._ground_station()
        if gs is not None:
            try:
                jd = self._current_jd()
                from mbdsdr_ai.celestial_geometry import vec_from_azalt, radec_from_vec
                v = vec_from_azalt(obj.azimuth_deg, obj.elevation_deg)
                vj = altaz_to_j2000(v, gs, jd)
                ra, dec = radec_from_vec(vj)
                info["ra"], info["dec"] = ra, dec
            except Exception as exc:
                _log.debug("卫星方位反解赤经赤纬失败，信息卡不写 RA/DEC: %s", exc)
            # Visibility: 未来 24h 升落
            if meta and meta.get("line1"):
                try:
                    from sgp4.api import Satrec
                    sat = Satrec.twoline2rv(meta["line1"], meta["line2"])
                    alt_km = (observer_alt_m(self._observer)) / 1000.0
                    rs = _sats.next_rise_set(sat, self._observer["lat"],
                                             self._observer["lon"], alt_km, jd)
                    info["rise"] = rs["rise_jd"]
                    info["set"] = rs["set_jd"]
                except Exception as exc:
                    _log.debug("卫星升落预测失败，信息卡不写升落: %s", exc)
        self._selected_info = info
        # 选中后刷新「调到该星」按钮可用性（无 TLE/无观测站则置灰）
        self._update_tune_button(obj)

    # ------------------------------------------------------------------ #
    # 「调到该星」：实时多普勒校正调谐（自包含，不依赖 main_window）
    # ------------------------------------------------------------------ #
    def _selected_sat_tle(self) -> Optional[Dict[str, object]]:
        """返回当前选中卫星的 TLE 目录条目（含 line1/line2），否则 None。"""
        info = self._selected_info or {}
        name = info.get("title")
        if not name:
            return None
        meta = self._sat_catalog.get(name)
        if not meta or not meta.get("line1") or not meta.get("line2"):
            return None
        return meta

    def _update_tune_button(self, obj=None):
        """根据选中对象/观测站/TLE 可用性更新按钮与多普勒读数。"""
        meta = self._selected_sat_tle()
        gs_ready = self._observer is not None
        if meta is None or not gs_ready:
            # 选中失效：两个环各自诚实收口（不把「数据没了」伪装成仍在跟）
            if self._camera_lock is not None:
                self._unlock_camera(
                    "摄像机已解锁：观测站未设置或已失效，无法继续跟踪"
                    if not gs_ready else
                    "摄像机已解锁：选中目标轨道数据不可用")
            self._stop_track_ui()  # 选中失效：跟踪同步停，不残留假状态
            self._stop_gimbal_ui()  # 云台跟随随跟踪一起停
            self._tune_sat_name = None
            self._tune_link_hz = None
            self._tune_btn.hide()
            self._track_btn.hide()
            self._receive_btn.hide()
            self._gimbal_btn.hide()
            self._camera_btn.hide()
            self._doppler_label.hide()
            self._tune_refresh_timer.stop()
            return
        name = (self._selected_info or {}).get("title")
        # 换星：若正在跟踪别的星，先停（停跟踪是主窗口环的职责，发信号）。
        # 确定语义：换目标不把调谐偷偷改到新星，必须由用户重新开启；
        # 摄像机锁定则跟随选中（下方重锁），两者互不连带。
        if self._track_btn.isChecked() and name != self._track_target_name:
            prev_target = self._track_target_name or "上一目标"
            self._stop_track_ui()
            self._stop_gimbal_ui()
            self._track_notice = (
                f"调谐跟踪已停止：目标由 {prev_target} 切换到 {name}，"
                f"需重新开启跟踪")
            self._track_notice_until = time.time() + 4.0
        # 换星：摄像机锁跟着选中走（Stellarium 语义：跟踪绑定选中对象）
        if self._camera_lock is not None and name != self._camera_lock:
            if not self.set_camera_lock(name):
                why = self._lock_denied_reason
                self._unlock_camera(
                    f"摄像机已解锁：站址不可信（{why}），拒绝跟踪新目标"
                    if why else "摄像机已解锁：新选中目标轨道数据不可用")
        self._tune_sat_name = name
        self._tune_btn.show()
        self._track_btn.show()
        self._receive_btn.show()
        self._gimbal_btn.show()
        self._camera_btn.show()
        self._camera_btn.setEnabled(True)
        self._gimbal_btn.setEnabled(self._gimbal_available)
        self._doppler_label.show()
        # 换星先清掉上一颗的链路选择：同一次会话里 ISS→QO-100 还带着旧频点，
        # 会在新星候选里匹配不到而静默退回第一条（等于又替人拍板）。
        self._tune_link_hz = None
        # 下行频点解析不了（目录外卫星）→ 置灰，诚实空态不画饼
        tune_res = self._compute_tune()
        tunable = tune_res is not None
        self._tune_btn.setEnabled(tunable)
        self._receive_btn.setEnabled(tunable)
        self._apply_tune_link_menu(tune_res)
        # 跟踪中不随瞬时解析失败抖动禁用（环内多普勒已经接管）
        if not self._track_btn.isChecked():
            self._track_btn.setEnabled(tunable)
        self._refresh_tune_doppler()
        self._tune_refresh_timer.start()
        self._position_tune_overlay()

    def _stop_track_ui(self) -> None:
        """跟踪按钮回到未跟踪态；若在跟踪则发停止信号（供主窗口停环）。"""
        if self._track_btn.isChecked():
            self._track_btn.blockSignals(True)
            self._track_btn.setChecked(False)
            self._track_btn.blockSignals(False)
            self.track_toggled.emit(False, self._track_target_name or "", 0.0)
        if self._receive_btn.isChecked():
            self._receive_btn.blockSignals(True)
            self._receive_btn.setChecked(False)
            self._receive_btn.blockSignals(False)
            self.receive_toggled.emit(False)
        self._track_target_name = None
        self._track_btn.setEnabled(self._compute_tune() is not None)

    def set_tracking_checked(self, on: bool) -> None:
        """主窗口反向同步（过境自动停/启动失败时复位按钮），不发射信号。

        诚实边界：若按钮原本是勾选态、外部却回写 False（无 SDR/启动被拒/
        过境结束），说明「调谐环没在跑」；此时若摄像机仍锁定，必须讲清
        「只有视角在跟，没在调谐」，不能两个环看起来都在跑。
        """
        was_checked = self._track_btn.isChecked()
        self._track_btn.blockSignals(True)
        self._track_btn.setChecked(on)
        self._track_btn.blockSignals(False)
        if on:
            if self._track_target_name is None:
                self._track_target_name = self._tune_sat_name
            self._track_notice = ""
            self._track_notice_until = 0.0
            self._track_btn.setEnabled(True)
            self._track_btn.show()
            self._position_tune_overlay()
        else:
            target = self._track_target_name or self._tune_sat_name
            self._track_target_name = None
            if was_checked and target:
                self._track_notice = (
                    f"调谐跟踪已停止（或未启动）：{target} 当前未在调谐，"
                    + ("摄像机锁定仍保持（仅视角跟随，不会自动换频）"
                       if self._camera_lock else "摄像机也未锁定"))
                self._track_notice_until = time.time() + 4.0
            # 跟踪环停了，云台跟随不能再勾着（避免看起来还在跟）
            self._stop_gimbal_ui()

    def _on_track_toggled(self, checked: bool):
        """跟踪开关：check 时校验目录频点后发信号；uncheck 发停止。"""
        if not checked:
            self.track_toggled.emit(False, self._track_target_name or "", 0.0)
            self._track_target_name = None
            # 云台跟随挂靠跟踪环：跟踪停 → 跟随停（不残留「已在跟」的勾选）
            self._stop_gimbal_ui()
            return
        res = self._compute_tune()
        if res is None:
            # 目录外卫星/无观测站：诚实拒绝，按钮弹回**并置灰**。
            # 只回弹不置灰会留下一个「看着能点、点了必弹」的按钮：
            # 用户读成操作方式不对，而不是数据缺失。置灰把原因钉在按钮上，
            # 并在 HUD 写一句可执行的下一步（TLE 放哪 / 观测站怎么设）。
            self._track_btn.blockSignals(True)
            self._track_btn.setChecked(False)
            self._track_btn.blockSignals(False)
            self._track_btn.setEnabled(False)
            if self._selected_sat_tle() is None:
                why = ("选中目标缺少 TLE（放到 ~/.mbdsdr/tle/ "
                       "或联网获取后再试）")
            else:
                why = ("观测地点未设置，无法计算跟踪频点"
                       "（点浮层「📍 地点」，或 设置 → 天文观测 → 观测地点纬度/经度）")
            self._track_notice = f"无法跟踪：{why}"
            self._track_notice_until = time.time() + 4.0
            self.update()
            return
        name = str(res.get("satellite") or self._tune_sat_name or "")
        self._track_target_name = name
        # 多链路星：把「现在按哪一条」写在 HUD 上，别让人以为目录里只有这一条。
        note = str(res.get("link_note") or "")
        self._track_notice = note
        self._track_notice_until = (time.time() + 6.0) if note else 0.0
        self.track_toggled.emit(True, name, float(res.get("base_freq_hz", 0.0)))

    def _on_receive_toggled(self, checked: bool):
        if not checked:
            self.receive_toggled.emit(False)
            return
        res = self._compute_tune()
        if res is None:
            self._receive_btn.blockSignals(True)
            self._receive_btn.setChecked(False)
            self._receive_btn.blockSignals(False)
            self._receive_btn.setEnabled(False)
            self._track_notice = "无法接收：缺少观测站或真实下行/TLE，请先补齐"
            self._track_notice_until = time.time() + 4.0
            self.update()
            return
        note = str(res.get("link_note") or "")
        if note:
            self._track_notice = note
            self._track_notice_until = time.time() + 6.0
            self.update()
        self.receive_toggled.emit(True)

    def set_receive_checked(self, on: bool) -> None:
        """主窗口反向同步任务状态，不发射请求信号。"""
        self._receive_btn.blockSignals(True)
        self._receive_btn.setChecked(bool(on))
        self._receive_btn.blockSignals(False)

    # ------------------------------------------------------------------ #
    # 「云台跟随」开关：跟随主窗口跟踪环同拍驱动天线
    # ------------------------------------------------------------------ #
    def set_gimbal_available(self, available: bool) -> None:
        """主窗口注入云台后端可用性；不可用置灰 + 诚实 tooltip。"""
        self._gimbal_available = bool(available)
        if not available and self._gimbal_btn.isChecked():
            self._stop_gimbal_ui()
        self._gimbal_btn.setEnabled(bool(available) and
                                    self._track_btn.isVisibleTo(self))
        self._apply_gimbal_tooltip()

    def set_gimbal_accuracy_text(self, text: str) -> None:
        """写入指向精度口径（主窗口报告的唯一投影，不改布局/像素）。"""
        self._gimbal_accuracy_text = str(text or "")
        self._apply_gimbal_tooltip()

    def _apply_gimbal_tooltip(self) -> None:
        if getattr(self, "_gimbal_available", False):
            base = "云台跟随：跟踪时同步驱动天线指向卫星（每 500ms 一拍）"
        else:
            base = ("云台跟随：跟踪时同步驱动天线指向（无可用云台后端："
                    "连接 ai-sdr-mini 或在 AI 对话里配置 rotctld）")
        tip = (f"{base}\n{self._gimbal_accuracy_text}"
               if self._gimbal_accuracy_text else base)
        self._gimbal_btn.setToolTip(tip)

    def _stop_gimbal_ui(self) -> None:
        """云台按钮回到未跟随态；若在跟随则发停止信号。"""
        if self._gimbal_btn.isChecked():
            self._gimbal_btn.blockSignals(True)
            self._gimbal_btn.setChecked(False)
            self._gimbal_btn.blockSignals(False)
            self.gimbal_follow_toggled.emit(False)

    def set_gimbal_follow_checked(self, on: bool) -> None:
        """主窗口反向同步（跟踪停/后端掉线时复位），不发射信号。"""
        self._gimbal_btn.blockSignals(True)
        self._gimbal_btn.setChecked(on)
        self._gimbal_btn.blockSignals(False)

    def _on_gimbal_toggled(self, checked: bool):
        if not checked:
            self.gimbal_follow_toggled.emit(False)
            return
        if not self._gimbal_available:
            # 不可用却收到 check（不应发生）：诚实弹回
            self._gimbal_btn.blockSignals(True)
            self._gimbal_btn.setChecked(False)
            self._gimbal_btn.blockSignals(False)
            return
        self.gimbal_follow_toggled.emit(True)

    def _build_tune_tracker(self, meta: Dict[str, object]):
        """用目录里的 TLE 构建卫星追踪器；缺依赖/失败返回 None。"""
        try:
            from mbdsdr_ai.satellite.tracker import SatelliteTracker
            return SatelliteTracker(
                str(meta.get("name") or (self._selected_info or {}).get("title")
                    or "SAT"),
                str(meta["line1"]), str(meta["line2"]),
                norad=int(meta.get("norad") or 0))
        except Exception as exc:
            _log.debug("选中卫星 TLE 构造失败，按无 TLE 处理: %s", exc)
            return None

    def _compute_tune(self):
        """计算当前选中卫星的实时调谐参数；失败返回 None。"""
        meta = self._selected_sat_tle()
        if meta is None or self._observer is None:
            return None
        tr = self._build_tune_tracker(meta)
        if tr is None:
            return None
        try:
            from mbdsdr_ai.satellite.tracker import (
                GroundStation, tune_command, DOWNLINK_FREQUENCIES)
        except Exception as exc:
            _log.debug("卫星跟踪内核不可用，不能算调谐: %s", exc)
            return None
        gs = GroundStation(float(self._observer["lat"]),
                           float(self._observer["lon"]),
                           float(observer_alt_m(self._observer)) / 1000.0)
        try:
            # 用户在工作台上挑过链路（按频点认）就按那条算；没挑过传 None，
            # tune_command 走「第一条 + note 说明」的默认路径。
            res = tune_command(tr, gs, link_hz=self._tune_link_hz)
        except Exception as exc:
            _log.debug("调谐计算失败，按钮保持不可用: %s", exc)
            return None
        if not res or "error" in res:
            return None
        # 解调模式：按「实际在调的这条链路」给（tune_command 已把 link_mode
        # 带回来，不在这里另查一遍目录——另查会取到第一条，和真正调的频点
        # 可能不是同一条）。目录没有的星回落到频率启发式。
        #
        # 三级判据，越靠前越有依据：
        #   ① 目录**声明**的 `demod`（SSTV 链路写的就是 fm，别按模式名去猜）；
        #   ② 模式名 → 解调（覆盖 sat_links.json 里全部下行模式，含 usb/cw/
        #      bpsk/raw——旧表漏了它们，QO-100 窄带被频率启发式判成 NFM、
        #      CW 星被判成 NFM，是把目录里写清楚的事又猜错一遍）；
        #   ③ 只有目录外/老回执才用频率启发式。
        mode = ""
        link_mode = str(res.get("link_mode") or "").lower()
        link_demod = str(res.get("link_demod") or "").lower()
        if link_demod in _LINK_DEMOD_TO_PANEL:
            mode = _LINK_DEMOD_TO_PANEL[link_demod]
        elif link_mode in _LINK_MODE_TO_PANEL:
            mode = _LINK_MODE_TO_PANEL[link_mode]
        if not mode:
            f_down = res.get("base_freq_hz", 0.0)
            mode = "WFM" if f_down and f_down < 200e6 else "NFM"
        res["mode"] = mode
        return res

    def _refresh_tune_doppler(self):
        """刷新按钮旁的多普勒偏移读数（不实际调谐，只显示）。"""
        if self._tune_sat_name is None:
            return
        res = self._compute_tune()
        if res is None:
            self._doppler_label.setText("多普勒 --")
            return
        dop = res.get("doppler_shift_hz", 0.0)
        self._doppler_label.setText(
            f"多普勒 {format_frequency_hz(dop)}")

    def _on_tune_satellite(self):
        """点击 → 算实时多普勒 → 发 tune_satellite_requested 给主窗口调谐。"""
        res = self._compute_tune()
        if res is None:
            return
        self.tune_satellite_requested.emit({
            "name": res.get("satellite", self._tune_sat_name),
            "tuned_freq_hz": float(res["tuned_freq_hz"]),
            "doppler_shift_hz": float(res.get("doppler_shift_hz", 0.0)),
            "base_freq_hz": float(res.get("base_freq_hz", 0.0)),
            "mode": res.get("mode", "NFM"),
        })

    def _apply_tune_link_menu(self, res: Optional[dict]) -> None:
        """多链路星：把候选做成「调到该星」按钮的菜单，选哪条就调哪条。

        在此之前按钮只会按目录第一条调、再在 HUD 说明「按第一条在调」——
        用户看得到三条候选却没有入口，桌面这一侧仍是替人拍板。这里把选择
        入口补上（与头显工作台的候选 chip 同一件事）。

        单链路/目录外：清掉菜单、文字复原，行为与以前完全一致。
        """
        pairs: List[Tuple[str, float]] = []
        for option in ((res or {}).get("link_options") or []):
            if not isinstance(option, dict):
                continue
            try:
                hz = float(option.get("freq_hz"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(hz) or hz <= 0.0:
                continue
            pairs.append((str(option.get("mode") or ""), hz))
        if len(pairs) < 2:
            self._tune_btn.setMenu(None)
            self._tune_btn.setText("📡 调到该星")
            return
        # 复用同一个菜单：每次重建会让 QMenu 越攒越多（都是本控件的子对象）。
        if self._tune_menu is None:
            self._tune_menu = QMenu(self)
        self._tune_menu.clear()
        menu = self._tune_menu
        picked_label = None
        for mode, hz in pairs:
            label = f"{mode} {hz / 1e6:.4f}" if mode else f"{hz / 1e6:.4f}"
            action = menu.addAction(label)
            action.triggered.connect(
                lambda _checked=False, freq=hz: self._on_tune_link_picked(freq))
            if (self._tune_link_hz is not None
                    and abs(hz - self._tune_link_hz) <= 1000.0):
                picked_label = label
        self._tune_btn.setMenu(menu)
        # 已挑过就写清「现在按哪条」；还没挑就明确这是待选（▾）。
        self._tune_btn.setText(
            "📡 调到该星 ▾" if picked_label is None else f"📡 {picked_label}")

    def _on_tune_link_picked(self, freq_hz: float) -> None:
        """候选菜单里挑了一条：按它调，并把按钮文字改成这条。"""
        self._tune_link_hz = float(freq_hz)
        tracking = self._track_btn.isChecked()
        if tracking:
            # 多普勒环按旧频点算频移：换链路必须让环按新频点重开，否则会
            # 「用 145.8 的多普勒跟 145.825」——两个数字都真实，只是配错了。
            self._track_btn.blockSignals(True)
            self._track_btn.setChecked(False)
            self._track_btn.blockSignals(False)
            self.track_toggled.emit(False, self._track_target_name or "", 0.0)
            self._track_target_name = None
        self._on_tune_satellite()
        self._apply_tune_link_menu(self._compute_tune())
        self._refresh_tune_doppler()
        if tracking:
            self._track_btn.blockSignals(True)
            self._track_btn.setChecked(True)
            self._track_btn.blockSignals(False)
            self._on_track_toggled(True)

    def sky_action_context(self, action: str) -> Optional[Dict[str, object]]:
        """为一次天空动作收集真实目标上下文（按钮 → agent 能力协商）。

        数据来自实时轨道/链路计算；拿不到的字段如实留空，不编造。
        """
        info = self._selected_info or {}
        name = str(info.get("title") or self._tune_sat_name or "")
        if not name:
            return None
        res = self._compute_tune()
        meta = self._selected_sat_tle() or {}
        try:
            from mbdsdr_ai.sky_negotiation import jd_to_utc_iso
        except Exception as exc:
            _log.debug("时间格式化助手不可用，上下文里 UTC 留空: %s", exc)
            jd_to_utc_iso = lambda _jd: ""  # noqa: E731
        ctx: Dict[str, object] = {
            "action": str(action),
            "satellite_name": name,
            "norad_id": meta.get("norad") or info.get("norad"),
        }
        if res:
            ctx.update({
                "azimuth_deg": res.get("azimuth_deg"),
                "elevation_deg": res.get("elevation_deg"),
                "nominal_freq_hz": res.get("base_freq_hz"),
                "tuned_freq_hz": res.get("tuned_freq_hz"),
                "doppler_hz": res.get("doppler_shift_hz"),
                "mode": res.get("mode", ""),
            })
        else:
            ctx.update({
                "azimuth_deg": info.get("az"),
                "elevation_deg": info.get("alt"),
            })
            if info.get("downlink_mhz") is not None:
                try:
                    ctx["nominal_freq_hz"] = float(info["downlink_mhz"]) * 1e6
                except (TypeError, ValueError):
                    pass
            ctx["mode"] = str(info.get("downlink_mode") or "")
        rise = jd_to_utc_iso(info.get("rise"))
        set_ = jd_to_utc_iso(info.get("set"))
        if rise:
            ctx["pass_rise_utc"] = rise
        if set_:
            ctx["pass_set_utc"] = set_
        if info.get("tle_epoch"):
            ctx["tle_epoch"] = str(info["tle_epoch"])
        obs = self._observer or {}
        try:
            if obs.get("lat") is not None and obs.get("lon") is not None:
                ctx["observer"] = (f"{float(obs['lat']):.4f},"
                                   f"{float(obs['lon']):.4f}")
        except (TypeError, ValueError):
            pass
        if action == "receive":
            # 多下行星（ISS 等）必须让模型看到全部可选链路，再显式选 link_mode；
            # 只给当前第一条会把 SSTV/分组等链路静默藏掉。
            try:
                from mbdsdr_ai.sat_links import find_tuning_options
                found = find_tuning_options(name)
            except Exception as exc:
                _log.debug("链路候选读取失败，上下文不写 link_choices: %s", exc)
                found = None
            ctx["link_choices"] = [
                {
                    "mode": str(link.get("mode") or ""),
                    "profile": str(link.get("profile") or ""),
                    "freq_hz": link.get("freq_hz"),
                    "demod": link.get("demod"),
                }
                for link in ((found or {}).get("downlinks") or [])
            ]
        return ctx

    def _position_tune_overlay(self):
        """把调谐/跟踪/云台/摄像机按钮+多普勒标签放到左下角。"""
        try:
            bw = max(self._tune_btn.sizeHint().width(), 110)
            tw = max(self._track_btn.sizeHint().width(), 70) \
                if self._track_btn.isVisibleTo(self) else 0
            rw = max(self._receive_btn.sizeHint().width(), 64) \
                if self._receive_btn.isVisibleTo(self) else 0
            gw = max(self._gimbal_btn.sizeHint().width(), 64) \
                if self._gimbal_btn.isVisibleTo(self) else 0
            cw = max(self._camera_btn.sizeHint().width(), 84) \
                if self._camera_btn.isVisibleTo(self) else 0
            dw = self._doppler_label.sizeHint().width()
            h = 26
            x = 12
            y = self.height() - h - 12
            self._tune_btn.setGeometry(x, y, bw, h)
            tx = x + bw + 6
            self._track_btn.setGeometry(tx, y, tw, h)
            rx = tx + tw + 6
            self._receive_btn.setGeometry(rx, y, rw, h)
            gx = rx + rw + 6
            self._gimbal_btn.setGeometry(gx, y, gw, h)
            cx = gx + gw + 6
            self._camera_btn.setGeometry(cx, y, cw, h)
            self._doppler_label.setGeometry(cx + cw + 6, y, max(dw, 90), h)
        except Exception as exc:
            _log.debug("底部按钮栏几何计算失败，保持默认布局: %s", exc)

    # ========================================================================
    # 坐标转换：统一委托给 sky_interaction.sky_to_screen / screen_to_sky
    # ========================================================================

    def _widget_size_tuple(self) -> Tuple[int, int]:
        return int(self.width()), int(self.height())

    # ------------------------------------------------------------------ 全天模式
    @property
    def all_sky_active(self) -> bool:
        return self._all_sky_active

    @property
    def projection_name(self) -> str:
        """当前生效的投影名（专业/全天各存一份，取正在用的那份）。"""
        return (self._all_sky_projection_name if self._all_sky_active
                else self._pro_projection_name)

    def set_projection(self, name: str, all_sky: Optional[bool] = None) -> bool:
        """切换投影；两种模式各自记忆，互不覆盖。

        - ``all_sky=None`` → 改当前生效的那一模式；
        - 未知名字抛 ``ValueError``（与 ``set_layer`` 同一口径：宁可当场炸，
          也不留一个"点了没变"的假开关）；
        - FOV 上限跟随投影的 ``fov_max``（透视 120°、球极 160°、正射 180°、
          等距方位 180°），并当场夹住当前 FOV，避免切完还在一个该投影
          表示不了的角度上。
        """
        inst = make_projection(name)          # 未知名字在这里抛 ValueError
        target_all = self._all_sky_active if all_sky is None else bool(all_sky)
        info = PROJECTION_INFO.get(inst.name, {})
        fov_max = float(info.get("fov_max") or 180.0)
        # 等距方位名义 360°，但绘制层只承诺到 180°（其余是不可见半球背面），
        # 这里按承诺值夹，不宣称画面里能看见背后。
        fov_max = min(fov_max, 180.0)

        if target_all:
            self._all_sky_projection = inst
            self._all_sky_projection_name = inst.name
            if self._all_sky_active:
                self.projection = inst
                self.view_state.max_fov = min(self.ALL_SKY_FOV_DEG, fov_max)
        else:
            self.projection = inst
            self._pro_projection_name = inst.name
            if not self._all_sky_active:
                self.view_state.max_fov = fov_max
        try:
            self.view_state._clamp()
        except AttributeError:
            pass
        self._proj = self.projection
        self._cancel_goto_anim()
        self.update()
        return True

    def set_all_sky_mode(self, enabled: bool) -> None:
        """切换全天模式（立体投影，FOV 上限 160°）。

        入口：视图内按 A 切换、Esc 退出（分层退出：先退全天，再交给上层）。
        专业模式的 ViewState/投影整体备份，退出时原样恢复——两套状态互不
        污染。主视场仍是透视 120°，本方法不改任何全局常量。
        """
        enabled = bool(enabled)
        if enabled == self._all_sky_active:
            return
        if enabled:
            self._pro_state_backup = self.view_state.copy()
            self._pro_projection_backup = self.projection
            st = self._all_sky_state
            cur = self.view_state
            st.center_az = cur.center_az
            st.center_alt = cur.center_alt
            st.fov_deg = self.ALL_SKY_FOV_DEG
            st._clamp()
            self.view_state = st
            self.projection = self._all_sky_projection
        else:
            if self._pro_state_backup is None:
                self._all_sky_active = False
                return
            self.view_state = self._pro_state_backup
            self.projection = self._pro_projection_backup
            self._pro_state_backup = None
            self._pro_projection_backup = None
        self._all_sky_active = enabled
        self._proj = self.projection
        self._cancel_goto_anim()
        self._status_card_scroll = 0.0
        self.update()
        self.all_sky_mode_changed.emit(enabled)

    def keyPressEvent(self, event):  # noqa: N802 (Qt 命名)
        if (event.key() == Qt.Key_Escape and self._immersive
                and self.search_visible()):
            # Esc 先收搜索（最上面一层），再按一次才退出形态。
            self.hide_search()
            event.accept()
            return
        if event.key() == Qt.Key_Escape and self._all_sky_active:
            self.set_all_sky_mode(False)
            event.accept()
            return
        if event.key() == Qt.Key_A:
            self.set_all_sky_mode(not self._all_sky_active)
            event.accept()
            return
        if event.key() == Qt.Key_C:
            self.set_chinese_layer(not self.chinese_layer_visible())
            event.accept()
            return
        super().keyPressEvent(event)

    def _sky_center(self) -> Tuple[float, float]:
        return self.width() / 2.0, self.height() / 2.0

    def _sky_disk_radius(self) -> float:
        return min(self.width(), self.height()) / 2.0

    def _sky_to_screen(self, azimuth_deg: float, elevation_deg: float) -> QPointF:
        """(az, alt) -> 屏幕像素。委托 sky_interaction.sky_to_screen。

        投影失败（相机背后的天区，``sky_to_screen`` 返回 NaN）时兜到屏幕
        中心。**这份兜底只给「一定要有个像素点」的绘制路径用**；任何带
        「在不在屏上」判定的覆盖层（罗盘/标签/标记）必须用
        ``_sky_to_screen_finite``，否则背向天区会被搬到正中，``_on_screen``
        又只能判出「在屏上」，结果是全叠在画面中心（2026-11-11 真机实证）。
        """
        px, py = sky_to_screen(azimuth_deg, elevation_deg,
                               self.view_state, self.projection,
                               self._widget_size_tuple())
        if not (math.isfinite(px) and math.isfinite(py)):
            cx, cy = self._sky_center()
            return QPointF(cx, cy)
        return QPointF(px, py)

    def _sky_to_screen_many(self, az_deg, alt_deg) \
            -> Tuple[np.ndarray, np.ndarray]:
        """批量正投影：直接委托 sky_interaction.sky_to_screen_many。

        与单点 `_sky_to_screen` 共用 `_to_screen_arrays` 唯一换算核；投影
        换成球极（全天模式）时同样生效，不再有第二套透视公式。
        """
        return sky_to_screen_many(az_deg, alt_deg, self.view_state,
                                  self.projection, self._widget_size_tuple())

    def _screen_points_many(self, az_deg, alt_deg) -> List[QPointF]:
        """批量投影成 QPointF 列表（网格/地景逐点循环的批量替代）。

        与 `_sky_to_screen` 同一条换算核；非有限点保留 NaN，`_on_screen`
        对 NaN 恒 False，调用方按段跳过。
        """
        xs, ys = self._sky_to_screen_many(az_deg, alt_deg)
        return [QPointF(float(x), float(y)) for x, y in zip(xs, ys)]

    # ---- 指向绑定：让外部解算结果直接驱动视图（PRD v2 F7）----------------
    #
    # 为什么要这一层：星官连线图层早就有了（`_draw_constellations`），但它的
    # 视图中心一直由鼠标 pan/zoom 决定——那是"看天"，不是"这把线该画在望远镜
    # 真实指向的哪里"。把解算出的光轴/A FOV 绑到 view_state 上，既有图层不用改
    # 一行代码就落到正确位置。
    #
    # 边界：只接受已经过校验的有限值；拒绝时返回 False 并保持原状，绝不"尽力
    # 凑一个"——指向错了，线就会整体偏移，那比不画更糟。

    POINTING_DRIFT_TOLERANCE_DEG = 0.5
    """视图与绑定值的偏差超过它就视为"用户已接管"（手动拖过/缩过）。"""

    CONFIDENT_FOV_FRACTION = 0.10
    """光轴误差 ≤ 视场×这个比例 → 线按实线画（"你看到的形状是对的"）。"""

    COARSE_FOV_FRACTION = 0.33
    """误差 ≤ 视场×这个比例 → 线画虚线（"方向大致对，形状别当真"）；
    再大就一条线都不画。

    门槛用**视场比例**而不是绝对角度：2.3° 目镜要求 0.23°，60° 广角允许 6°，
    同一个绝对阈值在两种视场下一个太松一个太紧。用比例就不需要按倍率重新标定。

    这两个数字是**起点**，不是实测结论——PRD v2 §14.2 要求门槛由真实目镜画面
    实测后写进常量登记；在那之前它们只用来把"准/不准"三档分开，不参与任何
    精度宣称。
    """

    def _constellation_confidence(self) -> Tuple[str, Optional[float]]:
        """星官连线当前该用什么置信度形态。

        返回 ``(档位, 误差/视场比)``，档位含义：

        ``ideal``      虚拟天空（没绑定真实指向）——星表算出来的，本身精确，实线
        ``confident``  已绑定且误差小——实线
        ``coarse``     已绑定但误差较大——虚线
        ``unknown``    已绑定但**没自报误差**——虚线（不敢说准）
        ``none``       误差超限——一条都不画

        "没自报误差就画虚线"是刻意的：一旦进入"指向识别"语义，
        "不知道准不准"和"准"必须长得不一样。画成实线等于替解算器担保。
        """
        binding = self.pointing_binding
        if binding is None:
            return ("ideal", None)
        if not binding.get("still_bound"):
            # 用户拖过/缩过 = 已接管，回到"看天"语义，星表几何仍然精确。
            return ("ideal", None)

        uncertainty = binding.get("uncertainty_deg")
        if uncertainty is None:
            return ("unknown", None)
        try:
            unc = float(uncertainty)
        except (TypeError, ValueError):
            return ("unknown", None)
        if not math.isfinite(unc) or unc < 0.0:
            return ("unknown", None)

        fov = binding.get("view_fov_deg") or binding.get("fov_deg") or 0.0
        try:
            fov = float(fov)
        except (TypeError, ValueError):
            return ("unknown", None)
        if fov <= 0.0:
            return ("unknown", None)

        ratio = unc / fov
        if ratio <= float(self.CONFIDENT_FOV_FRACTION):
            return ("confident", ratio)
        if ratio <= float(self.COARSE_FOV_FRACTION):
            return ("coarse", ratio)
        return ("none", ratio)


    def bind_pointing(self, azimuth_deg: float, elevation_deg: float,
                      fov_deg: float, *, roll_deg: Optional[float] = None,
                      source: str = "",
                      uncertainty_deg: Optional[float] = None,
                      now_unix: Optional[float] = None) -> bool:
        """把视图指向绑定到外部解算结果（望远镜/相机求出的真实光轴）。

        Args:
            azimuth_deg / elevation_deg: 光轴地平坐标（度）。
            fov_deg: 视场直径（度）；允许小于视图默认下限之外的任何合法值。
            roll_deg: 画面旋转（度）；None = 不动当前旋转。
            source: 自由标签（"solve:field" / "hint:imu" / …），只记录不解释。
            uncertainty_deg: 自报不确定度，用于上层决定线的置信度形态。
            now_unix: 绑定时刻（测试可注入）。

        Returns:
            是否绑定成功。任一输入非有限/越界 → False，视图保持原状。
        """
        try:
            az = float(azimuth_deg) % 360.0
            alt = float(elevation_deg)
            fov = float(fov_deg)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(az) and math.isfinite(alt) and math.isfinite(fov)):
            return False
        if not (-90.0 <= alt <= 90.0):
            return False
        if not (0.0 < fov <= float(self.view_state.max_fov)):
            return False

        prev = getattr(self, "_pointing_binding", None)
        if not prev or not prev.get("active"):
            self._pointing_restore = (
                float(self.view_state.center_az),
                float(self.view_state.center_alt),
                float(self.view_state.fov_deg),
                float(getattr(self, "_rotation", 0.0) or 0.0),
            )

        self.view_state.look_at(az, alt)
        self.view_state.zoom_to(max(float(self.view_state.min_fov), fov))
        if roll_deg is not None:
            try:
                roll = float(roll_deg)
            except (TypeError, ValueError):
                roll = None
            if roll is not None and math.isfinite(roll):
                self._rotation = roll
                self.view_state.rotation = roll

        self._pointing_binding = {
            "active": True,
            "az_deg": az,
            "alt_deg": alt,
            "fov_deg": float(self.view_state.fov_deg),
            "requested_fov_deg": fov,
            "roll_deg": None if roll_deg is None else float(roll_deg),
            "source": str(source or ""),
            "uncertainty_deg": (None if uncertainty_deg is None
                                else float(uncertainty_deg)),
            "bound_at_unix": time.time() if now_unix is None else float(now_unix),
        }
        self.update()
        return True

    def clear_pointing_binding(self, *, restore: bool = True) -> None:
        """解除绑定。``restore=True`` 时回到绑定前的视角（用户手动接管后不该被拽走）。"""
        prev = getattr(self, "_pointing_binding", None)
        if prev:
            prev["active"] = False
        if restore:
            saved = getattr(self, "_pointing_restore", None)
            if saved:
                az, alt, fov, rot = saved
                try:
                    self.view_state.look_at(az, alt)
                    self.view_state.zoom_to(fov)
                    self._rotation = rot
                    self.view_state.rotation = rot
                except (TypeError, ValueError):  # pragma: no cover - 恢复失败不阻断
                    pass
        self._pointing_restore = None
        self.update()

    @property
    def pointing_binding(self) -> Optional[Dict[str, object]]:
        """当前绑定快照，含"用户是否已接管"的实时判定。

        偏差判定不靠 pan/zoom 里挂钩子（那会侵入交互代码），而是每次读的时候
        比一次：视图当前 az/alt/fov 与绑定值差超过容差 → ``still_bound=False``。
        这样"用户拖了一下就自动算接管"，不需要额外的状态机。
        """
        info = getattr(self, "_pointing_binding", None)
        if not info or not info.get("active"):
            return None
        out = dict(info)
        az_now = float(self.view_state.center_az)
        alt_now = float(self.view_state.center_alt)
        d_az = abs((az_now - float(info["az_deg"]) + 180.0) % 360.0 - 180.0)
        d_alt = abs(alt_now - float(info["alt_deg"]))
        d_fov = abs(float(self.view_state.fov_deg) - float(info["fov_deg"]))
        drift = max(d_az, d_alt, d_fov)
        out["view_az_deg"] = az_now
        out["view_alt_deg"] = alt_now
        out["view_fov_deg"] = float(self.view_state.fov_deg)
        out["drift_deg"] = drift
        out["still_bound"] = drift <= float(self.POINTING_DRIFT_TOLERANCE_DEG)
        return out

    # ---- AR 指向模式与 HUD（Task 55）--------------------------------------
    #
    # 默认关闭：开关为 False 时 paintEvent 不调用任何 HUD 绘制，update_sky_pose
    # 也直接返回 False，既有 look_at/pan/zoom/pick 路径不受影响。

    @property
    def sky_pointing_mode(self) -> bool:
        """指向模式是否开启（默认 False）。"""
        return bool(getattr(self, "_sky_pointing_mode", False))

    @property
    def sky_manual_override(self) -> bool:
        """是否已由用户手动接管（L4）。"""
        return bool(getattr(self, "_sky_manual_override", False))

    @property
    def sky_hud(self) -> Optional[Dict[str, object]]:
        """最近一帧的 HUD 绘制指令；模式关闭或尚未更新时为 None。"""
        return getattr(self, "_sky_hud", None)

    @property
    def sky_calibration_error(self) -> str:
        """最近一次校准应用/加载失败的原因；成功或未加载时为空串。"""
        return str(getattr(self, "_sky_calibration_error", "")
                   or getattr(self, "_sky_calibration_load_error", ""))

    @property
    def sky_calibration_note(self) -> str:
        """HUD 上的校准展示文案：「已校准（YYYY-MM-DD）」或空串。

        只含日期，不含 boresight/roll 等偏置数值；未加载档案时为空串。
        """
        return str(getattr(self, "_sky_calibration_note", ""))

    def load_sky_calibration(self, path: Optional[str] = None) -> bool:
        """显式加载校准档案（schema v1），成功返回 True。

        构造 RFSkyView 时**不读盘**——加载必须由调用方显式触发，避免每个
        视图实例都碰文件系统。``path=None`` 时沿用
        :func:`default_sky_calibration_path` 的约定（与 desktop_settings.json
        同目录的 ``sky_calibration.json``，可用 ``MBDSDR_SKY_CALIBRATION_PATH``
        或 ``MBDSDR_SETTINGS_DIR`` 重定向）。

        成功后档案用于 ``update_sky_pose`` 的缺省校准（显式传参优先），
        展示文案只写「已校准（日期）」，绝不显示偏置数值。失败（未找到/
        损坏/字段非法）返回 False，``reason`` 记进 ``sky_calibration_error``，
        不抛异常、不覆盖原文件、不自动修复；后续位姿按未校准处理。
        """
        target = (path if path is not None
                  else default_sky_calibration_path())
        result = sky_load_calibration_profile(target)
        # 显式给了自定义路径 → 记录显式优先，指向模式开关不再读默认档案。
        self._sky_calibration_explicit = path is not None
        loaded = self._adopt_sky_calibration_result(result)
        self._refresh_sky_hud()
        self.update()
        return loaded

    def _adopt_sky_calibration_result(self, result: dict) -> bool:
        """把一次 load_profile 结果写进视图状态，返回是否加载成功。

        只做纯状态落地，不碰文件系统、不抛异常；「未找到档案算不算错误」
        由调用方先判定。
        """
        profile = result.get("profile") if result.get("ok") else None
        if isinstance(profile, dict):
            self._sky_calibration_profile = dict(profile)
            self._sky_calibration_note = calibration_note(profile)
            self._sky_calibration_error = ""
            self._sky_calibration_load_error = ""
            return True
        self._sky_calibration_profile = None
        self._sky_calibration_note = ""
        self._sky_calibration_error = ""
        self._sky_calibration_load_error = str(
            result.get("reason") or "校准档案加载失败")
        return False

    def _autoload_default_sky_calibration(self) -> None:
        """指向模式开启时按默认路径读一次档案（每段开启只读一次）。

        默认档案不存在是正常状态（未校准），不记错误；损坏/字段非法才把
        中文原因记进 ``sky_calibration_error``，位姿仍按未校准处理。
        显式加载过自定义档案时直接跳过——显式优先，不被默认路径覆盖。
        """
        if getattr(self, "_sky_calibration_explicit", False):
            return
        result = sky_load_calibration_profile(default_sky_calibration_path())
        if not result.get("ok") and result.get("error") == "not_found":
            # 「没有档案」= 未校准，不是故障：清掉旧错误但保留空文案。
            self._sky_calibration_profile = None
            self._sky_calibration_note = ""
            self._sky_calibration_error = ""
            self._sky_calibration_load_error = ""
            return
        self._adopt_sky_calibration_result(result)

    def set_sky_pointing_mode(self, enabled: bool) -> None:
        """开关指向模式（默认关闭）。

        关闭时只清空 HUD 状态并重绘，不恢复/不改动当前视角——用户关掉
        指向模式后仍是刚才看到的天空。开启时先按「还没有位姿」生成一帧
        诚实空态（准星 +「还没对准」），不画任何假目标。

        开启这一刻会按默认路径读一次校准档案（每段开启只读一次，绝不在
        每帧读盘）；未显式加载过自定义档案时才读，显式优先。
        """
        enabled = bool(enabled)
        if enabled == self._sky_pointing_mode:
            return
        self._sky_pointing_mode = enabled
        if not enabled:
            self._sky_pose = None
            self._sky_targets = []
            self._sky_level = "L0"
            self._sky_pose_level = "L0"
            self._sky_manual_override = False
            self._sky_hud = None
            self._sky_hud_error = ""
            self._sky_calibration_error = ""
            self._sky_identify_cache = None
            self._sky_identify_error = ""
        else:
            self._autoload_default_sky_calibration()
            self._refresh_sky_hud()
        self.update()

    def set_situation_sound_enabled(self, enabled: bool) -> None:
        """情境音效静音开关（FR-11）：默认开启、低音量。"""
        self._situation_sound.set_enabled(bool(enabled))

    def situation_sound_enabled(self) -> bool:
        return self._situation_sound.enabled

    def set_situation_sound_volume(self, volume: float) -> None:
        self._situation_sound.set_volume(volume)

    def _maybe_play_identify_sound(self, targets) -> None:
        """认出目标时按类别播短音；同一目标 3 秒内只响一次。

        未知类别（卫星等）由 ``SituationSound.play`` 静默返回 False，不硬凑音。
        """
        if not targets:
            return
        top = targets[0]
        if not isinstance(top, dict):
            return
        kind = str(top.get("kind") or "")
        name = str(top.get("name") or top.get("key") or top.get("zh") or "")
        key = (kind, name)
        now = time.monotonic()
        if key == self._last_sound_key and now - self._last_sound_ts < 3.0:
            return
        if self._situation_sound.play(kind):
            self._last_sound_key = key
            self._last_sound_ts = now

    def set_manual_override(self, enabled: bool) -> None:
        """手动接管开关（L4）：开启后位姿更新不再覆盖当前视角。

        用户微调（滚轮/拖拽/FOV 按钮/双击 goto/触屏手势）会自动进入 L4；
        也可由外部显式调用。关闭后回到位姿链路最近一次自报的级别。
        """
        enabled = bool(enabled)
        if enabled == self._sky_manual_override:
            return
        self._sky_manual_override = enabled
        self._sky_level = "L4" if enabled else self._sky_pose_level
        self._refresh_sky_hud()
        self.update()

    def _note_sky_manual_adjust(self) -> None:
        """用户动了视角 → 进入 L4；指向模式关闭时是完全的空操作。"""
        if self._sky_pointing_mode and not self._sky_manual_override:
            self.set_manual_override(True)

    def update_sky_pose(self, pose: dict,
                        targets: Optional[List[object]] = None,
                        level: str = "L1",
                        calibration: Optional[dict] = None) -> bool:
        """喂入一帧位姿/目标；模式关闭时不做任何事并返回 False。

        Args:
            pose: ``sky_pointing.fuse_poses`` 的输出（或至少含
                ``az_deg``/``alt_deg`` 的 dict）。
            targets: 识别目标序列；``None`` = 保留上一帧目标。
            level: 链路自报级别 L0–L4（默认 L1）。
            calibration: 可选校准档案（``sky_calibration`` schema v1）。
                传入时先用 ``sky_pointing.apply_calibration`` 叠加偏置，
                再按校准后的视场套用视图；档案损坏/字段非法则退回未校准
                的原行为，原因记在 ``sky_calibration_error``——不静默
                采用半套偏置。为 ``None`` 时改用 ``load_sky_calibration``
                已加载的档案（显式传参优先）；都没有则逐字保持未校准行为。

        Returns:
            本帧是否真的驱动了视图。手动接管（L4）或位姿不可用时返回
            False，但 HUD 仍会更新（分别是「手动」/「还没对准」）。
        """
        if not self._sky_pointing_mode:
            return False
        effective: object = pose
        # 显式传参优先；未传时用已加载档案（未加载时行为与旧版逐字一致）。
        calibration_used = (calibration if calibration is not None
                            else self._sky_calibration_profile)
        if calibration_used is not None:
            calibrated = (sky_apply_calibration(pose, calibration_used)
                          if isinstance(pose, dict)
                          else {"valid": False, "error": "bad_pose",
                                "reason": "位姿不是 dict"})
            if calibrated.get("valid"):
                effective = calibrated
                self._sky_calibration_error = ""
            else:
                # 只有「档案本身有问题」才记成校准错误；位姿不可用交给
                # HUD 的「还没对准」，不把责任推给校准档案。
                self._sky_calibration_error = (
                    str(calibrated.get("reason") or "校准失败")
                    if calibrated.get("error") == "bad_calibration" else "")
        else:
            self._sky_calibration_error = ""
        self._sky_pose = (dict(effective) if isinstance(effective, dict)
                          else effective)
        if targets is not None:
            try:
                self._sky_targets = list(targets)
            except TypeError:
                self._sky_targets = []
        self._sky_pose_level = str(level)
        applied = False
        if self._sky_manual_override:
            self._sky_level = "L4"
        else:
            self._sky_level = self._sky_pose_level
            applied = self._apply_sky_pose(effective)
        # 没外部喂 targets 时，按准星自动识别（含手动接管 L4）；显式传
        # targets 的路径行为完全不变，不被自动识别覆盖。
        if targets is None:
            self._sky_targets = self._identify_at_crosshair()
        self._refresh_sky_hud()
        self.update()
        return applied

    def _apply_sky_pose(self, pose: object) -> bool:
        """把位姿套到 view_state；非法/缺视场时保持原状（不猜）。"""
        if not isinstance(pose, dict):
            return False
        if pose.get("valid") is False:
            return False
        candidate = dict(pose)
        if "valid" not in candidate:
            # 也接受只含 az/alt 的简单位姿；但只有数值合法才算「有效」，
            # 缺字段/NaN/越界一律当没有位姿。
            try:
                az = float(candidate.get("az_deg"))
                alt = float(candidate.get("alt_deg"))
            except (TypeError, ValueError):
                return False
            if not (math.isfinite(az) and math.isfinite(alt)
                    and -90.0 <= alt <= 90.0):
                return False
            candidate["valid"] = True
        # 位姿没给视场就沿用当前视图 FOV——不凭空发明一个「标准视场」。
        fov = candidate.get("fov_deg")
        if fov is None:
            fov = self.view_state.fov_deg
        # 校准档案给的视场就是本帧的目标视场；把它同时作为 min_fov，
        # 2.3° 这类窄视场才不会被桌面默认的 30° 下限夹掉。
        min_fov = fov if candidate.get("calibration_applied") else None
        try:
            params = sky_view_params(
                candidate, fov_deg=fov,
                min_fov=min_fov if min_fov is not None
                else self.view_state.min_fov)
        except (TypeError, ValueError):
            return False
        if not params.get("valid"):
            return False
        self.view_state.look_at(params["center_az"], params["center_alt"])
        self.view_state.zoom_to(params["fov_deg"])
        if pose.get("roll_deg") is not None:
            roll = float(params["rotation_deg"])
            self._rotation = roll
            self.view_state.rotation = roll
        return True

    def _identify_at_crosshair(self) -> List[dict]:
        """按当前视图中心（准星）识别恒星与行星/月球。

        没有站址或拿不到时间时返回空列表——不猜站址/时刻；识别异常也
        返回空列表，原因记在 ``_sky_identify_error``，绝不抛给调用方。
        识别键按（整秒, 站址, 0.2° 方位, 0.2° 俯仰, 0.1° 视场）量化：静止画面
        连续重绘直接复用上一帧结果，不每帧重算星表；缓存只留最近一帧。
        """
        observer = self._observer
        if not observer:
            # 无站址不是错误，但也不能沿用上一站址的缓存。
            self._sky_identify_cache = None
            self._sky_identify_error = ""
            return []
        try:
            jd = float(self._current_jd())
            lat = float(observer["lat"])
            lon = float(observer["lon"])
            az = float(self.view_state.center_az)
            alt = float(self.view_state.center_alt)
            fov = float(self.view_state.fov_deg)
            key = (int(round(jd * 86400.0)),
                   round(lat, 4), round(lon, 4),
                   int(round(az / 0.2)),
                   int(round(alt / 0.2)),
                   int(round(fov / 0.1)))
            cache = self._sky_identify_cache
            if isinstance(cache, dict) and cache.get("key") == key:
                targets = cache.get("targets")
                if isinstance(targets, list):
                    self._maybe_play_identify_sound(targets)
                    return list(targets)
                return []

            from mbdsdr_ai import sky_satellites
            from mbdsdr_ai.sky_bodies import identify_bodies
            from mbdsdr_ai.sky_pointing import identify_direction
            from mbdsdr_ai.sky_targets import merge_targets

            self._sky_identify_error = ""
            stars = identify_direction(az, alt, fov, jd, lat, lon, limit=4)
            bodies = identify_bodies(az, alt, fov, jd, lat, lon, limit=4)
            # 卫星识别独立成段：TLE 缺失/位置计算失败只丢掉卫星这一路，
            # 绝不拖垮已经算出的恒星/行星。时刻必须用引擎模拟秒
            # （_engine_unix），与恒星/行星的 JD 同源；站址高度是米，
            # 单位换算交给 identify_satellites 内部完成。
            satellites: List[dict] = []
            try:
                sat_report = sky_satellites.identify_satellites(
                    az, alt, fov, self._engine_unix(), lat, lon, limit=3,
                    observer_alt_m=observer.get("alt_m") or 0.0)
                satellites = list(sat_report.get("satellites") or [])
            except Exception as sat_exc:  # noqa: BLE001 - 卫星失败不影响其余目标
                satellites = []
                if not self._sky_identify_error:
                    self._sky_identify_error = (
                        f"{type(sat_exc).__name__}: {sat_exc}")
                _log.debug("准星卫星识别失败：%s", self._sky_identify_error)
            targets = merge_targets(stars.get("stars") or [],
                                    bodies.get("bodies") or [],
                                    satellites, limit=6)
            self._sky_identify_cache = {"key": key, "targets": targets}
            self._maybe_play_identify_sound(targets)
            return targets
        except Exception as exc:  # noqa: BLE001 - 识别失败不得拖垮位姿链路
            self._sky_identify_cache = None
            self._sky_identify_error = f"{type(exc).__name__}: {exc}"
            _log.debug("准星识别失败：%s", self._sky_identify_error)
            return []

    def _refresh_sky_hud(self) -> None:
        """按当前视图与最新位姿生成绘制指令；失败不进入绘制层。"""
        if not self._sky_pointing_mode:
            self._sky_hud = None
            return
        params = {
            "center_az": float(self.view_state.center_az),
            "center_alt": float(self.view_state.center_alt),
            "fov_deg": float(self.view_state.fov_deg),
            "rotation_deg": float(self.view_state.rotation),
            "min_fov": float(getattr(self.view_state, "min_fov", 0.5)),
            "projection": self.projection,
        }
        level = "L4" if self._sky_manual_override else self._sky_level
        # 数据源快照只用来在 HUD 上如实显示「SDR/GNSS 此刻是否在线」；
        # 读不到就不传（不编造），失败也不得影响 HUD 与整帧绘制。
        try:
            from mbdsdr_ai.runtime_sources import get_runtime_sources
            runtime_sources = get_runtime_sources().snapshot()
        except Exception as exc:  # noqa: BLE001 - 快照失败按「没有数据」处理
            runtime_sources = None
            _log.debug("运行时数据源快照读取失败：%s", exc)
        try:
            self._sky_hud = build_sky_hud(
                self._sky_pose, self._sky_targets, level, params,
                self._widget_size_tuple(), runtime_sources=runtime_sources)
            self._sky_hud_error = ""
        except Exception as exc:  # noqa: BLE001 - HUD 失败不得拖垮整帧绘制
            self._sky_hud = None
            self._sky_hud_error = f"{type(exc).__name__}: {exc}"
            _log.warning("HUD 绘制指令生成失败：%s", self._sky_hud_error)

    def overlay_for_current_view(self, *, site, jd_ut1: float,
                                 axis_error_deg: Optional[float] = None,
                                 min_confident_axis_deg: Optional[float] = None,
                                 culture: str = "chinese",
                                 include_regions: bool = True):
        """按**当前视图指向**构造星官叠加数据（PRD v2 T08）。

        投影直接用本视图的 ``_sky_to_screen_many``——不另造第二套投影，
        这是"线要落在星上"的前提。

        返回 ``OverlayResult``；数据不可用/拒画时 ``drawable=False`` 且不含折线。
        """
        from mbdsdr_ai.overlay_asterisms import OverlayViewport, build_overlay

        binding = self.pointing_binding
        if binding and binding.get("uncertainty_deg") is not None:
            if axis_error_deg is None:
                axis_error_deg = float(binding["uncertainty_deg"])
        vp = OverlayViewport(
            width_px=int(self.width()),
            height_px=int(self.height()),
            fov_deg=float(self.view_state.fov_deg),
            center_az_deg=float(self.view_state.center_az),
            center_alt_deg=float(self.view_state.center_alt),
            roll_deg=float(getattr(self, "_rotation", 0.0) or 0.0),
            projection=str(self.projection_name),
        )
        return build_overlay(
            site=site, jd_ut1=float(jd_ut1), viewport=vp,
            project=self._sky_to_screen_many,
            axis_error_deg=axis_error_deg,
            min_confident_axis_deg=min_confident_axis_deg,
            culture=culture, include_regions=include_regions,
        )


    def _sky_to_screen_finite(self, azimuth_deg: float,
                              elevation_deg: float) -> Optional[QPointF]:
        """同 _sky_to_screen, 但视界外/相机背后返回 None。

        拾取专用: _sky_to_screen 对非有限投影兜底回屏中心, 拾取若不查有限性,
        视界外天体会在屏中心变成"幽灵命中"。
        """
        px, py = sky_to_screen(azimuth_deg, elevation_deg,
                               self.view_state, self.projection,
                               self._widget_size_tuple())
        if not (math.isfinite(px) and math.isfinite(py)):
            return None
        # 与批量路径同口径的坐标钳位（sky_interaction.SCREEN_OFFSCREEN_CLAMP_FACTOR）：
        # 透视在 -v[2] 极小时会给出"有限但巨大"的坐标（0.5° 视场下可达 1e6 px），
        # Qt 定点栅格可能在那种量级上溢出成屏内一个假点。超出 4 个屏宽的一律
        # 按"不可投影"处理——反正肉眼看不见。
        min_dim = float(min(self.width(), self.height()))
        if min_dim > 0:
            lim = 4.0 * min_dim
            if abs(px) > lim or abs(py) > lim:
                return None
        return QPointF(px, py)

    def _screen_to_sky(self, screen_x: float, screen_y: float) -> Tuple[float, float]:
        """屏幕像素 -> (az, alt)。委托 sky_interaction.screen_to_sky。"""
        az, alt = screen_to_sky(screen_x, screen_y,
                                self.view_state, self.projection,
                                self._widget_size_tuple())
        return az % 360.0, alt

    def _gnss_az_el_to_screen(self, az_deg: float, el_deg: float) -> QPointF:
        """兼容旧接口：(az, el) -> 屏幕像素（固定经典等距极坐标）。

        语义与重构前一致：天顶(el=90)映射到圆心，地平(el=0)映射到圆盘边缘，
        径向距离随仰角线性变化；az=0 指北(屏幕上方)、az=90 朝东(屏幕右方)。

        说明：本部件的交互视角由 view_state.fov_deg=120° 控制（被
        test_sky_interaction_offscreen 锁定），此时地平会落在圆盘之外。
        GNSS 卫星实际绘制统一走 _sky_to_screen（支持 pan/zoom，与其他
        卫星视角一致，见 _draw_gnss_satellites）；本方法只是固定极坐标参考，
        供回归测试 tests/test_rf_sky_view_gnss.py 与旧调用方使用，不随
        pan/zoom 移动。
        """
        cx, cy = self._sky_center()
        r_max = self._sky_disk_radius()
        el = max(-90.0, min(90.0, float(el_deg)))
        az = math.radians(float(az_deg) % 360.0)
        radius = (90.0 - el) / 90.0 * r_max
        return QPointF(cx + radius * math.sin(az),
                       cy - radius * math.cos(az))

    # ========================================================================
    # 颜色工具
    # ========================================================================

    def _ink(self) -> QColor:
        """根据昼夜亮度返回前景文字/网格色。"""
        b = self._sky_brightness
        _t = tokens()
        night = QColor(_t.COLORS["gray_100"])
        day = QColor(_t.COLORS["sky_day_ink"])
        r = int(night.red() * (1 - b) + day.red() * b)
        g = int(night.green() * (1 - b) + day.green() * b)
        bl = int(night.blue() * (1 - b) + day.blue() * b)
        return QColor(r, g, bl)

    def _card_ink(self) -> QColor:
        """深色卡片上的文字色：固定浅灰，不随天色切换。

        卡片底色恒为 ``card_2`` 半透明黑（见各 ``_draw_*`` 里的 bg），
        而 ``_ink()`` 在白天会切到 #3A4550——深灰落在深底上等于没字
        （2026-11-11 正午实拍：沉浸卡的时间/位置值、空态卡标题、过境面板
        全都糊成一团）。凡是画在卡片底上的字都用这个。
        """
        return QColor(tokens().COLORS["gray_100"])

    # ========================================================================
    # 绘制
    # ========================================================================

    def paintEvent(self, event):
        _t_paint = time.perf_counter()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        # 1) 天空背景 (透视窗口, 全屏) + 近地平线大气渐变
        self._paint_sky_background(painter)

        if self._observer is not None:
            # 2) 银河全景（可选，先于恒星/星座/DSO，夜视最后统一处理）
            self._paint_milkyway(painter)
            # 2.1) 恒星 (分级星点 + 亮星标签) + 星座连线/座名
            self._label_items = []          # 本帧标签队列（末尾统一避让绘制）
            self._draw_stars(painter)
            self._draw_constellations(painter)
            self._draw_dso(painter)
            # 2.4) 流星雨辐射点：只在活动期且在地平线上才画（数据驱动，无手动开关）
            self._draw_meteor_radiants(painter)
            # 2.5) 大气加法辉光：日落/日出方位暖红，加法叠在星空之上
            #      （SWE §4「加法混合 (ONE,ONE) 画在星空后」）——洗淡近辉光
            #      的星、给地平抹上暖色；地景随后盖在其上（山影遮地平辉光）。
            if self._show_atmosphere:
                self._draw_atmosphere_glow(painter)
            # 3) 几何地平线 (严格 alt=0) + 地景剪影
            self._draw_horizon_line(painter)
            if self._show_landscape:
                self._draw_landscape(painter)
            # 3.5) 近地平雾带：加法混合，画在地景之后（把剪影底边提亮，
            #      与 Stellarium「fog 在 ground 之后」一致）、网格之前，
            #      避免把网格线一起洗淡。
            self._draw_horizon_haze(painter)
            # 4) 网格: 方位 / 赤道 (独立开关)
            if self._show_grid and self._show_azgrid:
                self._draw_az_grid(painter)
            if self._show_eqgrid:
                self._draw_eq_grid(painter)
            if self._show_trajectories:
                self._draw_trajectories(painter)
            # 4.5) 热力图：只有外部 set_heatmap() 喂入真实扫描数据时才开
            #      （_show_heatmap 由数据驱动，没有手动图层开关）
            if self._show_heatmap:
                self._draw_heatmap(painter)
            # 5) 天体/卫星层
            self._draw_antenna_beam(painter)
            self._draw_celestial_bodies(painter)
            self._draw_planets(painter)
            self._draw_objects(painter)
            self._draw_antenna_pointer(painter)
            self._draw_gnss_satellites(painter)
            # 天体/卫星/GNSS 标签（月亮/行星/卫星块/座名/亮星）统一避让后
            # 画在最上层，密集天区不互相压字。
            self._flush_labels(painter)
            if self._show_compass:
                self._draw_compass(painter)
            if self._hovered_object:
                self._draw_picked_info(painter)
            elif self._picked_body:
                self._draw_body_info(painter)

        # 6) 常驻叠加: FOV 显示 / 摄像机锁定 / 信息卡 / 过境 / GNSS / 空状态
        if self._show_hud:
            # 视场角只画在一处：右下角 ⊖⊕ 控件的中文读数。以前右上角还有
            # 一个 "FOV xx.x°"，既与它重复（顶栏/底栏不许重复字段），又被
            # 星象仪按钮条压住、贴着屏幕上边缘被裁掉——截图里只剩半行字。
            self._draw_camera_hud(painter)
            self._draw_fov_control(painter)
        self._draw_info_overlay(painter)
        self._draw_passes_panel(painter)
        self._draw_gnss_overlay(painter)
        self._draw_data_source_overlay(painter)
        # 未定位空态（仅星象仪）：画在最上层，保证「先看看示例天空」可点。
        self._draw_unlocated_state(painter)
        # AR 指向 HUD（Task 55）：模式关闭时不画任何像素。
        if self._sky_pointing_mode:
            self._draw_sky_pointing_hud(painter)

        # 7) 夜视：最后一道，盖住包括卡片在内的全部像素
        if self._night_vision:
            self._paint_night_vision(painter)

        painter.end()
        # 实测帧耗时（EMA α=0.3）→ 驱动 _adapt_refresh_interval 的步长决策。
        _dt_ms = (time.perf_counter() - _t_paint) * 1000.0
        self._paint_ms_ema = (0.7 * self._paint_ms_ema + 0.3 * _dt_ms
                              if self._paint_ms_ema > 0.0 else _dt_ms)

    def _paint_night_vision(self, painter: QPainter) -> None:
        """夜视模式：整幅画面转成单一红光（保暗适应），两步缺一不可。

        1) Multiply (255,32,32)：留下 R 通道、把 G/B 压到约 12%，屏幕上
           只剩红光在发光——红光对暗适应破坏最小，这是夜视仪的做法；
        2) Plus 一层极暗红：纯 multiply 会把暗星连同背景一起压进黑里，
           暗部反而更难看清，抬一点点才有"红底上的亮星"。
        """
        painter.setCompositionMode(QPainter.CompositionMode_Multiply)
        painter.fillRect(self.rect(), QColor(255, 34, 34))
        painter.setCompositionMode(QPainter.CompositionMode_Plus)
        painter.fillRect(self.rect(), QColor(22, 0, 0))
        painter.setCompositionMode(QPainter.CompositionMode_SourceOver)

    def _draw_sky_pointing_hud(self, painter: QPainter) -> None:
        """绘制 AR 指向 HUD（准星/星官线/标签/卫星/人话提示）。

        只在 ``_sky_pointing_mode`` 为真时由 paintEvent 调用；指令全部来自
        ``sky_hud.build_hud``，本方法只负责像素，不重算投影或级别。
        """
        hud = self._sky_hud
        if not hud:
            return
        painter.save()
        _t = tokens()
        accent = QColor(_t.COLORS["accent"])
        ink = QColor(_t.COLORS["gray_100"])
        manual = bool(hud.get("manual"))
        mark = QColor(_t.COLORS["light_accent"] if manual else _t.COLORS["accent"])

        # 1) 星官线段：只画 build_hud 已投影/裁剪过的可见段。
        seg_col = QColor(accent)
        seg_col.setAlpha(150)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(seg_col, 1.2))
        for seg in hud.get("asterism_segments") or []:
            pts = [QPointF(float(p[0]), float(p[1]))
                   for p in (seg.get("points") or [])]
            if len(pts) >= 2:
                painter.drawPolyline(QPolygonF(pts))

        # 2) 准星：圆环 + 四向刻度；L4 用手动色。
        ch = hud.get("crosshair") or {}
        cx = float(ch.get("x", self.width() / 2.0))
        cy = float(ch.get("y", self.height() / 2.0))
        radius = float(ch.get("radius", 12.0))
        painter.setPen(QPen(mark, 1.6))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)
        for dx, dy in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
            painter.drawLine(
                QPointF(cx + dx * radius * 0.6, cy + dy * radius * 0.6),
                QPointF(cx + dx * radius * 1.8, cy + dy * radius * 1.8))

        # 3) 标签：精确级用浅色，粗级用强调色；先画一层深色描边保证可读。
        f = QFont(self._font)
        f.setPointSize(max(8, f.pointSize() - 1))
        painter.setFont(f)
        for lab in hud.get("labels") or []:
            text = str(lab.get("text") or "")
            if not text:
                continue
            x = float(lab.get("x", cx))
            y = float(lab.get("y", cy)) - 8.0
            painter.setPen(QColor(0, 0, 0, 170))
            painter.drawText(QPointF(x + 1.0, y + 1.0), text)
            painter.setPen(ink if lab.get("detail") == "precise" else accent)
            painter.drawText(QPointF(x, y), text)

        # 4) 卫星标记：小方块 + 名字。
        sat_col = QColor(_t.COLORS["success"])
        for sat in hud.get("satellite_markers") or []:
            x = float(sat.get("x", cx))
            y = float(sat.get("y", cy))
            painter.setPen(QPen(sat_col, 1.2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRectF(x - 4.0, y - 4.0, 8.0, 8.0))
            text = str(sat.get("text") or sat.get("name") or "")
            if text:
                painter.setPen(sat_col)
                painter.drawText(QPointF(x + 8.0, y + 4.0), text)

        # 5) 底部提示：借用底部角标上方的空位，避开 FOV 控件。
        hint = str(hud.get("hint") or "")
        if hint:
            fh = QFont(self._font)
            fh.setBold(True)
            fh.setPointSize(max(9, fh.pointSize()))
            painter.setFont(fh)
            fm = QFontMetrics(fh)
            tw = float(fm.horizontalAdvance(hint))
            th = float(fm.height())
            bx = cx - tw / 2.0 - 10.0
            by = max(8.0, float(self.height()) - th - 54.0)
            bg = QColor(_t.COLORS["card_2"])
            bg.setAlpha(220)
            painter.setPen(QPen(mark, 1.0))
            painter.setBrush(QBrush(bg))
            painter.drawRoundedRect(QRectF(bx, by, tw + 20.0, th + 8.0), 6, 6)
            painter.setPen(mark)
            painter.drawText(QPointF(bx + 10.0, by + th - 2.0), hint)

        # 5.1) 口语提示：在 hint 框上方一行，正常字重、比 hint 小一号；
        #      文案由 sky_hud 的 narrative 提供，已把 az/alt 等术语译成人话。
        narrative = str(hud.get("narrative") or "")
        narrative_drawn = False
        if hint and narrative and narrative != hint:
            fn = QFont(self._font)
            fn.setPointSize(max(8, fn.pointSize() - 1))
            fn.setBold(False)
            painter.setFont(fn)
            fmn = QFontMetrics(fn)
            tw2 = float(fmn.horizontalAdvance(narrative))
            th2 = float(fmn.height())
            bx2 = cx - tw2 / 2.0 - 10.0
            by2 = by - th2 - 6.0
            if by2 >= 8.0:
                # 复用 hint 框已算好的底色，避免新增直接读全局 COLORS 的点位
                # （对照度守卫来说，颜色必须走既有 token/统一入口）。
                bg2 = QColor(bg)
                painter.setPen(QPen(mark, 1.0))
                painter.setBrush(QBrush(bg2))
                painter.drawRoundedRect(
                    QRectF(bx2, by2, tw2 + 20.0, th2 + 8.0), 6, 6)
                painter.setPen(ink)
                painter.drawText(QPointF(bx2 + 10.0, by2 + th2 - 2.0),
                                 narrative)
                narrative_drawn = True

        # 5.2) 校准状态：只显示「已校准（日期）」，绝不显示 boresight/
        #      roll 等偏置数值；文案为空时不画这一行。
        calibration = self.sky_calibration_note
        if calibration and hint:
            fc = QFont(self._font)
            fc.setPointSize(max(8, fc.pointSize() - 1))
            fc.setBold(False)
            painter.setFont(fc)
            fmc = QFontMetrics(fc)
            tw3 = float(fmc.horizontalAdvance(calibration))
            th3 = float(fmc.height())
            bx3 = cx - tw3 / 2.0 - 10.0
            by3 = (by2 - th3 - 4.0) if narrative_drawn else (by - th3 - 6.0)
            if by3 >= 8.0:
                bg3 = QColor(bg)
                painter.setPen(QPen(mark, 1.0))
                painter.setBrush(QBrush(bg3))
                painter.drawRoundedRect(
                    QRectF(bx3, by3, tw3 + 20.0, th3 + 8.0), 6, 6)
                painter.setPen(ink)
                painter.drawText(QPointF(bx3 + 10.0, by3 + th3 - 2.0),
                                 calibration)

        # 6) 数据源行：让「SDR/GNSS 此刻插没插着」在指向 HUD 上一眼可见。
        sources_text = str(hud.get("sources_text") or "")
        if sources_text:
            fs = QFont(self._font)
            fs.setPointSize(max(8, fs.pointSize() - 1))
            painter.setFont(fs)
            fm_s = QFontMetrics(fs)
            tw_s = float(fm_s.horizontalAdvance(sources_text))
            th_s = float(fm_s.height())
            sx, sy = 12.0, 8.0
            bg_s = QColor(_t.COLORS["card_2"])
            bg_s.setAlpha(200)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(bg_s))
            painter.drawRoundedRect(QRectF(sx, sy, tw_s + 16.0, th_s + 6.0), 6, 6)
            painter.setPen(ink)
            painter.drawText(QPointF(sx + 8.0, sy + th_s - 2.0), sources_text)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 天空背景: 透视窗口全屏, 近地平线大气散射渐变 (Preetham 简化)
    # ------------------------------------------------------------------ #
    def _paint_sky_background(self, painter: QPainter):
        # 暮光渐变 hex 表 (S4): 多段 stops, 夜/昼按太阳高度混合
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(self._sky_gradient(_twilight_stops(
            self._sky_brightness))))
        painter.drawRect(self.rect())
        painter.restore()

    def _galaxy_layer_status(self) -> str:
        if self._milkyway_error:
            return f"不可用·{self._milkyway_error}"
        if self._show_milkyway:
            return "已开启·Axel Mellinger"
        return GALAXY_LAYER_NOTE

    def _paint_milkyway(self, painter: QPainter):
        if not self._show_milkyway or self.width() <= 0 or self.height() <= 0:
            return
        if self._milkyway_error:
            return
        from mbdsdr_ai.astronomy.milkyway import (
            MilkyWayUnavailable, brightness_factor, load_milkyway_texture,
            sample_milkyway)
        intensity = brightness_factor(self._sky_brightness)
        if intensity <= 0.001:
            return
        jd = self._current_jd()
        station = self._ground_station()
        if jd is None or station is None:
            return
        key = (
            self.width(), self.height(), type(self.projection).__name__,
            round(float(self.view_state.center_az), 2),
            round(float(self.view_state.center_alt), 2),
            round(float(self.view_state.fov_deg), 2),
            round(float(self.view_state.rotation), 2),
            round(float(jd) * 1440.0),
            round(station.longitude, 4), round(station.latitude, 4),
            round(station.elevation, 1), round(intensity, 3),
        )
        if key != self._milkyway_cache_key or self._milkyway_cache_image is None:
            try:
                texture = load_milkyway_texture()
            except MilkyWayUnavailable as exc:
                self._milkyway_error = str(exc)
                self._milkyway_cache_key = None
                return
            scale = min(1.0, 128.0 / self.width(),
                        math.sqrt(12000.0 / (self.width() * self.height())))
            grid_w = max(64, int(round(self.width() * scale)))
            grid_h = max(64, int(round(self.height() * scale)))
            rgb = np.zeros((grid_h, grid_w, 3), dtype=np.uint8)
            vectors = []
            cells = []
            for gy in range(grid_h):
                sy = (gy + 0.5) * self.height() / grid_h
                for gx in range(grid_w):
                    sx = (gx + 0.5) * self.width() / grid_w
                    az, alt = self._screen_to_sky(sx, sy)
                    if not (math.isfinite(az) and math.isfinite(alt)):
                        continue
                    if alt < 0.0:
                        continue
                    vectors.append(vec_from_azalt(az, alt))
                    cells.append((gy, gx))
            if vectors:
                equatorial = altaz_to_j2000_many(
                    np.asarray(vectors, dtype=float), station, float(jd))
                ra_deg, dec_deg = radec_from_vec_many(equatorial)
                sampled = sample_milkyway(texture, ra_deg, dec_deg)
                values = np.clip(sampled * intensity * 255.0, 0, 255)
                cell_array = np.asarray(cells, dtype=np.int64)
                rgb[cell_array[:, 0], cell_array[:, 1]] = \
                    values.astype(np.uint8)
            low = QImage(rgb.tobytes(), grid_w, grid_h, grid_w * 3,
                         QImage.Format_RGB888).copy()
            self._milkyway_cache_image = low.scaled(
                self.width(), self.height(), Qt.IgnoreAspectRatio,
                Qt.SmoothTransformation)
            self._milkyway_cache_key = key
            self._milkyway_error = ""
        painter.save()
        painter.setCompositionMode(QPainter.CompositionMode_Plus)
        painter.drawImage(QRectF(self.rect()), self._milkyway_cache_image)
        painter.restore()

    def _sky_gradient(self, stops) -> QLinearGradient:
        """把「pos: 天顶 0 → 地平 1」的色表锚到真实仰角上。

        旧实现把渐变铺满整屏（0 → height），于是 pos=1 的地平色落在屏幕
        底边。星象仪入口是 alt=25 / fov=90，真实地平在约 73% 高度，底边
        已是 alt≈-20°——可见地平拿到的是更暗的一档颜色（Stellarium 对照见
        `docs/learn/2026-11-17-stellarium-planetarium-visuals.md` §3.1）。

        做法：逐 stop 反算仰角 `alt = 90*(1-pos)`，投到当前视轴下的屏幕 y。
        视轴背面/超屏的 stop 直接跳过（Qt 会用端点色延展）；有效点不足
        2 个或纵向跨度 < 8px 时回退到旧的全屏渐变，保证极端视角不崩。
        """
        az = float(self.view_state.center_az)
        projected = []
        for pos, color in stops:
            p = self._sky_to_screen_finite(az, 90.0 * (1.0 - float(pos)))
            if p is not None:
                projected.append((p.y(), color))
        legacy = QLinearGradient(0, 0, 0, self.height())
        if len(projected) < 2:
            for pos, color in stops:
                legacy.setColorAt(pos, color)
            return legacy
        projected.sort(key=lambda item: item[0])
        y_first, y_last = projected[0][0], projected[-1][0]
        if y_last - y_first < 8.0:
            for pos, color in stops:
                legacy.setColorAt(pos, color)
            return legacy
        grad = QLinearGradient(0, y_first, 0, y_last)
        span = y_last - y_first
        for y, color in projected:
            grad.setColorAt((y - y_first) / span, color)
        return grad

    # ------------------------------------------------------------------ #
    # 大气加法辉光: 日落/日出方位暖红 (SWE §4 加法混合, 画在星空后)
    # ------------------------------------------------------------------ #
    def _draw_atmosphere_glow(self, painter: QPainter):
        """晨昏暖辉：加法混合的径向暖光，锚在太阳方位的地平处。

        SWE §4「加法混合 (ONE,ONE) 画在星空后」+「日落方位暖红」的 QPainter
        等价实现：强度由 sun_glow_strength(太阳高度) 给（贴近地平最强，晨昏
        之外为 0）；用 CompositionMode_Plus 把暖色 *加* 到已画好的星空上，故
        辉光处的星被洗淡、地平抹暖——不是盖一层不透明色。太阳低于地平时也
        贴地平（alt 夹到 0）发光，正是曙暮辉光。strength≤0.01 直接跳过。
        """
        sun = self._sun
        if not sun:
            return
        az, alt = sun.get("az"), sun.get("alt")
        if az is None or alt is None:
            return
        strength = sun_glow_strength(float(alt))
        if strength <= 0.01:
            return
        center = self._sky_to_screen_finite(float(az), max(0.0, float(alt)))
        if center is None:
            return      # 太阳在视轴背面：兜到中心会变成整屏假霞光
        radius = max(self.width(), self.height()) * 0.55
        if radius <= 1.0:
            return
        warm = QColor(255, 122, 48)              # 晨昏暖橙（公开天光常识色）
        peak = int(round(120.0 * strength))
        grad = QRadialGradient(center, radius)
        grad.setColorAt(0.00, QColor(warm.red(), warm.green(), warm.blue(), peak))
        grad.setColorAt(0.45, QColor(warm.red(), warm.green(), warm.blue(),
                                     int(round(peak * 0.34))))
        grad.setColorAt(1.00, QColor(warm.red(), warm.green(), warm.blue(), 0))
        painter.save()
        painter.setCompositionMode(QPainter.CompositionMode_Plus)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(grad))
        painter.drawRect(self.rect())
        painter.restore()

    # ------------------------------------------------------------------ #
    # 恒星: J2000 -> 地平 -> 透视投影, 分级星点 + 亮星标签
    # ------------------------------------------------------------------ #
    def _star_selection(self, gs, jd):
        """当帧应画的星集合（与拾取共用同一份 select_for_view 结果）。

        星表缺失/加载失败时返回 None，并在状态卡如实写「星表不可用」——
        不静默回退到内置 141 颗亮星子集（那是另一套坐标/另一套可见性）。

        极限星等 = ``limit_magnitude(fov, bortle)`` − 晨昏压制量。
        太阳高度未知时压制量为 0（维持夜空口径，不假装）。
        """
        try:
            from mbdsdr_ai.skyengine.star_catalog import (
                limit_magnitude, select_for_view)
        except Exception:
            self._star_catalog_error = "星表模块不可用"
            return None
        try:
            base_limit = limit_magnitude(float(self.view_state.fov_deg),
                                         bortle=int(self._bortle))
            limit = base_limit - self._twilight_penalty_mag()
            sel = select_for_view(
                gs, jd,
                float(self.view_state.center_az),
                float(self.view_state.center_alt),
                float(self.view_state.fov_deg),
                bortle=int(self._bortle),
                limit_mag=limit,
                extinction_k=float(self._extinction_k),
                max_count=self.STAR_MAX_DRAW,
            )
        except Exception as exc:
            self._star_catalog_error = f"星表不可用: {type(exc).__name__}"
            return None
        self._star_catalog_error = ""
        return sel

    def _twilight_penalty_mag(self) -> float:
        """晨昏压制量（等）：天空比无月夜亮多少等，极限星等就压低多少等。"""
        return float(_twilight.twilight_limit_penalty_mag(self._sun_alt_deg()))

    def limit_magnitude_snapshot(self) -> Dict[str, object]:
        """当前天顶极限星等（只读，供界面如实显示）。

        与 ``_star_selection`` **同一条公式**（``limit_magnitude`` 减晨昏
        压制），不另算一套。``effective`` 是这一帧真正生效的值，``base``
        是 Bortle 单独定出的天顶值，两者之差就是晨昏压掉的部分。

        为什么不给旋钮：``detail_gain`` 是渲染 LOD 经验式、不是光度学模型，
        做进界面等于暗示"调大就能看得更暗"，那是口径增益的错觉。
        """
        from mbdsdr_ai.skyengine.star_catalog import (
            CATALOG_DEPTH_MAG, limit_magnitude)
        bortle = int(self._bortle)
        try:
            base = float(limit_magnitude(float(self.view_state.fov_deg),
                                         bortle=bortle))
        except (TypeError, ValueError):
            base = float("nan")
        penalty = float(self._twilight_penalty_mag())
        return {
            "base": base,
            "effective": base - penalty,
            "twilight_penalty": penalty,
            "bortle": bortle,
            "sun_alt": self._sun_alt_deg(),
            "daylight": bool(self._stars_hidden_by_daylight()),
            "catalog_depth": float(CATALOG_DEPTH_MAG),
            "fov_deg": float(self.view_state.fov_deg),
        }

    # 星表求出的「本帧应画星集合」只随（时刻、视线中心、视场、Bortle、消光）
    # 变化；实测 select_for_view 单次 4.98 ms（1794 颗，700px/120°），而
    # 120° 刷新一次只挪 0.008°。按 2 s 分箱缓存：同箱内星位最多偏 0.05 px
    # （远小于屏幕像素），肉眼与拾取都不可辨，但省掉整段星表重算。
    STAR_SEL_CACHE_BIN_S = 2.0

    def _star_selection_cached(self, gs, jd):
        """``_star_selection`` 的分箱缓存版（键覆盖全部输入，不做跨参数复用）。"""
        key = (int(jd * 86400.0 / self.STAR_SEL_CACHE_BIN_S),
               round(float(self.view_state.center_az), 3),
               round(float(self.view_state.center_alt), 3),
               round(float(self.view_state.fov_deg), 3),
               int(self._bortle), round(float(self._extinction_k), 4),
               round(float(getattr(gs, "lon", 0.0)), 4),
               round(float(getattr(gs, "lat", 0.0)), 4),
               # 晨昏压制量必须进键：否则日落前后 2s 分箱内会复用上一个极限星等。
               # 量化到 0.05°（晨昏时太阳高度约 0.1°/min → 约 30s），对应
               # 极限星等变化 <0.1 等，肉眼不可辨。
               round(float(self._sun_alt_deg() or 0.0), 2))
        if key == getattr(self, "_star_sel_key", None):
            return self._star_sel_cached
        sel = self._star_selection(gs, jd)
        # 星表不可用（None / 空）不缓存失败：下一帧要能重试并如实刷新错误文案。
        if sel is None or len(sel) == 0:
            return sel
        self._star_sel_key = key
        self._star_sel_cached = sel
        return sel

    # 视场 LOD 放出的暗星（有效星等已超过裸眼基线）用最小可辨点表示：
    # 半径 0.5px、无辉光，alpha 随接近本帧极限而衰减。判据只有一条——
    # ``eff_mag <= selection.limit_mag``（limit 来自 star_catalog 的
    # 视场+Bortle+消光模型），不是第二套阈值；裸眼基线以内仍走
    # stars.star_draw 原模型，视觉不变。
    STAR_LOD_MIN_R_PX = 0.5
    # 星点落笔增益：star_draw 的半径是"相对亮度编码"（1.2–2.4px），在高 DPI
    # 屏上整片天会细成一层灰噪点，亮星也立不起来。这里只放大屏幕落笔半径，
    # 不动星等/亮度/极限任何数值口径。
    # **必须放在共享视觉模型里**：拾取层（_find_body_at）用的就是这里的 r，
    # 只在绘制层乘一份增益，会变成"画得更大但点不中边缘"——画得出就点得中
    # 是硬契约（test_planet_brightness_model）。
    STAR_RENDER_GAIN = 1.15
    #: 星点随视场放大的观感增益（Stellarium `lnfovFactor` 的等价物：只改落笔/
    #: 拾取半径，不动星等、亮度、极限任何数值口径）。参考 60° 时增益恰为 1，
    #: 既有 90°/120° 构图逐像素不变；指数 0.45 比 Stellarium 等效的 0.84 保守，
    #: 避免 8px 上限 + 3.6r 辉光下亮星糊成一团。
    STAR_FOV_REF_DEG = 60.0
    STAR_FOV_GAIN_MAX = 2.4
    STAR_FOV_GAIN_EXP = 0.45

    @classmethod
    def _star_fov_gain(cls, fov_deg: float) -> float:
        """视场越紧，星点落笔半径越大（1.0 → 2.4 封顶）。

        `None`/非法值给 1.0：只传星等的纯函数调用逐像素不变。
        """
        try:
            fov = max(0.5, float(fov_deg))
        except (TypeError, ValueError):
            return 1.0
        return min(cls.STAR_FOV_GAIN_MAX,
                   max(1.0, (cls.STAR_FOV_REF_DEG / fov)
                       ** cls.STAR_FOV_GAIN_EXP))

    def _star_visual(self, mag_eff: float, limit_mag: float,
                     bortle: int,
                     fov_deg: Optional[float] = None
                     ) -> Tuple[float, float, float, int]:
        """(半径, 亮度, 辉光, alpha) —— 绘制与拾取共用同一份视觉模型。"""
        gain = 1.0 if fov_deg is None else self._star_fov_gain(fov_deg)
        r, bright, bloom = _stars.star_draw(mag_eff, bortle)
        if r > 0.0:
            return (r * self.STAR_RENDER_GAIN * gain, bright, bloom,
                    int(255 * (0.35 + 0.65 * bright)))
        try:
            from mbdsdr_ai.skyengine.star_catalog import naked_eye_limit_mag
            base = naked_eye_limit_mag(int(bortle))
            lim = float(limit_mag)
        except Exception as exc:
            _log.debug("裸眼极限星等不可用，按不画暗星处理: %s", exc)
            return 0.0, 0.0, 0.0, 0
        if float(mag_eff) > lim + 1e-9:
            return 0.0, 0.0, 0.0, 0
        span = max(1e-6, lim - base)
        fade = max(0.0, min(1.0, (lim - float(mag_eff)) / span))
        # 22..94 /255：暗星可见但不假装和裸眼星一样亮。
        return (self.STAR_LOD_MIN_R_PX * self.STAR_RENDER_GAIN * gain,
                0.0, 0.0, int(255 * (0.09 + 0.28 * fade)))

    def _star_visual_many(self, mag_eff, limit_mag: float,
                          bortle: int,
                          fov_deg: Optional[float] = None
                          ) -> Tuple[np.ndarray, ...]:
        """`_star_visual` 的向量化镜像（标量版是事实源，测试逐点对拍）。"""
        gain = 1.0 if fov_deg is None else self._star_fov_gain(fov_deg)
        m = np.asarray(mag_eff, dtype=float).reshape(-1)
        r, bright, bloom = _stars.star_draw_many(m, int(bortle))
        alpha = (255.0 * (0.35 + 0.65 * bright)).astype(np.int64)
        lod = r <= 0.0
        if bool(np.any(lod)):
            try:
                from mbdsdr_ai.skyengine.star_catalog import naked_eye_limit_mag
                base = float(naked_eye_limit_mag(int(bortle)))
                lim = float(limit_mag)
            except Exception as exc:
                _log.debug("裸眼极限星等不可用，按隐藏暗星处理: %s", exc)
                r = np.where(lod, 0.0, r)
                alpha = np.where(lod, np.int64(0), alpha)
            else:
                span = max(1e-6, lim - base)
                fade = np.clip((lim - m) / span, 0.0, 1.0)
                hidden = m > lim + 1e-9
                lod_r = np.where(hidden, 0.0, float(self.STAR_LOD_MIN_R_PX))
                lod_a = np.where(
                    hidden, np.int64(0),
                    (255.0 * (0.09 + 0.28 * fade)).astype(np.int64))
                r = np.where(lod, lod_r, r)
                alpha = np.where(lod, lod_a, alpha)
        # 与标量版同一份增益（r<=0 的隐藏星保持 0，不因乘增益复活）
        r = np.where(r > 0.0, r * float(self.STAR_RENDER_GAIN) * gain, r)
        return r, bright, bloom, alpha

    def _draw_stars(self, painter: QPainter):
        gs = self._ground_station()
        if gs is None:
            self._star_sel = None
            return
        if self._stars_hidden_by_daylight():
            # 白天：恒星整层不画（近似口径与限制见 stars_hidden_by_daylight）。
            # 同时清空拾取集合，保证「看不见就不能点中」。
            self._star_sel = None
            return
        jd = self._current_jd()
        sel = self._star_selection_cached(gs, jd)
        self._star_sel = sel
        if sel is None or len(sel) == 0:
            return
        painter.save()
        painter.setFont(self._font)
        # 星名门不能超过本帧的绘制门：晨昏时极限星等被压到 2 等以下，
        # 若还用视场自适应上限（≥60° 时 2.0），会出现"没有星点却有星名"。
        label_mag = min(_star_label_limit_mag(self.view_state.fov_deg),
                        float(sel.limit_mag))
        # 批量落笔：把颜色/直径/alpha 量化成桶，每桶一次 drawPoints。
        # 120° 时逐星 setBrush+drawEllipse 实测 71ms；分桶后状态切换从
        # ~1200 次降到几十次。量化步长（色 16、直径 0.5px、alpha 16）
        # 小于 1px 显示精度，视觉上不可辨。
        dot_buckets: Dict[Tuple[int, int, int, int, int], List[QPointF]] = {}
        n = len(sel)
        # 视高度、屏幕位置、视觉模型、配色全部整批算完；循环里只做索引与落笔。
        alt_draw_arr = self._display_alt_many(sel.alt_deg)
        px_arr, py_arr = self._sky_to_screen_many(sel.az_deg, alt_draw_arr)
        r_arr, bright_arr, bloom_arr, alpha_arr = self._star_visual_many(
            sel.eff_mag, sel.limit_mag, self._bortle,
            fov_deg=self.view_state.fov_deg)
        cr_arr, cg_arr, cb_arr = _stars.bv_to_rgb_many(sel.bv)
        # 星色按可视亮度去饱和：暗视觉下色觉失效，暗星应近白，只有亮星
        # 才看得出橙/蓝。少了这一步，B-V>=1.0 的三分之一恒星全画成满饱和
        # 橙色 —— 整片天就是"一堆橙红点"（2026-11-10 截图实证）。
        _sat = _stars.saturate_for_brightness_many(bright_arr)
        cr_arr, cg_arr, cb_arr = _stars.desaturate_rgb_many(
            cr_arr, cg_arr, cb_arr, _sat)
        vmag_arr = np.asarray(sel.vmag, dtype=float)
        # numpy 标量在 Python 循环里逐次装箱（~0.1µs/次 × 1515 星 × 多字段）；
        # 一次性转 list 后循环只碰 Python 数值。
        alt_l = alt_draw_arr.tolist()
        px_l, py_l = px_arr.tolist(), py_arr.tolist()
        r_l, bright_l = r_arr.tolist(), bright_arr.tolist()
        bloom_l, alpha_l = bloom_arr.tolist(), alpha_arr.tolist()
        vmag_l = vmag_arr.tolist()
        cr_l, cg_l, cb_l = cr_arr.tolist(), cg_arr.tolist(), cb_arr.tolist()
        # 只有亮星可能带标签：先按星等阈值收窄索引，避免对 1500+ 颗星
        # 逐颗做 str() 转换（无名星不编造名字）。
        label_info: Dict[int, str] = {}
        names = sel.name
        if names is not None:
            for i in np.nonzero(vmag_arr <= float(label_mag))[0].tolist():
                nm = str(names[i] or "")
                if nm:
                    label_info[i] = nm
        right, bottom = self.width() + 4.0, self.height() + 4.0
        for i in range(n):
            # 地平门按**视高度**（显示层折射）。星表取数已按几何 alt>=0
            # 裁剪；这里再按视高度确认一次（与历史 141 星路径同一门）。
            alt_draw = alt_l[i]
            if alt_draw < 0.0:
                continue
            px, py = px_l[i], py_l[i]
            if not (math.isfinite(px) and math.isfinite(py)):
                continue
            if not (-4.0 <= px <= right and -4.0 <= py <= bottom):
                continue
            # select_for_view 已含消光与极限星等（eff_mag）；不再叠加第二次。
            # 裸眼基线内走 star_draw 原模型，LOD 放出的更暗星走最小可辨点。
            # 落笔增益已在 _star_visual_many 里乘过（与拾取层同一份模型）。
            r = r_l[i]
            if r <= 0:
                continue
            pos = QPointF(px, py)
            cr, cg, cb = cr_l[i], cg_l[i], cb_l[i]
            # 亮星辉光（bloom）：径向渐变一次晕开。
            # 旧实现是 3 个同心实心圆（半径 1.7r/2.6r/3.5r，alpha 70/35/17），
            # 半径不连续、alpha 在边界突跳 —— 在深色天空上被看成"靶心双环"，
            # 亮星像被标了选中标记，整片天像雷达屏而不是夜空。渐变把边缘抹平，
            # 才是"星"，不是"标记"。只有亮星走这条路径（数量 <1%）。
            bloom = bloom_l[i]
            if bloom > 0.0:
                rr = float(r) * 3.6
                grad = QRadialGradient(pos, rr)
                grad.setColorAt(0.0, QColor(cr, cg, cb, int(120 * bloom)))
                grad.setColorAt(0.25, QColor(cr, cg, cb, int(64 * bloom)))
                grad.setColorAt(0.55, QColor(cr, cg, cb, int(26 * bloom)))
                grad.setColorAt(1.0, QColor(cr, cg, cb, 0))
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(grad))
                painter.drawEllipse(pos, rr, rr)
            # 分桶粒度：色 40 / alpha 48 / 直径 2px。星点直径 1–3px，
            # 这三级量化在屏幕上不可辨，但把首帧后的 drawPoints 桶数从
            # ~260 降到几十——每帧 260 次状态切换是白付的开销。
            dot_buckets.setdefault(
                (cr // 40 * 40, cg // 40 * 40, cb // 40 * 40,
                 max(1, int(round(max(1.0, 2.0 * r) * 2.0)) // 2 * 2),
                 max(1, alpha_l[i] // 48 * 48)), []).append(pos)
            # 星名标签：只给 named 星，阈值随 FOV 收放（拉远不糊屏；
            # 放大后允许更暗的具名星出现）。无名星不编造名字。
            name = label_info.get(i)
            if name:
                prominent = is_prominent_star(vmag_l[i], names[i])
                prio = (LABEL_PRIORITY_PROMINENT_STAR if prominent
                        else LABEL_PRIORITY_NORMAL_STAR + vmag_l[i])
                self._queue_label(prio,
                                  QPointF(pos.x() + r + 2, pos.y() - r),
                                  _stars.culture_label(name),
                                  QColor(210, 220, 235,
                                         int(200 * bright_l[i] + 40)))
        # 每桶一次 drawPoints：setBrush 移到循环外（桶只换 pen），
        # drawPoints 直接吃 QPointF list（省掉 418 次 QPolygonF 构造）。
        painter.setBrush(Qt.NoBrush)
        for (cr, cg, cb, dq, aq), pts in dot_buckets.items():
            painter.setPen(_star_pen(cr, cg, cb, dq, aq))
            painter.drawPoints(pts)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 深空天体层 (Messier/NGC 子集): 类型符号 + 视大小 + 视星等
    # ------------------------------------------------------------------ #
    # 与恒星共用同一套可见性规则（不是第二套阈值）：
    #   - 地平门：alt < 0 不画，也不给点；
    #   - 亮度门：star_draw(vmag + 消光, Bortle) 的 r<=0 不画（裸眼极限外）；
    #   - 白天门：stars_hidden_by_daylight() 为真时整层不画。
    # 默认数据来自 mbdsdr_ai.astronomy.dso.BUILTIN_CATALOG（Messier 110 +
    # 著名 NGC）；完整 profile 通过 dso_selection 的共享 LOD 集合加载完整目录。
    # 两类数据都来自公开星表的 RA/Dec/视星等/视大小，不画任何"像星云"的装饰。
    # 符号只表达类型（星系/星团/星云/超新星遗迹），不冒充形态还原；
    # 外形尺寸取星表视大小（角分→像素按投影采样），亮度取视星等。
    DSO_LABEL_PRIORITY = 1.5      # 座名(1.0)之后、星名(2.0+)之前
    DSO_MIN_SYMBOL_R_PX = 1.6     # 视大小 < 1.6px 时给小符号，否则不可辨
    # 符号限幅：仅当真实视半径超过视口短边 40% 时截断（否则仍按真实视大小画）。
    # 限幅半径由绘制/拾取共用的 _dso_symbol_geometry() 统一给出，不另立第二套。
    DSO_CLAMP_VIEW_FRAC = 0.40
    DSO_FULL_MAX_VISIBLE = 512
    DSO_FULL_MAX_ORIENTED = 128
    # 全天星表每帧最多返回/绘制条数（与 star_catalog.DEFAULT_MAX_COUNT 同口径）。
    # 超出时 StarSelection.truncated=True,界面如实写「已按上限显示 N / 可用 M」。
    STAR_MAX_DRAW = 20000
    # 流星雨辐射点标签：座名(1.0)之后、深空天体(1.5)之前——它是「今夜去哪看」
    # 的导航信息，比单个 DSO 名字更该先占位。
    METEOR_LABEL_PRIORITY = 1.2

    # 左下信息卡尺寸（绘制与测试的唯一事实源，避免测试写死像素值漂移）
    INFO_CARD_W = 240
    # +54：恒星时/视轴/星表来源三行（时空读数与署名，见 docs/prototype-gap.md 批1）
    # +18：儒略日独立成行（合在恒星时行会超出卡宽被裁，2026-11-17 真实字体实测）
    # +18：视轴人话行独立（「朝向东南 · 仰角中天」不挤 AZ/ALT 数值行）
    INFO_CARD_H = 366

    def _ensure_dso_selection(self, gs, jd):
        """完整 DSO profile 的当帧可见集合；绘制与拾取共用。"""
        if self._dso_profile != "full":
            return None
        if not self._show_dso or self._stars_hidden_by_daylight():
            self._dso_selection = None
            self._dso_selection_key = None
            return None
        if gs is None or jd is None:
            self._dso_selection = None
            self._dso_selection_key = None
            return None
        try:
            catalog = self._dso_catalog()
            from mbdsdr_ai.skyengine.star_catalog import limit_magnitude
            from mbdsdr_ai.astronomy.dso_selection import (
                select_dso_candidates)
            limit = (limit_magnitude(
                float(self.view_state.fov_deg), bortle=int(self._bortle))
                - self._twilight_penalty_mag())
            selected_key = (
                self._picked_body.get("key")
                if self._picked_body and self._picked_body.get("kind") == "dso"
                else None)
            key = (
                self._dso_profile, id(catalog), round(float(jd) * 86400.0),
                round(gs.longitude, 5), round(gs.latitude, 5),
                round(gs.elevation, 1), self.width(), self.height(),
                self._all_sky_active, type(self.projection).__name__,
                round(float(self.view_state.center_az), 3),
                round(float(self.view_state.center_alt), 3),
                round(float(self.view_state.fov_deg), 3),
                round(float(self.view_state.rotation), 3),
                int(self._bortle), round(float(self._extinction_k), 4),
                self._refraction_enabled,
                round(self._refraction_pressure_hpa, 2),
                round(self._refraction_temperature_c, 2),
                round(float(limit), 3), selected_key,
            )
            if key == self._dso_selection_key and self._dso_selection is not None:
                return self._dso_selection

            def project(az_deg, alt_deg):
                apparent = self._display_alt_many(alt_deg)
                px, py = self._sky_to_screen_many(az_deg, apparent)
                visible = (np.isfinite(px) & np.isfinite(py)
                           & (px >= -4.0) & (px <= self.width() + 4.0)
                           & (py >= -4.0) & (py <= self.height() + 4.0))
                return px, py, visible

            def radius(entries, az_deg, alt_deg):
                apparent = self._display_alt_many(alt_deg)
                values = []
                for entry, az, alt in zip(entries, az_deg, apparent):
                    diameter = dso_size_arcmin(entry)
                    geom = self._angular_radius_px(
                        float(az), float(alt),
                        0.0 if diameter is None else diameter / 120.0)
                    values.append(0.0 if geom is None else float(geom[1]))
                return np.asarray(values, dtype=float)

            selection = select_dso_candidates(
                catalog, gs, float(jd),
                float(self.view_state.center_az),
                float(self.view_state.center_alt),
                float(self.view_state.fov_deg), limit,
                float(min(self.width(), self.height())),
                full=True, cap=self.DSO_FULL_MAX_VISIBLE,
                extinction_k=float(self._extinction_k),
                apparent_alt_fn=self._display_alt_many,
                project_fn=project, radius_fn=radius)
            self._dso_selection = selection
            self._dso_selection_key = key
            self._dso_error = ""
            return selection
        except (ImportError, OSError, ValueError, TypeError, KeyError) as exc:
            self._dso_selection = None
            self._dso_selection_key = None
            self._dso_error = f"完整 DSO 不可用: {type(exc).__name__}"
            return None

    def _dso_status_text(self) -> str:
        if self._dso_error:
            return self._dso_error
        if not self._show_dso:
            return "关闭"
        if self._stars_hidden_by_daylight():
            return "白天·不显示"
        if self._ground_station() is None:
            return "未定位·不显示"
        selection = self._dso_selection
        if selection is None:
            return "—"
        if selection.omitted:
            return (f"已截断：可用 {selection.matched_before_cap}，"
                    f"显示 {len(selection.entries)}")
        return (f"显示 {len(selection.entries)} 项 · "
                f"极限 {selection.magnitude_limit:.1f}")

    def _draw_dso_full(self, painter: QPainter):
        gs = self._ground_station()
        jd = self._current_jd()
        selection = self._ensure_dso_selection(gs, jd)
        if selection is None or not selection.entries:
            return
        rot_vecs: List[np.ndarray] = []
        rot_slots: Dict[int, int] = {}
        oriented = 0
        for index, entry in enumerate(selection.entries):
            if oriented >= self.DSO_FULL_MAX_ORIENTED:
                break
            if (entry.dso_type != "galaxy"
                    or dso_position_angle(entry) is None
                    or dso_axis_ratio(entry) is None
                    or dso_axis_ratio_source(entry) not in (
                        AXIS_RATIO_SOURCE_CATALOG,
                        AXIS_RATIO_SOURCE_ESTIMATED)):
                continue
            n_ra, n_dec, ea_ra, ea_dec = dso_orientation.basis_offsets(
                entry.ra_deg, entry.dec_deg)
            rot_slots[index] = len(rot_vecs) // 2
            rot_vecs.extend((vec_from_radec(n_ra, n_dec),
                             vec_from_radec(ea_ra, ea_dec)))
            oriented += 1
        rot_px = rot_py = None
        if rot_vecs:
            rot_altaz = j2000_to_altaz_many(
                np.asarray(rot_vecs, dtype=float), gs, jd)
            rot_az, rot_alt = azalt_from_vec_many(rot_altaz)
            rot_apparent = self._display_alt_many(rot_alt)
            rot_px, rot_py = self._sky_to_screen_many(rot_az, rot_apparent)
        painter.save()
        for index, entry in enumerate(selection.entries):
            px = float(selection.screen_x[index])
            py = float(selection.screen_y[index])
            if not (math.isfinite(px) and math.isfinite(py)):
                continue
            pos = QPointF(px, py)
            mag = float(selection.effective_magnitude[index])
            r_star, bright, _bloom, _alpha = self._star_visual(
                mag, selection.magnitude_limit, int(self._bortle))
            if r_star <= 0:
                continue
            radius, clamped = self._dso_symbol_geometry(
                float(selection.az_deg[index]),
                float(selection.apparent_alt_deg[index]),
                dso_size_arcmin(entry))
            alpha = int(round(70.0 + 150.0 * bright))
            rotation_deg: Optional[float] = None
            slot = rot_slots.get(index)
            if slot is not None and rot_px is not None and rot_py is not None:
                k = 2 * slot
                rotation_deg = dso_orientation.major_axis_screen_deg(
                    dso_position_angle(entry),
                    float(rot_px[k]) - px, float(rot_py[k]) - py,
                    float(rot_px[k + 1]) - px, float(rot_py[k + 1]) - py)
            self._draw_dso_glyph(
                painter, pos, radius, entry.dso_type, alpha,
                dso_axis_ratio(entry), dso_axis_ratio_source(entry),
                rotation_deg)
            if clamped:
                self._draw_dso_clamp_marker(painter, pos, radius, alpha)
            if radius >= 2.0 or bright >= 0.5:
                self._queue_label(
                    self.DSO_LABEL_PRIORITY,
                    QPointF(pos.x() + radius + 3.0, pos.y() - radius - 2.0),
                    dso_label_text(entry), self._ink(), small=True)
        painter.restore()

    def _dso_symbol_geometry(self, az: float, alt: float,
                             dia_arcmin: Optional[float]) -> Tuple[float, bool]:
        """DSO 符号半径 + 是否限幅（绘制与拾取共用这一条事实源）。

        ``dia_arcmin=None`` 表示目录缺视大小：按最小可辨符号画，不把 0
        当成「0 角分」；卡内同时写「角大小 未知」。
        """
        dia = 0.0 if dia_arcmin is None else max(0.0, float(dia_arcmin))
        geom = self._angular_radius_px(az, alt, dia / 120.0)
        r_ang = float(geom[1]) if geom is not None else 0.0
        cap = self.DSO_CLAMP_VIEW_FRAC * float(min(self.width(), self.height()))
        if r_ang > cap:
            return cap, True
        return max(r_ang, self.DSO_MIN_SYMBOL_R_PX), False

    def _draw_dso_clamp_marker(self, painter: QPainter, pos: QPointF,
                               r: float, alpha: int) -> None:
        """限幅可见标记：虚线外框 + 中心「已限幅」角标。

        限幅符号半径不再等于真实视大小，必须让人一眼看出「这是被截断的」，
        否则就是把 M31 画小了还说它是真大小（新的谎报）。
        """
        _t = tokens()
        col = QColor(_t.COLORS["danger"])
        pen = QPen(QColor(col.red(), col.green(), col.blue(),
                          min(220, alpha + 80)), 1)
        pen.setStyle(Qt.DashLine)
        painter.save()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(pen)
        painter.drawEllipse(pos, r + 3.0, r + 3.0)

        f = self._gnss_label_font
        painter.setFont(f)
        fm = QFontMetrics(f)
        tw = fm.horizontalAdvance("已限幅") + 8
        th = fm.height() + 2
        bx, by = pos.x() - tw / 2.0, pos.y() - th / 2.0
        bg = QColor(_t.COLORS["card_1"])
        bg.setAlpha(210)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(bg))
        painter.drawRoundedRect(QRectF(bx, by, tw, th), 2, 2)
        painter.setPen(QPen(col))
        painter.drawText(QRectF(bx, by, tw, th), Qt.AlignCenter, "已限幅")
        painter.restore()

    def _draw_meteor_radiants(self, painter: QPainter):
        """活动期流星雨的辐射点（静态星历 + 当日活动包络）。

        门与恒星/DSO 同一套：没有站点不画、白天不画、辐射点地平线下不画。
        不做手动图层开关——没有活动项时整层自然为空（数据驱动）。
        符号是**虚线圆 + 四向刻线**，与实心星点/DSO 类型符号可区分；
        文案只写「接近峰值/活动期 + 峰值 ZHR」，不编造今晚每小时流星数。
        """
        gs = self._ground_station()
        if gs is None:
            return
        if self._stars_hidden_by_daylight():
            return
        try:
            from mbdsdr_ai.astronomy import meteor_showers as _ms
        except Exception as exc:
            _log.debug("流星雨星历不可用，辐射点整层不画: %s", exc)
            return
        now = datetime.fromtimestamp(self._engine_unix(), timezone.utc)
        active = _ms.active_showers(now, min_fraction=_ms.DRAW_MIN_ACTIVITY)
        if not active:
            return
        vecs = np.array([vec_from_radec(s.ra_deg, s.dec_deg)
                         for s, _f in active], dtype=float)
        altaz = j2000_to_altaz_many(vecs, gs, self._current_jd())
        az_arr, alt_arr = azalt_from_vec_many(altaz)
        painter.save()
        for (s, frac), az, alt in zip(active, az_arr, alt_arr):
            alt = float(alt)
            if not math.isfinite(alt) or alt < 0.0:
                continue
            alt_draw = self._display_alt_deg(alt)
            if alt_draw < 0.0:
                continue
            pos = self._sky_to_screen(float(az), alt_draw)
            if pos is None or not self._on_screen(pos, 12.0):
                continue
            alpha = int(round(90.0 + 140.0 * float(frac)))
            pen = QPen(QColor(196, 132, 92, alpha))
            pen.setWidthF(1.2)
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(pos, 7.0, 7.0)
            # 四向刻线：辐射点更像「方向标记」而非第 13 种 DSO 符号
            for dx, dy in ((11.0, 0.0), (-11.0, 0.0), (0.0, 11.0), (0.0, -11.0)):
                painter.drawLine(QPointF(pos.x() + dx * 0.36, pos.y() + dy * 0.36),
                                 QPointF(pos.x() + dx, pos.y() + dy))
            self._queue_label(self.METEOR_LABEL_PRIORITY,
                              QPointF(pos.x() + 10.0, pos.y() - 10.0),
                              _ms.describe(s, float(frac)), self._ink(),
                              small=True)
        painter.restore()

    def _draw_dso(self, painter: QPainter):
        if not self._show_dso:
            return
        if self._dso_profile == "full":
            self._draw_dso_full(painter)
            return

        gs = self._ground_station()
        if gs is None:
            return
        if self._stars_hidden_by_daylight():
            return                      # 白天：与恒星同一门，整层不画
        try:
            from mbdsdr_ai.astronomy import dso as _dso
        except Exception as exc:
            _log.debug("深空目录不可用，DSO 整层不画: %s", exc)
            return
        jd = self._current_jd()
        # 整张 DSO 表一次批量赤道->地平（岁差/章动/地平矩阵每帧只建一次），
        # 不再逐条重建矩阵（124 条 × 3 个矩阵曾占单帧 ~11ms）。
        entries: List[object] = []
        vecs: List[np.ndarray] = []
        # 星系长轴朝向：候选条目的北点/东点先攒起来，后面与主表分开各做
        # 一次批量投影（不能逐条建矩阵，见下方 altaz/落屏的批量注释）。
        rot_vecs: List[np.ndarray] = []
        rot_slots: Dict[int, int] = {}
        for e in _dso.BUILTIN_CATALOG:
            try:
                vecs.append(vec_from_radec(e.ra_deg, e.dec_deg))
            except Exception as exc:
                _log.debug("深空条目坐标非法，跳过 %s: %s",
                           getattr(e, "name", "?"), exc)
                continue
            entry_index = len(entries)
            entries.append(e)
            # 只有「星系 + 目录 PA 有效 + 轴比已知/估计」才值得换算朝向；
            # 其余条目（星团/星云/无 PA）保持旧的水平椭圆或虚线圆。
            if (e.dso_type == "galaxy"
                    and dso_position_angle(e) is not None
                    and dso_axis_ratio(e) is not None
                    and dso_axis_ratio_source(e) in (
                        AXIS_RATIO_SOURCE_CATALOG,
                        AXIS_RATIO_SOURCE_ESTIMATED)):
                try:
                    n_ra, n_dec, ea_ra, ea_dec = dso_orientation.basis_offsets(
                        e.ra_deg, e.dec_deg)
                    n_vec = vec_from_radec(n_ra, n_dec)
                    ea_vec = vec_from_radec(ea_ra, ea_dec)
                except Exception as exc:
                    _log.debug("星系朝向基点计算失败，该条退回椭圆: %s", exc)
                    continue
                rot_slots[entry_index] = len(rot_vecs) // 2
                rot_vecs.extend((n_vec, ea_vec))
        if not entries:
            return
        altaz = j2000_to_altaz_many(np.array(vecs, dtype=float), gs, jd)
        az_arr, alt_arr = azalt_from_vec_many(altaz)
        # 地平/视高度门与落屏也批量做，循环里只剩符号与标签。
        mask = np.asarray(alt_arr, dtype=float) >= -0.6
        idx = np.flatnonzero(mask)
        az_k = np.asarray(az_arr, dtype=float)[idx]
        alt_k = np.asarray(alt_arr, dtype=float)[idx]
        alt_draw_k = np.array([self._display_alt_deg(float(a)) for a in alt_k],
                              dtype=float)
        keep = alt_draw_k >= 0.0
        idx = idx[keep]
        az_k, alt_k = az_k[keep], alt_k[keep]
        alt_draw_k = alt_draw_k[keep]
        px_k, py_k = self._sky_to_screen_many(az_k, alt_draw_k)
        # 北点/东点：一次批量赤道->地平 + 一次批量投影，北点同样过显示层折射。
        rot_px: Optional[np.ndarray] = None
        rot_py: Optional[np.ndarray] = None
        if rot_vecs:
            rot_altaz = j2000_to_altaz_many(
                np.array(rot_vecs, dtype=float), gs, jd)
            rot_az, rot_alt = azalt_from_vec_many(rot_altaz)
            rot_alt_draw = np.array(
                [self._display_alt_deg(float(a)) for a in rot_alt], dtype=float)
            rot_px, rot_py = self._sky_to_screen_many(rot_az, rot_alt_draw)
        painter.save()
        for j in range(len(idx)):
            e = entries[int(idx[j])]
            az = float(az_k[j])
            alt = float(alt_k[j])
            alt_draw = float(alt_draw_k[j])
            px, py = float(px_k[j]), float(py_k[j])
            if not (math.isfinite(px) and math.isfinite(py)):
                continue
            pos = QPointF(px, py)
            if not self._on_screen(pos):
                continue
            mag = dso_magnitude(e)
            if mag is None:
                # 星等缺失：不伪造亮度，只按最低可辨符号画类型；卡内写「星等未知」。
                r_star, bright = 1.0, 0.35
            else:
                r_star, bright, _bloom = _stars.star_draw(
                    mag + _stars.extinction_delta_mag(alt, self._extinction_k), self._bortle)
                if r_star <= 0:
                    continue            # 与恒星同一亮度门（看不清的不画）
            r, clamped = self._dso_symbol_geometry(az, alt_draw, dso_size_arcmin(e))
            alpha = int(round(70.0 + 150.0 * bright))
            rotation_deg: Optional[float] = None
            slot = rot_slots.get(int(idx[j]))
            if slot is not None and rot_px is not None and rot_py is not None:
                k = 2 * slot
                rotation_deg = dso_orientation.major_axis_screen_deg(
                    dso_position_angle(e),
                    float(rot_px[k]) - px, float(rot_py[k]) - py,
                    float(rot_px[k + 1]) - px, float(rot_py[k + 1]) - py)
            self._draw_dso_glyph(painter, pos, r, e.dso_type, alpha,
                                 dso_axis_ratio(e), dso_axis_ratio_source(e),
                                 rotation_deg)
            if clamped:
                self._draw_dso_clamp_marker(painter, pos, r, alpha)
            # 小而不亮的条目（1.6px 符号）不挂名，避免宽 FOV 下满屏缩写；
            # 名字仍然可以在信息卡/检索里看到。
            if r >= 2.0 or bright >= 0.5:
                self._queue_label(self.DSO_LABEL_PRIORITY,
                                  QPointF(pos.x() + r + 3.0, pos.y() - r - 2.0),
                                  dso_label_text(e), self._ink(), small=True)
        painter.restore()

    def _draw_dso_glyph(self, painter: QPainter, pos: QPointF, r: float,
                        dso_type: str, alpha: int,
                        axis_ratio: Optional[float] = None,
                        axis_ratio_source: str = AXIS_RATIO_SOURCE_UNKNOWN,
                        rotation_deg: Optional[float] = None) -> None:
        """按类型画不同符号；r 为星表视大小换算出的像素半径。

        形状约定（只用轮廓，不做亮度渐变——本视图没有表面亮度模型）：
          galaxy              椭圆（长轴 = 视大小，短轴 = 真实轴比）；
                              轴比 unknown 时画中性虚线圆，绝不拿 0.55 冒充
          cluster             点状圆环（8 个点围成）
          nebula              虚线菱形
          cluster_nebula      虚线椭圆 + 内部星点（星团+星云复合体）
          double_star         两个实心点（双星）
          supernova_remnant   双同心圆

        星系长轴朝向：``rotation_deg`` 是目录 PA（从北向东量）经本帧投影
        换算出**屏幕**上的角度。屏幕 y 向下，故与 ``QPainter.rotate()``
        同口径——正角顺时针。``None`` = 不旋转（水平椭圆，旧口径）。
        """
        col = self._ink()
        pen = QPen(QColor(col.red(), col.green(), col.blue(), min(255, alpha)), 1)
        painter.save()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(pen)
        if dso_type == "galaxy":
            if axis_ratio_source in (AXIS_RATIO_SOURCE_CATALOG,
                                     AXIS_RATIO_SOURCE_ESTIMATED) \
                    and axis_ratio is not None:
                major = max(1.0, r)
                minor = max(0.7, r * float(axis_ratio))
                if rotation_deg is not None and math.isfinite(rotation_deg):
                    # 绕符号中心旋转后再画椭圆；save/restore 不污染其它符号。
                    painter.save()
                    painter.translate(pos)
                    painter.rotate(float(rotation_deg))
                    painter.drawEllipse(QPointF(0.0, 0.0), major, minor)
                    painter.restore()
                else:
                    painter.drawEllipse(pos, major, minor)
            else:
                # 轴比未知：中性虚线圆（圆率=1），信息卡同时标「轴比未知」。
                # 圆没有长轴，不套 PA，避免伪造朝向。
                pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
                rr = max(1.2, r)
                painter.drawEllipse(pos, rr, rr)
        elif dso_type == "cluster":
            rr = max(1.4, r)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(),
                                           min(255, alpha))))
            for k in range(8):
                th = math.radians(45.0 * k)
                painter.drawEllipse(QPointF(pos.x() + rr * math.cos(th),
                                            pos.y() + rr * math.sin(th)),
                                    1.0, 1.0)
        elif dso_type == "cluster_nebula":
            # 复合体：外侧虚线椭圆（星云）+ 内侧点状环（星团），两型信息都在。
            rr = max(1.6, r)
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.drawEllipse(pos, rr, max(1.0, rr * 0.78))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(),
                                           min(255, alpha))))
            for k in range(6):
                th = math.radians(60.0 * k)
                painter.drawEllipse(QPointF(pos.x() + rr * 0.55 * math.cos(th),
                                            pos.y() + rr * 0.55 * math.sin(th)),
                                    0.9, 0.9)
        elif dso_type == "double_star":
            # 双星：两个实心点，中间留空（与星团点环区分）。
            sep = max(1.4, r * 0.55)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(),
                                           min(255, alpha))))
            for dx in (-sep, sep):
                painter.drawEllipse(QPointF(pos.x() + dx, pos.y()), 1.15, 1.15)
        elif dso_type == "supernova_remnant":
            painter.drawEllipse(pos, max(1.2, r), max(1.2, r))
            if r > 3.0:
                painter.drawEllipse(pos, r * 0.5, r * 0.5)
        else:                               # nebula（及其它类型）→ 虚线菱形
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            rr = max(1.4, r)
            painter.drawPolygon(QPolygonF([QPointF(pos.x(), pos.y() - rr),
                                           QPointF(pos.x() + rr, pos.y()),
                                           QPointF(pos.x(), pos.y() + rr),
                                           QPointF(pos.x() - rr, pos.y())]))
        painter.restore()

    # ------------------------------------------------------------------ #
    # 星座/星官图层（Stellarium 宽 FOV 玩法）
    # ------------------------------------------------------------------ #
    # 数据全部来自 skyengine.constellations.overlay_layers()：
    #   - 每层强制带 system_id / display_name / tag（界面必须标明体系）；
    #   - IAU 88 座 842 段（1 段因 HIP 55203 在 HYG 缺失已丢弃，不补造）；
    #   - 中国星官 31 区域 / 287 个星官，其中 274 个有连线、13 个无连线
    #     如实不画；映射不到 HYG 的星（ra_deg=None）整段跳过，不猜坐标。
    #
    # FOV 分层（连续 alpha，跨阈值不跳变 → 不闪烁）：
    #   区域连线（IAU 骨架 / 三垣二十八宿宿线）：常显（alpha=1）
    #   星官内部细线：拉近浮现（55°→30° 渐显）
    #   座名 / 区域名：拉远浮现（45°→65° 渐显）
    CONSTEL_DETAIL_FOV = (55.0, 30.0)    # (渐显起点, 全显) —— 随 FOV 减小而增
    CONSTEL_LABEL_FOV = (45.0, 65.0)     # 随 FOV 增大而增

    @staticmethod
    def _ramp_up(x: float, x0: float, x1: float) -> float:
        if x1 <= x0:
            return 1.0 if x >= x1 else 0.0
        return max(0.0, min(1.0, (float(x) - x0) / (x1 - x0)))

    def _constellation_layer_alpha(self) -> Tuple[float, float]:
        """(星官内部线 alpha, 区域名 alpha) —— 纯函数，测试可直接断言。

        两条都是 FOV 的连续函数：相邻视场之间只差一点点，不存在
        “到了某个 FOV 突然冒出一整层”的闪烁。
        """
        fov = float(self.view_state.fov_deg)
        lo, hi = self.CONSTEL_DETAIL_FOV
        detail = 1.0 - self._ramp_up(fov, hi, lo)
        label = self._ramp_up(fov, self.CONSTEL_LABEL_FOV[0],
                              self.CONSTEL_LABEL_FOV[1])
        return detail, label

    def _layer_points_full(self, prepared: Dict[str, object], gs, jd):
        """预备几何 -> (本帧点表, 本帧 az 数组, 本帧 alt 数组)。

        点表值：``QPointF`` = 可画；``None`` = 地平以下（视高度 < -6°）、
        投影无定义（相机背后/对跖点）或落在投影有效域之外。**有效性由
        ``projection.validity_mask`` 统一判定**，不再用「坐标是否有限」
        去猜（球极对跖点会给出有限哨兵值）。
        """
        keys = prepared["keys"]
        if len(keys) == 0:
            return {}, None, None
        altaz = j2000_to_altaz_many(prepared["vecs"], gs, jd)
        az, alt = azalt_from_vec_many(altaz)
        alt_draw = np.array([self._display_alt_deg(float(a)) for a in alt],
                            dtype=float)
        rotation = build_view_rotation(self.view_state)
        valid = self.projection.validity_mask(altaz @ rotation.T)
        valid = np.asarray(valid, dtype=bool) & (alt_draw >= -6.0)
        px, py = self._sky_to_screen_many(az, alt_draw)
        points: Dict[object, Optional[QPointF]] = {}
        for i, key in enumerate(keys):
            x, y = float(px[i]), float(py[i])
            if valid[i] and math.isfinite(x) and math.isfinite(y):
                points[key] = QPointF(x, y)
            else:
                points[key] = None
        return points, az, alt

    def _layer_points(self, prepared: Dict[str, object], gs, jd) \
            -> Dict[object, Optional[QPointF]]:
        """预备几何 -> 本帧 {key: QPointF|None}（一次批量投影）。

        单位向量在 `_constellation_prepared` 阶段随拓扑一起缓存：视点与时间
        每帧在变，但恒星几何不变，不再每帧从 RA/Dec 重算一遍向量
        （实测这段重建占本层耗时的一半）。
        """
        points, _az, _alt = self._layer_points_full(prepared, gs, jd)
        return points

    def _constellation_prepared(self, layer) -> Dict[str, object]:
        """按体系预计算折线拓扑与标签锚点，缓存后跨帧复用。

        缓存口径（硬约束）：只按 ``system_id`` 存，切 FOV、开关图层、切换
        体系都**不重建**；``segments()`` / ``all_segments()``（实测 0.26ms/次）
        只在首次准备时调用。屏幕坐标每帧仍要批量投影（视点/时间在变），
        但折线元组**与单位向量**都已就绪，FOV 切换只是对已加载 tuple 做裁剪。

        标签锚点只用数据层 ``xingguan_anchor()``（IAU 用 ``anchor()``），
        视图层不再遍历成员自己找最亮星（避免第二份事实源）。
        """
        sid = layer.system_id
        cached = self._constel_prepared.get(sid)
        if cached is not None:
            return cached
        refs: Dict[object, Tuple[float, float]] = {}
        region_segs: List[Tuple[object, object]] = []
        detail_segs: List[Tuple[object, object]] = []
        labels: List[Tuple[str, object]] = []

        if sid == _constel.SYSTEM_IAU:
            for con in layer.items:
                for sa, sb in con.segments():
                    refs[sa.hyg_id] = (sa.ra_deg, sa.dec_deg)
                    refs[sb.hyg_id] = (sb.ra_deg, sb.dec_deg)
                    region_segs.append((sa.hyg_id, sb.hyg_id))
                anchor = con.anchor()
                if anchor is not None:
                    refs[anchor.hyg_id] = (anchor.ra_deg, anchor.dec_deg)
                    labels.append((con.abbr, anchor.hyg_id))
        elif sid == _constel.SYSTEM_CHINESE:
            seen: Set[Tuple[int, int]] = set()
            for region in layer.items:
                for sa, sb in region.segments():
                    if sa.ra_deg is None or sb.ra_deg is None:
                        continue          # 未映射：整段跳过，不拿空坐标补造
                    refs[sa.hip] = (sa.ra_deg, sa.dec_deg)
                    refs[sb.hip] = (sb.ra_deg, sb.dec_deg)
                    region_segs.append((sa.hip, sb.hip))
                for xg in region.xingguan:
                    for poly in xg.lines:
                        for sa, sb in zip(poly, poly[1:]):
                            if sa.hip is None or sb.hip is None:
                                continue
                            if sa.ra_deg is None or sb.ra_deg is None:
                                continue
                            key = (min(sa.hip, sb.hip), max(sa.hip, sb.hip))
                            if key in seen:
                                continue
                            seen.add(key)
                            refs[sa.hip] = (sa.ra_deg, sa.dec_deg)
                            refs[sb.hip] = (sb.ra_deg, sb.dec_deg)
                            detail_segs.append((sa.hip, sb.hip))
                anchor = _xingguan.xingguan_anchor(region)
                if anchor is not None:     # None 时数据层给原因码，这里如实不画
                    refs[anchor.hip] = (anchor.ra_deg, anchor.dec_deg)
                    labels.append((region.key, anchor.hip))
        else:
            # 文件文化包（日本/印度/北欧/...）：与 IAU、中国走同一套
            # prepared 结构，只是数据来自统一注册表。没有「区域/细节」两层，
            # 全部进 region；星表缺 HIP 的段已在适配层跳过，这里拿到的
            # 每个端点都带坐标。标签用该组在本文化下的名称。
            for item in layer.items:
                for sa, sb in item.segments:
                    refs[sa.hip] = (sa.ra_deg, sa.dec_deg)
                    refs[sb.hip] = (sb.ra_deg, sb.dec_deg)
                    region_segs.append((sa.hip, sb.hip))
                anchor = item.anchor()
                if anchor is not None:
                    refs[anchor.hip] = (anchor.ra_deg, anchor.dec_deg)
                    labels.append((item.display_name, anchor.hip))

        # RA/Dec 是静态几何：这里一次性转成单位向量，避免每帧重算 N 次。
        keys = tuple(refs.keys())
        vecs = np.array([vec_from_radec(float(refs[k][0]), float(refs[k][1]))
                         for k in keys], dtype=float).reshape(-1, 3)

        prepared = {
            "keys": keys,
            "vecs": vecs,
            # 本帧 az/alt 数组与 keys 同序；裁剪时按端点键取回坐标，不再
            # 每帧建一份 key->坐标的字典。
            "index": {k: i for i, k in enumerate(keys)},
            "region": tuple(region_segs),
            "detail": tuple(detail_segs),
            "labels": tuple(labels),
        }
        self._constel_prepared[sid] = prepared
        return prepared

    CONSTEL_CLIP_ITERATIONS = 12
    """跨有效域边界的线段二分次数。

    12 次 ≈ 段长的 2.4e-4：最长星官段 35° 时边界误差 ≤ 0.0085°，在 120°
    视场/900px 下 ≈ 0.06 px；而透视/球极的有效域边界（90°/180° 离轴）
    本来就在画布之外，可见部分由画布边缘决定，边界精度不影响像素。
    """

    def _constel_project(self, az_deg: float, alt_deg: float):
        """裁剪落屏：与绘制端同一条「显示高度（折射）+ 投影」链。"""
        return sky_to_screen(float(az_deg),
                             self._display_alt_deg(float(alt_deg)),
                             self.view_state, self.projection,
                             self._widget_size_tuple())

    def _constel_drawable(self, az_deg: float, alt_deg: float) -> bool:
        """线段点是否可画：地平以上 + 投影有效域内（唯一判据）。"""
        alt_draw = self._display_alt_deg(float(alt_deg))
        if alt_draw < -6.0:
            return False
        return direction_is_drawable(float(az_deg), alt_draw,
                                     self.view_state, self.projection)

    def _constel_path(self, segments, points, prepared, az, alt) -> QPainterPath:
        """已加载折线元组 + 本帧投影点 -> 一个 QPainterPath（一次绘制）。

        两端都可画 → 整段画；两端都不可画 → 跳过；**一端可画** → 用
        ``clip_segment_to_domain`` 裁到有效域边界后在边界处落笔，不再把
        整条线丢掉（参考 aladin-lite 的 SDF 有效性域思路，代码重写）。
        """
        path = QPainterPath()
        if az is None or alt is None:
            return path
        index = prepared.get("index") or {}
        for ka, kb in segments:
            pa = points.get(ka)
            pb = points.get(kb)
            if pa is not None and pb is not None:
                path.moveTo(pa)
                path.lineTo(pb)
                continue
            if pa is None and pb is None:
                continue
            ia = index.get(ka)
            ib = index.get(kb)
            if ia is None or ib is None:
                continue
            # 可画端已经远在画布外：裁出来的段也看不见，省掉二分开销。
            anchor = pa if pa is not None else pb
            if not self._on_screen(anchor, margin=64.0):
                continue
            clipped = clip_segment_to_domain(
                float(az[ia]), float(alt[ia]),
                float(az[ib]), float(alt[ib]),
                drawable=self._constel_drawable,
                project=self._constel_project,
                iterations=self.CONSTEL_CLIP_ITERATIONS,
            )
            if len(clipped) == 2:
                path.moveTo(QPointF(clipped[0][0], clipped[0][1]))
                path.lineTo(QPointF(clipped[1][0], clipped[1][1]))
        return path

    def _draw_constellations(self, painter: QPainter):
        """星座/星官图层：按 FOV 分层浮现 + 座名标签（低于天体名优先级）。

        本函数是唯一的实时渲染实现；``mbdsdr_ai.overlay_asterisms.build_overlay``
        （T08）只是共享数据契约/参考实现，不要为了「统一实现」把它接进热路径
        （每帧约 170 ms，本层同款批量坐标换算约 0.05 ms）；依据见
        ``overlay_asterisms`` 模块文档与 ``tests/test_asterism_overlay_drift.py``。
        """
        if not self._show_constellations:
            return
        systems = tuple(s for s in _constel.system_ids()
                        if s in self._constellation_systems)
        if not systems:
            self._constellation_error = ""
            return
        gs = self._ground_station()
        if gs is None:
            return
        jd = self._current_jd()
        try:
            layers = _constel.overlay_layers(systems)
        except Exception as exc:       # 数据文件损坏/SHA 不符：如实空态，不 crash
            self._constellation_error = type(exc).__name__
            return
        self._constellation_error = ""
        multi = len(layers) > 1
        detail_alpha, label_alpha = self._constellation_layer_alpha()
        night = self._sky_brightness < 0.5

        # 置信度形态：线是自证的，所以"准"与"不准"不能长得一样。
        # 误差超限时**一条线都不画**——画一条偏十几度的线比不画更糟，
        # 用户会记住错的形状（PRD v2 §13.2）。
        confidence, _ratio = self._constellation_confidence()
        if confidence == "none":
            return
        dashed = confidence in ("coarse", "unknown")

        for layer in layers:
            if layer.system_id == _constel.SYSTEM_IAU:
                base_line = QColor(112, 142, 190, 95 if night else 55)
                base_label = QColor(150, 170, 205, 165 if night else 105)
            elif layer.system_id == _constel.SYSTEM_CHINESE:
                # 中国星官：暖色系，与 IAU 蓝灰在视觉上即可区分
                base_line = QColor(196, 150, 96, 105 if night else 60)
                base_label = QColor(214, 176, 122, 175 if night else 115)
            else:
                # 其余文件文化包统一青绿：不按文化各写一条分支，
                # 新增文化包自动获得可辨识配色（alpha 沿用上面两套比例）。
                base_line = QColor(96, 186, 160, 105 if night else 60)
                base_label = QColor(126, 206, 182, 175 if night else 115)

            prepared = self._constellation_prepared(layer)
            points, az_arr, alt_arr = self._layer_points_full(prepared, gs, jd)

            painter.save()
            pen = QPen(base_line, 1)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawPath(self._constel_path(prepared["region"], points,
                                               prepared, az_arr, alt_arr))
            if detail_alpha > 0.0 and prepared["detail"]:
                dcol = QColor(base_line)
                dcol.setAlpha(int(base_line.alpha() * detail_alpha))
                if dcol.alpha() >= 8:
                    dpen = QPen(dcol, 1)
                    if dashed:
                        dpen.setStyle(Qt.PenStyle.DashLine)
                    painter.setPen(dpen)
                    painter.drawPath(
                        self._constel_path(prepared["detail"], points,
                                           prepared, az_arr, alt_arr))
            painter.restore()

            if label_alpha <= 0.0:
                continue
            col = QColor(base_label)
            col.setAlpha(int(base_label.alpha() * label_alpha))
            if col.alpha() < 8:
                continue
            for key, anchor_key in prepared["labels"]:
                pos = points.get(anchor_key)
                if pos is None or not self._on_screen(pos):
                    continue
                if layer.system_id == _constel.SYSTEM_IAU:
                    text = _constel.iau_constellation_label(
                        key, with_system_tag=multi)
                elif layer.system_id == _constel.SYSTEM_CHINESE:
                    text = _xingguan.xingguan_label(
                        key, with_system_tag=multi)
                else:
                    # 文件文化包：key 在 prepared 阶段存的就是 display_name，
                    # 直接使用；多体系同开时按同一语义加体系徽标前缀。
                    text = f"[{layer.tag}] {key}" if multi else key
                self._queue_label(LABEL_PRIORITY_CONSTELLATION,
                                  QPointF(pos.x() + 8, pos.y() - 8),
                                  text, col, small=True)


    def _on_screen(self, pos: Optional[QPointF], margin: float = 4.0) -> bool:
        # None = 相机背后/投影失败（见 _sky_to_screen_finite）：没有位置就不可见。
        if pos is None:
            return False
        return (-margin <= pos.x() <= self.width() + margin
                and -margin <= pos.y() <= self.height() + margin)

    def set_refraction_params(self, pressure_hpa: Optional[float] = None,
                              temperature_c: Optional[float] = None,
                              enabled: Optional[bool] = None) -> None:
        """覆盖显示层折射口径（气压 hPa / 温度 °C / 总开关）。"""
        if pressure_hpa is not None:
            self._refraction_pressure_hpa = float(pressure_hpa)
        if temperature_c is not None:
            self._refraction_temperature_c = float(temperature_c)
        if enabled is not None:
            self._refraction_enabled = bool(enabled)
        self.update()

    def set_bortle(self, level: int) -> None:
        """设置 Bortle 光害等级（1=极暗乡村 … 9=市中心），越界夹到 1–9。

        这是**唯一**公开写入 ``_bortle`` 的入口（设置面板/持久化都走它，
        不允许外部直接改私有属性）。下一帧 ``_star_selection`` 会用新等级
        重算可见星与极限星等，因此调用后立即生效；不改观测站/图层，不写盘。
        """
        try:
            lv = int(level)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Bortle 等级必须是整数：{level!r}") from exc
        self._bortle = max(1, min(9, lv))
        self.update()

    def set_extinction(self, k: float) -> float:
        """设置大气消光系数 k（星等/airmass），返回实际生效值。

        这是**唯一**公开写入 ``_extinction_k`` 的入口。消光按每颗星各自仰角
        Δm = k/sin(alt) 逐星叠加，与 Bortle 无关：Bortle 只决定天顶极限星等。
        下一帧星表选择与绘制都会用新 k，调用后立即生效；不改观测站/图层。

        取值域 ``[EXTINCTION_K_MIN, EXTINCTION_K_MAX]``（默认 0.2）：越界**夹住**
        而不是报错（设置面板滑杆/持久化可能送来边界外的旧值），返回夹取后的
        实际值供调用方回显。非数字/非有限数仍拒绝——那是调用方错误，不猜。
        """
        try:
            kv = float(k)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"消光系数必须是数字：{k!r}") from exc
        if not math.isfinite(kv):
            raise ValueError(f"消光系数必须是有限数：{k!r}")
        self._extinction_k = max(EXTINCTION_K_MIN, min(EXTINCTION_K_MAX, kv))
        self.update()
        return self._extinction_k

    # 兼容设置线的既有调用名（config_schema 消费点写的是 set_extinction_k）。
    # 两个名字写同一个状态、走同一条夹取逻辑，不形成第二套入口。
    set_extinction_k = set_extinction

    # -- 星座/星官图层开关（每套体系可单独开关） --------------------------
    def set_constellation_layer_visible(self, system_id: str,
                                        visible: bool) -> None:
        """单独开关一套天空文化体系；未知 system_id 直接报错，不静默忽略。"""
        ids = _constel.system_ids()
        if system_id not in ids:
            raise KeyError(f"未知天空文化体系: {system_id!r}")
        if visible:
            self._constellation_systems.add(system_id)
        else:
            self._constellation_systems.discard(system_id)
        self.update()

    def set_constellation_systems(self, systems) -> None:
        """一次设定打开的体系集合（顺序无关；空集合=整层关闭）。"""
        ids = set(_constel.system_ids())
        wanted = set(systems or ())
        unknown = wanted - ids
        if unknown:
            raise KeyError(f"未知天空文化体系: {sorted(unknown)!r}")
        self._constellation_systems = wanted
        self.update()

    def set_chinese_layer(self, visible: bool) -> None:
        """开关中国星官体系（保留 IAU 现状，不把另一套一起关掉）。"""
        systems = set(self.constellation_systems())
        if visible:
            systems.add(_constel.SYSTEM_CHINESE)
        else:
            systems.discard(_constel.SYSTEM_CHINESE)
        self.set_constellation_systems(systems)
        if not getattr(self, "_chinese_emit_guard", False):
            self._chinese_emit_guard = True
            try:
                self.chinese_layer_changed.emit(bool(visible))
            finally:
                self._chinese_emit_guard = False

    def chinese_layer_visible(self) -> bool:
        """中国星官是否在显示（测试与状态卡用，不另存一份状态）。"""
        return _constel.SYSTEM_CHINESE in self.constellation_systems()

    def _require_station_for_search(self) -> bool:
        """搜索跳转需要地面站算方位；没有就明确提示，不静默 return。"""
        if self._ground_station() is not None:
            return True
        self._camera_notice = (
            "未设置观测地点：无法计算方位（点浮层「📍 地点」，或 设置 → 天文观测 → 观测地点纬度/经度）")
        self._camera_notice_until = time.time() + 6.0
        self.update()
        return False

    def constellation_systems(self) -> Tuple[str, ...]:
        """当前打开的体系（按数据层固定顺序，便于状态卡与测试）。"""
        return tuple(s for s in _constel.system_ids()
                     if s in self._constellation_systems)

    def constellation_systems_text(self) -> str:
        """状态卡用体系徽标：单开给 tag，双开写「IAU + 中国星官」。

        徽标只说明"开了哪层"，不改口径；后面按当前画面追加状态后缀
        （误差超限/虚线/数据不全），让卡片与画布说同一句话。
        """
        ids = self.constellation_systems()
        if not ids:
            return "关闭"
        if self._constellation_error:
            return f"数据不可用: {self._constellation_error}"
        tags = []
        for sid in ids:
            try:
                tags.append(str(_constel.system_info(sid).get("tag", sid)))
            except Exception as exc:
                _log.debug("星座系统名读取失败，标签退回 id %s: %s", sid, exc)
                tags.append(sid)
        return " + ".join(tags) + self._constellation_status_suffix()

    # -- 天空文化右键菜单（视图内直接开关，不经过主窗口） ------------------
    CULTURE_MENU_TITLE = "天空文化"
    CULTURE_CLOSE_ALL_TEXT = "关闭全部天空文化"

    def _build_culture_menu(self, parent=None) -> QMenu:
        """构建「天空文化」菜单：每套体系一个勾选项 + 一键关闭全部。

        菜单项跟随 ``_constel.system_ids()``，不写死文化清单。构建本身不改
        视图状态（勾选只是当前状态的镜像）：只有 action 被触发才写入。
        返回的菜单由调用方持有并 exec。
        """
        menu = QMenu(self if parent is None else parent)
        menu.setTitle(self.CULTURE_MENU_TITLE)
        enabled = set(self.constellation_systems())
        for sid in _constel.system_ids():
            info = _constel.system_info(sid)
            label = str(info.get("display_name_zh") or sid)
            tag = str(info.get("tag") or sid)
            act = menu.addAction(f"{label}（{tag}）")
            act.setCheckable(True)
            act.setChecked(sid in enabled)
            act.setData(sid)
            act.triggered.connect(
                lambda _checked=False, _a=act: self._on_culture_action(_a))
        close_all = menu.addAction(self.CULTURE_CLOSE_ALL_TEXT)
        close_all.triggered.connect(
            lambda _checked=False, _m=menu: self._close_all_cultures(_m))
        menu.aboutToShow.connect(
            lambda _m=menu: self._sync_culture_menu(_m))
        return menu

    def _sync_culture_menu(self, menu: QMenu) -> None:
        """把菜单勾选状态对齐到视图当前打开的体系集合。"""
        enabled = set(self.constellation_systems())
        for act in menu.actions():
            sid = act.data()
            if isinstance(sid, str):
                act.setChecked(sid in enabled)

    def _on_culture_action(self, action: QAction) -> None:
        """菜单项触发：按 action 当前勾选态开关对应文化体系。"""
        sid = action.data()
        if not isinstance(sid, str):
            return
        self.set_constellation_layer_visible(sid, action.isChecked())
        # 让勾选以视图状态为准（未知体系等异常不会留下假勾选）
        action.setChecked(sid in self.constellation_systems())

    def _close_all_cultures(self, menu: Optional[QMenu] = None) -> None:
        """清空全部天空文化并刷新（图层整体回到"关闭"）。"""
        self.set_constellation_systems(())
        if menu is not None:
            for act in menu.actions():
                if isinstance(act.data(), str):
                    act.setChecked(False)

    def contextMenuEvent(self, event) -> None:
        """右键在鼠标位置弹出天空文化菜单；其它鼠标事件不在此改变。"""
        menu = self._build_culture_menu()
        try:
            pos = event.globalPos() if hasattr(event, "globalPos") else \
                self.mapToGlobal(event.pos())
            menu.exec(pos)
        finally:
            menu.deleteLater()

    def _constellation_status_suffix(self) -> str:
        """状态卡后缀：画面当前实际形态（至多一条精度措辞 + 数据不全）。

        未绑定 / 用户已接管时返回空串——那是"看天"语义，星表几何本身精确，
        徽标必须与改动前逐字相同。已绑定时只复用 ``_constellation_confidence``
        的档位与既有阈值常量，不新造第二套判定。
        """
        binding = self.pointing_binding
        if binding is None or not binding.get("still_bound"):
            return ""

        confidence, _ratio = self._constellation_confidence()
        parts: List[str] = []
        if confidence == "none":
            unc = float(binding["uncertainty_deg"])
            parts.append(f"未画线(误差 {unc:.2f}° 超限)")
        elif confidence == "unknown":
            parts.append("虚线(未自报误差)")
        elif confidence == "coarse":
            unc = float(binding["uncertainty_deg"])
            parts.append(f"虚线(误差 {unc:.2f}°)")

        if self.chinese_layer_visible():
            n = _incomplete_asterism_count()
            if n > 0:
                parts.append(f"数据不全 {n} 官")

        if not parts:
            return ""
        return " · " + " · ".join(parts)

    def _display_alt_deg(self, geom_alt_deg: float) -> float:
        """天球对象（恒星/DSO/行星/太阳/月亮）绘制与读数用的**视高度**。

        卫星/过境/天线/热力图/GNSS 是"指向/跟踪"数据，仍用几何高度，
        读数处显式标「几何」——不让同一个数字混用两套口径。
        """
        if not self._refraction_enabled:
            return float(geom_alt_deg)
        return display_apparent_alt_deg(
            float(geom_alt_deg), self._refraction_pressure_hpa,
            self._refraction_temperature_c)

    def _display_alt_many(self, geom_alt_deg) -> np.ndarray:
        """`_display_alt_deg` 的批量版（同一开关、气压与温度口径）。"""
        arr = np.asarray(geom_alt_deg, dtype=float).reshape(-1)
        if not self._refraction_enabled:
            return arr
        return display_apparent_alt_many(
            arr, self._refraction_pressure_hpa, self._refraction_temperature_c)

    def _format_alt_pair(self, geom_alt_deg: float, compact: bool = False,
                         digits: int = 1) -> str:
        """按本视图的折射口径输出「几何/视」双标注。"""
        if not self._refraction_enabled:
            return (f"{ALT_FRAME_GEOMETRIC} "
                    f"{format_angle_deg(geom_alt_deg, digits=digits)}")
        return format_alt_pair(geom_alt_deg, self._refraction_pressure_hpa,
                               self._refraction_temperature_c,
                               digits=digits, compact=compact)

    def _sun_alt_deg(self) -> Optional[float]:
        """太阳高度（历表未就绪时 None，不拿默认值冒充）。"""
        sun = self._sun
        if not sun:
            return None
        alt = sun.get("alt")
        if alt is None:
            return None
        try:
            return float(alt)
        except (TypeError, ValueError):
            return None

    def _stars_hidden_by_daylight(self) -> bool:
        """恒星是否因白天整层隐藏（绘制层与拾取层共用同一条判据）。

        示例/预览位置额外一条保守门：太阳历表没就绪时不猜天色。否则
        ``stars_hidden_by_daylight(None)`` 会按"无法断言是白天"放行，
        正午也能铺出一片星空——那是假信息，宁可不画。
        """
        alt = self._sun_alt_deg()
        if alt is None and self._site_note:
            return True
        return stars_hidden_by_daylight(alt)

    def _queue_label(self, priority: float, pos: QPointF, text: str,
                     color: QColor, small: bool = False) -> None:
        """登记单行天体标签（本帧末尾统一避让后绘制）。

        优先级越小越优先（可读性裁决，越"用户正在用的"越靠前）：
          0.0  月亮/行星 —— 本视图的观测主体，名字丢了最可惜
          0.5  卫星/信号/干扰/GNSS PRN —— 操作对象，块内含仰角方位或频率
          1.0  星座名 —— 宽 FOV 下的导航骨架
          1.5  深空天体名 —— 比座名更"点状"，但比星名更需要主动找
          2.0+ 星名（2 + 星等，亮星先占位）
        """
        self._queue_label_block(priority, pos, [(str(text), bool(small), 0.0)],
                                color)

    def _queue_label_block(self, priority: float, pos: QPointF,
                           lines: List[Tuple[str, bool, float]],
                           color: QColor) -> None:
        """登记多行标签块（整块一起避让：同一卫星的 3 行不会被各自拆掉）。"""
        if not lines:
            return
        self._label_items.append((float(priority), QPointF(pos),
                                  [(str(t), bool(s), float(dy))
                                   for t, s, dy in lines], QColor(color)))

    def _flush_labels(self, painter: QPainter) -> None:
        """本帧标签统一绘制：按优先级做二维碰撞剔除（label_boxes_keep）。

        块的外接框 = 所有行的并集，因此块内各行永远同进同退。

        淡入（S6(b)）：身份 = 各行文本（同一卫星三行算一块）。新出现的标签
        从 0 起按 150 ms 抬到 1，避免平移/缩放时名字「啪」地跳出。**首帧不打
        动画**（视图刚建好时全部按 1.0 起），否则截图类用例会撞上中间态。
        只做淡入不做淡出：淡出得按旧位置继续画，而本视图标签是逐帧重排的，
        鬼影会和新的避让结果叠字——那正是这层要防的事，所以消失保持即时。
        """
        items = self._label_items
        self._label_items = []
        if not self._show_labels:
            # 标签层关掉：本帧排队的标签直接丢弃（不清空会让下一帧把旧标签
            # 重新吐出来，变成"关了还在"），淡入状态一并清掉。
            _label_fade_forget(self)
            return
        st = _label_fade_state(self)
        now = time.monotonic()
        dt = 0.0 if st["t"] is None else max(0.0, now - float(st["t"]))
        first = st["t"] is None
        st["t"] = now
        if not items:
            st["alpha"].clear()
            return
        # 先按档限流（每档只留 N 条），再做二维避让。限流先于避让：否则远处
        # 座名会先占掉像素位，把近处名字挤没。宽 FOV 改用屏幕分桶摊开名额
        # （否则 24 条名额会被中心一圈吃光，中心挤、边缘空）。
        fov = float(getattr(self.view_state, "fov_deg", 0.0) or 0.0)
        w, h = float(self.width()), float(self.height())
        kept = label_tier_keep(
            items, w / 2.0, h / 2.0,
            bounds=(0.0, 0.0, w, h),
            spread=fov >= LABEL_SPREAD_MIN_FOV_DEG)
        items = [items[i] for i in kept]
        fonts = {False: self._font, True: self._gnss_label_font}
        metrics = {k: QFontMetrics(f) for k, f in fonts.items()}
        boxes: List[Tuple[float, float, float, float, float]] = []
        for prio, pos, lines, _color in items:
            x0 = y0 = float("inf")
            x1 = y1 = float("-inf")
            for text, small, dy in lines:
                fm = metrics[small]
                x0 = min(x0, pos.x())
                x1 = max(x1, pos.x() + fm.horizontalAdvance(text))
                y0 = min(y0, pos.y() + dy - fm.ascent())
                y1 = max(y1, pos.y() + dy + fm.descent())
            boxes.append((prio, float(x0), float(y0), float(x1), float(y1)))
        painter.save()
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        drawn = set()
        for i in (label_boxes_keep(boxes) if boxes else []):
            _prio, pos, lines, color = items[i]
            key = tuple(t for t, _s, _dy in lines)
            drawn.add(key)
            prev = st["alpha"].get(key)
            base = 0.0 if prev is None else float(prev)
            alpha = 1.0 if (prev is None and first) \
                else min(1.0, base + dt / LABEL_FADE_S)
            st["alpha"][key] = alpha
            _paint_label_block(painter, fonts, pos, lines, color, alpha)
        # 消失即清态（不做淡出：鬼影会和新的避让结果叠字，见方法说明）
        for key in [k for k in st["alpha"] if k not in drawn]:
            st["alpha"].pop(key, None)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 几何地平线 (alt=0)：与地景剪影无关的唯一地平基准
    # ------------------------------------------------------------------ #
    def _draw_horizon_line(self, painter: QPainter):
        """严格 alt=0 地平圈。画在地景之前（山脊可盖住它，但不改变基准）。

        地景剪影是**装饰性示意**（固定噪声轮廓，不是实测地形，也不参与
        拾取/遮挡判定）；地平基准始终是这条线，不随剪影起伏移动。
        """
        _t = tokens()
        col = QColor(_t.COLORS["gray_400"])
        # 深夜淡化：地平基准线在白天要看得清（对照太阳高度/地景），但天文夜
        # 里一条 110 alpha 的灰线横贯全屏，会把"满天星"割成上下两半。
        col.setAlpha(110 if self._sky_brightness >= 0.5 else 58)
        painter.save()
        painter.setPen(QPen(col, 1))
        path = QPainterPath()
        first = True
        az_seq = np.arange(0, 361, 2, dtype=float)
        for pos in self._screen_points_many(
                az_seq, np.full_like(az_seq, HORIZON_ALT_DEG)):
            if not self._on_screen(pos):
                first = True
                continue
            if first:
                path.moveTo(pos); first = False
            else:
                path.lineTo(pos)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 地景：暮光辉光带 + 三层剪影（远山/树/平顶房屋，由远及近涂黑）
    # ------------------------------------------------------------------ #
    def _draw_landscape(self, painter: QPainter):
        # 地景整体不透明度：紧 fov 淡出防糊 + 俯视地下渐隐一半（SWE §1）。
        # ≤~0 直接整层跳过，省掉轮廓计算。
        alpha = _landscape_alpha(self.view_state.fov_deg,
                                 self.view_state.center_alt)
        if alpha <= 0.003:
            return
        # 地平线基准（alt=0 采样中位 y）：辉光带与剪影轮廓都以它为锚。
        az_seq = np.arange(0, 361, 6, dtype=float)
        pts = self._screen_points_many(az_seq, np.zeros_like(az_seq))
        on = [p for p in pts if self._on_screen(p)]
        if not on:
            return
        ys = sorted(p.y() for p in on)
        horizon_y = ys[len(ys) // 2]

        _t = tokens()
        night = self._sky_brightness < 0.5

        painter.save()
        painter.setOpacity(alpha)

        # 近地平增亮已上移为独立的等仰角雾带 `_draw_horizon_haze`（画在剪影
        # 之后、按 0–18° 分带，任何 fov 下形状都对）。旧实现按像素高度画在
        # 剪影**之前**，紧 fov 下会糊成一条灰墙，且白天完全没有。

        layer_cols = ((None if not night else "ground_far_night"),
                      (None if not night else "ground_mid_night"),
                      (None if not night else "ground_near_night"))
        painter.setPen(Qt.NoPen)
        # 地景轮廓与视角无关（只取决于固定 seed 的噪声），按层缓存一次：
        # 每帧重算是 3 层 × 121 个方位 × 3 octaves 的纯 Python 调用，
        # 实测占掉单帧约 6 ms——天空本身不动，这份计算没有理由每帧重做。
        cache = getattr(self, "_land_edge_cache", None)
        if cache is None or len(cache) != len(_LANDSCAPE_LAYERS):
            cache = []
            for (seed, base, amp, lat, octaves, quant) in _LANDSCAPE_LAYERS:
                az_seq = np.arange(0, 361, 3, dtype=float)
                cache.append((az_seq, np.array([
                    _landscape_layer_profile(
                        float(az), seed=seed, base_alt=base, amp_alt=amp,
                        lattice_deg=lat, octaves=octaves, quant_deg=quant)
                    for az in az_seq], dtype=float)))
            self._land_edge_cache = cache
        for idx, (seed, base, amp, lat, octaves, quant) in enumerate(_LANDSCAPE_LAYERS):
            key = layer_cols[idx]
            col = (QColor(_t.COLORS["ground_shadow_day"]) if key is None
                   else QColor(_t.COLORS[key]))
            # 每层从地平线向下回到本色：纯色填充在深色天空下看不出起伏，
            # 像"地平线以下贴了一块黑板"；纵向轻微渐亮给出"地"的纵深。
            # 终点必须落在 tokens 原色上——测试 _is_ground 按色表 ±2 判定
            # "这一条像素是地景不是天空"，把底部压到 darker(190) 会让判据
            # 失效（而且底部变成纯黑洞，本来也不好看）。
            grad = QLinearGradient(0.0, float(horizon_y),
                                   0.0, float(max(horizon_y + 1.0,
                                                  self.height())))
            grad.setColorAt(0.0, col.lighter(135))
            grad.setColorAt(1.0, col)
            painter.setBrush(QBrush(grad))
            path = QPainterPath()
            edge: List[QPointF] = []
            az_seq, alt_seq = cache[idx]
            for p in self._screen_points_many(az_seq, alt_seq):
                if self._on_screen(p):
                    edge.append(p)
            if not edge:
                continue
            # 从屏缘起笔/收笔，避免闭合边斜穿画面；断段（视界外的方位）
            # 以等高弦相连——恰落在地平线上。
            path.moveTo(0.0, edge[0].y())
            for p in edge:
                path.lineTo(p.x(), p.y())
            path.lineTo(self.width(), edge[-1].y())
            path.lineTo(self.width(), self.height())
            path.lineTo(0.0, self.height())
            path.closeSubpath()
            painter.drawPath(path)
        painter.restore()

    #: 近地平雾带的仰角分带（度）与逐带透明度系数（相对峰值）。
    #: 上界 18° 与 Stellarium 的 fog 覆盖范围（约 -3°..+17°）对齐；我们只画
    #: alt≥0，以下部分本来就被地面/剪影盖住。
    _HAZE_BANDS = ((0.0, 2.0), (2.0, 4.0), (4.0, 6.0),
                   (6.0, 9.0), (9.0, 13.0), (13.0, 18.0))
    _HAZE_FALLOFF = (0.55, 0.42, 0.30, 0.20, 0.12, 0.06)

    def _draw_horizon_haze(self, painter: QPainter) -> None:
        """地平上方 0–18° 的柔和光带（加法混合，Stellarium fog 的等价物）。

        为什么按等仰角分带而不是按像素高度：紧 fov 下「窗口高的 14%」可能
        只有几度，旧夜光带会糊成一块灰墙；等仰角带在任何视角下形状都对，
        全天模式下还会自然连成整圈。亮度保持克制（白天峰值 alpha≈45、
        深夜≈6 的暖灰底光），避免重蹈「固定 alpha=170 灰墙」的覆辙。

        逐段四边形而不是整圈路径：相机背后的方位会返回 NaN/超屏坐标，
        整圈 QPainterPath 会斜穿画面；四个角都在屏内（`_on_screen`）才画。
        """
        if not self._show_atmosphere:
            return
        b = max(0.0, min(1.0, float(self._sky_brightness)))
        sun_alt = self._sun["alt"] if self._sun else None
        twi = 0.0
        if sun_alt is not None:
            try:
                twi = _smoothstep(-18.0, -2.0, float(sun_alt))
            except (TypeError, ValueError):
                twi = 0.0
        # 没有太阳数据时也按昼夜给雾：白天（b=1）不该比夜里还干净。
        bright = max(twi, b * 0.55)
        peak = 10.0 + 62.0 * bright
        horizon = QColor(_twilight_stops(b)[-1][1])
        night = QColor(tokens().COLORS["sky_night_glow"])
        k = 0.55 * (1.0 - b)          # 越夜越偏向暖灰光害
        base = QColor(
            int(round(horizon.red() * (1.0 - k) + night.red() * k)),
            int(round(horizon.green() * (1.0 - k) + night.green() * k)),
            int(round(horizon.blue() * (1.0 - k) + night.blue() * k)))
        az_seq = np.arange(0.0, 360.5, 6.0, dtype=float)
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setCompositionMode(QPainter.CompositionMode_Plus)
        for (lo, hi), fac in zip(self._HAZE_BANDS, self._HAZE_FALLOFF):
            alpha = int(round(peak * fac))
            if alpha <= 0:
                continue
            col = QColor(base)
            col.setAlpha(min(255, alpha))
            painter.setBrush(QBrush(col))
            bottom = self._screen_points_many(az_seq, np.full_like(az_seq, lo))
            top = self._screen_points_many(az_seq, np.full_like(az_seq, hi))
            for i in range(len(az_seq) - 1):
                quad = [bottom[i], bottom[i + 1], top[i + 1], top[i]]
                if all(self._on_screen(p) for p in quad):
                    painter.drawPolygon(QPolygonF(quad))
        painter.restore()

    # ------------------------------------------------------------------ #
    # 方位网格 (等方位射线 + 等高圈), lines.c azimuthal
    # ------------------------------------------------------------------ #
    def _draw_az_grid(self, painter: QPainter):
        painter.save()
        grid_col = QColor(88, 92, 99, 90)  # gray_400 带 alpha
        painter.setPen(QPen(grid_col, 1, Qt.DashLine))
        # 全部射线与等高圈合成**一个** QPainterPath 再一次性 drawPath：
        # 逐段 drawPath 是 15 次独立的描边提交（每帧约 0.8 ms/次），
        # 同色同笔宽的线没有任何理由分开提交。
        path = QPainterPath()
        # 等方位射线 (每 30°), 从地平 alt=0 向天顶采样。
        # 不采到 alt=90：12 条射线全在天顶汇成一点，而默认视线正是天顶
        # （ViewState.center_alt=90），放大后就是"12 条线在正中扎成一朵"。
        # 极点留空 6°，网格仍完整，且不会和视线中心叠出假十字。
        n_alt = 21
        alt_km = np.linspace(0.0, 84.0, n_alt)
        ray_az = np.repeat(np.arange(0, 360, 30, dtype=float), n_alt)
        ray_alt = np.tile(alt_km, 12)
        ray_pts = self._screen_points_many(ray_az, ray_alt)
        for i in range(12):
            first = True
            for p in ray_pts[i * n_alt:(i + 1) * n_alt]:
                if not self._on_screen(p):
                    first = True
                    continue
                if first:
                    path.moveTo(p); first = False
                else:
                    path.lineTo(p)
        # 等高圈 (alt = 0,30,60)
        ring_az = np.tile(np.arange(0, 361, 4, dtype=float), 3)
        ring_alt = np.repeat(np.array([0.0, 30.0, 60.0]), 91)
        ring_pts = self._screen_points_many(ring_az, ring_alt)
        for i in range(3):
            first = True
            for p in ring_pts[i * 91:(i + 1) * 91]:
                if not self._on_screen(p):
                    first = True
                    continue
                if first:
                    path.moveTo(p); first = False
                else:
                    path.lineTo(p)
        painter.drawPath(path)
        painter.restore()

    # ------------------------------------------------------------------ #
    # 赤道网格 (RA 时圈 + 赤纬圈), lines.c equatorial
    # ------------------------------------------------------------------ #
    def _draw_eq_grid(self, painter: QPainter):
        """赤道网格（RA 时圈 + 赤纬圈）。

        W80：整环一次批量变换。旧版逐点 ``j2000_to_altaz`` + ``azalt_from_vec``，
        每帧 6×25 + 12×17 = 354 次 Python 调用，每次都重建岁差/章动/地平矩阵；
        改成每环一次 ``j2000_to_altaz_many`` + ``azalt_from_vec_many``（共 18 次）。
        绘制语义逐点不变：出画即断线（first=True），与旧版一致。
        用视高度绘制（与恒星同帧），否则地平附近网格与星点错开约 0.5°。
        """
        gs = self._ground_station()
        if gs is None:
            return
        jd = self._current_jd()
        painter.save()
        grid_col = QColor(88, 92, 99, 70)  # gray_400 带 alpha（赤道网格）
        painter.setPen(QPen(grid_col, 1, Qt.DotLine))

        def _ring_path(ras_deg, decs_deg):
            try:
                vecs = np.array([vec_from_radec(float(ra), float(dec))
                                 for ra, dec in zip(ras_deg, decs_deg)], dtype=float)
                altaz = j2000_to_altaz_many(vecs, gs, jd)
                azs, alts = azalt_from_vec_many(altaz)
            except Exception as exc:
                _log.debug("赤道网格环投影失败，本环不画: %s", exc)
                return None
            path = QPainterPath()
            first = True
            for az, alt in zip(azs, alts):
                p = self._sky_to_screen_finite(float(az),
                                               self._display_alt_deg(float(alt)))
                if p is None or not self._on_screen(p):
                    # None = 视轴背面。_sky_to_screen 会在背后兜到中心，
                    # 于是星座连线会「凭空拉一根线到屏幕正中」。
                    first = True
                    continue
                if first:
                    path.moveTo(p); first = False
                else:
                    path.lineTo(p)
            return path

        # 赤纬圈: 每 30°, RA 扫一圈
        for dec in range(-60, 91, 30):
            path = _ring_path([rah * 15.0 for rah in range(0, 25)],
                              [float(dec)] * 25)
            if path is not None:
                painter.drawPath(path)
        # RA 时圈: 每 2h, dec 扫一圈
        for rah in range(0, 24, 2):
            path = _ring_path([float(rah * 15.0)] * 17,
                              list(range(-80, 81, 10)))
            if path is not None:
                painter.drawPath(path)
        painter.restore()

    def _draw_camera_hud(self, painter: QPainter):
        """两个环的常驻状态 + 诚实通知（3-4s 淡出）。

        摄像机锁定（视角）与调谐跟踪（多普勒/频率）语义独立；只要有一个
        在跑就成对显示，另一个必须明说「未锁定 / 未开启」，避免看起来
        两个都在跑。外部停跟踪/快转直贴等事件写进通知行。
        """
        lines = self.loop_state_lines()
        now = time.time()
        notice_live = self._camera_notice and now < self._camera_notice_until
        track_notice_live = self._track_notice and now < self._track_notice_until
        if not lines and not notice_live and not track_notice_live:
            return
        painter.save()
        _t = tokens()
        f = QFont(self._font)
        f.setPointSize(9)
        painter.setFont(f)
        y = 40.0
        for line in lines:
            painter.setPen(QColor(_t.COLORS["accent"]))
            painter.drawText(QPointF(14.0, y), line)
            y += 18.0
        if notice_live:
            painter.setPen(QColor(_t.COLORS["danger"]))
            painter.drawText(QPointF(14.0, y), str(self._camera_notice))
            y += 18.0
        if track_notice_live:
            painter.setPen(QColor(_t.COLORS["danger"]))
            painter.drawText(QPointF(14.0, y), str(self._track_notice))
        painter.restore()

    def set_hud_avoid_rect(self, rect: Optional[QRectF]) -> None:
        """声明一块被宿主浮层占用的区域（视图坐标）；None = 无占用。

        只影响右下 ⊖⊕ FOV 控件的位置：与之相交时整体左移到浮层左侧，
        避免"画在浮层底下、点也点不到"（窄窗 + 底部频谱条时实测发生）。
        """
        new = QRectF(rect) if rect is not None else None
        if new == self._hud_avoid_rect:
            return
        self._hud_avoid_rect = new
        self.update()

    def _draw_fov_control(self, painter: QPainter):
        """右下角 ⊖ ⊕ FOV 步进控件 (Stellarium 底部 FOV 条的精简版)。

        与滚轮同一缩放律 (view_state.zoom ±1 步)，夹在 min_fov..max_fov。
        命中区暴露给 mousePressEvent 的 _hud_hit。

        中间两行：上「视野：整片天/拉近看」（人话状态），下「120.0°」
        （精确读数）。此前底边角标另画一遍「视野：…」，与控件矩形几乎
        完全重合，实拍是文字压在按钮上的乱码 —— 同一角落只留一处。
        """
        painter.save()
        _t = tokens()
        btn = 26.0
        btn_h = 34.0
        gap = 6.0
        label_w = 88.0
        total = btn * 2 + gap * 2 + label_w
        x0 = float(self.width()) - total - 12.0
        y0 = float(self.height()) - btn_h - 12.0
        # 宿主浮层（星象仪按钮条）压到右下角时整组左移：宁可离开默认角落，
        # 也不能画在别人的按钮底下——那里既看不清也点不到。
        avoid = self._hud_avoid_rect
        if avoid is not None and QRectF(x0, y0, total, btn_h).intersects(avoid):
            x0 = max(8.0, avoid.left() - total - 8.0)
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(220)
        border = QColor(_t.COLORS["gray_400"])
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(border, 1))

        self._fov_minus_rect = QRectF(x0, y0, btn, btn_h)
        self._fov_plus_rect = QRectF(x0 + btn + gap * 2 + label_w, y0,
                                     btn, btn_h)
        for r in (self._fov_minus_rect, self._fov_plus_rect):
            painter.drawRoundedRect(r, 4, 4)

        f = QFont(self._font)
        f.setBold(True)
        # 用「−/+」而不是「⊖/⊕」：两个带圈数学符号在 Windows 上会落到
        # 不同回退字体（一个圆、一个方），同组按钮字形不统一还偏小。
        f.setPointSize(f.pointSize() + 2)
        painter.setFont(f)
        painter.setPen(QColor(_t.COLORS["gray_100"]))
        painter.drawText(self._fov_minus_rect, Qt.AlignCenter, "\u2212")
        painter.drawText(self._fov_plus_rect, Qt.AlignCenter, "+")

        mode = QFont(self._font)
        mode.setPointSize(9)
        painter.setFont(mode)
        painter.setPen(QColor(_t.COLORS["gray_100"]))
        view = "视野：整片天" if self._all_sky_active else "视野：拉近看"
        painter.drawText(QRectF(x0 + btn + gap, y0 + 2.0, label_w, 16.0),
                         int(Qt.AlignCenter), view)
        angle = QFont(self._mono_font)
        angle.setPointSize(8)
        painter.setFont(angle)
        # 读数直接画在天光渐变上（FOV 组只有两个按钮有底，中间标签无底），
        # 固定 gray_300 夜里 1.65–3.19:1、白天地平 5.00:1 但天顶只有
        # 1.18:1，两头必有一头看不清。用本文件既有的昼夜自适应墨色
        # （夜 gray_100 7.35:1 / 昼 sky_day_ink 7.77:1）。
        painter.setPen(self._ink())
        painter.drawText(QRectF(x0 + btn + gap, y0 + 17.0, label_w, 15.0),
                         int(Qt.AlignCenter),
                         format_angle_deg(self.view_state.fov_deg, digits=1))
        painter.restore()

    def _draw_grid(self, painter: QPainter):
        """兼容旧接口: 方位网格已由 _draw_az_grid (透视) 实现。"""
        self._draw_az_grid(painter)

    def _compass_dim_ink(self) -> QColor:
        """罗盘非主方位数字：在既有 gray_200 / card_1 里取对当前天光更清楚的一个。

        这圈数字贴在**地平**（alt 1.3–2.0°），压在暮光渐变最亮的一段：
        固定 gray_300 对夜地平只有 1.65:1、对白天地平 5.00 但白天更暗的
        天顶 2.44，两个固定值都有一头看不清。两个既有值极性相反（浅墨/
        深墨），不能像 _ink() 那样按亮度插值（中点必与天光同色），所以按
        「对当前地平渐变色谁更清楚」二选一：夜侧 gray_200、昼侧 card_1。
        不新增色值，也不用拍脑袋的亮度阈值。
        """
        _t = tokens()
        night = QColor(_t.COLORS["gray_200"])
        day = QColor(_t.COLORS["card_1"])
        horizon = _twilight_stops(self._sky_brightness)[-1][1]
        lum = relative_luminance(horizon.name())
        gap_night = abs(relative_luminance(night.name()) - lum)
        gap_day = abs(relative_luminance(day.name()) - lum)
        return night if gap_night >= gap_day else day

    def _draw_compass(self, painter: QPainter):
        """方位罗盘: 地平圈上的 N/E/S/W + 每 30° 数字度数，N 红色。"""
        painter.save()
        _t = tokens()
        dim = self._compass_dim_ink()
        for az, label, cardinal in compass_labels():
            alt = 2.0 if cardinal else 1.3
            pos = self._sky_to_screen_finite(float(az), alt)
            if not self._on_screen(pos, margin=14.0):
                continue
            if cardinal:
                f = QFont(self._font)
                f.setBold(True)
                f.setPointSize(12)
                painter.setFont(f)
                painter.setPen(QColor(_t.COLORS["danger"]) if label == "N"
                               else self._ink())
            else:
                f = QFont(self._font)
                f.setPointSize(8)
                painter.setFont(f)
                painter.setPen(dim)
            fm = QFontMetrics(painter.font())
            painter.drawText(QPointF(pos.x() - fm.horizontalAdvance(label) / 2.0,
                                     pos.y() + 5), label)
        painter.restore()

    # 太阳点源下限：宽 FOV 下真实视直径（≈0.53°）不足 2px，给下限保证可辨；
    # 与行星 "投影像素半径 < 2px 走点源" 同一条分辨率判据。
    SUN_POINT_MIN_R_PX = 2.0

    def _sun_screen_geom(self) -> Optional[Dict[str, object]]:
        """太阳标记的屏幕几何（绘制层与拾取层同一事实源）。

        地平门按**视高度**：几何高度先经显示层折射抬升，圆心可以略低于
        地平（几何约 -0.83° 时视高度约 -0.22°），只要上缘在地平以上就画。
        这正是真实日落「上缘贴地平、圆心已落下」的形态——不再把圆心夹到
        0°（旧实现夹取等于把太阳整体抬高，是显示层的说谎）。
        若历表没给视直径（r_deg=0），退化为"圆心在地平上才画"。

        尺寸：视直径来自 solar_system.get_sun_position（随日地距离变），
        经投影采样换算成像素；缺历表给 None（不编造角直径）。
        """
        s = self._sun
        if not s:
            return None
        try:
            az, alt = float(s["az"]), float(s["alt"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(az) and math.isfinite(alt)):
            return None
        alt_draw = self._display_alt_deg(alt)
        r_deg = 0.0
        try:
            dia = float(s["diameter_deg"]) if s.get("diameter_deg") else None
        except (KeyError, TypeError, ValueError):
            dia = None
        if dia is not None and math.isfinite(dia) and dia > 0.0:
            r_deg = dia / 2.0
        if alt_draw < -r_deg:
            return None
        r = 0.0
        if r_deg > 0.0:
            geom = self._angular_radius_px(az, alt_draw, r_deg)
            if geom is not None:
                r = float(geom[1])
        r = max(r, self.SUN_POINT_MIN_R_PX)
        center = self._sky_to_screen_finite(az, alt_draw)
        if center is None:
            return None
        return {"center": center, "r": r, "az": az, "alt": alt,
                "alt_draw": alt_draw}

    def _draw_celestial_bodies(self, painter: QPainter):
        """绘制真实太阳/月亮标记（在地平线上方才画）。

        月亮的可见性判据与拾取层共用 moon_visible()，不各自持有阈值。
        太阳的可见性/尺寸/位置与拾取层共用 _sun_screen_geom()，同样不各持有阈值。
        """
        painter.save()
        sun_geom = self._sun_screen_geom()
        if sun_geom is not None:
            pos = sun_geom["center"]
            r = float(sun_geom["r"])
            col = self._colors["sun"]
            # 光晕随圆面走（下限 10px 让宽 FOV 下还找得到），
            # 圆面半径 = 真实视直径换算值（下限 2px 点源），不是写死 14/7。
            halo = max(10.0, r * 1.9)
            painter.setPen(QPen(col, 1))
            painter.setBrush(QBrush(QColor(col.red(), col.green(), col.blue(), 60)))
            painter.drawEllipse(pos, halo, halo)
            painter.setBrush(QBrush(col))
            painter.drawEllipse(pos, r, r)
            painter.setPen(self._ink())
            painter.drawText(QPointF(pos.x() + halo + 4, pos.y() - 8), "太阳")
        frame = self._moon_screen_frame()
        if frame is not None:
            self._draw_moon_marker(painter, frame)
        painter.restore()

    def _moon_screen_frame(self) -> Optional[Dict[str, object]]:
        """月球亮区的屏幕几何（绘制层与拾取层同一事实源）。

        返回: center / radius_u_px / radius_v_px / radius_px(拾取用) /
        ux,uy(屏幕单位向量, 月心→太阳) / illum / cos_alpha。

        地平线下、视界外、或历表未喂入时返回 None——不画也不可点。
        亮缘朝向由 **az/alt 大圆切向** 决定（月心→太阳），再经投影换算到
        屏幕；不是"屏幕左右"近似。视直径从历表角直径换算成像素，随投影
        与 FOV 真实缩放。
        """
        m = self._moon
        if not m:
            return None
        try:
            az = float(m["az"])
            alt = float(m["alt"])
        except (KeyError, TypeError, ValueError):
            return None
        if not (math.isfinite(az) and math.isfinite(alt)):
            return None
        # 月面也按视高度绘制/门控（同上：几何 -0.3° 的月亮视高度约 +0.1°）。
        alt_draw = self._display_alt_deg(alt)
        if not moon_visible(alt_draw):
            return None
        center = self._sky_to_screen_finite(az, alt_draw)
        if center is None:
            return None

        illum_raw = m.get("illum")
        try:
            illum: Optional[float] = (float(illum_raw)
                                      if illum_raw is not None else None)
        except (TypeError, ValueError):
            illum = None
        if illum is not None and not math.isfinite(illum):
            illum = None
        # cos α 优先取历表自带的相位角 phase_angle_deg（与 illum 同源：
        # illum = (1+cos α)/2）；只有相位角缺测时才退回 2·illum−1。
        # 两条都是历表事实的等价换算，**不另算相位模型**。都缺 -> None。
        cos_alpha: Optional[float] = None
        phase_raw = m.get("phase_angle_deg")
        try:
            if phase_raw is not None:
                ang = float(phase_raw)
                if math.isfinite(ang):
                    cos_alpha = max(-1.0, min(1.0,
                                              math.cos(math.radians(ang))))
        except (TypeError, ValueError):
            pass
        if cos_alpha is None:
            cos_alpha = moon_phase_cos_alpha(illum)

        try:
            dia_deg = float(m["diameter_deg"])
        except (KeyError, TypeError, ValueError):
            dia_deg = None
        if dia_deg is not None and (not math.isfinite(dia_deg) or dia_deg <= 0.0):
            dia_deg = None

        ru = rv = MOON_UNKNOWN_DIAMETER_RADIUS_PX
        ux = uy = None
        sun = self._sun
        sun_ok = bool(sun) and sun.get("az") is not None and sun.get("alt") is not None
        sun_alt_draw = (self._display_alt_deg(float(sun["alt"]))
                        if sun_ok else alt_draw)
        if dia_deg is not None:
            step = dia_deg / 2.0          # 角半径（度）
            p_on = p_perp = None
            if sun_ok:
                p_on = great_circle_offset_point(
                    az, alt_draw, float(sun["az"]), sun_alt_draw, step)
                p_perp = great_circle_perpendicular_point(
                    az, alt_draw, float(sun["az"]), sun_alt_draw, step)
            if p_on is None:
                # 太阳缺测、或太阳与月亮重合/对跖导致切向不唯一：
                # 只量尺度（沿正上方取角半径处的点），不声称亮缘朝向。
                p_on = (az, alt_draw + step) if alt_draw + step < 89.999 \
                    else (az, alt_draw - step)
                p_perp = None
            p_on_pt = self._sky_to_screen_finite(*p_on)
            if p_on_pt is not None:
                d = math.hypot(p_on_pt.x() - center.x(),
                               p_on_pt.y() - center.y())
                if d > 1e-6:
                    ru = rv = d
                    if sun_ok:
                        ux = (p_on_pt.x() - center.x()) / d
                        uy = (p_on_pt.y() - center.y()) / d
            if sun_ok and p_perp is not None:
                p_perp_pt = self._sky_to_screen_finite(*p_perp)
                if p_perp_pt is not None:
                    dv = math.hypot(p_perp_pt.x() - center.x(),
                                    p_perp_pt.y() - center.y())
                    if dv > 1e-6:
                        rv = dv

        # 限幅口径与 DSO 一致：只有真实视半径超过视口短边 40% 才截断，
        # 否则按真实视大小画。截断后半径不再等于真实视大小，必须由绘制层
        # 打「已限幅」标记；拾取半径取同一份 radius_px（画多大点多大）。
        cap = self.DSO_CLAMP_VIEW_FRAC * float(min(self.width(), self.height()))
        clamped = False
        biggest = max(ru, rv)
        if cap > 0.0 and biggest > cap:
            k = cap / biggest
            ru, rv = ru * k, rv * k
            clamped = True

        radius_px = 0.5 * (ru + rv)
        if not self._on_screen(center, margin=4.0 + radius_px):
            return None
        return {
            "center": center,
            "radius_u_px": ru,
            "radius_v_px": rv,
            "radius_px": radius_px,
            "ux": ux, "uy": uy,
            "illum": illum,
            "cos_alpha": cos_alpha,
            "clamped": clamped,
            "az": az, "alt": alt, "alt_draw": alt_draw,
        }

    def _draw_moon_marker(self, painter: QPainter,
                          frame: Dict[str, object]) -> None:
        """按真实相位画月面：亮缘半圆 + 晨昏线半椭圆，尺寸随视直径。"""
        center = frame["center"]
        assert isinstance(center, QPointF)
        ru = float(frame["radius_u_px"])       # type: ignore[arg-type]
        rv = float(frame["radius_v_px"])       # type: ignore[arg-type]
        ux, uy = frame["ux"], frame["uy"]
        col = self._colors["moon"]

        orient_known = ux is not None and uy is not None
        if not orient_known:
            # 朝向未知（太阳位置缺测）：只给月面边界，不填亮区——不编造方向。
            vx, vy = 0.0, 1.0
            ux, uy = 1.0, 0.0
        else:
            ux, uy = float(ux), float(uy)      # type: ignore[arg-type]
            vx, vy = -uy, ux
        transform = QTransform(ru * ux, ru * uy, rv * vx, rv * vy,
                               center.x(), center.y())

        painter.save()
        # 整盘轮廓：暗面不模拟地照（earthshine），只如实给月面边界。
        painter.setPen(QPen(col, 1))
        painter.setBrush(Qt.NoBrush)
        full = QPainterPath()
        full.addEllipse(QRectF(-1.0, -1.0, 2.0, 2.0))
        painter.drawPath(transform.map(full))

        cos_alpha = frame["cos_alpha"]
        if orient_known and cos_alpha is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(col))
            painter.drawPath(transform.map(moon_lit_path(float(cos_alpha))))
        elif cos_alpha is not None and abs(float(cos_alpha)) >= 0.999:
            # 满月/新月附近相位图形关于朝向对称：太阳与月亮近对跖/重合时
            # 切向退化（ux,uy 为 None），但形状仍是整盘（或几乎不亮），
            # 按精确形状画，不因朝向不可定就把整盘丢掉。
            painter.setPen(Qt.NoPen)
            if float(cos_alpha) > 0.0:
                painter.setBrush(QBrush(col))
                painter.drawPath(transform.map(full))
        elif cos_alpha is None:
            # 月相未知（照度/相位角都缺）：画中性灰盘，不冒充满月也不冒充
            # 新月；亮区不填。标签与信息卡同步标「月相未知」。
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(col.red(), col.green(),
                                           col.blue(), 56)))
            painter.drawPath(transform.map(full))

        r = max(ru, rv)
        if frame.get("clamped"):
            # 与 DSO 同一条限幅标记（虚线外框 +「已限幅」角标）：截断后的
            # 半径不再等于真实视大小，不能默默画小。
            self._draw_dso_clamp_marker(painter, center, r, 200)

        if cos_alpha is None:
            label = "月亮（月相未知）"
        elif not orient_known and abs(float(cos_alpha)) < 0.999:
            label = "月亮（亮缘朝向未知）"
        else:
            label = "月亮"
        # 标签只登记，本帧末尾与星名/座名统一避让（不压字）。
        self._queue_label(0.0, QPointF(center.x() + r + 8.0,
                                       center.y() - r - 4.0),
                          label, self._ink())
        painter.restore()

    def _draw_selection_crosshair(self, painter: QPainter, pos: QPointF,
                                  base_radius: float, color: QColor) -> None:
        """选中标记：4 段圆弧十字（静态，不做呼吸缩放）。

        之前按 2s 呼吸半径，30fps 下满屏标记一涨一缩，像节日跑马灯里
        一颗颗轮流亮（用户 2026-11-10 实指）。现在几何固定在 t=0，
        纯几何仍走 selection_crosshair_geometry 以便确定性测试。
        圆头粗线（.figma 设计语言）。"""
        # 静态十字：不做「呼吸」缩放。30fps 下半径一涨一缩，满屏标记看起来
        # 像节日跑马灯里一颗颗轮流亮（用户 2026-11-10 实指）；对星图来说
        # 标记只需要稳定可辨，不需要动。
        geo = selection_crosshair_geometry(0.0, base_radius)
        r = max(1.0, float(geo["radius"]))
        rect = QRectF(pos.x() - r, pos.y() - r, 2.0 * r, 2.0 * r)
        pen = QPen(color, 2)
        pen.setCapStyle(Qt.RoundCap)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        for start_deg, sweep_deg in geo["dashes"]:
            painter.drawArc(rect, int(round(float(start_deg) * 16)),
                            int(round(float(sweep_deg) * 16)))
        painter.restore()

    def _draw_objects(self, painter: QPainter):
        """绘制天空对象（卫星/信号源/干扰源）。"""
        # 卫星层可单独关（原型 skyToolbar 的 sats）：信号源/干扰源标记
        # 属于射频语义，不跟着卫星层一起消失。
        skip_sats = not self._show_satellites
        painter.save()
        for obj in self._objects:
            if not obj.visible or not obj.is_above_horizon():
                continue
            if skip_sats and obj.obj_type == "satellite":
                continue
            pos = self._sky_to_screen_finite(obj.azimuth_deg, obj.elevation_deg)
            if pos is None:
                # 相机背后：没有可信落点，标记与标签都不画（不兜到中心）。
                continue
            color = QColor(obj.color) if obj.color else self._colors.get(
                obj.obj_type, self._colors["custom"])

            if obj.obj_type == "satellite":
                size = 6
                # 受晒状态只消费后端字段：只有本影（umbra / sunlit=False）
                # 压暗本体 + 暗色虚线描边；受晒/半影/未知都保持原色，
                # 绝不伪造阴影。
                eclipsed = sunlit_is_eclipsed(
                    getattr(obj, "sunlit", None),
                    getattr(obj, "sunlit_status", None))
                body_color = (self._colors["sat_eclipse"]
                              if eclipsed else color)
                # 信号点亮：频带里听到它 -> 同心辉光环（由内向外渐淡）
                if obj.name in self._signal_sats:
                    for ring, (rr, aa) in enumerate(((size + 5, 90),
                                                     (size + 11, 45))):
                        halo = QColor(color.red(), color.green(),
                                      color.blue(), aa)
                        painter.setPen(QPen(halo, 2))
                        painter.setBrush(Qt.NoBrush)
                        painter.drawEllipse(pos, rr, rr)
                diamond = QPolygonF([
                    QPointF(pos.x(), pos.y() - size),
                    QPointF(pos.x() + size, pos.y()),
                    QPointF(pos.x(), pos.y() + size),
                    QPointF(pos.x() - size, pos.y()),
                ])
                painter.setPen(QPen(body_color, 2))
                painter.setBrush(QBrush(body_color))
                painter.drawPolygon(diamond)
                if eclipsed:
                    pen = QPen(self._colors["sat_eclipse_ring"], 1)
                    pen.setStyle(Qt.DashLine)
                    painter.setPen(pen)
                    painter.setBrush(Qt.NoBrush)
                    painter.drawEllipse(pos, size + 4, size + 4)
                # 卫星名 + 仰角方位 + 频率作为一个块进统一避让：
                # 块内三行同进同退，块与星名/座名冲突时按 0.5 优先级占位
                # （卫星是操作对象，用户要靠它决定调谐/跟踪）。
                lines: List[Tuple[str, bool, float]] = [
                    (obj.name, False, -5.0),
                    (f"EL {format_angle_deg(obj.elevation_deg)}(几何) "
                     f"AZ {format_azimuth(obj.azimuth_deg)}",
                     True, 22.0),
                ]
                if obj.frequency_hz is not None and obj.frequency_hz > 0:
                    lines.append((format_frequency_mhz(obj.frequency_hz),
                                  True, 36.0))
                self._queue_label_block(0.5, QPointF(pos.x() + 10, pos.y()),
                                        lines, self._ink())
            elif obj.obj_type == "signal":
                painter.setPen(QPen(color, 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(pos, 5, 5)
                painter.drawEllipse(pos, 9, 9)
                self._queue_label(0.5, QPointF(pos.x() + 12, pos.y() + 4),
                                  obj.name, self._ink())
            elif obj.obj_type == "interferer":
                size = 7
                triangle = QPolygonF([
                    QPointF(pos.x(), pos.y() - size),
                    QPointF(pos.x() + size, pos.y() + size),
                    QPointF(pos.x() - size, pos.y() + size),
                ])
                painter.setPen(QPen(color, 2))
                painter.setBrush(QBrush(color))
                painter.drawPolygon(triangle)
                self._queue_label(0.5, QPointF(pos.x() + 10, pos.y() - 5),
                                  obj.name, self._ink())
            else:
                painter.setPen(QPen(color, 2))
                painter.setBrush(QBrush(color))
                painter.drawEllipse(pos, 5, 5)
                self._queue_label(0.5, QPointF(pos.x() + 10, pos.y() + 4),
                                  obj.name, self._ink())

        # 选中对象：4 段圆弧十字 + 2s 呼吸（SWE 选中标记同形）
        if self._hovered_object is not None and self._hovered_object.visible \
                and self._hovered_object.is_above_horizon():
            hp = self._sky_to_screen_finite(self._hovered_object.azimuth_deg,
                                         self._hovered_object.elevation_deg)
            if hp is not None:
                self._draw_selection_crosshair(
                    painter, hp, 14.0, self._colors["accent"])
        painter.restore()

    def _draw_picked_info(self, painter: QPainter):
        """选中天体信息卡 (Stellarium 规格 10.4)。"""
        obj = self._hovered_object
        if not obj:
            self._info_card_rect = None
            self._info_close_rect = None
            self._info_action_rects = {}
            return
        pos = self._sky_to_screen_finite(obj.azimuth_deg, obj.elevation_deg)
        if pos is None:
            # 选中的对象转到相机背后：信息卡没有可信锚点，收起而不是钉在正中。
            self._info_card_rect = None
            self._info_close_rect = None
            self._info_action_rects = {}
            return

        # 选中标记（4 段圆弧十字 + 2s 呼吸）由 _draw_objects 统一绘制，
        # 此处不再重复画环，避免双标记。

        info = self._selected_info or {}
        _t = tokens()
        norad = info.get("norad")
        title = f"NORAD {norad}" if norad else obj.name
        kind_label = _kind_label_zh(info.get("kind_label", "Satellite"))

        rise = info.get("rise"); sset = info.get("set")

        def _hm(jd):
            if jd is None:
                return "..:.."
            return format_utc_time(_jtime.jd_to_unix(jd))

        kv = [
            ("星等 (mag)", "—" if info.get("mag") is None
             else format_magnitude(info["mag"])),
            ("距离 (km)", "—" if info.get("dist_km") is None
             else format_distance_km(info["dist_km"])),
            ("赤经/赤纬",
             f"{format_hms_ra(info['ra'])}  {format_dms_deg(info['dec'])}"
             if info.get("ra") is not None else "—"),
            ("方位/高度（几何，0°=北）",
             f"{format_azimuth(obj.azimuth_deg)}  "
             f"{format_angle_deg(obj.elevation_deg)}"),
            ("升起/落下 (UTC)", f"升 {_hm(rise)}   落 {_hm(sset)}"),
        ]
        # 点星即听：该把收音机拧到哪（无则缺省行不画）
        dl_mhz = info.get("downlink_mhz")
        if dl_mhz is not None and dl_mhz > 0:
            dl = format_frequency_mhz(dl_mhz * 1e6, digits=4)
            if info.get("downlink_mode"):
                dl += f" ({info['downlink_mode']})"
            kv.append(("Downlink", dl))
        elif info.get("downlink_note"):
            # 多链路星：列出候选并写明未替你选，卡片不冒充「只有一个频点」。
            kv.append(("Downlink", f"{info['downlink_note']}（未替你选）"))
        if info.get("downlink_machine"):
            kv.append(("发射机库", str(info["downlink_machine"])))
        # TLE 可追溯（B2）：来源 + 历元（有则画，无则如实缺省不画）
        if info.get("tle_epoch"):
            kv.append(("TLE 历元", str(info["tle_epoch"])))
        if info.get("tle_source"):
            kv.append(("TLE 来源", str(info["tle_source"])))
        # D4：视角锁定语义写进卡内（状态卡在左下角，单看这张卡会漏读）
        lock_row = self.picked_camera_lock_row(obj.name)
        if lock_row:
            kv.append(lock_row)

        painter.save()
        painter.setFont(self._font)
        fm = QFontMetrics(self._font)
        pad = 12.0
        close_reserve = 26.0          # 右上角 × 按钮占位
        key_col_w = max(fm.horizontalAdvance(k) for k, _ in kv)

        head = [title, kind_label,
                "又名：" + (" · ".join(info.get("aliases") or []) or "—")
                + (f" · COSPAR {info['cospar']}" if info.get("cospar") else "")]
        widths = [fm.horizontalAdvance(t) for t in head]
        widths += [key_col_w + 10 + fm.horizontalAdvance(v) for _, v in kv]
        if info.get("culture"):
            widths.append(fm.horizontalAdvance(f"星性 {info['culture']}"))
        body_w = max(widths)
        # D3：卫星卡底部要有「接收 / 追踪 / 指向」一排按钮，卡宽至少容纳三格
        show_actions = (str(getattr(obj, "obj_type", "")) == "satellite")
        min_w = (3 * 52 + 2 * 6) + pad * 2 + close_reserve
        box_w = max(body_w + pad * 2 + close_reserve, min_w)
        text_w = box_w - pad * 2 - close_reserve   # 描述换行用的正文宽度

        desc_lines: List[str] = []
        raw_desc = (obj.description or "").strip()
        if raw_desc:
            cur = ""
            for ch in raw_desc:
                if ch == "\n":
                    desc_lines.append(cur); cur = ""; continue
                if fm.horizontalAdvance(cur + ch) > text_w and cur:
                    desc_lines.append(cur); cur = ch
                else:
                    cur += ch
            if cur:
                desc_lines.append(cur)
            if len(desc_lines) > 6:               # 封顶 6 行，超出截断
                desc_lines = desc_lines[:6]
                desc_lines[-1] = desc_lines[-1].rstrip("。，,;； ") + " …"

        row_h = 17.0
        n_rows = 3 + len(kv) + (1 if info.get("culture") else 0) \
            + (len(desc_lines) + 1 if desc_lines else 0)
        action_h = 24.0
        action_gap = 6.0
        box_h = n_rows * row_h + 18 \
            + ((action_h + action_gap) if show_actions else 0.0)
        box_x, box_y = 14.0, 40.0
        bg = QColor(_t.COLORS["card_1"])
        bg.setAlpha(235)
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(self._colors["accent"], 1))
        painter.drawRoundedRect(QRectF(box_x, box_y, box_w, box_h), 6, 6)
        self._info_card_rect = QRectF(box_x, box_y, box_w, box_h)

        # × 关闭按钮（命中区暴露给 mousePressEvent）
        self._info_close_rect = QRectF(box_x + box_w - close_reserve,
                                       box_y + 3, 20, 20)
        painter.setPen(QPen(QColor(_t.COLORS["gray_300"]), 1))
        painter.drawText(self._info_close_rect, Qt.AlignCenter, "×")

        ty = box_y + 18
        f = QFont(self._font); f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor(_t.COLORS["accent"]))
        painter.drawText(QPointF(box_x + pad, ty), title)
        ty += row_h
        painter.setFont(self._font)
        painter.setPen(QColor(_t.COLORS["gray_300"]))
        painter.drawText(QPointF(box_x + pad, ty), head[1])
        ty += row_h
        painter.drawText(QPointF(box_x + pad, ty), head[2])
        ty += row_h

        key_pen = QColor(_t.COLORS["gray_300"])
        val_pen = QColor(_t.COLORS["text_primary"])
        for k, v in kv:
            painter.setPen(key_pen)
            painter.drawText(QPointF(box_x + pad, ty), k)
            painter.setPen(val_pen)
            painter.drawText(QPointF(box_x + pad + key_col_w + 10, ty), v)
            ty += row_h

        if info.get("culture"):
            painter.setPen(key_pen)
            painter.drawText(QPointF(box_x + pad, ty), f"星性 {info['culture']}")
            ty += row_h

        if desc_lines:
            ty += row_h - 8              # 描述段前空一行
            painter.setPen(QColor(_t.COLORS["gray_300"]))
            for dl in desc_lines:
                painter.drawText(QPointF(box_x + pad, ty), dl)
                ty += row_h

        # D3：卡内动作按钮（原型把「追踪 / 接收 / 指向」放在卡里）。
        # 执行体与左下浮动按钮完全同源：点击只切换同一个 QPushButton 的
        # 勾选态（信号已接到主窗口），不另造第二条动作链。
        if show_actions:
            inner_w = box_w - pad * 2
            bw = (inner_w - action_gap * 2.0) / 3.0
            by = box_y + box_h - 8.0 - action_h
            specs = (
                ("tune", "接收", self._tune_btn.isEnabled(), False,
                 _t.COLORS["accent"]),
                ("track", "追踪", self._track_btn.isEnabled(),
                 self._track_btn.isChecked(), _t.COLORS["success"]),
                ("gimbal", "指向", self._gimbal_btn.isEnabled(),
                 self._gimbal_btn.isChecked(), _t.COLORS["light_accent"]),
            )
            rects: Dict[str, QRectF] = {}
            for i, (key, label, enabled, checked, hi) in enumerate(specs):
                rect = QRectF(box_x + pad + i * (bw + action_gap),
                              by, bw, action_h)
                if not enabled:
                    fill, fg = _t.COLORS["card_1"], _t.text("disabled")
                elif checked:
                    fill, fg = hi, _t.COLORS["bg_dark"]
                else:
                    fill, fg = _t.COLORS["card_2"], _t.text("primary")
                painter.setBrush(QBrush(QColor(fill)))
                painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
                painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(QColor(fg))
                painter.drawText(rect, Qt.AlignCenter, label)
                rects[key] = rect
            self._info_action_rects = rects
        else:
            self._info_action_rects = {}
        painter.restore()

    # ------------------------------------------------------------------ #
    # 行星层: 标记 + 标签 + 拾取 + 信息卡 (Stellarium 首屏玩法)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _planet_positions(jd: float):
        """当前时刻全部行星 J2000 视位置 (Meeus 低精度历表, 库内已验证)。"""
        from mbdsdr_ai.astronomy import planets as _planets
        return _planets.compute_all(jd)

    def _angular_radius_px(self, az: float, alt: float, radius_deg: float) \
            -> Optional[Tuple[QPointF, float]]:
        """角半径（度）→ (屏幕圆心, 像素半径)。

        走投影采样（与 FOV/离轴位置无关地真实缩放），不是写死像素：
        行星圆面、深空天体视大小、太阳视直径共用这一条换算。
        """
        if radius_deg is None or radius_deg <= 0.0:
            return None
        center = self._sky_to_screen_finite(az, alt)
        if center is None:
            return None
        probe = ((az, alt + radius_deg) if alt + radius_deg < 89.999
                 else (az, alt - radius_deg))
        p = self._sky_to_screen_finite(*probe)
        if p is None:
            return None
        r = math.hypot(p.x() - center.x(), p.y() - center.y())
        if r <= 0.0:
            return None
        return center, r

    def _planet_screen_disc(self, az: float, alt: float, diameter_deg: float
                            ) -> Optional[Dict[str, object]]:
        """行星圆面的屏幕几何：像素半径 + 月心/行心指向太阳的屏幕方向。

        视直径换算成像素走投影采样（与 FOV/离轴位置无关地真实缩放），
        不是写死像素。太阳位置缺测时 ux/uy=None（不编造相位朝向）。
        """
        if diameter_deg is None or diameter_deg <= 0.0:
            return None
        step = float(diameter_deg) / 2.0        # 角半径（度）
        geom = self._angular_radius_px(az, alt, step)
        if geom is None:
            return None
        center, r = geom
        ux = uy = None
        sun = self._sun
        if sun and sun.get("az") is not None and sun.get("alt") is not None:
            on = great_circle_offset_point(
                az, alt, float(sun["az"]), float(sun["alt"]), step)
            if on is not None:
                p_on = self._sky_to_screen_finite(*on)
                if p_on is not None:
                    dx = p_on.x() - center.x()
                    dy = p_on.y() - center.y()
                    n = math.hypot(dx, dy)
                    if n > 1e-6:
                        ux, uy = dx / n, dy / n
        return {"center": center, "r": r, "ux": ux, "uy": uy}

    def _draw_planet_disc(self, painter: QPainter, scr: QPointF,
                          disc: Dict[str, object], pos_eph: object,
                          color: tuple, alpha: int) -> None:
        """已分辨行星：画真实大小圆面 + 历表相位亮区。"""
        r = float(disc["r"])
        ux, uy = disc["ux"], disc["uy"]
        orient_known = ux is not None and uy is not None
        if not orient_known:
            ux, uy = 1.0, 0.0
        else:
            ux, uy = float(ux), float(uy)      # type: ignore[arg-type]
        vx, vy = -uy, ux
        transform = QTransform(r * ux, r * uy, r * vx, r * vy, scr.x(), scr.y())
        cr, cg, cb = color
        painter.setPen(QPen(QColor(cr, cg, cb, 90), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(scr, r, r)
        illum = planet_phase_illumination(
            getattr(pos_eph, "phase_angle_deg", None))
        if orient_known and illum is not None:
            cos_alpha = max(-1.0, min(1.0, 2.0 * illum - 1.0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(cr, cg, cb, alpha)))
            painter.drawPath(transform.map(moon_lit_path(cos_alpha)))

    def _draw_planets(self, painter: QPainter):
        """行星标记 (实心圆点 + 中文名标签), 位置随时间引擎流动。

        快转时间时行星沿黄道漂移 —— "历"叙事的一部分。低于地平（alt<0）不画：
        与恒星/月亮同一条地平门，不引入未标定的折射抬升（本视图不画地平线下
        天体；太阳是唯一例外，见 _draw_celestial_bodies 的日出日落处理）。
        大小/亮度/辉光走恒星同一条 star_draw(有效星等, Bortle) 模型
        （SWE core_get_point_for_mag 语义：所有天体共用一套亮度模型），
        只保留各自的识别色——于是金星(-4.7)明显大于木星(-1.9)大于土星(0.9)，
        而海王星(7.8)在 Bortle 3 的裸眼极限 6.5 等之外，如实不画。

        视直径可分辨时（窄 FOV，投影像素半径 >= 2px）改用历表的真实角直径
        画圆面，并按历表相位角填亮区（水星/金星相位最明显）；不可分辨时仍是
        点源标记——这是分辨率下限，不是把角直径丢掉。星等/亮度始终来自同一
        份 compute_all 数据，与信息卡一致。
        """
        gs = self._ground_station()
        if gs is None:
            return
        jd = self._current_jd()
        from mbdsdr_ai.celestial_geometry import azalt_from_vec
        painter.save()
        painter.setFont(self._font)
        try:
            positions = self._planet_positions(jd)
        except Exception as exc:
            _log.debug("行星位置计算失败，本帧不画行星: %s", exc)
            positions = {}
        for key, style in _PLANET_STYLE.items():
            pos_eph = positions.get(key)
            if pos_eph is None:
                continue
            try:
                v = j2000_to_altaz(vec_from_radec(pos_eph.ra_deg,
                                                  pos_eph.dec_deg), gs, jd)
                az, alt = azalt_from_vec(v)
            except Exception as exc:
                _log.debug("行星 %s 坐标换算失败，本帧跳过: %s", key, exc)
                continue
            alt_draw = self._display_alt_deg(alt)
            if alt_draw < 0.0:
                continue        # 地平线下不画（视高度门，与恒星/月亮同一判据）
            scr = self._sky_to_screen_finite(az, alt_draw)
            if scr is None:
                # 视轴背面：_sky_to_screen 会把它兜到屏幕正中，画出一颗
                # 假的「中心行星」。宁可这颗不画，也不在中心造假天体。
                continue
            if not self._on_screen(scr):
                continue
            mag = getattr(pos_eph, "magnitude", None)
            if mag is None:
                continue        # 历表没给星等就不画，不拿默认值冒充亮度
            r, bright, bloom = _stars.star_draw(
                float(mag) + _stars.extinction_delta_mag(alt, self._extinction_k), self._bortle)
            if r <= 0:
                continue        # 裸眼极限外：如实不可见（搜索/信息卡仍可查到）
            cr, cg, cb = style["color"]  # type: ignore[misc]
            alpha = int(255 * (0.35 + 0.65 * bright))
            if bloom > 0.0:
                for ring in range(3):
                    rr = r * (1.7 + 0.9 * ring)
                    glow_a = int(70 * bloom * (0.5 ** ring))
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QBrush(QColor(cr, cg, cb, glow_a)))
                    painter.drawEllipse(scr, rr, rr)
            disc = self._planet_screen_disc(
                az, alt_draw, float(getattr(pos_eph, "angular_diameter_arcsec", 0.0)) / 3600.0)
            if disc is not None and float(disc["r"]) >= 2.0:
                # 视直径已可分辨（窄 FOV）：按真实圆面画，并按历表相位角填亮区。
                self._draw_planet_disc(painter, scr, disc, pos_eph,
                                       (cr, cg, cb), alpha)
                r = max(r, float(disc["r"]))
            else:
                # 未分辨（点源）：沿用星等→像素模型。
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(QColor(cr, cg, cb, alpha)))
                painter.drawEllipse(scr, r, r)
            # 行星名与月名同优先级（本片天空的主角），末尾统一避让。
            self._queue_label(0.0, QPointF(scr.x() + r + 4, scr.y() - r - 2),
                              str(style["zh"]),
                              QColor(210, 220, 235, int(200 * bright + 40)))
        painter.restore()

    # ------------------------------------------------------------------ #
    # 行星/恒星/DSO 拾取 (cleverFind 同款双键评分: 像素角距 + 亮度优先)
    # ------------------------------------------------------------------ #
    def _find_body_at(self, x: float, y: float,
                      tolerance: float = 14.0) -> Optional[Dict[str, object]]:
        """在像素 (x,y) 附近找行星/恒星/已选 DSO (cleverFind 双键评分)。

        恒星与行星混合候选, 亮度归一 = clamp((4.5-mag)/9): 亮者近者优先。
        候选门槛与绘制层同一条可见性规则（star_draw + 消光 + 光害极限星等 +
        各自的地平下限）：画出来的才给点，没画的不给点。未命中返回 None。
        月球单独走 _moon_screen_frame() —— 与绘制层同一份位置/尺寸/可见性，
        且拾取半径随画出的月面大小扩张（看得见的月面都能点中）。行星同理：
        视直径已分辨（半径 >= 2px 的真实圆面）时拾取半径同样扩张到圆面边缘，
        不再出现"圆面画了 20px、只有中心 14px 能点"的看得到却点不中。
        """
        gs = self._ground_station()
        if gs is None:
            return None
        jd = self._current_jd()
        from mbdsdr_ai.celestial_geometry import azalt_from_vec

        self._pick_degrade = ""
        candidates: List[Tuple[str, str, float, float, float,
                                Optional[float]]] = []
        # (kind, key, ra, dec, mag, 角直径°) — 位置/尺寸统一在这里算一次
        # 历表外部边界：数据/时段不可用时只降级「行星候选」，记日志与状态位，
        # 恒星/DSO 候选照常。AttributeError/IndexError 这类编程错误不接，
        # 直接抛出去（宁可测试红，也不再被 catch-all 吞掉）。
        try:
            for key_p, eph in self._planet_positions(jd).items():
                dia = getattr(eph, "angular_diameter_arcsec", None)
                candidates.append(("planet", key_p, eph.ra_deg, eph.dec_deg,
                                   eph.magnitude,
                                   float(dia) / 3600.0 if dia else None))
        except (ValueError, TypeError) as exc:
            self._pick_degrade = f"行星历表不可用（{type(exc).__name__}）"
            _log.warning("拾取降级：%s", self._pick_degrade, exc_info=True)
        # 恒星候选改由当帧 select_for_view 集合直接给出（见循环尾部）；
        # 不再从 merged_star_index 另取一套坐标。
        # DSO 图层已画 → 星表里画得出来的都能点（可见性开关也须与绘制同门）。
        # 关闭时不为普通拾取加载/遍历目录；显式选中标记是下面的独立入口。
        dso_layer_visible = self._show_dso and not self._stars_hidden_by_daylight()
        dso_full_visible = dso_layer_visible and self._dso_profile == "full"
        if dso_layer_visible and not dso_full_visible:
            # DSO 目录是可选模块（外部边界）：缺模块只记日志 + 状态位，
            # 不把整个星球候选清空；目录内单条数据的编程错误照常抛出。
            try:
                from mbdsdr_ai.astronomy import dso as _dso
            except ImportError as exc:
                _dso = None
                self._pick_degrade = f"DSO 目录不可用（{type(exc).__name__}）"
                _log.warning("拾取降级：%s", self._pick_degrade, exc_info=True)
            if _dso is not None:
                for e in _dso.BUILTIN_CATALOG:
                    size = dso_size_arcmin(e)
                    candidates.append(("dso", e.name, e.ra_deg, e.dec_deg,
                                       dso_magnitude(e),
                                       None if size is None else size / 60.0))
        # 隐层时只保留 _draw_body_info 真正绘制的已选标记，不恢复整颗
        # DSO 的隐藏符号命中区。坐标同信息卡；原有地平/星等门仍在下面。
        pb = self._picked_body
        info = self._body_info or {}
        if not dso_layer_visible and pb and pb.get("kind") == "dso":
            ra_d, de_d = info.get("ra"), info.get("dec")
            if ra_d is not None and de_d is not None:
                ent = self._dso_entry(str(pb.get("key")))
                if ent is not None:
                    candidates.append(("dso", ent.name, float(ra_d),
                                       float(de_d), dso_magnitude(ent), None))

        best: Optional[Dict[str, object]] = None
        best_score: Optional[float] = None
        # 太阳：绘制层与拾取层共用 _sun_screen_geom()；给最高优先分，
        # 与行星/恒星重合时太阳先被点中（它是画面上最亮的天体）。
        sun_geom = self._sun_screen_geom()
        if sun_geom is not None:
            scr_s = sun_geom["center"]
            assert isinstance(scr_s, QPointF)
            dist_s = math.hypot(scr_s.x() - x, scr_s.y() - y)
            if dist_s < max(float(tolerance), float(sun_geom["r"])):
                best_score = dist_s * 0.5
                best = {"kind": "sun", "key": "sun"}
        for kind, key_b, ra_b, dec_b, mag, dia_deg in candidates:
            if kind == "planet" and key_b == "moon":
                # 月球：绘制层与拾取层共用同一份屏幕几何。不用 compute_all 的
                # geocentric RA/Dec 重投影——那是另一份历表/另一套坐标（含月球
                # 视差），窄 FOV 下会和真实画出的月面错开。
                frame = self._moon_screen_frame()
                if frame is None:
                    continue        # 未绘制（地平下/视界外/历表缺）→ 不可点
                scr = frame["center"]
                assert isinstance(scr, QPointF)
                dist = math.hypot(scr.x() - x, scr.y() - y)
                limit = max(float(tolerance), float(frame["radius_px"]))
                if dist >= limit:
                    continue
                if best_score is None or dist < best_score:
                    best_score = dist
                    best = {"kind": "planet", "key": "moon", "zh": "月亮"}
                continue
            # 单条候选坐标换算：只降级这一条（星表数据异常 = 外部边界），
            # 记日志与状态位后跳过；不吞 AttributeError 等编程错误。
            try:
                v = j2000_to_altaz(vec_from_radec(ra_b, dec_b), gs, jd)
                az, alt = azalt_from_vec(v)
            except (TypeError, ValueError) as exc:
                self._pick_degrade = (
                    f"候选 {key_b} 坐标换算失败（{type(exc).__name__}）")
                _log.warning("拾取降级：%s", self._pick_degrade, exc_info=True)
                continue
            # 与绘制层同一条可见性门：画不出来的不给点。否则点空白天区
            # 会弹出肉眼看不见的天体信息卡（Bortle 3 的海王星 r<=0 不画），
            # 而画出来的暗星又点不中（旧的写死 4.5 等砍掉了 4.84 的 Graffias）。
            # DSO 也走这一条（不再有"标记环不看星等"的第二套阈值）。
            alt_draw = self._display_alt_deg(alt)
            if alt_draw < 0.0 or mag is None:
                continue
            r_pick, _, _ = _stars.star_draw(
                float(mag) + _stars.extinction_delta_mag(alt, self._extinction_k), self._bortle)
            if r_pick <= 0:
                continue
            scr = self._sky_to_screen_finite(az, alt_draw)
            if scr is None:
                continue
            # 拾取半径跟随"画出来的大小"：已分辨的行星圆面用圆面半径，
            # 与 _draw_planets 里 disc["r"] >= 2.0 走真实圆面同一条判据。
            limit = max(float(tolerance), r_pick)
            if kind == "dso" and not dso_layer_visible:
                # 与 _draw_body_info 的静态选中环同半径，而非已隐藏的角大小。
                limit = max(float(tolerance), breathing_ring_radius(0.0, 16.0))
            elif kind == "planet" and dia_deg is not None and dia_deg > 0.0:
                disc = self._planet_screen_disc(az, alt_draw, float(dia_deg))
                if disc is not None and float(disc["r"]) >= 2.0:
                    limit = max(limit, float(disc["r"]))
            elif kind == "dso" and dia_deg is not None and dia_deg > 0.0:
                # 与绘制同一个限幅事实源：符号被截断时命中区同步收窄，
                # 不许「符号小、命中大」吃掉视口里其它天体。
                r_sym, _clamped = self._dso_symbol_geometry(
                    az, alt_draw, float(dia_deg) * 60.0)
                limit = max(limit, r_sym)
            dist = math.hypot(scr.x() - x, scr.y() - y)
            if dist >= limit:
                continue
            norm = max(0.0, min(1.0, (4.5 - mag) / 9.0))
            score = dist * (1.0 - 0.3 * norm)
            if best_score is None or score < best_score:
                best_score = score
                body: Dict[str, object] = {"kind": kind, "key": key_b}
                if kind == "planet":
                    body["zh"] = _PLANET_STYLE.get(key_b, {}).get("zh", key_b)
                if kind == "dso":
                    body["ra_deg"], body["dec_deg"] = ra_b, dec_b
                best = body
        # ---- 完整 DSO：只迭代当帧实际绘制的共享选择集 ----
        if dso_full_visible:
            selection = self._ensure_dso_selection(gs, jd)
            if selection is None and self._dso_error:
                self._pick_degrade = self._dso_error
                _log.warning("拾取降级：%s", self._pick_degrade)
            if selection is not None:
                for index, entry in enumerate(selection.entries):
                    px = float(selection.screen_x[index])
                    py = float(selection.screen_y[index])
                    if not (math.isfinite(px) and math.isfinite(py)):
                        continue
                    radius, _clamped = self._dso_symbol_geometry(
                        float(selection.az_deg[index]),
                        float(selection.apparent_alt_deg[index]),
                        dso_size_arcmin(entry))
                    limit = max(float(tolerance), radius)
                    dist = math.hypot(px - x, py - y)
                    if dist >= limit:
                        continue
                    mag = float(selection.effective_magnitude[index])
                    norm = max(0.0, min(1.0, (4.5 - mag) / 9.0))
                    score = dist * (1.0 - 0.3 * norm)
                    if best_score is None or score < best_score:
                        best_score = score
                        best = {
                            "kind": "dso", "key": entry.name,
                            "ra_deg": entry.ra_deg, "dec_deg": entry.dec_deg,
                        }
        # ---- 恒星：只迭代当帧实际绘制的 select_for_view 结果 ----
        # 不重投影、不另取 141 星坐标；画得出来才可点（同一份 az/alt、
        # 同一份 eff_mag、同一个 star_draw 亮度门）。
        sel = self._star_sel
        if sel is None and not self._stars_hidden_by_daylight():
            sel = self._star_selection(gs, jd)
            self._star_sel = sel
        if sel is not None and not self._stars_hidden_by_daylight() and len(sel):
            # 批量预筛：整表一次视高度/落屏（与 _draw_stars 同一条批量换算核），
            # numpy 先按「点击点 ±tolerance」裁到几个候选，再逐候选做精确评分。
            # 拾取半径 limit = max(tolerance, r_pick)，r_pick 不会超过 tolerance
            # 之外，所以 box 预筛与逐星判决等价，不改变任何命中结果。
            # 星表批量换算（星表数据异常 = 外部边界）：失败时记日志 + 状态位，
            # 并降级为逐颗换算（慢但等价），不静默让整帧星表不可点。
            azs = alts = None
            try:
                azs = np.asarray(sel.az_deg, dtype=float)
                alts = np.asarray(sel.alt_deg, dtype=float)
                alt_draw_arr = np.array(
                    [self._display_alt_deg(float(a)) for a in alts], dtype=float)
                px_arr, py_arr = self._sky_to_screen_many(azs, alt_draw_arr)
            except (TypeError, ValueError) as exc:
                self._pick_degrade = f"星表批量换算失败（{type(exc).__name__}）"
                _log.warning("拾取降级：%s", self._pick_degrade, exc_info=True)
                px_arr = py_arr = alt_draw_arr = None
            if px_arr is not None:
                w = float(self.width())
                h = float(self.height())
                box = (np.abs(px_arr - x) <= tolerance) \
                    & (np.abs(py_arr - y) <= tolerance) \
                    & (alt_draw_arr >= 0.0) \
                    & np.isfinite(px_arr) & np.isfinite(py_arr) \
                    & (px_arr >= -4.0) & (px_arr <= w + 4.0) \
                    & (py_arr >= -4.0) & (py_arr <= h + 4.0)
                star_idx = np.flatnonzero(box)
            elif azs is not None and alts is not None:
                # 批量路径不可用：逐颗落屏判定（与上面 box 预筛同一门）。
                star_idx = range(len(sel))
            else:
                star_idx = []
            for i in star_idx:
                # 单条星表行数据异常（外部边界）：跳过该星并记录，不让
                # 一颗坏行拖垮整次拾取；AttributeError 等编程错误照常抛出。
                try:
                    mag_eff = float(sel.eff_mag[i])
                    vmag = float(sel.vmag[i])
                except (TypeError, ValueError) as exc:
                    self._pick_degrade = f"星表行数据异常（{type(exc).__name__}）"
                    _log.warning("拾取降级：%s", self._pick_degrade,
                                 exc_info=True)
                    continue
                if px_arr is None:
                    alt_draw = self._display_alt_deg(float(alts[i]))
                    if alt_draw < 0.0:
                        continue
                    scr_i = self._sky_to_screen_finite(float(azs[i]), alt_draw)
                    if scr_i is None:
                        continue
                    px_i, py_i = scr_i.x(), scr_i.y()
                else:
                    alt_draw = float(alt_draw_arr[i])
                    px_i, py_i = float(px_arr[i]), float(py_arr[i])
                # 与 _draw_stars 同一份 _star_visual（含 LOD 放出的暗星）。
                # fov 必须一起传：只在绘制层乘增益会变成「画得更大但点不中」。
                r_pick = self._star_visual(
                    mag_eff, sel.limit_mag, self._bortle,
                    fov_deg=self.view_state.fov_deg)[0]
                if r_pick <= 0:
                    continue
                limit = max(float(tolerance), r_pick)
                dist = math.hypot(px_i - x, py_i - y)
                if dist >= limit:
                    continue
                norm = max(0.0, min(1.0, (4.5 - vmag) / 9.0))
                score = dist * (1.0 - 0.3 * norm)
                if best_score is None or score < best_score:
                    try:
                        hyg = int(sel.hyg_id[i])
                    except (TypeError, ValueError) as exc:
                        # 缺 HYG id（数据异常）：不再用 0 冒充一个看似可信的
                        # 编号，hyg=-1 并在 key 上退化为行号，避免多颗星撞 key。
                        hyg = -1
                        self._pick_degrade = (
                            f"HYG id 缺失（{type(exc).__name__}）")
                        _log.warning("拾取降级：%s", self._pick_degrade,
                                     exc_info=True)
                    name = str(sel.name[i] or "")
                    best_score = score
                    # key 保持旧的「具名星用名」契约（星座/白昼等既有测试与
                    # 选中态按名标识）；唯一标识仍是 hyg_id，坐标/星等只来自
                    # 当帧 select_for_view 行，不另存第二套。
                    best = {
                        "kind": "star",
                        "key": (name if name
                                else (f"HYG{hyg}" if hyg >= 0
                                      else f"star@{i}")),
                        "name": name,
                        "hyg_id": hyg,
                        "hip": int(sel.hip[i]),
                        "ra_deg": float(sel.ra_deg[i]),
                        "dec_deg": float(sel.dec_deg[i]),
                        "vmag": vmag,
                        "bv": float(sel.bv[i]),
                        "dist_pc": float(sel.dist_pc[i]),
                        "spect": str(sel.spect[i] or ""),
                        "con": str(sel.con[i] or ""),
                    }
        return best

    def on_body_picked(self, body: Optional[Dict[str, object]]) -> None:
        """选中行星/恒星/DSO: 高亮环 + 信息卡。None = 反选。

        与卫星选中态互斥; 不发 object_clicked (那是卫星调谐信号)。
        """
        if body is None:
            self._picked_body = None
            self._body_info = None
            self._body_info_key = None
            self.update()
            return
        self._hovered_object = None
        self._selected_info = None
        # 选中体不可调谐: 隐藏卫星三件套, 不残留假状态
        self._info_action_rects = {}
        self._tune_sat_name = None
        self._tune_link_hz = None
        self._stop_track_ui()
        self._track_btn.hide()
        self._stop_gimbal_ui()
        self._gimbal_btn.hide()
        self._camera_btn.hide()
        # 选中体非卫星：摄像机锁定无目标可绑，解锁（诚实）
        self._unlock_camera("")
        self._tune_btn.hide()
        self._doppler_label.hide()
        self._tune_refresh_timer.stop()
        self._picked_body = dict(body)
        # 点中目标也给一声（与准星识别共用 3 秒去重，不连响）。
        self._maybe_play_identify_sound([self._picked_body])
        self._build_body_info(self._picked_body)
        self._body_info_key = self._body_context_key()
        self.update()

    def _body_rise_set(self, ra_deg: float, dec_deg: float, jd_now: float,
                       hours: float = 24.0, step_min: float = 10.0,
                       threshold_alt_deg: float = 0.0) \
            -> Dict[str, Optional[float]]:
        """恒星/行星的升降: 24h 高度扫描 (与卫星 next_rise_set 同思路)。

        用与绘制完全相同的坐标链 (j2000_to_altaz), 不引入第二套公式。
        拱极/24h 不升落 -> 对应项 None, 卡片如实显示。

        threshold_alt_deg 是**几何高度**判据：太阳的标准日出日落是圆心
        -0.833°（已含折射 34′ + 视半径 16′，Meeus 口径），所以太阳传
        -0.833，其余天体传 0。判据不叠加显示层折射（否则重复计一次）。
        """
        gs = self._ground_station()
        out: Dict[str, Optional[float]] = {"rise_jd": None, "set_jd": None}
        if gs is None:
            return out
        v = vec_from_radec(ra_deg, dec_deg)
        n = int(hours * 60.0 / step_min)
        prev_above: Optional[bool] = None
        for i in range(n + 1):
            jd = jd_now + (i * step_min * 60.0) / 86400.0
            try:
                from mbdsdr_ai.celestial_geometry import azalt_from_vec
                az, alt = azalt_from_vec(j2000_to_altaz(v, gs, jd))
            except Exception as exc:
                _log.debug("升降扫描单点换算失败，跳过该采样: %s", exc)
                continue
            above = alt > threshold_alt_deg
            if prev_above is False and above and out["rise_jd"] is None:
                out["rise_jd"] = jd
            if prev_above is True and not above and out["set_jd"] is None:
                out["set_jd"] = jd
            prev_above = above
            if out["rise_jd"] is not None and out["set_jd"] is not None:
                break
        return out

    #: 中国星官名不重复进「当前文化星名」行：卡片既有的 ``star_culture``
    #: 默认中文名已经承担了这一套口径，同一颗星不在一张卡里报两种中文名。
    _CULTURE_NAME_SKIP = (_constel.SYSTEM_CHINESE,)

    def _culture_names_for_hip(self, hip, max_cultures: int = 3) -> str:
        """当前开启文化下该 HIP 的星名，形如 ``日本：枢 · 印度：ध्रुवः``。

        只查 ``self.constellation_systems()`` 里的文化；每种文化取一个名字
        （优先 ``native``，其次 ``zh``/``en``，再退到任意非空字段），最多
        ``max_cultures`` 个。没有名字、坏数据或异常一律返回空串（卡片少一行
        而不是整卡报错）。中国星官见 ``_CULTURE_NAME_SKIP``。
        """
        try:
            hip = int(hip)
        except (TypeError, ValueError):
            return ""
        if hip <= 0:
            return ""
        try:
            from mbdsdr_ai.skyengine.sky_culture import names_for_hip
            enabled = set(self.constellation_systems())
            all_names = names_for_hip(hip) or {}
        except Exception as exc:
            _log.debug("文化星名查询失败，卡片少一行: %s", exc)
            return ""
        if not isinstance(all_names, dict):
            return ""
        try:
            limit = int(max_cultures)
        except (TypeError, ValueError):
            return ""
        if limit <= 0:
            return ""
        bits: List[str] = []
        for pack_id, entry in all_names.items():
            if pack_id not in enabled or pack_id in self._CULTURE_NAME_SKIP:
                continue
            if not isinstance(entry, dict):
                continue
            name = ""
            for key in ("native", "zh", "en"):
                value = entry.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
            if not name:
                for value in entry.values():
                    if isinstance(value, str) and value.strip():
                        name = value.strip()
                        break
            if not name:
                continue
            try:
                tag = str(_constel.system_info(pack_id).get("tag") or pack_id)
            except Exception as exc:
                _log.debug("文化系统名读取失败，标签退回 id %s: %s", pack_id, exc)
                tag = str(pack_id)
            bits.append(f"{tag}：{name}")
            if len(bits) >= limit:
                break
        return " · ".join(bits)

    def _body_context_key(self):
        """信息卡的上下文指纹：时刻（分钟粒度）+ 站址三元组。

        分钟粒度是刻意取舍：1× 实时下每帧时刻都变，按秒重算会让 24 h
        升降扫描每帧跑一次；跳时（≥1 分钟）和换址仍能立刻识别。
        """
        jd = self._current_jd()
        obs = self._observer or {}
        return (int(math.floor(jd * 1440.0)), obs.get("lat"), obs.get("lon"),
                obs.get("alt_m"), self._dso_profile)

    def _ensure_body_info_current(self) -> None:
        """跳时/换址后重算选中天体信息卡；上下文未变则复用（不重扫升降）。"""
        if not self._picked_body:
            return
        key = self._body_context_key()
        if key == self._body_info_key:
            return
        self._build_body_info(self._picked_body)
        self._body_info_key = key

    def _build_body_info(self, body: Dict[str, object]) -> None:
        """构建行星信息卡字段 (Stellarium 规格同款行: Mag/Dist/RaDec/AzAlt/
        Visibility)。无值给占位, 不编造。"""
        info: Dict[str, object] = {
            "kind": body.get("kind"), "title": "", "kind_label": "",
            "aliases": [], "mag": None, "dist_text": "—",
            "ra": None, "dec": None, "rise": None, "set": None,
            "desc": "",
        }
        kind = body.get("kind")
        if kind == "planet":
            key = str(body.get("key"))
            jd = self._current_jd()
            pos = self._planet_positions(jd).get(key)
            if pos is None:
                # 没算过 ≠ 观测到的「不升不落」：缺历表时卡片必须说未知。
                info["rise_set_unknown"] = "未知（历表缺测，未计算升降）"
            if key == "moon":
                # 月球走同一条历表（compute_all 含 moon）与同一张信息卡骨架，
                # 但它不是行星：标题给中文"月亮"、类别标"Moon"。_PLANET_STYLE
                # 无 moon 项，这里显式补齐而不塞进行星样式表——塞进去会让
                # _draw_planets 给月球多画一颗行星点，与 _draw_celestial_bodies
                # 的大标记重叠（月球由后者专画）。
                info["title"] = "月亮"
                info["kind_label"] = "Moon"
                info["aliases"] = ["Luna"]
            else:
                zh = str(body.get("zh") or _PLANET_STYLE.get(key, {}).get("zh", key))
                info["title"] = zh
                info["kind_label"] = "Planet"
                info["aliases"] = [key.capitalize()]
            if pos is not None:
                info["mag"] = float(pos.magnitude)
                info["ra"] = float(pos.ra_deg)
                info["dec"] = float(pos.dec_deg)
                info["dist_text"] = format_distance_au(pos.distance_au)
                if key == "moon":
                    # 照度 = 0.5*(1+cos 相位角)，直接从历表已有的相位角导出，
                    # 是月球最直观的一条事实（满/弦/新月），不引入新模型。
                    # 相位角缺测时如实写「月相未知」，不拿 0（新月）冒充。
                    pa = pos.phase_angle_deg
                    if pa is None or not math.isfinite(float(pa)):
                        info["desc"] = (
                            f"月相未知（历表未提供相位角）· "
                            f"视直径 "
                            f"{format_arcsec(pos.angular_diameter_arcsec)} · "
                            f"Meeus ch.47 月球理论 (J2000 视位置)")
                    else:
                        illum = 0.5 * (1.0 + math.cos(math.radians(pa)))
                        info["desc"] = (
                            f"照度 {format_percent(illum)} · "
                            f"视直径 "
                            f"{format_arcsec(pos.angular_diameter_arcsec)} · "
                            f"相位角 {format_angle_deg(pa)} · "
                            f"Meeus ch.47 月球理论 (J2000 视位置)")
                else:
                    info["desc"] = (
                        f"视直径 {format_arcsec(pos.angular_diameter_arcsec)} · "
                        f"相位角 {format_angle_deg(pos.phase_angle_deg)} · "
                        f"Meeus 低精度历表 (J2000 视位置)")
                rs = self._body_rise_set(pos.ra_deg, pos.dec_deg, jd)
                info["rise"] = rs["rise_jd"]
                info["set"] = rs["set_jd"]
        elif kind == "star":
            if body.get("ra_deg") is not None:
                # 全天星表选中：数据来自当帧 select_for_view 或搜索结果行，
                # 不另查第二套坐标/第二份星等。
                name = str(body.get("name") or "")
                label = name if name else f"HYG {body.get('hyg_id')}"
                c = _stars.star_culture(name) if name else None
                info["title"] = c["zh"] if c else label
                info["kind_label"] = "恒星"
                info["aliases"] = [name] if name else []
                info["mag"] = float(body["vmag"])
                info["ra"] = float(body["ra_deg"])
                info["dec"] = float(body["dec_deg"])
                dist_pc = float(body.get("dist_pc") or 0.0)
                info["dist_text"] = (format_distance_ly(dist_pc * 3.26156)
                                     if dist_pc > 0 else "—")
                jd = self._current_jd()
                rs = self._body_rise_set(info["ra"], info["dec"], jd)
                info["rise"] = rs["rise_jd"]
                info["set"] = rs["set_jd"]
                desc_bits = []
                if body.get("spect"):
                    desc_bits.append(f"光谱型 {body['spect']}")
                con = _constel.CONSTELLATION_NAMES.get(str(body.get("con") or ""), "")
                if con:
                    desc_bits.append(f"星座 {con}")
                culture_names = self._culture_names_for_hip(body.get("hip"))
                if culture_names:
                    desc_bits.append(culture_names)
                if c and c.get("note"):
                    desc_bits.append(c["note"])
                desc_bits.append("HYG v4.1")
                info["desc"] = " · ".join(desc_bits)
            else:
                # 兼容旧 body（只有 key）：仅内置具名星能查到
                name = str(body.get("key"))
                star = _constel.merged_star_index().get(name)
                if star is not None:
                    c = _stars.star_culture(name)
                    info["title"] = c["zh"] if c else name
                    info["kind_label"] = "恒星"
                    info["aliases"] = [name]
                    info["mag"] = float(star.vmag)
                    info["ra"] = float(star.ra_deg)
                    info["dec"] = float(star.dec_deg)
                    info["dist_text"] = (format_distance_ly(star.dist_ly)
                                         if star.dist_ly > 0 else "—")
                    jd = self._current_jd()
                    rs = self._body_rise_set(star.ra_deg, star.dec_deg, jd)
                    info["rise"] = rs["rise_jd"]
                    info["set"] = rs["set_jd"]
                    desc_bits = []
                    if star.spect:
                        desc_bits.append(f"光谱型 {star.spect}")
                    if c and c.get("note"):
                        desc_bits.append(c["note"])
                    if desc_bits:
                        info["desc"] = " · ".join(desc_bits)
        elif kind == "dso":
            name = str(body.get("key"))
            entry = self._dso_entry(name)
            info["title"] = dso_label_text(entry) if entry is not None else name
            # 星表点选来的 body 只带 kind/key/ra/dec；类型从星表补齐
            dso_type = (body.get("dso_type")
                        or (entry.dso_type if entry is not None else None)
                        or "Deep Sky Object")
            info["kind_label"] = str(dso_type).replace("_", " ").title()
            if entry is not None:
                aliases = []
                for attr in ("name", "name_en"):
                    value = str(getattr(entry, attr, "") or "").strip()
                    if value and value != info["title"] and value not in aliases:
                        aliases.append(value)
                for attr in ("aliases_en", "aliases_zh"):
                    values = getattr(entry, attr, ()) or ()
                    for raw in values:
                        value = str(raw or "").strip()
                        if value and value != info["title"] and value not in aliases:
                            aliases.append(value)
                info["aliases"] = aliases
                mag = dso_magnitude(entry)
                if mag is not None:
                    info["mag"] = mag
                info["ra"] = float(entry.ra_deg)
                info["dec"] = float(entry.dec_deg)
                size = dso_size_arcmin(entry)
                bits = [("角大小 " + format_arcmin(size)) if size is not None
                        else "角大小 未知"]
                dist_ly = dso_distance_ly(entry)
                if dist_ly is not None:
                    distance_text = format_dso_distance_ly(dist_ly)
                    info["dist_text"] = f"约 {distance_text} ly（目录视差）"
                    bits.append(
                        f"距离 约 {distance_text} 光年"
                        f"（目录视差）")
                if str(dso_type) == "galaxy":
                    ratio = dso_axis_ratio(entry)
                    src = dso_axis_ratio_source(entry)
                    if ratio is None or src == AXIS_RATIO_SOURCE_UNKNOWN:
                        bits.append("轴比未知")
                    else:
                        tag = ("目录" if src == AXIS_RATIO_SOURCE_CATALOG
                               else "估计")
                        bits.append(f"轴比 {ratio:.2f}（{tag}）")
                    # 只有目录给出位置角时才写；缺失不占位（轴比未知已够）。
                    pa = dso_position_angle(entry)
                    if pa is not None:
                        digits = 0 if pa.is_integer() else 1
                        bits.append(
                            f"长轴方向 {format_angle_deg(pa, digits)}（目录）")
                if mag is None:
                    bits.append("星等未知")
                elif getattr(entry, "magnitude_band", ""):
                    bits.append(f"星等波段 {entry.magnitude_band}")
                bits.append("公开星表数据")
                info["desc"] = " · ".join(bits)
                jd = self._current_jd()
                rs = self._body_rise_set(entry.ra_deg, entry.dec_deg, jd)
                info["rise"] = rs["rise_jd"]
                info["set"] = rs["set_jd"]
        elif kind == "sun":
            # 太阳走与行星同一张卡骨架：RA/Dec、视直径、距离来自
            # solar_system.get_sun_position；缺历表如实留占位。
            s = self._sun or {}
            info["title"] = "太阳"
            info["kind_label"] = "Star"
            info["aliases"] = ["Sol"]
            info["mag"] = -26.74          # 标准视星等常数（非历表计算）
            ra_s = s.get("ra_deg")
            de_s = s.get("dec_deg")
            if ra_s is not None and de_s is not None:
                try:
                    info["ra"], info["dec"] = float(ra_s), float(de_s)
                except (TypeError, ValueError):
                    pass
            if info["ra"] is None or info["dec"] is None:
                # 缺太阳历表时根本没做 24h 扫描，不能报成「拱极或不可见」。
                info["rise_set_unknown"] = "未知（太阳历表缺测，未计算升降）"
            dist_au = s.get("distance_au")
            if dist_au:
                info["dist_text"] = format_distance_au(float(dist_au), digits=5)
            dia = s.get("diameter_deg")
            if dia:
                info["desc"] = (f"视直径 {format_arcmin(float(dia) * 60.0)} · "
                                f"视星等 -26.74（标准常数） · "
                                f"solar_system 视位置")
            else:
                info["desc"] = "太阳历表缺测：只给方位/高度"
            if info["ra"] is not None and info["dec"] is not None:
                jd = self._current_jd()
                rs = self._body_rise_set(info["ra"], info["dec"], jd,
                                         threshold_alt_deg=-0.833)
                info["rise"] = rs["rise_jd"]
                info["set"] = rs["set_jd"]
                info["rise_set_frame"] = "几何 -0.833°"
        self._body_info = info

    def _dso_entry(self, name: str):
        return self._dso_catalog().get(name)

    def _draw_body_info(self, painter: QPainter):
        """行星/恒星/DSO 信息卡: 与卫星卡同骨架 (Stellarium 规格)。"""
        # 跳时/换址后先让卡片跟上当前历表与站址，再取绘制数据。
        self._ensure_body_info_current()
        body = self._picked_body
        info = self._body_info or {}
        if not body or not info:
            self._info_card_rect = None
            self._info_close_rect = None
            self._info_action_rects = {}
            self._ask_rect = None
            return
        # 高亮环: 实时位置重算 (快转时跟着走)
        gs = self._ground_station()
        if gs is not None and info.get("ra") is not None:
            try:
                from mbdsdr_ai.celestial_geometry import azalt_from_vec
                v = j2000_to_altaz(vec_from_radec(info["ra"], info["dec"]),
                                   gs, self._current_jd())
                az, alt = azalt_from_vec(v)
                # None = 选中天体在视轴背面：不兜到中心画假环，信息卡照常出。
                pos = self._sky_to_screen_finite(
                    az, max(self._display_alt_deg(alt), -2.0))
            except Exception as exc:
                _log.debug("选中高亮环位置换算失败，本帧不画环: %s", exc)
                pos = None
            if pos is not None:
                # 选中环同样是静态的：不再按 2s 呼吸缩放（理由同上）。
                rr = max(1.0, breathing_ring_radius(0.0, 16.0))
                pen = QPen(self._colors["accent"], 2, Qt.DashLine)
                pen.setCapStyle(Qt.RoundCap)
                painter.save()
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(pos, rr, rr)
                painter.restore()

        _t = tokens()

        def _hm(jd):
            if jd is None:
                return "..:.."
            return format_utc_time(_jtime.jd_to_unix(jd))

        rise = info.get("rise"); sset = info.get("set")
        if info.get("rise_set_unknown"):
            vis = str(info["rise_set_unknown"])
        elif rise is None and sset is None:
            vis = "24h 内无升降 (拱极或不可见)"
        else:
            vis = f"升 {_hm(rise)}   落 {_hm(sset)}"
        # 实时方位/高度必须在算卡宽之前求出：kv 里若先塞占位符 "—"，
        # box_w 按 "—" 算，绘制时再换成 "323.5° NW 几何…/视(折射)…"
        # 就会把这一行右端切掉（用户点名的「那一行字儿被切掉了」）。
        azalt_text = "—"
        if gs is not None and info.get("ra") is not None:
            try:
                from mbdsdr_ai.celestial_geometry import azalt_from_vec
                vv = j2000_to_altaz(vec_from_radec(info["ra"], info["dec"]),
                                    gs, self._current_jd())
                az, alt = azalt_from_vec(vv)
                azalt_text = f"{format_azimuth(az)}  {self._format_alt_pair(alt)}"
            except Exception as exc:
                _log.debug("信息卡实时方位/高度换算失败，显示占位: %s", exc)
                azalt_text = "—"
        kv = [
            ("星等 (mag)", "—" if info.get("mag") is None
             else format_magnitude(info["mag"])),
            ("距离", str(info.get("dist_text") or "—")),
            ("赤经/赤纬",
             f"{format_hms_ra(info['ra'])}  {format_dms_deg(info['dec'])}"
             if info.get("ra") is not None else "—"),
            ("方位/高度（视/几何，0°=北）", azalt_text),
            ("升起/落下 (UTC)" + (f" · {info['rise_set_frame']}"
                                 if info.get("rise_set_frame") else ""), vis),
        ]

        painter.save()
        painter.setFont(self._font)
        fm = QFontMetrics(self._font)
        pad = 12.0
        close_reserve = 26.0
        key_col_w = max(fm.horizontalAdvance(k) for k, _ in kv)

        head = [str(info.get("title") or ""),
                _kind_label_zh(info.get("kind_label") or ""),
                "又名：" + " · ".join(info.get("aliases") or ["—"])]
        widths = [fm.horizontalAdvance(t) for t in head]
        widths += [key_col_w + 10 + fm.horizontalAdvance(v) for _, v in kv]
        raw_desc = str(info.get("desc") or "")
        body_w = max(widths)   # 卡宽由键值行决定; 描述换行适配, 不撑宽
        box_w = body_w + pad * 2 + close_reserve
        text_w = box_w - pad * 2 - close_reserve

        # 描述换行（与卫星卡同款）：长口径注记不再把卡撑出屏
        desc_lines: List[str] = []
        if raw_desc:
            cur = ""
            for ch in raw_desc:
                if ch == "\n":
                    desc_lines.append(cur); cur = ""; continue
                if fm.horizontalAdvance(cur + ch) > text_w and cur:
                    desc_lines.append(cur); cur = ch
                else:
                    cur += ch
            if cur:
                desc_lines.append(cur)
            if len(desc_lines) > 6:
                desc_lines = desc_lines[:6]
                desc_lines[-1] = desc_lines[-1].rstrip("。，,;； ") + " …"

        row_h = 17.0
        # 多留一行给「问模型」入口：点完星之后往哪走，不能是个死胡同
        n_rows = 3 + len(kv) + (len(desc_lines) + 1 if desc_lines else 0) + 1
        box_h = n_rows * row_h + 18
        box_x, box_y = 14.0, 40.0
        bg = QColor(_t.COLORS["card_1"])
        bg.setAlpha(235)
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(self._colors["accent"], 1))
        painter.drawRoundedRect(QRectF(box_x, box_y, box_w, box_h), 6, 6)
        self._info_card_rect = QRectF(box_x, box_y, box_w, box_h)

        self._info_close_rect = QRectF(box_x + box_w - close_reserve,
                                       box_y + 3, 20, 20)
        painter.setPen(QPen(QColor(_t.COLORS["gray_300"]), 1))
        painter.drawText(self._info_close_rect, Qt.AlignCenter, "×")

        ty = box_y + 18
        f = QFont(self._font); f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor(_t.COLORS["accent"]))
        painter.drawText(QPointF(box_x + pad, ty), head[0])
        ty += row_h
        painter.setFont(self._font)
        painter.setPen(QColor(_t.COLORS["gray_300"]))
        painter.drawText(QPointF(box_x + pad, ty), head[1])
        ty += row_h
        painter.drawText(QPointF(box_x + pad, ty), head[2])
        ty += row_h

        key_pen = QColor(_t.COLORS["gray_300"])
        val_pen = QColor(_t.COLORS["text_primary"])
        for idx, (k, v) in enumerate(kv):
            # 键名中文化后判据必须跟着改：原来写死英文前缀 "Az/Alt (视/几何"，
            # 改名后这一行永远显示 "—"，点了星却看不到它此刻在天上哪儿。
            if k.startswith(("方位/高度", "Az/Alt")):
                # 用预计算的实时坐标（同一坐标链，几何/视高度两个口径），
                # 卡宽已按这个真实长度算过，不会再裁字。
                v = azalt_text
            painter.setPen(key_pen)
            painter.drawText(QPointF(box_x + pad, ty), k)
            painter.setPen(val_pen)
            painter.drawText(QPointF(box_x + pad + key_col_w + 10, ty), v)
            ty += row_h

        if desc_lines:
            ty += row_h - 8
            painter.setPen(key_pen)
            for dl in desc_lines:
                painter.drawText(QPointF(box_x + pad, ty), dl)
                ty += row_h
        painter.restore()

        # 「问模型」入口：只是把问题填进对话栏，用户按回车才发。
        # 不自动执行、不预制向导 —— 能力而非流程（用户 2026-11-04 铁律）。
        title = str(info.get("title") or "这颗星")
        ask = "问模型：%s 有什么故事？   ›" % title
        ask_rect = QRectF(box_x + pad, ty + 2, text_w, row_h + 6)
        painter.save()
        ask_bg = QColor(self._colors["accent"])
        ask_bg.setAlpha(38)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(ask_bg))
        painter.drawRoundedRect(ask_rect, 4, 4)
        painter.setPen(QColor(self._colors["accent"]))
        f_ask = QFont(self._font)
        f_ask.setPointSize(max(8, f_ask.pointSize() - 1))
        painter.setFont(f_ask)
        painter.drawText(ask_rect.adjusted(8, 0, -4, 0),
                         int(Qt.AlignLeft | Qt.AlignVCenter), ask)
        painter.restore()
        self._ask_rect = ask_rect

    @staticmethod
    def _parse_distance_km(obj: SkyObject) -> Optional[float]:
        """从对象文案读距离（**兜底路径**）；读不到返回 None。

        主路径是 ``SkyObject.range_km``（sgp4 原值，见 ``_build_selected_info``）；
        这里只服务「外部 set_objects 只喂了 description」的兼容场景。文案由
        ``format_satellite_description`` 生成时必含「距离 X km」，缺这行就返回
        None，信息卡显示「—」，绝不拿 0.00 km 冒充。
        """
        import re
        m = re.search(r"距离\s*([0-9,]+(?:\.[0-9]+)?)\s*km",
                      obj.description or "")
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                pass
        return None

    @staticmethod
    def _estimate_doppler_hz(obj: SkyObject) -> Optional[float]:
        """多普勒偏移 (Hz)；频率未登记或径向速度未知时返回 None。

        径向速度优先取 ``obj.range_rate_kms``（sgp4 原值，全精度）。
        文本正则只是**兜底**（兼容只喂了 description 的外部构造路径），
        它只能拿到 2 位小数，不再是主路径。
        """
        hz = obj.frequency_hz
        if hz is None or hz <= 0:
            return None
        rr = getattr(obj, "range_rate_kms", None)
        if rr is None:
            import re
            m = re.search(r"径向速度\s*([+-]?[0-9.]+)\s*km/s",
                          obj.description or "")
            if m:
                try:
                    rr = float(m.group(1))
                except ValueError:
                    rr = None
            if rr is None:
                m = re.search(r"v_rel\s*=?\s*(-?[0-9.]+)\s*m/s",
                              obj.description or "")
                if m:
                    try:
                        rr = float(m.group(1)) / 1000.0
                    except ValueError:
                        rr = None
        if rr is None:
            return None
        c = 299792458.0
        return -float(rr) * 1000.0 * hz / c

    def _draw_antenna_beam(self, painter: QPainter):
        # 沉浸态不画波束：星象仪是"看天"，未跟踪时的默认指向块（正北 45°）
        # 在画面正中糊一块灰色四边形，会被误读成渲染故障。
        if self._immersive:
            return
        if not getattr(self._antenna, "has_pointing", False):
            return
        if self._antenna.elevation_deg <= 0:
            return
        half_bw = self._antenna.beamwidth_deg / 2.0
        # 背向相机的角点投影是 inf，_sky_to_screen 会兜到屏幕正中——四个角
        # 全兜到同一点就退化成一个「中心的灰块」。这里改用 finite 版本，
        # 任一角点不可投影就整块不画（宁缺，不造假）。
        corners = [
            self._sky_to_screen_finite(self._antenna.azimuth_deg - half_bw,
                                       self._antenna.elevation_deg + half_bw),
            self._sky_to_screen_finite(self._antenna.azimuth_deg + half_bw,
                                       self._antenna.elevation_deg + half_bw),
            self._sky_to_screen_finite(self._antenna.azimuth_deg + half_bw,
                                       max(0, self._antenna.elevation_deg - half_bw)),
            self._sky_to_screen_finite(self._antenna.azimuth_deg - half_bw,
                                       max(0, self._antenna.elevation_deg - half_bw)),
        ]
        if any(c is None for c in corners):
            return
        painter.save()
        painter.setBrush(QBrush(self._colors["antenna_beam"]))
        painter.setPen(Qt.NoPen)
        path = QPainterPath()
        path.moveTo(corners[0])
        for c in corners[1:]:
            path.lineTo(c)
        path.closeSubpath()
        painter.drawPath(path)
        painter.restore()

    def _draw_antenna_pointer(self, painter: QPainter):
        # 沉浸态（星象仪）：未跟踪时的默认指向（正北 45°）会被误读成渲染故障
        # ——正中一个「十字 + 圆点」，正是用户报的"一根竖线中间一个点"。
        # 波束层早已为同一原因在沉浸态主动不画，指针层必须同一道守卫。
        if self._immersive:
            return
        if not getattr(self._antenna, "has_pointing", False):
            return
        if self._antenna.elevation_deg <= 0:
            return
        # 天线指向在视轴背面时，_sky_to_screen 会把人指向兜到屏幕正中，画成
        # 「一根竖线 + 中心圆点」——这正是用户报的"中间总有一根线带个点"。
        # 指向不在当前视场就如实不画。
        pos = self._sky_to_screen_finite(self._antenna.azimuth_deg,
                                         self._antenna.elevation_deg)
        if pos is None or not self._on_screen(pos, margin=16):
            return
        painter.save()
        painter.setPen(QPen(self._colors["antenna"], 2))
        s = 12
        painter.drawLine(QPointF(pos.x() - s, pos.y()),
                         QPointF(pos.x() - 4, pos.y()))
        painter.drawLine(QPointF(pos.x() + 4, pos.y()),
                         QPointF(pos.x() + s, pos.y()))
        painter.drawLine(QPointF(pos.x(), pos.y() - s),
                         QPointF(pos.x(), pos.y() - 4))
        painter.drawLine(QPointF(pos.x(), pos.y() + 4),
                         QPointF(pos.x(), pos.y() + s))
        painter.setBrush(QBrush(self._colors["antenna"]))
        painter.drawEllipse(pos, 3, 3)
        if self._antenna.is_tracking and self._antenna.target_name:
            painter.setPen(self._colors["antenna"])
            painter.setFont(self._font)
            painter.drawText(QPointF(pos.x() + 16, pos.y() - 8),
                             f"跟踪: {self._antenna.target_name}")
        painter.restore()

    def _draw_trajectories(self, painter: QPainter):
        """卫星轨迹（半透明虚线，端部淡出）。

        只画地平线以上的可见段：按 ``split_visible_track`` 把序列拆成若干段，
        每段两端精确截到 el=0（不再"滤掉地平以下点后连折线"，那会在落/升之间
        拉出横跨天空的直弦）。端部 ~15% 段数做 alpha 渐入/渐出，中段满
        alpha=110。逐段插 alpha，n 段 n-1 条线段。
        """
        painter.save()
        for name, points in self._trajectories.items():
            if len(points) < 2:
                continue
            color = self._colors["sat_weather"]
            for obj in self._objects:
                if obj.name == name:
                    color = QColor(obj.color) if obj.color else color
                    break
            for run in split_visible_track(points):
                # 逐点投影；背向相机的点（视轴背面）在 _sky_to_screen 下会
                # 被兜到屏幕正中，若直接连线就会出现「所有轨迹汇聚到中心一点」
                # 的假图案。这里在 None 处断开，绝不跨背后连线。
                seg = []
                for az, el in run:
                    p = self._sky_to_screen_finite(az, el)
                    if p is None:
                        if len(seg) >= 2:
                            self._draw_traj_run(painter, seg, color)
                        seg = []
                        continue
                    seg.append(p)
                if len(seg) >= 2:
                    self._draw_traj_run(painter, seg, color)
        painter.restore()

    def _draw_traj_run(self, painter: QPainter, seg: List[QPointF],
                       color: QColor) -> None:
        """画一段连续可投影的轨迹（端部淡出，中段满 alpha）。"""
        n = len(seg)
        for i in range(n - 1):
            a = _traj_alpha(i, n)
            c = QColor(color.red(), color.green(), color.blue(), a)
            painter.setPen(QPen(c, 1, Qt.DashLine))
            painter.drawLine(seg[i], seg[i + 1])

    def _draw_heatmap(self, painter: QPainter):
        """热力图：仅当外部喂入真实射频扫描数据时才绘制。

        由 paintEvent 在 ``_show_heatmap`` 为真时调用（``set_heatmap`` 按
        数据是否为空同步该标志）；本层不再自持第二道开关。
        """
        if not self._heatmap:
            return
        painter.save()
        painter.setPen(Qt.NoPen)
        for cell in self._heatmap:
            if cell.elevation_deg <= 0:
                continue
            pos = self._sky_to_screen_finite(cell.azimuth_deg,
                                             cell.elevation_deg)
            if pos is None:
                continue        # 视轴背面：兜到中心会变成一堆假热点
            # 完全在视口外的不提交（半径 15px，边缘部分可见仍保留）
            if not self._on_screen(pos, 15.0):
                continue
            norm = max(0.0, min(1.0, (cell.signal_db + 100) / 70))
            lo, mid, hi = (self._colors["heatmap_low"],
                           self._colors["heatmap_mid"],
                           self._colors["heatmap_high"])
            if norm < 0.5:
                t = norm * 2
                c = QColor(int(lo.red() * (1 - t) + mid.red() * t),
                           int(lo.green() * (1 - t) + mid.green() * t),
                           int(lo.blue() * (1 - t) + mid.blue() * t), 80)
            else:
                t = (norm - 0.5) * 2
                c = QColor(int(mid.red() * (1 - t) + hi.red() * t),
                           int(mid.green() * (1 - t) + hi.green() * t),
                           int(mid.blue() * (1 - t) + hi.blue() * t), 80)
            painter.setBrush(QBrush(c))
            painter.drawEllipse(pos, 15, 15)
        painter.restore()

    def _immersive_card_geometry(self) -> dict:
        """沉浸态读数卡的几何 + 内容（绘制与浮层避让的唯一事实源）。

        主窗口要让 AI 回复卡避开这块卡片，而窗口刚 resize、还没重绘时
        ``_immersive_card_rect`` 仍是上一个尺寸的旧值——所以几何必须能独立
        算出来，不能只信上一次 paint 留下的矩形（实测 1600→1000 时避让失效，
        回复卡直接压在「时间/位置/星等」上）。
        """
        # 时钟跟时间引擎走：时间穿梭 / ☾ 今夜 下还写墙钟就是假读数。
        # 与 IDE 状态卡同一判据：模拟时刻与真实时刻分叉就显式标「模拟」。
        now_unix = self._engine_unix()
        clock = format_local_time(now_unix, fmt="%H:%M")
        if abs(now_unix - time.time()) > 2.0:
            clock += " · 模拟"
        # 日期必须跟着时间引擎走：能跳到任意一天时，只写 "20:00 · 模拟"
        # 会让人分不清是今晚还是三个月后的那晚。星期用中文，不靠系统 locale。
        try:
            _local = datetime.fromtimestamp(now_unix)
            date_text = (f"{_local.year}-{_local.month:02d}-{_local.day:02d}"
                         f" 周{'一二三四五六日'[_local.weekday()]}")
        except (OverflowError, OSError, ValueError):
            date_text = ""
        place = ("示例位置 · 未校准" if self._site_note
                 else format_observer_chip(self._observer))
        hidden = self._stars_hidden_by_daylight()
        if self._site_note and self._sun_alt_deg() is None:
            # 示例位置历表没就绪：说「没算出来」，别冒充「白天」
            stars = "天色未算 · 暂不显示星"
        else:
            stars = star_catalog_status_text(self._star_sel, hidden)
        sun_alt = self._sun["alt"] if self._sun else None
        phase = (sky_phase_word(self._display_alt_deg(sun_alt))
                 if sun_alt is not None else "—")
        rows = (("位置", place), ("星空", stars), ("天色", phase))

        f_big = QFont(self._font)
        f_big.setPointSize(15)
        f_small = QFont(self._font)
        f_small.setPointSize(9)
        fm_big = QFontMetrics(f_big)
        fm_small = QFontMetrics(f_small)
        text_w = fm_big.horizontalAdvance(clock)
        text_w = max(text_w, fm_small.horizontalAdvance(date_text) + 14)
        for k, v in rows:
            text_w = max(text_w,
                         fm_small.horizontalAdvance(f"{k}  {v}") + 14)
        card_w = min(max(196.0, float(text_w) + 30.0),
                     max(120.0, float(self.width()) - 24.0))
        row_h = 18.0
        # 操作提示改放画面底边的角标（_draw_bottom_chips），不占信息卡：
        # 地平线以下那片黑色正好用来承载"能干什么"，卡片也不再被压。
        # 时钟下面多一行日期（16px），行序：时钟 → 日期 → 位置/星空/天色。
        card_h = 26.0 + 16.0 + row_h * len(rows) + 8.0
        x = 12.0
        y = max(12.0, float(self.height()) - card_h - 12.0)
        return {"clock": clock, "date_text": date_text, "rows": rows,
                "f_big": f_big, "f_small": f_small, "row_h": row_h,
                "rect": QRectF(x, y, card_w, card_h)}

    def immersive_card_rect(self) -> QRectF:
        """左下读数卡当前占用矩形（布局避让用；尺寸随窗口变，随时可算）。"""
        try:
            return QRectF(self._immersive_card_geometry()["rect"])
        except Exception as exc:  # pragma: no cover - 字体/历表异常不外溢到布局
            _log.debug("沉浸卡几何计算失败，按空矩形避让: %s", exc)
            return QRectF()

    def _draw_immersive_card(self, painter: QPainter) -> None:
        """沉浸态左下紧凑卡：现在几点 / 我在哪 / 头顶几颗星 / 什么天色。

        星象仪是给"不懂星象仪原理的人"用的界面，读数只回答最朴素的问题；
        视轴、受晒、调谐、数据源这些工程读数留在 IDE 形态的完整状态卡里，
        不在这里挤掉星空。数值全部走既有格式化函数，不另拼一套口径。
        """
        painter.save()
        _t = tokens()
        # 卡片底恒为深色半透明：文字不跟天色走（见 _card_ink）。
        ink = self._card_ink()
        label_col = QColor(_t.COLORS["gray_100"])
        # 沉浸卡没有任何可滚动内容：清掉旧拾取矩形，免得滚轮/点击在空白处
        # 命中一张已经不在屏幕上的卡。
        self._status_card_rect = QRectF()

        geo = self._immersive_card_geometry()
        clock = geo["clock"]
        date_text = geo["date_text"]
        rows = geo["rows"]
        f_big = geo["f_big"]
        f_small = geo["f_small"]
        row_h = geo["row_h"]
        rect = geo["rect"]
        x, y, card_w, card_h = rect.x(), rect.y(), rect.width(), rect.height()

        # 单独记一份给底部角标避让；_status_card_rect 仍保持空（沉浸卡
        # 不参与滚轮/点选拾取），两件事别混在一个矩形里。
        self._immersive_card_rect = QRectF(rect)
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(150)
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
        painter.drawRoundedRect(QRectF(x, y, card_w, card_h), 8, 8)

        painter.setFont(f_big)
        painter.setPen(ink)
        painter.drawText(QRectF(x + 14.0, y + 6.0, card_w - 28.0, 24.0),
                         int(Qt.AlignLeft | Qt.AlignVCenter), clock)
        painter.setFont(f_small)
        if date_text:
            painter.setPen(label_col)
            painter.drawText(QRectF(x + 14.0, y + 28.0, card_w - 28.0, 16.0),
                             int(Qt.AlignLeft | Qt.AlignVCenter), date_text)
        cy = y + 46.0
        for k, v in rows:
            painter.setPen(label_col)
            painter.drawText(QRectF(x + 14.0, cy, 48.0, row_h),
                             int(Qt.AlignLeft | Qt.AlignVCenter), k)
            painter.setPen(ink)
            painter.drawText(QRectF(x + 68.0, cy, card_w - 82.0, row_h),
                             int(Qt.AlignLeft | Qt.AlignVCenter), v)
            cy += row_h
        painter.restore()
        # 地平线以下的空间不是"留白"，是给人的落脚处：操作提示与视野
        # 状态贴底边放（对齐原型 .corner-chip.loc / .corner-chip.time）。
        self._draw_bottom_chips(painter)

    def _draw_bottom_chips(self, painter: QPainter) -> None:
        """底部角标：把操作提示与"现在能看多宽"放到下方空白区。

        用户原话：「『全天 160 度』啥意思？我没明白，它不得往下放吗？
        中下面那么大空，你是一点儿都没看吗？」——所以不写 FOV 度数，
        用中文说人话；也不再浮在信息卡上方，改贴画面底边。
        """
        y = float(self.height()) - 34.0
        if y < 4.0:
            return
        _t = tokens()
        painter.save()
        f = QFont(self._font)
        f.setPointSize(9)
        painter.setFont(f)
        fm = QFontMetrics(f)
        ink = QColor(_t.COLORS["gray_100"])
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(175)

        def chip(text: str, x: float) -> float:
            w = float(fm.horizontalAdvance(text)) + 30.0
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(bg))
            painter.drawRoundedRect(QRectF(x, y, w, 24.0), 12.0, 12.0)
            painter.setPen(ink)
            painter.drawText(QRectF(x, y, w, 24.0),
                             int(Qt.AlignCenter), text)
            return w

        hint = "拖动看天 · 滚轮缩放 · 点星星看详情"
        hw = float(fm.horizontalAdvance(hint)) + 30.0
        hx = max(8.0, (float(self.width()) - hw) / 2.0)
        # 窄栏时左下信息卡会一直伸到底边，居中的提示条正好压在卡上
        # （2026-11-10 真机截图：时间/位置文字与"拖动看天"叠成一团）。
        # 先试着挪到卡的右边，右边放不下就整行抬到卡上方；都不行就不画。
        card = (getattr(self, "_immersive_card_rect", None)
                or getattr(self, "_status_card_rect", None))
        if card is not None and card.isValid():
            if QRectF(hx, y, hw, 24.0).intersects(card):
                right = card.right() + 8.0
                if right + hw <= float(self.width()) - 8.0:
                    hx = right
                elif card.top() - 30.0 >= 4.0:
                    y = card.top() - 30.0
                else:
                    hint = ""
        if hint:
            chip(hint, hx)
        # 「视野：整片天 / 拉近看」已并入右下 ⊖⊕ 控件（同一角落只留一处
        # 视图状态）。此前两者都画在底边右侧且矩形几乎完全重合，实拍是
        # 「视野：拉近看」压在 ⊖⊕ 按钮上的乱码；信息也重复了一遍。
        painter.restore()

    def _draw_unlocated_state(self, painter: QPainter) -> None:
        """未定位空态（仅星象仪沉浸态）：把「一片空蓝」变成看得懂的天穹。

        诚实红线：没有观测站就算不出真实方位/高度，所以这里**一颗天体都
        不画**，只画圆形视场与地平大圆这类视角几何（走真实球面投影，
        不依赖站址），再给一个「先看看示例天空」能力位。用户不点，绝不
        偷偷塞默认坐标——能力而非流程，也不冒充"我的位置"。
        """
        self._preview_rect = None
        self._location_rect = None
        if (not self._immersive or self._observer is not None
                or self._site_note):
            return
        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h * 0.46
        radius = min(w * 0.32, h * 0.38)
        if radius < 100.0 or w < 420.0:
            return
        _t = tokens()
        painter.save()

        # 1) 圆形视场轮廓（天圆地圆；只是视场边界，不是天体）
        ring = QColor(_t.COLORS["gray_400"])
        ring.setAlpha(120)
        painter.setPen(QPen(ring, 1.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # 2) 地平大圆弧：alt=0 逐点走同一个球面投影核，视界外断开
        horizon = QColor(_t.COLORS["gray_300"])
        horizon.setAlpha(110)
        painter.setPen(QPen(horizon, 1.4))
        pts = [self._sky_to_screen_finite(float(i % 360), 0.0)
               for i in range(0, 361, 3)]
        for a, b in zip(pts, pts[1:]):
            if a is not None and b is not None:
                painter.drawLine(a, b)

        # 3) 方位字：视角方向，不是天体位置
        f_az = QFont(self._font)
        f_az.setPointSize(9)
        painter.setFont(f_az)
        painter.setPen(QColor(_t.COLORS["gray_200"]))
        for az, letter in ((0.0, "北"), (90.0, "东"),
                           (180.0, "南"), (270.0, "西")):
            p = self._sky_to_screen_finite(az, 0.0)
            if p is not None and 20 <= p.x() <= w - 20 and 20 <= p.y() <= h - 20:
                painter.drawText(QRectF(p.x() - 18, p.y() - 11, 36, 22),
                                 int(Qt.AlignCenter), letter)

        # 4) 说明卡 + 能力按钮
        card_w = min(400.0, w - 48.0)
        card_h = 172.0
        card_x = (w - card_w) / 2.0
        card_y = cy - card_h / 2.0 + radius * 0.10
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(232)
        painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
        painter.setBrush(QBrush(bg))
        painter.drawRoundedRect(QRectF(card_x, card_y, card_w, card_h), 12, 12)

        f_title = QFont(self._font)
        f_title.setPointSize(14)
        f_title.setBold(True)
        painter.setFont(f_title)
        painter.setPen(self._card_ink())
        painter.drawText(QRectF(card_x + 18, card_y + 12, card_w - 36, 28),
                         int(Qt.AlignLeft | Qt.AlignVCenter), "这片天还没定位")

        f_body = QFont(self._font)
        f_body.setPointSize(9)
        painter.setFont(f_body)
        painter.setPen(QColor(_t.COLORS["gray_100"]))
        painter.drawText(QRectF(card_x + 18, card_y + 44, card_w - 36, 56),
                         int(Qt.AlignLeft | Qt.AlignTop),
                         "接上 GNSS，或直接选一个地点，\n"
                         "就能看到你头顶此刻真实的星空。\n"
                         "天还亮着？点右上 ☾ 今夜 切到天黑。")

        # 两枚能力位并排：示例天空（明确标注的示例站址）/ 直接选地点。
        # 空态文案原本写"在设置里填经纬度"，可星象仪是全屏的，设置根本不在
        # 视野里；这里给出和右上「📍 地点」同一个落点。
        accent = QColor(self._colors["accent"])
        fill = QColor(accent)
        fill.setAlpha(46)
        gap = 10.0
        btn_w = (card_w - 36.0 - gap) / 2.0
        btn = QRectF(card_x + 18, card_y + 112, btn_w, 32)
        painter.setPen(QPen(accent, 1))
        painter.setBrush(QBrush(fill))
        painter.drawRoundedRect(btn, 6, 6)
        f_btn = QFont(self._font)
        f_btn.setPointSize(10)
        painter.setFont(f_btn)
        painter.setPen(accent)
        painter.drawText(btn, int(Qt.AlignCenter), "先看看示例天空  ›")
        self._preview_rect = btn

        loc_btn = QRectF(card_x + 18 + btn_w + gap, card_y + 112, btn_w, 32)
        painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(loc_btn, 6, 6)
        painter.setPen(QColor(_t.COLORS["gray_100"]))
        painter.drawText(loc_btn, int(Qt.AlignCenter), "📍 选地点")
        self._location_rect = loc_btn

        f_note = QFont(self._font)
        f_note.setPointSize(8)
        painter.setFont(f_note)
        painter.setPen(QColor(_t.COLORS["gray_300"]))
        painter.drawText(QRectF(card_x + 18, card_y + 148, card_w - 36, 16),
                         int(Qt.AlignCenter),
                         "示例位置会全程标注，不会当成你的位置")
        painter.restore()

    def _draw_info_overlay(self, painter: QPainter):
        """左下角信息卡片。

        内容高度超过视口可用高度时只滚动、不裁掉数据：光标在卡内用滚轮
        上下滚（卡右侧有滚动条）；卡高最多占视口高度减 24px，不挡天空。
        """
        if self._immersive:
            self._draw_immersive_card(painter)
            return
        painter.save()
        _t = tokens()
        card_w = self.INFO_CARD_W
        avail_h = max(120.0, float(self.height()) - 24.0)
        card_h = min(self._status_card_height(), avail_h)
        self._status_card_view_h = card_h
        max_scroll = max(0.0, self._status_card_height() - card_h)
        self._status_card_scroll = min(max(self._status_card_scroll, 0.0),
                                       max_scroll)
        card_x, card_y = 12, self.height() - card_h - 12
        self._status_card_rect = QRectF(card_x, card_y, card_w, card_h)
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(220)
        border = QColor(_t.COLORS["gray_400"])
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(card_x, card_y, card_w, card_h, 6, 6)

        ink = self._card_ink()
        dim = QColor(_t.COLORS["gray_300"])
        label_col = QColor(_t.COLORS["gray_100"])

        # 内容裁剪 + 滚动偏移：行坐标仍按整卡高度算，只平移绘制。
        painter.save()
        painter.setClipRect(QRectF(card_x + 1, card_y + 1,
                                   card_w - 2, card_h - 2))
        painter.translate(0.0, -self._status_card_scroll)
        y = card_y + 20
        painter.setPen(label_col)
        painter.setFont(self._font)
        # 标签跟着来源走：指令角绝不能标成「实测」，模拟服务器也不等于真机。
        has_pt = bool(getattr(self._antenna, "has_pointing", False))
        painter.drawText(card_x + 12, y, antenna_pointing_label(self._antenna))
        painter.setFont(self._mono_font)
        if not has_pt:
            # 没接旋转器就没有指向数据：写「—」而不是把占位的正北 45° 当真值。
            painter.setPen(dim)
            painter.drawText(card_x + 80, y, "—（无指向数据）")
        else:
            painter.setPen(QPen(self._colors["antenna"], 2).color())
            painter.drawText(card_x + 80, y,
                             f"AZ {format_azimuth(self._antenna.azimuth_deg)} "
                             f"EL {format_angle_deg(self._antenna.elevation_deg)}")

        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "可见卫星")
        painter.setFont(self._mono_font)
        visible = sum(1 for o in self._objects
                      if o.visible and o.is_above_horizon())
        painter.setPen(ink)
        painter.drawText(card_x + 80, y, f"{visible} 颗")

        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        # 状态卡给「视高度」（屏幕上实际看到的），标签显式写「视」；
        # 几何高度在选中天体的信息卡里同时给出，不混口径。
        painter.drawText(card_x + 12, y, "太阳高度(视)")
        painter.setFont(self._gnss_label_font)
        painter.setPen(ink)
        sun_alt = self._sun["alt"] if self._sun else None
        painter.drawText(card_x + 80, y,
                         format_angle_deg(self._display_alt_deg(sun_alt))
                         if sun_alt is not None else "--")
        if self._stars_hidden_by_daylight():
            # 明示：白天恒星整层隐藏（近似口径见 stars_hidden_by_daylight）。
            painter.setFont(self._gnss_label_font)
            painter.setPen(label_col)
            painter.drawText(card_x + 150, y, "白天·无恒星")

        y += 20
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "UTC")
        painter.setFont(self._mono_font)
        painter.setPen(dim)
        # 同一张卡上的 UTC / 本地 / 恒星时 / JD 必须来自**同一个时刻基准**。
        # 此前 UTC 与「本地」读注入的墙钟（new_spacetime.get_time_info 只用
        # datetime.now()+NTP，完全无视模拟时间），而恒星时/JD 读 TimeEngine——
        # 一按 ×60 或 +10m，同一张卡就自相矛盾（UTC 12:00 而 JD 已是 12:30）。
        # 现在四行统一由 _current_jd() 反算；只有引擎不可用时才回落到墙钟。
        jd_now = self._current_jd()
        try:
            # JD↔Unix 有 ~20µs 的浮点往返误差；卡片只显示到秒，取整到秒免得
            # 边界上"18:05:00"被截成"18:04:59"（同屏另一个时钟却显示 18:05）。
            sim_unix = round(_jtime.jd_to_unix(jd_now))
            utc_now = datetime.fromtimestamp(sim_unix, tz=timezone.utc)
        except Exception:
            sim_unix = None
            utc_now = self._time_info.get("utc_time") or datetime.now(timezone.utc)
        # 模拟时刻与真实时刻分叉时必须显式标注，否则"看起来是当前时间"。
        tag = str(self._time_info.get("ntp_status", "system"))
        if sim_unix is not None and abs(sim_unix - time.time()) > 2.0:
            tag = "模拟"
        painter.drawText(card_x + 52, y,
                         f"{format_utc_time(utc_now, '%H:%M:%S')} [{tag}]")

        # 本地时刻与 UTC 同时给，偏移由系统时区/DST 现算（不写死 +08:00）
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "本地")
        painter.setFont(self._mono_font)
        painter.setPen(dim)
        painter.drawText(card_x + 52, y, format_local_time(utc_now))

        # 恒星时 + 儒略日：与上面同一个 jd_now（同基，不重算第二次）。
        # 分两行：合在一行时 "23h 30m 14.6s · JD 2461362.00756" 超出卡宽被裁。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "恒星时")
        painter.setFont(self._mono_font)
        if self._observer is not None:
            lst = local_sidereal_time_deg(jd_now, self._observer["lon"])
            painter.setPen(dim)
            painter.drawText(card_x + 52, y,
                             format_hms_ra(lst, digits=1))
        else:
            painter.setPen(dim)
            painter.drawText(card_x + 52, y, "—（无站址）")

        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "儒略日")
        painter.setFont(self._mono_font)
        painter.setPen(dim)
        painter.drawText(card_x + 52, y, f"JD {jd_now:.5f}")

        # 呼号是身份配置，归「设置 → 通用 → 操作员呼号」，不再在天空
        # 信息卡上占一行（用户 2026-11-07：页面只展示用户想看的频谱/天空，
        # 注意力有限，别往上看板上堆身份字段）。set_callsign 仍保留注入
        # 接口，供日志/导出标识使用，但绘制层不读它。

        # 观测站读数（Stellarium 左下角 location chip 同位）：有坐标给经纬度，
        # 未设置给「未设置」——诚实空状态，绝不编造城市/坐标。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "观测站")
        painter.setFont(self._mono_font)
        obs_txt = format_observer_chip(self._observer)
        painter.setPen(ink if obs_txt != "未设置" else dim)
        painter.drawText(card_x + 64, y, obs_txt)

        # 视轴：摄像机中心 az/alt（几何口径）。原型 HUD 有这条，本仓此前
        # 只有右上角 FOV；补上后「视场在对准哪」可被独立复算（H-6）。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "视轴(几何)")
        painter.setFont(self._mono_font)
        painter.setPen(ink)
        painter.drawText(card_x + 76, y,
                         format_view_axis(self.view_state.center_az,
                                          self.view_state.center_alt))

        # 视轴人话版（8 方位 + 高度短档）：独立一行，不挤占上面 AZ/ALT
        # 数值行——卡宽 240 时数值行只有 158px，塞不下中文括注。
        y += 18
        painter.setFont(self._mono_font)
        painter.setPen(dim)
        painter.drawText(card_x + 12, y,
                         format_view_axis_human(self.view_state.center_az,
                                                self.view_state.center_alt))

        # 两个环的状态各占一行（与 HUD 同一事实源 _camera_lock/_track_btn）：
        # 一个开着另一个没开时必须写出「未锁定 / 未开启」，不合并成一句
        # 「跟踪中」冒充两个都在跑。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "视角")
        painter.setFont(self._mono_font)
        cam = self._camera_lock
        painter.setPen(ink if cam else dim)
        painter.drawText(card_x + 52, y,
                         f"锁定 {cam}" if cam else "未锁定")

        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "调谐")
        painter.setFont(self._mono_font)
        trk = self._track_active_name()
        painter.setPen(ink if trk else dim)
        painter.drawText(card_x + 52, y,
                         f"跟踪 {trk}" if trk else "未开启")

        # 受晒/地影：只消费后端快照的 sunlit 字段（本视图不自算物理判据）。
        # None 显示「未知（无受晒数据）」——既涵盖后端缺太阳数据，也涵盖
        # 半影（部分受照）；三种状态都不会画成「受晒」冒充。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "光照")
        painter.setFont(self._mono_font)
        sel = self._selected_info or {}
        sunlit_txt = sunlit_state_label(sel.get("sunlit"),
                                        str(sel.get("obj_type", "")),
                                        sel.get("sunlit_status"))
        optical_txt = optical_visibility_label(
            sel.get("optical_visible"), str(sel.get("obj_type", "")))
        display_txt = (f"{sunlit_txt} · {optical_txt}"
                       if sel.get("obj_type") == "satellite" else sunlit_txt)
        if optical_txt == "不可见" or sunlit_txt == "地影":
            painter.setPen(self._colors["warning"])
        elif optical_txt.startswith("未知") or sunlit_txt.startswith("未知") \
                or sunlit_txt == "—":
            painter.setPen(dim)
        else:
            painter.setPen(ink)
        painter.drawText(card_x + 52, y, display_txt)

        # 银河状态与署名：默认关闭；资产损坏时明确不可用，不静默降级成假图层。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "银河")
        painter.setFont(self._gnss_label_font)
        painter.setPen(dim)
        painter.drawText(card_x + 52, y, self._galaxy_layer_status())

        # 全天星表：本帧实际绘制条数 + 极限星等；被 max_count 截断时
        # 如实写「已按上限显示 N / 可用 M」，不静默少画。星表缺失/白天
        # 消隐各自明说，不把「没数」写成「0 颗」。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "星表")
        painter.setFont(self._gnss_label_font)
        star_txt = star_catalog_status_text(
            self._star_sel, self._stars_hidden_by_daylight(),
            self._star_catalog_error)
        truncated = bool(self._star_sel is not None
                         and getattr(self._star_sel, "truncated", False))
        if self._star_catalog_error or truncated:
            painter.setPen(self._colors["warning"])
        elif star_txt == "—" or star_txt.startswith("白天"):
            painter.setPen(dim)
        else:
            painter.setPen(ink)
        painter.drawText(card_x + 52, y, star_txt)

        if self._dso_profile == "full":
            y += 18
            painter.setFont(self._font)
            painter.setPen(label_col)
            painter.drawText(card_x + 12, y, "深空")
            painter.setFont(self._gnss_label_font)
            selection = self._dso_selection
            if self._dso_error or (selection is not None and selection.omitted):
                painter.setPen(self._colors["warning"])
            else:
                painter.setPen(ink)
            painter.drawText(card_x + 52, y, self._dso_status_text())

        # 星表署名：从 npz meta 读 source/source_license（H-9）。
        # 读不到就写「来源不可用/不完整」，不写死一个看起来可信的字符串。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        # 「星表来源」四字标签比两字宽：值列右移到 +76，否则压住标签
        #（真实字体截图实测 "星表来源" 与 "HYG…" 重叠）。
        painter.drawText(card_x + 12, y, "星表来源")
        painter.setFont(self._gnss_label_font)
        credit_txt = star_catalog_credit_text()
        painter.setPen(dim if credit_txt.startswith("来源") else ink)
        painter.drawText(card_x + 76, y, credit_txt)

        # 星座/星官图层：写明当前打开的体系（两套同开时必须能看到徽标），
        # 数据不可用时如实说，不把空图层写成「无星座」。
        y += 18
        painter.setFont(self._font)
        painter.setPen(label_col)
        painter.drawText(card_x + 12, y, "星座")
        painter.setFont(self._gnss_label_font)
        constel_txt = self.constellation_systems_text()
        if self._constellation_error:
            painter.setPen(self._colors["warning"])
        elif constel_txt == "关闭":
            painter.setPen(dim)
        else:
            painter.setPen(ink)
        painter.drawText(card_x + 52, y, constel_txt)

        # 拾取降级：只在本次会话真的发生过降级时出现（不占常驻行），
        # 写明是外部数据边界上的哪一步退化，不把「点不中」当正常。
        if self._pick_degrade:
            y += 18
            painter.setFont(self._font)
            painter.setPen(label_col)
            painter.drawText(card_x + 12, y, "拾取")
            painter.setFont(self._gnss_label_font)
            painter.setPen(self._colors["warning"])
            painter.drawText(card_x + 52, y, self._pick_degrade)

        y += 18
        painter.setFont(self._font)
        painter.setPen(dim)
        # 卡宽固定：提示语拆两行，宁可多一行也不把「按 A 看整片天」裁半截
        hint_lines = (["正在看整片天 · 按 Esc 退回 | 滚轮缩放"]
                      if self._all_sky_active else
                      ["滚轮缩放 | 拖动看天", "双击居中 | 按 A 看整片天"])
        fm_hint = QFontMetrics(self._font)
        for i, ln in enumerate(hint_lines):
            painter.drawText(
                card_x + 12, y + 18 * i,
                fm_hint.elidedText(ln, Qt.ElideRight,
                                   max(1, int(card_w - 24))))
        # 结束内容裁剪与滚动偏移；滚动条画在裁剪区外，贴卡片右缘。
        painter.restore()

        if max_scroll > 0.0:
            track_x = card_x + card_w - 7.0
            track_y = card_y + 5.0
            track_h = card_h - 10.0
            thumb_h = max(20.0, track_h * card_h / self._status_card_height())
            travel = track_h - thumb_h
            frac = self._status_card_scroll / max_scroll
            thumb_y = track_y + travel * frac
            track = QColor(_t.COLORS["gray_400"])
            track.setAlpha(70)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(track))
            painter.drawRoundedRect(QRectF(track_x, track_y, 3.0, track_h),
                                    1.5, 1.5)
            thumb = QColor(_t.COLORS["gray_200"])
            thumb.setAlpha(200)
            painter.setBrush(QBrush(thumb))
            painter.drawRoundedRect(QRectF(track_x, thumb_y, 3.0, thumb_h),
                                    1.5, 1.5)
        painter.restore()

    # ------------------------------------------------------------------ 状态卡滚动
    def _status_card_max_scroll(self) -> float:
        """状态卡可滚动距离 = 内容高 - 可视高；不超高时为 0。"""
        return max(0.0, self._status_card_height()
                   - float(self._status_card_view_h))

    def _scroll_status_card(self, dy: float) -> bool:
        """按像素滚动状态卡；返回是否真的发生位移（越界即不动）。"""
        max_scroll = self._status_card_max_scroll()
        if max_scroll <= 0.0:
            return False
        before = self._status_card_scroll
        self._status_card_scroll = min(
            max(before + float(dy), 0.0), max_scroll)
        if abs(self._status_card_scroll - before) < 1e-9:
            return False
        self.update()
        return True

    def _wheel_on_status_card(self, event) -> bool:
        """光标在状态卡内且卡可滚时不缩放天空，只滚卡片。

        返回 True 表示滚轮已被卡片消费（调用方不再透传给 FOV 缩放）。
        """
        if self._status_card_max_scroll() <= 0.0:
            return False
        pos = SkyInteractionHandler._event_cursor_px(event)
        if pos is None or not self._status_card_rect.contains(
                QPointF(pos[0], pos[1])):
            return False
        try:
            delta = SkyInteractionHandler._event_wheel_delta(event)
        except TypeError:
            return False
        # 上滚（delta>0）看更早的行：内容整体下移，滚动偏移减小。
        self._scroll_status_card(-delta / 120.0 * 36.0)
        accept = getattr(event, "accept", None)
        if callable(accept):
            accept()
        return True

    def _draw_passes_panel(self, painter: QPainter):
        """右侧未来过境列表。"""
        if self._immersive:
            return      # 沉浸态：过境表让位给天空（数据仍在，退出即见）
        if not self._upcoming_passes:
            return
        painter.save()
        _t = tokens()
        rows = self._upcoming_passes[:8]
        row_h = 18
        panel_w = 250
        # 26 = 标题行；16 = 列头行（"峰值UTC / 卫星 / 峰值°"）
        panel_h = 42 + len(rows) * row_h
        panel_x = self.width() - panel_w - 12
        panel_y = 56
        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(220)
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
        painter.drawRoundedRect(panel_x, panel_y, panel_w, panel_h, 6, 6)

        ink = self._card_ink()
        dim = QColor(_t.COLORS["gray_300"])
        painter.setFont(self._font)
        painter.setPen(ink)
        # 窗口来自用户设置（effective_pass_window_hours，1–72h），标题不许
        # 再写死固定小时数；未注入窗口时省略时长，避免显示与实际搜索范围不符
        span = (f"{self._pass_window_hours:g}h"
                if self._pass_window_hours is not None else "")
        # 「UTC」必须两个分支都写：正常路径恒带 gate，此前只有 gate=None 的分支
        # 才写 UTC，于是最常用的路径显示 HH:MM:SS 却不标时区——本地时间差 8h。
        if self._pass_gate_deg is not None:
            title = (f"未来过境{(' ' + span) if span else ''} UTC · "
                     f"峰值≥{self._pass_gate_deg:g}°")
        else:
            title = f"未来过境{(' ' + span) if span else ''} UTC · 峰值(几何)"
        if self._pass_show_low:
            title += " · 低仰角已标"
        # 时刻来源与采样精度：角标秒看着像精密值，实际是 60 秒粗扫 + 2 秒
        # 细扫采到的（无 sat_passes 的 0.5 秒升落二分）。不标就是同屏混用
        # 两种精度却让人以为都是同一口径。
        title += f" · {_SAT_PASS_FINE_STEP_S:g}s采样"
        # 扫描覆盖范围：目录大于预测预算时如实写「前 N/M 颗」，不让"没列出"
        # 被读成"没有过境"。
        if (self._pass_scanned is not None and self._pass_catalog_size
                and self._pass_catalog_size > self._pass_scanned):
            title += f" · 仅扫前{self._pass_scanned}/{self._pass_catalog_size}颗"
        painter.drawText(panel_x + 10, panel_y + 16, title)

        painter.setFont(self._mono_font)
        # 列头：rise 字段实为**峰值**时刻（不是升起 AOS），面板原先没有任何
        # 表头，用户无法区分"峰值 UTC"与"本地升起"。这一行是口径声明，不是装饰。
        ty = panel_y + 16 + row_h
        painter.setPen(QColor(_t.COLORS["gray_400"]))
        painter.drawText(panel_x + 10, ty, "峰值UTC")
        painter.drawText(panel_x + 66, ty, "卫星")
        painter.drawText(panel_x + panel_w - 78, ty, "峰值°".rjust(8))
        ty += 16
        for p in rows:
            painter.setPen(dim)
            # rise 为 HH:MM:SS：峰值时刻给到秒，避免「分钟取整」在近天顶过境上
            # 与天空实际位置差出数度（NOAA19 87° 峰：整分钟处低 12°）
            painter.drawText(panel_x + 10, ty, str(p.get("rise", "--"))[:8])
            painter.setPen(ink)
            raw_name = str(p.get("name", ""))
            # 低仰角（5°–用户设置门）显式标注，不靠颜色让用户猜
            name = ("低仰角 " + raw_name) if p.get("low_elevation") else raw_name
            painter.drawText(panel_x + 66, ty, name[:11])
            painter.setPen(self._colors["accent"])
            painter.drawText(panel_x + panel_w - 78, ty,
                             format_angle_deg(float(p.get('max_alt', 0)),
                                              digits=1).rjust(8))
            ty += row_h
        painter.restore()

    def _draw_gnss_satellites(self, painter: QPainter):
        """在天空图上画真实 GNSS 卫星点（GSV/GSA 驱动）。

        使用与其他卫星相同的 _sky_to_screen 投影（支持 pan/zoom），
        而非独立的极坐标投影，保证视角一致。
        """
        # 卫星层关掉时 GNSS 点也一起消失：它们同属"卫星标记"，不能一方
        # 被用户关掉、另一方还在画面上（2026-11-16 用户实指）。
        if (not self._show_satellites or not self._gnss_connected
                or not self._gnss_satellites):
            return
        painter.save()
        # 数据点是背景标记，不是天体：2026-11-16 用户反馈实心大点 + PRN
        # 数字像"跑马灯"，把星空压成雷达屏。改成小尺寸空心细环、低透明度，
        # 不再逐星写 PRN 数字（需要具体编号时看 GNSS 图例/状态面板）。
        dot_r = 2.2
        for sat in self._gnss_satellites:
            pos = self._sky_to_screen_finite(sat["azimuth"], sat["elevation"])
            if pos is None:
                # 视轴背面：不兜到中心，否则小视场/偏转视角下所有 GNSS 星
                # 会堆成屏幕正中一圈「火星」。
                continue
            base = self._gnss_colors.get(sat["constellation"],
                                         self._gnss_colors["未知"])
            snr = sat.get("snr_db")
            snr = float(snr) if snr is not None else 0.0
            # 110..200：弱星几乎融进背景，强星也只是细环，不做实心填充。
            alpha = int(110.0 + 90.0 * max(0.0, min(1.0, snr / 50.0)))
            used = sat["prn"] in self._gnss_sats_used

            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(base.red(), base.green(), base.blue(),
                                       alpha), 1.0))
            painter.drawEllipse(pos, dot_r, dot_r)
            if used:
                # 参与定位的星只加一圈更淡的外环，仍不填充。
                painter.setPen(QPen(QColor(base.red(), base.green(), base.blue(),
                                           max(60, alpha - 70)), 1.0))
                painter.drawEllipse(pos, dot_r + 1.6, dot_r + 1.6)
        painter.restore()

    def _draw_gnss_overlay(self, painter: QPainter):
        """GNSS 状态与图例。"""
        # 沉浸态：站址已经就位（星空按配置/定位正常铺开），此时在画面中央
        # 喊"GNSS 未连接"只是噪音——它既不阻止看星，也不影响任何读数。
        # 连接状态在 IDE 形态状态栏与状态卡里都有，不在这里重复。
        if self._immersive:
            return
        painter.save()
        _t = tokens()
        # 无地面站坐标时，中心区域由 _draw_data_source_overlay 的
        # "地面站未设置"空状态独占；这里不再绘制任何 GNSS 文字/图例，
        # 避免与居中的空状态文字重叠。
        if self._observer is None:
            painter.restore()
            return

        if not self._gnss_connected:
            f = QFont(self._font)
            f.setPointSize(11)
            painter.setFont(f)
            # 这行字直接画在天光渐变上，没有卡片底：固定 gray_300 夜间
            # 1.65–3.19:1、白天（天顶 #3F6E9E 起）低到 1.18:1。改用昼夜自适应墨色。
            painter.setPen(self._ink())
            # 只写「没有卫星数据」。这里唯一的判据是 GSV 有没有进来，而串口
            # 完全可能连着、只吐 GGA/RMC（有的模块默认关 GSV）——写「未连接」
            # 就把「没数据」说成了「没插/没开」。
            painter.drawText(QRectF(0, self.height() * 0.30, self.width(), 60),
                             Qt.AlignHCenter | Qt.AlignVCenter,
                             _GNSS_NO_DATA_TEXT)
            painter.restore()
            return

        counts: Dict[str, int] = {}
        for s in self._gnss_satellites:
            counts[s["constellation"]] = counts.get(s["constellation"], 0) + 1

        n_vis = len(self._gnss_satellites)
        n_used = len(self._gnss_sats_used)
        fix_txt = self._gnss_fix_text()

        cons_order = ["GPS", "BeiDou", "GLONASS", "Galileo", "未知"]
        rows = [c for c in cons_order if counts.get(c, 0) > 0]
        row_h = 18
        card_w = 250
        card_h = 26 + row_h * (1 + len(rows))
        x0, y0 = 12.0, 12.0

        bg = QColor(_t.COLORS["card_2"])
        bg.setAlpha(225)
        painter.setBrush(QBrush(bg))
        painter.setPen(QPen(QColor(_t.COLORS["gray_400"]), 1))
        painter.drawRoundedRect(QRectF(x0, y0, card_w, card_h), 6, 6)

        painter.setFont(self._font)
        painter.setPen(self._card_ink())
        painter.drawText(QPointF(x0 + 10, y0 + 19),
                         f"GNSS: 已连接 | 可见 {n_vis} 颗 | "
                         f"定位 {n_used} 颗 | 固定: {fix_txt}")
        ty = y0 + 19 + row_h
        for cons in rows:
            col = self._gnss_colors[cons]
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(col))
            painter.drawRect(QRectF(x0 + 12, ty - 9, 10, 10))
            painter.setPen(self._card_ink())
            painter.drawText(QPointF(x0 + 30, ty), f"{cons}  {counts[cons]} 颗")
            ty += row_h
        painter.restore()

    def _draw_data_source_overlay(self, painter: QPainter):
        """数据来源标注：空状态 / 警告角标。

        优先级：
          1. 无观测站坐标 -> "地面站未设置"（红色警告）
          2. 有观测站但无 TLE -> "无 TLE 数据"（红色警告）
        """
        painter.save()
        _t = tokens()

        # 沉浸态（星象仪）：站址/TLE/sgp4 的缺失是 IDE 形态要处理的事，
        # 在这里横一条红字只会把"看天"变成"看报错"，而它们都不阻止看星
        # ——有星表就能画天。唯一保留的是"位置未定"：那种情况下方位/地平线
        # 全算不出来，满天星看起来会像"位置正确"，那是假信息，必须说。
        if self._immersive:
            if self._site_note:
                # 示例位置：常显标注，别让示例坐标被读成「我的位置」。
                f = QFont(self._font)
                f.setPointSize(10)
                painter.setFont(f)
                painter.setPen(self._colors["accent"])
                painter.drawText(
                    QRectF(0, self.height() - 96, self.width() - 24, 24),
                    int(Qt.AlignRight | Qt.AlignVCenter), self._site_note)
            # observer 为 None 且无标注时，居中的未定位卡
            # （_draw_unlocated_state）已经把「要定位」讲清楚，这里不再横
            # 一条红字，把「看天」变成「看报错」。
            painter.restore()
            return

        if self._data_source == "none" or self._observer is None:
            # 空状态：地面站未设置（最高优先级，独占中心区域）
            f = QFont(self._font)
            f.setPointSize(12)
            painter.setFont(f)
            text = "地面站未设置\n请配置经纬度或连接 GNSS"

            # 先量出多行文字包围盒，在其外层包一层半透明圆角卡片，
            # 避免文字直接浮在天空圆盘上、也便于与其它 overlay 区分。
            fm = QFontMetrics(f)
            tight = fm.boundingRect(text)  # 多行文字紧凑包围盒，左上角在 (0,0)
            pad = 20.0
            radius = 12.0
            card_w = tight.width() + pad * 2
            card_h = tight.height() + pad * 2
            card_x = self.width() / 2.0 - card_w / 2.0
            card_y = self.height() / 2.0 - card_h / 2.0

            card_bg = QColor(_t.COLORS["card_2"])
            card_bg.setAlpha(220)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(card_bg))
            painter.drawRoundedRect(QRectF(card_x, card_y, card_w, card_h),
                                    radius, radius)

            painter.setPen(self._colors["warning"])
            painter.drawText(QRectF(card_x, card_y, card_w, card_h),
                             Qt.AlignCenter, text)
            painter.restore()
            return

        # 有观测站坐标，但 TLE 未加载
        if not self._tle_loaded:
            f = QFont(self._font)
            f.setPointSize(11)
            painter.setFont(f)
            painter.setPen(self._colors["warning"])
            painter.drawText(QRectF(0, 0, self.width(),
                                    self.height() - 80),
                             Qt.AlignCenter,
                             "无 TLE 数据\n请放置 TLE 文件到 ~/.mbdsdr/tle/ 或联网获取")
            painter.restore()
            return

        # 有观测站 + TLE，但 sgp4 计算未连通
        if not self._satellites_connected:
            f = QFont(self._font)
            f.setPointSize(10)
            painter.setFont(f)
            painter.setPen(self._colors["warning"])
            painter.drawText(QRectF(0, 0, self.width(),
                                    self.height() - 60),
                             Qt.AlignCenter, "卫星轨道计算失败 (sgp4 错误)")
            painter.restore()
            return

        painter.restore()

    # ========================================================================
    # 交互事件：委托给混入类 SkyInteractionHandler
    # ========================================================================

    def mousePressEvent(self, event: QMouseEvent):
        self._cancel_goto_anim()  # 用户接管视角：打断进行中的 goto 飞行
        px, py = self._event_xy(event)
        if self._hud_hit(px, py):
            return
        SkyInteractionHandler.mousePressEvent(self, event)

    def _hud_hit(self, px: float, py: float) -> bool:
        """HUD 控件命中测试：信息卡 × / FOV ⊖⊕ / 示例天空入口。命中则消费。"""
        r = self._preview_rect
        if r is not None and r.contains(px, py):
            self.preview_sky_requested.emit()
            return True
        r = self._location_rect
        if r is not None and r.contains(px, py):
            self.location_requested.emit()
            return True
        r = self._ask_rect
        if r is not None and r.contains(px, py):
            info = self._body_info or {}
            title = str(info.get("title") or "这颗星")
            self.question_requested.emit("%s 有什么故事？" % title)
            return True
        r = self._info_close_rect
        if r is not None and r.contains(px, py):
            self.on_object_picked(None)
            return True
        # D3：卡内动作按钮（接收/追踪/指向）
        for key, rect in (self._info_action_rects or {}).items():
            if rect.contains(px, py):
                self._on_info_action(key)
                return True
        # 卡身任意处点击只消费事件：点的是面板不是天空，不应反选天体
        r = self._info_card_rect
        if r is not None and r.contains(px, py):
            return True
        r = self._fov_minus_rect
        if r is not None and r.contains(px, py):
            self.view_state.zoom(1.0)     # 放大：FOV 变小
            self.on_view_changed()
            self._note_sky_manual_adjust()
            return True
        r = self._fov_plus_rect
        if r is not None and r.contains(px, py):
            self.view_state.zoom(-1.0)    # 缩小：FOV 变大
            self.on_view_changed()
            self._note_sky_manual_adjust()
            return True
        return False

    def _on_info_action(self, key: str) -> None:
        """卡内动作按钮（D3）：与左下浮动按钮共用同一执行体。

        ``tune`` 走 ``_on_tune_satellite``（发调谐请求）；``track`` / ``gimbal``
        只是切换同一个 QPushButton 的勾选态，由既有 ``toggled`` 处理器发信号，
        因此两处入口的状态天然同源，不存在第二份布尔。
        按钮不可用时点击是空操作（置灰即不可点）。
        """
        if key == "tune":
            if self._tune_btn.isEnabled():
                self._on_tune_satellite()
            return
        btn = self._track_btn if key == "track" else self._gimbal_btn
        if not btn.isEnabled():
            return
        btn.setChecked(not btn.isChecked())
        self._position_tune_overlay()
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        SkyInteractionHandler.mouseMoveEvent(self, event)
        if self._dragging:
            self._note_sky_manual_adjust()

    def mouseReleaseEvent(self, event: QMouseEvent):
        """左键释放: 未拖拽 = 点击拾取。优先级: SkyObject(卫星) ->
        像素容差补拾取 -> 行星/恒星/DSO -> 反选。

        不重委派 SkyInteractionHandler.mouseReleaseEvent: 它找不到 SkyObject
        时会直接 on_object_picked(None) 反选, 行星就没有选中机会了。
        拖拽收尾逻辑与其保持一致。
        """
        was_dragging = self._dragging
        px, py = self._event_xy(event)
        if was_dragging:
            self._dragging = False
            self.on_drag_state_changed(False)
        elif self._press_px is not None:
            size = (float(self.width()), float(self.height()))
            az, alt = screen_to_sky(px, py, self.view_state,
                                    self.projection, size)
            obj = pick_object(az, alt, self.sky_objects)
            if obj is None:
                obj = self._find_object_at(px, py)
            if obj is not None:
                self.on_object_picked(obj)
            else:
                body = self._find_body_at(px, py)
                if body is not None:
                    self.on_body_picked(body)
                else:
                    # 两处都没选中 = 真空白: 统一反选, 清掉卫星卡/环与 body
                    self.on_object_picked(None)
        self._drag_origin_px = None
        self._drag_last_px = None
        self._press_px = None

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        """双击 goto：Stellarium 式缓动飞行（替代旧瞬移 look_at）。

        双击 = 用户给摄像机新指向：解除摄像机锁定（Stellarium 手动运动
        解除 flagTracking 同款语义）。
        """
        self._unlock_camera("")
        px, py = self._event_xy(event)
        size = (float(self.width()), float(self.height()))
        az, alt = screen_to_sky(px, py, self.view_state,
                                self.projection, size)
        self.goto_animated(az, alt)
        self._note_sky_manual_adjust()

    def wheelEvent(self, event: QWheelEvent):
        # 光标在状态卡内且卡内容超高时，滚轮只滚卡片，不改 FOV。
        if self._wheel_on_status_card(event):
            return
        self._cancel_goto_anim()  # 滚轮缩放打断飞行
        SkyInteractionHandler.wheelEvent(self, event)
        self._note_sky_manual_adjust()

    # ------------------------------------------------------------------ 触屏手势
    def _on_touch_pinch_zoom(self, scale_factor: float, center_pos: QPointF) -> None:
        """双指捏合缩放 FOV：锚在两指中点（zoom-to-cursor 同款，与滚轮一致）。

        scale_factor>1 = 双指张开 = 放大（FOV 变小）→ num_steps>0。
        """
        self._cancel_goto_anim()  # 触屏接管视角：打断飞行
        try:
            num_steps = math.log(max(0.2, min(5.0, scale_factor))) * 2.0
            cursor = ((float(center_pos.x()), float(center_pos.y()))
                      if center_pos is not None else None)
            self.zoom_at_cursor(num_steps, cursor)
            self._note_sky_manual_adjust()
        except Exception as exc:
            _log.debug("双指捏合缩放处理失败，本拍不动视角: %s", exc)

    def _on_touch_pan(self, dx: float, dy: float) -> None:
        """单指拖动平移：复用 SkyInteractionHandler 的 screen_to_sky 反投影平移。"""
        self._cancel_goto_anim()  # 触屏接管视角：打断飞行
        self._unlock_camera("")   # 触屏接管摄像机：解除锁定
        try:
            last = getattr(self, "_pan_last_pos", None)
            if last is None:
                return
            size = (float(self.width()), float(self.height()))
            az1, alt1 = screen_to_sky(last.x(), last.y(), self.view_state,
                                      self.projection, size)
            nx, ny = last.x() + dx, last.y() + dy
            az2, alt2 = screen_to_sky(nx, ny, self.view_state,
                                      self.projection, size)
            daz = az2 - az1
            if daz > 180.0:
                daz -= 360.0
            elif daz < -180.0:
                daz += 360.0
            dalt = alt1 - alt2
            self.view_state.pan(daz, dalt)
            self.on_view_changed()
            self._note_sky_manual_adjust()
        except Exception as exc:
            _log.debug("单指拖动平移处理失败，本拍不动视角: %s", exc)

    # ------------------------------------------------------------------ 钩子
    def on_view_changed(self) -> None:
        """视角变化 -> 触发重绘。"""
        self.update()

    def on_object_picked(self, obj) -> None:
        """点选到天体：高亮 + 构建信息卡 + emit 信号。"""
        if obj is None:
            self._hovered_object = None
            self._selected_info = None
            self._info_card_rect = None
            self._info_close_rect = None
            self._info_action_rects = {}
            # 卫星/行星选中态互斥清理
            self._picked_body = None
            self._body_info = None
            # 取消选中：隐藏调谐按钮 + 停跟踪（发信号让主窗口停环）
            self._tune_sat_name = None
            self._tune_link_hz = None
            self._stop_track_ui()
            self._track_btn.hide()
            self._stop_gimbal_ui()
            self._gimbal_btn.hide()
            self._camera_btn.hide()
            # 反选 = 选中对象消失：摄像机解锁（不停在无目标角度假跟踪）
            self._unlock_camera("摄像机已解锁：选中目标已取消（反选）")
            self._tune_btn.hide()
            self._doppler_label.hide()
            self._tune_refresh_timer.stop()
            self.update()
            return
        self._hovered_object = obj
        # 卫星/行星选中态互斥: 选中卫星清掉行星卡
        self._picked_body = None
        self._body_info = None
        self._build_selected_info(obj)
        self.object_clicked.emit(obj)
        # 点星即"唰"：缓动飞到选中星（已在视野内时是短行程，仍有反馈）
        self.goto_animated(obj.azimuth_deg, obj.elevation_deg)
        self.update()

    def on_drag_state_changed(self, dragging: bool) -> None:
        # 用户拖拽接管摄像机（Stellarium dragView→setFlagTracking(false) 同款）
        if dragging and self._camera_lock is not None:
            self._unlock_camera("")
        self._dragging = dragging

    def _find_object_at(self, x: float, y: float,
                         tolerance: float = 12.0) -> Optional[SkyObject]:
        """像素拾取（cleverFind 式评分：像素角距 + 亮度优先级双键）。

        候选门 = tolerance px；评分 = dist_px * (1 - 0.5*brightness_norm)，
        亮度归一 = clamp((signal_db + 60)/60, 0, 1)。等距时亮星优先；
        距离差拉开时近者优先（StelObjectMgr::cleverFind 双键思想，
        替代旧的固定容差首中即返）。
        """
        best = None
        best_score = float(tolerance)
        for obj in self._objects:
            if not obj.visible or not obj.is_above_horizon():
                continue
            pos = self._sky_to_screen_finite(obj.azimuth_deg,
                                             obj.elevation_deg)
            if pos is None:
                continue
            dist = math.hypot(pos.x() - x, pos.y() - y)
            if dist >= tolerance:
                continue
            norm = max(0.0, min(1.0,
                                (obj.signal_strength_db + 60.0) / 60.0))
            score = dist * (1.0 - 0.5 * norm)
            if score < best_score:
                best_score = score
                best = obj
        return best

    def resizeEvent(self, event: QResizeEvent):
        # 搜索框几何随形态/尺寸走（顶部居中 / 星象仪底部居中）
        self._place_search_ui()
        # 已弹出的结果浮层必须跟着重排，窗口缩小后不能留在视图外。
        popup = getattr(self, "_search_popup", None)
        if popup is not None and popup.isVisible():
            self._show_search_popup()
        # 调谐按钮覆盖层跟随尺寸
        self._position_tune_overlay()
        self.update()


# ============================================================================
# 天空视图面板（带标题栏和控制按钮）
# ============================================================================


class RFSkyViewPanel(QFrame):
    """天空模式视图面板：包含标题栏、控制按钮和 RFSkyView。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("skyViewPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sky_view = RFSkyView()
        layout.addWidget(self.sky_view)
        self._build_control_bar()

    def _build_control_bar(self):
        from PySide6.QtWidgets import QHBoxLayout, QPushButton, QFrame
        control_bar = QFrame()
        control_bar.setObjectName("skyControlBar")
        # 控制条高度弹性：最小 28 / 最大 44
        control_bar.setMinimumHeight(28)
        control_bar.setMaximumHeight(44)
        _t = tokens()
        control_bar.setStyleSheet(
            "QFrame#skyControlBar { background: " + _t.COLORS["card_1"] + ";"
            " border-top: 1px solid " + _t.COLORS["gray_400"] + "; }"
            "QPushButton { background: " + _t.COLORS["card_3"] + "; color: "
            + _t.text("secondary") + ";"
            " border: none; border-radius: 3px;"
            " padding: 2px 8px; font-size: " + qss_font_size(9) + "; min-width: 40px; }"
            "QPushButton:hover { background: " + _t.COLORS["card_hover"] + "; }"
            "QLabel { color: " + _t.text("tertiary") + "; font-size: " + qss_font_size(9) + "; padding: 0 8px; }"
        )
        bar = QHBoxLayout(control_bar)
        bar.setContentsMargins(8, 2, 8, 2)
        bar.setSpacing(4)
        self.time_label = QLabel("实时")
        self.time_label.setMinimumWidth(160)
        self.time_label.setToolTip(
            "倍率=模拟时间推进速度（1 真实秒 = N 模拟秒），不是画面帧率；"
            "×1 为实时（模拟时间=真实时间）")
        bar.addWidget(self.time_label)
        bar.addStretch()
        for label, cb, tip in (
                ("<< -10m", lambda: self._adjust(-600),
                 "模拟时间一次性回退 10 分钟；锁定目标若已落地会诚实解锁"),
                ("跳到此刻", self._reset_time,
                 "跳到当前真实时间并恢复 1x；跨越大段时间时锁定目标若已落地"
                 "会诚实解锁，仍在天空则按新时刻直接贴住"),
                ("+10m >>", lambda: self._adjust(600),
                 "模拟时间一次性前进 10 分钟；锁定目标若已落地会诚实解锁")):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(cb)
            bar.addWidget(b)
        # 时间流速档（StelCore::setTimeRate UX 化）：快转看过境是
        # 星象仪叙事主轴"历"。倍率由 new_spacetime 时间引擎执行，
        # 视图 _current_jd 每帧 tick，天空/卫星轨道随之流动。
        self._rate_buttons: Dict[str, QPushButton] = {}
        _rate_tips = {
            "⏸": "暂停模拟时间（模拟时钟冻结；画面帧率不变）",
            "▶": "实时：1 模拟秒 = 1 真实秒（与画面帧率无关）",
            "×60": "模拟时间 ×60（1 真实秒 = 60 模拟秒）；与画面帧率无关",
            "×300": "模拟时间 ×300（1 真实秒 = 300 模拟秒）；与画面帧率无关",
            "×1800": "模拟时间 ×1800（1 真实秒 = 1800 模拟秒）；与画面帧率无关",
        }
        for label, rate in (("⏸", 0.0), ("▶", 1.0),
                            ("×60", 60.0), ("×300", 300.0),
                            ("×1800", 1800.0)):
            b = QPushButton(label)
            b.setToolTip(_rate_tips[label])
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, r=rate: self._set_rate(r))
            bar.addWidget(b)
            self._rate_buttons[label] = b
        self._rate_buttons["▶"].setChecked(True)
        bar.addSpacing(16)
        b = QPushButton("重置摄像机")
        b.setToolTip("重置摄像机：回到天顶居中 + FOV=120°，并解除摄像机锁定")
        b.clicked.connect(self.reset_view)
        bar.addWidget(b)
        bar.addSpacing(16)
        # 图层开关（Stellarium 右缘 layer toggles 同职能；顺着本视图既有底部
        # 控制条 seam 落，不另起右缘轨）。热力图由数据驱动，不在此手控。
        self._layer_buttons: Dict[str, QPushButton] = {}
        for label, attr, setter in (
                ("方位网格", "_show_grid", self.sky_view.set_show_grid),
                ("赤道网格", "_show_eqgrid", self.sky_view.set_show_eqgrid),
                ("罗盘", "_show_compass", self.sky_view.set_show_compass),
                ("轨迹", "_show_trajectories",
                 self.sky_view.set_show_trajectories)):
            lb = QPushButton(label)
            lb.setCheckable(True)
            lb.setChecked(bool(getattr(self.sky_view, attr)))
            lb.setToolTip("勾选后叠加到天空画面；取消勾选即隐藏")
            lb.clicked.connect(
                lambda _c=False, s=setter, btn=lb: s(btn.isChecked()))
            bar.addWidget(lb)
            self._layer_buttons[label] = lb
        # 中国星官：渲染层（_draw_constellations）与数据层（xingguan.py 287 官）
        # 早就做完了，但历史上没有任何入口能打开第二套体系，用户永远只看到
        # IAU 88 座。这里给它一个可勾选按钮，走的是既有的
        # set_constellation_systems（不新增第二套开关状态）。
        xb = QPushButton("星官")
        xb.setCheckable(True)
        xb.setChecked(_constel.SYSTEM_CHINESE in self.sky_view.constellation_systems())
        xb.setToolTip("叠加中国星官体系（287 官）；与 IAU 88 座可同时显示")
        xb.clicked.connect(lambda _c=False, btn=xb: self.set_chinese_layer(btn.isChecked()))
        bar.addWidget(xb)
        self._xingguan_button = xb
        # 快捷键 C 改的是画布状态，这里跟着同步按钮，避免两套显示
        self.sky_view.chinese_layer_changed.connect(self._sync_xingguan_button)
        # 情境音效开关（FR-11）：默认开、低音量；取消勾选即静音。
        sb = QPushButton("提示音")
        sb.setCheckable(True)
        sb.setChecked(self.sky_view.situation_sound_enabled())
        sb.setToolTip(
            "认出目标时按类别播自制短音（恒星/行星/深空），默认低音量；"
            "取消勾选即静音。音效不经过任何第三方素材。")
        sb.clicked.connect(
            lambda _c=False, btn=sb:
            self.sky_view.set_situation_sound_enabled(btn.isChecked()))
        bar.addWidget(sb)
        self._sound_button = sb
        self.layout().addWidget(control_bar)
        self._offset = 0.0
        # 快转时 UTC 标签随模拟时钟滚动（500ms 刷新足够读出秒级流动）
        self._time_ui_timer = QTimer(self)
        self._time_ui_timer.timeout.connect(self._update_label)
        self._time_ui_timer.start(500)

    def showEvent(self, event):  # noqa: N802 - Qt 命名
        """面板可见时恢复 500ms 时间标签刷新，并立即刷一遍。"""
        super().showEvent(event)
        if not self._time_ui_timer.isActive():
            self._time_ui_timer.start(500)
        self._update_label()

    def hideEvent(self, event):  # noqa: N802 - Qt 命名
        """星象仪页签收起就停表：不替看不见的标签每 500ms 重算。"""
        if self._time_ui_timer.isActive():
            self._time_ui_timer.stop()
        super().hideEvent(event)

    # -- 中国星官图层（画布持有状态，面板只做入口与按钮同步） -----------
    def set_chinese_layer(self, visible: bool) -> None:
        self.sky_view.set_chinese_layer(visible)
        btn = getattr(self, "_xingguan_button", None)
        if btn is not None and btn.isChecked() != bool(visible):
            btn.setChecked(bool(visible))

    def chinese_layer_visible(self) -> bool:
        return self.sky_view.chinese_layer_visible()

    def _sync_xingguan_button(self, visible: bool) -> None:
        btn = getattr(self, "_xingguan_button", None)
        if btn is not None and btn.isChecked() != bool(visible):
            btn.setChecked(bool(visible))

    def _adjust(self, seconds: float):
        self._offset += seconds
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            jump = format_duration_s(seconds)
            eng.set_unix(eng.now_unix() + seconds)
            # 告知锁定逻辑：这是一次性跳时，不是正常时间推进
            self.sky_view.notify_time_jump(jump)
        except Exception as exc:
            _log.debug("跳时通知失败，锁定逻辑本拍不更新: %s", exc)
        self._update_label()

    def _reset_time(self):
        self._offset = 0.0
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            old = eng.now_unix()
            eng.set_time_now()
            delta = eng.now_unix() - old
            self._set_rate(1.0)          # "跳到此刻" = 回墙钟 + 恢复 1x
            label = ("跳到此刻" if abs(delta) < 1.0
                     else f"跳到此刻 {format_duration_s(delta)}")
            self.sky_view.notify_time_jump(label)
        except Exception as exc:
            _log.debug("回到此刻失败，时间基准保持原状: %s", exc)
        self._update_label()

    def _set_rate(self, rate: float):
        """设置时间流速倍率（0=暂停 1=实时 N=Nx）。按钮组单选互斥。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            if rate == 0.0:
                # 跟随墙钟态下 _sim_jd=None，单设 rate=0 不冻结时间；先钉住
                # 当前时刻再暂停，否则「⏸ 点了没反应」。
                if eng._sim_jd is None:
                    eng.set_unix(eng.now_unix())
                eng.pause()
            elif rate == 1.0:
                eng.resume(1.0)
            else:
                # 快进档位：若引擎还钉在墙钟（未跳时），先钉当前时刻再加速，
                # 否则 rate 对 _sim_jd=None 不生效（tick 早退）。
                if eng._sim_jd is None:
                    eng.set_unix(eng.now_unix())
                eng.set_rate(float(rate))
        except Exception as exc:
            _log.debug("设置时间倍率失败，按钮状态仍按请求值刷新: %s", exc)
        for label, btn in self._rate_buttons.items():
            want = {"⏸": 0.0, "▶": 1.0}.get(label)
            if want is not None:
                btn.setChecked(want == rate)
            else:
                btn.setChecked(float(label[1:]) == rate)
        self._update_label()

    def _update_label(self):
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            t = eng.now_utc()
            rate = eng.get_rate()
            # 显示口径：倍率是「模拟时间推进速度」，不是画面帧率；
            # ×1 必须明确写「实时」，暂停/倒放也要能一眼看出。
            if rate == 1.0:
                suffix = " · 实时"
            elif rate == 0.0:
                suffix = " ⏸ 暂停"
            elif rate > 0.0:
                suffix = f" · ×{rate:g} 模拟时间"
            else:
                suffix = f" · 倒放 ×{abs(rate):g} 模拟时间"
            self.time_label.setText(format_utc_datetime(t) + suffix)
        except Exception as exc:
            _log.debug("时间标签刷新失败，退回「实时」: %s", exc)
            self.time_label.setText("实时")

    def get_sim_time(self) -> float:
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            return get_time_engine().now_unix()
        except Exception as exc:
            _log.debug("时间引擎不可用，模拟时刻按墙钟: %s", exc)
            return time.time()

    def set_objects(self, objects):
        self.sky_view.set_objects(objects)

    def set_antenna(self, antenna):
        self.sky_view.set_antenna(antenna)

    def reset_view(self):
        self.sky_view.reset_view()


# ============================================================================
# 实时卫星跟踪桥：sgp4 真传播，喂入天空图
# ----------------------------------------------------------------------------
# TLE 来源（无硬编码轨道元素）：
#   1. 用户 TLE 文件: ~/.mbdsdr/tle/*.tle (3行格式)
#   2. Celestrak 在线/缓存: orbit.fetch_tle(CATNR) -> ~/.mbdsdr/tle_cache/
#
# 坐标变换链（对照 Stellarium StelCore）：
#   sgp4 -> TEME -> Rz(-GMST) -> ECEF -> ENU -> az/el/range
#   (详见模块文档头部的对照说明)
# ============================================================================


def compute_pass_peaks(catalog, lat, lon, alt_km, t0_unix, *,
                       min_peak_deg: float, low_peak_deg: Optional[float] = None,
                       win_s: float = 24.0 * 3600.0,
                       coarse_step_s: float = _SAT_PASS_COARSE_STEP_S,
                       fine_step_s: float = _SAT_PASS_FINE_STEP_S,
                       max_sats: int = 6) -> List[Dict[str, object]]:
    """每颗卫星在窗口内的最佳过境峰值（纯函数，便于对拍测试）。

    参数口径：
    - ``min_peak_deg``：列表门。按**峰值仰角**筛，低于它不列出。
    - ``low_peak_deg``：低仰角开关打开时传用户设置值；峰值低于它标注
      ``low_elevation=True``（5°–用户门）。关闭时传 None。
    - 步长默认取 ``sat_passes`` 的公开常量（单一事实源），调用方可覆盖。

    算法保留「粗扫 + 峰值邻域细化」：纯粗扫会系统性削掉峰值（6 分钟 LEO
    过境在 60s 粗采样下可低数度），细化后 ``max_alt`` 才与天空里画出的
    仰角一致。
    """
    from mbdsdr_ai import orbit
    from sgp4.api import Satrec

    coarse = max(1, int(round(float(coarse_step_s))))
    fine = max(1e-3, float(fine_step_s))
    rows: List[Dict[str, object]] = []
    for entry in list(catalog or [])[:max_sats]:
        name = str(entry["name"])
        try:
            sat = Satrec.twoline2rv(str(entry["line1"]), str(entry["line2"]))
        except Exception as exc:
            _log.debug("过境预测中卫星 %s TLE 无效，跳过: %s", name, exc)
            continue

        def _el_at(sec: float):
            try:
                st = orbit._state_from_satrec(
                    sat, name, (t0_unix + sec) / 86400.0 + 2440587.5,
                    lat, lon, alt_km)
            except Exception as exc:
                _log.debug("过境仰角采样失败，按无解处理: %s", exc)
                return None
            return None if st is None else float(st["elevation"])

        best_el, best_t = -90.0, 0.0
        for sec in range(0, int(win_s) + 1, coarse):
            e = _el_at(float(sec))
            if e is not None and e > best_el:
                best_el, best_t = e, float(sec)
        if best_el < float(min_peak_deg):
            continue
        # 峰值邻域细化（补回粗采样削掉的峰值）
        lo = max(0.0, best_t - coarse)
        hi = min(win_s, best_t + coarse)
        sec = lo
        while sec <= hi + 1e-6:
            e = _el_at(sec)
            if e is not None and e > best_el:
                best_el, best_t = e, sec
            sec += fine
        rows.append({
            "name": name,
            "rise": format_utc_time(t0_unix + best_t, "%H:%M:%S"),
            "peak_unix": t0_unix + best_t,
            "max_alt": best_el,
            "duration_min": 0.0,
            "low_elevation": (low_peak_deg is not None
                              and best_el < float(low_peak_deg)),
        })
    rows.sort(key=lambda r: r["peak_unix"])
    return rows


class SatelliteTracker:
    """定时用 sgp4 计算卫星实时地平坐标，更新天空图。

    时间统一从 new_spacetime.get_time_engine() 取（时间穿梭真实驱动）。
    站址由外部 set_location 注入；为 None 时不计算，天空图显示"地面站未设置"。
    TLE 从用户文件或 Celestrak 加载；失败则显示"无 TLE 数据"，不造假。
    """

    # 过境窗口读 settings.effective_pass_window_hours（默认 24h，范围 1–72h），
    # 本类不写窗口字面量。粗扫/细化步长引用 sat_passes 的公开常量（单一事实源），
    # 也不在本类另写字面量。峰值邻域细化保留（粗采样会系统性削掉峰值）。
    PASS_COARSE_STEP_S = _SAT_PASS_COARSE_STEP_S
    PASS_FINE_STEP_S = _SAT_PASS_FINE_STEP_S
    # 峰值仰角门读 settings.effective_pass_*（默认 10°）；与 5° 的可见门是两个量。
    # 快转下按模拟时间差重算（墙钟下限防止高倍率每帧扫 24h）
    PASS_REFRESH_SIM_S = 300.0
    PASS_REFRESH_WALL_S = 1.0
    # 24h 粗扫每颗卫星约 1500 次 sgp4，全目录扫会拖垮 5s 刷新节拍；
    # 因此只扫目录前 N 颗。目录更大时 UI 标题必须写明「仅扫前 N/M 颗」。
    PASS_MAX_SATS = 6

    def __init__(self, sky_view, lat: Optional[float], lon: Optional[float],
                 alt_km: float = 0.0, interval_ms: int = 10000,
                 catalog_source=None):
        self.sky_view = sky_view
        self.lat = lat
        self.lon = lon
        self.alt_km = alt_km
        self._interval_ms = interval_ms
        self._catalog: List[Dict[str, object]] = []  # [{name, line1, line2, freq_mhz, kind}]
        self._satrec_cache: Dict[str, object] = {}   # name -> sgp4 Satrec
        # TLE 目录的单一 owner（执行侧 tracker）。给了 provider，本类只是
        # 只读投影；没给才退回启动时读盘（独立实例化/测试路径）。
        self._catalog_source = catalog_source
        self._catalog_sig = None
        # 过境面板的预测基准时刻与墙钟（快转节流用；None=尚未预测）
        self._passes_anchor_unix: Optional[float] = None
        self._passes_wall: float = 0.0

        self._timer = QTimer(self.sky_view)
        self._timer.timeout.connect(self.refresh)
        # 视图收起就停表、展开就恢复并立刻算一帧：没在看星象仪时不该有
        # 每 10s 一轮的 sgp4 + 过境粗扫在后台烧 CPU（用户明确要求）。
        hook = getattr(self.sky_view, "visibility_changed", None)
        if hook is not None:
            hook.connect(self._on_view_visibility)

        # 加载 TLE 目录：优先向 owner 投影（不自己算一份会过期的），
        # owner 尚未就绪时才退回磁盘/用户文件。
        if not self._sync_catalog():
            self._reload_catalog()

        if lat is None or lon is None:
            self.lat = None
            self.lon = None
            self.sky_view.set_objects([])
            self.sky_view.clear_trajectories()
            self.sky_view.set_satellites_connected(False)
            self.sky_view.set_tle_loaded(len(self._catalog) > 0)
            return

        self.sky_view.set_tle_loaded(len(self._catalog) > 0)
        self._timer.start(interval_ms)
        self.refresh()

    # ------------------------------------------------------------------ TLE
    def _reload_catalog(self):
        """加载 TLE 目录：内置基线 + 缓存发现的星 + 用户文件，**合并**而非二选一。

        以前是「用户有 TLE 就完全不用内置」——`if not self._catalog` 那段。
        后果不是"只有 6 颗"，而是更别扭的**二选一**：用户想加一颗自己的星，
        NOAA/ISS/METEOR/FY-3D 就全部消失。想同时要，做不到。

        现在按归一化名称去重，**同名时用户文件优先**（用户可能自己改了频率
        或换了 TLE 源）。这样：
          * 什么都没放 → 内置 6 颗（开箱可用）
          * 放了一颗   → 内置 6 颗 + 这一颗
          * 放了同名   → 用用户那份覆盖内置那份
        """
        self._catalog = []
        self._satrec_cache = {}

        combined: List[Dict[str, object]] = []
        index_by_name: Dict[str, int] = {}

        def _key(row: Dict[str, object]) -> str:
            return _norm_sat_name(row.get("name") or "")

        # 1) 内置基线 + 磁盘缓存里发现的星（后者是"用户把 tle 放进
        #    `~/.mbdsdr/tle_cache/` 就算导入"的那条路径）。
        for row in _load_celestrak_tle_catalog():
            key = _key(row)
            if key and key in index_by_name:
                continue
            if key:
                index_by_name[key] = len(combined)
            combined.append(row)

        # 2) 用户 TLE 文件（`~/.mbdsdr/tle/*.tle`）：同名覆盖上一步的条目。
        for row in _load_user_tle_catalog():
            key = _key(row)
            if key and key in index_by_name:
                combined[index_by_name[key]] = row
            else:
                if key:
                    index_by_name[key] = len(combined)
                combined.append(row)

        self._catalog = combined
        self.sky_view.set_tle_loaded(len(self._catalog) > 0)

    def set_catalog_source(self, provider):
        """绑定执行侧 TLE 目录所有者（单一 owner，显示层只读投影）。

        ``provider()`` 返回 ``[{name, line1, line2, freq_mhz, kind, ...}]``；
        返回 ``None`` 表示 owner 尚未就绪（保持当前目录，不假装空）。

        本类只比对 ``(name, line1, line2)`` 签名，变了才重建目录。**不做 TTL**：
        显示层缓存一旦自己过期，就是「刷新成功后天空图仍画 47 天前根数」
        那起事故的成因（执行侧已换新，显示侧还在用自己的副本）。
        """
        self._catalog_source = provider
        self._catalog_sig = None
        self._sync_catalog()

    def _sync_catalog(self) -> bool:
        """向 owner 取目录；签名变化才重建。返回是否发生重建。"""
        provider = self._catalog_source
        if provider is None:
            return False
        try:
            rows = provider()
        except Exception as exc:
            _log.debug("卫星目录提供方失败，保留上一份目录: %s", exc)
            return False
        if rows is None:
            return False
        rows = [dict(r) for r in rows]
        sig = tuple((str(r.get("name", "")), str(r.get("line1", "")),
                     str(r.get("line2", ""))) for r in rows)
        if sig == self._catalog_sig:
            return False
        self._catalog = rows
        self._satrec_cache = {}
        self._catalog_sig = sig
        self.sky_view.set_tle_loaded(len(self._catalog) > 0)
        return True

    def _get_satrec(self, name: str, line1: str, line2: str):
        """返回 sgp4 Satrec；失败返回 None。"""
        if name in self._satrec_cache:
            return self._satrec_cache[name]
        try:
            from sgp4.api import Satrec
            sat = Satrec.twoline2rv(line1, line2)
        except Exception as exc:
            _log.debug("卫星 %s 的 TLE 解算失败，缓存里不留旧值: %s", name, exc)
            return None
        self._satrec_cache[name] = sat
        return sat

    # ------------------------------------------------------------- 位置计算
    def _engine_unix(self) -> float:
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            eng.tick()
            return eng.now_unix()
        except Exception as exc:
            _log.debug("时间引擎不可用，模拟秒按墙钟: %s", exc)
            return time.time()

    def _compute_sun_moon(self, t_unix: float) -> Tuple[Optional[Dict], Optional[Dict], float]:
        """真实太阳/月亮 az/alt + 天空亮度因子。"""
        sun = moon = None
        brightness = 0.0
        jd = t_unix / 86400.0 + 2440587.5
        try:
            from mbdsdr_ai import atmosphere
            sun_alt = atmosphere.sun_altitude_deg(jd, self.lat, self.lon)
            brightness = atmosphere.sky_brightness_factor(sun_alt)
        except Exception as exc:
            _log.debug("天色亮度因子不可用，按 0 处理: %s", exc)
            sun_alt = None
        try:
            from mbdsdr_ai.atmosphere import _sun_ra_dec_deg, _gmst_deg
            ra, dec = _sun_ra_dec_deg(jd)
            lst = (_gmst_deg(jd) + self.lon) % 360.0
            ha = math.radians((lst - ra) % 360.0)
            lat_r = math.radians(self.lat)
            dec_r = math.radians(dec)
            sin_alt = math.sin(lat_r) * math.sin(dec_r) \
                + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha)
            sin_alt = max(-1.0, min(1.0, sin_alt))
            alt = math.degrees(math.asin(sin_alt))
            cos_alt = max(0.05, math.cos(math.radians(alt)))
            cos_az = (math.sin(dec_r) - math.sin(math.radians(alt)) * math.sin(lat_r)) \
                / (cos_alt * math.cos(lat_r))
            sin_az = -math.cos(dec_r) * math.sin(ha) / cos_alt
            az = (math.degrees(math.atan2(sin_az, cos_az)) + 360.0) % 360.0
            sun = {"az": az, "alt": alt}
        except Exception as exc:
            _log.debug("太阳低精度坐标计算失败，本拍不带太阳: %s", exc)
        try:
            from mbdsdr_ai import solar_system as _sol
            sp = _sol.get_sun_position(
                t_unix, (self.lat, self.lon, self.alt_km * 1000.0))
            if sp is not None:
                # 视直径/距离/RA-Dec 走同一套历表（solar_system）；绘制层据此
                # 按真实视直径缩放，信息卡据此给升落时间。历表缺测则保留上面
                # 仅 az/alt 的太阳（此时按点源下限 2px 画，不编造角直径）。
                sun = {"az": sp.az_deg, "alt": sp.alt_deg,
                       "ra_deg": sp.ra_deg, "dec_deg": sp.dec_deg,
                       "distance_au": sp.distance_au,
                       "diameter_deg": sp.angular_diameter_deg}
        except Exception as exc:
            _log.debug("太阳视直径历表不可用，保留仅方位/高度的太阳: %s", exc)
        try:
            from mbdsdr_ai import solar_system
            mp = solar_system.get_moon_position(
                t_unix, (self.lat, self.lon, self.alt_km * 1000.0))
            if mp is not None:
                # 照度、相位角与视直径原样透传：缺测保持 None（不拿 0=新月
                # 冒充），视直径（度）供绘制层按真实大小缩放。相位角是历表
                # 已有字段，绘制层的 cos α 优先取它，不另算一套相位模型。
                moon = {"az": mp.az_deg, "alt": mp.alt_deg,
                        "illum": mp.illumination,
                        "phase_angle_deg": mp.phase_angle_deg,
                        "diameter_deg": mp.angular_diameter_deg}
        except Exception as exc:
            _log.debug("月球历表计算失败，本拍不带月亮: %s", exc)
            moon = None
        return sun, moon, brightness

    # ------------------------------------------------------------------ 主刷新
    def _on_view_visibility(self, visible: bool) -> None:
        """星象仪页签显隐 → 启停定时刷新（手动 ``refresh()`` 不受影响）。"""
        if visible:
            if self.lat is None or self.lon is None:
                return
            if not self._timer.isActive():
                self._timer.start(self._interval_ms)
            self.refresh()
        elif self._timer.isActive():
            self._timer.stop()

    def set_location(self, lat: Optional[float], lon: Optional[float],
                     alt_km: Optional[float] = None):
        """更新观测站坐标；None 则停止计算并清空（空状态）。"""
        self.lat = lat
        self.lon = lon
        if alt_km is not None:
            self.alt_km = alt_km
        if lat is None or lon is None:
            self._timer.stop()
            self.sky_view.set_objects([])
            self.sky_view.clear_trajectories()
            self.sky_view.set_upcoming_passes([])
            self.sky_view.set_satellites_connected(False)
            self.sky_view.set_celestial_bodies(None, None, 0.0)
            self.sky_view.set_data_source("none")
            return
        # 视图收起时换址只更新坐标，不重启周期刷新（收起=停表是硬约定；
        # 重新显示由 _on_view_visibility 恢复并立即算一帧）。
        try:
            visible = self.sky_view.isVisible()
        except RuntimeError:
            visible = False
        if visible:
            if not self._timer.isActive():
                self._timer.start(self._interval_ms)
            self.refresh()

    def refresh(self):
        """每帧：取时间 -> sgp4 算卫星 -> 投影喂给天空图。"""
        # 先跟 owner 对齐目录（执行侧刷新后本帧即换新根数，不等定时器）
        self._sync_catalog()
        if self.lat is None or self.lon is None:
            return
        t_unix = self._engine_unix()

        # 太阳/月亮/昼夜
        try:
            sun, moon, brightness = self._compute_sun_moon(t_unix)
            self.sky_view.set_celestial_bodies(sun, moon, brightness)
        except Exception as exc:
            _log.debug("日月与天色计算失败，本拍保留旧值: %s", exc)

        # TLE 目录为空 -> 不计算卫星（过期轨迹/过境也要撤掉，不冒充现行数据）
        if not self._catalog:
            self.sky_view.set_satellites_connected(False)
            self.sky_view.set_objects([])
            self.sky_view.set_satellite_catalog([])
            self.sky_view.clear_trajectories()
            self.sky_view.set_upcoming_passes([])
            return

        try:
            from mbdsdr_ai import orbit
            from sgp4.api import Satrec  # noqa: F401  (确保 sgp4 可用)
        except ImportError:
            self.sky_view.set_satellites_connected(False)
            return

        # unix -> UTC 儒略日
        jd_utc = t_unix / 86400.0 + 2440587.5

        objs: List[SkyObject] = []
        connected = 0

        for entry in self._catalog:
            name = entry["name"]
            line1 = entry["line1"]
            line2 = entry["line2"]
            freq_mhz = _positive_mhz_or_none(entry.get("freq_mhz"))
            kind = str(entry.get("kind", "custom"))

            sat = self._get_satrec(name, line1, line2)
            if sat is None:
                continue

            # 使用 orbit._state_from_satrec 做 TEME->ECEF->ENU->az/el
            try:
                state = orbit._state_from_satrec(
                    sat, name, jd_utc,
                    self.lat, self.lon, self.alt_km,
                    epoch=line1[18:32].strip() if len(line1) > 32 else "")
            except Exception as exc:
                _log.debug("过境扫描中卫星 %s 状态解算失败，跳过: %s", name, exc)
                continue

            if state is None:
                continue

            az_d = float(state["azimuth"])
            alt_d = float(state["elevation"])
            dist_km = float(state["range_km"])
            range_rate = float(state.get("range_rate_kms", 0.0))

            connected += 1
            _t = tokens()
            color = (_t.COLORS["light_accent"] if kind == "amateur" else _t.COLORS["accent"])
            objs.append(SkyObject(
                name=name,
                azimuth_deg=az_d,
                elevation_deg=alt_d,
                obj_type="satellite",
                frequency_hz=(freq_mhz * 1e6) if freq_mhz is not None else None,
                color=color,
                description=format_satellite_description(
                    alt_d, dist_km, range_rate),
                # 受晒三态与边界不确定度只透传后端快照字段（orbit._state_from_satrec
                # 已由 sat_illumination 圆锥模型算出），本视图不二次计算几何。
                sunlit=state.get("sunlit"),
                sunlit_status=state.get("sunlit_status"),
                optical_visible=state.get("optical_visible"),
                boundary_uncertainty_s=state.get("boundary_uncertainty_s"),
                # 全精度径向速度（km/s）：多普勒读字段，不从文案正则抠
                range_rate_kms=range_rate,
                # 站心距离（km）：信息卡读字段，文案正则只作外部构造的兜底
                range_km=dist_km,
            ))

            # 未来 10 分钟轨迹（每 60s 一点）
            pts = []
            for k in range(0, 11):
                try:
                    jd_k = (t_unix + k * 60) / 86400.0 + 2440587.5
                    st = orbit._state_from_satrec(
                        sat, name, jd_k,
                        self.lat, self.lon, self.alt_km)
                    if st is not None:
                        pts.append((float(st["azimuth"]), float(st["elevation"])))
                except Exception as exc:
                    _log.debug("轨迹点解算失败，跳过该点（卫星 %s）: %s", name, exc)
                    continue
            if pts:
                # 带锚点：快转下视图侧据此重算完整曲线，不画过期轨迹
                self.sky_view.set_trajectory(name, pts,
                                             anchor_unix=t_unix,
                                             span_s=600.0)

        self.sky_view.set_objects(objs)
        self.sky_view.set_satellite_catalog(self._catalog)
        self.sky_view.set_satellites_connected(connected > 0)

        # 未来过境列表（best-effort；快转下按模拟时间差重算，见 _maybe_refresh_passes）
        try:
            self._maybe_refresh_passes(jd_utc, t_unix)
        except Exception as exc:
            _log.debug("过境列表刷新失败，本拍保留旧列表: %s", exc)

    def _engine_rate(self) -> float:
        """当前时间倍率（取不到引擎按 1.0）。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            return float(get_time_engine().get_rate())
        except Exception as exc:
            _log.debug("时间引擎不可用，倍率按 1.0: %s", exc)
            return 1.0

    def _maybe_refresh_passes(self, jd_utc: float, t_unix: float):
        """过境面板与天空同一模拟时刻：快转下按模拟时间差重算。

        1x 保持原有「每次 refresh（5s 墙钟）」语义；快转时若沿用 5s 墙钟，
        ×300 就是 25 分钟模拟时间一跳，会列出已经过去的峰值（L23「两个时间
        基准分叉」的复发形态）。快转下模拟时间差 ≥ PASS_REFRESH_SIM_S 才重算，
        同时设墙钟下限，避免 ×1800 每帧扫 24h 拖慢渲染。
        """
        if abs(self._engine_rate()) <= 1.0:
            self._refresh_passes(jd_utc)
            return
        now_wall = time.monotonic()
        if (self._passes_anchor_unix is not None
                and abs(t_unix - self._passes_anchor_unix)
                < self.PASS_REFRESH_SIM_S
                and now_wall - self._passes_wall < self.PASS_REFRESH_WALL_S):
            return
        self._refresh_passes(jd_utc)

    def _resolved_settings(self):
        """取宿主（主窗口）的 settings 实例；取不到时用 schema 默认值。"""
        try:
            return getattr(self.sky_view.window(), "settings", None)
        except Exception as exc:
            _log.debug("宿主导出设置取不到，按 schema 默认值: %s", exc)
            return None

    def _refresh_passes(self, jd_utc: float):
        """按设置窗口（1–72h，默认 24h）预测过境，喂入天空图侧栏。失败则清空列表。

        行字段：peak_unix（峰值精确模拟时刻，供面板/天空同刻对拍与过期过滤）、
        rise（HH:MM 显示口径的峰值时刻）、max_alt（峰值仰角）、
        low_elevation（低仰角标注；仅在「显示低仰角过境」开启时为 True）。
        粗扫/细化步长与 sat_passes 同源（60s / 2s），不再自成一套；峰值邻域
        细化保留，否则粗采样会系统性低估峰值。
        峰值门读 settings.effective_pass_min_elevation_deg；低仰角开关打开时
        实际门为 min(用户设置, 5°)，并标注低于用户设置门的过境。
        """
        t0_unix = (jd_utc - 2440587.5) * 86400.0
        try:
            settings = self._resolved_settings()
            gate = effective_pass_visibility_gate_deg(settings)
            user_gate = effective_pass_min_elevation_deg(settings)
            show_low = effective_show_low_elevation_passes(settings)
            window_hours = effective_pass_window_hours(settings)
            rows = compute_pass_peaks(
                self._catalog, self.lat, self.lon, self.alt_km, t0_unix,
                min_peak_deg=gate,
                low_peak_deg=(user_gate if show_low else None),
                win_s=float(window_hours) * 3600.0,
                coarse_step_s=self.PASS_COARSE_STEP_S,
                fine_step_s=self.PASS_FINE_STEP_S,
                max_sats=self.PASS_MAX_SATS,
            )
            self._passes_anchor_unix = t0_unix
            self._passes_wall = time.monotonic()
            self.sky_view.set_upcoming_passes(
                rows[:8], gate_deg=gate, show_low=show_low,
                window_hours=window_hours,
                scanned=self.PASS_MAX_SATS,
                catalog_size=len(self._catalog))
        except Exception as exc:
            # 失败不能静默成"没有过境"：这里曾经把任何异常（含 set_upcoming_passes
            # 与假视图的签名不匹配）都吞掉并清空列表，用户看到的是"未来过境：无"，
            # 与"真的没有过境"无法区分。现在留一条日志再说空。
            _log.warning("过境预测失败，列表清空：%s: %s",
                         type(exc).__name__, exc)
            self.sky_view.set_upcoming_passes([])


# ---------------------------------------------------------------------------
# 目录展示频点（放在文件末尾：本文件有大量被 docs 四元组引用的行号，
# 在中间插入函数会让那些引用整体前移，闸门当场变红）。
# ---------------------------------------------------------------------------
def _catalog_freq_mhz(name: str, fallback: Optional[float]) -> Optional[float]:
    """目录构建时给这颗星的展示频点（天际点标签/多普勒读数用）。

    多链路星（ISS/QO-100）**不给单一频点**：目录里第一条只是「其中一条」，
    写上去会让天际点看起来「这颗星就在 145.8」。候选由信息卡用
    `tuning_advice` 列出；这里返回 None，标签就只画星名。
    单链路照给；目录外回落到调用方给的兜底值。
    """
    try:
        from mbdsdr_ai.sat_links import tuning_advice
        advice = tuning_advice(name)
    except Exception as exc:  # noqa: BLE001 - 目录缺失时用兜底值，不让目录崩坏天空
        _log.debug("链路目录不可用，下行频率退回兜底值: %s", exc)
        return fallback
    if advice.get("found"):
        return float(advice["downlink"]["freq_hz"]) / 1e6
    if advice.get("ambiguous"):
        return None
    return fallback


# ---------------------------------------------------------------------------
# 链路调制 → 面板解调（同样放文件末尾，理由同上：别让被引用行号整体前移）
# ---------------------------------------------------------------------------
# ① 目录里**声明**的调制（目前只有 SSTV 链路的 `demod: fm`）。有声明就用声明，
#    不拿模式名二次猜——「sstv」本身不含调制信息，猜 FM 还是 SSB 都会错一半。
_LINK_DEMOD_TO_PANEL = {
    "fm": "NFM",
    "nfm": "NFM",
    "am": "AM",
    "usb": "USB",
    "lsb": "LSB",
    "cw": "CW",
}

# ② 模式名 → 面板解调，覆盖 `sat_links.json` 里全部下行模式。
#    旧表只有 apt/lrpt/nfm/fm/packet/bpsk，漏掉的 usb/cw 会掉进频率启发式：
#    QO-100 窄带（10.4895 GHz，目录写 usb）被当成 NFM、JINGAN DREAM STAR
#    （目录写 cw）也被当成 NFM——把目录里写清楚的事又猜错一遍。
#    bpsk 走线性转发器，常规用 USB 收（不确定可手动改）；raw 是宽带原始 IQ，
#    没有「解调」可给，写 IQ 表示只录不解。
_LINK_MODE_TO_PANEL = {
    "apt": "WFM",
    "lrpt": "WFM",
    "sstv": "NFM",
    "nfm": "NFM",
    "fm": "NFM",
    "packet": "NFM",
    "usb": "USB",
    "lsb": "LSB",
    "cw": "CW",
    "bpsk": "USB",
    "raw": "IQ",
}


# ---------------------------------------------------------------------------
# 标签淡入淡出（S6(b)，参考 stellarium-web-engine `labels.c` 的 fader.target）
# ---------------------------------------------------------------------------
#: 淡入/淡出时长（秒）。参考侧是每帧朝目标 alpha 逼近的 fader，等价于一段
#: 150 ms 的线性过渡；这里把时长写死，不引入「每帧固定步长」那种与帧率
#: 耦合的口径（33 ms tick 与偶发掉帧都按真实 dt 折算）。
LABEL_FADE_S = 0.15


def _label_fade_state(view) -> Dict[str, object]:
    """惰性创建某视图的标签淡入淡出状态（S6(b)）。

    放在模块尾部而不是 ``__init__``：``rf_sky_view`` 的 ``__init__`` 在文件
    中部，动它会平移下文全部行号，而 ``docs/`` 里有带 hash 的四元组按行号
    引用本文件（§7.7）。状态按视图实例挂载，跨帧保留。

    返回 dict：``alpha``（身份 → 当前 alpha）、``t``（上一帧单调时钟，秒）。
    """
    st = getattr(view, "_label_fade_state", None)
    if st is None:
        st: Dict[str, object] = {"alpha": {}, "t": None}
        view._label_fade_state = st
    return st


def _label_fade_forget(view) -> None:
    """丢掉淡入状态（标签层关闭时用，避免下次开启「诈尸」旧标签）。"""
    st = getattr(view, "_label_fade_state", None)
    if st is None:
        return
    st["alpha"].clear()
    st["t"] = None


def _paint_label_block(painter, fonts, pos, lines, color, alpha) -> None:
    """按给定 alpha 画一整块标签（多行同进同退）。

    ``alpha >= 0.999`` 时直接用原色走旧绘制路径——满不透明帧与加动画前的
    像素逐位相同，截图类用例不受影响。
    """
    if alpha >= 0.999:
        col = color
    else:
        col = QColor(color)
        col.setAlphaF(max(0.0, min(1.0, float(alpha))) * color.alphaF())
    painter.setPen(col)
    for text, small, dy in lines:
        painter.setFont(fonts[small])
        painter.drawText(QPointF(pos.x(), pos.y() + dy), text)
