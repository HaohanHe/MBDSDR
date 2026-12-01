# SPDX-License-Identifier: MIT
"""NOAA APT 解码器端到端自检（**合成信号**，不是真实空中样本）。

自检做的事
----------
1. 生成一张已知测试图：每行带 8 bit 行号条码（用于量行错位）、右侧是
   0–255 水平灰度渐变（用于量像素误差）；A 通道另有黑/白边带，B 通道
   是 12 条竖直条带（用于区分 A/B）。
2. 按 NOAA APT 公开规格合成基带音频：
   - 2400 Hz AM 副载波；
   - 120 行/分钟 = 2 行/秒 = 每行 0.5 s；
   - 每行 2080 像素（sync 39 + space 47 + image 909 + telem 45，A/B 各
     1040），4160 像素/秒（一像素一样本）。
3. 走 `mbdsdr_ai.noaa_apt_lite.decode_apt()` 完整解码路径，解回 A/B 图。
4. 与原图逐块（16×16）比对，量化：
   - 像素误差：MAE / RMSE / PSNR；
   - 行错位：最佳行偏移（样点行）与行号条码读数；
   - 图幅完整度：恢复行数 / 请求行数、有效成图面积比例；
   - 块误差：块平均绝对误差、最坏块、超阈值块占比；
   - 通道是否被交换（两个 sync 完全相同，相位本身不可辨）。

能回答的问题
------------
- 在哪些输入采样率下还能出图；
- 在什么宽带白噪声信噪比下还能按判据出图（逐采样率给出）；
- 副载波频偏多大时还能出图（给连续可用区间，并注明混叠假象）。

反证
----
`run_mutations()` 会把行同步阈值或副载波频率改错，再跑同一闭环；若这些
错误配置仍能通过，说明自检没有判别力 —— 此时自检报告会直接失败。

诚实边界
--------
**全部是合成信号，不代表真实 NOAA 空中样本。**
真实过境音频的衰落、邻道干扰、多普勒、声卡时钟偏差仍需真实样本验证；
真实样本采集仍是待办。自检通过只说明 DSP 链在合成条件下闭环成立。

运行
----
    python -m mbdsdr_ai.apt_selfcheck                 # 人读摘要
    python -m mbdsdr_ai.apt_selfcheck --json out.json # 机读明细
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
import time
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from . import noaa_apt_lite as apt

SYNTHETIC_NOTICE = (
    "合成信号（2400 Hz AM / 2 行每秒 / 4160 像素每秒），"
    "不是真实 NOAA 空中样本；真实样本仍是待办。"
)

# 判据：达到以下全部条件才算「能出图」。
PASS_COMPLETENESS = 0.90
PASS_MAX_ROW_SHIFT = 1
PASS_MIN_CORR = 0.95
PASS_MAX_MAE = 25.0
PASS_MAX_BLOCK_FAIL_RATIO = 0.10
BLOCK_SIZE = 16
BLOCK_FAIL_MAE = 20.0

# 默认测试图行数：24 行 = 12 s，够 4 行下限与边缘损耗统计。
DEFAULT_LINES = 24
# 信噪比扫描用 3 个独立噪声实现；三点全过才算该 SNR 通过。
SNR_SEEDS = (1, 2, 3)


@dataclass
class CaseMetrics:
    """一次合成闭环的量化结果。"""

    passed: bool              # 「能出图」判据（不含块误差）
    quality_passed: bool      # 更严格：16×16 块超阈值占比 ≤ 10%
    present: bool
    reason: Optional[str]
    lock_ratio: float
    lines_requested: int
    lines_recovered: int
    completeness: float
    channel_swap: bool
    row_shift: int
    mae: float
    rmse: float
    psnr_db: Optional[float]
    corr: float
    block_size: int
    block_mae_mean: float
    block_mae_max: float
    block_fail_ratio: float
    snr_db: Optional[float]
    sample_rate: int
    carrier_offset_hz: float


def make_test_images(n_lines: int = DEFAULT_LINES) -> Tuple[np.ndarray, np.ndarray]:
    """已知测试图：行号条码 + 灰度渐变（A）；行号条码 + 竖条（B）。"""
    width = apt.APT_IMAGE_LEN
    a = np.zeros((n_lines, width), dtype=np.float64)
    b = np.zeros((n_lines, width), dtype=np.float64)
    code_width = 64              # 8 bit × 8 像素
    x = np.arange(width)
    body_x = x[code_width:]
    ramp = np.clip((body_x - code_width) * 255.0
                   / max(width - code_width - 1, 1), 0.0, 255.0)
    for row in range(n_lines):
        code = row & 0xFF
        bits = np.array([(code >> (7 - i)) & 1 for i in range(8)])
        marker = np.repeat(bits * 255.0, 8)
        a[row] = np.concatenate([marker, ramp])
        bands = ((body_x - code_width) * 12
                 // max(width - code_width, 1)) % 2
        stripes = np.where(bands == 0, 255.0, 0.0)
        b[row] = np.concatenate([255.0 - marker, stripes])
    return a.astype(np.uint8), b.astype(np.uint8)


def _add_noise(audio: np.ndarray, snr_db: float, seed: int) -> np.ndarray:
    """按全带信号功率加白高斯噪声；SNR 定义在整个输入带宽上。"""
    power = float(np.mean(audio * audio))
    if power <= 0.0:
        raise ValueError("合成音频功率为 0，无法加噪")
    noise_std = math.sqrt(power / (10.0 ** (snr_db / 10.0)))
    rng = np.random.default_rng(seed)
    return audio + noise_std * rng.standard_normal(audio.shape)


@contextlib.contextmanager
def _patched(module, name: str, value):
    old = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, old)


def _align_and_score(decoded_a: np.ndarray, decoded_b: np.ndarray,
                     ref_a: np.ndarray, ref_b: np.ndarray,
                     n_requested: int) -> Dict:
    """选择通道分配与行偏移，返回量化指标（内部用）。"""
    if decoded_a.size == 0 or decoded_b.size == 0:
        return {
            "channel_swap": False, "row_shift": 0, "overlap": 0,
            "mae": 255.0, "rmse": 255.0, "corr": 0.0,
            "block_mae_mean": 255.0, "block_mae_max": 255.0,
            "block_fail_ratio": 1.0,
        }

    def mae_of(x: np.ndarray, y: np.ndarray) -> float:
        rows = min(len(x), len(y))
        return float(np.mean(np.abs(x[:rows].astype(np.float64)
                                 - y[:rows].astype(np.float64))))

    direct = mae_of(decoded_a, ref_a) + mae_of(decoded_b, ref_b)
    swapped = mae_of(decoded_a, ref_b) + mae_of(decoded_b, ref_a)
    channel_swap = swapped < direct
    if channel_swap:
        decoded_a, decoded_b = decoded_b, decoded_a

    decoded_rows = min(len(decoded_a), len(decoded_b))
    max_shift = min(8, max(decoded_rows - 1, 0))
    best_shift, best_rows, best_err = 0, 0, float("inf")
    for shift in range(-max_shift, max_shift + 1):
        # decoded[i] 对应 ref[i - shift]
        lo = max(0, shift)
        hi = min(decoded_rows, n_requested + shift)
        rows = hi - lo
        if rows < max(4, n_requested // 4):
            continue
        err = (float(np.mean(np.abs(
                    decoded_a[lo:hi].astype(np.float64)
                    - ref_a[lo - shift:hi - shift].astype(np.float64))))
               + float(np.mean(np.abs(
                    decoded_b[lo:hi].astype(np.float64)
                    - ref_b[lo - shift:hi - shift].astype(np.float64)))))
        if err < best_err:
            best_err, best_shift, best_rows = err, shift, rows

    if not np.isfinite(best_err):
        return {
            "channel_swap": channel_swap, "row_shift": 0, "overlap": 0,
            "mae": 255.0, "rmse": 255.0, "corr": 0.0,
            "block_mae_mean": 255.0, "block_mae_max": 255.0,
            "block_fail_ratio": 1.0,
        }

    lo = max(0, best_shift)
    hi = lo + best_rows
    da = decoded_a[lo:hi].astype(np.float64)
    db = decoded_b[lo:hi].astype(np.float64)
    ra = ref_a[lo - best_shift:hi - best_shift].astype(np.float64)
    rb = ref_b[lo - best_shift:hi - best_shift].astype(np.float64)
    diff = np.concatenate([(da - ra).ravel(), (db - rb).ravel()])
    absdiff = np.abs(diff)
    mae = float(np.mean(absdiff))
    rmse = float(np.sqrt(np.mean(diff * diff)))
    psnr = 20.0 * math.log10(255.0 / rmse) if rmse > 1e-9 else 99.0
    corr = float(np.corrcoef(np.concatenate([da.ravel(), db.ravel()]),
                             np.concatenate([ra.ravel(), rb.ravel()]))[0, 1])

    # 逐块：A/B 都按 16×16 块取平均绝对误差；行数不足 16 时退化为
    # 「整段行 × 16 列」的块，仍能发现局部块级偏差。
    bh = min(BLOCK_SIZE, best_rows)
    bw = min(BLOCK_SIZE, apt.APT_IMAGE_LEN)
    height = (best_rows // bh) * bh
    width = (apt.APT_IMAGE_LEN // bw) * bw
    if height and width:
        blocks: List[np.ndarray] = []
        for img, ref in ((da, ra), (db, rb)):
            d = np.abs(img[:height, :width] - ref[:height, :width])
            blocks.append(d.reshape(height // bh, bh, width // bw, bw)
                          .mean(axis=(1, 3)).ravel())
        block = np.concatenate(blocks)
        block_mean = float(np.mean(block))
        block_max = float(np.max(block))
        block_fail = float(np.mean(block > BLOCK_FAIL_MAE))
    else:
        block_mean = block_max = 255.0
        block_fail = 1.0

    return {
        "channel_swap": channel_swap,
        "row_shift": int(best_shift),
        "overlap": int(best_rows),
        "mae": mae,
        "rmse": rmse,
        "psnr_db": psnr,
        "corr": corr,
        "block_mae_mean": block_mean,
        "block_mae_max": block_max,
        "block_fail_ratio": block_fail,
    }


def run_case(*, n_lines: int = DEFAULT_LINES, sample_rate: int = 24_000,
             snr_db: Optional[float] = None, carrier_offset_hz: float = 0.0,
             noise_seed: int = 1,
             decode_subcarrier_hz: Optional[float] = None,
             sync_peak_h: Optional[float] = None) -> CaseMetrics:
    """跑一次完整闭环：合成 → 解码 → 与原图逐块比对。

    [decode_subcarrier_hz] / [sync_peak_h] 只用于反证：让解码器用错误常量，
    合成端仍按正确的 2400 Hz 调制。正常自检不要传这两个参数。
    """
    ref_a, ref_b = make_test_images(n_lines)
    audio = apt.synthesize_apt_audio(
        ref_a, ref_b, fs=sample_rate,
        subcarrier_hz=apt.APT_SUBCARRIER + carrier_offset_hz,
    )
    if snr_db is not None:
        audio = _add_noise(audio, snr_db, noise_seed)

    with contextlib.ExitStack() as stack:
        if decode_subcarrier_hz is not None:
            stack.enter_context(_patched(apt, "APT_SUBCARRIER",
                                         float(decode_subcarrier_hz)))
        if sync_peak_h is not None:
            stack.enter_context(_patched(apt, "APT_SYNC_PEAK_H",
                                         float(sync_peak_h)))
        result = apt.decode_apt(audio, float(sample_rate), min_lines=4)

    present = bool(result.get("apt_present"))
    if not present:
        return CaseMetrics(
            passed=False, quality_passed=False, present=False,
            reason=result.get("reason"),
            lock_ratio=float(result.get("lock_ratio") or 0.0),
            lines_requested=n_lines,
            lines_recovered=int(result.get("lines_aligned") or 0),
            completeness=0.0, channel_swap=False, row_shift=0,
            mae=255.0, rmse=255.0, psnr_db=None, corr=0.0,
            block_size=BLOCK_SIZE, block_mae_mean=255.0,
            block_mae_max=255.0, block_fail_ratio=1.0,
            snr_db=snr_db, sample_rate=sample_rate,
            carrier_offset_hz=carrier_offset_hz,
        )

    metrics = _align_and_score(
        np.asarray(result["image_a"]), np.asarray(result["image_b"]),
        ref_a, ref_b, n_lines,
    )
    completeness = metrics["overlap"] / float(n_lines)
    passed = (
        completeness >= PASS_COMPLETENESS
        and abs(metrics["row_shift"]) <= PASS_MAX_ROW_SHIFT
        and metrics["corr"] >= PASS_MIN_CORR
        and metrics["mae"] <= PASS_MAX_MAE
    )
    quality_passed = (passed and
                      metrics["block_fail_ratio"] <= PASS_MAX_BLOCK_FAIL_RATIO)
    return CaseMetrics(
        passed=bool(passed), quality_passed=bool(quality_passed),
        present=True, reason=None,
        lock_ratio=float(result.get("lock_ratio") or 0.0),
        lines_requested=n_lines,
        lines_recovered=int(result.get("lines_aligned") or 0),
        completeness=float(completeness),
        channel_swap=bool(metrics["channel_swap"]),
        row_shift=int(metrics["row_shift"]),
        mae=float(metrics["mae"]), rmse=float(metrics["rmse"]),
        psnr_db=float(metrics["psnr_db"]),
        corr=float(metrics["corr"]), block_size=BLOCK_SIZE,
        block_mae_mean=float(metrics["block_mae_mean"]),
        block_mae_max=float(metrics["block_mae_max"]),
        block_fail_ratio=float(metrics["block_fail_ratio"]),
        snr_db=snr_db, sample_rate=sample_rate,
        carrier_offset_hz=carrier_offset_hz,
    )


def _contiguous_pass_interval(values: Sequence[float], passed: Sequence[bool],
                              origin: float = 0.0) -> Optional[Tuple[float, float]]:
    """从 origin 向两侧找连续通过的区间（只看已测点）。"""
    if not values:
        return None
    order = sorted(range(len(values)), key=lambda i: abs(values[i] - origin))
    lo = hi = None
    for idx in order:
        if not passed[idx]:
            break
        v = float(values[idx])
        lo = v if lo is None else min(lo, v)
        hi = v if hi is None else max(hi, v)
    if lo is None:
        return None
    return (lo, hi)


def run_matrix(n_lines: int = DEFAULT_LINES,
               sample_rates: Iterable[int] = (8_000, 10_000, 12_000, 16_000,
                                              22_050, 24_000, 32_000, 44_100,
                                              48_000, 50_000, 96_000, 192_000,
                                              250_000),
               snr_values_by_rate: Optional[Dict[int, Sequence[float]]] = None,
               offset_step_hz: int = 100,
               offset_limit_hz: int = 1_600,
               include_alias_probe: bool = True) -> Dict:
    """跑采样率 / 信噪比 / 频偏三组扫描，返回机读结果。"""
    started = time.time()

    # 1) 采样率扫描（无噪声、无频偏）。
    rate_cases = [run_case(n_lines=n_lines, sample_rate=fs)
                  for fs in sample_rates]
    rate_pass = [c.sample_rate for c in rate_cases if c.passed]
    rate_fail = [c.sample_rate for c in rate_cases if not c.passed]

    # 2) 信噪比扫描：每个采样率给一组 SNR（默认覆盖到明显失败的低端）。
    if snr_values_by_rate is None:
        snr_values_by_rate = {
            8_000: (40, 30, 25, 20, 18, 16, 15, 14, 13, 12),
            24_000: (30, 20, 15, 12, 10, 9, 8, 7, 5),
            50_000: (20, 15, 12, 10, 8, 7, 6, 5),
            250_000: (10, 5, 3, 1, 0, -2, -5),
        }
    snr_cases: List[CaseMetrics] = []
    snr_summary: Dict[str, Dict] = {}
    for fs, values in snr_values_by_rate.items():
        points = []
        for s in sorted(values, reverse=True):
            runs = [run_case(n_lines=n_lines, sample_rate=fs, snr_db=float(s),
                             noise_seed=seed) for seed in SNR_SEEDS]
            snr_cases.extend(runs)
            seeds_passed = sum(1 for r in runs if r.passed)
            seeds_quality = sum(1 for r in runs if r.quality_passed)
            worst = max(runs, key=lambda r: (r.mae, -r.corr))
            points.append({
                "snr_db": float(s),
                "pass_all_seeds": seeds_passed == len(SNR_SEEDS),
                "quality_all_seeds": seeds_quality == len(SNR_SEEDS),
                "seeds_passed": seeds_passed,
                "seeds_quality": seeds_quality,
                "seeds_total": len(SNR_SEEDS),
                "worst_mae": worst.mae,
                "worst_corr": worst.corr,
                "worst_block_fail_ratio": worst.block_fail_ratio,
            })
        # 连续通过：从高 SNR 往低 SNR 找拐点，不把孤立的低 SNR 点算进来。
        min_pass = None
        for p in points:
            if p["pass_all_seeds"]:
                min_pass = p["snr_db"]
            else:
                break
        min_quality = None
        for p in points:
            if p["quality_all_seeds"]:
                min_quality = p["snr_db"]
            else:
                break
        snr_summary[str(fs)] = {
            "min_pass_db": min_pass,
            "min_quality_db": min_quality,
            "tested_db": [float(s) for s in sorted(values)],
            "seeds": list(SNR_SEEDS),
            "points": points,
        }

    # 3) 频偏扫描（24 kHz，无噪声）：连续可用区间 + 混叠探针。
    offsets = list(range(-offset_limit_hz, offset_limit_hz + 1, offset_step_hz))
    if include_alias_probe:
        offsets += [-2_300, 2_300]     # 两采样鉴别器的混叠假象，单独标注
    offset_cases = [run_case(n_lines=n_lines, sample_rate=24_000,
                             carrier_offset_hz=float(df))
                    for df in offsets]
    offset_map = {c.carrier_offset_hz: c for c in offset_cases}
    core_offsets = [df for df in offsets if abs(df) <= offset_limit_hz]
    core_passed = [offset_map[float(df)].passed for df in core_offsets]
    contiguous = _contiguous_pass_interval(
        [float(df) for df in core_offsets], core_passed, origin=0.0)

    # 行号条码读数：用最佳偏移 0 的基线结果再核一次真实行错位。
    baseline = run_case(n_lines=n_lines, sample_rate=24_000)
    baseline_code_shift = _row_code_shift(baseline, n_lines)

    return {
        "synthetic_notice": SYNTHETIC_NOTICE,
        "criteria": {
            "completeness_min": PASS_COMPLETENESS,
            "abs_row_shift_max": PASS_MAX_ROW_SHIFT,
            "corr_min": PASS_MIN_CORR,
            "mae_max": PASS_MAX_MAE,
            "block_size": BLOCK_SIZE,
            "block_fail_mae": BLOCK_FAIL_MAE,
            "quality_block_fail_ratio_max": PASS_MAX_BLOCK_FAIL_RATIO,
        },
        "baseline": asdict(baseline),
        "baseline_row_code_shift": baseline_code_shift,
        "sample_rate_sweep": {
            "passed_hz": rate_pass,
            "failed_hz": rate_fail,
            "cases": [asdict(c) for c in rate_cases],
        },
        "snr_sweep": {
            "by_sample_rate": snr_summary,
            "cases": [asdict(c) for c in snr_cases],
            "note": "SNR 按整个输入带宽的白噪声功率计；高采样率的抽取/抗混叠"
                    "会滤掉带外噪声，因此同一全带 SNR 下高采样率更稳。",
        },
        "carrier_offset_sweep": {
            "contiguous_pass_hz": list(contiguous) if contiguous else None,
            "tested_hz": [float(x) for x in sorted(offsets)],
            "passed_hz": [float(c.carrier_offset_hz) for c in offset_cases
                          if c.passed],
            "failed_hz": [float(c.carrier_offset_hz) for c in offset_cases
                          if not c.passed],
            "alias_probe_hz": ([float(x) for x in (-2_300, 2_300)]
                               if include_alias_probe else []),
            "case_at_offset": {str(int(c.carrier_offset_hz)): asdict(c)
                               for c in offset_cases},
            "note": "两采样鉴别器在 |Δf| 很大时会出现非单调的混叠假象"
                    "（例如 +2.3 kHz 看起来能出图），不作为可用范围。",
        },
        "elapsed_s": round(time.time() - started, 2),
    }


def _row_code_shift(case: CaseMetrics, n_lines: int) -> Optional[int]:
    """重跑一次基线并读首行行号条码；读不出返回 None。0 表示无行错位。"""
    ref_a, ref_b = make_test_images(n_lines)
    audio = apt.synthesize_apt_audio(ref_a, ref_b, fs=case.sample_rate)
    result = apt.decode_apt(audio, float(case.sample_rate), min_lines=4)
    if not result.get("apt_present"):
        return None
    img = np.asarray(result["image_a"], dtype=np.float64)
    if len(img) == 0:
        return None
    bits = (img[0, :64].reshape(8, 8).mean(axis=1) > 127).astype(int)
    return int("".join(str(b) for b in bits), 2)


def run_mutations(n_lines: int = DEFAULT_LINES) -> Dict:
    """反证：改错行同步阈值 / 副载波频率后，闭环必须不再通过。

    - 行同步阈值：4.0 → 12.0（高于正常 sync 峰 6.2），应 no_sync；
    - 副载波频率：解码端仍假设 2400 Hz，但合成端把载波搬到 3900 Hz
      （Δf=+1500 Hz），应无法稳定出图。
    """
    baseline = run_case(n_lines=n_lines, sample_rate=24_000)
    sync_bad = run_case(n_lines=n_lines, sample_rate=24_000, sync_peak_h=12.0)
    carrier_bad = run_case(n_lines=n_lines, sample_rate=24_000,
                           carrier_offset_hz=1_500.0)
    # 诊断探针：直接改解码器常量到 3400 Hz 仍能出图 —— 说明两采样鉴别器
    # 对「假设副载波」不敏感（输出只是按 sinφ 缩放）。这不是有效反证，
    # 如实记录，避免把自检写成它并不具备的判别力。
    const_probe = run_case(n_lines=n_lines, sample_rate=24_000,
                           decode_subcarrier_hz=3_400.0)
    sync_caught = not sync_bad.passed
    carrier_caught = not carrier_bad.passed
    return {
        "synthetic_notice": SYNTHETIC_NOTICE,
        "baseline": asdict(baseline),
        "mutations": {
            "sync_threshold_12_0": {
                "description": "行同步阈值 4.0 → 12.0（高于正常 sync 峰 6.2）",
                "observed_passed": sync_bad.passed,
                "observed_reason": sync_bad.reason,
                "caught": sync_caught,
            },
            "subcarrier_plus_1500_hz": {
                "description": "合成载波 2400 → 3900 Hz（解码仍假设 2400）",
                "observed_passed": carrier_bad.passed,
                "observed_reason": carrier_bad.reason,
                "caught": carrier_caught,
            },
        },
        "diagnostic": {
            "decode_subcarrier_3400_hz": {
                "description": "直接改解码器 APT_SUBCARRIER=3400 Hz 的探针",
                "observed_passed": const_probe.passed,
                "observed_reason": const_probe.reason,
                "note": "仍能出图：两采样鉴别器对假设副载波不敏感，此探针"
                        "不构成有效反证；真正有效的副载波反证是上面的"
                        "+1500 Hz 失配。",
            },
        },
        "ok": baseline.passed and sync_caught and carrier_caught,
    }


def _print_case(name: str, c: CaseMetrics) -> None:
    print(f"  {name:<28} {'PASS' if c.passed else 'FAIL'}  "
          f"q={'Y' if c.quality_passed else 'N'} "
          f"rows={c.lines_recovered}/{c.lines_requested} "
          f"cov={c.completeness:.3f} shift={c.row_shift} "
          f"MAE={c.mae:.1f} corr={c.corr:.3f} "
          f"blk_fail={c.block_fail_ratio:.3f}"
          + (f" reason={c.reason}" if c.reason else ""))


def print_summary(result: Dict, mutations: Dict) -> None:
    print("=" * 78)
    print("NOAA APT 解码器端到端自检")
    print(result["synthetic_notice"])
    print("=" * 78)
    b = result["baseline"]
    print("基线（24 kHz，无噪声、无频偏）:")
    _print_case("baseline", CaseMetrics(**b))
    print(f"  行号条码首行 = {result['baseline_row_code_shift']}（0 表示无行错位）")

    print("\n采样率扫描（无噪声、无频偏）:")
    print(f"  通过: {result['sample_rate_sweep']['passed_hz']}")
    print(f"  失败: {result['sample_rate_sweep']['failed_hz']}")

    print("\n信噪比扫描（全带白噪声，3 个独立噪声实现全过才计通过）:")
    for fs, s in result["snr_sweep"]["by_sample_rate"].items():
        print(f"  {fs:>6} Hz: 出图≥{s['min_pass_db']} dB；"
              f"块误差≤10% ≥{s['min_quality_db']} dB")

    off = result["carrier_offset_sweep"]
    print("\n副载波频偏扫描（24 kHz，连续可用区间）:")
    print(f"  {off['contiguous_pass_hz']} Hz（含 0）")
    print(f"  失败点示例: {[x for x in off['failed_hz'] if abs(x) <= 1600][:8]}")
    if off["alias_probe_hz"]:
        print(f"  混叠探针 {off['alias_probe_hz']} Hz 结果见 JSON；不作可用范围。")

    print("\n反证（改错常量必须失败）:")
    for name, m in mutations["mutations"].items():
        print(f"  {name:<28} caught={m['caught']} "
              f"reason={m['observed_reason']}")
    for name, m in mutations.get("diagnostic", {}).items():
        print(f"  [诊断] {name:<24} passed={m['observed_passed']} "
              f"（不参与反证判定）")
    print(f"  反证总体: {'OK' if mutations['ok'] else 'FAILED'}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="NOAA APT 合成信号端到端自检（非真实空中样本）")
    parser.add_argument("--json", metavar="PATH", help="把完整明细写到 JSON")
    parser.add_argument("--lines", type=int, default=DEFAULT_LINES,
                        help=f"测试图行数（默认 {DEFAULT_LINES}）")
    parser.add_argument("--quick", action="store_true",
                        help="只跑基线 + 反证，不跑三组扫描")
    args = parser.parse_args(argv)

    if args.quick:
        baseline = run_case(n_lines=args.lines, sample_rate=24_000)
        mutations = run_mutations(n_lines=args.lines)
        print("=" * 78)
        print("NOAA APT 解码器端到端自检（quick）")
        print(SYNTHETIC_NOTICE)
        print("=" * 78)
        _print_case("baseline", baseline)
        for name, m in mutations["mutations"].items():
            print(f"  {name:<28} caught={m['caught']} "
                  f"reason={m['observed_reason']}")
        for name, m in mutations.get("diagnostic", {}).items():
            print(f"  [诊断] {name:<24} passed={m['observed_passed']}"
                  f"（不参与反证判定）")
        ok = baseline.passed and mutations["ok"]
        payload = {
            "synthetic_notice": SYNTHETIC_NOTICE,
            "baseline": asdict(baseline),
            "mutations": mutations,
            "ok": ok,
        }
    else:
        result = run_matrix(n_lines=args.lines)
        mutations = run_mutations(n_lines=args.lines)
        print_summary(result, mutations)
        ok = bool(result["baseline"]["passed"]) and bool(mutations["ok"])
        payload = {"selfcheck": result, "mutations": mutations, "ok": ok}

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print(f"\n明细已写入 {args.json}")
    print(f"\n总体: {'OK' if ok else 'FAILED'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
