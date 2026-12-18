# SPDX-License-Identifier: MIT
"""卫星接收会话：选星 → 指向 → 接收 → 诊断的工具化闭环。

设计纪律（与 AGENTS.md 一致）：
- 纯规划/诊断函数不触硬件、不联网；硬件缺失时如实失败，不拿合成样本冒充。
- 频率、带宽、调制、本振只来自 data/sat_links.json、data/sat_profiles.json
  或调用者显式入参；本文件不写死任何卫星频点。
- GEO（QO-100）不做 LEO 多普勒；LNB 本振精度未知时如实标注，不臆造校正量。
- 诊断只根据调用者给出的测量值给候选原因，不把候选说成确诊。
"""
from __future__ import annotations

import json
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import logging

import numpy as np

from .tool_registry import ToolResult

logger = logging.getLogger(__name__)

C_LIGHT_KM_S = 299792.458

# 模式 → 参考占用带宽（Hz）。链路/剖面给出 explicit 值时优先用 explicit。
_MODE_BW_HZ: Dict[str, float] = {
    "apt": 40_000.0,
    "lrpt": 150_000.0,
    "sstv": 12_500.0,
    "nfm": 12_500.0,
    "fm": 12_500.0,
    "wfm": 180_000.0,
    "am": 10_000.0,
    "usb": 2_700.0,
    "lsb": 2_700.0,
    "cw": 500.0,
    "bpsk": 30_000.0,
    "qpsk": 30_000.0,
    "raw": 200_000.0,
}

_MODE_DEMOD_BACKEND: Dict[str, str] = {
    "apt": "NFM",
    "lrpt": "RAW",
    "sstv": "NFM",
    "nfm": "NFM",
    "fm": "NFM",
    "wfm": "WFM",
    "am": "AM",
    "usb": "USB",
    "lsb": "LSB",
    "cw": "CW",
    "bpsk": "RAW",
    "qpsk": "RAW",
    "raw": "RAW",
}

_MODE_DECODE_HINT: Dict[str, str] = {
    "apt": "sdr_decode_noaa_apt(input_path=IQ) 或 noaa_apt_decode(input_path=wav)",
    "lrpt": "meteor_lrpt_decode_iq(iq_path=IQ, sample_rate=360000, out_png=...)（LRPT 需 72k 符号率的整数倍采样）",
    "sstv": "sdr_sstv_receive(input_path=IQ) 直接出图",
    "bpsk": "astu_telemetry_decode(input_path=IQ, ...)（仅限有帧格式的星）",
    "nfm": "回放/收听 audio wav；语音内容不做自动转写",
    "usb": "回放/收听 audio wav（SSB 语音）",
    "lsb": "回放/收听 audio wav（SSB 语音）",
    "cw": "回放 audio wav，或用 morse_decode 人工辅助",
}


# ──────────────────────────────────────────────────────────────
# 基础校验与目录解析
# ──────────────────────────────────────────────────────────────

def _number(value: Any, name: str, *, positive: bool = False,
            non_negative: bool = False) -> Optional[float]:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字，得到 {value!r}")
    if not math.isfinite(f):
        raise ValueError(f"{name} 必须是有限数字，得到 {value!r}")
    if positive and f <= 0:
        raise ValueError(f"{name} 必须 > 0，得到 {value!r}")
    if non_negative and f < 0:
        raise ValueError(f"{name} 必须 >= 0，得到 {value!r}")
    return f


def _norm_name(value: Any) -> str:
    text = str(value or "").upper()
    drop = " -_()（）'\"·•/\\"
    return "".join(ch for ch in text if ch not in drop)


def _mode(value: Any, fallback: str = "raw") -> str:
    m = str(value or fallback).strip().lower()
    if m == "ssb":
        return "usb"
    if m not in _MODE_BW_HZ:
        raise ValueError(
            f"未知接收模式: {value!r}（可用: {', '.join(sorted(_MODE_BW_HZ))}）")
    return m


def _profile_mode(modulation: Any) -> str:
    m = str(modulation or "").strip().lower()
    if m in ("bpsk", "qpsk", "oqpsk", "sqpsk"):
        return "bpsk"
    if m in ("dvbs2", "dvbs2_qpsk", "8psk"):
        return "raw"
    if m in ("fm", "nfm"):
        return "nfm"
    if m in ("am", "usb", "lsb", "cw"):
        return m
    return "raw"


def _entry_from_profile(profile: Dict[str, Any]) -> Dict[str, Any]:
    down = profile.get("downlink") or {}
    freq = down.get("freq_hz")
    if freq is None:
        raise ValueError(
            f"卫星剖面 {profile.get('_profile_name', '?')} 没有下行频点，无法规划接收")
    link: Dict[str, Any] = {
        "direction": "downlink",
        "freq_hz": float(freq),
        "mode": _profile_mode(down.get("modulation")),
        "baud": down.get("baud"),
        "sym_rate": down.get("sym_rate"),
        "note": "来自 sat_profiles.json（解码参数更完整）",
    }
    for key in ("local_oscillator_hz", "bandwidth_hz", "sample_rate_hz",
                "rrc_alpha", "polarization"):
        if down.get(key) is not None:
            link[key] = down[key]
    return {
        "_link_name": profile.get("_profile_name", ""),
        "display_name": profile.get("display_name") or profile.get("_profile_name", ""),
        "norad_name": profile.get("norad_name") or profile.get("_profile_name", ""),
        "tle_aliases": [],
        "links": [link],
        "source": profile.get("source", ""),
        "culture": "",
    }


def load_catalog_entry(name: str) -> Dict[str, Any]:
    """按链路目录 → 剖面库的顺序解析星名；未知星名列出可用项。"""
    if not name or not str(name).strip():
        raise ValueError("卫星名不能为空")
    needle = _norm_name(name)

    from .sat_links import list_link_sats, load_sat_link
    links = list_link_sats()
    for key in links:
        entry = load_sat_link(key)
        candidates = [key, entry.get("display_name"), entry.get("norad_name")]
        candidates.extend(entry.get("tle_aliases") or [])
        for cand in candidates:
            if cand and _norm_name(cand) == needle:
                return entry
    # 允许 "ASRTU-1" 命中 "ASRTU-1 (AO-123 / RS64S) 阿斯图友谊号"
    if len(needle) >= 3:
        for key in links:
            entry = load_sat_link(key)
            hay = _norm_name(" ".join(str(x or "") for x in (
                key, entry.get("display_name"), entry.get("norad_name"),
                *(entry.get("tle_aliases") or []))))
            if needle in hay:
                return entry

    from .sat_profile import list_sat_profiles, load_sat_profile
    profiles = list_sat_profiles()
    for key in profiles:
        prof = load_sat_profile(key)
        candidates = [key, prof.get("display_name"), prof.get("norad_name")]
        for cand in candidates:
            if cand and _norm_name(cand) == needle:
                return _entry_from_profile(prof)
    if len(needle) >= 3:
        for key in profiles:
            prof = load_sat_profile(key)
            hay = _norm_name(f"{key} {prof.get('display_name') or ''}")
            if needle in hay:
                return _entry_from_profile(prof)

    raise ValueError(
        f"未知卫星: {name}（链路目录可用: {', '.join(links)}；"
        f"剖面库可用: {', '.join(profiles)}）")


def _select_link(entry: Dict[str, Any], index: int) -> Dict[str, Any]:
    links = [dict(x) for x in (entry.get("links") or []) if isinstance(x, dict)]
    if not links:
        raise ValueError(f"{entry.get('display_name') or '该卫星'} 没有可用下行链路")
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise ValueError(f"link_index 必须是整数，得到 {index!r}")
    if idx < 0 or idx >= len(links):
        raise ValueError(
            f"link_index={idx} 越界（{entry.get('display_name')} 有 {len(links)} 条链路）")
    return links[idx]


def _link_bandwidth(mode: str, link: Dict[str, Any]) -> float:
    explicit = _number(link.get("bandwidth_hz"), "bandwidth_hz", positive=True)
    sym = link.get("sym_rate") or link.get("baud")
    if mode in ("bpsk", "qpsk", "raw") and sym:
        alpha = _number(link.get("rrc_alpha"), "rrc_alpha") or 0.35
        return float(sym) * (1.0 + alpha)
    # 目录里的 bandwidth_hz 可能是“转发器通带”（如 QO-100 500kHz/8MHz），
    # 不是单条 SSB/CW 信号的占用带宽。窄带模式按模式带宽算，避免把 SNR 摊薄。
    if explicit and mode in ("raw", "lrpt", "wfm"):
        return explicit
    return _MODE_BW_HZ.get(mode, explicit or 20_000.0)


def _recommend_sample_rate(bw: float, link: Dict[str, Any], mode: str = "") -> float:
    explicit = _number(link.get("sample_rate_hz"), "sample_rate_hz", positive=True)
    if explicit:
        return explicit
    # 现场多为 RTL-SDR 一类设备，最低可用采样率约 225–240 kS/s；
    # 低于该值即使信号带宽够也会被设备拒绝，所以下限取 240 kS/s。
    if mode == "lrpt":
        # Meteor LRPT 符号率 72k；取整数倍 sps，解码器按整数抽取才不漂移。
        return float(math.ceil(max(360_000.0, 4.0 * bw) / 72_000.0) * 72_000.0)
    sr = max(240_000.0, 4.0 * bw)
    return float(min(2_400_000.0, math.ceil(sr / 1000.0) * 1000.0))


def _downconvert(rf_hz: float, lo_hz: Optional[float], mode: str) -> Tuple[float, bool, str]:
    """RF + LNB 本振 → IF。LO 高于 RF 时频谱反转，USB/LSB 互换。"""
    if lo_hz is None:
        return rf_hz, False, mode
    if_hz = abs(rf_hz - lo_hz)
    if if_hz <= 0:
        raise ValueError("LNB 本振与射频相同，无法得到有效中频")
    inversion = lo_hz > rf_hz
    out_mode = mode
    if inversion:
        if mode == "usb":
            out_mode = "lsb"
        elif mode == "lsb":
            out_mode = "usb"
    return if_hz, inversion, out_mode


