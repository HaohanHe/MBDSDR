# SPDX-License-Identifier: MIT
"""
mbdsdr_ai.sat_tracker 闭环跟踪器单元测试
==========================================
验证项：
  1. TLE 目录加载 / 按名选星；
  2. current_position() 输出结构合理（方位 0-360°、仰角 -90..90°、距离>0、
     校正后频率 = 下行频率 + 多普勒）；
  3. 多普勒符号正确：AOS（升起/接近）频率升高(doppler>0)，
     LOS（落下/远离）频率降低(doppler<0)；
  4. is_visible 阈值（>=5° 可见）；
  5. 无观测者位置时不崩，返回 valid=False。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.sat_tracker import SatelliteTracker, BUILTIN_TLE_DATE
from mbdsdr_ai.sat_passes import GroundStation


@pytest.fixture(autouse=True)
def _isolated_tle_disk_cache(tmp_path, monkeypatch):
    """把 TLE 磁盘缓存隔离到空目录。

    本文件钉的是「内置 TLE 基线」口径（失败/离线/身份核验），不能受开发机
    上 ``~/.mbdsdr/tle_cache`` 里已刷新过的真实 TLE 影响——否则同一用例在
    不同机器上读到不同历元。落盘/读回本身由
    ``tests/test_sat_tracker_persistence.py`` 用独立目录验证。
    """
    from mbdsdr_ai import orbit
    monkeypatch.setenv("MBDSDR_TLE_CACHE_DIR", str(tmp_path / "tle_cache"))
    orbit.reset_tle_cache()


# 兴隆公开台址（40.39417N，117.575E，海拔 50m）。
def _example_gs() -> GroundStation:
    return GroundStation(lat_deg=40.39417, lon_deg=117.575, alt_m=50.0)


# 钉死时钟：内置 TLE 历元 2026-09-25 附近，不依赖当前墙钟。
def _ts_utc(y: int, m: int, d: int) -> float:
    from datetime import datetime, timezone
    return datetime(y, m, d, tzinfo=timezone.utc).timestamp()


_FIXED_UNIX = _ts_utc(2026, 9, 26)


def test_builtin_catalog_loaded():
    """内置真实 TLE 至少 5 颗常用卫星。"""
    t = SatelliteTracker(_example_gs())
    sats = t.list_satellites()
    names = [s["name"] for s in sats]
    assert len(sats) >= 5
    for expected in ("NOAA 15", "NOAA 18", "NOAA 19", "ISS (ZARYA)"):
        assert expected in names, f"缺内置卫星 {expected}"
    # TLE 每条都是合法的 line1/line2
    for s in sats:
        l1, l2 = s["tle"]
        assert l1.startswith("1 ") and l2.startswith("2 ")
        assert len(l1) >= 69 and len(l2) >= 69
        # P10：每条都带身份/新鲜度标记（过期可显示，但标明不可默认跟踪）
        assert s["identity_status"] in ("verified", "no_data")
        assert s["tle_tier"] in ("fresh", "usable", "expired", "dead", "unknown")
        assert s["accuracy_risk"] in ("low", "moderate", "high", "unusable")
        if s["tle_tier"] in ("expired", "dead", "unknown"):
            assert s["pass_eligible"] is False


def test_select_by_name_and_id():
    t = SatelliteTracker(_example_gs())
    assert t.select_satellite("NOAA 15") is True
    assert t.selected_name == "NOAA 15"
    # 按 NORAD 编号选中
    assert t.select_satellite("25544") is True
    assert t.selected_name == "ISS (ZARYA)"
    # 不存在的卫星
    assert t.select_satellite("NOPE 9999") is False


def test_current_position_ranges():
    """方位/仰角/距离在物理合理范围；校正后频率 = 下行 + 多普勒。"""
    t = SatelliteTracker(_example_gs())
    t.select_satellite("NOAA 15")
    t.set_downlink_freq(137.62e6)
    p = t.current_position(at_unix=_FIXED_UNIX)
    assert p["valid"] is True
    assert 0.0 <= p["azimuth"] < 360.0
    assert -90.0 <= p["elevation"] <= 90.0
    assert p["range_km"] > 100.0            # LEO 斜距至少几百 km
    assert abs(p["corrected_freq_hz"] - (137.62e6 + p["doppler_hz"])) < 1e-6
    # 多普勒量级合理：LEO 在 137 MHz 上下行偏移约 ±几 kHz
    assert abs(p["doppler_hz"]) < 100e3


def test_doppler_sign_approaching_vs_receding():
    """AOS（接近）doppler>0，LOS（远离）doppler<0。

    用 next_pass() 找到一次真实过境，再把 tracker 的时钟拨到 rise/set 时刻
    读 current_position()，验证径向速度与多普勒符号。
    """
    t = SatelliteTracker(_example_gs())
    t.select_satellite("NOAA 15")
    t.set_downlink_freq(137.62e6)
    p = t.next_pass(min_alt=5.0, hours=48.0, start_unix=_FIXED_UNIX)
    assert p is not None, "兴隆公开台址 48h 内应至少有一次 NOAA 15 过境"

    pos_aos = t.current_position(at_unix=p.rise_time.utc_datetime().timestamp())
    pos_los = t.current_position(at_unix=p.set_time.utc_datetime().timestamp())

    # AOS：卫星朝观测者飞来 -> range_rate<0 -> doppler>0（接收频率升高）
    assert pos_aos["range_rate_km_s"] < 0, \
        f"AOS 应接近(range_rate<0)，实际 {pos_aos['range_rate_km_s']:.3f} km/s"
    assert pos_aos["doppler_hz"] > 0, \
        f"AOS 多普勒应为正(频率升高)，实际 {pos_aos['doppler_hz']:.1f} Hz"
    # LOS：卫星远离观测者 -> range_rate>0 -> doppler<0（接收频率降低）
    assert pos_los["range_rate_km_s"] > 0, \
        f"LOS 应远离(range_rate>0)，实际 {pos_los['range_rate_km_s']:.3f} km/s"
    assert pos_los["doppler_hz"] < 0, \
        f"LOS 多普勒应为负(频率降低)，实际 {pos_los['doppler_hz']:.1f} Hz"


def test_is_visible_threshold():
    """中天可见；地平线下不可见。"""
    t = SatelliteTracker(_example_gs())
    t.select_satellite("NOAA 15")
    p = t.next_pass(min_alt=5.0, hours=48.0, start_unix=_FIXED_UNIX)
    assert p is not None

    mid_unix = p.max_alt_time.utc_datetime().timestamp()
    assert t.is_visible(5.0, at_unix=mid_unix) is True, "中天应可见"
    # 地平线下时刻（中天后半天）应不可见
    assert t.is_visible(5.0, at_unix=mid_unix + 0.5 * 86400.0) is False, \
        "0.5 天后应已过境/不可见"


def test_no_ground_station_no_crash():
    """无观测者位置：选星不崩，current_position 返回 valid=False。"""
    t = SatelliteTracker(None)
    assert t.select_satellite("ISS (ZARYA)") is True
    p = t.current_position()
    assert p["valid"] is False
    assert p["elevation"] is None
    assert p["doppler_hz"] is None
    assert t.is_visible(5.0) is False
    assert t.next_pass() is None
    # 目录仍可用
    assert len(t.list_satellites()) >= 5


def test_downlink_freq_dict():
    """内置下行频率为科学/业余标准值，非 0。"""
    t = SatelliteTracker(_example_gs())
    assert t.downlink_freq_for("NOAA 15") == pytest.approx(137.62e6)
    assert t.downlink_freq_for("ISS (ZARYA)") == pytest.approx(145.8e6)
    assert t.downlink_freq_for("UNKNOWN SAT") == 0.0


def test_tle_date_label():
    """内置 TLE 有日期标注。"""
    t = SatelliteTracker(_example_gs())
    assert t.tle_date == BUILTIN_TLE_DATE
    assert t.tle_date.startswith("2026-")


# ---------------------------------------------------------------------------
# P10：刷新失败/身份错配必须留痕，不许静默（编号↔名称↔来源）
# ---------------------------------------------------------------------------
_NOAA15_L1 = ("1 25338U 98030A   26268.86268050  .00000085  00000+0  "
              "52080-4 0  9991")
_NOAA15_L2 = ("2 25338  98.5049 286.7672 0011219  56.3023 303.9227  "
              "14.27170971475651")


def test_refresh_failure_keeps_old_and_records_error(monkeypatch):
    t = SatelliteTracker(_example_gs())
    before = {s["name"]: s["tle"] for s in t.list_satellites()}
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)

    class _Req:
        @staticmethod
        def get(*a, **k):
            raise OSError("network unreachable")

    monkeypatch.setitem(sys.modules, "requests", _Req)
    assert t.update_tle_from_celestrak() == 0
    assert "联网刷新失败" in t.last_refresh_error       # 不静默
    after = {s["name"]: s["tle"] for s in t.list_satellites()}
    assert after == before                              # 旧值保留，不丢
    assert t.tle_date == BUILTIN_TLE_DATE               # 日期不假称已更新


def test_refresh_offline_mode_makes_no_request(monkeypatch):
    """P12：MBDSDR_OFFLINE=1 时禁止联网——不调 requests、如实报离线。"""
    t = SatelliteTracker(_example_gs())
    calls = []

    class _Req:
        @staticmethod
        def get(*a, **k):
            calls.append(a)
            raise AssertionError("离线模式不应发起网络请求")

    monkeypatch.setitem(sys.modules, "requests", _Req)
    monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    assert t.update_tle_from_celestrak() == 0
    assert calls == []
    assert "离线模式" in t.last_refresh_error
    assert t.tle_date == BUILTIN_TLE_DATE


def test_refresh_uses_connect_read_timeout_and_hard_deadline(monkeypatch):
    """缺口②：requests 超时必须传 (connect, read) 元组（覆盖连接/读取）。"""
    t = SatelliteTracker(_example_gs())
    seen = {}
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)

    class _Resp:
        text = ""

        @staticmethod
        def raise_for_status():
            return None

    class _Req:
        @staticmethod
        def get(url, timeout=None, **kwargs):
            seen["timeout"] = timeout
            return _Resp()

    monkeypatch.setitem(sys.modules, "requests", _Req)
    assert t.update_tle_from_celestrak(timeout=2.0, hard_deadline_s=3.0) == 0
    assert seen["timeout"] == (2.0, 2.0)


def test_refresh_dns_hang_returns_explicit_timeout_within_deadline(monkeypatch):
    """缺口②：DNS/getaddrinfo 卡死时，硬截止内返回明确「超时」失败，不挂住。"""
    import threading
    import time

    t = SatelliteTracker(_example_gs())
    release = threading.Event()
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)

    class _Req:
        @staticmethod
        def get(*a, **k):
            release.wait(30.0)          # 模拟 DNS 黑洞：requests timeout 不管用
            raise OSError("released")

    monkeypatch.setitem(sys.modules, "requests", _Req)
    t0 = time.monotonic()
    n = t.update_tle_from_celestrak(timeout=0.2, hard_deadline_s=0.4)
    elapsed = time.monotonic() - t0
    release.set()

    assert n == 0
    assert elapsed < 2.0                # 在上限内返回，不无限阻塞
    assert "超时" in t.last_refresh_error
    assert "联网刷新失败" in t.last_refresh_error
    assert t.tle_date == BUILTIN_TLE_DATE      # 未假装刷新成功
    assert len(t.list_satellites()) >= 5       # 内置目录保留不丢


def test_refresh_identity_mismatch_is_not_adopted(monkeypatch):
    """25338 的目录名是 NOAA 15，但下拉数据里该编号叫 ATLAS 残骸：
    不采用、不重命名、不覆盖轨道，标 mismatch 并记录冲突。"""
    t = SatelliteTracker(_example_gs())
    text = f"ATLAS 5 CENTAUR DEB\n{_NOAA15_L1}\n{_NOAA15_L2}\n"
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)

    class _Resp:
        pass

    _Resp.text = text

    @staticmethod
    def _raise_status():
        return None

    _Resp.raise_for_status = _raise_status

    class _Req:
        @staticmethod
        def get(*a, **k):
            return _Resp()

    monkeypatch.setitem(sys.modules, "requests", _Req)
    assert t.update_tle_from_celestrak() == 0
    assert t.identity_conflicts and \
        t.identity_conflicts[0]["object_name"] == "ATLAS 5 CENTAUR DEB"
    sats = {s["name"]: s for s in t.list_satellites()}
    assert sats["NOAA 15"]["identity_status"] == "mismatch"
    assert sats["NOAA 15"]["degraded"] is True
    assert sats["NOAA 15"]["tle"][0] == _NOAA15_L1      # 旧轨道未被覆盖
    # 红线：错配条目不得用于跟踪
    assert t.select_satellite("NOAA 15") is False
    assert t.select_satellite("25338") is False

