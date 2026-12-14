# SPDX-License-Identifier: MIT
"""
MBDSDR 接收流水线（多线程）
============================

把原来 UI 线程上串行的 IQ 主循环（QTimer 50ms 读一块 → 频谱 FFT → 录制 →
VFO 解调 → 声卡）重构为 SDR++ 风格的多线程流水线：

    [IQ Reader QThread]
        read_samples(16384) → 写 input PingPongStream → swap
              │
              ▼
        [StreamSplitter] 一进多出（mbdsdr_ai.dsp.StreamSplitter）
          ├─→ spectrum stream → [FftWorker QThread] 窗×FFT×fftshift×dBFS×IIR
          │                     → Signal frame_ready(iq, sr) → UI 只 repaint
          ├─→ vfo1 stream     → [DemodWorker QThread 1] VFO.process(DDC) → 解调 → 声卡
          ├─→ vfo2 stream     → [DemodWorker QThread 2] 并行解调（音频静音，验证独立链路）
          └─→ record stream   → [RecordTap QThread] append 到录制 buffer

设计要点：
  - UI 线程绝不做 FFT / 解调重活；FftWorker 直接调 spectrum.generator.push_iq
    （纯 numpy，不碰 Qt 控件），完成后发 Qt 信号，UI 只做轻量 repaint + doppler tap。
  - 每个下游各持独立 PingPongStream，splitter 逐路拷贝，不再共用同一块 IQ buffer。
  - 线程全部 daemon + 显式 stop/join；断连时 stop_writer/stop_reader 唤醒阻塞点。
  - 本模块只依赖 PySide6（QThread/Signal）+ mbdsdr_ai 内核（PingPongStream/
    StreamSplitter/VFO/dsp 解调函数），不 import 任何 tests/ 或合成源。
"""

import logging
import threading
import time
import weakref
from typing import Callable, Dict, Optional

import numpy as np

from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot

from mbdsdr_ai.dsp_stream import PingPongStream
from mbdsdr_ai.dsp import StreamSplitter, AGC
from mbdsdr_ai.squelch import BaselineSquelch, DEFAULT_SQUELCH_DBFS
from mode_registry import get as get_mode, demodulate

log = logging.getLogger(__name__)


# 每块读取样点数：与 spectrum_widget FFT 16384 档位对齐（原 _poll_sdr_iq 同值）
READ_BLOCK_SAMPLES = 16384

#: 关停时单线程 join 预算（秒）。下游只是「读回流 + 看标志位」，200 ms 足够
#: （实测唤醒 <50 ms）；reader 的阻塞点是设备 read（rtl_tcp 套接字 2.0 s 超时），
#: 给 2.0 s + 0.5 s 余量，并且必须**最后** join——它是最慢的那个。
STOP_TIMEOUT_DOWNSTREAM_S = 0.2
STOP_TIMEOUT_READER_S = 2.5

#: 正在异步关停的管线。后台 reaper 只持有 weakref，不能决定 QObject 的
#: Python 包装在哪个线程析构；这个集合保证最后引用由 GUI 线程的安全释放
#: 回调解除。仍有 running worker 的对象永久保留到显式处理，绝不冒险析构。
_RETIRED_PIPELINES = set()
_RETIRED_LOCK = threading.RLock()


def _reap_pipeline_threads(pipe_ref, downstream, reader):
    """后台 join（模块级函数：**不许**持有 ReceivePipeline 的强引用）。

    管线对象可能在这 3 s 内被上层释放（重连压力测试就是这么查泄漏的），
    所以这里只拿 weakref：管线已经没了就只记日志，不去碰它的信号。
    """
    for t in downstream:
        try:
            t.wait(int(STOP_TIMEOUT_DOWNSTREAM_S * 1000))
        except Exception as exc:
            # wait 抛异常（对象已析构等）不该阻塞关停，但必须留痕，
            # 否则「为什么这个下游没等到」会变成无声的
            log.debug("下游线程 wait 失败（%s）: %s",
                      t.objectName() or type(t).__name__, exc)
    # reader 最后 join：它的阻塞点是设备 read（rtl_tcp 套接字 2.0 s 超时），
    # 先等它没有意义，只会把前面的预算叠加到最坏值上。
    if reader is not None:
        try:
            reader.wait(int(STOP_TIMEOUT_READER_S * 1000))
        except Exception as exc:
            # reader 是最后一个 join，异常同样不能吞：留痕后仍继续判 stale
            log.debug("reader 线程 wait 失败（%s）: %s",
                      reader.objectName() or type(reader).__name__, exc)

    stale = [t for t in ([reader] + downstream)
             if t is not None and t.isRunning()]
    names = ", ".join(t.objectName() or type(t).__name__ for t in stale)
    if stale:
        log.warning("流水线关停超时：%s 仍未退出（已放弃等待，不阻塞界面；"
                    "下次重建流水线前该线程可能仍在设备 read 中）", names)
    pipe = pipe_ref()
    if pipe is None:          # 上层已释放：不碰信号，日志已经记过了
        return
    pipe._stale_threads = stale
    if stale:
        try:
            pipe.threads_stale.emit([type(t).__name__ for t in stale])
        except Exception as exc:
            # 信号发不出去（对象正在销毁）不影响「已判 stale」这一事实，
            # 但要有痕迹，否则界面永不显示残留线程告警时无从排查
            log.debug("threads_stale 信号发射失败: %s", exc)
    try:
        pipe.shutdown_finished.emit(not stale)
    except RuntimeError:
        # C++ 宿主可能已随主窗销毁；此时只保留集合引用，不能触碰死对象。
        pass
    except Exception:
        log.exception("流水线 shutdown_finished 通知失败")
    if not stale:
        # 不能在当前后台线程释放 pipe/worker 的最后 Python 引用。把解除
        # 保有投递回 GUI 线程；receiver=pipe 会在 C++ 宿主先销毁时取消投递。
        try:
            QTimer.singleShot(0, pipe, pipe._release_retired_reference)
        except RuntimeError:
            pass


