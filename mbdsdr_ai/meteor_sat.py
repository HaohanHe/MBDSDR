# SPDX-License-Identifier: MIT
"""
MBDSDR AI - 卫星接收与解码
==========================

依据公开下行格式与标准独立实现，覆盖：
- 气象卫星：GK-2A / 风云四号 / 风云三号 / GOES / Meteor / Himawari
- 卫星电视：DVB-S / DVB-S2 / 模拟卫星电视
- 深空探测：LRO / 其他月球/深空探测器
- 业余卫星：NOAA / Meteor / ISS / 各业余通信卫星

解码流程：QPSK解调 → Viterbi解码 → 解扰 → CADU提取 → 图像合成
（依据 CCSDS 131 系列与 METEOR LRPT 公开格式）

SatDump / goestools / meteor_demod / noaa-apt 等开源项目仅作技术参考与致谢，
本仓未包含其源代码。
"""

import numpy as np
import logging
import collections
from typing import Dict, List, Tuple, Optional
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# 接入同包 demod.py 的真实数字解调链（QPSK/Costas/Gardner/Viterbi/CCDB解扰）。
# demod.py 仅依赖 numpy，无重外部依赖；用 try/except 兜底，避免包内循环导入时崩溃。
try:
    from .demod import (
        QPSKDemodulator,
        ViterbiDecoder,
        descramble_ccdb as _demod_descramble_ccdb,
        descramble_nrz_m,
    )
    _HAS_REAL_DEMOD = True
except Exception as _e:  # pragma: no cover - 兜底
    QPSKDemodulator = None
    ViterbiDecoder = None
    _demod_descramble_ccdb = None
    descramble_nrz_m = None
    _HAS_REAL_DEMOD = False
    logger.warning("demod.py 不可用，卫星解调将不可用: %s", _e)


# ========================================================================
# 卫星参数数据库
# ========================================================================

@dataclass
class MeteorSatParams:
    """气象卫星参数。"""
    name: str
    norad_id: int
    downlink_freq_hz: float       # 下行频率
    symbol_rate: float             # 符号率
    modulation: str                # 调制方式
    viterbi_rate: float           # Viterbi码率
    viterbi_K: int                # Viterbi约束长度
    viterbi_g1: int               # Viterbi生成多项式1
    viterbi_g2: int               # Viterbi生成多项式2
    descrambler: str              # 解扰方式
    cadu_length: int              # CADU长度
    orbital_type: str             # GEO/LEO
    description: str = ""


