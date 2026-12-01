# SPDX-License-Identifier: MIT
"""模型链路人工确认条的回归钉扎（2026-12-01）。

背景：``call_from_model`` 对 confirm/hard_gate 写工具要求一次性
``confirm_token``，但桌面此前只给本地能力协商做了确认按钮。模型一调用
``sky_receive`` / ``sky_track`` / ``gimbal_point`` 就被门拒绝，用户看到的
是「失败」，没有「要不要执行」的入口。

本文件钉住四件事：

1. 确认条必须写清「做什么 / 哪台设备或目标 / 持续多久 / 能不能撤回」；
2. 允许 / 拒绝 / 超时三条出口都明确，超时与拒绝都写明「未执行，可重新发起」；
3. 允许后必须走 ``tx_guard`` 签发的一次性 token（不另造放行逻辑），
   token 单次有效、换参数失效；
4. ``sky_*`` 这类长时动作确认后保留卡片：已受理·未完成 → 完成/失败。

反证：删掉 ``pending_confirmations``（确认条不生成）或放宽 token 校验，
对应用例即红。
"""
from __future__ import annotations

import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import confirm_flow  # noqa: E402
from mbdsdr_ai.tool_results import ToolResult  # noqa: E402


def _gated_result(name, args, grade="confirm"):
    return {
        "success": False,
        "content": json.dumps({"error": "manual_gate_required",
                               "gated": True, "grade": grade},
                              ensure_ascii=False),
        "tool_name": name,
        "args": dict(args),
        "latency_ms": 1.0,
        "error": "manual_gate_required",
        "data": {"gated": True, "grade": grade,
                 "reason": "manual_gate_required"},
    }


def _call(name, args):
    return {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}


# ---------------------------------------------------------------------------
# 1. 说明四件事
# ---------------------------------------------------------------------------

def test_confirmation_describes_what_target_duration_and_undo():
    info = confirm_flow.describe_confirmation(
        "sky_receive_satellite", {"satellite_name": "NOAA 19"})
    assert "接收" in info["what"]
    assert "NOAA 19" in info["target"]
    assert "过境" in info["duration"]
    assert "可撤回" in info["undo"] and "停止" in info["undo"]
    assert info["grade"] == "confirm"
    assert info["timeout_s"] > 0


def test_gimbal_point_declares_physical_motion_cannot_be_undone():
    info = confirm_flow.describe_confirmation(
        "gimbal_point", {"azimuth": 90.0, "elevation": 20.0})
    assert "方位 90.0°" in info["target"] and "仰角 20.0°" in info["target"]
    assert "单次" in info["duration"]
    assert "不能倒回" in info["undo"]


def test_unknown_target_is_stated_not_guessed():
    info = confirm_flow.describe_confirmation("sky_track_satellite", {})
    assert "未显式指定" in info["target"]
    assert info["duration"] and info["undo"]


# ---------------------------------------------------------------------------
# 2. 只把被门拦下的调用变成确认条；三条出口明确
# ---------------------------------------------------------------------------

def test_pending_confirmations_only_picks_gated_results():
    calls = [_call("sky_receive_satellite", {"satellite_name": "NOAA 19"}),
             _call("sdr_status", {})]
    results = [_gated_result("sky_receive_satellite",
                             {"satellite_name": "NOAA 19"}),
               {"success": True, "content": "ok", "tool_name": "sdr_status",
                "args": {}, "data": {}, "error": ""}]
    pending = confirm_flow.pending_confirmations(calls, results)
    assert len(pending) == 1
    assert pending[0]["tool"] == "sky_receive_satellite"
    assert pending[0]["target"] == "目标卫星：NOAA 19"


def test_gated_step_card_is_waiting_not_failed():
    """回退点：步骤卡把 gated 画成 FAIL 即红（用户会以为「被拒绝」）。"""
    import ai_steps

    calls = [_call("sky_receive_satellite", {"satellite_name": "NOAA 19"})]
    results = [_gated_result("sky_receive_satellite",
                             {"satellite_name": "NOAA 19"})]
    step = ai_steps.steps_from_chat(calls, results)[0]
    assert step.status == ai_steps.STATUS_GATED
    assert step.status != ai_steps.STATUS_FAILED


