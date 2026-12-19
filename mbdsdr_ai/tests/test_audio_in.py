# SPDX-License-Identifier: MIT
"""
声卡音频输入录制行为测试（mbdsdr_ai/audio_in.py + sdr_tools 两个工具）
=====================================================================

覆盖：
  * sounddevice 缺失：枚举返回 []，录音诚实失败（含 pip 安装提示）；
  * 设备枚举把 query_devices 映射为 {index,name,max_input_channels,default_samplerate}；
  * record_wav 用假 InputStream（上下文管理器、立即返回确定性帧）写出合法
    16-bit PCM WAV，采样率/声道/帧数/峰值可核验，流在退出后关闭；
  * out_path 被尊重、嵌套目录自动创建；默认路径落在录音目录；
  * 非法 seconds / 参数诚实拒绝且不打开流；
  * 零数据流 -> ok=False「未采到音频数据」且不生成文件；
  * 打开流异常诚实失败；
  * 工具处理器 _audio_input_list / _audio_record 输出格式与成败语义；
  * _radio_connect 行为不受本次改动影响。

运行：
    python -m pytest mbdsdr_ai/tests/test_audio_in.py -q
"""
from __future__ import annotations

import wave
from types import SimpleNamespace

import numpy as np
import pytest

import mbdsdr_ai.audio_in as audio_in


# ---------------------------------------------------------------- 假 sounddevice

class FakeInputStream:
    """最小 InputStream 替身：上下文管理器 + read(n) 立即返回确定性帧。"""

    def __init__(self, samplerate=48000, channels=1, device=None, dtype="float32",
                 amplitude=0.5, mode="constant", total_frames=None):
        self.samplerate = samplerate
        self.channels = channels
        self.device = device
        self.dtype = dtype
        self.amplitude = amplitude
        self.mode = mode
        self.total_frames = total_frames
        self.entered = False
        self.closed = False
        self.reads = 0
        self._offset = 0

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def read(self, frames):
        self.reads += 1
        n = int(frames)
        if self.total_frames is not None:
            n = max(0, min(n, self.total_frames - self._offset))
        if n <= 0:
            return np.zeros((0, self.channels), dtype=np.float32), False
        if self.mode == "sine":
            idx = np.arange(self._offset, self._offset + n, dtype=np.float64)
            sig = (self.amplitude
                   * np.sin(2.0 * np.pi * 1000.0 * idx / float(self.samplerate))
                   ).astype(np.float32)
            data = np.repeat(sig.reshape(-1, 1), self.channels, axis=1)
        else:
            data = np.full((n, self.channels), self.amplitude, dtype=np.float32)
        self._offset += n
        return data, False


class FakeSoundDevice:
    """假 sounddevice 模块：query_devices / default / InputStream。"""

    def __init__(self, devices=None, default_input=0, stream_factory=None):
        self.devices = devices if devices is not None else [
            {"name": "DE-19 USB Audio", "max_input_channels": 1,
             "default_samplerate": 48000.0},
            {"name": "Speakers", "max_input_channels": 0,
             "max_output_channels": 2, "default_samplerate": 44100.0},
            {"name": "Built-in Mic", "max_input_channels": 2,
             "default_samplerate": 44100.0},
        ]
        self.default = SimpleNamespace(device=(default_input, 2))
        self.stream_factory = stream_factory
        self.created_streams = []
        self.open_error = None

    def query_devices(self, device=None):
        if device is not None:
            return self.devices[int(device)]
        return self.devices

    def InputStream(self, samplerate=48000, channels=1, device=None,
                    dtype="float32", **kwargs):
        if self.open_error is not None:
            raise self.open_error
        if self.stream_factory is not None:
            stream = self.stream_factory(samplerate=samplerate, channels=channels,
                                         device=device, dtype=dtype)
        else:
            stream = FakeInputStream(samplerate=samplerate, channels=channels,
                                     device=device, dtype=dtype)
        self.created_streams.append(stream)
        return stream


@pytest.fixture
def fake_sd(monkeypatch):
    fake = FakeSoundDevice()
    monkeypatch.setattr(audio_in, "sd", fake)
    return fake


