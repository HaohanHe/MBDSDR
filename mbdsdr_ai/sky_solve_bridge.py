# SPDX-License-Identifier: MIT
"""网关侧「拍照 → 知道指哪儿」解算桥（第一阶段：ASTAP 外置）。

这个模块只做一件事：把**手机上传的一帧原始图像 + 位姿元数据**变成一份
结构化解算回执，供 `POST /sky/frame` 原样回给手机。它不写硬件、不调
站址、不碰 SDR。

求解链（`backend="auto"`，默认）：**外部 ASTAP → tetra3 → 仓库内置
quad**，逐级回退；`attempts` 记录每一级的成败与原因，回执 `solver` 是
实际成功的那一级。回执 schema 统一为 `mbdsdr.capture-solve/1`，失败词表
统一为：`bad_request` / `frame_unreadable` / `frame_too_large` /
`too_few_stars` / `no_match` / `timeout` / `binary_missing` /
`catalog_missing` / `nonzero_exit` / `parse_error` / `inconsistent_wcs` /
`wcs_missing` / `missing_site` / `missing_fov_hint` / `solver_unavailable` /
`solver_error`。

坐标口径（**只有一套**，不另立坐标系）
--------------------------------------
* ``center.ra_deg`` / ``center.dec_deg``：解算 WCS 的中心，J2000 赤道坐标；
* ``sky.az_deg`` / ``sky.alt_deg``：同一方向经 ``celestial_geometry`` 的
  ``j2000_to_altaz`` 折成的**地平坐标**，与 ``sky-pose/1`` 的
  ``az_deg``/``alt_deg`` 完全同口径（北=0 东=90，地平=0 天顶=90）；
* ``delta_deg``：``sky`` 与同一帧 ``sky-pose/1`` 里的 IMU 方位/俯仰之间的
  球面角距（``sky_interaction.angular_distance_deg``）。这就是界面上的
  「偏差 x.x°」——它回答「这张图对应哪片天、和 IMU 报的方向差多少度」；
* ``rotation_deg``：FITS WCS 的画面旋转角（CROTA2 语义，+y 轴相对北、
  向东为正）；
* ``roll_deg``：把 WCS 的 +y 轴折算到**地平切平面**后，相对「仰角增大
  方向」的顺时针旋转，与 ``sky-pose/1.roll_deg`` 同一约定。两者不是同
  一个量：前者是赤道系位置角，后者是设备相对地平线的横滚，差一个视差角。

失败一律 ``solved=False`` + 结构化 ``error`` + 具体 ``reason``，绝不回半
信半疑的坐标。明确覆盖：``binary_missing``（ASTAP 未安装）/ 
``catalog_missing``（星表目录缺失或为空）/ ``timeout`` / ``too_few_stars``
/ ``no_match`` / ``frame_unreadable`` / ``inconsistent_wcs`` 等。

诚实边界
--------
* 本模块从未在真实 ASTAP 二进制 + 真实星表 + 真实夜空照片上跑过；离线
  测试用合成星场与假 ASTAP 脚本证明**协议、几何换算、WCS 校验**正确；
* ``backend="builtin"`` 是仓库既有 quad 解算（HYG 星表）的接线，只用于
  离线可验证与降级演示，不是本阶段的对外承诺；
* 真实解算精度、镜头畸变、曝光拖线、星表覆盖都必须真机夜空才能证明。
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np

from .celestial_geometry import (
    GroundStation,
    azalt_from_vec,
    j2000_to_altaz,
    radec_from_vec,
    vec_from_radec,
)
from .new_spacetime import utc_to_jd
from .sky_interaction import angular_distance_deg
from .sky_solve import (
    ASTAP_DB_ENV_VAR,
    ASTAP_ENV_VAR,
    DEFAULT_TIMEOUT_S,
    MIN_SOLVE_STARS,
    solve_astap,
)

__all__ = [
    "ASTAP_DB_ENV_VAR",
    "ASTAP_ENV_VAR",
    "CAPTURE_SOLVE_SCHEMA",
    "DEFAULT_TIMEOUT_S",
    "BACKEND_ORDER",
    "MIN_MATCHED_STARS_FLOOR",
    "RESIDUAL_TOLERANCE_DEG",
    "SolveConfig",
    "astap_availability",
    "horizon_roll_from_wcs",
    "resolve_config",
    "solve_capture_frame",
    "unsolved_report",
]

#: 解算回执 schema；与 `device_gateway.CAPTURE_SOLVE_SCHEMA` 是同一个字符串。
CAPTURE_SOLVE_SCHEMA = "mbdsdr.capture-solve/1"

#: 匹配星数硬下限。配置只能往上调，不能调到低于它——否则「放宽阈值」会
#: 让一两颗星也冒充解算成功。
MIN_MATCHED_STARS_FLOOR: int = MIN_SOLVE_STARS

#: 回退顺序：外部 ASTAP → tetra3 → 仓库内置 quad。顺序是有意为之：
#: 先精确 WCS（ASTAP 给 CD 矩阵），再星点库，最后不依赖外部依赖的内置解算。
BACKEND_ORDER: Tuple[str, ...] = ("astap", "tetra3", "builtin")

#: 残差分级阈值（度）；只用于 `within_tolerance`，不构成「已对准」结论。
RESIDUAL_TOLERANCE_DEG: float = 0.5

#: CD 矩阵校验：两轴尺度比与剪切容差（非方形像素/轻微畸变仍可接受）。
_MAX_AXIS_RATIO: float = 5.0
_MIN_AXIS_RATIO: float = 0.2
_MAX_SHEAR: float = 0.2


@dataclass(frozen=True)
class SolveConfig:
    """解算后端配置（全部来自显式参数或环境变量）。"""

    astap_path: Optional[str] = None
    catalog_dir: Optional[str] = None
    timeout_s: float = DEFAULT_TIMEOUT_S


def _finite(value: Any) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _wrap180(deg: float) -> float:
    out = (float(deg) + 180.0) % 360.0 - 180.0
    return 180.0 if out == -180.0 else out


def resolve_config(*, astap_path: Optional[str] = None,
                   catalog_dir: Optional[str] = None,
                   timeout_s: Optional[float] = None) -> SolveConfig:
    """解析解算后端配置；显式参数优先，其次环境变量。"""
    exe = astap_path if astap_path is not None \
        else os.environ.get(ASTAP_ENV_VAR)
    db = catalog_dir if catalog_dir is not None \
        else os.environ.get(ASTAP_DB_ENV_VAR)
    timeout = _finite(timeout_s)
    if timeout is None or timeout <= 0.0:
        timeout = DEFAULT_TIMEOUT_S
    return SolveConfig(
        astap_path=os.path.expanduser(str(exe)) if exe else None,
        catalog_dir=os.path.expanduser(str(db)) if db else None,
        timeout_s=float(timeout),
    )


def astap_availability(config: Optional[SolveConfig] = None
                       ) -> Dict[str, Any]:
    """检查 ASTAP 二进制与星表目录是否就绪（不启动进程）。

    Returns:
        ``{"available": bool, "error": ""|"binary_missing"|"catalog_missing",
        "reason": str}``。
    """
    cfg = config if config is not None else resolve_config()
    if not cfg.astap_path:
        return {
            "available": False,
            "error": "binary_missing",
            "reason": (f"ASTAP 未安装或未配置：设置环境变量 {ASTAP_ENV_VAR} "
                       f"或传入 astap_path"),
        }
    if not os.path.isfile(cfg.astap_path):
        return {
            "available": False,
            "error": "binary_missing",
            "reason": f"ASTAP 二进制不存在：{cfg.astap_path}",
        }
    if cfg.catalog_dir:
        if not os.path.isdir(cfg.catalog_dir):
            return {
                "available": False,
                "error": "catalog_missing",
                "reason": f"ASTAP 星表目录不存在：{cfg.catalog_dir}",
            }
        try:
            if not os.listdir(cfg.catalog_dir):
                return {
                    "available": False,
                    "error": "catalog_missing",
                    "reason": f"ASTAP 星表目录为空：{cfg.catalog_dir}",
                }
        except OSError as exc:
            return {
                "available": False,
                "error": "catalog_missing",
                "reason": (f"ASTAP 星表目录不可读：{type(exc).__name__}: "
                           f"{exc}"),
            }
    return {"available": True, "error": "", "reason": ""}


# ---------------------------------------------------------------------------
# 元数据 / 帧解码
# ---------------------------------------------------------------------------
def _parse_metadata(metadata: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """把回执所需的元数据规整成内部字典；缺关键项时返回 (None, 原因)。"""
    if not isinstance(metadata, Mapping):
        return None, "metadata 必须是对象"

    t_utc = _finite(metadata.get("t_utc"))
    if t_utc is None:
        return None, "metadata.t_utc 必须是 Unix 秒"

    imu_raw = metadata.get("imu")
    if not isinstance(imu_raw, Mapping):
        return None, "metadata.imu 必须是含 az_deg/alt_deg 的对象"
    az = _finite(imu_raw.get("az_deg"))
    alt = _finite(imu_raw.get("alt_deg"))
    roll = _finite(imu_raw.get("roll_deg", 0.0))
    if az is None or alt is None or roll is None:
        return None, "metadata.imu 的 az_deg/alt_deg/roll_deg 必须是有限数值"
    if not (-90.0 <= alt <= 90.0):
        return None, f"metadata.imu.alt_deg 越界（{alt}°）"

    site = None
    site_raw = metadata.get("site")
    if site_raw is not None:
        if not isinstance(site_raw, Mapping):
            return None, "metadata.site 必须是对象或省略"
        lat = _finite(site_raw.get("lat_deg"))
        lon = _finite(site_raw.get("lon_deg"))
        elev = _finite(site_raw.get("elevation_m", 0.0))
        if lat is None or lon is None or elev is None:
            return None, "metadata.site 的 lat_deg/lon_deg 必须是有限数值"
        if not (-90.0 <= lat <= 90.0):
            return None, f"metadata.site.lat_deg 越界（{lat}°）"
        if not (-360.0 <= lon <= 360.0):
            return None, f"metadata.site.lon_deg 越界（{lon}°）"
        site = {"lat_deg": lat, "lon_deg": lon, "elevation_m": elev}

    fov = metadata.get("fov_deg")
    if fov is not None:
        fov = _finite(fov)
        if fov is None or not (0.0 < fov <= 180.0):
            return None, f"metadata.fov_deg 必须在 (0, 180] 度内，收到 {fov!r}"

    return {
        "t_utc": float(t_utc),
        "at_utc": datetime.fromtimestamp(float(t_utc), tz=timezone.utc),
        "imu": {"az_deg": az % 360.0, "alt_deg": alt, "roll_deg": roll},
        "site": site,
        "fov_deg": fov,
    }, ""


def _decode_frame(frame: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """把 bytes/路径/二维数组统一成灰度数组 + 原始字节 + 尺寸。"""
    raw: Optional[bytes] = None
    mime: Optional[str] = None
    array: Optional[np.ndarray] = None

    try:
        if isinstance(frame, (bytes, bytearray, memoryview)):
            raw = bytes(frame)
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as img:
                mime = Image.MIME.get(img.format or "", None)
                array = np.asarray(img.convert("L"), dtype=float)
        elif isinstance(frame, (str, os.PathLike)):
            path = os.path.expanduser(os.fspath(frame))
            if not os.path.isfile(path):
                return None, f"图像文件不存在：{path}"
            with open(path, "rb") as fh:
                raw = fh.read()
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as img:
                mime = Image.MIME.get(img.format or "", None)
                array = np.asarray(img.convert("L"), dtype=float)
        else:
            array = np.asarray(frame, dtype=float)
            if array.ndim != 2:
                return None, f"图像数组必须是二维灰度，收到 {array.ndim} 维"
    except Exception as exc:  # noqa: BLE001 - 解码失败必须变成结构化原因
        return None, f"图像无法解码：{type(exc).__name__}: {exc}"

    if array is None or array.ndim != 2 or array.size == 0:
        return None, "图像解码结果为空"
    if not bool(np.all(np.isfinite(array))):
        return None, "图像含 NaN/Inf，不能用于星点检测"
    height, width = int(array.shape[0]), int(array.shape[1])
    if min(width, height) < 3:
        return None, f"图像尺寸过小：{width}x{height}"

    return {
        "array": array,
        "bytes": raw,
        "mime": mime or ("image/png" if raw is not None else None),
        "width_px": width,
        "height_px": height,
        "sha256": (hashlib.sha256(raw).hexdigest() if raw is not None else None),
    }, ""


# ---------------------------------------------------------------------------
# 坐标换算
# ---------------------------------------------------------------------------
def _local_tangent_basis(az_deg: float, alt_deg: float
                         ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """地平系在 (az, alt) 处的切平面基：中心向量、仰角方向、方位方向。"""
    az = math.radians(az_deg)
    alt = math.radians(alt_deg)
    center = np.array([math.cos(alt) * math.cos(az),
                       math.cos(alt) * math.sin(az),
                       -math.sin(alt)], dtype=float)
    e_alt = np.array([-math.sin(alt) * math.cos(az),
                      -math.sin(alt) * math.sin(az),
                      -math.cos(alt)], dtype=float)
    e_az = np.array([-math.cos(alt) * math.sin(az),
                     math.cos(alt) * math.cos(az),
                     0.0], dtype=float)
    # e_az 的解析导数长度是 cos(alt)，这里归一化；否则方位方向的角会
    # 被 cos(alt) 压缩，横滚换算随纬度/高度漂移。
    norm = float(np.linalg.norm(e_az))
    if norm > 0.0:
        e_az = e_az / norm
    return center, e_alt, e_az


def horizon_roll_from_wcs(cd: Any, ra_deg: float, dec_deg: float,
                          site: Mapping[str, float], jd_ut1: float
                          ) -> Optional[float]:
    """WCS CD 矩阵 → 与 ``sky-pose/1.roll_deg`` 同约定的横滚（度）。

    ``cd = (CD1_1, CD1_2, CD2_1, CD2_2)``；FITS 的 +y 轴（画面上方）在
    切平面里的方向是 ``(CD1_2, CD2_2)``（东, 北）。把它转到地平系后，
    相对「仰角增大方向」的顺时针夹角就是设备横滚。
    """
    try:
        c11, c12, c21, c22 = (float(cd[0]), float(cd[1]),
                              float(cd[2]), float(cd[3]))
    except (TypeError, ValueError, IndexError):
        return None
    if not all(math.isfinite(v) for v in (c11, c12, c21, c22)):
        return None

    ra = math.radians(ra_deg)
    dec = math.radians(dec_deg)
    # 与 celestial_geometry.vec_from_radec 同一约定：
    #   v = (cosδ sinα, sinδ, -cosδ cosα)
    east = np.array([math.cos(ra), 0.0, math.sin(ra)])
    north = np.array([-math.sin(dec) * math.sin(ra),
                      math.cos(dec),
                      math.sin(dec) * math.cos(ra)])
    up_j2000 = c12 * east + c22 * north
    norm = float(np.linalg.norm(up_j2000))
    if norm <= 0.0:
        return None
    up_j2000 /= norm

    station = GroundStation(float(site["lon_deg"]), float(site["lat_deg"]),
                            float(site.get("elevation_m", 0.0)),
                            "solve_bridge")
    center_j2000 = vec_from_radec(float(ra_deg), float(dec_deg))
    try:
        center_altaz = j2000_to_altaz(center_j2000, station, float(jd_ut1))
        up_altaz = j2000_to_altaz(up_j2000, station, float(jd_ut1))
    except Exception:  # noqa: BLE001 - 换算失败按未知处理，不猜
        return None
    az, alt = azalt_from_vec(center_altaz)
    _, e_alt, e_az = _local_tangent_basis(az, alt)
    return math.degrees(math.atan2(-float(up_altaz @ e_az),
                                   float(up_altaz @ e_alt))) % 360.0


def _validate_cd(cd: Any) -> str:
    """CD 矩阵几何自洽性；返回空串表示可用，否则给原因。

    校验项：有限、行列式非零、两轴尺度比合理、两轴近似正交。打乱
    CD 项通常会在后两项露馅——避免把乱码当成合法姿态。
    """
    try:
        c11, c12, c21, c22 = (float(cd[0]), float(cd[1]),
                              float(cd[2]), float(cd[3]))
    except (TypeError, ValueError, IndexError):
        return "CD 矩阵必须是 4 个有限数值"
    if not all(math.isfinite(v) for v in (c11, c12, c21, c22)):
        return "CD 矩阵含非有限值"
    det = c11 * c22 - c12 * c21
    if not math.isfinite(det) or det == 0.0:
        return "CD 矩阵行列式为 0，姿态退化"
    sx = math.hypot(c11, c21)
    sy = math.hypot(c12, c22)
    if sx <= 0.0 or sy <= 0.0:
        return "CD 矩阵有零长度轴"
    ratio = sy / sx
    if not (_MIN_AXIS_RATIO <= ratio <= _MAX_AXIS_RATIO):
        return f"CD 矩阵两轴尺度比异常（{ratio:.3g}）"
    shear = abs(c11 * c12 + c21 * c22) / (sx * sy)
    if shear > _MAX_SHEAR:
        return f"CD 矩阵两轴不近似正交（剪切 {shear:.3g}）"
    return ""


# ---------------------------------------------------------------------------
# 回执构造
# ---------------------------------------------------------------------------
_CENTER_KEYS = ("ra_deg", "dec_deg", "az_deg", "alt_deg")


def _empty_center() -> Dict[str, Optional[float]]:
    return {key: None for key in _CENTER_KEYS}


def _envelope(*, status: str, solved: bool, solver: Optional[str],
              meta: Optional[Mapping[str, Any]],
              frame: Optional[Mapping[str, Any]],
              elapsed_ms: int, error: str = "", reason: str = "",
              note: str = "", detected_stars: int = 0,
              attempts: Optional[List[Dict[str, Any]]] = None
              ) -> Dict[str, Any]:
    imu = dict(meta["imu"]) if meta else None
    return {
        "ok": bool(solved),
        "schema": CAPTURE_SOLVE_SCHEMA,
        "status": status,
        "solved": bool(solved),
        "solver": solver,
        # 成功才填；失败四项全 null，但仍保留对象形状，调用方无需判空。
        "center": _empty_center(),
        "rotation_deg": None,
        "roll_deg": None,
        "pixel_scale_arcsec": None,
        "fov_deg": None,
        "detected_stars": int(detected_stars),
        "matched_stars": None,
        "elapsed_ms": int(max(0, elapsed_ms)),
        "residual_deg": None,
        "residual_arcsec": None,
        "within_tolerance": False,
        "imu": imu,
        "delta_deg": None,
        "roll_delta_deg": None,
        "image_size": None if frame is None else {
            "width_px": frame.get("width_px"),
            "height_px": frame.get("height_px"),
        },
        "frame": None if frame is None else {
            "width_px": frame.get("width_px"),
            "height_px": frame.get("height_px"),
            "mime": frame.get("mime"),
            "sha256": frame.get("sha256"),
        },
        "attempts": list(attempts or []),
        "error": error,
        "reason": reason,
        "note": note,
    }


def _unsolved(code: str, reason: str, *, started: float,
              solver: Optional[str] = None,
              meta: Optional[Mapping[str, Any]] = None,
              frame: Optional[Mapping[str, Any]] = None,
              detected_stars: int = 0,
              attempts: Optional[List[Dict[str, Any]]] = None
              ) -> Dict[str, Any]:
    return _envelope(status="unsolved", solved=False, solver=solver, meta=meta,
                     frame=frame,
                     elapsed_ms=int((time.monotonic() - started) * 1000),
                     error=code, reason=reason, detected_stars=detected_stars,
                     attempts=attempts)


def unsolved_report(code: str, reason: str,
                    *, detected_stars: int = 0) -> Dict[str, Any]:
    """请求在网关层就被拒时的回执（与解算回执同一 schema）。"""
    return _envelope(status="unsolved", solved=False, solver=None, meta=None,
                     frame=None, elapsed_ms=0, error=code, reason=reason,
                     detected_stars=detected_stars)


def _finish(report: Dict[str, Any], *, meta: Mapping[str, Any],
            delta_deg: Optional[float],
            roll: Optional[float]) -> Dict[str, Any]:
    """补上与 IMU 的偏差与横滚差。"""
    report["imu"] = dict(meta["imu"])
    report["roll_deg"] = roll
    if delta_deg is not None:
        report["delta_deg"] = float(delta_deg)
    if roll is not None:
        report["roll_delta_deg"] = _wrap180(float(roll)
                                            - float(meta["imu"]["roll_deg"]))
    return report


# ---------------------------------------------------------------------------
# 后端
# ---------------------------------------------------------------------------
_ASTAP_ERROR_MAP = {
    "not_configured": ("binary_missing", "ASTAP 未安装或路径不可用"),
    "catalog_missing": ("catalog_missing", "ASTAP 星表目录不可用"),
    "missing_image": ("frame_unreadable", "ASTAP 无法读取上传帧"),
    "timeout": ("timeout", "ASTAP 解算超时"),
    "nonzero_exit": ("nonzero_exit", "ASTAP 退出码非零"),
    "parse_error": ("parse_error", "ASTAP 输出不可解析"),
    "no_match": ("no_match", "星点未能在星表中找到匹配"),
    "too_few_stars": ("too_few_stars", "匹配星点太少"),
    "missing_prior": ("bad_request", "缺少 IMU 先验位姿"),
    "missing_observer": ("missing_site", "缺少观测站址/时刻"),
    "solver_error": ("solver_error", "ASTAP 解算内部错误"),
    "bad_input": ("bad_request", "解算输入不合法"),
}


def _solve_with_astap(frame_info: Mapping[str, Any],
                      meta: Mapping[str, Any],
                      cfg: SolveConfig,
                      started: float,
                      detected_stars: int = 0) -> Dict[str, Any]:
    availability = astap_availability(cfg)
    if not availability["available"]:
        return _unsolved(availability["error"], availability["reason"],
                         started=started, solver="astap", meta=meta,
                         frame=frame_info)

    site = meta.get("site")
    observer = None
    if site is not None:
        jd = utc_to_jd(meta["at_utc"])
        observer = {"lat_deg": site["lat_deg"], "lon_deg": site["lon_deg"],
                    "jd_ut1": jd, "elevation_m": site["elevation_m"]}

    tmp_path = None
    try:
        suffix = ".png" if str(frame_info.get("mime") or "").endswith("png") \
            else ".jpg"
        fd, tmp_path = tempfile.mkstemp(prefix="mbd-capture-", suffix=suffix)
        os.close(fd)
        if frame_info.get("bytes") is not None:
            with open(tmp_path, "wb") as fh:
                fh.write(frame_info["bytes"])
        else:
            from PIL import Image

            arr = np.asarray(frame_info["array"], dtype=float)
            lo = float(arr.min())
            hi = float(arr.max())
            scaled = np.zeros_like(arr, dtype=np.uint8) if hi <= lo else (
                (arr - lo) / (hi - lo) * 255.0).astype(np.uint8)
            Image.fromarray(scaled, mode="L").save(tmp_path)

        out = solve_astap(
            tmp_path,
            (frame_info["width_px"], frame_info["height_px"]),
            meta.get("fov_deg"),
            astap_path=cfg.astap_path,
            catalog_dir=cfg.catalog_dir,
            prior=meta["imu"],
            observer=observer,
            timeout_s=cfg.timeout_s,
            min_matched_stars=MIN_MATCHED_STARS_FLOOR,
            horizon_optional=site is None,
        )
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    if not out.get("ok"):
        code = str(out.get("error") or "solver_error")
        mapped, fallback = _ASTAP_ERROR_MAP.get(code, ("solver_error",
                                                       "ASTAP 解算失败"))
        detail = str(out.get("reason") or fallback)
        return _unsolved(mapped, detail, started=started, solver="astap",
                         meta=meta, frame=frame_info)

    cd = out.get("cd")
    if cd is None:
        return _unsolved("wcs_missing",
                         "ASTAP 回执缺少 CD 矩阵，无法给出旋转角/像素尺度",
                         started=started, solver="astap", meta=meta,
                         frame=frame_info)
    why = _validate_cd(cd)
    if why:
        return _unsolved("inconsistent_wcs", f"ASTAP 的 WCS 不自洽：{why}",
                         started=started, solver="astap", meta=meta,
                         frame=frame_info)

    ra = _finite(out.get("ra_deg"))
    dec = _finite(out.get("dec_deg"))
    if ra is None or dec is None:
        return _unsolved("parse_error", "ASTAP 回执缺少中心 RA/Dec",
                         started=started, solver="astap", meta=meta,
                         frame=frame_info)

    solved = out.get("solved") or {}
    sky_az = _finite(solved.get("az_deg"))
    sky_alt = _finite(solved.get("alt_deg"))
    delta = None
    note = ""
    if sky_az is None or sky_alt is None:
        note = ("缺观测站址/时刻：只能给出 J2000 赤道解，"
                "无法折算地平方位/俯仰与 IMU 偏差")
    else:
        delta = angular_distance_deg(sky_az, sky_alt,
                                     meta["imu"]["az_deg"],
                                     meta["imu"]["alt_deg"])

    roll = None
    if site is not None:
        roll = horizon_roll_from_wcs(cd, ra, dec, site, utc_to_jd(meta["at_utc"]))

    report = _envelope(status="solved", solved=True, solver="astap", meta=meta,
                       frame=frame_info, elapsed_ms=int(
                           (time.monotonic() - started) * 1000),
                       note=note, detected_stars=detected_stars)
    report.update({
        "center": {"ra_deg": ra % 360.0, "dec_deg": dec,
                   "az_deg": (None if sky_az is None else sky_az % 360.0),
                   "alt_deg": sky_alt},
        "rotation_deg": _finite(out.get("rotation_deg")),
        "pixel_scale_arcsec": _finite(out.get("pixel_scale_arcsec")),
        "fov_deg": _finite(out.get("fov_deg")),
        "matched_stars": out.get("matched_stars"),
        "residual_deg": delta,
        "residual_arcsec": None if delta is None else delta * 3600.0,
        "within_tolerance": bool(delta is not None
                                 and delta <= RESIDUAL_TOLERANCE_DEG),
    })
    return _finish(report, meta=meta, delta_deg=delta, roll=roll)


def _solve_with_builtin(frame_info: Mapping[str, Any],
                        meta: Mapping[str, Any],
                        started: float,
                        centroids: Optional[List[Tuple[float, float]]] = None,
                        detected_stars: int = 0) -> Dict[str, Any]:
    """仓库内置 quad 解算（HYG 星表）；离线验证与最后一级回退。"""
    site = meta.get("site")
    if site is None:
        return _unsolved("missing_site",
                         "内置解算需要观测站址与时刻才能把星表投到地平系",
                         started=started, solver="builtin", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)
    fov = meta.get("fov_deg")
    if fov is None:
        return _unsolved("missing_fov_hint",
                         "内置解算需要相机视场先验（metadata.fov_deg）",
                         started=started, solver="builtin", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)

    from .sky_pointing_pipeline import CameraParams, solve_and_verify

    if not centroids:
        return _unsolved("too_few_stars",
                         f"内置解算可用星点不足：{detected_stars} 颗",
                         started=started, solver="builtin", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)
    outcome = solve_and_verify(
        [(float(x), float(y)) for x, y in centroids],
        CameraParams(width_px=frame_info["width_px"],
                     height_px=frame_info["height_px"], fov_deg=fov),
        meta["imu"]["az_deg"], meta["imu"]["alt_deg"],
        site["lat_deg"], site["lon_deg"], meta["at_utc"],
        solver="builtin",
    )
    if not outcome.ok:
        code = str(outcome.error or "solver_error")
        mapped = {
            "too_few_points": "too_few_stars",
            "bad_points": "too_few_stars",
            "no_stars": "too_few_stars",
            "flat_image": "too_few_stars",
            "bad_image": "frame_unreadable",
            "bad_camera": "missing_fov_hint",
            "no_site": "missing_site",
            "solver_unavailable": "solver_unavailable",
            "solver_failed": "solver_error",
            "bad_solution": "no_match",
        }.get(code, "solver_error")
        return _unsolved(mapped, str(outcome.reason or "内置解算失败"),
                         started=started, solver="builtin", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)

    delta = None
    if outcome.az_deg is not None and outcome.alt_deg is not None:
        delta = angular_distance_deg(outcome.az_deg, outcome.alt_deg,
                                     meta["imu"]["az_deg"],
                                     meta["imu"]["alt_deg"])

    report = _envelope(
        status="solved", solved=True, solver="builtin", meta=meta,
        frame=frame_info, elapsed_ms=int((time.monotonic() - started) * 1000),
        detected_stars=detected_stars)
    report.update({
        "center": {"ra_deg": float(outcome.ra_deg) % 360.0,
                   "dec_deg": float(outcome.dec_deg),
                   "az_deg": (None if outcome.az_deg is None
                              else outcome.az_deg % 360.0),
                   "alt_deg": outcome.alt_deg},
        "rotation_deg": None,
        "roll_deg": outcome.roll_deg,
        "pixel_scale_arcsec": _central_pixel_scale(frame_info, fov),
        "fov_deg": float(fov),
        "matched_stars": int(outcome.matched_stars),
        "residual_deg": delta,
        "residual_arcsec": None if delta is None else delta * 3600.0,
        "within_tolerance": bool(delta is not None
                                 and delta <= RESIDUAL_TOLERANCE_DEG),
        "note": "内置 quad 解算（HYG 星表）；像素尺度来自视场先验，非 WCS",
    })
    return _finish(report, meta=meta, delta_deg=delta,
                   roll=outcome.roll_deg)


def _central_pixel_scale(frame_info: Mapping[str, Any],
                         fov_deg: float) -> Optional[float]:
    """视场先验 → 透视相机中心像素尺度（角秒/像素）。"""
    from .celestial_geometry import PerspectiveProjection

    ppr = PerspectiveProjection().screen_scale(
        float(min(frame_info["width_px"], frame_info["height_px"])),
        float(fov_deg))
    return 206264.80624709636 / ppr if ppr > 0.0 else None


def _solve_with_tetra3(frame_info: Mapping[str, Any],
                       meta: Mapping[str, Any],
                       started: float,
                       centroids: Optional[List[Tuple[float, float]]] = None,
                       detected_stars: int = 0) -> Dict[str, Any]:
    """tetra3 星点解算（需已检测星点 + 视场先验 + 站址/时刻）。"""
    site = meta.get("site")
    if site is None:
        return _unsolved("missing_site", "tetra3 解算需要观测站址与时刻",
                         started=started, solver="tetra3", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)
    fov = meta.get("fov_deg")
    if fov is None:
        return _unsolved("missing_fov_hint",
                         "tetra3 解算需要相机视场先验（metadata.fov_deg）",
                         started=started, solver="tetra3", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)
    if not centroids:
        return _unsolved("too_few_stars",
                         f"tetra3 可用星点不足：{detected_stars} 颗",
                         started=started, solver="tetra3", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)

    from .sky_solve import solve_tetra3

    jd = utc_to_jd(meta["at_utc"])
    observer = {"lat_deg": site["lat_deg"], "lon_deg": site["lon_deg"],
                "jd_ut1": jd, "elevation_m": site["elevation_m"]}
    out = solve_tetra3(
        [(float(x), float(y)) for x, y in centroids],
        (frame_info["width_px"], frame_info["height_px"]), float(fov),
        prior=meta["imu"], observer=observer,
    )
    if not out.get("ok"):
        code = str(out.get("error") or "solver_error")
        mapped = {
            "not_configured": "solver_unavailable",
            "too_few_stars": "too_few_stars",
            "no_match": "no_match",
            "parse_error": "parse_error",
            "missing_observer": "missing_site",
            "missing_prior": "bad_request",
            "solver_error": "solver_error",
            "bad_input": "bad_request",
        }.get(code, "solver_error")
        return _unsolved(mapped, str(out.get("reason") or "tetra3 解算失败"),
                         started=started, solver="tetra3", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)

    solved = out.get("solved") or {}
    sky_az = _finite(solved.get("az_deg"))
    sky_alt = _finite(solved.get("alt_deg"))
    if sky_az is None or sky_alt is None:
        return _unsolved("parse_error", "tetra3 回执缺少地平方位/俯仰",
                         started=started, solver="tetra3", meta=meta,
                         frame=frame_info, detected_stars=detected_stars)

    station = GroundStation(float(site["lon_deg"]), float(site["lat_deg"]),
                            float(site["elevation_m"]), "solve_bridge")
    center_j2000 = altaz_to_j2000(vec_from_azalt(sky_az, sky_alt), station, jd)
    ra, dec = radec_from_vec(center_j2000)
    delta = angular_distance_deg(sky_az, sky_alt, meta["imu"]["az_deg"],
                                 meta["imu"]["alt_deg"])

    report = _envelope(
        status="solved", solved=True, solver="tetra3", meta=meta,
        frame=frame_info, elapsed_ms=int((time.monotonic() - started) * 1000),
        detected_stars=detected_stars)
    report.update({
        "center": {"ra_deg": ra % 360.0, "dec_deg": dec,
                   "az_deg": sky_az % 360.0, "alt_deg": sky_alt},
        "rotation_deg": _finite(out.get("rotation_deg")),
        "roll_deg": None,
        "pixel_scale_arcsec": _central_pixel_scale(frame_info, fov),
        "fov_deg": _finite(out.get("fov_deg")) or float(fov),
        "matched_stars": out.get("matched_stars"),
        "residual_deg": delta,
        "residual_arcsec": delta * 3600.0,
        "within_tolerance": bool(delta <= RESIDUAL_TOLERANCE_DEG),
        "note": "tetra3 星点解算；旋转角为解算器报告值，未折算地平横滚",
    })
    return _finish(report, meta=meta, delta_deg=delta, roll=None)


def _detect(frame_info: Mapping[str, Any]
            ) -> Tuple[List[Tuple[float, float]], int, str]:
    """检测星点；返回 ``(centroids, count, 失败原因)``，不抛异常。"""
    try:
        from .star_detect import detect_stars

        result = detect_stars(frame_info["array"])
    except Exception as exc:  # noqa: BLE001 - 检测失败转结构化原因
        return [], 0, f"星点检测异常：{type(exc).__name__}: {exc}"
    if not getattr(result, "ok", False):
        return [], 0, str(getattr(result, "reason", "") or "星点检测失败")
    centroids = [(float(c[0]), float(c[1])) for c in result.centroids]
    return centroids, len(centroids), ""


def solve_capture_frame(frame: Any, metadata: Any, *,
                        config: Optional[SolveConfig] = None,
                        backend: str = "auto",
                        astap_path: Optional[str] = None,
                        catalog_dir: Optional[str] = None,
                        timeout_s: Optional[float] = None
                        ) -> Dict[str, Any]:
    """解算一帧手机上传图像，返回 ``mbdsdr.capture-solve/1`` 回执。

    Args:
        frame: ``bytes``（PNG/JPEG）、图像路径或二维灰度 ``numpy`` 数组。
        metadata: ``{"t_utc": float, "imu": {"az_deg","alt_deg","roll_deg"},
            "site": {"lat_deg","lon_deg","elevation_m"}?, "fov_deg"?}``。
        config: 已解析的配置；None 时由 ``astap_path``/``catalog_dir``/
            ``timeout_s`` 与环境变量解析。
        backend: ``"auto"``（默认，按 ``BACKEND_ORDER`` 依次回退：
            ASTAP → tetra3 → 内置 quad），或 ``"astap"`` / ``"tetra3"`` /
            ``"builtin"`` 强制单一路径（测试与排障用）。

    Returns:
        回执字典。任何失败都不抛异常，``solved=False`` 且带机读 ``error``
        与具体 ``reason``；``attempts`` 记录每一级解算器的尝试结果，
        ``solver`` 是**实际成功**的那一级。成功时含中心 RA/Dec、
        地平方位/俯仰、旋转角、横滚、像素尺度、视场、检测/匹配星数、
        残差、耗时，以及与 IMU 的 ``delta_deg``。
    """
    started = time.monotonic()
    if backend not in ("auto", "astap", "tetra3", "builtin"):
        return _unsolved("bad_request",
                         f"未知解算后端 {backend!r}；可用 auto/astap/tetra3/builtin",
                         started=started)

    cfg = config or resolve_config(astap_path=astap_path,
                                   catalog_dir=catalog_dir,
                                   timeout_s=timeout_s)

    meta, why = _parse_metadata(metadata)
    if meta is None:
        return _unsolved("bad_request", why, started=started)
    frame_info, why = _decode_frame(frame)
    if frame_info is None:
        return _unsolved("frame_unreadable", why, started=started, meta=meta)

    centroids, detected, detect_reason = _detect(frame_info)
    order = BACKEND_ORDER if backend == "auto" else (backend,)
    attempts: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []

    try:
        for name in order:
            if name == "astap":
                report = _solve_with_astap(frame_info, meta, cfg, started,
                                           detected_stars=detected)
            elif name == "tetra3":
                report = _solve_with_tetra3(frame_info, meta, started,
                                            centroids=centroids,
                                            detected_stars=detected)
            else:
                report = _solve_with_builtin(frame_info, meta, started,
                                             centroids=centroids,
                                             detected_stars=detected)
            attempt = {
                "solver": name,
                "ok": bool(report.get("solved")),
                "error": str(report.get("error") or ""),
                "reason": str(report.get("reason") or ""),
                "elapsed_ms": int(report.get("elapsed_ms") or 0),
            }
            attempts.append(attempt)
            if report.get("solved"):
                report["attempts"] = attempts
                report["detected_stars"] = detected
                return report
            failures.append(attempt)
    except Exception as exc:  # noqa: BLE001 - 契约要求任何路径都不抛
        return _unsolved("solver_error",
                         f"解算桥内部异常：{type(exc).__name__}: {exc}",
                         started=started, solver=backend, meta=meta,
                         frame=frame_info, detected_stars=detected,
                         attempts=attempts)

    code = _pick_failure(failures, detected)
    detail = "；".join(
        f"{item['solver']}：{item['reason'] or item['error']}"
        for item in failures if item["error"] or item["reason"]) \
        or detect_reason or "所有解算后端都未给出可用结果"
    return _unsolved(code, detail, started=started, meta=meta,
                     frame=frame_info, detected_stars=detected,
                     attempts=attempts)


def _pick_failure(failures: List[Mapping[str, Any]], detected: int) -> str:
    """合并多级失败为一个主因；调用方仍能从 ``attempts`` 看全细节。"""
    codes = [str(item.get("error") or "") for item in failures]
    if detected < MIN_MATCHED_STARS_FLOOR:
        return "too_few_stars"
    for preferred in ("no_match", "timeout", "inconsistent_wcs", "parse_error",
                      "nonzero_exit", "catalog_missing", "solver_error"):
        if preferred in codes:
            return preferred
    if "binary_missing" in codes:
        return "binary_missing"
    for code in codes:
        if code and code != "solver_unavailable":
            return code
    return "solver_unavailable"
