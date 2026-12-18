# SPDX-License-Identifier: MIT
"""
「怎么办」条目（帮助面板第三页的数据层）
==========================================

条目来源不是手写错误清单：现象与原因**逐字取自**
``mbdsdr_ai/error_catalog.py`` 的 ``ERRORS[code].message / .meaning``。
本模块只做三件事：

  * 挑出 15 条最高频/最高价值的错误码（``CURATED_CODES``）；
  * 把「桌面 UI 真会渲染 code 字面量或目录 message 原文」的错误码按族补成条目
    （``VISIBLE_BY_FAMILY``，现象/原因仍逐字取自目录）；
  * 给每条写「下一步」——必须点到具体控件名或设置项键名，禁止
    「请检查配置 / 请排查环境」这类空话（``validate_remedies`` 会红）。

搜索别名（``ALIASES``）只用用户口语补检索（「没声音」「静噪太紧」），
不改变条目的现象/原因原文。
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mbdsdr_ai.error_catalog import ERRORS  # noqa: E402

#: 15 条最高价值条目：连接/设备/音频/采样率/存储/网络/AI/弱信号
CURATED_CODES: Tuple[str, ...] = (
    "not_connected",
    "device_not_found",
    "device_busy",
    "usb_permission",
    "usb_disconnected",
    "no_audio_output",
    "sample_rate_not_supported",
    "frequency_out_of_range",
    "driver_not_found",
    "missing_dependency",
    "network_unreachable",
    "network_timeout",
    "disk_full",
    "not_writable",
    "api_key_not_set",
    "empty_signal",
)

#: 错误码 → 界面分组（只用于树形分组，不是错误分类的第二份事实源）
GROUP_OF: Dict[str, str] = {
    "not_connected": "连接",
    "device_not_found": "连接",
    "device_busy": "连接",
    "usb_permission": "连接",
    "usb_disconnected": "连接",
    "no_audio_output": "音频",
    "sample_rate_not_supported": "设置",
    "frequency_out_of_range": "设置",
    "driver_not_found": "连接",
    "missing_dependency": "安装",
    "network_unreachable": "网络",
    "network_timeout": "网络",
    "disk_full": "录制",
    "not_writable": "录制",
    "api_key_not_set": "AI",
    "empty_signal": "信号",
}

#: 错误码 → 下一步（具体到控件名 / 设置项键名）
NEXT_STEPS: Dict[str, str] = {
    "not_connected": (
        "顶栏点「连接」（Ctrl+Shift+O，等同「文件」→「连接设备...」）选中你的 SDR；"
        "连上后「控制」面板的调谐 / 增益 / 静噪才会解除置灰。"),
    "device_not_found": (
        "插好 USB 后重新点「连接设备...」枚举；RTL-SDR 需先用 Zadig 安装 "
        "WinUSB 驱动（macOS 可 brew install librtlsdr，用 ioreg -p IOUSB -l -w 0 复核），"
        "远端设备在设备对话框选「远程 rtl_tcp 源」。"),
    "device_busy": (
        "先关掉占用设备的其它程序（SDR++ / SDR# / rtl_tcp 服务），再点"
        "「连接设备...」；仍失败就拔插 USB 后重新枚举。"),
    "usb_permission": (
        "Linux 在终端执行 sudo cp rtl-sdr.rules /etc/udev/rules.d/ 后拔插 "
        "USB，再点「连接设备...」；Windows 打开 Zadig 给 RTL2838 装 WinUSB "
        "驱动，装完在「连接设备...」里重新枚举；macOS 无需 udev/Zadig，"
        "装 librtlsdr（brew install librtlsdr），LIBUSB_ERROR_ACCESS 多为设备被占用。"),
    "usb_disconnected": (
        "重新插好 USB 线，等两秒后点「连接设备...」重新枚举；连接恢复后"
        "再点「开始/停止录音」。"),
    "no_audio_output": (
        "在「设备」页签「输出设备」下拉框选「系统默认」或扬声器；"
        "仍未出声就看「控制」面板的音量与静噪门限。"),
    "sample_rate_not_supported": (
        "在「控制」面板把「采样率」下拉框降到设备支持的档位（如 2.048 MS/s）；"
        "调谐步进可在「设置」→「接收与频谱」里「调谐步进」那一行的下拉框"
        "调整（1 Hz～1 MHz）。"),
    "frequency_out_of_range": (
        "把频率改回设备标称范围：在「控制」面板的「频率」输入框直接输入，或点"
        "「-」「+」按钮按当前步进微调；书签里的超范围频率也要一并改掉。"),
    "driver_not_found": (
        "RTL-SDR 用 Zadig 安装 WinUSB 驱动，装完在「连接设备...」里重新枚举"
        "（macOS: brew install librtlsdr）；"
        "驱动未装好前界面会如实显示无设备，不会伪造信号。"),
    "missing_dependency": (
        "把缺失的内置模块文件恢复到程序目录后重启；若只想先录音，在「设置」"
        "→「数据与操作」点「选择目录…」指到可写目录再试。"),
    "network_unreachable": (
        "检查网络或 DNS 后重试「更新卫星 TLE」；rtl_tcp 远端连不上时，在设备"
        "对话框选「远程 rtl_tcp 源」并填对方 IP 与端口。"),
    "network_timeout": (
        "先确认网络/DNS 与系统代理可用，再重试「更新卫星 TLE」；远端 rtl_tcp 超时"
        "就在设备对话框选「远程 rtl_tcp 源」，确认对方 IP 与端口可达后再连。"),
    "disk_full": (
        "清理磁盘后，在「设置」→「数据与操作」点「选择目录…」换到"
        "剩余空间更大的盘，再点「开始/停止录音」。"),
    "not_writable": (
        "在「设置」→「数据与操作」点「选择目录…」指到有写权限的"
        "位置（如 文档/MBDSDR），不要选 Program Files。"),
    "api_key_not_set": (
        "在「AI 助手」页签点「配置」填入模型 API Key（存到 ~/.mbdsdr/config.json，"
        "保存即生效）；不看 AI 时可以先忽略，频谱与音频不依赖它。"),
    "empty_signal": (
        "先在「频谱」页签确认有信号，再把「控制」面板的「静噪门限」往左调松；"
        "勾选「自动」时门限按默认值 `squelch_default_db` 生效。"),
}

#: 用户口语检索别名（只补搜索，不改现象/原因原文）
ALIASES: Dict[str, Tuple[str, ...]] = {
    "not_connected": ("连不上", "没连上", "灰色的"),
    "device_not_found": ("找不到设备", "没有设备", "识别不到"),
    "device_busy": ("设备被占用", "打不开设备"),
    "usb_permission": ("没权限", "权限不足", "打不开设备"),
    "usb_disconnected": ("掉了", "掉线", "拔了"),
    "no_audio_output": ("没声音", "没有声音", "听不到声音"),
    "sample_rate_not_supported": ("采样率", "改采样率失败"),
    "frequency_out_of_range": ("调不过去", "频率超范围"),
    "driver_not_found": ("没驱动", "驱动没装"),
    "missing_dependency": ("缺模块", "模块缺失"),
    "network_unreachable": ("连不上服务器", "rtl_tcp 连不上", "网络不可达"),
    "network_timeout": ("超时", "TLE 更新失败"),
    "disk_full": ("磁盘满", "空间不足"),
    "not_writable": ("没有写权限", "权限不足", "写不进去"),
    "api_key_not_set": ("没配 Key", "模型不能用"),
    "empty_signal": ("静噪", "静噪太紧", "没声音", "信号太弱"),
    "decoder_not_streamable": ("没有流式", "只能文件解码", "流式启动失败"),
}

#: 「桌面 UI 真会渲染 code 字面量或目录 message 原文」的目录错误码，按族共享
#: 一条具体下一步。
#:
#: 判据（逐条链路证据见回报）：AI 助手步骤卡在 ai_panel._append_step_card
#: 渲染 ``错误 {step.error}``，``step.error`` 就是 ToolResult.error 的 code
#: 原文；状态面板解码卡在 status_panel.format_decode_result 渲染
#: ``错误码 {code}: ...``。这两条显示 code 字面量。
#:
#: 2026-11-05 追加两条 message 通道（用户看不到 code，但看得到目录 message
#: 原文，同样算「用户可见」）：
#:   * 状态栏：SDRBackend 调谐/采样率/增益/带宽/多普勒失败时把
#:     ``status.error = user_message(code)``，main_window._on_health_tick
#:     经 _handle_backend_lost 用状态栏 ``设备已断开：{message}`` 显示原文；
#:   * AI 对话：model_manager 失败时返回 ``error = user_message(code)``，
#:     ai_panel._on_ai_response 渲染 ``[错误] {error}``；工具失败且正文为空时
#:     tool_registry 用 user_message("missing_error_detail") 兜底正文，步骤卡
#:     摘要显示该 message。
#: 其余 code 只出现在日志/库 API/服务端返回值/MCP 客户端，仍登记为「不出入口」。
VISIBLE_BY_FAMILY: Dict[str, Tuple[str, ...]] = {
    "工具参数": (
        "tool_not_found", "tool_unavailable", "invalid_arguments_type",
        "invalid_arguments", "missing_required_params", "param_type_mismatch",
        "param_out_of_range", "param_not_in_enum", "invalid_json_arguments",
        "invalid_rs_shape", "empty_taps",
    ),
    "工具执行": (
        "handler_error", "exception", "empty_result_without_reason",
        "compose_failed", "gimbal_stop_failed", "no_rssi",
        "offline_or_api_error", "recording_not_found", "subagent_not_found",
        # fy3_pass_curve / lro_track 在配置存在但读不出来时返该码，AI 步骤卡
        # 渲染 ``错误 {code}``，因此必须给「怎么办」。
        "station_config_unreadable",
        # sdr_* 写工具在设备会话进行中返该码；tool_registry 的 hook 否决
        # 返 hook_vetoed——两者同样在 AI 步骤卡渲染 code 字面量。
        "device_session_locked", "hook_vetoed",
    ),
    "AI 会话": ("agent_busy", "cancelled", "subagent_depth_exceeded"),
    "设备能力": (
        "device_unavailable", "ptt_not_on", "capability_unknown", "NEED_HW",
    ),
    "解码工具": (
        "invalid_vcdu", "decode_failed", "unknown_device", "doppler_failed",
        "ogn_decode_failed", "schedule_failed", "meta_failed", "bad_hex",
        # P0-03 起 start_decoder 对流式入口缺失的模式返该码，AI 步骤卡会
        # 显示 code 字面量（tool 失败路径），因此必须给「怎么办」。
        "decoder_not_streamable",
    ),
    # 天空/校准工具（sky_tools / sky_calibration）失败时把 code 放进
    # ToolResult.error，AI 步骤卡渲染 ``错误 {code}``；2026-11-19 补登这批
    # 已在 error_catalog 的真实码，逐码写可执行动作（校准码的修法彼此不同）。
    "天文校准": (
        "invalid_jd", "jd_out_of_range", "bad_input", "too_few_points",
        "pathological", "residual_too_large", "invalid", "bad_path",
        "write_failed", "unreadable", "unsupported_version",
    ),
    # 状态面板解码卡显式映射了这 15 个 code（DECODE_ERROR_LABELS）。
    "解码结果": (
        "unknown_mode", "missing_sample", "unsupported_format",
        "decode_error", "not_implemented",
        "crc_failed", "insufficient_samples", "invalid_input", "invalid_wav",
        "no_frame_recovered", "nothing_detected", "preamble_not_found",
        "sample_rate_mismatch", "truncated_frame",
        "signal_present_no_frame",
    ),
    # 状态栏 message 通道：sdr_backend 设置 status.error = user_message(code)，
    # main_window._handle_backend_lost 显示「设备已断开：{message}」。
    "设备调谐": (
        "sdr_set_frequency_failed", "sdr_set_sample_rate_failed",
        "sdr_set_gain_failed", "sdr_set_bandwidth_failed",
        "sdr_set_agc_failed", "sdr_frequency_out_of_range",
        "doppler_compensation_failed",
    ),
    # AI 对话 message 通道：model_manager 返回 error=user_message(code)，
    # ai_panel 在对话区显示「[错误] {error}」。
    "AI 模型": (
        "llm_offline", "llm_rate_limited", "llm_http_4xx", "llm_http_5xx",
        "llm_timeout", "llm_unreachable", "llm_unexpected",
    ),
    # AI 步骤卡 message 通道：tool_registry 对「失败且正文为空」用
    # user_message("missing_error_detail") 补正文，步骤卡摘要显示该 message。
    "工具结果": ("missing_error_detail",),
    # 状态栏错误码通道：main_window 在「设备已断开 / 数据流中断」时同时显示
    # status.error_code（rtl_tcp/SpyServer 由 link_state 类别映射得到）。
    "接入链路": (
        "link_timeout", "link_refused", "link_half_open", "link_reset",
        "buffer_overflow",
    ),
    # 设备接入/热插拔：owner_registry_unavailable 由 DeviceManager 在打开设备
    # 时抛出（目录 message 会随连接失败原文进入状态栏）；usb_probe_failed 的
    # message 由「设备」面板状态行与悬停详情原样渲染。两者的补救动作不同，
    # 逐码写在 CODE_NEXT_STEPS，避免把「登记表不可读」误当成「设备被占用」。
    "设备接入": ("owner_registry_unavailable", "usb_probe_failed",
                 "read_error", "short_read"),
    # TLE 抓取族：状态栏 ``_on_tle_update_result`` 走
    # ``tle_fetch.tle_refresh_status_text`` 渲染
    # ``TLE 在线更新失败（{code}：{label}）：{reason}；建议：{action}``，
    # 过境面板 ``new_spacetime_panel._compute_refresh`` 渲染
    # ``未获取 TLE：{code}：{label} — {reason}；建议：{action}``——
    # 两条通道都显示 code 字面量，用户会拿码来查帮助。
    # 修法各不相同（限流等退避、4xx 换星、5xx 等服务端、解析失败换源），
    # 因此逐码写在 CODE_NEXT_STEPS。
    "TLE 抓取": (
        "rate_limited", "http_4xx", "http_5xx", "network_other",
        "parse_failure", "empty_response", "tle_unknown",
        # 无 TLE 时过境/跟踪工具直接失败，AI 步骤卡与状态栏都会显示码原文；
        # 修法是刷新星历或导入用户 TLE，不是重试同一个空缓存。
        "no_tle",
    ),
    # 手机/头显工具经 AI 步骤卡返回 code；HTTP/IMU/回执等 access 层协议码
    # 仍由 error_remedy 登记为无桌面入口，不混进这一族。
    "设备协同": (
        "gateway_not_configured", "bad_gateway_response",
        "gateway_unreachable", "capture_fetch_failed",
        "capture_length_mismatch", "capture_sha256_mismatch",
        "capture_not_found", "bad_frame_id", "bad_history_limit", "bad_limit",
    ),
    # 指向会话的每个失败阶段需要不同动作；机械安全码在 CODE_NEXT_STEPS
    # 单独给出立即停止/人工接管步骤。
    "指向会话": (
        "session_active", "bad_request", "coarse_not_dispatched",
        "mount_capability_missing", "fine_not_dispatched", "abort_failed",
        "coarse_timeout", "fine_timeout", "bad_solver_result",
        "solver_exception", "driver_exception", "wrong_stage",
    ),
    # 过境捕获与录制工具的 code 会出现在 AI 步骤卡；报告/状态恢复失败
    # 不能按普通录制失败处理。
    "真实捕获": (
        "hardware_unavailable", "capture_exception", "report_write_failed",
        "recorder_failed", "audio_recorder_failed", "restore_failed",
        "recorder_close_failed",
    ),
}

#: 每个族一条「下一步」：必须点到具体控件名，禁止空话。
VISIBLE_NEXT_STEPS: Dict[str, str] = {
    "工具参数": (
        "在「AI 助手」页签把任务拆成单个工具调用，按「能力目录」里的参数名、"
        "类型与取值范围重发；不要原样重复同一组坏参数。"),
    "工具执行": (
        "在「AI 助手」页签改用「能力目录」里标记已接线的工具重试；涉及硬件的"
        "先在顶栏点「连接」确认设备在线。"),
    "AI 会话": (
        "在「AI 助手」页签等当前这一轮跑完后再发送同一条指令，"
        "避免在上一轮未结束时连续追问。"),
    "设备能力": (
        "先在顶栏点「连接」连上真实设备并核对采样率/增益读数；"
        "无硬件时改用「能力目录」里标注只读的工具，不要伪造发射或采样。"),
    "解码工具": (
        "在「AI 助手」页签改用「能力目录」里已接线的解码工具，并把输入换成"
        "完整样本；采样率与增益到「控制」页签核对后重试。"),
    "天文校准": (
        "在「AI 助手」页签按「能力目录」的校准参数重发：先确认儒略日是数值、"
        "校准点至少两个且方向不过近，再核对档案版本与路径；涉及站址的到"
        "「设置」页的「观测地点纬度」「观测地点经度」核对后重试。"),
    "解码结果": (
        "在「状态」页签看「解码结果」卡片，换用可用模式或完整样本；采样率到"
        "「控制」页签核对后重试。"),
    "设备调谐": (
        "先在顶栏点「连接」确认设备在线；频率/采样率/增益超出"
        "设备能力就改回设备支持的值，仍失败则断开重连后再试一次。"),
    "设备接入": (
        "在「设备」面板点「刷新」核对在位状态并看状态行原文；"
        "仍失败就点「查看诊断」把日志反馈开发者，不要按设备被占用的提示去关闭其它程序。"),
    "AI 模型": (
        "在「AI 助手」页签点「配置」核对 API Key 与模型名；限流或 5xx 等几分钟"
        "再发同一条指令，4xx 先改模型名或重新填 Key 后重试。"),
    "工具结果": (
        "在「AI 助手」页签展开该步骤卡看返回码，按「能力目录」改用同一能力的"
        "具体工具重发；连续两次空结果就停止重试并记录步骤卡内容。"),
    "接入链路": (
        "先在顶栏点「连接」重连；rtl_tcp 确认启动命令 `rtl_tcp -a <本机IP> -p <端口>` "
        "仍在跑、SpyServer 确认端口号；防火墙放行本机 IP。数据流中断但连接未断时"
        "先等两倍心跳（10s）看是否自动恢复，仍无数据再重连。"),
    "TLE 抓取": (
        "在「卫星跟踪」页签点「更新 TLE」（等同「工具」→「更新卫星 TLE」）重试；"
        "失败会带码与原因显示在状态栏，按码处理，别把失败当成星历已更新。"),
    "设备协同": (
        "先打开「文件」→「多设备网关（配对）...」，确认网关已启动且手机/"
        "头显仍在同一网络；再回到「AI 助手」页签按步骤卡中的 frame/command ID "
        "重新查询或传输，不要复用已失效的 ID。"),
    "指向会话": (
        "先在「AI 助手」页签查询当前指向阶段，按粗指向确认、真实星点解算、"
        "精修确认的顺序继续；涉及机械异常时先在设备本地停止云台，再打开"
        "「设备」面板核对连接，未确认安全前不要重新下发指向。"),
    "真实捕获": (
        "先在顶栏点「连接」确认 SDR 在线，再到「设置」→「数据与操作」点"
        "「选择目录…」核对可写位置和剩余空间；回到「卫星跟踪」页签重新规划前，先查看"
        "步骤卡保留的原始错误，不完整录制不得标为成功。"),
}

#: 解码结果族里原因码各异，「下一步」逐码写具体动作（族级一条盖不住：
#: 采样率档位、样本长度、CRC 是三种完全不同的修法）。
CODE_NEXT_STEPS: Dict[str, str] = {
    "device_session_locked": (
        "先在「设备」面板断开（结束会话）再重新下发这次写操作；会话进行中别并发"
        "改采样率/增益/PPM/带宽，也不要绕过面板直接写后端。"),
    "hook_vetoed": (
        "在「AI 助手」页签看步骤卡里的否决原因，按提示调整 `pre_tool_use` 钩子或 "
        "~/.mbdsdr/hooks.json 规则后再调用；改规则前别原样重发同一被否决调用。"),
    "owner_registry_unavailable": (
        "到「设备」面板点「查看诊断」按提示修复或移除占用登记文件（下次启动会重建）；"
        "不要按设备被占用的提示去关闭其它程序——两件事的补救动作不同。"),
    "usb_probe_failed": (
        "拔插一次设备看「设备」面板状态行是否恢复；持续失败时拔插只能按枚举判断"
        "（可能把被占用误报成已拔出），点「查看诊断」把日志反馈开发者。"),
    "read_error": (
        "在「设备」面板点「刷新」重新枚举；拔插 USB 并重新连接后再采集，"
        "持续读失败就换一个 USB 口。"),
    "short_read": (
        "在「设备」面板点「刷新」后拔插 USB 重新连接；短读按设备断开处理，"
        "不当作正常数据使用。"),
    "subagent_depth_exceeded": (
        "在「AI 助手」页签让主助手一次完成任务，减少子代理嵌套层数；"
        "不要用子代理再创建子代理。"),
    "crc_failed": (
        "「控制」页签降低解调带宽并提高增益，改善天线后重录；"
        "APRS 类录满一整帧（实战建议 ≥5s），ADS-B 保持 1090MHz 与 fs=2 MS/s 或 4 MS/s。"),
    "insufficient_samples": (
        "点「工具」菜单的「开始/停止录音」（Ctrl+R）延长录制时长到至少一整帧再"
        "重试（代码按最短一帧校验：APRS 0.2s，FT4 75s 整帧）。"),
    "invalid_input": (
        "按步骤卡返回的错误信息修正参数，再到「控制」页签核对解调模式后重试，"
        "不要原样重复同一组参数。"),
    "invalid_wav": (
        "换用 16-bit PCM 单声道 WAV（或先修复容器）后重新解码，"
        "结果在「状态」页签的「解码结果」卡里看。"),
    "no_frame_recovered": (
        "补足样本并提高信噪比（「控制」页签加增益、换更好的天线）后重试。"),
    "nothing_detected": (
        "「控制」页签核对频点与增益，确认真有信号后再重试；"
        "没有信号时不要继续重试。"),
    "preamble_not_found": (
        "在「控制」页签核对频点与采样率（ADS-B 需 fs=2 MS/s 或 4 MS/s），"
        "确认信号存在后再重试。"),
    "signal_present_no_frame": (
        "有信号但解不出：在「控制」页签核对调制方式与频偏，再确认协议前导"
        "（ACARS 需 SYN,SYN,SOH）后重试；别把 0 帧当成解成功。"),
    "sample_rate_mismatch": (
        "在「控制」页签把采样率改成解码器要求的整数倍档位（如 ADS-B 用 "
        "2 MS/s 或 4 MS/s，即 1 MS/s 的整数倍）后重新录制，不要让它静默取整。"),
    "truncated_frame": (
        "点「工具」菜单的「开始/停止录音」延长采集时长，保证覆盖完整的一帧后再重试。"),
    "decoder_not_streamable": (
        "该模式只有文件级解码：点顶栏「回放」（Ctrl+Shift+R）载入已录制的 "
        ".iq/.wav 文件离线解码；要实时流式只能切到「ADS-B 航路」或「APRS "
        "数据包」面板用 adsb/rds 两种模式，其余模式走 `--decode-file` 命令行。"),
    "station_config_unreadable": (
        "先分清“坏了”与“没配”：到「设置」页「天文观测」把"
        "「观测地点纬度」「观测地点经度」输入框重新填成合法数字；"
        "若配置文件本身损坏（JSON 语法错/不是对象/字段类型非法），"
        "修好 ~/.mbdsdr/config.json 或删掉损坏文件后再重填。"),
    # ── 天文校准族：逐码写修法（儒略日、点数、几何、档案 schema 各不相同）──
    "invalid_jd": (
        "在「AI 助手」页签让调用方把 jd_ut1 传成数值型儒略日（如 2460000.5），"
        "不要传字符串或本地时间。"),
    "jd_out_of_range": (
        "把 jd_ut1 调到 2460000.5–2524593.5（2000-01-01 至 2100-01-01）之间，"
        "再从「AI 助手」页签重发天空工具调用。"),
    "bad_input": (
        "在「AI 助手」页签按「能力目录」的参数说明修正校准点、设备名或视场后重试，"
        "不要传空值或非法枚举。"),
    "too_few_points": (
        "在「AI 助手」页签补足至少两个夹角 ≥5° 的不同方向校准点后重新校准。"),
    "pathological": (
        "换两个夹角足够大、不接近天顶的校准方向，再从「AI 助手」页签重新校准。"),
    "residual_too_large": (
        "核对观测目标后从「AI 助手」页签重新校准；残差仍超阈值就换更准的目标，"
        "不要放大阈值硬存。"),
    "invalid": (
        "按 schema v1 在「AI 助手」页签补齐版本、设备名、视场、偏置、时间戳与"
        "来源后重新导出校准档案。"),
    "bad_path": (
        "在「AI 助手」页签传入非空文件路径后重试；目录不存在会在写入时创建。"),
    "write_failed": (
        "检查目标目录写权限与磁盘空间后在「AI 助手」页签重试；原文件未被改动。"),
    "unreadable": (
        "检查校准档案的文件权限与编码后在「AI 助手」页签重试，必要时重新导出档案。"),
    "unsupported_version": (
        "用本机支持的 schema 版本重新导出校准档案，再从「AI 助手」页签重试；"
        "不要手改原文件的版本号。"),
    # ── TLE 抓取族：逐码与 tle_fetch.failure_copy 的 action 对齐 ──────
    "rate_limited": (
        "这是 TLE 源返回 429 限流，不是本机故障：等退避结束（首次约 1 分钟，"
        "源给了 Retry-After 就按它延长）后再在「卫星跟踪」页签点「更新 TLE」；"
        "连续点只会继续被拒。"),
    "http_4xx": (
        "源拒绝了这次请求；若状态栏标签写着星历不存在，说明该 NORAD 编号在源里"
        "没有数据，别反复重试——在「卫星跟踪」页签换一颗目录内的卫星，或等该对象"
        "重新入源后再点「更新 TLE」。"),
    "http_5xx": (
        "5xx 是 TLE 源服务端故障，不是本机问题：按退避时间（首次约 1 分钟，"
        "逐次翻倍）等够后再在「卫星跟踪」页签点「更新 TLE」；等待期间沿用缓存"
        "星历，可以继续跟踪。"),
    "network_other": (
        "先在「卫星跟踪」页签点「更新 TLE」重试；连续失败就换数据源——界面没有"
        "切换 TLE 源的下拉框，换源只能把 .tle 文件放进 ~/.mbdsdr/tle/ 后重启程序。"),
    "parse_failure": (
        "响应体不是合法两行根数（数据损坏）：在「卫星跟踪」页签再点一次「更新 TLE」；"
        "仍失败就换源，把 .tle 文件放进 ~/.mbdsdr/tle/ 后重启程序。"),
    "empty_response": (
        "源返回空响应，多是被请求的 NORAD 编号在源里没有数据：在「卫星跟踪」页签"
        "换一颗卫星后点「更新 TLE」；整批都空时先等一会儿再试，不要连续重试。"),
    "tle_unknown": (
        "这次刷新没拿到可判定的失败原因（常见于离线模式或缺依赖）：先确认网络"
        "可用，再在「卫星跟踪」页签点「更新 TLE」复现一次；仍只有这个码就把状态栏"
        "原文记下来反馈，别当成星历已过期。"),
    "no_tle": (
        "在「卫星跟踪」页签点「更新 TLE」联网刷新 TLE，或把 .tle 文件放进 "
        "~/.mbdsdr/tle/ 后重启程序；离线无缓存时如实显示无星历，"
        "不要用占位轨道算过境。"),
    # ── 设备协同：ID、传输完整性与网关版本分别处理 ─────────────────
    "gateway_not_configured": (
        "打开「文件」→「多设备网关（配对）...」，选好本机地址后启动网关，"
        "把对话框显示的 URL/token 配到调用方；不要用示例地址代替真实网关。"),
    "gateway_unreachable": (
        "在「文件」→「多设备网关（配对）...」确认网关正在监听，手机/头显与电脑"
        "处于同一网络并放行防火墙；再回「AI 助手」页签重试当前查询。"),
    "capture_not_found": (
        "在「AI 助手」页签先调用 phone_capture_list 刷新捕获列表，核对 frame_id "
        "是否已清理或仍在上传；确认有效 ID 后再取回原图。"),
    "bad_frame_id": (
        "在「AI 助手」页签先调用 phone_capture_list 获取当前设备的完整 frame_id，"
        "不要用文件名、目标名或空值代替，再重新请求原图。"),
    "capture_length_mismatch": (
        "在「文件」→「多设备网关（配对）...」确认连接稳定后重新下载完整原图；"
        "若仍截断，减少一次传输的图片大小，并保留步骤卡中的 frame_id 用于排查。"),
    "capture_sha256_mismatch": (
        "在手机端重新拍摄并上传，再回到「AI 助手」页签重新取回；不要跳过 SHA-256 "
        "校验，损坏图片不得用于测量、识别或导出观测产品。"),
    # ── 指向：每个阶段只允许真实状态推进，安全失败优先人工接管 ─────
    "session_active": (
        "在「AI 助手」页签先查询现有指向会话的 task_id；能继续就完成当前"
        "批准/解算阶段，确需取消时中止会话并等待设备停止确认，"
        "不要新建会话并发驱动同一支架。"),
    "bad_request": (
        "在「AI 助手」页签按能力目录补齐目标坐标、观测站、相机视场与时刻；"
        "到「设置」→「天文观测」核对「观测地点纬度」「观测地点经度」后重新发起。"),
    "coarse_not_dispatched": (
        "在「AI 助手」页签查询并核对粗指向方案，确认目标与安全范围后"
        "完成粗指向人工批准；未获批前设备不应运动。"),
    "fine_not_dispatched": (
        "先采集新帧并取得有效星点解算，再在「AI 助手」页签完成精修人工批准；"
        "没有真实解算残差时不要批准精修。"),
    "abort_failed": (
        "立即在云台/支架本地使用物理停止或断电等安全手段停止运动，再打开"
        "「设备」面板断开连接；未确认机械已停止前，不要从「AI 助手」页签重新下发指向。"),
    "coarse_timeout": (
        "先在设备本地确认云台没有继续运动并检查限位、供电与机械连接，再打开"
        "「设备」面板核对驱动状态；回到「AI 助手」页签查询原会话，不要直接宣称已对准。"),
    "fine_timeout": (
        "在「AI 助手」页签查询残差与最后一帧，到「设备」面板确认云台响应；"
        "重新拍帧解算后再批准精修，持续失败时中止会话并确认设备停止，再转人工对准。"),
    "bad_solver_result": (
        "在「AI 助手」页签查看解算残差、视场与星数，重新拍摄清晰星图并核对"
        "「设置」→「天文观测」中的站址；未达到残差门槛时不要保存校准或批准精修。"),
    "solver_exception": (
        "在「AI 助手」页签按步骤卡异常检查图像格式与解算依赖，重新拍帧后再解算；"
        "持续异常就改用星图面板手动认星，不要保存未经证实的校准结果。"),
    "driver_exception": (
        "立即在设备本地确认云台已停止，检查串口/网络、供电与协议后打开"
        "「设备」面板重新连接；确认可控后再从「AI 助手」页签查询或中止原会话。"),
    "mount_capability_missing": (
        "打开「设备」面板核对当前支架能力，改用支持绝对指向与状态查询的 Alpaca "
        "设备；若只有手动支架，就在「AI 助手」页签改用只读 sky 工具辅助人工寻星。"),
    "wrong_stage": (
        "在「AI 助手」页签先读取真实指向阶段与 task_id，再按粗指向批准、"
        "轮询、星点解算、精修批准的顺序执行对应动作，不要跳步。"),
    # ── 捕获：硬件、报告与恢复是三种不同故障 ───────────────────────
    "hardware_unavailable": (
        "在顶栏点「连接」枚举并连接真实 SDR，检查驱动和占用后再回「卫星跟踪」"
        "页签重新规划捕获；不要用合成 IQ 代替本次真实观测。"),
    "capture_exception": (
        "在顶栏点「连接」确认 SDR 在线，到「卫星跟踪」页签核对过境与 TLE，"
        "并在「设置」→「数据与操作」确认录制目录可写；保留已有日志后重新规划。"),
    "report_write_failed": (
        "到「设置」→「数据与操作」点「选择目录…」换到可写且空间充足的目录，"
        "再从「AI 助手」页签重新生成报告；原始 IQ 若已落盘，不要因报告缺失而删除。"),
    "recorder_failed": (
        "先在顶栏点「停止」并确认设备仍在线，到「设置」→「数据与操作」点"
        "「选择目录…」检查写入位置与磁盘速度；排除残留录制后再重新开始捕获。"),
    "audio_recorder_failed": (
        "在「设备」页签重新选择可用的音频输入/输出设备，并到「设置」→"
        "「数据与操作」点「选择目录…」核对写入位置；没有完整音频文件时不要生成解码产品。"),
    "restore_failed": (
        "立即在「控制」面板读取并手动恢复原频率、模式和增益，再到「设备」面板"
        "确认连接状态；实际值未恢复前，不要在「卫星跟踪」页签开始下一次捕获。"),
    "recorder_close_failed": (
        "在顶栏点「停止」并等待文件句柄释放，到「设置」→「数据与操作」点"
        "「选择目录…」确认写入位置；必要时关闭占用该 IQ 文件的其它程序，再校验文件完整性。"),
}

#: 上述各族的扁平索引（测试与映射完整性检查用）
VISIBLE_CODES: Tuple[str, ...] = tuple(
    code for codes in VISIBLE_BY_FAMILY.values() for code in codes)

#: 空话黑名单：出现即视为没给下一步
BANNED_PHRASES: Tuple[str, ...] = (
    "请检查配置", "请排查环境", "检查一下配置", "排查环境",
    "请自行排查", "重启试试", "多试几次",
)


@dataclass(frozen=True)
class Remedy:
    """一条「怎么办」：现象（界面原文）/ 可能原因 / 下一步。"""

    code: str
    group: str
    symptom: str
    cause: str
    next_step: str
    aliases: Tuple[str, ...] = ()


def _ui_keys_and_terms() -> Tuple[set, set]:
    """具体引用的合法词表：设置项键名 + 界面词汇（面板名/快捷键标签/设置标签）。"""
    from config_schema import ALL_ITEMS
    from panel_registry import registry
    from shortcuts import SHORTCUTS

    terms = {p.name for p in registry().list()}
    terms |= {s.label for s in SHORTCUTS}
    terms |= {i.label for i in ALL_ITEMS if i.label}
    return {i.key for i in ALL_ITEMS}, terms


def concrete_refs(text: str, keys: set, terms: set) -> List[str]:
    """抽出「」引用与反引号键名，返回其中真正落在界面词表里的那些。"""
    quoted = re.findall(r"「([^」]+)」", text or "")
    backticked = re.findall(r"`([^`]+)`", text or "")
    found = []
    for tok in quoted:
        if any(tok in t or t in tok for t in terms if t):
            found.append(f"「{tok}」")
    for tok in backticked:
        if tok in keys:
            found.append(f"`{tok}`")
    return found


def validate_remedies(remedies: Sequence[Remedy],
                      keys: set | None = None,
                      terms: set | None = None) -> List[str]:
    """逐条校验三要素；返回问题列表（空 = 全过）。

    红线：``next_step`` 至少 8 字、不得含空话黑名单、必须引用具体控件名或
    设置项键名——三者缺一就返回错误，由测试变红。
    """
    if keys is None or terms is None:
        keys, terms = _ui_keys_and_terms()
    problems: List[str] = []
    for r in remedies:
        step = (r.next_step or "").strip()
        if len(step) < 8:
            problems.append(f"{r.code}: 下一步不足 8 字：{step!r}")
            continue
        banned = [p for p in BANNED_PHRASES if p in step]
        if banned:
            problems.append(f"{r.code}: 下一步是空话 {banned}：{step}")
            continue
        if not concrete_refs(step, keys, terms):
            problems.append(
                f"{r.code}: 下一步没有具体控件名/设置项键名：{step}")
        if not (r.symptom or "").strip():
            problems.append(f"{r.code}: 缺现象原文")
        if not (r.cause or "").strip():
            problems.append(f"{r.code}: 缺可能原因")
    return problems


def build_remedies() -> List[Remedy]:
    """从真实错误目录生成条目：15 条精选 + UI 可见码按族补齐。

    现象/原因一律逐字取 ``ERRORS[code].message / .meaning``；下一步按族
    复用一条具体指引。精选码若同时出现在可见族，只保留精选条目。
    """
    out: List[Remedy] = []
    for code in CURATED_CODES:
        spec = ERRORS[code]
        out.append(Remedy(
            code=code,
            group=GROUP_OF.get(code, "其他"),
            symptom=spec.message,
            cause=spec.meaning,
            next_step=NEXT_STEPS[code],
            aliases=ALIASES.get(code, ()),
        ))
    for group, codes in VISIBLE_BY_FAMILY.items():
        for code in codes:
            if code in CURATED_CODES:
                continue
            spec = ERRORS[code]
            out.append(Remedy(
                code=code,
                group=group,
                symptom=spec.message,
                cause=spec.meaning,
                next_step=(CODE_NEXT_STEPS.get(code)
                           or VISIBLE_NEXT_STEPS[group]),
            ))
    return out


def search_remedies(remedies: Sequence[Remedy], query: str) -> List[Remedy]:
    """按现象/原因/下一步/口语别名过滤（空关键词返回全部）。"""
    q = (query or "").strip().lower()
    if not q:
        return list(remedies)
    out = []
    for r in remedies:
        hay = " ".join((r.code, r.group, r.symptom, r.cause, r.next_step,
                        " ".join(r.aliases))).lower()
        if q in hay:
            out.append(r)
    return out
