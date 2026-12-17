# SPDX-License-Identifier: MIT
"""桌面主动值守无头快照 CLI（scripts/proactive_snapshot.py）测试。

覆盖：缺站址、给了 host 的声明式重连建议、真实 SGP4 过境的离线星历标注、--json 输出可解析。
不连接设备、不访问网络；时间固定在 TLE 快照历元附近，结果可复现。
"""
import importlib.util
import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPT = os.path.join(_ROOT, "scripts", "proactive_snapshot.py")

_spec = importlib.util.spec_from_file_location("proactive_snapshot", _SCRIPT)
assert _spec is not None and _spec.loader is not None
snapshot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snapshot)

_PASS_AT = 1790340465.0  # 2026-09-25 ~12:07 UTC，NOAA 15 即将升起（距升起约 5 分钟）


def test_station_missing_when_no_coordinates():
    _engine, suggestions, _note = snapshot.build_suggestions()
    assert [s.action for s in suggestions] == ["open_settings"]
    assert suggestions[0].id == "station_missing"


def test_reconnect_declared_when_host_given():
    _engine, suggestions, _note = snapshot.build_suggestions(
        lat=40.0, lon=-100.0, host=" 192.168.1.50 ", port=1234, hours=0.1
    )
    reconnect = [s for s in suggestions if s.action == "reconnect_receiver"]
    assert len(reconnect) == 1
    assert reconnect[0].host == "192.168.1.50"
    assert "192.168.1.50:1234" in reconnect[0].detail
    # 给了坐标就不再提示缺站址
    assert "station_missing" not in [s.id for s in suggestions]


def test_pass_suggestion_from_real_sgp4_is_marked_offline():
    _engine, suggestions, note = snapshot.build_suggestions(
        lat=40.0, lon=-100.0, sat="NOAA 15", hours=6.0, at_unix=_PASS_AT
    )
    assert note is None
    sky = [s for s in suggestions if s.action == "open_sky"]
    assert len(sky) == 1
    assert sky[0].pass_offline is True
    assert "离线星历·可能偏差" in sky[0].detail
    assert sky[0].pass_name == "NOAA 15"
    assert sky[0].pass_rise_unix > _PASS_AT


def test_unknown_sat_reports_note_not_fake_pass():
    _engine, suggestions, note = snapshot.build_suggestions(
        lat=40.0, lon=-100.0, sat="不存在的卫星", hours=6.0, at_unix=_PASS_AT
    )
    assert note is not None and "未找到内置 TLE" in note
    assert "open_sky" not in [s.action for s in suggestions]


def test_main_json_output_is_parseable(capsys):
    rc = snapshot.main(
        [
            "--lat", "40", "--lon", "-100",
            "--host", "192.168.1.50", "--port", "1234",
            "--hours", "0.1", "--json",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    actions = {item["action"] for item in data["suggestions"]}
    assert "reconnect_receiver" in actions
