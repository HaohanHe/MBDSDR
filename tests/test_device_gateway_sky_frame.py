# SPDX-License-Identifier: MIT
"""`POST /sky/frame`：手机夜空帧 → 真实检测/解算 → 结构化回执。

测试口径
--------
* 所有图像都是**合成图**（高斯 PSF + 高斯噪声），只用于单测；带
  ``synthetic_frame`` 的用例名明确标出，绝不冒充真实夜空解算结果。
* 成功路径走仓库现有管线：``star_detect.detect_stars`` +
  ``sky_pointing_pipeline.solve_and_verify``，由 ``solver_status`` 的
  真实不可用分支回退到**内置 quad 解算**（星表来自本仓 HYG）。
  测试里 monkeypatch ``solver_status`` 只是为了让本用例固定走内置路径，
  不改变被测网关代码。
* 失败路径（无星点/星点不足/解算失败/依赖缺失）分别断言机读错误码，
  不允许「看起来解了」的半成品。
"""
import base64
import datetime
import io
import json
import math
import os
import sys

import numpy as np
import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.celestial_geometry import (  # noqa: E402
    GroundStation,
    PerspectiveProjection,
    gmst,
)
from mbdsdr_ai.device_gateway import (  # noqa: E402
    DeviceGateway,
    PairingRegistry,
    SKY_FRAME_SCHEMA,
)
from mbdsdr_ai.sky_interaction import ViewState, sky_to_screen  # noqa: E402
from mbdsdr_ai.skyengine.star_catalog import select_for_view  # noqa: E402

_JD_J2000 = 2451545.0
_AT_UTC = "2000-01-01T12:00:00Z"


def _registry():
    tokens = iter([f"tok-{role}-{i}" for role in
                   ("lens", "eyepiece", "handheld", "headset") for i in range(4)])
    return PairingRegistry(code_factory=lambda: "123456",
                           token_factory=lambda: next(tokens))


def _pair(gw, role="lens"):
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": "手机A",
                    "role": role}).encode())
    data = json.loads(raw)
    assert status == 200, data
    return data["token"], data["device"]


def _post_frame(gw, token, payload):
    status, raw, _ = gw.dispatch(
        "POST", "/sky/frame", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _site_for_lst_zero(lat_deg):
    lon = (-gmst(_JD_J2000)) % 360.0
    if lon > 180.0:
        lon -= 360.0
    return lat_deg, lon


def _render_frame(width, height, stars, *, background=100.0,
                  noise_sigma=1.0, psf_sigma=1.2, seed=7):
    """合成灰度帧：stars 为 [(x, y, 峰值幅度)]。"""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width]
    image = np.full((height, width), background, dtype=float)
    for x, y, amplitude in stars:
        image += amplitude * np.exp(
            -((xx - x) ** 2 + (yy - y) ** 2) / (2.0 * psf_sigma ** 2))
    return image + rng.normal(0.0, noise_sigma, size=image.shape)


def _png_base64(frame):
    from PIL import Image

    buffer = io.BytesIO()
    Image.fromarray(np.clip(frame, 0, 255).astype(np.uint8), mode="L") \
        .save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _catalog_frame():
    """从本仓星表投影出一帧合成星场（仅单测），并返回与之一致的元数据。"""
    lat, lon = _site_for_lst_zero(0.0)
    az, alt, fov = 0.0, 60.0, 30.0
    width, height = 900, 700
    size = (width, height)
    proj = PerspectiveProjection()
    view = ViewState(center_az=az, center_alt=alt, fov_deg=fov,
                     rotation=0.0, min_fov=0.5, max_fov=max(120.0, fov))
    station = GroundStation(lon, lat, 0.0, "test-sky-frame")
    selection = select_for_view(station, _JD_J2000, az, alt, fov,
                                limit_mag=6.5, max_count=400,
                                margin_deg=0.5)
    catalog = list(zip([float(a) for a in selection.az_deg],
                       [float(e) for e in selection.alt_deg]))
    catalog.reverse()                     # 亮星在前，与解算器口径一致
    points = []
    for star_az, star_alt in catalog:
        hit = sky_to_screen(star_az, star_alt, view, proj, size)
        if hit is None:
            continue
        x, y = hit
        if 20.0 <= x < width - 20.0 and 20.0 <= y < height - 20.0:
            points.append((float(x), float(y)))
    assert len(points) >= 16, f"星表只投出 {len(points)} 颗，无法构造合成星场"

    stars = [(x, y, 2000.0 * (0.82 ** i))
             for i, (x, y) in enumerate(points[:16])]
    frame = _render_frame(width, height, stars, noise_sigma=1.0)
    payload = {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": _png_base64(frame),
        "camera": {"fov_deg": fov},
        "prior": {"az_deg": az, "alt_deg": alt, "roll_deg": 0.0},
        "observer": {"lat_deg": lat, "lon_deg": lon, "at_utc": _AT_UTC},
    }
    return payload


# ---------------------------------------------------------------------------
# 成功路径：合成帧真的进入内置解算
# ---------------------------------------------------------------------------
def test_synthetic_frame_upload_reaches_builtin_solver(monkeypatch):
    """合成星场 → 检测 → 内置 quad 解算；回执字段必须来自解算结果。"""
    import mbdsdr_ai.sky_solve as sky_solve

    monkeypatch.setattr(sky_solve, "solver_status", lambda *a, **k: {
        "available": False, "reason": "单测固定走内置解算", "deprecated": {}})

    gw = DeviceGateway(registry=_registry())
    token, device = _pair(gw, "lens")
    status, body = _post_frame(gw, token, _catalog_frame())

    assert status == 200, body
    assert body["schema"] == "mbdsdr.sky-solve/1"
    assert body["solved"] is True, body
    assert body["error"] == ""
    assert body["solver"] == "builtin"
    assert body["detected_stars"] >= 8
    assert body["matched_stars"] > 0
    center = body["center"]
    assert 0.0 <= center["ra_deg"] < 360.0
    assert -90.0 <= center["dec_deg"] <= 90.0
    assert center["az_deg"] is not None
    assert center["alt_deg"] is not None
    assert body["rotation_deg"] is not None
    assert body["residual_deg"] is not None
    assert body["residual_arcsec"] == pytest.approx(
        body["residual_deg"] * 3600.0)
    assert body["image_size"] == {"width_px": 900, "height_px": 700}
    assert device["id"]


