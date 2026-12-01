# SPDX-License-Identifier: MIT
"""「我的星」确定性查询与 ``first_magnitude_v1`` 名单制品。

口径（与 ``design/tool-spec-star-card.md`` §2/§3 逐条对应）:
  - 名单不是运行时现算：只读 ``data/first_magnitude_v1.json``，加载时跑
    A1–A8 断言；任一失败返回 ``list_assertion_failed`` / ``list_conflict``。
  - ``resolve_my_star`` 只读名单 + 星表 + 站址 + 时刻（+ 可选姿态），
    平局按 ``alt_desc -> vmag_asc -> hyg_id_asc`` 全序决出，禁止随机、
    禁止用 user_id/card_id 哈希「分配」。
  - 所有高度为几何高度，不含大气折射（``geometric_no_refraction``）。

本模块不访问网络，不写文件（制品由构建函数生成后被仓储化）。
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..atmosphere import sun_altitude_deg
from ..celestial_geometry import (
    GroundStation,
    j2000_to_altaz_many,
    vec_from_azalt,
)

__all__ = [
    "LIST_ID",
    "LIST_SCHEMA",
    "TIE_BREAK",
    "KNOWN_METHODS",
    "FIRST_MAGNITUDE_ARTIFACT_PATH",
    "build_first_magnitude_v1",
    "validate_first_magnitude_list",
    "sky_first_magnitude",
    "resolve_my_star",
    "sky_star_card_resolve",
    "validate_my_star_copy",
    "make_card_id",
    "utc_to_jd",
]

LIST_ID = "first_magnitude_v1"
LIST_SCHEMA = "mbdsdr.first-magnitude-list/1"
LIST_CATALOG = "HYG v4.1"
LIST_EPOCH = "J2000"
THRESHOLD_VMAG = 1.5
THRESHOLD_OP = "<"
DEDUPE_DEG = 0.2
EXPECTED_COUNT = 21
TIE_BREAK = ["alt_desc", "vmag_asc", "hyg_id_asc"]
KNOWN_METHODS = ("zenith_nearest_v1", "view_ray_nearest_v1")
METHOD_ZENITH = "zenith_nearest_v1"
METHOD_VIEW_RAY = "view_ray_nearest_v1"

#: 规格 §2.6 的 21 颗逐项 hyg_id 顺序（vmag 升序）。
EXPECTED_STAR_IDS = [
    32263, 30365, 69451, 71456, 90979, 24549, 24378, 37173, 7574,
    27919, 68483, 97338, 60530, 21368, 65269, 80519, 37718, 113008,
    62239, 101767, 49528,
]

#: 策展别名对（权威覆盖；位置启发式之外的显式声明）。
CURATED_ALIAS_PAIRS = (
    ("Rigil Kentaurus", "Rigil Kent"),
    ("Rigil Kentaurus", "Toliman"),
)

#: A8：同一 list_id 在 HYG v4.1 下内容不可变。由制品生成后写入。
FIRST_MAGNITUDE_V1_CONTENT_SHA256 = (
    "f22c40538403867e5b6d0ab2522305d8b973c9596c254d47e418ba164b37b501"
)

_DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
FIRST_MAGNITUDE_ARTIFACT_PATH = os.path.join(
    _DATA_DIR, "first_magnitude_v1.json")

_JD_MIN = 2451544.5       # 2000-01-01T00:00:00Z
_JD_MAX = 2488069.5       # 2100-01-01T00:00:00Z
_PROVENANCE = {
    "catalog": LIST_CATALOG,
    "license": "CC BY-SA 4.0",
    "attribution": "David Nash / Astronomy Nexus",
}

_CULTURE_ALIASES = {
    "Rigil Kentaurus": "Rigil Kent",
    "Rigil Kent": "Rigil Kent",
    "Toliman": "Rigil Kent",
}

_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:\d{2})$")


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def utc_to_jd(value: _dt.datetime) -> float:
    """UTC datetime -> Julian Date（Unix 纪元偏移，UTC≈UT1）。"""
    if value.tzinfo is None:
        raise ValueError("datetime 必须带时区")
    return value.timestamp() / 86400.0 + 2440587.5


def _normalize_utc(value: _dt.datetime) -> str:
    """同一时刻的规范字符串（Z 结尾；有微秒才保留微秒）。"""
    text = value.astimezone(_dt.timezone.utc).isoformat()
    return text[:-6] + "Z" if text.endswith("+00:00") else text


def _parse_utc(text: Any) -> Tuple[_dt.datetime, float]:
    """严格 ISO-8601（必须带 T 与 Z/偏移）-> (UTC datetime, JD)。"""
    if not isinstance(text, str) or not _ISO_RE.match(text.strip()):
        raise ValueError("at_utc 必须是带时区的 ISO 8601 字符串")
    raw = text.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("at_utc 无法解析") from exc
    if dt.tzinfo is None:
        raise ValueError("at_utc 必须带时区")
    dt = dt.astimezone(_dt.timezone.utc)
    jd = utc_to_jd(dt)
    if not (_JD_MIN <= jd <= _JD_MAX):
        raise ValueError("at_utc 超出 JD 2000-01-01..2100-01-01")
    return dt, jd


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    if not math.isfinite(v):
        return None
    return v


def _angular_sep_deg(ra1: float, dec1: float,
                     ra2: float, dec2: float) -> float:
    """球面角距（度），Haversine 形式。"""
    r1, d1, r2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    dra = r2 - r1
    ddec = d2 - d1
    a = (math.sin(ddec / 2.0) ** 2
         + math.cos(d1) * math.cos(d2) * math.sin(dra / 2.0) ** 2)
    return math.degrees(2.0 * math.asin(min(1.0, math.sqrt(a))))


def _error(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    out = {"ok": False, "error": code, "message": message}
    out.update(extra)
    return out


# ---------------------------------------------------------------------------
# 名称 join（A5）
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _load_name_tables() -> Dict[str, Any]:
    """读星官中文名与 star_culture 文化名；缺文件时返回空表（A5 会失败）。"""
    by_hyg: Dict[int, str] = {}
    culture: Dict[str, str] = {}
    xing_path = os.path.join(_DATA_DIR, "xingguan_star_names_zh.json")
    culture_path = os.path.join(_DATA_DIR, "star_culture.json")
    try:
        with open(xing_path, "r", encoding="utf-8") as fh:
            xing = json.load(fh)
        for entry in (xing.get("stars") or {}).values():
            hyg_id = entry.get("hyg_id")
            name = entry.get("zh_name")
            if hyg_id is not None and name:
                by_hyg[int(hyg_id)] = str(name)
    except (OSError, ValueError, TypeError):
        by_hyg = {}
    try:
        with open(culture_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        for key, value in raw.items():
            if key.startswith("_") or not isinstance(value, dict):
                continue
            name = value.get("zh")
            if name:
                culture[str(key)] = str(name)
    except (OSError, ValueError, TypeError):
        culture = {}
    return {"by_hyg": by_hyg, "culture": culture}


def _zh_name(proper: str, hyg_id: int,
             name_tables: Optional[Dict[str, Any]] = None) -> str:
    tables = name_tables if name_tables is not None else _load_name_tables()
    by_hyg = tables.get("by_hyg", {})
    culture = tables.get("culture", {})
    name = by_hyg.get(int(hyg_id))
    if name:
        return name
    if proper:
        key = _CULTURE_ALIASES.get(proper, proper)
        name = culture.get(key) or culture.get(proper)
        if name:
            return name
    return ""


# ---------------------------------------------------------------------------
# 名单构建（§2）
# ---------------------------------------------------------------------------
def _catalog_arrays(catalog: Any) -> Dict[str, np.ndarray]:
    return {
        "hyg_id": np.asarray(catalog.hyg_id),
        "ra_deg": np.asarray(catalog.ra_deg, dtype=float),
        "dec_deg": np.asarray(catalog.dec_deg, dtype=float),
        "vmag": np.asarray(catalog.vmag, dtype=float),
        "proper": np.asarray(catalog.name),
        "con": np.asarray(catalog.con),
        "dist_pc": np.asarray(catalog.dist_pc, dtype=float),
    }


def _same_system(rows: Sequence[Dict[str, Any]], i: int, j: int) -> bool:
    a, b = rows[i], rows[j]
    if _angular_sep_deg(a["ra_deg"], a["dec_deg"],
                        b["ra_deg"], b["dec_deg"]) <= DEDUPE_DEG:
        return True
    names = {str(a["proper"]).strip(), str(b["proper"]).strip()}
    for left, right in CURATED_ALIAS_PAIRS:
        if left in names and right in names:
            return True
    return False


def build_first_magnitude_v1(
    catalog: Any = None,
    *,
    generated_utc: str = "2026-12-01T00:00:00Z",
    name_tables: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """从星表构建 ``first_magnitude_v1`` 制品（不做运行时缓存）。

    口径：``vmag < 1.5``，同一恒星系统（0.2° 内或策展别名对）取最亮成员，
    结果必须恰为 21 颗，否则抛 ``ValueError``（构建失败，不允许少一颗发版）。
    """
    if catalog is None:
        from .star_catalog import get_catalog
        catalog = get_catalog()
    arr = _catalog_arrays(catalog)
    cand = np.nonzero(arr["vmag"] < THRESHOLD_VMAG)[0]
    rows = [
        {
            "hyg_id": int(arr["hyg_id"][i]),
            "ra_deg": float(arr["ra_deg"][i]),
            "dec_deg": float(arr["dec_deg"][i]),
            "vmag": float(arr["vmag"][i]),
            "proper": str(arr["proper"][i]),
            "con": str(arr["con"][i]),
            "dist_pc": float(arr["dist_pc"][i]),
        }
        for i in cand
    ]
    # 并查集：位置 0.2° 内或策展别名对 = 同一系统。
    parent = list(range(len(rows)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if _same_system(rows, i, j):
                union(i, j)

    groups: Dict[int, List[int]] = {}
    for i in range(len(rows)):
        groups.setdefault(find(i), []).append(i)
    representatives = [
        min(members, key=lambda k: (rows[k]["vmag"], rows[k]["hyg_id"]))
        for members in groups.values()
    ]
    representatives.sort(key=lambda k: (rows[k]["vmag"], rows[k]["hyg_id"]))

    payload = {
        "schema": LIST_SCHEMA,
        "list_id": LIST_ID,
        "catalog": LIST_CATALOG,
        "catalog_sha256": str(catalog.meta.get("data_sha256", "")),
        "epoch": LIST_EPOCH,
        "threshold_vmag": THRESHOLD_VMAG,
        "threshold_op": THRESHOLD_OP,
        "dedupe_deg": DEDUPE_DEG,
        "count": len(representatives),
        "star_ids": [rows[k]["hyg_id"] for k in representatives],
        "generated_utc": generated_utc,
    }
    assertions = validate_first_magnitude_list(
        payload, catalog, name_tables=name_tables, enforce_pinned=False)
    failed = [a for a in assertions if not a["ok"]]
    if failed:
        raise ValueError("first_magnitude_v1 构建断言失败: "
                         + ", ".join(a["id"] for a in failed))
    return payload


def _canonical_content(payload: Dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "generated_utc"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def content_sha256(payload: Dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_content(payload).encode("utf-8")).hexdigest()


def _stars_by_id(catalog: Any) -> Dict[int, Dict[str, Any]]:
    arr = _catalog_arrays(catalog)
    return {
        int(arr["hyg_id"][i]): {
            "hyg_id": int(arr["hyg_id"][i]),
            "ra_deg": float(arr["ra_deg"][i]),
            "dec_deg": float(arr["dec_deg"][i]),
            "vmag": float(arr["vmag"][i]),
            "proper": str(arr["proper"][i]),
            "con": str(arr["con"][i]),
            "dist_pc": float(arr["dist_pc"][i]),
        }
        for i in range(len(arr["hyg_id"]))
    }


def validate_first_magnitude_list(
    payload: Any,
    catalog: Any = None,
    *,
    name_tables: Optional[Dict[str, Any]] = None,
    enforce_pinned: bool = True,
) -> List[Dict[str, Any]]:
    """跑 A1–A8；返回 ``[{"id","ok","detail"}, ...]``（不抛异常）。"""
    if catalog is None:
        from .star_catalog import get_catalog
        catalog = get_catalog()
    out: List[Dict[str, Any]] = []

    def record(code: str, ok: bool, detail: str = "") -> None:
        out.append({"id": code, "ok": bool(ok), "detail": detail})

    if not isinstance(payload, dict):
        for code in ("A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"):
            record(code, False, "payload 不是 JSON 对象")
        return out

    ids = payload.get("star_ids")
    ids = list(ids) if isinstance(ids, (list, tuple)) else []
    counts = payload.get("count")
    record("A1", counts == EXPECTED_COUNT and len(ids) == EXPECTED_COUNT,
           f"count={counts}, len(star_ids)={len(ids)}")

    by_id = _stars_by_id(catalog)
    missing = [i for i in ids if int(i) not in by_id]
    record("A2", not missing,
           "" if not missing else f"星表缺 hyg_id={missing}")

    rows = [by_id[int(i)] for i in ids if int(i) in by_id]
    dark = [r["hyg_id"] for r in rows if not (r["vmag"] < THRESHOLD_VMAG)]
    record("A3", not dark,
           "" if not dark else f"vmag >= {THRESHOLD_VMAG}: {dark}")

    close: List[str] = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            sep = _angular_sep_deg(rows[i]["ra_deg"], rows[i]["dec_deg"],
                                   rows[j]["ra_deg"], rows[j]["dec_deg"])
            if sep <= DEDUPE_DEG:
                close.append(f"{rows[i]['hyg_id']}/{rows[j]['hyg_id']}={sep:.4f}°")
    record("A4", not close,
           "" if not close else "角距 <= 0.2°: " + ", ".join(close))

    tables = name_tables if name_tables is not None else _load_name_tables()
    unnamed = []
    for r in rows:
        proper = r["proper"].strip()
        alias = _CULTURE_ALIASES.get(proper, "")
        if not proper and not alias:
            unnamed.append(r["hyg_id"])
        elif not _zh_name(proper, r["hyg_id"], tables):
            unnamed.append(r["hyg_id"])
    record("A5", not unnamed,
           "" if not unnamed else f"缺西名/别名或中文名: {unnamed}")

    same_system = []
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if _same_system(rows, i, j):
                same_system.append(f"{rows[i]['hyg_id']}/{rows[j]['hyg_id']}")
    record("A6", not same_system,
           "" if not same_system else "同一系统未合并: " + ", ".join(same_system))

    expected_sha = str(catalog.meta.get("data_sha256", ""))
    record("A7", str(payload.get("catalog_sha256", "")) == expected_sha,
           f"payload={payload.get('catalog_sha256')} catalog={expected_sha}")

    if enforce_pinned:
        actual = content_sha256(payload)
        record("A8", actual == FIRST_MAGNITUDE_V1_CONTENT_SHA256,
               f"content_sha256={actual}")
    else:
        record("A8", str(payload.get("list_id", "")) == LIST_ID,
               "构建期仅校验 list_id 固定")
    return out


def _load_artifact(path: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    target = path or FIRST_MAGNITUDE_ARTIFACT_PATH
    try:
        with open(target, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        return None, "名单制品不存在"
    except (OSError, ValueError) as exc:
        return None, f"名单制品无法解析: {exc}"
    if not isinstance(payload, dict):
        return None, "名单制品不是 JSON 对象"
    return payload, ""


def sky_first_magnitude(
    path: Optional[str] = None,
    *,
    catalog: Any = None,
    payload: Optional[Dict[str, Any]] = None,
    enforce_pinned: bool = True,
    name_tables: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """只读制品 + 断言；失败时不现算，返回 ``list_assertion_failed``/``list_conflict``。"""
    if payload is None:
        payload, err = _load_artifact(path)
        if payload is None:
            return _error("list_unavailable", err or "名单不可用")
    if catalog is None:
        try:
            from .star_catalog import get_catalog
            catalog = get_catalog()
        except Exception as exc:  # 星表不可用 -> 名单不可用，不退回现算
            return _error("list_unavailable", f"星表不可用: {exc}")

    assertions = validate_first_magnitude_list(
        payload, catalog, name_tables=name_tables,
        enforce_pinned=enforce_pinned)
    failed = [a for a in assertions if not a["ok"]]
    a8_failed = [a for a in failed if a["id"] == "A8"]
    if a8_failed:
        return _error(
            "list_conflict",
            "同名 list_id 内容与已登记制品不一致（A8）",
            failed_assertions=failed,
            assertions=assertions,
        )
    if failed:
        return _error(
            "list_assertion_failed",
            "名单断言失败: " + ", ".join(a["id"] for a in failed),
            failed_assertions=failed,
            assertions=assertions,
        )
    return {
        "ok": True,
        "list_id": LIST_ID,
        "count": int(payload["count"]),
        "threshold_vmag": float(payload["threshold_vmag"]),
        "threshold_op": str(payload["threshold_op"]),
        "dedupe_deg": float(payload["dedupe_deg"]),
        "catalog": str(payload.get("catalog", LIST_CATALOG)),
        "catalog_sha256": str(payload["catalog_sha256"]),
        "epoch": str(payload.get("epoch", LIST_EPOCH)),
        "class_note": "historical_label",
        "vmag_source": "catalog",
        "catalog_limit_vmag": 9.0,
        "altitude_model": "geometric_no_refraction",
        "star_ids": list(payload["star_ids"]),
        "assertions": assertions,
    }


# ---------------------------------------------------------------------------
# 时刻 / 站址 / 姿态
# ---------------------------------------------------------------------------
_ALLOWED_INPUT_KEYS = {
    "list_id", "lat_deg", "lon_deg", "elev_m", "site_source", "accuracy_m",
    "at_utc", "method", "min_alt_deg", "fallback_alt_deg", "pose",
}
_ALLOWED_POSE_KEYS = {"az_deg", "alt_deg", "accuracy_deg", "at_utc"}
_SITE_SOURCES = ("gnss", "station", "manual", "default")


def _validate_site(payload: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """返回 (site, error)。站址缺失且无默认 -> no_site。"""
    source = payload.get("site_source")
    if source is None:
        return None, _error("invalid_argument", "site_source 必填")
    if source not in _SITE_SOURCES:
        return None, _error("invalid_argument",
                            f"site_source 必须是 {list(_SITE_SOURCES)} 之一")
    has_lat = "lat_deg" in payload and payload.get("lat_deg") is not None
    has_lon = "lon_deg" in payload and payload.get("lon_deg") is not None
    if not has_lat and not has_lon:
        return None, _error("no_site", "站址缺失且没有默认站址")
    if has_lat != has_lon:
        return None, _error("invalid_argument", "lat_deg/lon_deg 必须成对提供")

    lat = _finite(payload.get("lat_deg"))
    lon = _finite(payload.get("lon_deg"))
    if lat is None or not (-90.0 <= lat <= 90.0):
        return None, _error("invalid_argument", "lat_deg 必须在 -90..90")
    if lon is None or not (-180.0 <= lon <= 180.0):
        return None, _error("invalid_argument", "lon_deg 必须在 -180..180")

    elev_raw = payload.get("elev_m", 0)
    elev = _finite(elev_raw)
    if elev is None or not (-500.0 <= elev <= 9000.0):
        return None, _error("invalid_argument", "elev_m 必须在 -500..9000")

    acc_raw = payload.get("accuracy_m")
    if source == "gnss" and acc_raw is None:
        return None, _error("invalid_argument", "site_source=gnss 时 accuracy_m 必填")
    accuracy = None
    if acc_raw is not None:
        accuracy = _finite(acc_raw)
        if accuracy is None or accuracy < 0:
            return None, _error("invalid_argument", "accuracy_m 必须 >= 0")

    return {
        "lat_deg": lat,
        "lon_deg": lon,
        "elev_m": elev,
        "site_source": source,
        "accuracy_m": accuracy,
    }, None


def _validate_pose(payload: Dict[str, Any],
                   at_dt: _dt.datetime) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    pose = payload.get("pose")
    if not isinstance(pose, dict):
        return None, _error("pose_unavailable", "方法 B 需要 pose")
    unknown = set(pose) - _ALLOWED_POSE_KEYS
    if unknown:
        return None, _error("pose_unavailable",
                            f"pose 含未知字段: {sorted(unknown)}")
    az = _finite(pose.get("az_deg"))
    alt = _finite(pose.get("alt_deg"))
    acc = _finite(pose.get("accuracy_deg"))
    if az is None or alt is None or acc is None:
        return None, _error("pose_unavailable", "pose 缺 az_deg/alt_deg/accuracy_deg")
    if acc > 5.0:
        return None, _error("pose_unavailable",
                            "pose.accuracy_deg > 5，请退回方法 A")
    try:
        pose_dt, _ = _parse_utc(pose.get("at_utc"))
    except ValueError as exc:
        return None, _error("pose_unavailable", f"pose.at_utc 不可用: {exc}")
    if abs((pose_dt - at_dt).total_seconds()) > 2.0:
        return None, _error("stale_pose", "pose.at_utc 与 at_utc 相差 > 2s")
    return {
        "az_deg": az,
        "alt_deg": alt,
        "accuracy_deg": acc,
        "at_utc": _normalize_utc(pose_dt),
    }, None


# ---------------------------------------------------------------------------
# 星表 -> 地平
# ---------------------------------------------------------------------------
def _altaz_rows(catalog: Any, star_ids: Sequence[int], site: Dict[str, Any],
                jd: float) -> List[Dict[str, Any]]:
    arr = _catalog_arrays(catalog)
    wanted = {int(i) for i in star_ids}
    idx = [i for i in range(len(arr["hyg_id"])) if int(arr["hyg_id"][i]) in wanted]
    if not idx:
        return []
    ra = arr["ra_deg"][idx]
    dec = arr["dec_deg"][idx]
    ra_r = np.radians(ra)
    dec_r = np.radians(dec)
    cd = np.cos(dec_r)
    vectors = np.column_stack((cd * np.sin(ra_r),
                               np.sin(dec_r),
                               -cd * np.cos(ra_r)))
    station = GroundStation(site["lon_deg"], site["lat_deg"], site["elev_m"])
    altaz = j2000_to_altaz_many(vectors, station, jd, jd)
    alt = np.degrees(np.arcsin(np.clip(-altaz[:, 2], -1.0, 1.0)))
    az = np.degrees(np.arctan2(altaz[:, 1], altaz[:, 0])) % 360.0
    rows = []
    for k, arr_idx in enumerate(idx):
        rows.append({
            "hyg_id": int(arr["hyg_id"][arr_idx]),
            "proper": str(arr["proper"][arr_idx]),
            "constellation": str(arr["con"][arr_idx]),
            "vmag": float(arr["vmag"][arr_idx]),
            "dist_pc": float(arr["dist_pc"][arr_idx]),
            "ra_deg": float(ra[k]),
            "dec_deg": float(dec[k]),
            "alt_deg": float(alt[k]),
            "az_deg": float(az[k]),
        })
    return rows


def _visibility(sun_alt: float) -> str:
    if sun_alt < -18.0:
        return "night"
    if sun_alt <= -6.0:
        return "twilight"
    return "day"


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


#: 数值上「同一高度」的判定尺度（度）。浮点三角运算会把真正共线的两颗星
#: 算成差 1e-15；不夹平会退化成「谁先算谁赢」的伪随机。夹平后仍由
#: vmag -> hyg_id 决出，保持全序。
_TIE_EPS_DEG = 1e-9


def _sort_key_zenith(row: Dict[str, Any]) -> Tuple[float, float, int]:
    # 全序：高度降序 -> 星等升序 -> hyg_id 升序。任何在此之外的重排都是缺陷。
    return (-round(row["alt_deg"], 9), row["vmag"], row["hyg_id"])


def _sort_key_view_ray(row: Dict[str, Any]) -> Tuple[float, float, int]:
    return (round(row["offset_deg"], 9), row["vmag"], row["hyg_id"])


def _inputs_sha256(payload: Dict[str, Any]) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 我的星查询（§3）
# ---------------------------------------------------------------------------
def resolve_my_star(
    payload: Any,
    *,
    catalog: Any = None,
    list_payload: Optional[Dict[str, Any]] = None,
    list_path: Optional[str] = None,
    list_enforce_pinned: bool = True,
    list_name_tables: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """确定性解出「此刻、此地、天顶最近的一等星」。

    同输入必同输出（``hyg_id`` 与 ``inputs_sha256`` 都不变）。错误码见
    规格 §3.6；本函数不访问网络、不读写文件（除读名单制品）。
    """
    if not isinstance(payload, dict):
        return _error("invalid_argument", "输入必须是 JSON 对象")
    unknown = set(payload) - _ALLOWED_INPUT_KEYS
    if unknown:
        return _error("invalid_argument",
                      f"不接受调用方提供这些字段: {sorted(unknown)}")

    list_id = payload.get("list_id")
    if not isinstance(list_id, str):
        return _error("unknown_list", "list_id 必须是字符串")
    if list_id != LIST_ID:
        return _error("unknown_list", f"未知 list_id: {list_id}")

    method = payload.get("method", METHOD_ZENITH)
    if method not in KNOWN_METHODS:
        return _error("unknown_method", f"未知 method: {method}")

    try:
        at_dt, jd = _parse_utc(payload.get("at_utc"))
    except ValueError as exc:
        return _error("invalid_time", str(exc))

    site, err = _validate_site(payload)
    if err:
        return err

    min_alt = _finite(payload.get("min_alt_deg", 15.0))
    if min_alt is None or not (0.0 <= min_alt <= 60.0):
        return _error("invalid_argument", "min_alt_deg 必须在 0..60")
    fallback = _finite(payload.get("fallback_alt_deg", 5.0))
    if fallback is None or not (0.0 <= fallback <= 60.0):
        return _error("invalid_argument", "fallback_alt_deg 必须在 0..60")
    if not (fallback < min_alt):
        return _error("invalid_argument", "fallback_alt_deg 必须 < min_alt_deg")

    pose = None
    if method == METHOD_VIEW_RAY:
        pose, err = _validate_pose(payload, at_dt)
        if err:
            return err

    if catalog is None:
        try:
            from .star_catalog import get_catalog
            catalog = get_catalog()
        except Exception as exc:
            return _error("list_unavailable", f"星表不可用: {exc}", method=method)

    listing = sky_first_magnitude(
        path=list_path, catalog=catalog, payload=list_payload,
        enforce_pinned=list_enforce_pinned, name_tables=list_name_tables)
    if not listing.get("ok"):
        # 名单不可用时绝不退回「运行时现算 21 颗」；A1–A7 失败统一报
        # list_unavailable，A8 同名不同内容才报 list_conflict。
        code = ("list_conflict" if listing.get("error") == "list_conflict"
                else "list_unavailable")
        return _error(
            code,
            listing.get("message", "名单不可用"),
            method=method,
            failed_assertions=listing.get("failed_assertions", []),
        )

    rows = _altaz_rows(catalog, listing["star_ids"], site, jd)
    if not rows:
        return _error("list_unavailable", "名单中的星在星表中取不到", method=method)

    gate = min_alt
    candidates = [r for r in rows if r["alt_deg"] >= min_alt]
    if not candidates:
        gate = fallback
        candidates = [r for r in rows if r["alt_deg"] >= fallback]
    if not candidates:
        return _error("no_candidate",
                      "两级高度门内均无候选；不硬选地平线下的星",
                      method=method, min_alt_deg=min_alt,
                      fallback_alt_deg=fallback)

    if method == METHOD_ZENITH:
        candidates.sort(key=_sort_key_zenith)
        best = candidates[0]
        second = candidates[1] if len(candidates) > 1 else None
        margin = (best["alt_deg"] - second["alt_deg"]) if second else None
        snapshot = {
            "az_deg": _round(best["az_deg"], 1),
            "alt_deg": _round(best["alt_deg"], 1),
            "sun_alt_deg": _round(sun_altitude_deg(
                jd, site["lat_deg"], site["lon_deg"]), 1),
            "visibility": _visibility(sun_altitude_deg(
                jd, site["lat_deg"], site["lon_deg"])),
            "margin_deg": _round(margin, 1),
            "boundary_case": bool(margin is not None and margin < 1.0),
            "altitude_model": "geometric_no_refraction",
            "altitude_gate_deg": gate,
        }
    else:
        ray = vec_from_azalt(pose["az_deg"], pose["alt_deg"])
        for row in candidates:
            star_vec = vec_from_azalt(row["az_deg"], row["alt_deg"])
            dot = float(np.clip(np.dot(ray, star_vec), -1.0, 1.0))
            row["offset_deg"] = math.degrees(math.acos(dot))
        candidates.sort(key=_sort_key_view_ray)
        best = candidates[0]
        second = candidates[1] if len(candidates) > 1 else None
        margin = (second["offset_deg"] - best["offset_deg"]) if second else None
        snapshot = {
            "az_deg": _round(best["az_deg"], 1),
            "alt_deg": _round(best["alt_deg"], 1),
            "sun_alt_deg": _round(sun_altitude_deg(
                jd, site["lat_deg"], site["lon_deg"]), 1),
            "visibility": _visibility(sun_altitude_deg(
                jd, site["lat_deg"], site["lon_deg"])),
            "margin_deg": _round(margin, 1),
            "boundary_case": bool(margin is not None and margin < 1.0),
            "altitude_model": "geometric_no_refraction",
            "altitude_gate_deg": gate,
            "offset_deg": _round(best["offset_deg"], 2),
            "pose_used": dict(pose),
        }

    star = {
        "hyg_id": best["hyg_id"],
        "proper": best["proper"],
        "name_zh": _zh_name(best["proper"], best["hyg_id"]),
        "constellation": best["constellation"],
        "vmag": _round(best["vmag"], 2),
        "dist_pc": _round(best["dist_pc"], 2),
        "dist_ly": (None if not math.isfinite(best["dist_pc"])
                    else int(round(best["dist_pc"] * 3.2616))),
    }
    site_out = {
        "lat_deg": site["lat_deg"],
        "lon_deg": site["lon_deg"],
        "elev_m": site["elev_m"],
        "site_source": site["site_source"],
        "accuracy_m": site["accuracy_m"],
        "at_utc": _normalize_utc(at_dt),
    }
    provenance = {
        "catalog": LIST_CATALOG,
        "catalog_sha256": listing["catalog_sha256"],
        "epoch": LIST_EPOCH,
        **_PROVENANCE,
    }
    hash_body = {
        "list_id": LIST_ID,
        "catalog_sha256": listing["catalog_sha256"],
        "method": method,
        "lat_deg": site["lat_deg"],
        "lon_deg": site["lon_deg"],
        "elev_m": site["elev_m"],
        "at_utc": site_out["at_utc"],
        "min_alt_deg": min_alt,
        "fallback_alt_deg": fallback,
    }
    if pose is not None:
        hash_body["pose"] = pose
    return {
        "ok": True,
        "list_id": LIST_ID,
        "method": method,
        "star": star,
        "snapshot": snapshot,
        "site": site_out,
        "provenance": provenance,
        "method_params": {
            "min_alt_deg": min_alt,
            "fallback_alt_deg": fallback,
            "tie_break": list(TIE_BREAK),
        },
        "inputs_sha256": _inputs_sha256(hash_body),
    }


# ---------------------------------------------------------------------------
# 星卡 id 与「我的星」文案约束（§3.8）
# ---------------------------------------------------------------------------
def sky_star_card_resolve(
    payload: Any,
    *,
    catalog: Any = None,
    list_payload: Optional[Dict[str, Any]] = None,
    list_path: Optional[str] = None,
    list_enforce_pinned: bool = True,
    list_name_tables: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """规格 §0.3 的工具名；与 ``resolve_my_star`` 同一实现。"""
    return resolve_my_star(
        payload, catalog=catalog, list_payload=list_payload,
        list_path=list_path, list_enforce_pinned=list_enforce_pinned,
        list_name_tables=list_name_tables)


def make_card_id(at_utc: str, hyg_id: int) -> str:
    dt, _ = _parse_utc(at_utc)
    if dt.second == 0 and dt.microsecond == 0:
        stamp = dt.strftime("%Y%m%dT%H%MZ")
    else:
        stamp = dt.strftime("%Y%m%dT%H%M%SZ")
    return f"sc-{stamp}-{int(hyg_id)}"


_FATE_WORDS = ("命中注定", "守护", "注定", "缘分", "运势", "命运", "前世")
_ATTR_WORDS = ("星等", "方位", "高度", "距离", "光年")
_NUMBER_RE = re.compile(r"[-−+]?\d+(?:\.\d+)?")


def validate_my_star_copy(
    text: Any,
    *,
    visibility: str = "night",
    site_source: str = "manual",
    at_utc: str = "",
    content_class: Any = "computed",
) -> Dict[str, Any]:
    """机检 §3.8 的五条文案约束；返回 ``{ok, violations[]}``。"""
    violations: List[Dict[str, str]] = []
    if not isinstance(text, str):
        return {"ok": False, "violations": [
            {"code": "MS_SINGLE_CLASS", "message": "文案必须是单个字符串"}]}
    if isinstance(content_class, (list, tuple, set)):
        violations.append({"code": "MS_SINGLE_CLASS",
                           "message": "一条 copy_item 只能有一个 content_class"})

    qualifier = ("此刻" in text or "此刻你的位置" in text
                 or (site_source and at_utc
                     and f"在 {site_source} 的 {at_utc}" in text))
    if not qualifier:
        violations.append({"code": "MS_QUALIFIER",
                           "message": "缺限定语：此刻 / 此刻你的位置 / 在 <site_source> 的 <at_utc>"})

    if any(word in text for word in _FATE_WORDS):
        violations.append({"code": "MS_NO_FATE",
                           "message": "不得出现命定/守护/缘分类措辞"})

    if visibility != "night" and not any(
            word in text for word in ("暮光", "日光", "白天", "不可见")):
        violations.append({"code": "MS_VISIBILITY",
                           "message": f"visibility={visibility} 时必须给可见性说明"})

    if any(word in text for word in _ATTR_WORDS) or _NUMBER_RE.search(text):
        violations.append({"code": "MS_NO_STAR_ATTR",
                           "message": "星等/方位/距离等事实只能来自 field_item"})

    return {"ok": not violations, "violations": violations}
