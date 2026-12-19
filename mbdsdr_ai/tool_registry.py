# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 工具注册表
============================
管理 MCP 工具的注册、发现、调用。

核心能力：
- 工具注册（MCP 工具封装为 OpenAI function calling 格式）
- 工具发现（list_tools，让模型先知道有哪些工具）
- 可靠调用（处理参数错误、工具不存在、调用超时）
- 工具输出大小限制（大输出截断/写文件）
- 工具可用性检查（设备未插时告知不可用）
- 工具调用日志（记录每次调用的输入输出）
- 内置工具（上下文查询、模型切换、配置管理等）
"""

import fnmatch
import json
import logging
from datetime import datetime, timezone
from functools import lru_cache
import math
import os
import re
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Callable

from .error_catalog import (
    exception_code,
    exception_message,
    suggestion as error_suggestion,
    user_message,
)

# 叶子再导出：这里是 ToolResult / clean_exc / numeric_array 的唯一对象。
# 60 模块 SCC 内的工具都从这里取，禁止包装、子类或 __getattr__ 转发——
# 一旦出现第二份定义，跨模块 isinstance / except 会静默失效。
from .tool_results import ToolResult, clean_exc, numeric_array

# 进程内面的工具调用守卫：与 MCP 面（core.mcp_server.ToolCallGate）共用
# 同一份 PRE 判据、RESULT 字段与触发者标注，禁止在这里再写第二套。
from .hook_commands import HookCommandRunner
from .hooks import HookManager
from .tool_guard import (TRIGGER_MODEL, TRIGGER_USER, attach_audit_log,
                         emit_pre_tool_use, emit_tool_result,
                         normalize_trigger)

logger = logging.getLogger(__name__)


def hex_bytes(args: Dict[str, Any], key: str):
    """按「十六进制字符串」取参校验，返回 ``(blob, err)``。

    容忍冒号/空格分隔；类型不符或含非 hex 字符时返回可操作错误，
    不让 ``bytes.fromhex`` 的 ValueError 逃逸出 handler。
    """
    raw = args.get(key, "")
    if not isinstance(raw, str):
        return None, f"参数 {key} 需为十六进制字符串，收到 {type(raw).__name__}"
    cleaned = raw.replace(":", "").replace(" ", "")
    try:
        return bytes.fromhex(cleaned), None
    except ValueError:
        return None, (f"参数 {key} 不是合法的十六进制字符串（收到 {raw[:40]!r}），"
                      f"无法解析为字节")


@dataclass
class ToolCallLog:
    """工具调用日志条目。"""
    timestamp: float
    tool_name: str
    args: Dict[str, Any]
    success: bool
    latency_ms: float
    error: str = ""
    content_preview: str = ""


#: 数值参数的合理上界。物理量（频率/采样率/计数…）超过 1e15 已无意义，
#: 且 1e300 这类值会直接触发 OverflowError / 巨额分配。时间戳类参数按 1e18 放行
#: （微秒级 unix 时间 ≈1.7e15，不能被误杀）。
_NUM_ABS_LIMIT = 1e15
_NUM_ABS_LIMIT_TIME = 1e18
#: 速率/频率类参数的极小正值下界（1e-300 这类值会让下游采样点数爆炸）。
_MIN_RATE_VALUE = 1e-9
_TIME_PARAM_RE = re.compile(r"(time|timestamp|epoch|unix|date)", re.I)

#: 语义不可为负的参数名（offset/doppler/gain/经纬度等允许负值的参数不在其中）。
_NONNEG_PARAM_RE = re.compile(
    r"(sample_rate|samplerate|bandwidth|baud|duration|seconds|secs|"
    r"num_samples|n_samples|samples|points|count|num_|size|length|"
    r"frequency|freq|center_freq|prn|repeat|trials|rate|"
    r"decim|iter|rounds|limit|last_n|max_results|max_items|max_count|"
    r"max_tokens|max_iter|top_n|order|fft|sps|symbol_rate|oversampl|"
    r"slot|interval|period)", re.I)
#: 名字里带 rate 但语义允许为负：距离变化率（接近为负）、伪距率、率偏差。
#: 通用校验把 rate 列为「不可为负」是为了拦 sample_rate/bandwidth 等标量，
#: 不能顺手把多普勒往返链切断（f>fc 时 doppler_from_frequency 必得负值）。
_NEG_EXEMPT_RE = re.compile(
    r"(offset|shift|doppler|delta|error|gain|power|db|latitude|longitude|"
    r"lat|lon|azimuth|elevation|az|el|"
    r"range_rate|pseudorange_rate|rate_bias)", re.I)


#: 速率/频率类参数的极小正值下界：1e-300 会让采样/分频计算爆量或除零。
_RATE_LIKE_PARAM_RE = re.compile(
    r"(sample_rate|samplerate|baud|symbol_rate|sps|bandwidth|decim|"
    r"oversampl|frequency|freq|rate|slot|interval|period|duration|"
    r"window_s|time_s)", re.I)


#: 主机名/载荷 IP 的合法字符集（ASCII 域名、IPv4、IPv6/zone）。
#: 网络边界输入：不合法的 host 会让 idna 编码抛 UnicodeEncodeError。
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._:%-]*[A-Za-z0-9])?$")


def _num_limit(param_name: str) -> float:
    return _NUM_ABS_LIMIT_TIME if _TIME_PARAM_RE.search(param_name) else _NUM_ABS_LIMIT


#: JSON Schema 类型 -> 检查函数；bool 在 Python 里是 int 子类，需先排除。
def _type_ok(param_type: str, value: Any) -> bool:
    if param_type == "string":
        return isinstance(value, str)
    if param_type == "boolean":
        return isinstance(value, bool)
    if param_type == "array":
        return isinstance(value, list)
    if param_type == "object":
        return isinstance(value, dict)
    if param_type in ("number", "integer"):
        if isinstance(value, bool):
            return False
        return isinstance(value, (int, float))
    return True


def validate_arguments(schema: Dict[str, Any],
                       args: Dict[str, Any]) -> List[Dict[str, str]]:
    """按工具 schema 校验参数（P7.2）。返回问题列表，空列表表示通过。

    只校验 schema 显式声明的属性；`_` 开头的内部键跳过（工作流会带元数据）。
    数值型允许「数字字符串」就地转成数字（弱模型常见），其余类型不静默强转：
    类型不符 / 越界 / 不在枚举 一律返回明确错误，由 call() 拒绝执行 handler。
    """
    problems: List[Dict[str, str]] = []
    if not isinstance(args, dict):
        return [{"param": "", "error": "invalid_arguments_type",
                 "message": user_message("invalid_arguments_type", tool="",
                                         actual=type(args).__name__)}]
    props: Dict[str, Any] = (schema or {}).get("properties", {}) or {}
    required = set((schema or {}).get("required", []) or [])
    for name, spec in props.items():
        if name not in args or name.startswith("_"):
            continue
        value = args[name]
        if value is None:
            continue
        ptype = (spec or {}).get("type", "")
        if ptype in ("number", "integer") and isinstance(value, str):
            try:
                value = int(value) if ptype == "integer" and "." not in value else float(value)
                args[name] = value
            except ValueError:
                problems.append({
                    "param": name, "error": "param_type_mismatch",
                    "message": user_message(
                        "param_type_mismatch", param=name, expected=ptype,
                        actual=f"字符串 '{value}'")})
                continue
        if not _type_ok(ptype, value):
            problems.append({
                "param": name, "error": "param_type_mismatch",
                "message": user_message(
                    "param_type_mismatch", param=name, expected=ptype,
                    actual=type(value).__name__)})
            continue
        if ptype in ("number", "integer"):
            # P14 共享校验：非有限数值（NaN/±Inf）不是合法参数。数值字符串
            # "NaN"/"inf" 经上面的强转同样会落到这里，一并拦在 handler 之前——
            # 否则 NaN 频率会被下游当成某个默认值静默执行（"把 NaN 当 100 MHz 调"）。
            if not math.isfinite(value):
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 不是有限数值（NaN/Inf 不允许）")})
                continue
            # 物理量合理上界：1e300 会让 handler 触发 OverflowError 或巨额分配。
            limit = _num_limit(name)
            if abs(value) > limit:
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 超出合理上界 {limit:g}")})
                continue
            # 速率/频率类参数的极小正值：1e-300 会让 1/baud、上采样倍数等爆量，
            # 表现为"合法小正数"却把进程拖死，与负数一样按非法值拒绝。
            if (value != 0 and abs(value) < _MIN_RATE_VALUE
                    and _RATE_LIKE_PARAM_RE.search(name)
                    and not _NEG_EXEMPT_RE.search(name)):
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 小于 {_MIN_RATE_VALUE:g}，不是有效的速率/频率")})
                continue
            # 语义不可为负的参数（采样率/带宽/时长/计数/频率…）统一在此拒绝；
            # offset/doppler/gain/经纬度等允许负值的参数不在规则内。
            if (value < 0 and _NONNEG_PARAM_RE.search(name)
                    and not _NEG_EXEMPT_RE.search(name)):
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 不能为负")})
                continue
            # 采样率为 0 是后续除零/空 IQ 的直接来源，按非法值拒绝。
            if value == 0 and re.search(r"sample_rate|samplerate", name, re.I):
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail="采样率必须大于 0")})
                continue
        if ptype == "integer" and isinstance(value, float):
            if value != int(value):
                problems.append({
                    "param": name, "error": "param_type_mismatch",
                    "message": user_message(
                        "param_type_mismatch", param=name, expected="整数",
                        actual=str(value))})
                continue
            # 整数值的浮点（0.0 / 3.0 / -12345.0）就地转 int：schema 说 integer
            # 就必须让 handler 拿到 int。否则 `port << 4`、`range(n)` 这类位运算/
            # 计数会抛 TypeError，被兜成 `exception:TypeError`（2026-12-11 实测
            # sdr_kiss_encode / sdr_encode_ax25 的 numeric_negative 用例）。
            args[name] = int(value)
            value = args[name]
        if ptype in ("number", "integer"):
            lo = (spec or {}).get("minimum")
            hi = (spec or {}).get("maximum")
            if lo is not None and value < lo:
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 小于允许下限 {lo}")})
                continue
            if hi is not None and value > hi:
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"{value} 超出允许上限 {hi}")})
                continue
        enum = (spec or {}).get("enum")
        if enum and value not in enum:
            # 回显收到的值（截断到 40 字符）：大小写/尾空格这类「看起来一样」的
            # 越界值，不回显就无法自查（例：传 "am" 被拒却看不出差在哪）。
            problems.append({
                "param": name, "error": "param_not_in_enum",
                "message": user_message(
                    "param_not_in_enum", param=name, allowed=str(enum),
                    value=repr(value)[:40])})
            continue
        if ptype == "array":
            # P14 共享校验：数字数组是采样/比特/坐标的主要载体，两项硬要求
            #   ① 必填数字数组不能是空数组（空输入不是"合法的空结果"）；
            #   ② 元素必须是对应类型且有限（NaN/Inf 会让下游静默产出 NaN 结果）。
            items = (spec or {}).get("items", {}) or {}
            itype = items.get("type", "")
            if itype in ("number", "integer"):
                if not value and name in required:
                    problems.append({
                        "param": name, "error": "param_out_of_range",
                        "message": user_message(
                            "param_out_of_range", param=name,
                            detail="必填数字数组不能为空，请提供至少一项")})
                    continue
                bad = ""
                for i, item in enumerate(value):
                    # 复数 IQ / 软符号是 Python 侧合法载荷（JSON 无法表达，只有
                    # 内部调用会出现）。按 number 数组放行，但仍要求实虚部有限。
                    if itype == "number" and isinstance(item, complex):
                        if not (math.isfinite(item.real)
                                and math.isfinite(item.imag)):
                            bad = (f"第 {i + 1} 项实部/虚部不是有限数值"
                                   "（NaN/Inf 不允许）")
                            break
                        continue
                    if not _type_ok(itype, item):
                        bad = f"第 {i + 1} 项类型不是 {itype}（收到 {type(item).__name__}）"
                        break
                    # 整数数组不接受浮点项：下游 bytes()/索引运算会直接抛 TypeError。
                    if itype == "integer" and isinstance(item, float):
                        bad = f"第 {i + 1} 项不是整数（收到 {item}）"
                        break
                    if isinstance(item, float) and not math.isfinite(item):
                        bad = f"第 {i + 1} 项不是有限数值（NaN/Inf 不允许）"
                        break
                if bad:
                    problems.append({
                        "param": name, "error": "param_type_mismatch",
                        "message": user_message(
                            "param_type_mismatch", param=name,
                            expected=f"{itype} 数组", actual=bad)})
                    continue
            min_items = (spec or {}).get("minItems")
            max_items = (spec or {}).get("maxItems")
            if min_items is not None and len(value) < min_items:
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"至少需要 {min_items} 项，收到 {len(value)} 项")})
                continue
            if max_items is not None and len(value) > max_items:
                problems.append({
                    "param": name, "error": "param_out_of_range",
                    "message": user_message(
                        "param_out_of_range", param=name,
                        detail=f"最多允许 {max_items} 项，收到 {len(value)} 项")})
                continue
    return problems


#: 旧壳工具面写工具名字模式（安全面收口 2026-10-28）。写工具 = 会变更
#: 持久状态 / 动硬件 / 落盘 / 发起对外连接的工具，走外部确认 token
#: （AGENTS.md §3：写工具一律走人工确认；S13 起禁止模型自报 arm_manual）。
#: 判定信号：名字命中本表（fnmatch 通配）。
#: 只向"写"收紧：拿不准的一律按读处理（不给只读路径加门、不改既有行为）。
#: 边界约定：出站查询类（web_fetch_url、time_ntp_sync 等只读网络查询）与
#: 验证类执行（code_run_tests）按读处理；混读写工具（sdr_fm_preset 的
#: list/save）按写处理。
WRITE_TOOL_NAME_PATTERNS = (
    # ── SDR 调谐/连接/录制/播放/发射/落盘 ──
    "sdr_set_*", "sdr_connect*", "sdr_disconnect", "sdr_switch_*",
    "sdr_open_*", "sdr_record_*", "sdr_bookmark_add", "sdr_bookmark_goto",
    "sdr_play_*", "sdr_spill_save", "sdr_transmit_*", "sdr_aprs_send_*",
    "sdr_ai_sweep", "sdr_sweep_scan", "sdr_fm_scan", "sdr_fm_preset",
    "sdr_listen_fm", "sdr_watch_capture", "sdr_spectrum_screenshot",
    "sdr_wfm_stereo",
    # ── 卫星上行/轨道写入 ──
    "tc_uplink_transmit", "doppler_orbit_determine", "lro_track",
    # ── 电台 CAT / 云台 / VFO ──
    "radio_connect", "radio_ptt", "radio_send_*", "radio_set_*",
    "audio_record",
    "gimbal_connect", "gimbal_move", "gimbal_point", "gimbal_stop",
    "gimbal_track_*", "gimbal_rssi_sweep",
    # 2026-11-19：agent.py 的 `_register_mount_tools` 新增两个写工具
    # （`mount_slew` 注册时 write=True、`mount_abort` 同；分级见
    # WRITE_TOOL_GRADES：hard_gate / low_risk）。名字表是写判定的快照，
    # 新增写工具必须同步，否则 is_write_tool 与本表分叉（钉扎见
    # tests/test_backend_startup_cache.py::test_write_classification_unchanged）。
    "mount_slew", "mount_abort",
    "vfo_add", "vfo_remove", "vfo_select",
    # ── 状态/参数写入 ──
    "astro_set_observer", "pose_update_*", "pnt_update_source",
    "amr_add_sample", "memory_write", "switch_model", "learning_record",
    "judge_evaluate",
    # ── 子代理/工作流/调度 ──
    "subagent_create", "subagent_execute",
    "workflow_execute", "workflow_record_*", "workflow_template_create",
    "scheduler_add", "scheduler_enable", "scheduler_disable", "scheduler_tick",
    # ── 文件/版本/演进 ──
    "baseband_save", "code_modify_*", "code_git_commit", "code_rollback",
    "code_hot_reload", "file_change_track", "file_change_revert",
    "guardian_rollback", "evolution_commit", "evolution_propose",
    "evolution_rollback", "git_clone_repo",
    # ── 出图/图像合成落盘 ──
    "orbit_error_plot", "orbit_sky_plot", "sat_image_enhance",
    "satdump_compose_image", "satdump_process", "satdump_live",
    # ── 观测会话、手机取图与头显命令（显式 write=True，名字表须同步）──
    "observation_point_target", "observation_tune_and_record",
    "observation_decode_product", "sat_pass_capture",
    "phone_capture_fetch", "headset_send_command",
    # M5.2 两级指向：approve 为 hard_gate，abort 与 mount_abort 一样是
    # low_risk 安全停止；start/poll 不产生硬件写操作，不进写名表。
    "pointing_approve", "pointing_abort",
    # ── 观测档案落盘（2026-11-20 Task 164）──
    "observation_export",
    # ── AR 指向校准档案落盘（2026-11-21 Task 15.2；write=True + confirm 分级）──
    "sky_calibration_save",
    # ── 设备参数下发/对外连接 ──
    "bladerf_set_params", "hackrf_set_params", "limesdr_set_params",
    "rtlsdr_set_params", "set_ppm_correction", "doppler_tune_frequency",
    "ntrip_connect", "r2cloud_schedule",
    # ── 外部程序/GUI 副作用 ──
    "sdrsharp_make_window", "sdrangel_remotecontrol", "cubicsdr_drag_tune",
)


@lru_cache(maxsize=4096)
def _auto_write_by_name(name: str) -> bool:
    """名字 → 是否写工具。工具名是有限集合，结果进程内可复用。"""
    return any(fnmatch.fnmatchcase(name, p) for p in WRITE_TOOL_NAME_PATTERNS)


def _auto_write(name: str, parameters: Any) -> bool:
    """写工具自动判定：名字命中写模式。

    S13 起不再用 schema 里的 ``arm_manual`` 作为判定信号——模型可传参数
    不能既当"动作声明"又当"授权"。写工具资格只认名称模式（或显式 write=True）。
    ``parameters`` 保留在签名里兼容既有调用，但判定只看名字（与优化前一致）。
    """
    return _auto_write_by_name(name)


#: 写工具分级（**单一事实源**）。键 = 注册名，值 = ``(级别, 一句理由)``。
#:
#: 三个级别的模型通道语义（见 ``ToolRegistry.call_from_model``）：
#:   * ``hard_gate``：发射 / 不可逆 / 代码与系统状态改写 / 物理动作 /
#:     对外连接，必须有外部确认通道签发的有效 token；
#:   * ``confirm``：可恢复但有真实副作用（写盘、占设备、改配置），同样必须
#:     有确认记录（一次性 token）；
#:   * ``low_risk``：可随时撤销的调谐、查询型写入与本地计算，模型可直接执行。
#:
#: **未登记的写工具一律按 ``hard_gate`` 处理（fail-closed）**，新增写工具
#: 必须显式登记并写清理由，否则模型通道不会静默放行。
WRITE_TOOL_GRADE_HARD_GATE = "hard_gate"
WRITE_TOOL_GRADE_CONFIRM = "confirm"
WRITE_TOOL_GRADE_LOW_RISK = "low_risk"
WRITE_TOOL_GRADES = {
    # ── hard_gate：不可逆 / 射频发射 / 物理动作 / 代码与系统改写 ──
    "tc_uplink_transmit": (WRITE_TOOL_GRADE_HARD_GATE, "卫星上行发射，射频发出后无法撤回"),
    "radio_ptt": (WRITE_TOOL_GRADE_HARD_GATE, "直接切换电台发射状态，会实际发波"),
    "radio_send_cw": (WRITE_TOOL_GRADE_HARD_GATE, "经电台键控发射 CW，属于真实射频输出"),
    "sdr_transmit_cw": (WRITE_TOOL_GRADE_HARD_GATE, "SDR 发射连续波，属于真实射频输出"),
    "sdr_transmit_iq": (WRITE_TOOL_GRADE_HARD_GATE, "SDR 发射任意 IQ 波形，属于真实射频输出"),
    "code_modify_file": (WRITE_TOOL_GRADE_HARD_GATE, "直接改写源码文件，错误内容会立即进入下一次运行"),
    "code_modify_section": (WRITE_TOOL_GRADE_HARD_GATE, "改写源码片段，可能破坏正在运行的程序"),
    "code_git_commit": (WRITE_TOOL_GRADE_HARD_GATE, "写入版本历史，提交后难以无痕撤销"),
    "code_rollback": (WRITE_TOOL_GRADE_HARD_GATE, "回滚源码状态，覆盖当前工作内容"),
    "code_hot_reload": (WRITE_TOOL_GRADE_HARD_GATE, "运行中替换 Python 模块，可能立即令进程失效"),
    "git_clone_repo": (WRITE_TOOL_GRADE_HARD_GATE, "把外部仓库代码落进工作区，可执行内容进入本机"),
    "evolution_rollback": (WRITE_TOOL_GRADE_HARD_GATE, "回滚已应用的系统版本，直接影响运行态"),
    "file_change_revert": (WRITE_TOOL_GRADE_HARD_GATE, "回滚文件变更并覆盖现有内容"),
    "guardian_rollback": (WRITE_TOOL_GRADE_HARD_GATE, "系统级快照回滚，会替换当前实现"),
    "memory_write": (WRITE_TOOL_GRADE_HARD_GATE, "写入跨会话长期记忆，模型可借此持久影响后续行为"),
    "gimbal_move": (WRITE_TOOL_GRADE_HARD_GATE, "驱动云台/旋转器物理转动，可能损伤设备或天线"),
    "gimbal_point": (WRITE_TOOL_GRADE_HARD_GATE, "驱动天线物理指向指定方位仰角"),
    "gimbal_stop": (WRITE_TOOL_GRADE_HARD_GATE, "立即改变云台运动状态，属于物理机构控制"),
    "gimbal_track_satellite": (WRITE_TOOL_GRADE_HARD_GATE, "持续驱动云台跟踪卫星，长时间物理运动"),
    "gimbal_rssi_sweep": (WRITE_TOOL_GRADE_HARD_GATE, "带动定向天线逐方位物理扫描"),
    "mount_slew": (WRITE_TOOL_GRADE_HARD_GATE, "驱动赤道仪/望远镜物理转动，需要人工确认"),
    "pointing_approve": (WRITE_TOOL_GRADE_HARD_GATE, "批准当前 task/phase 的粗指向或精调，会驱动真实云台/赤道仪运动；token 必须绑定任务与阶段"),
    "observation_point_target": (WRITE_TOOL_GRADE_HARD_GATE, "观测会话会驱动云台物理指向，可能碰撞或损伤设备"),
    "headset_send_command": (WRITE_TOOL_GRADE_HARD_GATE, "向头显下发指向/选站/过境等命令，会改变另一设备的实际状态"),
    "ntrip_connect": (WRITE_TOOL_GRADE_HARD_GATE, "向外部 NTRIP caster 发起带凭据的网络请求"),
    "scheduler_add": (WRITE_TOOL_GRADE_HARD_GATE, "新增可自动执行工具的定时任务，等同于延迟授权"),
    "scheduler_enable": (WRITE_TOOL_GRADE_HARD_GATE, "启用定时任务后会在无人值守时自动执行工具"),
    "scheduler_tick": (WRITE_TOOL_GRADE_HARD_GATE, "立即执行所有到期任务，属于批量动作入口"),
    "subagent_execute": (WRITE_TOOL_GRADE_HARD_GATE, "子代理可多步调用工具，等同于间接执行任意动作"),
    "workflow_execute": (WRITE_TOOL_GRADE_HARD_GATE, "按工作流多步调用任意工具，授权会沿链条扩散"),
    # ── confirm：可恢复但有真实副作用 ──
    "sdr_connect": (WRITE_TOOL_GRADE_CONFIRM, "占用 SDR 设备并改变会话状态，不发射但需用户知情"),
    "sdr_connect_hardware": (WRITE_TOOL_GRADE_CONFIRM, "按 device string 占用指定硬件，不发射但需确认设备选择"),
    "radio_connect": (WRITE_TOOL_GRADE_CONFIRM, "建立电台 CAT 连接，尚未发射但会占用串口"),
    "gimbal_connect": (WRITE_TOOL_GRADE_CONFIRM, "建立云台后端连接，尚未产生物理运动"),
    "r2cloud_schedule": (WRITE_TOOL_GRADE_CONFIRM, "生成过境录制任务队列，不发射但会持续落盘"),
    "sdr_aprs_send_position": (WRITE_TOOL_GRADE_CONFIRM, "生成 APRS 发射音频并落盘，内容面向外发"),
    "sdr_record_start": (WRITE_TOOL_GRADE_CONFIRM, "开始录制会持续占用设备并写大文件"),
    "audio_record": (WRITE_TOOL_GRADE_CONFIRM, "把声卡输入录音写入 WAV 文件，会落盘且可能覆盖 out_path 同名文件，需确认输入设备与输出路径"),
    "baseband_save": (WRITE_TOOL_GRADE_CONFIRM, "把大段 IQ 落盘，需确认目标路径与容量"),
    "satdump_live": (WRITE_TOOL_GRADE_CONFIRM, "启动 SatDump 实时接收，长时间占用 SDR 并落盘"),
    "satdump_process": (WRITE_TOOL_GRADE_CONFIRM, "调用外部程序批量解码 IQ，产生大量输出文件"),
    "sdrangel_remotecontrol": (WRITE_TOOL_GRADE_CONFIRM, "向外部 SDRangel 发送远程控制命令"),
    "orbit_error_plot": (WRITE_TOOL_GRADE_CONFIRM, "PNG 落盘写操作，handler 已要求一次性 token"),
    "orbit_sky_plot": (WRITE_TOOL_GRADE_CONFIRM, "PNG 落盘写操作，handler 已要求一次性 token"),
    "observation_export": (WRITE_TOOL_GRADE_CONFIRM, "把观测档案写到磁盘，会落盘且可能覆盖同名文件，需确认目标路径"),
    "observation_tune_and_record": (WRITE_TOOL_GRADE_CONFIRM, "调谐 SDR 并有界录制 IQ/音频，会占用接收机并写文件"),
    "observation_decode_product": (WRITE_TOOL_GRADE_CONFIRM, "解码真实音频并在指定路径生成产品，可能覆盖同名文件"),
    "sat_pass_capture": (WRITE_TOOL_GRADE_CONFIRM, "执行过境捕获会调谐 SDR、跟踪多普勒并录制 IQ，需确认计划与输出目录"),
    "phone_capture_fetch": (WRITE_TOOL_GRADE_CONFIRM, "把手机相机原图取回并写入本地目录，需确认输出位置"),
    "sky_calibration_save": (WRITE_TOOL_GRADE_CONFIRM, "写入指向校准档案（可能覆盖同名文件），需确认目标路径"),
    "set_ppm_correction": (WRITE_TOOL_GRADE_CONFIRM, "把晶振频偏校准值下发设备，会影响后续频率精度"),
    "switch_model": (WRITE_TOOL_GRADE_CONFIRM, "切换当前 LLM 模型，改变后续对话行为"),
    "judge_evaluate": (WRITE_TOOL_GRADE_CONFIRM, "调用外部 LLM 评分，会产生费用并外发内容"),
    "evolution_commit": (WRITE_TOOL_GRADE_CONFIRM, "写入版本快照台账，不自动应用但会持久记录"),
    "scheduler_disable": (WRITE_TOOL_GRADE_CONFIRM, "停用既有定时任务，影响无人值守行为"),
    "subagent_create": (WRITE_TOOL_GRADE_CONFIRM, "创建可自主运行的子代理，尚未执行任务"),
    # ── low_risk：可随时撤销的调谐、本地写盘与纯计算 ──
    "sdr_set_frequency": (WRITE_TOOL_GRADE_LOW_RISK, "接收调谐可随时改回，不产生发射"),
    "sdr_set_sample_rate": (WRITE_TOOL_GRADE_LOW_RISK, "接收采样率可随时改回"),
    "sdr_set_bandwidth": (WRITE_TOOL_GRADE_LOW_RISK, "接收带宽可随时改回"),
    "sdr_set_gain": (WRITE_TOOL_GRADE_LOW_RISK, "接收增益可随时改回"),
    "sdr_set_agc": (WRITE_TOOL_GRADE_LOW_RISK, "增益策略可随时切换"),
    "sdr_set_demod": (WRITE_TOOL_GRADE_LOW_RISK, "解调模式可随时切换"),
    "sdr_set_squelch": (WRITE_TOOL_GRADE_LOW_RISK, "静噪阈值可随时调整"),
    "sdr_set_volume": (WRITE_TOOL_GRADE_LOW_RISK, "音量可随时调整"),
    "sdr_switch_device": (WRITE_TOOL_GRADE_LOW_RISK, "设备可切回，接收会话可重建"),
    "sdr_disconnect": (WRITE_TOOL_GRADE_LOW_RISK, "释放设备是幂等安全动作"),
    "mount_abort": (WRITE_TOOL_GRADE_LOW_RISK, "中止机械运动，属安全动作"),
    "pointing_abort": (WRITE_TOOL_GRADE_LOW_RISK, "中止指向会话并停止云台/赤道仪，属于安全停止；设备未确认时必须警告可能仍在运动"),
    "sdr_open_iq_file": (WRITE_TOOL_GRADE_LOW_RISK, "打开本地 IQ 文件作为回放源，不改动原文件"),
    "sdr_play_audio": (WRITE_TOOL_GRADE_LOW_RISK, "音频播放可随时停止"),
    "sdr_record_stop": (WRITE_TOOL_GRADE_LOW_RISK, "停止录制是安全收尾动作"),
    "sdr_ai_sweep": (WRITE_TOOL_GRADE_LOW_RISK, "自动扫频只改变接收调谐，可随时停止"),
    "sdr_sweep_scan": (WRITE_TOOL_GRADE_LOW_RISK, "扫频只改变接收调谐，可随时停止"),
    "sdr_fm_scan": (WRITE_TOOL_GRADE_LOW_RISK, "FM 搜台只改变接收调谐，可随时停止"),
    "sdr_listen_fm": (WRITE_TOOL_GRADE_LOW_RISK, "FM 收听可随时停止"),
    "sdr_watch_capture": (WRITE_TOOL_GRADE_LOW_RISK, "守听抓取只写可删除的本地 IQ 文件"),
    "sdr_wfm_stereo": (WRITE_TOOL_GRADE_LOW_RISK, "本地立体声解码输出 WAV，可删除"),
    "sdr_spectrum_screenshot": (WRITE_TOOL_GRADE_LOW_RISK, "频谱截图只写本地 PNG"),
    "sdr_spill_save": (WRITE_TOOL_GRADE_LOW_RISK, "把长文本转存到本地临时目录"),
    "sdr_fm_preset": (WRITE_TOOL_GRADE_LOW_RISK, "列出/保存 FM 预设，保存内容可覆盖"),
    "sdr_bookmark_add": (WRITE_TOOL_GRADE_LOW_RISK, "保存用户书签，可删除或覆盖"),
    "sdr_bookmark_goto": (WRITE_TOOL_GRADE_LOW_RISK, "跳到书签只是可恢复的接收调谐"),
    "vfo_add": (WRITE_TOOL_GRADE_LOW_RISK, "新增监听频率预设，可删除"),
    "vfo_remove": (WRITE_TOOL_GRADE_LOW_RISK, "删除监听频率预设，可重新添加"),
    "vfo_select": (WRITE_TOOL_GRADE_LOW_RISK, "切换预设只是可恢复的接收调谐"),
    "radio_set_frequency": (WRITE_TOOL_GRADE_LOW_RISK, "电台接收调谐可随时改回"),
    "radio_set_mode": (WRITE_TOOL_GRADE_LOW_RISK, "电台解调模式可随时改回"),
    "astro_set_observer": (WRITE_TOOL_GRADE_LOW_RISK, "观测站坐标是可重新写入的配置"),
    "pnt_update_source": (WRITE_TOOL_GRADE_LOW_RISK, "喂入定位源数据只是重算融合，可覆盖"),
    "pose_update_gps": (WRITE_TOOL_GRADE_LOW_RISK, "喂入 GNSS 位姿数据可被下一次更新覆盖"),
    "pose_update_imu": (WRITE_TOOL_GRADE_LOW_RISK, "喂入 IMU 位姿数据可被下一次更新覆盖"),
    "amr_add_sample": (WRITE_TOOL_GRADE_LOW_RISK, "追加训练样本，可删除或重建数据集"),
    "learning_record": (WRITE_TOOL_GRADE_LOW_RISK, "记录学习经验，仅追加可清理的本地数据"),
    "file_change_track": (WRITE_TOOL_GRADE_LOW_RISK, "只记录变更审计，不改动文件内容"),
    "evolution_propose": (WRITE_TOOL_GRADE_LOW_RISK, "只记录改进建议，不改写运行时"),
    "workflow_record_start": (WRITE_TOOL_GRADE_LOW_RISK, "开始录制宏，只影响本地录制缓冲"),
    "workflow_record_stop": (WRITE_TOOL_GRADE_LOW_RISK, "停止录制宏，安全收尾"),
    "workflow_template_create": (WRITE_TOOL_GRADE_LOW_RISK, "从录制生成模板文件，可删除"),
    "doppler_tune_frequency": (WRITE_TOOL_GRADE_LOW_RISK, "多普勒补偿只是接收调谐，可随时改回"),
    "doppler_orbit_determine": (WRITE_TOOL_GRADE_LOW_RISK, "定轨只做数值计算，不改动硬件"),
    "lro_track": (WRITE_TOOL_GRADE_LOW_RISK, "轨道位置预测与画图，无发射或设备动作"),
    "sat_image_enhance": (WRITE_TOOL_GRADE_LOW_RISK, "本地图像增强，输出文件可删除"),
    "satdump_compose_image": (WRITE_TOOL_GRADE_LOW_RISK, "本地合成云图 PNG，可删除"),
    "bladerf_set_params": (WRITE_TOOL_GRADE_LOW_RISK, "只计算并返回可下发的增益档，不直接动设备"),
    "hackrf_set_params": (WRITE_TOOL_GRADE_LOW_RISK, "只计算并返回可下发的增益档，不直接动设备"),
    "limesdr_set_params": (WRITE_TOOL_GRADE_LOW_RISK, "只计算并返回可下发的增益档，不直接动设备"),
    "rtlsdr_set_params": (WRITE_TOOL_GRADE_LOW_RISK, "只计算并返回可下发的增益档，不直接动设备"),
    "cubicsdr_drag_tune": (WRITE_TOOL_GRADE_LOW_RISK, "只计算拖拽调谐步进，不改动设备"),
    "sdrsharp_make_window": (WRITE_TOOL_GRADE_LOW_RISK, "只计算 FFT 窗函数系数"),
}


def write_tool_grade(tool_name: str) -> str:
    """写工具分级；**未登记 = ``hard_gate``（fail-closed）**。"""
    entry = WRITE_TOOL_GRADES.get(str(tool_name))
    return entry[0] if entry else WRITE_TOOL_GRADE_HARD_GATE


def write_tool_grade_reason(tool_name: str) -> str:
    """该写工具分级的一句理由；未登记给出 fail-closed 理由。"""
    entry = WRITE_TOOL_GRADES.get(str(tool_name))
    return entry[1] if entry else "未登记分级的写工具按 hard_gate 处理（fail-closed）"


#: 兼容视图：既有文档/回归把「硬门」当名字模式集合引用。这里由分级表派生，
#: 不是第二份事实源；新增 hard_gate 只需改 ``WRITE_TOOL_GRADES``。
MODEL_HARD_GATE_PATTERNS = tuple(sorted(
    name for name, (grade, _reason) in WRITE_TOOL_GRADES.items()
    if grade == WRITE_TOOL_GRADE_HARD_GATE))


@lru_cache(maxsize=4096)
def _model_hard_gate(name: str) -> bool:
    """``name`` 是否为 hard_gate 写工具（派生视图，仍不依赖模型自报）。"""
    return any(fnmatch.fnmatchcase(name, p)
               for p in MODEL_HARD_GATE_PATTERNS)


#: 超长工具结果的全文落盘目录。
#:
#: 与 ``sdr_spill_save`` 共用 ``~/.mbdsdr/spill``：模型看到截断提示后，可以
#: 直接用 ``sdr_spill_read`` 按行读回全文；MCP 面另有
#: ``core/mcp_server.TOOL_RESULT_SPILL_DIR``（``~/.mbdsdr/tool_results``，
#: 面向 JSON 信封），两者不是同一通道，不要合并。
TOOL_OUTPUT_SPILL_DIR = "~/.mbdsdr/spill"


def _spill_tool_output(tool_name: str, text: str):
    """把超长工具结果全文落盘，返回 ``(path, locator, error)``。

    成功时 ``error`` 为空串、``locator`` 可直接喂给 ``sdr_spill_read``；
    失败时 ``path``/``locator`` 为 None，``error`` 带异常类型与消息——
    调用方必须把失败原因写进返回内容，不能悄悄只给截断结果。
    """
    safe = "".join(c for c in tool_name
                   if c.isalnum() or c in "-_.")[:60] or "tool"
    spill_dir = os.path.expanduser(TOOL_OUTPUT_SPILL_DIR)
    try:
        os.makedirs(spill_dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
        locator = f"{safe}_{stamp}"
        path = os.path.join(spill_dir, locator + ".txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path, locator, ""
    except OSError as e:
        return None, None, f"{type(e).__name__}: {e}"


class ToolRegistry:
    """
    工具注册表。

    管理所有可用工具，包括：
    - MCP 硬件工具（通过 MCP 客户端调用 ai-sdr Mini）
    - 内置 AI 工具（上下文查询、模型切换、配置管理等）
    - 自进化工具（沙箱执行、代码修改等）
    """

    def __init__(self, tool_output_max_chars: int = 4000,
                 default_timeout_s: Optional[float] = None,
                 hooks: Optional[HookManager] = None,
                 hook_commands: Optional[HookCommandRunner] = None,
                 guard_source: str = "agent_inproc"):
        self.tools: Dict[str, Dict[str, Any]] = {}  # name -> {definition, handler, available, category}
        self.tool_output_max_chars = tool_output_max_chars
        # 工具执行超时（秒）。None/<=0 = 不设超时，handler 在调用线程内联执行
        # （与历史行为逐字节一致，绝不把 Qt/主线程 handler 甩到后台线程）。
        # 设正数后：handler 在 daemon 线程内跑，join 超时即返回结构化 tool_timeout。
        # 面向"硬件/MCP 无响应挂死主循环"这一真实靶（见记忆：rtl_tcp 断连、设备挂起）。
        self.default_timeout_s = default_timeout_s
        self.call_log: List[ToolCallLog] = []
        self.max_log_entries = 200
        self._mcp_client = None  # MCP 客户端引用（运行时设置）
        # 工具调用守卫：PRE（可否决）/ RESULT（观测）事件，与 MCP 面同一份
        # 判据。默认自建 HookManager + HookCommandRunner（后者懒读
        # ~/.mbdsdr/hooks.json），可按需注入以便共用观测面。
        self.hooks = hooks if hooks is not None else HookManager()
        self.hook_commands = (hook_commands if hook_commands is not None
                              else HookCommandRunner())
        self.guard_source = guard_source
        # 留痕必须落盘：只发进程内事件等于没留痕（没有观测者，磁盘上什么都
        # 没有）。这里按 MBDSDR_AUDIT_LOG 自动挂审计观测者，落点与 MCP 面
        # 相同（~/.mbdsdr/audit.jsonl）；未设环境变量则不挂（测试/CI 无副作用）。
        # 挂在注册表而不是某个 UI 入口：任何 ``ToolRegistry()`` 调用方（含天气
        # 面板）自动获得留痕，不会因为漏接而静默丢记录。
        self.audit_log = attach_audit_log(self.hooks)
        # Sprint 5：并发执行（parallel_safe 工具走 ThreadPoolExecutor）时，多
        # worker 会同时 _log_call 写 call_log——append 虽 GIL 原子，但「超长即
        # 重切片赋值」是读改写复合操作，裸跑会丢条目/瞬态不一致。用锁串行化这一
        # 段共享写。handler 自身的线程安全由 register(parallel_safe=True) 背书。
        self._call_log_lock = threading.Lock()

    def _run_handler_with_timeout(self, handler: Callable, args: Dict[str, Any],
                                  timeout_s: float):
        """在 daemon 线程内跑 handler，最多等 timeout_s 秒。

        返回 ``(ok, value_or_exc, timed_out)``：
        - timed_out=True：线程仍活着；Python 不能强杀线程，此处只保证主循环
          不再被挂死的 handler 卡住，handler 侧应配合 cancel_event 尽快自行退出。
        - ok=False：value_or_exc 是 handler 抛出的异常，交调用方按既有异常路径处理。
        - ok=True：value_or_exc 是 handler 返回值。
        """
        import threading
        box: Dict[str, Any] = {}

        def _run():
            try:
                box["value"] = handler(args)
            except BaseException as e:  # noqa: BLE001 - 跨线程转交，主线程再判类型
                box["exc"] = e

        t = threading.Thread(target=_run, name="tool-handler", daemon=True)
        t.start()
        t.join(timeout_s)
        if t.is_alive():
            return None, None, True
        if "exc" in box:
            return False, box["exc"], False
        return True, box.get("value"), False

    # ── 工具注册 ────────────────────────────────────────

    def register(
        self,
        name: str,
        description: str,
        parameters: Dict[str, Any],
        handler: Callable,
        category: str = "general",
        available: bool = True,
        write: Optional[bool] = None,
        description_i18n: Optional[Dict[str, str]] = None,
        timeout_s: Optional[float] = None,
        parallel_safe: bool = False,
    ):
        """注册一个工具。

        write：写工具标记（走外部确认 token 门）。None = 自动判定
        （名字命中写模式）
        :data:`WRITE_TOOL_NAME_PATTERNS`）；显式 True/False 覆盖判定。
        description_i18n：可选 {语言码: 译文} 内联目录；``list_tools``
        /``get_tool_definitions`` 传 language 时优先于 description。
        timeout_s：该工具的执行超时（秒），覆盖 registry 级 default_timeout_s。
        None = 用 default_timeout_s；显式 <=0 = 关闭超时（内联执行）。
        parallel_safe：该工具是否可与同轮其它工具**并发执行**（Sprint 5）。
        默认 **False**（opt-in，对齐 timeout_s 的零回归默认）：仅当一轮内
        tool_calls>1 且**全部**标记 parallel_safe 且未取消时，agent 才走
        ThreadPoolExecutor 并发（保序回收）；否则一律串行（既有行为）。
        只应给「无共享硬件/无全局副作用」的工具置 True——纯计算或独立子进程
        类（satdump/minimodem/rtklib/dsdcc 等 I/O 密集外部进程）；SDR 硬件类
        工具单一设备非线程安全，必须保持 False。
        """
        definition = {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": parameters,
            },
        }
        if write is None:
            write = _auto_write(name, parameters)
        self.tools[name] = {
            "definition": definition,
            "handler": handler,
            "available": available,
            "category": category,
            "write": bool(write),
            "description_i18n": dict(description_i18n) if description_i18n else {},
            "timeout_s": timeout_s,
            "parallel_safe": bool(parallel_safe),
        }

    def is_write_tool(self, name: str) -> bool:
        """该注册名是否写工具（未注册返回 False）。"""
        tool = self.tools.get(name)
        return bool(tool.get("write")) if tool else False

    def is_parallel_safe(self, name: str) -> bool:
        """该注册名是否可与同轮其它工具并发执行（未注册返回 False）。

        Sprint 5：agent 工具循环据此决定串行/并发。默认 False（串行），
        仅显式 register(parallel_safe=True) 的工具才可并发。
        """
        tool = self.tools.get(name)
        return bool(tool.get("parallel_safe")) if tool else False

    def register_mcp_tools(self, mcp_tools: List[Dict[str, Any]], mcp_call_handler: Callable):
        """
        批量注册 MCP 工具。

        mcp_tools: MCP 工具列表（从 list_tools 获取）
        mcp_call_handler: 调用 MCP 工具的函数 (tool_name, args) -> result
        """
        for tool in mcp_tools:
            name = tool.get("name", "")
            if not name:
                continue
            description = tool.get("description", f"MCP 工具: {name}")
            parameters = tool.get("inputSchema", tool.get("parameters", {"type": "object", "properties": {}}))

            def make_handler(tool_name):
                def handler(args):
                    return mcp_call_handler(tool_name, args)
                return handler

            self.register(
                name=name,
                description=description,
                parameters=parameters,
                handler=make_handler(name),
                category="mcp",
                available=True,
            )

    def unregister(self, name: str):
        """注销工具。"""
        self.tools.pop(name, None)

    def set_available(self, name: str, available: bool):
        """设置工具可用性（设备未插时设为 False）。"""
        if name in self.tools:
            self.tools[name]["available"] = available

    # ── 工具发现 ────────────────────────────────────────

    @staticmethod
    def _description_for(name: str, tool: Dict[str, Any],
                         language: Optional[str]) -> str:
        """解析工具描述语言：文件目录 > 内联 description_i18n > 原文。"""
        base = tool["definition"]["function"]["description"]
        if not language:
            return base
        from .i18n import load_catalog
        catalog = load_catalog(language)
        key = f"tool.{name}.description"
        if key in catalog:
            return catalog[key]
        return tool.get("description_i18n", {}).get(language, base)

    def list_tools(self, include_unavailable: bool = False,
                   language: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        列出所有可用工具（用于 list_tools 工具和模型工具发现）。

        language：传入语言码（如 "en"）时按目录/内联译文覆盖描述；
        None 保持原行为。
        """
        result = []
        for name, tool in self.tools.items():
            if not tool["available"] and not include_unavailable:
                continue
            fn = tool["definition"]["function"]
            result.append({
                "name": name,
                "description": self._description_for(name, tool, language),
                "parameters": fn.get("parameters", {
                    "type": "object", "properties": {},
                }),
                "category": tool["category"],
                "available": tool["available"],
            })
        return result

    def get_tool_definitions(self, include_unavailable: bool = False,
                             language: Optional[str] = None) -> List[Dict[str, Any]]:
        """获取 OpenAI function calling 格式的工具定义列表。

        language：覆盖描述（浅拷贝 definition，不改注册态）；None 原样返回。
        """
        definitions = []
        for name, tool in self.tools.items():
            if not tool["available"] and not include_unavailable:
                continue
            if not language:
                definitions.append(tool["definition"])
                continue
            fn = tool["definition"]["function"]
            definitions.append({
                "type": "function",
                "function": {
                    "name": fn["name"],
                    "description": self._description_for(name, tool, language),
                    "parameters": fn.get("parameters", {
                        "type": "object", "properties": {},
                    }),
                },
            })
        return definitions

    def get_tool_names(self) -> List[str]:
        """获取所有工具名称。"""
        return list(self.tools.keys())

    def has_tool(self, name: str) -> bool:
        """检查工具是否存在且可用。"""
        resolved = name if name in self.tools else self._resolve_tool_name(name)
        return resolved in self.tools and self.tools[resolved]["available"]

    def resolve_tool_name(self, tool_name: str) -> str:
        """解析工具名到注册名（公开入口，供安全门按真名判定 write/规则）。"""
        return self._resolve_tool_name(tool_name)

    def _resolve_tool_name(self, tool_name: str) -> str:
        """工具名自动解析：兼容短名（spectrum_analyze）和全名（sdr_spectrum_analyze）。

        工作流定义和弱模型可能用短名，这里按优先级尝试各种前缀映射，
        找到第一个在工具注册表中存在的名字。
        """
        if tool_name in self.tools:
            return tool_name

        # 按优先级尝试的候选名
        candidates = []

        # 1. 直接加 sdr_ 前缀
        candidates.append(f"sdr_{tool_name}")

        # 2. spectrum_xxx → sdr_spectrum_xxx
        if tool_name.startswith("spectrum_"):
            candidates.append(f"sdr_{tool_name}")

        # 3. pointing_xxx → sdr_satellite_xxx
        if tool_name.startswith("pointing_"):
            candidates.append(f"sdr_satellite_{tool_name[9:]}")

        # 4. set_xxx → sdr_set_xxx
        if tool_name.startswith("set_"):
            candidates.append(f"sdr_{tool_name}")

        # 5. record_xxx → sdr_record_xxx
        if tool_name.startswith("record_"):
            candidates.append(f"sdr_{tool_name}")

        # 6. xxx_decode → sdr_decode_xxx
        if tool_name.endswith("_decode"):
            base = tool_name[:-7]  # 去掉 _decode
            candidates.append(f"sdr_decode_{base}")

        # 7. identify_xxx → sdr_identify_xxx
        if tool_name.startswith("identify_"):
            candidates.append(f"sdr_{tool_name}")

        # 8. spectrum_center_offset → sdr_measure_signal
        if tool_name == "spectrum_center_offset":
            candidates.append("sdr_measure_signal")

        # 返回第一个存在的候选名
        for cand in candidates:
            if cand in self.tools:
                return cand

        return tool_name  # 都找不到，返回原名（call 会报 tool_not_found）

    # ── 工具调用 ────────────────────────────────────────

    def call(self, tool_name: str, args: Dict[str, Any] = None,
             *, trigger: str = TRIGGER_USER) -> ToolResult:
        """
        调用工具（进程内唯一执行入口）。

        trigger 标注触发者：``model``（模型/子代理/由模型发起的工作流）或
        ``user``（用户直接点按 / 命令行）。两者都会发 PRE 与 RESULT 事件；
        只有 ``model`` 会取 PRE 否决并跑外部命令 hooks——用户自己的操作
        不该被模型侧守卫拦掉。

        处理：
        - 工具不存在
        - 工具不可用（设备未插）
        - 参数错误
        - 调用异常
        - 输出过大截断
        """
        start_time = time.time()
        # 只有显式 None 表示无参数；False/[]/"" 是错误的参数形态，不能借
        # `or {}` 冒充空对象并执行无必填参数的工具。
        if args is None:
            args = {}

        # 工具名自动解析：兼容短名（spectrum_analyze）和全名（sdr_spectrum_analyze）
        # 工作流定义里用的是短名，这里自动映射到工具注册表的全名
        if tool_name not in self.tools:
            tool_name = self._resolve_tool_name(tool_name)

        # 检查工具是否存在
        if tool_name not in self.tools:
            available = self.get_tool_names()
            result = ToolResult(
                success=False,
                content=user_message(
                    "tool_not_found", tool=tool_name,
                    available=", ".join(available[:10])
                    + ("..." if len(available) > 10 else "")),
                tool_name=tool_name,
                args=args,
                error="tool_not_found",
                next_step=error_suggestion("tool_not_found"),
            )
            self._log_call(result)
            return result

        tool = self.tools[tool_name]

        # 检查工具是否可用
        if not tool["available"]:
            result = ToolResult(
                success=False,
                content=user_message("tool_unavailable", tool=tool_name),
                tool_name=tool_name,
                args=args,
                error="tool_unavailable",
                next_step=error_suggestion("tool_unavailable"),
            )
            self._log_call(result)
            return result

        # 参数形态校验（P7.2）：非对象参数无法做别名/必填/范围检查，直接拒绝
        if not isinstance(args, dict):
            result = ToolResult(
                success=False,
                content=user_message("invalid_arguments_type", tool=tool_name,
                                     actual=type(args).__name__),
                tool_name=tool_name,
                args={},
                error="invalid_arguments_type",
                next_step=error_suggestion("invalid_arguments_type"),
            )
            self._log_call(result)
            return result

        # 参数别名归一化：弱模型可能传 path/freq/gain 等别名，自动映射到标准参数名
        # 仅当标准键不存在时才映射，不覆盖已有值
        # 关键：必须按"目标工具 schema 实际声明的键"来映射，否则会把工具本来就接受的
        # 标准名（如 meteor 工具的 satellite、workflow_execute 的 workflow_name）
        # 错误改名为另一个工具才用的 satellite_name/name，导致模型传对了反而报缺参。
        _PARAM_ALIASES = {
            "path": "file_path", "freq": "frequency_hz", "frequency": "frequency_hz",
            "samplerate": "sample_rate_hz", "sample_rate": "sample_rate_hz",
            "bw": "bandwidth_hz", "bandwidth": "bandwidth_hz",
            "gain": "gain_db", "input_file": "input_path",
            "sat": "satellite_name", "satellite": "satellite_name",
            "lat": "latitude", "lon": "longitude",
            "agc_enabled": "enabled", "agc": "enabled",
            "task_name": "name", "template_name": "name",
            "workflow_name": "name",
            "task_description": "description", "template_description": "description",
            "workflow_description": "description", "subagent_type": "type",
            "task": "goal", "input": "goal", "prompt": "goal",
        }
        tool_def = tool.get("definition", {}).get("function", {})
        _prop_keys = set(tool_def.get("parameters", {}).get("properties", {}).keys())
        if isinstance(args, dict):
            for _alias, _std in _PARAM_ALIASES.items():
                # 仅当：模型传了别名、没传标准名、且该工具确实声明标准名、且未声明别名本身时才映射
                if (_alias in args and _std not in args
                        and _std in _prop_keys and _alias not in _prop_keys):
                    args[_std] = args.pop(_alias)

        # required 参数预校验：缺失时返回明确错误，不让 handler 抛 KeyError
        required_params = tool_def.get("parameters", {}).get("required", [])
        if required_params and isinstance(args, dict):
            missing = [p for p in required_params if p not in args or args[p] is None]
            if missing:
                param_descs = tool_def.get("parameters", {}).get("properties", {})
                hints = []
                for p in missing:
                    desc = param_descs.get(p, {}).get("description", "")
                    ptype = param_descs.get(p, {}).get("type", "any")
                    hints.append(f"{p}({ptype}){': ' + desc if desc else ''}")
                result = ToolResult(
                    success=False,
                    content=user_message(
                        "missing_required_params", tool=tool_name,
                        missing=", ".join(missing), hints="; ".join(hints)),
                    tool_name=tool_name,
                    args=args,
                    error="missing_required_params",
                    next_step=error_suggestion("missing_required_params"),
                )
                self._log_call(result)
                return result

        # 参数类型/范围/枚举校验（P7.2）：不合格一律不执行 handler，如实报错，
        # 且不进入重试（重试同一个坏参数只会空转）。数字字符串在此就地转数字。
        problems = validate_arguments(tool_def.get("parameters", {}) or {}, args)
        if problems:
            first = problems[0]
            detail = "\n".join("- " + p["message"] for p in problems[:5])
            # 空数组是最常见的模型失误；补上工具用途，用户才知道该给什么规模的数据
            # （例如 HD Radio 需要 744 kHz 基带 IQ，工具描述里写明了）。
            if (isinstance(args, dict) and args.get(first.get("param")) == []
                    and tool_def.get("description")):
                detail += f"\n（该工具：{tool_def['description']}）"
            result = ToolResult(
                success=False,
                content=user_message(
                    "invalid_arguments", tool=tool_name, detail="\n" + detail),
                tool_name=tool_name,
                args=args,
                error=first["error"],
                next_step=error_suggestion(first["error"]),
            )
            self._log_call(result)
            return result

        # ── 工具调用守卫（与 MCP 面共用判据）：PRE 可否决 ─────────────
        # 放在参数校验之后、handler 之前：缺工具/不可用/坏参数的既有错误
        # 语义保持不变，否决只拦真正要执行的调用；否决后 handler 不被调用。
        veto = emit_pre_tool_use(
            self.hooks, self.hook_commands, tool_name, args,
            is_write=bool(tool.get("write")),
            trigger=trigger, source=self.guard_source)
        if veto is not None:
            reason = str(veto.get("reason") or "hook_denied")
            result = ToolResult(
                success=False,
                content=(f"工具「{tool_name}」的调用被 Hooks 否决（{reason}），"
                         "未执行。如需继续，请调整或关闭对应 hook 后重试。"),
                tool_name=tool_name,
                args=args,
                error="hook_vetoed",
                next_step=("检查 agent.pre_tool_use 的进程内钩子与 "
                           "~/.mbdsdr/hooks.json 规则。"),
                data={"ok": False, "gated": True, "outcome": "vetoed",
                      "veto_reason": reason,
                      "trigger": normalize_trigger(trigger)},
            )
            self._log_call(result)
            return result

        # 调用 handler（可选超时：默认内联执行，设了 timeout 才甩到 daemon 线程）
        try:
            handler = tool["handler"]
            _timeout_s = tool.get("timeout_s")
            if _timeout_s is None:
                _timeout_s = self.default_timeout_s
            if _timeout_s and _timeout_s > 0:
                _ok, _val, _timed_out = self._run_handler_with_timeout(
                    handler, args, float(_timeout_s))
                if _timed_out:
                    result = ToolResult(
                        success=False,
                        content=user_message(
                            "tool_timeout", tool=tool_name, timeout_s=_timeout_s),
                        tool_name=tool_name,
                        args=args,
                        error="tool_timeout",
                        error_code="tool_timeout",
                        timed_out=True,
                        next_step=error_suggestion("tool_timeout"),
                    )
                    result.latency_ms = round((time.time() - start_time) * 1000, 1)
                    emit_tool_result(self.hooks, tool_name, result,
                                     trigger=trigger, source=self.guard_source)
                    self._log_call(result)
                    return result
                if not _ok:
                    raise _val  # handler 异常：交下方 except 走既有结构化路径
                raw_result = _val
            else:
                raw_result = handler(args)

            # 统一处理返回值
            if isinstance(raw_result, ToolResult):
                result = raw_result
                result.tool_name = tool_name
                result.args = args
                # 通用载荷提升：一批工具只把载荷写在 content（JSON 文本），
                # 模型需自行解析文本才能拿到结果。这里统一提升：
                # content 是 JSON 对象/数组且 data 为空时，自动填进 data。
                if not result.data and isinstance(result.content, str):
                    _txt = result.content.strip()
                    if _txt[:1] in "{[":
                        try:
                            _parsed = json.loads(_txt)
                        except Exception as exc:
                            # 文本像 JSON 但解析失败 → data 保持为空（不造假结构化结果）
                            logger.debug("tool_registry content 形似 JSON 但解析失败: %s", exc)
                            _parsed = None
                        if isinstance(_parsed, (dict, list)):
                            result.data = _parsed
            elif isinstance(raw_result, dict):
                # 产出端收口：dict 只带 ok（MCP / UI 动作口径）时按 ok 定成败，
                # 不能默认 True——否则 success=True + {"ok": false} 会流到下游，
                # 逼着展示层再用正文文本猜一遍。
                if "success" in raw_result:
                    _ok_flag = bool(raw_result["success"])
                elif "ok" in raw_result:
                    _ok_flag = bool(raw_result["ok"])
                else:
                    _ok_flag = True
                result = ToolResult(
                    success=_ok_flag,
                    content=raw_result.get("content", json.dumps(raw_result, ensure_ascii=False)),
                    tool_name=tool_name,
                    args=args,
                    data=raw_result,
                    # handler 可在 dict 里带 error / next_step 给模型恢复指引（DSH 模式）
                    error=str(raw_result.get("error", "") or ""),
                    error_code=str(raw_result.get("error_code")
                                   or raw_result.get("code") or ""),
                    timed_out=bool(raw_result.get("timed_out", False)),
                    next_step=str(raw_result.get("next_step", "") or ""),
                )
            elif isinstance(raw_result, str):
                # 契约：handler 以"错误:"开头即为失败信号（仓内 50+ 处统一用此契约）。
                # 不能包装成 success=True：否则模型（与人）会把失败读成成功。
                _is_err = raw_result.lstrip().startswith(("\u9519\u8bef:", "\u9519\u8bef\uff1a"))
                result = ToolResult(
                    success=not _is_err,
                    content=raw_result,
                    tool_name=tool_name,
                    args=args,
                    error=("handler_error" if _is_err else ""),
                )
            else:
                result = ToolResult(
                    success=True,
                    content=str(raw_result),
                    tool_name=tool_name,
                    args=args,
                )

        except Exception as e:
            result = ToolResult(
                success=False,
                content=exception_message(tool_name, e, context="工具调用"),
                tool_name=tool_name,
                args=args,
                error=exception_code(e),
                error_code=exception_code(e),
                next_step=error_suggestion("exception"),
            )

        # 诚实语义兜底：仓内约定 handler 以"错误:"开头即为失败信号。
        # 无论 handler 怎么包装（裸字符串 / dict / 显式 ToolResult），统一在此判定，
        # 避免"失败被读成成功"。
        _txt = result.content if isinstance(result.content, str) else ""
        if result.success and _txt.lstrip().startswith(("错误:", "错误：")):
            result.success = False
            result.error = result.error or "handler_error"

        # P14 共享校验：失败必须结构化。handler 只回了失败正文却没给码时，
        # 统一补一个稳定码——否则审计/模型只能看到「失败」却无法按码判断原因。
        if not result.success and not result.error:
            result.error = "handler_error"
        # 码只认 ASCII 结构化标识（如 device_busy / exception:ValueError）；
        # 面向用户的中文 error 文案不得被当成重试判据。
        if not result.success and not result.error_code:
            _err = str(result.error or "")
            if _err and all(c.isascii() and (c.isalnum() or c in "_:-")
                            for c in _err):
                result.error_code = _err

        # 失败但没有可见文本时，用 error 兜底（模型侧不能只看到空串）
        if not result.success and not (result.content or "").strip():
            ctx = f"工具 '{tool_name}' 调用"
            if result.error:
                ctx += f"（返回码 {result.error}）"
            result.content = user_message("missing_error_detail", context=ctx)

        # P13 回归锁：成功但 content 与 data 全空 = 静默空结果，必须降级为失败并给原因码。
        # 模型看到一个"成功"的空白结果会当成已执行，这是最难排查的一类假绿。
        if result.success and not (result.content or "").strip() and not result.data:
            result.success = False
            result.error = "empty_result_without_reason"
            result.content = user_message(
                "empty_result_without_reason", tool=tool_name)
            result.content += f"（reason_code={result.error}）"
            result.next_step = error_suggestion("empty_result_without_reason")

        result.latency_ms = round((time.time() - start_time) * 1000, 1)

        # 输出裁剪（借鉴 DeepSeek harness tool-result-pruner：head/tail 保留，
        # 只砍中间）。频谱/扫频数据头部常有表头、尾部常有结论，纯从头切会丢结论。
        # 全文同时落盘并给出 locator（DSH spill 机制）：只截断不落盘时，模型
        # 想追问被砍掉的中间段就只能重跑一遍工具。
        if len(result.content) > self.tool_output_max_chars:
            original_len = len(result.content)
            full_text = result.content
            head = int(self.tool_output_max_chars * 0.6)
            tail = self.tool_output_max_chars - head
            result.content = (
                full_text[:head]
                + f"\n...[中间 {original_len - head - tail} 字符已裁剪]...\n"
                + full_text[-tail:]
            )
            spill_path, locator, spill_error = _spill_tool_output(
                tool_name, full_text)
            if spill_path:
                result.content += (
                    f"\n[全文 {original_len} 字符已落盘，locator={locator}；"
                    f"可用 sdr_spill_read 按行读回：{spill_path}]")
            else:
                result.content += (
                    f"\n[全文落盘失败（{spill_error}），以上仅为头尾保留内容]")
            result.truncated = True

        emit_tool_result(self.hooks, tool_name, result,
                         trigger=trigger, source=self.guard_source)
        self._log_call(result)
        return result

    def call_from_model(self, tool_call: Dict[str, Any]) -> ToolResult:
        """
        从模型的 tool_calls 格式调用工具。

        tool_call 格式：
        {
            "id": "call_xxx",
            "type": "function",
            "function": {"name": "xxx", "arguments": "{...}"}
        }
        """
        fn = tool_call.get("function", {})
        name = fn.get("name", "")
        args_str = fn.get("arguments", "{}")
        if not isinstance(args_str, (dict, str, bytes, bytearray)):
            result = ToolResult(
                success=False,
                content=user_message(
                    "invalid_arguments_type", tool=name,
                    actual=type(args_str).__name__),
                tool_name=name,
                args={},
                error="invalid_arguments_type",
                next_step=error_suggestion("invalid_arguments_type"),
            )
            self._log_call(result)
            return result
        if isinstance(args_str, dict):
            args = args_str
        else:
            try:
                args = json.loads(args_str)
            except (json.JSONDecodeError, UnicodeDecodeError):
                # 尝试修复（只有整段能解析成对象才算修复成功）
                try:
                    fixed = (str(args_str).replace("'", '"')
                             .replace("True", "true").replace("False", "false")
                             .replace("None", "null"))
                    fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
                    args = json.loads(fixed)
                except Exception:
                    # P7.2：非法 JSON 绝不把原文塞给 handler 执行（此前会变成
                    # {"_raw": ...}，无必填参数的工具就会被悄悄执行）。
                    preview = str(args_str)[:200]
                    result = ToolResult(
                        success=False,
                        content=user_message(
                            "invalid_json_arguments", tool=name, preview=preview),
                        tool_name=name,
                        args={},
                        error="invalid_json_arguments",
                        next_step=error_suggestion("invalid_json_arguments"),
                    )
                    self._log_call(result)
                    return result
            if not isinstance(args, dict):
                result = ToolResult(
                    success=False,
                    content=user_message(
                        "invalid_arguments_type", tool=name,
                        actual=type(args).__name__),
                    tool_name=name,
                    args={},
                    error="invalid_arguments_type",
                    next_step=error_suggestion("invalid_arguments_type"),
                )
                self._log_call(result)
                return result

        # ── 模型通道分级门（Task 35：写工具全量分级）──────────────
        # 单一事实源是 ``WRITE_TOOL_GRADES``（未登记 = hard_gate，fail-closed）；
        # 授权判定仍由 ``tx_guard`` 负责：allowed-once + 动作摘要绑定。
        # 模型自报 ``arm_manual`` 不参与判定。未授权 → 返回 gated 信封，
        # **不执行** handler；已授权 → 把 decision 放进上下文，handler 内部
        # 再 resolve 时命中上下文，不会二次消费一次性 token。
        if self.is_write_tool(name):
            grade = write_tool_grade(name)
            if grade == WRITE_TOOL_GRADE_LOW_RISK:
                return self.call(name, args, trigger=TRIGGER_MODEL)
            try:
                from .tx_guard import (GATE_PARAMS,
                                       resolve_write_authorization,
                                       tx_authorization)
                decision = resolve_write_authorization(
                    name, args, source="model")
            except Exception as e:      # 门本身坏了 → fail-closed，不放行
                result = ToolResult(
                    success=False,
                    content=(f"「{name}」需要人工授权，但授权检查失败：{e}。"
                             "为安全起见本次不执行。"),
                    tool_name=name, args=args,
                    error="manual_gate_required",
                    next_step="先修好 tx_guard 与审计落盘，再重试该写操作。",
                    data={"gated": True, "reason": "gate_error", "grade": grade},
                )
                self._log_call(result)
                return result
            if not decision.allowed:
                what = ("发射/不可逆/物理动作类操作"
                        if grade == WRITE_TOOL_GRADE_HARD_GATE
                        else "会改动设备/配置/磁盘的写操作")
                result = ToolResult(
                    success=False,
                    content=(
                        f"「{name}」是{what}，需要用户在本机确认通道授权"
                        f"（{decision.code}: {decision.reason}）。"
                        "模型无法自行获得或伪造授权。"),
                    tool_name=name, args=args,
                    error="manual_gate_required",
                    next_step=("请用户确认后再试；只读查询（get_/list_/状态类）"
                               "不需要授权，可先做那些。"),
                    data={"gated": True, "reason": decision.code,
                          "grade": grade},
                )
                self._log_call(result)
                return result
            # 门参数只承载授权，不下发 handler、也不进调用日志（防 token 泄漏）。
            call_args = ({k: v for k, v in args.items()
                          if k not in GATE_PARAMS}
                         if isinstance(args, dict) else args)
            with tx_authorization(decision):
                return self.call(name, call_args, trigger=TRIGGER_MODEL)

        return self.call(name, args, trigger=TRIGGER_MODEL)

    # ── 调用日志 ────────────────────────────────────────

    def _log_call(self, result: ToolResult):
        """记录工具调用日志（并发安全：Sprint 5 并行执行时多 worker 同时写）。"""
        log = ToolCallLog(
            timestamp=time.time(),
            tool_name=result.tool_name,
            args=result.args,
            success=result.success,
            latency_ms=result.latency_ms,
            error=result.error,
            content_preview=result.content[:200],
        )
        with self._call_log_lock:
            self.call_log.append(log)
            if len(self.call_log) > self.max_log_entries:
                self.call_log = self.call_log[-self.max_log_entries:]

    def get_call_log(self, limit: int = 20, tool_name: str = None) -> List[Dict[str, Any]]:
        """获取工具调用日志。"""
        logs = self.call_log
        if tool_name:
            logs = [l for l in logs if l.tool_name == tool_name]
        return [
            {
                "time": time.strftime("%H:%M:%S", time.localtime(l.timestamp)),
                "tool": l.tool_name,
                "success": l.success,
                "latency_ms": l.latency_ms,
                "error": l.error,
                "preview": l.content_preview,
            }
            for l in reversed(logs[-limit:])
        ]

    def get_stats(self) -> Dict[str, Any]:
        """获取工具调用统计。"""
        total = len(self.call_log)
        success = sum(1 for l in self.call_log if l.success)
        failed = total - success
        by_tool = {}
        for l in self.call_log:
            if l.tool_name not in by_tool:
                by_tool[l.tool_name] = {"total": 0, "success": 0, "failed": 0, "total_latency": 0}
            by_tool[l.tool_name]["total"] += 1
            if l.success:
                by_tool[l.tool_name]["success"] += 1
            else:
                by_tool[l.tool_name]["failed"] += 1
            by_tool[l.tool_name]["total_latency"] += l.latency_ms

        for t in by_tool.values():
            t["avg_latency_ms"] = round(t["total_latency"] / max(1, t["total"]), 1)
            del t["total_latency"]

        return {
            "total_calls": total,
            "successful": success,
            "failed": failed,
            "success_rate": round(success / max(1, total), 4),
            "registered_tools": len(self.tools),
            "available_tools": sum(1 for t in self.tools.values() if t["available"]),
            "by_tool": by_tool,
        }

    # ── 内置工具注册 ────────────────────────────────────

    def register_builtin_tools(self, agent_ref=None):
        """
        注册内置 AI 工具（上下文查询、模型管理、配置管理等）。
        agent_ref: Agent 引用（用于访问 context_manager, model_manager 等）。
        """
        # list_tools: 工具发现（可选 language 参数控制描述语言）
        self.register(
            name="list_tools",
            description="列出所有可用工具。AI 连接后应先调用此工具发现可用能力。",
            parameters={
                "type": "object",
                "properties": {
                    "language": {
                        "type": "string",
                        "description": "可选描述语言码（如 en）；缺省原文。",
                    },
                },
                "required": [],
            },
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(
                    self.list_tools(language=args.get("language") or None),
                    ensure_ascii=False, indent=2),
                data={"tools": self.list_tools(
                    language=args.get("language") or None)},
            ),
            category="meta",
        )

        # context_status: 上下文状态查询
        if agent_ref:
            self.register(
                name="context_status",
                description="查询当前上下文状态：token 用量、剩余空间、消息数、压缩次数、epoch。",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=lambda args: ToolResult(
                    success=True,
                    content=agent_ref.context_manager.get_status_text(),
                    data=agent_ref.context_manager.get_stats().to_dict(),
                ),
                category="meta",
            )

            # model_status: 模型状态查询
            self.register(
                name="model_status",
                description="查询当前模型状态：当前模型、API 配置、调用统计、可用模型列表。",
                parameters={"type": "object", "properties": {}, "required": []},
                handler=lambda args: ToolResult(
                    success=True,
                    content=agent_ref.model_manager.get_status_text(),
                    data=agent_ref.model_manager.get_status(),
                ),
                category="meta",
            )

            # list_models: 模型列表查询
            self.register(
                name="list_models",
                description="查询所有可用模型列表。可用于切换模型前查看选项。",
                parameters={"type": "object", "properties": {
                    "refresh": {"type": "boolean", "description": "是否强制从 API 刷新"}
                }, "required": []},
                handler=lambda args: ToolResult(
                    success=True,
                    content=json.dumps(
                        agent_ref.model_manager.fetch_models(force_refresh=args.get("refresh", False)),
                        ensure_ascii=False, indent=2, default=lambda o: o.to_dict()
                    ),
                    data={"models": agent_ref.model_manager.list_models()},
                ),
                category="meta",
            )

            # switch_model: 模型切换
            self.register(
                name="switch_model",
                description="切换当前使用的 LLM 模型。",
                parameters={"type": "object", "properties": {
                    "model": {"type": "string", "description": "模型 ID，如 Qwen/Qwen2.5-7B-Instruct"}
                }, "required": ["model"]},
                handler=lambda args: ToolResult(
                    success=True,
                    content=f"模型切换: {agent_ref.model_manager.switch_model(args['model'])[1]}",
                ),
                category="meta",
            )

            # tool_log: 工具调用日志
            self.register(
                name="tool_log",
                description="查看最近的工具调用日志，用于调试和审计。",
                parameters={"type": "object", "properties": {
                    "limit": {"type": "integer", "description": "返回条数，默认 10"},
                    "tool_name": {"type": "string", "description": "过滤指定工具"}
                }, "required": []},
                handler=lambda args: ToolResult(
                    success=True,
                    content=json.dumps(self.get_call_log(
                        limit=args.get("limit", 10),
                        tool_name=args.get("tool_name"),
                    ), ensure_ascii=False, indent=2),
                ),
                category="meta",
            )

            # ── Codec2 / FreeDV voice codec tools ──────────────────
            self.register(
                name="codec2_encode",
                description="Codec2 1600bps 语音编码：将 8kHz 音频采样压缩为比特流。",
                parameters={"type": "object", "properties": {
                    "audio": {"type": "array", "items": {"type": "number"}, "description": "8kHz 音频采样数组"}
                }, "required": ["audio"]},
                handler=lambda args: self._codec2_encode_handler(args),
                category="voice",
            )
            self.register(
                name="codec2_decode",
                description="Codec2 1600bps 语音解码：将比特流恢复为 8kHz 音频采样。",
                parameters={"type": "object", "properties": {
                    "bits": {"type": "array", "items": {"type": "integer"}, "description": "编码比特数组"}
                }, "required": ["bits"]},
                handler=lambda args: self._codec2_decode_handler(args),
                category="voice",
            )
            self.register(
                name="freedv_modulate",
                description="FreeDV 调制：将比特流调制为音频信号（700D OFDM 或 1600 DBPSK）。",
                parameters={"type": "object", "properties": {
                    "bits": {"type": "array", "items": {"type": "integer"}, "description": "输入比特"},
                    "mode": {"type": "string", "description": "模式: 700D 或 1600", "default": "700D"}
                }, "required": ["bits"]},
                handler=lambda args: self._freedv_modulate_handler(args),
                category="voice",
            )
            self.register(
                name="freedv_demodulate",
                description="FreeDV 解调：将音频信号解调为比特流。",
                parameters={"type": "object", "properties": {
                    "signal": {"type": "array", "items": {"type": "number"}, "description": "音频采样"},
                    "mode": {"type": "string", "description": "模式: 700D 或 1600", "default": "700D"}
                }, "required": ["signal"]},
                handler=lambda args: self._freedv_demodulate_handler(args),
                category="voice",
            )

            # ── HD Radio (NRSC-5) 工具 ──────────────────────────────
            self.register(
                name="hdradio_ofdm_demod",
                description="HD Radio (NRSC-5) OFDM 解调：将 744kHz 基带 IQ 解调为 QPSK 比特流。参考 nrsc5 ofdm/sync。",
                parameters={"type": "object", "properties": {
                    "iq": {"type": "array", "items": {"type": "number"}, "description": "复 IQ 采样（实部/虚部交替）"}
                }, "required": ["iq"]},
                handler=lambda args: self._hdradio_ofdm_demod_handler(args),
                category="broadcast",
            )
            self.register(
                name="hdradio_frame_parse",
                description="HD Radio 帧解析：从 HDLC 字节流提取 PSD 节目名/标题，校验 FCS16。",
                parameters={"type": "object", "properties": {
                    "data": {"type": "array", "items": {"type": "integer"}, "description": "帧字节（0-255）"}
                }, "required": ["data"]},
                handler=lambda args: self._hdradio_frame_parse_handler(args),
                category="broadcast",
            )
            self.register(
                name="hdradio_decode_iq",
                description="HD Radio 完整 IQ 接收（744 kHz 基带）：粗+细同步 → OFDM/QPSK 解调 → 比特流（HDC 音频为骨架）。",
                parameters={"type": "object", "properties": {
                    "iq": {"type": "array", "items": {"type": "number"}, "description": "复 IQ 采样"}
                }, "required": ["iq"]},
                handler=lambda args: self._hdradio_decode_iq_handler(args),
                category="broadcast",
            )

        # ── SDRangel 风格 DSP 引擎工具（依据公开 DSP 方法实现）──
        self.register_sdrangel_tools()

        # ── GNU Radio 风格 DSP 块工具（依据公开标准/教材 DSP 实现）──
        # 实际实现见 mbdsdr_ai/gnuradio_blocks.py
        self.register_gnuradio_blocks_tools()

        # ── librtlsdr 硬件参数查询工具（依据公开 API/数据手册）──
        self.register_rtlsdr_params_tools()

        # ── SGP4 轨道预测工具（依据 Spacetrack Report #3 公开标准）──
        self.register_gpredict_tools()

        # ── 卫星图像投影/伪彩色/LRPT 工具（依据公开卫星图像标准实现）──
        # 实际实现见 mbdsdr_ai/satdump_adapter.py
        self.register_satdump_tools()

        # ── minimodem 风格 FSK 调制解调工具（依据公开 FSK/Audio-ShiftKey 标准）──
        self.register_minimodem_tools()

        # ── GOES LRIT/HRIT 帧解析工具（依据 GOES HRIT/LRIT 公开标准实现）──
        # 实际实现见 mbdsdr_ai/goes_lrit.py
        self.register_goeslrit_tools()

        # ── GK-2A LRIT 全管道（IQ→解调→FEC→帧→图像→PNG）──
        # 实际实现见 mbdsdr_ai/gk2a_lrit.py
        self.register_gk2a_tools()

        # ── 风云 FY-4 LRIT/HRIT + FY-3 HRPT 接收管道 ──
        # 实际实现见 mbdsdr_ai/fengyun_sat.py
        self.register_fengyun_tools()

        # ── 气象卫星图像处理链（中值/CLAHE/白平衡/Kuwahara/几何校正/RGB）──
        # 实际实现见 mbdsdr_ai/sat_image_processing.py
        self.register_sat_image_tools()

        # ── 深空追迹多普勒定轨（EKF+RLS, LRO参考轨道）──
        # 实际实现见 mbdsdr_ai/orbit_determination.py
        self.register_orbit_determination_tools()

        # ── SSDV/CCSDS 接收链健壮性工具（AFC/PLL/notch/resync，Python 独有，无设备）──
        self.register_ssdv_rx_tools()

        # ── 差分编解码积木（DBPSK/DQPSK 预编码与相位模糊消除）──
        # 实际实现见 mbdsdr_ai/fec.py
        self.register_fec_tools()

        # ── P0 能力面：卫星参数库/帧布局配置 + GPS 导航电文/PVT ──
        # 实际实现见 mbdsdr_ai/sat_profile.py、mbdsdr_ai/gps_nav.py
        self.register_p0_capability_tools()

        # ── P1 能力面：盲参数估计（调制识别/符号率/滚降系数）──
        # 实际实现见 mbdsdr_ai/blind_param_est.py
        self.register_p1_capability_tools()

    def register_p1_capability_tools(self):
        """注册 P1 能力积木（盲参数估计：调制识别/符号率/滚降系数）。"""
        try:
            from . import blind_param_est as BPE
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("blind_param_est 不可用: %s", e)
            return
        BPE.register_tool_registry(self)
        try:
            from . import cma_equalizer as CMA
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("cma_equalizer 不可用: %s", e)
            return
        CMA.register_tool_registry(self)
        try:
            from . import gps_bit_sync as GBS
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("gps_bit_sync 不可用: %s", e)
            return
        GBS.register_tool_registry(self)
        try:
            from . import orbit_perturbation as OP
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("orbit_perturbation 不可用: %s", e)
            return
        OP.register_tool_registry(self)
        try:
            from . import frame_layout_tool as FLT
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("frame_layout_tool 不可用: %s", e)
            return
        FLT.register_tool_registry(self)
        try:
            from . import golden_regression as GR
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("golden_regression 不可用: %s", e)
            return
        GR.register_tool_registry(self)
        try:
            from . import df_amplitude as DFA
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("df_amplitude 不可用: %s", e)
            return
        DFA.register_tool_registry(self)
        try:
            from . import interference_eval as IE
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("interference_eval 不可用: %s", e)
            return
        IE.register_tool_registry(self)
        try:
            from . import fhss_dehop as FH
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("fhss_dehop 不可用: %s", e)
            return
        FH.register_tool_registry(self)

    def register_p0_capability_tools(self):
        """注册 P0 能力积木（算法进工具、皮进配置）。

        sat_profile：卫星参数库（freq/symrate/coding 全在 data/*.json，
        代码零硬编码卫星数值）；gps_nav：GPS LNAV 电文解码/星历解算/PVT。
        """
        try:
            from . import sat_profile as SP
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("sat_profile 不可用: %s", e)
            return
        SP.register_tool_registry(self)
        try:
            from . import gps_nav as GN
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("gps_nav 不可用: %s", e)
            return
        GN.register_tool_registry(self)
        try:
            from . import df_position as DF
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("df_position 不可用: %s", e)
            return
        DF.register_tool_registry(self)
        try:
            from . import tc_uplink as TC
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("tc_uplink 不可用: %s", e)
            return
        TC.register_tool_registry(self)
        try:
            from . import verify_chain as VC
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("verify_chain 不可用: %s", e)
            return
        VC.register_tool_registry(self)
        try:
            from . import bch_codecs as BCH
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("bch_codecs 不可用: %s", e)
            return
        BCH.register_tool_registry(self)

    def register_fec_tools(self):
        """注册差分编解码积木工具（fec.DifferentialEncoder 的薄包装）。

        仅注册：DSP 实现全在 fec.py（实现级往返测试在根 tests/test_fec.py），
        本方法不复制任何数学。与 sync_tools 的 costas_track 构成配对积木
        （PSK 相干锁定的 n×π 相位模糊用差分解码消除）。
        """
        try:
            from . import fec
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("fec 不可用: %s", e)
            return

        fec.register_tool_registry(self)

    def register_goeslrit_tools(self):
        """注册 GOES LRIT/HRIT 帧解析工具（依据 GOES HRIT/LRIT 公开标准独立实现）。

        goestools 上游仅作技术参考与致谢，本仓未包含其源代码：
          - 帧同步/解扰、VCDU→文件、LRIT 文件头结构等公开标准做法
        """
        try:
            from . import goes_lrit as GL
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("goes_lrit 不可用: %s", e)
            return

        GL.register_tool_registry(self)

    def register_gk2a_tools(self):
        """注册 GK-2A LRIT 全管道接收工具（IQ→解调→FEC→帧同步→图像→PNG）。

        实现依据（GK-2A LRIT 公开格式；SatDump 仅作技术参考，本仓未包含其源代码）：
          - GK-2A 专用分段头
          - 图像压缩类型（JPEG2000，合成测试用无压缩直通）
          - 段拼接规则
        物理层依据：DVB-S2 物理层 + Viterbi(2,7) + RS 编解码公开标准
        """
        try:
            from . import gk2a_lrit as GK
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("gk2a_lrit 不可用: %s", e)
            return
        GK.register_tool_registry(self)

    def register_fengyun_tools(self):
        """注册风云 FY-4 LRIT/HRIT + FY-3 HRPT 接收管道工具。

        实现依据（FY-4 LRIT/HRIT 公开格式；SatDump 仅作技术参考，本仓未包含其源代码）：
          - FY-4 专用 ImageInformationRecord
          - 段拼接规则
          - DVB-S2 物理层参数（90k/120k/1M sym/s）
        FY-3 HRPT：依据 NOAA HRPT 公开标准（见 satdump_adapter.HRPTDecoder）
        """
        try:
            from . import fengyun_sat as FY
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("fengyun_sat 不可用: %s", e)
            return
        FY.register_tool_registry(self)
        self.register_interferometry_tools()
        self.register_gps_ca_tools()

    def register_gps_ca_tools(self):
        """注册 GPS 扩频伪随机序列与码相关捕获工具（材料 learnSDR lesson21-23）。"""
        try:
            from . import gps_ca as GCA
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("gps_ca 不可用: %s", e)
            return
        GCA.register_tool_registry(self)

    def register_interferometry_tools(self):
        """注册射电干涉测量工具（双站互相关测向 + 角分辨率/可见度）。

        依据材料《通信对抗材料包》射电干涉讲义：几何时延 τ = D·sinθ/c、
        双路相关得可见度 I·cos(2πf·D·sinθ/c)、分辨率 θ_res ≈ λ/D。
        """
        try:
            from . import interferometry as IFM
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("interferometry 不可用: %s", e)
            return
        IFM.register_tool_registry(self)

    def register_ssdv_rx_tools(self):
        """注册 Python 侧 SSDV/CCSDS 接收链健壮性工具（无设备，吃 complex64 IQ 文件）。

        能力全在 Python 链（ssdv_phy / ccsds_ssdv）：分段 AFC、二阶 PLL、CW 对消、
        多缓冲重同步、软判决 Viterbi。真机频率/符号率由参数传入，代码零硬编码；
        无 IQ/纯噪声诚实返回空结果（不 mock）。
        """
        def _decode(args):
            import numpy as np
            from .ccsds_ssdv import ccsds_iq_to_result
            path = args.get("iq_path", "")
            if not path:
                return ToolResult(success=False,
                                  content="需提供 complex64 IQ 文件路径 iq_path")
            try:
                iq = np.fromfile(path, dtype=np.complex64)
            except OSError as e:
                return ToolResult(success=False, content=f"读 IQ 失败: {e}")
            if iq.size == 0:
                return ToolResult(success=False, content="IQ 为空（诚实空态，不伪造出图）")
            r = ccsds_iq_to_result(
                iq, float(args.get("sample_rate_hz", 48000.0)),
                float(args.get("symrate_hz", 4800.0)),
                frame_bits=int(args.get("frame_bits", 8172)),
                f_offset=float(args.get("tone_offset_hz", 0.0)),
                timing=args.get("timing", "gardner"),
                afc=bool(args.get("afc", False)),
                notch_cw=bool(args.get("notch_cw", False)),
                resync=bool(args.get("resync", False)),
                pll=bool(args.get("pll", False)),
                soft=bool(args.get("soft", False)),
                asm_tol=int(args.get("asm_tol", 0)),
            )
            return ToolResult(
                success=r.n_asm_frames > 0,
                content=(f"asm={r.n_asm_frames} rs={r.rs_nerrors} "
                         f"mcu={r.received_mcus}/{r.mcu_count} "
                         f"jpeg={len(r.jpeg)}B"),
                data={"asm": r.n_asm_frames, "rs_nerrors": r.rs_nerrors,
                      "mcu": r.received_mcus, "mcu_tot": r.mcu_count,
                      "jpeg_bytes": len(r.jpeg)},
            )

        self.register(
            name="ssdv_ccsds_decode",
            description=("对 complex64 IQ 文件跑 CCSDS/BPSK→Viterbi→RS→SSDV 全链解码。"
                         "开关：afc(分段多普勒跟踪)/pll(二阶精相位)/notch_cw(窄带干扰)/"
                         "resync(遮挡后重同步)/timing(coarse|gardner)。无设备，纯文件离线。"),
            parameters={"type": "object", "properties": {
                "iq_path": {"type": "string", "description": "complex64 IQ 文件路径"},
                "sample_rate_hz": {"type": "number"}, "symrate_hz": {"type": "number"},
                "frame_bits": {"type": "integer"}, "tone_offset_hz": {"type": "number"},
                "timing": {"type": "string", "enum": ["coarse", "gardner"]},
                "afc": {"type": "boolean"}, "pll": {"type": "boolean"},
                "notch_cw": {"type": "boolean"}, "resync": {"type": "boolean"},
                "soft": {"type": "boolean", "description": "软判决 Viterbi"},
                "asm_tol": {"type": "integer", "description": "ASM hamming 容忍 bit"},
            }, "required": ["iq_path"]},
            handler=_decode, category="ssdv_rx",
        )

    def register_sat_image_tools(self):
        """注册气象卫星图像处理链工具（中值/CLAHE/白平衡/Kuwahara/几何校正/RGB）。

        实现依据（通用图像处理与全圆盘投影公开方法；SatDump 仅作技术参考，
        本仓未包含其源代码）。
        """
        try:
            from . import sat_image_processing as SIP
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("sat_image_processing 不可用: %s", e)
            return
        SIP.register_tool_registry(self)

    def register_orbit_determination_tools(self):
        """注册深空追迹多普勒定轨工具（EKF+RLS, LRO参考轨道）。

        来源: 课件Demo算法（read_data/select_observations/calibrate_observation_time/
        propagate_ecef_state_and_stm/pseudorange_rate_and_jacobian/reference_epoch_rls_update）
        开源参考: gpredict sgp_obs.c:126, RTKLIB rtkcmn.c filter_()
        """
        try:
            from . import orbit_determination as OD
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("orbit_determination 不可用: %s", e)
            return
        OD.register_tool_registry(self)

    def register_minimodem_tools(self):
        """注册通用软件 FSK 调制解调工具（依据公开 FSK / Bell 103/202 / ITA-2 标准实现）。

        实现依据（minimodem 仅作技术参考与致谢，本仓未包含其源代码）：
          - FSK 调制 / FFT-bin 判决解调
          - FSK 帧结构
          - Bell 103/202 频率预设（公开电话调制解调器标准）
          - 8N1 UART 数据位
          - ITA-2 Baudot 字母/数字换档（公开电传打字标准）
        """
        self.register(
            name="fsk_modulate",
            description="FSK 调制：把 0/1 比特流调制成单声道音频。"
                        "默认 Bell 103 (300bps, mark=1270/space=1070Hz)；baud>=400 自动 Bell 202。",
            parameters={"type": "object", "properties": {
                "bits": {"type": "array", "items": {"type": "integer"}, "description": "0/1 比特"},
                "baud": {"type": "number", "description": "比特率 bps", "default": 300},
                "mark_freq": {"type": "number", "description": "mark 频率 Hz（可选，默认按 Bell 预设）"},
                "space_freq": {"type": "number", "description": "space 频率 Hz（可选）"},
                "sample_rate": {"type": "number", "description": "采样率 Hz", "default": 48000}
            }, "required": ["bits"]},
            handler=lambda args: self._fsk_modulate_handler(args),
            category="digital_modes",
        )
        self.register(
            name="fsk_demodulate",
            description="FSK 解调：把单声道音频解回 0/1 比特流与置信度（FFT-bin 幅度判决）。",
            parameters={"type": "object", "properties": {
                "samples": {"type": "array", "items": {"type": "number"}, "description": "音频采样"},
                "baud": {"type": "number", "description": "比特率 bps", "default": 300},
                "mark_freq": {"type": "number", "description": "mark 频率 Hz（可选）"},
                "space_freq": {"type": "number", "description": "space 频率 Hz（可选）"},
                "n_bits": {"type": "integer", "description": "期望比特数（可选）"},
                "sample_rate": {"type": "number", "description": "采样率 Hz", "default": 48000}
            }, "required": ["samples"]},
            handler=lambda args: self._fsk_demodulate_handler(args),
            category="digital_modes",
        )
        self.register(
            name="baudot_encode",
            description="Baudot/ITA-2 (RTTY) 字符串编码为 5bit 字序列，自动处理字母/数字换档。",
            parameters={"type": "object", "properties": {
                "text": {"type": "string", "description": "输入文本"}
            }, "required": ["text"]},
            handler=lambda args: self._baudot_encode_handler(args),
            category="digital_modes",
        )
        self.register(
            name="baudot_decode",
            description="Baudot/ITA-2 (RTTY) 5bit 字序列解码为字符串，自动处理字母/数字换档。",
            parameters={"type": "object", "properties": {
                "words": {"type": "array", "items": {"type": "integer"}, "description": "5bit 字序列"}
            }, "required": ["words"]},
            handler=lambda args: self._baudot_decode_handler(args),
            category="digital_modes",
        )
        self.register(
            name="minimodem_decode_audio",
            description="minimodem 完整收音频：FSK 解调后按帧还原文本（codec=ascii 用 8N1 UART，baudot 用 5bit ITA-2）。",
            parameters={"type": "object", "properties": {
                "samples": {"type": "array", "items": {"type": "number"}, "description": "音频采样"},
                "baud": {"type": "number", "description": "比特率 bps", "default": 300},
                "codec": {"type": "string", "description": "ascii 或 baudot", "default": "ascii"},
                "sample_rate": {"type": "number", "description": "采样率 Hz", "default": 48000}
            }, "required": ["samples"]},
            handler=lambda args: self._minimodem_decode_audio_handler(args),
            category="digital_modes",
        )

    def _fsk_modulate_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .minimodem_adapter import fsk_modulate
        bits = list(args.get("bits", []))
        audio = fsk_modulate(
            bits,
            baud=args.get("baud", 300),
            mark_freq=args.get("mark_freq"),
            space_freq=args.get("space_freq"),
            sample_rate=args.get("sample_rate", 48000),
        )
        return ToolResult(
            success=True,
            content=f"FSK 调制: {len(bits)} bits → {len(audio)} 采样 "
                    f"(baud={args.get('baud', 300)})",
            data={"audio": audio, "n_samples": len(audio)},
        )

    def _fsk_demodulate_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .minimodem_adapter import fsk_demodulate
        samples, err = numeric_array(args, "samples")
        if err:
            return ToolResult(success=False, content=f"错误: {err}")
        res = fsk_demodulate(
            samples,
            baud=args.get("baud", 300),
            mark_freq=args.get("mark_freq"),
            space_freq=args.get("space_freq"),
            n_bits=args.get("n_bits"),
            sample_rate=args.get("sample_rate", 48000),
        )
        return ToolResult(
            success=True,
            content=f"FSK 解调: {len(res['bits'])} bits (conf={res['confidence']:.2f}) "
                    f"mark={res['mark_freq']:.0f}Hz space={res['space_freq']:.0f}Hz",
            data=res,
        )

    def _baudot_encode_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .minimodem_adapter import baudot_encode
        words = baudot_encode(args.get("text", ""))
        return ToolResult(
            success=True,
            content=f"Baudot 编码: '{args.get('text','')}' → {len(words)} 个 5bit 字",
            data={"words": words, "n_words": len(words)},
        )

    def _baudot_decode_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .minimodem_adapter import baudot_decode
        text = baudot_decode(list(args.get("words", [])))
        return ToolResult(
            success=True,
            content=f"Baudot 解码: '{text}'",
            data={"text": text},
        )

    def _minimodem_decode_audio_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .minimodem_adapter import minimodem_decode_audio
        samples, err = numeric_array(args, "samples")
        if err:
            return ToolResult(success=False, content=f"错误: {err}")
        res = minimodem_decode_audio(
            samples,
            baud=args.get("baud", 300),
            sample_rate=args.get("sample_rate", 48000),
            codec=args.get("codec", "ascii"),
        )
        return ToolResult(
            success=True,
            content=f"minimodem 解码: \"{res['text']}\" (conf={res['confidence']:.2f})",
            data=res,
        )

    def register_satdump_tools(self):
        """注册卫星图像投影/伪彩色工具（依据公开卫星图像处理标准实现）。

        来源: github.com/altillimity/SatDump
          * 投影: src-core/projection/raytrace/common/normal_line.cpp
                  + src-core/common/geodetic/euler_raytrace.cpp
          * 图像: src-core/image/
          * LRPT: plugins/meteor_support/meteor/module_meteor_lrpt_decoder.cpp
        """
        try:
            from . import satdump_adapter as SA
            import numpy as np
        except Exception as e:  # pragma: no cover
            logger = __import__("logging").getLogger(__name__)
            logger.warning("satdump_adapter 不可用: %s", e)
            return

        def _sat_project_image_handler(args):
            # 参数校验：sat_pos_km / sat_vel_km_s 必须是长度>=3 的数组，pixel_x 必须是有限数
            try:
                sat_pos = np.asarray(args["sat_pos_km"], dtype=float)
                sat_vel = np.asarray(args["sat_vel_km_s"], dtype=float)
                pixel_x = float(args["pixel_x"])
            except (KeyError, ValueError, TypeError) as e:
                return ToolResult(
                    success=False,
                    content=f"参数错误：sat_pos_km/sat_vel_km_s 必须为长度>=3 的数值数组，"
                            f"pixel_x 必须为数字。原始错误: {e}",
                )
            if sat_pos.size < 3 or sat_vel.size < 3:
                return ToolResult(
                    success=False,
                    content=f"参数错误：sat_pos_km 与 sat_vel_km_s 必须各含至少 3 个元素 "
                            f"[x,y,z]，当前 sat_pos={sat_pos.size}, sat_vel={sat_vel.size}",
                )
            if not np.isfinite(pixel_x):
                return ToolResult(
                    success=False,
                    content=f"参数错误：pixel_x 必须为有限数，当前 {pixel_x}",
                )
            try:
                result = SA.MapProjector.project_pixel(
                    sat_pos, sat_vel, pixel_x,
                    int(args.get("image_width", SA.LRPT_IMAGE_WIDTH)),
                    float(args.get("scan_angle_deg", SA.LRPT_SCAN_ANGLE_DEG)),
                )
            except Exception as e:  # noqa: BLE001
                # 投影失败：正文已带原因与排查提示，日志补同一份
                logger.debug("tool_registry 像素投影计算失败: %s", clean_exc(e))
                return ToolResult(
                    success=False,
                    content=f"投影计算失败: {type(e).__name__}: {e}。请检查卫星位置/速度是否有效。",
                )
            return ToolResult(
                success=True,
                content=json.dumps(result, ensure_ascii=False),
                data=result,
            )

        self.register(
            name="sat_project_image",
            description=(
                "SatDump 真实投影：给定卫星 ECEF 位置(km)与速度(km/s)、像元列号、"
                "扫描角，把扫描像元追踪到 WGS84 椭球面，返回 (lat, lon)。"
                "来源: SatDump euler_raytrace.cpp + normal_line.cpp。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "sat_pos_km": {"type": "array", "items": {"type": "number"},
                                   "description": "卫星 ECEF 位置 [x,y,z] (km)"},
                    "sat_vel_km_s": {"type": "array", "items": {"type": "number"},
                                     "description": "卫星 ECEF 速度 [x,y,z] (km/s)"},
                    "pixel_x": {"type": "number", "description": "像元列号"},
                    "image_width": {"type": "integer", "description": "扫描行像元数",
                                    "default": SA.LRPT_IMAGE_WIDTH},
                    "scan_angle_deg": {"type": "number", "description": "整行扫描角(度)",
                                       "default": SA.LRPT_SCAN_ANGLE_DEG},
                },
                "required": ["sat_pos_km", "sat_vel_km_s", "pixel_x"],
            },
            handler=_sat_project_image_handler,
            category="satellite",
        )

        # sat_compose_falsecolor: 多通道 -> 伪彩色图
        self.register(
            name="sat_compose_falsecolor",
            description=(
                "SatDump 风格伪彩色合成：可见光/近红外/红外三通道辐射数据 -> "
                "HxWx3 uint8 图像（红外通道反转增强云顶）。"
                "来源: SatDump src-core/image 假彩色 LUT。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "ch_vis": {"type": "array", "items": {"type": "number"},
                               "description": "可见光通道扁平数组"},
                    "ch_swir": {"type": "array", "items": {"type": "number"}},
                    "ch_ir": {"type": "array", "items": {"type": "number"}},
                    "height": {"type": "integer"},
                    "width": {"type": "integer"},
                },
                "required": ["ch_vis", "ch_swir", "ch_ir", "height", "width"],
            },
            handler=lambda args: self._sat_compose_falsecolor_handler(args),
            category="satellite",
        )

        # lrpt_decode_full: LRPT QPSK 软符号 -> CADU
        self.register(
            name="lrpt_decode_full",
            description=(
                "METEOR LRPT 72k QPSK 解码链：软符号 -> Viterbi(CCSDS R=1/2 K=7, "
                "多項式 {79,109}) -> 找 0x1dcf fc1d 同步 -> 1024B CADU。"
                "来源: SatDump module_meteor_lrpt_decoder.cpp + viterbi27.h:8。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "iq": {"type": "array", "items": {"type": "number"},
                           "description": "复软符号序列（实部 I, 虚部 Q）"},
                },
                "required": ["iq"],
            },
            handler=lambda args: ToolResult(
                success=True,
                content="decoded",
                data={"cadus": len(SA.LRPTDecoder().decode_cadu(
                    np.asarray(args["iq"], dtype=complex))),
                      "symbol_rate": SA.LRPT_SYMBOL_RATE},
            ),
            category="satellite",
        )

    def _sat_compose_falsecolor_handler(self, args: Dict[str, Any]) -> "ToolResult":
        import numpy as np
        from . import satdump_adapter as SA
        channels = {}
        for key in ("ch_vis", "ch_swir", "ch_ir"):
            values, err = numeric_array(args, key, allow_empty=True)
            if err:
                return ToolResult(success=False, content=f"错误: {err}")
            channels[key] = values
        try:
            height = int(args["height"])
            width = int(args["width"])
        except (KeyError, TypeError, ValueError):
            return ToolResult(success=False,
                              content="错误: 参数 height/width 需为整数（图像行/列数）")
        if height <= 0 or width <= 0:
            return ToolResult(success=False,
                              content=f"错误: 参数 height/width 需为正整数，"
                                      f"收到 {height}x{width}")
        for key, values in channels.items():
            if len(values) != height * width:
                return ToolResult(
                    success=False,
                    content=f"错误: 参数 {key} 长度 {len(values)} 与 "
                            f"height×width={height}×{width}={height * width} 不匹配，"
                            f"请按行优先展平通道数据",
                )
        shape = list(SA.SatImageProcessor.false_color_ir(
            np.asarray(channels["ch_vis"], float).reshape(height, width),
            np.asarray(channels["ch_swir"], float).reshape(height, width),
            np.asarray(channels["ch_ir"], float).reshape(height, width),
        ).shape)
        return ToolResult(success=True, content="false-color image composed",
                          data={"shape": shape})

    def register_gpredict_tools(self):
        """注册卫星轨道预测工具（依据 SGP4/Spacetrack Report #3 公开标准实现）。

        实际实现见 mbdsdr_ai/gpredict_adapter.py（SGP4 算法依据 Spacetrack Report #3 公开标准）
          - tle_parse          sgp_in.c:110-230  Convert_Satellite_Data
          - sgp4_propagate     sgp4sdp4.c:22-269 SGP4 近地传播
          - sat_pass_predict   sgp_obs.c:86-140 站心方位/仰角 + AOS/LOS 扫描
          - doppler_calc       sgp_obs.c:126 range_rate -> f_obs=f_src(1-v_r/c)
        """
        import json as _json
        try:
            from mbdsdr_ai import gpredict_adapter as GAD
        except Exception as exc:
            # 拉不到 gpredict 适配器 → 本检查项直接不产出（GAD=None 走下方 return）
            logger.debug("tool_registry gpredict_adapter 导入失败（跳过该检查）: %s", exc)
            GAD = None
        if GAD is None:
            return

        def _g(result):
            return ToolResult(success=True,
                              content=_json.dumps(result, ensure_ascii=False, indent=2),
                              data=result)

        def _g_call(fn, *fn_args, **fn_kwargs):
            """调 gpredict adapter 并把输入/校验类 ValueError 转诚实失败。

            adapter 对畸形入参（TLE 校验和失败、坐标缺失等）raise ValueError，
            此前直接逃逸出 handler 被 registry 兜底成「调用失败: ValueError: ...」
            （原始英文异常泄漏给模型）。此处按仓内「错误:即失败」契约接住。
            """
            try:
                return _g(fn(*fn_args, **fn_kwargs))
            except ValueError as e:
                return ToolResult(success=False,
                                  content=f"错误: {e}。请检查参数格式后重试。")

        self.register(
            name="tle_parse",
            description="解析两行根数(TLE)：校验和验证 + 提取倾角/RAAN/偏心率/近地点幅角/平近点角/平均运动/BSTAR。"
                        "输入卫星名+TLE两行。来源 gpredict sgp_in.c。",
            parameters={"type": "object", "properties": {
                "name": {"type": "string", "description": "卫星名"},
                "line1": {"type": "string", "description": "TLE 第1行"},
                "line2": {"type": "string", "description": "TLE 第2行"},
            }, "required": ["name", "line1", "line2"]},
            handler=lambda a: _g_call(GAD.tool_tle_parse, a["name"], a["line1"], a["line2"]),
            category="satellite",
        )
        self.register(
            name="sgp4_propagate",
            description="SGP4 真实轨道传播：给定 TLE+时刻，输出卫星 ECI/TEME 位置(km)与速度(km/s)。"
                        "近地卫星(周期<225min)。来源 gpredict sgp4sdp4.c:SGP4。",
            parameters={"type": "object", "properties": {
                "name": {"type": "string"}, "line1": {"type": "string"}, "line2": {"type": "string"},
                "unix_s": {"type": "number", "description": "时刻 unix 秒；默认现在"},
            }, "required": ["name", "line1", "line2"]},
            handler=lambda a: _g_call(GAD.tool_sgp4_propagate, a["name"], a["line1"], a["line2"], a.get("unix_s")),
            category="satellite",
        )
        self.register(
            name="sat_pass_predict",
            description="卫星过境预测：给定 TLE+观测站经纬度，预测未来N小时 AOS/LOS/最大仰角/持续时间。"
                        "来源 gpredict 过境扫描逻辑。",
            parameters={"type": "object", "properties": {
                "name": {"type": "string"}, "line1": {"type": "string"}, "line2": {"type": "string"},
                "lat_deg": {"type": "number"}, "lon_deg": {"type": "number"},
                "alt_km": {"type": "number", "default": 0.0},
                "hours": {"type": "number", "default": 24.0},
                "min_el_deg": {"type": "number", "default": 0.0},
            }, "required": ["name", "line1", "line2", "lat_deg", "lon_deg"]},
            handler=lambda a: _g_call(GAD.tool_sat_pass_predict,
                a["name"], a["line1"], a["line2"], a["lat_deg"], a["lon_deg"],
                a.get("alt_km", 0.0), a.get("hours", 24.0), a.get("min_el_deg", 0.0)),
            category="satellite",
        )
        self.register(
            name="doppler_calc",
            description="多普勒频移：给定 TLE+观测站+发射频率，用真实视线速度计算接收频率。"
                        "f_obs=f_src*(1-v_r/c)。来源 gpredict range_rate。",
            parameters={"type": "object", "properties": {
                "name": {"type": "string"}, "line1": {"type": "string"}, "line2": {"type": "string"},
                "lat_deg": {"type": "number"}, "lon_deg": {"type": "number"},
                "alt_km": {"type": "number", "default": 0.0},
                "freq_hz": {"type": "number", "description": "发射频率 Hz"},
                "unix_s": {"type": "number"},
            }, "required": ["name", "line1", "line2", "lat_deg", "lon_deg", "freq_hz"]},
            handler=lambda a: _g_call(GAD.tool_doppler_calc,
                a["name"], a["line1"], a["line2"], a["lat_deg"], a["lon_deg"],
                a.get("alt_km", 0.0), a["freq_hz"], a.get("unix_s")),
            category="satellite",
        )


        # ── libhackrf 硬件参数查询工具（依据公开数据手册/API）──
        self.register_hackrf_params_tools()

        # ── LimeSuite 硬件参数查询工具（依据公开数据手册/API）──
        self.register_limesdr_params_tools()

        # ── libbladeRF 硬件参数查询工具（依据公开数据手册/API）──
        self.register_bladerf_params_tools()

        # ── gr-osmosdr 风格通用 SDR 源抽象工具（依据公开设备字符串约定）──
        self.register_osmosdr_tools()

        # ── DAB/DAB+ FIC/FIB/FIG + ETI 层工具（依据 ETSI EN 300 401/ETI 公开标准）──
        self.register_dab_plus_tools()

        # ── 4FSK/C4FM 数字语音解码工具（DMR/P25，依据公开标准） ──
        self.register_dsdcc_tools()

        # ── 时间/坐标转换 + RINEX 解析 + SPP 单点定位 + NTRIP（依据公开 GNSS/RINEX/NTRIP 标准）──
        self.register_rtklib_tools()

        # Kismet 风格 802.11 帧解析+设备发现/跟踪+RSSI+指纹（依据 IEEE 802.11 公开标准）
        self.register_kismet_tools()

    def register_rtklib_tools(self):
        """注册 GNSS 解算工具（时间/坐标/RINEX/SPP/NTRIP，依据公开标准实现）。

        实现依据（公开 GNSS 时间/坐标/星历/SPP/NTRIP 标准；RTKLIB 仅作技术参考，
        本仓未包含其源代码；实际实现见 mbdsdr_ai/rtklib_adapter.py）：
          - 时间系统  GPS周秒<->UTC，含闰秒表
          - 坐标转换  ecef2pos / pos2ecef / ecef2enu（Bowring 椭球）
          - 卫星位置  开普勒轨道由广播星历计算
          - SPP       伪距残差 + 最小二乘
          - NTRIP     HTTP GET + Basic Auth 拉取 RTCM 数据流
        """
        from . import rtklib_adapter as ra

        self.register(
            name="gps_time_to_utc",
            description=(
                "把 GPS 周数(GPS week)与周内秒(tow)换算为 UTC 日历时刻（含闰秒）。"
                "GPS 时(GPST)转 UTC（公开 GNSS 时间系统约定）。返回 年/月/日/时/分/秒 与当前闰秒数。"
            ),
            parameters={"type": "object", "properties": {
                "week": {"type": "integer", "description": "GPS 周数"},
                "tow": {"type": "number", "description": "周内秒(s)"},
            }, "required": ["week", "tow"]},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(ra.gps_time_to_utc(int(args["week"]), float(args["tow"])),
                                   ensure_ascii=False, indent=2),
                data=ra.gps_time_to_utc(int(args["week"]), float(args["tow"])),
            ),
            category="gnss",
        )

        self.register(
            name="ecef_to_llh",
            description=(
                "把地心地固直角坐标(ECEF, 米)换算为 WGS84 经纬高(度/米)。"
                "ECEF 直角坐标转经纬高（Bowring 椭球迭代，公开测绘标准方法）。"
            ),
            parameters={"type": "object", "properties": {
                "x": {"type": "number", "description": "ECEF X (m)"},
                "y": {"type": "number", "description": "ECEF Y (m)"},
                "z": {"type": "number", "description": "ECEF Z (m)"},
            }, "required": ["x", "y", "z"]},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(ra.ecef_to_llh(float(args["x"]), float(args["y"]),
                                                  float(args["z"])),
                                   ensure_ascii=False, indent=2),
                data=ra.ecef_to_llh(float(args["x"]), float(args["y"]), float(args["z"])),
            ),
            category="gnss",
        )

        self.register(
            name="rinex_parse",
            description=(
                "解析 RINEX 导航文件文本，提取广播星历（卫星号/GPS周/toe/长半轴/偏心率）。"
                "RINEX 导航电文星历解码（依据 RINEX 公开格式标准）。"
            ),
            parameters={"type": "object", "properties": {
                "nav_text": {"type": "string", "description": "RINEX 导航文件文本"},
            }, "required": ["nav_text"]},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(ra.rinex_parse(args["nav_text"]),
                                   ensure_ascii=False, indent=2),
                data=ra.rinex_parse(args["nav_text"]),
            ),
            category="gnss",
        )

        def _spp_locate_result(args):
            rs = args["rs"]
            if not isinstance(rs, list) or not rs or not all(
                    isinstance(r, (list, tuple)) and len(r) == 3 for r in rs):
                return ToolResult(
                    False,
                    "错误: " + user_message(
                        "invalid_rs_shape", param="rs",
                        detail="需要 [[x,y,z],...] 的卫星 ECEF 列表"),
                    error="invalid_rs_shape")
            loc = ra.spp_locate(rs, args["dts"], args["pr"])
            return ToolResult(True, json.dumps(loc, ensure_ascii=False, indent=2,
                                               default=float), data=loc)

        self.register(
            name="spp_locate",
            description=(
                "给定每颗卫星的 ECEF 位置、钟差、伪距，用伪距最小二乘解算接收机位置。"
                "单点定位残差与设计矩阵（最小二乘定位，公开 GNSS 方法）。返回 ECEF/经纬高/钟差/RMS。"
            ),
            parameters={"type": "object", "properties": {
                # 4 个未知数（x,y,z,钟差）：少于 4 星时最小二乘欠定，
                # 旧实现会「解出」一个 rms≈0 的假位置，故把下限写进 schema。
                "rs": {"type": "array", "minItems": 4,
                       "items": {"type": "array", "items": {"type": "number"}},
                       "description": "每颗卫星 ECEF 位置 [[x,y,z],...] (m)，至少 4 颗"},
                "dts": {"type": "array", "minItems": 4, "items": {"type": "number"},
                        "description": "每颗卫星钟差 [s,...]"},
                "pr": {"type": "array", "minItems": 4, "items": {"type": "number"},
                       "description": "每颗卫星伪距 [m,...]"},
            }, "required": ["rs", "dts", "pr"]},
            handler=_spp_locate_result,
            category="gnss",
        )

        def _ntrip_connect_handler(args):
            """NTRIP 握手；主机/挂载点非法立刻结构化拒绝。

            host 与 mountpoint 会进 ``socket.getaddrinfo`` 和 HTTP 请求行：
            非 ASCII/带路径分隔符让 idna 编码抛 UnicodeEncodeError，带 CRLF
            则是请求头注入。两者都是网络边界输入，必须先校验
            （2026-12-11 模糊实测 5 例 exception:UnicodeEncodeError）。
            """
            host = str(args.get("host") or "").strip()
            mountpoint = str(args.get("mountpoint") or "").strip()
            if (not host or len(host) > 253
                    or not _HOST_RE.match(host)):
                return ToolResult(
                    success=False,
                    content=(f"错误: host 不是合法主机名（收到 {host[:40]!r}）；"
                             f"只接受 ASCII 域名/IP（字母/数字/点/连字符/冒号）"),
                    error="bad_param",
                    next_step="把 host 改成域名或 IP 后重试")
            if any(ord(c) < 0x20 or ord(c) == 0x7F for c in mountpoint):
                return ToolResult(
                    success=False,
                    content="错误: mountpoint 含控制字符（会破坏 HTTP 请求行）",
                    error="bad_param",
                    next_step="挂载点只填 caster 上的流名称，不要带 CR/LF/NUL")
            result = ra.ntrip_connect(
                host, int(args.get("port", 2101)), mountpoint,
                args.get("user", ""), args.get("password", ""))
            return ToolResult(
                success=True,
                content=json.dumps(result, ensure_ascii=False, indent=2),
                data=result,
            )

        self.register(
            name="ntrip_connect",
            description=(
                "向 NTRIP caster 发起握手（HTTP GET /mountpoint + Basic Auth），"
                "验证能否拿到 RTCM3 数据流（NTRIP 客户端按公开协议请求数据流）。"
            ),
            parameters={"type": "object", "properties": {
                "host": {"type": "string", "description": "caster 主机"},
                "port": {"type": "integer", "description": "端口（默认 2101）", "default": 2101},
                "mountpoint": {"type": "string", "description": "挂载点"},
                "user": {"type": "string", "description": "用户名（可选）", "default": ""},
                "password": {"type": "string", "description": "密码（可选）", "default": ""},
            }, "required": ["host", "mountpoint"]},
            handler=_ntrip_connect_handler,
            category="gnss",
        )


    # Kismet 设备跟踪器单例（跨工具调用保持状态）
    _kismet_tracker = None

    def register_kismet_tools(self):
        """注册 802.11 帧解析/设备发现/设备列表工具（依据 IEEE 802.11 公开标准实现）。

        实现依据（Kismet 仅作技术参考，本仓未包含其源代码；实际实现见
        mbdsdr_ai/kismet_adapter.py）：
          - 帧解包    frame_control/地址1-4/序列
          - 管理帧    beacon/probe/认证
          - IE 解析   信息元素字段
          - 信号      radiotap int8 dBm
          - 设备跟踪  首末时间/包计数/分类
          - 指纹 OUI  厂商 ID 查表
        """
        from . import kismet_adapter as ka

        if ToolRegistry._kismet_tracker is None:
            ToolRegistry._kismet_tracker = ka.DeviceTracker()
        tracker = ToolRegistry._kismet_tracker
        parser = ka.Dot11Parser()

        def _hex_to_bytes(s: str) -> bytes:
            return bytes.fromhex(s.replace(":", "").replace(" ", ""))

        def _parse_dot11(args):
            try:
                raw = _hex_to_bytes(args["frame_hex"])
            except (ValueError, TypeError):
                return ToolResult(
                    success=False,
                    content="错误: 参数 frame_hex 需为裸 802.11 帧的十六进制字符串"
                            "（可含冒号/空格分隔），当前值无法解析。",
                )
            f = parser.parse(raw)
            return ToolResult(
                success=not f.corrupt,
                content=json.dumps({
                    "type": f.type, "subtype": f.subtype,
                    "to_ds": f.to_ds, "from_ds": f.from_ds,
                    "bssid": f.bssid, "source": f.source_mac,
                    "dest": f.dest_mac, "ssid": f.ssid,
                    "ssid_hidden": f.ssid_hidden, "channel": f.channel,
                    "beacon_interval_tu": f.beacon_interval_tu,
                    "rates_mbps": f.rates_mbps,
                }, ensure_ascii=False, indent=2),
                data={
                    "type": f.type, "subtype": f.subtype, "to_ds": f.to_ds,
                    "from_ds": f.from_ds, "bssid": f.bssid,
                    "source": f.source_mac, "dest": f.dest_mac,
                    "ssid": f.ssid, "ssid_hidden": f.ssid_hidden,
                    "channel": f.channel, "beacon_interval_tu": f.beacon_interval_tu,
                    "rates_mbps": f.rates_mbps, "corrupt": f.corrupt,
                },
            )

        self.register(
            name="kismet_parse_dot11",
            description=(
                "Kismet 真实 802.11 帧解析：给定一整条裸 802.11 帧字节(hex)，"
                "解出帧控制(type/subtype/to_ds/from_ds)、持续时间、地址1-4、序列控制、"
                "BSSID/源/目的；管理帧进一步解出 SSID/信道/支持速率/信标间隔。"
                "802.11 物理层与 IE 信息元素解析（依据 IEEE 802.11 公开标准）。"
            ),
            parameters={"type": "object", "properties": {
                "frame_hex": {"type": "string",
                              "description": "裸 802.11 帧十六进制串（无 radiotap 头）"},
            }, "required": ["frame_hex"]},
            handler=_parse_dot11,
            category="wireless",
        )

        self.register(
            name="kismet_discover_devices",
            description=(
                "Kismet 真实设备发现：喂入一组 802.11 帧(hex)与对应信号强度(dBm)，"
                "维护设备表（首次/最后发现时间、包计数、信号均值、AP/客户端分类）。"
                "无线设备记录聚合更新（通用设备跟踪做法）。"
            ),
            parameters={"type": "object", "properties": {
                "frames_hex": {"type": "array", "items": {"type": "string"},
                               "description": "裸 802.11 帧 hex 列表"},
                "signals_dbm": {"type": "array", "items": {"type": "number"},
                                "description": "与帧对应的信号强度(dBm)，可空"},
            }, "required": ["frames_hex"]},
            handler=lambda args: (
                lambda _ingested: ToolResult(
                    success=True,
                    content=json.dumps({
                        "device_count": len(tracker.device_list()),
                        "devices": tracker.device_list(),
                    }, ensure_ascii=False, indent=2),
                    data={"device_count": len(tracker.device_list()),
                          "devices": tracker.device_list()},
                )
            )([
                tracker.ingest_dot11(
                    parser.parse(_hex_to_bytes(fr)),
                    signal_dbm=(args["signals_dbm"][i]
                                if i < len(args.get("signals_dbm", [])) else None),
                )
                for i, fr in enumerate(args["frames_hex"])
            ]),
            category="wireless",
        )

        self.register(
            name="kismet_device_list",
            description=(
                "返回 Kismet 跟踪器当前发现的全部设备列表（按最后发现时间倒序），"
                "含 MAC/类型/SSID/信道/包计数/首末时间/平均信号/厂商(OUI)。"
                "无线设备列表导出。"
            ),
            parameters={"type": "object", "properties": {}},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps({
                    "device_count": len(tracker.device_list()),
                    "devices": tracker.device_list(),
                }, ensure_ascii=False, indent=2),
                data={"device_count": len(tracker.device_list()),
                      "devices": tracker.device_list()},
            ),
            category="wireless",
        )

    def register_dsdcc_tools(self):
        """注册 4FSK/C4FM 数字语音解码工具（DMR/P25 Phase1，依据公开标准实现）。

        实现依据（DSDcc 仅作技术参考，本仓未包含其源代码）。纯 numpy，可离线往返。
        """
        self.register(
            name="fourfsk_demod",
            description="4FSK(C4FM) 解调：根升余弦匹配滤波(α=0.2) + 符号同步 + "
                        "4 电平判决，把判别器采样转成 dibit 流。DMR/P25 均 4800 sym/s。",
            parameters={"type": "object", "properties": {
                "samples": {"type": "array", "items": {"type": "number"},
                            "description": "实数判别器采样(建议48000 S/s)"},
                "sps": {"type": "integer", "description": "每符号采样数(默认10=4800baud)",
                        "default": 10},
            }, "required": ["samples"]},
            handler=lambda args: self._fourfsk_demod_handler(args),
            category="digital",
        )
        self.register(
            name="dmr_decode",
            description="DMR 时隙解码：BS/MS voice/data 4 组同步字检测(容差2)、时隙分离、"
                        "AMBE+2 语音帧(72bit/20ms)提取、EMB 色码。输入 144-dibit 时隙。",
            parameters={"type": "object", "properties": {
                "slot_dibits": {"type": "array", "items": {"type": "integer"},
                                "description": "144 个 dibit(0..3)，以同步字段对齐"}
            }, "required": ["slot_dibits"]},
            handler=lambda args: self._dmr_decode_handler(args),
            category="digital",
        )
        self.register(
            name="p25_decode",
            description="P25 Phase1 (C4FM) 解码：NID 同步检测 + NAC(12bit)/DUID(4bit) 解析，"
                        "IMBE 语音帧(88bit/20ms)。",
            parameters={"type": "object", "properties": {
                "nid_dibits": {"type": "array", "items": {"type": "integer"},
                               "description": "24 个 dibit 的 NID 字"}
            }, "required": ["nid_dibits"]},
            handler=lambda args: self._p25_decode_handler(args),
            category="digital",
        )
        self.register(
            name="dsd_decode_iq",
            description="一键：对一段判别器/基带采样做 4FSK 解调并自动搜索 DMR/P25 同步字，"
                        "返回命中位置与突发类型。",
            parameters={"type": "object", "properties": {
                "samples": {"type": "array", "items": {"type": "number"},
                            "description": "实数采样(建议48000 S/s)"},
                "mode": {"type": "string", "enum": ["auto", "dmr", "p25"],
                         "default": "auto"}
            }, "required": ["samples"]},
            handler=lambda args: self._dsd_decode_iq_handler(args),
            category="digital",
        )

    def _fourfsk_demod_handler(self, args):
        from .dsdcc_lite import FourFSKDemod
        import numpy as np
        samples, err = numeric_array(args, "samples")
        if err:
            return ToolResult(success=False, content=f"错误: {err}")
        sps = int(args.get("sps", 10))
        demod = FourFSKDemod(sps=sps)
        dibits, values = demod.demodulate(np.asarray(samples, dtype=float))
        return ToolResult(
            success=True,
            content=f"4FSK 解调: {len(dibits)} symbols, "
                    f"levels[min={float(np.min(values)):.2f},max={float(np.max(values)):.2f}]",
            data={"dibits": dibits.tolist(), "nsymbols": int(len(dibits))},
        )

    def _dmr_decode_handler(self, args):
        from .dsdcc_lite import DMRDecoder
        slot = list(args.get("slot_dibits", []))
        res = DMRDecoder().decode_slot(slot)
        if not res.ok:
            if len(slot) < 144:
                detail = (f"输入只有 {len(slot)} 个 dibit，DMR 单时隙需要 144 个"
                          f"（288 bit，以同步字段为中心对齐）")
            else:
                detail = (f"未匹配到 DMR 同步字（容差内最近偏差 sync_errors={res.sync_errors}）："
                          f"请确认 dibit 流以同步字段对齐，且制式为 DMR 4FSK (4800 sym/s)")
            return ToolResult(
                success=False,
                content=f"DMR 解码失败：{detail}",
                data=res.__dict__,
            )
        return ToolResult(
            success=True,
            content=f"DMR: {res.burst} slot{res.slot} CC={res.color_code} "
                    f"voice={res.is_voice} ambe_frames={len(res.ambe_frames)} "
                    f"sync_errs={res.sync_errors}",
            data=res.__dict__,
        )

    def _p25_decode_handler(self, args):
        from .dsdcc_lite import P25Decoder
        nid = list(args.get("nid_dibits", []))
        res = P25Decoder().decode_nid(nid)
        if not res.ok:
            detail = (f"输入只有 {len(nid)} 个 dibit，P25 NID 需要 24 个"
                      f"（NAC 12bit + DUID 4bit + 校验 28bit，取自同步命中处）")
            return ToolResult(
                success=False,
                content=f"P25 NID 解析失败：{detail}",
                data=res.__dict__,
            )
        return ToolResult(
            success=True,
            content=f"P25 NID: NAC={res.nac:#05x} DUID={res.duid} voice={res.is_voice}",
            data=res.__dict__,
        )

    def _dsd_decode_iq_handler(self, args):
        from .dsdcc_lite import dsd_decode_iq
        samples, err = numeric_array(args, "samples")
        if err:
            return ToolResult(success=False, content=f"错误: {err}")
        mode = args.get("mode", "auto")
        res = dsd_decode_iq(samples, mode=mode)
        return ToolResult(
            success=True,
            content=f"DSD: {res['nsymbols']} symbols, "
                    f"dmr_syncs={len(res.get('dmr_syncs', []))}, "
                    f"p25_syncs={len(res.get('p25_syncs', []))}",
            data=res,
        )

    def register_dab_plus_tools(self):
        """注册 DAB/DAB+ 解析工具（ETI/FIC/FIB/FIG，依据 ETSI EN 300 401 公开标准实现）。

        dablin 上游仅作技术参考，本仓未包含其源代码。
        """
        self.register(
            name="dab_fic_decode",
            description="解码 DAB FIC 字节流：FIB CRC-16/CCITT 校验 + FIG 解析，返回 "
                        "ensemble(EId/标签)、服务列表、子信道配置(起始CU/比特率)。",
            parameters={"type": "object", "properties": {
                "fic_bytes": {"type": "array", "items": {"type": "integer"},
                              "description": "FIC 字节数组(32 的倍数, 每 FIB 32 字节)"}
            }, "required": ["fic_bytes"]},
            handler=lambda args: self._dab_fic_decode_handler(args),
            category="broadcast",
        )
        self.register(
            name="dab_eti_parse",
            description="解析单个 6144 字节 ETI(NI) 帧：FSYNC(0x073AB6)同步、MNSC/STC/"
                        "FIC 层拆解、两级 CRC-16/CCITT 校验，并解码其中 FIC。",
            parameters={"type": "object", "properties": {
                "frame": {"type": "array", "items": {"type": "integer"},
                          "description": "6144 字节 ETI 帧数组"}
            }, "required": ["frame"]},
            handler=lambda args: self._dab_eti_parse_handler(args),
            category="broadcast",
        )
        self.register(
            name="dab_decode_iq",
            description="从一段(可能含前缀杂散的) ETI 字节完成基带后解码：自动找 FSYNC "
                        "同步 -> 帧对齐 -> ETI 层解析 -> FIC 服务表。",
            parameters={"type": "object", "properties": {
                "data": {"type": "array", "items": {"type": "integer"},
                         "description": "ETI 字节流(可能含前缀)"}
            }, "required": ["data"]},
            handler=lambda args: self._dab_decode_iq_handler(args),
            category="broadcast",
        )

    def _dab_fic_decode_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .dab_plus_lite import dab_fic_decode
        fb = bytes(args.get("fic_bytes", []))
        res = dab_fic_decode(fb)
        return ToolResult(
            success=True,
            content=f"DAB FIC: ensemble {res['ensemble']['label']!r} "
                    f"(EId {res['ensemble']['eid']:#06x}), "
                    f"{len(res['services'])} services, {len(res['subchannels'])} subchannels, "
                    f"discarded FIBs={res['discarded_fibs']}",
            data=res,
        )

    def _dab_eti_parse_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .dab_plus_lite import dab_eti_parse
        frame = bytes(args.get("frame", []))
        res = dab_eti_parse(frame)
        if not res.get("ok", False):
            if res.get("fsync") in ("0x0", "0x00", 0):
                diag = ("未找到 FSYNC 同步字（帧第 2–4 字节应为 0x07 3A B6）："
                        "请确认输入是完整 6144 字节 ETI(NI) 帧且帧头对齐")
            else:
                diag = ("FSYNC 已同步但后续校验失败（ERR 标志/头 CRC/MSC CRC）："
                        "帧可能损坏，或输入制式不是 DAB Mode I ETI(NI)")
            return ToolResult(
                success=False,
                content=f"ETI 解析失败：{diag}",
                data=res,
            )
        return ToolResult(
            success=True,
            content=f"ETI 帧解析成功：nst={res.get('nst')}（子信道数）, "
                    f"ficl={res.get('ficl')}（FIC 长字数）, "
                    f"子信道 {len(res.get('subchannels') or {})} 个",
            data=res,
        )

    def _dab_decode_iq_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from .dab_plus_lite import dab_decode_iq
        data = bytes(args.get("data", []))
        res = dab_decode_iq(data)
        if not res.get("ok", False):
            return ToolResult(
                success=False,
                content="DAB 解码失败：未找到 ETI FSYNC 同步——请确认输入为 ETI(NI) "
                        "字节流（可含前缀杂质，工具会自动搜索同步），制式为 DAB Mode I",
                data=res,
            )
        return ToolResult(
            success=True,
            content=f"DAB 解码成功：FSYNC 同步于字节偏移 {res.get('sync_offset')}，"
                    f"已解析 ETI 帧并解码其中 FIC 服务表",
            data=res,
        )

    def register_rtlsdr_params_tools(self):
        """注册 librtlsdr 真实参数查询工具（纯查表，无需插设备）。

        参考: mbdsdr_ai/rtlsdr_params.py（依据 librtlsdr 公开 API/数据手册整理）
          - 增益表     librtlsdr.c:959-969  rtlsdr_get_tuner_gains
          - 频率范围   tuner_e4k.c:351-352 / tuner_r82xx.c:1168
          - 采样率区间 librtlsdr.c:1100-1101 + rtl-sdr.h:260-263
        """
        from . import rtlsdr_params as rp

        self.register(
            name="rtlsdr_list_gains",
            description=(
                "列出某 RTL-SDR 调谐器真实支持的离散增益档（dB）。"
                "来源 librtlsdr rtlsdr_get_tuner_gains()。"
                "可选调谐器: E4000/FC0012/FC0013/FC2580/R820T/R828D。"
            ),
            parameters={"type": "object", "properties": {
                "tuner": {"type": "string", "description": "调谐器型号，如 R820T/E4000", "default": "R820T"}
            }, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(
                    rp.get_tuner_summary(args.get("tuner", "R820T")),
                    ensure_ascii=False, indent=2),
                data=rp.get_tuner_summary(args.get("tuner", "R820T")),
            ),
            category="sdr",
        )

        self.register(
            name="rtlsdr_get_freq_range",
            description=(
                "返回某 RTL-SDR 调谐器的真实频率范围 (Hz) 与采样率合法区间。"
                "来源 tuner_e4k.c:351-352 / tuner_r82xx.c:1168 / librtlsdr.c:1100-1101。"
            ),
            parameters={"type": "object", "properties": {
                "tuner": {"type": "string", "description": "调谐器型号", "default": "R820T"}
            }, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps({
                    "tuner": args.get("tuner", "R820T"),
                    "freq_range_hz": rp.get_frequency_range(args.get("tuner", "R820T")),
                    "sample_rate_valid": [rp.SAMPLE_RATE_MIN_HZ, rp.SAMPLE_RATE_MAX_HZ],
                    "sample_rate_dead_band": [rp.SAMPLE_RATE_DEAD_LOW, rp.SAMPLE_RATE_DEAD_HIGH],
                    "recommended_rates_hz": rp.get_supported_sample_rates(),
                }, ensure_ascii=False, indent=2),
                data={"tuner": args.get("tuner", "R820T")},
            ),
            category="sdr",
        )

        self.register(
            name="rtlsdr_set_params",
            description=(
                "把目标增益/采样率吸附到 librtlsdr 真实支持的离散档，"
                "返回可直接下发的参数（增益 dB、合法采样率 Hz、最近档）。"
                "最近邻增益档查表（通用做法）。"
            ),
            parameters={"type": "object", "properties": {
                "tuner": {"type": "string", "description": "调谐器型号", "default": "R820T"},
                "gain_db": {"type": "number", "description": "目标增益 dB"},
                "sample_rate_hz": {"type": "number", "description": "目标采样率 Hz"},
            }, "required": []},
            handler=lambda args: self._rtlsdr_set_params_handler(args),
            category="sdr",
        )

    def _rtlsdr_set_params_handler(self, args):
        from . import rtlsdr_params as rp
        tuner = args.get("tuner", "R820T")
        out = {"tuner": tuner}
        if "gain_db" in args and args["gain_db"] is not None:
            g = rp.nearest_gain(tuner, float(args["gain_db"]))
            out["gain_db"] = g
            out["gain_table_db"] = rp.get_gain_table(tuner)
        if "sample_rate_hz" in args and args["sample_rate_hz"] is not None:
            r = float(args["sample_rate_hz"])
            out["sample_rate_requested_hz"] = r
            out["sample_rate_valid"] = rp.is_valid_sample_rate(r)
            out["recommended_rates_hz"] = rp.get_supported_sample_rates()
        return ToolResult(
            success=True,
            content=json.dumps(out, ensure_ascii=False, indent=2),
            data=out,
        )

    def register_osmosdr_tools(self):
        """注册 gr-osmosdr 通用 SDR 源抽象工具。

        设备枚举依据 gr-osmosdr 公开设备字符串约定（gr-osmosdr 仅作技术参考）：
          - 设备字符串解析/路由  lib/arg_helpers.h:48-110 + lib/source_impl.cc:271-397
          - 增益/频率范围        lib/ranges.cc:44-154
          - RTL 后端            lib/rtl/rtl_source_c.cc:385,421-429,473-489,531-565
          - HackRF 后端         lib/hackrf/hackrf_source_c.cc:307-327
                                 + hackrf_common.cc:216,250-254,283
          - bladeRF 后端        lib/bladerf/bladerf_common.cc:428,576-578,638,756,792-796
          - UHD 后端            lib/uhd/uhd_source_c.cc:140
          - Soapy 后端          lib/soapy/soapy_source_c.cc:112-122
        纯查表/路由，无需插设备；无硬件时不造假。
        """
        from . import osmosdr_source as osmo

        self.register(
            name="osmosdr_list_devices",
            description=(
                "枚举 gr-osmosdr 支持的所有 SDR 设备（RTL-SDR/HackRF/bladeRF/USRP/AirSpy/SoapySDR），"
                "返回 [{driver,index,label,serial,device_string}]。"
                "无设备/无后端库时返回空列表，绝不伪造。"
                "来源 gr-osmosdr lib/source_impl.cc:202-269。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(
                    osmo.DeviceEnumerator.enumerate(), ensure_ascii=False, indent=2),
                data={"devices": osmo.DeviceEnumerator.enumerate()},
            ),
            category="sdr",
        )

        self.register(
            name="osmosdr_create_source",
            description=(
                "按 gr-osmosdr 设备字符串创建统一 SDR 源对象并路由到对应后端。"
                "格式与 gr-osmosdr 完全一致：'rtl=0' / 'hackrf=<serial>' / "
                "'bladerf=0' / 'uhd,type=b200' / 'soapy=0,driver=rtlsdr'。"
                "返回 driver、默认采样率、增益级名等。真正 read_samples 需插设备。"
                "来源 source_impl.cc:271-397。"
            ),
            parameters={"type": "object", "properties": {
                "device_string": {"type": "string",
                                  "description": "gr-osmosdr 设备字符串",
                                  "default": "rtl=0"}
            }, "required": ["device_string"]},
            handler=lambda args: self._osmosdr_create_source_handler(args),
            category="sdr",
        )

        self.register(
            name="osmosdr_get_gain_ranges",
            description=(
                "返回某 gr-osmosdr 后端各增益级的 (start,stop,step) 范围。"
                "支持 rtl(LNA/IF)、hackrf(RF/IF/BB)、bladerf(LNA/VGA1/VGA2)。"
                "增益命名与 gr-osmosdr 一致。来源 ranges.cc + 各后端 get_gain_range。"
            ),
            parameters={"type": "object", "properties": {
                "driver": {"type": "string",
                           "description": "后端名 rtl/hackrf/bladerf/uhd/soapy",
                           "default": "hackrf"}
            }, "required": ["driver"]},
            handler=lambda args: self._osmosdr_gain_ranges_handler(args),
            category="sdr",
        )

    def _osmosdr_create_source_handler(self, args):
        from . import osmosdr_source as osmo
        ds = args.get("device_string", "rtl=0")
        try:
            src = osmo.OsmoSDRSource(ds)
        except RuntimeError as e:
            msg = str(e)
            if "No supported devices" in msg:
                return ToolResult(
                    success=False,
                    content=f"设备不可用: {msg}。本机未发现可用 SDR 设备——"
                            f"插好设备并配置 udev 规则后重试，或先用 "
                            f"osmosdr_list_devices 查看枚举结果。",
                )
            return ToolResult(
                success=False,
                content=f"错误: {msg}",
            )
        return ToolResult(
            success=True,
            content=json.dumps(src.summary(), ensure_ascii=False, indent=2),
            data=src.summary(),
        )

    def _osmosdr_gain_ranges_handler(self, args):
        from . import osmosdr_source as osmo
        drv = args.get("driver", "hackrf")
        stat = osmo.BACKEND_STATIC.get(drv, {})
        out = {
            "driver": drv,
            "label": stat.get("label", drv),
            "gain_names": stat.get("gain_names", []),
            "gain_ranges": {k: v.to_pp_string()
                            for k, v in stat.get("gain_ranges", {}).items()},
            "note": stat.get("note", ""),
        }
        return ToolResult(
            success=True,
            content=json.dumps(out, ensure_ascii=False, indent=2),
            data=out,
        )

    def register_hackrf_params_tools(self):
        """注册 libhackrf 真实参数查询工具（纯查表，无需插设备）。

        参考: mbdsdr_ai/hackrf_params.py（依据 HackRF 公开数据手册整理）
          - LNA(RX IF) 0-40/8dB   host/libhackrf/src/hackrf.c:2022-2047 ; firmware/common/max2837.c:344-371
          - VGA(RX BB) 0-62/2dB   host/libhackrf/src/hackrf.c:2049-2074 ; firmware/common/max2837.c:373-381
          - TXVGA 0-47/1dB       host/libhackrf/src/hackrf.c:2076-2100 ; firmware/common/max2837.c:383-395
          - 频率 1-6000MHz       host/libhackrf/src/hackrf.h:235,662,670
          - 采样率 2-20 MS/s      host/libhackrf/src/hackrf.h:247,1794
        """
        from . import hackrf_params as hp

        self.register(
            name="hackrf_list_gains",
            description=(
                "列出 HackRF One 真实支持的离散增益档（dB）："
                "LNA(RX IF) 0-40/8dB 共6档；VGA(RX 基带) 0-62/2dB 共32档；"
                "TXVGA(TX IF) 0-47/1dB 共48档。"
                "来源 hackrf.c:2022-2102 + max2837.c:344-395。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(hp.DEFAULT_PARAMS.summary(),
                                   ensure_ascii=False, indent=2),
                data=hp.DEFAULT_PARAMS.summary(),
            ),
            category="sdr",
        )

        self.register(
            name="hackrf_get_freq_range",
            description=(
                "返回 HackRF One 真实频率范围(Hz)与采样率合法区间。"
                "来源 hackrf.h:235,662,670(1-6000MHz) + hackrf.h:247,1794(2-20MHz)。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps({
                    "freq_range_hz": [hp.DEFAULT_PARAMS.min_freq_hz,
                                      hp.DEFAULT_PARAMS.max_freq_hz],
                    "sample_rate_range_hz": [hp.DEFAULT_PARAMS.min_sr_hz,
                                             hp.DEFAULT_PARAMS.max_sr_hz],
                    "default_sample_rate_hz": hp.DEFAULT_PARAMS.default_sr_hz,
                    "recommended_rates_hz": hp.SUPPORTED_SAMPLE_RATES,
                }, ensure_ascii=False, indent=2),
                data={},
            ),
            category="sdr",
        )

        self.register(
            name="hackrf_set_params",
            description=(
                "把目标 LNA/VGA/TXVGA 增益与采样率吸附到 HackRF 真实支持的离散档，"
                "返回可直接下发的参数。LNA 吸附到 8 的倍数(hackrf.c:2031)，"
                "VGA 吸附到偶数(hackrf.c:2058)，TXVGA 钳到 0-47(hackrf.c:2081)。"
            ),
            parameters={"type": "object", "properties": {
                "lna_gain_db": {"type": "number", "description": "目标 RX IF(LNA) 增益 dB"},
                "vga_gain_db": {"type": "number", "description": "目标 RX 基带(VGA) 增益 dB"},
                "txvga_gain_db": {"type": "number", "description": "目标 TX IF 增益 dB"},
                "sample_rate_hz": {"type": "number", "description": "目标采样率 Hz"},
            }, "required": []},
            handler=lambda args: self._hackrf_set_params_handler(args),
            category="sdr",
        )

    def _hackrf_set_params_handler(self, args):
        from . import hackrf_params as hp
        p = hp.DEFAULT_PARAMS
        out: Dict[str, Any] = {}
        if args.get("lna_gain_db") is not None:
            out["lna_gain_db"] = p.clamp_lna_gain(float(args["lna_gain_db"]))
            out["lna_gain_levels_db"] = p.lna_gain_levels_db()
        if args.get("vga_gain_db") is not None:
            out["vga_gain_db"] = p.clamp_vga_gain(float(args["vga_gain_db"]))
        if args.get("txvga_gain_db") is not None:
            out["txvga_gain_db"] = p.clamp_txvga_gain(float(args["txvga_gain_db"]))
        if args.get("sample_rate_hz") is not None:
            r = float(args["sample_rate_hz"])
            out["sample_rate_requested_hz"] = r
            out["sample_rate_valid"] = p.is_valid_sample_rate(r)
            out["sample_rate_range_hz"] = [p.min_sr_hz, p.max_sr_hz]
        return ToolResult(
            success=True,
            content=json.dumps(out, ensure_ascii=False, indent=2),
            data=out,
        )

    def register_limesdr_params_tools(self):
        """注册 LimeSuite 真实参数查询工具（纯查表，无需插设备）。

        参考: mbdsdr_ai/limesuite_params.py（依据 LimeSDR 公开数据手册整理）
          - 频率 100k-3.8GHz(USB)   src/API/lms7_device.cpp:1384
          - 采样率 0.100-61.44 MS/s  src/API/lms7_device.cpp:690
          - 组合增益 0-73dB         src/lime/LimeSuite.h:382
          - LNA 0-30dB(15档)        src/lms7002m/LMS7002M.cpp:789-837
          - TIA 0-12dB(3档)         src/lms7002m/LMS7002M.cpp:890-914
          - PGA G_PGA_RBB 5-bit(32码) src/lms7002m/LMS7002M.cpp:763-787
        """
        from . import limesuite_params as lp

        self.register(
            name="limesdr_list_gains",
            description=(
                "列出 LimeSDR (LMS7002M) 真实支持的分级增益档："
                "LNA(RFE) 0-30dB 共15档(非线性步进)；"
                "TIA(RFE) 0-12dB 共3档(0/9/12)；"
                "PGA(RBB) G_PGA_RBB 5-bit 共32码；"
                "组合增益 0-73dB。"
                "来源 LMS7002M.cpp:789-914 + LimeSuite.h:382。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(lp.DEFAULT_PARAMS.summary(),
                                   ensure_ascii=False, indent=2),
                data=lp.DEFAULT_PARAMS.summary(),
            ),
            category="sdr",
        )

        self.register(
            name="limesdr_get_freq_range",
            description=(
                "返回 LimeSDR 真实频率范围(Hz)与采样率合法区间。"
                "USB: 100k-3.8GHz/100k-61.44MHz (lms7_device.cpp:1384,690)；"
                "Mini: 10M-3.5GHz/100k-30.72MHz (LimeSDR_mini.cpp:312,307)。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps({
                    "usb": {
                        "freq_range_hz": [lp.DEFAULT_PARAMS.min_freq_hz,
                                          lp.DEFAULT_PARAMS.max_freq_hz],
                        "sample_rate_range_hz": [lp.DEFAULT_PARAMS.min_sr_hz,
                                                 lp.DEFAULT_PARAMS.max_sr_hz],
                    },
                    "mini": {
                        "freq_range_hz": [lp.LIMESDR_MINI_MIN_FREQ_HZ,
                                          lp.LIMESDR_MINI_MAX_FREQ_HZ],
                        "sample_rate_range_hz": [lp.LIMESDR_MINI_MIN_SR_HZ,
                                                 lp.LIMESDR_MINI_MAX_SR_HZ],
                    },
                    "recommended_rates_hz": lp.SUPPORTED_SAMPLE_RATES,
                }, ensure_ascii=False, indent=2),
                data={},
            ),
            category="sdr",
        )

        self.register(
            name="limesdr_set_params",
            description=(
                "把目标组合增益/LNA/TIA 与采样率吸附到 LimeSDR 真实支持的离散档，"
                "返回可直接下发的参数。组合增益钳到 0-73(LimeSuite.h:382)，"
                "LNA 吸附到 15 档阶梯(LMS7002M.cpp:794-809)，"
                "TIA 吸附到 0/9/12(LMS7002M.cpp:895-898)。"
            ),
            parameters={"type": "object", "properties": {
                "combined_gain_db": {"type": "number", "description": "目标组合 RX 增益 dB (0-73)"},
                "lna_gain_db": {"type": "number", "description": "目标 LNA(RFE) 增益 dB"},
                "tia_gain_db": {"type": "number", "description": "目标 TIA(RFE) 增益 dB"},
                "sample_rate_hz": {"type": "number", "description": "目标采样率 Hz"},
            }, "required": []},
            handler=lambda args: self._limesdr_set_params_handler(args),
            category="sdr",
        )

    def _limesdr_set_params_handler(self, args):
        from . import limesuite_params as lp
        p = lp.DEFAULT_PARAMS
        out: Dict[str, Any] = {}
        if args.get("combined_gain_db") is not None:
            out["combined_gain_db"] = p.clamp_combined_gain(float(args["combined_gain_db"]))
        if args.get("lna_gain_db") is not None:
            out["lna_gain_db"] = p.clamp_lna_gain(float(args["lna_gain_db"]))
            out["lna_levels_db"] = p.lna_gain_levels_db()
        if args.get("tia_gain_db") is not None:
            out["tia_gain_db"] = p.clamp_tia_gain(float(args["tia_gain_db"]))
            out["tia_levels_db"] = p.tia_gain_levels_db()
        if args.get("sample_rate_hz") is not None:
            r = float(args["sample_rate_hz"])
            out["sample_rate_requested_hz"] = r
            out["sample_rate_valid"] = p.is_valid_sample_rate(r)
            out["sample_rate_range_hz"] = [p.min_sr_hz, p.max_sr_hz]
        return ToolResult(
            success=True,
            content=json.dumps(out, ensure_ascii=False, indent=2),
            data=out,
        )

    def register_bladerf_params_tools(self):
        """注册 libbladeRF 真实参数查询工具（纯查表，无需插设备）。

        参考: mbdsdr_ai/bladerf_params.py（依据 bladeRF 公开数据手册整理）
          - RXVGA1 5-30dB(26档)  host/libraries/libbladeRF/include/bladeRF1.h:154,160
          - RXVGA2 0-30dB(31档)  host/libraries/libbladeRF/include/bladeRF1.h:166,172
          - TXVGA1 -35..-4dB     host/libraries/libbladeRF/include/bladeRF1.h:178,184
          - TXVGA2 0-25dB        host/libraries/libbladeRF/include/bladeRF1.h:190,196
          - bladeRF2 RX 70M-6G   fpga_common/include/bladerf2_common.h:550-555
          - bladeRF2 SR 520834-61.44M  fpga_common/include/bladerf2_common.h:518-523
          - bladeRF2 BW 200k-56M       fpga_common/include/bladerf2_common.h:542-547
          - ADC/DAC 12-bit       host/libraries/libbladeRF/include/libbladeRF.h:2144
        """
        from . import bladerf_params as bp

        self.register(
            name="bladerf_list_gains",
            description=(
                "列出 Nuand bladeRF 真实支持的离散增益档（dB）："
                "legacy VGA 分级 RXVGA1 5-30dB 共26档、RXVGA2 0-30dB 共31档"
                "（合计 RX 5-60dB）；TXVGA1 -35~-4dB、TXVGA2 0-25dB；"
                "LNA 三档 0/3/6dB。"
                "来源 bladeRF1.h:154-222。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps(bp.DEFAULT_PARAMS.summary(),
                                   ensure_ascii=False, indent=2),
                data=bp.DEFAULT_PARAMS.summary(),
            ),
            category="sdr",
        )

        self.register(
            name="bladerf_get_freq_range",
            description=(
                "返回 Nuand bladeRF 真实频率范围(Hz)、采样率合法区间与带宽区间。"
                "bladeRF 2.0 Micro: RX 70MHz-6GHz, TX 47MHz-6GHz, "
                "SR 0.520834-61.44 MS/s, BW 200kHz-56MHz。"
                "来源 bladerf2_common.h:518-562。"
            ),
            parameters={"type": "object", "properties": {}, "required": []},
            handler=lambda args: ToolResult(
                success=True,
                content=json.dumps({
                    "freq_range_hz_rx": [bp.DEFAULT_PARAMS.min_freq_hz,
                                         bp.DEFAULT_PARAMS.max_freq_hz],
                    "freq_range_hz_tx": [bp.DEFAULT_PARAMS.min_tx_freq_hz,
                                         bp.DEFAULT_PARAMS.max_freq_hz],
                    "sample_rate_range_hz": [bp.DEFAULT_PARAMS.min_sr_hz,
                                             bp.DEFAULT_PARAMS.max_sr_hz],
                    "bandwidth_range_hz": [bp.DEFAULT_PARAMS.min_bw_hz,
                                           bp.DEFAULT_PARAMS.max_bw_hz],
                    "default_sample_rate_hz": bp.DEFAULT_PARAMS.default_sr_hz,
                    "adc_dac_bits": bp.SAMPLE_BITS_ADC_DAC,
                }, ensure_ascii=False, indent=2),
                data={},
            ),
            category="sdr",
        )

        self.register(
            name="bladerf_set_params",
            description=(
                "把目标 RXVGA1/RXVGA2 增益与采样率/带宽/频率吸附/校验到 bladeRF 真实支持的档位，"
                "返回可直接下发的参数。RXVGA1 钳到 5-30dB(bladeRF1.h:154,160)，"
                "RXVGA2 钳到 0-30dB(bladeRF1.h:166,172)，"
                "采样率校验 0.520834-61.44 MS/s(bladerf2_common.h:518-523)，"
                "带宽校验 200kHz-56MHz(bladerf2_common.h:542-547)。"
            ),
            parameters={"type": "object", "properties": {
                "rxvga1_db": {"type": "number", "description": "目标 RXVGA1 (pre-LPF) 增益 dB"},
                "rxvga2_db": {"type": "number", "description": "目标 RXVGA2 (post-LPF) 增益 dB"},
                "txvga1_db": {"type": "number", "description": "目标 TXVGA1 增益 dB"},
                "txvga2_db": {"type": "number", "description": "目标 TXVGA2 (PA) 增益 dB"},
                "sample_rate_hz": {"type": "number", "description": "目标采样率 Hz"},
                "bandwidth_hz": {"type": "number", "description": "目标带宽 Hz"},
                "frequency_hz": {"type": "number", "description": "目标频率 Hz"},
            }, "required": []},
            handler=lambda args: self._bladerf_set_params_handler(args),
            category="sdr",
        )

    def _bladerf_set_params_handler(self, args):
        from . import bladerf_params as bp
        p = bp.DEFAULT_PARAMS
        out: Dict[str, Any] = {}
        if args.get("rxvga1_db") is not None:
            out["rxvga1_db"] = p.clamp_rxvga1(float(args["rxvga1_db"]))
            out["rxvga1_levels_db"] = p.rxvga1_levels_db()
        if args.get("rxvga2_db") is not None:
            out["rxvga2_db"] = p.clamp_rxvga2(float(args["rxvga2_db"]))
            out["rxvga2_levels_db"] = p.rxvga2_levels_db()
        if args.get("txvga1_db") is not None:
            out["txvga1_db"] = p.clamp_txvga1(float(args["txvga1_db"]))
        if args.get("txvga2_db") is not None:
            out["txvga2_db"] = p.clamp_txvga2(float(args["txvga2_db"]))
        if args.get("sample_rate_hz") is not None:
            r = float(args["sample_rate_hz"])
            out["sample_rate_requested_hz"] = r
            out["sample_rate_valid"] = p.is_valid_sample_rate(r)
            out["sample_rate_range_hz"] = [p.min_sr_hz, p.max_sr_hz]
        if args.get("bandwidth_hz") is not None:
            b = float(args["bandwidth_hz"])
            out["bandwidth_requested_hz"] = b
            out["bandwidth_valid"] = p.is_valid_bandwidth(b)
            out["bandwidth_range_hz"] = [p.min_bw_hz, p.max_bw_hz]
        if args.get("frequency_hz") is not None:
            f = float(args["frequency_hz"])
            out["frequency_requested_hz"] = f
            out["frequency_valid"] = p.is_valid_frequency(f)
            out["frequency_range_hz"] = [p.min_freq_hz, p.max_freq_hz]
        return ToolResult(
            success=True,
            content=json.dumps(out, ensure_ascii=False, indent=2),
            data=out,
        )

    def register_sdrangel_tools(self):
        """注册 SDRangel 风格 DSP 工具（依据公开 DSP 方法实现）。

        来源: mbdsdr_ai/sdrangel_adapter.py
          - DSPDeviceEngine  dspdevicesourceengine.cpp:288-337
          - FFTFilter        fftfilt.cpp:144-186,436-457
          - DownChannelizer  downchannelizer.cpp:116-144 (HB order=48, downchannelizer.h:31)
        """
        import numpy as np
        from .sdrangel_adapter import (
            FFTFilter, DownChannelizer, DSPDeviceEngine, DEVICE_PRESETS,
        )

        def _dsp_engine_create(args):
            sr = int(args.get("sample_rate", 1024000))
            cf = int(args.get("center_frequency", 100e6))
            eng = DSPDeviceEngine(sample_rate=sr, center_frequency=cf)
            eng.start()
            return ToolResult(
                success=True,
                content=f"DSPDeviceEngine 创建: sr={sr} center={cf} state={eng.state}",
                data={"sample_rate": sr, "center_frequency": cf, "state": eng.state,
                      "sources": DEVICE_PRESETS},
            )

        def _fft_filter_design(args):
            f1 = float(args.get("f1", 0.0))
            f2 = float(args.get("f2", 0.05))
            flen = int(args.get("flen", 1024))
            # FFTFilter 用 assert 守「偶数」（AssertionError 不是参数错误语义，
            # 且 -O 下会被剥掉）。这里显式拒绝并给可操作理由；可用性审计首跑
            # 就是以奇 flen 撞出 `handler 抛异常未捕获`（2026-12-11）。
            if flen < 2 or flen % 2:
                return ToolResult(
                    success=False,
                    content=f"错误: flen 必须是不小于 2 的偶数（收到 {flen}）",
                    error="param_out_of_range",
                    error_code="param_out_of_range",
                    next_step="把 flen 改成 1024 或其它偶数（块长 = flen/2）",
                )
            f = FFTFilter(f1, f2, flen=flen)
            kind = "lowpass" if f1 == 0 else ("highpass" if f2 == 0 else
                   ("bandpass" if f1 < f2 else "bandreject"))
            return ToolResult(
                success=True,
                content=f"FFTFilter 设计: {kind} f1={f1} f2={f2} flen={flen} block={flen//2}",
                data={"kind": kind, "f1": f1, "f2": f2, "flen": flen,
                      "block": flen // 2, "source": "fftfilt.cpp:144-186"},
            )

        def _downchannelize(args):
            bsr = int(args.get("baseband_sr", 1024000))
            csr = int(args.get("channel_sr", 64000))
            off = float(args.get("channel_offset", 0.0))
            dc = DownChannelizer(bsr, csr, channel_offset=off)
            return ToolResult(
                success=True,
                content=f"DownChannelizer: {bsr}->{dc.channel_sr} "
                        f"({dc.n_stages} 级半带, offset={off}Hz)",
                data={"baseband_sr": bsr, "channel_sr": dc.channel_sr,
                      "n_stages": dc.n_stages, "channel_offset": off,
                      "hb_order": 48, "source": "downchannelizer.cpp:136, h=downchannelizer.h:31"},
            )

        self.register(
            name="dsp_engine_create",
            description="创建 DSP 采样流引擎（源→DC校正→多通道下变频→解调，依据公开 DSP 方法实现）。",
            parameters={"type": "object", "properties": {
                "sample_rate": {"type": "integer", "description": "基带采样率 Hz，默认 1024000"},
                "center_frequency": {"type": "integer", "description": "中心频率 Hz，默认 100e6"},
            }, "required": []},
            handler=_dsp_engine_create,
            category="dsp",
        )
        self.register(
            # 不能与 GNU Radio 的 ``fft_filter``（taps/n，跑卷积）同名：
            # 同名注册是后写覆盖前者，本方法先于 register_gnuradio_blocks_tools
            # 被调用，旧名让这个「设计滤波器」能力静默不可达（2026-12-11 发现）。
            name="fft_filter_design",
            description="设计 SDRangel fftfilt overlap-add FFT 滤波器（低通/高通/带通/带阻），返回种类、block 长度与来源；只设计不下发、不跑样本。f1,f2 为归一化频率(0.5=Nyquist)。需要真的滤波请用 fft_filter(taps, n)。",
            parameters={"type": "object", "properties": {
                "f1": {"type": "number", "minimum": 0, "maximum": 0.5,
                       "description": "下边带/高通截止（归一化），低通=0"},
                "f2": {"type": "number", "minimum": 0, "maximum": 0.5,
                       "description": "上边带/低通截止（归一化），高通=0"},
                "flen": {"type": "integer", "minimum": 2, "maximum": 1048576,
                         "default": 1024,
                         "description": "FFT 长度（必须为偶数），默认 1024"},
            }, "required": ["f1", "f2"]},
            handler=_fft_filter_design,
            category="dsp",
        )
        self.register(
            name="downchannelize",
            description="整数 2^N 下变频通道化：NCO混频+半带链抽取（依据公开 DDC 方法实现）。",
            parameters={"type": "object", "properties": {
                "baseband_sr": {"type": "integer", "minimum": 1,
                                "description": "基带采样率 Hz"},
                "channel_sr": {"type": "integer", "minimum": 1,
                               "description": "目标通道采样率 Hz（须为 baseband_sr/2^N）"},
                "channel_offset": {"type": "number", "description": "通道中心偏移 Hz"},
            }, "required": ["baseband_sr", "channel_sr"]},
            handler=_downchannelize,
            category="dsp",
        )

    def register_gnuradio_blocks_tools(self):
        """注册 GNU Radio 风格 DSP 块（依据公开标准/教材 DSP 实现）。

        实际实现见 mbdsdr_ai/gnuradio_blocks.py（依据公开 DSP 标准/教材方法实现）
          - FIRFilter           gr-filter/lib/fir_filter.cc:34,91-114
          - FFTFilter           gr-filter/lib/fft_filter.cc:76,77,115-149 + fft_filter.h:72
          - AGC2                gr-analog/include/gnuradio/analog/agc2.h:64-85
          - RationalResampler   gr-filter/lib/rational_resampler_impl.cc:43-74,248-256
          - PFBArbResampler     gr-filter/lib/pfb_arb_resampler.cc:83,100,148-206
        """
        import numpy as np
        from .gnuradio_blocks import (
            FIRFilter, FFTFilter, AGC2, RationalResampler, PFBArbResampler,
        )

        def _fir_filter(args):
            taps = list(args.get("taps", [1.0]))
            if not taps:
                return ToolResult(
                    False, "错误: " + user_message("empty_taps"),
                    error="empty_taps")
            sig = list(args.get("signal", []))
            if not sig:
                return ToolResult(
                    False, "错误: " + user_message("empty_signal"),
                    error="empty_signal")
            x = np.array(sig, dtype=complex if any(isinstance(v, list) for v in sig) else float)
            y = FIRFilter(taps).filter(np.asarray(sig))
            return ToolResult(
                success=True,
                content=f"FIRFilter: {len(taps)} 抽头 → 输出 {len(y)} 点 "
                        f"(fir_filter.cc:34 抽头反转后卷积)",
                data={"ntaps": len(taps), "n_out": int(len(y)),
                      "source": "gr-filter/lib/fir_filter.cc:34,91-114"},
            )

        def _fft_filter(args):
            taps, err = numeric_array(args, "taps")
            if err:
                return ToolResult(success=False, content=f"错误: {err}")
            n = int(args.get("n", 1024))
            x = np.random.randn(n)
            ff = FFTFilter(taps)
            y = ff.filter(x)
            return ToolResult(
                success=True,
                content=f"FFTFilter overlap-add: fftsize={ff.fftsize} "
                        f"nsamples={ff.nsamples} tailsize={ff.tailsize} → {len(y)} 点",
                data={"ntaps": len(taps), "fftsize": ff.fftsize,
                      "nsamples": ff.nsamples, "tailsize": ff.tailsize,
                      "source": "gr-filter/lib/fft_filter.cc:76,77,115-149"},
            )

        def _agc_process(args):
            ref = float(args.get("reference", 1.0))
            attack = float(args.get("attack_rate", 1e-1))
            decay = float(args.get("decay_rate", 1e-2))
            # 内置合成测试信号（schema 不暴露长度参数，避免「死参数」：
            # 旧实现读 args["n"] 却从未声明，模型永远改不了它）。
            sig = np.concatenate([np.full(1000, 0.2 + 0j),
                                  np.full(1000, 3.0 + 0j)])
            agc = AGC2(attack_rate=attack, decay_rate=decay, reference=ref)
            out = agc.process(sig)
            return ToolResult(
                success=True,
                content=f"AGC2: ref={ref} attack={attack} decay={decay} "
                        f"尾段输出幅度={np.mean(np.abs(out[-200:])):.3f}",
                data={"reference": ref, "tail_level": float(np.mean(np.abs(out[-200:]))),
                      "gain": float(agc.gain),
                      "source": "gr-analog/.../agc2.h:41-45,64-85"},
            )

        def _rational_resample(args):
            up = int(args.get("interpolation", 2))
            down = int(args.get("decimation", 1))
            n = int(args.get("n", 2048))
            f0 = float(args.get("f0", 0.1))
            x = np.cos(2 * np.pi * f0 * np.arange(n))
            y = RationalResampler(up, down).process(x)
            return ToolResult(
                success=True,
                content=f"RationalResampler {up}/{down}: {n} → {len(y)} 点 "
                        f"(Kaiser β=7.0, fractional_bw=0.4)",
                data={"interp": up, "decim": down, "n_in": n, "n_out": int(len(y)),
                      "beta": 7.0, "fractional_bw": 0.4,
                      "source": "gr-filter/lib/rational_resampler_impl.cc:55,68,248-256"},
            )

        def _pfb_resample(args):
            rate = float(args.get("rate", 0.75))
            n = int(args.get("n", 4000))
            f0 = float(args.get("f0", 0.3))
            nfilts = int(args.get("filter_size", 32))
            x = np.exp(2j * np.pi * f0 * np.arange(n))
            L = 257
            t = np.arange(L) - (L - 1) / 2
            taps = np.sinc(0.5 * t) * np.hanning(L)
            y = PFBArbResampler(rate=rate, taps=taps, filter_size=nfilts).process(x)
            return ToolResult(
                success=True,
                content=f"PFBArbResampler rate={rate}: {n} → {len(y)} 点 "
                        f"(比率 {len(y)/n:.3f})",
                data={"rate": rate, "n_in": n, "n_out": int(len(y)),
                      "ratio": len(y) / n, "filter_size": nfilts,
                      "source": "gr-filter/lib/pfb_arb_resampler.cc:100,148-206"},
            )

        self.register(
            name="fir_filter",
            description="FIR 滤波：抽头卷积，支持实数/复数（依据公开 DSP 方法实现，输出==numpy.convolve(x,taps)）。",
            parameters={"type": "object", "properties": {
                "taps": {"type": "array", "items": {"type": "number"}, "description": "FIR 抽头系数"},
                "signal": {"type": "array", "items": {"type": "number"}, "description": "输入样本"},
            }, "required": ["taps"]},
            handler=_fir_filter,
            category="dsp",
        )
        self.register(
            name="fft_filter",
            description="overlap-add 快速卷积 FFT 滤波（长抽头高效，依据公开 DSP 方法实现）。fftsize=2·2^ceil(log2(ntaps))。",
            parameters={"type": "object", "properties": {
                "taps": {"type": "array", "items": {"type": "number"}, "description": "FIR 抽头"},
                "n": {"type": "integer", "minimum": 1, "maximum": 1000000,
                      "description": "测试信号长度", "default": 1024},
            }, "required": ["taps"]},
            handler=_fft_filter,
            category="dsp",
        )
        self.register(
            # 不能叫 agc_process：gqrx_receiver 注册的同名工具（输入真实 IQ、
            # 返回处理前后 RMS）在启动期后注册，会把这个 AGC2 演示覆盖掉
            # （2026-12-11 启动期重名扫描发现）。改名保留两条不同能力。
            name="agc2_process",
            description=("AGC2（attack/decay 自动增益控制，依据教材 DSP 方法实现）："
                         "对内置的两段合成测试信号（前半 0.2、后半 3.0）逐样本收敛到 "
                         "reference，返回尾段输出幅度与增益。**输入是合成演示信号，不是"
                         "真实 IQ**；处理真实样本请用 agc_process(iq)。"),
            parameters={"type": "object", "properties": {
                "reference": {"type": "number", "description": "目标输出幅度", "default": 1.0},
                "attack_rate": {"type": "number", "default": 0.1},
                "decay_rate": {"type": "number", "default": 0.01},
            }, "required": []},
            handler=_agc_process,
            category="dsp",
        )
        self.register(
            name="rational_resample",
            description="有理重采样：interpolation/decimation 倍插值/抽取，Kaiser 窗抗混叠(β=7.0)（依据公开多速率 DSP 方法实现）。",
            parameters={"type": "object", "properties": {
                "interpolation": {"type": "integer", "default": 2},
                "decimation": {"type": "integer", "default": 1},
                "f0": {"type": "number", "description": "测试单音归一化频率", "default": 0.1},
                "n": {"type": "integer", "description": "测试信号长度", "default": 2048},
            }, "required": []},
            handler=_rational_resample,
            category="dsp",
        )
        self.register(
            name="pfb_resample",
            description="多相任意重采样：任意 rate=out/in，多相滤波器组+微分线性插值，无混叠（依据公开多速率 DSP 方法实现）。",
            parameters={"type": "object", "properties": {
                "rate": {"type": "number", "description": "输出/输入采样率比", "default": 0.75},
                "filter_size": {"type": "integer", "description": "多相分支数", "default": 32},
                "f0": {"type": "number", "default": 0.3},
                "n": {"type": "integer", "description": "测试信号长度", "default": 4000},
            }, "required": ["rate"]},
            handler=_pfb_resample,
            category="dsp",
        )

    def get_status_text(self) -> str:
        """获取人类可读的工具注册表状态。"""
        stats = self.get_stats()
        lines = [
            "=== MBDSDR 工具注册表 ===",
            f"已注册工具: {stats['registered_tools']} 个",
            f"可用工具: {stats['available_tools']} 个",
            f"调用统计: {stats['successful']} 成功 / {stats['failed']} 失败 "
            f"(成功率 {stats['success_rate']:.1%})",
        ]
        # 按类别分组
        categories = {}
        for name, tool in self.tools.items():
            cat = tool["category"]
            if cat not in categories:
                categories[cat] = []
            categories[cat].append(f"{name}{'' if tool['available'] else ' (不可用)'}")
        for cat, names in sorted(categories.items()):
            lines.append(f"  [{cat}] {', '.join(names)}")
        return "\n".join(lines)

    # ── Codec2 / FreeDV handlers ──────────────────────────────────────

    def _codec2_encode_handler(self, args: Dict[str, Any]) -> "ToolResult":
        """Codec2 encode handler."""
        import numpy as np
        from .codec2_lite import codec2_encode
        audio = np.array(args.get("audio", []), dtype=float)
        bits = codec2_encode(audio)
        return ToolResult(
            success=True,
            content=f"Codec2 encoded {len(audio)} samples → {len(bits)} bits ({len(bits)/0.04:.0f} bps)",
            data={"bits": bits.tolist(), "n_bits": len(bits)},
        )

    def _codec2_decode_handler(self, args: Dict[str, Any]) -> "ToolResult":
        """Codec2 decode handler."""
        import numpy as np
        from .codec2_lite import codec2_decode
        bits = np.array(args.get("bits", []), dtype=np.uint8)
        audio = codec2_decode(bits)
        return ToolResult(
            success=True,
            content=f"Codec2 decoded {len(bits)} bits → {len(audio)} audio samples",
            data={"audio": audio.tolist(), "n_samples": len(audio)},
        )

    def _freedv_modulate_handler(self, args: Dict[str, Any]) -> "ToolResult":
        """FreeDV modulate handler."""
        import numpy as np
        from .freedv_modem import freedv_modulate
        bits = np.array(args.get("bits", []), dtype=np.uint8)
        mode = args.get("mode", "700D")
        signal = freedv_modulate(bits, mode)
        return ToolResult(
            success=True,
            content=f"FreeDV {mode}: modulated {len(bits)} bits → {len(signal)} audio samples",
            data={"signal": signal.tolist(), "n_samples": len(signal)},
        )

    def _freedv_demodulate_handler(self, args: Dict[str, Any]) -> "ToolResult":
        """FreeDV demodulate handler."""
        import numpy as np
        from .freedv_modem import freedv_demodulate
        signal = np.array(args.get("signal", []), dtype=float)
        mode = args.get("mode", "700D")
        bits, snr = freedv_demodulate(signal, mode)
        return ToolResult(
            success=True,
            content=f"FreeDV {mode}: demodulated {len(signal)} samples → {len(bits)} bits (SNR est: {snr:.1f} dB)",
            data={"bits": bits.tolist(), "n_bits": len(bits), "snr": snr},
        )

    # ── HD Radio (NRSC-5) handlers ──────────────────────────────────────

    @staticmethod
    def _iq_to_complex(args: Dict[str, Any]) -> "np.ndarray":
        import numpy as np
        raw = np.array(args.get("iq", []), dtype=float)
        if raw.size == 0:
            return np.empty(0, dtype=complex)
        if raw.size % 2 == 0:
            return (raw[0::2] + 1j * raw[1::2]).astype(complex)
        return raw.astype(complex)

    def _hdradio_ofdm_demod_handler(self, args: Dict[str, Any]) -> "ToolResult":
        import numpy as np
        from . import nrsc5_lite as N
        iq = self._iq_to_complex(args)
        if iq.size == 0:
            return ToolResult(success=False, content=(
                "空 IQ 输入：请通过 iq 参数提供复数采样（实部/虚部交替的数字数组）。"
                "HD Radio (NRSC-5) 需 744 kHz 基带 IQ，采样不足一个 OFDM 符号时同样无法解调。"))
        res = N.hdradio_ofdm_demod(iq)
        return ToolResult(
            success=True,
            content=f"HD Radio OFDM: {len(iq)} 采样 → {len(res['bits'])} bits "
                    f"(FFT={res['fft_size']}, CP={res['cp']}, data_carriers={res['data_carriers']})",
            data={"bits": res["bits"].tolist(), "n_bits": len(res["bits"]),
                  "sym_offset": int(res["sym_offset"])},
        )

    def _hdradio_frame_parse_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from . import nrsc5_lite as N
        data = bytes(args.get("data", []))
        res = N.hdradio_frame_parse(data)
        return ToolResult(
            success=True,
            content=f"HD Radio 帧: 提取 {res['psd_count']} 条 PSD 文本: {res['titles']}",
            data=res,
        )

    def _hdradio_decode_iq_handler(self, args: Dict[str, Any]) -> "ToolResult":
        from . import nrsc5_lite as N
        iq = self._iq_to_complex(args)
        if iq.size == 0:
            return ToolResult(success=False, content=(
                "空 IQ 输入：请通过 iq 参数提供复数采样（实部/虚部交替的数字数组）。"
                "HD Radio (NRSC-5) 需 744 kHz 基带 IQ，采样不足一个 OFDM 符号时同样无法解调。"))
        res = N.hdradio_decode_iq(iq)
        return ToolResult(
            success=True,
            content=f"HD Radio 接收: {res['n_bits']} bits (FFT={res['fft_size']})。"
                    f" HDC 音频为骨架，需外部 HE-AAC v2 库。",
            data=res,
        )
