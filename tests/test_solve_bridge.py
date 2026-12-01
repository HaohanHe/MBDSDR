# SPDX-License-Identifier: MIT
"""网关解算桥：合成星场已知 WCS、ASTAP 缺失/超时/星表缺/星点少、回执贯通。

测试口径
--------
* 合成星场由**已知 WCS** 的 ``ViewState`` 经仓库同一投影
  (``sky_to_screen`` + ``PerspectiveProjection``) 渲染成 PNG，真值就是
  构造它时的中心方位/俯仰/视场/横滚。因此「还原同一姿态」有客观基准；
* ``backend="builtin"`` 走仓库既有 quad 解算（HYG 星表），**不依赖
  ASTAP**，用来证明几何换算与解算链在离线条件下端到端成立；
* ASTAP 真实二进制缺失时，真解算用例 ``pytest.skip`` 并写明原因；
  适配器协议用假 ASTAP 脚本覆盖（成功/超时/非零/星点少/乱码/WCS 打乱）；
* 反证：真值校验函数对被调换/旋转的「解算结果」必须判失败；匹配星数
  硬下限不可被配置调到无意义。这两条保证测试不是假绿。
"""

import io
import json
import math
import os
import sys
import time
from functools import lru_cache

import numpy as np
import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.celestial_geometry import (  # noqa: E402
    GroundStation,
    PerspectiveProjection,
    altaz_to_j2000,
    radec_from_vec,
    vec_from_azalt,
    vec_from_radec,
)
from mbdsdr_ai.device_gateway import (  # noqa: E402
    DeviceGateway,
    PairingRegistry,
)
from mbdsdr_ai.new_spacetime import utc_to_jd  # noqa: E402
from mbdsdr_ai.sky_interaction import (  # noqa: E402
    ViewState,
    angular_distance_deg,
    screen_to_sky,
    sky_to_screen,
)
from mbdsdr_ai.skyengine.star_catalog import select_for_view  # noqa: E402
from mbdsdr_ai.sky_solve_bridge import (  # noqa: E402
    CAPTURE_SOLVE_SCHEMA,
    MIN_MATCHED_STARS_FLOOR,
    SolveConfig,
    horizon_roll_from_wcs,
    resolve_config,
    solve_capture_frame,
)

W = H = 800
FOV = 20.0
LAT, LON = 40.0, 116.0
IMU_AZ, IMU_ALT = 210.0, 35.0
PROJ = PerspectiveProjection()

#: 与内置解算共用的合成场景（渲染一次，多个用例复用）。
_TRUTH_AZ, _TRUTH_ALT, _TRUTH_ROLL = 210.3, 34.8, 1.5


