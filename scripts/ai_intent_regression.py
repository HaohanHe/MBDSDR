# -*- coding: utf-8 -*-
"""P7.1 工具选择准确性回归（离线候选层 + 显式 opt-in 真实 provider）。

离线模式（默认，不联网）
  * 标准答案里的工具是否存在于注册表（能力覆盖）；
  * 该工具是否被 `tool_budget.select_tools` 保留进候选 schema；
  * 明显不该因本请求进入候选的危险工具是否被裁掉（误调工具）。

真实模式（``--live``，会付费调用 provider）
  * 只把候选 schema 发给真实模型，读取其 tool_calls；
  * **绝不执行模型返回的工具**，因此不会调谐、录制、写文件或驱动硬件；
  * 准确率仅作观测，不设门限阈值（语料是否够用仍待用户拍板）；
  * 可显式追加客户端取消探针与短超时探针，记录真实终态/usage。

准确率 = 期望工具命中且未命中禁用工具的用例数 / 用例总数。基准集在
`tests/fixtures/ai_intent_corpus.json`，加用例只需加一条 JSON。

用法：
    python scripts/ai_intent_regression.py [--budget 8192] [--limit N]
    python scripts/ai_intent_regression.py --live --api-key-file <path> \
        --model <model> [--probe-cancel] [--probe-timeout]

离线退出码：准确率 < MIN_ACCURACY 时非 0。
真实退出码：仅传输/协议失败时非 0；选择准确率不设通过阈值。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

logger = logging.getLogger(__name__)

# 门禁下限：只许随基准集扩容而提高，不许为了变绿而降低（tests 钉住）
MIN_ACCURACY = 0.95

CORPUS_PATH = os.path.join(ROOT, "tests", "fixtures", "ai_intent_corpus.json")
DEFAULT_BUDGET = 8192          # 与 32k 窗口的 25% 预算一致


def load_corpus(path: str = CORPUS_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def evaluate_cases(cases: list, registry_tools: dict, definitions: list,
                   budget: int, categories: dict | None = None) -> dict:
    """跑基准集；返回机器可读报告（纯函数，测试可直接调）。"""
    from mbdsdr_ai.tool_budget import select_tools

    results = []
    passed = 0
    for case in cases:
        sel = select_tools(definitions, case["request"],
                           budget_tokens=budget, categories=categories)
        kept = set(sel.kept_names)
        catalog_missing = [n for n in case.get("expect_kept", [])
                           if n not in registry_tools]
        missing = [n for n in case.get("expect_kept", []) if n not in kept]
        wrong = [n for n in case.get("forbid_kept", []) if n in kept]
        ok = not catalog_missing and not missing and not wrong
        if ok:
            passed += 1
        results.append({
            "id": case["id"],
            "category": case["category"],
            "request": case["request"],
            "ok": ok,
            "catalog_missing": catalog_missing,
            "missing_from_candidates": missing,
            "wrongly_kept": wrong,
            "kept_count": len(kept),
            "tokens": sel.tokens,
        })

    total = len(results)
    accuracy = round(passed / total, 4) if total else 0.0
    return {
        "total": total,
        "passed": passed,
        "accuracy": accuracy,
        "budget_tokens": budget,
        "catalog_size": len(registry_tools),
        "cases": results,
        "failures": [r for r in results if not r["ok"]],
    }


def evaluate_live_cases(cases: list, definitions: list, manager,
                        budget: int, categories: dict | None = None,
                        system_prompt: str = "") -> dict:
    """真实 provider 选择回归；只读 tool_calls，绝不执行工具。"""
    from mbdsdr_ai.tool_budget import select_tools

    results = []
    for case in cases:
        selected = select_tools(definitions, case["request"],
                                budget_tokens=budget, categories=categories)
        kept = set(selected.kept_names)
        tools = [definition for definition in definitions
                 if definition.get("function", {}).get("name") in kept]
        final = None
        try:
            stream = manager.chat_stream(
                messages=[{"role": "system", "content": system_prompt},
                          {"role": "user", "content": case["request"]}],
                tools=tools, tool_choice="auto")
            for event in stream:
                if event.get("done"):
                    final = event
        except Exception as exc:
            # 单例异常按「传输失败」记账（不冒充通过），日志补原始异常与用例
            logger.debug("ai_intent_regression 用例 %s 客户端异常: %s", case.get("id"), exc)
            final = {"done": True, "success": False, "content": "",
                     "tool_calls": [], "usage": {},
                     "error": f"{type(exc).__name__}: {exc}",
                     "error_code": "client_exception"}
        transport_ok = bool(final and final.get("success") is True)
        calls = (final or {}).get("tool_calls") or []
        called = sorted({str((call.get("function") or {}).get("name") or "")
                         for call in calls if isinstance(call, dict)})
        expected = set(case.get("expect_kept", []))
        forbidden = set(case.get("forbid_kept", []))
        missing = sorted(expected - set(called))
        wrongly_called = sorted(forbidden & set(called))
        selection_ok = bool(transport_ok and not missing and not wrongly_called)
        usage = (final or {}).get("usage") or {}
        results.append({
            "id": case["id"],
            "category": case["category"],
            "request": case["request"],
            "transport_ok": transport_ok,
            "selection_ok": selection_ok,
            "candidate_names": sorted(kept),
            "called_names": called,
            "missing_expected": missing,
            "forbidden_called": wrongly_called,
            "usage": usage,
            "usage_present": bool(usage.get("total_tokens")),
            "model": (final or {}).get("model"),
            "latency_ms": (final or {}).get("latency_ms"),
            "error_code": (final or {}).get("error_code", ""),
            "error": (final or {}).get("error", ""),
            "content_preview": str((final or {}).get("content") or "")[:500],
        })
    total = len(results)
    passed = sum(1 for result in results if result["selection_ok"])
    transport_failures = sum(1 for result in results if not result["transport_ok"])
    return {
        "total": total,
        "passed": passed,
        "accuracy": round(passed / total, 4) if total else 0.0,
        "transport_failures": transport_failures,
        "threshold_policy": "informational_only",
        "cases": results,
        "failures": [result for result in results if not result["selection_ok"]],
    }


def _read_api_key_file(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        key = handle.read().strip()
    if not key:
        raise ValueError("API key 文件为空")
    return key


def _probe_client_cancel(manager) -> dict:
    """真实流式客户端取消探针；只读文本，不调用工具。"""
    partial = ""
    done_seen = False
    closed = False
    stream = manager.chat_stream(
        messages=[{"role": "user", "content": "写一段关于夜空的短文。"}],
        tools=None, tool_choice="auto")

    def _close_once():
        nonlocal closed
        if not closed:
            closed = True
            close = getattr(stream, "close", None)
            if close:
                close()

    try:
        for event in stream:
            if event.get("done"):
                done_seen = True
                break
            delta = event.get("delta")
            if delta:
                partial += str(delta)
                _close_once()
                break
    finally:
        _close_once()
    return {
        "client_cancelled": bool(partial and not done_seen),
        "partial_chars": len(partial),
        "done_seen": done_seen,
        "note": "仅证明客户端停止消费并关闭流；不代表 provider 已停止计费。",
    }


def _probe_timeout(api_key: str, base_url: str, model: str) -> dict:
    """显式短超时探针；不重试，记录真实错误码。"""
    from mbdsdr_ai.model_manager import ModelManager
    manager = ModelManager(api_key=api_key, base_url=base_url, model=model,
                           timeout=0.001, max_retries=0)
    final = None
    try:
        for event in manager.chat_stream(
                messages=[{"role": "user", "content": "ping"}], tools=None):
            if event.get("done"):
                final = event
    except Exception as exc:
        # 超时探针的异常本身就是证据的一部分（observed/ok/error_code 都会上报），留痕补原文
        logger.debug("ai_intent_regression 超时探针异常: %s", exc)
        final = {"success": False, "error_code": "client_exception",
                 "error": f"{type(exc).__name__}: {exc}"}
    return {
        "observed": final is not None,
        "ok": bool(final and final.get("error_code") == "llm_timeout"),
        "error_code": (final or {}).get("error_code", "missing_done"),
        "error": (final or {}).get("error", ""),
        "note": "未观察到 llm_timeout 时探针为未验证，不冒充通过。",
    }


def _redact_object(value, secret: str):
    """报告写出前再次移除密钥；覆盖嵌套 error/content 字段。"""
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "<redacted>")
    if isinstance(value, list):
        return [_redact_object(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact_object(item, secret) for key, item in value.items()}
    return value


def _safe_base_url(value: str) -> str:
    """报告只保留 endpoint 主机/路径，剔除 userinfo、query 与 fragment。"""
    from urllib.parse import urlsplit, urlunsplit
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if parsed.port:
        host += f":{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def _default_live_out() -> str:
    base = "D:/mbdsdr/output/ai" if os.path.isdir("D:/mbdsdr/output") else \
        os.path.join(ROOT, "output", "ai")
    return os.path.join(base, f"intent_live_{dt.datetime.now():%Y%m%d_%H%M%S}.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=None)
    ap.add_argument("--live", action="store_true",
                    help="显式启用真实 provider；会付费调用，但不执行工具")
    ap.add_argument("--api-key-file", default=None,
                    help="API key 文件；内容不会写入报告或日志")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--probe-cancel", action="store_true",
                    help="额外发起一次真实流式取消探针")
    ap.add_argument("--probe-timeout", action="store_true",
                    help="额外发起一次 1ms 超时探针")
    args = ap.parse_args(argv)
    if not args.live and (args.api_key_file or args.probe_cancel or args.probe_timeout):
        ap.error("--api-key-file/--probe-cancel/--probe-timeout 需要同时显式给出 --live")

    from mbdsdr_ai.agent import MBDSDRAgent
    from mbdsdr_ai.config import AgentConfig

    corpus = load_corpus()
    cases = corpus["cases"]
    if args.limit:
        cases = cases[:args.limit]

    if not args.live:
        agent = MBDSDRAgent(AgentConfig(api_key="sk-test"))
        tools = agent.tool_registry.tools
        defs = agent.tool_registry.get_tool_definitions(language="zh")
        cats = {name: str((meta or {}).get("category", ""))
                for name, meta in tools.items()}
        report = evaluate_cases(cases, tools, defs, args.budget, cats)
        report["version"] = corpus.get("version")
        report["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        report["offline"] = True
        report["note"] = ("仅验证确定性候选层（注册表覆盖 + 预算裁剪）；"
                          "未调用真实模型，真模型语义选择准确率未验证。")
        out_dir = os.path.join(ROOT, "output", "ai")
        os.makedirs(out_dir, exist_ok=True)
        out_path = args.out or os.path.join(
            out_dir, f"intent_regression_{dt.datetime.now():%Y%m%d_%H%M%S}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"准确率 {report['accuracy']:.1%}（{report['passed']}/{report['total']}），"
              f"候选工具预算 {args.budget} tokens，注册表 {report['catalog_size']} 个工具")
        for result in report["failures"]:
            print(f"  ✗ {result['id']} [{result['category']}] {result['request']}")
            if result["catalog_missing"]:
                print(f"      注册表缺工具: {result['catalog_missing']}")
            if result["missing_from_candidates"]:
                print(f"      候选集漏掉: {result['missing_from_candidates']}")
            if result["wrongly_kept"]:
                print(f"      误收工具: {result['wrongly_kept']}")
        print(f"结果: {out_path}")
        return 0 if report["accuracy"] >= MIN_ACCURACY else 1

    try:
        api_key = (_read_api_key_file(args.api_key_file) if args.api_key_file
                   else (os.environ.get("MBDSDR_API_KEY")
                         or os.environ.get("OPENAI_API_KEY") or ""))
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    base_url = args.base_url or os.environ.get("MBDSDR_BASE_URL") or \
        os.environ.get("MBDSDR_API_BASE") or "https://api.siliconflow.cn/v1"
    model = args.model or os.environ.get("MBDSDR_MODEL") or "Qwen/Qwen3-VL-8B-Thinking"
    from mbdsdr_ai.model_manager import is_local_endpoint
    if not api_key and not is_local_endpoint(base_url):
        ap.error("真实 provider 需要 --api-key-file 或 MBDSDR_API_KEY/OPENAI_API_KEY")
    config = AgentConfig(
        api_key=api_key, base_url=base_url, model=model,
        timeout=max(0.001, float(args.timeout)),
        max_output_tokens=args.max_tokens,
        enable_session_log=False, enable_self_evolution=False, auto_recovery=False,
    )
    agent = MBDSDRAgent(config)
    tools = agent.tool_registry.tools
    defs = agent.tool_registry.get_tool_definitions(language="zh")
    cats = {name: str((meta or {}).get("category", ""))
            for name, meta in tools.items()}
    from mbdsdr_ai.context_manager import SYSTEM_PROMPT
    report = evaluate_live_cases(cases, defs, agent.model_manager,
                                 args.budget, cats, SYSTEM_PROMPT)
    report.update({
        "version": corpus.get("version"),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "offline": False,
        "live": True,
        "model": model,
        "base_url": _safe_base_url(base_url),
        "budget_tokens": args.budget,
        "catalog_size": len(tools),
        "tool_execution": "disabled",
        "note": ("真实 provider 选择回归；准确率仅观测，不设通过阈值。"
                 "未执行任何模型返回的工具。"),
    })
    if args.probe_cancel:
        report["cancel_probe"] = _probe_client_cancel(agent.model_manager)
    if args.probe_timeout:
        report["timeout_probe"] = _probe_timeout(api_key, base_url, model)
    out_path = args.out or _default_live_out()
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    report = _redact_object(report, api_key)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"真实模型选择准确率 {report['accuracy']:.1%}"
          f"（{report['passed']}/{report['total']}，仅观测）")
    print(f"传输失败 {report['transport_failures']}；工具执行：关闭")
    print(f"结果: {out_path}")
    return 1 if report["transport_failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