# 卫星参数表
METEOR_SATS: Dict[str, MeteorSatParams] = {
    # ===== 气象卫星 - 同步轨道 =====
    "gk2a_lrit": MeteorSatParams(
        name="GK-2A LRIT",
        norad_id=43934,
        downlink_freq_hz=1692.14e6,
        symbol_rate=128000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="韩国同步轨道气象卫星，东经128.2度，10分钟出图",
    ),
    "fy4a_lrit": MeteorSatParams(
        name="FY-4A LRIT",
        norad_id=41713,
        downlink_freq_hz=1697e6,
        symbol_rate=90000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="风云四号A星，东经99.5度，LRIT低速率数据",
    ),
    "fy4a_hrit": MeteorSatParams(
        name="FY-4A HRIT",
        norad_id=41713,
        downlink_freq_hz=1681e6,
        symbol_rate=1160000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="风云四号A星HRIT高速率数据",
    ),
    "fy4b_lrit": MeteorSatParams(
        name="FY-4B LRIT",
        norad_id=48701,
        downlink_freq_hz=1697e6,
        symbol_rate=90000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="风云四号B星，东经123.5度",
    ),
    "goes16_lrit": MeteorSatParams(
        name="GOES-16 LRIT",
        norad_id=41864,
        downlink_freq_hz=1692e6,
        symbol_rate=90000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="美国GOES-16气象卫星LRIT",
    ),
    "goes17_lrit": MeteorSatParams(
        name="GOES-17 LRIT",
        norad_id=43098,
        downlink_freq_hz=1692e6,
        symbol_rate=90000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="美国GOES-17气象卫星LRIT",
    ),
    "himawari8_lrit": MeteorSatParams(
        name="Himawari-8 LRIT",
        norad_id=40083,
        downlink_freq_hz=1686e6,
        symbol_rate=90000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="CCDB",
        cadu_length=1024,
        orbital_type="GEO",
        description="日本向日葵8号气象卫星LRIT",
    ),

    # ===== 气象卫星 - 极轨 =====
    "fy3_hrpt": MeteorSatParams(
        name="FY-3 HRPT",
        norad_id=37214,  # FY-3C
        downlink_freq_hz=1704.5e6,
        symbol_rate=4200000,
        modulation="QPSK",
        viterbi_rate=0.5,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="NRZ-M",
        cadu_length=1024,
        orbital_type="LEO",
        description="风云三号极轨卫星HRPT直接下传",
    ),
    "noaa15_apt": MeteorSatParams(
        name="NOAA-15 APT",
        norad_id=25338,
        downlink_freq_hz=137.62e6,
        symbol_rate=2400,
        modulation="AFM",
        viterbi_rate=1.0,
        viterbi_K=0,
        viterbi_g1=0,
        viterbi_g2=0,
        descrambler="none",
        cadu_length=0,
        orbital_type="LEO",
        description="NOAA-15 自动图像传输（模拟）",
    ),
    "noaa19_apt": MeteorSatParams(
        name="NOAA-19 APT",
        norad_id=33591,
        downlink_freq_hz=137.1e6,
        symbol_rate=2400,
        modulation="AFM",
        viterbi_rate=1.0,
        viterbi_K=0,
        viterbi_g1=0,
        viterbi_g2=0,
        descrambler="none",
        cadu_length=0,
        orbital_type="LEO",
        description="NOAA-19 自动图像传输（模拟）",
    ),
    "meteor_m2_hrpt": MeteorSatParams(
        name="Meteor-M2 HRPT",
        norad_id=40001,
        downlink_freq_hz=1700e6,
        symbol_rate=72000,
        modulation="QPSK",           # LRPT 用 QPSK 非 OQPSK
        viterbi_rate=0.5,
        viterbi_K=7,                 # CCSDS 卷积码约束长度 K=7, r=1/2
        # Meteor LRPT 卷积码生成多项式：
        # G1=0x79(八进制171), G2=0x5F(八进制137)。注意 Meteor-M2 的 G2=137 而非
        # 通用 CCSDS 的 133；本 ViterbiDecoder 按 reg 位掩码（bit0=输入）取值。
        viterbi_g1=0x79,   # 171, g(D)=1+D^3+D^4+D^5+D^6
        viterbi_g2=0x5F,   # 137, Meteor-M2 专用第二多项式
        descrambler="NRZ-M",
        cadu_length=1024,
        orbital_type="LEO",
        description="俄罗斯Meteor-M2极轨气象卫星（LRPT 72kbaud QPSK）",
    ),

    # --- METEOR-M2 LRPT 公开下行参数（与 mbdsdr_ai/satdump_adapter.py 一致）---
    #   * 符号率 72000 sym/s QPSK，rrc_alpha=0.5, pll_bw=0.002
    #   * Viterbi 多项式十进制 {79,109} = {0x4F,0x6D}（位反转存储）；
    #     satdump_adapter.LRPT_VITERBI_POLYS=(79,109)
    #   * CADU 1024B、同步字 0x1dcf fc1d
    #   * 成像幅宽: scan_angle=110.1°, image_width=1568
    # ================================================================

    # ===== 卫星电视 =====
    "dvbs_qpsk": MeteorSatParams(
        name="DVB-S QPSK",
        norad_id=0,
        downlink_freq_hz=4e9,  # C/Ku波段，范围大
        symbol_rate=27500000,
        modulation="QPSK",
        viterbi_rate=0.75,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="MPEG",
        cadu_length=188,
        orbital_type="GEO",
        description="DVB-S卫星电视标准（C/Ku波段）",
    ),
    "dvbs2_qpsk": MeteorSatParams(
        name="DVB-S2 QPSK",
        norad_id=0,
        downlink_freq_hz=12e9,
        symbol_rate=30000000,
        modulation="QPSK/8PSK",
        viterbi_rate=0.75,
        viterbi_K=7,
        viterbi_g1=171,
        viterbi_g2=133,
        descrambler="MPEG",
        cadu_length=188,
        orbital_type="GEO",
        description="DVB-S2卫星电视标准（新一代）",
    ),

    # ===== 深空探测 =====
    "lro_sband": MeteorSatParams(
        name="LRO S-band",
        norad_id=37349,
        downlink_freq_hz=2200e6,
        symbol_rate=0,  # 转发器模式
        modulation="Doppler",
        viterbi_rate=1.0,
        viterbi_K=0,
        viterbi_g1=0,
        viterbi_g2=0,
        descrambler="none",
        cadu_length=0,
        orbital_type="Lunar",
        description="月球勘测轨道飞行器S波段多普勒跟踪",
    ),

    # ===== 业余卫星 =====
    "iss_manual": MeteorSatParams(
        name="ISS 业余模式",
        norad_id=25544,
        downlink_freq_hz=145.8e6,
        symbol_rate=1200,
        modulation="AFSK",
        viterbi_rate=1.0,
        viterbi_K=0,
        viterbi_g1=0,
        viterbi_g2=0,
        descrambler="none",
        cadu_length=0,
        orbital_type="LEO",
        description="国际空间站业余无线电（SSTV/包通信）",
    ),
}


def list_meteor_satellites() -> List[Dict]:
    """列出所有支持的气象卫星。"""
    result = []
    for key, sat in METEOR_SATS.items():
        result.append({
            "key": key,
            "name": sat.name,
            "frequency_mhz": sat.downlink_freq_hz / 1e6,
            "symbol_rate_ksps": sat.symbol_rate / 1000,
            "modulation": sat.modulation,
            "orbital_type": sat.orbital_type,
            "description": sat.description,
        })
    return result


def get_satellite_params(key: str) -> Optional[MeteorSatParams]:
    """获取卫星参数。"""
    return METEOR_SATS.get(key.lower())


# ========================================================================
# 信号处理模块
# ========================================================================

# Meteor LRPT 卷积交织（Forney 卷积交织器；NASA LRPT 公开参数：
#   36 interleaver branches, 2048 bits per elementary delay）。
# Meteor LRPT 在卷积编码(rate=1/2)之后做卷积交织，
# 因此接收端必须在 Viterbi 之前先做卷积去交织，否则突发错误无法被
# Viterbi 纠正。
LRPT_DEINT_BRANCHES = 36   # I = INTER_BRANCH_COUNT，去交织分支数
LRPT_DEINT_DELAY = 2048    # J = INTER_BRANCH_DELAY，相邻分支的符号延迟


