# SPDX-License-Identifier: MIT
"""观测中途事件接入时间轴：录制/调谐/增益/解码命中/读空 → 档案与 SigMF。

这些断言钉的是「时间轴只记录真实发生的事件」：
  * 未录制时不得凭空记事件（否则下次录制会带着一段没发生过的观测过程）；
  * 调谐/增益只在值真的变了才记，失败路径不留痕；
  * 读空是设备真的没给样本，必须如实带上持续时长与后端原因；
  * SigMF annotations 的 ``core:sample_start`` 必须落在真实样本数范围内；
  * 超限只追加一条 ``timeline_truncated``，不静默丢失也不无限增长。

全部使用真实文件落盘与真实线程；假后端只伪造「设备返回什么样本」，不伪造
事件产物本身。
"""
import json
import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

import mbdsdr_ai.core.controller as controller_mod  # noqa: E402
from mbdsdr_ai.core.controller import (  # noqa: E402
    SDRController,
    _decode_message_is_hit,
)
from mbdsdr_ai.observation_record import (  # noqa: E402
    ObservationRecord,
    make_event,
    normalize_timeline,
)


class _CountingBackend:
    """有限、确定产出的假后端；记录真实返回样点及读取线程。

    ``gate_first`` 让解码器的第一次 direct read 停在设备调用内，用来证明
    start_recording 的 fan-out 发布会等这次读完成，之后不再有解码线程抢读。
    所有等待都是 Event/条件轮询的死锁保护，不用墙钟推算录音样本数。
    """

    def __init__(self, *, block=1024, max_reads=32, gate_first=False,
                 gate_pump=False):
        self.last_read_reason = None
        self._block = int(block)
        self.max_reads = int(max_reads)
        self._gate_first = bool(gate_first)
        self._gate_pump = bool(gate_pump)
        self.first_read_started = threading.Event()
        self.release_first = threading.Event()
        self.pump_read_started = threading.Event()
        self.release_pump = threading.Event()
        self._lock = threading.Lock()
        self.reads = 0
        self.produced_samples = 0
        self.read_log = []
        self.produced_by_thread = {}

    def read_samples(self, n):
        name = threading.current_thread().name
        with self._lock:
            index = self.reads
            self.reads += 1
        if self._gate_pump and name == "recorder-pump":
            self.pump_read_started.set()
            if not self.release_pump.wait(5.0):
                return None
        if index == 0 and self._gate_first:
            self.first_read_started.set()
            if not self.release_first.wait(5.0):
                return None
        if index >= self.max_reads:
            self.last_read_reason = {"code": "read_timeout", "timeout_s": 0.1}
            return None
        self.last_read_reason = None
        chunk = np.full(self._block, index + 1, dtype=np.complex64)
        with self._lock:
            self.produced_samples += int(chunk.size)
            self.read_log.append((name, int(chunk.size)))
            self.produced_by_thread[name] = (
                self.produced_by_thread.get(name, 0) + int(chunk.size))
        return chunk

    def snapshot(self):
        with self._lock:
            return {
                "reads": self.reads,
                "produced_samples": self.produced_samples,
                "read_log": list(self.read_log),
                "produced_by_thread": dict(self.produced_by_thread),
            }

    def set_frequency(self, hz):
        return True

    def set_gain(self, db):
        return True

    def set_sample_rate(self, sr):
        return True


class _FakeBackend:
    """最小假后端：只实现控制器读样本/设参数用的面。

    样本是真实 numpy 数组（不是伪造的登记数据），``empty_reads`` 用来模拟
    设备有界读超时返回 None。``last_read_reason`` 提供后端原因，供读空事件
    如实带上。
    """

    def __init__(self, *, empty_reads=0, block=1024):
        self.last_read_reason = None
        self._empty_reads = int(empty_reads)
        self._block = int(block)
        self.reads = 0

    def read_samples(self, n):
        self.reads += 1
        if self.reads <= self._empty_reads:
            self.last_read_reason = {"code": "read_timeout", "timeout_s": 0.1}
            time.sleep(0.005)
            return None
        self.last_read_reason = None
        time.sleep(0.002)
        return np.zeros(self._block, dtype=np.complex64)

    def set_frequency(self, hz):
        return True

    def set_gain(self, db):
        return True

    def set_sample_rate(self, sr):
        return True


def _attach(ctrl, backend, *, freq=100_000_000.0, gain=0.0):
    """把假后端接到控制器上（不碰真实 USB / 真实设备枚举）。"""
    ctrl._connected = True
    ctrl._backend = backend
    ctrl._sample_rate = 2_400_000.0
    ctrl._freq_hz = float(freq)
    ctrl._gain_db = float(gain)


def _events(ctrl):
    with ctrl._recording_events_lock:
        return list(ctrl._recording_events)


def _wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


@pytest.fixture()
def ctrl():
    c = SDRController()
    yield c
    # start_recording 会开真线程，任何断言失败也必须收尾。
    if c._recorder is not None:
        c.stop_recording()
    c._stop_all_decoders()


