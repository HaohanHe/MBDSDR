# SPDX-License-Identifier: MIT
"""卫星接收计划：把逐星档案、站址、时基、过境与解码器缝成一份可执行清单。

本模块只读：不碰 SDR/云台、不录制、不联网。它消除的是 Agent 最大的
不确定性——「这颗星该用哪个下行、什么模式、哪个解码器、缺什么」。
硬件动作仍由既有工具与确认门执行；计划里的 ``{{recording.path}}`` 是
执行期占位符，不是虚构文件。
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import orbit, sat_links
from .new_spacetime import get_time_engine
from .sat_passes import (PASS_WINDOW_MAX_HOURS, PASS_WINDOW_MIN_HOURS,
                         GroundStation, predict_passes)
from .station import (resolve_station, station_from_config, station_from_user,
                      trust_for_calculation)

logger = logging.getLogger(__name__)


def _blocker(code: str, message: str) -> Dict[str, str]:
    return {"code": code, "message": message}


def _station(args: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    lat = args.get("observer_lat")
    lon = args.get("observer_lon")
    user = None
    if lat is not None and lon is not None:
        user = station_from_user(
            float(lat), float(lon), float(args.get("observer_alt_m", 0.0) or 0.0),
            origin="reception_plan")
    fix = resolve_station(user=user, config=station_from_config())
    ev = trust_for_calculation(fix)
    return fix, ev


def _start_unix(explicit: Optional[float]) -> Tuple[Optional[float], str, List[Dict[str, str]]]:
    if explicit is not None:
        try:
            value = float(explicit)
        except (TypeError, ValueError):
            return None, "invalid", [_blocker("bad_param", "start_unix 必须是有限 Unix 秒")]
        if not math.isfinite(value) or value <= 0:
            return None, "invalid", [_blocker("bad_param", "start_unix 必须是有限 Unix 秒")]
        return value, "explicit", []
    try:
        return float(get_time_engine().now_unix()), "time_engine", []
    except Exception as exc:  # noqa: BLE001 - 时基故障必须显式 blocker
        # 已如实上抛 time_basis_unavailable blocker，日志补原始异常
        logger.debug("时间引擎读数失败，计划标记时基不可用: %s", exc)
        return None, "unavailable", [_blocker(
            "time_basis_unavailable",
            f"时间基准不可用（{type(exc).__name__}: {exc}）；不退回墙钟")]


def _tle(norad: Optional[int], labels: List[str], line1: Optional[str],
         line2: Optional[str], needs_tle: Any = None
         ) -> Tuple[Optional[Tuple[str, str]], Dict[str, Any], List[Dict[str, str]]]:
    if line1 or line2:
        if not line1 or not line2:
            return None, {"source": "explicit", "status": "invalid"}, [
                _blocker("bad_param", "tle_line1 与 tle_line2 必须同时提供")]
        return (str(line1), str(line2)), {"source": "explicit", "status": "provided"}, []
    if norad is None:
        if needs_tle is False:
            return None, {"source": "none", "status": "not_required"}, []
        # 缺 NORAD 的 LEO 星：不能声称「不需要 TLE」，也不能猜轨道；如实阻断。
        return None, {"source": "none", "status": "unavailable"}, [
            _blocker("tle_unavailable",
                     "档案没有 NORAD 编号，无法离线预测过境；请先补充真实 TLE，"
                     "计划不会联网猜取")]
    try:
        rec = orbit.fetch_tle_record(int(norad), allow_network=False)
    except Exception as e:
        # 本地 TLE 缓存读取失败 → 继续走内置快照/显式阻断路径
        logger.debug("读取 NORAD %s 的本地 TLE 缓存失败: %s", norad, e)
        rec = None
    if rec and rec.get("line1") and rec.get("line2"):
        return ((str(rec["line1"]), str(rec["line2"])),
                {"source": str(rec.get("source") or "local_cache"),
                 "status": "cache", "network_used": False}, [])
    # 与 sat_links._archive_tle 同一既有外部快照缝；只读，不联网。
    try:
        from . import sat_tracker
        for name, l1, l2 in sat_tracker._BUILTIN_TLES:
            if int(l1[2:7]) == int(norad):
                return ((l1, l2), {"source": sat_tracker.BUILTIN_TLE_ORIGIN_KIND,
                                   "status": "external_snapshot",
                                   "network_used": False}, [])
    except Exception as e:
        # 内置快照导入失败：继续走到「没有可用本地 TLE」的显式阻断
        logger.debug("导入内置 TLE 快照失败，跳过该来源: %s", e)
    return None, {"source": "none", "status": "unavailable", "network_used": False}, [
        _blocker("tle_unavailable",
                 f"NORAD {norad} 没有可用本地 TLE；请先刷新/导入真实 TLE，计划不会联网猜取")]


def _select_downlink(found: Dict[str, Any], link_mode: Optional[str]):
    choices = list(found.get("downlinks") or [])
    if not choices:
        return None, [], [_blocker("downlink_unavailable", "档案没有公开下行链路")]
    if link_mode:
        wanted = str(link_mode).strip().lower()
        matched = [d for d in choices
                   if wanted in sat_links.link_mode_aliases(d)]
        if not matched:
            return None, choices, [_blocker(
                "unknown_link_mode",
                f"链路模式 {link_mode!r} 不在档案中；可选："
                + ", ".join(str(d.get("mode")) for d in choices))]
        return matched[0], choices, []
    if len(choices) > 1:
        return None, choices, [_blocker(
            "ambiguous_downlink",
            "该卫星有多个公开下行，必须显式 link_mode 选择："
            + ", ".join(str(d.get("mode")) for d in choices))]
    return choices[0], choices, []


def _receiver_decoder(downlink: Optional[Dict[str, Any]],
                      pass_info: Dict[str, Any]):
    if not downlink:
        return {"demod_mode": None, "sample_rate_hz": None,
                "bandwidth_hz": None, "note": "未选定链路"}, None, []
    mode = str(downlink.get("mode") or "").lower()
    profile = str(downlink.get("profile") or "").lower()
    freq = float(downlink.get("freq_hz") or 0.0)
    baud = downlink.get("baud")
    duration = pass_info.get("duration_s") or 300.0
    if mode == "apt":
        return ({"demod_mode": "WFM", "sample_rate_hz": 240000,
                 "bandwidth_hz": 34000,
                 "note": "APT 模拟图像；IQ 录制后由 sdr_decode_noaa_apt 解码"},
                {"tool": "sdr_decode_noaa_apt",
                 "params": {"input_path": "{{recording.path}}",
                            "freq_mhz": freq / 1e6,
                            "duration_s": max(60, int(math.ceil(duration)))}},
                [])
    if mode == "lrpt":
        sr = int(baud * 4) if isinstance(baud, (int, float)) and baud > 0 else 288000
        return ({"demod_mode": "IQ", "sample_rate_hz": sr,
                 "bandwidth_hz": None,
                 "note": "LRPT QPSK；按 4 sps 录 complex64 IQ，离线一路出图"},
                {"tool": "meteor_lrpt_decode_iq",
                 "params": {"iq_path": "{{recording.path}}",
                            "sample_rate": sr, "sps": 4,
                            "out_png": "{{output_dir}}/meteor_lrpt.png"}},
                [])
    if mode in ("nfm", "fm"):
        return ({"demod_mode": "NFM" if mode == "nfm" else "FM",
                 "sample_rate_hz": None, "bandwidth_hz": None,
                 "note": "模拟语音；没有图像解码器，保留真实录音即可"},
                None, [])
    if mode in ("bpsk", "packet"):
        return ({"demod_mode": "IQ", "sample_rate_hz": None,
                 "bandwidth_hz": None,
                 "note": "数字链路；符号率/采样率按实际接收机与 profile 设置，不猜"},
                {"tool": "sdr_analyze_recording",
                 "params": {"input_path": "{{recording.path}}"}}, [])
    if mode.startswith("qo100") or profile.startswith("qo_100_") or (
            downlink.get("local_oscillator_hz") and mode in ("usb", "raw")):
        return ({"demod_mode": "IQ", "sample_rate_hz": None,
                 "bandwidth_hz": downlink.get("bandwidth_hz"),
                 "note": "转发器中心频率不是唯一载波；必须先确定实际载波参数"},
                None, [_blocker(
                    "carrier_parameters_required",
                    "QO-100 没有统一帧布局/符号率/FEC/MODCOD；请先确定实际载波，"
                    "不能把转发器中心频率当唯一载波")])
    if mode == "usb":
        # 线性转发器（SSB/CW）：只保留真实音频，不猜载波中心、不假装能自动解码。
        return ({"demod_mode": "USB", "sample_rate_hz": 48000,
                 "bandwidth_hz": int(downlink.get("bandwidth_hz") or 2700),
                 "note": "线性转发器 SSB：载波中心随实际业务/多普勒漂移，需人工跟调；"
                         "保留真实音频，不做假解码"},
                None, [])
    if mode == "cw":
        return ({"demod_mode": "USB", "sample_rate_hz": 48000,
                 "bandwidth_hz": 500,
                 "note": "CW 信标/遥测：需人工对准载波；保留真实音频，不解码内容"},
                None, [])
    if mode == "raw":
        return ({"demod_mode": "IQ", "sample_rate_hz": None,
                 "bandwidth_hz": downlink.get("bandwidth_hz"),
                 "note": "原始/宽带链路（DATV 等）：当前没有对应解码器，"
                         "按实际前端录 IQ 后再分析，不编造符号率/FEC"},
                {"tool": "sdr_analyze_recording",
                 "params": {"input_path": "{{recording.path}}"}}, [])
    if mode == "sstv":
        # 解调结果完全取决于链路声明：ISS/多数业余 SSTV 是 NFM，线性转发器
        # 才用 USB/LSB。缺声明时必须阻断，不能按某个默认值猜。
        demod = str(downlink.get("demod") or "").strip().lower()
        if demod not in ("fm", "usb", "lsb"):
            return ({"demod_mode": None, "sample_rate_hz": None,
                     "bandwidth_hz": downlink.get("bandwidth_hz"),
                     "note": "SSTV 链路未声明 demod；FM/USB/LSB 解调结果不同，不能猜"},
                    None, [_blocker(
                        "sstv_demod_required",
                        "SSTV 必须由链路显式声明 demod=fm/usb/lsb；"
                        "缺少声明时不下发接收参数")])
        demod_mode = {"fm": "NFM", "usb": "USB", "lsb": "LSB"}[demod]
        params = {"input_path": "{{recording.path}}", "mode": "auto",
                  "demod": demod}
        blockers: List[Dict[str, str]] = []
        if demod in ("usb", "lsb"):
            try:
                offset = float(downlink.get("carrier_offset_hz"))
            except (TypeError, ValueError):
                offset = float("nan")
            if not math.isfinite(offset):
                blockers.append(_blocker(
                    "sstv_offset_required",
                    "SSB SSTV 必须提供实际载波偏移 carrier_offset_hz；"
                    "按 0 Hz 解调等于猜"))
            else:
                params["offset_hz"] = offset
        return ({"demod_mode": demod_mode, "sample_rate_hz": 48000,
                 "bandwidth_hz": 3000,
                 "note": f"SSTV 音频（链路声明 {demod.upper()}）"},
                {"tool": "sdr_decode_sstv", "params": params}, blockers)
    return ({"demod_mode": None, "sample_rate_hz": None,
             "bandwidth_hz": downlink.get("bandwidth_hz"),
             "note": f"未登记接收预设 {mode!r}；保留 IQ，先分析再选解码器"},
            {"tool": "sdr_analyze_recording",
             "params": {"input_path": "{{recording.path}}"}}, [])


def _pass(tle_lines: Optional[Tuple[str, str]], fix: Any, trusted: bool,
          start_unix: Optional[float], hours: float, min_alt: float,
          needs_tle: Any):
    if not trusted:
        return {"status": "unavailable", "reason": "station_untrusted"}, []
    if start_unix is None:
        return {"status": "unavailable", "reason": "time_basis_unavailable"}, []
    if needs_tle is False:
        return {"status": "not_required", "reason": "GEO/固定指向，不需要 TLE 过境窗"}, []
    if not tle_lines:
        return {"status": "unavailable", "reason": "tle_unavailable"}, []
    try:
        gs = GroundStation(lat_deg=float(fix.lat), lon_deg=float(fix.lon),
                           alt_m=float(fix.alt_m or 0.0))
        passes = predict_passes(tle_lines, gs, start_unix=start_unix,
                                hours=hours, min_alt=min_alt)
    except Exception as exc:  # noqa: BLE001 - 计划必须显式失败
        # 失败原因已写进 reason（调用方可见），日志补原始异常
        logger.debug("过境预测失败，计划标记不可用: %s", exc)
        return {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"}, []
    if not passes:
        return {"status": "none_in_window", "reason": "窗口内没有达到门限的过境"}, []
    p = passes[0]
    return {
        "status": "ok",
        "rise_unix": float(p.rise_time.utc_datetime().timestamp()),
        "set_unix": float(p.set_time.utc_datetime().timestamp()),
        "peak_unix": float(p.max_alt_time.utc_datetime().timestamp()),
        "rise_utc": p.rise_time.utc_datetime().isoformat(),
        "set_utc": p.set_time.utc_datetime().isoformat(),
        "peak_utc": p.max_alt_time.utc_datetime().isoformat(),
        "max_alt_deg": float(p.max_alt),
        "duration_s": float(p.duration),
        "count_in_window": len(passes),
    }, []


def _steps(satellite: str, fix: Any, downlink: Optional[Dict[str, Any]],
           pass_info: Dict[str, Any], start_unix: Optional[float],
           follow_gimbal: bool, record: bool,
           decoder: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    steps: List[Dict[str, Any]] = [
        {"tool": "sky_capability_state", "params": {}},
    ]
    if pass_info.get("status") == "ok" and start_unix is not None \
            and float(pass_info["rise_unix"]) > start_unix:
        steps.append({"tool": "wait_for_pass",
                      "params": {"until_unix": pass_info["rise_unix"]}})
    steps.append({"tool": "satellite_now_pointing",
                  "params": {"satellite": satellite,
                             "observer_lat": fix.lat,
                             "observer_lon": fix.lon,
                             "observer_alt": fix.alt_m or 0.0}})
    if downlink:
        steps.append({"tool": "sky_track_satellite",
                      "params": {"satellite_name": satellite,
                                 "downlink_hz": downlink["freq_hz"]}})
        if follow_gimbal:
            steps.append({"tool": "sky_gimbal_follow",
                          "params": {"satellite_name": satellite, "on": True}})
        if record:
            steps.append({"tool": "sdr_record_start", "params": {}})
            steps.append({"tool": "sdr_record_stop", "params": {},
                          "when": "pass_end" if pass_info.get("status") == "ok"
                          else "manual"})
        if decoder:
            steps.append({"tool": decoder["tool"], "params": dict(decoder["params"])})
    return steps


def build_reception_plan(satellite_name: str, *, observer_lat: Optional[float] = None,
                         observer_lon: Optional[float] = None,
                         observer_alt_m: Optional[float] = None,
                         start_unix: Optional[float] = None,
                         hours_ahead: float = 24.0,
                         min_elevation_deg: float = 5.0,
                         link_mode: Optional[str] = None,
                         tle_line1: Optional[str] = None,
                         tle_line2: Optional[str] = None,
                         record: bool = True,
                         follow_gimbal: bool = False) -> Dict[str, Any]:
    """生成只读接收计划；``ok=False`` 时 blockers 说明为什么不能执行。"""
    args = {"observer_lat": observer_lat, "observer_lon": observer_lon,
            "observer_alt_m": observer_alt_m}
    blockers: List[Dict[str, str]] = []
    warnings: List[str] = []
    try:
        hours = min(PASS_WINDOW_MAX_HOURS, max(PASS_WINDOW_MIN_HOURS, float(hours_ahead)))
    except (TypeError, ValueError):
        hours = PASS_WINDOW_MIN_HOURS
        blockers.append(_blocker("bad_param", "hours_ahead 必须是数值"))
    try:
        min_alt = float(min_elevation_deg)
        if not math.isfinite(min_alt) or not -90.0 <= min_alt <= 90.0:
            raise ValueError
    except (TypeError, ValueError):
        min_alt = 5.0
        blockers.append(_blocker("bad_param", "min_elevation_deg 必须在 -90..90"))

    try:
        found = sat_links.find_tuning_options(satellite_name)
    except Exception as exc:  # noqa: BLE001
        # 档案查询失败已转成 archive_unavailable blocker
        logger.debug("逐星接收档案查询失败: %s", exc)
        found = None
        blockers.append(_blocker("archive_unavailable", f"{type(exc).__name__}: {exc}"))
    if not found:
        blockers.append(_blocker("satellite_unknown",
                                 f"没有 {satellite_name!r} 的逐星接收档案；不猜频点"))
        found = {"entry": {}, "downlinks": []}
    entry = found.get("entry") or {}
    norad = entry.get("norad_cat_id")
    labels = [str(x) for x in (entry.get("_link_name"), entry.get("norad_name"),
                               *(entry.get("tle_aliases") or [])) if x]
    downlink, choices, downlink_blockers = _select_downlink(found, link_mode)
    blockers.extend(downlink_blockers)

    fix, ev = _station(args)
    trusted = bool(ev.get("trusted"))
    if not trusted:
        blockers.append(_blocker(
            "station_untrusted",
            "站址不可信，拒绝计算过境/指向：" + "；".join(ev.get("reasons") or [])))
    if ev.get("station_warning"):
        warnings.append(str(ev["station_warning"]))

    start, time_source, time_blockers = _start_unix(start_unix)
    blockers.extend(time_blockers)
    archive = None
    try:
        archive = sat_links.load_sat_archive(satellite_name)
    except Exception as e:
        # 档案读不到时 needs_tle 保持 unknown（保守按需要 TLE 处理）
        logger.debug("读取星历档案失败，needs_tle 按 unknown: %s", e)
    needs_tle = (archive or {}).get("orbit", {}).get("needs_tle", "unknown")
    if needs_tle is False:
        tle_lines = None
        tle_info = {"source": "not_required", "status": "not_required",
                    "network_used": False}
        tle_blockers = []
    else:
        tle_lines, tle_info, tle_blockers = _tle(
            norad, labels, tle_line1, tle_line2, needs_tle)
    blockers.extend(tle_blockers)
    pass_info, pass_warnings = _pass(tle_lines, fix, trusted, start, hours, min_alt, needs_tle)
    warnings.extend(pass_warnings)
    if pass_info.get("status") == "none_in_window":
        warnings.append(str(pass_info.get("reason") or "窗口内无过境"))

    receiver, decoder, decoder_blockers = _receiver_decoder(downlink, pass_info)
    blockers.extend(decoder_blockers)
    plan = {
        "ok": not blockers,
        "satellite": {
            "name": str(entry.get("norad_name") or entry.get("display_name") or satellite_name),
            "display_name": entry.get("display_name"),
            "archive_key": entry.get("_link_name"),
            "norad_cat_id": norad,
        },
        "station": {
            "trusted": trusted,
            "lat": fix.lat,
            "lon": fix.lon,
            "alt_m": fix.alt_m,
            "source": fix.source,
            "warning": ev.get("station_warning") or "",
        },
        "time_basis": {"start_unix": start, "source": time_source,
                       "utc": (datetime.fromtimestamp(start, tz=timezone.utc).isoformat()
                               if start is not None else None)},
        "downlink": downlink,
        "downlink_choices": choices,
        "orbit": {"needs_tle": needs_tle, "tle": tle_info},
        "pass": pass_info,
        "receiver": receiver,
        "decoder": decoder,
        "steps": _steps(str(entry.get("norad_name") or satellite_name), fix,
                        downlink, pass_info, start, bool(follow_gimbal),
                        bool(record), decoder),
        "blockers": blockers,
        "warnings": warnings,
        "safety": {
            "transmit_authorized": False,
            "hardware_actions_require_confirmation": True,
            "planner_network_used": False,
            "note": "计划只读；执行既有工具时仍走各自动作确认门，绝不授予发射授权。",
        },
    }
    return plan