@lru_cache(maxsize=1)
def _scene() -> dict:
    """渲染已知 WCS 的合成星场 PNG，并返回真值与元数据。"""
    import datetime as dt

    from PIL import Image

    at = dt.datetime(2026, 9, 27, 12, 0, tzinfo=dt.timezone.utc)
    jd = utc_to_jd(at)
    gs = GroundStation(LON, LAT, 0.0, "test")
    truth = ViewState(center_az=_TRUTH_AZ, center_alt=_TRUTH_ALT, fov_deg=FOV,
                      rotation=_TRUTH_ROLL, min_fov=0.5, max_fov=120.0)

    selection = select_for_view(gs, jd, IMU_AZ, IMU_ALT, FOV,
                                limit_mag=6.5, max_count=400,
                                margin_deg=0.5)
    img = np.zeros((H, W), dtype=float)
    yy, xx = np.mgrid[0:H, 0:W]
    sigma = 1.2
    for az, alt, mag in zip(selection.az_deg[::-1], selection.alt_deg[::-1],
                            selection.vmag[::-1]):
        x, y = sky_to_screen(float(az), float(alt), truth, PROJ, (W, H))
        if not (math.isfinite(x) and math.isfinite(y)
                and 2.0 <= x <= W - 3.0 and 2.0 <= y <= H - 3.0):
            continue
        amp = max(30.0, 400.0 * 10 ** (-0.4 * (float(mag) - 2.0)))
        x0, x1 = int(max(0, x - 5)), int(min(W, x + 6))
        y0, y1 = int(max(0, y - 5)), int(min(H, y + 6))
        gx = xx[y0:y1, x0:x1] - x
        gy = yy[y0:y1, x0:x1] - y
        img[y0:y1, x0:x1] += amp * np.exp(
            -(gx * gx + gy * gy) / (2.0 * sigma * sigma))
    rng = np.random.default_rng(3)
    img = np.clip(img + rng.normal(20.0, 1.0, img.shape), 0, 255)

    buf = io.BytesIO()
    Image.fromarray(img.astype(np.uint8), mode="L").save(buf, format="PNG")
    png = buf.getvalue()

    center_j2000 = altaz_to_j2000(vec_from_azalt(_TRUTH_AZ, _TRUTH_ALT), gs, jd)
    ra_c, dec_c = radec_from_vec(center_j2000)
    cd = _cd_from_view(truth, ra_c, dec_c, gs, jd)

    return {
        "png": png,
        "at_utc": at,
        "jd": jd,
        "site": {"lat_deg": LAT, "lon_deg": LON, "elevation_m": 0.0},
        "truth_ra": ra_c,
        "truth_dec": dec_c,
        "truth_az": _TRUTH_AZ,
        "truth_alt": _TRUTH_ALT,
        "truth_roll": _TRUTH_ROLL,
        "cd": cd,
        "fov": FOV,
        "metadata": {
            "t_utc": at.timestamp(),
            "imu": {"az_deg": IMU_AZ, "alt_deg": IMU_ALT, "roll_deg": 0.0},
            "site": {"lat_deg": LAT, "lon_deg": LON, "elevation_m": 0.0},
            "fov_deg": FOV,
        },
    }


def _cd_from_view(view: ViewState, ra_deg: float, dec_deg: float,
                  gs: GroundStation, jd: float):
    """把仓库投影在画面中心的一阶雅可比写成 FITS CD 矩阵（度/像素）。"""
    import numpy as np

    ra = math.radians(ra_deg)
    dec = math.radians(dec_deg)
    east = np.array([math.cos(ra), 0.0, math.sin(ra)])
    north = np.array([-math.sin(dec) * math.sin(ra), math.cos(dec),
                      math.sin(dec) * math.cos(ra)])
    center = vec_from_radec(ra_deg, dec_deg)

    def tangent(px: float, py: float):
        az, alt = screen_to_sky(px, py, view, PROJ, (W, H))
        v = altaz_to_j2000(vec_from_azalt(az, alt), gs, jd)
        xi = math.degrees(math.atan2(float(v @ east), float(v @ center)))
        eta = math.degrees(math.atan2(float(v @ north), float(v @ center)))
        return xi, eta

    xi_x, eta_x = tangent(W / 2.0 + 1.0, H / 2.0)
    xi_y, eta_y = tangent(W / 2.0, H / 2.0 - 1.0)
    return (xi_x, xi_y, eta_x, eta_y)


# ---------------------------------------------------------------------------
# 真值校验（反证用的唯一判据）
# ---------------------------------------------------------------------------
#: 合成图信噪比很好，允许 0.05° 中心误差；真实夜空必须另立门限。
TRUTH_CENTER_TOL_DEG = 0.05
TRUTH_ROLL_TOL_DEG = 0.2


def _assert_matches_truth(report: dict, *, center_tol: float = TRUTH_CENTER_TOL_DEG,
                          roll_tol: float = TRUTH_ROLL_TOL_DEG) -> None:
    """断言解算结果与渲染时的真值一致；被调换的结果在这里必须失败。"""
    assert report["solved"] is True, report.get("reason")
    scene = _scene()
    center = report["center"]
    sep = angular_distance_deg_scene(center["ra_deg"], center["dec_deg"],
                                     scene["truth_ra"], scene["truth_dec"])
    assert sep <= center_tol, f"中心偏差 {sep:.4f}° 超过 {center_tol}°"
    center_obj = report["center"]
    assert abs(center_obj["az_deg"] - scene["truth_az"]) <= center_tol
    assert abs(center_obj["alt_deg"] - scene["truth_alt"]) <= center_tol
    roll = report.get("roll_deg")
    if roll is not None:
        err = abs(((roll - scene["truth_roll"] + 180.0) % 360.0) - 180.0)
        assert err <= roll_tol, f"横滚误差 {err:.4f}° 超过 {roll_tol}°"