class SharedDemodConfig:
    """UI 线程写 / 解调工作线程读的共享解调参数。

    CPython GIL 下对简单标量（str/float/bool）的属性读写是原子的，
    这里不加锁：最坏情况是某一帧读到刚跨边界的旧/新值，听感无差。
    """

    def __init__(self, mode: str = "FM",
                 squelch_db: float = DEFAULT_SQUELCH_DBFS,
                 auto_squelch: bool = True, agc_speed: str = "medium",
                 gain_db: float = 0.0):
        self.mode: str = str(mode).upper()
        self.squelch_db: float = float(squelch_db)
        # 自动静噪：True = 持续跟踪噪声底；False = 基线锁定在最近一次标定。
        # 两种情况下滑杆值都是"相对噪声基线的余量"。
        self.auto_squelch: bool = bool(auto_squelch)
        # 解调后音频 AGC 档位：fast / medium / slow / off（gqrx 式三档+关）。
        self.agc_speed: str = str(agc_speed).lower()
        # 前端增益（dB）：变化时重打噪声基线（设置线/操作逻辑线负责写入）。
        self.gain_db: float = float(gain_db)


# ======================================================================
# 线程 1：IQ Reader（从后端读真实基带，写入 input 乒乓流）
# ======================================================================
class IqReaderThread(QThread):
    """后台线程循环调 backend.read_samples(n)，写入 input PingPongStream。

    对照 SDR++ source 模块的 read 线程：阻塞读硬件 → 零拷贝 swap 交给 splitter。
    read_samples 抛异常/返回 None 时本帧跳过，不崩；stop() 唤醒后退出。
    连续失败超过 STALL_TIMEOUT_S 时发 read_failed：上层据此把 UI 如实置为
    "已断开"（S8/S9）。按时间判定而非固定次数：Windows 上 msleep 粒度约 15ms，
    按次数会拖到数秒才报。
    """

    #: 连续无数据达到该秒数才报（空读退避在 2ms 量级，1s 足够排除瞬时抖动）
    STALL_TIMEOUT_S = 1.0

    read_failed = Signal(str)  # 连续无数据超过阈值（设备可能已断开）

    def __init__(self, read_fn: Callable[[int], Optional[np.ndarray]],
                 out_stream: PingPongStream, block_size: int = READ_BLOCK_SAMPLES,
                 parent: Optional[QObject] = None):
        super().__init__(parent)
        self._read_fn = read_fn
        self._out = out_stream
        self._block = int(block_size)
        self._running = False

    def run(self):
        self._running = True
        last_ok = time.monotonic()
        last_report = 0.0
        last_reason = "read_samples 连续无数据"
        while self._running:
            try:
                iq = self._read_fn(self._block)
            except Exception as e:  # noqa: BLE001
                iq = None
                last_reason = str(e) or e.__class__.__name__
            if iq is None:
                now = time.monotonic()
                # 每个阈值周期报一次：持续掉线时上层能反复核查并升级处置
                if now - last_ok >= self.STALL_TIMEOUT_S and \
                        now - last_report >= self.STALL_TIMEOUT_S:
                    last_report = now
                    try:
                        self.read_failed.emit(last_reason)
                    except Exception as exc:
                        # 掉线告警发不出去时上层就收不到升级信号，必须留痕
                        log.debug("read_failed 信号发射失败（原因 %r）: %s",
                                  last_reason, exc)
                self.msleep(2)
                continue
            last_ok = time.monotonic()
            iq = np.asarray(iq, dtype=np.complex64)
            n = int(iq.size)
            if n < 64:
                continue
            # 写入 write_buf（前 n 个样本），然后 swap 交给 splitter 消费
            wb = self._out.write_buf
            m = min(n, wb.size)
            wb[:m] = iq[:m]
            if not self._out.swap(m):
                # writer 被 stop() 唤醒
                break
        self._running = False

    def shutdown(self):
        """请求退出：标记 + 唤醒阻塞在 swap() 的本线程。"""
        self._running = False
        try:
            self._out.stop_writer()
        except Exception as exc:
            # 环形缓冲已随管线销毁时 stop_writer 会抛，退出流程照旧继续
            log.debug("ReaderThread.stop_writer 失败（按已析构处理）: %s", exc)


