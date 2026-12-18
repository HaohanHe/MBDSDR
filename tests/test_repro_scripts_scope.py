# SPDX-License-Identifier: MIT
"""`scripts/repro/` 的边界护栏：一次性取证脚本不被产品反向依赖。

为什么需要这条：K06 台账里 `scripts/repro/` 的静默 catch-all 长期按
「一次性复现脚本，不入白名单」的**口头口径**接受（见
`docs/known-red-register.md` 的 BH / CT 段）。口头口径会随批次与人员漂移，
这里把它钉成可执行事实：

1. 目录内每个 `.py` 要么是**带日期的取证脚本**（`YYYY-MM-DD-*.py`），
   要么在 `SUPPORT_MODULES` 里显式登记并写明理由；
2. **产品 / 测试代码不得反向 import repro 里的模块**——一旦被产品依赖，
   「一次性」不成立，K06 那句豁免口径也就跟着失效；
3. 目录内不得出现 `test_*.py`，否则会被常规 pytest 套件收进去。

反证：往 `scripts/repro/` 放一个无日期、未登记的脚本，或让
`desktop/` 里任一模块 `from _qsettings_startup import ...`，本文件必须红。
"""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_REPRO = os.path.join(_ROOT, "scripts", "repro")

#: 非日期命名的例外：必须写明为什么它确实属于「一次性取证」而非产品代码。
SUPPORT_MODULES = {
    "_qsettings_startup.py":
        "repro 公用启动段：被 2026-11-12-prelude-window-probe / "
        "2026-11-12-theme-order-ab 以 ``from _qsettings_startup import`` 复用；"
        "带下划线前缀表示私有辅助，不按日期命名。",
    "repro_playback_10s.py":
        "W37 回放 10 秒截断取证脚本；历史文档（docs/pending-patches/、"
        "docs/research/）已按此路径引用，改名会打断证据链，故保名并在此登记。",
}

#: 需要检查「不得 import repro 模块」的 Python 产品面根目录。
_SCAN_ROOTS = ("mbdsdr_ai", "desktop", "web", "core", "scripts", "tests")


def _repro_modules():
    names = []
    for entry in sorted(os.listdir(_REPRO)):
        if entry.endswith(".py"):
            names.append(entry[:-3])
    return names


def _py_files(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs
                   if d not in ("__pycache__", ".git", "build", "build_cpp",
                                "node_modules", ".mypy_cache", ".pytest_cache")]
        if os.path.abspath(base) == os.path.abspath(_REPRO):
            continue
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(base, name)


def _imported_names(path):
    """该文件顶层/函数内 import 到的模块名（只看首段，够用于本护栏）。

    用 ``utf-8-sig`` 读：Windows 工具写出的 UTF-8 常带 BOM，若按 ``utf-8``
    读，首行的 ``from x import y`` 会因为多一个 ``\\ufeff`` 而识别不到——
    护栏自己静默漏检，比不写护栏更糟。
    """
    out = set()
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith("import "):
                body = s[len("import "):]
                for part in body.split(","):
                    token = part.strip().split(" ")[0]
                    if token:
                        out.add(token.split(".")[0])
            elif s.startswith("from ") and " import " in s:
                token = s[len("from "):].split(" import ")[0].strip()
                if token and not token.startswith("."):
                    out.add(token.split(".")[0])
    return out


def test_repro_dir_exists_and_is_not_empty():
    assert os.path.isdir(_REPRO), f"缺少一次性取证脚本目录：{_REPRO}"
    mods = _repro_modules()
    assert len(mods) >= 20, (
        f"scripts/repro/ 只剩 {len(mods)} 个模块，疑似被误删（该目录是历史取证入口）")


def test_every_repro_script_is_dated_or_registered():
    """无日期脚本必须显式登记理由，不许悄悄新增「常驻」脚本。"""
    loose = []
    for name in sorted(os.listdir(_REPRO)):
        if not name.endswith(".py"):
            continue
        if name in SUPPORT_MODULES:
            assert str(SUPPORT_MODULES[name]).strip(), (
                f"{name} 在 SUPPORT_MODULES 里但没写理由")
            continue
        if len(name) > 11 and name[4] == "-" and name[7] == "-" and name[10] == "-":
            continue
        loose.append(name)
    assert not loose, (
        "scripts/repro/ 里出现既无日期、又未登记的脚本：\n  "
        + "\n  ".join(loose)
        + "\n判据：一次性取证脚本按 YYYY-MM-DD-*.py 命名；确是公用辅助/历史保名，"
          "就在 SUPPORT_MODULES 里登记并写明理由。"
    )


def test_no_product_code_imports_repro_modules():
    """产品/测试代码反向 import repro = 「一次性」不再成立，K06 豁免口径失效。"""
    repro_mods = set(_repro_modules())
    assert repro_mods, "scripts/repro/ 为空，护栏失效"

    offenders = []
    for root_name in _SCAN_ROOTS:
        root = os.path.join(_ROOT, root_name)
        if not os.path.isdir(root):
            continue
        for path in _py_files(root):
            hit = _imported_names(path) & repro_mods
            if hit:
                rel = os.path.relpath(path, _ROOT).replace("\\", "/")
                offenders.append(f"{rel} → {sorted(hit)}")
    assert not offenders, (
        "以下产品/测试文件 import 了 scripts/repro/ 里的模块：\n  "
        + "\n  ".join(sorted(offenders))
        + "\n判据：repro 是一次性取证脚本，不得成为产品依赖；"
          "需要复用就把逻辑搬进产品模块并补测试。"
    )


def test_repro_dir_is_not_collected_by_pytest():
    """目录内出现 test_*.py 就会被常规套件收进去，与「一次性」定位冲突。"""
    collected = [n for n in sorted(os.listdir(_REPRO))
                 if n.startswith("test_") and n.endswith(".py")]
    assert not collected, (
        "scripts/repro/ 下不应有 test_*.py（会被 pytest 常规收集）："
        + ", ".join(collected))