def _central_pixel_scale() -> float:
    """短边 800 px、视场 20° 的透视相机中心像素尺度（角秒/像素）。"""
    return 206264.80624709636 / ((min(W, H) * 0.5) / math.tan(math.radians(FOV) / 2))


def angular_distance_deg_scene(ra1: float, dec1: float,
                               ra2: float, dec2: float) -> float:
    """赤道坐标球面角距（度）。"""
    a1, d1 = math.radians(dec1), math.radians(ra1 - ra2)
    a2 = math.radians(dec2)
    cosd = (math.sin(a1) * math.sin(a2)
            + math.cos(a1) * math.cos(a2) * math.cos(d1))
    return math.degrees(math.acos(max(-1.0, min(1.0, cosd))))


# ---------------------------------------------------------------------------
# 内置后端：合成 PNG → 还原已知 WCS
# ---------------------------------------------------------------------------
def test_builtin_synthetic_png_restores_known_wcs():
    scene = _scene()
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 backend="builtin")
    assert report["schema"] == CAPTURE_SOLVE_SCHEMA
    assert report["status"] == "solved"
    assert report["solver"] == "builtin"
    assert report["error"] == ""
    assert report["elapsed_ms"] >= 0
    assert report["matched_stars"] >= MIN_MATCHED_STARS_FLOOR
    assert report["fov_deg"] == pytest.approx(FOV)
    assert report["pixel_scale_arcsec"] == pytest.approx(
        _central_pixel_scale(), rel=1e-6)
    # 与 IMU 的偏差：解算中心 (210.3, 34.8) 对 IMU (210, 35)。
    expected = angular_distance_deg(210.3, 34.8, IMU_AZ, IMU_ALT)
    assert report["delta_deg"] == pytest.approx(expected, abs=0.01)
    _assert_matches_truth(report)


def test_builtin_flat_frame_reports_too_few_stars():
    flat = np.zeros((H, W), dtype=np.uint8)
    report = solve_capture_frame(flat, _scene()["metadata"],
                                 backend="builtin")
    assert report["solved"] is False
    assert report["error"] == "too_few_stars"
    assert report["center"]["ra_deg"] is None
    assert report["center"]["az_deg"] is None
    assert report["delta_deg"] is None
    assert "星点" in report["reason"]


# ---------------------------------------------------------------------------
# ASTAP 缺失：必须 skip 真解算，而不是假绿
# ---------------------------------------------------------------------------
def _astap_available() -> bool:
    return os.path.isfile(os.path.expanduser(
        os.environ.get("MBDSDR_ASTAP_PATH", "")))


@pytest.mark.skipif(not _astap_available(),
                    reason="未安装/未配置真实 ASTAP 二进制"
                           "（MBDSDR_ASTAP_PATH），无法离线证明真实解算精度")
def test_real_astap_solves_synthetic_png():
    scene = _scene()
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 backend="astap")
    assert report["solved"] is True, report.get("reason")
    assert report["solver"] == "astap"
    assert report["matched_stars"] >= MIN_MATCHED_STARS_FLOOR
    _assert_matches_truth(report)


def test_astap_missing_binary_is_explicit(monkeypatch):
    monkeypatch.delenv("MBDSDR_ASTAP_PATH", raising=False)
    scene = _scene()
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 backend="astap")
    assert report["solved"] is False
    assert report["status"] == "unsolved"
    assert report["error"] == "binary_missing"
    assert "ASTAP" in report["reason"]
    assert report["center"]["ra_deg"] is None


