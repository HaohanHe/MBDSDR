# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 风云系列气象卫星接收管道
================================================================

依据公开下行格式与标准独立实现，覆盖两个下行星系：

第一部分  FY-4A/4B LRIT/HRIT（静止轨道）
------------------------------------------
  * FY-4A 定点 104.7°E，FY-4B 定点 133.0°E。
  * 物理层（FY-4 LRIT/HRIT 公开下行参数，DVB-S2 物理层）：
      - fengyun4_a_lrit : 1697.0 MHz, 90,000 sym/s, DVB-S2 QPSK modcod=3, RRC α=0.25
      - fengyun4_b_lrit : 1697.0 MHz, 120,000 sym/s, DVB-S2 QPSK modcod=10, RRC α=0.25
      - fengyun4_a_hrit23: 1679.0 MHz, 1,000,000 sym/s, DVB-S2 QPSK modcod=9
    已取得真实 VCDU 后可走经典 CCSDS 链路（VCDU→TP_PDU→SessionPDU），与
    GOES 共用传输层并替换 FY-4 文件头。DVB-S2 目前支持已同步 PL 符号的 QPSK
    →LDPC/BCH→BBHEADER/DATAFIELD，以及 BBFRAME→VCDU 重组
    （`mbdsdr_ai/dvbs2_datafield.py`，P5.1）；raw IQ 的定时/载波恢复仍未实现，
    因此真实 FY-4 空口 IQ 尚不能直接解。
  * FY-4 专用文件头（依据 FY-4 xRIT 公开格式）：
      - ImageInformationRecord (type=1)：卫星名/仪器名/位深/列行/段号/压缩信息
      - ImageNavigationRecord   (type=2)：投影名 + 4 个 float 缩放/偏移
      - KeyHeader               (type=7)
    与 GOES 的 ImageStructureRecord(type=1) 字段布局不同，需单独解析。
  * 段重组：按段号与段内行偏移，把该段像素拷贝到整图对应像素位置。
  * 图像压缩：FY-4 AGRI 实际用 JPEG2000（找 J2K 码流 0xFF4F 起始偏移后解压）。
    本模块合成测试使用未压缩直通路径，真实链路需接 OpenJPEG。

第二部分  FY-3D/E/F HRPT（极轨）
----------------------------------
  * 836 km 太阳同步极轨。HRPT 帧格式：
      60-bit 同步字 0x0A116FD719D83C95，6 个 10-bit 同步字，
      每小帧 11090 个 10-bit 字，665.4 kbps BPSK（NOAA MetOp HRPT 公开帧格式）。
  * 本模块实现经典 665.4kbps BPSK HRPT 小帧格式与 AVHRR 式通道提取。
  * 极轨跟踪：复用 mbdsdr_ai/orbit.py 的 SGP4 传播 + 站心 ENU 坐标变换，
    提供 TLE 驱动的天线指向（方位/仰角）与多普勒补偿接口。

