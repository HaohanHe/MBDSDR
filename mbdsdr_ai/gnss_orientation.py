# SPDX-License-Identifier: MIT
"""
gnss_orientation.py — GNSS 星座天空视图与“反推自身朝向”
==========================================================

两条链：

1. **星座天空视图**：把接收机输出的 GSV 语句按 talker 聚合，得到
   GPS / GLONASS / Galileo / 北斗 各星座可见卫星的方位角/仰角/信噪比。
   输入既可以是带校验和的原始 NMEA 行，也可以是不带校验和的裸语句。

2. **反推朝向**：GNSS 卫星的真实方位/仰角（星历/接收机给出）与设备自身
   坐标系里测得的同一批卫星方位/仰角配对，求两套坐标之间的旋转：

   - 1 对参考：只能求航向 yaw 与俯仰 pitch（roll 不可观）；
   - ≥2 对参考：用 Kabsch/SVD 求完整旋转矩阵，分解出 yaw/pitch/roll。

   这对“手机/相机/云台不知道自己朝哪”的场景是硬需求：先把设备朝向标定
   出来，后面的星表叠加、云台指向才有共同基准。

诚实边界：NMEA GSV 里的方位角是接收机**自身天线坐标系**下的绝对方位，
不是“设备朝向”。只有当设备与接收机同体、或你另有一组设备系测量值时，
配对求出的旋转才等于设备相对地理北的朝向。本模块把这一前提写进
``note``，不把它伪装成无条件结论。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "CONSTELLATIONS",
    "constellation_name",
    "parse_gsv_lines",
    "gnss_sky_view",
    "estimate_heading_from_matches",
    "orientation_from_reference",
    "orientation_from_gnss_view",
]

#: NMEA talker -> 星座中文名
CONSTELLATIONS: Dict[str, str] = {
    "GP": "GPS",
    "GL": "GLONASS",
    "GA": "Galileo",
    "GB": "北斗",
    "BD": "北斗",
    "GQ": "QZSS",
    "GI": "NavIC",
    "GN": "多星座",
}


def constellation_name(talker: str) -> str:
    return CONSTELLATIONS.get(str(talker or "").upper(), str(talker or "未知"))


def _norm180(x: float) -> float:
    return (float(x) + 180.0) % 360.0 - 180.0


def _as_lines(lines: Any) -> List[str]:
    if isinstance(lines, str):
        return [ln for ln in lines.replace("\r", "\n").split("\n") if ln.strip()]
    if isinstance(lines, (list, tuple)):
        return [str(ln) for ln in lines if str(ln).strip()]
    return []


def parse_gsv_lines(lines: Any) -> Dict[str, Any]:
    """解析一行/多行 GSV，按 talker 聚合为完整可见卫星列表。

    容忍两种输入：
      - 原始 NMEA（``$GPGSV,3,1,...*75``）；
      - 裸语句（``$GPGSV,3,1,...``，无校验和）。

    多帧按 talker + 卫星 PRN 去重合并；不依赖接收机一定按顺序输出。
    解析不了的行走 ``skipped`` 计数，绝不猜卫星位置。
    """
    from .new_spacetime import parse_gnss_gsv

    raw = _as_lines(lines)
    frames: Dict[str, List[Dict[str, Any]]] = {}
    skipped = 0
    for line in raw:
        s = line.strip()
        if not s.startswith("$"):
            skipped += 1
            continue
        # 原始行带 *HH 校验和时先按标准解析器校验；裸语句直接解析。
        if "*" in s:
            try:
                from .serial_gnss import NMEAParser
                parsed = NMEAParser().parse(s)
            except Exception as exc:  # noqa: BLE001 - 校验器不可用时退回宽松解析
                # 标准解析器不可用 → 退回宽松解析（结果仍如实带 skipped 计数），留痕
                logger.debug("gnss_orientation NMEAParser 不可用，退回宽松解析: %s", exc)
                parsed = parse_gnss_gsv(s)
            if parsed is None:
                # 多帧 GSV 的中间帧会被聚合器返回 None；先自行校验校验和，
                # 校验不过的坏行直接跳过，绝不把损坏数据当卫星。
                try:
                    from .serial_gnss import nmea_checksum
                    body, cs = s[1:].split("*", 1)
                    if nmea_checksum(body) != int(cs.strip(), 16):
                        skipped += 1
                        continue
                except Exception as exc:  # noqa: BLE001
                    # 校验和算不出来/格式坏 → 计入 skipped（绝不把坏行当卫星），留痕
                    logger.debug("gnss_orientation GSV 校验和不可判，跳过该行: %s", exc)
                    skipped += 1
                    continue
                parsed = parse_gnss_gsv(s)
        else:
            parsed = parse_gnss_gsv(s)
        if not parsed:
            skipped += 1
            continue
        if parsed.get("sentence") not in (None, "GSV"):
            # 明确不是 GSV（例如误传入 GGA/RMC）：不计入星座天空图
            skipped += 1
            continue
        talker = str(parsed.get("talker", "")).upper()
        if not talker:
            skipped += 1
            continue
        frames.setdefault(talker, []).extend(parsed.get("sats") or [])

    constellations: Dict[str, Any] = {}
    all_sats: List[Dict[str, Any]] = []
    for talker, sats in frames.items():
        seen = set()
        uniq: List[Dict[str, Any]] = []
        for sat in sats:
            sid = sat.get("id")
            key = str(sid)
            if key in seen:
                continue
            seen.add(key)
            item = {
                "constellation": constellation_name(talker),
                "talker": talker,
                "id": sid,
                "az_deg": (float(sat["azimuth"])
                           if sat.get("azimuth") is not None else None),
                "alt_deg": (float(sat["elevation"])
                            if sat.get("elevation") is not None else None),
                "snr_db": (float(sat["snr_db"])
                           if sat.get("snr_db") is not None else None),
            }
            uniq.append(item)
            all_sats.append(item)
        constellations[constellation_name(talker)] = {
            "talker": talker,
            "count": len(uniq),
            "satellites": uniq,
        }
    all_sats.sort(key=lambda s: (-(s.get("snr_db") or -1.0),
                                 -(s.get("alt_deg") or -90.0)))
    return {
        "constellations": constellations,
        "satellites": all_sats,
        "total": len(all_sats),
        "skipped_lines": skipped,
        "source": "nmea-gsv",
        "note": ("GSV 的方位角/仰角是接收机天线坐标系下的绝对方向；"
                 "它可用于星座天空图，也可与设备系测量值配对反推设备朝向。"),
    }


def gnss_sky_view(lines: Any) -> Dict[str, Any]:
    """对外入口：多行 GSV -> 星座天空视图。"""
    return parse_gsv_lines(lines)


def _match_fields(m: Dict[str, Any]) -> Tuple[Optional[float], Optional[float],
                                               Optional[float], Optional[float],
                                               float]:
    """从一条配对记录里取 (真实方位, 真实仰角, 设备方位, 设备仰角, 权重)。"""
    def _pick(*keys, default=None):
        for k in keys:
            if k in m and m[k] is not None:
                try:
                    return float(m[k])
                except (TypeError, ValueError):
                    pass
        return default

    true_az = _pick("true_az_deg", "gnss_az_deg", "gnss_az", "sky_az_deg",
                    "az_deg")
    true_el = _pick("true_el_deg", "gnss_el_deg", "gnss_el", "sky_el_deg",
                    "alt_deg", "elevation_deg")
    dev_az = _pick("device_az_deg", "measured_az_deg", "meas_az_deg",
                   "device_az", "measured_az")
    dev_el = _pick("device_el_deg", "measured_el_deg", "meas_el_deg",
                   "device_el", "measured_el")
    weight = m.get("weight")
    if weight is None:
        weight = m.get("snr_db")
    try:
        weight = float(weight) if weight is not None else 1.0
    except (TypeError, ValueError):
        weight = 1.0
    if weight <= 0:
        weight = 1.0
    # 接近天顶时方位角病态，按 cos(仰角) 降权
    if true_el is not None:
        weight *= max(0.05, math.cos(math.radians(min(89.0, abs(true_el)))))
    return true_az, true_el, dev_az, dev_el, weight


def _measure_fields(m: Dict[str, Any]) -> Tuple[Optional[float], Optional[float],
                                                float]:
    """从“设备测量”记录里取 (方位, 仰角, 权重)；允许通用 az/el 键。"""
    def _pick(*keys, default=None):
        for k in keys:
            if k in m and m[k] is not None:
                try:
                    return float(m[k])
                except (TypeError, ValueError):
                    pass
        return default

    az = _pick("device_az_deg", "measured_az_deg", "meas_az_deg",
               "device_az", "measured_az", "az_deg", "azimuth_deg")
    el = _pick("device_el_deg", "measured_el_deg", "meas_el_deg",
               "device_el", "measured_el", "alt_deg", "el_deg", "elevation_deg")
    weight = m.get("weight")
    if weight is None:
        weight = m.get("snr_db")
    try:
        weight = float(weight) if weight is not None else 1.0
    except (TypeError, ValueError):
        weight = 1.0
    if weight <= 0:
        weight = 1.0
    if el is not None:
        weight *= max(0.05, math.cos(math.radians(min(89.0, abs(el)))))
    return az, el, weight


def estimate_heading_from_matches(matches: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """用“真实方位 - 设备方位”的加权圆均值估计设备航向。

    ``matches`` 每条至少给出真实方位与设备方位；推荐同时给仰角和 SNR：:

        {"gnss_az_deg": 135.0, "device_az_deg": 105.0, "gnss_el_deg": 40.0,
         "snr_db": 32}

    返回 ``yaw_deg``（设备相对地理北的航向，顺时针）、``spread_deg``
    （圆标准差）、``n``、``weight_sum``、``residuals_deg``、``note``。
    匹配不足/全无效时 ``ok=False``。
    """
    diffs: List[float] = []
    weights: List[float] = []
    residuals: List[Dict[str, Any]] = []
    for m in matches or []:
        ta, te, da, de, w = _match_fields(m)
        if ta is None or da is None:
            continue
        diff = _norm180(ta - da)
        diffs.append(diff)
        weights.append(w)
        residuals.append({
            "name": m.get("name") or m.get("id") or m.get("satellite", ""),
            "true_az_deg": round(ta, 3),
            "device_az_deg": round(da, 3),
            "yaw_diff_deg": round(diff, 3),
            "weight": round(w, 4),
        })
    if not diffs:
        return {"ok": False, "yaw_deg": None, "spread_deg": None, "n": 0,
                "error": "没有可用的（真实方位, 设备方位）配对；"
                         "请提供至少一条带 gnss_az_deg 与 device_az_deg 的记录"}

    sx = sum(w * math.cos(math.radians(d)) for d, w in zip(diffs, weights))
    sy = sum(w * math.sin(math.radians(d)) for d, w in zip(diffs, weights))
    wsum = sum(weights)
    yaw = math.degrees(math.atan2(sy, sx)) % 360.0
    r = math.sqrt(sx * sx + sy * sy) / wsum if wsum > 0 else 0.0
    r = max(1e-9, min(1.0, r))
    spread = math.degrees(math.sqrt(max(0.0, -2.0 * math.log(r))))
    return {
        "ok": True,
        "yaw_deg": round(yaw, 3),
        "spread_deg": round(spread, 3),
        "n": len(diffs),
        "weight_sum": round(wsum, 4),
        "residuals_deg": residuals,
        "method": "weighted-circular-mean",
        "note": ("yaw 是“真实方位 - 设备方位”的加权均值；前提是配对记录里的"
                 "设备方位与真实方位指向同一颗卫星。"),
    }


def _vec_from_azalt(az_deg: float, alt_deg: float) -> List[float]:
    az = math.radians(float(az_deg))
    el = math.radians(float(alt_deg))
    ce = math.cos(el)
    return [ce * math.cos(az), ce * math.sin(az), math.sin(el)]


def _rotation_to_euler(R) -> Tuple[float, float, float]:
    """R = Rz(yaw) Ry(pitch) Rx(roll) -> (yaw, pitch, roll) 度。"""
    yaw = math.degrees(math.atan2(float(R[1][0]), float(R[0][0])))
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, -float(R[2][0])))))
    roll = math.degrees(math.atan2(float(R[2][1]), float(R[2][2])))
    return yaw, pitch, roll


def orientation_from_reference(references: Sequence[Dict[str, Any]],
                               measured: Optional[Sequence[Dict[str, Any]]] = None
                               ) -> Dict[str, Any]:
    """由已知天体/卫星的“真实 az/el”与“设备测得 az/el”求设备姿态。

    用法一（推荐，配对写在一起）::

        orientation_from_reference([
            {"true_az_deg": 135, "true_el_deg": 40,
             "device_az_deg": 105, "device_el_deg": 35},
            {"true_az_deg": 210, "true_el_deg": 25,
             "device_az_deg": 180, "device_el_deg": 22},
        ])

    用法二（两列分开）::

        orientation_from_reference(true_list, measured_list)

    1 对参考只能给出 yaw/pitch；≥2 对非共线参考用 Kabsch/SVD 求完整旋转。
    返回 ``yaw_deg/pitch_deg/roll_deg``、``rms_error_deg``、``n``、``method``。
    """
    pairs: List[Tuple[float, float, float, float, float]] = []
    if measured is None:
        for m in references or []:
            ta, te, da, de, w = _match_fields(m)
            if None in (ta, te, da, de):
                continue
            pairs.append((float(ta), float(te), float(da), float(de), float(w)))
    else:
        for t, m in zip(references or [], measured or []):
            ta, te, _da, _de, _w = _match_fields(t)
            da, de, w = _measure_fields(m)
            if None in (ta, te, da, de):
                continue
            pairs.append((float(ta), float(te), float(da), float(de), float(w)))

    if not pairs:
        return {"ok": False, "yaw_deg": None, "pitch_deg": None,
                "roll_deg": None, "n": 0,
                "error": "没有可用的参考对；每条需同时含真实与设备 az/el"}

    if len(pairs) == 1:
        ta, te, da, de, _w = pairs[0]
        return {
            "ok": True,
            "yaw_deg": round(_norm180(ta - da) % 360.0, 3),
            "pitch_deg": round(_norm180(te - de), 3),
            "roll_deg": None,
            "rms_error_deg": None,
            "n": 1,
            "method": "single-reference",
            "note": "单参考只能定 yaw/pitch；roll 需要至少两颗不共线的参考",
        }

    try:
        import numpy as np
    except Exception as e:  # noqa: BLE001 - numpy 缺失时退回圆均值
        # 结论里已写明「numpy 不可用，仅求航向」并带原因，日志补同一份
        logger.debug("gnss_orientation numpy 不可用，退回仅航向估计: %s", e)
        est = estimate_heading_from_matches([
            {"true_az_deg": ta, "device_az_deg": da,
             "true_el_deg": te, "weight": w}
            for ta, te, da, de, w in pairs])
        return {
            "ok": bool(est.get("ok")),
            "yaw_deg": est.get("yaw_deg"), "pitch_deg": None, "roll_deg": None,
            "rms_error_deg": None, "n": len(pairs),
            "method": "heading-only-fallback",
            "note": f"numpy 不可用，仅求航向: {e}",
        }

    A = np.array([_vec_from_azalt(da, de) for _ta, _te, da, de, _w in pairs],
                 dtype=float)  # 设备系
    B = np.array([_vec_from_azalt(ta, te) for ta, te, _da, _de, _w in pairs],
                 dtype=float)  # 真实/地理系
    w = np.array([p[4] for p in pairs], dtype=float)
    w = w / w.sum()
    H = (A * w[:, None]).T @ B
    U, _S, Vt = np.linalg.svd(H)
    V = Vt.T
    d = 1.0 if np.linalg.det(V @ U.T) >= 0 else -1.0
    D = np.diag([1.0, 1.0, d])
    R = V @ D @ U.T
    yaw, pitch, roll = _rotation_to_euler(R)
    pred = (R @ A.T).T
    cos_err = np.clip(np.sum(pred * B, axis=1), -1.0, 1.0)
    rms = float(np.degrees(np.sqrt(np.mean(np.arccos(cos_err) ** 2))))
    return {
        "ok": True,
        "yaw_deg": round(yaw % 360.0, 3),
        "pitch_deg": round(pitch, 3),
        "roll_deg": round(roll, 3),
        "rms_error_deg": round(rms, 4),
        "n": len(pairs),
        "method": "kabsch-svd",
        "note": ("R = Rz(yaw) Ry(pitch) Rx(roll)，把设备系向量旋到地理系；"
                 "参考点越分散（不要都在天顶附近），roll 越可靠。"),
    }


def orientation_from_gnss_view(sky_view: Dict[str, Any],
                               measured: Sequence[Dict[str, Any]]
                               ) -> Dict[str, Any]:
    """完整推导链：GNSS 天空视图 + 设备测量 -> 设备姿态。

    ``sky_view`` 是 :func:`gnss_sky_view` 的输出（卫星 id/星座/真实 az/el）。
    ``measured`` 每项只需给出 ``id``（或 ``name``）与设备测得的 az/el::

        orientation_from_gnss_view(view, [
            {"id": 5, "constellation": "北斗", "az_deg": 100, "alt_deg": 35},
            {"id": 12, "constellation": "GPS", "az_deg": 210, "alt_deg": 22},
        ])

    真实 az/el 从 GSV（或外部星历）来，设备 az/el 从相机/AR/云台编码器来；
    按 ``(constellation, id)`` 配对后走 :func:`orientation_from_reference`。
    配不上的测量值计入 ``unmatched``，不硬凑。
    """
    sats = list((sky_view or {}).get("satellites") or [])
    pairs: List[Dict[str, Any]] = []
    unmatched: List[Any] = []
    for m in measured or []:
        cid = m.get("id", m.get("name"))
        con = m.get("constellation")
        cand = None
        for s in sats:
            if cid is None or str(s.get("id")) != str(cid):
                continue
            if con and s.get("constellation") and str(s.get("constellation")) != str(con):
                continue
            cand = s
            break
        if cand is None:
            unmatched.append(cid)
            continue
        da, de, w = _measure_fields(m)
        if da is None or de is None:
            unmatched.append(cid)
            continue
        rec = dict(m)
        rec.update({
            "true_az_deg": cand.get("az_deg"),
            "true_el_deg": cand.get("alt_deg"),
            "device_az_deg": da,
            "device_el_deg": de,
            "weight": w,
            "constellation": cand.get("constellation", con),
        })
        pairs.append(rec)
    res = orientation_from_reference(pairs)
    res["matched"] = len(pairs)
    res["unmatched"] = unmatched
    base = str(res.get("note", "")).rstrip("。；; ")
    tail = ("真实方位来自 GNSS 天空视图（接收机/星历），设备方位来自设备自身"
            "测量；两者必须按同一颗卫星配对。")
    res["note"] = (base + "；" if base else "") + tail
    return res
