# SPDX-License-Identifier: MIT
"""
mbdsdr_ai/astronomy/refraction.py — 大气折射校正
==================================================

依据公开折射公式独立实现：
  - ``press_temp_corr = P/1010 * 283/(273+T)``  (气压/温度修正因子)
  - 正向（几何真高度 → 视高度）Saemundsson 公式，单位角分：
        r' = corr * ( 1.02 / tan((alt + 10.3/(alt+5.11))*π/180) + 0.0019279 )
  - 反向（视高度 → 几何真高度）Bennett 公式：
        r' = corr * ( 1.00 / tan((alt + 7.31/(alt+4.4))*π/180) + 0.0013515 )

参考测试值（P=1010hPa, T=10°C）：
  几何高度 0°  → 折射 28.982'
  几何高度 5°  →  9.674'
  几何高度 45°  →  1.013'
  几何高度 89°  →  0.016' （天顶≈0）
  视高度   0°  → 反向 Bennett ≈ 34.5'（地平线著名的 ~34' 下沉）

我们的增强：
  * ``RefractionModel`` 类可实例化、可开关（enabled=False 时恒等映射）。
  * 同时提供 arcmin / degree / 向量级接口，便于与现有 ``astronomy.Observer`` 集成。

公式来源
--------
两条公式的**本体**已收到 :mod:`mbdsdr_ai.atmosphere`
（``saemundsson_arcmin`` / ``bennett_arcmin``，与 airmass 同一布局：物理公式在
``atmosphere``，调用口径在各调用方）。本模块只保留自己的接口口径：默认
``P=1010 hPa / T=10°C``（与下方参考测试值同基准）与 ``≤ -5°`` 归零。
单位是角分；三份折射实现（本模块 / ``atmosphere.atmospheric_refraction`` /
``astronomy.compute_refraction``）共用同一份公式，不再各写一遍。

**调用面（2026-12-14 按全仓引用实测）**：本模块是 **API-only**——产品路径不用
它（全仓引用只有 ``atmosphere.py`` 的口径注释与 ``tests/test_refraction.py``）；
产品实际走的是 ``astronomy.compute_refraction``（``agent.py`` 指向引导、
``pointing_solver.py`` 求解器、``astronomy.py`` 内部两个入口）。接产品时必须
按参考表 S4 重新评估本模块的 ``P=1010/T=10`` 与 ``≤ -5°`` 归零口径是否与
唯一本体一致，不要直接拿它替换产品入口。
"""

from __future__ import annotations

from dataclasses import dataclass

try:  # 包内导入
    from ..atmosphere import (
        bennett_arcmin as _bennett_arcmin,
        saemundsson_arcmin as _saemundsson_arcmin,
    )
except ImportError:  # pragma: no cover - 扁平导入（脚本直挂 mbdsdr_ai 目录）
    from atmosphere import (  # type: ignore[no-redef]
        bennett_arcmin as _bennett_arcmin,
        saemundsson_arcmin as _saemundsson_arcmin,
    )

__all__ = [
    "RefractionModel",
    "saemundsson_arcmin",
    "bennett_arcmin",
    "true_to_apparent",
    "apparent_to_true",
]

# 标准大气（本模块公开参考值的基准：P=1010 hPa / T=10°C）
STD_PRESSURE_HPA = 1010.0
STD_TEMPERATURE_C = 10.0


def saemundsson_arcmin(true_alt_deg: float,
                       pressure_hpa: float = STD_PRESSURE_HPA,
                       temperature_c: float = STD_TEMPERATURE_C) -> float:
    """正向折射角（角分）：几何真高度 → 视高度抬升量。

    当 true_alt_deg <= -5° 时返回 0（公式不再可信）。公式本体见
    :func:`mbdsdr_ai.atmosphere.saemundsson_arcmin`。
    """
    if true_alt_deg <= -5.0:
        return 0.0
    return _saemundsson_arcmin(true_alt_deg, pressure_hpa, temperature_c)


def bennett_arcmin(obs_alt_deg: float,
                   pressure_hpa: float = STD_PRESSURE_HPA,
                   temperature_c: float = STD_TEMPERATURE_C) -> float:
    """反向折射角（角分）：视高度 → 几何真高度需要扣除的量。

    Bennett 公式（Meeus, Astr. Algorithms）；``obs_alt_deg <= -5°`` 归零。
    公式本体见 :func:`mbdsdr_ai.atmosphere.bennett_arcmin`。
    """
    if obs_alt_deg <= -5.0:
        return 0.0
    return _bennett_arcmin(obs_alt_deg, pressure_hpa, temperature_c)


def true_to_apparent(true_alt_deg: float,
                     pressure_hpa: float = STD_PRESSURE_HPA,
                     temperature_c: float = STD_TEMPERATURE_C) -> float:
    """几何真高度（度）→ 视高度（度）。"""
    return true_alt_deg + saemundsson_arcmin(true_alt_deg, pressure_hpa, temperature_c) / 60.0


def apparent_to_true(obs_alt_deg: float,
                     pressure_hpa: float = STD_PRESSURE_HPA,
                     temperature_c: float = STD_TEMPERATURE_C) -> float:
    """视高度（度）→ 几何真高度（度）。"""
    return obs_alt_deg - bennett_arcmin(obs_alt_deg, pressure_hpa, temperature_c) / 60.0


@dataclass
class RefractionModel:
    """可开关的折射模型。enabled=False 时恒等。"""

    pressure_hpa: float = STD_PRESSURE_HPA
    temperature_c: float = STD_TEMPERATURE_C
    enabled: bool = True

    def true_to_apparent(self, true_alt_deg: float) -> float:
        if not self.enabled:
            return true_alt_deg
        return true_to_apparent(true_alt_deg, self.pressure_hpa, self.temperature_c)

    def apparent_to_true(self, obs_alt_deg: float) -> float:
        if not self.enabled:
            return obs_alt_deg
        return apparent_to_true(obs_alt_deg, self.pressure_hpa, self.temperature_c)