def test_tune_and_gain_become_ordered_timeline_events(tmp_path, ctrl):
    """录制中途改频率/增益必须是独立事件，且时间轴首尾是起止事件。"""
    _attach(ctrl, _FakeBackend())
    result = ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert result.get("recording") is True, result
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0), \
        "假后端必须真的写出样本，否则档案不会生成"

    assert ctrl.set_frequency(101_100_000.0) is True
    assert ctrl.set_gain(12.5) is True
    result = ctrl.stop_recording()
    assert result["meta_path"], "录制必须真的落盘 meta"
    assert result.get("observation_record"), result.get("observation_error")

    data = json.loads(open(result["observation_record"], encoding="utf-8").read())
    timeline = data["timeline"]
    assert timeline[0]["kind"] == "record_start"
    assert timeline[-1]["kind"] == "record_stop"
    kinds = [e["kind"] for e in timeline]
    assert "tune" in kinds and "gain" in kinds, kinds
    # 起录期间的事件必须夹在中间，而不是被排序挤到两端
    assert kinds.index("tune") not in (0, len(kinds) - 1)

    tune = next(e for e in timeline if e["kind"] == "tune")
    assert tune["detail"]["from_hz"] == pytest.approx(100_000_000.0)
    assert tune["detail"]["to_hz"] == pytest.approx(101_100_000.0)
    gain = next(e for e in timeline if e["kind"] == "gain")
    assert gain["detail"]["to_db"] == pytest.approx(12.5)

    stamps = [e["utc"] for e in timeline]
    assert stamps == sorted(stamps), "时间轴必须按 utc 升序"


def test_note_event_ignored_when_not_recording(tmp_path, ctrl):
    """未录制时记事件必须返回 False，且不污染下一次录制的时间轴。

    否则下一次录制的档案里会躺着一段从未发生的观测过程（假数据）。
    """
    assert ctrl.note_observation_event(
        "tune", {"from_hz": 1.0, "to_hz": 2.0}) is False
    assert ctrl.note_observation_event("   ") is False
    assert ctrl._recording_events == [], "未录制不得留下任何事件"

    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)
    assert [e["kind"] for e in _events(ctrl)] == ["record_start"], \
        "上一次「未录制」的事件不得混进本轮录制"
    ctrl.stop_recording()


def test_streaming_decode_hit_is_recorded(tmp_path, ctrl, monkeypatch):
    """流式解码命中必须接进时间轴（假的是解码函数，不是产品数据）。"""
    message = {"icao": "abcdef", "callsign": "TEST123", "alt": 32000}
    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn",
        staticmethod(lambda dt: (lambda iq, fs, params: [dict(message)])))

    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)

    handle = ctrl.start_decoder("adsb")
    try:
        events = _wait_until(
            lambda: (lambda evs: evs if any(
                e["kind"] == "decode_hit" for e in evs) else None)(_events(ctrl)),
            timeout=8.0)
        assert events, "流式解码命中必须写进时间轴"
    finally:
        ctrl.stop_decoder(handle)
        ctrl.stop_recording()

    hits = [e for e in events if e["kind"] == "decode_hit"]
    assert hits[0]["detail"]["count"] >= 1
    assert hits[0]["detail"]["decoder"] == "adsb"
    assert hits[0]["detail"]["first"]["icao"] == "abcdef"


def _archived_timeline(result):
    """读取停止录制后落盘的观测档案时间轴。"""
    assert result.get("observation_record"), result.get("observation_error")
    data = json.loads(open(result["observation_record"], encoding="utf-8").read())
    return data["timeline"]


def test_close_opened_backend_requires_close_only_for_real_resources():
    from types import SimpleNamespace

    from mbdsdr_ai.core.controller import _close_opened_backend

    _close_opened_backend(_CountingBackend())
    with pytest.raises(AttributeError, match="有句柄/占用痕迹"):
        _close_opened_backend(SimpleNamespace(_sdr=object()))


def test_decode_hits_not_recorded_when_decoder_reports_miss(
        tmp_path, ctrl, monkeypatch):
    """解码器自报「没解出」（rds_present=False）不得记成 decode_hit。

    真机回归：录 rds 12 秒写出 246 条 detail 全为
    ``{"rds_present": false, "reason": "too_short"}`` 的「命中」，
    把时间轴刷爆且全是假事件。
    """
    miss = {"rds_present": False, "reason": "too_short"}
    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn",
        staticmethod(lambda dt: (lambda iq, fs, params: dict(miss))))

    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)

    handle = ctrl.start_decoder("rds")
    try:
        time.sleep(1.5)
    finally:
        ctrl.stop_decoder(handle)
        result = ctrl.stop_recording()

    hits = [e for e in _archived_timeline(result) if e["kind"] == "decode_hit"]
    assert hits == [], f"未命中不是观测事件，时间轴不得有任何 decode_hit: {hits[:3]}"


def test_decode_hits_are_aggregated_not_flooded(tmp_path, ctrl, monkeypatch):
    """同一解码器的真命中必须聚合：事件数受限，但条数不得丢。"""
    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn",
        staticmethod(lambda dt: (lambda iq, fs, params: [{"icao": "abc"}] * 3)))

    _attach(ctrl, _FakeBackend(block=256))
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)

    handle = ctrl.start_decoder("adsb")
    try:
        time.sleep(1.2)
    finally:
        ctrl.stop_decoder(handle)
        result = ctrl.stop_recording()

    hits = [e for e in _archived_timeline(result) if e["kind"] == "decode_hit"]
    assert hits, "真命中必须写进时间轴"
    assert len(hits) <= 3, f"1.2 s 内的命中必须聚合，实际 {len(hits)} 条"
    assert sum(e["detail"]["count"] for e in hits) >= 3, "聚合不得丢条数"
    assert all(e["detail"]["decoder"] == "adsb" for e in hits)


