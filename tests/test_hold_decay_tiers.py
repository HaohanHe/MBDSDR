# SPDX-License-Identifier: MIT
"""
tests/test_hold_decay_tiers.py
==============================
衰减 hold 三档数值与 C++ 侧同一事实源（P6）。

Python「更多」菜单里的「慢 / 中 / 快」是 0.5 / 1.5 / 3.0 dB/帧；C++ 侧
`cpp/src/core/tokens.h` 里 `kMaxHoldDecaySlow / Medium / Fast` 也是这三个数，
并且 C++ 的 `legalMaxHoldDecay()`（`cpp/src/ui/spectrum_display.cpp:114-117`）
只认这三个值。两边各写一遍而不对拍，就是「差不多的数悄悄分叉」的温床——
本用例直接读 tokens.h 对拍，任何一侧单独改数都会红。

反证：把 Python 的 `HOLD_DECAY_CHOICES` 里 1.5 改成 2.0（只改这一侧）后，
`test_python_tiers_match_cpp_tokens` 必红。
"""
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from spectrum_widget import HOLD_DECAY_CHOICES, HOLD_DECAY_LABELS  # noqa: E402

_TOKENS_H = os.path.join(_ROOT, "cpp", "src", "core", "tokens.h")


def _cpp_tiers():
    """从 tokens.h 里抠出 Slow/Medium/Fast 三个值（不猜、缺一即红）。"""
    with open(_TOKENS_H, encoding="utf-8") as fh:
        text = fh.read()
    out = {}
    for name, key in (("Slow", "kMaxHoldDecaySlow"),
                      ("Medium", "kMaxHoldDecayMedium"),
                      ("Fast", "kMaxHoldDecayFast")):
        m = re.search(rf"inline constexpr float {key}\s*=\s*([0-9.]+)f\s*;",
                      text)
        assert m, f"tokens.h 里找不到 {key}（C++ 侧改名/删除了？）"
        out[name] = float(m.group(1))
    return out


def test_python_tiers_match_cpp_tokens():
    tiers = _cpp_tiers()
    python_tiers = HOLD_DECAY_CHOICES[1:]        # 第 0 项是「永久」，C++ 没有
    assert python_tiers == (tiers["Slow"], tiers["Medium"], tiers["Fast"]), (
        "衰减 hold 档位与 C++ tokens.h 不一致："
        f"Python {python_tiers} vs C++ {tiers}")


def test_tiers_are_ordered_and_zero_is_permanent():
    assert HOLD_DECAY_CHOICES[0] == 0.0, "第 0 档必须是「永久保持」"
    assert list(HOLD_DECAY_CHOICES) == sorted(HOLD_DECAY_CHOICES), "档位必须单调"
    assert len(set(HOLD_DECAY_CHOICES)) == len(HOLD_DECAY_CHOICES), "档位不许重复"


def test_labels_cover_every_tier():
    assert len(HOLD_DECAY_LABELS) == len(HOLD_DECAY_CHOICES)
    # 文案里必须写出该档的数值（除「永久」）——否则用户看不出档位差多少
    for value, label in zip(HOLD_DECAY_CHOICES[1:], HOLD_DECAY_LABELS[1:]):
        assert f"{value:g}" in label, f"档位文案缺数值：{label!r} 应含 {value}"
    assert "永久" in HOLD_DECAY_LABELS[0]
