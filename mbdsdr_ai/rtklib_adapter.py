#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# -*- coding: utf-8 -*-
"""
rtklib_adapter.py — GNSS 时间/坐标/RINEX/SPP/NTRIP（独立 Python 实现）

本模块依据 GPS 接口规范（IS-GPS-200）与 WGS-84 椭球公开参数，独立实现 GNSS
单点定位相关的基础算法：

  - TimeSystem           : 时间转换（GPS 周/秒 <-> UTC，含闰秒表）
  - CoordinateConverter  : ECEF<->LLH(ENU)，卫星方位/仰角
  - RINEXParser          : RINEX 2.10/3.0x 观测/导航文件解析
  - SPPLocator           : 伪距最小二乘单点定位
  - NTRIPStream         : NTRIP client（HTTP GET + Basic Auth）

约定：
  - 物理常数采用公开 GPS/WGS-84 值：光速 c、GM、地球自转角速度、椭球参数。
  - SPP 可用（合成星历 + 伪距 -> 解算位置）；RTK 浮点解可用；
    PPP 未实现：``ppp_locate`` 如实返回 ``unavailable`` 与原因，不冒充能力。

RTKLIB 仅作技术参考与致谢，本仓未包含其源代码。
"""

from __future__ import annotations

import base64
import logging
import math
import socket
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

# 物理/几何常数与 CoordinateConverter 定义在叶子模块 geodesy（本处再导出）：
# rtk_solver 需要它们，若留在这里，就会被 rtk_solver 反向依赖成
# rtklib_adapter <-> rtk_solver 两模块环。
from .geodesy import (
    CLIGHT, D2R, FE_WGS84, OMGE, PI, R2D, RE_WGS84, CoordinateConverter,
)
# 环已断（本模块 -> rtk_solver -> geodesy，无回路），原先函数体内的延迟
# import 提到模块级：不再把一条真实依赖藏在检测器看不见的地方。
from .rtk_solver import RTKFloatSolver, RTKInput, RTKObs
# rtcm3_decoder 只依赖 numpy，与 rtklib_adapter 之间没有反向边；原先函数体内的
# 延迟 import 不隐藏任何环，提到模块级。
from .rtcm3_decoder import RTCM3Decoder
# 环境层：电离层广播参数 + 实测气象 -> 误差预算（缺项 uncorrected）
from .gnss_environment import GnssAtmosphere, uncorrected_error_budget

# ============================================================
# 物理与几何常数 —— 逐字抄自 RTKLIB 源码，禁止改动数值
#   数值定义在 geodesy.py（保持同一对象），此处仅说明出处：
#   rtklib.h:56 PI / :57 D2R / :58 R2D / :59 CLIGHT / :64 OMGE
#   rtklib.h:66 RE_WGS84 / :67 FE_WGS84
# ============================================================

#define MU_GPS 3.9860050E14  /* gravitational constant ref[1] */
MU_GPS = 3.9860050e14
#define MU_GAL 3.986004418E14  /* earth gravitational constant ref[7] */
MU_GAL = 3.986004418e14
#define MU_CMP 3.986004418E14  /* earth gravitational constant ref[9] */
MU_CMP = 3.986004418e14
#define OMGE_GAL 7.2921151467E-5
OMGE_GAL = 7.2921151467e-5
#define OMGE_CMP 7.292115E-5
OMGE_CMP = 7.292115e-5

#define RTOL_KEPLER 1E-14  /* relative tolerance for Kepler */
RTOL_KEPLER = 1e-14
#define MAX_ITER_KEPLER 30
MAX_ITER_KEPLER = 30

#   const static double gpst0[]={1980,1,6,0,0,0}; /* gps time reference */
GPST_EPOCH_YMDHMS = (1980, 1, 6, 0, 0, 0)

#   static double leaps[][7] = { y,m,d,h,m,s, utc-gpst }
# 现行 UTC-GPST = -18 s（2017-01-01 起）。表按生效时间倒序排列。
LEAP_SECONDS_TABLE = [
    (2017, 1, 1, 0, 0, 0, -18),
    (2015, 7, 1, 0, 0, 0, -17),
    (2012, 7, 1, 0, 0, 0, -16),
    (2009, 1, 1, 0, 0, 0, -15),
    (2006, 1, 1, 0, 0, 0, -14),
    (1999, 1, 1, 0, 0, 0, -13),
    (1997, 7, 1, 0, 0, 0, -12),
    (1996, 1, 1, 0, 0, 0, -11),
    (1994, 7, 1, 0, 0, 0, -10),
    (1993, 7, 1, 0, 0, 0, -9),
    (1992, 7, 1, 0, 0, 0, -8),
    (1991, 1, 1, 0, 0, 0, -7),
    (1990, 1, 1, 0, 0, 0, -6),
    (1988, 1, 1, 0, 0, 0, -5),
    (1985, 7, 1, 0, 0, 0, -4),
    (1983, 7, 1, 0, 0, 0, -3),
    (1982, 7, 1, 0, 0, 0, -2),
    (1981, 7, 1, 0, 0, 0, -1),
]

#   NTRIP 常量
NTRIP_AGENT = "RTKLIB/2.4.3" #define NTRIP_AGENT "RTKLIB/" VER_RTKLIB
NTRIP_DEFAULT_PORT = 2101 #define NTRIP_CLI_PORT 2101


# ============================================================
# 基础小工具（ 内联数学函数）
# ============================================================

def _norm(v: np.ndarray) -> float:
    """: `extern double norm(const double *a, int n)` —— 向量模长。"""
    return float(np.linalg.norm(v))


def _dot(a: np.ndarray, b: np.ndarray) -> float:
    """: `extern double dot(const double *a,const double *b,int n)`。"""
    return float(np.dot(a, b))


