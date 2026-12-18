# SPDX-License-Identifier: MIT
"""
MBDSDR 卫星地面站自动化编排
======================================

本模块把卫星地面站自动化的观测调度/多普勒跟踪流程编排为纯 Python。
轨道传播与多普勒直接复用 mbdsdr_ai/gpredict_adapter.py（自有 SGP4 实现）。

说明（相关概念与公开接口，仅作技术参考，本仓未包含其源代码）::

  - 观测流程状态机: REQUEST_NEXT -> WAIT -> START OBS -> DOPPLER ->
                    RECORD -> DECODE -> UPLOAD -> STOP
  - 网络调度接口:
        GET /api/observations/next/?ground_station=<id>
        返回 JSON: {id, start, end, observation_frequency, transmitter_uuid,
                    mode_id, baud, ...}
  - 多普勒校正: 每 dt 秒根据 TLE 计算视线速度 v_r，
        NCO 把中心频率移到 f_rx = f_tx*(1 - v_r/c)
  - 解调模式枚举:
        CW (Morse), AFSK (1200/2200), FSK (9600), GMSK (9600/4800),
        LRPT (NOAA 66.67kHz subcarrier), Apt

satnogs-client / gr-satnogs (satnogs.org) 仅作技术参考与致谢。
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

from .gpredict_adapter import (
    TLEParser, TLEData, GeoStation, Observation,
)
from .sat_passes import DopplerSampler, GroundStation


# =====================================================================
# 解调模式枚举（典型地面站模式）
# =====================================================================
class DemodMode(str, Enum):
    """satnogs 支持的解调模式。

    典型地面站解调模式
    """
    CW = "CW"                 # 莫尔斯电报，带宽 ~50-500 Hz
    AFSK = "AFSK"             # 1200/2200 Hz 移频 (AX.25)
    FSK = "FSK"               # 连续 FSK，常用 9600 baud
    GMSK = "GMSK"             # GMSK (9600/4800/48000)
    LRPT = "LRPT"             # NOAA 低分辨率图像，66.67 kHz 副载波
    APT = "APT"               # NOAA 模拟传真，1200 Hz 副载波

    @property
    def default_bandwidth_hz(self) -> float:
        """典型解调带宽。"""
        return {
            DemodMode.CW: 500.0,
            DemodMode.AFSK: 3000.0,
            DemodMode.FSK: 9600.0,
            DemodMode.GMSK: 9600.0,
            DemodMode.LRPT: 80000.0,
            DemodMode.APT: 4160.0,
        }[self]

    @property
    def default_baud(self) -> float:
        """典型波特率。"""
        return {
            DemodMode.CW: 20.0,
            DemodMode.AFSK: 1200.0,
            DemodMode.FSK: 9600.0,
            DemodMode.GMSK: 9600.0,
            DemodMode.LRPT: 62500.0,   # LRPT 符号率 62.5 ksym/s
            DemodMode.APT: 1200.0,
        }[self]


# =====================================================================
# 多普勒校正
# =====================================================================
@dataclass
class DopplerPoint:
    """多普勒校正曲线的一个采样点。"""
    time_unix_s: float
    rx_freq_hz: float          # NCO 应把中心频率移到这里
    doppler_hz: float          # 相对标称频率的频偏
    range_rate_kms: float


class DopplerCorrector:
    """多普勒校正器。

    用 TLE + 地面站位置算整个过境的多普勒曲线；
    每 dt 秒根据当前时刻插值出应调中心频率，驱动 NCO。
    多普勒由视线速度(range_rate)算 f_rx = f_tx*(1-v_r/c)。
    """

    def __init__(self, tle: TLEData, station: GeoStation, tx_freq_hz: float,
                 sample_dt_s: float = 1.0):
        self.tle = tle
        self.station = station
        self.tx_freq_hz = tx_freq_hz
        self.sample_dt_s = sample_dt_s
        self._curve: List[DopplerPoint] = []

    def build_curve(self, t_start_s: float, t_end_s: float) -> List[DopplerPoint]:
        """在过境期间采样多普勒曲线。

        传播、站心几何与多普勒公式统一走 ``sat_passes.DopplerSampler``，
        本类只负责把它映射成 satnogs 的 ``DopplerPoint`` 形状。原实现自带
        一份 SGP4 + doppler_shift 曲线，与 ``compute_doppler_curve`` 并存会
        让同一次过境出现两条口径不同的曲线，已删除。
        """
        self._curve = []
        gs = GroundStation(lat_deg=self.station.lat_deg,
                           lon_deg=self.station.lon_deg,
                           alt_m=self.station.alt_km * 1000.0)
        sampler = DopplerSampler([self.tle.line1, self.tle.line2], gs)
        if not sampler.ok:
            return self._curve
        t = t_start_s
        while t <= t_end_s + 1e-6:
            r = sampler.sample(sampler.time_at_unix(t), self.tx_freq_hz)
            if r is not None:
                _az, _el, _rng, rr, dop = r
                self._curve.append(DopplerPoint(
                    time_unix_s=t, rx_freq_hz=self.tx_freq_hz + dop,
                    doppler_hz=dop, range_rate_kms=rr))
            t += self.sample_dt_s
        return self._curve

    def nco_freq_at(self, t_unix_s: float) -> float:
        """当前时刻 NCO 应调中心频率（线性插值）。"""
        if not self._curve:
            raise RuntimeError("先调用 build_curve() 生成多普勒曲线")
        if t_unix_s <= self._curve[0].time_unix_s:
            return self._curve[0].rx_freq_hz
        if t_unix_s >= self._curve[-1].time_unix_s:
            return self._curve[-1].rx_freq_hz
        for i in range(1, len(self._curve)):
            if self._curve[i].time_unix_s >= t_unix_s:
                a, b = self._curve[i - 1], self._curve[i]
                frac = (t_unix_s - a.time_unix_s) / (b.time_unix_s - a.time_unix_s)
                return a.rx_freq_hz + frac * (b.rx_freq_hz - a.rx_freq_hz)
        return self._curve[-1].rx_freq_hz

    @property
    def max_doppler_hz(self) -> float:
        if not self._curve:
            return 0.0
        return max(abs(p.doppler_hz) for p in self._curve)


# =====================================================================
# 网络调度接口
# =====================================================================
@dataclass
class SatnogsObservation:
    """satnogs-network 下发的一次观测任务。

    对应 GET /api/observations/next/?ground_station=<id> 返回 JSON 字段
    """
    id: int
    start_unix_s: float
    end_unix_s: float
    observation_frequency_hz: int
    transmitter_uuid: str
    mode: str
    baud: float = 0.0
    lat: float = 0.0
    lon: float = 0.0
    alt_m: float = 0.0
    station_id: int = 0
    tle_line1: str = ""
    tle_line2: str = ""
    sat_name: str = ""

    def to_request_json(self) -> Dict[str, Any]:
        """客户端上报完成状态时 POST 的 JSON。"""
        return {
            "id": self.id,
            "approved": 0,
            "status": "data_received",
            "observation_frequency": self.observation_frequency_hz,
        }


class SatnogsNetworkClient:
    """模拟 satnogs 网络调度客户端（离线版）。

    调度接口约定:
        GET  {base}/api/observations/next/?ground_station=<id>
        -> 200 JSON: {id, start, end, observation_frequency, transmitter_uuid,
                      mode_id, transmitter__description, ...}
        GET  {base}/api/observations/finished/<id>/  ? 标记结束
        POST {base}/api/observations/finished/<id>/  上报结果

    本离线实现不发 HTTP，而是维护一个任务队列供 observer 拉取。
    """

    def __init__(self, station_id: int = 1, station_lat: float = 0.0,
                 station_lon: float = 0.0, station_alt_m: float = 0.0):
        self.station_id = station_id
        self.station_lat = station_lat
        self.station_lon = station_lon
        self.station_alt_m = station_alt_m
        self._queue: List[SatnogsObservation] = []

    def enqueue(self, obs: SatnogsObservation):
        obs.station_id = self.station_id
        obs.lat = self.station_lat
        obs.lon = self.station_lon
        obs.alt_m = self.station_alt_m
        self._queue.append(obs)
        self._queue.sort(key=lambda o: o.start_unix_s)

    def request_next(self, now_unix_s: float) -> Optional[SatnogsObservation]:
        """GET /api/observations/next/ —— 返回下一个开始的观测。"""
        for i, obs in enumerate(self._queue):
            if obs.start_unix_s >= now_unix_s - 30.0:
                return self._queue.pop(i)
        return None

    def report_finished(self, obs: SatnogsObservation, status: str = "data_received"
                        ) -> Dict[str, Any]:
        """POST 观测完成。返回上报 JSON。"""
        body = obs.to_request_json()
        body["status"] = status
        return {"url": f"/api/observations/finished/{obs.id}/",
                "method": "POST", "body": body}


# =====================================================================
# 观测流程状态机
# =====================================================================
class ObservationPipeline:
    """地面站观测流程：doppler→录制→解码→上传。

    状态机:
        IDLE -> RECEIVING (解调流图启动) ->
        DOPPLER_CORRECTING (NCO 跟踪) -> RECORDING (iq_file_sink) ->
        DECODING (fsk_demod / morse_decoder) -> UPLOADING -> DONE
    """

    STATE_IDLE = "IDLE"
    STATE_RECEIVING = "RECEIVING_DATA"
    STATE_DOPPLER = "DOPPLER_CORRECTING"
    STATE_RECORDING = "RECORDING"
    STATE_DECODING = "DECODING"
    STATE_UPLOADING = "UPLOADING"
    STATE_DONE = "DONE"
    STATE_FAILED = "FAILED"

    def __init__(self, obs: SatnogsObservation, tle: TLEData,
                 station: GeoStation):
        self.obs = obs
        self.tle = tle
        self.station = station
        self.state = self.STATE_IDLE
        self.corrector = DopplerCorrector(tle, station,
                                          obs.observation_frequency_hz)
        self.recorded_samples: int = 0
        self.decoded_packets: int = 0
        self.log: List[str] = []

    def start(self) -> Dict[str, Any]:
        """启动观测：构建多普勒曲线，进入 RECEIVING。"""
        self.state = self.STATE_RECEIVING
        self.log.append(f"[{self.obs.id}] demod flow graph started")
        self.corrector.build_curve(self.obs.start_unix_s, self.obs.end_unix_s)
        self.state = self.STATE_DOPPLER
        self.log.append(
            f"[{self.obs.id}] doppler curve built, "
            f"max|fd|={self.corrector.max_doppler_hz:.1f} Hz")
        return {
            "observation_id": self.obs.id,
            "mode": self.obs.mode,
            "baud": self.obs.baud,
            "rx_freq_at_aos": self.corrector._curve[0].rx_freq_hz,
            "rx_freq_at_los": self.corrector._curve[-1].rx_freq_hz,
            "max_doppler_hz": self.corrector.max_doppler_hz,
        }

    def tick(self, now_unix_s: float, iq_samples: int = 0) -> str:
        """推进状态机。返回当前状态。"""
        if self.state in (self.STATE_DONE, self.STATE_FAILED):
            return self.state
        if now_unix_s < self.obs.start_unix_s:
            return self.state
        if self.state == self.STATE_DOPPLER:
            self.state = self.STATE_RECORDING
            self.log.append(f"[{self.obs.id}] recording iq to file")
        if self.state == self.STATE_RECORDING:
            self.recorded_samples += iq_samples
            if now_unix_s >= self.obs.end_unix_s:
                self.state = self.STATE_DECODING
                self.log.append(f"[{self.obs.id}] decoding "
                                f"({self.obs.mode}, {self.obs.baud} baud)")
        elif self.state == self.STATE_DECODING:
            self.decoded_packets += 1   # 占位：真实解码由解码器完成
            self.state = self.STATE_UPLOADING
            self.log.append(f"[{self.obs.id}] uploading to satnogs-network")
        elif self.state == self.STATE_UPLOADING:
            self.state = self.STATE_DONE
            self.log.append(f"[{self.obs.id}] done")
        return self.state


# =====================================================================
# 工具入口
# =====================================================================
def tool_satnogs_doppler_plan(args: Dict[str, Any]) -> Dict[str, Any]:
    """给定 TLE+站+过境时刻，输出多普勒校正曲线。"""
    tle = TLEParser.parse(args["sat_name"], args["line1"], args["line2"])
    st = GeoStation(float(args["lat_deg"]), float(args["lon_deg"]),
                    float(args.get("alt_km", 0.0)))
    corr = DopplerCorrector(tle, st, float(args["frequency_hz"]),
                            sample_dt_s=float(args.get("dt_s", 10.0)))
    t0 = float(args["start_unix_s"])
    t1 = t0 + float(args.get("duration_s", 600.0))
    curve = corr.build_curve(t0, t1)
    return {
        "satellite": tle.sat_name,
        "tx_freq_hz": args["frequency_hz"],
        "points": [
            {"t_rel_s": round(p.time_unix_s - t0, 1),
             "rx_freq_hz": round(p.rx_freq_hz, 1),
             "doppler_hz": round(p.doppler_hz, 1),
             "range_rate_kms": round(p.range_rate_kms, 4)}
            for p in curve[:: max(1, len(curve) // 20)]
        ],
        "max_doppler_hz": round(corr.max_doppler_hz, 2),
        "method": "doppler-correction",
    }


def tool_satnogs_modes(args: Dict[str, Any]) -> Dict[str, Any]:
    """列出 satnogs 解调模式及其典型带宽/波特率。"""
    return {
        "modes": [
            {"name": m.value,
             "bandwidth_hz": m.default_bandwidth_hz,
             "baud": m.default_baud}
            for m in DemodMode
        ],
        "method": "groundstation-modes",
    }


# =====================================================================
# 注册
# =====================================================================
def register_satnogs_tools(registry) -> None:
    """把 satnogs 地面站自动化能力注册到 ToolRegistry。

    提供两个工具：
      - satnogs_doppler_plan : 生成多普勒校正频率曲线
      - satnogs_list_modes   : 列出解调模式(CW/AFSK/FSK/GMSK/LRPT/APT)
    """
    from .tool_registry import ToolResult

    def _doppler(args):
        try:
            data = tool_satnogs_doppler_plan(args)
            return ToolResult(success=True,
                              content=f"多普勒曲线 {len(data['points'])} 点, "
                                      f"max|fd|={data['max_doppler_hz']} Hz",
                              data=data)
        except ValueError as e:
            # TLE 校验和失败 / 坐标或频率缺失等参数问题——可操作的输入错误，
            # 不是运行时崩溃；提示两行根数的完整性（各 69 字符）。
            return ToolResult(
                success=False,
                content=f"错误: 多普勒曲线计算参数无效: {e}。"
                        f"请检查 TLE 两行根数是否完整（每行 69 字符、未被截断）。",
            )
        except Exception as e:  # noqa: BLE001
            # 非参数类崩溃（传播/几何内部异常）：仍回可读错误，但先留栈外线索
            logger.debug("satnogs 多普勒曲线计算异常: %s", e)
            return ToolResult(success=False,
                              content=f"错误: 多普勒曲线计算失败: {e}",
                              error="doppler_failed")

    def _modes(args):
        data = tool_satnogs_modes(args)
        return ToolResult(success=True,
                          content=f"satnogs 支持 {len(data['modes'])} 种解调模式",
                          data=data)

    registry.register(
        name="satnogs_doppler_plan",
        description="多普勒校正：根据 TLE+观测站+过境时间，输出 NCO 应跟踪的接收频率曲线",
        parameters={
            "type": "object",
            "properties": {
                "sat_name": {"type": "string"},
                "line1": {"type": "string"}, "line2": {"type": "string"},
                "lat_deg": {"type": "number"}, "lon_deg": {"type": "number"},
                "alt_km": {"type": "number"},
                "frequency_hz": {"type": "number"},
                "start_unix_s": {"type": "number"},
                "duration_s": {"type": "number"},
                "dt_s": {"type": "number"},
            },
            "required": ["sat_name", "line1", "line2", "lat_deg", "lon_deg",
                         "frequency_hz", "start_unix_s"],
        },
        handler=_doppler,
        category="sat_groundstation",
    )
    registry.register(
        name="satnogs_list_modes",
        description="列出地面站解调模式(CW/AFSK/FSK/GMSK/LRPT/APT)及典型带宽/波特率",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=_modes,
        category="sat_groundstation",
    )
