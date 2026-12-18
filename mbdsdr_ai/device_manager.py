# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 统一设备抽象层
================================

对照上游（见 docs/learn/sdrpp_gnuradio_port.md 第一节）：

  - SourceManager 注册表           <-> core/src/signal_path/source.h:9-56
  - SourceHandler 回调打包         <-> core/src/signal_path/source.h:13-22
  - selectSource 接线 IQ 流        <-> core/src/signal_path/source.cpp:42-60
  - 每个源模块独立 .so             <-> source_modules/rtl_tcp_source/src/main.cpp:24-94

SDR++ 的设计是"每个硬件一个插件模块，靠 SourceManager 注册表胶水"。
我们的增强：一个 Python 类 DeviceManager 统一枚举/打开/关闭所有驱动
（RTL-SDR via pyrtlsdr、SoapySDR、HackRF/BladeRF/PlutoSDR 探测），
上层 UI / VFO / 解调链不需要感知具体厂商。

硬红线（与 SDR++ source.cpp:43-45 "select non existent source -> error" 一致）：
  - 无设备时 list_devices() 返回 []，绝不伪造一个"虚拟 RTL-SDR"。
  - 打开不存在/已拔出的设备抛 DeviceNotFoundError。
  - read_samples() 期间设备拔出抛 DeviceDisconnectedError，不崩。
  - 所有可选驱动（pyrtlsdr / SoapySDR）导入失败时静默降级，不影响其它驱动枚举。
  - 序列号读不到时 serial 保持空串并置 has_stable_identity=False（身份不可分辨），
    绝不用枚举序号("rtl-0"/"soapysdr-0")或可改的 label 拼一个会变的假身份。
