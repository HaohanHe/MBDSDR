# SPDX-License-Identifier: MIT
"""卫星链路目录（sat_links v1）钉扎层。

红线（与 sat_profile 同一套「算法进工具、皮进配置」纪律）：
  * sat_links.json 里的下行频点（≥1e7）不得出现在任何 Python 源码——
    grep 级防回归，命中即红；
  * 每条带 source 可追溯；只含 downlink（上行走 arm_manual，永不入表）；
  * 未知星名/负容差诚实报错；无命中如实空态，不猜。
"""
import json
from pathlib import Path

import pytest

from mbdsdr_ai import sat_links as SL

PKG_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = PKG_DIR / "data"


def _link_literals() -> set:
    """sat_links.json 里的下行频点（字符串形），用于源码扫描。"""
    table = json.loads((DATA_DIR / "sat_links.json").read_text("utf-8"))
    lits: set = set()
    for name, entry in table.items():
        if name.startswith("_"):
            continue
        for link in entry.get("links", []):
            values = [link.get("freq_hz")]
            values.extend(link.get("freq_range_hz") or [])
            for v in values:
                if isinstance(v, (int, float)) and abs(v) >= 1e7:
                    lits.add(repr(v))
                    lits.add(repr(int(v)))
    return lits


def test_no_link_literals_in_python_source():
    """下行频点只存在于配置 JSON，源码 grep 级零命中。"""
    lits = _link_literals()
    assert lits, "链路表里应至少有一个频点"
    hits = []
    for py in sorted(PKG_DIR.glob("*.py")):
        src = py.read_text(encoding="utf-8")
        for lit in lits:
            if lit in src:
                hits.append(f"{py.name}: {lit}")
    assert not hits, (
        "卫星下行频点泄漏进源码（应只存在于 data/sat_links.json）：\n  "
        + "\n  ".join(hits))


def test_every_entry_has_source_norad_and_downlink():
    table = json.loads((DATA_DIR / "sat_links.json").read_text("utf-8"))
    for name, entry in table.items():
        if name.startswith("_"):
            continue
        assert entry.get("source"), f"{name} 缺 source"
        assert entry.get("norad_name"), f"{name} 缺 norad_name"
        assert entry.get("culture"), f"{name} 缺 culture 星性注记"
        links = entry.get("links", [])
        assert links, f"{name} 至少一条链路"
        for link in links:
            assert link.get("direction") == "downlink", \
                f"{name} 含非下行链路（上行严禁入表）"
            assert link.get("mode"), f"{name} 链路缺 mode"
            assert float(link["freq_hz"]) > 1e6
            if "freq_range_hz" in link:
                low, high = link["freq_range_hz"]
                assert low < high
                assert low <= link["freq_hz"] <= high


def test_unknown_link_honest_error():
    with pytest.raises(ValueError, match="未知卫星链路"):
        SL.load_sat_link("no_such_sat_xyz")
    with pytest.raises(ValueError, match="容差必须为正"):
        SL.identify_by_freq(137.1e6, tolerance_hz=-1.0)


def test_identify_by_freq_hits_and_empty():
    hits = SL.identify_by_freq(137.1e6, tolerance_hz=3000.0)
    names = {h["_link_name"] for h in hits}
    assert "noaa_19" in names
    assert "meteor_m_n2" in names   # 同频共存：诚实并列，不强行裁决
    empty = SL.identify_by_freq(500.0e6, tolerance_hz=1000.0)
    assert empty == []


def test_identify_respects_tolerance_boundary():
    # 137.100 MHz + 3.1 kHz 超出默认 3 kHz 容差 → 不命中 NOAA-19
    assert SL.identify_by_freq(137.100e6 + 3100.0, tolerance_hz=3000.0) == []
    # 放宽容差即命中
    assert SL.identify_by_freq(137.100e6 + 3100.0, tolerance_hz=4000.0)