# ======================================================================
# 线程 2：频谱 FFT worker（重活全在这，UI 只 repaint）
# ======================================================================
class FftWorker(QThread):
    """从 spectrum stream 读 IQ，调 spectrum.generator.push_iq 做窗×FFT×dBFS。

    push_iq 只动 numpy 数组与 Python 属性，不碰 Qt 控件，可安全在本线程跑。
    完成后发 frame_ready(iq_copy, sr)：UI 槽里只做轻量 repaint + doppler/RSSI。
    """

    frame_ready = Signal(object, float)  # (iq copy: np.ndarray complex64, sr)
    #: 任一阶段失败：线程停止，并把阶段/异常类型/原因交给上层收尾。
    #: 失败帧绝不发 frame_ready，避免 UI 把旧谱或未算完的 IQ 当成实时结果。
    frame_failed = Signal(str)

    def __init__(self, in_stream: PingPongStream,
                 gen, sr: float,
                 center_getter: Callable[[], float],
                 parent: Optional[QObject] = None):
        super().__init__(parent)
        self._in = in_stream
        self._gen = gen
        self._sr = float(sr)
        self._center_getter = center_getter
        self._running = False

    def run(self):
        self._running = True
        stage = "read"
        try:
            while self._running:
                stage = "read"
                buf, n = self._in.read()
                if n < 0:
                    break
                if n <= 0:
                    continue
                # 中心频率未知时不能拿 0 Hz 冒充；失败由上层按链路故障收尾。
                stage = "center"
                center = float(self._center_getter())
                if not np.isfinite(center):
                    raise ValueError("中心频率不是有限值")
                # 复制一份：push_iq 与发给 UI 的信号共用这份稳定副本，
                # flush 后底层 read_buf 会被 splitter 覆写，绝不能再引用视图。
                stage = "copy"
                iq = np.array(buf[:n], dtype=np.complex64)
                stage = "fft"
                self._gen.push_iq(iq, center, self._sr)
                # 交给 UI 线程做轻量 tap（doppler feed_iq 碰 Qt，必须回 UI 线程）
                stage = "publish"
                self.frame_ready.emit(iq, self._sr)
                stage = "flush"
                self._in.flush()
        except Exception as exc:  # noqa: BLE001 - 线程边界必须上报后干净退出
            reason = f"{stage}: {type(exc).__name__}: {exc}"
            log.exception("FFT worker 失败（stage=%s）：%s", stage, exc)
            try:
                self.frame_failed.emit(reason)
            except Exception:  # noqa: BLE001 - 信号失败也只能落日志
                log.exception("FFT worker 失败信号发布失败：%s", reason)
            try:
                self._in.flush()
            except Exception:  # noqa: BLE001 - 退出时释放流槽失败也必须可见
                log.exception("FFT worker 失败后释放流槽失败")
        finally:
            self._running = False

    def shutdown(self):
        self._running = False
        try:
            self._in.stop_reader()
        except Exception as exc:
            # 输入流可能已随管线销毁：关停照旧继续，但要能查到是哪一类线程
            log.debug("%s.stop_reader 失败（按已析构处理）: %s",
                      type(self).__name__, exc)


