# SPDX-License-Identifier: MIT
"""真实公开卫星样本验证（真实 OTA 录音 / IQ，非合成）。

目的
----
此前 ``tests/fixtures/sensitivity/apt.wav`` 等全是 ``synthesize_*`` 合成向量，
只能证明自编自解。本文件用**公开真实录音**、以**生产默认参数**复验解调链：

1. ``apt``：noaa-apt 仓库的 NOAA-19 测试录音
   （2018-12-22T20:39:41Z 起，11025 Hz 单声道 16-bit，822 s）。
   断言：生产 ``decode_apt`` 默认参数应解出 ≥1200 行、锁定率 ≥0.8、
   图像有连续结构；若本机有 noaa-apt 参考解码器，再与它逐图比对
   （同输入、独立实现 → 地面真值）。
2. ``sigidwiki_iq``：SigIDWiki 的 192 kHz APT IQ（4.1 s）。走生产
   ``DemodNFM`` → ``decode_apt`` 全链；因样本只有约 8 行，只能判「部分」。

样本下载见 ``tests/real_signal_samples.py``（样本缓存本地，不进仓库）：

    python3 tests/real_signal_samples.py --fetch apt sigidwiki_iq
    python3 tests/test_real_signal_samples.py -v

未下载样本时本文件自动 skip，不阻塞 CI。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import wave

import numpy as np
import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import real_signal_samples as samples  # noqa: E402  (测试目录内模块)

from mbdsdr_ai.demod_nfm import DemodNFM  # noqa: E402
from mbdsdr_ai.noaa_apt_lite import (  # noqa: E402
    APT_IMAGE_LEN,
    decode_apt,
)

CACHE = samples.cache_dir()
APT_WAV = os.path.join(CACHE, "apt", "noaa19_20181222_11025.wav")
SIGIQ_WAV = os.path.join(CACHE, "sigidwiki", "apt_iq_192k.wav")
NOAA_APT_BIN = os.path.join(CACHE, "noaa-apt-bin", "noaa-apt")


def _need(path: str, fetch: str) -> str:
    if not os.path.exists(path):
        pytest.skip(f"缺少真实样本 {path}；先运行 "
                    f"`python3 tests/real_signal_samples.py --fetch {fetch}`")
    return path


def _read_wav_mono(path: str):
    with wave.open(path) as w:
        fs = w.getframerate()
        n = w.getnframes()
        width = w.getsampwidth()
        ch = w.getnchannels()
        raw = w.readframes(n)
    dt = {1: np.int8, 2: np.int16, 4: np.int32}[width]
    x = np.frombuffer(raw, dtype=dt).astype(np.float64)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, fs


@pytest.fixture(scope="module")
def apt_result():
    """真实 NOAA-19 WAV → 生产默认参数解码（无任何样本专属调整）。"""
    audio, fs = _read_wav_mono(_need(APT_WAV, "apt"))
    assert fs == 11025
    r = decode_apt(audio, fs)          # 生产默认：polarity=1, min_lines=4
    return r, fs


def test_apt_real_recording_decodes(apt_result):
    """真实录音应被生产解码器完整解出，且图像有连续结构（非噪声）。"""
    r, _fs = apt_result
    assert r["apt_present"] is True, r
    # 822.4 s × 2 行/s ≈ 1645 行；允许衰落段丢行，≥1200 行即覆盖大半过境
    assert r["lines_aligned"] >= 1200, r
    assert r["lock_ratio"] >= 0.8, r
    assert r["image_a"].shape == (r["lines_aligned"], APT_IMAGE_LEN)
    assert r["image_b"].shape == (r["lines_aligned"], APT_IMAGE_LEN)

    img = r["image_a"].astype(np.float64)
    # 相邻行相关性：真实云图应连续；纯噪声约为 0
    step = max(1, len(img) // 64)
    corr = np.mean([np.corrcoef(img[i], img[i + step])[0, 1]
                    for i in range(0, len(img) - step, step)])
    assert corr > 0.5, f"相邻行相关性过低（{corr:.2f}），不像连续云图"
    # 动态范围：真实图像应铺满灰阶，而不是一条死线
    assert np.percentile(img, 99) - np.percentile(img, 1) > 60


def test_apt_real_matches_reference_decoder(apt_result):
    """与 noaa-apt 1.4.1（独立实现）解同一 WAV 的结果比对。

    同一输入、独立实现 → 可作为地面真值。参考可执行文件不在时 skip。
    """
    r, _fs = apt_result
    if not os.path.exists(NOAA_APT_BIN):
        pytest.skip("缺少参考解码器；运行 "
                    "`python3 tests/real_signal_samples.py --fetch noaa_apt_bin`")
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "ref.png")
        subprocess.run([NOAA_APT_BIN, "-q", APT_WAV, "-o", out],
                       check=True, capture_output=True, timeout=300)
        ref = Image.open(out).convert("L")
    # noaa-apt 每通道 1040 像素（sync39+space47+image909+telem45），图像区在 86 起
    ref_a = np.asarray(ref.crop((86, 0, 86 + APT_IMAGE_LEN, ref.size[1])),
                       dtype=np.float64)
    ref_b = np.asarray(ref.crop((1126, 0, 1126 + APT_IMAGE_LEN, ref.size[1])),
                       dtype=np.float64)

    def normalized(img: np.ndarray) -> np.ndarray:
        lo, hi = np.percentile(img, 2), np.percentile(img, 98)
        return (img - lo) / max(hi - lo, 1e-9)

    def resized(img: np.ndarray) -> np.ndarray:
        pil = Image.fromarray(img.astype(np.uint8), mode="L")
        return np.asarray(pil.resize((APT_IMAGE_LEN, ref.size[1])),
                          dtype=np.float64)

    ours_a = normalized(resized(normalized(r["image_a"]) * 255.0))
    ours_b = normalized(resized(normalized(r["image_b"]) * 255.0))
    ref_a, ref_b = normalized(ref_a), normalized(ref_b)

    corr_a = float(np.corrcoef(ours_a.ravel(), ref_a.ravel())[0, 1])
    corr_b = float(np.corrcoef(ours_b.ravel(), ref_b.ravel())[0, 1])
    cross = float(np.corrcoef(ours_a.ravel(), ref_b.ravel())[0, 1])

    assert corr_a > 0.5, f"A 通道与参考相关 {corr_a:.2f} 过低"
    assert corr_b > 0.5, f"B 通道与参考相关 {corr_b:.2f} 过低"
    # 交叉相关明显更低 → A/B 通道没有对调
    assert cross < corr_a - 0.15, f"交叉相关 {cross:.2f} 接近 A 对 A {corr_a:.2f}"


def test_sigidwiki_iq_chain_partial():
    """192 kHz 真实 IQ → 生产 NFM 鉴频 → APT 解码，应检出同步（样本仅 4.1 s）。"""
    path = _need(SIGIQ_WAV, "sigidwiki_iq")
    with wave.open(path) as w:
        fs, n, ch = w.getframerate(), w.getnframes(), w.getnchannels()
        raw = w.readframes(n)
    assert ch == 2 and fs == 192000, "SigIDWiki 样本应为 192 kHz 双声道 IQ"
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float64)
    iq = x[0::2] + 1j * x[1::2]
    iq /= max(np.abs(iq).mean(), 1e-9)

    audio = DemodNFM(if_sr=fs, bandwidth=12500.0, deemph_tau=0.0).process(iq)
    r = decode_apt(audio, fs)
    assert r["apt_present"] is True, r
    # 4.1 s ≈ 8 行；同步全中即可，行数不足不构成失败（不够画图）
    assert 5 <= r["lines_aligned"] <= 12, r
    assert r["lock_ratio"] >= 0.6, r