def test_qo100_band_links_are_identifiable():
    """QO-100 的两个转发器是频段，不是单个固定载波。"""
    entry = SL.load_sat_link("qo_100")
    assert [link["mode"] for link in entry["links"]] == ["usb", "raw"]
    for freq in (10_489_500_000.0, 10_489_750_000.0, 10_490_000_000.0,
                 10_491_000_000.0, 10_495_000_000.0, 10_499_000_000.0):
        hits = SL.identify_by_freq(freq, tolerance_hz=1_000.0)
        assert any(hit["_link_name"] == "qo_100" for hit in hits), freq
    assert SL.identify_by_freq(10_490_500_000.0, tolerance_hz=1_000.0) == []


def test_iss_sstv_link_declares_fm_demod():
    """ISS SSTV 活动链路必须显式声明 FM：自动解码不允许猜解调方式。"""
    entry = SL.load_sat_link("iss_zarya")
    sstv = [link for link in entry["links"] if link.get("mode") == "sstv"]
    assert len(sstv) == 1
    assert sstv[0]["freq_hz"] == 145_800_000.0
    assert sstv[0]["demod"] == "fm"
    assert "SSTV" in sstv[0]["note"]


def test_qo100_archive_merges_links_and_display_only_profiles():
    """QO-100 档案合并两条下行与两条 profile 上行，绝不授予发射权。"""
    archive = SL.load_sat_archive("QO-100")
    assert [link["mode"] for link in archive["downlinks"]] == ["usb", "raw"]
    assert [item["profile_name"] for item in archive["uplink"]] == [
        "qo_100_nb", "qo_100_wb",
    ]
    assert all(item["display_only"] is True for item in archive["uplink"])
    assert all(item["no_transmit_authorization"] is True
               for item in archive["uplink"])
    assert archive["orbit"] == {
        "orbit": "GEO", "geo_longitude_deg": 25.9, "altitude_km": 35786.0,
        "pointing": "固定指向", "needs_tle": False,
    }
    assert archive["honesty"] == "公开频段与 GEO 定点参数；未做 OTA 或真机验证。"
    assert archive["verification"]["source_verification"] == "unknown"
    assert archive["verification"]["boundary"] == archive["honesty"]
    assert archive["identity"]["norad_cat_id"] == 43700
    assert archive["identity"]["aliases"] == [
        "QO-100", "QO100", "ES'HAIL 2", "ES'HAIL-2", "P4A",
    ]
    assert archive["identity"]["cospar"] == "unknown"
    assert archive["sources"]["link"].startswith("AMSAT Live Linear Satellites")
    assert archive["sources"]["source_url"].startswith("https://www.amsat.org/")
    assert [source["profile_name"] for source in archive["sources"]["profile"]] == [
        "qo_100_nb", "qo_100_wb",
    ]
    assert all(source["source_retrieved_at"] == "2026-11-25T02:51:18Z"
               for source in archive["sources"]["profile"])
    assert isinstance(archive["machine_status"], dict)
    assert archive["machine_status"]["text"] == SL.machine_entry_text(
        SL.load_sat_link("qo_100"))


def test_archive_reports_local_tle_state_without_network(monkeypatch, tmp_path):
    """逐星档案交代 TLE 来源/历元/可用性；无缓存也不联网补数据。"""
    from mbdsdr_ai import orbit

    monkeypatch.setenv("MBDSDR_TLE_CACHE_DIR", str(tmp_path))
    orbit.reset_tle_cache()

    def forbidden(*args, **kwargs):
        raise AssertionError("只读档案不得联网获取 TLE")

    monkeypatch.setattr(orbit, "_tle_opener", forbidden)
    archive = SL.load_sat_archive("FUNCUBE-1 (AO-73)")
    tle = archive["tle"]
    assert tle["source_kind"] == "external_snapshot"
    assert tle["network_used"] is False
    assert tle["epoch_utc"]
    assert tle["tier"] in {"fresh", "usable", "expired", "dead"}
    assert isinstance(tle["tracking_eligible"], bool)
    assert "line1" not in tle and "line2" not in tle

    geo = SL.load_sat_archive("QO-100")["tle"]
    assert geo["status"] == "not_required"
    assert geo["source_kind"] == "sat_profiles"
    orbit.reset_tle_cache()


