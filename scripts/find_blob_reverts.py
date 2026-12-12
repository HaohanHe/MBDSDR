#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""按 blob 判据扫「写回旧 blob」型回退（COORDINATION §6.10.2 的机器化）。

判据（同一路径只在 blob 发生变化的提交上连线取序列）：

    blob[k] == blob[k-2] 且 blob[k-1] != blob[k]

含义：第 k 笔提交把第 k-1 笔的改动写回成了第 k-2 笔的内容。可命中两类
reflog 发现不了的回退：

  * 陈旧 index 写回：提交 A 删掉一段内容，紧接着的提交 B 又把旧版写回
    （`f664638a` 形态，reflog 里没有任何 `reset:` 记录）；
  * 反向 revert：提交 A 把在途文件卷进本笔，之后的 revert 退回
    （`09b53221`→`d8b40eb0` 形态）。

只把「blob 变了」的提交连成序列，是为了不让中间那些没碰该文件的提交
把 A→B→A 的三角关系冲散（`09b53221` 与 `d8b40eb0` 之间就夹着
`69e2b371`）。

区别：`git reset` 会在 reflog 留下 `reset:` 行；本判据不需要 reflog，
只看已入库历史的 blob 三角关系，因此能发现「reset 台账」永远查不到的
这一类。

**已定性事件表**（`--allowlist`，默认 `docs/blob-revert-allowlist.json`）：
判据只看 blob，分不出「丢改动」与「两次合法的行号重定位恰好把文件还原成旧
字节」。放行表按 (path, source, undone, restore) **三哈希全等**登记这种事件，
命中时打印 ``ALLOWED`` 而不是 ``REVERT``，不影响退出码；表是精确三元组而不是
路径白名单，同一路径的新回退照样红。

用法：
  python scripts/find_blob_reverts.py --rev-range 448d465f~1..4132d46f
  python scripts/find_blob_reverts.py --rev-range HEAD~80..HEAD
  python scripts/find_blob_reverts.py --rev-range 09b53221~2..d8b40eb0 \
      --paths scripts/decode_sensitivity.py scripts/decoder_capability_report.py

退出码：0 零命中；1 有命中（便于定期跑）；2 用法/仓库错误。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]

#: 已定性事件表：三哈希全等才放行（打印 ALLOWED，不计入命中）。
#: 为什么需要它：判据只看 blob 三角，分不出「丢改动」与「两次合法的行号重定位
#: 恰好把文件还原成旧字节」。2026-12-12 的 `b2d21c9c`→`03d1fd48` 就是后者：
#: `rf_sky_view.py` 中间插了 5 行，两笔各自把同一引用挪到当时的真实行号，
#: 第一次 3006→3001、第二次 3001→3006，文件于是与更早的版本逐字节相同。
#: 表是精确三元组而非「路径白名单」——同路径的新回退照样红。
DEFAULT_ALLOWLIST = REPO / "docs" / "blob-revert-allowlist.json"

# 共享文档是「陈旧 index 写回」的高发区：多线并发编辑，最容易整段回退。
DEFAULT_PATHS = (
    "docs/COORDINATION.md",
    "docs/parameter-unification.md",
    "docs/limitations-register.md",
    "docs/data-inventory.md",
    "docs/design-basis.md",
    "docs/error-code-visibility.md",
)


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _rev_list(rev_range: str) -> List[str]:
    """按「老 → 新」返回区间内提交（含两端边界语义由 git 决定）。"""
    out = _git("rev-list", "--reverse", rev_range)
    if out.returncode != 0:
        raise SystemExit(f"git rev-list 失败：{out.stderr.strip()}")
    return [line.strip() for line in out.stdout.splitlines() if line.strip()]


def _blob_at(commit: str, path: str) -> Optional[str]:
    out = _git("rev-parse", "--verify", "--quiet", f"{commit}:{path}")
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def _commit_line(commit: str) -> str:
    out = _git("show", "-s", "--format=%h %ci %s", commit)
    return out.stdout.strip() or commit