# ---------------------------------------------------------------------------
# 假 ASTAP：协议 / 错误映射 / WCS 校验
# ---------------------------------------------------------------------------
def _fake_astap(tmp_path, mode: str, wcs: dict) -> str:
    """写一个假 ASTAP 可执行脚本；成功时按 `wcs` 写 .ini。"""
    script = tmp_path / "fake_astap.py"
    script.write_text(
        "import json, os, sys, time\n"
        "args = sys.argv[1:]\n"
        "log = os.environ.get('FAKE_ASTAP_LOG')\n"
        "if log:\n"
        "    with open(log, 'w', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(args))\n"
        "mode = os.environ.get('FAKE_ASTAP_MODE', 'success')\n"
        "wcs = json.loads(os.environ['FAKE_ASTAP_WCS'])\n"
        "out_base = args[args.index('-o') + 1]\n"
        "if mode == 'timeout':\n"
        "    time.sleep(5)\n"
        "    sys.exit(0)\n"
        "if mode == 'nonzero':\n"
        "    sys.stderr.write('fake astap internal stderr')\n"
        "    sys.exit(3)\n"
        "if mode == 'garbage':\n"
        "    open(out_base + '.ini', 'w').write('not a solver output')\n"
        "    sys.exit(0)\n"
        "lines = ['PLTSOLVD=' + ('F' if mode == 'toofew' else 'T'),\n"
        "         'CRVAL1=%r' % wcs['ra'], 'CRVAL2=%r' % wcs['dec'],\n"
        "         'CD1_1=%r' % wcs['cd'][0], 'CD1_2=%r' % wcs['cd'][1],\n"
        "         'CD2_1=%r' % wcs['cd'][2], 'CD2_2=%r' % wcs['cd'][3],\n"
        "         'FOV=%r' % wcs['fov'],\n"
        "         'MATCHES=%d' % wcs.get('matches', 15),\n"
        "         'RMSE_ARCSEC=3.5']\n"
        "open(out_base + '.ini', 'w').write('\\n'.join(lines) + '\\n')\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        exe = tmp_path / "fake_astap.cmd"
        exe.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
                       encoding="utf-8")
    else:
        exe = tmp_path / "fake_astap.sh"
        exe.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n',
            encoding="utf-8")
        exe.chmod(0o755)
    return str(exe)


def _fake_wcs(scene: dict, **over) -> dict:
    wcs = {"ra": scene["truth_ra"], "dec": scene["truth_dec"],
           "cd": list(scene["cd"]), "fov": FOV, "matches": 15}
    wcs.update(over)
    return wcs


def _run_fake(tmp_path, monkeypatch, scene, mode="success", **wcs_over):
    log = tmp_path / "args.json"
    exe = _fake_astap(tmp_path, mode, _fake_wcs(scene, **wcs_over))
    catalog = tmp_path / "catalog"
    catalog.mkdir(exist_ok=True)
    (catalog / "dummy.1476").write_text("db", encoding="utf-8")
    monkeypatch.setenv("FAKE_ASTAP_MODE", mode)
    monkeypatch.setenv("FAKE_ASTAP_WCS", json.dumps(_fake_wcs(scene, **wcs_over)))
    monkeypatch.setenv("FAKE_ASTAP_LOG", str(log))
    config = SolveConfig(astap_path=exe, catalog_dir=str(catalog), timeout_s=5.0)
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 config=config, backend="astap")
    return report, log


def test_fake_astap_success_maps_full_wcs(tmp_path, monkeypatch):
    scene = _scene()
    report, log = _run_fake(tmp_path, monkeypatch, scene)
    assert report["solved"] is True, report["reason"]
    assert report["solver"] == "astap"
    assert report["matched_stars"] == 15
    assert report["center"]["ra_deg"] == pytest.approx(scene["truth_ra"], abs=1e-6)
    assert report["center"]["dec_deg"] == pytest.approx(scene["truth_dec"], abs=1e-6)
    assert report["rotation_deg"] is not None
    assert report["pixel_scale_arcsec"] == pytest.approx(
        _central_pixel_scale(), rel=1e-3)
    assert report["fov_deg"] == pytest.approx(FOV)
    # 体例：地表坐标与 IMU 偏差都来自同一条坐标链。
    assert report["center"]["az_deg"] == pytest.approx(210.3, abs=0.02)
    assert report["center"]["alt_deg"] == pytest.approx(34.8, abs=0.02)
    assert report["delta_deg"] == pytest.approx(
        angular_distance_deg(210.3, 34.8, IMU_AZ, IMU_ALT), abs=0.02)
    _assert_matches_truth(report)
    args = json.loads(log.read_text(encoding="utf-8"))
    assert "-d" in args and "-fov" in args
    assert "-wcs" in args


