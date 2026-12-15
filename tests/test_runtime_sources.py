# SPDX-License-Identifier: MIT
"""运行时数据源快照（Task 70-73）的守卫。

只用假对象：不开串口、不启线程、不联网、不碰真实硬件。

覆盖：
1. GNSS 在线 → 时间/站址来源均为 gnss，字段完整；
2. GNSS 断开 → 回退来源明确，lat/lon 不被伪造（不拿旧 fix 冒充当前站址）；
3. 无 SDR → ``sdr.connected=false`` + 原因，时间/天空字段仍可用；
4. 控制器 / Web ``/status`` / CLI ``--status`` 三处序列化出的
   ``runtime_sources`` 字段一致；
5. ``sky_health.health_snapshot`` 只透传该快照，不另造第二份时间/站址。
"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.core.controller import SDRController  # noqa: E402
from mbdsdr_ai.core.cli import run  # noqa: E402
from mbdsdr_ai.gnss_timestamps import nmea_log_to_utc_datetime  # noqa: E402
from mbdsdr_ai.runtime_sources import RuntimeSources  # noqa: E402
from mbdsdr_ai.serial_gnss import nmea_checksum  # noqa: E402
from mbdsdr_ai.sky_health import health_snapshot  # noqa: E402
from mbdsdr_ai.web.server import WebServer  # noqa: E402

FIXED_NOW = 1_700_000_000.0
FIX_LAT = 48.1173
FIX_LON = 11.5167


def _sentence(body: str) -> str:
    return f"${body}*{nmea_checksum(body):02X}"


#: 每次调用都现取时钟算出来的「年龄」字段。三个入口各自调一次 ``snapshot()``，
#: 这些值必然微差——它们不是接线差异，逐位相等是错的断言目标。
#: 2026-12-12 全量跑暴露：``fix_age_s`` / ``data_age_s`` 加进快照后，
#: 「三处一致」用例开始按浮点尾差判红。
_VOLATILE_AGE_KEYS = ("data_age_s", "fix_age_s", "age_s")


def _without_volatile_ages(snapshot):
    """复制一份快照并去掉年龄类字段（其余原样，深度复制不污染入参）。"""
    def _strip(node):
        if isinstance(node, dict):
            return {k: _strip(v) for k, v in node.items()
                    if k not in _VOLATILE_AGE_KEYS}
        if isinstance(node, list):
            return [_strip(v) for v in node]
        return node
    return _strip(snapshot)


# 有效 RMC：2023-09-23 12:35:19 UTC（date=230923）
RMC_VALID = _sentence(
    "GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230923,003.1,W")
RMC_UTC = nmea_log_to_utc_datetime([RMC_VALID])


class FakePosition:
    def __init__(self, source="real", lat=None, lon=None, alt=0.0,
                 timestamp=FIXED_NOW):
        self.source = source
        self.lat = lat
        self.lon = lon
        self.alt = alt
        self.timestamp = timestamp


class FakeGNSS:
    """最小 GNSS 监视器替身（无串口、无线程）。"""

    def __init__(self, lat=FIX_LAT, lon=FIX_LON):
        self.connected = True
        self.port = "COM7"
        self._position = FakePosition(lat=lat, lon=lon, alt=545.4)
        self._rmc = RMC_VALID

    def is_connected(self) -> bool:
        return self.connected

    def get_position(self):
        if not self.connected:
            return FakePosition(source="none", timestamp=None)
        return self._position

    def get_last_rmc(self):
        return self._rmc if self.connected else None


class FakeTimeEngine:
    def __init__(self):
        self.unix = None
        self.rate = 1.0
        self.set_unix_calls = []
        self.set_time_now_calls = 0

    def set_unix(self, ts):
        self.unix = float(ts)
        self.rate = 0.0
        self.set_unix_calls.append(float(ts))

    def resume(self, rate=1.0):
        self.rate = float(rate)

    def pause(self):
        self.rate = 0.0

    def set_time_now(self):
        self.unix = None
        self.rate = 1.0
        self.set_time_now_calls += 1

    def is_following_system(self) -> bool:
        return self.unix is None

    def now_unix(self) -> float:
        return self.unix if self.unix is not None else 0.0


def _ctrl(tmp_path) -> SDRController:
    return SDRController(backend=None, config_dir=str(tmp_path))


def _assert_gnss_fields(snap: dict) -> None:
    for key in ("connected", "port", "fix", "time_source", "precision",
                "site_source", "lat_deg", "lon_deg", "last_update_utc",
                "reason"):
        assert key in snap["gnss"], f"gnss 缺字段 {key}: {snap['gnss']}"
    for key in ("source", "precision"):
        assert key in snap["time"], f"time 缺字段 {key}: {snap['time']}"
    for key in ("source", "lat_deg", "lon_deg", "alt_m"):
        assert key in snap["site"], f"site 缺字段 {key}: {snap['site']}"
    for key in ("connected", "device", "reason", "last_update_utc"):
        assert key in snap["sdr"], f"sdr 缺字段 {key}: {snap['sdr']}"


def test_gnss_online_marks_time_and_site_as_gnss(tmp_path):
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=FakeGNSS(),
                             time_engine=engine, station=ctrl)

    snap = sources.sync_gnss(now_utc=FIXED_NOW)
    _assert_gnss_fields(snap)

    assert snap["gnss"]["connected"] is True
    assert snap["gnss"]["fix"] is True
    assert snap["gnss"]["port"] == "COM7"
    assert snap["gnss"]["time_source"] == "nmea"
    assert snap["gnss"]["precision"]
    assert snap["gnss"]["site_source"] == "gnss"
    assert snap["gnss"]["lat_deg"] == pytest.approx(FIX_LAT)
    assert snap["gnss"]["lon_deg"] == pytest.approx(FIX_LON)

    assert snap["time"]["source"] == "gnss"
    assert snap["time"]["time_source"] == "nmea"
    assert snap["site"]["source"] == "gnss"
    assert snap["site"]["lat_deg"] == pytest.approx(FIX_LAT)
    assert snap["site"]["lon_deg"] == pytest.approx(FIX_LON)
    # GNSS 的海拔与经纬度同源，快照里不能只剩经纬度（观测档案 site.alt_m）
    assert snap["site"]["alt_m"] == pytest.approx(545.4)

    assert RMC_UTC is not None
    assert engine.set_unix_calls == [pytest.approx(RMC_UTC.timestamp())]
    assert engine.is_following_system() is False


def test_gnss_fix_preserves_paused_simulation_time(tmp_path):
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    engine.set_unix(FIXED_NOW)
    engine.pause()
    sources = RuntimeSources(sdr=ctrl, gnss=FakeGNSS(),
                             time_engine=engine, station=ctrl)

    snap = sources.sync_gnss(now_utc=FIXED_NOW + 1.0)

    assert engine.unix == pytest.approx(FIXED_NOW)
    assert engine.rate == 0.0
    assert engine.set_unix_calls == [pytest.approx(FIXED_NOW)]
    assert snap["gnss"]["fix"] is True
    assert snap["site"]["source"] == "gnss"
    assert "暂停" in snap["gnss"]["reason"]


def test_gnss_fix_preserves_fast_forward_time_and_rate(tmp_path):
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    engine.set_unix(FIXED_NOW)
    engine.resume(300.0)
    sources = RuntimeSources(time_engine=engine, station=ctrl)

    snap = sources.record_fix({
        "source": "real",
        "latitude": FIX_LAT,
        "longitude": FIX_LON,
        "utc_datetime": RMC_UTC.isoformat(),
        "timestamp": FIXED_NOW,
    })

    assert engine.unix == pytest.approx(FIXED_NOW)
    assert engine.rate == pytest.approx(300.0)
    assert engine.set_unix_calls == [pytest.approx(FIXED_NOW)]
    assert snap["gnss"]["fix"] is True
    assert "模拟" in snap["gnss"]["reason"]


def test_pause_after_gnss_sync_survives_later_fix(tmp_path):
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=FakeGNSS(),
                             time_engine=engine, station=ctrl)
    sources.sync_gnss(now_utc=FIXED_NOW)
    applied_at = engine.unix
    engine.pause()

    snap = sources.record_fix({
        "source": "real",
        "latitude": FIX_LAT,
        "longitude": FIX_LON,
        "utc_datetime": RMC_UTC.isoformat(),
        "timestamp": FIXED_NOW + 1.0,
    })

    assert engine.unix == pytest.approx(applied_at)
    assert engine.rate == 0.0
    assert len(engine.set_unix_calls) == 1
    assert snap["gnss"]["time_source"] == "nmea"
    assert snap["time"]["following_system"] is False


def test_gnss_offline_falls_back_without_forging_coordinates(tmp_path):
    ctrl = _ctrl(tmp_path)
    ctrl.set_ground_station(45.0, 120.0, 10.0, source="user")
    monitor = FakeGNSS()
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=monitor,
                             time_engine=engine, station=ctrl)

    online = sources.sync_gnss(now_utc=FIXED_NOW)
    assert online["site"]["source"] == "gnss"
    assert engine.set_unix_calls

    monitor.connected = False
    offline = sources.sync_gnss(now_utc=FIXED_NOW + 1.0)
    _assert_gnss_fields(offline)

    # GNSS 自己的坐标必须清空，不能拿旧 fix 冒充当前定位
    assert offline["gnss"]["connected"] is False
    assert offline["gnss"]["fix"] is False
    assert offline["gnss"]["lat_deg"] is None
    assert offline["gnss"]["lon_deg"] is None
    assert offline["gnss"]["time_source"] == "none"

    # 时间：回退系统时钟，绝不标 gnss
    assert offline["time"]["source"] == "system"
    assert offline["time"]["time_source"] == "none"
    assert engine.set_time_now_calls == 1
    assert engine.is_following_system() is True

    # 站址：回退到接线前的手填值
    assert offline["site"]["source"] == "manual"
    assert offline["site"]["lat_deg"] == pytest.approx(45.0)
    assert offline["site"]["lon_deg"] == pytest.approx(120.0)
    assert offline["site"]["alt_m"] == pytest.approx(10.0)


def test_gnss_offline_without_manual_site_reports_none(tmp_path):
    ctrl = _ctrl(tmp_path)
    monitor = FakeGNSS()
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=monitor,
                             time_engine=engine, station=ctrl)

    sources.sync_gnss(now_utc=FIXED_NOW)
    monitor.connected = False
    snap = sources.sync_gnss(now_utc=FIXED_NOW + 1.0)

    assert snap["site"]["source"] == "none"
    assert snap["site"]["lat_deg"] is None
    assert snap["site"]["lon_deg"] is None
    assert snap["site"]["alt_m"] is None
    assert snap["gnss"]["lat_deg"] is None


def test_gnss_port_error_is_published_only_when_present(tmp_path):
    """串口/重连原因要进快照：断开时写明「为什么」，没有原因就是 null。

    这是「未连接」与「口开着但没数据」在消费端（状态面板/手机/头显）分得开
    的唯一依据；缺省 null 表示未知，不猜。
    """
    ctrl = _ctrl(tmp_path)
    monitor = FakeGNSS()
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=monitor,
                             time_engine=engine, station=ctrl)

    online = sources.sync_gnss(now_utc=FIXED_NOW)
    assert online["gnss"]["port_error"] is None, "在线且无错误时不得写原因"

    class _Reader:
        last_error = "串口 COM6 已打开，但 5 s 内没有收到任何数据"

    monitor._reader = _Reader()
    monitor.connected = False
    offline = sources.sync_gnss(now_utc=FIXED_NOW + 1.0)
    assert offline["gnss"]["port_error"] == _Reader.last_error

    monitor._reader = None
    plain = sources.sync_gnss(now_utc=FIXED_NOW + 2.0)
    assert plain["gnss"]["port_error"] is None


def test_no_sdr_reports_reason_but_keeps_sky_time_fields(
        monkeypatch, tmp_path):
    ctrl = _ctrl(tmp_path)
    ctrl.set_gnss_monitor(FakeGNSS())
    engine = FakeTimeEngine()
    monkeypatch.setattr("mbdsdr_ai.new_spacetime.get_time_engine",
                        lambda: engine)

    snap = ctrl.sync_runtime_sources()
    _assert_gnss_fields(snap)

    assert snap["sdr"]["connected"] is False
    assert snap["sdr"]["reason"], "无 SDR 时必须给出原因"
    assert snap["sdr"]["device"] is None

    # 天空/授时相关字段仍可用
    assert snap["gnss"]["connected"] is True
    assert snap["time"]["source"] == "gnss"
    assert snap["site"]["source"] == "gnss"


def test_recorded_fix_expires_without_live_monitor(tmp_path, monkeypatch):
    """天空入口缓存的 fix 也必须在 10 秒后失效，不能永久充当当前定位/授时。"""
    import mbdsdr_ai.runtime_sources as runtime_mod

    monkeypatch.setattr(runtime_mod.time, "time", lambda: FIXED_NOW)
    ctrl = _ctrl(tmp_path)
    ctrl.set_ground_station(0.0, 0.0, 0.0, source="user")
    engine = FakeTimeEngine()
    sources = RuntimeSources(time_engine=engine, station=ctrl)

    fresh = sources.record_fix({
        "source": "real",
        "latitude": FIX_LAT,
        "longitude": FIX_LON,
        "altitude_m": 10.0,
        "satellites": 9,
        "hdop": 1.0,
        "timestamp": FIXED_NOW,
        "utc_datetime": RMC_UTC.isoformat(),
    })
    assert fresh["gnss"]["fix"] is True
    assert fresh["time"]["source"] == "gnss"

    expired = sources.snapshot(now_utc=FIXED_NOW + 11.0)
    assert expired["gnss"]["connected"] is False
    assert expired["gnss"]["fix"] is False
    assert expired["gnss"]["lat_deg"] is None
    assert expired["gnss"]["lon_deg"] is None
    assert expired["gnss"]["time_source"] == "none"
    assert expired["time"]["source"] == "system"
    assert expired["site"]["source"] == "manual"
    assert expired["site"]["lat_deg"] == pytest.approx(0.0)
    assert expired["site"]["lon_deg"] == pytest.approx(0.0)
    assert engine.set_time_now_calls == 1
    assert engine.is_following_system() is True


class _ReadingGNSS(FakeGNSS):
    """带卫星数/HDOP 读数的假监视器：只给位置对象补两个字段。"""

    def __init__(self, satellites, hdop):
        super().__init__()
        self._position.satellites = satellites
        self._position.hdop = hdop


@pytest.mark.parametrize(
    "satellites, hdop, want_sats, want_hdop",
    [
        (9, 0.8, 9, 0.8),
        (9.0, 1.0, 9, 1.0),
        ("9", "0.8", 9, 0.8),
        # 非整数不能被 int() 截断成「确认过的」整数（3.7 → 3 比缺测更坏）。
        (3.7, 0.8, None, 0.8),
        (-1, 0.8, None, 0.8),
        (float("nan"), 0.8, None, 0.8),
        (True, 0.8, None, 0.8),
        # HDOP 0/负数/Inf 不是「精度极佳」，而是没有可用解。
        (9, 0.0, 9, None),
        (9, -0.3, 9, None),
        (9, float("inf"), 9, None),
    ],
)
def test_gnss_reading_gate_rejects_untrusted_values(
        tmp_path, satellites, hdop, want_sats, want_hdop):
    """卫星数只认非负整数、HDOP 只认 (0,+∞)，两个入口口径一致。

    源头先在信封里拦一道：客户端（桌面文本 / Flutter / 头显）虽已各自设门，
    但不能让 ``/status`` 先产出假读数再靠下游补救——截断成 ``3`` 的
    ``3.7`` 在下游看起来就是可信整数。
    """
    # 入口一：在线监视器的 get_position()
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    live = RuntimeSources(gnss=_ReadingGNSS(satellites, hdop),
                          time_engine=engine, station=ctrl)
    snap = live.snapshot(now_utc=FIXED_NOW)
    assert snap["gnss"]["fix"] is True
    assert snap["gnss"]["satellites"] == want_sats
    assert (snap["gnss"]["hdop"] == pytest.approx(want_hdop)
            if want_hdop is not None else snap["gnss"]["hdop"] is None)

    # 入口二：天空图 record_fix()（无监视器，快照走 _read_fix_record）
    recorded = RuntimeSources(time_engine=FakeTimeEngine(), station=_ctrl(tmp_path))
    snap2 = recorded.record_fix({
        "source": "real",
        "latitude": FIX_LAT,
        "longitude": FIX_LON,
        "utc_datetime": RMC_UTC.isoformat(),
        "timestamp": FIXED_NOW,
        "satellites": satellites,
        "hdop": hdop,
    })
    assert snap2["gnss"]["fix"] is True
    assert snap2["gnss"]["satellites"] == want_sats
    assert (snap2["gnss"]["hdop"] == pytest.approx(want_hdop)
            if want_hdop is not None else snap2["gnss"]["hdop"] is None)


def test_disconnected_monitor_cannot_publish_cached_fix_or_port():
    """monitor 已断开时，即使 get_position 还返回旧 real 位置也必须清空。"""
    class _DisconnectedWithStalePosition:
        port = "COM3"

        def is_connected(self):
            return False

        def get_position(self):
            return FakePosition(
                source="real", lat=FIX_LAT, lon=FIX_LON, alt=10.0,
                timestamp=FIXED_NOW,
            )

    snap = RuntimeSources(
        gnss=_DisconnectedWithStalePosition(),
    ).snapshot(now_utc=FIXED_NOW + 1.0)

    assert snap["gnss"]["connected"] is False
    assert snap["gnss"]["fix"] is False
    assert snap["gnss"]["port"] is None
    assert snap["gnss"]["lat_deg"] is None
    assert snap["gnss"]["lon_deg"] is None
    assert snap["gnss"]["last_update_utc"] is None


def test_controller_web_cli_runtime_sources_are_identical(
        monkeypatch, tmp_path, capsys):
    ctrl = _ctrl(tmp_path)
    ctrl.set_gnss_monitor(FakeGNSS())
    engine = FakeTimeEngine()
    monkeypatch.setattr("mbdsdr_ai.new_spacetime.get_time_engine",
                        lambda: engine)
    ctrl.sync_runtime_sources()

    controller = ctrl.get_status().to_dict()["runtime_sources"]
    web = WebServer(backend=ctrl).status()["runtime_sources"]

    rc = run(["--status"], controller=ctrl)
    out = capsys.readouterr().out
    start = out.find("{")
    assert start >= 0, f"CLI 未输出 JSON：{out!r}"
    cli = json.loads(out[start:])["runtime_sources"]

    assert rc == 0
    # 三个入口各自调用一次 snapshot()，年龄字段按各自调用时刻现算，必然微差；
    # 去掉年龄后必须逐键相同——否则就是「三处各造一份快照」的接线漂移。
    assert _without_volatile_ages(web) == _without_volatile_ages(controller)
    assert _without_volatile_ages(cli) == _without_volatile_ages(controller)
    # 但「字段丢了」不能被上面的过滤一起放过：年龄键与 gnss_sats 三处都要在。
    for snap in (controller, web, cli):
        assert "data_age_s" in snap["sdr"]
        assert "fix_age_s" in snap["gnss"]
        assert set(snap["gnss_sats"]) == set(controller["gnss_sats"])


def test_sky_health_passes_runtime_sources_through(tmp_path):
    ctrl = _ctrl(tmp_path)
    engine = FakeTimeEngine()
    sources = RuntimeSources(sdr=ctrl, gnss=FakeGNSS(),
                             time_engine=engine, station=ctrl)
    snap = sources.sync_gnss(now_utc=FIXED_NOW)

    health = health_snapshot([], FIXED_NOW,
                             {"available": False, "reason": "无解算库"},
                             runtime_sources=snap)
    assert health["runtime_sources"] == snap
    assert health["runtime_sources"] is not snap  # 原样复制，不共享可变对象
