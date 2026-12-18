# SPDX-License-Identifier: MIT
"""P2-06：远程天空只读快照与 GUI 缓存接线。"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from desktop.remote_sky import SCHEMA, build_sky_snapshot

_ROOT = Path(__file__).resolve().parents[1]


class _Selection:
    def __init__(self):
        self.az_deg = [100.0, 120.0, 140.0]
        self.alt_deg = [40.0, -2.0, 45.0]
        self.vmag = [3.0, 2.0, 1.0]
        self.eff_mag = [3.2, 2.1, 1.1]
        self.name = ["Alpha", "", "Gamma"]
        self.hip = [1, 2, 3]

    def __len__(self):
        return len(self.vmag)


class _Sky:
    def __init__(self):
        self.view_state = SimpleNamespace(
            center_az=110.0, center_alt=35.0, fov_deg=60.0, rotation=0.0)
        self._observer = {"source": "gnss"}
        self._site_note = "测试站"
        self._data_source = "real"
        self._sun = None
        self._moon = None
        self._objects = [SimpleNamespace(
            name="ISS", obj_type="satellite", azimuth_deg=115.0,
            elevation_deg=42.0, visible=True, frequency_hz=437_800_000.0,
            signal_strength_db=-72.0, sunlit=True, sunlit_status="sunlit",
            optical_visible=True)]

    def _ground_station(self):
        return object()

    def _current_jd(self):
        return 2460000.5

    def _star_selection_cached(self, _gs, _jd):
        return _Selection()

    def _planet_positions(self, _jd):
        return {}


def test_snapshot_contains_real_sky_fields_and_no_control_or_recording_surface():
    data = build_sky_snapshot(_Sky())
    assert data["ok"] is True and data["schema"] == SCHEMA
    assert data["read_only"] is True
    assert data["capabilities"] == {"control": False, "recording_upload": False}
    assert data["at_unix"] == (2460000.5 - 2440587.5) * 86400.0
    assert data["view"] == {
        "center_az": 110.0, "center_alt": 35.0,
        "fov_deg": 60.0, "rotation": 0.0,
    }
    assert [s["name"] for s in data["stars"]] == ["Gamma", "Alpha"]
    assert data["objects"][0]["name"] == "ISS"
    assert data["objects"][0]["optical_visible"] is True
    assert data["counts"]["stars_available"] == 3
    assert data["counts"]["stars_above_horizon"] == 2
    assert data["counts"]["stars_below_horizon"] == 1
    assert data["counts"]["stars_omitted"] == 0
    encoded = json.dumps(data)
    for forbidden in ("observer_lat", "observer_lon", "callsign", "iq_samples",
                      "recording_path", "start_recording", "set_frequency"):
        assert forbidden not in encoded


def test_missing_site_is_an_honest_error_not_a_fake_sky():
    sky = _Sky()
    sky._ground_station = lambda: None
    data = build_sky_snapshot(sky)
    assert data["ok"] is False
    assert data["error"] == "site_required"
    assert "stars" not in data


def test_star_budget_keeps_brightest_and_reports_omission():
    data = build_sky_snapshot(_Sky(), max_stars=1)
    assert [s["name"] for s in data["stars"]] == ["Gamma"]
    assert len(data["stars"]) == 1
    assert data["counts"]["stars_available"] == 3
    assert data["counts"]["stars_above_horizon"] == 2
    assert data["counts"]["stars_below_horizon"] == 1
    assert data["counts"]["stars_omitted"] == 1


def _main_window_class():
    tree = ast.parse((_ROOT / "desktop" / "main_window.py").read_text(
        encoding="utf-8"))
    return next(n for n in tree.body
                if isinstance(n, ast.ClassDef) and n.name == "MainWindow")


def test_main_window_caches_on_gui_thread_and_gateway_only_reads_copy():
    cls = _main_window_class()
    methods = {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}
    assert {"_refresh_remote_sky_snapshot", "_device_sky_view"} <= set(methods)
    def calls(method):
        return {ast.unparse(call.func) for call in ast.walk(method)
                if isinstance(call, ast.Call)}

    assert "self._refresh_remote_sky_snapshot" in calls(methods["_on_frame_tick"])
    assert "build_sky_snapshot" in calls(methods["_refresh_remote_sky_snapshot"])
    provider = methods["_device_sky_view"]
    assert "deepcopy" in calls(provider)
    provider_names = {ast.unparse(node) for node in ast.walk(provider)
                      if isinstance(node, (ast.Name, ast.Attribute))}
    assert "self.sky_view" not in provider_names
    assert "build_sky_snapshot" not in calls(provider)


def test_browser_viewer_is_read_only_and_keeps_token_out_of_url():
    html = (_ROOT / "web" / "remote" / "index.html").read_text(encoding="utf-8")
    assert 'method:"GET"' in html
    assert "sessionStorage" in html
    assert "Authorization" in html and "Bearer" in html
    assert 'getJson("/sky")' in html and 'getJson("/status")' in html
    for forbidden in ("/record", "/tune", "/set_site", "start_recording",
                      "URLSearchParams", "location.hash"):
        assert forbidden not in html


@pytest.mark.skipif(shutil.which("node") is None,
                    reason="未安装 node，跳过 JS 行为断言")
def test_status_rows_omit_untrusted_gnss_readings(tmp_path):
    """行为断言：`/status` 的 null/坏读数不会变成「卫星数」「HDOP」两行。

    旧写法 ``satellites !== undefined`` 对 ``null`` 成立，会把「卫星数 null」
    写进面板；HDOP 只判 ``!== null``，0/-0.3 会被写成精度。这里直接跑
    ``renderStatus``，按真实渲染结果判，不钉源码文本。

    同时钉 GNSS 状态行的措辞：``fix`` 缺失不等于「无 fix」，不得替权威端
    断言；旧写法还会把布尔原样写成「已连接 · fix true」。
    """
    html = (_ROOT / "web" / "remote" / "index.html").read_text(encoding="utf-8")

    def _func(name: str, args: str = "value") -> str:
        m = re.search(rf"\n  function {name}\({args}\)\s*\{{.*?\n  \}}\n",
                      html, re.DOTALL)
        assert m is not None, f"未能从 index.html 抽出 {name}"
        return m.group(0).strip("\n")

    script = "\n".join((
        "let captured = null;",
        "const setStatus = (rows) => { captured = rows; };",
        "let status = null;",
        _func("fmtSatellites"), _func("fmtHdop"), _func("renderStatus", args=""),
        """
