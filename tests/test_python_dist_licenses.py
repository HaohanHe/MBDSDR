# SPDX-License-Identifier: MIT
"""Python wheel/sdist 必须随附 NOTICE 引用的第三方许可证全文。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_LICENSE_NAMES = (
    "LICENSE",
    "NOTICE.md",
    "LICENSING.md",
    "third_party_licenses/GPL-2.0.txt",
    "third_party_licenses/GPL-3.0.txt",
    "third_party_licenses/LGPL-3.0.txt",
)


def _stage_project(tmp_path: Path) -> Path:
    stage = tmp_path / "project"
    stage.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE.md",
                 "LICENSING.md"):
        shutil.copy2(ROOT / name, stage / name)
    shutil.copytree(ROOT / "third_party_licenses",
                    stage / "third_party_licenses")
    shutil.copytree(ROOT / "mbdsdr_ai", stage / "mbdsdr_ai",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return stage


def _build(stage: Path, kind: str, output: Path) -> None:
    function = "build_wheel" if kind == "wheel" else "build_sdist"
    code = (f"from setuptools.build_meta import {function}; "
            f"{function}(r'{output.as_posix()}')")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=stage, env=env,
        text=True, encoding="utf-8", errors="replace", capture_output=True,
        timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def test_python_distributions_include_complete_license_bundle(tmp_path):
    stage = _stage_project(tmp_path)
    wheel_dir = tmp_path / "wheel"
    sdist_dir = tmp_path / "sdist"
    wheel_dir.mkdir()
    sdist_dir.mkdir()
    _build(stage, "wheel", wheel_dir)
    _build(stage, "sdist", sdist_dir)

    wheel = next(wheel_dir.glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        wheel_names = set(archive.namelist())
    dist_info = next(name.split("/", 1)[0] for name in wheel_names
                     if name.endswith(".dist-info/METADATA"))
    expected_wheel = {
        f"{dist_info}/licenses/{name}" for name in _LICENSE_NAMES}
    assert expected_wheel <= wheel_names, (
        "wheel 缺少许可文件：" + repr(sorted(expected_wheel - wheel_names)))

    sdist = next(sdist_dir.glob("*.tar.gz"))
    with tarfile.open(sdist, "r:gz") as archive:
        sdist_names = set(archive.getnames())
    for name in _LICENSE_NAMES:
        assert any(path == name or path.endswith("/" + name)
                   for path in sdist_names), (
            "sdist 缺少许可文件：" + name)