def test_pending_decode_hits_flushed_before_stop(tmp_path, ctrl, monkeypatch):
    """stop_recording 前的 flush：最后不到 1 秒的命中不得丢。"""
    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn",
        staticmethod(lambda dt: (lambda iq, fs, params: [{"icao": "abc"}])))

    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)

    handle = ctrl.start_decoder("adsb")
    try:
        # 首条命中立刻发；随后间隔内的命中留在 pending，等 stop 前 flush。
        assert _wait_until(
            lambda: ctrl._decode_hit_pending.get("adsb", {}).get("pending", 0) > 0,
            timeout=3.0), "间隔内的命中应留在 pending"
    finally:
        ctrl.stop_decoder(handle)
        result = ctrl.stop_recording()

    hits = [e for e in _archived_timeline(result) if e["kind"] == "decode_hit"]
    assert hits, "flush 的命中必须进入归档时间轴"
    assert sum(e["detail"]["count"] for e in hits) >= 2


def test_pending_hits_cleared_when_recording_starts(tmp_path, ctrl):
    """录制开始前解码线程攒下的命中不得算进本次观测。

    否则档案里的第一条 ``decode_hit`` 会多出几条录制外发生的命中——那正是
    「给没发生的观测过程记账」，与无产物不导出同一口径。
    """
    ctrl._decode_hit_pending = {
        "adsb": {"pending": 5, "last_emit": 0.0, "first": {"icao": "old"}}
    }
    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert ctrl._decode_hit_pending == {}, "新一轮录制必须清空未发聚合"
    ctrl.stop_recording()


def test_decode_message_is_hit_contract():
    """命中判定只排除解码器自报的未命中/错误形态。"""
    assert _decode_message_is_hit({}) is False
    assert _decode_message_is_hit("x") is False
    assert _decode_message_is_hit({"error": "boom"}) is False
    assert _decode_message_is_hit({"success": False}) is False
    assert _decode_message_is_hit({"rds_present": False}) is False
    assert _decode_message_is_hit({"rds_present": True, "pi_hex": "1234"}) is True
    assert _decode_message_is_hit({"icao": "abc"}) is True


def test_read_gap_is_recorded_with_reason(tmp_path, ctrl):
    """设备空读必须如实记成 read_gap（持续时长/次数/后端原因）。"""
    _attach(ctrl, _FakeBackend(empty_reads=2))
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))

    gap = _wait_until(
        lambda: next((e for e in _events(ctrl) if e["kind"] == "read_gap"), None),
        timeout=8.0)
    ctrl.stop_recording()
    assert gap is not None, "连续空读后恢复取样本时必须记录一次 read_gap"
    assert gap["detail"]["empty_reads"] >= 1
    assert gap["detail"]["duration_s"] >= 0
    assert gap["detail"]["reason"]["code"] == "read_timeout", \
        "后端给出的原因必须原样带上，不能编一个"


def test_sigmf_meta_carries_tune_annotation(tmp_path, ctrl):
    """SigMF annotations 的样本偏移必须落在真实样本范围内。"""
    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)
    assert ctrl.set_frequency(102_400_000.0) is True
    result = ctrl.stop_recording()

    meta = json.loads(open(result["meta_path"], encoding="utf-8").read())
    total = meta["global"]["core:total_num_samples"]
    assert total > 0
    annotations = meta["annotations"]
    assert annotations, "录制中有事件就必须写 annotations"

    tune = next(a for a in annotations if a["core:label"] == "tune")
    assert isinstance(tune["core:sample_start"], int)
    assert 0 <= tune["core:sample_start"] <= total
    assert tune["mbdsdr:kind"] == "tune"
    assert json.loads(tune["core:comment"])["to_hz"] == 102_400_000.0


def test_timeline_truncation_happens_once(tmp_path, ctrl, monkeypatch):
    """超限只追加一条 timeline_truncated：既不静默丢光，也不无限增长。"""
    monkeypatch.setattr(controller_mod, "MAX_TIMELINE_EVENTS", 3)
    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    for i in range(6):
        ctrl.note_observation_event(
            "tune", {"from_hz": float(i), "to_hz": float(i + 1)})

    events = _events(ctrl)
    ctrl.stop_recording()
    truncated = [e for e in events if e["kind"] == "timeline_truncated"]
    assert len(truncated) == 1, "只允许一条 timeline_truncated"
    assert truncated[0]["detail"]["max_events"] == 3


def test_events_carry_sample_index_and_annotations_use_it(tmp_path, ctrl):
    """事件落点用真实样本索引，SigMF annotations 直接用它。

    回归背景（2026-11-20 真机）：录制期间另起流式解码线程会分流设备读，
    12 s 只写进 3.5 s 的样本；此时「墙上时钟 × 采样率」算出的偏移会全部
    撞到文件末尾，回放时对不上。样本索引才是能 seek 的量。
    """
    _attach(ctrl, _FakeBackend())
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    assert _wait_until(lambda: ctrl.get_recording_status().get("samples", 0) > 0)
    assert ctrl.set_frequency(101_100_000.0) is True
    result = ctrl.stop_recording()

    timeline = json.loads(
        open(result["observation_record"], encoding="utf-8").read())["timeline"]
    offsets = [e.get("samples") for e in timeline]
    assert all(isinstance(o, int) for o in offsets), offsets
    assert offsets[0] == 0, "record_start 必须锚在文件第 0 个样本"
    assert offsets == sorted(offsets), "样本索引必须单调不减"
    assert offsets[-1] == result["samples"], "record_stop 必须锚在文件末尾"

    meta = json.loads(open(result["meta_path"], encoding="utf-8").read())
    total = meta["global"]["core:total_num_samples"]
    tune = next(a for a in meta["annotations"] if a["core:label"] == "tune")
    tune_event = next(e for e in timeline if e["kind"] == "tune")
    assert tune["core:sample_start"] == min(tune_event["samples"], total), \
        "annotation 偏移必须与事件样本索引一致"


