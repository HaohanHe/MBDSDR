# SPDX-License-Identifier: MIT
"""
MBDSDR 设备状态面板
====================
连接状态、RSSI/SNR/S-meter、GPS 定位、IMU 9 轴数据、SDR 接收参数、
SDR 设备信息、UTC 时钟。

所有数值字段均从真实后端（mbdsdr_ai.sdr_backend.SDRBackend）读取；
无数据时一律显 "—"，绝不显示 0 或默认值伪装成有效读数。
"""

import datetime
import logging
import math

from PySide6.QtCore import Qt, Signal, Slot, QTimer
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QGroupBox, QGridLayout, QSizePolicy, QProgressBar, QTextEdit
)
from PySide6.QtGui import QFont

from tokens import tokens, ui_mono_family_css; from themes import qss_font_size
from mbdsdr_ai.squelch import margin_threshold_db
from mbdsdr_ai.link_status_text import (fix_age_note, fix_quality_note,
                                        fix_quality_is_non_satellite,
                                        fix_dimension_note)
from constants import format_sample_rate
from readouts import (
    EMPTY as _EMPTY,
    format_bandwidth_hz,
    format_dbfs,
    format_frequency_hz,
    format_gain_db,
    gain_differs,
    gain_not_applied_hint,
)

# 空态唯一记号（N-03）：不可用/未测到一律「—」，不再混用两套横线。
# 频率/带宽/电平/增益的格式化统一在 readouts（单一来源），这里不再内联。

logger = logging.getLogger(__name__)


def _fmt_number(value, digits: int, unit: str = "") -> str:
    """固定小数位 + 负零归零 + 缺失/NaN 显式空态（N-02/N-03）。

    同一控件的精度只由 ``digits`` 决定，不随数值大小改变；``-0.0``、``-0 Hz``
    这类「负零」先按半个末位归零，避免用户误读成反向偏移。
    """
    if value is None:
        return _EMPTY
    try:
        v = float(value)
    except (TypeError, ValueError):
        return _EMPTY
    if not math.isfinite(v):
        return _EMPTY
    if abs(v) < 0.5 * 10 ** (-digits):
        v = 0.0
    return f"{v:.{digits}f}{unit}"


# GNSS 天线告警（Task 106）：GPTXT 回包里的 open/short 才告警；ok/unknown 不报。
_GNSS_ANTENNA_ALARMS = {"open": "天线开路", "short": "天线短路"}

# SDR 读停顿（Task 107）：socket/USB 还在（connected=True）但设备读超时、
# 一直没样本时，连接行不能只写「已连接」——那会让人以为链路正常。
_SDR_STALLED_TEXT = "已连接 · 无样本（超时）"


def _valid_gnss_coordinates(lat, lon) -> bool:
    """只有有限且落在 WGS84 经纬度范围内的坐标才算有效定位。"""
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return False
    return (math.isfinite(lat) and math.isfinite(lon)
            and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0)


# MCP 固件状态里的 RSSI 是 SI4732 的 dBµV（0–127），不是 dBFS：
# ai-sdr-mini-kicad/ai_sdr_mini_firmware_v0.5_WebOTA.ino:336
#   state.si4732_rssi = resp[4];  // RSSI (0-127 dBuV)
# 该值是整数，固定 0 位小数；缺值一律「—」，不拿 0 冒充读数。
_MCP_RSSI_UNIT = "dBµV"


def _fmt_rssi_mcp(value) -> str:
    """MCP 固件 RSSI：dBµV、0 位小数，缺值「—」。"""
    txt = _fmt_number(value, 0)
    return _EMPTY if txt == _EMPTY else txt + " " + _MCP_RSSI_UNIT


# ---------------------------------------------------------------------------
# 读数来源口径（P2）：上屏的每个数都要能说清「从哪来、准不准」。
# 文案统一由 _provenance() 追加，面板各处只传常量，不再各自拼后缀。
# ---------------------------------------------------------------------------
_SRC_LOCAL_CLOCK = "本机时钟（未校准）"
_SRC_MEASURED = "实测"
_SRC_DEVICE = "设备报告"
_SRC_BACKEND = "后端报告"
_SRC_SETPOINT = "设定值"
_SRC_SMETER = "按 dBFS 校准参考"
_SRC_AUTO = "自动"
_SRC_USER = "用户配置"
#: GNSS 高度口径：GGA 第 9 字段是**海拔（相对大地水准面/MSL）**，不是椭球高。
#: 旧标签写成「GNSS 椭球高」是基准面写错（本仓 limitations-register 已登记
#: 「GNSS 海拔是 MSL、未做椭球高/正高换算」）；这里如实标 MSL，不做换算。
_SRC_GNSS_MSL = "GGA 海拔，MSL"
#: 2D 解（GSA mode2=2）只约束平面：GGA 里的高度是接收机原始值，不是解算高程
#: （常见是上次 3D 的残值或 0），不能沿用 MSL 那套「实测海拔」口径。
_SRC_GNSS_2D_ALT = "GGA 原始值，2D 解无高程约束"
_SRC_RECEIVER = "接收机报告"
_SRC_IMU_RAW = "未校准原始读数"

#: `SDRStatus.frequency_source` / `sample_rate_source` 的文件回放源词汇 → 上屏口径。
#: 文件源的 2.4 MS/s / 100 MHz 可能只是构造默认值，写成「设备报告」就是假读数。
_SRC_FILE_SOURCE = {
    "sidecar": "文件元数据",
    "wav_header": "wav 头",
    "explicit": "打开时指定",
    "default": "默认值，非文件元数据",
}
#: 设备侧来源词汇 → 上屏口径（request=只下发未回执，readback=设备回读）。
_SRC_DEVICE_SOURCE = {"request": _SRC_SETPOINT, "readback": _SRC_DEVICE}


def _readout_source(status, field: str, fallback: str) -> str:
    """按 status 的来源字段选上屏口径；认不出的值用调用点的旧标签（不猜）。"""
    src = str(getattr(status, field, "") or "").strip().lower()
    if src in _SRC_FILE_SOURCE:
        return _SRC_FILE_SOURCE[src]
    return _SRC_DEVICE_SOURCE.get(src, fallback)


def _provenance(text, source: str) -> str:
    """给读数追加中文来源后缀；空态原样返回，不把空值包装成读数。

    ``text`` 为空/已是空态（「—」）或文本本身就等于来源（如带宽的「自动」）
    时不做包装——宁可少一个后缀，也不把「没有读数」写成「—（实测）」。
    """
    if text is None:
        return _EMPTY
    txt = str(text)
    if txt in ("", _EMPTY):
        return _EMPTY
    if txt == source:
        return txt
    return f"{txt}（{source}）"


# ---------------------------------------------------------------------------
# S-meter 校准参考（业余无线电通用约定）
#   S9  = -73 dBFS（在 500 Hz 带宽内）
#   S0  = -127 dBFS
#   每个 S 点 = 6 dB
#   S9 以上用 "+xx dB" 表示
# ---------------------------------------------------------------------------
_S9_DBFS = -73.0
_S0_DBFS = -127.0
_DB_PER_S = 6.0
_LEVEL_MIN = -120.0
_LEVEL_MAX = 0.0


def _fmt_rate(hz):
    """采样率显示：唯一口径「MS/s」固定 3 位小数（U-03）。"""
    return format_sample_rate(hz)


def _fmt_squelch(squelch_db, applied_by="none", threshold_dbfs=None):
    """静噪读数：按「谁在生效」分支，只有绝对门才允许标 dBFS。

    ``SDRStatus.squelch_db`` 的语义是**余量刻度**（-100≈0 dB、-50≈6 dB、
    -20≈16 dB），不是绝对 dBFS；把它渲染成 "dBFS" 等于把两套语义混成一个
    数字。只有 ``squelch_threshold_dbfs``（真正下发的绝对门）才能标 dBFS。
    """
    by = str(applied_by or "none")
    if by == "cpp-auto":
        return "自动（底噪 +8 dB，C++ 内核）"
    if by == "cpp-manual":
        if threshold_dbfs is not None:
            try:
                return f"{float(threshold_dbfs):.0f} dBFS（C++ 手动门）"
            except (TypeError, ValueError):
                pass
        return "C++ 手动门（门限未回读）"
    if by != "desktop-margin" or squelch_db is None:
        # 非桌面余量、或从未设置过来源：不给数字戴任何单位帽子
        return "—"
    try:
        s = float(squelch_db)
    except (TypeError, ValueError):
        return "—"
    return f"{s:.0f}（{margin_threshold_db(s):.0f} dB 余量，桌面生效）"


def _dbfs_to_smeter(dbfs):
    """把 dBFS 映射到 S 表字符串。无值/非有限值（NaN/Inf）返回 '--'。

    NaN/Inf 必须走空态：int(round(nan)) 会抛 ValueError（"cannot convert float
    NaN to integer"），把 S-meter 整条刷新路径打断；静默夹到 0 又会显示满刻度
    S9+xx，等于把"没测出电平"伪装成"信号爆表"。两者都违反诚实红线。
    """
    if dbfs is None:
        return "—"
    try:
        dbfs = float(dbfs)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(dbfs):
        return "—"
    if dbfs >= _S9_DBFS:
        extra = dbfs - _S9_DBFS
        return f"S9 +{extra:.0f} dB"
    s = (dbfs - _S0_DBFS) / _DB_PER_S
    if s < 0:
        return "S0"
    return f"S{int(round(s))}"


