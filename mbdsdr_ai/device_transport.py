# SPDX-License-Identifier: MIT
"""可插拔传输层：WiFi/HTTP 与 BLE 共用同一帧接口，BLE 先给协议 + mock。

一张桌子上的链路不止一种
========================
* 手机 ↔ 电脑：WiFi/HTTP（现有网关）或 BLE（GATT）。
* 电脑/agent ↔ 头显：HTTP 长轮询 `/commands/next`（见 command_channel.py）。
* 下行展示命令与上行 `sky-pose/1` 都走同一套 `Frame` 语义：类型 + 序号 +
  Unix 毫秒时间戳 + JSON/CBOR 负载。HTTP 传输把帧映射到现有端点；BLE
  传输把帧分片写 GATT characteristic。头显/手机侧只依赖 `FrameTransport`
  接口，不关心底下是 WiFi 还是 BLE。

BLE 协议（本文件是唯一实现口径）
================================
Service UUID 与 characteristic 见常量 `BLE_*`。一帧可能大于 ATT MTU，按
`chunk_index/chunk_count` 分片；每片自带 CRC32，接收端支持乱序重组、重复片
忽略、超时丢弃。时间戳是发送端 Unix 毫秒，接收端只做「年龄」判断，不静默
改写时钟。

本文件**不连接真实 BLE 硬件**：`MockBleBackend` 是可注入的内存链路，供
pytest 覆盖分片、乱序、重复、CRC、重连与时间戳。真机配对属于验收机边界，
见 `design/station-topology.md`。
"""
from __future__ import annotations

import json
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

__all__ = [
    "BLE_SERVICE_UUID",
    "BLE_UUID_COMMAND_RX",
    "BLE_UUID_RECEIPT_TX",
    "BLE_UUID_POSE_TX",
    "BLE_UUID_TIME_SYNC",
    "BLE_GATT_SPEC",
    "DEFAULT_MTU",
    "FLAG_FRAGMENTED",
    "TYPE_COMMAND",
    "TYPE_RECEIPT",
    "TYPE_POSE",
    "TYPE_PING",
    "TYPE_TIME_SYNC",
    "Frame",
    "Packet",
    "TransportProtocolError",
    "encode_frame",
    "decode_packet",
    "FrameDecoder",
    "frame_for_command",
    "command_from_frame",
    "frame_for_pose",
    "frame_age_ms",
    "is_frame_stale",
    "FrameTransport",
    "BleFrameTransport",
    "HttpFrameTransport",
    "MockBleBackend",
    "ReconnectPolicy",
    "reconnect",
]

# ---------------------------------------------------------------- BLE GATT 规格
# 自定义 128-bit UUID；后 12 位用递增编号便于抓包时辨认。
BLE_SERVICE_UUID = "6d626473-7364-4f6e-9c1a-000000000001"
BLE_UUID_COMMAND_RX = "6d626473-7364-4f6e-9c1a-000000000002"  # 电脑 → 手机/头显
BLE_UUID_RECEIPT_TX = "6d626473-7364-4f6e-9c1a-000000000003"  # 回执/ack
BLE_UUID_POSE_TX = "6d626473-7364-4f6e-9c1a-000000000004"     # 手机 → 电脑位姿/IMU
BLE_UUID_TIME_SYNC = "6d626473-7364-4f6e-9c1a-000000000005"   # 时间同步/Ping

#: 抓包/接线时可直接照抄的 GATT 表。
BLE_GATT_SPEC = {
    "service": BLE_SERVICE_UUID,
    "characteristics": {
        BLE_UUID_COMMAND_RX: {
            "name": "command-rx", "direction": "desktop->device",
            "properties": ["write", "write-without-response"],
        },
        BLE_UUID_RECEIPT_TX: {
            "name": "receipt-tx", "direction": "device->desktop",
            "properties": ["notify"],
        },
        BLE_UUID_POSE_TX: {
            "name": "pose-tx", "direction": "device->desktop",
            "properties": ["notify"],
        },
        BLE_UUID_TIME_SYNC: {
            "name": "time-sync", "direction": "bidirectional",
            "properties": ["read", "write"],
        },
    },
    "mtu_note": "ATT MTU 默认 23；可协商到 185+。分片按实际 MTU 计算。",
}