def test_decoder_shared_samples_are_disclosed(tmp_path, ctrl, monkeypatch):
    """录制期解码不再分流设备读：录音样本数与泵实际产出逐样本相等。

    解码器在录制开始前已存在，且第一次 direct read 被事件门控在设备调用内。
    start_recording 必须等该读完成再发布 fan-out；发布后后端读取线程只能是
    recorder-pump。正常 fan-out 复制不是分流，档案字段如实为 0 且无“分流”说明。
    """
    decode_inputs = []

    def decode(iq, fs, params):
        decode_inputs.append(int(iq[0].real))
        return [{"icao": "abc", "sample": float(iq[0].real)}]

    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn", staticmethod(lambda dt: decode))
    backend = _CountingBackend(block=8192, max_reads=32, gate_first=True,
                               gate_pump=True)
    _attach(ctrl, backend)
    handle = ctrl.start_decoder("adsb")
    state = ctrl._decoders[handle]
    assert backend.first_read_started.wait(5.0), "解码器应先进入 direct read"

    started = []
    start_errors = []
    start_attempted = threading.Event()
    recording_lock = ctrl._recording_lock

    class _ObservedRecordingLock:
        def __enter__(self):
            if threading.current_thread().name == "test-start-recording":
                start_attempted.set()
            recording_lock.acquire()

        def __exit__(self, exc_type, exc, tb):
            recording_lock.release()

    ctrl._recording_lock = _ObservedRecordingLock()

    def start():
        try:
            started.append(ctrl.start_recording(str(tmp_path / "cap.sigmf-data")))
        except Exception as exc:  # pragma: no cover - 失败时原样带回断言
            start_errors.append(exc)

    starter = threading.Thread(target=start, name="test-start-recording")
    starter.start()
    assert start_attempted.wait(5.0), "start_recording 应尝试进入录制生命周期锁"
    active_while_direct_read = ctrl._recording_active
    backend.release_first.set()
    starter.join(5.0)
    assert not starter.is_alive(), "start_recording 被 direct read 卡住"
    assert not start_errors, start_errors
    opened = os.path.exists(tmp_path / "cap.sigmf-data")
    assert opened and started and started[0].get("recording") is True, started
    assert active_while_direct_read is False, "direct read 未完成前不能发布 fan-out"

    # pump 先停在设备调用外，等旧解码器完成订阅后再放行，避免有限假后端
    # 在订阅发布前瞬间产出完毕（真机是持续流，测试用事件精确模拟这个前提）。
    assert backend.pump_read_started.wait(5.0)
    assert _wait_until(lambda: state.get("subscription") is not None), \
        "录制前已存在的解码器必须切换到 fan-out 订阅"
    # 清掉录制开始前那次 direct-read 命中，之后必须收到 fan-out 样本。
    state["messages"].clear()
    read_start = len(backend.snapshot()["read_log"])
    backend.release_pump.set()

    def drained_and_decoded():
        snap = backend.snapshot()
        rec = ctrl._recorder
        pump_samples = snap["produced_by_thread"].get("recorder-pump", 0)
        direct_value_max = ((snap["produced_samples"] - pump_samples)
                            // backend._block)
        return (any(message.get("sample", 0) > direct_value_max
                    for message in state["messages"])
                and snap["reads"] >= backend.max_reads
                and rec is not None and rec.n_samples == pump_samples)

    try:
        assert _wait_until(drained_and_decoded, timeout=5.0), \
            ("解码器必须收到 fan-out 样本，且录音必须完整追上泵产出; "
             "snapshot=%r recorded=%r messages=%r stopped=%r cursor=%r produced=%r "
             "decode_count=%d last=%r" % (
                 backend.snapshot(), getattr(ctrl._recorder, "n_samples", None),
                 list(state["messages"]), state["stop"].is_set(),
                 getattr(state.get("subscription"), "read_seq", None),
                 getattr(ctrl._decoder_fanout, "_produced", None),
                 len(decode_inputs), decode_inputs[-5:]))
    finally:
        ctrl.stop_decoder(handle)
        result = ctrl.stop_recording()

    snap = backend.snapshot()
    pump_samples = snap["produced_by_thread"].get("recorder-pump", 0)
    assert result["samples"] == pump_samples, \
        "录音样本数必须等于 recorder-pump 从后端实际取得的样本数"
    assert snap["produced_samples"] == result["samples"] + sum(
        count for name, count in snap["produced_by_thread"].items()
        if name != "recorder-pump"), "录制开始前的 direct read 单独记账"
    assert snap["read_log"][read_start:], "录制发布后泵必须继续真实读后端"
    assert all(name == "recorder-pump" for name, _ in snap["read_log"][read_start:]), \
        "录制发布后解码线程不得再直接读后端"
    assert decode_inputs and state["messages"], "解码器必须确实产生命中"
    assert ctrl._decoder_samples_read == 0
    assert result["decoder_shared_samples"] == 0
    assert result["decoder_fanout_dropped"] == []

    data = json.loads(open(result["observation_record"], encoding="utf-8").read())
    assert data["result"]["decoder_shared_samples"] == 0
    assert data["result"]["decoder_fanout_dropped"] == []
    assert not any("分流" in note for note in data["notes"]), data["notes"]
    assert any(event["kind"] == "decode_hit" for event in data["timeline"])


def test_multiple_decoders_share_recording_without_losing_samples(
        tmp_path, ctrl, monkeypatch):
    """两个解码器各有独立订阅/游标，均收到数据且录音仍与泵产出相等。"""

    def decode(iq, fs, params):
        return [{"icao": params["name"], "sample": float(iq[0].real)}]

    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn", staticmethod(lambda dt: decode))
    backend = _CountingBackend(block=8192, max_reads=24, gate_pump=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    first = ctrl.start_decoder("adsb", {"name": "first"})
    second = ctrl.start_decoder("rds", {"name": "second"})
    states = {handle: ctrl._decoders[handle] for handle in (first, second)}
    assert backend.pump_read_started.wait(5.0)
    assert all(state.get("subscription") is not None
               for state in states.values()), "每个 decoder 都应有独立订阅"
    backend.release_pump.set()

    def both_decoded_and_drained():
        snap = backend.snapshot()
        rec = ctrl._recorder
        return (all(state["messages"] for state in states.values())
                and snap["reads"] >= backend.max_reads and rec is not None
                and rec.n_samples == snap["produced_by_thread"].get(
                    "recorder-pump", 0))

    try:
        assert _wait_until(both_decoded_and_drained, timeout=5.0), \
            "两个订阅者都必须收到样本，录音不能等待慢订阅者"
    finally:
        ctrl.stop_decoder(first)
        ctrl.stop_decoder(second)
        result = ctrl.stop_recording()

    snap = backend.snapshot()
    assert result["samples"] == snap["produced_samples"] == \
        snap["produced_by_thread"]["recorder-pump"]
    assert all(state["messages"] for state in states.values())
    assert all(message["sample"] > 0
               for state in states.values() for message in state["messages"])
    assert result["decoder_fanout_dropped"] == []
    assert result["decoder_shared_samples"] == 0


def test_slow_decoder_overrun_is_counted_without_hurting_recording(
        tmp_path, ctrl, monkeypatch):
    """慢订阅者被 ring 覆盖时只丢自己的样本，证据进入 stop 结果与档案。"""
    monkeypatch.setattr(controller_mod, "DECODER_FANOUT_RING_SAMPLES", 16384)
    slow_entered = threading.Event()
    release_slow = threading.Event()

    def decode(iq, fs, params):
        if params.get("slow"):
            slow_entered.set()
            release_slow.wait(5.0)
        return []

    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn", staticmethod(lambda dt: decode))
    backend = _CountingBackend(block=8192, max_reads=10, gate_pump=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    handle = ctrl.start_decoder("adsb", {"slow": True})
    state = ctrl._decoders[handle]
    ring = ctrl._decoder_fanout
    assert backend.pump_read_started.wait(5.0)
    assert state.get("subscription") is not None
    backend.release_pump.set()
    assert slow_entered.wait(5.0), "慢解码器应已消费第一块并进入可控背压"

    def overrun_and_drained():
        snap = backend.snapshot()
        rec = ctrl._recorder
        dropped = ring.dropped_by_subscriber()
        return (any(item["handle"] == handle and item["dropped_samples"] > 0
                    for item in dropped)
                and snap["reads"] >= backend.max_reads and rec is not None
                and rec.n_samples == snap["produced_samples"])

    try:
        assert _wait_until(overrun_and_drained, timeout=5.0), \
            ("慢订阅者应触发覆盖，同时泵必须继续写完整录音",
             backend.snapshot(), getattr(ctrl._recorder, "n_samples", None),
             ring.dropped_by_subscriber(), ring.capacity())
        assert ctrl.stop_decoder(handle) is True
        assert handle not in ring.subscriber_handles(), "退订必须立即清理订阅"
        result = ctrl.stop_recording()
    finally:
        release_slow.set()

    state["thread"].join(5.0)
    assert not state["thread"].is_alive(), "停止后解码线程不得悬挂"
    snap = backend.snapshot()
    assert result["samples"] == snap["produced_samples"], \
        "订阅者覆盖丢样绝不能影响录音文件完整性"
    dropped = {item["handle"]: item for item in result["decoder_fanout_dropped"]}
    assert dropped[handle]["type"] == "adsb"
    assert dropped[handle]["dropped_samples"] > 0
    assert result["decoder_shared_samples"] == 0

    data = json.loads(open(result["observation_record"], encoding="utf-8").read())
    assert data["result"]["decoder_fanout_dropped"] == \
        result["decoder_fanout_dropped"]
    assert any("fan-out" in note and "覆盖" in note for note in data["notes"])
    assert not any("分流" in note for note in data["notes"])


def test_stop_recording_closes_ring_wakes_decoder_and_leaves_no_pump(
        tmp_path, ctrl):
    """停止录制必须关闭 ring、唤醒等待者，并回收 pump 与订阅。"""
    backend = _CountingBackend(max_reads=0)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    handle = ctrl.start_decoder("adsb")
    state = ctrl._decoders[handle]
    ring = ctrl._decoder_fanout
    sub = state["subscription"]
    pump = ctrl._recorder_thread
    assert sub is not None and handle in ring.subscriber_handles()

    result = ctrl.stop_recording()
    assert result["recording"] is False
    assert ring.subscriber_handles() == ()
    assert ring._closed is True and sub.closed is True
    assert ctrl._decoder_fanout is None and ctrl._recorder_thread is None
    assert pump is not None and not pump.is_alive(), "停止录制不得留下 pump 线程"
    assert ctrl.stop_decoder(handle) is True
    state["thread"].join(5.0)
    assert not state["thread"].is_alive(), "ring 关闭后解码线程必须能退出"


def test_disconnect_closes_fanout_and_cleans_decoder(tmp_path, ctrl):
    """断开时同样关闭 ring、唤醒订阅者，并回收 pump/解码线程。"""
    backend = _CountingBackend(max_reads=0)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    handle = ctrl.start_decoder("adsb")
    state = ctrl._decoders[handle]
    ring = ctrl._decoder_fanout
    sub = state["subscription"]
    pump = ctrl._recorder_thread

    ctrl.disconnect()
    assert ctrl._backend is None and ctrl._connected is False
    assert ctrl._decoder_fanout is None and ctrl._decoders == {}
    assert ring._closed is True and sub.closed is True
    assert ring.subscriber_handles() == ()
    assert not pump.is_alive() and ctrl._recorder_thread is None
    state["thread"].join(5.0)
    assert not state["thread"].is_alive(), "断开后解码线程不得悬挂"


def test_stop_waits_for_inflight_pump_before_decoders_read_directly(
        tmp_path, ctrl):
    """pump 超时未退出时保留单读者生命周期，不能提前放解码器直读后端。"""
    backend = _CountingBackend(block=8192, max_reads=1, gate_pump=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    handle = ctrl.start_decoder("adsb")
    state = ctrl._decoders[handle]
    pump = ctrl._recorder_thread
    assert backend.pump_read_started.wait(5.0), "pump 应停在在途设备读"

    stopped = []
    stopper = threading.Thread(
        target=lambda: stopped.append(ctrl.stop_recording()), name="test-stop")
    stopper.start()
    try:
        stopper.join(5.0)
        assert not stopper.is_alive(), "释放在途读前 stop 必须完成收尾"
        assert stopped and stopped[0]["samples"] == 0
        assert ctrl._recording_active is True, \
            "在途 pump 退出前不能宣告单读者生命周期结束"
        assert ctrl._recorder_thread is pump and pump.is_alive(), \
            "join 超时后必须保留 pump 引用，供后续收尸与互斥"
        assert not any(name != "recorder-pump"
                       for name in backend.snapshot()["produced_by_thread"]), \
            "pump 仍在设备读时，解码线程不得恢复 direct read"
        blocked = ctrl.start_recording(str(tmp_path / "next.sigmf-data"))
        assert blocked.get("error") == "recorder_stopping", blocked
        assert not (tmp_path / "next.sigmf-data").exists()
    finally:
        backend.release_pump.set()
        ctrl.stop_decoder(handle)

    assert _wait_until(
        lambda: not ctrl._recording_active and ctrl._recorder_thread is None), \
        "在途 pump 返回后必须自动释放单读者生命周期"
    state["thread"].join(5.0)
    assert not state["thread"].is_alive(), "停止后解码线程不得悬挂"
    assert not pump.is_alive()
    assert not any(name != "recorder-pump"
                   for name in backend.snapshot()["produced_by_thread"])


def test_late_pump_read_after_stop_is_not_written(tmp_path, ctrl):
    """stop 后迟到的最后一次在途读不得写已关闭录制器。"""
    backend = _CountingBackend(block=8192, max_reads=1, gate_first=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "cap.sigmf-data"))
    pump = ctrl._recorder_thread
    assert backend.first_read_started.wait(5.0), "pump 应停在在途设备读"

    stopped = []
    stopper = threading.Thread(
        target=lambda: stopped.append(ctrl.stop_recording()), name="test-stop")
    stopper.start()
    assert _wait_until(
        lambda: ctrl._recorder_stop.is_set() and ctrl._decoder_fanout is None), \
        "stop 应先关闭 fan-out 生命周期"
    backend.release_first.set()
    stopper.join(5.0)
    assert not stopper.is_alive(), "释放在途读后 stop 必须完成"
    assert stopped and stopped[0]["samples"] == 0, \
        "stop 后才返回的块不能进入录音文件"
    assert backend.produced_samples == 8192, "在途读确实返回过，但不能冒充已录音"
    assert not pump.is_alive() and ctrl._recorder_thread is None


def test_concurrent_starts_cannot_replace_recording_generation(
        tmp_path, ctrl, monkeypatch):
    """两个并发 start 只能有一代发布成功，失败代不得留下打开的录制器。"""
    from mbdsdr_ai.recorder import IQRecorder

    original_open = IQRecorder.open
    opened = []
    opened_lock = threading.Lock()
    first_open_started = threading.Event()
    second_open_started = threading.Event()
    release_first = threading.Event()

    def gated_open(rec):
        with opened_lock:
            opened.append(rec)
            first = len(opened) == 1
        if first:
            first_open_started.set()
            if not release_first.wait(5.0):
                return False
        else:
            second_open_started.set()
        return original_open(rec)

    monkeypatch.setattr(IQRecorder, "open", gated_open)
    _attach(ctrl, _CountingBackend(max_reads=0))
    results = {}
    errors = []
    first = threading.Thread(
        target=lambda: results.setdefault(
            "first", ctrl.start_recording(str(tmp_path / "first.sigmf-data"))),
        name="test-first-start",
    )
    second_attempted = threading.Event()

    def start_second():
        second_attempted.set()
        try:
            results["second"] = ctrl.start_recording(
                str(tmp_path / "second.sigmf-data"))
        except Exception as exc:  # pragma: no cover - 原样带回断言
            errors.append(exc)

    second = threading.Thread(target=start_second, name="test-second-start")
    first.start()
    try:
        assert first_open_started.wait(5.0), "第一代应停在录制器打开边界"
        second.start()
        assert second_attempted.wait(5.0)
        # 旧实现会让第二路穿过生命周期锁并打开第二代；修复后它必须等待。
        second_open_started.wait(1.0)
        release_first.set()
        first.join(5.0)
        second.join(5.0)
        assert not first.is_alive() and not second.is_alive()
        assert not errors, errors
        assert sum(bool(item.get("recording")) for item in results.values()) == 1, \
            results
        rejected = next(item for item in results.values()
                        if not item.get("recording"))
        assert rejected.get("error") == "already_recording", rejected
        assert len(opened) == 1, "失败代不应创建并打开第二个录制器"
    finally:
        release_first.set()
        first.join(5.0)
        if second.ident is not None:
            second.join(5.0)
        ctrl.stop_recording()
        for rec in opened:
            if rec._fp is not None:
                rec.close()
    assert all(rec._fp is None for rec in opened), "任何一代都不得泄漏文件句柄"


def test_stop_cannot_close_a_new_recording_started_in_its_lock_gap(
        tmp_path, ctrl, monkeypatch):
    """旧 stop 跨过锁间隙后，不得 join、关闭或清掉新一代录制。"""
    from mbdsdr_ai.recorder import IQRecorder

    backend = _CountingBackend(block=8192, max_reads=1, gate_pump=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "old.sigmf-data"))
    old_rec = ctrl._recorder
    old_pump = ctrl._recorder_thread
    assert backend.pump_read_started.wait(5.0)

    gap_entered = threading.Event()
    release_gap = threading.Event()
    recording_lock = ctrl._recording_lock

    class _GapAfterFirstRelease:
        def __init__(self):
            self.local = threading.local()

        def __enter__(self):
            recording_lock.acquire()
            self.local.depth = getattr(self.local, "depth", 0) + 1

        def __exit__(self, exc_type, exc, tb):
            recording_lock.release()
            self.local.depth -= 1
            if (threading.current_thread().name == "test-stop-gap"
                    and self.local.depth == 0 and not gap_entered.is_set()):
                gap_entered.set()
                if not release_gap.wait(5.0):
                    raise TimeoutError("测试未释放 stop 锁间隙")

    ctrl._recording_lock = _GapAfterFirstRelease()
    stopped = []
    stopper = threading.Thread(
        target=lambda: stopped.append(ctrl.stop_recording()),
        name="test-stop-gap",
    )
    stopper.start()
    assert gap_entered.wait(5.0), "stop 应停在首次释放生命周期锁之后"
    backend.release_pump.set()
    assert _wait_until(
        lambda: ctrl._recorder_thread is None and not old_pump.is_alive()), \
        "旧 pump 必须先退出，才能复现旧 stop 读取新线程的间隙"

    original_open = IQRecorder.open
    next_open_started = threading.Event()
    next_opened = []

    def observed_open(rec):
        next_opened.append(rec)
        next_open_started.set()
        return original_open(rec)

    monkeypatch.setattr(IQRecorder, "open", observed_open)
    started = []
    starter = threading.Thread(
        target=lambda: started.append(
            ctrl.start_recording(str(tmp_path / "new.sigmf-data"))),
        name="test-next-start",
    )
    starter.start()
    try:
        # 旧实现会趁 stop 暂停打开新一代；修复后 start 必须等 stop 完成。
        entered_old_gap = next_open_started.wait(1.0)
        if entered_old_gap:
            assert _wait_until(lambda: ctrl._recorder is not old_rec), \
                "第二代应已发布，才能暴露旧 stop 的跨代收尾"
        release_gap.set()
        stopper.join(5.0)
        starter.join(5.0)
        assert not stopper.is_alive() and not starter.is_alive()
        assert stopped and started and started[0].get("recording") is True
        assert stopped[0]["meta_path"] == old_rec.meta_path, \
            "旧 stop 必须只落旧录制器的 meta"
        assert len(next_opened) == 1
        new_rec = next_opened[0]
        assert ctrl._recorder is new_rec and new_rec._fp is not None, \
            "旧 stop 不得关闭新一代录制器"
        assert ctrl._recording_active is True and ctrl._recorder_thread.is_alive()
    finally:
        release_gap.set()
        stopper.join(5.0)
        starter.join(5.0)
        ctrl.stop_recording()
        for rec in [old_rec, *next_opened]:
            if rec._fp is not None:
                rec.close()


def test_inflight_decode_from_old_recording_cannot_pollute_new_timeline(
        tmp_path, ctrl, monkeypatch):
    """旧代 decode_fn 在 stop/start 之后才返回时，命中不得进入新时间轴。"""
    decode_entered = threading.Event()
    release_decode = threading.Event()
    old_result_recorded = threading.Event()

    def decode(iq, fs, params):
        decode_entered.set()
        if not release_decode.wait(5.0):
            return []
        return [{"icao": "old", "sample": float(iq[0].real)}]

    monkeypatch.setattr(
        SDRController, "_resolve_decode_fn", staticmethod(lambda dt: decode))
    original_record = ctrl._record_decode_hits

    def observed_record(*args, **kwargs):
        original_record(*args, **kwargs)
        old_result_recorded.set()

    ctrl._record_decode_hits = observed_record
    backend = _CountingBackend(block=8192, max_reads=1, gate_pump=True)
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "old.sigmf-data"))
    handle = ctrl.start_decoder("adsb")
    decoder_state = ctrl._decoders[handle]
    assert backend.pump_read_started.wait(5.0)
    backend.release_pump.set()
    assert decode_entered.wait(5.0), "旧代解码必须已阻塞在 decode_fn 内"

    old_result = ctrl.stop_recording()
    assert old_result["meta_path"]
    ctrl.start_recording(str(tmp_path / "new.sigmf-data"))
    release_decode.set()
    assert old_result_recorded.wait(5.0), "旧代结果必须完成一次记账尝试"
    assert not any(event["kind"] == "decode_hit" for event in _events(ctrl)), \
        "旧代在途命中不得混入新一代观测时间轴"
    ctrl.stop_decoder(handle)
    decoder_state["thread"].join(5.0)
    ctrl.stop_recording()


