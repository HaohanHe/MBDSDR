# SPDX-License-Identifier: MIT
"""静默覆盖门禁：同一作用域的重名定义、同一 dict 字面量里的重复键。

两类「不报错就丢东西」的形态：

A. **同作用域重名定义**：模块顶层或类体里**无条件**出现两个同名 `def`/`class`
   ——后者静默顶掉前者，前者成为永远调不到的死代码。
   有意同名必须豁免：`@property` + `@x.setter` 的访问器对。
B. **同一 dict 字面量重复字符串键**——后值覆盖前值，前一条永远读不到。
C. **类属性是可变字面量、又被实例方法就地改**——本以为是「每个实例一份」，
   其实整类共用一份：前一个实例 append 进去的东西会出现在后一个实例里。
   `__init__` 里 `self.X = []` 不算（那是每实例一份），只读查表也不算。

2026-12-15 实测（B 的第一个真命中）：`scripts/tool_availability_audit.py` 的
`_SPECIAL_ARGS` 把 `ft8_unpack_message` 写了两遍——`{"bits": []}` 与
`{"bits": _bits(77)}`。前者是死条目，旁注却写着「由 ft8_encode 产物回填」；
真正的回填走的是另一个 dict（`_run_pipeline` 的 `results`）。死条目 + 错注释
一起让人以为这里有条回填链。

只扫**无条件**语句：`if/else` 两路各定义一次是正常写法（平台/版本分支），
`try/except ImportError` 的降级定义同理，都不报。

运行：
    python -m pytest tests/test_silent_override_guard.py -q
"""
from __future__ import annotations

import ast
import logging
import os
import subprocess

_log = logging.getLogger(__name__)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 产品面与测试面都在扫的范围内；其它目录（构建产物、vendor）不扫。
_SCAN_ROOTS = ("mbdsdr_ai/", "desktop/", "web/", "core/", "scripts/", "tests/")

#: 属性访问器：`@x.setter` / `@x.getter` / `@x.deleter` 与 getter 同名是有意的。
_ACCESSOR_DECOS = frozenset({"setter", "getter", "deleter"})

#: 就地修改可变对象的常用方法名（用于识别「改类属性」这一形态）。
_MUTATORS = frozenset({
    "append", "extend", "add", "update", "insert", "pop", "remove",
    "discard", "clear", "setdefault", "popitem", "sort", "reverse",
})

_BRANCHY = (ast.If, ast.Try, ast.For, ast.While, ast.With, ast.AsyncWith) + (
    (ast.Match,) if hasattr(ast, "Match") else ())