DEFAULT_MTU = 23

MAGIC = b"MB"
PROTOCOL_VERSION = 1

TYPE_COMMAND = 0x01
TYPE_RECEIPT = 0x02
TYPE_POSE = 0x03
TYPE_PING = 0x04
TYPE_TIME_SYNC = 0x05

FLAG_FRAGMENTED = 0x01

# magic(2) version(1) type(1) flags(1) seq(4) timestamp_ms(8)
# payload_len(2) chunk_index(2) chunk_count(2)
HEADER = struct.Struct(">2sBBBIQHHH")
CRC = struct.Struct(">I")
PACKET_OVERHEAD = HEADER.size + CRC.size
MAX_FRAME_BYTES = 256 * 1024
MAX_CHUNKS = 65_535


class TransportProtocolError(RuntimeError):
    """帧格式/CRC/分片/端点回执错误；消息直接给验收日志。"""


@dataclass(frozen=True)
class Frame:
    type: int
    seq: int
    timestamp_ms: int
    payload: bytes = b""
    flags: int = 0


@dataclass(frozen=True)
class Packet:
    type: int
    seq: int
    timestamp_ms: int
    payload: bytes
    flags: int
    chunk_index: int
    chunk_count: int


def _checked_frame(frame: Frame) -> None:
    if not (0 <= int(frame.type) <= 0xFF):
        raise TransportProtocolError(f"type 越界：{frame.type!r}")
    if not (0 <= int(frame.seq) < 2 ** 32):
        raise TransportProtocolError(f"seq 越界：{frame.seq!r}")
    if not (0 <= int(frame.timestamp_ms) < 2 ** 64):
        raise TransportProtocolError(f"timestamp_ms 越界：{frame.timestamp_ms!r}")
    if not isinstance(frame.payload, (bytes, bytearray)):
        raise TransportProtocolError("payload 必须是 bytes")
    if len(frame.payload) > MAX_FRAME_BYTES:
        raise TransportProtocolError(
            f"payload 超过上限 {MAX_FRAME_BYTES} 字节")


def encode_frame(frame: Frame, *, mtu: int = DEFAULT_MTU) -> List[bytes]:
    """把一帧切成一个或多个 GATT 包；小帧也只有一个包。"""
    _checked_frame(frame)
    payload = bytes(frame.payload)
    chunk_size = int(mtu) - PACKET_OVERHEAD
    if chunk_size < 1:
        raise TransportProtocolError(
            f"MTU {mtu} 太小：至少要 {PACKET_OVERHEAD + 1} 字节")
    if not payload:
        payloads = [b""]
    else:
        payloads = [payload[i:i + chunk_size]
                    for i in range(0, len(payload), chunk_size)]
    if len(payloads) > MAX_CHUNKS:
        raise TransportProtocolError(
            f"分片数 {len(payloads)} 超过上限 {MAX_CHUNKS}")
    flags = int(frame.flags) | (FLAG_FRAGMENTED if len(payloads) > 1 else 0)
    packets: List[bytes] = []
    for index, chunk in enumerate(payloads):
        header = HEADER.pack(
            MAGIC, PROTOCOL_VERSION, int(frame.type), flags, int(frame.seq),
            int(frame.timestamp_ms), len(chunk), index, len(payloads))
        body = header + chunk
        packets.append(body + CRC.pack(zlib.crc32(body) & 0xFFFFFFFF))
    return packets


