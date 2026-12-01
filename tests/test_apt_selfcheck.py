# SPDX-License-Identifier: MIT
"""NOAA APT 合成信号端到端自检的回归测试。

全部是合成信号（2400 Hz AM / 2 行每秒 / 4160 像素每秒），
**不是真实 NOAA 空中样本**；真实样本仍是待办。

运行：pytest tests/test_apt_selfcheck.py -v
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.apt_selfcheck import (  # noqa: E402
    SYNTHETIC_NOTICE,
    run_case,
    run_mutations,
    run_matrix,
)


def test_synthetic_notice_is_explicit():
    """自检必须明说这是合成信号，不能冒充真实空中样本。"""
    assert "合成信号" in SYNTHETIC_NOTICE
    assert "真实" in SYNTHETIC_NOTICE
    assert "待办" in SYNTHETIC_NOTICE


def test_baseline_roundtrip_has_quantified_metrics():
    """已知测试图 → 2400 Hz AM → 解码 → 逐块比对，指标必须真实可用。"""
    c = run_case(n_lines=16, sample_rate=24_000)
    assert c.present, c.reason
    assert c.passed and c.quality_passed
    assert c.completeness >= 0.90
    assert abs(c.row_shift) <= 1
    assert c.mae < 10.0
    assert c.rmse < 15.0
    assert c.corr > 0.99
    assert c.block_fail_ratio == 0.0
    assert c.psnr_db > 20.0


def test_sample_rate_chain_covers_low_and_high_tiers():
    """8 kS/s（低端）、48 kS/s（NFM 常用）、250 kS/s（新增低档）都能闭环。"""
    for fs in (8_000, 48_000, 250_000):
        c = run_case(n_lines=12, sample_rate=fs)
        assert c.present, f"{fs} Hz: {c.reason}"
        assert c.passed, f"{fs} Hz: MAE={c.mae:.1f} corr={c.corr:.3f}"
        assert c.completeness >= 0.90
        assert abs(c.row_shift) <= 1


def test_snr_and_offset_limits_are_measured():
    """自检要能给出信噪比/频偏边界，而不是只说「能解」。"""
    good = run_case(n_lines=16, sample_rate=24_000, snr_db=20.0)
    bad = run_case(n_lines=16, sample_rate=24_000, snr_db=0.0)
    assert good.passed, f"20 dB 应能出图：MAE={good.mae:.1f}"
    assert not bad.passed, "0 dB 不应按可用判据通过"

    on_freq = run_case(n_lines=16, sample_rate=24_000, carrier_offset_hz=1_200.0)
    off_freq = run_case(n_lines=16, sample_rate=24_000, carrier_offset_hz=1_600.0)
    assert on_freq.passed, f"+1.2 kHz 应仍在可用区间：{on_freq.reason}"
    assert not off_freq.passed, "+1.6 kHz 应超出连续可用区间"


def test_mutations_must_fail():
    """反证：行同步阈值、副载波频偏改错后，自检必须失败。"""
    m = run_mutations(n_lines=12)
    assert m["baseline"]["passed"], "基线必须先通过，反证才有意义"
    assert m["mutations"]["sync_threshold_12_0"]["caught"], \
        "行同步阈值改到 12.0 后仍通过，说明自检没有判别力"
    assert m["mutations"]["subcarrier_plus_1500_hz"]["caught"], \
        "+1.5 kHz 副载波失配后仍通过，说明自检没有判别力"
    assert m["ok"]


def test_matrix_reports_notice_and_criteria():
    """矩阵结果必须带合成信号声明与判据，供报告引用。"""
    m = run_matrix(
        n_lines=12,
        sample_rates=(8_000, 24_000, 250_000),
        snr_values_by_rate={24_000: (20, 10, 0)},
        offset_step_hz=400,
        offset_limit_hz=1_200,
        include_alias_probe=False,
    )
    assert "合成信号" in m["synthetic_notice"]
    assert m["baseline"]["passed"]
    assert m["sample_rate_sweep"]["failed_hz"] == []
    assert 24_000 in m["sample_rate_sweep"]["passed_hz"]
    assert m["snr_sweep"]["by_sample_rate"]["24000"]["min_pass_db"] is not None
    assert m["carrier_offset_sweep"]["contiguous_pass_hz"] is not None