# ---------------------------------------------------------------- sounddevice 缺失

def test_missing_sounddevice_lists_empty_and_record_fails_honestly(
        monkeypatch, tmp_path):
    monkeypatch.setattr(audio_in, "sd", None)
    assert audio_in.sd_available() is False
    assert audio_in.list_input_devices() == []

    summary = audio_in.input_device_summary()
    assert "未安装 sounddevice" in summary
    assert "pip install sounddevice" in summary

    out = tmp_path / "should_not_exist.wav"
    res = audio_in.record_wav(device_index=0, seconds=1.0, out_path=str(out))
    assert res["ok"] is False
    assert res["path"] == ""
    assert res["frames"] == 0
    assert res["duration_s"] == 0.0
    assert "未安装 sounddevice" in res["error"]
    assert "pip install sounddevice" in res["error"]
    assert not out.exists()


# ---------------------------------------------------------------- 设备枚举

def test_list_input_devices_maps_dicts_and_skips_output_only(fake_sd):
    assert audio_in.sd_available() is True
    devs = audio_in.list_input_devices()
    assert devs == [
        {"index": 0, "name": "DE-19 USB Audio", "max_input_channels": 1,
         "default_samplerate": 48000.0},
        {"index": 2, "name": "Built-in Mic", "max_input_channels": 2,
         "default_samplerate": 44100.0},
    ]


def test_list_input_devices_query_failure_returns_empty(monkeypatch, fake_sd):
    def boom():
        raise RuntimeError("PortAudio not initialized")

    monkeypatch.setattr(fake_sd, "query_devices", boom)
    assert audio_in.list_input_devices() == []
    summary = audio_in.input_device_summary()
    assert "未发现音频输入设备" in summary


def test_input_device_summary_marks_default_and_lists(fake_sd):
    summary = audio_in.input_device_summary()
    assert "=== 声卡音频输入设备 ===" in summary
    assert "[0] DE-19 USB Audio（系统默认输入）" in summary
    assert "[2] Built-in Mic" in summary
    assert "input_channels" not in summary
    assert "输入通道 1" in summary
    assert "48000 Hz" in summary
    assert "audio_record" in summary


# ---------------------------------------------------------------- 录音写 WAV

def test_record_wav_writes_valid_pcm_wav(fake_sd, tmp_path):
    out = tmp_path / "rx.wav"
    res = audio_in.record_wav(
        device_index=0, seconds=0.5, sample_rate=48000, channels=1,
        out_path=str(out))
    assert res["ok"] is True
    assert res["path"] == str(out)
    assert res["frames"] == 24000
    assert res["sample_rate"] == 48000
    assert res["duration_s"] == pytest.approx(0.5)
    assert res["error"] == ""

    stream = fake_sd.created_streams[0]
    assert stream.entered is True and stream.closed is True
    assert stream.device == 0
    assert stream.samplerate == 48000.0
    assert stream.channels == 1
    assert stream.dtype == "float32"

    with wave.open(str(out), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 48000
        assert wf.getnframes() == 24000
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype="<i2")
    assert pcm.shape == (24000,)
    # 常数 0.5 -> 0.5*32767=16383.5 -> int16 截断为 16383
    assert int(np.max(np.abs(pcm.astype(np.int32)))) == 16383


def test_record_wav_clips_to_full_scale(monkeypatch, tmp_path):
    fake = FakeSoundDevice(stream_factory=lambda **kw: FakeInputStream(
        **kw, amplitude=2.0, mode="constant"))
    monkeypatch.setattr(audio_in, "sd", fake)
    out = tmp_path / "clip.wav"
    res = audio_in.record_wav(device_index=0, seconds=0.5, out_path=str(out))
    assert res["ok"] is True
    with wave.open(str(out), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype="<i2")
    assert int(np.max(pcm)) == 32767
    assert int(np.min(pcm)) == 32767


