# SPDX-License-Identifier: MIT
"""参考机制表里的「自有路径:行号」引用必须能在现树里落地。

为什么需要这道门：2026-12-12 按现树复核 `docs/reference-mechanisms.md` 时发现
`mbdsdr_ai/device_watchdog.py` 早在 `a3a54a7b` 就搬到了 `desktop/device_watchdog.py`，
而表的 H2/H4/H5 三处仍指着旧路径与旧行号（`:51-186` 甚至超出了迁移后文件的 178 行）。
这种漂移不会让任何一条单测变红——但「照着参考表派活」的一轮会直接去读/改一个
不存在的文件，或者把已有实现当成缺失再写一遍（`docs/reference-mechanisms.md` §0
记的正是这次教训）。

口径（有意收窄，宁可少查也不误报）：
- 只认反引号里的 ``路径:行号`` / ``路径:行号-行号``，且路径以本仓目录前缀开头；
- 参考仓（`reference/stellarium/...`、`stellarium/...`、`sdrpp/...` 等）不在本仓，
  一律跳过——本文不冒充已核查上游行号；
- 省略路径的续写（如 ``：`:250-257` ``）无法定位到文件，跳过（本门不管这类）；
- 只查「文件在不在、行号超没超文件长度」，**不查那一行是不是真的写着结论**——
  语义正确性仍要靠四元组闸门与人工复核；
- 但**起始行是空行或只有闭括号**必须咬：2026-12-13 全量审计扫出 6 处这种引用
  （文件被重构后行号落到了 `}` 或空行），它们全都「文件存在、行号不越界」，
  上一条口径查不到，只能靠人肉逐条读——把这条变成机器判据，漂移才会当场红。

护栏本身要有反证与「非空」断言：只扫真树扫出空集也算绿，是无效护栏（本仓既有教训）。
"""
from __future__ import annotations

import os
import re
from typing import Iterable, List, Sequence, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DOC = os.path.join(_ROOT, "docs", "reference-mechanisms.md")

#: 属于本仓的目录前缀。参考仓目录（reference/、stellarium/、sdrpp/、gqrx/、gpredict/）
#: 刻意不在其中，避免把「没核过上游」写成「核过」。
_OWN_PREFIXES: Tuple[str, ...] = (
    "mbdsdr_ai/", "desktop/", "tests/", "scripts/", "mobile/", "spatial/",
    "web/", "tools/", "cpp/", "docs/",
)

_REF_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:py|kt|dart|cpp|h|hpp|json|md)):(\d+)(?:-(\d+))?`")

#: 起始行「没有内容」的形态：空行、只剩闭括号/围栏。引用落到这些行上，
#: 位置一定已经漂了（文件重构后行号没跟着走），而且「文件存在 + 行号不越界」
#: 那两条判据都查不出来。
_EMPTY_LINE_TOKENS = frozenset({
    "", "}", ")", "]", "});", "})", "};", "```",
})
#: 有效内容的最短长度：`x=1` 这类单语句也短，但 ≥4 才可能是被引用的那句。
_MIN_REF_LINE_CHARS = 4


def _own_refs(lines: Iterable[str]) -> List[Tuple[int, str, int, int]]:
    """抽出自有路径引用：``(文档行号, 仓库相对路径, 起始行, 结束行)``。"""
    out: List[Tuple[int, str, int, int]] = []
    for no, line in enumerate(lines, 1):
        for m in _REF_RE.finditer(line):
            path, lo, hi = m.group(1), int(m.group(2)), m.group(3)
            if not any(path.startswith(p) for p in _OWN_PREFIXES):
                continue
            out.append((no, path, lo, int(hi) if hi else lo))
    return out


