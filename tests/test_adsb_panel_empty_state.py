# SPDX-License-Identifier: MIT
"""ADS-B 表格空态 / 表头 tooltip / 状态行（UX 批：empty state & column tooltips）。

改前：飞机表 0 行时只是一张空网格——不说「现在没内容」，也不给下一步；
表头只有 ICAO / 呼号 / 高度(ft) 等缩写，没有字段口径与单位说明；
状态行只有架数，没有「最近更新」时刻。

改后（本文件钉住）：
  - 0 行时表格 viewport 上显示空态说明（一句事实 + 下一步），按连接/门控
    状态取不同文案；有飞机行后立刻隐藏，clear() 后重新出现；
  - 每列表头带 tooltip（说明字段口径与单位），表格与空态标签有可访问名；
  - 有飞机行时状态行追加「最近更新 HH:MM:SS」（取 tracker 里最新 last_seen）；
  - 排序保持关闭（表格每批整表重建，开着排序会让行索引在填充中途漂移）。

反证：删掉 `_sync_empty_state` 的 `setVisible` → 空表时 label 一直显示、
有行时也不隐藏，红；删掉表头 tooltip 赋值循环 → tooltip 断言红；
`_last_update_text` 返回空串 → 「最近更新」断言红。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

import pytest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import adsb_panel as ap  # noqa: E402

ADSB = 1_090_000_000
FRAME = {
    "icao": "780ABC", "callsign": "CCA101",
    "lat": 10.0, "lon": 20.0, "altitude_ft": 32000,
    "groundspeed_kt": 450.4, "track_deg": 87.6,
}


@pytest.fixture
def panel(isolated_profile):
    p = ap.AdsbPanel()
    p.set_sdr_connected(True)
    yield p
    p.deleteLater()


def test_empty_table_shows_hint_and_hides_as_soon_as_rows_exist(panel):
    assert panel.table.rowCount() == 0
    assert not panel.empty_state.isHidden(), "0 行时空态说明必须可见"
    text = panel.empty_state.text()
    assert "暂无 ADS-B 飞机" in text
    assert "1090 MHz" in text and "adsb" in text
    # isolated_profile 下没有地面站配置：空态如实说地图不画点，不冒充已定位。
    assert "未设置观测地点" in text

    panel.submit_decoded_frame(dict(FRAME))
    assert panel.table.rowCount() == 1
    assert panel.empty_state.isHidden(), "有飞机行后空态说明必须立刻隐藏"

    panel.clear()
    assert panel.table.rowCount() == 0
    assert not panel.empty_state.isHidden(), "clear() 后空态说明必须重新出现"


def test_empty_hint_follows_gate_state(panel):
    # 未连接：不给「等待数据」让人以为在收，明说先连接。
    panel.set_sdr_connected(False)
    assert "尚未连接" in panel.empty_state.text()
    assert "暂无 ADS-B 飞机" not in panel.empty_state.text()

    panel.set_sdr_connected(True)
    panel.set_rx_context(145_000_000, "am")
    assert "145.000" in panel.empty_state.text()
    assert "1090" in panel.empty_state.text()

    panel.set_rx_context(ADSB, "nfm")
    assert "AM" in panel.empty_state.text()

    # 设备上界 < 1090：空态如实说收不到，而不是「暂无飞机」。
    panel.set_rx_context(None, None)
    panel.set_tuner_max_hz(948.5e6)
    assert "无法接收 1090 MHz" in panel.empty_state.text()


def test_column_header_tooltips_and_accessible_names(panel):
    assert len(ap.AdsbPanel.COLUMN_TIPS) == len(ap.AdsbPanel.COLUMNS)
    tips = []
    for i, col in enumerate(ap.AdsbPanel.COLUMNS):
        item = panel.table.horizontalHeaderItem(i)
        assert item is not None, f"第 {i} 列表头缺失"
        tip = item.toolTip()
        assert tip, f"表头「{col}」没有 tooltip"
        tips.append(tip)
    assert "ICAO" in tips[0] and "呼号" in tips[0]
    assert "英尺" in tips[4] and "ft" in tips[4]
    assert "地速" in tips[5] and "kt" in tips[5]
    assert "航迹" in tips[6] and "真北" in tips[6]
    assert "30" in tips[7]

    assert panel.table.accessibleName()
    assert panel.empty_state.accessibleName()
    # 整表重建的刷新方式下不排序（开着排序会让填充中途行索引漂移）。
    assert panel.table.isSortingEnabled() is False


def test_header_status_caption_reports_latest_update(panel):
    panel.submit_decoded_frame(dict(FRAME))
    text = panel.header.text()
    assert "在视飞机 1 架" in text
    assert "最近更新" in text
    hhmmss = time.strftime(
        "%H:%M:%S",
        time.localtime(panel._tracker._ac["780ABC"].last_seen))
    assert hhmmss in text

    # 0 架时状态行保持原有等待文案（不凭空出现一个过期时刻）。
    panel.clear()
    assert panel.header.text() == ap.ADSB_WAIT_TEXT
