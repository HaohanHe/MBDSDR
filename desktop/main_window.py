# SPDX-License-Identifier: MIT
"""
MBDSDR 桌面端主窗口
====================
整合频谱显示、控制面板、状态面板、AI 对话面板。
支持主题切换、MCP 连接管理、OpenGL/软件渲染自动选择。
"""

import os
import sys
import json
import logging
import math
import threading
import time
from datetime import datetime
from copy import deepcopy
from typing import Optional, Dict

from PySide6.QtCore import QRect
import shiboken6

try:
    from desktop.window_geometry import make_window_state
    from desktop.window_geometry import reconcile_window_geometry
    from desktop.window_geometry import restore_window_geometry
except ImportError:  # 脚本上下文（python desktop/main.py）
    from window_geometry import make_window_state
    from window_geometry import reconcile_window_geometry
    from window_geometry import restore_window_geometry

logger = logging.getLogger(__name__)

# `main_window`（main.py 的裸导入）与 `desktop.main_window`（测试/工具的包式导入）
# 是同一文件的两个模块对象，模块级 `_WARN_THROTTLE_LAST` 因此有两份：同一进程里
# 同一 key 的告警各记各的（同故障落两条日志），测试里 `_WARN_THROTTLE_LAST.clear()`
# 清的也可能是「不是正在打日志的那一份」（限流状态没清掉 → 该出现的告警不出现）。
# 定性见 docs/redundancy-register.md §5.10。下面几行把另一个名字指回本模块。
sys.modules.setdefault(
    "desktop.main_window" if __name__ == "main_window" else "main_window",
    sys.modules[__name__])
# 只写 sys.modules 不够：`import desktop.main_window` 命中后导入器不再给父包
# setattr，属性访问会 AttributeError。裸导入先发生时父包通常还没导入，这里补一次。
if __name__ == "main_window":
    try:
        import desktop as _desktop_pkg
    except ImportError:   # 脚本上下文（python desktop/main.py）没有仓库根
        _desktop_pkg = None
    if _desktop_pkg is not None:
        setattr(_desktop_pkg, "main_window", sys.modules[__name__])

# 状态栏提示时长登记档（唯一口径，见 tests/test_status_message_durations.py）：
# QUICK   一眼读完的瞬时反馈（模式切换/已清空/扫频进度）
# NORMAL  普通结果（已保存/已应用/一般失败）
# IMPORTANT 需要用户注意（失败/断开/注意事项）
MSG_QUICK = 2000
MSG_NORMAL = 4000
MSG_IMPORTANT = 8000

#: 「未传参」哨兵：与显式传 None（没有上次生效值）区分开。
_UNSET = object()

# S8 断源感知：读线程卡死时 read_failed 可能永远发不出来（read_samples 阻塞在
# 驱动/套接字里），所以 UI 侧还要独立按数据新鲜度轮询后端 health。
# 轮询间隔 1s；超过 DATA_STALE_S 无真实数据即判掉线（AC-06.7「断源 2s 内可见」）；
# 刚建流水线的 HEALTH_GRACE_S 内不判，避免首帧延迟被误报成掉线。
HEALTH_POLL_MS = 1000
DATA_STALE_S = 2.0
#: 后端已报 stale 但迟迟不升级时，UI 侧最后的硬兜底（2 × 5s 心跳）。
#: 优先信后端 link_state=disconnected；这个值只用于「后端不报 link_state」
#: 的旧实现，避免界面永远停在「数据流中断」。
DATA_LOST_S = 10.0
HEALTH_GRACE_S = 3.0

#: 回放单次载入上限：2.4 MHz 下约 10 s、192 MB complex64。
#: 超限即截断并在界面明确告知——不静默丢样本，也不让一次回放吃掉数 GB。
REPLAY_MAX_SAMPLES = 24_000_000

#: 云台指令在后台线程执行。GUI 线程每拍最多等这么久收结果（快速后端仍在
#: 同一拍落地）；超过就本拍先放过，下一拍再收——绝不让云台把界面冻住。
GIMBAL_DISPATCH_GRACE_S = 0.05
#: 指令在途多久判超时并停止跟随。取略大于 rotctld 套接字超时（2.0s），
#: 让正常超时仍报它自己的原因（「超时（2.0s 未收齐应答）」）。
GIMBAL_DISPATCH_TIMEOUT_S = 2.5


def fill_sample_rate_combo(combo, device, preferred_hz=None) -> None:
    """按设备能力重建采样率下拉（主窗口与模块面板共用同一真值源）。

    - 设备报告量程 → 档位 = 后端离散表 ∩ 量程（不编中间档）；
    - 量程未知（含尚未连接）→ 单项显式说明且 data=None，应用侧按
      ``DEFAULT_SAMPLE_RATE_HZ`` 兜底；绝不把假档位摆进下拉。
    - ``preferred_hz``：默认选中档对齐该速率（桌面性能档默认连接率）；
      不传则按设备基准 DEFAULT_SAMPLE_RATE_HZ 对齐（模块面板/真值源口径）。
    """
    items = sample_rate_combo_items(device)
    combo.blockSignals(True)
    combo.clear()
    for text, hz in items:
        combo.addItem(text, hz)
    # 默认选中档：传 preferred_hz 时随性能档（省电），否则与设备基准对齐。
    combo.setCurrentIndex(default_sample_rate_combo_index(items, preferred_hz))
    combo.blockSignals(False)


def _focus_widget():
    """当前焦点控件（便于单测打桩）。"""
    from PySide6.QtWidgets import QApplication
    return QApplication.focusWidget()


#: 同 key 告警的限流时刻（monotonic 秒）。跟踪环 2 Hz，故障不限期会刷屏。
_WARN_THROTTLE_LAST: Dict[str, float] = {}


def _detail_bar_css() -> str:
    """「详细」抽屉统一样式：深色半透明底 + 浅字，落在任何主题上都清晰。"""
    return (
        "QWidget#topBarDetail { background-color: rgba(14,17,24,0.92); }"
        "QWidget#topBarDetail QLabel { color: #DCE4EF; background: transparent; }"
        "QWidget#topBarDetail QToolButton { color: #DCE4EF;"
        " background: transparent; border: 1px solid rgba(255,255,255,0.16);"
        " border-radius: 5px; padding: 2px 6px; }"
    )



def _warn_throttled(key: str, msg: str, *args, interval_s: float = 30.0) -> None:
    """同一 key 的 warning 在 interval_s 内只落一条。

    限流只压**日志频次**，不压上报：调用方仍要把原因写进状态栏/周期记录，
    否则就成了另一种静默。
    """
    now = time.monotonic()
    if now - _WARN_THROTTLE_LAST.get(key, -math.inf) < interval_s:
        return
    _WARN_THROTTLE_LAST[key] = now
    logger.warning(msg, *args)


def _snr_signal_present(snr_db, was_present: bool,
                        enter_db: float = 8.0, exit_db: float = 5.0) -> bool:
    """星点亮 SNR 回差判定：>=8 dB 点亮，<5 dB 熄灭，中间保持原态不抖动。

    无数据（None）不点亮（was_present 不延续——跟踪环里无频谱即无信号）。
    """
    if snr_db is None:
        return False
    if snr_db >= enter_db:
        return True
    if snr_db < exit_db:
        return False
    return bool(was_present)


def _normalize_bookmark(raw) -> tuple:
    """书签条目 → ``(freq_hz, name, mode, builtin, bandwidth_hz)``。

    带宽是后加字段：历史条目只有 ``(freq, name, mode, builtin)`` 四元组，
    缺带宽时记 0.0。0 的语义是「未记录带宽」——调谐侧据此不碰设备带宽，
    绝不拿当前带宽冒充书签带宽。旧四元组必须照读，不能因多一列读不出来。
    """
    item = tuple(raw)
    try:
        bw = float(item[4]) if len(item) > 4 else 0.0
    except (TypeError, ValueError):
        bw = 0.0
    if not math.isfinite(bw) or bw <= 0:
        bw = 0.0
    return (float(item[0]),
            str(item[1]) if len(item) > 1 else "",
            str(item[2]) if len(item) > 2 else "",
            bool(item[3]) if len(item) > 3 else False,
            bw)


def _fmt_dbfs(value) -> str:
    """引擎/IQ 路径电平：dBFS、1 位小数；缺失/NaN 显「—」（U-02/N-03）。

    绝不把缺值渲染成 0——0 dBFS 是满量程，会被读成「信号很强」。
    """
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    if abs(v) < 0.05:          # 负零归零（N-02）
        v = 0.0
    return f"{v:.1f} dBFS"


def _fmt_rssi_mcp(value) -> str:
    """MCP 固件状态里的 RSSI：SI4732 的 dBµV（0–127，整数）。

    数据源：ai-sdr-mini-kicad/ai_sdr_mini_firmware_v0.5_WebOTA.ino:336
    ``state.si4732_rssi = resp[4];  // RSSI (0-127 dBuV)``。它与引擎 IQ 的
    dBFS 不是同一物理量，不得共用「dBFS」标签；缺值一律「—」。
    """
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    return f"{v:.0f} dBµV"


def format_doppler_status(st) -> str:
    """把 get_doppler_compensation_status()/doppler_status() 的读数渲染成一行。

    红线：applied_hz=None 一律显示 "—"（"不是我在施加/我不知道具体值"），
    绝不渲染成 0——0 的语义是"算出来确实是 0"，两者混了就是假读数。
    规则先命中先显示：
      error → 后端施加 → Python 基带 → 调谐器施加 → 其余（未补偿）
    """
    st = dict(st or {})
    if str(st.get("error") or "").strip():
        return "补偿失败"

    def _hz(value, digits=0):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return "—"
        if abs(v) < 0.5 * 10 ** (-digits):
            v = 0.0          # N-02：不显示「-0 Hz」
        return f"{v:+.{digits}f} Hz"

    applied_by = str(st.get("applied_by") or "none").lower()
    applied = st.get("applied_hz")
    predicted = st.get("predicted_hz")
    note = f"预测 {_hz(predicted)}" if predicted is not None else ""

    if applied_by == "backend":
        return "—（由后端施加）" + (f" · {note}" if note else "")
    if applied_by == "python":
        txt = ("—" if applied is None else _hz(applied, 1)) + "（Python 基带）"
        if st.get("settling"):
            txt += "（切换中）"
        return txt
    if (applied_by == "none"
            and str(st.get("application") or "") == "tuner"
            and bool(st.get("enabled")) and predicted is not None):
        return "—（由调谐器施加）"
    if applied is None:
        txt = "—（未补偿）"  # 红线：null 绝不显示 0
    elif float(applied) == 0.0:
        txt = "0 Hz（未补偿）"
    else:
        txt = f"{_hz(applied, 1)}（未补偿）"
    reason = str(st.get("reason") or "").strip()
    return txt + (f" · {reason}" if reason else "")


def _record_segment_path(base_path: str, index: int) -> str:
    """分段落盘路径：第 1 段用原路径，其后 ``<stem>_part<N><ext>``。"""
    if index <= 1:
        return base_path
    stem, ext = os.path.splitext(base_path)
    return f"{stem}_part{index}{ext}"


def _unique_record_path(path: str) -> str:
    """同名录音（.iq 或其 .json sidecar）已存在时换名，绝不覆盖旧录音。

    文件名只精确到秒；停止后同一秒内再次开始会命中同一路径，旧实现的
    ``open(path, "wb")`` 会把上一段直接截断。这里只换名、不弹窗——
    弹窗会打断正在进行的录音，静默换名既不丢数据也不阻塞。
    """
    def _taken(p: str) -> bool:
        return os.path.exists(p) or os.path.exists(p + ".json")

    if not _taken(path):
        return path
    stem, ext = os.path.splitext(path)
    idx = 2
    while True:
        cand = f"{stem}_{idx}{ext}"
        if not _taken(cand):
            return cand
        idx += 1


#: 扩展名 → 回放格式（与 mbdsdr_ai.baseband_io._format_from_path 同口径）。
#: 只用于「sidecar 声明格式 vs 扩展名」冲突归因；真正读盘仍以 sidecar 为准。
_EXT_IQ_FORMAT = {
    ".wav": "wav", ".cs16": "cs16", ".cu8": "cu8", ".u8": "cu8",
    ".bin": "cu8", ".cf32": "cf32", ".cfile": "cf32", ".iq": "cf32",
}


def _fmt_rate_msps(hz) -> str:
    """采样率 → ``2.400 MS/s``；无法判定时显式「未知」，不拿 0 冒充。"""
    try:
        v = float(hz)
    except (TypeError, ValueError):
        return "未知"
    if not math.isfinite(v) or v <= 0:
        return "未知"
    return f"{v / 1e6:.3f} MS/s"


def replay_source_notice(rec: dict, current_sr=None):
    """回放前的元数据归因：返回 ``(kind, text)``，``None`` 表示无需说明。

    ``kind`` 取 ``"information"`` / ``"warning"``。三类必须说清楚的情形：
      1. 录音是中止的半成品（sidecar complete=false）；
      2. 缺 sidecar / 缺 sample_rate——采样率是默认假设值，会变调；
      3. 文件采样率与当前设置不同——回放按文件自身速率解码（离线，不依赖
         设备设置），并给出当前设置值，避免用户把「没声」归因到看不见的地方；
      4. sidecar 声明格式与扩展名指向不同格式——按 sidecar 读，但要说出来。

    绝不把「按默认 2.4 MS/s 猜的」装成实测元数据，也绝不静默。
    """
    parts = []
    kind = "information"

    if rec.get("complete") is False:
        kind = "warning"
        reason = str(rec.get("aborted_reason") or "").strip() or "未记录"
        parts.append(
            f"该录音在录制中中止（原因：{reason}），文件不完整；"
            f"本次只回放已写入的 {int(rec.get('samples') or 0):,} 个样本。")

    if rec.get("metadata_missing"):
        kind = "warning"
        parts.append(
            "该文件没有 sidecar 元数据：格式按扩展名推断为 "
            f"{rec.get('format') or '未知'}，采样率按默认 2.400 MS/s 回放。"
            "若录制时不是这个速率，回放会变调、时长也不准。")
    elif rec.get("sample_rate_assumed"):
        kind = "warning"
        parts.append(
            "该文件的 sidecar 缺少 sample_rate，采样率按默认 2.400 MS/s 回放；"
            "若录制时不是这个速率，回放会变调、时长也不准。")
    else:
        try:
            rate = float(rec.get("sample_rate") or 0.0)
        except (TypeError, ValueError):
            rate = 0.0
        try:
            cur = float(current_sr) if current_sr is not None else 0.0
        except (TypeError, ValueError):
            cur = 0.0
        # 两边都已知且差异超过 1%（或 1 Hz）才提示：相同速率不打扰用户。
        if rate > 0 and cur > 0 and abs(rate - cur) > max(1.0, 0.01 * cur):
            parts.append(
                f"文件采样率 {_fmt_rate_msps(rate)}，当前设置 "
                f"{_fmt_rate_msps(cur)}。回放按文件自身的采样率离线解码，"
                "与设备设置无关；若没有声音，请检查解调模式、静噪与音量。")

    meta_fmt = str(rec.get("format") or "")
    ext = os.path.splitext(str(rec.get("path") or ""))[1].lower()
    ext_fmt = _EXT_IQ_FORMAT.get(ext, "")
    if (meta_fmt and ext_fmt and meta_fmt != ext_fmt
            and not rec.get("metadata_missing")):
        kind = "warning"
        parts.append(
            f"sidecar 声明格式 {meta_fmt}，文件扩展名指向 {ext_fmt}；"
            f"本次按 sidecar 的 {meta_fmt} 读取。若听到杂音或没有声音，"
            "请确认文件真实格式。")

    if not parts:
        return None
    return kind, " ".join(parts)


def _planetarium_overlay_pos(sky_w: int, sky_h: int, strip_w: int,
                             # QRect 的 import 在本 def 之后（Qt 导入块靠下）；
                             # 3.12/3.13 注解即时求值，不加引号 def 时就 NameError。
                             strip_h: int, bar_rect: "QRect",
                             margin: int = 12, gap: int = 8) -> tuple[int, int]:
    """浮层坐标：默认贴右上角 ``margin``；仅当真的压到 AI 命令栏时才下移。

    下移后再也不会自动回弹，所以判定必须基于当前几何而不是一次性开关：
    窗口变宽、浮层与命令栏不再相交时，下一次重排（resize 事件）回到上 12。
    """
    x = max(margin, sky_w - strip_w - margin)
    y = margin
    if bar_rect.isValid() and QRect(x, y, strip_w, strip_h).intersects(bar_rect):
        y = bar_rect.bottom() + 1 + gap
    return x, y


def _tx_unapplied_reason(note) -> str:
    """把 resolve_tx_doppler 的 reason 归成读数里的短标签（只做措辞，不算 Δ）。"""
    reason = str((note or {}).get("reason") or "").strip()
    if "已关闭" in reason:
        return "已关闭"
    if "无目标" in reason:
        return "无目标"
    if "后端补偿已接管" in reason:
        return "后端补偿已接管"
    if "未开启" in reason:
        return "补偿未开启"
    return reason or "原因未知"


#: 无 SDR 设备时的统一引导（横幅/状态栏同一份：发生了什么 + 可能原因 + 下一步）。
_NO_SDR_HINT = (
    "没找到 SDR 设备。可能原因：USB 没插好、缺驱动，或被其他程序占用。"
    "下一步：接好设备后点工具栏「连接」重试；"
    "RTL-SDR 需先用 Zadig 安装 WinUSB 驱动，远端设备可用 rtl_tcp。")

#: 首屏只说人话：横幅/状态栏用短句，上面那一长串排查细节留在 tooltip
#: 与状态栏「查看怎么办」里。第一次打开没插设备是常态，不该被报错糊脸。
#:
#: 两套形态（2026-11-12 实测。MiSans 9pt 是本项目生产字体，offscreen 下需
#: `QFontDatabase.addApplicationFont` 显式加载；未加载时回退字体读数更宽，
#: 括号内为回退值）：
#:   窄形态 171px（回退 216px）：左栏下限 260 ⇒ 横幅 258、内容区 240；
#:                860/900 都用它。
#:   宽形态 267px（回退 312px）：1280 下内容区 458 → 整句显示。
#: 断点按**内容区**（width-18，QSS padding+border）选：宽形态放得下才用，
#: 否则回落窄形态；窄形态在任何允许的窗口宽下都放得下（内容区地板 240 >
#: 171），没有空档。
_NO_SDR_BRIEF = "还没接 SDR · 点连接或看星象仪"
_NO_SDR_BRIEF_WIDE = "还没接 SDR · 插上设备点「连接」，或先逛星象仪"

#: 星象仪底部频谱条的未连接提示：全屏窗里没有工具栏，必须先告诉人怎么回去。
_PLANETARIUM_OFFLINE_HINT = "按 Esc 回主界面，点「连接」选设备"

#: 站址标注：坐标本身不在 UI 层写死，见 _preview_site()。
_PREVIEW_SITE_NOTE = "中性示例站 45.0°N 120.0°E · 非你的位置"


def _preview_site():
    """「先看看示例天空」的坐标：复用仓库唯一的中性示例站。

    ``mbdsdr_ai.solar_system.SAMPLE_SITE`` 明写「中性示例站，不指向任何
    真实默认站址」。UI 层不写死城市经纬度——``test_no_sim_regression``
    的防回潮守卫禁止生产代码出现硬编码假坐标（含作者所在城市变体）。
    """
    from mbdsdr_ai.solar_system import SAMPLE_SITE
    return (float(SAMPLE_SITE.latitude_deg),
            float(SAMPLE_SITE.longitude_deg))


def _night_observation_time(lat_deg: float, lon_deg: float, local_time=None):
    """输入 QDateTime 所在本地日的暮光终；省略时用本机实际今天。

    站址没有时区数据，不从经度猜时区。Qt 输入的时区负责本地日边界和
    DST；求解器按 UTC 自然日扫描，因此先求覆盖本地日的 UTC 日候选，
    再按输入时区筛回所选日期。只在该日内优先 -18°、退回 -6°；没有
    事件就返回 None，不能悄悄捡明晚。
    """
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from PySide6.QtCore import QDateTime
    from math import floor
    from time_machine import qdatetime_from_unix, unix_from_qdatetime
    from mbdsdr_ai.atmosphere import (ASTRONOMICAL_TWILIGHT_ALT_DEG,
                                      CIVIL_TWILIGHT_ALT_DEG,
                                      compute_twilight_times)

    selected = QDateTime.currentDateTime() if local_time is None else local_time
    if not selected.isValid():
        raise ValueError("本地日期无效")
    zone, local_day = selected.timeZone(), selected.date()
    start = local_day.startOfDay(zone)
    end = local_day.addDays(1).startOfDay(zone)
    if not start.isValid() or not end.isValid():
        raise ValueError("本地日边界不可用")
    day = datetime.fromtimestamp(unix_from_qdatetime(start), timezone.utc).date()
    last = datetime.fromtimestamp(unix_from_qdatetime(end) - 1, timezone.utc).date()
    station = SimpleNamespace(lat_deg=float(lat_deg), lon_deg=float(lon_deg))
    astronomical, civil = [], []
    while day <= last:
        info = compute_twilight_times(day, station)
        for event, candidates in ((info.astronomical_twilight_end, astronomical),
                                  (info.civil_twilight_end, civil)):
            # 日期筛选不能把午夜前的分数秒四舍五入到隔日。
            if (event is not None and
                    qdatetime_from_unix(floor(event.timestamp())).toTimeZone(zone).date()
                    == local_day):
                candidates.append(event)
        day += timedelta(days=1)
    if astronomical:
        return min(astronomical), ASTRONOMICAL_TWILIGHT_ALT_DEG
    if civil:
        return min(civil), CIVIL_TWILIGHT_ALT_DEG
    return None


def _stargazing_chip_text(payload) -> "tuple[str, str]":
    """观星指数按钮 (文案, tooltip)；纯函数，不联网，便于单测。

    payload 由 ``_TonightIndexWorker`` 给出：
      ``{"ok": True, "index": stargazing_index(...), "note": 取数来源,
         "station": {"lat","lon"}, "taken_at": 快照时刻, "snapshot_path": path}``
      或 ``{"ok": False, "reason": "..."}``。

    口径：**没分就说没分**——不把缺测渲染成「尚可」，也不拿别站云量顶替。
    """
    if not payload:
        return ("观星指数 —",
                "点一下取本机当前站址的云量与月光，算综合观星指数。")
    if not payload.get("ok"):
        reason = str(payload.get("reason") or "取数失败")
        return ("观星指数 未知", f"未给指数：{reason}")
    index = payload.get("index") or {}
    astro = payload.get("astro") or {}
    astro_tip = ""
    if astro.get("known"):
        astro_tip = (f"\n视宁度/透明度：{astro.get('text')}"
                     f"（7Timer 预报 {astro.get('at') or '时刻缺失'}，非实测）")
    elif astro.get("reason"):
        astro_tip = f"\n视宁度/透明度未取到：{astro['reason']}"
    note = str(payload.get("note") or "")
    taken = str(payload.get("taken_at") or "")
    station = payload.get("station") or {}
    site_txt = ""
    try:
        site_txt = f"{float(station.get('lat')):.2f}, {float(station.get('lon')):.2f}"
    except (TypeError, ValueError):
        site_txt = ""
    footer = []
    if note:
        footer.append(f"取数：{note}")
    if taken:
        footer.append(f"快照 {taken}")
    if site_txt:
        footer.append(f"站址 {site_txt}")
    footer.append("经验权重（云量为主、月光最多扣 35%），非权威评分，"
                  "只代表采样时刻；点一下重新取数。")
    if not index.get("known"):
        reason = str(index.get("reason") or "缺少云量实况")
        text = f"观星指数 未知\n原因：{reason}" + astro_tip
        if footer:
            text += "\n" + " · ".join(footer)
        return ("观星指数 未知", text)
    score = index.get("score")
    level = str(index.get("level_zh") or "未知")
    detail = str(index.get("text") or "")
    text = f"观星指数 {score:g}/100（{level}）"
    if detail:
        text += f"\n{detail}"
    text += astro_tip
    if footer:
        text += "\n" + " · ".join(footer)
    return (f"观星指数 {score:g}/100 {level}", text)


def format_tx_doppler(note, *, failed_reason=None, replay: bool = False) -> str:
    """把 resolve_tx_doppler 的 note 渲染成发射频点读数（纯展示，零 Δ 计算）。

    契约：``resolve_tx_doppler(nominal_hz, None) -> (freq_hz, note)``；
    note 里的 nominal_hz / freq_hz / delta_hz / target 是唯一真相源，
    本函数只排版，绝不用 UI 侧再算一遍偏移（否则两套数学必然分叉）。

    红线：null（未知）一律显示「—」，绝不渲染成 0；发射失败只出
    「未发射（原因）」，不得残留「已预偏」。
    MHz 用 6 位小数（1 kHz 级预偏否则看不见），Δ 保留 0.1 Hz。
    """
    if replay:
        return "未预偏（回放，保持原频率）"
    failed = str(failed_reason or "").strip()
    if failed:
        return f"未发射（{failed}）"
    if not isinstance(note, dict) or not note:
        return "—"

    def _mhz(value) -> str:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return "—"
        if not math.isfinite(v):
            return "—"
        if abs(v) < 0.5:      # N-02：负零/亚 Hz 残差不写成「-0.000000」
            v = 0.0
        return f"{v / 1e6:.6f} MHz"

    nominal = note.get("nominal_hz")
    freq = note.get("freq_hz")
    if nominal is None or freq is None:
        return "—"

    if bool(note.get("applied")):
        delta = note.get("delta_hz")
        try:
            dv = float(delta)
            if not math.isfinite(dv):
                raise ValueError
            if abs(dv) < 0.05:
                dv = 0.0       # N-02：不显示「-0.0 Hz」
            delta_txt = f"{dv:+.1f} Hz"
        except (TypeError, ValueError):
            delta_txt = "—"  # 未知偏移不编造成 0
        mode_txt = "显式" if str(note.get("mode") or "") == "on" else "自动"
        head = f"发波 {_mhz(freq)}（已预偏 {delta_txt}，{mode_txt}）"
        tail = f"标称 {_mhz(nominal)}"
        target = str(note.get("target") or "").strip()
        if target:
            tail += f"，目标 {target}"
        return f"{head} · {tail}"

    return (f"发波 {_mhz(freq)}（未预偏：{_tx_unapplied_reason(note)}）"
            f" · 标称 {_mhz(nominal)}")


def ptt_state(backend) -> tuple[str, bool, bool]:
    """PTT 常驻能力文案（docs/doppler-compensation.md §3.8.2）。

    返回 ``(文案, 是否可点, 是否带常驻警示)``。唯一文案事实源是
    ``backend.tx_capability()``；前两步（类上有写流实现 / 设备声明）只用于
    cap 缺字段时兜底，**绝不据此下「没有 TX 通道」的结论**——「驱动级可发、
    本路径未接入」与「硬件仅接收」必须分开显示。``verified`` 只读不推。
    """
    if backend is None:
        return "本后端发射：未连接设备（能力未知）", False, False

    impl = callable(getattr(type(backend), "write_tx", None))
    supports = getattr(backend, "supports_tx", None)
    declared = bool(supports()) if callable(supports) else False
    cap: dict = {}
    get_cap = getattr(backend, "tx_capability", None)
    if callable(get_cap):
        try:
            raw = get_cap()
        except Exception as e:  # noqa: BLE001 - 能力查询失败按「未知」降级，但要留证
            logger.warning("读取发射能力矩阵失败: %s", e)
            raw = None
        if isinstance(raw, dict):
            cap = raw
        elif raw is not None:
            logger.warning("发射能力矩阵格式异常（应为 dict）: %r", raw)

    impl = bool(cap.get("implemented", impl))
    declared = bool(cap.get("declared", declared))
    driver = cap.get("driver_capable")
    ready = bool(cap.get("ready"))
    verified = bool(cap.get("verified"))
    reason = str(cap.get("blocked_reason") or "")
    if "connected" in cap:
        connected = cap.get("connected")
    else:
        st = getattr(backend, "status", None)
        connected = getattr(st, "connected", None)

    # 判定顺序是显式的（F2）：先按「实现」分叉，再看「就绪」；
    # 不允许「声明 / 驱动可发」这些旁证把已实现的路径说成未实现。
    if not impl:
        if declared:
            return "本后端发射：仅有声明 / 未实现（不可发射）", False, False
        if driver is True:
            return "本后端发射：驱动级可发 / 本路径未接入（不可发射）", False, False
        if driver is False:
            # F3：硬件真不能发（换设备）与软件没实现（等版本）是两条行动建议
            return "本后端发射：本设备硬件不支持发射（驱动报告 0 个 TX 通道）", False, False
        if reason == "driver_capability_unknown":
            return "本后端发射：能力未知（未连接/驱动未报告）", False, False
        return "本后端发射：本后端尚未实现发射（该驱动没有 TX 代码路径）", False, False

    if not ready:
        # F1：HackRF/USRP/Pluto 有 write_tx，只是没连设备——插上就能发，
        # 不能显示成「未实现」，否则用户会以为这台机器根本不能发射。
        if connected is False:
            return "本后端发射：已实现，但设备未连接（连上即可发射）", False, False
        return "本后端发射：已实现，但当前不可发射（未就绪）", False, False

    if verified:
        return "本后端发射：驱动级已实现 / 真机已验证", True, False
    return "本后端发射：驱动级已实现 / 真机未验证", True, True


def _is_text_entry_widget(w) -> bool:
    """是否为文本输入类控件（Ctrl+C 应走标准复制语义）。"""
    if w is None:
        return False
    from PySide6.QtWidgets import (
        QAbstractSpinBox, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit,
    )
    if isinstance(w, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
        return True
    if isinstance(w, QComboBox) and w.isEditable():
        return True
    return False

import l10n   # i18n 加载层（Qt Linguist）；同级裸导入，双上下文由 desktop/__init__ 垫片保证

import connect_request_store as _req_store  # 设备参数唯一真值/会话写门

import numpy as np

from PySide6.QtCore import (
    QEvent, Qt, QTimer, Slot, QDateTime, QTimeZone, QThread, Signal, QSettings,
    QRect, QPoint, QRectF, QEventLoop, QObject, QUrl,
)
from PySide6.QtGui import (
    QAction, QActionGroup, QKeySequence, QFont, QShortcut, QGuiApplication,
    QColor, QPainter, QDesktopServices,
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QTabWidget, QStatusBar, QToolBar, QMenuBar, QMenu, QLabel,
    QFileDialog, QMessageBox, QInputDialog, QComboBox, QPushButton,
    QFrame, QSizePolicy, QDialog, QDialogButtonBox, QLineEdit,
    QGroupBox, QFormLayout, QSlider, QSpinBox, QCheckBox,
    QDoubleSpinBox, QProgressDialog, QDockWidget, QScrollArea,
    QStackedWidget, QStackedLayout, QToolButton, QStyle, QToolTip, QGridLayout,
)

# 确保能导入同目录模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# 确保能导入仓库根下的 mbdsdr_ai 包（baseband_io / audio_out / sdr_backend）
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from themes import get_theme, THEMES, DEFAULT_THEME, qss_font_size
from mbdsdr_ai.net_utils import parse_host_port
from mbdsdr_ai.tool_results import tool_success
# 强调色底上的墨色由 themes 按实际对比度算（浅色主题白字只有 3.09:1）
from themes import _on_primary as _primary_ink
from shortcuts import bind as _key
from spectrum_widget import HAS_OPENGL, owns_local_shortcuts
# 面板控件一律经 panel_registry 的声明式工厂构造（见 PanelSpec.factory）；
# 主窗口只负责接线与布局，不再逐个 import + new。
# 错误码 → 帮助「怎么办」入口（无对应条目的 code 不出链接，见 error_remedy）
from error_remedy import (
    RemedyLinkLabel, attach_remedy_link, build_diagnostics_link,
    classify_connect_error, classify_record_dir_error, humanize_connect_error,
)
# 非模态通知条：有 remedy 的错误不再弹模态框，改为顶部常驻条 + 可执行建议
from notification_bar import NotificationBar
from mode_registry import (
    default_bandwidth,
    audio_cutoff,
    demodulate,
    get as get_mode,
)
from mcp_worker import MCPWorkerManager
from mcp_protocol import GATE_PARAM, is_write_tool
from rf_sky_view import SkyObject, AntennaPointing, HeatmapCell, SatelliteTracker
# CarWith 设计体系：token 单例 / 面板注册表 / Dock 布局管理器
from tokens import tokens, ui_mono_family_css
from right_column import RightColumn
from floating_panel import FloatingPanel
from time_machine import TimeMachineDialog, format_offset
from station_sync import (
    clear_config_site, gui_site_from, read_config_site, write_config_site,
)
from location_panel import LocationPanel
from panel_registry import registry
from dock_layout_manager import DockLayoutManager
from constants import (
    CONNECT_SAMPLE_RATE_KEY,
    DEFAULT_SAMPLE_RATE_HZ,
    default_sample_rate_combo_index,
    format_sample_rate,
    sample_rate_combo_items,
)
# 桌面性能档：内核 2.4 MS/s 是设备基准，不是桌面默认工作速率。
# 用户 2026-11-10「电脑没有那么强大…得让路」。
try:
    from perf_profile import profile as _perf_profile
    from perf_profile import sample_rate_for as _perf_sample_rate
except ImportError:  # pragma: no cover - 单独打包时兜底
    _perf_profile = None
    _perf_sample_rate = None
# 气象云图 / 卫星跟踪 / 新时空 / ADS-B 航路面板的控件类由 panel_registry
# 的工厂持有；这里只保留主窗口自己要用的符号（tle_band_badge）。
from sat_track_panel import tle_band_badge

# 内核能力面板（扫频 / 自动调制识别 / 书签管理 / 远程服务设置）。
# 扫频/调制/书签的控件类由 panel_registry 工厂持有；远程服务设置需要注入
# settings，无法零参构造，仍在下方直接 import（见 §6.1 登记说明）。
try:
    from settings_panel import ServiceSettingsPanel, SettingsPanel
except Exception:  # pragma: no cover
    ServiceSettingsPanel = None  # type: ignore
    SettingsPanel = None  # type: ignore
# 多 VFO 面板需要注入主窗口共享的 vfo_manager（零参会另起一套 VFO 列表，
# 与主窗口分叉），故不走注册表工厂，仍直接构造。
try:
    from vfo_panel import VfoPanel
except Exception:  # pragma: no cover
    VfoPanel = None  # type: ignore
# 卫星闭环跟踪器（mbdsdr_ai.sat_tracker）：选中卫星->实时 az/el/多普勒->自动调谐。
# 用别名避免与 rf_sky_view 里的展示型 SatelliteTracker 冲突。缺 skyfield 时降级。
try:
    from mbdsdr_ai.sat_tracker import SatelliteTracker as LoopSatTracker
except Exception:  # pragma: no cover
    LoopSatTracker = None  # type: ignore
# 运行参数持久化（频率/增益/模式/带宽/采样率/呼号/AGC/主题 落 JSON，退出不丢）
from settings import (DesktopSettings, default_record_dir,
                      record_dir_needs_confirmation,
                      volume_pct_to_hw, volume_hw_to_pct)
# 触屏/Surface/平板二合一适配：单例管理器 + 触控目标/手势辅助。
from touch_manager import touch_manager
from touch_helpers import (enable_touch_events, apply_touch_target,
                           apply_touch_targets)

# 声卡实时输出（可选依赖，导入失败也不拖垮 GUI）
try:
    from mbdsdr_ai.audio_out import AudioPlayer
except Exception:  # pragma: no cover
    AudioPlayer = None  # type: ignore
# 真实串口 GNSS（NMEA）：插上模块后 auto_detect 定位；缺 pyserial 等依赖时降级为 none
try:
    from mbdsdr_ai.gnss_monitor import RealGNSSMonitor
except Exception:  # pragma: no cover
    RealGNSSMonitor = None  # type: ignore
# 多 VFO 状态管理 + 多线程接收流水线（可缺依赖降级，不拖垮 GUI）
try:
    from mbdsdr_ai.vfo_manager import VfoManager
except Exception:  # pragma: no cover
    VfoManager = None  # type: ignore
try:
    from receive_pipeline import ReceivePipeline, SharedDemodConfig
except Exception:  # pragma: no cover
    ReceivePipeline = None  # type: ignore
    SharedDemodConfig = None  # type: ignore
try:
    # 静噪滑杆初值的唯一权威来源（滑杆刻度 -100..-20，-50 ≈ 6 dB 余量）
    from mbdsdr_ai.squelch import DEFAULT_SQUELCH_DBFS
except Exception:  # pragma: no cover
    DEFAULT_SQUELCH_DBFS = None  # type: ignore


class _TonightIndexWorker(QThread):
    """后台算「今夜观星指数」：取云量快照 + 本地历表月光，不阻塞 UI。

    诚实口径（与 ``mbdsdr_ai/astronomy/tonight.py`` 一致）：

    * 快照里的站址必须与本次站址匹配（``snapshot_station_matches``），
      别站的云量不拿来判你头顶的天；
    * 无云量 → ``stargazing_index`` 自会返回 ``known=False``，不按晴天假设；
    * 离线且无匹配快照 → 不现采，交给判定层说「未联网，不猜」。

    网络只在工作线程里碰；主线程只收 dict。
    """

    finished_payload = Signal(dict)

    def __init__(self, lat: float, lon: float, parent=None):
        super().__init__(parent)
        self._lat = float(lat)
        self._lon = float(lon)

    def run(self):
        try:
            from datetime import datetime, timezone

            from mbdsdr_ai import space_weather as sw
            from mbdsdr_ai.astronomy import tonight as tn

            snap = None
            path = ""
            note = ""
            cached = sw.latest_snapshot(max_age_h=0.25)
            if cached is not None and sw.snapshot_station_matches(
                    cached[0], self._lat, self._lon):
                snap, path = cached
                note = "新鲜快照（15 分钟内，站址匹配）"
            elif os.environ.get(sw.OFFLINE_ENV) == "1":
                note = "没有与本站址匹配的新鲜快照，且已禁用联网采集"
            else:
                stale = cached is not None
                snap = sw.collect_snapshot(lat=self._lat, lon=self._lon)
                note = "现采" if not stale else "现采（旧快照站址不符，未采用）"
                try:
                    path = sw.save_snapshot(snap)
                except Exception:
                    path = ""
            moon = _moon_sample_at(self._lat, self._lon)
            report = tn.assess_tonight(
                snap, self._lat, self._lon, moon=moon,
                at=datetime.now(timezone.utc))
            self.finished_payload.emit({
                "ok": True,
                "index": report.get("index") or {},
                "astro": report.get("astro") or {},
                "note": note,
                "station": {"lat": self._lat, "lon": self._lon},
                "taken_at": (snap or {}).get("taken_at", ""),
                "snapshot_path": path,
            })
        except Exception as e:  # noqa: BLE001 - 失败必须可见，不许静默
            self.finished_payload.emit(
                {"ok": False, "reason": f"{type(e).__name__}: {e}"})


def _moon_sample_at(lat: float, lon: float):
    """本地历表算单时刻月球照亮比例/高度；算不出返回 None（不猜）。

    与 ``sky_tools`` 的月光采样同口径，但不联网下载历表。
    """
    try:
        from datetime import datetime, timezone

        from mbdsdr_ai.solar_system import GroundStation as _Station
        from mbdsdr_ai.solar_system import get_moon_position

        when = datetime.now(timezone.utc)
        pos = get_moon_position(when, _Station(float(lat), float(lon), 0.0))
        if pos is None or pos.illumination is None:
            return None
        return {
            "illumination": float(pos.illumination),
            "alt_deg": float(pos.alt_deg),
            "at": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": f"local_ephemeris:{pos.backend}",
        }
    except Exception:
        return None


class _SweepWorker(QThread):
    """后台宽带扫频线程：步进调谐真实 SDR → 逐段 PSD → 拼接 → 活动信号提取。

    对标 SDR++ Frequency Scanner 的交互模式：在独立线程里逐中心频率
    set_frequency → read_samples，主线程只负责进度/取消与结果回贴。
    acquire 回调直接驱动真实后端，绝不合成 IQ；取消通过 _cancel 标志在下一个
    调谐段边界生效（read_samples 自带 1s 超时，不会永久阻塞）。
    """

    progress = Signal(float)            # 当前正在调谐的中心频率 Hz（仅作进度提示）
    finished_ok = Signal(object)        # sweep.SweepResult
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, backend, f_start_hz: float, f_stop_hz: float,
                 sample_rate_hz: float, step_hz: float, overlap: float,
                 dwell_samples: int, parent=None):
        super().__init__(parent)
        self._backend = backend
        self._f0 = float(f_start_hz)
        self._f1 = float(f_stop_hz)
        self._sr = float(sample_rate_hz)
        self._step = float(step_hz)
        self._overlap = float(overlap)
        self._dwell = int(dwell_samples)
        self._cancel = False

    def cancel(self):
        """请求取消：在下一个调谐段边界停止。"""
        self._cancel = True

    def run(self):
        import time as _time
        try:
            from mbdsdr_ai.sweep import sweep_scan
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"sweep 模块导入失败: {e}")
            return

        backend = self._backend

        # 调谐失败（异常或显式 False）必须中止整次扫频：继续采样只会得到
        # "旧频率上的样本"，最后产出"该频段无电台"的伪结论。
        refused = {}

        def acquire(center_hz, sample_rate_hz, n):
            if self._cancel:
                return None
            try:
                applied = backend.set_frequency(float(center_hz))
            except Exception as e:
                refused.setdefault(
                    "reason", f"调谐到 {center_hz / 1e6:.3f} MHz 失败：{e}")
                return None
            if applied is False:
                status = getattr(backend, "status", None)
                reason = getattr(status, "error", "") or (
                    f"调谐到 {center_hz / 1e6:.3f} MHz 未落到硬件（设备拒绝该频率）")
                refused.setdefault("reason", reason)
                return None
            # 调谐后短暂驻留，让 AGC/滤波器稳定（SDR++ scanner 换频后也会等）
            _time.sleep(0.04)
            try:
                iq = backend.read_samples(int(n))
            except Exception:
                return None
            self.progress.emit(float(center_hz))
            return iq

        try:
            result = sweep_scan(
                acquire, self._f0, self._f1, self._sr,
                step_hz=self._step, overlap=self._overlap,
                dwell_samples=self._dwell,
            )
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))
            return
        if self._cancel:
            self.cancelled.emit()
        elif refused:
            # 不能用剩余频点的"0 台"结果冒充扫频成功。
            self.failed.emit(
                f"扫频中止：{refused['reason']}；未在旧频率继续采样，结果不可信")
        else:
            self.finished_ok.emit(result)


class _PlanetariumWindow(QWidget):
    """星象仪独立顶层窗口（真·全屏，可单独拖到第二块屏）。

    用户口径（2026-11-10）：「星象仪要独立全屏，不是软件 windowed 全屏」。
    星象仪页整体搬进这个窗口，部件对象身份不变；主窗口留在 IDE 形态，
    两块屏可以一边看天、一边操作 SDR。Esc / 关窗 = 退出形态，不退出软件。
    """

    def __init__(self, owner):
        super().__init__(None, Qt.Window)
        self._owner = owner
        self.setObjectName("planetariumWindow")
        self.setWindowTitle("MBDSDR")
        self.setStyleSheet(
            "QWidget#planetariumWindow { background-color: #000000; }")

    def keyPressEvent(self, event):  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key_Escape:
            self._owner._on_escape()
            event.accept()
            return
        if event.key() == Qt.Key_F11:
            self._owner._toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):  # noqa: N802 - Qt 命名
        # 关掉天空窗 = 退出星象仪形态（回主窗口），不是退出整个软件
        self._owner.set_app_mode("ide")
        super().closeEvent(event)


class _NightVeil(QWidget):
    """夜视红光纱罩：盖在整块画面上，把浮层一起压红。

    为什么不是逐控件改样式/逐控件着色：
      - 按钮各自带内联样式、图标由主题画，逐个换色既漏又难维护，新加一个
        浮层就漏一块白；
      - ``QGraphicsColorizeEffect`` 对带样式表底的控件会把整块底压成饱和红
        （实测深色面板变成 #EC5955 的亮红板子），白天那层"深色半透明玻璃"
        的层次全丢了。
    一层半透明深红纱对任何新控件自动生效，且**乘以原色**的观感是整体压暗
    转红，不是糊一层红漆。``WA_TransparentForMouseEvents`` 保证点击穿透，
    按钮照常可点。

    宿主（星象仪页 / 地点面板）resize 时自动铺满；宿主再 ``raise_()`` 一次
    即可重新压到最上层。
    """

    #: rgba(60,6,5,165/255≈0.65)：白字压到约 129 的暗红、深底压到 44，
    #: 对比仍在；蓝/青图标（找星、时间）也被压掉——夜里最毁暗适应的正是
    #: 蓝光，弱纱罩（alpha≈0.39）会让它们原色漏出来。
    TINT = (60, 6, 5, 165)

    def __init__(self, host: QWidget, tint=None):
        super().__init__(host)
        self.setObjectName("nightVeil")
        # 允许逐处覆盖：地点面板整块是地图，压到 0.65 就看不清路了，
        # 那里用弱一档的纱罩（泥红而不是暗红）。
        self.TINT = tuple(tint) if tint else tuple(type(self).TINT)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._host = host
        self.setGeometry(host.rect())
        self.hide()
        host.installEventFilter(self)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if obj is self._host and event.type() == QEvent.Resize:
            self.setGeometry(self._host.rect())
        return False

    def paintEvent(self, _event):  # noqa: N802 - Qt 命名
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(*self.TINT))
        p.end()


def _touch_stylesheet_extra(scrollbar_width: int) -> str:
    """触屏模式追加的 QSS 后缀（**唯一生成点**，鼠标模式不调用）。

    只改 px/尺寸、不改颜色，所以它可以安全地追加在主题基串之后而不破坏
    A′（五套主题 QSS 逐字相同）的前缀判定。测试从这里取长度，不在测试里
    另抄一份字符串——抄一份就等于把实现细节复制出去。
    """
    return (
        f"QScrollBar:vertical {{ width: {scrollbar_width}px; }}"
        f"QScrollBar:horizontal {{ height: {scrollbar_width}px; }}"
        "QScrollBar::handle:vertical { min-height: 44px; }"
        "QScrollBar::handle:horizontal { min-width: 44px; }"
        "QSlider::handle:horizontal {"
        " width: 24px; height: 24px; margin: -8px 0; }"
        "QSlider::handle:vertical {"
        " height: 24px; width: 24px; margin: 0 -8px; }"
        "QPushButton#iconButton:pressed {"
        " background-color: rgba(255,255,255,0.25); }"
        "QPushButton#iconButton:checked {"
        " background-color: rgba(145,156,172,0.5); }"
        "QPushButton:pressed {"
        " background-color: rgba(0,0,0,0.18); }"
    )


class _ConnectRelay(QObject):
    """后台 ``connect()`` 结果回投 GUI 线程的继电器。

    跨线程 ``emit`` 自动排队到主线程事件循环，槽函数里改 UI 才安全。
    只投递尝试号；结果本体在每次尝试的上下文里（``_connect_contexts``）。
    """

    finished = Signal(int)


class _DesktopRuntimeSource:
    """把主窗当前直连后端适配成 RuntimeSources 的只读 SDR 来源。"""

    def __init__(self, window):
        self._window = window

    @property
    def _backend(self):
        return getattr(self._window, "_active_sdr_backend", None)

    @property
    def _device_name(self):
        backend = self._backend
        if backend is None:
            return None
        return self._window._resolve_device_display_name(backend)[0]

    def is_connected(self) -> bool:
        backend = self._backend
        if backend is None:
            return False
        status = getattr(backend, "status", None)
        if status is not None and hasattr(status, "connected"):
            return bool(status.connected)
        connected = getattr(backend, "is_connected", False)
        return bool(connected() if callable(connected) else connected)

    @property
    def stalled(self) -> bool:
        """把主窗健康阶梯与后端 link_state 统一投影给跨端状态。"""
        if bool(getattr(self._window, "_link_degraded", False)):
            return True
        backend = self._backend
        if backend is None:
            return False
        if bool(getattr(backend, "stalled", False)):
            return True
        status = getattr(backend, "status", None)
        if str(getattr(status, "link_state", "") or "") == "stale":
            return True
        try:
            age = float(getattr(status, "last_data_age_s", None))
        except (TypeError, ValueError):
            age = None
        return age is not None and age > DATA_STALE_S

    @property
    def last_read_reason(self):
        if bool(getattr(self._window, "_link_degraded", False)):
            status = getattr(self._backend, "status", None)
            return str(getattr(status, "error", "") or "数据流中断")
        return getattr(self._backend, "last_read_reason", None)

    def sdr_reconnect_status(self) -> dict:
        window = self._window
        disabled = bool(getattr(window, "_sdr_auto_reconnect_disabled", False))
        wanted = bool(getattr(window, "_sdr_auto_reconnect_wanted", False))
        enabled = bool(getattr(window, "_sdr_auto_reconnect_enabled", False))
        next_retry = 0.0
        due = float(getattr(window, "_sdr_reconnect_due_monotonic", 0.0) or 0.0)
        if due > 0.0:
            next_retry = max(0.0, due - time.monotonic())
        backend = self._backend
        status = getattr(backend, "status", None)
        last_error = str(getattr(status, "error", "") or "")
        if not last_error:
            last_error = str(getattr(window, "_last_connect_code", "") or "")
        return {
            "enabled": enabled and wanted and not disabled,
            "attempts": int(getattr(window, "_sdr_reconnect_attempts", 0)),
            "max_attempts": int(getattr(window, "_sdr_reconnect_max_attempts", 6)),
            "next_retry_in_s": next_retry,
            "last_error": last_error,
            "stopped_reason": ("用户主动断开" if disabled else str(
                getattr(window, "_sdr_reconnect_stopped_reason", "") or "")),
            "state": str(getattr(window, "_sdr_reconnect_state", "stopped")),
            "source": str(getattr(window, "_sdr_auto_reconnect_source", "default")),
        }


#: 冷启动形态的合法取值；与设置项 app_mode_default 的枚举一致。
_APP_MODE_DEFAULT_CHOICES = ("ide", "planetarium")


def _normalize_app_mode_default(value) -> str:
    """把 app_mode_default 归一为 ide/planetarium；空/坏值/坏类型一律 ide。

    不抛异常：配置是用户可手改的明文 JSON，坏值不能让主窗口起不来。
    大小写与首尾空白按 app_mode 既有口径归一（"Planetarium" 视为合法）。
    """
    try:
        text = str(value or "").strip().lower()
    except Exception:
        return "ide"
    return text if text in _APP_MODE_DEFAULT_CHOICES else "ide"


class MainWindow(QMainWindow):
    """MBDSDR 主窗口。"""

    #: 单帧节拍（ms）：卫星跟踪每帧都跑，这就是原来的 500 ms 轮询口径。
    _FRAME_INTERVAL_MS = 500
    #: 天空图刷新每 N 帧一次：500 × 10 = 原来的 5 s 语义（不是把两者并成一个频率）。
    _SKY_FRAME_EVERY = 10

    # AI 工具环内执行完硬件调用后的 UI 同步（MCP handler 跑在 AI 后台线程，
    # 经 Qt 信号排队回 UI 线程改控件，跨线程安全）
    _ai_tool_done = Signal(str, dict)
    # AI 后台线程 → UI 线程的人工确认请求（payload dict，含 event/approved）。
    # 用 queued 信号而不是直接调 QMessageBox：MCP handler 在 AI 线程里跑。
    _human_approval_requested = Signal(object)
    # 发射线程 → UI 线程的收尾（TxSession.status() 字典），跨线程改按钮必须走信号
    _tx_finished = Signal(object)
    # 回放后台读盘线程 → UI 线程（显式 QueuedConnection；worker 绝不碰控件）
    replay_load_progress = Signal(int)       # 0-100，worker emit
    replay_load_finished = Signal(object)    # 结果 dict（含 error/cancelled）
    # TLE 在线刷新线程 → UI 线程（网络调用最坏数十秒，绝不压 GUI）
    _tle_update_result = Signal(object)      # (更新数, 失败对象|None)
    # 启动自动枚举：后台线程 → UI 线程（枚举实测 1.5 s，不能压首帧后的可交互时间）
    _auto_enum_ready = Signal(object)        # {"devices": [...]} 或 {"error": "..."}
    # GNSS 零配置自动连接：后台探测线程 → UI 线程（auto_detect 最坏 15 s）
    _gnss_auto_done = Signal(bool, str, int)      # (是否连上, 失败细节, 会话代次)
    # 显式“连接 GNSS”：同样后台 stop/start，结果排队回 GUI，绝不阻塞对话框。
    _gnss_explicit_done = Signal(bool, str, int)
    # 授时信息：后台线程 → UI 线程（NTP 查询最坏数个秒级超时，绝不压 GUI）。
    # payload = 天空图 time_dict，或 {"error": "<类型>: <原因>"}。
    _time_info_ready = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("MBDSDR")
        # 应用图标（直接实例化主窗口时也能显示标题栏图标；打包后由 main.py 统一设置）
        _icon_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png"
        )
        if os.path.exists(_icon_path):
            from PySide6.QtGui import QIcon
            self.setWindowIcon(QIcon(_icon_path))
        # 三栏（左工作面 / 中时空底图 / 右控制台）的真实下限约 1000×680：
        # 比这更小的窗口只能让每一栏都露一半（2026-11-10「默认布局显示不全」
        # 就是 860 宽下三栏互相压缩）。屏幕放得下就按 1000×680 兜底，
        # 屏幕更小时退回屏幕可用区的 94%，绝不超出屏幕。
        try:
            _g = QGuiApplication.primaryScreen().availableGeometry()
            _min_w = min(1000, int(_g.width() * 0.94))
            _min_h = min(680, int(_g.height() * 0.94))
        except (AttributeError, RuntimeError):
            _min_w, _min_h = 860, 560
        self.setMinimumSize(max(860, _min_w), max(560, _min_h))
        self.resize(1400, 900)

        # 状态
        self._current_theme = DEFAULT_THEME
        # 运行参数持久化：启动即读回上次频率/增益/模式/带宽/采样率/呼号/AGC/主题。
        # _restoring_settings=True 期间 _apply_theme 不回写配置，避免启动默认主题覆盖
        # 已读回的主题；控件由专用 setters（内部 blockSignals）回填，不触发 save。
        self._restoring_settings = True
        self.settings = DesktopSettings.load()
        # ---- 触屏/Surface/平板适配：从设置读 touch_mode(auto/on/off) 并应用 ----
        # 在构建 UI 之前完成：控件构造期 apply_touch_target 即可按当前模式决定
        # 最小高度；之后模式切换由 _on_touch_mode_changed 重新适配。
        touch_manager().set_from_settings(
            str(self.settings.get("touch_mode", "auto")))
        touch_manager().touch_mode_changed.connect(self._on_touch_mode_changed)
        #: 记下"本窗口确实连着触控模式信号"：shutdown() 会关掉它，而 shutdown
        #: 可能被 close()/aboutToQuit/测试各调一次；对没连过的信号再 disconnect
        #: 会触发 libpyside 的 "Failed to disconnect" RuntimeWarning（关窗日志里
        #: 的常客，也说明收尾不幂等）。
        self._touch_mode_bound = True
        #: 主题 QSS 的**基串**（只来自 theme._qss()，不含触控后缀）。
        self._theme_qss = ""
        #: 上一次已挂上去的触控模式（None=从未挂过）。模式未变时
        #: _apply_touch_stylesheet 直接返回，不重复叠加后缀。
        self._touch_qss_applied = None
        #: 主题唯一出口是否已执行（构造末尾调一次；main.py 再调是幂等空操作）。
        self._theme_once_done = False
        self._worker_manager = MCPWorkerManager()
        self._worker: Optional[object] = None
        # AI 工具环内完成的硬件调用 → 回 UI 线程同步控件
        self._ai_tool_done.connect(self._sync_ui_for_tool)
        # 人工确认门：AI 后台线程发请求，UI 线程弹窗/显式确认后回填结果。
        # 模型自带的 arm_manual 一律作废——确认只能来自真人（S13）。
        self._human_approval_requested.connect(self._on_human_approval_requested)
        # 发射线程收尾（恢复接收/复位按钮）必须排队回 UI 线程
        self._tx_finished.connect(self._on_tx_finished)
        self._approval_handler = None      # 测试注入：可替换弹窗，签名 (tool, args) -> bool
        # S11：转发到硬件的工具参数先记账，等 tool_result 确认成功后才同步 UI
        self._pending_ui_sync: dict = {}
        self._approval_timeout_s = 180.0   # 无人应答超时＝拒绝
        self._approval_audit_path = os.path.join(
            os.path.expanduser("~"), ".mbdsdr", "approval_audit.jsonl")
        self._record_timer: Optional[QTimer] = None
        self._record_seconds = 0
        # 单帧定时器：天空刷新与卫星跟踪共用同一拍（见 _on_frame_tick）。
        # 跟踪状态是布尔量，不再用「某个定时器在跑」冒充「正在跟踪」。
        self._frame_timer: Optional[QTimer] = None
        self._frame_seq = 0
        self._sat_tracking = False
        # 卫星接收任务：只由状态机串跟踪/云台/录音/解码，按钮仍走 Agent 协商。
        self._sat_reception = None
        self._sat_reception_last_result: Optional[dict] = None
        # 后端掉线处置（读线程空读 + status 核实/持续空读升级）
        self._backend_lost_handled = False
        self._read_fail_signals = 0
        # S8 轮询只在"本段连接确实来过数据"之后才判掉线：首帧前的空窗交给
        # read_failed 信号与宽限期处理，避免把"还没开始出数"误报成掉线。
        self._health_has_data = False
        # 链路降级态（stale：连接仍在但无数据）在界面上的呈现状态。
        # 不能把它当掉线拆连接，也不能继续显示「已连接」。
        self._link_degraded = False
        self._link_degraded_announced = False
        self._link_degraded_code = ""
        self._link_normal_text = ""
        # 损坏配置的处置状态：已备份才允许写回；备份失败则拒绝覆盖原文件
        self._gui_config_corrupt = False
        self._gui_config_corrupt_backup = None

        # 观测站坐标：默认 None 表示“未配置观测站位置”（不再硬编码示例坐标）。
        self._observer_lat: Optional[float] = None
        self._observer_lon: Optional[float] = None
        self._observer_alt_m: Optional[float] = None
        # 站址来源（决定它会不会被 GNSS 丢 fix 抹掉）：
        #   "config" = 用户手填/配置文件写死的静态事实 —— 永不因 GNSS 失效清空；
        #   "gnss"   = 由 GNSS 实时 fix 自动写入 —— 丢 fix 时收回，回到未知态。
        self._observer_source: Optional[str] = None
        self.sat_tracker: Optional[SatelliteTracker] = None
        # ---- 卫星闭环自动跟踪（过境预测 -> 闭环调谐）----
        # loop_tracker 持有选中卫星与实时 az/el/多普勒；由单帧定时器每 500ms 驱动。
        # 与上面的展示型 sat_tracker（rf_sky_view 桥）互不相干。
        self._loop_sat_tracker = None      # mbdsdr_ai.sat_tracker.SatelliteTracker
        # TLE 在线刷新后台线程（单星 5s 超时、内置最多 10 颗，最坏 50s，不能压 GUI）
        self._tle_update_thread: Optional[threading.Thread] = None
        # 本次刷新是不是「开窗自动」触发：自动结果不得顶掉设备/连接关键消息
        # （见 _hold_status / _status_hold_active）。
        self._tle_update_auto: bool = False
        self._tle_update_result.connect(
            self._on_tle_update_result, Qt.QueuedConnection)
        # 事件过滤器只允许在「构造它的那个线程」上生效（见 eventFilter）。
        # 记 ident 而不是 threading.main_thread()：主窗口被放到非主线程构造
        # （测试/宿主嵌入）时同样自洽，谁建的谁负责。
        self._event_filter_thread_id = threading.get_ident()
        # 启动自动选源的后台枚举线程（只做 enumerate，不碰控件）
        self._auto_enum_thread: Optional[threading.Thread] = None
        self._auto_enum_attempt: int = 0
        self._auto_enum_pending: bool = False
        self._auto_enum_ready.connect(
            self._on_auto_enum_ready, Qt.QueuedConnection)
        self._gnss_auto_done.connect(
            self._on_gnss_auto_done, Qt.QueuedConnection)
        self._gnss_explicit_done.connect(
            self._on_gnss_explicit_done, Qt.QueuedConnection)
        # 授时后台线程 → UI 线程（NTP 慢/离线时界面不得僵住）
        self._time_info_thread: Optional[threading.Thread] = None
        self._time_info_last_error: str = ""
        self._time_info_ready.connect(
            self._on_time_info_ready, Qt.QueuedConnection)
        self._sat_track_prev_freq_hz: Optional[float] = None
        self._sat_track_prev_mode: Optional[str] = None
        self._sat_track_mode: str = "FM"
        self._sat_signal_present: bool = False    # 星点亮 SNR 回差状态
        # ---- 云台跟随（阶段4）：与跟踪环同拍驱动天线指向 ----
        # 复用 sdr_tools 全局 GimbalController 单例（ai-sdr-mini WebSocket
        # 连接成功时 sdr_backend 自动注入板载通道；rotctld/manual 由 AI
        # 工具配置）。_gimbal_follow=True 时 _poll_satellite_track 每拍
        # 下发卫星 az/el；停跟踪单点停止。
        self._gimbal_follow = False
        # 真实串口 GNSS 监测：插上 GNSS 模块后由用户在「工具 → 连接 GNSS」里选口/波特率
        # 启动，驱动状态面板 GPS 组与天空图观测站坐标。找不到设备/缺依赖时降级为 none，
        # 绝不崩、绝不造假坐标。
        #
        # 零配置原则（2026-11-07 用户定死）：**插上就自动连**。GNSS 模块是
        # CH340 之类的 USB 串口，端口号/波特率是"技能门槛"而不是用户该关心
        # 的事——旧设计让用户在菜单里手填 COM10 + 9600，属于把实现细节当
        # 配置项。现在启动后后台 auto_detect（端口×波特率扫描 + NMEA 校验），
        # 认出就静默连上；插晚了也会在后台周期重试，全程不弹框。
        self._gnss = RealGNSSMonitor() if RealGNSSMonitor is not None else None
        self._gnss_timer: Optional[QTimer] = None
        # GNSS 串口配置（持久化到 settings）：留空 = 全自动探测；高级用户可覆盖
        self._gnss_port: str = ""
        self._gnss_baudrate: int = 9600
        # 自动连接状态机：后台线程 + 失败静默重试（用户手动断开/手动指定后停止）
        self._gnss_auto_thread: Optional[threading.Thread] = None
        self._gnss_cleanup_thread: Optional[threading.Thread] = None
        self._runtime_shutdown_error: Optional[str] = None
        self._gnss_auto_tries: int = 0
        self._gnss_auto_disabled: bool = False
        self._gnss_retry_timer: Optional[QTimer] = None
        self._gnss_auto_generation: int = 0
        self._gnss_start_lock = threading.Lock()
        # 地面站坐标是否由真实 GNSS 自动设定（True 时才允许 GNSS 写入；
        # 用户在 gui_config.json 手动配置的坐标优先，不被 GNSS 覆盖）。
        self._observer_from_gnss: bool = False
        # 真实 SDR 后端（SoapySDR/RTL-SDR/HackRF 等）。由设备选择对话框真实 connect 后填充；
        # 与 self._worker（ai-sdr Mini WebSocket）互斥。硬件失败绝不静默切 mock。
        self._active_sdr_backend: Optional[object] = None
        # 曾连到设备且用户未主动断开时，掉线/插回都走自动恢复。
        # wanted 只由真实设备/成功连接点亮，避免无硬件时空转重试。
        self._sdr_auto_reconnect_wanted: bool = False
        self._sdr_auto_reconnect_disabled: bool = False
        self._sdr_auto_reconnect_enabled: bool = False
        self._sdr_auto_reconnect_source: str = "default"
        self._sdr_reconnect_max_attempts: int = 6
        self._sdr_reconnect_stopped_reason: str = ""
        self._sdr_reconnect_state: str = "stopped"
        self._sdr_reconnect_attempts: int = 0
        self._sdr_reconnect_due_monotonic: float = 0.0
        self._sdr_reconnect_timer = QTimer(self)
        self._sdr_reconnect_timer.setSingleShot(True)
        self._sdr_reconnect_timer.timeout.connect(self._on_sdr_reconnect_timeout)
        #: 桌面连接/占用与网关租约签发共用仲裁锁；预留令牌只由当前尝试释放。
        self._sdr_arbitration_lock = threading.RLock()
        self._sdr_connect_reservation = None
        #: disconnect 失败的后端仍可能持硬件；保留重试所有者并持续占用仲裁。
        self._sdr_disconnect_unknown: Dict[int, object] = {}
        self._connect_in_flight: bool = False
        self._reload_sdr_reconnect_policy()
        # 成功连接后保存远端端点与本次构造参数；拆链路不等于忘记恢复目标。
        self._sdr_recovery_target: Optional[dict] = None
        self._sdr_recovery_session: int = 0
        # 硬件 connect 正在后台线程跑：并发点击/切换时直接拒绝，避免两个线程抢
        # 同一根棒子（第二个 open 会拿到 ACCESS(-3)）。
        # 上一次 connect 的后台线程。超时返回后它可能仍卡在 connect() 里，
        # 保留引用才能把「仍在收尾」读出来，而不是把闸门复位成空闲。
        self._connect_worker: Optional[threading.Thread] = None
        # 每次连接尝试的序号：迟到结果据此判断是否已被用户的新意图作废。
        self._connect_attempt: int = 0
        # 已被等待循环消费的尝试号：回投迟到重复到达时不再改一次 UI。
        self._connect_settled_attempt: int = 0
        # 一次尝试的上下文（backend / box / 参数 / 是否仍在等待）。
        self._connect_contexts: Dict[int, dict] = {}
        # 后台 connect 结果回投（跨线程 signal 自动排队到 GUI 线程）。
        self._connect_relay = _ConnectRelay()
        self._connect_relay.finished.connect(self._on_connect_finished)
        # NTRIP 配置对话框（非模态）。首次从菜单打开时才创建；保持引用防 GC。
        self._ntrip_dialog: Optional[object] = None

        # ---- 真实数据链路状态（A 频谱 / B baseband 录制 / C 声卡输出）----
        # 统一的 IQ 轮询定时器（50ms / 20fps）：一次 read_samples 同时喂给
        # 频谱、录制缓冲、FM 解调声卡输出，避免多个定时器抢读同一个流。
        self._iq_poll_timer: Optional[QTimer] = None
        # baseband 录制状态
        self._recording: bool = False
        # 每开/收尾一个录音段都递增；RecordTap 复制前绑定该代次，异步关停期间
        # 的旧块不能在新段（尤其新采样率段）打开后继续写入。
        self._record_generation: int = 0
        self._record_file_path: Optional[str] = None
        self._record_iq_buffer: list = []
        self._record_sr: float = float(DEFAULT_SAMPLE_RATE_HZ)
        self._record_center_hz: float = 0.0
        # 本段内每一次「真正生效」的中心频率变更（P0-09）。按段重置：
        # sidecar 的 start_sample 只在本段文件内有意义。
        self._record_freq_changes: list = []
        self._record_guard: bool = False  # 同步两个录音按钮时防重入
        # sidecar 元数据（开始录制时从真实后端捕获，停止落盘时写入 .json）
        self._record_start_time: str = ""
        self._record_gain_db: float = 0.0
        self._record_device: str = ""
        self._record_driver: str = ""
        # 分段落盘（S4）：录音中改采样率 → 关旧段、开新段，绝不混速率写同一文件。
        self._record_session_path: Optional[str] = None
        self._record_segments: list = []
        self._record_segment_index: int = 1
        self._record_segment_start_time: str = ""
        # 声卡实时输出（sounddevice 可选；无设备时 available=False 安全降级）
        self._audio_player = None
        # 「插上设备」≠「开始播放」。对照 SDR++ main_window.h:51
        # ``bool playing = false``：source 连上后必须用户显式点 PLAY 才
        # 启动解调与声卡。默认 False，用户点工具栏「▶ 收听」才置 True。
        self._listening = False
        if AudioPlayer is not None:
            try:
                self._audio_player = AudioPlayer(sample_rate=48000, channels=1, gain=0.5)
            except Exception:
                self._audio_player = None
        # 静噪门限：滑杆刻度 -100..-20，值是「相对该模式噪声基线的余量」，
        # 不是绝对 dBFS（初值只认 mbdsdr_ai.squelch 的权威常量）。
        self._squelch_db: float = (
            float(DEFAULT_SQUELCH_DBFS) if DEFAULT_SQUELCH_DBFS is not None else 0.0)
        # 回放静噪基线（懒建；每次 _replay_recording 起点重置）
        self._replay_squelch = None
        # VFO（SDR++ 风格接收链：变频→重采样→低通）。懒加载：连接后根据后端采样率创建。
        # VFO 失败/scipy 不可用时回退到直接鉴频，绝不崩。
        self._vfo = None  # type: Optional[object]
        self._vfo_in_sr: float = 0.0
        self._vfo_out_sr: float = 48000.0
        # 默认 VFO 带宽 12.5 kHz（NBFM 语音档，与 control_panel.MODE_VFO_BANDWIDTH["FM"] 对齐）
        self._vfo_bw: float = 12_500.0
        # 最后确认生效的 Offset Tuning（无回读接口，只能记「被设备接受过
        # 的请求值」）。写失败时回填这里，绝不回填刚被拒的请求值。
        # PPM 的同类状态不再另存：唯一来源是 connect_request_store
        # （会话中 request_for 的冻结生效值，会话外 intent_for）。
        self._last_offset_applied: Optional[bool] = None
        # 调试/测试断言用：记录 _demod_and_play 本次实际使用的解调模式
        self._last_demod_mode: str = "FM"

        # ---- 多线程接收流水线（重构：IQ reader/splitter/FFT/demod 全部后台线程）----
        # VfoManager 统一管理多 VFO 的配置态与 DSP 绑定（push_offset/push_bandwidth
        # 真正调到 dsp.VFO.set_offset → DDC 搬频，不再硬编码 offset=0）。
        self._vfo_mgr = VfoManager() if VfoManager is not None else None
        # UI 线程写 / 解调 worker 线程读的共享解调参数（模式 + 静噪门限）
        self._demod_cfg = (SharedDemodConfig() if SharedDemodConfig is not None
                           else None)
        # 当前运行的流水线对象（连接后建，断开时拆）
        self._pipeline = None  # type: Optional[object]
        # 已退役、但回收线程可能还没 join 完的流水线。保留强引用是为了防止
        # 宿主 QObject 在子 QThread 仍 run() 时被析构（见 _retire_pipeline）。
        self._retired_pipelines: list = []
        # S8：数据流健康轮询（只在流水线运行期间启动，拆流水线即停）
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(HEALTH_POLL_MS)
        self._health_timer.timeout.connect(self._on_health_tick)
        self._health_grace_until = 0.0
        # VfoManager 里主/第二 VFO 的 id（None = 未建）
        self._main_vfo_id: Optional[str] = None
        self._vfo2_id: Optional[str] = None
        # vfo_id → DemodWorker 映射（主听切换时切换哪一路写声卡）
        self._vfo_workers: dict = {}
        # 主 VFO 收听频率 vs 硬件中心频率：offset = vfo_center - backend_center
        self._vfo_center_hz: float = 0.0
        self._backend_center_hz: float = 0.0

        # ---- 扫频找台（任务 3）：后台 QThread 跑 sweep_scan，真实后端取 IQ ----
        self._sweep_worker: Optional[_SweepWorker] = None
        self._sweep_progress: Optional[QProgressDialog] = None
        self._sweep_prev_center_hz: float = 0.0

        # ---- baseband 离线回放（任务 4）：QTimer 按采样率把文件 IQ 推给频谱 ----
        self._replay_timer: Optional[QTimer] = None
        self._replay_iq: Optional[np.ndarray] = None
        self._replay_pos: int = 0
        self._replay_sr: float = 0.0
        self._replay_center_hz: float = 0.0
        self._replay_total: int = 0
        self._replay_block: int = 0
        self._replay_resume_poll: bool = False
        #: 回放被「停止解调」暂停：恢复收听时从原位置继续（不丢进度）。
        self._replay_paused_by_idle: bool = False
        # 读盘 worker：只负责 baseband_io.load_iq + emit；控件全留在 GUI 线程
        self._replay_load_thread: Optional[threading.Thread] = None
        self._replay_load_cancel = threading.Event()
        self._replay_load_path = ""
        self._replay_progress_dialog: Optional[QProgressDialog] = None
        # 观测档案回放计划（replay_plan 的返回值）；普通 IQ 文件回放时为 None
        self._replay_plan: Optional[Dict] = None
        self._replay_plan_index: int = -1
        # 显式 QueuedConnection：回调必须落在 GUI 线程（DirectConnection 会在
        # worker 线程里改 QProgressDialog，Qt 直接断言/崩溃）
        self.replay_load_progress.connect(
            self._on_replay_load_progress, Qt.QueuedConnection)
        self.replay_load_finished.connect(
            self._on_replay_loaded, Qt.QueuedConnection)

        # ---- 最小发射面（PTT）：真人确认 + 一次性 token + TxSession 状态机 ----
        # 只有「设备有 write_tx 通道 + 人工确认通过」才允许发波；无硬件时按钮置灰。
        self._tx_session = None          # 正在发射的 TxSession（None = 空闲）
        self._tx_thread: Optional[threading.Thread] = None
        self._tx_button_guard: bool = False  # 程序改按钮选中态时防重入

        # ---- 产品体验集成：状态栏信息密度 / 无设备引导 / 书签 ----
        # 书签内存表（freq_hz, name, mode, builtin, bandwidth_hz）；
        # 带宽是后加字段（0.0=未记录），持久化走 FrequencyManager（见下方）。
        self._bookmarks: list = []
        # IQ 前端校正链（DC 去除 / IQ 平衡 / 抗混叠抽取）。
        # 懒加载：后端不可用时置 None，所有调用点 try/except 守卫，绝不崩。
        try:
            from mbdsdr_ai.iq_frontend import IQFrontend
            self._iq_frontend = IQFrontend(dc_removal=True, iq_balance=True,
                                           decimation=1)
        except Exception:
            self._iq_frontend = None
        # 频率管理器：内置标准频率库 + 用户自定义书签持久化到 ~/.mbdsdr/bookmarks.json
        try:
            from mbdsdr_ai.frequency_manager import FrequencyManager
            self._freq_mgr = FrequencyManager()
        except Exception:
            self._freq_mgr = None
        # status_panel.update_from_backend 节流计数（每 ~10 帧 ≈ 500ms 刷一次）
        self._backend_status_tick: int = 0
        # 最近一次 IQ 功率估计（dBFS），供状态栏/S-meter 复用；None=还没测到
        self._last_dbfs: Optional[float] = None
        # 无设备时频谱上方引导提示标签（_build_central_widget 中创建）
        self._no_device_hint: Optional[QLabel] = None

        # 构建 UI
        self._build_menu_bar()
        # 应用级事件过滤：Ctrl+C 焦点感知（文本框内放行复制，见 eventFilter）
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        # Qt6 没有 QEvent.ScreenAdded/ScreenRemoved（Qt 6.12 访问即
        # AttributeError，会让应用级事件过滤器对每个事件抛异常）。屏幕列表
        # 增删走 QGuiApplication 信号；仍延迟到列表更新完再重新收敛窗口。
        gui_app = QGuiApplication.instance()
        if gui_app is not None:
            gui_app.screenAdded.connect(self._schedule_window_screen_reconcile)
            gui_app.screenRemoved.connect(self._schedule_window_screen_reconcile)
        self._build_tool_bar()
        self._build_central_widget()
        self._build_status_bar()

        # 恢复上次退出时的窗口几何与右侧坞布局（QDockWidget 由 QMainWindow 管理）
        self._restore_window_state()

        # 启动即无硬件：所有 SDR 操作控件（调谐/音量/模式/录音/面板实时按钮）置灰
        self._panels_set_sdr_connected(False)

        # 主题不在这里应用：统一留到构造末尾 apply_theme_once()。建树期间
        # 每新建一个控件就按样式表抛光一次，是 ctor 里最大的一笔开销
        # （性能线 2026-11-12 实测：全部推后 ctor 1605→514 ms）。

        # 用读回的运行参数回填控件（专用 setter 内部 blockSignals，不触发 save/后端）。
        # 放在 _panels_set_sdr_connected(False) 之后，避免恢复出的频率显示被清成 "--"。
        self._apply_restored_settings()

        # 构造完成后按当前宽度摆一次"活的"布局：首帧就是自适应结果，
        # 不用等用户拖窗口才对齐。
        self._apply_responsive_chrome()

        # 延迟启动项一律挂成 self 的子定时器（不用 QTimer.singleShot 静态版）：
        # 静态 singleShot 造出的定时器无 QObject parent，关窗时扫不到、停不掉，
        # 会在窗口关闭之后才打进来（_auto_enumerate_and_connect 甚至会去连真实
        # 硬件、往已关窗口的状态栏写提示）。挂成子对象后由
        # _release_runtime_resources 统一停掉。
        self._startup_timers: list = []
        for _ms, _fn in ((100, self._load_gui_config_and_fit),
                         (200, self._startup_connect_sdr),
                         (400, self._auto_connect_gnss_async),
                         (1200, self._update_sky_satellites)):
            _t = QTimer(self)
            _t.setSingleShot(True)
            _t.setInterval(_ms)
            _t.timeout.connect(_fn)
            _t.start()
            self._startup_timers.append(_t)

        #: 远程只读天空缓存：只在 GUI 线程写，HTTP 线程持锁读副本。
        self._remote_sky_lock = threading.Lock()
        self._remote_sky_cache = {"ok": False, "error": "not_ready"}
        self._remote_sky_captured_mono = None

        # 单帧定时器：天空刷新与卫星跟踪读同一拍，不再各起一个定时器。
        # 两个视图的原有频率由 _on_frame_tick 里的不同节流表达：
        # 跟踪 = 每帧（500 ms），天空 = 每 10 帧（5 s）。
        self._frame_timer = QTimer(self)
        self._frame_timer.setInterval(self._FRAME_INTERVAL_MS)
        self._frame_timer.timeout.connect(self._on_frame_tick)
        self._frame_timer.start()

        # (A) 真实 IQ 轮询定时器：连接 SDR 后才 start；无 SDR 时保持"未连接"。
        # 一次 tick 读一块 IQ，分发给频谱 / baseband 录制 / FM 解调声卡。
        self._iq_poll_timer = QTimer(self)
        self._iq_poll_timer.setInterval(50)  # 20 fps
        self._iq_poll_timer.timeout.connect(self._poll_sdr_iq)

        # (D) 真实串口 GNSS 轮询定时器：每 1s 读一次 NMEA fix。
        # 启动后 400ms 自动连接 GNSS（auto=true，空端口走 auto_detect，无模块时静默退避重试）；
        # 定时器照常跑：未连接时 _poll_gnss 显示“GNSS: 未连接”，自动恢复进行中显示“GNSS: 重连中…”。
        self._gnss_timer = QTimer(self)
        # 轮询间隔跟性能档走：省电档 2 s，避免 1 s 一次在主线程反复刷
        # 状态栏/天空图，把 IQ 流水线挤得"原地不动"。
        self._gnss_timer.setInterval(int(self._perf_gnss_poll_ms()))
        self._gnss_timer.timeout.connect(self._poll_gnss)
        self._gnss_timer.start()

        # (E) UTC 时钟：底部状态栏每秒刷新（独立于 GNSS/IQ 定时器，无硬件也走）
        self._utc_timer = QTimer(self)
        self._utc_timer.setInterval(1000)
        self._utc_timer.timeout.connect(self._update_utc_clock)
        self._utc_timer.start()
        self._update_utc_clock()

        # ---- 触屏适配：UI 全部构建完成后，统一开启触控事件 / 放大触控目标 /
        # 加宽 splitter 手柄与滚动条。鼠标模式下这些操作零副作用（helper 内部判断）。
        self._apply_touch_adaptation()

        # ---- 主题唯一出口：控件树全部建完后只应用一次。
        # 此前启动路径上有三处 app 级应用：main.py 建窗前 theme.apply()、
        # 这里 ctor 里的 _apply_theme(DEFAULT_THEME)、恢复设置里的再一次
        # _apply_theme —— 建窗之前挂样式表会让每个新控件在构造期各自抛光
        # （性能线实测 ctor 1.6 s 的大头）。构造期窗口不可见，QSS 落到整棵
        # 树后随 show() 首帧批量抛光。
        # _restoring_settings 临时置回 True：启动应用主题属于恢复语义，
        # 不回写 settings（与 _apply_restored_settings 的口径一致）。
        self._restoring_settings = True
        try:
            self.apply_theme_once()
        finally:
            self._restoring_settings = False

    # ========================================================================
    # 触屏 / Surface / 平板适配
    # ========================================================================
    def _apply_touch_adaptation(self) -> None:
        """按当前 touch_mode 重新适配整窗触控尺寸与手势热区。

        鼠标模式下：apply_touch_target 直接 return、splitter 恢复 tokens 默认 4px、
        不加触控 QSS——桌面手感与之前完全一致。触屏模式下：
          * 主窗口 / 中央 Tab / DockWidget 开启 WA_AcceptTouchEvents；
          * 递归把所有 QPushButton/QComboBox/QLineEdit/QSpinBox 最小高度提到 ≥44px；
          * 三栏 splitter 与频谱内 splitter 手柄加宽到 10px；
          * 追加触控 QSS（滚动条 14px / slider handle ≥20px / :pressed 反馈）。
        """
        tm = touch_manager()
        # 1) 全局触屏事件接受
        enable_touch_events(self)
        for tab in (getattr(self, "left_tab", None),
                    getattr(self, "right_tab", None)):
            if tab is not None:
                enable_touch_events(tab)
        try:
            for dock in self.findChildren(QDockWidget):
                enable_touch_events(dock)
        except Exception:
            pass

        # 2) 递归放大所有可交互控件的触控目标（内部按 is_touch_mode 旁路）
        apply_touch_targets(self)

        # 3) Splitter 手柄加宽（触屏 10px / 鼠标 4px = tokens 默认）
        handle_w = tm.splitter_handle()
        for splitter in self.findChildren(QSplitter):
            try:
                splitter.setHandleWidth(handle_w)
            except Exception:
                pass

        # 4) 长列表触屏滚动：QComboBox 下拉视图按像素滚动 + 触屏行高
        try:
            from PySide6.QtWidgets import QListView, QAbstractItemView
            row_h = tm.list_row_height()
            for combo in self.findChildren(QComboBox):
                view = combo.view()
                if view is not None:
                    view.setVerticalScrollMode(
                        QAbstractItemView.ScrollMode.ScrollPerPixel)
                    if row_h > 0:
                        view.setStyleSheet(
                            f"QListView::item {{ height: {row_h}px; }}")
        except Exception:
            pass

        # 5) 触控 QSS（滚动条加宽 / slider handle 加大 / pressed 反馈）
        self._apply_touch_stylesheet()

    def _apply_touch_stylesheet(self) -> None:
        """追加/移除触屏模式专属 QSS。鼠标模式下追加空串（恢复主题默认）。

        幂等靠两道闸：
        1. ``_touch_qss_applied`` 记住上次挂上去的模式，模式没变直接返回；
        2. 目标串恒为「主题基串 + 现场生成的后缀」。基串只来自
           ``theme._qss()``，**绝不复用 ``app.styleSheet()``**——触屏模式下后者
           已经含后缀，记成基串就会让每次切主题再叠一份（实测 +528 字节/次，
           20832 → 22944；切一百次就是 50 KB 的样式表，每次重抛光都要重新解析）。
        """
        tm = touch_manager()
        touch_on = bool(tm.is_touch_mode())
        if not getattr(self, "_theme_qss", ""):
            # 主题唯一出口还没落地（构造期 _apply_touch_adaptation 先跑，
            # _theme_qss 仍是空串）：此时 setStyleSheet 只会挂上触控后缀、
            # 把主题整个冲掉。等 apply_theme_once 里连同基串一次挂上。
            return
        if getattr(self, "_touch_qss_applied", None) == touch_on:
            return
        extra = ""
        if touch_on:
            extra = _touch_stylesheet_extra(tm.scrollbar_width())
        # 追加到当前 app 级 QSS 之上；_apply_theme 设置的基础 QSS 保持不变。
        try:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app is not None:
                target = getattr(self, "_theme_qss", "") + extra
                # 幂等：app 级 setStyleSheet 重抛光全部控件（成本 O(全部控件)，
                # 见 Theme.apply 的说明）。触屏模式切换时每个存亡窗口的槽都会
                # 调到这里，不跳过就是 O(N²)——tests/ 根 90% 处挂死的真因。
                # 内容相同则跳过：重复应用不改变任何视觉表现。
                if app.styleSheet() != target:
                    app.setStyleSheet(target)
                self._touch_qss_applied = touch_on
        except Exception:
            pass

    def _on_touch_mode_changed(self, on: bool) -> None:
        """touch_manager.touch_mode_changed 槽：模式切换后重新适配全窗触控尺寸。

        注意：这里不回写 settings——auto 模式下检测结果变化不应把用户的
        "auto" 偏好覆盖成 "on"/"off"；持久化由设置面板的显式选择负责。
        """
        self._apply_touch_adaptation()

    def _set_touch_mode(self, mode: str) -> None:
        """触屏模式显式切换入口（视图→触屏模式）：落 settings 并重新适配。

        这是"设置面板/菜单的显式选择"那个此前缺失的入口；自动检测结果
        变化不走这里，不会覆盖用户的 auto 偏好。
        """
        if mode not in ("auto", "on", "off"):
            return
        self.settings.set("touch_mode", mode)
        touch_manager().set_from_settings(mode)
        label = {"auto": "自动检测", "on": "强制触屏", "off": "强制鼠标"}[mode]
        self.statusBar().showMessage(f"触屏模式：{label}", MSG_QUICK)

    # ========================================================================
    # UI 构建
    # ========================================================================

    # ---------------------------------------------------------------- 快捷键
    def _bind_shortcut(self, action, shortcut_id: str):
        """把 QAction 与快捷键 id 绑定并登记，供「设置 → 快捷键」改键后热更新。

        登记表是**改键能立即生效**的前提：只按「当前键序列」反查会把跨
        scope 同键的动作（A = 全天模式 / 频谱 AM）一起改掉，那是错的。
        """
        action.setShortcut(QKeySequence(_key(shortcut_id)))
        action.setProperty("mbdsdr_shortcut_id", shortcut_id)
        self._shortcut_actions[shortcut_id] = action
        return action

    def _make_shortcut(self, shortcut_id: str):
        """建 QShortcut 并登记（同 _bind_shortcut，供非 QAction 的键用）。"""
        sc = QShortcut(QKeySequence(_key(shortcut_id)), self)
        self._shortcut_shortcuts[shortcut_id] = sc
        return sc

    def apply_shortcut_overrides(self) -> int:
        """把用户改过的键位重新下发到已建好的控件上，返回改动条数。

        改键界面保存后立即调用；不重启就能按新键。取不到键
        （用户主动解绑）时设空序列 = 该动作不再有快捷键，符合预期。
        """
        changed = 0
        for sid, action in getattr(self, "_shortcut_actions", {}).items():
            want = _key(sid) or ""
            if action.shortcut().toString() != want:
                action.setShortcut(QKeySequence(want))
                changed += 1
        for sid, sc in getattr(self, "_shortcut_shortcuts", {}).items():
            want = _key(sid) or ""
            if sc.key().toString() != want:
                sc.setKey(QKeySequence(want))
                changed += 1
        # 频谱局部键（A/N/F/W/C/S 等）由频谱控件自己持有，转交给它重建
        spec = getattr(self, "spectrum", None)
        apply_fn = getattr(spec, "apply_shortcut_overrides", None)
        if callable(apply_fn):
            try:
                changed += int(apply_fn() or 0)
            except Exception as e:  # noqa: BLE001 - 单个控件刷新失败不阻断其余键
                logger.warning("频谱局部键刷新失败: %s: %s",
                               type(e).__name__, e)
        return changed

    def _build_menu_bar(self):
        # 快捷键登记表（id → 控件）：改键后 apply_shortcut_overrides 靠它精确
        # 重设，不靠「当前键序列」反查（跨 scope 同键的动作不能被一起改）。
        self._shortcut_actions = {}
        self._shortcut_shortcuts = {}
        """构建菜单栏。"""
        menubar = self.menuBar()

        # 文件菜单
        file_menu = menubar.addMenu("文件(&F)")

        connect_action = QAction("连接设备...", self)
        self._bind_shortcut(connect_action, "file.connect")
        connect_action.triggered.connect(self._connect_dialog)
        file_menu.addAction(connect_action)

        disconnect_action = QAction("断开连接", self)
        self._bind_shortcut(disconnect_action, "file.disconnect")
        disconnect_action.triggered.connect(self._disconnect)
        file_menu.addAction(disconnect_action)

        file_menu.addSeparator()

        # 头显观测包走 CLI 的同一份导出实现（desktop/spatial_export.py 只做壳）。
        export_spatial_action = QAction("导出头显观测包...", self); export_spatial_action.setToolTip("把一份观测档案打包成给 PICO 头显离线查看的观测包（本地档案与回放用）；与下方 JSON/CSV 导出不同")
        export_spatial_action.triggered.connect(self._export_spatial_bundle_dialog)
        file_menu.addAction(export_spatial_action)

        export_observation_action = QAction("导出观测档案...", self)
        export_observation_action.setToolTip(
            "把已有观测档案导出为 JSON 或 CSV；保留来源、证据强度与产物清单")
        self._bind_shortcut(export_observation_action, "file.export_observation")
        export_observation_action.triggered.connect(
            self._export_observation_archive_dialog)
        file_menu.addAction(export_observation_action)

        # M2.1b：多设备网关（手机镜头/目镜/手持 + 头显配对）。只读端点，
        # 不提供写硬件；默认回环，局域网地址需用户显式选择。
        device_gateway_action = QAction("多设备网关（配对）...", self); device_gateway_action.setToolTip("启动局域网网关，让手机或头显凭 6 位配对码接入；涉及局域网凭据，需显式点击、不配快捷键")
        device_gateway_action.triggered.connect(self._open_device_gateway)
        file_menu.addAction(device_gateway_action)

        file_menu.addSeparator()

        exit_action = QAction("退出", self)
        self._bind_shortcut(exit_action, "file.quit")
        exit_action.triggered.connect(self._quit_application)
        file_menu.addAction(exit_action)

        # 视图菜单
        view_menu = menubar.addMenu("视图(&V)")

        theme_menu = view_menu.addMenu("主题")
        for theme_name, theme in THEMES.items():
            action = QAction(theme.display_name, self)
            action.setCheckable(True)
            if theme_name == self._current_theme:
                action.setChecked(True)
            action.triggered.connect(lambda checked, name=theme_name: self._apply_theme(name))
            theme_menu.addAction(action)

        # 触屏适配（auto/on/off）：默认 auto，跟随硬件自动判定；强制项只作
        # 排障逃生口。早先自动检测在 Qt6 上恒为 False（QTouchDevice 已被移除），
        # 才让用户觉得"必须手动选一个触屏模式"——根因已修，菜单语义随之澄清。
        touch_menu = view_menu.addMenu("触屏适配")
        touch_menu.setToolTip("默认自动：检测到触屏硬件或收到真实触控事件即启用")
        touch_group = QActionGroup(self)
        touch_group.setExclusive(True)
        current_tm = str(self.settings.get("touch_mode", "auto") or "auto")
        for mode_key, label in (("auto", "自动检测（推荐）"), ("on", "强制触屏"),
                                ("off", "强制鼠标")):
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(current_tm == mode_key)
            act.setToolTip({
                "auto": "跟随硬件：Qt 指针设备 + Windows 数字化仪标志，"
                        "并在收到真实触控事件时自动升级",
                "on": "排障用：无视检测结果强制启用触控热区",
                "off": "排障用：无视检测结果强制使用鼠标桌面手感",
            }[mode_key])
            act.triggered.connect(
                lambda _c, m=mode_key: self._set_touch_mode(m))
            touch_group.addAction(act)
            touch_menu.addAction(act)

        view_menu.addSeparator()

        waterfall_action = QAction("显示瀑布图", self)
        self._bind_shortcut(waterfall_action, "view.waterfall")
        waterfall_action.setCheckable(True)
        waterfall_action.setChecked(True)
        waterfall_action.triggered.connect(self._toggle_waterfall)
        view_menu.addAction(waterfall_action)

        fullscreen_action = QAction("全屏", self)
        self._bind_shortcut(fullscreen_action, "view.fullscreen")
        fullscreen_action.triggered.connect(self._toggle_fullscreen)
        view_menu.addAction(fullscreen_action)
        # 星象仪形态会隐藏菜单栏；只挂在菜单里的 QAction 在菜单栏隐藏后
        # 快捷键可能失效。再把同一个 action 挂到窗口上，F11 任何形态都直达。
        self.addAction(fullscreen_action)

        # B2：外接屏拔掉后窗口可能落在屏幕外，这里给一个应用内复位入口
        reset_pos_action = QAction("重置窗口位置", self)
        reset_pos_action.setToolTip("把主窗口移回主屏中央（窗口跑到屏幕外时用这个）")
        reset_pos_action.triggered.connect(self._on_reset_window_position)
        view_menu.addAction(reset_pos_action)

        # 全天模式（天空视图自带独立 ViewState + 立体投影 160°）。校验态与视图
        # 状态双向同步；A 键作用域限定在天空视图控件内（与视图内 A 键同源），
        # 避免在输入框里按 A 也切图。
        all_sky_action = QAction("全天模式（160°）", self)
        all_sky_action.setCheckable(True)
        self._bind_shortcut(all_sky_action, "view.all_sky")
        all_sky_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        all_sky_action.setToolTip(
            "天空视图立体投影全天模式（视场 160°）；视图内按 A 切换，Esc 先退全天")
        all_sky_action.triggered.connect(self._on_all_sky_action_triggered)
        view_menu.addAction(all_sky_action)
        self._all_sky_action = all_sky_action

        # 星象仪模式：顶层第二形态（全屏天空）。checkable 与当前形态同步。
        planetarium_action = QAction("星象仪模式", self)
        self._bind_shortcut(planetarium_action, "view.planetarium")
        planetarium_action.setCheckable(True)
        planetarium_action.setToolTip(
            "切换到星象仪形态：整个天空铺满屏幕，点星即看/即听")
        planetarium_action.triggered.connect(self._toggle_planetarium_mode)
        view_menu.addAction(planetarium_action)
        self._planetarium_action = planetarium_action
        # Esc 仅星象仪形态下生效：先关 AI 回复卡（弹层），再退出回 IDE；
        # IDE 形态不劫持 Esc（留给对话框/输入框的默认取消语义）。
        self._planetarium_esc = self._make_shortcut("view.planetarium_exit")
        self._planetarium_esc.activated.connect(self._on_escape)
        self._planetarium_esc.setEnabled(False)
        # Ctrl+F 找天体：同属星象仪形态，和 Esc 一起启停。IDE 形态不占用
        # Ctrl+F（那里是文本/列表的查找语义）。
        self._planetarium_search_key = self._make_shortcut("planetarium.search")
        self._planetarium_search_key.activated.connect(
            self._open_planetarium_search)
        self._planetarium_search_key.setEnabled(False)

        # 工具菜单
        tools_menu = menubar.addMenu("工具(&T)")

        sweep_action = QAction("FM 扫频找台", self)
        self._bind_shortcut(sweep_action, "tools.sweep")
        sweep_action.triggered.connect(self._start_sweep)
        sweep_action.setEnabled(False)  # 无设备时置灰，连接后启用
        self._sweep_action = sweep_action
        tools_menu.addAction(sweep_action)

        record_action = QAction("开始/停止录音", self)
        self._bind_shortcut(record_action, "tools.record")
        record_action.triggered.connect(self._toggle_record)
        tools_menu.addAction(record_action)

        tools_menu.addSeparator()

        ntrip_action = QAction("NTRIP 设置", self)
        self._bind_shortcut(ntrip_action, "tools.ntrip")
        ntrip_action.triggered.connect(self._open_ntrip_dialog)
        tools_menu.addAction(ntrip_action)

        tools_menu.addSeparator()

        # 真实串口 GNSS：手动选择串口号/波特率后打开 NMEA 流
        gnss_action = QAction("连接 GNSS...", self)
        self._bind_shortcut(gnss_action, "tools.gnss_connect")
        gnss_action.triggered.connect(self._open_gnss_dialog)
        tools_menu.addAction(gnss_action)

        gnss_disconnect_action = QAction("断开 GNSS", self)
        gnss_disconnect_action.triggered.connect(self._disconnect_gnss)
        tools_menu.addAction(gnss_disconnect_action)

        tools_menu.addSeparator()

        # 卫星闭环跟踪：开始/停止/更新 TLE（与"卫星跟踪"页签按钮等价）
        sat_start_action = QAction("开始跟踪选中卫星", self)
        sat_start_action.triggered.connect(self._menu_start_sat_track)
        tools_menu.addAction(sat_start_action)

        sat_stop_action = QAction("停止卫星跟踪", self)
        sat_stop_action.triggered.connect(self._stop_satellite_tracking)
        # 跟踪未运行时置灰：点下去走空闲早退、界面毫无变化＝假活。
        # 状态统一由 _sync_tracking_ui 出口刷新（不另存第二份布尔）。
        sat_stop_action.setEnabled(False)
        sat_stop_action.setToolTip(
            "现在没有正在跟踪的卫星，所以此项目前不可用；"
            "先到「卫星跟踪」页签选一颗卫星再开始跟踪")
        tools_menu.addAction(sat_stop_action)
        self._sat_stop_action = sat_stop_action

        sat_tle_action = QAction("更新卫星 TLE (Celestrak)", self)
        sat_tle_action.triggered.connect(self._on_update_sat_tle)
        tools_menu.addAction(sat_tle_action)

        tour_action = QAction("JSON 天空导览...", self); tour_action.setToolTip("载入 mbdsdr.sky-tour/1 JSON，按步骤播放天空视角与模拟时间"); self._bind_shortcut(tour_action, "tools.sky_tour")
        tour_action.triggered.connect(self._open_sky_tour_dialog)
        tools_menu.addAction(tour_action)
        pointing_action = QAction("望远镜指向闭环...", self); pointing_action.setToolTip("云台粗指向 → 赤道仪精调 → 图像残差验证；两次动作均需人工确认"); self._bind_shortcut(pointing_action, "tools.pointing")
        pointing_action.triggered.connect(self._open_pointing_dialog)
        tools_menu.addAction(pointing_action)
        radio_action = QAction("电台 CAT 控制...", self); radio_action.setToolTip("串口 CAT 控频/模式/PTT（ICOM/Yaesu/Kenwood/协谷 G106C；G106C 与 RTS/DTR 控 PTT 未真机验证）")
        radio_action.triggered.connect(self._open_radio_cat_dialog)
        tools_menu.addAction(radio_action)
        audio_action = QAction("声卡输入录音...", self); audio_action.setToolTip("录声卡输入为 WAV（如协谷 G106C DE-19 解调音频）；未接声卡/未装 sounddevice 时如实报错")
        audio_action.triggered.connect(self._open_audio_record_dialog); tools_menu.addAction(audio_action)
        rigctl_action = QAction("Hamlib rigctld 控制...", self); rigctl_action.setToolTip("通过 Hamlib rigctld 控制电台（需外部先启动 rigctld，默认 127.0.0.1:4532）")
        rigctl_action.triggered.connect(self._open_rigctl_dialog); tools_menu.addAction(rigctl_action)
        self._autostart_action = QAction("开机自动启动（登录后自动运行 MBDSDR）", self); self._autostart_action.setCheckable(True); self._autostart_action.setToolTip("登录系统后自动打开 MBDSDR，让 SDR 与 GNSS 接收机保持在线；只写当前用户启动项，不改系统服务")
        self._bind_shortcut(self._autostart_action, "tools.autostart"); self._autostart_action.setChecked(self._autostart_is_enabled()); self._autostart_action.toggled.connect(self._on_toggle_autostart); tools_menu.addAction(self._autostart_action); tools_menu.addSeparator(); tools_menu.aboutToShow.connect(self._sync_autostart_action)

        about_action = QAction("关于 MBDSDR", self)
        self._bind_shortcut(about_action, "tools.about")
        about_action.triggered.connect(self._show_about)
        tools_menu.addAction(about_action)

        # 帮助菜单：可发现性入口。内容全部从 shortcuts.py / 注册表实时生成，
        # 不在这里手抄键位或能力清单。
        help_menu = menubar.addMenu("帮助(&H)")

        quick_start_action = QAction("三步上手", self)
        quick_start_action.triggered.connect(lambda: self._show_help_panel(0))
        help_menu.addAction(quick_start_action)

        catalog_action = QAction("能力目录", self)
        catalog_action.triggered.connect(lambda: self._show_help_panel(1))
        help_menu.addAction(catalog_action)

        # U23：第三页「怎么办」功能早就在，只是菜单上没有入口——用户想主动
        # 排查时找不到。补一行菜单项，不改帮助面板本身。
        howto_action = QAction("怎么办", self)
        howto_action.triggered.connect(lambda: self._show_help_panel(2))
        help_menu.addAction(howto_action)

        # W106：只读诊断页。入口属 FZ-04 新增可见入口，已列入解冻申请第 5 条。
        diagnostics_action = QAction("诊断…", self)
        diagnostics_action.setToolTip(
            "查看配置损坏备份与理由、启动日志落点、各模块最近一次持久化错误（只读）")
        diagnostics_action.triggered.connect(self._show_diagnostics_panel)
        help_menu.addAction(diagnostics_action)

        shortcuts_action = QAction("快捷键一览", self)
        shortcuts_action.triggered.connect(self._show_shortcuts_panel)
        help_menu.addAction(shortcuts_action)

        # 全局命令面板：一个搜索框定位菜单命令/页签/能力/快捷键。
        palette_action = QAction("命令面板", self)
        self._bind_shortcut(palette_action, "help.command_palette")
        palette_action.setToolTip(
            "用一个搜索框找到菜单命令、面板页签、能力和快捷键；"
            "想不起入口在哪时按 Ctrl+K")
        palette_action.triggered.connect(self._show_command_palette)
        help_menu.addAction(palette_action)

    def _build_tool_bar(self):
        """构建工具栏（SDR++ 风格：大触控目标，前置频率/模式/音量，右侧折叠坞菜单）。"""
        toolbar = QToolBar("主工具栏")
        toolbar.setObjectName("mainToolBar")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        # 坞面板折叠按钮（汉堡菜单）：一键显示/隐藏右侧控制/状态/AI 坞
        self.toggle_docks_btn = QPushButton("☰"); self.toggle_docks_btn.setAccessibleName("显示 / 隐藏右侧面板坞")
        self.toggle_docks_btn.setMinimumWidth(28)
        self.toggle_docks_btn.setMaximumWidth(48)
        self.toggle_docks_btn.setMinimumHeight(28)
        self.toggle_docks_btn.setToolTip("显示 / 隐藏右侧面板坞")
        self.toggle_docks_btn.clicked.connect(self._toggle_right_docks)
        toolbar.addWidget(self.toggle_docks_btn)

        # 连接状态
        self.conn_label = QLabel("  状态: 未连接  ")
        self.conn_label.setStyleSheet("font-weight: 600;")
        toolbar.addWidget(self.conn_label)

        # 连接 / 断开 / 收听是**运行必需动作**，不挂 QToolBar：
        # 默认「专注页面」会把整条 QToolBar 收起，用户就找不到
        # 「点上面的那个」了（2026-11-10 截图实证）。这三个按钮统一挂到
        # 常驻 topBar（固定 56px，不随专注模式隐藏），见 _build_top_bar。
        self.connect_btn = QPushButton(self.tr("连接"))
        self.connect_btn.setObjectName("connectButton")
        self.connect_btn.setMinimumHeight(28)
        self.connect_btn.setStyleSheet(self._connect_button_qss())
        self.connect_btn.clicked.connect(self._connect_dialog)

        self.disconnect_btn = QPushButton(self.tr("断开"))
        self.disconnect_btn.setObjectName("disconnectButton")
        self.disconnect_btn.setMinimumHeight(28)
        self.disconnect_btn.clicked.connect(self._on_disconnect_clicked)
        self.disconnect_btn.setEnabled(False)

        toolbar.addSeparator()

        # 大字号频率显示（等宽字体 bold；由 _update_status_bar 从真实后端同步）
        self.toolbar_freq_label = QLabel("—")
        self.toolbar_freq_label.setStyleSheet(
            f"font-family: {ui_mono_family_css()}; font-size:{qss_font_size(14)};"
            " font-weight:700; padding:0 6px;")
        self.toolbar_freq_label.setToolTip("当前中心频率（实时从后端读取）")
        toolbar.addWidget(self.toolbar_freq_label)

        # 解调模式下拉（与控制面板 mode_combo 同源：改它走既有信号链切解调）
        self.toolbar_mode_combo = QComboBox()
        self.toolbar_mode_combo.addItems(
            [m for m in ["FM", "WFM", "NFM", "AM", "USB", "LSB", "CW"] if get_mode(m)])
        self.toolbar_mode_combo.setMinimumHeight(28)
        self.toolbar_mode_combo.setToolTip(
            "切换当前信号的解调方式；听模拟语音用 FM/NFM，听短波/航空用 AM")
        self.toolbar_mode_combo.currentTextChanged.connect(
            self._on_toolbar_mode_selected)
        toolbar.addWidget(self.toolbar_mode_combo)

        toolbar.addSeparator()

        # ---- 主题 / 界面语言 / 布局预设：归「设置 → 显示与主题」----
        # 用户 2026-11-08：「主题、语言、布局是不是也可以放到设置里面？」
        # 不是收进「详细」抽屉（那还是主界面第二套入口），是彻底归位：
        # 主界面不再挂载这些控件。对象保留（信号 / 快捷键 / 布局预设逻辑 /
        # 契约测试都按属性名取），由 SettingsPanel 在「显示与主题」页接走。
        # 构造时必须传 self：未加入布局不等于无主，否则主窗析构后这些控件
        # 会成为无 parent 的顶层对象，被旧窗口 Python 字典继续钉住。
        self.theme_combo = QComboBox(self)
        for name, theme in THEMES.items():
            self.theme_combo.addItem(theme.display_name, name)
        self.theme_combo.setMinimumHeight(28)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)

        self.lang_combo = QComboBox(self)
        for tag in l10n.SUPPORTED_UI_LANGUAGES:
            self.lang_combo.addItem(l10n.LANGUAGE_SELF_NAMES[tag], tag)
        self.lang_combo.setMinimumHeight(28)
        self.lang_combo.setToolTip(self.tr("更改语言后重启应用生效"))
        self.lang_combo.currentIndexChanged.connect(self._on_lang_combo_changed)

        self.layout_combo = QComboBox(self)
        self.layout_combo.setMinimumHeight(28)
        self.layout_combo.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.layout_combo.setToolTip("切换布局预设（可自由拖动，自动持久化）")
        self.layout_combo.currentIndexChanged.connect(self._on_layout_preset_changed)

        self.layout_save_btn = QPushButton("保存", self)
        self.layout_save_btn.setMinimumHeight(28)
        self._bind_shortcut(self.layout_save_btn, "layout.save")
        self.layout_save_btn.setToolTip("把当前布局（页签顺序/三栏比例/面板可见性）存为自定义预设")
        self.layout_save_btn.clicked.connect(self._on_save_layout)

        self.layout_delete_btn = QPushButton("删除", self)
        self.layout_delete_btn.setMinimumHeight(28)
        self.layout_delete_btn.setToolTip("删除当前选中的自定义布局（内置布局不可删）")
        self.layout_delete_btn.clicked.connect(self._on_delete_layout)

        toolbar.addSeparator()

        # 多 VFO：新建 VFO 按钮（在当前频谱中心建一个次听 VFO）
        self.new_vfo_btn = QPushButton("+ VFO")
        self.new_vfo_btn.setMinimumHeight(28)
        self._bind_shortcut(self.new_vfo_btn, "vfo.new")
        self.new_vfo_btn.setToolTip("在当前频谱中心新建一个 VFO（次听）")
        self.new_vfo_btn.clicked.connect(self._on_new_vfo_button)
        toolbar.addWidget(self.new_vfo_btn)

        # 主听/次听循环切换按钮（Ctrl+Shift+M）
        self.cycle_vfo_btn = QPushButton("切换主听")
        self.cycle_vfo_btn.setMinimumHeight(28)
        self.cycle_vfo_btn.setToolTip("在 VFO 之间循环切换主听（Ctrl+Shift+M）")
        self.cycle_vfo_btn.clicked.connect(self._on_cycle_vfo)
        toolbar.addWidget(self.cycle_vfo_btn)

        toolbar.addSeparator()

        # 音量滑块（0-100 映射到控制面板 volume_slider 0-63，走既有音量链）
        self.toolbar_volume = QSlider(Qt.Horizontal)
        self.toolbar_volume.setRange(0, 100)
        self.toolbar_volume.setMinimumWidth(60)
        self.toolbar_volume.setMaximumWidth(200)
        self.toolbar_volume.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.toolbar_volume.setMinimumHeight(28)
        self.toolbar_volume.setToolTip(
            "拖动调节收听音量；与控制面板的音量是同一个值，需要静音可按 Ctrl+M")
        self._toolbar_vol_prev = 48
        self.toolbar_volume.setValue(48)  # 先定值再接线，避免构造期误触发
        self.toolbar_volume.valueChanged.connect(self._on_toolbar_volume_changed)
        toolbar.addWidget(self.toolbar_volume)

        # 静音按钮（checkable：按下静音到 0，再按恢复到上次音量）
        self.toolbar_mute_btn = QPushButton("静音")
        self.toolbar_mute_btn.setMinimumHeight(28)
        self.toolbar_mute_btn.setCheckable(True)
        self._bind_shortcut(self.toolbar_mute_btn, "vfo.mute")
        self.toolbar_mute_btn.toggled.connect(self._on_toolbar_mute_toggled)
        toolbar.addWidget(self.toolbar_mute_btn)

        # 收听三档状态（2026-11-10 用户要求）：
        #   收听    —— 解调 + 出声
        #   停止解调 —— 保持连接，解调线程也停（最省 CPU，只留频谱）
        #   不收听  —— 静音收听：解调继续（给解码/录制/星座图用），不出声
        # 用下拉而不是单键开关：三档必须一眼看清，不再靠"点了才知道"。
        self.listen_combo = QComboBox()
        self.listen_combo.setObjectName("listenStateCombo")
        self.listen_combo.setMinimumHeight(28)
        self.listen_combo.setToolTip(
            "收听 = 解调 + 出声；停止解调 = 保持连接但解调线程停（省 CPU）；"
            "不收听 = 解调继续但静音（给解码/录制/星座图用）。\n"
            "设备插上不会自动播放——连上设备与开始收听是两件事。")
        for _label, _key in (("▶ 收听", "listen"),
                             ("⏸ 停止解调", "idle"),
                             ("🔇 不收听", "muted")):
            self.listen_combo.addItem(_label, _key)
        self.listen_combo.setCurrentIndex(1)      # 默认停止解调
        self._listen_state = "idle"
        self.listen_combo.currentIndexChanged.connect(
            self._on_listen_state_changed)
        # 用户"再点一次同一档"也必须落地：worker 可能被别的路径（切 VFO /
        # 换声卡）重新使能，而下拉索引没变 → currentIndexChanged 不触发，
        # 用户点了「停止解调」却仍在解调（2026-11-16 真机反馈）。
        self.listen_combo.activated.connect(self._on_listen_state_changed)

        # 拉伸空白（QToolBar 没有 addStretch，用空白 QWidget 替代）
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(spacer)

        # 录音按钮
        self.record_btn = QPushButton("录音")
        self.record_btn.setObjectName("recordButton")
        self.record_btn.setMinimumHeight(28)
        self.record_btn.setCheckable(True)
        self.record_btn.toggled.connect(self._toggle_record)
        toolbar.addWidget(self.record_btn)

        # 回放按钮：选 .iq/.cf32/.cs16/.wav 录音文件做离线回放。
        # 已完整实现（见 _replay_recording）：真实读文件 IQ、按原始采样率分块
        # 推给频谱；baseband_io 不可用 / 读取失败 / 样本太少均由处理函数如实
        # 弹窗，绝不静默、绝不造数据。旧注释写的"占位"已与实现不符，按文档
        # 漂移处理（AGENTS.md §2：文档与实现掰腕子算 bug）。
        self.replay_btn = QPushButton("回放")
        self.replay_btn.setMinimumHeight(28)
        self._bind_shortcut(self.replay_btn, "vfo.replay")
        self.replay_btn.setToolTip("选择已录制的 .iq 文件进行离线回放")
        self.replay_btn.clicked.connect(self._replay_recording)
        toolbar.addWidget(self.replay_btn)

        # M5：未完成录音提示。默认隐藏，启动扫描发现 sidecar complete=false
        # 或 *.part/*.tmp 残片才亮起；点击只看详情，不自动删、不改任何文件。
        self.incomplete_rec_btn = QPushButton("未完成录音")
        self.incomplete_rec_btn.setObjectName("incompleteRecordings")
        self.incomplete_rec_btn.setMinimumHeight(28)
        self.incomplete_rec_btn.setToolTip(
            "启动扫描发现未完成的录音时亮起；点击查看（不自动删除）")
        self.incomplete_rec_btn.setVisible(False)
        self.incomplete_rec_btn.clicked.connect(self._show_incomplete_recordings)
        toolbar.addWidget(self.incomplete_rec_btn)
        self._incomplete_findings: list[dict] = []

        # M4：录音库——列出/回放/移入回收站。索引与回收站逻辑都在
        # mbdsdr_ai/recording_library.py，桌面只做壳，不另写一套判定。
        self.library_btn = QPushButton("录音库")
        self.library_btn.setObjectName("recordingLibrary")
        self.library_btn.setMinimumHeight(28)
        self.library_btn.setToolTip(
            "列出录音目录里的录音：可回放、可移入回收站（不物理删除）")
        self.library_btn.clicked.connect(self._open_recording_library)
        toolbar.addWidget(self.library_btn)
        self._recording_library_dialog = None

    def _setup_tab_order(self) -> None:
        """把主界面焦点链串成视觉顺序：工具栏 → 顶栏 → 左栏 → 右栏 → 底坞。

        Qt 默认焦点链按控件创建/重挂接次序，而右栏是 QScrollArea（内容体
        setWidget 时才重新入链），底坞又晚于右栏创建——结果 Tab 走到右栏
        「新时空」就跳去左下「⌂」，再回右栏「扫频」（P1-37）。

        做法分两层：

          * **栏级锚点**：工具栏 → 顶栏 → 左栏 → 右栏顶部的「跳到分组」→
            右栏滚动区（``_tab_order`` 里登记的就是这串，供清单/测试引用）；
          * **右栏内部**：按 ``_sections`` 的视觉顺序重串节标题与节内可聚焦
            控件，再把底坞接在最后一节之后。不重串内部，右栏子树在环里是
            断成两截的（晚加入的节落在底坞之后），只在栏级 setTabOrder
            补不回来。

        只排顺序，不改任何控件的可见性、尺寸或样式。
        """
        chain = [
            # 工具栏（聚焦模式下隐藏 → 由 Qt 跳过）
            self.toggle_docks_btn, self.toolbar_mode_combo, self.new_vfo_btn,
            self.cycle_vfo_btn, self.toolbar_volume, self.toolbar_mute_btn,
            self.record_btn, self.replay_btn,
            # 顶栏常驻
            self.connect_btn, self.disconnect_btn, self.listen_combo,
            self._focus_btn, self._float_btn,
            # 左栏 → 右栏顶部的「跳到分组」
            self.left_tab, self.right_nav,
        ]
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

        # 右栏内部按视觉顺序重串：内容扫完后再落回滚动区自身，最后接底坞。
        # 只串「真的在焦点链里」的控件：setTabOrder 遇到不在链上的控件会
        # 静默无效，一次无效会把后面整串都串断（实测）。
        members = self._window_focus_chain()
        order = [w for w in self._right_column_focus_widgets() if w in members]
        if order:
            # right_nav 与首个节标题都是叶子控件，可以相邻；滚动区容器
            # 不能当 first（setTabOrder 对「祖先→后代」是静默无效的）。
            QWidget.setTabOrder(self.right_nav, order[0])
            for first, second in zip(order, order[1:]):
                QWidget.setTabOrder(first, second)
            QWidget.setTabOrder(order[-1], self.right_tab)
        else:
            QWidget.setTabOrder(self.right_nav, self.right_tab)
        QWidget.setTabOrder(self.right_tab, self.home_btn)
        chain.append(self.right_tab)
        chain.append(self.home_btn)
        self._tab_order = tuple(chain)

    def _window_focus_chain(self):
        """当前窗口焦点环里的全部控件（集合；用于过滤 setTabOrder 参数）。"""
        out = set()
        cur = self.nextInFocusChain()
        for _ in range(20000):
            if cur is None or cur is self:
                break
            out.add(cur)
            cur = cur.nextInFocusChain()
        return out

    def _right_column_focus_widgets(self):
        """右栏按「节顺序 + 节内创建顺序」列出可聚焦控件（视觉顺序）。

        只负责给出顺序；隐藏节里的控件照收，运行时 Qt 会自动跳过。
        """
        out = []
        for section in getattr(self.right_tab, "_sections", ()):
            out.append(section.header)
            for w in section.body().findChildren(QWidget):
                if w.focusPolicy() != Qt.NoFocus:
                    out.append(w)
        return out

    def _build_central_widget(self):
        """构建「平行视界」三栏固定 QSplitter 布局。

        布局（行：顶栏 / 三栏 / 底坞）：
          * 顶栏：细状态栏（连接/频率/采样率/GPS/UTC），见 _build_top_bar；
          * 左栏（~300px）：沉浸天空/轨道极坐标——QTabWidget 页签
            （星象仪模式 / 卫星跟踪 / 频谱）；
          * 中栏（flex）：暗色地图世界铺满（AdsbMapPanel 全出血），上方悬浮
            胶囊形 AI 命令栏（半透明毛玻璃，输入框 + 麦克风，路由到 ai_panel）；
          * 右栏（~360px）：当前 App——QTabWidget 页签
            （控制/状态/AI/模块/气象/新时空/扫频/调制识别/...），原 QDockWidget
            里的面板全部搬进来；
          * 底坞（~74px）：Home + 模式块 + Now Bar，见 _build_bottom_dock。
        三栏用 QSplitter(Horizontal) 连接，handle 厚度 4px（tokens），可拖宽。
        现有所有 panel 实例与信号连接保持原样，只换容器。
        """
        # ------------------------------------------------------------------
        # 左栏：天空 / 轨道 / 频谱 页签
        # ------------------------------------------------------------------
        left_tab = QTabWidget()
        left_tab.setTabPosition(QTabWidget.North)
        left_tab.setMinimumWidth(260)  # 左栏沉浸天空最小宽（tokens 无此键，弹性下限）

        # Tab: 星象仪模式（主）
        self.sky_view = self._create_sky_widget()
        if hasattr(self.sky_view, "object_clicked"):
            self.sky_view.object_clicked.connect(self._on_sky_object_clicked)
        left_tab.addTab(self.sky_view, "星象仪模式")
        left_tab.tabBar().setTabData(left_tab.count() - 1, "rf_sky")
        # 天空页左下角（那一排 sky 按钮上方）的全天模式开关
        self._build_all_sky_toggle()

        # 星象仪页签内也常驻右侧浮层按钮条（含「⛶ 全屏」）：此前只有顶层
        # 「星象仪模式」形态才 show，页签里连全屏入口都没有（2026-11-10 实指）。
        def _sync_sky_strip(_idx: int) -> None:
            # singleShot 不随 left_tab 销毁自动取消；窗口/页签先销毁时，
            # 排队回调仍持有 Python 包装，必须先验证 C++ 对象仍存活。
            if not shiboken6.isValid(left_tab):
                return
            strip = getattr(self, "_planetarium_strip", None)
            if strip is None or getattr(self, "_app_mode", "ide") != "ide":
                return
            # 页签形态只保留右下角那颗 ⛶：竖排浮层条会压住右上角的过境卡片。
            if left_tab.widget(_idx) is self.sky_view:
                self._position_planetarium_overlay()
        left_tab.currentChanged.connect(_sync_sky_strip)
        QTimer.singleShot(
            0,
            lambda: _sync_sky_strip(left_tab.currentIndex())
            if shiboken6.isValid(left_tab) else None)

        # Tab: 卫星闭环自动跟踪（2026-11-10 用户要求：跟天空/AI 一样挂右栏，
        # 不再占左栏工作面的页签位置）
        self.sat_track_panel = self._create_panel("sat_track")
        self.sat_track_panel.track_requested.connect(self._start_satellite_tracking)
        self.sat_track_panel.stop_requested.connect(self._stop_satellite_tracking)
        self.sat_track_panel.update_tle_requested.connect(self._on_update_sat_tle)
        self.sat_track_panel.satellite_changed.connect(self._on_sat_combo_changed)
        self._init_loop_sat_catalog()
        # 过境倒计时数据源：轨道计算只在 sat_passes 一处，面板只消费结果。
        self.sat_track_panel.set_pass_provider(self._provide_sat_passes)

        # Tab: 频谱显示（左栏页签之一；拖宽 splitter 获得更宽 FFT/瀑布）
        spectrum_widget = QWidget()
        spectrum_layout = QVBoxLayout(spectrum_widget)
        spectrum_layout.setContentsMargins(0, 0, 0, 0)
        spectrum_layout.setSpacing(4)
        spectrum_header = QFrame()
        spectrum_header.setObjectName("card")
        spectrum_header.setMinimumHeight(tokens().SIZE["topbar_h"] - 20)
        header_layout = QHBoxLayout(spectrum_header)
        header_layout.setContentsMargins(12, 4, 12, 4)
        self.spectrum_title = QLabel("频谱显示")
        self.spectrum_title.setObjectName("sectionTitle")
        # 中文四字没有空格，QLabel 的 minimumSizeHint 就是整句宽、不可压；
        # 左栏一窄就把右边的 MHz/RSSI 挤出容器边缘（2026-11-10 窄窗截图）。
        # 放开水平策略 + 省略号，让读数永远有位置。
        # Expanding（不是 Ignored）：Ignored 会让 QHBoxLayout 直接给它 0 宽，
        # 标题整个消失（2026-11-10 窄窗截图实证）。Expanding 让它吃掉
        # 剩余空间，右边两个读数靠自己的最小宽度站住。
        self.spectrum_title.setSizePolicy(QSizePolicy.Expanding,
                                          QSizePolicy.Preferred)
        self.spectrum_title.setMinimumWidth(0)
        header_layout.addWidget(self.spectrum_title)
        self.freq_label = QLabel("-- MHz")
        self.freq_label.setObjectName("statusValue")
        header_layout.addWidget(self.freq_label)
        self.rssi_label = QLabel("RSSI: —")
        self.rssi_label.setObjectName("statusValue")
        self.rssi_label.setMinimumWidth(62)
        header_layout.addWidget(self.rssi_label)
        self.freq_label.setMinimumWidth(78)
        self._spectrum_header = spectrum_header
        spectrum_layout.addWidget(spectrum_header)

        self._no_device_hint = QLabel(
            "正在查找 SDR 设备…没有设备也可以先看星象仪模式和 AI 对话。")
        self._no_device_hint.setObjectName("hintLabel")
        # 单行不换行：wordWrap 会随窗口宽度变成 2~3 行，把下方频谱压到
        # 320x228（基线 320x240，见 test_ui_layout_locks 频谱基线）。
        # 窄窗用**省略号**（Qt.ElideRight）+ tooltip 全文，绝不显示半截字
        # ——见 _apply_responsive_chrome。
        # 水平策略 Ignored：QLabel 不换行时 minimumSizeHint 就是整句宽
        # （实测 426px），会把「频谱」页的整页最小宽顶到 426，比左栏实际
        # 宽度还宽，谱面右边被裁（用户 2026-11-10「显示不全」）。横幅本身
        # 只吃布局给它的宽，文字已经按宽度省略，不需要参与最小宽计算。
        self._no_device_hint.setSizePolicy(QSizePolicy.Ignored,
                                           QSizePolicy.Preferred)
        self._no_device_hint.setMinimumWidth(0)
        # 完整排查细节：横幅只显示短句，这份留在 tooltip，不删也不糊脸。
        self._no_device_hint_full: str = self._no_device_hint.text()
        #: 宽栏用的完整短句；空 = 只有一套形态（普通长消息）。
        self._no_device_hint_wide_full: str = ""
        self._no_device_hint_detail: str = ""
        self._no_device_hint.setAlignment(Qt.AlignCenter)
        # 配色必须跟当前主题走：原来取 tokens.COLORS 的 light_hint_bg
        # （#F0E8DC 米黄，浅色专用），深色主题下就成了一块贴在黑底上的
        # 创可贴——2026-11-09 截图里最刺眼的一处。
        self._restyle_hint_banner()
        # 横幅仍在频谱页左栏（不动布局：挪到 root 通栏会让三栏一起缩高，
        # 实测 adsb_empty 基线矮 10~20px）。宽度约束靠两套文案 + 按实际
        # 预算选形态解决：窄形态 216px ≤ 860 下的预算地板 244px。
        spectrum_layout.addWidget(self._no_device_hint)

        self.spectrum = self._create_panel("spectrum")
        self.spectrum.freq_changed.connect(self._on_spectrum_freq_changed)
        if self._vfo_mgr is not None:
            self.spectrum.vfo_manager = self._vfo_mgr
        self.spectrum.vfo_created.connect(self._on_vfo_created)
        self.spectrum.vfo_moved.connect(self._on_vfo_moved)
        self.spectrum.vfo_bw_changed.connect(self._on_vfo_bw_changed_ui)
        self.spectrum.vfo_selected.connect(self._on_vfo_selected)
        self.spectrum.vfo_removed.connect(self._on_vfo_removed)
        # 谱面单键切解调（gqrx 键盘流）：走面板 combo 全链（mode_changed +
        # 带宽预设 + 后端 set_demod）
        self.spectrum.mode_hotkey_requested.connect(self._on_mode_hotkey)
        if hasattr(self.spectrum, "bookmark_activated"):
            # 与书签面板共用同一个槽：两条激活路径参数集一致
            # （freq_hz, mode, bandwidth_hz），没有「只调频不设带宽」的降级路径。
            self.spectrum.bookmark_activated.connect(
                self._on_bookmark_tune_requested)
        self._cycle_vfo_shortcut = self._make_shortcut("vfo.cycle")
        self._cycle_vfo_shortcut.activated.connect(self._on_cycle_vfo)
        spectrum_layout.addWidget(self.spectrum, stretch=1)
        # 星象仪形态退出时瀑布归位用的布局句柄（reparent 往返，对象身份不变）。
        self._spectrum_page_layout = spectrum_layout
        left_tab.addTab(spectrum_widget, "频谱")
        left_tab.tabBar().setTabData(left_tab.count() - 1, "spectrum")
        # 无设备引导横幅就在这一页；首启提示要能把用户带到它面前（S1）。
        self._spectrum_page = spectrum_widget

        self.left_tab = left_tab

        # ------------------------------------------------------------------
        # 中栏：暗色地图铺满 + 悬浮 AI 命令栏
        # ------------------------------------------------------------------
        center_widget = QWidget()
        center_widget.setObjectName("centerPane")
        center_lay = QVBoxLayout(center_widget)
        center_lay.setContentsMargins(0, 0, 0, 0)
        self.adsb_map_panel = self._create_panel("adsb")
        center_lay.addWidget(self.adsb_map_panel, stretch=1)
        # 中栏**不再显示** AI 输入栏（2026-11-10 用户明确要求）：IDE 形态的
        # AI 对话唯一入口是右栏「AI 智能体」面板里的输入框。这条命令栏只在
        # 星象仪形态 reparent 到天空槽显示；IDE 里创建但不入布局、保持隐藏，
        # 用来跨形态延续输入内容与对话路由（同一控件、同一 _on_ai_command）。
        self._ai_cmd_bar = self._build_ai_command_bar(center_widget)
        self._ai_cmd_bar.hide()

        # ------------------------------------------------------------------
        # 右栏：一根可滚动的纵向长列（SDR++ 侧栏形态，见 right_column.py）
        # ------------------------------------------------------------------
        # 用户对着 SDR++ 截图裁决：右栏是一根竖列、可以滚动，不是十几个页签
        # 一次只显示一个。RightColumn 保留 QTabWidget 的最小 API（count /
        # widget / tabText / setCurrentIndex / tabData），布局持久化与浮动
        # 面板不用分叉。
        right_tab = RightColumn()
        right_tab.setMinimumWidth(tokens().SIZE.get("min_dock_w", 320))
        self.right_tab = right_tab
        right_tab.structureChanged.connect(self._rebuild_right_nav_menu)
        # 右栏最小宽度必须 >= 里页面的真实最小宽度，否则内容被硬裁
        # （2026-11-10 实测：min_dock_w=300，而 ControlPanel 最小 342，
        # 截图里「增益/收藏/音量」右半边直接被切掉）。下面在面板建好后按
        # 实测值再抬一次，不用猜的数字。

        # 控制面板
        self.control_panel = self._create_panel("control")
        self.control_panel.tune_fm_requested.connect(self._on_tune_fm)
        self.control_panel.tune_am_requested.connect(self._on_tune_am)
        self.control_panel.volume_changed.connect(self._on_volume_changed)
        self.control_panel.record_toggled.connect(self._on_record_toggled)
        self.control_panel.record_product_requested.connect(self._review_record_product)
        self.control_panel.mode_changed.connect(self._on_mode_changed)
        self.control_panel.gain_changed.connect(self._on_gain_changed)
        self.control_panel.squelch_changed.connect(self._on_squelch_changed)
        self.control_panel.auto_squelch_toggled.connect(
            self._on_auto_squelch_toggled)
        self.control_panel.tune_sdr_requested.connect(self._on_tune_sdr)
        self.control_panel.sample_rate_changed.connect(self._on_sample_rate_changed)
        if hasattr(self.control_panel, "agc_changed"):
            self.control_panel.agc_changed.connect(self._on_agc_changed)
        if hasattr(self.control_panel, "agc_speed_changed"):
            self.control_panel.agc_speed_changed.connect(
                self._on_agc_speed_changed)
        if hasattr(self.control_panel, "ppm_changed"):
            self.control_panel.ppm_changed.connect(self._on_ppm_changed)
        if hasattr(self.control_panel, "offset_tuning_changed"):
            self.control_panel.offset_tuning_changed.connect(
                self._on_offset_tuning_changed)
        if hasattr(self.control_panel, "vfo_bandwidth_changed"):
            self.control_panel.vfo_bandwidth_changed.connect(
                self._on_vfo_bandwidth_changed)
        if hasattr(self.control_panel, "step_changed"):
            self.control_panel.step_changed.connect(self._on_step_changed)
        if hasattr(self.control_panel, "bookmark_added"):
            self.control_panel.bookmark_added.connect(self._on_bookmark_added)
        if hasattr(self.control_panel, "dc_removal_changed"):
            self.control_panel.dc_removal_changed.connect(
                self._on_dc_removal_changed)
        if hasattr(self.control_panel, "iq_balance_changed"):
            self.control_panel.iq_balance_changed.connect(
                self._on_iq_balance_changed)
        try:
            if self._freq_mgr is not None and hasattr(
                    self.control_panel, "load_bookmarks_from_list"):
                bm_list = [_normalize_bookmark(
                    (b.freq_hz, b.name, b.mode, bool(b.builtin),
                     getattr(b, "bandwidth_hz", 0.0)))
                    for b in self._freq_mgr.list() if b.freq_hz > 0]
                self.control_panel.load_bookmarks_from_list(bm_list)
                # 同一批收藏同时灌进内存表（频谱书签标签的数据源）
                self._bookmarks.extend(bm_list)
                self._sync_spectrum_bookmarks()
        except Exception:
            pass
        self._add_right_tab("控制", self.control_panel, "control_dock")

        # 状态面板
        self.status_panel = self._create_panel("status")
        # stalled 与 GNSS 天线都必须和 /status 网关看同一个当前后端，
        # 不能退回进程级单例而漏报直连设备的读停顿/天线告警。
        self.status_panel.set_runtime_snapshot_provider(
            self._device_runtime_sources)
        self._add_right_tab("状态", self.status_panel, "status_dock")

        # AI 助手面板
        self.ai_panel = self._create_panel("ai")
        self.ai_panel.tool_call_requested.connect(self._on_ai_tool_call)
        # 面板自身的提交已在 _on_submit 里直接调 _call_ai；这里再接
        # command_submitted 会造成一次提交起两个 AIWorker（S10 的重复派发）。
        # 星象仪命令栏仍显式走 _on_ai_command（见 _build_ai_command_bar）。
        # 星象仪覆盖卡：AI 回复跨形态镜像（只读，历史以面板为准）
        self.ai_panel.reply_received.connect(self._on_planetarium_ai_reply)
        # 点星信息卡「问模型」：只把问题送进对话栏，发不发由用户决定
        self.sky_view.question_requested.connect(self._on_sky_question)
        # 未定位空态的「先看看示例天空」：用户主动点才给标注过的示例站址
        self.sky_view.preview_sky_requested.connect(
            self._on_preview_sky_requested)
        # 未定位空态的「📍 选地点」：与右上角「地点」同一个面板、同一个
        # 唯一写入口；全屏形态下不再要求用户先退出星象仪去找设置。
        self.sky_view.location_requested.connect(self._open_location_panel)
        # 夜视：天空自身在 paintEvent 里压红光，浮层（按钮条/AI 命令栏/
        # 回复卡/图层面板）是子控件，父控件画完才轮到它们，必须逐个压红，
        # 否则夜里点一下按钮就是一块白光糊脸。
        self.sky_view.night_vision_changed.connect(
            self._apply_night_vision_to_overlays)
        self._init_ai_agent_from_config()
        self._add_right_tab("AI 智能体", self.ai_panel, "ai_dock")
        # 卫星跟踪挂右栏（紧跟 AI 智能体，用户按「看天空 / 问 AI / 追卫星」
        # 的同一列找得到，不再埋在左栏页签里）
        if getattr(self, "sat_track_panel", None) is not None:
            self._add_right_tab("卫星跟踪", self.sat_track_panel, "sat_track")

        # 模块 / 信号流（原中央页签 → 右栏 App）
        self.module_panel = self._create_panel("module")
        self.module_panel.tune_requested.connect(self._on_module_tune)
        # —— 孤儿接通：选设备 / 解调模式 / sink / 节点 ——
        self.module_panel.device_selected.connect(self._on_module_device_selected)
        self.module_panel.demod_mode_changed.connect(
            self._on_module_demod_mode_changed)
        self.module_panel.sink_changed.connect(self._on_module_sink_changed)
        self.module_panel.node_selected.connect(self._on_module_node_selected)
        self._add_right_tab("模块", self.module_panel, "module_dock")

        # 气象云图（原中央页签 → 右栏 App）
        self.weather_panel = self._create_panel("weather")
        self._add_right_tab("气象云图", self.weather_panel, "weather_dock")
        # 12.1：真录链自带的 FEC 纠错统计 → 状态面板「信号质量」行
        self.weather_panel.decode_result.connect(self._on_weather_decode_result)

        # （2026-11-16 移除「新时空」聚合面板：AMR 归「调制识别」、过境/
        #  跟踪归「卫星跟踪」与天空视图，授时不再单开一页。一个工具只做
        #  一件事，不再把三件不相干的事粘成"新工具"。）

        # ------------------------------------------------------------------
        # 三栏 QSplitter（handle 4px，可拖宽）
        # ------------------------------------------------------------------
        # 右栏导航：长列里 19 个分组要滚很久，给一个「跳到分组」菜单：
        # 选中即展开该节并滚到眼前。它是跳转入口，不是"一次只活一个"的页签；
        # 不用下拉框是因为它常显当前节名，和下方节标题重复成两行一样的字。
        self.right_nav = QToolButton()
        self.right_nav.setObjectName("rightTabNav")
        self.right_nav.setText("跳到分组 ▾")
        self.right_nav.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.right_nav.setPopupMode(QToolButton.InstantPopup)
        self.right_nav.setMenu(QMenu(self.right_nav))
        self._rebuild_right_nav_menu()
        self.right_nav.setFixedHeight(22)
        self.right_nav.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        # 它是"跳到分组"的入口，不是整栏的标题条：右对齐一条 9pt 灰字，
        # 不要占满宽度（满宽灰条会把 20 个节标题压成"按钮列表"观感）。
        self.right_nav.setStyleSheet(
            "QToolButton#rightTabNav { background: transparent; border: none;"
            " padding: 0 4px; color: #939393; font-size: " + qss_font_size(9) + "; }"
            "QToolButton#rightTabNav:hover { color: #ffffff; }")
        right_col = QWidget()
        right_col.setObjectName("rightColumn")
        _rc = QVBoxLayout(right_col)
        _rc.setContentsMargins(0, 2, 6, 0)
        _rc.setSpacing(2)
        _rc.addWidget(self.right_nav, 0, Qt.AlignRight)
        _rc.addWidget(right_tab, 1)

        # 右栏两态：展开态整根 right_col / 收窄态 48px 图标条。QStackedLayout
        # 的最小尺寸只取当前页，所以收起后第三栏硬下限自然从 326 降到 48，
        # 不需要改窗口最小宽公式（那条已在构造期按展开态算完并冻结）。
        self._right_col = right_col
        self._right_stack_host = QWidget()
        self._right_stack_host.setObjectName("rightColumnHost")
        self._right_stack = QStackedLayout(self._right_stack_host)
        self._right_stack.setContentsMargins(0, 0, 0, 0)
        self._right_stack.addWidget(right_col)
        self.right_strip = self._build_right_strip()
        self._right_stack.addWidget(self.right_strip)
        self._right_collapsed = False
        self._right_overlay = None
        self._right_strip_expanded = False
        self._expanded_column_sizes = None
        self._saving_state = False
        self._mode_update_pending = False
        self._right_collapse_breakpoint = 0  # 构造期末尾按 _need 冻结

        self._main_splitter = QSplitter(Qt.Horizontal)
        self._main_splitter.setHandleWidth(tokens().SIZE["splitter_handle"])
        self._main_splitter.setChildrenCollapsible(False)
        self._main_splitter.addWidget(left_tab)
        self._main_splitter.addWidget(center_widget)
        self._main_splitter.addWidget(self._right_stack_host)
        # 权重来源（截图三栏均分死黑事故）：增量由左栏与中栏平分——左栏是
        # 天空/频谱工作面，中栏是时空底图；右栏控制台固定基线。原先增量
        # 只给左栏，宽屏上把中栏地图压成 240px（2026-11-10 实测）。
        self._main_splitter.setStretchFactor(0, 2)
        self._main_splitter.setStretchFactor(1, 1)
        self._main_splitter.setStretchFactor(2, 0)
        # 初始比例：左 470 / 中 330 / 右 320（最小窗口 860 以下自动压缩，
        # 见各栏最小宽）；窗口更宽时增量优先给左栏工作面。
        # 左栏 ≥ 中栏是硬规则：中栏空态地图不许吃成主区；右栏 320 起
        # （再窄就出横向滚动条），保证 1000 宽时三栏份额都在 12%~35% 内。
        self._main_splitter.setSizes(list(self._DEFAULT_THREE_COLUMN_SIZES))
        # 窗口不允许窄于三栏的真实下限：否则右栏会被窗口右边缘直接裁掉，
        # 只剩一条边（2026-11-10 用户截图「有的东西没展示全」就是这样）。
        # 屏幕放得下就按三栏下限兜底；屏幕更小则退回可用区 94%，不超屏。
        # 这里的 _need 同时是**收窄断点**：内容宽 < _need 时三栏连各自的
        # 舒适最小宽都排不下，右栏收成 48px 图标条。断点只在此处算一次并
        # 冻结——收窄后第三栏显式最小宽变 48，若按显式下限重算会得到约
        # 700，于是「852 ≥ 700 展开 → 852 < 978 收窄」来回打摆。
        try:
            _g = QGuiApplication.primaryScreen().availableGeometry()
            _need = (sum(self._main_splitter.widget(i).minimumSizeHint().width()
                         for i in range(3))
                     + self._main_splitter.handleWidth() * 2)
            if _need > 0:
                self._right_collapse_breakpoint = int(_need)
            self.setMinimumWidth(max(
                self.minimumWidth(), min(int(_need), int(_g.width() * 0.94))))
        except (AttributeError, RuntimeError):
            pass
        self._main_splitter.splitterMoved.connect(self._on_main_splitter_moved)

        # ------------------------------------------------------------------
        # root：顶栏 + 三栏 + 底坞
        # ------------------------------------------------------------------
        root = QWidget()
        root_lay = QVBoxLayout(root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)
        self._build_top_bar(root_lay)
        # 非模态通知条：顶栏之下、三栏之上。默认隐藏，不占布局高度；
        # 有 remedy 的错误在这里常驻到用户关闭（见 notification_bar）。
        self.notification_bar = NotificationBar(root)
        root_lay.addWidget(self.notification_bar, 0)
        root_lay.addWidget(self._main_splitter, stretch=1)
        # 回放工具条只在载入成功后出现，不新增主导航或改变默认 IDE 布局。
        from replay_timeline import ReplayTimeline
        self.replay_timeline = ReplayTimeline(root)
        self.replay_timeline.seek_requested.connect(self._seek_replay_sample)
        self.replay_timeline.toggle_requested.connect(self._toggle_replay)
        self.replay_timeline.stop_requested.connect(self._stop_replay)
        root_lay.addWidget(self.replay_timeline)
        self._build_bottom_dock(root_lay)
        self.setCentralWidget(root)

        # ---- 设置 → 主界面的即时通路（页面极简 / 呼号 / 自由窗口 / GNSS 接线）----
        # 订阅放在 central widget 建成之后：此时 sky_view、顶栏、底坞都在，
        # 回调里可以安全地推值，不必等重启或等用户手动刷新。
        self._float_windows: Dict[str, dict] = {}
        self._focus_mode = True
        self._free_float_enabled = True
        self.settings.add_change_listener(self._on_setting_changed)
        self.set_focus_mode(bool(self.settings.get("focus_mode", True)))
        self.set_free_float_enabled(
            bool(self.settings.get("free_float_panels", True)))
        self._apply_callsign(str(self.settings.get("callsign", "") or ""))
        # 启动即把频谱渲染档位对齐到持久化性能档（默认 eco）。GNSS 轮询已在
        # 定时器创建时按档设好，但 FFT/刷新此前只在「手动切档」时才生效，启动
        # 时停在面板默认高档——省电档名不副实，弱机一开机就重载（用户：电脑
        # 没那么强大、GNSS 原地不动）。这里静默补上，让默认体验真省电；不弹
        # 「已切到」提示（不是用户操作），也不改写 fft_size 偏好（沿用工具栏
        # 性能下拉的既有语义：驱动渲染负载，不重写持久化分辨率偏好）。
        self._apply_perf_profile(self._perf_key(), announce=False)
        # 常驻能力矩阵（原型 #capDrawer）：Agent 内核的能力位一直看得见，
        # 默认折叠成一条标题，不占频谱/天空的地方。
        self._build_capability_drawer()

        # ---- 内核能力面板：扫频 / 自动调制识别 / 书签 / 服务设置（右栏页签）----
        self.scanner_panel = None
        self.modulation_panel = None
        self.bookmark_panel = None
        self.service_settings_panel = None
        self._build_kernel_panels()
        # 多 VFO / ANR / 星座图 / 设备 / 分段增益（右栏页签）
        self.vfo_panel = None
        self.anr_panel = None
        self.constellation_panel = None
        self.device_panel = None
        self.gain_panel = None
        self._anr_enabled = False
        self._audio_output_device = -1
        self._build_extended_panels()
        # 数字信号解码面板：ADS-B 列表 / APRS / 卫星云图（右栏页签）
        self.digital_adsb_panel = None
        self.digital_aprs_panel = None
        self.digital_sat_image_panel = None
        self._build_digital_decode_panels()

        # ---- CarWith 面板注册表挂载（记账挂载表；关窗时
        # _release_runtime_resources 对称摘除，见 PanelRegistry.detach_widget）----
        reg = registry()
        self._panel_attachments = [
            ("spectrum", self.spectrum), ("rf_sky", self.sky_view),
            ("weather", self.weather_panel), ("module", self.module_panel),
            ("sat_track", self.sat_track_panel),
            ("adsb", self.adsb_map_panel), ("control", self.control_panel),
            ("status", self.status_panel), ("ai", self.ai_panel),
            # 右栏固定页签（同样由注册表工厂构造，这里对称记账）
            ("scanner", self.scanner_panel),
            ("modulation", self.modulation_panel),
            ("bookmark", self.bookmark_panel),
            ("anr", self.anr_panel),
            ("constellation", self.constellation_panel),
            ("device", self.device_panel),
            ("gain", self.gain_panel),
            ("adsb_list", self.digital_adsb_panel),
        ]
        for pid, wgt in self._panel_attachments:
            reg.attach_widget(pid, wgt)

        # 自由浮窗管理器已弃用（用户否决）；保留类实例避免 import / 预设 combo 崩。
        self.dock_layout = DockLayoutManager(self)

        # ---- 用户自定义布局：面板菜单 + 动态下拉 + 启动恢复上次 active 布局 ----
        self._build_panel_menu()
        self._restore_user_layout()

        # ---- 双形态壳层：IDE / 星象仪 顶层模式栈（页0=IDE root，页1=星象仪页）----
        self._build_mode_shell()
        self._restore_app_mode()

        # 启动恢复链走完后**重新套用页面形态**：DockLayoutManager.restore_state()
        # 里的 QMainWindow.restoreState(dock_state) 会把主工具栏 show 回来，
        # 覆盖掉前面 set_focus_mode 的收起。用户存过 dock state 时重启就会
        # 看到「详细配置项又冒出来」（页面极简被破）。这是一处真 bug，
        # 不是基线漂移，别靠重定标掩盖。
        self.set_focus_mode(getattr(self, "_focus_mode", True))

        # ---- 动态 UI 动作总线挂载（模型 → 界面）：本窗口为执行器，
        # UI 线程 150ms 排水（AIWorker 后台线程不直接碰控件）----
        self._init_ui_action_bus()
        # 天空动作执行总线（模型协商后 → 主窗口 UI 线程落地，150ms 排水）
        self._init_sky_action_bus()

        # ---- Tab 焦点链放到构造最末：右栏「设备/扫频/调制识别」等节与
        # 底坞都在 _build_central_widget 里创建，布局恢复还可能重排右栏节；
        # 早于这些步骤串链，锚点会指向错误位置（P1-37）。----
        self._setup_tab_order()

    # ------------------------------------------------------------------
    # 动态 UI（模型 → 界面动作执行器 + 排水）
    # ------------------------------------------------------------------
    def _init_ui_action_bus(self):
        from mbdsdr_ai.ui_actions import get_ui_bus
        bus = get_ui_bus()
        bus.executor = self._execute_ui_action
        self._ui_bus = bus
        self._ui_bus_timer = QTimer(self)
        self._ui_bus_timer.setInterval(150)
        self._ui_bus_timer.timeout.connect(bus.drain)
        self._ui_bus_timer.start()

    def _execute_ui_action(self, action: dict) -> dict:
        """执行一条界面动作并返回结果（含逆操作，供撤销栈）。

        动词：show_panel/hide_panel（面板 id → 面板菜单勾选）、
        select_tab/focus_panel（面板 id → 左栏页签切前）、
        set_layout_ratio（"左:中:右" → 三栏 splitter 按比分配）。
        未知目标 → 诚实 ERROR（不假装界面变了）。
        """
        verb = str(action.get("verb", ""))
        target = str(action.get("target", ""))
        if verb in ("show_panel", "hide_panel"):
            act = (self._panel_actions or {}).get(target)
            if act is None:
                return {"ok": False, "status": "ERROR",
                        "reason": f"未知面板 id {target!r}（见 panel_registry）"}
            want = verb == "show_panel"
            if act.isChecked() == want:
                return {"ok": True, "status": "NOOP",
                        "inverse": {"verb": "hide_panel" if want else "show_panel",
                                    "target": target}}
            act.setChecked(want)   # 经 _toggle_panel 同路径（不删控件）
            return {"ok": True, "status": "DONE",
                    "inverse": {"verb": "hide_panel" if want else "show_panel",
                                "target": target}}
        if verb in ("select_tab", "focus_panel"):
            tab = getattr(self, "left_tab", None)
            if tab is None:
                return {"ok": False, "status": "ERROR", "reason": "无左栏页签"}
            prev = tab.currentIndex()
            for i in range(tab.count()):
                if tab.tabBar().tabData(i) == target:
                    tab.setCurrentIndex(i)
                    return {"ok": True, "status": "DONE",
                            "inverse": {"verb": "select_tab",
                                        "target": tab.tabBar().tabData(prev)
                                        if prev >= 0 else target}}
            return {"ok": False, "status": "ERROR",
                    "reason": f"页签不含面板 id {target!r}"}
        if verb == "set_layout_ratio":
            sp = getattr(self, "_main_splitter", None)
            if sp is None:
                return {"ok": False, "status": "ERROR",
                        "reason": "三栏 splitter 未就绪"}
            # 与 UiActionBus.validate 共用一份解析（A3）：执行器是公开入口，
            # 未来新增调用方可能直连；旧实现自己 int() 拆分，'0:0:0' 会在
            # sum(parts) 处除零。
            from mbdsdr_ai.ui_actions import parse_layout_ratio
            parts = parse_layout_ratio(action.get("value"))
            if parts is None:
                return {"ok": False, "status": "PARAM_ERROR",
                        "reason": ("set_layout_ratio 需要 value='左:中:右' "
                                   "三个非负整数且不全为 0（如 '2:2:1'）")}
            total_parts = sum(parts)
            old_sizes = list(sp.sizes())
            total = max(1, sum(old_sizes))
            sp.setSizes([total * p // total_parts for p in parts])
            inv_total = max(1, sum(old_sizes))
            return {"ok": True, "status": "DONE",
                    "inverse": {"verb": "set_layout_ratio",
                                "value": ":".join(str(s) for s in old_sizes),
                                "_abs_sizes": True}}
        return {"ok": False, "status": "ERROR",
                "reason": f"执行器不支持动词 {verb!r}"}

    # ------------------------------------------------------------------
    # 天空动作总线：模型协商结束后 → UI 线程落地
    # ------------------------------------------------------------------
    def _init_sky_action_bus(self):
        from mbdsdr_ai.gimbal_follow import GimbalFollowLimiter, PointingErrorRecorder
        from mbdsdr_ai.sky_actions import get_sky_bus
        bus = get_sky_bus()
        bus.executor = self._execute_sky_action
        self._sky_bus = bus
        self._sky_bus_timer = QTimer(self)
        self._sky_bus_timer.setInterval(150)
        self._sky_bus_timer.timeout.connect(bus.drain)
        self._sky_bus_timer.start()
        # 云台跟随整形器：死区 + 最小间隔 + 速率上限，避免指令风暴
        self._gimbal_limiter = GimbalFollowLimiter()
        # 过境全过程指向误差：指令角 vs 卫星真角（可选姿态回读角）
        self._gimbal_error = PointingErrorRecorder()
        self._gimbal_cycle_seq = 0
        self._last_gimbal_cycle: Optional[Dict] = None
        # 云台指令后台任务：GUI 线程只投递/收结果，不阻塞等回包
        self._gimbal_task_thread: Optional[threading.Thread] = None
        self._gimbal_task: Optional[Dict] = None
        self._gimbal_pending_notified = False
        self._init_satellite_reception()

    def _sky_selected_name(self) -> str:
        sv = getattr(self, "sky_view", None)
        info = getattr(sv, "_selected_info", None) if sv is not None else None
        return str((info or {}).get("title") or "")

    def _sky_action_context(self, action: str):
        """取天空视图的真实目标上下文（拿不到的字段如实留空）。"""
        sv = getattr(self, "sky_view", None)
        if sv is None or not hasattr(sv, "sky_action_context"):
            return None
        try:
            return sv.sky_action_context(action)
        except Exception:
            return None

    def _execute_sky_action(self, action: dict) -> dict:
        """执行模型协商后提交的天空动作（目标必须与当前选中一致）。"""
        kind = str(action.get("action", ""))
        if kind == "look_at":
            # 视图动作不需要卫星，也不下发硬件：先于目标一致性门处理。
            from mbdsdr_ai.sky_actions import apply_look_at
            return apply_look_at(getattr(self, "sky_view", None), action)
        satellite = str(action.get("satellite", "")).strip()
        current = self._sky_selected_name()
        if not current:
            return {"ok": False, "status": "UNAVAILABLE",
                    "reason": "天空视图当前没有选中卫星，动作未执行"}
        if satellite and satellite != current:
            return {"ok": False, "status": "TARGET_MISMATCH",
                    "reason": f"当前选中的是 {current}，不是 {satellite}；"
                              "请重新选择目标后再发起"}
        sv = getattr(self, "sky_view", None)
        res = None
        if sv is not None and hasattr(sv, "_compute_tune"):
            try:
                res = sv._compute_tune()
            except Exception:
                res = None

        if kind == "tune":
            if res is None:
                return {"ok": False, "status": "UNAVAILABLE",
                        "reason": "缺少实时轨道/链路数据，无法计算多普勒调谐"}
            self._on_sky_tune_satellite({
                "name": str(res.get("satellite") or current),
                "tuned_freq_hz": float(res.get("tuned_freq_hz", 0.0)),
                "doppler_shift_hz": float(res.get("doppler_shift_hz", 0.0)),
                "mode": res.get("mode", "NFM"),
            })
            return {"ok": True, "status": "DONE", "satellite": current}

        if kind == "receive":
            on = bool(action.get("on", True))
            if not on:
                result = self._stop_satellite_reception("agent_stop")
                return self._sky_receive_agent_result(current, result)
            base_hz = float(action.get("frequency_hz") or 0.0)
            if base_hz <= 0 and res is not None:
                base_hz = float(res.get("base_freq_hz", 0.0))
            if base_hz <= 0:
                return {"ok": False, "status": "UNAVAILABLE",
                        "reason": "未知下行频点，无法开始接收任务"}
            result = self._start_satellite_reception(
                current, base_hz,
                link_mode=str(action.get("link_mode") or ""),
                follow_gimbal=bool(action.get("follow_gimbal", False)),
                record=bool(action.get("record", True)),
                decode=bool(action.get("decode", True)))
            return self._sky_receive_agent_result(current, result)

        if kind == "track":
            on = bool(action.get("on", True))
            if on:
                base_hz = float(action.get("frequency_hz") or 0.0)
                if base_hz <= 0 and res is not None:
                    base_hz = float(res.get("base_freq_hz", 0.0))
                if base_hz <= 0:
                    return {"ok": False, "status": "UNAVAILABLE",
                            "reason": "未知下行频点，无法进入闭环跟踪"}
            else:
                base_hz = 0.0
            self._on_sky_track_toggled(on, current, base_hz)
            active = self._sat_tracking
            if on and not active:
                return {"ok": False, "status": "REFUSED",
                        "reason": "跟踪未能启动（缺观测站/选星失败/缺依赖），"
                                  "按钮已复位"}
            return {"ok": True, "status": "DONE", "satellite": current}

        if kind == "gimbal_follow":
            on = bool(action.get("on", True))
            self._on_sky_gimbal_follow_toggled(on)
            if on and not self._gimbal_follow:
                return {"ok": False, "status": "REFUSED",
                        "reason": "云台跟随未启动（无可用后端或未先开始跟踪）"}
            return {"ok": True, "status": "DONE", "satellite": current}

        return {"ok": False, "status": "ERROR",
                "reason": f"执行器不支持天空动作 {kind!r}"}

    # ------------------------------------------------------------------
    # 卫星接收任务：状态机串现有跟踪/云台/录音/解码入口
    # ------------------------------------------------------------------
    def _init_satellite_reception(self):
        if self._sat_reception is not None:
            return self._sat_reception
        try:
            from desktop.satellite_reception import SatelliteReceptionController
        except ImportError:
            from satellite_reception import SatelliteReceptionController
        self._sat_reception = SatelliteReceptionController(
            start_tracking=self._reception_start_tracking,
            stop_tracking=self._reception_stop_tracking,
            start_gimbal=self._reception_start_gimbal,
            stop_gimbal=self._reception_stop_gimbal,
            start_recording=self._reception_start_recording,
            stop_recording=self._reception_stop_recording,
            start_live_decode=self._reception_start_live_decode,
            stop_live_decode=self._reception_stop_live_decode,
            decode_iq=self._reception_decode_iq,
            status=lambda msg: self.statusBar().showMessage(msg, MSG_NORMAL),
        )
        return self._sat_reception

    def _reception_start_tracking(self, satellite, downlink_hz):
        self._start_satellite_tracking(satellite, downlink_hz)
        return self._sat_tracking

    def _reception_stop_tracking(self):
        self._stop_satellite_tracking()

    def _reception_start_gimbal(self):
        self._on_sky_gimbal_follow_toggled(True)
        return self._gimbal_follow

    def _reception_stop_gimbal(self):
        self._on_sky_gimbal_follow_toggled(False)

    def _reception_start_recording(self):
        self._apply_recording(True)
        return self._recording

    def _reception_stop_recording(self):
        self._apply_recording(False)
        path = self._record_file_path
        segments = list(getattr(self, "_record_segments", None) or [])
        # Automatic decoding must not silently process only the first/last
        # file after a mid-pass sample-rate change.  Return the full truth to
        # the reception state machine; it refuses multi-segment recordings.
        info = {
            "path": path,
            "segments": len(segments),
            "complete": None,
            "sidecar": None,
            "sample_rate_hz": 0.0,
            "sidecar_error": "",
        }
        if len(segments) == 1:
            seg = segments[0]
            info.update({
                "path": seg.get("path") or path,
                "complete": seg.get("complete") is True,
                "sidecar": seg.get("sidecar"),
                "sample_rate_hz": seg.get("sample_rate") or 0.0,
                "sidecar_error": seg.get("sidecar_error") or "",
            })
            sidecar = info["sidecar"]
            if sidecar and not info["sidecar_error"]:
                try:
                    with open(sidecar, "r", encoding="utf-8") as fh:
                        meta = json.load(fh)
                    disk_rate = float(meta.get(
                        "sample_rate", meta.get("sample_rate_hz")))
                    if not math.isfinite(disk_rate) or disk_rate <= 0:
                        raise ValueError("sidecar sample_rate 非正数")
                    memory_rate = float(info["sample_rate_hz"] or 0.0)
                    if (memory_rate > 0 and abs(disk_rate - memory_rate)
                            > max(1.0, memory_rate * 1e-6)):
                        info["sidecar_error"] = (
                            "sidecar 与录音内存采样率不一致，拒绝自动解码")
                    else:
                        info["sample_rate_hz"] = disk_rate
                    if meta.get("complete") is False:
                        info["complete"] = False
                except Exception as exc:  # noqa: BLE001 - 元数据不可信即拒绝
                    info["sidecar_error"] = (
                        f"读取录音 sidecar 失败: {type(exc).__name__}: {exc}")
        return info

    def _reception_panel(self):
        panel = getattr(self, "digital_sat_image_panel", None)
        dock = getattr(self, "sat_image_dock", None)
        if dock is not None:
            try:
                dock.show()
                dock.raise_()
            except Exception:
                pass
        return panel

    def _reception_start_live_decode(self):
        panel = self._reception_panel()
        if panel is None:
            return False
        panel.select_satellite(self._sat_reception.satellite)
        panel.set_sdr_connected(True)
        panel.start_decode()
        return bool(getattr(panel, "_running", False))

    def _reception_stop_live_decode(self):
        panel = self._reception_panel()
        if panel is not None and getattr(panel, "_running", False):
            panel.stop_decode()

    def _reception_decode_iq(self, path, mode="lrpt", satellite="",
                             sample_rate_hz=0.0, demod="", offset_hz=None):
        panel = self._reception_panel()
        if panel is None or not path or not os.path.isfile(path):
            return False
        try:
            rate = float(sample_rate_hz)
        except (TypeError, ValueError):
            rate = 0.0
        if not math.isfinite(rate) or rate <= 0:
            logger.warning("拒绝按未知采样率自动解码: %s", path)
            return False
        mode = str(mode or "").lower()
        if mode == "lrpt":
            if not panel.select_satellite(satellite or "METEOR M2"):
                return False
            return bool(panel.decode_iq_file(path, sample_rate_hz=rate))
        if mode == "apt":
            if not panel.select_satellite(satellite):
                return False
            return bool(panel.decode_apt_iq_file(
                path, sample_rate_hz=rate, satellite=satellite))
        if mode == "sstv":
            # 调制必须由链路显式声明；面板/解码器会再次校验，缺参不提交。
            return bool(panel.decode_sstv_iq_file(
                path, sample_rate_hz=rate, demod=demod,
                offset_hz=offset_hz))
        return False

    def _resolve_reception_link(self, satellite, link_mode=""):
        from mbdsdr_ai.sat_links import find_tuning_options, link_mode_aliases
        found = find_tuning_options(satellite)
        if not found:
            return None, [], f"{satellite} 没有公开下行档案，不猜频率", "downlink_unavailable"
        choices = list(found.get("downlinks") or [])
        if link_mode:
            wanted = str(link_mode).strip().lower()
            for link in choices:
                if wanted in link_mode_aliases(link):
                    return link, choices, "", ""
            return None, choices, (f"链路模式 {link_mode!r} 不存在；可选："
                                   + ", ".join(str(x.get("mode")) for x in choices)), \
                "downlink_unavailable"
        if len(choices) == 1:
            return choices[0], choices, "", ""
        return None, choices, ("该卫星有多个公开下行，必须先选择 link_mode："
                               + ", ".join(str(x.get("mode")) for x in choices)), \
            "downlink_unavailable"

    def _sky_receive_agent_result(self, current: str, result: dict) -> dict:
        """Keep recording/decode limitations visible to Agent and UI.

        ``decode_status`` describes whether a decoder was started, never
        whether an image was decoded.  Dropping warnings here previously made
        a cf32 recording look like a completed receive/decode task.
        """
        warnings = [str(item) for item in (result.get("warnings") or []) if item]
        recording_path = result.get("recording_path")
        payload = {
            "ok": bool(result.get("ok")),
            "status": result.get("status", "ERROR"),
            "satellite": current,
            "reason": result.get("reason", ""),
            "code": result.get("code", ""),
            "warnings": warnings,
            "errors": list(result.get("errors") or []),
            "decode_status": result.get("decode_status", "not_requested"),
            "decode_submitted": bool(result.get("decode_submitted", False)),
        }
        if recording_path:
            payload["recording_path"] = str(recording_path)
        return payload

    def _start_satellite_reception(self, satellite, downlink_hz, *,
                                   link_mode="", follow_gimbal=False,
                                   record=True, decode=True):
        controller = self._init_satellite_reception()
        if controller.active:
            return {"ok": False, "status": "REFUSED", "code": "already_active",
                    "reason": f"已在接收 {controller.satellite}"}
        if record and self._active_sdr_backend is None:
            return {"ok": False, "status": "REFUSED", "code": "no_sdr",
                    "reason": "未连接真实 SDR，拒绝开始接收任务"}
        link, choices, error, error_code = self._resolve_reception_link(satellite, link_mode)
        if error:
            return {"ok": False, "status": "REFUSED", "code": error_code,
                    "reason": error, "choices": choices}
        from mbdsdr_ai.sat_links import carrier_offset_hz
        try:
            frequency = float(link.get("freq_hz") or downlink_hz or 0.0)
        except (TypeError, ValueError):
            frequency = 0.0
        if frequency <= 0:
            return {"ok": False, "status": "REFUSED", "code": "no_downlink",
                    "reason": "缺少有效下行频率"}
        mode = str(link.get("mode") or "").lower()
        if mode.startswith("qo100") or str(link.get("profile", "")).startswith("qo_100_"):
            return {"ok": False, "status": "REFUSED",
                    "code": "carrier_parameters_required",
                    "reason": "QO-100 中心频率不是唯一载波；先确定实际载波频率/符号率/FEC/MODCOD"}
        result = controller.start(
            satellite, frequency, follow_gimbal=bool(follow_gimbal),
            record=bool(record), decode_mode=mode if decode else "",
            decode_demod=str(link.get("demod") or ""),
            # BFO 只认目录里**某条链路**的声明（转发器属性，不是全局设置）；
            # 没声明就是 None，控制器会如实拒绝 SSB-SSTV 自动解码，不猜 0 Hz。
            decode_offset_hz=carrier_offset_hz(link))
        self._sat_reception_last_result = result
        self._sync_sky_receive_btn(controller.active)
        if not result.get("ok"):
            result["status"] = "REFUSED"
            result["reason"] = result.get("message") or "接收任务启动失败"
        else:
            result["status"] = "DONE"
        self._show_reception_warnings(result)
        return result

    def _show_reception_warnings(self, result: dict) -> None:
        warnings = [str(item) for item in (result.get("warnings") or []) if item]
        recording_path = result.get("recording_path")
        for warning in warnings:
            display = warning
            if recording_path and "尚未自动解码" in warning and str(recording_path) not in warning:
                display = f"{warning}：{recording_path}"
            try:
                self.statusBar().showMessage(display, MSG_IMPORTANT)
            except Exception:
                pass
        if recording_path and not warnings:
            try:
                self.statusBar().showMessage(
                    f"录音已保存：{recording_path}", MSG_IMPORTANT)
            except Exception:
                pass

    def _stop_satellite_reception(self, reason="user_stop"):
        controller = self._sat_reception
        if controller is None or not controller.active:
            self._sync_sky_receive_btn(False)
            return {"ok": False, "status": "IDLE", "code": "not_active"}
        result = controller.stop(reason)
        self._sat_reception_last_result = result
        self._sync_sky_receive_btn(False)
        result["status"] = "DONE" if result.get("ok") else "ERROR"
        self._show_reception_warnings(result)
        return result

    def _sync_sky_receive_btn(self, on):
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_receive_checked"):
            sv.set_receive_checked(on)

    def _on_sky_receive_requested(self, on: bool):
        if not on:
            self._stop_satellite_reception("user_stop")
            return
        ctx = self._sky_action_context("receive")
        if ctx is None:
            self.statusBar().showMessage(
                "无法开始接收：缺少卫星、观测地点或链路数据；先在天空图选一颗卫星，并设置观测地点", MSG_NORMAL)
            self._sync_sky_receive_btn(False)
            return
        self._request_sky_action("receive", ctx)

    # ------------------------------------------------------------------
    # 天空按钮 → agent 能力协商（按钮不再直连硬件）
    # ------------------------------------------------------------------
    def _on_sky_tune_requested(self, info: dict):
        """「调到该星」→ 交给 agent 协商后执行，AI 不可用则诚实拒绝。"""
        ctx = self._sky_action_context("tune")
        if ctx is None:
            self.statusBar().showMessage(
                "无法开始调谐：缺少卫星、观测地点或链路数据；先在天空图选一颗卫星，并设置观测地点", MSG_NORMAL)
            return
        self._request_sky_action("tune", ctx)

    def _on_sky_track_requested(self, on: bool, sat_name: str,
                                downlink_hz: float):
        """「跟踪」→ 开始先协商；停止直接停环（停止不需要问硬件）。"""
        if not on:
            self._on_sky_track_toggled(False, sat_name, 0.0)
            return
        ctx = self._sky_action_context("track")
        if ctx is None:
            self.statusBar().showMessage(
                "无法开始跟踪：缺少卫星、观测地点或链路数据；先在天空图选一颗卫星，并设置观测地点", MSG_NORMAL)
            self._sync_sky_track_btn(False)
            return
        self._request_sky_action("track", ctx)

    def _on_sky_gimbal_follow_requested(self, on: bool):
        """「云台跟随」→ 开始先协商；解锁直接停（无需问硬件）。"""
        if not on:
            self._on_sky_gimbal_follow_toggled(False)
            return
        ctx = self._sky_action_context("gimbal_follow")
        if ctx is None:
            self.statusBar().showMessage(
                "无法开始云台跟随：缺少卫星或观测地点；先在天空图选一颗卫星，并设置观测地点", MSG_NORMAL)
            self._sync_sky_gimbal_btn(False)
            return
        blocked = self._tle_gimbal_block_reason()
        if blocked:
            self.statusBar().showMessage(
                f"云台已禁用：{blocked}", MSG_NORMAL)
            self._sync_sky_gimbal_btn(False)
            return
        self._request_sky_action("gimbal_follow", ctx)

    def _request_sky_action(self, action: str, context: dict) -> bool:
        """把动作上下文交给 AI 会话（模型据此决定探测/询问/执行）。"""
        panel = getattr(self, "ai_panel", None)
        if panel is None or not hasattr(panel, "request_sky_action"):
            self.statusBar().showMessage(
                "AI 对话面板不可用，天空动作未执行（不退回直连硬件）", MSG_NORMAL)
            self._reset_sky_pending_ui(action)
            return False
        ok = bool(panel.request_sky_action(context))
        if not ok:
            self._reset_sky_pending_ui(action)
            name = {"track": "跟踪", "gimbal_follow": "云台跟随",
                    "receive": "接收任务"}.get(action, "天空动作")
            text = (
                f"{name}未启动：AI 没有接受这次请求"
                "（可能未配置 API Key、正忙或需要先确认硬件）。"
                "下一步：打开右侧「AI」面板查看原因后重试，"
                "或在天空页手动操作。")
            self.statusBar().showMessage(text, MSG_IMPORTANT)
            if getattr(self, "_app_mode", "ide") == "planetarium":
                self._on_planetarium_ai_reply(text)
        return ok

    def _reset_sky_pending_ui(self, action: str) -> None:
        """协商未执行时把按钮回弹到真实状态（不残留假勾选）。"""
        if action == "track":
            if not self._sat_tracking:
                self._sync_sky_track_btn(False)
        elif action == "gimbal_follow":
            if not self._gimbal_follow:
                self._sync_sky_gimbal_btn(False)
        elif action == "receive":
            controller = getattr(self, "_sat_reception", None)
            if controller is None or not controller.active:
                self._sync_sky_receive_btn(False)

    def _on_sky_action_resolved(self, action: str, satellite: str,
                                requested: bool) -> None:
        """一轮协商结束：按钮勾选与真实硬件状态对齐。"""
        if action == "track":
            active = self._sat_tracking
            self._sync_sky_track_btn(active)
            if not active:
                self.statusBar().showMessage(
                    "AI 本轮尚未执行跟踪（可能在确认硬件，详见对话）", MSG_IMPORTANT)
        elif action == "gimbal_follow":
            self._sync_sky_gimbal_btn(self._gimbal_follow)
            if not self._gimbal_follow:
                self.statusBar().showMessage(
                    "AI 本轮尚未启动云台跟随（可能在确认硬件，详见对话）",
                    MSG_IMPORTANT)
        elif action == "receive":
            controller = getattr(self, "_sat_reception", None)
            active = controller is not None and controller.active
            self._sync_sky_receive_btn(active)
            if not active:
                self.statusBar().showMessage(
                    "AI 本轮尚未启动接收任务（可能在确认硬件/下行，详见对话）",
                    MSG_IMPORTANT)

    # ------------------------------------------------------------------
    # 双形态壳层：IDE 形态 / 星象仪形态
    #
    # 切换 = QStackedWidget 换页 + sky_view 换父。对象身份不变、信号零重接。
    # 不用第二窗口（状态双份、焦点分裂）；不用自由浮窗（用户已否决，见
    # dock_layout_manager 弃用史）。与 DockLayoutManager 的"布局预设"正交：
    # 预设管栏内面板编排，形态管顶层 IDE↔星象仪。
    # ------------------------------------------------------------------
    def _build_mode_shell(self) -> None:
        """把已构建的 IDE root 包进顶层形态栈，并建空星象仪容器页。"""
        root = self.centralWidget()
        self._mode_stack = QStackedWidget()
        self._mode_stack.addWidget(root)
        self._planetarium_page = self._build_planetarium_page()
        self._mode_stack.addWidget(self._planetarium_page)
        self.setCentralWidget(self._mode_stack)
        # 冷启动初始形态来自设置项 app_mode_default（默认 ide；未配置/坏值/
        # 读异常一律 ide——旧行为不变）。真正的换页在下面走既有入口。
        self._app_mode = self._read_app_mode_default()
        self._sky_restore_info: Optional[dict] = None
        # IDE 形态下的「星象仪沉浸」：收起中/右两栏与左页签条，让天空铺满
        # 应用窗口。它是**布局状态**，不改窗口的 fullscreen 标志——窗口全屏
        # 只归 F11 / 菜单，两者语义互不冒充。
        self._sky_immersive = False
        self._sky_immersive_sizes: Optional[list] = None
        # 星象仪独立形态的沉浸（收浮层条/频谱槽）。与 _sky_immersive 同语义，
        # 同样不动窗口 fullscreen。
        self._planetarium_immersive = False
        # 独立天空窗（懒建）：进星象仪时把 _planetarium_page 搬进去真全屏，
        # 主窗口留在 IDE——见 _PlanetariumWindow 的用户口径。
        self._planetarium_window: Optional[_PlanetariumWindow] = None
        self._planetarium_window_layout = None
        # 初始标志位不是切换本身：_enter_planetarium 以 _app_mode=="planetarium"
        # 判「已在形态内」并直接返回，所以首次进入必须先回到 ide，再走既有
        # set_app_mode（它负责换页/换父/写 app_mode）。默认 ide 时下方是空操作。
        if self._app_mode == "planetarium":
            self._app_mode = "ide"
            self.set_app_mode("planetarium")

    def _build_planetarium_page(self) -> QWidget:
        """星象仪容器页：天空铺满 + 底部瀑布 + 天空右上角形态浮层。

        AI 命令栏（IDE 中栏已有那颗胶囊）进形态时 reparent 到天空槽上，
        回复经 ai_panel.reply_received 打到 _planetarium_ai_card 覆盖卡。
        全程复用既有部件与同一 agent 实例——对话历史跨形态连续。
        """
        page = QWidget()
        page.setObjectName("planetariumPage")
        hbox = QHBoxLayout(page)
        hbox.setContentsMargins(0, 0, 0, 0)
        hbox.setSpacing(0)

        # 左列：天空（铺满）+ 瀑布（底部，进形态后 reparent self.spectrum）
        left_col = QWidget()
        col_lay = QVBoxLayout(left_col)
        col_lay.setContentsMargins(0, 0, 0, 0)
        col_lay.setSpacing(0)
        self._planetarium_sky_slot = QWidget()
        self._planetarium_sky_slot.setObjectName("planetariumSkySlot")
        slot_lay = QVBoxLayout(self._planetarium_sky_slot)
        slot_lay.setContentsMargins(0, 0, 0, 0)
        slot_lay.setSpacing(0)
        self._planetarium_sky_layout = slot_lay
        col_lay.addWidget(self._planetarium_sky_slot, stretch=1)

        self._planetarium_waterfall_slot = QWidget()
        self._planetarium_waterfall_slot.setObjectName(
            "planetariumWaterfallSlot")
        wf_lay = QVBoxLayout(self._planetarium_waterfall_slot)
        wf_lay.setContentsMargins(0, 0, 0, 0)
        wf_lay.setSpacing(0)
        self._planetarium_waterfall_layout = wf_lay
        self._planetarium_waterfall_slot.setFixedHeight(180)
        self._planetarium_waterfall_slot.hide()
        col_lay.addWidget(self._planetarium_waterfall_slot)

        hbox.addWidget(left_col, stretch=1)

        # 形态浮层：浮在天空视图右上角，不参与布局。占一条 132px 的窄条会
        # 永久吃掉 96px 天空宽度（764→668，面积 -12.6%），浮层只遮右上角一隅。
        strip = QFrame(self.sky_view)
        strip.setObjectName("planetariumStrip")
        # 宽度走令牌 152px（内容外边距 6×2 + 按钮 sizeHint 136 + 边框 2，
        # 留 2px 余量）；collapse_strip(36) 会把「退出星象仪」裁掉右缘。
        strip.setFixedWidth(tokens().SIZE["planetarium_strip_w"])
        strip.setAttribute(Qt.WA_StyledBackground, True)
        strip_lay = QVBoxLayout(strip)
        strip_lay.setContentsMargins(6, 6, 6, 6)
        strip_lay.setSpacing(4)
        # 链路状态：星象仪是全屏独立窗，主窗口那行「状态: …」根本看不见。
        # SDR 掉线时星空照转（星历是离线的），人却以为还在收信号——这里
        # 只读地写一句真话；连接入口仍在主界面，不在这块浮层上造第二个。
        link_label = QLabel("", strip)
        link_label.setObjectName("planetariumLink")
        link_label.setAlignment(Qt.AlignCenter)
        link_label.setWordWrap(False)
        link_label.setStyleSheet(
            "QLabel#planetariumLink { background: transparent; color: "
            + self._tok('gray_100', '#D9D9D9') + "; font-size: " + qss_font_size(8.5) + "; }")
        strip_lay.addWidget(link_label, 0, Qt.AlignHCenter)
        self._planetarium_link_label = link_label
        # 录音指示：只读 _recording/_record_seconds，不自起计时
        rec_indicator = QLabel("")
        rec_indicator.setObjectName("planetariumRecIndicator")
        rec_indicator.setAlignment(Qt.AlignCenter)
        rec_indicator.setWordWrap(True)
        rec_indicator.setStyleSheet(
            f"QLabel#planetariumRecIndicator {{ color: "
            f"{self._tok('danger', '#E5484D')}; font-size: {qss_font_size(9)}; }}")
        rec_indicator.setVisible(False)
        strip_lay.addWidget(rec_indicator, 0, Qt.AlignHCenter)
        # 图层矩阵：对齐原型 skyToolbar 的按钮集合（轨道/标签/大气/地景/
        # 方位网格/赤纬网格/卫星层/夜视）。原型那颗「银河」不给——仓库里
        # 没有银河亮度/尘埃带数据，按钮点了也没东西可看，宁缺不假。
        # 动作按钮（时间/全屏/频谱/退出）：深底浅字，与图层矩阵同一套语言
        _act_css = (
            "QPushButton { background-color: rgba(255,255,255,0.07);"
            " color: #DCE4EF; border: 1px solid rgba(255,255,255,0.14);"
            " border-radius: 7px; padding: 5px 8px; }"
            "QPushButton:hover { background-color: rgba(255,255,255,0.15); }"
            "QPushButton:checked { background-color: rgba(255,255,255,0.22);"
            " color: #FFFFFF; }")
        # 图层矩阵收进「▦ 图层」浮层——Stellarium 的左右竖条也是「一颗
        # 图标 → 展开具体选项」。11 个开关平铺在 152px 窄条里会堆成四行
        # 方块，和下面一串动作按钮挤成一坨，谁也找不着。
        self._layer_popover = QFrame(self.sky_view)
        self._layer_popover.setObjectName("planetariumLayerPopover")
        self._layer_popover.setStyleSheet(
            "QFrame#planetariumLayerPopover {"
            " background-color: rgba(18,19,22,0.94);"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            " border-radius: 10px; }")
        _pop_lay = QVBoxLayout(self._layer_popover)
        _pop_lay.setContentsMargins(8, 8, 8, 8)
        _pop_lay.setSpacing(6)
        _pop_title = QLabel("图层", self._layer_popover)
        _pop_title.setStyleSheet(
            "background: transparent; color: rgba(220,228,239,0.72);"
            f" font-size: {qss_font_size(9)};")
        _pop_lay.addWidget(_pop_title)
        self._layer_popover.hide()

        grid_host = QWidget(self._layer_popover)
        grid_host.setObjectName("planetariumLayerGrid")
        grid_host.setStyleSheet("background: transparent;")
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        # 开关语义用"亮=开 / 暗=关"，不用整块填色：12 颗里绝大多数默认
        # 开启，全填成蓝会在夜空右上角糊一块蓝色砖头。关闭态把图标压到
        # 30% 不透明度，一眼就能看出哪些层被关掉了。
        _btn_css = (
            "QPushButton { background-color: transparent;"
            " color: rgba(210,220,235,0.30);"
            " border: 1px solid transparent; border-radius: 6px;"
            " font-size: 13px; }"
            "QPushButton:hover { background-color: rgba(255,255,255,0.08); }"
            "QPushButton:checked { background-color: rgba(255,255,255,0.075);"
            " color: #EAF1FA; border-color: rgba(255,255,255,0.16); }")
        self._layer_btns: dict = {}
        _layer_btns = (
            ("orbits", "⟳", "轨道", "轨道线：卫星未来 10 分钟轨迹"),
            ("labels", "A", "星名", "天体标签（星名 / 座名 / 卫星名）"),
            ("constellations", "✧", "星座", "星座连线与座名"),
            ("dso", "◍", "深空", "深空天体（星云 / 星团 / 星系）符号"),
            ("milkyway", "MW", "银河", "Axel Mellinger 全天银河全景（默认关闭，需署名）"),
            ("atmosphere", "≈", "大气", "大气与地平辉光"),
            ("landscape", "▽", "地景", "地景剪影（固定在地平系，不随时间转）"),
            ("azgrid", "◎", "方位网", "方位网格（等方位射线 + 等高圈）"),
            ("eqgrid", "≡", "赤道网", "赤道网格（时圈 + 赤纬圈）"),
            ("sats", "✦", "卫星", "卫星层"),
            ("hud", "⊞", "叠层", "视场角与操作提示叠层"),
            ("night", "", "夜视", "夜视模式（整屏红光，保暗适应）"),
        )
        try:
            _layer_state = self.sky_view.layer_state()
        except AttributeError:
            _layer_state = {}
        for i, (key, glyph, label, tip) in enumerate(_layer_btns):
            lb = QPushButton(f"{glyph} {label}".strip(), grid_host)
            lb.setObjectName(f"planetariumLayer_{key}")
            lb.setCheckable(True)
            lb.setChecked(bool(_layer_state.get(key, False)))
            lb.setToolTip(tip)
            lb.setFixedSize(84, 26)
            lb.setStyleSheet(_btn_css + "QPushButton { padding: 0; }")
            lb.clicked.connect(lambda _=False, k=key: self._on_layer_btn(k))
            if len(_layer_btns) % 2 and i == len(_layer_btns) - 1:
                # 奇数项时最后一项跨两列居中，偶数项按两列排满。
                grid.addWidget(lb, i // 2, 0, 1, 2)
            else:
                grid.addWidget(lb, i // 2, i % 2)
            self._layer_btns[key] = lb
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        _pop_lay.addWidget(grid_host)
        self._dso_profile_btn = QPushButton(
            "深空目录：117 · 点击切完整", self._layer_popover)
        self._dso_profile_btn.setObjectName("planetariumDsoProfile")
        self._dso_profile_btn.setToolTip(
            "切换深空数据目录：默认 117 条 Messier/亮 NGC；"
            "完整 11,608 条 NGC/IC 按 FOV、星等、角径 LOD 绘制")
        self._dso_profile_btn.setMinimumHeight(24)
        self._dso_profile_btn.setStyleSheet(
            "QPushButton { background: transparent; color: rgba(200,210,225,0.72);"
            " border: 1px solid rgba(255,255,255,0.10); border-radius: 6px;"
            " font-size: " + qss_font_size(8.5) + "; padding: 2px 6px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.08); }")
        self._dso_profile_btn.clicked.connect(self._on_dso_profile_btn)
        _pop_lay.addWidget(self._dso_profile_btn)
        # 极限星等：**只读**。给数字是为了让"今晚能看多暗"有依据，
        # 不是为了给一个旋钮——detail_gain 是渲染近似，做旋钮就像在调口径。
        self._limit_mag_label = QLabel("极限星等：—", self._layer_popover)
        self._limit_mag_label.setObjectName("planetariumLimitMag")
        self._limit_mag_label.setWordWrap(True)
        self._limit_mag_label.setStyleSheet(
            "background: transparent; color: rgba(200,210,225,0.62);"
            " font-size: " + qss_font_size(8.5) + "; padding-top: 2px;")
        self._limit_mag_label.setToolTip(
            "当前天顶极限星等（Bortle 光害 + 晨昏压制）。这是渲染近似，"
            "不是望远镜口径增益：换个镜子不会让这个数字变大。")
        _pop_lay.addWidget(self._limit_mag_label)
        # 「▦ 图层」：图层面板的开合（默认收起——天空要干净，选项按需出现）
        self._planetarium_layer_btn = QPushButton("图层", strip)
        self._planetarium_layer_btn.setObjectName("planetariumLayers")
        self._planetarium_layer_btn.setCheckable(True)
        self._planetarium_layer_btn.setToolTip(
            "图层：轨道 / 星名 / 星座 / 深空 / 网格 / 夜视…（点一下展开）")
        self._planetarium_layer_btn.setMinimumHeight(30)
        self._planetarium_layer_btn.setStyleSheet(_act_css)
        self._planetarium_layer_btn.toggled.connect(
            self._set_layer_popover_visible)
        strip_lay.addWidget(self._planetarium_layer_btn, 0, Qt.AlignHCenter)
        # 「📍 地点」：Stellarium LocationDialog 的等价物——搜城市 / 点地图 /
        # 看当前来源。站址唯一写入口仍是主窗 set_observer_site，面板只发意图。
        self._planetarium_location_btn = QPushButton("📍 地点", strip)
        self._planetarium_location_btn.setObjectName("planetariumLocation")
        self._planetarium_location_btn.setToolTip(
            "换观测地点：搜城市 / 地图点选 / 看当前位置来源（不改观测时刻）")
        self._planetarium_location_btn.setMinimumHeight(30)
        self._planetarium_location_btn.setStyleSheet(_act_css)
        self._planetarium_location_btn.clicked.connect(
            self._open_location_panel)
        strip_lay.addWidget(self._planetarium_location_btn, 0,
                            Qt.AlignHCenter)
        # 「投影」：Stellarium ViewDialog 的投影选择。两种形态各自记忆，
        # 切完立刻重绘；FOV 上限跟随投影（透视 120 / 球极 160 / 正射 180）。
        from mbdsdr_ai.celestial_geometry import PROJECTION_INFO, projection_names
        self._planetarium_proj_combo = QComboBox(strip)
        self._planetarium_proj_combo.setObjectName("planetariumProjection")
        self._planetarium_proj_combo.setToolTip(
            "投影方式（切换立刻生效）：透视看窄视场、球极认星座、正射像天球仪、"
            "等距方位量角距")
        for _nm in projection_names():
            _info = PROJECTION_INFO.get(_nm, {})
            self._planetarium_proj_combo.addItem(
                str(_info.get("zh", _nm)), _nm)
            self._planetarium_proj_combo.setItemData(
                self._planetarium_proj_combo.count() - 1,
                str(_info.get("hint", "")), Qt.ToolTipRole)
        self._planetarium_proj_combo.setMinimumHeight(28)
        self._planetarium_proj_combo.setStyleSheet(_act_css)
        self._planetarium_proj_combo.currentIndexChanged.connect(
            self._on_projection_changed)
        strip_lay.addWidget(self._planetarium_proj_combo, 0, Qt.AlignHCenter)
        # 今夜按本机实际今天求暮光终；不同于时间面板里的所选日。
        self._planetarium_tonight_btn = QPushButton("今夜", strip)
        self._planetarium_tonight_btn.setObjectName("planetariumTonight")
        self._sync_tonight_btn()
        self._planetarium_tonight_btn.setMinimumHeight(30)
        self._planetarium_tonight_btn.setStyleSheet(_act_css)
        self._planetarium_tonight_btn.clicked.connect(self._jump_to_tonight)
        strip_lay.addWidget(self._planetarium_tonight_btn, 0, Qt.AlignHCenter)
        # 「观星指数」：把 P1 的「今夜能不能看」抬到画面上，而不是只藏在
        # AI 工具输出里。点一下按当前站址取云量 + 本地月光算一次；视宁度/
        # 透明度单独展示 7Timer 预报，不混进经验指数；缺测就说缺测。
        self._planetarium_index_btn = QPushButton("观星指数 —", strip)
        self._planetarium_index_btn.setObjectName("planetariumStargazingIndex")
        self._planetarium_index_btn.setMinimumHeight(30)
        self._planetarium_index_btn.setStyleSheet(_act_css)
        self._planetarium_index_btn.setToolTip(
            "点一下取本机当前站址的云量、月光与视宁度/透明度预报；"
            "后两项单独展示，不混进综合观星指数。")
        self._planetarium_index_btn.clicked.connect(
            self._refresh_stargazing_index)
        strip_lay.addWidget(self._planetarium_index_btn, 0, Qt.AlignHCenter)
        #: 最近一次指数结果（测试与状态栏复用）与后台线程句柄。
        self._stargazing_last = None
        self._stargazing_worker = None
        # 时间流速（原型第 9 颗 ⏱）：1× → 60× → 600× → 停 → 1×。
        # 直接驱动 new_spacetime 时间引擎，天空按同一份 JD 走；不是另起动画。
        self._planetarium_time_btn = QPushButton("时间流速", strip)
        self._planetarium_time_btn.setObjectName("planetariumTimeRate")
        self._planetarium_time_btn.setToolTip(
            "时间流速：1×不等于实时；直接返回实况：时间→回到现在")
        self._planetarium_time_btn.setMinimumHeight(30)
        self._planetarium_time_btn.setStyleSheet(_act_css)
        self._planetarium_time_btn.clicked.connect(self._cycle_time_rate)
        strip_lay.addWidget(self._planetarium_time_btn, 0, Qt.AlignHCenter)
        self._sync_time_rate_btn()
        # 「🔍 找星」：Stellarium 的 SearchDialog 位置。搜索链路本来就有
        # （卫星 / 恒星 / 行星 / 深空 → 选中后居中出信息卡），只是沉浸态把
        # 输入框收起来了；这颗按钮 + Ctrl+F 把它抬回画面底部。
        self._planetarium_search_btn = QPushButton("🔍 找星", strip)
        self._planetarium_search_btn.setObjectName("planetariumSearch")
        self._planetarium_search_btn.setToolTip(
            "按名字找天体：输入 ISS / Vega / 木星 / M42，回车定位并出信息卡（Ctrl+F）")
        self._planetarium_search_btn.setMinimumHeight(30)
        self._planetarium_search_btn.setStyleSheet(_act_css)
        self._planetarium_search_btn.clicked.connect(self._open_planetarium_search)
        strip_lay.addWidget(self._planetarium_search_btn, 0, Qt.AlignHCenter)
        # 「🕒 时间」：Stellarium DateTimeDialog —— 跳到任意一天，不是只能
        # 顺着时钟等。输入的是本地时间，应用时交给同一个时间引擎。
        self._planetarium_time_jump_btn = QPushButton("🕒 时间", strip)
        self._planetarium_time_jump_btn.setObjectName("planetariumTimeJump")
        self._planetarium_time_jump_btn.setToolTip(
            "跳到任意日期时间看那时的天空（本地时间；观测条件设定，非观测数据）")
        self._planetarium_time_jump_btn.setMinimumHeight(30)
        self._planetarium_time_jump_btn.setStyleSheet(_act_css)
        self._planetarium_time_jump_btn.clicked.connect(self._open_time_machine)
        strip_lay.addWidget(self._planetarium_time_jump_btn, 0, Qt.AlignHCenter)
        # 「存图」：Stellarium 的截图用途——把此刻你看到的天空原样存成
        # PNG，能直接发给别人看。模拟时刻在文件名里带 _sim，事后自己认得出。
        self._planetarium_shot_btn = QPushButton("存图", strip)
        self._planetarium_shot_btn.setObjectName("planetariumShot")
        self._planetarium_shot_btn.setToolTip(
            "把当前天空存成 PNG（图片目录 / MBDSDR；模拟时刻文件名带 _sim）")
        self._planetarium_shot_btn.setMinimumHeight(30)
        self._planetarium_shot_btn.setStyleSheet(_act_css)
        self._planetarium_shot_btn.clicked.connect(self._save_sky_screenshot)
        strip_lay.addWidget(self._planetarium_shot_btn, 0, Qt.AlignHCenter)
        exit_btn = QPushButton("退出星象仪\n(Esc)")
        exit_btn.setObjectName("planetariumExit")
        exit_btn.setToolTip("切回 IDE 形态；按 Esc 同样退出")
        exit_btn.setMinimumHeight(44)
        exit_btn.clicked.connect(lambda: self.set_app_mode("ide"))
        exit_btn.setStyleSheet(_act_css)
        # 星象仪沉浸（对齐 demo 右上角那颗 ⛶）：用户要的是"点一下天空铺满
        # 应用窗口"，不是把整个软件窗口丢进 OS 全屏——后者按 F11 就有。
        # 文案随沉浸状态切换（⛶ 沉浸 / ⊡ 退出沉浸）。
        self._planetarium_fs_btn = QPushButton("⊞ 沉浸")
        self._planetarium_fs_btn.setObjectName("planetariumFullscreen")
        self._planetarium_fs_btn.setToolTip(
            "收起左右栏，让星空铺满窗口（窗口本身仍可移动；窗口全屏按 F11）")
        self._planetarium_fs_btn.setMinimumHeight(36)
        self._planetarium_fs_btn.clicked.connect(self._toggle_sky_immersive)
        self._planetarium_fs_btn.setStyleSheet(_act_css)
        strip_lay.addWidget(self._planetarium_fs_btn, 0, Qt.AlignHCenter)
        # 频谱开合：星象仪是时空主导形态，频谱默认不进来抢 1/5 屏；
        # 但"不默认显示"不等于"拿不到"——想看信号时一颗按钮拉出来。
        wf_btn = QPushButton("频谱")
        wf_btn.setObjectName("planetariumWaterfall")
        wf_btn.setCheckable(True)
        wf_btn.setChecked(bool(getattr(self, "_planetarium_waterfall_on",
                                       False)))
        wf_btn.setToolTip("在底部显示/隐藏频谱瀑布（退出形态不改变设置）")
        wf_btn.setMinimumHeight(32)
        wf_btn.setStyleSheet(_act_css)
        wf_btn.toggled.connect(self.set_planetarium_waterfall)
        strip_lay.addWidget(wf_btn, 0, Qt.AlignHCenter)
        self._planetarium_wf_btn = wf_btn
        strip_lay.addWidget(exit_btn, 0, Qt.AlignHCenter)
        strip_lay.addStretch(1)
        # 无选择器的样式表：objectName 选择器在这块浮层上被主题 polish
        # 冲掉过（外框整块变主题白，在夜空上像贴了一张纸）。无条件规则
        # 直接落在 strip 自身，子按钮各自另有样式表覆盖，互不干扰。
        strip.setStyleSheet(
            "background-color: rgba(14,17,24,0.90);"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            " border-radius: 12px;")
        self._planetarium_strip = strip
        # 页签形态下的常驻全屏按钮：竖排浮层条只属于顶层「星象仪模式」，
        # 在「星象仪模式」页签里它不出现，用户就找不到全屏入口（实指）。
        # 这颗 ⛶ 挂在 sky_view 右下角，两种形态都在。
        fs = QPushButton("⊞", self.sky_view)
        fs.setObjectName("skyFullscreenInline")
        fs.setFixedSize(30, 30)
        fs.setToolTip("收起左右栏，让星空铺满窗口（窗口全屏按 F11）")
        fs.setCursor(Qt.PointingHandCursor)
        fs.clicked.connect(self._toggle_sky_immersive)
        self._sky_fs_btn = fs
        fs.setStyleSheet(
            "QPushButton#skyFullscreenInline {"
            " padding: 0px;"  # 30×30 的方按钮 + 全局 8/18 内边距 = 负内容区，字形被裁光
            " background-color: rgba(14,17,24,0.86);"
            " color: #e6e8ec; border: 1px solid rgba(120,126,140,0.6);"
            " border-radius: 6px; font-size: 14px; }"
            "QPushButton#skyFullscreenInline:hover {"
            " border-color: #7aa2ff; color: #ffffff; }")
        fs.show()
        self._sky_fs_btn = fs
        self._planetarium_rec_indicator = rec_indicator
        strip.installEventFilter(self)
        # 链路状态 1Hz 自检：连接/掉线/降级都发生在主窗口，星象仪里没有别的
        # 通知面；只在形态驻留期间跑，退出就停。
        self._planetarium_link_timer = QTimer(self)
        self._planetarium_link_timer.setInterval(1000)
        self._planetarium_link_timer.timeout.connect(self._sync_planetarium_link)
        # 复用现有 UI 节拍：GNSS/手动站址变化后，今夜入口随之启停。
        self._planetarium_link_timer.timeout.connect(self._sync_tonight_btn)
        self._sync_planetarium_link()
        strip.hide()  # 只在星象仪形态显示；不占布局，天空视图保持满宽

        # AI 回复覆盖卡（天空槽上的半透明卡片；隐藏=无回复，诚实空态不编造）
        card = QFrame(self._planetarium_sky_slot)
        card.setObjectName("planetariumAiCard")
        card.setStyleSheet(
            "QFrame#planetariumAiCard {"
            " background-color: rgba(18,19,22,0.82);"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            f" border-radius: {tokens().RADIUS['card'] if 'card' in tokens().RADIUS else 8}px;"
            " }"
            "QLabel#planetariumAiCardText {"
            " background: transparent; color: rgba(255,255,255,0.92);"
            " padding: 8px 12px; }"
            "QLabel#planetariumAiCardHint {"
            " background: transparent; color: rgba(255,255,255,0.45);"
            " font-size: 11px; padding: 0 12px 6px 12px; }"
        )
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(4, 4, 4, 4)
        card_text = QLabel(card)
        card_text.setObjectName("planetariumAiCardText")
        card_text.setWordWrap(True)
        card_text.setTextFormat(Qt.PlainText)
        card_text.setMaximumWidth(520)
        card_lay.addWidget(card_text)
        card_hint = QLabel("点卡片或按 Esc 收起", card)
        card_hint.setObjectName("planetariumAiCardHint")
        card_lay.addWidget(card_hint)
        card.setVisible(False)
        # 卡片没有关闭按钮，但点它任意位置应当能收起；否则只能猜 Esc。
        card.installEventFilter(self)
        card_text.installEventFilter(self)
        card_hint.installEventFilter(self)
        self._planetarium_ai_card = card
        self._planetarium_ai_card_text = card_text
        self._planetarium_sky_slot.installEventFilter(self)
        # 夜视纱罩：铺满整页（天空 + 瀑布 + 按钮条 + 命令栏 + 回复卡），
        # 最后创建/最后 raise，任何浮层都在它下面。
        self._night_veil = _NightVeil(page)
        return page

    def _position_planetarium_ai_card(self) -> None:
        """AI 回复卡定位：天空槽底部居中，叠在瀑布上方。

        窄槽（天空被布局预设搬进右 Dock 时视口可窄到 288px）必须收窄：
        卡片的 520px 文字上限大于槽宽时，`x = max(margin, ...)` 会把卡片
        右缘顶出槽外，父容器直接裁掉半句话。所以先按槽宽收口再量尺寸。
        """
        card = getattr(self, "_planetarium_ai_card", None)
        slot = getattr(self, "_planetarium_sky_slot", None)
        if card is None or slot is None:
            return
        margin = 16
        text = getattr(self, "_planetarium_ai_card_text", None)
        avail = max(120, slot.width() - 2 * margin)
        if text is not None:
            # 卡片宽 = 文字宽 + layout 边距 8 + 样式 padding 左右 24
            text.setMaximumWidth(max(60, min(520, avail - 32)))
        card.setMaximumWidth(avail)
        card.adjustSize()
        x = max(margin, (slot.width() - card.width()) // 2)
        wf = self._planetarium_waterfall_slot
        bottom = wf.y() if wf.isVisibleTo(slot) else slot.height()
        # 星象仪底边有 24px 操作提示角标（_draw_bottom_chips），卡片若仍贴
        # 12px 会和「拖动看天 · 滚轮缩放…」叠着，实拍文字互相穿透。
        bottom_gap = 44 if getattr(self, "_app_mode", "ide") == "planetarium" else 12
        y = max(margin, bottom - card.height() - bottom_gap)
        # 窄窗（实拍 1000×600）下这张卡片会横穿左下角的星象仪读数卡，
        # 「时间/位置/星等」被压掉半行。几何问天空视图自己算（不读上一次
        # paint 留下的矩形——刚 resize 时那份还是旧尺寸）。
        try:
            readout = self.sky_view.immersive_card_rect()
            if not readout.isNull():
                tl = self.sky_view.mapTo(slot, readout.topLeft().toPoint())
                readout_rect = QRect(tl, readout.size().toSize())
                if QRect(x, y, card.width(), card.height()).intersects(readout_rect):
                    y = max(margin, readout_rect.top() - card.height() - 8)
        except (AttributeError, RuntimeError):
            pass
        card.move(x, y)
        card.raise_()

    @Slot(str)
    def _on_planetarium_ai_reply(self, text: str):
        """AI 回复 → 星象仪覆盖卡。空内容诚实显示占位，绝不编造。"""
        card = getattr(self, "_planetarium_ai_card", None)
        if card is None:
            return
        shown = text.strip() if text else ""
        if not shown:
            shown = "（AI 未返回文本内容，可能只执行了工具调用）"
        # 与搜索框互斥：新回复要占底部这条横带，就把还开着的搜索收掉，
        # 否则输入框会压在卡片左缘（两边都是"底部居中"）。
        if getattr(self, "_app_mode", "ide") == "planetarium":
            try:
                if self.sky_view.search_visible():
                    self.sky_view.hide_search()
            except (AttributeError, RuntimeError):
                pass
        self._planetarium_ai_card_text.setText(shown)
        card.setVisible(True)
        self._position_planetarium_ai_card()

    def _capture_sky_location(self) -> dict:
        """记录 sky_view 当前所在容器，供退出星象仪归位。

        布局预设可能把天空搬到右侧 Dock（DockLayoutManager._move_sky_to_right），
        所以归位目标不能写死 left_tab——进形态前在哪里，出来回哪里。
        """
        sky = self.sky_view
        lt = getattr(self, "left_tab", None)
        if lt is not None and lt.indexOf(sky) >= 0:
            return {"kind": "tab", "index": lt.indexOf(sky)}
        p = sky.parentWidget()
        while p is not None:
            if isinstance(p, QDockWidget):
                return {"kind": "dock", "dock": p}
            p = p.parentWidget()
        return {"kind": "widget", "parent": sky.parentWidget()}

    def _restore_sky_location(self, info: Optional[dict]) -> None:
        sky = self.sky_view
        info = info or {}
        kind = info.get("kind")
        lt = getattr(self, "left_tab", None)
        if kind == "tab" and lt is not None:
            idx = max(0, min(int(info.get("index", 0)), lt.count()))
            lt.insertTab(idx, sky, "星象仪模式")
            lt.tabBar().setTabData(idx, "rf_sky")
            # 插回去还要**选中**：退出前若停在"频谱"页，insertTab 不会把当前页
            # 切过来，用户按 Esc 退出星象仪看到的是一片频谱/黑底，以为天空没了。
            lt.setCurrentIndex(idx)
        elif kind == "dock" and info.get("dock") is not None:
            info["dock"].setWidget(sky)
        elif info.get("parent") is not None:
            sky.setParent(info["parent"])
            sky.show()

    _TIME_RATE_STEPS = (1.0, 60.0, 600.0, 0.0)

    def _sync_time_rate_btn(self, *, strict: bool = False) -> None:
        """按钮文案与时间引擎的实际倍率对齐（0 显示「停」，从不编造）。

        跳时刻 / 改倍率 / 回到此刻都调用本方法，故在这里发布一次
        ``TemporalContext``，地图上的时空要素层订阅后跟着重算。
        广播必须放在按钮判空**之前**：专业模式没有星象仪按钮，但地图仍在。
        """
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            from mbdsdr_ai.spacetime_features import get_temporal_bus
            eng = get_time_engine()
            get_temporal_bus().publish_from_engine(eng)
            rate = float(eng.get_rate())
            following = eng.is_following_system()
        except Exception:
            if strict:
                raise
            rate, following = None, False
        btn = getattr(self, "_planetarium_time_btn", None)
        if btn is None:
            return
        if rate is None:
            btn.setText("时间不可用")
        else:
            speed = "停" if abs(rate) < 1e-9 else f"{rate:g}×"
            btn.setText(f"{'实时' if following else '模拟'} {speed}")
        btn.setToolTip(
            "1×只表示流速；模拟时刻不等于现在。"
            "循环：1× → 60× → 600× → 停 → 1×（兼容返回此刻）。"
            "直接返回实况：时间→回到现在")

    def _sync_tonight_btn(self) -> None:
        """缺站址不能求暮光；不猜观测地点的时区。"""
        btn = getattr(self, "_planetarium_tonight_btn", None)
        if btn is None:
            return
        try:
            obs = self.sky_view.get_observer()
        except Exception:
            obs = None
        available = bool(obs and obs.get("lat") is not None and obs.get("lon") is not None)
        btn.setEnabled(available)
        hint = (
            "按本机今天（不是时间框所选日）求当前站址的暮光终。"
            "优先天文暮光终 -18°，否则民用暮光终 -6°（天未全黑）。"
            "观测条件设定，非观测数据；时间→回到现在")
        btn.setToolTip(hint if available else "今夜不可用：未设置站址。" + hint)

    def _jump_to_tonight(self) -> None:
        """今夜：按本机实际今天求暮光终，与输入框的所选日无关。

        首选天文暮光终 -18°，否则民用暮光终 -6°并明示天未全黑。
        改的是观测条件，不是观测数据；不把模拟 1×叫作实时。
        """
        obs = self.sky_view.get_observer()
        if not obs:
            try:
                self.statusBar().showMessage(
                    "先点「先看看示例天空」或设置观测位置，再切到今夜",
                    MSG_NORMAL)
            except Exception:
                pass
            return
        got = _night_observation_time(obs.get("lat"), obs.get("lon"))
        if got is None:
            try:
                self.statusBar().showMessage(
                    "这个纬度当天算不出暮光终（极昼/极夜），不猜一个时刻",
                    MSG_NORMAL)
            except Exception:
                pass
            return
        t, alt_deg = got
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
            eng.set_unix(t.timestamp())
            eng.set_rate(1.0)
            # 历表桥默认 10s 一刷；跳时刻后必须立刻按新 JD 重算太阳/月亮/
            # 天空亮度，否则摁一下要等 10 秒天才黑（看着像按钮没反应）。
            tracker = getattr(self, "sat_tracker", None)
            if tracker is not None:
                tracker.refresh()
            self._sync_time_rate_btn()
            self.sky_view.update()
            local = t.astimezone().strftime("%m-%d %H:%M")
            label = "天文暮光终" if alt_deg == -18.0 else "民用暮光终，天未全黑"
            self.statusBar().showMessage(
                f"观测条件：切到本机今天 {local}（{label}，太阳 {alt_deg:g}°，"
                "非实时、非观测数据）· 时间→回到现在", MSG_NORMAL)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 观星指数（P1）：云量 + 月光 → 0..100，缺测不给分
    # ------------------------------------------------------------------
    def _current_observer_latlon(self):
        """当前站址（唯一事实源：sky_view 的 get_observer）；未设置返回 (None, None)。"""
        try:
            obs = self.sky_view.get_observer()
        except Exception:
            obs = None
        if not obs:
            return None, None
        lat, lon = obs.get("lat"), obs.get("lon")
        if lat is None or lon is None:
            return None, None
        return float(lat), float(lon)

    def _apply_stargazing_chip(self, payload) -> None:
        """把 payload 渲染进按钮（纯展示，不联网）。"""
        btn = getattr(self, "_planetarium_index_btn", None)
        if btn is None:
            return
        text, tip = _stargazing_chip_text(payload)
        btn.setText(text)
        btn.setToolTip(tip)

    def _invalidate_stargazing_index(self) -> None:
        """站址变了：旧指数不再代表你头顶的天，立刻作废。"""
        if getattr(self, "_planetarium_index_btn", None) is None:
            return
        self._stargazing_last = None
        btn = self._planetarium_index_btn
        btn.setEnabled(True)
        btn.setText("观星指数 —")
        btn.setToolTip("站址已改变：点一下按新站址重新取云量与月光。")

    def _refresh_stargazing_index(self) -> None:
        """按当前站址后台取数算指数；未设站址时不给分（不猜别处天气）。"""
        btn = getattr(self, "_planetarium_index_btn", None)
        if btn is None:
            return
        worker = getattr(self, "_stargazing_worker", None)
        if worker is not None and worker.isRunning():
            return
        lat, lon = self._current_observer_latlon()
        if lat is None or lon is None:
            payload = {"ok": False, "reason": "未设置站址，不按别处云量给分"}
            self._stargazing_last = payload
            self._apply_stargazing_chip(payload)
            return
        btn.setEnabled(False)
        btn.setText("观星指数 取数中…")
        btn.setToolTip("正在按当前站址取云量与月光（网络只在这时用）。")
        worker = _TonightIndexWorker(lat, lon, self)
        worker.finished_payload.connect(self._on_stargazing_payload)
        worker.finished.connect(worker.deleteLater)
        self._stargazing_worker = worker
        worker.start()

    def _on_stargazing_payload(self, payload) -> None:
        self._stargazing_worker = None
        self._stargazing_last = payload
        btn = getattr(self, "_planetarium_index_btn", None)
        if btn is not None:
            btn.setEnabled(True)
        self._apply_stargazing_chip(payload)

    def _cycle_time_rate(self) -> None:
        """时间流速循环：1× → 60× → 600× → 停 → 1×（原型同一套档位）。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            eng = get_time_engine()
        except Exception as exc:
            logger.warning("时间引擎加载失败: %s: %s", type(exc).__name__, exc); self.statusBar().showMessage(
                "时间流速不可用：时间引擎加载失败（详情见日志），下一步：稍后重试或查看诊断日志。",
                MSG_IMPORTANT)
            return
        steps = self._TIME_RATE_STEPS
        try:
            cur = float(eng.get_rate())
        except Exception:
            cur = 1.0
        idx = 0
        for i, r in enumerate(steps):
            if abs(cur - r) < 1e-6:
                idx = (i + 1) % len(steps)
                break
        try:
            eng.set_rate(steps[idx])
            if steps[idx] == 1.0:
                # 保留旧循环末档返回此刻的语义；直接入口在时间面板。
                # 1×本身不代表实时，其他跳时入口仍然可以是模拟 1×。
                eng.set_time_now()
                tracker = getattr(self, "sat_tracker", None)
                if tracker is not None:
                    tracker.refresh()
        except Exception as exc:
            logger.warning("时间流速切换失败: %s: %s", type(exc).__name__, exc); self.statusBar().showMessage(
                "时间流速切换失败：请稍后重试或查看诊断日志。", MSG_IMPORTANT)
            return
        self._sync_time_rate_btn()
        self.sky_view.update()
        try:
            self.statusBar().showMessage(
                f"时间流速 {('停' if steps[idx] == 0 else f'{steps[idx]:g}×')}"
                + ("（已回到此刻，天空按当前时刻重算）" if steps[idx] == 1.0
                   else "（天空按同一时刻重算）"), MSG_NORMAL)
        except RuntimeError:
            pass

    def _open_planetarium_search(self) -> None:
        """星象仪「🔍 找星」：把搜索框抬到画面底部并聚焦。

        不新建搜索链：候选、分类图标、选中后居中出信息卡全部复用
        ``RFSkyView._on_search_text`` / ``_on_search_picked``。
        """
        sv = getattr(self, "sky_view", None)
        try:
            ok = bool(sv is not None and sv.reveal_search())
        except Exception:
            ok = False
        try:
            if ok:
                # 搜索框和 AI 回复卡都在底部居中：同时出现会叠成一团字
                # （实拍：输入框压在卡片左缘上）。搜索是用户刚发起的主动
                # 操作，先收起上一句 AI 回复；对话全文仍在 AI 面板里。
                card = getattr(self, "_planetarium_ai_card", None)
                if card is not None and card.isVisible():
                    card.setVisible(False)
                self.statusBar().showMessage(
                    "输入天体名：ISS / Vega / 木星 / M42；↑↓ 选择，回车定位",
                    MSG_NORMAL)
            else:
                self.statusBar().showMessage(
                    "搜索框不可用（天空视图未就绪）", MSG_NORMAL)
        except RuntimeError:
            pass

    def _engine_now_unix(self) -> float:
        """时间引擎此刻；引擎不可用就退回墙钟（不假装有模拟时刻）。"""
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            return float(get_time_engine().now_unix())
        except Exception:
            return time.time()

    def _open_time_machine(self) -> None:
        """时间：编辑本机本地时刻不改引擎，显式按钮才应用。

        跳时刻走 ``_apply_time_jump``，返回实况走 ``_return_to_now``；
        与今夜、流速共用同一份时间事实源。
        """
        sv = getattr(self, "sky_view", None)
        obs = None
        if sv is not None:
            try:
                obs = sv.get_observer()
            except Exception:
                obs = None
        resolver = None
        if obs and obs.get("lat") is not None and obs.get("lon") is not None:
            def resolver(local_time):  # noqa: F811 - 显式日期回调，保留 Qt 时区
                current = sv.get_observer()
                if not current or current.get("lat") is None or current.get("lon") is None:
                    raise ValueError("未设置站址")
                return _night_observation_time(current["lat"], current["lon"], local_time)

        dlg = TimeMachineDialog(
            self, now_unix=self._engine_now_unix(),
            night_resolver_for_date=resolver, on_apply=self._apply_time_jump,
            on_now=self._return_to_now)
        dlg.exec()

    def _return_to_now(self) -> None:
        """显式返回实况，不把墙钟快照误当跟随系统的时间状态。"""
        from mbdsdr_ai.new_spacetime import get_time_engine
        eng = get_time_engine()
        eng.set_time_now()
        eng.set_rate(1.0)
        tracker = getattr(self, "sat_tracker", None)
        if tracker is not None:
            tracker.refresh()
        self._sync_time_rate_btn(strict=True)
        self.sky_view.update()
        self.statusBar().showMessage("已回到现在：实时跟随系统时间 · 1×", MSG_NORMAL)

    def _apply_time_jump(self, unix_ts: float) -> None:
        """把观测时刻跳到给定 Unix 秒，并立刻按新 JD 重算天空。

        历表桥默认 10 s 一刷；不主动 refresh 的话，跳过去要等十秒天才变，
        用户会以为按钮没生效。
        """
        from mbdsdr_ai.new_spacetime import get_time_engine
        eng = get_time_engine()
        eng.set_unix(float(unix_ts))
        eng.set_rate(1.0)
        tracker = getattr(self, "sat_tracker", None)
        if tracker is not None:
            tracker.refresh()
        self._sync_time_rate_btn()
        try:
            self.sky_view.update()
        except RuntimeError:
            pass
        local = datetime.fromtimestamp(float(unix_ts)).strftime("%m-%d %H:%M")
        delta = float(unix_ts) - time.time()
        try:
            offset = "与现在相差不到 1 分" if abs(delta) < 60.0 else format_offset(delta)
            self.statusBar().showMessage(
                f"观测条件：跳到 {local}（{offset}；模拟 1×、非观测数据）"
                " · 时间→回到现在", MSG_NORMAL)
        except RuntimeError:
            pass

    def _save_sky_screenshot(self) -> None:
        """一键存图：把当前天空原样存成 PNG。

        存的是"你看到的这一帧"（grab，不重绘、不另算），所以画面里有什么
        图里就有什么；模拟时刻文件名带 ``_sim``，避免事后把跳过去的夜空
        当成实时观测。

        目录默认是系统的"图片"夹下的 MBDSDR；``MBDSDR_SCREENSHOT_DIR`` 直接
        指定最终保存目录——给自动化证据脚本用，否则每次跑验收都会往用户相册
        里塞图（Windows 上 ``QStandardPaths`` 读注册表，隔离 HOME 也拦不住）。
        """
        from PySide6.QtCore import QStandardPaths
        override = os.environ.get("MBDSDR_SCREENSHOT_DIR")
        if override:
            folder = base = override
        else:
            base = (QStandardPaths.writableLocation(
                QStandardPaths.PicturesLocation)
                or os.path.expanduser("~"))
            folder = os.path.join(base, "MBDSDR")
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            folder = base
        sim = abs(self._engine_now_unix() - time.time()) > 60.0
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(
            folder, f"sky_{stamp}{'_sim' if sim else ''}.png")
        try:
            ok = bool(self.sky_view.grab().save(path, "PNG"))
        except (RuntimeError, OSError):
            ok = False
        try:
            self.statusBar().showMessage(
                (f"已存图：{path}" if ok else f"存图失败：{path}")
                + ("（模拟时刻画面）" if sim else ""),
                MSG_IMPORTANT if ok else MSG_NORMAL)
        except RuntimeError:
            pass

    def _apply_night_vision_to_overlays(self, on: bool) -> None:
        """夜视：整页压一层红光纱罩（含全部浮层），并给地点面板补一层。

        天空自身的红光在 ``RFSkyView.paintEvent`` 里，但它只覆盖自己那层：
        浮层是子控件，Qt 在父 ``paintEvent`` 之后才合成它们，盖不到。纱罩
        不碰任何控件样式，新加的浮层自动被压红，不会漏一块白。
        """
        on = bool(on)
        veil = getattr(self, "_night_veil", None)
        if veil is not None:
            if on:
                veil.setGeometry(veil.parentWidget().rect())
                veil.show()
                veil.raise_()
            else:
                veil.hide()
        # 地点面板是独立顶层窗（Qt.Tool），不在星象仪页里，单独盖一层。
        panel = getattr(self, "_location_panel", None)
        if panel is not None:
            pveil = getattr(self, "_location_night_veil", None)
            if pveil is None and on:
                pveil = _NightVeil(panel, tint=(120, 16, 14, 100))
                self._location_night_veil = pveil
            if pveil is not None:
                try:
                    if on:
                        pveil.setGeometry(panel.rect())
                        pveil.show()
                        pveil.raise_()
                    else:
                        pveil.hide()
                except RuntimeError:
                    self._location_night_veil = None

    def _on_layer_btn(self, key: str) -> None:
        """图层按钮 → 天空视图（按钮不自己留状态，一律从视图读回）。"""
        btn = getattr(self, "_layer_btns", {}).get(key)
        if btn is None:
            return
        try:
            applied = self.sky_view.set_layer(key, btn.isChecked())
        except (AttributeError, ValueError):
            btn.setChecked(not btn.isChecked())
            return
        if btn.isChecked() != bool(applied):
            btn.setChecked(bool(applied))

    def _on_dso_profile_btn(self) -> None:
        """深空目录 profile 切换；按钮文案只回显视图状态。"""
        target = ("builtin" if self.sky_view.dso_profile == "full"
                  else "full")
        try:
            self.sky_view.set_dso_profile(target)
        except (AttributeError, ValueError):
            return
        self._dso_profile_btn.setText(
            "深空目录：11,608 · 点击回默认" if target == "full"
            else "深空目录：117 · 点击切完整")

    def set_planetarium_waterfall(self, on: bool) -> None:
        """星象仪底部频谱开合（默认关）。

        形态本身归时空主导：频谱占走底部 180px 就等于砍掉 1/5 的天空，
        所以默认不进来；但它必须**能**一键拉出（信号还是要看），开合状态
        跨形态记住，但不写盘——下次仍从"安静看天"开始。
        """
        on = bool(on)
        self._planetarium_waterfall_on = on
        slot = getattr(self, "_planetarium_waterfall_slot", None)
        if slot is not None and getattr(self, "_app_mode", "ide") == "planetarium":
            # 天空窗与主窗口同时存在：频谱是同一个部件，只在打开时才搬进来，
            # 关掉就还给主窗口的频谱页（不能让它两边都没有）。
            if getattr(self, "spectrum", None) is not None:
                if on:
                    self._planetarium_waterfall_layout.addWidget(self.spectrum)
                elif self._planetarium_waterfall_layout.indexOf(
                        self.spectrum) >= 0:
                    self._planetarium_waterfall_layout.removeWidget(
                        self.spectrum)
                    lay = getattr(self, "_spectrum_page_layout", None)
                    if lay is not None:
                        lay.addWidget(self.spectrum, stretch=1)
            slot.setVisible(on)
        btn = getattr(self, "_planetarium_wf_btn", None)
        if btn is not None and btn.isChecked() != on:
            btn.setChecked(on)
        self._sync_planetarium_spectrum()

    def _sync_planetarium_spectrum(self) -> None:
        """频谱部件在谁手里，就用谁的形态与提示（同一部件两边搬，不重建）。

        - 星象仪底部条：180px 高、没有工具栏 → 紧凑形态（收竖滑杆列），
          未连接提示改成可执行的「按 Esc 回主界面…」；
        - IDE 频谱页：恢复常规形态与默认提示。
        """
        sp = getattr(self, "spectrum", None)
        if sp is None:
            return
        lay = getattr(self, "_planetarium_waterfall_layout", None)
        inside = lay is not None and lay.indexOf(sp) >= 0
        try:
            sp.set_compact(inside)
            sp.set_offline_hint(_PLANETARIUM_OFFLINE_HINT if inside else None)
        except (AttributeError, RuntimeError):
            pass

    def _sync_planetarium_link(self) -> None:
        """把 SDR 链路真相写进星象仪浮层（只读：不连接、不重连、不装在线）。

        三种状态的唯一事实源：
          - 未连接：``_active_sdr_backend`` / ``_pipeline`` 任一为空；
          - 数据流中断：``_link_degraded``（连接仍在但 ≥2s 无 IQ 数据）；
          - 已连接：上面都成立。
        文案控制在 152px 浮层的内容宽内（不换行、不缩字），细节进 tooltip。
        """
        label = getattr(self, "_planetarium_link_label", None)
        if label is None:
            return
        backend = getattr(self, "_active_sdr_backend", None)
        pipeline = getattr(self, "_pipeline", None)
        replay_timer = getattr(self, "_replay_timer", None)
        if replay_timer is not None and pipeline is None:
            # 回放（离线）：频谱/瀑布在动，但数据来自录音文件，不是实时接收。
            # 链路牌不能显示「SDR 未连接」让观众把回放当实时。
            try:
                playing = bool(replay_timer.isActive()
                               and not getattr(self, "_replay_paused_by_idle", False))
            except RuntimeError:
                playing = False
            text = "回放（离线）"
            color = self._tok('warning', '#E5B455')
            try:
                center_hz = float(getattr(self, "_replay_center_hz", 0.0) or 0.0)
            except (TypeError, ValueError):
                center_hz = 0.0
            pos_s = float(getattr(self, "_replay_pos", 0) or 0) / max(
                1.0, float(getattr(self, "_replay_sr", 0) or 1.0))
            freq_note = (f"中心 {center_hz / 1e6:.3f} MHz"
                         if math.isfinite(center_hz) and center_hz > 0
                         else "频率未知")
            tip = ("离线档案回放（不是实时接收）："
                   f"{'播放中' if playing else '已暂停'} · {freq_note} · {pos_s:.1f}s。"
                   "频谱与瀑布来自录音文件，不是设备采样。")
        elif backend is None or pipeline is None:
            rstate = str(getattr(self, "_sdr_reconnect_state", "stopped") or "stopped")
            if rstate == "retrying":
                # 主窗正在自动重连，星象仪里也要看得见进度，不能只写「未连接」。
                attempts = int(getattr(self, "_sdr_reconnect_attempts", 0) or 0)
                cap = int(getattr(self, "_sdr_reconnect_max_attempts", 6) or 6)
                text = f"自动重连中 {attempts}/{cap}"
                color = self._tok('gray_100', '#D9D9D9')
                tip = (f"设备掉线后正在自动重连（第 {attempts}/{cap} 次）。"
                       "星空来自离线星历，可照常看；频谱暂无实时数据。")
            else:
                text = "SDR 未连接"
                color = self._tok('gray_100', '#D9D9D9')
                tip = ("按 Esc 回主界面，点工具栏「连接」选设备。"
                       "星空来自离线星历，此时没有真实射频数据。")
        elif getattr(self, "_link_degraded", False):
            text = "数据流中断"
            color = self._tok('danger', '#E5484D')
            will_reconnect = bool(
                getattr(self, "_sdr_auto_reconnect_enabled", False)
                and getattr(self, "_sdr_auto_reconnect_wanted", False)
                and not getattr(self, "_sdr_auto_reconnect_disabled", False)
                and os.environ.get("MBDSDR_OFFLINE") != "1")
            tip = ("连接仍在但收不到 IQ 数据，正在等待恢复；持续 10 秒会按断开处理，"
                   + ("随后自动重连。" if will_reconnect
                      else "本机未开启自动重连，届时请点工具栏「连接」重试。"))
        else:
            text = "SDR 已连接"
            color = self._tok('success', '#6BA89A')
            name = ""
            try:
                name = str(getattr(backend.device, "name", "") or "")
            except Exception:
                name = ""
            tip = "频谱与瀑布来自设备实时采样" + (
                f"（{name}）" if name else "")
        if getattr(self, "_planetarium_link_cache", None) == (text, color, tip):
            return
        self._planetarium_link_cache = (text, color, tip)
        label.setText(text)
        label.setToolTip(tip)
        label.setStyleSheet(
            "QLabel#planetariumLink { background: transparent; color: "
            + color + "; font-size: " + qss_font_size(8.5) + "; }")

    def _sync_replay_freq_readout(self) -> None:
        """回放（离线）期间顶栏大频率：跟随回放中心频率并标注「回放」。

        回放不走后端轮询，不主动写会停在旧设备值上；tooltip 也要改口径，
        不能继续写「实时从后端读取」。只在内容变化时写控件。
        """
        label = getattr(self, "toolbar_freq_label", None)
        if label is None:
            return
        timer = getattr(self, "_replay_timer", None)
        if timer is not None:
            try:
                center_hz = float(getattr(self, "_replay_center_hz", 0.0) or 0.0)
            except (TypeError, ValueError):
                center_hz = 0.0
            try:
                playing = bool(timer.isActive()
                               and not getattr(self, "_replay_paused_by_idle", False))
            except RuntimeError:
                playing = False
            if math.isfinite(center_hz) and center_hz > 0:
                text = f"{center_hz / 1e6:.3f} MHz · 回放"
            else:
                text = "回放 · 频率未知"
            state = (text, "回放中" if playing else "回放已暂停")
            if getattr(self, "_replay_freq_cache", None) != state:
                self._replay_freq_cache = state
                label.setText(text)
                label.setToolTip(
                    ("回放中" if playing else "回放已暂停")
                    + "（离线档案回放，不是实时接收）：中心频率来自录音文件")
            return
        if getattr(self, "_replay_freq_cache", None) is not None:
            self._replay_freq_cache = None
            label.setToolTip("当前中心频率（实时从后端读取）")
            try:
                self._update_status_bar()
            except Exception:
                pass

    def _enter_planetarium(self) -> None:
        if getattr(self, "_app_mode", "ide") == "planetarium":
            return
        # 天空要搬去独立窗：先还原 IDE 沉浸布局（否则主窗会留着"两栏已收起"
        # 的状态，退出星象仪后像被吃掉半屏）。
        self._set_sky_immersive(False)
        # 星象仪现在住**独立顶层窗口**（用户 2026-11-10：「要独立全屏，不是
        # 软件 windowed 全屏」）。主窗口留在 IDE 形态原样可用，所以这里不再
        # 收掉菜单栏/工具栏/状态栏——那些是 IDE 的工具，不是天空的。
        self._hidden_chrome = []
        # 天空视图左下那颗「🌐 全天 160°」是 IDE 形态的控件，在星象仪里正好
        # 压在沉浸紧凑卡上（两套字叠成一团）。沉浸态收起来：全天空用 A 键
        # 或双击/滚轮，退出形态即恢复。
        try:
            all_sky_btn = getattr(self, "_all_sky_btn", None)
            if all_sky_btn is not None:
                self._hidden_chrome.append(all_sky_btn)
                all_sky_btn.hide()
        except (AttributeError, RuntimeError):
            pass
        self._sky_restore_info = self._capture_sky_location()
        self._planetarium_sky_layout.addWidget(self.sky_view)
        # 天空可能从"非当前页签/隐藏 Dock"进来，自带 hidden 标记；reparent 不清它，
        # 不显式 show 则星象仪整片天黑（只有槽底色）。show 只清自身标记，尺寸归布局。
        self.sky_view.show()
        # 底部瀑布：星象仪是时空主导形态，频谱默认不进来抢高度（1/5 屏）。
        # 只有用户真的打开「频谱」开关才把频谱搬进天空窗——默认留在主窗口的
        # 频谱页继续可用（同一部件 reparent，不重建）。
        wf_slot = self._planetarium_waterfall_slot
        if getattr(self, "spectrum", None) is not None:
            if getattr(self, "_planetarium_waterfall_on", False):
                self._planetarium_waterfall_layout.addWidget(self.spectrum)
            wf_slot.setVisible(bool(getattr(self, "_planetarium_waterfall_on",
                                            False)))
            self._sync_planetarium_spectrum()
        # AI 命令栏只在星象仪形态存在（IDE 形态的 AI 入口是右栏「AI 助手」
        # 面板，2026-11-10 用户明确要求「对话框应该在右侧面板里」）。
        bar = getattr(self, "_ai_cmd_bar", None)
        if bar is None:
            bar = self._build_ai_command_bar(self._planetarium_sky_slot)
        else:
            self._ai_bar_restore_parent = bar.parentWidget()
            bar.setParent(self._planetarium_sky_slot)
        self._ai_cmd_parent = self._planetarium_sky_slot
        bar.show()
        self._style_ai_cmd_bar_for_sky()
        self._position_ai_cmd_bar()
        # 星象仪里这颗胶囊是外行唯一的入口，占位文案不能还是
        # "频率 / 模式 / 解调 / 搜索"——那是给懂的人看的。换成一句人话。
        try:
            self._ai_placeholder_ide = self.cmd_input.placeholderText()
            self.cmd_input.setPlaceholderText(
                "问我：那颗最亮的是什么星？现在头顶有卫星吗？")
        except (AttributeError, RuntimeError):
            pass
        self._app_mode = "planetarium"
        # 页面整体搬进独立窗口并真全屏；主窗口留在 IDE（可放另一块屏）
        self._detach_planetarium_page()
        # 星象仪构图：朝地平看（地景剪影+辉光带入画），天顶俯视留给 IDE 形态
        if hasattr(self.sky_view, "enter_horizon_view"):
            self.sky_view.enter_horizon_view()
        # 沉浸态：收掉天线波束/过境表/GNSS 喊话，状态卡退成三行紧凑卡
        if hasattr(self.sky_view, "set_immersive"):
            self.sky_view.set_immersive(True)
        self.settings.set("app_mode", "planetarium")
        self._sync_mode_action()
        self._sync_planetarium_recording()
        self._position_planetarium_overlay()
        # 每次进形态都从「浮层可见」开始（沉浸只在上次形态里有效，不跨形态）。
        self._planetarium_immersive = False
        self._planetarium_strip.show()
        self._planetarium_link_timer.start()
        self._sync_planetarium_link()
        self._sync_fullscreen_btn()
        self._sync_projection_combo()
        # 夜视若在 IDE 里就先开了（或命令栏是刚懒建的），本形态里新出现
        # 的浮层也要补红光——否则它们以原色浮在被压红的天空上格外刺眼。
        try:
            if bool(self.sky_view.layer_state().get("night", False)):
                self._apply_night_vision_to_overlays(True)
        except (AttributeError, RuntimeError):
            pass

    def _planetarium_window_host(self) -> "_PlanetariumWindow":
        """懒建独立天空窗（只建一次，窗口对象跨形态复用）。"""
        win = getattr(self, "_planetarium_window", None)
        if win is None:
            win = _PlanetariumWindow(self)
            lay = QVBoxLayout(win)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            self._planetarium_window_layout = lay
            self._planetarium_window = win
            # 全屏/还原后同步浮层按钮文案（主窗口的 changeEvent 收不到这个窗的事件）
            win.installEventFilter(self)
        return win

    def _detach_planetarium_page(self) -> None:
        """把星象仪页搬进独立窗口并全屏：真正的顶层全屏，不是主窗全屏。

        主窗口不跟着全屏/隐藏——它留在 IDE，两块屏可以一边看天一边操作 SDR。
        启动恢复阶段主窗口还没 show，照样先把天空窗拉起来；主窗口 show 之后
        由 showEvent 再提一次前台，免得它盖住真全屏的天空窗。
        """
        win = self._planetarium_window_host()
        if self._mode_stack.indexOf(self._planetarium_page) >= 0:
            self._mode_stack.removeWidget(self._planetarium_page)
            self._planetarium_window_layout.addWidget(self._planetarium_page)
        self._planetarium_page.show()
        # 立刻真全屏（测试/用户都要求"按下去就在那儿"，不能等事件循环）
        win.showFullScreen()
        win.raise_()
        win.activateWindow()

    def _present_planetarium_window(self) -> None:
        if getattr(self, "_app_mode", "ide") != "planetarium":
            return
        win = getattr(self, "_planetarium_window", None)
        if win is None:
            return
        try:
            if not win.isFullScreen():
                win.showFullScreen()
            win.raise_()
            win.activateWindow()
            self._sync_fullscreen_btn()
        except RuntimeError:
            pass

    def _reattach_planetarium_page(self) -> None:
        """天空窗收起，页面回到形态栈页1（IDE 页0 不动）。"""
        win = getattr(self, "_planetarium_window", None)
        if win is not None:
            lay = getattr(self, "_planetarium_window_layout", None)
            if lay is not None:
                lay.removeWidget(self._planetarium_page)
            try:
                if win.isFullScreen():
                    win.showNormal()     # 退出全屏状态，下次进来重新真全屏
                win.hide()
            except RuntimeError:
                pass
        if self._mode_stack.indexOf(self._planetarium_page) < 0:
            self._mode_stack.insertWidget(1, self._planetarium_page)
        self._mode_stack.setCurrentIndex(0)

    def _exit_planetarium(self) -> None:
        if getattr(self, "_app_mode", "ide") != "planetarium":
            return
        # 图层面板与搜索框都是形态内的东西，退出时一并收起（否则会飘在
        # IDE 页面左上角，像没关掉的弹窗）。
        pop = getattr(self, "_layer_popover", None)
        if pop is not None:
            pop.hide()
        layer_btn = getattr(self, "_planetarium_layer_btn", None)
        if layer_btn is not None and layer_btn.isChecked():
            layer_btn.setChecked(False)
        try:
            self.sky_view.hide_search()
        except (AttributeError, RuntimeError):
            pass
        self._planetarium_sky_layout.removeWidget(self.sky_view)
        self._restore_sky_location(self._sky_restore_info)
        self._sky_restore_info = None
        # 瀑布归位频谱页签（只有真的搬进天空窗时才需要搬回）
        if getattr(self, "spectrum", None) is not None:
            if self._planetarium_waterfall_layout.indexOf(self.spectrum) >= 0:
                self._planetarium_waterfall_layout.removeWidget(self.spectrum)
                lay = getattr(self, "_spectrum_page_layout", None)
                if lay is not None:
                    lay.addWidget(self.spectrum, stretch=1)
        self._planetarium_waterfall_slot.setVisible(False)
        self._sync_planetarium_spectrum()
        # AI 命令栏只属于星象仪形态：退出即隐藏并归位到 IDE 中栏（隐藏态）。
        bar = getattr(self, "_ai_cmd_bar", None)
        if bar is not None:
            # 命令栏样式跟着形态走：IDE 里恢复构建时的主题样式。
            bar.setStyleSheet(getattr(self, "_ai_cmd_bar_ide_style", ""))
            old_parent = getattr(self, "_ai_bar_restore_parent", None)
            if old_parent is not None:
                bar.setParent(old_parent)
                bar.hide()
                self._ai_cmd_parent = old_parent
            else:
                bar.hide()
                self._ai_cmd_parent = None
            # 占位文案换回 IDE 语境
            saved = getattr(self, "_ai_placeholder_ide", None)
            if saved:
                try:
                    self.cmd_input.setPlaceholderText(saved)
                except (AttributeError, RuntimeError):
                    pass
        # 回复覆盖卡随形态退出隐藏（不销毁文本；历史在 AI 面板里）
        card = getattr(self, "_planetarium_ai_card", None)
        if card is not None:
            card.setVisible(False)
        self._app_mode = "ide"
        # 页面搬回形态栈页1 + 收掉独立天空窗；主窗口本来就没全屏，不用 showNormal
        self._reattach_planetarium_page()
        self.settings.set("app_mode", "ide")
        self._planetarium_immersive = False
        self._planetarium_strip.hide()
        self._planetarium_link_timer.stop()
        # 浮层已经不在天空上：把「右下让开」的声明一起撤掉，否则 IDE 里
        # ⊖⊕ 会停在左移后的位置（下次 resize 也不会自动回位）。
        try:
            self.sky_view.set_hud_avoid_rect(None)
        except (AttributeError, RuntimeError):
            pass
        # 夜视纱罩只在星象仪形态用（IDE 里天空自己压红光）；退出时收掉，
        # 免得下次 grab 整页时莫名多一层红。
        veil = getattr(self, "_night_veil", None)
        if veil is not None:
            veil.hide()
        if hasattr(self.sky_view, "set_immersive"):
            self.sky_view.set_immersive(False)
        # 恢复进形态时隐藏的 IDE 控件（全天按钮）
        for wdg in getattr(self, "_hidden_chrome", None) or []:
            try:
                wdg.show()
            except RuntimeError:
                pass
        self._hidden_chrome = []
        self._sync_mode_action()
        # 退出后把焦点交还主窗口，不然键盘还留在已隐藏的天空窗上
        try:
            if self.isVisible():
                self.raise_()
                self.activateWindow()
        except RuntimeError:
            pass
        # _exit_planetarium 上面把 IDE 外壳统一 show 回来了；若用户仍在
        # 专注模式，这里立即重新收起主工具栏/工程读数/天空杂物，避免
        # 「退出星象仪 → 顶上又冒出一整排配置项」。
        self.set_focus_mode(getattr(self, "_focus_mode", True))
        self._sync_fullscreen_btn()
        # 浮层已收起：把页签形态的常驻 ⛶ 摆回右上角（上面在星象仪里收起了
        # 重复入口，不在这里复位就会一直消失）。
        self._position_planetarium_overlay()

    def set_app_mode(self, mode: str) -> None:
        """顶层形态切换入口（IDE / 星象仪）。"""
        if mode == "planetarium":
            self._enter_planetarium()
        else:
            self._exit_planetarium()

    def _toggle_planetarium_mode(self, checked: bool = False) -> None:
        self.set_app_mode(
            "ide" if self._app_mode == "planetarium" else "planetarium")

    def _sync_mode_action(self) -> None:
        act = getattr(self, "_planetarium_action", None)
        if act is not None:
            act.setChecked(self._app_mode == "planetarium")
        esc = getattr(self, "_planetarium_esc", None)
        if esc is not None:
            esc.setEnabled(self._app_mode == "planetarium")
        search_key = getattr(self, "_planetarium_search_key", None)
        if search_key is not None:
            search_key.setEnabled(self._app_mode == "planetarium")

    def _on_escape(self) -> None:
        """Esc 逐层退出当前状态：搜索框 → 图层面板 → AI 回复卡 → 退出星象仪。

        只处理"看得见却点不到"的覆盖层；QDialog 弹窗由 Qt 自身 Esc→reject。
        必须逐层：刚点开「🔍 找星」就按 Esc，人要的是收起搜索，
        不是把整座星象仪关掉（那样还得重新进、重新定位）。
        """
        sv = getattr(self, "sky_view", None)
        try:
            if sv is not None and sv.search_visible():
                sv.hide_search()
                sv.setFocus(Qt.OtherFocusReason)
                return
        except (AttributeError, RuntimeError):
            pass
        layer_btn = getattr(self, "_planetarium_layer_btn", None)
        try:
            if layer_btn is not None and layer_btn.isChecked():
                # setChecked(False) 会走 toggled → 收起浮层；只 hide() 面板
                # 会让按钮停在按下态，下一次点击变成"取消选中"（点不开）。
                layer_btn.setChecked(False)
                return
        except (AttributeError, RuntimeError):
            pass
        card = getattr(self, "_planetarium_ai_card", None)
        if card is not None and card.isVisible():
            card.setVisible(False)
            return
        if getattr(self, "_app_mode", "ide") == "planetarium":
            self.set_app_mode("ide")

    def _read_app_mode_default(self) -> str:
        """读冷启动默认形态；未配置/坏值/读异常一律 ide（不崩、不改旧行为）。"""
        try:
            raw = self.settings.get("app_mode_default", "ide")
        except Exception:
            return "ide"
        return _normalize_app_mode_default(raw)

    def _restore_app_mode(self) -> None:
        """启动恢复上次顶层形态（settings 权威源；读不到/异常回退 IDE）。"""
        try:
            mode = str(self.settings.get("app_mode", "ide") or "ide")
        except Exception:
            mode = "ide"
        if mode == "planetarium":
            self._enter_planetarium()

    def _restore_user_layout(self) -> None:
        """启动时：填充布局下拉、恢复上次 active 布局的页签顺序/比例/可见性。"""
        try:
            self.dock_layout.restore_state()
        except Exception:
            pass
        try:
            self._refresh_layout_combo()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 右栏页签辅助：面板包进无框 QScrollArea 加入 right_tab，并记录
    # <attr_name>_dock = scroll（数据 tap 用 isVisible() 守卫：非当前页签时
    # QStackedWidget 自动隐藏，天然零开销）。
    # ------------------------------------------------------------------
    @staticmethod
    def _relax_label_wrapping(root: QWidget) -> None:
        """把面板里所有 wordWrap 的 QLabel 水平尺寸策略放开。

        Qt 的 QLabel 在 wordWrap=True 时，minimumSizeHint 仍按"最长不可断
        词"给宽度；中文没有空格，一整句被当成一个词，最小宽度就等于整行
        宽。父容器（右栏 / 滚动区）于是被撑到整行宽，超出的部分被窗口裁掉
        —— 用户看到的就是"说明文字右半边没了"。
        设成 Ignored 后宽度由布局给，wordWrap 才真正生效；高度仍按 Preferred
        随换行自适应。
        """
        try:
            from PySide6.QtWidgets import QSizePolicy
            for lab in root.findChildren(QLabel):
                if lab.wordWrap():
                    lab.setSizePolicy(QSizePolicy.Ignored,
                                      QSizePolicy.Preferred)
        except (ImportError, RuntimeError, AttributeError):
            pass

    def _add_right_tab(self, title: str, panel: QWidget,
                       attr_name: Optional[str] = None) -> QWidget:
        """把面板注册成右栏长列里的一节（可折叠）。

        旧实现给每个面板套一层 QScrollArea 当页签；现在整栏只有一根
        QScrollArea（RightColumn），面板直接作为节内容，避免滚动条套滚动条。
        §attr_name 仍指向面板本身（`_dock.isVisible()` 的数据 tap 守卫不变：
        节折叠时 body 隐藏，tap 自然跳过）。
        """
        # 中文长句的换行兜底：QLabel(wordWrap=True) 的 minimumSizeHint 按
        # "最长不可断词"算，中文整句没空格 → 整行宽 → 撑爆右栏再被裁。
        # 在这一个口子上统一放开，所有面板（含以后新增的）都吃到，不用每处记。
        self._relax_label_wrapping(panel)
        self.right_tab.addTab(panel, title)
        # 右栏最小宽度跟着里页面的真实最小宽度走（上限 320：右栏被拖窄时
        # 给横向滚动条，绝不把控制面板裁成一条边）。
        try:
            need = int(panel.minimumSizeHint().width()) + 24
            need = min(need, 320)
            if need > self.right_tab.minimumWidth():
                self.right_tab.setMinimumWidth(need)
        except (AttributeError, RuntimeError, TypeError):
            pass
        if attr_name:
            setattr(self, attr_name, panel)
            # 稳定身份：从 attr_name 推导 panel id（"control_dock" -> "control"）。
            # 落盘/恢复一律按 id 走，绝不按译文 —— 语言切换后译文会变，
            # 用译文当身份会让布局静默丢失（见 DockLayoutManager._tab_key）。
            pid = attr_name[:-5] if attr_name.endswith("_dock") else attr_name
            self.right_tab.tabBar().setTabData(self.right_tab.count() - 1, pid)
        # 右栏跳转菜单跟着节走：以后新增的面板自动出现，不用回来补。
        self._rebuild_right_nav_menu()
        return panel

    def _rebuild_right_nav_menu(self) -> None:
        """让“跳到分组”与右栏当前节的数量、顺序和标题保持一致。

        ``setTabText`` 也会发 ``structureChanged``。签名未变时直接返回；
        真正重排/改名时复用 QAction，绝不 ``menu.clear()`` 同步删除正在
        发射 triggered 的动作。点击回调始终绑定当前 panel，不捕获索引。
        """
        nav = getattr(self, "right_nav", None)
        tabs = getattr(self, "right_tab", None)
        if nav is None or tabs is None:
            return
        menu = nav.menu()
        if menu is None:
            return
        entries = [(tabs.tabText(i), tabs.widget(i))
                   for i in range(tabs.count())]
        signature = tuple((title, id(panel)) for title, panel in entries)
        if signature == getattr(self, "_right_nav_signature", None):
            return

        previous = list(getattr(self, "_right_nav_actions", []))
        valid = []
        for act in previous:
            try:
                act.text()
            except RuntimeError:
                continue
            valid.append(act)
        old_slots = dict(getattr(self, "_right_nav_slots", {}))
        slots = {}
        actions = []
        for index, (title, panel) in enumerate(entries):
            if index < len(valid):
                act = valid[index]
            else:
                act = QAction(title, menu)
            old_slot = old_slots.get(id(act))
            if old_slot is not None:
                try:
                    act.triggered.disconnect(old_slot)
                except (RuntimeError, TypeError):
                    pass
            act.setText(title)
            slot = lambda _checked=False, w=panel, t=title: (
                self._show_right_tab_of(w, title=t))
            act.triggered.connect(slot)
            slots[id(act)] = slot
            actions.append(act)

        # removeAction/addAction 只调整顺序与归属，不销毁 QAction。
        for act in menu.actions():
            menu.removeAction(act)
        for act in actions:
            menu.addAction(act)
        for extra in valid[len(actions):]:
            menu.removeAction(extra)
            extra.deleteLater()
        self._right_nav_actions = actions
        self._right_nav_slots = slots
        self._right_nav_signature = signature

    def _show_right_tab_of(self, panel: QWidget, title: str = "") -> bool:
        """展开并滚到承载该面板的右栏节，并给出可观察的定位确认。"""
        tabs = getattr(self, "right_tab", None)
        if tabs is None or panel is None:
            return False
        for i in range(tabs.count()):
            host = tabs.widget(i)
            if host is panel or (host is not None and
                                 host.findChild(type(panel)) is panel):
                tabs.setCurrentIndex(i)
                name = title or tabs.tabText(i)
                self.statusBar().showMessage(
                    f"已定位到「{name}」分组", MSG_NORMAL)
                return True
        return False

    # ------------------------------------------------------------------
    # 中栏悬浮 AI 命令栏（胶囊形半透明毛玻璃）
    # ------------------------------------------------------------------
    def _build_ai_command_bar(self, parent: QWidget) -> QFrame:
        bar = QFrame(parent)
        bar.setObjectName("aiCommandBar")
        bar.setMinimumHeight(34)
        bar.setMaximumHeight(44)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(8)
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText(
            "问我任何事：这是什么信号？现在能收到什么？那颗星叫什么？")
        self.cmd_input.returnPressed.connect(self._on_cmd_submit)
        lay.addWidget(self.cmd_input, stretch=1)
        self.cmd_mic_btn = QPushButton("🎤")
        self.cmd_mic_btn.setObjectName("iconButton")
        self.cmd_mic_btn.setMinimumSize(26, 26)
        self.cmd_mic_btn.setMaximumSize(32, 32)
        self.cmd_mic_btn.setToolTip("语音输入（未连接麦克风时无操作）")
        self.cmd_mic_btn.clicked.connect(self._on_cmd_mic)
        lay.addWidget(self.cmd_mic_btn)
        # 用主题 token 的常规面板底色，不再做悬浮胶囊（半透明黑压在地图上
        # 既挡内容又与主题割裂，2026-11-10 截图实指）。
        bar.setStyleSheet(
            "QFrame#aiCommandBar {"
            f" background-color: {self._tok('bg_alt', '#1f1f1f')};"
            f" border-top: 1px solid {self._tok('border', '#585c63')};"
            "}"
            "QFrame#aiCommandBar QLineEdit {"
            " background: transparent; border: none;"
            f" color: {self._tok('text', '#ffffff')};"
            "}"
        )
        self._ai_cmd_bar = bar
        self._ai_cmd_bar_ide_style = bar.styleSheet()
        self._ai_cmd_parent = parent
        return bar

    def _style_ai_cmd_bar_for_sky(self) -> None:
        """星象仪形态的命令栏换成夜空胶囊样式（退出时还原 IDE 样式）。

        浮在星空上的输入条如果是 IDE 的整块底色 + 上边框，会像一条贴在
        画面顶部的工具条；胶囊底色半透明、圆角，才和「问一句话」的语义
        一致（Stellarium 的搜索/指令入口同样是浮起的圆角条）。
        """
        bar = getattr(self, "_ai_cmd_bar", None)
        if bar is None:
            return
        bar.setStyleSheet(
            "QFrame#aiCommandBar { background-color: rgba(14,17,24,0.78);"
            " border: 1px solid rgba(255,255,255,0.16); border-radius: 17px; }"
            "QFrame#aiCommandBar QLineEdit { background: transparent;"
            " border: none; color: #EAF1FA; padding: 0 8px; }"
            "QFrame#aiCommandBar QPushButton#iconButton {"
            " background: rgba(255,255,255,0.10);"
            " border: 1px solid rgba(255,255,255,0.20); border-radius: 13px;"
            " color: #EAF1FA; padding: 0; }")

    def _position_ai_cmd_bar(self) -> None:
        """命令栏已在布局里，不再做绝对定位（保留空实现给旧的 Resize 回调）。"""
        return

    def _handle_shortcut_override(self, event) -> bool:
        """Ctrl+C 焦点感知：文本输入控件上放行标准复制，返回 True 表示已接管。

        操作逻辑红线：全局快捷键不得劫持系统惯例。
        """
        if event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_C:
            if _is_text_entry_widget(_focus_widget()):
                event.accept()
                return True
        return False

    def _handle_ui_undo_shortcut(self, event) -> bool:
        from mbdsdr_ai.ui_actions import get_ui_bus
        from PySide6.QtGui import QKeySequence
        if (QKeySequence(event.keyCombination())
                != QKeySequence(_key("layout.undo"))
                or _is_text_entry_widget(_focus_widget())):
            return False
        result = get_ui_bus().undo()
        message = ("已撤销最近一次界面动作" if result.get("ok")
                   else result.get("reason", "撤销失败"))
        self.statusBar().showMessage(message, MSG_NORMAL)
        event.accept()
        return True

    def eventFilter(self, obj, event):  # noqa: N802 (Qt 命名)
        # 只在自己被构造的线程上过滤（2026-11-07 真实闪退根因）。
        #
        # app.installEventFilter(self) 是**应用级**过滤器：任何线程调用
        # QCoreApplication::notify 都会遍历到它——包括 QThread 工作线程里
        # 的事件循环（启动后台枚举/连接线程上线后必现）。PySide 在非 GUI
        # 线程读那个 C++ QEvent 会踩空：实测第 70587 个事件、来自 QThread
        # 线程、obj 是 QVBoxLayout，`event.type()` 直接 access violation，
        # 进程无栈退出（闪退）。
        #
        # 语义上本来也不该接管：控件与布局归 GUI 线程，别的线程的事件不是
        # 我们的。直接放行（连 super() 都不调，避免基类再碰一次 event）。
        if threading.get_ident() != self._event_filter_thread_id:
            return False
        # 已销毁的 C++ 对象（QLayout / QWidget 的 Python 包装还活着）直接放行：
        # 下面任何一次 obj 属性访问、以及 super().eventFilter(obj, …) 都会抛
        # SystemError；异常在事件派发里会变成重入（实测与 PinchZoomMixin.event
        # 交替递归 40+ 层）。isValid 是一次 C 调用，比一次 getattr 便宜。
        if not shiboken6.isValid(obj):
            return False
        # 构造期 8 万次事件：先取一次事件类型，按类型分派后再比对象身份，
        # 不再对每个事件做 4 次 getattr + 重复 event.type()（旧实现占构造 59%）。
        etype = event.type()
        if etype == QEvent.Resize:
            # 命令栏已在布局里（_position_ai_cmd_bar 保留空实现），不再按
            # _ai_cmd_parent 分派：星象仪形态下 _ai_cmd_parent 就是天空槽本身，
            # 那个空操作分支会把天空槽的 Resize 截胡，AI 回复卡永远收不到重排。
            if obj is getattr(self, "_planetarium_sky_slot", None):
                self._position_planetarium_ai_card()
            elif obj is getattr(self, "sky_view", None):
                self._position_all_sky_btn()
                self._position_planetarium_overlay()
            elif (obj is getattr(self, "_no_device_hint", None)
                  or obj is getattr(self, "_spectrum_header", None)):
                # 横幅/频谱标题的宽窄形态按**这一栏自己的**真实宽判定，而
                # 窗口 resizeEvent 里子控件还没拿到新几何（三栏比例、右栏
                # 展开都在其后的布局里落地）。在控件自己收到 Resize（几何
                # 已生效）时补量一次，窗口变宽/变窄都能立刻换成对应形态。
                self._apply_responsive_chrome()
        elif etype == QEvent.DevicePixelRatioChange:
            # DPR 变化后，Qt 不保证把窗口自动带回可见屏。屏幕切换另由
            # QWindow.screenChanged 处理；QEvent.ScreenGeometryChange 在 Qt6
            # 不存在，不能在每个事件里访问它。
            self._schedule_window_screen_reconcile()
        elif etype == QEvent.MouseButtonPress:
            # 星象仪 AI 回复卡：点卡片任意位置收起（卡上另有 11px 提示）。
            card = getattr(self, "_planetarium_ai_card", None)
            if (card is not None and card.isVisible()
                    and (obj is card or obj.parentWidget() is card)):
                card.setVisible(False)
                return True
            # 右栏浮层：点外部收起；点窄条本身不关（那一下是「展开/收起」
            # 的开关，关了又开等于没反应）。
            ov = getattr(self, "_right_overlay", None)
            if ov is not None and ov.isVisible() and isinstance(obj, QWidget):
                strip = getattr(self, "right_strip", None)
                on_strip = strip is not None and (
                    obj is strip or strip.isAncestorOf(obj))
                if not on_strip and obj is not ov and not ov.isAncestorOf(obj):
                    self._close_right_overlay()
        elif etype == QEvent.TouchBegin:
            # 触屏自动适配的运行时补测：Windows 上 Qt 枚举不到触屏设备，
            # 第一根真手指按下就是最硬的证据（不再依赖用户手选"强制触屏"）。
            try:
                touch_manager().note_touch_event()
            except Exception:
                pass
        elif etype == QEvent.KeyPress:
            if self._handle_ui_undo_shortcut(event):
                return True
            # Esc 关闭右栏浮层（浮层不抢焦点，所以只能在这里拦）。
            if (event.key() == Qt.Key_Escape
                    and self._close_right_overlay_if_open()):
                return True
        elif etype == QEvent.WindowStateChange:
            if obj is getattr(self, "_planetarium_window", None):
                self._sync_fullscreen_btn()
        elif etype == QEvent.ShortcutOverride:
            if self._handle_shortcut_override(event):
                return True
        elif etype == QEvent.Enter or etype == QEvent.Leave:
            if obj is getattr(self, "_planetarium_strip", None):
                self._set_planetarium_strip_hover(etype == QEvent.Enter)
        # 不调 super()：基类 eventFilter 没有本项目要用的逻辑，而它是唯一会把
        # 已销毁 obj 的包装再送进 C++ 的入口（SystemError 的抛点）。
        return False

    def resizeEvent(self, event):  # noqa: N802 (Qt 命名)
        super().resizeEvent(event)
        self._apply_responsive_chrome()
        self._schedule_right_column_mode_update()
        self._position_right_overlay()

    def changeEvent(self, event):  # noqa: N802 (Qt 命名)
        """窗口状态变化（全屏/最大化）后同步星象仪按钮文案。

        自动全屏（进星象仪）与手动全屏（F11/按钮）走的是不同入口，
        只有这里能保证三种路径下按钮文案都和真实状态一致。
        """
        super().changeEvent(event)
        if event is not None and event.type() == QEvent.WindowStateChange:
            self._sync_fullscreen_btn()

    def _apply_responsive_chrome(self) -> None:
        """窄窗自适应：次要读数让位，长文案省略但 tooltip 保全文。

        用户红线（2026-11-07）：界面元素必须"活的"——竖屏/窄窗也要能用。
        这里只做两件有确定收益的事，不做花活：

        1. **按优先级保留顶栏字段**（连接 > 频率 > GNSS > 采样率 > 多普勒）：
           窄窗隐藏次要项，而不是把它们压到 19px 宽变成"——"都显示不全。
        2. **横幅单行省略**：``QLabel`` 不换行是刻意的（换行会压频谱高度），
           所以窄窗必须用省略号 + tooltip 全文，不能留半截字。
        """
        try:
            width = int(self.width())
        except RuntimeError:
            return
        # 频谱标题栏：按**这一栏自己的宽度**判断，不看窗口总宽
        # （三栏 splitter 比例会变，窗口宽不等于左栏宽）。窄栏时 RSSI
        # 这个工程读数让位（全文仍在「详细」抽屉），标题用省略号。
        hdr = getattr(self, "_spectrum_header", None)
        if hdr is not None:
            try:
                hw = int(hdr.width())
                self.rssi_label.setVisible(hw >= 340)
                title = getattr(self, "spectrum_title", None)
                if title is not None:
                    # 窄栏用两字短标题，不用 elidedText：中文没有断词点，
                    # 预算一紧就会被整句省略成空白。全文留 tooltip。
                    txt = "频谱显示" if hw >= 340 else "频谱"
                    if title.text() != txt:
                        title.setText(txt)
                    title.setToolTip(
                        "频谱显示区：观察当前调谐波段的实时信号频谱与瀑布历史，"
                        "判断有没有信号、信号强不强；工程读数收在「详细」抽屉")
            except (RuntimeError, AttributeError):
                pass
        for attr, min_w in (("doppler_chip", 1180), ("status_sr", 940)):
            wdg = getattr(self, attr, None)
            if wdg is None:
                continue
            try:
                wdg.setVisible(width >= min_w)
            except RuntimeError:
                pass
        hint = getattr(self, "_no_device_hint", None)
        full = getattr(self, "_no_device_hint_full", "")
        if hint is not None and full:
            try:
                # 可用文本宽 = 标签内容区：QSS padding 3px 8px + 1px 边框
                # ⇒ 水平固定 -18px（实测 258→240、281→263、476→458）。
                # 旧口径 width()-14 比真实内容区多算 4px：MiSans 9pt 下宽形态
                # 267px，会在 904~910 宽选中宽形态却裁掉最后 4px 且**不出省略号**
                # （比截断更糟）。预算必须与真正绘制的区域同口径。
                avail = max(80, hint.width() - 18)
                fmt = hint.fontMetrics()
                # 两套形态按**实际预算**选：宽形态放得下才用；否则回落
                # 窄形态（左栏下限 260 ⇒ 预算地板 240，窄形态 171，不会两者
                # 都放不下）。
                wide = getattr(self, "_no_device_hint_wide_full", "")
                if wide and fmt.horizontalAdvance(wide) <= avail:
                    full = wide
                elided = fmt.elidedText(full, Qt.ElideRight, avail)
                if hint.text() != elided:
                    hint.setText(elided)
                # tooltip 给完整排查（Zadig / 驱动 / 占用），不是短句重复
                hint.setToolTip(getattr(self, "_no_device_hint_detail", "")
                                or full)
            except RuntimeError:
                pass

    def _on_cmd_submit(self) -> None:
        text = self.cmd_input.text().strip()
        if not text:
            return
        self._on_ai_command(text)
        self.cmd_input.clear()

    def _on_cmd_mic(self) -> None:
        """麦克风按钮：无语音识别后端时仅提示，不造假。"""
        self.statusBar().showMessage("语音输入未配置（接麦克风后可用）", MSG_NORMAL)

    # ------------------------------------------------------------------
    # 顶栏（细状态栏）/ 底坞（Home + 模式块 + Now Bar）
    # ------------------------------------------------------------------
    def _build_top_bar(self, parent_layout: QVBoxLayout) -> None:
        """顶部状态条 + 可展开的工程读数抽屉。

        用户口径（2026-11-07）：「核心目标是让页面极简，不是整个软件极简」
        「用户只想看到频谱、看到天空」「人的注意力是有限的」。
        所以常显只留两样：连没连上、现在几点，外加两个能力入口。
        频率/采样率/GNSS/多普勒/发射等工程读数**一个不删**，收进「详细」
        抽屉，点开即见；呼号属于身份配置 →「设置 → 通用 → 操作员呼号」，
        主界面不再放输入框（「关于」里那句「呼号：在设置中配置」终于属实）。
        """
        bar = QWidget()
        bar.setObjectName("topBar")
        bar.setFixedHeight(tokens().SIZE["topbar_h"])
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(12)

        self.status_conn = QLabel("未连接")
        lay.addWidget(self.status_conn)

        # 常驻运行入口：连接 / 断开 / 收听。专注页面只收 QToolBar，不走这里，
        # 所以「插上设备后点上面的那个」永远看得见、点得到。
        for b in (getattr(self, "connect_btn", None),
                  getattr(self, "disconnect_btn", None),
                  getattr(self, "listen_combo", None)):
            if b is not None:
                b.setParent(bar)
                b.setFixedHeight(30)
                lay.addWidget(b)
        lay.addSpacing(8)
        lay.addStretch(1)

        # 兼容垫片：契约测试与旧代码按属性名取它，但主界面不再挂载输入框、
        # 也不连 editingFinished。parent 仍必须是主窗，避免无主顶层残留。
        # 呼号由设置页写入，经 DesktopSettings 变更订阅推到 _apply_callsign。
        self.callsign_edit = QLineEdit(self)
        self.callsign_edit.setMaxLength(16)
        self.callsign_edit.setVisible(False)

        self._focus_btn = QToolButton()
        self._focus_btn.setObjectName("topBarAction")
        self._focus_btn.setCheckable(True)
        self._focus_btn.setText("详细")
        self._focus_btn.setToolTip(
            "展开/收起工程读数（频率 / 采样率 / GNSS / 多普勒 / 发射）")
        self._focus_btn.toggled.connect(self._on_focus_btn_toggled)
        lay.addWidget(self._focus_btn)

        self._float_btn = QToolButton(); self._float_btn.setAccessibleName("自由窗口：弹出面板")
        self._float_btn.setObjectName("topBarAction")
        self._float_btn.setText("⧉")
        self._float_btn.setToolTip(
            "自由窗口：任意面板拖成独立窗口，可多开、可折叠、可归位")
        self._float_btn.clicked.connect(self._show_float_menu)
        lay.addWidget(self._float_btn)

        # 窄屏下 UTC 只留时分秒；完整日期时间进 tooltip，信息不丢。
        self.status_utc = QLabel("UTC --:--:--")
        self.status_utc.setObjectName("statusValue")
        self.status_utc.setToolTip("协调世界时（完整日期时间）")
        lay.addWidget(self.status_utc)
        parent_layout.addWidget(bar)

        # ---- 第二行：工程读数抽屉（默认收起，功能一个不删）----
        self._top_detail = QWidget()
        self._top_detail.setObjectName("topBarDetail")
        # 窄屏高度链收口（2026-11-13 实测，DPR1）：默认态窗口内容最小高
        # 704 = 菜单 37 + 顶栏 56 + 本抽屉 56 + 分栏 422 + 工具栏 53 + 底坞 48
        # + 状态栏 32。本抽屉内容 sizeHint 只有 36（最高控件「发射」36），
        # 是链路里余量最大的一段：减 4px 后仍比 sizeHint 高 16px，不压内容。
        # 不动常驻顶栏 / 底坞（底坞 sizeHint 45，只剩 3px）与天空地板 376。
        self._top_detail.setFixedHeight(max(30, tokens().SIZE["topbar_h"] - 4))
        self._top_detail.setStyleSheet(_detail_bar_css())
        dl = QHBoxLayout(self._top_detail)
        dl.setContentsMargins(16, 0, 16, 0)
        dl.setSpacing(10)

        self.status_freq = QLabel("频率: —")
        self.status_freq.setObjectName("statusValue")
        dl.addWidget(self.status_freq)
        self.status_sr = QLabel("采样率: —")
        self.status_sr.setObjectName("statusValue")
        dl.addWidget(self.status_sr)
        self.status_gps = QLabel("GNSS: 未连接")
        self.status_gps.setObjectName("statusValue")
        dl.addWidget(self.status_gps)

        # 多普勒链路补偿芯片（标称/实际/Δ + 开关；链路指示而非功能页）
        self.doppler_chip = QToolButton()
        self.doppler_chip.setObjectName("statusValue")
        self.doppler_chip.setCheckable(True)
        self.doppler_chip.setChecked(False)
        self.doppler_chip.setText("多普勒 --")
        self.doppler_chip.setToolTip(
            "多普勒链路补偿：存在卫星目标时调谐中心 = 标称频率 + 预测 Δ，"
            "发射上行反向预偏；点击开关补偿（目标失效自动关闭并提示）")
        self.doppler_chip.toggled.connect(self._on_doppler_chip_toggled)
        dl.addWidget(self.doppler_chip)
        self.doppler_readout = QLabel("多普勒: —")
        self.doppler_readout.setObjectName("statusValue")
        self.doppler_readout.setToolTip(
            "多普勒补偿读数：— 表示不是本机施加或施加量未知；"
            "0 Hz 才表示确实算出 0")
        dl.addWidget(self.doppler_readout)
        self.tx_readout = QLabel("发射: —")
        self.tx_readout.setObjectName("statusValue")
        self.tx_readout.setToolTip(
            "发射频点读数：实际发波频率 / 标称频率 / 预偏状态。"
            "— 表示未连接设备或读数未知，绝不表示 0")
        dl.addWidget(self.tx_readout)
        # 发射能力常驻声明（docs/doppler-compensation.md §3.8.2）：
        # 与 PTT 同处「详细」抽屉，按下 PTT 之前必然可见，合规不破。
        self.tx_capability_label = QToolButton()
        self.tx_capability_label.setObjectName("txCapability")
        self.tx_capability_label.setToolButtonStyle(Qt.ToolButtonIconOnly)
        self.tx_capability_label.setFocusPolicy(Qt.StrongFocus)
        self.tx_capability_label.setText("")
        self.tx_capability_label.setAccessibleName("本后端发射能力")
        self.tx_capability_label.setToolTip(
            "说明本设备能不能发射；显示「驱动级已实现」只代表代码支持，"
            "未经真机验证前请谨慎发射")
        self.tx_capability_label.clicked.connect(
            self._show_tx_capability_details)
        dl.addWidget(self.tx_capability_label)
        self._refresh_tx_capability_label()
        self.tx_button = QToolButton()
        self.tx_button.setObjectName("statusValue")
        self.tx_button.setCheckable(True)
        self.tx_button.setText("发射")
        self.tx_button.setToolTip("发射/停止（PTT）：需经人工确认")
        self.tx_button.toggled.connect(self._on_tx_button_toggled)
        self.tx_button.setEnabled(False)
        dl.addWidget(self.tx_button)
        dl.addStretch(1)
        parent_layout.addWidget(self._top_detail)
        self._top_detail.setVisible(False)

    def _build_bottom_dock(self, parent_layout: QVBoxLayout) -> None:
        """底部坞（48px）：Home + 当前解调模式 + 频率 + 待机。

        与顶栏重复的增益 / 带宽 / 设备 / 信号读数收进「详细」，不再在
        明面上和顶栏各写一遍（用户点名的「冗余」「嘎拉马英糟的」）。
        """
        dock = QWidget()
        dock.setObjectName("bottomDock")
        dock.setFixedHeight(48)
        lay = QHBoxLayout(dock)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(16)

        self.home_btn = QPushButton("⌂")
        self.home_btn.setObjectName("iconButton")
        self.home_btn.setMinimumSize(28, 28)
        self.home_btn.setMaximumSize(48, 48)
        self.home_btn.setToolTip("回到频谱主页")
        self.home_btn.clicked.connect(self._go_home)
        lay.addWidget(self.home_btn)

        self.dock_mode_label = QLabel("FM")
        self.dock_mode_label.setObjectName("dockMode")
        self.dock_mode_label.setToolTip(
            "现在使用的解调方式；要切换可用顶栏下拉，"
            "频谱获焦时按 A/N/F/W/C 更直接")
        lay.addWidget(self.dock_mode_label)
        self.dock_freq_label = QLabel("—")
        self.dock_freq_label.setObjectName("dockNow")
        lay.addWidget(self.dock_freq_label)

        # --- 工程读数：默认收起，由「详细」开关控制（对象全保留）---
        self._bottom_detail_widgets = []
        for attr, text in (("status_gain", "增益: —"),
                           ("status_bw", "带宽: —"),
                           ("status_dev", "设备: —"),
                           ("status_rssi", "信号: —")):
            lab = QLabel(text)
            lab.setObjectName("statusValue")
            lay.addWidget(lab)
            setattr(self, attr, lab)
            self._bottom_detail_widgets.append(lab)
        lay.addStretch(1)
        self.status_processing = QLabel("待机")
        self.status_processing.setObjectName("dockHint")
        lay.addWidget(self.status_processing)
        parent_layout.addWidget(dock)

    # ---------------------------------------------------------------- 页面形态
    def set_focus_mode(self, on: bool) -> None:
        """专注页面：收起工程读数，只留频谱/天空 + 最小状态行。

        注意这是**页面**极简，不是软件极简：所有读数、开关、PTT 都还在，
        点一下「详细」全回来；配置项另有「设置」页可慢慢改。
        """
        on = bool(on)
        self._focus_mode = on
        td = getattr(self, "_top_detail", None)
        if td is not None:
            td.setVisible(not on)
        for w in (getattr(self, "_bottom_detail_widgets", None) or []):
            w.setVisible(not on)
        # 主工具栏整条也是「明面上的配置项」：主题 / 语言 / 布局 / 保存 /
        # 删除 / +VFO / 静音 / 录音 / 回放……它们本该收起来慢慢改，不该
        # 一开软件就横在频谱和天空上方。专注时整条收起，点「详细」原样
        # 回来（菜单里的动作也都还在，功能一个不删）。
        for tb in self.findChildren(QToolBar):
            tb.setVisible(not on)
        # IDE 左栏那张天空也是「页面」：14 行信息卡 / 「GNSS 未连接」喊话 /
        # 「请放置 TLE 文件」红字 / 搜索框 / 全天按钮，在星象仪沉浸态里
        # 早就收掉了，专业模式同样不该占着用户的注意力。
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_immersive"):
            sv.set_immersive(on)
        # 「🌐 全天 160°」是 IDE 的视图按钮，压在左下紧凑卡上方；
        # 星象仪形态里早就收了，专注页面同样让位（A 键 / 滚轮仍在）。
        sky_btn = getattr(self, "_all_sky_btn", None)
        if sky_btn is not None:
            # 不再出现：视野信息已挪到底部角标，按钮只留作状态同步的对象。
            sky_btn.hide()
        btn = getattr(self, "_focus_btn", None)
        if btn is not None:
            # 按钮语义是「详细」：checked = 展开 = 非专注
            if btn.isChecked() != (not on):
                btn.blockSignals(True)
                btn.setChecked(not on)
                btn.blockSignals(False)
            btn.setText("收起" if not on else "详细")

    def _on_focus_btn_toggled(self, checked: bool) -> None:
        mode = not bool(checked)
        self.set_focus_mode(mode)
        try:
            self.settings.set("focus_mode", mode)
        except Exception:
            pass

    # ------------------------------------------------------------ 性能档
    def _perf_key(self) -> str:
        """当前性能档 key（未知档回默认，绝不抛）。"""
        try:
            return str(self.settings.get("perf_profile", "eco") or "eco")
        except Exception:
            return "eco"

    def _perf(self) -> dict:
        """当前档位参数；perf_profile 模块不可用时给安全兜底。"""
        if _perf_profile is not None:
            try:
                return _perf_profile(self._perf_key())
            except Exception:
                pass
        # 模块缺失时的安全兜底：实际只有 gnss_poll_ms 被 _perf_gnss_poll_ms
        # 消费；其余字段镜像默认 eco 档，与真实 profile 同形（panel_level 一致）。
        return {"sample_rate_hz": DEFAULT_SAMPLE_RATE_HZ,
                "panel_level": 2, "fft_size": 1024,
                "spectrum_interval_ms": 100, "gnss_poll_ms": 1000}

    def _perf_gnss_poll_ms(self) -> int:
        try:
            return max(200, int(self._perf().get("gnss_poll_ms", 1000)))
        except (TypeError, ValueError):
            return 1000

    def _perf_default_sample_rate(self) -> float:
        """桌面默认连接采样率：按性能档，不是内核 2.4 MS/s 设备基准。"""
        if _perf_sample_rate is not None:
            try:
                return float(_perf_sample_rate(self._perf_key()))
            except Exception:
                pass
        return float(DEFAULT_SAMPLE_RATE_HZ)

    def _startup_sample_rate(self) -> float:
        """启动自动连接的采样率：用户显式选过的优先，否则跟随性能档默认。

        性能档只决定「还没人显式选过」时的默认值。用户已在控制面板/设置里
        选过采样率（``settings.sample_rate_hz`` 且标记 explicit）时不能越权
        覆盖——否则状态栏会拿「显式请求 1.536 MS/s」去和「性能档 2.4 MS/s」
        对比，打出假的「配置请求未生效」（2026-11-22 真机截图实证：设备实际
        跑 2.4、设置里写着 1.536、界面同屏出现三条互斥的采样率）。
        """
        try:
            if self.settings.is_explicit("sample_rate_hz"):
                v = float(self.settings.get("sample_rate_hz", 0.0) or 0.0)
                if math.isfinite(v) and v > 0.0:
                    return v
        except Exception:
            pass
        return float(self._perf_default_sample_rate())

    def _apply_perf_profile(self, key: str, *, announce: bool = True) -> None:
        """切档即时生效：只改 GNSS 轮询 / 频谱刷新间隔与送绘上限。

        **不碰 FFT 点数**——FFT 的唯一真值源是设置里的 ``fft_size``（由
        设置面板经 ``_apply_fft_size`` 下发）。性能档再改一次会与用户显式
        选的 FFT 打架（实测过：fft_size=4096 被档位冲回 1024）。

        不动用户手动选过的采样率档位——性能档只决定「下次连接的默认值」，
        不越权覆盖控制面板里的显式选择，也不重建已连接的流水线（重建会卡住
        UI）。状态栏如实说明哪几项已生效、采样率何时生效。

        announce=False 供启动时静默对齐持久化档位（不是用户切档，不该弹
        「已切到」提示）；GNSS/刷新仍照常生效。
        """
        prof = None
        if _perf_profile is not None:
            try:
                prof = _perf_profile(str(key))
            except Exception:
                prof = None
        if prof is None:
            return
        try:
            if self._gnss_timer is not None:
                self._gnss_timer.setInterval(
                    max(200, int(prof["gnss_poll_ms"])))
        except (AttributeError, RuntimeError, KeyError):
            pass
        # 频谱刷新间隔 / 送绘上限：走频谱面板既有性能接缝
        # set_performance_mode(panel_level)——它只改 plot._timer 刷新间隔与
        # 送绘根数上限，**不改 FFT 点数**（FFT 真值源是 fft_size）。
        try:
            sp = getattr(self, "spectrum", None)
            level = prof.get("panel_level")
            setter = getattr(sp, "set_performance_mode", None)
            if sp is not None and level is not None and callable(setter):
                setter(int(level))
                # 同步面板「性能」下拉到同一档（阻塞信号避免重复触发）：
                # 设置页与频谱工具栏两处性能控件保持一致，不互相打架。
                combo = getattr(sp, "_perf_combo", None)
                if combo is not None:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(int(level))
                    combo.blockSignals(False)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
        if not announce:
            return
        try:
            self.statusBar().showMessage(
                f"性能档已切到「{prof['label']}」：GNSS/频谱刷新已生效；"
                "FFT 点数由频谱工具栏「FFT」下拉决定；"
                f"采样率 {format_sample_rate(prof['sample_rate_hz'])} "
                "将在下次连接时作为默认值",
                MSG_IMPORTANT)
        except Exception:
            pass

    # ------------------------------------------------------------ 收听
    #: 三档收听状态（唯一状态源）：listen / idle / muted
    _LISTEN_STATES = ("listen", "idle", "muted")

    def _on_listen_state_changed(self, index: int) -> None:
        """下拉三档 → 统一状态机（listen / idle / muted）。"""
        key = self.listen_combo.itemData(index)
        self._apply_listen_state(str(key) if key else "idle")

    def _set_listen_combo(self, state: str) -> None:
        """状态 → 下拉（阻断信号，避免回调环）。"""
        combo = getattr(self, "listen_combo", None)
        if combo is None:
            return
        idx = {k: i for i, k in enumerate(self._LISTEN_STATES)}.get(state, 1)
        if combo.currentIndex() != idx:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _apply_listen_state(self, state: str) -> None:
        """三档收听状态机：收听 / 停止解调 / 不收听。

        收听    —— 解调 + 声卡出声；
        停止解调 —— 保持连接，解调线程也停（最省 CPU，频谱照常）；
        不收听  —— 解调继续，声卡静音（给解码/录制/星座图用，不出声）。
        """
        if state not in self._LISTEN_STATES:
            state = "idle"
        player = getattr(self, "_audio_player", None)
        replay_loaded = (getattr(self, "_replay_iq", None) is not None
                         and getattr(self, "_replay_timer", None) is not None)
        if state == "listen" and self._active_sdr_backend is None and not replay_loaded:
            # 没设备还点收听：如实说清楚，不偷偷开一个空流
            self._listen_state = "idle"
            self._listening = False
            self._set_listen_combo("idle")
            self._sync_listen_workers(False)
            self.statusBar().showMessage(
                "还没有连接的 SDR：先点「连接」，再选「收听」", MSG_IMPORTANT)
            return
        if state == "listen" and player is not None:
            try:
                if not player.start():
                    self.statusBar().showMessage(
                        "无音频输出设备：收听已关闭，频谱与录制不受影响。下一步：检查系统默认输出设备或声卡驱动后重启。",
                        MSG_IMPORTANT)
                    self._listen_state = "idle"
                    self._listening = False
                    self._set_listen_combo("idle")
                    self._sync_listen_workers(False)
                    self._pause_replay_for_idle()
                    self._sync_replay_timeline()
                    return
            except Exception as exc:
                if replay_loaded:
                    self._apply_listen_state("idle")
                    self.statusBar().showMessage("回放音频启动失败：请检查输出设备是否可用后重试（详情见日志）", MSG_IMPORTANT)
                    return
        self._listen_state = state
        self._set_listen_combo(state)
        self._listening = state == "listen"
        if state == "listen":
            if player is not None:
                try:
                    player.set_muted(False)
                except Exception:
                    pass
            self._sync_listen_workers(True, muted=False)
            self._resume_replay_after_idle()
            self._set_processing_status("接收中")
            self.statusBar().showMessage(
                "正在收听：解调 + 出声（选「停止解调」可让出 CPU）", MSG_NORMAL)
        elif state == "muted":
            # 静音收听：解调继续，只把声卡静音（解码/录制/星座图仍要数据）
            if player is not None:
                try:
                    player.start()
                    player.set_muted(True)
                except Exception:
                    pass
            self._sync_listen_workers(True, muted=True)
            self._resume_replay_after_idle()
            self._set_processing_status("静音解调")
            self.statusBar().showMessage(
                "不收听：解调继续（供解码/录制/星座图），不出声", MSG_NORMAL)
        else:
            self._sync_listen_workers(False)
            if player is not None:
                try:
                    player.stop()
                except Exception:
                    pass
            paused = self._pause_replay_for_idle()
            self._set_processing_status("待机 · 回放已暂停" if paused else "待机")
            self.statusBar().showMessage(
                "已停止解调：保持连接，解调线程与回放让出 CPU，频谱仍在工作"
                if paused else
                "已停止解调：保持连接，解调线程让出 CPU，频谱仍在工作",
                MSG_NORMAL)
        self._sync_replay_timeline()

    def _pause_replay_for_idle(self) -> bool:
        """「停止解调」时暂停回放：回放也是第二个真解调入口。

        回放走独立的 50 ms 定时器（``_replay_tick`` → ``_demod_and_play``），
        与实时流水线无关；只停 worker 不足以让它停下（2026-11-17 审计 §4 #10）。
        返回是否真的暂停了（用于状态文案）。
        """
        timer = getattr(self, "_replay_timer", None)
        if timer is None or not timer.isActive():
            return False
        try:
            timer.stop()
        except RuntimeError:
            return False
        self._replay_paused_by_idle = True
        return True

    def _resume_replay_after_idle(self) -> None:
        """回到收听/静音：若回放是被「停止解调」暂停的，从原位置继续。"""
        if not getattr(self, "_replay_paused_by_idle", False):
            return
        self._replay_paused_by_idle = False
        timer = getattr(self, "_replay_timer", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def _listen_flags(self):
        """当前三档状态 → (是否跑解调, 是否静音)。

        单一判定点：状态机与流水线重建都走这里，避免"重建后静音态被误停"
        或"停止解调被误开"两种漂移。
        """
        state = getattr(self, "_listen_state", "idle")
        return state in ("listen", "muted"), state == "muted"

    def _sync_listen_workers(self, on: bool, muted: bool = False) -> None:
        """把收听态推给流水线里全部解调 worker（含主听/次听）。

        on=False   → 连解调都不跑（停止解调，省 CPU）；
        on=True    → 主听解调；muted=True 时只解调不写声卡。
        主听是 ``_main_vfo_id``（可能不是 _demod1），不能再按属性名写死。
        """
        pipe = getattr(self, "_pipeline", None)
        if pipe is None:
            return
        primary_id = getattr(self, "_main_vfo_id", None)
        vfo_workers = getattr(self, "_vfo_workers", {}) or {}
        primary_worker = vfo_workers.get(primary_id) if primary_id else None
        for attr in ("_demod1", "_demod2"):
            w = getattr(pipe, attr, None)
            if w is None:
                continue
            if primary_worker is not None:
                is_primary = w is primary_worker
            else:
                is_primary = (attr == "_demod1")
            setter = getattr(w, "set_audio_enabled", None)
            if callable(setter):
                try:
                    setter(bool(on) and is_primary)
                except (RuntimeError, TypeError):
                    pass
            muter = getattr(w, "set_muted", None)
            if callable(muter):
                try:
                    muter(bool(muted) and is_primary)
                except (RuntimeError, TypeError):
                    pass
        # idle 时连 splitter → VFO 的逐帧拷贝也停掉（SDR++：停止解调后不再为
        # 解调做任何工作）。只停 worker 不够：每帧仍有一次 128 KiB 的 memcpy。
        enable = getattr(pipe, "set_demod_enabled", None)
        if callable(enable):
            try:
                enable(bool(on))
            except (RuntimeError, TypeError):
                pass

    def _on_setting_changed(self, key: str, value) -> None:
        """设置页 / 导入 / 恢复默认 / 代码直接 set 的统一即时生效入口。"""
        if key == "callsign":
            self._apply_callsign(str(value or ""))
        elif key == "focus_mode":
            self.set_focus_mode(bool(value))
        elif key == "free_float_panels":
            self.set_free_float_enabled(bool(value))
        elif key == "perf_profile":
            self._apply_perf_profile(str(value))
        elif key in ("gnss_port", "gnss_baudrate"):
            _old_gnss = (str(getattr(self, "_gnss_port", "") or ""), getattr(self, "_gnss_baudrate", 9600)); self._gnss_port = str(self.settings.get("gnss_port", "") or "")
            try: self._gnss_baudrate = int(self.settings.get("gnss_baudrate", 9600) or 9600)
            except (TypeError, ValueError): self._gnss_baudrate = 9600
            _changed = (self._gnss_port, self._gnss_baudrate) != _old_gnss; _gnss = getattr(self, "_gnss", None)
            if _changed and _gnss is not None: self._gnss_auto_generation = getattr(self, "_gnss_auto_generation", 0) + 1; self._gnss_auto_tries = 0; _tmr = getattr(self, "_gnss_retry_timer", None); _tmr is not None and _tmr.stop(); _stp = getattr(_gnss, "stop", None); (getattr(_gnss, "started", False) or getattr(_gnss, "is_connected", False)) and callable(_stp) and _stp()
            if _gnss is not None and not getattr(self, "_gnss_auto_disabled", False) and os.environ.get("MBDSDR_OFFLINE") != "1" and (_changed or not getattr(_gnss, "is_connected", False)): self._auto_connect_gnss_async()

    def _apply_callsign(self, cs: str) -> None:
        """把设置里的呼号同步给兼容垫片与天空视图（页面不再常驻展示）。"""
        cs = str(cs or "").strip()
        edit = getattr(self, "callsign_edit", None)
        if edit is not None:
            try:
                edit.blockSignals(True)
                edit.setText(cs)
            finally:
                edit.blockSignals(False)
        try:
            self.sky_view.set_callsign(cs)
        except Exception:
            pass

    # ---------------------------------------------------------------- 常驻能力矩阵
    def _build_capability_drawer(self) -> None:
        """对齐原型 ``#capDrawer``：能力位从真实事实源生成，常驻可折叠。"""
        # 内核常驻：无 API Key 时也把工具注册表 / Hooks / 编排器装载起来，
        # 否则能力矩阵只能对着一个 None 说"没有"（实测离线构造可得 496 个
        # 真实工具）。模型只是 Agent 的一个部件，不是 Agent 本身。
        # 但这套装载要在内存里造几百个工具对象，构造期/事件循环首拍做都会
        # 直接顶后主窗口首帧（P0-15）。改为能力矩阵**首次打开**时才建（见
        # `_show_capability_drawer`）：默认收起、默认隐藏的元信息面板，
        # 不该为它推迟启动。
        try:
            from capability_drawer import CapabilityDrawer
        except ImportError:
            self._cap_panel = None
            self._cap_body = None
            return
        host = self.centralWidget() or self
        body = CapabilityDrawer(host=self)
        body.capability_activated.connect(self._on_capability_activated)
        panel = FloatingPanel(
            key="capability_matrix",
            title="◧ 能力矩阵 · 事实源自动生成",
            payload=body, host=host,
            on_return=self._hide_capability_drawer)
        panel.resize(340, 240)
        panel.move(18, max(24, host.height() - 300))
        # 用户口径（2026-11-10）：「这小框咋的？单独拿出来卖单的啊」——
        # 这块面板上次被 ⤢ 弹出并折叠后，detached/collapsed 一起落盘，每次
        # 启动都还原成一条没有主窗口当宿主的顶层黑条（主窗口最小化它还在
        # 桌面上）。启动一律收回画布内；本次会话里仍可手动 ⤢ 弹出。
        panel.attach_to_canvas()
        if not getattr(panel, "_collapsed", False):
            panel.toggle_collapse()      # 默认只留一条标题
        # 默认不摆出来：收进主窗口后它仍是浮层，340×34 的标题条正好压在频谱
        # 左上角，盖住「更多」工具栏和 dB 轴顶端刻度（2026-11-11 实拍）。
        # 能力矩阵是元信息（工具/Hooks/编排），不是射频工作面，要看看的时候
        # 从「面板 → 能力矩阵（◧ 事实源）」打开，不再默认占着仪表。
        panel.hide()
        self._cap_panel = panel
        self._cap_body = body
        self._cap_kernel_ready = False   # 首次打开能力矩阵时才装载内核
        # 内核与刷新都推迟到首次打开：这里不再排 1500 ms 的延迟刷新，
        # 否则启动后仍会白装一次内核又刷一遍空态。


    def _ensure_agent_kernel(self) -> None:
        """确保 AI 内核在进程里真实存在（不依赖是否配置了 API Key）。"""
        panel = getattr(self, "ai_panel", None)
        if panel is None or getattr(panel, "agent", None) is not None:
            return
        try:
            panel.init_agent()
        except Exception:
            pass
        try:
            panel._refresh_live_bar()
        except Exception:
            pass

    def _refresh_capability_drawer(self) -> None:
        body = getattr(self, "_cap_body", None)
        if body is not None:
            try:
                body.refresh()
            except Exception:
                pass

    def _show_capability_drawer(self) -> None:
        panel = getattr(self, "_cap_panel", None)
        if panel is None:
            return
        # 首次打开才装载 Agent 内核（P0-15）：构造期与首拍都不碰这堆工具
        # 对象；后续打开直接复用已有内核，不重复装载。
        if not getattr(self, "_cap_kernel_ready", False):
            self._ensure_agent_kernel()
            self._cap_kernel_ready = True
        self._refresh_capability_drawer()
        panel.show()
        panel.raise_()
        act = getattr(self, "_cap_action", None)
        if act is not None:
            act.setChecked(True)

    def _toggle_capability_drawer(self, on: bool) -> None:
        """「面板 → 能力矩阵」开关：收起后必须还能从这里再打开。"""
        if on:
            self._show_capability_drawer()
        else:
            self._hide_capability_drawer()

    def _hide_capability_drawer(self) -> None:
        panel = getattr(self, "_cap_panel", None)
        if panel is not None:
            was_visible = panel.isVisible()
            panel.save_geometry()
            panel.hide()
            act = getattr(self, "_cap_action", None)
            if act is not None:
                act.setChecked(False)
            # 抽屉本来就关着时点「⤶」界面一个字不变——用户会以为按钮没接上。
            # 给一句回执，说清「本来就没开」而不是「点了没反应」。
            self.statusBar().showMessage(
                "已收起能力抽屉" if was_visible else "能力抽屉本来就未打开",
                MSG_NORMAL)
            return
        self.statusBar().showMessage("能力抽屉不可用（尚未创建）", MSG_NORMAL)

    def _on_preview_sky_requested(self) -> None:
        """「先看看示例天空」：只给天空图一个**明确标注过**的示例站址。

        诚实边界（与 test_no_sim_regression 同一口径）：
        - 不写 ``_observer_lat/_observer_lon``：配置里仍然是「未定位」，
          GNSS 来 fix 或用户在设置里手填，都会覆盖它；
        - 不启动卫星过境 / 多普勒闭环（示例点不能算真实过境）；
        - ``set_site_note`` 常显标注，沉浸卡位置行写「示例位置 · 未校准」；
        - 星表、投影、天文计算全是真的，只是观测点不是用户实际位置，且说清楚。
        """
        lat, lon = _preview_site()
        self._observer_source = "preview"
        self.sky_view.set_observer(lat, lon)
        # 时间不在这里动：Stellarium 的「切到晚上」是 ☾ 今夜 一颗独立按钮
        # （按真实太阳高度求 JD，明写观测条件），不藏在"选位置"里偷偷跳。
        self.sky_view.set_site_note(_PREVIEW_SITE_NOTE)
        # 示例位置同样要真实历表：太阳高度决定白天是否隐藏恒星层。没有
        # 它，正午打开会被"太阳高度未知→不假装是白天"放行，画出一片假星空。
        # 卫星/天体都按示例点真实 sgp4 算，位置口径仍由 site_note 标注。
        try:
            if self.sat_tracker is None:
                self.sat_tracker = SatelliteTracker(self.sky_view, lat, lon)
            else:
                self.sat_tracker.set_location(lat, lon)
            self._bind_sky_catalog()
        except Exception:
            pass
        try:
            self.sky_view.update()
        except Exception:
            pass

    def _on_sky_question(self, text: str) -> None:
        """星图点星 → 把问题放进对话栏。不自动发送、不切换用户视角。"""
        ci = getattr(self, "cmd_input", None)
        if ci is not None and (getattr(self, "_app_mode", "ide") ==
                               "planetarium" or ci.isVisible()):
            ci.setText(str(text))
            ci.setFocus()
            return
        try:
            self.ai_panel._send_quick_command(str(text))
            tabs = getattr(self, "right_tab", None)
            if tabs is not None:
                for i in range(tabs.count()):
                    host = tabs.widget(i)
                    if host is not None and host.findChild(
                            type(self.ai_panel)) is not None:
                        tabs.setCurrentIndex(i)
                        break
            self.ai_panel.input_field.setFocus()
        except Exception:
            pass

    def _on_capability_activated(self, name: str) -> None:
        """点能力位只把名字送进 AI 输入栏，不预制流程、不自动执行。"""
        text = "帮我用「%s」能力：" % str(name)
        ci = getattr(self, "cmd_input", None)
        if ci is not None and getattr(self, "_app_mode", "ide") == "planetarium":
            ci.setText(text)
            ci.setFocus()
        else:
            # IDE 形态：AI 输入唯一入口是右栏「AI 助手」面板。
            try:
                self.ai_panel.input_field.setText(text)
                self.ai_panel.input_field.setFocus()
                self._show_right_tab_of(self.ai_panel)
            except (AttributeError, RuntimeError):
                pass
        self._show_capability_drawer()

    # ---------------------------------------------------------------- 自由窗口
    _FLOAT_OPEN_KEY = "floating/open_panels"

    def _float_settings(self) -> QSettings:
        return QSettings("MBDSDR", "Desktop")

    def _persist_float_keys(self, keys=None) -> None:
        """记下「哪些面板现在是弹出的」，几何由 FloatingPanel 自己存。"""
        ks = list(keys if keys is not None else self._float_windows.keys())
        try:
            self._float_settings().setValue(self._FLOAT_OPEN_KEY, ks)
        except Exception:
            pass

    def _restore_float_panels(self) -> None:
        """按稳定 key（tabData）还原上次弹出的面板与各自位置。"""
        if not getattr(self, "_free_float_enabled", True):
            return
        try:
            keys = self._float_settings().value(self._FLOAT_OPEN_KEY, []) or []
        except Exception:
            return
        if isinstance(keys, str):
            keys = [keys]
        for key in (str(k) for k in keys):
            if key in self._float_windows:
                continue
            for which, tabs in (("left", getattr(self, "left_tab", None)),
                                ("right", getattr(self, "right_tab", None))):
                if tabs is None:
                    continue
                for i in range(tabs.count()):
                    try:
                        if self._float_key(which, tabs, i) == key:
                            self._pop_out_tab(which, i, restore=True)
                            break
                    except Exception:
                        continue

    def set_free_float_enabled(self, on: bool) -> None:
        """自由窗口总开关：关掉时所有弹出面板归位，回到固定三栏。"""
        self._free_float_enabled = bool(on)
        btn = getattr(self, "_float_btn", None)
        if btn is not None:
            btn.setVisible(bool(on))
        if not on:
            # 关总开关只是收起，不清用户记住的摆位；下次打开还能还原。
            self._return_all_panes(persist=False)
        else:
            QTimer.singleShot(0, self, self._restore_float_panels)

    def _float_key(self, which: str, tabs, index: int) -> str:
        """按页签的稳定 id（tabData）寻址，切语言/重建页签也不会串位。"""
        try:
            data = tabs.tabBar().tabData(index)
        except Exception:
            data = None
        return "%s:%s" % (which, data if data else index)

    def _show_float_menu(self) -> None:
        """用户想看哪块就弹出哪块，能同时开好几块，位置各自记住。

        用户 2026-11-08：「像真实桌面，电脑可以放左边也可以挪右边、
        挪上面，其他放别的东西」「用户想看啥就让他看啥，别老给他决定」。
        所以粒度从「整栏」降到「单个页签」，不再替用户预设能开几个。
        """
        menu = QMenu(self)
        for which, tabs, label in (
                ("left", getattr(self, "left_tab", None), "左栏 · 天空/频谱"),
                ("right", getattr(self, "right_tab", None), "右栏 · 控制台")):
            if tabs is None:
                continue
            sub = menu.addMenu(label)
            for i in range(tabs.count()):
                title = tabs.tabText(i)
                key = self._float_key(which, tabs, i)
                if key in self._float_windows:
                    act = sub.addAction("归位  " + title)
                    act.triggered.connect(
                        lambda _c=False, k=key: self._return_panel(k))
                else:
                    act = sub.addAction("弹出  " + title)
                    act.triggered.connect(
                        lambda _c=False, w=which, n=i: self._pop_out_tab(w, n))
        menu.addSeparator()
        # 2026-11-09: 原写成 _return_all_panels（多一个 l），方法真名是
        # _return_all_panes —— 点了「全部归位」必抛 AttributeError。
        menu.addAction("全部归位", self._return_all_panes)
        # popup() 而非 exec()：exec 是模态事件循环，offscreen/自动化环境下
        # 永不返回（2026-11-09 faulthandler 实测 UI 交互守卫卡在「按钮 ⧉」
        # 6 分钟，栈尖就在这一行）。返回值本来没用，popup 在同样位置弹出、
        # 点菜单项同样触发 action，用户体验不变，但不会拖死无人值守验收。
        menu.popup(self._float_btn.mapToGlobal(
            QPoint(0, self._float_btn.height())))

    def _pop_out_tab(self, which: str, index: int,
                     restore: bool = False) -> None:
        """把某一个页签整体拖成独立自由窗口，原位留占位保住页签序号。"""
        tabs = getattr(self, "left_tab", None) if which == "left" \
            else getattr(self, "right_tab", None)
        if tabs is None or index < 0 or index >= tabs.count():
            return
        key = self._float_key(which, tabs, index)
        if key in self._float_windows:
            return
        payload = tabs.widget(index)
        if payload is None:
            return
        text = tabs.tabText(index)
        try:
            data = tabs.tabBar().tabData(index)
        except Exception:
            data = None
        placeholder = QWidget()
        placeholder.setObjectName("tabPlaceholder")
        placeholder.setMinimumWidth(0)
        tabs.removeTab(index)                 # removeTab 不删 widget，只脱管
        tabs.insertTab(index, placeholder, text)
        try:
            tabs.tabBar().setTabData(index, data)
        except Exception:
            pass
        host = self.centralWidget() or self
        panel = FloatingPanel(
            key=key, title=text, payload=payload, host=host,
            on_return=lambda k=key: self._return_panel(k))
        # 首次弹出才级联摆放；QSettings 里已有几何时 FloatingPanel 构造时
        # 就已经还原到用户上次拖到的位置，绝不覆盖（「摆完能记住」）。
        try:
            saved_pos = self._float_settings().value(
                "floating_panel/%s/pos" % key)
        except Exception:
            saved_pos = None
        if not restore and saved_pos is None:
            n = len(self._float_windows)
            panel.move(max(24, host.width() - panel.width() - 48 - n * 28),
                       min(max(24, 70 + n * 28),
                           max(24, host.height() - 220)))
            panel.save_geometry()
        self._float_windows[key] = dict(
            panel=panel, tabs=tabs, index=index, placeholder=placeholder,
            text=text, data=data)
        # 页签被摘出主窗，焦点链少了一整棵子树——重排一次，别让 Tab 从
        # 缺口旁边直接跳走。放到下一拍：insertTab/removeTab 的入链已完成。
        QTimer.singleShot(0, self, self._setup_tab_order)
        if not restore:
            self._persist_float_keys()

    def _return_panel(self, key: str, persist: bool = True) -> None:
        info = self._float_windows.pop(key, None)
        if info is None:
            # 该面板本来就在三栏里：归位是幂等动作，但点完界面一个字不变
            # 会被当成按钮坏了（UI 交互守卫专抓这类「假活」）。
            # 给一句明确回执，说清「没做事」而不是「没反应」。
            self.statusBar().showMessage("该面板已在原位，无需归位", MSG_NORMAL)
            return
        panel = info["panel"]
        payload = panel.take_payload()
        tabs, idx = info["tabs"], info["index"]
        try:
            tabs.removeTab(idx)
            tabs.insertTab(idx, payload, info["text"])
            tabs.tabBar().setTabData(idx, info["data"])
            tabs.setCurrentIndex(idx)
        except RuntimeError:
            pass
        ph = info["placeholder"]
        ph.setParent(None)
        ph.hide()
        panel.hide()
        panel.setParent(None)
        # 页签已回到主窗焦点链：重跑一次，把「弹出期间被绕过的」那一段接回去。
        QTimer.singleShot(0, self, self._setup_tab_order)
        # 不用 deleteLater()：on_return 闭包还持有 panel 的 Python 引用，
        # 强删会让 C++ QVBoxLayout 比 Python 包装先走，退出时抛
        # "Internal C++ object already deleted"。交给 GC 按引用计数收。
        if persist:
            self._persist_float_keys()
        # 归位成功的回执：用户按了「⤶」就得看到面板确实回去了。
        self.statusBar().showMessage(f"已归位「{info.get('text') or key}」",
                                     MSG_NORMAL)

    def _return_all_panes(self, persist: bool = True) -> None:
        for key in list(self._float_windows):
            self._return_panel(key, persist=False)
        if persist:
            self._persist_float_keys()

    def _vsep(self) -> QLabel:
        sep = QLabel("|")
        sep.setObjectName("dockHint")
        return sep

    def _build_status_bar(self):
        """构建底部 QStatusBar——仅用于瞬态消息（showMessage）。

        常驻射频字段（连接/频率/采样率/带宽/增益/设备/信号/GPS/UTC/呼号/
        Home/模式块/Now Bar）已搬到顶栏 _build_top_bar 与底坞 _build_bottom_dock。
        这里只保留一个极薄的 QStatusBar 供各处 self.statusBar().showMessage() 使用，
        不展示假数据。
        """
        status_bar = QStatusBar()
        self.setStatusBar(status_bar)
        # 「查看怎么办 →」：只在带上 error_catalog code 的错误消息里出现；
        # 普通瞬态消息（messageChanged）自动清掉旧链接，绝不指向过期错误。
        self._remedy_link = RemedyLinkLabel(status_bar)
        status_bar.addPermanentWidget(self._remedy_link)
        # 「查看诊断 →」：持久化错误（配置/书签/布局…）写盘失败时出现。
        # 与「查看怎么办」共用同一套链接机制与键盘回车路径。
        self._diagnostics_link = build_diagnostics_link(status_bar)
        status_bar.addPermanentWidget(self._diagnostics_link)
        status_bar.messageChanged.connect(
            lambda _text: self._clear_status_links())

    def _clear_status_links(self) -> None:
        self._remedy_link.clear_code()
        self._diagnostics_link.clear_code()

    def _show_persistence_error_status(self, text: str,
                                       timeout: int = MSG_IMPORTANT) -> None:
        """持久化错误 → 状态栏 + 「查看诊断 →」，两步内可到诊断页。

        这类错误不会弹窗，提示超时后消息就没了；必须在提示还在时给一个
        可点入口，否则用户看到「已备份为 …」也无处继续查。
        """
        self.statusBar().showMessage(text, timeout)  # 先触发 messageChanged 清旧链接
        link = getattr(self, "_diagnostics_link", None)
        if link is not None:
            link.set_diagnostics(self._show_diagnostics_panel)

    def _show_error_status(self, text: str, code=None, timeout: int = MSG_IMPORTANT):
        """状态栏错误消息 + 可点的「查看怎么办」入口（无条目则不出链接）。"""
        self.statusBar().showMessage(text, timeout)  # 先触发 messageChanged 清旧链接
        self._status_hold = (str(text), time.monotonic() + timeout / 1000.0)
        if code:
            self._remedy_link.set_code(code)

    def _hold_status(self, text: str, timeout: int = MSG_IMPORTANT) -> None:
        """写一条「挡住后台低优先级播报」的关键状态（设备/连接/掉线/发射）。

        状态栏只有一个消息位。自动星历刷新是开窗后 1.5 s 才回来的后台维护，
        结果会顶掉用户此刻正在读的关键消息——2026-11-17 全量套件实测：
        离线 TLE 失败文案覆盖了「切换失败…已恢复原设备」，回滚结论直接消失。
        关键消息在这里登记展示窗口，``_status_hold_active`` 据此让后台自动
        播报（``_tle_update_auto``）让位；用户手动触发的播报不受影响。
        """
        self.statusBar().showMessage(text, timeout)
        self._status_hold = (str(text), time.monotonic() + timeout / 1000.0)

    def _status_hold_active(self) -> bool:
        """关键消息仍在展示窗口内、且没被别的消息换掉。"""
        hold = getattr(self, "_status_hold", None)
        if hold is None or time.monotonic() >= hold[1]:
            return False
        try:
            return self.statusBar().currentMessage() == hold[0]
        except (RuntimeError, AttributeError):
            return False

    def _notify_error(self, code, *, fields=None, text=None, suggestion=None,
                      retry=None, timeout_ms=None) -> bool:
        """非模态通知条入口：有 remedy 才显示，无 remedy 只进日志。

        与 ``_show_error_status``（瞬态状态栏，几秒后消失）互补：这条常驻到
        用户关闭，且带 ``error_catalog.suggestion()`` 的下一步动作与
        「查看怎么办」按钮。返回是否真的显示。
        """
        bar = getattr(self, "notification_bar", None)
        if bar is None:
            return False
        return bar.notify(code, fields=fields, message=text,
                          suggestion=suggestion, retry=retry,
                          timeout_ms=timeout_ms)

    def _show_error_dialog(self, icon, title: str, text: str, code=None):
        """有正文的错误：能非模态就不打断。

        有码且有 remedy 的错误走通知条（顶部常驻 + 建议 + 查看怎么办）；
        没有码、或码没有帮助条目时退回原来的模态框（并保留链接），
        保证「认不出的错误」不会被静默吞掉。
        """
        bar = getattr(self, "notification_bar", None)
        if bar is not None and code:
            level = {QMessageBox.Critical: "error",
                     QMessageBox.Warning: "warning",
                     QMessageBox.Information: "info"}.get(icon, "error")
            if bar.notify(code, message=f"{title}：{text}", level=level):
                return
        box = QMessageBox(icon, title, text, QMessageBox.Ok, self)
        box.setDefaultButton(QMessageBox.Ok)
        if code:
            attach_remedy_link(box, code)
        box.exec()

    def _go_home(self):
        """主页按钮：切回频谱 Tab。"""
        tab = getattr(self, "left_tab", None)
        if tab is None:
            return
        for i in range(tab.count()):
            if "频谱" in tab.tabText(i):
                tab.setCurrentIndex(i)
                # 已经在频谱页时 setCurrentIndex 是幂等的，界面零变化：
                # 用户会以为这颗按钮是死的，交互审计也会判假活。给回执。
                self.statusBar().showMessage("已回到频谱主页", MSG_NORMAL)
                return

    # ------------------------------------------------------------------
    # 视觉常量：全部从 tokens 单例取色，不在业务代码散落 magic hex。
    # ------------------------------------------------------------------
    @staticmethod
    def _tok(name: str, default: str = "") -> str:
        """从 tokens.COLORS 取一个语义色（取不到回退 default，绝不崩）。"""
        try:
            return tokens().COLORS.get(name, default)
        except Exception:
            return default

    def _restyle_hint_banner(self) -> None:
        """无设备横幅跟随当前主题（深色下不再是一块米黄补丁）。

        语义色取当前主题的 bg_alt（底）/ text_secondary（字）/ danger（描边）：
        横幅是"提示"不是"弹窗"，用中性底 + 一道警示色描边，既不糊脸也看得见。
        """
        lbl = getattr(self, "_no_device_hint", None)
        if lbl is None:
            return
        try:
            theme = get_theme(getattr(self, "_current_theme", DEFAULT_THEME))
            c = theme.colors
        except Exception:  # noqa: BLE001 - 取不到主题就保持现状，不阻断启动
            return
        bg = c.get("bg_alt", c["bg"])
        fg = c.get("text_secondary", c["text"])
        edge = c.get("danger", c.get("primary", c["text"]))
        lbl.setStyleSheet(
            f"QLabel {{ background-color:{bg}; color:{fg};"
            f" border:1px solid {edge}; border-radius:8px;"
            # padding 3px + 1px 边框 = 原来的 4px 内边距，横幅总高不变。
            # 横幅在频谱控件上方，高 1px 频谱就矮 1px（基线 320x296 实测），
            # 加边框必须从 padding 里扣回来，否则布局连锁漂移。
            f" padding:3px 8px; font-size:{qss_font_size(9)}; }}")

    def _connect_button_qss(self) -> str:
        """主操作（连接）按钮高亮 QSS——强调色取自**当前主题**，不写死 hex。

        原来固定取 `light_accent`（浅色的橙），深色主题下连接按钮是整屏唯一的
        暖橙块，和 #919cac 的深色强调色系对不上。
        """
        try:
            c = get_theme(getattr(self, "_current_theme", DEFAULT_THEME)).colors
        except Exception:  # noqa: BLE001 - 取不到就用兜底色，不阻断
            c = {}
        accent = c.get("primary") or self._tok("light_accent", "#C4845C")
        hover = c.get("accent_hover") or accent
        fg = _primary_ink(c) if c else self._tok("text_primary", "#FFFFFF")
        return (
            f"QPushButton {{ background-color:{accent}; color:{fg};"
            f" font-weight:600; padding:0 14px; }}"
            f"QPushButton:hover {{ background-color:{hover}; }}")

    def _conn_label_qss(self, connected: bool, highlighted: bool = False) -> str:
        """工具栏连接状态文字色：已连=成功绿，未连=主题字色。"""
        if connected:
            return f"color: {self._tok('success', '#6BA89A')}; font-weight: 600;"
        if highlighted:
            return f"color: {self._tok('light_accent', '#C4845C')}; font-weight: 600;"
        return "font-weight: 600;"

    def _create_panel(self, panel_id: str):
        """按 ``PanelRegistry`` 里声明的工厂构造面板控件。

        工厂缺失/返回 None 视为接线错误立即报出——静默返回 None 会在后面
        某行 ``None.connect(...)`` 处炸掉，报错点离真正原因很远。
        """
        widget = registry().create(panel_id)
        if widget is None:
            raise RuntimeError(
                f"面板 {panel_id!r} 未在 panel_registry 声明可用的构造工厂")
        return widget

    def _create_optional_panel(self, panel_id: str):
        """构造「可选依赖」面板：工厂缺失立刻报错，依赖缺失才降级为 None。

        与 ``_create_panel`` 的区别只在 None 的语义：这里 None 表示
        ``_optional_factory`` 真的造不出来（模块/类缺失），宿主跳过该页签；
        而注册表里没有这个 id、或没声明工厂，是接线错误，必须当场炸。
        """
        spec = registry().get(panel_id)
        if spec is None or spec.factory is None:
            raise RuntimeError(
                f"面板 {panel_id!r} 未在 panel_registry 声明可用的构造工厂")
        return spec.factory()

    def _create_sky_widget(self):
        """创建星象仪模式 widget：工厂声明在 panel_registry（rf_sky）。

        路B（星空组）在 rf_sky_view.py 暴露 ``create_sky_widget()`` 时优先用
        它，缺失则回退 RFSkyView——两条路的判断都在
        ``panel_registry._sky_factory``，本方法只做转发，保留这个名字供
        性能探针/历史调用点定位。
        """
        return self._create_panel("rf_sky")

    def _set_processing_status(self, text: str):
        """更新底 Dock 的"正在处理"指示（录制/回放/流水线）。无设备由调用方置灰。"""
        try:
            self.status_processing.setText(text)
        except Exception:
            pass

    def _demod_frames(self) -> int:
        """主/次解调 worker 的累计解调帧数（读不到就当 0）。"""
        pipe = getattr(self, "_pipeline", None)
        total = 0
        for attr in ("_demod1", "_demod2"):
            w = getattr(pipe, attr, None)
            total += int(getattr(w, "frames_demod", 0) or 0)
        return total

    def _show_demod_fps(self, fps: int) -> None:
        """底坞状态位显示每秒解调帧数：停止解调时必须读到 0。

        只写「待机」两个字的旧实现无法反驳——用户没法分辨是真停还是只静音
        （2026-11-17 审计 §8）。积压提示（8 s）优先，不被 1 Hz 刷新顶掉。
        """
        if time.monotonic() < getattr(self, "_buffer_warn_until", -math.inf):
            return
        state = getattr(self, "_listen_state", "idle")
        if state == "listen":
            text = f"接收中 · 解调 {fps} 帧/s"
        elif state == "muted":
            text = f"静音解调 · {fps} 帧/s"
        elif getattr(self, "_replay_paused_by_idle", False):
            text = "待机 · 回放已暂停"
        else:
            text = f"待机 · 解调 {fps} 帧/s"
        self._set_processing_status(text)

    def _update_utc_clock(self):
        """每秒刷新顶部 UTC 时间（窄屏只显示时分秒，完整日期在 tooltip）。"""
        try:
            utc = QDateTime.currentDateTimeUtc()
            self.status_utc.setText("UTC " + utc.toString("HH:mm:ss"))
            self.status_utc.setToolTip(
                "协调世界时 " + utc.toString("yyyy-MM-dd HH:mm:ss"))
        except Exception:
            pass

    def _update_status_bar(self):
        """统一从后端状态刷新底部状态栏射频字段。

        无后端 / 后端异常时全部显「—」；绝不保留旧值或编造数值。
        由 _poll_sdr_iq 节流调用（约每 500ms），也可在连接/断开时手动触发。
        """
        backend = self._active_sdr_backend
        if backend is None:
            for lbl, txt in (
                (self.status_freq, "频率: —"),
                (self.status_sr, "采样率: —"),
                (self.status_bw, "带宽: —"),
                (self.status_gain, "增益: —"),
                (self.status_dev, "设备: —"),
                (self.status_rssi, "信号: —"),
            ):
                try:
                    lbl.setText(txt)
                except Exception:
                    pass
            # 顶栏大字号频率显示同步为「—」（无后端绝不展示旧值/假值）；
            # 回放（离线）期间归回放读数管，不能被清成「—」。
            try:
                if getattr(self, "_replay_timer", None) is not None:
                    self._sync_replay_freq_readout()
                else:
                    self.toolbar_freq_label.setText("—")
            except Exception:
                pass
            try:
                self.doppler_readout.setText("多普勒: —")
                self.tx_readout.setText("发射: —")
            except Exception:
                pass
            return
        try:
            st = backend.get_status()
        except Exception:
            st = None
        try:
            f_hz = float(backend.get_frequency())
        except Exception:
            f_hz = 0.0
        try:
            sr = float(backend.get_sample_rate())
        except Exception:
            sr = 0.0
        gain = getattr(st, "gain_db", 0.0) if st is not None else 0.0
        dev_name = getattr(getattr(backend, "device", None), "name", "") \
            or backend.__class__.__name__
        # 0 Hz 的语义是“设备尚未上报真实频点”（重连后常见），不是 0.000 MHz；
        # 三处读数同源，统一用占位，绝不写假数值。
        try:
            replay_on = getattr(self, "_replay_timer", None) is not None
            if f_hz > 0:
                self.status_freq.setText(f"频率: {f_hz / 1e6:.3f} MHz")
                if not replay_on:
                    self.toolbar_freq_label.setText(f"{f_hz / 1e6:.3f} MHz")
                self.dock_freq_label.setText(f"{f_hz / 1e6:.3f} MHz")
            else:
                self.status_freq.setText("频率: —")
                if not replay_on:
                    self.toolbar_freq_label.setText("—")
                self.dock_freq_label.setText("—")
            if replay_on:
                self._sync_replay_freq_readout()
        except Exception:
            pass
        # 顶栏解调模式下拉同步（blockSignals 防回环；后端未上报则不动，不编造）
        try:
            mode = getattr(st, "demod_mode", None) or getattr(st, "mode", None)
            if mode:
                self.toolbar_mode_combo.blockSignals(True)
                self.toolbar_mode_combo.setCurrentText(str(mode).upper())
                self.toolbar_mode_combo.blockSignals(False)
        except Exception:
            pass
        try:
            # 配置请求值 vs 后端实际生效值：不一致时在读数里点明，一致时不加任何字符。
            # 请求值唯一来源是 settings["sample_rate_hz"]（启动回填/用户下发都写这里）；
            # 后端没报出实际值（sr<=0）时不做比较，避免把「未知」说成「未生效」。
            req = sr
            try:
                cfg = self.settings.get("sample_rate_hz", None)
                if cfg is not None:
                    req = float(cfg)
            except Exception as exc:
                logger.debug("读取配置采样率失败（按实际值显示）: %s: %s",
                             type(exc).__name__, exc)
            text = f"采样率: {sr / 1e6:.3f} MS/s"
            if sr > 0 and req > 0 and abs(req - sr) > 1.0:
                text += f"（配置请求 {format_sample_rate(req)} 未生效）"
            self.status_sr.setText(text)
        except Exception:
            pass
        try:
            bw_hz = self._vfo_bw
            if bw_hz >= 1000:
                self.status_bw.setText(f"带宽: {bw_hz / 1000:.1f} kHz")
            else:
                self.status_bw.setText(f"带宽: {bw_hz:.0f} Hz")
        except Exception:
            pass
        try:
            self.status_gain.setText(f"增益: {gain:.1f} dB")
        except Exception:
            pass
        try:
            self.status_dev.setText(f"设备: {dev_name}")
        except Exception:
            pass
        # 信号电平：用最近一次 IQ 功率估计（_poll_sdr_iq 写入 _last_dbfs）；
        # 还没测到就显「—」，绝不把 0 dBFS（满量程）画成真实读数。
        try:
            self.status_rssi.setText(
                "信号: —" if self._last_dbfs is None
                else f"信号: {self._last_dbfs:.1f} dBFS")
        except Exception:
            pass
        # 多普勒补偿读数：直接照后端/接收链的真值渲染，没有就不编
        try:
            self.doppler_readout.setText(
                "多普勒: " + format_doppler_status(
                    backend.get_doppler_compensation_status()))
        except Exception:
            try:
                self.doppler_readout.setText("多普勒: 补偿失败")
            except Exception:
                pass

    # ---------------------------------------------------------------- 发射读数
    def _schedule_tx_readout(self) -> None:
        """发射频点读数防抖刷新：连续调谐/拖动只算最后一次。

        契约要求只在频率变化/面板打开/目标切换时算，不做每帧轮询；
        resolve_tx_doppler 在跟踪中会跑一次 SGP4，拖动时不能每个事件都算。
        """
        timer = getattr(self, "_tx_readout_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(250)
            timer.timeout.connect(self._refresh_tx_readout)
            self._tx_readout_timer = timer
        timer.start()

    def _refresh_tx_readout(self) -> None:
        """重算发射频点读数。Δ 只由 resolve_tx_doppler 裁决，UI 不自己算。"""
        lbl = getattr(self, "tx_readout", None)
        if lbl is None:
            return
        if self._replay_timer is not None:
            lbl.setText("发射: " + format_tx_doppler(None, replay=True))
            return
        if getattr(self, "_active_sdr_backend", None) is None:
            lbl.setText("发射: —")  # 无设备 = 无发射频点，不展示旧值
            return
        nominal_hz = float(getattr(self, "_vfo_center_hz", 0.0) or 0.0)
        if nominal_hz <= 0.0:
            lbl.setText("发射: —")
            return
        try:
            from mbdsdr_ai.sdr_tools import resolve_tx_doppler
            _freq_hz, note = resolve_tx_doppler(nominal_hz, None)
        except Exception as e:  # 后端契约不可用：读数退回「—」，不编造
            logger.debug("发射频点读数不可用: %s", e)
            lbl.setText("发射: —")
            return
        lbl.setText("发射: " + format_tx_doppler(note))

    # ---------------------------------------------------------------- 最小发射面
    def _tx_block_reason(self) -> str:
        """不能发射的原因（空串=可以发）。置灰与 tooltip 共用这一个出口。

        能力判定统一交给 :func:`ptt_state`（唯一事实源是 tx_capability()）：
        不再按 `write_tx` / `supports_tx()` 的布尔直接说「没有 TX 通道」——
        Soapy 通用路径没有写流，但驱动能发，把能说成不能同样是假信息。
        """
        if self._replay_timer is not None:
            return "回放中：保持原频率，不发射"
        backend = getattr(self, "_active_sdr_backend", None)
        if backend is None:
            return "未连接设备：请先连接支持发射的 SDR"
        text, clickable, _warn = ptt_state(backend)
        if clickable:
            return ""
        return text.split("：", 1)[-1]

    def _show_tx_capability_details(self) -> None:
        """点按图标：弹出完整能力文案（键盘 Space/Enter 也可触发）。"""
        lbl = getattr(self, "tx_capability_label", None)
        if lbl is None or not lbl.toolTip():
            return
        QToolTip.showText(lbl.mapToGlobal(lbl.rect().bottomLeft()),
                          lbl.toolTip(), lbl)

    def _refresh_tx_capability_label(self) -> None:
        """PTT 常驻能力声明：文案/黄色警示随当前后端刷新（§3.8.2 七行表）。

        图标化后完整文案进 tooltip + 可访问名；警示态仍是常驻黄色信号
        （图标与底色同时变黄），不是「只有悬停才看得到」。
        """
        lbl = getattr(self, "tx_capability_label", None)
        if lbl is None:
            return
        backend = getattr(self, "_active_sdr_backend", None)
        text, _clickable, warn = ptt_state(backend)
        # 视觉上只画图标（ToolButtonIconOnly 不绘制文字），但 text() 保留全文：
        # 既有「常驻文案原文」断言不放松，读屏/程序侧仍能取到完整状态。
        lbl.setText(text)
        lbl.setToolTip(text)
        lbl.setAccessibleDescription(text)
        if warn:
            lbl.setIcon(self.style().standardIcon(QStyle.SP_MessageBoxWarning))
            amber = tokens().COLORS["status_warning"]
            lbl.setStyleSheet(
                f"background-color: rgba(200, 160, 64, 0.18);"
                f" border: 1px solid {amber}; border-radius: 3px;"
                f" color: {amber}; padding: 0 6px;")
            # 完整状态原文留在 tooltip（测试按原文钉住）；附加操作提示进
            # 可访问描述，不改变 tooltip 原文。
            lbl.setAccessibleDescription(
                text + "；按钮可按下，失败时状态栏会显示真实错误原因")
        else:
            lbl.setIcon(self.style().standardIcon(QStyle.SP_MessageBoxInformation))
            lbl.setStyleSheet("")
            lbl.setToolTip(text)

    def _set_tx_button_checked(self, checked: bool) -> None:
        """程序改选中态（防重入，避免触发 toggled 里的发/停逻辑）。"""
        btn = getattr(self, "tx_button", None)
        if btn is None or btn.isChecked() == bool(checked):
            return
        self._tx_button_guard = True
        try:
            btn.setChecked(bool(checked))
        finally:
            self._tx_button_guard = False

    def _refresh_tx_button_state(self) -> None:
        """按钮可用性/文案/tooltip 单一出口：置灰必须说明原因，不出现"点了没反应"。"""
        btn = getattr(self, "tx_button", None)
        if btn is None:
            return
        self._refresh_tx_capability_label()
        if self._tx_session is not None:
            self._set_tx_button_checked(True)
            btn.setText("停止发射")
            btn.setEnabled(True)
            btn.setToolTip("正在发射：再次按下停止（PTT）")
            return
        reason = self._tx_block_reason()
        self._set_tx_button_checked(False)
        btn.setText("发射")
        btn.setEnabled(not reason)
        btn.setToolTip("发射/停止（PTT）：需经人工确认" if not reason
                       else f"无法发射：{reason}")

    @Slot(bool)
    def _on_tx_button_toggled(self, checked: bool) -> None:
        """PTT：按下 → 能力检查 → 预偏裁决 → 真人确认 → 发波；再按 → 停止。"""
        if self._tx_button_guard:
            return
        if not checked:
            self._stop_tx()
            return
        reason = self._tx_block_reason()
        if reason:
            self._set_tx_button_checked(False)
            self.statusBar().showMessage(f"无法发射：{reason}", MSG_IMPORTANT)
            return
        nominal_hz = float(getattr(self, "_vfo_center_hz", 0.0) or 0.0)
        if nominal_hz <= 0.0:
            self._set_tx_button_checked(False)
            self.statusBar().showMessage("无法发射：当前没有标称频率", MSG_IMPORTANT)
            return
        # 契约唯一真相源：发波频率与读数用同一次裁决结果，UI 不算 Δ
        try:
            from mbdsdr_ai.sdr_tools import resolve_tx_doppler
            freq_hz, note = resolve_tx_doppler(nominal_hz, None)
        except Exception as e:  # noqa: BLE001
            logger.warning("发射预偏裁决失败: %s", e)
            self._set_tx_button_checked(False)
            self.tx_readout.setText("发射: " + format_tx_doppler(
                None, failed_reason="预偏裁决失败，请检查目标与时间后重试"))
            self.statusBar().showMessage("未发射（预偏裁决失败，请检查目标与时间后重试）", MSG_IMPORTANT)
            return
        self.tx_readout.setText("发射: " + format_tx_doppler(note))
        args = {"nominal_hz": round(nominal_hz, 3),
                "freq_hz": round(float(freq_hz), 3)}
        approved = self._confirm_write_action(
            "desktop_transmit", args,
            prompt=(f"确认发射？\n\n"
                    f"{format_tx_doppler(note)}\n\n"
                    "发射会占用设备并可能影响接收；确认后立即发波，是否继续？"))
        self._audit_approval("desktop_transmit", args, approved, note="桌面 PTT")
        if not approved:
            self._set_tx_button_checked(False)
            self.tx_readout.setText("发射: " + format_tx_doppler(
                None, failed_reason="人工确认未通过"))
            self.statusBar().showMessage("未发射（人工确认未通过）", MSG_IMPORTANT)
            return
        self._start_tx(self._active_sdr_backend, freq_hz, args)

    def _start_tx(self, backend, freq_hz: float, args: dict) -> None:
        """人工确认通过后：签发一次性 token → 后台 TxSession 连续发波。"""
        try:
            from mbdsdr_ai.tx_guard import (
                TxSession, action_digest, capabilities_from_device,
                capabilities_from_hal_backend, issue_confirmation,
                policy_from_env)
        except Exception as e:  # noqa: BLE001
            logger.warning("发射安全网关不可用: %s", e)
            self._set_tx_button_checked(False)
            self.statusBar().showMessage("未发射（发射安全网关不可用，请检查授权与网关后重试）", MSG_IMPORTANT)
            return
        # desktop 后端的能力源是 SDRDevice；hal 后端才用 hal 版推导
        caps = (capabilities_from_device(getattr(backend, "device", None))
                if getattr(backend, "device", None) is not None
                else capabilities_from_hal_backend(backend))
        if not caps.known:
            self._set_tx_button_checked(False)
            self.tx_readout.setText("发射: " + format_tx_doppler(
                None, failed_reason=f"设备发射能力未知（{caps.source}）"))
            self.statusBar().showMessage(
                f"未发射（设备能力未知：{caps.source}）", MSG_IMPORTANT)
            return
        try:
            token = issue_confirmation("desktop_transmit", args,
                                       note="桌面发射按钮（人工确认）")
            action = action_digest("desktop_transmit", args)
        except Exception as e:  # noqa: BLE001
            logger.warning("签发发射 token 失败: %s", e)
            self._set_tx_button_checked(False)
            self.statusBar().showMessage("未发射（签发授权失败，请稍后重试）", MSG_IMPORTANT)
            return
        session = TxSession(backend)
        self._tx_session = session
        # 半双工：先在 UI 线程暂停接收（TxSession 运行在后台线程，不能跨线程碰 Qt 定时器）
        try:
            self._stop_iq_streams()
        except Exception as e:  # noqa: BLE001
            logger.warning("发射前暂停接收失败: %s", e)
        self._refresh_tx_button_state()
        carrier = np.ones(4096, dtype=np.complex64)

        def _blocks():
            while not session.cancel_event.is_set():
                yield carrier

        def _run():
            try:
                info = session.transmit(
                    _blocks(), freq_hz=float(freq_hz),
                    tx_token=token, action=action, caps=caps,
                    regulatory=policy_from_env())
            except Exception as e:  # noqa: BLE001
                logger.error("发射线程异常: %s", e)
                info = {"state": "failed", "reason": f"发射线程异常: {e}"}
            self._tx_finished.emit(info)

        self._tx_thread = threading.Thread(target=_run, name="desktop-tx",
                                           daemon=True)
        self._tx_thread.start()

    def _stop_tx(self, reason: str = "用户停止发射", *, wait: bool = False) -> None:
        """停止当前发射（若空闲则无动作）。``wait`` 用于断开/回放前确认已停波。"""
        session = self._tx_session
        if session is None:
            self._refresh_tx_button_state()
            return
        session.cancel(reason)
        self.statusBar().showMessage("正在停止发射…", MSG_NORMAL)
        if wait and self._tx_thread is not None:
            self._tx_thread.join(timeout=2.0)

    @Slot(object)
    def _on_tx_finished(self, info) -> None:
        """发射线程收尾（UI 线程）：恢复接收、复位按钮、按真实结果报文案。"""
        info = dict(info or {})
        self._tx_session = None
        self._tx_thread = None
        self._set_tx_button_checked(False)
        # 恢复接收（发波前在 UI 线程暂停过）
        try:
            if self._active_sdr_backend is not None and self._replay_timer is None:
                self._start_iq_streams()
        except Exception as e:  # noqa: BLE001
            logger.warning("发射结束后恢复接收失败: %s", e)
            self.statusBar().showMessage("恢复接收失败：请重新点「连接」或检查设备是否被占用后重试", MSG_IMPORTANT)
        state = str(info.get("state") or "")
        reason = str(info.get("reason") or "")
        if state == "cancelled":
            self.statusBar().showMessage("发射已停止", MSG_NORMAL)
            self._refresh_tx_readout()
        elif state == "completed":
            self.statusBar().showMessage("发射完成", MSG_NORMAL)
            self._refresh_tx_readout()
        elif state in ("rejected", "failed"):
            self.tx_readout.setText("发射: " + format_tx_doppler(
                None, failed_reason=reason or "发射被拒"))
            self.statusBar().showMessage(f"未发射（{reason}）", MSG_IMPORTANT)
        else:  # aborted / stopping：发过波但被中止，不谎报「未发射」
            self.statusBar().showMessage(f"发射中止（{reason}）", MSG_IMPORTANT)
            self._refresh_tx_readout()
        self._refresh_tx_button_state()

    # ========================================================================
    # 主题
    # ========================================================================

    def apply_theme_once(self) -> None:
        """主题应用唯一出口：主窗构造完成后、show() 之前调一次。

        构造末尾已调用（控件树完整、窗口还不可见，QSS 随首帧批量抛光）；
        ``main.py`` 走同一个出口而不是自己 ``theme.apply(app)``，第二次调用
        在这里直接返回（幂等）。用户手动切主题仍走 ``_apply_theme``，不受
        这个「一次」限制。
        """
        if getattr(self, "_theme_once_done", False):
            return
        self._apply_theme(self._current_theme)
        self._theme_once_done = True

    def _apply_theme(self, theme_name: str):
        """应用主题。

        成本全在 `app.setStyleSheet` 对每个控件逐个重抛光（实测 2.6–3.8 s，
        换 palette / font / 隐藏窗口都省不掉），期间事件循环被独占：改前
        基线是切换期间 50 ms 定时器 **0 次**触发、状态栏前后**完全一致**——
        用户看到的就是「点了没反应」，然后重复点击。这里补「正在做什么」
        的可见反馈，并在 finally 恢复原样（原本为空就清空，不留永久提示）。
        """
        self._current_theme = theme_name
        theme = get_theme(theme_name)
        _app = self.app if hasattr(self, 'app') else QApplication.instance()
        prev_status = self.statusBar().currentMessage()
        if _app is not None:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        self.statusBar().showMessage("正在应用主题…", MSG_IMPORTANT)
        try:
            # 只在这一处调一次 processEvents：让忙碌光标与状态栏文案真正落屏。
            # 不许改成循环或多次——本函数会重入事件派发，重复重入会把「再点
            # 一次主题」「关窗」等用户动作插进只套了一半的状态里（隐式重入）。
            # 构造期窗口还不可见，没有可落屏的对象，不刷，避免构造期重入。
            if self.isVisible():
                QApplication.processEvents()
            # 只记**主题基串**：由 theme.apply 返回它本次实际生效的 qss，绝不
            # 自己再调一次 _qss()（两处推导一旦分叉，_apply_touch_stylesheet
            # 每次都会回退到全量 setStyleSheet，2–3 s，且只慢不坏），也绝不
            # 记 app.styleSheet()（触屏模式后者已含后缀，记成基串会让后缀每次
            # 再叠一遍：实测 +528 字节/次）。
            self._theme_qss = theme.apply(_app)
            # theme.apply 若真的重设过样式表（当前五套主题 QSS 逐字相同，正常
            # 不会），已挂的触控后缀就被冲掉了——此时样式表恰等于基串，必须
            # 允许 _apply_touch_stylesheet 重挂一次，否则触屏尺寸会静默丢失。
            if _app is not None and _app.styleSheet() == self._theme_qss:
                self._touch_qss_applied = None
            self._apply_touch_stylesheet()

            # 更新频谱组件颜色
            self.spectrum.set_theme_colors(
                theme.colors["bg"],
                theme.colors["border"],
                theme.colors["text"],
                theme.colors["primary"],
                theme.colors["accent"],
                theme.spectrum_colors,
            )

            # 自绘/内联样式的控件不吃 app 级 QSS，换主题时要逐个重刷
            self._restyle_hint_banner()
            try:
                self.connect_btn.setStyleSheet(self._connect_button_qss())
            except Exception:  # noqa: BLE001 - 按钮尚未创建（构造早期调主题）时跳过
                pass

            # 更新主题下拉框
            idx = self.theme_combo.findData(theme_name)
            if idx >= 0:
                self.theme_combo.blockSignals(True)
                self.theme_combo.setCurrentIndex(idx)
                self.theme_combo.blockSignals(False)

            # 底图跟着主题走：深色主题用暗色瓦片（OSM 数据 + CARTO 暗色渲染），
            # 浅色主题用 OSM 官方标准瓦片。地图是公用的，所有持有地图的面板一起换。
            self._sync_map_style()

            # 用户手动切主题时持久化；启动恢复阶段不回写（避免默认主题覆盖已读回值）
            if not getattr(self, "_restoring_settings", False):
                try:
                    self.settings.set("theme", theme_name)
                except Exception:
                    pass
        finally:
            # 无论主题应用成功与否都要收回忙碌态：留下永久光标/提示比卡一下更糟。
            if _app is not None:
                QApplication.restoreOverrideCursor()
            if prev_status:
                self.statusBar().showMessage(prev_status, 0)  # 恢复原提示，驻留档 0
            else:
                self.statusBar().clearMessage()

    def _theme_is_dark(self) -> bool:
        """当前主题是不是深色：按背景亮度判定，不靠名字里有没有 dark。"""
        try:
            from themes import get_theme
            from PySide6.QtGui import QColor
            c = get_theme(getattr(self, "_current_theme", DEFAULT_THEME)).colors
            return QColor(c["bg"]).lightness() < 128
        except Exception:  # noqa: BLE001
            return True

    def _sync_map_style(self) -> None:
        """把当前主题映射成瓦片风格，推给所有持有地图的面板。"""
        try:
            from osm_map import style_for_dark
            key = style_for_dark(self._theme_is_dark())
        except Exception:  # noqa: BLE001
            return
        for attr in ("adsb_map_panel", "_location_panel"):
            panel = getattr(self, attr, None)
            if panel is None:
                continue
            setter = getattr(panel, "set_map_style", None)
            if setter is None:
                continue
            try:
                setter(key)
            except (RuntimeError, AttributeError, TypeError):
                continue

    def _on_theme_combo_changed(self, index: int):
        theme_name = self.theme_combo.itemData(index)
        if theme_name:
            self._apply_theme(theme_name)

    def _on_lang_combo_changed(self, index: int):
        """UI 语言切换：持久化 ui_language；诚实提示重启生效。"""
        tag = self.lang_combo.itemData(index)
        if not tag or getattr(self, "_restoring_settings", False):
            return
        self.settings.set("ui_language", l10n.normalize_ui_language(tag))
        # 翻译器只在启动时装载（与 C++ 桌面端同口径）——不做假实时切换。
        try:
            self.statusBar().showMessage(self.tr("更改语言后重启应用生效"), MSG_NORMAL)
        except Exception:
            pass

    def _on_layout_preset_changed(self, index: int):
        """顶栏布局下拉：切换内置 / 用户自定义布局。"""
        name = self.layout_combo.itemData(index)
        if not name:
            return
        dlm = getattr(self, "dock_layout", None)
        if dlm is not None:
            dlm.apply_preset(name)
            dlm.save_state()
        self._update_layout_delete_btn()

    # ------------------------------------------------------------------
    # 布局下拉 / 保存 / 删除 / 恢复出厂
    # ------------------------------------------------------------------
    def _refresh_layout_combo(self) -> None:
        """从 dock_layout.list_layouts() 动态填充下拉，并选中当前 active 布局。"""
        dlm = getattr(self, "dock_layout", None)
        combo = getattr(self, "layout_combo", None)
        if dlm is None or combo is None:
            return
        names = dlm.list_layouts()
        active = dlm.current_preset
        combo.blockSignals(True)
        combo.clear()
        for n in names:
            combo.addItem(n, n)
        idx = combo.findData(active)
        if idx < 0:
            idx = 0
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        self._update_layout_delete_btn()

    def _update_layout_delete_btn(self) -> None:
        """内置布局不可删：删除按钮仅对用户自定义布局可用。"""
        dlm = getattr(self, "dock_layout", None)
        btn = getattr(self, "layout_delete_btn", None)
        combo = getattr(self, "layout_combo", None)
        if dlm is None or btn is None or combo is None:
            return
        name = combo.currentData()
        btn.setEnabled(bool(name) and not dlm.is_builtin(name))

    def _on_save_layout(self) -> None:
        """弹出输入框，把当前布局存为自定义预设。"""
        dlm = getattr(self, "dock_layout", None)
        if dlm is None:
            return
        name, ok = QInputDialog.getText(self, "保存布局", "布局名称:")
        if not ok:
            return
        name = (name or "").strip()
        if not name:
            return
        if dlm.save_user_layout(name):
            self._refresh_layout_combo()
            idx = self.layout_combo.findData(name)
            if idx >= 0:
                self.layout_combo.blockSignals(True)
                self.layout_combo.setCurrentIndex(idx)
                self.layout_combo.blockSignals(False)
            self._update_layout_delete_btn()
            self.statusBar().showMessage(f"已保存布局「{name}」", MSG_NORMAL)
        else:
            QMessageBox.warning(self, "保存失败", "无法保存布局。下一步：换一个名称（避免与内置或已有布局重名），并确认配置目录可写后重试。")

    def _on_delete_layout(self) -> None:
        """删除当前选中的用户布局（内置不可删）。"""
        dlm = getattr(self, "dock_layout", None)
        if dlm is None:
            return
        name = self.layout_combo.currentData()
        if not name or dlm.is_builtin(name):
            return
        ret = QMessageBox.question(
            self, "删除布局", f"删除自定义布局「{name}」？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        if dlm.delete_user_layout(name):
            self._refresh_layout_combo()
            # 删除后应用当前下拉选中项
            cur = self.layout_combo.currentData()
            if cur:
                dlm.apply_preset(cur)
                dlm.save_state()

    def _on_reset_layout(self) -> None:
        """恢复出厂布局：清除所有用户预设，回到首个内置。"""
        dlm = getattr(self, "dock_layout", None)
        if dlm is None:
            return
        ret = QMessageBox.question(
            self, "恢复出厂布局",
            "清除所有自定义布局并恢复到默认「专注」布局？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        dlm.reset_to_factory()
        self._refresh_layout_combo()
        self._rebuild_panel_menu_checks()

    # ------------------------------------------------------------------
    # 窗口坐标：恢复时校验屏幕可见性 + 应用内复位入口（B2）
    # ------------------------------------------------------------------
    @staticmethod
    def _screen_snapshots() -> list:
        """当前屏幕的逻辑像素可用区与 DPR；供纯几何内核解析。"""
        out = []
        for scr in QGuiApplication.screens():
            try:
                g = scr.availableGeometry()
                out.append({
                    "name": scr.name(), "x": g.x(), "y": g.y(),
                    "width": g.width(), "height": g.height(),
                    "dpr": float(scr.devicePixelRatio()),
                })
            except (AttributeError, RuntimeError):
                continue
        return out

    @staticmethod
    def _screen_snapshot(scr) -> dict:
        g = scr.availableGeometry()
        return {
            "name": scr.name(), "x": g.x(), "y": g.y(),
            "width": g.width(), "height": g.height(),
            "dpr": float(scr.devicePixelRatio()),
        }

    def _current_window_screen(self):
        return (self.screen() or QGuiApplication.screenAt(self.pos())
                or QGuiApplication.primaryScreen())

    @staticmethod
    def _sanitize_window_pos(x: int, y: int, w: int, h: int, *,
                             state: Optional[dict] = None) -> tuple:
        """按屏幕身份/相对坐标/DPR 恢复窗口，并保证完整可见。

        旧配置没有屏幕元数据时仍兼容：按保存矩形与当前屏幕的最大交集迁移；
        副屏被拔掉后则回主屏居中。返回 ``(x, y, w, h)``。
        """
        screens = MainWindow._screen_snapshots()
        if not screens:
            return int(x), int(y), int(w), int(h)
        saved = dict(state or {})
        saved.update({"x": int(x), "y": int(y),
                      "width": int(w), "height": int(h)})
        primary = QGuiApplication.primaryScreen()
        fallback = primary.name() if primary is not None else screens[0]["name"]
        got = restore_window_geometry(saved, screens, fallback_screen=fallback)
        return got.x, got.y, got.width, got.height

    def _fit_window_to_screen(self) -> None:
        """把普通窗口完整收口到**当前所在屏**，不再固定拉回主屏。"""
        if self.isFullScreen() or self.isMaximized():
            self._apply_pending_column_sizes()
            self._schedule_right_column_mode_update()
            return
        scr = self._current_window_screen()
        screens = self._screen_snapshots()
        if scr is None or not screens:
            return
        state = make_window_state(
            self.x(), self.y(), self.width(), self.height(),
            screen=self._screen_snapshot(scr))
        got = restore_window_geometry(
            state, screens,
            fallback_screen=(QGuiApplication.primaryScreen().name()
                             if QGuiApplication.primaryScreen() is not None
                             else screens[0]["name"]))
        if (got.width, got.height) != (self.width(), self.height()):
            self.resize(got.width, got.height)
        if (got.x, got.y) != (self.x(), self.y()):
            self.move(got.x, got.y)
        self._last_window_dpr = float(scr.devicePixelRatio())
        self._apply_pending_column_sizes()
        self._schedule_right_column_mode_update()

    def _schedule_window_screen_reconcile(self, *args) -> None:
        """合并屏幕增删/几何变化，延迟到 Qt 屏幕列表更新完再处理。"""
        QTimer.singleShot(0, self, self._reconcile_window_to_screen)

    def _reconcile_window_to_screen(self) -> None:
        """屏幕热插拔/几何/DPR 变化后重新收敛窗口；全屏态不强行打断。"""
        if getattr(self, "_reconciling_window_screen", False) or self.isFullScreen():
            return
        self._reconciling_window_screen = True
        was_maximized = self.isMaximized()
        try:
            if was_maximized:
                self.showNormal()
            scr = self._current_window_screen()
            screens = self._screen_snapshots()
            if scr is None or not screens:
                return
            got = reconcile_window_geometry(
                self.x(), self.y(), self.width(), self.height(),
                raw_screens=screens, current_screen=scr.name(),
                saved_dpr=getattr(self, "_last_window_dpr", None))
            if (got.width, got.height) != (self.width(), self.height()):
                self.resize(got.width, got.height)
            if (got.x, got.y) != (self.x(), self.y()):
                self.move(got.x, got.y)
            if was_maximized:
                self.showMaximized()
            self._last_window_dpr = float(scr.devicePixelRatio())
            for entry in getattr(self, "_float_windows", {}).values():
                panel = entry.get("panel") if isinstance(entry, dict) else None
                if panel is not None and hasattr(panel, "fit_to_screen"):
                    panel.fit_to_screen()
            self._apply_pending_column_sizes()
            self._schedule_right_column_mode_update()
        finally:
            self._reconciling_window_screen = False

    def showEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        """首次显示后再收一次口：QSettings 恢复几何发生在 show 之后，
        只在 __init__ 的定时器里收尺寸会晚一步（实测恢复成 1297 宽，在
        1280 屏上右栏被裁 17~72px）。这里在真正上屏后补一次，且只补一次。
        """
        super().showEvent(event)
        window = self.windowHandle()
        if window is not None and not getattr(self, "_window_screen_signal_connected", False):
            window.screenChanged.connect(self._schedule_window_screen_reconcile)
            self._window_screen_signal_connected = True
        if not getattr(self, "_fit_on_show_done", False):
            self._fit_on_show_done = True
            QTimer.singleShot(0, self, self._fit_window_to_screen)
        # M5：启动后延迟扫一次录音目录（不阻塞首帧、不联网、不改文件）。
        if not getattr(self, "_incomplete_scan_scheduled", False):
            self._incomplete_scan_scheduled = True
            QTimer.singleShot(1500, self, self._scan_incomplete_recordings)
        # 启动恢复成星象仪：主窗口 show 之后才把独立天空窗提到最前，
        # 否则随后 show 的主窗口会盖在真全屏的天空窗上面。
        if getattr(self, "_app_mode", "ide") == "planetarium":
            QTimer.singleShot(0, self, self._present_planetarium_window)

    def _load_gui_config_and_fit(self) -> None:
        """恢复布局后立刻收口尺寸（无配置文件时也要收，不能只在有配置时收）。"""
        self._load_gui_config()
        self._fit_window_to_screen()

    def _on_reset_window_position(self) -> None:
        """把主窗口移回主屏中央（B2 的应用内复位入口）。"""
        scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        if self.isMaximized() and getattr(self, "_app_mode", "ide") != "planetarium":
            self.showNormal()
        g = scr.availableGeometry()
        self.move(g.x() + max(0, (g.width() - self.width()) // 2),
                  g.y() + max(0, (g.height() - self.height()) // 2))
        self.statusBar().showMessage("窗口已重置到主屏中央", MSG_NORMAL)

    # ------------------------------------------------------------------
    # 「面板」菜单：列出所有注册面板，checkable 控制页签显示/隐藏
    # ------------------------------------------------------------------
    def select_tab(self, tab_key: str) -> dict:
        """按页签身份（tabBar tabData，如 ``settings_dock`` / ``spectrum``）切页。

        命令面板的「页签定位」走这里：先确保页签可见（曾从「面板」菜单隐藏
        的也能救回来），再切前并聚焦。找不到就诚实返回 ERROR，不假装切了。
        """
        for area, tab in (("左栏", getattr(self, "left_tab", None)),
                          ("右栏", getattr(self, "right_tab", None))):
            if tab is None:
                continue
            for i in range(tab.count()):
                if tab.tabBar().tabData(i) != tab_key:
                    continue
                tab.setTabVisible(i, True)
                tab.setCurrentIndex(i)
                tab.setFocus()
                return {"ok": True, "status": "DONE",
                        "reason": f"已切到{area}「{tab.tabText(i)}」页签"}
        return {"ok": False, "status": "ERROR",
                "reason": f"没有身份为 {tab_key!r} 的页签"}

    def _find_panel_tab(self, spec):
        """按注册表 spec.name 在前/右栏 QTabWidget 里找对应页签。返回 (tab, idx)。"""
        for tab in (getattr(self, "left_tab", None),
                    getattr(self, "right_tab", None)):
            if tab is None:
                continue
            for i in range(tab.count()):
                t = tab.tabText(i)
                if t == spec.name or spec.name in t or t in spec.name:
                    return tab, i
        return None

    def _build_panel_menu(self) -> None:
        """在菜单栏加「面板」菜单：checkable 勾选控制各面板页签显示/隐藏。"""
        menubar = self.menuBar()
        panel_menu = menubar.addMenu("面板(&P)")
        self._panel_menu = panel_menu
        self._panel_actions: dict = {}
        for spec in registry().list():
            if not spec.closable:
                continue
            # 星象仪模式的显示/隐藏由「视图 → 星象仪模式」承担；面板菜单
            # 再放一份同名项会被 action-duplication 判成「同名不同命令」。
            if spec.id == "rf_sky":
                continue
            act = QAction(spec.name, self)
            act.setCheckable(True)
            loc = self._find_panel_tab(spec)
            checked = True
            if loc is not None:
                tab, idx = loc
                try:
                    checked = bool(tab.isTabVisible(idx))
                except Exception:
                    checked = True
            act.setChecked(checked)
            act.triggered.connect(lambda checked, s=spec: self._toggle_panel(s, checked))
            panel_menu.addAction(act)
            self._panel_actions[spec.id] = act
        panel_menu.addSeparator()
        reset_act = QAction("恢复出厂布局", self)
        reset_act.setToolTip("清除所有自定义布局并回到默认布局")
        reset_act.triggered.connect(self._on_reset_layout)
        panel_menu.addAction(reset_act)
        # 能力矩阵是 central widget 上的浮层，不是注册表页签，所以上面的循环
        # 覆盖不到它。这里单独给一个开关：否则点「⤶」收起后全程序再没有
        # 第二个入口能打开它，能力矩阵就此消失到下次重启。
        cap_act = QAction("能力矩阵（◧ 事实源）", self)
        cap_act.setCheckable(True)
        cap_panel = getattr(self, "_cap_panel", None)
        cap_act.setChecked(bool(cap_panel is not None and cap_panel.isVisible()))
        cap_act.triggered.connect(self._toggle_capability_drawer)
        panel_menu.addAction(cap_act)
        self._cap_action = cap_act

    def _toggle_panel(self, spec, checked: bool) -> None:
        """面板菜单项勾选/取消：显示/隐藏对应页签（不删除控件，可随时再开）。"""
        loc = self._find_panel_tab(spec)
        if loc is None:
            return
        tab, idx = loc
        try:
            tab.setTabVisible(idx, bool(checked))
        except Exception:
            pass

    def _rebuild_panel_menu_checks(self) -> None:
        """重建面板菜单勾选态（恢复出厂 / 切换布局后调用）。"""
        if not getattr(self, "_panel_actions", None):
            return
        for pid, act in self._panel_actions.items():
            spec = registry().get(pid)
            if spec is None:
                continue
            loc = self._find_panel_tab(spec)
            checked = True
            if loc is not None:
                tab, idx = loc
                try:
                    checked = bool(tab.isTabVisible(idx))
                except Exception:
                    checked = True
            act.blockSignals(True)
            act.setChecked(checked)
            act.blockSignals(False)

    # ========================================================================
    # 运行参数持久化（desktop_settings.json）
    # ========================================================================

    def _apply_restored_settings(self):
        """启动时把上次持久化的运行参数回填到控件。

        全部走 control_panel 的专用恢复 setter（内部 blockSignals），不发射变更信号，
        因此不会触发后端下发、也不会立刻写配置。呼号框与天空图角标一并恢复。
        结束后清掉 _restoring_settings 守卫，之后用户改动才会真正落盘。
        """
        s = self.settings
        # 频率 / 模式 / 增益 / 采样率 / AGC
        try:
            self.control_panel.set_frequency_hz(float(s.get("frequency_hz", 98e6)))
        except Exception:
            pass
        try:
            self.control_panel.set_mode(str(s.get("demod_mode", "FM") or "FM"))
        except Exception:
            pass
        try:
            _restore_gain = float(s.get("gain_db", 20.0))
            self.control_panel.set_gain(_restore_gain)
            # 启动恢复也是「意图」落点：与滑杆位置同源（同一个 key），
            # 状态面板据此在连上前就能显示「意图 vs 回读」。
            self._set_gain_intent(_restore_gain)
        except Exception:
            pass
        try:
            self.control_panel.set_sample_rate(
                float(s.get("sample_rate_hz", DEFAULT_SAMPLE_RATE_HZ)))
        except Exception:
            pass
        try:
            self.control_panel.set_agc(bool(s.get("agc_enabled", True)))
        except Exception:
            pass
        try:
            self.control_panel.set_agc_speed(str(s.get("agc_speed", "medium")))
        except Exception:
            pass
        try:
            if self._demod_cfg is not None:
                speed = str(s.get("agc_speed", "medium")).lower()
                self._demod_cfg.agc_speed = (
                    speed if speed in ("off", "fast", "medium", "slow")
                    else "medium")
        except Exception:
            pass
        # UI 语言下拉回填（blockSignals，不触发落盘回写）
        try:
            idx = self.lang_combo.findData(
                l10n.normalize_ui_language(s.get("ui_language", "zh")))
            if idx >= 0:
                self.lang_combo.blockSignals(True)
                self.lang_combo.setCurrentIndex(idx)
                self.lang_combo.blockSignals(False)
        except Exception:
            pass
        # 带宽：0/缺省 = 随模式自动（set_mode 已套好该模式默认带宽），非 0 才显式覆盖
        bw = float(s.get("bandwidth_hz", 0.0) or 0.0)
        if bw > 0:
            try:
                self.control_panel.set_vfo_bandwidth(bw)
            except Exception:
                pass
        # 呼号：状态栏编辑框 + 天空图角标（blockSignals 避免 editingFinished 回写）
        cs = str(s.get("callsign", "") or "")
        try:
            self.callsign_edit.blockSignals(True)
            self.callsign_edit.setText(cs)
            self.callsign_edit.blockSignals(False)
        except Exception:
            pass
        try:
            self.sky_view.set_callsign(cs)
        except Exception:
            pass
        # 主题（只记录到 _current_theme，统一在构造末尾 apply_theme_once 落地；
        # _restoring_settings 守卫下不回写）
        try:
            self._current_theme = str(
                s.get("theme", DEFAULT_THEME) or DEFAULT_THEME)
        except Exception:
            pass
        self._restoring_settings = False

    @Slot()
    def _on_callsign_edited(self):
        """呼号编辑框失焦/回车 → 持久化 + 刷新天空图角标。"""
        cs = self.callsign_edit.text().strip()
        try:
            self.settings.set("callsign", cs)
        except Exception:
            pass
        try:
            self.sky_view.set_callsign(cs)
        except Exception:
            pass

    # ========================================================================
    # MCP 连接管理
    # ========================================================================

    # 设备选择对话框中"远程 rtl_tcp 源"特殊条目的 data 标记
    _RTL_TCP_SPECIAL = "__rtl_tcp_remote__"

    # ------------------------------------------------------------------
    # 启动自动选源：枚举到 RTL 就默认选中连接，无需用户手选。
    # 对标 SDR++ 开箱体验：插上棒启动即收，不弹设备选择对话框。
    # 枚举失败（缺 pyrtlsdr / 缺驱动 / 无棒）时状态栏明确提示，绝不静默走假后端。
    # ------------------------------------------------------------------
    def _reload_sdr_reconnect_policy(self) -> bool:
        """从唯一 policy reader 热读开关/上限；保存设置后无需重启。"""
        try:
            from mbdsdr_ai.core.controller import read_sdr_reconnect_policy
            policy = read_sdr_reconnect_policy()
        except Exception as exc:  # noqa: BLE001 - 未知策略按默认开启处理
            logger.warning("读取 SDR 自动恢复策略失败，按默认开启: %s", exc)
            policy = {"enabled": True, "source": "default",
                      "max_attempts": 6}
        self._sdr_auto_reconnect_enabled = bool(policy.get("enabled")); _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(bool(policy.get("enabled")) and self._sdr_auto_reconnect_wanted and not self._sdr_auto_reconnect_disabled)
        self._sdr_auto_reconnect_source = str(policy.get("source") or "default")
        self._sdr_reconnect_max_attempts = max(
            1, min(20, int(policy.get("max_attempts", 6))))
        if not self._sdr_auto_reconnect_enabled:
            self._stop_sdr_auto_reconnect()
        elif (self._sdr_auto_reconnect_wanted
              and not self._sdr_auto_reconnect_disabled
              and self._active_sdr_backend is None
              and not self._connect_in_flight
              and os.environ.get("MBDSDR_OFFLINE") != "1"):
            # 设置变更代表新策略/新预算；若上一轮已 gave_up，允许立即重新开始。
            self._stop_sdr_auto_reconnect()
            self._sdr_reconnect_state = "retrying"
            self._schedule_sdr_reconnect()
        return True

    def _stop_sdr_auto_reconnect(self) -> None:
        self._sdr_reconnect_timer.stop()
        self._sdr_reconnect_due_monotonic = 0.0
        self._sdr_reconnect_attempts = 0
        self._sdr_reconnect_state = "stopped"
        self._sdr_reconnect_stopped_reason = ""

    def _clear_sdr_recovery_target(self) -> None:
        """用户新意图作废旧恢复目标，并作废已排队的恢复回调。"""
        self._sdr_recovery_session += 1
        self._sdr_recovery_target = None

    def _mark_sdr_reconnect_gave_up(self, reason: str, detail: str) -> None:
        """停止本轮自动恢复并给出可执行的手动下一步，不重置已用次数。"""
        self._sdr_reconnect_timer.stop()
        self._sdr_reconnect_due_monotonic = 0.0
        self._sdr_reconnect_state = "gave_up"
        self._sdr_reconnect_stopped_reason = reason
        self.status_conn.setText("自动恢复已停止")
        self.conn_label.setText("  状态: 自动恢复已停止  ")
        self.statusBar().showMessage(detail, MSG_IMPORTANT)

    def _schedule_sdr_reconnect(self) -> None:
        if (not self._sdr_auto_reconnect_enabled
                or not self._sdr_auto_reconnect_wanted
                or self._sdr_auto_reconnect_disabled
                or self._active_sdr_backend is not None
                or self._connect_in_flight
                or self._block_for_sdr_disconnect_retry()
                or self._sdr_reconnect_state == "gave_up"
                or os.environ.get("MBDSDR_OFFLINE") == "1"):
            return
        code = str(getattr(self, "_last_connect_code", "") or "")
        if code:
            from mbdsdr_ai.error_catalog import retryable, suggestion
            if not retryable(code):
                self._mark_sdr_reconnect_gave_up(
                    code,
                    f"自动恢复已停止（{code}）：{suggestion(code)}")
                return
        if self._sdr_reconnect_attempts >= self._sdr_reconnect_max_attempts:
            self._mark_sdr_reconnect_gave_up(
                "max_attempts",
                f"自动恢复已在 {self._sdr_reconnect_max_attempts} 次尝试后停止；"
                "请检查设备/网络后手动点「连接」重试")
            return
        thread = self._auto_enum_thread
        if (self._auto_enum_pending
                or (thread is not None and thread.is_alive())
                or self._sdr_reconnect_timer.isActive()):
            return
        self._sdr_reconnect_attempts += 1
        self._sdr_reconnect_state = "retrying"
        exponent = min(self._sdr_reconnect_attempts - 1, 5)
        delay_ms = min(30_000, 1_000 * (2 ** exponent))
        self._sdr_reconnect_due_monotonic = time.monotonic() + delay_ms / 1000.0
        self._sdr_reconnect_timer.setInterval(delay_ms)
        self.status_conn.setText(
            f"正在自动重连（第 {self._sdr_reconnect_attempts}/"
            f"{self._sdr_reconnect_max_attempts} 次，{delay_ms // 1000}s 后）")
        self.conn_label.setText("  状态: 正在自动重连  ")
        self.statusBar().showMessage(
            f"设备未连接，将在 {delay_ms // 1000}s 后自动重连", MSG_IMPORTANT)
        self._sdr_reconnect_timer.start()

    def _on_sdr_reconnect_timeout(self) -> None:
        self._sdr_reconnect_due_monotonic = 0.0
        if (not self._sdr_auto_reconnect_enabled
                or not self._sdr_auto_reconnect_wanted
                or self._sdr_auto_reconnect_disabled
                or self._active_sdr_backend is not None
                or self._connect_in_flight
                or self._block_for_sdr_disconnect_retry()
                or self._sdr_reconnect_state == "gave_up"
                or os.environ.get("MBDSDR_OFFLINE") == "1"):
            return
        self.status_conn.setText("正在自动重连…")
        self.conn_label.setText("  状态: 正在自动重连  ")
        target = self._sdr_recovery_target
        if (target and target.get("kind") == "rtl_tcp"
                and target.get("session") == self._sdr_recovery_session):
            try:
                from mbdsdr_ai.rtltcp_client import RtlTcpBackend
                backend = RtlTcpBackend(
                    target["host"], target["port"], ppm=target["params"]["ppm"])
                self._connect_backend(backend, recovery=True, **target["params"])
                if (self._active_sdr_backend is None
                        and not self.connect_still_settling):
                    self._schedule_sdr_reconnect()
                return
            except Exception as exc:  # noqa: BLE001 - 服务未恢复时继续退避
                logger.warning("rtl_tcp 自动重连失败（%s:%s）：%s: %s",
                               target.get("host"), target.get("port"),
                               type(exc).__name__, exc)
                self._schedule_sdr_reconnect()
                return
        self._auto_enumerate_and_connect_async()

    def _startup_connect_sdr(self) -> None:
        """启动自动连接默认开启；显式关闭时不枚举、不打开硬件。"""
        if (not self._sdr_auto_reconnect_enabled
                or self._sdr_auto_reconnect_disabled
                or os.environ.get("MBDSDR_OFFLINE") == "1"):
            return
        self._sdr_auto_reconnect_wanted = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(True)
        self._stop_sdr_auto_reconnect()
        self._sdr_reconnect_state = "retrying"
        self._auto_enumerate_and_connect_async()

    def _auto_enumerate_and_connect(self):
        """同步版：枚举 SDR 设备 → 找到 RTL-SDR 就直接连接，否则提示排查。

        保留同步语义供测试/直接调用（调用返回即已完成）；启动路径改用
        _auto_enumerate_and_connect_async，枚举 1.5 s 不压 GUI 线程。
        任何异常都不崩溃，降级为状态栏提示 + 保持未连接状态。
        """
        if self._auto_enum_guard():
            return
        try:
            from mbdsdr_ai.sdr_backend import enumerate_all_sdr_devices
            devices = enumerate_all_sdr_devices()
        except Exception as e:
            # 枚举本身抛异常（典型：pyrtlsdr 未安装 / librtlsdr 缺失）
            logger.warning("设备枚举失败: %s: %s", type(e).__name__, e); self._show_no_rtl_hint("设备枚举失败：请检查驱动与 USB 连接后点「连接」重试")
            return
        self._auto_select_and_connect(devices)

    def _auto_enumerate_and_connect_async(self):
        """后台枚举/构造后端；硬件连接回到 GUI 的统一连接闸门。"""
        if self._auto_enum_guard():
            return
        if self._auto_enum_thread is not None and self._auto_enum_thread.is_alive():
            return
        self._auto_enum_attempt += 1
        attempt = self._auto_enum_attempt
        self._auto_enum_pending = True
        self.statusBar().showMessage("正在连接设备…", MSG_NORMAL)
        self._auto_enum_thread = threading.Thread(
            target=self._auto_enum_worker,
            args=(attempt,),
            name="auto-sdr-enum",
            daemon=True,
        )
        self._auto_enum_thread.start()

    def _auto_enum_guard(self) -> bool:
        """已连接、连接中或离线模式 → 不枚举。"""
        if self._active_sdr_backend is not None or self._connect_in_flight:
            return True
        if self._auto_enum_pending:
            return True
        # 离线模式（conftest/CI 默认 MBDSDR_OFFLINE=1）：不碰真实硬件。
        # 否则启动 200ms 后就去枚举 USB —— 在测试进程里会同步阻塞（本机
        # RTL-SDR 处于异常态时阻塞发生在原生层、不释放 GIL，整个会话挂死，
        # 连 faulthandler 都转储不出栈）。离线就不该有硬件副作用。
        if os.environ.get("MBDSDR_OFFLINE") == "1":
            self._show_no_rtl_hint("离线模式（未枚举硬件）。" + _NO_SDR_HINT,
                                   brief=_NO_SDR_BRIEF,
                                   brief_wide=_NO_SDR_BRIEF_WIDE)
            return True
        return False

    def _auto_enum_worker(self, attempt: Optional[int] = None) -> None:
        """后台线程只枚举和构造后端，不打开硬件；连接由 GUI 统一闸门执行。

        省略 attempt 供既有同步诊断调用方使用，默认绑定当前尝试代次。
        """
        if attempt is None:
            attempt = self._auto_enum_attempt
        try:
            from mbdsdr_ai.sdr_backend import (
                enumerate_all_sdr_devices, build_backend_for_device)
            devices = enumerate_all_sdr_devices()
        except Exception as e:  # noqa: BLE001
            logger.warning("异步设备枚举失败: %s: %s", type(e).__name__, e); self._emit_auto_enum({"error": "设备枚举失败：请检查驱动与 USB 连接后重试（原因见诊断日志）"}, attempt)
            return
        chosen = self._pick_auto_device(devices)
        if chosen is None:
            self._emit_auto_enum({"devices": devices}, attempt)
            return
        try:
            backend = build_backend_for_device(chosen)
        except Exception as e:  # noqa: BLE001
            logger.warning("构造 SDR 后端失败: %s: %s", type(e).__name__, e); self._emit_auto_enum({"error": "构造 SDR 后端失败：请检查驱动与运行库后重试（原因见诊断日志）"}, attempt)
            return
        if backend is None:
            self._emit_auto_enum({"devices": devices}, attempt)
            return
        self._emit_auto_enum({"backend": backend, "device": chosen}, attempt)

    def _emit_auto_enum(self, payload: dict, attempt: int) -> None:
        try:
            self._auto_enum_ready.emit({"auto_attempt": attempt, **payload})
        except RuntimeError:
            # 窗口已销毁：Qt 拒绝向已删除对象排队，属正常退出路径。
            pass

    @staticmethod
    def _pick_auto_device(devices):
        """选源优先级：RTL-SDR 原生棒（driver == "rtlsdr"）→ 任意真实设备。"""
        other_dev = None
        for dev in devices:
            if not isinstance(dev, dict):
                continue
            drv = (dev.get("driver") or "").lower()
            if drv == "rtlsdr":
                return dev
            if other_dev is None:
                other_dev = dev
        return other_dev

    @Slot(object)
    def _on_auto_enum_ready(self, payload: dict) -> None:
        """GUI 线程接收枚举结果；过期结果关闭后端，当前结果走统一连接闸门。"""
        backend = payload.get("backend")
        attempt = payload.get("auto_attempt")
        # 旧回执只负责关闭自己的后端，绝不能清新尝试的 pending/连接闸门。
        if attempt != self._auto_enum_attempt:
            if backend is not None:
                self._close_late_backend(backend, "迟到自动枚举结果")
            return
        self._auto_enum_pending = False
        if (self._active_sdr_backend is not None
                or self._connect_in_flight):
            if backend is not None:
                self._close_late_backend(backend, "迟到自动枚举结果")
            return
        if backend is not None or payload.get("device") is not None:
            self._sdr_auto_reconnect_wanted = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(True)
        if backend is not None:
            ok = self._connect_backend(
                backend,
                sample_rate=float(self._startup_sample_rate()),
                gain=20.0,
                ppm=0,
                agc=True,
                offset_tuning=False,
                device=payload.get("device"),
            )
            if not ok:
                if not self.connect_still_settling:
                    # 超时返回后 worker 可能已完成但回调尚未投递。关闭前先
                    # 作废该尝试，避免迟到成功把已关闭后端重新安装为在线。
                    attempt = self._connect_attempt
                    context = self._connect_contexts.get(attempt)
                    if context is not None and context.get("backend") is backend:
                        self._connect_attempt += 1
                        self._connect_contexts.pop(attempt, None)
                        self._connect_in_flight = False
                        self._close_late_backend(
                            backend, "自动连接超时后完成，关闭前作废",
                            reservation_token=context.get("reservation_token"))
                    else:
                        self._close_late_backend(backend, "自动连接确定失败")
                    self._schedule_sdr_reconnect()
            return
        if "error" in payload:
            self._show_no_rtl_hint(str(payload['error']))
            self._schedule_sdr_reconnect()
            return
        self._auto_select_and_connect(payload.get("devices") or [])
        if self._active_sdr_backend is None:
            self._schedule_sdr_reconnect()

    def _auto_select_and_connect(self, devices) -> None:
        """GUI 线程：按优先级选源 → 构造后端 → 连接（失败给排查提示）。"""
        from mbdsdr_ai.sdr_backend import build_backend_for_device
        chosen = self._pick_auto_device(devices)
        if chosen is None:
            # 真的没设备：明确提示，不弹对话框、不造假。
            # 默认 USB 走 SoapySDR（无 GPL）；pyrtlsdr 仅可选自装。
            self._show_no_rtl_hint(_NO_SDR_HINT, code="device_not_found",
                                   brief=_NO_SDR_BRIEF,
                                   brief_wide=_NO_SDR_BRIEF_WIDE)
            return

        # 构造后端并连接（默认参数：采样率按性能档 _perf_default_sample_rate()
        # ——默认省电 1.024 MS/s，非内核 2.4 MS/s 设备基准；AGC 开、PPM 0、offset 关）
        try:
            backend = build_backend_for_device(chosen)
        except Exception as e:
            logger.warning("构造 SDR 后端失败: %s: %s", type(e).__name__, e); self._show_no_rtl_hint("构造 SDR 后端失败：请检查驱动与运行库后重试（原因见诊断日志）",
                                   code=classify_connect_error(str(e)))
            return
        if backend is None:
            self._show_no_rtl_hint(_NO_SDR_HINT, code="device_not_found",
                                   brief=_NO_SDR_BRIEF,
                                   brief_wide=_NO_SDR_BRIEF_WIDE)
            return

        ok = self._connect_backend(
            backend,
            sample_rate=float(self._startup_sample_rate()),
            gain=20.0,
            ppm=0,
            agc=True,
            offset_tuning=False,
            device=chosen,
        )
        if not ok:
            # 连接失败：状态栏已由 _connect_backend 写了错误；补充无设备引导。
            # 链接沿用 _connect_backend 分类出的同一个 code，避免两条提示
            # 对同一次失败给出两个不同的「怎么办」。
            self._show_no_rtl_hint(
                "RTL-SDR 连接失败：检查 Zadig WinUSB 驱动 / SoapySDR 驱动 / 设备是否被占用",
                code=getattr(self, "_last_connect_code", None))

    def _show_no_rtl_hint(self, message: str, code=None, brief=None,
                          brief_wide=None):
        """无设备 / 枚举失败时：状态栏 + 频谱上方横幅同时显示明确提示。

        绝不静默走假后端、绝不显示"已连接"。``brief`` 是首屏短句（说人话），
        ``brief_wide`` 是宽栏用的完整短句；横幅按实际预算二选一
        （见 ``_apply_responsive_chrome``）。完整排查 ``message`` 保留在
        tooltip 与状态栏「查看怎么办」里——「页面极简」不等于把信息删掉，
        是把它放到该去的地方。
        """
        shown = brief or message
        try:
            self._show_error_status(shown, code, 8000)
        except Exception:
            pass
        try:
            if self._no_device_hint is not None:
                # 文本不再加两端字面空格：标签居中，QSS 已有 8px padding；
                # 字面空格只会白吃省略预算（2 空格/端 = 24px/端）。
                self._no_device_hint_full = str(shown)
                self._no_device_hint_wide_full = (
                    str(brief_wide) if brief_wide else "")
                self._no_device_hint_detail = str(message)
                self._no_device_hint.setText(str(shown))
                self._no_device_hint.setToolTip(message)
                self._no_device_hint.setVisible(True)
                # 标签刚可见时 width() 可能是旧值/默认宽（频谱页尚未布局）；
                # 同步量一次，之后标签每次真实改宽都由 eventFilter 的
                # Resize 分支补量（否则窗口变宽后横幅会一直停在窄形态）。
                self._apply_responsive_chrome()
                # S1：横幅在「频谱」页里，而首启默认页是「星象仪模式」——不切页
                # 用户根本看不到（状态栏 8 秒后也消失）。提示出现即把该页带到
                # 前台；这是"没有设备"的唯一引导，优先级高于保留上次页签。
                page = getattr(self, "_spectrum_page", None)
                lt = getattr(self, "left_tab", None)
                if page is not None and lt is not None:
                    lt.setCurrentWidget(page)
        except Exception:
            pass
        try:
            self.status_conn.setText("未连接")
        except Exception:
            pass

    @staticmethod
    def _resolve_device_display_name(backend) -> tuple:
        """受保护地取设备显示名，返回 ``(显示名, 名称是否可读)``。

        不是所有后端都有 ``device.name``：BladeRF / LimeSDR 的后端不是
        ``SDRBackend`` 子类（`bladerf_params.py:346`、`limesuite_params.py:367`），
        直取属性会抛 ``AttributeError``。连接成功槽里这行一旦抛出，后面的
        增益范围收放、参数下发、读数回填全部被跳过，界面停在"半个连接"。
        所以统一在这里取值：拿不到就用后端类名兜底，并把"读不到"作为
        可见事实返回，由调用方写进设备槽/状态栏，绝不静默降级。
        """
        dev = getattr(backend, "device", None)
        name = getattr(dev, "name", None) if dev is not None else None
        if isinstance(name, str) and name.strip():
            return name.strip(), True
        return (type(backend).__name__ or "未命名设备"), False

    #: 硬件 connect 的后台等待上限：超过就按失败处理，别把界面锁死在「连接中」。
    _CONNECT_WAIT_TIMEOUT_MS = 20000

    def _connect_worker_alive(self) -> bool:
        """上一次 connect 的后台线程是否还活着（超时窗口里它仍卡在 connect()）。"""
        worker = getattr(self, "_connect_worker", None)
        return bool(worker is not None and worker.is_alive())

    @property
    def connect_still_settling(self) -> bool:
        """「上一次连接仍在收尾」：超时返回后线程未退出，不能再起第二根。"""
        return bool(self._connect_in_flight and self._connect_worker_alive())

    def _connect_busy_reason(self) -> str:
        """连接闸门的唯一判定：空闲返回空串，忙则返回给用户看的原因。

        收尾态（上次超时但线程还卡在 connect()）**不能**当空闲：此时再起一根
        线程就是两根抢同一根棒子。线程真的退出后，闸门才回落成空闲。
        """
        enum_thread = getattr(self, "_auto_enum_thread", None)
        if self._auto_enum_pending and enum_thread is not None and enum_thread.is_alive():
            return "正在自动枚举设备，请等本次连接结束"
        if self._connect_in_flight and not self._connect_worker_alive():
            self._connect_in_flight = False
        if not self._connect_in_flight:
            return ""
        if self.connect_still_settling:
            return (f"上一次连接仍在收尾（后台仍卡在 connect()，最多再等 "
                    f"{self._CONNECT_WAIT_TIMEOUT_MS // 1000} 秒）")
        return "正在连接设备，请等本次连接结束"

    def _set_connect_busy(self, busy: bool) -> None:
        """连接进行中：按钮置灰并改文案「连接中…」，结束后恢复「连接」。

        连接是阻塞调用（RTL-SDR 实测 2.0 s），置灰挡住重复点击；
        只改标签不改按钮，用户仍会连点并触发「正在连接」的拒绝提示。
        """
        btn = getattr(self, "connect_btn", None)
        if btn is None:
            return
        try:
            btn.setEnabled(not busy)
            btn.setText("连接中…" if busy else self.tr("连接"))
        except Exception:
            pass

    def _connect_backend_in_background(self, backend,
                                       meta: Optional[dict] = None) -> Optional[bool]:
        """把原生 ``connect()`` 丢到后台线程，GUI 线程用嵌套事件循环等结果。

        原生 connect 实测 2.0 s（USB 打开 + 调谐器探测），原先直接在 GUI 线程
        调用、只在前面 ``processEvents()`` 冲一次事件循环：这 2 s 里窗口不重绘，
        「连接中」标签停在旧值，用户看到的就是「点了没反应」。
        这里保持同步返回语义（调用方仍在连接结束后接着切状态/下发参数），
        但等待期间持续处理事件：窗口能重绘、能拖动，状态栏提示真的在刷。

        返回 **三态**：``True/False`` = 有结论；``None`` = 等待超时（结果未知）。
        超时不是失败：后台仍卡在同一句柄上，终态由 ``_on_connect_finished``
        按硬件真实结果补上。
        """
        busy = self._connect_busy_reason()
        if busy:
            self.statusBar().showMessage(busy, MSG_IMPORTANT)
            if self.connect_still_settling:
                logger.warning("拒绝第二次连接：上一次 connect 仍在后台收尾，"
                               "不新增线程（避免两根线程抢同一根棒子）")
            return False
        if (meta or {}).get("recovery"):
            self._sdr_reconnect_timer.stop()
            self._sdr_reconnect_due_monotonic = 0.0
        else:
            self._stop_sdr_auto_reconnect()
        self._connect_in_flight = True
        self._set_connect_busy(True)
        attempt = self._connect_attempt + 1
        self._connect_attempt = attempt
        box: dict = {}
        context = {"attempt": attempt, "backend": backend, "box": box,
                   "waiting": True}
        context.update(meta or {})
        self._connect_contexts[attempt] = context

        def _worker() -> None:
            try:
                box["ok"] = bool(backend.connect())
            except Exception as exc:  # noqa: BLE001 - 交回 GUI 线程按原口径处理
                box["exc"] = exc
            finally:
                # 结果回投 GUI 线程：超时之后才返回的成功/失败仍要修正终态。
                try:
                    self._connect_relay.finished.emit(attempt)
                except RuntimeError:
                    pass

        worker = threading.Thread(target=_worker, name="sdr-connect", daemon=True)
        loop = QEventLoop()
        poll = QTimer()
        poll.setInterval(30)
        watchdog = QTimer()
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(loop.quit)

        def _check() -> None:
            if not worker.is_alive():
                loop.quit()

        poll.timeout.connect(_check)
        try:
            poll.start()
            worker.start()
            # nested QEventLoop 期间 closeEvent 可重入，必须在 exec() 前
            # 就能看到 worker；不能等 finally 才发布。
            self._connect_worker = worker
            watchdog.start(self._CONNECT_WAIT_TIMEOUT_MS)
            loop.exec()
        finally:
            poll.stop()
            watchdog.stop()
            # 超时返回 ≠ 线程退出：worker 仍卡在 connect() 时必须保持「收尾」态，
            # 否则闸门重新打开，用户再点一下就是第二根线程抢同一根棒子。
            self._connect_worker = worker
            self._connect_in_flight = worker.is_alive()
            context["waiting"] = False
            # 等待窗口结束就恢复按钮：超时后仍要能点「连接」重试（闸门会给
            # 明确的「仍在收尾」提示），按钮不能永久停在「连接中…」。
            self._set_connect_busy(False)
        if worker.is_alive():
            # 超时 ≠ 失败：不写「连接失败」、不 disconnect（那会和仍在跑的
            # connect() 抢设备），只把「结果未知、仍在收尾」如实告诉用户。
            logger.warning("设备 connect 超过 %d ms 未返回：结果未知，"
                           "后台留在 connect() 里收尾（尝试 %d）",
                           self._CONNECT_WAIT_TIMEOUT_MS, attempt)
            try:
                name = getattr(getattr(backend, "device", None), "name", "") or "设备"
                self.conn_label.setText(f"  状态: 连接中 {name}（收尾）  ")
                self.status_conn.setText(f"连接中 {name}（收尾）")
            except Exception:
                pass
            return None
        # 正常返回路径消费本次结果：迟到的重复回投不再改 UI。
        self._connect_settled_attempt = attempt
        self._connect_contexts.pop(attempt, None)
        # 等待期间用户可能已断开/切换设备（_teardown_connection 会递增尝试号）。
        # 这与超时回投的 stale 判定必须一致：尚未消费的 True 同样不能安装后端。
        if attempt != self._connect_attempt:
            self._close_late_backend(
                backend, "连接完成，但已被新意图作废",
                reservation_token=context.get("reservation_token"))
            return False
        if "exc" in box:
            raise box["exc"]
        return bool(box.get("ok"))

    def _connect_backend(self, backend, sample_rate: float = float(DEFAULT_SAMPLE_RATE_HZ),
                         gain: float = 20.0, ppm: int = 0,
                         agc: bool = True, offset_tuning: bool = False,
                         bandwidth: float = 0.0,
                         already_connected: bool = False,
                         device: Optional[dict] = None,
                         recovery: bool = False) -> bool:
        """通用后端连接流程：connect → 成功则切状态 + 下发参数 + 启动 IQ 流。

        被 _connect_dialog（用户手动选设备）和 _auto_enumerate_and_connect
        （启动自动选 RTL）共用。连接失败返回 False 并写状态栏，不抛异常。
        红线：硬件失败绝不静默切 mock 报 success。
        """
        # 上一次连接还在后台跑（含「已超时但线程仍卡在 connect()」的收尾态）：
        # 此时拆旧后端会把正在被 open 的同一个设备拽走，直接拒绝本次操作，
        # 并说清是还在连还是仍在收尾，让用户知道该等多久。
        busy = self._connect_busy_reason()
        if busy:
            self.statusBar().showMessage(busy, MSG_IMPORTANT)
            return False
        if recovery:
            self._sdr_reconnect_timer.stop()
            self._sdr_reconnect_due_monotonic = 0.0
        else:
            self._stop_sdr_auto_reconnect()
        self._auto_enum_attempt += 1
        self._auto_enum_pending = False
        # B1：切换设备必须先幂等拆除旧连接（停读线程/释放硬件/清 UI 连接态）。
        # 不拆旧后端会出现两种坏状态：旧后端继续供数（界面换了、数据还是旧的）；
        # 同一根棒子被自己占着，新 connect 直接 ACCESS(-3) 失败。
        # 切换设备前先抓住当前调谐：teardown 会 set_connected(False) 清空
        # 频率真值，不先存就会退回落 98.5 MHz 默认——用户切个设备就被换台。
        carried_freq = None
        if self._active_sdr_backend is not None:
            try:
                carried_freq = float(self.control_panel.get_frequency_hz())
            except Exception as exc:  # noqa: BLE001 - 读不到就退回默认，但要留证
                logger.warning("切换设备前读取当前频率失败: %s: %s",
                               type(exc).__name__, exc)
        previous = self._active_sdr_backend
        if previous is not None:
            # 防呆：发射中切换设备会立即停波并释放设备，先确认；
            # 取消则整条切换都不做，保持当前设备与发射。
            if (self._tx_session is not None
                    and not self._confirm_stop_tx("切换设备")):
                self.statusBar().showMessage("已取消切换（发射继续）", MSG_NORMAL)
                return False
            # 防呆：录音中切换设备同样会停录落盘，先确认；取消则整条切换不做。
            if self._recording and not self._confirm_stop_recording("切换设备"):
                self.statusBar().showMessage("已取消切换（录音继续）", MSG_NORMAL)
                return False
        #: 拆旧链路/开硬件前原子预留桌面占用；活动租约或未知状态都 fail-closed。
        reservation_token, lease_code, lease_reason = self._reserve_sdr_connect()
        if reservation_token is None:
            self._last_connect_code = lease_code
            self._show_error_status(lease_reason, lease_code, MSG_IMPORTANT)
            return False
        if previous is not None:
            # 只有用户确认切换后才作废旧端点；取消必须保留当前设备的
            # rtl_tcp 恢复目标，否则后续掉线会错误退回 USB 枚举。
            if not recovery:
                self._clear_sdr_recovery_target()
            # 新尝试已持有预留，拆旧连接时不能把它释放掉。
            self._teardown_connection(release_sdr_reservation=False)
            if self._sdr_disconnect_unknown:
                self._show_error_status(
                    "旧 SDR 断开结果未知，未打开新设备；请先重试断开确认释放",
                    "sdr_busy_unknown", MSG_IMPORTANT)
                return False
        # 未连接时没有确认门，非恢复连接同样应丢弃旧目标。
        if not recovery and previous is None:
            self._clear_sdr_recovery_target()
        # 连接是同步阻塞调用（本机 RTL-SDR 原生 connect 实测 2.0 s）：先把
        # 「连接中」写上并冲一次事件循环，否则用户在阻塞期内看到的仍是旧标签。
        attempt_before_wait = self._connect_attempt
        if already_connected:
            # 启动自动连接路径：硬件 connect 已在后台线程完成，这里只做 UI 挂接。
            ok = True
        else:
            try:
                name = getattr(getattr(backend, "device", None), "name", "") or "设备"
                self.conn_label.setText(f"  状态: 连接中 {name}  ")
                self.status_conn.setText(f"连接中 {name}")
                self.statusBar().showMessage(f"正在连接 {name} ...", MSG_QUICK)
            except Exception:
                pass
            try:
                ok = self._connect_backend_in_background(
                    backend,
                    meta={"previous": previous, "carried_freq": carried_freq,
                          "device": device, "recovery": recovery,
                          "reservation_token": reservation_token,
                          "params": dict(
                              sample_rate=float(sample_rate),
                              gain=float(gain), ppm=int(ppm),
                              agc=bool(agc),
                              offset_tuning=bool(offset_tuning),
                              bandwidth=float(bandwidth))})
            except Exception as e:
                ok = False
                try:
                    backend.status.error = f"connect 异常: {e}"
                except Exception:
                    pass

        if ok is None:
            # 超时 = 结果未知，不是失败：后台仍卡在同一句柄上，这里既不写
            # 「连接失败」也不 disconnect（会和仍在跑的 connect() 抢设备）。
            # 终态由后台回投补上；同时给用户明确的下一步（等自动补上 / 重试）。
            self.statusBar().showMessage(
                f"连接结果未知：后台仍在收尾（最多再等 "
                f"{self._CONNECT_WAIT_TIMEOUT_MS // 1000} 秒），完成后会自动补上；"
                "也可等收尾结束后点「连接」重试", MSG_IMPORTANT)
            return False
        if not ok:
            # 后台等待期间 _teardown_connection 已作废本次尝试：stale 路径
            # 已关闭后端，不能再按「本次连接失败」拆一次/改用户当前 UI。
            if (self._connect_settled_attempt > attempt_before_wait
                    and self._connect_settled_attempt != self._connect_attempt):
                return False
            self._report_connect_failure(
                backend, previous, reservation_token=reservation_token)
            return False

        # 连接成功（含超时后由后台回投的成功，见 _on_connect_finished）：
        self._finalize_connect_success(
            backend, sample_rate=float(sample_rate), gain=float(gain),
            ppm=int(ppm), agc=bool(agc), offset_tuning=bool(offset_tuning),
            bandwidth=float(bandwidth), carried_freq=carried_freq,
            device=device)
        return True

    def _report_connect_failure(self, backend, previous, *,
                                late: bool = False, reservation_token=None) -> None:
        """连接失败的唯一落点：状态栏 + 错误码 + 释放后端 + 回滚旧设备。"""
        raw_err = ""
        try:
            raw_err = backend.get_status().error or ""
        except Exception:
            pass
        friendly = self._humanize_error(raw_err) if raw_err else \
            "设备无响应：请检查 USB 棒、librtlsdr 驱动、以及设备是否被 SDR#/GQRX 占用。"
        # 原始错误 → error_catalog code：认不出就不出「查看怎么办」，
        # 绝不硬套一个码把用户带到不相关的条目。
        self._last_connect_code = classify_connect_error(raw_err)
        prefix = "连接失败（后台收尾后返回）：" if late else "连接失败："
        self._show_error_status(f"{prefix}{friendly}",
                                self._last_connect_code, 6000)
        if not self._disconnect_sdr_backend(backend, why="连接失败清理"):
            self._show_error_status(
                "连接失败且后端关闭结果未知；保持桌面 SDR 占用，禁止签发头显租约",
                "sdr_busy_unknown", MSG_IMPORTANT)
            return
        # 切换失败：回滚到拆掉的旧后端，绝不留"未连接"却以为还连着
        if previous is not None:
            restored = self._restore_backend_after_failed_switch(previous, friendly)
            if restored:
                # 原设备重新占用 SDR，当前预留继续作为桌面占用凭据。
                return
        else:
            # 没有可回滚的旧设备：必须把「连接中」收回「未连接」，
            # 不许让一次失败的连接把标签永久停在连接中。
            self.conn_label.setText("  状态: 未连接  ")
            self.status_conn.setText("未连接")
        self._release_sdr_connect_reservation(reservation_token)

    @Slot(int)
    def _on_connect_finished(self, attempt: int) -> None:
        """后台 connect 的结果回投：超时之后才返回的那一半由这里修正终态。

        超时只说明「界面等不及了」，不说明硬件没连上。真实结果回来时，
        状态条与设备面板必须**一起**改——只改一处就等于又造了一个真值源。
        已被用户新意图（断开 / 新一次连接）作废的结果，由本回调关闭后端，
        UI 一律不动。
        """
        context = self._connect_contexts.get(attempt)
        if not context:
            return
        if context.get("waiting"):
            return  # 等待循环还在转：结果由正常返回路径消费
        if attempt <= self._connect_settled_attempt:
            return
        self._connect_settled_attempt = attempt
        self._connect_contexts.pop(attempt, None)
        self._connect_in_flight = False
        box = context.get("box") or {}
        backend = context.get("backend")
        stale = attempt != self._connect_attempt
        if "exc" in box:
            try:
                backend.status.error = f"connect 异常: {box['exc']}"
            except Exception:
                pass
        if "exc" in box or not box.get("ok"):
            if stale:
                self._close_late_backend(
                    backend, "迟到失败（已被新意图作废）",
                    reservation_token=context.get("reservation_token"))
                return
            self._report_connect_failure(
                backend, context.get("previous"), late=True,
                reservation_token=context.get("reservation_token"))
            if context.get("recovery"):
                self._schedule_sdr_reconnect()
            return
        if stale:
            self._close_late_backend(
                backend, "迟到成功，但已被用户新意图作废",
                reservation_token=context.get("reservation_token"))
            return
        params = context.get("params") or {}
        self._finalize_connect_success(
            backend, late=True, carried_freq=context.get("carried_freq"),
            sample_rate=float(params.get("sample_rate", DEFAULT_SAMPLE_RATE_HZ)),
            gain=float(params.get("gain", 20.0)),
            ppm=int(params.get("ppm", 0)),
            agc=bool(params.get("agc", True)),
            offset_tuning=bool(params.get("offset_tuning", False)),
            bandwidth=float(params.get("bandwidth", 0.0)),
            device=context.get("device"))

    def _close_late_backend(self, backend, why: str, *,
                            reservation_token=None) -> None:
        """迟到的结果已作废：由回投方负责释放后端，界面保持用户当前状态。"""
        if self._disconnect_sdr_backend(backend, why=why):
            self._release_sdr_connect_reservation(reservation_token)
            logger.warning("后台 connect %s：已关闭该后端，界面不动", why)
        else:
            logger.warning("后台 connect %s：关闭结果未知，保持桌面占用", why)

    def _finalize_connect_success(self, backend, *, sample_rate: float,
                                  gain: float, ppm: int, agc: bool,
                                  offset_tuning: bool, bandwidth: float,
                                  carried_freq: Optional[float],
                                  late: bool = False,
                                  device: Optional[dict] = None) -> None:
        """连接成功后的唯一挂接路径：正常返回与「迟到成功」都走这里。

        状态条与设备面板必须一起改——只改一处就等于又造了第二个真值源。
        ``late=True`` 表示等待循环已按「结果未知」返回过，这里把终态补回来。
        ``device`` 是本次实际连上的枚举字典：传给设备面板确认身份，否则
        面板只能显示「已连接: 设备」且不检测拔出（2026-11-22 真机日志实证）。
        """
        # 连接成功：停掉旧 worker，切换到真实后端
        self._sdr_auto_reconnect_wanted = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(True)
        self._sdr_auto_reconnect_disabled = False
        self._stop_sdr_auto_reconnect()
        self._sdr_reconnect_state = "connected"
        self._last_connect_code = None
        # 新连接从「正常」开始，清掉上一条链路留下的降级态标记
        self._link_degraded = False
        self._link_degraded_announced = False
        self._link_degraded_code = ""
        self._worker_manager.stop()
        self._worker = None
        self._active_sdr_backend = backend
        self._panels_set_sdr_connected(
            True,
            session_initial=_req_store.ConnectRequest(
                sample_rate_hz=float(sample_rate),
                gain_db=(None if agc else float(gain)),
                ppm=int(ppm),
                bandwidth_hz=float(bandwidth)),
            connected_device=device)
        # 面板入口连上 ≠ 设备收得到 1090；上限提示必须在连接成功路径同步。
        self._sync_adsb_tuner_limit()
        # 设备名必须受保护取值：BladeRF/Lime 后端没有 `.device`，直取会抛
        # AttributeError 打断本槽后续（增益收放/参数下发/回填都不再执行）。
        # 读不到时用后端类名兜底，并把「设备名称不可读」明确写进设备槽/状态栏。
        device_name, name_readable = self._resolve_device_display_name(backend)
        name_suffix = "" if name_readable else "（设备名称不可读）"
        device_type = getattr(getattr(backend, "device", None), "device_type", "")
        host = getattr(backend, "_host", None)
        port = getattr(backend, "_port", None)
        if device_type == "rtl_tcp" and host and port is not None:
            self._sdr_recovery_target = {
                "kind": "rtl_tcp",
                "host": str(host),
                "port": int(port),
                "label": device_name,
                "session": self._sdr_recovery_session,
                "params": {
                    "sample_rate": float(sample_rate),
                    "gain": float(gain),
                    "ppm": int(ppm),
                    "agc": bool(agc),
                    "offset_tuning": bool(offset_tuning),
                    "bandwidth": float(bandwidth),
                },
            }
        else:
            self._sdr_recovery_target = None
        try:
            self.conn_label.setText(f"  状态: {device_name}{name_suffix}  ")
            self.conn_label.setStyleSheet(self._conn_label_qss(True))
            self.status_conn.setText(f"{device_name}{name_suffix}")
        except Exception:
            pass
        self.connect_btn.setEnabled(False)
        self.connect_btn.setStyleSheet("")
        self.disconnect_btn.setEnabled(True)
        try:
            self.spectrum.set_connected(True)
        except Exception:
            pass
        try:
            if self._no_device_hint is not None:
                self._no_device_hint.setVisible(False)
        except Exception:
            pass
        # 迟到的成功：等待循环已按「结果未知」返回过，终态文案要说明它是补上的。
        late_note = "（后台完成后补上）" if late else ""
        # 「已连接 X」是用户判断链路是否成立的唯一结论，必须挡住紧随其后的
        # 能力协商播报（紧随的 _apply_connect_params 会写「本设备不支持：…」，
        # 裸 showMessage 会把它顶掉——真机实测用户看不到「已连接」）。
        if name_readable:
            self._hold_status(f"已连接 {device_name}{late_note}", MSG_NORMAL)
        else:
            self._hold_status(
                f"已连接 {device_name}，但设备名称不可读（后端未提供 device.name）"
                f"{late_note}", MSG_IMPORTANT)

        # 增益动态范围：按所连设备能力收放面板滑杆（此前 0-49/0-50 硬编码
        # 是"RTL-SDR 典型"占位，接到别的设备也不动）。失败仅忽略——滑杆
        # 退回硬编码兜底范围，不影响连接。
        try:
            max_gain = float(getattr(getattr(backend, "device", None), "max_gain", 0.0) or 0.0)
            if max_gain > 0:
                for _pname in ("control_panel", "module_panel"):
                    _panel = getattr(self, _pname, None)
                    _fn = getattr(_panel, "set_gain_range", None)
                    if callable(_fn):
                        _fn(0.0, max_gain)
        except Exception as e:  # noqa: BLE001
            logger.warning("增益范围动态收放失败（已忽略，滑杆保持兜底范围）: %s", e)

        # 连接后立即下发默认中心频率：切换设备沿用切换前的调谐，
        # 首次连接才退回落 98.5 MHz。
        #
        # 0 Hz / NaN / 负数一律视为「没有有效值」：配置里默认写的是 0，
        # 早期实现直接把它下发，FC0012 判越界 → set_frequency 返回 False →
        # 状态栏报「初始频率 未生效」，而设备其实好好地在 98 MHz 上等着。
        # 用户视角这就是"插上棒子却提示失败"，必须回退而不是硬发。
        default_freq = 98_500_000.0
        if carried_freq is not None:
            default_freq = carried_freq
        else:
            try:
                _cp_freq = float(self.control_panel.get_frequency_hz())
            except Exception:
                _cp_freq = 0.0
            if not math.isfinite(_cp_freq) or _cp_freq <= 0.0:
                logger.warning(
                    "控制面板频率无效（%r）：不下发，连接默认回退 %.3f MHz",
                    _cp_freq, 98.5)
                default_freq = 98_500_000.0
            else:
                default_freq = _cp_freq

        # 下发设备参数：False 与异常同等算失败。旧实现只看异常、且两处直接
        # `except: pass`，会出现「已连接」但采样率/带宽根本没落到位。
        # 失败项的 warning + 状态栏提示在 _apply_connect_params 内统一发出。
        self._apply_connect_params(
            backend, sample_rate=float(sample_rate), bandwidth=float(bandwidth),
            freq=default_freq, ppm=int(ppm), offset=bool(offset_tuning),
            agc=bool(agc), gain=float(gain))
        # 设备侧真实读数回填（频率/增益）：拿不到就保持「—」，绝不编造
        try:
            self._backfill_real_rf_readings()
        except Exception as e:  # noqa: BLE001
            logger.warning("真实频率/增益回填失败（界面保持「—」）: %s", e)
        self._update_status_bar()
        # 设备就绪 → 发射频点读数就位（此后只在频率/目标变化时重算）
        self._refresh_tx_readout()
        self._refresh_tx_button_state()
        # 启动真实 IQ 流：频谱/录制/声卡全部接通
        self._start_iq_streams()

    def _restore_backend_after_failed_switch(self, previous, reason: str) -> bool:
        """设备切换失败后的回滚：重新连回旧后端，连不上就如实停在未连接。

        画面/数据必须和"真连着的设备"一致：能回滚就连回旧设备并重启流水线；
        回滚也失败时保留明确的"未连接"与失败原因，不做任何假展示。
        """
        try:
            ok = bool(previous.connect())
        except Exception:
            ok = False
        if not ok:
            self.statusBar().showMessage(
                f"切换失败（{reason}），原设备也无法重新连接；请检查后手动连接。",
                MSG_IMPORTANT)
            return False
        self._active_sdr_backend = previous
        self._panels_set_sdr_connected(True)
        self._sync_adsb_tuner_limit()
        try:
            name = previous.device.name
        except Exception:
            name = "原设备"
        try:
            self.conn_label.setText(f"  状态: {name}  ")
            self.conn_label.setStyleSheet(self._conn_label_qss(True))
            self.status_conn.setText(name)
        except Exception:
            pass
        try:
            self.spectrum.set_connected(True)
        except Exception:
            pass
        self.connect_btn.setEnabled(False)
        self.disconnect_btn.setEnabled(True)
        self._start_iq_streams()
        self._hold_status(
            f"切换失败（{reason}），已恢复原设备 {name}")
        return True

    def _export_observation_archive_dialog(self):
        """文件 → 导出观测档案：复用档案校验与原子 JSON/CSV 写出。"""
        from mbdsdr_ai.observation_record import load_record

        start_dir = ""
        try:
            start_dir = str(getattr(self.settings, "record_dir", "") or "")
        except Exception:
            start_dir = ""
        archive, _ = QFileDialog.getOpenFileName(
            self, "选择要导出的观测档案", start_dir,
            "观测档案 (*.observation.json);;JSON (*.json);;所有文件 (*.*)")
        if not archive:
            return
        record, err = load_record(archive)
        if err:
            self._show_error_dialog(QMessageBox.Warning, "导出观测档案", "这份观测档案读不出来。下一步：确认文件存在且格式正确后重试。\n原始信息：" + str(err))
            return
        errors = record.validate_for_export()
        if errors:
            QMessageBox.warning(self, "导出观测档案", "这份观测档案还不能导出：\n" + "；".join(errors) + "\n下一步：按提示补全或修正后再导出。")
            return
        stem = archive[:-len(".observation.json")] \
            if archive.lower().endswith(".observation.json") else os.path.splitext(archive)[0]
        default_path = stem + ".csv"
        path, selected_filter = QFileDialog.getSaveFileName(
            self, "导出观测档案", default_path,
            "CSV 表格 (*.csv);;JSON 档案 (*.json)")
        if not path:
            return
        is_csv = selected_filter.startswith("CSV") or path.lower().endswith(".csv")
        suffix = ".csv" if is_csv else ".json"
        if not path.lower().endswith(suffix):
            path += suffix
        ok, write_error = record.write_csv(path) if is_csv else record.write_json(path)
        if not ok:
            QMessageBox.warning(self, "导出观测档案", (write_error or "写入失败") + "\n下一步：确认目标目录可写、文件未被其它程序占用后重试。")
            return
        detail = (
            f"已导出：{path}\n"
            f"时间来源：{record.time.get('source') or '未标注'}\n"
            f"站址来源：{record.site.get('source') or '未标注'}\n"
            f"设备：{record.device.get('driver') or '未标注'}\n"
            f"证据强度：{record.evidence}\n"
            f"产物：{len(record.products)} 个")
        QMessageBox.information(self, "导出完成", detail)
        self.statusBar().showMessage(f"观测档案已导出：{path}", MSG_NORMAL)

    def _export_spatial_bundle_dialog(self):
        """文件 → 导出头显观测包：选档案与输出目录，调 CLI 同一份实现。

        导出本身在 ``desktop/spatial_export.py``，它只做壳，不重写星表/频谱/
        解调逻辑；失败时把 CLI 的 stderr 原文弹给用户，不谎报成功。
        """
        try:
            from desktop.spatial_export import (
                default_out_dir, export_spatial_bundle)
        except ImportError:  # 脚本上下文（python desktop/main.py）
            from spatial_export import (  # type: ignore[no-redef]
                default_out_dir, export_spatial_bundle)

        start_dir = ""
        try:
            start_dir = str(getattr(self.settings, "record_dir", "") or "")
        except Exception:
            start_dir = ""
        archive, _ = QFileDialog.getOpenFileName(
            self, "选择观测档案", start_dir,
            "观测档案 (*.observation.json);;JSON (*.json);;所有文件 (*.*)")
        if not archive:
            return

        out_dir = QFileDialog.getExistingDirectory(
            self, "选择输出目录（头显观测包）", default_out_dir(archive))
        if not out_dir:
            return

        self._hold_status("正在导出头显观测包...", MSG_IMPORTANT)
        ok, message = export_spatial_bundle(archive, out_dir)
        if ok:
            QMessageBox.information(self, "导出完成", message)
        else:
            QMessageBox.warning(self, "导出失败", str(message) + "\n下一步：确认输出目录可写、磁盘空间足够后重试。")

    def _device_station_triplet(self):
        """网关取站址的唯一来源：主窗当前站址（GNSS/手填都写这里）。"""
        return (self._observer_lat, self._observer_lon,
                self._observer_alt_m)

    def _device_station_source_kind(self) -> str:
        """站址来源三态：只有真 GNSS fix 才是 gnss，其余静态站址一律 manual。

        ``preview``（示例占位）与 ``None`` 都不算已知来源，交给网关收敛成 none；
        头显据此显示「来源未知」，不把示例站址说成 GNSS。
        """
        source = getattr(self, "_observer_source", None)
        if source == "gnss":
            return "gnss"
        if source in ("config", "place", "manual"):
            return "manual"
        return "none"

    def _device_sdr_busy(self) -> bool:
        """网关租约仲裁的桌面占用真值：连接预留或真实后端已连接。

        异常/未知形状不猜成空闲，直接上抛给网关的 ``sdr_busy_unknown`` 分支。
        """
        with self._sdr_arbitration_lock:
            if self._sdr_connect_reservation is not None:
                return True
            if self._sdr_disconnect_unknown:
                return True
            backend = getattr(self, "_active_sdr_backend", None)
            if backend is None:
                return False
            status = getattr(backend, "status", None)
            if status is not None and hasattr(status, "connected"):
                value = status.connected
            else:
                connected = getattr(backend, "is_connected", None)
                value = connected() if callable(connected) else connected
            if not isinstance(value, bool):
                raise RuntimeError("无法确认桌面 SDR 后端连接状态")
            return value

    def _reserve_sdr_connect(self):
        """原子检查活动租约并预留桌面连接；返回 ``(token, error_code, reason)``。"""
        token = object()
        with self._sdr_arbitration_lock:
            if self._sdr_disconnect_unknown:
                return None, "sdr_busy_unknown", (
                    "桌面 SDR 仍有关闭结果未知的后端，未连接新设备；"
                    "请先重试断开并确认硬件已释放")
            dlg = getattr(self, "_device_gateway_dialog", None)
            if dlg is not None and callable(getattr(dlg, "sdr_lease_status", None)):
                try:
                    state = dlg.sdr_lease_status()
                    if not isinstance(state, dict) or not isinstance(
                            state.get("active"), bool):
                        raise RuntimeError("租约状态缺少有效 active 字段")
                except Exception as exc:  # noqa: BLE001 - 未知就拒绝连接
                    return None, "sdr_busy_unknown", (
                        "无法确认头显 SDR 租约状态，未连接桌面 SDR："
                        f"{type(exc).__name__}: {exc}")
                if state["active"]:
                    lease = state.get("lease")
                    if not isinstance(lease, dict):
                        return None, "sdr_leased", (
                            "SDR 已被有效头显租约占用，未连接桌面 SDR；"
                            "请等待持有者释放或租约到期")
                    role = str(lease.get("role") or "headset")
                    name = str(lease.get("name") or "头显")
                    expires = lease.get("expires_utc") or "未知时间"
                    return None, "sdr_leased", (
                        f"SDR 已被有效头显租约占用（{role}「{name}」，"
                        f"到 {expires}），未连接桌面 SDR")
                self._sdr_connect_reservation = token
                return token, "", ""
            gw = getattr(dlg, "_gateway", None)
            if gw is not None and getattr(gw, "sdr_lease_enabled", False):
                try:
                    state = gw.sdr_leases.status()
                    if not isinstance(state, dict) or not isinstance(
                            state.get("active"), bool):
                        raise RuntimeError("租约状态缺少有效 active 字段")
                except Exception as exc:  # noqa: BLE001 - 未知就拒绝连接
                    return None, "sdr_busy_unknown", (
                        "无法确认头显 SDR 租约状态，未连接桌面 SDR："
                        f"{type(exc).__name__}: {exc}")
                if state["active"]:
                    lease = state.get("lease")
                    if not isinstance(lease, dict):
                        return None, "sdr_leased", (
                            "SDR 已被有效头显租约占用，未连接桌面 SDR；"
                            "请等待持有者释放或租约到期")
                    role = str(lease.get("role") or "headset")
                    name = str(lease.get("name") or "头显")
                    expires = lease.get("expires_utc") or "未知时间"
                    return None, "sdr_leased", (
                        f"SDR 已被有效头显租约占用（{role}「{name}」，"
                        f"到 {expires}），未连接桌面 SDR")
            self._sdr_connect_reservation = token
            return token, "", ""

    def _disconnect_sdr_backend(self, backend, *, why: str) -> bool:
        """关闭后端；失败时保留可重试所有者并持续标记桌面占用。"""
        try:
            backend.disconnect()
        except Exception as exc:  # noqa: BLE001 - 关闭未知不能授权他人
            with self._sdr_arbitration_lock:
                self._sdr_disconnect_unknown[id(backend)] = backend
            logger.error("SDR 后端关闭失败（%s）：%s: %s；保持桌面占用",
                         why, type(exc).__name__, exc)
            self._schedule_sdr_disconnect_retry(); return False
        with self._sdr_arbitration_lock:
            self._sdr_disconnect_unknown.pop(id(backend), None)
        return True

    def _retry_sdr_disconnects(self) -> bool:
        """显式重试所有关闭未知的后端；全部确认关闭后才解除占用。"""
        with self._sdr_arbitration_lock:
            pending = list(self._sdr_disconnect_unknown.values())
        for backend in pending:
            self._disconnect_sdr_backend(backend, why="重试关闭")
        with self._sdr_arbitration_lock:
            return not self._sdr_disconnect_unknown

    def _release_sdr_connect_reservation(self, token) -> None:
        """只释放当前尝试自己的预留，迟到清理不能撤销新会话。"""
        with self._sdr_arbitration_lock:
            if token is not None and self._sdr_connect_reservation is token:
                self._sdr_connect_reservation = None

    def _refresh_remote_sky_snapshot(self) -> None:
        """GUI 线程刷新远程天空缓存；HTTP 线程绝不直接读取 RFSkyView。"""
        try:
            from desktop.remote_sky import build_sky_snapshot
        except ImportError:
            from remote_sky import build_sky_snapshot
        sky = getattr(self, "sky_view", None)
        dialog = getattr(self, "_device_gateway_dialog", None)
        if sky is None or dialog is None or getattr(dialog, "_gateway", None) is None:
            return
        try:
            snapshot = build_sky_snapshot(sky)
        except Exception as exc:  # noqa: BLE001 - 远端必须看到失败原因
            snapshot = {"ok": False, "error": "sky_snapshot_failed",
                        "reason": f"{type(exc).__name__}: {exc}"}
        with self._remote_sky_lock:
            self._remote_sky_cache = snapshot
            self._remote_sky_captured_mono = time.monotonic()

    def _device_sky_view(self):
        """网关 /sky 的唯一来源：返回缓存副本，不碰 Qt、不暴露控制能力。"""
        with self._remote_sky_lock:
            snapshot = deepcopy(self._remote_sky_cache)
            captured = self._remote_sky_captured_mono
        if captured is None or not snapshot.get("ok"):
            return None
        age = max(0.0, time.monotonic() - captured)
        if age > 15.0:
            return None
        snapshot["age_s"] = round(age, 3)
        snapshot["stale"] = age > 6.0
        return snapshot

    def _device_runtime_sources(self):
        """网关硬件状态的唯一快照：主窗当前 SDR 后端 + 真实 GNSS 监视器。"""
        from mbdsdr_ai.runtime_sources import RuntimeSources

        sources = RuntimeSources()
        sources.set_sdr(_DesktopRuntimeSource(self))
        # 用户手动断开后，即使后台 stop 尚未完成，也不得把旧 monitor 当作
        # 当前在线证据发布给 /status。
        monitor = None if self._gnss_auto_disabled else getattr(self, "_gnss", None)
        sources.set_gnss(monitor)
        snapshot = sources.snapshot()
        gnss = dict(snapshot.get("gnss") or {})
        gnss.pop("lat_deg", None)
        gnss.pop("lon_deg", None)
        return {"sdr": snapshot.get("sdr"), "gnss": gnss}

    def _device_spectrum_frame(self):
        """网关 /spectrum 的唯一来源：主窗当前一帧真实幅度谱。

        未连接/已停止时 `has_live_data` 为 False（断开即清空），这里返回 None，
        网关回 503；不取示例谱、不补零。
        """
        gen = getattr(getattr(self, "spectrum", None), "generator", None)
        if gen is None or not getattr(gen, "has_live_data", False):
            return None
        return {
            "center_freq_hz": float(gen.center_freq_hz),
            "sample_rate_hz": float(gen.sample_rate_hz),
            "fft_size": int(gen.fft_size),
            "powers_db": gen.spectrum,
            "source": "live",
            "captured_monotonic": getattr(gen, "last_frame_monotonic", None),
        }

    def _open_device_gateway(self):
        """文件 → 多设备网关：显式开启/停止 + 配对码 + 名册（M2.1b）。"""
        try:
            from device_gateway_dialog import DeviceGatewayDialog
        except ImportError:
            try:
                from desktop.device_gateway_dialog import DeviceGatewayDialog
            except ImportError as exc:
                self._show_error_dialog(QMessageBox.Warning, "多设备网关不可用",
                    f"网关设置窗口没能打开。下一步：确认安装完整后重试。\n原始信息：{exc}")
                return
        dlg = getattr(self, "_device_gateway_dialog", None)
        if dlg is None:
            dlg = DeviceGatewayDialog(
                self._device_station_triplet, self,
                spectrum_frame_provider=self._device_spectrum_frame,
                runtime_sources_provider=self._device_runtime_sources,
                sky_provider=self._device_sky_view,
                desktop_sdr_busy_provider=self._device_sdr_busy,
                sdr_arbitration_lock=self._sdr_arbitration_lock,
                station_source_kind_provider=self._device_station_source_kind)
            self._device_gateway_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _stop_device_gateway_for_close(self) -> bool:
        """主窗退出前停止独立网关；失败时保留窗口和句柄供重试。"""
        dlg = getattr(self, "_device_gateway_dialog", None)
        if dlg is None:
            return True
        detail = ""
        try:
            stop = getattr(dlg, "stop_gateway", None)
            if callable(stop):
                stopped = stop()
            else:
                # 兼容测试/旧调用方只挂了 _gateway 的轻量替身。
                gw = getattr(dlg, "_gateway", None)
                stopped = gw.stop() if gw is not None else True
            if stopped is False:
                detail = "服务线程尚未退出"
        except Exception as exc:  # noqa: BLE001 - 退出失败必须可见且可重试
            stopped = False
            detail = f"{type(exc).__name__}: {exc}"
            logger.exception("主窗关闭时停止多设备网关失败")
        if stopped is False:
            QMessageBox.warning(
                self, "网关尚未停止",
                "多设备网关可能仍在监听，主窗口暂未关闭。\n"
                f"原因：{detail or '停止未完成'}\n"
                "请回到网关对话框重试停止；确认停止成功后再退出。")
            return False
        try:
            close = getattr(dlg, "close", None)
            if callable(close):
                close()
        except Exception as exc:  # noqa: BLE001 - 服务已停，界面关闭异常留痕
            logger.warning("网关服务已停止，但关闭对话框失败: %s: %s",
                           type(exc).__name__, exc)
        return True

    def _connect_dialog(self):
        """弹出设备选择对话框：动态枚举真实 SDR 设备，选中后真实 connect。

        来源: mbdsdr_ai/sdr_backend.py enumerate_all_sdr_devices() ——
        合并 SoapySDR 总线 + 原生 RTL-SDR/HackRF 枚举并去重。
        无设备时下拉框显示"未发现 SDR 设备"，不再写死设备列表。
        """
        # 动态枚举真实设备（任何异常都不应让 GUI 崩溃）
        try:
            from mbdsdr_ai.sdr_backend import (
                enumerate_all_sdr_devices, build_backend_for_device)
            devices = enumerate_all_sdr_devices()
        except Exception as e:
            devices = []
            self._show_error_dialog(QMessageBox.Warning, "设备枚举失败", f"没能列出 SDR 设备，设备列表先按空处理。下一步：确认驱动与 USB 连接后重试。\n原始信息：{e}")

        dlg = QDialog(self)
        dlg.setWindowTitle("选择 SDR 设备")
        dlg.setMinimumWidth(420)
        layout = QVBoxLayout(dlg)

        layout.addWidget(QLabel("检测到的 SDR 设备："))
        combo = QComboBox()
        # 就地显示枚举结果/进行中，失败不再只写在主窗口状态栏
        result_label = QLabel("")
        result_label.setObjectName("deviceResultLabel")

        def _dev_label(dev):
            """设备下拉框显示名：在枚举 label 后追加来源/驱动标签，
            让 RTL 原生棒与 SoapySDR 总线设备（HackRF/Pluto/Airspy...）一眼可分。"""
            base = dev.get("label") or dev.get("driver", "SDR 设备")
            source = (dev.get("source") or "").lower()
            driver = (dev.get("driver") or "").lower()
            if source == "soapy":
                tag = "SoapySDR"
            elif source == "rtl_native":
                tag = "RTL-SDR 原生"
            elif driver:
                tag = driver
            else:
                tag = ""
            return f"{base} ({tag})" if tag else base

        layout.addWidget(combo)
        layout.addWidget(result_label)

        # 刷新按钮：重新枚举并重建下拉框内容
        refresh_btn = QPushButton("刷新设备列表")
        layout.addWidget(refresh_btn)

        # ---- 设备参数区（对标 SDR++ source.cpp：采样率/增益/PPM/AGC/offset tuning）----
        # 选中真实设备后才可配置；连接成功后立即 apply 到后端。
        param_group = QGroupBox("设备参数（连接后应用）")
        param_form = QFormLayout(param_group)

        sr_combo = QComboBox()

        param_form.addRow("采样率", sr_combo)

        gain_spin = QSpinBox()
        gain_spin.setRange(0, 49)
        gain_spin.setSuffix(" dB")
        gain_spin.setValue(20)
        gain_spin.setToolTip("手动增益（0-49 dB）；开启 AGC 时忽略")
        param_form.addRow("增益", gain_spin)

        ppm_spin = QSpinBox()
        ppm_spin.setRange(-1000, 1000)
        ppm_spin.setSuffix(" ppm")
        ppm_spin.setValue(0)
        ppm_spin.setToolTip("晶振频偏校正（廉价 RTL-SDR 棒典型 20~50 ppm）")
        param_form.addRow("PPM 校正", ppm_spin)

        agc_chk = QCheckBox("启用自动增益 (AGC)")
        agc_chk.setChecked(True)
        param_form.addRow("", agc_chk)

        offset_chk = QCheckBox("Offset Tuning（直流抵消）")
        offset_chk.setChecked(False)
        param_form.addRow("", offset_chk)

        layout.addWidget(param_group)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)

        ok_btn = buttons.button(QDialogButtonBox.Ok)
        busy = {"on": False}

        def _update_param_state():
            """根据当前选中项启用/置灰参数区与 OK（无设备时 OK 不可点）。"""
            d = combo.currentData()
            enabled = d is not None
            # 远程 rtl_tcp 源也支持采样率/增益/PPM 参数，参数区保持启用。
            param_group.setEnabled(enabled)
            # OK 只认真实数据：占位项 data=None，连“确认”都不该可点。
            ok_btn.setEnabled(enabled and not busy["on"])
            # PPM 晶振频偏校正只对 RTL-SDR 类设备有意义（廉价棒典型 20~50ppm）；
            # HackRF/Pluto/Airspy/USRP 等 Soapy 前端无 ppm 概念，置灰该输入。
            # 远程 rtl_tcp 源后端本质也是 RTL-SDR 棒，PPM 同样有效，一并启用。
            is_rtl = bool(enabled) and (
                (isinstance(d, dict) and (d.get("driver") or "").lower() == "rtlsdr")
                or d == self._RTL_TCP_SPECIAL
            )
            ppm_spin.setEnabled(is_rtl)
            # 采样率档位随选中设备能力重建（换设备即换档位集合）；
            # 默认选中档随性能档（省电 1.024 MS/s），不再硬选设备基准 2.4 MS/s
            # ——用户「电脑没有那么强大…得让路」，点「连接」不该默认把 GNSS 挤死。
            fill_sample_rate_combo(sr_combo, d,
                                   preferred_hz=self._perf_default_sample_rate())

        def _fill_combo(device_list, select_prev=None):
            """真实设备优先、rtl_tcp 殿后；无设备时不可选占位项置顶且默认选中。"""
            combo.blockSignals(True)
            combo.clear()
            if device_list:
                for dev in device_list:
                    combo.addItem(_dev_label(dev), dev)
                combo.addItem("远程 rtl_tcp 源 (host:port)", self._RTL_TCP_SPECIAL)
                result_label.setText(f"检测到 {len(device_list)} 台 SDR 设备")
            else:
                combo.addItem(
                    "未发现 SDR 设备（请接好 USB/安装驱动后点「刷新设备列表」）", None)
                combo.model().item(0).setEnabled(False)
                combo.addItem("远程 rtl_tcp 源 (host:port)", self._RTL_TCP_SPECIAL)
                result_label.setText("未发现 SDR 设备（检查 USB/驱动后点刷新）")
            idx = 0
            if select_prev is not None:
                match = combo.findData(select_prev)
                if match >= 0:
                    idx = match
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)
            _update_param_state()

        def _set_busy(on):
            busy["on"] = on
            refresh_btn.setEnabled(not on)
            if on:
                result_label.setText("正在查找设备…")
            ok_btn.setEnabled((not on) and combo.currentData() is not None)

        _fill_combo(devices)
        combo.currentIndexChanged.connect(lambda _i: _update_param_state())

        def _reload_devices():
            """点刷新：重新枚举；期间禁用刷新/OK 并就地显示进行中。"""
            _set_busy(True)
            try:
                try:
                    new_devices = enumerate_all_sdr_devices()
                except Exception:
                    new_devices = []
                _fill_combo(new_devices, select_prev=combo.currentData())
            finally:
                _set_busy(False)

        refresh_btn.clicked.connect(_reload_devices)

        if dlg.exec() != QDialog.Accepted:
            return

        data = combo.currentData()
        if data is None:
            # 占位项不可选；万一被键盘路径确认了，也要说清为什么没继续。
            self._show_error_dialog(
                QMessageBox.Information, "未选择设备",
                "当前没有可连接的 SDR 设备。"
                "下一步：接好 USB/安装驱动后重新打开此窗口，"
                "或选择「远程 rtl_tcp 源」。", code="device_not_found")
            return

        # 收集对话框参数（WebSocket 路径不用）
        chosen_sr = float(sr_combo.currentData() or DEFAULT_SAMPLE_RATE_HZ)
        chosen_gain = float(gain_spin.value())
        chosen_ppm = int(ppm_spin.value())
        chosen_agc = bool(agc_chk.isChecked())
        chosen_offset = bool(offset_chk.isChecked())

        # 远程 rtl_tcp 源：问 host:port，构造 RtlTcpBackend 后走通用连接流程
        if data == self._RTL_TCP_SPECIAL:
            host_port, ok = QInputDialog.getText(
                self, "连接远程 rtl_tcp 源",
                "请输入 host:port（默认端口 1234）:",
                text="127.0.0.1:1234")
            if not ok or not host_port.strip():
                return
            host, port = self._parse_host_port(host_port.strip(), default_port=1234)
            if host is None:
                QMessageBox.critical(
                    self, "连接失败",
                    f"无法解析地址「{host_port.strip()}」，格式应为 host:port"
                    "（如 192.168.1.100:1234；IPv6 请写成 [fe80::1]:1234）")
                return
            try:
                from mbdsdr_ai.rtltcp_client import RtlTcpBackend
            except ImportError:
                self._show_error_dialog(
                    QMessageBox.Critical, "连接失败",
                    "rtl_tcp 客户端模块未就绪（mbdsdr_ai.rtltcp_client 导入失败）",
                    code="missing_dependency")
                return
            backend = RtlTcpBackend(host, port, ppm=chosen_ppm)
            ok = self._connect_backend(
                backend,
                sample_rate=chosen_sr,
                gain=chosen_gain,
                ppm=chosen_ppm,
                agc=chosen_agc,
                offset_tuning=chosen_offset,
            )
            if not ok:
                self._show_error_dialog(
                    QMessageBox.Warning, "连接失败",
                    f"无法连接远程 rtl_tcp 源 {host}:{port}\n"
                    "请检查地址/端口、网络连通性，以及远端 rtl_tcp 服务是否在运行。",
                    code="network_unreachable")
            return

        # 真实 SDR 设备：构造后端并走通用连接流程（_connect_backend，
        # 与启动自动选源共用同一段 connect + 下发参数 + 启动 IQ 流逻辑）。
        backend = build_backend_for_device(data)
        if backend is None:
            QMessageBox.critical(
                self, "连接失败",
                f"无法为设备「{data.get('label', '?')}」构造后端。")
            return

        ok = self._connect_backend(
            backend,
            sample_rate=chosen_sr,
            gain=chosen_gain,
            ppm=chosen_ppm,
            agc=chosen_agc,
            offset_tuning=chosen_offset,
            device=data,
        )
        if not ok:
            # _connect_backend 已在状态栏写了详细错误；对话框额外弹一次提醒。
            # code 沿用同一次失败分类结果；认不出（None）就不出链接。
            self._show_error_dialog(
                QMessageBox.Warning, "连接失败",
                "设备连接失败，请查看状态栏错误详情。\n"
                "常见原因：USB 棒未插 / 驱动未装（Zadig WinUSB）/ 被其他软件占用。",
                code=getattr(self, "_last_connect_code", None))

    @staticmethod
    def _parse_host_port(s: str, default_port: int = 1234):
        """解析 'host:port'，返回 (host, port)；失败返回 (None, None)。

        实际解析在 ``mbdsdr_ai.net_utils.parse_host_port``：桌面连接对话框与
        ``MBDSDR_RTL_TCP`` / ``MBDSDR_SPYSERVER`` 环境变量必须共用同一份实现，
        否则 ``[::1]:1234`` 在界面能连、走环境变量却把方括号当主机名。
        裸 IPv6（``fe80::1``）也会被拒绝——它和 ``host:port`` 无法区分。
        """
        parsed = parse_host_port(s, default_port=default_port)
        return parsed if parsed is not None else (None, None)

    @staticmethod
    def _humanize_error(raw_err: str) -> str:
        """把后端原始错误信息翻译成用户可理解的人话提示。

        分类与文案都来自 ``error_remedy.humanize_connect_error``，与补救链接
        （``classify_connect_error``）共用同一张有序规则表——同一输入不可能
        一边说「权限不足」、一边指向「设备被占用」。未命中时回退原始信息，
        绝不因为翻译而吞掉错误。
        """
        return humanize_connect_error(raw_err)

    def _connect_real(self, host: str, port: int):
        """连接真实硬件（ai-sdr Mini WebSocket）。"""
        self._disconnect()
        self._worker = self._worker_manager.start(host=host, port=port)
        self._connect_worker_signals()
        # S9：连接只是"进行中"，硬件还没就绪。控件保持置灰（_disconnect 已置灰），
        # 等 connection_changed(True) 才启用——否则用户对着未连上的设备调谐/录音
        # 全是假动作。
        self.conn_label.setText(f"  状态: 连接中 {host}:{port}  ")
        self.conn_label.setStyleSheet(self._conn_label_qss(False, highlighted=True))
        self.status_conn.setText(f"连接中 {host}:{port}")
        self._set_connect_busy(True)
        self.connect_btn.setStyleSheet("")
        self.disconnect_btn.setEnabled(True)
        try:
            if self._no_device_hint is not None:
                self._no_device_hint.setVisible(False)
        except Exception:
            pass

    def _connect_worker_signals(self):
        """连接 Worker 信号。"""
        if not self._worker:
            return
        self._worker.status_updated.connect(self.status_panel.on_status_updated)
        self._worker.status_updated.connect(self._on_status_for_ui)
        # GNSS 唯一数据源：真实串口 RealGNSSMonitor._poll_gnss → status_panel.update_gnss。
        # 不再连接 worker.gps_updated（避免 WebSocket 旧 sim 路径与串口真实值双写横跳）。
        self._worker.imu_updated.connect(self.status_panel.on_imu_updated)
        self._worker.connection_changed.connect(self.status_panel.on_connection_changed)
        self._worker.connection_changed.connect(self._on_connection_for_ui)
        self._worker.tool_result.connect(self.status_panel.on_tool_result)
        self._worker.tool_result.connect(self.ai_panel.on_tool_result)
        self._worker.tool_result.connect(self._on_worker_tool_result)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.log_message.connect(self._on_log)

    def _session_store_key(self):
        """当前占用设备的身份键；未连接/身份确认失败时返回 None（门不参与）。"""
        key = getattr(getattr(self, "device_panel", None), "_current_dev_key", None)
        return key or None

    def _on_weather_decode_result(self, res: dict):
        """气象面板解码终态 → 状态面板质量行（12.1 FEC / 12.2 文件重组）。

        只搬各链路自带统计：真录 LRPT 用 ``rs_*``，GOES HRIT 用 ``reassembly``；
        别的链路没有这些键就不动对应行——绝不拿别处的数字顶上去。
        """
        meta = res.get("meta") if isinstance(res, dict) else None
        if not isinstance(meta, dict):
            return
        if "rs_frames" in meta:
            self.status_panel.set_fec_quality(meta)
        reassembly = meta.get("reassembly")
        if isinstance(reassembly, dict):
            self.status_panel.set_reassembly_quality(reassembly)

    def _panels_set_sdr_connected(self, connected: bool, session_initial=None,
                                  connected_device=None):
        """把真实 SDR 连接状态同步到各操作控件。
        未连接时：气象云图面板的实时 SDR 按钮置灰；
        控制面板的调谐/音量/模式/预设控件与录音按钮一并禁用，绝不暴露假可控状态；
        频率显示显「—」（避免误导用户以为正在接收 98.5）；
        频谱上方显示引导横幅，连接按钮恢复高亮。"""
        for panel in (getattr(self, "weather_panel", None),):
            if panel is not None:
                try:
                    panel.set_sdr_connected(connected)
                except Exception:
                    pass
        # 数字解码面板（ADS-B / APRS / 卫星云图）随连接状态切换空态文案
        for pname in ("digital_adsb_panel", "digital_aprs_panel",
                      "digital_sat_image_panel"):
            p = getattr(self, pname, None)
            if p is not None:
                try:
                    p.set_sdr_connected(connected)
                except Exception:
                    pass
        # 控制面板：调谐/音量/模式/录音
        try:
            cp = getattr(self, "control_panel", None)
            if cp is not None:
                # 断连必须清真值/模式下拉/录音状态，只置灰会留下“还在工作”的假象。
                if hasattr(cp, "set_connected"):
                    cp.set_connected(connected)
                elif hasattr(cp, "set_sdr_connected"):
                    cp.set_sdr_connected(connected)
        except Exception:
            pass
        # 控制面板频率显示：未连接时显占位；连接后若无真实频率也保持占位，
        # 绝不用 0 Hz 顶替“未知”，真实频率由实际调谐/恢复 setter 回填。
        try:
            cp = getattr(self, "control_panel", None)
            if cp is not None:
                fd = getattr(cp, "freq_display", None)
                if fd is not None and hasattr(fd, "set_frequency"):
                    if not connected:
                        fd.set_frequency(None)
        except Exception:
            pass
        # 收听三档下拉：没有设备时置灰——选了也只会被弹回「先连接」，
        # 不如直接不可选，并在 tooltip 里写清原因。
        try:
            combo = getattr(self, "listen_combo", None)
            if combo is not None:
                combo.setEnabled(bool(connected))
                combo.setToolTip(
                    "收听 = 解调 + 出声；停止解调 = 保持连接但解调线程停（省 CPU）；"
                    "不收听 = 解调继续但静音（给解码/录制/星座图用）。\n"
                    "设备插上不会自动播放——连上设备与开始收听是两件事。"
                    if connected else
                    "未连接设备：先点「连接」，连上后才能选收听方式。")
        except Exception:
            pass
        # 工具栏录音按钮（无 SDR 不可录音）
        try:
            if hasattr(self, "record_btn"):
                self.record_btn.setEnabled(bool(connected))
        except Exception:
            pass
        # 扫频菜单 action（无设备置灰）
        try:
            if hasattr(self, "_sweep_action"):
                self._sweep_action.setEnabled(bool(connected))
        except Exception:
            pass
        # 内核能力面板：扫频 / 信号识别 随连接状态启停；服务设置注入后端
        try:
            be = getattr(self, "_active_sdr_backend", None)
            for pname in ("scanner_panel", "modulation_panel"):
                p = getattr(self, pname, None)
                if p is not None:
                    p.set_backend(be)
                    p.set_sdr_connected(bool(connected))
            sp = getattr(self, "service_settings_panel", None)
            if sp is not None and hasattr(sp, "set_backend"):
                sp.set_backend(be)
        except Exception:
            pass
        # 频谱标题栏频率/RSSI：未连接时显「—」
        try:
            if not connected:
                self.freq_label.setText("— MHz")
                self.rssi_label.setText("RSSI: —")
        except Exception:
            pass
        # 无设备引导横幅：未连接时显示
        try:
            if self._no_device_hint is not None:
                self._no_device_hint.setVisible(not connected)
        except Exception:
            pass
        # status_panel：连接/断开状态（Agent C 新增接口，hasattr 守卫）
        try:
            sp = getattr(self, "status_panel", None)
            if sp is not None and hasattr(sp, "set_sdr_connected"):
                sp.set_sdr_connected(bool(connected))
        except Exception:
            pass
        # 新增面板：多 VFO / ANR / 星座图 / 设备选择 / 分段增益
        try:
            vp = getattr(self, "vfo_panel", None)
            if vp is not None and hasattr(vp, "set_sdr_connected"):
                vp.set_sdr_connected(bool(connected))
            ap = getattr(self, "anr_panel", None)
            if ap is not None and hasattr(ap, "set_sdr_connected"):
                ap.set_sdr_connected(bool(connected))
            cp = getattr(self, "constellation_panel", None)
            if cp is not None and hasattr(cp, "set_sdr_connected"):
                cp.set_sdr_connected(bool(connected))
            dp = getattr(self, "device_panel", None)
            if dp is not None and hasattr(dp, "set_connected"):
                # 会话起点随连接一次性交给 store：快照=本次实际下发值，
                # 这样连接流程不会在门关闭后自己撞门（docs §5.2）。
                dp.set_connected(bool(connected), device=connected_device,
                                 initial=session_initial)
                # 设备面板已建好会话 → 现在才有关闭参数的键；控制面板据此
                # 置灰并说明怎么解除（gpredict 第三档）。
                cp2 = getattr(self, "control_panel", None)
                frozen = getattr(cp2, "set_session_occupied", None)
                if callable(frozen):
                    key = self._session_store_key() if connected else None
                    frozen(bool(key),
                           _req_store.session_reject_reason(key) if key else "")
            gp = getattr(self, "gain_panel", None)
            if gp is not None and hasattr(gp, "set_backend"):
                gp.set_backend(self._active_sdr_backend if connected else None)
        except Exception:
            pass
        # VFO 列表刷新
        try:
            self._refresh_vfo_panel()
        except Exception:
            pass
        # 连接按钮：未连接时恢复橙色高亮引导（色值取自 tokens，与工具栏同源）
        try:
            if not connected:
                self.connect_btn.setStyleSheet(self._connect_button_qss())
            else:
                self.connect_btn.setStyleSheet("")
        except Exception:
            pass
        # 断连后刷新底部状态栏（全部回落到 "--"）
        if not connected:
            self._last_dbfs = None
            self._update_status_bar()
        # 模块面板：连接态 + 频率控件是否已接真实后端（P2-A 落库后才传 tune_wired）
        try:
            mp = getattr(self, "module_panel", None)
            if mp is not None:
                mp.set_sdr_connected(bool(connected), tune_wired=bool(connected))
        except Exception:
            pass

    def _backfill_real_rf_readings(self) -> None:
        """把设备回执的真实频率/增益回填到模块面板与控制面板。

        只在连接成功后（参数已真实下发时）调用；拿不到读数就保持「—」，
        绝不用 0 / 默认 20 dB 凑数——那不是读数，是编造。
        """
        backend = getattr(self, "_active_sdr_backend", None)
        if backend is None:
            return
        freq_hz = float(getattr(backend, "center_freq", 0.0)
                        or getattr(self, "_backend_center_hz", 0.0) or 0.0)
        gain_fn = getattr(backend, "get_gain", None)
        gain_db = None
        if callable(gain_fn):
            try:
                value = gain_fn()
                gain_db = float(value) if value is not None else None
            except Exception as e:  # noqa: BLE001
                logger.warning("读取真实增益失败（界面保持「—」）: %s", e)
        mp = getattr(self, "module_panel", None)
        if mp is not None:
            mp.set_rf_params(freq_hz=freq_hz or None, gain_db=gain_db)
        cp = getattr(self, "control_panel", None)
        if cp is not None and gain_db is not None:
            # 临时形态：P2-C（control_panel.set_gain_applied）尚未落库；
            # 等 P2-C 落库后收紧为直调，别让 hasattr 守卫变成永久形态。
            set_applied = getattr(cp, "set_gain_applied", None)
            if callable(set_applied):
                set_applied(gain_db)

    def _teardown_connection(self, *, stop_tracking: bool = True,
                             release_sdr_reservation: bool = True) -> None:
        """幂等拆除当前连接：停回放/扫频/录制/流水线/跟踪 → 断开硬件 → UI 置未连接。

        设备切换必须在建新后端前走这里：旧后端不释放，同一根棒子再 connect
        会失败；旧流水线不拆，"已连接新设备"就只是界面标签（B1）。
        `_disconnect()` 与 `_connect_backend()` 共用这一条拆除路径，
        重复调用安全（全程 try/except）。
        """
        # 拆除 = 主动作废在途连接尝试：迟到的后台结果不许再改 UI，由回投方
        # 自己关闭后端（见 _on_connect_finished 的 stale 分支）。
        self._connect_attempt += 1
        # 发射中先停波（先停硬件动作，再拆其余资源）
        self._stop_tx("断开连接", wait=True)
        # 回放：先清 resume 标志，避免 _stop_replay 在拆连接过程中又拉起流水线
        self._replay_resume_poll = False
        try:
            self._stop_replay()
        except Exception:
            pass
        # 断开真实 SDR 后端（SoapySDR/RTL-SDR/HackRF）
        # 先停掉回放 / 扫频 / 录制 / IQ 轮询 / 声卡，避免断开后还在读空句柄
        if self._sweep_worker is not None and self._sweep_worker.isRunning():
            try:
                self._sweep_worker.cancel()
                self._sweep_worker.wait(1500)
            except Exception:
                pass
            self._sweep_worker = None
            if self._sweep_progress is not None:
                try:
                    self._sweep_progress.close()
                except Exception:
                    pass
                self._sweep_progress = None
        self._stop_iq_streams()
        # 断开时重置 IQ 前端校正链状态，避免换源/换频后旧直流残留
        if self._iq_frontend is not None:
            try:
                self._iq_frontend.reset()
            except Exception:
                pass
        if self._recording:
            # 断开时若还在录制，先落盘存盘
            try:
                self._apply_recording(False)
            except Exception:
                self._recording = False
        if stop_tracking:
            # 跟踪环会继续 _on_tune_sdr 写频率；断开设备必须同步停掉（S15）。
            # stop 内部会把旧接收频率写回设置，仍在旧后端连接期完成，顺序正确。
            try:
                self._stop_satellite_tracking()
            except Exception:
                pass
        if self._active_sdr_backend is not None:
            if not self._disconnect_sdr_backend(
                    self._active_sdr_backend, why="活动连接拆除"):
                self._show_error_status(
                    "SDR 断开结果未知；保持桌面占用，请重试断开确认释放",
                    "sdr_busy_unknown", MSG_IMPORTANT)
            self._active_sdr_backend = None
        # 频谱清空为"未连接/无 IQ 数据"，绝不保留旧假谱
        try:
            self.spectrum.set_connected(False)
        except Exception:
            pass
        self._panels_set_sdr_connected(False)
        # 断开后没有可比对的「配置意图」：清空，避免下次连接前挂着旧意图误报。
        self._set_gain_intent(None)
        if self._worker_manager:
            self._worker_manager.stop()
        self._worker = None
        self.conn_label.setText("  状态: 未连接  ")
        self.conn_label.setStyleSheet("font-weight: 600;")
        self.status_conn.setText("未连接")
        self._link_degraded = False
        self._link_degraded_announced = False
        self._link_degraded_code = ""
        self._set_connect_busy(False)
        self.disconnect_btn.setEnabled(False)
        # 设备没了就不能还挂着"正在收听"：复位按钮 + 关声卡，避免重连时
        # 用户没点收听却突然出声（插上≠播放的边界不能从断连这里漏掉）。
        self._listening = False
        self._listen_state = "idle"
        self._set_listen_combo("idle")
        if self._audio_player is not None:
            try:
                self._audio_player.stop()
            except Exception:
                pass
        self._refresh_tx_readout()  # 无设备 → 发射读数回 "—"，不留旧频点
        self._refresh_tx_button_state()  # 无硬件 → 发射按钮置灰并说明原因
        if release_sdr_reservation:
            # 若有在途 connect 或关闭未知后端，迟到结果/重试仍可能持硬件；
            # 保留占用直到其确认关闭。
            if (not self._connect_in_flight
                    and not self._connect_worker_alive()
                    and not self._sdr_disconnect_unknown):
                self._release_sdr_connect_reservation(
                    self._sdr_connect_reservation)

    def _confirm_stop_tx(self, action: str) -> bool:
        """动作会停波时先确认；返回 True 表示用户选择继续。

        发射是唯一「点错一下就断了别人通联」的操作，断开/切设备/关窗
        三条路径都必须先问一句；默认按钮是「否」，误触不会直接停波。
        """
        ans = QMessageBox.question(
            self, f"正在发射，仍要{action}？",
            f"{action}会立即停止当前发射并释放设备。\n是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return ans == QMessageBox.Yes

    def _confirm_stop_recording(self, action: str) -> bool:
        """录音中执行会停录的动作时先确认；返回 True 表示继续（保存后{action}）。

        录制中断开/切换设备会立即停录落盘。不告知保存路径就停录，用户
        会以为录音丢了；默认按钮是「取消（继续录音）」，误触不会停录。
        """
        path = getattr(self, "_record_file_path", "") or "（文件名尚未生成）"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("正在录音")
        box.setText(
            f"正在录音。{action}会停止录音并保存到：\n"
            f"{path}\n\n"
            f"要停止并保存，然后{action}吗？")
        box.setStandardButtons(QMessageBox.Save | QMessageBox.Cancel)
        box.button(QMessageBox.Save).setText(f"停止录音并{action}")
        box.button(QMessageBox.Cancel).setText("取消（继续录音）")
        box.setDefaultButton(QMessageBox.Cancel)
        return (QMessageBox.StandardButton(box.exec())
                == QMessageBox.StandardButton.Save)

    def _on_disconnect_clicked(self):
        """工具栏/设备面板「断开」：发射或录音中先确认，误点不丢波也不停录。"""
        if self._tx_session is not None \
                and not self._confirm_stop_tx("断开连接"):
            self.statusBar().showMessage("已取消断开（发射继续）", MSG_NORMAL)
            return
        if self._recording \
                and not self._confirm_stop_recording("断开连接"):
            self.statusBar().showMessage("已取消断开（录音继续）", MSG_NORMAL)
            return
        self._disconnect()

    def _on_device_unplugged(self):
        """设备被拔出：不弹确认（录音已录不下去），停录落盘并在状态栏写明路径。"""
        path = getattr(self, "_record_file_path", "") or ""
        was_recording = bool(self._recording)
        wanted = self._sdr_auto_reconnect_wanted
        disabled = self._sdr_auto_reconnect_disabled
        self._disconnect(clear_recovery=False)
        self._sdr_auto_reconnect_wanted = wanted
        self._sdr_auto_reconnect_disabled = disabled
        self._schedule_sdr_reconnect()
        if was_recording:
            # 覆盖 _disconnect 里那句「已断开连接」：拔设备不是用户点断开的，
            # 必须让他知道录音停在哪，而不是自己去找。
            self.statusBar().showMessage(
                (f"设备被拔出，录音已停止并保存到：{path}" if path
                 else "设备被拔出，录音已停止（本次没有可保存的样本）"),
                MSG_IMPORTANT)

    def _disconnect(self, *, clear_recovery: bool = True):
        """断开连接（用户点"断开"）：幂等拆除 + 未连接时如实说明。"""
        self._auto_enum_attempt += 1
        self._auto_enum_pending = False
        if clear_recovery:
            self._clear_sdr_recovery_target()
        self._sdr_auto_reconnect_disabled = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(False)
        self._sdr_auto_reconnect_wanted = False
        self._stop_sdr_auto_reconnect()
        if self._sdr_disconnect_unknown:
            if not self._retry_sdr_disconnects():
                self.statusBar().showMessage(
                    "SDR 关闭重试仍失败：保持桌面占用，请检查设备连接后再次断开",
                    MSG_IMPORTANT)
        if self._active_sdr_backend is None and not self._recording:
            # 点了没反应是最糟的体验：没连上也说清楚
            if not self._sdr_disconnect_unknown:
                self.statusBar().showMessage("当前未连接 SDR，没有可断开的设备", MSG_NORMAL)
        self._teardown_connection()
        if self._sdr_disconnect_unknown:
            self.statusBar().showMessage(
                "SDR 断开结果未知：保持桌面占用，未授权头显租约", MSG_IMPORTANT)
            return
        # teardown 刷新的是底部状态标签，不覆盖消息区——连接成功时写的
        # 「已连接 <设备名>」会一直留着，用户点完「断开」看到的第一行还是
        # 「已连接」（2026-11-11 离屏实测）。这里只收拾这一句：消息区若已被
        # teardown 写成落盘/断开原因就不动，避免压掉更有价值的信息。
        if "已连接" in self.statusBar().currentMessage():
            self.statusBar().showMessage("已断开连接（设备已释放）", MSG_NORMAL)

    # ========================================================================
    # 信号槽：从 Worker 接收数据更新 UI
    # ========================================================================

    @Slot(bool, str)
    def _on_connection_for_ui(self, connected: bool, message: str):
        # 窄条状态灯跟着真实连接态走（颜色/可访问名/tooltip 三处同步）。
        self._sync_right_strip_link(bool(connected))
        if connected:
            self._sdr_auto_reconnect_wanted = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(True)
            self._sdr_auto_reconnect_disabled = False
            self._stop_sdr_auto_reconnect()
            self.conn_label.setText(f"  状态: {message}  ")
            self.conn_label.setStyleSheet(self._conn_label_qss(True))
            self.status_conn.setText(message)
            self._link_degraded = False
            self._link_degraded_announced = False
            self._link_degraded_code = ""
            # S9：硬件真正就绪才启用调谐/录音等控件（连接中一直保持置灰）
            self._panels_set_sdr_connected(True)
            # 连接完成：把「连接中…」收回来；已连着时按钮继续置灰
            self._set_connect_busy(False)
            self.connect_btn.setEnabled(False)
            # 设备变了 → ADS-B 面板的上限提示跟着设备走（FC0012 收不到 1090）
            self._sync_adsb_tuner_limit()
            # 硬件就绪：把设备报告的工具 schema 注册进 AI agent
            self._sync_ai_mcp_tools()
        else:
            self.conn_label.setText(f"  状态: {message}  ")
            self.conn_label.setStyleSheet(self._conn_label_qss(False))
            self.status_conn.setText(message)
            # S9：连接失败/掉线必须把控件收回到"未连接"并清空频谱。
            # 只改标签会让用户继续调谐/录音（全是假动作），旧谱也一直定格。
            try:
                self.spectrum.set_connected(False)
            except Exception:
                pass
            self._panels_set_sdr_connected(False)
            try:
                self.disconnect_btn.setEnabled(False)
            except Exception:
                pass
            # 失败也要把「连接中…」收回「连接」，否则按钮文案永久停在连接中
            self._set_connect_busy(False)
            self._refresh_tx_readout()
            self._refresh_tx_button_state()

    @Slot(dict)
    def _on_status_for_ui(self, status: dict):
        freq = status.get("freq_display") or "—"
        # U-02：MCP 固件 RSSI 是 SI4732 dBµV（0–127），不是 dBFS；缺值显「—」。
        rssi = _fmt_rssi_mcp(status.get("rssi"))
        self.freq_label.setText(freq)
        self.rssi_label.setText(f"RSSI: {rssi}")
        self.status_freq.setText(f"频率: {freq}")
        self.status_rssi.setText(f"RSSI: {rssi}")

    @Slot(str)
    def _on_error(self, error: str):
        logger.warning("MCP/AI 操作失败: %s", error); self.statusBar().showMessage("操作失败：请检查连接或参数后重试（详情见诊断日志）", MSG_IMPORTANT)

    @Slot(str)
    def _on_log(self, msg: str):
        # 写入状态栏
        try:
            self.statusBar().showMessage(str(msg), MSG_NORMAL)
        except Exception:
            pass

    # ========================================================================
    # 信号槽：从控制面板/AI 面板接收指令
    # ========================================================================

    def _report_hw_failure(self, action: str, exc: Exception) -> None:
        """硬件写失败的三段式提示：发生了什么 / 可能原因 / 下一步。"""
        logger.warning("%s未生效（原始错误）: %s: %s", action, type(exc).__name__, exc); self.statusBar().showMessage(
            f"{action}未生效（原因见诊断日志）。"
            "可能原因：SDR 已断开、被其他程序占用或驱动异常。"
            "下一步：点工具栏「连接」重连后重试；"
            "界面与已保存配置保持上次成功值。",
            MSG_IMPORTANT,
        )

    def _apply_connect_params(self, backend, *, sample_rate: float,
                              bandwidth: float, freq: float, ppm: int,
                              offset: bool, agc: bool, gain: float) -> list:
        """连接成功后下发设备参数；返回「未生效项」清单（空=全部生效）。

        False 与异常同等算失败：真实后端用返回值报错（越界/驱动拒绝），
        ``ok is False`` 是唯一可靠的失败信号；None 视为成功（老实现无返回）。
        采样率被拒时把下拉回填成设备实际生效值——界面不许停在被拒的请求值。
        """
        failures = []
        skipped = []

        def _supports(kind: str) -> bool:
            """设备是否真支持某项能力（不是「有没有 set_* 这个方法」）。

            优先问后端自己的 ``supports_*()``：基类的 ``_apply_gain`` /
            ``_apply_agc`` 是空操作返回 True，只看方法在不在会把「继承来的
            空操作」当成支持——那正是「设备不支持却被报成功」的根。后端没有
            探测方法时退回「有没有 set_*」，给鸭子类型的假后端留同口径。

            K10（真机 rtl_tcp）：``supports_offset_tuning()`` 为 False，
            旧实现把它当异常记进失败清单，状态栏于是报「连接后参数未全部
            生效：Offset Tuning」——链路完全正常，是措辞在撒谎。
            """
            probe = getattr(backend, f"supports_{kind}", None)
            if callable(probe):
                try:
                    return bool(probe())
                except Exception as e:  # noqa: BLE001 - 探测失败按不支持，留证
                    logger.warning("能力探测 %s 失败（按不支持处理）: %s: %s",
                                   kind, type(e).__name__, e)
                    return False
            return callable(getattr(backend, f"set_{kind}", None))

        def _skip(label: str) -> None:
            skipped.append(label)
            logger.info("连接后参数 %s：设备不支持该项，已跳过（不计失败）", label)

        caps = {kind: _supports(kind)
                for kind in ("gain", "agc", "ppm", "offset_tuning")}

        def _run(label, fn) -> bool:
            try:
                ok = fn()
            except Exception as e:  # noqa: BLE001 - 失败要留证并上报，不静默
                logger.warning("连接后参数 %s 下发异常: %s: %s",
                               label, type(e).__name__, e)
                failures.append(label)
                return False
            if ok is False:
                logger.warning("连接后参数 %s 未生效（后端返回 False）", label)
                failures.append(label)
                return False
            return True

        if not _run("采样率", lambda: backend.set_sample_rate(sample_rate)):
            try:
                actual = float(backend.get_sample_rate())
            except Exception as e:  # noqa: BLE001 - 读不到就保持原显示，但要留证
                logger.warning("读取设备实际采样率失败（下拉保持原值）: %s: %s",
                               type(e).__name__, e)
            else:
                cp = getattr(self, "control_panel", None)
                if cp is not None and actual > 0:
                    cp.set_sample_rate(actual)
        _run("带宽", lambda: backend.set_bandwidth(bandwidth))
        if not _run("初始频率", lambda: backend.set_frequency(freq)):
            # 请求值被设备拒绝（典型：配置里的 0 Hz 在界面上被夹成边界值
            # 10 kHz，而 FC0012 下限是 22 MHz）→ 回退到 98.5 MHz 再试一次。
            # 用户视角"插上棒子"不该等于"看到一条红字"，但回退必须留痕：
            # 既不静默撒谎（status 里会显示设备真值），也不假装原值生效。
            if abs(float(freq) - 98_500_000.0) > 1.0:
                logger.warning("初始频率 %.3f MHz 未被设备接受，回退 98.5 MHz",
                               float(freq) / 1e6)
                try:
                    if backend.set_frequency(98_500_000.0):
                        failures.pop(failures.index("初始频率"))
                except Exception as e:  # noqa: BLE001 - 回退失败才保留原失败
                    logger.warning("回退 98.5 MHz 也失败: %s: %s",
                                   type(e).__name__, e)
        # 只有设备接受的连接值才算「最后生效值」；被拒时不写任何第二状态：
        # 会话中 ``request_for`` 的冻结快照就是本次实际生效值，PPM 回填时
        # 直接读它（见 _restore_ppm_display），不再另存 _last_ppm_applied。
        if not caps["ppm"]:
            _skip("PPM")
        else:
            _run("PPM", lambda: backend.set_ppm(ppm))
        # 「不支持」≠「未生效」：能力探测为假就直接跳过，既不下发也不记失败，
        # 并把控件置灰写明原因——不许留一个能点、点了没反应的开关。
        if not caps["offset_tuning"]:
            _skip("Offset Tuning")
            self._last_offset_applied = None
        else:
            self._last_offset_applied = (
                bool(offset) if
                _run("Offset Tuning", lambda: backend.set_offset_tuning(offset))
                else None)
        if caps["agc"]:
            _run("AGC", lambda: backend.set_agc(agc))
        else:
            _skip("AGC")
        if not agc:
            if caps["gain"]:
                _run("增益", lambda: backend.set_gain(gain))
            else:
                _skip("增益")
        # 意图跟着连接参数走；AGC 打开或设备根本不支持增益时，手动增益
        # 不是"待生效"，清空意图以免三块面板把"设备没这功能"误报成未生效。
        self._set_gain_intent(
            gain if (not agc and caps["gain"]) else None)
        cp = getattr(self, "control_panel", None)
        if cp is not None:
            set_caps = getattr(cp, "set_device_capabilities", None)
            if callable(set_caps):
                set_caps(**caps)
        if skipped:
            # 能力缺失是交代，不是结论：状态栏唯一消息位若正展示「已连接 X」，
            # 就不抢占——用户看不到连接结论会以为没连上。控件侧已由
            # control_panel.set_device_capabilities 置灰并写明原因，这里
            # 只补一条日志留证。
            if self._status_hold_active():
                logger.info("连接后能力协商（状态栏已占用，仅记录）：不支持 %s",
                            "、".join(skipped))
            else:
                self.statusBar().showMessage(
                    f"本设备不支持：{'、'.join(skipped)}（已跳过，不计失败）",
                    MSG_NORMAL)
        if failures:
            logger.warning("连接后参数未全部生效: %s", "、".join(failures))
            self.statusBar().showMessage(
                f"连接后参数未全部生效：{'、'.join(failures)}", MSG_IMPORTANT)
        return failures

    def _backend_capability(self, kind: str) -> bool:
        """当前后端是否真支持某项能力（交互入口与连接下发同一判据）。

        与 ``_apply_connect_params`` 内的 ``_supports`` 同口径：优先问后端
        ``supports_*()``（基类按「子类是否覆写 _apply_*」判定，继承来的空
        操作不算支持）；没有探测方法的假后端退回「有没有 set_*」。
        """
        backend = getattr(self, "_active_sdr_backend", None)
        if backend is None:
            return False
        probe = getattr(backend, f"supports_{kind}", None)
        if callable(probe):
            try:
                return bool(probe())
            except Exception as e:  # noqa: BLE001 - 探测失败按不支持，留证
                logger.warning("能力探测 %s 失败（按不支持处理）: %s: %s",
                               kind, type(e).__name__, e)
                return False
        return callable(getattr(backend, f"set_{kind}", None))

    def _apply_hw_action(self, action: str, fn, target_hz=None) -> bool:
        """执行硬件写入；失败只提示并返回 False，不抛、不提交 UI。

        ``fn`` 返回 False 同样算失败：真实后端在频率越界/写频失败时用返回
        值报告失败，并在 ``status.error`` 留一句人话（例：「当前调谐器
        FC0012 可调范围 22.000–948.500 MHz，无法调谐到 1090.000 MHz」）。
        旧实现只看异常，会把 False 当成功继续写 UI 并落盘。

        ``action == "调谐"`` 且成功时，在这里统一记一次录音中心频率变更
        （P0-09）：所有调谐入口都经过本方法，新增入口只要仍走这里就自动
        覆盖，不需要每个出口各补一次。``target_hz`` 是本次请求值；sidecar
        一律按 ``backend.get_frequency()`` 的读回值记账。
        """
        try:
            result = fn()
        except Exception as e:
            self._report_hw_failure(action, e)
            return False
        if result is False:
            detail = self._hw_failure_detail()
            self.statusBar().showMessage(
                f"{action}未生效：{detail or '设备返回失败（无更多说明）'}。"
                "界面与已保存配置保持上次成功值。",
                MSG_IMPORTANT,
            )
            return False
        if action == "调谐":
            self._note_record_center_change(target_hz)
        return True

    def _hw_failure_detail(self) -> str:
        """后端 status.error 里的人话原因（无则空串），失败提示的唯一来源。"""
        backend = getattr(self, "_active_sdr_backend", None)
        try:
            return str(getattr(backend.get_status(), "error", "") or "").rstrip("。")
        except Exception:  # noqa: BLE001 - 取不到原因时由调用方给通用文案
            return ""

    def _sync_adsb_tuner_limit(self) -> None:
        """把当前设备真实可调上界交给 ADS-B 面板。

        低于 1090 MHz 的设备（本机 FC0012 实测上限 948.5 MHz）收不到
        ADS-B，面板必须如实说明，而不是一直显示「等待 1090MHz 数据」。
        """
        backend = getattr(self, "_active_sdr_backend", None)
        panel = getattr(self, "digital_adsb_panel", None)
        if backend is None or panel is None:
            return
        try:
            hi_hz = float(backend.get_frequency_bounds()[1])
        except Exception:
            return
        try:
            panel.set_tuner_max_hz(hi_hz)
        except Exception:
            pass

    def _revert_tune_ui(self) -> None:
        """把频率/模式显示拉回最后一次真实成功值（失败后不许留在新值）。

        频谱拖动/双击是「先动视窗、再下发硬件」（``_on_spectrum_freq_changed``），
        所以失败时视窗已经停在目标频率上。只回写标签会让刻度回退、瀑布仍在
        失败频率——必须把频谱中心与 ``_vfo_center_hz`` 一起拉回。
        """
        last_hz = float(getattr(self, "_backend_center_hz", 0.0) or 0.0)
        if last_hz > 0:
            self.freq_label.setText(f"{last_hz / 1e6:.3f} MHz")
            self.status_freq.setText(f"频率: {last_hz / 1e6:.3f} MHz")
            self.spectrum.set_center_freq(last_hz / 1e6)
            self._vfo_center_hz = last_hz
        else:
            self.freq_label.setText("-- MHz")
            self.status_freq.setText("频率: —")
        cp = getattr(self, "control_panel", None)
        if cp is not None:
            if last_hz > 0:
                cp.set_frequency_hz(last_hz)
            prev_mode = (getattr(self._demod_cfg, "mode", None)
                         if self._demod_cfg is not None else None)
            if prev_mode:
                cp.set_mode(prev_mode)

    def _replay_blocks_tune(self, target_hz=None) -> bool:
        """回放中拦下调谐：离线回放固定从文件中心频率解码，改设备频率不会改变
        听到的内容，只会让频率读数与耳朵里的内容对不上（时间轴没错位，但
        「这一秒听到的是哪个频点」会被读错）。

        返回 True 表示已拦下，调用方必须立即 return / return False。
        """
        if getattr(self, "_replay_timer", None) is None:
            return False
        center = float(getattr(self, "_replay_center_hz", 0.0) or 0.0)
        if center > 0:
            self.freq_label.setText(f"{center / 1e6:.3f} MHz")
            self.status_freq.setText(f"频率: {center / 1e6:.3f} MHz")
        if not getattr(self, "_replay_tune_notice_shown", False):
            self._replay_tune_notice_shown = True
            QMessageBox.information(
                self, "回放中",
                f"回放中不支持调谐：录音固定从文件中心 {center / 1e6:.6f} MHz "
                f"（{format_sample_rate(self._replay_sr)}）解码。\n"
                "调谐只会改设备频率，不会改变你听到的内容，频率读数还会与"
                "回放内容对不上；请先停止回放再调谐。")
        return True

    @Slot(float)
    def _on_tune_fm(self, freq: float):
        if self._replay_blocks_tune(freq * 1e6):
            return
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "调谐", lambda: backend.set_frequency(freq * 1e6),
                    target_hz=freq * 1e6):
                self._revert_tune_ui()
                return
        if self._worker:
            self._worker.request_tool.emit("tune_fm", {"freq_mhz": freq})
        self.spectrum.set_center_freq(freq)
        # 更新频率显示
        self.freq_label.setText(f"{freq:.3f} MHz")
        self.status_freq.setText(f"频率: {freq:.3f} MHz")
        # VFO 收听频率跟随 → DDC 重算 offset
        self._vfo_center_hz = freq * 1e6
        self._backend_center_hz = freq * 1e6
        self._update_main_vfo_offset()

    @Slot(int)
    def _on_tune_am(self, freq: int):
        if self._replay_blocks_tune(freq * 1e3):
            return
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "调谐", lambda: backend.set_frequency(freq * 1e3),
                    target_hz=freq * 1e3):
                self._revert_tune_ui()
                return
        if self._worker:
            self._worker.request_tool.emit("tune_am", {"freq_khz": freq})

    @Slot(float, str)
    def _on_tune_sdr(self, freq_hz: float, mode: str,
                     apply_mode: bool = True) -> bool:
        """调谐 + 解调模式。返回是否真的下发成功（False=界面已回滚）。

        调用方（天空视图「调到该星」等）必须据此决定能不能报「已调谐」；
        旧实现返回 None，调用方无条件写成功文案，把上一行失败提示覆盖掉。

        ``apply_mode=False``：调用方已先行下发解调模式（书签按
        模式→带宽→调谐的顺序应用），这里只调谐，避免重复切解调。
        """
        if self._replay_blocks_tune(freq_hz):
            return False
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "调谐", lambda: backend.set_frequency(freq_hz),
                    target_hz=freq_hz):
                self._revert_tune_ui()
                return False
            if apply_mode and not self._apply_hw_action(
                    "切换解调模式", lambda: backend.set_demod(mode)):
                self._revert_tune_ui()
                return False
        if self._worker:
            self._worker.request_tool.emit("tune_sdr",
                                   {"freq_hz": freq_hz, "mode": mode})
        self.spectrum.set_center_freq(freq_hz / 1e6)
        # 更新频率显示
        self.freq_label.setText(f"{freq_hz / 1e6:.3f} MHz")
        self.status_freq.setText(f"频率: {freq_hz / 1e6:.3f} MHz")
        # VFO 收听频率跟随 → DDC 重算 offset
        self._vfo_center_hz = freq_hz
        self._backend_center_hz = freq_hz
        if self._demod_cfg is not None:
            self._demod_cfg.mode = str(mode).upper()
        self._update_main_vfo_offset()
        # 持久化：频率 + 解调模式（防抖写盘；仅在真实成功后落盘）
        try:
            self.settings.set("frequency_hz", float(freq_hz))
            self.settings.set("demod_mode", str(mode))
        except Exception:
            pass
        # 频率变化 → 发射预偏读数重算（契约唯一真相源，UI 不算 Δ）
        self._schedule_tx_readout()
        return True

    @Slot(float)
    def _on_module_tune(self, freq_hz: float):
        """模块面板改频率 → 真实调谐；失败回滚，绝不只改界面。"""
        if self._replay_blocks_tune(freq_hz):
            return
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "调谐", lambda: backend.set_frequency(freq_hz),
                    target_hz=freq_hz):
                self._revert_tune_ui()
                mp = getattr(self, "module_panel", None)
                last = float(getattr(self, "_backend_center_hz", 0.0) or 0.0)
                if mp is not None and last > 0:
                    mp.set_rf_params(freq_hz=last)   # 拉回最后一次真实值
                return
        self.spectrum.set_center_freq(freq_hz / 1e6)
        self.freq_label.setText(f"{freq_hz / 1e6:.3f} MHz")
        self.status_freq.setText(f"频率: {freq_hz / 1e6:.3f} MHz")
        # VFO 收听频率跟随 → DDC 重算 offset
        self._vfo_center_hz = freq_hz
        self._backend_center_hz = freq_hz
        self._update_main_vfo_offset()
        self._schedule_tx_readout()

    @Slot(str)
    def _on_ai_command(self, text: str):
        # AI 面板提交的自然语言指令 -> 转发给 AI worker
        # 星象仪胶囊命令栏没有自己的对话历史，用户原话要进 AI 面板，
        # 否则无 API Key 走本地能力协商时只有回执、看不到自己说了什么。
        try:
            self.ai_panel._add_user_message(text)
        except Exception:
            pass
        try:
            # S10：忙锁由 _call_ai 统一把关（命令栏不能绕过）
            if self.ai_panel._call_ai(text) is False:
                self.statusBar().showMessage(
                    "上一条 AI 指令还在执行，本次指令未提交", MSG_NORMAL)
        except Exception:
            pass

    def _set_gain_intent(self, db) -> None:
        """把「配置意图」推给状态面板（唯一来源是本类，面板只存不读）。

        落点四处：用户拖滑杆（``_on_gain_changed``）、启动恢复、连接下发、
        AI 设增益（``_sync_ui_for_tool``）；断开时传 None 清空。
        不能让状态面板自读配置或控制面板滑杆——前者是第三个真值源，
        后者在 AI 改过增益后是陈旧值，会误报「未生效」。
        """
        try:
            value = None if db is None else float(db)
        except (TypeError, ValueError):
            value = None
        # 不在本类另存副本：唯一真值是 connect_request_store（会话中
        # request_for 返回冻结生效值，会话外 intent_for 是最新意图），
        # 状态面板只作为消费方接收这次推送。
        sp = getattr(self, "status_panel", None)
        if sp is not None and hasattr(sp, "set_gain_intent"):
            sp.set_gain_intent(value)

    def _show_real_gain(self, backend) -> None:
        """把设备真实增益读回标签（成功/失败都读）；读不到退回最后一次读回值。"""
        try:
            real = backend.get_gain()
            real_db = float(real) if real is not None else None
        except Exception as e:  # noqa: BLE001 - 读数失败只影响显示，但要留证
            logger.warning("读取真实增益失败（回退到最后一次读回值）: %s: %s",
                           type(e).__name__, e)
            real_db = None
        if real_db is None:
            # 读不到设备真实值：用最后一次成功读回的值，绝不把用户刚拖的新值
            # 留在标签上——那正是「显示一个从未生效的数」。
            real_db = getattr(self, "_last_gain_applied", None)
            if real_db is None:
                return
        else:
            self._last_gain_applied = real_db
        cp = getattr(self, "control_panel", None)
        if cp is not None:
            # 后端自报读数来源：空串=无回读通道，面板据此标「请求值，未回读」。
            source = ""
            getter = getattr(backend, "gain_readback_source", None)
            if callable(getter):
                try:
                    source = str(getter() or "")
                except Exception as e:  # noqa: BLE001 - 来源说明失败不影响读数
                    logger.debug("读取增益回读来源失败: %s: %s",
                                 type(e).__name__, e)
            cp.set_gain_applied(real_db, source)
        # 模块面板也显示同一个设备读数。此前只回写控制面板，模块面板标签
        # 一直停在「—」——两个面板对同一台设备给出两个读数。
        mp = getattr(self, "module_panel", None)
        if mp is not None and hasattr(mp, "set_gain_applied"):
            mp.set_gain_applied(real_db)
        # 状态面板也显示同一个读数：不推给它就只能等下一次 IQ 轮询（约 500ms），
        # 中间会出现「两块面板一个已更新、一个还是旧值」。这里用 backend 的
        # 同一次回读刷新，不再单独读一次硬件。
        sp = getattr(self, "status_panel", None)
        if sp is not None and hasattr(sp, "update_from_backend"):
            try:
                sp.update_from_backend(backend)
            except Exception as e:  # noqa: BLE001 - 刷新失败不影响其余面板
                logger.debug("状态面板增益回填失败: %s: %s",
                             type(e).__name__, e)

    @Slot(int)
    def _on_gain_changed(self, db: int):
        # 会话占用期间是写门：拒绝 + 可读原因。硬件一个字节都不碰、不落盘，
        # 滑杆回到本次会话的生效值（gate.request），不停在被拒的新值上。
        key = self._session_store_key()
        if key is not None:
            gate = _req_store.update(key, gain_db=float(db))
            if gate.rejected:
                self._set_gain_intent(gate.request.gain_db)
                cp = getattr(self, "control_panel", None)
                if cp is not None and gate.request.gain_db is not None:
                    cp.set_gain(gate.request.gain_db)
                self.statusBar().showMessage(gate.reason, MSG_NORMAL)
                return
        # 用户拖动滑杆 = 意图产生点：先记下来，再碰硬件。失败时读数会回到
        # 设备真实值，而意图仍是 db，三块面板据此一起标「未生效」。
        self._set_gain_intent(float(db))
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._backend_capability("gain"):
                # 不支持 ≠ 本次没做成：清掉意图、读数回到设备值，并明确说“跳过”，
                # 也不落盘——设备从未接受的增益不该被下次启动当成配置意图。
                self._set_gain_intent(None)
                self._show_real_gain(backend)
                self.statusBar().showMessage(
                    "本设备不支持增益调节（已跳过，未下发）", MSG_NORMAL)
                return
            if not self._apply_hw_action(
                    "设置增益", lambda: backend.set_gain(float(db))):
                # 失败后读数必须回到设备真实值；停在新值就是把失败装成成功。
                self._show_real_gain(backend)
                return
            # 成功也必须读回：后端会静默夹值（请求 49 dB 实际 33 dB），
            # 标签要显示硬件真实值，配置仍保留用户意图（下面的落盘是 db）。
            self._show_real_gain(backend)
        # 只有一条下发路径：上面的 backend.set_gain 就是唯一落点。
        # 再 emit 一次 request_tool 会让同一个意图下发两遍（工具层调的是
        # 同一个 backend 对象），失败时也会把一次失败记成两次。
        # 持久化：LNA 增益（仅真实成功后落盘）
        try:
            self.settings.set("gain_db", float(db))
        except Exception:
            pass

    def _on_squelch_changed(self, dbfs: float):
        # 滑杆刻度是「相对噪声基线的余量」（-50≈6 dB），不是绝对 dBFS；
        # 门控在 BaselineSquelch / 解调链内部换算，这里只传刻度。
        # 用户手动拖动门限即切到固定门限，关闭自动静噪。
        self._squelch_db = float(dbfs)
        if self._demod_cfg is not None:
            self._demod_cfg.squelch_db = float(dbfs)
            self._demod_cfg.auto_squelch = False
        # 写回后端状态：状态栏据此显示「桌面余量 / C++ 自动 / 手动」；
        # 不写回时界面会一直挂着旧来源（或 none），用户分不清谁在生效。
        backend = getattr(self, "_active_sdr_backend", None)
        set_squelch = getattr(backend, "set_squelch", None)
        if callable(set_squelch):
            try:
                set_squelch(float(dbfs))
            except Exception as exc:  # noqa: BLE001
                logger.warning("同步静噪到后端失败: %s", exc)

    def _on_auto_squelch_toggled(self, on: bool):
        """切换自动/固定静噪。"""
        if self._demod_cfg is not None:
            self._demod_cfg.auto_squelch = bool(on)

    def _on_volume_changed(self, volume: int):
        # volume 是 0–100 人类量纲（控制面板/工具栏统一）；0–63 硬件寄存器
        # 量纲只在下发边界换算，不再倒灌 UI（换算式收敛在 settings 两个纯函数）。
        if self._worker:
            self._worker.request_tool.emit(
                "set_volume", {"volume": volume_pct_to_hw(volume)})
        # 真实声卡音量：0-100 → 0.0-1.0 感知平方律（SDR++ powf(v,2)）。
        # 旧式 ×2.0 在 72% 就把 20% 样本削成方波，是"过载"的根因。
        if self._audio_player is not None:
            try:
                from mbdsdr_ai.audio_out import volume_pct_to_gain
                self._audio_player.set_gain(volume_pct_to_gain(volume))
            except Exception:
                pass
        # 音量持久化（权威源 settings，0-100 人类量纲）。
        # 启动恢复期不回写，避免默认值覆盖已存值。
        if not getattr(self, "_restoring_settings", False):
            try:
                self.settings.set("volume", int(volume))
            except Exception:
                pass

    @Slot(bool)
    def _on_record_toggled(self, recording: bool):
        """控制面板录音按钮 toggled → 本地 baseband 录制的唯一动作入口。"""
        # 转发给旧 worker（WebSocket 模式）保持兼容；真实 SDR 模式下 worker 为 None
        if self._worker:
            try:
                self._worker.request_tool.emit(
                    "start_record" if recording else "stop_record", {})
            except Exception:
                pass
        # 由 _toggle_record 对齐按钮产生的回声：发起方已负责动作，这里直接
        # 返回。否则失败路径会第二次执行 _start_recording（弹窗弹两次）。
        if self._record_guard:
            return
        # 同步工具栏录音按钮（防重入 guard）
        if self.record_btn.isChecked() != recording:
            self._record_guard = True
            try:
                self.record_btn.setChecked(recording)
            finally:
                self._record_guard = False
        # 真正的本地 baseband 录制状态机（幂等：已是该状态则 no-op）
        self._apply_recording(recording)

    @Slot(str)
    def _on_mode_hotkey(self, mode: str):
        """谱面单键切解调（gqrx 键盘流 A/N/F/W/S/C）：走面板 combo 全链。

        setCurrentText 触发 control_panel._on_mode_changed → mode_changed
        → 本类 _on_mode_changed（后端 set_demod + 带宽预设），与下拉切换
        完全同路径；已是当前模式时为 no-op。
        """
        cp = getattr(self, "control_panel", None)
        if cp is None or not hasattr(cp, "mode_combo"):
            return
        try:
            cp.mode_combo.setCurrentText(str(mode))
        except Exception:
            pass

    def _on_mode_changed(self, mode: str,
                         apply_default_bandwidth: bool = True) -> bool:
        """模式切换（WFM/NFM/AM/USB/LSB/CW）：立刻切解调 + 改 VFO 带宽，音频不断。

        - backend.set_demod(mode) 同步下发硬件解调模式；
        - _demod_cfg.mode 更新后，后台解调 worker 下一帧即按新模式解调，
          声卡流不重建、不中断（对标 SDR++ 切模式音频无缝）；
        - VFO 带宽按 MODE_VFO_BANDWIDTH 逐模式套用（CW 500Hz / SSB 2.4k /
          AM 6k / NBFM 12.5k / WFM 180k），推到已绑定的 DDC。

        ``apply_default_bandwidth=False``：调用方随后会下发明确带宽
        （书签带带宽时用书签值），这里不先套模式默认值，避免中间态。

        返回 False 表示硬件没接受模式（调用方据此决定是否还能说「已应用」）。
        """
        # 真实 SDR 后端：下发解调模式；失败则不提交 UI/不落配置
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "切换解调模式", lambda: backend.set_demod(mode)):
                self._revert_tune_ui()
                return False
        # 同步到解调 worker 共享配置（后台线程下一帧生效，音频不中断）
        if self._demod_cfg is not None:
            self._demod_cfg.mode = str(mode).upper()
        # 根据模式套用典型 VFO 带宽（MODE_VFO_BANDWIDTH，逐模式精确值）。
        # 书签路径传 False：它会紧接着下发明确带宽（书签值或模式默认），
        # 这里再套一次只会多一次中间态。
        if apply_default_bandwidth:
            try:
                m = (mode or "FM").upper()
                bw = float(default_bandwidth(m))
                self._vfo_bw = bw
                # 推到已绑定的主/次 VFO DSP（VfoManager.push_bandwidth → set_bandwidth）
                if self._vfo_mgr is not None:
                    for vid in (self._main_vfo_id, self._vfo2_id):
                        if vid is not None:
                            try:
                                self._vfo_mgr.push_bandwidth(vid, bw)
                            except Exception:
                                pass
                elif self._vfo is not None and hasattr(self._vfo, "set_bandwidth"):
                    self._vfo.set_bandwidth(bw)
                # 频谱 VFO 带宽高亮同步
                try:
                    if hasattr(self.spectrum, "set_vfo_bandwidth"):
                        self.spectrum.set_vfo_bandwidth(bw)
                except Exception:
                    pass
            except Exception:
                pass
        # 持久化：解调模式
        try:
            self.settings.set("demod_mode", str(mode))
        except Exception:
            pass
        # 底坞模式块大字号同步
        try:
            self.dock_mode_label.setText(str(mode).upper())
        except Exception:
            pass
        return True

    def _sync_sample_rate_display_from_backend(self, fallback_hz=None) -> None:
        """把采样率下拉拉回设备真值：回读覆盖，不用本地副本。

        唯一真值是 ``backend.get_sample_rate()``（后端吸附/回滚后的生效值）。
        ``_record_sr`` 只是 UI 侧维护的副本——两边一旦分叉，拿副本回填就是
        「显示一个设备从未跑过的数」。回读不可用（无后端/抛错/非正）时才退回
        ``fallback_hz``，且必须留日志：不静默替换。
        """
        backend = self._active_sdr_backend
        actual = None
        if backend is not None:
            try:
                actual = float(backend.get_sample_rate())
            except Exception as e:  # noqa: BLE001 - 回读失败要留证
                logger.warning("读取设备实际采样率失败（下拉退回最后已知值）: %s: %s",
                               type(e).__name__, e)
        if actual is None or not (actual > 0.0):
            if fallback_hz is None:
                return
            actual = float(fallback_hz)
        self.control_panel.set_sample_rate(actual)

    @Slot(float)
    def _on_sample_rate_changed(self, rate_hz: float):
        """控制面板采样率下拉切换 → 下发后端 + 重建流水线（VFO 重采样系数变了）。

        录音中改率（S4）：先停旧流水线等录制 tap join，收尾当前文件段并写
        sidecar，再用新速率开下一段——同一个 .iq 绝不混两种采样率。各段速率
        全程精确，读取端按 ``segments`` / ``sample_rate_changes`` 分段。
        """
        rate = float(rate_hz)
        if rate <= 0.0:
            return
        # 会话占用期间是写门（gpredict 第三档）：拒绝 + 可读原因。硬件、
        # _record_sr、流水线与 settings 一律不动，下拉回到本次会话生效值。
        key = self._session_store_key()
        if key is not None:
            gate = _req_store.update(key, sample_rate_hz=rate)
            if gate.rejected:
                self._sync_sample_rate_display_from_backend(
                    gate.request.sample_rate_hz)
                self.statusBar().showMessage(gate.reason, MSG_NORMAL)
                return
        # 幂等 + 即时反馈：下拉的程序化回填、恢复配置、用户连拨都会重复发
        # 同一个速率。旧实现每次都同步 stop+重建整条流水线（含线程 join），
        # 在主线程上就是用户说的「调采样率有时原地不动」。同值直接返回；
        # 真要重建时先给一句人话，再 processEvents 让提示真的画出来。
        if not self._recording and abs(rate - float(self._record_sr)) < 1.0:
            return
        # 回放中（离线）：改采样率只更新「回放结束后要用的设备设置」，绝不
        # stop/start 接收链。_stop_iq_streams 会停声卡、_start_iq_streams 会把
        # 实时数据接进来，而回放定时器还在按文件推进——结果是进度条继续走、
        # 耳朵里没声或混入实时噪声，时间轴与音频从此脱节。回放本身按文件
        # 速率解码，与这个设置无关。
        if not self._recording and getattr(self, "_replay_timer", None) is not None:
            applied = rate
            if self._active_sdr_backend is not None:
                try:
                    ok = self._active_sdr_backend.set_sample_rate(rate)
                    applied = float(self._active_sdr_backend.get_sample_rate())
                except Exception as e:
                    logger.warning("回放中切换采样率失败: %s", e)
                    self._sync_sample_rate_display_from_backend(self._record_sr)
                    self._show_error_dialog(
                        QMessageBox.Warning, "回放中",
                        f"设备采样率切换失败（保持 "
                        f"{format_sample_rate(self._record_sr)}）。\n"
                        f"本次回放不受影响，仍按文件自身速率解码。\n原始信息：{e}")
                    return
                if ok is False or abs(applied - rate) > 1.0:
                    self.control_panel.set_sample_rate(applied)
            self._record_sr = applied
            try:
                self.settings.set("sample_rate_hz", applied)
            except Exception:
                pass
            QMessageBox.information(
                self, "回放中",
                f"设备采样率已记为 {format_sample_rate(applied)}，回放结束后生效。\n"
                f"本次回放仍按文件自身的 {format_sample_rate(self._replay_sr)} "
                "解码：不会停止声卡、也不会接入实时数据，时间轴保持不变。")
            return
        if not self._recording:
            self.statusBar().showMessage(
                f"正在切换到 {format_sample_rate(rate)}（重建接收链）…",
                MSG_NORMAL)
            try:
                from PySide6.QtWidgets import QApplication
                QApplication.processEvents()
            except Exception:
                pass
        if self._recording:
            if rate <= 0.0 or abs(rate - float(self._record_sr)) < 1.0:
                return
            old_sr = float(self._record_sr)
            # 1) 异步停旧流水线，再作废本段代次：shutdown 不等待 tap join，
            #    已复制的旧块由 generation 守卫拒绝，不能混进下一速率段。
            self._stop_iq_streams()
            # 2) 关当前段（sidecar 固定旧速率），得到该段信息
            info = self._finalize_record_segment()
            # 3) 下发新速率；中心频率可能随设备/档位变化，重新读取
            applied_sr = rate
            if self._active_sdr_backend is not None:
                try:
                    ok = self._active_sdr_backend.set_sample_rate(rate)
                    if ok is False:
                        raise RuntimeError("设备拒绝该采样率（后端已回滚原速率）")
                    # 回读真正生效值：RTL 会吸附到 11 档，段头必须写实际速率
                    applied_sr = float(self._active_sdr_backend.get_sample_rate())
                except Exception as e:
                    logger.warning("设备切换采样率失败: %s", e)
                    # 下拉回到设备真值（回读覆盖）：继续按旧速录制时，界面不能
                    # 停在新请求上，也不能拿 _record_sr 这份 UI 副本回填。
                    self._sync_sample_rate_display_from_backend(old_sr)
                    # 后端速率没变：用旧速率续录新段，绝不让 _recording=True
                    # 却没有任何段可写（否则停止时会覆盖已收尾的旧文件）。
                    next_index = len(self._record_segments) + 1
                    new_path = _record_segment_path(
                        self._record_session_path or self._record_file_path or "",
                        next_index)
                    if not self._open_record_segment(
                            new_path, old_sr, float(self._record_center_hz),
                            datetime.now().astimezone().isoformat(),
                            next_index):
                        # 新段打不开：录音已被 S7 收口停止，接收链仍需继续
                        self._start_iq_streams()
                        return
                    self._start_iq_streams()
                    self.statusBar().showMessage(
                        f"采样率切换失败，继续按 {format_sample_rate(old_sr)} 录制: {e}", MSG_IMPORTANT)
                    return
                if abs(applied_sr - rate) > 1.0:
                    logger.warning("采样率 %s 被设备吸附到 %s", rate, applied_sr)
                    self.statusBar().showMessage(
                        f"设备只接受 {format_sample_rate(applied_sr)}，"
                        f"已按该速率续录（请求 {format_sample_rate(rate)}）",
                        MSG_IMPORTANT)
                    rate = applied_sr
            try:
                center_hz = float(self._active_sdr_backend.get_frequency())
            except Exception as e:
                logger.warning("切换采样率后读取中心频率失败: %s", e)
                center_hz = float(self._record_center_hz)
            # 4) 开下一段（有空段被丢弃时沿用未占用的序号）
            next_index = len(self._record_segments) + 1
            new_path = _record_segment_path(
                self._record_session_path or self._record_file_path or "", next_index)
            if not self._open_record_segment(
                    new_path, rate, center_hz,
                    datetime.now().astimezone().isoformat(), next_index):
                # 新段打不开：录音已被 S7 收口停止，接收链仍需继续
                self._start_iq_streams()
                return
            # 5) 变更表保留精确边界（供只读 sidecar 的读者按段还原）
            if info is not None:
                self._record_rate_changes.append({
                    "time_s": getattr(self, "_record_seconds", 0),
                    "from_sample_rate": old_sr,
                    "sample_rate": rate,
                    "start_sample": sum(int(s["samples"])
                                        for s in self._record_segments),
                })
            self._start_iq_streams()
            self._update_status_bar()
            self.statusBar().showMessage(
                f"采样率 {format_sample_rate(old_sr)} → "
                f"{format_sample_rate(rate)}，录音已分到新文件段: "
                f"{os.path.basename(new_path)}", MSG_IMPORTANT)
        else:
            # 非录音：下发后端 → 回读实际值。三种结果分别说清楚，不改 UI 读数：
            # ① 后端返回 False → 显式拒绝，保持原速率；② 回读≠请求（被吸附）
            # → 报实际生效值并把下拉回填；③ 相等 → 真生效。
            if self._active_sdr_backend is not None:
                try:
                    ok = self._active_sdr_backend.set_sample_rate(rate)
                    applied = float(self._active_sdr_backend.get_sample_rate())
                except Exception as e:
                    logger.warning("设备切换采样率失败（非录音态）: %s", e)
                    self.statusBar().showMessage(
                        "采样率切换失败（保持原速率）：请检查设备状态后重试（详情见日志）", MSG_IMPORTANT)
                    # 下拉必须回到设备真实值：停在新请求上就是显示一个从未生效的数
                    self._sync_sample_rate_display_from_backend(self._record_sr)
                    return
                if ok is False:
                    logger.warning("设备拒绝采样率 %s，保持 %s", rate, applied)
                    self.statusBar().showMessage(
                        f"该采样率未被设备接受（保持 {format_sample_rate(applied)}）",
                        MSG_IMPORTANT)
                    self.control_panel.set_sample_rate(applied)
                    return
                if abs(applied - rate) > 1.0:
                    logger.warning("采样率 %s 被设备吸附到 %s", rate, applied)
                    self.statusBar().showMessage(
                        f"设备按 {format_sample_rate(applied)} 生效"
                        f"（请求 {format_sample_rate(rate)}）", MSG_IMPORTANT)
                    self.control_panel.set_sample_rate(applied)
                rate = applied
            self._record_sr = rate
            self._stop_iq_streams()
            self._start_iq_streams()
            self._update_status_bar()
        # 持久化：采样率
        try:
            self.settings.set("sample_rate_hz", rate)
        except Exception:
            pass

    # ---- Agent A 新增控件信号槽（无后端时 no-op；所有后端调用 try/except）----

    @Slot(bool)
    def _on_agc_changed(self, enabled: bool):
        """控制面板 AGC 开关 → 后端 set_agc。

        无后端时照旧落盘（连接后生效）；有后端时失败必须可见，且不落盘、
        把开关退回原态——失败值一旦落盘，下次连接会「自动启用」一个设备
        从未接受的设置。
        """
        backend = self._active_sdr_backend
        if backend is None:
            try:
                self.settings.set("agc_enabled", bool(enabled))
            except Exception as e:  # noqa: BLE001 - 配置写失败只影响下次启动，但要留证
                logger.warning("保存 AGC 开关失败（仅本次会话生效）: %s: %s",
                               type(e).__name__, e)
            return
        if not self._backend_capability("agc"):
            # 设备没有 AGC：不进 _apply_hw_action（那里会把「没这个能力」报成
            # 「这次没做成」），开关退回关并直说跳过。
            try:
                self.control_panel.set_agc(False)
            except Exception as e:  # noqa: BLE001
                logger.warning("恢复 AGC 开关失败: %s: %s",
                               type(e).__name__, e)
            self.statusBar().showMessage(
                "本设备不支持 AGC（已跳过，未下发）", MSG_NORMAL)
            return
        before = self.settings.get("agc_enabled", None)
        if not self._apply_hw_action(
                "设置 AGC", lambda: backend.set_agc(bool(enabled))):
            # 读不到历史值时按连接默认（AGC 开）回退：绝不把失败值留在开关上，
            # 否则界面显示着一个设备从未接受的 AGC 状态。
            revert = True if before is None else bool(before)
            try:
                self.control_panel.set_agc(revert)
            except Exception as e:  # noqa: BLE001
                logger.warning("AGC 失败后恢复开关原态失败: %s: %s",
                               type(e).__name__, e)
            return
        try:
            self.settings.set("agc_enabled", bool(enabled))
        except Exception as e:  # noqa: BLE001
            logger.warning("保存 AGC 开关失败（仅本次会话生效）: %s: %s",
                           type(e).__name__, e)

    @Slot(str)
    def _on_agc_speed_changed(self, speed: str):
        """音频 AGC 档位 → 解调 worker 共享配置（gqrx Fast/Medium/Slow）。"""
        key = str(speed or "medium").lower()
        if key not in ("off", "fast", "medium", "slow"):
            key = "medium"
        try:
            self.settings.set("agc_speed", key)
        except Exception:
            pass
        if self._demod_cfg is not None:
            self._demod_cfg.agc_speed = key

    @Slot(int)
    def _on_ppm_changed(self, ppm: int):
        """控制面板 PPM 校正 → 后端 set_ppm（RTL-SDR 晶振频偏）。

        显式 False 与异常同等算失败：只看异常会把「设备拒绝该 PPM」装成成功。
        """
        backend = self._active_sdr_backend
        if backend is None:
            return
        key = self._session_store_key()
        if key is not None:
            before = _req_store.intent_for(key).ppm
            gate = _req_store.update(key, ppm=int(ppm))
            if gate.rejected:
                # 会话占用：回填冻结生效值，硬件一个字节都不碰、不落盘。
                self._restore_ppm_display()
                self.statusBar().showMessage(gate.reason, MSG_NORMAL)
                return
        else:
            before = None
        if not self._backend_capability("ppm"):
            self.statusBar().showMessage(
                "本设备不支持 PPM 校正（已跳过，未下发）", MSG_NORMAL)
            self._restore_ppm_display(before)
            return
        set_ppm = getattr(backend, "set_ppm", None)
        if not callable(set_ppm):
            self.statusBar().showMessage(
                "PPM 未下发：当前后端不支持 PPM 校正", MSG_IMPORTANT)
            self._restore_ppm_display(before)
            return
        if not self._apply_hw_action("设置 PPM", lambda: set_ppm(int(ppm))):
            # 失败后控件必须回到最后生效值（没有回读接口）；停在请求值就是
            # 显示一个设备从未接受的数。
            self._restore_ppm_display(before)

    def _restore_ppm_display(self, revert=_UNSET) -> None:
        """把 PPM 控件回填到最后确认生效值；从未确认过则退连接默认 0。

        唯一来源是请求存储：会话中 ``request_for`` 返回冻结的本次生效值，
        会话外返回最新意图——不再在 main_window 另存 ``_last_ppm_applied``。
        ``revert`` 显式给出时优先：本次请求已被设备拒收，写前意图
        （``intent_for``）才代表「上一次被接受的值」；传 None 表示从未生效。
        """
        cp = getattr(self, "control_panel", None)
        if cp is None:
            return
        if revert is _UNSET:
            key = self._session_store_key()
            revert = (_req_store.request_for(key).ppm
                      if key is not None else None)
        if revert is None:
            revert = 0
        cp.set_ppm_applied(int(revert))

    @Slot(bool)
    def _on_offset_tuning_changed(self, enabled: bool):
        """控制面板 Offset Tuning 开关 → 后端 set_offset_tuning（直流抵消）。

        显式 False 与异常同等算失败（见 ``_apply_hw_action``）。
        """
        backend = self._active_sdr_backend
        if backend is None:
            return
        if not self._backend_capability("offset_tuning"):
            self.statusBar().showMessage(
                "本设备不支持 Offset Tuning（已跳过，未下发）", MSG_NORMAL)
            self._restore_offset_tuning_display()
            return
        set_ot = getattr(backend, "set_offset_tuning", None)
        if not callable(set_ot):
            self.statusBar().showMessage(
                "Offset tuning 未下发：当前设备/驱动不支持该能力", MSG_IMPORTANT)
            self._restore_offset_tuning_display()
            return
        if self._apply_hw_action("Offset tuning", lambda: set_ot(bool(enabled))):
            self._last_offset_applied = bool(enabled)
        else:
            # 同 PPM：失败后回填最后生效状态，不回填刚被拒的新状态。
            self._restore_offset_tuning_display()

    def _restore_offset_tuning_display(self) -> None:
        """把 Offset Tuning 开关回填到最后确认生效状态；从未确认过则退连接默认（关）。"""
        cp = getattr(self, "control_panel", None)
        if cp is None:
            return
        revert = self._last_offset_applied
        if revert is None:
            revert = False
        cp.set_offset_tuning_applied(revert)

    def _device_bandwidth_or_last_known(self) -> float:
        """设备真实带宽；无 ``get_bandwidth`` 或回读失败时用最后已生效值。

        与采样率失败回填同一策略（见 ``_on_sample_rate_changed``）：能回读就
        用设备值，回读不可用就用最近一次真下发成功的 ``_vfo_bw``，绝不编造
        用户刚请求的那个值。
        """
        backend = self._active_sdr_backend
        get_bw = getattr(backend, "get_bandwidth", None)
        if callable(get_bw):
            try:
                val = float(get_bw())
                if math.isfinite(val) and val > 0:
                    return val
            except Exception as e:  # noqa: BLE001 - 回读失败要留证再退回已知值
                logger.warning("回读设备带宽失败，退回最后已知值: %s: %s",
                               type(e).__name__, e)
        return float(self._vfo_bw)

    @Slot(float)
    def _on_vfo_bandwidth_changed(self, bw_hz: float) -> bool:
        """控制面板 VFO 带宽 → 更新本地 _vfo_bw + 频谱 VFO 带宽（Agent B 接口）。

        后端 RF 带宽写在最前面：失败即返回，绝不继续改 UI/落盘——否则
        「配置里是 2.4 kHz、硬件还是旧带宽」会被下次启动当成用户意图。

        返回是否真的生效：自动识别/书签这类「模式+带宽」组合动作要据此
        决定能不能报「已应用」，不能把带宽失败吞掉只剩成功文案。
        """
        try:
            bw = float(bw_hz)
        except Exception:
            return False
        # 会话占用期间写门：拒绝 + 可读原因；硬件/本地 _vfo_bw/settings 全不动。
        key = self._session_store_key()
        if key is not None:
            gate = _req_store.update(key, bandwidth_hz=bw)
            if gate.rejected:
                if gate.request.bandwidth_hz is not None:
                    self.control_panel.set_vfo_bandwidth(
                        gate.request.bandwidth_hz)
                self.statusBar().showMessage(gate.reason, MSG_NORMAL)
                return False
        backend = self._active_sdr_backend
        if backend is not None:
            if not self._apply_hw_action(
                    "设置带宽", lambda: backend.set_bandwidth(bw)):
                # 下拉必须回到设备真实带宽（回读失败则最后已知值）：停在
                # 请求档上就是显示一个从未生效的带宽。
                self.control_panel.set_vfo_bandwidth(
                    self._device_bandwidth_or_last_known())
                return False
        self._vfo_bw = bw
        # VFO 已创建则更新其带宽（经 VfoManager.push_bandwidth → set_bandwidth）
        try:
            if self._vfo_mgr is not None:
                for vid in (self._main_vfo_id, self._vfo2_id):
                    if vid is not None:
                        try:
                            self._vfo_mgr.push_bandwidth(vid, self._vfo_bw)
                        except Exception:
                            pass
            elif self._vfo is not None and hasattr(self._vfo, "set_bandwidth"):
                self._vfo.set_bandwidth(self._vfo_bw)
        except Exception:
            pass
        # 频谱组件 VFO 带宽高亮（Agent B 新增 set_vfo_bandwidth，hasattr 守卫）
        try:
            if hasattr(self.spectrum, "set_vfo_bandwidth"):
                self.spectrum.set_vfo_bandwidth(self._vfo_bw)
        except Exception:
            pass
        self._update_status_bar()
        # 持久化：VFO 带宽
        try:
            self.settings.set("bandwidth_hz", float(bw_hz))
        except Exception:
            pass
        #: 显式带宽始终按用户值生效；与模式默认不一致时只警告并给建议，
        #: 不把显式覆盖偷偷改成默认值。0=自动不参与模式一致性判断。
        if math.isfinite(bw) and bw > 0:
            from mbdsdr_ai.modes_defaults import check_bandwidth
            mode = str(getattr(self._demod_cfg, "mode", "") or "")
            check = check_bandwidth(mode, bw)
            if not check.get("ok"):
                self.statusBar().showMessage(check["reason"], MSG_IMPORTANT)
        return True

    @Slot(float)
    def _on_step_changed(self, step_hz: float):
        """控制面板步进值 → 频谱吸附间隔（snap_interval）。"""
        try:
            if hasattr(self.spectrum, "set_snap_interval"):
                self.spectrum.set_snap_interval(float(step_hz))
        except Exception:
            pass

    @Slot(float, str, str)
    def _on_bookmark_added(self, freq_hz: float, name: str, mode: str):
        """控制面板书签按钮 → 内存保存 + FrequencyManager 持久化 + 频谱标签。

        书签必须连当前 VFO 带宽一起存：只存频率/模式时，下次点书签调谐
        只能猜带宽（设备停在上一档），所以写入端在这里就把带宽补齐。
        """
        try:
            try:
                bandwidth_hz = float(self._vfo_bw)
            except (TypeError, ValueError):
                bandwidth_hz = 0.0
            if not math.isfinite(bandwidth_hz) or bandwidth_hz <= 0:
                bandwidth_hz = 0.0
            self._bookmarks.append(_normalize_bookmark(
                (float(freq_hz), str(name), str(mode), False, bandwidth_hz)))
            persist_error = ""
            if self._freq_mgr is not None:
                try:
                    self._freq_mgr.add(
                        str(name), float(freq_hz), mode=str(mode),
                        category="自定义", bandwidth_hz=bandwidth_hz)
                except Exception as e:  # noqa: BLE001 - 写收藏文件失败不能再报「已收藏」了事
                    persist_error = f"{type(e).__name__}: {e}"
                    logger.warning(
                        "收藏写入收藏文件失败（本次会话仍可见）: %s", persist_error)
            self._sync_spectrum_bookmarks()
            if persist_error:
                self._show_persistence_error_status(
                    f"已收藏 {float(freq_hz) / 1e6:.3f} MHz {name}"
                    f"（仅本次会话：写入收藏文件失败 {persist_error}，重启后会丢失）",
                    MSG_IMPORTANT)
            else:
                self.statusBar().showMessage(
                    f"已收藏 {float(freq_hz) / 1e6:.3f} MHz {name}", MSG_NORMAL)
        except Exception:
            pass

    def _sync_spectrum_bookmarks(self):
        """内存书签表 → 频谱书签竖旗 [(freq_hz, name, mode, bandwidth_hz)]。

        逐条过 ``_normalize_bookmark``：旧四元组（无带宽）也能同步，
        不会因为多一列在读侧崩掉。带宽 0.0 = 未记录。
        """
        try:
            if hasattr(self.spectrum, "set_bookmarks"):
                self.spectrum.set_bookmarks(
                    [(_hz, _name, _m, _bw)
                     for _hz, _name, _m, _b, _bw in
                     (_normalize_bookmark(b) for b in self._bookmarks)])
        except Exception:
            pass

    @Slot(float, str, float)
    def _on_bookmark_tune_requested(self, freq_hz: float, mode: str,
                                    bandwidth_hz: float):
        """书签激活（频谱旗子 / 书签面板共用）→ 模式 → 带宽 → 调谐。

        顺序对齐 SDR++ ``applyBookmark``（mode → bandwidth → tune）：
        先切解调、再设带宽、最后调谐，避免「已换频、带宽没落地」的中间态。

        带宽缺省（0/None，旧四元组书签）时按该模式的默认带宽**下发**：
        ``set_demod`` 已把解调链带宽记成模式默认值（sdr_backend.set_demod →
        _invalidate_rx_chain），若这里不真下发，就会出现
        status=模式默认、硬件/UI=旧档 的三份数分叉。

        任一步失败即停：不把剩余步骤应用到一个半生效的状态上。
        """
        resolved = str(mode or "").strip()
        if not resolved:
            resolved = (self._demod_cfg.mode if self._demod_cfg is not None
                        else "NFM")
        current = (self._demod_cfg.mode if self._demod_cfg is not None else "")
        if str(current).upper() != resolved.upper():
            if not self._on_mode_changed(resolved,
                                         apply_default_bandwidth=False):
                return
        try:
            bw = float(bandwidth_hz)
        except (TypeError, ValueError):
            bw = 0.0
        if not math.isfinite(bw) or bw <= 0:
            bw = float(default_bandwidth(resolved))
        if not self._on_vfo_bandwidth_changed(bw):
            return
        if not self._on_tune_sdr(float(freq_hz), resolved, apply_mode=False):
            return
        # 应用成功 → 界面与硬件/内存三处对齐（面板都 blockSignals，不回环）
        try:
            self.control_panel.set_mode(resolved)
            self.control_panel.set_vfo_bandwidth(self._vfo_bw)
        except Exception:
            pass
        try:
            self.dock_mode_label.setText(resolved.upper())
        except Exception:
            pass

    @Slot(bool)
    def _on_dc_removal_changed(self, enabled: bool):
        """控制面板 DC 去除开关 → IQFrontend.set_dc_removal。"""
        if self._iq_frontend is not None:
            try:
                self._iq_frontend.set_dc_removal(bool(enabled))
            except Exception:
                pass

    @Slot(bool)
    def _on_iq_balance_changed(self, enabled: bool):
        """控制面板 IQ 平衡开关 → IQFrontend.set_iq_balance。"""
        if self._iq_frontend is not None:
            try:
                self._iq_frontend.set_iq_balance(bool(enabled))
            except Exception:
                pass

    def _init_ai_agent_from_config(self):
        """从 ~/.mbdsdr/config.json 读 API 配置并初始化 AI agent。

        配置读取经 normalize_config_keys（旧键 api_base → base_url 一次性迁移），
        与 ai_panel 的写入键统一；随后接线 MCP 硬件工具注册。
        """
        import json as _json, os
        cfg_path = os.path.expanduser("~/.mbdsdr/config.json")
        try:
            if os.path.exists(cfg_path):
                with open(cfg_path) as f:
                    cfg = _json.load(f)
                from mbdsdr_ai.config import normalize_config_keys
                cfg = normalize_config_keys(cfg)
                if cfg.get("api_key"):
                    self.ai_panel.init_agent(
                        api_key=cfg.get("api_key", ""),
                        base_url=cfg.get("base_url", ""),
                        model=cfg.get("model", ""),
                    )
        except Exception:
            pass  # 无配置则不启用 AI，不崩溃
        # 接线「桌面 AI → 硬件工具」编排：取设备工具 schema 注册进 agent
        self._sync_ai_mcp_tools()

    def _sync_ai_mcp_tools(self):
        """把 MCP 硬件工具 schema 注册进 AI agent（编排链路接线点）。

        时机：AI agent 初始化后、硬件连接成功后各调一次。工具 schema 只来自
        真实设备 list_tools——未连接时如实空态（不注册、不臆造 schema）；
        agent 尚未创建时 ai_panel 挂起缓存，配好 API Key 自动补注册。
        """
        try:
            worker = self._worker
            tools = worker.fetch_mcp_tools() if (
                worker is not None and worker.connected) else []
            self.ai_panel.register_mcp_tools(tools, self._mcp_call_handler)
        except Exception:
            pass  # 接线失败不崩主窗口；下次连接成功时会重试
        try:
            self.ai_panel._refresh_live_bar()
        except Exception:
            pass

    # ── 人工确认门（S13 红线）──────────────────────────────────────────
    # 模型驱动的写/发射/改站址，确认只能来自真人：模型传 arm_manual=true
    # 一律作废（参数在入口处剥离），必须经过桌面端弹窗或注入的确认控件。
    @staticmethod
    def _summarize_args(args: dict) -> str:
        parts = []
        for k, v in (args or {}).items():
            s = repr(v)
            if len(s) > 60:
                s = s[:57] + "..."
            parts.append(f"{k}={s}")
        return ", ".join(parts) or "（无参数）"

    def _audit_approval(self, tool_name: str, args: dict, approved: bool,
                        note: str = "") -> None:
        """把人工确认结果落到 JSONL，便于事后审计（时间戳+动作摘要）。"""
        rec = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "tool": tool_name,
            "args": self._summarize_args(args),
            "approved": bool(approved),
            "note": note,
        }
        try:
            os.makedirs(os.path.dirname(self._approval_audit_path), exist_ok=True)
            with open(self._approval_audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:  # noqa: BLE001
            logger.warning("人工确认审计写入失败: %s", e)

    def _confirm_write_action(self, tool_name: str, args: dict,
                              prompt: Optional[str] = None) -> bool:
        """桌面真人确认（默认弹窗；测试可注入 _approval_handler 替代）。

        ``prompt`` 仅供桌面自发操作（如 PTT 发射）改写弹窗正文；判定逻辑不变。
        """
        handler = self._approval_handler
        if handler is not None:
            try:
                return bool(handler(tool_name, dict(args or {})))
            except Exception:
                return False
        if prompt:
            text = prompt
        else:
            text = (f"AI 请求执行写操作：{tool_name}\n\n"
                    f"{self._summarize_args(args)}\n\n"
                    "该操作会改变设备状态且不可自动撤销，是否允许执行？")
        ret = QMessageBox.warning(
            self, "确认硬件操作", text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return ret == QMessageBox.Yes

    def _request_human_approval(self, tool_name: str, args: dict) -> bool:
        """写操作放行判定：只认真人确认结果，模型/参数不参与。"""
        if threading.current_thread() is threading.main_thread():
            approved = bool(self._confirm_write_action(tool_name, args))
            self._audit_approval(tool_name, args, approved)
            return approved
        # AI 后台线程：投递到 UI 线程弹窗，阻塞等待真人选择（超时＝拒绝）
        req = {"tool": tool_name, "args": dict(args or {}),
               "event": threading.Event(), "approved": False}
        self._human_approval_requested.emit(req)
        if not req["event"].wait(self._approval_timeout_s):
            self._audit_approval(tool_name, args, False, note="timeout")
            return False
        return bool(req["approved"])

    @Slot(object)
    def _on_human_approval_requested(self, req) -> None:
        tool = str((req or {}).get("tool", ""))
        args = dict((req or {}).get("args") or {})
        try:
            approved = bool(self._confirm_write_action(tool, args))
        except Exception:
            approved = False
        req["approved"] = approved
        self._audit_approval(tool, args, approved)
        req["event"].set()

    def _mcp_call_handler(self, tool_name: str, args: dict) -> dict:
        """AI 工具环内执行硬件调用（register_mcp_tools 注册的 MCP handler）。

        在 AI 后台线程被调用：经 worker.call_tool_sync 走通用 client.call
        直接落到硬件（不再"先执行软件工具再事后转发"）；完成后 emit
        _ai_tool_done 排队回 UI 线程同步频谱/音量控件。返回 dict 由
        ToolRegistry 包装成 ToolResult，success/content 如实反映硬件结果。

        红线：模型驱动的硬件写操作必走真人确认门（S13）；只读工具不受限。
        模型传 arm_manual=true 不构成确认，入口处直接剥离。
        UI 直操（_on_tune_* 等）是用户自己的手，不走此门。
        """
        args = dict(args or {})
        args.pop(GATE_PARAM, None)   # 模型自报"已确认"一律作废
        if tool_name == "tune_fm" and args.get("freq_mhz") in (None, ""):
            # S12：缺 freq_mhz 直接拒绝，绝不让演示频率（98.5MHz）进入界面/硬件
            return {
                "success": False,
                "error": "missing_argument",
                "content": "缺少 freq_mhz：拒绝执行 tune_fm（不接受演示频率）。",
                "next_step": "请让模型给出真实目标频率后重试。",
            }
        if is_write_tool(tool_name) and not self._request_human_approval(tool_name, args):
            return {
                "success": False,
                "error": "awaiting_human_approval",
                "content": f"等待人工确认：未执行 {tool_name}（模型不能自行放行写操作）。",
                "next_step": "请在桌面端确认该操作后再重试；拒绝或超时都不会下发硬件。",
            }
        worker = self._worker
        if worker is None:
            return {"success": False, "error": "not_connected",
                    "content": "硬件未连接：MCP 硬件工具需先连接 ai-sdr Mini"}
        raw = worker.call_tool_sync(tool_name, args)
        ok = tool_success(raw)
        if ok is None:
            ok = "error" not in raw      # 旧载荷兜底（worker 现在恒带 success）
        ok = bool(ok) and not raw.get("skipped")
        if ok:
            # 只有硬件真执行成功才同步 UI：失败时先跳频的假状态必须避免（S11）
            self._ai_tool_done.emit(tool_name, dict(args or {}))
        result = {"success": ok, "content": json.dumps(raw, ensure_ascii=False)}
        if not ok:
            result["error"] = (str(raw.get("error", "") or "")
                               or str(raw.get("reason", "") or "hardware_error"))
        return result

    def _sync_ui_for_tool(self, tool_name: str, params: dict):
        """硬件调用完成后的 UI 同步（频谱中心频 / 音量控件跟随真实调用）。"""
        if tool_name == "tune_fm":
            # 没有真实 freq_mhz 就不同步：绝不拿 demo 频率假装"已调谐"（S11）
            if "freq_mhz" in params:
                freq = params["freq_mhz"]
                self.spectrum.set_center_freq(freq)
                self.control_panel.set_freq_fm(freq)
        elif tool_name == "set_volume":
            # 硬件面 set_volume 是 0–63 寄存器量纲，UI 是 0–100 人类量纲。
            try:
                v63 = int(params.get("volume", 30))
            except (TypeError, ValueError):
                v63 = 30
            self.control_panel.set_volume(volume_hw_to_pct(v63))
        elif tool_name == "sdr_set_gain":
            # AI 改增益：滑杆（意图的 UI 副本）与三块面板的意图必须一起跟上。
            # 只更新读数不更新意图，会让滑杆停在旧值、设备是新值，三块面板
            # 各说各话；清空意图则是把用户配的值悄悄丢掉，更糟。
            try:
                requested = float(params.get("gain_db"))
            except (TypeError, ValueError):
                return
            # 会话占用期间写门：被拒就用冻结生效值回显，不把 AI 的请求值
            # 写进意图/滑杆（否则三块面板会一起显示一个没生效的数）。
            key = self._session_store_key()
            if key is not None:
                gate = _req_store.update(key, gain_db=requested)
                if gate.rejected:
                    self.statusBar().showMessage(gate.reason, MSG_NORMAL)
                    if gate.request.gain_db is None:
                        self._set_gain_intent(None)
                        backend = getattr(self, "_active_sdr_backend", None)
                        if backend is not None:
                            self._show_real_gain(backend)
                        return
                    requested = float(gate.request.gain_db)
            slider = getattr(self.control_panel, "gain_slider", None)
            if slider is not None:
                slider.blockSignals(True)
                slider.setValue(int(round(requested)))
                slider.blockSignals(False)
            mp = getattr(self, "module_panel", None)
            if mp is not None and hasattr(mp, "set_rf_params"):
                mp.set_rf_params(gain_db=requested)
            self._set_gain_intent(requested)
            backend = getattr(self, "_active_sdr_backend", None)
            if backend is not None:
                # 读回值走与控制/模块面板同一套比对；夹值就标「未生效」。
                self._show_real_gain(backend)

    @Slot(str, dict)
    def _on_ai_tool_call(self, tool_name: str, params: dict):
        """AI 面板的工具请求（只含"工具环未执行"的 MCP 硬件名）。

        只转发 MCP 注册名（硬件面）；软件工具不过二次转发、不产生 FAIL 噪声。
        AI 来源的写请求同样过真人确认门（S13）；UI 直操不走此链。
        先确认、后转发；UI 只在硬件真实执行成功后同步（S11），缺参数直接拒绝（S12）。
        """
        params = dict(params or {})
        params.pop(GATE_PARAM, None)   # 模型自报"已确认"一律作废
        if not (self._worker and self._worker.is_hardware_tool(tool_name)):
            return
        if tool_name == "tune_fm" and params.get("freq_mhz") in (None, ""):
            self.ai_panel._add_system_message(
                "缺少 freq_mhz：未转发 tune_fm（不接受演示频率）")
            return
        if is_write_tool(tool_name) and not self._request_human_approval(tool_name, params):
            self.ai_panel._add_system_message(
                f"等待人工确认：未转发 {tool_name}（模型不能自行放行写操作）")
            return
        # S11：执行前不改 UI，只记参数；等 tool_result 回来说明成功后再同步
        self._pending_ui_sync[tool_name] = params
        self._worker.request_tool.emit(tool_name, params)

    @Slot(str, dict)
    def _on_worker_tool_result(self, tool_name: str, result: dict):
        """硬件调用返回后同步 UI：仅成功才改，失败不留“已调谐/已改音量”的假状态。"""
        params = self._pending_ui_sync.pop(tool_name, None)
        if params is None:
            return
        if isinstance(result, dict):
            ok = tool_success(result)
            if ok is None:
                # 旧载荷没有 success：退回错误键判读（不看正文文本）。
                ok = not bool(result.get("error"))
            if not ok or result.get("skipped"):
                return
        self._sync_ui_for_tool(tool_name, params)

    @Slot(float)
    def _on_spectrum_freq_changed(self, freq: float):
        if self._replay_blocks_tune(freq * 1e6):
            return
        self.control_panel.set_freq_fm(freq)
        if self._worker:
            self._worker.request_tool.emit("tune_fm", {"freq_mhz": freq})
        # 真实 SDR 后端：频谱拖动/双击 → 真正下发中心频率
        if self._active_sdr_backend is not None:
            if not self._apply_hw_action(
                    "调谐", lambda: self._active_sdr_backend.set_frequency(
                        freq * 1e6),
                    target_hz=freq * 1e6):
                self._revert_tune_ui()
                return      # 之后的状态栏/VFO 一律不动，避免显示成功值
        else:
            # 无设备：频谱交互仍更新显示（预置频率可用），但必须明说没下发，
            # 否则「频率标签变了」会被读成「已经调谐到那里」。
            self.statusBar().showMessage(
                "未连接 SDR：仅更新显示频率，未下发硬件调谐", MSG_NORMAL)
        # 更新状态栏频率显示
        self.freq_label.setText(f"{freq:.3f} MHz")
        self.status_freq.setText(f"频率: {freq:.3f} MHz")
        # VFO 收听频率跟随 → DDC 重算 offset
        self._vfo_center_hz = freq * 1e6
        self._backend_center_hz = freq * 1e6
        self._update_main_vfo_offset()
        self._schedule_tx_readout()

    # ========================================================================
    # 其他操作
    # ========================================================================

    def _update_record_time(self):
        self._record_seconds += 1
        self.control_panel.update_record_time(self._record_seconds)
        self._sync_planetarium_recording()

    def _sync_planetarium_recording(self) -> None:
        """星象仪录音指示：只读 ``_recording`` / ``_record_seconds``，不自起计时。"""
        rec = getattr(self, "_planetarium_rec_indicator", None)
        if rec is None:
            return
        if not getattr(self, "_recording", False):
            rec.setVisible(False)
            self._position_planetarium_overlay()
            return
        secs = int(getattr(self, "_record_seconds", 0) or 0)
        rec.setText(f"● 录音中 {secs // 60:02d}:{secs % 60:02d}")
        rec.setVisible(True)
        # 录音指示显隐会改变浮层高度：必须重新 adjustSize，否则底部按钮被裁。
        self._position_planetarium_overlay()

    def _place_ai_cmd_bar_in_sky(self) -> None:
        """星象仪形态：把命令栏摆到天空顶部居中（显式几何，稍后随槽宽重算）。

        IDE 里这颗命令栏是「创建但不入布局、保持隐藏」（IDE 的 AI 入口在
        右栏面板），进形态时只 reparent 到天空槽，不会有任何布局替它算几何。
        2026-11-11 实拍：它因此停在 ``(0, 0, 100, 34)`` 的残片状态，输入框
        被压成一条「…」——星象仪里外行唯一的 AI 入口等于不存在。命令栏是
        浮层，必须由这里按槽宽显式摆放并置顶。
        """
        bar = getattr(self, "_ai_cmd_bar", None)
        slot = getattr(self, "_planetarium_sky_slot", None)
        if bar is None or slot is None:
            return
        if getattr(self, "_app_mode", "ide") != "planetarium":
            return
        if bar.parentWidget() is not slot:
            return
        width = max(280, min(560, slot.width() - 40))
        x = max(12, (slot.width() - width) // 2)
        bar.setGeometry(x, 12, width, 34)
        bar.raise_()

    def _position_planetarium_overlay(self) -> None:
        """浮层贴天空视图右上角 12px；与 AI 命令栏相交时下移避让。

        必须用当前几何现算：窗口变宽后自然回到上 12，不存在“下移一次就永久
        下移”的状态位。
        """
        strip = getattr(self, "_planetarium_strip", None)
        sky = getattr(self, "sky_view", None)
        if strip is None or sky is None:
            return
        # 命令栏是绝对定位浮层，先摆它，下面的相交判定才拿到真实矩形。
        self._place_ai_cmd_bar_in_sky()
        strip.adjustSize()
        bar = getattr(self, "_ai_cmd_bar", None)
        bar_rect = QRect()
        if bar is not None and bar.isVisible():
            # 命令栏与天空同属一个槽但不同父链，用全局坐标换算到天空坐标系。
            top_left = sky.mapFromGlobal(bar.mapToGlobal(QPoint(0, 0)))
            bar_rect = QRect(top_left, bar.size())
        x, y = _planetarium_overlay_pos(
            sky.width(), sky.height(), strip.width(), strip.height(), bar_rect)
        strip.move(x, y)
        strip.raise_()
        # 右下 ⊖⊕ 与本条都贴右缘：窗口矮（600px 高再开底部频谱条）时两者
        # 会叠在一起——⊖⊕ 被浮层盖住，点也点不到。让天空视图把这一块让开。
        try:
            sky.set_hud_avoid_rect(
                QRectF(strip.geometry()) if strip.isVisible() else None)
        except (AttributeError, RuntimeError):
            pass
        fs = getattr(self, "_sky_fs_btn", None)
        if fs is not None:
            if strip.isVisible():
                # 星象仪形态浮层里已有「⛶ 全屏」，这颗是页签形态的替代入口；
                # 两种形态都摆出来时，窗口一矮（600px + 底部频谱条）它就压在
                # 浮层右缘上（实测盖住「频谱/退出」右半边），而且功能重复。
                if fs.isVisible():
                    fs.hide()
            else:
                # 页签形态（star 模式）按钮条是隐藏的，右上角是空的——把全屏
                # 放在右上角，比压在底部「120.0°」与过境卡之间好点得多。
                fs.move(max(8, sky.width() - fs.width() - 12), 12)
                if not fs.isVisible():
                    fs.show()
            fs.raise_()
        # 图层面板跟着按钮条走（开着的时候才跟）
        pop = getattr(self, "_layer_popover", None)
        if pop is not None and pop.isVisible():
            self._place_layer_popover()

    def _set_layer_popover_visible(self, on: bool) -> None:
        """「▦ 图层」开合：展开时贴按钮条左侧，收起就消失。"""
        pop = getattr(self, "_layer_popover", None)
        if pop is None:
            return
        if not on:
            pop.hide()
            return
        self._refresh_limit_mag_line()
        self._place_layer_popover()
        pop.show()
        pop.raise_()

    def _refresh_limit_mag_line(self) -> None:
        """把「极限星等」那行刷成当前真实值（只读，不改任何绘制参数）。"""
        lbl = getattr(self, "_limit_mag_label", None)
        sv = getattr(self, "sky_view", None)
        if lbl is None or sv is None:
            return
        try:
            snap = sv.limit_magnitude_snapshot()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            lbl.setText("极限星等：不可用")
            return
        if snap.get("daylight"):
            lbl.setText("极限星等：白天不显示星（太阳在地平上）")
            return
        eff = float(snap.get("effective") or 0.0)
        base = float(snap.get("base") or 0.0)
        bortle = int(snap.get("bortle") or 0)
        depth = float(snap.get("catalog_depth") or 9.0)
        # 两行显式排版：面板只有 189px 宽，一行硬塞会挤成参差的折行
        head = f"极限星等 {eff:.1f}（Bortle {bortle}）"
        if depth > 0 and eff > depth:
            # 请求比星表深：老实说表只到多深，不说"还能更暗"。
            head += f" · 星表到 {depth:.1f}"
        if abs(base - eff) >= 0.05:
            head += f" · 晨昏压 {base - eff:.1f}"
        lbl.setText(head + "\n渲染近似 · 非口径增益")

    def _place_layer_popover(self) -> None:
        """图层面板位置：默认贴按钮条左侧；左边放不下就落到按钮条下方。

        坐标现算、不缓存——窗口缩放/全屏切换后按钮条会挪，缓存一次就会
        让面板浮在半空。
        """
        pop = getattr(self, "_layer_popover", None)
        strip = getattr(self, "_planetarium_strip", None)
        if pop is None or strip is None:
            return
        pop.adjustSize()
        x = int(strip.x() - pop.width() - 10)
        y = int(strip.y())
        # 命令栏是星象仪里唯一的 AI 入口（麦克风/回车发送），面板不许压上去。
        # 1000px 宽窗口实测：面板左缘 651、命令栏右缘 663，正好盖住麦克风。
        bar_rect = QRect()
        bar = getattr(self, "_ai_cmd_bar", None)
        try:
            if (bar is not None and bar.isVisible()
                    and pop.parentWidget() is not None):
                tl = pop.parentWidget().mapFromGlobal(
                    bar.mapToGlobal(QPoint(0, 0)))
                bar_rect = QRect(tl, bar.size())
        except RuntimeError:
            bar_rect = QRect()
        if x < 8:
            x = max(8, int(strip.x()))
            y = int(strip.y() + strip.height() + 8)
        elif bar_rect.isValid() and QRect(
                x, y, pop.width(), pop.height()).intersects(bar_rect):
            y = bar_rect.bottom() + 1 + 8
        pop.move(max(8, x), max(8, y))

    def _set_planetarium_strip_hover(self, on: bool) -> None:
        """鼠标移入变实、移开变淡（浮层不挡视线）。"""
        strip = getattr(self, "_planetarium_strip", None)
        if strip is None:
            return
        alpha = "0.92" if on else "0.55"
        strip.setStyleSheet(
            "QFrame#planetariumStrip {"
            f" background-color: rgba(18,19,22,{alpha});"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            " border-radius: 10px; }")

    def _toggle_record(self):
        """菜单 / 工具栏录音按钮统一入口。

        工具栏 record_btn.toggled 会触发本槽；菜单/快捷键触发时按钮尚未变化。
        用 _record_guard 防止两个按钮互相 setChecked 引发无限递归。
        真正的录制动作统一交给 _apply_recording（幂等）。
        """
        if self._record_guard:
            return
        target = not self._recording
        self._record_guard = True
        try:
            # 两边按钮都对齐到 target（值相同则 Qt 不再发 toggled，不会死循环）
            if self.record_btn.isChecked() != target:
                self.record_btn.setChecked(target)
            if self.control_panel.record_button.isChecked() != target:
                self.control_panel.record_button.setChecked(target)
        finally:
            self._record_guard = False
        # 对齐按钮时触发的 record_toggled 会被 _record_guard 挡回（回声），
        # 因此 _apply_recording 只在下面执行一次——成功与失败都不会重复执行。
        self._apply_recording(target)
        # 窄条录音键不在 record_toggled 的回声链里，按真实状态单独对齐。
        self._sync_right_strip_record()

    # ========================================================================
    # (A/B/C) 真实 IQ 数据流：频谱 / baseband 录制 / 声卡解调输出
    # ========================================================================

    def _start_iq_streams(self):
        """真实 SDR 连接成功后：打开声卡 + 启动多线程接收流水线。

        无后端 / 无 read_samples / 无声卡设备时全部安全降级，绝不崩溃。
        旧的 UI 线程 QTimer 轮询路径不再启动——FFT 与解调全部移到后台线程。
        """
        # (C) 声卡**不在这里自动打开**。对照 SDR++ ``playing=false``：
        # 设备连接成功只把频谱/录制链路接通，出声必须用户显式点「▶ 收听」。
        # 用户 2026-11-10：「不是插上就默认播放，是插上以后点上面的那个」。
        # 断线重连时若用户此前已在收听，则保持收听态（不打断正在听的台）。
        if self._listening and self._audio_player is not None:
            try:
                if not self._audio_player.start():
                    self._listening = False
                    self.statusBar().showMessage(
                        "无音频输出设备：收听已关闭，频谱与录制不受影响。下一步：检查系统默认输出设备或声卡驱动后重启。",
                        MSG_IMPORTANT)
            except Exception:
                pass
        # 注意：桌面端不在此调用 backend.start_audio()。后端自带的 ReceiveChain +
        # 独立声卡是 headless/CLI/MCP 的出声路径；桌面端由下面的 ReceivePipeline
        # 独占解调并写入上面这一个 AudioPlayer。两套同时启动会导致三路解调、
        # 两个声卡同时播放（混音成噪声）且 CPU 被烧满。
        # (A) 启动多线程流水线：IQ reader → splitter → FFT/demod/record 各 worker
        self._build_pipeline()

    def _backend_audio_hook(self, method: str) -> None:
        """路C 后端音频钩子：backend 暴露 start_audio()/stop_audio() 时调用。

        路C 会在 backend 上提供 ``start_audio()`` / ``stop_audio()``（声卡/DSP
        音频通路）。这里用 hasattr 守卫：方法不存在就静默跳过，绝不崩；
        存在则真实调用一次。本端本地 AudioPlayer 仍按既有逻辑独立启停。
        """
        be = getattr(self, "_active_sdr_backend", None)
        if be is None:
            return
        fn = getattr(be, method, None)
        if not callable(fn):
            return
        try:
            fn()
        except Exception:
            pass

    def _build_pipeline(self):
        """组装并启动接收流水线（见 receive_pipeline.ReceivePipeline）。

        - 无后端 / 无 read_samples / 流水线模块不可用：直接返回，不启动任何线程，
          频谱保持"未连接"，状态栏显 "--"。
        - 创建主 VFO + 第二 VFO 的 dsp.VFO，经 VfoManager.bind_dsp 绑定，
          offset 由 _update_main_vfo_offset 真搬频。
        """
        read, sr = self._active_read_samples("pipeline")
        if read is None:
            return
        # IQ 前端校正链（DC 去除 / IQ 平衡 / 抗混叠抽取）：在 reader 线程中逐块处理
        if self._iq_frontend is not None and read is not None:
            _raw_read = read
            _fe = self._iq_frontend

            def _iq_frontend_read(n, _raw=_raw_read, _f=_fe):
                iq = _raw(n)
                if iq is not None:
                    try:
                        iq = _f.process(iq)
                    except Exception:
                        pass
                return iq
            read = _iq_frontend_read
        if self._pipeline is not None:
            # 已存在流水线不能直接 return：旧 reader 仍指向旧后端/旧采样率，
            # 新连接会"界面已切换、数据还是旧的"。先干净关停再按当前后端重建。
            self._retire_pipeline(self._pipeline)
            self._pipeline = None
        if ReceivePipeline is None or self._demod_cfg is None:
            return
        be = self._active_sdr_backend
        try:
            self._backend_center_hz = float(be.get_frequency())
        except Exception:
            self._backend_center_hz = 0.0
        if self._vfo_center_hz <= 0.0:
            self._vfo_center_hz = self._backend_center_hz

        # 复用已有主 VFO（含用户自建/选为主听的那个），没有才新建：
        # 重建流水线不得删除用户 VFO 目录（S3）。
        s1 = None
        if self._vfo_mgr is not None and self._main_vfo_id is not None:
            s1 = self._vfo_mgr.get(self._main_vfo_id)
        if s1 is not None:
            if self._vfo_center_hz > 0.0:
                s1.center_hz = float(self._vfo_center_hz)
            else:
                self._vfo_center_hz = float(s1.center_hz)
            self._vfo_bw = float(s1.bw_hz)
        # 建两个 dsp.VFO（DDC：NCO 搬频 → 有理重采样 → Nuttall LPF）
        from mbdsdr_ai.dsp import VFO
        try:
            main_vfo = VFO(in_samplerate=sr, out_samplerate=self._vfo_out_sr,
                           bandwidth=self._vfo_bw, offset=0.0)
        except Exception:
            main_vfo = None
        # 第二 VFO 尚未在 UI 开放：默认不创建，避免重复 DDC 空耗 CPU。
        vfo2 = None
        self._vfo = main_vfo          # 兼容旧引用（_on_mode_changed 等仍可触达）
        self._vfo_in_sr = float(sr)

        # VfoManager 登记 + bind_dsp（对照 SDR++ vfo_manager.cpp:16,30-49）
        # vfo_id → DemodWorker 映射：主听切换时按 id 切换哪一路写声卡。
        self._vfo_workers = {}
        if self._vfo_mgr is not None:
            if s1 is None:
                s1 = self._vfo_mgr.add(self._vfo_center_hz, self._vfo_bw,
                                       self._demod_cfg.mode)
            self._vfo_mgr.bind_dsp(s1.vfo_id, main_vfo,
                                   output_stream=self._audio_player)
            self._main_vfo_id = s1.vfo_id
            # 第二 VFO 未开放：只登记/绑定主 VFO。
            self._vfo2_id = None
            # 主 VFO 恢复为默认主听（重建后焦点指针不能悬空）
            self._vfo_mgr.set_active_context(s1, temporary=False)

        # 同步静噪到 worker 共享配置；解调模式以用户设置为准——
        # 后端 status.demod_mode 只读，不覆盖用户选择（S3）。
        try:
            self._demod_cfg.squelch_db = self._squelch_db
        except Exception:
            pass

        pipe = ReceivePipeline(
            read_fn=read, sr=sr,
            gen=self.spectrum.generator,
            center_getter=self._safe_center_hz,
            main_vfo_dsp=main_vfo, vfo2_dsp=vfo2,
            player=self._audio_player, config=self._demod_cfg,
            on_record_iq=self._on_pipeline_record_iq,
            # 未录音时 RecordTap 只排水不复制（停止解调/纯看频谱时也别白烧 CPU）
            record_enabled=lambda: bool(getattr(self, "_recording", False)),
            # 复制前截取段代次；旧 tap 的迟到块由 _on_pipeline_record_iq 拒绝。
            record_generation=lambda: int(getattr(self, "_record_generation", 0)),
        )
        pipe.frame_ready.connect(
            lambda iq, sr, source=pipe: self._on_pipeline_frame_ready(
                iq, sr, source))
        # 读线程连续空读 ≈1s：查询后端真实 status，设备真掉线就如实断开（S8/S9）
        # 与 FFT/解调失败同一口径：绑定发出信号的流水线，旧 reader 的延迟
        # read_failed 不得查询/拆掉刚替换上的健康后端。
        pipe.read_failed.connect(
            lambda reason, source=pipe: self._on_pipeline_read_failed(
                reason, pipeline=source))
        # FFT worker 失败时不再有可信频谱帧；绑定代数，旧管线延迟信号不得拆新链路。
        pipe.frame_failed.connect(
            lambda reason, source=pipe: self._on_pipeline_frame_failed(
                source, reason))
        # 解调 worker 终止后音频/tap 已死；绑定代数，旧管线延迟信号不得拆新链路。
        pipe.demod_stopped.connect(
            lambda reason, source=pipe: self._on_pipeline_demod_stopped(
                source, reason))
        # 录音 tap 终止后必须先把当前段标为不完整，再按链路故障恢复。
        pipe.record_failed.connect(
            lambda reason, source=pipe: self._on_pipeline_record_failed(
                source, reason))
        getattr(pipe, "demod_failed", None) is not None and pipe.demod_failed.connect(lambda reason, source=pipe: self._on_pipeline_demod_failed(source, reason)); getattr(pipe, "squelch_state", None) is not None and pipe.squelch_state.connect(lambda label, source=pipe: self._on_pipeline_squelch_state(source, label)); pipe.start()
        self._pipeline = pipe
        # 首帧到来前给设备一段宽限，之后再按数据新鲜度判掉线（S8）
        self._health_grace_until = time.monotonic() + HEALTH_GRACE_S
        self._health_has_data = False
        self._health_timer.start()
        # 主听路走统一音频后处理（ANR 降噪 + tap 分发），此前绕过 _tap_demod_audio
        try:
            pipe._demod1.audio_tap = self._tap_demod_audio
        except Exception:
            pass
        # 登记 vfo_id → demod worker（主听切换时切换哪一路写声卡）
        self._vfo_workers = {
            self._main_vfo_id: pipe._demod1,
        }
        # 流水线是重建出来的：把当前收听态推给新 worker。新 worker 由
        # ReceivePipeline 以 audio_enabled=False 构造（不点收听不解调），
        # 这里必须立刻回推一次，否则重建后"正在收听"会静默变成停止解调。
        # 口径必须与状态机一致：「不收听」仍要解调（只是静音），只有
        # 「停止解调」才把 DDC/解调一起停。旧写法只看 _listening，
        # 会把静音态在重建后误停成停止解调（解码/录制没数据）。
        _on, _muted = self._listen_flags()
        self._sync_listen_workers(_on, muted=_muted)
        # 首帧：把 offset（= vfo_center - backend_center）推给 DDC
        self._update_main_vfo_offset()

    def _safe_center_hz(self) -> float:
        """后台 FFT worker 回读硬件中心频率（失败回落到缓存值，绝不崩）。"""
        try:
            return float(self._active_sdr_backend.get_frequency())
        except Exception:
            return self._backend_center_hz

    def _on_pipeline_frame_failed(self, pipeline, reason: str) -> None:
        """FFT worker 已停止：当前链路不再有可信频谱，按真实故障收尾。"""
        if pipeline is not self._pipeline:
            return
        self._health_has_data = False
        detail = str(reason or "未知 FFT 失败")
        self._handle_backend_lost(
            f"频谱 FFT 工作线程失败：{detail}", "sdr_error")

    def _on_pipeline_demod_stopped(self, pipeline, reason: str) -> None:
        """解调 worker 已停止：当前管线不再有可信音频/tap，按故障收尾。"""
        if pipeline is not self._pipeline:
            return
        self._health_has_data = False
        detail = str(reason or "未知解调失败")
        self._handle_backend_lost(
            f"解调工作线程失败：{detail}", "sdr_error")

    def _on_pipeline_record_failed(self, pipeline, reason: str) -> None:
        """录音 tap 已终止：当前段先标不完整，再拆链路并走既有恢复。"""
        if pipeline is not self._pipeline:
            return
        self._health_has_data = False
        detail = str(reason or "未知录音失败")
        message = f"录音数据线程失败：{detail}"
        try:
            if self._recording:
                self._report_record_abort(message)
        finally:
            self._handle_backend_lost(message, "sdr_error")

    @Slot(str)
    def _on_pipeline_read_failed(self, reason: str,
                                 pipeline: Optional[object] = None) -> None:
        """读线程持续空读：核实后端 status，真掉线就如实断开并提示（S8/S9）。

        只处理当前流水线的信号；``pipeline=None`` 保留既有直接调用口径。
        不信任"界面还显示已连接"：status 报错/未连接，或连续三个阈值周期
        （≈3s）都拿不到数据，就按掉线收尾；短暂空读只做状态栏告警。
        """
        if pipeline is not None and pipeline is not self._pipeline:
            return
        backend = self._active_sdr_backend
        if backend is None or self._pipeline is None:
            return
        error, connected, age, link, code, _buf = self._backend_status_facts(backend)
        self._read_fail_signals += 1
        if link in ("failed", "disconnected") or not connected:
            self._handle_backend_lost(error or reason or "设备已断开", code)
            return
        if not self._health_has_data:
            if error:
                self._handle_backend_lost(error, code)
                return
            now = time.monotonic()
            if now < self._health_grace_until:
                return
            waited = max(0.0, now - self._health_grace_until + HEALTH_GRACE_S)
            if waited >= DATA_LOST_S:
                self._handle_backend_lost(
                    f"连接后 {waited:.1f}s 仍未收到首个 IQ 帧（数据流中断）",
                    code)
                return
            self._show_link_degraded(waited, reason, code)
            return
        if link == "stale":
            # 后端明确说「连接仍在、只是没数据」：这是等待态，但 stale
            # 不能绕过 10s 数据年龄硬判，否则半开连接可能永久不断。
            if age is not None and age > DATA_LOST_S:
                self._handle_backend_lost(
                    f"超过 {age:.1f}s 未收到 IQ 数据（数据流中断）", code)
                return
            self._show_link_degraded(age, error or reason, code)
            return
        if not error and connected and self._read_fail_signals < 3:
            self.statusBar().showMessage(
                f"数据流中断，正在重试：{reason}", MSG_IMPORTANT)
            return
        self._handle_backend_lost(error or reason or "设备已断开", code)

    def _backend_status_facts(self, backend) -> tuple[
            str, bool, "float | None", str, str, str]:
        """读后端 status 的六个事实：错误说明、是否连接、数据年龄、链路状态、错误码、缓冲水位。

        读不到 status（异常/无该方法）时按"仍连接、无年龄/无链路状态"处理，
        绝不据此断连。
        """
        error = ""
        connected = True
        age = None
        link = ""
        code = ""
        buffer_level = ""
        try:
            st = backend.get_status()
            error = str(getattr(st, "error", "") or "")
            connected = bool(getattr(st, "connected", True))
            age = getattr(st, "last_data_age_s", None)
            age = None if age is None else float(age)
            link = str(getattr(st, "link_state", "") or "")
            code = str(getattr(st, "error_code", "") or "")
            buffer_level = str(getattr(st, "buffer_level", "") or "")
        except Exception:
            pass
        return error, connected, age, link, code, buffer_level

    def _show_link_degraded(self, age, error: str, code: str) -> None:
        """连接仍在但数据流中断：界面显式降级，不拆连接、也不冒充已连接。

        标签每秒更新数据年龄（用户能看见「等了多久」）；状态栏只在第一次
        进入降级或错误码变化时写，避免 1Hz 重置 8s 显示计时。
        """
        try:
            if not self._link_degraded:
                self._link_normal_text = self.status_conn.text()
            self._link_degraded = True
            age_txt = f"{float(age):.1f}s" if age is not None else "超过阈值"
            self.status_conn.setText(f"数据流中断 {age_txt}（连接仍在）")
            self.conn_label.setText("  状态: 数据流中断（连接仍在）  ")
            if (not self._link_degraded_announced) or (
                    code and code != self._link_degraded_code):
                self._link_degraded_announced = True
                self._link_degraded_code = code
                msg = f"数据流中断：{age_txt} 未收到 IQ 数据，连接仍在，等待恢复"
                if code:
                    msg += f"（错误码 {code}）"
                self.statusBar().showMessage(msg, MSG_IMPORTANT)
        except Exception:
            pass

    def _restore_link_display(self) -> None:
        """数据恢复：把降级文案还原成连接态；只恢复一次，不每拍刷屏。"""
        if not self._link_degraded:
            return
        self._link_degraded = False
        self._link_degraded_announced = False
        self._link_degraded_code = ""
        name = self._link_normal_text or "未连接"
        try:
            self.status_conn.setText(name)
            self.conn_label.setText(f"  状态: {name}  ")
            self.statusBar().showMessage("数据流已恢复", MSG_NORMAL)
        except Exception:
            pass

    def _handle_backend_lost(self, msg: str, code: str = "") -> None:
        """统一掉线收尾：拆连接（禁用依赖控件 + 清频谱 + 停流水线）+ 状态栏说明。"""
        if self._backend_lost_handled:
            return
        self._backend_lost_handled = True
        logger.warning("后端掉线，按未连接收尾: %s", msg)
        try:
            self._teardown_connection()
        finally:
            self._backend_lost_handled = False
        final = f"{msg}（错误码 {code}）" if code else msg
        if (self._sdr_auto_reconnect_enabled
                and self._sdr_auto_reconnect_wanted
                and not self._sdr_auto_reconnect_disabled
                and os.environ.get("MBDSDR_OFFLINE") != "1"):
            self._hold_status(f"设备已断开：{final}（正在自动重连）")
            self._schedule_sdr_reconnect()
        else:
            self._hold_status(
                f"设备已断开：{final}（不会自动重连，请点工具栏「连接」重试）")

    def _on_health_tick(self) -> None:
        """S8：每秒按后端真实 health 判链路状态（读线程卡死时的兜底）。

        状态阶梯：connected → stale（5s 无数据，连接仍在，界面降级可见）
        → disconnected/failed（10s 硬判，拆连接并上浮错误码）。UI 侧在 2s
        就先降级可见（AC-06.7），但只到 10s 仍无 link_state 才硬兜底断开。
        年龄为 None（后端不报新鲜度）时不动手，交给 read_failed 那条路径。
        """
        self._check_audio_stream_health(); backend = self._active_sdr_backend
        if backend is None or self._pipeline is None:
            return
        if not self._health_has_data:
            now = time.monotonic()
            if now < self._health_grace_until:
                return
            error, connected, age, link, code, _buffer_level = \
                self._backend_status_facts(backend)
            if link in ("failed", "disconnected") or not connected:
                self._handle_backend_lost(
                    error or "后端报告未连接（首帧之前）", code)
                return
            waited = max(0.0, now - self._health_grace_until + HEALTH_GRACE_S)
            if waited >= DATA_LOST_S:
                self._handle_backend_lost(
                    f"连接后 {waited:.1f}s 仍未收到首个 IQ 帧（数据流中断）",
                    code)
                return
            self._show_link_degraded(waited, error or "尚未收到首帧", code)
            return
        if time.monotonic() < self._health_grace_until:
            return
        error, connected, age, link, code, buffer_level = \
            self._backend_status_facts(backend)
        if link in ("failed", "disconnected") or not connected:
            self._handle_backend_lost(error or "后端报告未连接", code)
            return
        if link == "stale":
            if age is not None and age > DATA_LOST_S:
                self._handle_backend_lost(
                    f"超过 {age:.1f}s 未收到 IQ 数据（数据流中断）", code)
                return
            self._show_link_degraded(age, error, code)
            return
        if not link:
            # 旧后端不报 link_state：保留 error 优先的旧判据，但把 2s..10s
            # 这段从「已断开」改成可见的数据流中断（仍不拆连接）。
            if error:
                self._handle_backend_lost(error)
                return
            if age is not None and age > DATA_LOST_S:
                self._handle_backend_lost(
                    f"超过 {age:.1f}s 未收到 IQ 数据（数据流中断）")
                return
        if age is not None and age > DATA_STALE_S:
            # 后端还标 connected 但真实数据已断 2s：先降级可见（AC-06.7），
            # 等后端 5s stale / 10s disconnected 再升级，不提前拆连接。
            self._show_link_degraded(age, error, code)
            return
        self._restore_link_display()
        if buffer_level == "high":
            # 缓冲积压不是链路故障（数据还在流），但会覆盖旧样本导致丢样：
            # 独立提示 + buffer_overflow 码，限流 30s，绝不拆连接。
            self._warn_buffer_overflow()

    def _warn_buffer_overflow(self) -> None:
        """环形缓冲积压到 high：限流提示，避免每秒刷屏。"""
        now = time.monotonic()
        if now - getattr(self, "_buffer_warn_last", -math.inf) < 30.0:
            return
        self._buffer_warn_last = now
        # 8 s 内不让 1 Hz 的解调帧率刷新顶掉这条提示（见 `_show_demod_fps`）。
        self._buffer_warn_until = now + 8.0
        # 不再用 statusBar().showMessage：那会在最底部多占一整行，
        # 屏幕空间有限（2026-11-10 用户实指）。写进底坞同一行的状态位，
        # 8 秒后自动回到当前接收态。错误码放 tooltip：状态位只有一行，
        # 代码不该挤掉人话，但也不能丢（排障时要能对上后端）。
        self._set_processing_status("缓冲积压（丢样）")
        try:
            self.status_processing.setToolTip(
                "环形缓冲积压到 high：数据还在流，但会覆盖旧样本导致丢样"
                "（错误码 buffer_overflow）。可降采样率或关掉多余 VFO 缓解。")
        except Exception:
            pass

        def _restore():
            # 按三档状态恢复（不能只看 _listening：muted 解调在跑，会被写成
            # 「待机」；回放被停止解调暂停时也要如实显示）。
            state = getattr(self, "_listen_state", "idle")
            if state == "listen":
                text = "接收中"
            elif state == "muted":
                text = "静音解调"
            elif getattr(self, "_replay_paused_by_idle", False):
                text = "待机 · 回放已暂停"
            else:
                text = "待机"
            self._set_processing_status(text)
            try:
                self.status_processing.setToolTip("")
            except Exception:
                pass

        QTimer.singleShot(8000, _restore)

    def _update_main_vfo_offset(self):
        """把每个已绑定 DSP 的 VFO 收听频率搬到各自 DDC：offset = vfo_center - backend_center。

        调用链：UI 调谐事件 → _on_tune_* → 本方法 →
        VfoManager.push_offset(vfo_id, offset) → dsp_vfo.set_offset(offset)
        → VFO._rebuild_xlator() 重算 _d_theta（dsp._d_theta），process() 真搬频。
        多 VFO 时每个 DDC 各自搬频到自己的中心频率。
        """
        if self._vfo_mgr is None:
            return
        for v in self._vfo_mgr.list_all():
            try:
                offset = float(v.center_hz) - self._backend_center_hz
                self._vfo_mgr.push_offset(v.vfo_id, offset)
            except Exception:
                pass

    # ------------------------------------------------------------------ 多 VFO 接线
    def _on_new_vfo_button(self):
        """工具栏「+ VFO」：在当前频谱中心新建一个次听 VFO。

        带宽取当前主 VFO 带宽（_vfo_bw，默认 12.5 kHz）。新建后设为主听。
        若流水线已运行且还有空闲 DDC 通道（当前共 2 路 demod worker），
        则把新 VFO 绑到对应 worker；超出 2 路的 VFO 只在频谱上显示，
        次听 VFO 解调待后续流水线扩展为动态通道。
        """
        mgr = self._vfo_mgr
        if mgr is None:
            return
        center = self.spectrum.generator.center_freq_hz
        mode = self._demod_cfg.mode if self._demod_cfg else "FM"
        v = mgr.add(center, self._vfo_bw, mode, inherit_last=False)
        mgr.set_active_context(v, temporary=False)
        self.statusBar().showMessage(
            f"新建 VFO {v.vfo_id} @ {center/1e6:.3f} MHz", MSG_NORMAL)
        # 新建后立即把 offset 推给已绑定 DSP（若有）
        self._update_main_vfo_offset()
        self.spectrum._plot.update()

    def _on_cycle_vfo(self):
        """Ctrl+Shift+M / 「切换主听」按钮：在 VFO 之间循环切到下一个主听。"""
        mgr = self._vfo_mgr
        if mgr is None or not mgr.list_all():
            return
        nxt = mgr.next()
        if nxt is None:
            return
        self._apply_primary_vfo(nxt.vfo_id)

    def _on_vfo_created(self, vfo_id: str, center_hz: float, bw_hz: float):
        """频谱 Shift 拖拽新建 VFO：尝试绑 DSP 通道（超出 2 路则仅显示）。"""
        # Shift 拖拽新建的 VFO 已由频谱组件 add() 进 mgr；这里补 offset 推送
        self._update_main_vfo_offset()
        self.statusBar().showMessage(
            f"新建 VFO {vfo_id} @ {center_hz/1e6:.3f} MHz", MSG_NORMAL)

    def _on_vfo_moved(self, vfo_id: str, center_hz: float):
        """VFO 被拖拽移动：更新该 VFO 的 DDC offset。"""
        mgr = self._vfo_mgr
        if mgr is None:
            return
        v = mgr.get(vfo_id)
        if v is None:
            return
        try:
            offset = float(center_hz) - self._backend_center_hz
            mgr.push_offset(vfo_id, offset)
        except Exception:
            pass

    def _on_vfo_bw_changed_ui(self, vfo_id: str, bw_hz: float):
        """VFO 边缘拖拽改带宽：推到该 VFO 的 DDC。"""
        mgr = self._vfo_mgr
        if mgr is None:
            return
        try:
            mgr.push_bandwidth(vfo_id, float(bw_hz))
        except Exception:
            pass

    def _on_vfo_selected(self, vfo_id: str):
        """点击 VFO 矩形 → 设为主听，切换声卡输出到该 VFO 的解调 worker。"""
        self._apply_primary_vfo(vfo_id)

    def _apply_primary_vfo(self, vfo_id: str):
        """把 vfo_id 设为主听：该路 demod 写声卡，其余静音。更新控制面板。"""
        mgr = self._vfo_mgr
        if mgr is not None:
            mgr.set_primary(vfo_id)
        # 切换主听只决定「哪一路写声卡」，不改变收听状态：用户点了「停止
        # 解调」时切 VFO / 换声卡不得把解调偷偷重新拉起来（2026-11-16 真机
        # 反馈「点了停止仍在解调」的根因就在这）。状态只有 _listen_state 一个口径。
        state = getattr(self, "_listen_state", "idle")
        on = state in ("listen", "muted")
        muted = state == "muted"
        workers = getattr(self, "_vfo_workers", {}) or {}
        for vid, worker in workers.items():
            is_primary = vid == vfo_id
            try:
                worker.set_audio_enabled(bool(on) and is_primary)
                muter = getattr(worker, "set_muted", None)
                if callable(muter):
                    muter(bool(muted) and is_primary)
            except Exception:
                pass
        # 更新控制面板频率/模式显示为主听 VFO 的参数
        v = mgr.get(vfo_id) if mgr is not None else None
        if v is not None:
            # 主听即"重建流水线时要复用的那个 VFO"，id 必须跟随，否则重建后
            # 声卡又回到旧的 VFO（用户新建/切换的主听丢失）。
            self._main_vfo_id = vfo_id
            try:
                self.control_panel.set_freq_fm(v.center_hz / 1e6)
                self._vfo_center_hz = float(v.center_hz)
                self._update_main_vfo_offset()
                self._schedule_tx_readout()
            except Exception:
                pass
        tag = "主听" if vfo_id in workers else "次听-未解调"
        self.statusBar().showMessage(
            f"主听切换 → {vfo_id}（{tag}）", MSG_NORMAL)

    def _on_vfo_removed(self, vfo_id: str):
        """频谱右键删除 VFO：清掉 worker 映射并切主听到剩余 VFO。"""
        workers = getattr(self, "_vfo_workers", {}) or {}
        workers.pop(vfo_id, None)
        # 被删的若是主听，_apply_primary_vfo 会切到 mgr.current（频谱已处理）
        if self._vfo_mgr is not None:
            cur = self._vfo_mgr.active_vfo_id
            if cur is not None:
                self._apply_primary_vfo(cur)
        self.statusBar().showMessage(f"已删除 VFO {vfo_id}", MSG_NORMAL)

    @Slot(object, float, object)
    def _on_pipeline_frame_ready(self, iq: np.ndarray, sr: float,
                                 pipeline=None):
        """FFT worker 算完一帧后跨线程回到 UI：只做轻量 repaint + tap。

        重活（窗×FFT×fftshift×dBFS×IIR）已在 FftWorker 线程完成，这里绝不做 FFT。
        """
        # Qt 信号可能在后端替换后才被 GUI 线程派发。旧管线的帧既不能重置
        # 新链路健康计数，也不能把旧设备 IQ 发布给当前频谱/ADS-B 消费者。
        if pipeline is not None and pipeline is not self._pipeline:
            return
        # 收到真实数据 = 链路恢复，清零掉线计数
        self._read_fail_signals = 0
        self._health_has_data = True
        # 频谱状态文字逐帧更新；重绘由频谱面板自己的 _plot._timer 统一驱动
        # （set_performance_mode 按性能档调间隔：eco 100ms/10fps、quality
        # 50ms/20fps），不逐帧 update()。此前这里另调 _ensure_repaint_timer
        # 起一个硬编码 33ms/30fps 的旁路定时器，与面板定时器并存且更快，两者
        # 都 connect _plot.update() → 有效重绘恒为 30fps，省电档的刷新让路在
        # live 接收（用户真机场景）完全失效（2026-11-10 repaint_lever_probe 实证）。
        # 旁路已移除：面板定时器是唯一重绘驱动，性能档刷新真生效。
        # 频谱状态挂钩（只对齐缩放滑杆 + 首帧补画）节流到 10 Hz：真 IQ 约
        # 146 帧/s，跨度只在外因（Ctrl+滚轮/捏合/换采样率）变化；重绘由频谱
        # 面板自己的定时器按性能档驱动，这里不再逐帧排重绘。
        now_hook = time.monotonic()
        if now_hook - getattr(self, "_spectrum_hook_t", -math.inf) >= 0.1:
            self._spectrum_hook_t = now_hook
            try:
                self.spectrum._refresh_status_labels()
            except Exception as e:  # noqa: BLE001 - 不能静默：留调试痕迹
                logger.debug("频谱状态挂钩失败（不影响数据通路）: %s", e)

        # IQ 总线：ReceivePipeline 路径**不走** SpectrumPanel.set_iq_data
        # （FFT worker 直接把谱线喂给 _plot），所以总线原先没有任何发布者，
        # 中栏 ADS-B 地图自订阅了却永远拿不到数据。这里才是每帧唯一稳定点。
        # 本槽由跨线程 signal 回到 GUI 线程，发布与下面的 UI tap 都安全。
        try:
            from desktop.iq_bus import get_iq_bus
            cf = float(getattr(self.spectrum.generator, "center_freq_hz", 0.0))
            get_iq_bus().publish(iq, sr, cf)
        except Exception:
            pass

        # ADS-B 列表面板（与地图不是同一个面板）：同样只认这一帧。
        # 原先只挂在从未 start() 的 _iq_poll_timer 路径里 → 永久空态。
        try:
            ap = getattr(self, "digital_adsb_panel", None)
            if (ap is not None and hasattr(ap, "feed_iq")
                    and getattr(self, "adsb_dock", None) is not None
                    and self.adsb_dock.isVisible()):
                ap.feed_iq(iq, sr)
        except Exception:
            pass

        # 星座图面板 tap：喂入复基带 IQ。
        # 三个门控缺一不可：
        #  1) idle（停止解调）不喂——否则星座点继续跳，用户会认定"解调没停"
        #     （2026-11-17 审计 §4 #6）；muted/listen 才喂，与"解调继续"一致；
        #  2) 面板不可见不喂——旧实现 146 帧/s 每帧 abs+percentile+tolist，
        #     即便停在别的页签也照烧 CPU（注释写"节流 ~10fps"，实际没实现）；
        #  3) 10 Hz 节流——星座图是观感，不需要每帧刷新。
        cp = getattr(self, "constellation_panel", None)
        if cp is not None and hasattr(cp, "feed_iq"):
            now_c = time.monotonic()
            if (getattr(self, "_listen_state", "idle") != "idle"
                    and cp.isVisible()
                    and now_c - getattr(self, "_constellation_t", -math.inf) >= 0.1):
                self._constellation_t = now_c
                try:
                    cp.feed_iq(iq)
                except Exception:
                    pass

        # VFO 面板列表刷新（节流：约每 10 帧）
        try:
            self._vfo_refresh_tick = getattr(self, "_vfo_refresh_tick", 0) + 1
            if self._vfo_refresh_tick >= 10:
                self._vfo_refresh_tick = 0
                self._refresh_vfo_panel()
        except Exception:
            pass

        # RSSI（节流 ~10Hz；S-meter 无需逐帧刷新）
        now = time.perf_counter()
        if now - getattr(self, '_rssi_last_t', 0.0) >= 0.1:
            self._rssi_last_t = now
            self._update_rssi_from_iq(iq)

        # 解调帧率（1 s 窗口）：把「停止解调」变成可读的数字。真 IQ 约 146 帧/s，
        # 这里只按时间窗取值，不增加逐帧开销。
        now_fps = time.monotonic()
        prev_fps = getattr(self, "_demod_fps_prev", None)
        if prev_fps is None:
            self._demod_fps_prev = (now_fps, self._demod_frames())
        elif now_fps - prev_fps[0] >= 1.0:
            cur_frames = self._demod_frames()
            fps = int(round((cur_frames - prev_fps[1]) / (now_fps - prev_fps[0])))
            self._demod_fps_prev = (now_fps, cur_frames)
            self._show_demod_fps(max(0, fps))

        # 节流：约每 10 帧（500ms）回读后端状态刷新底部状态栏 + status_panel
        self._backend_status_tick += 1
        if self._backend_status_tick >= 10:
            self._backend_status_tick = 0
            self._update_status_bar()
            try:
                sp = getattr(self, "status_panel", None)
                if sp is not None and hasattr(sp, "update_from_backend"):
                    sp.update_from_backend(self._active_sdr_backend)
            except Exception:
                pass

    def _record_write_chunk(self, iq: np.ndarray) -> None:
        """录制写一块：直写磁盘；写失败立即停录并报错（S7）。

        绝不退回内存缓冲：攒在 RAM 里的样本既不保证写得出去，又会让停止时
        的 samples/字节数与磁盘实际内容对不上。失败时已写部分原样保留。
        """
        if not self._recording:
            return
        fh = getattr(self, "_record_stream_fh", None)
        if fh is None:
            self._report_record_abort("录音流句柄丢失（本段未成功打开）")
            return
        try:
            # 用 write(bytes) 而不是 ndarray.tofile：后者只认真实 fd/文件名，
            # 写失败（磁盘满/句柄失效）要能被这一层捕获并收口。
            fh.write(np.asarray(iq, dtype=np.complex64).tobytes())
        except (OSError, ValueError) as exc:
            self._report_record_abort(f"写入录音文件失败: {exc}")
            return
        self._record_samples_total = \
            getattr(self, "_record_samples_total", 0) + int(len(iq))

    def _on_pipeline_record_iq(self, iq: np.ndarray,
                               generation: Optional[int] = None):
        """录制 tap：把绑定录音段代次的 IQ 副本交给当前文件段。

        ``_stop_iq_streams`` 的 stop/join 是异步的：旧 tap 可能在复制完成后
        才回调，而新采样率段已经打开。代次在复制前截取，此处只接受当前段；
        无代次参数保留给既有单参调用/测试。
        """
        if generation is not None and int(generation) != int(
                getattr(self, "_record_generation", 0)):
            return
        if self._recording and self._record_iq_buffer is not None:
            try:
                self._record_write_chunk(iq)
            except Exception as exc:  # noqa: BLE001 - 未预期异常也必须中止录音
                self._report_record_abort(f"录音写入异常: {exc}")

    def _retire_pipeline(self, pipe) -> None:
        """关停流水线并**延迟**释放其 QObject 宿主。

        ``ReceivePipeline.shutdown()`` 按设计是非阻塞的——它只置停止标志、
        唤醒阻塞点，join 交给 ``mbdsdr-pipeline-reap`` 后台线程。因此返回时
        reader / fft / demod 等 QThread 可能仍在 ``run()`` 里。

        此时若丢掉最后一个 Python 引用，宿主 QObject 会在 C++ 侧析构并连带
        删除子 QThread；运行中的线程再去访问它，就是 ``0xC0000005``
        （2026-11-20 group 1 实测崩溃点：``_stop_iq_streams`` 置 None 之后）。

        ``ReceivePipeline`` 自身还会在模块退役集合中保活，直到后台 join
        完成并由 GUI 线程解除引用。这里的窗口列表只保留少量已停止对象作为
        短期余量；**未确认停止的对象绝不因“最多两条”被淘汰**。
        """
        if pipe is None:
            return
        try:
            pipe.shutdown()
        except Exception as exc:  # noqa: BLE001 - 关停失败更要留引用
            logger.warning("流水线关停失败（保留引用避免悬空）: %s: %s",
                           type(exc).__name__, exc)
        self._retired_pipelines.append(pipe)

        def _safely_reaped(candidate) -> bool:
            try:
                reaper = getattr(candidate, "_reaper", None)
                if reaper is not None and reaper.is_alive():
                    return False
                alive = getattr(candidate, "alive_threads", None)
                if alive is not None and len(alive) > 0:
                    return False
                return True
            except RuntimeError:
                # C++ 对象已销毁：Python 列表残留不应阻止清理其它项。
                return True
            except Exception:
                return False

        # 从最早的对象开始淘汰已安全回收项，最近两条始终保留；仍有野线程
        # 的旧对象跳过，等下一次退役/断开时再检查。
        candidates = list(enumerate(self._retired_pipelines[:-2]))
        remove = set()
        for index, candidate in candidates:
            if _safely_reaped(candidate):
                remove.add(index)
        if remove:
            self._retired_pipelines = [
                p for i, p in enumerate(self._retired_pipelines)
                if i not in remove]

    def _stop_iq_streams(self):
        """断开时：停流水线全部线程 + 清 VfoManager 绑定 + 关声卡 + 停 IQ 轮询。

        干净关闭对标 SDR++ main.cpp stop()：先停生产者线程再关设备，
        确保不残留读线程 / 不占着 USB 棒。所有操作 try/except，绝不崩。
        """
        # 停 UI 线程 IQ 轮询定时器（流水线模式下未启动，但防御性停止）
        try:
            if self._iq_poll_timer is not None:
                self._iq_poll_timer.stop()
        except Exception:
            pass
        # 停流水线（reader + splitter + FFT/demod/record workers），join 回收
        # 同时停掉数据流健康轮询：没有流水线就没有"数据新鲜度"可判（S8）
        self._health_timer.stop()
        self._health_grace_until = 0.0
        self._health_has_data = False
        if self._pipeline is not None:
            self._retire_pipeline(self._pipeline)
            self._pipeline = None
        # 清 vfo_id → worker 映射
        self._vfo_workers = {}
        # 只解绑运行时 DSP，保留用户 VFO 目录（重建流水线时复用，不删用户自建项）
        if self._vfo_mgr is not None:
            for v in self._vfo_mgr.list_all():
                v.dsp_vfo = None
                v.output_stream = None
        self._vfo2_id = None
        self._vfo = None
        self._vfo_in_sr = 0.0
        # 关声卡
        if self._audio_player is not None:
            try:
                self._audio_player.stop()
            except Exception:
                pass
        # 路C 后端若自带 stop_audio()，一并调用（hasattr 守卫，缺失不崩）
        self._backend_audio_hook("stop_audio")

    def _active_read_samples(self, sub_name: str = "spectrum"):
        """防御性拿到 (read_fn, sample_rate)。无后端/无方法返 (None, None)。

        sub_name 指定 fan-out 命名订阅者（频谱/流水线各自独立游标，互不抢样）；
        后端不支持 fan-out 时回退到 read_samples。"""
        backend = self._active_sdr_backend
        if backend is None:
            return None, None
        # 已连接？
        try:
            st = backend.get_status()
            if st is not None and not getattr(st, "connected", True):
                return None, None
        except Exception:
            pass
        read = None
        if sub_name and hasattr(backend, "subscribe_iq"):
            try:
                sub = backend.subscribe_iq(sub_name)
                if sub is not None:
                    read = getattr(sub, "read", None)
            except Exception:
                read = None
        if not callable(read):
            read = getattr(backend, "read_samples", None)
        if not callable(read):
            return None, None
        try:
            sr = float(getattr(backend, "get_sample_rate",
                               lambda: float(DEFAULT_SAMPLE_RATE_HZ))())
        except Exception:
            sr = float(DEFAULT_SAMPLE_RATE_HZ)
        return read, sr

    def _poll_sdr_iq(self):
        """旧「GUI 线程直接读后端」轮询路径；当前默认链路是 ReceivePipeline。

        本定时器只 connect、不 start：真实 IQ 由 ``pipe.frame_ready`` 跨线程
        送到 :meth:`_on_pipeline_frame_ready`，那里才是 IQ 总线发布与 ADS-B
        列表 tap 的位置。保留本方法供无 pipeline 的旧后端/回放调试使用，
        **不要**在两条路径同时读同一后端（会互相抢环形缓冲）。
        """
        read, sr = self._active_read_samples()
        if read is None:
            return
        try:
            # 16384 样点：与 spectrum_widget FFT 16384 档位对齐；
            # RTL-SDR 后端已有环形缓冲（生产者线程持续读），消费者可一次读大块。
            iq = read(16384)
        except Exception:
            return
        if iq is None:
            return
        iq = np.asarray(iq, dtype=np.complex64)
        if iq.size < 64:
            return

        # (A) 喂频谱（真 FFT：Nuttall 窗 + 复 FFT + fftshift + dBFS + IIR）
        try:
            self.spectrum.set_iq_data(iq, sr)
        except Exception:
            pass

        # ADS-B 航路图面板：tap 同一块 IQ（1090MHz 时面板内部做前导码/PPM/CRC）。
        # 面板不可见时跳过解码，零开销；无数据时面板自显“等待 1090MHz 数据”。
        try:
            ap = getattr(self, "digital_adsb_panel", None)
            if (ap is not None and hasattr(ap, "feed_iq")
                    and getattr(self, "adsb_dock", None) is not None
                    and self.adsb_dock.isVisible()):
                ap.feed_iq(iq, sr)
        except Exception:
            pass

        # 其余 tap 一律由面板自身的可见性门控，主窗口不再额外分发。

        # 更新 RSSI 显示（从后端状态或 IQ 功率估计）
        self._update_rssi_from_iq(iq)

        # 节流：约每 10 帧（500ms）从后端回读一次状态刷新底部状态栏 + status_panel
        self._backend_status_tick += 1
        if self._backend_status_tick >= 10:
            self._backend_status_tick = 0
            self._update_status_bar()
            # Agent C 新增接口：从后端读取所有字段更新状态面板（hasattr 守卫）
            try:
                sp = getattr(self, "status_panel", None)
                if sp is not None and hasattr(sp, "update_from_backend"):
                    sp.update_from_backend(self._active_sdr_backend)
            except Exception:
                pass

        # (B) 录制中：流式直写磁盘（不再攒数组）
        if self._recording and self._record_iq_buffer is not None:
            try:
                self._record_write_chunk(iq.copy())
            except Exception:
                pass

        # (C) 音频：后端若已用 ReceiveChain 出声，不在 GUI 重复播放（避免双音频）；
        # 仅对不自带音频的后端走 GUI 鉴频声卡通路。
        _be = self._active_sdr_backend
        _be_audio = (_be is not None
                     and getattr(_be, "_audio_thread", None) is not None
                     and _be._audio_thread.is_alive())
        if not _be_audio:
            self._demod_and_play(iq, sr)

    def _compute_vfo_rssi_dbfs(self) -> Optional[float]:
        """从频谱 FFT 数据计算当前 VFO 带宽内的信号功率 (dBFS)。

        RSSI 真从 VFO 带宽内 FFT bin 功率求和：取 generator.spectrum（dBFS/bin）中
        [vfo_center - bw/2, vfo_center + bw/2] 对应的 bin 区间，逐 bin dBFS→线性功率
        求和→再转 dBFS，得到"当前 VFO 收听带宽内"的总功率。这不是全带宽平均，
        也不是峰值，而是 VFO 信道带宽内的积分功率。

        无 FFT 数据 / FFT 全 NaN / VFO 中心超出当前 FFT 带宽时返回 None，
        由调用方 _update_rssi_from_iq 回退到全带宽 IQ 平均功率。绝不造假值。
        """
        try:
            gen = getattr(self.spectrum, "generator", None)
            if gen is None:
                return None
            spec = getattr(gen, "spectrum", None)
            if spec is None or not isinstance(spec, np.ndarray) or spec.size == 0:
                return None
            # 全部 NaN = 无真实数据
            if np.all(np.isnan(spec)):
                return None
            num_bins = int(gen.num_bins)
            sr = float(gen.sample_rate_hz)
            cf = float(gen.center_freq_hz)
            if sr <= 0 or num_bins <= 0:
                return None
            # VFO 中心频率与带宽
            vfo_center = float(self._vfo_center_hz) if self._vfo_center_hz > 0 else cf
            bw = float(self._vfo_bw) if self._vfo_bw > 0 else 12_500.0
            # VFO 完全落在当前 FFT 带宽外？回退全带宽
            f_lo = cf - sr / 2.0
            f_hi = cf + sr / 2.0
            v_lo = vfo_center - bw / 2.0
            v_hi = vfo_center + bw / 2.0
            if v_hi < f_lo or v_lo > f_hi:
                return None
            # bin 索引：f = f_lo + i * (sr / num_bins)
            bin_width = sr / num_bins
            i_lo = int(max(0, (v_lo - f_lo) / bin_width))
            i_hi = int(min(num_bins - 1, (v_hi - f_lo) / bin_width))
            if i_hi < i_lo:
                return None
            band = spec[i_lo:i_hi + 1]
            band = band[~np.isnan(band)]
            if band.size == 0:
                return None
            # dBFS/bin → 线性功率求和 → dBFS（带内总功率）
            linear = np.power(10.0, band / 10.0)
            total_p = float(np.sum(linear))
            if total_p <= 0:
                return None
            return 10.0 * math.log10(total_p + 1e-12)
        except Exception:
            return None

    def _update_rssi_from_iq(self, iq: np.ndarray):
        """RSSI/信号强度：状态栏实时显示当前 VFO 处信号强度 dBFS。

        计算优先级：
          1. VFO 带宽内 FFT 功率（_compute_vfo_rssi_dbfs，最贴近"当前 VFO 处"）；
          2. 全带宽真 IQ 平均功率（np.mean(|iq|^2)，兜底）。
        两者均从真实 IQ / 真实 FFT 算出，绝不造假。
        写入 self._last_dbfs 供 _update_status_bar 复用；推送 S-meter。
        """
        dbfs = None
        # 优先：VFO 带宽内 FFT 功率
        try:
            dbfs = self._compute_vfo_rssi_dbfs()
        except Exception:
            dbfs = None
        # 兜底：全带宽真 IQ 平均功率
        if dbfs is None:
            try:
                p = float(np.mean(np.abs(iq) ** 2))
                dbfs = 10.0 * math.log10(p + 1e-12)
            except Exception:
                return
        try:
            self._last_dbfs = float(dbfs)
            # 读数要「稳」：SDR++ / SDR# 的电平表都是平滑后的值。这里做
            # 0.85/0.15 指数平滑，并把文字刷新限到 5 Hz——原先每帧（20fps）
            # 改一次数字，看起来就是一直乱跳（用户 2026-11-10 实指）。
            prev = getattr(self, "_dbfs_ema", None)
            ema = (float(dbfs) if prev is None
                   else 0.85 * float(prev) + 0.15 * float(dbfs))
            self._dbfs_ema = ema
            now_mono = time.monotonic()
            if now_mono - getattr(self, "_dbfs_label_ts", 0.0) >= 0.2:
                self._dbfs_label_ts = now_mono
                txt = f"RSSI: {ema:.1f} dBFS"
                self.rssi_label.setText(txt)
                self.status_rssi.setText(f"信号: {ema:.1f} dBFS")
            # 推送 S-meter（hasattr 守卫）
            try:
                cp = getattr(self, "control_panel", None)
                if cp is not None and hasattr(cp, "update_signal_level"):
                    cp.update_signal_level(ema)
            except Exception:
                pass
            try:
                sp = getattr(self, "status_panel", None)
                if sp is not None and hasattr(sp, "update_signal_level"):
                    sp.update_signal_level(dbfs)
            except Exception:
                pass
        except Exception:
            pass

    def _ensure_vfo(self, in_sr: float) -> bool:
        """懒加载创建/重建 VFO。成功返回 True；VFO 不可用返回 False（走回退路径）。"""
        if in_sr <= 0:
            return False
        if self._vfo is not None and abs(self._vfo_in_sr - in_sr) < 1.0:
            return True  # 已有且采样率一致
        try:
            from mbdsdr_ai.dsp import VFO
            self._vfo = VFO(
                in_samplerate=float(in_sr),
                out_samplerate=self._vfo_out_sr,
                bandwidth=self._vfo_bw,
                offset=0.0,  # RTL-SDR 零中频：VFO 中心 = 中心频率
            )
            self._vfo_in_sr = float(in_sr)
            return True
        except Exception:
            self._vfo = None
            self._vfo_in_sr = 0.0
            return False

    def _demod_and_play(self, iq: np.ndarray, sr: float):
        """按当前解调模式真正解调 → 静噪门控 → 写声卡。

        接收链对标 SDR++/gqrx：
          - VFO 路径（路径 A）：先 VFO 信道变频+重采样+低通（repos/sdrpp/core/src/dsp/
            channel/rx_vfo.h:89），VFO 输出已是 48k complex IQ，再按模式解调，结果直接写
            48k 声卡，不再重采样。
          - WFM 广播例外：最大频偏 75kHz，需 ≥200kHz 带宽，VFO bw=12k 太窄，故跳过 VFO，
            直接对全带宽 IQ 跑 wfm_broadcast_demod（内部已鉴频→重采样到48k→去加重→低通→归一化，
            对标 repos/sdrpp/core/src/module_demod/analog_module.cpp 的 WFM 链）。
          - 回退路径（路径 B）：VFO 不可用时对原始全带宽 IQ 按模式解调，再用
            dsp.audio_to_playback 按模式音频带宽低通 + 抗混叠重采样到 48k。
        无 AudioPlayer / 无设备 / 被静噪门住 / RAW/DIG 模式时全部安全 no-op。
        """
        player = self._audio_player
        if player is None or not getattr(player, "available", False):
            return
        if iq.size < 16:
            return

        # 1) 读取当前解调模式：优先 UI 共享配置 _demod_cfg.mode（用户在控制面板选的模式，
        #    回放期间后端可能仍连着，但回放应按用户选的模式解调，而不是后端 status 里的
        #    硬件解调模式）；回退到 backend.status.demod_mode；再回退到 FM。绝不崩。
        try:
            mode = None
            if self._demod_cfg is not None:
                m = getattr(self._demod_cfg, "mode", None)
                if m:
                    mode = str(m).upper()
            if not mode:
                be = self._active_sdr_backend
                if be is not None and getattr(be, "status", None) is not None:
                    m = getattr(be.status, "demod_mode", None)
                    if m:
                        mode = str(m).upper()
            if not mode:
                mode = "FM"
        except Exception:
            mode = "FM"
        # 调试/测试断言用：记录本次实际使用的解调模式
        self._last_demod_mode = mode

        # RAW/DIG：数字模式不解调，不输出音频
        if mode in ("RAW", "DIG"):
            return

        from mbdsdr_ai import dsp as _dsp

        def _emit(audio_in) -> None:
            """统一出口：解调后先过后处理，再按「相对噪声基线的余量」门控写声卡。

            滑杆值是余量刻度（-50 ≈ 6 dB），旧代码拿 IQ 绝对 dBFS 与它比较，
            会把 -40 dBFS 的噪声判成信号。静噪状态只由音频存在度决定。
            """
            if audio_in is None or len(audio_in) == 0:
                return
            processed = self._tap_demod_audio(audio_in)
            opened = self._replay_squelch_gate(processed, mode)
            muted = (self._replay_timer is not None and self._listen_state != "listen")
            player.set_muted(not opened or muted)
            if opened and not muted:
                player.write(processed)

        # 2) WFM 广播特殊处理：跳过 VFO，直接对原始全带宽 IQ 鉴频（内部已重采样到 48k）
        if mode == "WFM":
            # 有状态接收器：回放与实时链路共用同一份 DSP 语义。
            # 旧的 wfm_broadcast_demod 对每块 IQ 独立归一化到 0.95，
            # 静音/弱信号块的噪声被拉满 —— 回放同样会"大多过载"。
            try:
                rx = getattr(self, "_replay_wfm_rx", None)
                if rx is None or abs(float(getattr(rx, "sr", 0)) - float(sr)) > 1:
                    rx = _dsp.WFMReceiver(sample_rate=sr, audio_sr=48000)
                    self._replay_wfm_rx = rx
                audio = rx.process(iq)
                _emit(audio)
            except Exception:
                pass
            return

        # ---- 路径 A：VFO 信道滤波后按模式解调（VFO 输出已是 48k complex IQ，直接写声卡）----
        vfo_ok = False
        try:
            if self._ensure_vfo(sr):
                vfo_out = self._vfo.process(iq)
                if vfo_out is not None and len(vfo_out) > 16:
                    audio = self._demod_at_48k(_dsp, mode, vfo_out)
                    if audio is not None and audio.size > 0:
                        _emit(audio)
                        vfo_ok = True
        except Exception:
            vfo_ok = False

        if vfo_ok:
            return

        # ---- 路径 B（回退）：直接对全带宽 IQ 按模式解调 + audio_to_playback 重采样到 48k ----
        try:
            audio = self._demod_at_native_sr(_dsp, mode, iq, sr)
            if audio is None or audio.size == 0:
                return
            _emit(audio)
        except Exception:
            pass

    def _replay_squelch_gate(self, audio: np.ndarray, mode: str) -> bool:
        """回放静噪判定：与实时同口径（相对该模式噪声基线的余量）。

        回放不经过 ReceivePipeline 的 DemodWorker，这里自建一个
        ``BaselineSquelch``；滑杆值由 ``margin_threshold_db()`` 归一化，
        绝不再拿 IQ 绝对 dBFS 与滑杆刻度直接比较。
        """
        if audio is None or len(audio) == 0:
            return False
        sq = getattr(self, "_replay_squelch", None)
        if sq is None:
            from mbdsdr_ai.squelch import BaselineSquelch
            sq = BaselineSquelch(squelch_db=self._squelch_db, mode=mode,
                                 sample_rate=48000.0)
            self._replay_squelch = sq
        else:
            sq.set_mode(mode)
            sq.set_threshold(self._squelch_db)
        return bool(sq.update(audio))

    def _tap_demod_audio(self, audio: np.ndarray) -> np.ndarray:
        """解调后音频的统一后处理 / 分发：ANR 降噪 → tap 给 APRS / 卫星云图面板。

        所有分支 try/except，绝不因 tap 失败影响声卡输出：
          * 先把本块音频存为 ``self._last_demod_audio``，供「采样噪声底」按钮学习；
          * ANR 开启时用 ``anr_panel.anr`` 谱减降噪（失败旁路原音频），节流回贴 SNR 改善；
          * APRS 包 dock 可见时喂 48k 音频做 AFSK 解码（不可见零开销）；
          * 卫星云图 dock 可见时喂 48k 音频做 APT 累积（面板内部点「开始解码」后才累积）。
        返回（可能被 ANR 处理过的）音频，供 ``player.write``。
        """
        if audio is None or len(audio) == 0:
            return audio
        # 存最近一块音频，供「采样噪声底」按钮在无信号段学习
        try:
            self._last_demod_audio = np.asarray(audio, dtype=np.float32)
        except Exception:
            self._last_demod_audio = audio

        out = audio
        # 1) ANR 谱减降噪（开启才处理；失败旁路原音频）
        try:
            if getattr(self, "_anr_enabled", False):
                anr_p = getattr(self, "anr_panel", None)
                anr = getattr(anr_p, "anr", None) if anr_p is not None else None
                if anr is not None and getattr(anr, "enabled", False):
                    processed = anr.process(audio)
                    if processed is not None and len(processed) == len(audio):
                        # 节流回贴 SNR 改善（~2Hz，按 50ms/帧 ≈ 40 帧一次）
                        self._anr_snr_tick = getattr(self, "_anr_snr_tick", 0) + 1
                        if self._anr_snr_tick >= 40:
                            self._anr_snr_tick = 0
                            try:
                                db = anr.snr_improvement_db(audio, processed)
                                anr_p.set_snr_improvement(db)
                            except Exception:
                                pass
                        out = processed
        except Exception:
            out = audio

        # 2) APRS 包面板 tap（dock 可见才喂，避免不可见时白跑解码）
        try:
            ap = getattr(self, "digital_aprs_panel", None)
            if (ap is not None and hasattr(ap, "feed_audio")
                    and getattr(self, "aprs_dock", None) is not None
                    and self.aprs_dock.isVisible()):
                ap.feed_audio(out, 48000)
        except Exception:
            pass

        # 3) 卫星云图面板 tap：用户显式开始解码后就持续喂，即使切到别的
        #    页签/进入星象仪形态也不能悄悄断掉音频（任务开始即视为需要）。
        try:
            sp = getattr(self, "digital_sat_image_panel", None)
            if (sp is not None and hasattr(sp, "feed_audio")
                    and getattr(sp, "_running", False)):
                sp.feed_audio(out, 48000)
        except Exception:
            pass

        return out

    @staticmethod
    def _demod_at_48k(dsp, mode: str, vfo_out: np.ndarray) -> np.ndarray:
        """VFO 输出已是 48k complex IQ，按模式解调后直接可写声卡（不再重采样）。

        模式→函数映射已收口到 mode_registry：DemodMode.demod_func / demod_kwargs
        逐模式声明（NFM 频偏 5k / FM 75k / AM 包络 / USB/LSB Weaver / CW 700Hz）。
        WFM 在调用方已特殊处理并 return，不会走到这里。
        """
        desc = get_mode(mode)
        if desc is not None and desc.outputs_audio:
            result = demodulate(mode, vfo_out, sample_rate=48000)
            if result is not None:
                return result
        # 兜底（RAW/DIG/未知模式不应走到这里）
        return dsp.fm_demod(vfo_out, deviation=75000.0, sample_rate=48000)

    @staticmethod
    def _demod_at_native_sr(dsp, mode: str, iq: np.ndarray, sr: float) -> np.ndarray:
        """回退路径：对原始全带宽 IQ（采样率 sr）按模式解调，再按模式音频带宽重采样到 48k。

        音频截止 cutoff_hz 与模式→函数映射均来自 mode_registry（DemodMode）：
          WFM=15000, NFM=3000, FM=15000, AM=4000, USB=3000, LSB=3000, CW=1000
        """
        cutoff = audio_cutoff(mode)
        audio = demodulate(mode, iq, sample_rate=sr)
        if audio is None:
            audio = dsp.fm_demod(iq, deviation=75000.0, sample_rate=sr)
        return dsp.audio_to_playback(audio, in_sr=sr, cutoff_hz=cutoff, out_sr=48000)

    # ------------------------------------------------------------------
    # (B) baseband 录制状态机
    # ------------------------------------------------------------------

    def _apply_recording(self, on: bool):
        """统一录制状态切换（幂等）。on=True 开始，on=False 停止并存盘。"""
        if on == self._recording:
            self._sync_right_strip_record()
            return
        if on:
            self._start_recording()
        else:
            self._stop_recording()
        # 开始/停止的所有出口（含内部中止）都经过这里，窄条录音键一次对齐。
        self._sync_right_strip_record()

    def _open_record_segment(self, path: str, sr: float, center_hz: float,
                             start_time: str, index: int) -> bool:
        """打开一个录制文件段（每段速率恒定），初始化该段计数。

        打不开就**不录**（S7）：绝不退回内存缓冲——内存里的样本不是落盘
        数据，停止时再写出去会让用户以为整场都录在盘上。返回是否成功；
        失败时已经 ``_report_record_abort`` 报错并停止录音。
        """
        self._record_file_path = path
        self._record_segment_index = int(index)
        self._record_segment_start_time = start_time or ""
        self._record_iq_buffer = []
        self._record_sr = float(sr)
        self._record_center_hz = float(center_hz)
        self._record_samples_total = 0
        self._record_freq_changes = []
        self._record_stream_fh = None
        try:
            self._record_stream_fh = open(path, "wb")
        except OSError as exc:
            self._report_record_abort(f"录音文件打不开（{path}）: {exc}")
            return False
        # 只有成功开段才进入新代次；失败路径由 _report_record_abort 收尾旧段。
        self._record_generation = int(getattr(self, "_record_generation", 0)) + 1
        return True

    def _report_record_abort(self, reason: str) -> None:
        """写盘失败/文件打不开的统一收口：报错 + 停止录音 + 保留已写部分（S7）。

        sidecar 只按**已成功写入**的样本数收尾（其 samples 就是磁盘上真实的
        样本数），并显式记 ``complete=false`` + ``aborted_reason``：中止的
        半成品绝不能再长得像一个完整录音。零样本时不生成文件，也不拿
        「文件 xxx」这种措辞暗示盘上有东西。
        """
        n = int(getattr(self, "_record_samples_total", 0))
        written = n * 8
        path = self._record_file_path or ""
        logger.error("录音中止：%s（已写 %d 字节 → %s）", reason, written, path)
        if n <= 0:
            detail = f"{reason}（已写 0 字节，未落盘任何样本，未生成文件）"
        else:
            detail = (f"{reason}（录音已中止，文件不完整：已写 {written} 字节"
                      f"{('，文件 ' + os.path.basename(path)) if path else ''}）")
        self._stop_recording(error=detail, aborted_reason=reason)

    @staticmethod
    def _is_same_record_tick(last, segment_index: int, start_sample: int) -> bool:
        """同一段、同一样本位 = 同一拍（两次调谐之间没写进任何样本）。

        单列成方法是为了让反证用例能把它打桩成恒 False，断言「关掉去重就会
        重复写两条」；正证用例则走真实实现。
        """
        return (last is not None
                and int(last.get("segment_index", -1)) == segment_index
                and int(last.get("start_sample", -1)) == start_sample)

    def _note_record_center_change(self, target_hz) -> None:
        """把一次**已确认下发成功**的调谐记进当前录音段（P0-09）。

        只认 ``backend.get_frequency()`` 的读回值：``set_frequency`` 的入参是
        「请求」，设备可能钳位/忽略，拿它写 sidecar 就是记一个没生效的数。
        ``target_hz`` 一并留档，便于区分「要到了但设备没跟」（差 >1 Hz 单独
        warning，且按读回值记账）与「根本没要到」（下发失败，调用方不进来）。

        不在录音中 / 本段流未建立时不记——没有样本可对应，不造空事件。
        读回失败必须留 warning 并跳过，绝不静默写一个猜的值。
        """
        if not getattr(self, "_recording", False):
            return
        if getattr(self, "_record_stream_fh", None) is None:
            return
        backend = getattr(self, "_active_sdr_backend", None)
        try:
            actual = float(backend.get_frequency())
        except Exception as e:  # noqa: BLE001 - 读回失败要留证并跳过
            logger.warning("读取调谐后中心频率失败（本次不记入录音变更表）: %s: %s",
                           type(e).__name__, e)
            return
        if target_hz is None:
            _warn_throttled(
                "p009-tune-target-missing",
                "调谐收口未收到 target_hz，只能按读回值记账；"
                "请给该调谐调用点补 target_hz=")
            target = actual
        else:
            try:
                target = float(target_hz)
            except (TypeError, ValueError):
                logger.warning("调谐请求值无效（%r），按读回值记账", target_hz)
                target = actual
        if abs(target - actual) > 1.0:
            logger.warning(
                "调谐未跟上：请求 %.3f MHz，设备读回 %.3f MHz（差 %+.0f Hz）；"
                "录音按读回值记账",
                target / 1e6, actual / 1e6, actual - target)
        previous = float(getattr(self, "_record_center_hz", 0.0))
        if abs(actual - previous) <= 1.0:
            return
        start_sample = int(getattr(self, "_record_samples_total", 0))
        segment_index = int(getattr(self, "_record_segment_index", 1))
        changes = getattr(self, "_record_freq_changes", None)
        if changes is None:
            changes = []
            self._record_freq_changes = changes
        last = changes[-1] if changes else None
        # 「一拍一记」：同一段内样本位相同 = 两次调谐之间没写进任何样本，
        # 只有最后一次真正作用于录音。按 (segment_index, start_sample) 去重，
        # 保留净变化（原 from → 最后一次 to）；不按墙钟时间窗——墙钟受调度
        # 抖动影响，且对不上回放时间轴。净变化为 0 时整条删掉。
        same_tick = self._is_same_record_tick(last, segment_index, start_sample)
        if same_tick:
            if abs(float(last["from_hz"]) - actual) <= 1.0:
                changes.pop()
            else:
                last["to_hz"] = actual
                last["target_hz"] = target
                last["actual_hz"] = actual
                last["at_time"] = datetime.now().isoformat(timespec="seconds")
            self._record_center_hz = actual
            return
        changes.append({
            "segment_index": segment_index,
            "start_sample": start_sample,
            "at_time": datetime.now().isoformat(timespec="seconds"),
            "from_hz": previous,
            "to_hz": actual,
            "target_hz": target,
            "actual_hz": actual,
        })
        self._record_center_hz = actual

    def _record_segment_meta(self, aborted_reason: Optional[str] = None) -> dict:
        """当前段的 sidecar 元数据（速率/样本/时长严格自洽）。

        ``aborted_reason`` 非空表示这一段是写盘中止的半成品：sidecar 必须
        显式记 ``complete=false`` 与原因，回放端据此提示「文件不完整」。
        正常停止写 ``complete=true``，老读取端忽略新字段也不受影响。
        """
        n = int(getattr(self, "_record_samples_total", 0))
        secs = (n / self._record_sr) if self._record_sr else 0.0
        meta = {
            "sample_rate": float(self._record_sr),
            "center_freq_hz": float(self._record_center_hz),
            "start_time": (self._record_segment_start_time
                           or self._record_start_time),
            "samples": n,
            "duration_s": round(secs, 3),
            "gain_db": self._record_gain_db,
            "device": self._record_device,
            "driver": self._record_driver,
            "format": "cf32",
            "segment_index": int(self._record_segment_index),
            "session_path": self._record_session_path or self._record_file_path,
            "complete": not bool(aborted_reason),
            "note": "MBDSDR baseband recording (float32 interleaved I/Q, streamed)",
        }
        if aborted_reason:
            meta["aborted_reason"] = str(aborted_reason)
        # 只在真的变过频时才出现该字段：不留一个恒为 null 的「假功能」。
        changes = list(getattr(self, "_record_freq_changes", []) or [])
        if changes:
            meta["center_freq_changes"] = changes
        return meta

    def _finalize_record_segment(
            self, aborted_reason: Optional[str] = None
    ) -> Optional[dict]:
        """收尾当前段：关流 + 写 sidecar；零样本段删除不留空文件。

        ``aborted_reason`` 非空 = 写盘中止：sidecar 记 ``complete=false``，
        样本数以**磁盘实际内容**为准（写失败可能留下「计数之外」的尾部
        字节），并截掉不足一个样本的残字节，保证 sidecar 与文件严格自洽。
        返回段信息（写入 ``_record_segments``）；无数据可落盘时返回 None。
        """
        # 先作废本段，再关流/写 sidecar。RecordTap 可能已复制但尚未回调，
        # 异步 join 不能保证它先结束；代次递增后这种旧块会被入口拒绝。
        self._record_generation = int(getattr(self, "_record_generation", 0)) + 1
        path = self._record_file_path
        n = int(getattr(self, "_record_samples_total", 0))
        fh = getattr(self, "_record_stream_fh", None)
        self._record_stream_fh = None
        info = None
        if fh is not None:
            try:
                fh.close()
            except Exception as e:
                logger.warning("关闭录制流失败: %s", e)
            if n > 0:
                n = self._reconcile_record_file_samples(path, n)
            if n <= 0:
                # 改率发生在任何样本之前：删掉空壳，段序号也不占位
                try:
                    os.remove(path)
                except OSError:
                    pass
            else:
                info = None
                try:
                    from mbdsdr_ai.baseband_io import write_sidecar
                    meta = self._record_segment_meta(aborted_reason)
                    sidecar = write_sidecar(path, meta)
                    info = {"path": path, "samples": n,
                            "sample_rate": float(self._record_sr),
                            "duration_s": meta["duration_s"],
                            "start_time": meta["start_time"],
                            "segment_index": meta["segment_index"],
                            "size_bytes": n * 8, "sidecar": sidecar,
                            "complete": meta["complete"],
                            "aborted_reason": meta.get("aborted_reason", "")}
                except Exception as e:
                    logger.warning("录制 sidecar 写盘失败: %s", e)
                    self.statusBar().showMessage(
                        f"录制 sidecar 写盘失败: {e}", MSG_NORMAL)
                    info = {"path": path, "samples": n,
                            "sample_rate": float(self._record_sr),
                            "duration_s": round(n / (self._record_sr or 1), 3),
                            "start_time": self._record_segment_start_time,
                            "segment_index": int(self._record_segment_index),
                            "size_bytes": n * 8, "sidecar": None,
                            "complete": not bool(aborted_reason),
                            "aborted_reason": str(aborted_reason or ""),
                            "sidecar_error": str(e)}
        else:
            # 流从未成功打开（S7）：没有落盘数据可记，不得拿内存缓冲冒充存盘
            info = None
        self._record_iq_buffer = []
        if info is not None:
            self._record_segments.append(info)
        return info

    def _reconcile_record_file_samples(self, path: str, counted: int) -> int:
        """把「已计数样本」对齐到磁盘实际内容；截掉不足一个样本的残字节。

        写失败时 ``write`` 可能已落了一部分字节而计数没加：以磁盘为准
        才不会让 sidecar 少报（回放读出计数之外的尾巴）或多报。cf32 固定
        8 字节/样本，残字节无法组成样本，必须截掉——否则文件看起来比
        sidecar 更完整。
        """
        try:
            on_disk = int(os.path.getsize(path))
        except OSError as e:
            logger.warning("录音收尾读取文件大小失败（按计数 %d 样本收尾）: %s",
                           counted, e)
            return counted
        disk_n = on_disk // 8
        if on_disk % 8:
            logger.warning("录音文件尾部有 %d 字节不足一个样本，已截掉（%s）",
                           on_disk % 8, os.path.basename(path))
            try:
                os.truncate(path, disk_n * 8)
            except OSError as e:
                logger.warning("截掉录音尾部残字节失败: %s", e)
        if disk_n != counted:
            logger.warning("录音样本计数与磁盘不一致：计数 %d，磁盘 %d；按磁盘收尾",
                           counted, disk_n)
        self._record_samples_total = disk_n
        return disk_n

    def _confirm_record_dir_safe(self) -> bool:
        """录音目录在程序目录内时，首次录音前必须让用户明确确认。

        便携包按「删目录即卸载」分发：目录在程序根内，删/升级程序目录会把
        录音一起删掉。未确认就弹窗，默认按钮是「改用用户目录并录音」；选
        「仍用当前目录」会把 record_dir_inside_program_ack 置真，不再追问。
        返回 False = 用户取消，调用方必须复位录音按钮。
        """
        directory = self.settings.record_dir
        acked = bool(self.settings.get("record_dir_inside_program_ack", False))
        if not record_dir_needs_confirmation(directory, acked):
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("录音会随程序目录一起删除")
        box.setText(
            "当前录音目录在程序目录内：\n"
            f"{directory}\n\n"
            "删除或升级程序目录（便携包「删目录即卸载」）会把这里的录音"
            "一起删掉。\n"
            f"推荐改用用户目录：\n{default_record_dir()}")
        use_user = box.addButton("改用用户目录并录音", QMessageBox.AcceptRole)
        keep = box.addButton("仍用当前目录", QMessageBox.DestructiveRole)
        box.setDefaultButton(use_user)
        box.exec()
        if box.clickedButton() is use_user:
            self.settings.set("record_dir", "")
            self.settings.flush()
            self.statusBar().showMessage(
                f"录音目录已改为 {self.settings.record_dir}", MSG_NORMAL)
            return True
        if box.clickedButton() is keep:
            self.settings.set("record_dir_inside_program_ack", True)
            self.settings.flush()
            return True
        return False

    def _review_record_product(self, path: str) -> None:
        """录音组的显式回看意图，不复用导航按钮的停播/取消语义。"""
        if self._recording:
            self.statusBar().showMessage("仍在录音，请先停止录音再回看；录音未受影响", MSG_IMPORTANT)
            return
        if self._replay_timer is not None or self._replay_load_thread is not None:
            self.statusBar().showMessage(
                "正在回放或读取录音，请先停止回放或取消读取再回看；当前操作未受影响", MSG_IMPORTANT)
            return
        if not self.control_panel.record_product_available(path):
            self.statusBar().showMessage("回看文件或录音元数据已不可用，请检查原路径", MSG_IMPORTANT)
            self.control_panel._sync_record_product()
            return
        # 与普通回放一致的停波安全门，必须在任何载入之前执行。
        self._stop_tx("回放开始", wait=True)
        if path.lower().endswith(".observation.json"):
            # blocker 原样交给既有入口展示，绝不自动退到 IQ。
            self._open_observation_archive(path)
        elif path.lower().endswith(".iq"):
            self._clear_replay_plan_view()
            self._start_replay_load(path)

    def _snapshot_recording_context(self) -> dict:
        """只读起录上下文；桌面天空/来源一致才认站址，不触发定位或授时。"""
        started_at = datetime.now().astimezone().isoformat()
        try:
            from mbdsdr_ai.runtime_sources import get_runtime_sources
            snapshot = deepcopy(get_runtime_sources().snapshot())
        except Exception as exc:
            snapshot = {"time": {}, "gnss": {},
                        "snapshot_error": f"运行时快照不可用：{exc}"}
        snapshot["recording_started_at"] = started_at
        site = {"source": "none", "lat_deg": None, "lon_deg": None,
                "alt_m": None, "reason": "起录时没有可核实的桌面站址"}
        snapshot["site"] = site  # shared 可能绑定 controller，不是桌面手动站址。
        try:
            observer = deepcopy(self.sky_view.get_observer())
            source = str(self._observer_source or "").lower()
            if source == "preview":
                site["reason"] = "起录时为示例天空（preview），不是实际站址"
                return snapshot
            if source not in ("user", "config", "place", "manual", "gnss"):
                return snapshot
            if not isinstance(observer, dict):
                site["reason"] = "起录时天空没有观测站坐标"
                return snapshot
            lat, lon = float(observer["lat"]), float(observer["lon"])
            main_lat, main_lon = float(self._observer_lat), float(self._observer_lon)
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError("天空站址坐标无效")
            if not (math.isclose(lat, main_lat, rel_tol=0, abs_tol=1e-7)
                    and math.isclose(lon, main_lon, rel_tol=0, abs_tol=1e-7)):
                site["reason"] = "起录时主窗来源坐标与天空站址冲突"
                return snapshot
            gnss = snapshot.get("gnss") or {}
            has_fix = gnss.get("connected") is True and gnss.get("fix") is True
            if source == "gnss" and not has_fix:
                site["reason"] = "起录时 GNSS 没有已发布的有效连接/定位状态"
                return snapshot
            # 只有「站址来源就是 GNSS」时才要求它与快照里的 fix 对得上。
            # config/place/manual 是用户显式站址（优先级高于 GNSS 实时 fix）；
            # GNSS 在另一处有定位只说明接收机位置不同，不能据此判档案无站址。
            if source == "gnss" and has_fix:
                if not (math.isclose(lat, float(gnss.get("lat_deg")), rel_tol=0, abs_tol=1e-7)
                        and math.isclose(lon, float(gnss.get("lon_deg")), rel_tol=0, abs_tol=1e-7)):
                    site["reason"] = "起录时 GNSS 定位与桌面站址冲突，未猜测来源"
                    return snapshot
            if source != "gnss" and has_fix:
                try:
                    if not (math.isclose(lat, float(gnss.get("lat_deg")), rel_tol=0, abs_tol=1e-7)
                            and math.isclose(lon, float(gnss.get("lon_deg")), rel_tol=0, abs_tol=1e-7)):
                        notes = snapshot.setdefault("recording_notes", [])
                        notes.append(
                            "GNSS 实时定位与用户配置站址不同；站址按配置值记录，"
                            "GNSS 位置未用于站址。")
                except (TypeError, ValueError):
                    pass
            alt = observer.get("alt_m")
            if observer.get("alt_assumed") or alt is None:
                alt = None
            else:
                alt = float(alt)
                if not math.isfinite(alt):
                    alt = None
            site.update(source="gnss" if source == "gnss" else "manual",
                        lat_deg=lat, lon_deg=lon, alt_m=alt,
                        reason="站址来自起录时桌面天空与主窗来源核对；未主动定位/授时")
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            site["reason"] = f"起录站址不可核实：{exc}"
        return snapshot

    def _fail_recording_start(self, reason: str, outcome: str = "failed") -> None:
        """Reset both record buttons after a start was rejected pre-file."""
        self._recording = False
        self._record_guard = True
        try:
            self.record_btn.setChecked(False)
            self.control_panel.record_button.setChecked(False)
        finally:
            self._record_guard = False
        try:
            self.control_panel.set_record_outcome(outcome, reason)
        except Exception:
            pass

    def _start_recording(self):
        """开始录制：检查后端 → 建文件名 → 清 buffer → 状态栏提示。
        无 SDR 后端时弹提示且不造假文件（按钮会被调用方弹回）。"""
        self.control_panel.set_record_products()
        self._record_context = None
        self._record_export_result = {"archives": [], "errors": []}
        # 半开态防御：前序会话/异步回调可能留下「_recording 为真但流句柄
        # 没建立」的残骸。此时任何一帧 IQ 都会被 _record_write_chunk 判成
        # 「句柄丢失」并中止录音，把这次新会话一起带崩（2026-11-09 全量
        # 固定顺序下 test_start_recording_stops_replay_first 因此读到 False，
        # 单跑/整文件跑都复现不了）。句柄为空就不算一段真实录音，先归零。
        if self._recording and getattr(self, "_record_stream_fh", None) is None:
            self._recording = False
            self._record_iq_buffer = None
        # 回放与录音互斥：回放中按录音＝先停回放再录，语义确定且用户可见。
        # 这里只报「已停止回放」：能否真正开始录音取决于后面的确认/目录检查，
        # 提前写「开始录音」会在取消路径留下一个从未发生的完成态。
        if self._replay_timer is not None:
            self._stop_replay()
            self.statusBar().showMessage("已停止回放", MSG_IMPORTANT)
        backend = self._active_sdr_backend
        if backend is None or not callable(getattr(backend, "read_samples", None)):
            QMessageBox.warning(
                self, "无法录音",
                "未连接 SDR，无法录制 baseband。\n请先连接真实 SDR 设备。")
            # 复位状态/按钮
            self._recording = False
            self._record_guard = True
            try:
                self.record_btn.setChecked(False)
                self.control_panel.record_button.setChecked(False)
            finally:
                self._record_guard = False
            try:
                self.control_panel.set_record_outcome("failed", "未连接 SDR")
            except Exception:
                pass
            return

        try:
            sr = float(backend.get_sample_rate())
        except Exception as exc:
            sr = 0.0
            rate_error = f"{type(exc).__name__}: {exc}"
        else:
            rate_error = ""
        if not math.isfinite(sr) or sr <= 0:
            detail = rate_error or f"后端返回值 {sr!r}"
            reason = (
                "无法读取 SDR 的有效采样率，已拒绝开始录制。\n"
                "为避免在 sidecar 中写入猜测速率，未创建录音文件。\n"
                f"原因：{detail}")
            logger.error("recording rejected: invalid backend sample rate: %s",
                         detail)
            self._show_error_dialog(QMessageBox.Warning, "无法录音：采样率未知", reason)
            self._fail_recording_start("采样率未知，未创建录音文件")
            return
        try:
            center_hz = float(backend.get_frequency())
        except Exception as exc:
            center_hz = float("nan")
            freq_error = f"{type(exc).__name__}: {exc}"
        else:
            freq_error = ""
        if not math.isfinite(center_hz) or center_hz < 0:
            detail = freq_error or f"后端返回值 {center_hz!r}"
            reason = (
                "无法读取 SDR 的有效中心频率，已拒绝开始录制。\n"
                "为避免把未知频率写成 0 Hz，未创建录音文件。\n"
                f"原因：{detail}")
            logger.error("recording rejected: invalid backend frequency: %s",
                         detail)
            self._show_error_dialog(QMessageBox.Warning, "无法录音：中心频率未知", reason)
            self._fail_recording_start("中心频率未知，未创建录音文件")
            return

        # sidecar 元数据：从真实后端捕获射频增益 / 设备名 / 驱动
        try:
            self._record_gain_db = float(getattr(backend.status, "gain_db", 0.0))
        except Exception:
            self._record_gain_db = 0.0
        _dev_obj = getattr(backend, "device", None)
        self._record_device = str(
            getattr(_dev_obj, "name", "") or backend.__class__.__name__)
        self._record_driver = backend.__class__.__name__

        # 「删目录即卸载」保护：录音目录落在程序目录内且从未确认过时先弹窗，
        # 默认按钮是改到用户目录。用户取消则整体不录并复位按钮。
        if not self._confirm_record_dir_safe():
            # 取消必须有自己的结束语，不能让用户以为还在录（口径 A+B，
            # 已与录音线确认 2026-11-06）；完成态只在成功路径出现。
            self.statusBar().showMessage(
                "已取消录音（录音目录未确认）", MSG_IMPORTANT)
            self._recording = False
            self._record_guard = True
            try:
                self.record_btn.setChecked(False)
                self.control_panel.record_button.setChecked(False)
            finally:
                self._record_guard = False
            try:
                self.control_panel.set_record_outcome("cancelled")
            except Exception:
                pass
            return

        # 录音目录唯一来源是设置（settings.record_dir）；目录不可用时绝不
        # 静默退 tempfile/默认目录——那会让用户以为录到了自己选的盘上。
        rec_dir, rec_error = self.settings.ensure_record_dir()
        if rec_error:
            rec_code = classify_record_dir_error(rec_error)
            self._show_error_dialog(
                QMessageBox.Warning, "录音目录不可用", rec_error, code=rec_code)
            self._show_error_status(rec_error, rec_code, 8000)
            self._recording = False
            self._record_guard = True
            try:
                self.record_btn.setChecked(False)
                self.control_panel.record_button.setChecked(False)
            finally:
                self._record_guard = False
            try:
                self.control_panel.set_record_outcome("failed", rec_error)
            except Exception:
                pass
            return
        # 确认和目录检查均成功后才截取一次；后续改站址/掉线不改此快照。
        self._record_context = self._snapshot_recording_context()
        self._record_start_time = self._record_context["recording_started_at"]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        # 防呆：同名 .iq/.json 已存在则换名，绝不覆盖上一段录音（L3）
        path = _unique_record_path(os.path.join(rec_dir, f"baseband_{ts}.iq"))

        self._record_session_path = path
        self._record_segments = []
        self._record_segment_index = 1
        self._record_rate_changes = []
        self._record_freq_changes = []
        # 流式落盘：句柄先就绪，再把 _recording 置真。RecordTap 是独立线程，
        # 若先置录音态，写者会撞进「已开录但句柄未建」的窗口，被
        # _record_write_chunk 判成「句柄丢失」并中止整场（2026-11-09 全量
        # 固定顺序实测；单跑/整文件跑因线程调度不复现）。
        # S7：文件打不开＝直接不录（_report_record_abort 已复位 UI 并报错）。
        if not self._open_record_segment(
                path, sr, center_hz, self._record_start_time, 1):
            return
        self._recording = True
        self._sync_planetarium_recording()

        # 1s 计时 UI（沿用原有 _record_timer）
        self._record_seconds = 0
        if self._record_timer is None:
            self._record_timer = QTimer(self)
            self._record_timer.timeout.connect(self._update_record_time)
        self._record_timer.start(1000)

        # UI：录音中按钮表示下一步动作，不是「正在停止/保存」。
        self.record_btn.setText("停止录音")
        self.record_btn.setStyleSheet(
            f"background-color:{self._tok('danger', '#B85C5C')};"
            f" color:{self._tok('text_primary', '#FFFFFF')}; font-weight:600;")
        try:
            self.control_panel.record_button.setText("停止录音")
            self.control_panel.record_status.setText("录音中... 00:00")
        except Exception:
            pass
        self.statusBar().showMessage(
            f"开始录制 baseband: {path}"
            "（录音目录设置只影响新录音，已有录音不迁移）", MSG_IMPORTANT)

    def _write_session_sidecars(self, segments: list, manifest: list,
                                total_samples: int, session_duration: float):
        """把整场录音的 segments 清单写回每一段的 sidecar。

        各段自己的 ``sample_rate``/``samples``/``duration_s`` 保持不变；
        追加 ``segments`` 与会话汇总，读取端据此按段还原，不再靠猜。
        """
        errors = []
        try:
            from mbdsdr_ai.baseband_io import write_sidecar
        except Exception as e:
            logger.warning("会话 sidecar 写入不可用: %s", e)
            return [f"会话 sidecar 写入不可用：{e}"]
        changes = getattr(self, "_record_rate_changes", None)
        for seg in segments:
            spath = seg["path"] + ".json"
            try:
                with open(spath, encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception as e:
                logger.warning("读取分段 sidecar 失败，按段信息重建: %s", e)
                errors.append(f"读取分段 sidecar 失败（{spath}）：{e}")
                meta = {
                    "sample_rate": float(seg["sample_rate"]),
                    "samples": int(seg["samples"]),
                    "duration_s": round(int(seg["samples"])
                                        / float(seg["sample_rate"]), 3),
                    "start_time": seg.get("start_time", ""),
                    "segment_index": int(seg.get("segment_index", 1)),
                }
            meta["segments"] = manifest
            meta["session_path"] = segments[0]["path"]
            meta["session_samples"] = int(total_samples)
            meta["session_duration_s"] = session_duration
            meta["session_start_time"] = segments[0].get("start_time", "")
            if changes:
                meta["sample_rate_changes"] = changes
            try:
                write_sidecar(seg["path"], meta)
            except Exception as e:
                logger.warning("会话 sidecar 写盘失败（%s）: %s",
                               os.path.basename(seg["path"]), e)
                errors.append(f"会话 sidecar 写盘失败（{seg['path']}）：{e}")
                self.statusBar().showMessage(
                    f"会话 sidecar 写盘失败（{os.path.basename(seg['path'])}）: {e}",
                    MSG_NORMAL)
        return errors

    def _stop_recording(self, error: Optional[str] = None,
                        aborted_reason: Optional[str] = None):
        """停止录制：收尾最后一段并写 sidecar；多段时汇总 segments 清单。

        ``error`` 非空表示因写盘失败而中止（S7）：已写部分照常收尾，最终
        提示以错误开头，绝不把中止说成「录制完成」。``aborted_reason`` 是
        要写进 sidecar 的机读原因（不带「已写 N 字节」这类给人看的尾巴），
        缺省沿用 ``error``。
        """
        self._recording = False
        self._sync_planetarium_recording()
        if self._record_timer is not None:
            try:
                self._record_timer.stop()
            except Exception:
                pass
            self._record_timer = None

        info = None
        self._finalize_record_segment(
            aborted_reason if aborted_reason is not None else error)
        segments = list(getattr(self, "_record_segments", None) or [])
        sidecar_errors = [f"录音 sidecar 写盘失败（{s['path']}）：{s['sidecar_error']}"
                          for s in segments if s.get("sidecar_error")]
        if segments:
            total_samples = sum(int(s["samples"]) for s in segments)
            total_bytes = sum(int(s.get("size_bytes") or 0) for s in segments)
            session_duration = round(sum(
                int(s["samples"]) / float(s["sample_rate"]) for s in segments), 3)
            if len(segments) > 1:
                manifest = []
                offset = 0
                for i, seg in enumerate(segments):
                    manifest.append({
                        "path": seg["path"],
                        "segment_index": int(seg.get("segment_index", i + 1)),
                        "start_sample": offset,
                        "samples": int(seg["samples"]),
                        "sample_rate": float(seg["sample_rate"]),
                        "start_time": seg.get("start_time", ""),
                    })
                    offset += int(seg["samples"])
                sidecar_errors.extend(self._write_session_sidecars(
                    segments, manifest, total_samples, session_duration) or [])
                info = {"path": segments[0]["path"],
                        "samples": total_samples,
                        "size_bytes": total_bytes,
                        "segments": len(segments),
                        "session_duration_s": session_duration,
                        "sidecar": segments[0].get("sidecar")}
            else:
                info = dict(segments[0])
                info["segments"] = 1
        self._record_iq_buffer = []

        # UI 恢复：先把按钮复位，再写结果文案。
        # 内部发起的停止（写失败 / 回放启动 / 掉线）与用户点停止共用这一出口；
        # 只改文案会留下「按钮还按着、其实早停了」的假录音态（2026-11-11 实测）。
        self._record_guard = True
        try:
            self.record_btn.setChecked(False)
            self.control_panel.record_button.setChecked(False)
        except Exception:
            pass
        finally:
            self._record_guard = False
        self.record_btn.setText("录音")
        self.record_btn.setStyleSheet("")
        secs = getattr(self, "_record_seconds", 0)
        try:
            self.control_panel.record_button.setText("开始录音")
        except Exception:
            pass
        if info:
            kb = info.get("size_bytes", 0) / 1024.0
            if int(info.get("segments") or 1) > 1:
                msg = (f"录制完成: {info['segments']} 段, 首段 {info['path']}  "
                       f"(共 {info['samples']} 样本, {kb:.1f} KB, {secs}s)")
            else:
                msg = (f"录制完成: {info['path']}  "
                       f"({info['samples']} 样本, {kb:.1f} KB, {secs}s)")
            try:
                self.control_panel.set_record_outcome(
                    "completed",
                    f"已保存 {info['samples']} 样本 ({kb:.0f} KB)")
            except Exception:
                pass
        else:
            msg = "录制结束（无数据落盘）"
            try:
                self.control_panel.set_record_outcome("failed", "没有数据落盘")
            except Exception:
                pass
        if error:
            # 中止路径的面板必须是「失败 + 原因」，绝不落成完成态。
            try:
                self.control_panel.set_record_outcome("failed", str(error))
            except Exception:
                pass
            # 中止就只说中止：不拼「录制完成」，与 docstring 的承诺一致。
            msg = str(error)
        # 所有段与会话 sidecar 已收尾；只复用适配器，不读 IQ/不做哈希。
        # 导出结果独立于录音结果：部分成功、失败与原中止原因都必须保留。
        try:
            from desktop.recording_observation import export_desktop_observations
            exported = export_desktop_observations(
                segments, getattr(self, "_record_context", None),
                ended_utc=datetime.now().astimezone().isoformat())
        except Exception as exc:
            logger.exception("录音观测档案导出失败")
            exported = {"archives": [], "errors": [f"观测档案导出失败：{exc}"]}
        exported["errors"] = sidecar_errors + exported["errors"]
        self._record_export_result = exported
        products = []
        archives = {os.path.normcase(os.path.abspath(p)): p for p in exported["archives"]}
        for seg in segments:
            path = os.path.abspath(seg["path"])
            duration = int(seg["samples"]) / float(seg["sample_rate"])
            archive = archives.get(os.path.normcase(os.path.splitext(path)[0] + ".observation.json"))
            if archive:
                products.append({"path": archive, "kind": "archive", "duration_s": duration})
            # sidecar 缺失时不能用当前设备参数猜测速率；保留条目但不允许回看。
            products.append({"path": path, "kind": "iq", "duration_s": duration,
                             "available": bool(seg.get("sidecar")),
                             "complete": seg.get("complete", False)})
        self.control_panel.set_record_products(products, exported["errors"])
        if exported["archives"]:
            msg += f"；观测档案已保存 {len(exported['archives'])} 份"
        if exported["errors"]:
            msg += "；观测档案/元数据错误：" + "；".join(exported["errors"])
        self.statusBar().showMessage(msg, MSG_IMPORTANT)

    def _toggle_waterfall(self):
        self.spectrum.toggle_waterfall()
        # 瀑布可见性持久化（权威源 settings；此前只有 gui_config 的键）。
        # 启动恢复期不回写。
        if not getattr(self, "_restoring_settings", False):
            try:
                st = getattr(self.spectrum, "_state", None)
                if st is not None and hasattr(st, "show_waterfall"):
                    self.settings.set("show_waterfall", bool(st.show_waterfall))
            except Exception:
                pass

    def _planetarium_screen_window(self):
        """全屏状态归属哪个窗口：星象仪形态是独立天空窗，其他是主窗口。"""
        if getattr(self, "_app_mode", "ide") == "planetarium":
            win = getattr(self, "_planetarium_window", None)
            if win is not None:
                return win
        return self

    def _toggle_sky_immersive(self) -> None:
        """⛶：星象仪沉浸 / 还原（两种形态语义一致）。

        用户口径（2026-11-16）："我要的是星象仪全屏，不是软件全屏；软件
        全屏我按 F11 就行"，并追问"那个按钮不应该是沉浸式全屏吗"。所以
        这颗 ⛶ 在任何形态下都只做"让天空占满看得见的界面"，绝不代替 F11：
          - IDE 页签形态：收起中/右两栏与左页签条，天空铺满**应用窗口**；
          - 星象仪独立形态：收起浮层工具条与频谱槽，只留天空。
        """
        if getattr(self, "_app_mode", "ide") == "planetarium":
            self._set_planetarium_immersive(
                not getattr(self, "_planetarium_immersive", False))
            return
        self._set_sky_immersive(not getattr(self, "_sky_immersive", False))

    def _set_planetarium_immersive(self, on: bool) -> None:
        """星象仪独立形态的沉浸：收浮层条与频谱槽，窗口本身不动。

        与 ``_set_sky_immersive`` 同一口径：⛶ 只管界面里的控件显隐，
        OS 全屏仍归 F11 / 菜单（history: 5572687e 那颗按钮最初确实是
        showFullScreen，用户明确否掉了这个语义）。
        """
        if bool(on) == bool(getattr(self, "_planetarium_immersive", False)):
            return
        self._planetarium_immersive = bool(on)
        strip = getattr(self, "_planetarium_strip", None)
        fs_btn = getattr(self, "_planetarium_fs_btn", None)
        if strip is not None:
            # 浮层不能整条消失：那颗 ⛶ 本身是唯一的"退出沉浸"入口，藏了
            # 就把用户困在"全屏但没按钮"里（本项目已有同类反证）。沉浸 =
            # 除 ⛶ 外的浮层按钮全部收起，条子缩成一颗小胶囊。
            strip.setVisible(True)
            lay = strip.layout()
            if lay is not None:
                for i in range(lay.count()):
                    wdg = lay.itemAt(i).widget()
                    if wdg is None or wdg is fs_btn:
                        continue
                    wdg.setVisible(not on)
            strip.adjustSize()
        slot = getattr(self, "_planetarium_waterfall_slot", None)
        if slot is not None:
            # 频谱槽在沉浸期间收起，但"用户开没开频谱"的选择不被改写。
            slot.setVisible(bool(not on and bool(
                getattr(self, "_planetarium_waterfall_on", False))))
        try:
            self._position_planetarium_overlay()
        except (AttributeError, RuntimeError):
            pass
        self.statusBar().showMessage(
            "星象仪沉浸：只留天空（⊞ 还原；窗口全屏按 F11）" if on
            else "已退出星象仪沉浸", MSG_NORMAL)
        self._sync_fullscreen_btn()

    def _set_sky_immersive(self, on: bool) -> None:
        """切换 IDE 形态的天空沉浸布局（只动布局，不动窗口 fullscreen）。"""
        if bool(on) == bool(getattr(self, "_sky_immersive", False)):
            return
        splitter = getattr(self, "_main_splitter", None)
        left = getattr(self, "left_tab", None)
        if splitter is None or left is None:
            return
        if on:
            self._sky_immersive_sizes = list(splitter.sizes())
            if getattr(self, "sky_view", None) is not None:
                left.setCurrentWidget(self.sky_view)
            bar = left.tabBar() if hasattr(left, "tabBar") else None
            if bar is not None:
                bar.setVisible(False)
            for idx in (1, 2):
                wdg = splitter.widget(idx)
                if wdg is not None:
                    wdg.hide()
            total = max(1, sum(self._sky_immersive_sizes))
            splitter.setSizes([total, 0, 0])
            self._sky_immersive = True
            self.statusBar().showMessage(
                "星象仪沉浸：天空已铺满窗口（⊞ 还原；窗口全屏按 F11）",
                MSG_NORMAL)
        else:
            self._sky_immersive = False
            for idx in (1, 2):
                wdg = splitter.widget(idx)
                if wdg is not None:
                    wdg.show()
            bar = left.tabBar() if hasattr(left, "tabBar") else None
            if bar is not None:
                bar.setVisible(True)
            sizes = getattr(self, "_sky_immersive_sizes", None)
            if sizes:
                splitter.setSizes(sizes)
            self.statusBar().showMessage("已退出星象仪沉浸", MSG_NORMAL)
        self._sync_fullscreen_btn()

    def _toggle_fullscreen(self):
        """窗口全屏/还原（F11、菜单共用）。

        星象仪形态下操作的是**独立天空窗**，不是主窗口——用户要的是天空
        自己全屏，主窗口仍留在 IDE（可放另一块屏）。
        """
        win = self._planetarium_screen_window()
        if win.isFullScreen():
            win.showNormal()
        else:
            win.showFullScreen()
        # 不读回 isFullScreen() 断言结果：offscreen 与部分 WM 下窗口状态要等
        # 下一轮事件循环才落地，立刻读回会说反话。只给「已切换」的诚实回执。
        self.statusBar().showMessage("已切换窗口全屏状态（F11 可再切回）",
                                     MSG_NORMAL)
        self._sync_fullscreen_btn()

    def _sync_fullscreen_btn(self) -> None:
        """沉浸按钮文案跟着真实状态走（不猜、不留过期文案）。

        两种形态都用同一语义（沉浸/退出沉浸）；窗口全屏是 F11 的事，
        不在按钮上表达。
        """
        imm = bool(getattr(self, "_sky_immersive", False))
        pimm = bool(getattr(self, "_planetarium_immersive", False))
        in_planetarium = getattr(self, "_app_mode", "ide") == "planetarium"
        btn = getattr(self, "_planetarium_fs_btn", None)
        if btn is not None:
            if in_planetarium:
                btn.setText("⊞ 退出沉浸" if pimm else "⊞ 沉浸")
                btn.setToolTip("恢复浮层工具条（窗口全屏按 F11）" if pimm
                               else "收起浮层只留天空（窗口全屏按 F11）")
            elif imm:
                btn.setText("⊞ 退出沉浸")
                btn.setToolTip("恢复左右栏（天空仍留在窗口里）")
            else:
                btn.setText("⊞ 沉浸")
                btn.setToolTip(
                    "收起左右栏，让星空铺满窗口（窗口全屏按 F11）")
        # 页签形态那颗 30×30 角标与浮层按钮共用同一入口，文案一起跟。
        fs = getattr(self, "_sky_fs_btn", None)
        if fs is not None:
            if in_planetarium:
                fs.setText("⊞")
                fs.setToolTip("退出星象仪沉浸" if pimm
                              else "星象仪沉浸（窗口全屏按 F11）")
            else:
                fs.setText("⊞")
                fs.setToolTip("退出星象仪沉浸" if imm
                              else "星空铺满窗口（窗口全屏按 F11）")

    # ------------------------------------------------------------------
    # 右侧 QDockWidget 停靠体系（控制 / 状态 / AI 助手）
    # ------------------------------------------------------------------
    def _wrap_panel_in_dock(self, title: str, panel: QWidget) -> QScrollArea:
        """兼容旧接口：把面板包进无框 QScrollArea（不再用 QDockWidget）。

        三栏重构后所有面板都进 right_tab 页签；此方法仅为兼容保留，
        新代码请直接用 _add_right_tab。
        """
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(panel)
        return scroll

    def _toggle_right_docks(self):
        """☰ 按钮：一键显示 / 隐藏右栏 App 区。"""
        rt = getattr(self, "right_tab", None)
        if rt is None:
            return
        rt.setVisible(not rt.isVisible())

    # ------------------------------------------------------------------ #
    # 内核能力面板：扫频 / 自动调制识别 / 书签 / 远程服务设置
    # ------------------------------------------------------------------ #
    def _build_kernel_panels(self):
        """把内核能力面板接入右栏页签（控件由 panel_registry 工厂构造）。"""
        scanner_panel = self._create_optional_panel("scanner")
        if scanner_panel is not None:
            try:
                self.scanner_panel = scanner_panel
                self.scanner_panel.segment_chosen.connect(
                    self._on_scanner_segment_chosen)
                self.scanner_panel.scan_began.connect(self._on_panel_scan_began)
                self.scanner_panel.scan_ended.connect(self._on_panel_scan_ended)
                # —— 孤儿接通：扫频进度/结果/失败回显到状态栏 ——
                self.scanner_panel.progress.connect(self._on_scanner_progress)
                self.scanner_panel.done.connect(self._on_scanner_done)
                self.scanner_panel.failed.connect(self._on_scanner_failed)
                self.scanner_dock = self._add_right_tab(
                    "扫频", self.scanner_panel, "scanner_dock")
            except Exception:  # noqa: BLE001
                self.scanner_panel = None
        modulation_panel = self._create_optional_panel("modulation")
        if modulation_panel is not None:
            try:
                self.modulation_panel = modulation_panel
                self.modulation_panel.apply_demod_requested.connect(
                    self._on_apply_demod_requested)
                # —— 孤儿接通：识别完成/失败回显，完成后可选自动切模式 ——
                self.modulation_panel.done.connect(self._on_modulation_done)
                self.modulation_panel.failed.connect(self._on_modulation_failed)
                self.modulation_dock = self._add_right_tab(
                    "调制识别", self.modulation_panel, "modulation_dock")
            except Exception:  # noqa: BLE001
                self.modulation_panel = None

        bookmark_panel = self._create_optional_panel("bookmark")
        if bookmark_panel is not None:
            try:
                self.bookmark_panel = bookmark_panel
                self.bookmark_panel.tune_requested.connect(
                    self._on_bookmark_tune_requested)
                self.bookmark_panel.set_current_freq_provider(
                    self._safe_center_hz)
                self.bookmark_dock = self._add_right_tab(
                    "书签", self.bookmark_panel, "bookmark_dock")
            except Exception:  # noqa: BLE001
                self.bookmark_panel = None
        if ServiceSettingsPanel is not None:
            try:
                self.service_settings_panel = ServiceSettingsPanel(
                    settings=self.settings)
                self.service_settings_dock = self._add_right_tab(
                    "服务设置", self.service_settings_panel,
                    "service_settings_dock")
                # UI 就绪后再按上次持久化的显式意图恢复服务（默认全关不变；
                # 只恢复用户上次自己勾过的，避免"勾了重启又关"反人类行为）。
                self.service_settings_panel.restore_enabled_services()
            except Exception:  # noqa: BLE001
                self.service_settings_panel = None

        # 全量设置面板（按 config_schema 渲染；本段只是停靠接线）。
        if SettingsPanel is not None:
            self.settings_panel = SettingsPanel(
                settings=self.settings, host=self)
            self.settings_dock = self._add_right_tab(
                "设置", self.settings_panel, "settings_dock")

        # 天空视图「调到该星 / 跟踪 / 云台跟随」→ 先走 agent 能力协商，
        # 不再由按钮直连硬件（按钮只表达意图，执行由模型决定后经动作总线落地）
        try:
            sv = getattr(self, "sky_view", None)
            if sv is not None and hasattr(sv, "tune_satellite_requested"):
                sv.tune_satellite_requested.connect(
                    self._on_sky_tune_requested)
            if sv is not None and hasattr(sv, "track_toggled"):
                sv.track_toggled.connect(self._on_sky_track_requested)
            if sv is not None and hasattr(sv, "receive_toggled"):
                sv.receive_toggled.connect(self._on_sky_receive_requested)
            if sv is not None and hasattr(sv, "gimbal_follow_toggled"):
                sv.gimbal_follow_toggled.connect(
                    self._on_sky_gimbal_follow_requested)
                # 初始可用性（后端可能 200ms 后才连上，5s 周期任务会再刷）
                if hasattr(sv, "set_gimbal_available"):
                    sv.set_gimbal_available(self._gimbal_available())
            if self.ai_panel is not None and hasattr(
                    self.ai_panel, "sky_action_resolved"):
                self.ai_panel.sky_action_resolved.connect(
                    self._on_sky_action_resolved)
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 新增面板：多 VFO / ANR / 星座图 / 设备选择 / 分段增益
    # ------------------------------------------------------------------ #
    def _build_extended_panels(self):
        """把 SDR++/GQRX 对标面板接入右栏页签；全部 hasattr/try 守卫，缺类不崩。"""
        # ---- 多 VFO 面板 ----
        if VfoPanel is not None:
            try:
                self.vfo_panel = VfoPanel(vfo_manager=self._vfo_mgr)
                self.vfo_panel.set_center_freq_provider(self._safe_center_hz)
                self.vfo_panel.vfo_selected.connect(self._on_vfo_selected)
                self.vfo_panel.vfo_added.connect(self._on_panel_vfo_added)
                self.vfo_panel.vfo_removed.connect(self._on_vfo_removed)
                self.vfo_panel.primary_changed.connect(self._on_vfo_selected)
                self.vfo_panel.cycle_primary.connect(self._on_cycle_vfo)
                self.vfo_dock = self._add_right_tab(
                    "VFO", self.vfo_panel, "vfo_dock")
            except Exception:  # noqa: BLE001
                self.vfo_panel = None

        # ---- ANR 降噪面板 ----
        anr_panel = self._create_optional_panel("anr")
        if anr_panel is not None:
            try:
                self.anr_panel = anr_panel
                self.anr_panel.enabled_changed.connect(self._on_anr_enabled)
                self.anr_panel.strength_changed.connect(self._on_anr_strength)
                self.anr_panel.learn_noise_requested.connect(
                    self._on_anr_learn_noise)
                # —— 孤儿接通：ANR 降噪模式切换（谱减/门限等）——
                self.anr_panel.mode_changed.connect(self._on_anr_mode_changed)
                self.anr_dock = self._add_right_tab(
                    "ANR", self.anr_panel, "anr_dock")
            except Exception:  # noqa: BLE001
                self.anr_panel = None

        # ---- 星座图面板 ----
        constellation_panel = self._create_optional_panel("constellation")
        if constellation_panel is not None:
            try:
                self.constellation_panel = constellation_panel
                # —— 孤儿接通：清空星座图时重置主窗口统计 ——
                self.constellation_panel.cleared.connect(
                    self._on_constellation_cleared)
                self.constellation_dock = self._add_right_tab(
                    "星座图", self.constellation_panel, "constellation_dock")
            except Exception:  # noqa: BLE001
                self.constellation_panel = None

        # ---- 设备选择 / 热插拔面板 ----
        device_panel = self._create_optional_panel("device")
        if device_panel is not None:
            try:
                self.device_panel = device_panel
                self.device_panel.connect_requested.connect(
                    self._on_panel_device_connect)
                self.device_panel.disconnect_requested.connect(
                    self._on_disconnect_clicked)
                self.device_panel.audio_output_changed.connect(
                    self._on_audio_output_changed)
                # 拔设备不弹确认（设备已不在，录音无法继续），但要写明落盘路径
                self.device_panel.device_unplugged.connect(
                    self._on_device_unplugged)
                # —— 孤儿接通：设备热插入 → 状态栏提示 + 刷新列表 ——
                self.device_panel.device_plugged.connect(
                    self._on_device_plugged)
                self.device_dock = self._add_right_tab(
                    "设备", self.device_panel, "device_dock")
            except Exception:  # noqa: BLE001
                self.device_panel = None

        # ---- 分段增益面板 ----
        gain_panel = self._create_optional_panel("gain")
        if gain_panel is not None:
            try:
                self.gain_panel = gain_panel
                # 分档增益失败必须可见：滑杆动了不等于硬件已生效
                self.gain_panel.stage_gain_failed.connect(
                    self._on_stage_gain_failed)
                self.gain_panel.agc_changed.connect(self._on_agc_changed)
                # —— 孤儿接通：增益滑杆实时值 → 同步后端/状态栏 ——
                self.gain_panel.value_changed.connect(self._on_gain_value_changed)
                self.gain_dock = self._add_right_tab(
                    "增益", self.gain_panel, "gain_dock")
            except Exception:  # noqa: BLE001
                self.gain_panel = None

    # ------------------------------------------------------------------ #
    # 数字信号解码面板：ADS-B 列表 / APRS 包 / 卫星云图
    # ------------------------------------------------------------------ #
    def _build_digital_decode_panels(self):
        """把数字解码面板接入右栏页签；全部 hasattr/try 守卫，缺类不崩。

        中栏全出血地图 = self.adsb_map_panel（AdsbMapPanel）；这里的 ADS-B 文本
        列表面板（AdsbPanel）作为右栏页签。面板数据由 _poll_sdr_iq 喂入；
        无后端时各面板自带“等待数据/未连接”空态。
        """
        # ---- ADS-B 文本列表（右栏页签）----
        adsb_list_panel = self._create_optional_panel("adsb_list")
        if adsb_list_panel is not None:
            try:
                self.digital_adsb_panel = adsb_list_panel
                self.adsb_dock = self._add_right_tab(
                    "ADS-B", self.digital_adsb_panel, "adsb_dock")
            except Exception:  # noqa: BLE001
                self.digital_adsb_panel = None
            self._sync_adsb_tuner_limit()

        # ---- APRS 数据包（右栏页签）----
        # 控件由 panel_registry 的可选工厂构造：依赖缺失时工厂返回 None。
        aprs_panel = registry().create("aprs")
        if aprs_panel is not None:
            try:
                self.digital_aprs_panel = aprs_panel
                self.aprs_dock = self._add_right_tab(
                    "APRS", self.digital_aprs_panel, "aprs_dock")
            except Exception:  # noqa: BLE001
                self.digital_aprs_panel = None

        # ---- 卫星云图（右栏页签）----
        sat_image_panel = registry().create("sat_image")
        if sat_image_panel is not None:
            try:
                self.digital_sat_image_panel = sat_image_panel
                self.sat_image_dock = self._add_right_tab(
                    "卫星云图", self.digital_sat_image_panel, "sat_image_dock")
            except Exception:  # noqa: BLE001
                self.digital_sat_image_panel = None

    # ------------------------------------------------------------------ #
    # 孤儿信号接通：handler（真吃数据；面板不可见时零开销）
    # ------------------------------------------------------------------ #
    def _panel_active(self, panel: QWidget) -> bool:
        """面板当前是否可见（在右栏/左栏的当前页签里）。offscreen 单测用
        monkeypatch 覆盖面板 isVisible，这里直接读 panel.isVisible()。"""
        try:
            return bool(panel.isVisible())
        except Exception:
            return False

    # —— 2. 自动调制识别 done/failed ——
    def _on_modulation_done(self, result):
        """识别完成：状态栏回显调制方式 + 置信度（不自动切模式，等用户点应用）。"""
        try:
            mod = getattr(result, "modulation", None) or (
                result.get("modulation") if isinstance(result, dict) else None)
            conf = float(getattr(result, "confidence", 0.0) or (
                result.get("confidence", 0.0) if isinstance(result, dict) else 0.0))
            self.statusBar().showMessage(
                f"识别完成：{mod}（置信度 {conf*100:.0f}%）", MSG_NORMAL)
        except Exception:
            pass

    def _on_modulation_failed(self, msg: str):
        try:
            self.statusBar().showMessage(f"识别失败: {msg}", MSG_NORMAL)
        except Exception:
            pass

    # —— 3. 扫频 progress/done/failed ——
    def _on_scanner_progress(self, frac: float, center_hz: float):
        if not self._panel_active(getattr(self, "scanner_panel", None)):
            return
        try:
            self.statusBar().showMessage(
                f"扫频中 {int(frac*100)}% @ {center_hz/1e6:.3f} MHz", MSG_QUICK)
        except Exception:
            pass

    def _on_scanner_done(self, segments: list):
        try:
            self.statusBar().showMessage(
                f"扫频完成：{len(segments or [])} 个活动段", MSG_NORMAL)
        except Exception:
            pass

    def _on_scanner_failed(self, msg: str):
        try:
            self.statusBar().showMessage(f"扫频失败: {msg}", MSG_IMPORTANT)
        except Exception:
            pass

    # —— 4. 模块/信号流 node_selected/device_selected/demod_mode_changed/sink_changed ——
    def _on_module_device_selected(self, dev: dict):
        """模块面板选设备 → 走通用连接流程（与设备面板连接按钮同 handler）。"""
        try:
            self._on_panel_device_connect(dev)
        except Exception:
            pass

    def _on_module_demod_mode_changed(self, mode: str):
        """模块面板改解调模式 → 同步后端（与控制面板模式下拉同链）。"""
        try:
            self._on_mode_changed(mode)
        except Exception:
            pass

    def _on_module_sink_changed(self, sink: str):
        try:
            # sink 下拉尚未接后端切换：状态栏必须明说，别让"选了声卡"被读成
            # "输出已经切过去"。真正接入后恢复下拉并删掉「仅记录」。
            self.statusBar().showMessage(
                f"输出 sink: {sink}（仅记录，后端未切换）", MSG_NORMAL)
        except Exception:
            pass

    def _on_module_node_selected(self, name: str, ntype: str):
        try:
            self.statusBar().showMessage(f"模块节点: {name} ({ntype})", MSG_QUICK)
        except Exception:
            pass

    # —— 5. 分段增益 value_changed → 同步后端/状态栏 ——
    def _on_gain_value_changed(self, logical: str, db: float):
        try:
            be = getattr(self, "_active_sdr_backend", None)
            if be is not None and hasattr(be, "set_gain"):
                # GainPanel 已通过 GainStager 真实下发分档；这里仅回贴状态栏总增益。
                pass
            self.status_gain.setText(f"增益: {logical} {db:.1f} dB")
        except Exception:
            pass

    # —— 6. ANR mode_changed → 切换降噪模式 ——
    def _on_anr_mode_changed(self, mode: str):
        try:
            anr_p = getattr(self, "anr_panel", None)
            anr = getattr(anr_p, "anr", None) if anr_p is not None else None
            if anr is not None and hasattr(anr, "set_mode"):
                anr.set_mode(mode)
            self.statusBar().showMessage(f"降噪模式: {mode}", MSG_NORMAL)
        except Exception:
            pass

    # —— 7. 星座图 cleared → 重置统计 ——
    def _on_constellation_cleared(self):
        try:
            self._last_dbfs = None
            self.status_rssi.setText("信号: —")
            self.statusBar().showMessage("星座图已清空，统计已重置", MSG_QUICK)
        except Exception:
            pass

    # —— 8. 设备 device_plugged → 热插拔刷新列表 ——
    def _on_device_plugged(self, label: str):
        try:
            dp = getattr(self, "device_panel", None)
            if dp is not None and hasattr(dp, "refresh_devices"):
                (getattr(dp, "refresh_devices_async", None) or dp.refresh_devices)()
            self._sdr_disconnect_unknown and self._retry_sdr_disconnects(); self.statusBar().showMessage(f"检测到新设备: {label}", MSG_NORMAL)
            if (not self._sdr_auto_reconnect_enabled
                    or self._sdr_auto_reconnect_disabled
                    or self._active_sdr_backend is not None
                    or os.environ.get("MBDSDR_OFFLINE") == "1"):
                return
            self._sdr_auto_reconnect_wanted = True; _dp = getattr(self, "device_panel", None); _dp and _dp.set_hotplug_watch(True)
            self._stop_sdr_auto_reconnect()
            self._sdr_reconnect_state = "retrying"
            self._auto_enumerate_and_connect_async()
        except Exception:
            pass

    def _on_panel_vfo_added(self, center_hz: float, bw_hz: float,
                            mode: str):
        """多 VFO 面板「+ VFO」按钮：在指定频率新建 VFO 并设为主听。"""
        mgr = self._vfo_mgr
        if mgr is None:
            return
        v = mgr.add(float(center_hz), float(bw_hz), mode, inherit_last=False)
        mgr.set_active_context(v, temporary=False)
        self._apply_primary_vfo(v.vfo_id)
        self._refresh_vfo_panel()

    def _refresh_vfo_panel(self):
        """VfoManager 变化后刷新多 VFO 面板列表。"""
        vp = getattr(self, "vfo_panel", None)
        if vp is not None and hasattr(vp, "refresh"):
            try:
                vp.refresh()
            except Exception:
                pass

    def _on_anr_enabled(self, on: bool):
        """ANR 总开关：主窗口音频回调里据此决定是否过 ANR。"""
        self._anr_enabled = bool(on)

    def _on_anr_strength(self, alpha: float):
        pass  # AnrPanel 内部已改 anr.cfg.alpha

    def _on_anr_learn_noise(self):
        """用最近一块解调音频刷新噪声底。无音频 / 无 ANR 实例时无操作。"""
        try:
            audio = getattr(self, "_last_demod_audio", None)
            if audio is None or len(audio) == 0:
                return
            anr_p = getattr(self, "anr_panel", None)
            anr = getattr(anr_p, "anr", None) if anr_p is not None else None
            if anr is not None and hasattr(anr, "learn_noise"):
                anr.learn_noise(np.asarray(audio, dtype=np.float64))
        except Exception:
            pass

    def _on_audio_output_changed(self, dev_index: int):
        """设备面板选音频输出设备 → 真传 sounddevice device 并热切换重启流。"""
        try:
            if hasattr(self, "_audio_player") and self._audio_player is not None:
                self._audio_output_device = dev_index
                player = self._audio_player
                player.preferred_device = dev_index
                # 已在播放：重启流让新设备生效（start 幂等，stop 后重开）
                if getattr(player, "_stream", None) is not None:
                    player.stop()
                    player.start()
        except Exception as exc:
            logger.warning("切换音频输出失败: %s: %s", type(exc).__name__, exc); self.statusBar().showMessage("切换音频输出失败：请检查设备是否可用后重新选择（详情见日志）", MSG_IMPORTANT)

    def _on_stage_gain_failed(self, reason: str) -> None:
        """分档增益未落到硬件：状态栏说清原因，并把读数拉回设备真实值。"""
        self.statusBar().showMessage(str(reason), MSG_IMPORTANT)
        be = self._active_sdr_backend
        if be is not None:
            self._show_real_gain(be)

    def _on_panel_device_connect(self, dev: dict):
        """设备面板「连接」按钮：构造后端并走通用连接流程。"""
        try:
            from mbdsdr_ai.sdr_backend import build_backend_for_device
            backend = build_backend_for_device(dev)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage("构造后端失败：请确认设备驱动/依赖完整后重试（详情见日志）", MSG_NORMAL)
            return
        if backend is None:
            self.statusBar().showMessage("无法构造该设备后端", MSG_NORMAL)
            return
        ok = self._connect_backend(
            backend,
            # 只按键取值：载荷里的采样率由 constants.set_connect_sample_rate
            # 唯一写入口保证存在，读侧不再自带第二个默认值。
            sample_rate=float(dev[CONNECT_SAMPLE_RATE_KEY]),
            gain=float(dev.get("_gain", 20.0)),
            ppm=int(dev.get("_ppm", 0)),
            agc=False,
            bandwidth=float(dev.get("_bandwidth", 0.0)),
            device=dev,
        )
        if ok:
            try:
                label = dev.get("label") or dev.get("driver", "设备")
                dp = getattr(self, "device_panel", None)
                if dp is not None and hasattr(dp, "set_connected"):
                    dp.set_connected(True, label)
                gp = getattr(self, "gain_panel", None)
                if gp is not None and hasattr(gp, "set_backend"):
                    gp.set_backend(backend)
            except Exception:
                pass

    def _on_scanner_segment_chosen(self, seg: dict):
        """扫频活动段点击 → 确认后调谐到峰值频点并建议解调模式。

        峰值频点/带宽缺值一律按「无读数」处理：显示 — 并跳过调谐，
        绝不拿 0 Hz 兜底去指挥设备（U-02）。
        """
        try:
            peak = float(seg.get("peak_freq"))
        except (TypeError, ValueError):
            peak = None
        if peak is None or not math.isfinite(peak) or peak <= 0:
            self.statusBar().showMessage(
                "活动段峰值频点无读数（—），已跳过调谐", MSG_NORMAL)
            return
        kind = seg.get("kind", "?")
        mode = seg.get("suggested_mode", "NFM")
        try:
            bw = float(seg.get("bandwidth"))
        except (TypeError, ValueError):
            bw = None
        peak_db = seg.get("peak_db")
        peak_txt = "—" if peak_db is None else f"{float(peak_db):.1f} dB"
        reply = QMessageBox.question(
            self, "检测到信号",
            f"检测到 {kind} 信号（{peak/1e6:.3f} MHz，"
            f"峰值 {peak_txt}），\n"
            f"是否切换到 {mode} 模式调谐到该频率？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if reply != QMessageBox.Yes:
            return
        self._on_tune_sdr(peak, mode)
        if bw is not None and math.isfinite(bw) and bw > 0:
            self._on_vfo_bandwidth_changed(bw)

    def _on_panel_scan_began(self):
        """扫频开始：暂停共享 IQ 轮询，避免抢读同一环形缓冲。"""
        try:
            if self._active_sdr_backend is not None:
                try:
                    self._panel_scan_prev_center = float(
                        self._active_sdr_backend.get_frequency())
                except Exception:
                    self._panel_scan_prev_center = None
            self._stop_iq_streams()
        except Exception:
            pass

    def _on_panel_scan_ended(self):
        """扫频结束：若仍连接则恢复 IQ 流并调回扫频前频点。

        恢复失败绝不再静默：用户会以为已回到扫频前频率，而设备仍停在扫频
        末频点。失败时写明原因 + 界面当前显示值 + 应回到的频点。
        """
        try:
            if self._active_sdr_backend is not None:
                prev = getattr(self, "_panel_scan_prev_center", None)
                if prev:
                    detail = ""
                    try:
                        if self._active_sdr_backend.set_frequency(prev) is False:
                            detail = self._hw_failure_detail() or "设备返回失败"
                    except Exception as e:  # noqa: BLE001 - 异常同样要可见
                        detail = f"{type(e).__name__}: {e}"
                    if detail:
                        cur = None
                        try:
                            cur = float(self.spectrum.generator.center_freq_hz)
                        except Exception:
                            pass
                        shown = ("当前显示为 —" if cur is None
                                 else f"当前显示为 {cur / 1e6:.6f} MHz")
                        self.statusBar().showMessage(
                            f"前端频率恢复失败（{detail}）：{shown}，"
                            f"设备未回到 {prev / 1e6:.6f} MHz", MSG_IMPORTANT)
                self._start_iq_streams()
        except Exception:
            pass

    def _on_apply_demod_requested(self, mode: str, bandwidth_hz: float):
        """自动识别结果「应用」→ 设置解调模式 + 带宽。"""
        try:
            if hasattr(self.control_panel, "set_mode"):
                self.control_panel.set_mode(mode)
        except Exception:
            pass
        reason = ""
        ok = True
        try:
            ok = self._on_mode_changed(mode) is not False
        except Exception as e:  # noqa: BLE001 - 模式切换异常同样算失败
            ok = False
            reason = f"{type(e).__name__}: {e}"
        bw_applied = True
        if ok and bandwidth_hz > 0:
            bw_applied = self._on_vfo_bandwidth_changed(float(bandwidth_hz))
        if ok and bw_applied:
            self.statusBar().showMessage(f"已应用解调：{mode}", MSG_NORMAL)
        elif ok:
            # 模式切换成功但带宽失败：不许整句报「已应用解调」，那会把
            # `_apply_hw_action` 刚给的失败提示覆盖成成功。
            self.statusBar().showMessage(
                f"解调已切换，但带宽未生效：{self._hw_failure_detail() or '设备返回失败'}。"
                "界面与已保存配置保持上次成功值。",
                MSG_IMPORTANT)
        else:
            # 失败时绝不再写「已应用解调」——那会把前一秒的失败提示覆盖成成功。
            self.statusBar().showMessage(
                f"应用解调未生效：{reason or self._hw_failure_detail() or '设备返回失败'}。"
                "界面与已保存配置保持上次成功值。",
                MSG_IMPORTANT)

    def _on_sky_tune_satellite(self, info: dict):
        """天空视图「调到该星」→ 用实时多普勒校正后的频率真正调谐。"""
        freq = float(info.get("tuned_freq_hz", 0.0))
        if freq <= 0:
            return
        mode = info.get("mode", "NFM")
        dop = float(info.get("doppler_shift_hz", 0.0))
        if not self._on_tune_sdr(freq, mode):
            # 失败文案已由 `_apply_hw_action` 写出且界面已回滚；这里再补一句
            # 「已调谐」就会把上一秒的失败覆盖成成功。
            return
        self.statusBar().showMessage(
            f"已调谐 {info.get('name','卫星')}：{freq/1e6:.4f} MHz "
            f"(多普勒 {dop:+.0f} Hz)", MSG_NORMAL)

    def _on_sky_track_toggled(self, on: bool, sat_name: str,
                              downlink_hz: float):
        """天空图「跟踪」开关 → 接线既有卫星闭环（单帧 500ms 环）。

        on=True  进入闭环：每 500ms 按实时多普勒自动调谐，仰角<5° 自停；
        on=False 停环并恢复用户之前的接收频率。
        启动失败（无观测站/选星失败）由 _start_satellite_tracking 状态栏
        诚实提示，并复位天空图开关（按钮不残留假状态）。
        """
        if on:
            if not sat_name or downlink_hz <= 0.0:
                self.statusBar().showMessage("跟踪失败：缺少卫星名或下行频点", MSG_NORMAL)
                self._sync_sky_track_btn(False)
                return
            before = self._sat_tracking
            self._start_satellite_tracking(sat_name, downlink_hz)
            after = self._sat_tracking
            if not after:
                # 启动被拒（无观测站/选星失败/缺依赖）：复位开关
                self._sync_sky_track_btn(False)
            elif not before:
                # 模型协商后真正启动：把按钮勾选与真实跟踪状态对齐
                self._sync_sky_track_btn(True)
        else:
            self._stop_satellite_tracking()

    def _sync_sky_track_btn(self, on: bool) -> None:
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_tracking_checked"):
            sv.set_tracking_checked(on)

    # ------------------------------------------------------------------ #
    # 云台跟随（阶段4）：与卫星跟踪环同拍驱动天线
    # ------------------------------------------------------------------ #
    def _gimbal_controller(self):
        """sdr_tools 全局云台控制器单例；缺依赖/异常返回 None（诚实）。"""
        try:
            from mbdsdr_ai.sdr_tools import _get_gimbal_controller
            return _get_gimbal_controller()
        except Exception:
            return None

    def _gimbal_policy_target(self) -> tuple:
        """云台闸门该按哪颗星判：返回 ``(目标名, 口径说明)``。

        跟踪环在跑（500 ms 环 active 且有选中的跟踪目标）时按**当前实际跟踪
        目标**判：用户按「开始跟踪」时脑子里的目标是它，不是天空图上当前
        点着的那颗星；按选中星判会出现「跟踪 A 却被 B 的档位拦住」或
        「B 允许就放 A」。未在跟踪时才回落天空选中星，并在说明里写明依据，
        不静默切换口径。
        """
        tracker = getattr(self, "_loop_sat_tracker", None)
        tracked = str(getattr(tracker, "selected_name", "") or "")
        # 布尔状态，不依赖 Qt 对象是否已销毁（旧写法要 try/except RuntimeError）。
        tracking = bool(tracked and self._sat_tracking)
        if tracking:
            return tracked, f"跟踪目标「{tracked}」"
        name = self._sky_selected_name()
        return name, (f"按天空选中星判「{name}」" if name else "")

    def _tle_gimbal_block_reason(self) -> str:
        """星历闸门：云台只允许 fresh/usable（判据来自 tracking_policy）。

        判的是 ``_gimbal_policy_target()`` 给出的目标：跟踪中按跟踪目标，
        未跟踪才回落天空选中星；理由文案带口径，状态栏不会出现「不知道按
        谁判的」的禁用。

        只对 tracker 目录里的卫星生效；目录外目标留给天空视图自身的 TLE
        状态，避免把「本目录不认识」误判成「星历失效」。拿不到状态时按
        禁用处理（云台会动机械，宁可不动作也不猜）。
        """
        name, source = self._gimbal_policy_target()
        tracker = getattr(self, "_loop_sat_tracker", None)
        if not name or tracker is None:
            return ""
        try:
            known = any(str(s.get("name")) == name
                        for s in tracker.list_satellites())
            if not known:
                return ""
            pol = tracker.tracking_policy_for(name)
        except Exception:  # noqa: BLE001 - 状态取不到就不放行
            return "星历状态无法判定（跟踪器异常）"
        if pol.get("allow_gimbal"):
            return ""
        return (f"{source}{pol.get('label', '星历不可用')}；"
                f"{pol.get('next_action', '请更新星历')}")

    def _gimbal_available(self) -> bool:
        """云台后端可用性：board 通道已注入 / rotctld 连通 / manual。

        星历闸门在前：expired/dead/unknown 时即使硬件在线也不可用。
        """
        if self._tle_gimbal_block_reason():
            return False
        gc = self._gimbal_controller()
        if gc is None:
            return False
        mode = gc.status.mode.value
        if mode == "board_pwm":
            return gc.status.connected or \
                getattr(gc.board, "_send", None) is not None
        if mode == "rotctld":
            return bool(gc.status.connected)
        if mode == "manual":
            return True
        # OFFLINE 但 ai-sdr-mini WebSocket 已把板载通道注入进来 → 可激活
        return getattr(gc.board, "_send", None) is not None

    def _activate_gimbal_if_needed(self):
        """确保有可下发后端；OFFLINE 且板载通道在 → 激活 board_pwm。

        返回 None 表示无可用后端（调用方应诚实关闭跟随，不造假动作）。
        """
        gc = self._gimbal_controller()
        if gc is None or not self._gimbal_available():
            return None
        if gc.status.mode.value == "offline":
            try:
                gc.use_board()  # send_callable 已由 sdr_backend 注入
            except Exception:
                return None
        return gc

    def _sync_sky_gimbal_btn(self, on: bool) -> None:
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_gimbal_follow_checked"):
            sv.set_gimbal_follow_checked(on)

    def _refresh_gimbal_availability(self) -> None:
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_gimbal_available"):
            sv.set_gimbal_available(self._gimbal_available())

    def _pointing_station_trust(self) -> Dict:
        """云台指向用的站址可信度：**走 TX 同级严格口** ``trust_for_tx``。

        站址 (0,0)、显式海上坐标、缺坐标一律拒绝；只读的计算口径
        （``trust_for_calculation``）不能用于会动机械/会发射的动作。
        """
        from mbdsdr_ai.station import StationFix, trust_for_tx
        lat = getattr(self, "_observer_lat", None)
        lon = getattr(self, "_observer_lon", None)
        if lat is None or lon is None:
            return {"trusted": False,
                    "reasons": ["missing_coordinates（未设置站址，拒绝指向）"],
                    "warnings": []}
        source = "gnss" if getattr(self, "_observer_from_gnss", False) else "user"
        fix = StationFix(lat=float(lat), lon=float(lon), alt_m=0.0,
                         source=source, origin="main_window")
        return trust_for_tx(fix)

    # ---- 云台指令后台派发：GUI 线程绝不等云台应答 ------------------------
    def _gimbal_task_running(self) -> bool:
        """是否还有云台指令在后台执行（应答未回）。"""
        th = getattr(self, "_gimbal_task_thread", None)
        return th is not None and th.is_alive()

    def _drop_gimbal_task(self) -> None:
        """解除对在途任务的引用（线程是 daemon，不等也不杀）。"""
        self._gimbal_task = None
        self._gimbal_task_thread = None
        self._gimbal_pending_notified = False

    def _gimbal_dispatch_async(self, gc, cmd, ctx: Dict) -> bool:
        """后台线程执行 ``point_to_satellite``；GUI 线程只等 GRACE 收结果。

        ``ctx`` 是本拍的真相快照（真角/指令角/各阶段时刻），结果落地时
        仍用它记账，避免跨拍数据串台。返回 True 表示本拍已拿到结论并落地。
        """
        box: Dict = {}
        t0 = time.monotonic()

        def _run():
            try:
                box["res"] = gc.point_to_satellite(cmd[0], cmd[1])
            except Exception as e:  # 后端异常 = 指令未执行（原因原样上报）
                box["err"] = f"{e.__class__.__name__}: {e}"
                box["err_type"] = e.__class__.__name__

        th = threading.Thread(target=_run, name="gimbal-dispatch", daemon=True)
        self._gimbal_task = {"thread": th, "cmd": (float(cmd[0]), float(cmd[1])),
                             "ctx": ctx, "t0": t0, "box": box}
        self._gimbal_task_thread = th
        self._gimbal_pending_notified = False
        th.start()
        th.join(GIMBAL_DISPATCH_GRACE_S)
        return self._collect_gimbal_task(0.0)

    def _collect_gimbal_task(self, wait_s: float = GIMBAL_DISPATCH_GRACE_S) -> bool:
        """收取在途云台指令。最多等 ``wait_s``；超过 TIMEOUT 则合成超时并停机。

        返回 True 表示本拍已出结论（成功/失败/超时都已落地），False 表示
        指令还在途，调用方本拍放过（界面继续响应，不叠加新指令）。
        """
        task = getattr(self, "_gimbal_task", None)
        if task is None:
            return False
        th = task["thread"]
        if wait_s > 0 and th.is_alive():
            th.join(wait_s)
        elapsed_s = time.monotonic() - float(task["t0"])
        if th.is_alive():
            if elapsed_s < GIMBAL_DISPATCH_TIMEOUT_S:
                if not self._gimbal_pending_notified:
                    self._gimbal_pending_notified = True
                    self.statusBar().showMessage(
                        "云台指令等待应答中（后台执行，界面未阻塞）"
                        f" · {self.gimbal_accuracy_text()}", MSG_QUICK)
                return False
            self._drop_gimbal_task()
            self._apply_gimbal_result(
                task,
                {"dispatched": False, "pose_valid": False,
                 "error": f"超时（{elapsed_s:.1f}s 未返回应答）"},
                elapsed_s * 1000.0)
            return True
        box = task["box"]
        err = str(box.get("err") or "")
        if err:
            # 2 Hz 跟踪环里同一类异常会刷屏：按异常类型限流记日志，
            # 但原因原样进 res/周期记录/状态栏，不吞。
            _warn_throttled(f"gimbal_dispatch:{box.get('err_type') or 'unknown'}",
                            "云台指令异常（az=%.1f el=%.1f）：%s",
                            task["cmd"][0], task["cmd"][1], err)
        res = {"dispatched": False, "error": err} if err else box.get("res")
        res = res if isinstance(res, dict) else {}
        self._drop_gimbal_task()
        self._apply_gimbal_result(task, res, elapsed_s * 1000.0)
        return True

    def _apply_gimbal_result(self, task: Dict, res: Dict,
                             dispatch_ms: float) -> None:
        """把一条云台指令的结论落地：周期记录 / 误差统计 / 失败即停机。

        失败（未执行、异常、超时）必须明确停止并给原因；成功按姿态来源
        分桶记账，模拟回声永不计入机械精度。
        """
        from mbdsdr_ai.gimbal_follow import angular_separation_deg
        ctx = task.get("ctx") or {}
        az = float(ctx.get("truth_az") or 0.0)
        el = float(ctx.get("truth_el") or 0.0)
        cmd = ctx.get("cmd")
        effective = ctx.get("effective")
        t_cycle = float(ctx.get("t_cycle") or 0.0)
        t_pos = float(ctx.get("t_pos") or 0.0)
        t_plan = float(ctx.get("t_plan") or 0.0)
        t_cmd = float(ctx.get("t_cmd") or 0.0)
        # 真实拍差：本拍起点 → 结论落地时刻。旧实现两处都写死 0.5 s，
        # 累计时长变成「拍数 × 0.5s」，与实际跟踪频率/卡顿脱钩。
        elapsed_s = max(0.0, time.monotonic() - t_cycle) if t_cycle > 0 else 0.0
        rec = getattr(self, "_gimbal_error", None)
        res = res if isinstance(res, dict) else {}
        dispatched = bool(res.get("dispatched", False))
        note = str(res.get("note") or "")
        dispatch_ms = max(0.0, float(dispatch_ms))

        if cmd is not None and not dispatched:
            err_text = str(res.get("error") or "无应答/超时")
            self._gimbal_cycle_seq = getattr(self, "_gimbal_cycle_seq", 0) + 1
            self._last_gimbal_cycle = {
                "seq": self._gimbal_cycle_seq,
                "satellite_az": az, "satellite_el": el,
                "command_az": cmd[0], "command_el": cmd[1],
                "dispatched": False, "pose_valid": False,
                "pose_az": None, "pose_el": None, "pose_source": "",
                "error": err_text, "note": note,
                "cmd_error_deg": angular_separation_deg(az, el, cmd[0], cmd[1]),
                "pose_error_deg": None,
                "pos_ms": (t_pos - t_cycle) * 1000.0,
                "dispatch_ms": dispatch_ms,
                "total_ms": (time.monotonic() - t_cycle) * 1000.0,
            }
            if rec is not None:
                rec.record(az, el, cmd[0], cmd[1], elapsed_s=elapsed_s)
            self._stop_gimbal_follow(
                f"云台指令未执行（{err_text}），跟随已停止", important=True)
            return

        if effective is None:
            return
        pose_valid = bool(res.get("pose_valid"))
        pose_az = res.get("current_az") if pose_valid else None
        pose_el = res.get("current_el") if pose_valid else None
        # 姿态来源必须记账：真实回读（imu/rotctld）与假后端的「指令回声」
        # 是两种口径，后者的 0° 误差不代表机械精度。
        pose_source = str(res.get("pose_source") or (
            "unknown" if pose_valid else ""))
        errs = (rec.record(az, el, effective[0], effective[1],
                           pose_az=pose_az, pose_el=pose_el,
                           pose_source=pose_source,
                           elapsed_s=elapsed_s)
                if rec is not None else {})
        self._gimbal_cycle_seq = getattr(self, "_gimbal_cycle_seq", 0) + 1
        self._last_gimbal_cycle = {
            "seq": self._gimbal_cycle_seq,
            "satellite_az": az, "satellite_el": el,
            "command_az": effective[0], "command_el": effective[1],
            "dispatched": dispatched,
            "pose_valid": pose_valid,
            "pose_az": pose_az, "pose_el": pose_el,
            "pose_source": pose_source,
            "note": note,
            "cmd_error_deg": errs.get("cmd_error_deg"),
            "pose_error_deg": errs.get("pose_error_deg"),
            "pos_ms": (t_pos - t_cycle) * 1000.0,
            "cmd_ms": (t_cmd - t_plan) * 1000.0,
            "dispatch_ms": dispatch_ms,
            "total_ms": (time.monotonic() - t_cycle) * 1000.0,
        }
        # 天空视图的波束/十字/状态卡：只回写**这一拍真的有**的角，并按来源
        # 分档标注（实测 / 模拟 / 指令）。没有回读时画指令角但绝不标成实测。
        self._sync_sky_antenna_pointing(effective, pose_valid,
                                        pose_az, pose_el, pose_source)
        if note:
            # 越界夹取/归一必须让用户看见「已夹到 X°」，不许静默执行
            self.statusBar().showMessage(note, MSG_NORMAL)

    def _stop_gimbal_backend_bounded(self) -> str:
        """下发停机但最多等 GRACE；返回未确认原因（空串=已确认或无后端）。

        挂死的后端不得冻住 GUI：线程置 daemon，超时后由后台继续等。
        """
        try:
            gc = self._gimbal_controller()
        except Exception as e:
            err = str(e) or e.__class__.__name__
            _warn_throttled("gimbal_stop", "云台停机指令未确认：%s", err)
            return err
        if gc is None:
            return ""
        box: Dict = {}

        def _run():
            try:
                box["ok"] = gc.stop()
            except Exception as e:  # 停机失败必须留证，不能静默
                box["err"] = str(e) or e.__class__.__name__

        th = threading.Thread(target=_run, name="gimbal-stop", daemon=True)
        th.start()
        th.join(GIMBAL_DISPATCH_GRACE_S)
        if th.is_alive():
            return (f"停机指令已发出，{GIMBAL_DISPATCH_GRACE_S * 1000:.0f}ms "
                    "内未确认（后台继续等待）")
        err = str(box.get("err") or "")
        if err:
            _warn_throttled("gimbal_stop", "云台停机指令未确认：%s", err)
        return err

    def _stop_gimbal_follow(self, reason: str,
                            important: bool = False) -> None:
        """明确停止云台跟随：复位开关、整形器、下发停机，并把原因说清楚。"""
        self._gimbal_follow = False
        # 在途指令立即解除引用：停机后到达的应答不得再驱动任何动作
        self._drop_gimbal_task()
        # 天空图上的波束/十字/状态卡随之清空：停止跟随不留「假指向」。
        self._clear_sky_antenna_pointing()
        limiter = getattr(self, "_gimbal_limiter", None)
        if limiter is not None:
            limiter.reset()
        self._sync_sky_gimbal_btn(False)
        # 停机失败不能让开关卡死（状态已在上方复位），但原因必须留证并进上报，
        # 否则用户只看到「已停止」而不知道电机可能还在动。
        stop_err = self._stop_gimbal_backend_bounded()
        if stop_err:
            reason = f"{reason}（云台停机指令未确认：{stop_err}）"
        text = self.gimbal_accuracy_text()
        self._sync_gimbal_accuracy_ui(text)
        self.statusBar().showMessage(
            f"{reason} · {text}", MSG_IMPORTANT if important else MSG_NORMAL)

    def gimbal_accuracy_text(self) -> str:
        """用户可见的指向精度口径：不可报时必须写明原因，绝不渲染成 0°。

        口径唯一来源是 ``gimbal_tracking_report()``：``pose_*`` 只含真实回读；
        模拟执行/无回读时显示「不可报（原因）」，不显示「精度 0」。
        """
        rep = self.gimbal_tracking_report()
        summ = rep.get("pose_source_summary") or {}
        if summ.get("mechanical_accuracy_claimable"):
            return (f"指向精度：机械回读 {int(rep.get('pose_samples') or 0)} 样本，"
                    f"max {float(rep.get('pose_max_deg') or 0.0):.2f}° / "
                    f"mean {float(rep.get('pose_mean_deg') or 0.0):.2f}°")
        return f"指向精度：不可报（{summ.get('note') or '原因未知'}）"

    def _sync_gimbal_accuracy_ui(self, text: str) -> None:
        """把精度口径落到用户可见处（云台按钮 tooltip；不改布局/像素）。"""
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "set_gimbal_accuracy_text"):
            sv.set_gimbal_accuracy_text(text)

    def _sky_antenna_target_name(self) -> str:
        """云台跟随的目标名（写进天空视图的指向卡）。"""
        tracker = getattr(self, "_loop_sat_tracker", None)
        return str(getattr(tracker, "selected_name", "") or "")

    def _sync_sky_antenna_pointing(self, effective, pose_valid: bool,
                                   pose_az, pose_el, pose_source: str) -> None:
        """把云台指向回写到天空视图，**按来源分档**，不混口径。

        - ``imu`` / ``rotctld`` 回读 → 画实测角，标签「指向(实测)」；
        - ``simulated`` → 画模拟服务器回读角，标签「指向(模拟)」；
        - 无回读但有已下发的指令角 → 画指令角，标签「指向(指令)」。

        指令角是「我让它去哪」，不是「机械在哪」；没有回读时把它标成实测
        就是造假。两条信息都有时以回读为准（回读才是机械位置）。
        """
        sv = getattr(self, "sky_view", None)
        if sv is None or not hasattr(sv, "set_antenna_pointing"):
            return
        src = str(pose_source or "")
        if pose_valid and pose_az is not None and pose_el is not None:
            label = "simulated" if src == "simulated" else "readback"
            az, el = float(pose_az), float(pose_el)
        elif effective is not None:
            label = "command"
            az, el = float(effective[0]), float(effective[1])
        else:
            return
        sv.set_antenna_pointing(az, el, is_tracking=True,
                                target_name=self._sky_antenna_target_name(),
                                pointing_source=label)

    def _clear_sky_antenna_pointing(self) -> None:
        """跟随停止/后端离线：清掉指向，波束与十字不再留在图上。"""
        sv = getattr(self, "sky_view", None)
        if sv is not None and hasattr(sv, "clear_antenna_pointing"):
            sv.clear_antenna_pointing()

    def last_gimbal_cycle(self) -> Optional[Dict]:
        """最近一拍「卫星真角 → 指令角 → 姿态 → 耗时」原始数据。"""
        return dict(self._last_gimbal_cycle) if self._last_gimbal_cycle else None

    def gimbal_tracking_report(self) -> Dict:
        """过境全过程指向误差统计。

        来源**必须分栏**，不得用一个字段混报：
        - ``cmd_*``：指令角 vs 卫星真角（只证明死区/限速造成的指令滞后）；
        - ``pose_*``：**仅真实姿态回读**（IMU / rotctld 回读）vs 真角，
          这才是机械跟随精度的可用口径；
        - ``pose_error_by_source``：按来源分桶（readback / simulated / unknown /
          none）。假后端把「实际指向 = 指令」当回读时归 simulated，不进
          ``pose_*``，避免把 0.2° 指令残差当成云台机械精度。
        """
        rec = getattr(self, "_gimbal_error", None)
        rep = rec.stats() if rec is not None else {"samples": 0}
        rep["last_cycle"] = self.last_gimbal_cycle()
        rep["command_mode"] = "absolute_az_el"
        rep["command_error_source"] = "command_vs_truth"
        limiter = getattr(self, "_gimbal_limiter", None)
        if limiter is not None:
            rep["deadband_deg"] = limiter.deadband_deg
            rep["min_interval_s"] = limiter.min_interval_s
            rep["max_rate_deg_s"] = limiter.max_rate_deg_s
        by_src = rep.get("pose_error_by_source") or {}
        readback_n = int((by_src.get("readback") or {}).get("samples", 0))
        simulated_n = int((by_src.get("simulated") or {}).get("samples", 0))
        if readback_n > 0:
            note = "姿态样本来自真实回读，pose_* 才可作为机械跟随精度"
        elif simulated_n > 0:
            note = ("姿态样本来自模拟执行（实际指向=指令回声），pose_* 不构成"
                    "机械精度；本轮只有指令侧滞后可报")
        else:
            note = "无姿态回读样本，机械跟随精度未知"
        rep["pose_source_summary"] = {
            "readback_samples": readback_n,
            "simulated_samples": simulated_n,
            "mechanical_accuracy_claimable": readback_n > 0,
            "note": note,
        }
        return rep

    def _on_sky_gimbal_follow_toggled(self, on: bool):
        """天空图「云台跟随」开关：确认后端可用后随跟踪环同拍驱动。"""
        if not on:
            was_on = self._gimbal_follow
            self._gimbal_follow = False
            self._drop_gimbal_task()
            limiter = getattr(self, "_gimbal_limiter", None)
            if limiter is not None:
                limiter.reset()
            # 关开关即清指向：天空图不得留着上一拍的波束/十字。
            self._clear_sky_antenna_pointing()
            if was_on:
                # 用户主动解锁：下发停机（固件负值=释放），不留持续指令。
                # 有界等待：慢/挂死后端不得让「关开关」这个点击卡住界面。
                stop_err = self._stop_gimbal_backend_bounded()
                if stop_err:
                    self.statusBar().showMessage(
                        f"云台跟随已关闭，但停机未确认：{stop_err}", MSG_NORMAL)
            return
        if not self._sat_tracking:
            self.statusBar().showMessage(
                "先按「🎯 跟踪」开始闭环跟踪，再开云台跟随", MSG_NORMAL)
            self._sync_sky_gimbal_btn(False)
            return
        gc = self._activate_gimbal_if_needed()
        if gc is None:
            self.statusBar().showMessage(
                "无可用旋转器：请连接 ai-sdr-mini，或在 AI 对话里配置 rotctld",
                MSG_NORMAL)
            self._sync_sky_gimbal_btn(False)
            return
        trust = self._pointing_station_trust()
        if not trust.get("trusted"):
            reasons = "；".join(trust.get("reasons") or []) or "站址不可信"
            self._stop_gimbal_follow(
                f"站址不可信，拒绝云台指向：{reasons}", important=True)
            return
        self._gimbal_follow = True
        # 新会话：丢弃上一轮可能残留的在途任务引用（线程为 daemon，不等不杀），
        # 避免旧目标的应答在新会话里被误记账。
        self._drop_gimbal_task()
        limiter = getattr(self, "_gimbal_limiter", None)
        if limiter is not None:
            limiter.reset()  # 新会话首拍给完整指向，不做插值
        self._sync_sky_gimbal_btn(True)
        text = self.gimbal_accuracy_text()
        self._sync_gimbal_accuracy_ui(text)
        self.statusBar().showMessage(
            f"云台跟随已开启（{gc.status.backend_info}） · {text}", MSG_NORMAL)

    # ------------------------------------------------------------------
    # 全天模式（天空视图独立 ViewState / 立体投影 160°）
    # ------------------------------------------------------------------
    def _build_all_sky_toggle(self) -> None:
        """在天空页左下角 sky 按钮排上方放「全天」开关。

        状态一律从 sky_view 读（all_sky_active / all_sky_mode_changed），
        按钮不自己留一份布尔；A 键的动作也挂到天空视图作用域内，与视图内
        按 A 完全同源。
        """
        sv = getattr(self, "sky_view", None)
        if sv is None or not hasattr(sv, "set_all_sky_mode"):
            return
        btn = QPushButton("看整片天", sv)
        btn.setCheckable(True)
        btn.setToolTip(
            "把镜头拉远，一次看到整片天空（键盘 A；按 Esc 退回）")
        t = tokens()
        btn.setStyleSheet(
            "QPushButton { background: " + t.COLORS["card_2"] + "; color: "
            + t.text("primary") + ";"
            " border:none; padding:4px 10px; border-radius:3px; }"
            "QPushButton:hover { background: " + t.COLORS["card_hover"] + "; }"
            "QPushButton:checked { background: " + t.COLORS["accent"]
            + "; color: " + t.COLORS["bg_dark"] + "; }")
        btn.clicked.connect(self._on_all_sky_btn_clicked)
        self._all_sky_btn = btn
        if hasattr(sv, "all_sky_mode_changed"):
            sv.all_sky_mode_changed.connect(self._on_all_sky_mode_changed)
        act = getattr(self, "_all_sky_action", None)
        if act is not None:
            # WidgetWithChildrenShortcut + 挂到天空视图：只在天空图上按 A 生效
            sv.addAction(act)
        self._position_all_sky_btn()
        self._sync_all_sky_ui(bool(getattr(sv, "all_sky_active", False)))
        # 主界面不再常驻这颗按钮：它原本浮在左下信息卡上方，把「星空」
        # 和「天色」两行直接盖掉（用户原话「那一行字儿都被切掉了」）。
        # 视野状态改由天空底部角标用中文说明，A 键 / 菜单动作照旧可用。
        # 对象保留，供设置/详细模式与契约测试按属性名取用。
        btn.hide()

    def _position_all_sky_btn(self) -> None:
        """贴在那排 sky 按钮正上方（左下角），随天空视图尺寸变化。"""
        btn = getattr(self, "_all_sky_btn", None)
        sv = getattr(self, "sky_view", None)
        if btn is None or sv is None:
            return
        try:
            h = 26
            w = max(btn.sizeHint().width(), 118)
            y = max(12, sv.height() - 26 - 12 - h - 6)
            btn.setGeometry(12, y, w, h)
            btn.raise_()
        except Exception:
            pass

    def _sync_all_sky_ui(self, active: bool) -> None:
        """视图状态 → 按钮/菜单（单向真相源，禁回环）。"""
        btn = getattr(self, "_all_sky_btn", None)
        if btn is not None:
            btn.blockSignals(True)
            btn.setChecked(bool(active))
            btn.setText("正在看整片天" if active else "看整片天")
            btn.blockSignals(False)
            self._position_all_sky_btn()
        act = getattr(self, "_all_sky_action", None)
        if act is not None:
            act.blockSignals(True)
            act.setChecked(bool(active))
            act.blockSignals(False)

    @Slot(bool)
    def _on_all_sky_mode_changed(self, active: bool) -> None:
        self._sync_all_sky_ui(active)

    def _on_all_sky_btn_clicked(self, checked: bool) -> None:
        sv = getattr(self, "sky_view", None)
        if sv is not None:
            sv.set_all_sky_mode(bool(checked))

    def _on_all_sky_action_triggered(self, checked: bool) -> None:
        # 焦点在哪，局部优先：频谱获焦时 A 归频谱的局部 AM（Qt 已按
        # WidgetShortcut 派发），全局动作不得再改天空状态。这里兜底
        # 处理快捷键歧义/菜单调用，并恢复菜单勾选为真实状态。
        if owns_local_shortcuts(_focus_widget()):
            sv = getattr(self, "sky_view", None)
            self._sync_all_sky_ui(
                bool(getattr(sv, "all_sky_active", False)) if sv else False)
            return
        sv = getattr(self, "sky_view", None)
        if sv is None:
            return
        if checked and getattr(self, "_app_mode", "ide") != "planetarium":
            # 从菜单进入时把天空页带到前台，否则状态改了却看不见效果
            try:
                idx = self.left_tab.indexOf(sv)
                if idx >= 0:
                    self.left_tab.setCurrentIndex(idx)
            except Exception:
                pass
        sv.set_all_sky_mode(bool(checked))

    def _long_operation_in_flight(self) -> str:
        """正在进行的可取消长操作：``scan`` / ``identify`` / ``replay`` / 空串。"""
        sp = getattr(self, "scanner_panel", None)
        worker = getattr(sp, "_worker", None)
        if worker is not None and worker.isRunning():
            return "scan"
        mp = getattr(self, "modulation_panel", None)
        worker = getattr(mp, "_worker", None)
        if worker is not None and worker.isRunning():
            return "identify"
        load = getattr(self, "_replay_load_thread", None)
        if (getattr(self, "_replay_iq", None) is not None
                or getattr(self, "_replay_timer", None) is not None
                or (load is not None and load.is_alive())):
            return "replay"
        return ""

    def _cancel_long_operation(self) -> bool:
        """Esc 取消进行中的长操作：扫频 → 识别 → 回放，一次只取消一件。"""
        kind = self._long_operation_in_flight()
        if not kind:
            return False
        if kind == "scan":
            self.scanner_panel._on_cancel_clicked()
            self.statusBar().showMessage("正在取消扫频…", MSG_NORMAL)
        elif kind == "identify":
            self.modulation_panel.cancel_identify()
            self.statusBar().showMessage(
                "已取消识别（本次结果作废）", MSG_NORMAL)
        else:  # replay
            self._stop_replay()
            self.statusBar().showMessage("已取消回放", MSG_NORMAL)
        return True

    def _handle_escape_layer(self) -> bool:
        """Esc 分层：先退全天（仍在星象仪模式），再退星象仪模式，最后取消长操作。

        覆盖层（右栏浮层）在事件过滤器里先拦，轮不到这里；口径见帮助页
        ``help_panel.ESCAPE_LAYER_NOTE``（唯一一份文案）。
        """
        sv = getattr(self, "sky_view", None)
        if sv is not None and bool(getattr(sv, "all_sky_active", False)):
            sv.set_all_sky_mode(False)
            self.statusBar().showMessage(
                "已退出全天模式（Esc 再按一次退出星象仪模式）", MSG_NORMAL)
            return True
        if getattr(self, "_app_mode", "ide") == "planetarium":
            self._exit_planetarium()
            self.statusBar().showMessage("已退出星象仪模式", MSG_NORMAL)
            return True
        if self._cancel_long_operation():
            return True
        return False

    def keyPressEvent(self, event):  # noqa: N802 (Qt 命名)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            if self._handle_escape_layer():
                event.accept()
                return
        super().keyPressEvent(event)


    def _on_toolbar_mode_selected(self, mode: str):
        """工具栏模式下拉 → 走控制面板既有信号链（真实切解调 + VFO 带宽）。

        直接改 control_panel.mode_combo 文本（不 blockSignals），让其内部
        currentTextChanged → ControlPanel._on_mode_changed → mode_changed →
        MainWindow._on_mode_changed 整条链按原样触发，不绕过后端下发。
        """
        cp = getattr(self, "control_panel", None)
        if cp is None or not hasattr(cp, "mode_combo"):
            return
        target = (mode or "FM").upper()
        if cp.mode_combo.currentText().upper() != target:
            cp.mode_combo.setCurrentText(target)

    def _on_toolbar_volume_changed(self, value: int):
        """工具栏音量(0-100) → 控制面板 volume_slider(0-100)，同一人类量纲 1:1。"""
        cp = getattr(self, "control_panel", None)
        if cp is None or not hasattr(cp, "volume_slider"):
            return
        target = int(max(0, min(100, value)))
        if cp.volume_slider.value() != target:
            cp.volume_slider.setValue(target)

    def _on_toolbar_mute_toggled(self, checked: bool):
        """静音按钮：按下音量归零，再按恢复到上次音量（复用既有音量链）。"""
        if checked:
            self._toolbar_vol_prev = self.toolbar_volume.value()
            self.toolbar_volume.setValue(0)
        else:
            self.toolbar_volume.setValue(
                int(getattr(self, "_toolbar_vol_prev", 48)))

    # ------------------------------------------------------------------
    # 窗口几何 + 坞布局持久化（QSettings）
    # ------------------------------------------------------------------
    def _restore_window_state(self):
        self._pending_column_sizes = None
        s = QSettings("MBDSDR", "Desktop")
        geom = s.value("window_geometry")
        if geom is not None:
            self.restoreGeometry(geom)
        # 三栏固定 QSplitter 布局后，QDockWidget 停靠体系与布局预设已弃用：
        # 不再 restoreState / apply_preset（否则旧 preset 会把天空页签搬进已
        # 弃用的浮窗 dock）。仅恢复窗口几何。
        # splitter 比例也持久化一份（供下次启动复位初始比例）。
        # 版本门（均分死黑事故）：旧权重时代（stretch 0/1/0，中栏吃弹性）
        # 持久化的比例会把新默认盖回去——非当前版本标记的存量一律弃用，
        # 回退到新权重默认 [392,300,300]；用户在本版本下拖动后才再持久化。
        sizes = s.value("three_column_sizes")
        try:
            ver = int(s.value("three_column_layout_version", 0) or 0)
        except (TypeError, ValueError):
            ver = 0
        if sizes is not None and ver >= self._THREE_COLUMN_LAYOUT_VERSION \
                and getattr(self, "_main_splitter", None) is not None:
            self._restore_three_column_sizes(sizes)

    #: 三栏默认宽度（左/中/右）：与构造期 setSizes 同一口径。
    _DEFAULT_THREE_COLUMN_SIZES = (470, 330, 320)

    def _three_column_structure(self, sizes):
        """结构校验：判断这是不是一组可用的三栏宽度（不看窗口多大）。

        返回 ``(vals, reason)``，``vals is None`` 表示结构非法。
        「总量超出可用宽」**不**算结构错误——那通常是换了屏幕（3440 上
        拖好、拔线回笔记本），由 _scale_three_column_sizes 等比缩放解决。
        """
        if not isinstance(sizes, (list, tuple)):
            return None, f"不是三元素序列（{type(sizes).__name__}）"
        try:
            vals = [int(v) for v in sizes]
        except (TypeError, ValueError, OverflowError):
            return None, f"含非整数项（原值={sizes!r}）"
        if len(vals) != 3:
            return None, f"长度≠3（实际 {len(vals)}）"
        if any(v <= 0 for v in vals):
            return None, f"存在 ≤0 的栏宽（{vals}）"
        # 任何一栏连 48px 图标条都放不下，就不是「三栏展开宽度」——
        # 这类值只会是把坏分配存回去的产物（见 _restore_three_column_sizes
        # 的比例归一注释），按结构非法回默认，不让它继续污染展开基准。
        if any(v < self._RIGHT_STRIP_W for v in vals):
            return None, f"存在 < {self._RIGHT_STRIP_W}px 的栏宽（{vals}）"
        return vals, ""

    def _three_column_min_widths(self) -> list:
        """各栏硬下限：显式 minimumWidth 优先，否则取布局最小尺寸。"""
        sp = self._main_splitter
        mins = []
        for i in range(3):
            w = sp.widget(i)
            m = int(w.minimumWidth())
            if m <= 0:
                m = int(w.minimumSizeHint().width())
            mins.append(max(0, m))
        return mins

    def _scale_three_column_sizes(self, vals, avail):
        """把三栏宽度等比缩放到可用内容宽；返回 ``(widths, reason)``。

        不丢比例：按 ``v * avail / total`` 缩放，取整误差补到最宽栏，
        保证三栏和恰好等于 ``avail``。只有缩放后确实有栏低于该栏硬下限
        才判不可落地（此时返回 ``None`` + 原因，由调用方回默认）。
        """
        total = sum(vals)
        if total <= avail:
            return list(vals), ""
        scaled = [max(1, int(round(v * avail / total))) for v in vals]
        diff = avail - sum(scaled)
        if diff:
            top = max(range(3), key=lambda i: scaled[i])
            scaled[top] += diff
        mins = self._three_column_min_widths()
        short = [f"第{i + 1}栏 {scaled[i]} < 下限 {mins[i]}"
                 for i in range(3) if scaled[i] < mins[i]]
        if short:
            return None, "；".join(short)
        return scaled, ""

    def _decode_three_column_state(self, raw):
        """把 ``QSplitter.saveState()`` 的字节解成三栏宽度（保比例）。

        直接 restore 到主 splitter 会被当前几何夹取、再按 stretch 权重
        重新分配，比例就丢了。这里用一个足够宽、无 stretch 权重的临时
        splitter 解码：Qt 会按存储比例铺满，宽度只影响绝对值、不影响比例。
        """
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QSplitter, QWidget
        tmp = QSplitter(Qt.Horizontal)
        try:
            for _ in range(3):
                tmp.addWidget(QWidget())
            tmp.resize(100000, 100)
            if not tmp.restoreState(raw):
                return None
            return [int(v) for v in tmp.sizes()]
        except Exception:  # noqa: BLE001 - 脏字节按不可用处理
            return None
        finally:
            tmp.deleteLater()

    def _apply_pending_column_sizes(self) -> None:
        """上屏后按真实可用内容宽落地存储的三栏比例（只做一次）。"""
        pending = getattr(self, "_pending_column_sizes", None)
        if not pending:
            return
        sp = getattr(self, "_main_splitter", None)
        if sp is None:
            return
        # 可用内容宽 = splitter 宽 - 两条手柄；不能把 splitter 宽当三栏之和，
        # 否则 setSizes 会多出 2×handleWidth，Qt 再按 stretch 缩回去。
        avail = int(sp.width()) - int(sp.handleWidth()) * 2
        if avail <= 0:
            avail = int(self.width())
        if avail <= 0:
            return
        self._pending_column_sizes = None
        widths, reason = self._scale_three_column_sizes(pending, avail)
        # 程序化落地不算「用户拖动」：屏蔽 splitterMoved，否则收窄记忆会
        # 被归一化后的宽度覆盖（右栏原宽就此作废）。
        sp.blockSignals(True)
        try:
            if widths is None:
                logger.warning(
                    "三栏比例无法落地（原值=%r，可用宽=%d）：%s；改用默认三栏 %r",
                    pending, avail, reason,
                    list(self._DEFAULT_THREE_COLUMN_SIZES))
                sp.setSizes(list(self._DEFAULT_THREE_COLUMN_SIZES))
            else:
                if widths != list(pending):
                    logger.info(
                        "三栏比例超出可用宽度（原值=%r，可用宽=%d）：等比缩放为 %r",
                        pending, avail, widths)
                sp.setSizes(widths)
        finally:
            sp.blockSignals(False)

    # ------------------------------------------------------------------
    # 右栏窄宽收窄（用户裁定候选 A）：内容宽不足时右栏收成 48px 图标条
    # ------------------------------------------------------------------
    #: 窄条宽度 = 44（touch_manager.TOUCH_TARGET_MIN，对标 Apple HIG 44pt）
    #: + 左右各 2px 余量（与星象仪浮层宽度注释同一口径：「留 2px 余量」）。
    #: 4 < 触控手柄 10，命中区不会压过 splitter handle。
    _RIGHT_STRIP_W = 48

    def _right_content_width(self) -> int:
        """三栏真实可用宽 = splitter 宽 − 2×handleWidth（口径同落地函数）。"""
        sp = getattr(self, "_main_splitter", None)
        if sp is None:
            return 0
        return max(0, int(sp.width()) - int(sp.handleWidth()) * 2)

    @staticmethod
    def _right_should_collapse(content_width: int, breakpoint: int) -> bool:
        """收窄判定（纯函数）：内容宽严格小于断点才收窄，等于时够放三栏。"""
        return 0 < content_width < breakpoint

    def _build_right_strip(self) -> QWidget:
        """48px 图标条：只保留连接状态灯 / 录音键 / 展开入口。"""
        strip = QFrame()
        strip.setObjectName("rightCollapseStrip")
        strip.setFixedWidth(self._RIGHT_STRIP_W)
        strip.setAttribute(Qt.WA_StyledBackground, True)
        strip.setStyleSheet(
            "QFrame#rightCollapseStrip {"
            f" background-color: {self._tok('card_1', '#1f1f1f')};"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            " border-radius: 8px; }"
            "QToolButton { border: none; background: transparent; }")
        lay = QVBoxLayout(strip)
        lay.setContentsMargins(2, 2, 2, 2)   # 44 + 2×2 = 48
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignTop)

        self.right_strip_lamp = QToolButton()
        self.right_strip_lamp.setObjectName("rightStripLamp")
        self.right_strip_lamp.setFixedSize(44, 44)
        self.right_strip_lamp.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.right_strip_lamp.clicked.connect(self._toggle_right_overlay)

        self.right_strip_record = QToolButton()
        self.right_strip_record.setObjectName("rightStripRecord")
        self.right_strip_record.setFixedSize(44, 44)
        self.right_strip_record.setCheckable(True)
        self.right_strip_record.clicked.connect(self._toggle_record)

        self.right_strip_expand = QToolButton()
        self.right_strip_expand.setObjectName("rightStripExpand")
        self.right_strip_expand.setFixedSize(44, 44)
        self.right_strip_expand.setText("◀")
        self.right_strip_expand.setAccessibleName("展开右栏")
        self.right_strip_expand.setToolTip("展开右栏面板（临时浮层，Esc 关闭）")
        self.right_strip_expand.clicked.connect(self._toggle_right_overlay)

        for btn in (self.right_strip_lamp, self.right_strip_record,
                    self.right_strip_expand):
            lay.addWidget(btn)
        self._sync_right_strip_link(False)
        self._sync_right_strip_record()
        return strip

    def _sync_right_strip_link(self, connected: bool) -> None:
        """状态灯只说真话：颜色 + 可访问名 + tooltip 同时更新。"""
        lamp = getattr(self, "right_strip_lamp", None)
        if lamp is None:
            return
        state = "已连接" if connected else "未连接"
        lamp.setText("●")
        lamp.setStyleSheet(
            "QToolButton#rightStripLamp { border: none;"
            f" color: {self._tok('success' if connected else 'disabled_gray', '#599788')};"
            " font-size: " + qss_font_size(18) + "; }")
        lamp.setAccessibleName(f"连接状态：{state}")
        lamp.setToolTip(f"连接状态：{state}（点击展开右栏）")

    def _sync_right_strip_record(self) -> None:
        """录音键的可访问状态：不靠红点，读屏也能知道在不在录。"""
        btn = getattr(self, "right_strip_record", None)
        if btn is None:
            return
        rec = bool(getattr(self, "_recording", False))
        btn.setChecked(rec)
        btn.setText("■" if rec else "●")
        btn.setAccessibleName("录音")
        btn.setAccessibleDescription("录制中" if rec else "未录制")
        btn.setToolTip("停止录音（录制中）" if rec else "开始录音")
        btn.setStyleSheet(
            "QToolButton#rightStripRecord { border: none;"
            f" color: {self._tok('danger', '#B85C5C') if rec else self._tok('text_primary', '#FFFFFF')};"
            " font-size: " + qss_font_size(16) + "; }")

    def _schedule_right_column_mode_update(self) -> None:
        """把收窄判定推迟到本次 resize 落地之后。

        resizeEvent 里直接判定会读到**尚未重排**的三栏尺寸（实测 852 时
        读到 [286,240,326]，Qt 落定后是 [268,245,339]），一旦用这个值
        当基准，宽窗恢复时整条分布都会和旧版差十几像素，5 张基线全部漂移。
        """
        if getattr(self, "_mode_update_pending", False):
            return
        self._mode_update_pending = True
        # 三参重载把主窗作为 receiver：C++ 主窗销毁时 Qt 自动取消该次投递。
        # 只传 bound method 会让排队事件继续持有 Python 回调，删除后打到死对象。
        QTimer.singleShot(0, self, self._run_right_column_mode_update)

    def _run_right_column_mode_update(self) -> None:
        self._mode_update_pending = False
        self._update_right_column_mode()

    def _update_right_column_mode(self) -> None:
        """按内容宽切换右栏展开/窄条（唯一入口，幂等；未上屏不动）。"""
        breakpoint = getattr(self, "_right_collapse_breakpoint", 0)
        if breakpoint <= 0 or not self.isVisible():
            return
        if getattr(self, "_main_splitter", None) is None:
            return
        want = self._right_should_collapse(
            self._right_content_width(), breakpoint)
        if want == getattr(self, "_right_collapsed", False):
            if not want:
                # 展开态每次落地都把 Qt 的真实分配记成基准：窗口变宽后
                # 左:中比例会随 sizeHint 微调，收窄/展开来回应保住它。
                sizes = [int(v) for v in self._main_splitter.sizes()]
                if len(sizes) == 3 and all(v > self._RIGHT_STRIP_W
                                           for v in sizes):
                    self._expanded_column_sizes = sizes
            return
        if want:
            self._collapse_right_column()
        else:
            self._expand_right_column_inline()

    def _collapse_right_column(self) -> None:
        # 收窄发生在内容宽 < 断点的窗口上，此刻三栏已被 Qt 压到下限，
        # [286,240,326] 这种比例不是宽窗的自然分配——记成基准会把
        # 0.5437 当默认左:中比例，展开后 5 张基线全部漂移。基准只由
        # 展开态落地（_update_right_column_mode）与用户拖动维护。
        self._close_right_overlay()
        self._right_collapsed = True
        self._right_stack.setCurrentWidget(self.right_strip)
        # QStackedLayout 的 minimumSizeHint 取所有页的最大值（实测仍是 326），
        # 只有显式 minimumWidth 才能让 splitter 真的收到 48。
        self._right_stack_host.setMinimumWidth(self._RIGHT_STRIP_W)
        self._apply_strip_sizes()
        logger.info(
            "右栏收窄：内容宽=%d < 断点 %d，第三栏 %dpx 图标条（记忆右栏宽=%s）",
            self._right_content_width(), self._right_collapse_breakpoint,
            self._RIGHT_STRIP_W,
            (self._expanded_column_sizes or ["默认"])[2])

    def _apply_strip_sizes(self) -> None:
        """让出的 278px 按原左:中比例分给左/中，不改窗口最小宽。"""
        sp = self._main_splitter
        avail = self._right_content_width()
        if avail <= 0:
            return
        rest = max(1, avail - self._RIGHT_STRIP_W)
        base = self._expanded_column_sizes or list(
            self._DEFAULT_THREE_COLUMN_SIZES)
        total = max(1, base[0] + base[1])
        left = int(round(rest * base[0] / total))
        mins = self._three_column_min_widths()
        left = max(mins[0], min(left, rest - mins[1]))
        sp.blockSignals(True)
        try:
            sp.setSizes([left, rest - left, self._RIGHT_STRIP_W])
        finally:
            sp.blockSignals(False)

    def _expand_right_column_inline(self) -> None:
        """内容宽够放下三栏时内联恢复；宽度取持久化/上次拖动的三值。"""
        sp = self._main_splitter
        avail = self._right_content_width()
        self._close_right_overlay()
        self._right_collapsed = False
        self._right_stack.setCurrentWidget(self._right_col)
        # 还原成「显式最小宽 0」，splitter 才会重新按右栏 326 的 minimumSizeHint 兜底。
        self._right_stack_host.setMinimumWidth(0)
        base = [int(v) for v in (self._expanded_column_sizes
                                 or self._DEFAULT_THREE_COLUMN_SIZES)]
        mins = self._three_column_min_widths()
        # 复刻收窄上线前 Qt 的分配结果（实测 HEAD：1000→[391,275,326]、
        # 1600→[744,522,326]、1920→[932,654,326]）：右栏 stretch=0、停在
        # 自身宽度（不低于其硬下限），左/中按基准三值里的比例切分剩余宽度。
        # 「按当前收窄几何比例分」会得到 [688,578,326]，宽窗 5 张基线整体漂移。
        right = max(base[2], mins[2])
        rest = max(1, avail - right)
        pool = max(1, base[0] + base[1])
        left = int(round(rest * base[0] / pool))
        left = max(mins[0], min(left, rest - mins[1]))
        widths = [left, rest - left, right]
        sp.blockSignals(True)
        try:
            sp.setSizes(widths)
        finally:
            sp.blockSignals(False)
        logger.info("右栏展开：内容宽=%d，基准三值=%r → %r",
                    avail, base, widths)

    def _on_main_splitter_moved(self, _pos: int, _index: int) -> None:
        """展开态拖动即记住三值；收窄态的 48 绝不写进记忆。"""
        if getattr(self, "_right_collapsed", False):
            return
        sizes = [int(v) for v in self._main_splitter.sizes()]
        if len(sizes) == 3 and all(v > 0 for v in sizes):
            self._expanded_column_sizes = sizes

    # ---- 收窄态下的一键展开：临时浮层（不持久化、不动 three_column_sizes）----
    def _toggle_right_overlay(self) -> None:
        if self._right_overlay is not None and self._right_overlay.isVisible():
            self._close_right_overlay()
            return
        if getattr(self, "_right_collapsed", False):
            self._open_right_overlay()

    def _open_right_overlay(self) -> None:
        """把整根右栏临时搬进贴右缘的浮层：不改 splitter 尺寸。

        内容宽 < 978 时内联展开物理上不可行（404+240+326 = 970 > 可用宽），
        Qt 会把刚展开的栏再压回去。浮层是唯一能真的看到整根右栏的方式。
        """
        if self._right_overlay is not None:
            return
        host = self.centralWidget() or self
        ov = QFrame(host)
        ov.setObjectName("rightOverlay")
        ov.setFrameShape(QFrame.NoFrame)
        ov.setAttribute(Qt.WA_StyledBackground, True)
        # 不抢焦点：浮层本身不接受焦点，也不主动 setFocus。
        ov.setFocusPolicy(Qt.NoFocus)
        ov.setStyleSheet(
            "QFrame#rightOverlay {"
            f" background-color: {self._tok('card_2', '#2b2c2f')};"
            f" border: 1px solid {self._tok('gray_400', '#585c63')};"
            " border-radius: 10px; }")
        lay = QVBoxLayout(ov)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        head = QHBoxLayout()
        title = QLabel("右栏")
        close = QToolButton()
        close.setText("收起 ›")
        close.setAccessibleName("收起右栏")
        close.setToolTip(
            "收起右栏浮层，回到右栏边缘的窄条；需要时再点窄条展开，也可以按 Esc 收起")
        close.clicked.connect(self._close_right_overlay)
        head.addWidget(title, 1)
        head.addWidget(close)
        lay.addLayout(head)
        self._right_stack.removeWidget(self._right_col)
        self._right_col.setParent(ov)
        lay.addWidget(self._right_col, 1)
        # right_col 作为 QStackedLayout 的非当前页被显式 hide()，removeWidget +
        # reparent 不会把 hidden 状态复位；只 show() 浮层也递归不到它，结果浮层
        # 里只剩「收起」，整根右栏（含增益）键盘和鼠标都进不去。这里补一次 show()。
        self._right_col.show()
        self._right_overlay = ov
        self._position_right_overlay()
        ov.show()
        ov.raise_()
        self._right_strip_expanded = True

    def _position_right_overlay(self) -> None:
        ov = getattr(self, "_right_overlay", None)
        sp = getattr(self, "_main_splitter", None)
        if ov is None or sp is None or not ov.isVisible():
            return
        host = ov.parentWidget() or self
        origin = sp.mapTo(host, QPoint(0, 0))
        want = int((self._expanded_column_sizes
                    or self._DEFAULT_THREE_COLUMN_SIZES)[2])
        width = max(260, min(want, max(260, self.width() - 80)))
        ov.setGeometry(origin.x() + sp.width() - width, origin.y(),
                       width, max(120, sp.height()))

    def _close_right_overlay_if_open(self) -> bool:
        ov = getattr(self, "_right_overlay", None)
        if ov is None or not ov.isVisible():
            return False
        self._close_right_overlay()
        return True

    def _close_right_overlay(self) -> None:
        ov = getattr(self, "_right_overlay", None)
        if ov is None:
            return
        self._right_overlay = None
        self._right_strip_expanded = False
        lay = ov.layout()
        if lay is not None:
            lay.removeWidget(self._right_col)
        self._right_col.setParent(self._right_stack_host)
        self._right_stack.insertWidget(0, self._right_col)
        if getattr(self, "_right_collapsed", False):
            self._right_stack.setCurrentWidget(self.right_strip)
        else:
            self._right_stack.setCurrentWidget(self._right_col)
        ov.hide()
        ov.deleteLater()

    @staticmethod
    def _encode_three_column_sizes(widths) -> Optional[bytes]:
        """把三栏宽度编码成 ``saveState()`` 字节，不动主 splitter 的几何。

        收窄态若直接在主 splitter 上 ``setSizes(展开值)``，会被当前可用宽
        夹取（852 装不下 1130，Qt 会压缩左栏），存回去的就不是用户那两个值
        ——正好把右栏原宽作废。临时 splitter 足够宽、无 stretch 权重，
        写进去的宽度原样保留。
        """
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtWidgets import QSplitter, QWidget
        tmp = QSplitter(_Qt.Horizontal)
        try:
            for _ in range(3):
                cell = QWidget()
                cell.setMinimumWidth(0)
                tmp.addWidget(cell)
            total = max(3, sum(int(v) for v in widths))
            tmp.resize(total + tmp.handleWidth() * 2, 100)
            tmp.setSizes([int(v) for v in widths])
            return tmp.saveState()
        except Exception:  # noqa: BLE001 - 编码失败按不可保存处理
            return None
        finally:
            tmp.deleteLater()

    def _restore_three_column_sizes(self, sizes) -> None:
        """读入三栏比例：结构非法回默认（warning），合法则上屏后归一化。"""
        sp = self._main_splitter
        original = sizes
        vec = None
        if isinstance(sizes, (list, tuple)):
            try:
                vec = [int(v) for v in sizes]
            except (TypeError, ValueError, OverflowError):
                vec = None
        else:
            # 正常格式是 QSplitter.saveState() 的 QByteArray。saveState 只存
            # **比例**：还原时按当时 splitter 的宽分配，所以解出来的是被放大
            # 的绝对值（实测 [43943, 30894, 25155]，解于 100000 宽画布）。
            # 旧实现把它当真实宽度记成 _expanded_column_sizes，收窄后再展开
            # 时 right=max(base[2], …) 取到 9 万级 → 全部余量塞进右栏、左栏
            # 停在 260，横幅永远窄形态（2026-11-17 全量套件实测）。这里按
            # 默认三栏总量归一，只保留比例。
            vec = self._decode_three_column_state(sizes)
            if vec is not None:
                total = sum(vec)
                if total > 0:
                    ref = sum(self._DEFAULT_THREE_COLUMN_SIZES)
                    vec = [max(1, int(round(v * ref / total))) for v in vec]
        vals, reason = (None, "无法解析存储值") if vec is None else \
            self._three_column_structure(vec)
        if vals is None:
            logger.warning(
                "三栏比例存储值不可用（原值=%r）：%s；忽略存储值，改用默认三栏 %r",
                original, reason, list(self._DEFAULT_THREE_COLUMN_SIZES))
            sp.setSizes(list(self._DEFAULT_THREE_COLUMN_SIZES))
            return
        # 持久化的三值先原样记住（含右栏 326）：收窄发生在上屏之后，
        # 归一化只影响本次落地几何，绝不能改写这份记忆——否则窄窗口下
        # 归一化把右栏压到下限以下回默认，用户存的原宽就真被作废了。
        self._expanded_column_sizes = list(vals)
        # 构造期拿不到三栏的真实可用宽（窗口未上屏，splitter 还是初始几何），
        # 先只记下比例；等 _fit_window_to_screen 按真实宽度落地。否则窗口
        # 随后被夹进屏幕时，Qt 会按 stretch 权重重新分配，比例走样。
        self._pending_column_sizes = vals
        if self.isVisible():
            self._apply_pending_column_sizes()

    # 版本 5（2026-11-10）：默认比例改为「左 520 / 中 360 / 右 380」并把增量
    # 优先给左栏（左 ≥ 中为硬规则，中栏空态地图不许吃成主区）；version 4 的
    # saveState 会带回旧的 [426,466,380]（中栏压过左栏），存量一律弃用，
    # 用户在本版本拖动后才重新持久化。
    _THREE_COLUMN_LAYOUT_VERSION = 5

    def _save_window_state(self):
        if getattr(self, "_saving_state", False):
            return
        self._saving_state = True
        try:
            s = QSettings("MBDSDR", "Desktop")
            s.setValue("window_geometry", self.saveGeometry())
            # 三栏 splitter 比例持久化（替代旧 dock_state）。
            # 保存前与读入同一道结构校验：当前值不可落地（≤0 / 非三栏）时先
            # 归位默认再落盘。总量变化（换屏）不在这里拒绝——那是读入侧归一化
            # 的职责，保存的就是本机当时的真实宽度。
            sp = getattr(self, "_main_splitter", None)
            if sp is None:
                return
            if getattr(self, "_pending_column_sizes", None):
                self._apply_pending_column_sizes()
            if getattr(self, "_right_collapsed", False):
                # 收窄态落盘的必须是展开态三值（48 绝不入库）。不临时
                # setSizes 主 splitter：窄窗口装不下展开值，Qt 会压缩左栏，
                # 存回去的就不是用户那组宽度（右栏原宽被作废）。改在临时
                # splitter 上编码；_saving_state 挡住重入。
                widths = [int(v) for v in (self._expanded_column_sizes
                                           or self._DEFAULT_THREE_COLUMN_SIZES)]
                vals, reason = self._three_column_structure(widths)
                if vals is None:
                    logger.warning(
                        "右栏收窄态记忆值不可用（实际=%r）：%s；改用默认三栏 %r",
                        widths, reason, list(self._DEFAULT_THREE_COLUMN_SIZES))
                    vals = list(self._DEFAULT_THREE_COLUMN_SIZES)
                raw = self._encode_three_column_sizes(vals)
                if raw is not None:
                    s.setValue("three_column_sizes", raw)
                    s.setValue("three_column_layout_version",
                               self._THREE_COLUMN_LAYOUT_VERSION)
                return
            try:
                widths = [int(v) for v in sp.sizes()]
                vals, reason = self._three_column_structure(widths)
                if vals is None:
                    logger.warning(
                        "三栏比例当前值不可用（实际=%r）：%s；拒绝保存该值，"
                        "先归位默认三栏 %r 再落盘",
                        widths, reason, list(self._DEFAULT_THREE_COLUMN_SIZES))
                    sp.blockSignals(True)
                    try:
                        sp.setSizes(list(self._DEFAULT_THREE_COLUMN_SIZES))
                    finally:
                        sp.blockSignals(False)
                s.setValue("three_column_sizes", sp.saveState())
                s.setValue("three_column_layout_version",
                           self._THREE_COLUMN_LAYOUT_VERSION)
            except Exception:
                pass
        finally:
            self._saving_state = False

    def _start_sweep(self):
        """启动宽带扫频找台（真实后端步进调谐 → 拼接 PSD → 提取活动信号）。

        对标 SDR++ Frequency Scanner：弹出参数对话框（起止频率/步进/驻留），
        在 QThread 里用 sweep_scan() 步进调谐真实 SDR 并逐段取 IQ；完成后在
        频谱上标注活动频点，并把峰值列表（频率/带宽/峰值 dB）输出到 AI 面板。
        无本地 SDR 后端（仅有 WebSocket worker）或取消时绝不造假结果。
        """
        backend = self._active_sdr_backend
        # 扫频需要本地后端的 set_frequency + read_samples；WebSocket worker
        # 没有本地 IQ 流，无法步进取数。
        if backend is None or not callable(getattr(backend, "read_samples", None)) \
                or not callable(getattr(backend, "set_frequency", None)):
            self.statusBar().showMessage(
                "扫频需要连接本地 SDR 硬件（请先用工具栏「连接」选 USB 设备）", MSG_NORMAL)
            QMessageBox.information(
                self, "无法扫频",
                "扫频找台需要真实 SDR 硬件步进调谐并逐段接收 IQ。\n"
                "ai-sdr Mini WebSocket 模式不暴露本地 IQ 流，暂不支持扫频。\n"
                "请连接 RTL-SDR/HackRF/SoapySDR 等 USB 设备后再试。")
            return
        if self._sweep_worker is not None and self._sweep_worker.isRunning():
            # 已在扫频：幂等忽略重复触发，但状态栏必须说明，而不是点了没反应。
            self.statusBar().showMessage("扫频进行中，请稍候…", MSG_NORMAL)
            return

        # ---- 扫频参数对话框（对标 SDR++ scanner 的 start/end/step/dwell）----
        try:
            sr = float(backend.get_sample_rate())
        except Exception:
            sr = float(DEFAULT_SAMPLE_RATE_HZ)
        dlg = QDialog(self)
        dlg.setWindowTitle("扫频找台")
        dlg.setMinimumWidth(380)
        form = QFormLayout(dlg)

        start_sp = QDoubleSpinBox(); start_sp.setRange(10.0, 6000.0)
        start_sp.setDecimals(3); start_sp.setSuffix(" MHz"); start_sp.setValue(87.0)
        stop_sp = QDoubleSpinBox(); stop_sp.setRange(10.0, 6000.0)
        stop_sp.setDecimals(3); stop_sp.setSuffix(" MHz"); stop_sp.setValue(108.0)
        step_sp = QDoubleSpinBox(); step_sp.setRange(0.01, 20.0)
        step_sp.setDecimals(3); step_sp.setSuffix(" MHz")
        step_sp.setValue(round(sr * 0.5 / 1e6, 3))  # overlap 0.5 对应的步进
        dwell_sp = QSpinBox(); dwell_sp.setRange(4096, 65536)
        dwell_sp.setSingleStep(4096); dwell_sp.setValue(16384)
        dwell_sp.setToolTip("每个调谐段采集的样本数（驻留时间 = dwell/sr）")

        form.addRow("起始频率", start_sp)
        form.addRow("终止频率", stop_sp)
        form.addRow("步进宽度", step_sp)
        form.addRow("驻留样本数", dwell_sp)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        if dlg.exec() != QDialog.Accepted:
            return
        f0 = start_sp.value() * 1e6
        f1 = stop_sp.value() * 1e6
        step = step_sp.value() * 1e6
        dwell = dwell_sp.value()
        if f1 <= f0:
            QMessageBox.warning(self, "参数错误", "终止频率必须大于起始频率。请把「终止」调到大于「起始」后重试。")
            return

        # ---- 暂停统一 IQ 轮询：扫频线程独占 set_frequency/read_samples，
        # 否则两个消费者抢同一环形缓冲，且主循环改频会打乱步进。
        try:
            self._sweep_prev_center_hz = float(backend.get_frequency())
        except Exception:
            self._sweep_prev_center_hz = f0
        self._stop_iq_streams()

        worker = _SweepWorker(backend, f0, f1, sr, step, 0.5, dwell, parent=self)
        self._sweep_worker = worker
        prog = QProgressDialog("扫频中...", "取消", 0, 0, self)
        prog.setWindowTitle("扫频找台")
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setValue(0)
        self._sweep_progress = prog

        worker.progress.connect(
            lambda c_hz: prog.setLabelText(
                f"扫频中...  当前调谐 {c_hz/1e6:.3f} MHz"))
        worker.finished_ok.connect(self._on_sweep_done)
        worker.failed.connect(self._on_sweep_failed)
        worker.cancelled.connect(self._on_sweep_cancelled)
        prog.canceled.connect(worker.cancel)

        worker.start()

    def _sweep_cleanup(self):
        """扫频结束（成功/失败/取消）后的公共清理：关进度框、恢复 IQ 轮询。"""
        if self._sweep_progress is not None:
            try:
                self._sweep_progress.close()
            except Exception:
                pass
            self._sweep_progress = None
        # 等后台线程真正退出，避免 "QThread destroyed while running" 告警
        wk = self._sweep_worker
        if wk is not None:
            try:
                wk.wait(2000)
            except Exception:
                pass
        self._sweep_worker = None
        # 恢复实时 IQ 轮询（后端仍连接时）
        if self._active_sdr_backend is not None:
            self._start_iq_streams()

    def _on_sweep_done(self, result):
        """扫频完成：标注活动频点、切到最强台、AI 面板输出峰值列表。"""
        backend = self._active_sdr_backend
        activities = list(getattr(result, "activities", []) or [])
        # 在频谱上标注所有实测活动频点（marker 仅在当前 span 内可见）
        try:
            self.spectrum.set_markers([a.center_hz for a in activities])
        except Exception:
            pass
        # 调谐到最强活动台，让第一个 marker 立即可见
        tune_error = ""
        target_hz = 0.0
        if activities and backend is not None:
            target_hz = float(activities[0].center_hz)
            try:
                if backend.set_frequency(target_hz) is False:
                    status = getattr(backend, "status", None)
                    tune_error = getattr(status, "error", "") or "设备拒绝该频率"
            except Exception as e:
                tune_error = str(e)
            if not tune_error:
                # 此处不走 `_apply_hw_action` 收口：扫频完成要把「未能调谐到
                # 最强台」与峰值列表合成**最后一句**摘要，收口的失败提示会被
                # 它立刻覆盖；补记复用同一个 `_note_record_center_change`，
                # 读回口径与收口完全一致。
                self._note_record_center_change(target_hz)
                self.spectrum.generator.center_freq_hz = target_hz
            # 调谐没生效就不能把 marker 基准搬过去，否则图上标着新频率、
            # 实际仍收旧频，是另一种状态撒谎。
        self._sweep_cleanup()

        # 状态栏摘要
        n = len(activities)
        try:
            nf = getattr(result, "noise_floor_db", 0.0)
            f0 = float(result.freqs_hz[0]) / 1e6
            f1 = float(result.freqs_hz[-1]) / 1e6
        except Exception:
            nf = 0.0; f0 = 0.0; f1 = 0.0
        summary = f"扫频完成：{n} 个活动频点（噪声底 {nf:.1f} dB）"
        if tune_error:
            # 失败必须留在**最后这一句**里：先报一次再被本句覆盖，用户只看得到
            # 「扫频完成」，看不到「最强台没调过去」。
            summary += (f"；未能调谐到最强台 {target_hz / 1e6:.3f} MHz："
                        f"{tune_error}，频谱仍停留在原频率")
        self.statusBar().showMessage(summary, MSG_IMPORTANT)
        # AI 面板输出完整峰值列表
        try:
            rows = ["<b>扫频找台结果（实测）</b><br>"
                    f"范围 {f0:.1f}–{f1:.1f} MHz，"
                    f"门限 {getattr(result,'threshold_db',0.0):.1f} dB<br>"]
            if activities:
                _tbl_color = self._tok('light_text', '#5B7B8C')
                rows.append(
                    "<table width='100%' cellspacing='2' cellpadding='2' "
                    f"style='font-size:{qss_font_size(8)};'>"
                    f"<tr style='color:{_tbl_color};'><td><b>中心MHz</b></td>"
                    "<td><b>带宽kHz</b></td><td><b>峰值dB</b></td></tr>")
                for a in activities:
                    rows.append(
                        f"<tr><td>{a.center_hz/1e6:.3f}</td>"
                        f"<td>{a.bandwidth_hz/1e3:.1f}</td>"
                        f"<td>{a.peak_db:.1f}</td></tr>")
                rows.append("</table>")
            else:
                rows.append("该频段未检测到超过门限的活动信号（可能无电台/增益过低）。")
            self.ai_panel._add_system_message("".join(rows))
        except Exception:
            pass

    def _on_sweep_failed(self, msg: str):
        self._sweep_cleanup()
        self.statusBar().showMessage(f"扫频失败：{msg}", MSG_IMPORTANT)
        self._show_error_dialog(QMessageBox.Warning, "扫频失败", f"扫频没有完成。下一步：确认设备仍连接后重试。\n原始信息：{msg}")

    def _on_sweep_cancelled(self):
        self._sweep_cleanup()
        self.statusBar().showMessage("扫频已取消", MSG_NORMAL)

    # ------------------------------------------------------------------
    # baseband 离线回放（任务 4）
    # ------------------------------------------------------------------
    def _open_recording_library(self) -> None:
        """打开录音库对话框：列出 / 回放 / 副本迁移 / 回收站恢复。

        回放复用主窗口既有的 ``_replay_selected_path``；迁移只复制到副本库，
        源文件与源索引不动；删除只进 ``_trash/``，可从对话框显式恢复。
        首次打开由库自己把磁盘文件纳入索引。
        """
        try:
            from recording_library_dialog import RecordingLibraryDialog
        except ImportError:
            try:
                from desktop.recording_library_dialog import (
                    RecordingLibraryDialog)
            except ImportError as exc:
                self._show_error_dialog(QMessageBox.Warning, "录音库不可用",
                    f"录音库窗口没能打开。下一步：确认安装完整后重试。\n"
                    f"原始信息：{exc}")
                return
        root = ""
        try:
            root = str(self.settings.record_dir or "")
        except Exception:
            root = ""
        dlg = getattr(self, "_recording_library_dialog", None)
        if dlg is None:
            dlg = RecordingLibraryDialog(root, self)
            dlg.replay_requested.connect(self._replay_selected_path)
            self._recording_library_dialog = dlg
        else:
            dlg.set_root(root)
            dlg.refresh()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _scan_incomplete_recordings(self) -> None:
        """M5：启动扫描未完成录音（sidecar complete=false / *.part 残片）。

        只提示、不删、不改：中止的录音仍可回放（回放前会提示是半成品），
        是否删除由用户自己在录音目录里决定。目录不可读时静默保持隐藏，
        不把「扫不到」说成「没有残留」。
        """
        directory = ""
        try:
            directory = str(self.settings.record_dir or "")
        except Exception:
            directory = ""
        if not directory:
            return
        try:
            from recording_observation import find_incomplete_recordings
        except ImportError:
            try:
                from desktop.recording_observation import find_incomplete_recordings
            except ImportError:
                return
        try:
            findings = find_incomplete_recordings(directory)
        except Exception:
            findings = []
        self._incomplete_findings = findings
        btn = getattr(self, "incomplete_rec_btn", None)
        if btn is None:
            return
        if not findings:
            btn.setVisible(False)
            btn.setToolTip("启动扫描未发现未完成的录音")
            return
        names = "、".join(os.path.basename(str(f.get("path") or "?"))
                          for f in findings[:3])
        btn.setText(f"未完成录音 {len(findings)}")
        btn.setToolTip(
            f"启动扫描发现 {len(findings)} 个未完成录音：{names}"
            + ("…" if len(findings) > 3 else "")
            + "\n点击查看详情；不会自动删除或修改")
        btn.setVisible(True)
        try:
            self.statusBar().showMessage(
                f"发现 {len(findings)} 个未完成录音（未自动删除）："
                "点工具栏「未完成录音」查看", MSG_IMPORTANT)
        except RuntimeError:
            pass

    def _show_incomplete_recordings(self) -> None:
        """列出未完成录音线索；只读展示，删除交给用户在文件管理器里做。"""
        findings = list(getattr(self, "_incomplete_findings", []) or [])
        if not findings:
            try:
                self.statusBar().showMessage("没有未完成的录音", MSG_NORMAL)
            except RuntimeError:
                pass
            return
        lines = []
        for item in findings[:10]:
            kind = "中止" if item.get("kind") == "aborted" else "残片"
            name = os.path.basename(str(item.get("path") or "?"))
            missing = "（数据文件已不存在）" if item.get("data_missing") else ""
            lines.append(f"{kind}：{name}{missing} —— {item.get('reason') or '原因未给出'}")
        if len(findings) > 10:
            lines.append(f"……另有 {len(findings) - 10} 项未列出")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("未完成的录音")
        box.setText(f"发现 {len(findings)} 个未完成的录音线索")
        box.setInformativeText(
            "这些文件不会被自动删除或修改。中止的录音仍可回放"
            "（回放前会提示是半成品）；确认不要的可在录音目录里自行删除。")
        box.setDetailedText("\n".join(lines))
        open_btn = box.addButton("打开录音目录", QMessageBox.ActionRole)
        box.addButton("知道了", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_btn:
            directory = ""
            try:
                directory = str(self.settings.record_dir or "")
            except Exception:
                directory = ""
            if directory:
                QDesktopServices.openUrl(QUrl.fromLocalFile(directory))

    def _replay_recording(self):
        """回放已录制的 .iq/.cf32/.wav baseband 文件。

        用 QFileDialog 选文件 → baseband_io.load_iq() 读回真实 IQ →
        QTimer 按原始采样率把样本分块推给 spectrum.update_iq() 做离线回放。
        文件里有什么就播什么，绝不造假。回放期间暂停实时 SDR 轮询，结束后恢复。

        **读盘在后台线程，进度可见、可取消；GUI 线程只做播放器起停。**
        """
        if self._replay_load_thread is not None:
            # 正在读盘：再点「回放」= 取消读取（录音/实时接收都不受影响）。
            self._replay_load_cancel.set()
            self.statusBar().showMessage("正在取消读取录音…", MSG_NORMAL)
            return
        if self._replay_timer is not None:
            # 回放中再点「回放」= 停止当前回放，**不再弹文件框**。
            # 旧行为是先 _stop_replay 再 getOpenFileName：用户取消选择就等于
            # 误触停播，且没有「停止回放」的显式入口。这里把二次点击定义成
            # 幂等的停止动作，状态栏给出可逆说明。
            self._stop_replay()
            self.statusBar().showMessage(
                "已停止回放（再点「回放」可重新选择文件）", MSG_NORMAL)
            return
        self._stop_tx("回放开始", wait=True)  # 安全：回放前必须停波
        path, _ = QFileDialog.getOpenFileName(
            self, "选择录音文件",
            self.settings.record_dir,
            "Baseband IQ (*.iq *.cf32 *.cs16 *.wav);;"
            "观测档案 (*.observation.json);;All Files (*)")
        if not path:
            self.statusBar().showMessage("未选择录音文件", MSG_NORMAL)
            return
        self._replay_selected_path(path)

    def _replay_selected_path(self, path: str) -> None:
        """回放一个已确定的文件路径（「回放」文件框与录音库共用）。

        防止两条入口各写一份判定：档案走 :meth:`_open_observation_archive`，
        普通 IQ 清掉旧档案计划后再交给 :meth:`_start_replay_load`。
        """
        if not path:
            return
        if self._replay_load_thread is not None:
            # 读盘线程还在：不能另起一路抢同一个播放器。
            self.statusBar().showMessage(
                "正在读取录音，请稍后再从录音库回放", MSG_NORMAL)
            return
        if self._replay_timer is not None:
            self._stop_replay()
        self._stop_tx("回放开始", wait=True)  # 安全：回放前必须停波（空闲时无动作）
        if path.lower().endswith(".observation.json"):
            # 档案是 JSON，不是 IQ：必须先解析出 replay_plan 和数据文件，
            # 绝不能把 JSON 字节当基带样本交给 load_iq。
            self._open_observation_archive(path)
            return
        try:
            from mbdsdr_ai import baseband_io  # noqa: F401
        except Exception as e:  # noqa: BLE001
            self._clear_replay_plan_view()
            self._show_error_dialog(QMessageBox.Warning, "回放失败", f"缺少内置回放组件（baseband_io 不可导入），这次没法读取录音。下一步：恢复完整安装或重新安装 MBDSDR 后再试。\n原始信息：{e}", code="missing_dependency")
            return
        # 普通 IQ 文件：清掉上一份档案的计划，避免套用到这段录音上
        self._replay_plan = None
        self._replay_plan_index = -1
        self._start_replay_load(path)

    def _open_observation_archive(self, archive_path: str) -> bool:
        """打开 ``.observation.json`` 档案：解析 → 校验 → 载入首个数据产物。

        档案本身不是 IQ；能否回放由 :func:`replay_plan` 判定，阻塞项逐条
        展示给用户，绝不在缺数据时"看起来回放了"。
        """
        from mbdsdr_ai.observation_record import load_record, replay_plan

        if self._replay_timer is not None or self._replay_load_thread is not None:
            self.statusBar().showMessage("请先停止当前回放或取消读取，再打开档案", MSG_NORMAL)
            return False
        record, err = load_record(archive_path)
        if err:
            QMessageBox.warning(self, "打开观测档案", "这份观测档案打不开。" + str(err) + "\n下一步：确认文件存在、是 MBDSDR 导出的 .observation.json 后重试。")
            return False
        plan = replay_plan(record)
        if not plan.get("can_replay"):
            QMessageBox.warning(
                self, "观测档案无法回放",
                "；\n".join(plan.get("blockers") or []))
            return False
        # 模型因缺时间索引跳过的事件仍供详情查看，但绝不猜位置/允许跳转。
        unmatched = list(record.timeline or [])
        for step in plan.get("steps", []):
            for i, event in enumerate(unmatched):
                if (isinstance(event, dict) and event.get("kind") == step.get("kind")
                        and event.get("utc") == step.get("utc")
                        and (event.get("detail") or {}) == step.get("detail")):
                    unmatched.pop(i)
                    break
        plan["unindexed_events"] = [dict(e, sample=None, at_s=None)
                                     for e in unmatched if isinstance(e, dict)]
        self._replay_plan = plan
        self._replay_plan_index = -1
        self._start_replay_load(plan["data_paths"][0])
        return True

    def _apply_replay_plan_step(self, t_s: float, *, sample: Optional[int] = None) -> Optional[dict]:
        """按回放时间推进档案计划：返回当前生效的步骤（无计划时 None）。

        只改中心频率；采样率一律沿用文件自身的速率——块长（50 ms）和时轴
        都按它换算，中途换速率会让回放抖动，且与已播样本对不上。
        """
        plan = getattr(self, "_replay_plan", None)
        if not plan:
            return None
        try:
            t = float(t_s)
        except (TypeError, ValueError):
            t = 0.0
        if not math.isfinite(t) or t < 0.0:
            t = 0.0
        steps = plan.get("steps") or []
        # samples 是定位真值；at_s 仅给旧计划兼容，不能反过来覆盖样本界。
        sr = getattr(self, "_replay_sr", 0.0)
        target = sample if sample is not None else int(round(t * sr)) if sr > 0 else None
        eligible = []
        for i, step in enumerate(steps):
            pos = self._replay_step_sample(step)
            if target is not None and pos is not None:
                due = pos <= target
            else:
                try:
                    at = float(step.get("at_s", 0.0))
                    due = math.isfinite(at) and 0 <= at <= t
                except (TypeError, ValueError):
                    due = False
            if due:
                eligible.append(i)
        if not eligible:
            return None
        idx = eligible[-1]
        previous = getattr(self, "_replay_plan_index", -1)
        if idx == previous:
            return steps[idx]
        # 同一样本的多事件也逐个应用，末尾 record_stop 不得被跨块略过。
        for i in eligible:
            if previous < i <= idx or idx < previous:
                step = steps[i]
                center = (step.get("state") or {}).get("center_freq_hz")
                try:
                    center = float(center)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(center) and center >= 0:
                    if center != self._replay_center_hz:
                        self._reset_replay_history()
                    self._replay_center_hz = center
        self._replay_plan_index = idx
        return steps[idx]

    def _replay_step_sample(self, step: dict) -> Optional[int]:
        """计划的精确样本位置；没有索引的旧计划才用文件速率换算。"""
        try:
            value = step.get("sample")
            if value is None:
                value = float(step["at_s"]) * self._replay_sr
            value = float(value)
            if math.isfinite(value) and value >= 0:
                return int(round(value))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        return None

    def _reset_replay_history(self, *, flush_audio: bool = False) -> None:
        """不跨定位/调谐复用滤波、静噪和旧谱；不触发设备或起播。"""
        self._replay_wfm_rx = None
        self._replay_squelch = None
        self._vfo = None
        self._vfo_in_sr = 0.0
        self._last_demod_audio = None
        self.spectrum.generator.clear_data()
        self.spectrum.set_markers([])
        if flush_audio and self._audio_player is not None:
            # stop 是 AudioPlayer 的公开清队列接口；是否恢复交给调用方状态机。
            self._audio_player.stop()
            # stop 清了播放队列；可选输出重采样器仍有延迟线，定位时也不能沿用。
            getattr(self._audio_player, "_resamp_cache", {}).clear()

    def _seek_replay_sample(self, sample) -> bool:
        """定位已载入数组；失败不改位置，暂停定位绝不自动播放/连接设备。"""
        if self._replay_iq is None or self._replay_timer is None:
            return False
        try:
            value = float(sample)
            if (not math.isfinite(value) or not value.is_integer()
                    or isinstance(sample, bool) or not 0 <= value <= self._replay_total):
                return False
        except (TypeError, ValueError, OverflowError):
            return False
        playing = self._replay_timer.isActive() and not self._replay_paused_by_idle
        self._reset_replay_history(flush_audio=True)
        self._replay_pos = int(value)
        self._replay_plan_index = -1
        self._replay_center_hz = self._replay_initial_center_hz
        self._apply_replay_plan_step(self._replay_pos / self._replay_sr,
                                     sample=self._replay_pos)
        self.spectrum.generator.sample_rate_hz = self._replay_sr
        self.spectrum.set_center_freq(self._replay_center_hz / 1e6)
        if playing:
            self._apply_listen_state(self._listen_state)
        playing = self._replay_timer.isActive()
        self._sync_replay_timeline()
        self._sync_replay_freq_readout()
        self.statusBar().showMessage(
            f"回放{'中' if playing else '已暂停'} · 已定位到 "
            f"{self._replay_pos / self._replay_sr:.3f}s（样本 {self._replay_pos:,}）",
            MSG_NORMAL)
        return True

    def _toggle_replay(self) -> None:
        if self._replay_timer is None or self._replay_iq is None:
            return
        if self._replay_timer.isActive():
            self._apply_listen_state("idle")
        else:
            if self._replay_pos == self._replay_total:
                self._seek_replay_sample(0)
            self._apply_listen_state("listen")

    def _clear_replay_plan_view(self) -> None:
        self._replay_plan = None
        self._replay_plan_index = -1
        timeline = getattr(self, "replay_timeline", None)
        if timeline is not None:
            timeline.clear_recording()

    def _sync_replay_timeline(self) -> None:
        timeline = getattr(self, "replay_timeline", None)
        if timeline is not None and self._replay_timer is not None:
            timeline.set_progress(self._replay_pos, self._replay_timer.isActive(),
                                  self._replay_center_hz)

    def _start_replay_load(self, path: str) -> None:
        """后台读盘：worker 只读文件 + emit，控件一律留在 GUI 线程。"""
        if self._replay_load_thread is not None:
            # 已在读盘：再点「回放」= 取消读取（不打断录音），状态栏说明。
            self._replay_load_cancel.set()
            self.statusBar().showMessage("正在取消读取录音…", MSG_NORMAL)
            return
        try:
            from mbdsdr_ai import baseband_io
        except Exception as e:  # noqa: BLE001
            self._clear_replay_plan_view()
            self._show_error_dialog(QMessageBox.Warning, "回放失败", f"缺少内置回放组件（baseband_io 不可导入），这次没法读取录音。下一步：恢复完整安装或重新安装 MBDSDR 后再试。\n原始信息：{e}", code="missing_dependency")
            return

        self._replay_load_cancel.clear()
        self._replay_load_path = path
        dlg = QProgressDialog("正在读取录音…", "取消", 0, 100, self)
        # NonModal：主窗口保持可拖动，进度框只是提示，不夺输入焦点。
        # 不用 WindowModal/ApplicationModal——那会让人以为窗口又卡住了。
        dlg.setWindowModality(Qt.NonModal)
        dlg.setMinimumDuration(0)     # 立即显示，不等 4 秒后才冒出来
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(self._replay_load_cancel.set)
        dlg.setValue(0)
        self._replay_progress_dialog = dlg

        def _work():
            # 铁律：worker 里只允许碰 load_iq / Event / 两个 Signal 的 emit。
            try:
                rec = baseband_io.load_iq(
                    path,
                    max_samples=REPLAY_MAX_SAMPLES,
                    chunk_samples=1 << 20,
                    progress=lambda done, total: self._emit_replay_progress(
                        done, total),
                    should_cancel=self._replay_load_cancel.is_set,
                )
            except Exception as e:  # noqa: BLE001
                rec = {"error": f"{type(e).__name__}: {e}"}
            try:
                self.replay_load_finished.emit(rec)
            except RuntimeError:
                pass      # 窗口已销毁（关窗后 daemon 线程收尾）

        self._replay_load_thread = threading.Thread(
            target=_work, name="replay-load", daemon=True)
        self._replay_load_thread.start()

    def _emit_replay_progress(self, done: int, total: int) -> None:
        """worker 侧进度：只发整数百分比，失败（窗口已关）就放弃。"""
        pct = int(100 * done / max(1, total))
        try:
            self.replay_load_progress.emit(max(0, min(100, pct)))
        except RuntimeError:
            pass

    def _on_replay_load_progress(self, pct: int) -> None:
        dlg = self._replay_progress_dialog
        if dlg is not None:
            dlg.setValue(max(0, min(100, int(pct))))

    def _on_replay_loaded(self, rec: dict) -> None:
        """worker 结果回 GUI：先收进度框，再走原有的起播/取消/失败路径。"""
        dlg = self._replay_progress_dialog
        self._replay_progress_dialog = None
        if dlg is not None:
            try:
                # QProgressDialog.close 也会发 canceled；收结果不是用户取消。
                dlg.blockSignals(True)
                dlg.close()
            finally:
                dlg.deleteLater()
        self._replay_load_thread = None
        if rec.get("cancelled") or self._replay_load_cancel.is_set():
            self._clear_replay_plan_view()
            # 取消不打断录音：原实现是"文件确认可播后才停录"，这里直接返回。
            # 关键操作结果用 _hold_status，防止同进程其他测试/后台自动刷新
            # （如自动 TLE 更新）顶掉用户此刻正在读的结论——2026-11-19 grp1
            # 实测：单独跑 pass，和 main_window_hw_truthfulness 等一起跑被
            # "正在更新 TLE…" 覆盖。
            self._hold_status(
                "已取消读取录音（录音与实时接收未受影响）", MSG_NORMAL)
            return
        if rec.get("error"):
            self._clear_replay_plan_view()
            self._show_error_dialog(QMessageBox.Warning, "回放失败", "录音没有读出来，这次没法回放。下一步：换一段录音或确认文件仍存在后重试。\n原始信息：" + str(rec["error"]))
            return
        self._begin_replay_from_rec(rec, self._replay_load_path)

    def _begin_replay_from_rec(self, rec: dict, path: str):
        """读盘完成后在 GUI 线程起播（原同步正文整体搬来，只多 path 参数）。"""
        if rec.get("error"):
            self._clear_replay_plan_view()
            self._show_error_dialog(QMessageBox.Warning, "回放失败", "录音没有读出来，这次没法回放。下一步：换一段录音或确认文件仍存在后重试。\n原始信息：" + str(rec["error"]))
            return
        try:
            iq = np.asarray(rec["iq"], dtype=np.complex64)
            sr = float(rec.get("sample_rate", DEFAULT_SAMPLE_RATE_HZ))
            center_hz = float(rec.get("center_freq_hz", 0.0))
            if (iq.ndim != 1 or iq.size == 0 or not math.isfinite(sr) or sr <= 0
                    or not math.isfinite(center_hz) or center_hz < 0):
                raise ValueError("有效 IQ 样本为空或采样率/中心频率无效")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            self._clear_replay_plan_view()
            self._show_error_dialog(QMessageBox.Warning, "回放失败", "录音数据无效，无法回放。下一步：换一段录音或重新录制后再试。\n原始信息：" + str(exc))
            return
        if rec.get("truncated"):
            # 截断必须先说出来再起播：把「只载入前 N 个」装成「回放完成」
            # 等于把 17% 的播放伪装成 100%，是另一种假读数。
            total = int(rec.get("file_samples") or iq.size)
            secs = rec.get("file_duration_s")
            tail = (f"，约 {secs:.1f} s"
                    if isinstance(secs, (int, float)) else "（时长未知）")
            QMessageBox.information(
                self, "回放说明",
                f"文件共 {total:,} 个样本{tail}；本次只载入前 {int(iq.size):,} 个"
                f"（上限 {REPLAY_MAX_SAMPLES:,}）。\n"
                "原因：整文件读入需要数 GB 内存。\n"
                "下一步：分段录音回放；完整回放的分块流式播放在后续版本提供。")
        # 速率/格式/完整性归因：状态栏会被 50ms 一帧的回放进度覆盖，必须用
        # 对话框把「文件什么速率、当前什么设置、是不是半成品」说清楚，
        # 否则用户只看到「没声」或音调不对，无从归因。
        current_sr = None
        backend = getattr(self, "_active_sdr_backend", None)
        if backend is not None:
            try:
                current_sr = float(backend.get_sample_rate())
            except Exception:  # noqa: BLE001 - 取不到就不比较，绝不猜一个值
                current_sr = None
        notice = replay_source_notice(rec, current_sr)
        if notice is not None:
            kind, text = notice
            if kind == "warning":
                QMessageBox.warning(self, "回放说明", text)
            else:
                QMessageBox.information(self, "回放说明", text)
        # S4：分段录音/混率录音的读数不能装成单一速率
        segments = rec.get("segments") or []
        self._replay_unknown_duration = rec.get("duration_s") is None
        if segments and len(segments) > 1:
            self.statusBar().showMessage(
                f"该录音共 {len(segments)} 段（录制中改过采样率）；"
                f"本次回放第 {rec.get('segment_index', 1)} 段", MSG_IMPORTANT)
        elif self._replay_unknown_duration:
            QMessageBox.warning(
                self, "回放说明",
                "该录音在录制中改过采样率，sidecar 缺少分段边界；"
                "无法确定真实时长，本次按 sidecar 末次采样率回放。")

        # 停止实时轮询（回放期间独占频谱）；结束后按当时连接状态恢复。
        # 恢复条件 = 实时后端是否连着，而不是旧 UI 线程 _iq_poll_timer
        # 的活动态（后台流水线时代该定时器不再启动，用它会永远不恢复）。
        # 录音与回放互斥：先落盘停录（用户数据不丢），再进入回放，
        # 避免"录音中... 00:00"假状态（S5）。只在文件确认可播后才做，
        # 用户取消选择时录照常继续。
        if self._recording:
            self._apply_recording(False)
            self.statusBar().showMessage(
                "已停止当前录音（文件已保存），开始回放", MSG_IMPORTANT)
        # 每段回放都从零标定噪声基线（不把上一段/上一档增益的底带进来）
        self._replay_squelch = None
        self._replay_resume_poll = self._active_sdr_backend is not None
        self._stop_iq_streams()
        # 声卡稍后由同一收听状态机启动；失败则停在可定位的暂停态。
        self._reset_replay_history(flush_audio=True)
        try:
            self.spectrum.set_connected(True)
        except Exception:
            pass

        # 每段回放都换一个全新接收器：滤波器历史不能跨文件带过去
        self._replay_wfm_rx = None
        self._replay_iq = iq
        self._replay_pos = 0
        self._replay_sr = sr
        self._replay_center_hz = center_hz
        self._replay_initial_center_hz = center_hz
        # 观测档案：起播即对齐到 0 秒时的档案状态（中心频率），之后逐块推进
        if getattr(self, "_replay_plan", None):
            self._replay_plan_index = -1
            self._apply_replay_plan_step(0.0)
        self._replay_total = int(iq.size)
        # 每次回放只提示一次「调谐被拦下」，避免拖频谱时刷屏
        self._replay_tune_notice_shown = False
        # 每 50ms 推一块（按采样率换算样本数），与实时 20fps 观感一致
        self._replay_block = max(1, int(round(sr * 0.05)))
        self._replay_paused_by_idle = False
        self._replay_timer = QTimer(self)
        self._replay_timer.setInterval(50)
        self._replay_timer.timeout.connect(self._replay_tick)
        scope = "仅当前产物 / 载入范围"
        plan = self._replay_plan or {}
        if len(plan.get("data_paths", [])) > 1:
            scope += f"（档案共 {len(plan['data_paths'])} 个产物，本次仅第 1 个）"
        if rec.get("truncated"):
            scope += "；文件已截断载入，非完整回放"
        if segments and len(segments) > 1:
            scope += f"；仅第 {rec.get('segment_index', 1)} 段"
        if (self._replay_unknown_duration
                or any(s.get("kind") == "sample_rate" for s in plan.get("steps", []))
                or plan.get("sample_rate_hz", sr) != sr):
            scope += "；混速率：按当前文件固定速率估算秒数，非完整时轴"
        self._replay_scope_note = scope
        events = [dict(step, sample=self._replay_step_sample(step))
                  for step in plan.get("steps", [])]
        events.extend(plan.get("unindexed_events", []))
        self.replay_timeline.set_recording(os.path.basename(path), self._replay_total,
                                           sr, events, scope)
        self._replay_timer.start()
        self._apply_listen_state("muted" if self._listen_state == "muted" else "listen")
        self._sync_replay_timeline()
        self._refresh_tx_readout()  # 回放不预偏：读数显式说明保持原频率
        # 回放保持原频率：自动预偏开关置灰 + PTT 置灰（tooltip 说明原因）
        self.doppler_chip.setEnabled(False)
        self.doppler_chip.setToolTip("回放中：保持原频率，自动预偏不可用")
        self._refresh_tx_button_state()
        self._sync_replay_freq_readout()

    def _replay_tick(self):
        """回放定时器：按采样率把下一块真实 IQ 推给频谱 + 解调链出声。

        每块回放 IQ 同时做两件事：
          1. spectrum.update_iq() 做离线 FFT 频谱；
          2. self._demod_and_play(seg, sr) 走 VFO DDC → 按当前模式解调 → 声卡输出。
        解调模式优先取 self._demod_cfg.mode（用户在控制面板选的模式），
        回放期间后端可能仍连着，但不应被后端 status.demod_mode 覆盖。
        """
        if self._replay_iq is None or self._replay_timer is None:
            self._stop_replay()
            return
        if self._replay_paused_by_idle:
            return
        sr = self._replay_sr
        end = min(self._replay_pos + self._replay_block, self._replay_total)
        boundaries = {end}
        for event in (self._replay_plan or {}).get("steps", []):
            pos = self._replay_step_sample(event)
            if pos is not None and self._replay_pos < pos < end:
                boundaries.add(pos)
        # 在事件样本界切开 50 ms 块：每片都用该位置的中心频率，短尾也消费。
        for boundary in sorted(boundaries):
            self._apply_replay_plan_step(self._replay_pos / sr, sample=self._replay_pos)
            seg = self._replay_iq[self._replay_pos:boundary]
            if seg.size:
                try:
                    self.spectrum.update_iq(seg, self._replay_center_hz, sr)
                    self._demod_and_play(seg, sr)
                except Exception as exc:
                    self._stop_replay()
                    self.statusBar().showMessage("回放处理失败：请检查录音文件完整性后重试（详情见日志）", MSG_IMPORTANT)
                    return
                self._replay_pos += int(seg.size)
        # 消费到边界后也应用事件，包括文件最后一个样本之后的停止事件。
        step = self._apply_replay_plan_step(self._replay_pos / sr, sample=self._replay_pos)
        cur_s = self._replay_pos / sr
        tot_s = self._replay_total / sr
        from replay_timeline import event_label, event_offset
        step_note = (f" · {event_label(step)} @ 录制偏移 {event_offset(step)}"
                     + ("（墙钟估算）" if step.get("index_source") == "wall" else "")) if step else ""
        self._sync_replay_timeline()
        self._sync_replay_freq_readout()
        if getattr(self, "_replay_unknown_duration", False):
            self.statusBar().showMessage(
                f"回放中: {cur_s:.1f}s（总时长未知：录制中改过采样率）"
                f"{step_note}", 0)  # 常驻：回放进度每帧覆盖，直到用户停止
        else:
            self.statusBar().showMessage(
                f"回放中: {min(cur_s, tot_s):.1f}/{tot_s:.1f}s"
                f"{step_note}", 0)  # 常驻：回放进度每帧覆盖，直到用户停止
        if self._replay_pos >= self._replay_total:
            done = (f"当前产物载入范围播放完成（{self._replay_total:,} 样本）"
                    f" · {getattr(self, '_replay_scope_note', '仅载入范围')}{step_note}")
            self._stop_replay()
            self.statusBar().showMessage(done, MSG_NORMAL)

    def _stop_replay(self):
        """停止回放、清掉缓冲和视图；仅原本连接的实时后端允许恢复。"""
        if self._replay_load_thread is not None:
            # 关窗/停止走同一处：先把读盘 worker 叫停，避免窗口销毁后还在读文件。
            self._replay_load_cancel.set()
        had_replay = self._replay_timer is not None or self._replay_iq is not None
        if self._replay_timer is not None:
            try:
                self._replay_timer.stop()
                self._replay_timer.deleteLater()
            except RuntimeError:
                pass
            self._replay_timer = None
        if had_replay:
            self._reset_replay_history(flush_audio=True)
        self._replay_iq = None
        self._replay_total = 0
        self._replay_pos = 0
        self._replay_tune_notice_shown = False
        self._replay_paused_by_idle = False
        # 档案计划只属于本次回放；取消尚未交付的读盘也清掉视图。
        self._clear_replay_plan_view()
        # 回放结束：若实时后端仍连着，恢复统一 IQ 轮询；否则保持未连接空白
        if self._replay_resume_poll and self._active_sdr_backend is not None:
            self._start_iq_streams()
        elif self._active_sdr_backend is None:
            if had_replay:
                self._apply_listen_state("idle")
            try:
                self.spectrum.set_connected(False)
            except Exception:
                pass
        self._replay_resume_poll = False
        self.doppler_chip.setEnabled(True)
        self.doppler_chip.setToolTip(
            "多普勒链路补偿：存在卫星目标时调谐中心 = 标称频率 + 预测 Δ，"
            "发射上行反向预偏；点击开关补偿（目标失效自动关闭并提示）")
        self._refresh_tx_readout()
        self._refresh_tx_button_state()
        self._sync_replay_freq_readout()

    def _open_ntrip_dialog(self):
        """打开 NTRIP 配置对话框（非模态）。

        首次打开时创建 NtripConfigDialog 并保持引用 self._ntrip_dialog 防 GC；
        之后重复打开只是 show()/raise_activate()，不重复构造。
        """
        if self._ntrip_dialog is None:
            try:
                from ntrip_panel import NtripConfigDialog
            except Exception:
                from desktop.ntrip_panel import NtripConfigDialog  # type: ignore
            dlg = NtripConfigDialog(parent=self)
            # 回填上次保存的配置（若有）
            try:
                import json
                cfg_file = os.path.expanduser("~/.mbdsdr/gui_config.json")
                if os.path.exists(cfg_file):
                    with open(cfg_file, "r") as f:
                        saved = json.load(f)
                    dlg.apply_config(saved.get("ntrip"))
            except Exception:
                pass
            self._ntrip_dialog = dlg
        self._ntrip_dialog.show()
        self._ntrip_dialog.raise_()
        self._ntrip_dialog.activateWindow()

    def _show_help_panel(self, tab: int = 0) -> None:
        """打开帮助/能力目录（非模态，不挡住主界面操作）。"""
        from help_panel import HelpPanel
        dlg = HelpPanel(self, initial_tab=tab)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._help_dialog = dlg

    def _show_diagnostics_panel(self) -> None:
        """打开只读诊断页（模态；页面本身不提供任何写操作）。

        「打开帮助面板」挂点落在第三页「怎么办」——诊断出问题后下一步就是
        照那一页处理，不在这里另写一份排查文案。
        """
        from diagnostics_panel import DiagnosticsPanel
        dlg = DiagnosticsPanel(
            self, open_help=lambda: self._show_help_panel(2), window=self)
        dlg.exec()

    def _show_shortcuts_panel(self) -> None:
        """打开快捷键一览（键位实时来自 desktop/shortcuts.py）。"""
        from shortcuts_panel import ShortcutsPanel
        dlg = ShortcutsPanel(self)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        # 改键后立刻重设已建好的 QAction/QShortcut（含频谱局部键），不重启生效。
        dlg.shortcuts_changed.connect(self._on_shortcuts_changed)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._shortcuts_dialog = dlg

    def _on_shortcuts_changed(self) -> None:
        """快捷键面板改完键：立刻把新键下发到所有已建控件。

        失败/异常不影响面板使用——键位已经落盘，重启后照样生效；
        这里只是让「改完马上能按」这件事成立。
        """
        try:
            changed = self.apply_shortcut_overrides()
        except Exception as e:  # noqa: BLE001 - 热更新失败不该让面板崩，但要留证
            logger.warning("快捷键热更新失败（重启后仍生效）: %s: %s",
                           type(e).__name__, e)
            self.statusBar().showMessage(
                "快捷键已保存；本次热更新失败，重启后生效", MSG_IMPORTANT)
            return
        self.statusBar().showMessage(
            f"快捷键已更新（{changed} 条立即生效）" if changed
            else "快捷键未变化", MSG_NORMAL)

    def _show_command_palette(self) -> None:
        """打开全局命令面板（非模态；索引由 command_palette 实时生成）。"""
        from command_palette import CommandPalette
        dlg = CommandPalette(window=self, parent=self)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        self._command_palette_dialog = dlg

    def _show_about(self):
        try:
            from desktop.about_dialog import AboutDialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from about_dialog import AboutDialog
        # 关于对话框：图标可连点 9 下触发鸣谢彩蛋（BI4MIB/BG2MKF/BG2NPH）；
        # 正文保留版本/MIT 许可/呼号设置提示/MCP 与星象仪说明；深空数据来自
        # OpenNGC（CC BY-SA 4.0）、中文名来自 Wikidata（CC0，docs/dso-catalog.md）。
        # 快捷键：F1（tools.about，见 shortcuts.py）；内容与原 QMessageBox 一致。
        old = getattr(self, "_about_dialog", None)
        if old is not None:
            old.close()
        dialog = AboutDialog(self)
        dialog.finished.connect(
            lambda _r, d=dialog: setattr(self, "_about_dialog", None)
            if getattr(self, "_about_dialog", None) is d else None)
        self._about_dialog = dialog
        dialog.show()

    # ========================================================================
    # 星象仪模式视图
    # ========================================================================

    def _init_sky_view(self):
        """初始化天空视图：天线指向默认值 + 真实 sgp4 卫星跟踪。

        观测站坐标为 None（未配置/GNSS 未定位）时，SatelliteTracker 不启动计算，
        天空图显示空状态提示；坐标由 GNSS 或配置文件就位后再启动。
        """
        # 卫星位置统一由 SatelliteTracker 驱动（mbdsdr_ai.orbit 真实 celestrak TLE）。
        self.sat_tracker = SatelliteTracker(
            self.sky_view, self._observer_lat, self._observer_lon,
        )

        # 天线指向（默认正北水平，is_tracking=False；这是合理的默认状态而非假数据）
        antenna = AntennaPointing(
            azimuth_deg=0,
            elevation_deg=0,
            beamwidth_deg=30,
            gain_dbi=5.0,
            is_tracking=False,
            target_name="",
        )
        self.sky_view.set_antenna(antenna)

        # 不再生成假信号热力图（原 -70+20*sin... 伪热力已移除）：
        # 无真实射频扫描数据时不显示热力图。
        self._apply_observer_location()
        # 天空图 TLE 目录一律向执行侧投影，不自持副本（见 _sky_catalog_source）
        self._bind_sky_catalog()

    def _sky_catalog_source(self):
        """天空图 TLE 目录的唯一 owner：执行侧 tracker（``_loop_sat_tracker``）。

        显示层只读投影：这里按 owner 当前目录生成快照，天空图每次刷新比对
        ``(name, line1, line2)`` 签名，变了才重建——不做 TTL，也不存第二份
        可过期副本（「更新 TLE 后天空图仍画旧根数」的根因就是那份副本）。
        owner 尚未创建时返回 None，天空图沿用启动时读到的目录。
        """
        tr = getattr(self, "_loop_sat_tracker", None)
        if tr is None:
            return None
        rows = []
        for s in tr.list_satellites():
            tle = s.get("tle") or []
            if len(tle) < 2:
                continue
            name = str(s.get("name") or "")
            try:
                freq_mhz = float(tr.downlink_freq_for(name)) / 1e6
            except Exception:
                freq_mhz = None
            upper = name.upper()
            rows.append({
                "name": name,
                "line1": str(tle[0]),
                "line2": str(tle[1]),
                "freq_mhz": freq_mhz,
                "kind": ("amateur" if ("ISS" in upper or "AO-" in upper
                                       or "FOX" in upper) else "weather"),
                "tle_source": "执行侧 TLE 目录（刷新后投影）",
                "tle_epoch": str(s.get("tle_epoch_utc") or ""),
            })
        return rows

    def _bind_sky_catalog(self) -> None:
        """把天空图 tracker 绑到执行侧目录（重复调用安全）。"""
        tr = getattr(self, "sat_tracker", None)
        bind = getattr(tr, "set_catalog_source", None)
        if bind is None:
            return
        bind(self._sky_catalog_source)

    def _focus_settings_tab(self) -> None:
        """切到右栏「设置」页（地点面板未就绪时的落点）。"""
        tab = getattr(self, "right_tab", None)
        if tab is None:
            return
        for i in range(tab.count()):
            if str(tab.tabBar().tabData(i) or "") == "settings":
                tab.setCurrentIndex(i)
                return

    def _sync_projection_combo(self) -> None:
        """把下拉对齐到当前生效投影（不触发信号）。"""
        combo = getattr(self, "_planetarium_proj_combo", None)
        sv = getattr(self, "sky_view", None)
        if combo is None or sv is None:
            return
        try:
            cur = sv.projection_name
        except AttributeError:
            return
        idx = combo.findData(cur)
        if idx >= 0 and idx != combo.currentIndex():
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _on_projection_changed(self, _index: int = -1) -> None:
        """下拉换投影 → 天空视图（同一份换算核，全图一起换）。"""
        combo = getattr(self, "_planetarium_proj_combo", None)
        sv = getattr(self, "sky_view", None)
        if combo is None or sv is None:
            return
        name = combo.currentData()
        if not name:
            return
        try:
            sv.set_projection(str(name))
        except (ValueError, RuntimeError, AttributeError):
            self._sync_projection_combo()
            return
        from mbdsdr_ai.celestial_geometry import PROJECTION_INFO
        zh = str(PROJECTION_INFO.get(str(name), {}).get("zh", name))
        try:
            self.statusBar().showMessage(
                f"投影：{zh}（FOV 上限 {sv.view_state.max_fov:g}°）", MSG_NORMAL)
        except RuntimeError:
            pass

    def _open_location_panel(self) -> None:
        """打开「选地点」面板：搜索城市 / 地图点选 / 看当前来源。

        面板只发意图（site_chosen / cleared），落盘与刷新由
        ``set_observer_site`` 统一做——它没有第二条写路径。
        """
        panel = getattr(self, "_location_panel", None)
        if panel is None:
            try:
                panel = LocationPanel(self)
            except (RuntimeError, TypeError, ValueError):
                panel = None
            if panel is not None:
                panel.site_chosen.connect(self._on_location_chosen)
                panel.cleared.connect(self._on_location_cleared)
                self._location_panel = panel
                # 面板是延迟创建的：创建后立刻把底图对齐当前主题，
                # 否则深色界面里会突然弹出浅色地图（截图实证）
                self._sync_map_style()
        if panel is None:
            self._focus_settings_tab()
            try:
                self.statusBar().showMessage(
                    "地点面板不可用；可在「设置 → 卫星与多普勒 → 地面站经纬度」"
                    "手填位置（纬度与经度要成对填写）", MSG_NORMAL)
            except RuntimeError:
                pass
            return
        try:
            src_zh = {
                "gnss": "GNSS", "config": "手动设置", "manual": "手动设置",
                "place": "地点搜索", "preview": "示例位置（非你的位置）",
            }.get(str(self._observer_source or ""), "")
            panel.set_current(self._observer_lat, self._observer_lon, src_zh)
            panel.show()
            panel.raise_()
            panel.activateWindow()
            # 定位收口：Qt.Tool 首次 show 由窗口管理器给位置，随后布局把
            # 窗口撑高 100+ px，位置不跟着收敛（实测 1000×600 里底边 1029）。
            # 按当前形态所在屏幕夹住，并保证「使用此地点」始终在屏内。
            try:
                host = (self._planetarium_window
                        if self._app_mode == "planetarium"
                        else self)
                screen = host.screen() if host is not None else None
                if screen is None:
                    screen = QGuiApplication.primaryScreen()
                avail = (screen.availableGeometry() if screen is not None
                         else QRect(0, 0, 1280, 800))
                panel.fit_to_available(avail)
            except (AttributeError, RuntimeError):
                pass
            # 夜视开着时，面板晚于开关创建/打开也要补红光：这是一块整屏
            # 白底地图，夜里直接糊脸，暗适应全废。放在 show 之后压，
            # 免得面板内部控件在 show 时把自己抬到纱罩上面。
            try:
                if bool(self.sky_view.layer_state().get("night", False)):
                    self._apply_night_vision_to_overlays(True)
            except (AttributeError, RuntimeError):
                pass
            # 面板已经开着时再点「📍 地点」界面不会有变化（幂等）——
            # 给一句状态栏回执，别让用户以为按钮没接上。
            self.statusBar().showMessage(
                "地点面板已打开：可搜索城市 / 地图点选 / 手填经纬度", MSG_NORMAL)
        except RuntimeError:
            pass

    def _on_location_chosen(self, place) -> None:
        """地点面板选中 → 唯一写入口。时刻不变（跳时间归「时间」按钮）。"""
        try:
            lat = float(place.lat)
            lon = float(place.lon)
        except (AttributeError, TypeError, ValueError):
            return
        name = str(getattr(place, "name", "") or "")
        # 城市搜索/离线表 → place；地图点选 → manual（都是用户显式选择）
        src = "place" if str(getattr(place, "source", "")) in (
            "osm", "offline") else "manual"
        self.set_observer_site(lat, lon, place=name or None, source=src)

    def _on_location_cleared(self) -> None:
        """清空位置：天空回未定位空态，镜像同步清掉。"""
        self.set_observer_site(None, None, source="manual")

    def set_observer_site(self, lat, lon, alt_m: float = 0.0, *,
                          place: Optional[str] = None,
                          source: str = "manual",
                          persist: bool = True) -> bool:
        """站址的**唯一写入口**（设置 / 地点面板 / 手填都走这里）。

        为什么要收成一个口子：以前 GNSS、设置面板、示例天空各写各的字段，
        还各自调一次 ``_apply_observer_location``，结果是「天空变了、过境
        没变」「agent 按旧位置算」这类不出错但不对的状态。

        - ``lat``/``lon`` 同为 None → 清空（天空回诚实空态，镜像也清）；
        - ``0.0/0.0`` 是合法坐标，不当哨兵；
        - ``persist=False`` 用于 GNSS 实时注入（不落盘，避免旧位置冒充）；
        - **绝不跳时间**：换位置只换位置，观测时刻归用户自己按「时间」。
        """
        try:
            has = lat is not None and lon is not None
            new_lat = float(lat) if has else None
            new_lon = float(lon) if has else None
        except (TypeError, ValueError):
            return False
        if has and not (-90.0 <= new_lat <= 90.0
                        and -180.0 <= new_lon <= 180.0):
            return False

        self._observer_lat = new_lat
        self._observer_lon = new_lon
        self._observer_alt_m = float(alt_m or 0.0) if has else None
        self._observer_source = source if has else None
        if has:
            self._observer_from_gnss = (source == "gnss")
        # 地面对象要素：站址唯一写入口同步进时空集合，供地图画点、判圈内。
        # 清空时移除要素；不造坐标、不硬编码城市、不猜位置。
        try:
            from mbdsdr_ai.spacetime_features import upsert_ground_station
            upsert_ground_station(new_lat, new_lon,
                                  source=source if has else "")
        except Exception:
            pass
        try:
            self._apply_observer_location()
        except (AttributeError, RuntimeError, TypeError, ValueError):
            pass
        if persist:
            try:
                self._save_gui_config()
            except (OSError, RuntimeError, TypeError, ValueError):
                pass
        try:
            if has:
                label = f"{place} · " if place else ""
                src_zh = {
                    "gnss": "GNSS", "config": "手动设置", "manual": "手动设置",
                    "place": "地点搜索", "preview": "示例位置",
                }.get(str(source), str(source))
                self.statusBar().showMessage(
                    f"观测位置：{label}{new_lat:.4f}°, {new_lon:.4f}°"
                    f"（来源：{src_zh}）· 时刻不变", MSG_NORMAL)
            else:
                self.statusBar().showMessage(
                    "观测位置已清空：天空回到未定位空态", MSG_NORMAL)
        except RuntimeError:
            pass
        return True

    def _push_site_to_panels(self, lat, lon, alt_m: float = 0.0) -> None:
        """把站址推给所有「按站址算数」的面板。

        这些面板以前各读各的盘（ADS-B 直接读 gui_config），主窗改了站址
        它们不知道。现在统一由这里推一次。
        """
        adsb = getattr(self, "adsb_map_panel", None)
        if adsb is not None and lat is not None and lon is not None:
            try:
                adsb.set_observer(float(lat), float(lon))
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass

    def _apply_observer_location(self):
        """根据当前观测站坐标同步 SatelliteTracker 与天空图数据来源标注。

        - 坐标为 None：停止卫星计算，天空图显示“地面站未设置”空状态；
        - 坐标已就位：交给 SatelliteTracker 做真实 sgp4 计算，数据源恒为 real。
        """
        lat = self._observer_lat
        lon = self._observer_lon
        # 站址真变了才作废过境列表：本函数会被 GNSS 轮询反复调用，
        # 每次都失效会让面板反复触发 skyfield 预测。
        _site = (lat, lon)
        if _site != getattr(self, "_sat_passes_site", None):
            self._sat_passes_site = _site
            self.sat_track_panel.invalidate_passes()
            # 站址变了，旧的观星指数就代表别人头顶的天：立刻作废重取。
            self._invalidate_stargazing_index()
        if lat is None or lon is None:
            # 未设置观测站位置（GNSS 未连接或未手动配置）
            if self.sat_tracker is not None:
                self.sat_tracker.set_location(None, None)
            # 用户主动选过「先看看示例天空」：天空图里有带标注的示例站址。
            # 启动恢复链 / GNSS 无 fix 轮询会再走这里，别把它打回纯空屏
            # （不写 _observer_lat/lon，所以不算"已定位"）。
            if self.sky_view.get_site_note():
                self._push_site_to_panels(None, None)
                self._sync_observer_to_agent(None, None)
                return
            # 天空图站址若当前是 GNSS 实时注入的，由 _poll_gnss 按 fix 有无
            # 单独收口；这里再清一次会把刚拿到的定位打回空状态（两条写路径
            # 抢同一个真相）。只有非 GNSS 来源时才由本函数负责清空。
            if self._observer_source != "gnss":
                self.sky_view.set_observer(None, None)
                self.sky_view.set_data_source("none")
            self._push_site_to_panels(None, None)
            self._sync_observer_to_agent(None, None)
            return

        if self.sat_tracker is None:
            self.sat_tracker = SatelliteTracker(self.sky_view, lat, lon)
        else:
            self.sat_tracker.set_location(lat, lon)
        self._bind_sky_catalog()
        # 观测站坐标进天空视图本体：恒星/行星/星座层、信息卡升降时刻、
        # 搜索选中、拾取与调谐按钮都依赖它（此前只标 real 未真正注入，
        # 手动站址下整条"点星即听"链被静默阻断）。
        had_preview = bool(self.sky_view.get_site_note())
        self.sky_view.set_observer(lat, lon)
        # 坐标来源只能是真实 GNSS 或 gui_config.json 手动配置，恒为 real
        self.sky_view.set_data_source("real")
        # 真实坐标就位 → 任何「示例位置」标注立刻撤掉，别让示例口径残留。
        self.sky_view.set_site_note("")
        if had_preview:
            # 预览时刻只属于示例天空：真实位置接上就回到此刻，
            # 否则"我的位置"会配上"今晚 21:00"的模拟时刻。
            try:
                from mbdsdr_ai.new_spacetime import get_time_engine
                eng = get_time_engine()
                eng.set_time_now()
                eng.set_rate(1.0)
                if self.sat_tracker is not None:
                    self.sat_tracker.refresh()
                self._sync_time_rate_btn()
            except Exception:
                pass
        self._push_site_to_panels(lat, lon)
        self._sync_observer_to_agent(lat, lon, self._observer_alt_m or 0.0)

    def _sync_observer_to_agent(self, lat, lon, alt_m: float = 0.0) -> None:
        """把主窗唯一站址同步给 AI agent 的 ``Observer``。

        天空工具（``sky_*``）按 ``agent.observer`` 算方位/过境；不同步的话，
        界面/GNSS 站址已经更新，AI 仍在按建 agent 时的默认 (0,0) 算。
        清空站址时写 ``None``，让天空工具如实报「缺站址」，不按旧点算。
        只动坐标字段——气象字段是实测口径，不在这里填默认值。
        """
        panel = getattr(self, "ai_panel", None)
        obs = getattr(getattr(panel, "agent", None), "observer", None)
        if obs is None:
            return
        try:
            obs.latitude_deg = None if lat is None else float(lat)
            obs.longitude_deg = None if lon is None else float(lon)
            obs.height_m = 0.0 if lat is None else float(alt_m or 0.0)
        except (AttributeError, TypeError, ValueError):
            return

    def sync_agent_observer(self) -> None:
        """AI 面板建好 agent 后回灌当前站址（启动顺序可能反）。"""
        self._sync_observer_to_agent(
            self._observer_lat, self._observer_lon,
            self._observer_alt_m or 0.0)

    # ========================================================================
    # 卫星闭环自动跟踪（过境预测 -> 实时 az/el/多普勒 -> 自动调谐 SDR）
    # ========================================================================
    def _init_loop_sat_catalog(self):
        """创建闭环跟踪器并填充卫星下拉框（无观测者位置也能列出 TLE）。"""
        if LoopSatTracker is None:
            return
        try:
            self._loop_sat_tracker = LoopSatTracker(None)
        except Exception:
            self._loop_sat_tracker = None
            return
        sats = self._loop_sat_tracker.list_satellites()
        # 执行侧目录就绪：天空图立即改向它投影（此前天空图自持启动快照，
        # 刷新成功后仍画旧根数）。
        self._bind_sky_catalog()
        _st = getattr(self, "sat_tracker", None)
        if _st is not None:
            try:
                _st.refresh()
            except Exception:
                pass
        self._refresh_sat_panel(sats)
        if sats:
            self.sat_track_panel.set_downlink_mhz(
                self._loop_sat_tracker.downlink_freq_for(sats[0]["name"]) / 1e6)
        # TLE 过期自动刷新：面板「TLE 日期」若是两天前的，过境预报就是错的
        # （2026-11-10 实测停在 2026-09-25）。开窗后台拉一次 celestrak GP
        # 分组（离线模式下 fetch 内部会明确拒绝，不冒充成功）。
        #
        # 必须挂成 self 的子定时器：QTimer.singleShot 静态版造出的定时器没有
        # QObject parent，_release_runtime_resources 的 findChildren(QTimer) 扫不到、
        # 关窗也停不掉——窗口关掉之后它照样跑网络，并把「TLE 更新失败」写进
        # 已关窗口的状态栏（test_ui_stability_resources 实测抓到）。
        try:
            from datetime import date as _date, datetime as _dt
            _d = _dt.strptime(str(self._loop_sat_tracker.tle_date)[:10],
                               "%Y-%m-%d").date()
            _stale = (_date.today() - _d).days >= 2
        except Exception:
            _stale = True
        if _stale:
            _tle_timer = QTimer(self)
            _tle_timer.setSingleShot(True)
            _tle_timer.setInterval(1500)
            _tle_timer.timeout.connect(
                lambda: self._on_update_sat_tle(automatic=True))
            _tle_timer.start()
            self._tle_boot_timer = _tle_timer
            # _build_ui 早于 __init__ 里 _startup_timers 的创建，这里可能还没有
            # 那个列表；没有也不影响关窗回收（它是 self 的子 QTimer，
            # findChildren(QTimer) 一定扫得到）。
            _startup = getattr(self, "_startup_timers", None)
            if _startup is not None:
                _startup.append(_tle_timer)

    def _provide_sat_passes(self, name: str):
        """面板过境倒计时数据源：执行侧 TLE + 当前站址 → ``sat_passes``。

        轨道计算只有 ``predict_upcoming_passes`` 一处（与天空图过境列表同源），
        面板不写第二套。站址/星历缺失时抛异常——面板会显示「过境预测失败：
        …」，绝不返回空列表冒充「窗口内没有过境」。
        """
        tracker = self._loop_sat_tracker
        if tracker is None:
            raise RuntimeError("卫星目录未就绪")
        row = next((s for s in tracker.list_satellites()
                    if s.get("name") == name), None)
        if row is None:
            raise RuntimeError(f"目录里没有 {name}")
        gs = getattr(tracker, "ground_station", None)
        if gs is None:
            if self._observer_lat is None or self._observer_lon is None:
                raise RuntimeError("观测站未设置，无法预测过境")
            from mbdsdr_ai.sat_passes import GroundStation
            gs = GroundStation(lat_deg=self._observer_lat,
                               lon_deg=self._observer_lon)
        from mbdsdr_ai.sat_passes import (compute_doppler_curve,
                                          predict_upcoming_passes,
                                          sample_pass_track)
        from settings import (effective_pass_min_elevation_deg,
                              effective_pass_window_hours)
        entries = predict_upcoming_passes(
            [row["tle"]], gs,
            hours=float(effective_pass_window_hours(self.settings)),
            min_alt=float(effective_pass_min_elevation_deg(self.settings)))
        # 多普勒曲线与 AOS/LOS 同源同频：频率取面板当前输入（用户看到的
        # 那个值），采样只走 compute_doppler_curve 一处，面板不重算。
        freq_hz = float(self.sat_track_panel.current_downlink_hz())
        rows = []
        for entry in entries:
            p = entry["pass"]
            # skyfield Time → tz-aware UTC datetime；时间基仍是 UTC，
            # 显示层（面板 UTC 开关）只做格式化，不改这里的时基。
            aos = p.rise_time.utc_datetime()
            los = p.set_time.utc_datetime()
            tca = p.max_alt_time.utc_datetime()
            curve = compute_doppler_curve(row["tle"], gs, p, freq_hz,
                                          num_points=61)
            rows.append({
                "aos_unix": aos.timestamp(),
                "los_unix": los.timestamp(),
                "tca_unix": tca.timestamp(),
                "max_alt": float(p.max_alt),
                "aos_utc": aos,
                "los_utc": los,
                # 方位/仰角轨迹与过境时刻同一传播源；面板只画不重算。
                "track": sample_pass_track(row["tle"], gs, p, num_points=48),
                "freq_hz": freq_hz,
                "doppler": [{"t": pt.time.utc_datetime().timestamp(),
                             "fd": float(pt.doppler_hz)} for pt in curve],
            })
        return rows

    def _on_sat_combo_changed(self, name: str):
        """下拉框切换卫星：回填该星的标准下行频率。"""
        if self._loop_sat_tracker is not None and name:
            f = self._loop_sat_tracker.downlink_freq_for(name)
            if f > 0:
                self.sat_track_panel.set_downlink_mhz(f / 1e6)

    def _open_pointing_dialog(self, *_args) -> None:
        """打开 P1-10 指向闭环；只预填真实选中目标，不在这里驱动设备。"""
        old = getattr(self, "_pointing_dialog", None)
        if old is not None and old.isVisible():
            old.raise_()
            old.activateWindow()
            return
        context = self._sky_action_context("pointing")
        if not context:
            QMessageBox.warning(self, "无法开始指向", "请先在天空图中选择一个目标。")
            return
        trust = self._pointing_station_trust()
        if not trust.get("trusted"):
            QMessageBox.warning(
                self, "站址不可信",
                "；".join(trust.get("reasons") or ["未设置可信站址"]) +
                "\n真实机械指向拒绝使用未知或示例站址。")
            return
        if self._activate_gimbal_if_needed() is None:
            QMessageBox.warning(
                self, "还没有可用的旋转器", "下一步：连接 ai-sdr-mini 旋转器，或在设置里填写 rotctld 地址后重试。")
            return
        az = context.get("azimuth_deg")
        el = context.get("elevation_deg")
        if az is None or el is None:
            QMessageBox.warning(self, "这个目标没有位置数据", "当前目标算不出方位角和仰角。下一步：换一个有轨道数据的目标后再试。")
            return
        try:
            from mbdsdr_ai.astronomy import (
                AltAzCoord, Observer, altaz_to_equatorial, unix_to_jd,
            )
            from mbdsdr_ai.new_spacetime import get_time_engine
            when = float(get_time_engine().now_unix())
            observer = Observer(
                latitude_deg=float(self._observer_lat),
                longitude_deg=float(self._observer_lon),
                height_m=float(self._observer_alt_m or 0.0),
            )
            equatorial = altaz_to_equatorial(
                AltAzCoord(alt_deg=float(el), az_deg=float(az)),
                observer, unix_to_jd(when))
        except Exception as exc:
            self._show_error_dialog(QMessageBox.Warning, "无法计算指向坐标", "当前目标与时间的坐标换算失败。下一步：检查观测地点与系统时间后重试。\n原始信息：" + str(exc))
            return
        try:
            from desktop.pointing_dialog import PointingDialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from pointing_dialog import PointingDialog
        initial = {
            "target_name": context.get("satellite_name") or self._sky_selected_name(),
            "ra_hours": equatorial.ra_deg / 15.0,
            "dec_deg": equatorial.dec_deg,
            "az_deg": float(az),
            "el_deg": float(el),
        }
        dialog = PointingDialog(
            self._make_pointing_session, self, initial_context=initial)
        dialog.finished.connect(
            lambda _result, d=dialog: setattr(self, "_pointing_dialog", None)
            if getattr(self, "_pointing_dialog", None) is d else None)
        self._pointing_dialog = dialog
        dialog.show()
        self.statusBar().showMessage(
            f"指向闭环已打开：{initial['target_name']}（尚未驱动设备）", MSG_NORMAL)

    def _make_pointing_session(self, request, *, frame_path, frame_source,
                               camera_index, captured_at, host, port, device_id,
                               fov_deg):
        """构造真实设备适配；本方法由对话框在 GUI 线程调用，但不做网络/相机等待。"""
        trust = self._pointing_station_trust()
        if not trust.get("trusted"):
            raise ValueError("站址不可信，拒绝创建机械指向会话")
        gimbal = self._activate_gimbal_if_needed()
        if gimbal is None:
            raise ValueError("无可用云台后端")
        from desktop.pointing_adapters import build_pointing_session, make_frame_provider
        from mbdsdr_ai.mount import AlpacaMount
        mount = AlpacaMount(host=host, port=port, device_id=device_id)
        frame_provider = make_frame_provider(
            frame_path=frame_path, frame_source=frame_source,
            camera_index=camera_index, captured_at=captured_at)

        def site_provider():
            return float(self._observer_lat), float(self._observer_lon)

        return build_pointing_session(
            request=request, gimbal=gimbal, mount=mount,
            frame_provider=frame_provider,
            site_provider=site_provider, fov_deg=float(fov_deg))

    def _open_sky_tour_dialog(self, *_args) -> None:
        """载入 JSON 天空导览；取消选择也给出可见回执，避免假活入口。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "载入 JSON 天空导览", "", "JSON 导览 (*.json)")
        if not path:
            self.statusBar().showMessage("未选择导览文件", MSG_QUICK)
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            from mbdsdr_ai.sky_tour import parse_tour
            document = parse_tour(raw)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._show_error_dialog(QMessageBox.Warning, "导览无效", "这个导览文件读不出来。下一步：换一个导览文件或检查文件格式后重试。\n原始信息：" + str(exc))
            return

        old = getattr(self, "_sky_tour_dialog", None)
        if old is not None:
            old.close()
        try:
            from desktop.sky_tour_dialog import SkyTourDialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from sky_tour_dialog import SkyTourDialog

        from mbdsdr_ai.new_spacetime import get_time_engine
        engine = get_time_engine()
        self._sky_tour_prev_time = engine.now_unix()
        self._sky_tour_prev_rate = engine.get_rate()
        dialog = SkyTourDialog(
            document, self, on_snapshot=self._apply_sky_tour_snapshot)
        dialog.closed.connect(self._restore_sky_tour_time)
        self._sky_tour_dialog = dialog
        dialog.show()
        self.statusBar().showMessage(
            f"已载入导览：{document.title}（{len(document.steps)} 步）", MSG_NORMAL)

    def _apply_sky_tour_snapshot(self, snapshot) -> None:
        """把导览快照应用到唯一时间引擎与天空视角；本方法只在 GUI 线程调用。"""
        from mbdsdr_ai.new_spacetime import get_time_engine
        engine = get_time_engine()
        engine.set_unix(float(snapshot.unix_s))
        engine.set_rate(float(snapshot.rate))
        sky = getattr(self, "sky_view", None)
        if sky is None:
            return
        sky._cancel_goto_anim()
        view = sky.view_state
        view.look_at(float(snapshot.view["center_az"]),
                     float(snapshot.view["center_alt"]))
        view.fov_deg = float(snapshot.view["fov_deg"])
        sky.update()

    def _restore_sky_tour_time(self) -> None:
        if not hasattr(self, "_sky_tour_prev_time"):
            return
        from mbdsdr_ai.new_spacetime import get_time_engine
        engine = get_time_engine()
        engine.set_unix(float(self._sky_tour_prev_time))
        engine.set_rate(float(self._sky_tour_prev_rate))
        self._sky_tour_dialog = None

    def _on_update_sat_tle(self, *_args, automatic: bool = False):
        """从 Celestrak 在线刷新内置 TLE；后台线程跑网络，失败保留内置，不崩。

        ``automatic`` 只由开窗后的过期自检定时器传 True：这类后台维护的结果
        不得顶掉用户正在读的设备/连接关键消息（见 ``_hold_status``）。
        手动入口（菜单 / 面板按钮 / QAction 的 ``triggered(bool)``）保持默认
        False，结果照常上状态栏。
        """
        if (self._tle_update_thread is not None
                and self._tle_update_thread.is_alive()):
            if not (automatic and self._status_hold_active()):
                self.statusBar().showMessage("TLE 正在更新中…，请稍候", MSG_NORMAL)
            return
        if self._loop_sat_tracker is None:
            self._init_loop_sat_catalog()
        if self._loop_sat_tracker is None:
            return
        self._tle_update_auto = bool(automatic)
        # 连「正在更新 TLE…」这条占位也不能写：状态栏只有一个消息位，
        # 开窗自检常落在用户刚看到设备回滚/掉线结论之后，占位一写就把关键
        # 消息顶掉，结果阶段再让位也已经晚了（2026-11-17 grp0a 复跑实测）。
        if not (automatic and self._status_hold_active()):
            self.statusBar().showMessage("正在更新 TLE…", MSG_NORMAL)
        tracker = self._loop_sat_tracker

        def _work():
            n, failure = 0, None
            try:
                n = int(tracker.update_tle_from_celestrak() or 0)
                failure = getattr(tracker, "last_refresh_failure", None)
            except Exception as e:  # noqa: BLE001 - 失败必须带码+原因回报
                failure = {"code": "tle_update_exception", "label": "TLE 更新异常",
                           "reason": str(e), "action": "查看日志后重试"}
            try:
                self._tle_update_result.emit((n, failure))
            except RuntimeError:
                pass      # 窗口已销毁（daemon 线程收尾）

        self._tle_update_thread = threading.Thread(
            target=_work, name="tle-update", daemon=True)
        self._tle_update_thread.start()

    def _on_tle_update_result(self, payload):
        """后台 TLE 刷新回 GUI：先收线程引用，再刷新面板与状态栏。"""
        self._tle_update_thread = None
        n, failure = payload
        self._refresh_sat_panel()
        # TLE 变了 → 早先算出的过境列表作废，倒计时必须按新星历重算。
        self.sat_track_panel.invalidate_passes()
        # 刷新成功：天空图立刻向执行侧目录重新投影并重画（此前要等下一次
        # 定时器，更早的实现里根本不变——刷新后仍画旧根数）。
        if n > 0:
            _st = getattr(self, "sat_tracker", None)
            if _st is not None:
                try:
                    _st.refresh()
                except Exception:
                    pass
        # 状态栏只渲染抓取链路给出的 code/label/reason/action：
        # 失败时必须有码和原因，绝不回落到与 code 无关的固定句子。
        # 但开窗自动刷新的结果要给设备/连接关键消息让位：那类消息只占一个
        # 展示窗口，被后台维护顶掉后用户就再也看不到（例：切换失败回滚）。
        # 星历状态并未丢失——卫星面板的日期行/陈旧档位已在上方刷新。
        if getattr(self, "_tle_update_auto", False) and self._status_hold_active():
            logger.info("自动 TLE 刷新结果让位给关键状态消息（n=%s, failure=%s）",
                        n, (failure or {}).get("code"))
            return
        from mbdsdr_ai.tle_fetch import tle_refresh_status_text
        msg = tle_refresh_status_text(n, failure)
        ok = n > 0 and not failure
        self.statusBar().showMessage(msg, MSG_NORMAL if ok else MSG_IMPORTANT)

    def _refresh_sat_panel(self, sats=None) -> None:
        """把 TLE 目录与**陈旧度**一起推到卫星面板（日期行 + 下拉项后缀）。

        陈旧档位不在这里判：``tle_band_badge`` 内部走
        ``mbdsdr_ai.tle_integrity.age_band`` 的 24h/7d/30d/90d 唯一分档表。
        面板级年龄取目录里**最老**的一颗（保守：只要有一颗失效就不能整体
        标成新鲜）。
        """
        tracker = self._loop_sat_tracker
        if tracker is None:
            return
        if sats is None:
            try:
                sats = tracker.list_satellites()
            except Exception:
                sats = []
        badges = {}
        worst_age = None
        worst_tier = None
        for s in sats:
            age = s.get("tle_age_days")
            badge = tle_band_badge(age, s.get("tle_tier"))[0]
            if badge:
                badges[s["name"]] = badge
            if age is not None:
                if worst_age is None or float(age) > worst_age:
                    worst_age = float(age)
                    worst_tier = s.get("tle_tier")
        self.sat_track_panel.populate_satellites(
            [s["name"] for s in sats], badges)
        self.sat_track_panel.set_tle_date(
            tracker.tle_date, age_days=worst_age, tier=worst_tier)

    def _menu_start_sat_track(self):
        """菜单项触发：等价于点面板上的开始按钮。"""
        name = self.sat_track_panel.current_satellite_name()
        if not name:
            return
        self._start_satellite_tracking(name, self.sat_track_panel.current_downlink_hz())

    def _sync_tracking_ui(self, tracking: bool) -> None:
        """跟踪状态 → 面板按钮 + 「停止卫星跟踪」动作（单一真相源出口）。

        启动/手动停止/过境结束自动停/断开清理都走这里：入口和退出必须同步，
        否则无目标时动作仍可点，点下去只会静默早退（假活）。
        """
        self.sat_track_panel.set_tracking_state(bool(tracking))
        act = getattr(self, "_sat_stop_action", None)
        if act is not None:
            act.setEnabled(bool(tracking))
            act.setToolTip("停止当前卫星跟踪并恢复原频率/模式" if tracking
                           else "当前无跟踪目标")

    def _tracking_policy_for(self, sat_name: str) -> Dict:
        """取某颗星的操作许可（P0-01 桌面侧唯一入口）。

        档位判定只在 ``mbdsdr_ai.tle_integrity.tracking_policy()`` 一处，
        桌面不再自己比较 ``tle_tier``/``age_days``。取的是**执行跟踪的那个
        tracker**（``_loop_sat_tracker``）：TLE 在线刷新写它、面板「TLE 日期」
        读它、每拍 ``current_position()["policy"]`` 也来自它；若改读天空图侧
        ``sat_tracker``，用户刚刷新的 TLE 不会体现在闸门上（刷新成功却仍被
        判成 dead 而拒跟踪）。取不到数（无 tracker、目录里没这颗星、条目
        字段异常）一律按 ``no_data`` 全禁止——缺数据不冒充可信。
        """
        from mbdsdr_ai.tle_integrity import tracking_policy
        tracker = getattr(self, "_loop_sat_tracker", None)
        if tracker is None or not hasattr(tracker, "tracking_policy_for"):
            return tracking_policy(None, "no_data")
        try:
            return tracker.tracking_policy_for(sat_name)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("卫星跟踪闸门取数失败（按禁止处理）：%s", exc)
            return tracking_policy(None, "no_data")

    def _confirm_tracking_policy(self, sat_name: str, policy: Dict) -> bool:
        """档位要求二次确认时问一句；默认按钮是「否」，误触不会直接调谐。"""
        ans = QMessageBox.warning(
            self, "星历精度不足，仍要开始跟踪？",
            f"{sat_name}：{policy.get('label', '')}\n"
            f"{policy.get('reason', '')}\n"
            f"建议：{policy.get('next_action', '')}\n\n"
            "多普勒校正会按这条星历算，误差会直接落在调谐频率上。仍要开始吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return ans == QMessageBox.Yes

    def _start_satellite_tracking(self, sat_name: str, downlink_freq_hz: float):
        """进入闭环自动跟踪：选星 -> 500ms 轮询 az/el/多普勒 -> 自动调谐 SDR。

        硬约束：
          - 调谐频率 = 下行频率 + 多普勒偏移（含多普勒校正）；
          - 仰角 < 5° 时停止并提示过境结束；
          - 无观测者位置时拒绝跟踪并提示。
        """
        if LoopSatTracker is None:
            self.statusBar().showMessage("卫星跟踪不可用（缺 skyfield 依赖）", MSG_NORMAL)
            return
        if self._observer_lat is None or self._observer_lon is None:
            self._sync_tracking_ui(False)
            self.statusBar().showMessage(
                "需要观测者位置：连接 GNSS 或在 gui_config.json 配置 observer_lat/lon",
                MSG_IMPORTANT)
            return

        # 重复开始守卫：跟踪中再次点「开始」（天空图开关/菜单/外部调用）
        # 会重走本函数。若直接继续，下面记录的「跟踪前频率」已是上一次
        # 多普勒后的频点，停跟踪时就回不到用户原来的调谐。同一目标按幂等
        # 忽略，切换目标先停旧跟踪（_stop 会把频率/模式写回，再开始才能记对 prev）。
        active = self._sat_tracking
        if active:
            current = str(getattr(self._loop_sat_tracker,
                                  "selected_name", "") or "")
            if not current or sat_name == current:
                self.statusBar().showMessage(
                    f"已在跟踪 {sat_name}，忽略重复开始", MSG_NORMAL)
                self._sync_tracking_ui(True)
                return
            self._stop_satellite_tracking()

        # 先拿到**执行跟踪的那个 tracker**，再问闸门：档位必须与接下来每拍
        # current_position()["policy"]、TLE 刷新目标、面板日期行同源。
        from mbdsdr_ai.sat_passes import GroundStation
        gs = GroundStation(lat_deg=self._observer_lat,
                           lon_deg=self._observer_lon)
        if self._loop_sat_tracker is None:
            self._loop_sat_tracker = LoopSatTracker(gs)
        else:
            # 切换观测站坐标后必须在 select_satellite 之前注入，
            # 否则 _build_satellite 仍用旧 Topos。
            self._loop_sat_tracker.ground_station = gs

        # 星历闸门（P0-01）：能不能开始跟踪、要不要先确认，只由 tracking_policy_for
        # 一处说了算。过期/身份不符/无数据都走同一套禁止策略——不在这里另写一套
        # age_days/tle_tier 比较，否则两处档位迟早对不上。
        policy = self._tracking_policy_for(sat_name)
        if not policy.get("command_allowed"):
            self._sync_tracking_ui(False)
            self.statusBar().showMessage(
                f"不跟踪 {sat_name}：{policy.get('label', '')}"
                f"（{policy.get('reason', '')}）→ {policy.get('next_action', '')}",
                MSG_IMPORTANT)
            return
        if policy.get("require_confirm") and not self._confirm_tracking_policy(
                sat_name, policy):
            self._sync_tracking_ui(False)
            self.statusBar().showMessage(
                "已取消卫星跟踪（星历精度需确认后再开始）", MSG_NORMAL)
            return

        if not self._loop_sat_tracker.select_satellite(sat_name):
            self.statusBar().showMessage(f"无法选中卫星 {sat_name}", MSG_NORMAL)
            return
        self._loop_sat_tracker.set_downlink_freq(downlink_freq_hz)

        # 多普勒链路补偿：与跟踪环同一 tracker/目标，唯一真相源
        # （RX 调谐预偏 + TX 发射预偏共用；不锁定则补偿关闭）。
        from mbdsdr_ai.doppler_link import get_compensator
        comp = get_compensator()
        comp.tracker = self._loop_sat_tracker
        comp.arm_target(sat_name, downlink_freq_hz)

        # 记录调谐前频率/模式，过境结束后恢复
        self._sat_track_prev_freq_hz = self._vfo_center_hz
        self._sat_track_prev_mode = getattr(self.control_panel, "_current_mode", "FM")
        # 气象卫星 APT 用 WFM 接收；业余中继沿用当前模式
        if sat_name.upper().startswith(("NOAA", "METEOR", "FENGYUN")):
            self._sat_track_mode = "WFM"
        else:
            self._sat_track_mode = self._sat_track_prev_mode or "FM"

        # 新一次过境：误差统计从零开始，不混入上一次的样本
        rec = getattr(self, "_gimbal_error", None)
        if rec is not None:
            rec.reset()
        self._gimbal_cycle_seq = 0
        self._last_gimbal_cycle = None
        self._sat_tracking = True      # 跟踪中：由单帧定时器每帧驱动
        self._sync_tracking_ui(True)
        no_backend = self._active_sdr_backend is None
        self.statusBar().showMessage(
            f"开始跟踪 {sat_name}（下行 {downlink_freq_hz/1e6:.4f} MHz）"
            + ("；未连接 SDR：仅显示预测频率/多普勒，未下发硬件调谐"
               if no_backend else ""),
            MSG_IMPORTANT if no_backend else MSG_NORMAL)
        self._poll_satellite_track()  # 立即先调谐一次
        self._refresh_tx_readout()    # 目标切换 → 发射预偏读数立即重算

    def _poll_satellite_track(self):
        """500ms 轮询：取实时 az/el/多普勒 -> 自动调谐 SDR -> 刷新面板。"""
        if self._loop_sat_tracker is None:
            return
        t_cycle = time.monotonic()
        pos = self._loop_sat_tracker.current_position()
        t_pos = time.monotonic()
        # 链路补偿状态（唯一真相源；失效自动关闭 + 原因上芯片）
        from mbdsdr_ai.doppler_link import get_compensator
        from mbdsdr_ai.sat_passes import VISIBLE_MIN_ALT_DEG
        comp = get_compensator()
        comp.refresh(pos)
        self._update_doppler_chip(comp)
        # 判据先全部算完，UI 刷新统一放到末尾：显示层异常不得吞掉停跟踪。
        trackable = True
        if not pos.get("valid"):
            # 目标位置失效：云台跟随不能对着过期方位继续下发，诚实解锁并提示
            if self._gimbal_follow:
                self._stop_gimbal_follow(
                    "目标位置失效，云台跟随已停止并解锁（保持最后指向）")
            trackable = False
        elif float(pos["elevation"]) < VISIBLE_MIN_ALT_DEG:
            # 仰角低于可见门：卫星不可见 → 跟踪与云台一起明确停止，不向地平线下发角
            el = float(pos["elevation"])
            if self._sat_reception is not None and self._sat_reception.active:
                self._stop_satellite_reception("pass_ended")
            else:
                self._stop_satellite_tracking()
            self.statusBar().showMessage(
                f"卫星不可见（仰角 {el:.1f}° < {VISIBLE_MIN_ALT_DEG:g}°），"
                "跟踪与云台跟随已停止",
                MSG_IMPORTANT)
            trackable = False
        if trackable:
            self._apply_satellite_tick(pos, comp, t_cycle, t_pos)
        # 判据已执行完，这里才刷新显示。try/except 只为不让面板异常带崩
        # tick 体后续步骤，不替代上面的顺序修复。
        try:
            from mbdsdr_ai.new_spacetime import get_time_engine
            frame_now_unix = float(get_time_engine().now_unix())
        except Exception:
            frame_now_unix = None      # 面板显示「倒计时暂停」，不回退墙钟
        try:
            self.sat_track_panel.update_position(
                pos, now_unix=frame_now_unix)
        except Exception:
            logger.exception(
                "卫星跟踪面板刷新失败（判据已先执行，不影响停跟踪/调谐）")

    def _apply_satellite_tick(self, pos, comp, t_cycle, t_pos):
        """跟踪可继续时的一拍：调谐 SDR + 星点亮 + 云台跟随（判据见调用方）。"""
        el = float(pos["elevation"])
        # 核心：调谐频率 = 下行频率 + 多普勒偏移（补偿开启时）；
        # 用户关闭补偿 → 调谐标称下行（诚实不补偿，不沿用过期偏移）。
        tune_hz = comp.rx_freq()
        if tune_hz is None:
            tune_hz = float(self._loop_sat_tracker.downlink_freq_hz())
        # 执行层闸门（P0-01）：本次位置结果自带 policy（= tracking_policy_for()
        # 同一份），allow_tune=False 就绝不下发。开始时的闸门只管「能否进入」，
        # 跟踪中途星历可能被刷新/身份复核，故每一拍下发前都要再读一次；
        # 这里不比较 tle_tier/age_days——档位只在 tle_integrity 一处判定。
        # 口径（D-7 方案 A）：dead/unknown 才是 0 次；expired 是「确认后 1 次」
        # （TRACKING_MODES["expired"]["tune"] == "confirm"），别把 expired 当 dead。
        tune_policy = pos.get("policy") or {}
        if tune_policy.get("allow_tune"):
            self._sat_tune_blocked_reason = ""
            try:
                # 逐拍调星经 `_on_tune_sdr` → `_apply_hw_action("调谐")`，
                # 录音中心频率记账已在该收口内完成；这里不再补记一次，否则
                # 同一拍会写两条重复事件。也不要改回直调 backend.set_frequency。
                self._on_tune_sdr(float(tune_hz), self._sat_track_mode)
                self._sat_tune_failed_reason = ""
            except Exception as exc:  # noqa: BLE001 - 必须留痕，不许静默
                reason = f"{type(exc).__name__}: {exc}"
                logger.debug("卫星跟踪调谐下发失败：%s", reason)
                if reason != getattr(self, "_sat_tune_failed_reason", ""):
                    self._sat_tune_failed_reason = reason
                    self.statusBar().showMessage(
                        f"调谐下发失败：{reason}", MSG_IMPORTANT)
        else:
            blocked = (
                f"{tune_policy.get('label') or '星历不可用'}"
                f"（{tune_policy.get('reason') or '无可用星历'}）"
                f" → {tune_policy.get('next_action') or '请更新星历'}")
            if blocked != getattr(self, "_sat_tune_blocked_reason", ""):
                self._sat_tune_blocked_reason = blocked
                self.statusBar().showMessage(
                    f"未下发调谐：{blocked}", MSG_IMPORTANT)
        # 星点亮：主听 VFO 带内 SNR 过门限 -> 天空图该星加辉光环
        # （点星即听闭环下半场："信号出现星点亮"）。
        try:
            sat_name = str(getattr(self._loop_sat_tracker,
                                   "selected_name", "") or "")
            snr = self.spectrum.compute_snr_db() \
                if hasattr(self, "spectrum") else None
            now_present = _snr_signal_present(snr, self._sat_signal_present)
            if now_present != self._sat_signal_present and sat_name:
                self._sat_signal_present = now_present
                sv = getattr(self, "sky_view", None)
                if sv is not None and hasattr(sv, "set_sat_signal"):
                    sv.set_sat_signal(sat_name, now_present)
        except Exception:
            pass
        # 云台跟随：同一拍驱动天线指向卫星（调谐与云台天然同步、单点停止）。
        # 经整形器：死区 + 最小间隔 + 速率上限，目标到位后不再重复下发。
        # 指令为**绝对角** (az, el)，不是增量；误差按球面角距统计。
        # 下发在后台线程（GUI 线程每拍最多等 GIMBAL_DISPATCH_GRACE_S）：
        # 慢响应/永不应答的后端不得冻住界面。
        if self._gimbal_follow:
            trust = self._pointing_station_trust()
            if not trust.get("trusted"):
                reasons = "；".join(trust.get("reasons") or []) or "站址不可信"
                self._stop_gimbal_follow(
                    f"站址不可信，云台跟随已停止：{reasons}", important=True)
                return
            if not self._gimbal_available():
                self._stop_gimbal_follow(
                    "云台后端已离线，跟随已停止（不再下发角度）", important=True)
                return
            # ① 先收上一拍的在途指令（可能已完成、异常或已超时）。
            self._collect_gimbal_task()
            if not self._gimbal_follow:
                return
            # ② 指令仍在途：本拍不叠加新指令；整形器也不得先走
            #    （否则指令没发却已按「已下发」记账，下一拍会被死区吃掉）。
            if self._gimbal_task_running():
                self.statusBar().showMessage(
                    "云台指令等待应答中（后台执行，界面未阻塞）"
                    f" · {self.gimbal_accuracy_text()}", MSG_QUICK)
                return
            try:
                gc = self._activate_gimbal_if_needed()
                if gc is None:
                    self._stop_gimbal_follow(
                        "云台后端已离线，跟随已停止（不再下发角度）",
                        important=True)
                    return
                az = float(pos.get("azimuth") or 0.0)
                limiter = getattr(self, "_gimbal_limiter", None)
                t_plan = time.monotonic()
                cmd = (limiter.plan(az, el) if limiter is not None
                       else (az, el))
                t_cmd = time.monotonic()
                # 指令没触发整形器下发时，仍用「当前生效的绝对角」与真角比，
                # 这样死区/限速造成的滞后也会进过境误差统计。
                effective = cmd
                if effective is None and limiter is not None:
                    effective = limiter.last_command
                if effective is None:
                    return
                ctx = {"cmd": cmd, "effective": effective,
                       "truth_az": az, "truth_el": el,
                       "t_cycle": t_cycle, "t_pos": t_pos,
                       "t_plan": t_plan, "t_cmd": t_cmd}
                if cmd is None:
                    # 死区/限速抑制：没有下发，但仍记账（含指令侧滞后）。
                    # 记账入参必须与 ``_apply_gimbal_result`` 的 ``task.get("ctx")``
                    # 约定一致：传 ctx 本身会让 az/el 读成 0°，整条误差统计失真。
                    self._apply_gimbal_result({"ctx": ctx}, {}, 0.0)
                    return
                # 下发 + 本拍收结果（快速后端在同一拍落地；
                # 慢后端返回 False，状态栏提示等待中，下一拍再收）
                self._gimbal_dispatch_async(gc, cmd, ctx)
            except Exception as e:      # noqa: BLE001 - 原因必须可见，不许静默
                self._stop_gimbal_follow(
                    "云台跟随异常已停止："
                    f"{e.__class__.__name__}: {e}", important=True)

    def _update_doppler_chip(self, comp) -> None:
        """把链路补偿状态写进顶栏芯片（标称/实际/Δ + 开关 + 失效原因）。"""
        st = comp.state
        if st.target_name and st.valid and st.doppler_hz is not None:
            nominal = st.downlink_hz / 1e6
            actual = (st.corrected_freq_hz or 0.0) / 1e6
            self.doppler_chip.setText(
                f"Δ {st.doppler_hz:+,.0f} Hz · {nominal:.4f}→{actual:.4f}")
            if self.doppler_chip.isChecked() != st.enabled:
                self.doppler_chip.blockSignals(True)
                self.doppler_chip.setChecked(st.enabled)
                self.doppler_chip.blockSignals(False)
            self.doppler_chip.setToolTip(
                f"多普勒补偿（{st.target_name}）：调谐中心 = 标称 + Δ；"
                "点击关闭补偿（调谐回标称）")
        else:
            if self.doppler_chip.isChecked():
                self.doppler_chip.blockSignals(True)
                self.doppler_chip.setChecked(False)
                self.doppler_chip.blockSignals(False)
            self.doppler_chip.setText("多普勒 --")
            if st.reason:
                self.doppler_chip.setToolTip(f"补偿已关闭：{st.reason}")
            else:
                # 无有效目标且无原因（过境结束、目标被清，最常见）：tooltip 必须
                # 跟着变成「无补偿」，不能留着上一颗星的「点击关闭补偿」。
                self.doppler_chip.setToolTip(
                    "无有效目标：当前不施加多普勒补偿；"
                    "跟踪卫星并开启补偿后这里显示 Δ")

    def _on_doppler_chip_toggled(self, checked: bool):
        """芯片开关：关补偿 → 调谐回标称下行（不沿用过期偏移）。"""
        from mbdsdr_ai.doppler_link import get_compensator
        comp = get_compensator()
        ok = comp.set_enabled(bool(checked))
        if not ok:
            # 后端补偿活动 → 复位开关并提示冲突原因（防双补偿）
            self.doppler_chip.blockSignals(True)
            self.doppler_chip.setChecked(False)
            self.doppler_chip.blockSignals(False)
            self.statusBar().showMessage(comp.state.reason, MSG_NORMAL)
            self._refresh_tx_readout()
            return
        self._refresh_tx_readout()
        if not checked and self._loop_sat_tracker is not None:
            try:
                self._on_tune_sdr(
                    float(self._loop_sat_tracker.downlink_freq_hz()),
                    self._sat_track_mode)
            except Exception:
                pass

    def _stop_satellite_tracking(self):
        """停止闭环跟踪，恢复用户之前的接收频率。"""
        controller = getattr(self, "_sat_reception", None)
        if controller is not None and controller.active and not controller.stopping:
            self._stop_satellite_reception("tracking_stopped")
            return
        active = self._sat_tracking
        # 没在跟踪（无跟踪状态 + 无云台跟随）时不做回写/不刷"已停止"：断开/退出
        # 路径会无条件调用本方法。但"跟踪中"的可见状态必须无条件复位——
        # 自动停（过境结束）与手动关开关都走这里，残留勾选就是假状态
        # （test_auto_stop_resets_sky_button 钉住）。
        if not active and not self._gimbal_follow:
            self._sync_sky_track_btn(False)
            self._sync_tracking_ui(False)
            self._refresh_tx_readout()
            return
        self._sat_tracking = False
        # 链路补偿随跟踪一起诚实关闭（不锁定 → 无补偿，不残留过期偏移）
        try:
            from mbdsdr_ai.doppler_link import get_compensator
            get_compensator().clear("跟踪停止")
            self._update_doppler_chip(get_compensator())
        except Exception:
            pass
        self._sync_tracking_ui(False)
        self._sync_sky_track_btn(False)  # 自动停（过境结束）也复位天空图开关
        if self._gimbal_follow:
            # 云台跟随随跟踪单点停止：复位开关 + 下发停机（固件负值=释放）。
            # 停止路径也必须有界：挂死后端不得让「停止跟踪」卡住界面。
            self._gimbal_follow = False
            self._drop_gimbal_task()
            limiter = getattr(self, "_gimbal_limiter", None)
            if limiter is not None:
                limiter.reset()
            self._sync_sky_gimbal_btn(False)
            self._stop_gimbal_backend_bounded()
            # 跟踪停止时天空图不再有「我的天线指向」：清掉波束与指针。
            self._clear_sky_antenna_pointing()
        if self._sat_track_prev_freq_hz is not None:
            mode = self._sat_track_prev_mode or "FM"
            try:
                self._on_tune_sdr(self._sat_track_prev_freq_hz, mode)
            except Exception:
                pass
        self._sat_track_prev_freq_hz = None
        # 星点亮复位：停止跟踪即熄灭（不残留假亮）
        if self._sat_signal_present:
            self._sat_signal_present = False
            try:
                sv = getattr(self, "sky_view", None)
                name = getattr(self._loop_sat_tracker, "selected_name", "")
                if sv is not None and name and hasattr(sv, "set_sat_signal"):
                    sv.set_sat_signal(str(name), False)
            except Exception:
                pass
        self.statusBar().showMessage("卫星跟踪已停止", MSG_NORMAL)
        self._refresh_tx_readout()

    def _on_frame_tick(self):
        """唯一的 500 ms 帧：天空刷新与卫星跟踪读同一拍，节流各不相同。

        合并前是两个定时器（天空 5000 ms、跟踪 500 ms）；若直接取其一，
        天空会在未跟踪时停摆、或跟踪被拖到 5 s 才调谐一次。这里用同一个
        帧计数器表达两种频率：跟踪每帧跑，天空每 ``_SKY_FRAME_EVERY`` 帧
        跑一次。改任一节流只影响该项，不会连带改掉另一项。
        """
        self._frame_seq += 1
        controller = getattr(self, "_sat_reception", None)
        if (controller is not None and controller.active and not controller.stopping
                and controller.record_enabled and not self._recording):
            self._stop_satellite_reception("recording_stopped")
        if self._sat_tracking:
            self._poll_satellite_track()
        if self._frame_seq % self._SKY_FRAME_EVERY == 0:
            self._update_sky_satellites()
        if self._frame_seq % 4 == 0:
            self._refresh_remote_sky_snapshot()

    def _update_sky_satellites(self):
        """天空图周期任务：仅刷新新时空授时信息。

        卫星位置统一由 SatelliteTracker（mbdsdr_ai.orbit 真实 celestrak TLE）
        以自身定时器驱动；原 decoders.BUILTIN_TLE 硬编码 TLE 计算路径已移除，
        避免两套卫星数据冲突。
        """
        # 新时空：更新授时信息（每30秒NTP同步一次，其余用系统时间）
        self._update_time_info()
        # 云台后端可用性可能随 ai-sdr-mini 连接状态变化，周期刷新按钮态
        self._refresh_gimbal_availability()

    def _update_time_info(self):
        """更新新时空授时信息到天空图（NTP 查询走后台线程，绝不压 GUI）。

        旧实现把 ``get_time_info(prefer_ntp=True)`` 同步跑在 UI 线程：NTP 一慢
        整个界面就僵住（每 30 拍一次），而 ``except: pass`` 又让失败完全不可见。
        现在本线程只拿拍数与起线程，结果经 ``_time_info_ready`` 排队回 UI。
        """
        th = self._time_info_thread
        if th is not None and th.is_alive():
            return                      # 上一拍还没回来：本拍放过，绝不叠线程
        self._ntp_sync_counter = getattr(self, "_ntp_sync_counter", 0) + 1
        # 每30次更新（约150秒）做一次NTP同步，其余用系统时间
        do_ntp = (self._ntp_sync_counter % 30 == 1)

        def _work():
            try:
                from mbdsdr_ai.new_spacetime import get_time_info
                info = get_time_info(prefer_ntp=do_ntp)
                payload = {
                    "utc_time": info.utc_time,
                    "gps_week": int(info.gps_time // 604800) if info.gps_time else 0,
                    "gps_tow": info.gps_time % 604800 if info.gps_time else 0,
                    "ntp_server": info.ntp_server,
                    "ntp_status": info.source,
                    "clock_offset_ms": info.clock_offset_ms,
                }
            except Exception as e:  # noqa: BLE001 - 失败必须带原因回报
                payload = {"error": f"{e.__class__.__name__}: {e}"}
            try:
                self._time_info_ready.emit(payload)
            except RuntimeError:
                pass      # 窗口已销毁（daemon 线程收尾）

        self._time_info_thread = threading.Thread(
            target=_work, name="time-info", daemon=True)
        self._time_info_thread.start()

    def _on_time_info_ready(self, payload):
        """后台授时回 GUI：成功写天空图；失败写状态栏（同一原因只报一次）。

        不在这里清 ``_time_info_thread``：槽可能在下一拍已起新线程之后才排队
        执行，清掉会把新线程当成「无在途」从而叠线程。是否在途只由
        ``is_alive()`` 判定。
        """
        err = str((payload or {}).get("error") or "")
        if err:
            if err != self._time_info_last_error:
                self._time_info_last_error = err
                self.statusBar().showMessage(
                    f"授时信息获取失败：{err}", MSG_IMPORTANT)
            return
        self._time_info_last_error = ""
        self.sky_view.set_time_info(payload)

    # ========================================================================
    # 真实串口 GNSS（NMEA）轮询
    # ========================================================================

    def _auto_connect_gnss_async(self):
        """零配置自动连接 GNSS：插上就用，不让用户填端口/波特率。

        端口号（COM4/COM10）和波特率是 USB-串口芯片的实现细节，不是用户
        该关心的事。这里在**后台线程**调 ``RealGNSSMonitor.start(None, …)``
        （内部走 ``SerialGNSSReader.auto_detect``：候选端口 × 5 档波特率扫描
        + NMEA 校验和判据，只在读到 ≥3 条合法语句时才锁定），认出即静默
        连上；没认出就每 15 s 再试，直到成功或用户手动断开/指定端口，
        全程不弹框、不阻塞首帧。用户手动断开后不会偷偷重连。

        让位条件（尊重显式意图）：用户手动断开过、或手动指定过端口 → 不再自动。
        """
        if self._gnss is None or self._gnss_auto_disabled:
            return
        if os.environ.get("MBDSDR_OFFLINE") == "1":
            return                      # 测试/CI 进程不碰真实串口
        if getattr(self._gnss, "reader_available", True) is False:
            # 缺 pyserial 等依赖：再重试一万次也不会成功，明确告知并停止。
            logger.warning("GNSS 串口读取器不可用（缺少 pyserial）：停止自动重试")
            try:
                self.statusBar().showMessage(
                    "缺少串口组件 pyserial：GNSS 自动连接已停止（不再反复重试）。"
                    "下一步：安装 pyserial 后重启，或改用「手填坐标」设置观测地点。",
                    MSG_IMPORTANT)
            except RuntimeError:
                pass
            return
        try:
            # is_connected 是 @property（gnss_monitor.py:488），不是方法。
            # 旧写法 ``is_connected()`` 会对 bool 调用，抛 TypeError 被吞掉，
            # 后果是「已连接时不会提前返回」→ 线程结束后再次 start(None, 9600)
            # 重扫串口 → 把已有连接打断（真机实测出现过 12.6 s 无有效 NMEA）。
            if self._gnss.is_connected:
                return
        except Exception:
            pass
        th = self._gnss_auto_thread
        if th is not None and th.is_alive():
            return
        retry = self._gnss_retry_timer
        if retry is not None and retry.isActive():
            return
        if getattr(self._gnss, "started", False):
            # 失联恢复必须重拨上次真实打开的端点；配置口可能仍是空的自动探测值。
            port = str(getattr(self._gnss, "port", None) or self._gnss_port or "").strip()
            baud = int(getattr(self._gnss, "baudrate", None) or self._gnss_baudrate or 9600)
        else:
            port = (self._gnss_port or "").strip()
            baud = int(self._gnss_baudrate or 9600)
        self._gnss_auto_generation += 1
        generation = self._gnss_auto_generation
        self._gnss_auto_thread = threading.Thread(
            target=self._gnss_auto_worker, args=(port, baud, generation),
            name="gnss-auto", daemon=True)
        self._gnss_auto_thread.start()

    def _gnss_auto_worker(self, port: str, baud: int, generation: int) -> None:
        """后台线程：只做串口探测/打开，绝不碰控件（结果走信号回 GUI）。"""
        ok = False
        detail = ""
        try:
            with self._gnss_start_lock:
                if (generation != self._gnss_auto_generation
                        or self._gnss_auto_disabled):
                    return
                ok = bool(self._gnss.start(port or None, baud))
                if (generation != self._gnss_auto_generation
                        or self._gnss_auto_disabled):
                    # 用户在自动探测期间手动断开：迟到打开的串口立即关闭，
                    # 不能继续保留在线状态或发布旧代次的成功结果。
                    try:
                        self._gnss.stop()
                    except Exception as stop_error:  # noqa: BLE001
                        logger.debug("GNSS 迟到连接清理失败: %s", stop_error)
                    return
        except Exception as e:          # noqa: BLE001 - 探测失败不许崩
            detail = f"{type(e).__name__}: {e}"
        try:
            self._gnss_auto_done.emit(ok, detail or ("" if ok else str(getattr(self._gnss, "last_error", "") or "")), generation)
        except RuntimeError:
            pass                        # 窗口已销毁，正常退出路径

    @Slot(bool, str, int)
    def _on_gnss_auto_done(self, ok: bool, detail: str,
                           generation: Optional[int] = None) -> None:
        """GUI 线程：自动连接结果落地 + 失败静默重试。"""
        if generation is not None and (
                generation != self._gnss_auto_generation
                or self._gnss_auto_disabled):
            return
        if ok:
            port = getattr(self._gnss, "port", None) or "自动识别"
            baud = getattr(self._gnss, "baudrate", None)
            self._gnss_auto_tries = 0
            self._gnss_last_fail_detail = ""
            logger.info("GNSS 自动连接成功: %s @ %s", port, baud)
            try:
                self.statusBar().showMessage(
                    f"GNSS 已自动连接: {port} @ {baud}，正在搜星…", MSG_NORMAL)
            except RuntimeError:
                pass
            return
        # 没插 / 没认出来：静默重试，绝不弹框打扰（插上即用的前提是别烦人）
        self._gnss_last_fail_detail = str(detail or "").strip()
        self._gnss_auto_tries += 1
        if getattr(self._gnss, "reader_available", True) is False:
            # 缺 pyserial：不排程退避重试（无限重试没有意义），状态标签会写明原因。
            return
        if self._gnss_auto_disabled:
            return
        exponent = min(self._gnss_auto_tries - 1, 5)
        delay_ms = min(30_000, 1_000 * (2 ** exponent))
        if detail:
            logger.debug("GNSS 自动探测失败（第 %d 次）：%s",
                         self._gnss_auto_tries, detail)
        try:
            if self._gnss_retry_timer is None:
                self._gnss_retry_timer = QTimer(self)
                self._gnss_retry_timer.setSingleShot(True)
                self._gnss_retry_timer.timeout.connect(
                    self._auto_connect_gnss_async)
            self._gnss_retry_timer.start(delay_ms)
        except RuntimeError:
            pass

    def _open_gnss_dialog(self):
        """弹出 GNSS 串口连接对话框：选串口号（如 COM10）+ 波特率。

        串口号留空 → auto_detect 自动扫描所有候选口。确定后先断开旧连接再按新参数
        start()；打开失败不抛异常，仅在状态栏提示。成功/失败均持久化到 gui_config.json。
        """
        if self._gnss is None:
            QMessageBox.warning(self, "无法连接 GNSS 接收机", "缺少串口组件 pyserial，读不到 GNSS。下一步：安装 pyserial 后重启，或改用「手填坐标」设置观测地点。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("连接 GNSS")
        form = QFormLayout(dlg)
        port_edit = QLineEdit(self._gnss_port)
        port_edit.setPlaceholderText("留空 = 自动识别（推荐，插上就能用）")
        form.addRow("串口号:", port_edit)
        baud_combo = QComboBox()
        for b in (9600, 19200, 38400, 57600, 115200):
            baud_combo.addItem(str(b), b)
        idx = baud_combo.findData(self._gnss_baudrate)
        if idx >= 0:
            baud_combo.setCurrentIndex(idx)
        form.addRow("波特率:", baud_combo)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.Accepted:
            return
        port = port_edit.text().strip()
        baud = int(baud_combo.currentData())
        self._gnss_port = port
        self._gnss_baudrate = baud
        # 显式端口也是有效恢复目标；只有「手动断开」才永久关闭自动恢复。
        self._gnss_auto_generation += 1
        self._gnss_auto_disabled = False
        try:
            if self._gnss_retry_timer is not None:
                self._gnss_retry_timer.stop()
        except RuntimeError:
            pass
        # 权威持久化源是 settings（desktop_settings.json）；gui_config 不再写
        self.settings.set("gnss_port", port)
        self.settings.set("gnss_baudrate", int(baud))
        monitor = self._gnss
        generation = self._gnss_auto_generation
        # 复用单一 in-flight 槽：自动恢复/轮询/断开清理/关窗 join 都能看到
        # 这次显式连接，避免第二个 worker 同时改串口或把代次抢走。
        self._gnss_auto_thread = threading.Thread(
            target=self._gnss_explicit_worker,
            args=(monitor, port, baud, generation),
            name="gnss-explicit", daemon=True)
        self._gnss_auto_thread.start()
        self.statusBar().showMessage(
            f"正在连接 GNSS: {port or '自动检测'} @ {baud}…", MSG_NORMAL)
        try:
            self._save_gui_config()
        except Exception:
            pass

    def _gnss_explicit_worker(self, monitor, port: str, baud: int,
                              generation: int) -> None:
        """后台执行显式 stop/start；锁内复核代次，迟到连接立即回滚。"""
        ok = False
        detail = ""
        try:
            with self._gnss_start_lock:
                if (generation != self._gnss_auto_generation
                        or self._gnss_auto_disabled
                        or self._gnss is not monitor):
                    return
                monitor.stop()
                if (generation != self._gnss_auto_generation
                        or self._gnss_auto_disabled
                        or self._gnss is not monitor):
                    return
                ok = bool(monitor.start(port or None, baud))
                if (generation != self._gnss_auto_generation
                        or self._gnss_auto_disabled
                        or self._gnss is not monitor):
                    try:
                        monitor.stop()
                    except Exception as stop_error:  # noqa: BLE001
                        logger.debug("GNSS 显式迟到连接清理失败: %s", stop_error)
                    return
        except Exception as e:  # noqa: BLE001 - 连接失败只通过信号回 GUI
            detail = f"{type(e).__name__}: {e}"
        try:
            self._gnss_explicit_done.emit(ok, detail, generation)
        except RuntimeError:
            pass

    @Slot(bool, str, int)
    def _on_gnss_explicit_done(self, ok: bool, detail: str,
                               generation: Optional[int] = None) -> None:
        """GUI 线程接收显式连接结果；失败接入同一退避重试状态机。"""
        if generation is not None and (
                generation != self._gnss_auto_generation
                or self._gnss_auto_disabled):
            return
        if ok:
            port = getattr(self._gnss, "port", None) or self._gnss_port or "自动识别"
            baud = getattr(self._gnss, "baudrate", None) or self._gnss_baudrate
            self._gnss_auto_tries = 0
            self._gnss_last_fail_detail = ""
            try:
                self.statusBar().showMessage(
                    f"GNSS 已连接（{port} · {baud} bps）· 等待定位…", MSG_NORMAL)
            except RuntimeError:
                pass
            return
        try:
            self.statusBar().showMessage(
                f"GNSS 连接失败（{self._gnss_port or '自动检测'} · {self._gnss_baudrate} bps）"
                f"：{detail or '未返回原因'}；将按退避重试",
                MSG_IMPORTANT,
            )
        except RuntimeError:
            pass
        self._on_gnss_auto_done(False, detail, generation)

    def _disconnect_gnss(self):
        """手动断开 GNSS 串口（保留轮询定时器，状态栏回到“未连接”）。

        用户主动断开 = 明确不要连。自动探测机制从此让位，不再后台重连。
        """
        if self._gnss is None:
            return
        self._gnss_auto_generation += 1
        self._gnss_auto_disabled = True
        try:
            if self._gnss_retry_timer is not None:
                self._gnss_retry_timer.stop()
        except RuntimeError:
            pass
        stop_failed = False
        try:
            monitor = self._gnss
            worker = self._gnss_auto_thread
            cleanup_generation = self._gnss_auto_generation
            if worker is not None and worker.is_alive():
                # 自动探测可能长时间占用 start()；GUI 只负责失效代次，
                # 真正 stop() 等 worker 返回后在后台线程完成。
                self._gnss_cleanup_thread = threading.Thread(
                    target=self._stop_gnss_after_worker,
                    args=(monitor, worker, cleanup_generation),
                    name="gnss-disconnect-cleanup", daemon=True)
                self._gnss_cleanup_thread.start()
            else:
                with self._gnss_start_lock:
                    if monitor.stop() is False:
                        stop_failed = True
                        logger.warning("GNSS 已断开，但串口释放未确认: %s",
                                       getattr(monitor, "last_stop_error", ""))
        except Exception as exc:  # noqa: BLE001
            stop_failed = True
            logger.warning("GNSS 断开清理请求失败: %s", exc)
        try:
            from mbdsdr_ai.runtime_sources import get_runtime_sources
            runtime = get_runtime_sources()
            # release() 只回退时间/站址，不清 _fix_record；静态站址时天空图
            # 也不会调用 set_gnss_position，必须显式写 none 撤销旧 fix 缓存。
            runtime.record_fix({"source": "none", "connected": False})
            runtime.release("用户手动断开 GNSS")
        except Exception:
            pass
        # 点击断开当下就撤销 UI/天空/runtime 的旧 fix，不等下一个轮询周期。
        self._poll_gnss()
        cleanup = self._gnss_cleanup_thread
        releasing = cleanup is not None and cleanup.is_alive()
        self.statusBar().showMessage(
            "GNSS 已断开，但串口释放未确认" if stop_failed
            else "GNSS 已断开（正在释放串口）" if releasing
            else "GNSS 已断开",
            MSG_NORMAL)

    @staticmethod
    def _finish_gnss_shutdown(owner, monitor, worker, generation: int, *,
                              worker_timeout: float = 16.0,
                              lock_timeout: float = 1.0,
                              result=None):
        """后台限时收尾；任何未完成步骤都返回 False，绝不假报关闭成功。"""
        def finish(ok: bool, error: str):
            if result is not None:
                result.append((ok, error))
            return ok, error

        deadline = time.monotonic() + max(
            0.0, worker_timeout if worker is not None else lock_timeout)
        if worker is not None:
            try:
                worker.join(timeout=max(0.0, worker_timeout))
            except Exception as exc:  # noqa: BLE001
                return finish(False, f"GNSS worker join failed: {exc}")
            if worker.is_alive():
                return finish(False, "GNSS worker did not stop before timeout")
        remaining = max(0.0, deadline - time.monotonic())
        if not owner._gnss_start_lock.acquire(timeout=remaining):
            return finish(False, "GNSS start lock did not become available")
        try:
            # 用户可能已显式重连；旧断开的清理不能关掉新一代会话。
            if (generation != owner._gnss_auto_generation
                    or owner._gnss is not monitor):
                return finish(False, "GNSS shutdown generation is no longer current")
            try:
                stopped = monitor.stop()
            except Exception as exc:  # noqa: BLE001
                return finish(False, f"GNSS stop failed: {exc}")
            if stopped is False:
                detail = (getattr(monitor, "last_stop_error", None)
                          or getattr(getattr(monitor, "_reader", None),
                                     "last_stop_error", None)
                          or "GNSS hardware shutdown is unconfirmed")
                return finish(False, str(detail))
            return finish(True, "")
        finally:
            owner._gnss_start_lock.release()

    def _stop_gnss_after_worker(self, monitor, worker, generation: int) -> None:
        """手动断开后的后台收尾：join 与锁等待均有界。"""
        ok, error = self._finish_gnss_shutdown(
            self, monitor, worker, generation, result=None)
        if not ok:
            logger.warning("GNSS 断开清理未完成: %s", error)

    def _shutdown_gnss_bounded(self) -> bool:
        """关窗只做短等待；慢硬件清理独立后台执行且阻止假成功。"""
        monitor = self._gnss
        if monitor is None:
            self._runtime_shutdown_error = None
            return True
        cleanup = self._gnss_cleanup_thread
        if cleanup is not None and cleanup.is_alive():
            self._runtime_shutdown_error = "GNSS 串口仍在关闭中"
            return False
        worker = self._gnss_auto_thread
        generation = self._gnss_auto_generation
        result = []
        cleanup = threading.Thread(
            target=self._finish_gnss_shutdown,
            args=(self, monitor, worker, generation),
            kwargs={"result": result},
            name="gnss-shutdown", daemon=True)
        self._gnss_cleanup_thread = cleanup
        cleanup.start()
        cleanup.join(timeout=0.25)
        if cleanup.is_alive() or not result:
            self._runtime_shutdown_error = "GNSS 串口关闭尚未完成"
            return False
        ok, error = result[0]
        self._runtime_shutdown_error = None if ok else error
        return ok

    @Slot()
    def _poll_gnss(self):
        """每 1s 读一次真实串口 GNSS fix，刷新状态面板与天空图。

        无串口/无 fix 时 pos.source=="none"、坐标全 None：状态面板显示“未连接”，
        天空图回到“地面站未设置”空状态，绝不保留旧坐标或编造坐标。
        """
        if self._gnss is None:
            return
        manual_disabled = bool(getattr(self, "_gnss_auto_disabled", False))
        if manual_disabled:
            # 手动断开是即时权威状态；后台 stop 可能仍在等待自动探测线程，
            # 此期间不得再 get_position()，否则旧 fix 会重新发布到 UI/运行时。
            pos = None
            fix_dict = {
                "source": "none", "latitude": None, "longitude": None,
                "altitude_m": None, "satellites": None, "hdop": None,
                "speed_kmh": None, "course_deg": None, "utc_time": None,
                "fix_quality": 0, "timestamp": None,
            }
        else:
            try:
                pos = self._gnss.get_position()
            except Exception:
                return
            fix_dict = {
                "source": pos.source,
                "latitude": pos.lat,
                "longitude": pos.lon,
                "altitude_m": pos.alt,
                "satellites": pos.sats,
                "hdop": pos.hdop,
                "speed_kmh": pos.speed,
                "course_deg": pos.course,
                "utc_time": pos.utc_time,
                "fix_quality": 0,
                "timestamp": pos.timestamp,
            }
        # 状态面板 GPS 组（real 绿 / none 灰）
        try:
            self.status_panel.update_gnss(fix_dict)
        except Exception:
            pass
        # 底部状态栏 GNSS 标签：三态文案（同一串口数据源，不走 worker 双写）。
        # is_connected 是 @property（gnss_monitor.py:488）：旧写法加成 () 会对
        # bool 调用抛 TypeError，被这里吞掉后**永远**显示「GNSS: 未连接」，
        # 哪怕串口真的开着、状态面板已有有效经纬度（2026-11-22 真机截图实证）。
        if manual_disabled:
            connected = False
        else:
            try:
                connected = bool(self._gnss.is_connected)
            except Exception:
                connected = False
        if not connected and not self._gnss_auto_disabled:
            started = bool(getattr(self._gnss, "started", False))
            thread = self._gnss_auto_thread
            retry = self._gnss_retry_timer
            if (started and os.environ.get("MBDSDR_OFFLINE") != "1"
                    and (thread is None or not thread.is_alive())
                    and (retry is None or not retry.isActive())):
                self._auto_connect_gnss_async()
        try:
            if not connected:
                _gnss_txt, _gnss_tip = self._gnss_reconnect_status()
                self.status_gps.setText(_gnss_txt)
                self.status_gps.setToolTip(f"GNSS 状态：{_gnss_tip}")
            else:
                self.status_gps.setToolTip("真实 GNSS 接收机的实时定位数据（非模拟）")
                sats = pos.sats if isinstance(pos.sats, int) and pos.sats >= 0 else 0
                if pos.lat is not None and pos.lon is not None:
                    ns = "N" if float(pos.lat) >= 0 else "S"
                    ew = "E" if float(pos.lon) >= 0 else "W"
                    hdop_s = (f" HDOP={float(pos.hdop):.1f}"
                              if isinstance(pos.hdop, (int, float)) else "")
                    self.status_gps.setText(
                        f"GNSS: {abs(float(pos.lat)):.4f}°{ns} "
                        f"{abs(float(pos.lon)):.4f}°{ew} {sats}星{hdop_s}")
                else:
                    self.status_gps.setText(f"GNSS: 搜索中/{sats} 星")
        except Exception:
            pass
        # 天空图观测站坐标与数据来源角标。
        # 优先级：配置站址（静态事实）> GNSS 实时 fix。
        # 此前无条件 `set_gnss_position(fix_dict)`：GNSS 一旦没有 fix（室内、
        # 刚插上还在搜星、或根本没插模块），就会把用户**已配置好**的经纬度
        # 一并清成 None，天空图永远停在"地面站未设置"——手动填过地点的人拔掉
        # GPS 就"不知道自己在哪"是错的语言。GNSS 丢 fix 只该收回 GNSS 自己
        # 写进去的坐标。
        try:
            has_fix = (not manual_disabled and pos is not None
                       and pos.source == "real" and pos.lat is not None
                       and pos.lon is not None)
            # 「用户显式选的位置」都算静态事实：手填(config)、地点搜索(place)、
            # 地图点选(manual)。GNSS 丢 fix 只能收回它自己写的坐标，
            # 不能把用户选的城市一起清掉（以前只认 config，地点面板选完
            # 一秒就被 GNSS 轮询打回未定位）。
            static_site = self._observer_source in ("config", "place", "manual")
            # 示例站（"preview"）是模拟占位，不是用户显式选的静态事实。
            # 真 GNSS 拿到 fix 时必须顶掉它，否则天空图用真实坐标、
            # 底栏/信息卡还停在 45N/120E —— 同一屏出现两个站址
            # （2026-11-10 真机截图实证）。
            preview_site = (self._observer_source == "preview"
                            and not static_site)
            if has_fix:
                # 站址优先级是「用户配置站址（静态事实）> GNSS 实时 fix」：
                # 有配置站址时不许把 sky_view 覆盖成 GNSS 坐标，否则主窗与
                # 天空各说一套，起录时被判定「坐标冲突」→ 观测档案 site=none，
                # 回放直接拒绝（2026-11-22 真机 7s 录制复现）。GNSS 面板自己
                # 仍照常显示接收机定位；示例站则允许被真 fix 顶掉。
                if not static_site or preview_site:
                    self.sky_view.set_gnss_position(fix_dict)
                if not static_site:
                    self._observer_source = "gnss"
                # 只在"还没设过站"或"还在看示例站"时写真 GNSS；
                # 不落盘（_apply_observer_location 只推内存面板）。
                if ((self._observer_lat is None and self._observer_lon is None)
                        or preview_site):
                    self._observer_lat = float(pos.lat)
                    self._observer_lon = float(pos.lon)
                    self._observer_from_gnss = True
                    self._apply_observer_location()
            elif not static_site:
                self.sky_view.set_gnss_position(fix_dict)
                observer_from_gnss = (self._observer_from_gnss
                                      or self._observer_source == "gnss")
                self._observer_source = None
                if observer_from_gnss:
                    self._observer_lat = None
                    self._observer_lon = None
                    self._observer_alt_m = None
                    self._observer_from_gnss = False
                    self._apply_observer_location()
        except Exception:
            pass
        # 真实 GNSS 卫星天空图：各星座可见卫星位置/信噪比 + GSA 定位卫星标记
        # （1s 轮询即 GSV 典型刷新率；无数据时天空图自行显示“GNSS 未连接”）
        try:
            if manual_disabled:
                self.sky_view.update_gnss_satellites([], None)
                cp = getattr(self, "constellation_panel", None)
                if cp is not None and hasattr(cp, "update_gnss"):
                    cp.update_gnss([], None, False)
            else:
                gsv_frames = self._gnss.get_gsv_frames()
                gsa_frame = self._gnss.get_gsa()
                # 同一帧 GSV/GSA 也发布给 AI 粗指向工具（10s 内有效，过期不读）。
                try:
                    from mbdsdr_ai.runtime_sources import get_runtime_sources
                    get_runtime_sources().record_gsv(gsv_frames, gsa_frame)
                except Exception:
                    pass
                self.sky_view.update_gnss_satellites(gsv_frames, gsa_frame)
                # 星座图页以 GNSS 为主视图：同一份 GSV/GSA 真值直接喂过去，
                # 不再只靠 SDR 的 I/Q 画散点（SDR 全向天线收不到卫星）。
                cp = getattr(self, "constellation_panel", None)
                if cp is not None and hasattr(cp, "update_gnss"):
                    # 串口侧「为什么没有数据」：口开着却收不到 NMEA 时，星座图
                    # 不该只说「未连接」（用户会去拔一根插着的线）。
                    reader = getattr(self._gnss, "_reader", None)
                    port_error = str(
                        getattr(reader, "last_error", "") or "").strip()
                    cp.update_gnss(gsv_frames, gsa_frame,
                                   bool(self._gnss.is_connected),
                                   port_error=port_error)
        except Exception:
            pass

    def _on_sky_object_clicked(self, obj):
        """天空对象点击处理：显示详情，可选跟踪，并调用 MCP 工具调谐频率。

        诚实口径：只有真实后端 set_frequency 成功才写频率标签/控制面板，
        才说“已调谐”；无设备或下发失败必须明说“未调谐”并给下一步。
        """
        if obj.obj_type == "satellite":
            # 切换天线指向该卫星（纯界面指向，不代表已开始跟踪或已调谐）
            antenna = AntennaPointing(
                azimuth_deg=obj.azimuth_deg,
                elevation_deg=obj.elevation_deg,
                beamwidth_deg=30,
                gain_dbi=5.0,
                is_tracking=True,
                target_name=obj.name,
            )
            self.sky_view.set_antenna(antenna)

            tuned = False
            reason = ""
            freq_hz = obj.frequency_hz
            if freq_hz is not None and freq_hz > 0:
                backend = self._active_sdr_backend
                if backend is None:
                    reason = "未连接 SDR 设备"
                else:
                    try:
                        ok = backend.set_frequency(float(freq_hz))
                    except Exception as e:
                        reason = f"{type(e).__name__}: {e}"
                    else:
                        if ok is False:
                            # 后端用返回值报越界/驱动拒绝：不能置 tuned 刷标签。
                            reason = (self._hw_failure_detail()
                                      or "设备返回失败（无更多说明）")
                        else:
                            tuned = True
            else:
                reason = "该卫星没有配置下行频率"

            if tuned:
                # 此处直调后补记：本入口要把「方位角 + 未调谐原因（未连接 /
                # 无下行频率 / 下发失败）+ 下一步」拼成一句最终状态，三类原因
                # 由它自己分流，不适合套收口那句通用失败文案。收口的异常原文
                # 已在状态栏按 `<类型>: <原文>` 透传（`_report_hw_failure`，
                # 由用例钉住），所以这不是「收口丢原文」的例外。
                self._note_record_center_change(float(freq_hz))
                freq_mhz = float(freq_hz) / 1e6
                self.freq_label.setText(f"{freq_mhz:.1f} MHz")
                self.status_freq.setText(f"频率: {freq_mhz:.1f} MHz")

                # 调用 MCP 工具设置频率（频谱-天空联动，异步旁路）
                if self._worker:
                    try:
                        self._worker.request_tool.emit(
                            "sdr_set_frequency",
                            {"frequency_hz": int(freq_hz)})
                    except Exception:
                        pass

                # 控制面板的频率显示：只有真实成功后才回填。
                # 正确入口是 set_frequency_hz（专用恢复 setter）。
                if hasattr(self, 'control_panel'):
                    try:
                        self.control_panel.set_frequency_hz(
                            float(freq_hz))
                    except Exception:
                        pass

                # VFO 收听频率跟随 → DDC 重算 offset
                self._vfo_center_hz = float(freq_hz)
                self._backend_center_hz = float(freq_hz)
                self._update_main_vfo_offset()
                self.statusBar().showMessage(
                    f"已指向 {obj.name} (AZ {obj.azimuth_deg:.1f}°, "
                    f"EL {obj.elevation_deg:.1f}°) · "
                    f"已调谐到 {freq_mhz:.3f} MHz",
                    MSG_NORMAL,
                )
            else:
                next_step = (
                    "下一步：连接 SDR 后重新点此卫星。"
                    if freq_hz is not None and freq_hz > 0
                    else "下一步：可在「AI」面板询问该卫星的下行频率。")
                self.statusBar().showMessage(
                    f"已指向 {obj.name} (AZ {obj.azimuth_deg:.1f}°, "
                    f"EL {obj.elevation_deg:.1f}°) · "
                    f"未调谐频率：{reason}。{next_step}",
                    MSG_IMPORTANT,
                )
        elif obj.obj_type == "interferer":
            self.statusBar().showMessage(
                f"干扰源 {obj.name}: AZ {obj.azimuth_deg:.1f}°, EL {obj.elevation_deg:.1f}°, "
                f"信号 {obj.signal_strength_db:.1f} dB",
                MSG_NORMAL,
            )

    def _release_runtime_resources(self) -> bool:
        """关闭窗口时回收本实例的全部运行期资源（定时器 / 全局钩子 / 全局单例引用）。

        五件事，缺一件就会留下"关了还在跑/还被引用"的残留：

        1. 停掉所有窗口级 QTimer。QTimer 不随 close() 停——只有 C++ 对象销毁才停。
           关窗不销毁对象（无 WA_DeleteOnClose）时，_frame_timer / _utc_timer
           等会继续按周期回调本窗口，白烧事件循环；
           跨文件测试里每构造一个 MainWindow 就多一组常驻定时器。
        2. 摘掉应用级事件过滤器（__init__ 里 app.installEventFilter(self) 装的
           Ctrl+C 焦点感知）。QApplication 的过滤链不随窗口关闭而清理，
           已关窗口会永久留在链上，之后每个事件都要过一遍它。
        3. 断开全局触屏单例信号。touch_manager 是进程级单例，不 disconnect 的话
           模式一切换就会调用已关窗口的 _on_touch_mode_changed（该槽里还有
           app.setStyleSheet 全量重抛光，见 _apply_touch_stylesheet 的说明）。
        4. 释放全局动作总线执行器（ui_actions / sky_actions 进程级单例）。
        5. 摘除面板全局注册表挂载（PanelRegistry 进程级单例的强引用表）。

        全部 RuntimeError 兜底：C++ 侧已销毁时不再重复清理。
        """
        # 回放读盘 worker 是 daemon 线程：窗口销毁前先叫停，避免它继续读大文件。
        self._auto_enum_attempt += 1
        self._auto_enum_pending = False
        self._stop_sdr_auto_reconnect()
        self._clear_sdr_recovery_target()
        self._gnss_auto_generation += 1
        self._gnss_auto_disabled = True
        if self._gnss_retry_timer is not None:
            try:
                self._gnss_retry_timer.stop()
            except RuntimeError:
                pass
        shutdown_errors = []
        try:
            if not self._shutdown_gnss_bounded():
                shutdown_errors.append(
                    self._runtime_shutdown_error or "GNSS 关闭未完成")
        except Exception as exc:  # noqa: BLE001 - 关窗收尾必须继续
            shutdown_errors.append(f"GNSS 关闭请求失败: {exc}")
            logger.warning("关闭窗口时停止 GNSS 失败: %s: %s",
                           type(exc).__name__, exc)
        if (getattr(self, "_replay_load_thread", None) is not None
                and self._replay_load_thread.is_alive()):
            self._replay_load_cancel.set()
        for attr in ("_frame_timer", "_utc_timer",
                     "_gnss_timer", "_iq_poll_timer", "_record_timer",
                     "_replay_timer"):
            t = getattr(self, attr, None)
            if t is None:
                continue
            try:
                t.stop()
            except RuntimeError:
                pass
        # 面板自备的定时器（status_panel 的 UTC 钟、device_panel 的 2s 热插拔
        # 枚举、rf_sky_view / spectrum 的重绘钟…）同样是本窗口的子对象，关窗后
        # 一样会继续跑——热插拔那条还会周期性去枚举真实 USB 硬件。一并停掉。
        try:
            for t in self.findChildren(QTimer):
                try:
                    t.stop()
                except RuntimeError:
                    pass
        except RuntimeError:
            pass
        # QStatusBar 的 showMessage(text, timeout) 会挂一个 C++ 内部的自动清消息
        # 定时器（parent 是 QStatusBar，findChildren(QTimer) 能扫到）。关窗后它
        # 照跑，clearMessage() 即停；顺带也让状态栏不再挂着过期提示。
        try:
            sb = self.statusBar()
            if sb is not None:
                sb.clearMessage()
        except RuntimeError:
            pass
        try:
            _app = QApplication.instance()
            if _app is not None:
                _app.removeEventFilter(self)
        except RuntimeError:
            pass
        if getattr(self, "_touch_mode_bound", False):
            self._touch_mode_bound = False
            try:
                touch_manager().touch_mode_changed.disconnect(
                    self._on_touch_mode_changed)
            except (RuntimeError, TypeError):
                pass
        # 4. 释放全局动作总线执行器。ui_actions / sky_actions 是进程级单例，
        #    __init__ 把本窗口绑定方法赋给 bus.executor；不释放则单例永久强引用
        #    本窗口——窗口连同三十余个子弹出件全部不可回收，长跑回归里窗口
        #    逐个堆积，setStyleSheet 每次全量重抛光所有存活控件（二次方挂死）。
        #    executor=None 是总线原生诚实空态（enqueue/drain 报 UNAVAILABLE）。
        for attr in ("_ui_bus", "_sky_bus"):
            bus = getattr(self, attr, None)
            if bus is None:
                continue
            try:
                if getattr(getattr(bus, "executor", None), "__self__",
                           None) is self:
                    bus.executor = None
            except Exception:  # noqa: BLE001
                pass
        # 5. 摘除面板全局注册表挂载。单例 _widgets 强引用表握着本窗口十块
        #    面板（attach_widget 注释说"不拥有生命周期"，强引用表即拥有）；
        #    不摘则旧窗整棵子树连同 30 余个 Qt 弹件不可回收。条件摘除保证
        #    新窗已接管的同 id 挂载不被旧窗关窗误摘。
        try:
            reg = registry()
            for pid, wgt in getattr(self, "_panel_attachments", ()):
                reg.detach_widget(pid, wgt)
        except Exception:  # noqa: BLE001
            pass
        # 6. 等所有 daemon 后台线程退出。Task 158 实证：绑定方法 / 闭包捕获 self
        #    的 threading.Thread 会成为 MainWindow 最后一个 Python 持有者——
        #    线程析构时若窗口已无其他引用，会在 worker 线程上下文销毁
        #    QMainWindow（C++ 对象）→ Windows 堆损坏（0xC0000374）。
        #    这里统一 join，主线程主动等线程结束，杜绝"线程是最后持有者"。
        #    每个线程的 timeout 设为它预期最长阻塞时间 + 余量；超过则放弃等待
        #    （daemon=True 会在进程退出时被强制终止，不会造成僵尸进程）。
        for _attr, _to in (
                ("_auto_enum_thread", 5.0),       # enumerate + connect ≈ 2s + 余量
                # GNSS worker/cleanup 由 _shutdown_gnss_bounded 独立托管；
                # GUI 只探测，不再同步等待 16 秒。
                ("_gnss_auto_thread", 0.0),
                ("_gnss_cleanup_thread", 0.0),
                ("_tx_thread", 3.0),
                ("_replay_load_thread", 10.0),    # 大文件读盘
                ("_tle_update_thread", 5.0),      # 网络拉取
                ("_time_info_thread", 2.0),
        ):
            _th = getattr(self, _attr, None)
            if _th is not None and _th.is_alive():
                try:
                    _th.join(timeout=_to)
                    if _th.is_alive():
                        shutdown_errors.append(f"{_attr} did not stop before timeout")
                except Exception as exc:  # noqa: BLE001 - 关窗收尾不许因 join 异常中断
                    shutdown_errors.append(f"{_attr} join failed: {exc}")
        # 7. 面板级后台线程：NewSpacetimePanel 有 _refresh_thread（闭包捕获 self），
        #    没有 self 属性持有——通过 findChildren 按类名匹配调 shutdown()。
        try:
            for _w in self.findChildren(QWidget):
                if _w.__class__.__name__ == "NewSpacetimePanel":
                    try:
                        _w.shutdown()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception:  # noqa: BLE001
            pass
        if shutdown_errors:
            self._runtime_shutdown_error = "; ".join(shutdown_errors)
            logger.warning("关闭窗口时仍有运行期资源未结束: %s",
                           self._runtime_shutdown_error)
            return False
        self._runtime_shutdown_error = None
        return True

    def closeEvent(self, event):
        # 先收自由浮层：它们不是布局子控件，晚收会在窗口析构时撞上
        # 已删除的 C++ layout。
        try:
            # 关窗时收起浮层但**不清列表**：下次启动应恢复用户摆过的窗口。
            self._return_all_panes(persist=False)
        except Exception:
            pass
        cap = getattr(self, "_cap_panel", None)
        if cap is not None:
            try:
                cap.hide()
            except RuntimeError:
                pass
        """关闭时断开连接并保存配置。"""
        # 常驻在线：空闲时缩到系统托盘让 SDR/GNSS 继续跑；发射/录音/主动退出走原收尾。
        _hide_tray = getattr(self, "_maybe_hide_to_tray_for_close", None)
        if callable(_hide_tray) and _hide_tray():
            event.ignore()
            return
        # 发射中关窗必须先确认：窗口一关就断波，误触即中止别人的通联。
        if self._tx_session is not None \
                and not self._confirm_stop_tx("退出程序"):
            event.ignore()
            return
        # 录音中关窗必须先确认：不告知保存路径就停录、关窗，用户会以为录音丢了。
        if getattr(self, "_recording", False):
            if not self._confirm_stop_recording_for_close():
                event.ignore()
                return
            try:
                self._apply_recording(False)
            except Exception as exc:
                QMessageBox.warning(
                    self, "录音保存失败",
                    f"停止录音时出错：{exc}。"
                    "可能原因：磁盘已满、录音目录无写权限或文件被占用。"
                    "下一步：先不要关闭窗口，检查磁盘与目录后点「停止录音」重试。")
                event.ignore()
                return
        if getattr(self, "_sat_reception", None) is not None \
                and self._sat_reception.active:
            self._stop_satellite_reception("app_close")
        # 跟踪中关窗：先把调谐/模式恢复成跟踪前的值，再落盘配置。
        # 否则下面的 settings.flush()/_save_gui_config() 会把当前多普勒频点
        # 当成「上次使用频率」写进设置，下次启动回不到用户原调谐。
        # 跟踪停止本身不丢数据（只停定时器/云台并把调谐回写），
        # 因此这里修复保存顺序而不是加二次确认。
        try:
            self._stop_satellite_tracking()
        except Exception as exc:  # noqa: BLE001 - 关窗收尾不能因停跟踪失败而中断
            logger.warning("关窗前停止卫星跟踪失败: %s: %s",
                           type(exc).__name__, exc)
        # 所有可取消确认均已通过，此后才真正停止独立网关；停止失败仍可
        # 中止关闭，且不会出现“用户取消退出但网关已被关掉”。
        if not self._stop_device_gateway_for_close():
            event.ignore()
            return
        # connect worker 仍卡在驱动 open/初始化时，不能 disconnect 或 accept：
        # 关闭窗口不等于线程退出，迟到成功句柄的清理也无法在窗内保证。
        worker_alive = getattr(self, "_connect_worker_alive", None)
        connect_in_flight = bool(getattr(self, "_connect_in_flight", False))
        if connect_in_flight or (callable(worker_alive) and worker_alive()):
            QMessageBox.warning(
                self, "设备连接仍在收尾",
                "后台连接尚未结束，主窗口暂未关闭。\n"
                "请等待本次连接返回或线程退出后再退出；不要重复点击连接。")
            event.ignore()
            return
        # 先停掉远程控制 / Web 服务（daemon 线程，避免端口残留）
        try:
            sp = getattr(self, "service_settings_panel", None)
            if sp is not None and hasattr(sp, "shutdown_all"):
                sp.shutdown_all()
        except Exception:
            pass
        # 窗口几何 + 右侧坞布局落 QSettings（下次启动原样恢复）
        try:
            self._save_window_state()
        except Exception:
            pass
        # 运行参数（频率/增益/模式/带宽/采样率/呼号/AGC/主题）立即落盘，退出不丢
        try:
            self.settings.flush()
        except Exception:
            pass
        try:
            self._save_gui_config()
        except Exception:
            pass
        try:
            self._disconnect()
        except Exception:
            pass
        # 当前活动后端可能在 teardown 中首次关闭失败；退出前再重试一次。
        # 仍未知则必须留在主窗：一旦 accept，用户就失去窗内“再次断开”的
        # 重试入口，而设备/租约可能仍被本进程持有。
        if getattr(self, "_sdr_disconnect_unknown", None):
            try:
                self._retry_sdr_disconnects()
            except Exception as exc:  # noqa: BLE001 - 下面按仍未知 fail-closed
                logger.error("退出前重试 SDR 关闭失败: %s: %s",
                             type(exc).__name__, exc)
        if getattr(self, "_sdr_disconnect_unknown", None):
            QMessageBox.warning(
                self, "SDR 尚未释放",
                "SDR 后端关闭结果未知，设备可能仍被占用，主窗口暂未关闭。\n"
                "请检查设备连接后再次点击「断开」，确认释放成功再退出。")
            event.ignore()
            return
        # 关闭即回收：断连路径抛异常也要跑到（上面已吞），否则定时器/全局钩子残留。
        # 硬件/线程未在限时内结束时拒绝 accept，绝不让“关窗成功”掩盖泄漏。
        if not self._release_runtime_resources():
            QMessageBox.warning(
                self, "关闭尚未完成",
                "GNSS 串口或后台线程仍在停止中，窗口暂未关闭。\n"
                f"原因：{self._runtime_shutdown_error or '未知'}\n"
                "请稍后重试关闭；若持续失败，请检查设备占用后重试。")
            event.ignore()
            return
        # 星象仪独立天空窗是**无父顶层窗**：主窗口关掉后它若还显示着，
        # quitOnLastWindowClosed 就永远等不到"最后一个窗口"（进程赖着不走）。
        # 放在确认/收尾之后：前面任何一条 event.ignore() 返回都还没真退出。
        pwin = getattr(self, "_planetarium_window", None)
        if pwin is not None:
            try:
                pwin.hide()
            except RuntimeError:
                pass
        event.accept()

    def _confirm_stop_recording_for_close(self) -> bool:
        """录音中关窗确认；返回 True 表示用户选择保存并退出。"""
        path = getattr(self, "_record_file_path", "") or "（文件名尚未生成）"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("正在录音")
        box.setText(
            "正在录音。关闭窗口会停止录音并保存到：\n"
            f"{path}\n\n要停止并保存后退出吗？")
        box.setStandardButtons(QMessageBox.Save | QMessageBox.Cancel)
        box.button(QMessageBox.Save).setText("保存录音并退出")
        box.button(QMessageBox.Cancel).setText("取消（继续录音）")
        box.setDefaultButton(QMessageBox.Cancel)
        return (QMessageBox.StandardButton(box.exec())
                == QMessageBox.StandardButton.Save)

    def _read_ntrip_from_disk(self) -> Optional[dict]:
        """读取 gui_config.json 里的 ntrip 段（不存在/损坏返回 None）。
        仅用于「对话框未打开」时保存配置不丢旧值；绝不打印密码。"""
        import json
        cfg_file = os.path.expanduser("~/.mbdsdr/gui_config.json")
        try:
            if os.path.exists(cfg_file):
                with open(cfg_file, "r") as f:
                    cfg = json.load(f)
                seg = cfg.get("ntrip")
                if isinstance(seg, dict):
                    return seg
        except Exception:
            pass
        return None

    def _window_state_for_save(self) -> dict:
        """保存普通窗口几何、屏幕身份、相对坐标、DPR 与最大/全屏标记。"""
        scr = self._current_window_screen()
        if scr is None:
            return {
                "x": self.x(), "y": self.y(),
                "width": self.width(), "height": self.height(),
                "maximized": self.isMaximized(),
                "fullscreen": self.isFullScreen(),
            }
        state = make_window_state(
            self.x(), self.y(), self.width(), self.height(),
            screen=self._screen_snapshot(scr),
            maximized=self.isMaximized(), fullscreen=self.isFullScreen())
        # 显式再写一次实时标记：关闭过程中 Qt 可能已发出状态变化，
        # 落盘值必须以保存这一刻的实际查询为准。
        state.update({"maximized": self.isMaximized(),
                      "fullscreen": self.isFullScreen()})
        return state

    def _save_gui_config(self):
        """保存 GUI 配置到 ~/.mbdsdr/gui_config.json。

        诚实红线：只落真实状态。取不到的字段直接不写键，
        绝不用演示值（tokens().AI["demo_freq_mhz"] 等）冒充真实频率/音量。
        """
        import json
        config_dir = os.path.expanduser("~/.mbdsdr")
        config_file = os.path.join(config_dir, "gui_config.json")
        if getattr(self, "_gui_config_corrupt", False) and \
                not getattr(self, "_gui_config_corrupt_backup", None):
            # 原文件损坏且备份失败：宁可本次不保存，也不能覆盖掉唯一证据
            logger.warning("配置损坏且备份失败，跳过本次保存以免覆盖原文件")
            return
        try:
            os.makedirs(config_dir, exist_ok=True)
            config = {
                "window": self._window_state_for_save(),
                "observer_lat": self._observer_lat,
                "observer_lon": self._observer_lon,
            }
            # theme / gnss_port / gnss_baudrate 的权威源是 settings
            # （desktop_settings.json），此处不再写——双写会让读写不对称
            # （改了重启读到旧值）。旧 gui_config 里的残留值由 _load_gui_config
            # 一次性迁移进 settings 并回写。
            # current_freq_mhz / current_mode / volume / show_waterfall 的权威源
            # 是 settings（desktop_settings.json），此处不再写——双写会让读写
            # 不对称（gui_config 100ms 后恢复会覆盖 settings 值，改了重启回退）。
            # 旧残留值由 _load_gui_config 一次性迁移进 settings 并回写。
            # NTRIP 配置：对话框已打开则取当前表单值；否则保留磁盘上的旧值。
            # 密码本地明文保存（不打印日志），未配置时写空串。
            ntrip_dlg = getattr(self, "_ntrip_dialog", None)
            if ntrip_dlg is not None:
                try:
                    config["ntrip"] = ntrip_dlg.get_config()
                except Exception as e:  # noqa: BLE001
                    logger.warning("读取 NTRIP 表单配置失败，本段不落盘: %s", e)
            else:
                # 对话框未打开：尽量保留已存在的 ntrip 段，避免 _load 后丢配置
                old = self._read_ntrip_from_disk()
                config["ntrip"] = old or {
                    "host": "", "port": 2101,
                    "mountpoint": "", "username": "", "password": "",
                }
            # 原子写：先写临时文件再 rename，进程被杀也不会留下半截 JSON
            tmp_path = config_file + ".tmp"
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass
            os.replace(tmp_path, config_file)
            # 站址镜像：agent / controller / MCP 读的是 ~/.mbdsdr/config.json。
            # 只由这里单向下发（用户权威位置），别处只读；GNSS 实时 fix 不落盘，
            # 所以也不会被镜像成"旧位置冒充当前"。
            try:
                if self._observer_lat is not None \
                        and self._observer_lon is not None:
                    write_config_site(self._observer_lat, self._observer_lon)
                else:
                    clear_config_site()
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            logger.warning("保存 GUI 配置失败: %s", e)

    def _backup_corrupt_gui_config(self, config_file: str, why: str) -> str | None:
        """把损坏的 gui_config.json 改名保留，返回备份路径（失败返回 None）。

        绝不静默用默认值覆盖用户原文件：先留证据，再允许后续写入。
        """
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = f"{config_file}.corrupt-{stamp}"
        # 先进入损坏态再尝试改名：改名失败时也要让 _save_gui_config 拒绝写入，
        # 否则下一次保存会用默认值把唯一证据覆盖掉。
        self._gui_config_corrupt = True
        try:
            os.replace(config_file, backup)
        except Exception as e:  # noqa: BLE001
            logger.warning("备份损坏配置失败: %s", e)
            self._gui_config_corrupt_backup = None
            return None
        self._gui_config_corrupt_backup = backup
        logger.warning("gui_config.json 损坏（%s），已备份到 %s", why, backup)
        try:
            self._show_persistence_error_status(
                f"配置文件损坏（{why}），已备份为 {os.path.basename(backup)}；"
                "本次按默认值启动，原文件未删除。", MSG_IMPORTANT)
        except Exception:
            pass
        return backup

    def _load_gui_config(self):
        """从 ~/.mbdsdr/gui_config.json 加载 GUI 配置。"""
        import json
        config_file = os.path.expanduser("~/.mbdsdr/gui_config.json")
        if not os.path.exists(config_file):
            return
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)
        except Exception as e:  # noqa: BLE001
            # 解析失败不得继续走默认值再把原文件覆盖成默认值
            self._backup_corrupt_gui_config(config_file, f"JSON 解析失败: {e}")
            return
        if not isinstance(config, dict):
            self._backup_corrupt_gui_config(config_file, "顶层不是 JSON 对象")
            return
        try:
            # 恢复窗口大小和位置
            win = config.get("window", {})
            if win.get("fullscreen", False):
                self.showFullScreen()
            elif win.get("maximized", False):
                self.showMaximized()
            else:
                w = win.get("width", 1400)
                h = win.get("height", 900)
                x = win.get("x", 100)
                y = win.get("y", 100)
                # B2/P2-04：外接屏拔掉、换小屏或 DPI 变化后，按屏幕身份、
                # 相对坐标与 DPR 解析；旧配置没有这些字段时走交集迁移。
                x, y, w, h = self._sanitize_window_pos(x, y, w, h, state=win)
                self.resize(w, h)
                self.move(x, y)
            # 恢复观测站坐标：缺失时默认 None（未配置），不再回退到示例城市硬编码坐标。
            # 解析口径只走 station_sync（键名/非数值/越界校验一处定），不在这里
            # 自己 config.get——否则与 ADS-B/镜像读口各有一套「什么算合法站址」。
            _site = gui_site_from(config)
            self._observer_lat = _site["lat"] if _site else None
            self._observer_lon = _site["lon"] if _site else None
            # 旧版本迁移：GUI 没有坐标、但镜像里有（agent/controller 时代配过）
            # → 搬进 GUI。方向只有「镜像 → GUI」这一次，反方向永远由
            # _save_gui_config 单向下发，避免两边互相覆盖。
            if self._observer_lat is None or self._observer_lon is None:
                try:
                    mirrored = read_config_site()
                except Exception:  # noqa: BLE001
                    mirrored = None
                if mirrored is not None:
                    self._observer_lat = mirrored["lat"]
                    self._observer_lon = mirrored["lon"]
            # 落盘坐标 = 用户静态配置，GNSS 丢 fix 不许清（见 _poll_gnss）
            self._observer_source = (
                "config" if self._observer_lat is not None
                and self._observer_lon is not None else None)
            # 恢复 GNSS 串口配置（port="" 留空 → 连接时 auto_detect）。
            # 权威源是 settings；gui_config 里的 gnss_* 是旧双写残留，仅在
            # settings 仍为默认时一次性迁移并回写（读旧键→迁→回写，幂等）。
            try:
                s_port = str(self.settings.get("gnss_port", "") or "")
                s_baud = int(self.settings.get("gnss_baudrate", 9600))
                legacy_port = config.get("gnss_port", "")
                legacy_baud = config.get("gnss_baudrate", None)
                if not s_port and legacy_port:
                    s_port = str(legacy_port)
                    self.settings.set("gnss_port", s_port)
                if legacy_baud is not None and s_baud == 9600 \
                        and int(legacy_baud) != 9600:
                    s_baud = int(legacy_baud)
                    self.settings.set("gnss_baudrate", s_baud)
                self._gnss_port = s_port
                self._gnss_baudrate = s_baud
            except Exception:
                pass
            # 坐标就位后同步 SatelliteTracker 与天空图空状态/角标
            self._apply_observer_location()
            # 恢复主题：权威源是 settings；gui_config 旧 theme 仅在 settings
            # 仍为默认时迁移（避免双写导致改了重启回退）。
            theme = str(self.settings.get("theme", DEFAULT_THEME) or DEFAULT_THEME)
            legacy_theme = config.get("theme", "")
            if theme == DEFAULT_THEME and legacy_theme and legacy_theme != DEFAULT_THEME:
                theme = legacy_theme
                self.settings.set("theme", theme)
            if theme != self._current_theme:
                self._apply_theme(theme)
            # 频率/模式/音量/瀑布：权威源是 settings。gui_config 里的
            # current_freq_mhz（注意单位 MHz）/current_mode/volume/show_waterfall
            # 是旧双写残留，仅在 settings 仍为默认时一次性迁移并回写
            # （读旧键→迁→回写，幂等）。取舍：用"settings 值==默认值"作为
            # "用户未设置过"的代理；用户恰好设成默认值时旧值会覆盖一次，
            # 一次性迁移后即以 settings 为准。
            try:
                if "current_freq_mhz" in config and \
                        abs(float(self.settings.get("frequency_hz", 0.0)) - 98_000_000.0) < 1.0:
                    self.settings.set("frequency_hz",
                                      float(config["current_freq_mhz"]) * 1e6)
                if "current_mode" in config and \
                        str(self.settings.get("demod_mode", "FM")) == "FM":
                    self.settings.set("demod_mode", str(config["current_mode"]))
                if "volume" in config and \
                        int(self.settings.get("volume", 48)) == 48:
                    # gui_config 旧 volume 是 0–63 硬件量纲 → 换算成 0–100 人类量纲。
                    try:
                        v63 = int(config["volume"])
                    except (TypeError, ValueError):
                        v63 = 48
                    self.settings.set("volume", volume_hw_to_pct(v63))
                if "show_waterfall" in config and \
                        bool(self.settings.get("show_waterfall", True)) is True:
                    self.settings.set("show_waterfall",
                                      bool(config["show_waterfall"]))
            except Exception as e:  # noqa: BLE001
                logger.warning("旧配置键迁移失败（已忽略，不影响启动）: %s", e)
            # 按 settings 单源恢复（迁移可能刚刚回写新值，在此一并生效）。
            # 走专用恢复 setter（blockSignals，不触发后端下发）。
            cp = getattr(self, "control_panel", None)
            if cp is not None:
                try:
                    cp.set_frequency_hz(float(self.settings.get("frequency_hz", 98e6)))
                except Exception as e:  # noqa: BLE001
                    logger.warning("恢复频率失败（值非法，已忽略）: %s", e)
                try:
                    cp.set_mode(str(self.settings.get("demod_mode", "FM")))
                except Exception as e:  # noqa: BLE001
                    logger.warning("恢复解调模式失败（值非法，已忽略）: %s", e)
                try:
                    cp.set_volume(int(self.settings.get("volume", 48)))
                except Exception as e:  # noqa: BLE001
                    logger.warning("恢复音量失败（值非法，已忽略）: %s", e)
            spectrum = getattr(self, "spectrum", None)
            if spectrum is not None:
                st = getattr(spectrum, "_state", None)
                has_wf = bool(getattr(st, "show_waterfall", True)) if st is not None else True
                want_wf = bool(self.settings.get("show_waterfall", True))
                if want_wf != has_wf:
                    try:
                        spectrum.toggle_waterfall()
                    except Exception as e:  # noqa: BLE001
                        logger.warning("恢复瀑布可见性失败: %s", e)
            # NTRIP 配置：对话框已创建则回填；未创建则等 _open_ntrip_dialog 时再读盘。
            ntrip_dlg = getattr(self, "_ntrip_dialog", None)
            if ntrip_dlg is not None:
                try:
                    ntrip_dlg.apply_config(config.get("ntrip"))
                except Exception as e:  # noqa: BLE001
                    logger.warning("回填 NTRIP 配置失败: %s", e)
        except Exception as e:  # noqa: BLE001
            logger.warning("加载 GUI 配置失败: %s", e)

    def _open_radio_cat_dialog(self, *_args) -> None:
        """打开电台 CAT 控制对话框（串口控频/模式/PTT；未连接时不驱动电台）。"""
        try:
            from desktop.radio_cat_dialog import open_radio_cat_dialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from radio_cat_dialog import open_radio_cat_dialog
        open_radio_cat_dialog(self)
        self.statusBar().showMessage(
            "电台 CAT 控制已打开（连接前不会驱动电台）", MSG_NORMAL)

    def _open_audio_record_dialog(self, *_args) -> None:
        """打开声卡输入录音对话框（解调音频 WAV；未接设备/未装 sounddevice 如实报错）。"""
        try:
            from desktop.audio_record_dialog import open_audio_record_dialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from audio_record_dialog import open_audio_record_dialog
        open_audio_record_dialog(self)

    def _open_rigctl_dialog(self, *_args) -> None:
        """打开 Hamlib rigctld 控制对话框（需外部先启动 rigctld）。"""
        try:
            from desktop.rigctl_dialog import open_rigctl_dialog
        except ImportError:  # 裸导入 main_window 的桌面脚本上下文
            from rigctl_dialog import open_rigctl_dialog
        open_rigctl_dialog(self)

    def _autostart_is_enabled(self) -> bool:
        """读取当前用户是否已登记登录自启（只读，失败按未开启）。"""
        try:
            from desktop.autostart import is_enabled
        except ImportError:
            from autostart import is_enabled
        try:
            return bool(is_enabled())
        except Exception:  # noqa: BLE001 - 菜单构建不许因启动项查询失败而崩
            return False

    def _block_for_sdr_disconnect_retry(self) -> bool:
        """有「关闭结果未知」的后端时保持占用，并排程周期重试关闭；返回是否阻塞本次重连。"""
        if not getattr(self, "_sdr_disconnect_unknown", None):
            return False
        self._schedule_sdr_disconnect_retry()
        return True

    def _schedule_sdr_disconnect_retry(self, delay_ms: int = 5000) -> None:
        """排程一次 5s 后重试关闭未知后端；离线模式或已无待重试项时不排。"""
        if os.environ.get("MBDSDR_OFFLINE") == "1":
            return
        if not getattr(self, "_sdr_disconnect_unknown", None):
            return
        timer = getattr(self, "_sdr_disconnect_retry_timer", None)
        if timer is not None and timer.isActive():
            return
        try:
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self._on_sdr_disconnect_retry_timeout)
                self._sdr_disconnect_retry_timer = timer
            timer.start(max(1, int(delay_ms)))
        except RuntimeError:
            pass

    def _on_sdr_disconnect_retry_timeout(self) -> None:
        """周期重试关闭未知后端：确认释放后继续自动恢复；仍失败保持占用并再排程。"""
        if not getattr(self, "_sdr_disconnect_unknown", None):
            return
        pending = len(self._sdr_disconnect_unknown)
        try:
            ok = self._retry_sdr_disconnects()
        except Exception as exc:  # noqa: BLE001 - 重试不许拖垮 GUI 线程
            logger.warning("SDR 关闭重试异常: %s", exc)
            ok = False
        if ok:
            try:
                self.statusBar().showMessage(
                    "SDR 旧后端已确认释放，继续自动恢复连接…", MSG_NORMAL)
            except RuntimeError:
                pass
            self._schedule_sdr_reconnect()
            return
        now = time.monotonic()
        last = getattr(self, "_sdr_disconnect_retry_notice_at", 0.0)
        if now - last >= 30.0:
            self._sdr_disconnect_retry_notice_at = now
            try:
                self.statusBar().showMessage(
                    f"SDR 关闭结果仍未知（{pending} 个旧后端）：保持桌面占用，5 秒后自动重试关闭；"
                    "若持续失败请检查设备/驱动后手动断开重试", MSG_IMPORTANT)
            except RuntimeError:
                pass
        self._schedule_sdr_disconnect_retry()

    def _check_audio_stream_health(self) -> None:
        """收听中声卡流悄然停止（拔耳机/驱动停流）：如实告知并切回静音解调。"""
        player = getattr(self, "_audio_player", None)
        if player is None or getattr(self, "_listen_state", "idle") != "listen":
            return
        try:
            if not getattr(player, "available", False):
                ok = False
            else:
                playing = getattr(player, "is_playing", None)
                if playing is None:
                    return
                ok = bool(playing() if callable(playing) else playing)
        except Exception:  # noqa: BLE001 - 健康检查不许拖垮 1Hz 心跳
            return
        if ok:
            self._audio_stream_dead = False
            return
        if getattr(self, "_audio_stream_dead", False):
            return
        self._audio_stream_dead = True
        try:
            player.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._apply_listen_state("muted")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.statusBar().showMessage(
                "音频输出已中断（声卡流停止）：已切回不收听（解调继续、静音）。"
                "下一步：检查耳机/输出设备是否被拔或声卡被占用，再重新选择「收听」。",
                MSG_IMPORTANT)
        except RuntimeError:
            pass

    def _gnss_reconnect_status(self):
        """未连接时的状态栏文案与提示：重连中带次数/端点 + 上次失败原因。"""
        gnss = getattr(self, "_gnss", None)
        if gnss is not None and getattr(gnss, "reader_available", True) is False:
            return ("GNSS: 未连接（缺少 pyserial）",
                    "缺少串口组件 pyserial，无法读取 GNSS。"
                    "下一步：安装 pyserial 后重启，或改用「手填坐标」设置观测地点。")
        active = ((bool(getattr(gnss, "started", False))
                   or getattr(self, "_gnss_auto_thread", None) is not None
                   or getattr(self, "_gnss_retry_timer", None) is not None)
                  and not getattr(self, "_gnss_auto_disabled", False)
                  and os.environ.get("MBDSDR_OFFLINE") != "1")
        if not active:
            return ("GNSS: 未连接",
                    "未连接 GNSS；可用「工具 › 连接 GNSS...」手动选择串口")
        tries = int(getattr(self, "_gnss_auto_tries", 0) or 0)
        port = str(getattr(gnss, "port", None)
                   or getattr(self, "_gnss_port", "") or "").strip() or "自动识别"
        baud = int(getattr(gnss, "baudrate", None)
                   or getattr(self, "_gnss_baudrate", 0) or 9600)
        detail = str(getattr(self, "_gnss_last_fail_detail", "") or "").strip()
        if tries > 0:
            return (f"GNSS: 重连中…（第 {tries} 次 · {port}@{baud}）",
                    f"上次失败：{detail or '未收到有效 NMEA 数据'}。"
                    "将按退避自动重试；也可在「工具 › 连接 GNSS...」手动指定端口。")
        return ("GNSS: 重连中…",
                f"正在探测 {port}@{baud}；插上模块后会自动连接，"
                "也可在「工具 › 连接 GNSS...」手动指定端口。")

    def _on_pipeline_demod_failed(self, pipeline, reason: str) -> None:
        """单帧解调/写卡失败（worker 已限流）：状态栏给人话 + 下一步，不甩异常类名。"""
        if pipeline is not self._pipeline:
            return
        now = time.monotonic()
        last = getattr(self, "_last_demod_failed_notice_at", 0.0)
        if now - last < 3.0:
            return
        self._last_demod_failed_notice_at = now
        raw = str(reason or "").strip()
        head = raw.split("：", 1)[0].strip() if raw else ""
        if not head:
            head = "解调出现异常（音频可能断续）"
        logger.warning("解调单帧失败（状态栏已提示）：%s", raw)
        try:
            self.statusBar().showMessage(
                f"{head}；下一步：检查声卡是否被占用/USB 是否松动，或降低增益、重选解调模式后重试。",
                MSG_IMPORTANT)
        except RuntimeError:
            pass

    def _on_pipeline_squelch_state(self, pipeline, label: str) -> None:
        """静噪基线标定状态：失败必须可见；从失败恢复时也给一句确认。"""
        if pipeline is not self._pipeline:
            return
        text = str(label or "").strip()
        if not text:
            return
        failed = "失败" in text
        if failed:
            self._squelch_fail_shown = True
            try:
                self.statusBar().showMessage(
                    f"{text}；下一步：先确认接收机有信号/声卡未静音，再切换模式或手动重标静噪基线。",
                    MSG_IMPORTANT)
            except RuntimeError:
                pass
            return
        if getattr(self, "_squelch_fail_shown", False) and "已标定" in text:
            self._squelch_fail_shown = False
            try:
                self.statusBar().showMessage(f"静噪基线已恢复：{text}", MSG_NORMAL)
            except RuntimeError:
                pass

    def _sync_autostart_action(self) -> None:
        """打开工具菜单时按真实登记状态同步勾选（外部改过启动项也不显示旧状态）。"""
        action = getattr(self, "_autostart_action", None)
        if action is None:
            return
        current = self._autostart_is_enabled()
        if action.isChecked() == current:
            return
        action.blockSignals(True)
        try:
            action.setChecked(current)
        finally:
            action.blockSignals(False)

    def _on_toggle_autostart(self, checked: bool) -> None:
        """菜单勾选/取消「开机自动启动」；失败则把勾选回退并给出下一步。"""
        try:
            from desktop.autostart import set_enabled
        except ImportError:
            from autostart import set_enabled
        ok, message = set_enabled(bool(checked))
        if not ok:
            action = getattr(self, "_autostart_action", None)
            if action is not None:
                action.blockSignals(True)
                try:
                    action.setChecked(not bool(checked))
                finally:
                    action.blockSignals(False)
        try:
            self.statusBar().showMessage(
                message, MSG_NORMAL if ok else MSG_IMPORTANT)
        except RuntimeError:
            pass
        if not ok:
            try:
                QMessageBox.warning(self, "开机自动启动", message)
            except RuntimeError:
                pass

    def _maybe_hide_to_tray_for_close(self) -> bool:
        """空闲关窗最小化到托盘，保持 SDR/GNSS 常驻；任何异常都退回真实关闭。"""
        try:
            from tray_support import maybe_hide_to_tray
            return bool(maybe_hide_to_tray(self))
        except Exception as exc:  # noqa: BLE001 - 托盘失败不阻断开窗
            logger.warning("最小化到托盘失败，按正常关闭处理: %s", exc)
            return False

    def _quit_application(self) -> None:
        """File→退出：真正关闭并释放硬件，不能被托盘缩窗拦截。"""
        self._tray_quit_requested = True
        try:
            self.close()
        finally:
            self._tray_quit_requested = False