const cases = [
  {gnss: {connected: true, fix: true, satellites: null, hdop: null}},
  {gnss: {connected: true, fix: true, satellites: 9, hdop: 0.8}},
  {gnss: {connected: true, fix: true, satellites: 3.7, hdop: 0}},
  {gnss: {connected: true, fix: false, satellites: 0, hdop: -0.3}},
  {gnss: {connected: false}},
  {gnss: {connected: true}},
];
const out = cases.map((c) => {
  status = c;
  captured = null;
  renderStatus();
  const pick = (k) => {
    const row = captured.find((r) => r[0] === k);
    return row ? row[1] : null;
  };
  return [pick("卫星数"), pick("HDOP"), pick("GNSS")];
});
process.stdout.write(JSON.stringify(out));
""",
    ))
    script_path = tmp_path / "render_status.js"
    script_path.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(script_path)], capture_output=True,
                          timeout=20)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert json.loads(proc.stdout.decode("utf-8")) == [
        [None, None, "已连接 · 已定位"],   # 缺测：null 不占位（旧写法写出「null」）
        ["9", "0.8", "已连接 · 已定位"],   # 可信读数原样写
        [None, None, "已连接 · 已定位"],   # 3.7 不是整数、HDOP 0 不是精度
        ["0", None, "已连接 · 无 fix"],    # 0 颗卫星合法；明确无 fix 才这么写
        [None, None, "未连接"],            # 未连接：不带旧读数
        [None, None, "已连接"],            # fix 字段缺失：只报在线，不替它断言无 fix
    ]


@pytest.mark.skipif(shutil.which("node") is None,
                    reason="未安装 node，跳过 JS 行为断言")
def test_browser_viewer_formats_only_trusted_readings(tmp_path):
    html = (_ROOT / "web" / "remote" / "index.html").read_text(encoding="utf-8")

    def _func(name: str) -> str:
        m = re.search(rf"\n  function {name}\(value\)\s*\{{.*?\n  \}}\n",
                      html, re.DOTALL)
        assert m is not None, f"未能从 index.html 抽出 {name}"
        return m.group(0).strip("\n")

    funcs = _func("fmtSatellites") + "\n" + _func("fmtHdop")
    script = funcs + """

const cases = [
  [null, null], [9, 0.8], [9.0, 1.0], [3.7, 0.8], [-1, -0.3],
  [0, 0], [true, "0.8"], ["9", "0.8"], [NaN, Infinity],
];
process.stdout.write(JSON.stringify(
  cases.map((c) => [fmtSatellites(c[0]), fmtHdop(c[1])])));
"""
    script_path = tmp_path / "fmt_readings.js"
    script_path.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(script_path)], capture_output=True,
                          timeout=20)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert json.loads(proc.stdout.decode("utf-8")) == [
        ["", ""], ["9", "0.8"], ["9", "1"], ["", "0.8"], ["", ""],
        ["0", ""], ["", ""], ["", ""], ["", ""],
    ]
