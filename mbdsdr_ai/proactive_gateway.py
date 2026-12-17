# SPDX-License-Identifier: MIT
"""桌面网关 `/proactive`：用真实 `/status` 与 `/passes` 快照驱动主动值守规则引擎。

只读：不连接设备、不发通知、不自动执行；建议必须由用户/调用方确认。
过境来自用户选定的本地 TLE 文件（SGP4 现算），一律标为离线星历（可能偏差）。
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .proactive_briefing import ProactiveBriefingEngine

PROACTIVE_SCHEMA = "mbdsdr.proactive-briefing/1"


def _receiver_from_status(status: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    sdr = status.get("sdr") if isinstance(status, dict) else None
    if not isinstance(sdr, dict):
        return {
            "configured": False,
            "connected": False,
            "state": "disconnected",
            "host": "",
            "port": 0,
        }
    connected = sdr.get("connected") is True
    host = str(sdr.get("host") or "").strip()
    port_raw = sdr.get("port")
    port = int(port_raw) if isinstance(port_raw, int) and not isinstance(port_raw, bool) else 0
    configured = bool(sdr.get("configured") is True or host or connected)
    reconnect = sdr.get("reconnect")
    reconnecting = (
        isinstance(reconnect, dict)
        and bool(reconnect.get("enabled"))
        and not reconnect.get("stopped_reason")
    )
    if connected:
        state = "connected"
    elif configured and reconnecting:
        state = "reconnecting"
    else:
        state = "disconnected"
    return {
        "configured": configured,
        "connected": connected,
        "state": state,
        "host": host,
        "port": port,
    }


def _first_upcoming_pass(passes: Optional[Dict[str, Any]], now_unix: float) -> Optional[Dict[str, Any]]:
    if not isinstance(passes, dict):
        return None
    rows = passes.get("passes")
    if not isinstance(rows, list):
        return None
    best: Optional[Dict[str, Any]] = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            rise = float(row.get("rise_unix"))
            set_ = float(row.get("set_unix"))
            max_alt = float(row.get("max_alt_deg") or row.get("max_alt") or 0.0)
        except (TypeError, ValueError):
            continue
        if set_ <= now_unix:
            continue
        info = {
            "name": str(row.get("name") or "—"),
            "rise_unix": rise,
            "set_unix": set_,
            "max_alt": max_alt,
        }
        if best is None or info["rise_unix"] < best["rise_unix"]:
            best = info
    return best


def build_proactive_payload(
    engine: ProactiveBriefingEngine,
    *,
    status: Optional[Dict[str, Any]],
    passes: Optional[Dict[str, Any]],
    now_unix: Optional[float] = None,
) -> Dict[str, Any]:
    """刷新引擎并返回 `/proactive` 信封（建议列表 + 只读说明）。"""
    now = float(now_unix) if now_unix is not None else time.time()
    st = _receiver_from_status(status)
    engine.set_receiver(**st)
    station = status.get("station") if isinstance(status, dict) else None
    station_ok = (
        isinstance(station, dict)
        and station.get("lat_deg") is not None
        and station.get("lon_deg") is not None
    )
    engine.set_station_ready(station_ok)
    engine.update_next_pass(_first_upcoming_pass(passes, now), offline=True)
    items = engine.poll()
    return {
        "schema": PROACTIVE_SCHEMA,
        "at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "authority": "desktop",
        "readonly": True,
        "count": len(items),
        "suggestions": [s.to_dict() for s in items],
        "note": "只读主动值守建议：由桌面 /status 与 /passes 快照驱动，不自动执行，需用户确认。",
    }