def test_non_gated_result_produces_no_confirmation():
    calls = [_call("sdr_status", {})]
    results = [{"success": True, "content": "ok", "tool_name": "sdr_status",
                "args": {}, "data": {}, "error": ""}]
    assert confirm_flow.pending_confirmations(calls, results) == []


class _Issuer:
    def __init__(self):
        self.calls = []

    def __call__(self, tool, args):
        self.calls.append((tool, dict(args)))
        return "tok-" + str(len(self.calls))


def test_reject_and_timeout_never_issue_token_or_execute():
    issuer = _Issuer()
    executed = []
    clock = [1000.0]
    ctrl = confirm_flow.ConfirmController(
        issue_token=issuer,
        execute=lambda rec: executed.append(rec),
        timeout_s=5.0,
        now=lambda: clock[0],
    )
    rec = ctrl.ingest(
        [_call("sky_receive_satellite", {"satellite_name": "NOAA 19"})],
        [_gated_result("sky_receive_satellite",
                       {"satellite_name": "NOAA 19"})])[0]

    ctrl.reject(rec.request_id)
    assert rec.status == confirm_flow.STATUS_REJECTED
    assert "未执行" in rec.status_text() and "重新发起" in rec.status_text()
    assert issuer.calls == [] and executed == []

    rec2 = ctrl.ingest(
        [_call("gimbal_point", {"azimuth": 10, "elevation": 5})],
        [_gated_result("gimbal_point", {"azimuth": 10, "elevation": 5},
                       grade="hard_gate")])[0]
    clock[0] += 6.0
    expired = ctrl.expire_due()
    assert rec2 in expired
    assert rec2.status == confirm_flow.STATUS_EXPIRED
    assert "未执行" in rec2.status_text() and "重新发起" in rec2.status_text()
    assert issuer.calls == [] and executed == []


def test_allow_issues_one_token_executes_once_and_keeps_accepted_state():
    issuer = _Issuer()
    executed = []
    holder = {}

    def execute(rec):
        executed.append(rec)
        holder["ctrl"].record_result(rec.request_id, {
            "success": True, "content": "已受理（ACCEPTED）",
            "tool_name": rec.tool, "args": rec.args, "error": "",
            "data": {"status": "ACCEPTED", "completed": False,
                     "action_id": "sky-7"},
        })

    ctrl = confirm_flow.ConfirmController(
        issue_token=issuer, execute=execute)
    holder["ctrl"] = ctrl
    rec = ctrl.ingest(
        [_call("sky_track_satellite", {"satellite_name": "NOAA 19"})],
        [_gated_result("sky_track_satellite",
                       {"satellite_name": "NOAA 19"})])[0]

    ctrl.allow(rec.request_id)
    assert len(issuer.calls) == 1
    assert issuer.calls[0][0] == "sky_track_satellite"
    assert len(executed) == 1 and executed[0] is rec
    assert rec.token == "tok-1"
    assert rec.status == confirm_flow.STATUS_ACCEPTED
    assert "已受理·未完成" in rec.status_text()
    assert rec.action_id == "sky-7"

    ctrl.record_action_result("sky-7", {
        "action_id": "sky-7", "action": {"action": "track"},
        "ok": True, "status": "DONE"})
    assert rec.status == confirm_flow.STATUS_COMPLETED
    assert "已完成" in rec.status_text()


def test_gate_rejection_returns_card_to_pending_not_success():
    issuer = _Issuer()
    holder = {}

    def execute(rec):
        holder["ctrl"].record_result(rec.request_id, {
            "success": False, "content": "token 已被消费",
            "tool_name": rec.tool, "args": rec.args,
            "error": "manual_gate_required",
            "data": {"gated": True, "reason": "gate_token_used"},
        })

    ctrl = confirm_flow.ConfirmController(
        issue_token=issuer, execute=execute)
    holder["ctrl"] = ctrl
    rec = ctrl.ingest(
        [_call("sky_receive_satellite", {"satellite_name": "NOAA 19"})],
        [_gated_result("sky_receive_satellite",
                       {"satellite_name": "NOAA 19"})])[0]
    ctrl.allow(rec.request_id)
    assert rec.status == confirm_flow.STATUS_PENDING
    assert rec.token == ""
    assert "等待确认" in rec.status_text()


