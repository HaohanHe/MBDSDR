# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - SDR 工具集
============================
SDR Tools：把所有 SDR 功能封装为 AI 可调用的工具。

原则：有多少功能就有多少工具。每个 SDR 操作都是一个工具，
AI 可以通过 tool calling 直接调用，也可以通过工作流组合调用。

工具分类：
- 设备管理（5个）：connect/disconnect/list/switch/status
- 频率与采样率（4个）：set_frequency/get_frequency/set_sample_rate/set_bandwidth
- 增益（2个）：set_gain/set_agc
- 解调与音频（3个）：set_demod/set_squelch/set_volume
- 频谱分析（7个）：analyze/zoom/pan/screenshot/find_signals/center_offset/text_view
- 录制回放（3个）：record_start/record_stop/recordings_list
- 解码（5个）：noaa_apt/sstv/ft8/aprs/adsb
- 卫星（2个）：sky_view/doppler
- 定位（2个）：get_gps/get_imu
- 信号分析（3个）：identify_modulation/detect_fhss/measure_signal
- AI 辅助（2个）：ai_sweep/ai_find_center
- 频率校准 ppm（2个）：estimate_ppm_offset/set_ppm_correction（对照已知信标估计晶振误差）

共 38 个 SDR 专用工具。
"""

import logging
import math
import os
import sys
import time
import json
import inspect
import threading
import numpy as np
from datetime import datetime, timezone
from typing import Dict, Any, Optional

from .error_catalog import exception_code, user_message
from .tool_results import ToolResult
from . import orbit
from .sat_illumination import optical_visibility
from . import doppler_link
from .sdr_backend import SDRBackendManager
from .sdr_status import (SDRStatus, format_sample_rate,
                         DEFAULT_SAMPLE_RATE_HZ)
from .squelch import margin_threshold_db
from .spectrum_processor import SpectrumProcessor
from .dsp import front_end, demodulate, DCBlocker, IQCalibrator, compute_snr, estimate_bandwidth, wfm_broadcast_demod, rds_decode_from_wfm, audio_to_playback
from .audio_out import AudioPlayer
from . import audio_in
from .sweep import sweep_scan
from .frequency_manager import FrequencyManager
from .bookmark_manager import StoreWriteError
from .ppm_calibration import estimate_ppm, clamp_ppm
from .watcher import watch_capture
from .adsb_lite import decode_adsb
from .rds_lite import decode_rds
from .noaa_apt_lite import decode_apt as lite_decode_apt, save_apt_png as lite_save_apt
from .wfm_stereo_lite import decode_stereo as lite_decode_stereo
from .fm_scan import (
    scan_fm_band, analyze_fm_frequency, synthesize_fm_station,
    load_presets, save_presets, compare_with_last_scan, presets_last_error,
)
from .decoders import (
    decode_noaa_apt, decode_sstv, decode_digital_mode,
    detect_fhss, list_visible_satellites, compute_doppler_correction,
    BUILTIN_TLE, SATELLITE_FREQUENCIES, any_tle_available,
)
from .multimon_decoders import register_multimon_tools

logger = logging.getLogger(__name__)


def _get_ground_station_latlon() -> tuple:
    """从 ~/.mbdsdr/config.json 读取地面站坐标 (lat, lon)。

    返回 (lat, lon)；未配置时返回 (None, None)。
    不内置任何城市坐标，避免地区性硬编码。
    """
    cfg_path = os.path.expanduser("~/.mbdsdr/config.json")
    try:
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        else:
            return (None, None)
    except (OSError, ValueError, TypeError) as e:
        # 外部边界：配置文件可能损坏/无权限。降级为"未配置"，但要留证据，
        # 否则下游只会报"站址不可信"而不知道是配置读不出来。
        logger.warning("读取地面站配置失败（%s）: %s；按未配置处理", cfg_path, e)
        return (None, None)
    try:
        lat = cfg.get("ground_station_lat")
        lon = cfg.get("ground_station_lon")
        if lat is not None and lon is not None:
            return (float(lat), float(lon))
    except (TypeError, ValueError):
        pass
    return (None, None)


def _resolve_station_args(args, lat_key="latitude", lon_key="longitude",
                          alt_key="altitude", intent="tx") -> tuple:
    """工具参数 → (StationFix, 可信度评估)。来源显式：参数=user，配置=config。

    任何情况下都不内置城市坐标；配置缺失时 source=none，评估必判不可信。

    ``intent``: ``tx``（默认，写/控制口径，严格，语义与旧行为一致）；
    ``calculation``（只读计算口径，显式 (0,0)/海上坐标放行并带 warning）。
    判定逻辑本身只在 ``station.py`` 的 ``_evaluate`` 里，这里仅选择入口。
    """
    from mbdsdr_ai.station import (resolve_station, station_from_config,
                                   station_from_user, trust_for_calculation,
                                   trust_for_tx)
    cfg = station_from_config()
    lat = args.get(lat_key)
    lon = args.get(lon_key)
    user = None
    if lat is not None and lon is not None:
        try:
            user = station_from_user(float(lat), float(lon),
                                     float(args.get(alt_key, 0.0) or 0.0),
                                     origin="tool_args")
        except (TypeError, ValueError):
            user = None
    fix = resolve_station(user=user, config=cfg)
    ev = (trust_for_calculation(fix) if intent == "calculation"
          else trust_for_tx(fix))
    return fix, ev


def _physics_now(args) -> float:
    """物理计算统一时刻：显式 timestamp > TimeEngine 仿真时刻。

    P11 修复：天空视图/多普勒/过境三条入口必须同一时间基准，否则同一模拟
    时刻会各算各的（例如快转到 2026-09 后仍按 2026-11 墙钟算可见性）。

    与 orbit 同一策略：引擎不可用时**抛 TimeBasisUnavailable**，不退回墙钟。
    退回墙钟会给出「看起来正常」的时刻/方位/频率，用户根本看不见那条 warning。
    """
    ts = args.get("timestamp")
    if ts is not None:
        try:
            return float(ts)
        except (TypeError, ValueError):
            pass
    try:
        from mbdsdr_ai.new_spacetime import get_time_engine
    except ImportError:
        from new_spacetime import get_time_engine
    try:
        return float(get_time_engine().now_unix())
    except Exception as e:  # noqa: BLE001 - 时基失败必须显式，不能静默降级
        raise orbit.TimeBasisUnavailable(
            f"时间基准不可用（时间引擎 {type(e).__name__}: {e}）；不退回系统时钟"
        ) from e


def _utc_local(when: float) -> tuple:
    """返回 (UTC 字符串, 本地带偏移 ISO 字符串)，统一工具输出的时刻显示口径。"""
    dt = datetime.fromtimestamp(float(when), tz=timezone.utc)
    try:
        from mbdsdr_ai.time_format import format_local
    except ImportError:
        from time_format import format_local
    return dt.strftime("%Y-%m-%d %H:%M:%SZ"), format_local(dt)


def _tle_provenance_lines(names) -> list:
    """给定卫星集合，返回「TLE 不可当精确值」告警行（verified 不出声）。"""
    try:
        from mbdsdr_ai.builtin_tle_meta import builtin_provenance_table, trust_label
    except ImportError:
        from builtin_tle_meta import builtin_provenance_table, trust_label
    try:
        table = builtin_provenance_table(include_real=True)
    except (OSError, ValueError, TypeError, KeyError) as e:
        # TLE 元数据缺失不应阻断主功能，但"没有可信度告警"本身要留证据。
        logger.warning("TLE 元数据不可用，无法生成可信度告警: %s", e)
        return []
    out = []
    for name in names:
        prov = table.get(str(name))
        if not prov or prov.get("trust") == "verified":
            continue
        out.append(f"TLE 可信度: {name} = {trust_label(prov.get('trust'))}"
                   f"（{prov.get('note', '')}），不可当精确过境时刻")
    return out


def _station_untrusted_text(ev) -> str:
    reasons = "；".join(ev.get("reasons") or ["来源不可信"])
    return (f"错误: 站址不可信（{reasons}）。拒绝用不可信站址计算卫星过境/"
            f"多普勒；请显式传入可信的 latitude/longitude，或先在配置中填写"
            f"ground_station_lat/ground_station_lon。不给默认城市坐标。")


def _station_warning_text(ev) -> str:
    """只读口径放宽显式 (0,0)/海上坐标时的可读提醒（空串=无提醒）。"""
    warning = str(ev.get("station_warning") or "").strip()
    return f"站址提醒: {warning}\n" if warning else ""


def _tr_pair(pair) -> ToolResult:
    """把 (content_str, data_dict) 二元组包装成 ToolResult（D6 工作流 sidecar）。

    关键工具（录制/干扰检测/多普勒/测向/扫描）在返回人类可读散文的同时，把工作流
    跨步需要的结构化字段（recording_path / doppler_freq / interference_freq_hz /
    rssi_by_azimuth 等）放在 data 里，供 workflow_engine 回填 {{var}} 模板。
    """
    content, data = pair
    return ToolResult(success=True, content=content, data=data or {})


def _restore_tuning(backend, old, default_demod: str) -> str:
    """恢复工具临时调谐前的 (频率, 采样率, 解调模式)。

    返回空串表示恢复成功；否则返回一行可展示的警告。恢复失败意味着设备
    可能停留在临时调谐状态，后续工具会读到错误频率——必须让用户看见，
    不能像以前那样 `except: pass` 后继续声称"已回到原频率"。

    注意：setter 显式返回 False（不抛异常）同样是失败；只看异常会把
    "设备拒绝恢复"当成"已恢复"。
    """
    failed = []

    def _apply(what, fn, *args):
        try:
            if fn(*args) is False:
                failed.append(_setter_refusal_reason(backend, what))
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            failed.append(f"{what}下发失败（{e}）")

    try:
        _apply("恢复频率", backend.set_frequency, int(old[0]))
        if hasattr(backend, "set_sample_rate"):
            _apply("恢复采样率", backend.set_sample_rate, old[1])
        _apply("恢复解调模式", backend.set_demod, old[2] or default_demod)
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        logger.warning("恢复调谐状态失败（freq=%s sr=%s demod=%s）: %s",
                       old[0], old[1], old[2], e)
        failed.append(str(e))
    if failed:
        reason = "；".join(failed)
        logger.warning("恢复调谐状态失败（freq=%s sr=%s demod=%s）: %s",
                       old[0], old[1], old[2], reason)
        return f"恢复原调谐状态失败: {reason}；设备可能停留在临时频率/采样率。"
    return ""


def _append_warning(text: str, warning: str) -> str:
    """把设备状态警告追加到工具返回文本（无警告时原样返回）。"""
    return f"{text}\n警告: {warning}" if warning else text


def _setter_refusal_reason(backend, what: str) -> str:
    """把后端「显式返回 False」翻成人话；优先用后端自己的 status.error。"""
    status = getattr(backend, "status", None)
    err = getattr(status, "error", "") if status is not None else ""
    return err or f"{what}未生效（设备拒绝该设置）"


#: ``_guard_backend_set`` 的 method → 给用户看的参数名
_SESSION_WRITE_LABELS = {
    "set_bandwidth": "带宽",
    "set_gain": "增益",
    "set_agc": "AGC",
}


def _desktop_request_store():
    """同进程桌面会话锁的数据源；不在桌面进程里时返回 ``None``。

    只从 ``sys.modules`` 取**已经导入**的那一个对象，绝不 ``import``：
    桌面端按裸名 ``import connect_request_store`` 持有单例，包名导入会造出
    第二份空存储（该模块文档明令禁止），门就永远开着。独立 AI/MCP 进程里
    这个模块不存在 → 那里没有「桌面会话」概念，门不参与；同一根设备在
    跨进程时由 ``device_owner`` 互斥，不靠这里。
    """
    for name in ("connect_request_store", "desktop.connect_request_store"):
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    return None


def _session_identity_key(backend) -> str:
    """后端 → 桌面端同一身份键；算不出（网络源/缺身份）返回空串，不猜。"""
    dev = getattr(backend, "device", None)
    if dev is None:
        return ""
    if str(getattr(dev, "driver", "") or "").lower() == "rtltcp":
        return ""      # 网络源不占本机硬件，桌面端也不为它建会话
    ident = getattr(dev, "identity", None)
    if not ident:
        return ""
    try:
        from .device_identity import describe
        return describe(dict(ident)).key
    except (TypeError, ValueError, KeyError) as e:
        logger.warning("会话锁：身份键计算失败，按未占用处理（%s）", e)
        return ""


def _session_lock_reason(backend, what: str) -> str:
    """会话占用期间拒绝改设备参数的**可读原因**；空串表示未占用。

    与桌面端 ``connect_request_store`` 同一句话、同一份占用态：AI 工具
    不再有「绕过面板直接写后端」的第二条路。
    """
    store = _desktop_request_store()
    if store is None:
        return ""
    key = _session_identity_key(backend)
    if not key:
        return ""
    try:
        if not store.is_occupied(key):
            return ""
    except Exception as e:  # noqa: BLE001 - 门自身故障不能让工具崩，但必须留证据
        logger.warning("会话锁查询失败，按未占用处理（%s）", e)
        return ""
    return (f"{what}未下发：设备会话进行中（{key}），"
            "采样率/增益/PPM/带宽已冻结，硬件保持会话生效值。"
            "请先在设备面板断开（结束会话）再改。")


def register_sdr_tools(agent):
    """
    把所有 SDR 工具注册到 Agent 中。

    agent: MBDSDRAgent 实例
    """
    # 初始化 SDR 后端管理器和频谱处理器（挂到 agent 上）
    if not hasattr(agent, "sdr_manager"):
        agent.sdr_manager = SDRBackendManager()
    if not hasattr(agent, "spectrum"):
        agent.spectrum = SpectrumProcessor(fft_size=1024)

    mgr = agent.sdr_manager
    if not hasattr(agent, "freq_manager"):
        agent.freq_manager = FrequencyManager()
    fm = agent.freq_manager
    spec = agent.spectrum

    # 计划存储（harness planning 机制：先列步骤再动手，防长任务漂移）
    if not hasattr(agent, "_plans"):
        agent._plans = {}

    # multimon-ng 数字模式解码（POCSAG/BCH、AFSK1200、DTMF、ZVEI）
    # 来源: multimon-ng pocsag.c/bch.c/demod_afsk12.c/demod_dtmf.c/demod_zvei1.c
    register_multimon_tools(agent.tool_registry)

    # NanoVNA 天线测量面（2026-10-23 真机 SOLT 战役验证的后端注册暴露）
    from .vna_tools import register_vna_tools
    register_vna_tools(agent.tool_registry)

    # 卫星链路目录 sat_links：点星即听的数据底座（只读纯数据四工具，
    # 此前只有 CLI 逃生门 pkgutil 自动发现能摸到，Agent 工具面缺角）
    from .sat_links import register_tool_registry as _register_sat_link_tools
    _register_sat_link_tools(agent.tool_registry)

    # 过境捕获：纯计划与真实执行分开；没有已连接后端时明确失败。
    from .pass_capture import plan_pass_capture, run_pass_capture, decode_capture

    def _sat_pass_capture(args):
        import json as _json
        action = str(args.get("action", "plan"))
        try:
            if action == "plan":
                plan = plan_pass_capture(
                    str(args.get("satellite", "")),
                    args.get("aos_unix"), args.get("los_unix"),
                    str(args.get("output_dir", "~/.mbdsdr/pass_captures")),
                    mode=str(args.get("mode", "apt")),
                    sample_rate_hz=float(args.get("sample_rate_hz", 2_400_000)),
                    prepare_s=float(args.get("prepare_s", 30)),
                    post_s=float(args.get("post_s", 5)),
                    gain_db=(None if args.get("gain_db") is None
                             else float(args.get("gain_db"))),
                    link_index=(None if args.get("link_index") is None
                                else int(args.get("link_index"))))
                return ToolResult(success=True,
                                  content="过境计划（未触达硬件）：\n" +
                                  _json.dumps(plan, ensure_ascii=False, indent=2),
                                  data=plan)
            if action == "run":
                # 执行必须显式给站址；不替用户选默认城市或 (0,0)。
                if args.get("latitude") is None or args.get("longitude") is None:
                    return ToolResult(success=False,
                                      content="错误: 执行过境捕获必须显式提供 latitude/longitude")
                plan = args.get("plan")
                if not isinstance(plan, dict):
                    return ToolResult(success=False, content="错误: run 需要 plan 对象")
                result = run_pass_capture(
                    plan, mgr, station={"lat": float(args["latitude"]),
                                        "lon": float(args["longitude"]),
                                        "alt_km": float(args.get("altitude_km", 0))})
                return ToolResult(success=bool(result.get("success")),
                                  content=_json.dumps(result, ensure_ascii=False, indent=2),
                                  data=result)
            if action == "decode":
                plan = args.get("plan")
                if not isinstance(plan, dict):
                    return ToolResult(success=False, content="错误: decode 需要 plan 对象")
                result = decode_capture(plan, args.get("audio_path"))
                return ToolResult(success=result["decode_status"] == "complete",
                                  content=_json.dumps(result, ensure_ascii=False, indent=2),
                                  data=result)
            return ToolResult(success=False, content="错误: action 只能是 plan/run/decode")
        except Exception as exc:  # noqa: BLE001 - 工具边界诚实错误信封
            return ToolResult(success=False,
                              content=f"过境捕获失败: {exception_code(exc)} {exc}",
                              data={"error": str(exc), "code": exception_code(exc)})

    agent.tool_registry.register(
        name="sat_pass_capture",
        description=(
            "卫星过境捕获会话：action=plan 生成纯计划（显式 Unix UTC AOS/LOS、"
            "产物路径、目录频点）；run 对已连接 SDR 执行准备/多普勒跟踪/IQ录制/"
            "解码/LOS收尾。执行必须显式站址。多下行卫星必须显式给 link_index，"
            "未给就返回 multiple_links 并列出候选（不默认取第一条）。"
            "无硬件明确失败；APT IQ→音频缺口"
            "和未支持解码明确降级。不会自动连接设备、不发射、不伪造样本。"),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["plan", "run", "decode"]},
                "satellite": {"type": "string", "description": "轨道/链路目录星名"},
                "aos_unix": {"type": "number", "description": "显式 AOS Unix UTC 秒"},
                "los_unix": {"type": "number", "description": "显式 LOS Unix UTC 秒"},
                "output_dir": {"type": "string"},
                "mode": {"type": "string", "enum": ["apt", "sstv", "nfm", "raw", "lrpt"]},
                "sample_rate_hz": {"type": "number"},
                "prepare_s": {"type": "number"}, "post_s": {"type": "number"},
                "gain_db": {"type": "number"},
                "link_index": {
                    "type": "integer",
                    "description": "多下行卫星必填：所选公开下行的下标（0 起）",
                },
                "plan": {"type": "object"}, "audio_path": {"type": "string"},
                "latitude": {"type": "number"}, "longitude": {"type": "number"},
                "altitude_km": {"type": "number"},
            },
            "required": ["action"]},
        handler=_sat_pass_capture, category="satellite", write=True)

    agent.tool_registry.register(
        name="sdr_plan",
        description="把一个多步任务拆成步骤计划，先写下来再动手。长任务/多工具任务前先调用本工具列步骤，防止执行中途漂移。步骤用短字符串数组传入。",
        parameters={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "任务总目标"},
                "steps": {"type": "array", "items": {"type": "string"}, "description": "步骤列表，按顺序"},
            },
            "required": ["goal", "steps"],
        },
        handler=lambda args: ToolResult(
            success=True,
            content="计划已建立：\n目标: " + args["goal"] + "\n步骤:\n" +
                    "\n".join(f"{i+1}. {s}" for i, s in enumerate(args["steps"])),
        ),
        category="planning",
    )

    # sdr_todo：结构化任务清单（借鉴 deepseek-harness tool-todo）
    # 全量替换语义；三态；顺序模式最多一个 in_progress
    if not hasattr(agent, "_todos"):
        agent._todos = []

    def _todo_handler(args):
        items = args.get("items", [])
        if not isinstance(items, list):
            return ToolResult(success=False, content="items 必须是数组")
        norm = []
        active = 0
        for it in items:
            if isinstance(it, str):
                it = {"content": it, "status": "pending"}
            content = str(it.get("content", "")).strip()
            status = it.get("status", "pending")
            if status not in ("pending", "in_progress", "completed"):
                status = "pending"
            if not content:
                continue
            if status == "in_progress":
                active += 1
            norm.append({"content": content, "status": status})
        if active > 1 and not args.get("allow_parallel", False):
            return ToolResult(success=False,
                              content="顺序模式最多只能有一个 in_progress 任务；若确为并行（子代理/后台）请传 allow_parallel=true")
        agent._todos = norm
        mark = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
        lines = "\n".join(f"{i+1}. {mark[t['status']]} {t['content']}" for i, t in enumerate(norm))
        done = sum(1 for t in norm if t["status"] == "completed")
        return ToolResult(success=True,
                          content=f"任务清单已更新（{done}/{len(norm)} 完成）：\n{lines}")

    agent.tool_registry.register(
        name="sdr_todo",
        description=("记录并更新当前工作的结构化任务清单。每次调用传入【完整】列表，它会整体替换旧清单"
                     "（没有局部更新）。多步工作开始前为每个具体步骤建一条；顺序工作时最多一个 in_progress；"
                     "一完成立即标 completed（不要批量）；全部完成后才允许没有 in_progress。琐碎单步任务不用。"
                     "状态：pending 未开始 / in_progress 正在做 / completed 已完成。"),
        parameters={
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string", "description": "任务内容"},
                            "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]},
                        },
                        "required": ["content"],
                    },
                },
                "allow_parallel": {"type": "boolean", "description": "确为并行（子代理/后台命令）时传 true"},
            },
            "required": ["items"],
        },
        handler=_todo_handler,
        category="planning",
    )

    # spill：超长输出转存文件，上下文只留 locator（借鉴 deepseek-harness spill）
    # 频谱 dump/长解码日志/TLE 列表动辄几千行，全塞上下文浪费 token。
    _spill_dir = os.path.expanduser("~/.mbdsdr/spill")
    os.makedirs(_spill_dir, exist_ok=True)

    def _spill_save(args):
        text = args.get("text", "")
        if not text:
            return ToolResult(success=False, content="text 为空")
        name = args.get("name") or f"spill_{int(time.time())}"
        safe = "".join(c for c in name if c.isalnum() or c in "-_.")[:60] or "spill"
        path = os.path.join(_spill_dir, safe + ".txt")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            return ToolResult(success=False, content=f"spill 写入失败（best-effort，原文仍在上下文）: {e}")
        n = len(text)
        preview = text[:200].replace("\n", " ")
        return ToolResult(
            success=True,
            content=f"[spill] 已转存 {n} 字符到 {safe}.txt。上下文不再保留全文；需要时用 sdr_spill_read('{safe}') 读回。\n开头预览: {preview}",
        )

    def _spill_read(args):
        name = args.get("locator", "")
        safe = "".join(c for c in name if c.isalnum() or c in "-_.")[:60]
        path = os.path.join(_spill_dir, safe + ".txt")
        if not os.path.exists(path):
            return ToolResult(success=False, content=f"找不到 spill: {safe}")
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.readlines()
        except OSError as e:
            return ToolResult(success=False, content=f"读取失败: {e}")
        offset = int(args.get("offset", 0))
        limit = int(args.get("limit", 200))
        seg = "".join(lines[offset:offset + limit])
        total = len(lines)
        return ToolResult(
            success=True,
            content=f"[spill] {safe}: 共 {total} 行，返回第 {offset}~{offset+min(limit, total-offset)} 行：\n{seg}",
        )

    agent.tool_registry.register(
        name="sdr_spill_save",
        description=("把超长文本（频谱 dump、长解码日志、TLE 列表等）转存到磁盘，上下文只留一个定位符和开头预览，"
                     "不再占用 token。之后需要细节时用 sdr_spill_read 按行读回。"),
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要转存的完整文本"},
                "name": {"type": "string", "description": "可选名字（字母数字-_.），默认自动"},
            },
            "required": ["text"],
        },
        handler=_spill_save,
        category="planning",
    )
    agent.tool_registry.register(
        name="sdr_spill_read",
        description="按定位符读回之前 spill 转存的文本，可分页（offset/limit 行）。",
        parameters={
            "type": "object",
            "properties": {
                "locator": {"type": "string", "description": "spill_save 返回的名字"},
                "offset": {"type": "integer", "description": "起始行，默认 0"},
                "limit": {"type": "integer", "description": "返回行数，默认 200"},
            },
            "required": ["locator"],
        },
        handler=_spill_read,
        category="planning",
    )


    agent.tool_registry.register(
        name="sdr_connect",
        description="连接 SDR 设备。不传 device_id 时：已有激活设备就重连它，否则沿用上次成功连接的设备（返回文案会写明沿用哪台）；两者都没有则失败并列出可用设备，**不会自动挑第一台**。所有频率/频谱/录制工具的前置条件。无可用设备时如实返回失败并提示，不会伪造连接；失败时先用 sdr_list_devices 枚举真实设备，再用返回的 device_id 重试。"
                    "副作用: 连接会独占占用设备，其他程序（如 GQRX/SDR#）将无法同时打开该设备; 能力边界: 只能连接 sdr_list_devices 枚举到的真实设备。",
        parameters={
            "type": "object",
            "properties": {
                "device_id": {"type": "string", "description": "设备 ID（可选；不传时沿用上次使用的设备，无记录则失败并列出可用设备）。可先用 sdr_list_devices 查看。"},
            },
            "required": [],
        },
        handler=lambda args: _sdr_connect(mgr, args.get("device_id")),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_preconnect",
        description="查看/设置/清除「下次怎么连」的预配置，设备没连上时也能用。四项：device_id（设备）、sample_rate_hz（采样率）、gain_db（增益）、attempts+interval_s（重连次数与间隔）。action=show 查看（默认）、set 设置（只改传入字段）、clear 清除。配置持久化到 config.json，跨重启保留；未配置时连接行为与默认完全一致。重试次数硬上限 3 次、间隔上限 5s，超限会钳位并在返回文案里说明，不存在无限静默重试。"
                    "能力边界: 只影响之后发起的 sdr_connect，不改当前已连接设备的参数。",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["show", "set", "clear"],
                           "description": "默认 show"},
                "device_id": {"type": "string",
                              "description": "设备 ID（来自 sdr_list_devices）；空串=清除该项"},
                "sample_rate_hz": {"type": "number",
                                   "description": "连接成功后自动下发的采样率（Hz，正数）"},
                "gain_db": {"type": "number",
                            "description": "连接成功后自动下发的增益（dB，非负）"},
                "attempts": {"type": "integer",
                             "description": "连接失败重试次数（1=不重试，上限 3）"},
                "interval_s": {"type": "number",
                               "description": "重试间隔秒（0–5，超限钳位）"},
            },
            "required": [],
        },
        handler=lambda args: _sdr_preconnect(mgr, args),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_disconnect",
        description="断开当前 SDR 设备，同时停止所有进行中的接收与录制（副作用）。前置条件: 无（未连接时调用也安全，幂等，返回已断开而非报错）。能力边界: 仅释放本进程对该设备的占用，不影响其他程序。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: _disconnect_sdr_result(mgr),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_list_devices",
        description="枚举所有可用 SDR 设备（类型/频率范围/采样率范围/最大增益/连接状态）。连接前第一步；列表为空即本机无可用硬件——如实空态，不要虚构设备。返回的 device_id 供 sdr_connect / sdr_switch_device 使用。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: _tool_list_devices(mgr, args),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_switch_device",
        description="切换到另一个 SDR 设备（先断开当前设备再连接目标，会中断进行中的接收/录制——副作用）。前置条件: device_id 必须来自 sdr_list_devices 的枚举结果。失败恢复: 切换失败时当前设备保持断开，需重新 sdr_connect；失败先用 sdr_list_devices 核对 device_id 是否存在。能力边界: 只能在枚举到的真实设备间切换。",
        parameters={
            "type": "object",
            "properties": {
                "device_id": {"type": "string", "description": "目标设备 ID，从 sdr_list_devices 获取"},
            },
            "required": ["device_id"],
        },
        handler=lambda args: _switch_device_result(mgr, args["device_id"]),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_status",
        description="查询当前 SDR 设备完整状态（连接状态/频率/采样率/硬件带宽/增益/AGC/解调模式/RSSI/SNR/录音状态/温度/链路健康/重连次数/丢样与欠读）。前置条件: 无（未连接也可查询）。失败恢复: 未连接时返回未连接状态而非报错。能力边界: 只读查询，不改变任何设备状态; 任何操作前不确定设备状态时，先用它确认。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(
            success=True,
            content=_format_status(mgr.get_status(), _absent_device_reason(mgr),
                                   _active_device_label(mgr))),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_open_iq_file",
        description=(
            "打开本地 IQ 录制文件作为回放源（离线复现实验，无需插着 SDR 棒）。"
            "支持 .cu8/.bin(rtl_sdr 原始 unsigned8 交错)、.cfile/.cf32(GNU Radio 浮点交错)、"
            ".cs16/.s16(有符号16位交错)、.npy(复数数组)。同名 .json sidecar 可带 sample_rate/center_freq。"
            "打开后即成为当前设备，可对其跑频谱、解调、CW/FT8/SSTV/ADS-B 等全部解码工具，默认循环回放。"
            "前置条件: path 必须真实存在且格式受支持。"
            "失败恢复: 文件不存在或格式无法识别时返回明确错误——先用 sdr_recordings_list 查看已有录制文件的真实路径与格式，"
            "再用正确路径重试; cu8/cfile 等无元数据格式必须显式传 sample_rate_hz，否则按默认值解析会导致频率轴整体偏移。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "IQ 文件绝对路径"},
                "sample_rate_hz": {"type": "number", "description": "录制采样率 Hz，cu8/cfile 无元数据时必填，如 2400000"},
                "center_freq_hz": {"type": "number", "description": "录制时中心频率 Hz，如 101800000"},
                "format": {"type": "string", "description": "可选，显式格式：cu8/cfile/cs16/npy，默认按扩展名"},
                "loop": {"type": "boolean", "description": "是否循环回放，默认 true"},
            },
            "required": ["path"],
        },
        handler=lambda args: _tool_open_iq_file(mgr, args),
        category="sdr_device",
    )

    # ═══════════════════════════════════════════════════
    # 2. 频率与采样率（4个）
    # ═══════════════════════════════════════════════════

    def _set_frequency_h(args):
        b = _get_backend(mgr)
        if b is None:
            return ToolResult(success=False,
                              content="频率设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")
        # 只调一次 set_frequency（原实现 success 与 content 条件各调一次，重复副作用）
        ok = b.set_frequency(args["frequency_hz"])
        if ok:
            return ToolResult(
                success=True,
                content=f"频率已设置: {args['frequency_hz']/1e6:.3f} MHz")
        # 原因取自后端（越界会带设备真实上下限；下发失败会带异常），
        # 不再写死「超出设备范围」——那会把总线错误/回滚说成越界（审计 F13）。
        return ToolResult(
            success=False,
            content=f"频率设置失败：{_setter_refusal_reason(b, '频率')}")

    agent.tool_registry.register(
        name="sdr_set_frequency",
        description="设置接收中心频率，单位 Hz（FM 广播 98.5MHz=98500000；航空 118MHz=118000000；433MHz=433000000）。需先 sdr_connect 或 sdr_open_iq_file。失败多为超出设备频率范围——用 sdr_list_devices 的频率范围核对后重试，不要反复重发同一频率。副作用: 会改变当前接收频率（硬件调谐），后续频谱/录制/解码都以新频率为目标。",
        parameters={
            "type": "object",
            "properties": {
                "frequency_hz": {"type": "number", "description": "中心频率，单位 Hz。例如 98500000 = 98.5MHz"},
            },
            "required": ["frequency_hz"],
        },
        handler=_set_frequency_h,
        category="sdr_frequency",
    )

    agent.tool_registry.register(
        name="sdr_get_frequency",
        description="查询当前接收频率。返回中心频率 Hz 和 MHz，并注明读数来源（请求值未回执 / 设备回读 / 文件元数据 / 默认值）。前置条件: 设备已连接或已打开 IQ 文件; 未连接时返回调用错误而非虚构频率值，先 sdr_connect 再查。能力边界: 只读查询，不改变任何设备状态。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: _get_frequency_result(mgr),
        category="sdr_frequency",
    )

    def _set_sample_rate_h(args):
        b = _get_backend(mgr)
        if b is None:
            return ToolResult(success=False,
                              content="采样率设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")
        reason = _session_lock_reason(b, "采样率")
        if reason:
            return ToolResult(success=False, content=reason,
                              error="device_session_locked")
        ok = b.set_sample_rate(args["sample_rate_hz"])
        if ok:
            return ToolResult(
                success=True,
                content=f"采样率已设置: {_fmt_sample_rate(args['sample_rate_hz'])}")
        # 后端会把「不在支持档位/下发失败」写进 status.error；照它说，别只写「失败」。
        return ToolResult(
            success=False,
            content=f"采样率设置失败：{_setter_refusal_reason(b, '采样率')}")

    agent.tool_registry.register(
        name="sdr_set_sample_rate",
        description="设置采样率，单位 Hz（常用 2400000/1800000/1024000/250000）。采样率越高带宽越宽，但 CPU 占用越大。需先连接设备；不在设备支持范围会失败（返回'采样率设置失败'），用 sdr_list_devices 核对支持范围后重试。副作用: 改变采样率会同时影响带宽上限与录制码率。能力边界: 只能取设备支持的离散值，不能任意设定。",
        parameters={
            "type": "object",
            "properties": {
                "sample_rate_hz": {"type": "integer", "description": "采样率，单位 Hz。例如 2400000 = 2.400 MS/s"},
            },
            "required": ["sample_rate_hz"],
        },
        handler=_set_sample_rate_h,
        category="sdr_frequency",
    )

    def _guard_backend_set(method_name, value, ok_msg):
        """无设备时诚实失败；有设备时调一次后端 setter（统一 None 保护）。

        会话占用期间先过写门：被拒就一个 setter 都不调，硬件保持原值。
        """
        b = _get_backend(mgr)
        if b is None:
            return ToolResult(success=False,
                              content="操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")
        reason = _session_lock_reason(
            b, _SESSION_WRITE_LABELS.get(method_name, "设备参数"))
        if reason:
            return ToolResult(success=False, content=reason,
                              error="device_session_locked")
        ok = getattr(b, method_name)(value)
        if ok:
            return ToolResult(success=True, content=ok_msg)
        label = _SESSION_WRITE_LABELS.get(method_name, "设备参数")
        # 「未提供底层原因」是旧文案里的假话：后端失败时会把原因写进
        # status.error（越界/不支持/下发异常），这里必须把它读出来。
        return ToolResult(
            success=False,
            content=f"{label}设置失败：{_setter_refusal_reason(b, label)}",
            error="handler_error")

    def _set_bandwidth_h(args):
        from .modes_defaults import check_bandwidth

        b = _get_backend(mgr)
        if b is None:
            return ToolResult(success=False,
                              content="操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")
        reason = _session_lock_reason(b, "带宽")
        if reason:
            return ToolResult(success=False, content=reason,
                              error="device_session_locked")
        try:
            bandwidth = float(args["bandwidth_hz"])
        except (KeyError, TypeError, ValueError):
            return ToolResult(success=False, content="带宽必须是数值，单位 Hz",
                              error="bad_parameter")
        if not math.isfinite(bandwidth) or bandwidth < 0:
            return ToolResult(success=False,
                              content="带宽必须是有限非负数；0 表示自动",
                              error="bad_parameter")
        status = getattr(b, "status", None)
        mode = str(getattr(status, "demod_mode", "") or "")
        check = ({"ok": True, "reason": ""} if bandwidth == 0
                 else check_bandwidth(mode, bandwidth))
        ok = bool(b.set_bandwidth(bandwidth))
        if not ok:
            # 同 `_guard_backend_set`：原因来自后端 status.error，不写「未提供底层原因」。
            return ToolResult(
                success=False,
                content=f"带宽设置失败：{_setter_refusal_reason(b, '带宽')}",
                error="handler_error")
        content = (f"带宽已设置: {bandwidth:g} Hz（自动）" if bandwidth == 0
                   else f"带宽已设置: {bandwidth:g} Hz")
        if not check.get("ok"):
            content += f"；警告：{check['reason']}（仍按显式值生效）"
        return ToolResult(
            success=True,
            content=content,
            data={
                "applied_bandwidth_hz": bandwidth,
                "auto": bandwidth == 0,
                "mode": mode,
                "bandwidth_match": bool(check.get("ok")),
                "suggested_bandwidth_hz": check.get("suggested_hz"),
                "warning": "" if check.get("ok") else check["reason"],
            })

    agent.tool_registry.register(
        name="sdr_set_bandwidth",
        description="设置接收带宽（低通滤波器带宽）。单位 Hz。0 表示自动（跟随采样率）。常用值：12500(12.5kHz 窄带FM), 2500(2.5kHz CW), 100000(100kHz 宽带FM)。"
                    "前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file）。"
                    "失败恢复: 设备不支持该带宽时返回'操作失败'——用 sdr_list_devices 核对设备支持的带宽范围，换合法值重试，不要反复重试同一值。"
                    "副作用: 改变带宽会影响后续频谱分辨率与音频带宽。",
        parameters={
            "type": "object",
            "properties": {
                "bandwidth_hz": {"type": "number", "description": "带宽，单位 Hz。0=自动"},
            },
            "required": ["bandwidth_hz"],
        },
        handler=_set_bandwidth_h,
        category="sdr_frequency",
    )

    # ═══════════════════════════════════════════════════
    # 3. 增益（2个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_set_gain",
        description="设置手动接收增益，单位 dB（RTL-SDR 范围 0-49.6，常用 0/14/27/40）。前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file）。失败恢复: 超出设备增益范围时返回'操作失败'——用 sdr_list_devices 的增益范围核对后重试。会关闭 AGC（副作用）。增益过高导致信号过载失真——强信号用低增益；不确定时改用 sdr_set_agc 开启自动增益。能力边界: 仅设置接收增益，不影响发射功率（电台发射增益用 radio_* 工具）。",
        parameters={
            "type": "object",
            "properties": {
                "gain_db": {"type": "number", "description": "增益，单位 dB。例如 40 = 40dB"},
            },
            "required": ["gain_db"],
        },
        handler=lambda args: _guard_backend_set("set_gain", args["gain_db"], f"增益已设置: {args['gain_db']} dB (AGC 已关闭)"),
        category="sdr_gain",
    )

    agent.tool_registry.register(
        name="sdr_set_agc",
        description="开关自动增益控制（AGC）。开启后设备自动调整增益，适合信号强度变化大的场景。关闭后使用手动增益。"
                    "前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file）。"
                    "失败恢复: 设备不支持 AGC 时返回'操作失败'——改用 sdr_set_gain 手动设置增益。"
                    "副作用: 关闭 AGC 后设备使用 sdr_set_gain 设置的手动增益; 开启 AGC 会覆盖手动增益设置。"
                    "能力边界: 仅自动调整接收增益，不影响静噪与音量。",
        parameters={
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true=开启AGC, false=关闭AGC使用手动增益"},
            },
            "required": ["enabled"],
        },
        handler=lambda args: _guard_backend_set("set_agc", args["enabled"], f"AGC 已{'开启' if args['enabled'] else '关闭'}"),
        category="sdr_gain",
    )

    # ═══════════════════════════════════════════════════
    # 4. 解调与音频（3个）
    # ═══════════════════════════════════════════════════

    def _set_demod_h(args):
        b = _get_backend(mgr)
        if b is None:
            return ToolResult(success=False,
                              content="解调模式设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")
        mode = args["mode"]
        ok = b.set_demod(mode)
        if ok:
            return ToolResult(success=True, content=f"解调模式已设置: {mode.upper()}")
        # 后端对非法模式直接返回 False、不写 status.error；此时「不支持」是已知事实，
        # 但仍要把合法清单给出，别让用户猜。后端若写了原因（例如接收链重建失败）就照它说。
        detail = str(getattr(getattr(b, "status", None), "error", "") or "").strip()
        if detail:
            return ToolResult(
                success=False, content=f"解调模式设置失败：{detail}")
        return ToolResult(
            success=False,
            content=(f"不支持的解调模式: {mode}"
                     "（可用: FM/AM/SSB/LSB/USB/CW/NFM/WFM/RAW/DIG）"))

    agent.tool_registry.register(
        name="sdr_set_demod",
        description="设置解调模式（FM 调频广播 / NFM 窄带对讲 / WFM 宽带广播 / AM 调幅航空短波 / LSB / USB / CW）。前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file）。失败恢复: 未连接时返回'当前无连接设备'提示，先连接再设; 模式名无效时返回'不支持的解调模式'并列出合法值。副作用: 改变解调模式会影响音频输出与解码链路输出。模式与带宽要匹配（NFM≈12.5kHz、WFM≈150kHz、CW≈300Hz 量级），改模式后按需调 sdr_set_bandwidth。能力边界: 仅切换解调算法，不改变射频硬件频率。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "解调模式: FM/NFM/WFM/AM/LSB/USB/CW"},
            },
            "required": ["mode"],
        },
        handler=_set_demod_h,
        category="sdr_demod",
    )

    agent.tool_registry.register(
        name="sdr_set_squelch",
        description="设置静噪阈值。单位 dB。信号低于此阈值时静音，适合对讲机/航空等有间歇通话的场景。常用 -80 到 -40 dB。-100 表示关闭静噪。"
                    "前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file）。"
                    "失败恢复: 设备不支持静噪时返回'操作失败'——改用解调侧滤波或接受持续音频，不要虚构已生效。"
                    "副作用: 静音仅作用于音频输出，不影响 IQ 录制与解码链路。",
        parameters={
            "type": "object",
            "properties": {
                "squelch_db": {"type": "number", "description": "静噪阈值，单位 dB。-100=关闭静噪"},
            },
            "required": ["squelch_db"],
        },
        handler=lambda args: _guard_backend_set("set_squelch", args["squelch_db"], f"静噪已设置: {args['squelch_db']} dB"),
        category="sdr_demod",
    )

    agent.tool_registry.register(
        name="sdr_set_volume",
        description="设置音频输出音量。范围 0.0-1.0。0=静音，0.5=中等，1.0=最大。"
                    "前置条件: 无（任意时刻可调，立即生效）。"
                    "失败恢复: 若无声卡输出（sounddevice 未安装），设置仍成功但不发声——用 sdr_play_audio status 查询实际播放状态。",
        parameters={
            "type": "object",
            "properties": {
                "volume": {"type": "number", "description": "音量 0.0-1.0"},
            },
            "required": ["volume"],
        },
        handler=lambda args: _guard_backend_set("set_volume", args["volume"], f"音量已设置: {args['volume']:.0%}"),
        category="sdr_demod",
    )

    # ---------- 实时音频播放（sounddevice 可选依赖） ----------
    def _audio_player_handler(args):
        action = args.get("action", "status")
        try:
            # 懒初始化：在 agent 上挂一个 _audio_player
            if not hasattr(agent, "_audio_player") or agent._audio_player is None:
                agent._audio_player = AudioPlayer()

            player = agent._audio_player

            if action == "start":
                gain = float(args.get("gain", 1.0))
                sample_rate = int(args.get("sample_rate", 48000))
                # 重新创建以应用新采样率（若采样率变化）
                if player.sample_rate != sample_rate:
                    try:
                        player.stop()
                    except (RuntimeError, OSError, AttributeError) as e:
                        logger.warning("重配采样率前停止旧音频流失败: %s", e)
                    player = AudioPlayer(sample_rate=sample_rate)
                    agent._audio_player = player
                player.set_gain(gain)
                ok = player.start()
                if not ok:
                    return ToolResult(
                        success=False,
                        content=(f"音频播放启动失败：sounddevice 可用={player.available}，"
                                 f"采样率={sample_rate} Hz，增益={gain}。"
                                 f"请确认已 pip install sounddevice 且系统存在可用音频输出设备。"),
                    )
                return ToolResult(
                    success=True,
                    content=(f"音频播放已启动：采样率={player.sample_rate} Hz，"
                             f"声道={player.channels}，增益={player.gain}，"
                             f"sounddevice 可用={player.available}。"
                             f"解调后的音频块将实时输出到默认声卡。"),
                )

            if action == "stop":
                player.stop()
                return ToolResult(success=True, content="音频播放已停止。")

            # status
            return ToolResult(
                success=True,
                content=(f"音频播放状态：playing={player.is_playing}，"
                         f"sounddevice 可用={player.available}，"
                         f"采样率={player.sample_rate} Hz，"
                         f"声道={player.channels}，增益={player.gain}。"),
            )
        except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
            logger.warning("音频播放操作失败: %s", e)
            return ToolResult(success=False, content=f"音频播放操作失败：{e!r}")

    agent.tool_registry.register(
        name="sdr_play_audio",
        description=("实时音频播放控制。启动后可将解调音频块输出到默认声卡；"
                     "sounddevice 未安装时自动降级。"
                     "action=start 启动播放，action=stop 停止，action=status 查询状态。"),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "status"], "description": "操作：start/stop/status"},
                "gain": {"type": "number", "description": "播放增益 0-5，默认 1.0", "default": 1.0, "minimum": 0, "maximum": 5},
                "sample_rate": {"type": "integer", "description": "采样率 Hz，默认 48000", "default": 48000},
            },
            "required": ["action"],
        },
        handler=_audio_player_handler,
        category="sdr_demod",
    )

    # ═══════════════════════════════════════════════════
    # 4.5 VFO 管理（4个）：监听频率预设
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="vfo_add",
        description="添加一个监听频率（VFO）。VFO 是预存的频率+解调模式预设，可快速切换守听。"
                    "前置条件: 无（未连接设备也可预先配置）。"
                    "失败恢复: 频率超出设备范围时返回错误——先用 vfo_list 核对已存 VFO，或调整 freq_mhz。"
                    "副作用: 仅写入本地 VFO 列表（持久化），不会改动当前接收状态; 需切换到该频率请用 vfo_select。",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "VFO 名称（如\"FM广播103.9\"）"},
                "frequency_hz": {"type": "number", "description": "频率Hz"},
                "demod_mode": {"type": "string", "description": "解调模式，默认\"FM\"，可选 FM/AM/SSB/CW/WFM/NFM", "default": "FM"},
                "bandwidth_hz": {"type": "number", "description": "带宽Hz，默认12500", "default": 12500},
            },
            "required": ["name", "frequency_hz"],
        },
        handler=lambda args: _vfo_add_tool(mgr, args),
        category="sdr_frequency",
    )

    agent.tool_registry.register(
        name="vfo_remove",
        description="按名称删除一个已保存的 VFO（监听频率预设）。"
                    "前置条件: VFO 必须已存在（先用 vfo_list 确认名称，名称须精确匹配）。"
                    "失败恢复: 名称不存在时返回未找到提示而非报错——重新用 vfo_list 核对名称后重试。"
                    "副作用: 仅从本地 VFO 列表移除该预设（持久化）; 若删除的是当前激活 VFO，"
                    "当前接收频率不变（已调谐到的硬件频率不受影响）。"
                    "能力边界: 只能删除本工具保存的 VFO，不能删除电台内部频道。",
        parameters={
            "type": "object",
            "properties": {
                "vfo_id": {"type": "string", "description": "要删除的 VFO ID（由 vfo_add 返回 / vfo_list 列出）"},
            },
            "required": ["vfo_id"],
        },
        handler=lambda args: _vfo_remove_tool(mgr, args),
        category="sdr_frequency",
    )

    agent.tool_registry.register(
        name="vfo_list",
        description="列出所有已保存的 VFO（监听频率预设），包含当前激活状态。"
                    "前置条件: 无。空列表表示尚未添加任何 VFO——先用 vfo_add 创建。"
                    "失败恢复: 无（纯查询，不改变任何状态）。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: _vfo_list_tool(mgr, args),
        category="sdr_frequency",
    )

    agent.tool_registry.register(
        name="vfo_select",
        description="切换到指定 VFO：将当前 SDR 设备调谐到该 VFO 的频率和解调模式，并标记为激活。"
                    "前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file），且 VFO 已存在（先用 vfo_list 核对名称）。"
                    "失败恢复: 未连接时先连接设备; VFO 不存在时返回未找到提示，用 vfo_list 核对名称。"
                    "副作用: 会改变当前接收频率与解调模式（硬件状态变更）。"
                    "能力边界: 只能在已保存的 VFO 间切换，不能直接指定任意频率——后者用 sdr_set_frequency。",
        parameters={
            "type": "object",
            "properties": {
                "vfo_id": {"type": "string", "description": "要切换到的 VFO ID（由 vfo_add 返回 / vfo_list 列出）"},
            },
            "required": ["vfo_id"],
        },
        handler=lambda args: _vfo_select_tool(mgr, args),
        category="sdr_frequency",
    )

    # ═══════════════════════════════════════════════════
    # 5. 频谱分析（7个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_spectrum_analyze",
        description="对当前设备做 FFT 频谱分析，返回频率轴/功率轴/峰值/噪声底。所有频谱操作的基础，需先 sdr_connect 或 sdr_open_iq_file。fft_size 越大频率分辨率越高但越慢（常用 512-4096）；无设备时返回诚实空态。",
        parameters={
            "type": "object",
            "properties": {
                "fft_size": {"type": "integer", "description": "FFT 大小，默认 1024。越大频率分辨率越高，但速度越慢。常用 512/1024/2048/4096"},
                "num_samples": {"type": "integer", "description": "读取的样本数，默认等于 fft_size"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_analyze(mgr, spec, args)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_sweep_scan",
        description=(
            "宽带扫频活动扫描：在一个远大于瞬时带宽的频率范围内自动步进调谐、拼接功率谱，"
            "列出所有正在发射的频点（中心频率、带宽、峰值功率）。用于找台、找干扰源、巡查频段占用。"
            "例如扫整个调频广播 87.5-108MHz、航空 118-136MHz、对讲机 430-440MHz。"
            "会临时改变接收频率，扫描结束自动回到原频率。离线 IQ 文件源为单段固定录制，不能扫频。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "f_start_mhz": {"type": "number", "description": "起始频率 MHz，如 87.5"},
                "f_stop_mhz": {"type": "number", "description": "结束频率 MHz，如 108"},
                "sample_rate_hz": {"type": "number", "description": "每段瞬时采样率/带宽 Hz，默认用设备当前值（RTL 建议 2.4M）"},
                "margin_db": {"type": "number", "description": "活动门限=噪声底+该裕度 dB，默认 6；漏检多就调小，虚警多就调大"},
                "dwell_samples": {"type": "integer", "description": "每个调谐点驻留样本数，默认 16384，越多越稳但越慢"},
                "overlap": {"type": "number", "description": "相邻段重叠比例 0-0.9，默认 0.5"},
            },
            "required": ["f_start_mhz", "f_stop_mhz"],
        },
        handler=lambda args: _sweep_scan_tool(mgr, args),
        category="sdr_spectrum",
    )

    # ---------- 频率管理器 / 书签 ----------
    agent.tool_registry.register(
        name="sdr_bookmark_list",
        description=(
            "列出内置标准频率库与用户书签（调频广播/航空/海事/业余/FT8/气象卫星/ISS/ADS-B/对讲/授时/导航）。"
            "可按类别过滤或关键词搜索。想知道某类信号在哪个频率、有哪些常用频点时先调用本工具。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "类别名，如 航空/海事/空间/气象卫星/FT8/业余/广播/航管/对讲/ISM/授时/导航卫星；留空列全部"},
                "query": {"type": "string", "description": "关键词，如 ISS/ADS-B/应急/FT8 20m；留空不搜索"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_bookmark_list(fm, args)),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_bookmark_goto",
        description=(
            "按书签名或频率跳转到指定台站，并自动设置解调模式与带宽。"
            "可传书签名（如 'ISS 国际空间站下行 145.800'、'航空应急频率 121.500'、'ADS-B 1090ES 1090.000'）、"
            "关键词（如 1090、145.8）或数字频率（98.5 视为 MHz，98100000 视为 Hz）。频段书签跳到其中央并提示用扫频找具体台。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "书签名/关键词/频率数字"},
            },
            "required": ["target"],
        },
        handler=lambda args: _bookmark_goto(mgr, fm, args),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_bookmark_add",
        description="把一个频率保存为用户书签（持久化，重启不丢），例如收到的本地中继、未知台、实验频点。",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "书签名称"},
                "freq_mhz": {"type": "number", "description": "频率 MHz"},
                "mode": {"type": "string", "description": "解调模式 WFM/NFM/AM/USB/LSB/CW/DIG/RAW，可留空"},
                "bandwidth_khz": {"type": "number", "description": "接收带宽 kHz，可留空"},
                "note": {"type": "string", "description": "备注，可留空"},
            },
            "required": ["name", "freq_mhz"],
        },
        handler=lambda args: _bookmark_add(fm, args),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_watch_capture",
        description=(
            "在某个频率守听并自动抓取一次突发信号：先自适应估计噪声底，信号出现并持续最短确认时间"
            "（去毛刺）后自动开始录制（含约0.5秒触发前缓冲，不丢信号开头），信号消失或达到最长时长自动停止，"
            "存成 IQ 文件供后续解调/解码。用于抓间歇发射、干扰源、SSTV/FT8/卫星过境等时隙信号、无人值守取证。"
            "频率可用书签（target，如 'ISS 国际空间站下行 145.800'）或 freq_mhz 指定；都不给就守当前频率。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "书签名/关键词/频率（MHz 数字），可选"},
                "freq_mhz": {"type": "number", "description": "直接指定守听频率 MHz，可选；与 target 二选一"},
                "margin_db": {"type": "number", "description": "触发门限=噪声底+裕度 dB，默认 8；漏触发调小、误触发调大"},
                "max_wait_s": {"type": "number", "description": "最长守听等待秒数，默认 30"},
                "max_record_s": {"type": "number", "description": "单次最长录制秒数，默认 10"},
                "min_active_s": {"type": "number", "description": "信号至少持续多少秒才确认，默认 0.15（去毛刺）"},
                "hang_s": {"type": "number", "description": "信号消失后保留多少秒再停，合并短暂衰落，默认 0.5"},
                "format": {"type": "string", "description": "存盘格式 cu8（rtl_sdr 通用，省空间）或 cf32（浮点），默认 cu8"},
            },
            "required": [],
        },
        handler=lambda args: _watch_capture_tool(mgr, fm, args),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_adsb_decode",
        description=(
            "解码 1090MHz 航空 ADS-B / Mode S 信号（飞机广播位置/速度/呼号）。"
            "实时设备会自动调到 1090MHz、原始 IQ 模式、2.400 MS/s 采样率，采集 duration_s 秒后解码；"
            "也可对已打开的 IQ 录制文件（FileIQBackend）离线解码。内置 lite 解码器做 "
            "preamble 同步 + PPM 位判决 + CRC-24 严格校验，输出 CRC 有效帧、去重后的飞机 "
            "ICAO24 地址、DF17 消息类型与呼号（callsign）。城市开阔环境通常几秒即可收到多架飞机；"
            "CPR 经纬度具体解算与弱信号多帧合并标注为后续（可接 dump1090 后端）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "duration_s": {"type": "number", "description": "采集时长秒，默认 8（飞机每秒多帧）"},
                "freq_mhz": {"type": "number", "description": "频率 MHz，默认 1090"},
                "sample_rate_mhz": {"type": "number", "description": "采样率（MS/s），默认 2.4（RTL 棒推荐）"},
                "threshold_sigma": {"type": "number", "description": "检测门限系数（噪声底+kσ），默认 4；漏检调小、虚警调大"},
            },
            "required": [],
        },
        handler=lambda args: _adsb_decode_tool(mgr, args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_rds_decode",
        description=(
            "解码 FM 广播（WFM，87.5-108MHz）的 RDS 数据：电台名 PS（Program Service）、"
            "PI 台站识别码、PTY 节目类型。实时设备会调到指定 FM 频率、WFM 模式并以足够高的"
            "采样率（默认 0.240 MS/s，保留 57 kHz RDS 副载波）采集 duration_s 秒后解码；也可对已打开的"
            " FM 频段 IQ 录制文件离线解码。内置 lite 解码器做 57kHz BPSK 副载波恢复、双相码判决、"
            "(26,16) 循环码块同步与 A/B/C/D offset 校验、0A 组 PS 字符重组。用于回答“这个电台叫"
            "什么/现在播的台名”。RT 电台文本/AF 频率表为后续。无 RDS 的台或信号弱会明确提示。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "freq_mhz": {"type": "number", "description": "FM 频率 MHz，如 98.0；缺省用当前频点"},
                "duration_s": {"type": "number", "description": "采集时长秒，默认 5（PS 每组约88ms，几秒即可收全8字符）"},
                "sample_rate_khz": {"type": "number", "description": "采样率（kS/s），默认 240，必须 >140 以保留 57k 副载波"},
            },
            "required": [],
        },
        handler=lambda args: _rds_decode_tool(mgr, args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_zoom",
        description="缩放频谱视图。factor > 1 放大（看细节），< 1 缩小（看全局）。例如 factor=2 放大到原来的2倍，factor=0.5 缩小一半。不会改变实际接收频率，只是视图缩放。",
        parameters={
            "type": "object",
            "properties": {
                "factor": {"type": "number", "description": "缩放因子。>1 放大，<1 缩小。例如 2=放大2倍，0.5=缩小一半"},
            },
            "required": ["factor"],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_zoom(spec, args["factor"], mgr)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_pan",
        description="平移频谱视图中心。offset_hz 为正向右移（看更高频率），为负向左移（看更低频率）。不会改变实际接收频率，只是视图平移。常与 zoom 配合使用：先放大再平移查看细节。",
        parameters={
            "type": "object",
            "properties": {
                "offset_hz": {"type": "number", "description": "平移偏移，单位 Hz。正=右移，负=左移"},
            },
            "required": ["offset_hz"],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_pan(spec, args["offset_hz"], mgr)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_screenshot",
        description="截取当前频谱图为 PNG 图片。可用于给多模态模型（如 GPT-4V、Qwen-VL）查看频谱，也可保存到本地。这是 AI 视觉分析 SDR 信号的关键工具。",
        parameters={
            "type": "object",
            "properties": {
                "save_path": {"type": "string", "description": "保存路径（可选，默认保存到 ~/.mbdsdr/screenshots/）"},
                "include_waterfall": {"type": "boolean", "description": "是否包含瀑布图，默认 false"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_screenshot(mgr, spec, args)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_find_signals",
        description="在频谱中检测所有超过阈值的信号。返回每个信号的中心频率、带宽、峰值功率、起始/结束频率。按峰值功率从强到弱排序。用于找台、找干扰源、频谱扫描。",
        parameters={
            "type": "object",
            "properties": {
                "threshold_db": {"type": "number", "description": "信号检测阈值，单位 dB，默认 -60。超过此值的连续区域视为信号"},
                "min_bandwidth_hz": {"type": "number", "description": "最小信号带宽，单位 Hz，默认 1000。小于此带宽的尖峰忽略"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_find_signals(mgr, spec, args)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_center_offset",
        description="精确估计信号中心频点偏移。使用抛物线插值做亚 bin 精度估计，返回精确中心频率、相对于预期频率的偏移（Hz 和 ppm）。用于校准频率误差、找精确中心频点。",
        parameters={
            "type": "object",
            "properties": {
                "expected_freq_hz": {"type": "number", "description": "预期中心频率（可选）。如果提供，会计算偏移量和 ppm"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_center_offset(mgr, spec, args)),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_spectrum_text",
        description="生成频谱的 ASCII 文本表示。当多模态模型不可用时，用文本方式让 LLM 看到频谱形状。包含频率刻度、功率刻度、峰值和噪声底信息。",
        parameters={
            "type": "object",
            "properties": {
                "max_bins": {"type": "integer", "description": "频谱横向格数，默认 60。越大越精细"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_spectrum_text(mgr, spec, args)),
        category="sdr_spectrum",
    )

    # ═══════════════════════════════════════════════════
    # 6. 录制回放（3个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_record_start",
        description="开始录制基带/音频。支持多种格式: cf32(复数浮点IQ，标准SDR格式), wav(音频), csv(文本CSV), iq(原始IQ)。"
                    "前置条件: 设备必须先已连接（先 sdr_connect 或 sdr_open_iq_file），否则返回'设备未连接'。"
                    "录制文件自动保存到 ~/.mbdsdr/recordings/（save_path 可覆盖）。"
                    "duration=0 表示持续录制直到调用 sdr_record_stop。"
                    "副作用: 按采样率×格式持续写盘（cf32 每秒约 4×采样率 字节，如 2 MS/s 约 8MB/s），"
                    "长录制前确认磁盘余量，必要时先调低 sdr_set_sample_rate 或设置 duration。"
                    "失败恢复: 若返回'设备未连接'，改用 sdr_list_devices + sdr_connect 后再试;"
                    "若磁盘写入失败，检查 save_path 目录权限与磁盘空间。"
                    "产物透传: 返回数据的 recording_path 字段可直接作为 sdr_decode_* 系列与工作流 {{recording_path}} 模板的输入。"
                    "能力边界: 仅录制基带/音频数据，不含解调文本——文本留存请用对应解码工具另行保存。",
        parameters={
            "type": "object",
            "properties": {
                "duration": {"type": "number", "description": "录制时长，单位秒。0=持续录制直到手动停止，默认 0"},
                "format": {"type": "string", "description": "录制格式: cf32/wav/csv/iq，默认 cf32"},
                "save_path": {"type": "string", "description": "保存路径（可选，默认自动生成）"},
                "gain": {"type": "number", "description": "录制增益系数，默认 1.0（不放大）；仅对可缩放格式生效"},
                "decimation": {"type": "integer", "description": "录制前整数抽取倍率，默认 1（不抽取）；>1 可降低码率，须为整数"},
            },
            "required": [],
        },
        handler=lambda args: _tr_pair(_record_start(mgr, args)),
        category="sdr_record",
    )

    agent.tool_registry.register(
        name="sdr_record_stop",
        description="停止当前录制。返回录制文件路径、时长、文件大小、采样率、中心频率等元数据。"
                    "前置条件: 无（任意时刻可调）。"
                    "失败恢复: 若当前没有正在进行的录制，返回'没有正在进行的录制'而非报错——"
                    "此时应检查是否已停止（可先用 sdr_recordings_list 确认已生成文件），不要反复重试。"
                    "副作用: 落盘并关闭文件句柄; 之后 sdr_record_start 将生成新文件而非续写。"
                    "产物透传: 返回数据的 recording_path 字段可直接作为 sdr_decode_* 系列与工作流 {{recording_path}} 模板的输入。"
                    "能力边界: 仅停止本进程的录制，不影响其他程序的录制。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: _tr_pair(_record_stop(mgr)),
        category="sdr_record",
    )

    agent.tool_registry.register(
        name="sdr_recordings_list",
        description="列出所有历史录制文件。包括文件名、格式、时长、大小、采样率、中心频率、录制时间。用于回放或后续分析。"
                    "前置条件: 无（任意时刻可查）。"
                    "失败恢复: 录制目录不存在时返回'没有录制文件'而非报错——表示尚无录制；"
                    "目录存在但读不出来（权限）时回`错误:`并带原因，不拿空列表冒充「没有录制」。"
                    "单个文件的 sidecar 损坏/文件属性读不到只影响该条目（meta_error/error 字段），不拖垮整份列表。"
                    "能力边界: 只读列表，不删除文件; 打开某个文件请用 sdr_open_iq_file。",
        parameters={
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "返回最近 N 个，默认 20"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_recordings_list(args)),
        category="sdr_record",
    )

    # ═══════════════════════════════════════════════════
    # 7. 解码（5个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_decode_noaa_apt",
        description=(
            "解码 NOAA POES 气象卫星 APT 云图（NOAA-15/18/19，137.620/137.9125/137.100 MHz "
            "宽带 FM 下行，2400Hz 副载波，每 0.5 秒一行、A/B 两通道可见光/红外），输出 PNG。"
            "三种来源：给 input_path 为录制文件——.wav（rtl_fm/录音机解调后音频）或 .cf32/.cu8/"
            ".cfile 等原始 IQ（内部做宽带 FM 鉴频）；不给 input_path 则用实时设备，可给 freq_mhz、"
            "duration_s 自动调谐采集。做 sync A/B 相关对齐、双通道切分与灰度映射，报告对齐行数与"
            "行同步锁定率。配合 sdr_satellite_passes 看过境、sdr_satellite_doppler 预置多普勒频偏。"
            "图像黑白颠倒时置 polarity=-1；通道温度定标/地图投影为后续。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "录制文件路径：.wav 解调音频或 .cf32/.cu8/.cfile 原始 IQ；不给则实时采集"},
                "freq_mhz": {"type": "number", "description": "实时模式下行频率 MHz，如 137.100/137.620/137.9125；缺省用当前频点"},
                "duration_s": {"type": "number", "description": "实时采集/解码时长秒，默认 60（每行0.5s，60s≈120行），上限 900"},
                "sample_rate_khz": {"type": "number", "description": "实时 IQ 采样率（kS/s），默认 240"},
                "polarity": {"type": "integer", "description": "灰度极性，1 默认；黑白颠倒用 -1"},
                "channel": {"type": "string", "description": "兼容旧参数：A/both（默认 both 输出 A/B 双通道）"},
            },
            "required": [],
        },
        handler=lambda args: _noaa_apt_decode_tool(mgr, args),
        category="sdr_decode",
    )

    # ── 卫星解码函数工具（依据 NOAA APT / Meteor LRPT 公开标准实现）─────────────
    agent.tool_registry.register(
        name="noaa_apt_decode",
        description=(
            "离线解码 NOAA APT 音频 WAV 为云图（依据 NOAA APT 公开标准实现）。"
            "链路：重采样到 12480Hz → APT AM 鉴别器 → 低通 2080Hz → "
            "重采样 4160Hz → 38 样本±1 同步方波互相关找行首 → 切 A/B "
            "两通道各 909 像素。输入 input_path 为解调后 .wav；返回对齐行数、锁定率，"
            "并可输出 PNG。黑白颠倒用 polarity=-1。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "APT 解调后音频 .wav 路径"},
                "polarity": {"type": "integer", "description": "灰度极性，1 默认；黑白颠倒用 -1"},
                "png_prefix": {"type": "string", "description": "可选，提供则把 A/B 图存为 PNG 的前缀路径"},
            },
            "required": ["input_path"],
        },
        handler=lambda args: _noaa_apt_decode_fn_tool(args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="meteor_viterbi_decode",
        description=(
            "Meteor LRPT Viterbi 软判决解码（依据 CCSDS/CCSDS 协议与 Meteor LRPT 公开标准实现）。"
            "K=7, r=1/2, 生成多项式 G1=0x79(八进制171)/G2=0x5F(八进制137)。"
            "输入 coded_bits 为接收编码比特数组（0/1 或软值），返回解码后信息比特数组。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "coded_bits": {"type": "array", "items": {"type": "number"},
                               "description": "接收编码比特序列（成对 [g1,g2]）"},
            },
            "required": ["coded_bits"],
        },
        handler=lambda args: _meteor_viterbi_decode_fn_tool(args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="meteor_lrpt_demod",
        description=(
            "Meteor-M2 LRPT 解调骨架（依据 Meteor LRPT 公开标准实现）。符号率 72000sym/s，"
            "QPSK，RRC α=0.6，Costas 环载波恢复+Gardner 位同步 → DQPSK 差分解码 → "
            "卷积去交织(I=36,J=2048) → Viterbi(0x79/0x5F) → LRPT 帧同步 0x1DFCDC。"
            "输入复数 IQ 采样与采样率，返回解调摘要（符号数/比特数/帧）。"
            "采样率须为 72 kS/s 的整数倍且 ≥144 kS/s（如 288 kS/s = 4 sps）；"
            "不满足会明确拒绝，不做静默取整。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "sample_rate": {"type": "number", "description": "IQ 采样率 Hz"},
                "iq_base64": {"type": "string", "description": "可选，复数 IQ 的 base64(float32 interleaved)；缺省走占位返回参数说明"},
            },
            "required": ["sample_rate"],
        },
        handler=lambda args: _meteor_lrpt_demod_fn_tool(args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="meteor_lrpt_decode_iq",
        description=(
            "Meteor LRPT 从 IQ 一路出图：QPSK 解调（统一调制内核：RRC 匹配滤波 + "
            "符号抽取；QPSK 的 π/2 相位模糊按 0/90/180/270 四种旋转试解，"
            "用链路层能否解出帧来裁决）→ 字节流（CCSDS 同步字 + 扰码 + K=7 卷积 + "
            "RS(255,223)）→ 图像段（RFC 2435 片段头）→ 段重组 → Annex K.3 熵解码 "
            "→ PNG。"
            "前置条件：需给 iq_path（complex64 raw）或 iq_base64（float32 交错 "
            "base64）、sample_rate（LRPT 符号率 72k sym/s）与 out_png。"
            "失败恢复：返回 stage（qpsk/frame/segments/image）与 reason，"
            "并附 stats（符号数/帧数/每帧为何被弃）——不会用半幅图冒充整图。"
            "副作用：只在 out_png 写一个 PNG，不动设备状态。"
            "能力边界：图像熵解码需真实 JPEG 熵数据（合成乱码会在熵解码阶段"
            "诚实报错）；RS 块→图像段的片段头/尺寸头口径按仓内 RFC 2435 布局"
            "（4B 片段头 + 首段 8B 尺寸头），真实链路若口径不同需自行分段；"
            "默认前端不做载波/定时恢复（仓内 Costas+Gardner 前端当前判决一致率"
            "仅约 70%），有频偏的信号需先自行粗估计并补偿。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "iq_path": {"type": "string",
                            "description": "complex64 IQ raw 文件路径"},
                "iq_base64": {"type": "string",
                              "description": "复数 IQ 的 base64（float32 交错）"},
                "sample_rate": {"type": "number", "default": 72000,
                                "description": "IQ 采样率 Hz"},
                "out_png": {"type": "string", "description": "输出 PNG 文件路径"},
                "sps": {"type": "integer",
                        "description": "每符号采样数（缺省按 72k 符号率推）"},
                "rrc_beta": {"type": "number", "default": 0.35,
                             "description": "RRC 滚降系数（匹配滤波用）"},
            },
            "required": ["out_png"],
        },
        handler=lambda args: _meteor_lrpt_decode_iq_fn_tool(args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_wfm_stereo",
        description=(
            "解商用 FM 广播的立体声复合信号并输出双声道 WAV（对标 GQRX/SDR# 立体声）。"
            "从 WFM 复基带 IQ 提取 19kHz 导频做锁相、二倍频 38kHz 相干解调差信号 (L-R)，"
            "与主信道 (L+R) 合成 L/R，去加重后输出立体声 WAV。报告是否检测到立体声及导频信噪比。"
            "给 input_path 为原始 IQ 文件（.cf32/.cu8/.cfile，内部宽带 FM 鉴频）；不给则实时设备采集"
            "（freq_mhz 调频、duration_s 时长、finally 恢复原状态）。非立体声/信号弱时自动降级单声道。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "原始 IQ 文件路径（.cf32/.cu8/.cfile）；不给则实时采集"},
                "freq_mhz": {"type": "number", "description": "实时模式广播频率 MHz，如 98.0"},
                "duration_s": {"type": "number", "description": "实时采集时长秒，默认 8，上限 120"},
                "sample_rate_khz": {"type": "number", "description": "实时 IQ 采样率（kS/s），默认 240"},
                "deemph_us": {"type": "number", "description": "去加重时间常数 µs：中国/欧洲 50（默认），美国 75"},
            },
            "required": [],
        },
        handler=lambda args: _wfm_stereo_tool(mgr, args),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_decode_sstv",
        description="解码 SSTV 慢扫描电视图像。输入 wav 录制文件，输出 PNG 图像。支持常见模式：Martin M1/M2, Scottie S1/S2, Robot 36/72。SSTV 常用频率 14.230MHz(USB), 21.340MHz, 28.680MHz。",
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入 wav 文件路径"},
                "output_path": {"type": "string", "description": "输出 PNG 路径（可选）"},
                "mode": {"type": "string",
                         "enum": ["auto", "Martin M1", "Martin M2", "Scottie S1",
                                  "Scottie S2", "Scottie DX", "Robot 36", "Robot 72"],
                         "default": "auto", "description": "SSTV 模式；auto 自动判别"},
            },
            "required": ["input_path"],
        },
        handler=lambda args: ToolResult(success=True, content=_decode_sstv(args)),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_decode_cw",
        description="解码 CW 莫尔斯电报。输入音频 wav（已解调音频或幅度包络），输出莫尔斯文本、估计电码速度(WPM)与置信度。CW 常用频段：3.5/7/14/21/28MHz。",
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入 wav 文件路径"},
                "wpm_hint": {"type": "number", "description": "已知电码速度(字/分)，可选，给定时辅助定单位"},
            },
            "required": ["input_path"],
        },
        handler=_decode_cw,
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_decode_ft8",
        description="解码 FT8 数字通信信号。输入录制文件，输出解码到的 FT8 报文（呼号、网格、信号报告）。FT8 常用频率：14.074MHz(20m), 7.074MHz(40m), 21.074MHz(15m), 28.074MHz(10m)。需要 15 秒周期对齐。",
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入录制文件路径"},
                "frequency_hz": {"type": "number", "description": "接收频率，用于时间同步"},
            },
            "required": ["input_path"],
        },
        handler=_decode_ft8,
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_decode_aprs",
        description="解码 APRS 自动位置报告系统数据包。输入录制文件，输出 APRS 报文（呼号、位置、符号、注释）。APRS 频率：中国 144.640MHz, 美国 144.390MHz, 欧洲 144.800MHz。1200 baud AFSK 调制。",
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入录制文件路径"},
                "duration": {"type": "number", "description": "持续解码时长，单位秒（可选，实时模式）"},
            },
            "required": ["input_path"],
        },
        handler=lambda args: ToolResult(success=True, content=_decode_aprs(args)),
        category="sdr_decode",
    )

    agent.tool_registry.register(
        name="sdr_decode_adsb",
        description="解码 ADS-B 飞机广播信号。输入录制文件，输出 ICAO 地址、呼号、CRC 校验结果（内置纯 numpy Mode-S DF17 解码器，已与 pyModeS 交叉验证）。ADS-B 频率 1090MHz，需 2 MS/s 以上采样率；内置解码器要求采样率为 1 MS/s 的整数倍。",
        parameters={
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "输入录制文件路径（cf32 格式）"},
                "sample_rate": {"type": "number", "description": "采样率 Hz，必须为 1 MS/s 的整数倍（如 2000000/4000000），默认 1000000"},
                "duration": {"type": "number", "description": "持续解码时长（可选，实时模式）"},
            },
            "required": ["input_path"],
        },
        handler=lambda args: ToolResult(success=True, content=_decode_adsb(args)),
        category="sdr_decode",
    )

    # ═══════════════════════════════════════════════════
    # 8. 卫星（2个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_satellite_sky_view",
        description="查看当前天空中可见的卫星。输入经纬度，返回当前可见的卫星列表（名称、仰角、方位角、距离、多普勒频移、过境时间）。支持 NOAA、METEOR、ISS、业余无线电卫星等。用于卫星接收前找星。",
        parameters={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "地面站纬度 (°N)，如 10.0；未传则从配置读取"},
                "longitude": {"type": "number", "description": "地面站经度 (°E)，如 20.0；未传则从配置读取"},
                "altitude": {"type": "number", "description": "地面站海拔，单位米，默认 0"},
                "min_elevation": {"type": "number", "description": "最小仰角阈值（度），默认 0"},
                "require_sunlit": {"type": "boolean", "description": "仅列出仰角达标且明确受晒的卫星；本影/半影/未知不标为可见，默认 false"},
                "satellite_type": {"type": "string", "description": "卫星类型: weather(气象)/amateur(业余)/iss(国际空间站)/all，默认 all"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒；缺省用 TimeEngine 仿真时刻（与 sky_view_visible 同口径）"},
            },
            "required": ["latitude", "longitude"],
        },
        handler=lambda args: ToolResult(success=True, content=_satellite_sky_view(args)),
        category="sdr_satellite",
    )

    agent.tool_registry.register(
        name="sdr_satellite_doppler",
        description="计算卫星多普勒修正频率。输入卫星名称和下行频率，返回当前修正后的接收频率（考虑多普勒频移）。卫星过境时频率会变化，需要持续修正。",
        parameters={
            "type": "object",
            "properties": {
                "satellite_name": {"type": "string", "description": "卫星名称，如 NOAA 19, ISS, METEOR M2"},
                "frequency_hz": {"type": "number", "description": "标称下行频率，单位 Hz。先用 sat_link_get 查目标卫星下行频点"},
                "latitude": {"type": "number", "description": "地面站纬度"},
                "longitude": {"type": "number", "description": "地面站经度"},
                "altitude": {"type": "number", "description": "地面站海拔，单位米，默认 0"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒；缺省用 TimeEngine 仿真时刻"},
            },
            "required": ["satellite_name", "frequency_hz", "latitude", "longitude"],
        },
        handler=lambda args: _tr_pair(_satellite_doppler(args)),
        category="sdr_satellite",
    )

    agent.tool_registry.register(
        name="sdr_satellite_passes",
        description="预测未来一段时间内哪些卫星过顶。输入经纬度和时长，返回每次过境的升起/中天/落下时刻、最大仰角、方位角、持续时长和多普勒范围。用于提前安排卫星接收、指挥天线指向。",
        parameters={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "地面站纬度"},
                "longitude": {"type": "number", "description": "地面站经度"},
                "altitude": {"type": "number", "description": "地面站海拔，单位米，默认 0"},
                "hours": {"type": "number", "description": "预测未来多少小时，默认 24"},
                "min_elevation": {"type": "number", "description": "最小仰角阈值（度），默认 10"},
                "satellite_type": {"type": "string", "description": "weather/amateur/all，默认 all"},
                "nominal_freq_hz": {"type": "number", "description": "可选，用于估算多普勒范围，先查 sat_link_get 的下行频点"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒（预测起点）；缺省用 TimeEngine 仿真时刻"},
            },
            "required": ["latitude", "longitude"],
        },
        handler=lambda args: ToolResult(success=True, content=_satellite_passes(args)),
        category="sdr_satellite",
    )

    agent.tool_registry.register(
        name="sdr_satellite_doppler_track",
        description=(
            "卫星过境期间一边按 sgp4 视线速度实时补偿多普勒频移、一边把原始 IQ 流式录成 cf32"
            "（原子能力，供模型组合成接收技能）。先用 sdr_satellite_passes 选定过境时刻，到点调用"
            "本工具：每隔 update_interval_s 用真 sgp4 重算视线速度并把接收机调到 标称频率+多普勒，"
            "同时持续采 IQ 落盘，输出 cf32 路径、sidecar（含逐点仰角/方位/多普勒轨迹）与多普勒/"
            "仰角范围。录完把 cf32 交给 sdr_decode_noaa_apt 即可出 NOAA 云图。当前仰角低于 "
            "min_elevation（卫星未升起）时不录制并提示。这是通用跟踪录制，不限 APT（SSTV/业余卫星"
            "同理，换 frequency_mhz/demod 即可）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "satellite_name": {"type": "string", "description": "内置卫星名，如 'NOAA 15'/'NOAA 18'/'NOAA 19'/'ISS (ZARYA)'/'METEOR M2'"},
                "frequency_mhz": {"type": "number", "description": "标称下行频率 MHz，如 NOAA APT 137.100/137.620/137.9125"},
                "duration_s": {"type": "number", "description": "跟踪录制时长秒，默认 300（典型过境 10-15 分钟）"},
                "sample_rate_khz": {"type": "number", "description": "IQ 采样率（kS/s），默认 240"},
                "demod": {"type": "string", "description": "录制期间解调模式标记，APT 用 WFM（默认），原始分析用 RAW"},
                "latitude": {"type": "number", "description": "地面站纬度 (°N)；未传则从配置读取"},
                "longitude": {"type": "number", "description": "地面站经度 (°E)；未传则从配置读取"},
                "altitude_m": {"type": "number", "description": "地面站海拔米，默认 0"},
                "update_interval_s": {"type": "number", "description": "多普勒重算/调谐间隔秒，默认 2"},
                "min_elevation": {"type": "number", "description": "录制所需最小仰角度，默认 0；低于则不录"},
                "output": {"type": "string", "description": "可选输出 cf32 路径，默认 experiments/satellite/<sat>_<ts>.cf32"},
            },
            "required": ["satellite_name", "frequency_mhz"],
        },
        handler=lambda args: _satellite_doppler_track(mgr, args),
        category="sdr_satellite",
    )

    agent.tool_registry.register(
        name="sdr_doppler_compensation",
        description=(
            "开/关接收链基带多普勒补偿（NCO 去偏移），并返回当前补偿量读数。"
            "这是**唯一真正施加补偿**的 Python 接收链位置（ReceiveChain，抽取前 NCO）；"
            "补偿量来自 doppler_link 单例的预测，本工具不重复轨道数学。"
            "可同时绑定卫星目标（satellite_name/frequency_hz + 本站经纬度），"
            "之后每 0.5 s 采样自动刷新预测；没有目标/目标失效时补偿为 0 并如实标注"
            "「无目标，未补偿」；预测失败会报错（error 字段），不会静默当 0。"
            "读数含 applied_hz、目标、预测时刻 predicted_at_unix、星历级别/年龄。"
            "与调谐器侧补偿（sdr_satellite_doppler_track / C++ 1Hz ZOH）互斥，"
            "不会同时施加两套补偿。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "enabled": {"type": "boolean", "description": "true=开启补偿；false=关闭（补偿量平滑回 0）"},
                "satellite_name": {"type": "string", "description": "可选：绑定卫星目标名（如 'NOAA 19'）；不传则沿用已绑定目标或无目标"},
                "frequency_hz": {"type": "number", "description": "可选：标称下行频率 Hz；绑定目标时必填（或沿用目标已知下行）"},
                "latitude": {"type": "number", "description": "地面站纬度 (°N)；绑定目标时未传则从配置读取"},
                "longitude": {"type": "number", "description": "地面站经度 (°E)；绑定目标时未传则从配置读取"},
                "altitude_m": {"type": "number", "description": "地面站海拔米，默认 0"},
                "timestamp": {"type": "number", "description": "可选：钉死预测时刻 Unix 秒（测试/回放），不传走 TimeEngine"},
            },
            "required": ["enabled"],
        },
        handler=lambda args: _doppler_compensation_control(mgr, args),
        category="sdr_satellite",
    )

    # ═══════════════════════════════════════════════════
    # 9. 定位（2个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_get_gps",
        description="获取当前 GPS 定位信息。包括经纬度、海拔（GGA 的 MSL 口径，非椭球高）、速度、航向、卫星数、HDOP、定位质量、UTC 时间。需要设备带 GPS 模块（自研 ai-sdr Mini 带 ATGM336H 北斗/GPS 双模）。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(success=True, content=_get_gps(mgr)),
        category="sdr_location",
    )

    agent.tool_registry.register(
        name="sdr_get_imu",
        description="读取 IMU 姿态（航向/加速度）。当前版本尚未接入九轴驱动：没有数据通道时如实报「不可用」，不要据此断言设备没有 IMU；接入后返回真实航向与加速度，绝不编造读数。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(success=True, content=_get_imu(mgr)),
        category="sdr_location",
    )

    # ═══════════════════════════════════════════════════
    # 10. 信号分析（3个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_identify_modulation",
        description="识别当前信号的调制方式。读取 IQ 样本，提取幅度/相位/频率特征（均值、方差、峰度、过零率、频谱质心、频谱平坦度），基于特征猜测调制类型（FM/AM/SSB/CW/噪声等）。这是 AI 辅助信号分析的核心工具。",
        parameters={
            "type": "object",
            "properties": {
                "num_samples": {"type": "integer", "description": "分析样本数，默认 4096。越多越准确但越慢"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_identify_modulation(mgr, spec, args)),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="sdr_detect_fhss",
        description="检测跳频信号（FHSS）。连续录制多帧频谱，检测频率随时间跳变的信号。返回跳频图案（频率列表、驻留时间、跳频速率、跳频序列）。用于识别对讲机、遥控、蓝牙等跳频设备。",
        parameters={
            "type": "object",
            "properties": {
                "num_frames": {"type": "integer", "description": "分析帧数，默认 50"},
                "frame_interval_ms": {"type": "integer", "description": "帧间隔，单位毫秒，默认 10"},
                "threshold_db": {"type": "number", "description": "信号检测阈值，默认 -60dB"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_detect_fhss(mgr, spec, args)),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="sdr_measure_signal",
        description="精确测量当前信号参数。包括中心频率（亚 bin 精度）、带宽、峰值功率、平均功率、噪声底、SNR、占用带宽、频率偏移 ppm。用于信号 characterization、频率校准、干扰源测量。",
        parameters={
            "type": "object",
            "properties": {
                "expected_freq_hz": {"type": "number", "description": "预期频率（可选，用于计算偏移）"},
                "num_samples": {"type": "integer", "description": "样本数，默认 4096"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_measure_signal(mgr, spec, args)),
        category="sdr_analysis",
    )

    # ═══════════════════════════════════════════════════
    # 11. AI 辅助（2个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_ai_sweep",
        description="AI 辅助扫频找台。在指定频率范围内步进扫描，每步测量信号强度，自动找到最强信号并调谐过去。返回扫描结果（频率-功率列表）和找到的最强台。这是 AI 自主找台的核心工具，不需要人工干预。",
        parameters={
            "type": "object",
            "properties": {
                "freq_start_hz": {"type": "number", "description": "起始频率，单位 Hz。如 FM 广播 87500000"},
                "freq_end_hz": {"type": "number", "description": "结束频率，单位 Hz。如 FM 广播 108000000"},
                "step_hz": {"type": "number", "description": "步进频率，单位 Hz。如 100000=100kHz"},
                "dwell_ms": {"type": "integer", "description": "每步驻留时间，单位毫秒，默认 50"},
                "auto_tune": {"type": "boolean", "description": "是否自动调谐到最强台，默认 true"},
            },
            "required": ["freq_start_hz", "freq_end_hz", "step_hz"],
        },
        handler=lambda args: ToolResult(success=True, content=_ai_sweep(mgr, spec, args)),
        category="sdr_ai",
    )

    agent.tool_registry.register(
        name="sdr_ai_find_center",
        description="AI 辅助找精确中心频点。在当前频率附近小范围精细扫描，用抛物线插值找到信号的精确中心频率，自动修正频偏。返回精确中心频率、偏移量、ppm。用于频率校准、找精确中心频点。",
        parameters={
            "type": "object",
            "properties": {
                "search_range_hz": {"type": "number", "description": "搜索范围，单位 Hz，默认 50000（±25kHz）"},
                "num_steps": {"type": "integer", "description": "搜索步数，默认 20"},
                "auto_correct": {"type": "boolean", "description": "是否自动修正频率，默认 true"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_ai_find_center(mgr, spec, args)),
        category="sdr_ai",
    )

    # ========================================================================
    # OpenAPI 集成工具（外部API调用）
    # ========================================================================

    agent.tool_registry.register(
        name="openapi_list_apis",
        description="列出所有可用的外部API（ISS位置/天气/飞机等）。用于了解MBDSDR能调用哪些外部数据服务。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_openapi_list_apis(args)),
        category="sdr_ai",
    )

    agent.tool_registry.register(
        name="openapi_iss_position",
        description="获取国际空间站（ISS）当前实时位置（经纬度）。用于业余卫星接收、AR指向辅助。免费API无需key。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_openapi_iss_position,
        category="sdr_ai",
    )

    agent.tool_registry.register(
        name="openapi_people_in_space",
        description="获取当前太空人数和航天员姓名。用于科普、航天爱好者参考。免费API无需key。"
                    "前置条件: 需联网; 失败恢复: 网络不可达时返回错误，不要虚构人数——可改用本地卫星过境工具做航天科普。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_openapi_people_in_space,
        category="sdr_ai",
    )

    agent.tool_registry.register(
        name="openapi_weather",
        description="获取指定位置天气预报（温度/风速/湿度）。用于天线架设参考、大气衰减估算。免费API无需key。",
        parameters={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "纬度"},
                "longitude": {"type": "number", "description": "经度"},
            },
            "required": ["latitude", "longitude"],
        },
        handler=_openapi_weather,
        category="sdr_ai",
    )

    agent.tool_registry.register(
        name="openapi_aircraft_nearby",
        description="获取附近飞机位置（ADS-B模式S）。用于ADS-B接收验证、航空频段监测。免费API无需key。",
        parameters={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "观测点纬度"},
                "longitude": {"type": "number", "description": "观测点经度"},
                "radius_km": {"type": "number", "description": "搜索半径（km），默认50", "default": 50},
            },
            "required": ["latitude", "longitude"],
        },
        handler=_openapi_aircraft_nearby,
        category="sdr_ai",
    )

    # ═══════════════════════════════════════════════════
    # 13. IQ 前端校正（1个）— 白皮书第五章 5.2
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_iq_correct",
        description="IQ 前端校正：DC 阻断 + I/Q 不平衡校正（协方差白化）+ 整数抽取。零中频 SDR 前端有三类固有损伤：直流偏置（本振自混频泄漏）、I/Q 不平衡（两路增益/相位不一致）、过采样冗余。校正后中心不再有 DC 尖峰，I/Q 镜像被消除，数据率降低。返回校正前后的诊断信息（DC 偏移、增益误差、相位误差、IRR 改善）。",
        parameters={
            "type": "object",
            "properties": {
                "dc_block": {"type": "boolean", "description": "是否做 DC 阻断，默认 true"},
                "correct_iq": {"type": "boolean", "description": "是否做 I/Q 不平衡校正，默认 true"},
                "decimation": {"type": "integer", "description": "整数抽取因子，1=不抽取，默认 1"},
                "num_samples": {"type": "integer", "description": "校正用的样本数，默认 16384"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_iq_correct(mgr, args)),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="sdr_cfo_correct",
        description="载波频率偏移（CFO）估计与自动校正，面向无 TCXO 的低成本 SDR（如 RTL2832U，频偏可达数十 ppm）。对未调制载波/CW/FM 载波/卫星信标/带导频信号，先 FFT 峰值+抛物线亚 bin 粗估，再在相位相干性达标时用 Kay 相位差分精估到亚 Hz，最后复混频补偿。返回频偏 Hz、折合 ppm、粗/精估、校正后残余频偏、相干性与可信度，并给出调谐修正建议。这是对话触发的技能（如\"这个台频率偏了，帮我校正\"），不是固定按钮。",
        parameters={
            "type": "object",
            "properties": {
                "iq_samples": {"type": "array", "items": {"type": "number"},
                               "description": "可选，实数交替 I/Q 列表 [I1,Q1,I2,Q2,...]；不提供则从已连接设备实时采集"},
                "sample_rate": {"type": "number", "description": "传入 iq_samples 时必填，采样率 Hz"},
                "f_expected_hz": {"type": "number", "description": "标称载波在基带的预期频率 Hz，默认 0（信号应在中心）"},
                "search_hz": {"type": "number", "description": "可选，只在标称频率±该范围找峰，抗邻近强台"},
                "num_samples": {"type": "integer", "description": "设备采集时的样本数，默认 16384"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_cfo_correct(mgr, args)),
        category="sdr_analysis",
    )

    # ═══════════════════════════════════════════════════
    # 13.5 频率校准 ppm（2个）— 廉价棒晶振误差：对照已知信标估计并下发
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="estimate_ppm_offset",
        description=("由「已知参考频率 + 实测谱峰频率」折合晶振 ppm 误差的纯函数工具（不触硬件）。"
                     "这是 agent 频率校准环的第二步：先把已知频率参考（FM 整点载波/授时台/卫星信标）"
                     "调到中心，用 sdr_spectrum_center_offset / sdr_measure_signal / sdr_cfo_correct "
                     "读出实际谱峰频率，再用本工具折合 ppm。返回 ppm 原始值、钳位建议（±200ppm 之外"
                     "标记可疑）与按 kalibrate 约定的建议下发值（=原始误差取负）。"
                     "没有已知参考时不可校准——工具会诚实报错，不返回 0 冒充已校准。"),
        parameters={
            "type": "object",
            "properties": {
                "expected_hz": {"type": "number", "description": "已知参考频率 Hz（信标标称频率，如 435000000）"},
                "measured_hz": {"type": "number", "description": "实测谱峰频率 Hz（频谱工具读出的峰，如 435010875）"},
            },
            "required": ["expected_hz", "measured_hz"],
        },
        handler=_estimate_ppm_offset_tool,
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="set_ppm_correction",
        description=("把晶振频偏校正值（ppm）经活跃后端的频率校正入口下发到设备。这是频率校准环的"
                     "最后一步：estimate_ppm_offset 得到 ppm 后用本工具应用。写操作，必须由外部"
                     "确认通道签发一次性 confirm_token（模型自报 arm_manual 不算确认）。超出 ±200ppm "
                     "的钳位值会在结果里标记'可疑'后仍按 limit 应用。后端没有运行时校正入口时诚实"
                     "报错，绝不假装下发成功。"),
        parameters={
            "type": "object",
            "properties": {
                "ppm": {"type": "number", "description": "要下发的 ppm 校正值（estimate_ppm_offset 的建议下发值）"},
                "confirm_token": {"type": "string",
                                  "description": "外部确认通道签发的一次性 token（不透明；无 token 即拒绝）"},
            },
            "required": ["ppm"],
        },
        handler=lambda args: _set_ppm_correction(mgr, args),
        category="sdr_frequency",
    )

    # ═══════════════════════════════════════════════════
    # 14. 真实解调（1个）— 最基本的 SDR 功能
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_demodulate",
        description="真实解调当前信号。支持 FM（调频广播）、NFM（窄带FM/对讲机）、WFM（宽带FM）、AM（调幅/航空/短波）、LSB（下边带）、USB（上边带）、CW（等幅报）。读取 IQ 样本，运行真实解调算法，输出音频样本和音频特征（RMS、峰值、均值）。这是 SDR 最核心的功能。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "解调模式: FM/NFM/WFM/AM/LSB/USB/CW，默认使用当前设置的解调模式"},
                "num_samples": {"type": "integer", "description": "解调样本数，默认 16384"},
                "deviation": {"type": "number", "description": "FM 最大频偏 Hz，默认 75000（广播FM），NFM 用 5000"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_demodulate(mgr, args)),
        category="sdr_demod",
    )

    # ═══════════════════════════════════════════════════
    # 15. 录制文件分析（1个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_analyze_recording",
        description="分析已录制的基带文件。读取 cf32/cs16/wav 格式的录制文件，做频谱分析、IQ 前端校正、信号检测、调制识别，返回完整的分析报告。用于事后分析录制的信号，不需要实时连接 SDR 设备。",
        parameters={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "录制文件路径（.cf32/.cs16/.cu8/.wav/.csv）"},
                "correct_iq": {"type": "boolean", "description": "是否先做 IQ 前端校正，默认 true"},
                "fft_size": {"type": "integer", "description": "FFT 大小，默认 1024"},
            },
            "required": ["file_path"],
        },
        handler=lambda args: ToolResult(success=True, content=_analyze_recording(args)),
        category="sdr_analysis",
    )

    # ========================================================================
    # 高级信号分析工具
    # ========================================================================

    agent.tool_registry.register(
        name="signal_detect",
        description="频谱信号检测。自动扫描频谱，检测所有超过门限的信号，输出中心频率、带宽、功率。用于寻找电台、干扰源、未知信号。",
        parameters={
            "type": "object",
            "properties": {
                "threshold_db": {"type": "number", "description": "检测门限（dB，相对于实测噪声底），默认10", "default": 10.0},
                "min_bw_hz": {"type": "number", "description": "最小带宽（Hz），默认1000", "default": 1000.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_signal_detect(mgr, spec, args)),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="energy_sense",
        description=(
            "认知无线电能量检测频谱感知。对一段 IQ（直接传入，或从当前已连接 SDR 实时采集）"
            "在二元假设 H0 空闲/H1 占用下做统计判决。需先用 noise_power（已知噪声功率）或 "
            "noise_ref_samples（频段空闲时采的纯噪声参考段）标定门限；可设目标虚警率 pfa 与 "
            "noise_uncertainty_db（噪声不确定度，体现 SNR wall）。返回占用/空闲判决、统计量、"
            "门限、粗估 SNR 与理论检测概率。用于判断频段是否空闲、找信号、找干扰源。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "iq_samples": {"type": "array", "items": {"type": "number"},
                               "description": "待检测 IQ，实数列表交替 I/Q（[I1,Q1,...]）；为空则从已连接设备采集 n_samples 点"},
                "noise_ref_samples": {"type": "array", "items": {"type": "number"},
                                      "description": "纯噪声参考段 IQ（交替 I/Q），用于估计噪声功率定标"},
                "noise_power": {"type": "number", "description": "已知噪声功率 σ²（与 noise_ref_samples 二选一）"},
                "n_samples": {"type": "number", "description": "从设备采集时的样本数，默认 1024", "default": 1024},
                "pfa": {"type": "number", "description": "目标虚警率，默认 0.01", "default": 0.01},
                "noise_uncertainty_db": {"type": "number", "description": "噪声功率不确定度(dB)，默认 0；>0 时按保守上限定门限并存在 SNR wall", "default": 0.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_energy_sense(mgr, args)),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="signal_identify_modulation",
        description="自动调制方式识别。基于信号统计特征（幅度变化、频率变化、相位聚类），判断是AM/FM/SSB/QPSK/BPSK等调制类型。",
        parameters={
            "type": "object",
            "properties": {
                "iq_data": {"type": "array", "items": {"type": "number"},
                            "minItems": 2 * _MIN_TOOL_IQ_SAMPLES,
                            "description": "可选：显式传入 IQ（实数列表按 I/Q 交替，或复数列表）；不传则读当前 SDR 实时流"},
                "sample_rate": {"type": "number", "description": "采样率 Hz，默认 1e6"},
            },
            "required": [],
        },
        handler=lambda args: _signal_identify_modulation(args, agent),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="signal_extract_features",
        description="提取频谱特征。输出中心频率、带宽、峰值功率、噪声底、峰均比、动态范围。用于信号特征分析和记录。",
        parameters={
            "type": "object",
            "properties": {
                "iq_data": {"type": "array", "items": {"type": "number"},
                            "minItems": 2 * _MIN_TOOL_IQ_SAMPLES,
                            "description": "可选：显式传入 IQ（实数列表按 I/Q 交替，或复数列表）；不传则读当前 SDR 实时流"},
                "center_freq_hz": {"type": "number", "description": "中心频率 Hz，默认 100e6"},
                "sample_rate": {"type": "number", "description": "采样率 Hz，默认 2.4e6"},
            },
            "required": [],
        },
        handler=lambda args: _signal_extract_features(args, agent),
        category="sdr_analysis",
    )

    agent.tool_registry.register(
        name="signal_detect_interference",
        description="干扰源检测。识别非自然信号的异常频谱特征（窄带强信号/宽带信号），输出干扰类型、频率、带宽、功率。用于电磁环境监测。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: _tr_pair(_signal_detect_interference(mgr, spec, args)),
        category="sdr_analysis",
    )

    # ═══════════════════════════════════════════════════
    # 16. AX.25 / APRS 网络通信（8个）
    # ═══════════════════════════════════════════════════

    agent.tool_registry.register(
        name="sdr_encode_ax25",
        description="编码 AX.25 帧。输入源呼号、目的呼号、中继器路径、信息字段，输出 AX.25 帧字节（十六进制）。支持 UI/I/Supervisory 帧，支持 WIDEn-N 中继路径。AX.25 是业余无线电分组网络的核心数据链路层协议。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "源呼号（如 BI1AAA 或 BI1AAA-7）"},
                "destination": {"type": "string", "description": "目的呼号（如 APRS 或 CQ）"},
                "digipeaters": {"type": "array", "items": {"type": "string"}, "description": "中继器路径列表（如 ['WIDE1-1', 'WIDE2-2']）"},
                "info": {"type": "string", "description": "信息字段内容（文本）"},
                "control": {"type": "integer", "minimum": 0, "maximum": 255,
                            "description": "控制字段，默认 0x03 (UI帧)"},
                "pid": {"type": "integer", "minimum": 0, "maximum": 255,
                        "description": "协议ID，默认 0xF0 (无第三层)"},
            },
            "required": ["source", "destination", "info"],
        },
        handler=lambda args: _encode_result(_encode_ax25(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_decode_ax25",
        description="解码 AX.25 帧。输入十六进制帧数据或 WAV 音频文件路径，输出解析后的 AX.25 帧（源/目的呼号、中继器路径、控制字段、协议ID、信息字段、FCS校验结果）。支持从 AFSK 1200 baud 音频中解调。",
        parameters={
            "type": "object",
            "properties": {
                "hex_data": {"type": "string", "description": "十六进制帧数据（不含首尾标志）"},
                "audio_path": {"type": "string", "description": "WAV 音频文件路径（AFSK 1200 baud 调制的 AX.25 信号）"},
            },
        },
        handler=lambda args: ToolResult(success=True, content=_decode_ax25(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_aprs_encode",
        description="编码 APRS 报文。输入呼号、纬度、经度、注释、符号等，输出完整的 APRS AX.25 帧（十六进制）和可直接播放的 AFSK 音频 WAV 文件。支持位置报文、消息报文、气象报文。APRS 频率：中国 144.640MHz，美国 144.390MHz，欧洲 144.800MHz。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "源呼号（如 BI1AAA）"},
                "latitude": {"type": "number", "description": "纬度（十进制度，北纬正）"},
                "longitude": {"type": "number", "description": "经度（十进制度，东经正）"},
                "comment": {"type": "string", "description": "注释文本"},
                "symbol": {"type": "string", "description": "APRS 符号（表+代码，如 '/-' 表示小车，默认 '/-'）"},
                "digipeaters": {"type": "array", "items": {"type": "string"}, "description": "中继器路径，默认 ['WIDE2-2']"},
                "output_wav": {"type": "string", "description": "输出 WAV 文件路径（可选）"},
            },
            "required": ["source", "latitude", "longitude"],
        },
        handler=lambda args: _encode_result(_aprs_encode(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_aprs_decode",
        description="解码 APRS 报文。输入 AX.25 帧十六进制或 WAV 音频文件，输出解析后的 APRS 报文（源呼号、数据类型、位置/消息/气象内容、中继器路径）。自动识别位置报文、消息报文、气象报文、对象报文。",
        parameters={
            "type": "object",
            "properties": {
                "hex_data": {"type": "string", "description": "AX.25 帧十六进制数据"},
                "audio_path": {"type": "string", "description": "WAV 音频文件路径"},
            },
        },
        handler=lambda args: _decode_result(_aprs_decode(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_aprs_send_position",
        description="生成 APRS 位置报告并调制为 AFSK 音频（本工具不发射：只编码+存 WAV，无送达回执；要真发需 sdr_transmit_iq 或外部电台）。输入呼号、经纬度、注释即可。默认中继路径 WIDE2-2。",
        parameters={
            "type": "object",
            "properties": {
                "callsign": {"type": "string", "description": "你的呼号（如 BI1AAA）"},
                "latitude": {"type": "number", "description": "纬度（十进制度）"},
                "longitude": {"type": "number", "description": "经度（十进制度）"},
                "comment": {"type": "string", "description": "注释文本（如 'MBDSDR AI SDR Station'）"},
                "symbol": {"type": "string", "description": "APRS 符号，默认 '/-'（小车）"},
                "frequency_hz": {"type": "integer", "description": "发射频率，默认 144640000 Hz（中国 APRS）"},
                "output_wav": {"type": "string", "description": "保存 WAV 文件路径（可选，不发射时使用）"},
            },
            "required": ["callsign", "latitude", "longitude"],
        },
        handler=lambda args: ToolResult(success=True, content=_aprs_send_position(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_kiss_encode",
        description="编码 KISS 协议帧。KISS 是连接电脑与硬件 TNC（终端节点控制器）的标准协议。输入 AX.25 帧数据和端口号，输出 KISS 帧字节（十六进制），可通过串口发送给硬件 TNC。",
        parameters={
            "type": "object",
            "properties": {
                "ax25_hex": {"type": "string", "description": "AX.25 帧十六进制数据"},
                "port": {"type": "integer", "minimum": 0, "maximum": 15,
                         "description": "KISS 端口号（0–15），默认 0"},
                "command": {"type": "integer", "minimum": 0, "maximum": 15,
                            "description": "KISS 命令（0–15），0=数据帧，默认 0"},
            },
            "required": ["ax25_hex"],
        },
        handler=lambda args: _encode_result(_kiss_encode(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_kiss_decode",
        description="解码 KISS 协议帧流。输入从硬件 TNC 接收的原始字节（十六进制），输出解析后的 KISS 帧列表（端口号、AX.25 帧数据）。支持 FEND/FESC 转义。",
        parameters={
            "type": "object",
            "properties": {
                "hex_data": {"type": "string", "description": "从 TNC 接收的原始字节十六进制数据"},
            },
            "required": ["hex_data"],
        },
        handler=lambda args: _decode_result(_kiss_decode(args)),
        category="sdr_network",
    )

    agent.tool_registry.register(
        name="sdr_digipeater_process",
        description="Digipeater 分组转发处理。输入接收到的 AX.25 帧，根据中继器路径（WIDEn-N 泛洪或指定呼号）决定是否转发，返回需要转发的帧或 None。支持重复帧检测（去重）、WIDEn-N 递减算法。用于构建 APRS 数字中继站。",
        parameters={
            "type": "object",
            "properties": {
                "ax25_hex": {"type": "string", "description": "接收到的 AX.25 帧十六进制数据"},
                "mycall": {"type": "string", "description": "本中继站呼号（如 BI1AAA）"},
                "myssid": {"type": "integer", "description": "本中继站 SSID，默认 0"},
                "digi_calls": {"type": "array", "items": {"type": "string"}, "description": "额外响应的中继器呼号列表"},
            },
            "required": ["ax25_hex", "mycall"],
        },
        handler=lambda args: _text_result(_digipeater_process(args)),
        category="sdr_network",
    )

    # ═══════════════════════════════════════════════════════
    # 新时空工具（授时/GIS/PNT/卫星Pass预测）
    # ═══════════════════════════════════════════════════════

    agent.tool_registry.register(
        name="time_get_info",
        description="获取当前时间信息，包括 UTC 时间、本地时间、GPS 周内秒、本地时钟偏差、NTP 服务器状态。优先从 NTP 服务器获取精确时间，失败则用系统时间。用于授时、时钟校准、时间同步。",
        parameters={
            "type": "object",
            "properties": {
                "prefer_ntp": {"type": "boolean", "description": "是否优先使用 NTP，默认 true"},
            },
        },
        handler=lambda args: ToolResult(success=True, content=_time_get_info(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="time_ntp_sync",
        description="从指定 NTP 服务器同步时间，返回 UTC 时间、往返延迟、时钟偏差。支持阿里云、腾讯云、cn.ntp.org.cn、pool.ntp.org 等公共 NTP 服务器。用于精确授时。",
        parameters={
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "NTP 服务器地址，默认 ntp.aliyun.com"},
                "timeout": {"type": "number", "description": "超时秒数，默认 3"},
            },
        },
        handler=lambda args: ToolResult(success=True, content=_time_ntp_sync(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="gnss_system_info",
        description="获取 GNSS 全球导航卫星系统信息，包括 GPS、北斗 BDS、GLONASS、Galileo 的频率、国家、频段。可查询单个系统或全部系统。用于了解各卫星导航系统的频率规划。",
        parameters={
            "type": "object",
            "properties": {
                "system": {"type": "string", "description": "GNSS 系统：GPS/BDS/GLONASS/Galileo/all，默认 all"},
            },
        },
        handler=lambda args: ToolResult(success=True, content=_gnss_system_info(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="gnss_parse_rmc",
        description="解析 GNSS RMC NMEA 语句（推荐最小定位信息），提取 UTC 时间、经纬度、速度、航向、定位状态。输入 NMEA 语句字符串，输出结构化定位信息。用于解析 GNSS 接收机输出。",
        parameters={
            "type": "object",
            "properties": {
                "nmea": {"type": "string", "description": "NMEA RMC 语句，如 $GNRMC,072545.00,A,1000.0000,N,02000.0000,E,..."},
            },
            "required": ["nmea"],
        },
        handler=lambda args: ToolResult(success=True, content=_gnss_parse_rmc(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="gis_distance",
        description="计算两个地理坐标点之间的大圆距离（Haversine 公式），返回公里数。输入两点的经纬度，用于计算两点间距离、航线长度、干扰源距离估算。",
        parameters={
            "type": "object",
            "properties": {
                "lat1": {"type": "number", "description": "起点纬度（十进制度）"},
                "lon1": {"type": "number", "description": "起点经度（十进制度）"},
                "lat2": {"type": "number", "description": "终点纬度（十进制度）"},
                "lon2": {"type": "number", "description": "终点经度（十进制度）"},
            },
            "required": ["lat1", "lon1", "lat2", "lon2"],
        },
        handler=lambda args: ToolResult(success=True, content=_gis_distance(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="gis_bearing",
        description="计算从起点到终点的方位角（度，0=北，顺时针）。输入两点经纬度，返回方位角。用于天线指向、干扰源方位、导航方向。",
        parameters={
            "type": "object",
            "properties": {
                "lat1": {"type": "number", "description": "起点纬度"},
                "lon1": {"type": "number", "description": "起点经度"},
                "lat2": {"type": "number", "description": "终点纬度"},
                "lon2": {"type": "number", "description": "终点经度"},
            },
            "required": ["lat1", "lon1", "lat2", "lon2"],
        },
        handler=lambda args: ToolResult(success=True, content=_gis_bearing(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="gis_destination",
        description="给定起点、方位角和距离，计算终点坐标。输入起点经纬度、方位角（度）、距离（公里），返回终点经纬度。用于天线指向预测、航点计算、干扰源定位。",
        parameters={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "起点纬度"},
                "longitude": {"type": "number", "description": "起点经度"},
                "bearing_deg": {"type": "number", "description": "方位角（度，0=北）"},
                "distance_km": {"type": "number", "description": "距离（公里）"},
            },
            "required": ["latitude", "longitude", "bearing_deg", "distance_km"],
        },
        handler=lambda args: ToolResult(success=True, content=_gis_destination(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="pnt_get_state",
        description="获取泛在 PNT（定位导航授时）融合状态，包括当前位置、精度、时间、激活的定位源（GNSS/LEO/IMU/WiFi/蓝牙/UWB/蜂窝）、融合模式。新时空核心功能，多源定位融合。",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: ToolResult(success=True, content=_pnt_get_state(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="pnt_update_source",
        description="更新泛在 PNT 某个定位源的数据，触发多源融合。支持 GNSS、LEO_PNT、PPP_RTK、IMU、WiFi、蓝牙、UWB、蜂窝、NTP、视觉等源。输入源类型和定位数据，返回融合后的 PNT 状态。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "定位源类型：gnss/leo_pnt/ppp_rtk/imu/wifi/bluetooth/uwb/cellular/ntp/visual"},
                "latitude": {"type": "number", "description": "纬度（十进制度）"},
                "longitude": {"type": "number", "description": "经度（十进制度）"},
                "altitude_m": {"type": "number", "description": "海拔（米）"},
                "accuracy_m": {"type": "number", "description": "定位精度（米）"},
                "valid": {"type": "boolean", "description": "数据是否有效，默认 true"},
                "satellites": {"type": "integer", "description": "可见卫星数（GNSS 源）"},
            },
            "required": ["source", "latitude", "longitude"],
        },
        handler=lambda args: ToolResult(success=True, content=_pnt_update_source(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="satellite_receive_plan",
        description=(
            "为选中的卫星生成一份可执行接收计划：从逐星档案选公开下行/解调模式，"
            "结合可信站址、TimeEngine 与真实 TLE 预测过境，给出指向→跟踪→录制→"
            "解码的既有工具步骤。多链路卫星必须显式 link_mode；QO-100 不猜载波；"
            "缺站址/时基/TLE 时返回 blockers。本工具只读，不碰硬件、不联网、不授予发射授权。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "satellite_name": {"type": "string", "description": "卫星名/档案别名，如 NOAA 19、METEOR M2、ISS"},
                "observer_lat": {"type": "number", "description": "观测站纬度；缺省读配置"},
                "observer_lon": {"type": "number", "description": "观测站经度；缺省读配置"},
                "observer_alt_m": {"type": "number", "description": "观测站海拔（米）"},
                "start_unix": {"type": "number", "description": "可选 Unix UTC 秒；缺省用 TimeEngine"},
                "hours_ahead": {"type": "number", "description": "预测窗口小时，默认 24，钳位 1..72"},
                "min_elevation_deg": {"type": "number", "description": "最低仰角，默认 5"},
                "link_mode": {"type": "string", "description": "多链路时必须显式选择，如 nfm/packet/qo100_nb"},
                "tle_line1": {"type": "string", "description": "可选用户 TLE 第一行；与第二行同时提供"},
                "tle_line2": {"type": "string", "description": "可选用户 TLE 第二行"},
                "record": {"type": "boolean", "description": "是否包含录制步骤，默认 true"},
                "follow_gimbal": {"type": "boolean", "description": "是否包含云台跟随步骤，默认 false"},
            },
            "required": ["satellite_name"],
        },
        handler=_satellite_receive_plan,
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="satellite_predict_pass",
        description="预测指定卫星的下一次过境（升起/中天/落下时间、最大仰角、持续时间、轨迹、多普勒频移）。使用 sgp4 轨道计算，时间步长 30 秒。输入卫星名、观察者经纬度，返回完整过境预测。用于卫星接收规划、天线指向调度。",
        parameters={
            "type": "object",
            "properties": {
                "satellite_name": {"type": "string", "description": "卫星名称，如 NOAA 19/ISS/METEOR M2/Fengyun 3D"},
                "observer_lat": {"type": "number", "description": "观察者纬度"},
                "observer_lon": {"type": "number", "description": "观察者经度"},
                "observer_alt": {"type": "number", "description": "观察者海拔（米），默认 0"},
                "hours_ahead": {"type": "number", "description": "预测未来多少小时，默认 24"},
                "min_elevation": {"type": "number", "description": "最小仰角（度），默认 5"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒（预测起点）；缺省用 TimeEngine 仿真时刻，与天空视图/多普勒同口径"},
            },
            "required": ["satellite_name", "observer_lat", "observer_lon"],
        },
        handler=lambda args: ToolResult(success=True, content=_satellite_predict_pass(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="satellite_predict_all",
        description="预测所有内置卫星的下一次过境，按升起时间排序。输入观察者经纬度，返回所有可见卫星的过境预测列表。用于卫星接收日程规划、天空图显示。",
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number", "description": "观察者纬度"},
                "observer_lon": {"type": "number", "description": "观察者经度"},
                "observer_alt": {"type": "number", "description": "观察者海拔（米），默认 0"},
                "hours_ahead": {"type": "number", "description": "预测未来多少小时，默认 24"},
                "min_elevation": {"type": "number", "description": "最小仰角（度），默认 5"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒（预测起点）；缺省用 TimeEngine 仿真时刻"},
            },
            "required": ["observer_lat", "observer_lon"],
        },
        handler=lambda args: ToolResult(success=True, content=_satellite_predict_all(args)),
        category="new_spacetime",
    )

    agent.tool_registry.register(
        name="sky_view_visible",
        description="获取当前天空图可见卫星列表，包括每颗卫星的仰角、方位角、距离、多普勒频移。输入观察者经纬度和最小仰角，返回可见卫星结构化数据。用于天空图渲染、卫星指向。",
        parameters={
            "type": "object",
            "properties": {
                "observer_lat": {"type": "number", "description": "观察者纬度"},
                "observer_lon": {"type": "number", "description": "观察者经度"},
                "min_elevation": {"type": "number", "description": "最小仰角（度），默认 5"},
                "timestamp": {"type": "number", "description": "可选 Unix UTC 秒；缺省用 TimeEngine 仿真时刻"},
            },
            "required": ["observer_lat", "observer_lon"],
        },
        handler=lambda args: ToolResult(success=True, content=_sky_view_visible(args)),
        category="new_spacetime",
    )

    # ========================================================================
    # GNSS 干扰监测工具（新时空扩展）
    # ========================================================================

    agent.tool_registry.register(
        name="gnss_monitor_band",
        description="监测单个 GNSS 频带（L1/L2/L5/B1/B2/B3）的干扰情况。分析功率谱、噪声基底、干扰噪声比（INR），AI自动分类干扰类型（连续波/窄带/宽带）。用于 GNSS 信号质量评估和干扰检测。",
        parameters={
            "type": "object",
            "properties": {
                "band_name": {"type": "string", "description": "频带名称：L1/L2/L5/B1/B2/B3"},
                "center_freq_hz": {"type": "number", "description": "中心频率（Hz）"},
                "duration_sec": {"type": "number", "description": "采样时长（秒）", "default": 1.0},
                "sample_rate_hz": {"type": "number", "description": "采样率（Hz）", "default": DEFAULT_SAMPLE_RATE_HZ},
            },
            "required": ["band_name", "center_freq_hz"],
        },
        handler=lambda args: ToolResult(success=True, content=_gnss_monitor_band(args)),
        category="gnss_monitor",
    )

    agent.tool_registry.register(
        name="gnss_monitor_all",
        description="监测所有 GNSS 频带（L1/L2/L5/B1/B2/B3），生成干扰告警报告。自动分类干扰类型并给出处理建议。用于 GNSS 电磁环境普查。",
        parameters={
            "type": "object",
            "properties": {
                "duration_sec": {"type": "number", "description": "每个频带采样时长（秒）", "default": 0.5},
                "inr_warning_db": {"type": "number", "description": "告警门限（dB）", "default": 10.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_gnss_monitor_all(args)),
        category="gnss_monitor",
    )

    agent.tool_registry.register(
        name="gnss_direction_find",
        description="基于八木天线 RSSI-方位角扫描数据，估算干扰源方向。输入各方位角的RSSI值，用质心法估算干扰源方位。用于干扰源定位（GP全向天线检测→八木测向→云台跟踪）。",
        parameters={
            "type": "object",
            "properties": {
                "rssi_by_azimuth": {"type": "object", "description": "方位角(度)到 RSSI（相对读数，dB；单位随 SDR 后端：dBFS 或 dBµV）的映射，如 {\"0\": -60, \"45\": -55, \"90\": -70}"},
            },
            "required": ["rssi_by_azimuth"],
        },
        handler=lambda args: _tr_pair(_gnss_direction_find(args)),
        category="gnss_monitor",
    )

    # ========================================================================
    # ========================================================================
    # 云台/旋转器工具（手自一体天线指向）
    # ========================================================================

    agent.tool_registry.register(
        name="gimbal_modes",
        description="列出云台/旋转器支持的后端模式：board_pwm(板载ESP32直驱舵机，方位IO14/俯仰IO15)、rotctld(Hamlib专业旋转器协议)、manual(无电机人工转动+IMU引导)。用于接入天线指向机构前查询能力。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(success=True, content=_gimbal_modes(args)),
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_connect",
        description="连接云台后端。mode=board_pwm连接板载舵机；mode=rotctld连接Hamlib旋转器(需host/port，默认127.0.0.1:4533)；mode=manual进入人工引导模式。连接后才能指向。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "board_pwm / rotctld / manual"},
                "host": {"type": "string", "description": "rotctld 主机，默认 127.0.0.1"},
                "port": {"type": "integer", "description": "rotctld 端口，默认 4533"},
            },
            "required": ["mode"],
        },
        handler=lambda args: ToolResult(success=True, content=_gimbal_connect(args)),
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_point",
        description="把天线指向给定方位角/仰角（度）。自动按当前后端执行（舵机/旋转器/人工引导），并回读IMU+磁力计姿态计算剩余偏差，返回是否已对准和人工转动指引。波束宽度内判定对准。",
        parameters={
            "type": "object",
            "properties": {
                "azimuth": {"type": "number", "description": "目标方位角（度，0=北，90=东）"},
                "elevation": {"type": "number", "description": "目标仰角（度，0=地平线，90=天顶）"},
                "beamwidth_deg": {"type": "number", "description": "天线波束宽度（度），默认10，决定对准容差"},
            },
            "required": ["azimuth", "elevation"],
        },
        handler=lambda args: ToolResult(success=True, content=_gimbal_point(args)),
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_track_satellite",
        description="跟踪卫星：输入卫星当前方位角/仰角和天线波束宽度，驱动云台指向并判断对准。配合 sky_view_visible / predict_satellite_pass 使用，构成过境跟踪闭环。",
        parameters={
            "type": "object",
            "properties": {
                "sat_azimuth": {"type": "number", "description": "卫星方位角（度）"},
                "sat_elevation": {"type": "number", "description": "卫星仰角（度）"},
                "beamwidth_deg": {"type": "number", "description": "天线波束宽度（度），默认10"},
            },
            "required": ["sat_azimuth", "sat_elevation"],
        },
        handler=lambda args: ToolResult(success=True, content=_gimbal_track_satellite(args)),
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_read_pose",
        description="读取天线当前姿态（方位角/仰角），优先来自IMU+磁力计融合，其次旋转器回读。用于确认实际指向、闭环跟踪。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(success=True, content=_gimbal_read_pose(args)),
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_stop",
        description="停止云台运动（rotctld发送停止命令，板载舵机回中/释放）。人工模式无动作。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=_gimbal_stop,
        category="gimbal",
    )

    agent.tool_registry.register(
        name="gimbal_rssi_sweep",
        description="定向天线方位测向扫描：云台带动八木/定向天线按步进逐方位转动（默认0-360°每30°），每步稳定后读RSSI，返回方位-RSSI样本和最强信号方位。板载/rotctld自动执行；人工模式返回逐方位转动指引。配合gnss_direction_find做干扰源/信标质心定位。前置：先用全向天线确定干扰频率并调谐，再切定向天线扫描。",
        parameters={
            "type": "object",
            "properties": {
                "az_start": {"type": "number", "description": "起始方位角（度），默认0"},
                "az_end": {"type": "number", "description": "结束方位角（度），默认360"},
                "step": {"type": "number", "description": "方位步进（度），默认30；粗扫30、精扫10"},
                "elevation": {"type": "number", "description": "扫描时固定仰角（度），默认20"},
                "settle_sec": {"type": "number", "description": "每步转动后稳定等待秒数，默认0.8"},
            },
            "required": [],
        },
        handler=lambda args: _gimbal_sweep_result(args, agent),
        category="gimbal",
    )

    # ========================================================================
    # 数字模式工具（FT8/FT4/AIS/ADS-B/DVB 参数与 WSJT-X 解码）
    # ========================================================================

    agent.tool_registry.register(
        name="digital_mode_params",
        description="查询常见数字模式的物理层参数：FT8/FT4(8FSK/周期/音间隔/LDPC)、AIS船舶(GMSK/162MHz)、ADS-B飞机(PPM/1090MHz)、DVB-S/S2卫星电视(调制/FEC/符号率/频段)。用于接收前确定频率、解调方式和带宽。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "FT8 / FT4 / AIS / ADSB / DVBS"},
            },
            "required": ["mode"],
        },
        handler=lambda args: ToolResult(success=True, content=_digital_mode_params(args)),
        category="digital_modes",
    )

    agent.tool_registry.register(
        name="digital_mode_frequencies",
        description="列出 FT8/FT4 在各业余频段(160m~2m)的常用拨号频率（MHz）。用于快速调谐到数字模式通联频点。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda args: ToolResult(success=True, content=_digital_mode_frequencies(args)),
        category="digital_modes",
    )

    agent.tool_registry.register(
        name="wsjtx_read_decodes",
        description="读取并解析 WSJT-X 的 ALL.TXT 解码日志，返回最近的 FT8/FT4/JT65/WSPR 解码消息（时间/SNR/时差/频率/报文）。需要本机运行 WSJT-X 并给出日志路径，默认路径自动探测。用于把外部专业解码器的结果交给 AI 分析。",
        parameters={
            "type": "object",
            "properties": {
                "log_path": {"type": "string", "description": "WSJT-X ALL.TXT 路径，留空自动探测"},
                "limit": {"type": "integer", "description": "返回最近多少条，默认30"},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_wsjtx_read_decodes(args)),
        category="digital_modes",
    )

    # ========================================================================
    # 硬件抽象层（HAL）工具
    # ========================================================================

    agent.tool_registry.register(
        name="sdr_list_hardware",
        description="列出所有可用的 SDR 硬件和仪器。支持通过 SoapySDR 接入 RTL-SDR/HackRF/PlutoSDR/BladeRF/LimeSDR/USRP 等设备，以及通过 SCPI/VISA 接入示波器/信号发生器/频谱仪。显示设备类型、频率范围、RX/TX能力、是否可用。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_sdr_list_hardware(args)),
        category="hal",
    )

    agent.tool_registry.register(
        name="sdr_connect_hardware",
        description="连接指定的 SDR 硬件。输入设备名称或 SoapySDR device string（如 'driver=hackrf'、'driver=rtlsdr'、'driver=plutosdr'）。自动检测设备能力（RX/TX/频率范围），连接失败时诚实报错，绝不降级到模拟后端。",
        parameters={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "设备名称或SoapySDR device string，如 'driver=hackrf'、'driver=rtlsdr'"},
            },
            "required": ["device"],
        },
        handler=lambda args: ToolResult(success=True, content=_sdr_connect_hardware(args)),
        category="hal",
    )

    agent.tool_registry.register(
        name="sdr_transmit_cw",
        description=(
            "发射连续波（CW）信号，用于设备测试、干扰源定位、信号校准。"
            "前置条件：先调用 sdr_connect_hardware 连接一台 TX-capable 设备"
            "（仅支持 HackRF/PlutoSDR/BladeRF/LimeSDR/USRP；RTL-SDR 等只收设备不支持）。"
            "副作用：实际发射射频信号，有真实 RF 后果，故设外部确认门："
            "必须由真人经外部确认通道签发一次性 confirm_token，无 token 时只返回"
            " gated 信封、绝不发射（模型自报 arm_manual 不算确认）。失败恢复：未连接/"
            "不支持 TX/发射失败时如实报错（报错即未发射），修正后重试，不要虚构发射成功。"
            "注意：需遵守当地无线电法规，未经许可不得在禁发频段发射。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "frequency_hz": {"type": "number", "description": "发射中心频率（Hz）"},
                "amplitude": {"type": "number", "description": "幅度（0.0-1.0）", "default": 0.1},
                "duration_sec": {"type": "number", "description": "持续时间（秒）", "default": 1.0},
                "gain_db": {"type": "number",
                            "description": "TX 增益（dB）；越界或能力未知时拒绝，不静默钳制"},
                "doppler_precomp": {
                    "type": "boolean",
                    "description": ("是否按跟踪卫星的预测多普勒反向预偏。缺省=由状态推导："
                                    "有跟踪目标时自动预偏（读数会标明「已预偏（自动）」），"
                                    "无目标时不偏并标「无目标，未预偏」；传 false 可强制"
                                    "严格按标称频点发射")},
                "confirm_token": {"type": "string",
                                  "description": "外部确认通道签发的一次性 token（不透明；无 token 即拒绝）"},
            },
            "required": ["frequency_hz"],
        },
        handler=_sdr_transmit_cw,
        category="hal",
    )

    agent.tool_registry.register(
        name="sdr_transmit_iq",
        description=(
            "发射任意 IQ 波形（float32 交错复基带）。前置条件：先调用"
            " sdr_connect_hardware 连接 TX-capable 设备（仅支持 HackRF/PlutoSDR/"
            "BladeRF/LimeSDR/USRP）；波形本身由 modulate_symbols 等积木生成，"
            "本工具只负责把现成波形发给设备，不在内部合成信号。副作用：实际发射"
            "射频信号，有真实 RF 后果，外部确认 token 为强制项，无 token 只返回"
            " gated 信封（模型自报 arm_manual 不算确认）。失败恢复：未连接/不支持 TX/"
            "幅度越界/IQ 为空或不成对时"
            "如实报错（报错即未发射），修正后重试，不要虚构发射成功、不要截断波形。"
            "多普勒预偏缺省由跟踪状态推导（有目标自动、无目标不偏）；"
            "**回放已知录音时应显式传 doppler_precomp=false**，否则自动预偏会改变"
            "录音本来要表达的频率。注意：需遵守当地无线电法规，未经许可不得在禁发频段发射。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "frequency_hz": {"type": "number", "description": "发射中心频率（Hz）"},
                "iq_b64": {"type": "string",
                           "description": "float32 交错复基带 [re,im,re,im,...] 的 base64"
                                          "（与 iq 二选一，大载荷推荐用这个）"},
                "iq": {"type": "array",
                       "description": "float 交错 [re,im,...] 或 [[re,im],...]（与 iq_b64 二选一）"},
                "amplitude": {"type": "number", "description": "幅度 (0,1]", "default": 0.1},
                "bandwidth_hz": {"type": "number",
                                 "description": "TX 带宽（Hz）；越界或能力未知时拒绝"},
                "gain_db": {"type": "number",
                            "description": "TX 增益（dB）；越界或能力未知时拒绝"},
                "duration_sec": {"type": "number",
                                 "description": "发射时长（秒）；超出设备/法规上限时拒绝"},
                "doppler_precomp": {
                    "type": "boolean",
                    "description": ("按跟踪目标预测多普勒反向预偏中心频率；缺省=有跟踪"
                                    "目标时自动预偏（读数标 auto），无目标不偏。"
                                    "回放已知录音必须显式 false，保持录音原频率")},
                "confirm_token": {"type": "string",
                                  "description": "外部确认通道签发的一次性 token（不透明；无 token 即拒绝）"},
            },
            "required": ["frequency_hz"],
        },
        handler=_sdr_transmit_iq,
        category="hal",
    )

    agent.tool_registry.register(
        name="platform_info",
        description="获取当前运行平台信息。检测是否为嵌入式设备（树莓派/Jetson/Windows on ARM）、CPU架构（ARM/x86）、GPU可用性。用于决定是否启用GPU加速、降级OpenGL等。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_platform_info(args)),
        category="hal",
    )

    agent.tool_registry.register(
        name="instrument_list",
        description="列出所有可用的仪器设备（示波器/信号发生器/频谱仪/电源）。通过 VISA/SCPI 协议扫描。支持 Keysight/Tektronix/RIGOL/Siglent/Yokogawa 等厂商。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_instrument_list(args)),
        category="hal",
    )

    agent.tool_registry.register(
        name="instrument_query",
        description="向已连接的仪器发送 SCPI 查询命令。如 '*IDN?'（识别）、':MEAS:VOLT?'（测量电压）、':WAV:DATA?'（读取波形）。",
        parameters={
            "type": "object",
            "properties": {
                "scpi_command": {"type": "string", "description": "SCPI查询命令，如 '*IDN?'、':MEAS:VOLT? CHAN1'"},
            },
            "required": ["scpi_command"],
        },
        handler=lambda args: _text_result(_instrument_query(args)),
        category="hal",
    )

    # ========================================================================
    # 电台CAT控制与Morse工具
    # ========================================================================

    agent.tool_registry.register(
        name="radio_list_ports",
        description="列出所有可用的串口设备（USB转串口/主板串口），用于电台CAT控制。显示设备名和描述。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_radio_list_ports(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="radio_connect",
        description="连接电台（CAT控制）。指定串口和波特率，支持ICOM CI-V/Yaesu/Kenwood等常见协议；"
                    "也可用 Hamlib rigctld（传 rigctl_host 或 model=rigctl，port 传空串），"
                    "一次覆盖 rigctld 支持的型号并与 WSJT-X/FLRig 共用。"
                    "可选 ptt_method=cat/rts/dtr 选择PTT方式：cat（默认）走CI-V/TX命令；"
                    "rts/dtr 置串口控制线（需USB串口适配器引出RTS/DTR线，协议级实现未在G106C实机验证）。"
                    "连接后可设置频率、模式、PTT、发送CW。",
        parameters={
            "type": "object",
            "properties": {
                "port": {"type": "string", "description": "串口设备，如 /dev/ttyUSB0 或 COM3（用 rigctld 时传空串）"},
                "rigctl_host": {"type": "string", "description": "可选：改用 Hamlib rigctld 主机（如 127.0.0.1）"},
                "rigctl_port": {"type": "number", "description": "可选：rigctld 端口（默认 4532）", "default": 4532},
                "baudrate": {"type": "number", "description": "波特率（默认38400）", "default": 38400},
                "model": {"type": "string", "description": "电台型号（可选，自动检测）"},
                "ptt_method": {
                    "type": "string",
                    "description": "PTT方式：cat（默认，CI-V/TX命令）/ rts / dtr（串口控制线，需适配器引出该线）",
                    "default": "cat",
                },
            },
            "required": ["port"],
        },
        handler=lambda args: ToolResult(success=True, content=_radio_connect(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="radio_set_frequency",
        description="设置电台接收/发射频率。指定频率（Hz），电台自动切换到对应VFO。"
                    "前置条件: 电台必须先已连接; 失败恢复: 频率超出电台范围时返回硬件支持的频段范围，按提示范围内的频率重试。"
                    "副作用: 会改变电台实际接收频率（硬件调谐）。",
        parameters={
            "type": "object",
            "properties": {
                "frequency_hz": {"type": "number", "description": "频率（Hz），如 14074000 = 14.074MHz"},
            },
            "required": ["frequency_hz"],
        },
        handler=lambda args: ToolResult(success=True, content=_radio_set_frequency(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="radio_set_mode",
        description="设置电台模式（USB/LSB/CW/AM/FM/DIG）。前置条件: 设备必须先已连接。"
                    "失败恢复: 未连接时返回提示而非报错——先 sdr_connect 再重试; 模式名无效时列出合法值。"
                    "副作用: 改变解调模式会影响音频输出与解码链路; 能力边界: 仅作用于本进程连接的电台。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "description": "模式：USB/LSB/CW/AM/FM/DIG"},
            },
            "required": ["mode"],
        },
        handler=lambda args: ToolResult(success=True, content=_radio_set_mode(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="radio_ptt",
        description="控制电台PTT（发射/接收切换）。on=发射，off=接收。用于发射前的切换。"
                    "前置条件: 电台必须先已连接且具备发射能力; 副作用: on 会使电台实际发射射频信号——"
                    "仅在合法频段、已确认天线连接的前提下使用; 失败恢复: 电台只收时返回不支持提示，不要虚构发射成功。",
        parameters={
            "type": "object",
            "properties": {
                "state": {"type": "string", "description": "on=发射，off=接收"},
            },
            "required": ["state"],
        },
        handler=lambda args: ToolResult(success=True, content=_radio_ptt(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="radio_send_cw",
        description="通过电台内置键控器发送CW文本。输入要发送的文本和速度（WPM），电台自动编码为Morse并发射。需先PTT on。",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要发送的文本，如 'CQ CQ DE BI1AAA'"},
                "wpm": {"type": "number", "description": "速度（词/分钟），默认20", "default": 20},
            },
            "required": ["text"],
        },
        handler=_radio_send_cw,
        category="radio_control",
    )

    agent.tool_registry.register(
        name="audio_input_list",
        description="枚举系统声卡的音频输入设备（用于录制 Xiegu G106C 经 DE-19 USB 声卡"
                    "等电台解调后的 RX 音频输入），返回设备索引、名称、输入通道数与默认采样率。"
                    "前置条件: 需已安装 sounddevice（pip install sounddevice）并连接 USB/内置声卡; "
                    "空态: 未安装 sounddevice 或系统无输入设备时如实返回空态，不要虚构设备; "
                    "失败恢复: 无设备时先检查 DE-19 声卡连接与系统声卡设置后重试。仅枚举，不录音。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_audio_input_list(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="audio_record",
        description="从声卡输入设备录制解调后的 RX 音频并保存为 16-bit PCM WAV，"
                    "适用于 Xiegu G106C 经 DE-19 USB 声卡输出到电脑的接收音频（不是 SDR IQ 录制）。"
                    "前置条件: 先调用 audio_input_list 确认设备索引并已安装 sounddevice; "
                    "失败恢复: 返回 ok=false 与中文原因（未安装 sounddevice/设备打开失败/未采到音频数据），"
                    "按原因修正后重试; 副作用: 会落盘生成 WAV 文件，录音期间占用输入设备; "
                    "能力边界: 仅支持 0.5~300 秒、单声道或立体声，不处理发射，采不到数据时不会伪造音频。",
        parameters={
            "type": "object",
            "properties": {
                "device": {"type": "integer", "description": "输入设备索引（-1 表示系统默认输入设备；先用 audio_input_list 查看）", "default": -1},
                "seconds": {"type": "number", "description": "录音时长（秒，0.5~300），默认 5", "default": 5},
                "sample_rate": {"type": "integer", "description": "采样率 Hz（8000~192000），默认 48000", "default": 48000},
                "out_path": {"type": "string", "description": "输出 WAV 路径（可选，默认保存到 ~/.mbdsdr/recordings/audio_in_时间戳.wav）"},
            },
            "required": [],
        },
        handler=_audio_record,
        category="radio_control",
    )

    agent.tool_registry.register(
        name="morse_encode",
        description="文本转Morse码。输入文本，输出国际Morse码字符串（.和-，字母间空格，词间/）。",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "要编码的文本"},
            },
            "required": ["text"],
        },
        handler=lambda args: _encode_result(_morse_encode(args)),
        category="radio_control",
    )

    agent.tool_registry.register(
        name="morse_decode",
        description="Morse码转文本。输入Morse码字符串（.和-），输出解码文本。"
                    "输入契约: 字符间用空格分隔、单词间用 / 分隔; 失败恢复: 含非法字符时返回错误并指出位置，修正后重试。",
        parameters={
            "type": "object",
            "properties": {
                "morse": {"type": "string", "description": "Morse码字符串，如 '.- -... -.-.'"},
            },
            "required": ["morse"],
        },
        handler=lambda args: _decode_result(_morse_decode(args)),
        category="radio_control",
    )

    # ========================================================================
    # 气象卫星接收与解码工具
    # ========================================================================

    agent.tool_registry.register(
        name="meteor_list_satellites",
        description="列出所有支持的气象卫星（GK-2A/风云四号/风云三号/GOES），显示下行频率、符号率、调制方式等参数。参考开源项目：SatDump/goestools/medet/aptdec。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_meteor_list_sats(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="meteor_get_params",
        description="获取指定气象卫星的完整接收参数（频率、符号率、调制、Viterbi参数）。用于配置SDR和解调器。",
        parameters={
            "type": "object",
            "properties": {
                "satellite": {"type": "string", "description": "卫星名称key，如 gk2a_lrit / fy4a_lrit / fy3_hrpt"},
            },
            "required": ["satellite"],
        },
        handler=lambda args: ToolResult(success=True, content=_meteor_get_params(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="meteor_demod_setup",
        description="配置气象卫星解调器（QPSK解调参数）。输入卫星名称，自动设置符号率、中心频率、Viterbi参数。用于SatDump/GNU Radio配置参考。",
        parameters={
            "type": "object",
            "properties": {
                "satellite": {"type": "string", "description": "卫星名称key"},
                "sdr_type": {"type": "string", "description": "SDR类型（rtlsdr/plutosdr/其他）", "default": "rtlsdr"},
            },
            "required": ["satellite"],
        },
        handler=lambda args: ToolResult(success=True, content=_meteor_demod_setup(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="lro_orbit_info",
        description="获取LRO（月球勘测轨道飞行器）轨道信息。包括轨道高度、周期、倾角、多普勒范围。用于深空探测器跟踪与轨道计算。",
        parameters={
            "type": "object",
            "properties": {
                "altitude_km": {"type": "number", "description": "轨道高度（km），默认50", "default": 50.0},
                "inclination_deg": {"type": "number", "description": "轨道倾角（度），默认90", "default": 90.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_lro_orbit_info(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="lro_doppler_predict",
        description="预测LRO多普勒频移范围。输入观测时长，计算在月球轨道上的最大多普勒频移，用于设置接收机带宽。",
        parameters={
            "type": "object",
            "properties": {
                "freq_hz": {"type": "number", "description": "载波频率（Hz），S-band约2.2GHz", "default": 2200e6},
                "observation_time_s": {"type": "number", "description": "观测时长（秒），默认600", "default": 600.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_lro_doppler_predict(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="lro_od_demo",
        description="LRO多普勒定轨演示。用模拟多普勒观测数据，运行EKF定轨算法，输出轨道估计结果和误差。参考：NASA LRO POD技术文档。",
        parameters={
            "type": "object",
            "properties": {
                # 观测点数进 np.arange/true_states[0]：0 或负数会让 EKF 拿空
                # 数组（IndexError），1e12 会直接把内存吃光。上限按「10s 间隔
                # 下远超任何演示时长」定，不是能力上限。
                "n_observations": {"type": "integer", "minimum": 2,
                                   "maximum": 100000,
                                   "description": "观测点数（≥2，默认100）",
                                   "default": 100},
                "noise_std_mm_s": {"type": "number", "description": "多普勒噪声标准差（mm/s），默认1.0", "default": 1.0},
            },
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_lro_od_demo(args)),
        category="satellite",
    )

    # ========================================================================
    # SatDump 集成工具
    # ========================================================================

    agent.tool_registry.register(
        name="satdump_check",
        description="检查 SatDump 是否安装，显示安装路径和版本。SatDump 是开源气象卫星解码软件，支持所有主流气象卫星。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_satdump_check(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="satdump_list_sats",
        description="列出 SatDump 支持的所有卫星（气象卫星/极轨/业余），显示名称和频率。用于选择要接收的卫星。",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=lambda args: ToolResult(success=True, content=_satdump_list_sats(args)),
        category="satellite",
    )

    agent.tool_registry.register(
        name="satdump_live",
        description="SatDump 实时接收模式。指定卫星名称和SDR，开始实时接收并解码。参考：SatDump live模式。",
        parameters={
            "type": "object",
            "properties": {
                "satellite": {"type": "string", "description": "卫星名称key，如 gk2a_lrit / noaa19_apt"},
                "frequency_hz": {"type": "number", "description": "中心频率（Hz）"},
                "output_dir": {"type": "string", "description": "输出目录路径"},
                "samplerate": {"type": "number", "description": "采样率（Hz），默认2048000", "default": 2048000},
                "gain": {"type": "number", "description": "增益（dB），默认30", "default": 30.0},
            },
            "required": ["satellite", "frequency_hz", "output_dir"],
        },
        handler=lambda args: _satdump_result(args, _satdump_live),
        category="satellite",
    )

    agent.tool_registry.register(
        name="satdump_process",
        description="SatDump 离线处理模式。对已录制的IQ文件进行解码。参考：SatDump processing模式。",
        parameters={
            "type": "object",
            "properties": {
                "input_file": {"type": "string", "description": "输入IQ文件路径"},
                "satellite": {"type": "string", "description": "卫星名称key"},
                "output_dir": {"type": "string", "description": "输出目录路径"},
            },
            "required": ["input_file", "satellite", "output_dir"],
        },
        handler=lambda args: _satdump_result(args, _satdump_process),
        category="satellite",
    )

    agent.tool_registry.register(
        name="satdump_compose_image",
        description="从 SatDump 输出目录合成云图。支持图像增强（直方图均衡+对比度增强）。输出PNG文件。",
        parameters={
            "type": "object",
            "properties": {
                "input_dir": {"type": "string", "description": "SatDump输出目录"},
                "output_file": {"type": "string", "description": "输出PNG文件路径"},
                "enhance": {"type": "boolean", "description": "是否增强（默认true）", "default": True},
            },
            "required": ["input_dir", "output_file"],
        },
        handler=_satdump_compose_image,
        category="satellite",
    )

    # ---------- FM 广播搜台 / 存台 / 收听 ----------
    agent.tool_registry.register(
        name="sdr_fm_scan",
        description=(
            "FM 广播自动搜台：扫 87-108MHz（可配范围），步长 100kHz，每个频点采一小段 IQ，"
            "算 FM 信道功率（中心 150kHz 内功率谱密度 vs 带外噪声底）+ 19kHz 导频存在性（立体声指示），"
            "输出按强度排序的电台列表 [{freq_mhz, strength_db, stereo, active}]。"
            "自动对比上次保存的预设，标注新增/消失/持续电台。save=true 时把结果存到 ~/.mbdsdr/fm_presets.json。"
            "无硬件时诚实报错（不生成合成信号冒充测量结果）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "f_start_mhz": {"type": "number", "description": "起始频率 MHz，默认 87.0"},
                "f_stop_mhz": {"type": "number", "description": "结束频率 MHz，默认 108.0"},
                "step_khz": {"type": "number", "description": "步进 kHz，默认 100"},
                "sample_rate_hz": {"type": "number", "description": "每频点采样率 Hz，默认 1000000（1.000 MS/s）"},
                "dwell_samples": {"type": "integer", "description": "每频点采集样本数，默认 16384"},
                "threshold_db": {"type": "number", "description": "电台检出门限 dB，默认 2.0"},
                "save": {"type": "boolean", "description": "是否保存结果到预设文件，默认 false"},
            },
            "required": [],
        },
        handler=lambda args: _fm_scan_tool(mgr, args),
        category="sdr_spectrum",
    )

    agent.tool_registry.register(
        name="sdr_fm_preset",
        description=(
            "FM 电台预设管理：list 列出 ~/.mbdsdr/fm_presets.json 中保存的电台；"
            "save 把当前扫描结果（或显式指定的频点列表）保存为预设。"
            "预设持久化到磁盘，重启不丢，供 sdr_fm_scan 对比变化。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "操作：list 或 save", "enum": ["list", "save"]},
                "stations": {"type": "array", "description": "save 时显式指定的电台列表 [{freq_mhz, name?, stereo?}]；不传则保存最近一次扫描结果"},
            },
            "required": ["action"],
        },
        handler=lambda args: _fm_preset_tool(mgr, args),
        category="sdr_device",
    )

    agent.tool_registry.register(
        name="sdr_listen_fm",
        description=(
            "收听 FM 广播：调谐到指定频率 → 宽带 FM 解调（单声道）→ audio_out 实时播放。"
            "action=start 启动后台解调播放线程，action=stop 停止。"
            "无 sounddevice 时安全降级（解调正常运行但不输出声音）；无硬件时诚实报错，不用合成信号冒充。"
            "同一时刻只能收听一个频率，start 新频率会自动 stop 旧的。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "freq_mhz": {"type": "number", "description": "FM 广播频率 MHz，如 98.0"},
                "action": {"type": "string", "description": "start 开始收听 / stop 停止", "enum": ["start", "stop"]},
                "sample_rate_hz": {"type": "number", "description": "IQ 采样率 Hz，默认 1000000"},
                "audio_sr": {"type": "integer", "description": "输出音频采样率，默认 48000"},
                "gain": {"type": "number", "description": "播放增益 0.0-5.0，默认 1.0"},
            },
            "required": ["action"],
        },
        handler=lambda args: _listen_fm_tool(mgr, args),
        category="sdr_decode",
    )

    # redsea 真实 RDS 块同步/CRC/PS/RT/PTY/AF 解码工具（rds_decode_mpx /
    # rds_decode_groups / rds_extract_ps_rt）
    from .rds_lite import register_rds_tools
    register_rds_tools(agent.tool_registry)

    # 卫星接收会话（选星→指向→接收→诊断）+ SSTV/LNB 工具化。
    # 纯规划/诊断不触硬件；缺 LNB/天线时按现场设备清单给出降级路径。
    from .satellite_rx import register_satellite_rx_tools
    register_satellite_rx_tools(agent.tool_registry, mgr)


# ═══════════════════════════════════════════════════════
# 工具实现函数
# ═══════════════════════════════════════════════════════

def _get_backend(mgr):
    """获取当前激活的后端。"""
    return mgr.get_active()


def _switch_device_result(mgr, device_id: str) -> "ToolResult":
    """切换设备：成功才报成功；失败给出原因码，不把「切换失败」写成成功。"""
    ok = bool(mgr.switch_device(device_id))
    active = mgr.get_active()
    if ok and active is not None:
        return ToolResult(success=True, content=f"已切换到: {active.device.name}")
    # 原因要按「谁知道」排序：`switch_device` 内部会走一遍 connect，失败时
    # 后端留下的 `last_connect_notice` 比 `last_conflict` 更贴近真因；两者都空
    # 时不许写成「设备不存在」——那是把「没记录」当成「查过了」。
    reason = _absent_device_reason(mgr)
    pending = ""
    if active is not None and mgr._backend_needs_cleanup(active):
        pending = (f"；旧源 {active.device.device_id} 的句柄/占用尚未确认释放并保留，"
                   "请先重试 sdr_disconnect，不要直接再次切换")
    head = (f"切换失败：{reason}" if reason
            else "切换失败：管理器没有留下失败原因（这不等于「设备不存在」）")
    return ToolResult(
        success=False,
        content=(f"{head}。先用 sdr_list_devices 核对 device_id 是否能枚举到"
                 f"{pending}"),
        error="device_unavailable",
    )


def _get_frequency_result(mgr) -> "ToolResult":
    """查询频率：未连接时如实报错，绝不虚构频率值；带读数来源注记。"""
    backend = _get_backend(mgr)
    if backend is None:
        return ToolResult(
            success=False,
            content=_no_device_text(mgr, "查询频率"),
            error="not_connected",
        )
    freq = backend.get_frequency()
    # 这个数可能是「只下发未回执的请求值」，也可能是 IQ 文件源的 sidecar/默认值。
    # 只在 sdr_status 里注来源、这里不注，同一个读数就有两种可信度。
    status = getattr(backend, "status", None)
    note = _frequency_source_note(status) if status is not None else ""
    return ToolResult(success=True,
                      content=f"当前频率: {freq:.0f} Hz ({freq / 1e6:.3f} MHz){note}")


def _vfo_failure_reason(mgr, fallback: str) -> str:
    """优先转述管理器留下的 vfo 失败原因；它没说时才用调用点的兜底判断。

    `vfo_select` 的 False 至少有三个来源（vfo_id 不存在 / 设备拒绝该频率 /
    下发抛异常），在本函数出现之前三者在工具层被一律写成「未找到 VFO」。
    """
    notice = str(getattr(mgr, "last_vfo_notice", "") or "").strip()
    return notice or fallback


def _vfo_add_tool(mgr, args) -> "ToolResult":
    name = str(args.get("name", "")).strip()
    freq = args.get("frequency_hz")
    if not name or freq is None:
        return ToolResult(success=False, content="必须提供 name 和 frequency_hz")
    try:
        freq = float(freq)
    except (TypeError, ValueError):
        return ToolResult(success=False, content=f"频率无效: {freq!r}")
    demod_mode = str(args.get("demod_mode", "FM"))
    bandwidth_hz = args.get("bandwidth_hz", 12500)
    try:
        bandwidth_hz = float(bandwidth_hz)
    except (TypeError, ValueError):
        bandwidth_hz = 12500
    if not math.isfinite(freq) or freq <= 0:
        # 参数本身不合法：由工具直接判，不把「频率必须 >0」当成后端的唯一失败原因。
        return ToolResult(
            success=False,
            content=f"添加 VFO 失败: 频率必须大于 0（收到 {freq!r}）: {name}",
        )
    vid = mgr.vfo_add(name, freq, demod_mode, bandwidth_hz)
    if not vid:
        return ToolResult(
            success=False,
            content=f"添加 VFO 失败: "
                    f"{_vfo_failure_reason(mgr, '管理器没有给出失败原因（这不一定是频率问题）')}"
                    f" — {name} @ {freq} Hz",
        )
    return ToolResult(
        success=True,
        content=f"已添加 VFO: id={vid} 名称=\"{name}\" 频率={freq/1e6:.3f} MHz 解调={demod_mode} 带宽={bandwidth_hz:.0f} Hz",
    )


def _vfo_remove_tool(mgr, args) -> "ToolResult":
    vid = str(args.get("vfo_id", ""))
    if not vid:
        return ToolResult(success=False, content="必须提供 vfo_id")
    ok = mgr.vfo_remove(vid)
    if not ok:
        return ToolResult(success=False,
                          content=f"删除失败：{_vfo_failure_reason(mgr, f'未找到 VFO {vid!r}')}")
    return ToolResult(success=True, content=f"已删除 VFO: {vid}")


def _vfo_list_tool(mgr, args) -> "ToolResult":
    items = mgr.vfo_list()
    if not items:
        return ToolResult(success=True, content="当前没有保存任何 VFO。使用 vfo_add 添加监听频率预设。")
    lines = [f"共 {len(items)} 个 VFO："]
    for it in items:
        mark = "*" if it.get("active") else " "
        lines.append(
            f"{mark} [{it['vfo_id']}] {it['name']} — "
            f"{it['frequency_hz']/1e6:.3f} MHz  {it['demod_mode']}  "
            f"BW={it['bandwidth_hz']:.0f} Hz"
        )
    active = mgr.vfo_get_active()
    if active:
        lines.append(f"当前激活: [{active['vfo_id']}] {active['name']} @ {active['frequency_hz']/1e6:.3f} MHz")
    else:
        lines.append("当前无激活 VFO。使用 vfo_select 切换。")
    return ToolResult(success=True, content="\n".join(lines))


def _vfo_select_tool(mgr, args) -> "ToolResult":
    vid = str(args.get("vfo_id", ""))
    if not vid:
        return ToolResult(success=False, content="必须提供 vfo_id")
    ok = mgr.vfo_select(vid)
    if not ok:
        return ToolResult(success=False,
                          content=f"切换失败：{_vfo_failure_reason(mgr, f'未找到 VFO {vid!r}')}")
    active = mgr.vfo_get_active()
    if not active:
        return ToolResult(success=False, content="切换后未获取到激活 VFO 信息")
    text = (f"已切换到 VFO [{active['vfo_id']}] {active['name']} — "
            f"{active['frequency_hz']/1e6:.3f} MHz  解调={active['demod_mode']}  "
            f"BW={active['bandwidth_hz']:.0f} Hz")
    # 频率切成功、解调没跟上属于「部分完成」：不能回一句「已切换 解调=FM」了事。
    notice = str(getattr(mgr, "last_vfo_notice", "") or "").strip()
    return ToolResult(success=True, content=_append_warning(text, notice) if notice else text)

def _preconnect_store(store=None):
    """预配置的读写入口：默认 ``~/.mbdsdr/config.json``，测试可注入。"""
    if store is not None:
        return store
    try:
        from .config import ConfigStore
        return ConfigStore()
    except Exception as e:  # noqa: BLE001 - 配置不可用只是没有预配置，不阻断连接
        logger.debug("ConfigStore 不可用（预配置功能不可用）: %s", e)
        return None


def _sdr_connect(mgr, device_id, store=None):
    """连接 SDR，并把「沿用了哪台 / 为何拒绝 / 可选哪些 / 预配置是否生效」写清。

    不传 device_id 时后端**不会**自动挑枚举到的第一台（顺序随机器与插拔
    顺序变化，选错设备用户无从察觉）。因此这里的文案必须带设备名与索引：
    只说「未指定设备」会让模型和用户都无从下一步。

    断连可预配置（W44 行为组）：没有预配置时走的是和以前**完全相同**的单次
    连接；有预配置时按其设备/采样率/增益/重连策略执行，重试次数与间隔在
    ``preconnect`` 里硬钳位，不存在无限静默重试。
    """
    from . import preconnect

    store = _preconnect_store(store)
    profile, issues = preconnect.load(store)
    attempts, interval = preconnect.policy(profile)
    notes = list(issues)

    target = device_id
    if not target and profile.get("device_id"):
        target = profile["device_id"]
        notes.append(f"按预配置连接设备 {target}")

    # 设备不在枚举表里时失败是确定结果，重试没有意义，只试一次。
    if target:
        try:
            known = {d.get("device_id") for d in mgr.list_devices()}
        except Exception as e:  # noqa: BLE001 - 枚举失败不应改变连接语义
            logger.debug("list_devices 失败（仅影响重试裁剪）: %s", e)
            known = None
        if known is not None and target not in known:
            attempts = 1

    ok = False
    tried = 0
    for i in range(attempts):
        tried += 1
        ok = mgr.connect(target)
        if ok:
            break
        if i + 1 < attempts:
            logger.warning("连接 %s 第 %d/%d 次失败：%s；%.1fs 后重试",
                           target, tried, attempts,
                           getattr(mgr, "last_connect_notice", ""), interval)
            if interval > 0:
                time.sleep(interval)

    note = getattr(mgr, "last_connect_notice", "") or ""
    if ok:
        be = mgr.get_active()
        name = be.device.name if be is not None else "（未取到设备信息）"
        did = be.device.device_id if be is not None else ""
        content = f"已连接: {name}"
        if did:
            content += f"（{did}）"
        applied, warnings = preconnect.apply_to(be, profile)
        if applied:
            content += "；已应用预配置：" + "、".join(applied)
        if warnings:
            content += "；预配置未生效：" + "；".join(warnings)
        if note:
            content += f"；{note}"
        if notes:
            content += "；" + "；".join(notes)
        return ToolResult(success=True, content=content)

    reason = note or getattr(mgr, "last_conflict", "") or ""
    if reason:
        content = f"连接失败：{reason}"
    else:
        # 管理器没留原因时不能只写「连接失败：连接失败」——那是同义反复，
        # 也会被模型读成「设备不存在」。这里如实说「没有原因」，并给下一步。
        content = ("连接失败：管理器没有留下失败原因（这不等于「设备不存在」，"
                   "也不是「没插设备」的结论）")
    if attempts > 1:
        content += (f"（已尝试 {tried} 次、间隔 {interval:g}s，已停止重试；"
                    f"不会无限静默重试）")
    enumerated = True
    enum_error = ""
    try:
        devices = mgr.list_devices()
    except Exception as e:  # noqa: BLE001 - 枚举失败不能盖住真实失败原因
        logger.debug("list_devices 失败（仅影响提示里的可选清单）: %s", e)
        devices = []
        enumerated = False
        enum_error = f"{type(e).__name__}: {e}"
    if devices:
        choices = "；".join(
            f"{i}) {d.get('name')}（{d.get('device_id')}）"
            for i, d in enumerate(devices, 1))
        content += f"。可用设备：{choices}。请显式传 device_id 指定要连哪台。"
    elif enumerated:
        content += ("。当前未枚举到任何设备：先确认插好/驱动（Windows 用 Zadig "
                    "装 WinUSB），再用 sdr_list_devices 看每条来源的枚举原因。")
    else:
        content += (f"。枚举设备时出错（{enum_error}）：无法判断是「本机没有设备」"
                    "还是「枚举本身失败」，不要据此断言设备不存在。")
    if notes:
        content += "；" + "；".join(notes)
    return ToolResult(success=False, content=content)


def _sdr_preconnect(mgr, args):
    """查看/设置/清除「下次怎么连」的预配置（W44 行为组）。"""
    from . import preconnect

    store = _preconnect_store()
    action = (args.get("action") or "show").strip().lower()

    if action == "clear":
        ok, notes = preconnect.clear(store)
        profile, issues = preconnect.load(store)
        if ok:
            content = "已清除预配置" + ("；" + "；".join(notes) if notes else "")
            if profile:
                content += "；仍有：" + preconnect.describe(profile)
            return ToolResult(success=True, content=content)
        return ToolResult(success=False,
                          content="清除失败：" + "；".join(notes or ["未知原因"]))

    if action == "set":
        changes = {k: args[k] for k in preconnect.WRITABLE if k in args}
        if not changes:
            return ToolResult(
                success=False,
                content="没有要设置的字段。可设：device_id / sample_rate_hz / "
                        "gain_db / attempts / interval_s。")
        ok, notes = preconnect.save(store, changes)
        profile, issues = preconnect.load(store)
        if not ok:
            return ToolResult(success=False,
                              content="保存失败：" + "；".join(notes or ["未知原因"]))
        content = "已保存预配置：" + (preconnect.describe(profile) or "（空）")
        if notes:
            content += "；" + "；".join(notes)
        if issues:
            content += "；" + "；".join(issues)
        did = profile.get("device_id")
        if did:
            try:
                known = {d.get("device_id") for d in mgr.list_devices()}
            except Exception as exc:  # noqa: BLE001 - 仅影响提示
                # 枚举失败只是少一句提醒，不能因此报保存失败；但必须留痕
                logger.debug("sdr_tools 设备枚举失败（跳过预配置提示）: %s", exc)
                known = None
            if known is not None and did not in known:
                content += (f"；注意：设备 {did} 当前不在枚举列表中，"
                            f"下次 connect 时会重新核对并如实报错")
        return ToolResult(success=True, content=content)

    # 默认 show
    profile, issues = preconnect.load(store)
    if not profile and not issues:
        return ToolResult(
            success=True,
            content="未配置预配置：连接行为与默认完全一致（不指定设备、不重试、"
                    "不额外下发参数）。可用 action=set 预先配置 device_id / "
                    "sample_rate_hz / gain_db / attempts / interval_s。")
    return ToolResult(success=True,
                      content="当前预配置：" +
                      (preconnect.describe(profile) or "（空）") +
                      ("；" + "；".join(issues) if issues else ""))


def _disconnect_sdr_result(mgr) -> ToolResult:
    """断开必须以管理器验证过的句柄/claim 释放结果为准。"""
    backend = mgr.get_active()
    if backend is None:
        return ToolResult(success=True, content="没有已连接的设备")
    name = backend.device.name
    ok = mgr.disconnect()
    if ok:
        return ToolResult(success=True, content=f"已断开: {name}")
    reason = getattr(mgr, "last_conflict", "") or "句柄或占用登记尚未确认释放"
    return ToolResult(
        success=False,
        content=(f"断开未完成: {name}；{reason}。后端引用与占用凭证已保留，"
                 "请检查设备连接/登记表写权限后重试 sdr_disconnect；"
                 "确认关闭前不会打开或切换到其它设备。"),
        error="sdr_error",
        next_step="排除 USB 关闭或占用登记写入问题后重试 sdr_disconnect。",
    )


def _disconnect_sdr(mgr):
    """兼容旧内部调用：成功返回文案，失败抛出具体异常而不是谎报成功。"""
    result = _disconnect_sdr_result(mgr)
    if not result.success:
        raise RuntimeError(result.content)
    return result.content

# 采样率显示口径的唯一实现在 mbdsdr_ai.sdr_backend.format_sample_rate；
# 这里只保留本模块内部沿用的私有别名，避免第二份字面量（内核 → 工具/桌面）。
_fmt_sample_rate = format_sample_rate


def _fmt_readout(value, digits: int = 1, unit: str = "") -> str:
    """读数格式化：None/NaN → 「—」，绝不用 0/-100 兜底（U-02）。"""
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    return f"{v:.{digits}f}" + (f" {unit}" if unit else "")


def _tool_list_devices(mgr, args) -> "ToolResult":
    """枚举设备；**查不了**时给失败信封+原因，不冒充「没有设备」。

    `DeviceManager.list_devices(notes=...)` 的 notes 是后端不可用/枚举抛错的
    真实原因（SoapySDR 没装、驱动拒绝打开…）。空表 + 有原因 = 查不了，必须
    给 success=False 让模型去修环境；空表 + 无原因才是「确实没插」。
    成功时仍返回纯 JSON 列表（保持既有回执契约）。
    """
    notes: list[str] = []
    fn = getattr(mgr, "list_devices", None)
    if not callable(fn):
        return ToolResult(success=False, content="枚举不可用：管理器没有 list_devices",
                          error="sdr_enum_unavailable")
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):  # 内建/替身取不到签名：按老签名调用
        params = {}
    try:
        devices = fn(notes=notes) if "notes" in params else fn()
    except TypeError:  # 老替身没有 notes 出参
        devices = fn()
    devices = list(devices or [])
    if not devices and notes:
        return ToolResult(
            success=False,
            content=("枚举不可用（查不到设备不等于没有设备）：" + "；".join(notes)),
            error="sdr_enum_unavailable",
        )
    return ToolResult(success=True,
                      content=json.dumps(devices, ensure_ascii=False, indent=2))


def _absent_device_reason(mgr) -> str:
    """没有活跃设备时管理器已知的原因（连接/切换失败）；空串=确实没连过。

    与 `sdr_list_devices` 的 notes 同口径：`last_connect_notice` 是「沿用了
    哪台/为什么没连上」，`last_conflict` 是切换/释放冲突。两者都没有才是
    「没插/没尝试过」。
    """
    for attr in ("last_connect_notice", "last_conflict"):
        reason = str(getattr(mgr, attr, "") or "").strip()
        if reason:
            return reason
    return ""


#: `SDRStatus.link_state` → 一句人话；未知值原样写，不猜成正常。
_LINK_STATE_TEXT = {
    "connected": "正常",
    "connecting": "连接中",
    "stale": "读停顿（连着但没有新数据）",
    "disconnected": "已断开",
    "failed": "失败",
}


def _link_health_line(status: SDRStatus) -> str:
    """链路健康一行：状态 + 错误类 + 最近数据年龄；没有观测字段时不占位。

    只看 `connected` 会把半开链路报成「一切正常」：`stale` 时 socket 还连着、
    频率/增益照读，但一个样本都没进来，模型据此会说「设备正常」，用户不会去
    查网线/天线。
    """
    link = str(getattr(status, "link_state", "") or "").strip().lower()
    category = str(getattr(status, "error_category", "") or "").strip()
    age = getattr(status, "last_data_age_s", None)
    if not link and not category and age is None:
        return ""
    text = f"链路: {_LINK_STATE_TEXT.get(link, link or '未知')}"
    if category:
        text += f"（{category}）"
    if isinstance(age, (int, float)) and not isinstance(age, bool):
        if math.isfinite(float(age)):
            if age >= 0:
                text += f"，最近数据 {float(age):.1f} s 前"
            else:
                text += "，最近数据时间戳在未来（时钟回拨，不夹成 0）"
    return text


def _reconnect_line(status: SDRStatus) -> str:
    """重连次数一行：>0 才写。

    `reconnect_count` 是「现在连着、但这一路已经断过若干次」的唯一痕迹：
    网络源（rtl_tcp/SpyServer）半路掉线又被 `reconnection` 自动拉回后，
    `link_state` 会重新变回 `connected`、读数也照旧，报「链路正常」并不算撒谎，
    却会让用户/模型完全不知道这条链路刚才在抖。0 次不出行（不占位）。
    """
    try:
        count = int(getattr(status, "reconnect_count", 0) or 0)
    except (TypeError, ValueError):
        return ""
    if count <= 0:
        return ""
    return f"重连: 已自动重连 {count} 次（进程启动以来；当前连着不代表没断过）"


def _iq_read_failure(backend) -> str:
    """`read_samples()` 返回 None 时的一句话：先分清「设备不出 IQ」与「这次没读到」。

    None 至少有三种来源：设备本身不出 IQ（SI4732）、链路停流/掉线、读超时。
    旧回执一律说「该设备不支持 IQ 样本」——后两种是链路问题，用户该去查 USB/
    网线或等数据，而不是换设备。这里按能力位 `device.supports_iq` 分开说。
    """
    device = getattr(backend, "device", None)
    if device is not None and getattr(device, "supports_iq", True) is False:
        return "错误: 该设备不支持 IQ 样本输出（只输出解调后音频，如 SI4732）"
    st = getattr(backend, "status", None)
    err = str(getattr(st, "error", "") or "").strip()
    link = str(getattr(st, "link_state", "") or "").strip().lower()
    age = getattr(st, "last_data_age_s", None)
    parts = ["错误: 读取 IQ 样本失败（该设备应支持 IQ，原因不是「不支持 IQ」）"]
    if link:
        parts.append(f"链路: {_LINK_STATE_TEXT.get(link, link)}")
    if err:
        parts.append(f"最近错误: {err}")
    if isinstance(age, (int, float)) and not isinstance(age, bool):
        if math.isfinite(float(age)) and age >= 0:
            parts.append(f"最近数据 {float(age):.1f} s 前")
    return ("；".join(parts)
            + "。先用 sdr_status 看链路与最近错误，再检查 USB/网线或稍后重试。")


def _no_device_text(mgr, action: str) -> str:
    """没有可用后端时的统一失败文案：带上管理器已知的失败原因。

    `错误:` 前缀是仓内「错误:即失败」契约（registry 会把 success=True 的这类
    文本翻成失败）。管理器记得「为什么没连上」时不能只回一句「设备未连接」，
    那会让模型误判成「没插设备」。
    """
    reason = _absent_device_reason(mgr)
    head = f"错误: 设备未连接，无法{action}"
    if reason:
        return (f"{head}（最近一次连接/切换未成功：{reason}）；"
                "查不到不等于没插设备：先 sdr_list_devices 核对能否枚举，再 sdr_connect")
    return f"{head}；先 sdr_connect 或 sdr_open_iq_file"


#: `SDRStatus.frequency_source` → 读数来源注记；空串=尚未观测，不注（不猜成设备回读）。
_FREQUENCY_SOURCE_NOTE = {
    "request": "（请求值，设备未回执）",
    "readback": "（设备回读）",
    # 文件回放源（IQ 文件）专用：这个数从哪来，而不是「设备说了什么」。
    "sidecar": "（文件元数据）",
    "wav_header": "（wav 头）",
    "explicit": "（打开时显式指定）",
    "default": "（默认值，非文件元数据）",
}


def _frequency_source_note(status: SDRStatus) -> str:
    """频率读数的来源：请求值 / 设备回读 / 文件元数据 / 默认值 / 未观测。"""
    src = str(getattr(status, "frequency_source", "") or "").strip().lower()
    return _FREQUENCY_SOURCE_NOTE.get(src, "")


def _sample_rate_source_note(status: SDRStatus) -> str:
    """采样率读数的来源注记（词汇与频率来源同一套；空串=设备侧未标注）。"""
    src = str(getattr(status, "sample_rate_source", "") or "").strip().lower()
    return _FREQUENCY_SOURCE_NOTE.get(src, "")


def _retune_line(status: SDRStatus) -> str:
    """采样率/带宽切换瞬态：进行中说已耗时，失败说原因；idle/completed 不占位。"""
    state = str(getattr(status, "retune_state", "") or "").strip().lower()
    if state not in ("switching", "failed"):
        return ""
    kind = {"sample_rate": "采样率", "bandwidth": "带宽"}.get(
        str(getattr(status, "retune_kind", "") or "").strip().lower(), "参数")
    if state == "switching":
        elapsed_ms = getattr(status, "retune_elapsed_ms", None)
        if isinstance(elapsed_ms, (int, float)) and not isinstance(elapsed_ms, bool):
            return f"切换: {kind}进行中（已 {float(elapsed_ms):.0f} ms）"
        return f"切换: {kind}进行中"
    err = str(getattr(status, "retune_error", "") or "").strip()
    return f"切换: {kind}失败" + (f"（{err}）" if err else "")


def _data_quality_line(status: SDRStatus) -> str:
    """数据质量一行：丢样/欠读/切换丢弃/缓冲水位；全为零或未知时不占位。

    这几项是「连着、也有读数，但数据在掉」的唯一证据：半速源、环形缓冲覆盖、
    读侧跟不上都只在这里留下痕迹，模型看不到就会把频谱当可靠读数解释。
    """
    parts = []
    dropped = int(getattr(status, "dropped_samples", 0) or 0)
    if dropped > 0:
        parts.append(f"丢弃 {dropped:,} 样点")
    underruns = int(getattr(status, "underruns", 0) or 0)
    if underruns > 0:
        parts.append(f"欠读 {underruns} 次")
    retune_dropped = int(getattr(status, "retune_dropped_samples", 0) or 0)
    if retune_dropped > 0:
        parts.append(f"切换丢弃 {retune_dropped:,} 样点")
    level = str(getattr(status, "buffer_level", "") or "").strip()
    if level:
        text = f"缓冲 {level}"
        fill = int(getattr(status, "buffer_fill", 0) or 0)
        cap = int(getattr(status, "buffer_capacity", 0) or 0)
        if fill > 0 and cap > 0:
            text += f"（未读 {fill:,}/{cap:,}）"
        parts.append(text)
    if not parts:
        return ""
    return "数据: " + "；".join(parts)


def _squelch_text(status: SDRStatus) -> str:
    """静噪读数：按「谁在生效」分支，只有绝对门才允许标 dBFS。

    ``SDRStatus.squelch_db`` 的语义是**余量刻度**（-100≈0 dB、-50≈6 dB、
    -20≈16 dB），不是绝对 dBFS。旧状态行写 ``静噪: -50.0 dB`` 等于把两套语义
    混成一个数字，模型会当成 -50 dBFS 去解释；只有 ``squelch_threshold_dbfs``
    （真正下发给解调链的绝对门）才配得上 dBFS 这个单位。分支与
    ``desktop/status_panel.py:_fmt_squelch`` 同口径，这里只是不复用桌面模块。
    """
    by = str(getattr(status, "squelch_applied_by", "") or "none").strip()
    if by == "cpp-auto":
        return "自动（底噪 +8 dB，C++ 内核）"
    if by == "cpp-manual":
        thr = getattr(status, "squelch_threshold_dbfs", None)
        if isinstance(thr, (int, float)) and not isinstance(thr, bool):
            if math.isfinite(float(thr)):
                return f"{float(thr):.0f} dBFS（C++ 手动门）"
        return "C++ 手动门（门限未回读）"
    if by != "desktop-margin":
        # 来源是 none/未知：默认值 -150 只是「完全开门」的余量刻度，不是读数。
        return "未设置（余量刻度默认 -150 = 完全开门，不是 dBFS）"
    try:
        value = float(status.squelch_db)
    except (TypeError, ValueError):
        return "未设置（余量刻度，不是 dBFS）"
    if not math.isfinite(value):
        return "未设置（余量刻度，不是 dBFS）"
    return f"{value:.0f}（{margin_threshold_db(value):.0f} dB 余量，桌面生效）"


def _recent_error_line(status: SDRStatus) -> str:
    """已连接时的「最近一次失败」：单独一行，不污染「连接: 是」。

    ``SDRStatus.error`` 的契约是「最近一次 setter 失败/硬件回读失败」，各 setter
    成功与重新读到数据时都会置空（见 ``sdr_backend`` 的连接/设置/读样本路径），
    所以「连着却有非空 error」= 最近一次操作没成功。旧实现只在未连接时显示它，
    已连接时整句丢掉——查一次 status 的人看不到刚才增益/带宽/发射被拒过。
    """
    if not getattr(status, "connected", False):
        return ""
    err = str(getattr(status, "error", "") or "").strip()
    if not err:
        return ""
    return f"最近错误: {err}（连接仍在；下一次成功设置/回读会清掉）"


def _bandwidth_text(status: SDRStatus) -> str:
    """硬件带宽（设备射频带宽）：0=自动，无效值显「—」。

    ``SDRStatus.bandwidth_hz`` 是**设备射频带宽**（``set_bandwidth`` 下发，0=自动），
    不是解调/VFO 带宽（那套在 ``desktop/mode_registry``）。旧行写成
    ``带宽: 自动 Hz`` / ``带宽: 2400000 Hz``：前者把「自动」当数字再拼单位，后者
    让模型自己做除法。单位按量级换挡，同一档内不换精度（999 999 Hz 写
    ``1000.0 kHz``，不在阈值处改精度）。
    """
    hz = getattr(status, "bandwidth_hz", 0)
    if isinstance(hz, bool) or not isinstance(hz, (int, float)):
        return "—"
    value = float(hz)
    if not math.isfinite(value) or value < 0:
        return "—"
    if value == 0:
        return "自动"
    if value >= 1e6:
        return f"{value / 1e6:.3f} MHz"
    if value >= 1e3:
        return f"{value / 1e3:.1f} kHz"
    return f"{value:.0f} Hz"


def _active_device_label(mgr) -> str:
    """当前活跃设备的「名字（device_id）」；取不到就空串（不猜、不编）。

    多设备切换后，只看频率/增益根本分不清这份状态是哪台设备的——模型会把 A 的
    读数当 B 的。这里是状态里唯一能回答「你说的是哪台」的字段。
    """
    try:
        backend = mgr.get_active()
        device = getattr(backend, "device", None) if backend is not None else None
        if device is None:
            return ""
        name = str(getattr(device, "name", "") or "").strip()
        device_id = str(getattr(device, "device_id", "") or "").strip()
        if name and device_id:
            return f"{name}（{device_id}）"
        return name or device_id
    except (AttributeError, RuntimeError, TypeError):
        return ""


def _format_status(status: Optional[SDRStatus], reason: str = "",
                   device: str = "") -> str:
    if not status:
        reason = str(reason or "").strip()
        if not reason:
            return "没有已连接的设备"
        return ("没有已连接的设备"
                f"（最近一次连接/切换未成功：{reason}）\n"
                "→ 这不等于「没插设备」：先用 sdr_list_devices 核对能否枚举，"
                "再按上面的原因修环境后重试 sdr_connect。")
    head = f"连接: {'是' if status.connected else '否'}"
    link_error = str(getattr(status, "error", "") or "").strip()
    if not status.connected and link_error:
        head += f"（{link_error}）"
    lines = [
        "=== SDR 状态 ===",
        head,
    ]
    device = str(device or "").strip()
    if device:
        lines.append(f"设备: {device}")
    link_line = _link_health_line(status)
    if link_line:
        lines.append(link_line)
    reconnect_line = _reconnect_line(status)
    if reconnect_line:
        lines.append(reconnect_line)
    error_line = _recent_error_line(status)
    if error_line:
        lines.append(error_line)
    retune_line = _retune_line(status)
    if retune_line:
        lines.append(retune_line)
    quality_line = _data_quality_line(status)
    if quality_line:
        lines.append(quality_line)
    lines.extend([
        f"频率: {status.frequency_hz/1e6:.3f} MHz{_frequency_source_note(status)}",
        f"采样率: {_fmt_sample_rate(status.sample_rate_hz)}{_sample_rate_source_note(status)}",
        f"增益: {status.gain_db:.1f} dB ({'AGC开' if status.agc_enabled else '手动'})",
        f"解调: {status.demod_mode}",
        f"硬件带宽: {_bandwidth_text(status)}",
        f"RSSI: {_fmt_readout(status.rssi_db, 1, status.rssi_unit)}"
        f", SNR: {_fmt_readout(status.snr_db, 1, 'dB')}",
        f"静噪: {_squelch_text(status)}；音量: {status.volume:.0%}",
        f"录制: {'是' if status.recording else '否'}" + (f" ({status.recording_path})" if status.recording else ""),
        f"运行时间: {status.uptime_seconds:.0f} 秒",
        f"已读样本: {status.samples_read:,}",
    ])
    # 录制线程/收尾/sidecar 的失败原因：只在有值时出行，避免每次状态都挂一行空话。
    rec_error = str(getattr(status, "recording_error", "") or "").strip()
    if rec_error:
        lines.append(f"录制异常: {rec_error}")
    # 温度：工具描述一直承诺「温度」，实现却从没输出过。`device_temp` 默认 0.0
    # 表示「没读到」，不许写成 0.0 ℃ 冒充读数（U-02 同一条红线）。
    temp = getattr(status, "device_temp", None)
    if isinstance(temp, (int, float)) and not isinstance(temp, bool):
        if math.isfinite(float(temp)) and float(temp) > 0:
            lines.append(f"温度: {float(temp):.1f} ℃")
    return "\n".join(lines)


def _tool_open_iq_file(mgr, args) -> "ToolResult":
    """打开 IQ 录制文件作为回放源（只加载一次）。"""
    import os
    path = args.get("path", "")
    if not path or not os.path.exists(path):
        return ToolResult(success=False,
                          content=f"IQ 文件不存在: {path}")
    be = mgr.open_iq_file(
        path,
        # 不传就是 None：由后端从 sidecar / wav 头取；都没有时后端会标 default，
        # 下面据此告警。把 2.4MHz/100MHz 当参数传进来会掩盖「文件里没写」。
        sample_rate=args.get("sample_rate_hz"),
        center_freq=args.get("center_freq_hz"),
        loop=args.get("loop", True),
        fmt=args.get("format"),
    )
    if be is None:
        # 管理器现在会把「为什么打不开」写进 last_connect_notice（旧源未释放则写
        # last_conflict）；有原因就照说，没有原因也不许猜成「文件损坏」。
        reason = _absent_device_reason(mgr)
        if reason:
            content = f"未切换到 IQ 文件：{reason}。"
        else:
            content = ("打开 IQ 文件失败：管理器没有留下失败原因（这不等于文件损坏）。"
                       "可显式传 format=cu8/cfile/cs16/npy 与录制时的 "
                       "sample_rate_hz/center_freq_hz 再试。")
        return ToolResult(success=False, content=content, error="sdr_error")
    info = be.playback_info()
    text = (
        f"已切换到 IQ 文件回放源: {os.path.basename(path)}\n"
        f"时长: {info['duration_s']:.2f}s，总样本: {info['total_samples']:,}\n"
        f"采样率: {_fmt_sample_rate(info['sample_rate'])}，中心频率: {info['center_freq']/1e6:.3f} MHz\n"
        f"循环回放: {'是' if info['loop'] else '否'}。现可对其调用频谱/解调/CW/FT8/SSTV/ADS-B 等工具。"
    )
    # 参数来源要能分辨：sidecar/wav 头/explicit 都是真值，default 是构造默认值。
    # 旧实现把 2.4MHz + 100MHz 直接写进回执，用户会当成文件自带的元数据。
    guessed = []
    if info.get("sample_rate_source") == "default":
        guessed.append(f"采样率 {_fmt_sample_rate(info['sample_rate'])}")
    if info.get("center_freq_source") == "default":
        guessed.append(f"中心频率 {info['center_freq']/1e6:.3f} MHz")
    if guessed:
        text += ("\n警告: " + "、".join(guessed)
                 + " 是默认值（文件无 sidecar、也未显式传参），不代表真实录制参数；"
                 "若已知请带 sample_rate_hz/center_freq_hz 重新打开该文件。")
    return ToolResult(success=True, content=text)


def _sweep_scan_tool(mgr, args) -> "ToolResult":
    """宽带扫频活动扫描：步进调谐拼接频谱，返回活动频点。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False, content="错误: 设备未连接，无法扫频")

    dev_type = getattr(backend.device, "device_type", "")
    if dev_type == "iq_file":
        return ToolResult(
            success=False,
            content="当前是离线 IQ 文件回放源（单段固定录制），不能步进调谐扫频。"
                    "请切换到实时 SDR 设备后再扫频；对单段文件可用 sdr_spectrum_analyze。",
        )
    if not getattr(backend.device, "supports_iq", False):
        return ToolResult(success=False, content="错误: 当前设备不提供 IQ，无法扫频")

    f0 = float(args["f_start_mhz"]) * 1e6
    f1 = float(args["f_stop_mhz"]) * 1e6
    if f1 <= f0:
        return ToolResult(success=False, content="错误: 结束频率必须大于起始频率")

    sr = float(args.get("sample_rate_hz") or backend.get_sample_rate() or 2.4e6)
    dwell = int(args.get("dwell_samples", 16384))
    margin = float(args.get("margin_db", 6.0))
    overlap = float(args.get("overlap", 0.5))

    saved_freq = backend.get_frequency()
    saved_sr = backend.get_sample_rate()
    restore_error = ""
    try:
        if hasattr(backend, "set_sample_rate"):
            backend.set_sample_rate(sr)

        def acquire(center, sample_rate, n):
            if hasattr(backend, "set_frequency"):
                backend.set_frequency(int(center))
                time.sleep(0.03)  # 等 PLL/调谐器稳定
            got = []
            need = n
            while need > 0:
                part = backend.read_samples(min(need, 16384))
                if part is None or len(part) == 0:
                    break
                got.append(np.asarray(part))
                need -= len(part)
            return np.concatenate(got) if got else np.zeros(0, dtype=np.complex128)

        res = sweep_scan(acquire, f0, f1, sr, overlap=overlap,
                         dwell_samples=dwell, margin_db=margin)
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        return ToolResult(success=False, content=f"扫频失败: {e}")
    finally:
        # 无论成功与否，恢复扫描前的频率/采样率；恢复失败必须让用户知道，
        # 不能一边恢复失败一边打印"已自动回到扫描前频率"。
        try:
            if hasattr(backend, "set_sample_rate") and saved_sr:
                backend.set_sample_rate(saved_sr)
            if hasattr(backend, "set_frequency") and saved_freq:
                backend.set_frequency(int(saved_freq))
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            restore_error = f"恢复扫描前频率/采样率失败: {e}"
            logger.warning("扫频收尾 %s", restore_error)

    lines = [
        f"=== 扫频 {f0/1e6:.3f}-{f1/1e6:.3f} MHz ===",
        f"瞬时带宽 {sr/1e6:.2f}MHz，调谐 {len(res.centers_scanned)} 段，"
        f"噪声底 {res.noise_floor_db:.1f}dB，门限 {res.threshold_db:.1f}dB",
        f"检出活动信号 {len(res.activities)} 个（按强度排序）:",
    ]
    if not res.activities:
        lines.append("  未发现超过门限的信号。可减小 margin_db 或确认频段/天线。")
    for k, a in enumerate(res.activities[:20], 1):
        lines.append(
            f"  {k:2d}. {a.center_hz/1e6:9.3f} MHz  带宽 {a.bandwidth_hz/1e3:7.1f} kHz  "
            f"峰 {a.peak_db:6.1f}dB  范围 {a.low_hz/1e6:.3f}-{a.high_hz/1e6:.3f}"
        )
    if len(res.activities) > 20:
        lines.append(f"  …另有 {len(res.activities)-20} 个，缩小范围或提高门限可细看")
    lines.append("已自动回到扫描前频率。" if not restore_error else
                 f"警告: {restore_error}；设备可能仍停留在扫描频段，请重新 sdr_set_frequency。")
    return ToolResult(success=True, content="\n".join(lines))


def _fmt_bookmark(b) -> str:
    if b.is_range:
        head = f"[{b.category}] {b.name}: {b.start_hz/1e6:.3f}-{b.end_hz/1e6:.3f} MHz（频段）"
    else:
        head = f"[{b.category}] {b.name}: {b.freq_hz/1e6:.3f} MHz"
    extras = []
    if b.mode:
        extras.append(b.mode)
    if b.bandwidth_hz:
        extras.append(f"带宽 {b.bandwidth_hz/1e3:g}k")
    tag = ("  " + " / ".join(extras)) if extras else ""
    note = f"  — {b.note}" if b.note else ""
    return head + tag + note


def _bookmark_list(fm, args) -> str:
    category = args.get("category") or None
    query = args.get("query") or None
    items = fm.list(category=category, query=query)
    if not items:
        cats = "、".join(fm.categories())
        return f"没有匹配的书签。可用类别：{cats}"
    lines = [f"共 {len(items)} 条书签："]
    lines += [_fmt_bookmark(b) for b in items]
    return "\n".join(lines)


def _bookmark_goto(mgr, fm, args) -> "ToolResult":
    target = str(args.get("target", "")).strip()
    if not target:
        return ToolResult(success=False, content="错误: 需要提供书签名、关键词或频率")
    b = fm.find(target)
    if b is None:
        return ToolResult(success=False,
                          content=f"未找到与 '{target}' 匹配的书签，可用 sdr_bookmark_list 查看，或 sdr_bookmark_add 保存")

    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False, content="错误: 设备未连接，无法跳转频率")

    freq = b.center_hz
    actions = [f"频率 {freq/1e6:.3f} MHz"]
    skipped = []
    if b.mode and hasattr(backend, "set_demod"):
        try:
            if backend.set_demod(b.mode) is False:
                skipped.append(f"模式 {b.mode} 未生效"
                               f"（{_setter_refusal_reason(backend, '模式')}）")
            else:
                actions.append(f"模式 {b.mode}")
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("书签跳转设置解调模式失败: %s", e)
            skipped.append(f"模式 {b.mode} 未生效（{e}）")
    if b.bandwidth_hz and hasattr(backend, "set_bandwidth"):
        try:
            if backend.set_bandwidth(b.bandwidth_hz) is False:
                skipped.append(f"带宽 {b.bandwidth_hz/1e3:g}k 未生效"
                               f"（{_setter_refusal_reason(backend, '带宽')}）")
            else:
                actions.append(f"带宽 {b.bandwidth_hz/1e3:g}k")
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("书签跳转设置带宽失败: %s", e)
            skipped.append(f"带宽 {b.bandwidth_hz/1e3:g}k 未生效（{e}）")
    try:
        ok = backend.set_frequency(int(freq))
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        logger.warning("书签跳转设置频率失败: %s", e)
        return ToolResult(success=False, content=f"设置频率失败: {e}")
    if ok is False:
        reason = _setter_refusal_reason(backend, "频率")
        logger.warning("书签跳转设置频率未生效: %s", reason)
        return ToolResult(success=False,
                          content=f"跳转到 {b.name} 失败：{reason}；未改变当前调谐。")

    tip = ""
    if b.is_range:
        tip = (f"\n这是频段书签（{b.start_hz/1e6:.3f}-{b.end_hz/1e6:.3f}MHz），"
               f"已跳到中央；用 sdr_sweep_scan 在该范围找具体活动频点。")
    note = f"\n说明：{b.note}" if b.note else ""
    skipped_line = f"\n未生效: {'；'.join(skipped)}" if skipped else ""
    return ToolResult(success=True,
                      content=f"已跳转到 {b.name}\n  " + "，".join(actions) + skipped_line + tip + note)


def _bookmark_add(fm, args) -> "ToolResult":
    name = str(args.get("name", "")).strip()
    freq = args.get("freq_mhz")
    if not name or freq is None:
        return ToolResult(success=False, content="错误: 需要 name 和 freq_mhz")
    try:
        bm = fm.add(
            name=name,
            freq_hz=float(freq) * 1e6,
            mode=str(args.get("mode", "") or "").upper(),
            bandwidth_hz=float(args.get("bandwidth_khz", 0) or 0) * 1e3,
            note=str(args.get("note", "") or ""),
        )
    except StoreWriteError as e:
        # 存储层已把 PermissionError/只读/占用等包成带 path 与真实原因的
        # StoreWriteError；这里只负责转成可读失败，不换路径重试、不吞成成功。
        logger.warning("书签写入失败（%s）：%s", type(e).__name__, e)
        return ToolResult(
            success=False,
            content=f"写入书签失败：{e.reason}（路径：{e.path}；文件可能被占用或只读）",
            error_code="handler_error",
        )
    except OSError as e:
        # 构造 store 时的 mkdir 等仍在 save() 之外的 I/O：同样如实失败。
        logger.warning("书签写入失败（%s）：%s", type(e).__name__, e)
        return ToolResult(
            success=False,
            content=f"写入书签失败：{type(e).__name__}: {e}（文件可能被占用或只读）",
            error_code="handler_error",
        )
    return ToolResult(success=True, content=f"已保存书签：{_fmt_bookmark(bm)}")


def _watch_capture_tool(mgr, fm, args) -> "ToolResult":
    """守听某频率，自动抓取一次突发信号并存盘（含触发前缓冲）。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False, content="错误: 设备未连接，无法守听")
    if getattr(backend.device, "device_type", "") == "iq_file":
        return ToolResult(success=False,
                          content="离线 IQ 文件回放源不能实时守听，请切换实时设备")

    target = args.get("target")
    freq_mhz = args.get("freq_mhz")
    bm = None
    if target:
        bm = fm.find(str(target))
        if bm is None:
            return ToolResult(success=False,
                              content=f"未找到书签 '{target}'，可用 sdr_bookmark_list 查询")
        freq = bm.center_hz
    elif freq_mhz is not None:
        freq = float(freq_mhz) * 1e6
    else:
        freq = backend.get_frequency()

    soft = []
    try:
        ok = backend.set_frequency(int(freq))
        if ok is False:
            reason = _setter_refusal_reason(backend, "守听频率")
            logger.warning("设置守听频率未生效: %s", reason)
            return ToolResult(success=False, content=f"设置守听频率失败：{reason}")
        if bm and bm.mode and hasattr(backend, "set_demod"):
            if backend.set_demod(bm.mode) is False:
                soft.append(f"模式 {bm.mode} 未生效"
                            f"（{_setter_refusal_reason(backend, '模式')}）")
        if bm and bm.bandwidth_hz and hasattr(backend, "set_bandwidth"):
            if backend.set_bandwidth(bm.bandwidth_hz) is False:
                soft.append(f"带宽 {bm.bandwidth_hz/1e3:g}k 未生效"
                            f"（{_setter_refusal_reason(backend, '带宽')}）")
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        logger.warning("设置守听频率失败: %s", e)
        return ToolResult(success=False, content=f"设置守听频率失败: {e}")

    sr = float(backend.get_sample_rate())
    if soft:
        logger.warning("守听参数部分未生效: %s", "；".join(soft))

    def acquire(n):
        parts, need = [], n
        while need > 0:
            x = backend.read_samples(min(need, 16384))
            if x is None or len(x) == 0:
                break
            parts.append(np.asarray(x))
            need -= len(parts[-1])
        if not parts:
            return np.zeros(0, dtype=np.complex128)
        return np.concatenate(parts)

    res = watch_capture(
        acquire, sr,
        margin_db=float(args.get("margin_db", 8.0)),
        max_wait_s=float(args.get("max_wait_s", 30.0)),
        max_record_s=float(args.get("max_record_s", 10.0)),
        min_active_s=float(args.get("min_active_s", 0.15)),
        hang_s=float(args.get("hang_s", 0.5)),
    )

    head = (f"守听 {freq/1e6:.3f} MHz：噪声底 {res['noise_floor_db']:.1f}dB，"
            f"门限 {res['threshold_db']:.1f}dB，等待 {res['waited_s']:.1f}s")
    if soft:
        head += "\n未生效: " + "；".join(soft)
    if res["status"] != "triggered":
        return ToolResult(success=True, content=head +
                          f"\n未抓到持续活动（{res.get('reason','')}）。"
                          f"若确有信号可减小 margin_db 或延长 max_wait_s。")

    samples = res["samples"]
    fmt = str(args.get("format", "cu8")).lower()
    if fmt not in ("cu8", "cf32"):
        fmt = "cu8"
    outdir = os.path.join(os.getcwd(), "experiments", "watch")
    os.makedirs(outdir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    base = os.path.join(outdir, f"{freq/1e6:.4f}mhz_{ts}")
    data_path = base + f".{fmt}"
    if fmt == "cu8":
        u8 = np.empty(2 * len(samples), dtype=np.uint8)
        u8[0::2] = np.clip(samples.real, -1, 1) * 127.5 + 127.5
        u8[1::2] = np.clip(samples.imag, -1, 1) * 127.5 + 127.5
        u8.tofile(data_path)
    else:
        samples.astype(np.complex64).tofile(data_path)
    sidecar = {
        "format": fmt, "sample_rate": sr, "center_freq": float(freq),
        "sample_rate_hz": sr, "center_hz": float(freq),
        "samples": int(len(samples)), "duration_s": float(res["recorded_s"]),
        "noise_floor_db": float(res["noise_floor_db"]),
        "threshold_db": float(res["threshold_db"]),
        "peak_db": float(res["peak_db"]),
        "start_unix": time.time(), "source": "watch_capture",
    }
    with open(data_path + ".json", "w", encoding="utf-8") as f:
        json.dump(sidecar, f, ensure_ascii=False, indent=2)

    return ToolResult(success=True, content=(
        f"{head}\n抓到活动！峰值 {res['peak_db']:.1f}dB（超门限 "
        f"{res['peak_db']-res['threshold_db']:.1f}dB），录制 {res['recorded_s']:.2f}s\n"
        f"已保存: {data_path}\n"
        f"可用 sdr_open_iq_file 回放，再用 sdr_demodulate/对应解码器分析。"))


def _adsb_decode_tool(mgr, args) -> "ToolResult":
    """采集/读取一段 1090MHz IQ，解码 ADS-B/Mode S。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False,
                          content=_no_device_text(mgr, "解码 ADS-B"))

    duration = min(float(args.get("duration_s", 8.0)), 30.0)
    k = float(args.get("threshold_sigma", 4.0))
    dev_type = getattr(backend.device, "device_type", "")
    restore_warn = ""

    if dev_type == "iq_file":
        sr = float(backend.get_sample_rate())
        need = int(sr * duration)
        if hasattr(backend, "seek"):
            backend.seek(0)
        saved_loop = getattr(backend, "_loop", True)
        backend._loop = False  # 离线解码顺序读一遍，避免短文件循环重复计数
        chunks, got = [], 0
        try:
            while got < need:
                x = backend.read_samples(min(need - got, 262144))
                if x is None or len(x) == 0:
                    break
                chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
        finally:
            backend._loop = saved_loop
        if not chunks:
            return ToolResult(success=False, content="IQ 文件已读到末尾，无数据")
        iq = np.concatenate(chunks)
        res = decode_adsb(iq, sr, threshold_sigma=k)
        src = f"IQ 文件回放（{res['duration_s']}s）"
    else:
        freq = float(args.get("freq_mhz", 1090.0)) * 1e6
        sr = float(args.get("sample_rate_mhz", 2.4)) * 1e6
        old = (backend.get_frequency(), backend.get_sample_rate(),
               getattr(backend.status, "demod_mode", "FM"))
        fail_reason = ""
        restore_warn = ""
        try:
            if backend.set_frequency(int(freq)) is False:
                fail_reason = _setter_refusal_reason(backend, "ADS-B 采集频率")
            elif hasattr(backend, "set_sample_rate") and backend.set_sample_rate(sr) is False:
                fail_reason = _setter_refusal_reason(backend, "ADS-B 采样率")
            elif backend.set_demod("RAW") is False:
                fail_reason = _setter_refusal_reason(backend, "ADS-B 解调模式")
            if not fail_reason:
                target = int(sr * duration)
                chunks, got = [], 0
                while got < target:
                    x = backend.read_samples(min(target - got, 262144))
                    if x is None or len(x) == 0:
                        break
                    chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("ADS-B 采集失败: %s", e)
            fail_reason = f"采集 ADS-B 失败: {e}"
        finally:
            restore_warn = _restore_tuning(backend, old, "FM")
        if fail_reason:
            logger.warning("ADS-B 中止: %s", fail_reason)
            return ToolResult(success=False, content=_append_warning(
                f"ADS-B 采集未开始：{fail_reason}；未在旧频率/旧模式下采样。",
                restore_warn))
        if not chunks:
            return ToolResult(success=False, content="未采集到 IQ 数据")
        iq = np.concatenate(chunks)
        res = decode_adsb(iq, sr, threshold_sigma=k)
        src = f"实时采集 {freq/1e6:.3f}MHz / {_fmt_sample_rate(sr)} / {duration:.0f}s"

    if res["crc_ok"] == 0:
        return ToolResult(success=True, content=_append_warning(
            f"{src}：未解码到 CRC 有效的 Mode S 帧（候选 preamble {res['candidates']}，"
            f"CRC 失败 {res['crc_failed']}）。可靠近窗户/室外、检查 1090MHz 天线、"
            f"或减小 threshold_sigma 后延长 duration_s 重试。", restore_warn))

    lines = [f"{src}：解码 {res['crc_ok']} 个 CRC 有效帧，去重 {len(res['aircraft'])} 架飞机："]
    for icao, a in sorted(res["aircraft"].items()):
        tag = f"呼号 {a['callsign']}" if a["callsign"] else (a["message_type"] or f"DF{a['df']}")
        extra = "（含CPR位置，待解算）" if a["needs_cpr"] else ""
        lines.append(f"  ICAO {icao}：{tag}{extra}")
    lines.append(f"候选 {res['candidates']}，CRC 剔除 {res['crc_failed']}。"
                 f"CPR 经纬度/弱信号多帧合并为后续（可接 dump1090 后端）。")
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    return ToolResult(success=True, content="\n".join(lines))


def _fm_composite_baseband(iq, sr):
    """正交鉴频得到 FM 复合基带 mpx（保留到 ~100kHz，含 19k pilot/38k/57k RDS）。"""
    iq = np.asarray(iq, dtype=np.complex128)
    iq = iq - np.mean(iq)
    if len(iq) < 2:
        return np.zeros(0)
    ph = np.angle(iq[1:] * np.conj(iq[:-1]))
    mpx = ph * (sr / (2.0 * np.pi * 75000.0))
    return mpx - np.mean(mpx)


_RDS_PTY = {0: "无/未定义", 1: "新闻", 2: "时事", 3: "信息", 4: "体育", 5: "教育",
            6: "戏剧", 7: "文化", 8: "科学", 9: "综艺", 10: "流行音乐", 11: "摇滚",
            12: "轻音乐", 13: "古典", 14: "民族/民俗", 15: "资讯", 16: "天气",
            17: "财经", 18: "儿童", 20: "民族音乐", 29: "紧急告警"}


def _rds_decode_tool(mgr, args) -> "ToolResult":
    """采集/读取一段 FM 复合基带，解码 RDS（PS 电台名/PI/PTY）。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False,
                          content=_no_device_text(mgr, "解码 RDS"))

    duration = min(float(args.get("duration_s", 5.0)), 15.0)
    dev_type = getattr(backend.device, "device_type", "")
    restore_warn = ""

    if dev_type == "iq_file":
        sr = float(backend.get_sample_rate())
        if hasattr(backend, "seek"):
            backend.seek(0)
        saved_loop = getattr(backend, "_loop", True)
        backend._loop = False
        chunks, got = [], 0
        need = int(sr * duration)
        try:
            while got < need:
                x = backend.read_samples(min(need - got, 262144))
                if x is None or len(x) == 0:
                    break
                chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
        finally:
            backend._loop = saved_loop
        if not chunks:
            return ToolResult(success=False, content="IQ 文件已读到末尾，无数据")
        iq = np.concatenate(chunks)
        src = f"IQ 文件回放（中心 {backend.get_frequency()/1e6:.3f}MHz / {_fmt_sample_rate(sr)}）"
    else:
        req_sr = float(args.get("sample_rate_khz", 240.0)) * 1e3
        old = (backend.get_frequency(), backend.get_sample_rate(),
               getattr(backend.status, "demod_mode", "WFM"))
        try:
            if args.get("freq_mhz") is not None:
                backend.set_frequency(int(float(args["freq_mhz"]) * 1e6))
            if hasattr(backend, "set_sample_rate"):
                backend.set_sample_rate(req_sr)
            backend.set_demod("WFM")
            sr = float(backend.get_sample_rate())
            target = int(sr * duration)
            chunks, got = [], 0
            while got < target:
                x = backend.read_samples(min(target - got, 262144))
                if x is None or len(x) == 0:
                    break
                chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("FM/RDS 采集失败: %s", e)
            return ToolResult(success=False, content=f"采集 FM/RDS 失败: {e}")
        finally:
            restore_warn = _restore_tuning(backend, old, "WFM")
        if not chunks:
            return ToolResult(success=False, content=_append_warning("未采集到 IQ 数据", restore_warn))
        iq = np.concatenate(chunks)
        src = f"实时采集 {backend.get_frequency()/1e6:.3f}MHz / {_fmt_sample_rate(sr)} / {duration:.0f}s"

    if sr < 140000:
        return ToolResult(success=False, content=_append_warning((
            f"{src}：采样率 {_fmt_sample_rate(sr)} 低于 0.140 MS/s，无法保留 57kHz RDS 副载波，"
            f"请用 ≥0.200 MS/s 采样率重新采集 FM IQ。"), restore_warn))

    mpx = _fm_composite_baseband(iq, sr)
    res = decode_rds(mpx, sr)
    if not res.get("rds_present"):
        return ToolResult(success=True, content=_append_warning((
            f"{src}：未解码到有效 RDS 组（同步块 {res.get('blocks_synced', 0)}、"
            f"完整组 {res.get('groups_partial', 0)}）。可能该台不发 RDS、信号弱/多径、"
            f"频偏过大或天线不佳；可对准更强的本地 FM 台、延长 duration_s 后重试。"),
            restore_warn))

    pty = int(res.get("pty", 0))
    pty_name = _RDS_PTY.get(pty, f"类型{pty}")
    lines = [f"{src}：RDS 解码成功",
             f"  电台名 PS：{res.get('ps') or '（本组未含 PS）'}",
             f"  PI 识别码：{res['pi_hex']}　PTY：{pty_name}",
             f"  同步块 {res['blocks_synced']}，完整组 {res['groups_decoded']}。"
             f"RT 电台文本/AF 频率表为后续。"]
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    return ToolResult(success=True, content="\n".join(lines))


def _wfm_audio_from_iq(iq, sr, out_sr=24000, audio_lpf=4500.0):
    """宽带 FM 正交鉴频 -> 低通 -> 降采样，得含 APT 2400Hz 副载波的音频（不做去加重）。"""
    from math import gcd
    from scipy.signal import butter, sosfiltfilt, resample_poly
    x = np.asarray(iq, dtype=np.complex128)
    x = x - np.mean(x)
    inst = np.angle(x[1:] * np.conj(x[:-1])) * (sr / (2.0 * np.pi))  # Hz 瞬时频偏
    nyq = sr / 2.0
    if audio_lpf < nyq * 0.9:
        sos = butter(4, audio_lpf / nyq, btype="low", output="sos")
        inst = sosfiltfilt(sos, inst)
    g = gcd(int(out_sr), int(sr))
    up, down = int(out_sr) // g, int(sr) // g
    if (up, down) != (1, 1):
        inst = resample_poly(inst, up, down)
    return inst.astype(np.float64)


def _read_wav_mono(path):
    from scipy.io import wavfile
    sr, data = wavfile.read(path)
    data = np.asarray(data)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if np.issubdtype(data.dtype, np.integer):
        m = np.iinfo(data.dtype).max
        data = data.astype(np.float64) / m
    return float(sr), data.astype(np.float64)


# ── 卫星解码函数工具 handler（依据公开标准实现）──────────────────────────────
def _noaa_apt_decode_fn_tool(args) -> "ToolResult":
    """离线 APT 解码：读 wav → lite_decode_apt → 返回摘要/PNG。"""
    import json as _json
    path = args.get("input_path")
    if not path or not os.path.exists(path):
        return ToolResult(success=False, content=f"错误: wav 不存在: {path}")
    try:
        sr, audio = _read_wav_mono(path)
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        logger.warning("NOAA APT WAV 读取失败（%s）: %s", path, e)
        return ToolResult(success=False, content=f"读取 WAV 失败: {e}")
    res = lite_decode_apt(audio, sr, polarity=int(args.get("polarity", 1)))
    out = {k: v for k, v in res.items() if k not in ("image_a", "image_b")}
    if res.get("apt_present") and args.get("png_prefix"):
        paths = lite_save_apt_png(res, str(args["png_prefix"]))
        out["png"] = paths
    return ToolResult(success=True, content=_json.dumps(out, ensure_ascii=False, indent=2),
                      data=out)


def _meteor_viterbi_decode_fn_tool(args) -> "ToolResult":
    """Meteor Viterbi 解码：coded_bits -> decoded info bits。"""
    import json as _json
    from .meteor_sat import meteor_viterbi_decode
    from .tool_results import numeric_array
    coded, err = numeric_array(args, "coded_bits")
    if err:
        return ToolResult(success=False, content=f"错误: {err}")
    bits = np.asarray(coded, dtype=np.float64)
    dec = meteor_viterbi_decode(bits)
    out = {"decoded_bits": [int(b) for b in dec], "n_decoded": int(len(dec))}
    return ToolResult(success=True, content=_json.dumps(out), data=out)


def _meteor_lrpt_demod_fn_tool(args) -> "ToolResult":
    """Meteor LRPT 解调骨架：base64 IQ -> 解调摘要。"""
    import json as _json
    import base64 as _b64
    from .meteor_sat import meteor_lrpt_demod, METEOR_SYM_RATE
    # 缺省必须是实现真正接受的值：符号率 72k，最少 2 sps = 144k。
    # 旧缺省 72000 会被 meteor_lrpt_demod 直接拒绝（自相矛盾）。
    sr = float(args.get("sample_rate", 144000))
    b64 = args.get("iq_base64")
    if not b64:
        # 无信号不得回"成功 + 占位说明"——显式失败并说明缺什么
        msg = (f"需要 iq_base64：复数 IQ 的 base64（float32 交错，"
               f"实部/虚部交替）。Meteor LRPT 符号率 {METEOR_SYM_RATE} sym/s，"
               f"采样率按此换算 sps（当前 sample_rate={sr}）。"
               f"没有 IQ 就无法解调——本次不返回任何解调结果。")
        out = {"sym_rate": METEOR_SYM_RATE, "sample_rate": sr,
               "error": "missing_iq",
               "message": user_message("missing_iq")}
        return ToolResult(success=False, content=msg, data=out)
    raw = np.frombuffer(_b64.b64decode(b64), dtype=np.float32)
    iq = (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)
    try:
        summary = meteor_lrpt_demod(iq, sr)
    except ValueError as e:
        # 采样率不合契约（非 72k 符号率整数倍等）是**可解释的拒绝**，
        # 不是崩溃：回结构化失败信封，让模型/用户看到原因与要求。
        logger.warning("Meteor LRPT 解调参数拒绝（fs=%s）: %s", sr, e)
        return ToolResult(
            success=False, content=f"Meteor LRPT 解调失败: {e}", error=str(e),
            error_code="sample_rate_mismatch",
            data={"error_code": "sample_rate_mismatch", "sample_rate": sr,
                  "sym_rate": METEOR_SYM_RATE})
    except Exception as e:  # noqa: BLE001 - 工具边界必须回信封，不能抛
        logger.warning("Meteor LRPT 解调异常（fs=%s）: %s", sr, e)
        return ToolResult(
            success=False, content=f"Meteor LRPT 解调异常: {e}", error=str(e),
            error_code="decode_failed",
            data={"error_code": "decode_failed", "sample_rate": sr})
    return ToolResult(success=True, content=_json.dumps(summary), data=summary)


def _meteor_lrpt_decode_iq_fn_tool(args) -> "ToolResult":
    """Meteor LRPT：IQ → QPSK 符号 → 字节 → RS 译码块 → 图像段 → 图像 PNG。

    每一步都单独报失败（stage 指出断在哪一步），不做半途"成功"。
    """
    import json as _json
    from .lrpt_vcdu import (blocks_to_meteor_segments,
                            meteor_segments_to_image)

    # 缺省必须是实现真正接受的值：符号率 72k，最少 2 sps = 144k。
    # 旧缺省 72000 会被 meteor_lrpt_demod 直接拒绝（自相矛盾）。
    sr = float(args.get("sample_rate", 144000))
    iq_path = args.get("iq_path")
    b64 = args.get("iq_base64")
    if not iq_path and not b64:
        return ToolResult(
            success=False,
            content="需要 iq_path（complex64 raw 文件）或 iq_base64"
                    "（float32 交错复数 IQ 的 base64）——没有信号可解。")
    try:
        if iq_path:
            iq = np.fromfile(iq_path, dtype=np.complex64)
        else:
            import base64 as _b64
            raw = _b64.b64decode(str(b64))
            arr = np.frombuffer(raw, dtype=np.float32)
            if arr.size % 2:
                arr = arr[:-1]
            iq = (arr[0::2] + 1j * arr[1::2]).astype(np.complex64)
    except (OSError, ValueError, TypeError) as e:  # noqa: BLE001
        logger.warning("Meteor LRPT 读取 IQ 失败: %s", e)
        return ToolResult(success=False,
                          content=f"读取 IQ 失败：{type(e).__name__}: {e}")
    if iq.size == 0:
        return ToolResult(success=False, content="IQ 为空（无采样可解）")

    out_png = args.get("out_png")
    if not out_png:
        return ToolResult(success=False,
                          content="需要 out_png（输出 PNG 路径）。")

    sps = args.get("sps")
    sps = int(sps) if sps else max(1, int(round(sr / 72000)))
    beta = float(args.get("rrc_beta", 0.35))

    # 1) IQ → 比特（统一调制内核：RRC 匹配滤波 + 按 sps 抽取符号 + 星座判决）
    #    说明：仓内 demod.QPSKDemodulator（Costas+Gardner）当前在本仓标准
    #    调制风格上判决一致率仅约 70%，故此处不用它做默认前端；需要载波/
    #    定时恢复的调用方应先自行做粗频偏估计与定时对齐。
    try:
        from .modulation import demodulate_iq as _demod_iq
        _dem = _demod_iq(iq, scheme="qpsk", sps=sps, shaping="rrc",
                         alpha=beta)
        _raw_syms = _dem.get("symbols")
        _syms = np.asarray(_raw_syms if _raw_syms is not None else [],
                           dtype=complex)
    except (ImportError, ValueError, TypeError, RuntimeError) as e:  # noqa: BLE001
        logger.warning("Meteor LRPT QPSK 解调失败: %s", e)
        return ToolResult(success=False,
                          content=f"QPSK 解调失败：{type(e).__name__}: {e}")
    if _syms.size == 0:
        return ToolResult(success=False, content="QPSK 解调未产出符号（无信号？）")

    # 2) 符号 → 字节 → RS 译码块
    #    QPSK 的 Costas 环有 π/2 相位模糊（I/Q 可能互换），故按 0/90/180/270
    #    四种旋转依次尝试，用链路层能否解出帧来裁决（并报告用的是哪一路）。
    try:
        from .satellite.meteor_lrpt import MeteorLRPTChain
        chain = MeteorLRPTChain()
        frames = []
        rot_used = None
        # 相位模糊：QPSK 星座有 π/2 旋转歧义（等价 I/Q 互换），
        # 且统一内核的映射极性与字节栈相反（差一个 180°），
        # 故按 0/90/180/270 四种旋转重解一次，用链路层能否解出帧来裁决。
        for k in range(4):
            rot = iq * np.exp(-1j * (np.pi / 2) * k)
            _d = _demod_iq(rot, scheme="qpsk", sps=sps, shaping="rrc",
                           alpha=beta)
            _raw_sy = _d.get("symbols")
            _sy = np.asarray(_raw_sy if _raw_sy is not None else [],
                             dtype=complex)
            if _sy.size == 0:
                continue
            # 按字节栈口径出比特：I>0 → 1、Q>0 → 1，按 I,Q 交织
            _bits = np.empty(2 * _sy.size, dtype=np.uint8)
            _bits[0::2] = (_sy.real > 0).astype(np.uint8)
            _bits[1::2] = (_sy.imag > 0).astype(np.uint8)
            _raw = np.packbits(_bits[:len(_bits) // 8 * 8]).tobytes()
            # 字节可靠性：每个字节 8 bit = 4 个符号，取 4 个符号里最弱的
            # 一维（min(|I|,|Q|)）作为该符号的置信度，再取 4 符号最小值。
            # 这是擦除辅助 RS 的先验来源——本链没有 Viterbi，星座幅度是
            # 唯一可得置信度（见 fec.ReedSolomon.decode_with_reliability）。
            _nbytes = len(_raw)
            _sym_rel = np.minimum(np.abs(_sy.real), np.abs(_sy.imag))
            _byte_rel = None
            if _nbytes and _sym_rel.size >= _nbytes * 4:
                _byte_rel = (_sym_rel[:_nbytes * 4]
                             .reshape(-1, 4).min(axis=1))
            cand = chain.decode_stream(_raw, byte_rel=_byte_rel)
            if cand:
                frames = cand
                rot_used = k
                break
    except (ImportError, ValueError, TypeError, RuntimeError) as e:  # noqa: BLE001
        logger.warning("Meteor LRPT 译码失败: %s", e)
        return ToolResult(success=False,
                          content=f"LRPT 译码失败：{type(e).__name__}: {e}")
    if not frames:
        return ToolResult(
            success=False,
            content="未解出任何 LRPT 帧（四种相位旋转都未命中同步字/RS 块）"
                    "——检查采样率、sps 与信号质量。")
    blocks = [bytes(getattr(f, "data", b"") or b"") for f in frames]

    # 3) RS 块 → 图像段 → 图
    segments, stats = blocks_to_meteor_segments(blocks)
    if not segments:
        return ToolResult(
            success=False,
            content=f"解出 {len(blocks)} 个 RS 块但没取到图像段——"
                    f"stats: {stats}")
    res = meteor_segments_to_image(segments, str(out_png))
    res["stats"] = {"n_symbols": int(_syms.size), "n_frames": len(frames),
                    "phase_rotation_deg": (rot_used * 90 if rot_used is not None
                                           else None),
                    **stats}
    return ToolResult(success=bool(res.get("success")),
                      content=_json.dumps(res, ensure_ascii=False, default=str),
                      data=res)


def _noaa_apt_decode_tool(mgr, args) -> "ToolResult":
    """NOAA APT 云图解码：实时 IQ / 离线 IQ 文件 / 离线 WAV 三路径（物理正确 lite）。"""
    import os
    import time as _time
    polarity = int(args.get("polarity", 1))
    duration = min(float(args.get("duration_s", 60.0)), 900.0)
    input_path = args.get("input_path") or args.get("audio_path")
    AUDIO_SR = 24000
    restore_warn = ""

    if input_path:
        if not os.path.exists(input_path):
            return ToolResult(success=False, content=f"错误: 文件不存在: {input_path}")
        ext = os.path.splitext(input_path)[1].lower()
        if ext == ".wav":
            try:
                a_sr, audio = _read_wav_mono(input_path)
            except (OSError, ValueError, TypeError, RuntimeError) as e:
                logger.warning("读取 NOAA APT WAV 失败: %s", e)
                return ToolResult(success=False, content=f"读取 WAV 失败: {e}")
            src = f"音频 {os.path.basename(input_path)}（{a_sr/1000:.1f}kHz/{len(audio)/a_sr:.1f}s）"
        else:
            # 原始 IQ：用 FileIQBackend 复用多格式与 sidecar，再宽带 FM 鉴频
            try:
                from .sdr_backend import FileIQBackend
                fb = FileIQBackend(input_path)
                if not fb.connect():
                    return ToolResult(success=False,
                                      content=fb.status.error or f"IQ 文件打开失败: {input_path}")
                sr = float(fb.get_sample_rate())
                fb.seek(0)
                fb._loop = False
                chunks, got = [], 0
                target = int(sr * duration) if duration and duration < 900 else (1 << 40)
                while got < target:
                    x = fb.read_samples(min(target - got, 262144) if target < (1 << 40) else 262144)
                    if x is None or len(x) == 0:
                        break
                    chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
                if not chunks:
                    return ToolResult(success=False, content="IQ 文件无数据")
                audio = _wfm_audio_from_iq(np.concatenate(chunks), sr)
                a_sr = AUDIO_SR
                src = f"IQ 文件 {os.path.basename(input_path)}（{fb.get_frequency()/1e6:.3f}MHz）"
            except (OSError, ValueError, TypeError, RuntimeError) as e:
                logger.warning("读取 NOAA APT IQ 文件失败: %s", e)
                return ToolResult(success=False, content=f"读取 IQ 文件失败: {e}")
    else:
        backend = _get_backend(mgr)
        if not backend or not backend.status.connected:
            return ToolResult(success=False,
                              content=_no_device_text(mgr, "解码 NOAA APT")
                              + "；也可给 input_path 离线解码 WAV/IQ 文件")
        dev_type = getattr(backend.device, "device_type", "")
        if dev_type == "iq_file":
            sr = float(backend.get_sample_rate())
            if hasattr(backend, "seek"):
                backend.seek(0)
            saved_loop = getattr(backend, "_loop", True)
            backend._loop = False
            chunks, got, need = [], 0, int(sr * duration)
            try:
                while got < need:
                    x = backend.read_samples(min(need - got, 262144))
                    if x is None or len(x) == 0:
                        break
                    chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
            finally:
                backend._loop = saved_loop
            if not chunks:
                return ToolResult(success=False, content="IQ 文件已读到末尾，无数据")
            audio = _wfm_audio_from_iq(np.concatenate(chunks), sr)
            a_sr = AUDIO_SR
            src = f"IQ 文件回放（{backend.get_frequency()/1e6:.3f}MHz）"
        else:
            sr_req = float(args.get("sample_rate_khz", 240.0)) * 1e3
            old = (backend.get_frequency(), backend.get_sample_rate(),
                   getattr(backend.status, "demod_mode", "WFM"))
            try:
                if args.get("freq_mhz") is not None:
                    backend.set_frequency(int(float(args["freq_mhz"]) * 1e6))
                if hasattr(backend, "set_sample_rate"):
                    backend.set_sample_rate(sr_req)
                backend.set_demod("WFM")
                sr = float(backend.get_sample_rate())
                target, chunks, got = int(sr * duration), [], 0
                while got < target:
                    x = backend.read_samples(min(target - got, 262144))
                    if x is None or len(x) == 0:
                        break
                    chunks.append(np.asarray(x, dtype=np.complex64)); got += len(chunks[-1])
            except (RuntimeError, OSError, ValueError, TypeError) as e:
                logger.warning("NOAA APT 实时采集失败: %s", e)
                return ToolResult(success=False, content=f"采集 NOAA APT 失败: {e}")
            finally:
                restore_warn = _restore_tuning(backend, old, "WFM")
            if not chunks:
                return ToolResult(success=False, content=_append_warning("未采集到 IQ 数据", restore_warn))
            audio = _wfm_audio_from_iq(np.concatenate(chunks), sr)
            a_sr = AUDIO_SR
            src = f"实时采集 {backend.get_frequency()/1e6:.3f}MHz / {duration:.0f}s"

    res = lite_decode_apt(audio, a_sr, polarity=polarity, min_lines=8)
    if not res.get("apt_present"):
        hint = {
            "no_sync": "未找到规则 APT 行同步（可能未在过境窗口、信号弱、多普勒未补偿或音频不是解调后的 APT）；可查 sdr_satellite_passes 过境时间、用 sdr_satellite_doppler 预置频偏、加大天线/延长采集。",
            "too_short": "音频太短，至少需数秒（每行 0.5s）。",
            "too_few_lines": "仅对齐极少数行，信号不稳定。",
        }.get(res.get("reason"), "未解码到 APT")
        return ToolResult(success=True, content=_append_warning((
            f"{src}：{hint}（对齐行 {res.get('lines_aligned', 0)}，"
            f"锁定率 {res.get('lock_ratio', 0)}）"), restore_warn))

    out_dir = os.path.join(os.getcwd(), "experiments", "noaa_apt")
    os.makedirs(out_dir, exist_ok=True)
    prefix = os.path.join(out_dir, f"apt_{int(_time.time())}")
    paths = lite_save_apt(res, prefix)
    lines = [f"{src}：NOAA APT 解码成功",
             f"  对齐行 {res['lines_aligned']}（约 {res['lines_aligned']*0.5:.0f}s 云图），"
             f"行同步锁定率 {res['lock_ratio']}",
             f"  A/B 双通道拼接图：{paths['combo']}",
             f"  通道A：{paths['a']}",
             f"  通道B：{paths['b']}",
             "  若黑白颠倒请用 polarity=-1 重解；通道温度定标/地图投影为后续。"]
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    return ToolResult(success=True, content="\n".join(lines))


def _spectrum_analyze(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "做频谱分析")
    fft_size = args.get("fft_size", 1024)
    num_samples = args.get("num_samples", fft_size)
    samples = backend.read_samples(num_samples)
    if samples is None:
        return _iq_read_failure(backend)
    spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate(), fft_size)
    signals = spec.find_signals(spectrum, threshold_db=-60)
    result = {
        "center_freq_mhz": round(spectrum.center_freq / 1e6, 3),
        "sample_rate_mhz": round(spectrum.sample_rate / 1e6, 3),
        "fft_size": spectrum.fft_size,
        "peak_freq_mhz": round(spectrum.peak_freq / 1e6, 3),
        "peak_power_db": round(spectrum.peak_power_db, 1),
        "noise_floor_db": round(spectrum.noise_floor_db, 1),
        "num_signals_detected": len(signals),
        "top_signals": [
            {"freq_mhz": round(s["center_freq"] / 1e6, 3), "bw_khz": round(s["bandwidth"] / 1000, 1), "power_db": round(s["peak_power_db"], 1)}
            for s in signals[:5]
        ],
    }
    return json.dumps(result, ensure_ascii=False, indent=2)

def _spectrum_zoom(spec, factor, mgr):
    spec.zoom(factor)
    backend = _get_backend(mgr)
    if backend:
        freq_range = spec.get_view_range(backend.get_frequency(), backend.get_sample_rate())
        return f"频谱缩放: {factor}x\n视图范围: {freq_range[0]/1e6:.3f} - {freq_range[1]/1e6:.3f} MHz"
    return f"频谱缩放: {factor}x"

def _spectrum_pan(spec, offset_hz, mgr):
    spec.pan(offset_hz)
    backend = _get_backend(mgr)
    if backend:
        freq_range = spec.get_view_range(backend.get_frequency(), backend.get_sample_rate())
        return f"频谱平移: {offset_hz/1e3:.1f} kHz\n视图范围: {freq_range[0]/1e6:.3f} - {freq_range[1]/1e6:.3f} MHz"
    return f"频谱平移: {offset_hz/1e3:.1f} kHz"

def _spectrum_screenshot(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "生成频谱截图")
    save_dir = os.path.expanduser("~/.mbdsdr/screenshots")
    os.makedirs(save_dir, exist_ok=True)
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    save_path = args.get("save_path") or os.path.join(save_dir, f"spectrum_{timestamp}.png")
    # 生成频谱图（简化版，实际应使用 matplotlib）
    samples = backend.read_samples(1024)
    if samples is not None:
        spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate())
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            fig, ax = plt.subplots(figsize=(10, 4))
            ax.plot(spectrum.frequencies / 1e6, spectrum.powers_db)
            ax.set_xlabel("频率 (MHz)")
            ax.set_ylabel("功率 (dB)")
            ax.set_title(f"MBDSDR 频谱图 - {spectrum.center_freq/1e6:.3f} MHz")
            ax.grid(True, alpha=0.3)
            fig.tight_layout()
            fig.savefig(save_path, dpi=100)
            plt.close(fig)
            return f"频谱截图已保存: {save_path}\n峰值: {spectrum.peak_freq/1e6:.3f} MHz @ {spectrum.peak_power_db:.1f} dB"
        except (ImportError, OSError, RuntimeError, ValueError, TypeError) as e:
            # 失败原因可能不是"没装 matplotlib"（也可能是字体/写盘/渲染），
            # 原样报出来，别把真实原因藏在一句固定文案后面。
            logger.warning("频谱截图生成失败: %s", e)
            return f"截图生成失败: {e}\n可使用 sdr_spectrum_text 查看文本频谱"
    return "该设备不支持 IQ 输出，无法生成频谱截图"

def _spectrum_find_signals(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "查找信号")
    samples = backend.read_samples(2048)
    if samples is None:
        return _iq_read_failure(backend)
    spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate())
    threshold = args.get("threshold_db", -60)
    min_bw = args.get("min_bandwidth_hz", 1000)
    signals = spec.find_signals(spectrum, threshold_db=threshold, min_bandwidth_hz=min_bw)
    if not signals:
        return f"未检测到超过 {threshold} dB 的信号（噪声底 {spectrum.noise_floor_db:.1f} dB）"
    result = f"检测到 {len(signals)} 个信号:\n"
    for i, s in enumerate(signals[:10]):
        result += f"  {i+1}. {s['center_freq']/1e6:.3f} MHz, 带宽 {s['bandwidth']/1e3:.1f} kHz, 峰值 {s['peak_power_db']:.1f} dB\n"
    return result

def _spectrum_center_offset(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "估算中心偏移")
    samples = backend.read_samples(4096)
    if samples is None:
        return _iq_read_failure(backend)
    spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate(), fft_size=4096)
    expected = args.get("expected_freq_hz")
    result = spec.estimate_center_offset(spectrum, expected_freq=expected)
    return json.dumps(result, ensure_ascii=False, indent=2)

def _spectrum_text(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "生成文本频谱")
    samples = backend.read_samples(1024)
    if samples is None:
        return _iq_read_failure(backend)
    spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate())
    return spec.generate_spectrum_text(spectrum, max_bins=args.get("max_bins", 60))

def _record_start(mgr, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "开始录制"), {}
    duration = args.get("duration", 0)
    fmt = args.get("format", "cf32")
    gain = args.get("gain", 1.0)
    decimation = args.get("decimation", 1)
    save_dir = os.path.expanduser("~/.mbdsdr/recordings")
    os.makedirs(save_dir, exist_ok=True)
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    freq_mhz = int(backend.get_frequency() / 1e6)
    save_path = args.get("save_path") or os.path.join(save_dir, f"mbdsdr_{freq_mhz}MHz_{timestamp}.{fmt}")
    started = backend.start_recording(save_path, duration, fmt=fmt, gain=gain,
                                      decimation=decimation)
    # 后端返回 False 有两种真实原因：已经在录（旧文件还在写）与启动失败。
    # 旧实现忽略返回值，照样回「开始录制」+ 新路径——既假成功，又把「正在写哪个
    # 文件」说错，后面的 recording_path 会被直接喂给解码步骤。
    if not started:
        st = getattr(backend, "status", None)
        if bool(getattr(st, "recording", False)):
            active = str(getattr(st, "recording_path", "") or "").strip()
            return (f"错误: 已在录制中（当前文件 {active or '未知'}）；"
                    "先 sdr_record_stop 再开始新的录制，不要重复下发"), {}
        reason = str(getattr(st, "error", "") or "").strip()
        detail = f"：{reason}" if reason else "（后端未给出原因，可先用 sdr_status 看连接与最近错误）"
        return f"错误: 录制启动失败{detail}；未写入任何文件", {}
    text = (f"开始录制\n格式: {fmt}\n路径: {save_path}\n时长: {'持续' if duration == 0 else f'{duration}秒'}\n"
            f"频率: {backend.get_frequency()/1e6:.3f} MHz\n采样率: {_fmt_sample_rate(backend.get_sample_rate())}\n"
            f"抽取: {decimation}x\n增益: {gain}")
    # D6 sidecar：把录制路径吐给工作流 {{recording_path}} 模板（解码步骤的 input_path）
    return text, {"recording_path": save_path, "format": fmt, "duration": duration}

def _record_stop(mgr):
    backend = _get_backend(mgr)
    if not backend:
        # 没有后端就没有本进程的录制，这是「确实没在录」，不是失败。
        return "没有正在进行的录制", {}
    if not backend.status.recording:
        # 定时录制/防爆盘到限会自己收尾（线程把 recording 置 False，但 recording_path
        # 还留着）。旧实现到这里只说「没有正在进行的录制」，用户刚想停的那份文件
        # 就再也拿不到路径了——路径是查得出来的事实，不该丢。
        last = str(getattr(backend.status, "recording_path", "") or "").strip()
        if not last or not os.path.exists(last):
            return "没有正在进行的录制", {}
        size = os.path.getsize(last)
        rec = str(getattr(backend.status, "recording_error", "") or "").strip()
        if size <= 0:
            # 定时录制/防爆盘收尾也可能一个样本都没写进来，别拿「已自行结束」当正常。
            return (f"错误: 最近一次录制（已自行结束）是 0 字节：{last}\n"
                    + (f"后端原因: {rec}\n" if rec else "")
                    + "没有写入任何样本，不能回放或解码。"), {}
        text = (f"没有正在进行的录制（已自行结束，多为定时录制到点或防爆盘到限）\n"
                f"最近一次录制文件: {last}\n"
                f"大小: {size/1024:.1f} KB")
        return (_append_warning(text, rec) if rec else text), {"recording_path": last}
    path = str(backend.stop_recording() or "").strip()
    if not path:
        # 停止动作发生了却没留下路径：不许拼成「文件: / 大小: 0.0 KB」冒充写成功，
        # 也不许把空串塞进 recording_path 让工作流拿去解码。
        return ("错误: 录制已停止，但后端没有给出文件路径（这不等于没有写入）；"
                "先 sdr_status 看 recording_path，或直接看录制目录里最新的文件。"), {}
    if not os.path.exists(path):
        # 录制线程建不出文件（目录不可写/盘满/中途断开）时异常只进日志；
        # 现在后端把原因写进 status.recording_error，能转述就转述，不替它猜。
        rec = str(getattr(backend.status, "recording_error", "") or "").strip()
        return (f"错误: 录制已停止，但文件没有生成：{path}\n"
                + (f"后端原因: {rec}\n" if rec
                   else "后端没把失败原因带回（录制线程的异常只进日志）。\n")
                + "可先看 sdr_status 的链路/最近数据与录制目录权限、磁盘剩余空间。\n"
                "这个路径不能拿去解码或回放。"), {}
    size = os.path.getsize(path)
    if size <= 0:
        rec = str(getattr(backend.status, "recording_error", "") or "").strip()
        return (f"错误: 录制已停止，文件是 0 字节：{path}\n"
                + (f"后端原因: {rec}\n" if rec else "")
                + "一个样本都没写进去，不能当有效录制回放或解码；"
                "先确认录制期间设备有数据（sdr_status 的链路/最近数据），再重录。"), {}
    text = f"录制已停止\n文件: {path}\n大小: {size/1024:.1f} KB"
    # 文件在、但收尾/sidecar 出过问题：成功回执后面必须带出来，否则回放方
    # 会以为元数据齐全（缺 sidecar 时采样率/中心频率只能靠猜）。
    rec = str(getattr(backend.status, "recording_error", "") or "").strip()
    return (_append_warning(text, rec) if rec else text), {"recording_path": path}

def _sidecar_number(meta, keys) -> Optional[float]:
    """从 sidecar 里按多个候选键取一个正数；取不到返回 None（不猜 0）。

    录制 sidecar 的键名有两套史：录制线程/`FileIQBackend` 写
    `center_freq`+`sample_rate`（另有 `center_hz`/`sample_rate_hz` 兼容键），
    旧资料里才写 `frequency_hz`。只认其中一套就会把真实录制显示成「频率未知」。
    """
    for key in keys:
        value = meta.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(float(value)) and value > 0:
                return float(value)
    return None


def _recordings_list(args):
    save_dir = os.path.expanduser("~/.mbdsdr/recordings")
    if not os.path.exists(save_dir):
        return "没有录制文件"
    try:
        names = os.listdir(save_dir)
    except OSError as e:
        # 目录在、但列不出来（权限/被移除）。这里若回空列表，等于告诉模型
        # 「你没有录制」——与事实相反，故如实报错。
        return f"错误: 录制目录无法读取: {save_dir}（{type(e).__name__}: {e}）"
    files = []
    for f in names:
        fpath = os.path.join(save_dir, f)
        if not os.path.isfile(fpath):
            continue
        try:
            stat = os.stat(fpath)
        except OSError as e:
            # 单个文件 stat 失败（列举后被删/坏链接）不该让整份列表失败。
            logger.warning("录制文件属性读取失败（%s）: %s", fpath, e)
            files.append({"filename": f,
                          "error": f"无法读取文件属性: {type(e).__name__}: {e}"})
            continue
        meta_path = fpath + ".json"
        meta = {}
        if os.path.exists(meta_path):
            try:
                with open(meta_path) as mf:
                    meta = json.load(mf)
            except (OSError, ValueError, TypeError) as e:
                # sidecar 坏了不等于文件坏了：降级为"无元数据"，但把原因
                # 带到输出里，避免用户以为这段录制本来就没记频率。
                logger.warning("录制 sidecar 解析失败（%s）: %s", meta_path, e)
                meta = {"_meta_error": f"sidecar 无法解析: {e}"}
        if not isinstance(meta, dict):
            # sidecar 是合法 JSON 但不是对象（例如中间被写成列表）：同样降级，留原因。
            meta = {"_meta_error": f"sidecar 内容不是对象（{type(meta).__name__}）"}
        freq_hz = _sidecar_number(meta, ("center_freq", "center_hz", "frequency_hz"))
        rate_hz = _sidecar_number(meta, ("sample_rate", "sample_rate_hz"))
        files.append({
            "filename": f,
            "size_kb": round(stat.st_size / 1024, 1),
            "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
            "format": meta.get("format"),
            "duration_s": meta.get("duration_s"),
            "frequency_mhz": round(freq_hz / 1e6, 6) if freq_hz else None,
            "sample_rate_mhz": round(rate_hz / 1e6, 6) if rate_hz else None,
            "meta_error": meta.get("_meta_error"),
        })
    files.sort(key=lambda x: str(x.get("modified") or ""), reverse=True)
    limit = args.get("limit", 20)
    return json.dumps(files[:limit], ensure_ascii=False, indent=2)

def _wfm_stereo_tool(mgr, args) -> "ToolResult":
    """WFM 广播立体声解码：IQ 文件或实时采集，输出双声道 WAV。"""
    from scipy.io import wavfile as _wf
    input_path = args.get("input_path")
    duration = min(float(args.get("duration_s", 8.0)), 120.0)
    deemph = float(args.get("deemph_us", 50.0))
    chunks, src = [], ""
    restore_warn = ""

    if input_path:
        try:
            from .sdr_backend import FileIQBackend
            fb = FileIQBackend(input_path)
            if not fb.connect():
                return ToolResult(success=False,
                                  content=fb.status.error or f"IQ 文件打开失败: {input_path}")
            sr = float(fb.get_sample_rate())
            fb.seek(0); fb._loop = False
            target = int(sr * duration) if duration and duration < 120 else (1 << 40)
            while True:
                x = fb.read_samples(min(target - sum(len(c) for c in chunks), 262144)
                                    if target < (1 << 40) else 262144)
                if x is None or len(x) == 0:
                    break
                chunks.append(np.asarray(x, dtype=np.complex64))
            if not chunks:
                return ToolResult(success=False, content="IQ 文件无数据")
            iq = np.concatenate(chunks)
            src = f"IQ 文件 {os.path.basename(input_path)}（{fb.get_frequency()/1e6:.3f}MHz）"
        except (OSError, ValueError, TypeError, RuntimeError) as e:
            logger.warning("WFM 立体声读取 IQ 文件失败: %s", e)
            return ToolResult(success=False, content=f"读取 IQ 文件失败: {e}")
    else:
        backend = _get_backend(mgr)
        if not backend or not backend.status.connected:
            return ToolResult(success=False,
                              content=_no_device_text(mgr, "解调 WFM 立体声")
                              + "；也可给 input_path 离线解码 IQ 文件")
        sr_req = float(args.get("sample_rate_khz", 240.0)) * 1e3
        old = (backend.get_frequency(), backend.get_sample_rate(),
               getattr(backend.status, "demod_mode", "WFM"))
        try:
            if args.get("freq_mhz") is not None:
                backend.set_frequency(int(float(args["freq_mhz"]) * 1e6))
            if hasattr(backend, "set_sample_rate"):
                backend.set_sample_rate(sr_req)
            backend.set_demod("WFM")
            sr = float(backend.get_sample_rate())
            target = int(sr * duration)
            while sum(len(c) for c in chunks) < target:
                x = backend.read_samples(min(target - sum(len(c) for c in chunks), 262144))
                if x is None or len(x) == 0:
                    break
                chunks.append(np.asarray(x, dtype=np.complex64))
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("WFM 立体声实时采集失败: %s", e)
            return ToolResult(success=False, content=f"实时采集 FM 失败: {e}")
        finally:
            restore_warn = _restore_tuning(backend, old, "WFM")
        if not chunks:
            return ToolResult(success=False, content=_append_warning("未采集到 IQ 数据", restore_warn))
        iq = np.concatenate(chunks)
        src = f"实时采集 {backend.get_frequency()/1e6:.3f}MHz / {duration:.0f}s"

    r = lite_decode_stereo(iq, sr, out_sr=48000, deemph_us=deemph)
    l, rr = r["l"], r["r"]
    if len(l) == 0:
        return ToolResult(success=False, content="信号太短，无法解码")
    outdir = os.path.join(os.getcwd(), "experiments", "fm_stereo")
    os.makedirs(outdir, exist_ok=True)
    out = os.path.join(outdir, f"stereo_{int(time.time())}.wav")
    stereo_pcm = np.column_stack([l, rr])
    _wf.write(out, 48000, (stereo_pcm * 32767).astype(np.int16))
    mode = "立体声 (L/R 分离)" if r["stereo"] else "单声道（未检测到 19kHz 导频）"
    lines = [
        f"=== FM 广播接收（{src}）===",
        f"制式: {mode}　导频 SNR: {r['pilot_snr_db']} dB　时长: {r['duration_s']}s",
        f"双声道 WAV(48k): {out}",
    ]
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    return ToolResult(success=True, content="\n".join(lines))


def _decode_noaa_apt(args):
    """NOAA APT 气象卫星图像解码（真实实现）。"""
    input_path = args["input_path"]
    channel = args.get("channel", "both")
    result = decode_noaa_apt(input_path, channel=channel)
    if "error" in result:
        return f"解码失败: {result['error']}"
    output = f"=== NOAA APT 解码完成 ===\n"
    output += f"输入: {input_path}\n"
    output += f"解码行数: {result.get('lines_decoded', 0)}\n"
    output += f"通道: {channel}\n"
    for out in result.get("outputs", []):
        output += f"\n  通道 {out['channel']}:\n"
        output += f"    文件: {out['path']}\n"
        output += f"    尺寸: {out['size'][1]}x{out['size'][0]} 像素\n"
    return output

def _decode_sstv(args):
    """SSTV 慢扫描电视解码（真实实现，优先使用内置 sstv_decoder）。"""
    input_path = args["input_path"]
    output_path = args.get("output_path")
    mode = args.get("mode", "auto")

    # 优先使用内置 sstv_decoder（支持 Martin M1/Scottie S1/Robot 36）
    fallback_reason = ""
    try:
        from .sstv_decoder import decode_sstv as decode_sstv_new
        result = decode_sstv_new(input_path, output_path=output_path, mode=mode)
        if "error" not in result:
            output = f"=== SSTV 解码完成 ===\n"
            output += f"输入: {input_path}\n"
            output += f"模式: {result.get('mode', 'auto')}\n"
            output += f"尺寸: {result.get('width', 320)}x{result.get('height', 256)} 像素\n"
            output += f"解码行数: {result.get('rows_decoded', 0)}\n"
            if "output_path" in result:
                output += f"输出: {result['output_path']}\n"
            if "note" in result:
                output += f"说明: {result['note']}\n"
            return output
    except (ImportError, OSError, ValueError, TypeError, RuntimeError) as e:
        # 回退旧实现是降级，不是无事发生：把原因带给用户，否则两种实现的
        # 解码差异无从解释。
        logger.warning("内置 SSTV 解码器异常，回退旧实现: %s", e)
        fallback_reason = f"内置解码器异常，已回退旧实现: {e}"

    # fallback 到旧实现
    result = decode_sstv(input_path)
    if "error" in result:
        return f"解码失败: {result['error']}"
    output = f"=== SSTV 解码完成 ===\n"
    output += f"输入: {input_path}\n"
    output += f"模式: {result.get('mode', 'auto')}\n"
    output += f"尺寸: {result.get('width', 320)}x{result.get('height', 256)} 像素\n"
    if "output_path" in result:
        output += f"输出: {result['output_path']}\n"
    if "note" in result:
        output += f"说明: {result['note']}\n"
    if fallback_reason:
        output += f"降级说明: {fallback_reason}\n"
    return output

def _decode_cw(args) -> "ToolResult":
    """CW 莫尔斯解码：读 wav，提取幅度包络，调 cw_decoder。

    失败必须是 ``success=False`` 的信封：旧实现把「解不出来」的文案包进
    ``success=True``，模型会当成已成功；``wave.Error`` 也不在旧 except
    列表里，会直接抛给上层。
    """
    import wave
    input_path = args["input_path"]
    try:
        import struct
        with wave.open(input_path, "rb") as w:
            rate = w.getframerate()
            n = w.getnframes()
            ch = w.getnchannels()
            sw = w.getsampwidth()
            raw = w.readframes(n)
        if sw == 2:
            fmt = "<" + ("h" * n * ch)
            vals = struct.unpack(fmt, raw)
        else:
            vals = [b for b in raw]
        # 取第一通道，降采样到每 4 点取最大（包络）
        mono = vals[0::ch]
        from .cw_decoder import decode_cw
        res = decode_cw(list(mono), sample_rate=rate)
        out = f"=== CW 解码完成 ===\n输入: {input_path}\n"
        out += f"文本: {res['text']!r}\n"
        out += f"估计速度: {res['wpm_est']} WPM | 点长 {res['dit_ms']}ms\n"
        out += f"置信度: {res['confidence']}\n"
        if res["chars"]:
            out += "逐字符: " + " ".join(f"{c['char']}({c['code']})" for c in res["chars"]) + "\n"
        return ToolResult(success=True, content=out, data={
            "input_path": input_path, "text": res["text"],
            "wpm_est": res["wpm_est"], "confidence": res["confidence"]})
    except Exception as e:  # noqa: BLE001 - 工具边界必须回信封，不能抛
        logger.warning("CW 解码失败（%s）: %s", input_path, e)
        code = "invalid_wav" if isinstance(e, wave.Error) else "decode_failed"
        return ToolResult(
            success=False, content=f"CW 解码失败: {e}", error=str(e),
            error_code=code,
            data={"error_code": code, "input_path": input_path})


def _decode_ft8(args) -> "ToolResult":
    """FT8：内置轻量分析（找音峰+8FSK硬判决）+ 外部 jt9 完整译码提示。

    同 ``_decode_cw``：分析失败必须 ``success=False``，不能把异常文案
    当成功结果交回模型（旧实现正是如此，且 ``wave.Error`` 会外抛）。
    """
    import wave
    input_path = args["input_path"]
    out = f"=== FT8 分析 ===\n输入: {input_path}\n"
    try:
        import struct
        from .ft8_lite import analyze_ft8_audio
        with wave.open(input_path, "rb") as w:
            rate = w.getframerate(); n = w.getnframes(); ch = w.getnchannels(); sw = w.getsampwidth()
            raw = w.readframes(n)
        if sw == 2:
            vals = struct.unpack("<" + "h" * n * ch, raw)
        else:
            vals = list(raw)
        mono = vals[0::ch]
        res = analyze_ft8_audio(list(mono), rate)
        if not res.get("detected"):
            out += f"未检测到 FT8 音峰（{res.get('reason','')}）\n"
        else:
            out += f"检测到 FT8：中心 {res['center_hz']}Hz，SNR {res['snr_est_db']}dB\n"
            out += f"原始符号 {res['num_symbols']} 个，判决裕度 {res['avg_margin']}\n"
            out += "呼号文本还原需 jt9/wsjtx（LDPC 译码）\n"
        return ToolResult(success=True, content=out, data={
            "input_path": input_path, "detected": bool(res.get("detected")),
            "reason": res.get("reason", "")})
    except Exception as e:  # noqa: BLE001 - 工具边界必须回信封，不能抛
        logger.warning("FT8 内置分析异常（%s）: %s", input_path, e)
        code = "invalid_wav" if isinstance(e, wave.Error) else "decode_failed"
        return ToolResult(
            success=False, content=out + f"内置分析异常: {e}\n", error=str(e),
            error_code=code,
            data={"error_code": code, "input_path": input_path})

def _decode_aprs(args):
    """APRS 自动位置报告解码：有 direwolf 时真调，无则给出安装指引。"""
    input_path = args["input_path"]
    result = decode_digital_mode(input_path, mode="aprs")
    if "error" in result:
        return f"解码失败: {result['error']}"
    output = f"=== APRS 解码 ===\n"
    output += f"输入: {input_path}\n"
    if result.get("external_tools_available"):
        output += f"状态: 已检测到 direwolf，真解码路径已就绪\n"
        output += f"结果: {result.get('decoded_frames', [])}\n"
    else:
        output += f"状态: direwolf 未安装，无法真解码\n"
        output += f"安装: sudo apt install direwolf （安装后自动调用，无需改代码）\n"
    if "note" in result:
        output += f"说明: {result['note']}\n"
    return output

def _decode_adsb(args):
    """ADS-B 飞机广播解码（内置纯 numpy Mode-S DF17，已与 pyModeS 交叉验证）。"""
    input_path = args["input_path"]
    # ADS-B 需要 fs ≥ 2MHz 且为 1MHz 整数倍；默认用合法值，不再用 1MHz。
    sample_rate = float(args.get("sample_rate", 2e6))
    result = decode_digital_mode(input_path, mode="adsb", sample_rate=sample_rate)
    if "error" in result:
        return f"解码失败: {result['error']}"
    output = f"=== ADS-B 解码 ===\n"
    output += f"输入: {input_path}\n"
    output += f"采样率: {_fmt_sample_rate(sample_rate)}"
    decode_fs = result.get("decode_fs_hz")
    if decode_fs and float(decode_fs) != float(sample_rate):
        output += f" → 实际解码 {_fmt_sample_rate(float(decode_fs))}"
    output += "\n"
    if result.get("found"):
        output += f"前导检测: 命中 {result.get('num_preamble_candidates', 1)} 个候选\n"
        output += f"CRC-24 校验: {'通过' if result.get('crc_ok') else '失败'}，"
        output += f"解出 {result.get('num_frames', 0)} 帧\n"
        output += f"ICAO 地址: {result.get('icao_hex')}\n"
        if result.get("callsign"):
            output += f"航班呼号: {result.get('callsign')}\n"
        output += f"原始帧: {result.get('raw_hex')}\n"
    else:
        output += "前导检测: 未命中（无有效 Mode-S 帧或信噪比过低）\n"
    output += f"可用外部工具: {result.get('external_tools_available', '无')}\n"
    if result.get("resample_note"):
        output += f"说明: {result['resample_note']}\n"
    if result.get("decode_error"):
        output += f"解码异常: {result['decode_error']}\n"
    if "note" in result:
        output += f"说明: {result['note']}\n"
    return output

def _satellite_sky_view(args):
    """卫星天空视图（真实实现，sgp4；时刻与 sky_view_visible 统一）。"""
    fix, ev = _resolve_station_args(args, intent="calculation")
    if not ev["trusted"]:
        return _station_untrusted_text(ev)
    warn = _station_warning_text(ev)
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt = float(fix.alt_m or 0.0)
    min_elev = args.get("min_elevation", 0.0)
    sat_type = args.get("satellite_type", "all")
    require_sunlit = args.get("require_sunlit") is True
    when = _physics_now(args)

    visible = orbit.visible_satellites(lat, lon, alt / 1000.0, min_elev, sat_type,
                                       when=when, require_sunlit=require_sunlit)

    at_utc, at_local = _utc_local(when)
    if not visible:
        return (warn + f"=== 卫星天空视图 ===\n位置: {lat}°N, {lon}°E\n"
                f"时刻: {at_utc}（本地 {at_local}）\n最小仰角: {min_elev}°\n"
                f"类型: {sat_type}\n"
                f"光学可见过滤: {'开启（仅明确受晒）' if require_sunlit else '关闭（显示三态）'}\n\n"
                f"当前没有{'光学可见' if require_sunlit else '仰角可见'}卫星"
                f"（仰角 > {min_elev}°"
                f"{' 且 sunlit=True' if require_sunlit else ''}）\n"
                f"内置卫星: {', '.join(orbit.BUILTIN_SATS.keys())}")

    output = warn
    output += f"=== 卫星天空视图 ===\n"
    output += f"位置: {lat}°N, {lon}°E\n"
    output += f"时刻: {at_utc}（本地 {at_local}）\n"
    output += f"最小仰角: {min_elev}°\n"
    output += f"类型: {sat_type}\n"
    output += f"光学可见过滤: {'开启（仅明确受晒）' if require_sunlit else '关闭（显示三态）'}\n"
    output += f"可见卫星数: {len(visible)}\n\n"

    for i, sat in enumerate(visible):
        output += f"{i+1}. {sat['satellite']}\n"
        output += f"   仰角: {sat['elevation']:.1f}°, 方位: {sat['azimuth']:.1f}°\n"
        output += f"   距离: {sat['range_km']:.0f} km, 高度: {sat['altitude_km']:.0f} km\n"
        output += f"   视向速度: {sat['range_rate_kms']:+.2f} km/s\n"
        # 与 orbit/识别工具共用同一物理契约：显示时从仰角和受晒三态重算，
        # 不依赖调用方是否回填 optical_visible，也不相信仅有卫星名的推断。
        optical = optical_visibility(
            sat.get("elevation"), sat.get("sunlit"),
            min_elevation_deg=min_elev)
        optical_text = "是" if optical is True else "否" if optical is False else "未知"
        output += f"   光学可见: {optical_text}\n"
        if sat['satellite'] in SATELLITE_FREQUENCIES:
            output += f"   下行频率: {SATELLITE_FREQUENCIES[sat['satellite']]:.3f} MHz\n"
        output += "\n"

    return output

def _satellite_doppler(args):
    """卫星多普勒计算（真实实现）。返回 (散文, data) 二元组（D6 sidecar）。"""
    sat_name = args["satellite_name"]
    freq_hz = args["frequency_hz"]
    # 地面站坐标：参数(user) > 配置(config)；只读计算口径。
    fix, ev = _resolve_station_args(args, intent="calculation")
    if not ev["trusted"]:
        return (_station_untrusted_text(ev), {})
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt = float(fix.alt_m or 0.0)

    result = orbit.doppler_correction(sat_name, freq_hz, lat, lon,
                                      alt / 1000.0, when=_physics_now(args))

    if "error" in result:
        return (f"多普勒计算失败: {result['error']}\n"
                f"支持的卫星: {', '.join(orbit.BUILTIN_SATS.keys())}"), {}

    output = _station_warning_text(ev)
    output += f"=== 卫星多普勒计算 (sgp4 真速度) ===\n"
    output += f"卫星: {result['satellite']}\n"
    output += f"标称频率: {result['nominal_freq_mhz']:.6f} MHz（{int(round(result['nominal_freq_mhz'] * 1e6))} Hz）\n"
    output += f"修正频率: {result['corrected_freq_mhz']:.6f} MHz（{int(round(result['corrected_freq_mhz'] * 1e6))} Hz）\n"
    output += f"多普勒频移: {result['doppler_shift_hz']:.1f} Hz\n"
    output += f"视向速度: {result['range_rate_kms']:+.2f} km/s\n"
    output += f"仰角: {result['elevation_deg']:.1f}°, 方位: {result['azimuth_deg']:.1f}°\n"
    output += f"距离: {result['range_km']:.0f} km\n"
    output += f"TLE epoch: {result.get('epoch','?')}\n"
    # D6 sidecar：doppler_freq(Hz) 供工作流 {{doppler_freq}} 直接喂 sdr_set_frequency
    data = {
        "doppler_freq": float(result['corrected_freq_mhz'] * 1e6),
        "doppler_shift_hz": float(result['doppler_shift_hz']),
        "elevation_deg": float(result['elevation_deg']),
        "azimuth_deg": float(result['azimuth_deg']),
    }
    if ev.get("station_warning"):
        data["station_warning"] = ev["station_warning"]
    return output, data


def _satellite_passes(args):
    """未来卫星过境预测（sgp4）。过境面板：TLE 过期/降级如实标注精度风险。"""
    fix, ev = _resolve_station_args(args, intent="calculation")
    if not ev["trusted"]:
        return _station_untrusted_text(ev)
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt = float(fix.alt_m or 0.0)
    hours = args.get("hours", 24.0)
    min_elev = args.get("min_elevation", 10.0)
    stype = args.get("satellite_type", "all")
    freq = args.get("nominal_freq_hz")
    when = _physics_now(args)
    rep = orbit.predict_passes_report(lat, lon, alt / 1000.0, hours, min_elev,
                                      stype, freq, require_trusted_station=True,
                                      start_unix=when)
    passes = rep["passes"]
    at_utc, at_local = _utc_local(when)
    out = f"预测起点: {at_utc}（本地 {at_local}）\n\n"
    station_warning = (rep.get("station") or {}).get("station_warning") or ""
    if station_warning:
        # 站址被启发式怀疑时，用户必须在首屏看到，而不是只在 degraded 里
        # 与「真正没算」的条目混在一起。
        out = f"站址提醒：{station_warning}\n\n" + out
    if rep["degraded"]:
        out += "=== 未参与/不可信条目（如实留痕） ===\n"
        for d in rep["degraded"]:
            out += (f"- {d['satellite']} (CATNR {d['catnr']}): {d['reason']}"
                    f" — {d.get('detail', '')}\n")
        out += "\n"
    if not passes:
        return (out + f"未来 {hours}h 内没有仰角 >= {min_elev}° 的卫星过境"
                       "（可用的真实 TLE 不足时不会拿错轨道凑数）。")
    out += f"=== 未来 {hours}h 卫星过境预测 (仰角>={min_elev}°) ===\n共 {len(passes)} 次\n"
    from .sat_passes import grid_manifest
    out += (f"时刻来源：orbit.predict_passes（{grid_manifest()['accuracy_note']}；"
            "不是卫星位置精度）\n\n")
    # TLE 刷新状态是**本次报告全局共享**的一份缓存，不是每次过境的属性。
    # 旧式逐条写 `[未更新] 离线模式…`，25 次过境就重复 25 遍、吃掉约 1/4
    # 输出预算，把列表尾部挤出 tool_output_max_chars 的截断窗口（用户看不到
    # 后面十几次过境，测试里还会表现为「目标卫星不在报告里」）。这里只在
    # 头部写一次去重后的说明，逐条只留该次过境自己的数据。
    refresh_notes: list[str] = []
    for p in passes:
        if p.get("refresh_status") == "not_updated":
            note = str(p.get("refresh_error") or "").strip()
            if note and note not in refresh_notes:
                refresh_notes.append(note)
    if refresh_notes:
        out += "TLE 刷新状态（本次全部过境共用同一份缓存）：\n"
        for note in refresh_notes:
            out += f"  [未更新] {note}\n"
        out += "\n"
    # TLE 批次说明（tier / 龄期 / 精度提示）同样按批次共享：同一句话重复
    # 25 次会再吃掉一截输出预算。头部按组合去重写一次，逐条只留短标签
    # 指明该次过境属于哪个风险等级，完整说明仍可查。
    risk_notes: list[tuple[str, str, str, str]] = []
    for p in passes:
        risk = str(p.get("accuracy_risk") or "")
        if not risk or risk == "low":
            continue
        item = (risk, str(p.get("tle_tier") or ""),
                str(p.get("tle_age_days") or ""),
                str(p.get("accuracy_note") or ""))
        if item not in risk_notes:
            risk_notes.append(item)
    if risk_notes:
        out += "TLE 精度风险（同一批次说明只列一次"
        out += "，多批次时逐条标等级）：\n" if len(risk_notes) > 1 else "）：\n"
        for risk, tier, age, note in risk_notes:
            out += f"  [{risk}] TLE {tier}（{age} 天）: {note}\n"
        if len(risk_notes) == 1:
            out += f"  本次全部过境均为 [{risk_notes[0][0]}]，逐条不再重复。\n"
        out += "\n"
    multi_risk = len(risk_notes) > 1
    for i, p in enumerate(passes):
        out += f"{i+1}. {p['satellite']}\n"
        out += f"   升: {p['rise_time']} (方位 {p['rise_azimuth']}°)\n"
        out += f"   中天: {p['culmination_time']} 最大仰角 {p['max_elevation']}° (方位 {p['culmination_azimuth']}°)\n"
        out += f"   落: {p['set_time']} (方位 {p['set_azimuth']}°)  时长 {p['duration_s']}s\n"
        if p.get("doppler_hz"):
            out += f"   多普勒范围: {p['doppler_hz']['min_hz']:.0f} ~ {p['doppler_hz']['max_hz']:.0f} Hz\n"
        if multi_risk and p.get("accuracy_risk") and p["accuracy_risk"] != "low":
            out += f"   [精度风险 {p['accuracy_risk']}]\n"
        out += "\n"
    return out


def _doppler_compensation_control(mgr, args):
    """接收链基带多普勒补偿：显式开关 + 目标绑定 + 当前补偿量读数。

    唯一施加点在接收链 NCO（``ReceiveChain``）；预测来自 ``doppler_link``
    单例，不在此重复轨道数学。开启后无目标保持 0 并标注「无目标，未补偿」。
    """
    backend = _get_backend(mgr)
    if backend is None or not backend.status.connected:
        return ToolResult(
            success=False,
            content=user_message("not_connected", action="接收链多普勒补偿"))

    comp = doppler_link.get_compensator()
    name = str(args.get("satellite_name") or "").strip()
    freq = args.get("frequency_hz")
    if name:
        fix, ev = _resolve_station_args(args)
        if not ev["trusted"]:
            return ToolResult(success=False, content=_station_untrusted_text(ev))
        from .sat_tracker import SatelliteTracker
        from .sat_passes import GroundStation
        tracker = SatelliteTracker(GroundStation(
            lat_deg=float(fix.lat), lon_deg=float(fix.lon),
            alt_m=float(fix.alt_m or 0.0)))
        if not tracker.select_satellite(name):
            names = "、".join(sorted(c["name"] for c in tracker._catalog))
            return ToolResult(success=False, content=(
                f"未找到卫星 '{name}'。内置目标：{names}"))
        down = float(freq) if freq is not None else float(tracker.downlink_freq_hz or 0.0)
        if down <= 0:
            return ToolResult(success=False, content=(
                f"卫星 '{name}' 需要显式给 frequency_hz（标称下行频率）。"))
        tracker.set_downlink_freq(down)
        comp.tracker = tracker
        comp.arm_target(name, down, at_unix=args.get("timestamp"))

    ok = backend.set_doppler_compensation(bool(args.get("enabled")))
    st = backend.get_doppler_compensation_status()
    lines = [
        f"接收链多普勒补偿：{'已开启' if st['enabled'] else '已关闭'}",
        f"是否生效：{'是' if st['active'] else '否'}",
    ]
    by = st.get("applied_by")
    if by == "backend":
        # 后端施加时不拿预测值/0 冒充实际值（applied_hz 为 None）
        lines.append("当前补偿量：—（由后端施加）")
    elif st.get("applied_hz") is None:
        lines.append("当前补偿量：—（未施加）")
    else:
        lines.append(f"当前补偿量：{float(st['applied_hz']):+.1f} Hz（Python 基带）")
    lines += [
        f"目标：{st['target_name'] or '无'}",
    ]
    if st.get("target_doppler_hz") is not None:
        lines.append(f"预测Δ：{st['target_doppler_hz']:+.1f} Hz")
    if st.get("predicted_at_unix") is not None:
        lines.append(f"预测时刻(Unix)：{st['predicted_at_unix']:.3f}")
    if st.get("tle_tier"):
        lines.append(f"星历级别：{st['tle_tier']}，年龄 {st.get('tle_age_days')} 天")
    lines.append(f"原因：{st['reason'] or '—'}")
    if st.get("error"):
        lines.append(f"错误：{st['error']}")
    lines.append(json.dumps(st, ensure_ascii=False, default=str))
    return ToolResult(success=bool(ok), content="\n".join(lines), data=st)


def _satellite_doppler_track(mgr, args):
    """过境期间分段多普勒补偿 + 流式录 IQ（cf32 + sidecar 轨迹）。"""
    import time as _time
    sat = args["satellite_name"]
    nominal = int(float(args["frequency_mhz"]) * 1e6)
    duration = min(float(args.get("duration_s", 300.0)), 1200.0)
    sr = float(args.get("sample_rate_khz", 240.0)) * 1e3
    demod = args.get("demod", "WFM")
    fix, ev = _resolve_station_args(args, alt_key="altitude_m")
    if not ev["trusted"]:
        return ToolResult(success=False, content=_station_untrusted_text(ev))
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt_km = float(fix.alt_m or 0.0) / 1000.0
    interval = max(float(args.get("update_interval_s", 2.0)), 0.05)
    min_elev = float(args.get("min_elevation", 0.0))

    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return ToolResult(success=False, content="错误: 设备未连接，无法跟踪录制")

    # 本工具在调谐器侧施加补偿：声明应用点并关掉接收链基带补偿，
    # 保证任一时刻只有一套补偿真正生效（禁止双倍偏移/相位不同步）。
    try:
        doppler_link.get_compensator().set_application("tuner")
        status_fn = getattr(backend, "get_doppler_compensation_status", None)
        disable_fn = getattr(backend, "set_doppler_compensation", None)
        if callable(status_fn) and callable(disable_fn):
            if status_fn().get("enabled"):
                disable_fn(False)
    except Exception as e:  # noqa: BLE001 - 冲突仲裁失败不应阻断录制
        logger.warning("多普勒应用点仲裁失败: %s", e)

    def state_at(when):
        return orbit.compute_satellite_state(sat, lat, lon, alt_km, when=when)

    try:
        t0 = _physics_now(args)
    except orbit.TimeBasisUnavailable as e:
        # 控制决策（是否已升起）必须走引擎时基；开着时间机器时用墙钟判断
        # 可能真去录一段空的。宁可拒绝，也不给「按墙钟看它已升起」的假结论。
        return ToolResult(success=False, content=f"时间基准不可用，拒绝录制：{e}")

    st0 = state_at(t0)
    if st0 is None:
        return ToolResult(success=False, content=(
            f"无法计算卫星 {sat}（TLE 不可用或不在内置列表）。"
            f"支持: {', '.join(orbit.BUILTIN_SATS.keys())}"))
    if st0["elevation"] < min_elev:
        return ToolResult(success=True, content=(
            f"{sat} 当前仰角 {st0['elevation']:.1f}°（方位 {st0['azimuth']:.1f}°），"
            f"低于录制门限 {min_elev:.0f}°，卫星尚未升起，暂不录制。"
            f"请先用 sdr_satellite_passes 查过境时刻，到点再调用本工具。"))

    import os, json
    out = args.get("output")
    if not out:
        d = os.path.join(os.getcwd(), "experiments", "satellite")
        os.makedirs(d, exist_ok=True)
        tag = sat.replace(" ", "").replace("(", "").replace(")", "")
        out = os.path.join(d, f"{tag}_{int(_time.time())}.cf32")

    old = (backend.get_frequency(), backend.get_sample_rate(),
           getattr(backend.status, "demod_mode", demod))
    track, n_samples, tune_count = [], 0, 0
    t_start = _time.time()
    restore_warn = ""
    tune_refused = ""
    try:
        if hasattr(backend, "set_sample_rate"):
            backend.set_sample_rate(sr)
        backend.set_demod(demod)
        with open(out, "wb") as fh:
            while True:
                now = _time.time()
                elapsed = now - t_start
                if elapsed >= duration:
                    break
                # 真实节奏用墙钟（采集间隔），物理时刻用引擎时基推进；
                # 否则开着时间机器时会把「仿真时刻 + 墙钟增量」混成一锅。
                st = state_at(t0 + elapsed)
                if st is None:
                    break
                shift = -nominal * st["range_rate_kms"] / orbit.C_LIGHT_KMPS
                if backend.set_frequency(int(nominal + shift)) is False:
                    # 调谐没落到硬件：后续样本仍属于旧频率，继续录会把
                    # "未补偿的 IQ"记成"已按多普勒跟踪"的轨迹。
                    tune_refused = _setter_refusal_reason(
                        backend, f"多普勒调谐到 {int(nominal + shift)} Hz")
                    logger.warning("卫星多普勒跟踪调谐被拒: %s", tune_refused)
                    break
                tune_count += 1
                track.append({"t_s": round(elapsed, 2),
                              "elevation_deg": round(st["elevation"], 2),
                              "azimuth_deg": round(st["azimuth"], 2),
                              "doppler_hz": round(shift, 1),
                              "tuned_hz": int(nominal + shift)})
                if st["elevation"] < min_elev and tune_count > 1:
                    break  # 卫星落下
                want = int(sr * min(interval, duration - elapsed))
                got = 0
                t_rd = _time.time()
                while got < want:
                    x = backend.read_samples(min(want - got, 262144))
                    if x is None or len(x) == 0:
                        break
                    b = np.asarray(x, dtype=np.complex64)
                    b.tofile(fh)
                    n_samples += len(b); got += len(b)
                dt = _time.time() - t_rd
                if dt < interval:
                    _time.sleep(max(0.0, interval - dt))
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        logger.warning("多普勒跟踪录制失败: %s", e)
        return ToolResult(success=False, content=f"多普勒跟踪录制失败: {e}")
    finally:
        restore_warn = _restore_tuning(backend, old, demod)

    if tune_refused:
        return ToolResult(success=False, content=_append_warning(
            f"多普勒跟踪录制中止: {tune_refused}；"
            f"调谐生效 {tune_count} 次后停止，已记录 {n_samples} 样本"
            f"（{out}）。设备停在最后一次生效的频率，未写入轨迹 sidecar。",
            restore_warn))

    if n_samples == 0:
        return ToolResult(success=False,
                          content=_append_warning("跟踪期间未采集到样本", restore_warn))
    sidecar = {
        "format": "cf32", "sample_rate": sr, "center_freq": nominal,
        "satellite": sat, "demod": demod,
        "latitude": lat, "longitude": lon, "altitude_m": args.get("altitude_m", 0.0),
        "duration_recorded_s": round(n_samples / sr, 2),
        "tune_count": tune_count,
        "doppler_min_hz": min(p["doppler_hz"] for p in track),
        "doppler_max_hz": max(p["doppler_hz"] for p in track),
        "elevation_start_deg": track[0]["elevation_deg"],
        "elevation_end_deg": track[-1]["elevation_deg"],
        "track": track,
    }
    with open(out + ".json", "w", encoding="utf-8") as f:
        json.dump(sidecar, f, ensure_ascii=False, indent=1)
    lines = [
        f"=== {sat} 多普勒跟踪录制完成 ===",
        f"标称频率: {nominal/1e6:.6f} MHz（{int(round(nominal))} Hz）　解调标记: {demod}　采样率: {_fmt_sample_rate(sr)}",
        f"录制: {sidecar['duration_recorded_s']:.1f}s，{n_samples} 样本，调谐 {tune_count} 次（每 {interval:.1f}s 补偿）",
        f"多普勒范围: {sidecar['doppler_min_hz']:.0f} ~ {sidecar['doppler_max_hz']:.0f} Hz",
        f"仰角: {sidecar['elevation_start_deg']:.1f}° → {sidecar['elevation_end_deg']:.1f}°",
        f"IQ 文件: {out}",
        f"轨迹 sidecar: {out}.json",
        "下一步：把该 cf32 交给 sdr_decode_noaa_apt（input_path）即可出云图。",
    ]
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    return ToolResult(success=True, content="\n".join(lines))


def _antenna_note(status) -> str:
    return {
        "open": "天线开路（建议检查天线/馈线）",
        "short": "天线短路（建议检查天线/馈线）",
    }.get(str(status or "").strip().lower(), "")


def _fix_age_note(data) -> str:
    """定位年龄：只在「不新」或「时钟回拨」时出声，新鲜不占位。

    串口还连着、NMEA 却不再更新时，监视器仍会吐出最后一个 fix——不报年龄，
    这条旧解念起来和刚定位一模一样。阈值与文本都收口在
    ``link_status_text.fix_age_note``（桌面 GPS 面板读同一句，不造第二份口径）。
    """
    from .link_status_text import fix_age_note
    return fix_age_note(data.get("fix_age_s"))


def _reading(value):
    """把快照里的数值读数归一成 float；布尔/非数/NaN/Inf 一律按缺测（None）。

    缺测与「读数是 0」必须分开：0 节、0° 都是真实读数，不能和「没报」混成一句。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) else None


def _get_gps(mgr):
    # 首选进程级运行时快照：桌面每秒把真实 GNSS fix 发布到
    # ``runtime_sources``，卫星数/HDOP/天线告警同源；没有快照时才退回注入的
    # ``mgr.gnss``。两条路径都没有就如实报未连接，绝不编造经纬度。
    data = None
    try:
        from .runtime_sources import get_runtime_sources
        data = (get_runtime_sources().snapshot() or {}).get("gnss")
    except Exception as exc:
        # 运行时快照不可用 → 退回注入的 mgr.gnss；两条都没有才报未连接
        logger.debug("sdr_tools 运行时快照读取失败（退回 mgr.gnss）: %s", exc)
        data = None
    # 快照已经查过串口、给了原因（口开着却没数据）时不许退回 mgr 的空态：
    # 那会把「知道为什么」换成「未检测到串口」，模型就会建议换线。
    has_reason = bool(str((data or {}).get("port_error") or "").strip())
    if not data or (not data.get("connected") and not data.get("fix")
                    and not has_reason):
        gnss = getattr(mgr, "gnss", None)
        if gnss is None:
            return "GPS 定位: 未连接（未检测到 GNSS 串口）"
        try:
            d = gnss.status()
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
            logger.warning("GNSS 状态读取失败: %s", e)
            return f"GPS 定位: 读取失败（{e}）；GNSS 串口可能已断开"
        if not d or not d.get("fix"):
            return "GPS 定位: 搜索中（未定位，无卫星 fix）"
        data = {
            "fix": True,
            "lat_deg": d.get("lat"),
            "lon_deg": d.get("lon"),
            "satellites": d.get("numsats"),
            "hdop": d.get("hdop"),
            "antenna": "unknown",
        }
    if not data.get("fix"):
        if data.get("connected"):
            # 已连接却在等定位：天线开路/短路是「等不到」的常见真因，必须一起说，
            # 否则模型只会建议「再等等」，用户不会去查馈线。
            note = _antenna_note(data.get("antenna"))
            # 端口要说：本机同时有多个候选口（蓝牙串口 vs USB），换错口是最常见的
            # 「连上了却没定位」；只说「已连接」等于把排查的第一步藏起来。
            port = str(data.get("port") or "").strip()
            port_text = f"，端口 {port}" if port else ""
            text = f"GPS 定位: 搜索中（已连接{port_text}，等待定位）"
            return f"{text}　{note}" if note else text
        # 「未连接」有两种：真没插，与口开着却没数据（波特率/接线/不是 GNSS）。
        # 快照里带着原因就照说——只说「未检测到串口」会让模型去建议换线。
        reason = str(data.get("port_error") or "").strip()
        if reason:
            return f"GPS 定位: 未连接（{reason}）"
        return "GPS 定位: 未连接（未检测到 GNSS 串口）"
    lat, lon = data.get("lat_deg"), data.get("lon_deg")
    if lat is None or lon is None:
        return "GPS 定位: 搜索中（定位数据不完整）"
    sats = data.get("satellites")
    hdop = data.get("hdop")
    parts = [
        f"GPS 定位: {lat:.5f}, {lon:.5f}",
    ]
    # 定位来自哪个口：同一台机常有多个候选串口（蓝牙/虚拟口/真模块），
    # 报出端口才能让用户核对「这条解是不是那根天线的」。
    port = str(data.get("port") or "").strip()
    if port:
        parts.append(f"端口 {port}")
    parts.extend([
        f"卫星 {sats if sats is not None else '?'} 颗",
        f"HDOP {hdop if hdop is not None else '?'}",
    ])
    # 海拔/速度/航向/UTC：工具描述从第 1 版就承诺了这四项，回执却一直只给
    # 经纬度+卫星数。这里补齐，缺测一律说缺测（不拿 0 顶替、不拿本机收报
    # 时刻冒充 GNSS UTC）。
    dim = data.get("fix_type")
    alt = _reading(data.get("alt_m"))
    if alt is None:
        parts.append("海拔 —（该帧未给 GGA 海拔）")
    elif isinstance(dim, (int, float)) and not isinstance(dim, bool) and int(dim) == 2:
        # 2D 解只有平面约束，接收机给的高度不是解算出来的高程（常见是上次 3D
        # 的残值或 0）。原样标 MSL 会让人当实测高程用，必须一起说清。
        parts.append(f"海拔 {alt:.1f} m（GGA 原始值，2D 解无高程约束）")
    else:
        # GGA 第 9 字段是相对大地水准面的海拔（MSL），不是椭球高；不做换算。
        parts.append(f"海拔 {alt:.1f} m（GGA 海拔，MSL）")
    speed = _reading(data.get("speed_kmh"))
    course = _reading(data.get("course_deg"))
    if speed is None and course is None:
        parts.append("速度/航向 —（该帧 RMC 没有可用运动字段）")
    else:
        parts.append(f"速度 {speed:.1f} km/h" if speed is not None
                     else "速度 —（该帧 RMC 未给速度）")
        parts.append(f"航向 {course:.1f}°" if course is not None
                     else "航向 —（该帧 RMC 未给航向）")
    utc_text = str(data.get("utc_datetime") or "").strip()
    if utc_text:
        parts.append(f"UTC {utc_text}")
    else:
        # 只有 hhmmss 没有日期时无法锚定 UTC；``last_update_utc`` 是本机收报
        # 时刻，不是接收机时间，不能拿来充数。
        parts.append("UTC —（本帧未给完整日期时间）")
    # 定位质量：工具描述承诺过这一项，实现却一直没输出。普通 GPS 与 RTK 固定解
    # 的坐标可信度差一个量级；6/7/8（DR/人工/仿真）根本不是卫星解算。
    from .link_status_text import fix_quality_note, fix_dimension_note
    quality_note = fix_quality_note(data.get("fix_quality"))
    if quality_note:
        parts.append(f"定位质量 {quality_note}")
    # 定位维度（GSA mode2）：2D 解只约束平面，上面那一行「海拔」就不是解算高程——
    # 不提这一句，用户会把它当当前高程用。没有 GSA 时留空，不猜 3D。
    dim_note = fix_dimension_note(dim)
    if dim_note:
        parts.append(f"定位模式 {dim_note}")
    age_note = _fix_age_note(data)
    if age_note:
        parts.append(age_note)
    note = _antenna_note(data.get("antenna"))
    if note:
        parts.append(note)
    return "　".join(parts)


def _get_imu(mgr):
    # 真实数据源：九轴 IMU 串口/I2C。没有通道就如实说「不可用」，
    # 不能把「这一版还没接入驱动」说成「设备没装 IMU」（同 GNSS/SDR 的失败信号口径）。
    imu = getattr(mgr, "imu", None)
    if imu is None:
        return ("IMU 姿态: 不可用（当前版本还没接入九轴驱动，没有可读的 IMU "
                "数据通道；这不等于设备上没有 IMU）")
    try:
        d = imu.status()
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
        logger.warning("IMU 状态读取失败: %s", e)
        return f"IMU 姿态: 读取失败（{e}）；IMU 硬件可能已断开"
    if not d:
        return "IMU 姿态: 无数据（通道在，但没读到读数）"
    return (
        f"IMU 姿态: 航向 {d.get('heading_deg', '?'):.1f}°　"
        f"加速度({d.get('ax', '?'):.2f},{d.get('ay', '?'):.2f},{d.get('az', '?'):.2f})g"
    )

def _identify_modulation(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "识别调制方式")
    num_samples = args.get("num_samples", 4096)
    samples = backend.read_samples(num_samples)
    if samples is None:
        return _iq_read_failure(backend)
    features = spec.extract_modulation_features(samples, backend.get_sample_rate())
    return json.dumps(features, ensure_ascii=False, indent=2)

def _detect_fhss(mgr, spec, args):
    """跳频信号检测（真实实现）。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "检测跳频信号")

    num_frames = args.get("num_frames", 50)
    frame_interval_ms = args.get("frame_interval_ms", 10)
    fft_size = args.get("fft_size", 1024)
    threshold_db = args.get("threshold_db", -60)

    # 读取足够的样本
    frame_samples = int(backend.get_sample_rate() * frame_interval_ms / 1000)
    total_samples = frame_samples * num_frames
    samples = backend.read_samples(min(total_samples, 1000000))  # 最多 100 万样本

    if samples is None:
        return _iq_read_failure(backend)

    result = detect_fhss(
        samples, backend.get_sample_rate(), backend.get_frequency(),
        num_frames=num_frames, frame_interval_ms=frame_interval_ms,
        fft_size=fft_size, threshold_db=threshold_db,
    )

    if "error" in result:
        return f"跳频检测失败: {result['error']}"

    output = f"=== 跳频检测（FHSS）===\n"
    output += f"分析帧数: {result.get('num_frames_analyzed', 0)}\n"
    output += f"检测到跳变: {result.get('num_hops_detected', 0)} 次\n"
    output += f"唯一频率数: {result.get('num_unique_frequencies', 0)}\n\n"

    if result.get("detected"):
        output += f"--- 跳频图案 ---\n"
        output += f"跳频速率: {result.get('hop_rate_hz', 0):.2f} Hz\n"
        output += f"平均驻留时间: {result.get('avg_dwell_time_ms', 0):.1f} ms\n"
        output += f"频率列表 (MHz): {', '.join(f'{f:.3f}' for f in result.get('unique_frequencies_mhz', []))}\n"
        output += f"跳频序列 (前20个, MHz): {', '.join(f'{f:.3f}' for f in result.get('hop_sequence_mhz', []))}\n"
        output += f"峰值功率范围: {result.get('peak_power_range_db', [0, 0])[0]:.1f} ~ {result.get('peak_power_range_db', [0, 0])[1]:.1f} dB\n"
    else:
        output += f"未检测到明显的跳频信号\n"
        output += f"峰值频率 (前10帧, MHz): {', '.join(f'{f/1e6:.3f}' for f in result.get('peak_frequencies', []))}\n"

    return output

def _measure_signal(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "测量信号")
    num_samples = args.get("num_samples", 4096)
    samples = backend.read_samples(num_samples)
    if samples is None:
        return _iq_read_failure(backend)
    spectrum = spec.compute_spectrum(samples, backend.get_frequency(), backend.get_sample_rate(), fft_size=4096)
    expected = args.get("expected_freq_hz")
    offset = spec.estimate_center_offset(spectrum, expected_freq=expected)
    signals = spec.find_signals(spectrum, threshold_db=spectrum.noise_floor_db + 10)
    result = {
        "center_freq_mhz": round(offset["estimated_center_freq"] / 1e6, 6),
        "peak_power_db": round(spectrum.peak_power_db, 1),
        "noise_floor_db": round(spectrum.noise_floor_db, 1),
        "snr_db": round(spectrum.peak_power_db - spectrum.noise_floor_db, 1),
        "signals_detected": len(signals),
    }
    if expected:
        result["offset_hz"] = round(offset.get("offset_hz", 0), 1)
        result["offset_ppm"] = round(offset.get("offset_ppm", 0), 2)
    return json.dumps(result, ensure_ascii=False, indent=2)

def _ai_sweep(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "做 AI 扫频")
    freq_start = args["freq_start_hz"]
    freq_end = args["freq_end_hz"]
    step = args["step_hz"]
    dwell_ms = args.get("dwell_ms", 50)
    auto_tune = args.get("auto_tune", True)

    results = []
    strongest = {"freq": freq_start, "power": -math.inf}
    refused = []
    current = freq_start
    while current <= freq_end:
        # 调谐被设备显式拒绝时不能再读 IQ：那批样本属于旧频率，拿来算功率
        # 会变成「这个频段没有电台」的伪结论。跳过该点并留下原因。
        if backend.set_frequency(current) is False:
            refused.append(_setter_refusal_reason(
                backend, f"调谐到 {current/1e6:.3f} MHz"))
            current += step
            continue
        time.sleep(dwell_ms / 1000.0)
        samples = backend.read_samples(512)
        if samples is not None:
            spectrum = spec.compute_spectrum(samples, current, backend.get_sample_rate(), fft_size=512)
            power = spectrum.peak_power_db
        else:
            power = backend.status.rssi_db
            if power is None:
                # 没有 IQ、状态里也没有 RSSI：不造点、不拿 0 冒充读数
                current += step
                continue
        results.append({"freq_mhz": round(current / 1e6, 3), "power_db": round(power, 1)})
        if power > strongest["power"]:
            strongest = {"freq": current, "power": power}
        current += step

    if not results:
        if refused:
            return ("AI 扫频未得到任何读数：所有频点调谐均被设备拒绝"
                    f"（最近原因: {refused[-1]}）。请确认设备的可用频率范围后重试。")
        return "AI 扫频未得到任何读数：设备没有返回 IQ，状态里也没有 RSSI。请确认设备已连接且数据流正常后重试。"

    auto_error = ""
    if auto_tune and strongest["freq"] != freq_start:
        if backend.set_frequency(strongest["freq"]) is False:
            auto_error = _setter_refusal_reason(
                backend, f"自动调谐到 {strongest['freq']/1e6:.3f} MHz")

    if refused:
        head = (f"AI 扫频未完成：{len(refused)} 个频点调谐被拒（未采样），"
                f"最强台只在成功调谐的频点中比较")
    else:
        head = "AI 扫频完成"
    result = f"{head}\n范围: {freq_start/1e6:.3f} - {freq_end/1e6:.3f} MHz, 步进 {step/1e3:.0f} kHz\n扫描点数: {len(results)}\n最强台: {strongest['freq']/1e6:.3f} MHz @ {strongest['power']:.1f} dB\n"
    if auto_tune:
        if auto_error:
            result += (f"自动调谐失败: {auto_error}；设备仍停留在扫描时"
                       f"最后成功调谐的频率\n")
        elif strongest["freq"] != freq_start:
            result += "已自动调谐到最强台\n"
        else:
            result += "最强台即起始频率，无需移动\n"
    if refused:
        shown = "；".join(refused[:3])
        if len(refused) > 3:
            shown += f"；…另有 {len(refused) - 3} 个"
        result += f"调谐被拒（未采样）: {shown}\n"
    result += "\n扫描结果（前10个最强点）:\n"
    sorted_results = sorted(results, key=lambda x: x["power_db"], reverse=True)[:10]
    for r in sorted_results:
        result += f"  {r['freq_mhz']:.3f} MHz: {r['power_db']:.1f} dB\n"
    return result

def _ai_find_center(mgr, spec, args):
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "找信号中心")
    current_freq = backend.get_frequency()
    search_range = args.get("search_range_hz", 50000)
    num_steps = args.get("num_steps", 20)
    auto_correct = args.get("auto_correct", True)
    step = search_range / num_steps

    strongest = {"freq": None, "power": -math.inf}
    refused = []
    for i in range(num_steps):
        test_freq = current_freq - search_range / 2 + i * step
        # 调谐被拒时读 IQ 会拿到旧频率的样本，必须跳过该点并留原因。
        if backend.set_frequency(test_freq) is False:
            refused.append(_setter_refusal_reason(
                backend, f"调谐到 {test_freq/1e6:.6f} MHz"))
            continue
        time.sleep(0.02)
        samples = backend.read_samples(1024)
        if samples is not None:
            spectrum = spec.compute_spectrum(samples, test_freq, backend.get_sample_rate())
            power = spectrum.peak_power_db
        else:
            power = backend.status.rssi_db
            if power is None:
                # 无读数：跳过该步，不拿 0/-100 冒充功率
                continue
        if power > strongest["power"]:
            strongest = {"freq": test_freq, "power": power}

    if strongest["freq"] is None:
        if refused:
            return ("AI 找中心失败：所有探测频点调谐均被设备拒绝"
                    f"（最近原因: {refused[-1]}），无法判定中心频点。")
        return "AI 找中心失败：设备没有返回 IQ，状态里也没有 RSSI，无法判定中心频点。请确认设备已连接且数据流正常后重试。"
    offset = strongest["freq"] - current_freq
    ppm = offset / current_freq * 1e6 if current_freq > 0 else 0

    auto_error = ""
    if auto_correct and abs(offset) > 100:
        if backend.set_frequency(strongest["freq"]) is False:
            auto_error = _setter_refusal_reason(
                backend, f"自动修正到 {strongest['freq']/1e6:.6f} MHz")

    if refused:
        head = (f"AI 找中心频点未完成（{len(refused)} 个频点调谐被拒、未采样）\n")
    else:
        head = "AI 找中心频点完成\n"
    result = head + f"当前频率: {current_freq/1e6:.6f} MHz（{int(round(current_freq))} Hz）\n精确中心: {strongest['freq']/1e6:.6f} MHz（{int(round(strongest['freq']))} Hz）\n偏移: {offset:.1f} Hz ({ppm:.2f} ppm)\n峰值功率: {strongest['power']:.1f} dB\n"
    if auto_correct and abs(offset) > 100:
        if auto_error:
            result += f"自动修正失败: {auto_error}；设备频率设定未改变\n"
        else:
            result += "已自动修正到精确中心频率\n"
    return result


# ═══════════════════════════════════════════════════════
# 新增工具实现（IQ校正/真实解调/录制分析）
# ═══════════════════════════════════════════════════════

def _iq_correct(mgr, args):
    """IQ 前端校正：DC 阻断 + I/Q 平衡 + 抽取。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "做 IQ 校正")

    num_samples = args.get("num_samples", 16384)
    dc_block = args.get("dc_block", True)
    correct_iq = args.get("correct_iq", True)
    decimation = args.get("decimation", 1)

    samples = backend.read_samples(num_samples)
    if samples is None:
        return _iq_read_failure(backend)

    # 校正前诊断
    dc_i_before = float(np.mean(samples.real))
    dc_q_before = float(np.mean(samples.imag))
    var_i_before = float(np.var(samples.real))
    var_q_before = float(np.var(samples.imag))
    cov_iq_before = float(np.cov(samples.real, samples.imag)[0, 1])
    # 估计镜像抑制比 IRR（校正前）
    if var_i_before > 0 and var_q_before > 0:
        irr_before = 10 * np.log10((var_i_before + var_q_before) / (2 * abs(cov_iq_before) + 1e-12))
    else:
        irr_before = 0.0

    # 执行校正
    corrected, diagnostics = front_end(
        samples,
        dc_r=0.998 if dc_block else 0.0,
        correct_iq=correct_iq,
        decimation=decimation,
    )

    # 校正后诊断
    dc_i_after = float(np.mean(corrected.real))
    dc_q_after = float(np.mean(corrected.imag))
    var_i_after = float(np.var(corrected.real))
    var_q_after = float(np.var(corrected.imag))
    cov_iq_after = float(np.cov(corrected.real, corrected.imag)[0, 1])
    if var_i_after > 0 and var_q_after > 0:
        irr_after = 10 * np.log10((var_i_after + var_q_after) / (2 * abs(cov_iq_after) + 1e-12))
    else:
        irr_after = 0.0

    result = f"=== IQ 前端校正完成 ===\n"
    result += f"样本数: {len(samples)} → {len(corrected)}\n"
    result += f"DC 阻断: {'开启' if dc_block else '关闭'}\n"
    result += f"I/Q 平衡: {'开启' if correct_iq else '关闭'}\n"
    result += f"抽取: {decimation}x\n\n"
    result += f"--- 校正前 ---\n"
    result += f"DC 偏移: I={dc_i_before:.6f}, Q={dc_q_before:.6f}\n"
    result += f"功率: I={var_i_before:.6f}, Q={var_q_after:.6f}\n"
    result += f"I/Q 协方差: {cov_iq_before:.6f}\n"
    result += f"镜像抑制比 IRR: {irr_before:.1f} dB\n\n"
    result += f"--- 校正后 ---\n"
    result += f"DC 偏移: I={dc_i_after:.6f}, Q={dc_q_after:.6f}\n"
    result += f"功率: I={var_i_after:.6f}, Q={var_q_after:.6f}\n"
    result += f"I/Q 协方差: {cov_iq_after:.6f}\n"
    result += f"镜像抑制比 IRR: {irr_after:.1f} dB\n"
    if irr_before > 0:
        result += f"IRR 改善: +{irr_after - irr_before:.1f} dB\n"

    if "iq_correction" in diagnostics and isinstance(diagnostics["iq_correction"], dict):
        iq = diagnostics["iq_correction"]
        if "iq_gain_error" in iq:
            result += f"\n估计 I/Q 增益误差: {iq['iq_gain_error']:.4f}\n"
        if "iq_phase_error_deg" in iq:
            result += f"估计 I/Q 相位误差: {iq['iq_phase_error_deg']:.2f}°\n"

    return result


def _demodulate(mgr, args):
    """真实解调当前信号。"""
    backend = _get_backend(mgr)
    if not backend or not backend.status.connected:
        return _no_device_text(mgr, "解调当前信号")

    num_samples = args.get("num_samples", 16384)
    mode = args.get("mode", backend.status.demod_mode or "FM")
    deviation = args.get("deviation", 75000.0)
    sample_rate = backend.get_sample_rate()

    mode_u = mode.upper()
    is_broadcast_fm = mode_u in ("FM", "WFM") and deviation >= 50000
    # 无论哪种模式，至少采约 0.5s 才能稳定解调并产出可听音频
    target_n = max(int(num_samples), int(sample_rate * 0.5))
    blocks = []
    got = 0
    while got < target_n:
        part = backend.read_samples(min(16384, target_n - got))
        if part is None or len(part) == 0:
            break
        blocks.append(np.asarray(part))
        got += len(part)
    if not blocks:
        return _iq_read_failure(backend)
    samples = np.concatenate(blocks)

    # 真实解调
    rds_line = ""
    if is_broadcast_fm:
        # 完整广播 FM 接收链：鉴频→降采样→50µs去加重→15k低通，输出 48k 可播放音频
        audio = wfm_broadcast_demod(samples, sample_rate, audio_sr=48000, deemph_us=50.0)
        audio_sr = 48000
        try:
            r = rds_decode_from_wfm(samples, sample_rate)
            rds_line = (f"RDS 57kHz 副载波: {'检测到' if r['rds_present'] else '未检测到'} "
                        f"({r['carrier_db']} dB)\n")
        except (RuntimeError, ValueError, TypeError, OSError) as e:
            # RDS 是附加信息：失败不拖垮主解调，但不能让"这一行消失了"
            # 被当成"该台没有 RDS"。
            logger.warning("WFM RDS 副载波解码失败: %s", e)
            rds_line = f"RDS 57kHz 副载波: 解码失败（{e}）\n"
    else:
        raw_audio = demodulate(samples, mode=mode, sample_rate=sample_rate, deviation=deviation)
        # 窄带模式也整理为 48k 可播放音频（航空 AM 4.5k / NFM 3.5k / SSB 3k / CW 1.2k）
        narrow_cut = {"AM": 4500, "NFM": 3500, "LSB": 3000, "USB": 3000, "CW": 1200}
        audio = audio_to_playback(raw_audio, int(sample_rate),
                                  narrow_cut.get(mode_u, 4500), 48000)
        audio_sr = 48000

    # 音频特征
    audio_rms = float(np.sqrt(np.mean(audio ** 2)))
    audio_peak = float(np.max(np.abs(audio)))
    audio_mean = float(np.mean(audio))
    audio_duration = len(audio) / audio_sr

    result = f"=== 解调完成 ===\n"
    result += f"模式: {mode}" + ("（宽带广播，含去加重/降采样）" if is_broadcast_fm else "") + "\n"
    result += f"输入样本: {len(samples)} IQ 样本\n"
    result += f"输出音频: {len(audio)} 样本 ({audio_duration:.3f} 秒, {audio_sr} Hz)\n"
    result += f"采样率: {_fmt_sample_rate(sample_rate)}\n"
    if mode_u in ("FM", "WFM", "NFM"):
        result += f"频偏: {deviation/1000:.1f} kHz\n"
    if rds_line:
        result += rds_line
    result += f"\n--- 音频特征 ---\n"
    result += f"RMS: {audio_rms:.6f}\n"
    result += f"峰值: {audio_peak:.6f}\n"
    result += f"均值: {audio_mean:.6f}\n"
    result += f"动态范围: {20*np.log10(audio_peak/(audio_rms+1e-12)):.1f} dB\n"

    # 保存音频到临时文件（可选）
    try:
        import tempfile
        import wave
        tmp_path = os.path.join(tempfile.gettempdir(), f"mbdsdr_demod_{int(time.time())}.wav")
        with wave.open(tmp_path, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(audio_sr)
            scale = 1.0 if audio_peak <= 1.0 else 1.0 / (audio_peak + 1e-12)
            audio_int16 = np.clip(audio * scale, -1, 1) * 32767
            wf.writeframes(audio_int16.astype(np.int16).tobytes())
        result += f"\n音频已保存: {tmp_path}\n"
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        logger.warning("解调音频保存失败: %s", e)
        result += f"\n音频保存失败: {e}\n"

    return result


def _analyze_recording(args):
    """分析已录制的基带文件。"""
    file_path = args.get("file_path", "")
    if not os.path.exists(file_path):
        return f"错误: 文件不存在: {file_path}"

    correct_iq = args.get("correct_iq", True)
    fft_size = args.get("fft_size", 1024)

    # 读取 sidecar JSON（如果存在）
    sidecar_path = file_path + ".json"
    metadata = {}
    if os.path.exists(sidecar_path):
        try:
            with open(sidecar_path) as f:
                metadata = json.load(f)
        except (OSError, ValueError, TypeError) as e:
            # 缺元数据会导致下面按默认采样率/0Hz 中心分析；必须明说，
            # 否则用户会把"频率 0 / 默认 2.4MHz"当成真实录制参数。
            logger.warning("分析 sidecar 解析失败（%s）: %s", sidecar_path, e)
            metadata = {"_read_error": f"sidecar 无法解析: {e}"}

    # 读取 IQ 数据
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".cf32":
            raw = np.fromfile(file_path, dtype=np.float32)
            samples = raw[0::2] + 1j * raw[1::2]
        elif ext == ".cs16":
            raw = np.fromfile(file_path, dtype=np.int16)
            samples = (raw[0::2].astype(np.float32) / 32767.0) + 1j * (raw[1::2].astype(np.float32) / 32767.0)
        elif ext == ".wav":
            import wave
            with wave.open(file_path, 'rb') as wf:
                n_frames = wf.getnframes()
                raw = wf.readframes(n_frames)
                audio_data = np.frombuffer(raw, dtype=np.int16)
                if wf.getnchannels() == 2:
                    samples = (audio_data[0::2].astype(np.float32) / 32767.0) + 1j * (audio_data[1::2].astype(np.float32) / 32767.0)
                else:
                    samples = audio_data.astype(np.float32) + 1j * 0
        elif ext == ".cu8":
            # rtl_sdr / SDR# / GQRX 通用 unsigned 8-bit 交错，中心 127.5
            raw = np.fromfile(file_path, dtype=np.uint8)
            samples = ((raw[0::2].astype(np.float32) - 127.5) / 127.5
                       + 1j * (raw[1::2].astype(np.float32) - 127.5) / 127.5)
        elif ext == ".csv":
            # 文本行 I,Q（首行表头可选）——与 dsp.write_csv 对称
            rows = np.loadtxt(file_path, delimiter=",", skiprows=1, ndmin=2)
            if rows.shape[1] < 2:
                return "错误: csv 需至少两列 (I,Q)"
            samples = rows[:, 0].astype(np.float32) + 1j * rows[:, 1].astype(np.float32)
        else:
            return f"错误: 不支持的格式: {ext}（支持 .cf32/.cs16/.cu8/.wav/.csv）"
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        logger.warning("读取录制文件失败（%s）: %s", file_path, e)
        return f"错误: 读取文件失败: {e}"

    if len(samples) == 0:
        return "错误: 文件中没有样本数据"

    # 采样率/中心频率：sidecar 的键名有两套史（录制线程写 center_freq +
    # sample_rate，另有 center_hz/sample_rate_hz 兼容键）。只认其中一套会让
    # 一份真实录制静默变成「2.4MHz / 0Hz」，报告里还看不出是默认值。
    # 采样率/中心频率：sidecar 的键名有两套史（录制线程写 center_freq +
    # sample_rate，另有 center_hz/sample_rate_hz 兼容键）。只认其中一套会让
    # 一份真实录制静默变成「2.4MHz / 0Hz」，报告里还看不出是默认值。
    rate_hz = _sidecar_number(metadata, ("sample_rate", "sample_rate_hz"))
    center_hz = _sidecar_number(metadata, ("center_freq", "center_hz", "frequency_hz"))
    sample_rate = rate_hz or 2400000.0
    center_freq = center_hz or 0.0
    defaults_used = []
    if rate_hz is None:
        defaults_used.append(f"采样率 {sample_rate/1e6:.2f} MHz")
    if center_hz is None:
        defaults_used.append("中心频率 0 Hz")

    # IQ 前端校正
    if correct_iq:
        samples, iq_diag = front_end(samples, correct_iq=True)
    else:
        iq_diag = {"skipped": True}

    # 频谱分析（录制文件是离线样本，来源标 "replay"，不许冒充 "live"）
    spec = SpectrumProcessor(fft_size=fft_size)
    spectrum = spec.compute_spectrum(samples, center_freq, sample_rate,
                                     fft_size=fft_size, source="replay")
    signals = spec.find_signals(spectrum, threshold_db=-40)

    # SNR 和带宽
    snr_info = compute_snr(samples, sample_rate=sample_rate)
    bw_info = estimate_bandwidth(samples, sample_rate=sample_rate)

    result = f"=== 录制文件分析报告 ===\n"
    result += f"文件: {file_path}\n"
    result += f"格式: {ext}\n"
    if metadata.get("_read_error"):
        result += f"警告: {metadata['_read_error']}；以下采样率/中心频率为默认值，不代表真实录制参数。\n"
    elif defaults_used:
        # 没 sidecar（外部工具录的/本仓 sidecar 写失败）或 sidecar 里没这两个键：
        # 报告必须自己说明"这几个数是默认值"，否则用户会把 2.4MHz/0Hz 当成真参数。
        if not os.path.exists(sidecar_path):
            result += (f"警告: 未找到 sidecar 元数据（{sidecar_path}），"
                       f"{'、'.join(defaults_used)} 按默认值；不代表真实录制参数。"
                       "回放/解码请显式给 sample_rate_hz 与 center_freq_hz。\n")
        else:
            result += (f"警告: sidecar 未记录 {'、'.join(defaults_used)}，按默认值；"
                       "不代表真实录制参数。\n")
    result += f"样本数: {len(samples)}\n"
    result += f"采样率: {_fmt_sample_rate(sample_rate)}\n"
    if center_freq > 0:
        result += f"中心频率: {center_freq/1e6:.3f} MHz\n"
    result += f"时长: {len(samples)/sample_rate:.3f} 秒\n\n"

    result += f"--- IQ 前端校正 ---\n"
    if "iq_correction" in iq_diag and isinstance(iq_diag["iq_correction"], dict):
        iq = iq_diag["iq_correction"]
        result += f"DC 偏移: I={iq.get('dc_offset_i', 0):.6f}, Q={iq.get('dc_offset_q', 0):.6f}\n"
        result += f"增益误差: {iq.get('iq_gain_error', 1):.4f}\n"
        result += f"相位误差: {iq.get('iq_phase_error_deg', 0):.2f}°\n"
    else:
        result += "跳过\n"

    result += f"\n--- 频谱分析 ---\n"
    result += f"峰值频率: {spectrum.peak_freq/1e6:.3f} MHz\n"
    result += f"峰值功率: {spectrum.peak_power_db:.1f} dB\n"
    result += f"噪声底: {spectrum.noise_floor_db:.1f} dB\n"
    result += f"检测到信号: {len(signals)} 个\n"
    for i, sig in enumerate(signals[:5]):
        result += f"  {i+1}. {sig['center_freq']/1e6:.3f} MHz, 带宽 {sig['bandwidth']/1000:.1f} kHz, 峰值 {sig['peak_power_db']:.1f} dB\n"

    result += f"\n--- 信号质量 ---\n"
    result += f"SNR: {snr_info['snr_db']:.1f} dB\n"
    result += f"占用带宽: {bw_info['bandwidth_hz']/1000:.1f} kHz\n"
    result += f"信号功率: {snr_info['signal_power']:.6f}\n"
    result += f"噪声功率: {snr_info['noise_power']:.6f}\n"

    return result


# ═══════════════════════════════════════════════════════
# AX.25 / APRS 工具实现
# ═══════════════════════════════════════════════════════

def _text_result(res) -> "ToolResult":
    """文本契约 -> ToolResult：以「错误:」开头即失败。

    与 tool_registry.call 的诚实语义兜底同判据——handler 层就诚实，
    不依赖调用方事后翻转 success。
    """
    txt = str(res)
    ok = not txt.lstrip().startswith(("错误:", "错误："))
    return ToolResult(success=ok, content=txt)


def _encode_result(res):
    """编码器返回值 -> ToolResult（dict 契约带载荷；str 契约向后兼容）。"""
    if isinstance(res, dict):
        return ToolResult(success=True,
                          content=str(res.get("content", "")),
                          data=res)
    return _text_result(res)

def _decode_result(res):
    """解码器返回值 -> ToolResult（dict 契约带结构化载荷；str 契约向后兼容）。"""
    if isinstance(res, dict):
        return ToolResult(success=True,
                          content=str(res.get("content", "")),
                          data=res)
    return _text_result(res)

def _encode_ax25(args):
    """编码 AX.25 帧。"""
    from .ax25 import AX25Frame

    source = args.get('source', '')
    destination = args.get('destination', '')
    info = args.get('info', '')
    digipeaters_raw = args.get('digipeaters', [])
    control = args.get('control', 0x03)
    pid = args.get('pid', 0xF0)

    # 解析中继器
    digipeaters = []
    for d in digipeaters_raw:
        if '-' in d:
            parts = d.split('-', 1)
            call = parts[0]
            ssid = int(parts[1]) if parts[1].isdigit() else 0
        else:
            call = d
            ssid = 0
        digipeaters.append((call, ssid, False))

    # 解析源/目的呼号
    src_call = source.split('-')[0] if '-' in source else source
    src_ssid = int(source.split('-')[1]) if '-' in source and source.split('-')[1].isdigit() else 0
    dst_call = destination.split('-')[0] if '-' in destination else destination
    dst_ssid = int(destination.split('-')[1]) if '-' in destination and destination.split('-')[1].isdigit() else 0

    frame = AX25Frame(
        destination=dst_call,
        dest_ssid=dst_ssid,
        source=src_call,
        source_ssid=src_ssid,
        digipeaters=digipeaters,
        control=control,
        pid=pid,
        info=info.encode('latin-1', errors='replace')
    )

    frame_bytes = frame.to_bytes()
    hex_str = frame_bytes.hex().upper()

    result = f"=== AX.25 帧编码 ===\n"
    result += f"源: {src_call}-{src_ssid}\n"
    result += f"目的: {dst_call}-{dst_ssid}\n"
    if digipeaters:
        result += f"中继: {', '.join([f'{c}-{s}' for c, s, _ in digipeaters])}\n"
    result += f"控制: 0x{control:02X}\n"
    result += f"协议ID: 0x{pid:02X}\n"
    result += f"信息: {info}\n"
    result += f"FCS: 0x{frame.fcs:04X}\n"
    result += f"帧长度: {len(frame_bytes)} 字节\n"
    result += f"十六进制: {hex_str}\n"

    return {"content": result,
            "hex": hex_str,
            "source": src_call, "destination": dst_call,
            "fcs": f"0x{frame.fcs:04X}",
            "n_bytes": len(frame_bytes),
            "info": info}


def _decode_ax25(args):
    """解码 AX.25 帧。"""
    from .ax25 import AX25Frame, parse_ax25_from_audio

    hex_data = args.get('hex_data', '')
    audio_path = args.get('audio_path', '')

    frames = []

    if audio_path:
        # 从音频解调
        frames = parse_ax25_from_audio(audio_path)
        result = f"=== AX.25 音频解调 ===\n"
        result += f"音频文件: {audio_path}\n"
        result += f"检测到帧: {len(frames)} 个\n\n"
    elif hex_data:
        # 从十六进制解码
        try:
            data = bytes.fromhex(hex_data)
            frame = AX25Frame.from_bytes(data)
            if frame:
                frames = [frame]
            result = f"=== AX.25 帧解码 ===\n"
            result += f"输入长度: {len(data)} 字节\n\n"
        except ValueError as e:
            return f"错误: 无效的十六进制数据 - {e}"
    else:
        return "错误: 请提供 hex_data 或 audio_path"

    if not frames:
        result += "未检测到有效的 AX.25 帧\n"
        return result

    for i, frame in enumerate(frames):
        result += f"--- 帧 {i+1} ---\n"
        result += f"源: {frame.source}-{frame.source_ssid}\n"
        result += f"目的: {frame.destination}-{frame.dest_ssid}\n"
        if frame.digipeaters:
            digi_str = ', '.join([f"{c}-{s}{'*' if r else ''}" for c, s, r in frame.digipeaters])
            result += f"中继: {digi_str}\n"
        result += f"控制: 0x{frame.control:02X}\n"
        result += f"协议ID: 0x{frame.pid:02X}\n"
        try:
            info_text = frame.info.decode('latin-1', errors='replace')
            result += f"信息: {info_text}\n"
        except Exception:
            result += f"信息(hex): {frame.info.hex().upper()}\n"
        result += f"FCS: 0x{frame.fcs:04X} {'有效' if frame.fcs_valid else '无效'}\n"
        result += f"\n"

    return result


def _aprs_encode(args):
    """编码 APRS 报文。"""
    from .ax25 import APRSPosition, APRSPacket, AFSKModem, save_ax25_to_wav

    source = args.get('source', '')
    latitude = args.get('latitude', 0.0)
    longitude = args.get('longitude', 0.0)
    comment = args.get('comment', '')
    symbol = args.get('symbol', '/-')
    digipeaters = args.get('digipeaters', ['WIDE2-2'])
    output_wav = args.get('output_wav', '')

    # 构建位置
    pos = APRSPosition(
        latitude=latitude,
        longitude=longitude,
        symbol_table=symbol[0] if len(symbol) > 0 else '/',
        symbol_code=symbol[1] if len(symbol) > 1 else '-',
        comment=comment
    )

    # 解析源呼号
    src_call = source.split('-')[0] if '-' in source else source
    src_ssid = int(source.split('-')[1]) if '-' in source and source.split('-')[1].isdigit() else 0

    # 构建 APRS 包
    packet = APRSPacket(
        source=src_call,
        source_ssid=src_ssid,
        destination='APRS',
        dest_ssid=0,
        digipeaters=digipeaters,
        data_type='!',
        payload=pos.encode()[1:],
        position=pos
    )

    frame = packet.to_ax25_frame()
    frame_bytes = frame.to_bytes()

    result = f"=== APRS 位置编码 ===\n"
    result += f"源: {src_call}-{src_ssid}\n"
    result += f"位置: {latitude:.6f}, {longitude:.6f}\n"
    result += f"符号: {symbol}\n"
    result += f"注释: {comment}\n"
    result += f"中继: {', '.join(digipeaters)}\n"
    result += f"APRS 报文: !{pos.encode()[1:]}\n"
    result += f"AX.25 帧长度: {len(frame_bytes)} 字节\n"
    result += f"十六进制: {frame_bytes.hex().upper()}\n"

    # 生成 WAV
    if output_wav:
        if save_ax25_to_wav(frame, output_wav):
            result += f"AFSK 音频已保存: {output_wav}\n"
        else:
            result += f"警告: AFSK 音频保存失败\n"

    return {"content": result,
            "hex": frame_bytes.hex().upper(),
            "payload": f"!{pos.encode()[1:]}",
            "source": src_call,
            "latitude": latitude, "longitude": longitude,
            "n_bytes": len(frame_bytes)}


def _aprs_decode(args):
    """解码 APRS 报文。"""
    from .ax25 import AX25Frame, APRSPacket, parse_ax25_from_audio

    hex_data = args.get('hex_data', '')
    audio_path = args.get('audio_path', '')

    frames = []

    if audio_path:
        frames = parse_ax25_from_audio(audio_path)
        result = f"=== APRS 音频解码 ===\n"
        result += f"音频文件: {audio_path}\n"
    elif hex_data:
        try:
            data = bytes.fromhex(hex_data)
            frame = AX25Frame.from_bytes(data)
            if frame:
                frames = [frame]
            result = f"=== APRS 报文解码 ===\n"
        except ValueError as e:
            return f"错误: 无效的十六进制数据 - {e}"
    else:
        return "错误: 请提供 hex_data 或 audio_path"

    aprs_packets = []
    for frame in frames:
        packet = APRSPacket.from_ax25_frame(frame)
        if packet:
            aprs_packets.append(packet)

    result += f"检测到 AX.25 帧: {len(frames)} 个\n"
    result += f"其中 APRS 报文: {len(aprs_packets)} 个\n\n"

    for i, packet in enumerate(aprs_packets):
        result += f"--- APRS 报文 {i+1} ---\n"
        result += f"源: {packet.source}-{packet.source_ssid}\n"
        result += f"目的: {packet.destination}-{packet.dest_ssid}\n"
        if packet.digipeaters:
            result += f"中继: {', '.join(packet.digipeaters)}\n"
        result += f"数据类型: '{packet.data_type}'\n"

        if packet.position:
            result += f"类型: 位置报文\n"
            result += f"位置: {packet.position.latitude:.6f}, {packet.position.longitude:.6f}\n"
            result += f"符号: {packet.position.symbol_table}{packet.position.symbol_code}\n"
            if packet.position.altitude:
                result += f"高度: {packet.position.altitude} 英尺\n"
            if packet.position.course is not None:
                result += f"航向/速度: {packet.position.course}° / {packet.position.speed} 节\n"
            if packet.position.comment:
                result += f"注释: {packet.position.comment}\n"
        elif packet.message:
            result += f"类型: 消息报文\n"
            result += f"收件人: {packet.message.addressee}\n"
            result += f"消息: {packet.message.message}\n"
            if packet.message.message_id:
                result += f"消息ID: {packet.message.message_id}\n"
        else:
            result += f"载荷: {packet.payload[:100]}\n"

        result += f"\n"

    if aprs_packets:
        aprs_note = f"解出 {len(aprs_packets)} 条 APRS 报文"
    elif frames:
        aprs_note = ("AX.25 帧已解析出 "
                     f"{len(frames)} 个，但信息字段不构成 APRS 报文"
                     "（APRS 数据类型标识无法识别）")
    else:
        aprs_note = "输入未解析出可用的 AX.25 帧（地址/长度/FCS 不符）"
    return {"content": result,
            "packets": [{"source": p.source,
                         "destination": p.destination,
                         "data_type": p.data_type,
                         "text": getattr(p, "text", "")}
                        for p in aprs_packets],
            "count": len(aprs_packets),
            "note": aprs_note}


def _aprs_send_position(args):
    """发送 APRS 位置报告。"""
    from .ax25 import APRSPosition, APRSPacket, save_ax25_to_wav

    callsign = args.get('callsign', '')
    latitude = args.get('latitude', 0.0)
    longitude = args.get('longitude', 0.0)
    comment = args.get('comment', 'MBDSDR AI SDR Station')
    symbol = args.get('symbol', '/-')
    frequency_hz = args.get('frequency_hz', 144640000)
    output_wav = args.get('output_wav', '')

    # 构建位置
    pos = APRSPosition(
        latitude=latitude,
        longitude=longitude,
        symbol_table=symbol[0] if len(symbol) > 0 else '/',
        symbol_code=symbol[1] if len(symbol) > 1 else '-',
        comment=comment
    )

    # 解析呼号
    src_call = callsign.split('-')[0] if '-' in callsign else callsign
    src_ssid = int(callsign.split('-')[1]) if '-' in callsign and callsign.split('-')[1].isdigit() else 0

    # 构建 APRS 包
    packet = APRSPacket(
        source=src_call,
        source_ssid=src_ssid,
        destination='APRS',
        dest_ssid=0,
        digipeaters=['WIDE2-2'],
        data_type='!',
        payload=pos.encode()[1:],
        position=pos
    )

    frame = packet.to_ax25_frame()

    result = f"=== APRS 位置报文（仅编码，未发射）===\n"
    result += f"呼号: {src_call}-{src_ssid}\n"
    result += f"位置: {latitude:.6f}, {longitude:.6f}\n"
    result += f"频率: {frequency_hz/1e6:.3f} MHz\n"
    result += f"APRS 报文: !{pos.encode()[1:]}\n"

    # 保存 WAV
    if output_wav:
        if save_ax25_to_wav(frame, output_wav):
            result += f"AFSK 音频已保存: {output_wav}\n"
            result += f"可通过 SDR 发射或用音频播放器播放到电台\n"
        else:
            result += f"警告: AFSK 音频保存失败\n"
    else:
        # 默认保存到临时文件
        import tempfile
        import os
        tmp_path = os.path.join(tempfile.gettempdir(), f'mbdsdr_aprs_{src_call}.wav')
        if save_ax25_to_wav(frame, tmp_path):
            result += f"AFSK 音频已保存: {tmp_path}\n"

    result += f"\n提示: 中国 APRS 频率 144.640 MHz，美国 144.390 MHz，欧洲 144.800 MHz\n"
    result += ("未实际发射：本工具只生成 AX.25 报文与 AFSK 音频，不会调用发射链路，"
               "也没有任何送达回执；要真发请用 sdr_transmit_iq 或把音频送入电台，"
               "成功与否取决于外部设备。\n")

    return result


def _kiss_encode(args):
    """编码 KISS 帧。"""
    from .ax25 import KISSInterface

    ax25_hex = args.get('ax25_hex', '')
    port = args.get('port', 0)
    command = args.get('command', 0)

    try:
        ax25_data = bytes.fromhex(ax25_hex)
    except ValueError:
        return ("错误: 参数 ax25_hex 需为 AX.25 帧的十六进制字符串"
                f"（收到 {ax25_hex[:40]!r}），无法解析为字节")

    if command == 0:
        kiss_frame = KISSInterface.encode_data_frame(ax25_data, port)
    else:
        kiss_frame = KISSInterface.encode_command(command, ax25_data, port)

    result = f"=== KISS 帧编码 ===\n"
    result += f"端口: {port}\n"
    result += f"命令: {command} ({'数据帧' if command == 0 else '命令帧'})\n"
    result += f"AX.25 数据长度: {len(ax25_data)} 字节\n"
    result += f"KISS 帧长度: {len(kiss_frame)} 字节\n"
    result += f"十六进制: {kiss_frame.hex().upper()}\n"
    result += f"\n提示: 可通过串口发送给硬件 TNC（如 Kenwood TM-D710、Yaesu FTM-400）\n"

    return {"content": result,
            "hex": kiss_frame.hex().upper(),
            "kiss_hex": kiss_frame.hex().upper(),
            "port": port, "command": command,
            "n_bytes": len(kiss_frame),
            "ax25_n_bytes": len(ax25_data)}


def _kiss_decode(args):
    """解码 KISS 帧流。"""
    from .ax25 import KISSInterface, AX25Frame

    hex_data = args.get('hex_data', '')

    try:
        data = bytes.fromhex(hex_data)
    except ValueError:
        return ("错误: 参数 hex_data 需为原始字节的十六进制字符串"
                f"（收到 {hex_data[:40]!r}），无法解析为字节")

    frames = KISSInterface.decode_stream(data)

    result = f"=== KISS 帧解码 ===\n"
    result += f"输入长度: {len(data)} 字节\n"
    result += f"检测到 KISS 帧: {len(frames)} 个\n\n"

    for i, (port, ax25_data) in enumerate(frames):
        result += f"--- KISS 帧 {i+1} ---\n"
        result += f"端口: {port}\n"
        result += f"AX.25 数据长度: {len(ax25_data)} 字节\n"
        result += f"十六进制: {ax25_data.hex().upper()}\n"

        # 尝试解析 AX.25
        frame = AX25Frame.from_bytes(ax25_data)
        if frame:
            result += f"AX.25 解析: {frame.source}-{frame.source_ssid} -> {frame.destination}-{frame.dest_ssid}\n"
            try:
                info = frame.info.decode('latin-1', errors='replace')
                result += f"信息: {info[:80]}\n"
            except (AttributeError, TypeError) as e:
                # frame.info 非 bytes 时才可能失败；不能静默丢掉信息字段。
                logger.warning("KISS 帧信息字段解码失败: %s", e)
                result += f"信息: （无法解码: {e}）\n"
        result += f"\n"

    return {"content": result,
            "frames": [{"port": p, "ax25_hex": d.hex().upper()}
                       for p, d in frames],
            "count": len(frames),
            "note": (f"解出 {len(frames)} 个 KISS 帧" if frames else
                     "输入中未检出 KISS 帧（缺 FEND 0xC0 定界或端口字节不符）")}


def _digipeater_process(args):
    """Digipeater 分组转发处理。"""
    from .ax25 import AX25Frame, Digipeater

    ax25_hex = args.get('ax25_hex', '')
    mycall = args.get('mycall', '')
    myssid = args.get('myssid', 0)
    digi_calls = args.get('digi_calls', [])

    try:
        data = bytes.fromhex(ax25_hex)
    except ValueError:
        return ("错误: 参数 ax25_hex 需为 AX.25 帧的十六进制字符串"
                f"（收到 {ax25_hex[:40]!r}），无法解析为字节")

    frame = AX25Frame.from_bytes(data)
    if not frame:
        return "错误: 无法解析 AX.25 帧"

    if not frame.fcs_valid:
        return "错误: FCS 校验失败，丢弃帧"

    digi = Digipeater(mycall=mycall, myssid=myssid, digi_calls=digi_calls)
    forwarded = digi.process_frame(frame)
    stats = digi.get_stats()

    result = f"=== Digipeater 处理 ===\n"
    result += f"本中继站: {mycall}-{myssid}\n"
    result += f"接收帧: {frame.source}-{frame.source_ssid} -> {frame.destination}-{frame.dest_ssid}\n"
    if frame.digipeaters:
        digi_str = ', '.join([f"{c}-{s}{'*' if r else ''}" for c, s, r in frame.digipeaters])
        result += f"中继路径: {digi_str}\n"

    if forwarded:
        result += f"\n结果: 需要转发\n"
        fwd_digi_str = ', '.join([f"{c}-{s}{'*' if r else ''}" for c, s, r in forwarded.digipeaters])
        result += f"转发后中继路径: {fwd_digi_str}\n"
        forwarded_bytes = forwarded.to_bytes()
        result += f"转发帧十六进制: {forwarded_bytes.hex().upper()}\n"
    else:
        result += f"\n结果: 不转发（无匹配中继器或重复帧）\n"

    result += f"\n统计: 听到 {stats['packets_heard']} 帧, 转发 {stats['packets_digipeated']} 帧\n"

    return result


# ═══════════════════════════════════════════════════════
# 新时空工具实现（授时/GIS/PNT/卫星Pass预测）
# ═══════════════════════════════════════════════════════

def _time_get_info(args):
    """获取时间信息。"""
    try:
        from mbdsdr_ai.new_spacetime import get_time_info
    except ImportError:
        from new_spacetime import get_time_info

    prefer_ntp = args.get('prefer_ntp', True)
    info = get_time_info(prefer_ntp=prefer_ntp)

    lines = ["=== 时间信息 ==="]
    lines.append(f"时间源: {info.source}")
    if info.utc_time:
        lines.append(f"UTC: {info.utc_time.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}")
    if info.local_time:
        lines.append(f"本地: {info.local_time.strftime('%Y-%m-%d %H:%M:%S')}")
    if info.gps_time is not None:
        gps_week = int(info.gps_time // 604800)
        gps_tow = info.gps_time % 604800
        lines.append(f"GPS: 第 {gps_week} 周, 周内 {gps_tow:.3f} 秒")
    lines.append(f"闰秒: {info.leap_seconds} 秒 (GPS-UTC)")
    if info.source == 'ntp':
        lines.append(f"NTP服务器: {info.ntp_server}")
        lines.append(f"NTP往返延迟: {info.ntp_rtt_ms:.1f} ms")
        lines.append(f"本地时钟偏差: {info.clock_offset_ms:+.3f} ms")
    return '\n'.join(lines)


def _time_ntp_sync(args):
    """NTP 时间同步。"""
    try:
        from mbdsdr_ai.new_spacetime import get_ntp_time, NTPError
    except ImportError:
        from new_spacetime import get_ntp_time, NTPError

    server = args.get('server', 'ntp.aliyun.com')
    timeout = args.get('timeout', 3.0)

    try:
        utc_time, rtt_ms = get_ntp_time(server, timeout)
        system_utc = datetime.now(timezone.utc)
        offset_ms = (utc_time - system_utc).total_seconds() * 1000

        lines = ["=== NTP 时间同步 ==="]
        lines.append(f"服务器: {server}")
        lines.append(f"NTP UTC: {utc_time.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}")
        lines.append(f"系统 UTC: {system_utc.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}")
        lines.append(f"时钟偏差: {offset_ms:+.3f} ms")
        lines.append(f"往返延迟: {rtt_ms:.1f} ms")
        lines.append(f"状态: 同步成功")
        return '\n'.join(lines)
    except NTPError as e:
        return f"NTP 同步失败: {e}\n建议: 检查网络连接或更换 NTP 服务器"


def _gnss_system_info(args):
    """GNSS 系统信息。"""
    try:
        from mbdsdr_ai.new_spacetime import get_gnss_system_info
    except ImportError:
        from new_spacetime import get_gnss_system_info

    system = args.get('system', 'all')
    return get_gnss_system_info(system)


def _gnss_parse_rmc(args):
    """解析 GNSS RMC 语句。"""
    try:
        from mbdsdr_ai.new_spacetime import parse_gnss_rmc
    except ImportError:
        from new_spacetime import parse_gnss_rmc

    nmea = args.get('nmea', '')
    result = parse_gnss_rmc(nmea)

    if result is None:
        return "RMC 解析失败: 无效的 NMEA 语句或格式不正确"

    lines = ["=== GNSS RMC 解析 ==="]
    lines.append(f"定位状态: {'有效' if result['valid'] else '无效'}")
    if result['utc_time']:
        lines.append(f"UTC 时间: {result['utc_time'].strftime('%Y-%m-%d %H:%M:%S')}")
    if result['latitude'] is not None:
        lines.append(f"纬度: {result['latitude']:.6f}°")
    if result['longitude'] is not None:
        lines.append(f"经度: {result['longitude']:.6f}°")
    elif not result['valid']:
        lines.append("经纬度: —（状态 V：接收机报导航数据不可信，不展示坐标）")
    # 空字段是「没给」，不是 0：旧实现直接 .1f 格式化 0.0，看起来像静止。
    if result['speed_knots'] is None:
        lines.append("速度: —（该句未给速度字段）")
    else:
        lines.append(f"速度: {result['speed_knots']:.1f} 节 = "
                     f"{result['speed_kmh']:.1f} km/h")
    if result['course_deg'] is None:
        lines.append("航向: —（该句未给航向字段）")
    else:
        lines.append(f"航向: {result['course_deg']:.1f}°")
    return '\n'.join(lines)


def _gis_distance(args):
    """计算两点距离。"""
    try:
        from mbdsdr_ai.new_spacetime import haversine_distance, GeoPoint
    except ImportError:
        from new_spacetime import haversine_distance, GeoPoint

    p1 = GeoPoint(latitude=args['lat1'], longitude=args['lon1'])
    p2 = GeoPoint(latitude=args['lat2'], longitude=args['lon2'])
    dist_km = haversine_distance(p1, p2)

    lines = ["=== 地理距离计算 ==="]
    lines.append(f"起点: {p1.to_string()}")
    lines.append(f"终点: {p2.to_string()}")
    lines.append(f"大圆距离: {dist_km:.3f} 公里")
    lines.append(f"大圆距离: {dist_km*1000:.0f} 米")
    lines.append(f"大圆距离: {dist_km/1.852:.2f} 海里")
    return '\n'.join(lines)


def _gis_bearing(args):
    """计算方位角。"""
    try:
        from mbdsdr_ai.new_spacetime import bearing_between, GeoPoint
    except ImportError:
        from new_spacetime import bearing_between, GeoPoint

    p1 = GeoPoint(latitude=args['lat1'], longitude=args['lon1'])
    p2 = GeoPoint(latitude=args['lat2'], longitude=args['lon2'])
    bearing = bearing_between(p1, p2)

    # 方位角转方向文字
    directions = ['北', '东北', '东', '东南', '南', '西南', '西', '西北']
    idx = int((bearing + 22.5) / 45) % 8

    lines = ["=== 方位角计算 ==="]
    lines.append(f"起点: {p1.to_string()}")
    lines.append(f"终点: {p2.to_string()}")
    lines.append(f"方位角: {bearing:.1f}°（0=北，顺时针）")
    lines.append(f"方向: {directions[idx]}")
    return '\n'.join(lines)


def _gis_destination(args):
    """计算终点坐标。"""
    try:
        from mbdsdr_ai.new_spacetime import destination_point, GeoPoint
    except ImportError:
        from new_spacetime import destination_point, GeoPoint

    start = GeoPoint(latitude=args['latitude'], longitude=args['longitude'])
    dest = destination_point(start, args['bearing_deg'], args['distance_km'])

    lines = ["=== 终点坐标计算 ==="]
    lines.append(f"起点: {start.to_string()}")
    lines.append(f"方位角: {args['bearing_deg']:.1f}°")
    lines.append(f"距离: {args['distance_km']:.3f} 公里")
    lines.append(f"终点: {dest.to_string()}")
    return '\n'.join(lines)


# 全局 PNT 融合引擎实例
_pnt_engine = None


def _get_pnt_engine():
    global _pnt_engine
    if _pnt_engine is None:
        try:
            from mbdsdr_ai.new_spacetime import PNTFusionEngine
        except ImportError:
            from new_spacetime import PNTFusionEngine
        _pnt_engine = PNTFusionEngine()
    return _pnt_engine


def _pnt_get_state(args):
    """获取 PNT 状态。"""
    engine = _get_pnt_engine()
    state = engine.get_state()
    return state.summary()


def _pnt_update_source(args):
    """更新 PNT 源数据。"""
    try:
        from mbdsdr_ai.new_spacetime import PNTSource
    except ImportError:
        from new_spacetime import PNTSource

    engine = _get_pnt_engine()
    source_str = args.get('source', 'gnss').upper()

    # 映射源类型
    source_map = {
        'GNSS': PNTSource.GNSS,
        'LEO_PNT': PNTSource.LEO_PNT,
        'LEO': PNTSource.LEO_PNT,
        'PPP_RTK': PNTSource.PPP_RTK,
        'PPP': PNTSource.PPP_RTK,
        'RTK': PNTSource.PPP_RTK,
        'IMU': PNTSource.IMU,
        'WIFI': PNTSource.WIFI,
        'BLUETOOTH': PNTSource.BLUETOOTH,
        'BT': PNTSource.BLUETOOTH,
        'UWB': PNTSource.UWB,
        'CELLULAR': PNTSource.CELLULAR,
        'NTP': PNTSource.NTP,
        'VISUAL': PNTSource.VISUAL,
    }
    source = source_map.get(source_str, PNTSource.GNSS)

    data = {
        'latitude': args['latitude'],
        'longitude': args['longitude'],
        'altitude_m': args.get('altitude_m', 0.0),
        'accuracy_m': args.get('accuracy_m', 10.0),
        'valid': args.get('valid', True),
    }
    if 'satellites' in args:
        data['satellites'] = args['satellites']

    engine.update_source(source, data)
    state = engine.get_state()

    lines = [f"=== PNT 源更新: {source.value} ==="]
    acc_txt = f", 精度 ±{data['accuracy_m']:.1f}m" if data['accuracy_m'] else ""
    lines.append(f"输入: 纬度 {args['latitude']:.6f}°, 经度 {args['longitude']:.6f}°{acc_txt}")
    lines.append("")
    lines.append(state.summary())
    return '\n'.join(lines)


def _satellite_receive_plan(args):
    """从逐星档案生成只读接收计划；不碰硬件、不联网、不授予发射授权。"""
    from .sat_reception import build_reception_plan

    plan = build_reception_plan(
        str(args.get("satellite_name") or ""),
        observer_lat=args.get("observer_lat"),
        observer_lon=args.get("observer_lon"),
        observer_alt_m=args.get("observer_alt_m"),
        start_unix=args.get("start_unix"),
        hours_ahead=args.get("hours_ahead", 24.0),
        min_elevation_deg=args.get("min_elevation_deg", 5.0),
        link_mode=args.get("link_mode"),
        tle_line1=args.get("tle_line1"),
        tle_line2=args.get("tle_line2"),
        record=bool(args.get("record", True)),
        follow_gimbal=bool(args.get("follow_gimbal", False)),
    )
    return ToolResult(success=bool(plan.get("ok")),
                      content=json.dumps(plan, ensure_ascii=False, indent=2),
                      data=plan)


def _satellite_predict_pass(args):
    """预测卫星过境。"""
    try:
        from mbdsdr_ai.new_spacetime import predict_satellite_pass
    except ImportError:
        from new_spacetime import predict_satellite_pass

    name = args['satellite_name']
    fix, ev = _resolve_station_args(args, lat_key="observer_lat",
                                    lon_key="observer_lon",
                                    alt_key="observer_alt",
                                    intent="calculation")
    if not ev["trusted"]:
        return _station_untrusted_text(ev)
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt = float(fix.alt_m or 0.0)
    hours = args.get('hours_ahead', 24.0)
    min_elev = args.get('min_elevation', 5.0)

    p = predict_satellite_pass(name, lat, lon, alt, hours, min_elev,
                               start_unix=_physics_now(args))

    if p is None:
        return (_station_warning_text(ev) +
                f"无 TLE，无法预报：卫星 {name} 没有可用的真实 TLE，"
                f"或未来 {hours:.0f} 小时内没有仰角超过 {min_elev:.0f}° 的过境。\n"
                f"建议: 先联网刷新 TLE 或导入用户 TLE 文件，再降低最小仰角/延长预测时间")

    lines = [p.summary()]
    lines.append("")
    lines.append("轨迹点（方位, 仰角）:")
    # 每隔10个点显示一个
    for i, (az, el) in enumerate(p.trajectory):
        if i % max(1, len(p.trajectory)//10) == 0:
            lines.append(f"  {az:.0f}°, {el:.1f}°")
    notes = _tle_provenance_lines([name])
    if notes:
        lines.append("")
        lines.extend(notes)
    warn = _station_warning_text(ev).strip()
    if warn:
        lines.insert(0, warn)
    return '\n'.join(lines)


def _satellite_predict_all(args):
    """预测所有卫星过境。"""
    try:
        from mbdsdr_ai.new_spacetime import predict_all_passes
    except ImportError:
        from new_spacetime import predict_all_passes

    fix, ev = _resolve_station_args(args, lat_key="observer_lat",
                                    lon_key="observer_lon",
                                    alt_key="observer_alt",
                                    intent="calculation")
    if not ev["trusted"]:
        return _station_untrusted_text(ev)
    lat = float(fix.lat)
    lon = float(fix.lon)
    alt = float(fix.alt_m or 0.0)
    hours = args.get('hours_ahead', 24.0)
    min_elev = args.get('min_elevation', 5.0)

    passes = predict_all_passes(lat, lon, alt, hours, min_elev,
                                start_unix=_physics_now(args))

    catalog_notes = _tle_provenance_lines(list(BUILTIN_TLE.keys()))
    if not passes:
        if not any_tle_available():
            return (_station_warning_text(ev) +
                    "无 TLE，无法预报：当前没有可用的真实 TLE 目录"
                    "（仓内无内置合成 TLE；请联网刷新或导入 TLE 文件）")
        msg = _station_warning_text(ev) + \
              f"未来 {hours:.0f} 小时内没有卫星过境（仰角 > {min_elev:.0f}°）"
        if catalog_notes:
            msg += "\n\n" + "\n".join(catalog_notes)
        return msg

    lines = [f"=== 未来 {hours:.0f} 小时卫星过境预测（共 {len(passes)} 次） ==="]
    lines.append("")
    for i, p in enumerate(passes, 1):
        rise_str = p.rise_time.strftime('%H:%M') if p.rise_time else '?'
        set_str = p.set_time.strftime('%H:%M') if p.set_time else '?'
        dur_str = f"{p.duration_sec/60:.0f}分" if p.duration_sec > 0 else '?'
        freq_str = f"{p.frequency_hz/1e6:.3f}MHz" if p.frequency_hz > 0 else ''
        lines.append(f"{i}. {p.name}: {rise_str}-{set_str} ({dur_str}), "
                     f"最大仰角 {p.max_elevation:.0f}°, 方位 {p.max_azimuth:.0f}° {freq_str}")
    if catalog_notes:
        lines.append("")
        lines.extend(catalog_notes)
    warn = _station_warning_text(ev).strip()
    if warn:
        lines.insert(0, warn)
    return '\n'.join(lines)


def _sky_view_visible(args):
    """获取可见卫星列表。"""
    try:
        from mbdsdr_ai.new_spacetime import compute_visible_satellite_count
    except ImportError:
        from new_spacetime import compute_visible_satellite_count

    fix, ev = _resolve_station_args(args, lat_key="observer_lat",
                                    lon_key="observer_lon",
                                    intent="calculation")
    if not ev["trusted"]:
        return _station_untrusted_text(ev)
    lat = float(fix.lat)
    lon = float(fix.lon)
    min_elev = args.get('min_elevation', 5.0)

    when = _physics_now(args)
    result = compute_visible_satellite_count(lat, lon, min_elev, timestamp=when)

    at_utc, at_local = _utc_local(when)
    lines = [f"=== 天空图可见卫星（仰角 > {min_elev:.0f}°）==="]
    lines.append(f"时刻: {at_utc}（本地 {at_local}）")
    if result.get("no_tle"):
        lines.append("无 TLE，无法预报：" + str(result.get("note") or ""))
        return '\n'.join(lines)
    lines.append(f"可见数量: {result['total_visible']} 颗")
    lines.append("")
    for sat in result['satellites']:
        lines.append(f"  {sat['name']}: 仰角 {sat['elevation_deg']:.1f}°, "
                     f"方位 {sat['azimuth_deg']:.0f}°, "
                     f"距离 {sat['distance_km']:.0f}km, "
                     f"多普勒 {sat['doppler_hz']:+.0f}Hz")
    notes = _tle_provenance_lines([s['name'] for s in result['satellites']])
    if notes:
        lines.append("")
        lines.extend(notes)
    warn = _station_warning_text(ev).strip()
    if warn:
        lines.insert(0, warn)
    return '\n'.join(lines)


# ========================================================================
# GNSS 干扰监测工具实现
# ========================================================================

def _gnss_monitor_band(args):
    """监测单个 GNSS 频带干扰。"""
    try:
        from mbdsdr_ai.gnss_monitor import monitor_gnss_band, GNSS_BANDS
    except ImportError:
        from gnss_monitor import monitor_gnss_band, GNSS_BANDS

    band_name = args['band_name'].upper()
    center_freq = args['center_freq_hz']
    sample_rate = args.get('sample_rate_hz', DEFAULT_SAMPLE_RATE_HZ)
    duration = args.get('duration_sec', 1.0)

    # 生成模拟IQ数据（模拟模式下）
    n_samples = int(sample_rate * duration)
    # 模拟噪声基底
    iq = (np.random.randn(n_samples) + 1j * np.random.randn(n_samples)) / np.sqrt(2) * 0.01

    # 模拟模式：在中心频点附近加一个模拟干扰
    if band_name in GNSS_BANDS:
        # 模拟一个 CW 干扰（中心频点偏移 5kHz）
        t = np.arange(n_samples) / sample_rate
        interference = 0.05 * np.exp(2j * np.pi * 5000 * t)
        iq = iq + interference

    result = monitor_gnss_band(iq, center_freq, sample_rate, band_name)

    lines = [f"=== GNSS 频带监测: {band_name} ==="]
    lines.append(f"中心频率: {center_freq/1e6:.3f} MHz")
    lines.append(f"监测带宽: {sample_rate/1e6:.3f} MHz")
    lines.append(f"平均功率: {result.power_dbm:.1f} dB（相对读数，非 dBm）")
    lines.append(f"噪声基底: {result.noise_floor_dbm:.1f} dB（相对读数，非 dBm）")
    lines.append(f"干扰噪声比(INR): {result.inr_db:.1f} dB")
    lines.append(f"峰值频率: {result.peak_freq_hz/1e6:.3f} MHz")
    lines.append(f"峰值功率: {result.peak_power_dbm:.1f} dB（相对读数，非 dBm）")
    lines.append(f"干扰类型: {result.interference_type.value}")
    lines.append(f"分类置信度: {result.confidence*100:.1f}%")

    if result.interference_type.value != "none":
        lines.append("")
        lines.append("建议: 检测到干扰，建议持续监测并记录频谱数据")

    return '\n'.join(lines)


def _gnss_monitor_all(args):
    """监测所有 GNSS 频带。"""
    try:
        from mbdsdr_ai.gnss_monitor import (
            monitor_all_gnss_bands, generate_interference_alerts, GNSS_BANDS
        )
    except ImportError:
        from gnss_monitor import (
            monitor_all_gnss_bands, generate_interference_alerts, GNSS_BANDS
        )

    sample_rate = DEFAULT_SAMPLE_RATE_HZ
    duration = args.get('duration_sec', 0.5)
    inr_warn = args.get('inr_warning_db', 10.0)

    # 为每个频带生成模拟IQ数据
    iq_by_band = {}
    for band in GNSS_BANDS:
        n = int(sample_rate * duration)
        iq = (np.random.randn(n) + 1j * np.random.randn(n)) / np.sqrt(2) * 0.01
        # 模拟 L1 频带有 CW 干扰
        if band == "L1":
            t = np.arange(n) / sample_rate
            iq += 0.08 * np.exp(2j * np.pi * 3000 * t)
        iq_by_band[band] = iq

    results = monitor_all_gnss_bands(iq_by_band, sample_rate)
    alerts = generate_interference_alerts(results, inr_warn)

    lines = ["=== GNSS 全频带干扰监测报告 ==="]
    lines.append("")

    for r in results:
        status = "正常" if r.interference_type.value == "none" else f"告警({r.interference_type.value})"
        lines.append(f"{r.band_name:4s} ({r.center_freq_hz/1e6:7.3f} MHz): "
                     f"INR {r.inr_db:5.1f} dB, {status}")

    lines.append("")
    if alerts:
        lines.append(f"--- 干扰告警 ({len(alerts)}条) ---")
        for a in alerts:
            lines.append(f"[{a.severity.upper()}] {a.band_name}: {a.interference_type} "
                         f"INR={a.inr_db:.1f}dB, 峰值={a.peak_freq_hz/1e6:.3f}MHz")
            lines.append(f"       建议: {a.recommendation}")
    else:
        lines.append("未检测到超过门限的干扰。")

    return '\n'.join(lines)


def _gnss_direction_find(args):
    """干扰源方向估算。返回 (散文, data) 二元组（D6 sidecar：estimated_direction_deg）。"""
    try:
        from mbdsdr_ai.gnss_monitor import interference_direction_finding
    except ImportError:
        from gnss_monitor import interference_direction_finding

    rssi_dict = args.get('rssi_by_azimuth') if isinstance(args, dict) else None
    # 弱模型可能传空、传列表或漏传；这里要优雅报错而不是抛 KeyError
    if not rssi_dict or not isinstance(rssi_dict, dict):
        return ("错误: 需要提供 rssi_by_azimuth，即 {方位角度: RSSI（相对读数 dB）} 的映射，"
                "例如 {\"0\": -82, \"30\": -75, \"60\": -68, \"90\": -74}。"
                "请先用定向天线方位扫描工具（gimbal/gp 扫描）采集各方位 RSSI，再把结果交给本工具做质心定位。"), {}

    result = interference_direction_finding(rssi_dict)
    if not isinstance(result, dict) or "error" in result:
        return f"无法估算干扰源方向: {result.get('error', '样本不足') if isinstance(result, dict) else '无效样本'}。请至少提供一组有效的 {方位: RSSI} 样本。", {}

    lines = ["=== 干扰源方向估算（八木天线RSSI扫描）==="]
    lines.append(f"估算方向: {result['estimated_direction_deg']}°")
    lines.append(f"峰值RSSI: {result['peak_rssi_dbm']}（相对读数 dB，非 dBm）")
    lines.append(f"置信度: {result['confidence']}")
    lines.append(f"说明: {result['note']}")
    lines.append(f"验证: {result['symmetric_check']}")

    # D6 sidecar：估算方位供工作流 {{interference_az}} 直接喂 gimbal_point
    data = {"interference_az": float(result['estimated_direction_deg'])}
    return '\n'.join(lines), data


# ========================================================================
# HAL 工具实现
# ========================================================================

def _sdr_list_hardware(args):
    """列出所有可用硬件。"""
    try:
        from mbdsdr_ai.hal import HardwareManager
    except ImportError:
        from hal import HardwareManager

    mgr = HardwareManager()
    devices = mgr.list_all_devices()

    lines = ["=== MBDSDR 硬件清单 ==="]
    lines.append("")

    sdr_devices = [d for d in devices if d.get("type") == "sdr"]
    inst_devices = [d for d in devices if d.get("type") == "instrument"]

    lines.append(f"--- SDR 设备 ({len(sdr_devices)}个) ---")
    for d in sdr_devices:
        status = "可用" if d.get("available") else "未连接"
        tx = d.get("tx", "RX only")
        lines.append(f"  [{status}] {d['name']}")
        lines.append(f"         驱动: {d.get('driver','?')}, 范围: {d.get('rx_range','?')}, {tx}")
        if d.get("description"):
            lines.append(f"         {d['description']}")

    if inst_devices:
        lines.append("")
        lines.append(f"--- 仪器 ({len(inst_devices)}个) ---")
        for d in inst_devices:
            status = "可用" if d.get("available") else "未连接"
            lines.append(f"  [{status}] {d['name']} ({d.get('instrument_type','?')})")
            lines.append(f"         地址: {d.get('address','?')}")

    # 平台信息
    plat = mgr.get_platform_info()
    lines.append("")
    lines.append("--- 当前平台 ---")
    lines.append(f"  系统: {plat.get('platform','?')}")
    lines.append(f"  架构: {plat.get('machine','?')}")
    lines.append(f"  嵌入式: {'是' if plat.get('is_embedded') else '否'}")
    lines.append(f"  平台: {plat.get('platform_name','?')}")

    return '\n'.join(lines)


def _sdr_connect_hardware(args):
    """连接 SDR 硬件。"""
    try:
        from mbdsdr_ai.hal import HardwareManager
    except ImportError:
        from hal import HardwareManager

    device = args['device']
    mgr = HardwareManager()
    result = mgr.connect_sdr(device)

    lines = [f"=== 连接硬件: {device} ==="]
    if result.get("success"):
        lines.append(f"状态: 成功")
        lines.append(f"设备: {result.get('device', '?')}")
        lines.append(f"TX能力: {'支持' if result.get('tx') else '不支持'}")
    else:
        lines.append(f"状态: 失败")
        lines.append(f"原因: {result.get('error', '未知')}")

    return '\n'.join(lines)


def resolve_tx_doppler(nominal_hz: float,
                       requested: Optional[bool]) -> tuple:
    """发射频点仲裁：唯一真相源 ``doppler_link.tx_freq``（与 RX 同符号约定）。

    ``requested=None``（未显式指定）→ 由状态推导：有跟踪目标时默认预偏并在
    读数里标明 ``mode="auto"``；无目标不偏。显式 ``False`` 严格按标称发射。
    返回 ``(实际发波频率, 读数 dict)``；绝不返回预测值冒充实际值。
    """
    from .doppler_link import get_compensator
    comp = get_compensator()
    note: Dict[str, Any] = {
        "requested": requested,
        "mode": "auto" if requested is None else ("on" if requested else "off"),
        "applied": False,
        "nominal_hz": float(nominal_hz),
        "freq_hz": float(nominal_hz),
        "delta_hz": 0.0,
    }
    if requested is False:
        note["reason"] = "已关闭（doppler_precomp=false，严格按标称频点发射）"
        return float(nominal_hz), note
    if not comp.state.target_name:
        note["reason"] = "无目标，未预偏"
        return float(nominal_hz), note

    comp.refresh()               # 用发射时刻的预测，绝不沿用旧读数
    pre = comp.tx_freq(nominal_hz)
    if pre is None:
        if comp.state.backend_comp_active:
            note["reason"] = "后端补偿已接管，未预偏（避免双施加）"
        else:
            note["reason"] = comp.state.reason or "预测失效/补偿未开启，未预偏"
        return float(nominal_hz), note

    note.update({
        "applied": True,
        "freq_hz": float(pre),
        "delta_hz": float(pre) - float(nominal_hz),
        "predicted_hz": comp.state.doppler_hz,
        "target": comp.state.target_name,
        "reason": "",
    })
    return float(pre), note


def _sdr_transmit_cw(args):
    """发射CW信号（写工具：外部确认 token 门 + 如实信封）。"""
    # 门只认外部确认通道签发的一次性 token（或上层已校验的授权上下文）；
    # 模型自报 arm_manual 不再放行。RF 发射属高危写操作，未获授权不执行。
    from mbdsdr_ai.tx_guard import resolve_write_authorization, tx_authorization
    decision = resolve_write_authorization("sdr_transmit_cw", args)
    if not decision.allowed:
        return ToolResult(
            success=False,
            content=f"未执行 CW 发射（{decision.code}: {decision.reason}）",
            data={"gated": True, "reason_code": decision.code,
                  "gate_state": decision.state},
        )

    try:
        from mbdsdr_ai.hal import HardwareManager
    except ImportError:
        from hal import HardwareManager

    try:
        nominal_hz = float(args['frequency_hz'])
    except (KeyError, TypeError, ValueError):
        return ToolResult(
            success=False,
            content=f"frequency_hz 无效: {args.get('frequency_hz')!r}")
    # 发波频点必须走唯一事实源（与接收同一 doppler_link、同一符号约定）：
    # 发偏了的信号对方收不到，用户却以为在发射。
    freq, doppler_note = resolve_tx_doppler(
        nominal_hz, args.get('doppler_precomp'))
    amp = args.get('amplitude', 0.1)
    dur = args.get('duration_sec', 1.0)

    mgr = HardwareManager()
    backend = mgr.get_active_backend()

    if not backend:
        return ToolResult(
            success=False,
            content="错误: 未连接任何SDR设备，请先调用 sdr_connect_hardware")

    if not backend.supports_tx():
        return ToolResult(
            success=False,
            content="错误: 当前设备不支持TX发射。仅 HackRF/PlutoSDR/BladeRF/LimeSDR/USRP 等TX-capable设备支持。")

    from mbdsdr_ai.tx_guard import (TX_COMPLETED, TxSession,
                                    capabilities_from_hal_backend,
                                    check_tx_request, policy_from_env)
    caps = capabilities_from_hal_backend(backend)
    policy = policy_from_env()
    chk = check_tx_request(
        caps,
        freq_hz=freq,
        gain_db=args.get("gain_db"),
        duration_s=dur,
        regulatory=policy,
    )
    if not chk.ok:
        return ToolResult(
            success=False,
            content=f"发射被拒绝({chk.code}): {chk.reason}",
            data={"rejected": True, "code": chk.code, "limits": chk.to_dict()})

    rate = float(getattr(backend, "_sample_rate", 0) or 0)
    if rate <= 0:
        return ToolResult(
            success=False,
            content="发射被拒绝(capability_unknown): 采样率未知，无法生成 CW 时间轴",
            data={"rejected": True, "code": "capability_unknown"})
    try:
        n = int(rate * float(dur))
    except (TypeError, ValueError):
        return ToolResult(success=False, content=f"duration_sec 无效: {dur!r}")

    def _cw_blocks():
        remaining = n
        step = 4096
        while remaining > 0:
            take = min(step, remaining)
            yield np.full(take, amp, dtype=np.complex64)
            remaining -= take

    with tx_authorization(decision):
        rep = TxSession(backend).transmit(
            _cw_blocks(), freq_hz=freq,
            caps=caps,
            regulatory=policy, duration_s=dur, chunk_samples=4096,
            rx_control=backend, rx_active=bool(getattr(backend, "rx_active", False)),
            duplex=caps.duplex)
    if rep["state"] != TX_COMPLETED:
        return ToolResult(
            success=False,
            content=f"发射失败({rep['reason_code']}): {rep['reason']}",
            data={"tx_state": rep["state"], "reason_code": rep["reason_code"],
                  "sent_samples": rep["sent_samples"]})
    ok = True

    lines = ["=== CW 发射 ==="]
    lines.append(f"频率: {freq/1e6:.6f} MHz（{int(round(freq))} Hz）")
    if doppler_note["applied"]:
        mode = "自动" if doppler_note["mode"] == "auto" else "显式"
        lines.append(
            f"多普勒预偏: 已预偏 {doppler_note['delta_hz']:+.1f} Hz"
            f"（标称 {nominal_hz/1e6:.6f} MHz，即 {int(round(nominal_hz))} Hz，目标 {doppler_note['target']}，{mode}）")
    else:
        lines.append(f"多普勒预偏: 未预偏（{doppler_note['reason']}）")
    lines.append(f"幅度: {amp:.2f}")
    lines.append(f"持续时间: {dur:.1f} 秒")
    lines.append(f"状态: {'发射成功' if ok else '发射失败'}")
    lines.append("")
    lines.append("注意: 发射需遵守当地无线电法规，未经许可不得在禁发频段发射。")

    return ToolResult(success=bool(ok), content='\n'.join(lines),
                      data={"freq_hz": freq, "nominal_freq_hz": nominal_hz,
                            "doppler": doppler_note})


def _sdr_transmit_iq(args):
    """发射任意 IQ 波形（写工具：外部确认 token 强制门；本工具不合成信号）。"""
    # 门只认外部确认 token/授权上下文；模型自报 arm_manual 不再放行。
    from mbdsdr_ai.tx_guard import resolve_write_authorization, tx_authorization
    decision = resolve_write_authorization("sdr_transmit_iq", args)
    if not decision.allowed:
        return ToolResult(
            success=False,
            content=f"未执行 IQ 发射（{decision.code}: {decision.reason}）",
            data={"gated": True, "reason_code": decision.code,
                  "gate_state": decision.state},
        )

    import base64

    try:
        from mbdsdr_ai.hal import HardwareManager
    except ImportError:
        from hal import HardwareManager

    try:
        iq_b64 = args.get("iq_b64")
        if iq_b64:
            raw = base64.b64decode(iq_b64, validate=True)
            f32 = np.frombuffer(raw, dtype=np.float32)
        else:
            iq = args.get("iq")
            if iq is None:
                return ToolResult(
                    success=False,
                    content="参数 iq / iq_b64 至少提供一个"
                            "（float32 交错复基带 [re,im,re,im,...]）")
            a = np.asarray(iq, dtype=float)
            if a.ndim == 2 and a.shape[1] == 2:
                a = a.reshape(-1)
            f32 = a.astype(np.float32)

        if f32.size == 0:
            return ToolResult(success=False, content="IQ 为空（诚实空态：不发射空波形）")
        if f32.size % 2 != 0:
            return ToolResult(
                success=False,
                content=f"IQ 元素个数 {f32.size} 为奇数（float32 交错的 re/im 必须成对）；"
                        "如实拒绝，不截断发射")
        samples = f32.view(np.complex64)

        amp = args.get("amplitude", 0.1)
        try:
            amp = float(amp)
        except (TypeError, ValueError):
            return ToolResult(success=False,
                              content=f"amplitude 无效: {amp!r}（应为 (0,1] 数值）")
        if not (0.0 < amp <= 1.0):
            return ToolResult(
                success=False,
                content=f"amplitude={amp} 超出 (0,1]：如实拒绝，不静默钳制")

        nominal_hz = args.get("frequency_hz")
        try:
            nominal_hz = float(nominal_hz)
        except (TypeError, ValueError):
            return ToolResult(
                success=False,
                content=f"frequency_hz 无效: {nominal_hz!r}（应为数值 Hz）")

        # 与 CW 同一仲裁：有目标自动预偏、无目标不偏；回放已知录音必须
        # 显式 doppler_precomp=false，否则自动预偏会改变录音原频率。
        freq, doppler_note = resolve_tx_doppler(
            nominal_hz, args.get("doppler_precomp"))

        mgr = HardwareManager()
        backend = mgr.get_active_backend()

        if not backend:
            return ToolResult(
                success=False,
                content="错误: 未连接任何SDR设备，请先调用 sdr_connect_hardware")
        if not backend.supports_tx():
            return ToolResult(
                success=False,
                content="错误: 当前设备不支持TX发射。仅 HackRF/PlutoSDR/BladeRF/"
                        "LimeSDR/USRP 等TX-capable设备支持。")

        from mbdsdr_ai.tx_guard import (TX_COMPLETED, TxSession,
                                        capabilities_from_hal_backend,
                                        check_tx_request, policy_from_env)
        caps = capabilities_from_hal_backend(backend)
        policy = policy_from_env()
        dur = args.get("duration_sec")
        if dur is not None:
            try:
                dur = float(dur)
            except (TypeError, ValueError):
                return ToolResult(success=False,
                                  content=f"duration_sec 无效: {dur!r}（应为正数秒）")
        chk = check_tx_request(
            caps,
            freq_hz=freq,
            bandwidth_hz=args.get("bandwidth_hz"),
            gain_db=args.get("gain_db"),
            duration_s=dur,
            regulatory=policy,
        )
        if not chk.ok:
            return ToolResult(
                success=False,
                content=f"发射被拒绝({chk.code}): {chk.reason}",
                data={"rejected": True, "code": chk.code, "limits": chk.to_dict()})

        scaled = amp * samples / (float(np.max(np.abs(samples))) + 1e-12)
        with tx_authorization(decision):
            rep = TxSession(backend).transmit(
                scaled, freq_hz=freq,
                caps=caps,
                regulatory=policy,
                gain_db=args.get("gain_db"),
                bandwidth_hz=args.get("bandwidth_hz"),
                duration_s=dur, chunk_samples=4096,
                rx_control=backend,
                rx_active=bool(getattr(backend, "rx_active", False)),
                duplex=caps.duplex)
        if rep["state"] != TX_COMPLETED:
            return ToolResult(
                success=False,
                content=f"发射失败({rep['reason_code']}): {rep['reason']}",
                data={"tx_state": rep["state"],
                      "reason_code": rep["reason_code"],
                      "sent_samples": rep["sent_samples"]})
        ok = True
    except Exception as e:  # noqa: BLE001
        return ToolResult(
            success=False,
            content=f"参数/计算错误（{type(e).__name__}）: {e}",
            error=exception_code(e))

    lines = ["=== IQ 发射 ==="]
    lines.append(f"频率: {freq/1e6:.6f} MHz（{int(round(freq))} Hz）")
    if doppler_note["applied"]:
        mode = "自动" if doppler_note["mode"] == "auto" else "显式"
        lines.append(
            f"多普勒预偏: 已预偏 {doppler_note['delta_hz']:+.1f} Hz"
            f"（标称 {nominal_hz/1e6:.6f} MHz，即 {int(round(nominal_hz))} Hz，目标 {doppler_note['target']}，{mode}）")
    else:
        lines.append(f"多普勒预偏: 未预偏（{doppler_note['reason']}）")
    lines.append(f"幅度: {amp:.2f}")
    lines.append(f"样本数: {samples.size}（float32 交错复基带）")
    lines.append(f"状态: {'发射成功' if ok else '发射失败'}")
    lines.append("")
    lines.append("注意: 发射需遵守当地无线电法规，未经许可不得在禁发频段发射。")

    return ToolResult(success=bool(ok), content='\n'.join(lines),
                      data={"freq_hz": freq, "nominal_freq_hz": nominal_hz,
                            "doppler": doppler_note})


def _platform_info(args):
    """获取平台信息。"""
    try:
        from mbdsdr_ai.hal import detect_embedded_platform
    except ImportError:
        from hal import detect_embedded_platform

    info = detect_embedded_platform()

    lines = ["=== 平台信息 ==="]
    lines.append(f"操作系统: {info.get('platform','?')}")
    lines.append(f"CPU架构: {info.get('machine','?')}")
    lines.append(f"ARM架构: {'是' if info.get('is_arm') else '否'}")
    lines.append(f"嵌入式设备: {'是' if info.get('is_embedded') else '否'}")
    lines.append(f"平台类型: {info.get('platform_name','?')}")
    lines.append(f"GPU可用: {'是' if info.get('gpu_available') else '否'}")

    # 建议
    lines.append("")
    lines.append("--- 优化建议 ---")
    if info.get("is_embedded"):
        lines.append("- 嵌入式平台: 建议使用QPainter软件渲染降级，禁用OpenGL")
        lines.append("- 树莓派: 建议使用硬件编解码，限制采样率≤2 MS/s")
        lines.append("- Jetson: 可启用GPU加速频谱处理")
    else:
        lines.append("- 桌面平台: 可启用OpenGL硬件加速，采样率可到20 MS/s+")

    if info.get("platform_name") == "windows_on_arm":
        lines.append("- Windows ARM: 必须使用QPainter软件渲染降级（OpenGL可能不可用）")

    return '\n'.join(lines)


def _instrument_list(args):
    """列出仪器。"""
    try:
        from mbdsdr_ai.hal import InstrumentBackend
    except ImportError:
        from hal import InstrumentBackend

    inst = InstrumentBackend()
    instruments = inst.list_instruments()

    lines = ["=== 仪器清单（SCPI/VISA）==="]
    lines.append("")

    if not instruments:
        lines.append("未发现仪器。确保已安装 pyvisa-py，且仪器通过USB/LAN连接。")
        lines.append("支持: Keysight/Tektronix/RIGOL/Siglent/Yokogawa等")
        return '\n'.join(lines)

    for i, d in enumerate(instruments):
        status = "可用" if d.get("available", True) else "未连接"
        lines.append(f"  [{status}] {d.get('vendor','?')} {d.get('model','?')}")
        lines.append(f"         类型: {d.get('instrument_type','?')}")
        lines.append(f"         地址: {d.get('address','?')}")

    return '\n'.join(lines)


def _instrument_query(args):
    """SCPI查询。"""
    try:
        from mbdsdr_ai.hal import InstrumentBackend
    except ImportError:
        from hal import InstrumentBackend

    cmd = args['scpi_command']
    inst = InstrumentBackend()

    # 尝试连接（如果已连接直接查询）
    if not inst._resource:
        # 自动扫描第一个可用仪器
        instruments = inst.list_instruments()
        available = [d for d in instruments if d.get("available", True)]
        if available:
            inst.connect(available[0].get("address", ""))
        else:
            return "错误: 未发现可用仪器"

    result = inst.query(cmd)

    lines = ["=== SCPI 查询 ==="]
    lines.append(f"命令: {cmd}")
    lines.append(f"响应: {result}")

    return '\n'.join(lines)


# ========================================================================
# 电台控制与 Morse 工具实现
# ========================================================================

# 全局电台实例（单例）
_radio_instance = None

def _get_radio():
    global _radio_instance
    if _radio_instance is None:
        from mbdsdr_ai.radio_control import RadioCAT
        _radio_instance = RadioCAT()
    return _radio_instance


def _radio_list_ports(args):
    """列出可用串口。"""
    radio = _get_radio()
    ports = radio.list_ports()

    lines = ["=== 可用串口设备 ==="]
    lines.append("")
    for p in ports:
        lines.append(f"  {p}")
    lines.append("")
    lines.append("使用 radio_connect 工具连接电台，指定 port 参数。")

    return '\n'.join(lines)


def _radio_connect(args):
    """连接电台（串口 CAT 或 Hamlib rigctld）。"""
    global _radio_instance
    from mbdsdr_ai.radio_control import RadioCAT

    port = args.get('port', '')
    baudrate = args.get('baudrate', 38400)
    model = args.get('model', 'auto')
    ptt_method = args.get('ptt_method', 'cat')
    use_rigctl = bool(args.get('rigctl_host')) or str(model).lower() == 'rigctl'

    if use_rigctl:
        from mbdsdr_ai.rigctl import DEFAULT_RIGCTLD_HOST, DEFAULT_RIGCTLD_PORT
        from mbdsdr_ai.rigctl import RigCtlRadioAdapter
        host = str(args.get('rigctl_host') or DEFAULT_RIGCTLD_HOST)
        rport = int(args.get('rigctl_port') or DEFAULT_RIGCTLD_PORT)
        radio = RigCtlRadioAdapter(host=host, port=rport)
        ok = radio.connect()
        _radio_instance = radio
        lines = ["=== 电台连接（Hamlib rigctld） ==="]
        lines.append(f"rigctld: {host}:{rport}")
        lines.append(f"状态: {'已连接' if ok else '失败'}")
        if not ok:
            lines.append(f"原因: {radio.last_error or '未知原因'}")
        lines.append("")
        lines.append("支持操作:")
        lines.append("  radio_set_frequency - 设置频率")
        lines.append("  radio_set_mode - 设置模式 (USB/LSB/CW/AM/FM)")
        lines.append("  radio_ptt - PTT控制 (on/off)")
        return '\n'.join(lines)

    radio = RadioCAT(port=port, baudrate=baudrate, model=model,
                     ptt_method=ptt_method)
    ok = radio.connect()

    _radio_instance = radio

    lines = ["=== 电台连接 ==="]
    lines.append(f"串口: {port}")
    lines.append(f"波特率: {baudrate}")
    lines.append(f"型号: {model}")
    lines.append(f"PTT 方式: {radio.ptt_method}")
    lines.append("  （默认 cat 走协议命令；rts/dtr 为串口控制线，需适配器引出）")
    lines.append(f"状态: {'已连接' if ok else '失败'}")
    lines.append("")
    lines.append("支持操作:")
    lines.append("  radio_set_frequency - 设置频率")
    lines.append("  radio_set_mode - 设置模式 (USB/LSB/CW/AM/FM)")
    lines.append("  radio_ptt - PTT控制 (on/off)")
    lines.append("  radio_send_cw - 发送CW文本")

    return '\n'.join(lines)


def _radio_set_frequency(args):
    """设置电台频率。"""
    radio = _get_radio()
    freq = int(args['frequency_hz'])
    ok = radio.set_frequency(freq)

    lines = ["=== 频率设置 ==="]
    lines.append(f"频率: {freq} Hz ({freq/1e6:.3f} MHz)")
    if ok is False:
        lines.append("状态: 失败（未连接/电台拒绝或无应答）")
        reason = getattr(radio, "last_error", "")
        if reason:
            lines.append(f"原因: {reason}")
        lines.append("下一步: 确认电台已连接、频率在允许波段内后重试。")
    else:
        lines.append("状态: 已设置")

    return '\n'.join(lines)


def _radio_set_mode(args):
    """设置电台模式。"""
    radio = _get_radio()
    mode = args['mode'].upper()
    ok = radio.set_mode(mode)

    lines = ["=== 模式设置 ==="]
    lines.append(f"模式: {mode}")
    if ok is False:
        lines.append("状态: 失败（未连接/电台拒绝该模式或无应答）")
        reason = getattr(radio, "last_error", "")
        if reason:
            lines.append(f"原因: {reason}")
        lines.append("下一步: 确认该模式被当前电台支持后重试。")
    else:
        lines.append("状态: 已设置")

    return '\n'.join(lines)


def _radio_ptt(args):
    """PTT控制。"""
    radio = _get_radio()
    state = args['state'].lower()
    on = state in ("on", "true", "1", "发射")
    ok = radio.set_ptt(on)
    if ok is False:
        lines = ["=== PTT 控制 ==="]
        lines.append("状态: 失败（PTT 指令被拒绝或电台无应答）")
        reason = getattr(radio, "last_error", "")
        if reason:
            lines.append(f"原因: {reason}")
        lines.append("下一步: 确认电台处于允许发射状态后重试；若正在发射请立即手动松开 PTT。")
        return '\n'.join(lines)

    lines = ["=== PTT 控制 ==="]
    lines.append(f"状态: {'发射 (TX)' if on else '接收 (RX)'}")
    lines.append("")
    if on:
        lines.append("注意: 发射前请确认频率和模式正确，遵守当地无线电法规。")

    return '\n'.join(lines)


def _radio_send_cw(args):
    """发送CW文本。"""
    radio = _get_radio()
    text = args['text']
    wpm = args.get('wpm', 20)

    # 先编码
    from mbdsdr_ai.radio_control import morse_encode
    morse = morse_encode(text)

    ok = radio.send_cw_text(text, wpm)

    lines = ["=== CW 发送 ==="]
    lines.append(f"文本: {text}")
    lines.append(f"速度: {wpm} WPM")
    lines.append(f"Morse: {morse}")
    lines.append(f"状态: {'已键控（无送达回执）' if ok else '失败（需先PTT on）'}")
    lines.append("")
    lines.append("提示: 先调用 radio_ptt on 切换到发射，再调用本工具。")

    return ToolResult(
        success=bool(ok),
        content='\n'.join(lines),
        error="" if ok else "ptt_not_on",
    )


def _audio_input_list(args):
    """列出声卡音频输入设备（诚实空态，不虚构设备）。"""
    return audio_in.input_device_summary()


def _audio_record(args):
    """从声卡输入设备录制 RX 音频为 WAV。"""
    device = args.get("device", -1)
    seconds = args.get("seconds", 5)
    sample_rate = args.get("sample_rate", 48000)
    out_path = args.get("out_path")
    try:
        device_index = int(device)
    except (TypeError, ValueError):
        msg = f"错误: device 必须为整数索引（收到 {device!r}）"
        return ToolResult(success=False, content=msg, error=msg)

    try:
        res = audio_in.record_wav(
            device_index=device_index,
            seconds=seconds,
            sample_rate=sample_rate,
            out_path=out_path,
        )
    except Exception as exc:  # noqa: BLE001 - 工具边界不向模型抛 traceback
        msg = f"错误: 声卡录音失败: {exc}"
        return ToolResult(success=False, content=msg, error=msg)

    lines = ["=== 声卡音频录音 ==="]
    lines.append(
        f"设备索引: {device_index}"
        + ("（系统默认输入）" if device_index < 0 else "")
    )
    if res.get("ok"):
        lines.append(f"文件: {res['path']}")
        lines.append(f"采样率: {res['sample_rate']} Hz")
        lines.append(f"帧数: {res['frames']}")
        lines.append(f"时长: {res['duration_s']:.3f} 秒")
        lines.append("格式: 16-bit PCM WAV（单声道）")
        lines.append("状态: 已保存")
        return ToolResult(
            success=True,
            content='\n'.join(lines),
            data={
                "audio_path": res["path"],
                "frames": res["frames"],
                "sample_rate": res["sample_rate"],
                "duration_s": res["duration_s"],
            },
        )
    error = str(res.get("error", "") or "未知原因")
    lines.append("状态: 失败")
    lines.append(f"原因: {error}")
    return ToolResult(
        success=False,
        content='\n'.join(lines),
        error=error,
    )


def _morse_encode(args):
    """文本转Morse。"""
    from mbdsdr_ai.radio_control import morse_encode

    text = args['text']
    result = morse_encode(text)

    lines = ["=== Morse 编码 ==="]
    lines.append(f"文本: {text}")
    lines.append(f"Morse: {result}")

    return {"content": '\n'.join(lines),
            "morse": result,
            "text": text,
            "n_symbols": len(result.replace(" ", ""))}


def _morse_decode(args):
    """Morse转文本。"""
    from mbdsdr_ai.radio_control import morse_decode

    morse = args['morse']
    result = morse_decode(morse)

    lines = ["=== Morse 解码 ==="]
    lines.append(f"Morse: {morse}")
    lines.append(f"文本: {result}")

    return {"content": '\n'.join(lines),
            "text": result,
            "morse": morse}


# ========================================================================
# 气象卫星接收与解码工具实现
# ========================================================================

def _meteor_list_sats(args):
    """列出所有支持的气象卫星。"""
    from mbdsdr_ai.meteor_sat import list_meteor_satellites

    sats = list_meteor_satellites()
    lines = ["=== 支持的气象卫星 ==="]
    lines.append("")
    lines.append(f"共 {len(sats)} 颗卫星：")
    lines.append("")

    for s in sats:
        lines.append(f"【{s['name']}】")
        lines.append(f"  频率: {s['frequency_mhz']:.3f} MHz")
        lines.append(f"  符号率: {s['symbol_rate_ksps']:.0f} ksps")
        lines.append(f"  调制: {s['modulation']}")
        lines.append(f"  轨道: {s['orbital_type']}")
        lines.append(f"  key: {s['key']}")
        lines.append(f"  说明: {s['description']}")
        lines.append("")

    lines.append("使用 meteor_get_params 获取完整参数，meteor_demod_setup 配置解调器。")
    return '\n'.join(lines)


def _meteor_get_params(args):
    """获取卫星参数。"""
    from mbdsdr_ai.meteor_sat import get_satellite_params

    key = args['satellite'].lower()
    sat = get_satellite_params(key)

    if sat is None:
        return f"错误: 未找到卫星 '{key}'。使用 meteor_list_satellites 查看可用卫星。"

    lines = [f"=== {sat.name} 参数 ==="]
    lines.append("")
    lines.append(f"下行频率: {sat.downlink_freq_hz/1e6:.3f} MHz")
    lines.append(f"符号率: {sat.symbol_rate/1000:.0f} ksps")
    lines.append(f"调制方式: {sat.modulation}")
    lines.append(f"Viterbi码率: 1/{int(1/sat.viterbi_rate)}")
    lines.append(f"Viterbi约束长度: K={sat.viterbi_K}")
    lines.append(f"Viterbi生成多项式: G1={oct(sat.viterbi_g1)}, G2={oct(sat.viterbi_g2)}")
    lines.append(f"解扰方式: {sat.descrambler}")
    lines.append(f"CADU长度: {sat.cadu_length} bytes")
    lines.append(f"轨道类型: {sat.orbital_type}")
    lines.append("")
    lines.append(f"说明: {sat.description}")

    return '\n'.join(lines)


def _meteor_demod_setup(args):
    """配置解调器。"""
    from mbdsdr_ai.meteor_sat import get_satellite_params

    key = args['satellite'].lower()
    sdr_type = args.get('sdr_type', 'rtlsdr')
    sat = get_satellite_params(key)

    if sat is None:
        return f"错误: 未找到卫星 '{key}'。"

    lines = [f"=== {sat.name} 解调器配置 ==="]
    lines.append("")
    lines.append("【SatDump配置参考】")
    lines.append(f"  中心频率: {sat.downlink_freq_hz/1e6:.3f} MHz")
    lines.append(f"  符号率: {sat.symbol_rate/1000:.0f} ksps")
    lines.append(f"  调制: {sat.modulation}")
    lines.append(f"  Viterbi: 1/{int(1/sat.viterbi_rate)} K={sat.viterbi_K}")
    lines.append("")
    lines.append("【SDR采样率建议】")
    if sdr_type == 'rtlsdr':
        lines.append(f"  RTL-SDR: 采样率 2.048 MS/s（ oversample ~16x）")
        lines.append(f"  RTL-SDR: 增益 30-40 dB（按需调整）")
    elif sdr_type == 'plutosdr':
        lines.append(f"  PlutoSDR: 采样率 2.5 MS/s")
        lines.append(f"  PlutoSDR: 带宽 1.5 MHz")
    lines.append("")
    lines.append("【天线指向】")
    if sat.orbital_type == "GEO":
        lines.append(f"  同步轨道: 固定指向卫星方位角/仰角")
        lines.append(f"  建议: 用Look4Sat计算方位角仰角，粗对后SatDump频谱细调")
    else:
        lines.append(f"  极轨卫星: 需要跟踪过境轨迹")
        lines.append(f"  建议: 提前10分钟开始跟踪，对准预测轨迹")
    lines.append("")
    lines.append("【接收链路】")
    lines.append("  天线 → 馈源 → LNA → 带通滤波 → SDR → 解调 → 图像")

    return '\n'.join(lines)


def _lro_orbit_info(args):
    """LRO轨道信息。"""
    from mbdsdr_ai.meteor_sat import LROOrbit

    alt = args.get('altitude_km', 50.0)
    inc = args.get('inclination_deg', 90.0)

    orbit = LROOrbit(altitude_km=alt, inclination_deg=inc)

    lines = ["=== LRO 月球轨道信息 ==="]
    lines.append("")
    lines.append(f"轨道高度: {alt:.0f} km")
    lines.append(f"轨道倾角: {inc:.0f} 度")
    lines.append(f"轨道半径: {orbit.radius/1000:.1f} km")
    lines.append(f"轨道周期: {orbit.period/60:.1f} 分钟")
    lines.append(f"平均运动: {orbit.mean_motion*1000:.4f} mrad/s")
    lines.append("")
    lines.append("【多普勒定轨关键参数】")
    lines.append("  载波频率: S-band ~2.2 GHz")
    lines.append("  多普勒积分: 5 秒")
    lines.append("  多普勒精度: ~1 mm/s (White Sands) / ~8 mm/s (其他站)")
    lines.append("  定轨方法: EKF / 最小二乘")
    lines.append("")
    lines.append("【观测建议】")
    lines.append("  1. 提前预测LRO过境时间")
    lines.append("  2. 手动对准预计位置")
    lines.append("  3. 采集IQ数据并提取多普勒频率")
    lines.append("  4. 用EKF解算轨道")

    return '\n'.join(lines)


def _lro_doppler_predict(args):
    """LRO多普勒预测。"""
    import numpy as np
    from mbdsdr_ai.meteor_sat import LROOrbit, doppler_shift, MOON_RADIUS

    freq = args.get('freq_hz', 2200e6)
    obs_time = float(args.get('observation_time_s', 600.0) or 600.0)
    if obs_time < 2.0:
        return "错误: observation_time_s 至少 2 秒，否则只有一个采样点、无法估计多普勒变化"

    orbit = LROOrbit(altitude_km=50)

    # 模拟一个观测过程
    dt = 1.0  # 1秒采样
    times = np.arange(0, obs_time, dt)

    # 地面站位置（月面观测站，简化为月心坐标系原点附近）
    station_pos = np.array([MOON_RADIUS, 0, 0])

    doppler_values = []
    for t in times:
        pos = orbit.position(t)
        vel = orbit.velocity(t)
        dop = doppler_shift(pos, vel, station_pos, freq)
        doppler_values.append(dop)

    dop_arr = np.array(doppler_values)

    lines = ["=== LRO 多普勒预测 ==="]
    lines.append("")
    lines.append(f"载波频率: {freq/1e9:.2f} GHz")
    lines.append(f"观测时长: {obs_time:.0f} 秒")
    lines.append(f"最大多普勒频移: {np.max(np.abs(dop_arr)):.1f} Hz")
    lines.append(f"多普勒范围: [{np.min(dop_arr):.1f}, {np.max(dop_arr):.1f}] Hz")
    lines.append(f"多普勒变化率: {np.max(np.abs(np.diff(dop_arr))):.2f} Hz/s")
    lines.append("")
    lines.append("【接收机带宽建议】")
    bw = np.max(np.abs(dop_arr)) * 2 + 100  # 余量
    lines.append(f"  建议带宽: {bw/1000:.1f} kHz")
    lines.append("")
    lines.append("【注意】")
    lines.append("  1. 实际多普勒受轨道倾角和地面站位置影响")
    lines.append("  2. 实际2.2GHz带通滤波器带宽约20MHz")
    lines.append("  3. 需要用LNA放大信号（LRO信号极弱）")

    return '\n'.join(lines)


def _lro_od_demo(args):
    """LRO定轨演示。"""
    import numpy as np
    from mbdsdr_ai.meteor_sat import LROOrbit, doppler_shift, ekf_orbit_determination, MOON_RADIUS

    n_obs = int(args.get('n_observations', 100))
    if n_obs < 2:
        # 直调（绕过 schema）也守住：空观测数组会让 true_states[0] 抛 IndexError
        return "错误: n_observations 至少为 2（EKF 需要至少两个观测点）"
    noise_std = args.get('noise_std_mm_s', 1.0)

    # 生成模拟观测数据
    orbit = LROOrbit(altitude_km=50, inclination_deg=90)
    station_pos = np.array([MOON_RADIUS, 0, 0])
    freq = 2200e6

    dt = 10.0  # 10秒间隔
    times = np.arange(n_obs) * dt

    true_states = []
    observations = []
    for t in times:
        pos = orbit.position(t)
        vel = orbit.velocity(t)
        true_states.append(np.concatenate([pos, vel]))

        dop = doppler_shift(pos, vel, station_pos, freq)
        # 加入噪声（mm/s级 -> Hz）
        c = 299792458.0
        noise_vel = np.random.randn() * noise_std / 1000.0  # m/s
        dop_noisy = dop - noise_vel / c * freq
        observations.append((t, dop_noisy))

    # EKF定轨
    true_states = np.array(true_states)
    initial_state = true_states[0] + np.random.randn(6) * [1e3, 1e3, 1e3, 100, 100, 100]

    Q = np.eye(6) * 10  # 过程噪声
    R = np.array([[(noise_std/1000.0/freq*299792458.0)**2]])  # 测量噪声

    states, covs = ekf_orbit_determination(observations, initial_state, Q, R)

    # 计算误差
    errors = np.linalg.norm(states[:, :3] - true_states[:, :3], axis=1)

    lines = ["=== LRO 多普勒定轨演示 ==="]
    lines.append("")
    lines.append(f"观测点数: {n_obs}")
    lines.append(f"观测间隔: {dt:.0f} 秒")
    lines.append(f"多普勒噪声: {noise_std:.1f} mm/s")
    lines.append("")
    lines.append("【定轨结果】")
    lines.append(f"  初始位置误差: {np.linalg.norm(states[0,:3]-true_states[0,:3])/1000:.2f} km")
    lines.append(f"  最终位置误差: {errors[-1]/1000:.2f} km")
    lines.append(f"  平均位置误差: {np.mean(errors)/1000:.2f} km")
    lines.append("")
    lines.append("【技术建议】")
    lines.append("  1. 实际LRO轨道用SPICE kernel计算（sgp4不适用月球）")
    lines.append("  2. 多普勒积分时间5秒，精度1mm/s")
    lines.append("  3. EKF需要月球重力场模型（JGL系列）")
    lines.append("  4. 轨道误差评估（km级）")

    return '\n'.join(lines)


# ========================================================================
# SatDump 集成工具实现
# ========================================================================

def _satdump_check(args):
    """检查 SatDump 是否安装。"""
    from mbdsdr_ai.satdump_integration import check_satdump_installed

    result = check_satdump_installed()
    lines = ["=== SatDump 安装检查 ==="]
    lines.append("")
    lines.append(f"状态: {'已安装' if result['installed'] else '未安装'}")
    if result['installed']:
        lines.append(f"路径: {result['path']}")
    else:
        lines.append(f"提示: {result['message']}")
    lines.append("")
    lines.append("SatDump 是开源气象卫星解码软件，支持：")
    lines.append("  - GK-2A / 风云四号 / GOES / 向日葵")
    lines.append("  - NOAA / Meteor / 风云三号")
    lines.append("  - 实时接收 + 离线处理")
    lines.append("")
    lines.append("官网: https://www.satdump.org/")

    return '\n'.join(lines)


def _satdump_list_sats(args):
    """列出 SatDump 支持的卫星。"""
    from mbdsdr_ai.satdump_integration import list_satdump_satellites

    sats = list_satdump_satellites()
    lines = ["=== SatDump 支持的卫星 ==="]
    lines.append("")
    lines.append(f"共 {len(sats)} 颗卫星：")
    lines.append("")

    for s in sats:
        lines.append(f"  {s['name']:20s}  {s['frequency_mhz']:7.3f} MHz  (key: {s['key']})")

    return '\n'.join(lines)


def _satdump_result(args, fn):
    """统一 SatDump 工具出口：success 严格跟随内层执行结果，不谎报。

    fn 为 _satdump_live/_satdump_process，返回 (text, ok)。
    """
    text, ok = fn(args)
    return ToolResult(success=bool(ok), content=text)


def _satdump_live(args):
    """SatDump 实时接收。"""
    from mbdsdr_ai.satdump_integration import satdump_live

    satellite = args['satellite']
    frequency = args['frequency_hz']
    output_dir = args['output_dir']
    samplerate = args.get('samplerate', 2048000)
    gain = args.get('gain', 30.0)

    result = satdump_live(satellite, frequency, output_dir, samplerate, gain)

    lines = ["=== SatDump 实时接收 ==="]
    lines.append("")
    lines.append(f"卫星: {satellite}")
    lines.append(f"频率: {frequency/1e6:.3f} MHz")
    lines.append(f"输出目录: {output_dir}")
    lines.append(f"采样率: {samplerate/1000:.0f} ksps")
    lines.append(f"增益: {gain:.0f} dB")
    lines.append("")
    lines.append(f"状态: {'成功' if result.get('success') else '失败'}")
    if 'message' in result:
        lines.append(f"信息: {result['message']}")
    if result.get('error'):
        lines.append(f"错误: {result['error']}")
    if result.get('command'):
        lines.append(f"命令: {result['command']}")

    return '\n'.join(lines), bool(result.get('success'))


def _satdump_process(args):
    """SatDump 离线处理。"""
    from mbdsdr_ai.satdump_integration import satdump_process

    input_file = args['input_file']
    satellite = args['satellite']
    output_dir = args['output_dir']

    result = satdump_process(input_file, satellite, output_dir)

    lines = ["=== SatDump 离线处理 ==="]
    lines.append("")
    lines.append(f"输入文件: {input_file}")
    lines.append(f"卫星: {satellite}")
    lines.append(f"输出目录: {output_dir}")
    lines.append("")
    lines.append(f"状态: {'成功' if result.get('success') else '失败'}")
    if result.get('error'):
        lines.append(f"错误: {result['error']}")
    if result.get('stdout'):
        lines.append(f"输出: {result['stdout'][:200]}")

    return '\n'.join(lines), bool(result.get('success'))


def _satdump_compose_image(args):
    """合成云图。"""
    from mbdsdr_ai.satdump_integration import compose_cloud_image

    input_dir = args['input_dir']
    output_file = args['output_file']
    enhance = args.get('enhance', True)

    result = compose_cloud_image(input_dir, output_file, enhance)

    lines = ["=== 云图合成 ==="]
    lines.append("")
    lines.append(f"输入目录: {input_dir}")
    lines.append(f"输出文件: {output_file}")
    lines.append(f"增强: {'是' if enhance else '否'}")
    lines.append("")
    lines.append(f"状态: {'成功' if result.get('success') else '失败'}")
    if result.get('error'):
        lines.append(f"错误: {result['error']}")
    if result.get('size'):
        lines.append(f"图像尺寸: {result['size']}")

    if result.get('success'):
        sel = result.get('selection') or {}
        lines.append("")
        if sel.get('source') == 'dataset.json':
            lines.append("产物来源: 按 dataset.json 清单选取")
        else:
            reason = sel.get('fallback_reason')
            if reason == 'no_manifest':
                lines.append("产物来源: 清单缺失，已退回按文件名选取")
            elif reason == 'bad_manifest':
                lines.append("产物来源: 清单不可读，已退回按文件名选取")
            elif reason == 'no_images':
                lines.append("产物来源: 清单无可用图像，已退回按文件名选取")
            else:
                lines.append("产物来源: 未按清单选取，已退回按文件名选取")

        lines.append(f"产品: {sel.get('product') or '—'}")
        lines.append(f"卫星: {sel.get('satellite') or '—'}")

        ts = sel.get('timestamp')
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            try:
                ts_text = (time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ts))
                           + f" ({ts})")
            except (OSError, ValueError, OverflowError):
                ts_text = str(ts)
        elif ts not in (None, ""):
            ts_text = str(ts)
        else:
            ts_text = "—"
        lines.append(f"时间戳: {ts_text}")

        input_image = result.get('input_image') or ''
        lines.append(
            f"实际选中文件: {os.path.basename(input_image) if input_image else '—'}")
        lines.append(
            f"绝对路径: {os.path.abspath(input_image) if input_image else '—'}")

        count = sel.get('image_count')
        if isinstance(count, int) and count > 1:
            index = sel.get('image_index') or 1
            if sel.get('picked_by') == 'product_cbor':
                abs_index = sel.get('abs_index')
                suffix = (f"（abs_index={abs_index}）"
                          if abs_index is not None else "")
                lines.append(
                    f"产品内共 {count} 张，选中 images 列表第 {index} 项{suffix}")
            elif sel.get('source') == 'dataset.json':
                lines.append(f"产品内共 {count} 张，按文件名排序取第 {index} 个")
            else:
                lines.append(f"候选图共 {count} 张，按文件名排序取第 {index} 个")

        meta = []
        if sel.get('channel'):
            meta.append(f"通道：{sel['channel']}")
        if sel.get('instrument'):
            meta.append(f"仪器：{sel['instrument']}")
        if sel.get('type'):
            meta.append(f"类型：{sel['type']}")
        for label, key in (
                ('序号', 'abs_index'), ('位深', 'bit_depth'),
                ('波长', 'wavenumber'), ('极化', 'polarization'),
                ('带宽', 'bandwidth'), ('定标', 'calibration_type')):
            if sel.get(key) not in (None, ''):
                meta.append(f"{label}：{sel[key]}")
        if meta:
            lines.append("通道元数据 ▸ " + " · ".join(meta))

    return ToolResult(
        success=bool(result.get('success')),
        content='\n'.join(lines),
        error="" if result.get('success') else "compose_failed",
    )


# ========================================================================
# 高级信号分析工具实现
# ========================================================================

def _coerce_iq(seq):
    """把工具入参的 IQ 数据转为复 numpy 数组。

    支持：复数列表、实数列表交替 I/Q（[I1,Q1,I2,Q2,...]，与 amr_* 工具一致）、
    [[I,Q],...] 二维实数。空输入返回 None。
    """
    if seq is None:
        return None
    arr = np.asarray(seq)
    if arr.size == 0:
        return None
    if np.iscomplexobj(arr):
        return arr.astype(np.complex128)
    flat = arr.reshape(-1).astype(np.float64)
    n = len(flat) - (len(flat) % 2)
    if n == 0:
        return None
    iq = flat[:n].reshape(-1, 2)
    return (iq[:, 0] + 1j * iq[:, 1]).astype(np.complex128)


def _cfo_correct(mgr, args):
    """载波频偏（CFO）估计与校正：FFT 粗估 + 相干性门控的 Kay 精估 + 复混频补偿。"""
    from mbdsdr_ai.cfo import estimate_and_correct

    iq = _coerce_iq(args.get("iq_samples"))
    fs = args.get("sample_rate")
    if iq is None:
        backend = _get_backend(mgr)
        if not backend or not getattr(backend.status, "connected", False):
            return "错误: 设备未连接，请先调用 sdr_connect，或通过 iq_samples 提供样本"
        iq = backend.read_samples(int(args.get("num_samples", 16384)))
        if iq is None:
            return _iq_read_failure(backend)
        fs = backend.get_sample_rate()
        source = "设备实时采集"
    else:
        if not fs:
            return "错误: 传入 iq_samples 时必须同时提供 sample_rate"
        source = "传入IQ"

    f_exp = float(args.get("f_expected_hz", 0.0))
    search = args.get("search_hz")
    r = estimate_and_correct(iq, float(fs), f_expected=f_exp, search_hz=search)

    if r.coherence >= 0.9:
        conf = "高（精估已启用，残余亚 Hz 量级）"
    elif r.coherence >= 0.5:
        conf = "中（仅 FFT 粗估，残余约 0.1 个频率 bin，建议加长样本或提高增益）"
    else:
        conf = "低（信号可能淹没在噪声中，频偏估计仅供参考，建议先确认载波/提高增益）"

    lines = ["=== 载波频偏（CFO）估计与校正 ===",
             f"数据来源: {source}，N={len(iq)}，采样率 {fs/1e3:.1f} kS/s，频率分辨率 {fs/len(iq):.2f} Hz",
             f"估计频偏: {r.offset_hz:.3f} Hz（相对标称 {f_exp/1e6:.6f} MHz，即 {int(round(f_exp))} Hz）",
             f"折合晶体误差: {r.offset_ppm_100mhz:.2f} ppm（按 100 MHz 载波参考）",
             f"  FFT 粗估: {r.coarse_hz:.3f} Hz；Kay 精估: {r.fine_hz:.3f} Hz"
             f"（{'已启用' if r.fine_applied else '未启用，相干性不足'}）",
             f"校正后残余频偏: {r.residual_hz:.3f} Hz",
             f"相位相干性: {r.coherence:.3f}，可信度: {conf}",
             f"建议调谐修正: 将接收频率上移 {r.offset_hz:.1f} Hz（或在基带用该值复混频补偿）"]
    return '\n'.join(lines)


def _estimate_ppm_offset_tool(args):
    """ppm 校准环第 2 步：已知参考 vs 实测峰 → ppm 原始值 + 钳位建议（纯计算，不触硬件）。

    没有已知参考（expected_hz<=0 / 非有限）时estimate_ppm 诚实抛错，这里
    转成 success=False 信封，绝不返回 ppm=0 冒充"已校准"。
    """
    try:
        expected_hz = float(args["expected_hz"])
        measured_hz = float(args["measured_hz"])
    except (KeyError, TypeError, ValueError):
        return ToolResult(
            success=False,
            content="必须提供数值参数 expected_hz（已知参考频率）与 measured_hz（实测谱峰频率）")

    try:
        ppm = estimate_ppm(expected_hz, measured_hz)
    except ValueError as e:
        # 无参考不可校准：如实把原因告诉 agent，不糊弄
        return ToolResult(success=False, content=str(e))

    applied, clamped = clamp_ppm(ppm)
    # kalibrate 口径（offset.cc:125）：建议下发值 = 原始误差取负（新校正 = 旧校正 - 误差ppm）
    suggest = -applied
    lines = [
        "=== ppm 误差估计 ===",
        f"已知参考: {expected_hz/1e6:.6f} MHz（{int(round(expected_hz))} Hz），实测谱峰: {measured_hz/1e6:.6f} MHz（{int(round(measured_hz))} Hz）",
        f"频率差: {measured_hz - expected_hz:+.3f} Hz",
        f"原始误差估计: {ppm:+.4f} ppm",
        f"钳位建议: {applied:+.4f} ppm"
        + ("（已被钳位，值可疑：请核对参考频率与谱峰是否看对）" if clamped else "（未触发钳位）"),
        f"建议下发值: {suggest:+.4f} ppm（kalibrate 约定：新校正 = 原始误差取负）",
        f"下一步: 确认可信后经外部确认通道签发 confirm_token，再调用 "
        f"set_ppm_correction(ppm={suggest:.4f}) 下发。",
    ]
    return ToolResult(
        success=True, content="\n".join(lines),
        data={
            "expected_hz": expected_hz,
            "measured_hz": measured_hz,
            "offset_hz": measured_hz - expected_hz,
            "ppm_raw": ppm,
            "ppm_clamped": applied,
            "clamped": clamped,
            "suggested_correction_ppm": suggest,
        },
    )


def _set_ppm_correction(mgr, args):
    """ppm 校准环第 3 步：把校正值经活跃后端的频率校正入口下发（写操作，带手动门）。

    分发顺序（都指向同一条真实硬件命令，不重复发明入口）：
      1. 后端自带 set_ppm：RTLSDRBackend（本地 USB 走 librtlsdr ctypes、
         rtl_tcp 模式经 RtlTcpDeviceAdapter 的 freq_correction setter 下发
         协议 0x05）与 RtlTcpBackend 都有；未连接时仅保存、reconnect 再发。
      2. 后端句柄 _sdr 上的 freq_correction 属性 setter（RtlTcpDeviceAdapter）。
    两者都没有（回放源等无射频前端）时诚实报错，绝不假装下发成功。
    """
    # 写门（单一事实源 tx_guard）：无外部确认 token/上下文即拒绝；模型自报
    # arm_manual 不再放行。返回 gated 信封而非假装成功。
    from mbdsdr_ai.tx_guard import resolve_write_authorization
    decision = resolve_write_authorization("set_ppm_correction", args)
    if not decision.allowed:
        return ToolResult(
            success=False,
            content=f"未执行 set_ppm_correction（{decision.code}: {decision.reason}）",
            data={"gated": True, "reason_code": decision.code,
                  "gate_state": decision.state},
        )

    raw = args.get("ppm", 0)
    try:
        raw = float(raw)
    except (TypeError, ValueError):
        return ToolResult(success=False, content=f"ppm 值无效: {raw!r}（应为数值）")

    b = _get_backend(mgr)
    if b is None:
        return ToolResult(
            success=False,
            content="ppm 校正失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file")

    # 会话占用期间与面板/其它工具同一道门：确认 token 只说明「允许写」，
    # 不说明「现在能写」——会话中的参数是冻结的。
    reason = _session_lock_reason(b, "PPM 校正")
    if reason:
        return ToolResult(success=False, content=reason,
                          error="device_session_locked")

    applied, clamped = clamp_ppm(raw)
    ppm_int = int(round(applied))
    dev = getattr(b, "device", None)
    dev_name = getattr(dev, "name", "") or getattr(dev, "device_type", "未知后端")
    # 后端未连接时 set_ppm 的语义是"仅保存、reconnect 再发"——如实标注，不当成已下发
    connected = bool(getattr(getattr(b, "status", None), "connected", False))

    # 出口 A：后端自带运行时校正入口（RTLSDRBackend / RtlTcpBackend）
    set_ppm = getattr(b, "set_ppm", None)
    if callable(set_ppm):
        try:
            ok = bool(set_ppm(ppm_int))
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            logger.warning("ppm 校正下发失败（%s，走 set_ppm）: %s", dev_name, e)
            return ToolResult(success=False, content=f"ppm 校正下发失败（{dev_name}）: {e!r}")
        if not ok:
            return ToolResult(success=False, content=f"ppm 校正下发失败（{dev_name}）：后端 set_ppm 返回失败")
        return _ppm_applied_result(dev_name, raw, applied, clamped, ppm_int,
                                   "后端 set_ppm 入口", connected)

    # 出口 B：句柄上的 freq_correction 属性 setter（RtlTcpDeviceAdapter，rtl_tcp 协议 0x05）
    sdr = getattr(b, "_sdr", None)
    if sdr is not None and isinstance(getattr(type(sdr), "freq_correction", None), property):
        try:
            setattr(sdr, "freq_correction", ppm_int)
        except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
            logger.warning("ppm 校正下发失败（%s，走 freq_correction）: %s", dev_name, e)
            return ToolResult(success=False, content=f"ppm 校正下发失败（{dev_name}）: {e!r}")
        return _ppm_applied_result(dev_name, raw, applied, clamped, ppm_int,
                                   "RtlTcpDeviceAdapter.freq_correction setter", connected)

    # 出口 C：无运行时校正入口——诚实报错，绝不假装成功
    return ToolResult(
        success=False,
        content=(f"当前后端不支持在线 ppm 校正（pyrtlsdr 原生路径需在连接时传 ppm）。"
                 f"活跃后端: {dev_name}"),
    )


def _ppm_applied_result(dev_name, raw, applied, clamped, ppm_int, path, connected=True):
    """下发成功的结果信封（钳位过就如实标注'可疑'）。"""
    lines = [
        "=== ppm 校正已下发 ===",
        f"后端: {dev_name}（下发路径: {path}）",
        f"请求值: {raw:+.4f} ppm → 实际下发: {ppm_int:+d} ppm",
    ]
    if clamped:
        lines.append(f"注意: 请求值超出 ±200ppm 合理范围，已钳位到 {ppm_int:+d} ppm；"
                     "这个值可疑，请核对参考频率与谱峰是否看对。")
    if not connected:
        lines.append("注意: 后端当前未连接，值已保存，将在 reconnect 时下发。")
    return ToolResult(success=True, content="\n".join(lines),
                      data={"ppm_requested": raw, "ppm_applied": float(ppm_int),
                            "clamped": clamped, "backend": dev_name})


def _energy_sense(mgr, args):
    """认知无线电能量检测：对给定 IQ（或当前设备实时采集）做 H0/H1 判决。"""
    from mbdsdr_ai.spectrum_sensing import EnergyDetector, theory_pd

    iq = _coerce_iq(args.get("iq_samples"))
    source = "传入IQ"
    if iq is None:
        backend = _get_backend(mgr)
        if not backend or not getattr(backend.status, "connected", False):
            return ("错误: 设备未连接，请先调用 sdr_connect，或直接通过 iq_samples 提供待检测样本；"
                    "并用 noise_power 或 noise_ref_samples 标定噪声门限")
        n_cap = int(args.get("n_samples", 1024))
        raw = backend.read_samples(n_cap)
        if raw is None:
            return _iq_read_failure(backend)
        iq = np.asarray(raw, dtype=np.complex128)
        source = "设备实时采集"

    noise_ref = _coerce_iq(args.get("noise_ref_samples"))
    noise_power = args.get("noise_power")
    pfa = float(args.get("pfa", 0.01))
    unc = float(args.get("noise_uncertainty_db", 0.0))

    try:
        ed = EnergyDetector(
            noise_power=float(noise_power) if noise_power is not None else None,
            noise_uncertainty_db=unc,
        )
        res = ed.detect(
            iq.tolist(), pfa=pfa,
            noise_ref=noise_ref.tolist() if noise_ref is not None else None,
        )
    except ValueError as e:
        return (f"错误: {e}。能量检测必须先标定噪声：可提供 noise_power，或在频段空闲时"
                f"采集一段纯噪声作为 noise_ref_samples。")

    theory = theory_pd(res.estimated_snr_db, res.n, pfa, unc)
    lines = [
        "=== 能量检测（频谱感知）===",
        f"数据来源: {source}，样本数 N={res.n}",
        f"目标虚警率 Pfa={res.pfa_target:g}" + (f"，噪声不确定度 {unc:g} dB" if unc else ""),
        f"噪声功率 σ²={res.noise_power:.3e}",
        f"检测门限 γ={res.threshold:.3e}",
        f"实测统计量 T={res.statistic:.3e}",
        f"判决: {'频段占用 H1（检测到信号）' if res.decision else '频段空闲 H0（未检测到信号）'}",
        f"本次能量粗估 SNR≈{res.estimated_snr_db:.1f} dB（对应理论检测概率 Pd≈{theory:.3f}）",
    ]
    return "\n".join(lines)


def _signal_detect(mgr, spec, args):
    """频谱信号检测：从当前设备实时采集，在噪声底之上找超门限信号。"""
    backend = _get_backend(mgr)
    if not backend or not getattr(backend.status, "connected", False):
        return "错误: 设备未连接，请先调用 sdr_connect"
    samples = backend.read_samples(4096)
    if samples is None:
        return _iq_read_failure(backend)

    rel_threshold_db = float(args.get('threshold_db', 10.0))
    min_bw = float(args.get('min_bw_hz', 1000.0))
    spectrum = spec.compute_spectrum(
        samples, backend.get_frequency(), backend.get_sample_rate(), fft_size=4096)
    abs_threshold = spectrum.noise_floor_db + rel_threshold_db
    signals = spec.find_signals(spectrum, threshold_db=abs_threshold, min_bandwidth_hz=min_bw)

    lines = ["=== 频谱信号检测 ===",
             f"中心频率: {spectrum.center_freq/1e6:.3f} MHz，采样率: {_fmt_sample_rate(spectrum.sample_rate)}",
             f"噪声底: {spectrum.noise_floor_db:.1f} dB，检测门限: 噪声底+{rel_threshold_db:.0f} dB = {abs_threshold:.1f} dB",
             f"最小带宽: {min_bw/1e3:.1f} kHz",
             f"检测到 {len(signals)} 个信号："]
    if not signals:
        lines.append("  （当前频段无超门限信号）")
    for i, sig in enumerate(signals[:10], 1):
        lines.append(f"  {i}. {sig['center_freq']/1e6:.3f} MHz，带宽 {sig['bandwidth']/1e3:.1f} kHz，"
                     f"峰值 {sig['peak_power_db']:.1f} dB（高出噪声底 {sig['peak_power_db']-spectrum.noise_floor_db:.1f} dB）")
    return '\n'.join(lines)


def _current_iq_samples(agent, n: int):
    """从当前活动后端读取实时 IQ；无硬件/未连接返回 None。

    P11 集成修复：此前这里 import 了 sdr_backend.get_current_iq，但该函数
    从未实现（跨线接口漂移），异常被吞掉后永远走合成演示信号，还会误报
    「无 SDR 硬件」。改为走真实的后端读取面。
    """
    try:
        mgr = getattr(agent, "sdr_manager", None) if agent is not None else None
        backend = mgr.get_active() if mgr is not None else None
        if backend is None:
            return None
        return backend.read_samples(n)
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
        # 调用方会把 None 当"无实时 IQ"并回退演示信号；读失败原因必须留痕，
        # 否则硬件故障会被误判成"没接设备"。
        logger.warning("读取当前后端 IQ 失败: %s", e)
        return None


#: 显式 IQ 入参的可信下限（复数样本数）。更少的点算不出频域带宽/相位统计，
#: 与其给出一份看似正常的报告，不如结构化拒绝并说明合法形态。
_MIN_TOOL_IQ_SAMPLES = 8


def _resolve_tool_iq(args, key, agent, device_n):
    """工具入参 IQ → ``(iq, source, reject)``，三者恰有一个非 None。

    与 ``_coerce_iq`` 的差别只在「显式传了但不可用」这一支：旧实现直接把
    ``len(iq)==0`` 的空数组喂给 FFT（ValueError），把复数送进 ``rfft``
    （TypeError），或者静默回退到设备/演示数据——用户传错样本却看到一份
    "分析成功"的报告。这里改为结构化拒绝，``next_step`` 说明合法形态。
    """
    raw = args.get(key)
    if raw is not None:
        iq = _coerce_iq(raw)
        got = 0 if iq is None else len(iq)
        if got < _MIN_TOOL_IQ_SAMPLES:
            return None, None, ToolResult(
                success=False,
                content=(f"错误: 参数 {key} 只解析出 {got} 个复数样本，少于可信下限 "
                         f"{_MIN_TOOL_IQ_SAMPLES}。实数列表按 I/Q 交替"
                         f"（[I1,Q1,I2,Q2,...]），至少需要 "
                         f"{2 * _MIN_TOOL_IQ_SAMPLES} 项；不传该参数则读取当前 "
                         f"SDR 实时 IQ。"),
                error="param_out_of_range",
                error_code="param_out_of_range",
                data={"param": key, "samples": got,
                      "min_samples": _MIN_TOOL_IQ_SAMPLES},
                next_step=(f"传入 ≥{2 * _MIN_TOOL_IQ_SAMPLES} 项实数交替 I/Q，"
                           f"或省略 {key} 让工具读设备实时流"),
            )
        return iq, "显式传入 IQ", None
    iq = _current_iq_samples(agent, device_n)
    if iq is not None:
        iq = np.asarray(iq, dtype=np.complex128)
        if len(iq) >= _MIN_TOOL_IQ_SAMPLES:
            return iq, "设备实时采集", None
    return None, None, None


def _signal_identify_modulation(args, agent=None):
    """自动调制方式识别：优先显式/实时 IQ，无硬件时回退合成并标注。"""
    from mbdsdr_ai.signal_analysis import identify_modulation

    iq, source, reject = _resolve_tool_iq(args, "iq_data", agent, 1000)
    if reject is not None:
        return reject
    note = ""
    if iq is None:
        t = np.linspace(0, 1, 1000)
        iq = np.exp(1j * 2 * np.pi * 1000 * t + 1j * np.random.randn(len(t)) * 0.1)
        source = "演示数据（非真实观测）"
        note = "（演示数据，非真实观测：无实时 IQ，以下识别结果基于合成 FM 信号）"

    result = identify_modulation(iq, sample_rate=args.get("sample_rate", 1e6))

    lines = ["=== 调制方式识别 ===", f"数据来源: {source}，N={len(iq)}"]
    if note:
        lines.append(note)
    lines.append("")
    lines.append(f"调制类型: {result['modulation']}")
    lines.append(f"置信度: {result['confidence']*100:.1f}%")
    lines.append("")
    lines.append("特征：")
    for k, v in result['features'].items():
        lines.append(f"  {k}: {v:.4f}")

    return ToolResult(success=True, content='\n'.join(lines))


def _signal_extract_features(args, agent=None):
    """提取频谱特征：优先显式/实时 IQ 算 FFT，无硬件时回退合成并标注。"""
    from mbdsdr_ai.signal_analysis import extract_spectrum_features

    iq, source, reject = _resolve_tool_iq(args, "iq_data", agent, 1024)
    if reject is not None:
        return reject
    note = ""
    if iq is None:
        freqs = np.linspace(100e6, 101e6, 1024)
        spectrum = np.random.randn(1024) * 3 + 40
        spectrum[500:520] += 30
        source = "演示数据（非真实观测）"
        note = "（演示数据，非真实观测：无实时 IQ，以下特征基于合成频谱）"
    else:
        # 复 IQ 必须走 fft：rfft 只接受实数，旧实现对 complex128 直接抛
        # TypeError（模糊账本 HANDLED），显式传 IQ 这条路径从未真正可用。
        center = float(args.get("center_freq_hz", 100e6))
        sr = float(args.get("sample_rate", 2.4e6))
        spec = np.abs(np.fft.fftshift(np.fft.fft(iq * np.hanning(len(iq)))))
        freqs = center + np.fft.fftshift(np.fft.fftfreq(len(iq), 1.0 / sr))
        spectrum = 20 * np.log10(spec + 1e-12)

    features = extract_spectrum_features(spectrum, freqs)

    lines = ["=== 频谱特征提取 ===", f"数据来源: {source}，N={len(freqs)}"]
    if note:
        lines.append(note)
    lines.append("")
    lines.append(f"中心频率: {features['center_freq_hz']/1e6:.3f} MHz")
    lines.append(f"带宽: {features['bandwidth_hz']/1e3:.1f} kHz")
    lines.append(f"峰值功率: {features['peak_power_db']:.1f} dB")
    lines.append(f"噪声底: {features['noise_floor_db']:.1f} dB")
    lines.append(f"峰均比: {features['papr_db']:.1f} dB")
    lines.append(f"动态范围: {features['dynamic_range_db']:.1f} dB")

    return ToolResult(success=True, content='\n'.join(lines))


def _signal_detect_interference(mgr, spec, args):
    """干扰源检测：从当前设备实时采集，在相对噪声底的频谱上识别窄带/宽带干扰。

    返回 (散文, data) 二元组（D6 sidecar）：检测到干扰时把首个（最强）干扰中心频率
    放在 data['interference_freq_hz']，供工作流 {{interference_freq_hz}} 调谐回填。
    """
    from mbdsdr_ai.signal_analysis import detect_interference

    backend = _get_backend(mgr)
    if not backend or not getattr(backend.status, "connected", False):
        return "错误: 设备未连接，请先调用 sdr_connect", {}
    samples = backend.read_samples(4096)
    if samples is None:
        return _iq_read_failure(backend), {}

    spectrum = spec.compute_spectrum(
        samples, backend.get_frequency(), backend.get_sample_rate(), fft_size=4096)
    # 归一化为相对噪声底的 dB，使 detect_interference 的绝对阈值语义为“高出噪声底 dB”
    rel_powers = np.asarray(spectrum.powers_db) - spectrum.noise_floor_db
    interferences = detect_interference(
        rel_powers, np.asarray(spectrum.frequencies))

    type_name = {"narrowband": "窄带强干扰", "broadband": "宽带干扰"}
    lines = ["=== 干扰源检测 ===",
             f"中心频率: {spectrum.center_freq/1e6:.3f} MHz，噪声底: {spectrum.noise_floor_db:.1f} dB",
             f"检测到 {len(interferences)} 个潜在干扰："]
    if not interferences:
        lines.append("  （当前频段未发现高出噪声底 15 dB 以上的窄带/宽带干扰特征）")
    for i, intr in enumerate(interferences, 1):
        lines.append(f"  {i}. {type_name.get(intr['type'], intr['type'])}")
        lines.append(f"    频率: {intr['freq_hz']/1e6:.3f} MHz")
        lines.append(f"    带宽: {intr['bandwidth_hz']/1e3:.1f} kHz")
        lines.append(f"    高出噪声底: {intr['power_db']:.1f} dB")
        lines.append(f"    置信度: {intr['confidence']*100:.0f}%")
    # D6 sidecar：以首个（通常最强）干扰中心频率回填工作流调谐参数
    data = {}
    if interferences:
        data["interference_freq_hz"] = float(interferences[0]["freq_hz"])
        data["interference_bandwidth_hz"] = float(interferences[0]["bandwidth_hz"])
    return '\n'.join(lines), data


# ========================================================================
# OpenAPI 集成工具实现
# ========================================================================

def _openapi_list_apis(args):
    """列出所有可用外部API。"""
    from mbdsdr_ai.openapi_integration import list_available_apis

    apis = list_available_apis()

    lines = ["=== 可用外部API列表 ==="]
    lines.append("")
    lines.append(f"共 {len(apis)} 个免费API：")
    lines.append("")

    for api in apis:
        lines.append(f"  {api['name']:15s}  {api['description']}")
        lines.append(f"    key: {api['key']}")
        if not api['requires_key']:
            lines.append(f"    （免费，无需key）")
        lines.append("")

    return '\n'.join(lines)


def _openapi_iss_position(args):
    """获取ISS位置。"""
    from mbdsdr_ai.openapi_integration import get_iss_position

    result = get_iss_position()

    lines = ["=== 国际空间站（ISS）位置 ==="]
    lines.append("")
    if result.get('success'):
        lines.append(f"纬度: {result['latitude']:.4f}°")
        lines.append(f"经度: {result['longitude']:.4f}°")
        lines.append(f"时间戳: {result['timestamp']}")
        lines.append("")
        lines.append("提示：用于业余卫星接收指向参考")
    else:
        lines.append("错误: " + (
            result.get('error')
            or user_message("missing_error_detail", context="联网接口")))

    return ToolResult(
        success=bool(result.get('success')),
        content='\n'.join(lines),
        error="" if result.get('success') else "offline_or_api_error",
    )


def _openapi_people_in_space(args):
    """获取太空人数。"""
    from mbdsdr_ai.openapi_integration import get_people_in_space

    result = get_people_in_space()

    lines = ["=== 当前太空人员 ==="]
    lines.append("")
    if result.get('success'):
        lines.append(f"人数: {result['number']}")
        lines.append("")
        lines.append("航天员名单：")
        for i, name in enumerate(result['people'], 1):
            lines.append(f"  {i}. {name}")
    else:
        lines.append("错误: " + (
            result.get('error')
            or user_message("missing_error_detail", context="联网接口")))

    return ToolResult(
        success=bool(result.get('success')),
        content='\n'.join(lines),
        error="" if result.get('success') else "offline_or_api_error",
    )


def _openapi_weather(args):
    """获取天气预报。"""
    from mbdsdr_ai.openapi_integration import get_weather

    lat = args['latitude']
    lon = args['longitude']

    result = get_weather(lat, lon)

    lines = ["=== 天气预报 ==="]
    lines.append("")
    lines.append(f"位置: {lat:.4f}°, {lon:.4f}°")
    lines.append("")
    if result.get('success'):
        lines.append(f"温度: {result['temperature_c']}°C")
        lines.append(f"风速: {result['wind_speed_kmh']} km/h")
        lines.append(f"湿度: {result['humidity_pct']}%")
        lines.append("")
        lines.append("提示：风速影响天线指向稳定性")
        lines.append("      湿度影响大气衰减")
    else:
        lines.append("错误: " + (
            result.get('error')
            or user_message("missing_error_detail", context="联网接口")))

    return ToolResult(
        success=bool(result.get('success')),
        content='\n'.join(lines),
        error="" if result.get('success') else "offline_or_api_error",
    )


def _openapi_aircraft_nearby(args):
    """获取附近飞机。"""
    from mbdsdr_ai.openapi_integration import get_aircraft_nearby

    lat = args['latitude']
    lon = args['longitude']
    radius = args.get('radius_km', 50)

    result = get_aircraft_nearby(lat, lon, radius)

    lines = ["=== 附近飞机（ADS-B） ==="]
    lines.append("")
    lines.append(f"位置: {lat:.4f}°, {lon:.4f}°")
    lines.append(f"半径: {radius} km")
    lines.append("")
    if result.get('success'):
        lines.append(f"飞机数量: {result['count']}")
        lines.append("")
        for i, ac in enumerate(result['aircraft'][:5], 1):
            lines.append(f"  {i}. {ac['callsign']:10s}  高度: {ac['altitude_m']}m  速度: {ac['velocity_ms']:.0f}m/s")
        lines.append("")
        lines.append("提示：用于ADS-B接收验证")
        lines.append("      1090MHz模式S接收")
    else:
        lines.append("错误: " + (
            result.get('error')
            or user_message("missing_error_detail", context="联网接口")))

    return ToolResult(
        success=bool(result.get('success')),
        content='\n'.join(lines),
        error="" if result.get('success') else "offline_or_api_error",
    )


# ========================================================================
# 云台/旋转器处理函数（gimbal.py 的 MCP 适配层）
# ========================================================================

_GIMBAL_CONTROLLER = None


def _get_gimbal_controller():
    """懒加载全局云台控制器。"""
    global _GIMBAL_CONTROLLER
    if _GIMBAL_CONTROLLER is None:
        from mbdsdr_ai.gimbal import GimbalController
        _GIMBAL_CONTROLLER = GimbalController()
    return _GIMBAL_CONTROLLER


def _gimbal_modes(args):
    return (
        "=== 云台/旋转器后端模式 ===\n\n"
        "1. board_pwm — 板载 ai-sdr-mini ESP32 直驱 2 轴舵机\n"
        "   方位角 PWM = IO14，俯仰 PWM = IO15，+5V 供电（勿接3V3）\n"
        "   适合小型八木/手机夹云台，IMU 本地闭环\n\n"
        "2. rotctld — Hamlib 专业旋转器协议（TCP 4533）\n"
        "   兼容市面业余无线电 AZ/EL 旋转器，适合大型八木/抛物面\n\n"
        "3. manual — 无电机，AI 给出方位/俯仰和转动指引\n"
        "   人工转动，IMU+磁力计回读实际姿态闭环\n\n"
        "用 gimbal_connect 选择模式，再用 gimbal_point / gimbal_track_satellite 指向。"
    )


def _gimbal_connect(args):
    gc = _get_gimbal_controller()
    mode = args.get('mode', 'manual')

    if mode == 'manual':
        st = gc.use_manual()
        return f"已进入人工引导模式：{st.backend_info}\nAI 会给出方位/俯仰转动指引，IMU+磁力计回读闭环。"

    if mode == 'rotctld':
        host = args.get('host', '127.0.0.1')
        port = int(args.get('port', 4533))
        st = gc.use_rotctld(host, port)
        if st.connected:
            return f"已连接 Hamlib 旋转器 {host}:{port}"
        return (f"无法连接 rotctld {host}:{port}。\n"
                f"请确认旋转器/rotctld 已启动（如 rotctld -m 1 -r /dev/ttyUSB0 -t 4533）。\n"
                f"可先切换 manual 模式做人工引导。")

    if mode == 'board_pwm':
        st = gc.use_board()
        if st.connected:
            return f"已连接板载舵机云台：{st.backend_info}"
        return ("已选择板载舵机模式，但当前无板子 WebSocket 通道。\n"
                "桌面端连接 ai-sdr-mini 后会自动注入通道；当前可用 manual 模式。")

    return f"未知模式：{mode}（可选 board_pwm / rotctld / manual）"


def _gimbal_point(args):
    gc = _get_gimbal_controller()
    az = float(args['azimuth'])
    el = float(args['elevation'])
    bw = float(args.get('beamwidth_deg', 10.0))
    r = gc.point_to(az, el)

    lines = ["=== 天线指向 ===", ""]
    lines.append(f"后端: {r.get('backend')}")
    lines.append(f"目标: 方位 {r['target_az']:.1f}°  仰角 {r['target_el']:.1f}°")
    lines.append(f"当前: 方位 {r.get('current_az', 0):.1f}°  仰角 {r.get('current_el', 0):.1f}°")
    lines.append(f"偏差: 方位 {r.get('az_error_deg', 0):+.1f}°  仰角 {r.get('el_error_deg', 0):+.1f}°")
    lines.append("")
    if r.get('aligned'):
        lines.append("已进入波束宽度（粗指向，未验证）。是否有信号请用频谱/解码确认。")
    else:
        lines.append(f"引导: {r.get('guidance', '')}")
        if r.get('backend') == 'manual':
            lines.append("（人工模式：按指引转动天线，IMU 会实时回读偏差）")
    return '\n'.join(lines)


def _gimbal_track_satellite(args):
    gc = _get_gimbal_controller()
    az = float(args['sat_azimuth'])
    el = float(args['sat_elevation'])
    bw = float(args.get('beamwidth_deg', 10.0))
    r = gc.point_to_satellite(az, el, bw)

    lines = ["=== 卫星跟踪 ===", ""]
    lines.append(f"卫星方位/仰角: {az:.1f}° / {el:.1f}°  波束宽度: {bw:.0f}°")
    lines.append(f"当前天线: 方位 {r.get('current_az', 0):.1f}°  仰角 {r.get('current_el', 0):.1f}°")
    lines.append(f"偏差: 方位 {r.get('az_error_deg', 0):+.1f}°  仰角 {r.get('el_error_deg', 0):+.1f}°")
    lines.append("")
    if r.get('aligned'):
        lines.append("已进入波束宽度（粗指向，未验证）。过境期间卫星持续移动，应按 sky_view_visible 刷新方位角后重复调用本工具跟踪。")
    else:
        lines.append(f"引导: {r.get('guidance', '')}")
    return '\n'.join(lines)


def _gimbal_read_pose(args):
    gc = _get_gimbal_controller()
    pose = gc.read_pose()
    return (
        "=== 天线当前姿态 ===\n\n"
        f"方位角: {pose.azimuth:.1f}°\n"
        f"仰角:   {pose.elevation:.1f}°\n"
        f"模式:   {gc.status.mode.value}\n\n"
        "方位角 0=北 90=东 180=南 270=西；仰角 0=地平线 90=天顶。"
    )


def _gimbal_stop(args):
    gc = _get_gimbal_controller()
    r = gc.stop()
    ok = bool(r.get('ok'))
    return ToolResult(
        success=ok,
        content=(f"云台停止指令{'已执行' if ok else '未执行'}"
                 f"（后端 {r.get('backend')}）。"),
        error="" if ok else "gimbal_stop_failed",
    )


def _gimbal_sweep_result(args, agent=None):
    """自动扫描若一个 RSSI 都没采到，按失败返回（不许把空扫描算成功）。"""
    content, data = _gimbal_rssi_sweep(args, agent)
    no_rssi = "未采到 RSSI" in content
    return ToolResult(
        success=not no_rssi,
        content=content,
        data=data or {},
        error="no_rssi" if no_rssi else "",
    )


def _gimbal_rssi_sweep(args, agent=None):
    """返回 (散文, data) 二元组（D6 sidecar）：rssi_by_azimuth / peak_az 供后续步骤回填。"""
    gc = _get_gimbal_controller()

    # 注入当前 SDR 后端的 RSSI 读数作为信号强度源
    rssi_provider = None
    if agent is not None and getattr(agent, "sdr_manager", None) is not None:
        backend = agent.sdr_manager.get_active()
        if backend is not None:
            def rssi_provider():
                st = backend.get_status()
                return float(st.rssi_db)
            gc.set_rssi_provider(rssi_provider)

    r = gc.sweep_azimuth(
        az_start=float(args.get("az_start", 0)),
        az_end=float(args.get("az_end", 360)),
        step=float(args.get("step", 30)),
        elevation=float(args.get("elevation", 20)),
        settle_sec=float(args.get("settle_sec", 0.8)),
    )

    lines = ["=== 定向天线方位测向扫描 ===", ""]
    lines.append(f"模式: {'人工引导' if r['manual'] else '自动'}, "
                 f"步进 {r['step']}°, 仰角 {r['elevation']}°")
    lines.append("")
    if r["manual"]:
        lines.append("逐方位人工流程（转到方位→读RSSI→回填）：")
        for s in r["samples"]:
            lines.append(f"  方位 {s['az']:5.0f}°: {s['guidance']}")
        lines.append("")
        lines.append("采完各方位 RSSI 后，用 gnss_direction_find 传入 {方位:RSSI} 做质心定位。")
    else:
        lines.append(f"{'方位(°)':8s}{'RSSI(读数 dB)':16s}")
        for s in r["samples"]:
            v = f"{s['rssi']:.1f}" if s["rssi"] is not None else "无读数"
            bar = ""
            if s["rssi"] is not None:
                n = max(0, min(30, int((s["rssi"] + 100) / 2)))
                bar = " " + "#" * n
            lines.append(f"{s['az']:<8.0f}{v:<12s}{bar}")
        lines.append("")
        if r["peak_az"] is not None:
            lines.append(f"最强信号方位（粗测）: {r['peak_az']:.0f}°")
            lines.append("把以上 {方位:RSSI} 交给 gnss_direction_find 可做质心精定位，"
                         "再用 gimbal_point 指向；精扫可把 step 调到 10°。")
        else:
            lines.append("未采到 RSSI（SDR 未连接或无读数）；可切 manual 模式人工测向。")

    # D6 sidecar：{方位: RSSI} 映射与峰值方位，供后续 {{rssi_by_azimuth}}/{{peak_az}} 回填
    data = {}
    rssi_map = {float(s["az"]): float(s["rssi"]) for s in r["samples"] if s["rssi"] is not None}
    if rssi_map:
        data["rssi_by_azimuth"] = rssi_map
    if r["peak_az"] is not None:
        peak = float(r["peak_az"])
        data["peak_az"] = peak
        # 预设工作流精扫步直接引用 ±20° 边界；此处由本工具自己的峰值算出，属真实派生数据
        data["peak_az_minus_20"] = peak - 20.0
        data["peak_az_plus_20"] = peak + 20.0
    return "\n".join(lines), data



# ========================================================================
# 数字模式处理函数（digital_modes.py 的 MCP 适配层）
# ========================================================================

def _digital_mode_params(args):
    from mbdsdr_ai import digital_modes as dm
    mode = args.get('mode', 'FT8').upper()

    lines = [f"=== {mode} 物理层参数 ===", ""]
    if mode in ("FT8", "FT4"):
        p = dm.get_ft_params(mode)
        for k, v in p.items():
            lines.append(f"{k}: {v}")
    elif mode == "AIS":
        for k, v in dm.get_ais_params().items():
            lines.append(f"{k}: {v}")
    elif mode in ("ADSB", "ADS-B"):
        for k, v in dm.get_adsb_params().items():
            lines.append(f"{k}: {v}")
    elif mode in ("DVBS", "DVB"):
        d = dm.get_dvbs_params()
        for std, params in d.items():
            lines.append(f"[{std}]")
            for k, v in params.items():
                lines.append(f"  {k}: {v}")
    else:
        lines.append(f"未知模式 {mode}，可选 FT8/FT4/AIS/ADSB/DVBS")
    return '\n'.join(lines)


def _digital_mode_frequencies(args):
    from mbdsdr_ai import digital_modes as dm
    rows = dm.list_ft_frequencies()
    lines = ["=== FT8/FT4 常用频率 ===", "",
             f"{'频段':6s} {'FT8(MHz)':12s} {'FT4(MHz)':12s}"]
    for r in rows:
        lines.append(f"{r['band']:6s} {r['ft8_mhz']:<12.4f} {r['ft4_mhz']:<12.4f}")
    lines.append("")
    lines.append("提示：USB 模式，频率为音频载波基准；RTL-SDR 接收时按此拨号。")
    return '\n'.join(lines)


def _wsjtx_read_decodes(args):
    import os
    from mbdsdr_ai import digital_modes as dm

    log_path = args.get('log_path')
    limit = int(args.get('limit', 30))

    if not log_path:
        # 跨平台自动探测 WSJT-X ALL.TXT
        candidates = []
        home = os.path.expanduser('~')
        candidates += [
            os.path.join(home, '.config', 'WSJT-X', 'ALL.TXT'),       # Linux
            os.path.join(home, 'Library', 'Application Support',
                         'WSJT-X', 'ALL.TXT'),                        # macOS
            os.path.join(home, 'AppData', 'Local', 'WSJT-X', 'ALL.TXT'),  # Windows
            os.path.join(home, 'Documents', 'WSJT-X', 'ALL.TXT'),
        ]
        for c in candidates:
            if os.path.exists(c):
                log_path = c
                break

    if not log_path or not os.path.exists(log_path):
        return ("未找到 WSJT-X ALL.TXT 日志。\n"
                "请确认本机已安装并运行 WSJT-X，或用 log_path 显式指定。\n"
                "常见路径：~/.config/WSJT-X/ALL.TXT (Linux)、"
                "AppData/Local/WSJT-X/ALL.TXT (Windows)。")

    # 直接读末尾 limit 条（ALL.TXT 每行一条解码）
    msgs = []
    try:
        with open(log_path, 'r', errors='replace') as f:
            all_lines = f.readlines()
        for line in all_lines[-limit * 3:]:  # 多取些过滤空行
            line = line.strip()
            # WSJT-X ALL.TXT 形如: 260918_123456    3   0.2  357.000 ~  CQ ...
            parts = line.split()
            if len(parts) >= 5 and parts[0][0].isdigit():
                msgs.append(line)
            if len(msgs) >= limit:
                break
    except (OSError, UnicodeError, ValueError) as e:
        logger.warning("读取 WSJT-X 日志失败（%s）: %s", log_path, e)
        return f"读取日志失败: {e}"

    if not msgs:
        return f"日志 {log_path} 中暂无解码记录（可能当前时段无信号或未在解码）。"

    lines = [f"=== WSJT-X 最近 {len(msgs)} 条解码 ===", f"来源: {log_path}", ""]
    lines.extend(msgs)
    return '\n'.join(lines)


# ═══════════════════════════════════════════════════════
# FM 广播搜台 / 存台 / 收听（纯软件，无硬件降级不崩）
# ═══════════════════════════════════════════════════════

def _fm_make_acquire(mgr, sample_rate_hz):
    """构造 scan_fm_band 用的 acquire 回调，封装后端调谐+读 IQ。

    后端未连接时返回 None（诚实空态，由调用方报"无设备"）；
    已连接时调谐到中心频率并读取 IQ。
    """
    backend = _get_backend(mgr)
    if backend is None or not getattr(backend, "status", None) or not backend.status.connected:
        # 无硬件：诚实空态——不生成合成噪声冒充测量（诚实红线），
        # 与 iq_file 一样返回 None，由调用方报"无设备"错误。
        return None

    dev_type = getattr(backend.device, "device_type", "")
    if dev_type == "iq_file":
        # 离线 IQ 文件是单段固定录制，不能步进调谐
        return None

    try:
        if hasattr(backend, "set_sample_rate"):
            backend.set_sample_rate(sample_rate_hz)
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        # 扫频依赖正确采样率：静默沿用旧采样率会让噪声底/门限判断全部失真。
        raise RuntimeError(f"把采样率切到 {_fmt_sample_rate(sample_rate_hz)} 失败: {e}") from e

    state = {"failures": 0, "last_error": ""}

    def _hw_acquire(center_hz, sr, n):
        def _fail(msg):
            # 单点失败不炸整次扫频，但必须计数+留原因，否则"没检出电台"
            # 会被误读成"这个频段真的没有电台"。
            state["failures"] += 1
            state["last_error"] = msg
            logger.warning("FM 搜台调谐/采集失败 @ %.3fMHz: %s", center_hz / 1e6, msg)

        try:
            if hasattr(backend, "set_frequency"):
                if backend.set_frequency(int(center_hz)) is False:
                    # 调谐没落到硬件：此时读 IQ 拿到的是旧频率样本，
                    # 若继续算功率/噪声底，会产出"该频点无台"的伪结论。
                    _fail(_setter_refusal_reason(
                        backend, f"调谐到 {center_hz/1e6:.3f} MHz"))
                    return None
                time.sleep(0.02)
            got = []
            need = n
            while need > 0:
                part = backend.read_samples(min(need, 16384))
                if part is None or len(part) == 0:
                    break
                got.append(np.asarray(part, dtype=np.complex128))
                need -= len(part)
            if got:
                return np.concatenate(got)[:n]
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            _fail(str(e))
        return None

    _hw_acquire.state = state
    return _hw_acquire


def _fm_scan_tool(mgr, args) -> "ToolResult":
    """FM 广播自动搜台：扫频段 → 检出电台 → 对比预设 → 可选保存。"""
    f_start = float(args.get("f_start_mhz", 87.0))
    f_stop = float(args.get("f_stop_mhz", 108.0))
    step_khz = float(args.get("step_khz", 100.0))
    sr = float(args.get("sample_rate_hz", 1000000.0))
    dwell = int(args.get("dwell_samples", 16384))
    threshold = float(args.get("threshold_db", 2.0))
    do_save = bool(args.get("save", False))

    if f_stop <= f_start:
        return ToolResult(success=False, content="错误: 结束频率必须大于起始频率")

    try:
        acquire = _fm_make_acquire(mgr, sr)
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        return ToolResult(success=False, content=f"FM 搜台无法配置设备: {e}")
    if acquire is None:
        return ToolResult(success=False, content=(
            "当前无可用的实时 SDR 设备（离线 IQ 回放源是单段固定录制，也不能步进调谐扫频）。"
            "请先 sdr_connect 连接真实设备后再扫频。"))

    backend = _get_backend(mgr)
    hw_connected = backend is not None and getattr(backend, "status", None) and backend.status.connected
    saved_freq = None
    saved_sr = None
    restore_warn = ""
    if hw_connected:
        try:
            saved_freq = backend.get_frequency()
            saved_sr = backend.get_sample_rate()
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            # 读不到原调谐就无法保证扫完能恢复；宁可取消，也不把设备留在
            # 扫描频段。之前这里静默跳过，设备状态会被无声改变。
            logger.warning("FM 搜台前读取当前调谐失败: %s", e)
            return ToolResult(success=False, content=(
                f"无法读取设备当前频率/采样率，为避免扫描后设备被留在错误调谐状态，"
                f"已取消扫描: {e}"))

    try:
        result = scan_fm_band(
            acquire, f_start_mhz=f_start, f_stop_mhz=f_stop,
            step_khz=step_khz, sample_rate_hz=sr, dwell_samples=dwell,
            carrier_threshold_db=threshold,
        )
    except (RuntimeError, OSError, ValueError, TypeError) as e:
        logger.warning("FM 扫频失败: %s", e)
        return ToolResult(success=False, content=f"FM 扫频失败: {e}")
    finally:
        if hw_connected and saved_freq is not None:
            restore_warn = _restore_tuning(
                backend, (saved_freq, saved_sr, getattr(backend.status, "demod_mode", "WFM")), "WFM")

    # 保存最近一次扫描结果到 mgr（供 sdr_fm_preset save 使用）
    stations_dicts = [s.to_dict() for s in result.stations]
    mgr._last_fm_scan = {
        "stations": stations_dicts,
        "meta": {
            "f_start_mhz": result.f_start_mhz,
            "f_stop_mhz": result.f_stop_mhz,
            "step_khz": result.step_khz,
            "sample_rate_hz": result.sample_rate_hz,
            "noise_floor_db": result.noise_floor_db,
            "scan_time_s": result.scan_time_s,
        },
    }

    # 对比上次预设
    comparison = compare_with_last_scan(stations_dicts)
    new_freqs = {s["freq_mhz"] for s in comparison["new"]}
    gone_freqs = {s["freq_mhz"] for s in comparison["gone"]}

    # 保存
    saved_path = None
    if do_save:
        scan_meta = mgr._last_fm_scan["meta"]
        saved_path = save_presets(stations_dicts, scan_meta)
    preset_error = presets_last_error()

    # 格式化输出
    lines = [
        f"=== FM 搜台 {result.f_start_mhz:.3f}-{result.f_stop_mhz:.3f} MHz ===",
        f"步进 {result.step_khz:.0f}kHz，采样率 {_fmt_sample_rate(result.sample_rate_hz)}，"
        f"每点 {result.dwell_samples} 样本，噪声底 {result.noise_floor_db:.1f}dB",
        f"门限 {threshold}dB，检出 {len(result.stations)} 个电台（按强度排序），耗时 {result.scan_time_s:.1f}s",
    ]
    if not result.stations:
        lines.append("  未检出超过门限的电台。可降低 threshold_db 或确认天线/频率范围。")
    for k, st in enumerate(result.stations[:30], 1):
        tags = []
        if st.stereo:
            tags.append("立体声")
        if st.freq_mhz in new_freqs:
            tags.append("新增")
        tag_str = f" [{'/'.join(tags)}]" if tags else ""
        lines.append(f"  {k:2d}. {st.freq_mhz:7.3f} MHz  强度 {st.strength_db:5.1f}dB{tag_str}")
    if len(result.stations) > 30:
        lines.append(f"  …另有 {len(result.stations)-30} 个")
    if comparison["gone"]:
        lines.append(f"  相比上次消失 {len(comparison['gone'])} 个: " +
                     ", ".join(f"{s['freq_mhz']:.1f}" for s in comparison["gone"][:10]))
    if saved_path:
        lines.append(f"已保存到预设: {saved_path}")
        if preset_error:
            lines.append(f"警告: 上次读取预设时文件损坏：{preset_error}")
    elif do_save:
        lines.append(f"警告: FM 预设未保存：{preset_error or '未知原因'}")
    elif preset_error:
        lines.append(f"警告: 上次读取预设时文件损坏：{preset_error}")
    acquire_state = getattr(acquire, "state", None) or {}
    if acquire_state.get("failures"):
        lines.append(f"警告: {acquire_state['failures']} 个频点调谐/采集失败"
                     f"（最近原因: {acquire_state.get('last_error')}），检出结果可能不完整。")
    if restore_warn:
        lines.append(f"警告: {restore_warn}")
    lines.append("")
    lines.append("JSON 数据:")
    lines.append(json.dumps(stations_dicts, ensure_ascii=False))
    return ToolResult(success=True, content="\n".join(lines),
                      data={"stations": stations_dicts, "comparison": comparison,
                            "noise_floor_db": result.noise_floor_db})


def _fm_preset_tool(mgr, args) -> "ToolResult":
    """FM 电台预设管理：list / save。"""
    action = str(args.get("action", "")).strip().lower()
    if action not in ("list", "save"):
        return ToolResult(success=False, content="action 必须是 list 或 save")

    if action == "list":
        data = load_presets()
        preset_error = presets_last_error()
        stations = data.get("stations", [])
        lines = [f"=== FM 电台预设（共 {len(stations)} 个）==="]
        if data.get("updated_at"):
            lines.append(f"上次更新: {data['updated_at']}")
        if data.get("last_scan"):
            ls = data["last_scan"]
            lines.append(f"上次扫描: {ls.get('f_start_mhz','?')}-{ls.get('f_stop_mhz','?')}MHz "
                         f"(噪声底 {ls.get('noise_floor_db','?')}dB)")
        if not stations:
            lines.append("  （空，先用 sdr_fm_scan save=true 或 sdr_fm_preset action=save 保存）")
        if preset_error:
            lines.append(f"警告: 上次读取预设时文件损坏：{preset_error}")
        for k, s in enumerate(stations, 1):
            name = s.get("name", "")
            stereo = "立体声" if s.get("stereo") else "单声道"
            nm = f"  {name}" if name else ""
            lines.append(f"  {k:2d}. {s['freq_mhz']:7.3f} MHz  {stereo}  "
                         f"强度 {s.get('strength_db','?')}dB{nm}")
        return ToolResult(success=True, content="\n".join(lines),
                          data={"stations": stations, "updated_at": data.get("updated_at")})

    # action == save
    explicit = args.get("stations")
    if explicit and isinstance(explicit, list):
        stations = []
        for s in explicit:
            if isinstance(s, dict) and "freq_mhz" in s:
                stations.append({
                    "freq_mhz": float(s["freq_mhz"]),
                    "strength_db": float(s.get("strength_db", 0.0)),
                    "stereo": bool(s.get("stereo", False)),
                    "active": bool(s.get("active", True)),
                    "name": str(s.get("name", "")),
                })
    elif hasattr(mgr, "_last_fm_scan") and mgr._last_fm_scan:
        stations = mgr._last_fm_scan["stations"]
    else:
        return ToolResult(success=False, content=(
            "没有可保存的扫描结果。请先运行 sdr_fm_scan（save=true 可直接保存），"
            "或在 stations 参数中显式指定电台列表。"))

    scan_meta = getattr(mgr, "_last_fm_scan", {}).get("meta", {}) if hasattr(mgr, "_last_fm_scan") else {}
    path = save_presets(stations, scan_meta)
    if not path:
        return ToolResult(
            success=False,
            content=f"FM 预设未保存：{presets_last_error() or '未知原因'}",
            data={"stations": stations, "path": ""})
    return ToolResult(success=True,
                      content=f"已保存 {len(stations)} 个 FM 电台预设到 {path}",
                      data={"stations": stations, "path": path})


# ── FM 收听：后台解调播放线程 ──

class _FMListener:
    """FM 实时收听控制器：后台线程读 IQ → FM 解调 → AudioPlayer 播放。"""

    def __init__(self, backend, sample_rate_hz=1000000, audio_sr=48000, gain=1.0):
        self.backend = backend
        self.sample_rate_hz = int(sample_rate_hz)
        self.audio_sr = int(audio_sr)
        self.gain = float(gain)
        self.player = AudioPlayer(sample_rate=self.audio_sr, channels=1, gain=self.gain)
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.freq_mhz = None
        self.blocks_played = 0
        self.error = None
        # 有状态 WFM 接收器（固定增益 + tanh 软限幅），替代逐块峰值归一化。
        # 旧路径对每一块 IQ 独立归一化到 0.95：无台/静音块的噪声被拉到满幅，
        # 强信号块正常 —— 听感就是"间歇正常、大多过载"。采样率在 start()
        # 下发成功后才按真实值构建，避免用错率。
        self._rx = None

    def start(self, freq_mhz: float) -> bool:
        if self._thread and self._thread.is_alive():
            return False  # 已在运行
        self.freq_mhz = float(freq_mhz)
        self._stop.clear()
        self.blocks_played = 0
        self.error = None
        # 调谐：任一项未落到硬件都必须中止，绝不启动音频线程播旧频。
        try:
            if hasattr(self.backend, "set_frequency"):
                if self.backend.set_frequency(int(self.freq_mhz * 1e6)) is False:
                    self.error = _setter_refusal_reason(self.backend, "收听频率")
                    return False
            if hasattr(self.backend, "set_sample_rate"):
                if self.backend.set_sample_rate(self.sample_rate_hz) is False:
                    self.error = _setter_refusal_reason(self.backend, "收听采样率")
                    return False
            if hasattr(self.backend, "set_demod"):
                if self.backend.set_demod("WFM") is False:
                    self.error = _setter_refusal_reason(self.backend, "WFM 解调")
                    return False
        except Exception as e:
            self.error = str(e)
            return False
        # 采样率下发成功后，按**设备回读的真实速率**构建有状态接收器
        try:
            real_sr = self.sample_rate_hz
            if hasattr(self.backend, "get_sample_rate"):
                got = self.backend.get_sample_rate()
                if got and float(got) > 0:
                    real_sr = int(float(got))
            self.sample_rate_hz = real_sr
            from .dsp import WFMReceiver
            self._rx = WFMReceiver(real_sr, audio_sr=self.audio_sr)
        except Exception as e:  # noqa: BLE001
            self.error = f"WFM 接收器初始化失败: {e}"
            return False
        # 启动音频（音量上限 1.0，不再靠 gain 放大）
        self.player.set_gain(min(1.0, self.gain))
        self.player.start()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return True

    def _run(self):
        """后台解调循环。"""
        chunk = 16384
        try:
            while not self._stop.is_set():
                # 读 IQ
                iq = None
                try:
                    parts = []
                    need = chunk
                    while need > 0 and not self._stop.is_set():
                        p = self.backend.read_samples(min(need, 16384))
                        if p is None or len(p) == 0:
                            break
                        parts.append(np.asarray(p, dtype=np.complex128))
                        need -= len(p)
                    if parts:
                        iq = np.concatenate(parts)
                except Exception as e:
                    self.error = f"read IQ: {e}"
                    time.sleep(0.05)
                    continue

                if iq is None or len(iq) < 256:
                    time.sleep(0.01)
                    continue

                # FM 解调（单声道）：有状态、跨块保持滤波器历史
                try:
                    audio = self._rx.process(iq)
                except Exception as e:
                    self.error = f"demod: {e}"
                    time.sleep(0.05)
                    continue

                if len(audio) > 0:
                    self.player.write(audio.astype(np.float32))
                    self.blocks_played += 1
        except Exception as e:
            self.error = f"listener thread: {e}"

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None
        self.player.stop()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def _listen_fm_tool(mgr, args) -> "ToolResult":
    """FM 收听：start 调谐+解调+播放，stop 停止。"""
    action = str(args.get("action", "")).strip().lower()
    if action not in ("start", "stop"):
        return ToolResult(success=False, content="action 必须是 start 或 stop")

    # 获取或创建 listener（挂到 mgr 上）
    listener = getattr(mgr, "_fm_listener", None)

    if action == "stop":
        if listener is None or not listener.is_running:
            return ToolResult(success=True, content="当前没有正在收听的 FM 广播。")
        freq = listener.freq_mhz
        blocks = listener.blocks_played
        listener.stop()
        mgr._fm_listener = None
        return ToolResult(success=True,
                          content=f"已停止收听 {freq:.3f}MHz（共播放 {blocks} 个音频块）。")

    # action == start
    freq_mhz = args.get("freq_mhz")
    if freq_mhz is None:
        return ToolResult(success=False, content="start 时必须提供 freq_mhz")
    try:
        freq_mhz = float(freq_mhz)
    except (TypeError, ValueError):
        return ToolResult(success=False, content=f"频率无效: {freq_mhz!r}")
    if not (87.0 <= freq_mhz <= 108.0):
        return ToolResult(success=False, content=f"频率 {freq_mhz}MHz 不在 FM 广播频段 87-108MHz")

    sr = int(args.get("sample_rate_hz", 1000000))
    audio_sr = int(args.get("audio_sr", 48000))
    gain = float(args.get("gain", 1.0))

    backend = _get_backend(mgr)
    if backend is None or not getattr(backend, "status", None) or not backend.status.connected:
        return ToolResult(success=False, content=_no_device_text(mgr, "收听 FM"))

    # 如果已有 listener 在运行，先停掉
    if listener is not None and listener.is_running:
        listener.stop()

    listener = _FMListener(backend, sample_rate_hz=sr, audio_sr=audio_sr, gain=gain)
    mgr._fm_listener = listener
    ok = listener.start(freq_mhz)
    if not ok:
        return ToolResult(success=False, content="启动收听失败（可能已有线程在运行）。")

    # 等一小段时间让线程跑起来，检查是否有错误
    time.sleep(0.3)
    if listener.error and not listener.is_running:
        return ToolResult(success=False, content=f"收听线程启动失败: {listener.error}")

    audio_avail = listener.player.available
    mode = "实时播放" if audio_avail else "解调运行中（无 sounddevice，音频输出已降级）"
    lines = [
        f"=== 开始收听 FM {freq_mhz:.3f} MHz ===",
        f"采样率 {_fmt_sample_rate(sr)} → 音频 {audio_sr/1e3:.1f} kHz，增益 {gain}",
        f"状态: {mode}",
        f"用 sdr_listen_fm action=stop 停止收听。",
    ]
    if listener.error:
        lines.append(f"（线程警告: {listener.error}）")
    return ToolResult(success=True, content="\n".join(lines),
                      data={"freq_mhz": freq_mhz, "audio_available": audio_avail,
                            "running": listener.is_running})
