# SPDX-License-Identifier: MIT
"""全量 AI MCP 的真实 stdio 子进程对账（P1-07）。

控制器 MCP 是定向子集；本测试钉住另一条入口：MBSDRAIMCPServer 经真实
JSON-RPC stdio 暴露完整 ToolRegistry，而不是只在进程内 stub 上自测。
不调用硬件、不请求模型、不发写工具；模型列表探测在子进程内显式打桩。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import tool_surface_audit as audit  # noqa: E402


def test_full_ai_mcp_stdio_lists_the_real_registry():
    registry = audit.load_registry()
    expected = {tool["name"]: tool for tool in registry.list_tools()}
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}},
    ]
    bootstrap = "\n".join([
        "from mbdsdr_ai import model_manager as mm",
        "mm.ModelManager.fetch_models = lambda self, *a, **k: None",
        "from mbdsdr_ai_mcp_server import MBSDRAIMCPServer",
        "MBSDRAIMCPServer(verbose=False).run_stdio()",
    ])
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(ROOT),
        "MBDSDR_OFFLINE": "1",
        "MBDSDR_NO_HW": "1",
        "MBDSDR_NULL_AUDIO": "1",
        "QT_QPA_PLATFORM": "offscreen",
    })
    env.pop("MBDSDR_AUDIT_LOG", None)
    proc = subprocess.run(
        [sys.executable, "-c", bootstrap],
        cwd=ROOT,
        env=env,
        input="".join(json.dumps(req) + "\n" for req in requests),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    responses = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        payload = json.loads(line)
        if payload.get("id") is not None:
            responses[payload["id"]] = payload

    assert set(responses) == {1, 2, 3}
    hello = responses[1]["result"]
    assert hello["protocolVersion"] == "2024-11-05"
    assert hello["serverInfo"]["name"] == "mbdsdr-ai"
    tools = responses[2]["result"]["tools"]
    assert len(tools) == len(expected)
    assert {tool["name"] for tool in tools} == set(expected)
    for tool in tools:
        source = expected[tool["name"]]
        assert tool["description"] == source.get("description", "")
        assert tool["inputSchema"] == source["parameters"]
    assert responses[3]["result"] == {}
