# SPDX-License-Identifier: MIT
"""编排器取消：先/中途/重试退避三类取消信号都要落 CANCELLED 且不再执行后续任务。"""
from __future__ import annotations

import threading

from mbdsdr_ai.orchestrator import Orchestrator, TaskStatus


def test_pre_cancelled_runs_nothing_and_reports_cancelled():
    oc = Orchestrator()
    ran = []
    oc.add_task("a", handler=lambda p: ran.append("a"))
    oc.add_task("b", handler=lambda p: ran.append("b"))
    ev = threading.Event()
    ev.set()
    res = oc.execute(cancel_event=ev)
    assert ran == []
    assert res.success is False
    assert res.cancelled is True
    assert res.cancelled_tasks == 2
    assert res.completed_tasks == 0 and res.failed_tasks == 0
    assert all(t.status == TaskStatus.CANCELLED for t in oc.tasks.values())
    d = res.to_dict()
    assert d["cancelled"] is True and d["cancelled_tasks"] == 2


def test_cancel_mid_run_marks_remaining_cancelled():
    oc = Orchestrator()
    ev = threading.Event()
    ran = []

    def first(_p):
        ran.append("a")
        ev.set()
        return "ok"

    oc.add_task("a", handler=first)
    oc.add_task("b", handler=lambda p: ran.append("b"))
    oc.add_task("c", handler=lambda p: ran.append("c"))
    res = oc.execute(cancel_event=ev)
    assert ran == ["a"]
    states = {t.name: t.status for t in oc.tasks.values()}
    assert states["a"] == TaskStatus.COMPLETED
    assert states["b"] == TaskStatus.CANCELLED
    assert states["c"] == TaskStatus.CANCELLED
    assert res.cancelled is True and res.cancelled_tasks == 2
    assert res.completed_tasks == 1
    assert res.success is False
    assert any("已取消" in e for e in res.errors)


def test_cancel_during_retry_backoff_stops_retries():
    oc = Orchestrator()
    attempts = []
    cancelled = {"flag": False}

    def failing(_p):
        attempts.append(1)
        cancelled["flag"] = True  # 第一次失败后请求取消
        raise RuntimeError("boom")

    oc.add_task("flaky", handler=failing, max_retries=3)
    oc.add_task("next", handler=lambda p: attempts.append(2))
    res = oc.execute(cancel_check=lambda: cancelled["flag"])
    assert len(attempts) == 1, "取消后不应继续重试或执行后续任务"
    t = oc.get_task("task_1")
    assert t is not None and t.status == TaskStatus.CANCELLED
    assert "重试退避" in t.error
    assert res.cancelled is True and res.cancelled_tasks == 2
    assert res.failed_tasks == 0


def test_normal_execution_still_success_without_cancel():
    oc = Orchestrator()
    oc.add_task("a", handler=lambda p: "A")
    oc.add_task("b", handler=lambda p: p["_upstream"]["a"] + "B",
                dependencies=["task_1"])
    res = oc.execute()
    assert res.success is True
    assert res.cancelled is False and res.cancelled_tasks == 0
    assert res.completed_tasks == 2
    assert res.results["task_2"] == "AB"