"""

from __future__ import annotations

import logging
import threading
import time
import queue
import collections
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from .bounded_read import BoundedReader, DEFAULT_READ_TIMEOUT_S
from .device_owner import AI_OWNER, OWNER_CHANNEL_MCP

logger = logging.getLogger(__name__)

#: 纯拉流（没开声卡）时，``read_audio`` 停止调用多久后音频工作线程自动退出。
#: 设备读是单通道（``OpenDevice._reader`` 只允许一次在途请求），闲着还占着会
#: 把读谱/录制饿死；2 秒足够覆盖正常拉流间隔，又不会让空闲进程永久持锁。
AUDIO_PULL_IDLE_S = 2.0


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------
class DeviceError(Exception):
    """设备层根异常。"""


class DeviceNotFoundError(DeviceError):
    """尝试打开/引用一个不存在的设备。"""


class DeviceDisconnectedError(DeviceError):
    """读样本期间设备被拔出（或连接断开）。下次应重新 list_devices()。"""


def _release_owner_claim(key: str, owner: Optional[str] = None,
                         claim_id: Optional[str] = None) -> str:
    """归还跨进程占用登记，返回 released/replaced/missing/failed。

    空键（网络源）视为 missing；带 claim_id 时，旧句柄不能删除新句柄的登记。
    ``kill -9`` 时这里不会执行——那种情况靠登记里的 pid + 进程启动时间在
    下一次 claim 时被 :func:`sdr_backend.release_stale_owners` 清掉。
    """
    if not key:
        return "missing"
    try:
        from .device_owner import _release_active_owner_result
        return _release_active_owner_result(
            str(owner or ""), key, claim_id=claim_id)
    except Exception as e:
        logger.warning("释放设备占用登记失败（%s）：%s", key, e)
        return "failed"


# ---------------------------------------------------------------------------
# DeviceInfo：一次枚举快照
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DeviceInfo:
    """一台 SDR 设备的静态描述。

    Attributes:
        name:        人类可读名（如 "RTL-SDR #0 (Realtek RTL2838UHIDIR)"）。
        driver:      驱动键（"rtlsdr" / "soapysdr" / "hackrf" / "bladerf" / "plutosdr"）。
        serial:      USB 序列号 / 设备唯一 id；同型号多棒时靠它区分。
                     读不到就是空串——**绝不拼 "rtl-0" 这类枚举序号冒充身份**。
        sample_rates: 支持的采样率列表（Hz）。空列表表示"未声明，用驱动默认"。
        gains:       支持的增益档位列表（dB）。空列表表示 AGC-only 或未探测到。
        enum_index:  本次枚举中的位置。只是定位符，拔插/换口会变，不参与身份。
    """

    name: str
    driver: str
    serial: str
    sample_rates: Tuple[float, ...] = field(default_factory=tuple)
    gains: Tuple[float, ...] = field(default_factory=tuple)
    # rtl_tcp 网络源的 host/port（本地 USB 设备为空元组）。driver="rtltcp"
    # 时由 _probe_rtltcp 从 MBDSDR_RTL_TCP env 登记并供 _open_rtltcp 使用。
    endpoint: Tuple[str, int] = ("", 0)
    # 本次枚举位置：序列号缺失时用于定位，不能当身份（换口会变）。
    enum_index: int = -1
    # 统一枚举（sdr_backend.enumerate_all_sdr_devices）里的 canonical 条目。
    # open() 用它算身份键并 claim 占用——必须与桌面端/AI 侧同源，否则同一根
    # 棒在两边算出不同键，跨进程互斥形同虚设。网络源（rtltcp）为空：不占本地硬件。
    identity: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_stable_identity(self) -> bool:
        """是否有跟设备走、拔插不变的标识（序列号）。

        空串表示「读不到」，不是「身份是空」：此时设备仍然可见、可打开，
        但任何依赖身份的功能（占用登记、记住连接参数）都必须把它当不可分辨，
        不能按枚举序号分一个新身份。
        """
        return bool(str(self.serial).strip())

    @property
    def identity_warning(self) -> str:
        """身份不可分辨时的可见提示；可用时为空串。"""
        if self.has_stable_identity:
            return ""
        return (
            f"{self.name} 读不到序列号，身份不可分辨："
            f"只按本次枚举位置 {self.enum_index} 临时定位，拔插/换口后可能指向别的机器；"
            "设备占用与连接参数不会跟随这台设备。"
        )

    @property
    def device_key(self) -> str:
        """枚举/监控用的键。

        序列号可用时 = `driver:serial`（稳定身份）；读不到时复用
        sdr_backend.device_identity_key 的临时写法 `driver|index:n`，
        并在 has_stable_identity 上明确标为不可分辨。

        拼写与 canonical 键（``driver|serial:<sn>``）不同：这是面向用户/CLI
        的标识（``--device rtlsdr:SN`` 已被脚本使用）。跨进程占用比较**不用**
        它，而用 ``identity`` 算出的 canonical 键（见 ``open()``），保证与
        桌面端 / AI 侧同一根棒得到同一个键。
        唯一定义在 ``device_identity.manager_key``，此处不再写第二份 f-string。
        """
        from .device_identity import manager_key
        return manager_key(self.driver, self.serial, self.enum_index)


# ---------------------------------------------------------------------------
# 已打开设备句柄（薄包装，统一 read_samples / set_* 接口）
# ---------------------------------------------------------------------------
class OpenDevice:
    """一次 open() 后拿到的活动设备句柄。

    生命周期：DeviceManager.open(info) -> OpenDevice；用完 close()。
    read_samples(n) 返回 complex64 ndarray；设备拔出抛 DeviceDisconnectedError。
    """

    def __init__(self, info: DeviceInfo, backend: Any,
                 read_timeout_s: Optional[float] = None):
        self.info = info
        self._backend = backend  # 具体驱动对象（rtlsdr.RtlSdr / SoapySDR.Device / ...）
        self._closed = False
        #: 驱动/音频/claim 是否已经执行过关闭。``_closed`` 会在读写故障时
        #: 提前置真，不能拿它代替资源清理状态，否则 close() 会漏掉后端和 claim。
        self._resources_closed = False
        #: 置 ``_closed`` 的原因（句柄写坏/原生异常）；空串=正常关闭。
        self._close_reason: str = ""
        #: 调谐器型号（"FC0012" / "R820T" / "Unknown" / ""）。频率预检的唯一依据。
        self.tuner_name: str = self._resolve_tuner_name(info, backend)
        self._lock = threading.Lock()
        #: 单次设备读的等待上限。pyrtlsdr 的 read_bytes 没有 timeout 形参，
        #: 真机实测 read_bytes(16384) 12 秒无返回；没有上限时 CLI/录制会永久挂起。
        self._read_timeout_s = (float(read_timeout_s)
                                if read_timeout_s is not None
                                else DEFAULT_READ_TIMEOUT_S)
        self._reader = BoundedReader(
            lambda n: self._backend.read_bytes(n),
            self._read_timeout_s,
            name=f"mbdsdr-read-{info.driver or 'dev'}",
        )
        #: 最近一次没拿到样本时的结构化原因（成功读后清空）：
        #: ``{"code", "message", "device", "timeout_s", "requested_samples"}``。
        self.last_read_reason: Optional[Dict[str, Any]] = None
        #: 超时日志节流（录制泵/音频泵每几毫秒就重试，同一原因不能刷屏）。
        self._last_timeout_log_at = 0.0
        #: open() 成功时登记的设备占用键；close() 时归还（空串=网络源不登记）。
        self._claim_key: str = ""
        #: claim 时的入口身份；不能在 close 时重读可能已变化的进程默认值。
        self._claim_owner: Optional[str] = None
        #: 同设备重复打开时区分新旧句柄，防止旧 close 释放新 claim。
        self._claim_id: Optional[str] = None
        self._backend_closed = False
        # ── ReceiveChain 实时音频（信道滤波/立体声/去加重 → 声卡）──
        self._sample_rate_hz: Optional[float] = None
        self._chain: Any = None
        self._chain_mode: str = "WFM"
        self._audio_player: Any = None
        self._audio_thread: Optional[threading.Thread] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._raw_q: Any = None
        self._audio_stop = threading.Event()
        self._audio_out_q: "collections.deque" = collections.deque()
        self._audio_lock = threading.Lock()
        #: 最近一次 ``read_audio`` 拉流的 monotonic 时刻。纯拉流（无声卡）时
        #: 读线程按它判空闲：没人拉了必须停，否则会永久独占设备的单读通道，
        #: 让读谱/录制这些同样走 ``read_samples`` 的消费者永远拿 ``read_inflight``。
        self._audio_last_pull = 0.0

    # -- 配置 ---------------------------------------------------------------
    @staticmethod
    def _resolve_tuner_name(info: DeviceInfo, backend: Any) -> str:
        """解析调谐器型号，供频率预检使用（解析不出给 ``"Unknown"``/``""``）。

        - rtlsdr：优先统一身份条目的 ``product``（= 枚举到的 tuner 名），
          其次从显示名括号里取（如 ``RTL-SDR #0 (FC0012)``）。
        - rtltcp：手包里带回的 tuner_type 枚举值（rtl_tcp.c:623）。
        - 其他驱动：空串（不适用 RTL 调谐器频率表）。
        """
        driver = str(getattr(info, "driver", "") or "")
        if driver == "rtlsdr":
            identity = getattr(info, "identity", None) or {}
            product = str(identity.get("product", "") or "").strip()
            if product:
                return product
            name = str(getattr(info, "name", "") or "").strip()
            if name.endswith(")") and "(" in name:
                inner = name[:-1].rsplit("(", 1)[1].strip()
                if inner:
                    return inner
            return "Unknown"
        if driver == "rtltcp":
            from . import rtlsdr_params
            try:
                tcode = int(getattr(backend, "tuner_type", 0) or 0)
            except (TypeError, ValueError):
                tcode = 0
            return rtlsdr_params.TUNER_ENUM_TO_NAME.get(tcode, "Unknown")
        return ""

    @property
    def tuning_range_hz(self) -> Tuple[float, float]:
        """调谐器实际可调区间 (min_hz, max_hz)；``(0.0, 0.0)`` = 不声明。"""
        from . import rtlsdr_params
        return rtlsdr_params.effective_frequency_range(self.tuner_name)

    def _disconnected_text(self, fallback: str) -> str:
        """故障关断后的错误文案：带原因时优先（用户才知道要重连）。"""
        return self._close_reason or fallback

    def _fault(self, action: str, exc: BaseException) -> None:
        """原生层异常后把句柄判死：后续任何访问都只报错，不再触达硬件。"""
        self._closed = True
        self._close_reason = (
            f"{action}失败后设备句柄不可复用（{exc}），请重新连接")
        raise DeviceDisconnectedError(self._close_reason) from exc

    def set_sample_rate(self, rate_hz: float) -> None:
        if self._closed:
            raise DeviceDisconnectedError(
                self._disconnected_text("设备已关闭"))
        try:
            self._backend.sample_rate = float(rate_hz)
        except Exception as e:
            logger.debug("写入采样率失败，句柄判死: %s", e)
            self._fault("设置采样率", e)
        self._sample_rate_hz = float(rate_hz)
        # 链按旧采样率构建，速率变了必须重建
        self._chain = None

    def set_frequency(self, freq_hz: float) -> None:
        if self._closed:
            raise DeviceDisconnectedError(
                self._disconnected_text("设备已关闭"))
        hz = float(freq_hz)
        # 越界预检必须在下发之前：真机实测一次 1090 MHz 写频失败就会写坏
        # 句柄（随后 gain/读样本 access violation），只能重连换新句柄。
        lo, hi = self.tuning_range_hz
        if hi > 0.0 and not (lo <= hz <= hi):
            # 延迟导入：mbdsdr_ai.core 反向 import 本模块，模块级会成环。
            from .core.errors import FrequencyOutOfRangeError
            raise FrequencyOutOfRangeError(
                f"请求频率 {hz / 1e6:.3f} MHz 超出调谐器 {self.tuner_name} "
                f"的实际可调范围 {lo / 1e6:.3f}-{hi / 1e6:.3f} MHz",
                min_freq=lo, max_freq=hi,
            )
        try:
            self._backend.center_freq = hz
        except Exception as e:
            logger.debug("写入中心频率失败，句柄判死: %s", e)
            self._fault("设置频率", e)

    def set_gain(self, gain_db: float) -> None:
        if self._closed:
            raise DeviceDisconnectedError(
                self._disconnected_text("设备已关闭"))
        db = float(gain_db)
        try:
            self._backend.gain = db
        except (OSError, AttributeError) as e:
            # 有些设备 gain 是 set_gain(value) 方法
            if not hasattr(self._backend, "set_gain"):
                self._fault("设置增益", e)
            try:
                self._backend.set_gain(db)
            except Exception as e2:
                logger.debug("调用 set_gain() 失败，句柄判死: %s", e2)
                self._fault("设置增益", e2)
        except Exception as e:
            logger.debug("写入增益失败，句柄判死: %s", e)
            self._fault("设置增益", e)

    # -- 读样本 -------------------------------------------------------------
    def read_samples(self, n: int) -> np.ndarray:
        """读 n 个复样本（complex64）。设备拔出抛 DeviceDisconnectedError。

        驱动读**有界**（默认 :data:`bounded_read.DEFAULT_READ_TIMEOUT_S`）：
        pyrtlsdr 的 ``read_bytes`` 没有 timeout 形参，真机实测会 12 秒不返回；
        超时返回空数组并把 ``code/message/device/timeout_s`` 写进
        :attr:`last_read_reason`，绝不无限阻塞调用方。
        """
        if self._closed:
            raise DeviceDisconnectedError(
                self._disconnected_text("设备已关闭"))
        n = int(n)
        if n <= 0:
            return np.empty(0, dtype=np.complex64)
        with self._lock:
            try:
                # pyrtlsdr: read_bytes(n*2) -> bytes (uint8 I/Q 交织)
                # 我们统一转 complex64
                raw, code, message = self._reader.read(n * 2)
            except (OSError, IOError) as e:
                self._closed = True
                self.last_read_reason = {
                    "code": "read_error",
                    "message": f"读样本失败，设备可能已拔出: {e}",
                    "device": self.info.name,
                    "timeout_s": self._read_timeout_s,
                    "requested_samples": n,
                }
                raise DeviceDisconnectedError(
                    f"读样本失败，设备可能已拔出: {e}"
                ) from e
            if raw is None and code:
                # 驱动卡死/上一次读仍在途：如实返回空数组 + 原因，不伪造样本。
                self.last_read_reason = {
                    "code": code,
                    "message": message,
                    "device": self.info.name,
                    "timeout_s": self._read_timeout_s,
                    "requested_samples": n,
                }
                now = time.monotonic()
                if now - self._last_timeout_log_at >= 1.0:
                    self._last_timeout_log_at = now
                    logger.warning("读样本未返回（%s）：%s", self.info.name, message)
                return np.empty(0, dtype=np.complex64)
            if raw is None or len(raw) < n * 2:
                # 驱动自己返回 None（rtl_tcp 断开等）或短读：仍按设备断开处理。
                self._closed = True
                self.last_read_reason = {
                    "code": "short_read",
                    "message": (f"读样本不足（{len(raw) if raw else 0}/"
                                f"{n * 2} 字节），设备断开"),
                    "device": self.info.name,
                    "timeout_s": self._read_timeout_s,
                    "requested_samples": n,
                }
                raise DeviceDisconnectedError(
                    f"读样本不足（{len(raw) if raw else 0}/{n*2} 字节），设备断开"
                )
            self.last_read_reason = None
            arr = np.frombuffer(bytes(raw), dtype=np.uint8).reshape(-1, 2)
            i = arr[:, 0].astype(np.float32)
            q = arr[:, 1].astype(np.float32)
            # pyrtlsdr 给的是 unsigned 8-bit（0..255，128=零），与 rtl_tcp 一致
            return (((i - 128.0) / 128.0) + 1j * ((q - 128.0) / 128.0)).astype(
                np.complex64
            )

    # -- 实时音频（ReceiveChain → 声卡）-------------------------------------
    def _ensure_chain(self, mode: str) -> Any:
        mode = (mode or "WFM").upper()
        if self._chain is None or self._chain_mode != mode:
            if self._sample_rate_hz is None:
                return None
            try:
                from .receive_chain import ReceiveChain
                self._chain = ReceiveChain(fs_in=self._sample_rate_hz, mode=mode)
                self._chain_mode = mode
            except Exception as e:  # noqa: BLE001 - 建链失败按无链返回
                logger.debug("构建接收链失败，按未建链继续: %s", e)
                self._chain = None
        return self._chain

    def set_deemphasis(self, tau_us: str) -> bool:
        """运行期切换去加重档位（none/22us/50us/75us）。

        未在跑音频链时先按当前模式建链再设置（与 set_squelch 同口径的
        懒建链）；非法档名由 ReceiveChain 抛 ValueError，本方法如实向上传
        （调用方负责转用户可读错误）。
        """
        chain = self._chain or self._ensure_chain(self._chain_mode)
        if chain is None:
            return False
        chain.set_deemphasis(tau_us)
        return True

    def set_iq_invert(self, invert: bool) -> bool:
        """运行期切换 I/Q 反相（sdrpp IqInvert 口径：复共轭=边带镜像）。

        委托 ReceiveChain 的 IQCorrector（增益/正交误差校正器，本次只翻其
        invert 标志——两件事互不依赖，可叠加）。未建链时懒建链；后端/链路
        不可用时返回 False 由调用方转诚实错误。
        """
        chain = self._chain or self._ensure_chain(self._chain_mode)
        if chain is None:
            return False
        setter = getattr(chain, "set_iq_invert", None)
        if setter is None:
            return False
        setter(bool(invert))
        return True

    def start_audio(self, mode: str = "WFM") -> bool:
        """启动 ReceiveChain 实时播放线程。已在跑返回 True；无法建链返回 False。

        注意「线程在跑」不等于「有声音」：纯 ``read_audio`` 拉流会先起同一对
        工作线程但没有声卡。这里只在播放器缺失时补建，已跑的数据面直接复用。
        """
        if self._audio_threads_alive() and self._audio_player is not None:
            return True
        chain = self._ensure_chain(mode)
        if chain is None:
            return False
        if self._audio_player is None:
            try:
                from .audio_out import AudioPlayer
                channels = 2 if chain.is_stereo else 1
                self._audio_player = AudioPlayer(sample_rate=48000,
                                                 channels=channels)
                try:
                    self._audio_player.start()
                except Exception as e:
                    # 无声卡时降级为只缓冲，不崩；但要留下「为什么没声」。
                    logger.debug("声卡启动失败（降级为只缓冲）: %s", e)
            except Exception as e:  # noqa: BLE001 - 播放器不可用改为只缓冲
                logger.debug("创建音频播放器失败，降级为只缓冲: %s", e)
                self._audio_player = None
        return self.ensure_audio_worker(mode)

    def _audio_threads_alive(self) -> bool:
        """读线程与链线程是否都在跑（半死状态按「没跑」处理，需整体重启）。"""
        t = self._audio_thread
        r = self._reader_thread
        return bool(t is not None and t.is_alive()
                    and r is not None and r.is_alive())

    def ensure_audio_worker(self, mode: str = "") -> bool:
        """确保「设备读线程 + 链处理线程」在跑（不需要声卡）。

        过去只有 ``start_audio()`` 才会起这两条线程，于是只用 ``read_audio()``
        的调用方（CLI/录制/工具面）每次都在同一个线程里同步「读 192k 样本 +
        跑链」——2.4 MS/s NFM 真机实测只有 0.675× 实时，30 s 窗口只出 21 s
        音频。这里把数据面线程与声卡解耦：只拉流也走并行队列。

        每次重启都换一个**新的** stop 事件/队列并作为参数交给新线程：旧线程
        可能还阻塞在设备读里（有界读最多 2 s），共享同一个事件会让它醒来后
        继续跑，和新线程争抢同一个队列。
        """
        self._audio_last_pull = time.monotonic()
        if self._audio_threads_alive():
            return True
        if self._closed:
            return False
        chain = self._ensure_chain(mode or self._chain_mode)
        if chain is None:
            return False
        # 停旧一代：旧线程持有旧事件，join 超时也不会被“复活”。
        self._audio_stop.set()
        for old in (self._reader_thread, self._audio_thread):
            if old is not None and old.is_alive():
                old.join(timeout=0.3)
        stop = threading.Event()
        raw_q: "queue.Queue" = queue.Queue(maxsize=8)
        self._audio_stop = stop
        self._raw_q = raw_q
        with self._audio_lock:
            self._audio_out_q.clear()
        self._reader_thread = threading.Thread(
            target=self._reader_loop, args=(stop, raw_q),
            name="dev-reader", daemon=True)
        self._audio_thread = threading.Thread(
            target=self._audio_loop, args=(stop, raw_q),
            name="dev-dsp", daemon=True)
        self._reader_thread.start()
        self._audio_thread.start()
        return True

    def _audio_pull_active(self) -> bool:
        """数据面是否还有消费需求：有声卡就永远有，纯拉流看最近一次调用。"""
        if self._audio_player is not None:
            return True
        return (time.monotonic() - self._audio_last_pull) <= AUDIO_PULL_IDLE_S

    def _reader_loop(self, stop: threading.Event,
                     raw_q: "queue.Queue") -> None:
        READ_BLOCK = 16384
        while not stop.is_set():
            if not self._audio_pull_active():
                break  # 纯拉流空闲：让出设备读通道，别饿死读谱/录制
            try:
                iq = self.read_samples(READ_BLOCK)
            except Exception as e:  # noqa: BLE001 - 单次读失败短退避重试
                # 音频泵每 20ms 一轮：同一故障只留首个，避免刷屏。
                if not getattr(self, "_reader_read_error_logged", False):
                    self._reader_read_error_logged = True
                    logger.debug("音频读线程读样本失败（后续同类只留首个）: %s", e)
                stop.wait(0.02)
                continue
            if iq is None or len(iq) == 0:
                stop.wait(0.01)
                continue
            # 有界投递：DSP 跟不上时阻塞形成背压，不占内存
            while not stop.is_set() and self._audio_pull_active():
                try:
                    raw_q.put(iq, timeout=0.1)
                    break
                except queue.Full:
                    # 有界队列满＝DSP 落后，背压期间继续等，不是异常。
                    continue

    def _audio_loop(self, stop: threading.Event,
                    raw_q: "queue.Queue") -> None:
        while not stop.is_set():
            if not self._audio_pull_active():
                break
            try:
                iq = raw_q.get(timeout=0.1)
            except queue.Empty:
                # 正常空读：读线程暂时没投递，继续等。
                continue
            # 每轮重新解析链：set_sample_rate()/set_demod() 会把 _chain 置空或
            # 换模式，若继续用旧引用会静默死在 AttributeError 里（不出声也不报错）。
            chain = self._ensure_chain(self._chain_mode)
            if chain is None:
                stop.wait(0.01)
                continue
            try:
                audio = chain.process(iq)
            except Exception as e:  # noqa: BLE001 - 单块处理失败跳过该块
                # 每块音频都走这里：同一故障只留首个，避免 debug 刷屏。
                if not getattr(self, "_chain_process_error_logged", False):
                    self._chain_process_error_logged = True
                    logger.debug("音频链处理失败（后续同类只留首个）: %s", e)
                continue
            if audio is None or len(audio) == 0:
                continue
            if self._audio_player is not None:
                try:
                    self._audio_player.write(audio)
                except Exception as e:
                    # 每块音频都会走这里：同一故障只记一次，避免 debug 刷屏。
                    if not getattr(self, "_audio_write_logged", False):
                        self._audio_write_logged = True
                        logger.debug(
                            "声卡写入失败（后续同类只计数不刷屏，降级为只缓冲）: %s", e)
            with self._audio_lock:
                self._audio_out_q.append(audio)
                total = sum(b.shape[0] if hasattr(b, "shape") else len(b)
                            for b in self._audio_out_q)
                while total > 240000 and self._audio_out_q:
                    old = self._audio_out_q.popleft()
                    total -= old.shape[0] if hasattr(old, "shape") else len(old)

    def read_audio(self, num_samples: int, mode: str = "WFM"):
        """取**至多** num_samples 个 48k 音频（float32）。

        **不再退化为同步串行**：无播放线程时也先把「读线程 + 链线程」拉起来，
        再从输出队列凑数。旧实现的同步分支在 2.4 MS/s NFM 下只有 0.675× 实时
        （读与链串行叠加），R6 30 s 录制窗口只出 21 s 音频。

        一次调用最多等 1 s：攒够 num_samples 立即返回，攒不够就返回已攒到的
        部分（流式调用方按批循环；旧同步实现每次也只返回一块，且对较大 n
        远少于请求量）。
        """
        num_samples = int(num_samples)
        if num_samples <= 0:
            return np.zeros(0, dtype=np.float32)
        # 先续上「有人在拉」的心跳：工作线程按它判空闲，空闲 2 s 自动让出设备。
        self._audio_last_pull = time.monotonic()
        if not self._audio_threads_alive():
            self.ensure_audio_worker(mode)
        if self._audio_threads_alive():
            collected, got = [], 0
            deadline = time.time() + 1.0
            while got < num_samples and time.time() < deadline:
                with self._audio_lock:
                    blk = self._audio_out_q.popleft() if self._audio_out_q else None
                if blk is None:
                    if self._audio_stop.is_set():
                        break
                    time.sleep(0.002)
                    continue
                collected.append(blk)
                got += blk.shape[0] if hasattr(blk, "shape") else len(blk)
            if not collected:
                return None
            out = np.concatenate(collected, axis=0)
            if out.shape[0] > num_samples:
                # 多凑的样本不能丢：放回队首给下一次调用。块只有 ~328 样本，
                # 请求 1024 时若直接截断每轮丢 22%，录音会静默变短。
                with self._audio_lock:
                    self._audio_out_q.appendleft(out[num_samples:].astype(np.float32))
            return out[:num_samples].astype(np.float32)
        # 工作线程起不来（未设采样率 / 已关闭）：诚实返回 None，不造假音频。
        return None

    def stop_audio(self) -> None:
        """停止实时音频线程与声卡。可重复调用。"""
        self._audio_stop.set()
        rt = getattr(self, "_reader_thread", None)
        if rt is not None:
            rt.join(timeout=1.0)
        self._reader_thread = None
        t = self._audio_thread
        if t is not None:
            t.join(timeout=1.0)
        self._audio_thread = None
        self._audio_last_pull = 0.0
        if self._audio_player is not None:
            try:
                self._audio_player.stop()
            except Exception as e:
                logger.debug("声卡停止失败（句柄丢弃）: %s", e)
        self._audio_player = None

    # -- 关闭 ---------------------------------------------------------------
    def close(self) -> None:
        if self._resources_closed:
            return
        self._closed = True
        try:
            self.stop_audio()
        except Exception as e:
            logger.debug("close 时停止音频失败（继续关闭其余资源）: %s", e)
        try:
            self._reader.close()
        except Exception as e:
            logger.debug("close 时关闭读线程句柄失败: %s", e)
        if not self._backend_closed:
            try:
                self._backend.close()
            except Exception as exc:
                # 关闭结果未知：保留 claim 与句柄，允许调用方重试。绝不能在
                # 后端可能仍持设备时把登记让给下一个打开者。
                raise RuntimeError(
                    f"设备后端关闭失败，占用尚未释放：{exc}") from exc
            self._backend_closed = True
        # 谁开谁 release：正常 close、disconnect、异常清理都走这里。
        key = self._claim_key
        if key:
            result = _release_owner_claim(
                key, owner=self._claim_owner, claim_id=self._claim_id)
            if result == "failed":
                raise RuntimeError(
                    f"设备占用登记尚未释放：{key}；请重试 close()")
            # held = 本句柄已从活跃集合移除，但同设备另一句柄仍占用；
            # replaced/missing = 登记已被新一代或其他路径接管，本句柄可结束。
            self._claim_key = ""
            self._claim_owner = None
            self._claim_id = None
        self._resources_closed = True


# ---------------------------------------------------------------------------
# DeviceManager：枚举 / 打开 / 热插拔轮询
# ---------------------------------------------------------------------------
class DeviceManager:
    """统一 SDR 设备枚举与生命周期管理。

    用法：
        dm = DeviceManager()
        devs = dm.list_devices()          # [] 若无硬件
        if devs:
            dev = dm.open(devs[0])
            iq = dev.read_samples(8192)
            dev.close()
        dm.start_monitor(lambda ev: print(ev))  # 热插拔回调
        ...
        dm.stop_monitor()
    """

    # 已知支持的离散采样率档（RTL-SDR 常见，与 rtl_tcp_source main.cpp:30-40 对齐）
    _RTL_SRATES: Tuple[float, ...] = (
        250_000.0,
        1_024_000.0,
        1_536_000.0,
        1_792_000.0,
        1_920_000.0,
        2_048_000.0,
        2_160_000.0,
        2_400_000.0,
        2_560_000.0,
        2_880_000.0,
        3_200_000.0,
    )

    # RTL-SDR 常见增益档（0.1 dB 单位 -> dB）
    _RTL_GAINS: Tuple[float, ...] = (
        0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7,
        16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 45.0, 49.6,
    )

    def __init__(self, poll_interval: float = 2.0,
                 owner_channel: str = OWNER_CHANNEL_MCP,
                 owner_name: str = AI_OWNER):
        self._poll_interval = float(poll_interval)
        # channel 只决定冲突提示；owner_name 随每个打开句柄绑定，关闭时原样释放。
        self._owner_channel = owner_channel
        self._owner_name = owner_name
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitor_stop = threading.Event()
        self._last_keys: set = set()
        self._last_infos: Dict[str, DeviceInfo] = {}
        # 已提示过「身份不可分辨」的键：轮询时不重复刷日志。
        self._identity_warned: set = set()

    def _warn_identity_once(self, info: DeviceInfo) -> None:
        if info.has_stable_identity:
            return
        key = info.device_key
        if key in self._identity_warned:
            return
        self._identity_warned.add(key)
        logger.warning(info.identity_warning)

    # -- 枚举 ---------------------------------------------------------------
    def _probe_rtlsdr(self, notes: Optional[List[str]] = None) -> List[DeviceInfo]:
        """通过 pyrtlsdr 枚举本机 USB RTL-SDR；导入失败/无设备返回 []。"""
        try:
            from .sdr_backend import RTLSDRBackend, rtlsdr_native_entry
            items = RTLSDRBackend.list_devices(notes=notes)
        except Exception as e:
            logger.debug("RTLSDRBackend 枚举不可用，跳过 RTL-SDR: %s", e)
            if notes is not None:
                notes.append(f"原生 RTL-SDR 枚举不可用（{type(e).__name__}: {e}）")
            return []
        out: List[DeviceInfo] = []
        for it in items:
            idx = int(it.get("index", 0))
            tuner = it.get("tuner", "")
            # 读不到序列号就留空：序号/品牌串随插拔变化，不能拿来当身份。
            serial = str(it.get("serial") or "").strip()
            display_name = ("RTL-SDR #%d (%s)" % (idx, tuner)) if tuner else ("RTL-SDR #%d" % idx)
            info = DeviceInfo(
                name=display_name,
                driver="rtlsdr",
                serial=serial,
                sample_rates=self._RTL_SRATES,
                gains=self._RTL_GAINS,
                enum_index=idx,
                # 与 enumerate_all_sdr_devices 同一条目：身份键不会各算一套。
                identity=rtlsdr_native_entry(it),
            )
            self._warn_identity_once(info)
            out.append(info)
        return out

    def _probe_soapysdr(self, notes: Optional[List[str]] = None) -> List[DeviceInfo]:
        """通过 SoapySDR 枚举所有驱动的设备（HackRF/BladeRF/PlutoSDR/USRP...）。"""
        try:
            import SoapySDR  # type: ignore
        except Exception as e:
            logger.debug("SoapySDR 不可用，跳过枚举: %s", e)
            if notes is not None:
                notes.append(f"SoapySDR 不可用（{type(e).__name__}: {e}）")
            return []
        try:
            results = SoapySDR.Device.enumerate()
        except Exception as e:
            logger.warning("SoapySDR.enumerate 失败: %s", e)
            if notes is not None:
                notes.append(f"SoapySDR 枚举失败（{type(e).__name__}: {e}）")
            return []
        out: List[DeviceInfo] = []
        for i, sarg in enumerate(results or []):
            try:
                driver = str(sarg.get("driver", "unknown"))
                # 只认 serial；label 可能重名/被改，序号每次枚举都变，
                # 都不能当身份。读不到就留空，由 has_stable_identity 报不可分辨。
                serial = str(sarg.get("serial") or "").strip()
                display_name = str(sarg.get("label", f"SoapySDR {driver} #{i}"))
                # 尝试打开一次拿采样率/增益（只读 properties，不读流）
                sample_rates: Tuple[float, ...] = ()
                gains: Tuple[float, ...] = ()
                try:
                    dev = SoapySDR.Device(sarg)
                    try:
                        srs = dev.listSampleRates(0)
                        if srs:
                            sample_rates = tuple(float(x) for x in srs)
                    except Exception as e:
                        logger.debug("SoapySDR 采样率列表读取失败（%s）: %s",
                                     display_name, e)
                    try:
                        # 只查第一个增益范围
                        granges = dev.getGainRange(0)
                        if granges is not None:
                            # 取 5 档代表
                            lo, hi = float(granges.minimum()), float(granges.maximum())
                            if hi > lo:
                                gains = tuple(
                                    round(lo + (hi - lo) * k / 4.0, 2) for k in range(5)
                                )
                    except Exception as e:
                        logger.debug("SoapySDR 增益范围探测失败（%s）: %s",
                                     display_name, e)
                    dev.close()
                except Exception as e:
                    logger.debug("SoapySDR 打开 probe 失败 %s: %s", display_name, e)
                info = DeviceInfo(
                    name=display_name,
                    driver=f"soapysdr:{driver}",
                    serial=serial,
                    sample_rates=sample_rates,
                    gains=gains,
                    enum_index=i,
                    # canonical 身份用**原始** driver（不带 soapysdr: 前缀），
                    # 与 SoapySDRBackend.list_devices() 的条目逐字一致。
                    identity={
                        "driver": driver,
                        "serial": serial,
                        "label": str(sarg.get("label") or driver),
                        "device_args": dict(sarg),
                    },
                )
                self._warn_identity_once(info)
                out.append(info)
            except Exception as e:
                logger.warning("解析 SoapySDR 结果失败: %s", e)
        return out

    def list_devices(self, notes: Optional[List[str]] = None) -> List[DeviceInfo]:
        """枚举所有可见设备。无硬件时返回 []，绝不造假。

        ``notes`` 是可选**出参**：把「后端不可用 / 枚举抛错」的原因写进去。
        空表本身只表示「没枚举到」；缺库与没插设备对用户是两件事，调用方
        可以据此报 unknown 而不是替用户断言「你没有 SDR」。
        """
        out: List[DeviceInfo] = []
        out.extend(self._probe_rtlsdr(notes=notes))
        out.extend(self._probe_soapysdr(notes=notes))
        out.extend(self._probe_rtltcp())
        return out

    def _probe_rtltcp(self) -> List[DeviceInfo]:
        """env 驱动的 rtl_tcp 网络源登记（MBDSDR_RTL_TCP=host[:port][,...]）。

        与 USB 探测的关系：本机装不上 pyrtlsdr/SoapySDR、棒在远端、或多
        客户端共享同一根时的标准入口。只登记元数据（enumerate 不联网），
        真正 connect 的成败由 _open_rtltcp/RtlTcpDeviceAdapter 负责。
        解析器与 sdr_backend.parse_rtl_tcp_env 同一份语义（坏条目跳过）。
        """
        try:
            from .sdr_backend import parse_rtl_tcp_env, RTL_TCP_ENV
            import os as _os
            entries = parse_rtl_tcp_env(_os.environ.get(RTL_TCP_ENV, ""))
        except Exception as e:
            logger.debug("rtl_tcp env 解析失败(忽略): %s", e)
            return []
        out: List[DeviceInfo] = []
        for host, port in entries:
            out.append(
                DeviceInfo(
                    name=f"rtl_tcp {host}:{port}",
                    driver="rtltcp",
                    serial=f"rtl_tcp_{host}_{port}",
                    sample_rates=self._RTL_SRATES,
                    gains=self._RTL_GAINS,
                    endpoint=(host, port),
                )
            )
        return out

    # -- 打开 / 关闭 --------------------------------------------------------
    def open(self, info: DeviceInfo) -> OpenDevice:
        """打开一台设备，返回 OpenDevice 句柄。找不到/驱动失败抛 DeviceNotFoundError。

        占用判据在**任何重新枚举/打开之前**：与桌面端、AI 侧走同一个 claim
        （``sdr_backend.acquire_hardware_owner``）。CLI 若绕过它，同一根 USB
        棒就能被 CLI 和桌面端同时打开，三态展示与 fail-closed 全成摆设。
        登记命中时连枚举都不做——枚举本身会 probe 打开设备。
        """
        if not info.has_stable_identity and info.enum_index < 0:
            raise DeviceNotFoundError(
                f"设备「{info.name}」身份不可分辨：既没有序列号，也没有本次枚举位置；"
                "请重新 list_devices() 取一份新快照，不要复用旧对象。"
            )
        claim_id = uuid.uuid4().hex
        claim_key = self._claim_owner(info, claim_id=claim_id)
        try:
            opened = self._open_checked(info)
        except Exception as exc:
            result = self._release_owner(
                claim_key, owner=self._owner_name, claim_id=claim_id)
            if result == "failed":
                # 没有 OpenDevice 句柄可交给 close() 重试，必须把精确凭证
                # 留在登记模块，并让调用方知道设备占用尚未确认释放。
                from .device_owner import _remember_pending_release
                _remember_pending_release(self._owner_name, claim_key, claim_id)
                # 不重新构造异常：部分驱动异常的构造参数不是单字符串。
                # 原地补充结论并保留原 traceback/类型，调用方的错误分类不变。
                note = ("设备打开失败后的占用登记尚未释放，将在后续打开"
                        "或关闭时重试，请检查登记表写权限")
                if exc.args:
                    exc.args = (f"{exc.args[0]}；{note}", *exc.args[1:])
                else:
                    exc.args = (note,)
            raise
        opened._claim_key = claim_key
        opened._claim_owner = self._owner_name
        opened._claim_id = claim_id
        return opened

    def _claim_owner(self, info: DeviceInfo, claim_id: str) -> str:
        """登记占用；成功返回登记键，网络源返回空串（不占本地硬件）。

        拒绝时按两种结论抛不同异常：登记不可读 → 「读不出来」
        （``OwnerRegistryUnavailableError``）；有真实持有者 → 「谁占着、pid 多少」
        （``DeviceBusyError``）。文案全部来自 ``sdr_backend``，CLI 不另写一份。
        """
        if info.driver == "rtltcp":
            # 与 RTLTCPBackend.hardware_owner_identity() 返回 None 保持一致：
            # 远端 / 共享的网络源不是本机 USB，不参与本机互斥。
            return ""
        from .sdr_backend import (
            IDENTITY_STABLE, acquire_hardware_owner, device_identity_aliases,
            device_identity_key, rtlsdr_native_entry,
        )
        identity = dict(info.identity)
        if not identity and info.driver == "rtlsdr":
            # 手工构造的 DeviceInfo（测试/脚本）没有枚举条目：用与统一枚举
            # 完全相同的构造函数补一条，别在这里再拼一套键。
            identity = rtlsdr_native_entry(
                {"index": info.enum_index, "serial": info.serial})
        if not identity.get("driver"):
            raise DeviceNotFoundError(
                f"设备「{info.name}」缺少统一身份信息，无法参与占用判据；"
                "请重新 list_devices() 取一份新快照。"
            )
        key, quality, _warning = device_identity_key(identity)
        ok, conflict, untrusted = acquire_hardware_owner(
            key,
            aliases=device_identity_aliases(identity),
            allow_alias_match=quality != IDENTITY_STABLE,
            channel=self._owner_channel,
            owner=self._owner_name,
            claim_id=claim_id,
        )
        if ok:
            return key
        # 延迟导入：mbdsdr_ai.core 会 import 本模块，模块级导入会成环。
        from .core.errors import DeviceBusyError, OwnerRegistryUnavailableError
        if untrusted:
            raise OwnerRegistryUnavailableError(conflict)
        raise DeviceBusyError(conflict)

    @staticmethod
    def _release_owner(key: str, owner: Optional[str] = None,
                       claim_id: Optional[str] = None) -> str:
        return _release_owner_claim(key, owner=owner, claim_id=claim_id)

    def _open_checked(self, info: DeviceInfo) -> OpenDevice:
        """校验设备仍在枚举中，再交给对应驱动打开。调用方负责 claim/release。"""
        # 先校验还在
        present = {d.device_key for d in self.list_devices()}
        if info.device_key not in present:
            if not info.has_stable_identity:
                raise DeviceNotFoundError(
                    f"「{info.name}」身份不可分辨（序列号读不到），"
                    f"枚举位置 {info.enum_index} 已不在当前枚举中；请重新 list_devices()。"
                )
            raise DeviceNotFoundError(
                f"设备 {info.device_key} 不在当前枚举列表中（可能已拔出）"
            )
        if info.driver == "rtlsdr":
            return self._open_rtlsdr(info)
        if info.driver == "rtltcp":
            return self._open_rtltcp(info)
        if info.driver.startswith("soapysdr:"):
            return self._open_soapysdr(info)
        raise DeviceNotFoundError(f"未知驱动: {info.driver}")

    def _open_rtlsdr(self, info: DeviceInfo) -> OpenDevice:
        try:
            import rtlsdr  # type: ignore
        except Exception as e:
            raise DeviceNotFoundError(f"pyrtlsdr 未安装: {e}") from e
        devs = self._probe_rtlsdr()
        if info.has_stable_identity:
            # 序列号是稳定身份：按它定位，枚举顺序变了也认同一台。
            idx = next((i for i, d in enumerate(devs) if d.serial == info.serial), None)
            if idx is None:
                raise DeviceNotFoundError(
                    f"RTL-SDR 序列号 {info.serial} 不在当前枚举中（可能已拔出）"
                )
        else:
            # 读不到序列号：只能用本次枚举位置定位，并明确告知这是猜测。
            idx = info.enum_index
            if not (0 <= idx < len(devs)):
                raise DeviceNotFoundError(
                    f"「{info.name}」身份不可分辨（序列号读不到），"
                    f"且枚举位置 {idx} 已不存在（当前 {len(devs)} 台）；请重新 list_devices()。"
                )
            logger.warning(
                "按枚举位置 %d 打开「%s」：序列号读不到，无法确认是不是同一台（拔插后位置会变）",
                idx, info.name,
            )
        try:
            backend = rtlsdr.RtlSdr(device_index=idx)
        except Exception as e:
            raise DeviceNotFoundError(f"打开 RTL-SDR #{idx} 失败: {e}") from e
        return OpenDevice(info, backend)

    def _open_rtltcp(self, info: DeviceInfo) -> OpenDevice:
        """打开 env 登记的 rtl_tcp 网络源。

        适配层 RtlTcpDeviceAdapter（自研 MIT、无 GPL）提供 pyrtlsdr RtlSdr
        风格的属性/方法与 read_bytes()，OpenDevice 的 uint8 读路径直接复用。
        连不上抛 OSError -> DeviceNotFoundError，绝不伪造连接。
        rtl_tcp 是单客户端协议：同一时间只有一个 OpenDevice 持有该源。
        """
        host, port = info.endpoint if info.endpoint else ("127.0.0.1", 1234)
        try:
            from .rtltcp_client import RtlTcpDeviceAdapter

            backend = RtlTcpDeviceAdapter(host=host, port=port)
        except Exception as e:
            raise DeviceNotFoundError(
                f"打开 rtl_tcp 源 {host}:{port} 失败（rtl_tcp 服务是否在跑？"
                f"注意它是单客户端协议）: {e}"
            ) from e
        return OpenDevice(info, backend)

    def _open_soapysdr(self, info: DeviceInfo) -> OpenDevice:
        try:
            import SoapySDR  # type: ignore
        except Exception as e:
            raise DeviceNotFoundError(f"SoapySDR 未安装: {e}") from e
        # 重新 enumerate 找匹配的 args
        try:
            for i, sarg in enumerate(SoapySDR.Device.enumerate() or []):
                serial = str(sarg.get("serial") or "").strip()
                if info.has_stable_identity:
                    matched = serial == info.serial
                else:
                    # 序列号读不到：只能按本次枚举位置，且要明确这是不可分辨的猜测。
                    matched = i == info.enum_index
                    if matched:
                        logger.warning(
                            "按枚举位置 %d 打开「%s」：序列号读不到，"
                            "无法确认是不是同一台（拔插后位置会变）",
                            i, info.name,
                        )
                if matched:
                    backend = SoapySDR.Device(sarg)
                    # 启用 Rx 流（不开始 read，只配置）
                    try:
                        backend.setupStream(
                            SoapySDR.DIRECTION_RX, "CF32", []
                        )
                    except Exception as e:
                        # 流没配起来 = 后续 read_samples 必然失败；返回前必须让人
                        # 看得见，不能把「配置失败」伪装成「已打开」。
                        logger.warning(
                            "SoapySDR 设备 %s 的 Rx 流配置失败（后续读取会失败）: %s",
                            info.serial or info.name, e)
                    return OpenDevice(info, backend)
        except Exception as e:
            raise DeviceNotFoundError(f"SoapySDR 打开失败: {e}") from e
        if info.has_stable_identity:
            raise DeviceNotFoundError(f"SoapySDR 设备 {info.serial} 未找到")
        raise DeviceNotFoundError(
            f"「{info.name}」身份不可分辨（序列号读不到），枚举位置 {info.enum_index} 已不存在；"
            "请重新 list_devices()。"
        )

    # -- 热插拔 -------------------------------------------------------------
    def start_monitor(
        self, callback: Callable[[Dict[str, Any]], None], poll_interval: Optional[float] = None
    ) -> None:
        """启动后台轮询线程。设备增/删时回调 callback({"added": [...], "removed": [...]})。"""
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()
        interval = float(poll_interval) if poll_interval else self._poll_interval
        self._last_infos = {d.device_key: d for d in self.list_devices()}
        self._last_keys = set(self._last_infos)

        def _loop():
            while not self._monitor_stop.is_set():
                try:
                    current = {d.device_key: d for d in self.list_devices()}
                except Exception as e:
                    logger.debug("热插拔轮询枚举失败: %s", e)
                    self._monitor_stop.wait(interval)
                    continue
                cur_keys = set(current.keys())
                added = cur_keys - self._last_keys
                removed = self._last_keys - cur_keys
                if added or removed:
                    added_infos = [current[k] for k in added]
                    # 用上一轮快照还原被移除设备的真实信息（而不是从键反拼，
                    # 序列号缺失时键是 driver|index:n，反拼会造出假身份）。
                    removed_infos = [self._last_infos[k] for k in removed if k in self._last_infos]
                    try:
                        callback({"added": added_infos, "removed": removed_infos})
                    except Exception as e:
                        logger.warning("热插拔回调异常: %s", e)
                    self._last_keys = cur_keys
                    self._last_infos = current
                self._monitor_stop.wait(interval)

        self._monitor_thread = threading.Thread(
            target=_loop, name="device-monitor", daemon=True
        )
        self._monitor_thread.start()

    def stop_monitor(self) -> None:
        """停止热插拔轮询。"""
        self._monitor_stop.set()
        if self._monitor_thread is not None:
            self._monitor_thread.join(timeout=2.0)
            self._monitor_thread = None
