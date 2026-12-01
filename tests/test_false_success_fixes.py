# SPDX-License-Identifier: MIT
"""「失败仍返回成功」四类缺陷的回归钉扎（2026-12-01）。

对应 audit/desktop-audit.md 第 6 章与第 7 章：

1. 七条确定性假成功：``sdr_connect_hardware`` / ``radio_set_frequency`` /
   ``radio_set_mode`` / ``radio_ptt`` / ``gimbal_connect`` / ``gimbal_point`` /
   ``gimbal_track_satellite``——失败必须 ``success=False``，并在正文写清
   「未做成什么」「现在能做什么」；``radio_ptt`` 失败不得出现「发射 (TX)」。
2. ``sky_*`` 执行前只回「已受理(ACCEPTED)」，不得冒充已完成；执行结果经
   监听器回灌（不丢给定时器），失败落到对话。
3. 成败判定只认 ``tool_success``，缺 ``success`` 字段=未判定，不派生成功。
4. 确认门按工具等级判定：``sky_*`` / ``sdr_preconnect`` 被覆盖；无 API Key
   的本地协商不再用名字正则放过 ``gimbal_point`` / ``mount_slew`` /
   ``sky_receive_satellite``。

反证：把任一条修复回退，对应测试即红（每个用例 docstring 写明回退点）。
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
_DESKTOP = os.path.join(_ROOT, "desktop")
if _DESKTOP not in sys.path:
    sys.path.insert(0, _DESKTOP)

import pytest  # noqa: E402

import ai_steps  # noqa: E402
from mbdsdr_ai import sdr_tools  # noqa: E402
from mbdsdr_ai import AgentConfig, MBDSDRAgent  # noqa: E402
from mbdsdr_ai.sky_actions import (  # noqa: E402
    SkyActionBus, _reset_sky_bus_for_tests, get_sky_bus,
)
from mbdsdr_ai.tool_registry import (  # noqa: E402
    WRITE_TOOL_GRADE_CONFIRM, WRITE_TOOL_GRADE_HARD_GATE,
    WRITE_TOOL_GRADE_LOW_RISK, write_tool_grade,
)


@pytest.fixture(scope="module")
def agent():
    # 天空动作总线是进程级单例：先重置，保证 agent 捕获的总线与测试取到同一个。
    _reset_sky_bus_for_tests()
    return MBDSDRAgent(AgentConfig(api_key=""))


def _call(agent, name, args=None):
    return agent.tool_registry.call(name, dict(args or {}))


# ---------------------------------------------------------------------------
# 1. 七条确定性假成功
# ---------------------------------------------------------------------------

class _FakeHardwareManager:
    def __init__(self, payload):
        self.payload = payload

    def connect_sdr(self, device):
        return dict(self.payload)


def test_connect_hardware_failure_is_failure(agent, monkeypatch):
    """回退点：handler 改回 ``ToolResult(success=True, content=...)`` 即红。"""
    import mbdsdr_ai.hal as hal

    monkeypatch.setattr(hal, "HardwareManager", lambda: _FakeHardwareManager(
        {"success": False, "error": "device busy"}))
    r = _call(agent, "sdr_connect_hardware", {"device": "driver=rtlsdr"})
    assert r.success is False
    assert "status: failed" not in r.content.lower()  # 中文正文
    assert "失败" in r.content
    assert "未做成" in r.content and "现在能做" in r.content
    assert "device busy" in r.error


def test_connect_hardware_success_stays_success(agent, monkeypatch):
    import mbdsdr_ai.hal as hal

    monkeypatch.setattr(hal, "HardwareManager", lambda: _FakeHardwareManager(
        {"success": True, "device": "rtl-sdr", "tx": False}))
    r = _call(agent, "sdr_connect_hardware", {"device": "driver=rtlsdr"})
    assert r.success is True


class _FakeRadio:
    def __init__(self, ok):
        self.ok = ok
        self.calls = []

    def set_frequency(self, hz):
        self.calls.append(("freq", hz))
        return self.ok

    def set_mode(self, mode):
        self.calls.append(("mode", mode))
        return self.ok

    def set_ptt(self, on):
        self.calls.append(("ptt", on))
        return self.ok


@pytest.fixture()
def fake_radio(monkeypatch):
    def _install(ok):
        radio = _FakeRadio(ok)
        monkeypatch.setattr(sdr_tools, "_radio_instance", radio)
        return radio
    return _install


def test_radio_set_frequency_failure_is_failure(agent, fake_radio):
    """回退点：``radio.set_frequency`` 返回值被忽略、正文恒「已设置」即红。"""
    radio = fake_radio(False)
    r = _call(agent, "radio_set_frequency", {"frequency_hz": 14_074_000})
    assert radio.calls == [("freq", 14_074_000)]
    assert r.success is False
    assert "未改频" in r.content and "未做成" in r.content
    assert "现在能做" in r.content


def test_radio_set_mode_failure_is_failure(agent, fake_radio):
    fake_radio(False)
    r = _call(agent, "radio_set_mode", {"mode": "USB"})
    assert r.success is False
    assert "未改模式" in r.content
    assert "现在能做" in r.content


def test_radio_ptt_failure_never_claims_tx(agent, fake_radio):
    """回退点：PTT 失败仍写「状态: 发射 (TX)」即红（最危险的假成功）。"""
    radio = fake_radio(False)
    r = _call(agent, "radio_ptt", {"state": "on"})
    assert radio.calls == [("ptt", True)]
    assert r.success is False
    assert "发射 (TX)" not in r.content
    assert "未发射" in r.content
    assert "未做成" in r.content and "现在能做" in r.content


def test_radio_ptt_success_reports_tx(agent, fake_radio):
    fake_radio(True)
    r = _call(agent, "radio_ptt", {"state": "on"})
    assert r.success is True
    assert "发射 (TX)" in r.content


class _Status:
    connected = False
    backend_info = "Hamlib rotctld 127.0.0.1:4533"


class _FakeGimbal:
    def __init__(self, dispatched=True, aligned=False):
        self.dispatched = dispatched
        self.aligned = aligned

    def use_manual(self):
        return SimpleNamespace(connected=True, backend_info="人工模式")

    def use_board(self):
        return _Status()

    def use_rotctld(self, host, port):
        return _Status()

    def _result(self, az, el):
        return {
            "backend": "manual" if not self.dispatched else "rotctld",
            "target_az": az, "target_el": el,
            "current_az": az, "current_el": el,
            "az_error_deg": 0.0 if self.aligned else 45.0,
            "el_error_deg": 0.0 if self.aligned else 30.0,
            "dispatched": self.dispatched,
            "aligned": self.aligned,
            "guidance": "请人工转动到方位 0°",
            "error": "" if self.dispatched else "manual 模式不自动下发指令",
        }

    def point_to(self, az, el):
        return self._result(az, el)

    def point_to_satellite(self, az, el, bw):
        r = self._result(az, el)
        r["beamwidth_deg"] = bw
        return r


@pytest.fixture()
def fake_gimbal(monkeypatch):
    def _install(controller):
        monkeypatch.setattr(sdr_tools, "_GIMBAL_CONTROLLER", controller)
        return controller
    return _install


def test_gimbal_connect_failure_is_failure(agent, fake_gimbal):
    """回退点：``use_rotctld`` 未连上仍返回绿色成功卡即红。"""
    fake_gimbal(_FakeGimbal())
    r = _call(agent, "gimbal_connect", {"mode": "rotctld"})
    assert r.success is False
    assert "未做成" in r.content and "现在能做" in r.content


def test_gimbal_point_not_dispatched_is_failure(agent, fake_gimbal):
    """回退点：manual/离线时仍 ``success=True`` 并把引导文本当成功即红。"""
    fake_gimbal(_FakeGimbal(dispatched=False))
    r = _call(agent, "gimbal_point", {"azimuth": 90.0, "elevation": 20.0})
    assert r.success is False
    assert "未做成" in r.content and "现在能做" in r.content
    assert r.data["aligned"] is False


def test_gimbal_point_dispatched_reports_alignment_separately(agent, fake_gimbal):
    fake_gimbal(_FakeGimbal(dispatched=True, aligned=False))
    r = _call(agent, "gimbal_point", {"azimuth": 90.0, "elevation": 20.0})
    assert r.success is True          # 指令已下发
    assert r.data["aligned"] is False  # 但还没对准，两者不混


def test_gimbal_track_not_dispatched_is_failure(agent, fake_gimbal):
    fake_gimbal(_FakeGimbal(dispatched=False))
    r = _call(agent, "gimbal_track_satellite",
              {"sat_azimuth": 120.0, "sat_elevation": 30.0})
    assert r.success is False
    assert "未做成" in r.content


# ---------------------------------------------------------------------------
# 2. sky_*：已受理 vs 已完成；结果不丢；失败落到对话
# ---------------------------------------------------------------------------

def test_sky_bus_enqueue_is_accepted_not_completed():
    """回退点：``enqueue`` 改回返回 ``QUEUED`` / 冒充完成即红。"""
    bus = SkyActionBus(executor=lambda a: {"ok": True, "status": "DONE"})
    accepted = bus.enqueue({"action": "track", "satellite": "NOAA 19"})
    assert accepted["status"] == "ACCEPTED"
    assert accepted["accepted"] is True and accepted["completed"] is False
    done = bus.drain()[0]
    assert done["status"] == "DONE" and done["action_id"] == accepted["action_id"]
    assert bus.result_for(accepted["action_id"])["status"] == "DONE"


def test_sky_bus_result_reaches_listener_even_on_failure():
    """回退点：``drain`` 返回值被定时器丢弃、不通知监听者即红。"""
    received = []
    bus = SkyActionBus(executor=lambda a: {
        "ok": False, "status": "REFUSED", "reason": "缺观测站"})
    bus.add_listener(received.append)
    bus.enqueue({"action": "receive", "satellite": "NOAA 19"})
    bus.drain()
    assert received and received[0]["ok"] is False
    assert "缺观测站" in received[0]["reason"]


def test_sky_tool_result_is_accepted_status(agent):
    """回退点：``_enqueue`` 改回成功文案 / 不带 ACCEPTED 数据即红。"""
    bus = get_sky_bus()
    bus.executor = lambda a: {"ok": True, "status": "DONE"}
    try:
        r = _call(agent, "sky_track_satellite",
                  {"satellite_name": "NOAA 19", "on": True})
        assert r.success is True
        assert r.data["status"] == "ACCEPTED"
        assert r.data["completed"] is False
        assert "尚未执行" in r.content
    finally:
        bus.drain()          # 清掉测试入队的动作，避免跨用例串扰
        bus.executor = None


def test_accepted_step_card_is_not_green_success():
    """步骤卡必须把已受理标成 accepted，而不是 success。"""
    calls = [{"name": "sky_receive_satellite", "arguments": "{}"}]
    results = [{
        "success": True, "content": "已受理（ACCEPTED，尚未执行）",
        "tool_name": "sky_receive_satellite", "args": {},
        "latency_ms": 1.0, "error": "", "truncated": False,
        "data": {"status": "ACCEPTED", "completed": False}, "next_step": "",
    }]
    steps = ai_steps.steps_from_chat(calls, results)
    assert steps[0].status == ai_steps.STATUS_ACCEPTED


def test_sky_action_failure_lands_in_conversation():
    """回退点：主窗口只写状态栏、不调用对话回灌即红。"""
    from main_window import MainWindow

    class _Bar:
        def __init__(self):
            self.msgs = []

        def showMessage(self, msg, sev=0):
            self.msgs.append((msg, sev))

    class _Panel:
        def __init__(self):
            self.received = []

        def append_sky_action_result(self, result):
            self.received.append(result)

    bar, panel = _Bar(), _Panel()
    stub = SimpleNamespace(ai_panel=panel, statusBar=lambda: bar)
    MainWindow._notify_sky_action_result(stub, {
        "action": {"action": "receive"}, "ok": False,
        "status": "REFUSED", "reason": "缺观测站，接收未启动"})
    assert panel.received and panel.received[0]["ok"] is False
    assert any("未完成" in m for m, _ in bar.msgs)


# ---------------------------------------------------------------------------
# 3. 成败判据唯一入口
# ---------------------------------------------------------------------------

def test_missing_success_field_is_not_a_success():
    """``tool_success`` 对无 success 字段返回 None（未判定），不得派生成成功。"""
    from mbdsdr_ai.tool_results import ToolResult, tool_success

    assert tool_success({"content": "ok", "error": ""}) is None
    assert tool_success(ToolResult(False, "失败")) is False


# ---------------------------------------------------------------------------
# 4. 确认门按工具等级判定
# ---------------------------------------------------------------------------

def test_sky_and_preconnect_are_write_tools_by_grade(agent):
    """回退点：``is_write_tool`` 只认名字表、忽略显式分级即红。"""
    expected = {
        "sky_look_at": WRITE_TOOL_GRADE_LOW_RISK,
        "sky_tune_satellite": WRITE_TOOL_GRADE_LOW_RISK,
        "sky_track_satellite": WRITE_TOOL_GRADE_CONFIRM,
        "sky_receive_satellite": WRITE_TOOL_GRADE_CONFIRM,
        "sky_gimbal_follow": WRITE_TOOL_GRADE_HARD_GATE,
        "sdr_preconnect": WRITE_TOOL_GRADE_LOW_RISK,
    }
    for name, grade in expected.items():
        assert agent.tool_registry.is_write_tool(name) is True, name
        assert write_tool_grade(name) == grade, name


def test_model_channel_refuses_sky_receive_without_token(agent):
    """模型通道调用 sky_receive_satellite 无 token 时必须先拒、不执行。"""
    bus = get_sky_bus()
    bus.executor = lambda a: {"ok": True, "status": "DONE"}
    try:
        r = agent.tool_registry.call_from_model({
            "id": "c1", "type": "function",
            "function": {"name": "sky_receive_satellite",
                         "arguments": '{"satellite_name": "NOAA 19"}'},
        })
        assert r.success is False
        assert r.data.get("gated") is True
        assert r.data.get("grade") == WRITE_TOOL_GRADE_CONFIRM
        assert bus.pending() == 0, "未授权的天空动作不得入队执行"
    finally:
        bus.executor = None
        _reset_sky_bus_for_tests()


def test_local_bridge_gates_physical_tools_by_grade():
    """无 API Key 的本地协商：物理动作必须 gated，不能靠名字正则漏过。

    回退点：``LocalAgentBridge._is_gated`` 改回 ``_GATED_PAT`` 正则即红
    （gimbal_point/mount_slew 名字不含 set/tune/start）。
    """
    from local_agent_bridge import LocalAgentBridge, STATUS_GATED

    bridge = LocalAgentBridge(MBDSDRAgent(AgentConfig(api_key="")))
    for name in ("gimbal_point", "mount_slew", "sky_receive_satellite"):
        out = bridge.handle("测试确认门", only_tool=name, only_args={})
        assert out["status"] == STATUS_GATED, (name, out["status"])
        card = out["cards"][0]
        assert card["confirm_tool"] == name
        assert out["tasks"] == [], f"{name} 未确认就产生了已执行任务"


def test_local_bridge_still_executes_read_only_tool():
    from local_agent_bridge import LocalAgentBridge, STATUS_OK

    bridge = LocalAgentBridge(MBDSDRAgent(AgentConfig(api_key="")))
    out = bridge.handle("现在设备什么状态")
    assert out["status"] == STATUS_OK
    assert out["cards"][0]["tool"] == "sdr_status"
