# SPDX-License-Identifier: MIT
"""Plannable satellite pass capture session.

The pure planning/state functions do not touch hardware or the network.  The
executor uses only an already-connected SDR backend and the existing orbit,
recorder and decoder modules.  Missing hardware, unavailable TLE and missing
decode stages are explicit failures/degradations, never simulated successes.

AOS/LOS use Unix UTC seconds and the capture interval is closed at both ends.
QO-100 is geostationary and intentionally has no LEO pass session.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)

from . import orbit
from .doppler_link import C_LIGHT_MPS
from .recorder import AudioRecorder, IQRecorder
from .sat_links import find_tuning_options

PLANNED = "planned"
PREPARING = "preparing"
TRACKING = "tracking"
RECORDING = "recording"
DECODING = "decoding"
COMPLETE = "complete"
FAILED = "failed"
CANCELLED = "cancelled"

CAPTURE_MODES = ("apt", "sstv", "nfm", "raw", "lrpt")


class CaptureError(RuntimeError):
    """A capture could not proceed; ``code`` is stable for callers/tests."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _finite(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} 必须是有限数值")
    return result


def capture_window(aos_unix: float, los_unix: float, prepare_s: float = 30.0,
                   post_s: float = 5.0) -> Dict[str, float]:
    """Validate a pass and return its closed recording window.

    Preparation begins before AOS; LOS stops recording immediately.  ``post_s``
    is reserved for local decode/finalisation and does not extend the IQ window.
    """
    aos = _finite(aos_unix, "aos_unix")
    los = _finite(los_unix, "los_unix")
    pre = _finite(prepare_s, "prepare_s")
    post = _finite(post_s, "post_s")
    if los <= aos:
        raise ValueError("LOS 必须晚于 AOS")
    if pre < 0 or post < 0:
        raise ValueError("准备/收尾时间不能为负")
    return {"aos_unix": aos, "los_unix": los, "prepare_at_unix": aos - pre,
            "finalize_by_unix": los + post, "duration_s": los - aos}


def doppler_tuning(nominal_hz: float, range_rate_km_s: float) -> Dict[str, float]:
    """RX tuning: receding (positive range rate) lowers frequency."""
    freq = _finite(nominal_hz, "nominal_hz")
    rate = _finite(range_rate_km_s, "range_rate_km_s")
    if freq <= 0:
        raise ValueError("标称下行频率必须为正")
    shift = -freq * rate * 1000.0 / C_LIGHT_MPS
    return {"nominal_hz": freq, "range_rate_km_s": rate,
            "doppler_hz": shift, "tuning_hz": freq + shift}


def state_at(state: str, now_unix: float, window: Dict[str, float],
             tracking_lead_s: float = 5.0) -> str:
    """Pure clock-driven transition; AOS/LOS themselves remain RECORDING.

    DECODING is entered just *after* LOS.  Terminal states never move.  The
    explicit boundary tests pin AOS-inclusive/LOS-inclusive recording.
    """
    if state in (COMPLETE, FAILED, CANCELLED):
        return state
    if state not in (PLANNED, PREPARING, TRACKING, RECORDING, DECODING):
        raise ValueError(f"未知过境状态: {state}")
    now = _finite(now_unix, "now_unix")
    aos = _finite(window["aos_unix"], "aos_unix")
    los = _finite(window["los_unix"], "los_unix")
    prepare = _finite(window["prepare_at_unix"], "prepare_at_unix")
    lead = _finite(tracking_lead_s, "tracking_lead_s")
    if los <= aos or prepare > aos or lead < 0 or los - aos <= lead:
        raise ValueError("过境时间窗或跟踪提前量非法")
    if now > los:
        return DECODING
    if now >= aos:
        return RECORDING
    if now >= aos - lead:
        return TRACKING
    if now >= prepare:
        return PREPARING
    return PLANNED


def artifact_paths(satellite: str, output_dir: str, aos_unix: float,
                   mode: str) -> Dict[str, str]:
    """Deterministic, traversal-safe session paths (no wall-clock dependency)."""
    if mode not in CAPTURE_MODES:
        raise ValueError(f"不支持的捕获模式: {mode}")
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", satellite).strip("._") or "satellite"
    stamp = datetime.fromtimestamp(float(aos_unix), tz=timezone.utc).strftime(
        "%Y%m%dT%H%M%SZ")
    root = os.path.abspath(os.path.expanduser(output_dir))
    stem = os.path.join(root, f"{name}_{stamp}_{mode}")
    return {"root": root, "stem": stem, "iq_data": stem + ".sigmf-data",
            "iq_meta": stem + ".sigmf-meta", "audio": stem + ".wav",
            "image": stem + ".png", "report": stem + ".json"}


