# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""导入身份守卫：desktop.* 包名白名单 + themes 全局复位生效。

两条都便宜：

1. `MainWindow()` 起完之后，`sys.modules` 里 `desktop.*` 的键集合必须等于
   白名单。多一个就是新增了一个包式导入点 —— 先确认它有没有可变全局状态，
   有就是两个真值源（`themes` 就是这么裂的，见 docs/pending-patches/
   2026-11-11-themes-dual-instance.md）。
2. `themes` 的三个进程级全局在每个用例起点必须是干净的。复位由
   `tests/conftest.py::_restore_font_scale_globals`（autouse）负责；
   这里断言它真的生效，顺带把"谁会把状态留在进程里"钉成可执行事实。
"""
import logging
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_log = logging.getLogger(__name__)


@pytest.fixture(scope="module")
def qtapp():
    """QWidget 必须先有 QApplication，否则 Qt 直接 abort（0xC0000409）。"""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


#: 允许出现在 sys.modules 里的 desktop 包名键。
#:   desktop           —— 包垫片本身（config_schema / shortcuts 的硬包导入会拉起）
#:   desktop.constants —— config_schema 优先从包名取常量（无状态，两份无害）
#:   desktop.themes    —— themes 的 sys.modules 别名（commit 6c1064b1）
#:   desktop.satellite_reception —— 无 Qt/无模块级可变状态的任务控制器；
#:                                  与裸模块名互为别名，避免两个类对象。
ALLOWED_DESKTOP_PACKAGE_KEYS = frozenset({
    "desktop",
    "desktop.constants",
    "desktop.themes",
    "desktop.satellite_reception",
})


class _Screen:
    """只实现 fit_scale_to_screen 用得到的接口，避免依赖真实显示器。"""

    def availableGeometry(self):
        from PySide6.QtCore import QRect
        return QRect(0, 0, 800, 800)


class _FakeWindow:
    right_tab = None

    def screen(self):
        return _Screen()

    def ensurePolished(self):
        pass

    def layout(self):
        return None

    def minimumSizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(1200, 800)


def _desktop_package_keys():
    return {k for k in sys.modules if k == "desktop" or k.startswith("desktop.")}


def test_desktop_package_import_whitelist(qtapp, isolated_profile):
    """构造一次 MainWindow 新增的 desktop.* 包名键，必须全部落在白名单里。

    只看「本次构造新增」而不是「当前全量键集合」：sys.modules 是进程级的，
    全量跑时别的测试文件先 ``import desktop.main_window`` 就会留下
    ``desktop.main_window``（实测与 ``test_desktop_panels`` 同跑即命中），
    严格等于白名单会把别人的导入记到这次构造头上，单跑绿、全量红。
    干净进程（构造前一个 desktop.* 都没有）仍按「等于白名单」严格校验，
    这样白名单本身漂了也会红。
    """
    from PySide6.QtCore import Qt

    import main_window as mw

    before = _desktop_package_keys()
    win = mw.MainWindow()
    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    try:
        after = _desktop_package_keys()
    finally:
        try:
            win._teardown_connection()
        except Exception as exc:  # noqa: BLE001 - 拆线失败不影响断言
            _log.debug("用例收尾拆连接失败（不影响断言结论）: %s", exc)

    extra = sorted((after - before) - ALLOWED_DESKTOP_PACKAGE_KEYS)
    assert not extra, (
        "新增了 desktop 包式导入点，先确认是否会造成双实例：\n"
        f"  多出：{extra}\n"
        f"  白名单：{sorted(ALLOWED_DESKTOP_PACKAGE_KEYS)}\n"
        "判据：该模块有没有字典/集合/缓存这类可变全局；有，两份副本就是两个真值源。"
    )
    if not before:
        missing = sorted(ALLOWED_DESKTOP_PACKAGE_KEYS - after)
        assert not missing, (
            f"干净进程里构造 MainWindow 后，包名键比白名单少：{missing}\n"
            "若是有意改导入方式，请同步更新白名单与本说明。"
        )


def test_satellite_reception_package_and_bare_names_share_class():
    import satellite_reception as bare
    from desktop import satellite_reception as packaged

    assert bare is packaged
    assert bare.SatelliteReceptionController is \
        packaged.SatelliteReceptionController


def test_font_scale_globals_start_pristine():
    """每个用例起点，themes 的三个全局必须是平台默认（无降档、无提示）。"""
    import themes

    assert themes._FONT_SCALE_OVERRIDE is None, (
        "上一个用例把降档倍率留在进程里了；conftest 的 autouse 复位没生效。")
    assert themes._FONT_SCALE_NOTE is None, (
        "上一个用例把降档提示留在进程里了；conftest 的 autouse 复位没生效。")
    assert themes._PLATFORM_FONT_PT is None, (
        "平台字号被前序用例缓存成固定值了；conftest 的 autouse 复位没生效。")


def test_fit_scale_writes_process_wide_state(monkeypatch):
    """fit_scale_to_screen 改的是模块级全局（这正是需要复位的原因）。

    故意不复位：下一个用例（无论顺序）必须仍看到干净状态。这一条是
    conftest 复位的证据来源，不是产品行为断言。
    """
    import themes

    monkeypatch.setattr(themes, "_platform_font_pt", lambda: 15.0)
    chosen = themes.fit_scale_to_screen(_FakeWindow())

    assert chosen < 1.5, "800px 屏宽放不下 150%，应降档"
    assert themes.font_scale_note(), "降档必须写出说明"


# ---------------------------------------------------------------------------
# 导入标的存在性守卫：私有名被删除后，调用点不能靠 `except` 静默变成「永远空」
#
# 2026-12-13 实测事故：`orbit._network_disabled` 在「原语下沉 + 改调用点」
# 批次里删掉，但 `sky_resolver` 与 `sky_weather` 两处调用点漏改；
# `from .orbit import _network_disabled` 抛的 ImportError 被各自 except 吞掉，
# 结果是「可见卫星」清单长期恒空、天气离线门恒 False。
# 这条守卫把「导入的私有名必须在目标模块里真的存在」变成可执行事实。
# ---------------------------------------------------------------------------
def _iter_py_files():
    for base in ("mbdsdr_ai", "desktop", "tests"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(_ROOT, base)):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if fn.endswith(".py"):
                    yield os.path.join(dirpath, fn)


def _private_imports(path):
    """产出 (行号, 目标模块名, 私有名列表)。只收私有名（单下划线开头）。"""
    import ast

    src = open(path, encoding="utf-8-sig").read()
    tree = ast.parse(src)
    rel = os.path.relpath(path, _ROOT).replace("\\", "/")
    parts = rel[:-3].split("/")
    pkg_parts = parts[:-1]          # 文件所在包（__init__.py 也落在这里）
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        names = [a.name for a in node.names
                 if a.name.startswith("_") and not a.name.startswith("__")]
        if not names:
            continue
        if node.level == 0:
            mod_name = node.module or ""
            if not mod_name.startswith("mbdsdr_ai"):
                continue
        else:
            base_parts = pkg_parts[: len(pkg_parts) - (node.level - 1)]
            mod_parts = base_parts + ((node.module or "").split(".") if node.module else [])
            mod_name = ".".join(mod_parts)
        yield node.lineno, mod_name, names, rel


def test_private_import_targets_exist():
    """`from <mod> import _name` 的目标模块必须真有该私有名。

    解析不了的目标模块（缺第三方依赖等环境问题）跳过并计数，不算通过：
    守卫只对「模块能导入、名字却没有」这种确定的死导入判红。
    """
    import importlib

    missing = []
    skipped = []
    checked = 0
    for path in _iter_py_files():
        for lineno, mod_name, names, rel in _private_imports(path):
            try:
                mod = importlib.import_module(mod_name)
            except Exception as exc:  # noqa: BLE001 - 环境缺依赖时跳过，不算绿
                _log.debug("私有导入点 %s 的目标模块 %s 导入失败，按环境缺依赖跳过: %s",
                           rel, mod_name, exc)
                skipped.append((rel, lineno, mod_name, type(exc).__name__))
                continue
            checked += 1
            gone = [n for n in names if not hasattr(mod, n)]
            if gone:
                missing.append((rel, lineno, mod_name, gone))

    assert not missing, (
        "存在死导入（私有名已删但调用点没改），运行时会抛 ImportError 并被"
        "调用方的 except 吞掉，把整条功能变成「永远空 / 永远 False」：\n"
        + "\n".join(f"  {rel}:{lineno}  from {mod} import {names}"
                    for rel, lineno, mod, names in missing)
        + f"\n（已核对 {checked} 条；因环境缺依赖跳过 {len(skipped)} 条）"
    )
    assert checked > 50, (
        f"只核对到 {checked} 条私有名导入，守卫没真正扫到代码——"
        "若是目录结构变了，请同步更新 _iter_py_files 的 base 列表")


# ---------------------------------------------------------------------------
# 顶层重名定义守卫：后一份会静默遮蔽前一份
#
# 2026-12-13 实测：`sat_passes.py` 里 `sample_pass_track` 写了两遍，后一份
# （多了 max_step_deg / max_points）把前一份整段变成死代码——改前一份看不出
# 任何效果，也没有任何报错。这类遮蔽只在「改了没反应」时浪费时间。
# 口径：只查模块顶层；`try/except ImportError` 与 `if/else` 里的条件定义
# 不收（那是兼容层的有意写法，不是遮蔽）。
# ---------------------------------------------------------------------------
def _top_level_defs(path):
    """产出模块顶层 (行号, 名字)；只收 def/class，语法错的文件跳过。"""
    import ast

    src = open(path, encoding="utf-8-sig").read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.lineno, node.name


def test_no_duplicate_top_level_definitions():
    """同一模块不许有同名的顶层 def/class（后一份遮蔽前一份）。"""
    dup = []
    scanned = 0
    for path in _iter_py_files():
        scanned += 1
        seen = {}
        for lineno, name in _top_level_defs(path):
            seen.setdefault(name, []).append(lineno)
        for name, linenos in seen.items():
            if len(linenos) > 1:
                rel = os.path.relpath(path, _ROOT).replace("\\", "/")
                dup.append((rel, name, linenos))
    assert scanned > 100, f"只扫到 {scanned} 个 .py 文件，守卫没真正跑起来"
    assert not dup, (
        "存在顶层重名定义，后一份会把前一份整段变成死代码"
        "（改前一份不生效，也不报错）：\n"
        + "\n".join(f"  {rel}: {name} 在 {linenos}"
                    for rel, name, linenos in dup)
        + "\n若确实要按环境二选一，请写进 try/except 或 if/else 分支（本守卫不收）。")
