# SPDX-License-Identifier: MIT
"""活文档里的 ``路径:行号`` 引用，起点不许落到空行/闭括号上。

为什么需要这道门：`scripts/verify_claims.py` 只校验**带基准 hash 的断言行**
（四元组）；配合说明、表格、复核记录里大量 ``路径:行号`` 引用没人查。
2026-12-13 对 8 份活文档做了首轮人工审计：363 处引用里 12 处起点已经落到
空行或 `}` 上（文件本身在、行号也没越界，所以旧判据一条都咬不到），
逐条按符号重定位后复跑为 0。本门把同一判据固化成机器检查（范围后来扩到
10 份：加入 `hw-acceptance.md` 与 `doppler-compensation.md`）。

口径（有意收窄）：
- 只认反引号里的 ``路径:行号`` / ``路径:行号-行号``，路径以本仓目录前缀开头；
- 只查**起始行**有没有内容：空行、只剩 `}`/`)`/`]`/围栏、短于 4 字符即判漂移；
- **不查结束行**：区间止于函数之间的空行是正常写法，查了就是专门制造误报；
- **不查语义**：起点有内容不等于「那一行说的就是文档声称的事」，语义仍靠人读；
- 历史陈述豁免：`docs/evidence-standard.md` 里有一句「`6ed9ee7d` 的
  `sdr_backend.py:111` 当时是空行」，行号指历史提交而非现树，按
  `(文档, 引用片段, 该行必含的标记)` 三元组白名单放行，并要求文档行里确实
  出现「当时」二字——白名单不能靠改数字扩。
"""
from __future__ import annotations

import os
import re
from typing import Iterable, List, Sequence, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 盯住的活文档（会被照着重构的账本/清单）。历史审计文档不在此列：
#: 它们记录的是当时的现场，不该按今树改写。
LIVING_DOCS: Tuple[str, ...] = (
    "docs/reference-mechanisms.md",
    "docs/packaging.md",
    "docs/limitations-register.md",
    "docs/parameter-unification.md",
    "docs/settings-inventory.md",
    "docs/evidence-standard.md",
    "docs/design-basis.md",
    "docs/known-red-register.md",
    "docs/hw-acceptance.md",
    "docs/doppler-compensation.md",
)

_OWN_PREFIXES: Tuple[str, ...] = (
    "mbdsdr_ai/", "desktop/", "tests/", "scripts/", "mobile/", "spatial/",
    "web/", "tools/", "cpp/", "docs/",
)

_REF_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:py|kt|dart|cpp|h|hpp|json|md)):(\d+)(?:-(\d+))?`")

#: 「这一行没有内容」的形态。
_EMPTY_LINE_TOKENS = frozenset({
    "", "}", ")", "]", "});", "})", "};", "```",
})
_MIN_REF_LINE_CHARS = 4

#: (活文档, 引用片段, 文档行里必须同时出现的标记)。
#: 只放「行号有意指向历史提交」的陈述，且要求文档行自己写明「当时」。
_HISTORICAL_ALLOW: Tuple[Tuple[str, str, str], ...] = (
    ("docs/evidence-standard.md", "mbdsdr_ai/sdr_backend.py:111", "当时"),
)


def _read(path: str) -> List[str]:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def _own_refs(lines: Iterable[str]) -> List[Tuple[int, str, int]]:
    """抽出 ``(文档行号, 仓库相对路径, 起始行)``。"""
    out: List[Tuple[int, str, int]] = []
    for no, line in enumerate(lines, 1):
        for m in _REF_RE.finditer(line):
            path, lo = m.group(1), int(m.group(2))
            if not any(path.startswith(p) for p in _OWN_PREFIXES):
                continue
            out.append((no, path, lo))
    return out


def _allowed(doc: str, ref: str, doc_line: str, allow) -> bool:
    return any(
        doc == allow_doc and ref == allow_ref and marker in doc_line
        for allow_doc, allow_ref, marker in allow
    )