# ============================================================
# TimeSystem —— 
# ============================================================
class TimeSystem:
    """GPS 时 / UTC 时 / 历书时互转。

    内部用「自 GPST 起点(1980-01-06 00:00 GPS)起的秒数（含闰秒前的 GPST 连续秒）」
    作为统一的浮点秒表示，等价于 C 里 gtime_t 展开后的 (time, sec)。
    """

 # ----  epoch2time(): 日历 -> 秒(自1970) ----
    @staticmethod
    def _ymdhms_to_unix(y: int, m: int, d: int, hh: int, mm: int, ss: float) -> float:
        """日历时刻 -> Unix 秒（UTC 或 GPST 同一套日历）。

        `epoch2time()`，用 4 年一周期(1461天)的整数算法，
        避免依赖系统日历库（与 C 版结果逐位一致）。
        """
        doy = [1, 32, 60, 91, 121, 152, 182, 213, 244, 274, 305, 335]
        if y < 1970 or y > 2099 or m < 1 or m > 12:
            raise ValueError(f"epoch2time out of range: {y}-{m:02d}")
        days = ((y - 1970) * 365 + (y - 1969) // 4 + doy[m - 1] + d - 2
                + (1 if (y % 4 == 0 and m >= 3) else 0))
        whole = int(math.floor(ss))
        return float(days * 86400 + hh * 3600 + mm * 60 + whole + (ss - whole))

    @classmethod
    def gpst_epoch_unix(cls) -> float:
        """GPST 起点 1980-01-06 00:00(GPST) 对应的 Unix 秒。 gpst0。"""
        y, m, d, hh, mm, ss = GPST_EPOCH_YMDHMS
        return cls._ymdhms_to_unix(y, m, d, hh, mm, ss)

 # ----  gpst2time() / 1261 time2gpst() ----
    @classmethod
    def gps_week_sec_to_gpst_seconds(cls, week: int, tow: float) -> float:
        """GPS 周 + 周内秒 -> 自 GPST 起点的秒。 gpst2time()。"""
        return week * 7.0 * 86400.0 + tow

    @classmethod
    def gpst_seconds_to_gps_week_sec(cls, t: float) -> Tuple[int, float]:
        """GPST 秒 -> (GPS周, 周内秒)。 time2gpst()。"""
        w = int(t // (7.0 * 86400.0))
        return w, t - w * 7.0 * 86400.0

 # ----  gpst2utc() / 1442 utc2gpst() ----
    @classmethod
    def gpst_seconds_to_utc_seconds(cls, t_gpst: float) -> float:
        """GPST 连续秒 -> UTC 连续秒（减当前闰秒）。 gpst2utc()。

        leaps 表按生效时间倒序：找到第一个使 (t+ls) >= 生效时刻 的条目即可。
        """
        t_gpst0 = cls.gpst_epoch_unix()
        for (y, m, d, hh, mm, ss, ls) in LEAP_SECONDS_TABLE:
            t_eff = cls._ymdhms_to_unix(y, m, d, hh, mm, ss) - t_gpst0
 # tu = t + ls ; if (tu - t_eff) >= 0 -> return tu   ()
            if (t_gpst + ls) >= t_eff:
                return t_gpst + ls
        return t_gpst

    @classmethod
    def utc_seconds_to_gpst_seconds(cls, t_utc: float) -> float:
        """UTC 连续秒 -> GPST 连续秒（加当前闰秒）。 utc2gpst()。"""
        t_gpst0 = cls.gpst_epoch_unix()
        for (y, m, d, hh, mm, ss, ls) in LEAP_SECONDS_TABLE:
            t_eff = cls._ymdhms_to_unix(y, m, d, hh, mm, ss) - t_gpst0
 # if (t - t_eff) >= 0 -> return t - ls   ()
            if t_utc >= t_eff:
                return t_utc - ls
        return t_utc

 # ---- 日历展开（ time2epoch 逆运算，用 Python 日历库，结果一致）----
    @staticmethod
    def seconds_to_ymdhms(t_unix: float) -> Tuple[int, int, int, int, int, float]:
        """Unix 秒 -> (y,mo,d,h,min,sec)。 time2epoch()。"""
        import datetime
        whole = int(math.floor(t_unix))
        frac = t_unix - whole
        dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=whole)
        return dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + frac

    @classmethod
    def gps_time_to_utc(cls, week: int, tow: float) -> Dict[str, Any]:
        """已知 GPS 周/周内秒 -> UTC 日历时刻（含闰秒）。

        返回 dict：{year,month,day,hour,minute,second, leap_seconds}。
        """
        t_gpst = cls.gps_week_sec_to_gpst_seconds(week, tow)
        t_utc = cls.gpst_seconds_to_utc_seconds(t_gpst)
 # 当前闰秒 = utc - gpst
        leap = t_utc - t_gpst
        t_unix = cls.gpst_epoch_unix() + t_utc
        y, mo, d, hh, mm, ss = cls.seconds_to_ymdhms(t_unix)
        return {
            "gps_week": week, "gps_tow": tow,
            "year": y, "month": mo, "day": d,
            "hour": hh, "minute": mm, "second": round(ss, 3),
            "leap_seconds": int(round(leap)),
        }

    @classmethod
    def utc_to_gps_time(cls, y: int, mo: int, d: int, hh: int, mm: int,
                        ss: float) -> Tuple[int, float]:
        """UTC 日历 -> (GPS 周, 周内秒)。"""
        t_utc = cls._ymdhms_to_unix(y, mo, d, hh, mm, ss) - cls.gpst_epoch_unix()
        t_gpst = cls.utc_seconds_to_gpst_seconds(t_utc)
        return cls.gpst_seconds_to_gps_week_sec(t_gpst)


# ============================================================
# CoordinateConverter —— 定义在叶子模块 geodesy（本处再导出）。
# 原类在本文件内时，rtk_solver 反向 import 它 + 本模块延迟 import
# rtk_solver，构成两模块环；类与常数一起下沉后环断开。
# ============================================================


# ============================================================
# 广播星历数据结构 —— rtklib.h:536 eph_t
# ============================================================
@dataclass
class Ephemeris:
    """广播星历（GPS/Galileo/BDS 通用 Kepler 轨道参数）。rtklib.h:536-556 eph_t。"""
    sat: int = 0
    week: int = 0
    toe_s: float = 0.0 # toes: Toe(s) in week
    toc_s: float = 0.0 # 钟差参考时刻(s) in week
    toe_gpst: float = 0.0 # toe 对应的 GPST 连续秒
    A: float = 0.0 # 长半轴(m^2) —— 注意：RINEX 给 sqrt(A)，这里存 A
    e: float = 0.0
    i0: float = 0.0
    OMG0: float = 0.0
    omg: float = 0.0
    M0: float = 0.0
    deln: float = 0.0
    OMGd: float = 0.0
    idot: float = 0.0
    crc: float = 0.0
    crs: float = 0.0
    cuc: float = 0.0
    cus: float = 0.0
    cic: float = 0.0
    cis: float = 0.0
    f0: float = 0.0
    f1: float = 0.0
    f2: float = 0.0
    tgd: float = 0.0
    system: str = "G" # G/E/C/J