def convolutional_deinterleave(data: np.ndarray,
                               num_branches: int = LRPT_DEINT_BRANCHES,
                               branch_delay: int = LRPT_DEINT_DELAY) -> np.ndarray:
    """Forney 卷积去交织器（接收端，位于 Viterbi 之前）。

    第 k 个分支的 FIFO 深度取 (num_branches-1-k)*branch_delay，与交织器互补，
    从而把发射端打散到各分支的符号重新聚拢为原始顺序。
    注意：开头 num_branches*(num_branches-1)*branch_delay 个输出为时延预热零，
    之后才是有效数据（交给后续 Viterbi/帧同步吸收）。

    Forney 卷积去交织（CCSDS 131.0-B）。
    """
    data = np.asarray(data)
    # 分支 k 延迟线深度 = (num_branches-1-k)*branch_delay（与交织器互补）
    bufs = [collections.deque([0] * ((num_branches - 1 - k) * branch_delay))
            for k in range(num_branches)]
    out = np.empty_like(data)
    for n, sym in enumerate(data):
        b = n % num_branches
        bufs[b].append(sym)
        out[n] = bufs[b].popleft()
    return out


# ========================================================================
# Meteor LRPT 专用解调链（QPSK/OQPSK）
# ------------------------------------------------------------------------
# 解调链：RRC 匹配滤波插值 → AGC → Costas 环载波恢复 → Gardner 位同步 → 输出软 I/Q。
# 其后级的差分解码、Viterbi、去交织、LRPT 帧解析为标准 LRPT 遥测链。
# ========================================================================

# METEOR LRPT 符号率 72000 sym/s
METEOR_SYM_RATE = 72000
# RRC 滚降 α=0.6
METEOR_RRC_ALPHA = 0.6
# RRC FIR 阶数 64
METEOR_RRC_ORDER = 64
# 插值倍数 4
METEOR_INTERP = 4
# Costas 环带宽 100
METEOR_COSTAS_BW = 100.0
# Costas 环阻尼 1/sqrt(2)
METEOR_COSTAS_DAMP = 1.0 / np.sqrt(2.0)

# LRPT 卷积码（K=7, r=1/2）生成多项式
METEOR_VIT_K = 7
METEOR_VIT_G1 = 0x79   # 八进制 171
METEOR_VIT_G2 = 0x5F   # 八进制 137（Meteor-M2 专用）

# LRPT 帧同步字（24 bit）。接收端在去交织/Viterbi 后字节流中搜索。
LRPT_SYNC_WORD = 0x1DFCDC


def qpsk_symbols_to_dqpsk_bits(symbols: np.ndarray) -> np.ndarray:
    """DQPSK 差分解码：由相邻符号相位差恢复比特。

    meteor LRPT 为差分 QPSK——发射端把比特编码成相邻符号相位增量，
    接收端 z[n]·conj(z[n-1]) 的象限即本次发送的双比特（格雷映射）。
    与 dqpsk_bits_to_symbols 互逆。
    """
    z = np.asarray(symbols, dtype=complex)
    prev = np.concatenate([[1.0 + 0.0j], z[:-1]])
    diff = z * np.conj(prev)
    bits = np.empty(2 * len(z), dtype=np.uint8)
    bits[0::2] = (diff.real < 0).astype(np.uint8)   # I 路象限
    bits[1::2] = (diff.imag < 0).astype(np.uint8)    # Q 路象限
    return bits


def dqpsk_bits_to_symbols(bits: np.ndarray) -> np.ndarray:
    """DQPSK 编码：把双比特转成相位增量并累加成 QPSK 复符号。

    与 qpsk_symbols_to_dqpsk_bits 互逆（往返测试用）。
    """
    bits = np.asarray(bits, dtype=np.uint8)
    n_sym = len(bits) // 2
    i = 1.0 - 2.0 * bits[0::2].astype(float)   # +1/-1
    q = 1.0 - 2.0 * bits[1::2].astype(float)
    rel = (i + 1j * q) / np.sqrt(2.0)           # 相位增量
    # 累加相位：sym[n] = sym[n-1] * rel[n]
    phase = np.exp(1j * np.cumsum(np.angle(rel)))
    return phase


def viterbi_encode(info_bits: np.ndarray, K: int = METEOR_VIT_K,
                   G1: int = METEOR_VIT_G1,
                   G2: int = METEOR_VIT_G2) -> np.ndarray:
    """卷积编码器（与 demod.ViterbiDecoder 的状态转移严格互逆）。

    寄存器模型与 demod.py ViterbiDecoder._build_transitions 一致：
      reg = (state<<1)|bit；g1/g2 = reg 与 G1/G2 的按位与后异或；
      next_state = (state>>1)|(bit<<(K-2))。输出 [g1,g2] 成对。
    """
    state = 0
    coded = []
    for b in np.asarray(info_bits, dtype=np.uint8):
        reg = (state << 1) | int(b)
        g1 = 0
        g2 = 0
        for i in range(K):
            if (G1 >> i) & 1:
                g1 ^= (reg >> i) & 1
            if (G2 >> i) & 1:
                g2 ^= (reg >> i) & 1
        coded.append(g1)
        coded.append(g2)
        state = (state >> 1) | (int(b) << (K - 2))
    return np.asarray(coded, dtype=np.uint8)


