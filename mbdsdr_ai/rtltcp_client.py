# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - rtl_tcp 网络接收源
====================================
通过 osmocom rtl_tcp 协议把远端 RTL-SDR 棒（或任意兼容 rtl_tcp 的服务器）
当作一个网络 SDR 前端接入。适合：
  - 本机装不上 librtlsdr / 无 USB 权限（Windows 沙箱、容器）；
  - 远端共享一根棒，手机端 / 多客户端同时取 IQ；
  - 与 RTLSDRBackend（本地 USB）共用同一套上层 UI / VFO / 解调链路。

协议来源（osmocom rtl-sdr，本地镜像 repos/librtlsdr/src/rtl_tcp.c）：
  - 连接建立后，server 先发 12 字节 dongle_info_t（rtl_tcp.c:79-83）：
        char magic[4]              = "RTL0"
        uint32_t tuner_type        (big-endian, rtl_tcp.c:623 htonl)
        uint32_t tuner_gain_count  (big-endian, rtl_tcp.c:627 htonl)
    发送位置见 rtl_tcp.c:619-627（memcpy "RTL0" + htonl(tuner_type) + htonl(gains)）。
  - 客户端命令包是 packed 5 字节（rtl_tcp.c:281-284）：
        struct command { uint8_t cmd; uint32_t param; } __attribute__((packed));
    param 一律大端（network order），server 侧用 ntohl 解析（rtl_tcp.c:316-335）。
    本客户端命令 opcode 表（命令包格式定义见 _send_cmd 上方注释块）：
        0x01  set center frequency   (Hz)
        0x02  set sample rate         (Hz)
        0x03  set tuner gain         (0.1 dB 单位，200 = 20.0 dB)
        0x04  set freq correction     (ppm)
  - 握手完成后 server 持续流式发送 8-bit unsigned IQ（interleaved I,Q,I,Q...）。
    换算 complex64：real=(I-128)/128.0, imag=(Q-128)/128.0
    （对照 rtl_433/tests/rtl_tcp_serve.py:56-62 的 CU8 生成：i=128+..., q=128+...）。

硬红线：
  - 连不上远程源必须 connect() 返回 False 且 error 含"连接失败"，绝不伪造 IQ。
  - 8-bit IQ 严格按 (I-128)/128.0 换算，不用别的公式。
  - 本文件不依赖 Qt / PySide6，纯 socket + numpy，可在无 UI 环境单测。