def decode_packet(raw: bytes) -> Packet:
    if not isinstance(raw, (bytes, bytearray)):
        raise TransportProtocolError("GATT 包必须是 bytes")
    data = bytes(raw)
    if len(data) < PACKET_OVERHEAD:
        raise TransportProtocolError(
            f"包太短：{len(data)} < {PACKET_OVERHEAD}")
    body, crc_raw = data[:-CRC.size], data[-CRC.size:]
    (crc_expected,) = CRC.unpack(crc_raw)
    if (zlib.crc32(body) & 0xFFFFFFFF) != crc_expected:
        raise TransportProtocolError("CRC32 校验失败")
    (magic, version, ptype, flags, seq, ts_ms, payload_len,
     chunk_index, chunk_count) = HEADER.unpack(body[:HEADER.size])
    if magic != MAGIC:
        raise TransportProtocolError(f"magic 错误：{magic!r}")
    if version != PROTOCOL_VERSION:
        raise TransportProtocolError(f"不支持的协议版本 {version}")
    payload = body[HEADER.size:]
    if len(payload) != payload_len:
        raise TransportProtocolError(
            f"payload_len 不符：头写 {payload_len}，实际 {len(payload)}")
    if chunk_count < 1 or chunk_index >= chunk_count:
        raise TransportProtocolError(
            f"分片序号非法：{chunk_index}/{chunk_count}")
    if (flags & FLAG_FRAGMENTED) and chunk_count < 2:
        raise TransportProtocolError("标记了分片但 chunk_count < 2")
    return Packet(type=ptype, seq=seq, timestamp_ms=ts_ms, payload=payload,
                  flags=flags, chunk_index=chunk_index,
                  chunk_count=chunk_count)


@dataclass
class _Pending:
    type: int
    timestamp_ms: int
    chunk_count: int
    chunks: Dict[int, bytes] = field(default_factory=dict)
    first_seen_ms: int = 0


class FrameDecoder:
    """按 seq 重组分片；支持乱序、重复片忽略、重复整帧忽略。"""

    def __init__(self, *, clock_ms: Optional[Callable[[], int]] = None,
                 max_pending: int = 64,
                 reassembly_timeout_ms: int = 10_000):
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self._max_pending = max(1, int(max_pending))
        self._timeout_ms = max(1, int(reassembly_timeout_ms))
        self._pending: Dict[int, _Pending] = {}
        self._completed: set[int] = set()
        self.duplicate_packets = 0
        self.duplicate_frames = 0
        self.dropped_incomplete = 0

    def feed(self, raw: bytes) -> Optional[Frame]:
        packet = decode_packet(raw)
        return self.feed_packet(packet)

    def feed_packet(self, packet: Packet) -> Optional[Frame]:
        now = int(self._clock_ms())
        self.expire(now)
        if packet.seq in self._completed:
            self.duplicate_frames += 1
            return None
        pending = self._pending.get(packet.seq)
        if pending is None:
            if len(self._pending) >= self._max_pending:
                # 丢最老的未完成帧，保证内存有界；计数让上层可见。
                oldest = min(self._pending,
                             key=lambda k: self._pending[k].first_seen_ms)
                self._pending.pop(oldest, None)
                self.dropped_incomplete += 1
            pending = _Pending(type=packet.type,
                               timestamp_ms=packet.timestamp_ms,
                               chunk_count=packet.chunk_count,
                               first_seen_ms=now)
            self._pending[packet.seq] = pending
        elif (pending.type != packet.type
              or pending.chunk_count != packet.chunk_count):
            raise TransportProtocolError(
                f"同一 seq {packet.seq} 的帧类型/分片数不一致")
        existing = pending.chunks.get(packet.chunk_index)
        if existing is not None:
            if existing != packet.payload:
                raise TransportProtocolError(
                    f"同一分片重复但内容不同：seq={packet.seq} "
                    f"idx={packet.chunk_index}")
            self.duplicate_packets += 1
            return None
        pending.chunks[packet.chunk_index] = packet.payload
        if len(pending.chunks) < pending.chunk_count:
            return None
        try:
            payload = b"".join(pending.chunks[i]
                               for i in range(pending.chunk_count))
        except KeyError as exc:  # pragma: no cover - 已按数量判断
            raise TransportProtocolError(f"分片缺失：{exc}") from exc
        if len(payload) > MAX_FRAME_BYTES:
            self._pending.pop(packet.seq, None)
            raise TransportProtocolError(
                f"重组后超过 {MAX_FRAME_BYTES} 字节")
        self._pending.pop(packet.seq, None)
        self._completed.add(packet.seq)
        return Frame(type=packet.type, seq=packet.seq,
                     timestamp_ms=packet.timestamp_ms, payload=payload,
                     flags=packet.flags)

    def expire(self, now_ms: Optional[int] = None) -> int:
        now = int(self._clock_ms() if now_ms is None else now_ms)
        stale = [seq for seq, p in self._pending.items()
                 if now - p.first_seen_ms > self._timeout_ms]
        for seq in stale:
            self._pending.pop(seq, None)
        self.dropped_incomplete += len(stale)
        return len(stale)