def test_zero_sample_write_terminates_pump_and_wakes_subscribers(
        tmp_path, ctrl, monkeypatch):
    """非空 IQ 写入零样本必须终止本轮、关闭 ring，并保留真实写错原因。"""
    from mbdsdr_ai.recorder import IQRecorder

    write_called = threading.Event()

    def fail_write(rec, iq):
        write_called.set()
        rec.state = "failed"
        rec.error_code = "disk_full"
        rec.last_error = "磁盘已满，测试写入失败"
        return 0

    monkeypatch.setattr(IQRecorder, "write", fail_write)
    backend = _CountingBackend(block=8192, max_reads=100, gate_pump=True)
    extra_read_started = threading.Event()
    original_read = backend.read_samples

    def observed_read(n):
        if (threading.current_thread().name == "recorder-pump"
                and backend.snapshot()["reads"] >= 1):
            extra_read_started.set()
        return original_read(n)

    backend.read_samples = observed_read
    _attach(ctrl, backend)
    ctrl.start_recording(str(tmp_path / "failed.sigmf-data"))
    handle = ctrl.start_decoder("adsb")
    decoder_state = ctrl._decoders[handle]
    ring = ctrl._decoder_fanout
    sub = decoder_state["subscription"]
    assert backend.pump_read_started.wait(5.0)
    backend.release_pump.set()
    assert write_called.wait(5.0), "pump 必须实际尝试写入非空 IQ"
    assert not extra_read_started.wait(1.0), \
        "终态零写入后不得继续空转读取并丢弃设备样本"
    assert _wait_until(
        lambda: ctrl._recorder_thread is None and not ctrl._recording_active), \
        "零写入后 pump 必须自行终止"
    assert ring._closed is True and sub.closed is True
    assert ctrl._decoder_fanout is None
    status = ctrl.get_recording_status()
    assert status["recording"] is False
    assert status["error_code"] == "disk_full"

    result = ctrl.stop_recording()
    assert result["recording_error"]["error_code"] == "disk_full"
    assert "磁盘已满" in result["recording_error"]["message"]
    meta = json.loads(open(result["meta_path"], encoding="utf-8").read())
    assert meta["global"]["mbdsdr:complete"] is False
    assert any(item["core:label"] == "record_error"
               for item in meta["annotations"])
    ctrl.stop_decoder(handle)
    decoder_state["thread"].join(5.0)


