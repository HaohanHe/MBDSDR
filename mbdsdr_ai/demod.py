# SPDX-License-Identifier: MIT
"""
MBDSDR AI - 完整QPSK解调器
============================

实现完整的QPSK解调链路：
1. 匹配滤波（RRC脉冲成型）
2. Costas环载波恢复
3. Gardner位同步
4. 符号判决与解扰


"""

import numpy as np
from typing import Tuple, Optional


# ========================================================================
# 脉冲成型与匹配滤波
# ========================================================================

def rrc_filter(num_taps: int, sps: int, beta: float = 0.35) -> np.ndarray:
    """根升余弦（RRC）抽头（单一来源：`fir_taps`）。

    参数:
        num_taps: 抽头数
        sps: 每符号采样数
        beta: 滚降因子（0.2-0.5）

    返回:
        器具系数（归一化到单位能量）

    为何改委托：本函数原为独立的 RRC 实现，与 `fir_taps.
    root_raised_cosine_taps` 逐点等价（归一化后 maxdiff=0.0）——同一算法两份
    实现属隐性分叉，改后由 `tests/test_rrc_single_source.py` 钉死等价性。
    """
    from .fir_taps import root_raised_cosine_taps
    h = np.asarray(root_raised_cosine_taps(int(num_taps), float(beta), 1.0,
                                           float(sps)), dtype=np.float64)
    # 保持历史契约：归一化到单位能量
    norm = float(np.sqrt(np.sum(h ** 2)))
    if norm > 0:
        h = h / norm
    return h


def matched_filter(iq: np.ndarray, num_taps: int = 101, sps: int = 4, beta: float = 0.35) -> np.ndarray:
    """
    匹配滤波（RRC）。

    参数:
        iq: 复数IQ输入
        num_taps: 滤波器抽头数
        sps: 每符号采样数
        beta: 滚降因子

    返回:
        滤波后的复数信号
    """
    h = rrc_filter(num_taps, sps, beta)
    return np.convolve(iq, h, mode='same')


# ========================================================================
# Costas环载波恢复
# ========================================================================

