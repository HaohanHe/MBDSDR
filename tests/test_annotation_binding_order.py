# SPDX-License-Identifier: MIT
"""注解前置绑定守卫：注解里用到的名字必须在 def 执行前就已绑定。

为什么需要（2026-11-28 实测）：``desktop/main_window.py`` 的
``_planetarium_overlay_pos(bar_rect: QRect)`` 写在全模块 Qt import 之前，
``mbdsdr_ai/lrpt_huffman.py`` 的 ``decode_meteor_scan(scan: MeteorScan)``
引用了本模块根本不存在（只在 ``lrpt_vcdu`` 里定义、且反向 import 本模块）
的名字。这两处在 **Python 3.14（PEP 649 惰性注解）下 import 完全正常**，
在 3.12/3.13 上 def 即求值 → ``NameError`` → 桌面主窗起不来、
``tests/`` 里 139 个 import main_window 的文件全部收集失败。
既有 ``test_main_window_import_smoke`` 抓不到：它靠真 import，
在 3.14 上恒绿。

所以本守卫**不 import 目标模块**，纯 AST 按顶层语句顺序判定，
与解释器版本无关。带 ``from __future__ import annotations``（PEP 563）的
模块注解一律不求值，属合法前向引用，整文件豁免（``lrpt_huffman`` 就是这类）。
两种合法出口：把绑定挪到 def 之前，
或把注解写成字符串前向引用（``"QRect"``）+ 需要时配 ``TYPE_CHECKING``。
"""
import ast
import builtins
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_BUILTINS = set(dir(builtins))
_SCAN_DIRS = ("desktop", "mbdsdr_ai", "scripts", "tools", "tests",
              "experiments")
_SKIP_DIRS = {".git", "__pycache__", "build", "node_modules", ".mypy_cache",
              ".pytest_cache", "gen"}


def _target_names(node):
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, (ast.Tuple, ast.List)):
        out = set()
        for elt in node.elts:
            out |= _target_names(elt)
        return out
    if isinstance(node, ast.Starred):
        return _target_names(node.value)
    return set()


def _bound_by(stmt):
    """一条语句在模块命名空间里绑定的名字（含 if/try/with 分支内的绑定）。"""
    out = set()
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        for alias in stmt.names:
            out.add((alias.asname or alias.name).split(".")[0])
    elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef,
                           ast.ClassDef)):
        out.add(stmt.name)
    elif isinstance(stmt, ast.Assign):
        for tgt in stmt.targets:
            out |= _target_names(tgt)
    elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        out |= _target_names(stmt.target)
    elif isinstance(stmt, (ast.For, ast.AsyncFor)):
        out |= _target_names(stmt.target)
    elif isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            if item.optional_vars is not None:
                out |= _target_names(item.optional_vars)
    elif isinstance(stmt, (ast.If, ast.Try, ast.While)):
        for sub in ast.walk(stmt):
            if isinstance(sub, (ast.Import, ast.ImportFrom, ast.Assign,
                                ast.AnnAssign, ast.FunctionDef,
                                ast.AsyncFunctionDef, ast.ClassDef)):
                out |= _bound_by(sub)
    return out


def _annotation_names(ann):
    """注解表达式里的裸名；字符串注解是显式前向引用，不算违规。"""
    if ann is None:
        return set()
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        return set()
    return {n.id for n in ast.walk(ann) if isinstance(n, ast.Name)}