def _problems(docs: Sequence[str], root: str,
              allow=_HISTORICAL_ALLOW) -> List[Tuple[str, int, str, str]]:
    """返回 ``(文档, 文档行号, 引用片段, 原因)``；空表 = 全部落地。"""
    out: List[Tuple[str, int, str, str]] = []
    cache: dict = {}
    for doc in docs:
        full_doc = os.path.join(root, doc.replace("/", os.sep))
        if not os.path.exists(full_doc):
            continue
        doc_lines = _read(full_doc)
        for doc_no, path, lo in _own_refs(doc_lines):
            ref = f"{path}:{lo}"
            doc_line = doc_lines[doc_no - 1]
            full = os.path.join(root, path.replace("/", os.sep))
            if not os.path.exists(full):
                out.append((doc, doc_no, ref, "文件不存在（模块可能已搬迁/改名）"))
                continue
            if full not in cache:
                cache[full] = _read(full)
            target = cache[full]
            if lo > len(target):
                out.append((doc, doc_no, ref, f"行号超出文件长度（{len(target)} 行）"))
                continue
            text = target[lo - 1].strip()
            if text in _EMPTY_LINE_TOKENS or len(text) < _MIN_REF_LINE_CHARS:
                if _allowed(doc, ref, doc_line, allow):
                    continue
                out.append((doc, doc_no, ref,
                            f"起始行是空行/闭括号（{text!r}），行号多半已漂移"))
    return out


def test_living_docs_prose_refs_point_at_content():
    """真文档：8 份活文档的每处 ``路径:行号`` 起点都有内容、文件都在。"""
    problems = _problems(LIVING_DOCS, _ROOT)
    assert not problems, "活文档 prose 行号引用漂移：\n" + "\n".join(
        f"  {doc}:{no} {ref} → {why}" for doc, no, ref, why in problems)


def test_scan_is_not_empty():
    """非空断言：解析器真抓到了引用，否则上一条是「扫空集也算绿」。"""
    refs: List[Tuple[str, int, str, int]] = []
    for doc in LIVING_DOCS:
        lines = _read(os.path.join(_ROOT, doc.replace("/", os.sep)))
        refs.extend((doc, no, path, lo) for no, path, lo in _own_refs(lines))
    assert len(refs) >= 300, f"只解析到 {len(refs)} 处引用，解析口径可能失效"
    dirs = {path.split("/")[0] for _d, _n, path, _l in refs}
    for need in ("desktop", "mbdsdr_ai", "mobile", "docs"):
        assert need in dirs, (need, dirs)


def test_counterproof_bites_blank_brace_missing_and_out_of_range(tmp_path):
    """反证：空行起点、闭括号起点、缺文件、越界必须各咬一处；
    历史陈述白名单必须放行，且标志词缺失时不许放行。"""
    (tmp_path / "desktop").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "mbdsdr_ai").mkdir()
    (tmp_path / "desktop" / "mod.py").write_text(
        "def real():\n    return 1\n\n\n}\n", encoding="utf-8")
    (tmp_path / "mbdsdr_ai" / "sdr_backend.py").write_text(
        "x = 1\n\n\ny = 2\n", encoding="utf-8")

    doc = tmp_path / "docs" / "living.md"
    doc.write_text(
        "\n".join([
            "| 1 | `desktop/mod.py:1`（正常） |",
            "| 2 | `desktop/gone.py:3`（缺文件） |",
            "| 3 | `desktop/mod.py:99`（越界） |",
            "| 4 | `desktop/mod.py:3`（空行起点） |",
            "| 5 | `desktop/mod.py:5`（闭括号起点） |",
        ]),
        encoding="utf-8")

    allow = (("docs/evidence-standard.md", "mbdsdr_ai/sdr_backend.py:2", "当时"),)
    ev = tmp_path / "docs" / "evidence-standard.md"
    ev.write_text("`mbdsdr_ai/sdr_backend.py:2` 当时是空行\n", encoding="utf-8")

    problems = _problems(["docs/living.md", "docs/evidence-standard.md"],
                         str(tmp_path), allow=allow)
    refs = [(p[0], p[2]) for p in problems]

    assert ("docs/living.md", "desktop/gone.py:3") in refs
    assert ("docs/living.md", "desktop/mod.py:99") in refs
    assert ("docs/living.md", "desktop/mod.py:3") in refs
    assert ("docs/living.md", "desktop/mod.py:5") in refs
    # 白名单文档：命中且写了「当时」，放行、不产生问题
    assert not any(doc == "docs/evidence-standard.md" for doc, _ref in refs)

    # 标志词缺失 → 白名单失效，必须报
    ev.write_text("`mbdsdr_ai/sdr_backend.py:2` 是空行\n", encoding="utf-8")
    problems2 = _problems(["docs/evidence-standard.md"], str(tmp_path), allow=allow)
    assert [p[2] for p in problems2] == ["mbdsdr_ai/sdr_backend.py:2"]