class CostasLoop:
    """
    QPSK Costas环载波恢复。

    二阶环路，用于恢复载波相位和频率偏移。
    """

    def __init__(self, noise_bw: float = 0.01, damping: float = 0.707,
                 order: int = 4, freq_limit: float = 1.0):
        """
        参数:
            noise_bw: 归一化环路带宽（0.001-0.1），直接代入 alpha/beta 公式
            damping: 阻尼系数（0.707为临界阻尼）
            order: 调制阶数，2=BPSK（误差 I*Q），4=QPSK（误差 sign(I)*Q - sign(Q)*I）
            freq_limit: 频率估计限幅
        """
        self.noise_bw = noise_bw
        self.damping = damping
        self.order = int(order)
        self.freq_limit = float(freq_limit)

        # 环路滤波器系数（直接用归一化噪声带宽 noise_bw）
        zeta = damping
        bn = noise_bw
        denom = 1.0 + 2.0 * zeta * bn + bn * bn
        self.alpha = (4.0 * zeta * bn) / denom
        self.beta = (4.0 * bn * bn) / denom

        # 状态
        self.phase = 0.0
        self.freq = 0.0

    def work(self, sample: complex) -> Tuple[complex, float]:
        """
        处理一个采样。

        参数:
            sample: 复数采样

        返回:
            (校正后采样, 相位误差)
        """
        # 载波NCO
        nco = np.exp(1j * self.phase)
        corr = sample * nco

        # 相位误差检测器
        # order=2 BPSK: error = I*Q
        # order=4 QPSK: error = sign(I)*Q - sign(Q)*I
        I = corr.real
        Q = corr.imag
        if self.order == 2:
            error = I * Q
        else:
            error = np.sign(I) * Q - np.sign(Q) * I

        if error > 1.0:
            error = 1.0
        elif error < -1.0:
            error = -1.0

        # 环路滤波器（二阶）
        self.freq += self.beta * error

        if self.freq > self.freq_limit:
            self.freq = self.freq_limit
        elif self.freq < -self.freq_limit:
            self.freq = -self.freq_limit
        self.phase += self.freq + self.alpha * error

        # 相位归一化
        while self.phase > np.pi:
            self.phase -= 2 * np.pi
        while self.phase < -np.pi:
            self.phase += 2 * np.pi

        return corr, error

    def work_batch(self, samples: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        """
        批量处理采样。

        参数:
            samples: 复数采样数组

        返回:
            (校正后采样数组, 相位误差数组)
        """
        n = len(samples)
        corr = np.zeros(n, dtype=complex)
        errors = np.zeros(n)

        for i in range(n):
            corr[i], errors[i] = self.work(samples[i])

        return corr, errors


# ========================================================================
# Gardner位同步
# ========================================================================

class GardnerTimingRecovery:
    """
    Gardner定时恢复（位同步）。

    非数据辅助的位同步算法，适用于QPSK。
    """

    def __init__(self, sps: int, mu: float = 0.0, gain_mu: float = 0.05):
        """
        参数:
            sps: 每符号采样数
            mu: 初始定时偏移（0-1）
            gain_mu: 定时环增益
        """
        self.sps = sps
        self.mu = mu
        self.gain_mu = gain_mu
        self.line = np.zeros(sps + 1, dtype=complex)  # 延迟线

    def work(self, sample: complex) -> Tuple[Optional[complex], float]:
        """
        处理一个采样。

        参数:
            sample: 复数采样

        返回:
            (符号采样，无则为None; 定时误差)
        """
        # 移位延迟线
        self.line = np.roll(self.line, -1)
        self.line[-1] = sample

        # Gardner误差检测器 + 输出
        # e = Re{(y[k] - y[k-1]) · conj(y[k-1/2])}（QPSK 复数口径）
        err = 0.0
        out = None

        # 当mu接近整数时输出符号
        if self.mu >= self.sps - 1:
            # 插值
            idx = int(self.mu)
            frac = self.mu - idx
            if idx < len(self.line) - 1:
                out = self.line[idx] * (1 - frac) + self.line[idx + 1] * frac

            # 计算Gardner误差：前后符号差 × 中点共轭
            mid_idx = idx - self.sps // 2
            if mid_idx >= 0 and idx + 1 < len(self.line):
                mid = self.line[mid_idx]
                err = float(np.real((out - self.line[idx + 1]) * np.conj(mid)))

            # 闭环更新定时：误差必须反馈进 mu（否则 gain_mu 是死参数，
            # 定时自由运行，只对已对齐输入有效）。极性经合成 IQ 长流
            # roundtrip 标定：mu ← mu + gain_mu·err（2026-10-28，
            # 2500 符号 G→C bw=0.0005 全程零误码不失锁）。
            self.mu -= self.sps
            self.mu += self.gain_mu * err

        self.mu += 1.0

        return out, err

    def work_batch(self, samples: np.ndarray) -> np.ndarray:
        """
        批量处理采样。

        参数:
            samples: 复数采样数组

        返回:
            符号采样数组（已降采样）
        """
        symbols = []
        for s in samples:
            out, _ = self.work(s)
            if out is not None:
                symbols.append(out)
        return np.array(symbols)


# ========================================================================
# QPSK解调器（完整链路）
# ========================================================================

class QPSKDemodulator:
    """
    完整QPSK解调器。

    链路：匹配滤波 → Costas环 → Gardner位同步 → 符号判决
    """

    def __init__(self, sps: int = 4, beta: float = 0.35, num_taps: int = 101):
        """
        参数:
            sps: 每符号采样数
            beta: RRC滚降因子
            num_taps: 匹配滤波器抽头数
        """
        self.sps = sps
        self.beta = beta
        self.num_taps = num_taps

        # 初始化模块
        # 链路顺序与环路带宽经合成 IQ roundtrip 标定（2026-10-28）：
        # - 定时恢复（Gardner）必须先于载波恢复（Costas）：Costas 在过采样
        #   脉冲成形流上会被符号间过零点的伪误差拉飞；
        # - Costas 环路带宽必须窄（0.0005）：QPSK 有四重相位锁点，宽环易
        #   周期滑移（slip 90° 后 BER 跳到 ~0.25）。0.0005 实测 2000 符号
        #   全程零误码、不失锁。
        self.costas = CostasLoop(noise_bw=0.0005)
        self.gardner = GardnerTimingRecovery(sps=sps, gain_mu=0.05)

    def demodulate(self, iq: np.ndarray) -> np.ndarray:
        """
        完整QPSK解调。

        链路：匹配滤波 → Gardner 位同步 → Costas 载波恢复 → 符号判决
        （顺序固定：定时先于载波，见 __init__ 注释）。

        参数:
            iq: 原始复数IQ采样

        返回:
            解调后的符号序列（复数）
        """
        # 0. 输入功率归一化（AGC）。Gardner 定时环的增益是绝对幅度相关的：
        #    实采 IQ 的幅度取决于 SDR 增益（可达数百），不归一化会让
        #    mu 一步跳出 [0, sps) 工作区、符号输出崩塌（真实样本实测：
        #    10 s 只出 2548 符号，而应为 72k×10）。这是与样本无关的
        #    通用前端处理，合成往返里幅度≈1 时等价于原行为。
        iq = np.asarray(iq, dtype=complex)
        rms = float(np.sqrt(np.mean(np.abs(iq) ** 2))) if len(iq) else 0.0
        if rms > 0:
            iq = iq / rms

        # 1. 匹配滤波
        filtered = matched_filter(iq, self.num_taps, self.sps, self.beta)

        # 2. Gardner位同步（符号率输出，闭环收敛）
        timed = self.gardner.work_batch(filtered)

        # 3. Costas环载波恢复（符号率上跑，避免过采样伪误差）
        corr, _ = self.costas.work_batch(timed)

        # 4. 符号判决（QPSK四相位）
        # 判决到最近的星座点
        symbols = np.sign(corr.real) + 1j * np.sign(corr.imag)
        symbols = symbols / np.sqrt(2)

        return symbols

    def symbols_to_bits(self, symbols: np.ndarray) -> np.ndarray:
        """
        符号转比特流。

        QPSK 映射（与本方法实现一致，勿按旧注释理解）：
            (+1,+1) → 1 1    (-1,+1) → 0 1
            (-1,-1) → 0 0    (+1,-1) → 1 0
        即 I = real>0?1:0，Q = imag>0?1:0，按 (I, Q) 顺序输出。

        返回:
            比特数组（0/1）
        """
        bits = []
        for s in symbols:
            I = 1 if s.real > 0 else 0
            Q = 1 if s.imag > 0 else 0
            bits.append(I)
            bits.append(Q)
        return np.array(bits, dtype=np.uint8)


# ========================================================================
# 完整Viterbi解码器（K=7, rate=1/2）
# ========================================================================

class ViterbiDecoder:
    """
    完整Viterbi卷积码解码器。

    标准K=7, rate=1/2。默认多项式为 CCSDS {79,109}（八进制 0o117/0o155，
    十六进制 0x4F/0x6D），用于 GK-2A/GOES/Meteor 等 CCSDS 标准卫星下行。
    NOAA APT / 部分旧制式用 {171,133}（0o253/0o245），需显式传入。
    默认多项式 {79,109}（八进制 0o117/0o155，即 0x4F/0x6D）。
    """

    def __init__(self, K: int = 7, G1: int = 79, G2: int = 109):
        """
        参数:
            K: 约束长度
            G1: 生成多项式1（八进制）
            G2: 生成多项式2（八进制）
        """
        self.K = K
        self.n = 2 ** (K - 1)  # 状态数

        # 生成多项式（二进制）
        self.G1 = G1
        self.G2 = G2

        # 预计算状态转移
        self._build_transitions()

        # 路径度量和幸存路径
        self.pm = np.full(self.n, np.inf)
        self.pm[0] = 0
        self.survivors = []

    def _build_transitions(self):
        """预计算状态转移表（向量化版本）。"""
        n = self.n

        # 向量化计算所有状态的转移
        states = np.arange(n)
        input_bits = np.array([0, 1])

        # reg = (state << 1) | input_bit
        reg = (states[:, None] << 1) | input_bits[None, :]  # (n, 2)

        # 计算G1/G2输出（向量化）
        g1 = np.zeros((n, 2), dtype=int)
        g2 = np.zeros((n, 2), dtype=int)

        for i in range(self.K):
            if (self.G1 >> i) & 1:
                g1 ^= (reg >> i) & 1
            if (self.G2 >> i) & 1:
                g2 ^= (reg >> i) & 1

        # 下一状态
        next_s = (states[:, None] >> 1) | (input_bits[None, :] << (self.K - 2))

        self.next_state = next_s
        self.output = np.stack([g1, g2], axis=-1)  # (n, 2, 2)

    def decode(self, bits: np.ndarray) -> np.ndarray:
        """
        解码比特流（向量化距离 + 前驱回溯）。

        参数:
            bits: 接收比特流（软判决为0-1间浮点数；每 2 位 (G1,G2) 对应
                  1 个信息位，与 _build_transitions 的输出约定一致）

        返回:
            解码后信息比特
        """
        # 确保是偶数长度（每2个编码位对应1个信息位）
        n_coded = (len(bits) // 2) * 2
        n_symbols = n_coded // 2

        # 初始化路径度量
        pm = np.full(self.n, np.inf)
        pm[0] = 0

        # 预计算输出期望（float类型）
        output_float = self.output.astype(float)  # (n, 2, 2)

        # 幸存路径（每个时间步，每个 next_state 的前驱状态）
        survivors = np.zeros((n_symbols, self.n), dtype=int)

        # 批量处理所有符号
        for sym_idx in range(n_symbols):
            # 接收的两个编码位
            r = np.array([bits[sym_idx * 2], bits[sym_idx * 2 + 1]], dtype=float)

            # 计算所有状态×所有输入的距离
            # output_float: (n, 2, 2)
            # r: (2,)
            # distances: (n, 2)
            distances = np.sum(np.abs(output_float - r[None, None, :]), axis=2)

            # 总路径度量: pm[state] + distance
            # pm: (n,), distances: (n, 2)
            total = pm[:, None] + distances  # (n, 2)

            # 对每个 next_state 选最小总度量的分支，记录前驱状态。
            # 两个 (state, input) 可映射到同一 next_state，必须按度量取真
            # argmin；平局取先到者（state 小/输入位 0 优先）保证确定性。
            # （旧实现只在「严格小于已记录最小值」时写决策位，而 np.minimum.at
            # 之后该条件恒为假，决策表全 0，解码永远输出全 0——真缺陷。）
            new_pm = np.full(self.n, np.inf)
            pred = np.zeros(self.n, dtype=int)
            for s in range(self.n):
                for input_bit in (0, 1):
                    ns = int(self.next_state[s, input_bit])
                    tv = float(total[s, input_bit])
                    if tv < new_pm[ns]:
                        new_pm[ns] = tv
                        pred[ns] = s
            pm = new_pm
            survivors[sym_idx] = pred

        # 回溯：next_state = (prev>>1)|(bit<<(K-2))，故当前状态最高位
        # 就是该步的信息位，前驱由幸存表逐级取回
        decoded = np.zeros(n_symbols, dtype=np.uint8)
        state = int(np.argmin(pm))
        top = self.K - 2
        for i in range(n_symbols - 1, -1, -1):
            decoded[i] = (state >> top) & 1
            state = int(survivors[i, state])

        return decoded


# ========================================================================
# 完整解扰器
# ========================================================================

def descramble_ccdb(bits: np.ndarray) -> np.ndarray:
    """
    CCDB（Consultative Committee for Space Data Systems）解扰。

    使用标准CCDB生成多项式：x^8 + x^7 + x^5 + x^3 + 1
    """
    # CCDB解扰序列（预计算）
    # 生成多项式：1 + x^5 + x^7 + x^8
    poly = [1, 5, 7, 8]
    state = np.zeros(8, dtype=np.uint8)

    result = bits.copy()
    for i in range(len(result)):
        # 计算解扰序列
        s = 0
        for p in poly[1:]:
            s ^= state[p - 1]

        # 异或
        result[i] ^= s

        # 移位
        state = np.roll(state, 1)
        state[0] = result[i]

    return result


def descramble_nrz_m(bits: np.ndarray) -> np.ndarray:
    """
    NRZ-M解扰（差分解码）。

    1表示电平翻转，0表示不翻转。
    """
    result = np.zeros_like(bits)
    result[0] = bits[0]
    for i in range(1, len(bits)):
        result[i] = bits[i] ^ bits[i - 1]
    return result