依据标准：DVB-S2 物理层（EN 302 307）、CCSDS 101/131 系列、FY-4/FY-3 公开下行格式、
NOAA HRPT 公开帧格式。SatDump（https://www.satdump.org/）仅作技术参考与致谢，
本仓未包含其源代码。无 key/token。
"""

from __future__ import annotations

import os
import struct
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .goes_lrit import (  # noqa: E402
    VCDU,
    VCDU_LEN,
    TP_PDU_HEADER_BYTES,
    FILL_APID,
    MPDU_NO_PACKET,
    crc16_ccitt,
    parse_lrit_headers,          # 复用 CCSDS PrimaryHeader 解析
    PRIMARY_HEADER_LEN,
    LRITParser,
)
from .satdump_adapter import (    # 复用 NOAA HRPT 帧同步骨架
    HRPTDecoder,
    HRPT_MINOR_FRAME_WORDS,
    HRPT_SYNC_WORD_COUNT,
    HRPT_BITS_PER_WORD,
    HRPT_SYNC_WORDS,
    HRPT_MINOR_FRAME_SYNC,
    HRPT_SYMBOL_RATE,
)
from .station import station_from_config

logger = logging.getLogger(__name__)

# ============================================================================
# 卫星位置与下行频率元信息
# FY 下行参数（公开下行格式 / 题目给定）
# ============================================================================

#: FY-4A 定点经度（题目给定）
FY4A_SUB_LONGITUDE_DEG = 104.7
#: FY-4B 定点经度（题目给定）
FY4B_SUB_LONGITUDE_DEG = 133.0

#: FY-4 LRIT 下行频率 Hz（FengYun-4.json fengyun4_a_lrit/fengyun4_b_lrit: 1697e6）
FY4_LRIT_FREQ_HZ = 1697e6
#: FY-4 HRIT 下行频率 Hz（FengYun-4.json fengyun4_a_hrit23: 1679e6）
FY4_HRIT_FREQ_HZ = 1679e6

#: FY-4A LRIT 符号率 sym/s（FengYun-4.json: symbolrate=90e3, rrc_alpha=0.25）
FY4A_LRIT_SYMBOL_RATE = 90_000
#: FY-4B LRIT 符号率 sym/s（FengYun-4.json: symbolrate=120e3, rrc_alpha=0.25）
FY4B_LRIT_SYMBOL_RATE = 120_000
#: FY-4A HRIT 符号率 sym/s（FengYun-4.json: symbolrate=1e6, rrc_alpha=0.25）
FY4A_HRIT_SYMBOL_RATE = 1_000_000
#: DVB-S2 成形滚降（FengYun-4.json: rrc_alpha=0.25）
FY4_RRC_ALPHA = 0.25

#: FY-3 HRPT 符号率 bps（公开 HRPT 帧格式）
FY3_HRPT_SYMBOL_RATE = HRPT_SYMBOL_RATE  # 665_400 bps
#: FY-3 HRPT 标称下行频率 Hz（题目给定 S 波段 ~1.7 GHz；真实 AHRPT 在 X 波段见文件头注释）
FY3_HRPT_FREQ_HZ = 1_700_000_000.0


# ============================================================================
# FY-4 xRIT 专用文件头解析
# FY-4 xRIT 文件头（依据 FY-4 LRIT 公开格式）
# ============================================================================

#: FY-4 专用记录类型码
FY4_H_IMAGE_INFORMATION = 1   # ImageInformationRecord::TYPE
FY4_H_IMAGE_NAVIGATION = 2   # ImageNavigationRecord::TYPE
FY4_H_KEY = 7                 # KeyHeader::TYPE


@dataclass
class FY4ImageInfo:
    """FY-4 ImageInformationRecord 解包结果。

    位/字节布局（大端，FY-4 ImageInformationRecord 公开格式）：
        data[0]       type (=1)
        data[1..2]    record_length (BE u16，含 type+length 三字节)
        data[3..11]   satellite_name (9 ASCII)
        data[12..18]  instrument_name (7 ASCII)
        data[19]      bit_per_pixel
        data[20..21]  columns_count (BE u16)
        data[22..23]  lines_count (BE u16)
        data[24]      compression_flag
        data[25]      channel_number
        data[26]      total_segment_count
        data[27]      current_segment_number
        data[28]      current_segment_pos
        data[29..30]  current_segment_line_pos (BE u16)
        data[31]      compressed_info: bit7=algo, bit6=lossless, bit0-4=level
    """

    satellite_name: str = ""
    instrument_name: str = ""
    bit_per_pixel: int = 0
    columns: int = 0
    lines: int = 0
    compression_flag: int = 0
    channel_number: int = 0
    total_segments: int = 0
    current_segment_number: int = 0
    current_segment_pos: int = 0
    current_segment_line_pos: int = 0
    comp_algo: int = 0
    comp_lossless: int = 0
    comp_level: int = 0


def parse_fy4_image_information(data: bytes) -> FY4ImageInfo:
    """解析 FY-4 ImageInformationRecord。

    data 指向该记录起点（含 type+length）。
    """
    if len(data) < 32 or data[0] != FY4_H_IMAGE_INFORMATION:
        raise ValueError("不是 FY-4 ImageInformationRecord (type=1)")
    out = FY4ImageInfo()
    out.satellite_name = bytes(data[3:12]).rstrip(b"\x00").decode("ascii", "replace")
    out.instrument_name = bytes(data[12:19]).rstrip(b"\x00").decode("ascii", "replace")
    out.bit_per_pixel = data[19]
    out.columns = (data[20] << 8) | data[21]
    out.lines = (data[22] << 8) | data[23]
    out.compression_flag = data[24]
    out.channel_number = data[25]
    out.total_segments = data[26]
    out.current_segment_number = data[27]
    out.current_segment_pos = data[28]
    out.current_segment_line_pos = (data[29] << 8) | data[30]
    out.comp_algo = data[31] >> 7
    out.comp_lossless = (data[31] >> 6) & 1
    out.comp_level = data[31] & 0b111111
    return out


def build_fy4_image_information(
    satellite_name: str,
    instrument_name: str,
    bit_per_pixel: int,
    columns: int,
    lines: int,
    compression_flag: int,
    channel_number: int,
    total_segments: int,
    current_segment_number: int,
    current_segment_pos: int,
    current_segment_line_pos: int,
    comp_algo: int = 0,
    comp_lossless: int = 0,
    comp_level: int = 0,
) -> bytes:
    """构造 FY-4 ImageInformationRecord（与 parse_fy4_image_information 互逆）。"""
    b = bytearray(32)
    b[0] = FY4_H_IMAGE_INFORMATION
    b[1] = (32 >> 8) & 0xFF
    b[2] = 32 & 0xFF
    sn = satellite_name.encode("ascii").ljust(9, b"\x00")[:9]
    ins = instrument_name.encode("ascii").ljust(7, b"\x00")[:7]
    b[3:12] = sn
    b[12:19] = ins
    b[19] = bit_per_pixel
    b[20] = (columns >> 8) & 0xFF
    b[21] = columns & 0xFF
    b[22] = (lines >> 8) & 0xFF
    b[23] = lines & 0xFF
    b[24] = compression_flag
    b[25] = channel_number
    b[26] = total_segments
    b[27] = current_segment_number
    b[28] = current_segment_pos
    b[29] = (current_segment_line_pos >> 8) & 0xFF
    b[30] = current_segment_line_pos & 0xFF
    b[31] = ((comp_algo & 1) << 7) | ((comp_lossless & 1) << 6) | (comp_level & 0b111111)
    return bytes(b)


# ============================================================================
# FY-4 xRIT 文件组帧器（编码侧）
#   PrimaryHeader(16B) + FY-4 ImageInformationRecord(32B) + 图像数据
# ============================================================================

def build_fy4_xrit_file(
    image_info: bytes,
    image_data: bytes,
    file_type: int = 0,
    annotation: str = "",
) -> bytes:
    """组装一个完整的 FY-4 xRIT 段文件。

    布局：PrimaryHeader(16) + ImageInformationRecord(32) + [AnnotationRecord] + 数据。
    PrimaryHeader 字段布局与 CCSDS 标准一致（goes_lrit.parse_lrit_headers 可解析）：
      byte0=0, byte3=fileType, bytes4-7=totalHeaderLength(BE u32),
      bytes8-15=dataLengthBits(BE u64)。
    """
    body = bytearray()
    # 可选 AnnotationRecord (type=4)，紧跟 ImageInformationRecord 之后
    ann_record = b""
    if annotation:
        ann = annotation.encode("ascii")
        ann_len = 3 + len(ann)
        ann_record = bytes([4, (ann_len >> 8) & 0xFF, ann_len & 0xFF]) + ann

    total_header = PRIMARY_HEADER_LEN + len(image_info) + len(ann_record)
    data_bits = len(image_data) * 8

    ph = bytearray(PRIMARY_HEADER_LEN)
    ph[0] = 0  # type = PrimaryHeader
    ph[3] = file_type
    ph[4:8] = struct.pack(">I", total_header)
    ph[8:16] = struct.pack(">Q", data_bits)

    return bytes(ph) + image_info + ann_record + image_data


# ============================================================================
# CCSDS 传输层编码器（与 goes_lrit._VirtualChannel / _SessionPDU 互逆）
#   file_bytes → TP_PDU（CCSDS 源包 + CRC16）→ M_PDU → 892B VCDU
# ============================================================================

def _build_tpdu(file_bytes: bytes, apid: int, seq_flag: int, seq_count: int,
                first: bool) -> bytes:
    """组一个 CCSDS TP_PDU。

    与 goes_lrit.TransportPDU.parse_header / verify_crc 互逆：
      - 6B 主头：version(3)=0|type(1)=0|secHdr(1)=0|apid(11)；seqFlag(2)|seqCount(14)；
        packetDataLength(16 BE) = 后续字节数 - 1。
      - payload：首包前补 10 字节填充（CCSDS SessionPDU 约定），
        再跟文件数据；末尾 2 字节 CRC-16/CCITT（覆盖 payload 不含 CRC）。
    """
    payload = (b"\x00" * 10 if first else b"") + file_bytes
    crc = crc16_ccitt(payload)
    body = payload + crc.to_bytes(2, "big")   # body = CCSDS 头之后的全部字节
    pkt_len = len(body) - 1                     # packetDataLength = body 字节数 - 1
    h0 = (0 << 5) | ((apid >> 8) & 0x07)        # version=0,type=0,secHdr=0
    h1 = apid & 0xFF
    h2 = (seq_flag << 6) | ((seq_count >> 8) & 0x3F)
    h3 = seq_count & 0xFF
    h4 = (pkt_len >> 8) & 0xFF
    h5 = pkt_len & 0xFF
    return bytes([h0, h1, h2, h3, h4, h5]) + body


def file_to_vcdus(file_bytes: bytes, scid: int = 0x20, vcid: int = 1,
                  apid: int = 0x10, chunk: int = 1000) -> List[bytes]:
    """把一个完整 xRIT 文件封装成一串 892B VCDU（编码侧，与 LRITParser.feed_vcdu 互逆）。

    封装规则严格对齐 goes_lrit 解码：
      - VCDU 892B：6B 头(version/scid/vcid/counter/reserved) + 886B M_PDU；
        版本号固定为 CCSDS AOS 的 '01'（=1），与 dvbs2_datafield 的
        VCDU_VALID_VERSION 同一口径；
      - M_PDU 前 2B = first_header_pointer（高 3 位在 byte6，低 8 位在 byte7）；
      - M_PDU 数据区 884B；TP_PDU 可跨 VCDU 切分（解码器 in_progress 续接）。
    """
    # 1) 把文件切成若干 TP_PDU
    tpdus: List[bytes] = []
    n = len(file_bytes)
    offset = 0
    seq = 0
    while offset < n:
        seg = file_bytes[offset:offset + chunk]
        first = (offset == 0)
        last = (offset + chunk >= n)
        if first and last:
            seq_flag = 3   # 整包在一个 TP_PDU
        elif first:
            seq_flag = 1   # 第一段
        elif last:
            seq_flag = 2   # 末段
        else:
            seq_flag = 0   # 续段
        tpdus.append(_build_tpdu(seg, apid, seq_flag, seq, first))
        seq += 1
        offset += chunk

    # 2) 把 TP_PDU 字节流按 M_PDU 884B 装填，正确计算 first_header_pointer
    MPDU_DATA = 884  # 892 - 6(VCDU头) - 2(M_PDU头)
    vcdus: List[bytes] = []
    ti = 0                 # 当前正在装填的 TP_PDU 序号
    off = 0                # 该 TP_PDU 已取字节数
    counter = 0
    while ti < len(tpdus):
        mpdu = bytearray(MPDU_DATA)
        fill = 0
        # 起始处是否在跨 VCDU 的 TP_PDU 中途？是 → 这些字节是续接，fhp 指向其后
        if off > 0:
            blob = tpdus[ti]
            take = min(len(blob) - off, MPDU_DATA)
            mpdu[0:take] = blob[off:off + take]
            fill = take
            off += take
            if off >= len(blob):
                ti += 1
                off = 0
            fhp = fill       # 续接字节之后才是新 TP_PDU 起点
        else:
            fhp = 0
        # 装填新 TP_PDU
        while fill < MPDU_DATA and ti < len(tpdus):
            blob = tpdus[ti]
            chunkb = blob[off:]
            take = min(len(chunkb), MPDU_DATA - fill)
            mpdu[fill:fill + take] = chunkb[:take]
            fill += take
            off += take
            if off >= len(blob):
                ti += 1
                off = 0
        # 组 VCDU 头
        vcdu = bytearray(VCDU_LEN)
        vcdu[0] = (1 << 6) | ((scid >> 2) & 0x3F)   # version='01' (CCSDS AOS)
        vcdu[1] = ((scid & 0x03) << 6) | (vcid & 0x3F)
        vcdu[2] = (counter >> 16) & 0xFF
        vcdu[3] = (counter >> 8) & 0xFF
        vcdu[4] = counter & 0xFF
        vcdu[5] = 0
        vcdu[6] = (fhp >> 8) & 0x07
        vcdu[7] = fhp & 0xFF
        vcdu[8:8 + MPDU_DATA] = mpdu
        vcdus.append(bytes(vcdu))
        counter += 1
    return vcdus


# ============================================================================
# FY-4 段重组（解码侧）
# FY-4 图像段重组（依据 FY-4 LRIT 分段公开格式）
# ============================================================================

@dataclass
class FY4Image:
    """重组完成的 FY-4 AGRI 灰度图。"""
    width: int
    height: int
    channels: int
    pixels: np.ndarray            # uint8 / uint16, shape=(height, width)
    channel: int = 0
    satellite: str = ""


class FY4SegmentAssembler:
    """把多个 FY-4 xRIT 段文件按 ImageInformationRecord 拼成整图。

    布局规则（按段号与段内行偏移拼接）：
      - init: 整图宽 = columns_count，高 = lines_count * total_segments；
      - pushSegment: 把该段 data 按 seg_width*current_segment_line_pos 像素偏移
        整段 memcpy 到整图（imemcpy 按像素线性拷贝）。
    """

    def __init__(self) -> None:
        #: channel_number -> 待收段
        self._pending: Dict[int, Dict[int, Tuple[FY4ImageInfo, bytes]]] = {}

    def add_segment_file(self, file_buf: bytes) -> Optional[FY4Image]:
        """喂入一个完整 FY-4 xRIT 段文件；凑齐则返回整图。"""
        h = parse_lrit_headers(file_buf)
        if h.file_type != 0:
            return None
        # 找 FY-4 ImageInformationRecord (type=1) 的位置
        pos = PRIMARY_HEADER_LEN
        fy4_info: Optional[FY4ImageInfo] = None
        while pos + 3 <= h.total_header_length and pos < len(file_buf):
            rtype = file_buf[pos]
            rlen = (file_buf[pos + 1] << 8) | file_buf[pos + 2]
            if rlen == 0:
                break
            if rtype == FY4_H_IMAGE_INFORMATION:
                fy4_info = parse_fy4_image_information(file_buf[pos:pos + rlen])
                break
            pos += rlen
        if fy4_info is None:
            return None

        data = bytes(file_buf[h.total_header_length:])
        bpp = fy4_info.bit_per_pixel
        w = fy4_info.columns
        rows_per_seg = fy4_info.lines
        total_seg = fy4_info.total_segments

        pool = self._pending.setdefault(fy4_info.channel_number, {})
        pool[fy4_info.current_segment_pos] = (fy4_info, data)
        if len(pool) < total_seg:
            return None

        # 凑齐 → 拼接
        dtype = np.uint16 if bpp > 8 else np.uint8
        height = rows_per_seg * total_seg
        canvas = np.zeros((height, w), dtype=dtype)
        for seg_pos, (info, sdata) in pool.items():
            y0 = info.current_segment_line_pos
            # 该段 = rows_per_seg 行 × w 列
            if bpp == 8:
                seg = np.frombuffer(sdata[: rows_per_seg * w], dtype=np.uint8)
                seg = seg.reshape(rows_per_seg, w)
            elif bpp == 10 or bpp == 16:
                raw = np.frombuffer(sdata[: rows_per_seg * w * 2], dtype=np.uint8)
                # 大端 16-bit
                val = (raw[0::2].astype(np.uint16) << 8) | raw[1::2].astype(np.uint16)
                seg = val.reshape(rows_per_seg, w)
            else:
                continue
            end = min(y0 + rows_per_seg, height)
            canvas[y0:end, :] = seg[: end - y0, :]
        self._pending.pop(fy4_info.channel_number, None)

        if bpp > 8:
            # 高位右移到 8bit 便于 PNG 显示
            canvas8 = (canvas >> 8).astype(np.uint8)
        else:
            canvas8 = canvas
        return FY4Image(
            width=w, height=height, channels=1, pixels=canvas8,
            channel=fy4_info.channel_number, satellite=fy4_info.satellite_name,
        )


# ============================================================================
# [经典链路-保留，用于测试回退] 极简 BPSK 基带调制 / 解调（合成往返测试用）
#   真实 FY-4 物理层是 DVB-S2（见本文件末尾「DVB-S2 真实物理层」段）；
#   此处仅为验证「编码→信道→解码→出图」闭环，保留作测试回退路径。
# ============================================================================

def bits_to_bpsk(bits: np.ndarray, seed: int = 42) -> np.ndarray:
    """NRZ BPSK：bit1→+1，bit0→-1，叠加轻微 AWGN 验证解调鲁棒性。"""
    rng = np.random.default_rng(seed)
    sym = np.where(bits > 0, 1.0, -1.0).astype(np.float32)
    sym += rng.normal(0.0, 0.05, size=sym.shape).astype(np.float32)  # 低噪
    return sym


def bpsk_to_bits(sym: np.ndarray) -> np.ndarray:
    """硬判决 BPSK 解调：>0 → 1。"""
    return (sym > 0).astype(np.uint8)


def bytes_to_bits(data: bytes) -> np.ndarray:
    """字节流 → MSB-first 比特数组。"""
    arr = np.frombuffer(data, dtype=np.uint8)
    bits = np.unpackbits(arr)  # MSB-first
    return bits.astype(np.uint8)


def bits_to_bytes(bits: np.ndarray) -> bytes:
    """MSB-first 比特数组 → 字节流（丢弃末尾不足 8 位的余数）。"""
    n = (len(bits) // 8) * 8
    return np.packbits(bits[:n].astype(np.uint8)).tobytes()


# ============================================================================
# FY-4 经典 CCSDS 链路：IQ → CCSDS 帧 → 892B VCDU → FY-4 图
# ----------------------------------------------------------------------------
# 把仓内已有的通用件串成一条完整可跑的接收链（不新造协议）：
#   IQ ──统一调制内核(modulation.py)──> 硬比特
#     ──CCSDS 接收链(ccsds_rx.py)──> 帧（ASM 同步 → Viterbi → 解扰 → RS）
#     ──帧前 892B──> VCDU ──decode_fy4_vcdus──> FY-4 段图 ──> PNG
# 帧内 VCDU 口径与 GK-2A 链一致（vcdu = block[:VCDU_LEN]），便于互相对拍。
# 边界：真实 FY-4 空口是 DVB-S2；符号级 QPSK 虽已接至 LDPC/BCH 与 BBHEADER，
# 且 BBFRAME→VCDU 重组已在 dvbs2_datafield 落地，但 raw IQ 的定时/载波恢复
# 仍未实现，故本经典链不适用于真实 FY-4 空口。
# ============================================================================

#: FY-4 链默认 ASM（CCSDS 标准附加同步字）
FY4_ASM_WORD = 0x1ACFFC1D
#: FY-4 链默认 VCDU 长度（字节；与仓内 LRIT 传输层口径一致）
FY4_VCDU_LEN = VCDU_LEN


def decode_fy4_iq_to_vcdus(
        iq: np.ndarray,
        *,
        scheme: str = "bpsk",
        sps: int = 4,
        shaping: str = "rrc",
        alpha: float = 0.35,
        mapping: str = "binary",
        asm_word: int = FY4_ASM_WORD,
        frame_bits_after_asm: Optional[int] = None,
        use_viterbi: bool = True,
        use_descramble: bool = True,
        use_rs: bool = False,
        g1: Optional[int] = None,
        g2: Optional[int] = None,
        vcdu_len: int = FY4_VCDU_LEN,
        conv_tail_bits: int = 6) -> Tuple[List[bytes], Dict]:
    """IQ → CCSDS 帧 → VCDU 列表（FY-4 经典链路）。

    返回 (vcdus, stats)。帧长按 VCDU 长度推导（信息比特 = VCDU 字节数×8，
    卷积 r=1/2 再乘 2 并加卷积尾），可用 frame_bits_after_asm 覆盖。
    """
    from .ccsds_rx import CcsdsRxConfig, CcsdsReceiveChain
    from .modulation import demodulate_iq

    x = np.asarray(iq, dtype=np.complex128).ravel()
    if x.size == 0:
        raise ValueError("iq 为空")
    dem = demodulate_iq(x, scheme=scheme, sps=sps, shaping=shaping,
                         alpha=alpha, mapping=mapping)
    raw_bits = dem.get("bits")
    if raw_bits is None:
        raw_bits = dem.get("hard_bits")
    if raw_bits is None:
        raw_bits = []
    bits = [int(b) & 1 for b in raw_bits]
    if not bits:
        raise ValueError("解调未产出比特（符号功率为 0 或长度不足）")

    info_bits = vcdu_len * 8
    if frame_bits_after_asm is None:
        frame_bits_after_asm = ((info_bits + conv_tail_bits) * 2
                                if use_viterbi else info_bits)
    cfg = CcsdsRxConfig(
        asm_word=int(asm_word),
        frame_bits_after_asm=int(frame_bits_after_asm),
        use_viterbi=bool(use_viterbi),
        use_descramble=bool(use_descramble),
        use_rs=bool(use_rs),
    )
    if g1 is not None:
        cfg.g1 = int(g1)
    if g2 is not None:
        cfg.g2 = int(g2)
    chain = CcsdsReceiveChain(cfg)
    frames = chain.process_bits(bits)
    vcdus = [bytes(f[:vcdu_len]) for f in frames if len(f) >= vcdu_len]
    stats = {
        "n_bits_demodded": len(bits),
        "n_frames": len(frames),
        "n_vcdus": len(vcdus),
        "vcdu_len": vcdu_len,
        "frame_bits_after_asm": int(frame_bits_after_asm),
        "config": {
            "scheme": scheme, "sps": sps, "shaping": shaping,
            "alpha": alpha, "mapping": mapping,
            "asm_word": f"{int(asm_word):08X}",
            "use_viterbi": bool(use_viterbi),
            "use_descramble": bool(use_descramble),
            "use_rs": bool(use_rs),
            "g1": f"{cfg.g1:o}", "g2": f"{cfg.g2:o}",
        },
    }
    return vcdus, stats


def decode_fy4_iq_to_image(iq: np.ndarray, out_png: str, **kw) -> Dict:
    """IQ → FY-4 图像 PNG（经典 CCSDS 链路）。

    返回 dict：success / png_path / width / height / channels / stats；
    失败时带 error 与 diagnostic（说明卡在哪一步：解调 / 帧同步 / 段重组）。
    """
    try:
        vcdus, stats = decode_fy4_iq_to_vcdus(iq, **kw)
    except Exception as e:  # noqa: BLE001
        # 结论已带 stage=demod 与 error 正文（面板可见），日志补同一份
        logger.debug("fengyun_sat FY-4 IQ 解调失败: %s", e)
        return {"success": False, "error": f"{type(e).__name__}: {e}",
                "stage": "demod"}
    if not vcdus:
        return {
            "success": False,
            "stage": "frame_sync",
            "error": "未从 IQ 中解出完整 CCSDS 帧",
            "diagnostic": {
                "n_bits_demodded": stats["n_bits_demodded"],
                "n_frames": stats["n_frames"],
                "cause": "ASM 同步未命中或帧长与实际不符",
                "hint": ("检查 scheme/sps/alpha 是否与实际下行一致；"
                         "帧长由 VCDU 长度推导，若实际帧长不同请显式传 "
                         "frame_bits_after_asm"),
                "config": stats["config"],
            },
            "stats": stats,
        }
    images = decode_fy4_vcdus(vcdus)
    if not images:
        return {
            "success": False,
            "stage": "segment_assembly",
            "error": f"解出 {len(vcdus)} 个 VCDU，但未拼出完整 FY-4 段图",
            "diagnostic": {
                "cause": "段不全或段头不匹配",
                "hint": "需要覆盖整图的段序列；缺段时只到部分图像",
                "n_vcdus": len(vcdus),
            },
            "stats": stats,
        }
    img = images[-1]
    try:
        from PIL import Image
        if img.pixels.dtype == np.uint16:
            Image.frombuffer("I;16", (img.width, img.height),
                             img.pixels.astype("<u2").tobytes()).save(out_png)
        else:
            Image.fromarray(img.pixels.astype(np.uint8), mode="L").save(out_png)
    except Exception as e:  # noqa: BLE001
        # 结论已带 stage=save_png 与 error 正文（面板可见），日志补同一份
        logger.debug("fengyun_sat FY-4 图像落盘失败 %s: %s", out_png, e)
        return {"success": False, "stage": "save_png",
                "error": f"{type(e).__name__}: {e}", "stats": stats}
    return {
        "success": True,
        "png_path": out_png,
        "width": int(img.width),
        "height": int(img.height),
        "channels": int(img.channels),
        "n_images": len(images),
        "stats": stats,
    }

# ============================================================================
# [经典链路-保留，用于测试回退] FY-4 端到端解码入口（工具层）
#   走 CCSDS VCDU 经典链路；真实 FY-4 走 DVB-S2（见文件末尾 DVB-S2 段）。
# ============================================================================

def decode_fy4_vcdus(vcdus: List[bytes]) -> List[FY4Image]:
    """喂入一串 892B VCDU，重组出所有完整 FY-4 段图。

    复用 goes_lrit.LRITParser 做 VCDU→TP_PDU→SessionPDU 文件重组，
    再用 FY4SegmentAssembler 拼段。
    """
    parser = LRITParser()
    files = parser.parse_stream(vcdus)
    asm = FY4SegmentAssembler()
    out: List[FY4Image] = []
    for f in files:
        img = asm.add_segment_file(f)
        if img is not None:
            out.append(img)
    return out


def fy4_lrit_pipeline(segments: List[bytes]) -> List[FY4Image]:
    """给定若干完整 FY-4 xRIT 段文件字节，直接重组出图（跳过传输层）。

    保留（入口角色，见 docs/redundancy-register.md §5.8.1）：本函数是 FY-4 LRIT
    的对外流水线入口，可被外部按名调用；tests/test_fy4_iq_chain.py 覆盖的是
    链路零件，不能用「零件有测试」推导「入口可删」，零文本命中不等于无调用方。
    """
    asm = FY4SegmentAssembler()
    out: List[FY4Image] = []
    for s in segments:
        img = asm.add_segment_file(s)
        if img is not None:
            out.append(img)
    return out


# ============================================================================
# [经典链路-保留，用于测试回退] FY-3 S 波段 HRPT：小帧编码 / AVHRR 式通道提取
# NOAA/FY-3 HRPT 小帧定界（公开 HRPT 帧格式）
#   真实 FY-3 X 波段 Advanced HRPT (AHRPT) 走 CCSDS CADU 链路，
#   见本文件末尾「FY-3 X 波段 AHRPT」段。
# ============================================================================

#: AVHRR 通道数据在小帧中的起始字偏移（简化：同步 6 字 + 1 字帧计数之后）
#: 真实 NOAA AVHRR 通道布局见 avhrr_reader.cpp；此处用连续字块做合成往返。
FY3_AVHRR_WORD_OFFSET = 10


def build_fy3_hrpt_frame(row_pixels: np.ndarray, frame_counter: int,
                          img_width: int) -> np.ndarray:
    """构造一帧 FY-3 HRPT 小帧（11090 个 10-bit 字），返回比特数组（MSB-first）。

    布局：
      words[0:6]   = HRPT_SYNC_WORDS（同步字）
      words[6]     = 10-bit 帧计数器
      words[10:10+img_width] = 该扫描行 AVHRR 像素（8bit 拉伸到 10bit：px<<2）
      其余补 0。
    比特顺序：每个 10-bit 字 MSB-first（与 HRPTDecoder 的 (word<<1)|bit 对齐）。
    """
    words = np.zeros(HRPT_MINOR_FRAME_WORDS, dtype=np.uint16)
    words[0:6] = HRPT_SYNC_WORDS
    words[6] = frame_counter & 0x3FF
    w = min(img_width, len(row_pixels))
    pix10 = (row_pixels[:w].astype(np.uint16) << 2) & 0x3FF
    words[FY3_AVHRR_WORD_OFFSET:FY3_AVHRR_WORD_OFFSET + w] = pix10
    # 10-bit 字 MSB-first 展开
    bits = np.zeros(HRPT_MINOR_FRAME_WORDS * HRPT_BITS_PER_WORD, dtype=np.uint8)
    for bit in range(HRPT_BITS_PER_WORD):
        # 第 bit 位（MSB=bit9 先出）
        bits[bit::HRPT_BITS_PER_WORD] = (words >> (HRPT_BITS_PER_WORD - 1 - bit)) & 1
    return bits


def extract_fy3_avhrr_row(frame_words: List[int], img_width: int) -> np.ndarray:
    """从一帧 HRPT 10-bit 字中提取 AVHRR 扫描行（10bit→8bit 右移 2）。"""
    start = FY3_AVHRR_WORD_OFFSET
    row = np.array(frame_words[start:start + img_width], dtype=np.uint16) >> 2
    return row.astype(np.uint8)


def decode_fy3_hrpt_bits(soft_bits: np.ndarray, img_width: int,
                         max_lines: int = 1000) -> np.ndarray:
    """BPSK 软比特流 → HRPT 帧同步 → AVHRR 图像重建。

    返回 uint8 图像数组 (n_lines, img_width)。
    """
    dec = HRPTDecoder(sync_threshold=4)
    frames = dec.work(np.asarray(soft_bits))
    rows = []
    for fr in frames[:max_lines]:
        if len(fr.words) < FY3_AVHRR_WORD_OFFSET + img_width:
            continue
        rows.append(extract_fy3_avhrr_row(fr.words, img_width))
    if not rows:
        return np.zeros((0, img_width), dtype=np.uint8)
    return np.vstack(rows)


# ============================================================================
# FY-3 极轨跟踪接口（SGP4 传播 + 站心 ENU + 多普勒）
# 复用 mbdsdr_ai/orbit.py 的 SGP4 坐标链与光速常数
# ============================================================================

#: FY-3D NORAD CATNR（orbit.py BUILTIN_SATS: "FENGYUN 3D"=43010）
#: 54234 实为 NOAA 21 (JPSS-2)，不是 FY-3D——编号必须与对象名一致。
FY3D_CATNR = 43010
#: 836 km 太阳同步轨道标称高度（题目给定）
FY3_ORBIT_ALT_KM = 836.0

#: 内置合成 TLE（离线测试用，836km 近极轨太阳同步）。
#: 真实 TLE 可由 orbit.fetch_tle(FY3D_CATNR) 在线拉取；此处给出 SGP4 可传播的合成根数。
FY3_SYNTH_TLE = (
    "1 43010U 17072A   24001.50000000  .00000100  00000-0  30000-4 0  9995",
    "2 43010  98.7000 100.0000 0010000 100.0000 260.0000 14.10000000000009",
)


def fy3_track(tle: Tuple[str, str], observer_lat: float, observer_lon: float,
              observer_alt: float, t_unix: float,
              nominal_freq_hz: float = FY3_HRPT_FREQ_HZ) -> Dict[str, float]:
    """TLE 驱动的单时刻天线指向 + 多普勒补偿（函数级接口，无真实硬件）。

    坐标链：TEME→ECEF→站心 ENU→仰角/方位/视线速度（见 orbit.py）。
    返回 dict：azimuth/elevation/range/range_rate/doppler_shift_hz/altitude。
    """
    from sgp4.api import Satrec
    from .orbit import _state_from_satrec, C_LIGHT_KMPS
    sat = Satrec.twoline2rv(tle[0], tle[1])
    jd_utc = t_unix / 86400.0 + 2440587.5
    st = _state_from_satrec(sat, "FENGYUN-3", jd_utc,
                            observer_lat, observer_lon, observer_alt,
                            epoch=tle[0][18:32].strip())
    if st is None:
        return {"error": "SGP4 传播失败"}
    shift = -nominal_freq_hz * st["range_rate_kms"] / C_LIGHT_KMPS
    return {
        "elevation_deg": st["elevation"],
        "azimuth_deg": st["azimuth"],
        "range_km": st["range_km"],
        "range_rate_kms": st["range_rate_kms"],
        "altitude_km": st["altitude_km"],
        "doppler_shift_hz": shift,
        "corrected_freq_hz": nominal_freq_hz + shift,
    }


def fy3_pass_curve(tle: Tuple[str, str], observer_lat: float, observer_lon: float,
                   observer_alt: float, t_start: float, duration_s: float,
                   step_s: float = 5.0,
                   nominal_freq_hz: float = FY3_HRPT_FREQ_HZ) -> List[Dict[str, float]]:
    """输出一次过境内逐时刻的仰角/方位/多普勒曲线（用于天线指向与多普勒补偿演示）。"""
    out: List[Dict[str, float]] = []
    t = t_start
    while t <= t_start + duration_s:
        st = fy3_track(tle, observer_lat, observer_lon, observer_alt, t,
                       nominal_freq_hz)
        if "error" not in st:
            st["t_unix"] = t
            out.append(st)
        t += step_s
    return out


# ============================================================================
# PNG 输出工具
# ============================================================================

def save_png(image: np.ndarray, path: str) -> str:
    """把 uint8 二维灰度数组写为 PNG（PIL），返回路径。"""
    from PIL import Image
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.fromarray(np.ascontiguousarray(image), mode="L").save(path)
    return path


# ============================================================================
# 工具注册表接入
# ============================================================================

def register_tool_registry(registry) -> None:
    """把风云卫星接收工具注册到 MBDSDR ToolRegistry。"""
    import json as _json
    from .tool_results import ToolResult

    def _fy4_handler(args):
        try:
            vcdus = [bytes.fromhex(x) for x in args.get("vcdus", [])]
            imgs = decode_fy4_vcdus(vcdus)
        except (ValueError, TypeError) as e:
            # 长度/hex 非法是参数错误：如实返回失败，不让异常冒到注册表
            return ToolResult(False, f"FY-4 解码失败: {e}", error="invalid_vcdu")
        data = [{"width": i.width, "height": i.height, "channel": i.channel,
                 "satellite": i.satellite, "pixels": int(i.pixels.size)}
                for i in imgs]
        return ToolResult(success=True,
                          content=_json.dumps({"images": data}, ensure_ascii=False),
                          data={"images": data})

    def _fy4_iq_handler(args):
        """handler：读 IQ → CCSDS 帧 → VCDU → FY-4 图 → PNG。

        IQ 两种给法：iq_path（complex64 raw 文件）或 iq_base64
        （float32 交错的复数 IQ，base64 编码）。
        """
        import base64
        import json as _json
        from .tool_results import ToolResult

        iq_path = args.get("iq_path")
        iq_b64 = args.get("iq_base64")
        if not iq_path and not iq_b64:
            return ToolResult(
                success=False,
                content="需要 iq_path（complex64 raw 文件路径）或 iq_base64"
                        "（float32 交错复数 IQ 的 base64）——两者都没给，"
                        "没有信号可解。",
            )
        try:
            if iq_path:
                iq = np.fromfile(iq_path, dtype=np.complex64)
            else:
                raw = base64.b64decode(str(iq_b64))
                iq = np.frombuffer(raw, dtype=np.complex64)
        except Exception as e:  # noqa: BLE001
            # 结论已带「读取 IQ 失败：原因」（success=False），日志补同一份
            logger.debug("fengyun_sat 读取 IQ 失败: %s", e)
            return ToolResult(success=False,
                              content=f"读取 IQ 失败：{type(e).__name__}: {e}")
        if iq.size == 0:
            return ToolResult(success=False, content="IQ 为空（无采样可解）")

        out_png = args.get("out_png")
        if not out_png:
            return ToolResult(
                success=False,
                content="需要 out_png（输出 PNG 路径）——本工具的产出就是那张图，"
                        "不给路径就只能给中间统计，意义不大。",
            )
        kwargs = {}
        for key in ("scheme", "shaping", "mapping"):
            if args.get(key):
                kwargs[key] = str(args[key])
        for key in ("sps", "vcdu_len", "conv_tail_bits", "asm_word",
                    "frame_bits_after_asm"):
            if args.get(key) is not None:
                kwargs[key] = int(args[key])
        for key in ("alpha",):
            if args.get(key) is not None:
                kwargs[key] = float(args[key])
        for key in ("use_viterbi", "use_descramble", "use_rs"):
            if args.get(key) is not None:
                kwargs[key] = bool(args[key])
        for key in ("g1", "g2"):
            if args.get(key) is not None:
                kwargs[key] = int(args[key])

        try:
            res = decode_fy4_iq_to_image(iq, str(out_png), **kwargs)
        except (ValueError, TypeError) as e:
            # 采样不足/长度不合法：如实失败，不让异常冒到注册表
            return ToolResult(False, f"FY-4 IQ 解码失败: {e}", error="invalid_vcdu")
        return ToolResult(
            success=bool(res.get("success")),
            content=_json.dumps(res, ensure_ascii=False, default=str),
            data=res,
        )

    def _fy3_handler(args):
        # args: soft_bits (float list) or frames
        bits = np.array(args.get("soft_bits", []), dtype=np.float32)
        w = int(args.get("img_width", 64))
        img = decode_fy3_hrpt_bits(bits, w)
        return ToolResult(success=True,
                          content=_json.dumps({"rows": int(img.shape[0]),
                                               "cols": int(img.shape[1])},
                                              ensure_ascii=False),
                          data={"shape": list(img.shape)})

    def _pass_handler(args):
        # 地面站坐标：优先用参数，否则从配置读取；都没有则报错
        fix = station_from_config()
        lat = args.get("observer_lat", fix.lat)
        lon = args.get("observer_lon", fix.lon)
        if lat is None or lon is None:
            if fix.error:
                # 配置在但读不出来：提示修复，而不是让用户以为「没配」
                return ToolResult(
                    success=False,
                    content=f"地面站配置读取失败：{fix.error}。请修复 {fix.origin}，"
                            "或在参数中传入 observer_lat/observer_lon。",
                    error="station_config_unreadable",
                )
            return ToolResult(
                success=False,
                content="未配置地面站坐标。请在参数中传入 observer_lat/observer_lon，"
                        "或在 ~/.mbdsdr/config.json 中设置 ground_station_lat / ground_station_lon。",
            )
        lat = float(lat)
        lon = float(lon)
        t0 = float(args.get("t_start", __import__("time").time()))
        dur = float(args.get("duration_s", 600))
        curve = fy3_pass_curve(FY3_SYNTH_TLE, lat, lon, 0.0, t0, dur)
        return ToolResult(success=True,
                          content=_json.dumps({"points": len(curve),
                                               "max_el": max(
                                                   (c["elevation_deg"] for c in curve),
                                                   default=0.0)},
                                              ensure_ascii=False),
                          data={"curve": curve})

    registry.register(
        name="fy4_lrit_decode",
        description=(
            "FY-4A/4B LRIT/HRIT 解码出图（CCSDS VCDU→TP_PDU→SessionPDU→FY-4专用头→段重组）："
            "喂入 892B VCDU 的 hex 列表，重组并拼接 AGRI 段，返回宽/高/通道数。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "vcdus": {"type": "array", "items": {"type": "string"},
                          "description": "892 字节 VCDU 的 hex 字符串列表"},
            },
            "required": ["vcdus"],
        },
        handler=_fy4_handler,
        category="satellite",
    )

    registry.register(
        name="fy4_lrit_decode_iq",
        description=(
            "FY-4 经典 CCSDS 链路从 IQ 直接出图：IQ → 统一调制内核解调"
            "（BPSK/QPSK，QPSK 用 CCSDS 标准二进制映射）→ CCSDS 接收链"
            "（ASM 0x1ACFFC1D 同步 → Viterbi(K=7,r=1/2) → 解扰 → RS) → "
            "帧内 892B VCDU → FY-4 段重组 → PNG。"
            "前置条件：需给 iq_path（complex64 raw）或 iq_base64（float32 交错 "
            "base64）与 out_png（输出 PNG 路径）；sps/shaping/alpha 须与实际"
            "下行一致，否则解不出帧。"
            "失败恢复：返回 error + diagnostic（stage 指明卡在解调/帧同步/段重组，"
            "hint 给出该改哪个参数），不会返回半截图。"
            "副作用：只在 out_png 指定路径写一个 PNG 文件，不动设备状态。"
            "能力边界：只走**经典 CCSDS 链路**（仓内 FY-4 传输层口径）；真实 "
            "FY-4 空口是 DVB-S2，故本工具不适用于该空口。DVB-S2 符号级 QPSK "
            "虽已接至 LDPC/BCH、BB 解扰与 BBHEADER，raw IQ 同步及 DATAFIELD"
            "→VCDU 映射仍未实现，不能把 BBFRAME 当成 CCSDS 帧。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "iq_path": {"type": "string",
                            "description": "complex64 IQ raw 文件路径"},
                "iq_base64": {"type": "string",
                              "description": "复数 IQ 的 base64（float32 交错）"},
                "out_png": {"type": "string", "description": "输出 PNG 文件路径"},
                "scheme": {"type": "string", "enum": ["bpsk", "qpsk"],
                           "description": "下行调制（默认 bpsk）"},
                "sps": {"type": "integer",
                        "description": "每符号采样数（默认 4）"},
                "shaping": {"type": "string", "enum": ["rect", "rrc"],
                            "description": "脉冲成形（默认 rrc）"},
                "alpha": {"type": "number",
                          "description": "RRC 滚降系数（默认 0.35）"},
                "asm_word": {"type": "integer",
                             "description": "ASM 同步字（默认 0x1ACFFC1D）"},
                "frame_bits_after_asm": {"type": "integer",
                                         "description": "ASM 之后的编码比特数"
                                                        "（缺省按 VCDU 长度推导）"},
                "use_viterbi": {"type": "boolean", "default": True},
                "use_descramble": {"type": "boolean", "default": True},
                "use_rs": {"type": "boolean", "default": False},
                "g1": {"type": "integer", "description": "卷积 G1（八进制值）"},
                "g2": {"type": "integer", "description": "卷积 G2（八进制值）"},
                "vcdu_len": {"type": "integer", "default": 892,
                             "description": "每帧内 VCDU 字节数（默认 892）"},
                "conv_tail_bits": {"type": "integer", "default": 6,
                                   "description": "卷积尾比特数（默认 6）"},
            },
            "required": ["out_png"],
        },
        handler=_fy4_iq_handler,
        category="satellite",
    )

    registry.register(
        name="fy3_hrpt_decode",
        description=(
            "FY-3 HRPT 665.4kbps BPSK 解码出图：喂入软比特(>0为1)数组，做 60-bit 帧同步、"
            "10-bit 字组帧、AVHRR 通道提取，返回重建图像行列数。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "soft_bits": {"type": "array", "items": {"type": "number"}},
                # 行宽是 np 数组的维度：0/负数会让 reshape 抛
                # "negative dimensions are not allowed"（2026-12-11 模糊实测）
                "img_width": {"type": "integer", "minimum": 1,
                              "maximum": 100000,
                              "description": "重建图像行宽（像素），默认由实现决定"},
            },
            "required": ["soft_bits"],
        },
        handler=_fy3_handler,
        category="satellite",
    )

    registry.register(
        name="fy3_pass_predict",
        description=(
            "FY-3 极轨过境预测（SGP4 + 站心 ENU）：输出过境窗口内逐时刻仰角/方位/多普勒曲线。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number"},
                "observer_lon": {"type": "number"},
                "duration_s": {"type": "number"},
                "t_start": {"type": "number", "description": "起始 unix 秒；不传取当前时间"},
            },
        },
        handler=_pass_handler,
        category="satellite",
    )


# ============================================================================
# FY-4 DVB-S2 符号级接收
# ----------------------------------------------------------------------------
# 输入必须是已经定时、载波和相位同步的一符号一采样复数 PLFRAME 流；raw IQ
# 同步不在本模块能力内。PL 布局与 PLHEADER 只使用 dvbs2_pl 的单一实现。
# 已接通：QPSK PL 解扰→软 LLR→LDPC→BCH→BB 解扰→BBHEADER/DATAFIELD。
# 未接通：高阶调制软解映射/解交织，以及 DATAFIELD 到 VCDU 的封装映射。
# ============================================================================

from .dvbs2_bch import decode_dvbs2_fec
from .dvbs2_pl import (
    FECFRAME_BITS,
    PLHEADER_SYMBOLS,
    PLS_SYMBOLS,
    SOF_BITS,
    SOF_SYMBOLS,
    SOF_VALUE,
    decode_pls,
    modulate_plheader,
    parse_plframe,
    plframe_layout,
)

# 兼容旧常量名；数值均来自 PL 模块，不再维护第二份 MODCOD/PLS 表。
DVBS2_SOF_VALUE = SOF_VALUE
DVBS2_SOF_LEN = SOF_SYMBOLS
DVBS2_PLS_LEN = PLS_SYMBOLS
DVBS2_PLHEADER_LEN = PLHEADER_SYMBOLS
DVBS2_FRAME_NORMAL_BITS = FECFRAME_BITS["normal"]
DVBS2_FRAME_SHORT_BITS = FECFRAME_BITS["short"]
DVBS2_BBHEADER_BITS = 80


def _dvbs2_symbols(symbols: np.ndarray) -> np.ndarray:
    """拒绝把硬比特或实数采样冒充为已同步的复数 PL 符号。"""
    array = np.asarray(symbols)
    if array.ndim != 1 or not np.issubdtype(array.dtype, np.complexfloating):
        raise TypeError("PLFRAME 输入必须是一维复数符号序列，不是硬比特或 raw IQ")
    array = array.astype(np.complex128, copy=False)
    if not np.all(np.isfinite(array)):
        raise ValueError("PLFRAME 符号含 NaN/Inf")
    return array


def detect_sof(symbols: np.ndarray) -> List[int]:
    """在复数 PL 符号流中硬匹配 26 个 π/2-BPSK SOF 符号。

    返回候选的符号下标，不执行 raw IQ 的定时或载波同步。
    """
    array = _dvbs2_symbols(symbols)
    if len(array) < SOF_SYMBOLS:
        return []
    # SOF 偶数位 bit=1 时实部为负，奇数位 bit=0 时实部为负。
    # 该模板相对每个候选 SOF 起点成立，与候选在整流中的奇偶下标无关。
    expected_negative = SOF_BITS ^ (np.arange(SOF_SYMBOLS) % 2).astype(np.uint8)
    observed_sign = np.where(array.real < 0, -1, 1).astype(np.int16)
    expected_sign = 1 - 2 * expected_negative.astype(np.int16)
    correlations = np.correlate(observed_sign, expected_sign, "valid")
    return np.flatnonzero(correlations == SOF_SYMBOLS).astype(int).tolist()


def extract_plframe(
        symbols: np.ndarray,
        sof_pos: int,
        frame_type: str = "normal",
        *,
        modcod: int = 4,
        pilots: bool = False) -> np.ndarray:
    """按 MODCOD、帧类型和导频布局切出完整复数 PLFRAME 符号。

    QPSK normal/short 无导频分别为 32490/8190 符号，而不是 64890/16290。
    FECFRAME 的比特数与 PLFRAME 的符号数不能混用。
    """
    array = _dvbs2_symbols(symbols)
    if isinstance(sof_pos, (bool, np.bool_)) or not isinstance(sof_pos, (int, np.integer)):
        raise TypeError("sof_pos 必须是整数符号下标")
    if sof_pos < 0:
        raise ValueError("sof_pos 不能为负数")
    layout = plframe_layout(modcod, frame_type, pilots)
    frame = array[sof_pos:sof_pos + layout.plframe_symbols]
    if len(frame) != layout.plframe_symbols:
        raise ValueError(
            f"符号流不足：从 {sof_pos} 起需 {layout.plframe_symbols} 个符号，"
            f"仅剩 {len(frame)}")
    return frame


def demap_qpsk_soft(symbols: np.ndarray, frame_type: str) -> np.ndarray:
    """将已 PL 解扰、去导频的 QPSK XFECFRAME 映射为软 LLR。

    I/Q 分别对应 MSB/LSB；正值倾向 0，负值倾向 1。sqrt(2) 使理想
    星座点产生 ±1 LLR。QPSK 无 §5.3.3 比特交织，不能在这里添加解交织。
    """
    array = _dvbs2_symbols(symbols)
    expected = FECFRAME_BITS[frame_type] // 2
    if len(array) != expected:
        raise ValueError(
            f"{frame_type} XFECFRAME 需 {expected} 个 QPSK 符号，实收 {len(array)}")
    llr = np.empty((len(array), 2), dtype=np.float64)
    llr[:, 0] = np.sqrt(2.0) * array.real
    llr[:, 1] = np.sqrt(2.0) * array.imag
    return llr.reshape(-1)


def _dvbs2_bb_prbs(num_bits: int) -> np.ndarray:
    """生成 DVB-S2 BBFRAME 扰码（1+x^14+x^15，初值 0x4A80）。"""
    sr = 0x4A80
    out = np.zeros(num_bits, dtype=np.uint8)
    for i in range(num_bits):
        b = (sr ^ (sr >> 1)) & 1
        out[i] = b
        sr = (sr >> 1) | (b << 14)
    return out


def descramble_dvbs2(data_bits: np.ndarray) -> np.ndarray:
    """对完整 BBFRAME 做自逆 BB 解扰；必须在 LDPC/BCH 成功后调用。"""
    bits = np.asarray(data_bits)
    if bits.ndim != 1 or not np.all((bits == 0) | (bits == 1)):
        raise ValueError("BBFRAME 必须是一维 0/1 比特序列")
    bits = bits.astype(np.uint8, copy=False)
    return (bits ^ _dvbs2_bb_prbs(len(bits))).astype(np.uint8)


def dvbs2_bb_crc8(data: bytes) -> int:
    """§5.1.4 的 CRC-8：初值 0，非反射 MSB-first，多项式 0xD5。"""
    crc = 0
    for byte in bytes(data):
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (0xD5 if crc & 0x80 else 0)) & 0xFF
    return crc


def parse_bbheader(bbframe_bits: np.ndarray) -> Dict:
    """解析并校验 BBHEADER，同时检查 DFL 不超过实际 BBFRAME 容量。

    字段按 §5.1.6 的 MSB-first 顺序：MATYPE(2B)、UPL(2B)、DFL(2B)、
    SYNC(1B)、SYNCD(2B)、CRC-8(1B)。DFL/SYNCD/UPL 单位均为比特。
    """
    bits = np.asarray(bbframe_bits)
    if bits.ndim != 1 or len(bits) < DVBS2_BBHEADER_BITS:
        raise ValueError("BBFRAME 至少需要 80 bit BBHEADER")
    if not np.all((bits == 0) | (bits == 1)):
        raise ValueError("BBFRAME 只能含 0/1")
    header = bits_to_bytes(bits[:DVBS2_BBHEADER_BITS].astype(np.uint8))
    if dvbs2_bb_crc8(header[:9]) != header[9]:
        raise ValueError("BBHEADER CRC-8 校验失败")
    matype1 = header[0]
    sis_mis = (matype1 >> 5) & 1
    dfl = int.from_bytes(header[4:6], "big")
    if dfl > len(bits) - DVBS2_BBHEADER_BITS:
        raise ValueError(
            f"BBHEADER DFL={dfl} bit 超过 BBFRAME 容量 {len(bits) - 80} bit")
    return {
        "matype": header[:2],
        "ts_gs": (matype1 >> 6) & 0x3,
        "sis_mis": sis_mis,
        "ccm_acm": (matype1 >> 4) & 1,
        "issyi": (matype1 >> 3) & 1,
        "npd": (matype1 >> 2) & 1,
        "roll_off": matype1 & 0x3,
        "input_stream_identifier": header[1] if sis_mis else None,
        "upl_bits": int.from_bytes(header[2:4], "big"),
        "dfl_bits": dfl,
        "sync": header[6],
        "syncd_bits": int.from_bytes(header[7:9], "big"),
        "crc8": header[9],
        "crc8_valid": True,
    }


def fy4_dvbs2_sync(
        symbols: np.ndarray,
        *,
        scrambling_code: int = 0,
        max_pls_distance: int = 8,
        max_iterations: int = 50,
        alpha: float = 0.8) -> List[Dict]:
    """从已同步复数 PLFRAME 符号流解出 QPSK BBFRAME 与 DATAFIELD。

    有效 PLS 的帧均返回诊断。success=False 时不含猜测的 BBHEADER；FEC 失败
    不会执行 BB 解扰。CRC 错误保留已恢复 BBFRAME 并标记 stage=bbheader。
    高阶 MODCOD 在进入 FEC 前显式拒绝。输入不是 raw IQ，也不宣称出图。
    """
    array = _dvbs2_symbols(symbols)
    frames: List[Dict] = []
    next_candidate = 0
    for pos in detect_sof(array):
        if pos < next_candidate:
            continue
        try:
            parsed = parse_plframe(
                array[pos:], scrambling_code=scrambling_code,
                max_pls_distance=max_pls_distance, allow_trailing=True)
        except ValueError:
            # SOF 命中可能只是数据中的伪命中，PLS/截断不合格则不能成帧。
            continue
        layout = parsed.layout
        frame: Dict = {
            "pos": pos,
            "frame_type": layout.frame_type,
            "pilots": layout.pilots,
            "pls": parsed.pls,
            "layout": layout,
            "scrambling_code": scrambling_code,
            "success": False,
        }
        frames.append(frame)
        next_candidate = pos + parsed.consumed_symbols
        mode = layout.mode
        if mode.modulation != "QPSK":
            raise NotImplementedError(
                f"{mode.modulation} 软解映射与 §5.3.3 解交织尚未接通，拒绝进入 FEC")
        llr = demap_qpsk_soft(parsed.xfecframe_symbols, layout.frame_type)
        fec = decode_dvbs2_fec(
            llr, layout.frame_type, mode.code_rate,
            max_iterations=max_iterations, alpha=alpha)
        frame["fec"] = fec
        if not fec["success"]:
            frame["stage"] = "fec"
            frame["error"] = fec["reason"]
            continue
        bbframe = descramble_dvbs2(fec["bbframe"])
        frame["bbframe"] = bbframe
        try:
            header = parse_bbheader(bbframe)
        except ValueError as exc:
            frame["stage"] = "bbheader"
            frame["error"] = str(exc)
            continue
        frame["bbheader"] = header
        frame["datafield"] = bbframe[
            DVBS2_BBHEADER_BITS:DVBS2_BBHEADER_BITS + header["dfl_bits"]
        ].copy()
        frame["success"] = True
        frame["stage"] = "bbframe"
    return frames


# ============================================================================
# FY-3 X 波段 AHRPT 帧同步 / 解扰 / 通道提取（依据 CCSDS 标准独立实现）
# ----------------------------------------------------------------------------
# 依据标准：
#   - CADU 长度 1024B / derand 范围 : CCSDS 传输帧标准
#   - ASM = CCSDS 标准 0x1ACFFC1D   : CCSDS 接收同步标准
#   - CCSDS 解扰 PN 表(255B)        : CCSDS 标准伪随机序列
#   - derand 作用于 cadu[4:]        : CCSDS 解扰约定
# ============================================================================

#: AHRPT CADU 总长（字节，1024）
FY3_AHRPT_CADU_LEN = 1024
#: AHRPT 同步字 ASM（4 字节大端，0x1ACFFC1D）
FY3_AHRPT_ASM = 0x1ACFFC1D
#: ASM 字节数
FY3_AHRPT_ASM_LEN = 4

#: CCSDS 解扰 PN 表（255 字节，CCSDS 标准）
#: 多项式 1+x^3+x^5+x^7+x^8，周期 255。
_CCSDS_PN = bytes([
    0xff, 0x48, 0x0e, 0xc0, 0x9a, 0x0d, 0x70, 0xbc,
    0x8e, 0x2c, 0x93, 0xad, 0xa7, 0xb7, 0x46, 0xce,
    0x5a, 0x97, 0x7d, 0xcc, 0x32, 0xa2, 0xbf, 0x3e,
    0x0a, 0x10, 0xf1, 0x88, 0x94, 0xcd, 0xea, 0xb1,
    0xfe, 0x90, 0x1d, 0x81, 0x34, 0x1a, 0xe1, 0x79,
    0x1c, 0x59, 0x27, 0x5b, 0x4f, 0x6e, 0x8d, 0x9c,
    0xb5, 0x2e, 0xfb, 0x98, 0x65, 0x45, 0x7e, 0x7c,
    0x14, 0x21, 0xe3, 0x11, 0x29, 0x9b, 0xd5, 0x63,
    0xfd, 0x20, 0x3b, 0x02, 0x68, 0x35, 0xc2, 0xf2,
    0x38, 0xb2, 0x4e, 0xb6, 0x9e, 0xdd, 0x1b, 0x39,
    0x6a, 0x5d, 0xf7, 0x30, 0xca, 0x8a, 0xfc, 0xf8,
    0x28, 0x43, 0xc6, 0x22, 0x53, 0x37, 0xaa, 0xc7,
    0xfa, 0x40, 0x76, 0x04, 0xd0, 0x6b, 0x85, 0xe4,
    0x71, 0x64, 0x9d, 0x6d, 0x3d, 0xba, 0x36, 0x72,
    0xd4, 0xbb, 0xee, 0x61, 0x95, 0x15, 0xf9, 0xf0,
    0x50, 0x87, 0x8c, 0x44, 0xa6, 0x6f, 0x55, 0x8f,
    0xf4, 0x80, 0xec, 0x09, 0xa0, 0xd7, 0x0b, 0xc8,
    0xe2, 0xc9, 0x3a, 0xda, 0x7b, 0x74, 0x6c, 0xe5,
    0xa9, 0x77, 0xdc, 0xc3, 0x2a, 0x2b, 0xf3, 0xe0,
    0xa1, 0x0f, 0x18, 0x89, 0x4c, 0xde, 0xab, 0x1f,
    0xe9, 0x01, 0xd8, 0x13, 0x41, 0xae, 0x17, 0x91,
    0xc5, 0x92, 0x75, 0xb4, 0xf6, 0xe8, 0xd9, 0xcb,
    0x52, 0xef, 0xb9, 0x86, 0x54, 0x57, 0xe7, 0xc1,
    0x42, 0x1e, 0x31, 0x12, 0x99, 0xbd, 0x56, 0x3f,
    0xd2, 0x03, 0xb0, 0x26, 0x83, 0x5c, 0x2f, 0x23,
    0x8b, 0x24, 0xeb, 0x69, 0xed, 0xd1, 0xb3, 0x96,
    0xa5, 0xdf, 0x73, 0x0c, 0xa8, 0xaf, 0xcf, 0x82,
    0x84, 0x3c, 0x62, 0x25, 0x33, 0x7a, 0xac, 0x7f,
    0xa4, 0x07, 0x60, 0x4d, 0x06, 0xb8, 0x5e, 0x47,
    0x16, 0x49, 0xd6, 0xd3, 0xdb, 0xa3, 0x67, 0x2d,
    0x4b, 0xbe, 0xe6, 0x19, 0x51, 0x5f, 0x9f, 0x05,
    0x08, 0x78, 0xc4, 0x4a, 0x66, 0xf5, 0x58,
])


def fy3_ahrpt_sync(data: bytes) -> List[bytes]:
    """在字节流中搜索 AHRPT ASM 并切出完整 1024B CADU。

    找到 32-bit ASM 后按 CADU 长度（1024 字节/帧）定界。
    """
    asm_bytes = FY3_AHRPT_ASM.to_bytes(FY3_AHRPT_ASM_LEN, "big")
    frames: List[bytes] = []
    start = 0
    n = len(data)
    while True:
        idx = data.find(asm_bytes, start)
        if idx < 0:
            break
        end = idx + FY3_AHRPT_CADU_LEN
        if end > n:
            break
        frames.append(bytes(data[idx:end]))
        start = end   # CADU 紧接，不重叠
    return frames


def fy3_descramble(data: bytes) -> bytes:
    """CCSDS 解扰（PN 异或，自逆）。

    CCSDS 解扰：data[i] ^= ccsds_pn[i % 255]，作用于 cadu[4:]；
    本函数对传入字节按 0 起索引解扰，调用方负责传入去掉 ASM 的区段。
    """
    out = bytearray(len(data))
    for i, b in enumerate(data):
        out[i] = b ^ _CCSDS_PN[i % 255]
    return bytes(out)


def fy3_extract_channels(frame: bytes) -> Dict[str, np.ndarray]:
    """从一个完整 1024B AHRPT CADU 中提取 AVHRR 通道行像素。

    流程：
      1. 校验 4 字节 ASM；
      2. 对 cadu[4:] 做 CCSDS 解扰；
      3. 解扰后第 1 字节起为 CCSDS VCDU 头（6 字节），VCID = byte5 & 0x3F；
      4. 载荷区 cadu[10:1024]（1014B）按 AVHRR 通道 1/2/4 三等分，各作一行像素。
    返回 {"vcid", "ch1", "ch2", "ch4"}，每个通道为 uint8 一维数组（一行像素）。
    """
    if len(frame) < FY3_AHRPT_CADU_LEN:
        raise ValueError(
            f"AHRPT CADU 应为 {FY3_AHRPT_CADU_LEN}B，收到 {len(frame)}B")
    if int.from_bytes(frame[0:4], "big") != FY3_AHRPT_ASM:
        raise ValueError("CADU 起始不是 AHRPT ASM 0x1ACFFC1D")
    # 解扰数据区（不含 ASM）
    derand = fy3_descramble(frame[4:])
    # VCDU 头 6 字节位于 derand[0:6]；VCID = derand[1] & 0x3F
    vcid = derand[1] & 0x3F
    payload = derand[6:]                 # 1014 字节
    third = len(payload) // 3
    return {
        "vcid": vcid,
        "ch1": np.frombuffer(payload[0:third], dtype=np.uint8).copy(),
        "ch2": np.frombuffer(payload[third:2 * third], dtype=np.uint8).copy(),
        "ch4": np.frombuffer(payload[2 * third:3 * third], dtype=np.uint8).copy(),
    }