def _link_label(index: int, link: Dict[str, Any]) -> str:
    """候选链路的一行摘要：``[1] packet 145.825 MHz``。"""
    mode = str(link.get("mode") or "").strip() or "?"
    freq = link.get("freq_hz")
    if isinstance(freq, (int, float)) and math.isfinite(float(freq)):
        return f"[{index}] {mode} {float(freq) / 1e6:.3f} MHz"
    return f"[{index}] {mode}"


#: 捕获模式允许的目录链路模式。``raw`` 不做解调，任何链路都能录；
#: apt/sstv/lrpt 是「这段信号就是这种业务」的断言，链路模式对不上就是名不符实
#: （例如拿 AO-91 的 fm 话音链路去解 APT）；nfm 允许 fm（都是调频话音）。
_LINK_MODES_FOR_CAPTURE = {
    "apt": {"apt"},
    "sstv": {"sstv"},
    "lrpt": {"lrpt"},
    "nfm": {"nfm", "fm"},
    "raw": None,  # None = 不限
}


def _check_mode_link(mode: str, link: Dict[str, Any]) -> None:
    """捕获模式与该链路声明模式必须相容，否则就是「录 A 解 B」。"""
    allowed = _LINK_MODES_FOR_CAPTURE.get(str(mode).lower())
    if allowed is None:
        return
    link_mode = str(link.get("mode") or "").strip().lower()
    if not link_mode or link_mode in allowed:
        return
    raise CaptureError(
        "mode_link_mismatch",
        f"捕获模式 {mode} 需要链路模式 {'/'.join(sorted(allowed))}，"
        f"但这条下行声明的是 {link_mode}；请换链路或改 mode",
    )


def plan_pass_capture(satellite: str, aos_unix: float, los_unix: float,
                      output_dir: str, mode: str = "apt",
                      sample_rate_hz: float = 2_400_000.0,
                      prepare_s: float = 30.0, post_s: float = 5.0,
                      gain_db: Optional[float] = None,
                      link_index: Optional[int] = None) -> Dict[str, Any]:
    """Build a pure capture plan; explicit AOS/LOS are required (no guessing).

    ``downlink_hz`` is looked up in sat_links.  LEO Doppler correction is
    applied by the executor; QO-100 is rejected because it is geostationary.

    ``link_index`` 对**多下行卫星**是必填：目录里只有一条时默认用它，多条
    （ISS 话音/分组/SSTV、QO-100 窄带/宽带）且没指定时抛 ``multiple_links``
    并列出候选——整段录制都按这条频点走，默默取第一条等于替人赌一次。
    """
    mode = str(mode).lower()
    window = capture_window(aos_unix, los_unix, prepare_s, post_s)
    sample_rate = _finite(sample_rate_hz, "sample_rate_hz")
    if sample_rate <= 0:
        raise ValueError("采样率必须为正")
    if gain_db is not None:
        gain_db = _finite(gain_db, "gain_db")
    found = find_tuning_options(str(satellite))
    if found is None:
        raise CaptureError("unknown_satellite", f"链路目录没有 {satellite} 的下行")
    links = list(found["downlinks"])
    # GEO 是分类性拒绝：无论选哪条下行都没有 LEO 过境会话，先于链路选择说清楚。
    if found["entry"]["_link_name"] == "qo_100":
        raise CaptureError("geostationary_no_pass",
                           "QO-100 是 GEO 常驻转发器，不使用 LEO AOS/LOS 多普勒会话；请用链路书签接收")
    if link_index is None:
        if len(links) != 1:
            listing = " / ".join(
                _link_label(i, item) for i, item in enumerate(links))
            raise CaptureError(
                "multiple_links",
                f"该星有 {len(links)} 条公开下行（{listing}）；"
                "请用 link_index 显式选择要收的那一条")
        link_index = 0
    try:
        link = links[int(link_index)]
    except (IndexError, ValueError, TypeError) as exc:
        raise CaptureError("unknown_link", "所选下行链路不存在") from exc
    _check_mode_link(mode, link)
    artifacts = artifact_paths(str(satellite), output_dir, window["aos_unix"], mode)
    plan = dict(window, satellite=str(satellite), mode=mode,
                sample_rate_hz=sample_rate, gain_db=gain_db,
                downlink_hz=float(link["freq_hz"]), link=link,
                artifacts=artifacts, state=PLANNED,
                doppler_hz=None, tuning_hz=float(link["freq_hz"]),
                decode_status="pending", decode_reason="", errors=[])
    _validate_plan(plan)
    _check_artifact_paths(plan)
    return plan