# ============================================================
# 卫星位置计算 ——  eph2pos()
# ============================================================
class SatelliteOrbit:
    """由广播星历计算卫星 ECEF 位置与钟差。eph2pos()。"""

    @staticmethod
    def eph2pos(eph: Ephemeris, t_gpst: float) -> Tuple[np.ndarray, float]:
        """t_gpst(GPST 连续秒) -> (rs[3] ECEF m, dts 钟差 s)。"""
        if eph.A <= 0.0:
            return np.zeros(3), 0.0

        mu = MU_GPS
        omge = OMGE
        if eph.system == "E":
            mu, omge = MU_GAL, OMGE_GAL # 
        elif eph.system == "C":
            mu, omge = MU_CMP, OMGE_CMP # 

        tk = t_gpst - eph.toe_gpst #   timediff(time,toe)

 #   M = M0 + (sqrt(mu/A^3)+deln)*tk
        M = eph.M0 + (math.sqrt(mu / (eph.A ** 3)) + eph.deln) * tk

 #  开普勒方程迭代 E - e*sin(E) = M
        E = M
        Ek = 0.0
        for _ in range(MAX_ITER_KEPLER):
            Ek = E
            E = E - (E - eph.e * math.sin(E) - M) / (1.0 - eph.e * math.cos(E))
            if abs(E - Ek) < RTOL_KEPLER:
                break

        sinE = math.sin(E); cosE = math.cos(E)

 #   归一化轨道参数
        u = math.atan2(math.sqrt(1.0 - eph.e * eph.e) * sinE, cosE - eph.e) + eph.omg
        r = eph.A * (1.0 - eph.e * cosE)
        i = eph.i0 + eph.idot * tk

 #   摄动改正（谐波项）
        sin2u = math.sin(2.0 * u); cos2u = math.cos(2.0 * u)
        u += eph.cus * sin2u + eph.cuc * cos2u
        r += eph.crs * sin2u + eph.crc * cos2u
        i += eph.cis * sin2u + eph.cic * cos2u

 # 
        x = r * math.cos(u)
        y = r * math.sin(u)
        cosi = math.cos(i)

 #   升交点经度 & 地固坐标（非 BDS GEO）
        O = eph.OMG0 + (eph.OMGd - omge) * tk - omge * eph.toe_s
        sinO = math.sin(O); cosO = math.cos(O)
        rs = np.array([
            x * cosO - y * cosi * sinO, # 
            x * sinO + y * cosi * cosO, # 
            y * math.sin(i), # 
        ])

 #   卫星钟差
        tk_c = t_gpst - (eph.toe_gpst - eph.toe_s + eph.toc_s) # toc 时刻(近似)
        dts = eph.f0 + eph.f1 * tk_c + eph.f2 * tk_c * tk_c
 #   相对论改正 -2*sqrt(mu*A)*e*sinE/c^2
        dts -= 2.0 * math.sqrt(mu * eph.A) * eph.e * sinE / (CLIGHT ** 2)
        return rs, dts


# ============================================================
# Klobuchar 电离层模型 ——  ionmodel()
# ============================================================
def klobuchar_ion_delay(t_gpst: float, ion_par: Optional[List[float]],
                        lat: float, lon: float, az: float, el: float
                        ) -> Optional[float]:
    """Klobuchar 单频电离层延迟(m)。 ionmodel()。

    ion_par: 8 个电离层参数 [alpha0..3, beta0..3]（广播导航文件 1/2 行）。

    缺参数纪律（A1）：``ion_par`` 缺失/长度不足/非有限/全零时返回 ``None``，
    表示**未校正**。这里不保留任何固定典型系数——典型值不是当天值。
    调用方必须把 ``None`` 如实标成 uncorrected，不得当成 0 或代填。
    """
    if el <= 0.0:
        return 0.0
    if ion_par is None:
        return None
    try:
        ion = [float(v) for v in ion_par]
    except (TypeError, ValueError):
        return None
    if len(ion) < 8 or not all(math.isfinite(v) for v in ion[:8]):
        return None
    # 全零 = 广播未给出有效模型（非「零延迟」），按未校正处理
    if not any(v != 0.0 for v in ion[:8]):
        return None

    psi = 0.0137 / (el / PI + 0.11) - 0.022 # 
    phi = lat / PI + psi * math.cos(az) # 
    phi = max(-0.416, min(0.416, phi))
    lam = lon / PI + psi * math.sin(az) / math.cos(phi * PI) # 
    phi += 0.064 * math.cos((lam - 1.617) * PI) # 

    week, tow = TimeSystem.gpst_seconds_to_gps_week_sec(t_gpst)
    tt = 43200.0 * lam + tow # 
    tt -= math.floor(tt / 86400.0) * 86400.0 # 

    f = 1.0 + 16.0 * (0.53 - el / PI) ** 3.0 # 

    amp = ion[0] + phi * (ion[1] + phi * (ion[2] + phi * ion[3])) # 
    per = ion[4] + phi * (ion[5] + phi * (ion[6] + phi * ion[7])) # 
    amp = max(0.0, amp)
    per = max(72000.0, per)
    x = 2.0 * PI * (tt - 50400.0) / per # 

    if abs(x) < 1.57:
        return CLIGHT * f * (5e-9 + amp * (1.0 + x * x * (-0.5 + x * x / 24.0)))
    return CLIGHT * f * 5e-9 # ============================================================