# ===========================================================================
# 解码结果可视（P5.3）
#
# 解码输出（文本 / 报文 / 帧）原来只落在日志与工具返回值里，界面上看不见；
# 这里把 MCP Worker 已经送到本面板的 tool_result 接住：解码类工具的结果在
# 「解码结果」卡片里落地显示摘要 + 详情 + 诚实错误态，不新增页签、不改布局。
#
# 红线：只显示解码器真实给的东西。0 条就显示 0 条并给出原因码，绝不用
# 占位内容或「看起来成功」的状态伪装一次空解码。
# ===========================================================================
DECODE_TOOL_PREFIXES = ("sdr_decode_", "decode_")

# 错误码 → 人话（与 mbdsdr_ai.decode_router 的错误码一一对应）
DECODE_ERROR_LABELS = {
    "": "完成",
    "unknown_mode": "未知模式（能力表未登记）",
    "missing_dependency": "缺依赖（内置实现模块不可导入）",
    "missing_sample": "缺样本（输入捕获不存在）",
    "unsupported_format": "格式不支持",
    "decode_error": "解码失败",
    "not_implemented": "未接线（能力存在，通用入口未接）",
    "sample_rate_mismatch": "采样率不满足整数倍约束",
    "insufficient_samples": "样本不足一帧",
    "invalid_wav": "WAV 不可解析",
    "invalid_input": "输入或参数非法",
    "param_not_in_enum": "参数不在允许取值内",
    "preamble_not_found": "未找到前导/同步模板",
    "nothing_detected": "未检测到帧",
    "signal_present_no_frame": "有信号但未解出（调制/前导不符）",
    "no_frame_recovered": "未能恢复完整帧",
    "truncated_frame": "帧被截断",
    "crc_failed": "校验失败（CRC/FCS）",
    # P1-22：此前漏标，用户只看到裸 code。
    "address_not_recovered": "未能恢复地址（前导/位定时不足）",
    "not_connected": "未连接 SDR",
    "decoder_not_available": "解码器不可用",
}

# 错误码 → 补救动作（用户下一步该动哪个旋钮/走哪个入口）。
# 与 DECODE_ERROR_LABELS 一一对应；新增错误码忘了补 → 覆盖测试红。
DECODE_ERROR_REMEDY = {
    "unknown_mode": "核对模式名（能力表/`list_decoders` 里的名字），别用缩写",
    "missing_dependency": "安装可选依赖后重试（见 requirements.txt 对应模块）",
    "missing_sample": "先录制一段 IQ/WAV 再解码，别对着空文件解",
    "unsupported_format": "改用 cf32（复数 float32）或 16-bit/float32 单声道 WAV",
    "decode_error": "展开「详情」看错误原文；反复出现请连同记录方式反馈",
    "not_implemented": "该模式只有文件级入口：用 --decode-file 或对应专用入口",
    "sample_rate_mismatch": "把采样率调到该模式要求的整数倍档位（见能力表）",
    "insufficient_samples": "延长录制到至少一帧的长度（各模式时长不同）",
    "invalid_wav": "换成 16-bit PCM 或 float32 单声道 WAV 重新导出",
    "invalid_input": "检查文件路径是否存在、参数类型是否正确",
    "param_not_in_enum": "从能力表列出的允许取值里选，别手填自由文本",
    "preamble_not_found": "确认模式与信号匹配（如 ACARS 需 SYN,SYN,SOH 前导），"
                          "并对准频点、必要时校 PPM",
    "nothing_detected": "输入没有信号能量：确认中心频率、增益与天线是否接好",
    "signal_present_no_frame": "有能量但解不出：换成正确解调（AM/NFM）并微调中心频率",
    "no_frame_recovered": "同上：提高信噪比（对准频点、缩短馈线、避开干扰）",
    "truncated_frame": "延长录制时长，避免把帧截断在中间",
    "crc_failed": "误码过高：降低增益避免过载、避开强干扰后再录",
    "address_not_recovered": "确认模式与采样率正确；信号太弱时先提高信噪比",
    "not_connected": "先连接 SDR（工具栏「连接」）再解码",
    "decoder_not_available": "换用 list_decoders 里登记的模式名",
}

# 证据等级 → 人话（超级 spec D2 口径）
DECODE_EVIDENCE_LABELS = {
    "ota_golden": "真实（真录/金标对拍）",
    "synthetic_only": "部分（合成链自洽，无 OTA 实绩）",
    "no_sample": "缺样本（无真录，仅协议性质钉扎）",
    # 兼容旧结果载荷（real/partial），显示语义不变。
    "real": "真实（真录/金标对拍）",
    "partial": "部分（合成链自洽，无 OTA 实绩）",
}


def is_decode_tool(tool_name: str) -> bool:
    """工具名是否属于解码类（sdr_decode_xxx / decode_xxx）。"""
    name = str(tool_name or "").lower()
    return any(name.startswith(p) for p in DECODE_TOOL_PREFIXES)


def _mode_from_tool(tool_name: str) -> str:
    name = str(tool_name or "").lower()
    for p in DECODE_TOOL_PREFIXES:
        if name.startswith(p):
            return name[len(p):].replace("_", " ")
    return name


def _render_message(m) -> str:
    """把一条解码报文压成一行（只取标量字段，不碰原始比特/内部键）。"""
    if isinstance(m, str):
        return m
    if not isinstance(m, dict):
        return str(m)
    parts = []
    for k, v in m.items():
        if str(k).startswith("_") or k in ("raw", "raw_bytes"):
            continue
        if isinstance(v, bool):
            parts.append(f"{k}={v}")
        elif isinstance(v, (int, float, str)) and str(v):
            parts.append(f"{k}={v}")
    return ", ".join(parts) if parts else "(空报文)"


def format_decode_result(tool_name: str, result) -> dict:
    """纯函数：解码结果 dict → 面板可显示的 (摘要, 详情)。

    返回 {"mode","ok","error_code","summary","detail"}；不依赖 Qt，
    便于离线单测（不启动界面也能验证诚实错误态与报文落地）。
    """
    res = dict(result or {})
    mode = str(res.get("mode") or _mode_from_tool(tool_name))
    code = str(res.get("error_code") or "")
    ok = bool(res.get("ok", not code and "error" not in res))
    label = DECODE_ERROR_LABELS.get(code, code or "完成")
    if code:
        remedy = DECODE_ERROR_REMEDY.get(
            code, f"未知错误码 {code}：请把「详情」原文反馈给开发者")
    else:
        remedy = ""

    summary = f"{mode} · {label}"
    ev = res.get("evidence_level")
    if ev:
        summary += f" · 真实度: {DECODE_EVIDENCE_LABELS.get(ev, ev)}"

    msgs = res.get("messages")
    n = res.get("num_messages")
    if not isinstance(n, int):
        n = len(msgs) if isinstance(msgs, list) else 0
    kind = res.get("output_kind")
    if ok:
        unit = {"messages": "条报文", "frames": "帧", "image": "幅图像",
                "text": "段文本", "note": "条说明"}.get(kind, "条输出")
        summary += f" · {n} {unit}" if kind in ("messages", "frames") else ""

    lines = []
    if code and res.get("error"):
        lines.append(f"错误码 {code}: {res['error']}")
    elif res.get("error"):
        lines.append(f"错误: {res['error']}")
    if code and remedy:
        # 补救紧跟错误：用户看完原因就能知道下一步动哪个旋钮。
        lines.append(f"补救: {remedy}")
    if isinstance(msgs, list):
        lines.extend(_render_message(m) for m in msgs[:50])
        if len(msgs) > 50:
            lines.append(f"…… 其余 {len(msgs) - 50} 条略")
    if res.get("icao_hex") or res.get("callsign"):
        lines.append(
            f"ICAO {res.get('icao_hex') or '--'} / 呼号 {res.get('callsign') or '--'}")
    if res.get("found") is False and not lines:
        lines.append("本段未检出可解帧")
    if res.get("note"):
        lines.append(f"说明: {res['note']}")
    if not lines:
        lines.append("本次解码无输出")
    return {"mode": mode, "ok": ok, "error_code": code,
            "summary": summary, "detail": "\n".join(lines),
            "remedy": remedy}


def format_fec_quality(stats) -> str:
    """真录链 FEC 纠错统计 → 一行质量读数（第二批 12.1）。

    ``stats`` 来自 ``lrpt_pipeline.summarize_rs_errors``。缺键/无帧一律「—」，
    不拿 0 冒充「零纠错」；不可纠帧数单独露出，别让用户以为「纠错 0 帧」
    等于「信号没问题」。
    """
    if not isinstance(stats, dict):
        return _EMPTY
    frames = stats.get("rs_frames")
    if not isinstance(frames, int) or frames <= 0:
        return _EMPTY
    corrected = stats.get("rs_corrected_frames")
    uncorrectable = stats.get("rs_uncorrectable_frames")
    max_errors = stats.get("rs_max_errors")
    try:
        corrected_txt = str(int(corrected or 0))
        uncorrectable_txt = str(int(uncorrectable or 0))
    except (TypeError, ValueError):
        return _EMPTY
    max_txt = _EMPTY if max_errors is None else str(int(max_errors))
    return (f"纠错 {corrected_txt}/{frames} 帧 / 最大 {max_txt} 符号 / "
            f"不可纠 {uncorrectable_txt} 帧")


