# SPDX-License-Identifier: MIT
"""确定性单测：大气折射 —— 天顶≈0、地平线≈34'、已知高度校正值。

参考标准测试值（P=1010 hPa, T=10°C）。
"""
import math
import pytest

from mbdsdr_ai.astronomy import refraction


def test_zenith_refraction_near_zero():
    # true alt=89° → 折射应非常小（< 0.05'）
    r = refraction.saemundsson_arcmin(89.0, pressure_hpa=1010.0, temperature_c=10.0)
    assert r < 0.05, f"zenith refraction {r}' too large"


def test_horizon_refraction_about_34_arcmin():
    # 反向 Bennett：观测高度 0° → 真高度下沉 ~34.5'
    r = refraction.bennett_arcmin(0.0, pressure_hpa=1010.0, temperature_c=10.0)
    assert 33.5 < r < 35.5, f"horizon refraction {r}' out of range"


def test_known_altitude_correction_values():
    # true alt=5° → 9.674'
    r5 = refraction.saemundsson_arcmin(5.0, pressure_hpa=1010.0, temperature_c=10.0)
    assert abs(r5 - 9.674) < 0.2, f"alt=5° expected 9.674', got {r5:.3f}'"
    # true alt=45° → 1.013'
    r45 = refraction.saemundsson_arcmin(45.0, pressure_hpa=1010.0, temperature_c=10.0)
    assert abs(r45 - 1.013) < 0.05, f"alt=45° expected 1.013', got {r45:.3f}'"


def test_roundtrip():
    for alt in [10.0, 30.0, 60.0]:
        obs = refraction.true_to_apparent(alt)
        back = refraction.apparent_to_true(obs)
        assert abs(back - alt) < 0.01, f"roundtrip failed at {alt}"


def test_disabled_refraction_is_identity():
    m = refraction.RefractionModel(enabled=False)
    assert abs(m.true_to_apparent(10.0) - 10.0) < 1e-9
    assert abs(m.apparent_to_true(10.0) - 10.0) < 1e-9


# ---------------------------------------------------------------------------
# 唯一公式源：三份折射入口必须共用 atmosphere.saemundsson_arcmin /
# bennett_arcmin（与 airmass 同一布局：物理公式在下，高度的取舍口径在上）。
# ---------------------------------------------------------------------------
def test_same_formula_source_as_atmosphere():
    from mbdsdr_ai import atmosphere

    for alt in (-4.0, 0.0, 2.0, 10.0, 45.0, 89.0):
        assert (refraction.saemundsson_arcmin(alt, 1010.0, 10.0)
                == atmosphere.saemundsson_arcmin(alt, 1010.0, 10.0)), alt
        assert (refraction.bennett_arcmin(alt, 1010.0, 10.0)
                == atmosphere.bennett_arcmin(alt, 1010.0, 10.0)), alt


def _measured_observer():
    from mbdsdr_ai.astronomy import Observer

    return Observer(
        pressure_hpa=1008.0, temperature_c=18.5, humidity=60.0,
        weather_at_utc="2026-12-13T00:00:00Z", weather_source="测试气象站",
    )


_NOW = "2026-12-13T00:10:00Z"


def test_compute_refraction_uses_same_formula():
    from mbdsdr_ai import atmosphere
    from mbdsdr_ai.astronomy import compute_refraction

    obs = _measured_observer()
    for alt in (0.0, 5.0, 45.0, 89.0):
        got = compute_refraction(alt, obs, now=_NOW)
        want = atmosphere.saemundsson_arcmin(alt, 1008.0, 18.5) / 60.0
        assert got is not None
        assert got == pytest.approx(want, abs=1e-12), alt


def test_forward_path_below_zero_altitude_is_saemundsson_not_bennett():
    """反证：-2°..0° 的「几何 → 视」路径必须是 Saemundsson。

    旧实现在 -0.5° 以下换成 Bennett 系数（那是「视 → 几何」的反向公式）；
    两条公式在该区间相差 0.1° 以上，这一断言同时钉住「不是 Bennett」。
    """
    from mbdsdr_ai import atmosphere
    from mbdsdr_ai.astronomy import compute_refraction

    obs = _measured_observer()
    for alt in (-1.5, -0.8):
        got = compute_refraction(alt, obs, now=_NOW)
        saem = atmosphere.saemundsson_arcmin(alt, 1008.0, 18.5) / 60.0
        benn = atmosphere.bennett_arcmin(alt, 1008.0, 18.5) / 60.0
        assert got is not None
        assert got == pytest.approx(saem, abs=1e-12), alt
        assert abs(saem - benn) > 1e-4, "反证失效：两公式在本区间应可分"