# RINEXParser —— 
# ============================================================
class RINEXParser:
    """RINEX 观测文件 / 导航文件解析（聚焦 GPS 广播星历与伪距/载波）。

    要点：
      -  str2num(): 把 'D'/'d' 指数转 'E' 再 atof。
      -  readrnxnavb(): 第1行(钟差3数)+后续每行4数(19字符宽)。
      -  decode_eph(): data[] 下标 -> eph_t 字段映射。
    """

    @staticmethod
    def _str2num(s: str, width: int) -> float:
        """固定宽度字段转 float，D->E。 str2num()。"""
        field = s[:width]
        field = field.replace("D", "E").replace("d", "E").strip()
        if not field:
            return 0.0
        try:
            return float(field)
        except ValueError:
            return 0.0

    @classmethod
    def parse_nav(cls, text: str) -> List[Ephemeris]:
        """解析 RINEX 2.x GPS 导航文件体，返回 Ephemeris 列表。

        行布局（）：
          第1行: PRN y m d h m ss | af0 af1 af2
          后续每行 4 个 19 字符字段；共 7 行轨道数据（28 个数）。
        data[] 下标见  decode_eph()。
        """
        lines = text.splitlines()
        ephs: List[Ephemeris] = []
        i = 0
 # RINEX header 行标签关键字（ decodeframe）
        header_tokens = ("RINEX", "END OF HEADER", "ION ALPHA", "ION BETA",
                         "DELTA-UTC", "LEAP SECONDS", "COMMENT", "SA APP",
                         "DB NAME", "PYR")
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()
 # 跳过空行与 header 行（标签在 61-80 列，含上述关键字）
            if (not stripped
                    or any(tok in line for tok in header_tokens)):
                i += 1
                continue
 # 时钟行首字符应为卫星系统码+PRN（RINEX3: G/E/C/J，RINEX2: 数字PRN）
            first = stripped[0]
            if first not in "GREJC1234567890 ":
                i += 1
                continue
 # 一条 nav 记录 = 1 时钟行 + 7 数据行
            if i + 7 >= len(lines):
                break
            try:
 # RINEX3: col0-2=系统+PRN，sp=4（）；RINEX2: sp=3
                if first in "GREJC":
                    prn = int(line[1:3])
                    sp = 4
                else:
                    prn = int(line[0:2])
                    sp = 3
 # 日期字段（尽力解析， str2time(buff+sp)）
                try:
                    y = int(float(line[sp:sp + 4])); mo = int(float(line[sp + 5:sp + 7]))
                    d = int(float(line[sp + 8:sp + 10])); hh = int(float(line[sp + 11:sp + 13]))
                    mm = int(float(line[sp + 14:sp + 16])); ss = float(line[sp + 17:sp + 22])
                except Exception as e:
                    # 时间字段坏了仍继续解析钟差（尽力口径），但秒会被置 0：
                    # 这颗星的历元就偏了，必须留痕。
                    logger.debug("RINEX NAV 历元解析失败，秒置 0: %s", e)
                    ss = 0.0
 # 钟差参数 af0,af1,af2：19 字符字段，起于 buff+sp+19（）
                af0 = cls._str2num(line[sp + 19:sp + 38], 19)
                af1 = cls._str2num(line[sp + 38:sp + 57], 19)
                af2 = cls._str2num(line[sp + 57:sp + 76], 19)
                data = [af0, af1, af2]
                for k in range(7):
                    dl = lines[i + 1 + k]
                    for c in range(4):
                        data.append(cls._str2num(dl[c * 19:(c + 1) * 19], 19))
                if len(data) < 29:
                    i += 1
                    continue
            except Exception as e:
                # 单颗星块解析失败就跳过它：必须能看到被跳过的是哪颗。
                logger.debug("RINEX NAV 单星块解析失败，跳过该块: %s", e)
                i += 1
                continue

            eph = Ephemeris()
            eph.sat = prn
            eph.f0 = data[0]; eph.f1 = data[1]; eph.f2 = data[2]
            eph.A = data[10] ** 2 #   A=SQR(data[10])
            eph.e = data[8]
            eph.i0 = data[15]
            eph.OMG0 = data[13]
            eph.omg = data[17]
            eph.M0 = data[6]
            eph.deln = data[5]
            eph.OMGd = data[18]
            eph.idot = data[19]
            eph.crc = data[16]
            eph.crs = data[4]
            eph.cuc = data[7]
            eph.cus = data[9]
            eph.cic = data[12]
            eph.cis = data[14]
            eph.toe_s = data[11] # 
            eph.week = int(data[21]) # 
            eph.tgd = data[25] # toe 对应的 GPST 连续秒
            eph.toe_gpst = TimeSystem.gps_week_sec_to_gpst_seconds(eph.week, eph.toe_s)
            eph.toc_s = ss # 近似：toc 在本周内秒
            eph.system = "G"
            ephs.append(eph)
            i += 8
        return ephs

    @classmethod
    def parse_obs_epoch(cls, line: str) -> Optional[Dict[str, Any]]:
        """解析一行 RINEX 2.x 观测 epoch 头（简化版）。

        返回 {sat, prn, tow_gpst, C1, L1, S1} 或 None。
        这里按合成测试用的「单行伪距记录」格式解析，便于单元测试往返验证。
        """
        return None # 详细 obs 解析在 parse_obs_line 中按字段给出

    @staticmethod
    def parse_obs_line(line: str) -> Dict[str, Any]:
        """解析一条合成 RINEX 观测行：PRN 后跟伪距 C1 / 载波 L1 / 信噪比 S1。

        格式约定（用于测试往返）：
            G17  C1=20543892.123 L1=1075432.11 S1=45.2
        """
        out: Dict[str, Any] = {}
        parts = line.split()
        out["sat"] = parts[0]
        for tok in parts[1:]:
            if "=" in tok:
                k, v = tok.split("=", 1)
                out[k] = float(v)
        return out


# ============================================================
# SPPLocator ——  伪距最小二乘
# ============================================================
@dataclass
class SPPInput:
    """一次单点定位输入：每颗卫星的 ECEF 位置 rs、钟差 dts、伪距 P。"""
    rs: np.ndarray # (n,3) 卫星 ECEF 位置(m)
    dts: np.ndarray # (n,)  卫星钟差(s)
    pr: np.ndarray # (n,)  伪距 P(m)
    name: List[str] = field(default_factory=list)
    t_gpst: Optional[float] = None # 观测时刻（GPST 连续秒），Klobuchar 需要


