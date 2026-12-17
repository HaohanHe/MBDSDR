#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""桌面主动值守无头快照（只读）：真实 SGP4 + 规则引擎 → 当前建议列表。

不依赖 Qt、不打开主窗、不连接任何设备（接收机状态由参数声明，不代表真实在线状态）。
TLE 取桌面内置静态快照（``sat_tracker._BUILTIN_TLES``），因此过境建议按
「离线星历（可能偏差）」标注，绝不写成实时精密结果。

用法::

    python scripts/proactive_snapshot.py --lat 40 --lon -100 --host 192.168.1.50 --port 1234
    python scripts/proactive_snapshot.py --lat 40 --lon -100 --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai import sat_tracker  # noqa: E402
from mbdsdr_ai.proactive_briefing import (  # noqa: E402
    ProactiveBriefingEngine,
    next_pass_from_tle,
)
from mbdsdr_ai.sat_passes import GroundStation  # noqa: E402


def _pick_tle(name: str):
    tles = getattr(sat_tracker, "_BUILTIN_TLES", []) or []
    if not tles:
        return None
    if not name:
        return tles[0]
    needle = name.strip().lower()
    for tle in tles:
        if tle and tle[0].strip().lower() == needle:
            return tle
    for tle in tles:
        if tle and needle in tle[0].strip().lower():
            return tle
    return None


def build_suggestions(
    *,
    lat=None,
    lon=None,
    alt=0.0,
    host="",
    port=1234,
    sat="",
    hours=6.0,
    at_unix=None,
):
    """纯函数式构造：返回 (engine, suggestions, note)；供 CLI 与测试复用。"""
    engine = (
        ProactiveBriefingEngine(clock=lambda: float(at_unix))
        if at_unix is not None
        else ProactiveBriefingEngine()
    )
    host = (host or "").strip()
    if host:
        # 无头模式无法知道真实连接态：按「已配置但未连接」声明，由用户据此去连接。
        engine.set_receiver(configured=True, connected=False, host=host, port=int(port))
    station_ready = lat is not None and lon is not None
    engine.set_station_ready(station_ready)
    pass_note = None
    if station_ready:
        tle = _pick_tle(sat)
        if tle is None:
            pass_note = "未找到内置 TLE（%s）" % (sat or "默认")
        else:
            info = next_pass_from_tle(
                tle,
                GroundStation(lat_deg=float(lat), lon_deg=float(lon), alt_m=float(alt)),
                hours=float(hours),
                start_unix=at_unix,
                now_unix=at_unix,
            )
            # 内置快照不是在线实时 TLE：按离线星历标注（可能偏差）。
            engine.update_next_pass(info, offline=True)
            if info is None:
                pass_note = "内置快照（%s）在 %.1f 小时内无过境" % (tle[0].strip(), float(hours))
    return engine, engine.poll(), pass_note


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="桌面主动值守无头快照（只读，不连设备）")
    ap.add_argument("--lat", type=float, default=None, help="测站纬度（度）")
    ap.add_argument("--lon", type=float, default=None, help="测站经度（度）")
    ap.add_argument("--alt", type=float, default=0.0, help="测站海拔（米）")
    ap.add_argument("--host", default="", help="已保存的接收机主机（仅声明已配置未连接）")
    ap.add_argument("--port", type=int, default=1234)
    ap.add_argument("--sat", default="", help="内置快照卫星名（子串匹配；默认第一颗）")
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--at-unix", type=float, default=None,
                    help="固定评估时刻（Unix 秒；回放/演示用，默认当前时刻）")
    ap.add_argument("--json", action="store_true", help="输出 JSON（poll_dicts 同形）")
    args = ap.parse_args(argv)

    _engine, suggestions, note = build_suggestions(
        lat=args.lat,
        lon=args.lon,
        alt=args.alt,
        host=args.host,
        port=args.port,
        sat=args.sat,
        hours=args.hours,
        at_unix=args.at_unix,
    )
    items = [s.to_dict() for s in suggestions]
    if args.json:
        out = {"suggestions": items}
        if note:
            out["note"] = note
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if note:
        print("note:", note)
    if not items:
        print("（当前没有需要处理的建议）")
        return 0
    for s in suggestions:
        print("[%s] %s — %s" % (s.action, s.title, s.detail))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
