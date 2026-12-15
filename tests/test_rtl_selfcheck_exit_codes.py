# SPDX-License-Identifier: MIT
"""scripts/rtl_selfcheck.py 的退出码与 `--branch` 契约（假后端，不碰硬件）。

钉住两件事：

1. **三态退出码**：`0` 跑完且判据通过 / `1` 跑完但判据失败 /
   `2` 判据没跑到（缺 numpy、没设备、参数非法）。历史上「没插棒」与
   「插上了但自检不过」都是 `1`，自动化脚本分不清「环境缺设备」与「设备坏了」。
2. **`--branch` 不是死参数**：它以前只出现在报警文案里（「可改 --branch i」），
   而真正调 `set_direct_sampling` 时写死 `"q"`——照文案改参数没有任何效果。

运行：
    python -m pytest tests/test_rtl_selfcheck_exit_codes.py -q
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "rtl_selfcheck.py")


def _load():
    spec = importlib.util.spec_from_file_location("rtl_selfcheck", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeBackend:
    """只实现脚本真正调用的那几个方法，并记录 direct sampling 的分支。"""

    def __init__(self, samples=4096):
        self.direct = []
        self.disconnected = False
        self._samples = samples

    def connect(self):
        return True

    def set_sample_rate(self, rate):
        return True

    def set_frequency(self, freq):
        return True

    def set_agc(self, on):
        return True

    def set_ppm(self, ppm):
        return True

    def set_direct_sampling(self, branch):
        self.direct.append(branch)
        return True

    def read_samples(self, n):
        rng = np.random.default_rng(0)
        return (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(
            np.complex64)

    def disconnect(self):
        self.disconnected = True


def _args(**over):
    base = dict(freq=7_100_000.0, rate=2_400_000.0, ppm=0, samples=4096,
                save=False, branch="q", index=0, tcp="")
    base.update(over)
    return types.SimpleNamespace(**base)


def test_missing_numpy_is_not_run_exit_2(monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "check_dependencies", lambda args: {"numpy": False})
    with pytest.raises(SystemExit) as exc:
        m.main([])
    assert exc.value.code == 2


def test_no_device_is_not_run_exit_2(monkeypatch, capsys):
    """没插棒是「判据没跑到」，不是判据失败。"""
    m = _load()
    monkeypatch.setattr(m, "check_dependencies", lambda args: {"numpy": True})
    monkeypatch.setattr(m, "open_device", lambda args: None)
    with pytest.raises(SystemExit) as exc:
        m.main([])
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert "判据没跑到" in out
    assert "没有可用的 RTL-SDR" in out


@pytest.mark.parametrize("analysis_good, want", [(False, 1), (True, 0)])
def test_analysis_verdict_maps_to_0_or_1(monkeypatch, analysis_good, want):
    m = _load()
    backend = FakeBackend()
    monkeypatch.setattr(m, "check_dependencies", lambda args: {"numpy": True})
    monkeypatch.setattr(m, "open_device", lambda args: backend)
    monkeypatch.setattr(m, "acquire_and_analyze",
                        lambda b, a, have: analysis_good)
    with pytest.raises(SystemExit) as exc:
        m.main([])
    assert exc.value.code == want
    assert backend.disconnected is True, "两条路径都必须断开后端"


def test_branch_flag_reaches_direct_sampling():
    """`--branch i` 必须真的传下去（历史上写死 "q"，参数是死的）。"""
    m = _load()
    backend = FakeBackend()
    have = {"numpy": True, "matplotlib": False}
    m.acquire_and_analyze(backend, _args(branch="i"), have)
    assert backend.direct == ["i"], backend.direct


def test_default_branch_is_q():
    m = _load()
    backend = FakeBackend()
    m.acquire_and_analyze(backend, _args(), {"numpy": True, "matplotlib": False})
    assert backend.direct == ["q"]


def test_invalid_branch_is_rejected_by_argparse(monkeypatch):
    """`--branch x` 是参数错误（退出码 2），不替你猜一个分支。"""
    m = _load()
    monkeypatch.setattr(m, "check_dependencies", lambda args: {"numpy": True})
    with pytest.raises(SystemExit) as exc:
        m.main(["--branch", "x"])
    assert exc.value.code == 2