# ---------------------------------------------------------------------------
# 3. 真 token 门：一次性、绑动作摘要
# ---------------------------------------------------------------------------

@pytest.fixture()
def clean_gate(tmp_path, monkeypatch):
    from mbdsdr_ai.tx_guard import reset_tx_audit, reset_tx_gate
    monkeypatch.setenv("MBDSDR_TX_AUDIT_PATH",
                       str(tmp_path / "tx_audit.jsonl"))
    reset_tx_audit()
    reset_tx_gate()
    yield
    reset_tx_gate()


_PROBE = "confirm_bar_probe"


@pytest.fixture()
def probe_agent():
    from mbdsdr_ai import AgentConfig, MBDSDRAgent
    agent = MBDSDRAgent(AgentConfig(api_key=""))
    hits = []

    def handler(args):
        hits.append(dict(args))
        return ToolResult(success=True, content="probe ok")

    agent.tool_registry.register(
        _PROBE, "确认条 token 门探针",
        {"type": "object",
         "properties": {"frequency_hz": {"type": "number"}},
         "required": ["frequency_hz"]},
        handler, write=True)
    return agent, hits


def test_confirmed_execution_uses_real_gate_token_once(clean_gate, probe_agent):
    """允许执行必须走 tx_guard；token 消费一次后重放被拒（放宽校验即红）。"""
    from mbdsdr_ai.tx_guard import issue_confirmation

    agent, hits = probe_agent
    args = {"frequency_hz": 100_000_000}
    holder = {}

    def execute(rec):
        call = {
            "id": "replay", "type": "function",
            "function": {"name": rec.tool,
                         "arguments": json.dumps({**rec.args,
                                                  "confirm_token": rec.token})},
        }
        result = agent.tool_registry.call_from_model(call)
        holder["ctrl"].record_result(rec.request_id, result.to_dict())

    ctrl = confirm_flow.ConfirmController(
        issue_token=lambda tool, a: issue_confirmation(
            tool, a, source="test"),
        execute=execute)
    holder["ctrl"] = ctrl
    rec = ctrl.ingest(
        [_call(_PROBE, args)],
        [_gated_result(_PROBE, args, grade="hard_gate")])[0]
    ctrl.allow(rec.request_id)

    assert rec.status == confirm_flow.STATUS_COMPLETED
    assert hits == [args], "有效 token 应真正执行一次，且 handler 不收 token"

    token = rec.token
    replay = agent.tool_registry.call_from_model({
        "id": "again", "type": "function",
        "function": {"name": _PROBE,
                     "arguments": json.dumps({**args,
                                              "confirm_token": token})},
    })
    assert replay.success is False
    assert replay.data.get("reason") == "gate_token_used"
    assert hits == [args], "一次性 token 不得复用"


def test_token_issued_for_one_action_does_not_authorize_another(clean_gate, probe_agent):
    from mbdsdr_ai.tx_guard import issue_confirmation

    agent, hits = probe_agent
    token = issue_confirmation(_PROBE, {"frequency_hz": 100_000_000},
                               source="test")
    wrong = agent.tool_registry.call_from_model({
        "id": "wrong", "type": "function",
        "function": {"name": _PROBE,
                     "arguments": json.dumps(
                         {"frequency_hz": 101_000_000,
                          "confirm_token": token})},
    })
    assert wrong.success is False
    assert wrong.data.get("reason") == "gate_action_mismatch"
    assert hits == [], "换参数重放不得执行"


