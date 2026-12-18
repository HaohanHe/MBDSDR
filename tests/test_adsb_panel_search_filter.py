# SPDX-License-Identifier: MIT
"""ADS-B 飞机表搜索/过滤框。

改前：飞机多了只能肉眼在整张表里找，没有按呼号 / ICAO 过滤的入口。

改后（本文件钉住）：
  - 表格上方有搜索框（清除按钮、可访问名、静态 tooltip 说明只过滤可见行）；
  - 输入关键词只显示匹配行（不区分大小写，匹配可见单元格与原始字段），
    清空搜索框恢复全部行；
  - 有飞机但过滤后 0 行时显示独立的「没有匹配」空态，与 0 架飞机的
    「暂无 ADS-B 飞机」空态分开；清空后恢复表格并隐藏空态；
  - 0 架时即使搜索框有词也保持原有空态；
  - 过滤基于最近一次快照：后续 _refresh_table / 新报文到来后过滤仍生效。

反证：把 `_render_rows` 的过滤分支删掉 → 第一个用例 rowCount 断言红；
把 `_sync_empty_state` 的 no-match 分支删掉 → 第二个用例文本断言红；
不缓存 `_last_aircraft`（textChanged 直接读 tracker 等新报文）→ 搜索后
行数不变，第一个用例红。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import adsb_panel as ap  # noqa: E402

FRAME_A = {
    "icao": "780ABC", "callsign": "CCA101",
    "lat": 10.0, "lon": 20.0, "altitude_ft": 32000,
    "groundspeed_kt": 450.4, "track_deg": 87.6,
}
FRAME_B = {
    "icao": "7C4B2D", "callsign": "CSN302",
    "lat": 11.0, "lon": 21.0, "altitude_ft": 28000,
    "groundspeed_kt": 410.0, "track_deg": 180.0,
}


@pytest.fixture
def panel(isolated_profile):
    p = ap.AdsbPanel()
    p.set_sdr_connected(True)
    yield p
    p.deleteLater()


def _row_texts(panel):
    return [[panel.table.item(r, c).text() for c in range(panel.table.columnCount())]
            for r in range(panel.table.rowCount())]


def test_search_filters_visible_rows_and_clear_restores(panel):
    assert panel.search_edit.isClearButtonEnabled() is True
    assert panel.search_edit.accessibleName() == "搜索 ADS-B 飞机"
    assert panel.search_edit.placeholderText()
    # tooltip 必须说清「只过滤可见行」，别让人误以为动了解码/地图。
    tip = panel.search_edit.toolTip()
    assert "只过滤" in tip and "可见行" in tip
    assert "地图" in tip and "清空搜索框" in tip

    panel.submit_decoded_frame(dict(FRAME_A))
    panel.submit_decoded_frame(dict(FRAME_B))
    assert panel.table.rowCount() == 2
    assert panel.empty_state.isHidden()

    # 不区分大小写：小写呼号与十六进制都能命中。
    panel.search_edit.setText("cca101")
    assert panel.table.rowCount() == 1
    assert _row_texts(panel)[0][1] == "CCA101"
    assert "显示 1 / 2" in panel.header.text()

    panel.search_edit.setText("7c4b2d")
    assert panel.table.rowCount() == 1
    assert _row_texts(panel)[0][0] == "7C4B2D"

    panel.search_edit.clear()
    assert panel.table.rowCount() == 2
    assert panel.empty_state.isHidden(), "清空搜索后空态说明必须隐藏"
    assert "显示" not in panel.header.text(), "无过滤时表头不该带过滤计数"


def test_no_match_shows_distinct_empty_state_and_clearing_restores(panel):
    panel.submit_decoded_frame(dict(FRAME_A))
    panel.submit_decoded_frame(dict(FRAME_B))

    panel.search_edit.setText("ZZZ999")
    assert panel.table.rowCount() == 0, "过滤后无匹配行必须清空表格行"
    assert not panel.empty_state.isHidden(), "无匹配时空态说明必须可见"
    text = panel.empty_state.text()
    assert text == "没有匹配「ZZZ999」的飞机。清空搜索框可恢复全部。"
    assert "暂无 ADS-B 飞机" not in text, "无匹配被误报成「暂无飞机」"
    assert "显示 0 / 2" in panel.header.text()

    panel.search_edit.clear()
    assert panel.table.rowCount() == 2
    assert panel.empty_state.isHidden()


def test_zero_aircraft_keeps_original_empty_state_even_with_query(panel):
    panel.search_edit.setText("CCA101")
    assert panel.table.rowCount() == 0
    assert not panel.empty_state.isHidden()
    text = panel.empty_state.text()
    assert "暂无 ADS-B 飞机" in text
    assert "没有匹配" not in text, "0 架时不该显示「没有匹配」"


def test_filter_persists_across_refresh_and_new_frames(panel):
    panel.submit_decoded_frame(dict(FRAME_A))
    panel.submit_decoded_frame(dict(FRAME_B))
    panel.search_edit.setText("CSN302")
    assert panel.table.rowCount() == 1

    # 直接重刷（模拟下一批解码后的整表重建）：过滤词仍生效。
    panel._refresh_table()
    assert panel.table.rowCount() == 1
    assert _row_texts(panel)[0][1] == "CSN302"

    # 新报文到来后快照更新，但过滤仍按当前搜索词执行。
    panel.submit_decoded_frame({
        "icao": "A1B2C3", "callsign": "CES909",
        "altitude_ft": 30000,
    })
    assert panel.table.rowCount() == 1
    assert _row_texts(panel)[0][1] == "CSN302"
    assert "显示 1 / 3" in panel.header.text()

    # 换成命中新飞机的搜索词，说明新快照确实已纳入过滤范围。
    panel.search_edit.setText("CES909")
    assert panel.table.rowCount() == 1
    assert _row_texts(panel)[0][1] == "CES909"

    panel.search_edit.clear()
    assert panel.table.rowCount() == 3
    assert panel.empty_state.isHidden()