# ---------------------------------------------------------------------------
# 失败路径：每种原因都要具体、可机读
# ---------------------------------------------------------------------------
def test_synthetic_frame_without_stars_reports_no_stars_not_solved():
    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "lens")
    # 纯噪声、没有星点；但噪声σ > 0，避免被当成 flat_image。
    frame = np.random.default_rng(3).normal(100.0, 2.0, size=(240, 320))
    payload = {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": _png_base64(frame),
        "camera": {"fov_deg": 30.0},
        "prior": {"az_deg": 0.0, "alt_deg": 60.0, "roll_deg": 0.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    }
    status, body = _post_frame(gw, token, payload)
    assert status == 200, body
    assert body["solved"] is False
    assert body["error"] == "no_stars"
    assert body["center"]["ra_deg"] is None
    assert body["reason"].startswith("星点检测失败")


def test_synthetic_frame_with_too_few_stars_reports_too_few_stars():
    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "lens")
    frame = _render_frame(320, 240, [(80.0, 60.0, 900.0),
                                     (160.0, 100.0, 800.0),
                                     (240.0, 180.0, 700.0)])
    payload = {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": _png_base64(frame),
        "camera": {"fov_deg": 30.0},
        "prior": {"az_deg": 0.0, "alt_deg": 60.0, "roll_deg": 0.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    }
    status, body = _post_frame(gw, token, payload)
    assert status == 200, body
    assert body["solved"] is False
    assert body["error"] == "too_few_stars"
    assert body["detected_stars"] == 3
    assert "至少需要 8 颗" in body["reason"]


def test_synthetic_frame_solver_failure_reports_solve_failed():
    def failing_solver(points, image_size, fov_deg, *, prior, observer):
        return {"ok": False, "error": "solver_failed",
                "reason": "单测注入的解算失败"}

    gw = DeviceGateway(registry=_registry(), sky_frame_solver=failing_solver)
    token, _ = _pair(gw, "lens")
    frame = _render_frame(320, 240,
                          [(40.0 + 20.0 * i, 30.0 + 15.0 * (i % 5), 900.0)
                           for i in range(12)])
    payload = {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": _png_base64(frame),
        "camera": {"fov_deg": 30.0},
        "prior": {"az_deg": 0.0, "alt_deg": 60.0, "roll_deg": 0.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    }
    status, body = _post_frame(gw, token, payload)
    assert status == 200, body
    assert body["solved"] is False
    assert body["error"] == "solve_failed"
    assert "单测注入的解算失败" in body["reason"]


def test_synthetic_frame_missing_dependency_reports_dependency_missing(
        monkeypatch):
    import mbdsdr_ai.device_gateway as gateway_mod
    import mbdsdr_ai.sky_solve as sky_solve

    monkeypatch.setattr(sky_solve, "solver_status", lambda *a, **k: {
        "available": False, "reason": "单测：外部解算不可用", "deprecated": {}})
    monkeypatch.setattr(gateway_mod, "_builtin_solver_ready", lambda: False)

    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "lens")
    frame = _render_frame(320, 240,
                          [(40.0 + 20.0 * i, 30.0 + 15.0 * (i % 5), 900.0)
                           for i in range(12)])
    payload = {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": _png_base64(frame),
        "camera": {"fov_deg": 30.0},
        "prior": {"az_deg": 0.0, "alt_deg": 60.0, "roll_deg": 0.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    }
    status, body = _post_frame(gw, token, payload)
    assert status == 200, body
    assert body["solved"] is False
    assert body["error"] == "dependency_missing"
    assert body["center"]["az_deg"] is None


# ---------------------------------------------------------------------------
# 输入校验 / 角色边界
# ---------------------------------------------------------------------------
def test_sky_frame_rejects_handheld_role():
    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "handheld")
    status, body = _post_frame(gw, token, {"schema": SKY_FRAME_SCHEMA})
    assert status == 403
    assert body["error"] == "sky_frame_role_denied"


def test_sky_frame_rejects_wrong_schema_and_missing_prior():
    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "lens")
    status, body = _post_frame(gw, token, {"schema": "wrong"})
    assert status == 400
    assert body["error"] == "bad_request"

    status, body = _post_frame(gw, token, {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": "AAAA",
        "camera": {"fov_deg": 30.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    })
    assert status == 400
    assert "prior" in body["reason"]


def test_sky_frame_rejects_bad_base64():
    gw = DeviceGateway(registry=_registry())
    token, _ = _pair(gw, "lens")
    status, body = _post_frame(gw, token, {
        "schema": SKY_FRAME_SCHEMA,
        "image_base64": "not-base64!!!",
        "camera": {"fov_deg": 30.0},
        "prior": {"az_deg": 0.0, "alt_deg": 60.0},
        "observer": {"lat_deg": 0.0, "lon_deg": 0.0, "at_utc": _AT_UTC},
    })
    assert status == 400
    assert body["error"] == "bad_frame"
    assert body["solved"] is False
