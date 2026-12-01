"""`/passes` 大时间窗性能护栏：缓存命中、时间分页/截断、参数隔离。

回归背景：24 h 全窗一次返回 340 次过境 ≈ 3.2 MB、实测 54 s，超过头显 6 s
HTTP 超时。这里的用例锁住三条承诺：

a) 同一参数在 TTL 内命中缓存，不重复计算（计数 + 真实耗时两种证据）；
b) 大量过境时按时间分页并给 ``next`` 游标，单页耗时 < 6 s，响应体有上限；
c) 时间窗/仰角/游标/TLE 内容任一变化都不会误命中旧缓存。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from mbdsdr_ai import device_gateway as dg
from mbdsdr_ai.device_gateway import (
    DeviceGateway,
    PairingRegistry,
    PassesQueryError,
    _compute_passes_payload,
    build_tle_passes_provider,
)
from mbdsdr_ai.sat_passes import PassesPageConfig

REPO = Path(__file__).resolve().parents[1]
IRIDIUM_TLE = REPO / "tests" / "fixtures" / "iridium107" / "tle.txt"
ISS_TLE = REPO / "docs" / "hw-acceptance" / "evidence" / "20261114T022835Z" / "tle.txt"
START = 1_796_000_000.0          # 固定 Unix 时刻，测试不依赖墙钟

pytestmark = pytest.mark.skipif(
    not IRIDIUM_TLE.exists(), reason="缺少多星 TLE 固件")


# ---------------------------------------------------------------- 工具

def _registry() -> PairingRegistry:
    tokens = iter(["tok-lens-1", "tok-lens-2", "tok-lens-3"])
    return PairingRegistry(code_factory=lambda: "123456",
                           token_factory=lambda: next(tokens))


def _pair(gw: DeviceGateway) -> str:
    status, raw, _ = gw.dispatch(
        "POST", "/pair",
        json.dumps({"code": "123456", "device_name": "测试机",
                    "role": "lens"}).encode())
    assert status == 200
    return json.loads(raw)["token"]


def _get(gw: DeviceGateway, path: str, token: str):
    status, raw, _ = gw.dispatch(
        "GET", path, b"", {"Authorization": f"Bearer {token}"})
    return status, json.loads(raw)


def _fake_compute(calls: list):
    def _fake(*_args, **_kwargs):
        calls.append(1)
        return {"schema": "mbdsdr.sat-passes/1", "count": 0, "passes": []}
    return _fake


# ---------------------------------------------------------------- a) 缓存

def test_cache_hit_skips_recompute_and_expires(tmp_path, monkeypatch):
    tle = tmp_path / "tle.txt"
    tle.write_text(ISS_TLE.read_text(encoding="utf-8"), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(dg, "_compute_passes_payload", _fake_compute(calls))

    now = [1000.0]
    cfg = PassesPageConfig(cache_ttl_s=45.0, start_bucket_s=30.0)
    provider = build_tle_passes_provider(
        str(tle), lat=40.0, lon=-100.0, config=cfg,
        clock=lambda: now[0], now_unix=lambda: 1000.0)

    first = provider()
    assert first["cached"] is False
    assert len(calls) == 1

    second = provider()
    assert second["cached"] is True
    assert len(calls) == 1, "命中缓存后不得重复计算"

    # 仍在 TTL 内：继续命中。
    now[0] += cfg.cache_ttl_s - 1.0
    assert provider()["cached"] is True
    assert len(calls) == 1

    # 过期后重算。
    now[0] += 2.0
    expired = provider()
    assert expired["cached"] is False
    assert len(calls) == 2

    assert provider.cache.hits >= 2
    assert provider.cache.misses == 2


def test_cache_hit_is_much_faster_than_miss():
    cfg = PassesPageConfig(page_hours=1.0, cache_ttl_s=45.0)
    provider = build_tle_passes_provider(
        str(IRIDIUM_TLE), lat=40.0, lon=-100.0, config=cfg,
        now_unix=lambda: START)

    params = {"start_unix": str(START), "hours": "6"}
    t0 = time.perf_counter()
    miss = provider(params)
    miss_s = time.perf_counter() - t0
    t1 = time.perf_counter()
    hit = provider(params)
    hit_s = time.perf_counter() - t1

    assert miss["cached"] is False and hit["cached"] is True
    assert miss["count"] == hit["count"]
    assert hit_s < max(0.05, miss_s * 0.5), (
        f"缓存命中应显著更快：miss={miss_s:.3f}s hit={hit_s:.3f}s")


# ---------------------------------------------------------------- b) 分页

def test_large_window_is_time_paged_and_bounded():
    t0 = time.perf_counter()
    page = _compute_passes_payload(
        str(IRIDIUM_TLE), lat=40.0, lon=-100.0, alt_m=0.0,
        hours_v=6.0, min_alt_v=10.0, max_sats=None,
        start_unix=START, page_hours=1.0, max_items=120,
        max_track_points=160, budget_s=4.5)
    elapsed = time.perf_counter() - t0

    assert elapsed < 6.0, f"单页必须 < 6 s，实测 {elapsed:.2f}s"
    assert page["truncated"] is True
    assert page["window_hours"] == 1.0
    assert page["window_start_unix"] == START
    assert page["next"] is not None
    assert page["next"]["start_unix"] == pytest.approx(START + 3600.0 + 1.0)
    # 游标 hours = 到原 6 h 窗口末尾的剩余量（不是单页 1 h）。
    assert page["next"]["hours"] == pytest.approx(5.0, abs=0.01)

    # 本页每条过境的 AOS 都落在本页时间窗内。
    assert page["count"] == len(page["passes"]) >= 1
    rises = [p["rise_unix"] for p in page["passes"]]
    assert rises == sorted(rises)
    assert all(START <= r <= START + 3600.0 for r in rises)

    # 按 next 翻页：起点对齐、无时间重叠。
    nxt = page["next"]
    page2 = _compute_passes_payload(
        str(IRIDIUM_TLE), lat=40.0, lon=-100.0, alt_m=0.0,
        hours_v=nxt["hours"], min_alt_v=nxt["min_alt_deg"], max_sats=None,
        start_unix=nxt["start_unix"], page_hours=1.0, max_items=120,
        max_track_points=160, budget_s=4.5, include_in_progress=False)
    assert page2["window_start_unix"] == nxt["start_unix"]
    assert page2["count"] >= 1
    assert min(p["rise_unix"] for p in page2["passes"]) >= nxt["start_unix"]
    assert max(rises) <= min(p["rise_unix"] for p in page2["passes"])


def test_max_items_and_track_point_caps():
    cfg = PassesPageConfig(page_hours=24.0, max_items=3,
                           max_track_points=12, compute_budget_s=30.0)
    provider = build_tle_passes_provider(
        str(IRIDIUM_TLE), lat=40.0, lon=-100.0, config=cfg,
        now_unix=lambda: START)

    data = provider({"start_unix": str(START), "hours": "24"})
    assert data["count"] == 3
    assert data["truncated"] is True
    assert data["next"] is not None
    # 下一页游标不早于本页最后一条过境，保证不漏。
    assert data["next"]["start_unix"] >= data["passes"][-1]["rise_unix"]
    for row in data["passes"]:
        assert 2 <= len(row["track"]) <= cfg.max_track_points


# ---------------------------------------------------------------- c) 参数隔离

def test_parameter_or_tle_change_never_reuses_stale_cache(tmp_path, monkeypatch):
    tle = tmp_path / "tle.txt"
    tle.write_text(ISS_TLE.read_text(encoding="utf-8"), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(dg, "_compute_passes_payload", _fake_compute(calls))

    provider = build_tle_passes_provider(
        str(tle), lat=40.0, lon=-100.0,
        config=PassesPageConfig(cache_ttl_s=600.0),
        clock=lambda: 1000.0, now_unix=lambda: 1000.0)

    provider({"hours": "3"})                 # 1 次计算
    provider({"hours": "4"})                 # 2
    provider({"min_alt": "15"})              # 3（hours 回构造默认）
    provider({"start_unix": str(START)})     # 4
    provider({"start_unix": str(START + 60)})  # 5
    assert len(calls) == 5, "参数变化必须各算各的，不能误命中"

    # 完全相同的一组参数才命中。
    assert provider({"start_unix": str(START)})["cached"] is True
    assert len(calls) == 5

    # TLE 内容/mtime 变化 → 旧键失效。
    time.sleep(0.002)
    tle.write_text(
        ISS_TLE.read_text(encoding="utf-8") + "\n# 变更\n", encoding="utf-8")
    provider({"start_unix": str(START)})
    assert len(calls) == 6


def test_station_change_does_not_hit_cached_coordinates(tmp_path, monkeypatch):
    tle = tmp_path / "tle.txt"
    tle.write_text(ISS_TLE.read_text(encoding="utf-8"), encoding="utf-8")
    calls: list = []
    monkeypatch.setattr(dg, "_compute_passes_payload", _fake_compute(calls))

    from mbdsdr_ai.device_gateway import build_station_passes_provider
    station = {"value": (40.0, -100.0, 0.0)}
    provider = build_station_passes_provider(
        str(tle), lambda: station["value"],
        config=PassesPageConfig(cache_ttl_s=600.0),
        clock=lambda: 1000.0, now_unix=lambda: 1000.0)

    provider()
    provider()
    assert len(calls) == 1
    station["value"] = (41.5, -99.0, 120.0)
    provider()
    assert len(calls) == 2, "换站后必须重算，不能拿旧坐标的缓存"


# ---------------------------------------------------------------- HTTP 接口

def test_http_passes_query_pagination_and_cache():
    cfg = PassesPageConfig(page_hours=1.0, cache_ttl_s=45.0)
    gw = DeviceGateway(
        registry=_registry(),
        passes_provider=build_tle_passes_provider(
            str(IRIDIUM_TLE), lat=40.0, lon=-100.0, config=cfg,
            now_unix=lambda: START))
    token = _pair(gw)

    path = f"/passes?start_unix={START}&hours=6&min_alt=10"
    t0 = time.perf_counter()
    status, first = _get(gw, path, token)
    miss_s = time.perf_counter() - t0
    assert status == 200
    assert first["truncated"] is True
    assert first["next"]["start_unix"] > START
    assert first["window_hours"] == 1.0
    assert first["cached"] is False

    t1 = time.perf_counter()
    status, second = _get(gw, path, token)
    hit_s = time.perf_counter() - t1
    assert status == 200 and second["cached"] is True
    assert hit_s < max(0.05, miss_s * 0.5)

    # 下一页参数可直接回灌。
    nxt = first["next"]
    status, page2 = _get(
        gw, f"/passes?start_unix={nxt['start_unix']}"
            f"&hours={nxt['hours']}&min_alt={nxt['min_alt_deg']}", token)
    assert status == 200
    assert page2["window_start_unix"] == nxt["start_unix"]


@pytest.mark.parametrize("query", ["hours=0", "hours=abc", "min_alt=90",
                                   "min_alt=nan"])
def test_http_passes_rejects_bad_query(query):
    gw = DeviceGateway(
        registry=_registry(),
        passes_provider=build_tle_passes_provider(
            str(IRIDIUM_TLE), lat=40.0, lon=-100.0,
            config=PassesPageConfig(page_hours=1.0),
            now_unix=lambda: START))
    token = _pair(gw)
    status, data = _get(gw, f"/passes?{query}", token)
    assert status == 400
    assert data["error"] == "bad_passes_args"


def test_http_query_params_do_not_break_legacy_noarg_provider():
    gw = DeviceGateway(
        registry=_registry(),
        passes_provider=lambda: {"schema": "mbdsdr.sat-passes/1",
                                 "count": 0, "passes": []})
    token = _pair(gw)
    status, data = _get(gw, "/passes?hours=3", token)
    assert status == 200
    assert data["count"] == 0


def test_passes_query_error_is_value_error_subclass():
    # 网关把查询参数错误映射为 400；服务端数据错误仍是 500。
    assert issubclass(PassesQueryError, ValueError)