def _function_defs(stmt):
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [stmt]
    if isinstance(stmt, ast.ClassDef):
        return [s for s in stmt.body
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return []


def _annotations_of(fn):
    names = set()
    args = fn.args
    for arg in (list(args.posonlyargs) + list(args.args) +
                list(args.kwonlyargs)):
        names |= _annotation_names(arg.annotation)
    if args.vararg is not None:
        names |= _annotation_names(args.vararg.annotation)
    if args.kwarg is not None:
        names |= _annotation_names(args.kwarg.annotation)
    names |= _annotation_names(fn.returns)
    return names


def _has_future_annotations(tree):
    """``from __future__ import annotations``（PEP 563）让注解全变字符串。

    这种模块在 3.12/3.13 上 def 时也不求值，前向引用合法，必须豁免——
    否则守卫会把 ``mbdsdr_ai/lrpt_huffman.py`` 这类文件误判成红。
    """
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            if any(a.name == "annotations" for a in stmt.names):
                return True
    return False


def scan_source(source, filename="<source>"):
    """返回 [(行号, 函数名, 未绑定的注解名)]，按出现顺序。"""
    tree = ast.parse(source, filename=filename)
    if _has_future_annotations(tree):
        return []
    hits = []
    bound = set()
    for stmt in tree.body:
        for fn in _function_defs(stmt):
            unbound = _annotations_of(fn) - bound - _BUILTINS
            for name in sorted(unbound):
                hits.append((fn.lineno, fn.name, name))
        bound |= _bound_by(stmt)
    return hits


def _python_files():
    files = []
    for name in sorted(os.listdir(_ROOT)):
        if name.endswith(".py"):
            files.append(os.path.join(_ROOT, name))
    for sub in _SCAN_DIRS:
        base = os.path.join(_ROOT, sub)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for name in sorted(filenames):
                if name.endswith(".py"):
                    files.append(os.path.join(dirpath, name))
    return files


@pytest.mark.parametrize("path", _python_files(),
                         ids=lambda p: os.path.relpath(p, _ROOT))
def test_annotations_bound_before_def(path):
    with open(path, "rb") as fh:
        source = fh.read()
    hits = scan_source(source, os.path.relpath(path, _ROOT))
    if not hits:
        return
    detail = "\n".join(
        f"  {os.path.relpath(path, _ROOT)}:{line} {fn}() 注解用了未绑定的 {name}"
        for line, fn, name in hits)
    raise AssertionError(
        "注解名在 def 执行前未绑定：Python 3.14 惰性注解下 import 不炸，"
        "3.12/3.13 上 def 即求值会 NameError（CI 跑 3.12）。\n"
        f"{detail}\n"
        "出口二选一：把绑定挪到 def 之前；或写成字符串前向引用"
        '（如 `bar_rect: "QRect"`），跨模块类型配 TYPE_CHECKING 导入。')


def test_guard_flags_forward_annotation_reference():
    """反证钉扎：守卫本身必须能抓到自己要防的形态，否则等于没有。"""
    bad = (
        "def f(rect: QRect) -> None:\n"
        "    return None\n"
        "\n"
        "from PySide6.QtCore import QRect\n"
    )
    hits = scan_source(bad)
    assert hits == [(1, "f", "QRect")], hits

    missing = (
        "def g(scan: MeteorScan) -> None:\n"
        "    return None\n"
    )
    assert scan_source(missing) == [(1, "g", "MeteorScan")]


def test_guard_accepts_quoted_and_bound_annotations():
    """两种合法出口都不许误报：字符串前向引用、以及绑定在 def 之前。"""
    quoted = (
        "from typing import TYPE_CHECKING\n"
        "\n"
        "if TYPE_CHECKING:\n"
        "    from .other import MeteorScan\n"
        "\n"
        'def g(scan: "MeteorScan") -> None:\n'
        "    return None\n"
    )
    assert scan_source(quoted) == []

    ordered = (
        "from PySide6.QtCore import QRect\n"
        "\n"
        "def f(rect: QRect) -> QRect:\n"
        "    return rect\n"
    )
    assert scan_source(ordered) == []


def test_guard_exempts_pep563_modules_but_not_others():
    """豁免必须精确到「真的有 __future__ annotations」，不许顺手全免。"""
    body = (
        "def f(rect: QRect) -> None:\n"
        "    return None\n"
        "\n"
        "from PySide6.QtCore import QRect\n"
    )
    lazy = "from __future__ import annotations\n\n" + body
    assert scan_source(lazy) == [], "PEP 563 模块的前向引用合法，不许误报"
    assert scan_source(body) == [(1, "f", "QRect")], \
        "同一个文件去掉 __future__ 就必须红：豁免不能吞掉真缺陷"
    partial = "from __future__ import division\n\n" + body
    assert scan_source(partial) == [(3, "f", "QRect")], \
        "别的 __future__ 特性不改注解求值时机，不许当成豁免"


def test_guard_covers_main_window_and_kernel():
    """覆盖面钉扎：主窗与内核包必须真的在扫描范围内，防止目录改名后空转。"""
    rel = {os.path.relpath(p, _ROOT).replace("\\", "/") for p in _python_files()}
    assert "desktop/main_window.py" in rel
    assert "mbdsdr_ai/lrpt_huffman.py" in rel
    assert len(rel) > 200, f"扫描面异常收窄：只有 {len(rel)} 个文件"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
