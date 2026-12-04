#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""卫星接收脚本的显式站址配置。

公开仓库不保存真实 GNSS 坐标。调用方必须通过环境变量提供站址；缺失或非法
时直接拒绝运行，不能退回示例坐标冒充真实观测。
"""
from __future__ import annotations

import math
import os


def load_observer_site() -> tuple[float, float, float]:
    names = ("MBDSDR_OBS_LAT", "MBDSDR_OBS_LON", "MBDSDR_OBS_ALT_M")
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        raise SystemExit(
            "拒绝运行：缺少观测站址环境变量 "
            + ", ".join(missing)
            + "。请在本机设置真实坐标；不要把真实坐标写回仓库。"
        )
    try:
        lat, lon, alt = (float(os.environ[name]) for name in names)
    except ValueError as error:
        raise SystemExit(f"拒绝运行：观测站址必须是有限数值：{error}") from error
    if not all(math.isfinite(value) for value in (lat, lon, alt)):
        raise SystemExit("拒绝运行：观测站址必须是有限数值")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise SystemExit("拒绝运行：纬度需在 [-90,90]，经度需在 [-180,180]")
    return lat, lon, alt
