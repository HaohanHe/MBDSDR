# SPDX-License-Identifier: MIT
"""
tests/test_rf_sky_view_satlink.py
==================================
验证 desktop/rf_sky_view.py 与链路目录 sat_links 的「点星即听」接线：

  1. 选中目录内卫星（如 "NOAA 19"）→ 信息卡拿到下行频点/体制与星性注记；
  2. 选中目录外卫星 → 信息卡文化层如实缺省（不编造）；
  3. 选中目录内卫星 → 「调到该星」的调谐参数可算出来且频点来自目录；
  4. 选中目录内卫星 → 解调模式按目录体制给（apt → WFM）。

运行：
    QT_QPA_PLATFORM=offscreen python -m pytest tests/test_rf_sky_view_satlink.py -v
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

# 固定历史 TLE（NOAA-19，epoch 2024-01-01），与 tests/test_satellite_tracker.py 同源。
TLE_L1 = ("1 33591U 09005A   24001.50000000  .00000300  00000-0  16087-3 0  9990")
TLE_L2 = ("2 33591  99.1900 312.3500 0014200  80.0000 280.0000 14.11715000458920")


def _make_view_with(name: str):
    """构造 RFSkyView，喂入名为 name 的卫星（带 TLE 目录）并选中。"""
    from desktop.rf_sky_view import RFSkyView, SkyObject
    view = RFSkyView()
    obj = SkyObject(name=name, azimuth_deg=180.0, elevation_deg=45.0,
                    obj_type="satellite")
    view.set_objects([obj])
    view.set_satellite_catalog([{
        "name": name, "line1": TLE_L1, "line2": TLE_L2, "freq_mhz": 0.0,
        "kind": "weather",
    }])
    view.set_observer(10.0, 20.0, 0.0)
    view.on_object_picked(obj)
    return view


class TestSatLinkInfoCard:
    def test_catalog_sat_shows_downlink_and_culture(self):
        view = _make_view_with("NOAA 19")
        info = view._selected_info or {}
        # 频点与体制来自 sat_links.json，不是空态
        assert info.get("downlink_mhz") == pytest.approx(137.1)
        assert info.get("downlink_mode") == "apt"
        # 星性注记非空（文化层座位坐上了人）
        assert info.get("culture")

    def test_machine_library_status_row_present(self):
        view = _make_view_with("NOAA 19")
        info = view._selected_info or {}
        # 机器库状态永远给一句人话（无缓存/离线也是如实「未取到」）
        assert info.get("downlink_machine")

    def test_machine_library_status_comes_from_data_layer(self, monkeypatch):
        from mbdsdr_ai import sat_links as SL
        monkeypatch.setattr(SL, "machine_entry_text",
                            lambda entry: "SatNOGS（0.1 小时前）")
        view = _make_view_with("NOAA 19")
        assert view._selected_info["downlink_machine"] == "SatNOGS（0.1 小时前）"

    def test_unknown_sat_honest_gap(self):
        view = _make_view_with("SOME UNKNOWN SAT")
        info = view._selected_info or {}
        assert info.get("downlink_mhz") is None
        assert info.get("culture") == ""
        assert info.get("downlink_machine") == ""

    def test_multi_link_sat_lists_candidates_instead_of_first(self):
        """ISS 三条下行：信息卡不写「就是 145.8」，而是列候选并写明未替你选。"""
        view = _make_view_with("ISS (ZARYA)")
        info = view._selected_info or {}
        assert info.get("downlink_mhz") is None
        assert info.get("downlink_mode") == ""
        note = info.get("downlink_note") or ""
        assert "nfm" in note and "packet" in note and "sstv" in note
        assert "145.800" in note and "145.825" in note
        # 星性注记照旧在（文化层不因歧义消失）
        assert info.get("culture")


class TestCatalogFrequency:
    def test_multi_link_star_has_no_single_display_frequency(self):
        """目录构建时多链路星不给单一频点：天际点标签别冒充「就在 145.8」。"""
        from desktop.rf_sky_view import _catalog_freq_mhz
        assert _catalog_freq_mhz("NOAA 19", None) == pytest.approx(137.1)
        assert _catalog_freq_mhz("ISS (ZARYA)", 145.8) is None
        # 目录外的星仍用调用方给的兜底值（不是我们编的）
        assert _catalog_freq_mhz("SOME UNKNOWN SAT", 123.4) == 123.4


class TestSatLinkActionContext:
    def test_receive_context_lists_all_links(self):
        """多下行星必须把全部链路交给动作协商，不能只给第一条。"""
        view = _make_view_with("ISS (ZARYA)")
        ctx = view.sky_action_context("receive")
        assert ctx is not None
        modes = {item["mode"] for item in ctx["link_choices"]}
        assert {"nfm", "packet", "sstv"} <= modes
        sstv = next(item for item in ctx["link_choices"]
                    if item["mode"] == "sstv")
        assert sstv["demod"] == "fm"
        assert sstv["freq_hz"] == pytest.approx(145.8e6)


class TestDemodFollowsCatalog:
    """解调模式要读目录里写清楚的事，不许退化成频率启发式。

    旧表漏了 usb/cw，QO-100 窄带（目录 usb）与 JINGAN（目录 cw）都按
    「频率 <200 MHz → WFM，否则 NFM」判成 NFM，等于把写清楚的事猜错。
    """

    def test_ssb_link_tunes_as_usb_not_nfm(self):
        view = _make_view_with("QO-100")
        res = view._compute_tune()
        assert res is not None
        assert res["base_freq_hz"] == pytest.approx(10.4895e9)
        assert res["mode"] == "USB"

    def test_cw_link_tunes_as_cw(self):
        view = _make_view_with("JINGAN DREAM STAR")
        res = view._compute_tune()
        assert res is not None
        assert res["mode"] == "CW"

    def test_fm_repeater_tunes_as_nfm(self):
        view = _make_view_with("SO-50 (SAUDISAT 1C)")
        assert view._compute_tune()["mode"] == "NFM"

    def test_declared_demod_wins_over_mode_name(self, monkeypatch):
        """目录声明了 demod 时以声明为准（这是第一手事实，模式名只是标签）。"""
        from mbdsdr_ai.satellite import tracker as TR
        real = TR.tune_command

        def _fake(tracker, gs, t_unix=None, link_hz=None):
            base = real(tracker, gs, t_unix, link_hz=link_hz)
            base["link_mode"] = "usb"      # 模式名说是 SSB
            base["link_demod"] = "fm"      # 目录声明是 FM —— 该按 FM 收
            return base

        monkeypatch.setattr(TR, "tune_command", _fake)
        view = _make_view_with("NOAA 19")
        assert view._compute_tune()["mode"] == "NFM"


class TestTuneLinkMenu:
    """多链路星「调到该星」要有逐条选择入口，不能只按第一条。

    头显工作台早已把候选摆成可点 chip；桌面此前只有一句「按第一条在调」的
    HUD 说明——看得到三条、却没有入口，等于替人拍板。
    """

    def test_multi_link_star_gets_a_candidate_menu(self):
        view = _make_view_with("ISS (ZARYA)")
        menu = view._tune_btn.menu()
        assert menu is not None
        labels = [a.text() for a in menu.actions()]
        assert "nfm 145.8000" in labels
        assert "packet 145.8250" in labels
        assert "sstv 145.8000" in labels
        # 还没挑：写清这是待选（▾），不假装已在调某一条
        assert "▾" in view._tune_btn.text()

    def test_single_link_star_keeps_plain_button(self):
        view = _make_view_with("NOAA 19")
        assert view._tune_btn.menu() is None
        assert "▾" not in view._tune_btn.text()
        assert view._tune_btn.text() == "📡 调到该星"

    def test_picking_a_candidate_tunes_that_link(self):
        view = _make_view_with("ISS (ZARYA)")
        got = []
        view.tune_satellite_requested.connect(got.append)
        menu = view._tune_btn.menu()
        action = next(a for a in menu.actions()
                      if a.text().startswith("packet"))
        action.trigger()
        assert got, "选中候选后必须真的发调谐请求"
        assert got[-1]["base_freq_hz"] == pytest.approx(145.825e6)
        assert got[-1]["mode"] == "NFM"     # packet 的目录映射
        # 按钮改成「现在按哪条」，不再是自己说「按第一条」
        assert "packet 145.8250" in view._tune_btn.text()
        # 选中之后不再有歧义，HUD 也不该再说「按第一条在调」
        assert view._compute_tune()["link_ambiguous"] is False

    def test_switching_link_while_tracking_restarts_on_new_freq(self):
        """跟踪中换链路：多普勒环必须按新频点重开，不能「按 145.8 跟 145.825」。"""
        view = _make_view_with("ISS (ZARYA)")
        track_events = []
        view.track_toggled.connect(
            lambda on, name, hz: track_events.append((on, name, hz)))
        # 先开跟踪（默认按第一条 nfm 145.8）；用按钮真实勾选，和用户点按同路径
        view._track_btn.setChecked(True)
        assert track_events[-1][0] is True
        assert track_events[-1][2] == pytest.approx(145.8e6)
        # 跟踪中切到 packet：先停（旧频点），再按新频点重开
        action = next(a for a in view._tune_btn.menu().actions()
                      if a.text().startswith("packet"))
        action.trigger()
        assert [e[0] for e in track_events] == [True, False, True]
        assert track_events[-1][2] == pytest.approx(145.825e6)
        assert view._track_btn.isChecked() is True

    def test_switching_satellite_drops_the_previous_pick(self):
        view = _make_view_with("ISS (ZARYA)")
        got = []
        view.tune_satellite_requested.connect(got.append)
        action = next(a for a in view._tune_btn.menu().actions()
                      if a.text().startswith("packet"))
        action.trigger()
        # 换到单链路星：不能还带着 ISS 的 145.825 MHz 去算
        from desktop.rf_sky_view import SkyObject
        obj = SkyObject(name="NOAA 19", azimuth_deg=180.0, elevation_deg=45.0,
                        obj_type="satellite")
        view.set_objects([obj])
        view.set_satellite_catalog([{
            "name": "NOAA 19", "line1": TLE_L1, "line2": TLE_L2,
            "freq_mhz": 137.1, "kind": "weather",
        }])
        view.on_object_picked(obj)
        assert view._compute_tune()["base_freq_hz"] == pytest.approx(137.1e6)


class TestSatLinkTune:
    def test_tune_computes_with_catalog_freq(self):
        view = _make_view_with("NOAA 19")
        res = view._compute_tune()
        assert res is not None
        assert res["base_freq_hz"] == pytest.approx(137.1e6)
        # 目录体制 apt → 宽带图像 WFM
        assert res["mode"] == "WFM"

    def test_tune_unknown_sat_disabled(self):
        view = _make_view_with("SOME UNKNOWN SAT")
        # 目录外卫星：调谐参数算不出来（诚实空态），按钮不启用
        assert view._compute_tune() is None
        assert not view._tune_btn.isEnabled()

    def test_multi_link_tune_still_works_but_declares_the_choice(self):
        """ISS 仍可调（按钮不能因此变灰），但结果要说明按哪条在调。"""
        view = _make_view_with("ISS (ZARYA)")
        res = view._compute_tune()
        assert res is not None
        assert res["base_freq_hz"] == pytest.approx(145.8e6)
        assert res["mode"] == "NFM"          # 模式跟着实际调的这条链路
        assert res["link_ambiguous"] is True
        assert "3 条公开下行" in res["link_note"]