"""

import socket
import struct
import time
import logging
from typing import Dict, Optional, Tuple

import numpy as np

from .error_catalog import user_message
from .sdr_backend import (
    SDRBackend,
    SDRDevice,
    _ThreadedRingReader,
    RTLSDRBackend,
)
from .sdr_status import DEFAULT_SAMPLE_RATE_HZ
from .link_state import (
    DataHealthTracker,
    STATE_CONNECTED,
    STATE_CONNECTING,
    STATE_DISCONNECTED,
    STATE_FAILED,
    STATE_STALE,
    CATEGORY_EOF,
    CATEGORY_HANDSHAKE,
    CATEGORY_IDLE,
    CATEGORY_RESET,
    classify_handshake_reason,
    classify_network_error,
    error_code_for_category,
    suggestion_for,
)

logger = logging.getLogger(__name__)

# ── 断连冷却（审计 B 节 P2）─────────────────────────────────────────────
# rtl_tcp 服务器单客户端（backlog=1），断连后服务端要一段窗口才释放名额；
# 立即重连会被拒/吃名额。真机基线 2–3 s（docs/learn/agent-onboarding-
# runbook.md §3.5）。冷却按 (host, port) 记账——名额是服务端的，与哪个
# 客户端对象无关；只在**真正握过手的连接**关闭时启动（探测失败不启动）。
RECONNECT_COOLDOWN_S = 2.5

_last_close_ts: Dict[Tuple[str, int], float] = {}


def _mark_target_closed(host: str, port: int) -> None:
    _last_close_ts[(host, int(port))] = time.monotonic()


def reconnect_cooldown_remaining(host: str, port: int) -> float:
    """该目标距下次允许建连还剩多少秒（无记录/已过期 = 0.0）。"""
    ts = _last_close_ts.get((host, int(port)))
    if ts is None:
        return 0.0
    return max(0.0, ts + RECONNECT_COOLDOWN_S - time.monotonic())


class RtlTcpClient:
    """低层 rtl_tcp 协议客户端：只负责 socket 收发，不含后端状态机。

    用法：
        c = RtlTcpClient("192.168.1.10", 1234)
        if not c.connect():
            print(c.error)
        c.set_sample_rate(2_048_000)
        c.set_frequency(98_000_000)
        iq = c.read_samples(8192)   # complex64
        c.close()
    """

    # 命令 opcode（命令包格式：1 字节 cmd + 4 字节大端 uint32 param，
    # 对照 rtl_tcp.c:281-284 packed command 结构 + rtl_tcp.c:315-375 switch 派发）。
    CMD_SET_FREQUENCY = 0x01        # rtl_tcp.c  SET_FREQUENCY (Hz)
    CMD_SET_SAMPLE_RATE = 0x02      # rtl_tcp.c  SET_SAMPLE_RATE (Hz)
    CMD_SET_GAIN_MODE = 0x03        # SET_GAIN_MODE: 1=manual, 0=AGC (先切手动才能写增益)
    CMD_SET_GAIN = 0x04             # SET_GAIN: 0.1 dB 单位 (200 = 20.0 dB)
    CMD_SET_FREQ_CORRECTION = 0x05  # SET_FREQ_CORRECTION (ppm)

    # dongle_info_t 固定 12 字节（rtl_tcp.c:79-83）。
    _DONGLE_INFO_LEN = 12
    _MAGIC = b"RTL0"
    #: TCP 建连阶段超时（秒）。与 idle_timeout 分开：建连失败要 5s 内给出
    #: refused/timeout 结论，不能把用户永久挂在 connect 里。
    CONNECT_TIMEOUT = 5.0
    #: 连续多少次 idle 超时才把"半开连接"硬判为断开。1 次=只降级 stale
    #: （网络抖动仍可能恢复）；2 次=累计 2×idle_timeout 无任何数据，
    #: 视为对端已死（socket 关闭，交给重连管理器/用户重连）。
    #: 握手总时限 = max(1.0, CONNECT_TIMEOUT × 本系数)。逐字节 recv 各有超时，
    #: 但对端每字节都赶在超时前到达就能把 12 字节握手拖到 12×CONNECT_TIMEOUT；
    #: 默认 5s → 最长 60s 挂在 connect 里。总时限封顶。
    HANDSHAKE_DEADLINE_FACTOR = 2.0
    _STALE_ESCALATE_AFTER = 2


    def __init__(self, host: str, port: int = 1234,
                 idle_timeout: float = 5.0):
        self.host = host
        self.port = int(port)
        self._sock: Optional[socket.socket] = None
        # 设备信息（connect 成功后填充）
        self.tuner_type: int = 0
        self.tuner_gain_count: int = 0
        # 最近一次错误的人话描述（含"连接失败"前缀），空串=正常
        self.error: str = ""
        # 可区分错误类别与下一步建议（见 link_state.py 词表）
        self.error_category: str = ""
        # error_catalog 稳定码（link_timeout/link_refused/link_half_open/link_reset）
        self.error_code: str = ""
        self.suggestion: str = ""
        # 链路状态机：connecting / connected / stale / disconnected / failed
        self.state: str = STATE_DISCONNECTED
        # 连续多久没有 IQ 数据判为"心跳缺失"（不再无限阻塞 recv）
        self._idle_timeout = max(0.5, float(idle_timeout))
        # 连续 idle 超时次数（收到真实数据即清零）；达到阈值升级成硬断开
        self._stale_streak = 0
        self._health = DataHealthTracker(
            sample_rate_hz=None, stale_after=self._idle_timeout)
        # 本次会话请求的采样率（用于吞吐/带宽不匹配判断）
        self.sample_rate_hz: Optional[float] = None

    # ── 链路状态 ──────────────────────────────────────────────────────
    @property
    def idle_timeout(self) -> float:
        return self._idle_timeout

    @idle_timeout.setter
    def idle_timeout(self, value: float) -> None:
        """运行中调整空闲阈值：同步 socket 超时与健康度 stale 口径。"""
        self._idle_timeout = max(0.5, float(value))
        self._health.stale_after = self._idle_timeout
        if self._sock is not None:
            try:
                self._sock.settimeout(self._idle_timeout)
            except OSError:
                pass

    @property
    def connected(self) -> bool:
        """socket 是否仍然连着（stale 也算连着，但数据流已不正常）。"""
        return (self._sock is not None
                and self.state in (STATE_CONNECTED, STATE_STALE))

    @property
    def link_state(self) -> str:
        return self.state

    def _mark_failed(self, category: str, message: str, suggestion: str = "") -> None:
        self.state = STATE_FAILED
        self.error_category = category
        self.error_code = error_code_for_category(category)
        self.error = message
        self.suggestion = suggestion or suggestion_for(category)
        self._stale_streak = 0
        self._health.on_disconnect()

    def _mark_stale(self, message: str = "") -> None:
        """连接仍在但已超过 idle_timeout 没有数据：显式降级，不假装在线。"""
        if self.state == STATE_CONNECTED:
            self.state = STATE_STALE
        self.error_category = CATEGORY_IDLE
        self.error_code = error_code_for_category(CATEGORY_IDLE)
        self.error = message or (
            f"超过 {self.idle_timeout:g}s 未收到 IQ 数据（心跳缺失），"
            "连接仍在但数据流已中断")
        self.suggestion = suggestion_for(CATEGORY_IDLE)

    def _mark_disconnected(self, category: str, message: str,
                           suggestion: str = "") -> None:
        self.state = STATE_DISCONNECTED
        self.error_category = category
        self.error_code = error_code_for_category(category)
        self.error = message
        self.suggestion = suggestion or suggestion_for(category)
        self._stale_streak = 0
        self._health.on_disconnect()

    def _mark_connected(self) -> None:
        self.state = STATE_CONNECTED
        self.error_category = ""
        self.error_code = ""
        self.error = ""
        self.suggestion = ""
        self._stale_streak = 0

    # ── 连接 / 握手 ──────────────────────────────────────────────────────
    def connect(self) -> bool:
        """建 TCP 连接并读满 12 字节设备信息。失败返回 False，self.error 含'连接失败'。"""
        # 重连前先彻底释放旧 socket，绝不残留半开句柄。
        self.close()
        # 断连冷却：rtl_tcp 单客户端名额要等服务端释放（真机基线 2–3 s）。
        # 冷却内建连必被拒/吃名额——等到窗口结束再拨，不把冷却期的拒绝
        # 冒充成"服务不在"。
        wait = reconnect_cooldown_remaining(self.host, self.port)
        if wait > 0:
            logger.info(
                "rtl_tcp %s:%d 断连冷却中，等待 %.1f s 后重连（单客户端名额释放）",
                self.host, self.port, wait)
            time.sleep(wait)
        self.state = STATE_CONNECTING
        self.error = ""
        self.error_category = ""
        self.error_code = ""
        self.suggestion = ""
        # socket.create_connection((host, port), timeout=5)：
        # 连接阶段 5 秒超时，避免 server 半开连接把客户端永久挂起。
        try:
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=self.CONNECT_TIMEOUT)
        except OSError as e:
            cat, msg, sug = classify_network_error(
                e, phase="connect", host=self.host, port=self.port)
            self._mark_failed(cat, msg, sug)
            self._sock = None
            logger.warning("rtl_tcp %s:%d %s", self.host, self.port, self.error)
            return False

        # 读满 12 字节 dongle_info_t（rtl_tcp.c:79-83）：
        #   magic[4] "RTL0" | tuner_type u32 BE | tuner_gain_count u32 BE
        try:
            deadline = time.monotonic() + max(
                1.0, self.CONNECT_TIMEOUT * self.HANDSHAKE_DEADLINE_FACTOR)
            hdr = self._recvexactly(
                self._DONGLE_INFO_LEN, phase="handshake", deadline=deadline)
        except OSError as e:
            cat, msg, sug = classify_network_error(
                e, phase="handshake", host=self.host, port=self.port)
            self._mark_failed(cat, msg, sug)
            self.close()
            return False

        if hdr is None or len(hdr) < self._DONGLE_INFO_LEN:
            cat, msg, sug = classify_handshake_reason(
                "设备信息读取不完整（连接被对端关闭或半开），不是可用的 rtl_tcp 服务")
            self._mark_failed(cat, msg, sug)
            self.close()
            return False

        magic = hdr[0:4]
        if magic != self._MAGIC:
            cat, msg, sug = classify_handshake_reason(
                f"非法设备信息 magic={magic!r}（期望 b'RTL0'），"
                f"{self.host}:{self.port} 不是 rtl_tcp 服务器")
            self._mark_failed(cat, msg, sug)
            self.close()
            return False

        # 大端解析（rtl_tcp.c:623/627 server 侧 htonl → 客户端侧大端解）
        self.tuner_type, self.tuner_gain_count = struct.unpack(">II", hdr[4:12])

        # 握手完成后设置空闲超时（不是永久阻塞）：长时间无数据必须能被
        # 检测成 stale，而不是静默卡在"已连接"。
        try:
            self._sock.settimeout(self.idle_timeout)
        except OSError:
            pass

        self._mark_connected()
        self._health.on_connect()
        logger.info(
            "rtl_tcp 已连接 %s:%d  tuner_type=%d  gain_count=%d",
            self.host, self.port, self.tuner_type, self.tuner_gain_count)
        return True

    # ── 命令下发 ─────────────────────────────────────────────────────────
    def _send_cmd(self, cmd: int, param: int) -> bool:
        """发 5 字节命令包 = struct.pack(">BI", cmd, param)。

        格式对照 rtl_tcp.c:281-284 packed struct command {uint8 cmd; uint32 param}
        + rtl_tcp.c:316-335 server 侧 ntohl(cmd.param)：
            byte0      = cmd（1 字节无符号）
            byte1..4   = param（4 字节大端 uint32，>BI 的 I 即大端）
        """
        if self._sock is None:
            self.error = "未连接，无法下发命令"
            self.error_category = CATEGORY_RESET
            self.suggestion = suggestion_for(CATEGORY_RESET)
            return False
        try:
            # >BI = big-endian, unsigned char(1) + unsigned int(4) = 5 字节
            self._sock.sendall(struct.pack(">BI", cmd & 0xFF, int(param) & 0xFFFFFFFF))
            return True
        except OSError as e:
            cat, msg, sug = classify_network_error(
                e, phase="stream", host=self.host, port=self.port)
            self._mark_disconnected(cat, f"命令下发失败: {msg}", sug)
            logger.warning("rtl_tcp 发送命令 cmd=0x%02x 失败: %s", cmd, e)
            return False

    def set_frequency(self, freq_hz: int) -> bool:
        """设置中心频率（Hz）。opcode 0x01（rtl_tcp.c:316 set center freq）。"""
        return self._send_cmd(self.CMD_SET_FREQUENCY, int(freq_hz))

    def set_sample_rate(self, rate_hz: int) -> bool:
        """设置采样率（Hz）。opcode 0x02（rtl_tcp.c:320 set sample rate）。"""
        ok = self._send_cmd(self.CMD_SET_SAMPLE_RATE, int(rate_hz))
        if ok:
            self.sample_rate_hz = float(rate_hz)
            self._health.sample_rate_hz = float(rate_hz)
        return ok

    def set_gain(self, gain_tenths_db: int) -> bool:
        """设置调谐器增益。参数是 0.1 dB 单位的整数（200 = 20.0 dB）。

        真实 rtl_tcp 协议：先 0x03=gain_mode(1=manual) 切手动增益，
        再 0x04 下发增益值；否则 0x03 会被服务器当成写增益而不是切模式。
        """
        if not self._send_cmd(self.CMD_SET_GAIN_MODE, 1):
            return False
        return self._send_cmd(self.CMD_SET_GAIN, int(gain_tenths_db))

    def set_freq_correction(self, ppm: int) -> bool:
        """设置晶振频偏校正（ppm）。opcode 0x05。"""
        return self._send_cmd(self.CMD_SET_FREQ_CORRECTION, int(ppm))

    def set_agc(self, enabled: bool) -> bool:
        """tuner 增益模式（0x03）：0=auto(AGC)、1=manual，返回真实下发结果。"""
        return self._send_cmd(self.CMD_SET_GAIN_MODE, 0 if enabled else 1)

    # ── IQ 流读取 ───────────────────────────────────────────────────────
    def _recvexactly(self, n: int, phase: str = "stream",
                     deadline: Optional[float] = None) -> Optional[bytes]:
        """从 socket 读满 n 字节（可能多次 recv）。

        三种结局必须可区分：
        - 空闲超时（socket.timeout）→ ``stale``（连接仍在但无数据）；
        - 对端关闭（recv 返回 b''）→ ``disconnected``（EOF）；
        - IO 错误（RST 等）→ 按 errno 归类为 reset/unknown。
        ``phase="handshake"`` 时超时/EOF 都算握手失败（不再降级为 stale）。
        ``deadline``（monotonic 时间戳）只用于握手：每次 recv 前把本步超时
        收紧到「总时限剩余」，防止慢滴对端把 connect 拖到分钟级。
        """
        if self._sock is None:
            return None
        buf = bytearray()
        while len(buf) < n:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("握手超过总时限")
                try:
                    self._sock.settimeout(min(self.CONNECT_TIMEOUT, remaining))
                except OSError:
                    pass
            try:
                chunk = self._sock.recv(n - len(buf))
            except (TimeoutError, socket.timeout) as e:
                if phase == "handshake":
                    raise e
                self._stale_streak += 1
                self._mark_stale(
                    f"超过 {self.idle_timeout:g}s 未收到 IQ 数据（心跳缺失）")
                if self._stale_streak >= self._STALE_ESCALATE_AFTER:
                    # 半开连接兜底：连续 2×idle_timeout 一个字节都没有，
                    # 不能再永远显示"已连接"。关闭 socket，状态如实断开，
                    # 由重连管理器/用户决定下一步。
                    hard = self._idle_timeout * self._STALE_ESCALATE_AFTER
                    self._mark_disconnected(
                        CATEGORY_IDLE,
                        f"连续 {hard:g}s 未收到任何数据（判定为半开连接，"
                        f"已关闭 socket）",
                        suggestion_for(CATEGORY_IDLE),
                    )
                    self.close()
                return None
            except OSError as e:
                if phase == "handshake":
                    raise e
                cat, msg, sug = classify_network_error(
                    e, phase="stream", host=self.host, port=self.port)
                self._mark_disconnected(cat, f"读取 IQ 失败: {msg}", sug)
                return None
            if not chunk:
                if phase == "handshake":
                    return None
                # 对端 FIN/RST：连接已断（半开/掉线，非"无数据"）
                self._mark_disconnected(
                    CATEGORY_EOF, "读取 IQ 失败: 连接已被对端关闭（服务停止或掉线）")
                return None
            buf.extend(chunk)
        return bytes(buf)

    def read_iq_bytes(self, num_bytes: int) -> Optional[bytes]:
        """读满 num_bytes 原始 8-bit IQ 字节；连接断开返回 None。"""
        if self._sock is None:
            return None
        try:
            raw = self._recvexactly(int(num_bytes))
        except OSError:
            return None
        if raw is not None and len(raw) >= 2:
            # 字节路径同样计入真实数据流健康度（不重复计数：read_samples
            # 通过本方法取数，故计数只在这里做一次）。
            if self.state == STATE_STALE or self.state == STATE_CONNECTED:
                self._mark_connected()
            self._health.on_data(len(raw) // 2, n_bytes=len(raw))
        return raw

    def read_samples(self, num_samples: int) -> Optional[np.ndarray]:
        """读 num_samples 个复样本（complex64）。

        8-bit unsigned IQ → complex64 换算（对照 rtl_433 rtl_tcp_serve.py:56-62）：
            real = (I - 128) / 128.0
            imag = (Q - 128) / 128.0
        读不够（连接断开）返回 None，绝不返回零数组冒充有数据。
        """
        n = int(num_samples)
        if n <= 0:
            return np.empty(0, dtype=np.complex64)
        raw = self.read_iq_bytes(n * 2)
        if raw is None or len(raw) < n * 2:
            return None
        # interleaved I,Q → reshape(-1, 2)
        iq = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 2)
        i = iq[:, 0].astype(np.float32)
        q = iq[:, 1].astype(np.float32)
        real = (i - 128.0) / 128.0
        imag = (q - 128.0) / 128.0
        return (real + 1j * imag).astype(np.complex64)

    def data_health(self) -> dict:
        """可序列化的链路健康度（供 UI / agent 工具读取）。"""
        return self._health.snapshot(
            state=self.state,
            extra={
                "host": self.host,
                "port": self.port,
                "category": self.error_category,
                "code": self.error_code,
                "message": self.error,
                "suggestion": self.suggestion,
                "connected": self.connected,
                "server_tuner_type": self.tuner_type,
                "server_gain_count": self.tuner_gain_count,
            },
        )

    # ── 关闭 ─────────────────────────────────────────────────────────────
    def close(self):
        """关闭底层 socket（幂等）。

        只有在"运行中"状态才把状态翻回 disconnected；连接/握手失败已经写入
        failed 的 error/category 不会被 close 抹掉。
        """
        was_active = self.state in (STATE_CONNECTED, STATE_STALE, STATE_CONNECTING)
        if self._sock is not None:
            # 真握过手/握到一半的连接都占过服务端名额：关闭即启动断连冷却。
            _mark_target_closed(self.host, self.port)
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._health.on_disconnect()
        if was_active:
            self.state = STATE_DISCONNECTED


class RtlTcpDeviceAdapter:
    """把自研 RtlTcpClient 适配成 pyrtlsdr RtlSdr 风格对象。

    背景：RTLSDRBackend.connect() 的统一初始化序列（center_freq / sample_rate /
    gain / set_manual_gain_mode / set_agc_mode / set_direct_sampling / set_bias_tee /
    read_samples）是按 pyrtlsdr RtlSdr 的属性/方法接口写的。本适配器让
    RTLSDRBackend(host=...) 的 rtl_tcp 网络模式走本仓库自研、MIT、无 GPL 依赖的
    RtlTcpClient，而不必再装 pyrtlsdr 的 RtlSdrTcpClient。

    rtl_tcp 协议（rtl_tcp.c:316-375）只暴露 5 个命令：频率 / 采样率 / 增益模式 /
    增益 / 频偏校正。直采(direct sampling)、偏置供电(bias tee)、RTL 数字 AGC、
    tuner bandwidth 在协议里没有对应命令，这里显式映射为 no-op（记录调用但不下发），
    保持与本地 USB 路径相同的方法签名，上层无需分支。
    """

    def __init__(self, host: str, port: int = 1234, ppm: int = 0):
        self._client = RtlTcpClient(host, port)
        if not self._client.connect():
            # 与 pyrtlsdr 行为对齐：连不上就抛 OSError，由 RTLSDRBackend.connect()
            # 的 except 捕获并写进 status.error（含"连接失败"），绝不伪造 IQ。
            raise OSError(self._client.error or f"rtl_tcp 连接失败 {host}:{port}")
        # 本地缓存最近一次下发值，供 readback_hw_state 回读（rtl_tcp 无查询命令）。
        self._center_freq = 0
        self._sample_rate = 0.0
        self._gain = 0.0
        self._freq_correction = int(ppm)
        # 握手拿到的调谐器类型（rtl_tcp.c:623 htonl），供 _probe_tuner_type 之外的展示。
        self.tuner_type = self._client.tuner_type
        if ppm:
            if not self._client.set_freq_correction(int(ppm)):
                # 握手刚成功链路就断：如实让 connect() 失败，不带半死连接上线。
                raise OSError(self._client.error or "rtl_tcp 频偏校正下发失败")

    def _raise_if_dead(self, what: str) -> None:
        """命令下发失败时抛 OSError（pyrtlsdr 同款契约），绝不静默。

        上层 RTLSDRBackend._apply_frequency 靠「写抛异常 / 回读不匹配」判定
        调谐失败；若这里吞掉 False，写后回读读到的是刚更新的缓存，
        断线时三次重试全部"验证通过"，假调谐成功。
        """
        raise OSError(self._client.error or f"rtl_tcp {what}下发失败（链路已断开）")

    # ── pyrtlsdr 风格可读写属性 ──────────────────────────────────────────
    # 缓存只在命令真正下发成功后更新：rtl_tcp 无查询命令，缓存就是回读值，
    # 写失败还更新缓存 = 拿请求值冒充硬件状态。
    @property
    def center_freq(self) -> int:
        return self._center_freq

    @center_freq.setter
    def center_freq(self, value):
        if not self._client.set_frequency(int(value)):
            self._raise_if_dead("频率")
        self._center_freq = int(value)

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @sample_rate.setter
    def sample_rate(self, value):
        if not self._client.set_sample_rate(int(value)):
            self._raise_if_dead("采样率")
        self._sample_rate = float(value)

    @property
    def gain(self) -> float:
        return self._gain

    @gain.setter
    def gain(self, value):
        # dB 浮点 → 0.1dB 整数（RtlTcpClient.set_gain 内部先发 gain_mode=1 再发增益）
        if not self._client.set_gain(int(round(float(value) * 10))):
            self._raise_if_dead("增益")
        self._gain = float(value)

    @property
    def freq_correction(self) -> int:
        return self._freq_correction

    @freq_correction.setter
    def freq_correction(self, value):
        if not self._client.set_freq_correction(int(value)):
            self._raise_if_dead("频偏校正")
        self._freq_correction = int(value)

    # rtl_tcp 无 bandwidth 命令：接收端由 librtlsdr 按采样率自选模拟滤波器。
    @property
    def bandwidth(self) -> int:
        return 0

    @bandwidth.setter
    def bandwidth(self, value):
        return None

    # 能力声明（2026-11-11 工单：报告 #9）：rtl_tcp 协议只覆盖
    # 频率/采样率/增益模式/增益/频偏 五个命令，下列控制在协议层没有对应
    # 命令，统一声明"不支持"，由上层跳过并如实说明，绝不返回 True 冒充已生效。
    supports_bandwidth = False
    supports_agc_mode = False          # 仅 RTL2832 数字 AGC；tuner AGC 走 0x03
    supports_direct_sampling = False
    supports_bias_tee = False
    supports_offset_tuning = False

    # ── pyrtlsdr 风格方法（协议不支持的显式"不支持"）────────────────────
    def set_manual_gain_mode(self, mode):
        # 增益模式由 RtlTcpClient.set_gain 内部切 1=manual；AGC(0) 走 0x03=0。
        if not mode:
            if not self._client._send_cmd(RtlTcpClient.CMD_SET_GAIN_MODE, 0):
                self._raise_if_dead("增益模式")
        return True

    def set_agc_mode(self, enabled):
        # rtl_tcp 无独立的 RTL2832 数字 AGC 命令：明确不支持，不冒充生效。
        logger.info("rtl_tcp 协议无数字 AGC 命令，set_agc_mode(%s) 不支持", enabled)
        return False

    def set_direct_sampling(self, mode):
        # rtl_tcp 协议无直采命令：明确不支持（用不了 ≠ 设置成功）。
        logger.info("rtl_tcp 协议无直采命令，set_direct_sampling(%s) 不支持", mode)
        return False

    def set_bias_tee(self, enabled):
        # rtl_tcp 协议无偏置供电命令：明确不支持。
        logger.info("rtl_tcp 协议无偏置供电命令，set_bias_tee(%s) 不支持", enabled)
        return False

    def set_offset_tuning(self, enabled):
        logger.info("rtl_tcp 协议无 Offset Tuning 命令，不支持")
        return False

    def reset_buffer(self):
        return None

    # ── 数据面 ──────────────────────────────────────────────────────────
    def read_samples(self, num_samples: int):
        return self._client.read_samples(num_samples)

    def read_bytes(self, num_bytes: int) -> Optional[bytes]:
        """pyrtlsdr RtlSdr.read_bytes() 风格的原始字节读（8-bit CU8 交织）。

        直通底层 RtlTcpClient.read_iq_bytes()，不做 complex 往返量化——
        OpenDevice.read_samples() 的 uint8 路径拿到的就是线上原字节。
        连接断开返回 None（与 read_samples 一致，由上层转 DeviceDisconnectedError）。
        """
        return self._client.read_iq_bytes(int(num_bytes))

    # ── 链路状态与健康度（供 RTLSDRBackend 的 _ring_read / data_health 读取）──
    @property
    def link_state(self) -> str:
        return self._client.state

    def data_health(self) -> dict:
        return self._client.data_health()

    def close(self):
        self._client.close()


class RtlTcpBackend(SDRBackend):
    """rtl_tcp 网络源统一后端封装：继承 SDRBackend，与本地 USB 后端同接口。

    复用基类的 set_frequency/set_sample_rate/set_gain（带连接检查、范围钳位、
    失败回滚 status）和 _ThreadedRingReader（生产者线程 + 环形缓冲），
    上层 main_window / VFO / 解调链路无需感知底层是 USB 还是网络。
    """

    def __init__(self, host: str, port: int = 1234, ppm: int = 0,
                 idle_timeout: float = 5.0):
        device = SDRDevice(
            device_type="rtl_tcp",
            device_id=f"rtl_tcp_{host}_{port}",
            name=f"rtl_tcp {host}:{port}",
            # 与 RTLSDRBackend 同一频率/采样率量程（rtl_tcp 后端共用 RTL2832 前端）
            frequency_range=(500_000, 1_766_000_000),
            sample_rate_range=(225_001, 3_200_000),
            max_gain=49.6,
            supports_iq=True,
            supports_tx=False,
        )
        super().__init__(device)
        # 默认采样率走项目统一首选值（2.4 MS/s），不在这里另写一个字面量。
        # 远端服务端若不支持该档，握手后按其能力回落，status 回报实际值。
        self.status.sample_rate_hz = float(DEFAULT_SAMPLE_RATE_HZ)
        self._host = host
        self._port = int(port)
        self._ppm = int(ppm)
        self._idle_timeout = max(0.5, float(idle_timeout))
        self._client: Optional[RtlTcpClient] = None
        self._ring_reader: Optional[_ThreadedRingReader] = None
        self._reconnect_count: int = 0

    def connect(self) -> bool:
        """建连并下发初始设置，然后启动环形缓冲生产者线程。

        连不上（host 不可达 / 超时 / magic 不对）必须返回 False 且
        status.error 含"连接失败"，绝不伪造 IQ。
        """
        # 重连前彻底释放旧 socket/生产者线程：不留半开连接与野线程。
        if self._ring_reader is not None or self._client is not None:
            try:
                self.disconnect()
            except Exception as e:
                # 释放失败仍继续重建：旧句柄可能还占着端口，须留痕。
                logger.debug("重连前释放旧 rtl_tcp 连接失败: %s", e)
        self.status.link_state = "connecting"
        client = RtlTcpClient(
            self._host, self._port, idle_timeout=self._idle_timeout)
        if not client.connect():
            self._client = None
            self.status.connected = False
            self.status.link_state = "failed"
            self.status.error_category = client.error_category
            self.status.error_code = client.error_code
            # 确保 error 一定含"连接失败"硬红线关键字
            msg = (client.error
                   or user_message("missing_error_detail", context="RTL-TCP"))
            self.status.error = msg if "连接失败" in msg else f"连接失败: {msg}"
            logger.warning("RtlTcpBackend 连接失败: %s", self.status.error)
            return False

        self._client = client
        self.status.connected = True
        self.status.link_state = "connected"
        self.status.error = ""
        self.status.error_category = ""
        self.status.error_code = ""
        self._start_time = time.time()

        # 对照 RTLSDRBackend.connect：打开后逐项显式下发设置，不停在出厂默认。
        # 1) 采样率（先吸附到 SDR++ 离散档，见 _apply_sample_rate）
        if not self.set_sample_rate(self.status.sample_rate_hz):
            return self._connect_init_failed("采样率")
        # 2) 中心频率：SDRStatus 默认 98 MHz（FM 广播段），用户可预设
        target_freq = self.status.frequency_hz or 98_000_000.0
        if not self.set_frequency(target_freq):
            return self._connect_init_failed("中心频率")
        # 3) 频偏校正 ppm（含 0，避免上次残留）
        self.set_ppm(self._ppm)
        # 4) 手动增益 20.0 dB（=200 个 0.1dB 单位），首启不聋也不过载
        self.set_gain(20.0)

        # 启动生产者线程持续读 IQ 写环形缓冲（对照 RTLSDRBackend.connect
        # 里 _ThreadedRingReader(read_fn=..., block_size=8192, ring_size=1_000_000)）。
        self._ring_reader = _ThreadedRingReader(
            read_fn=self._ring_read,
            block_size=8192,
            ring_size=1_000_000,
        )
        try:
            self._ring_reader.start()
        except Exception as e:
            logger.warning("RtlTcpBackend 启动环形缓冲生产者失败: %s", e)
            self._ring_reader = None
        return True

    def _connect_init_failed(self, what: str) -> bool:
        """握手成功但初始化下发被拒：如实断开，不带半配置链路上线。

        继续往下跑会让「已连接」的链路停留在上一档采样率/中心频率，而
        status 里写的是新值——用户看到的调谐状态是假的。原因取自后端
        写好的 status.error（含被拒的具体值），并通过连接失败返回给上层。
        """
        detail = self.status.error or "对端拒绝该设置"
        try:
            self.disconnect()
        except Exception as e:
            # 初始化失败已由 status.error + 返回 False 上报，这里只补
            # 「断开本身也失败」这一层：否则端口可能一直被占着。
            logger.debug("初始化失败后断开 rtl_tcp 连接也失败: %s", e)
        self.status.connected = False
        self.status.link_state = "failed"
        self.status.error = f"连接初始化{what}下发失败: {detail}"
        logger.warning("RtlTcpBackend %s", self.status.error)
        return False

    def _ring_read(self, num_samples: int) -> Optional[np.ndarray]:
        """生产者读：把 stale / disconnected / failed 如实写进 status。"""
        if self._client is None:
            return None
        out = self._client.read_samples(num_samples)
        if out is None or len(out) == 0:
            state = self._client.state
            if state == STATE_STALE:
                # socket 仍在：显式降级，不翻 connected，但不许显示"正常在线"
                self.status.link_state = STATE_STALE
                self.status.error_category = self._client.error_category
                self.status.error_code = self._client.error_code
                self.status.error = self._client.error
                health = self._client.data_health()
                self.status.last_data_age_s = health.get("last_data_age_s")
            else:
                self.status.connected = False
                self.status.link_state = STATE_DISCONNECTED
                self.status.error_category = self._client.error_category
                self.status.error_code = self._client.error_code
                self.status.error = (
                    self._client.error or "读取 IQ 失败：连接已断开"
                )
            return None
        if self.status.link_state in (STATE_STALE, STATE_DISCONNECTED, STATE_FAILED):
            self.status.link_state = STATE_CONNECTED
            self.status.error = ""
            self.status.error_category = ""
            self.status.error_code = ""
        self._last_ring_data_time = time.time()
        self.status.last_data_age_s = 0.0
        return out

    def data_health(self) -> dict:
        """链路健康度：客户端真实计数 + 后端环形缓冲指标。"""
        st = self.get_status()
        base = self._client.data_health() if self._client is not None else {}
        out = {
            "backend": "RtlTcpBackend",
            "state": st.link_state or "disconnected",
            "connected": bool(st.connected),
            "category": st.error_category,
            "code": st.error_code,
            "message": st.error,
            "suggestion": base.get("suggestion", ""),
            "samples_total": int(st.samples_read),
            "dropped_samples": int(st.dropped_samples),
            "drop_ratio": (
                st.dropped_samples / max(1, st.samples_read + st.dropped_samples)
            ),
            "buffer_fill": int(st.buffer_fill),
            "last_data_age_s": st.last_data_age_s,
            "expected_rate_hz": st.sample_rate_hz,
            "reconnect_count": int(self._reconnect_count),
        }
        for k in ("bytes_total", "gap_events", "observed_rate_hz", "rate_ratio"):
            if k in base:
                out[k] = base[k]
        return out

    def _apply_frequency(self, freq_hz: float) -> bool:
        """真正写远端 set freq；成功后清环形缓冲（丢旧频残留 IQ）。"""
        if self._client is None:
            return False
        ok = self._client.set_frequency(int(freq_hz))
        if ok and self._ring_reader is not None:
            self._ring_reader.clear()
        return ok

    def _apply_sample_rate(self, rate_hz: float) -> bool:
        """吸附到 RTLSDRBackend 的 SDR++ 离散采样率档，再下发；成功后清 ring。"""
        if self._client is None:
            return False
        snapped = RTLSDRBackend.nearest_sample_rate(rate_hz)
        if int(snapped) != int(rate_hz):
            logger.info(
                "rtl_tcp 采样率 %.0f Hz 吸附到离散档 %.0f Hz", rate_hz, snapped)
        ok = self._client.set_sample_rate(int(snapped))
        if ok and self._ring_reader is not None:
            self._ring_reader.clear()
        return ok

    def _resolve_applied_sample_rate(self, rate_hz: float) -> float:
        """真正生效值 = 吸附后的离散档（与 _apply_sample_rate 实际下发值一致）。

        基类默认返回请求值，且 set_sample_rate 成功后用它回写 status——
        不覆写就会把请求值盖回（2.000M vs 实发 2.048M），DSP fs_in 与真实
        流率分叉。生效值只能有一个事实源：下发什么就回读什么。
        """
        return float(RTLSDRBackend.nearest_sample_rate(rate_hz))

    def _apply_gain(self, gain_db: float) -> bool:
        """dB → 0.1dB 单位整数，下发 opcode 0x03。"""
        if self._client is None:
            return False
        gain_tenths = int(round(gain_db * 10))
        return self._client.set_gain(gain_tenths)

    # ── 协议层不存在的控制：显式"不支持"，不冒充成功（报告 #9）──────────
    # 旧行为：继承基类默认实现，带宽/AGC 直接 return True，直采/偏置/偏移在
    # 设备适配器里是空操作也 return True —— 面板显示"已生效"，远端什么都没变。
    def _apply_bandwidth(self, bw_hz: float) -> bool:
        """rtl_tcp 协议没有带宽命令，模拟滤波器由采样率决定。"""
        self.status.error = (
            "rtl_tcp 协议没有带宽命令（远端模拟滤波器由采样率决定），"
            f"带宽 {int(bw_hz) / 1000:.0f} kHz 未生效")
        logger.info("rtl_tcp 不支持带宽设置：请求 %.0f Hz 未下发", bw_hz)
        return False

    def _apply_agc(self, enabled: bool) -> bool:
        """AGC 只等价于 tuner 增益模式（0x03 真实下发），无数字 AGC。

        远端 rtl_tcp 的 AGC = rtlsdr_set_tuner_gain_mode(0)，这条是真实命令；
        RTL2832 的数字 AGC 协议里没有，不再"顺带"返回成功去冒充它。
        """
        if self._client is None:
            return False
        ok = self._client.set_agc(bool(enabled))
        if not ok:
            self.status.error = "AGC 下发失败：rtl_tcp 增益模式命令未发出"
        return ok

    def set_bias_tee(self, enabled: bool) -> bool:
        self.status.error = "rtl_tcp 协议没有偏置供电命令，无法给有源天线供电"
        logger.info("rtl_tcp 不支持偏置供电：请求 %s 未下发", enabled)
        return False

    def set_direct_sampling(self, branch: str = "q") -> bool:
        self.status.error = "rtl_tcp 协议没有直采命令，远端无法切换 HF 直采"
        logger.info("rtl_tcp 不支持直采：请求 %s 未下发", branch)
        return False

    def supports_offset_tuning(self) -> bool:
        """rtl_tcp 协议没有 offset tuning 命令，连接流程应跳过而不是报错。"""
        return False

    def set_offset_tuning(self, enabled: bool) -> bool:
        self.status.error = "rtl_tcp 协议没有 Offset Tuning 命令，DC 抵消不可用"
        logger.info("rtl_tcp 不支持 Offset Tuning：请求 %s 未下发", enabled)
        return False

    def set_ppm(self, ppm: int) -> bool:
        """保存并下发晶振频偏校正（ppm）。未连接时仅保存，connect 时再发。"""
        self._ppm = int(ppm)
        if self._client is None:
            return True
        return self._client.set_freq_correction(self._ppm)

    def read_samples(self, num_samples: int) -> Optional[np.ndarray]:
        """优先从环形缓冲读；未启动 ring 时兜底直接同步读 socket。"""
        if not self.status.connected:
            return None
        if self._ring_reader is not None:
            try:
                samples = self._ring_reader.read(num_samples, timeout=1.0)
            except Exception as e:
                # 与「缓冲里暂时没数据（None）」区分：这里是读挂了。
                logger.debug("环形缓冲读失败：%s: %s", type(e).__name__, e)
                return None
            if samples is None:
                return None
            self._samples_read += len(samples)
            return samples
        # 兜底：ring 未启动时直接同步读
        if self._client is not None:
            samples = self._client.read_samples(num_samples)
            if samples is not None:
                self._samples_read += len(samples)
            return samples
        return None

    def disconnect(self):
        """先关 socket 唤醒生产者 → 再停生产者线程 → 标记断开。

        顺序不能反：生产者可能正阻塞在 ``recv``（socket 超时 = idle_timeout，
        默认 5s）。先 ``_ring_reader.stop()`` 会白等 2s 的 join 超时；超时后
        ``_ThreadedRingReader.stop()`` 已经把 ``_thread`` 置 None，生产者线程
        会在 ``disconnect()`` 返回后继续存活一段（实测 10 轮里有 1 轮采到
        存活的 mbdsdr-ring-producer）。先关 socket 让 recv 立即出错返回，
        join 就能立刻收割。
        """
        if self._client is not None:
            try:
                # 只关 socket，不先置 None：避免生产者读到 None 的竞态
                self._client.close()
            except Exception as e:
                # 关不掉时生产者线程可能继续存活，随后 join 会超时收不到，
                # 属于必须能查的收尾异常。
                logger.debug("关闭 rtl_tcp 客户端 socket 失败: %s", e)
        if self._ring_reader is not None:
            try:
                self._ring_reader.stop()
            except Exception as e:
                logger.debug("停止 rtl_tcp 环形读取线程失败: %s", e)
            self._ring_reader = None
        self._client = None
        self._last_ring_data_time = None
        super().disconnect()

    def close(self):
        """disconnect 的别名（与 SDRDevice 生命周期习惯对齐）。"""
        self.disconnect()
