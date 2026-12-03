# SPDX-License-Identifier: MIT
"""统一观测会话：识别 -> 指向 -> 接收录制 -> APT/SSTV 解码。

薄编排层，不替代原子能力。写操作只经 :class:`ToolExecutor` 的共享
``ToolCallGate``；硬件缺失、无样本、解码失败均返回 ToolResult 错误信封，
绝不构造模拟观测结果。依赖均可注入，测试无需硬件。
"""
from __future__ import annotations

import json
import math
import os
import time
import wave
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Optional

import numpy as np

from .tool_registry import ToolRegistry, ToolResult


OBSERVATION_TOOLS = (
    "observation_identify_target",
    "observation_point_target",
    "observation_tune_and_record",
    "observation_decode_product",
)
OBSERVATION_DOMAIN = "观测会话"


class SessionState(str, Enum):
    NEW = "new"
    IDENTIFIED = "identified"
    POINTED = "pointed"
    RECORDED = "recorded"
    COMPLETE = "complete"
    FAILED = "failed"


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _result(name: str, success: bool, data: Dict[str, Any], *,
            error: str = "", content: str = "", args: Optional[dict] = None) -> ToolResult:
    payload = _json_safe(data)
    return ToolResult(
        success=success, tool_name=name, args=args or {},
        content=content or json.dumps(payload, ensure_ascii=False, default=str),
        data=payload, error=error,
        next_step="" if success else (payload.get("suggestion") or "请修正参数或恢复设备后重试。"),
    )


def _error(name: str, code: str, message: str, args: Optional[dict] = None,
           **extra: Any) -> ToolResult:
    return _result(name, False, {"error": code, "message": message,
                                 "suggestion": "检查设备连接、输入与确认授权后重试。", **extra},
                   error=code, content=message, args=args)


def _finite(value: Any, key: str, args: dict) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} 必须是有限数值") from None
    if not math.isfinite(number):
        raise ValueError(f"{key} 必须是有限数值")
    return number


class ToolExecutor:
    """Agent/MCP 共用薄执行器：先安全门，再分发到 registry。"""

    def __init__(self, registry: ToolRegistry, gate: Any = None, *,
                 domain: str = OBSERVATION_DOMAIN):
        self.registry = registry
        self.gate = gate
        if self.gate is None:
            from .core.mcp_server import ToolCallGate
            self.gate = ToolCallGate(source="observation_session")

    def check_gate(self, name: str, args: dict, is_write: bool):
        rejection, _ = self.gate.check(name, args, is_write, domain=OBSERVATION_DOMAIN)
        if rejection:
            return ToolResult(
                success=False, content=str(rejection.get("error") or "写操作被拒绝"),
                tool_name=name, args=args,
                error=str(rejection.get("code") or rejection.get("outcome") or "gated"),
                data=_json_safe(rejection),
                next_step=str(rejection.get("hint") or "请经外部确认通道签发 confirm_token。"),
            )
        return None

    def call(self, name: str, args: Optional[dict] = None) -> ToolResult:
        args = dict(args or {})
        resolved = self.registry.resolve_tool_name(name)
        # observation_* 的注册 handler 自身过门；外层再门会重复消费一次性 token。
        if resolved in OBSERVATION_TOOLS:
            return self.registry.call(resolved, args)
        write = self.registry.is_write_tool(resolved)
        if write:
            gated = self.check_gate(resolved, args, True)
            if gated is not None:
                return gated
        return self.registry.call(resolved, args)