def _tracked_py_files() -> list[str]:
    """git tracked 的 .py（相对路径，正斜杠）；非 git 环境退化为空。"""
    try:
        out = subprocess.run(["git", "-C", _ROOT, "ls-files", "*.py"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="ignore", timeout=120).stdout
    except Exception as exc:
        _log.debug("git ls-files 取不到 tracked 清单: %s", exc)
        return []
    return [f for f in out.split("\n")
            if f and f.startswith(_SCAN_ROOTS)]


def _parse_all() -> dict[str, ast.Module]:
    """解析全部 tracked .py；结果进程内缓存（两处用例共用一次解析）。"""
    global _TREES
    if _TREES is None:
        trees: dict[str, ast.Module] = {}
        for rel in _tracked_py_files():
            path = os.path.join(_ROOT, rel.replace("/", os.sep))
            try:
                with open(path, encoding="utf-8-sig") as f:
                    trees[rel] = ast.parse(f.read(), filename=path)
            except (OSError, SyntaxError) as exc:
                _log.debug("跳过无法解析的 %s: %s", rel, exc)
        _TREES = trees
    return _TREES


_TREES: dict[str, ast.Module] | None = None


def _flat(nodes):
    """只要无条件语句（分支/循环/with/try 里的定义不算重复）。"""
    return [n for n in nodes if not isinstance(n, _BRANCHY)]


def _is_accessor(node) -> bool:
    for deco in getattr(node, "decorator_list", ()):
        if isinstance(deco, ast.Attribute) and deco.attr in _ACCESSOR_DECOS:
            return True
    return False


def _dup_definitions(body) -> list[tuple[str, int, int]]:
    """返回 [(名字, 首次行号, 重复行号)]；访问器对与分支内定义不计。"""
    seen: dict[str, int] = {}
    out: list[tuple[str, int, int]] = []
    for node in _flat(body):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
            continue
        if _is_accessor(node):
            continue
        if node.name in seen:
            out.append((node.name, seen[node.name], node.lineno))
        seen[node.name] = node.lineno
    return out


def _dup_dict_keys(tree: ast.Module) -> list[tuple[str, int, int]]:
    """返回 [(键, 首次行号, 重复行号)]；只认字符串键，`**` 展开跳过。"""
    out: list[tuple[str, int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        seen: dict[str, int] = {}
        for key in node.keys:
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            if key.value in seen:
                out.append((key.value, seen[key.value], key.lineno))
            seen[key.value] = key.lineno
    return out


def _mutable_literal(node) -> bool:
    if isinstance(node, (ast.List, ast.Dict, ast.Set, ast.ListComp)):
        return True
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in {"list", "dict", "set"})


def _shared_state_mutations(cls: ast.ClassDef) -> list[tuple[str, int, str, int]]:
    """类体里的可变字面量被 `self.X.改()` / `self.X[...] = ` 就地改。

    返回 [(属性名, 声明行, 方法名, 使用行)]。只读用法（当常量表查表）不算。
    `__init__` 里 `self.X = []` 属于每实例一份，也不是这一类——它压根不在
    类体里的可变字面量清单里。
    """
    attrs: dict[str, int] = {}
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and _mutable_literal(stmt.value):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    attrs[target.id] = stmt.lineno
        elif (isinstance(stmt, ast.AnnAssign) and stmt.value is not None
              and isinstance(stmt.target, ast.Name)
              and _mutable_literal(stmt.value)):
            attrs[stmt.target.id] = stmt.lineno
    if not attrs:
        return []
    out: list[tuple[str, int, str, int]] = []
    for fn in ast.walk(cls):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in _MUTATORS
                    and isinstance(node.func.value, ast.Attribute)
                    and isinstance(node.func.value.value, ast.Name)
                    and node.func.value.value.id == "self"
                    and node.func.value.attr in attrs):
                name = node.func.value.attr
                out.append((name, attrs[name], fn.name, node.lineno))
            elif (isinstance(node, ast.Assign) and len(node.targets) == 1
                  and isinstance(node.targets[0], ast.Subscript)
                  and isinstance(node.targets[0].value, ast.Attribute)
                  and isinstance(node.targets[0].value.value, ast.Name)
                  and node.targets[0].value.value.id == "self"
                  and node.targets[0].value.attr in attrs):
                name = node.targets[0].value.attr
                out.append((name, attrs[name], fn.name, node.lineno))
    return out


def test_no_class_level_mutable_state_mutated_per_instance():
    """类属性是可变字面量、又被实例方法就地改：全类共用，不是每实例一份。"""
    hits: list[str] = []
    for rel, tree in _parse_all().items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for name, decl, fn, use in _shared_state_mutations(node):
                hits.append(f"{rel}:{use} {node.name}.{name} 声明于 :{decl}"
                            f"，被 {fn}() 就地改")
    assert not hits, ("类属性可变且被实例改写（跨实例共享状态）:\n"
                      + "\n".join(hits[:20]))


def test_no_duplicate_top_level_or_class_definitions():
    hits: list[str] = []
    for rel, tree in _parse_all().items():
        for name, first, second in _dup_definitions(tree.body):
            hits.append(f"{rel}:{second} 顶层 {name!r} 与 :{first} 重名")
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for name, first, second in _dup_definitions(node.body):
                    hits.append(f"{rel}:{second} {node.name}.{name} 与 :{first} 重名")
    assert not hits, "同名定义静默覆盖（后者顶掉前者）:\n" + "\n".join(hits[:20])


def test_no_duplicate_string_keys_in_dict_literals():
    hits: list[str] = []
    for rel, tree in _parse_all().items():
        for key, first, second in _dup_dict_keys(tree):
            hits.append(f"{rel}:{second} 键 {key!r} 与 :{first} 重复")
    assert not hits, "dict 字面量重复键（前一条永远读不到）:\n" + "\n".join(hits[:20])


# ---------------------------------------------------------------- 门禁自检（反证）

_SRC_ACCESSOR_PAIR = """
class C:
    @property
    def timeout(self):
        return self._t

    @timeout.setter
    def timeout(self, value):
        self._t = value
"""

_SRC_BRANCHED = """
import sys

if sys.platform == "win32":
    def _open():
        return 1
else:
    def _open():
        return 2
"""

_SRC_DUP_DEF = """
def probe():
    return 1

def probe():
    return 2
"""

_SRC_DUP_KEY = """
CONF = {
    "a": 1,
    "b": 2,
    "a": 3,
}
"""


def test_guard_ignores_intentional_same_name():
    """访问器对与平台分支是**有意同名**，不许被误报。"""
    tree = ast.parse(_SRC_ACCESSOR_PAIR)
    assert _dup_definitions(tree.body[0].body) == []
    tree = ast.parse(_SRC_BRANCHED)
    assert _dup_definitions(tree.body) == []


def test_guard_flags_duplicate_def_and_key():
    """真重复必须红：否则本门禁只是走个过场。"""
    tree = ast.parse(_SRC_DUP_DEF)
    assert [h[0] for h in _dup_definitions(tree.body)] == ["probe"]
    tree = ast.parse(_SRC_DUP_KEY)
    assert [h[0] for h in _dup_dict_keys(tree)] == ["a"]


_SRC_SHARED_STATE = """
class Worker:
    joins = []

    def join(self, timeout=None):
        self.joins.append(timeout)

    def counters(self):
        self.joins[0] = 1
"""

_SRC_PER_INSTANCE_STATE = """
class Worker:
    LIMITS = {"max": 3}

    def __init__(self, n):
        self.limits = {}
        self.n = n

    def note(self, key):
        self.limits[key] = self.n

    def ceiling(self):
        return self.LIMITS["max"]
"""


def test_guard_flags_shared_class_state_but_not_per_instance():
    """类属性可变 + 实例方法就地改 → 红；`__init__` 建实例属性、只读查表 → 不红。"""
    tree = ast.parse(_SRC_SHARED_STATE)
    hits = _shared_state_mutations(tree.body[0])
    assert [h[0] for h in hits] == ["joins", "joins"], hits
    assert {h[2] for h in hits} == {"join", "counters"}
    tree = ast.parse(_SRC_PER_INSTANCE_STATE)
    assert _shared_state_mutations(tree.body[0]) == []