class SPPLocator:
    """伪距单点定位(SPP)：最小二乘解算接收机 ECEF 位置 + 接收机钟差。

    核心残差方程（）：
        v = P - (r + dtr - c*dts + dion + dtrp)
    设计矩阵（）：H = [-e_x, -e_y, -e_z, 1]（4 状态 x,y,z,dtr）。
    迭代最小二乘：dx = (H'WH)^-1 H'W v。
    """

    def __init__(self, max_iter: int = 10, conv_tol: float = 1e-4):
        self.max_iter = max_iter # : MAXITR (通常 10)
        self.conv_tol = conv_tol

    def locate(self, data: SPPInput,
               x0: Tuple[float, float, float] = (0.0, 0.0, 0.0),
               atmosphere: Optional[GnssAtmosphere] = None,
               t_gpst: Optional[float] = None) -> Dict[str, Any]:
        """解算。返回 {x,y,z, b, pos_llh, rms, n_sat, iters, error_budget}。

        ``atmosphere`` 为已注入的当天环境；缺省/缺项时结果里的
        ``error_budget.status`` 如实写 uncorrected，不退回典型值。
        """
        n = len(data.pr)
        # 4 个未知数（X,Y,Z,钟差）。n<4 时 H 欠定，np.linalg.lstsq 会返回
        # 最小范数解，且残差≈0——那是一个「数学上自洽、物理上无意义」的
        # 假定位（1 颗星也能解出坐标）。宁可显式失败，不返回假位置。
        if n < 4:
            raise ValueError(
                f"伪距单点定位至少需要 4 颗卫星（X,Y,Z,钟差 4 个未知数），"
                f"收到 {n} 颗；少于 4 颗需已知高程/钟差约束，本实现不支持")
        t_use = data.t_gpst if t_gpst is None else t_gpst
 # 状态 x = [X, Y, Z, 接收机钟差 dtr(m)]
        x = np.array([x0[0], x0[1], x0[2], 0.0])

        for it in range(self.max_iter):
            H = np.zeros((n, 4))
            v = np.zeros(n)
            lat_i, lon_i, h_i = CoordinateConverter.ecef_to_llh(*x[:3])
            for i in range(n):
                rs = data.rs[i]
                rr = x[:3]
                r, e = CoordinateConverter.geodist(rs, rr) #  geodist
 #   v = P - (r + dtr - c*dts + dion + dtrp)
                dion = dtrop = 0.0
                if atmosphere is not None:
                    az, el = CoordinateConverter.satazel(lat_i, lon_i, e)
                    di = atmosphere.iono_delay(lat_i, lon_i, az, el, t_use)
                    dt = atmosphere.tropo_delay(lat_i, h_i, el)
                    dion = di if di is not None else 0.0
                    dtrop = dt if dt is not None else 0.0
                v[i] = data.pr[i] - (r + x[3] - CLIGHT * data.dts[i] + dion + dtrop)
 #   H 行 = [-e_x,-e_y,-e_z, 1]
                H[i, 0] = -e[0]
                H[i, 1] = -e[1]
                H[i, 2] = -e[2]
                H[i, 3] = 1.0
 # 最小二乘 dx = (H'H)^-1 H' v
            dx, *_ = np.linalg.lstsq(H, v, rcond=None)
            x = x + dx
            if float(np.linalg.norm(dx[:3])) < self.conv_tol:
                break

 # 残差 RMS + 逐星环境延迟（最终位置处）
        rr = x[:3]
        lat, lon, h = CoordinateConverter.ecef_to_llh(*rr)
        res: List[float] = []
        iono_delays: List[Optional[float]] = []
        tropo_delays: List[Optional[float]] = []
        for i in range(n):
            r, e = CoordinateConverter.geodist(data.rs[i], rr)
            dion = dtrop = 0.0
            di = dt = None
            if atmosphere is not None:
                az, el = CoordinateConverter.satazel(lat, lon, e)
                di = atmosphere.iono_delay(lat, lon, az, el, t_use)
                dt = atmosphere.tropo_delay(lat, h, el)
                dion = di if di is not None else 0.0
                dtrop = dt if dt is not None else 0.0
            iono_delays.append(di)
            tropo_delays.append(dt)
            res.append(data.pr[i] - (r + x[3] - CLIGHT * data.dts[i]
                                     + dion + dtrop))
        rms = float(np.sqrt(np.mean(np.square(res))))

        return {
            "x": float(x[0]), "y": float(x[1]), "z": float(x[2]),
            "b_m": float(x[3]), # 接收机钟差等价距离(m)
            "b_s": float(x[3] / CLIGHT),
            "lat_rad": lat, "lon_rad": lon, "h": h,
            "lat_deg": lat * R2D, "lon_deg": lon * R2D,
            "rms_m": rms, "n_sat": n, "iters": it + 1,
            "t_gpst": t_use,
            "error_budget": (atmosphere.summary(iono_delays, tropo_delays)
                             if atmosphere is not None
                             else uncorrected_error_budget(
                                 "未注入电离层/对流层环境输入")),
        }

 # ----------------------------------------------------------
 # 多星座 SPP：伪距残差建模 + 加权最小二乘
 # 状态向量：[x,y,z, b_gps, b_glo, b_gal, b_cmp]
 # ----------------------------------------------------------
    def locate_multi(self, obs: List[Dict[str, Any]],
                     x0: Tuple[float, float, float] = (0.0, 0.0, 0.0),
                     use_wls: bool = True,
                     atmosphere: Optional[GnssAtmosphere] = None,
                     t_gpst: Optional[float] = None) -> Dict[str, Any]:
        """多星座伪距单点定位。

        每条观测 dict 字段：
            rs:  (3,) 卫星 ECEF 位置(m)
            dts: float 卫星钟差(s)
            pr:  float 伪距(m)
            system: "GPS"/"GLONASS"/"Galileo"/"BeiDou"

        伪距残差模型:
          - 状态 x[0:3]=位置, x[3]=GPS 接收机钟差(m)
          -  GLO 观测残差减 x[4]，H 列 4=1
          -  GAL 观测残差减 x[5]，H 列 5=1
          -  CMP 观测残差减 x[6]，H 列 6=1
          -  缺失星座加零伪观测(var=0.01)防秩亏
        收敛判据：位置修正量范数 < conv_tol (1e-4 m)。
        """
 # 过滤无星历/无效观测
        valid: List[Dict[str, Any]] = []
        for o in obs:
            rs = np.asarray(o.get("rs"), dtype=float)
            dts = float(o.get("dts", 0.0))
            pr = float(o.get("pr", 0.0))
            sysname = str(o.get("system", "GPS"))
            if rs.shape != (3,) or pr <= 0.0:
                continue
            valid.append({"rs": rs, "dts": dts, "pr": pr, "system": sysname})

        n = len(valid)
 #  循环；至少 4 颗卫星才能解 4 参数（位置+GPS钟差）
        if n < 4:
            return {"fix_type": "NONE", "n_sat": n,
                    "error": "need at least 4 satellites"}

 # 哪些星座实际出现（ mask[4]）
        present = {"GPS": False, "GLONASS": False, "Galileo": False, "BeiDou": False}
        for o in valid:
            present[o["system"]] = True

 # 状态：位置(3) + GPS钟差(1) + 各附加星座钟差(最多3)
 # 列布局：0:2=x,y,z; 3=b_gps; 4=b_glo?; 5=b_gal?; 6=b_cmp?
 # 为简化固定为 7 维（NX=7，rtklib.h NX）
        NX = 7
        sys_col = {"GPS": 3, "GLONASS": 4, "Galileo": 5, "BeiDou": 6}

        x = np.array([x0[0], x0[1], x0[2], 0.0, 0.0, 0.0, 0.0])

        for it in range(self.max_iter):
            rows: List[Tuple[np.ndarray, float, float]] = [] # (H_row, v, weight)
            lat0, lon0, h0 = CoordinateConverter.ecef_to_llh(*x[:3])
            for o in valid:
                rs = o["rs"]; rr = x[:3]
                r, e = CoordinateConverter.geodist(rs, rr) #   v = P - (r + dtr - c*dts)
                dtr = x[3]
                az, el = CoordinateConverter.satazel(lat0, lon0, e)
                dion = dtrop = 0.0
                if atmosphere is not None:
                    di = atmosphere.iono_delay(lat0, lon0, az, el, t_gpst)
                    dt = atmosphere.tropo_delay(lat0, h0, el)
                    dion = di if di is not None else 0.0
                    dtrop = dt if dt is not None else 0.0
                v = o["pr"] - (r + dtr - CLIGHT * o["dts"] + dion + dtrop)
                Hrow = np.zeros(NX)
                Hrow[0] = -e[0]; Hrow[1] = -e[1]; Hrow[2] = -e[2]
                Hrow[3] = 1.0
 #  非 GPS 星座：残差减该星座钟差，H 列=1
                col = sys_col[o["system"]]
                if col != 3:
                    v -= x[col]
                    Hrow[col] = 1.0
 # var = 1/sin(el)^2 近似（ EFACT_GPS/GLO）
                w = 1.0 / max(0.1, math.sin(el) ** 2) if use_wls else 1.0
                rows.append((Hrow, v, w))

 #  缺失星座加零伪观测防秩亏
            for sysname, col in sys_col.items():
                if sysname == "GPS":
                    continue
                if not present[sysname]:
                    Hrow = np.zeros(NX); Hrow[col] = 1.0
                    rows.append((Hrow, 0.0, 1.0 / 0.01))

            H = np.array([r[0] for r in rows])
            vv = np.array([r[1] for r in rows])
            W = np.diag([1.0 / r[2] for r in rows]) if use_wls else np.eye(len(rows))
 # 加权最小二乘 dx = (H'WH)^-1 H'W v
            A = H.T @ W @ H
            b = H.T @ W @ vv
            dx, *_ = np.linalg.lstsq(A, b, rcond=None)
            x = x + dx
            if float(np.linalg.norm(dx[:3])) < self.conv_tol:
                break

 # 残差 RMS、HDOP 与逐星环境延迟
        res = []
        iono_delays: List[Optional[float]] = []
        tropo_delays: List[Optional[float]] = []
        lat, lon, h = CoordinateConverter.ecef_to_llh(x[0], x[1], x[2])
        Hpos = np.zeros((n, 3))
        for i, o in enumerate(valid):
            r, e = CoordinateConverter.geodist(o["rs"], x[:3])
            az, el = CoordinateConverter.satazel(lat, lon, e)
            dion = dtrop = 0.0
            di = dt = None
            if atmosphere is not None:
                di = atmosphere.iono_delay(lat, lon, az, el, t_gpst)
                dt = atmosphere.tropo_delay(lat, h, el)
                dion = di if di is not None else 0.0
                dtrop = dt if dt is not None else 0.0
            iono_delays.append(di)
            tropo_delays.append(dt)
            res.append(o["pr"] - (r + x[3] - CLIGHT * o["dts"] + dion + dtrop))
            Hpos[i] = -e
        rms = float(np.sqrt(np.mean(np.square(res)))) if res else 0.0
        try:
            Q = np.linalg.inv(Hpos.T @ Hpos)
            hdop = float(math.sqrt(Q[0, 0] + Q[1, 1]))
        except np.linalg.LinAlgError:
            hdop = 99.0

        biases = {s: float(x[c]) for s, c in sys_col.items() if present[s]}
        return {
            "x": float(x[0]), "y": float(x[1]), "z": float(x[2]),
            "lat_rad": lat, "lon_rad": lon, "h": h,
            "lat_deg": lat * R2D, "lon_deg": lon * R2D,
            "b_m_gps": float(x[3]),
            "sys_biases_m": biases,
            "rms_m": rms, "n_sat": n, "iters": it + 1,
            "hdop": hdop,
            "systems_present": [s for s, p in present.items() if p],
            "t_gpst": t_gpst,
            "error_budget": (atmosphere.summary(iono_delays, tropo_delays)
                             if atmosphere is not None
                             else uncorrected_error_budget(
                                 "未注入电离层/对流层环境输入")),
        }


