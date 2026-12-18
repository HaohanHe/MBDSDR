# SPDX-License-Identifier: MIT
"""桌面状态面板 GPS 组必须报定位年龄（`fix_age_s`），不能一直挂着「已定位」。

背景：串口还连着、NMEA 却停更时，监视器仍会吐出最后一个 fix，面板每秒照旧
刷成「已定位」——看起来就是刚定位。桌面一句话版（`link_status_text`）、手机、
头显都按 `fix_age_s` 报了，面板独缺这一句。本文件钉住（offscreen）：
  - 新鲜（≤5 s）仍是「已定位」，不多占一个字；
  - 12 s / 90 s 写秒/分钟并注明「不是刚定位」，转 warning 色；
  - 负值写「负值：时钟回拨」，不夹 0；
  - 快照读取抛异常 → 面板不抛，按缺测处理（仍是「已定位」）；
  - 与天线告警并存时两句都在。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")
os.environ.setdefault("MBDSDR_NO_HW", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PySide6.QtWidgets import QApplication  # noqa: E402

from desktop.status_panel import StatusPanel  # noqa: E402
from desktop.tokens import tokens  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

_FIX = {
    "source": "real",
    "latitude": 10.0,
    "longitude": 20.0,
    "altitude_m": 12.5,
    "satellites": 9,
    "hdop": 0.9,
    "timestamp": 1700000000,
}


def _panel(payload):
    return StatusPanel(runtime_snapshot_provider=lambda: {"gnss": payload})


def _text(payload):
    panel = _panel(payload)
    panel.update_gnss(dict(_FIX))
    return panel


def test_fresh_fix_stays_plain():
    panel = _text({"antenna": "ok", "fix_age_s": 0.4})
    assert panel.gps_fix.text() == "已定位"
    assert tokens().COLORS["success"] in panel.gps_fix.styleSheet()


def test_stale_seconds_turn_warning():
    panel = _text({"antenna": "ok", "fix_age_s": 12.0})
    assert "距上次定位 12 s（不是刚定位）" in panel.gps_fix.text()
    assert tokens().status_color("warning") in panel.gps_fix.styleSheet()


def test_stale_minutes_are_readable():
    panel = _text({"antenna": "ok", "fix_age_s": 90})
    assert "距上次定位 1 分钟（不是刚定位）" in panel.gps_fix.text()


def test_negative_age_is_clock_rollback():
    panel = _text({"antenna": "ok", "fix_age_s": -3})
    assert "距上次定位 -3 s（负值：时钟回拨）" in panel.gps_fix.text()
    assert "不是刚定位" not in panel.gps_fix.text()


def test_snapshot_error_keeps_plain_fix():
    panel = StatusPanel(runtime_snapshot_provider=_raising)
    panel.update_gnss(dict(_FIX))
    assert panel.gps_fix.text() == "已定位"


def test_age_and_antenna_alarm_coexist():
    panel = _text({"antenna": "open", "fix_age_s": 30})
    text = panel.gps_fix.text()
    assert "距上次定位 30 s（不是刚定位）" in text
    assert "天线开路" in text


def _raising():
    raise RuntimeError("快照不可用")
