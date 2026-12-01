# SPDX-License-Identifier: MIT
"""星卡 schema、本机保存/读回、失效判定与四级内容徽标校验。

对应 ``design/tool-spec-star-card.md`` §4/§5：
  - 星卡是「那一刻的快照」。``stale`` 不是删除：星表升级只标注旧口径，
    快照仍显示，但禁止静默重算/覆盖。
  - 四级徽标 ``measured/computed/cultural/symbolic`` 是渲染前强制校验，
    不是 lint 建议；``symbolic`` 另有词表门（命定/运势类措辞直接拒绝）。

本模块只读写本机文件，不访问网络。
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .skyengine.my_star import (
    DEDUPE_DEG,
    KNOWN_METHODS,
    LIST_ID,
    THRESHOLD_OP,
    THRESHOLD_VMAG,
    TIE_BREAK,
    make_card_id,
    resolve_my_star,
    sky_first_magnitude,
    utc_to_jd,
)

__all__ = [
    "CARD_SCHEMA",
    "CONTENT_CLASSES",
    "BADGE_LABELS",
    "validate_star_card",
    "validate_units",
    "build_star_card",
    "save_star_card",
    "load_star_card",
    "evaluate_star_card",
    "get_star_card",
    "sky_star_card_get",
    "sky_star_card_save",
    "make_card_id",
]

CARD_SCHEMA = "mbdsdr.star-card/1"
CARD_STATUS = ("active", "stale", "invalid")
CONTENT_CLASSES = ("measured", "computed", "cultural", "symbolic")
BADGE_LABELS = {
    "measured": "【观测实测】",
    "computed": "【星表计算】",
    "cultural": "【文化叙事】",
    "symbolic": "【象征娱乐】",
}
ALLOWED_UNITS = frozenset({"mag", "deg", "ly", "pc", "m", "px", "s"})
SYMBOLIC_WORDS = (
    "运势", "桃花", "财运", "水逆", "命中注定", "前世",
    "守护星", "能量场", "磁场决定", "宇宙选中",
)
DEFAULT_LIST_META = {
    "list_id": LIST_ID,
    "count": 21,
    "threshold_vmag": THRESHOLD_VMAG,
    "threshold_op": THRESHOLD_OP,
    "dedupe_deg": DEDUPE_DEG,
}
REQUIRED_CARD_FIELDS = (
    "schema", "card_id", "status", "list", "method", "observer",
    "star", "snapshot", "provenance", "content", "verify",
)
_JD_MIN = 2451544.5
_JD_MAX = 2488069.5
_NUMBER_RE = re.compile(r"[-−+]?\d+(?:\.\d+)?")
_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
    r"(?:Z|[+-]\d{2}:\d{2})$")


# ---------------------------------------------------------------------------
# 徽标校验（§5）
# ---------------------------------------------------------------------------
def _violation(code: str, path: str, message: str) -> Dict[str, str]:
    return {"code": code, "path": path, "message": message}


def _is_badge_unit(unit: Any) -> bool:
    if isinstance(unit, str):
        return unit.strip().lower().startswith("badge")
    if not isinstance(unit, dict):
        return False
    return (unit.get("role") in ("badge", "badge_line")
            or unit.get("kind") == "badge"
            or unit.get("badge") is True)


def _role(unit: Any) -> Optional[str]:
    if isinstance(unit, dict):
        role = unit.get("role")
        return str(role) if role is not None else None
    if isinstance(unit, str) and ":" in unit:
        return unit.split(":", 1)[0].strip()
    return None


def _non_empty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _number_values(value: Any, out: List[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if math.isfinite(float(value)):
            out.append(float(value))
        return
    if isinstance(value, str):
        for token in _NUMBER_RE.findall(value):
            try:
                out.append(float(token.replace("−", "-")))
            except ValueError:
                pass
        return
    if isinstance(value, dict):
        for item in value.values():
            _number_values(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _number_values(item, out)


_TEXT_KEYS = ("text", "title", "label", "disclaimer")


def _number_sources(value: Any, out: List[float]) -> None:
    """收集「可作为数字依据」的值；跳过给人读的文案本身。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _TEXT_KEYS:
                continue
            _number_sources(item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _number_sources(item, out)
    else:
        _number_values(value, out)


def _collect_context_numbers(card: Any, units: Sequence[Any]) -> List[float]:
    numbers: List[float] = []
    if isinstance(card, dict):
        for key in ("list", "snapshot", "method", "observer",
                    "provenance", "calibration"):
            _number_sources(card.get(key), numbers)
    for unit in units:
        _number_sources(unit, numbers)
    return numbers


def _number_backed(token: float, allowed: Iterable[float]) -> bool:
    for value in allowed:
        if math.isclose(token, value, rel_tol=1e-9, abs_tol=1e-9):
            return True
    return False


def _add_violation(violations: List[Dict[str, str]], seen: set,
                   code: str, path: str, message: str) -> None:
    key = (code, path)
    if key in seen:
        return
    seen.add(key)
    violations.append(_violation(code, path, message))


def _check_evidence(cls: str, unit: Dict[str, Any], path: str,
                    violations: List[Dict[str, str]], seen: set,
                    parent: Optional[Dict[str, Any]] = None) -> None:
    def pick(key: str) -> Any:
        value = unit.get(key)
        if value is None and parent is not None:
            value = parent.get(key)
        return value

    if cls == "computed":
        missing = [k for k in ("source", "method", "epoch") if not _non_empty(pick(k))]
        if missing:
            _add_violation(violations, seen, "COMPUTED_NO_SOURCE", path,
                           f"computed 缺 {missing}（必须 source+method+epoch）")
    elif cls == "measured":
        if not _non_empty(pick("source")) or not _non_empty(pick("at_utc")):
            _add_violation(violations, seen, "MEASURED_NO_TIME", path,
                           "measured 必须同时有 source + at_utc")
    elif cls == "cultural":
        if not (_non_empty(pick("source")) or _non_empty(pick("author"))):
            _add_violation(violations, seen, "CULTURAL_NO_SOURCE", path,
                           "cultural 必须有 source 或 author")
        if not _non_empty(pick("license")):
            _add_violation(violations, seen, "CULTURAL_NO_SOURCE", path,
                           "cultural 必须带 license")
    elif cls == "symbolic":
        disclaimer = str(pick("disclaimer") or "")
        if pick("opt_in") is not True and not (
                parent is not None and parent.get("opt_in") is True):
            _add_violation(violations, seen, "SYMBOLIC_NO_OPTIN", path,
                           "symbolic 必须 opt_in=true")
        if "非天文结论" not in disclaimer:
            _add_violation(violations, seen, "SYMBOLIC_NO_DISCLAIMER", path,
                           "symbolic 的 disclaimer 必须含「非天文结论」")


def _check_symbolic_words(unit: Dict[str, Any], path: str,
                          violations: List[Dict[str, str]], seen: set) -> None:
    texts = [str(unit.get("text") or ""), str(unit.get("title") or ""),
             str(unit.get("label") or "")]
    hits = sorted({word for word in SYMBOLIC_WORDS
                   if any(word in text for text in texts)})
    if hits:
        # 词表是拒绝条件，不是改写建议：命定/运势类措辞一律不放行。
        _add_violation(violations, seen, "SYMBOLIC_NO_OPTIN", path,
                       "象征词表命中：" + "、".join(hits)
                       + "（命定/运势类措辞不允许）")


def _check_unit_numbers(unit: Dict[str, Any], path: str,
                        allowed_numbers: Sequence[float],
                        violations: List[Dict[str, str]], seen: set) -> None:
    text = unit.get("text")
    if not isinstance(text, str):
        return
    for token in _NUMBER_RE.findall(text):
        try:
            number = float(token.replace("−", "-"))
        except ValueError:
            continue
        if not _number_backed(number, allowed_numbers):
            _add_violation(violations, seen, "NUMBER_NO_SOURCE", path,
                           f"文案数字 {token} 无 field_item/口径字段可对应")
            return


def _validate_unit(unit: Any, path: str,
                   violations: List[Dict[str, str]], seen: set,
                   allowed_numbers: Sequence[float]) -> None:
    if not isinstance(unit, dict):
        _add_violation(violations, seen, "BADGE_INVALID", path,
                       "单元必须是 JSON 对象")
        return
    if _is_badge_unit(unit):
        cls = unit.get("content_class")
        if cls is not None and cls not in CONTENT_CLASSES:
            _add_violation(violations, seen, "BADGE_INVALID", path,
                           f"未知 content_class: {cls!r}")
        return

    cls = unit.get("content_class")
    if cls is None:
        _add_violation(violations, seen, "BADGE_MISSING", path,
                       "缺 content_class 徽标")
        return
    if isinstance(cls, (list, tuple, set)):
        _add_violation(violations, seen, "MIXED_CLASS", path,
                       "一个单元只能有一个 content_class")
        return
    if cls not in CONTENT_CLASSES:
        _add_violation(violations, seen, "BADGE_INVALID", path,
                       f"未知 content_class: {cls!r}")
        return

    leaf = ("key" in unit and "value" in unit) or ("text" in unit)
    if leaf and cls in ("cultural", "symbolic") and (
            "key" in unit and "value" in unit):
        _add_violation(violations, seen, "FACT_SLOT_NON_FACT", path,
                       "事实字段位只能 measured/computed")

    if leaf:
        _check_evidence(cls, unit, path, violations, seen)
    if cls == "symbolic":
        _check_symbolic_words(unit, path, violations, seen)

    if "unit" in unit and unit.get("unit") is not None:
        if str(unit.get("unit")) not in ALLOWED_UNITS:
            _add_violation(violations, seen, "UNKNOWN_UNIT", path,
                           f"未知 unit: {unit.get('unit')!r}")

    if isinstance(unit.get("text"), str):
        _check_unit_numbers(unit, path, allowed_numbers, violations, seen)

    fields = unit.get("fields")
    if isinstance(fields, list):
        for index, field in enumerate(fields):
            field_path = f"{path}.fields[{index}]"
            if not isinstance(field, dict):
                _add_violation(violations, seen, "BADGE_INVALID", field_path,
                               "field_item 必须是 JSON 对象")
                continue
            explicit = field.get("content_class")
            field_cls = explicit if explicit is not None else cls
            if explicit is not None and explicit != cls:
                _add_violation(violations, seen, "MIXED_CLASS", field_path,
                               f"字段级 {explicit!r} 与单元级 {cls!r} 不一致")
            if field_cls not in CONTENT_CLASSES:
                _add_violation(violations, seen, "BADGE_INVALID", field_path,
                               f"未知 content_class: {field_cls!r}")
                continue
            if field_cls in ("cultural", "symbolic"):
                _add_violation(violations, seen, "FACT_SLOT_NON_FACT", field_path,
                               "事实字段位只能 measured/computed")
            _check_evidence(field_cls, field, field_path, violations, seen,
                            parent=unit)
            if "unit" in field and field.get("unit") is not None:
                if str(field.get("unit")) not in ALLOWED_UNITS:
                    _add_violation(violations, seen, "UNKNOWN_UNIT", field_path,
                                   f"未知 unit: {field.get('unit')!r}")


def validate_units(units: Sequence[Any], *,
                   context_numbers: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """校验一个渲染单元数组（copy_item / field_item）。"""
    violations: List[Dict[str, str]] = []
    seen: set = set()
    allowed = list(context_numbers or [])
    for unit in units:
        _number_sources(unit, allowed)
    for index, unit in enumerate(units):
        _validate_unit(unit, f"content[{index}]", violations, seen, allowed)
    return {"ok": not violations, "violations": violations}


def _check_badge_order(card: Dict[str, Any], units: Sequence[Any],
                       violations: List[Dict[str, str]], seen: set) -> None:
    render = card.get("render")
    if isinstance(render, list) and render:
        if not _is_badge_unit(render[0]):
            _add_violation(violations, seen, "BADGE_ORDER", "render[0]",
                           "渲染数组第 0 个元素必须是徽标，位于标题之前")
        title_index = next((i for i, u in enumerate(render)
                            if _role(u) == "title"), None)
        badge_index = next((i for i, u in enumerate(render)
                            if _is_badge_unit(u)), None)
        if (title_index is not None and badge_index is not None
                and badge_index > title_index):
            _add_violation(violations, seen, "BADGE_ORDER", "render",
                           "徽标出现在标题之后")
        return
    if any(_is_badge_unit(u) for u in units) and not _is_badge_unit(units[0]):
        _add_violation(violations, seen, "BADGE_ORDER", "content[0]",
                       "徽标单元必须位于标题之前")


def _check_badge_title_prefix(card: Dict[str, Any], units: Sequence[Any],
                              violations: List[Dict[str, str]], seen: set) -> None:
    render_text = card.get("render_text") or card.get("tts_text")
    if not isinstance(render_text, str):
        return
    title = next((str(u.get("text")) for u in units
                  if isinstance(u, dict) and _role(u) == "title"
                  and u.get("text")), "")
    if not title or title not in render_text:
        return
    title_at = render_text.find(title)
    for label in BADGE_LABELS.values():
        pos = render_text.find(label)
        if pos >= 0 and pos > title_at:
            _add_violation(violations, seen, "BADGE_TITLE_PREFIX",
                           "render_text", "文本渲染时徽标必须先于标题")
            return


def validate_star_card(card: Any) -> Dict[str, Any]:
    """对整张星卡执行 §5.3 的 13 条机检；返回 ``{ok, violations[]}``。"""
    if isinstance(card, dict):
        units = card.get("content") or card.get("units") or []
        allowed = _collect_context_numbers(card, units)
    else:
        units = list(card) if isinstance(card, list) else []
        allowed = []
    if not isinstance(units, list):
        units = []
    violations: List[Dict[str, str]] = []
    seen: set = set()
    for unit in units:
        _number_sources(unit, allowed)
    for index, unit in enumerate(units):
        _validate_unit(unit, f"content[{index}]", violations, seen, allowed)
    if isinstance(card, dict):
        _check_badge_order(card, units, violations, seen)
        _check_badge_title_prefix(card, units, violations, seen)
    violations.sort(key=lambda v: (v["path"], v["code"]))
    return {"ok": not violations, "violations": violations}


# ---------------------------------------------------------------------------
# 星卡构建 / 保存 / 读取（§4）
# ---------------------------------------------------------------------------
def build_star_card(resolve_result: Dict[str, Any], *,
                    list_meta: Optional[Dict[str, Any]] = None,
                    author: str = "产品原创",
                    license: str = "CC BY 4.0") -> Dict[str, Any]:
    """把 ``resolve_my_star`` 的成功结果固化成 ``mbdsdr.star-card/1``。"""
    if not isinstance(resolve_result, dict) or not resolve_result.get("ok"):
        raise ValueError("build_star_card 需要 resolve 的成功结果")
    site = resolve_result["site"]
    star = resolve_result["star"]
    snapshot = dict(resolve_result["snapshot"])
    params = resolve_result.get("method_params") or {
        "min_alt_deg": 15.0,
        "fallback_alt_deg": 5.0,
        "tie_break": list(TIE_BREAK),
    }
    meta = dict(DEFAULT_LIST_META)
    if list_meta:
        meta.update(list_meta)
    created = site["at_utc"]
    card_id = make_card_id(created, star["hyg_id"])
    content = [
        {
            "id": "title",
            "role": "title",
            "text": "独属于你的一等星",
            "content_class": "cultural",
            "author": author,
            "license": license,
        },
        {
            "id": "position",
            "role": "facts",
            "content_class": "computed",
            "fields": [
                {"key": "vmag", "value": star["vmag"], "unit": "mag",
                 "source": resolve_result["provenance"]["catalog"],
                 "method": "catalog", "epoch": "J2000"},
                {"key": "alt_deg", "value": snapshot["alt_deg"], "unit": "deg",
                 "source": "computed", "method": "altaz_geometric",
                 "epoch": "of_date"},
                {"key": "az_deg", "value": snapshot["az_deg"], "unit": "deg",
                 "source": "computed", "method": "altaz_geometric",
                 "epoch": "of_date"},
            ],
        },
    ]
    return {
        "schema": CARD_SCHEMA,
        "card_id": card_id,
        "created_utc": created,
        "status": "active",
        "list": meta,
        "method": {
            "id": resolve_result["method"],
            "min_alt_deg": params["min_alt_deg"],
            "fallback_alt_deg": params["fallback_alt_deg"],
            "tie_break": list(params.get("tie_break") or TIE_BREAK),
        },
        "observer": {
            "lat_deg": site["lat_deg"],
            "lon_deg": site["lon_deg"],
            "elev_m": site["elev_m"],
            "site_source": site["site_source"],
            "accuracy_m": site.get("accuracy_m"),
            "at_utc": site["at_utc"],
        },
        "star": dict(star),
        "snapshot": snapshot,
        "provenance": dict(resolve_result["provenance"]),
        "content": content,
        "verify": {
            "inputs_sha256": resolve_result["inputs_sha256"],
            "recomputed_utc": created,
            "match": True,
        },
    }


def _card_dir(directory: Optional[str] = None) -> str:
    if directory:
        os.makedirs(directory, exist_ok=True)
        return directory
    env_dir = os.environ.get("MBDSDR_STAR_CARD_DIR")
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    default = os.path.join(os.path.expanduser("~"), ".mbdsdr", "star_cards")
    os.makedirs(default, exist_ok=True)
    return default


def save_star_card(card: Dict[str, Any], *,
                   directory: Optional[str] = None) -> str:
    """按 ``card_id`` 幂等保存到本机；不触发任何网络/外设。"""
    if not isinstance(card, dict):
        raise ValueError("card 必须是 JSON 对象")
    card_id = card.get("card_id")
    if not isinstance(card_id, str) or not card_id:
        raise ValueError("card_id 必填")
    if not re.match(r"^sc-[0-9A-Za-z]+-\d+$", card_id):
        raise ValueError(f"card_id 非法: {card_id!r}")
    validation = validate_star_card(card)
    if not validation["ok"]:
        raise ValueError("星卡 content 未通过四级徽标校验: "
                         + json.dumps(validation["violations"],
                                      ensure_ascii=False))
    target = _card_dir(directory)
    path = os.path.join(target, f"{card_id}.json")
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{card_id}.", suffix=".tmp", dir=target)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(card, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
    return path


def load_star_card(source: Any, *,
                   directory: Optional[str] = None) -> Dict[str, Any]:
    """从 dict / JSON 文件 / card_id 读回星卡（不做失效判定）。"""
    if isinstance(source, dict):
        return source
    if not isinstance(source, str):
        raise ValueError("source 必须是 dict、路径或 card_id")
    path = source
    if not os.path.isfile(path):
        path = os.path.join(_card_dir(directory), f"{source}.json")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _parse_utc_or_none(value: Any) -> Optional[_dt.datetime]:
    if not isinstance(value, str) or not _ISO_RE.match(value.strip()):
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(_dt.timezone.utc)


def evaluate_star_card(card: Any,
                       context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """纯函数失效判定：按 §4.3 顺序返回 status / reasons / 是否显示快照。

    ``context`` 可显式提供当前环境，便于测试与离线回看：
      - ``catalog_sha256``：当前星表 SHA
      - ``list_available``：当前 ``first_magnitude_v1`` 断言是否可用
      - ``list_star_ids``：当前名单 hyg_id 集合
      - ``method_known``：当前方法名是否仍受支持
      - ``recompute_hyg_id``：重算得到的 hyg_id（None=不重算）
      - ``star_alt_deg_now``：此刻该星几何高度（None=不判断）
    """
    context = dict(context or {})
    reasons: List[str] = []
    details: List[Dict[str, str]] = []

    def add(reason: str, message: str) -> None:
        if reason not in reasons:
            reasons.append(reason)
            details.append({"code": reason, "message": message})

    if not isinstance(card, dict):
        return {
            "ok": True,
            "card": card,
            "status": "invalid",
            "reasons": ["schema_invalid"],
            "reason_details": [{"code": "schema_invalid",
                                "message": "星卡不是 JSON 对象"}],
            "display_snapshot": False,
            "recompute_allowed": False,
            "content_validation": {"ok": False, "violations": []},
        }

    if card.get("schema") != CARD_SCHEMA:
        return {
            "ok": True,
            "card": card,
            "status": "invalid",
            "reasons": ["schema_invalid"],
            "reason_details": [{"code": "schema_invalid",
                                "message": f"schema 必须为 {CARD_SCHEMA}"}],
            "display_snapshot": False,
            "recompute_allowed": False,
            "content_validation": validate_star_card(card),
        }

    for field in REQUIRED_CARD_FIELDS:
        if field not in card or card.get(field) is None:
            return {
                "ok": True,
                "card": card,
                "status": "invalid",
                "reasons": [f"missing_{field}"],
                "reason_details": [{"code": f"missing_{field}",
                                    "message": f"必填字段缺失: {field}"}],
                "display_snapshot": False,
                "recompute_allowed": False,
                "content_validation": validate_star_card(card),
            }

    content = card.get("content")
    if not isinstance(content, list) or not content:
        return {
            "ok": True,
            "card": card,
            "status": "invalid",
            "reasons": ["missing_content"],
            "reason_details": [{"code": "missing_content",
                                "message": "content[] 至少要有 1 条单元"}],
            "display_snapshot": False,
            "recompute_allowed": False,
            "content_validation": validate_star_card(card),
        }

    for parent, key in (("method", "id"), ("observer", "at_utc"),
                        ("star", "hyg_id"), ("verify", "inputs_sha256"),
                        ("snapshot", "alt_deg"),
                        ("provenance", "catalog_sha256")):
        block = card.get(parent)
        if not isinstance(block, dict) or block.get(key) is None:
            missing = f"{parent}.{key}"
            return {
                "ok": True,
                "card": card,
                "status": "invalid",
                "reasons": [f"missing_{missing}"],
                "reason_details": [{"code": f"missing_{missing}",
                                    "message": f"必填字段缺失: {missing}"}],
                "display_snapshot": False,
                "recompute_allowed": False,
                "content_validation": validate_star_card(card),
            }

    provenance = card.get("provenance") or {}
    current_sha = context.get("catalog_sha256")
    if current_sha and str(current_sha) != str(provenance.get("catalog_sha256")):
        add("stale_catalog", "当前星表 SHA 与卡内不同，快照标注旧口径")

    method_known = context.get("method_known")
    if method_known is None:
        method_known = card["method"].get("id") in KNOWN_METHODS
    if not method_known:
        add("stale_method", "方法名已不在已知列表，禁止重算")

    list_available = context.get("list_available")
    if list_available is None:
        list_available = True
    if not list_available:
        add("list_unavailable", "名单断言失败/未加载，禁止重算")

    current_ids = context.get("list_star_ids")
    if current_ids is not None:
        ids = {int(i) for i in current_ids}
        if int(card["star"]["hyg_id"]) not in ids:
            add("star_out_of_list", "卡内 hyg_id 不在当前名单")

    accuracy = card.get("observer", {}).get("accuracy_m")
    if isinstance(accuracy, (int, float)) and accuracy > 1000:
        add("low_accuracy", "定位精度 > 1000 m，快照可能因定位误差改变")

    recomputed = context.get("recompute_hyg_id")
    if recomputed is not None and int(recomputed) != int(card["star"]["hyg_id"]):
        add("recompute_mismatch", "重算结果与卡内 hyg_id 不一致，不自动覆盖")

    alt_now = context.get("star_alt_deg_now")
    if isinstance(alt_now, (int, float)) and float(alt_now) < 0:
        add("below_horizon_now", "该星此刻在地平线下；不伪造升起时间")

    at_dt = _parse_utc_or_none(card.get("observer", {}).get("at_utc"))
    at_jd = utc_to_jd(at_dt) if at_dt is not None else None
    if at_dt is None or at_jd is None or not (_JD_MIN <= at_jd <= _JD_MAX):
        add("invalid_time", "observer.at_utc 超出 JD 2000-01-01..2100-01-01")

    if "invalid_time" in reasons:
        status = "invalid"
    elif reasons and all(r in ("low_accuracy", "recompute_mismatch",
                               "below_horizon_now") for r in reasons):
        status = "active"
    elif any(r.startswith("stale_") or r in ("list_unavailable",
                                             "star_out_of_list")
             for r in reasons):
        status = "stale"
    else:
        status = "active"

    blocked = ("stale_method", "list_unavailable", "star_out_of_list")
    return {
        "ok": True,
        "card": card,
        "status": status,
        "reasons": reasons,
        "reason_details": details,
        "display_snapshot": status != "invalid",
        "recompute_allowed": status != "invalid"
        and not any(r in blocked for r in reasons),
        "content_validation": validate_star_card(card),
    }


def get_star_card(source: Any, *,
                  directory: Optional[str] = None,
                  catalog: Any = None,
                  list_payload: Optional[Dict[str, Any]] = None,
                  list_path: Optional[str] = None,
                  list_enforce_pinned: bool = True,
                  context: Optional[Dict[str, Any]] = None,
                  recompute: bool = True) -> Dict[str, Any]:
    """读回星卡并做失效判定；``stale`` 不删除、不静默重算。"""
    try:
        card = load_star_card(source, directory=directory)
    except FileNotFoundError:
        return {"ok": False, "error": "card_not_found",
                "message": "星卡不存在"}
    except (OSError, ValueError) as exc:
        return {
            "ok": True,
            "card": None,
            "status": "invalid",
            "reasons": ["schema_invalid"],
            "reason_details": [{"code": "schema_invalid",
                                "message": f"星卡无法解析: {exc}"}],
            "display_snapshot": False,
            "recompute_allowed": False,
            "content_validation": {"ok": False, "violations": []},
        }

    result = evaluate_star_card(card, context)
    if context is not None:
        return result

    derived: Dict[str, Any] = {}
    if isinstance(card, dict) and card.get("schema") == CARD_SCHEMA:
        provenance = card.get("provenance") or {}
        derived["catalog_sha256"] = (
            str(catalog.meta.get("data_sha256", ""))
            if catalog is not None
            else provenance.get("catalog_sha256"))
        listing = None
        if catalog is not None or list_payload is not None:
            listing = sky_first_magnitude(
                path=list_path, catalog=catalog, payload=list_payload,
                enforce_pinned=list_enforce_pinned)
        if listing is not None:
            derived["list_available"] = bool(listing.get("ok"))
            if listing.get("ok"):
                derived["list_star_ids"] = list(listing["star_ids"])
        derived["method_known"] = card.get("method", {}).get("id") in KNOWN_METHODS

        if (recompute and catalog is not None and listing is not None
                and listing.get("ok") and derived["method_known"]
                and card.get("method", {}).get("id") == "zenith_nearest_v1"):
            observer = card.get("observer") or {}
            method = card.get("method") or {}
            payload = {
                "list_id": card.get("list", {}).get("list_id", LIST_ID),
                "lat_deg": observer.get("lat_deg"),
                "lon_deg": observer.get("lon_deg"),
                "elev_m": observer.get("elev_m", 0),
                "site_source": observer.get("site_source", "manual"),
                "accuracy_m": observer.get("accuracy_m"),
                "at_utc": observer.get("at_utc"),
                "method": "zenith_nearest_v1",
                "min_alt_deg": method.get("min_alt_deg", 15.0),
                "fallback_alt_deg": method.get("fallback_alt_deg", 5.0),
            }
            if payload["accuracy_m"] is None:
                payload.pop("accuracy_m")
            recomputed = resolve_my_star(
                payload, catalog=catalog, list_payload=list_payload,
                list_path=list_path,
                list_enforce_pinned=list_enforce_pinned)
            if recomputed.get("ok"):
                derived["recompute_hyg_id"] = recomputed["star"]["hyg_id"]
                derived["star_alt_deg_now"] = recomputed["snapshot"]["alt_deg"]
            else:
                result["recompute_error"] = {
                    "error": recomputed.get("error"),
                    "message": recomputed.get("message"),
                }
    result = evaluate_star_card(card, derived)
    return result


def sky_star_card_save(card: Dict[str, Any], *,
                       directory: Optional[str] = None) -> str:
    """规格 §0.3 的工具名；与 ``save_star_card`` 同一实现。"""
    return save_star_card(card, directory=directory)


def sky_star_card_get(source: Any, **kwargs: Any) -> Dict[str, Any]:
    """规格 §0.3 的工具名；与 ``get_star_card`` 同一实现。"""
    return get_star_card(source, **kwargs)