def test_astap_missing_catalog_dir_is_explicit(tmp_path):
    scene = _scene()
    exe = _fake_astap(tmp_path, "success", _fake_wcs(scene))
    config = SolveConfig(astap_path=exe,
                         catalog_dir=str(tmp_path / "nonexistent"),
                         timeout_s=5.0)
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 config=config, backend="astap")
    assert report["solved"] is False
    assert report["error"] == "catalog_missing"
    assert "星表" in report["reason"]


def test_fake_astap_timeout(tmp_path, monkeypatch):
    scene = _scene()
    exe = _fake_astap(tmp_path, "timeout", _fake_wcs(scene))
    monkeypatch.setenv("FAKE_ASTAP_MODE", "timeout")
    monkeypatch.setenv("FAKE_ASTAP_WCS", json.dumps(_fake_wcs(scene)))
    config = SolveConfig(astap_path=exe, timeout_s=0.4)
    started = time.monotonic()
    report = solve_capture_frame(scene["png"], scene["metadata"],
                                 config=config, backend="astap")
    assert report["solved"] is False
    assert report["error"] == "timeout"
    assert time.monotonic() - started < 4.0


def test_fake_astap_nonzero_exit(tmp_path, monkeypatch):
    scene = _scene()
    report, _ = _run_fake(tmp_path, monkeypatch, scene, mode="nonzero")
    assert report["solved"] is False
    assert report["error"] == "nonzero_exit"
    assert "fake astap internal stderr" not in str(report)


def test_fake_astap_too_few_stars(tmp_path, monkeypatch):
    scene = _scene()
    report, _ = _run_fake(tmp_path, monkeypatch, scene, matches=3)
    assert report["solved"] is False
    assert report["error"] == "too_few_stars"
    assert report["center"]["ra_deg"] is None


def test_fake_astap_not_solved_flag_is_no_match(tmp_path, monkeypatch):
    scene = _scene()
    report, _ = _run_fake(tmp_path, monkeypatch, scene, mode="toofew")
    assert report["solved"] is False
    assert report["error"] == "no_match"


def test_two_star_match_is_rejected_even_with_solved_flag(tmp_path, monkeypatch):
    """反证：把匹配门槛放宽到 2 颗也「成功」时，桥必须拒绝。"""
    assert MIN_MATCHED_STARS_FLOOR >= 8, "硬下限被调低了，反证会失效"
    scene = _scene()
    report, _ = _run_fake(tmp_path, monkeypatch, scene, matches=2)
    assert report["solved"] is False
    assert report["error"] == "too_few_stars"
    assert "不足" in report["reason"]


def test_shuffled_cd_matrix_is_rejected(tmp_path, monkeypatch):
    scene = _scene()
    c11, _c12, c21, _c22 = scene["cd"]
    # 把一个轴的列重复到另一个轴：行列式为 0、两轴共线，必须拒绝。
    report, _ = _run_fake(tmp_path, monkeypatch, scene,
                          cd=[c11, c11, c21, c21])
    assert report["solved"] is False
    assert report["error"] == "inconsistent_wcs"
    assert report["center"]["ra_deg"] is None


def test_garbage_astap_output_is_rejected(tmp_path, monkeypatch):
    scene = _scene()
    report, _ = _run_fake(tmp_path, monkeypatch, scene, mode="garbage")
    assert report["solved"] is False
    assert report["error"] == "parse_error"


# ---------------------------------------------------------------------------
# 坐标口径：WCS 横滚 ↔ sky-pose/1 横滚
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("roll", [0.0, 17.5, 45.0, 90.0, 270.0])
def test_roll_conversion_matches_projection(roll):
    scene = _scene()
    gs = GroundStation(LON, LAT, 0.0, "test")
    view = ViewState(center_az=_TRUTH_AZ, center_alt=_TRUTH_ALT, fov_deg=FOV,
                     rotation=roll, min_fov=0.5, max_fov=120.0)
    cd = _cd_from_view(view, scene["truth_ra"], scene["truth_dec"],
                       gs, scene["jd"])
    got = horizon_roll_from_wcs(cd, scene["truth_ra"], scene["truth_dec"],
                                scene["site"], scene["jd"])
    assert got == pytest.approx(roll % 360.0, abs=0.05)