def format_reassembly_quality(stats) -> str:
    """文件级重组健康度 → 一行（第二批 12.2）：丢了几次、为什么。

    ``stats`` 来自 ``goes_lrit.LRITParser.stats()``。缺键一律「—」，不拿 0
    冒充「没丢过」；丢帧、断链、丢文件、长度异常、CRC 失败分开列，用户
    一眼能看出是没信号、丢包太多还是 CRC 不过。
    """
    if not isinstance(stats, dict):
        return _EMPTY
    try:
        ok = int(stats["files_ok"])
        missing = int(stats["vcdus_missing"])
        breaks = int(stats["continuity_breaks"])
        dropped = int(stats["files_dropped"])
        bad_len = int(stats["session_len_mismatch"])
        bad_crc = int(stats["tpdu_crc_fail"]) + int(stats["session_crc_fail"])
    except (KeyError, TypeError, ValueError):
        return _EMPTY
    return (f"成文 {ok} / 丢帧 {missing}（断链 {breaks} 次）/ 丢文件 {dropped} / "
            f"长度异常 {bad_len} / CRC 失败 {bad_crc}")


def format_gst_error(gst) -> str:
    """GST 各轴 1σ 误差 → 「纬 ±0.8 m · 经 ±0.6 m · 高 ±5.0 m」。

    只读接收机 GST 真实报告的标准差；HDOP 是几何因子，不能乘系数冒充精度。
    缺字段/非 dict/值不可解析 → 「—」，绝不补 0。
    """
    if not isinstance(gst, dict):
        return "—"
    parts = []
    for key, name in (("lat_sigma", "纬"), ("lon_sigma", "经"),
                      ("alt_sigma", "高")):
        value = gst.get(key)
        if value is None:
            continue
        try:
            parts.append(f"{name} ±{float(value):.1f} m")
        except (TypeError, ValueError):
            continue
    return " · ".join(parts) if parts else "—"


