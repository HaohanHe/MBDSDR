#!/usr/bin/env python
# SPDX-License-Identifier: MIT
"""JSON 天空导览只读 CLI：校验、列出、按时刻/步骤定位（不启动 UI、不碰硬件）。"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.sky_tour import (  # noqa: E402
    SCHEMA,
    TourExecutionError,
    TourRunner,
    TourValidationError,
    parse_tour,
)


def _load(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except OSError as exc:
        raise TourValidationError(
            f"无法读取导览文件：{exc}", code="load_failed") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TourValidationError(
            f"导览 JSON 解析失败：{exc}", code="json_invalid") from exc
    return parse_tour(raw)


def _fmt_step(row: Dict[str, Any]) -> str:
    parts = [f"{row['index']:>4}  {row['start_s']:>10.3f}  "
             f"{row['duration_s']:>9.3f}  {row['op']:<9}"]
    if row.get("target") is not None:
        parts.append(f"target={row['target']}")
    if row.get("rate") is not None:
        parts.append(f"rate={row['rate']:g}")
    if row.get("text") is not None:
        parts.append(f"label={row['text']}")
    if row.get("fov_deg") is not None:
        parts.append(f"fov={row['fov_deg']:g}")
    return "  ".join(parts)


def _payload(path: str, doc, snapshot=None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "path": path,
        "schema": SCHEMA,
        "title": doc.title,
        "start_unix": doc.start_unix,
        "start_rate": doc.start_rate,
        "total_duration_s": doc.total_duration_s,
        "steps": doc.step_table(),
    }
    if snapshot is not None:
        out["snapshot"] = snapshot.as_dict()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="校验/列出/定位 JSON 天空导览（只读，不碰设备）")
    ap.add_argument("tour", help="*.sky-tour.json 路径")
    ap.add_argument("--validate", action="store_true",
                    help="只校验 schema 与步骤")
    ap.add_argument("--list", action="store_true",
                    help="打印步骤表（默认行为）")
    ap.add_argument("--at", type=float, default=None, metavar="SECONDS",
                    help="定位到导览开始后的真实秒数")
    ap.add_argument("--step", type=int, default=None, metavar="INDEX",
                    help="定位到指定步骤完成后")
    ap.add_argument("--json", action="store_true", dest="as_json",
                    help="以 JSON 输出")
    args = ap.parse_args(argv)
    if args.at is not None and args.step is not None:
        payload = {"path": args.tour, "error": "conflicting_location",
                   "reason": "--at 与 --step 不能同时使用"}
        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("参数错误：--at 与 --step 不能同时使用")
        return 2

    try:
        doc = _load(args.tour)
    except TourValidationError as exc:
        payload = {"path": args.tour, **exc.payload()}
        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            where = (f"步骤 {exc.step_index}："
                     if exc.step_index is not None else "")
            print(f"导览无效：{where}{exc.reason}")
        return 2

    snapshot = None
    if args.at is not None or args.step is not None:
        runner = TourRunner(doc)
        try:
            snapshot = (runner.seek(args.at) if args.at is not None
                        else runner.seek_step(args.step))
        except (TourExecutionError, TourValidationError) as exc:
            payload = {"path": args.tour, **exc.payload()}
            if args.as_json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"定位失败：{exc.reason}")
            return 2

    if args.as_json:
        print(json.dumps(_payload(args.tour, doc, snapshot),
                         ensure_ascii=False, indent=2, allow_nan=False))
        return 0

    if args.validate:
        print(f"OK schema={SCHEMA} steps={len(doc.steps)} "
              f"duration={doc.total_duration_s:.3f}s")
        return 0

    show_list = args.list or (args.at is None and args.step is None)
    if show_list:
        print("idx    start(s)  duration(s)  op       detail")
        for row in doc.step_table():
            print(_fmt_step(row))
        print(f"steps={len(doc.steps)} duration={doc.total_duration_s:.3f}s")

    if snapshot is not None:
        view = snapshot.view
        print(f"at={snapshot.elapsed_s:.3f}s unix={snapshot.unix_s:.3f} "
              f"rate={snapshot.rate:g} selected={snapshot.selected or '—'} "
              f"az={view['center_az']:.3f} alt={view['center_alt']:.3f} "
              f"fov={view['fov_deg']:.3f} label={snapshot.label}")
        print(f"active_step={snapshot.active_step} "
              f"completed={snapshot.completed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
