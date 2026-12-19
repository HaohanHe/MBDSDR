# SPDX-License-Identifier: MIT
"""MBDSDR AI - 声卡音频输入枚举与录制（解调后的 RX 音频）

用途：把电脑声卡输入设备上的**解调后音频**录成 WAV。典型场景是
Xiegu G106C 经 DE-19 USB 声卡接电脑——电台输出的是解调后的 RX 音频，
不是 SDR IQ 基带；本模块只做「声卡输入 → 16-bit PCM WAV」这一件事。

安全红线：
- ``sounddevice`` 是可选依赖：导入失败时模块照常可导入，所有枚举返回
  空列表，录音返回 ``ok=False`` + 中文原因（含 pip 安装提示），**绝不伪造成功**；
- 所有 PortAudio 调用都包 try/except，无设备/打开失败不崩溃；
- 录音时长限定 0.5~300 秒，采样率 8000~192000 Hz，声道 1~2；
  采不到任何帧时返回 ``ok=False``（不写空 WAV 冒充成功）。

测试友好：``sd`` 为模块级引用，测试用 monkeypatch 注入假 sounddevice 即可；
``record_wav`` 按目标帧数循环读取（不依赖墙钟 sleep），假流立即返回帧时
测试在毫秒级完成。
"""

from __future__ import annotations

import logging
import math
import os
import time
from typing import Any, Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)

# sounddevice 是可选依赖：导入失败时整体降级，不抛异常（与 audio_out.py 同款策略）
try:  # pragma: no cover - 取决于运行环境
    import sounddevice as sd  # type: ignore
except Exception as e:  # pragma: no cover
    logger.debug("sounddevice 导入失败，声卡音频输入降级为不可用: %s", e)
    sd = None  # type: ignore

#: 与 sdr_tools 录制目录约定保持一致（~/.mbdsdr/recordings）
RECORDINGS_DIR = os.path.join(os.path.expanduser("~"), ".mbdsdr", "recordings")

MIN_SECONDS = 0.5
MAX_SECONDS = 300.0
DEFAULT_SAMPLE_RATE = 48000
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 192000
MAX_CHANNELS = 2

#: 单次 stream.read 的块长度（帧）。按帧循环而非墙钟，便于确定性测试。
_BLOCK_FRAMES = 4096

_PIP_HINT = "请先 pip install sounddevice（并确保系统有 PortAudio）"


def sd_available() -> bool:
    """声卡音频输入后端（sounddevice）是否可用。"""
    return sd is not None


def _fail(error: str, sample_rate: Any = DEFAULT_SAMPLE_RATE) -> Dict[str, Any]:
    return {
        "ok": False,
        "path": "",
        "frames": 0,
        "sample_rate": sample_rate,
        "duration_s": 0.0,
        "error": error,
    }


def _iter_devices(devs: Any) -> List[Any]:
    """把 sounddevice 的 DeviceList 安全转成 list（不可迭代时按索引取）。"""
    try:
        return list(devs)
    except Exception as e:  # noqa: BLE001 - DeviceList 不可迭代时退回按索引取
        logger.debug("设备表不可直接迭代，退回按索引取: %s", e)
        try:
            return [devs[i] for i in range(len(devs))]
        except Exception as e2:  # noqa: BLE001 - 两路都不通按空表
            logger.debug("设备表按索引取也失败，按空表返回: %s", e2)
            return []


def list_input_devices() -> List[Dict[str, Any]]:
    """枚举带输入通道的声卡设备。

    返回 ``[{index, name, max_input_channels, default_samplerate}, ...]``；
    sounddevice 未安装、查询失败或无输入设备时返回空列表（不造假设备）。
    """
    if sd is None:
        return []
    try:
        devs = sd.query_devices()
    except Exception as exc:  # noqa: BLE001 - 无 PortAudio/无设备不崩溃
        logger.warning("sounddevice.query_devices() 失败: %s", exc)
        return []
    result: List[Dict[str, Any]] = []
    for i, d in enumerate(_iter_devices(devs)):
        try:
            name = str(d.get("name", f"device-{i}"))
            in_ch = int(d.get("max_input_channels", 0) or 0)
            sr = float(d.get("default_samplerate", 0.0) or 0.0)
            idx = int(d.get("index", i))
        except Exception as e:  # noqa: BLE001 - 字段非法跳过该设备
            logger.debug("输入设备条目字段非法，跳过 index=%s: %s", i, e)
            continue
        if in_ch <= 0:
            continue
        result.append({
            "index": idx,
            "name": name,
            "max_input_channels": in_ch,
            "default_samplerate": sr,
        })
    return result