# ---------------------------------------------------------------------------
# 反证：真值守卫必须能识破被调换的结果
# ---------------------------------------------------------------------------
def _solved_report(scene: dict) -> dict:
    return solve_capture_frame(scene["png"], scene["metadata"],
                               backend="builtin")


def test_truth_guard_detects_shuffled_center():
    scene = _scene()
    report = _solved_report(scene)
    _assert_matches_truth(report)          # 原始结果应通过
    shuffled = dict(report)
    shuffled["center"] = {"ra_deg": (scene["truth_ra"] + 37.0) % 360.0,
                          "dec_deg": scene["truth_dec"]}
    with pytest.raises(AssertionError):
        _assert_matches_truth(shuffled)


def test_truth_guard_tolerances_are_not_vacuous():
    """容差必须紧到能识破「打乱后仍算通过」的程度。"""
    assert TRUTH_CENTER_TOL_DEG <= 0.2
    assert TRUTH_ROLL_TOL_DEG <= 1.0


# ---------------------------------------------------------------------------
# 网关唯一解算入口：POST /sky/frame
# ---------------------------------------------------------------------------
def _gateway(registry=None, **kw) -> DeviceGateway:
    return DeviceGateway(registry=registry or _registry(), **kw)


def _registry():
    tokens = iter(["tok-lens-1", "tok-eye-1"])
    return PairingRegistry(code_factory=lambda: "123456",
                           token_factory=lambda: next(tokens))


def _pair(gw, role="lens") -> dict:
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": "手机A",
                    "role": role}).encode())
    assert status == 200
    return json.loads(raw)


def _sky_payload(png: bytes, *, schema="mbdsdr.sky-frame/1") -> dict:
    import base64

    return {
        "schema": schema,
        "image_base64": base64.b64encode(png).decode("ascii"),
        "image_format": "png",
        "camera": {"fov_deg": FOV},
        "prior": {"az_deg": IMU_AZ, "alt_deg": IMU_ALT, "roll_deg": 0.0},
        "observer": {"lat_deg": LAT, "lon_deg": LON,
                     "at_utc": _scene()["at_utc"].isoformat()},
    }


