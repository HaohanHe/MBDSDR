# SPDX-License-Identifier: MIT
"""P1-06 真实 provider 回归台的离线契约测试（不联网、不执行工具）。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ai_intent_regression as reg  # noqa: E402


def _definition(name):
    return {"type": "function", "function": {
        "name": name, "description": name,
        "parameters": {"type": "object", "properties": {}},
    }}


class FakeManager:
    def __init__(self, final):
        self.final = final
        self.calls = []

    def chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        yield self.final


def test_live_evaluation_reads_tool_calls_without_executing(monkeypatch):
    monkeypatch.setattr("mbdsdr_ai.tool_budget.select_tools",
                        lambda *args, **kwargs: SimpleNamespace(
                            kept_names=["sat_pass_predict"]))
    manager = FakeManager({
        "done": True, "success": True, "model": "fake-model",
        "tool_calls": [{"function": {"name": "sat_pass_predict",
                                      "arguments": "{}"}}],
        "usage": {"total_tokens": 42}, "latency_ms": 12.0,
    })
    report = reg.evaluate_live_cases(
        [{"id": "sky-01", "category": "sky", "request": "ISS 过境？",
          "expect_kept": ["sat_pass_predict"], "forbid_kept": ["sdr_record_start"]}],
        [_definition("sat_pass_predict"), _definition("sdr_record_start")],
        manager, 8192, system_prompt="system",
    )
    assert report["accuracy"] == 1.0
    assert report["transport_failures"] == 0
    assert report["threshold_policy"] == "informational_only"
    assert report["cases"][0]["usage_present"] is True
    assert len(manager.calls) == 1
    assert manager.calls[0]["tool_choice"] == "auto"
    assert [tool["function"]["name"] for tool in manager.calls[0]["tools"]] == [
        "sat_pass_predict"]


def test_live_transport_failure_is_not_selection_success(monkeypatch):
    monkeypatch.setattr("mbdsdr_ai.tool_budget.select_tools",
                        lambda *args, **kwargs: SimpleNamespace(kept_names=[]))
    manager = FakeManager({"done": True, "success": False, "tool_calls": [],
                           "usage": {}, "error_code": "llm_timeout"})
    report = reg.evaluate_live_cases(
        [{"id": "x", "category": "sky", "request": "x",
          "expect_kept": [], "forbid_kept": []}],
        [], manager, 8192)
    assert report["transport_failures"] == 1
    assert report["accuracy"] == 0.0
    assert report["cases"][0]["selection_ok"] is False


def test_forbidden_model_call_is_reported(monkeypatch):
    monkeypatch.setattr("mbdsdr_ai.tool_budget.select_tools",
                        lambda *args, **kwargs: SimpleNamespace(kept_names=[]))
    manager = FakeManager({
        "done": True, "success": True,
        "tool_calls": [{"function": {"name": "sdr_record_start"}}],
        "usage": {},
    })
    report = reg.evaluate_live_cases(
        [{"id": "x", "category": "sky", "request": "x",
          "expect_kept": [], "forbid_kept": ["sdr_record_start"]}],
        [], manager, 8192)
    assert report["cases"][0]["forbidden_called"] == ["sdr_record_start"]
    assert report["accuracy"] == 0.0


def test_cancel_probe_closes_stream_after_first_delta():
    closed = []

    class Stream:
        def __iter__(self):
            yield {"delta": "夜"}
            yield {"done": True, "success": True}

        def close(self):
            closed.append(True)

    class Manager:
        def chat_stream(self, **kwargs):
            return Stream()

    result = reg._probe_client_cancel(Manager())
    assert result["client_cancelled"] is True
    assert result["partial_chars"] == 1
    assert closed == [True]


def test_report_url_strips_credentials_and_query():
    assert reg._safe_base_url(
        "https://user:secret@example.com/v1?token=secret#x"
    ) == "https://example.com/v1"


def test_nested_report_fields_redact_api_key():
    report = {"error": "bad secret-key", "cases": [{"content": "secret-key"}]}
    assert reg._redact_object(report, "secret-key") == {
        "error": "bad <redacted>", "cases": [{"content": "<redacted>"}]}


def test_live_flags_require_explicit_live_opt_in():
    with pytest.raises(SystemExit) as caught:
        reg.main(["--api-key-file", "does-not-exist"])
    assert caught.value.code == 2
