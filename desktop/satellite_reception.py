# SPDX-License-Identifier: MIT
"""桌面卫星接收任务状态机（无 Qt 依赖，便于确定性测试）。

只负责顺序与回滚；真正的跟踪/云台/录音/解码由 MainWindow 通过回调接入。
这样「失败后谁先停、过境结束怎么收尾」不必埋在主窗口的大槽函数里。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple


class SatelliteReceptionController:
    def __init__(self, *, start_tracking: Callable[[str, float], bool],
                 stop_tracking: Callable[[], Any],
                 start_gimbal: Callable[[], bool],
                 stop_gimbal: Callable[[], Any],
                 start_recording: Callable[[], bool],
                 stop_recording: Callable[[], Optional[str]],
                 start_live_decode: Callable[[], bool],
                 stop_live_decode: Callable[[], Any],
                 decode_iq: Callable[[str], bool],
                 status: Callable[[str], Any] = lambda _msg: None):
        self._start_tracking = start_tracking
        self._stop_tracking = stop_tracking
        self._start_gimbal = start_gimbal
        self._stop_gimbal = stop_gimbal
        self._start_recording = start_recording
        self._stop_recording = stop_recording
        self._start_live_decode = start_live_decode
        self._stop_live_decode = stop_live_decode
        self._decode_iq = decode_iq
        self._status = status
        self._phase = "idle"
        self._satellite = ""
        self._downlink_hz = 0.0
        self._decode_mode = ""
        self._tracking = False
        self._gimbal = False
        self._recording = False
        self._record_requested = False
        self._live_decode = False
        self._warnings: List[str] = []
        self._errors: List[str] = []

    @property
    def active(self) -> bool:
        return self._phase in ("starting", "receiving", "stopping")

    @property
    def stopping(self) -> bool:
        return self._phase == "stopping"

    @property
    def phase(self) -> str:
        return self._phase

    @property
    def satellite(self) -> str:
        return self._satellite

    @property
    def record_enabled(self) -> bool:
        return self._record_requested

    def _say(self, message: str) -> None:
        try:
            self._status(message)
        except Exception:
            pass

    def _call(self, name: str, fn: Callable, *args) -> Tuple[bool, Any]:
        try:
            return True, fn(*args)
        except Exception as exc:  # noqa: BLE001 - 硬件回调异常必须变成可见失败
            self._errors.append(f"{name}: {type(exc).__name__}: {exc}")
            return False, None

    def start(self, satellite: str, downlink_hz: float, *, follow_gimbal: bool = False,
              record: bool = True, decode_mode: str = "") -> Dict[str, Any]:
        if self.active:
            return {"ok": False, "code": "already_active", "satellite": self._satellite}
        self._phase = "starting"
        self._satellite = str(satellite)
        self._downlink_hz = float(downlink_hz)
        self._decode_mode = str(decode_mode or "")
        self._tracking = self._gimbal = self._recording = self._live_decode = False
        self._record_requested = bool(record)
        self._warnings = []
        self._errors = []

        ok, value = self._call("start_tracking", self._start_tracking,
                               self._satellite, self._downlink_hz)
        if not ok or value is False:
            return self._fail("start_tracking", "卫星跟踪未能启动")
        self._tracking = True

        if follow_gimbal:
            ok, value = self._call("start_gimbal", self._start_gimbal)
            if not ok or value is False:
                return self._fail("start_gimbal", "云台跟随未能启动")
            self._gimbal = True

        if record:
            ok, value = self._call("start_recording", self._start_recording)
            if not ok or value is False:
                return self._fail("start_recording", "录音未能启动")
            self._recording = True

        if record and self._decode_mode == "apt":
            ok, value = self._call("start_live_decode", self._start_live_decode)
            if ok and value is not False:
                self._live_decode = True
            else:
                self._warnings.append("APT 实时解码未启动；录音继续，停止后可离线解码")

        self._phase = "receiving"
        self._say(f"开始接收 {self._satellite}：跟踪"
                  + (" + 云台" if self._gimbal else "")
                  + (" + 录音" if self._recording else ""))
        return {"ok": True, "code": "receiving", "satellite": self._satellite,
                "warnings": list(self._warnings)}

    def _fail(self, step: str, message: str) -> Dict[str, Any]:
        self._errors.append(message)
        self._rollback()
        self._phase = "failed"
        self._say(f"接收启动失败（{step}）：{message}")
        return {"ok": False, "code": "start_failed", "failed_step": step,
                "message": message, "errors": list(self._errors)}

    def _rollback(self) -> None:
        if self._live_decode:
            self._call("stop_live_decode", self._stop_live_decode)
            self._live_decode = False
        if self._recording:
            self._call("stop_recording", self._stop_recording)
            self._recording = False
        if self._gimbal:
            self._call("stop_gimbal", self._stop_gimbal)
            self._gimbal = False
        if self._tracking:
            self._call("stop_tracking", self._stop_tracking)
            self._tracking = False

    def stop(self, reason: str = "manual") -> Dict[str, Any]:
        if not self.active:
            return {"ok": False, "code": "not_active"}
        self._phase = "stopping"
        self._errors = []
        recording_path = None
        if self._live_decode:
            self._call("stop_live_decode", self._stop_live_decode)
            self._live_decode = False
        if self._recording:
            ok, recording_path = self._call("stop_recording", self._stop_recording)
            self._recording = False
            if not ok:
                self._errors.append("stop_recording: 录音收尾失败")
        if self._gimbal:
            self._call("stop_gimbal", self._stop_gimbal)
            self._gimbal = False
        if self._tracking:
            self._call("stop_tracking", self._stop_tracking)
            self._tracking = False

        if reason == "pass_ended" and self._decode_mode == "lrpt" and recording_path:
            ok, value = self._call("decode_iq", self._decode_iq,
                                   str(recording_path))
            if not ok or value is False:
                self._warnings.append("LRPT 录制已保存，但自动解码未启动")

        self._phase = "completed"
        result = {"ok": not self._errors, "code": "stopped", "reason": reason,
                  "satellite": self._satellite,
                  "recording_path": recording_path,
                  "warnings": list(self._warnings),
                  "errors": list(self._errors)}
        self._say(f"接收已停止（{reason}）"
                  + (f"：{recording_path}" if recording_path else ""))
        return result

    def on_tracking_stopped(self, reason: str = "pass_ended") -> Dict[str, Any]:
        """MainWindow 的跟踪环退出时调用；stopping 阶段不递归。"""
        if self._phase != "receiving":
            return {"ok": False, "code": "not_receiving"}
        return self.stop(reason)