def _validate_plan(plan: Dict[str, Any]) -> None:
    """Reject malformed hand-built plans before they reach a device."""
    try:
        window = capture_window(plan["aos_unix"], plan["los_unix"],
                                plan["aos_unix"] - plan["prepare_at_unix"],
                                plan["finalize_by_unix"] - plan["los_unix"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CaptureError("invalid_plan", f"过境计划时间窗非法: {exc}") from exc
    for key, val in window.items():
        if float(plan[key]) != val:
            raise CaptureError("invalid_plan", f"计划字段 {key} 与时间窗不一致")
    for key in ("sample_rate_hz", "downlink_hz"):
        if _finite(plan.get(key), key) <= 0:
            raise CaptureError("invalid_plan", f"{key} 必须为正")
    if plan.get("mode") not in CAPTURE_MODES:
        raise CaptureError("invalid_plan", "计划模式不支持")
    for key in ("iq_data", "iq_meta", "audio", "image", "report"):
        path = plan.get("artifacts", {}).get(key)
        if not isinstance(path, str) or not os.path.isabs(path):
            raise CaptureError("invalid_plan", f"产物 {key} 必须为绝对路径")


#: 产物后缀：与 `artifact_paths` 同源，手改 plan 也要落回这个名字。
_ARTIFACT_SUFFIX = {
    "iq_data": ".sigmf-data",
    "iq_meta": ".sigmf-meta",
    "audio": ".wav",
    "image": ".png",
    "report": ".json",
}


def _check_artifact_paths(plan: Dict[str, Any]) -> None:
    """产物文件名必须与「卫星_时刻_模式」自洽，且都在 root 目录里。

    plan 是 JSON，产物路径可以被人改：把两个 plan 的 `iq_data` 指到同一份文件，
    后一个解码会借用前一个的录制并覆盖它的图；把 stem 改成别的星名，产物与
    报告就对不上。这里按 `artifact_paths` 的同一规则重算，不一致就拒绝。
    """
    artifacts = plan.get("artifacts") or {}
    root = artifacts.get("root")
    if not isinstance(root, str) or not os.path.isabs(root):
        raise CaptureError("invalid_plan", "产物 root 必须为绝对路径")
    expected = artifact_paths(
        str(plan.get("satellite") or ""), root,
        float(plan["aos_unix"]), str(plan.get("mode") or ""))
    stem = artifacts.get("stem")
    if not isinstance(stem, str) or os.path.abspath(stem) != expected["stem"]:
        raise CaptureError(
            "artifact_path_mismatch",
            f"产物的 stem 与「卫星_时刻_模式」不一致："
            f"期望 {expected['stem']}，实际 {stem}")
    for key, suffix in _ARTIFACT_SUFFIX.items():
        actual = artifacts.get(key)
        want = expected["stem"] + suffix
        if not isinstance(actual, str) or os.path.abspath(actual) != want:
            raise CaptureError(
                "artifact_path_mismatch",
                f"产物 {key} 必须落在本次会话目录（期望 {want}，实际 {actual}）")


def _doppler_at(plan: Dict[str, Any], when: float, station: Dict[str, float],
                predictor: Optional[Callable]) -> Dict[str, float]:
    if predictor is not None:
        try:
            result = predictor(plan["satellite"], plan["downlink_hz"], when)
            shift = _finite(result["doppler_shift_hz"], "doppler_shift_hz")
        except Exception as exc:  # noqa: BLE001 - predictor boundary
            raise CaptureError("doppler_unavailable",
                               f"多普勒预测失败，拒绝沿用旧频点: {exc}") from exc
        return doppler_tuning(plan["downlink_hz"],
                              -shift * C_LIGHT_MPS / (plan["downlink_hz"] * 1000.0))
    lat = _finite(station["lat"], "latitude")
    lon = _finite(station["lon"], "longitude")
    alt = _finite(station.get("alt_km", 0.0), "altitude_km")
    if not -90.0 <= lat <= 90.0 or not -180.0 <= lon <= 180.0:
        raise CaptureError("invalid_station", "站址纬度/经度超出范围")
    try:
        result = orbit.doppler_correction(
            plan["satellite"], plan["downlink_hz"], lat, lon, alt, when=when)
    except Exception as exc:  # optional SGP4 dependency / TLE / propagation
        raise CaptureError("doppler_unavailable", f"多普勒不可用，拒绝沿用旧频点: {exc}") from exc
    if "error" in result:
        raise CaptureError("doppler_unavailable", str(result["error"]))
    shift = _finite(result["doppler_shift_hz"], "doppler_shift_hz")
    return doppler_tuning(plan["downlink_hz"],
                          -shift * C_LIGHT_MPS / (plan["downlink_hz"] * 1000.0))


def _write_report(plan: Dict[str, Any], result: Dict[str, Any]) -> None:
    path = plan["artifacts"]["report"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2, default=str)


def decode_capture(plan: Dict[str, Any], audio_path: Optional[str] = None
                   ) -> Dict[str, Any]:
    """Decode an existing capture; unavailable stages are explicit skips.

    APT currently needs the missing ``noaa_apt_demod`` stage to turn IQ into
    audio.  Supplying real audio uses the existing APT decoder; supplying none
    does not manufacture a cloud image.  SSTV reads a real WAV file.

    解码结果一律带上 ``audio_source``：
    - ``plan``：用的就是这份 plan 自己录的音频（最可信）；
    - ``external``：外部指定了另一份音频（显式调用，但不属于本次录制）；
    - ``none``：没给音频（跳过/降级）。
    外部音频并不禁止（离线复算要用），但必须写出来，别让结果看起来像
    「本次录制解出来的」。文件不存在时给 ``audio_missing`` 明确失败，
    不抛异常、也不落到「没有同步」这种误导性原因上。
    """
    mode = plan["mode"]
    image = plan["artifacts"]["image"]
    own_audio = plan["artifacts"].get("audio")
    audio_source = "none"
    if audio_path:
        if not os.path.isfile(audio_path):
            return {"decode_status": "failed",
                    "decode_reason": f"audio_missing: {audio_path}",
                    "image": None, "audio_source": "external"}
        same = isinstance(own_audio, str) and \
            os.path.abspath(own_audio) == os.path.abspath(audio_path)
        audio_source = "plan" if same else "external"
    if mode == "sstv":
        from .sstv_decoder import decode_sstv
        if not audio_path:
            return {"decode_status": "skipped", "decode_reason": "audio_required",
                    "audio_source": audio_source}
        decoded = decode_sstv(audio_path, image)
        ok = bool(decoded.get("success"))
        return {"decode_status": "complete" if ok else "failed",
                "decode_reason": "" if ok else str(decoded.get("error", "sstv_decode_failed")),
                "decode": decoded, "image": image if ok else None,
                "audio_source": audio_source}
    if mode == "apt":
        from .noaa_apt_lite import decode_apt, save_apt_png
        if not audio_path:
            return {"decode_status": "skipped",
                    "decode_reason": "noaa_apt_demod_unavailable: 需要真实 APT 音频；IQ→FM 音频阶段尚未实现",
                    "image": None, "audio_source": audio_source}
        from scipy.io import wavfile
        rate, audio = wavfile.read(audio_path)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if audio.dtype.kind in "iu":
            audio = audio.astype(float) / max(abs(np.iinfo(audio.dtype).min),
                                               np.iinfo(audio.dtype).max)
        decoded = decode_apt(audio, rate)
        ok = bool(decoded.get("apt_present"))
        paths = save_apt_png(decoded, os.path.splitext(image)[0]) if ok else {}
        return {"decode_status": "complete" if ok else "failed",
                "decode_reason": "" if ok else str(decoded.get("reason", "no_apt_sync")),
                "decode": {k: v for k, v in decoded.items()
                           if k not in ("image_a", "image_b")},
                "image": paths.get("combo") if ok else None, "images": paths,
                "audio_source": audio_source}
    return {"decode_status": "skipped",
            "decode_reason": f"mode_{mode}_decoder_not_in_capture_slice",
            "image": None, "audio_source": audio_source}


def _verify_plan_link(plan: Dict[str, Any]) -> None:
    """手工 plan（``action=run`` 直接吃 JSON）也必须指到目录里真实存在的下行。

    plan 带着卫星名与 ``downlink_hz``，执行器据此调谐并跑多普勒。plan 是
    JSON，人手/模型都能改：频点若不在该星目录里（或改成了别的星的下行），
    录下来的东西与报告里的名字对不上。这里按目录重查，宁可拒绝执行，
    也不录一段「名字是 A、频点是 B」的数据。

    容差 1 kHz：目录里是精确值，允许手工按 MHz 四位小数回填。
    """
    name = str(plan.get("satellite") or "")
    found = find_tuning_options(name)
    if found is None:
        raise CaptureError("unknown_satellite", f"链路目录没有 {name} 的下行")
    if found["entry"]["_link_name"] == "qo_100":
        raise CaptureError("geostationary_no_pass",
                           "QO-100 是 GEO 常驻转发器，不使用 LEO AOS/LOS 多普勒会话；请用链路书签接收")
    links = list(found["downlinks"])
    hz = float(plan.get("downlink_hz") or 0.0)
    # 同一频点可能有多条链路（ISS 的 145.800 既是 nfm 也是 sstv）：频点对上
    # 只是第一步，还要有一条与捕获模式相容——按模式挑，不按目录顺序挑。
    matching = []
    for item in links:
        freq = item.get("freq_hz")
        if isinstance(freq, (int, float)) and math.isfinite(float(freq)) \
                and abs(float(freq) - hz) <= 1_000.0:
            matching.append(item)
    if matching:
        last: Optional[CaptureError] = None
        for item in matching:
            try:
                _check_mode_link(str(plan.get("mode") or ""), item)
                return
            except CaptureError as exc:
                last = exc
        raise last or CaptureError("mode_link_mismatch", "捕获模式与链路模式不相容")
    listing = " / ".join(_link_label(i, item) for i, item in enumerate(links))
    raise CaptureError(
        "link_not_in_catalog",
        f"计划频点 {hz / 1e6:.3f} MHz 不在 {name} 的目录下行里（{listing}）；"
        "手工 plan 必须用目录里的频点")


def run_pass_capture(plan: Dict[str, Any], manager: Any,
                     station: Optional[Dict[str, float]] = None,
                     now: Optional[Callable[[], float]] = None,
                     sleep: Optional[Callable[[float], None]] = None,
                     predictor: Optional[Callable] = None,
                     stop_event: Any = None,
                     on_state: Optional[Callable[[str, Dict[str, Any]], None]] = None
                     ) -> Dict[str, Any]:
    """Execute one pass against a real connected backend.

    Dependencies are injectable only to make time/device boundaries testable;
    tests never substitute synthetic samples for a hardware success result.
    The executor never auto-connects hardware and never emits fake IQ.
    """
    _validate_plan(plan)
    # 身份（卫星/频点/模式）先判，产物路径最后判：手改 plan 时更可能导致
    # 「卫星名不对」而不是「路径不对」，别让后者把前者的原因盖掉。
    _verify_plan_link(plan)
    _check_artifact_paths(plan)
    now = now or time.time
    sleep = sleep or time.sleep
    station = None if station is None else dict(station)
    result: Dict[str, Any] = {
        "success": False, "state": plan["state"], "satellite": plan["satellite"],
        "aos_unix": plan["aos_unix"], "los_unix": plan["los_unix"],
        "doppler_hz": None, "tuning_hz": plan["downlink_hz"],
        "samples": 0, "recording_path": None, "audio_path": None,
        "image": None, "decode_status": "pending", "decode_reason": "",
        "errors": [],
        # 复盘只读 report 就能重建「这次到底收了什么」：链路模式、计划频点、
        # 采样率/增益、plan 的产物 stem，以及解码用的是哪份音频。
        "schema": "mbdsdr.pass-capture/1",
        "link_mode": (plan.get("link") or {}).get("mode"),
        "link_freq_hz": plan["downlink_hz"],
        "sample_rate_hz": plan.get("sample_rate_hz"),
        "gain_db": plan.get("gain_db"),
        "plan_stem": (plan.get("artifacts") or {}).get("stem"),
        "audio_source": "none",
    }

    def fail(code: str, message: str) -> Dict[str, Any]:
        result.update(success=False, state=FAILED, decode_status="skipped",
                      decode_reason="capture_incomplete")
        result["errors"].append({"code": code, "message": message})
        on_state and on_state(FAILED, result)
        return result

    backend = getattr(manager, "active_backend", None)
    if backend is None or not getattr(getattr(backend, "status", None), "connected", False):
        result.update(state=FAILED, errors=[{
            "code": "hardware_unavailable",
            "message": "没有已连接的 SDR 后端；拒绝模拟 IQ 或报告录制成功"}])
        return result
    started_at = now()
    if started_at > plan["los_unix"]:
        return fail("pass_missed", "当前时刻已过 LOS，不能追录此过境")
    if predictor is None and station is None:
        return fail("station_required",
                    "真实多普勒执行必须显式提供站址；不默认 (0,0) 或任何城市")
    if started_at < plan["prepare_at_unix"]:
        if stop_event is not None and stop_event.is_set():
            result.update(state=CANCELLED)
            return result

        def _wait() -> bool:
            while now() < plan["prepare_at_unix"]:
                if stop_event is not None and stop_event.is_set():
                    result.update(state=CANCELLED)
                    return False
                sleep(min(0.25, max(0.0, plan["prepare_at_unix"] - now())))
                if now() > plan["los_unix"]:
                    return fail("pass_missed", "等待 AOS 时已过 LOS")
            return True

        if not _wait():
            return result

    old = {"frequency_hz": backend.get_frequency(),
           "sample_rate_hz": backend.get_sample_rate()}
    recorder: Optional[IQRecorder] = None
    audio_recorder: Optional[AudioRecorder] = None
    previous_sample = None
    last_retune = -math.inf
    try:
        if not backend.set_sample_rate(plan["sample_rate_hz"]):
            return fail("sample_rate_rejected", str(getattr(backend.status, "error", ""))
                        or "后端拒绝请求采样率")
        if plan["gain_db"] is not None and not backend.set_gain(plan["gain_db"]):
            return fail("gain_rejected", "后端拒绝请求增益")
        actual_rate = backend.get_sample_rate()
        if not actual_rate or actual_rate <= 0:
            return fail("sample_rate_unknown", "无法确认实际采样率")
        result["sample_rate_hz"] = actual_rate
        if not os.path.isdir(plan["artifacts"]["root"]):
            os.makedirs(plan["artifacts"]["root"], exist_ok=True)
        recorder = IQRecorder(plan["artifacts"]["iq_data"], actual_rate,
                              plan["downlink_hz"], plan["gain_db"] or 0.0,
                              description=f"{plan['satellite']} pass capture")
        if not recorder.open():
            return fail("recorder_open_failed", recorder.last_error)
        result["recording_path"] = recorder.data_path

        def track(when: float) -> bool:
            nonlocal last_retune, previous_sample
            reading = _doppler_at(plan, when, station, predictor)
            if when - last_retune >= 1.0 or last_retune == -math.inf:
                if not backend.set_frequency(reading["tuning_hz"]):
                    return fail("tune_failed", "后端拒绝多普勒调谐；停止而非沿用旧频点")
                result.update(doppler_hz=reading["doppler_hz"],
                              tuning_hz=reading["tuning_hz"])
                recorder.center_freq_hz = reading["tuning_hz"]
                last_retune = when
            return True

        while True:
            when = now()
            if stop_event is not None and stop_event.is_set():
                result.update(success=False, state=CANCELLED)
                break
            if when > plan["los_unix"]:
                break
            state = state_at(plan["state"], when, plan, tracking_lead_s=5.0)
            plan["state"] = state
            result["state"] = state
            on_state and on_state(state, result)
            if not track(when):
                break
            if state == RECORDING:
                if plan["mode"] == "sstv":
                    if audio_recorder is None:
                        audio_recorder = AudioRecorder(plan["artifacts"]["audio"], 48000)
                        if not audio_recorder.open():
                            return fail("audio_recorder_open_failed", audio_recorder.last_error)
                        result["audio_path"] = audio_recorder.path
                    if not backend.set_demod("NFM"):
                        return fail("demod_failed", "SSTV 音频需要 NFM 解调")
                block = backend.read_samples(max(1, int(actual_rate * 0.1)))
                if block is None or np.asarray(block).size == 0:
                    return fail("no_samples", "后端未返回 IQ 样本；停止并保留已录真实数据")
                if np.asarray(block).size and recorder.write(block) == 0:
                    return fail("recorder_write_failed", recorder.last_error)
                result["samples"] = recorder.n_samples
                if audio_recorder is not None:
                    from scipy.signal import resample_poly
                    from .dsp import QuadratureDemod
                    if previous_sample is None:
                        previous_sample = QuadratureDemod(actual_rate, 5000.0)
                    audio = previous_sample.process(block)
                    from math import gcd
                    divisor = gcd(int(actual_rate), 48000)
                    audio = resample_poly(audio, 48000 // divisor,
                                          int(actual_rate) // divisor)
                    if audio_recorder.write(audio) == 0:
                        return fail("audio_write_failed", audio_recorder.last_error)
            elif state != TRACKING:
                sleep(min(0.25, max(0.0, plan["prepare_at_unix"] - when)))
            else:
                sleep(0.05)
    except KeyboardInterrupt:
        result.update(success=False, state=CANCELLED)
    except CaptureError as exc:
        return fail(exc.code, str(exc))
    except Exception as exc:  # device/runtime failure: close real files below
        # 失败已进 result["errors"]（面板可见），日志补同一份
        logger.debug("pass_capture 采集中异常: %s", exc)
        result["errors"].append({"code": "capture_exception",
                                 "message": f"{type(exc).__name__}: {exc}"})
        result["success"] = False
    finally:
        if recorder is not None:
            try:
                meta = recorder.close()
            except Exception as exc:  # noqa: BLE001
                # 录制器收尾失败不丢弃已录内容，但必须留痕（句柄没关会被算泄漏）
                logger.debug("pass_capture 录制器 close 失败: %s", exc)
                result["errors"].append({"code": "recorder_close_failed", "message": str(exc)})
                meta = None
            result["iq_meta"] = meta
            result["recording_duration_s"] = recorder.duration_s
            if recorder.state == "failed":
                result["errors"].append({"code": "recorder_failed",
                                         "message": recorder.last_error})
        if audio_recorder is not None:
            audio_recorder.close()
            if audio_recorder.state == "failed":
                result["errors"].append({"code": "audio_recorder_failed",
                                         "message": audio_recorder.last_error})
        # Restore tuning without allowing restoration failure to erase a capture.
        try:
            backend.set_sample_rate(old["sample_rate_hz"])
            backend.set_frequency(old["frequency_hz"])
        except Exception as exc:  # noqa: BLE001
            # 恢复调谐失败不许抹掉本次采集，但「下次打开报占用」的根因要留痕
            logger.debug("pass_capture 恢复调谐失败: %s", exc)
            result["errors"].append({"code": "restore_failed", "message": str(exc)})

    if result["state"] == CANCELLED:
        result.update(success=False, decode_status="skipped", decode_reason="cancelled")
    elif result["errors"]:
        result.update(success=False, state=FAILED,
                      decode_status="skipped", decode_reason="capture_incomplete")
    else:
        result["state"] = DECODING
        plan["state"] = DECODING
        on_state and on_state(DECODING, result)
        decoded = decode_capture(plan, result.get("audio_path"))
        result.update(decoded)
        result["state"] = COMPLETE if result["samples"] > 0 else FAILED
        plan["state"] = result["state"]
        # Capture success and decode success are distinct: a real IQ capture is
        # still successful when a downstream decoder is unavailable.
        result["success"] = result["samples"] > 0
        if decoded["decode_status"] != "complete":
            result["degraded"] = True
            result["errors"].append({"code": decoded["decode_status"],
                                     "message": decoded["decode_reason"]})
    on_state and on_state(result["state"], result)
    try:
        _write_report(plan, result)
    except OSError as exc:
        result["errors"].append({"code": "report_write_failed", "message": str(exc)})
        result["success"] = False
    return result
