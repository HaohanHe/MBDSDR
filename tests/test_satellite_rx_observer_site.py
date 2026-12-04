"""卫星接收脚本不得内置真实站址；环境变量缺失/非法必须拒绝运行。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "experiments/satellite_rx/scripts/observer_site.py"
)
_SPEC = importlib.util.spec_from_file_location("satellite_rx_observer_site", _SCRIPT)
assert _SPEC and _SPEC.loader
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

_ENV = ("MBDSDR_OBS_LAT", "MBDSDR_OBS_LON", "MBDSDR_OBS_ALT_M")


def _clear(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_observer_site_requires_explicit_environment(monkeypatch):
    _clear(monkeypatch)
    with pytest.raises(SystemExit, match="拒绝运行"):
        _MODULE.load_observer_site()


@pytest.mark.parametrize(
    "values",
    [
        ("not-a-number", "20", "30"),
        ("nan", "20", "30"),
        ("10", "inf", "30"),
        ("91", "20", "30"),
        ("10", "181", "30"),
    ],
)
def test_observer_site_rejects_non_finite_or_out_of_range(monkeypatch, values):
    _clear(monkeypatch)
    for name, value in zip(_ENV, values):
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match="拒绝运行"):
        _MODULE.load_observer_site()


def test_observer_site_returns_explicit_neutral_fixture(monkeypatch):
    _clear(monkeypatch)
    for name, value in zip(_ENV, ("10", "20", "30")):
        monkeypatch.setenv(name, value)
    assert _MODULE.load_observer_site() == (10.0, 20.0, 30.0)


@pytest.mark.parametrize(
    "script",
    [
        "pass_recorder.py",
        "doppler_fm.py",
        "sat_radar.py",
        "osm_rfi.py",
        "passes_leo.py",
        "sat_catch.py",
        "waterfall.py",
    ],
)
def test_script_help_does_not_require_observer_environment(script):
    env = os.environ.copy()
    for name in _ENV:
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, str(_SCRIPT.parent / script), "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def test_apt_list_modes_does_not_require_observer_environment():
    env = os.environ.copy()
    for name in _ENV:
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, str(_SCRIPT.parent / "apt_decode.py"), "--list-modes"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