def _file_lines(full_path: str) -> List[str]:
    with open(full_path, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines()


def _ref_problems(lines: Sequence[str], root: str) -> List[Tuple[int, str, str]]:
    """返回 ``(文档行号, 引用原文片段, 原因)``；空表 = 全部落地。"""
    problems: List[Tuple[int, str, str]] = []
    cache: dict = {}
    for doc_no, path, lo, hi in _own_refs(lines):
        full = os.path.join(root, path.replace("/", os.sep))
        if not os.path.exists(full):
            problems.append((doc_no, f"{path}:{lo}", "文件不存在（模块可能已搬迁/改名）"))
            continue
        if full not in cache:
            cache[full] = _file_lines(full)
        target = cache[full]
        if max(lo, hi) > len(target):
            problems.append(
                (doc_no, f"{path}:{max(lo, hi)}", f"行号超出文件长度（{len(target)} 行）"))
            continue
        text = target[lo - 1].strip()
        if text in _EMPTY_LINE_TOKENS or len(text) < _MIN_REF_LINE_CHARS:
            problems.append(
                (doc_no, f"{path}:{lo}",
                 f"起始行是空行/闭括号（{text!r}），行号多半已漂移"))
    return problems


def _read(path: str) -> List[str]:
    with open(path, encoding="utf-8") as fh:
        return fh.read().splitlines()


def test_reference_mechanisms_doc_refs_are_resolvable():
    """真文档里的每一处自有路径引用都能在现树找到、行号不越界。"""
    lines = _read(_DOC)
    problems = _ref_problems(lines, _ROOT)
    assert not problems, "参考机制表引用了不存在的路径/越界行号：\n" + "\n".join(
        f"  docs/reference-mechanisms.md:{n} {ref} → {why}"
        for n, ref, why in problems)


def test_reference_mechanisms_doc_refs_are_not_a_empty_scan():
    """非空断言：解析器真的抓到了引用，否则上一条是「扫空集也算绿」。"""
    refs = _own_refs(_read(_DOC))
    assert len(refs) >= 100, f"只解析到 {len(refs)} 处引用，解析口径可能失效"
    # 覆盖面抽查：天空侧、频谱侧、设备侧各至少一处，防止前缀表被改窄后静默漏扫。
    paths = {p for _n, p, _lo, _hi in refs}
    assert any(p.startswith("mbdsdr_ai/") for p in paths), paths
    assert any(p.startswith("desktop/") for p in paths), paths
    assert any(p.startswith("tests/") for p in paths), paths


def test_counterproof_scanner_bites_missing_file_out_of_range_and_stale_anchor(tmp_path):
    """反证：文件缺失、行号越界、起始行空行/闭括号必须各咬一处；
    参考仓路径与无路径续写不许误报。"""
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "exists.py").write_text(
        "def real_thing():\n    return 1\n\n\n}\n", encoding="utf-8")
    doc = tmp_path / "doc.md"
    doc.write_text(
        "\n".join([
            "| 1 | `desktop/exists.py:1`（正常引用） |",
            "| 2 | `desktop/gone.py:3`（模块已搬走） |",
            "| 3 | `desktop/exists.py:99`（行号越界） |",
            "| 4 | `stellarium/src/core/StelCore.cpp:537-551`（参考仓，跳过） |",
            "| 5 | 续写 `:250-257` 没有路径（跳过） |",
            "| 6 | `desktop/exists.py:3`（起始行是空行，重构后没重定位） |",
            "| 7 | `desktop/exists.py:5`（起始行只剩闭括号） |",
        ]),
        encoding="utf-8")

    problems = _ref_problems(_read(str(doc)), str(tmp_path))

    assert [p[1] for p in problems] == [
        "desktop/gone.py:3",
        "desktop/exists.py:99",
        "desktop/exists.py:3",
        "desktop/exists.py:5",
    ]
    assert problems[0][2].startswith("文件不存在")
    assert problems[1][2].startswith("行号超出文件长度")
    assert problems[2][2].startswith("起始行是空行")
    assert problems[3][2].startswith("起始行是空行")
