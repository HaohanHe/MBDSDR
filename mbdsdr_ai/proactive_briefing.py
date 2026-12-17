# SPDX-License-Identifier: MIT
"""桌面侧主动值守规则引擎（纯 Python，无 Qt / 无设备依赖）。

设计边界（与移动端 mobile/lib/services/proactive_agent.dart 同源规则）：
* 只读状态 → 结构化建议；不自行连接设备、不发通知、不落盘；
* 确定性规则、宁缺毋滥；建议必须由调用方/用户确认后才执行；
* 缺站址只是在面板提示（调用方可选择不弹通知）；
* 离线星历算出的过境在建议上带 ``pass_offline`` 标记，让用户行动前知情。

事件源（全部由调用方注入，本模块不主动探测硬件）：
* :meth:`ProactiveBriefingEngine.set_receiver` —— 接收机配置/连接态
* :meth:`ProactiveBriefingEngine.set_station_ready` —— 有效站址是否就绪
* :meth:`ProactiveBriefingEngine.update_next_pass` —— 下一场过境（一般来自
  :func:`mbdsdr_ai.sat_passes.predict_passes`，可经 :func:`pass_to_briefing` 转换）
* :meth:`ProactiveBriefingEngine.observe_activity` —— 新到的信号活动（静噪/扫描
  命中；只由调用方显式上报，不回溯历史日志）

用法::

    engine = ProactiveBriefingEngine()
    engine.set_receiver(configured=True, connected=False, host="192.168.1.50", port=1234)
    engine.set_station_ready(True)
    for item in engine.poll():
        print(item.title, item.detail)
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

#: 过境前多少秒内才提示「过境即将开始」（与移动端一致：15 分钟）。
PASS_SOON_WINDOW_S = 15 * 60.0
#: 本次会话留痕上限。
AUDIT_CAP = 30

ACTION_RECONNECT = "reconnect_receiver"
ACTION_OPEN_SETTINGS = "open_settings"
ACTION_OPEN_SKY = "open_sky"
ACTION_OPEN_SPECTRUM = "open_spectrum"


@dataclass(frozen=True)
class ProactiveSuggestion:
    """一条待用户同意的主动建议（结构化；文案与 UI 可由调用方再渲染）。"""

    id: str
    action: str
    title: str
    detail: str
    host: str = ""
    port: int = 0
    pass_name: str = ""
    pass_rise_unix: float = 0.0
    pass_max_alt: float = 0.0
    pass_offline: bool = False
    signal_freq_hz: int = 0
    signal_mode: str = ""
    signal_level_dbfs: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProactiveAuditEntry:
    """本次会话留痕：感知到并提议（proposed）或用户忽略（dismissed）。"""

    at_unix: float
    action: str
    kind: str
    suggestion_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _fmt_hm(unix_s: float) -> str:
    lt = time.localtime(unix_s)
    return "%02d:%02d" % (lt.tm_hour, lt.tm_min)


def pass_to_briefing(sat_pass: Any, *, name: Optional[str] = None) -> Dict[str, Any]:
    """把 ``sat_passes.SatellitePass``（或鸭子类型替身）转成 ``update_next_pass`` 入参。

    时间字段支持 skyfield ``Time``（有 ``utc_datetime()``）或 Unix 秒。
    """
    def _unix(t: Any) -> float:
        ud = getattr(t, "utc_datetime", None)
        if callable(ud):
            return float(ud().timestamp())
        return float(t)

    return {
        "name": name or str(getattr(sat_pass, "sat_name", "") or "—"),
        "rise_unix": _unix(getattr(sat_pass, "rise_time")),
        "set_unix": _unix(getattr(sat_pass, "set_time")),
        "max_alt": float(getattr(sat_pass, "max_alt", 0.0) or 0.0),
    }


class ProactiveBriefingEngine:
    """确定性主动值守评估器（本次会话留痕，不落盘）。"""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        enabled: bool = True,
        receiver_watch: bool = True,
        pass_reminders: bool = True,
        signal_reminders: bool = True,
        pass_window_s: float = PASS_SOON_WINDOW_S,
        audit_cap: int = AUDIT_CAP,
    ) -> None:
        self._clock = clock
        self.enabled = bool(enabled)
        self.receiver_watch = bool(receiver_watch)
        self.pass_reminders = bool(pass_reminders)
        self.signal_reminders = bool(signal_reminders)
        self.pass_window_s = float(pass_window_s)
        self._audit_cap = max(1, int(audit_cap))

        self._receiver: Dict[str, Any] = {
            "configured": False,
            "connected": False,
            "state": "disconnected",
            "host": "",
            "port": 0,
        }
        self._station_ready = False
        self._next_pass: Optional[Dict[str, Any]] = None
        self._next_pass_offline = False
        self._latest_signal: Optional[Dict[str, Any]] = None
        self._last_signal_key: Optional[str] = None

        self._dismissed: set = set()
        self._visible_ids: set = set()
        self._audit: List[ProactiveAuditEntry] = []

    # ------------------------------------------------------------ 事件源
    def set_receiver(
        self,
        *,
        configured: bool,
        connected: bool,
        state: str = "disconnected",
        host: str = "",
        port: int = 0,
    ) -> None:
        """更新接收机状态；``state`` 取 disconnected / connecting / reconnecting / connected。"""
        self._receiver = {
            "configured": bool(configured),
            "connected": bool(connected),
            "state": str(state or "disconnected"),
            "host": str(host or "").strip(),
            "port": int(port),
        }

    def set_station_ready(self, ready: bool) -> None:
        self._station_ready = bool(ready)

    def update_next_pass(
        self,
        pass_info: Optional[Dict[str, Any]],
        *,
        offline: bool = False,
    ) -> None:
        """更新下一场过境（无则 None）；同一场从离线切在线也会生效。"""
        if pass_info is None:
            new = None
        else:
            new = {
                "name": str(pass_info.get("name", "—")),
                "rise_unix": float(pass_info.get("rise_unix", 0.0)),
                "set_unix": float(pass_info.get("set_unix", 0.0)),
                "max_alt": float(pass_info.get("max_alt", 0.0)),
            }
        if new == self._next_pass and bool(offline) == self._next_pass_offline:
            return
        self._next_pass = new
        self._next_pass_offline = bool(offline)

    def observe_activity(
        self,
        *,
        frequency_hz: int,
        mode: str,
        level_dbfs: float,
        source: str,
        epoch_unix: float,
    ) -> bool:
        """上报一条新到的信号活动；同键重复上报忽略（防同事件重复提醒）。"""
        key = "%s_%s_%s_%s" % (epoch_unix, int(frequency_hz), mode, source)
        if key == self._last_signal_key:
            return False
        self._last_signal_key = key
        self._latest_signal = {
            "id": "signal_%d_%d" % (int(float(epoch_unix) * 1000), int(frequency_hz)),
            "epoch_unix": float(epoch_unix),
            "frequency_hz": int(frequency_hz),
            "mode": str(mode or ""),
            "level_dbfs": float(level_dbfs),
            "source": str(source or ""),
        }
        return True

    # ------------------------------------------------------------ 规则
    def _raw_suggestions(self, now: float) -> List[ProactiveSuggestion]:
        out: List[ProactiveSuggestion] = []
        r = self._receiver
        # 退避重连中（reconnecting）仍给出建议（调用方可立即重试）；仅握手期不提示。
        if (
            self.receiver_watch
            and r["configured"]
            and not r["connected"]
            and r["state"] != "connecting"
        ):
            out.append(
                ProactiveSuggestion(
                    id="reconnect_receiver",
                    action=ACTION_RECONNECT,
                    title="接收机未连接",
                    detail="接收机 %s:%d 未连接；要我重新连接吗？"
                    % (r["host"], r["port"]),
                    host=r["host"],
                    port=r["port"],
                )
            )
        p = self._next_pass
        if self.pass_reminders and self._station_ready and p is not None:
            until_rise = p["rise_unix"] - now
            if until_rise <= self.pass_window_s and p["set_unix"] > now:
                detail = "%s 将于 %s 升起，最高仰角 %s°；要打开天空页查看吗？" % (
                    p["name"],
                    _fmt_hm(p["rise_unix"]),
                    "%.0f" % p["max_alt"],
                )
                if self._next_pass_offline:
                    detail += " · 离线星历·可能偏差"
                out.append(
                    ProactiveSuggestion(
                        id="pass_%s_%d" % (p["name"], int(p["rise_unix"] * 1000)),
                        action=ACTION_OPEN_SKY,
                        title="过境即将开始",
                        detail=detail,
                        pass_name=p["name"],
                        pass_rise_unix=p["rise_unix"],
                        pass_max_alt=p["max_alt"],
                        pass_offline=self._next_pass_offline,
                    )
                )
        sig = self._latest_signal if self.signal_reminders else None
        if sig is not None:
            mode = sig["mode"].upper() if sig["mode"] else "—"
            out.append(
                ProactiveSuggestion(
                    id=sig["id"],
                    action=ACTION_OPEN_SPECTRUM,
                    title="检测到信号活动",
                    detail="%.4f MHz · %s · %.1f dBFS"
                    % (sig["frequency_hz"] / 1e6, mode, sig["level_dbfs"]),
                    signal_freq_hz=sig["frequency_hz"],
                    signal_mode=sig["mode"],
                    signal_level_dbfs=sig["level_dbfs"],
                )
            )
        if not self._station_ready:
            out.append(
                ProactiveSuggestion(
                    id="station_missing",
                    action=ACTION_OPEN_SETTINGS,
                    title="还没有本站位置",
                    detail="填写本站坐标或接入 GNSS 定位后，过境与指向才能计算。",
                )
            )
        return out

    def _visible_suggestions(self, now: float) -> List[ProactiveSuggestion]:
        if not self.enabled:
            return []
        return [
            s for s in self._raw_suggestions(now) if s.id not in self._dismissed
        ]

    # ------------------------------------------------------------ 评估 / 同意 / 留痕
    def suggestions(self) -> List[ProactiveSuggestion]:
        """当前可见建议（纯读取，不写留痕）。"""
        return self._visible_suggestions(float(self._clock()))

    def poll(self) -> List[ProactiveSuggestion]:
        """重新评估：清理已消失条件的忽略项；为新出现可见建议记「已感知并提议」。"""
        now = float(self._clock())
        raw_ids = {s.id for s in self._raw_suggestions(now)}
        self._dismissed &= raw_ids
        visible = self._visible_suggestions(now)
        for s in visible:
            if s.id not in self._visible_ids:
                self._visible_ids.add(s.id)
                self._record(now, s.action, "proposed", s.id)
        self._visible_ids &= raw_ids
        return visible

    def dismiss(self, suggestion_id: str) -> bool:
        """用户忽略某条建议：条件先消失再出现之前不再提示；记录留痕。"""
        now = float(self._clock())
        visible = self._visible_suggestions(now)
        target = next((s for s in visible if s.id == suggestion_id), None)
        if target is None or suggestion_id in self._dismissed:
            return False
        self._dismissed.add(suggestion_id)
        self._record(now, target.action, "dismissed", suggestion_id)
        return True

    def _record(self, now: float, action: str, kind: str, suggestion_id: str) -> None:
        self._audit.append(
            ProactiveAuditEntry(
                at_unix=now, action=action, kind=kind, suggestion_id=suggestion_id
            )
        )
        if len(self._audit) > self._audit_cap:
            del self._audit[: len(self._audit) - self._audit_cap]

    @property
    def audit(self) -> Tuple[ProactiveAuditEntry, ...]:
        """本次会话留痕（新的在前，最多 ``audit_cap`` 条）。"""
        return tuple(reversed(self._audit))

    def clear_audit(self) -> None:
        self._audit.clear()

    def poll_dicts(self) -> List[Dict[str, Any]]:
        """供 JSON/桥接消费：评估并返回可 JSON 序列化的建议列表。"""
        return [s.to_dict() for s in self.poll()]


def next_pass_from_tle(
    tle_lines: Sequence[str],
    ground_station: Any,
    *,
    hours: float = 24.0,
    start_unix: Optional[float] = None,
    now_unix: Optional[float] = None,
    min_alt: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """用真实 SGP4（:func:`mbdsdr_ai.sat_passes.predict_passes`）算最近一场尚未结束的过境。

    ``start_unix`` 为预测起点（不传取当前时刻）；``now_unix`` 用于过滤「已结束」
    的场次（默认等于起点）。TLE 空/无效或无过境时返回 None，绝不造假。
    返回 ``{"name","rise_unix","set_unix","max_alt"}``，可直接传给
    :meth:`ProactiveBriefingEngine.update_next_pass`。
    """
    from .sat_passes import GroundStation, predict_passes

    if not isinstance(ground_station, GroundStation):
        ground_station = GroundStation(
            lat_deg=float(getattr(ground_station, "lat_deg")),
            lon_deg=float(getattr(ground_station, "lon_deg")),
            alt_m=float(getattr(ground_station, "alt_m", 0.0) or 0.0),
        )
    start = float(start_unix) if start_unix is not None else time.time()
    now = float(now_unix) if now_unix is not None else start
    kwargs: Dict[str, Any] = {"hours": float(hours), "start_unix": start}
    if min_alt is not None:
        kwargs["min_alt"] = float(min_alt)
    passes = predict_passes(list(tle_lines), ground_station, **kwargs)
    best: Optional[Dict[str, Any]] = None
    for sat_pass in passes:
        info = pass_to_briefing(sat_pass)
        if info["set_unix"] <= now:
            continue
        if best is None or info["rise_unix"] < best["rise_unix"]:
            best = info
    return best


def receiver_state_from_controller(
    controller: Any, *, host: str = "", port: int = 0
) -> Dict[str, Any]:
    """把桌面 ``SDRController`` 的连接/重连状态采样成 ``set_receiver`` 入参。

    连接→connected；未连接且重连监督器仍启用且未停止→reconnecting；否则 disconnected。
    ``configured`` 只认调用方提供的非空 host（不猜地址）。读状态异常时保守按
    未配置/未连接处理，避免误报。
    """
    clean_host = str(host or "").strip()
    try:
        fn = getattr(controller, "is_connected", None)
        connected = bool(fn() if callable(fn) else fn)
        status_fn = getattr(controller, "sdr_reconnect_status", None)
        status = status_fn() if callable(status_fn) else {}
        if not isinstance(status, dict):
            status = {}
    except Exception:
        return {
            "configured": False,
            "connected": False,
            "state": "disconnected",
            "host": clean_host,
            "port": int(port),
        }
    if connected:
        state = "connected"
    elif status.get("enabled") and not status.get("stopped_reason"):
        state = "reconnecting"
    else:
        state = "disconnected"
    return {
        "configured": bool(clean_host),
        "connected": connected,
        "state": state,
        "host": clean_host,
        "port": int(port),
    }


def station_ready_from_sources(
    *, manual_station_ready: bool = False, gnss_monitor: Any = None
) -> bool:
    """站址是否就绪：手填优先；否则要求 GNSS 串口在线且拿到真实 fix（source=real 且有经纬度）。"""
    if manual_station_ready:
        return True
    if gnss_monitor is None:
        return False
    try:
        conn_fn = getattr(gnss_monitor, "is_connected", None)
        if callable(conn_fn) and not conn_fn():
            return False
        pos = gnss_monitor.get_position()
        return (
            getattr(pos, "source", "none") == "real"
            and getattr(pos, "lat", None) is not None
            and getattr(pos, "lon", None) is not None
        )
    except Exception:
        return False


def refresh_engine(
    engine: ProactiveBriefingEngine,
    *,
    controller: Any = None,
    host: str = "",
    port: int = 0,
    manual_station_ready: bool = False,
    gnss_monitor: Any = None,
    next_pass: Optional[Dict[str, Any]] = None,
    tle_lines: Optional[Sequence[str]] = None,
    ground_station: Any = None,
    offline: bool = False,
    now_unix: Optional[float] = None,
) -> List[ProactiveSuggestion]:
    """把桌面真实对象（SDRController / RealGNSSMonitor / TLE+测站）采样进引擎并评估一次。

    只读：不连接设备、不改任何对象状态。``next_pass`` 缺省但给了 ``tle_lines`` 与
    ``ground_station`` 时用 :func:`next_pass_from_tle` 现算（真实 SGP4）；两者都没有
    时保留引擎已有的下一场过境。返回 ``engine.poll()`` 的可见建议。
    """
    if controller is not None:
        st = receiver_state_from_controller(controller, host=host, port=port)
        engine.set_receiver(
            configured=st["configured"],
            connected=st["connected"],
            state=st["state"],
            host=st["host"],
            port=st["port"],
        )
    engine.set_station_ready(
        station_ready_from_sources(
            manual_station_ready=manual_station_ready, gnss_monitor=gnss_monitor
        )
    )
    info = next_pass
    if info is None and tle_lines is not None and ground_station is not None:
        info = next_pass_from_tle(
            tle_lines, ground_station, start_unix=now_unix, now_unix=now_unix
        )
    if info is not None or (tle_lines is not None and ground_station is not None):
        engine.update_next_pass(info, offline=offline)
    return engine.poll()


__all__ = [
    "ACTION_OPEN_SETTINGS",
    "ACTION_OPEN_SKY",
    "ACTION_OPEN_SPECTRUM",
    "ACTION_RECONNECT",
    "AUDIT_CAP",
    "PASS_SOON_WINDOW_S",
    "ProactiveAuditEntry",
    "ProactiveBriefingEngine",
    "ProactiveSuggestion",
    "next_pass_from_tle",
    "pass_to_briefing",
    "receiver_state_from_controller",
    "refresh_engine",
    "station_ready_from_sources",
]