def test_ao73_archive_without_profile_marks_missing_fields_unknown():
    """AO-73 没有 profile：上行/轨道/验证来源未知必须明确为 unknown。"""
    archive = SL.load_sat_archive("FUNCUBE-1 (AO-73)")
    assert archive["uplink"] == "unknown"
    assert archive["orbit"] == {
        "orbit": "unknown", "geo_longitude_deg": "unknown",
        "altitude_km": "unknown", "pointing": "unknown",
        "needs_tle": "unknown",
    }
    assert archive["honesty"] == "unknown"
    assert archive["verification"]["source_verification"] == "unknown"
    assert archive["verification"]["boundary"] == "unknown"
    assert archive["verification"]["network_used"] is False
    assert archive["verification"]["hardware_used"] is False
    assert archive["verification"]["ota_verified_here"] is False
    assert archive["identity"]["aliases"] == "unknown"
    assert archive["identity"]["cospar"] == "unknown"
    assert archive["sources"]["profile"] == "unknown"
    merged = SL.load_sat_link("funcube_1")
    assert archive["machine_status"]["state"] == merged["_machine"]["state"]
    assert archive["machine_status"]["text"] == SL.machine_entry_text(merged)


def test_unknown_archive_honest_error_lists_available_names():
    with pytest.raises(ValueError, match="未知卫星档案") as exc:
        SL.load_sat_archive("no_such_sat_xyz")
    message = str(exc.value)
    assert "qo_100" in message and "funcube_1" in message


def test_archive_is_read_only_and_returns_detached_data(monkeypatch):
    """读取档案不触发刷新/写回；调用方修改返回值也不污染配置。"""
    paths = [DATA_DIR / "sat_links.json", DATA_DIR / "sat_profiles.json"]
    before = [path.read_bytes() for path in paths]

    def forbidden(*args, **kwargs):
        raise AssertionError("只读档案不得启动机器库刷新")

    monkeypatch.setattr(SL, "ensure_machine_refresh", forbidden)
    monkeypatch.setattr(SL, "start_machine_refresh", forbidden)
    monkeypatch.setattr(SL, "network_allowed", forbidden)
    archive = SL.load_sat_archive("qo_100")
    archive["downlinks"][0]["freq_hz"] = 0
    archive["uplink"][0]["freq_hz"] = 0
    fresh = SL.load_sat_archive("qo_100")
    assert fresh["downlinks"][0]["freq_hz"] != 0
    assert fresh["uplink"][0]["freq_hz"] != 0
    assert [path.read_bytes() for path in paths] == before


def test_archive_uses_skyengine_identity_when_available():
    archive = SL.load_sat_archive("NOAA 19")
    assert archive["identity"]["aliases"] == ["NOAA 19"]
    assert archive["identity"]["cospar"] == "2009-005A"


def test_archive_missing_fields_are_explicitly_unknown(monkeypatch):
    """合成缺字段配置只用于测试：未知值不得补 0 或默认轨道。"""
    links = {"test_sat": {
        "display_name": None, "norad_name": "TEST SAT", "norad_cat_id": None,
        "culture": None, "source": None,
        "links": [{"direction": "downlink", "freq_hz": 1.0, "mode": "test"}],
    }}
    profiles = {"test_sat": {"uplink": {"bandwidth_hz": None}}}
    monkeypatch.setattr(SL, "_load_table", lambda: links)
    monkeypatch.setattr(SL.sat_profile, "_load_json", lambda filename: profiles)
    archive = SL.load_sat_archive("test_sat")
    assert archive["identity"]["display_name"] == "unknown"
    assert archive["identity"]["norad_cat_id"] == "unknown"
    assert archive["identity"]["aliases"] == "unknown"
    assert archive["identity"]["cospar"] == "unknown"
    assert archive["downlinks"] == links["test_sat"]["links"]
    assert archive["uplink"][0]["freq_hz"] == "unknown"
    assert archive["uplink"][0]["freq_range_hz"] == "unknown"
    assert archive["uplink"][0]["bandwidth_hz"] == "unknown"
    assert archive["orbit"]["needs_tle"] == "unknown"
    assert archive["culture"] == "unknown"
    assert archive["sources"]["link"] == "unknown"
    assert archive["sources"]["source_url"] == "unknown"
    assert archive["sources"]["profile"][0]["source"] == "unknown"
    assert archive["sources"]["profile"][0]["source_retrieved_at"] == "unknown"