# ──────────────────────────────────────────────────────────────
# 几何：GEO 指向与通用状态
# ──────────────────────────────────────────────────────────────

def geostationary_azel(latitude_deg: float, longitude_deg: float,
                       sat_longitude_deg: float,
                       earth_radius_km: float = 6378.137,
                       geo_radius_km: float = 42164.17) -> Dict[str, float]:
    """球面地球模型下 GEO 卫星的方位/仰角/斜距。

    只用于指向与可见性判断；不涉及 TLE，也不假设波束/遮挡。
    """
    lat = math.radians(float(latitude_deg))
    lon = math.radians(float(longitude_deg))
    slon = math.radians(float(sat_longitude_deg))
    if not (-90.0 <= latitude_deg <= 90.0):
        raise ValueError("latitude_deg 必须在 -90..90")
    if not (-180.0 <= longitude_deg <= 180.0):
        raise ValueError("longitude_deg 必须在 -180..180")

    sat = np.array([geo_radius_km * math.cos(slon),
                    geo_radius_km * math.sin(slon), 0.0])
    obs = np.array([earth_radius_km * math.cos(lat) * math.cos(lon),
                    earth_radius_km * math.cos(lat) * math.sin(lon),
                    earth_radius_km * math.sin(lat)])
    d = sat - obs
    east = -math.sin(lon) * d[0] + math.cos(lon) * d[1]
    north = (-math.sin(lat) * math.cos(lon) * d[0]
             - math.sin(lat) * math.sin(lon) * d[1]
             + math.cos(lat) * d[2])
    up = (math.cos(lat) * math.cos(lon) * d[0]
          + math.cos(lat) * math.sin(lon) * d[1]
          + math.sin(lat) * d[2])
    rng = float(np.linalg.norm(d))
    elev = math.degrees(math.asin(max(-1.0, min(1.0, up / max(rng, 1e-9)))))
    azim = math.degrees(math.atan2(east, north)) % 360.0
    central = math.degrees(math.acos(max(-1.0, min(1.0,
        math.cos(lat) * math.cos(lon - slon)))))
    return {
        "azimuth_deg": round(azim, 2),
        "elevation_deg": round(elev, 2),
        "range_km": round(rng, 1),
        "central_angle_deg": round(central, 2),
        "visible": bool(elev > 0.0),
    }


def _state_from_tle(line1: str, line2: str, latitude: float, longitude: float,
                    altitude_km: float, when: float) -> Dict[str, Any]:
    try:
        from sgp4.api import Satrec
    except ImportError as exc:  # pragma: no cover - 环境缺依赖时诚实报错
        raise RuntimeError("计算自定义 TLE 需要 sgp4：pip install sgp4") from exc
    from . import orbit
    sat = Satrec.twoline2rv(line1.strip(), line2.strip())
    jd_utc = when / 86400.0 + 2440587.5
    state = orbit._state_from_satrec(  # noqa: SLF001 - 复用同一坐标变换，避免第二套实现
        sat, "TLE", jd_utc, latitude, longitude, altitude_km,
        epoch=line1[18:32].strip())
    if not state:
        raise RuntimeError("TLE 传播失败（轨道根数可能已过期或格式错误）")
    return state


# ──────────────────────────────────────────────────────────────
# 现场硬件约束（只带笔记本 / SDR / VNA / GNSS / 手台 / 馈线）
# ──────────────────────────────────────────────────────────────

# 现场真实可带设备。未列出的能力一律按“缺硬件”处理，不假设有频谱仪/云台/LNB。
FIELD_KIT: Dict[str, bool] = {
    "laptop": True,
    "sdr": True,
    "vna": True,
    "gnss": True,
    "handheld": True,
    "feedline": True,
    "spectrum_analyzer": False,
    "rotator": False,
    "lnb_10ghz": False,
    "vhf_137_antenna": False,
    "uhf_directional_antenna": False,
}