def find_hits(rev_range: str, paths: List[str]) -> List[Dict[str, str]]:
    commits = _rev_list(rev_range)
    hits: List[Dict[str, str]] = []
    for path in paths:
        seq = []  # [(commit, blob)]，只留在该路径上 blob 真变了的提交
        for commit in commits:
            blob = _blob_at(commit, path)
            if blob is None:
                continue
            if seq and seq[-1][1] == blob:
                continue  # 该提交没碰这个文件，不参与三角关系
            seq.append((commit, blob))
        if len(seq) < 3:
            continue
        for k in range(2, len(seq)):
            restore_commit, restore_blob = seq[k]
            undone_commit, undone_blob = seq[k - 1]
            source_commit, source_blob = seq[k - 2]
            if restore_blob == source_blob and undone_blob != restore_blob:
                hits.append(
                    {
                        "path": path,
                        "source_commit": source_commit,   # k-2：被写回的版本来源
                        "undone_commit": undone_commit,   # k-1：被回退的改动
                        "restore_commit": restore_commit,  # k：写回旧 blob 的提交
                        "undone_line": _commit_line(undone_commit),
                        "restore_line": _commit_line(restore_commit),
                    }
                )
    return hits


def _load_allowlist(path: Optional[Path]) -> List[Dict[str, str]]:
    """读已定性事件表；文件缺失 = 空表（不放行任何命中）。

    形状不合法（不是对象/entries 不是数组/条目缺键）一律抛错，不静默放行：
    放行表本身出错时，宁可让扫描器失败，也不能把「读不懂」当成「允许」。
    """
    if path is None or not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"放行表结构不合法（缺 entries 数组）：{path}")
    out: List[Dict[str, str]] = []
    for i, entry in enumerate(data["entries"]):
        if not isinstance(entry, dict):
            raise ValueError(f"放行表第 {i + 1} 条不是对象：{path}")
        keys = ("path", "source_commit", "undone_commit", "restore_commit")
        missing = [k for k in keys if not str(entry.get(k) or "").strip()]
        if missing:
            raise ValueError(
                f"放行表第 {i + 1} 条缺键 {missing}：{path}（必须三哈希精确匹配，"
                "不接受按路径放行）")
        out.append({k: str(entry[k]).strip() for k in keys})
    return out


def _allow_key(path: str, source: str, undone: str, restore: str) -> tuple:
    return (path, source, undone, restore)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="按 blob 判据扫描写回旧 blob 型回退")
    parser.add_argument(
        "--rev-range",
        default="HEAD~80..HEAD",
        help="提交区间（默认 HEAD~80..HEAD）；可写 A..B 或 A~N..B",
    )
    parser.add_argument(
        "--paths",
        nargs="+",
        default=list(DEFAULT_PATHS),
        help="要扫描的路径（默认 6 个共享文档）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument(
        "--allowlist",
        default=str(DEFAULT_ALLOWLIST),
        help="已定性事件表（JSON）；默认 docs/blob-revert-allowlist.json，"
             "传空串表示不使用",
    )
    args = parser.parse_args(argv)

    try:
        hits = find_hits(args.rev_range, list(args.paths))
        allow_entries = _load_allowlist(
            Path(args.allowlist) if args.allowlist else None)
    except (SystemExit, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    allowed_keys = {_allow_key(e["path"], e["source_commit"],
                               e["undone_commit"], e["restore_commit"])
                    for e in allow_entries}
    allowed = [h for h in hits if _allow_key(
        h["path"], h["source_commit"], h["undone_commit"],
        h["restore_commit"]) in allowed_keys]
    real = [h for h in hits if h not in allowed]
    used = {_allow_key(h["path"], h["source_commit"], h["undone_commit"],
                       h["restore_commit"]) for h in allowed}
    stale = [e for e in allow_entries
             if _allow_key(e["path"], e["source_commit"], e["undone_commit"],
                           e["restore_commit"]) not in used]

    if args.json:
        print(json.dumps(
            {"rev_range": args.rev_range, "hits": real, "allowed": allowed,
             "stale_allow": stale},
            ensure_ascii=False, indent=2))
    else:
        for h in real:
            print(f"REVERT {h['path']}")
            print(f"  写回提交 {h['restore_line']}")
            print(f"  被回退   {h['undone_line']}")
            print(f"  回到版本（来源）{h['source_commit']}")
        for h in allowed:
            print(f"ALLOWED {h['path']}（已定性事件，见放行表）")
            print(f"  写回提交 {h['restore_line']}")
        for e in stale:
            print(f"STALE_ALLOW {e['path']} {e['restore_commit'][:8]}"
                  "（本次区间未命中：区间外或历史已变，不改变退出码）")
        print(
            f"SUMMARY: range={args.rev_range} paths={len(args.paths)} "
            f"commits={len(_rev_list(args.rev_range))} hits={len(real)} "
            f"allowed={len(allowed)}"
        )
    return 1 if real else 0


if __name__ == "__main__":
    sys.exit(main())