class StatusPanel(QWidget):
    """设备状态面板。"""

    def __init__(self, parent=None, *, runtime_snapshot_provider=None):
        super().__init__(parent)
        # 未注入时保留进程级单例兼容独立面板；主窗会绑定当前后端专用来源。
        self._runtime_snapshot_provider = runtime_snapshot_provider
        self._sdr_connected = False
        # 增益「配置意图」只由主窗口注入（用户拖滑杆/AI 设增益的落点），
        # 面板自己不读配置、不读别的面板——否则就是第三个真值源。
        self._gain_intent_db = None
        self._last_gain_db = None        # 最近一次后端回读值，供意图变化时重判
        self.decode_last = None          # 最近一次解码结果的显示快照（测试可查）
        self.fec_last = None             # 最近一次 FEC 纠错统计（12.1，测试可查）
        self.reassembly_last = None      # 最近一次文件重组统计（12.2，测试可查）
        # 连接行的「读停顿」覆盖态：进入时记下原文/原样式，恢复时原样还回去。
        self._sdr_stall_shown = False
        self._sdr_stall_prev_text = ""
        self._sdr_stall_prev_style = ""
        self._build_ui()
        self._start_utc_clock()
        # 初始即未连接：SDR 相关卡片整组置灰，绝不错误呈现"有数据"
        self.set_sdr_connected(False)

    # ========================================================================
    # UI 构建
    # ========================================================================

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # ---- 连接状态（含 UTC 时钟）----
        conn_group = QGroupBox("连接")
        conn_layout = QHBoxLayout(conn_group)

        self.conn_indicator = QLabel("OFF")
        self.conn_indicator.setStyleSheet(
            "color: " + tokens().COLORS["danger"] + f"; font-size: {qss_font_size(16)};")
        conn_layout.addWidget(self.conn_indicator)

        self.conn_status = QLabel("未连接")
        self.conn_status.setObjectName("sectionTitle")
        conn_layout.addWidget(self.conn_status)
        conn_layout.addStretch()

        # UTC 时钟（对标 SDR++ / GQRX 顶栏 UTC 显示）
        self.utc_label = QLabel("UTC: --:--:--")
        self.utc_label.setStyleSheet(
            f"color: {tokens().text('tertiary')}; font-family: {ui_mono_family_css()};")
        conn_layout.addWidget(self.utc_label)

        layout.addWidget(conn_group)

        # ---- 信号质量 ----
        self.signal_group = QGroupBox("信号质量")
        signal_layout = QGridLayout(self.signal_group)

        signal_layout.addWidget(QLabel("RSSI:"), 0, 0)
        self.rssi_value = QLabel("—")
        self.rssi_value.setObjectName("statusValue")
        signal_layout.addWidget(self.rssi_value, 0, 1)

        signal_layout.addWidget(QLabel("SNR:"), 0, 2)
        self.snr_value = QLabel("—")
        self.snr_value.setObjectName("statusValue")
        signal_layout.addWidget(self.snr_value, 0, 3)

        signal_layout.addWidget(QLabel("模式:"), 1, 0)
        self.mode_value = QLabel("—")
        self.mode_value.setObjectName("statusValue")
        signal_layout.addWidget(self.mode_value, 1, 1)

        signal_layout.addWidget(QLabel("频率:"), 1, 2)
        self.freq_value = QLabel("—")
        self.freq_value.setObjectName("statusValue")
        signal_layout.addWidget(self.freq_value, 1, 3)

        # S-meter 读数
        signal_layout.addWidget(QLabel("S表:"), 2, 0)
        self.smeter_value = QLabel("—")
        self.smeter_value.setObjectName("statusValue")
        signal_layout.addWidget(self.smeter_value, 2, 1)
        signal_layout.addWidget(QLabel("电平:"), 2, 2)

        # 可视化电平条（范围 -120~0 dBFS）
        self.level_bar = QProgressBar()
        self.level_bar.setRange(0, int(_LEVEL_MAX - _LEVEL_MIN))  # 0..120
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        # 电平条高度弹性：最小 6 / 最大 16，窗口缩放时跟随
        self.level_bar.setMinimumHeight(6)
        self.level_bar.setMaximumHeight(16)
        self._set_level_bar_color(tokens().COLORS["gray_300"])  # 灰色（无信号）
        signal_layout.addWidget(self.level_bar, 2, 3)

        # FEC 纠错量（12.1）：真录链每帧 RS 纠了多少，直接决定「这信号还能不能救」
        signal_layout.addWidget(QLabel("FEC 纠错:"), 3, 0)
        self.fec_value = QLabel("—")
        self.fec_value.setObjectName("statusValue")
        self.fec_value.setWordWrap(True)
        signal_layout.addWidget(self.fec_value, 3, 1, 1, 3)

        # 文件级重组（12.2）：丢了几次、为什么——不再让失败静默
        signal_layout.addWidget(QLabel("文件重组:"), 4, 0)
        self.reassembly_value = QLabel("—")
        self.reassembly_value.setObjectName("statusValue")
        self.reassembly_value.setWordWrap(True)
        signal_layout.addWidget(self.reassembly_value, 4, 1, 1, 3)

        layout.addWidget(self.signal_group)

        # ---- SDR 接收参数（新增）----
        self.rx_group = QGroupBox("SDR 接收参数")
        rx_layout = QGridLayout(self.rx_group)

        # 每行两个字段：标签 | 值 | 标签 | 值
        rx_layout.addWidget(QLabel("中心频率:"), 0, 0)
        self.rx_freq = QLabel("—")
        self.rx_freq.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_freq, 0, 1)

        rx_layout.addWidget(QLabel("采样率:"), 0, 2)
        self.rx_srate = QLabel("—")
        self.rx_srate.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_srate, 0, 3)

        # 这里是**设备射频带宽**（`SDRStatus.bandwidth_hz`，set_bandwidth 下发，
        # 0=自动），不是解调/VFO 带宽。旧标签写「解调带宽」会把两个数字混成一个，
        # 与控制面板「解调带宽（中频滤波宽度）…与模块面板的『硬件带宽』不同」相悖。
        rx_layout.addWidget(QLabel("硬件带宽:"), 1, 0)
        self.rx_bw = QLabel("—")
        self.rx_bw.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_bw, 1, 1)

        rx_layout.addWidget(QLabel("解调模式:"), 1, 2)
        self.rx_demod = QLabel("—")
        self.rx_demod.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_demod, 1, 3)

        rx_layout.addWidget(QLabel("射频增益:"), 2, 0)
        self.rx_gain = QLabel("—")
        self.rx_gain.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_gain, 2, 1)

        rx_layout.addWidget(QLabel("硬件 AGC:"), 2, 2)
        self.rx_agc = QLabel("—")
        self.rx_agc.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_agc, 2, 3)

        rx_layout.addWidget(QLabel("静噪:"), 3, 0)
        self.rx_squelch = QLabel("—")
        self.rx_squelch.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_squelch, 3, 1)

        rx_layout.addWidget(QLabel("音量:"), 3, 2)
        self.rx_volume = QLabel("—")
        self.rx_volume.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_volume, 3, 3)

        rx_layout.addWidget(QLabel("PPM:"), 4, 0)
        self.rx_ppm = QLabel("—")
        self.rx_ppm.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_ppm, 4, 1)

        rx_layout.addWidget(QLabel("Offset:"), 4, 2)
        self.rx_offset = QLabel("—")
        self.rx_offset.setObjectName("statusValue")
        rx_layout.addWidget(self.rx_offset, 4, 3)

        layout.addWidget(self.rx_group)

        # ---- GPS ----
        self.gps_group = QGroupBox("GPS / 北斗")
        gps_layout = QGridLayout(self.gps_group)

        gps_layout.addWidget(QLabel("定位:"), 0, 0)
        self.gps_fix = QLabel("未连接")
        self.gps_fix.setObjectName("statusValue")
        self.gps_fix.setStyleSheet("color: " + tokens().text("tertiary") + ";")
        gps_layout.addWidget(self.gps_fix, 0, 1)

        gps_layout.addWidget(QLabel("卫星:"), 0, 2)
        self.gps_sats = QLabel("—")
        self.gps_sats.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_sats, 0, 3)

        gps_layout.addWidget(QLabel("纬度:"), 1, 0)
        self.gps_lat = QLabel("—")
        self.gps_lat.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_lat, 1, 1, 1, 3)

        gps_layout.addWidget(QLabel("经度:"), 2, 0)
        self.gps_lon = QLabel("—")
        self.gps_lon.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_lon, 2, 1, 1, 3)

        gps_layout.addWidget(QLabel("高度:"), 3, 0)
        self.gps_alt = QLabel("—")
        self.gps_alt.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_alt, 3, 1)

        gps_layout.addWidget(QLabel("HDOP:"), 3, 2)
        self.gps_hdop = QLabel("—")
        self.gps_hdop.setObjectName("statusValue")
        self.gps_hdop.setToolTip(
            "几何精度因子：只反映卫星几何，不是定位误差；真实误差见下方"
            "「定位误差」（接收机 GST）。")
        gps_layout.addWidget(self.gps_hdop, 3, 3)

        # 真实定位误差（GST 各轴 1σ）与 HDOP 并列：几何因子不能冒充精度
        gps_layout.addWidget(QLabel("定位误差:"), 4, 0)
        self.gps_error = QLabel("—")
        self.gps_error.setObjectName("statusValue")
        self.gps_error.setToolTip(
            "接收机 GST 报告的各轴 1σ 误差（米）；无 GST 时显示「—」，"
            "不拿 HDOP 推算。")
        gps_layout.addWidget(self.gps_error, 4, 1, 1, 3)

        # 数据时间戳（来源/更新时间）
        gps_layout.addWidget(QLabel("更新:"), 5, 0)
        self.gps_timestamp = QLabel("—")
        self.gps_timestamp.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_timestamp, 5, 1, 1, 3)

        # 卫星信号强度（可选）：fix_dict 带 satellite_signals 时显示最强 5 颗 SNR；
        # 无该字段时保持 "—"，不报错。
        gps_layout.addWidget(QLabel("信号:"), 6, 0)
        self.gps_signals = QLabel("—")
        self.gps_signals.setObjectName("statusValue")
        gps_layout.addWidget(self.gps_signals, 6, 1, 1, 3)

        layout.addWidget(self.gps_group)

        # ---- IMU 9 轴 ----
        self.imu_group = QGroupBox("IMU 9 轴姿态 [未连接]")
        imu_layout = QGridLayout(self.imu_group)

        # 加速度
        imu_layout.addWidget(QLabel("加速度:"), 0, 0)
        self.acc_x = QLabel("—")
        self.acc_x.setObjectName("statusValue")
        imu_layout.addWidget(self.acc_x, 0, 1)
        self.acc_y = QLabel("—")
        self.acc_y.setObjectName("statusValue")
        imu_layout.addWidget(self.acc_y, 0, 2)
        self.acc_z = QLabel("—")
        self.acc_z.setObjectName("statusValue")
        imu_layout.addWidget(self.acc_z, 0, 3)

        imu_layout.addWidget(QLabel("g"), 0, 4)

        # 陀螺仪
        imu_layout.addWidget(QLabel("陀螺仪:"), 1, 0)
        self.gyr_x = QLabel("—")
        self.gyr_x.setObjectName("statusValue")
        imu_layout.addWidget(self.gyr_x, 1, 1)
        self.gyr_y = QLabel("—")
        self.gyr_y.setObjectName("statusValue")
        imu_layout.addWidget(self.gyr_y, 1, 2)
        self.gyr_z = QLabel("—")
        self.gyr_z.setObjectName("statusValue")
        imu_layout.addWidget(self.gyr_z, 1, 3)

        imu_layout.addWidget(QLabel("dps"), 1, 4)

        # 磁力计
        imu_layout.addWidget(QLabel("磁力计:"), 2, 0)
        self.mag_x = QLabel("—")
        self.mag_x.setObjectName("statusValue")
        imu_layout.addWidget(self.mag_x, 2, 1)
        self.mag_y = QLabel("—")
        self.mag_y.setObjectName("statusValue")
        imu_layout.addWidget(self.mag_y, 2, 2)
        self.mag_z = QLabel("—")
        self.mag_z.setObjectName("statusValue")
        imu_layout.addWidget(self.mag_z, 2, 3)

        imu_layout.addWidget(QLabel("uT"), 2, 4)

        # 温度
        imu_layout.addWidget(QLabel("温度:"), 3, 0)
        self.imu_temp = QLabel("—")
        self.imu_temp.setObjectName("statusValue")
        imu_layout.addWidget(self.imu_temp, 3, 1)
        imu_layout.addWidget(QLabel("C"), 3, 2)

        # 数据时间戳
        imu_layout.addWidget(QLabel("更新:"), 4, 0)
        self.imu_timestamp = QLabel("—")
        self.imu_timestamp.setObjectName("statusValue")
        imu_layout.addWidget(self.imu_timestamp, 4, 1, 1, 3)

        layout.addWidget(self.imu_group)
        # 无真实 IMU 时整组隐藏；只有真实九轴硬件上报数据才显示
        self.imu_group.setVisible(False)

        # ---- 设备信息（通用 SDR 设备字段 + 原有 ai-sdr Mini 字段）----
        self.info_group = QGroupBox("设备信息")
        info_layout = QGridLayout(self.info_group)

        info_layout.addWidget(QLabel("设备名:"), 0, 0)
        self.dev_name = QLabel("未连接")
        self.dev_name.setObjectName("statusValue")
        info_layout.addWidget(self.dev_name, 0, 1, 1, 3)

        info_layout.addWidget(QLabel("驱动:"), 1, 0)
        self.dev_type = QLabel("—")
        self.dev_type.setObjectName("statusValue")
        info_layout.addWidget(self.dev_type, 1, 1)

        info_layout.addWidget(QLabel("调谐器:"), 1, 2)
        self.dev_tuner = QLabel("—")
        self.dev_tuner.setObjectName("statusValue")
        info_layout.addWidget(self.dev_tuner, 1, 3)

        info_layout.addWidget(QLabel("序列号:"), 2, 0)
        self.dev_serial = QLabel("—")
        self.dev_serial.setObjectName("statusValue")
        info_layout.addWidget(self.dev_serial, 2, 1, 1, 3)

        info_layout.addWidget(QLabel("连接时长:"), 3, 0)
        self.dev_uptime = QLabel("—")
        self.dev_uptime.setObjectName("statusValue")
        info_layout.addWidget(self.dev_uptime, 3, 1)

        info_layout.addWidget(QLabel("已采样:"), 3, 2)
        self.dev_samples = QLabel("—")
        self.dev_samples.setObjectName("statusValue")
        info_layout.addWidget(self.dev_samples, 3, 3)

        # 原有 ai-sdr Mini 字段（on_tool_result 仍会写入，保留接口）
        info_layout.addWidget(QLabel("固件:"), 4, 0)
        self.fw_version = QLabel("—")
        self.fw_version.setObjectName("statusValue")
        info_layout.addWidget(self.fw_version, 4, 1)

        info_layout.addWidget(QLabel("SDR:"), 4, 2)
        self.sdr_chip = QLabel("—")
        self.sdr_chip.setObjectName("statusValue")
        info_layout.addWidget(self.sdr_chip, 4, 3)

        info_layout.addWidget(QLabel("MCU:"), 5, 0)
        self.mcu_chip = QLabel("—")
        self.mcu_chip.setObjectName("statusValue")
        info_layout.addWidget(self.mcu_chip, 5, 1)

        info_layout.addWidget(QLabel("运行:"), 5, 2)
        self.uptime = QLabel("—")
        self.uptime.setObjectName("statusValue")
        info_layout.addWidget(self.uptime, 5, 3)

        layout.addWidget(self.info_group)

        # ---- 解码结果（P5.3：文本/报文/错误态在既有面板内落地，不新增页签）----
        self.decode_group = QGroupBox("解码结果")
        dec_layout = QVBoxLayout(self.decode_group)
        dec_layout.setSpacing(4)
        self.decode_summary = QLabel("尚无解码结果（解码类工具调用后在此显示）")
        self.decode_summary.setObjectName("statusValue")
        self.decode_summary.setWordWrap(True)
        dec_layout.addWidget(self.decode_summary)
        self.decode_detail = QTextEdit()
        self.decode_detail.setReadOnly(True)
        self.decode_detail.setPlaceholderText("解码输出的文本/报文会显示在这里…")
        self.decode_detail.setMaximumHeight(140)
        self.decode_detail.setVisible(False)
        dec_layout.addWidget(self.decode_detail)
        layout.addWidget(self.decode_group)

        layout.addStretch()

    # ========================================================================
    # UTC 时钟
    # ========================================================================

    def _start_utc_clock(self):
        """每秒刷新一次 UTC 时间（系统真实时间，非模拟）。"""
        self._utc_timer = QTimer(self)
        self._utc_timer.setInterval(1000)
        self._utc_timer.timeout.connect(self._update_utc)
        self._utc_timer.start()
        self._update_utc()

    def _update_utc(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        self.utc_label.setText(_provenance(
            f"UTC: {now.strftime('%H:%M:%S')}", _SRC_LOCAL_CLOCK))

    # ========================================================================
    # 统一后端驱动入口（新增）
    # ========================================================================

    def set_gain_intent(self, db) -> None:
        """注入用户「配置意图」增益（dB）。只存不读。

        来源只能是主窗口：它在用户拖滑杆（``_on_gain_changed``）、启动恢复、
        连接下发、AI 设增益四个落点知道意图。本面板**不得**自读
        desktop_settings.json（配置可能落后于正在生效的意图，会造出第三个
        真值源），也**不得**读控制面板滑杆（AI 改增益后滑杆是陈旧值，会
        误报「未生效」，比不报更坏）。
        """
        if db is None:
            self._gain_intent_db = None
        else:
            try:
                self._gain_intent_db = float(db)
            except (TypeError, ValueError):
                self._gain_intent_db = None
        self._apply_gain_readout(self._last_gain_db)

    def _apply_gain_readout(self, gain_db) -> None:
        """渲染增益读数；有意图且与后端回读不一致时标「未生效」。"""
        self._last_gain_db = gain_db
        self.rx_gain.setText(format_gain_db(gain_db))
        if (gain_db is None or self._gain_intent_db is None
                or not gain_differs(gain_db, self._gain_intent_db)):
            self.rx_gain.setToolTip("")
            return
        hint = gain_not_applied_hint(gain_db, self._gain_intent_db)
        logger.warning("%s", hint)
        self.rx_gain.setToolTip(f"⚠ {hint}")

    def update_from_backend(self, backend):
        """从 SDRBackend 读取全部可用字段并刷新本面板。

        backend 为 None 或任意属性缺失时，对应字段显 "—"，绝不抛异常。
        主窗口应在 IQ 轮询周期 / 状态变化时调用本方法。
        """
        # 连接行先按运行时快照刷新读停顿态：连着但读超时不能只写「已连接」。
        self._refresh_sdr_stall_state()

        # ---- SDR 接收参数 ----
        status = None
        try:
            status = backend.get_status() if backend is not None else None
        except Exception:
            status = None

        if status is None:
            self.rx_freq.setText("—")
            self.rx_srate.setText("—")
            self.rx_bw.setText("—")
            self.rx_demod.setText("—")
            self.rx_gain.setText("—")
            self.rx_gain.setToolTip("")
            self._last_gain_db = None
            self.rx_agc.setText("—")
            self.rx_squelch.setText("—")
            self.rx_volume.setText("—")
        else:
            self.rx_freq.setText(_provenance(
                format_frequency_hz(self._safe_get(status, "frequency_hz")),
                _readout_source(status, "frequency_source", _SRC_SETPOINT)))
            self.rx_srate.setText(_provenance(
                _fmt_rate(self._safe_get(status, "sample_rate_hz")),
                _readout_source(status, "sample_rate_source", _SRC_DEVICE)))
            self.rx_bw.setText(_provenance(
                format_bandwidth_hz(
                    self._safe_get(status, "bandwidth_hz"), zero_text=_SRC_AUTO),
                _SRC_AUTO))
            self.rx_demod.setText(self._safe_get(status, "demod_mode") or "—")
            gain = self._safe_get(status, "gain_db")
            self._apply_gain_readout(gain)
            agc = self._safe_get(status, "agc_enabled")
            self.rx_agc.setText("开" if agc else ("关" if agc is False else "—"))
            squelch = self._safe_get(status, "squelch_db")
            self.rx_squelch.setText(_fmt_squelch(
                squelch,
                self._safe_get(status, "squelch_applied_by"),
                self._safe_get(status, "squelch_threshold_dbfs")))
            vol = self._safe_get(status, "volume")
            # volume: 后端 0.0~1.0；按 0-63 量程显示（GQRX 风格）
            if vol is None:
                self.rx_volume.setText("—")
            else:
                try:
                    v63 = max(0, min(63, int(round(float(vol) * 63))))
                    self.rx_volume.setText(str(v63))
                except (TypeError, ValueError):
                    self.rx_volume.setText("—")

            # SNR（从 status 读取，保持信号质量组同步）
            snr = self._safe_get(status, "snr_db")
            if snr is not None:
                self.snr_value.setText(_provenance(f"{snr:.1f} dB", _SRC_BACKEND))

            # 频率/模式同步到信号质量组（避免主窗口重复槽函数）
            freq = self._safe_get(status, "frequency_hz")
            if freq is not None:
                self.freq_value.setText(_provenance(
                    format_frequency_hz(freq),
                    _readout_source(status, "frequency_source", _SRC_SETPOINT)))
            demod = self._safe_get(status, "demod_mode")
            if demod:
                self.mode_value.setText(str(demod))

        # PPM / Offset（后端可选属性）
        ppm = self._safe_get(backend, "ppm") if backend is not None else None
        if ppm is None:
            self.rx_ppm.setText("—")
        else:
            try:
                self.rx_ppm.setText(_provenance(
                    f"{float(ppm):+.0f} ppm", _SRC_USER))
            except (TypeError, ValueError):
                self.rx_ppm.setText("—")

        offset = self._safe_get(backend, "offset_tuning") if backend is not None else None
        if offset is None:
            self.rx_offset.setText("—")
        else:
            self.rx_offset.setText("开" if bool(offset) else "关")

        # ---- SDR 设备信息 ----
        if backend is None:
            self.dev_name.setText("未连接")
            self.dev_type.setText("—")
            self.dev_tuner.setText("—")
            self.dev_serial.setText("—")
            self.dev_uptime.setText("—")
            self.dev_samples.setText("—")
            return

        device = self._safe_get(backend, "device")
        name = self._safe_get(device, "name")
        self.dev_name.setText(name if name else "未连接")
        self.dev_type.setText(self._safe_get(device, "device_type") or "—")
        self.dev_tuner.setText(self._safe_get(backend, "tuner_name") or "—")
        self.dev_serial.setText(self._safe_get(device, "device_id") or "—")

        # 连接时长：优先用 status.uptime_seconds（基类 get_status 会更新）
        uptime_s = None
        if status is not None:
            uptime_s = self._safe_get(status, "uptime_seconds")
        if uptime_s is None or uptime_s <= 0:
            start = self._safe_get(backend, "_start_time")
            if start:
                try:
                    uptime_s = max(0.0, datetime.datetime.now().timestamp() - float(start))
                except Exception as exc:
                    logger.debug("连接时长换算失败，按未上报显示: %s", exc)
                    uptime_s = None
        if uptime_s is None or uptime_s <= 0:
            self.dev_uptime.setText("—")
        else:
            h, rem = divmod(int(uptime_s), 3600)
            m, s = divmod(rem, 60)
            self.dev_uptime.setText(f"{h:02d}:{m:02d}:{s:02d}")

        # 已采样数：优先 status.samples_read，回退 backend._samples_read
        samples = None
        if status is not None:
            samples = self._safe_get(status, "samples_read")
        if samples is None:
            samples = self._safe_get(backend, "_samples_read")
        if samples is None:
            self.dev_samples.setText("—")
        else:
            try:
                s = float(samples)
                if s >= 1e6:
                    self.dev_samples.setText(f"{s / 1e6:.1f} M")
                elif s >= 1e3:
                    self.dev_samples.setText(f"{s / 1e3:.1f} k")
                else:
                    self.dev_samples.setText(f"{int(s)}")
            except (TypeError, ValueError):
                self.dev_samples.setText("—")

    def update_signal_level(self, dbfs: float):
        """由主窗口用 IQ 功率估计的 dBFS 驱动 RSSI / S-meter / 电平条。

        dbfs=None 时全部 "—"，电平条置零。
        """
        if dbfs is None:
            self.rssi_value.setText(_EMPTY)
            self.smeter_value.setText(_EMPTY)
            self.level_bar.setValue(0)
            self._set_level_bar_color(tokens().COLORS["gray_300"])
            return
        try:
            dbfs = float(dbfs)
        except (TypeError, ValueError):
            self.rssi_value.setText(_EMPTY)
            self.smeter_value.setText(_EMPTY)
            self.level_bar.setValue(0)
            self._set_level_bar_color(tokens().COLORS["gray_300"])
            return
        if not math.isfinite(dbfs):
            # NaN/Inf = 没测出电平：显式空态，绝不夹成满刻度（会把空值伪装成
            # 强信号），也绝不抛 ValueError 打断刷新链。
            self.rssi_value.setText(_EMPTY)
            self.smeter_value.setText(_EMPTY)
            self.level_bar.setValue(0)
            self._set_level_bar_color(tokens().COLORS["gray_300"])
            return

        self.rssi_value.setText(_provenance(format_dbfs(dbfs), _SRC_MEASURED))
        self.smeter_value.setText(_provenance(
            _dbfs_to_smeter(dbfs), _SRC_SMETER))

        # 电平条映射：[-120, 0] -> [0, 120]
        clamped = max(_LEVEL_MIN, min(_LEVEL_MAX, dbfs))
        pct = int((clamped - _LEVEL_MIN) / (_LEVEL_MAX - _LEVEL_MIN) * 100)
        self.level_bar.setValue(pct)

        _t = tokens()
        # 颜色：弱=灰，中=强调，强=绿
        if dbfs > -40:
            self._set_level_bar_color(_t.COLORS["success"])      # 强-绿
        elif dbfs > -70:
            self._set_level_bar_color(_t.COLORS["accent"])       # 中-强调
        else:
            self._set_level_bar_color(_t.COLORS["gray_300"])      # 弱-灰

        # RSSI 文字颜色同步
        if dbfs > -40:
            self.rssi_value.setStyleSheet("color: " + _t.COLORS["success"] + ";")
        elif dbfs > -70:
            self.rssi_value.setStyleSheet("color: " + _t.COLORS["accent"] + ";")
        else:
            self.rssi_value.setStyleSheet("color: " + _t.COLORS["danger"] + ";")

    #: 「连接」卡片里由本面板自己写的占位文案。真实连接/断开结果来自
    #: ``on_connection_changed``（MCP worker 路径）或 ``set_sdr_connected``
    #: （直连后端路径）；只有停在这些占位值上时才允许改写，避免盖掉
    #: worker 给出的具体失败原因（「连接失败：…」）。
    _CONN_PLACEHOLDER_TEXTS = frozenset({"", "未连接", "OFF"})

    def _mark_conn_card(self, connected: bool) -> None:
        """同步「连接」卡片指示灯与占位文案（直连后端路径的唯一出口）。

        2026-11-22 真机：RTL-SDR 已连、频谱在动、设备信息齐全，卡片却仍
        显示 `OFF / 未连接`——因为只有 MCP worker 的 ``connection_changed``
        会写这张卡，而直连后端走的是 ``set_sdr_connected``。这里把两条路径
        收口到同一张卡。
        """
        try:
            if connected:
                self.conn_indicator.setStyleSheet(
                    "color: " + tokens().status_color("success")
                    + f"; font-size: {qss_font_size(12)}; font-weight: 600;")
                self.conn_indicator.setText("ON")
                if self.conn_status.text().strip() in self._CONN_PLACEHOLDER_TEXTS:
                    name = self.dev_name.text().strip()
                    self.conn_status.setText(
                        f"已连接: {name}" if name and name != "未连接" else "已连接")
            else:
                self.conn_indicator.setStyleSheet(
                    "color: " + tokens().status_color("danger")
                    + f"; font-size: {qss_font_size(12)}; font-weight: 600;")
                self.conn_indicator.setText("OFF")
                text = self.conn_status.text().strip()
                # 「已连接 …」「已连接 · 无样本（超时）」都要收回「未连接」；
                # 具体失败原因（不以「已连接」开头）保持原样。
                if text in self._CONN_PLACEHOLDER_TEXTS or text.startswith("已连接"):
                    self.conn_status.setText("未连接")
                    self.conn_status.setStyleSheet("")
        except Exception as exc:
            logger.debug("连接卡片状态刷新失败，保留当前指示器: %s", exc)

    def set_sdr_connected(self, connected: bool):
        """连接状态切换：连接时正常显示；断开时把 SDR 相关字段全部 "—" 并整组置灰。"""
        self._sdr_connected = bool(connected)
        self._mark_conn_card(bool(connected))
        if connected:
            # 连接：恢复信号质量 / 接收参数 / GPS / 设备信息四组的可用视觉
            for grp in (self.signal_group, self.rx_group, self.gps_group, self.info_group):
                self._set_card_enabled(grp, True)
            return
        # 断开：清空 SDR 接收参数 / 设备 / 信号电平
        self.rx_freq.setText("—")
        self.rx_srate.setText("—")
        self.rx_bw.setText("—")
        self.rx_demod.setText("—")
        # 走同一个读数出口：它同时清掉上一次「未生效」告警 tooltip。
        # 只 setText("—") 会把「当前增益 30 dB 超出能力，已按 20 dB 显示」
        # 留在控件上——断开后界面上已经没有这两个数字了。
        self._apply_gain_readout(None)
        self.rx_agc.setText("—")
        self.rx_squelch.setText("—")
        self.rx_volume.setText("—")
        self.rx_ppm.setText("—")
        self.rx_offset.setText("—")

        self.dev_name.setText("未连接")
        self.dev_type.setText("—")
        self.dev_tuner.setText("—")
        self.dev_serial.setText("—")
        self.dev_uptime.setText("—")
        self.dev_samples.setText("—")

        self.update_signal_level(None)
        self.snr_value.setText("—")
        self.mode_value.setText("—")
        self.freq_value.setText("—")

        # 视觉置灰：conn_group 始终可用（它本身就是连接状态指示器）；
        # imu_group 始终隐藏（无九轴硬件不占位）。
        for grp in (self.signal_group, self.rx_group, self.gps_group, self.info_group):
            self._set_card_enabled(grp, False)

    def set_disconnected(self):
        """便捷入口：断开连接（无参，供主窗口/测试直接调用）。"""
        self.set_sdr_connected(False)

    @staticmethod
    def _set_card_enabled(card: QGroupBox, enabled: bool):
        """断连时把卡片整组禁用（标题变灰），连接时恢复。

        setEnabled(False) 会连带禁用卡片内所有子控件（视觉上整体变灰）；
        conn_group 不传入此方法，保持始终可用。

        标题置灰走全局 QSS 的 ``QGroupBox:disabled::title``，**不**给单个卡片
        设 widget 级样式表：Qt 一旦发现控件自带样式表，就会换一条"样式化"
        绘制路径，QGroupBox 标题从边框上方挪到边框内侧——于是卡片顶边在标题
        下面被擦出一个黑色缺口、字底贴着边框（2026-11-11 实拍「信号质量」）。
        全局伪状态选择器不触发这条路径。
        """
        if card is None:
            return
        card.setEnabled(enabled)

    # ========================================================================
    # 内部工具
    # ========================================================================

    @staticmethod
    def _safe_get(obj, attr):
        """安全取属性；obj 为 None 或属性缺失/异常时返回 None。"""
        if obj is None:
            return None
        try:
            return getattr(obj, attr, None)
        except Exception as exc:
            logger.debug("读属性 %s 触发异常，按缺失处理: %s", attr, exc)
            return None

    def set_runtime_snapshot_provider(self, provider) -> None:
        """绑定当前硬件后端的快照来源（None 恢复全局单例兼容模式）。"""
        self._runtime_snapshot_provider = provider

    def _runtime_snapshot(self) -> dict:
        """读取面板绑定的运行时快照；独立面板默认沿用全局单例。"""
        if self._runtime_snapshot_provider is not None:
            snapshot = self._runtime_snapshot_provider()
        else:
            from mbdsdr_ai.runtime_sources import get_runtime_sources
            snapshot = get_runtime_sources().snapshot()
        return snapshot or {}

    def _refresh_sdr_stall_state(self) -> None:
        """按运行时快照刷新「连接」行，暴露「连着但读不出样本」。

        数据源是面板注入的当前后端快照（未注入时为全局单例）：
        ``snapshot["sdr"]`` 的 ``connected=True`` 且 ``stalled=True`` 时显示
        「已连接 · 无样本（超时）」并用 warning token；恢复有样本后还回
        原文案。读快照失败就保持原样——既不打断刷新，也不把「读失败」
        猜成「正常」。
        """
        try:
            snapshot = self._runtime_snapshot()
            sdr = snapshot.get("sdr") or {}
        except Exception as exc:
            logger.debug("运行时快照读取失败，停顿态按未知处理: %s", exc)
            return

        connected = bool(sdr.get("connected"))
        stalled = bool(sdr.get("stalled"))
        if connected and stalled:
            if not self._sdr_stall_shown:
                self._sdr_stall_prev_text = self.conn_status.text()
                self._sdr_stall_prev_style = self.conn_status.styleSheet()
                self._sdr_stall_shown = True
            self.conn_status.setText(_SDR_STALLED_TEXT)
            self.conn_status.setStyleSheet(
                "color: " + tokens().status_color("warning") + ";")
            self.conn_status.setToolTip(str(sdr.get("last_read_reason") or ""))
            return

        if not self._sdr_stall_shown:
            return
        self._sdr_stall_shown = False
        self.conn_status.setToolTip("")
        if not connected:
            # 断开时连接行文案归 on_connection_changed 管：只有还停在我们写的
            # 停顿文案上才改成「未连接」，别拿旧文本盖掉断开原因。
            if self.conn_status.text() == _SDR_STALLED_TEXT:
                self.conn_status.setText("未连接")
                self.conn_status.setStyleSheet("")
            return
        self.conn_status.setText(self._sdr_stall_prev_text)
        self.conn_status.setStyleSheet(self._sdr_stall_prev_style)

    def _set_level_bar_color(self, hex_color: str):
        """用 stylesheet 设置 QProgressBar 高亮色（保留默认底色）。"""
        _t = tokens()
        self.level_bar.setStyleSheet(
            f"QProgressBar {{ border: 1px solid {_t.COLORS['gray_400']}; "
            f"border-radius: 5px; background: {_t.COLORS['card_2']}; }} "
            f"QProgressBar::chunk {{ background: {hex_color}; border-radius: 4px; }}"
        )

    # ========================================================================
    # 槽函数：从 MCP Worker 接收数据（保持原有接口不变）
    # ========================================================================

    @Slot(bool, str)
    def on_connection_changed(self, connected: bool, message: str):
        """连接状态改变。"""
        if connected:
            self.conn_indicator.setStyleSheet(
                "color: " + tokens().COLORS["success"]
                + f"; font-size: {qss_font_size(12)}; font-weight: 600;")
            self.conn_indicator.setText("ON")
            self.conn_status.setText(message)
        else:
            self.conn_indicator.setStyleSheet(
                "color: " + tokens().COLORS["danger"]
                + f"; font-size: {qss_font_size(12)}; font-weight: 600;")
            self.conn_indicator.setText("OFF")
            self.conn_status.setText(message)

    @Slot(dict)
    def on_status_updated(self, status: dict):
        """SDR 状态更新。字段缺失一律显 "—"，绝不默认 0 伪造数值。

        硬红线：只有真实后端回包才更新。凡携带 simulated/fake/demo 等
        "模拟/演示数据"标记的字典一律整体忽略，不刷新任何字段。
        """
        if not isinstance(status, dict):
            return
        if status.get("source") == "simulated" or status.get("source") == "fake":
            return
        if status.get("fake") is True or status.get("simulated") is True \
                or status.get("demo") is True:
            return

        rssi = status.get("rssi")
        snr = status.get("snr")
        mode = status.get("mode_name")
        freq = status.get("freq_display")
        uptime = status.get("uptime")

        # U-02：此路径是 MCP 固件 get_status，RSSI 为 SI4732 dBµV（0–127）；
        # 缺键/None/NaN 显「—」，绝不用 0 兜底。引擎 IQ 路径仍是 dBFS。
        self.rssi_value.setText(_provenance(_fmt_rssi_mcp(rssi), _SRC_DEVICE))
        self.snr_value.setText(_provenance(
            _fmt_number(snr, 1, " dB"), _SRC_BACKEND))
        self.mode_value.setText(mode if mode else _EMPTY)
        self.freq_value.setText(_provenance(
            freq if freq else _EMPTY, _SRC_SETPOINT))

        # 运行时间
        try:
            if uptime and uptime > 0:
                h, rem = divmod(int(uptime), 3600)
                m, s = divmod(rem, 60)
                self.uptime.setText(f"{h:02d}:{m:02d}:{s:02d}")
        except (TypeError, ValueError):
            pass

        # RSSI 颜色指示（rssi 为 None 时不染色，保持默认）
        if rssi is not None:
            try:
                _t = tokens()
                if rssi > -50:
                    self.rssi_value.setStyleSheet(
                        "color: " + _t.COLORS["success"] + ";")  # 强信号-绿
                elif rssi > -70:
                    self.rssi_value.setStyleSheet(
                        "color: " + _t.COLORS["accent"] + ";")    # 中等-强调
                else:
                    self.rssi_value.setStyleSheet(
                        "color: " + _t.COLORS["danger"] + ";")   # 弱-红
            except TypeError:
                pass

    def _show_gnss_without_fix(self, *, connected: bool) -> None:
        """无有效定位时清空全部读数；区分未连接与已连接但等待定位。

        未连接时再看一眼运行时快照里的 ``gnss.port_error``：**口开着却没数据**
        （选错口/波特率不符/模块没上电）与「没插」是两件事，前者要显示出来，
        完整原因放 tooltip，避免标题被长句撑开。
        """
        text = "已连接 · 等待定位" if connected else "未连接"
        self.gps_fix.setToolTip("")
        warning = False
        if not connected:
            port_error = self._gnss_port_error()
            if port_error:
                text = "未连接 · 串口开着但没数据"
                self.gps_fix.setToolTip(port_error)
        else:
            # 已连接却一直等不到定位时，天线开/短路是常见真因（没有馈线就永远
            # 等不到），必须和「等待定位」一起说；ok/unknown 不占位。
            alarm = _GNSS_ANTENNA_ALARMS.get(self._gnss_antenna_state())
            if alarm:
                text += f" · {alarm}"
                warning = True
        self.gps_fix.setText(text)
        self.gps_fix.setStyleSheet(
            "color: " + (tokens().status_color("warning") if warning
                         else tokens().text("tertiary")) + ";")
        self.gps_sats.setText("—")
        self.gps_lat.setText("—")
        self.gps_lon.setText("—")
        self.gps_alt.setText("—")
        self.gps_hdop.setText("—")
        self.gps_error.setText("—")
        self.gps_signals.setText("—")
        self.gps_group.setTitle("GPS / 北斗")

    @Slot(dict)
    def on_gps_updated(self, gps: dict):
        """GPS 数据更新。

        两要素：来源（real/none）、定位状态、数据时间戳。
        source=="none" 显示未连接；real 但无 fix/无有效有限坐标时显示
        「已连接 · 等待定位」。两种空态都清坐标，绝不用 0 伪装。
        """
        if not isinstance(gps, dict):
            gps = {}
        source = gps.get("source", "real")
        fix = gps.get("fix", False)

        # 数据时间戳
        self._update_timestamp(self.gps_timestamp, gps.get("timestamp"))

        if (source == "none" or not fix
                or not _valid_gnss_coordinates(gps.get("lat"), gps.get("lon"))):
            self._show_gnss_without_fix(connected=source != "none")
        else:
            # source=="real" 且 fix==True：绿色"已定位"，真实坐标
            self.gps_fix.setText("已定位")
            self.gps_fix.setStyleSheet("color: " + tokens().COLORS["success"] + ";")
            self.gps_group.setTitle("GPS / 北斗")
            lat = float(gps["lat"])
            lon = float(gps["lon"])
            alt = gps.get("alt")
            hdop = gps.get("hdop")
            sats = gps.get("sats")
            self.gps_sats.setText(_provenance(
                str(sats) if sats is not None else _EMPTY, _SRC_RECEIVER))
            self.gps_lat.setText(f"{lat:.6f}" if lat is not None else "—")
            self.gps_lon.setText(f"{lon:.6f}" if lon is not None else "—")
            self.gps_alt.setText(_provenance(
                f"{alt:.1f} m" if alt is not None else _EMPTY,
                _SRC_GNSS_MSL))
            self.gps_hdop.setText(f"{hdop:.1f}" if hdop is not None else "—")
            self.gps_error.setText(format_gst_error(gps.get("gst")))
            self.gps_signals.setText("—")

    def update_gnss(self, fix_dict: dict):
        """由真实串口 GNSS（mbdsdr_ai.serial_gnss.get_fix）驱动 GPS 组。

        fix_dict 口径：{source, latitude, longitude, altitude_m, satellites,
                       hdop, gst, speed_kmh, course_deg, utc_time,
                       fix_quality, timestamp}
        source=="real"  → 坐标有限且在 WGS84 范围内才显示真实坐标并标「已定位」；
        无有效坐标时显示「已连接 · 等待定位」，绝不保留旧坐标；
        ``gst`` 是接收机自报的各轴 1σ 误差，缺省时显示「—」，不拿 HDOP 推算；
        source=="none"  → 灰色“未连接/无数据”，坐标一律空，绝不造假。
        fix_dict 为 None / 空字典 / 非 dict 时一律按"无数据"处理，绝不抛异常、
        绝不保留旧坐标。
        """
        if not isinstance(fix_dict, dict):
            fix_dict = {}
        source = fix_dict.get("source", "none")
        ts = fix_dict.get("timestamp")
        self._update_timestamp(self.gps_timestamp, ts)

        if (source != "real"
                or not _valid_gnss_coordinates(fix_dict.get("latitude"),
                                               fix_dict.get("longitude"))):
            # 未连接 / 已连接但无有效定位：清空读数，绝不保留旧值
            self._show_gnss_without_fix(connected=source == "real")
            return

        # 已定位：绿色（token success）；天线开/短路时在定位文本后追告警并转
        # warning 色——天线失效会让定位时有时无，比“已定位”更该被看见。
        # 定位年龄同理：串口停更时最后一个 fix 还挂着，不写年龄就等于说「刚定位」。
        antenna_alarm = _GNSS_ANTENNA_ALARMS.get(self._gnss_antenna_state())
        age_note = fix_age_note(self._gnss_fix_age_s())
        quality_present, quality = self._gnss_fix_quality()
        if not quality_present:
            # 快照里没有质量位时才退回调用方给的 fix_dict（老口径）。注意顺序：
            # 主窗口拼的 fix_dict 里 ``fix_quality`` 是恒为 0 的占位值
            # （desktop/main_window.py 的 _poll_gnss），把它当接收机原话会让
            # 「已定位」同时挂着「质量码 0（接收机报无有效定位）」。
            quality = fix_dict.get("fix_quality")
        quality_note = fix_quality_note(quality)
        dim_present, dim = self._gnss_fix_type()
        if not dim_present:
            dim = fix_dict.get("fix_type")
        dim_note = fix_dimension_note(dim)
        parts = ["已定位"]
        # 解算类型：普通 GPS 与 RTK 固定解的坐标可信度差一个量级；6/7/8 更是
        # 「不是卫星解算」（DR/人工/仿真），与真实定位同样只写「已定位」就是假的。
        if quality_note:
            parts.append(quality_note)
        # 定位维度：2D 解没有高程约束（下面的「高度」行会改口径说明），
        # 1 是接收机明确报「没有定位」——两种都不该只挂「已定位」。
        if dim_note:
            parts.append(dim_note)
        if age_note:
            parts.append(age_note)
        if antenna_alarm:
            parts.append(antenna_alarm)
        self.gps_fix.setText(" · ".join(parts))
        if (age_note or antenna_alarm or fix_quality_is_non_satellite(quality)
                or dim in (1, 2)):
            self.gps_fix.setStyleSheet(
                "color: " + tokens().status_color("warning") + ";")
        else:
            self.gps_fix.setStyleSheet(
                "color: " + tokens().COLORS["success"] + ";")
        self.gps_group.setTitle("GPS / 北斗")
        lat = float(fix_dict["latitude"])
        lon = float(fix_dict["longitude"])
        alt = fix_dict.get("altitude_m")
        hdop = fix_dict.get("hdop")
        sats = fix_dict.get("satellites")
        self.gps_sats.setText(_provenance(
            str(sats) if sats is not None else _EMPTY, _SRC_RECEIVER))
        self.gps_lat.setText(f"{lat:.6f}" if lat is not None else "—")
        self.gps_lon.setText(f"{lon:.6f}" if lon is not None else "—")
        self.gps_alt.setText(_provenance(
            f"{alt:.1f} m" if alt is not None else _EMPTY,
            _SRC_GNSS_2D_ALT if dim == 2 else _SRC_GNSS_MSL))
        self.gps_hdop.setText(f"{hdop:.1f}" if hdop is not None else "—")
        self.gps_error.setText(format_gst_error(fix_dict.get("gst")))
        # 可选：最强 5 颗卫星 SNR（无 satellite_signals 字段时显示 '--'，不报错）
        self._update_signal_strength(fix_dict.get("satellite_signals"))

    def _gnss_port_error(self) -> str:
        """读面板绑定的运行时 GNSS 快照里的 ``port_error``。

        与 ``_gnss_antenna_state`` 同一读口：延迟读取、异常吞掉按空串处理，
        绝不因为「读不到原因」把面板打成异常态，也不把读失败猜成「口有问题」。
        """
        try:
            snapshot = self._runtime_snapshot()
            gnss = snapshot.get("gnss") or {}
            return str(gnss.get("port_error") or "").strip()
        except Exception as exc:  # noqa: BLE001 - 读快照失败不该影响每秒刷新
            logger.debug("GNSS 串口原因读取失败，按无原因处理: %s", exc)
            return ""

    def _gnss_antenna_state(self) -> str:
        """读面板绑定的运行时 GNSS 快照里的 ``antenna``。

        主窗面板与网关共用当前后端专用来源；独立面板未注入时沿用全局
        单例。延迟读取 + 全部异常吞掉：读不到就按 ``unknown`` 处理、
        不显示告警，绝不打断每秒刷新，也绝不把「读失败」猜成「开路」。
        """
        try:
            snapshot = self._runtime_snapshot()
            gnss = snapshot.get("gnss") or {}
            return str(gnss.get("antenna") or "unknown")
        except Exception as exc:
            logger.debug("GNSS 天线状态读取失败，按 unknown 处理: %s", exc)
            return "unknown"

    def _gnss_fix_quality(self):
        """读面板绑定的运行时 GNSS 快照里的 ``fix_quality``。

        返回 ``(键是否存在, 值)``：``fix_quality`` 为 None 是「接收机没报」，
        为 0 是「报了且说无有效定位」——两者不能一律当成缺测，否则接收机
        明确否认的定位会被界面说成「已定位」。键不存在（旧快照/无数据源）时
        返回 ``(False, None)``，由调用方决定退回老口径。
        """
        try:
            gnss = self._runtime_snapshot().get("gnss") or {}
        except Exception as exc:  # noqa: BLE001 - 读快照失败不该影响每秒刷新
            logger.debug("GNSS 定位质量读取失败，按未报处理: %s", exc)
            return False, None
        if "fix_quality" not in gnss:
            return False, None
        return True, gnss.get("fix_quality")

    def _gnss_fix_type(self):
        """读面板绑定的运行时 GNSS 快照里的 ``fix_type``（GSA mode2）。

        返回 ``(键是否存在, 值)``，语义同 :meth:`_gnss_fix_quality`：没有 GSA
        时值为 None（不猜 3D），键不存在时由调用方决定退回老口径。
        """
        try:
            gnss = self._runtime_snapshot().get("gnss") or {}
        except Exception as exc:  # noqa: BLE001 - 读快照失败不该影响每秒刷新
            logger.debug("GNSS 定位维度读取失败，按未报处理: %s", exc)
            return False, None
        if "fix_type" not in gnss:
            return False, None
        return True, gnss.get("fix_type")

    def _gnss_fix_age_s(self):
        """读面板绑定的运行时 GNSS 快照里的 ``fix_age_s``（秒）；读不到给 None。

        与 ``_gnss_antenna_state`` 同一读口：延迟读取、异常吞掉按缺测处理。
        串口还连着、NMEA 却停更时监视器仍会吐最后一个 fix——不报年龄，
        「已定位」会一直挂在界面上，看起来像刚定位。
        """
        try:
            snapshot = self._runtime_snapshot()
            gnss = snapshot.get("gnss") or {}
            return gnss.get("fix_age_s")
        except Exception as exc:
            logger.debug("GNSS 定位年龄读取失败，按缺测处理: %s", exc)
            return None

    def _update_signal_strength(self, signals):
        """可选：显示最强 5 颗卫星的 SNR。

        signals: [{"id": int, "snr_db": float}, ...]；缺省/为空/异常时显示 '--'，
        绝不抛错。当前串口 GNSS 暂未上报该字段，故平时保持 '--'（前向兼容）。
        """
        if not signals:
            self.gps_signals.setText("—")
            return
        try:
            ranked = sorted(
                [s for s in signals if s.get("snr_db") is not None],
                key=lambda s: float(s.get("snr_db", 0)),
                reverse=True,
            )[:5]
        except Exception as exc:
            logger.debug("卫星 SNR 排序失败，质量行显示占位: %s", exc)
            self.gps_signals.setText("—")
            return
        if not ranked:
            self.gps_signals.setText("—")
            return
        parts = [f"#{s.get('id', '?')} {float(s['snr_db']):.0f}dB" for s in ranked]
        self.gps_signals.setText(_provenance("  ".join(parts), _SRC_RECEIVER))

    @Slot(dict)
    def on_imu_updated(self, imu: dict):
        """IMU 数据更新。

        source=="none" 或 acc 为 None（无九轴硬件/未连接）时：
        所有数值 label 一律 "—"，标题打 [未连接]，绝不显示任何姿态数值。
        """
        source = imu.get("source", "real")
        acc = imu.get("acc")

        if source == "none" or acc is None:
            # 未连接：全部 "—"，时间戳也清空（不伪造更新时间）
            self.acc_x.setText("—")
            self.acc_y.setText("—")
            self.acc_z.setText("—")
            self.gyr_x.setText("—")
            self.gyr_y.setText("—")
            self.gyr_z.setText("—")
            self.mag_x.setText("—")
            self.mag_y.setText("—")
            self.mag_z.setText("—")
            self.imu_temp.setText("—")
            self.imu_timestamp.setText("—")
            self.imu_group.setTitle("IMU 9 轴姿态 [未连接]")
            self.imu_group.setVisible(False)
            return

        # 真实模式：正常标题
        self.imu_group.setTitle("IMU 9 轴姿态")
        self.imu_group.setVisible(True)
        # 数据时间戳
        self._update_timestamp(self.imu_timestamp, imu.get("timestamp"))

        gyr = imu.get("gyr") or [None, None, None]
        mag = imu.get("mag") or [None, None, None]
        temp = imu.get("temp")

        def _fmt(v, nd):
            txt = f"{v:.{nd}f}" if v is not None else _EMPTY
            # 九轴与温度都是未经标定的原始读数：不标就等同于宣称已校准。
            return _provenance(txt, _SRC_IMU_RAW)

        self.acc_x.setText(_fmt(acc[0], 2))
        self.acc_y.setText(_fmt(acc[1], 2))
        self.acc_z.setText(_fmt(acc[2], 2))

        self.gyr_x.setText(_fmt(gyr[0], 1))
        self.gyr_y.setText(_fmt(gyr[1], 1))
        self.gyr_z.setText(_fmt(gyr[2], 1))

        self.mag_x.setText(_fmt(mag[0], 1))
        self.mag_y.setText(_fmt(mag[1], 1))
        self.mag_z.setText(_fmt(mag[2], 1))

        self.imu_temp.setText(_fmt(temp, 1))

    def _update_timestamp(self, label: QLabel, ts):
        """把 unix 时间戳格式化为 '更新于 HH:MM:SS'；无值时显示 '--'。"""
        if ts is None:
            label.setText("—")
            return
        try:
            dt = datetime.datetime.fromtimestamp(float(ts))
            label.setText(f"更新于 {dt.strftime('%H:%M:%S')}")
        except Exception as exc:
            logger.debug("时间戳解析失败，显示占位: %s", exc)
            label.setText("—")

    @Slot(str, dict)
    def on_tool_result(self, tool_name: str, result: dict):
        """工具调用结果（设备信息 + 解码输出落地）。"""
        if is_decode_tool(tool_name):
            self.render_decode_result(tool_name, result)
        if tool_name == "get_version":
            self.fw_version.setText(result.get("firmware", "—"))
            self.sdr_chip.setText(result.get("sdr", "—"))
            self.mcu_chip.setText(result.get("mcu", "—"))
        # 12.2：GOES 解析结果自带文件级重组统计 → 质量行落数值
        if str(tool_name or "").startswith("goes_"):
            data = result.get("data") if isinstance(result, dict) else None
            if isinstance(data, dict):
                self.set_reassembly_quality(data.get("reassembly"))

    def render_decode_result(self, tool_name: str, result: dict) -> None:
        """解码类工具结果 → 「解码结果」卡片（摘要 + 详情 + 诚实错误态）。

        只搬运解码器真实返回的内容：0 条报文就写 0 条并给出原因码，
        不补占位报文，也不把 error 结果显示成“成功”。
        """
        view = format_decode_result(tool_name, result)
        self.decode_last = view
        self.decode_summary.setText(view["summary"])
        self.decode_detail.setPlainText(view["detail"])
        self.decode_detail.setVisible(True)

    def set_fec_quality(self, stats) -> None:
        """真录链 FEC 纠错统计上屏（12.1）；无统计一律「—」，不伪造读数。"""
        self.fec_last = stats if isinstance(stats, dict) else None
        self.fec_value.setText(format_fec_quality(stats))

    def set_reassembly_quality(self, stats) -> None:
        """文件级重组健康度上屏（12.2）；无统计一律「—」，不伪造读数。"""
        self.reassembly_last = stats if isinstance(stats, dict) else None
        self.reassembly_value.setText(format_reassembly_quality(stats))