def assess_field_hardware(plan: Dict[str, Any],
                          site: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """按现场设备清单判断链路是 ready / degraded(能跑但降级) / blocked(缺关键硬件)。

    只做“缺什么、为什么、怎么办”的说明；不触硬件、不联网。
    """
    kit = dict(FIELD_KIT)
    if site:
        kit.update({str(k): bool(v) for k, v in site.items()})
    missing: List[Dict[str, Any]] = []

    def miss(item: str, why: str, workaround: str, blocking: bool,
             cap_id: str = "") -> None:
        missing.append({"id": cap_id or item, "item": item, "why": why,
                        "workaround": workaround, "blocking": blocking})

    if not kit.get("sdr"):
        miss("SDR 接收设备", "没有可用接收机就无法采集 IQ/音频",
             "接入 RTL-SDR/HackRF 等并 sdr_connect", True, "sdr_receiver")

    rf = float(plan.get("rf_hz") or 0.0)
    lo = plan.get("local_oscillator_hz")
    if plan.get("downconverter") == "lnb" or (rf > 6e9 and not lo):
        if not kit.get("lnb_10ghz"):
            miss("10GHz LNB / 馈源 / 下变频器",
                 f"{plan.get('display_name')} 下行在 {rf/1e9:.3f} GHz，普通 SDR 覆盖不到；"
                 "现场设备清单里没有 LNB 或 10GHz 前端",
                 "只能离线做规划与录制方案；接入 LNB 后按 IF 接收。无 LNB 时不要期待收到信号",
                 True, "lnb_10ghz")

    mode = str(plan.get("mode") or "")
    if mode in ("apt", "lrpt") and not kit.get("vhf_137_antenna"):
        miss("137MHz 天线（V 偶极 / QFH）",
             "气象卫星下行在 137MHz 附近，手台天线效率不足，弱信号会解不出行",
             "现场用馈线架 V 偶极/QFH；VNA 可测谐振点与驻波，无需烙铁",
             False, "vhf_137_antenna")

    if (rf < 1e9 and mode not in ("apt", "lrpt", "raw")
            and not (kit.get("uhf_directional_antenna") or kit.get("vhf_137_antenna"))):
        miss("UHF/VHF 天线（手持天线可应急）",
             "业余卫星下行在 145/435MHz，手持橡胶天线增益低，弱星容易只收到噪声",
             ("手台可直接收听 FM/CW 语音；SSTV/宽带解码仍需 SDR + 外接天线。"
              if kit.get("handheld") else
              "外接 UHF/VHF 天线；VNA 可测谐振与驻波，免焊接架设"),
             False, "uhf_vhf_antenna")

    if (plan.get("orbit_class") == "leo" and plan.get("pointing")
            and not kit.get("rotator")):
        antenna_ok = kit.get("uhf_directional_antenna") or kit.get("vhf_137_antenna")
        miss("定向天线/云台（可选）",
             "LEO 过境仰角变化快；没有云台时指向要人工跟随",
             ("用手持定向天线按计划 az/el 人工对准；或改用全向天线牺牲增益"
              if antenna_ok else
              "先接手持/全向天线收强信号，弱星再考虑定向天线；无云台时按 az/el 人工对准"),
             False, "rotator")

    blocking = any(m["blocking"] for m in missing)
    status = "blocked" if blocking else ("degraded" if missing else "ready")
    notes = [
        "不需要频谱仪：频谱/SNR/带宽都由 SDR 软件测量，VNA 只用于天线与馈线。",
        "解码与定时录制全在本地完成；TLE 仅首次需要网络，缓存后断网可继续。",
        "现场不能烧录/焊接：所有降级方案都按“免焊接、可拆装”给出。",
    ]
    return {"status": status, "site_capable": not blocking,
            "missing": missing, "notes": notes}


# ──────────────────────────────────────────────────────────────
# 接收计划（纯函数）
# ──────────────────────────────────────────────────────────────

def plan_reception(satellite: str, *, link_index: int = 0,
                   now: Optional[float] = None,
                   latitude: Optional[float] = None, longitude: Optional[float] = None,
                   altitude_m: Optional[float] = None,
                   azimuth_deg: Optional[float] = None, elevation_deg: Optional[float] = None,
                   state: Optional[Dict[str, Any]] = None,
                   tle_line1: Optional[str] = None, tle_line2: Optional[str] = None,
                   frequency_hz: Optional[float] = None, mode: Optional[str] = None,
                   sample_rate_hz: Optional[float] = None,
                   gain_db: Optional[float] = None,
                   device_min_hz: Optional[float] = None,
                   device_max_hz: Optional[float] = None,
                   site_hardware: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """把「选中的卫星」翻译成一次可执行接收的参数与前置条件。

    不连硬件、不联网（内置 TLE 查询除外）。返回 dict 可直接喂 sat_rx_session。
    """
    entry = load_catalog_entry(satellite)
    link = _select_link(entry, link_index)
    warnings: List[str] = []
    errors: List[str] = []

    rf_hz = _number(frequency_hz, "frequency_hz", positive=True)
    if rf_hz is None:
        rf_hz = _number(link.get("freq_hz"), "link.freq_hz", positive=True)
    if rf_hz is None:
        raise ValueError(f"{entry.get('display_name')} 的该链路没有频点，请显式给 frequency_hz")

    mode_name = _mode(mode or link.get("mode") or "raw")
    lo_hz = _number(link.get("local_oscillator_hz"), "local_oscillator_hz", positive=True)
    if_hz, inversion, mode_name = _downconvert(rf_hz, lo_hz, mode_name)
    declared_inv = str(link.get("spectrum_inversion") or "").strip().lower()
    if declared_inv == "inverting" and not inversion:
        inversion = True
        mode_name = {"usb": "lsb", "lsb": "usb"}.get(mode_name, mode_name)
    elif declared_inv == "non_inverting" and inversion:
        inversion = False
        mode_name = {"usb": "lsb", "lsb": "usb"}.get(mode_name, mode_name)
    downconverter = "lnb" if lo_hz is not None else "none"

    geo_lon = _number(entry.get("geo_longitude_deg"), "geo_longitude_deg")
    is_geo = geo_lon is not None
    if is_geo and lo_hz is None and rf_hz > 6e9:
        warnings.append(
            "该 GEO 下行在 6GHz 以上且未登记 LNB 本振：需要外部下变频/10GHz 前端，"
            "否则多数 SDR 无法直接调谐")

    bw_hz = _link_bandwidth(mode_name, link)
    sr_hz = (_number(sample_rate_hz, "sample_rate_hz", positive=True)
             or _recommend_sample_rate(bw_hz, link, mode_name))
    if sr_hz < 2.0 * bw_hz:
        warnings.append(
            f"采样率 {sr_hz/1e3:.0f} kS/s 不足 2×信号带宽 {bw_hz/1e3:.1f} kHz，"
            "会混叠/丢边带；请提高采样率或收窄模式")
    gain = _number(gain_db, "gain_db")
    if gain is None:
        gain = _number(link.get("rf_gain_db"), "rf_gain_db")
    if gain is None:
        gain = 30.0

    if lo_hz is not None:
        accuracy = ((link.get("unknown") or {}).get("lnb_frequency_accuracy_hz"))
        if accuracy is None:
            warnings.append(
                "LNB 本振精度未标定：中频按标称本振计算，实际可能有 MHz 级偏差；"
                "先用 sdr_lnb_receive 测峰值，再按候选偏差修正")

    # 指向：显式 > 注入状态 > GEO 几何 > 自定义 TLE > 内置 TLE
    pointing: Optional[Dict[str, Any]] = None
    if azimuth_deg is not None or elevation_deg is not None:
        if azimuth_deg is None or elevation_deg is None:
            raise ValueError("azimuth_deg 与 elevation_deg 必须同时提供")
        pointing = {
            "azimuth_deg": round(float(azimuth_deg) % 360.0, 1),
            "elevation_deg": round(max(-90.0, min(90.0, float(elevation_deg))), 1),
            "range_km": None, "range_rate_kms": None, "source": "user",
        }
    elif state is not None:
        pointing = {
            "azimuth_deg": round(float(state.get("azimuth", state.get("azimuth_deg", 0.0))), 1),
            "elevation_deg": round(float(state.get("elevation", state.get("elevation_deg", 0.0))), 1),
            "range_km": state.get("range_km"),
            "range_rate_kms": state.get("range_rate_kms"),
            "source": "injected_state",
        }
    elif is_geo and latitude is not None and longitude is not None:
        p = geostationary_azel(float(latitude), float(longitude), float(geo_lon))
        pointing = {
            "azimuth_deg": p["azimuth_deg"], "elevation_deg": p["elevation_deg"],
            "range_km": p["range_km"], "range_rate_kms": 0.0,
            "source": "geostationary",
        }
        if p["elevation_deg"] <= 0:
            errors.append(
                f"该 GEO 卫星在当前站址地平线下（仰角 {p['elevation_deg']}°），无法接收")
    elif tle_line1 and tle_line2 and latitude is not None and longitude is not None:
        try:
            st = _state_from_tle(tle_line1, tle_line2, float(latitude), float(longitude),
                                 float(altitude_m or 0.0) / 1000.0,
                                 float(now if now is not None else time.time()))
            pointing = {
                "azimuth_deg": round(float(st.get("azimuth", st.get("azimuth_deg"))), 1),
                "elevation_deg": round(float(st.get("elevation", st.get("elevation_deg"))), 1),
                "range_km": st.get("range_km"),
                "range_rate_kms": st.get("range_rate_kms"),
                "source": "tle",
            }
        except RuntimeError as exc:
            warnings.append(f"自定义 TLE 指向失败：{exc}")
    elif latitude is not None and longitude is not None and not is_geo:
        try:
            from . import orbit
            st = orbit.compute_satellite_state(
                str(entry.get("norad_name") or satellite),
                float(latitude), float(longitude),
                float(altitude_m or 0.0) / 1000.0, when=now)
            if st:
                pointing = {
                    "azimuth_deg": round(float(st.get("azimuth", st.get("azimuth_deg"))), 1),
                    "elevation_deg": round(float(st.get("elevation", st.get("elevation_deg"))), 1),
                    "range_km": st.get("range_km"),
                    "range_rate_kms": st.get("range_rate_kms"),
                    "source": "builtin_sgp4",
                }
            else:
                warnings.append(
                    "该星不在内置 TLE 表：无法自动算方位/仰角；"
                    "可传 tle_line1/tle_line2，或用 sdr_satellite_passes 后显式给 az/el")
        except Exception as exc:  # noqa: BLE001 - 指向是可选增强，失败不拖垮计划
            warnings.append(f"内置 TLE 指向失败：{exc}")
    else:
        warnings.append("未给站址：只生成频率/模式计划，不计算指向")

    # 多普勒：GEO 为 0；LEO 有视线速度才计算
    doppler_hz = 0.0
    doppler_source = "none"
    if is_geo:
        doppler_source = "geostationary"
    elif pointing and pointing.get("range_rate_kms") is not None:
        v = float(pointing["range_rate_kms"])
        doppler_hz = -rf_hz * v / C_LIGHT_KM_S
        doppler_source = pointing["source"]
    elif pointing:
        warnings.append("指向结果没有视线速度：未计算多普勒，窄带模式请用多普勒跟踪工具")

    if (not is_geo and mode_name in ("sstv", "cw", "usb", "lsb", "nfm")
            and doppler_source not in ("none", "geostationary")):
        warnings.append(
            "LEO 多普勒随过境变化：这里只给计划时刻的静态值；"
            "SSTV/CW/SSB 长录请用 sdr_satellite_doppler_track 连续修正")

    tuning_hz = float(if_hz + doppler_hz)

    if device_min_hz is not None and tuning_hz < float(device_min_hz):
        errors.append(
            f"调谐频率 {tuning_hz/1e6:.6f} MHz 低于设备下限 {float(device_min_hz)/1e6:.6f} MHz")
    if device_max_hz is not None and tuning_hz > float(device_max_hz):
        errors.append(
            f"调谐频率 {tuning_hz/1e6:.6f} MHz 高于设备上限 {float(device_max_hz)/1e6:.6f} MHz")

    if pointing and pointing.get("elevation_deg") is not None:
        if float(pointing["elevation_deg"]) <= 0 and not is_geo:
            errors.append(
                f"卫星当前仰角 {pointing['elevation_deg']}°，在地平线下；请等到过境窗口")

    steps: List[str] = []
    if pointing and pointing.get("elevation_deg", 0) > 0:
        steps.append(
            f"sat_rx_session(action=\"point\", satellite=\"{entry.get('_link_name') or satellite}\", "
            f"latitude=..., longitude=...) 或 gimbal_point(azimuth={pointing['azimuth_deg']}, "
            f"elevation={pointing['elevation_deg']})")
    if downconverter == "lnb":
        steps.append(
            f"sdr_lnb_receive(satellite=\"{entry.get('_link_name') or satellite}\", "
            f"link_index={link_index}, duration_s=8)")
    else:
        steps.append(
            f"sat_rx_session(action=\"receive\", satellite=\"{entry.get('_link_name') or satellite}\", "
            f"link_index={link_index}, duration_s=8, latitude=..., longitude=...)")
    decode_hint = _MODE_DECODE_HINT.get(mode_name)
    if decode_hint:
        steps.append(f"解码/收听：{decode_hint}")

    result: Dict[str, Any] = {
        "satellite": entry.get("_link_name") or satellite,
        "display_name": entry.get("display_name") or satellite,
        "culture": entry.get("culture") or "",
        "link_index": int(link_index),
        "link_note": link.get("note") or "",
        "source": entry.get("source") or "",
        "orbit_class": "geo" if is_geo else "leo",
        "geo_longitude_deg": geo_lon,
        "rf_hz": round(rf_hz, 3),
        "downconverter": downconverter,
        "local_oscillator_hz": lo_hz,
        "if_hz": round(if_hz, 3),
        "spectral_inversion": bool(inversion),
        "tuning_hz": round(tuning_hz, 3),
        "doppler_hz": round(doppler_hz, 1),
        "doppler_source": doppler_source,
        "mode": mode_name,
        "demod_backend": _MODE_DEMOD_BACKEND.get(mode_name, "RAW"),
        "bandwidth_hz": round(bw_hz, 1),
        "sample_rate_hz": round(sr_hz, 1),
        "gain_db": round(float(gain), 1),
        "pointing": pointing,
        "prerequisites": [
            "SDR 已连接且可调谐到 tuning_hz",
            "若为定向天线：先按 pointing 指向（无云台则人工对准）",
            "LNB 场景：确认馈电/极化与 10MHz 参考（若使用）",
        ],
        "warnings": warnings,
        "errors": errors,
        "next_steps": steps,
    }
    result["hardware"] = assess_field_hardware(result, site_hardware)
    return result


# ──────────────────────────────────────────────────────────────
# 诊断（纯函数）
# ──────────────────────────────────────────────────────────────

def diagnose_reception(**kwargs: Any) -> Dict[str, Any]:
    """根据测量值给出候选原因与修复动作；`ok` 仅表示没有 error 级问题。"""
    def g(key: str) -> Optional[float]:
        return _number(kwargs.get(key), key)

    snr = g("snr_db")
    measured = g("measured_peak_hz")
    expected_bw = g("expected_bw_hz")
    occupied = g("occupied_bw_hz")
    sample_rate = g("sample_rate_hz")
    gain = g("gain_db")
    elevation = g("elevation_deg")
    doppler = g("doppler_shift_hz")
    lo_error = g("lnb_lo_error_hz")
    dc_spike = g("dc_spike_db")
    squelch = g("squelch_db")
    doppler_applied = bool(kwargs.get("doppler_applied"))
    clipped = bool(kwargs.get("clipped"))
    is_geo = bool(kwargs.get("is_geo"))
    demod = str(kwargs.get("demod") or "").lower()
    decode_kind = str(kwargs.get("decode_kind") or "").lower()
    decode_ok = kwargs.get("decode_ok")
    decode_reason = kwargs.get("decode_reason")

    issues: List[Dict[str, str]] = []

    def add(sev: str, code: str, cause: str, fix: str) -> None:
        issues.append({"severity": sev, "code": code, "cause": cause, "fix": fix})

    if snr is None and measured is None and occupied is None:
        add("warning", "insufficient_data",
            "没有 SNR/峰值/占用带宽中的任何测量值",
            "先执行一次接收或频谱测量，再把测量值传给本工具")

    if expected_bw is not None and expected_bw <= 0:
        expected_bw = None

    no_signal = snr is not None and snr < 3.0
    doppler_bad = (doppler is not None and expected_bw is not None
                   and abs(doppler) > expected_bw / 2.0 and not doppler_applied)
    if doppler_bad:
        add("error" if no_signal else "warning", "doppler_not_applied",
            f"多普勒 {doppler:+.0f} Hz 已超过信号带宽一半，接收仍按标称频点",
            "用多普勒跟踪/过境捕获持续修正，或先按当前多普勒值偏调")
    if no_signal:
        if elevation is not None and elevation <= 2.0:
            add("error", "below_horizon",
                f"目标仰角 {elevation:.1f}°，基本在地平线/遮挡区",
                "等到过境窗口或确认 GEO 可见性；先解决指向再看射频")
        if lo_error is not None and expected_bw is not None and abs(lo_error) > expected_bw / 2.0:
            add("error", "lnb_lo_error",
                f"LNB 本振候选误差 {lo_error:+.0f} Hz，超出信号带宽",
                "用已知信标/强载波测中频峰值，修正 LNB 本振或偏移后重试")
        if gain is not None and gain < 20.0:
            add("warning", "gain_low",
                f"增益 {gain:.0f} dB 偏低",
                "逐步提高增益（每次 5-10 dB），直到噪声底明显抬升但不饱和")
        add("error", "no_signal",
            "当前带宽内没有可分辨信号",
            "按顺序排查：天线指向/极化 → 馈线/LNA 供电 → 频点与模式 → 增益 → 多普勒")
    elif snr is not None and snr < 8.0:
        add("warning", "weak_signal",
            f"SNR {snr:.1f} dB 偏弱，可能只能勉强解码",
            "改善天线/极化与增益；窄带模式确认边带与带宽；必要时缩短距离或等更高仰角")

    if clipped:
        add("error", "adc_clipping",
            "I/Q 出现饱和削顶，会产生互调与假信号",
            "降低 RF 增益 10-20 dB 或开启 AGC，直到峰值不再触顶")

    if measured is not None and expected_bw is not None and abs(measured) > expected_bw / 2.0:
        add("warning", "frequency_offset",
            f"实测峰值偏离中心 {measured:+.0f} Hz",
            "先确认不是多普勒/LNB 本振偏差，再微调频率或标定 ppm")
        if is_geo:
            add("info", "lnb_offset_candidate",
                f"若卫星标称频点准确，该偏移对应的 LNB 本振候选误差约 {-measured:+.0f} Hz",
                "用第二个已知信标复核后再写回本振校正，不要只凭一次测量定论")

    if occupied is not None and expected_bw is not None:
        if occupied > expected_bw * 4.0:
            add("warning", "bandwidth_too_wide",
                f"占用带宽 {occupied:.0f} Hz 远大于预期 {expected_bw:.0f} Hz（邻道/噪声或采样率过宽）",
                "收窄采样率/信道带宽，或换到干扰更少的频点")
        elif occupied < expected_bw * 0.25 and (snr is None or snr >= 8.0):
            add("warning", "bandwidth_too_narrow",
                f"占用带宽 {occupied:.0f} Hz 明显小于预期 {expected_bw:.0f} Hz（可能被滤波/欠采样）",
                "提高采样率或放宽信道带宽后重试")

    if dc_spike is not None and dc_spike > 25.0:
        add("info", "dc_spike",
            f"中心 DC 尖峰比噪底高约 {dc_spike:.0f} dB",
            "开启 IQ 校正/DC 阻断；不要把这个尖峰当成信号")

    if squelch is not None and snr is not None and snr >= 8.0 and squelch > 0:
        add("info", "squelch_may_mute",
            f"静噪阈值 {squelch:.0f} dB 可能高于当前信号",
            "临时关闭静噪或在音频域确认是否有声音")

    if decode_kind and decode_ok is False and (snr is None or snr >= 6.0):
        fix_map = {
            "apt": "确认 NFM/WFM 音频链与 2400Hz 副载波；检查采样率与去加重设置",
            "lrpt": "确认 137.9MHz 附近 150kHz 带宽、OQPSK 符号率与 Viterbi 参数",
            "sstv": "确认 NFM 5kHz 频偏、音频不被静噪截断，并指定正确制式",
            "bpsk": "确认符号率/成型滤波/帧同步字；多普勒残差要小于符号率的一小部分",
        }
        add("error", "decode_failed",
            f"有信号但 {decode_kind} 解码失败" +
            (f"（{decode_reason}）" if decode_reason else ""),
            fix_map.get(decode_kind, "核对解调模式、符号率、帧格式与音频电平平"))

    if (doppler is not None and not doppler_applied and not is_geo and abs(doppler) > 0
            and not doppler_bad):
        add("info", "doppler_present",
            f"存在 {doppler:+.0f} Hz 多普勒，但本次接收未做补偿",
            "窄带/长时接收请用多普勒跟踪；宽带模式可忽略")

    if sample_rate is not None and expected_bw is not None and sample_rate < expected_bw * 1.2:
        add("error", "sample_rate_too_low",
            f"采样率 {sample_rate:.0f} Hz 不足以覆盖 {expected_bw:.0f} Hz 信号",
            "把采样率提高到至少 2 倍信号带宽（建议 4 倍）")

    has_error = any(i["severity"] == "error" for i in issues)
    return {
        "ok": not has_error,
        "issues": issues,
        "next_actions": [i["fix"] for i in issues if i["severity"] in ("error", "warning")],
        "measurements_echo": {
            "snr_db": snr, "measured_peak_hz": measured,
            "occupied_bw_hz": occupied, "expected_bw_hz": expected_bw,
        },
    }


# ──────────────────────────────────────────────────────────────
# IQ 测量 / 音频 / 解码
# ──────────────────────────────────────────────────────────────

def measure_iq(iq: np.ndarray, sample_rate: float,
               expected_bw_hz: Optional[float] = None) -> Dict[str, Any]:
    """对一段基带 IQ 做 SNR/占用带宽/饱和/DC 尖峰测量。"""
    x = np.asarray(iq)
    if x.size < 2048:
        raise ValueError(f"IQ 样本太少（{x.size}），至少需要 2048 点才能测量")
    if not np.iscomplexobj(x):
        raise ValueError("measure_iq 需要复 IQ 样本")
    sr = float(sample_rate)
    if not math.isfinite(sr) or sr <= 0:
        raise ValueError("sample_rate 必须是正数")

    from .dsp import compute_snr, estimate_bandwidth
    bw = float(expected_bw_hz) if expected_bw_hz else min(sr * 0.2, 200_000.0)
    snr = compute_snr(x, signal_band=(-bw / 2.0, bw / 2.0), sample_rate=sr)
    est = estimate_bandwidth(x, sample_rate=sr, threshold_db=-20.0)

    seg = x[: min(len(x), 1 << 16)]
    win = np.hanning(len(seg))
    psd = np.abs(np.fft.fftshift(np.fft.fft(seg * win))) ** 2
    mid = len(psd) // 2
    ring = np.concatenate([psd[max(0, mid - 8):max(0, mid - 2)],
                           psd[mid + 3:mid + 9]]) if mid >= 8 else psd
    dc_spike_db = 10.0 * math.log10((psd[mid] + 1e-12) /
                                    (float(np.median(ring)) + 1e-12))
    absx = np.abs(x)
    clipped_ratio = float(np.mean(absx >= 0.999))
    return {
        "snr_db": round(float(snr["snr_db"]), 2),
        "signal_power_db": round(float(10.0 * math.log10(max(snr["signal_power"], 1e-20))), 2),
        "noise_power_db": round(float(10.0 * math.log10(max(snr["noise_power"], 1e-20))), 2),
        "occupied_bw_hz": round(float(est["bandwidth_hz"]), 1),
        "center_offset_hz": round(float(est["center_freq_hz"]), 1),
        "peak_power_db": round(float(est["peak_power_db"]), 2),
        "dc_spike_db": round(float(dc_spike_db), 1),
        "clipped": bool(clipped_ratio > 0.02),
        "clipped_ratio": round(clipped_ratio, 4),
        "rms": round(float(np.sqrt(np.mean(absx ** 2))), 4),
        "samples": int(len(x)),
        "sample_rate_hz": sr,
    }


def demodulate_to_audio(iq: np.ndarray, sample_rate: float, mode: str) -> Tuple[np.ndarray, float]:
    """IQ → 可听/可解码音频；不支持的纯数据模式明确报错。"""
    m = _mode(mode)
    sr = float(sample_rate)
    if m in ("bpsk", "qpsk", "raw", "lrpt"):
        raise ValueError(f"模式 {m} 是数据模式，不产出音频；请落盘 IQ 后走专用解码器")
    if m in ("apt", "wfm"):
        from .sdr_tools import _wfm_audio_from_iq  # 与 APT 既有链路同源，避免第二套实现
        out_sr = int(min(24_000, sr))
        return _wfm_audio_from_iq(iq, sr, out_sr=out_sr), float(out_sr)

    from .analog_demod import demod_analog
    if m in ("sstv", "nfm", "fm"):
        res = demod_analog(iq, sr, mode="fm", max_dev=5_000.0,
                           audio_bw=3_000.0 if m == "sstv" else 3_500.0)
    elif m == "am":
        res = demod_analog(iq, sr, mode="am", audio_bw=4_500.0)
    elif m == "usb":
        res = demod_analog(iq, sr, mode="usb", audio_bw=2_700.0)
    elif m == "lsb":
        res = demod_analog(iq, sr, mode="lsb", audio_bw=2_700.0)
    else:  # cw
        res = demod_analog(iq, sr, mode="cw", audio_bw=800.0)
    audio = np.asarray(res.get("audio") or [], dtype=np.float64)
    if audio.size == 0:
        raise RuntimeError("解调没有产出音频（输入为空或全部被静噪截断）")
    return audio, float(res.get("sample_rate") or sr)


def save_wav(path: str, audio: np.ndarray, sample_rate: float) -> str:
    import wave
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    data = np.asarray(audio, dtype=np.float64)
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    if peak > 1.0:
        data = data / peak
    pcm = np.clip(data * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(path, "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(int(round(sample_rate)))
        fh.writeframes(pcm.tobytes())
    return os.path.abspath(path)


def decode_sstv_from_iq(iq: np.ndarray, sample_rate: float, out_png: str,
                        mode: str = "auto") -> Dict[str, Any]:
    """IQ → NFM 音频 → SSTV 图像（不落临时 wav）。"""
    audio, audio_sr = demodulate_to_audio(iq, sample_rate, "sstv")
    from .sstv_decoder import decode_audio
    res = decode_audio(audio, int(round(audio_sr)), out_png=out_png, mode=mode)
    res = dict(res)
    res["input_sample_rate_hz"] = float(sample_rate)
    res["audio_sample_rate_hz"] = float(audio_sr)
    return res


# ──────────────────────────────────────────────────────────────
# 真实接收（仅在有硬件时调用）
# ──────────────────────────────────────────────────────────────

def _active_backend(manager: Any):
    if manager is None:
        return None
    try:
        backend = manager.get_active()
    except Exception as e:  # noqa: BLE001 - 管理器未初始化时按无硬件处理
        # 按「无硬件」处理是对的（不炸调用方），但要让日志能区分
        # 「真的没插设备」与「管理器自己坏了」。
        logger.debug("取活动 SDR 后端失败，按无硬件处理: %s", e)
        return None
    if backend is None or not getattr(getattr(backend, "status", None), "connected", False):
        return None
    return backend


def _capture(backend: Any, plan: Dict[str, Any], duration_s: float,
             record_path: Optional[str]) -> Dict[str, Any]:
    """按计划调谐并采集 IQ（可同时落盘）；结束恢复原调谐。"""
    old_freq = backend.get_frequency()
    old_sr = backend.get_sample_rate()
    old_mode = getattr(getattr(backend, "status", None), "demod_mode", None)
    warnings: List[str] = []
    recorder = None
    blocks: List[np.ndarray] = []
    try:
        try:
            backend.set_sample_rate(float(plan["sample_rate_hz"]))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"设置采样率失败（沿用设备当前值）：{exc}")
        try:
            backend.set_gain(float(plan["gain_db"]))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"设置增益失败（沿用设备当前值）：{exc}")
        try:
            backend.set_demod(str(plan.get("demod_backend") or "RAW"))
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"设置解调模式失败（IQ 采集不受影响）：{exc}")
        backend.set_frequency(float(plan["tuning_hz"]))
        sr = float(backend.get_sample_rate() or plan["sample_rate_hz"])

        cap_s = max(0.2, min(float(duration_s), 120.0))
        target = int(sr * cap_s)
        if record_path:
            from .recorder import IQRecorder
            os.makedirs(os.path.dirname(os.path.abspath(record_path)) or ".", exist_ok=True)
            recorder = IQRecorder(
                record_path, sr, float(plan["tuning_hz"]),
                gain=float(plan["gain_db"]),
                description=f"sat_rx {plan.get('display_name') or plan.get('satellite')} "
                            f"{plan.get('mode')}")
            recorder.open()

        got = 0
        while got < target:
            part = backend.read_samples(min(65_536, target - got))
            if part is None or len(part) == 0:
                break
            chunk = np.asarray(part, dtype=np.complex64)
            blocks.append(chunk)
            got += len(chunk)
            if recorder is not None:
                recorder.write(chunk)
        iq = np.concatenate(blocks) if blocks else np.empty(0, dtype=np.complex64)
        rec_paths: Dict[str, Any] = {}
        if recorder is not None:
            recorder.close()
            rec_paths = {"recording": getattr(recorder, "data_path", record_path),
                         "metadata": getattr(recorder, "meta_path", None)}
            recorder = None
        return {
            "iq": iq, "sample_rate_hz": sr, "tuning_hz": float(plan["tuning_hz"]),
            "requested_duration_s": cap_s, "captured_s": len(iq) / sr if sr else 0.0,
            "recording": rec_paths, "warnings": warnings, "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - 硬件边界错误如实返回
        logger.warning("卫星接收采集失败（异常已进错误信封）: %s: %s",
                       type(exc).__name__, exc)
        return {"iq": np.empty(0, dtype=np.complex64), "sample_rate_hz": None,
                "tuning_hz": float(plan["tuning_hz"]), "recording": {},
                "warnings": warnings, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if recorder is not None:
            try:
                recorder.close()
            except Exception as e:  # noqa: BLE001
                logger.debug("采集收尾关闭录制器失败: %s", e)
        for setter, value in (("set_frequency", old_freq),
                              ("set_sample_rate", old_sr)):
            if value is None:
                continue
            try:
                getattr(backend, setter)(value)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"恢复 {setter} 失败：{exc}")
        if old_mode:
            try:
                backend.set_demod(old_mode)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"恢复解调模式失败：{exc}")


def perform_reception(backend: Any, plan: Dict[str, Any], duration_s: float,
                      record_path: Optional[str] = None, decode: bool = True) -> Dict[str, Any]:
    """执行一次接收：采集 → 测量 → 诊断 →（可）音频/解码。"""
    cap = _capture(backend, plan, duration_s, record_path)
    out: Dict[str, Any] = {
        "plan": plan, "capture": {k: v for k, v in cap.items() if k != "iq"},
        "measurements": None, "audio_path": None, "decode": None, "diagnosis": None,
    }
    if cap.get("error"):
        out["error"] = cap["error"]
        return out
    iq = cap["iq"]
    if iq.size == 0:
        out["error"] = "设备没有返回 IQ 样本（数据流中断或设备不支持 IQ）"
        return out

    sr = float(cap["sample_rate_hz"])
    measurements = measure_iq(iq, sr, expected_bw_hz=plan.get("bandwidth_hz"))
    out["measurements"] = measurements

    mode = str(plan.get("mode") or "raw")
    stem = os.path.join("~/.mbdsdr/sat_rx")
    stem = os.path.expanduser(stem)
    os.makedirs(stem, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = os.path.join(stem, f"{plan.get('satellite', 'sat')}_{stamp}")
    audio_path = None
    decode_res = None
    if mode in ("apt", "sstv", "nfm", "fm", "wfm", "am", "usb", "lsb", "cw"):
        try:
            audio, asr = demodulate_to_audio(iq, sr, mode)
            audio_path = save_wav(base + ".wav", audio, asr)
            if decode and mode == "sstv":
                from .sstv_decoder import decode_audio
                decode_res = dict(decode_audio(audio, int(round(asr)),
                                               out_png=base + ".png", mode="auto"))
            elif decode and mode == "apt":
                from .noaa_apt_lite import decode_apt, save_apt_png
                apt = decode_apt(audio, float(asr))
                if apt.get("apt_present"):
                    paths = save_apt_png(apt, base)
                    decode_res = {"apt_present": True, "paths": paths}
                else:
                    decode_res = {"apt_present": False,
                                  "reason": apt.get("reason", "no_apt")}
        except Exception as exc:  # noqa: BLE001 - 音频/解码是附加产物
            logger.debug("卫星音频/解码附加产物失败（IQ 已采到）: %s: %s",
                         type(exc).__name__, exc)
            decode_res = {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    if decode and mode == "lrpt":
        # LRPT 是数据模式：把本次 IQ 落盘后直接复用既有 QPSK→RS→图像链路，
        # 避免让调用方再手工拼一次文件路径与符号率。
        try:
            from .sdr_tools import _meteor_lrpt_decode_iq_fn_tool
            iq_path = (cap.get("recording") or {}).get("recording")
            if not iq_path:
                iq_path = base + ".cf32"
                np.asarray(iq, dtype=np.complex64).tofile(iq_path)
            tr = _meteor_lrpt_decode_iq_fn_tool({
                "iq_path": iq_path, "sample_rate": sr,
                "out_png": base + "_lrpt.png",
            })
            decode_res = (tr.data if isinstance(tr.data, dict)
                          else {"success": bool(tr.success), "message": tr.content})
            decode_res.setdefault("success", bool(tr.success))
        except Exception as exc:  # noqa: BLE001
            logger.debug("LRPT 解码链失败（IQ 文件已保留）: %s: %s",
                         type(exc).__name__, exc)
            decode_res = {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    out["audio_path"] = audio_path
    out["decode"] = decode_res

    decode_kind = ""
    decode_ok = None
    decode_reason = None
    if mode in ("apt", "lrpt", "sstv", "bpsk"):
        decode_kind = mode
    if isinstance(decode_res, dict):
        decode_ok = bool(decode_res.get("success") or decode_res.get("apt_present"))
        decode_reason = decode_res.get("error") or decode_res.get("reason")

    out["diagnosis"] = diagnose_reception(
        expected_bw_hz=plan.get("bandwidth_hz"),
        measured_peak_hz=measurements.get("center_offset_hz"),
        snr_db=measurements.get("snr_db"),
        occupied_bw_hz=measurements.get("occupied_bw_hz"),
        sample_rate_hz=sr,
        gain_db=plan.get("gain_db"),
        elevation_deg=(plan.get("pointing") or {}).get("elevation_deg"),
        doppler_shift_hz=plan.get("doppler_hz"),
        doppler_applied=bool(plan.get("doppler_hz")),
        lnb_lo_error_hz=(plan.get("lnb_lo_error_hz")),
        dc_spike_db=measurements.get("dc_spike_db"),
        clipped=measurements.get("clipped"),
        is_geo=plan.get("orbit_class") == "geo",
        demod=mode, decode_kind=decode_kind, decode_ok=decode_ok,
        decode_reason=decode_reason,
    )
    return out


# ──────────────────────────────────────────────────────────────
# 文本格式
# ──────────────────────────────────────────────────────────────

def _format_plan(plan: Dict[str, Any]) -> str:
    lines = [f"=== 接收计划 · {plan['display_name']} ==="]
    lines.append(f"轨道类别: {plan['orbit_class'].upper()}   链路: {plan['mode']} / "
                 f"{plan['rf_hz']/1e6:.6f} MHz")
    if plan["downconverter"] == "lnb":
        lines.append(f"下变频: RF {plan['rf_hz']/1e6:.6f} MHz − LO "
                     f"{plan['local_oscillator_hz']/1e6:.6f} MHz → IF "
                     f"{plan['if_hz']/1e6:.6f} MHz"
                     f"（{'频谱反转' if plan['spectral_inversion'] else '频谱不反转'}）")
    lines.append(f"调谐: {plan['tuning_hz']/1e6:.6f} MHz   解调: {plan['demod_backend']}   "
                 f"带宽: {plan['bandwidth_hz']/1e3:.1f} kHz   "
                 f"采样率: {plan['sample_rate_hz']/1e3:.1f} kS/s   增益: {plan['gain_db']:.0f} dB")
    lines.append(f"多普勒: {plan['doppler_hz']:+.0f} Hz（{plan['doppler_source']}）")
    p = plan.get("pointing")
    if p:
        extra = f"，距离 {p['range_km']:.0f} km" if p.get("range_km") else ""
        lines.append(f"指向: 方位 {p['azimuth_deg']:.1f}° / 仰角 {p['elevation_deg']:.1f}°"
                     f"（{p['source']}{extra}）")
    else:
        lines.append("指向: 未计算（需要站址或显式 az/el）")
    if plan.get("link_note"):
        lines.append(f"链路注记: {plan['link_note']}")
    if plan.get("source"):
        lines.append(f"数据来源: {plan['source']}")
    hw = plan.get("hardware") or {}
    if hw:
        status_cn = {"ready": "现场可跑", "degraded": "可跑但降级",
                     "blocked": "缺关键硬件，只能规划"}.get(hw.get("status"), hw.get("status"))
        lines.append(f"现场硬件: {status_cn}")
        for item in hw.get("missing") or []:
            mark = "缺(阻断)" if item.get("blocking") else "缺(降级)"
            lines.append(f"- {mark} {item['item']}：{item['why']}")
            lines.append(f"  替代: {item['workaround']}")
    if plan["warnings"]:
        lines.append("提示:")
        lines.extend(f"- {w}" for w in plan["warnings"])
    if plan["errors"]:
        lines.append("阻断问题:")
        lines.extend(f"- {e}" for e in plan["errors"])
    lines.append("下一步:")
    lines.extend(f"{i+1}. {s}" for i, s in enumerate(plan["next_steps"]))
    return "\n".join(lines)


def _format_diagnosis(diag: Dict[str, Any]) -> str:
    if diag.get("ok"):
        head = "=== 接收诊断：未发现阻断性问题 ==="
    else:
        head = "=== 接收诊断：发现阻断性问题 ==="
    lines = [head]
    if not diag.get("issues"):
        lines.append("没有可诊断的异常（输入测量值有限）。")
    for i, issue in enumerate(diag.get("issues") or [], 1):
        lines.append(f"{i}. [{issue['severity']}] {issue['code']}: {issue['cause']}")
        lines.append(f"   修复: {issue['fix']}")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────
# 工具注册
# ──────────────────────────────────────────────────────────────

def register_satellite_rx_tools(registry: Any, manager: Any = None) -> None:
    """注册 5 个卫星接收工具（统一 ToolRegistry，参数由 schema 校验）。"""

    def _plan_tool(args: Dict[str, Any]) -> ToolResult:
        try:
            plan = plan_reception(
                str(args.get("satellite", "")),
                link_index=int(args.get("link_index", 0)),
                now=_number(args.get("timestamp"), "timestamp"),
                latitude=_number(args.get("latitude"), "latitude"),
                longitude=_number(args.get("longitude"), "longitude"),
                altitude_m=_number(args.get("altitude_m"), "altitude_m"),
                azimuth_deg=_number(args.get("azimuth_deg"), "azimuth_deg"),
                elevation_deg=_number(args.get("elevation_deg"), "elevation_deg"),
                tle_line1=args.get("tle_line1"), tle_line2=args.get("tle_line2"),
                frequency_hz=_number(args.get("frequency_hz"), "frequency_hz", positive=True),
                mode=args.get("mode"),
                sample_rate_hz=_number(args.get("sample_rate_hz"), "sample_rate_hz", positive=True),
                gain_db=_number(args.get("gain_db"), "gain_db"),
                device_min_hz=_number(args.get("device_min_hz"), "device_min_hz", positive=True),
                device_max_hz=_number(args.get("device_max_hz"), "device_max_hz", positive=True),
            )
        except (ValueError, RuntimeError) as exc:
            return ToolResult(success=False, content=f"接收计划失败: {exc}")
        return ToolResult(success=not plan["errors"], content=_format_plan(plan), data=plan)

    def _diagnose_tool(args: Dict[str, Any]) -> ToolResult:
        try:
            diag = diagnose_reception(**args)
        except (ValueError, TypeError) as exc:
            return ToolResult(success=False, content=f"诊断参数错误: {exc}")
        return ToolResult(success=True, content=_format_diagnosis(diag), data=diag)

    def _lnb_tool(args: Dict[str, Any]) -> ToolResult:
        try:
            sat = str(args.get("satellite") or "qo_100")
            preview = plan_reception(
                sat,
                link_index=int(args.get("link_index", 0)),
                frequency_hz=_number(args.get("rf_hz"), "rf_hz", positive=True),
                mode=args.get("mode"),
                sample_rate_hz=_number(args.get("sample_rate_hz"), "sample_rate_hz", positive=True),
                gain_db=_number(args.get("gain_db"), "gain_db"),
                latitude=_number(args.get("latitude"), "latitude"),
                longitude=_number(args.get("longitude"), "longitude"),
            )
        except (ValueError, RuntimeError) as exc:
            return ToolResult(success=False, content=f"LNB 接收规划失败: {exc}")

        lo_override = _number(args.get("lo_hz"), "lo_hz", positive=True)
        if lo_override:
            try:
                if_hz, inversion, mode_name = _downconvert(
                    float(preview["rf_hz"]), lo_override, str(preview["mode"]))
            except ValueError as exc:
                return ToolResult(success=False, content=f"LNB 参数错误: {exc}")
            preview.update({
                "local_oscillator_hz": lo_override, "if_hz": round(if_hz, 3),
                "spectral_inversion": inversion, "mode": mode_name,
                "tuning_hz": round(if_hz, 3),
                "demod_backend": _MODE_DEMOD_BACKEND.get(mode_name, "RAW"),
            })
        elif not preview.get("local_oscillator_hz"):
            return ToolResult(
                success=False,
                content="错误: 该链路没有登记本振，必须显式提供 lo_hz 才能做 LNB 下变频")

        duration = _number(args.get("duration_s"), "duration_s")
        duration = 8.0 if duration is None else duration
        backend = _active_backend(manager)
        if backend is None:
            hw = preview.get("hardware") or {}
            blocked_lnb = any(m.get("blocking") and "LNB" in m.get("item", "")
                              for m in hw.get("missing") or [])
            if blocked_lnb:
                head = ("现场缺 10GHz LNB/馈源：射频在 GHz 频段，SDR 无法直接调谐。"
                        "下面是可执行的下变频规划；接入 LNB 后按 IF 频点重试，"
                        "没有 LNB 时不要期待收到信号。")
            else:
                head = ("缺 SDR 接收设备或未连接：只返回下变频规划，不做接收。"
                        "请接入 SDR 并 sdr_connect 后重试。")
            text = head + "\n\n" + _format_plan(preview)
            return ToolResult(success=False, content=text,
                              data={"plan": preview, "hardware": hw,
                                    "error": "hardware_unavailable"})
        if duration <= 0:
            return ToolResult(success=True, content=_format_plan(preview), data=preview)

        record_path = args.get("record_path")
        result = perform_reception(backend, preview, duration, record_path, decode=False)
        if result.get("error"):
            return ToolResult(success=False,
                              content=f"LNB 接收失败: {result['error']}",
                              data={"plan": preview, "error": result["error"]})
        m = result.get("measurements") or {}
        diag = result.get("diagnosis") or {}
        offset = m.get("center_offset_hz")
        text = _format_plan(preview) + "\n\n=== 实测 ===\n"
        text += (f"SNR: {m.get('snr_db')} dB   占用带宽: {m.get('occupied_bw_hz')} Hz   "
                 f"中心偏移: {offset} Hz   DC 尖峰: {m.get('dc_spike_db')} dB\n")
        if result.get("audio_path"):
            text += f"音频: {result['audio_path']}\n"
        if result.get("recording", {}).get("recording"):
            text += f"IQ 落盘: {result['recording']['recording']}\n"
        text += "\n" + _format_diagnosis(diag)
        data = {"plan": preview, "measurements": m, "diagnosis": diag,
                "audio_path": result.get("audio_path"),
                "recording": result.get("recording") or {},
                "warnings": (result.get("capture") or {}).get("warnings") or []}
        return ToolResult(success=True, content=text, data=data)

    def _sstv_tool(args: Dict[str, Any]) -> ToolResult:
        out_png = os.path.expanduser(
            str(args.get("output_path") or "~/.mbdsdr/sat_rx/sstv.png"))
        mode = str(args.get("sstv_mode") or "auto")
        input_path = args.get("input_path")
        try:
            if input_path:
                path = os.path.expanduser(str(input_path))
                if not os.path.exists(path):
                    return ToolResult(success=False, content=f"错误: 文件不存在: {path}")
                if path.lower().endswith(".wav"):
                    from .sstv_decoder import decode_sstv
                    res = decode_sstv(path, output_path=out_png, mode=mode)
                else:
                    explicit_sr = _number(args.get("sample_rate_hz"), "sample_rate_hz",
                                          positive=True)
                    demod = str(args.get("demod") or "").strip().lower()
                    if demod:
                        # 显式声明解调：FM/USB/LSB 的结果完全不同，不能猜。
                        if demod not in ("fm", "usb", "lsb"):
                            return ToolResult(
                                success=False,
                                content="错误: demod 必须是 fm/usb/lsb")
                        from .decoders import decode_sstv_iq
                        out_dir = os.path.dirname(os.path.abspath(out_png)) or "."
                        res = decode_sstv_iq(
                            path, output_dir=out_dir, mode=mode,
                            sample_rate=explicit_sr, demod=demod,
                            offset_hz=args.get("offset_hz"))
                        if res.get("error"):
                            return ToolResult(
                                success=False,
                                content=f"SSTV 解码失败: {res['error']}",
                                data=res)
                        res.setdefault("success", True)
                    else:
                        if explicit_sr is None and not os.path.exists(path + ".json"):
                            return ToolResult(
                                success=False,
                                content="错误: 读原始 IQ 必须提供 sample_rate_hz"
                                        "（或同名 .json sidecar），否则无法确定采样率")
                        from .baseband_io import load_iq
                        loaded = load_iq(path, explicit_sr)
                        if loaded.get("error"):
                            return ToolResult(success=False,
                                              content=f"错误: {loaded['error']}")
                        iq = loaded["iq"]
                        sr = float(loaded["sample_rate"])
                        # 只取前 180 秒，避免长录音一次性解调占满内存
                        limit = int(sr * 180)
                        if len(iq) > limit:
                            iq = iq[:limit]
                        res = decode_sstv_from_iq(iq, sr, out_png, mode)
            else:
                backend = _active_backend(manager)
                if backend is None:
                    return ToolResult(
                        success=False,
                        content="缺 SDR 接收设备或未连接：SSTV 实时解调需要 SDR + 天线；"
                                "若已有录音，可直接给 input_path（WAV/IQ）做完全离线的解码")
                freq = _number(args.get("frequency_hz"), "frequency_hz", positive=True)
                if freq is None:
                    return ToolResult(success=False,
                                      content="错误: 实时接收必须提供 frequency_hz")
                doppler = _number(args.get("doppler_hz"), "doppler_hz") or 0.0
                plan = {
                    "satellite": "sstv_live", "display_name": "SSTV 实时接收",
                    "rf_hz": float(freq), "downconverter": "none",
                    "if_hz": float(freq), "tuning_hz": float(freq) + doppler,
                    "mode": "sstv", "demod_backend": "NFM",
                    "bandwidth_hz": 12_500.0,
                    "sample_rate_hz": _number(args.get("sample_rate_hz"), "sample_rate_hz",
                                              positive=True) or 240_000.0,
                    "gain_db": _number(args.get("gain_db"), "gain_db") or 30.0,
                    "orbit_class": "leo", "pointing": None, "doppler_hz": doppler,
                }
                cap = _capture(backend, plan, _number(args.get("duration_s"),
                                                      "duration_s") or 40.0,
                               args.get("record_path"))
                if cap.get("error"):
                    return ToolResult(success=False,
                                      content=f"SSTV 接收失败: {cap['error']}")
                if cap["iq"].size == 0:
                    return ToolResult(success=False,
                                      content="SSTV 接收失败: 设备没有返回 IQ 样本")
                res = decode_sstv_from_iq(cap["iq"], float(cap["sample_rate_hz"]),
                                          out_png, mode)
                res["capture"] = {k: v for k, v in cap.items() if k != "iq"}
        except (ValueError, RuntimeError, OSError) as exc:
            return ToolResult(success=False, content=f"SSTV 解码失败: {exc}")

        ok = bool(res.get("success"))
        if ok:
            text = (f"SSTV 解码成功: {res.get('mode')} {res.get('width')}x{res.get('height')}，"
                    f"行数 {res.get('rows_decoded')}，输出 {res.get('output_path')}")
        else:
            text = f"SSTV 未解出图像: {res.get('error') or res.get('reason') or '未检测到 VIS/同步头'}"
        return ToolResult(success=ok, content=text, data=res)

    def _session_tool(args: Dict[str, Any]) -> ToolResult:
        action = str(args.get("action") or "plan").lower()
        if action not in ("plan", "point", "receive", "full", "diagnose"):
            return ToolResult(
                success=False,
                content="错误: action 只能是 plan/point/receive/full/diagnose")
        if action == "diagnose":
            return _diagnose_tool(args)

        try:
            plan = plan_reception(
                str(args.get("satellite", "")),
                link_index=int(args.get("link_index", 0)),
                latitude=_number(args.get("latitude"), "latitude"),
                longitude=_number(args.get("longitude"), "longitude"),
                altitude_m=_number(args.get("altitude_m"), "altitude_m"),
                azimuth_deg=_number(args.get("azimuth_deg"), "azimuth_deg"),
                elevation_deg=_number(args.get("elevation_deg"), "elevation_deg"),
                frequency_hz=_number(args.get("frequency_hz"), "frequency_hz", positive=True),
                mode=args.get("mode"),
                sample_rate_hz=_number(args.get("sample_rate_hz"), "sample_rate_hz",
                                       positive=True),
                gain_db=_number(args.get("gain_db"), "gain_db"),
                device_min_hz=_number(args.get("device_min_hz"), "device_min_hz",
                                      positive=True),
                device_max_hz=_number(args.get("device_max_hz"), "device_max_hz",
                                      positive=True),
            )
        except (ValueError, RuntimeError) as exc:
            return ToolResult(success=False, content=f"接收会话失败: {exc}")

        if action == "plan":
            return ToolResult(success=not plan["errors"], content=_format_plan(plan), data=plan)

        pointed = False
        point_note = ""
        if action in ("point", "full") or bool(args.get("point", False)):
            p = plan.get("pointing") or {}
            if p.get("azimuth_deg") is None:
                if action == "point":
                    return ToolResult(
                        success=False,
                        content="无法指向：计划里没有方位/仰角。请给站址+内置 TLE，"
                                "或直接提供 azimuth_deg/elevation_deg。",
                        data=plan)
                point_note = "未指向（缺少 az/el）"
            else:
                try:
                    from .sdr_tools import _get_gimbal_controller
                    gc = _get_gimbal_controller()
                    r = gc.point_to(float(p["azimuth_deg"]), float(p["elevation_deg"]))
                    pointed = bool(r.get("ok"))
                    point_note = r.get("note") or ("已指向" if pointed else
                                                   f"指向失败: {r.get('error')}")
                    if not pointed and action == "point":
                        return ToolResult(success=False,
                                          content=f"指向失败: {point_note}",
                                          data={"plan": plan, "gimbal": r})
                except Exception as exc:  # noqa: BLE001 - 云台是可选硬件
                    logger.debug("云台指向失败（可选硬件）: %s: %s",
                                 type(exc).__name__, exc)
                    point_note = f"云台不可用: {type(exc).__name__}: {exc}"
                    if action == "point":
                        return ToolResult(success=False, content=point_note,
                                          data={"plan": plan})

        if action == "point":
            return ToolResult(success=pointed,
                              content=f"指向完成: {point_note}\n\n{_format_plan(plan)}",
                              data={"plan": plan, "pointed": pointed})

        backend = _active_backend(manager)
        if backend is None:
            hw = plan.get("hardware") or {}
            head = ("缺 SDR 接收设备或未连接：无法接收。请接入 SDR 并 sdr_connect 后重试。"
                    if hw.get("status") != "blocked"
                    else "该链路还缺关键硬件（见下），现场只能做规划，不能直接接收。")
            return ToolResult(
                success=False,
                content=head + "\n\n" + _format_plan(plan),
                data={"plan": plan, "hardware": hw,
                      "error": "hardware_unavailable"})
        duration = _number(args.get("duration_s"), "duration_s") or 8.0
        result = perform_reception(backend, plan, duration,
                                   args.get("record_path"), decode=True)
        if result.get("error"):
            return ToolResult(success=False,
                              content=f"接收失败: {result['error']}\n\n{_format_plan(plan)}",
                              data={"plan": plan, "error": result["error"]})
        m = result.get("measurements") or {}
        diag = result.get("diagnosis") or {}
        text = _format_plan(plan) + "\n\n=== 接收结果 ===\n"
        text += (f"SNR: {m.get('snr_db')} dB   占用带宽: {m.get('occupied_bw_hz')} Hz   "
                 f"中心偏移: {m.get('center_offset_hz')} Hz   饱和: {m.get('clipped')}\n")
        if result.get("audio_path"):
            text += f"音频: {result['audio_path']}\n"
        if result.get("decode"):
            d = result["decode"]
            text += f"解码: {json.dumps(d, ensure_ascii=False)[:600]}\n"
        text += "\n" + _format_diagnosis(diag)
        data = {"plan": plan, "pointed": pointed, "point_note": point_note,
                "measurements": m, "diagnosis": diag,
                "audio_path": result.get("audio_path"),
                "decode": result.get("decode"),
                "recording": (result.get("capture") or {}).get("recording") or {},
                "warnings": (result.get("capture") or {}).get("warnings") or []}
        return ToolResult(success=True, content=text, data=data)

    registry.register(
        name="sat_rx_plan",
        description=(
            "卫星接收计划（纯计算）：把选中的卫星翻译成频率/中频/LNB 下变频/模式/"
            "带宽/采样率/多普勒/指向 az-el/前置条件/下一步。加密参数默认读目录，"
            "也可显式覆盖。前置条件：卫星名来自 sat_links 或 sat_profiles；算指向需"
            "站址+内置 TLE 或显式 az/el/TLE。不触硬件、不联网（内置 TLE 缓存除外），"
            "不会伪造频点；未知星名报错并列出可用名单。能力边界：不预测过境时刻，"
            "过境请用 sdr_satellite_passes。"),
        parameters={
            "type": "object",
            "properties": {
                "satellite": {"type": "string", "description": "星名（目录键/显示名/别名）"},
                "link_index": {"type": "integer", "description": "下行链路序号，默认 0"},
                "latitude": {"type": "number", "description": "地面站纬度"},
                "longitude": {"type": "number", "description": "地面站经度"},
                "altitude_m": {"type": "number", "description": "地面站海拔米，默认 0"},
                "timestamp": {"type": "number", "description": "Unix UTC 秒；缺省当前时刻"},
                "azimuth_deg": {"type": "number", "description": "显式指向方位，需与 elevation_deg 同给"},
                "elevation_deg": {"type": "number", "description": "显式指向仰角"},
                "tle_line1": {"type": "string", "description": "自定义 TLE 第 1 行（无内置 TLE 时用）"},
                "tle_line2": {"type": "string", "description": "自定义 TLE 第 2 行"},
                "frequency_hz": {"type": "number", "description": "覆盖目录下行频点 Hz"},
                "mode": {"type": "string",
                         "description": "覆盖解调模式：apt/lrpt/sstv/nfm/wfm/am/usb/lsb/cw/bpsk/raw"},
                "sample_rate_hz": {"type": "number", "description": "覆盖采样率 Hz"},
                "gain_db": {"type": "number", "description": "覆盖增益 dB"},
                "device_min_hz": {"type": "number", "description": "设备频率下限 Hz（可选校验）"},
                "device_max_hz": {"type": "number", "description": "设备频率上限 Hz（可选校验）"},
            },
            "required": ["satellite"],
        },
        handler=_plan_tool, category="satellite", write=False)

    registry.register(
        name="sat_rx_diagnose",
        description=(
            "卫星接收诊断（纯计算）：输入 SNR/峰值偏移/占用带宽/增益/仰角/多普勒/"
            "LNB 本振误差/饱和/DC 尖峰/解码结果，输出按严重度排序的候选原因与修复"
            "动作。前置条件：至少给 snr_db、measured_peak_hz、occupied_bw_hz 之一；"
            "给的测量越多判断越准。失败恢复：参数非法返回错误并指出字段；不触硬件、"
            "不修改状态。能力边界：只给候选与排查顺序，不把候选说成确诊；不生成虚构"
            "测量值，数据不足时如实返回 insufficient_data。"),
        parameters={
            "type": "object",
            "properties": {
                "snr_db": {"type": "number", "description": "实测 SNR dB"},
                "measured_peak_hz": {"type": "number", "description": "峰值相对中心偏移 Hz"},
                "expected_bw_hz": {"type": "number", "description": "预期信号带宽 Hz"},
                "occupied_bw_hz": {"type": "number", "description": "实测占用带宽 Hz"},
                "sample_rate_hz": {"type": "number", "description": "当前采样率 Hz"},
                "gain_db": {"type": "number", "description": "当前 RF 增益 dB"},
                "elevation_deg": {"type": "number", "description": "目标仰角"},
                "doppler_shift_hz": {"type": "number", "description": "当前多普勒 Hz"},
                "doppler_applied": {"type": "boolean", "description": "接收是否已补偿多普勒"},
                "lnb_lo_error_hz": {"type": "number", "description": "LNB 本振候选误差 Hz"},
                "dc_spike_db": {"type": "number", "description": "中心 DC 尖峰高出噪底 dB"},
                "clipped": {"type": "boolean", "description": "I/Q 是否饱和"},
                "squelch_db": {"type": "number", "description": "静噪阈值 dB"},
                "is_geo": {"type": "boolean", "description": "是否 GEO 目标"},
                "demod": {"type": "string", "description": "当前解调模式"},
                "decode_kind": {"type": "string", "description": "解码器类型：apt/lrpt/sstv/bpsk"},
                "decode_ok": {"type": "boolean", "description": "解码是否成功"},
                "decode_reason": {"type": "string", "description": "解码失败原因"},
            },
            "required": [],
        },
        handler=_diagnose_tool, category="satellite", write=False)

    registry.register(
        name="sdr_lnb_receive",
        description=(
            "LNB/下变频接收（QO-100 等）：按 RF−LO 算中频、判断频谱反转（USB/LSB "
            "互换）、调谐、采集 IQ/音频并现场诊断。前置条件：卫星已在目录且有本振，"
            "或显式给 rf_hz+lo_hz；接收需先 sdr_connect。副作用：会临时改频率/采样率/"
            "增益/解调并在结束后恢复；给 record_path 时持续写盘。失败恢复：无硬件时"
            "只返回规划并明确报错；LO 未给且目录没有则直接报错，不猜本振。能力边界："
            "不做 LEO 多普勒跟踪；不测量 LNB 实际本振，只给候选偏移。"),
        parameters={
            "type": "object",
            "properties": {
                "satellite": {"type": "string", "description": "目录星名，默认 qo_100"},
                "link_index": {"type": "integer", "description": "链路序号，默认 0"},
                "rf_hz": {"type": "number", "description": "覆盖射频下行频率 Hz"},
                "lo_hz": {"type": "number", "description": "覆盖 LNB 本振 Hz"},
                "mode": {"type": "string", "description": "覆盖解调模式：usb/lsb/cw/nfm/raw"},
                "duration_s": {"type": "number", "description": "接收时长秒，默认 8"},
                "sample_rate_hz": {"type": "number", "description": "覆盖采样率 Hz"},
                "gain_db": {"type": "number", "description": "覆盖增益 dB"},
                "latitude": {"type": "number", "description": "站址纬度（可选，用于 GEO 指向）"},
                "longitude": {"type": "number", "description": "站址经度"},
                "record_path": {"type": "string", "description": "IQ 落盘路径（SigMF），可选"},
            },
            "required": [],
        },
        handler=_lnb_tool, category="sdr_decode", write=False)

    registry.register(
        name="sdr_sstv_receive",
        description=(
            "SSTV 接收/解调：输入 IQ 文件、WAV 或实时 frequency_hz，内置 NFM 鉴频→"
            "音频→VIS/制式识别→PNG，支持 Martin/Scottie/Robot/PD 等制式。前置条件："
            "给 input_path 或先连接 SDR 并给 frequency_hz；实时接收需正确 NFM 频偏与"
            "不被静噪截断。IQ 文件可显式给 demod=fm/usb/lsb 按声明解调（SSB 另需"
            "offset_hz），不给 demod 时沿用旧 NFM 路径。副作用：实时模式会临时改调谐"
            "并在结束后恢复；解码成功才落盘 PNG。失败恢复：无 VIS/同步头时"
            "success=false 并给原因，不伪造图像；文件不存在/模式非法直接报错。"
            "能力边界：不识别语音内容；SSTV 卫星通联的多普勒需调用方用 doppler_hz 预补偿。"),
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "IQ 或 WAV 文件路径；省略则实时接收"},
                "sample_rate_hz": {"type": "number", "description": "IQ 采样率（读原始 IQ 时必填；也可用同名 .json sidecar）"},
                "demod": {"type": "string", "description": "IQ 解调方式 fm/usb/lsb；显式声明后按声明解调，省略沿用 NFM"},
                "offset_hz": {"type": "number", "description": "SSB 载波偏移 Hz；demod=usb/lsb 时必填"},
                "frequency_hz": {"type": "number", "description": "实时接收频率 Hz"},
                "doppler_hz": {"type": "number", "description": "预补偿多普勒 Hz，默认 0"},
                "duration_s": {"type": "number", "description": "实时接收时长秒，默认 40"},
                "gain_db": {"type": "number", "description": "实时接收增益 dB，默认 30"},
                "sstv_mode": {"type": "string", "description": "制式名或 auto，默认 auto"},
                "output_path": {"type": "string", "description": "输出 PNG 路径"},
                "record_path": {"type": "string", "description": "实时接收同时落 IQ，可选"},
            },
            "required": [],
        },
        handler=_sstv_tool, category="sdr_decode", write=False)

    registry.register(
        name="sat_rx_session",
        description=(
            "卫星接收会话（选星→指向→接收→诊断）：action=plan 出计划；point 驱动云台"
            "指向；receive 按计划调谐、采集 IQ、测量 SNR/带宽/频偏、生成音频并自动诊断；"
            "full 先指向再接收；diagnose 只做诊断。前置条件：receive/full 需先 sdr_connect；"
            "point 需云台已连接且计划里有 az/el。副作用：会临时改频率/采样率/增益/解调并"
            "在结束后恢复；会写 IQ/音频/解码产物；point 会真实转动云台。失败恢复：无硬件、"
            "无指向、云台失败都明确报错并保留计划，修正后可重试。能力边界：不做发射；"
            "不预测过境；无内置 TLE 的星需显式 az/el 或自定义 TLE；不把弱信号诊断写成确诊。"),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["plan", "point", "receive", "full", "diagnose"]},
                "satellite": {"type": "string", "description": "星名（目录键/显示名/别名）"},
                "link_index": {"type": "integer", "description": "下行链路序号，默认 0"},
                "latitude": {"type": "number", "description": "地面站纬度"},
                "longitude": {"type": "number", "description": "地面站经度"},
                "altitude_m": {"type": "number", "description": "地面站海拔米"},
                "azimuth_deg": {"type": "number", "description": "显式指向方位"},
                "elevation_deg": {"type": "number", "description": "显式指向仰角"},
                "frequency_hz": {"type": "number", "description": "覆盖下行频率 Hz"},
                "mode": {"type": "string", "description": "覆盖解调模式"},
                "sample_rate_hz": {"type": "number", "description": "覆盖采样率 Hz"},
                "gain_db": {"type": "number", "description": "覆盖增益 dB"},
                "duration_s": {"type": "number", "description": "接收时长秒，默认 8"},
                "point": {"type": "boolean", "description": "receive 时是否先指向，默认 false"},
                "record_path": {"type": "string", "description": "IQ 落盘路径，可选"},
                "device_min_hz": {"type": "number", "description": "设备频率下限 Hz"},
                "device_max_hz": {"type": "number", "description": "设备频率上限 Hz"},
                "snr_db": {"type": "number", "description": "diagnose 用：实测 SNR dB"},
                "measured_peak_hz": {"type": "number", "description": "diagnose 用：峰值偏移 Hz"},
                "expected_bw_hz": {"type": "number", "description": "diagnose 用：预期带宽 Hz"},
                "occupied_bw_hz": {"type": "number", "description": "diagnose 用：实测占用带宽 Hz"},
                "doppler_shift_hz": {"type": "number", "description": "diagnose 用：多普勒 Hz"},
                "doppler_applied": {"type": "boolean", "description": "diagnose 用：是否已补偿"},
                "clipped": {"type": "boolean", "description": "diagnose 用：是否饱和"},
                "is_geo": {"type": "boolean", "description": "diagnose 用：是否 GEO"},
                "decode_kind": {"type": "string", "description": "diagnose 用：解码器类型"},
                "decode_ok": {"type": "boolean", "description": "diagnose 用：解码是否成功"},
            },
            "required": ["action"],
        },
        handler=_session_tool, category="satellite", write=False)