def test_record_wav_sine_signal_peak(fake_sd, tmp_path):
    fake_sd.stream_factory = lambda **kw: FakeInputStream(
        **kw, amplitude=0.25, mode="sine")
    out = tmp_path / "sine.wav"
    res = audio_in.record_wav(
        device_index=2, seconds=0.5, channels=2, out_path=str(out))
    assert res["ok"] is True
    assert res["frames"] == 24000
    stream = fake_sd.created_streams[0]
    assert stream.channels == 2 and stream.closed is True
    with wave.open(str(out), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getnframes() == 24000
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype="<i2").reshape(-1, 2)
    peak = int(np.max(np.abs(pcm.astype(np.int32))))
    assert 0.25 * 32767 - 20 <= peak <= 0.25 * 32767 + 20
    # 立体声两声道都要有真实信号（不是只写单声道）
    assert int(np.max(np.abs(pcm[:, 1].astype(np.int32)))) > 0


def test_record_wav_respects_out_path_and_creates_parent_dirs(fake_sd, tmp_path):
    out = tmp_path / "nested" / "deeper" / "my_capture.wav"
    res = audio_in.record_wav(
        device_index=0, seconds=0.5, sample_rate=16000, out_path=str(out))
    assert res["ok"] is True
    assert res["path"] == str(out)
    assert out.is_file()
    assert out.parent.is_dir()
    assert fake_sd.created_streams[0].samplerate == 16000.0


def test_record_wav_default_path_uses_recordings_dir(fake_sd, monkeypatch, tmp_path):
    monkeypatch.setattr(audio_in, "RECORDINGS_DIR", str(tmp_path))
    res = audio_in.record_wav(device_index=-1, seconds=0.5)
    assert res["ok"] is True
    saved = tmp_path / res["path"].split("\\")[-1].split("/")[-1]
    assert saved.is_file()
    assert saved.name.startswith("audio_in_") and saved.name.endswith(".wav")
    # device=-1 走系统默认输入（PortAudio device=None）
    assert fake_sd.created_streams[0].device is None


# ---------------------------------------------------------------- 参数与异常诚实路径

@pytest.mark.parametrize("seconds", [0.4, 0.0, -1, 300.1, float("nan"),
                                     float("inf"), "abc", None])
def test_record_wav_invalid_seconds_rejected(fake_sd, tmp_path, seconds):
    out = tmp_path / "bad.wav"
    res = audio_in.record_wav(device_index=0, seconds=seconds, out_path=str(out))
    assert res["ok"] is False
    assert res["path"] == "" and res["frames"] == 0
    assert "录音时长" in res["error"]
    assert fake_sd.created_streams == []
    assert not out.exists()


@pytest.mark.parametrize("bad", [
    {"device_index": "x"}, {"device_index": -2},
    {"sample_rate": 1000}, {"sample_rate": 999999},
    {"channels": 0}, {"channels": 3},
])
def test_record_wav_invalid_params_rejected(fake_sd, tmp_path, bad):
    kwargs = {"device_index": 0, "seconds": 0.5,
              "out_path": str(tmp_path / "bad.wav")}
    kwargs.update(bad)
    res = audio_in.record_wav(**kwargs)
    assert res["ok"] is False
    assert fake_sd.created_streams == []


def test_record_wav_zero_data_stream_fails_honestly(monkeypatch, tmp_path):
    fake = FakeSoundDevice(stream_factory=lambda **kw: FakeInputStream(
        **kw, total_frames=0))
    monkeypatch.setattr(audio_in, "sd", fake)
    out = tmp_path / "empty.wav"
    res = audio_in.record_wav(device_index=0, seconds=0.5, out_path=str(out))
    assert res["ok"] is False
    assert res["frames"] == 0
    assert res["path"] == ""
    assert res["error"] == "未采到音频数据（设备无输入或格式不匹配）"
    assert not out.exists()
    assert fake.created_streams[0].closed is True


def test_record_wav_open_failure_returns_honest_error(fake_sd, tmp_path):
    fake_sd.open_error = RuntimeError("Invalid device 7")
    out = tmp_path / "fail.wav"
    res = audio_in.record_wav(device_index=7, seconds=0.5, out_path=str(out))
    assert res["ok"] is False
    assert res["path"] == ""
    assert res["frames"] == 0
    assert "打开或读取音频输入设备失败" in res["error"]
    assert "Invalid device 7" in res["error"]
    assert not out.exists()


