#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""扫描测试里「钉源码字面量」的脆断言（只读，不改测试）。

判据（用 AST，不用正则扫源码）：
  1. 先找「读源码文本」的变量：赋值右值里出现 ``.read_text()`` / ``open(...)`` /
     ``inspect.getsource(...)`` / 参数含 ``*.py`` 字面量的调用；对这类变量做
     传递闭包（``SRC.split(...)[1]``、``open(...) as f`` 后 ``f.read()`` 等）。
  2. 再找断言：``assert "字面量" in <源码变量>``、``assert re.search(...)``、
     ``<源码变量>.count("...")`` 等。命中的每一处就是一条「源码文本 pin」。
  3. 判定提示：pin 只证明「某段文字还在」，不证明行为；注释/换行/局部变量重命名
     都会让它误红（本仓已发生两次：test_u03_decoder_rule_copy、
     test_settings_convergence::test_satellite_tune_updates_control_panel）。

用法：
  python scripts/audit_source_text_pins.py            # 文本报表
  python scripts/audit_source_text_pins.py --json     # 机器可读
  python scripts/audit_source_text_pins.py --paths tests/foo.py tests/bar.py

退出码：0 扫描完成（与命中数量无关）；2 用法/解析错误。

限制（明说）：只看 `tests/` 下的 .py；动态拼装的源码文本（f-string 路径、
子进程读文件）可能漏检；本工具只标候选，最终判定需人读断言上下文。
"""
from __future__ import annotations

import argparse
import ast
import json
import logging
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Set

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEST_DIR = ROOT / "tests"

logger = logging.getLogger(__name__)

_READ_ATTRS = {"read_text", "getsource", "read", "read_bytes", "open"}
_REGEX_FUNCS = {"search", "match", "findall", "finditer", "fullmatch"}
#: pytest 的临时目录 fixture：由它们派生出的文件是**测试自己刚写的运行期数据**，
#: 读回来断言内容属于行为断言，不是「钉源码文本」。只认标准名；改名/包装的
#: fixture 检测不到 → 仍按源码 pin 计（保守，不放过真 pin）。
TMP_FIXTURES = {"tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory"}
TMP_TARGET = "<tmp>"


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _looks_like_source_load(call: ast.Call) -> bool:
    """只认「读文本」的调用；不再用「参数里有 .py 字面量」猜（会误抓数据表）。"""
    name = _call_name(call).lower()
    if name in _READ_ATTRS:
        return True
    return name in {"_read", "_read_text", "read_source", "load_source"}


def _names_in(node: ast.AST) -> Set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _load_target(call: ast.Call) -> str:
    """从调用参数里取被读文件的字面量路径（取不到返回 ""）。"""
    for node in ast.walk(call):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if value.endswith((".py", ".md", ".json", ".cpp", ".h", ".js")):
                return value
    return ""


_SCOPE_TYPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _iter_scope_nodes(scope: ast.AST) -> Iterable[ast.AST]:
    """遍历 scope 内的语句，但不进入嵌套作用域（函数/类/lambda）。"""
    stack: List[ast.AST] = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPE_TYPES) or isinstance(node, ast.Lambda):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _scope_lookup(tree: ast.AST) -> Dict[ast.AST, ast.AST]:
    parents: Dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _scope_params(scope: ast.AST) -> Set[str]:
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    args = scope.args
    names = {a.arg for a in list(args.args) + list(args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _scope_local_names(scope: ast.AST) -> Set[str]:
    """本作用域重新绑定的名字：参数 + 赋值/with 目标（不进入嵌套作用域）。"""
    names = _scope_params(scope)
    for node in _iter_scope_nodes(scope):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        elif isinstance(node, ast.With):
            for item in node.items:
                if item.optional_vars is not None:
                    names.update(
                        n.id for n in ast.walk(item.optional_vars)
                        if isinstance(n, ast.Name))
    return names


def _tmp_names_for_scope(scope: ast.AST, inherited: Set[str]) -> Set[str]:
    """本作用域里由 pytest 临时目录 fixture 派生的路径变量（含传递闭包）。

    只在本作用域内传播（不进入嵌套作用域）：`path = tmp_path / "x"` 之后
    `path.read_text()` 读的是测试自己刚写的临时文件。
    """
    names: Set[str] = set(inherited)
    changed = True
    while changed:
        changed = False
        for node in _iter_scope_nodes(scope):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if value is None:
                    continue
                ids = _names_in(value)
                if ids & TMP_FIXTURES or ids & names:
                    for target in targets:
                        for name in ast.walk(target):
                            if isinstance(name, ast.Name) and name.id not in names:
                                names.add(name.id)
                                changed = True
            elif isinstance(node, ast.With):
                for item in node.items:
                    if item.optional_vars is None:
                        continue
                    ids = _names_in(item.context_expr)
                    if ids & TMP_FIXTURES or ids & names:
                        for name in ast.walk(item.optional_vars):
                            if isinstance(name, ast.Name) and name.id not in names:
                                names.add(name.id)
                                changed = True
    return names


def _collect_source_vars(tree: ast.AST) -> Dict[ast.AST, Dict[str, str]]:
    """按词法作用域跟踪「读文本的变量」及其派生物。

    返回 {作用域节点: {变量名: 被读文件}}。旧实现按文件级变量名做传递闭包：
    任一函数里的 `raw = read_text()` 会污染所有函数里的同名 `raw`，把运行期
    值断言误判成「钉源码文本」（2026-11-06 实测 `notes[0]` 误报）。现在：
    * Module/FunctionDef/AsyncFunctionDef/ClassDef 各自一张表；
    * 参数与本作用域重新绑定的名字先遮蔽同名外层变量；
    * 嵌套函数继承外层函数与模块；类体不向方法继承（Python 语义如此）。
    """
    parents = _scope_lookup(tree)
    scopes = [n for n in ast.walk(tree) if isinstance(n, _SCOPE_TYPES)]
    maps: Dict[ast.AST, Dict[str, str]] = {}
    busy: Set[ast.AST] = set()

    def compute(scope: ast.AST) -> Dict[str, str]:
        if scope in maps:
            return maps[scope]
        if scope in busy:  # 语法上不应出现环，防御一下
            return {}
        busy.add(scope)
        chain: List[ast.AST] = []
        cur = parents.get(scope)
        while cur is not None:
            if isinstance(cur, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
                chain.append(cur)
            cur = parents.get(cur)
        tracked: Dict[str, str] = {}
        for ancestor in reversed(chain):
            tracked.update(compute(ancestor))
        for name in _scope_local_names(scope):
            tracked.pop(name, None)
        inherited_tmp: Set[str] = set()
        for ancestor in reversed(chain):
            inherited_tmp |= _tmp_names_for_scope(ancestor, set())
        tmp_names = _tmp_names_for_scope(scope, inherited_tmp)
        changed = True
        while changed:
            changed = False
            for node in _iter_scope_nodes(scope):
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets: Iterable[ast.AST]
                    if isinstance(node, ast.Assign):
                        targets = node.targets
                        value = node.value
                    else:
                        targets = [node.target]
                        value = node.value
                    if value is None:
                        continue
                    call = next(
                        (
                            n
                            for n in ast.walk(value)
                            if isinstance(n, ast.Call) and _looks_like_source_load(n)
                        ),
                        None,
                    )
                    derived = _names_in(value) & set(tracked)
                    if call is not None:
                        # 读的是 tmp_path 派生文件 → 运行期数据，不是源码文本
                        tmp_origin = bool(_names_in(value) & tmp_names)
                        target = TMP_TARGET if tmp_origin else _load_target(call)
                    elif derived:
                        inherited = [tracked[n] for n in derived]
                        target = TMP_TARGET if any(t == TMP_TARGET for t in inherited) else ""
                    else:
                        continue
                    for t in targets:
                        if isinstance(t, ast.Name) and t.id not in tracked:
                            tracked[t.id] = target
                            changed = True
                elif isinstance(node, ast.With):
                    for item in node.items:
                        if item.optional_vars is None:
                            continue
                        call = next(
                            (
                                n
                                for n in ast.walk(item.context_expr)
                                if isinstance(n, ast.Call) and _looks_like_source_load(n)
                            ),
                            None,
                        )
                        if call is None:
                            continue
                        target = (
                            TMP_TARGET
                            if _names_in(item.context_expr) & tmp_names
                            else _load_target(call)
                        )
                        for n in ast.walk(item.optional_vars):
                            if isinstance(n, ast.Name) and n.id not in tracked:
                                tracked[n.id] = target
                                changed = True
        maps[scope] = tracked
        busy.discard(scope)
        return tracked

    for scope in scopes:
        compute(scope)
    return maps


def _snippet(node: ast.AST) -> str:
    try:
        text = ast.get_source_segment(_SRC_OF[node], node) or ""
    except Exception as exc:  # noqa: BLE001 - 只用于展示
        # 取不到源码片段就返回空串（报告里显示「片段不可用」），异常只做留痕
        logger.debug("audit_source_text_pins 取源码片段失败（%s）: %s",
                     type(node).__name__, exc)
        return ""
    text = " ".join(text.split())
    return text[:160]


_SRC_OF: Dict[ast.AST, str] = {}


def _pipe_hits(test: ast.AST, tracked: Dict[str, str]) -> List[str]:
    """断言里出现对源码变量的文本比较 → 返回「钉的是什么」的片段。"""
    found: List[str] = []
    if isinstance(test, ast.UnaryOp):  # assert not (...)
        test = test.operand
    stack: List[ast.AST] = [test]
    while stack:
        node = stack.pop()
        stack.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.Compare):
            for op, comparator in zip(node.ops, node.comparators):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(comparator, ast.Name):
                    if comparator.id in tracked:
                        found.append(_snippet(node.left))
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _REGEX_FUNCS and node.args:
                if _names_in(node.args[0]) & set(tracked):
                    found.append(_snippet(node.args[0]))
            if isinstance(node.func, ast.Attribute) and node.func.attr == "count":
                if _names_in(node.func.value) & set(tracked):
                    found.append(_snippet(node))
    return found


_CODE_SUFFIX = (".py", ".cpp", ".h", ".js")
_DOC_SUFFIX = (".md", ".json", ".html")
_SOURCE_HINTS = ("src", "source", "body", "code", "helper", "text")


def _kind(target: str, matched: List[str]) -> str:
    """code = 钉源码文本；doc_or_data = 钉文档/数据；unknown = 无法判定。"""
    if target.endswith(_CODE_SUFFIX):
        return "code"
    if target.endswith(_DOC_SUFFIX):
        return "doc_or_data"
    joined = " ".join(matched).lower()
    if any(hint in joined for hint in _SOURCE_HINTS):
        return "code"
    return "unknown"


def scan_file(path: Path) -> List[dict]:
    try:
        # utf-8-sig：本仓部分测试文件带 BOM，ast.parse 会直接 SyntaxError
        source = path.read_text(encoding="utf-8-sig", errors="replace")
        tree = ast.parse(source)
    except (OSError, SyntaxError) as exc:
        return [{"path": str(path), "error": f"{exc.__class__.__name__}: {exc}"}]
    _SRC_OF.clear()
    for node in ast.walk(tree):
        _SRC_OF[node] = source

    scope_maps = _collect_source_vars(tree)
    if not any(scope_maps.values()):
        return []

    funcs = [
        (n.name, n.lineno, getattr(n, "end_lineno", n.lineno))
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]

    def _func_at(line: int) -> str:
        best = ("", -1)
        for name, start, end in funcs:
            if start <= line <= end and start > best[1]:
                best = (name, start)
        return best[0]

    scopes = [
        n for n in ast.walk(tree)
        if isinstance(n, _SCOPE_TYPES) and not isinstance(n, ast.Module)
    ]

    def _vars_at(line: int) -> Dict[str, str]:
        """断言所在的最内层作用域（函数/类体），否则模块级；不跨作用域借名。"""
        best: ast.AST = tree
        best_start = -1
        for scope in scopes:
            start = getattr(scope, "lineno", 0)
            end = getattr(scope, "end_lineno", start)
            if start <= line <= end and start > best_start:
                best, best_start = scope, start
        return scope_maps.get(best, {})

    hits: List[dict] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assert, ast.Expr)):
            continue
        if isinstance(node, ast.Assert):
            test = node.test
        else:
            test = node.value
            if not isinstance(test, ast.Call) or _call_name(test) not in {"ok", "fail"}:
                continue
        line = getattr(node, "lineno", 0)
        tracked = _vars_at(line)
        matched = _names_in(test) & set(tracked)
        if not matched:
            continue
        targets = {t for name in matched for t in [tracked[name]] if t}
        # origin=tmp：断言的是测试自己刚写到 tmp_path 下的运行期数据，
        # 不是被钉的源码文本；棘轮据此豁免，但工具仍逐条打印（不静默）。
        origin = "tmp" if targets and all(t == TMP_TARGET for t in targets) else "source"
        for snippet in _pipe_hits(test, tracked):
            hits.append(
                {
                    "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                    "line": getattr(node, "lineno", 0),
                    "func": _func_at(getattr(node, "lineno", 0)),
                    "source_vars": sorted(matched),
                    "origin": origin,
                    "target_file": sorted(targets)[0] if targets else "",
                    "kind": _kind(sorted(targets)[0] if targets else "", sorted(matched)),
                    "pinned": snippet,
                }
            )
    return hits


MANUAL_BEGIN = "<!-- manual:begin -->"
MANUAL_END = "<!-- manual:end -->"


def _write_report(path: Path, payload: dict, targets: List[Path]) -> None:
    """写 Markdown 清单；`manual:begin/end` 之间的判定段落原样保留。"""
    previous_manual = ""
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        if MANUAL_BEGIN in text and MANUAL_END in text:
            previous_manual = text.split(MANUAL_BEGIN, 1)[1].split(MANUAL_END, 1)[0]

    by_file: Dict[str, List[dict]] = {}
    for hit in payload["pins"]:
        by_file.setdefault(hit["path"], []).append(hit)

    lines: List[str] = [
        "# 测试里的「源码文本 pin」扫描清单",
        "",
        "> 自动段由 `python scripts/audit_source_text_pins.py --report "
        f"{path.as_posix().replace(str(ROOT) + '/', '')}` 生成；",
        "> manual 段（文件头部的判定）不会随重生成丢失。",
        "",
        MANUAL_BEGIN,
        previous_manual.strip() or "（人工判定段为空。判定规则见本次审计报告。）",
        MANUAL_END,
        "",
        "## 统计",
        "",
        f"- 扫描测试文件：{payload['scanned_files']}",
        f"- 命中：{payload['total_pins']} 处 / {payload['files_with_pins']} 个文件",
        f"- 类别：code {payload['kind_counts']['code']}、"
        f"doc_or_data {payload['kind_counts']['doc_or_data']}、"
        f"unknown {payload['kind_counts']['unknown']}",
        "",
        "## 按文件",
        "",
        "| 测试文件 | 处数 | 测试函数数 | 目标文件（Top3） |",
        "|---|---:|---:|---|",
    ]
    for file, hits in sorted(by_file.items(), key=lambda kv: -len(kv[1])):
        funcs = {h["func"] for h in hits}
        targets_top = sorted(
            {h["target_file"] for h in hits if h["target_file"]},
            key=lambda t: -sum(1 for h in hits if h["target_file"] == t),
        )[:3]
        lines.append(
            f"| `{file}` | {len(hits)} | {len(funcs)} | "
            f"{', '.join('`' + t + '`' for t in targets_top) or '（派生变量）'} |"
        )

    lines += [
        "",
        "## 逐条候选",
        "",
        "| # | 位置 | 测试函数 | 类别 | 目标 | 钉的片段 |",
        "|---:|---|---|---|---|---|",
    ]
    for index, hit in enumerate(payload["pins"], 1):
        snippet = hit["pinned"].replace("|", "\\|")
        lines.append(
            f"| {index} | `{hit['path']}:{hit['line']}` | `{hit['func']}` | "
            f"{hit['kind']} | `{hit['target_file'] or '-'}` | `{snippet}` |"
        )
    if payload["parse_errors"]:
        lines += ["", "## 解析失败（已跳过）", ""]
        for err in payload["parse_errors"]:
            lines.append(f"- `{err['path']}`：{err['error']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="扫描测试里的源码文本 pin")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--report", metavar="PATH", default=None,
                        help="写出 Markdown 清单（逐条候选 + 按文件统计）")
    parser.add_argument("--paths", nargs="*", default=None, help="只扫指定文件")
    args = parser.parse_args(argv)

    targets = (
        [Path(p) for p in args.paths]
        if args.paths
        else sorted(DEFAULT_TEST_DIR.rglob("*.py"))
    )
    all_hits: List[dict] = []
    errors: List[dict] = []
    for path in targets:
        for hit in scan_file(path):
            if "error" in hit:
                errors.append(hit)
            else:
                all_hits.append(hit)

    files = sorted({h["path"] for h in all_hits})
    kind_counts = {"code": 0, "doc_or_data": 0, "unknown": 0}
    for hit in all_hits:
        kind_counts[hit["kind"]] = kind_counts.get(hit["kind"], 0) + 1
    payload = {
        "root": str(ROOT),
        "scanned_files": len(targets),
        "files_with_pins": len(files),
        "total_pins": len(all_hits),
        "kind_counts": kind_counts,
        "files": files,
        "pins": all_hits,
        "parse_errors": errors,
        "limitations": [
            "只看 tests/ 下的 .py；动态拼装路径可能漏检",
            "命中=候选，是否保留需人读断言上下文",
        ],
    }
    if args.report:
        _write_report(Path(args.report), payload, targets)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"扫描 {len(targets)} 个测试文件；命中 {len(all_hits)} 处 / {len(files)} 个文件"
          f"（其中 {sum(1 for h in all_hits if h.get('origin') == 'tmp')} 处读的是 "
          "tmp_path 运行期数据，不计入源码 pin）")
    for hit in all_hits:
        tag = " [tmp]" if hit.get("origin") == "tmp" else ""
        print(f"  {hit['path']}:{hit['line']}{tag}  钉：{hit['pinned']}")
    if errors:
        print(f"\n解析失败 {len(errors)} 个文件（跳过，不猜测）：")
        for err in errors:
            print(f"  {err['path']}: {err['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