def test_make_event_and_normalize_timeline_units():
    """乱序输入被排序、非 dict 条目被丢弃、缺字段的条目不修补。"""
    late = make_event("tune", {"x": 1}, utc="2026-11-20T00:00:02+00:00")
    early = make_event("gain", {"y": 2}, utc="2026-11-20T00:00:01+00:00")
    incomplete = {"kind": "read_gap"}          # 缺 utc：不补，交给校验报错

    out = normalize_timeline([late, "junk", None, early, incomplete])
    assert [e["kind"] for e in out] == ["read_gap", "gain", "tune"]
    assert all(isinstance(e, dict) for e in out)
    assert out[0] == incomplete, "缺字段的条目必须原样保留"

    auto = make_event("decode_hit")
    assert auto["utc"] and auto["detail"] == {}


def test_validate_for_export_reports_bad_timeline(tmp_path):
    """坏时间轴必须阻塞导出，且错误原文点名是哪一条。"""
    rec = ObservationRecord(
        observation_id="obs-x",
        products=[{"path": "a.sigmf-meta"}],
        evidence="real_hw",
        timeline=["not-a-dict", {"kind": "tune"}, {"utc": "2026-11-20T00:00:00Z"}],
    )
    errs = rec.validate_for_export()
    assert any("时间轴事件 #0 不是对象" in e for e in errs)
    assert any("时间轴事件 #1 缺少 utc" in e for e in errs)
    assert any("时间轴事件 #2 缺少 kind" in e for e in errs)

    out = tmp_path / "obs.json"
    ok, err = rec.write_json(str(out))
    assert ok is False and "时间轴事件" in err
    assert not out.exists(), "校验失败时不得留下档案文件"