def _default_input_index() -> Optional[int]:
    """读取系统默认输入设备索引；不可用时返回 None（不造假）。"""
    if sd is None:
        return None
    try:
        default = sd.default.device  # (input_index, output_index)
        idx = int(default[0])
        return idx if idx >= 0 else None
    except Exception as exc:  # noqa: BLE001 - 默认设备字段缺失/非法按未设置
        logger.debug("读取默认输入设备失败: %s", exc)
        return None


def input_device_summary() -> str:
    """声卡输入设备的中文摘要文本（供 audio_input_list 工具输出）。"""
    if sd is None:
        return "\n".join([
            "=== 声卡音频输入设备 ===",
            f"未安装 sounddevice，无法枚举音频输入设备。{_PIP_HINT}。",
        ])
    devices = list_input_devices()
    lines = ["=== 声卡音频输入设备 ==="]
    if not devices:
        lines.append("未发现音频输入设备（请确认 DE-19 等 USB 声卡已连接且系统已识别）。")
        return "\n".join(lines)
    default_idx = _default_input_index()
    for dev in devices:
        mark = "（系统默认输入）" if dev["index"] == default_idx else ""
        lines.append(
            f"  [{dev['index']}] {dev['name']}{mark} - 输入通道 "
            f"{dev['max_input_channels']}，默认采样率 {dev['default_samplerate']:.0f} Hz"
        )
    lines.append("")
    lines.append("使用 audio_record 指定 device 索引录音（device=-1 走系统默认输入）。")
    return "\n".join(lines)


def _default_out_path() -> str:
    return os.path.join(RECORDINGS_DIR, time.strftime("audio_in_%Y%m%d_%H%M%S.wav"))