# ---------------------------------------------------------------- 帧 ↔ 业务
def frame_for_command(command: Dict[str, Any], *,
                      seq: Optional[int] = None) -> Frame:
    payload = json.dumps(command, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    ts = int(float(command.get("issued_unix", time.time())) * 1000)
    return Frame(type=TYPE_COMMAND,
                 seq=int(seq if seq is not None else command.get("seq") or 0),
                 timestamp_ms=ts, payload=payload)


def command_from_frame(frame: Frame) -> Dict[str, Any]:
    if frame.type != TYPE_COMMAND:
        raise TransportProtocolError(
            f"不是展示命令帧（type={frame.type}）")
    try:
        data = json.loads(frame.payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TransportProtocolError(f"命令负载不是 UTF-8 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise TransportProtocolError("命令负载必须是 JSON 对象")
    schema = data.get("schema")
    if schema is not None and schema != "mbdsdr.display-command/1":
        raise TransportProtocolError(f"不支持的展示命令 schema：{schema!r}")
    return data


def frame_for_pose(pose: Dict[str, Any]) -> Frame:
    payload = json.dumps(pose, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return Frame(type=TYPE_POSE, seq=int(pose.get("seq") or 0),
                 timestamp_ms=int(float(pose.get("t_utc", time.time())) * 1000),
                 payload=payload)


def now_ms() -> int:
    return int(time.time() * 1000)


def frame_age_ms(frame: Frame, now_ms_value: Optional[int] = None) -> int:
    ref = now_ms() if now_ms_value is None else int(now_ms_value)
    return ref - int(frame.timestamp_ms)


def is_frame_stale(frame: Frame, *, max_age_ms: int,
                   now_ms_value: Optional[int] = None) -> bool:
    return frame_age_ms(frame, now_ms_value) > int(max_age_ms)


# ---------------------------------------------------------------- 传输接口
class FrameTransport(ABC):
    """WiFi/HTTP 与 BLE 的共同接口；上层只认帧。"""

    kind: str = "abstract"

    @property
    @abstractmethod
    def connected(self) -> bool:
        ...

    @abstractmethod
    def open(self) -> None:
        ...

    @abstractmethod
    def send_frame(self, frame: Frame) -> None:
        ...

    @abstractmethod
    def recv_frame(self, timeout_s: float = 1.0) -> Optional[Frame]:
        ...

    @abstractmethod
    def close(self) -> None:
        ...


# ---------------------------------------------------------------- BLE 实现
class MockBleBackend:
    """内存 GATT 链路：两个 backend 用 `pair()` 对接，供 pytest 真跑。"""

    def __init__(self, *, mtu: int = DEFAULT_MTU):
        self.mtu = int(mtu)
        self.connected = False
        self.connect_calls = 0
        self.connect_failures = 0
        self.writes: List[bytes] = []
        self._inbox: Deque[bytes] = deque()
        self._cond = threading.Condition()
        self._peer: Optional["MockBleBackend"] = None

    def pair(self, other: "MockBleBackend") -> None:
        self._peer = other
        other._peer = self

    def connect(self) -> bool:
        self.connect_calls += 1
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise ConnectionError("mock BLE 连接失败（注入）")
        self.connected = True
        if self._peer is not None:
            self._peer.connected = True
        return True

    def disconnect(self) -> None:
        self.connected = False
        if self._peer is not None:
            self._peer.connected = False

    def write(self, data: bytes) -> None:
        if not self.connected:
            raise ConnectionError("BLE 未连接，不能写 characteristic")
        if len(data) > self.mtu:
            raise TransportProtocolError(
                f"单包 {len(data)} 字节超过 MTU {self.mtu}")
        raw = bytes(data)
        self.writes.append(raw)
        if self._peer is None:
            return
        with self._peer._cond:
            self._peer._inbox.append(raw)
            self._peer._cond.notify_all()

    def read(self, timeout_s: float = 1.0) -> Optional[bytes]:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        with self._cond:
            while not self._inbox:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            return self._inbox.popleft()


class BleFrameTransport(FrameTransport):
    kind = "ble"

    def __init__(self, backend: MockBleBackend, *,
                 clock_ms: Optional[Callable[[], int]] = None,
                 mtu: Optional[int] = None):
        self.backend = backend
        self._clock_ms = clock_ms or now_ms
        self._mtu = int(mtu if mtu is not None else backend.mtu)
        self._decoder = FrameDecoder(clock_ms=self._clock_ms)
        self._closed = False

    @property
    def connected(self) -> bool:
        return bool(self.backend.connected) and not self._closed

    def open(self) -> None:
        self._closed = False
        self.backend.connect()

    def send_frame(self, frame: Frame) -> None:
        if not self.connected:
            raise ConnectionError("BLE 未连接")
        for packet in encode_frame(frame, mtu=self._mtu):
            self.backend.write(packet)

    def recv_frame(self, timeout_s: float = 1.0) -> Optional[Frame]:
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            raw = self.backend.read(remaining)
            if raw is None:
                return None
            frame = self._decoder.feed(raw)
            if frame is not None:
                return frame

    def close(self) -> None:
        self._closed = True
        self.backend.disconnect()


# ---------------------------------------------------------------- HTTP 实现
class HttpFrameTransport(FrameTransport):
    """把帧映射到现有网关端点；同一接口供 WiFi/HTTP 路徑使用。

    * `TYPE_COMMAND` → `POST /commands`（operator token）
    * `TYPE_RECEIPT` → `POST /commands/ack`（device token）
    * `TYPE_POSE`    → `POST /pose`（device token）
    * `recv_frame`   → `GET /commands/next`（device token 长轮询）
    """

    kind = "http"

    def __init__(self, base_url: str, *,
                 operator_token: Optional[str] = None,
                 device_token: Optional[str] = None,
                 timeout_s: float = 5.0,
                 opener: Optional[Callable[[urllib.request.Request, float],
                                           Any]] = None):
        self.base_url = str(base_url).rstrip("/")
        self.operator_token = operator_token
        self.device_token = device_token
        self.timeout_s = float(timeout_s)
        self._opener = opener or (
            lambda req, timeout: urllib.request.urlopen(req, timeout=timeout))
        self._queue: Deque[Frame] = deque()
        self._closed = False
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    def open(self) -> None:
        body = self._request("GET", "/health", None)
        if not isinstance(body, dict) or not body.get("ok"):
            raise TransportProtocolError("网关 /health 未就绪")
        self._connected = True
        self._closed = False

    def send_frame(self, frame: Frame) -> None:
        if frame.type == TYPE_COMMAND:
            payload = command_from_frame(frame)
            self._request("POST", "/commands", payload,
                          token=self.operator_token)
        elif frame.type == TYPE_RECEIPT:
            payload = self._json_payload(frame)
            self._request("POST", "/commands/ack", payload,
                          token=self.device_token)
        elif frame.type == TYPE_POSE:
            payload = self._json_payload(frame)
            self._request("POST", "/pose", payload, token=self.device_token)
        elif frame.type in (TYPE_PING, TYPE_TIME_SYNC):
            self._request("GET", "/health", None)
        else:
            raise TransportProtocolError(f"HTTP 不支持帧类型 {frame.type}")

    def recv_frame(self, timeout_s: float = 1.0) -> Optional[Frame]:
        if self._queue:
            return self._queue.popleft()
        wait_ms = int(max(0.0, min(10.0, float(timeout_s))) * 1000)
        body = self._request(
            "GET", f"/commands/next?wait_ms={wait_ms}&limit=32", None,
            token=self.device_token)
        for command in body.get("commands") or []:
            if not isinstance(command, dict):
                continue
            self._queue.append(frame_for_command(command))
        if not self._queue:
            return None
        return self._queue.popleft()

    def close(self) -> None:
        self._closed = True
        self._connected = False

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _json_payload(frame: Frame) -> Dict[str, Any]:
        try:
            data = json.loads(frame.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise TransportProtocolError(f"帧负载不是 UTF-8 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise TransportProtocolError("帧负载必须是 JSON 对象")
        return data

    def _request(self, method: str, path: str, payload: Optional[Dict[str, Any]],
                 *, token: Optional[str] = None) -> Dict[str, Any]:
        data = None
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Length"] = str(len(data))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base_url + path, data=data,
                                     method=method, headers=headers)
        try:
            with self._opener(req, self.timeout_s) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200))
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = int(exc.code)
        except urllib.error.URLError as exc:
            raise TransportProtocolError(
                f"HTTP 传输失败（{self.base_url}{path}）：{exc}") from exc
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise TransportProtocolError(
                f"HTTP 回执不是 JSON（状态 {status}）：{exc}") from exc
        if not isinstance(body, dict):
            raise TransportProtocolError("HTTP 回执必须是 JSON 对象")
        if status >= 200 and status < 300:
            return body
        reason = str(body.get("reason") or body.get("error") or f"HTTP {status}")
        raise TransportProtocolError(f"HTTP {status}：{reason}")


# ---------------------------------------------------------------- 重连策略
@dataclass(frozen=True)
class ReconnectPolicy:
    max_attempts: int = 5
    base_delay_s: float = 0.25
    factor: float = 2.0
    max_delay_s: float = 8.0

    def delay_for(self, attempt_index: int) -> float:
        delay = self.base_delay_s * (self.factor ** max(0, attempt_index))
        return min(self.max_delay_s, delay)

    def delays(self) -> List[float]:
        return [self.delay_for(i) for i in range(max(0, self.max_attempts - 1))]


def reconnect(transport: FrameTransport, policy: Optional[ReconnectPolicy] = None,
              *, sleep: Callable[[float], None] = time.sleep,
              should_stop: Optional[Callable[[], bool]] = None,
              max_attempts: Optional[int] = None) -> Dict[str, Any]:
    """按指数退避重连；返回真实尝试次数/退避序列，不假装已连上。"""
    cfg = policy or ReconnectPolicy()
    attempts_limit = int(max_attempts if max_attempts is not None
                         else cfg.max_attempts)
    attempts = 0
    delays: List[float] = []
    last_error = ""
    while attempts < max(1, attempts_limit):
        if should_stop is not None and should_stop():
            last_error = last_error or "调用方取消"
            break
        if attempts > 0:
            delay = cfg.delay_for(attempts - 1)
            delays.append(delay)
            sleep(delay)
        attempts += 1
        try:
            transport.open()
        except Exception as exc:  # noqa: BLE001 - 失败原因要可见
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        if transport.connected:
            return {"ok": True, "attempts": attempts, "delays_s": delays,
                    "error": ""}
        last_error = last_error or "open() 返回但未连接"
    return {"ok": False, "attempts": attempts, "delays_s": delays,
            "error": last_error or "未知重连失败"}


def _valid_uuid(value: str) -> bool:
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return parsed.version == 4


# 导入期自检：UUID 写错应在第一次导入就炸，而不是真机配对方才发现。
for _name, _value in (
        ("BLE_SERVICE_UUID", BLE_SERVICE_UUID),
        ("BLE_UUID_COMMAND_RX", BLE_UUID_COMMAND_RX),
        ("BLE_UUID_RECEIPT_TX", BLE_UUID_RECEIPT_TX),
        ("BLE_UUID_POSE_TX", BLE_UUID_POSE_TX),
        ("BLE_UUID_TIME_SYNC", BLE_UUID_TIME_SYNC)):
    if not _valid_uuid(_value):
        raise TransportProtocolError(f"{_name} 不是合法 UUID：{_value!r}")