# ======================================================================
# 线程 3..N：每 VFO 一个解调 worker
# ======================================================================
class DemodWorker(QThread):
    """从 VFO stream 读原生率 IQ → VFO.process(DDC 搬频+重采样+LPF) → 按模式解调 → 声卡。

    复用 dsp 包的模式映射（与原 _demod_at_48k 一致）。WFM 广播走特殊路径：
    跳过 VFO，直接对全带宽原生 IQ 鉴频（内部已重采样到 48k）。

    静噪门控位置：
      - 窄带模式（FM/NFM/AM/USB/LSB/CW）：先 VFO.process 取出 48k 信道 IQ，
        对 vfo_out 算功率 dBFS 做门控——真在收听带宽内判信号，不被邻道杂散误触发。
      - WFM：信道就是全带宽，对原始 IQ 算功率做门控。
      - AudioPlayer 内部 5ms ramp 消咔哒。

    audio_enabled=False（未点「收听」/ 静音 VFO）时，run() 每帧重算门控后
    直接 flush 让路，连 DDC+解调都不跑——把 CPU 让给频谱与 GNSS（对照
    SDR++ main_window.cpp:51 playing=false）。当前共享单一声卡，只允许一个
    VFO 出声；门控每帧重算，运行时收听开关即时生效。

    ``frames_demod`` / ``frames_skipped`` 是「停止解调是否真的停了」的可观测
    证据：idle 下前者必须不再增长、后者按帧增长（此前界面只有「待机」两个字，
    用户无法分辨是真停还是只静音）。
    """

    #: 单帧解调失败（可预期数据异常）：供状态栏/日志如实提示，不静默吞掉
    demod_failed = Signal(str)
    #: 终止失败（编程错误）：worker 已永久停止，上层必须收尾并重建接收链
    demod_stopped = Signal(str)
    #: 静噪基线标定状态（标定中/完成/失败）：失败必须用户可见
    squelch_state = Signal(str)

    def __init__(self, in_stream: PingPongStream,
                 vfo_dsp, player,
                 config: SharedDemodConfig,
                 sr: float,
                 audio_enabled: bool = True,
                 parent: Optional[QObject] = None):
        super().__init__(parent)
        self._in = in_stream
        self._vfo = vfo_dsp          # mbdsdr_ai.dsp.VFO（UI 线程可 set_offset）
        self._player = player
        self._cfg = config
        self._sr = float(sr)
        self._audio_enabled = bool(audio_enabled)
        # 「不收听」：解调照跑（解码/录制/星座图要数据），只是不写声卡
        self._muted = False
        self._running = False
        # 主窗口统一音频后处理缝（ANR 降噪/tap 分发）；None=不处理后直接写声卡
        self.audio_tap = None
        # 记录本次实际用的解调模式（调试/测试断言）
        self.last_demod_mode: str = "FM"
        # 解调失败日志限流时间戳（monotonic）
        self._last_demod_fail_ts = 0.0
        # 帧计数（仅作可观测性/断言，GIL 下自增足够精确）：
        # frames_demod = 真正走完 DDC+解调的帧；frames_skipped = idle 门控跳过。
        self.frames_demod = 0
        self.frames_skipped = 0
        # 有状态 WFM 接收器（WFM 模式下懒创建一次）
        self._wfm_rx = None
        # 静噪：唯一滑杆刻度（-100..-20，默认 -50）= 相对该模式噪声基线的余量。
        # 基线自动标定（模式/增益/采样率变化时重置），测法见 mbdsdr_ai/squelch.py。
        self._squelch = BaselineSquelch(squelch_db=self._cfg.squelch_db,
                                        mode=self._cfg.mode,
                                        sample_rate=48000.0)
        self._last_squelch_label = ""
        self._last_squelch_key = None
        self._last_gain_db = float(self._cfg.gain_db)
        # 解调后音频 AGC（gqrx 式三档+关）：每档一个实例，档位各自保留
        # 增益状态，来回切换不跳变；off 直通。
        self._audio_agc: Dict[str, AGC] = {}

    # 档位 → (attack, release)：attack 控制增益上爬（信号变强时快速回落），
    # release 控制增益下放（信号变弱时缓慢拉升）。数值为一阶平滑系数。
    _AGC_SPEED_PARAMS = {
        "fast": (0.10, 0.01),
        "medium": (0.02, 0.002),
        "slow": (0.005, 0.0005),
    }

    def _apply_audio_agc(self, audio: np.ndarray) -> np.ndarray:
        """按当前档位对解调后音频施加 AGC；off/未知档直通。"""
        speed = str(self._cfg.agc_speed).lower()
        if speed in ("off", "", "none"):
            return audio
        if speed not in self._AGC_SPEED_PARAMS:
            speed = "medium"
        agc = self._audio_agc.get(speed)
        if agc is None:
            attack, release = self._AGC_SPEED_PARAMS[speed]
            # max_gain 60 倍会把静噪边界的噪声直接顶到满幅，再叠音量增益
            # 就是持续削波。gqrx 音频链 AF 增益默认 -6 dB；这里 AGC 只做
            # 温和补平：目标 0.25（-12 dB 余量），最多补 4 倍（+12 dB）。
            agc = AGC(target_level=0.25, attack=attack, release=release,
                      max_gain=4.0)
            self._audio_agc[speed] = agc
        if audio.ndim == 2:
            # WFM 立体声：各声道共用同一 AGC 实例顺序处理（增益状态连续）
            return np.stack([agc.process(audio[:, c])
                             for c in range(audio.shape[1])], axis=1)
        return agc.process(audio)

    def _squelch_open(self, audio: np.ndarray) -> bool:
        """静噪门决策的唯一入口：相对噪声基线的余量（不是绝对电平）。

        滑杆值统一由 ``margin_threshold_db`` 归一化为 dB 余量；噪声基线按
        当前模式自动标定，模式/增益/采样率变化时重测。标定状态变化会发
        ``squelch_state``（失败可见，不默默套默认值）。
        """
        self._squelch.set_threshold(self._cfg.squelch_db)
        self._squelch.track = bool(self._cfg.auto_squelch)
        open_g = bool(self._squelch.update(audio, int(audio.shape[0])))
        label = self._squelch.state_label()
        # 只在「状态」变化时上报：label 里带基线数值（每帧都在微调），
        # 拿整串比较会让日志每 20ms 刷一行（2026-11-10 真机实测）。
        key = (self._squelch.mode, self._squelch.calibrating,
               self._squelch.calibration_failed)
        if key != self._last_squelch_key:
            self._last_squelch_key = key
            self._last_squelch_label = label
            log.info("%s", label)
            self.squelch_state.emit(label)
        return open_g

    def recalibrate(self) -> None:
        """重打噪声基线：增益变化 / 采样率变化 / 用户手动重标时调用。"""
        self._squelch.reset()

    def _report_demod_failure(self, mode: str, exc: BaseException,
                              stage: str = "解调") -> None:
        """单帧可预期失败：限流记录 + 发信号，不静默跳过。

        限流 2 秒：坏块通常成串出现，逐帧刷日志既淹没证据又拖慢线程。
        解调 / VFO / 静噪 / 写卡共用一个上报通道（同一时刻只留最近一条）。
        """
        now = time.monotonic()
        if now - self._last_demod_fail_ts < 2.0:
            return
        self._last_demod_fail_ts = now
        detail = f"{exc.__class__.__name__}: {exc}"
        log.warning("%s失败（mode=%s）：%s", stage, mode, detail)
        self.demod_failed.emit(f"{stage}失败（{mode}）：{detail}")

    #: 单帧可预期异常：坏数据/边界，不是编程错误（TypeError/AttributeError 等上抛）
    _FRAME_ERRORS = (ValueError, IndexError, FloatingPointError)
    #: 外部设备类异常：声卡拔出/驱动拒绝，属可预期边界
    _DEVICE_ERRORS = (OSError, RuntimeError)

    def _vfo_ddc(self, iq):
        """VFO DDC：单帧坏数据限流上报后返回 None；编程错误原样上抛。"""
        try:
            return self._vfo.process(iq)
        except self._FRAME_ERRORS as exc:
            self._report_demod_failure(f"VFO/{self._cfg.mode}", exc, stage="VFO 处理")
            return None

    def _wfm_audio(self, iq):
        """WFM 鉴频：单帧坏数据限流上报后返回 None；编程错误原样上抛。"""
        try:
            return self._wfm_rx.process(iq)
        except self._FRAME_ERRORS as exc:
            self._report_demod_failure("WFM", exc, stage="WFM 鉴频")
            return None

    def _squelch_gate(self, audio, player, mode: str) -> None:
        """静噪门控：判定失败限流上报（保持上次静音状态）；编程错误上抛。"""
        try:
            open_g = self._squelch_open(audio)
            # 全局静音（「不收听」）优先：解调继续，但声卡不出声
            player.set_muted(self._muted or not open_g)
        except self._FRAME_ERRORS as exc:
            self._report_demod_failure(mode, exc, stage="静噪判定")

    def _push_audio(self, audio, player, mode: str) -> None:
        """AGC → tap → 写卡：设备/数据异常限流上报；编程错误原样上抛。

        「不收听」只掐最后一步写卡：AGC 与 ``audio_tap`` 必须照跑——APRS /
        卫星 APT 等解码器就是靠 tap 拿音频的。旧实现在 tap 之前就 return，
        等于"静音"连解码一起停了，和 UI 文案、``set_muted`` docstring 都不符。
        """
        try:
            audio = self._apply_audio_agc(audio)
            if self.audio_tap is not None:
                audio = self.audio_tap(audio)
            if not getattr(self, "_muted", False):
                player.write(audio)
        except self._DEVICE_ERRORS + self._FRAME_ERRORS as exc:
            self._report_demod_failure(mode, exc, stage="音频处理/写卡")

    def _report_unexpected(self, exc: BaseException, mode: str) -> None:
        """编程错误：保留完整栈并上报，然后停止本 VFO（不在 QThread.run 边界外抛）。"""
        log.exception("解调线程未预期异常（mode=%s）：%s", mode, exc)
        reason = f"解调线程内部错误（{mode}）：{exc.__class__.__name__}: {exc}"
        try:
            self.demod_failed.emit(reason)
        except Exception:  # noqa: BLE001 - 信号失败也只能落日志
            log.exception("解调线程失败信号发布失败：%s", reason)
        try:
            self.demod_stopped.emit(reason)
        except Exception:  # noqa: BLE001 - 终止信号失败也必须可见
            log.exception("解调线程终止信号发布失败：%s", reason)
        self._running = False

    def set_audio_enabled(self, on: bool) -> None:
        """运行时切换本 VFO 是否解调并写声卡（收听 / 停止收听、主听/次听）。

        GIL 下 bool 赋值原子，worker 循环每帧读到新值。False 时直接跳过解调，
        把 CPU 让给频谱与 GNSS（对照 SDR++ playing=false 的资源口径）。
        多 VFO 各自独立 DDC；当前共享单一声卡，只允许一个 VFO 出声。
        """
        self._audio_enabled = bool(on)

    def set_muted(self, muted: bool) -> None:
        """「不收听」：解调/AGC/tap 照跑，只是不写声卡（给解码/录制/星座图用）。

        与 ``set_audio_enabled(False)``（连解调都停）是两件事：
        前者让出一次声卡写，后者让出整个 DSP。
        """
        self._muted = bool(muted)

    def _demod_48k(self, dsp, mode: str, vfo_out: np.ndarray) -> np.ndarray:
        """VFO 输出已是 48k complex IQ，按模式解调。

        模式→函数映射已收口到 mode_registry（与 main_window._demod_at_48k 同源）。
        WFM 在 run() 里走专用广播路径并 continue，不会进到这里。
        """
        desc = get_mode(mode)
        if desc is not None and desc.outputs_audio:
            result = demodulate(mode, vfo_out, sample_rate=48000)
            if result is not None:
                return result
        return dsp.fm_demod(vfo_out, deviation=75000.0, sample_rate=48000)

    def run(self):
        """线程边界：任何未预期异常都上报终止，并保证运行标记归零。"""
        self._running = True
        mode = "FM"
        try:
            mode = str(getattr(self._cfg, "mode", "FM"))
            self._run_loop()
        except Exception as exc:  # noqa: BLE001 - QThread 边界必须收口
            self._report_unexpected(exc, mode)
        finally:
            self._running = False

    def _run_loop(self):
        from mbdsdr_ai import dsp as _dsp
        player = self._player
        # 每帧重算，不能在线程启动时算一次就固定：运行时「收听 / 停止收听」
        # 会改 _audio_enabled 与声卡流状态，旧写法让开关永远不生效（真 bug）。
        def _player_ok() -> bool:
            # 门控只看 available + _audio_enabled：收听开关由
            # set_audio_enabled() 推送到这里，不需要再查 is_playing
            # （有些合法 player 实现没有该属性，多一层判断会把所有帧挡掉）。
            return bool(player is not None
                        and getattr(player, "available", False)
                        and self._audio_enabled)

        while self._running:
            buf, n = self._in.read()
            if n < 0:
                break
            if n <= 0:
                continue
            # 停止解调 / 不收听（idle）：只归还缓冲区，不做任何数组转换、增益
            # 检查或静噪档切换。旧实现先转换、再发现"没在解调"，白烧 CPU，
            # 也让人怀疑"点了停止还在解调"。对照 SDR++ playing=false。
            # 每帧重算 _player_ok()：运行时收听开关 / 声卡流状态会变。
            if not _player_ok():
                self.frames_skipped += 1
                self._in.flush()
                continue
            iq = np.asarray(buf[:n], dtype=np.complex64)
            self._in.flush()

            mode = self._cfg.mode
            if mode != self.last_demod_mode:
                # 切模式：分析带与噪声基线都换，重新标定
                self._squelch.set_mode(mode)
            self.last_demod_mode = mode
            # 增益变化：噪声底整体平移，必须重打基线
            gain_now = float(self._cfg.gain_db)
            if gain_now != self._last_gain_db:
                self._last_gain_db = gain_now
                self.recalibrate()
            if mode in ("RAW", "DIG"):
                continue

            # ===== WFM 广播路径：信道就是全带宽，先鉴频解调，再据音频形态静噪 =====
            if mode == "WFM":
                if self._wfm_rx is None:
                    self._wfm_rx = _dsp.WFMReceiver(
                        sample_rate=self._sr, audio_sr=48000)
                try:
                    audio = self._wfm_audio(iq)
                except Exception as exc:  # noqa: BLE001
                    self._report_unexpected(exc, mode)
                    break
                if audio is None or audio.size == 0:
                    continue
                self.frames_demod += 1
                # 静噪门控（唯一刻度）：相对该模式噪声基线的余量。
                # WFM 与窄带用同一判定，差别只在分析带/标定（见 squelch.py）。
                try:
                    self._squelch_gate(audio, player, mode)
                except Exception as exc:  # noqa: BLE001
                    self._report_unexpected(exc, mode)
                    break
                try:
                    self._push_audio(audio, player, mode)
                except Exception as exc:  # noqa: BLE001
                    self._report_unexpected(exc, mode)
                    break
                continue

            # ===== 窄带路径（FM/NFM/AM/USB/LSB/CW）=====
            # 先 VFO DDC（NCO 搬频 + 有理重采样 + Nuttall LPF）取出 48k 信道 IQ，
            # 再解调；静噪门控放在**解调后音频**上（统一口径，见 squelch.py 常量段）。
            if self._vfo is None:
                # VFO 不可用：窄带无法解调，跳过（不造假音频）
                continue
            try:
                vfo_out = self._vfo_ddc(iq)
            except Exception as exc:  # noqa: BLE001
                self._report_unexpected(exc, mode)
                break
            if vfo_out is None or len(vfo_out) <= 16:
                continue

            try:
                audio = self._demod_48k(_dsp, mode, vfo_out)
            except (ValueError, IndexError, FloatingPointError) as exc:
                # 单帧数据可预期异常（形状/索引/数值边界）：记录并上报，
                # 本帧跳过继续收；编程错误（TypeError/AttributeError 等）不在此列，
                # 必须上抛，否则"频谱有信号、没有声音、没有提示"。
                self._report_demod_failure(mode, exc)
                continue
            except Exception as exc:  # noqa: BLE001
                self._report_unexpected(exc, mode)
                break
            if audio is None or audio.size == 0:
                continue

            self.frames_demod += 1
            # 静噪门控（唯一刻度）：相对该模式噪声基线的余量（与 WFM 同口径）。
            try:
                self._squelch_gate(audio, player, mode)
            except Exception as exc:  # noqa: BLE001
                self._report_unexpected(exc, mode)
                break

            try:
                self._push_audio(audio, player, mode)
            except Exception as exc:  # noqa: BLE001
                self._report_unexpected(exc, mode)
                break
        self._running = False

    def shutdown(self):
        self._running = False
        try:
            self._in.stop_reader()
        except Exception as exc:
            # 输入流可能已随管线销毁：关停照旧继续，但要能查到是哪一类线程
            log.debug("%s.stop_reader 失败（按已析构处理）: %s",
                      type(self).__name__, exc)