def record_wav(
    device_index: int = -1,
    seconds: float = 5.0,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = 1,
    out_path: Optional[str] = None,
    stop_event: Optional[Any] = None,
) -> Dict[str, Any]:
    """从声卡输入设备录制 float32 音频并写 16-bit PCM WAV（单声道默认）。

    Parameters
    ----------
    device_index : int
        输入设备索引；``-1`` 表示系统默认输入设备（对应 PortAudio device=None）。
    seconds : float
        录制时长，必须在 0.5~300 秒之间（越界诚实拒绝，不静默截断）。
    sample_rate : int
        采样率 Hz，8000~192000。
    channels : int
        声道数 1~2，默认 1（单声道）。
    out_path : str, optional
        输出 WAV 路径；默认落到 ``~/.mbdsdr/recordings/audio_in_时间戳.wav``。
    stop_event : threading.Event, optional
        置位时提前结束录制（已采到的帧正常写盘）。

    Returns
    -------
    dict
        ``{ok, path, frames, sample_rate, duration_s, error}``。
        失败时 ``ok=False``、``path=""``、``frames=0``，``error`` 为中文原因。
    """
    # ---------- 参数校验（诚实拒绝越界，不静默纠正） ----------
    if isinstance(device_index, bool) or not isinstance(device_index, (int, np.integer)):
        return _fail(f"device 必须为整数索引（-1 表示系统默认输入设备），收到 {device_index!r}")
    dev_idx = int(device_index)
    if dev_idx < -1:
        return _fail(f"device 索引必须 >= -1（-1=系统默认输入），收到 {dev_idx}")

    if isinstance(seconds, bool):
        return _fail(f"录音时长必须为 0.5~{MAX_SECONDS:.0f} 秒，收到 {seconds!r}")
    try:
        secs = float(seconds)
    except (TypeError, ValueError):
        return _fail(f"录音时长必须为数字（0.5~{MAX_SECONDS:.0f} 秒），收到 {seconds!r}")
    if not math.isfinite(secs) or secs < MIN_SECONDS or secs > MAX_SECONDS:
        return _fail(
            f"录音时长必须在 {MIN_SECONDS}~{MAX_SECONDS:.0f} 秒之间，收到 {seconds!r}"
        )

    try:
        sr = int(sample_rate)
    except (TypeError, ValueError):
        return _fail(f"采样率必须为整数 Hz（{MIN_SAMPLE_RATE}~{MAX_SAMPLE_RATE}），收到 {sample_rate!r}")
    if sr != sample_rate and not (isinstance(sample_rate, float) and sample_rate.is_integer()):
        return _fail(f"采样率必须为整数 Hz（{MIN_SAMPLE_RATE}~{MAX_SAMPLE_RATE}），收到 {sample_rate!r}")
    if sr < MIN_SAMPLE_RATE or sr > MAX_SAMPLE_RATE:
        return _fail(
            f"采样率必须在 {MIN_SAMPLE_RATE}~{MAX_SAMPLE_RATE} Hz 之间，收到 {sr}"
        )

    try:
        ch = int(channels)
    except (TypeError, ValueError):
        return _fail(f"声道数必须为 1 或 {MAX_CHANNELS}，收到 {channels!r}")
    if ch < 1 or ch > MAX_CHANNELS or (isinstance(channels, float) and not channels.is_integer()):
        return _fail(f"声道数必须为 1 或 {MAX_CHANNELS}，收到 {channels!r}")

    if sd is None:
        return _fail(f"未安装 sounddevice，无法录音。{_PIP_HINT}。", sample_rate=sr)

    # ---------- 输出路径 ----------
    target_path = os.path.expanduser(str(out_path)) if out_path else _default_out_path()
    try:
        parent = os.path.dirname(os.path.abspath(target_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        return _fail(f"无法创建录音输出目录（{target_path}）: {exc}", sample_rate=sr)

    # ---------- 采集（按目标帧数循环；with 保证流在任意退出路径关闭） ----------
    target_frames = int(round(secs * sr))
    device_arg: Optional[int] = None if dev_idx < 0 else dev_idx
    chunks: List[np.ndarray] = []
    total = 0
    try:
        with sd.InputStream(
            samplerate=float(sr),
            channels=ch,
            device=device_arg,
            dtype="float32",
        ) as stream:
            while total < target_frames:
                if stop_event is not None and stop_event.is_set():
                    break
                want = min(_BLOCK_FRAMES, target_frames - total)
                raw = stream.read(want)
                data = raw[0] if isinstance(raw, tuple) else raw
                arr = np.asarray(data, dtype=np.float32)
                if arr.ndim == 1:
                    arr = arr.reshape(-1, 1)
                if arr.ndim != 2:
                    raise ValueError(f"音频流返回了非二维数据 shape={arr.shape}")
                if arr.shape[1] != ch:
                    raise ValueError(
                        f"音频流返回声道数 {arr.shape[1]} 与请求 {ch} 不符"
                    )
                got = int(arr.shape[0])
                if got <= 0:
                    break
                remaining = target_frames - total
                if got > remaining:
                    arr = arr[:remaining]
                    got = remaining
                chunks.append(arr)
                total += got
    except Exception as exc:  # noqa: BLE001 - PortAudio 打开/读取失败诚实返回
        logger.warning("声卡录音失败（device=%s）: %s", dev_idx, exc)
        return _fail(
            f"打开或读取音频输入设备失败（device={dev_idx}）: {exc}；"
            f"请确认设备索引正确（audio_input_list）且未被其他程序占用",
            sample_rate=sr,
        )

    if total == 0 or not chunks:
        return _fail("未采到音频数据（设备无输入或格式不匹配）", sample_rate=sr)

    # ---------- 写 16-bit PCM WAV（与仓内一致：clip 到 ±1 后 ×32767） ----------
    samples = np.concatenate(chunks, axis=0).astype(np.float32, copy=False)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    frames = int(samples.shape[0])
    try:
        import wave
        with wave.open(target_path, "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.reshape(-1).tobytes())
    except Exception as exc:  # noqa: BLE001 - 写盘失败诚实返回
        logger.warning("写入 WAV 失败（%s）: %s", target_path, exc)
        return _fail(f"写入 WAV 失败（{target_path}）: {exc}", sample_rate=sr)

    return {
        "ok": True,
        "path": target_path,
        "frames": frames,
        "sample_rate": sr,
        "duration_s": frames / float(sr),
        "error": "",
    }


__all__ = [
    "list_input_devices",
    "input_device_summary",
    "record_wav",
    "sd_available",
    "RECORDINGS_DIR",
    "MIN_SECONDS",
    "MAX_SECONDS",
    "DEFAULT_SAMPLE_RATE",
]