def _post_sky(gw, token, payload):
    status, raw, _ = gw.dispatch(
        "POST", "/sky/frame", json.dumps(payload).encode(),
        {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def test_sky_frame_entry_carries_injected_solution():
    def solver(frame_bytes, metadata):
        assert frame_bytes.startswith(b"\x89PNG")
        assert metadata["site"]["lat_deg"] == LAT
        assert metadata["fov_deg"] == FOV
        return {
            "ok": True,
            "schema": CAPTURE_SOLVE_SCHEMA,
            "status": "solved",
            "solved": True,
            "solver": "astap",
            "center": {"ra_deg": 277.0, "dec_deg": -10.2,
                       "az_deg": 210.3, "alt_deg": 34.8},
            "delta_deg": 0.36,
            "roll_deg": 1.5,
            "matched_stars": 14,
            "detected_stars": 20,
            "elapsed_ms": 42,
            "reason": "",
            "error": "",
            "attempts": [],
        }

    gw = _gateway(sky_frame_solver=solver)
    paired = _pair(gw)
    status, body = _post_sky(gw, paired["token"], _sky_payload(_scene()["png"]))
    assert status == 200, body
    assert body["schema"] == CAPTURE_SOLVE_SCHEMA
    assert body["solved"] is True
    assert body["solver"] == "astap"
    assert body["delta_deg"] == pytest.approx(0.36)


def test_sky_frame_entry_preserves_failure_reason():
    from mbdsdr_ai.sky_solve_bridge import unsolved_report

    def solver(frame_bytes, metadata):
        return unsolved_report("timeout", "ASTAP 解算超时（>10s）")

    gw = _gateway(sky_frame_solver=solver)
    paired = _pair(gw)
    status, body = _post_sky(gw, paired["token"], _sky_payload(_scene()["png"]))
    assert status == 200
    assert body["solved"] is False
    assert body["error"] == "timeout"
    assert body["status"] == "unsolved"
    assert "超时" in body["reason"]


def test_sky_frame_default_chain_falls_back_to_builtin(monkeypatch):
    """无 ASTAP、无 tetra3 时，auto 链必须落到内置 quad 并写明 solver。"""
    monkeypatch.delenv("MBDSDR_ASTAP_PATH", raising=False)
    monkeypatch.delenv("MBDSDR_ASTAP_DB", raising=False)
    gw = _gateway()
    paired = _pair(gw)
    status, body = _post_sky(gw, paired["token"], _sky_payload(_scene()["png"]))
    assert status == 200, body
    assert body["solved"] is True, body.get("reason")
    assert body["solver"] == "builtin"
    assert [a["solver"] for a in body["attempts"]] == \
        ["astap", "tetra3", "builtin"]
    assert body["attempts"][0]["ok"] is False
    assert body["attempts"][-1]["solver"] == "builtin"
    assert body["attempts"][-1]["ok"] is True


def test_sky_frame_rejects_handheld_role():
    gw = _gateway()
    paired = _pair(gw, "handheld")
    status, body = _post_sky(gw, paired["token"], _sky_payload(_scene()["png"]))
    assert status == 403
    assert body["error"] == "sky_frame_role_denied"


def test_sky_frame_rejects_wrong_schema_and_bad_base64():
    gw = _gateway()
    paired = _pair(gw)
    status, body = _post_sky(gw, paired["token"],
                             _sky_payload(_scene()["png"], schema="wrong"))
    assert status == 400
    assert body["error"] == "bad_request"

    payload = _sky_payload(_scene()["png"])
    payload["image_base64"] = "not-base64!!!"
    status, body = _post_sky(gw, paired["token"], payload)
    assert status == 400
    assert body["error"] == "frame_unreadable"
    assert body["solved"] is False


def test_auto_chain_prefers_astap_when_available(tmp_path, monkeypatch):
    """回退顺序反证：把 ASTAP 放第一位时，成功回执的 solver 必须是 astap。"""
    from mbdsdr_ai.sky_solve_bridge import BACKEND_ORDER

    assert BACKEND_ORDER == ("astap", "tetra3", "builtin")
    scene = _scene()
    # 以 auto 跑一次并断言选中的就是 astap（内置 quad 也随时可用）。
    log = tmp_path / "args.json"
    exe = _fake_astap(tmp_path, "success", _fake_wcs(scene))
    catalog = tmp_path / "catalog"
    catalog.mkdir(exist_ok=True)
    (catalog / "dummy.1476").write_text("db", encoding="utf-8")
    monkeypatch.setenv("FAKE_ASTAP_MODE", "success")
    monkeypatch.setenv("FAKE_ASTAP_WCS", json.dumps(_fake_wcs(scene)))
    monkeypatch.setenv("FAKE_ASTAP_LOG", str(log))
    config = SolveConfig(astap_path=exe, catalog_dir=str(catalog), timeout_s=5.0)
    auto = solve_capture_frame(scene["png"], scene["metadata"],
                               config=config, backend="auto")
    assert auto["solved"] is True, auto.get("reason")
    assert auto["solver"] == "astap"
    assert [a["solver"] for a in auto["attempts"]] == ["astap"]


def test_auto_chain_order_is_not_builtin_first():
    """顺序守卫：内置 quad 不能排在 ASTAP 前面，否则 WCS 精度会被悄悄丢掉。"""
    from mbdsdr_ai.sky_solve_bridge import BACKEND_ORDER

    assert BACKEND_ORDER[0] == "astap"
    assert BACKEND_ORDER[-1] == "builtin"


def test_resolve_config_reads_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MBDSDR_ASTAP_PATH", str(tmp_path / "astap"))
    monkeypatch.setenv("MBDSDR_ASTAP_DB", str(tmp_path / "db"))
    cfg = resolve_config()
    assert cfg.astap_path == str(tmp_path / "astap")
    assert cfg.catalog_dir == str(tmp_path / "db")