# ======================================================================
# 线程 N+1：录制 tap（独立于解调路径，累积 baseband）
# ======================================================================
class RecordTap(QThread):
    """从 record stream 读 IQ，回调交给 main_window 累积（录制开关在 UI 侧判定）。

    与解调解耦：即使解调 worker 卡顿/被静噪门住，录制也不被阻塞。
    """

    #: 任一阶段失败：tap 已终止，上层必须中止录音并重建接收链
    record_failed = Signal(str)

    def __init__(self, in_stream: PingPongStream,
                 on_iq: Callable[..., None],
                 enabled: Optional[Callable[[], bool]] = None,
                 parent: Optional[QObject] = None, *,
                 generation_getter: Optional[Callable[[], int]] = None):
        super().__init__(parent)
        self._in = in_stream
        self._on_iq = on_iq
        #: 录制开关来源（UI 侧 _recording）。None = 恒开（兼容既有调用）。
        #: 关时只排水不复制：旧版不录制也整帧 np.array 拷贝 + 回调，
        #: 2.4 MS/s 下等于每秒白烧 ~18 MB 的 memcpy 和一次跨线程调用。
        self._enabled = enabled or (lambda: True)
        #: 录音段代次。在发起读取前截取并绑定到本次读取，回调时交给 UI；
        #: 若读取返回前发生改率，这块旧缓冲仍带旧代次。None 保留单参回调契约。
        self._generation_getter = generation_getter
        self._running = False
        self._stage = "read"

    def run(self):
        """线程边界：任何未预期异常都上报终止，并保证运行标记归零。"""
        self._running = True
        self._stage = "read"
        try:
            self._run_loop()
        except Exception as exc:  # noqa: BLE001 - QThread 边界必须收口
            stage = self._stage
            reason = f"{stage}: {type(exc).__name__}: {exc}"
            log.exception("录音 tap 失败（stage=%s）：%s", stage, exc)
            try:
                self.record_failed.emit(reason)
            except Exception:  # noqa: BLE001 - 信号失败也只能落日志
                log.exception("录音 tap 失败信号发布失败：%s", reason)
        finally:
            self._running = False

    def _run_loop(self):
        while self._running:
            # 代次属于本次读取，而不是 read 返回或回调执行时。只在 read 后
            # 采样会留下一个窗口：旧缓冲已取出，改率开新段后才读到新代次，
            # 于是旧速率样本被光明正大地写进新段。
            self._stage = "generation"
            generation = (self._generation_getter()
                          if self._generation_getter is not None else None)
            self._stage = "read"
            buf, n = self._in.read()
            if n < 0:
                break
            if n <= 0:
                continue
            self._stage = "enabled"
            if not self._enabled():
                self._stage = "flush"
                self._in.flush()
                continue
            # 复制可能被调度暂停；generation 已绑定到本次读取，旧块不会因
            # shutdown/开新段发生在复制期间而取得新身份。
            self._stage = "copy"
            iq = np.array(buf[:n], dtype=np.complex64)
            self._stage = "flush"
            self._in.flush()
            # 普通写盘错误由 MainWindow 回调自行收口；漏到这里的是未预期异常。
            self._stage = "callback"
            if generation is None:
                self._on_iq(iq)
            else:
                self._on_iq(iq, generation)

    def shutdown(self):
        self._running = False
        try:
            self._in.stop_reader()
        except Exception as exc:
            # 输入流可能已随管线销毁：关停照旧继续，但要能查到是哪一类线程
            log.debug("%s.stop_reader 失败（按已析构处理）: %s",
                      type(self).__name__, exc)