def test_find_tuning_for_by_norad_name():
    found = SL.find_tuning_for("ISS (ZARYA)")
    assert found is not None
    assert found["downlink"]["mode"] == "nfm"
    # TLE 名大小写不敏感；未知名如实 None
    assert SL.find_tuning_for("iss (zarya)") is not None
    assert SL.find_tuning_for("NO SUCH SAT") is None


def test_find_tuning_for_alias_and_spelling():
    """TLE 拼法差异都要命中：tle_aliases 与空白/连字符归一。"""
    # 目录 norad_name 是 "METEOR-M 2"，轨道工具手里的 TLE 名是 "METEOR M2"。
    via_alias = SL.find_tuning_for("METEOR M2")
    assert via_alias is not None
    assert via_alias["entry"]["norad_name"] == "METEOR-M 2"
    # 连字符/大小写归一："NOAA-19"、"noaa19" 都应命中 NOAA 19。
    a = SL.find_tuning_for("NOAA-19")
    b = SL.find_tuning_for("noaa19")
    assert a is not None and b is not None
    assert a["entry"]["_link_name"] == b["entry"]["_link_name"] == "noaa_19"
    # 空白名归一：ISS 带不带空格都中。
    assert SL.find_tuning_for("ISS(ZARYA)") is not None


def test_tuning_advice_never_picks_the_first_of_many():
    """点星即听：多链路必须显式 link_mode，未指定就返回候选 + ambiguous。"""
    single = SL.tuning_advice("NOAA 19")
    assert single["found"] is True and single["ambiguous"] is False
    assert single["downlink"]["mode"] == "apt"
    assert single["downlink_count"] == 1

    iss = SL.tuning_advice("ISS (ZARYA)")
    assert iss["found"] is False and iss["ambiguous"] is True
    assert iss["downlink"] is None
    assert iss["downlink_count"] == 3
    assert "nfm" in iss["note"] and "sstv" in iss["note"]

    chosen = SL.tuning_advice("ISS (ZARYA)", link_mode="sstv")
    assert chosen["found"] is True and chosen["ambiguous"] is False
    assert chosen["downlink"]["mode"] == "sstv"

    bad_mode = SL.tuning_advice("NOAA 19", link_mode="sstv")
    assert bad_mode["found"] is False and bad_mode["unknown_link_mode"] is True
    assert "apt" in bad_mode["note"]

    missing = SL.tuning_advice("NO SUCH SAT")
    assert missing["found"] is False and missing["downlink_count"] == 0
    assert missing["downlink_options"] == []


def test_carrier_offset_only_from_declared_link():
    """BFO 只认链路显式声明：没声明/非法值一律 None，绝不拿 0 顶上。"""
    assert SL.carrier_offset_hz(
        {"mode": "sstv", "demod": "usb", "carrier_offset_hz": -1234.5}
    ) == -1234.5
    # 0 是合法值（载波正好在中心）
    assert SL.carrier_offset_hz({"carrier_offset_hz": 0}) == 0.0
    assert SL.carrier_offset_hz({"mode": "sstv", "demod": "fm"}) is None
    for bad in (float("nan"), float("inf"), True, "abc", [], {}):
        assert SL.carrier_offset_hz({"carrier_offset_hz": bad}) is None, bad
    assert SL.carrier_offset_hz(None) is None  # type: ignore[arg-type]


