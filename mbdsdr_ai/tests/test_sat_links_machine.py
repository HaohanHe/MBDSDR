# SPDX-License-Identifier: MIT
"""W92 卫星发射机机器数据源：拉取/缓存/离线回退/不覆盖人工值。

全部用注入的假 HTTP 与临时缓存目录，无网络也能跑；真正的联网拉取只在
对照报告里做一次，并保留原始快照。
"""
import json
import logging
import os
import time
from pathlib import Path

import pytest

from mbdsdr_ai import sat_links as SL
from mbdsdr_ai import sat_links_fetch as SF

_log = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("MBDSDR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    SF.clear_cache_memo()
    yield
    SF.clear_cache_memo()


def tx(uuid, low, high=None, mode="APT", baud=None,
       status="active", service="Unknown", **extra):
    item = {"uuid": uuid, "downlink_low": low, "downlink_high": high,
            "mode": mode, "baud": baud, "status": status,
            "service": service, "sat_id": "TEST-SAT",
            "updated": "2026-01-01T00:00:00Z", "description": mode}
    item.update(extra)
    return item


def opener_map(mapping):
    def _open(url, timeout_s, deadline_s):
        for norad, body in mapping.items():
            if f"norad_cat_id={norad}" in url:
                if isinstance(body, BaseException):
                    raise body
                return body if isinstance(body, (str, bytes)) else json.dumps(body)
        raise AssertionError(f"未预期的 URL：{url}")

    return _open


def target(norad, key="noaa_15"):
    return [{"norad_cat_id": norad, "key": key}]


def cache_file():
    return SF.cache_path()


def _manual_table():
    path = Path(SL.__file__).resolve().parent / "data" / "sat_links.json"
    return json.loads(path.read_text(encoding="utf-8"))


def manual_names():
    table = _manual_table()
    return sorted(name for name in table if not name.startswith("_"))


def manual_names_with_norad():
    """可作为 SatNOGS 拉取目标的人工星：必须声明有效 NORAD 编号。"""
    table = _manual_table()
    return sorted(
        name for name, entry in table.items()
        if not name.startswith("_")
        and isinstance(entry.get("norad_cat_id"), int)
        and entry["norad_cat_id"] > 0
    )


def read_cache():
    with open(cache_file(), "r", encoding="utf-8") as fh:
        return json.load(fh)


# ------------------------------------------------------------- 人工目录兜底
def test_no_cache_keeps_manual_catalog_intact():
    assert not os.path.exists(cache_file())
    assert SL.machine_status_text() == \
        "SatNOGS 发射机库：未取到（无本地缓存），沿用人工目录"
    assert SL.list_link_sats() == manual_names()
    entry = SL.load_sat_link("noaa_15")
    assert entry["links"][0]["freq_hz"] == 137620000.0
    assert entry["links"][0]["mode"] == "apt"
    assert entry["_machine"]["state"] == "absent"
    assert SL.machine_entry_text(entry) == "未取到（无机器缓存）"
    hits = SL.identify_by_freq(137.1e6, tolerance_hz=3000.0)
    assert {"noaa_19", "meteor_m_n2"} <= {h["_link_name"] for h in hits}


def test_machine_targets_cover_all_manual_sats():
    """机器目标 = 声明了 NORAD 的人工星；缺 NORAD 的星不得冒充目标。

    2026-12 云端新增的静安梦想星暂无 NORAD（公开资料未给），因此它只能按
    人工目录使用，不能被列入 SatNOGS 拉取目标。
    """
    targets = SL.machine_targets()
    assert [t["key"] for t in targets] == manual_names_with_norad()
    for t in targets:
        assert isinstance(t["norad_cat_id"], int) and t["norad_cat_id"] > 0
    missing = set(manual_names()) - set(manual_names_with_norad())
    assert "jingan_dream_star" in missing
    assert missing.isdisjoint(t["key"] for t in targets)


# --------------------------------------------------------------- 拉取与合并
def test_refresh_writes_cache_and_merges_optional_fields():
    body = [tx("u-apt", 137620000, 137620000, "APT", None,
               "inactive", "Earth Observation")]
    res = SF.refresh(target(25338), opener=opener_map({25338: body}))
    assert res["state"] == "ok" and res["written"] is True
    assert os.path.exists(cache_file())

    payload = read_cache()
    assert payload["_schema"] == SF.CACHE_SCHEMA
    assert payload["satellites"]["25338"]["state"] == "ok"

    entry = SL.load_sat_link("noaa_15")
    link = entry["links"][0]
    # 人工值一字节不动
    assert link["freq_hz"] == 137620000.0
    assert link["mode"] == "apt"
    assert link["note"].startswith("APT 模拟图像下传")
    # 机器字段作为可选增量
    assert link["low_hz"] == 137620000.0
    assert link["high_hz"] == 137620000.0
    assert link["status"] == "inactive"
    assert link["service"] == "Earth Observation"
    assert link["source"] == "satnogs"
    assert entry["_machine"]["matched_links"] == 1
    assert "SatNOGS" in SL.machine_entry_text(entry)
    assert SL.machine_status_text().startswith("SatNOGS 发射机库：机器缓存")


def test_machine_never_overwrites_manual_freq_and_records_conflict():
    body = [tx("u-drift", 137621000, 137621000)]
    SF.refresh(target(25338), opener=opener_map({25338: body}))
    entry = SL.load_sat_link("noaa_15")
    link = entry["links"][0]
    assert link["freq_hz"] == 137620000.0          # 人工值优先
    assert link["low_hz"] == 137621000.0           # 机器值只进可选字段
    conflicts = entry["_machine"]["conflicts"]
    assert len(conflicts) == 1
    assert conflicts[0]["delta_hz"] == 1000.0


def test_identify_uses_machine_bandwidth_on_catalog_link():
    # 无缓存时 145.9385 超出 145.935±1000 的容差 → 不命中
    assert SL.identify_by_freq(145.9385e6, tolerance_hz=1000.0) == []
    # 机器库把这条人工信标标成一段区间（模拟转发器带宽）
    body = [tx("u-beacon", 145930000, 145940000, "BPSK", 1200)]
    SF.refresh(target(39444, "funcube_1"), opener=opener_map({39444: body}))

    # 有机器区间后按 [145.930, 145.940] 判定 → 命中且标 satnogs
    hits = SL.identify_by_freq(145.9385e6, tolerance_hz=1000.0)
    assert len(hits) == 1
    assert hits[0]["_link_name"] == "funcube_1"
    assert hits[0]["_matched_source"] == "satnogs"
    assert hits[0]["_matched_link"]["low_hz"] == 145930000.0
    assert hits[0]["_matched_link"]["high_hz"] == 145940000.0
    # 人工频点本身未变
    assert hits[0]["_matched_link"]["freq_hz"] == 145935000.0


def test_machine_only_links_exposed_but_not_injected_into_identify():
    body = [
        tx("u-beacon", 145935000, 145935000, "BPSK", 1200),
        tx("u-linear", 145950000, 145970000, "LSB", None),
    ]
    SF.refresh(target(39444, "funcube_1"), opener=opener_map({39444: body}))

    only = SL.machine_only_links("funcube_1")
    assert len(only) == 1
    assert only[0]["low_hz"] == 145950000.0
    assert only[0]["high_hz"] == 145970000.0
    assert only[0]["uuid"] == "u-linear"
    # 不自动注入 identify，避免机器库独有条目变成频谱反查噪音
    assert SL.identify_by_freq(145.965e6, tolerance_hz=1000.0) == []


def test_same_freq_prefers_matching_mode_over_active_status():
    # NOAA-18 同频两条：FSK「IQ Recording」active，APT「Downlink」inactive。
    # 人工 link 是 apt，必须配 APT 那条，不能因为 active 配成 FSK。
    body = [
        tx("u-iq", 137912500, 137912500, "FSK", 400, "active"),
        tx("u-apt", 137912500, 137912500, "APT", None, "inactive"),
    ]
    SF.refresh(target(28654, "noaa_18"), opener=opener_map({28654: body}))
    link = SL.load_sat_link("noaa_18")["links"][0]
    assert link["machine"]["uuid"] == "u-apt"
    assert link["machine"]["mode"] == "APT"
    assert link["status"] == "inactive"
    assert link["freq_hz"] == 137912500.0


# ----------------------------------------------------------- 失败与诚实回退
def test_offline_never_contacts_network_and_keeps_manual():
    os.environ["MBDSDR_OFFLINE"] = "1"

    def _boom(*_a, **_k):
        raise AssertionError("离线模式不应发起网络请求")

    res = SL.refresh_machine_links(opener=_boom)
    assert res["state"] == "offline"
    assert res["written"] is False
    assert not os.path.exists(cache_file())
    assert "离线模式" in SL.machine_status_text()
    assert SL.load_sat_link("noaa_18")["links"][0]["freq_hz"] == 137912500.0


def test_all_failures_keep_old_cache_untouched():
    good = [tx("u-apt", 137620000, 137620000)]
    assert SF.refresh(target(25338),
                      opener=opener_map({25338: good}))["written"]
    before = read_cache()

    from urllib.error import HTTPError
    failed = SF.refresh(
        target(25338),
        opener=opener_map({25338: HTTPError("u", 503, "boom", {}, None)}))
    assert failed["state"] == "failed"
    assert failed["written"] is False
    assert failed["failures"]["25338"]["kind"] == "http_5xx"
    assert read_cache() == before                  # 旧缓存原样保留
    entry = SL.load_sat_link("noaa_15")
    assert entry["links"][0]["freq_hz"] == 137620000.0
    assert entry["_machine"]["transmitter_count"] == 1


def test_partial_failure_keeps_refreshed_and_old_sats():
    two = target(25338) + target(28654, "noaa_18")
    assert SF.refresh(two, opener=opener_map({
        25338: [tx("u1", 137620000)],
        28654: [tx("u2", 137912500)]}))["written"]
    from urllib.error import HTTPError
    res = SF.refresh(two, opener=opener_map({
        25338: [tx("u1b", 137620000, status="active")],
        28654: HTTPError("u", 500, "boom", {}, None),
    }))
    assert res["state"] == "partial"
    data = read_cache()
    assert data["satellites"]["25338"]["transmitters"][0]["uuid"] == "u1b"
    assert data["satellites"]["28654"]["transmitters"][0]["uuid"] == "u2"
    assert data["satellites"]["28654"]["last_refresh_failure"]["kind"] == "http_5xx"


def test_invalid_cache_schema_is_reported_and_does_not_break_catalog():
    os.makedirs(os.path.dirname(cache_file()), exist_ok=True)
    with open(cache_file(), "w", encoding="utf-8") as fh:
        json.dump({"_schema": "someone-elses-schema", "satellites": {}}, fh)
    SF.clear_cache_memo()

    payload, state = SF.load_cache()
    assert payload is None and state["state"] == "invalid"
    text = SL.machine_status_text()
    assert "缓存结构不符" in text and "沿用人工目录" in text
    entry = SL.load_sat_link("iss_zarya")
    assert len(entry["links"]) == 3  # nfm / packet / sstv(活动期间)


def test_schema_mismatch_response_is_honest_and_keeps_manual():
    res = SF.refresh(
        target(25338),
        opener=opener_map({25338: {"results": [tx("u", 137620000)]}}))
    assert res["state"] == "failed"
    assert res["failures"]["25338"]["kind"] == "schema_mismatch"
    assert not os.path.exists(cache_file())
    assert "未取到" in SL.machine_status_text()


def test_parse_failure_and_empty_transmitter_list_are_distinguished():
    res = SF.refresh(
        target(25338) + target(28654, "noaa_18"),
        opener=opener_map({25338: "not-json{", 28654: []}))
    assert res["failures"]["25338"]["kind"] == "parse_failure"
    assert res["satellites"]["28654"]["state"] == "empty"
    assert res["written"] is True
    assert "该星无发射机记录" in SL.machine_entry_text(
        SL.load_sat_link("noaa_18"))


# ------------------------------------------------ 真实快照对照（可离线复跑）
SNAPSHOT = (Path(__file__).resolve().parents[2]
            / "docs/evidence/satnogs-transmitters-20261112.json")


def _snapshot_payload():
    snap = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    payload = {"_schema": SF.CACHE_SCHEMA, "fetched_at": 0,
               "fetched_at_utc": snap["fetched_at_utc"],
               "satellites": {}, "failures": {}}
    for nid, rec in snap["satellites"].items():
        payload["satellites"][nid] = {
            "norad_cat_id": int(nid), "key": rec["key"], "state": "ok",
            "fetched_at": 0, "fetched_at_utc": snap["fetched_at_utc"],
            "transmitters": rec["response"],
        }
    return snap, payload


def test_snapshot_crosscheck_matches_report_numbers():
    """2026-11-12T10:58:24Z 快照：10/10 人工链路精确命中，0 冲突，73 条机器独有。"""
    snap, payload = _snapshot_payload()
    assert snap["fetched_at_utc"] == "2026-11-12T10:58:24Z"
    assert sum(len(r["response"]) for r in snap["satellites"].values()) == 83

    expected = {
        "noaa_15": [(137620000, 137620000, "inactive", "APT")],
        "noaa_18": [(137912500, 137912500, "inactive", "APT")],
        "noaa_19": [(137100000, 137100000, "inactive", "APT")],
        "meteor_m_n2": [(137100000, 137100000, "active", "LRPT")],
        "iss_zarya": [(145800000, None, "active", "FM"),
                      (145825000, None, "active", "AFSK"),
                      (145800000, 145800000, "active", "SSTV")],
        "funcube_1": [(145935000, 145935000, "active", "BPSK")],
        "ao91_fox1b": [(145960000, None, "active", "FM")],
        "so_50": [(436795000, None, "active", "FM")],
    }
    only_counts = {"ao91_fox1b": 1, "funcube_1": 2, "iss_zarya": 47,
                   "meteor_m_n2": 2, "noaa_15": 6, "noaa_18": 7,
                   "noaa_19": 7, "so_50": 1}
    links = 0
    machine_only = 0
    for name, rows in expected.items():
        merged = SF.merge_entry(SL.load_sat_link(name), payload=payload, now=0)
        got = [(link["low_hz"], link["high_hz"], link["status"],
                link["machine"]["mode"]) for link in merged["links"]]
        assert got == rows, f"{name}: {got}"
        assert merged["_machine"]["conflicts"] == []
        links += len(rows)
        machine_only += len(merged["_machine"]["machine_only"])
        assert len(merged["_machine"]["machine_only"]) == only_counts[name]
    assert links == 10
    assert machine_only == 73


# --------------------------------------------------- 首次使用时的自动刷新闸
def test_ensure_machine_refresh_offline_never_starts(monkeypatch):
    monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    monkeypatch.setattr(SL, "_AUTO_REFRESH_DONE", False)
    called = []
    monkeypatch.setattr(SL, "start_machine_refresh",
                        lambda path=None: called.append(path))
    assert SL.ensure_machine_refresh() is False
    assert called == []
    # 每进程只判定一次，不因反复选中而反复检查
    assert SL.ensure_machine_refresh() is False


def test_ensure_machine_refresh_skips_fresh_cache(monkeypatch):
    SF.refresh(target(25338), opener=opener_map({25338: [tx("u", 137620000)]}))
    monkeypatch.setattr(SL, "_AUTO_REFRESH_DONE", False)
    called = []
    monkeypatch.setattr(SL, "start_machine_refresh",
                        lambda path=None: called.append(path))
    assert SL.ensure_machine_refresh() is False
    assert called == []


def test_ensure_machine_refresh_starts_once_when_cache_missing(monkeypatch):
    # 默认离线优先：自动补刷必须显式允许联网才起线程。
    monkeypatch.setenv("MBDSDR_ALLOW_NETWORK", "1")
    monkeypatch.setattr(SL, "_AUTO_REFRESH_DONE", False)
    called = []
    monkeypatch.setattr(SL, "start_machine_refresh",
                        lambda path=None: called.append(path))
    assert SL.ensure_machine_refresh() is True
    assert len(called) == 1
    # 第二次选中不再起线程
    assert SL.ensure_machine_refresh() is False
    assert len(called) == 1


def test_ensure_machine_refresh_without_explicit_permission_never_starts(
        monkeypatch):
    """未设 MBDSDR_OFFLINE 但也没显式允许联网：不得偷偷拉 SatNOGS。"""
    monkeypatch.delenv("MBDSDR_ALLOW_NETWORK", raising=False)
    monkeypatch.setattr(SL, "_AUTO_REFRESH_DONE", False)
    called = []
    monkeypatch.setattr(SL, "start_machine_refresh",
                        lambda path=None: called.append(path))
    assert SL.ensure_machine_refresh() is False
    assert called == []


# --------------------------------------------------------------- 后台不阻塞
def test_background_refresh_returns_immediately_and_is_daemon():
    def _slow(url, timeout_s, deadline_s):
        time.sleep(0.4)
        return json.dumps([tx("u", 137620000)])

    t0 = time.monotonic()
    thread = SF.start_background_refresh(
        [{"norad_cat_id": 25338, "key": "noaa_15"}], opener=_slow)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.2, f"后台刷新阻塞了调用方 {elapsed:.3f}s"
    assert thread is not None and thread.daemon
    assert SF.refresh_in_progress() is True
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    assert SF.last_refresh_result()["state"] == "ok"
    assert SL.machine_status_text().startswith("SatNOGS 发射机库：机器缓存")


# ------------------------------------------------- 降级实测回归（写失败/坏 JSON）
def test_write_failure_is_reported_not_hidden(monkeypatch):
    """写盘失败必须报 write_failed，不许 state=ok 只留 written=False。"""
    monkeypatch.setattr(SF, "_write_cache",
                        lambda payload, path: (False, "PermissionError: 拒绝访问"))
    res = SF.refresh(target(25338),
                     opener=opener_map({25338: [tx("u", 137620000)]}))
    assert res["state"] == "write_failed"
    assert res["written"] is False
    assert "拒绝访问" in res["detail"]
    # 人工目录照常可用，不因写失败变空
    assert SL.list_link_sats() == manual_names()
    assert SL.load_sat_link("noaa_15")["links"][0]["freq_hz"] == 137620000.0


def test_lock_open_permission_error_is_retried(monkeypatch, tmp_path):
    """锁文件 open 瞬时 PermissionError 要退避重试，不能一次失败就判死。"""
    import builtins

    base = str(tmp_path / "retry.json")
    lock_path = f"{base}.lock"
    real_open = builtins.open
    attempts = {"n": 0}

    def flaky(path, *args, **kwargs):
        if str(path) == lock_path:
            attempts["n"] += 1
            if attempts["n"] <= 3:
                raise PermissionError(13, "denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky)
    lock = SF._CacheLock(base, deadline_s=0.2)
    assert lock.acquire() is True
    try:
        assert attempts["n"] == 4          # 3 次失败后第 4 次真的打开
        assert lock.last_error == ""
        assert os.path.exists(lock_path)
        assert not os.path.exists(cache_file())   # 只有锁文件，没写缓存
    finally:
        lock.release()


def test_lock_unavailable_makes_refresh_fail_closed(monkeypatch):
    """锁彻底不可用时绝不无锁直写：不写盘，旧缓存字节不变。"""
    import builtins

    assert SF.refresh(target(25338),
                      opener=opener_map({25338: [tx("u-old", 137620000)]}))[
        "written"]
    cache = cache_file()
    lock_path = f"{cache}.lock"
    before = Path(cache).read_bytes()
    SF.clear_cache_memo()

    real_open = builtins.open

    def denied(path, *args, **kwargs):
        if str(path) == lock_path:
            raise PermissionError(13, "denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", denied)
    res = SF.refresh(target(28654, "noaa_18"),
                     opener=opener_map({28654: [tx("u-new", 137912500)]}),
                     lock_deadline_s=0.2)
    assert res["written"] is False
    assert res["lock_acquired"] is False
    assert res["state"] == "write_failed"
    assert "缓存锁" in res["detail"]
    assert "PermissionError" in res["detail"]
    assert Path(cache).read_bytes() == before       # 旧缓存一字节不动
    data = read_cache()
    assert list(data["satellites"]) == ["25338"]    # 预置的星还在
    assert "28654" not in data["satellites"]


def test_bad_json_says_unavailable_not_schema_mismatch():
    os.makedirs(os.path.dirname(cache_file()), exist_ok=True)
    with open(cache_file(), "w", encoding="utf-8") as fh:
        fh.write("{ this is not json")
    SF.clear_cache_memo()

    text = SL.machine_status_text()
    assert "缓存不可用" in text
    assert "缓存结构不符" not in text
    assert "沿用人工目录" in text
    assert SL.list_link_sats() == manual_names()


def test_transient_read_error_recovers_and_is_not_memoized(monkeypatch):
    """读盘共享冲突重试；仍失败不写 memo，下一次调用能恢复。"""
    import builtins

    assert SF.refresh(
        target(25338),
        opener=opener_map({25338: [tx("u", 137620000)]}))["written"]
    SF.clear_cache_memo()
    real_open = builtins.open
    name = os.path.basename(SF.CACHE_FILENAME)

    def denied(path, *args, **kwargs):
        if os.path.basename(str(path)) == name:
            raise PermissionError(13, "denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", denied)
    payload, state = SF.load_cache()
    assert payload is None and state["state"] == "invalid"
    assert "缓存不可用" in SF.status_text(state)

    # 只还原 open，不 undo（undo 会连本用例的缓存目录环境一起撤掉）
    monkeypatch.setattr(builtins, "open", real_open)
    payload2, state2 = SF.load_cache()
    assert payload2 is not None and state2["state"] == "ok"


# --------------------------------------------- 并发回归（旧实现做反证）
# 进程内函数，供 spawn 子进程导入；两边都用同一份磁盘缓存。
def _race_legacy(cache_dir, norad, barrier, q):
    """修复前的实现副本：无锁，先读旧缓存，再直写；读改写留交叉窗口。"""
    os.environ["MBDSDR_CACHE_DIR"] = cache_dir
    try:
        from mbdsdr_ai import sat_links_fetch as SF
        old, _ = SF.load_cache()
        sats = dict(((old or {}).get("satellites")) or {})
        barrier.wait(timeout=30)        # 两进程都读完旧缓存后才继续
        sats[str(norad)] = {
            "norad_cat_id": norad, "fetched_at": time.time(),
            "transmitters": [tx(f"legacy-{norad}", 137620000)]}
        payload = {"_schema": SF.CACHE_SCHEMA, "_source": "legacy",
                   "_source_url": "", "fetched_at": time.time(),
                   "fetched_at_utc": "", "satellites": sats, "failures": {}}
        path = SF.cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.legacy.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)           # 旧实现：无锁直写
        q.put((norad, "ok", True))
    except BaseException as e:          # noqa: BLE001 - 子进程需回报
        _log.debug("legacy 无锁写入子进程失败，回报主进程: %s", e)
        q.put((norad, "EXC", f"{type(e).__name__}: {e}"))


def _race_fixed(cache_dir, norad, barrier, q):
    os.environ["MBDSDR_CACHE_DIR"] = cache_dir
    try:
        from mbdsdr_ai import sat_links_fetch as SF

        def opener(url, timeout_s, deadline_s):
            barrier.wait(timeout=30)    # 旧缓存读完、网络返回处对齐
            return json.dumps([tx(f"fixed-{norad}", 137620000)])

        res = SF.refresh([{"norad_cat_id": norad, "key": f"k{norad}"}],
                         opener=opener)
        q.put((norad, res["state"], res["written"]))
    except BaseException as e:          # noqa: BLE001
        _log.debug("fixed 刷新子进程失败，回报主进程: %s", e)
        q.put((norad, "EXC", f"{type(e).__name__}: {e}"))


def _run_race(cache_dir, worker):
    import multiprocessing as mp
    import queue as _queue
    ctx = mp.get_context("spawn")
    barrier, q = ctx.Barrier(2), ctx.Queue()
    procs = [ctx.Process(target=worker,
                         args=(str(cache_dir), n, barrier, q))
             for n in (25338, 33591)]
    for p in procs:
        p.start()
    outs = []
    try:
        for _ in procs:
            outs.append(q.get(timeout=90))
    except _queue.Empty:
        # 不留下没人 join 的子进程：先报退出码/存活状态，再终止。
        states = [(p.pid, p.exitcode, p.is_alive()) for p in procs]
        for p in procs:
            if p.is_alive():
                p.terminate()
        for p in procs:
            p.join(timeout=10)
        raise AssertionError(f"竞态子进程 90 s 未回报：{states}") from None
    for p in procs:
        p.join(timeout=90)
    path = Path(cache_dir) / SF.CACHE_FILENAME
    sats = sorted((json.loads(path.read_text(encoding="utf-8"))
                   .get("satellites") or {})) if path.exists() else []
    return outs, sats


def test_concurrent_refresh_keeps_both_stars(tmp_path):
    """修复版：两进程交叉刷新不同星，锁内重读合并，谁都不丢。"""
    outs, sats = _run_race(tmp_path / "race_fixed", _race_fixed)
    assert [o[2] for o in outs] == [True, True], outs
    assert sats == ["25338", "33591"], (sats, outs)


def test_legacy_unlocked_write_loses_a_star(tmp_path):
    """反证：把无锁旧实现放同一场景，必须复现丢星或写失败。

    这条测试在旧实现上是「绿」（证明缺陷真实存在），修复版若被回退成
    无锁直写，则 `test_concurrent_refresh_keeps_both_stars` 会红。
    """
    outs, sats = _run_race(tmp_path / "race_legacy", _race_legacy)
    assert sats != ["25338", "33591"], (sats, outs)
    assert len(sats) == 1, (sats, outs)          # 后写者覆盖前者
    assert any(o[1] == "ok" for o in outs), outs  # 至少一方真写成功