def meteor_viterbi_decode(bits: np.ndarray,
                          K: int = METEOR_VIT_K,
                          G1: int = METEOR_VIT_G1,
                          G2: int = METEOR_VIT_G2) -> np.ndarray:
    """Meteor LRPT Viterbi 软判决解码（K=7, r=1/2, G1=0x79, G2=0x5F）。

    自包含正确实现：每步为每个 next_state 记录最佳前序状态，回溯时用前序状态表
    （而非仅决策位）重建路径。寄存器模型与 viterbi_encode 严格互逆。
    bits 为接收编码比特流（0/1 或软值）。返回信息比特。
    """
    n = 1 << (K - 1)
    states = np.arange(n)
    ins = np.array([0, 1])
    reg = (states[:, None] << 1) | ins[None, :]
    g1 = np.zeros((n, 2), dtype=np.int64)
    g2 = np.zeros((n, 2), dtype=np.int64)
    for i in range(K):
        if (G1 >> i) & 1:
            g1 ^= (reg >> i) & 1
        if (G2 >> i) & 1:
            g2 ^= (reg >> i) & 1
    out = np.stack([g1, g2], axis=-1).astype(float)     # (n,2,2)
    nxt = (states[:, None] >> 1) | (ins[None, :] << (K - 2))  # (n,2)

    bits = np.asarray(bits, dtype=float)
    nsym = len(bits) // 2
    pm = np.full(n, np.inf)
    pm[0] = 0.0
    pred = np.zeros((nsym, n), dtype=np.int64)

    for t in range(nsym):
        r = bits[2 * t:2 * t + 2]
        dist = np.abs(out - r[None, None, :]).sum(axis=2)   # (n,2)
        cand = pm[:, None] + dist                            # (n,2)
        newpm = np.full(n, np.inf)
        # 蝶形更新向量化：nxt[:,b] = (s>>1)|(b<<(K-2))，同一目标状态只有
        # s、s^1 两个前驱。原实现每个 t 做 K·2^K 次 Python 赋值
        # （真实 105 s IQ ≈ 1500 万编码比特 → 数小时）；这里每步只做
        # 常数个 numpy 运算，语义/回溯与前驱选择（含并列取先到者）不变。
        for b in (0, 1):
            tgt = nxt[0::2, b]                    # 0..n/2-1
            val2 = cand[:, b].reshape(-1, 2)      # (n/2, 2)
            idx = val2.argmin(axis=1)             # 并列时取 s 较小的前驱
            newpm[tgt] = val2[np.arange(n // 2), idx]
            pred[t, tgt] = 2 * np.arange(n // 2) + idx
        pm = newpm

    state = int(np.argmin(pm))
    dec = np.zeros(nsym, dtype=np.uint8)
    for t in range(nsym - 1, -1, -1):
        p = int(pred[t, state])
        dec[t] = 0 if int(nxt[p, 0]) == state else 1
        state = p
    return dec


def lrpc_build_frame(vcid: int, apid: int, payload: bytes) -> bytes:
    """构造一个 LRPT 帧：同步字(3B) + VCID(1B) + APID(2B) + payload。"""
    head = bytearray()
    head.append((LRPT_SYNC_WORD >> 16) & 0xFF)
    head.append((LRPT_SYNC_WORD >> 8) & 0xFF)
    head.append(LRPT_SYNC_WORD & 0xFF)
    head.append(vcid & 0xFF)
    head.append((apid >> 8) & 0xFF)
    head.append(apid & 0xFF)
    return bytes(head) + bytes(payload)


def lrpt_find_frames(data: bytes, max_frames: int = 64) -> List[Dict]:
    """在字节流中搜索 LRPT 同步字 0x1DFCDC，解析 VCID/APID。

    返回找到的帧列表，每项含 offset/vcid/apid/payload_len。
    """
    sync = bytes([(LRPT_SYNC_WORD >> 16) & 0xFF,
                  (LRPT_SYNC_WORD >> 8) & 0xFF,
                  LRPT_SYNC_WORD & 0xFF])
    frames = []
    start = 0
    while len(frames) < max_frames:
        idx = data.find(sync, start)
        if idx < 0 or idx + 6 > len(data):
            break
        vcid = data[idx + 3]
        apid = (data[idx + 4] << 8) | data[idx + 5]
        frames.append({
            "offset": idx,
            "vcid": vcid,
            "apid": apid,
            "payload_len": len(data) - (idx + 6),
        })
        start = idx + 1
    return frames


def meteor_lrpt_demod(iq: np.ndarray, sample_rate: float) -> Dict:
    """Meteor LRPT 高电平解调骨架（QPSK→差分解码→去交织→Viterbi→帧解析）。

    链路：RRC/Costas/Gardner → DQPSK 差分解码 → 卷积去交织(I=36,J=2048)
    → Viterbi(0x79,0x5F) → LRPT 帧同步。
    返回 dict：symbols/bit_count/frames 摘要；供工具层调用。
    """
    # 采样率硬约束：fs < 2×符号率时 sps 会被静默压到 1，QPSK 符号边界
    # 与 RRC 匹配滤波都不成立；非整数倍则 round 后符号率偏移。显式拒绝。
    sps = int(round(sample_rate / METEOR_SYM_RATE))
    if sps < 2 or abs(sps * METEOR_SYM_RATE - sample_rate) > 1e-6:
        raise ValueError(
            f"Meteor LRPT 要求 fs ≥ 144000 且为 72k 符号率的整数倍，收到 "
            f"fs={sample_rate:g} Hz（按当前采样率取整为 sps={sps}，拒绝静默取整）"
        )
    q = QPSKDemodulator(sps=sps)
    symbols = q.demodulate(np.asarray(iq, dtype=complex))
    bits = qpsk_symbols_to_dqpsk_bits(symbols).astype(np.float64)
    # 去交织（Viterbi 之前，见 deint 链）
    bits = convolutional_deinterleave(bits, LRPT_DEINT_BRANCHES,
                                    LRPT_DEINT_DELAY).astype(np.float64)
    decoded = meteor_viterbi_decode(bits)
    return {
        "symbols": int(len(symbols)),
        "coded_bits": int(len(bits)),
        "decoded_bits": int(len(decoded)),
        "sps": sps,
    }


def qpsk_demodulate(iq: np.ndarray, sps: int) -> np.ndarray:
    """
    QPSK 解调（真实实现，委托给 demod.QPSKDemodulator）。

    链路：RRC 匹配滤波 → Costas 环载波恢复 → Gardner 位同步 → QPSK 星座判决。

    参数:
        iq: 复数IQ采样
        sps: 每符号采样数

    返回:
        解调后的符号序列（复数，±1/√2 星座点）
    """
    if not _HAS_REAL_DEMOD:
        raise RuntimeError("demod.py 不可用，无法进行真实 QPSK 解调")
    demod = QPSKDemodulator(sps=int(sps))
    return demod.demodulate(iq)


def viterbi_decode_demo(bits: np.ndarray, rate: float = 0.5, K: int = 7,
                        G1: int = METEOR_VIT_G1,
                        G2: int = METEOR_VIT_G2) -> np.ndarray:
    """
    Viterbi 解码（真实实现，委托给 demod.ViterbiDecoder）。

    默认生成多项式与 :func:`viterbi_encode` 严格一致（METEOR_VIT_G1/G2，
    0x79/0x5F = 八进制 171/137，Meteor-M2 口径）——此前这里硬编码 171/133
    （十进制位掩码，与编码器不是同一组多项式），自编自解必然解不回来。

    参数:
        bits: 接收的编码比特流（软判决 0-1 浮点或硬判决 0/1）
        rate: 码率（保留参数，目前仅支持 1/2）
        K: 约束长度
        G1/G2: 生成多项式位掩码（默认与编码器一致）

    返回:
        解码后的信息比特
    """
    if not _HAS_REAL_DEMOD:
        raise RuntimeError("demod.py 不可用，无法进行 Viterbi 解码")
    if abs(rate - 0.5) > 1e-6:
        raise NotImplementedError(f"目前仅实现 rate=1/2 Viterbi，收到 rate={rate}")
    dec = ViterbiDecoder(K=K, G1=G1, G2=G2)
    return dec.decode(bits)


def descramble_ccdb(bits: np.ndarray) -> np.ndarray:
    """
    CCDB 解扰（真实实现，委托给 demod.descramble_ccdb）。

    使用 CCSDS 标准生成多项式 x^8 + x^7 + x^5 + x^3 + 1。
    """
    if not _HAS_REAL_DEMOD:
        raise RuntimeError("demod.py 不可用，无法进行 CCDB 解扰")
    return _demod_descramble_ccdb(bits)


def demodulate_lrpt(iq: np.ndarray, sample_rate: float,
                    sat_params: "MeteorSatParams") -> List[np.ndarray]:
    """
    真实 LRPT 解调管道骨架。

    链路：
      1. QPSK 解调（RRC 匹配滤波 → Costas 载波恢复 → Gardner 位同步 → 判决）
      2. 符号转比特（格雷码映射）
      3. 卷积去交织（Forney, I=36, J=2048；Viterbi 之前，见 deint.cpp）
      4. Viterbi 解码（K=7, r=1/2, G1=0x4F/G2=0x6D = CCSDS R2 K7）
      5. 解扰（CCDB 或 NRZ-M，按卫星参数选择）
      6. CADU 帧提取（搜索 ASM 同步字）

    参数:
        iq: 复数 IQ 采样（已由前端下变频到基带）
        sample_rate: 采样率 Hz
        sat_params: 卫星参数（符号率/调制方式/Viterbi 参数/解扰方式）

    返回:
        List[np.ndarray]：提取出的 CADU 比特帧列表；无同步帧时返回空列表
    """
    if not _HAS_REAL_DEMOD:
        raise RuntimeError("demod.py 不可用，无法运行 LRPT 解调管道")
    if sat_params.modulation not in ("QPSK", "OQPSK"):
        # TODO: OQPSK 需在 Costas 前加 OQPSK 偏移对齐；AFM/AFSK 走 APT 模拟链路
        raise NotImplementedError(f"暂不支持调制方式: {sat_params.modulation}")

    sps = max(1, int(round(sample_rate / sat_params.symbol_rate)))

    # 1. QPSK 解调
    q = QPSKDemodulator(sps=sps)
    symbols = q.demodulate(iq)

    # 2. 符号转比特
    bits = q.symbols_to_bits(symbols).astype(np.float64)

    # 3. 卷积去交织（Viterbi 之前）
    # 卷积去交织（Viterbi 之前）— Meteor LRPT 在卷积编码后做卷积交织，
    # 接收端必须先去交织再 Viterbi；否则突发错误无法被 Viterbi 纠正。
    # I=36 分支, 相邻分支延迟 J=2048。
    if sat_params.viterbi_rate < 1.0 and sat_params.viterbi_K > 0:
        bits = convolutional_deinterleave(
            bits, LRPT_DEINT_BRANCHES, LRPT_DEINT_DELAY).astype(np.float64)

    # 4. Viterbi 解码（rate<1 时）
    if sat_params.viterbi_rate < 1.0 and sat_params.viterbi_K > 0:
        dec = ViterbiDecoder(K=sat_params.viterbi_K,
                             G1=sat_params.viterbi_g1,
                             G2=sat_params.viterbi_g2)
        bits = dec.decode(bits).astype(np.float64)

    # 5. 解扰
    if sat_params.descrambler == "CCDB":
        bits = _demod_descramble_ccdb(bits.astype(np.uint8)).astype(np.float64)
    elif sat_params.descrambler == "NRZ-M":
        bits = descramble_nrz_m(bits.astype(np.uint8)).astype(np.float64)
    # TODO: MPEG 解扰（DVB-S）尚未实现

    # 5. CADU 提取
    if sat_params.cadu_length > 0:
        return extract_cadu(bits.astype(np.uint8), sat_params.cadu_length)
    return []


def extract_cadu(bits: np.ndarray, cadu_length: int = 1024) -> List[np.ndarray]:
    """
    从比特流中提取CADU帧。

    搜索ASM（Alternate Special Marker）同步字，然后提取完整帧。
    """
    # 搜索同步字
    ASM = np.array([1,1,0,0,1,0,1,1,1,1,0,0,0,1,0,0,
                     0,1,1,0,0,1,0,1,1,1,1,0,0,0,1,0,
                     0,0,1,1,0,0,1,0,1,1,1,1,0,0,0,1,
                     0,0,0,1,1,0,0,1,0,1,1,1,1,0,0,0], dtype=np.int8)

    cadus = []
    # 向量化 ASM 搜索：逐比特扫描是 O(n·8192)，真实 LRPT 解出的比特流
    # 可达上千万比特且无同步时永不相遇，纯 Python 双循环会跑到数小时。
    # 用 ±1 相关（FFT 卷积）一次找出全部 64 bit 全匹配位置，语义不变。
    sig = np.asarray(bits, dtype=np.float64) * 2.0 - 1.0
    tpl = (ASM.astype(np.float64) * 2.0 - 1.0)
    try:
        from scipy.signal import fftconvolve
        corr = fftconvolve(sig, tpl[::-1], mode="valid")
    except Exception:  # noqa: BLE001 - scipy 缺失时退回 np.correlate
        corr = np.correlate(sig, tpl, mode="valid")
    hits = np.where(corr >= len(ASM) - 0.5)[0]
    next_ok = 0
    for hit in hits:
        hit = int(hit)
        if hit < next_ok:
            continue
        frame_end = min(hit + cadu_length * 8, len(bits))
        cadus.append(bits[hit:frame_end])
        next_ok = frame_end
    return cadus


# ========================================================================
# 图像合成
# ========================================================================

#: LRPT_FRAME_SYNC（0x1DFCDC）的字节形态，与 lrpc_build_frame 帧布局一致
_LRPT_FRAME_SYNC_BYTES = bytes([(LRPT_SYNC_WORD >> 16) & 0xFF,
                                (LRPT_SYNC_WORD >> 8) & 0xFF,
                                LRPT_SYNC_WORD & 0xFF])


def _cadu_item_to_bytes(item, as_bits: Optional[bool] = None) -> bytes:
    """CADU 条目归一化为字节流。

    - bytes/bytearray/memoryview → 原样；
    - 数值数组：全取值 ∈ [0,1] 且长度为 8 的倍数 → 视为 0/1 位流，
      按 MSB-first 打包（extract_cadu 的产出即此形态）；
    - uint8 数组 → 逐字节。
    ``as_bits`` 可显式覆盖自动判定（全 0/1 的真实字节帧属病态输入，
    调用方比启发式更了解自己的数据）。
    """
    if isinstance(item, (bytes, bytearray, memoryview)):
        return bytes(item)
    arr = np.asarray(item)
    if arr.size == 0:
        return b""
    flat = arr.ravel()
    if as_bits is None:
        as_bits = (np.issubdtype(flat.dtype, np.number)
                   and flat.size % 8 == 0 and flat.size >= 8
                   and float(np.max(flat)) <= 1.0
                   and float(np.min(flat)) >= 0.0)
    if as_bits:
        return np.packbits((flat > 0).astype(np.uint8), bitorder="big").tobytes()
    if np.issubdtype(flat.dtype, np.uint8):
        return flat.tobytes()
    raise ValueError(f"无法归一化的 CADU 条目类型: dtype={flat.dtype}")


def compose_visible_image(
    cadu_data: List[np.ndarray],
    *,
    sync: bytes = _LRPT_FRAME_SYNC_BYTES,
    header_len: int = 3,
    target_apid: Optional[int] = None,
    as_bits: Optional[bool] = None,
    quant_tables: Optional[Dict[int, np.ndarray]] = None,
    max_frames: int = 4096,
) -> Optional[np.ndarray]:
    """从 LRPT 帧合成可见光云图（真实熵解码，完整才出图）。

    帧布局与 :func:`lrpc_build_frame` 一致::

        [同步字 sync][VCID 1B][APID 2B][RFC 2435 图像段载荷]

    处理链（各环节均复用仓内既有、已被测试钉住的组件）：
      1. 条目归一化（0/1 位流按 MSB-first 打包，字节型原样）；
      2. 去同步字与 vcid/apid 头，按 APID 归组（LRPT 每通道一个 APID，
         见 lrpt_render.APID_TO_CHANNEL）；
      3. 段载荷交 :func:`lrpt_vcdu.reassemble_meteor_scan` 按
         fragment_offset 重组（RFC 2435 口径）；
      4. 交 :func:`lrpt_huffman.decode_meteor_scan` 做 K.3 表熵解码 + IDCT，
         返回 (H,W) 灰度或 (H,W,3) 彩色 uint8 数组。

    参数（上游位级口径不一，全部具名可覆盖）：
      sync       : 帧首同步字。默认 LRPT_FRAME_SYNC（0x1DFCDC）。
                   传 b"" 表示条目已是去同步字的裸载荷。
      header_len : 同步字后、图像段前的头部字节数。默认 3（vcid 1B + apid 2B，
                   lrpc_build_frame 口径）；传 0 表示无头。
      target_apid: 只重组该 APID 的段。None = 取段数最多的 APID。
      as_bits    : 强制按位流/字节解释条目；None = 自动判定。
      quant_tables: 显式量化表 {0:luma,1:chroma}（zigzag 序）；None = 按
                   首段 Q 字段走 IJG 公式。

    诚实空态：无输入 / 无同步 / 段不全（有洞或缺首段）/ 熵解码失败 →
    返回 None 并记录原因。**绝不返回半幅图或伪造图**。
    """
    from .lrpt_huffman import decode_meteor_scan
    from .lrpt_vcdu import reassemble_meteor_scan

    if not cadu_data:
        logger.warning("compose_visible_image: 无 CADU 输入，返回 None")
        return None

    by_apid: Dict[int, List[bytes]] = {}
    headless: List[bytes] = []
    n_empty = n_no_sync = n_short = 0

    for item in list(cadu_data)[:max_frames]:
        raw = _cadu_item_to_bytes(item, as_bits=as_bits)
        if not raw:
            n_empty += 1
            continue
        if sync:
            if not raw.startswith(sync):
                n_no_sync += 1
                continue
            body = raw[len(sync):]
        else:
            body = raw
        if header_len:
            if len(body) <= header_len:
                n_short += 1
                continue
            if header_len >= 3:
                apid = (int(body[1]) << 8) | int(body[2])
                by_apid.setdefault(apid, []).append(body[header_len:])
            else:
                headless.append(body[header_len:])
        else:
            headless.append(body)

    if not by_apid and not headless:
        logger.warning(
            "compose_visible_image: 无可解析帧（空 %d / 无同步 %d / 过短 %d，共 %d）→ None",
            n_empty, n_no_sync, n_short, len(cadu_data))
        return None

    # 选流：显式 target_apid 优先；否则取段数最多的 APID（多通道各自是
    # 独立 JPEG 流，混流必然重组失败——宁可明确选一条也不搅混）。
    if by_apid:
        if target_apid is not None:
            segs = by_apid.get(target_apid)
            if not segs:
                logger.warning(
                    "compose_visible_image: 目标 APID %d 无段（实际 APID: %s）→ None",
                    target_apid, sorted(by_apid))
                return None
        else:
            target_apid = max(by_apid, key=lambda a: len(by_apid[a]))
            segs = by_apid[target_apid]
    else:
        segs = headless

    scan = reassemble_meteor_scan(segs)
    if not getattr(scan, "complete", False):
        logger.warning(
            "compose_visible_image: 段重组不完整（%s；段 %d，空洞 %d）→ None，"
            "不出半幅图", getattr(scan, "reason", ""), len(segs),
            int(getattr(scan, "num_gaps", 0) or 0))
        return None

    try:
        img = decode_meteor_scan(scan, quant_tables)
    except Exception as e:  # noqa: BLE001（LrptJpegError 家族 + 尾部残缺）
        logger.warning("compose_visible_image: 熵解码失败 %s: %s → None",
                       type(e).__name__, e)
        return None

    arr = getattr(img, "image", None)
    if arr is None:
        logger.warning("compose_visible_image: 解码器未给出像素数组 → None")
        return None
    arr = np.asarray(arr)
    if arr.size == 0:
        logger.warning("compose_visible_image: 解码产物为空数组 → None")
        return None
    return arr


# ---------------------------------------------------------------------------
# CADU 帧同步字口径诊断（只读，不改数据、不猜格式）
# ---------------------------------------------------------------------------
#: 仓内 LRPT 链路存在**多套互不兼容**的帧首约定，各写各的：
#:   lrpc_simplified_3b  : lrpc_build_frame / compose_visible_image 默认的简化帧
#:   satdump_cadu_4b     : lrpt_vcdu.LRPT_CADU_SYNC（SatDump 风格 CADU）
#:   ccsds_asm_4b        : lrpt_fec / 标准 CCSDS ASM 0x1ACFFC1D
#:   meteor_sat_asm_8b   : 本文件 extract_cadu 里 64 bit ASM 位流的字节形态
#: 这里逐个登记只用于**报准失败原因**：上游 demodulate_lrpt 产出的帧喂给
#: compose_visible_image 时，若帧首不是第一套，图像层会把每一帧都判成
#: "无同步" → None，旧文案却说成"段不全或数据损坏"，把格式错报成信号差。
#: 未对齐的约定不得自动"纠正"或补假头；诊断与反证见
#: ``tests/test_lrpt_frame_convention.py``，未验证边界登记在
#: ``docs/pending-patches/2026-11-06-lrpt-frame-convention-not-verified.md``。
LRPT_SYNC_CONVENTIONS: Dict[str, bytes] = {
    "lrpc_simplified_3b": _LRPT_FRAME_SYNC_BYTES,
    "satdump_cadu_4b": bytes.fromhex("1dcffc1d"),
    "ccsds_asm_4b": bytes.fromhex("1acffc1d"),
    "meteor_sat_asm_8b": bytes.fromhex("cbc465e232f11978"),
}


def probe_cadu_sync(cadus, max_frames: int = 64) -> Dict:
    """诊断 CADU 帧首属于哪套同步字约定，**不修改任何数据**。

    返回 ``n_frames / counts / best / compose_compatible / n_unknown /
    head_hex``。``compose_compatible`` 仅在帧首是 ``lrpc_build_frame`` 的
    3B ``1DFCDC`` 时为 True —— 那是 :func:`compose_visible_image` 默认能
    解析的唯一格式；其余一律 False，调用方必须如实报"帧约定未对齐"，
    不许把 None 归咎于"段不全"。

    位流条目按 :func:`_cadu_item_to_bytes` 的同一口径归一（MSB-first），
    与图像层读取完全一致，避免探针自己又造一套解释。
    """
    counts = {name: 0 for name in LRPT_SYNC_CONVENTIONS}
    heads: List[str] = []
    n_frames = 0
    n_unknown = 0
    for item in list(cadus)[:max_frames]:
        try:
            raw = _cadu_item_to_bytes(item)
        except Exception:  # noqa: BLE001（不可归一化也只算未知）
            n_unknown += 1
            continue
        n_frames += 1
        if not raw:
            n_unknown += 1
            continue
        if len(heads) < 3:
            heads.append(raw[:8].hex())
        hit = None
        for name, sync in LRPT_SYNC_CONVENTIONS.items():
            if raw.startswith(sync) and (
                    hit is None
                    or len(sync) > len(LRPT_SYNC_CONVENTIONS[hit])):
                hit = name
        if hit is None:
            n_unknown += 1
        else:
            counts[hit] += 1
    best = max(counts, key=lambda k: counts[k]) if n_frames else None
    if best is not None and counts[best] == 0:
        best = None
    return {
        "n_frames": n_frames,
        "counts": counts,
        "best": best,
        "compose_compatible": best == "lrpc_simplified_3b",
        "n_unknown": n_unknown,
        "head_hex": heads,
    }


# ========================================================================
# LRO 月球轨道与多普勒定轨
# ========================================================================

# 月球基本参数
MOON_RADIUS = 1737.4e3  # m
MOON_MU = 4.9048695e12  # m^3/s^2
MOON_GRAV = 1.62  # m/s^2


class LROOrbit:
    """
    LRO（月球勘测轨道飞行器）轨道模型。

    简化的月球轨道模型，用于多普勒定轨演示。
    实际LRO轨道是低月球轨道（~50km高度），近圆形。
    """

    def __init__(self, altitude_km: float = 50.0, inclination_deg: float = 90.0):
        self.altitude = altitude_km * 1000
        self.radius = MOON_RADIUS + self.altitude
        self.inclination = np.radians(inclination_deg)

        # 计算轨道周期（开普勒第三定律）
        n = np.sqrt(MOON_MU / self.radius**3)  # 平均运动角速度
        self.period = 2 * np.pi / n
        self.mean_motion = n

    def position(self, t: float) -> np.ndarray:
        """
        计算LRO在月固坐标系中的位置。

        参数:
            t: 时间（秒，从升交点开始）

        返回:
            位置向量 (x, y, z)，单位米
        """
        # 简化：圆形轨道，轨道面倾角i
        n = self.mean_motion
        theta = n * t  # 轨道角

        # 在轨道平面内的位置
        x_orbit = self.radius * np.cos(theta)
        y_orbit = self.radius * np.sin(theta)

        # 旋转到月固坐标系（考虑倾角）
        x = x_orbit
        y = y_orbit * np.cos(self.inclination)
        z = y_orbit * np.sin(self.inclination)

        return np.array([x, y, z])

    def velocity(self, t: float) -> np.ndarray:
        """计算LRO速度。"""
        n = self.mean_motion
        theta = n * t

        vx = -self.radius * n * np.sin(theta)
        vy = self.radius * n * np.cos(theta) * np.cos(self.inclination)
        vz = self.radius * n * np.cos(theta) * np.sin(self.inclination)

        return np.array([vx, vy, vz])


def doppler_shift(
    sat_pos: np.ndarray,
    sat_vel: np.ndarray,
    station_pos: np.ndarray,
    freq_hz: float,
) -> float:
    """
    计算多普勒频移。

    参数:
        sat_pos: 卫星位置向量
        sat_vel: 卫星速度向量
        station_pos: 地面站位置向量
        freq_hz: 载波频率

    返回:
        多普勒频移（Hz）
    """
    c = 299792458.0  # 光速

    # 视线方向
    los = sat_pos - station_pos
    los_norm = np.linalg.norm(los)
    los_unit = los / los_norm

    # 径向速度
    radial_velocity = np.dot(sat_vel, los_unit)

    # 多普勒频移
    doppler = -radial_velocity / c * freq_hz

    return doppler


def ekf_orbit_determination(
    observations: List[Tuple[float, float]],
    initial_state: np.ndarray,
    Q: np.ndarray,
    R: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    扩展卡尔曼滤波（EKF）定轨。

    参数:
        observations: [(时间, 多普勒观测值), ...]
        initial_state: 初始状态 [x, y, z, vx, vy, vz]
        Q: 过程噪声协方差
        R: 测量噪声协方差

    返回:
        (估计状态序列, 协方差序列)
    """
    n = len(initial_state)
    x = initial_state.copy()
    P = np.eye(n) * 1000  # 初始协方差

    states = []
    covs = []

    dt = observations[1][0] - observations[0][0] if len(observations) > 1 else 1.0

    for t, y in observations:
        # 预测步
        # 简化的状态转移（匀速运动）
        F = np.eye(n)
        F[0, 3] = dt
        F[1, 4] = dt
        F[2, 5] = dt

        x_pred = F @ x
        P_pred = F @ P @ F.T + Q

        # 更新步
        # 观测模型：h(x) = 多普勒频移
        # 简化：直接用位置差的径向速度
        H = np.zeros((1, n))  # 观测矩阵（简化）
        H[0, 3:6] = [0, 0, 1]  # 观测z方向速度

        # 卡尔曼增益
        S = H @ P_pred @ H.T + R
        K = P_pred @ H.T @ np.linalg.inv(S)

        # 更新状态
        innovation = y - H @ x_pred
        x = x_pred + (K.flatten() * innovation[0])
        P = (np.eye(n) - K @ H) @ P_pred

        states.append(x.copy())
        covs.append(P.copy())

    return np.array(states), np.array(covs)