# ======================================================================
# 编排器：组装全部乒乓流 + splitter + 线程，统一 start/stop
# ======================================================================
class ReceivePipeline(QObject):
    """组装并启停整条接收流水线。

    用法（main_window 连接成功后）::

        pipe = ReceivePipeline(
            read_fn=backend.read_samples, sr=sr,
            gen=self.spectrum.generator,
            center_getter=lambda: backend.get_frequency(),
            main_vfo_dsp=vfo1, vfo2_dsp=vfo2,
            player=self._audio_player, config=self._demod_cfg,
            on_record_iq=self._on_pipeline_record_iq,
        )
        pipe.start()
        # ...
        pipe.shutdown()

    frame_ready 信号跨线程到 UI：UI 槽里做 repaint + doppler tap + RSSI。
    """

    frame_ready = Signal(object, float)
    #: 读线程连续无数据（≈1s）：上层应查询后端 status 并如实更新 UI
    read_failed = Signal(str)
    #: FFT worker 任一阶段失败：停止消费并上报，上层按链路故障收尾
    frame_failed = Signal(str)
    #: 单帧解调失败（限流后上报）：状态栏/日志据此给用户提示，不静默
    demod_failed = Signal(str)
    #: 解调 worker 已终止：当前管线不再有可信音频/tap，上层按故障收尾
    demod_stopped = Signal(str)
    #: 录音 tap 已终止：当前录音必须标为不完整，上层按故障收尾
    record_failed = Signal(str)
    #: 静噪基线标定状态（标定中/完成/失败）：失败必须可见
    squelch_state = Signal(str)
    #: 后台回收结束：True = 五个线程全部退出；False = 有线程超预算仍活着
    shutdown_finished = Signal(bool)
    #: 超预算仍未退出的线程类名。上层收到即按「链路不可再用」呈现
    #: （``link_state=disconnected`` 口径），不弹模态、不假装还连着。
    threads_stale = Signal(list)

    def __init__(self, read_fn: Callable[[int], Optional[np.ndarray]],
                 sr: float,
                 gen,
                 center_getter: Callable[[], float],
                 main_vfo_dsp,
                 vfo2_dsp,
                 player,
                 config: SharedDemodConfig,
                 on_record_iq: Callable[..., None],
                 record_enabled: Optional[Callable[[], bool]] = None,
                 audio_enabled: bool = False,
                 parent: Optional[QObject] = None, *,
                 record_generation: Optional[Callable[[], int]] = None):
        super().__init__(parent)
        self._read_fn = read_fn
        self._sr = float(sr)
        self._gen = gen
        self._center_getter = center_getter
        self._player = player
        self._cfg = config
        self._on_record_iq = on_record_iq

        # 输入乒乓流（reader 写，splitter 读）
        self._input = PingPongStream(dtype=np.complex64, buffer_size=READ_BLOCK_SAMPLES * 4)
        self._splitter = StreamSplitter(self._input)

        # 各路下游独立乒乓流
        self._spectrum_stream = PingPongStream(np.complex64, READ_BLOCK_SAMPLES * 4)
        self._vfo1_stream = PingPongStream(np.complex64, READ_BLOCK_SAMPLES * 4)
        self._vfo2_stream = (PingPongStream(np.complex64, READ_BLOCK_SAMPLES * 4)
                             if vfo2_dsp is not None else None)
        self._record_stream = PingPongStream(np.complex64, READ_BLOCK_SAMPLES * 4)

        self._reader = IqReaderThread(read_fn, self._input, READ_BLOCK_SAMPLES)
        self._reader.read_failed.connect(self.read_failed)
        self._fft = FftWorker(self._spectrum_stream, gen, self._sr, center_getter)
        self._fft.frame_ready.connect(self._on_fft_frame)
        self._fft.frame_failed.connect(self.frame_failed)
        # 设备连上 ≠ 开始收听（对照 SDR++ playing=false）：两路解调初始都不
        # 使能，等用户点「收听」由 _sync_listen_workers 打开。旧实现 _demod1
        # 默认 True，一旦上面的同步没跑到（或异步顺序变化）就会"没点收听
        # 却在解调"，这正是真机上"点了停止还在解调"的温床。
        # 非 GUI 消费者（基准/浸泡脚本）确实要"一造出来就解调"，用
        # audio_enabled=True 显式声明；默认仍是不解调，避免悄悄开跑。
        self._demod1 = DemodWorker(self._vfo1_stream, main_vfo_dsp, player,
                                   config, self._sr,
                                   audio_enabled=bool(audio_enabled))
        self._demod2 = (DemodWorker(self._vfo2_stream, vfo2_dsp, player,
                                    config, self._sr, audio_enabled=False)
                        if vfo2_dsp is not None else None)
        # 解调失败 / 静噪标定失败：如实转发布线（UI 侧可选择接状态栏）
        for w in (x for x in (self._demod1, self._demod2) if x is not None):
            w.demod_failed.connect(self.demod_failed)
            w.demod_stopped.connect(self.demod_stopped)
            w.squelch_state.connect(self.squelch_state)
        self._record = RecordTap(self._record_stream, on_record_iq,
                                 enabled=record_enabled,
                                 generation_getter=record_generation)
        self._record.record_failed.connect(self.record_failed)

        self._started = False
        #: 后台 join 线程（shutdown 后才有）
        self._reaper = None
        #: 关停超预算仍未退出的线程
        self._stale_threads: list = []
        #: 已进入异步退役集合；只允许 GUI 线程解除最后强引用。
        self._retired_held = False

    @Slot(object, float)
    def _on_fft_frame(self, iq: np.ndarray, sr: float):
        # 转发给 UI（跨线程 queued 连接自动 marshal）
        self.frame_ready.emit(iq, sr)

    def set_demod_enabled(self, on: bool) -> None:
        """idle（停止解调）时把 VFO 通道从 splitter 解绑，收听时重新绑定。

        DemodWorker 在 idle 下本就不跑 DDC（run() 门控），但 splitter 仍会为
        它每帧做一次 128 KiB 拷贝（2.4 MS/s ≈ 146 帧/s，≈18 MB/s 纯 memcpy）。
        SDR++ 的口径是"停止解调 = 不再为解调做任何工作"，所以这里把通道摘掉。
        worker 会阻塞在 read()，重新 bind 后自动恢复，不需要重启线程。
        """
        streams = [self._vfo1_stream]
        if self._vfo2_stream is not None:
            streams.append(self._vfo2_stream)
        for st in streams:
            if on:
                self._splitter.bind(st)
            else:
                self._splitter.unbind(st)

    def start(self):
        if self._started:
            return
        # 先绑下游，再启动 splitter，最后启动 reader（数据自顶向下流）
        self._splitter.bind(self._spectrum_stream)
        self._splitter.bind(self._vfo1_stream)
        if self._vfo2_stream is not None:
            self._splitter.bind(self._vfo2_stream)
        self._splitter.bind(self._record_stream)
        self._splitter.start()
        self._fft.start()
        self._demod1.start()
        if self._demod2 is not None:
            self._demod2.start()
        self._record.start()
        self._reader.start()
        self._started = True

    def shutdown(self):
        """请求关停并**立刻返回**：join 交给后台回收线程，GUI 侧不等。

        旧实现在 GUI 线程上逐个 ``wait(2000)`` × 5：五个线程只要有一个卡在
        不可打断的调用里，断连/重建流水线时界面就会连同整条事件循环冻住，
        最坏 10 s。现在这里只做不阻塞的事——置停止标志、唤醒各阻塞点、
        把 join 交给 ``_reap_threads()``。

        边界（明说，调用方要知道）：
          - join 不再同步完成，``shutdown()`` 返回后**不得**假设线程已死。
            重建流水线时旧 reader 可能还在设备 read 里，最长到设备自己的
            读超时（rtl_tcp 2.0 s）；这条窗口由 ``threads_stale`` 上报，
            不静默。
          - 绝不强杀线程（Python 无 detach，强杀会留半初始化的内核态）。
            超预算仍未退出的记入 ``stale_threads``，发 ``shutdown_finished(False)``，
            上层据此把链路如实标成断开（``link_state=disconnected`` 口径）。
          - 幂等：重复调用只唤醒一次，不会重复起回收线程。
        """
        if not self._started:
            return
        self._started = False
        # 即使调用方立刻丢掉局部/窗口属性，模块集合也会保活到 join 完成。
        with _RETIRED_LOCK:
            _RETIRED_PIPELINES.add(self)
            self._retired_held = True

        # 1) 先停生产者（reader），唤醒其 swap()
        try:
            self._reader.shutdown()
        except Exception as exc:
            # 后续步骤按「已尽力」继续：这里失败通常意味着对象已半销毁
            log.debug("ReceivePipeline.shutdown reader 停止失败: %s", exc)
        # 2) splitter 停读输入流（唤醒其 read()）
        try:
            self._splitter.stop()
        except Exception as exc:
            log.debug("ReceivePipeline.shutdown splitter 停止失败: %s", exc)
        # 3) 停各下游消费者（唤醒各自 read()）
        for w in (x for x in (self._fft, self._demod1, self._demod2,
                              self._record) if x is not None):
            try:
                w.shutdown()
            except Exception as exc:
                log.debug("ReceivePipeline.shutdown 下游 %s 停止失败: %s",
                          type(w).__name__, exc)
        # 4) 清停止标志并关流：先清标志再关，免得关流途中又灌进一帧。
        for s in (x for x in (self._input, self._spectrum_stream,
                              self._vfo1_stream, self._vfo2_stream,
                              self._record_stream) if x is not None):
            try:
                s.stop_reader()
                s.stop_writer()
            except Exception as exc:
                # 流对象可能已析构；不阻断关停，但要留下是哪条流
                log.debug("ReceivePipeline.shutdown 流 %s 关闭失败: %s",
                          type(s).__name__, exc)
        # 5) join 交给后台回收线程（GUI 线程到此返回，耗时 ≈ 0）。
        #    只把 weakref 交给回收线程：管线对象随时可能被上层释放。
        reaper = self._reaper
        if reaper is None or not reaper.is_alive():
            downstream = [t for t in (self._fft, self._demod1, self._demod2,
                                      self._record) if t is not None]
            self._reaper = threading.Thread(
                target=_reap_pipeline_threads,
                args=(weakref.ref(self), downstream, self._reader),
                name="mbdsdr-pipeline-reap", daemon=True)
            self._reaper.start()

    @Slot()
    def _release_retired_reference(self) -> None:
        """GUI 线程：确认 reaper 与 worker 都结束后解除最后强引用。"""
        reaper = getattr(self, "_reaper", None)
        if reaper is not None and reaper.is_alive():
            # reaper 返回前仍可能持有 pipe/worker 局部引用；不能在它尚未
            # 退出时解除模块集合保有。10ms 后由 GUI 线程再检查。
            QTimer.singleShot(10, self, self._release_retired_reference)
            return
        if self.alive_threads:
            # 回收期间出现异常重启/漏网线程：继续保活，不能析构 QThread。
            return
        with _RETIRED_LOCK:
            _RETIRED_PIPELINES.discard(self)
            self._retired_held = False

    def wait_for_shutdown(self, timeout_ms: int = 3000) -> bool:
        """等后台回收线程结束，**并**确认没有线程还活着（仅测试/退出前用）。

        返回 True 的充要条件是「回收线程已结束 且 五个线程全部退出」。
        只有回收线程结束不算数：超预算的线程会被记进 ``stale_threads``，
        它们仍然是野线程；旧实现只判回收线程存活（且回收线程为 None 时直接
        返回 True），会让调用方把「等够了」当成「干净了」——这正是安静地
        留野线程的口子。GUI 槽里不要调本方法。
        """
        reaper = self._reaper
        if reaper is not None:
            reaper.join(timeout_ms / 1000.0)
            if reaper.is_alive():
                return False
        return not self.alive_threads

    @property
    def stale_threads(self):
        """关停超预算仍未退出的线程（空列表 = 干净退出）。"""
        return list(self._stale_threads)

    @property
    def alive_threads(self):
        """当前仍在运行的流水线线程（不依赖回收线程的记账）。"""
        return [t for t in (self._reader, self._fft, self._demod1,
                            self._demod2, self._record)
                if t is not None and t.isRunning()]
