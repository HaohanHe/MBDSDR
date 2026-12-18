# SPDX-License-Identifier: MIT
"""
time_baseline.py — 可持续校正的后端时间基准
=============================================

授时不是一次性动作：手机/树莓派的墙钟会漂，NTP 也可能时通时断。本模块
维护一条“真实 UTC 基准”：

- ``offset_s``：加到系统墙钟上的修正量（正=系统慢，需要往前拨）；
- ``uncertainty_s``：本次校时的往返不确定度（NTP RTT/2）；
- ``source``：``system`` / ``ntp`` / ``gnss``；
- ``drift_ppm``：两次校时之间按单调钟外推的漂移率（可选）；
- ``history``：最近若干次校时记录，便于界面展示“校时是否稳定”。

``now_unix()`` 返回修正后的真实 UTC，不受 TimeEngine 仿真时刻影响。
可选后台线程按固定间隔重复 NTP 校时，让基准持续收敛；线程是 daemon，
``stop()`` 可随时停。

与 :mod:`mbdsdr_ai.time_sync` 的关系：NTP 测量仍由它完成，本模块只负责
保存基准、外推与生命周期，不另写 NTP 协议。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "TimeBaseline",
    "get_time_baseline",
    "reset_time_baseline",
    "DEFAULT_PERSIST_PATH",
]

DEFAULT_PERSIST_PATH = os.path.join(os.path.expanduser("~"), ".mbdsdr",
                                    "time_baseline.json")


class TimeBaseline:
    """进程内时间基准（线程安全）。"""

    def __init__(self, persist_path: Optional[str] = None,
                 history_size: int = 64):
        self.persist_path = persist_path
        self.offset_s: float = 0.0
        self.uncertainty_s: Optional[float] = None
        self.source: str = "system"
        self.last_sync_unix: Optional[float] = None
        self.drift_ppm: float = 0.0
        self.history: Deque[Dict[str, Any]] = deque(maxlen=int(history_size))
        self._anchor_mono: Optional[float] = None
        self._anchor_offset: float = 0.0
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._interval_s: Optional[float] = None
        self._server = "ntp.aliyun.com"
        self._timeout_s = 3.0
        if persist_path:
            self._load()

    # ------------------------------------------------------------------
    # 时间读取
    # ------------------------------------------------------------------
    def now_unix(self) -> float:
        """修正后的真实 UTC（Unix 秒）。未校时即返回系统墙钟。"""
        with self._lock:
            base = time.time() + float(self.offset_s)
            if (self._anchor_mono is not None and self.drift_ppm):
                elapsed = max(0.0, time.monotonic() - self._anchor_mono)
                base += self.drift_ppm * 1e-6 * elapsed
            return base

    def now_utc(self) -> datetime:
        return datetime.fromtimestamp(self.now_unix(), timezone.utc)

    def _set_offset(self, offset_s: float, source: str,
                    uncertainty_s: Optional[float] = None,
                    extra: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self.offset_s = float(offset_s)
            self.uncertainty_s = (float(uncertainty_s)
                                  if uncertainty_s is not None else None)
            self.source = str(source)
            self.last_sync_unix = time.time()
            self._anchor_mono = time.monotonic()
            self._anchor_offset = self.offset_s
            entry = {
                "at_unix": self.last_sync_unix,
                "at_utc": _iso_utc(self.last_sync_unix),
                "source": self.source,
                "offset_s": round(self.offset_s, 6),
                "uncertainty_s": (round(self.uncertainty_s, 6)
                                  if self.uncertainty_s is not None else None),
            }
            if extra:
                entry.update(extra)
            self.history.append(entry)
            self._save()

    def set_drift_ppm(self, ppm: float) -> None:
        """设置两次校时之间的外推漂移率（ppm；正=修正量随时间增大）。"""
        with self._lock:
            self.drift_ppm = float(ppm)
            self._anchor_mono = time.monotonic()
            self._anchor_offset = self.offset_s

    # ------------------------------------------------------------------
    # 校时
    # ------------------------------------------------------------------
    def sync_ntp(self, server: str = "ntp.aliyun.com", timeout: float = 3.0,
                 ntp_fn: Optional[Callable[..., Dict[str, Any]]] = None
                 ) -> Dict[str, Any]:
        """用 NTP 校一次。失败不改变现有基准，并如实返回原因。"""
        fn = ntp_fn
        if fn is None:
            from .time_sync import ntp_offset as fn
        try:
            r = fn(server, timeout=float(timeout))
        except Exception as e:  # noqa: BLE001 - 网络异常也要信封化
            # 查询异常不改基准，但要在日志里留下「哪台服务器、什么异常」
            logger.debug("time_baseline NTP 查询异常 server=%s: %s", server, e)
            return {"ok": False, "source": "ntp", "server": server,
                    "error": f"NTP 查询异常: {e}", "status": self.status()}
        if not r.get("reachable"):
            return {"ok": False, "source": "ntp", "server": server,
                    "error": r.get("error") or "NTP 服务器不可达",
                    "offline": bool(r.get("offline")),
                    "status": self.status()}
        skew = r.get("local_clock_skew_s")
        if skew is None:
            return {"ok": False, "source": "ntp", "server": server,
                    "error": "NTP 响应缺少 local_clock_skew_s",
                    "status": self.status()}
        rtt = abs(float(r.get("round_trip_s") or 0.0))
        self._set_offset(float(skew), "ntp", uncertainty_s=rtt / 2.0,
                         extra={"server": server, "round_trip_s": round(rtt, 4)})
        return {"ok": True, "source": "ntp", "server": server,
                "measurement": r, "status": self.status()}

    def sync_gnss(self, utc_unix: float,
                  local_unix: Optional[float] = None,
                  uncertainty_s: Optional[float] = None,
                  extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """用 GNSS 的 UTC 时刻校一次（NMEA RMC/ZDA 或接收机 PPS 均可）。"""
        local = time.time() if local_unix is None else float(local_unix)
        offset = float(utc_unix) - local
        self._set_offset(offset, "gnss", uncertainty_s=uncertainty_s,
                         extra=dict(extra or {}))
        return {"ok": True, "source": "gnss",
                "utc_unix": float(utc_unix), "local_unix": local,
                "offset_s": offset, "status": self.status()}

    # ------------------------------------------------------------------
    # 后台持续校正
    # ------------------------------------------------------------------
    def start(self, interval_s: float = 300.0,
              server: str = "ntp.aliyun.com", timeout: float = 3.0) -> Dict[str, Any]:
        """启动后台 NTP 校正线程（幂等：已在跑则只更新间隔）。"""
        with self._lock:
            self._server = server
            self._timeout_s = float(timeout)
            self._interval_s = max(30.0, float(interval_s))
            if self._thread is not None and self._thread.is_alive():
                return {"ok": True, "already_running": True,
                        "interval_s": self._interval_s, "status": self.status()}
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="mbdsdr-time-baseline", daemon=True)
            self._thread.start()
        return {"ok": True, "already_running": False,
                "interval_s": self._interval_s, "status": self.status()}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_ntp(self._server, self._timeout_s)
            except Exception as e:  # noqa: BLE001 - 后台线程绝不因单次失败退出
                # 同步失败由 next 轮重试；留痕便于区分「一直没同步上」
                logger.debug("后台时间基线同步失败（下一轮重试）: %s", e)
            interval = self._interval_s or 300.0
            self._stop.wait(interval)

    def stop(self, timeout: float = 2.0) -> Dict[str, Any]:
        with self._lock:
            self._stop.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=float(timeout))
        return {"ok": True, "running": self.is_running(),
                "status": self.status()}

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._thread is not None and self._thread.is_alive())

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        with self._lock:
            now_corrected = self.now_unix()
            return {
                "source": self.source,
                "offset_s": round(self.offset_s, 6),
                "uncertainty_s": (round(self.uncertainty_s, 6)
                                  if self.uncertainty_s is not None else None),
                "drift_ppm": float(self.drift_ppm),
                "last_sync_unix": self.last_sync_unix,
                "last_sync_utc": (_iso_utc(self.last_sync_unix)
                                  if self.last_sync_unix else None),
                "system_now_unix": time.time(),
                "corrected_now_unix": now_corrected,
                "corrected_now_utc": _iso_utc(now_corrected),
                "daemon_running": self.is_running(),
                "daemon_interval_s": self._interval_s,
                "daemon_server": self._server,
                "history": list(self.history)[-8:],
                "note": ("offset_s 加到系统墙钟即得真实 UTC；未校时 source=system，"
                         "offset=0。仿真时标由 TimeEngine 单独管理，互不覆盖。"),
            }

    # ------------------------------------------------------------------
    # 持久化（可选）
    # ------------------------------------------------------------------
    def _save(self) -> None:
        if not self.persist_path:
            return
        try:
            os.makedirs(os.path.dirname(self.persist_path), exist_ok=True)
            payload = {
                "offset_s": self.offset_s,
                "uncertainty_s": self.uncertainty_s,
                "source": self.source,
                "last_sync_unix": self.last_sync_unix,
                "drift_ppm": self.drift_ppm,
                "history": list(self.history)[-16:],
            }
            tmp = self.persist_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self.persist_path)
        except OSError:
            pass

    def _load(self) -> None:
        if not self.persist_path:
            return
        try:
            with open(self.persist_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(payload, dict):
            return
        try:
            self.offset_s = float(payload.get("offset_s", 0.0))
            self.uncertainty_s = (float(payload["uncertainty_s"])
                                  if payload.get("uncertainty_s") is not None
                                  else None)
            self.source = str(payload.get("source", "system"))
            self.last_sync_unix = (float(payload["last_sync_unix"])
                                   if payload.get("last_sync_unix") is not None
                                   else None)
            self.drift_ppm = float(payload.get("drift_ppm", 0.0))
            for h in payload.get("history") or []:
                if isinstance(h, dict):
                    self.history.append(h)
            self._anchor_mono = time.monotonic()
            self._anchor_offset = self.offset_s
        except (TypeError, ValueError):
            pass


def _iso_utc(unix_s: float) -> str:
    return datetime.fromtimestamp(float(unix_s), timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC")


_baseline: Optional[TimeBaseline] = None


def get_time_baseline() -> TimeBaseline:
    """全局单例（不自动联网；联网校时由工具/调用方显式触发）。"""
    global _baseline
    if _baseline is None:
        _baseline = TimeBaseline(persist_path=DEFAULT_PERSIST_PATH)
    return _baseline


def reset_time_baseline() -> None:
    """测试/重置用：停掉后台线程并丢弃单例。"""
    global _baseline
    if _baseline is not None:
        try:
            _baseline.stop()
        except Exception as e:  # noqa: BLE001
            # 单例已丢弃：只影响旧线程能否优雅退出，留痕即可
            logger.debug("重置时间基线时停止旧实例失败: %s", e)
    _baseline = None