# ---------------------------------------------------------------- 工具处理器

def _register_agent():
    from mbdsdr_ai.sdr_backend import SDRBackendManager
    from mbdsdr_ai.sdr_tools import register_sdr_tools
    from mbdsdr_ai.tool_registry import ToolRegistry

    class _Agent:
        pass

    ag = _Agent()
    ag.tool_registry = ToolRegistry()
    ag.sdr_manager = SDRBackendManager()
    register_sdr_tools(ag)
    return ag


def test_audio_tools_registered_with_schemas():
    ag = _register_agent()
    names = ag.tool_registry.tools
    assert "audio_input_list" in names
    assert "audio_record" in names

    lst = names["audio_input_list"]
    assert lst["category"] == "radio_control"
    assert lst["definition"]["function"]["parameters"]["required"] == []

    rec = names["audio_record"]
    assert rec["category"] == "radio_control"
    params = rec["definition"]["function"]["parameters"]
    assert params["required"] == []
    assert set(params["properties"]) == {"device", "seconds", "sample_rate", "out_path"}
    assert params["properties"]["device"]["default"] == -1
    assert params["properties"]["seconds"]["default"] == 5
    assert params["properties"]["sample_rate"]["default"] == 48000


def test_audio_input_list_handler_honest_empty_and_with_devices(
        monkeypatch, fake_sd):
    from mbdsdr_ai import sdr_tools

    monkeypatch.setattr(audio_in, "sd", None)
    empty = sdr_tools._audio_input_list({})
    assert "未安装 sounddevice" in empty

    monkeypatch.setattr(audio_in, "sd", fake_sd)
    listed = sdr_tools._audio_input_list({})
    assert "DE-19 USB Audio" in listed
    assert "[0]" in listed and "[2]" in listed


def test_audio_record_handler_formats_success(monkeypatch, fake_sd, tmp_path):
    from mbdsdr_ai import sdr_tools

    out = tmp_path / "handler.wav"
    res = sdr_tools._audio_record({
        "device": 0, "seconds": 0.5, "sample_rate": 16000,
        "out_path": str(out),
    })
    assert res.success is True
    assert "=== 声卡音频录音 ===" in res.content
    assert "设备索引: 0" in res.content
    assert f"文件: {out}" in res.content
    assert "采样率: 16000 Hz" in res.content
    assert "帧数: 8000" in res.content
    assert "时长: 0.500 秒" in res.content
    assert "状态: 已保存" in res.content
    assert res.data["audio_path"] == str(out)
    assert res.data["frames"] == 8000
    assert out.is_file()


def test_audio_record_handler_formats_failure(monkeypatch, tmp_path):
    from mbdsdr_ai import sdr_tools

    monkeypatch.setattr(audio_in, "sd", None)
    out = tmp_path / "fail.wav"
    res = sdr_tools._audio_record({
        "device": 0, "seconds": 1, "out_path": str(out),
    })
    assert res.success is False
    assert "=== 声卡音频录音 ===" in res.content
    assert "状态: 失败" in res.content
    assert "未安装 sounddevice" in res.content
    assert "pip install sounddevice" in res.error
    assert res.data == {}
    assert not out.exists()


def test_audio_record_handler_rejects_bad_device_type():
    from mbdsdr_ai import sdr_tools

    res = sdr_tools._audio_record({"device": "not-an-int"})
    assert res.success is False
    assert "device 必须为整数索引" in res.content


def test_radio_connect_still_passes_ptt_method(monkeypatch):
    from mbdsdr_ai import radio_control, sdr_tools

    captured = {}

    class DummyRadio:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.ptt_method = kwargs.get("ptt_method", "cat")

        def connect(self):
            return False

    monkeypatch.setattr(radio_control, "RadioCAT", DummyRadio)
    monkeypatch.setattr(sdr_tools, "_radio_instance", None)
    out = sdr_tools._radio_connect(
        {"port": "COM-FAKE", "model": "g106c", "ptt_method": "rts"})
    assert captured["ptt_method"] == "rts"
    assert captured["port"] == "COM-FAKE"
    assert "PTT 方式: rts" in out
