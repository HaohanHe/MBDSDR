# SPDX-License-Identifier: MIT
"""桌面卫星接收任务状态机（无 Qt 依赖，便于确定性测试）。

只负责顺序与回滚；真正的跟踪/云台/录音/解码由 MainWindow 通过回调接入。
这样「失败后谁先停、过境结束怎么收尾」不必埋在主窗口的大槽函数里。
"""
from __future__ import annotations

import logging
import math
import os
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

_log = logging.getLogger(__name__)

# 主窗在包上下文优先 desktop.satellite_reception，在脚本上下文回退裸导入。
# 两个名字必须指向同一模块/类，否则测试与主窗可能持有不同控制器类型。
sys.modules.setdefault(
    "desktop.satellite_reception"
    if __name__ == "satellite_reception" else "satellite_reception",
    sys.modules[__name__])


class SatelliteReceptionController:
    def __init__(self, *, start_tracking: Callable[[str, float], bool],
                 stop_tracking: Callable[[], Any],
                 start_gimbal: Callable[[], bool],
                 stop_gimbal: Callable[[], Any],
                 start_recording: Callable[[], bool],
                 stop_recording: Callable[[], Any],
                 start_live_decode: Callable[[], bool],
                 stop_live_decode: Callable[[], Any],
                 decode_iq: Callable[..., bool],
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
        self._decode_demod = ""
        self._decode_offset_hz = None
        self._tracking = False
        self._gimbal = False
        self._recording = False
        self._record_requested = False
        self._live_decode = False
        self._decode_status = "not_requested"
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
        except Exception as exc:
            # 状态提示只是给人看的一句话：它的回调炸了不该中断接收状态机，
            # 但也不能无声无息——按 error 记下，本次提示丢弃、流程继续。
            _log.error("状态提示回调抛异常，本次提示已丢弃（接收流程继续）: %s", exc)

    def _call(self, name: str, fn: Callable, *args) -> Tuple[bool, Any]:
        try:
            return True, fn(*args)
        except Exception as exc:  # noqa: BLE001 - 硬件回调异常必须变成可见失败
            self._errors.append(f"{name}: {type(exc).__name__}: {exc}")
            return False, None

    def start(self, satellite: str, downlink_hz: float, *, follow_gimbal: bool = False,
              record: bool = True, decode_mode: str = "",
              decode_demod: str = "", decode_offset_hz: Any = None) -> Dict[str, Any]:
        if self.active:
            return {"ok": False, "code": "already_active", "satellite": self._satellite}
        self._phase = "starting"
        self._satellite = str(satellite)
        self._downlink_hz = float(downlink_hz)
        self._decode_mode = str(decode_mode or "")
        self._decode_demod = str(decode_demod or "").strip().lower()
        self._decode_offset_hz = decode_offset_hz
        self._tracking = self._gimbal = self._recording = self._live_decode = False
        self._record_requested = bool(record)
        self._decode_status = "not_requested"
        self._warnings = []
        self._errors = []
        if self._decode_mode and not record:
            self._decode_status = "not_started"
            self._warnings.append(
                "请求了解码但未启用录音；当前桌面接收链的 APT 实时解码依赖录音开关，"
                "本次未启动解码器")
        elif (self._decode_mode and self._decode_mode != "apt"
              and not self._sstv_decode_ready()):
            self._warnings.append(self._unsupported_auto_decode_warning())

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
                self._warnings.append("APT 实时解码未启动；录音继续，可在停止后用 APT 工具离线解码")
        if self._decode_mode == "apt" and not self._live_decode:
            if record:
                self._decode_status = "recorded_only"
            elif self._decode_status != "not_started":
                self._decode_status = "decode_failed"
        elif self._live_decode:
            self._decode_status = "live_started"
        elif self._decode_mode and record:
            self._decode_status = "recorded_only"

        self._phase = "receiving"
        self._say(f"开始接收 {self._satellite}：跟踪"
                  + (" + 云台" if self._gimbal else "")
                  + (" + 录音" if self._recording else ""))
        return {"ok": True, "code": "receiving", "satellite": self._satellite,
                "decode_status": self._decode_status,
                "warnings": list(self._warnings)}

    @staticmethod
    def _normalise_recording(value: Any) -> Dict[str, Any]:
        """Normalise the recording callback result without inventing metadata.

        A bare path is accepted for display, but is deliberately insufficient
        for automatic IQ decoding: the state machine cannot tell whether the
        file is one complete segment or whether its sample rate is trustworthy.
        """
        if isinstance(value, (str, os.PathLike)):
            return {"path": os.fspath(value)}
        if isinstance(value, dict):
            out = dict(value)
            if out.get("path") is not None:
                out["path"] = os.fspath(out["path"])
            return out
        return {}

    @staticmethod
    def _auto_decode_block(recording: Dict[str, Any]) -> str:
        segments = recording.get("segments")
        if segments != 1:
            return ("录音包含多个或未知分段，不能只解码首段/末段并冒充整场结果；"
                    "请逐段核对 sidecar 后显式解码")
        if recording.get("complete") is not True:
            return "录音未正常收尾或完整性未知，拒绝自动解码半成品"
        if recording.get("sidecar_error") or not recording.get("sidecar"):
            return "录音 sidecar 缺失或写入失败，无法确认实际采样率"
        try:
            rate = float(recording.get("sample_rate_hz"))
        except (TypeError, ValueError):
            rate = 0.0
        if not math.isfinite(rate) or rate <= 0:
            return "录音 sidecar 没有有效的实际采样率，拒绝按默认速率猜测"
        return ""

    def _sstv_decode_ready(self) -> bool:
        """只有链路明确声明了调制参数，才允许 SSTV 自动提交解码。"""
        if self._decode_mode != "sstv":
            return False
        if self._decode_demod not in ("fm", "usb", "lsb"):
            return False
        if self._decode_demod == "fm":
            return True
        try:
            offset = float(self._decode_offset_hz)
        except (TypeError, ValueError):
            return False
        return math.isfinite(offset)

    def _unsupported_auto_decode_warning(self) -> str:
        mode = self._decode_mode.upper()
        if self._decode_mode == "sstv":
            return ("SSTV 自动解码需要下行调制声明：请在链路/档案中显式给出 "
                    "demod=fm/usb/lsb（SSB 还需实际载波偏移），不能把 cf32 原始 IQ "
                    "直接当 WAV 或按默认值猜解调；本次仅录制，不代表图像已解出")
        if self._decode_mode == "lrpt":
            return "LRPT 仅在过境自动结束且录音成功后提交离线解码；手动停止不自动解码"
        return (f"{mode} 自动解码尚未接入桌面接收状态机；本次只执行跟踪/录音，"
                "不代表图像或遥测已解出")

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

        decode_submitted = False
        recording = self._normalise_recording(recording_path)
        recording_path = recording.get("path")
        auto_modes = {"lrpt", "apt"}
        if self._sstv_decode_ready():
            auto_modes.add("sstv")
        can_submit = (reason == "pass_ended"
                      and self._decode_mode in auto_modes
                      and bool(recording_path)
                      and not (self._decode_mode == "apt"
                               and self._decode_status == "live_started"))
        if can_submit:
            block = self._auto_decode_block(recording)
            if block:
                self._decode_status = "decode_submit_failed"
                self._warnings.append(
                    f"{self._decode_mode.upper()} 录制已保存，但未自动提交解码：{block}")
            else:
                decode_args = [
                    str(recording_path), self._decode_mode, self._satellite,
                    float(recording["sample_rate_hz"]),
                ]
                if self._decode_mode == "sstv":
                    # 只在 SSTV 时追加显式解调参数，保持 APT/LRPT 回调签名不变。
                    decode_args += [self._decode_demod, self._decode_offset_hz]
                ok, value = self._call(
                    "decode_iq", self._decode_iq, *decode_args)
                if ok and value is not False:
                    decode_submitted = True
                    self._decode_status = "decode_submitted"
                    self._warnings.append(
                        f"已提交 {self._decode_mode.upper()} 离线解码；"
                        "这只表示任务已启动，不代表图像解码成功")
                else:
                    self._decode_status = "decode_submit_failed"
                    detail = "; ".join(self._errors[-1:]) if not ok else ""
                    self._warnings.append(
                        f"{self._decode_mode.upper()} 录制已保存，但自动解码未启动"
                        + (f"：{detail}" if detail else ""))
        elif self._decode_status == "live_started":
            self._decode_status = "live_stopped"
            self._warnings.append(
                "APT 实时解码已随接收停止；是否成功出图以解码器输出为准")
        elif (recording_path and self._decode_mode
              and self._decode_status != "decode_submit_failed"):
            self._decode_status = "recorded_only"
            if not any("尚未自动解码" in item for item in self._warnings):
                self._warnings.append(
                    f"录制已保存到 {recording_path}；本次任务尚未自动解码，"
                    "可按该下行的真实解调/解码工具另行处理")

        self._phase = "completed"
        result = {"ok": not self._errors, "code": "stopped", "reason": reason,
                  "satellite": self._satellite,
                  "recording_path": recording_path,
                  "recording": recording,
                  "decode_status": self._decode_status,
                  "decode_submitted": decode_submitted,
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