def test_sky_action_flows_from_gated_to_completed_through_real_tools(clean_gate):
    """模型链路真闭环：gated → 确认 token → ACCEPTED → 排水结果 → 完成。"""
    from mbdsdr_ai import AgentConfig, MBDSDRAgent
    from mbdsdr_ai.sky_actions import _reset_sky_bus_for_tests, get_sky_bus
    from mbdsdr_ai.tx_guard import issue_confirmation

    _reset_sky_bus_for_tests()
    bus = get_sky_bus()
    executed = []

    def executor(action):
        executed.append(dict(action))
        return {"ok": True, "status": "DONE", "reason": "跟踪已启动"}

    bus.executor = executor
    try:
        agent = MBDSDRAgent(AgentConfig(api_key=""))
        call = _call("sky_track_satellite", {"satellite_name": "NOAA 19"})
        gated = agent.tool_registry.call_from_model({
            "id": "g1", "type": "function",
            "function": {"name": "sky_track_satellite",
                         "arguments": json.dumps(
                             {"satellite_name": "NOAA 19"})},
        })
        assert gated.success is False and gated.data.get("gated") is True
        assert bus.pending() == 0, "未确认不得入队"

        holder = {}

        def execute(rec):
            result = agent.tool_registry.call_from_model({
                "id": "g2", "type": "function",
                "function": {"name": rec.tool,
                             "arguments": json.dumps(
                                 {**rec.args, "confirm_token": rec.token})},
            })
            holder["ctrl"].record_result(rec.request_id, result.to_dict())

        ctrl = confirm_flow.ConfirmController(
            issue_token=lambda t, a: issue_confirmation(t, a, source="test"),
            execute=execute)
        holder["ctrl"] = ctrl
        rec = ctrl.ingest([call], [gated.to_dict()])[0]
        ctrl.allow(rec.request_id)

        assert rec.status == confirm_flow.STATUS_ACCEPTED
        assert rec.action_id and bus.pending() == 1
        drained = bus.drain()
        assert drained and executed
        ctrl.record_action_result(drained[0]["action_id"], drained[0])
        assert rec.status == confirm_flow.STATUS_COMPLETED
        assert "已完成" in rec.status_text()
    finally:
        bus.executor = None
        _reset_sky_bus_for_tests()


# ---------------------------------------------------------------------------
# 4. Qt 集成：确认条卡片与状态流转
# ---------------------------------------------------------------------------

def test_ai_panel_renders_confirmation_card_and_updates_status():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
    from ai_panel import AIPanel

    app = QApplication.instance() or QApplication(sys.argv[:1])
    panel = AIPanel()
    try:
        calls = [_call("sky_receive_satellite",
                       {"satellite_name": "NOAA 19"})]
        results = [_gated_result("sky_receive_satellite",
                                 {"satellite_name": "NOAA 19"})]
        panel._on_ai_finished({
            "content": "", "tool_calls": calls, "tool_results": results,
            "latency_ms": 5.0,
        })
        records = panel._model_confirm.pending()
        assert len(records) == 1
        rec = records[0]
        card = panel._model_confirm_cards[rec.request_id]
        texts = " ".join(w.text() for w in card.findChildren(QLabel))
        assert "NOAA 19" in texts and "持续时间" in texts and "能否撤回" in texts
        buttons = [b.text() for b in card.findChildren(QPushButton)]
        assert "允许执行" in buttons and "拒绝" in buttons

        # 允许：注入可预测的签发/执行，验证卡片进入「已受理·未完成」。
        panel._model_confirm._issue_token = lambda tool, a: "tok-ui"
        def _execute(record):
            panel._model_confirm.record_result(record.request_id, {
                "success": True, "content": "已受理",
                "tool_name": record.tool, "args": record.args, "error": "",
                "data": {"status": "ACCEPTED", "completed": False,
                         "action_id": "sky-ui"},
            })
        panel._model_confirm._execute = _execute
        panel._confirm_allow(rec.request_id)
        assert rec.status == confirm_flow.STATUS_ACCEPTED
        status_label = panel._model_confirm_status[rec.request_id]
        assert "已受理·未完成" in status_label.text()

        # 执行结果回填：卡片保留并变成已完成。
        panel.append_sky_action_result({
            "action_id": "sky-ui", "action": {"action": "receive"},
            "ok": True, "status": "DONE"})
        assert rec.status == confirm_flow.STATUS_COMPLETED
        assert "已完成" in status_label.text()
        assert panel._model_confirm_cards[rec.request_id] is card
    finally:
        panel.deleteLater()
        app.processEvents()