@dataclass
class ObservationSession:
    """一个会话只保留一个目标与一条真实录制产物链。"""

    registry: ToolRegistry
    sdr: Any = None
    gimbal: Any = None
    gnss: Any = None
    identifier: Optional[Callable[[dict], dict]] = None
    decoder: Optional[Callable[[str, dict], dict]] = None
    recorder_factory: Any = None
    executor: Optional[ToolExecutor] = None
    state: SessionState = SessionState.NEW
    target: Dict[str, Any] = field(default_factory=dict)
    artifacts: Dict[str, Any] = field(default_factory=dict)
    history: list = field(default_factory=list)
    last_error: str = ""

    def __post_init__(self) -> None:
        if self.executor is None:
            self.executor = ToolExecutor(self.registry)
        if self.recorder_factory is None:
            from .recorder import IQRecorder
            self.recorder_factory = IQRecorder

    def _finish(self, name: str, result: ToolResult) -> ToolResult:
        self.history.append({"tool": name, "success": result.success,
                             "state": self.state.value, "error": result.error})
        self.last_error = result.error
        if not result.success:
            self.state = SessionState.FAILED
        return result

    def call(self, name: str, args: Optional[dict] = None) -> ToolResult:
        """已注册 observation_* 工具入口；write 在本层过门，MCP 直调方法则复用外层门。"""
        args = dict(args or {})
        short = name.removeprefix("observation_")
        if short == "identify_target":
            return self.identify_target(args)
        write = short in ("point_target", "tune_and_record", "decode_product")
        if write:
            gated = self.executor.check_gate(name, args, True)
            if gated is not None:
                # 未获确认是调用被拒，不是观测失败；保留可恢复的会话状态。
                self.history.append({"tool": name, "success": False,
                                     "state": self.state.value, "error": gated.error})
                return gated
        try:
            if short == "point_target":
                result = self.point_target(args)
            elif short == "tune_and_record":
                result = self.tune_and_record(args)
            elif short == "decode_product":
                result = self.decode_product(args)
            else:
                result = _error(name, "unknown_observation_step", f"未知观测步骤: {name}", args)
        except Exception as exc:  # 所有步骤统一错误信封
            result = _error(name, "observation_failed", f"观测步骤失败: {exc}", args)
        return self._finish(name, result)

    def identify_target(self, args: dict) -> ToolResult:
        name = "observation_identify_target"
        args = dict(args or {})
        try:
            for key in ("azimuth_deg", "elevation_deg", "frequency_hz"):
                if args.get(key) is not None:
                    args[key] = _finite(args[key], key, args)
            satellite = str(args.get("satellite_name") or "").strip()
            identified: Dict[str, Any] = {}
            if self.identifier is not None:
                identified = dict(self.identifier(dict(args)))
            elif satellite:
                from .sat_links import load_sat_link
                try:
                    identified = load_sat_link(satellite)
                except (KeyError, ValueError, FileNotFoundError):
                    identified = {}
            if not identified and not all(
                    args.get(k) is not None for k in ("azimuth_deg", "elevation_deg", "frequency_hz")):
                return self._finish(name, _error(
                    name, "target_not_identified",
                    "未提供可识别目标；需要 satellite_name 或完整方位/仰角/频率。", args))
            fix = None
            if self.gnss is not None:
                get_fix = getattr(self.gnss, "get_fix", None)
                if callable(get_fix):
                    fix = get_fix()
            self.target = {**identified, **{k: v for k, v in args.items() if k != "confirm_token"}}
            self.target["gnss_fix"] = fix
            self.state = SessionState.IDENTIFIED
            return self._finish(name, _result(name, True, {
                "state": self.state.value, "target": self.target,
                "gnss_available": fix is not None,
            }, args=args))
        except Exception as exc:
            return self._finish(name, _error(name, "identification_failed", f"目标识别失败: {exc}", args))

    def point_target(self, args: dict) -> ToolResult:
        name = "observation_point_target"
        args = dict(args or {})
        if self.state is not SessionState.IDENTIFIED:
            return _error(name, "invalid_session_state", "指向前必须先成功识别目标。", args,
                          state=self.state.value)
        gimbal = self.gimbal
        if gimbal is None or not getattr(getattr(gimbal, "status", None), "connected", False):
            return _error(name, "hardware_unavailable", "云台未连接，不能执行指向。", args,
                          state=self.state.value)
        try:
            az = args.get("azimuth_deg", self.target.get("azimuth_deg"))
            el = args.get("elevation_deg", self.target.get("elevation_deg"))
            if az is None or el is None:
                return _error(name, "pointing_unavailable", "目标没有可用方位/仰角，无法指向。", args)
            result = gimbal.point_to(float(az), float(el))
            if not result.get("dispatched"):
                return _error(name, "pointing_failed", str(result.get("error") or "云台未确认执行。"),
                              args, backend_result=result)
            self.state = SessionState.POINTED
            self.target.update({"azimuth_deg": float(az), "elevation_deg": float(el)})
            return _result(name, True, {"state": self.state.value, "pointing": result}, args=args)
        except Exception as exc:
            return _error(name, "pointing_failed", f"云台指向失败: {exc}", args)

    def _sdr_backend(self):
        if self.sdr is None:
            return None
        return getattr(self.sdr, "_backend", self.sdr)

    def _sdr_connected(self) -> bool:
        if self.sdr is None:
            return False
        check = getattr(self.sdr, "is_connected", None)
        if callable(check):
            return bool(check())
        status = getattr(self.sdr, "status", None)
        return bool(getattr(status, "connected", False))

    def tune_and_record(self, args: dict) -> ToolResult:
        name = "observation_tune_and_record"
        args = dict(args or {})
        if self.state is not SessionState.POINTED:
            return _error(name, "invalid_session_state", "接收录制前必须先完成指向。", args,
                          state=self.state.value)
        if not self._sdr_connected():
            return _error(name, "hardware_unavailable", "SDR 未连接，不能调谐或录制。", args,
                          state=self.state.value)
        output_path = str(args.get("output_path") or "").strip()
        if not output_path:
            return _error(name, "invalid_argument", "录制必须提供 output_path。", args)
        try:
            duration = _finite(args.get("duration_s", 5.0), "duration_s", args)
            if not 0.1 <= duration <= 30.0:
                raise ValueError("duration_s 必须在 [0.1, 30.0] 秒内")
            backend = self._sdr_backend()
            frequency = _finite(args.get("frequency_hz", self.target.get("frequency_hz")),
                                "frequency_hz", args)
            if not hasattr(backend, "set_frequency"):
                return _error(name, "hardware_unavailable", "当前 SDR 后端不支持调谐。", args)
            if not backend.set_frequency(frequency):
                return _error(name, "tuning_failed", "SDR 未确认频率下发。", args)
            sample_rate = float(backend.get_sample_rate())
            gain = _finite(args.get("gain_db", getattr(getattr(backend, "status", None),
                                                       "gain_db", 0.0)), "gain_db", args)
            recorder = self.recorder_factory(
                output_path, sample_rate, frequency, gain,
                device=str(getattr(getattr(backend, "device", None), "name", "")),
                driver=str(getattr(getattr(backend, "device", None), "device_type", "")),
            )
            if not recorder.open():
                return _error(name, "recording_failed", "录制文件打开失败。", args,
                              recorder_error=getattr(recorder, "last_error", ""))
            wanted = max(1, int(duration * sample_rate))
            received = 0
            chunks = []
            deadline = time.monotonic() + duration + 1.0
            from .analog_demod import demod_analog
            mode = str(args.get("demod_mode") or "am").lower()
            if mode not in ("am", "fm"):
                recorder.close()
                return _error(name, "invalid_argument", "当前切片解调模式仅支持 am/fm。", args)
            while received < wanted and time.monotonic() < deadline:
                iq = backend.read_samples(min(65536, wanted - received))
                if iq is None or len(iq) == 0:
                    break
                iq = np.asarray(iq, dtype=np.complex64)
                chunks.append(iq)
                written = recorder.write(iq)
                if written != len(iq):
                    break
                received += written
            meta_path = recorder.close()
            if received == 0:
                return _error(name, "no_samples", "SDR 未返回真实样本，未生成有效录制。", args)
            if recorder.state == "failed":
                return _error(name, "recording_failed", "录制写入失败，产物不完整。", args,
                              recorder_error=getattr(recorder, "last_error", ""))
            audio_path = ""
            audio_error = ""
            try:
                audio = demod_analog(np.concatenate(chunks), sample_rate, mode=mode)
                samples = np.asarray(audio["audio"], dtype=np.float32)
                if samples.size:
                    audio_path = os.path.splitext(recorder.data_path)[0] + ".wav"
                    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
                    with wave.open(audio_path, "wb") as wav:
                        wav.setnchannels(1)
                        wav.setsampwidth(2)
                        wav.setframerate(int(audio["sample_rate"]))
                        wav.writeframes(pcm.tobytes())
                else:
                    audio_error = "解调返回空音频"
            except Exception as exc:
                audio_error = str(exc)
            self.state = SessionState.RECORDED
            self.target["frequency_hz"] = frequency
            self.artifacts = {"iq_path": recorder.data_path, "iq_meta_path": meta_path,
                              "audio_path": audio_path or None, "samples": received,
                              "sample_rate_hz": sample_rate, "duration_s": received / sample_rate,
                              "demod_mode": mode, "audio_error": audio_error or None}
            return _result(name, True, {"state": self.state.value, "artifacts": self.artifacts,
                                        "audio_available": bool(audio_path)}, args=args)
        except Exception as exc:
            return _error(name, "recording_failed", f"调谐/录制失败: {exc}", args)

    def decode_product(self, args: dict) -> ToolResult:
        name = "observation_decode_product"
        args = dict(args or {})
        audio_path = str(args.get("audio_path") or self.artifacts.get("audio_path") or "")
        if not audio_path or not os.path.isfile(audio_path):
            return _error(name, "product_unavailable", "没有可解码的真实音频产物。", args,
                          state=self.state.value)
        kind = str(args.get("decode_kind") or "apt").lower()
        if kind not in ("apt", "sstv"):
            return _error(name, "invalid_argument", "decode_kind 仅支持 apt/sstv。", args)
        output_path = str(args.get("output_path") or "").strip() or None
        try:
            if self.decoder is not None:
                decoded = self.decoder(kind, {"audio_path": audio_path, "output_path": output_path})
            elif kind == "sstv":
                from .sstv_decoder import decode_sstv
                decoded = decode_sstv(audio_path, output_path)
            else:
                from .noaa_apt_lite import decode_apt, save_apt_png
                with wave.open(audio_path, "rb") as wav:
                    rate = wav.getframerate()
                    samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
                decoded = decode_apt(samples.astype(np.float64) / 32768.0, rate)
                if decoded.get("apt_present") and output_path:
                    saved = save_apt_png(decoded, os.path.splitext(output_path)[0])
                    decoded["output_path"] = saved["combo"]
            if not decoded or decoded.get("error") or decoded.get("success") is False or (
                    kind == "apt" and not decoded.get("apt_present")):
                return _error(name, "decode_failed", "解码器未从真实音频解出有效产品。", args,
                              decoder_result=decoded or {})
            decoded = _json_safe(decoded)
            self.state = SessionState.COMPLETE
            self.artifacts["product"] = decoded
            return _result(name, True, {"state": self.state.value, "decode_kind": kind,
                                        "product": decoded}, args=args)
        except Exception as exc:
            return _error(name, "decode_failed", f"产品解码失败: {exc}", args)

    def snapshot(self) -> Dict[str, Any]:
        return _json_safe({"state": self.state.value, "target": self.target,
                           "artifacts": self.artifacts, "history": self.history,
                           "last_error": self.last_error})