# ============================================================
# NTRIPStream ——  NTRIP client
# ============================================================
class NTRIPStream:
    """NTRIP 差分数据流 client。reqntrip_c() 的握手流程。

    与 serial_gnss.NTRIPClient 对齐并增强：
      - 请求行严格按 RTKLIB：GET /<mntpnt> HTTP/1.0 + User-Agent: NTRIP RTKLIB/..
      - 支持 Basic Auth（）
      - 握手成功后异步收 RTCM3 字节流，回调 on_data(bytes)
    """

    def __init__(self, host: str, port: int = NTRIP_DEFAULT_PORT,
                 mountpoint: str = "", user: str = "", password: str = "",
                 on_data: Optional[Callable[[bytes], None]] = None,
                 timeout: float = 10.0):
        self.host = host
        self.port = port
        self.mountpoint = mountpoint
        self.user = user
        self.password = password
        self.on_data = on_data
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._running = threading.Event()

    def build_request(self) -> bytes:
        """构造 NTRIP client 请求报文。。"""
        path = "/" + self.mountpoint
        req = f"GET {path} HTTP/1.0\r\n"
        req += f"User-Agent: NTRIP {NTRIP_AGENT}\r\n" # 
        if self.user:
            token = base64.b64encode(
                f"{self.user}:{self.password}".encode()).decode() # 
            req += f"Authorization: Basic {token}\r\n"
        else:
            req += "Accept: */*\r\n" # 
            req += "Connection: close\r\n" # 
        req += "\r\n"
        return req.encode()

    def connect(self) -> bool:
        """连接 caster 并完成握手；成功后启动接收线程。"""
        try:
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=self.timeout)
        except OSError:
            return False
        try:
            self._sock.sendall(self.build_request())
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = self._sock.recv(256)
                if not chunk:
                    break
                buf += chunk
            head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", "ignore")
            first = head.split("\r\n", 1)[0]
 # /83  成功响应为 "ICY 200 OK" 或 "HTTP/1.x 200 ..."
            if "200" not in first:
                self.close()
                return False
        except OSError:
            self.close()
            return False

        self._running.set()
        self._thread = threading.Thread(target=self._recv_loop, daemon=True)
        self._thread.start()
        return True

    def _recv_loop(self):
        try:
            assert self._sock is not None
            self._sock.settimeout(5.0)
            while self._running.is_set():
                try:
                    data = self._sock.recv(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                if self.on_data is not None:
                    try:
                        self.on_data(data)
                    except Exception as e:
                        # 消费方回调抛错不该拖垮收数线程，但静默吞会把
                        # 「消费方 bug」伪装成「链路没数据」。
                        logger.warning("NTRIP 数据回调异常（已隔离，链路继续）: %s", e)
        finally:
            self.close()

    def close(self):
        self._running.clear()
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception as e:
                logger.debug("关闭 NTRIP socket 失败: %s", e)
            self._sock = None


# ============================================================
# NTRIPManager —— 配置驱动的差分管理层（供桌面端按需启用）
# ============================================================
@dataclass
class NTRIPConfig:
    """NTRIP caster 配置。所有字段为空时不启用差分。"""
    host: str = ""
    port: int = 2101
    mountpoint: str = ""
    user: str = ""
    password: str = ""
    enabled: bool = False


class NTRIPManager:
    """配置驱动的 NTRIP 差分管理。

    - 从 dict 加载配置（来自 gui_config.json 的 "ntrip" 段）
    - 配置不完整(host/mountpoint为空或 enabled=False)时不连接
    - 连接成功后通过 on_rtcm_data(bytes) 回调吐出 RTCM3 原始字节
    - 提供 start()/stop()/is_connected()/stats()
    """

    def __init__(self, config: Optional[Dict] = None,
                 on_rtcm_data: Optional[Callable[[bytes], None]] = None):
        self._lock = threading.Lock()
        self._cfg = NTRIPConfig()
        self._stream: Optional[NTRIPStream] = None
        self._bytes_received: int = 0
        self._on_rtcm_data = on_rtcm_data
        if config:
            self.load_config(config)

    def load_config(self, config: Dict) -> None:
        """从 dict 读取 ntrip 配置段。

        兼容两种传法：
          1) 整份 gui_config（含 "ntrip" 子段）；
          2) 直接传 ntrip 段本身。
        识别的键：host/port/mountpoint/user/password/enabled。
        """
        if not isinstance(config, dict):
            return
        seg = config.get("ntrip")
        seg = seg if isinstance(seg, dict) else config
        cfg = NTRIPConfig()
        cfg.host = str(seg.get("host", "") or "")
        try:
            cfg.port = int(seg.get("port", NTRIP_DEFAULT_PORT) or NTRIP_DEFAULT_PORT)
        except (TypeError, ValueError):
            cfg.port = NTRIP_DEFAULT_PORT
        cfg.mountpoint = str(seg.get("mountpoint", "") or "")
        cfg.user = str(seg.get("user", "") or "")
        cfg.password = str(seg.get("password", "") or "")
        cfg.enabled = bool(seg.get("enabled", False))
        with self._lock:
            self._cfg = cfg

    def is_configured(self) -> bool:
        """enabled==True 且 host/mountpoint 均非空，才认为配置完整。"""
        with self._lock:
            return (self._cfg.enabled
                    and bool(self._cfg.host)
                    and bool(self._cfg.mountpoint))

    def start(self) -> bool:
        """配置完整则创建 NTRIPStream 并握手；未配置返回 False 不报错。"""
        if not self.is_configured():
            return False
        with self._lock:
 # 清理旧连接
            if self._stream is not None:
                try:
                    self._lose()
                except Exception as e:
                    # 旧流没关干净又要建新流：可能留下第二个接收线程。
                    logger.debug("重建 NTRIP 流前清理旧流失败: %s", e)
                self._stream = None
            self._bytes_received = 0
            cfg = self._cfg
            stream = NTRIPStream(
                host=cfg.host, port=cfg.port, mountpoint=cfg.mountpoint,
                user=cfg.user, password=cfg.password,
                on_data=self._handle_rtcm,
            )
            ok = stream.connect()
            if ok:
                self._stream = stream
            else:
                self._lose()
            return ok

    def stop(self) -> None:
        """关闭 NTRIPStream（不持有锁执行 close，避免与接收线程死锁）。"""
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            lose()

    def is_connected(self) -> bool:
        """NTRIPStream 正在运行（握手成功且接收线程未退出）。"""
        with self._lock:
            return (self._stream is not None
                    and self._stream._running.is_set())

    def stats(self) -> Dict[str, Any]:
        """返回 {host, mountpoint, connected, bytes_received}。"""
        with self._lock:
            connected = (self._stream is not None
                         and self._stream._running.is_set())
            return {
                "host": self._cfg.host,
                "mountpoint": self._cfg.mountpoint,
                "connected": connected,
                "bytes_received": self._bytes_received,
            }

    def _handle_rtcm(self, data: bytes) -> None:
        """NTRIPStream on_data 包装：累加字节计数，再转发给用户回调。"""
        with self._lock:
            self._bytes_received += len(data)
        cb = self._on_rtcm_data
        if cb is not None:
            try:
                cb(data)
            except Exception as e:
                # RTCM 回调抛错被吞掉，会让差分链「看起来在跑但没有结果」。
                logger.warning("RTCM 回调异常（已隔离，接收继续）: %s", e)


# ============================================================
# 模块级便捷函数（供 ToolRegistry 直接调用）
# ============================================================
def ntrip_manager_from_config(config: Dict,
                              on_rtcm_data: Optional[Callable[[bytes], None]] = None
                              ) -> NTRIPManager:
    """从配置 dict 创建 NTRIPManager 实例（不自动 start，由调用方决定）。"""
    return NTRIPManager(config=config, on_rtcm_data=on_rtcm_data)


def gps_time_to_utc(week: int, tow: float) -> Dict[str, Any]:
    """GPS 周/周内秒 -> UTC 日历。见 TimeSystem.gps_time_to_utc。"""
    return TimeSystem.gps_time_to_utc(week, tow)


def ecef_to_llh(x: float, y: float, z: float) -> Dict[str, Any]:
    """ECEF -> LLH（度）。"""
    lat, lon, h = CoordinateConverter.ecef_to_llh(x, y, z)
    return {"lat_deg": lat * R2D, "lon_deg": lon * R2D, "height_m": h,
            "lat_rad": lat, "lon_rad": lon}


def rinex_parse(nav_text: str) -> Dict[str, Any]:
    """解析 RINEX 导航文本，返回星历列表摘要。"""
    ephs = RINEXParser.parse_nav(nav_text)
    return {"n_eph": len(ephs),
            "satellites": [{"sat": e.sat, "week": e.week, "toe_s": e.toe_s,
                            "A": e.A, "e": e.e} for e in ephs]}


def spp_locate(rs_list: List[List[float]], dts_list: List[float],
               pr_list: List[float]) -> Dict[str, Any]:
    """用已知卫星 ECEF 位置/钟差/伪距做 SPP 解算。"""
    data = SPPInput(rs=np.array(rs_list, dtype=float),
                    dts=np.array(dts_list, dtype=float),
                    pr=np.array(pr_list, dtype=float))
    return SPPLocator().locate(data)


PPP_UNAVAILABLE_REASON = "PPP 未实现：仅有接口"


def ppp_locate(observations: Optional[List[Dict[str, Any]]] = None,
               **_: Any) -> Dict[str, Any]:
    """PPP 精密单点定位接口 —— 如实返回不可用，不冒充能力。

    本仓没有 PPP 实现（需要精密星历/钟差、无电离层组合与相位模糊度处理）。
    提供该入口只是为了契约完整：调用即返回结构化 ``unavailable``，绝不返回
    ``None``，也绝不拿 SPP/RTK 结果顶替 PPP。

    返回::

        {"ok": False, "status": "unavailable", "fix_type": "NONE",
         "reason": "PPP 未实现：仅有接口"}
    """
    return {
        "ok": False,
        "status": "unavailable",
        "fix_type": "NONE",
        "reason": PPP_UNAVAILABLE_REASON,
    }


def ntrip_connect(host: str, port: int = NTRIP_DEFAULT_PORT,
                  mountpoint: str = "", user: str = "", password: str = ""
                  ) -> Dict[str, Any]:
    """构造 NTRIP 请求并尝试连接；返回握手是否成功（不阻塞）。"""
    stream = NTRIPStream(host, port, mountpoint, user, password)
    ok = stream.connect()
    if ok:
        stream.close() # 仅验证握手，长期接收由调用方持有实例
    return {"host": host, "port": port, "mountpoint": mountpoint, "handshake_ok": ok}


# ============================================================
# GNSSPipeline —— RTCM3 字节流 + 本地观测 -> 位置解
# ============================================================
class GNSSPipeline:
    """统一 GNSS 解算流水线。

    输入：
      - feed_rtcm(bytes): 来自 NTRIP/串口的 RTCM3 字节流
      - feed_rover_obs(list[dict]): 本地流动站观测（{prn, system, rs, dts, pr, ...}）

    逻辑：
      - 收到 1005/1006 -> 缓存基站 ECEF 坐标
      - 收到 MSM7 (1077/1087/1097/1127) -> 缓存基站观测
      - 当流动站观测到来：
          * 若有基站坐标 + 基站共视观测 -> RTK float
          * 否则 -> SPP（多星座）

    输出位置 dict:
      {"lat_deg","lon_deg","alt","fix_type":"SPP"/"RTK_FLOAT"/"NONE",
       "num_sats","hdop"}
    """

    def __init__(self) -> None:
        self.decoder = RTCM3Decoder()
        self.base_ecef: Optional[np.ndarray] = None
        self.base_obs_by_sys: Dict[str, List[Dict[str, Any]]] = {}
        self.last_solution: Dict[str, Any] = {}
        # 注入点：由调用方按当天环境设置（None = 未注入，结果标 uncorrected）
        self.atmosphere: Optional[GnssAtmosphere] = None
        self.t_gpst: Optional[float] = None

 # ----------------------------------------------------------
    def feed_rtcm(self, data: bytes) -> List[Dict[str, Any]]:
        """喂入 RTCM3 字节流，返回解析出的消息列表。"""
        msgs = self.decoder.feed(data)
        for m in msgs:
            if not m.get("crc_ok") or not m.get("supported"):
                continue
            if m["type"] in (1005, 1006):
                self.base_ecef = np.array(m["antenna_ecef"], dtype=float)
            elif m["type"] in (1077, 1087, 1097, 1127):
                sysname = m["constellation"]
                self.base_obs_by_sys[sysname] = m["observations"]
        return msgs

 # ----------------------------------------------------------
    def solve(self, rover_obs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """用当前缓存的基站数据 + 流动站观测解算位置。

        rover_obs 每条：{prn, system, rs(3), dts, pr, pseudorange, ...}
        """
 # 构造 SPP 输入（多星座）
        spp_obs: List[Dict[str, Any]] = []
        for o in rover_obs:
            rs = np.asarray(o.get("rs"), dtype=float)
            if rs.shape != (3,):
                continue
            spp_obs.append({
                "rs": rs,
                "dts": float(o.get("dts", 0.0)),
                "pr": float(o.get("pseudorange", o.get("pr", 0.0))),
                "system": o.get("system", "GPS"),
            })

 # 判定是否可做 RTK
        has_base = (self.base_ecef is not None
                    and len(self.base_obs_by_sys) > 0
                    and len(spp_obs) >= 4)

        if has_base:
            try:
 # 对齐基站/流动站观测（按 prn）
                base_flat: List[RTKObs] = []
                for sysname, olist in self.base_obs_by_sys.items():
                    for o in olist:
                        base_flat.append(RTKObs(
                            prn=o["prn"], system=sysname,
                            pseudorange=o.get("pseudorange") or 0.0,
                            carrier_phase=o.get("carrier_phase") or 0.0,
                        ))
                rover_flat = [RTKObs(
                    prn=o["prn"], system=o.get("system", "GPS"),
                    rs=np.asarray(o.get("rs"), dtype=float),
                    dts=float(o.get("dts", 0.0)),
                    pseudorange=float(o.get("pseudorange", o.get("pr", 0.0))),
                    carrier_phase=float(o.get("carrier_phase", o.get("pseudorange", 0.0))),
                ) for o in rover_obs]
                inp = RTKInput(
                    base_ecef=np.asarray(self.base_ecef, dtype=float),
                    base_obs=base_flat, rover_obs=rover_flat,
                )
                sol = RTKFloatSolver().solve(inp, atmosphere=self.atmosphere)
                if sol.get("fix_type") == "RTK_FLOAT":
                    self.last_solution = {
                        "lat_deg": sol["lat_deg"], "lon_deg": sol["lon_deg"],
                        "alt": sol["alt"], "fix_type": "RTK_FLOAT",
                        "num_sats": sol["num_sats"], "hdop": sol["hdop"],
                        "error_budget": sol.get("error_budget"),
                    }
                    return self.last_solution
            except Exception as e:
                # RTK 不成立退回 SPP 是设计口径，但「为什么退」必须能查：
                # 否则用户只看到精度从厘米掉到米。
                logger.debug("RTK 浮点解失败，退回 SPP: %s", e)

 # SPP 兜底
        if len(spp_obs) >= 4:
            sol = SPPLocator().locate_multi(
                spp_obs, atmosphere=self.atmosphere, t_gpst=self.t_gpst)
            self.last_solution = {
                "lat_deg": sol["lat_deg"], "lon_deg": sol["lon_deg"],
                "alt": sol["h"], "fix_type": "SPP",
                "num_sats": sol["n_sat"], "hdop": sol["hdop"],
                "error_budget": sol.get("error_budget"),
            }
            return self.last_solution

        return {"lat_deg": 0.0, "lon_deg": 0.0, "alt": 0.0,
                "fix_type": "NONE", "num_sats": len(spp_obs), "hdop": 99.0,
                "error_budget": (self.atmosphere.summary() if self.atmosphere
                                 else uncorrected_error_budget("未获得可用观测"))}
