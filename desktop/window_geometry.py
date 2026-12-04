# SPDX-License-Identifier: MIT
"""窗口几何的确定性恢复规则（不依赖 Qt，便于离线测试）。

Qt 的 ``saveGeometry()`` 很擅长保存本机状态，但跨显示器、跨 DPI 迁移时
无法单靠一个字节串表达产品策略。本模块只回答一个问题：给定上次保存的
窗口状态和当前屏幕列表，应该恢复到哪个屏幕、哪个逻辑像素矩形。

规则：
* 优先回到同名屏幕；屏幕被拔掉时按保存矩形与当前屏幕的最大交集迁移，
  完全不可见时回主屏（列表第一项）。
* 同屏恢复使用相对可用区的坐标；DPI 变化时同时缩放尺寸和相对偏移，
  避免 150%/200% 显示器之间切换后窗口变成两倍大或贴在屏幕外。
* 恢复后的普通窗口必须完整落在目标屏幕可用区内；窗口大于屏幕时按
  96%/92% 收口，不强制 760px 下限，以免小屏反而放不下。
* 最大化/全屏是独立状态，由调用方恢复，不能拿最大化后的矩形当普通几何。
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any, Dict, Iterable, List, Mapping, Optional


@dataclass(frozen=True)
class ScreenGeometry:
    name: str
    x: int
    y: int
    width: int
    height: int
    dpr: float = 1.0


@dataclass(frozen=True)
class RestoredGeometry:
    x: int
    y: int
    width: int
    height: int
    screen_name: str
    dpr_scale: float
    migrated: bool
    reason: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "x": self.x, "y": self.y,
            "width": self.width, "height": self.height,
            "screen_name": self.screen_name,
            "dpr_scale": self.dpr_scale,
            "migrated": self.migrated,
            "reason": self.reason,
        }


def _finite_number(value: Any, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if isfinite(number) else default


def _screen(raw: Mapping[str, Any], index: int) -> Optional[ScreenGeometry]:
    if not isinstance(raw, Mapping):
        return None
    width = int(_finite_number(raw.get("width"), 0.0))
    height = int(_finite_number(raw.get("height"), 0.0))
    if width <= 0 or height <= 0:
        return None
    dpr = _finite_number(raw.get("dpr"), 1.0)
    return ScreenGeometry(
        name=str(raw.get("name") or f"screen-{index}"),
        x=int(_finite_number(raw.get("x"), 0.0)),
        y=int(_finite_number(raw.get("y"), 0.0)),
        width=width,
        height=height,
        dpr=dpr if dpr > 0.0 else 1.0,
    )


def normalize_screens(raw_screens: Iterable[Mapping[str, Any]]) -> List[ScreenGeometry]:
    out: List[ScreenGeometry] = []
    for index, raw in enumerate(raw_screens):
        screen = _screen(raw, index)
        if screen is not None:
            out.append(screen)
    return out


def make_window_state(x: float, y: float, width: float, height: float, *,
                      screen: Mapping[str, Any], maximized: bool = False,
                      fullscreen: bool = False) -> Dict[str, Any]:
    """把当前窗口状态保存成可 JSON 序列化、跨屏可解释的字典。"""
    scr = _screen(screen, 0)
    if scr is None:
        raise ValueError("screen 必须有正宽高")
    rel_x = _finite_number(x, float(scr.x)) - scr.x
    rel_y = _finite_number(y, float(scr.y)) - scr.y
    return {
        "x": int(_finite_number(x, scr.x)),
        "y": int(_finite_number(y, scr.y)),
        "width": max(1, int(_finite_number(width, 1400.0))),
        "height": max(1, int(_finite_number(height, 900.0))),
        "maximized": bool(maximized),
        "fullscreen": bool(fullscreen),
        "screen": scr.name,
        "screen_x": scr.x,
        "screen_y": scr.y,
        "screen_width": scr.width,
        "screen_height": scr.height,
        "relative_x": int(rel_x),
        "relative_y": int(rel_y),
        "dpr": scr.dpr,
    }


def _intersection_area(a: ScreenGeometry, x: int, y: int,
                       width: int, height: int) -> int:
    left = max(a.x, x)
    top = max(a.y, y)
    right = min(a.x + a.width, x + width)
    bottom = min(a.y + a.height, y + height)
    return max(0, right - left) * max(0, bottom - top)


def restore_window_geometry(
        saved: Optional[Mapping[str, Any]],
        raw_screens: Iterable[Mapping[str, Any]],
        *, fallback_screen: Optional[str] = None) -> RestoredGeometry:
    """解析恢复矩形；非法输入回退到当前主屏，不抛异常拖垮启动。"""
    screens = normalize_screens(raw_screens)
    if not screens:
        raise ValueError("至少需要一个有效屏幕")
    state: Mapping[str, Any] = saved if isinstance(saved, Mapping) else {}
    primary = next((s for s in screens if s.name == fallback_screen), screens[0])

    saved_name = str(state.get("screen") or state.get("screen_name") or "")
    target = next((s for s in screens if s.name == saved_name), None)
    migrated = target is None
    reason = "same_screen" if target is not None else "screen_missing"

    width = max(1, int(_finite_number(state.get("width"), 1400.0)))
    height = max(1, int(_finite_number(state.get("height"), 900.0)))
    saved_x = int(_finite_number(state.get("x"), primary.x))
    saved_y = int(_finite_number(state.get("y"), primary.y))

    if target is None:
        # 旧配置没有屏幕名：保存矩形与哪块当前屏交集最大就迁到哪块。
        # 完全在屏幕外（例如副屏被拔）时面积全为 0，明确回落主屏。
        target = max(screens, key=lambda s: _intersection_area(
            s, saved_x, saved_y, width, height))
        if _intersection_area(target, saved_x, saved_y, width, height) <= 0:
            target = primary
            reason = "offscreen_fallback"
        else:
            reason = "intersection_migration"

    saved_dpr = _finite_number(state.get("dpr"), 0.0)
    # 旧配置没有 DPR：宽度/高度已经是逻辑像素，不能因为当前屏是高 DPI
    # 就凭空放大。只有明确保存过正 DPR 时才按比例迁移。
    scale = (max(0.25, min(4.0, target.dpr / saved_dpr))
             if saved_dpr > 0.0 else 1.0)
    width = max(1, int(round(width * scale)))
    height = max(1, int(round(height * scale)))

    rel_x = _finite_number(state.get("relative_x"), None) \
        if "relative_x" in state else None
    rel_y = _finite_number(state.get("relative_y"), None) \
        if "relative_y" in state else None
    if rel_x is None:
        old_screen_x = _finite_number(state.get("screen_x"), saved_x)
        rel_x = saved_x - old_screen_x
    if rel_y is None:
        old_screen_y = _finite_number(state.get("screen_y"), saved_y)
        rel_y = saved_y - old_screen_y

    max_w = max(1, int(target.width * 0.96))
    max_h = max(1, int(target.height * 0.92))
    width = min(width, max_w)
    height = min(height, max_h)

    if not migrated:
        x = target.x + int(round(rel_x * scale))
        y = target.y + int(round(rel_y * scale))
    else:
        # 迁移到另一块屏时保持窗口中心，不把旧屏的全局坐标再乘 DPI。
        x = target.x + max(0, (target.width - width) // 2)
        y = target.y + max(0, (target.height - height) // 2)

    x = max(target.x, min(x, target.x + target.width - width))
    y = max(target.y, min(y, target.y + target.height - height))
    return RestoredGeometry(
        x=x, y=y, width=width, height=height,
        screen_name=target.name, dpr_scale=scale,
        migrated=migrated, reason=reason,
    )


def reconcile_window_geometry(x: float, y: float, width: float, height: float, *,
                              raw_screens: Iterable[Mapping[str, Any]],
                              current_screen: str,
                              saved_dpr: Optional[float] = None) -> RestoredGeometry:
    """屏幕热插拔/几何变化后，把当前窗口重新收口到仍在的屏幕。

    ``saved_dpr`` 是上一次收口时的 DPR；运行时 DPI 变化时按新旧比例缩放，
    而不是把已经按新 DPR 显示的窗口再放大一次。
    """
    screens = normalize_screens(raw_screens)
    if not screens:
        raise ValueError("至少需要一个有效屏幕")
    current = next((s for s in screens if s.name == current_screen), None)
    if current is None:
        current = max(screens, key=lambda s: _intersection_area(
            s, int(x), int(y), int(width), int(height)))
    state = make_window_state(x, y, width, height, screen={
        "name": current.name, "x": current.x, "y": current.y,
        "width": current.width, "height": current.height, "dpr": current.dpr,
    })
    if saved_dpr is not None:
        state["dpr"] = _finite_number(saved_dpr, current.dpr)
    return restore_window_geometry(state, raw_screens,
                                   fallback_screen=screens[0].name)


__all__ = [
    "ScreenGeometry", "RestoredGeometry", "normalize_screens",
    "make_window_state", "restore_window_geometry", "reconcile_window_geometry",
]