def register_observation_tools(registry: ToolRegistry, session: ObservationSession) -> None:
    """注册最小观测工具集；名称、schema 与域目录保持一致。"""
    common = {"output_path": {"type": "string", "description": "真实产物路径"},
              "confirm_token": {"type": "string", "description": "外部确认通道签发的一次性 token"}}
    specs = {
        "observation_identify_target": (
            "识别观测目标并建立会话（只读）；可带卫星名或完整方位/仰角/频率。",
            {"satellite_name": {"type": "string"}, "azimuth_deg": {"type": "number"},
             "elevation_deg": {"type": "number"}, "frequency_hz": {"type": "number"}}, [], False),
        "observation_point_target": (
            "云台指向已识别目标（写操作，需外部确认）。",
            {"azimuth_deg": {"type": "number"}, "elevation_deg": {"type": "number"},
             **common}, [], True),
        "observation_tune_and_record": (
            "调谐 SDR 并有界录制 IQ/解调音频（写操作，需外部确认）。",
            {"output_path": common["output_path"], "duration_s": {"type": "number"},
             "frequency_hz": {"type": "number"}, "gain_db": {"type": "number"},
             "demod_mode": {"type": "string", "enum": ["am", "fm"]},
             "confirm_token": common["confirm_token"]}, ["output_path"], True),
        "observation_decode_product": (
            "解码会话真实音频为 APT/SSTV 产品；指定 output_path 时落盘（写操作，需外部确认）。",
            {"decode_kind": {"type": "string", "enum": ["apt", "sstv"]},
             "audio_path": {"type": "string"}, **common}, [], True),
    }
    for name, (description, properties, required, write) in specs.items():
        registry.register(name, description,
                          {"type": "object", "properties": properties, "required": required},
                          lambda args, n=name: session.call(n, args),
                          category=OBSERVATION_DOMAIN, write=write)
