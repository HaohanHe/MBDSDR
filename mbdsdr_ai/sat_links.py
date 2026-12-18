# SPDX-License-Identifier: MIT
"""知名卫星下行链路目录（sat_links v1）——「点星即听」的数据底座。

本项目把卫星当作当代星官来读：星空页签里点一颗星，要知道两件事——
它现在在哪（sat_passes 轨道）、该把收音机拧到哪（本表）。本表只收
**公开常识级下行频点**（收听侧），价值与纪律：

  * 数据全在 ``data/sat_links.json``，源码零频点字面量（与 sat_profile
    同一套「算法进工具、皮进配置」红线，grep 级钉扎在测试里）；
  * 每条带 source 可追溯，每条带一句话 culture 星性注记；
  * 只含 downlink：任何上行（发射）一律走 tc_uplink 的外部确认 token
    门，本表永不收录上行频点；
  * 反向查询 identify() 回答「频谱上这条竖线是谁」——这是把瀑布图和
    星空图缝起来的那根针。

诚实纪律：未知星名如实报错并给出可用名单；频率命中失败如实返回空
列表并说明容差，不猜最近的。
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
from typing import Any, Dict, List, Optional

from . import sat_links_fetch, sat_profile
from .net_policy import network_allowed

logger = logging.getLogger(__name__)

_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

__all__ = [
    "list_link_sats", "load_sat_link", "load_sat_archive", "identify_by_freq",
    "find_tuning_for", "find_tuning_options", "carrier_offset_hz",
    "register_tool_registry",
    "machine_targets", "machine_status", "machine_status_text",
    "machine_entry_text", "machine_only_links", "refresh_machine_links",
    "start_machine_refresh", "ensure_machine_refresh",
]


def _load_table() -> Dict[str, Any]:
    path = os.path.join(_DATA_DIR, "sat_links.json")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _names(table: Dict[str, Any]) -> List[str]:
    return sorted(k for k in table if not k.startswith("_"))


def list_link_sats() -> List[str]:
    """链路目录里的全部星名（不含 _ 开头的元字段）。"""
    return _names(_load_table())


def load_sat_link(name: str) -> Dict[str, Any]:
    """按名取卫星链路条目；未知星名如实报错并列出可用名单。"""
    table = _load_table()
    key = str(name).strip()
    if key not in table or key.startswith("_"):
        raise ValueError(
            f"未知卫星链路: {name}（可用: {', '.join(_names(table))}；"
            "新增请往 mbdsdr_ai/data/sat_links.json 增条目）")
    entry = dict(table[key])
    entry["_link_name"] = key
    # 机器库只做增量（low/high/status/service + _machine 说明），
    # freq_hz/mode/baud/note 永远保留人工值；无缓存时 _machine.state=absent。
    return sat_links_fetch.merge_entry(entry)


def _archive_match(table: Dict[str, Any], name: str) -> str:
    """目录键优先，其次按 norad_name/tle_aliases 归一化精确匹配。"""
    key = str(name).strip()
    names = _names(table)
    if key in table and not key.startswith("_"):
        return key
    needle = _norm_name(key)
    matches = []
    for candidate in names:
        entry = table[candidate]
        labels = [candidate, entry.get("display_name"), entry.get("norad_name")]
        labels.extend(entry.get("tle_aliases") or [])
        if needle and any(_norm_name(label) == needle for label in labels if label):
            matches.append(candidate)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(
            f"卫星档案匹配不唯一: {name}（命中: {', '.join(matches)}；"
            f"请改用目录键；可用: {', '.join(names)}）")
    raise ValueError(
        f"未知卫星档案: {name}（可用: {', '.join(names)}；"
        "新增请往 mbdsdr_ai/data/sat_links.json 增条目）")


def _archive_profiles(entry_key: str, entry: Dict[str, Any],
                      table: Dict[str, Any]) -> List[Dict[str, Any]]:
    """只按明确键/体制/名称匹配 profile；不做模糊猜测。"""
    names = sat_profile._strip_meta(table)
    matched: List[str] = []

    def add(candidate: Any) -> None:
        if candidate in table and not str(candidate).startswith("_") \
                and candidate not in matched:
            matched.append(candidate)

    add(entry_key)
    for link in entry.get("links") or []:
        add(link.get("mode"))
        # 多链路体制（如 QO-100 的 usb/raw）与 profile 键不同名时，用显式
        # profile 字段绑定，避免按 mode 模糊推断。
        add(link.get("profile"))
    labels = [entry_key, entry.get("display_name"), entry.get("norad_name")]
    labels.extend(entry.get("tle_aliases") or [])
    labels.extend(link.get("mode") for link in entry.get("links") or [])
    normalized = {_norm_name(label) for label in labels if label}
    for profile_name in names:
        profile = table[profile_name]
        profile_labels = [profile_name, profile.get("display_name")]
        if any(_norm_name(label) in normalized
               for label in profile_labels if label):
            add(profile_name)
    return [dict(table[profile_name], _profile_name=profile_name)
            for profile_name in matched]


def _common_profile_value(profiles: List[Dict[str, Any]], field: str,
                          missing: Any = None) -> Any:
    """多 profile 仅在同值时合并；缺失或冲突一律保持未知。"""
    if not profiles:
        return copy.deepcopy(missing)
    values = [profile.get(field) for profile in profiles]
    first = values[0]
    if first is None or any(value != first for value in values[1:]):
        return copy.deepcopy(missing)
    return copy.deepcopy(first)


def _archive_tle(norad: Any, needs_tle: Any,
                 labels: List[Any]) -> Dict[str, Any]:
    """只读本地 TLE 缓存/外部快照，报告来源、历元与可用边界，绝不联网。"""
    from . import orbit
    from .builtin_tle_meta import analyze_tle_provenance
    from .sat_tracker import (BUILTIN_TLE_DATE, BUILTIN_TLE_ORIGIN_KIND,
                              BUILTIN_TLE_SOURCE)
    from .tle_fetch import tle_provenance
    from .tle_integrity import accuracy, freshness, verify_identity

    unknown = {
        "status": "unknown", "source_kind": "unknown", "source": "unknown",
        "epoch_utc": "unknown", "age_days": "unknown", "tier": "unknown",
        "tracking_eligible": False, "identity_status": "unknown",
        "network_used": False, "cospar": "unknown",
    }
    if norad is None:
        return unknown
    if needs_tle is False:
        return dict(unknown, status="not_required", source_kind="sat_profiles",
                    source="sat_profiles.needs_tle=false", tier="not_required")

    record = None
    cache_error = ""
    try:
        record = orbit.fetch_tle_record(int(norad), allow_network=False)
    except Exception as exc:  # noqa: BLE001 - 无缓存/坏缓存均如实降级到快照
        cache_error = type(exc).__name__

    source_kind = "cache"
    source = "local TLE cache"
    snapshot_date = ""
    if record is None:
        for name, line1, line2 in __import__(
                "mbdsdr_ai.sat_tracker", fromlist=["_BUILTIN_TLES"]
        )._BUILTIN_TLES:
            try:
                if int(line1[2:7]) != int(norad):
                    continue
            except (TypeError, ValueError):
                continue
            record = {"name": name, "line1": line1, "line2": line2,
                      "fetched_at": None, "source": BUILTIN_TLE_ORIGIN_KIND}
            source_kind = BUILTIN_TLE_ORIGIN_KIND
            source = BUILTIN_TLE_SOURCE
            snapshot_date = BUILTIN_TLE_DATE
            break
    if record is None:
        return dict(unknown, cache_error=cache_error or "no_local_tle")

    line1 = str(record.get("line1") or "")
    line2 = str(record.get("line2") or "")
    object_name = str(record.get("name") or "")
    declared = [str(label) for label in labels if label]
    identities = [verify_identity(label, object_name) for label in declared]
    identity = next((item for item in identities if item["verified"]),
                    identities[0] if identities else verify_identity("", object_name))
    fresh = freshness(line1)
    provenance = tle_provenance(record, upstream="celestrak")
    trust = analyze_tle_provenance(object_name, line1, line2, source=source)
    eligible = bool(identity["verified"] and fresh["tracking_eligible"]
                    and trust["usable_for_tracking"])
    cospar = "unknown"
    if identity["verified"]:
        from .skyengine.satellites import cospar_from_tle
        cospar = cospar_from_tle(line1) or "unknown"
    return {
        "status": fresh["tier"], "tier": fresh["tier"],
        "source_kind": source_kind, "source": source,
        "snapshot_date": snapshot_date or "unknown",
        "cache_source": provenance["provenance"]["cache_source"] or "unknown",
        "epoch_utc": fresh.get("epoch_utc") or "unknown",
        "age_days": (fresh.get("age_days")
                     if fresh.get("age_days") is not None else "unknown"),
        "tracking_eligible": eligible,
        "pass_eligible": bool(fresh["pass_eligible"] and eligible),
        "identity_status": identity["status"],
        "identity_reason": identity["reason"],
        "trust": trust["trust"],
        "accuracy_risk": accuracy(fresh)["risk"],
        "network_used": False,
        "refresh_status": str(record.get("refresh_status") or "not_updated"),
        "refresh_error": str(record.get("refresh_error") or cache_error or "unknown"),
        "cospar": cospar,
    }


def load_sat_archive(name: str) -> Dict[str, Any]:
    """合并逐星只读档案；不联网、不碰硬件、不授予任何发射授权。

    身份来自 sat_links，aliases/COSPAR 仅在 skyengine 索引有该 NORAD 时
    读取；下行保持人工表原样。上行只从明确匹配的 sat_profiles 条目复制，
    并逐条标记 display_only/no_transmit_authorization。未知字段为 None，
    profile 未提供的 honesty/verification 明确记为 not_provided。
    """
    table = _load_table()
    entry_key = _archive_match(table, name)
    raw = table[entry_key]
    profiles = _archive_profiles(entry_key, raw,
                                 sat_profile._load_json("sat_profiles.json"))
    labels = [entry_key, raw.get("display_name"), raw.get("norad_name")]
    labels.extend(raw.get("tle_aliases") or [])
    tle = _archive_tle(raw.get("norad_cat_id"),
                       _common_profile_value(profiles, "needs_tle"), labels)

    norad = raw.get("norad_cat_id")
    meta = None
    if norad is not None:
        from .skyengine.satellites import SATELLITE_INDEX
        meta = SATELLITE_INDEX.get(int(norad))
    identity = {
        "display_name": raw.get("display_name") or "unknown",
        "norad_name": raw.get("norad_name") or "unknown",
        "norad_cat_id": norad if norad is not None else "unknown",
        "aliases": (list(meta.aliases) if meta is not None
                    else (list(raw.get("tle_aliases"))
                          if raw.get("tle_aliases") else "unknown")),
        "cospar": ((meta.cospar_override or "unknown") if meta is not None
                   else tle["cospar"]),
    }

    uplink: Any = "unknown"
    if profiles:
        uplink = []
        for profile in profiles:
            parameters = profile.get("uplink")
            item = (copy.deepcopy(parameters)
                    if isinstance(parameters, dict) else {
                        "freq_hz": "unknown", "freq_range_hz": "unknown",
                        "bandwidth_hz": "unknown",
                    })
            for field in ("freq_hz", "freq_range_hz", "bandwidth_hz"):
                if item.get(field) is None:
                    item[field] = "unknown"
            item.update({
                "profile_name": profile.get("_profile_name"),
                "display_name": profile.get("display_name"),
                "display_only": True,
                "no_transmit_authorization": True,
            })
            uplink.append(item)

    profile_sources: Any = "unknown"
    if profiles:
        profile_sources = [{
            "profile_name": profile.get("_profile_name") or "unknown",
            "source": profile.get("source") or "unknown",
            "source_url": profile.get("source_url") or "unknown",
            "source_retrieved_at": profile.get("source_retrieved_at") or "unknown",
        } for profile in profiles]

    merged_link = load_sat_link(entry_key)
    machine = merged_link.get("_machine") or {}
    honesty = _common_profile_value(profiles, "honesty", "unknown")
    return {
        "identity": identity,
        "downlinks": copy.deepcopy(raw.get("links") or []),
        "uplink": uplink,
        "orbit": {
            field: _common_profile_value(profiles, field, "unknown")
            for field in ("orbit", "geo_longitude_deg", "altitude_km",
                          "pointing", "needs_tle")
        },
        "tle": tle,
        "culture": raw.get("culture") or "unknown",
        "sources": {
            "link": raw.get("source") or "unknown",
            "source_url": raw.get("source_url") or "unknown",
            "profile": profile_sources,
            "tle": tle["source"],
            "machine": sat_links_fetch.DEFAULT_SOURCE_URL,
        },
        "honesty": honesty,
        "verification": {
            "status": "unverified_here",
            "source_verification": _common_profile_value(
                profiles, "verification", "unknown"),
            "boundary": honesty,
            "network_used": False,
            "hardware_used": False,
            "ota_verified_here": False,
        },
        "machine_status": {
            "state": machine.get("state") or "unknown",
            "text": machine_entry_text(merged_link),
            "fetched_at": machine.get("fetched_at"),
            "fetched_at_utc": machine.get("fetched_at_utc") or "unknown",
            "age_s": machine.get("age_s"),
            "stale": machine.get("stale", "unknown"),
            "detail": machine.get("detail") or "unknown",
            "conflicts": machine.get("conflicts") or [],
        },
    }


def identify_by_freq(freq_hz: float, tolerance_hz: float = 3000.0) -> List[Dict[str, Any]]:
    """反向查询：哪个卫星的下行频点落在 freq_hz ± tolerance_hz 内。

    命中返回条目列表（带 _link_name 与命中的 link）；无命中返回空列表
    （诚实空态，调用方自己决定怎么呈现）。tolerance 必须为正，否则报错。

    同一频点可能被多颗星共用（本表实测：137.100 MHz 同属 NOAA-19 APT 与
    METEOR-M N2 LRPT），命中按列表**并列返回**、不强行裁决——**只取第一条
    的调用方会漏掉其余命中**，展示/调谐建议必须遍历整个列表。

    机器库独有、人工表未收录的发射机**不自动注入本函数**（避免把 ISS 的
    50 条机器记录变成频谱反查噪音）；需要时用 :func:`machine_only_links` 取。
    """
    freq = float(freq_hz)
    tol = float(tolerance_hz)
    if not (tol > 0.0):
        raise ValueError(f"容差必须为正: {tolerance_hz}")
    hits: List[Dict[str, Any]] = []
    for name in list_link_sats():
        entry = load_sat_link(name)
        for link in entry.get("links", []):
            if _link_contains(link, freq, tol):
                merged = dict(entry)
                merged["_link_name"] = name
                merged["_matched_link"] = dict(link)
                merged["_matched_source"] = (
                    "satnogs" if link.get("low_hz") is not None else "manual")
                hits.append(merged)
    return hits


def _link_contains(link: Dict[str, Any], freq: float, tol: float) -> bool:
    """人工频段优先，其次机器 low/high，最后人工中心频点 ±tol。"""
    manual_range = link.get("freq_range_hz")
    if isinstance(manual_range, (list, tuple)) and len(manual_range) == 2:
        low, high = float(manual_range[0]), float(manual_range[1])
        if low > high:
            low, high = high, low
        return (low - tol) <= freq <= (high + tol)
    low = link.get("low_hz")
    high = link.get("high_hz")
    if low is not None:
        low = float(low)
        if high is not None:
            return (low - tol) <= freq <= (float(high) + tol)
        return abs(low - freq) <= tol
    return abs(float(link["freq_hz"]) - freq) <= tol


def _norm_name(s: str) -> str:
    """名称归一：大写 + 空白/连字符折叠，对齐各种 TLE 拼法。"""
    return "".join(ch for ch in str(s).upper()
                   if ch not in " -_")


def link_mode_aliases(link: Dict[str, Any]) -> set[str]:
    """Return explicit mode/profile selectors for one downlink.

    ``profile`` is the archive's stable receiver-profile key.  QO-100 also
    accepts the historical ``qo100_*`` spelling used by the agent schema; no
    aliases are inferred from frequencies or display names.
    """
    profile = str(link.get("profile") or "").strip().lower()
    aliases = {str(link.get("mode") or "").strip().lower(), profile}
    if profile.startswith("qo_100_"):
        aliases.add("qo100_" + profile.removeprefix("qo_100_"))
    aliases.discard("")
    return aliases


def find_tuning_options(sat_name: str) -> Optional[Dict[str, Any]]:
    """按 TLE 名返回全部收听链路；不猜、不截断。

    匹配面 = norad_name + tle_aliases，归一化后对齐（"NOAA-19" /
    "NOAA 19"、"METEOR M2" / "METEOR-M 2" 都能命中）。找不到返回 None。
    多链路卫星（ISS 语音/分组、QO-100 NB/WB）必须让调用方显式选择，
    不能悄悄拿第一条当唯一答案。
    """
    needle = _norm_name(sat_name)
    if not needle:
        return None
    for name in list_link_sats():
        entry = load_sat_link(name)
        # 目录键 / 显示名 / NORAD 名 / 别名都要能命中：用户说 "SO-50" 或
        # "SO-50 (SAUDISAT 1C)" 都应落到同一条档案，不能只认其一。
        candidates = [name, entry.get("display_name", ""),
                      entry.get("norad_name", "")]
        candidates.extend(entry.get("tle_aliases", []))
        if any(_norm_name(c) == needle for c in candidates if c):
            links = [l for l in entry.get("links", [])
                     if l.get("direction") == "downlink"]
            if links:
                return {"entry": entry, "downlinks": links}
    return None


def carrier_offset_hz(link: Dict[str, Any]) -> Optional[float]:
    """链路声明过的载波偏移（BFO，Hz）；没声明/非法值返回 None。

    SSB（usb/lsb）上的 SSTV 图像不含载波，必须知道实际 BFO 才能还原基带；
    这个值属于**某条链路**（转发器/多普勒零点），不是全局设置，所以只从
    目录条目里读：``{"mode": "sstv", "demod": "usb", "carrier_offset_hz": -1234.5}``。

    0 是合法值（载波正好在中心），照给；NaN/Inf/布尔/字符串一律 None——
    拒绝比猜一个偏移更安全（猜错会解出一张"看起来很真"的错图）。
    """
    if not isinstance(link, dict):
        return None
    raw = link.get("carrier_offset_hz")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def find_tuning_for(sat_name: str) -> Optional[Dict[str, Any]]:
    """按 TLE 名找收听建议：返回 (条目, 第一条 downlink)。

    兼容旧调用方；需要表达多链路选择时用 :func:`find_tuning_options`。
    """
    found = find_tuning_options(sat_name)
    if not found:
        return None
    return {"entry": found["entry"], "downlink": found["downlinks"][0]}


def tuning_advice(sat_name: str,
                  link_mode: Optional[str] = None) -> Dict[str, Any]:
    """「点星即听」该拧到哪：**多链路必须显式 link_mode**，不取第一条。

    返回字段：
    - ``found``：是否已选定唯一一条下行（true 才有 ``downlink``）；
    - ``ambiguous``：多链路未选定（true）——此时 ``downlink`` 为 None，
      ``downlink_options`` 列出全部候选，让调用方/模型自己选；
    - ``unknown_link_mode``：给了 link_mode 但不在该星档案里；
    - ``downlink_count`` / ``downlink_options``：候选条数与候选本身。

    单链路的星直接给唯一一条（``ambiguous=False``）；查不到星给
    ``found=False`` 且三项全空——如实空态，不猜频率。
    """
    found = find_tuning_options(sat_name)
    if not found:
        return {"found": False, "ambiguous": False, "unknown_link_mode": False,
                "downlink": None, "downlink_count": 0,
                "downlink_options": [], "note": f"链路目录里没有 {sat_name} 的下行频点"}
    links = list(found["downlinks"])
    entry = found["entry"]
    base = {"entry": entry, "downlink_count": len(links),
            "downlink_options": links}
    if link_mode:
        wanted = str(link_mode).strip().lower()
        matches = [link for link in links if wanted in link_mode_aliases(link)]
        if len(matches) == 1:
            return dict(base, found=True, ambiguous=False,
                        unknown_link_mode=False, downlink=matches[0], note="")
        if not matches:
            modes = sorted({str(link.get("mode") or "") for link in links} - {""})
            return dict(base, found=False, ambiguous=False,
                        unknown_link_mode=True, downlink=None,
                        note=(f"该星没有 link_mode={wanted} 的下行；可选："
                              + " / ".join(modes)))
        # 同一 link_mode 命中多条（例如同模式两个频段）：仍然不替人挑。
        return dict(base, found=False, ambiguous=True,
                    unknown_link_mode=False, downlink=None,
                    note=(f"link_mode={wanted} 命中 {len(matches)} 条，"
                          "请再按频点确认"))
    if len(links) == 1:
        return dict(base, found=True, ambiguous=False,
                    unknown_link_mode=False, downlink=links[0], note="")
    modes = sorted({str(link.get("mode") or "") for link in links} - {""})
    return dict(base, found=False, ambiguous=True,
                unknown_link_mode=False, downlink=None,
                note=(f"该星有 {len(links)} 条公开下行（{' / '.join(modes)}），"
                      "必须用 link_mode 明确选一条；不默认取第一条"))


# ------------------------------------------------- 机器数据源（W92，SatNOGS）
def machine_targets() -> List[Dict[str, Any]]:
    """人工目录里声明了 ``norad_cat_id`` 的星（拉库目标，去重保序）。"""
    out: List[Dict[str, Any]] = []
    for name in list_link_sats():
        entry = _load_table().get(name) or {}
        norad = entry.get("norad_cat_id")
        if norad is None:
            continue
        out.append({"norad_cat_id": int(norad), "key": name,
                    "norad_name": entry.get("norad_name")})
    return out


def refresh_machine_links(now: Optional[float] = None,
                          path: Optional[str] = None,
                          opener=None) -> Dict[str, Any]:
    """同步拉库（测试/工具用）；界面请走 :func:`start_machine_refresh`。"""
    return sat_links_fetch.refresh(machine_targets(), path=path,
                                   opener=opener, now=now)


def start_machine_refresh(path: Optional[str] = None) -> None:
    """后台拉库，立即返回；失败只记日志，状态由 :func:`machine_status_text` 读。"""
    sat_links_fetch.start_background_refresh(machine_targets(), path=path)


_AUTO_REFRESH_DONE = False


def ensure_machine_refresh(path: Optional[str] = None) -> bool:
    """首次用到机器库时补一次后台刷新（每进程最多一次）。

    缓存新鲜就直接用；**未显式允许联网**（``MBDSDR_ALLOW_NETWORK``）或
    离线模式下不起线程；已刷新/已尝试过则不再重复。
    返回值只表示本次是否真的起了后台线程，不代表拉取成功。
    """
    global _AUTO_REFRESH_DONE
    if _AUTO_REFRESH_DONE:
        return False
    _AUTO_REFRESH_DONE = True
    if sat_links_fetch.offline() or not network_allowed():
        return False
    state = machine_status(path=path)
    if state.get("state") == "ok" and not state.get("stale"):
        return False
    start_machine_refresh(path=path)
    return True


def machine_status(now: Optional[float] = None,
                   path: Optional[str] = None) -> Dict[str, Any]:
    """机器缓存状态（只读，零网络）：state/age_s/stale/text 等。"""
    return sat_links_fetch.catalog_status(path=path, now=now)


def machine_status_text(now: Optional[float] = None,
                        path: Optional[str] = None) -> str:
    """界面唯一一处状态文案（失败也只在这里说一句，不弹窗）。"""
    return machine_status(now=now, path=path)["text"]


def machine_only_links(name: str) -> List[Dict[str, Any]]:
    """机器库有、人工表未收录的发射机（只读；不写回目录、不进 identify）。"""
    return sat_links_fetch.machine_only_links(load_sat_link(name))


def machine_entry_text(entry: Dict[str, Any]) -> str:
    """单颗星的数据龄文案（信息卡用）；无机器数据时如实说未取到。"""
    machine = entry.get("_machine") or {}
    state = str(machine.get("state") or "absent")
    if state == "ok":
        age = sat_links_fetch.age_text(machine.get("age_s"))
        return f"SatNOGS（{age}前）"
    if state == "empty":
        return "SatNOGS：该星无发射机记录"
    detail = str(machine.get("detail") or "无机器缓存")
    return f"未取到（{detail}）"


def register_tool_registry(registry) -> None:
    """注册链路目录工具：查名单 / 取条目 / 频率反查（全只读，纯数据）。"""
    from .tool_results import ToolResult, clean_exc
    import json as _json

    def _list(args):
        names = list_link_sats()
        return ToolResult(
            success=True,
            content=f"链路目录共 {len(names)} 颗星: {', '.join(names)}",
            data={"sats": names})

    def _get(args):
        try:
            entry = load_sat_link(str(args.get("name", "")))
        except Exception as e:  # noqa: BLE001
            # 取链路失败：正文已带原因，日志补同一份（区分「目录没有」与「读坏了」）
            logger.debug("sat_links 取卫星链路失败 name=%r: %s",
                         args.get("name"), clean_exc(e))
            return ToolResult(success=False, content=f"取卫星链路失败: {clean_exc(e)}")
        return ToolResult(
            success=True,
            content=_json.dumps(entry, ensure_ascii=False, indent=2),
            data=entry)

    def _archive_get(args):
        try:
            archive = load_sat_archive(str(args.get("name", "")))
        except Exception as e:  # noqa: BLE001
            logger.debug("sat_links 取卫星档案失败 name=%r: %s",
                         args.get("name"), clean_exc(e))
            return ToolResult(success=False, content=f"取卫星档案失败: {clean_exc(e)}")
        return ToolResult(
            success=True,
            content=_json.dumps(archive, ensure_ascii=False, indent=2),
            data=archive)

    def _identify(args):
        try:
            freq = float(args.get("freq_hz", 0.0))
            tol = float(args.get("tolerance_hz", 3000.0))
            hits = identify_by_freq(freq, tol)
        except Exception as e:  # noqa: BLE001
            # 频率反查失败 ≠ 「这段频谱没有已知卫星」：后者是成功且 hits 为空的另一条路
            logger.debug("sat_links 频率反查失败: %s", clean_exc(e))
            return ToolResult(success=False, content=f"频率反查失败: {clean_exc(e)}")
        if not hits:
            return ToolResult(
                success=True,
                content=(f"{freq/1e6:.4f} MHz ±{tol/1e3:.0f} kHz 内无已知卫星"
                         "下行频点（可调大 tolerance_hz 再试）"),
                data={"hits": []})
        names = [h["_link_name"] for h in hits]
        return ToolResult(
            success=True,
            content=(f"{freq/1e6:.4f} MHz ±{tol/1e3:.0f} kHz 命中: "
                     f"{', '.join(names)}"),
            data={"hits": hits})

    def _tuning(args):
        sat = str(args.get("norad_name", ""))
        advice = tuning_advice(sat, args.get("link_mode"))
        if not advice.get("found"):
            return ToolResult(success=True, content=advice["note"], data=advice)
        entry, link = advice["entry"], advice["downlink"]
        return ToolResult(
            success=True,
            content=(f"{entry['display_name']}：拧到 "
                     f"{link['freq_hz']/1e6:.4f} MHz（{link['mode']}）"
                     f"——{entry.get('culture', '')}"),
            data=advice)

    registry.register(
        name="sat_link_list",
        description=(
            "列出链路目录全部星名（知名卫星下行频点表：点星即听的数据底座）。"
            "副作用：纯只读。能力边界：只读目录，不做计算。"),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=_list, category="satellite")

    registry.register(
        name="sat_link_get",
        description=(
            "按名取卫星链路条目：下行频点/体制/一句话星性注记/来源。"
            "未知星名如实报错并列名单。副作用：纯只读。"),
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string", "description": "目录键名"}},
            "required": ["name"]},
        handler=_get, category="satellite")

    registry.register(
        name="sat_archive_get",
        description=(
            "按目录键、norad_name 或 tle_aliases 取逐星只读档案，合并身份、"
            "下行、轨道、文化、来源与机器状态；上行仅从 sat_profiles 读取，"
            "标记 display_only/no_transmit_authorization，不授予发射权。"
            "未知星如实报错并列名单。副作用：纯只读，不联网、不碰硬件。"),
        parameters={
            "type": "object",
            "properties": {"name": {"type": "string",
                                     "description": "目录键、norad_name 或 TLE 别名"}},
            "required": ["name"]},
        handler=_archive_get, category="satellite")

    registry.register(
        name="sat_link_identify",
        description=(
            "频率反查：给定频谱上观察到的频率，返回 ±容差内所有已知卫星"
            "下行频点——回答「这条竖线是谁」。无命中如实返回空列表。"
            "副作用：纯只读。"),
        parameters={
            "type": "object",
            "properties": {
                "freq_hz": {"type": "number", "description": "观察到的频率 Hz"},
                "tolerance_hz": {"type": "number",
                                 "description": "容差 Hz（默认 3000）"},
            },
            "required": ["freq_hz"]},
        handler=_identify, category="satellite")

    registry.register(
        name="sat_link_tuning",
        description=(
            "按 TLE 星名取收听建议：norad_name 对齐轨道工具的卫星名，"
            "返回下行频点、体制与星性注记。多链路卫星（ISS/QO-100 等）必须给 "
            "link_mode 明确选一条，否则如实返回候选与 ambiguous，不取第一条。"
            "目录里没有就如实说没有，不猜。副作用：纯只读。"),
        parameters={
            "type": "object",
            "properties": {"norad_name": {"type": "string",
                                          "description": "TLE 里的卫星名"},
                           "link_mode": {"type": "string",
                                         "description": "多链路必填：nfm/packet/sstv/apt/…"}},
            "required": ["norad_name"]},
        handler=_tuning, category="satellite")