def _scan_find_tuning_for_callers(root, bases=("mbdsdr_ai", "desktop")):
    """扫 root 下 bases 目录，返回「业务代码调用 find_tuning_for」的命中清单。

    允许两处：`mbdsdr_ai/sat_links.py` 里的 `def` 本身、`mbdsdr_ai/tests/`。
    抽成函数是为了让护栏自己能被打反证（见下面 synthetic 用例）——
    只扫真树、扫出空集也算绿，是无效护栏。
    """
    import pathlib
    import re

    root = pathlib.Path(root)
    pattern = re.compile(r"find_tuning_for\s*\(")
    violations = []
    for base in bases:
        for path in (root / base).rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if rel.startswith("mbdsdr_ai/tests/"):
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                code = line.split("#", 1)[0]
                if not pattern.search(code):
                    continue
                if rel == "mbdsdr_ai/sat_links.py" and code.lstrip().startswith("def "):
                    continue
                violations.append(f"{rel}:{lineno}: {line.strip()}")
    return violations


def test_find_tuning_for_has_no_production_callers():
    """架构护栏：业务代码不许再调 `find_tuning_for`（它是「取第一条」兼容壳）。

    多链路的正确入口是 `tuning_advice`（未指定 link_mode 就返回候选 +
    ambiguous）。新代码若又用 `find_tuning_for` 给用户/模型「该拧到哪」，
    等于把「替人拍板」这条老病请回来——这里直接钉死。

    允许：`sat_links.py` 里的定义本身；注释/文档行（不含调用括号）。
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    violations = _scan_find_tuning_for_callers(root)
    assert violations == [], (
        "业务代码又在调 find_tuning_for（多链路会取第一条）：\n"
        + "\n".join(violations))


def test_guard_scanner_actually_catches_a_regression(tmp_path):
    """护栏的反证：往合成树里放一处调用，扫描器必须咬到；定义行必须放行。"""
    pkg = tmp_path / "mbdsdr_ai"
    pkg.mkdir()
    (pkg / "sat_links.py").write_text(
        "def find_tuning_for(name):\n    return None\n", encoding="utf-8")
    (pkg / "some_tool.py").write_text(
        "from .sat_links import find_tuning_for\n"
        "def tune(n):\n"
        "    return find_tuning_for(n)  # 老毛病回来了\n",
        encoding="utf-8")
    (pkg / "tests").mkdir()
    (pkg / "tests" / "test_x.py").write_text(
        "find_tuning_for('ISS (ZARYA)')\n", encoding="utf-8")

    hits = _scan_find_tuning_for_callers(tmp_path)
    assert len(hits) == 1, hits
    assert hits[0].startswith("mbdsdr_ai/some_tool.py:3:")


def _scan_first_downlink_picks(root, bases=("mbdsdr_ai", "desktop")):
    """扫「绕开 tuning_advice、直接取候选 [0]」的命中清单。

    同一纪律的下层形态：不调 `find_tuning_for`，但拿
    `find_tuning_options(...)["downlinks"][0]` 也一样是替人拍板。
    只允许 `mbdsdr_ai/sat_links.py`（兼容壳内部那一处）。
    """
    import pathlib
    import re

    root = pathlib.Path(root)
    pattern = re.compile(r"""(?:downlinks["']\s*[\]\)])\s*\[\s*0\s*\]""")
    violations = []
    for base in bases:
        for path in (root / base).rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if rel.startswith("mbdsdr_ai/tests/") or rel == "mbdsdr_ai/sat_links.py":
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if pattern.search(line.split("#", 1)[0]):
                    violations.append(f"{rel}:{lineno}: {line.strip()}")
    return violations


def test_no_first_downlink_pick_outside_compat_shell():
    """业务代码不许直接取 `downlinks[0]`：多链路的候选必须交给人/模型选。"""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    violations = _scan_first_downlink_picks(root)
    assert violations == [], (
        "业务代码在直接取第一条下行（多链路会替人拍板；改用 tuning_advice）：\n"
        + "\n".join(violations))


def test_first_downlink_guard_catches_both_spellings(tmp_path):
    """反证：索引式与 get(...) 式两种写法都要被咬到；兼容壳文件放行。"""
    pkg = tmp_path / "mbdsdr_ai"
    pkg.mkdir()
    (pkg / "sat_links.py").write_text(
        'return found["downlinks"][0]\n', encoding="utf-8")
    (pkg / "some_tool.py").write_text(
        'a = found["downlinks"][0]\n'
        'b = found.get("downlinks")[0]\n'
        'c = "只写注释不算"\n',
        encoding="utf-8")

    hits = _scan_first_downlink_picks(tmp_path)
    assert len(hits) == 2, hits
    assert hits[0].startswith("mbdsdr_ai/some_tool.py:1:")
    assert hits[1].startswith("mbdsdr_ai/some_tool.py:2:")



def test_decoders_freq_table_derives_from_catalog():
    """decoders.SATELLITE_FREQUENCIES 皮进自目录：同值、键经 tle_aliases 桥接。"""
    from mbdsdr_ai.decoders import SATELLITE_FREQUENCIES
    expect: dict = {}
    for name in SL.list_link_sats():
        entry = SL.load_sat_link(name)
        links = [l for l in entry["links"] if l["direction"] == "downlink"]
        mhz = float(links[0]["freq_hz"]) / 1e6
        for tle_name in [entry["norad_name"]] + entry.get("tle_aliases", []):
            expect[tle_name] = mhz
    assert SATELLITE_FREQUENCIES == expect
    # TLE 拼法桥（BUILTIN_TLE 用 "METEOR M2"）必须命中。
    assert SATELLITE_FREQUENCIES["METEOR M2"] == \
        expect["METEOR-M 2"]
    # FENGYUN 3D 是诚实缺口：其 AHRPT 在 1698–1710 MHz L 波段，不在目录
    # 收听面内；旧源码硬记的 137.100 系讹误，迁移后不得复活。
    assert "FENGYUN 3D" not in SATELLITE_FREQUENCIES


def test_sat_archive_tool_is_read_only_and_translated():
    from mbdsdr_ai.tool_registry import ToolRegistry

    reg = ToolRegistry()
    SL.register_tool_registry(reg)
    assert reg.tools["sat_archive_get"]["write"] is False
    result = reg.call("sat_archive_get", {"name": "QO-100"})
    assert result.success is True
    assert len(result.data["downlinks"]) == 2
    assert len(result.data["uplink"]) == 2
    missing = reg.call("sat_archive_get", {"name": "no_such_sat_xyz"})
    assert missing.success is False
    assert "未知卫星档案" in missing.content

    from mbdsdr_ai.i18n import load_catalog

    for language in ("en", "zh", "ja"):
        descriptions = {tool["name"]: tool["description"]
                        for tool in reg.list_tools(language=language)}
        description = descriptions["sat_archive_get"]
        expected = load_catalog(language)["tool.sat_archive_get.description"]
        assert description == expected
        assert description != reg.tools["sat_archive_get"]["definition"]["function"]["description"]
    en_description = {tool["name"]: tool["description"]
                      for tool in reg.list_tools(language="en")}["sat_archive_get"]
    assert not any("\u4e00" <= char <= "\u9fff" for char in en_description)
    assert "read-only" in en_description.lower()


def test_mcp_archive_tool_is_read_only_and_in_satellite_domain():
    from mbdsdr_ai.core import mcp_server

    table = mcp_server._build_tool_table()
    tool = next(item for item in table if item["name"] == "sat_archive_get")
    assert tool["write"] is False
    assert mcp_server._TOOL_DOMAIN["sat_archive_get"] == "卫星链路"
    archive = tool["handler"](None, {"name": "QO-100"})
    assert len(archive["downlinks"]) == 2
    assert len(archive["uplink"]) == 2


def test_tool_registry_smoke():
    from mbdsdr_ai.tool_registry import ToolRegistry
    reg = ToolRegistry()
    SL.register_tool_registry(reg)
    for tool in ("sat_link_list", "sat_link_get",
                 "sat_link_identify", "sat_link_tuning"):
        r = reg.call(tool, {})
        assert r is not None
    ok = reg.call("sat_link_get", {"name": "noaa_19"})
    assert getattr(ok, "success", False)
    miss = reg.call("sat_link_get", {"name": "nope"})
    assert not getattr(miss, "success", True)
    tune = reg.call("sat_link_tuning", {"norad_name": "NOAA 19"})
    assert getattr(tune, "success", False)
    assert tune.data["found"]
    no_tune = reg.call("sat_link_tuning", {"norad_name": "XYZ"})
    assert no_tune.data["found"] is False


# ---------------------------------------------------------------------------
# 诚实边界：BFO（SSB-SSTV 的载波偏移）宁缺勿猜
# ---------------------------------------------------------------------------
#: 目录里目前**没有任何一条链路**声明真实 BFO（spec §7「诚实边界」段）。
#: 新增真实 BFO 时必须成对更新：①链路补 `bfo_source`（实测或公开的转发器
#: 参数出处）②改 spec §7 那句「没有任何一条链路声明真实 BFO」③把这个常数
#: 改成新的条数。漏改任一处，本文件与文档就会互相掰腕子。
_EXPECTED_BFO_LINKS = 0


def _catalog() -> dict:
    data = json.loads((DATA_DIR / "sat_links.json").read_text("utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def test_every_satellite_and_downlink_declares_provenance():
    """频点与方向必须可追溯：卫星级 source 非空、链路只含 downlink。"""
    sats = _catalog()
    assert len(sats) >= 5, f"目录只剩 {len(sats)} 颗星，疑似被误删"
    bad_source, bad_links = [], []
    for sid, sat in sats.items():
        if not str(sat.get("source") or "").strip():
            bad_source.append(sid)
        links = sat.get("links") or []
        if not links:
            bad_links.append(f"{sid}（links 为空）")
            continue
        for i, ln in enumerate(links):
            if not isinstance(ln, dict):
                bad_links.append(f"{sid}[{i}] 不是对象")
                continue
            if ln.get("direction") != "downlink":
                bad_links.append(f"{sid}[{i}] direction={ln.get('direction')!r}")
            hz = ln.get("freq_hz")
            if (not isinstance(hz, (int, float)) or isinstance(hz, bool)
                    or hz < 1e7):
                bad_links.append(f"{sid}[{i}] freq_hz={hz!r}")
            if not str(ln.get("mode") or "").strip():
                bad_links.append(f"{sid}[{i}] mode 为空")
    assert not bad_source, "缺少 source 的卫星：" + ", ".join(bad_source)
    assert not bad_links, ("链路不满足下行/频点/模式契约：\n  "
                           + "\n  ".join(bad_links))


def test_bfo_links_are_cited_and_count_is_documented():
    """BFO 只许「有出处才填」；条数与 `_EXPECTED_BFO_LINKS` 成对更新。"""
    sats = _catalog()
    declared = [(sid, ln) for sid, sat in sats.items()
                for ln in (sat.get("links") or [])
                if isinstance(ln, dict) and "carrier_offset_hz" in ln]
    uncited = [f"{sid}: carrier_offset_hz={ln['carrier_offset_hz']!r}"
               for sid, ln in declared
               if not str(ln.get("bfo_source") or "").strip()]
    assert not uncited, (
        "以下链路声明了 carrier_offset_hz 却没给 bfo_source，属于「猜 BFO」：\n  "
        + "\n  ".join(uncited)
        + "\n判据：SSB 图像不含载波，BFO 必须来自实测或公开的转发器参数；"
          "没有出处就留空，让接收链如实降级为「仅录制」。")
    assert len(declared) == _EXPECTED_BFO_LINKS, (
        f"目录里声明 BFO 的链路数 {len(declared)} != 登记的 "
        f"{_EXPECTED_BFO_LINKS}；新增真实 BFO 时请同时改 spec §7 那句"
        "「没有任何一条链路声明真实 BFO」与这个常数。")
