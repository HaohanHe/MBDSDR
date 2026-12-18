#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# -*- coding: utf-8 -*-
"""
MBDSDR 工具参数化批量真跑（第二轮体检）。

tool_health_check.py 只做无参调用，102 个工具停在 NEED_ARG。
本脚本从每个工具的 JSON Schema 读 required 参数，按参数名/类型自动构造
合理测试值，再真实调用，把它们推进到「真出数据 / 需硬件 / 参数仍不符」。

输出：
  OK        喂参后真实返回数据（非占位、非报错）
  NEED_HW   参数对，但需要真实 SDR/电台/云台
  BAD_ARG  参数构造不被接受（脚本侧测试值问题，非工具空壳）
  TODO      占位/未实现
  CRASH     抛异常
用法: python3 tests/tool_param_smoke.py
"""
import logging
import os
import sys
import json
import collections

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.agent import MBDSDRAgent, AgentConfig
from mbdsdr_ai.sdr_tools import register_sdr_tools

_log = logging.getLogger(__name__)

# 仓库内真实存在的小文件，供读文件类工具真跑
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_FILE = os.path.join(_REPO_ROOT, "README.md")
if not os.path.exists(_REPO_FILE):
    _REPO_FILE = os.path.join(_REPO_ROOT, "mbdsdr_ai_mcp_server.py")


def value_for(pname, schema):
    """按参数名语义 + 类型，给一个合理的测试值。"""
    n = pname.lower()
    typ = (schema or {}).get("type", "string")
    enum = (schema or {}).get("enum")
    if enum:
        return enum[0]

    # --- 精确业务字段（优先，避免被通用规则误兜成 test）---
    if n == "workflow_name":
        # 引擎无内置流程（preset 已删）：给一个必然不存在的名字，
        # 验证「未知名称 → 诚实报错」归 NEED_RESOURCE，而非假装有可跑流程
        return "__nonexistent_workflow__"
    if n == "satellite":
        return "noaa19_apt"
    if n == "label":  # amr_add_sample 的调制标签，须是合法 ModulationType
        return "FSK"
    if n == "rssi_by_azimuth":
        return {"0": -82.0, "30": -75.0, "60": -68.0, "90": -74.0, "120": -80.0, "150": -83.0}
    if n == "iq_samples":
        # 一小段合成基带：交替 I/Q，64 点
        return [0.5 if i % 2 == 0 else 0.0 for i in range(64)]
    if n in ("subagent_id", "recording_id"):
        return "__nonexistent_resource__"  # 预期被业务校验拦下，归 NEED_RESOURCE
    if n in ("goal", "task", "objective"):
        return "扫描当前频段并报告最强信号"
    if n in ("old_section",):
        return "__no_such_section__"
    if n in ("new_section",):
        return "# test\n"
    if n in ("output_dir", "out_dir", "output_path"):
        return "/tmp/mbdsdr_param_out"
    if n in ("input_file", "iq_file", "wav_file", "csv_file"):
        return "/tmp/mbdsdr_param_in.bin"
    if n in ("file_path", "filepath", "filename"):
        # 给一个仓库内真实存在的小文件，读文件类工具能真跑
        return _REPO_FILE
    # --- 地理坐标 ---
    if n in ("lat", "latitude", "observer_lat", "source_lat", "ref_lat"):
        return 10.0
    if n in ("lon", "longitude", "observer_lon", "source_lon", "ref_lon"):
        return 20.0
    lat2 = ("lat" in n) and ("lon" not in n)
    lon2 = ("lon" in n) or ("lng" in n)
    if lat2 and typ in ("number", "integer"):
        return 10.0
    if lon2 and typ in ("number", "integer"):
        return 20.0
    # --- 频率（Hz）---
    if "center_freq" in n or n in ("freq_hz", "frequency_hz", "center_frequency_hz"):
        return 100_000_000
    if n in ("freq", "frequency"):
        # 音频解调类多按 Hz，但射频类也可能；给 100 MHz 通用
        return 100_000_000
    if "satellite" in n or n in ("sat_name",):
        return "NOAA 19"
    if "band" in n and "name" in n:
        return "L1"
    if n in ("band",):
        return "L1"
    # --- 采样率 / 音频 ---
    if "sample_rate" in n:
        return 1_024_000
    if n in ("baudrate", "baud"):
        return 1200
    if n in ("bandwidth_hz", "bandwidth"):
        return 12_500
    # --- 角度 ---
    if "azimuth" in n or n == "az":
        return 0.0
    if "elevation" in n or n == "el":
        return 45.0
    # --- 增益/功率/SNR ---
    if n in ("gain", "gain_db"):
        return 20
    if "snr" in n:
        return 10
    if "power" in n:
        return 0
    # --- 缩放/平移 ---
    if "factor" in n or "zoom" in n:
        return 2.0
    if "offset_hz" in n or n == "offset":
        return 1000
    # --- 时间/数量 ---
    if n.startswith("jd_") or n == "jd":
        # 合法儒略日（2023-02 附近）。给 1.0 会被输入卫生门拒绝，
        # 审计只能看到「诚实不可用」，测不出计算路径。
        return 2460000.5
    if n in ("duration", "duration_s", "seconds", "secs"):
        return 1
    if n in ("n", "count", "num", "samples", "num_samples", "trials", "num_trials", "size"):
        return 10
    if "seed" in n:
        return 42
    # --- 设备 ---
    if n in ("device_id", "device", "serial"):
        return "mock"
    if "port" in n:
        return "/dev/ttyUSB0"
    # --- 无线电业务字段 ---
    if n in ("callsign", "call"):
        return "BI1AAA"
    if n == "source":
        return "BI1AAA"
    if n in ("destination", "dest", "target"):
        return "TEST"
    if n == "symbol":
        return "/-"
    if "digipeater" in n:
        return ["WIDE2-2"]
    if n in ("mode", "modulation", "demod_mode", "demod", "waveform"):
        return "NFM"
    if n in ("text", "message", "msg", "content"):
        return "HELLO"
    if n == "morse":
        return ".... . .-.. .-.. ---"
    if "url" in n:
        return "https://example.org"
    if "path" in n or "file" in n or "filename" in n:
        return "/tmp/mbdsdr_test.bin"
    if "command" in n or n == "cmd":
        return "help"
    if "query" in n or "question" in n or n == "prompt":
        return "test"
    if "name" in n:
        return "test"
    if "code" in n:
        return "TEST"
    # --- 兜底按类型 ---
    if typ == "integer":
        return 1
    if typ == "number":
        return 1.0
    if typ == "boolean":
        return True
    if typ == "array":
        return []
    if typ == "object":
        return {}
    return "test"


def _array_default(schema):
    """按 items 类型构造一小段合理数组（供类型矛盾纠正用）。"""
    items = (schema or {}).get("items", {}) or {}
    ityp = items.get("type")
    if ityp == "number":
        return [0.5 if i % 2 == 0 else -0.5 for i in range(64)]
    if ityp == "integer":
        return [0, 1] * 8
    if ityp == "string":
        return ["TEST"]
    if ityp == "object":
        props = items.get("properties", {}) or {}
        if props:
            return [{k: value_for(k, v) for k, v in props.items()}]
        return [{}]
    if ityp == "array":
        return [[0, 1]] * 8
    return []


def _coerce_to_schema(value, schema):
    """名称启发式与 schema 类型/区间矛盾时按 schema 纠正。

    典型误兜：samples 命中「计数」规则返回 int 10、codewords 命中「code」规则
    返回 "TEST"、commands 命中「command」规则返回 "help"，而 schema 要求
    array——这类矛盾是脚本侧测试值缺陷，不应记成工具崩溃（CRASH）。

    区间同理：通用规则给 1.0，但 schema 写 ``maximum: 0.5``（归一化频率）
    时 1.0 是非法值，注册层会拒绝，审计就会把「本可运行」误判成
    「诚实不可用」（2026-12-11 `fft_filter_design` 实测）。替身必须满足
    工具自己声明的契约，否则审计证据是假的。
    """
    typ = (schema or {}).get("type", "string")
    if typ == "array" and not isinstance(value, list):
        return _array_default(schema)
    if typ == "object" and not isinstance(value, dict):
        return {}
    if typ == "boolean" and not isinstance(value, bool):
        return True
    if typ in ("integer", "number") and not isinstance(value, (int, float)):
        return 1 if typ == "integer" else 1.0
    if typ in ("integer", "number") and isinstance(value, (int, float)):
        lo = (schema or {}).get("minimum")
        hi = (schema or {}).get("maximum")
        if lo is not None and value < lo:
            value = lo
        if hi is not None and value > hi:
            value = hi
        if typ == "integer" and isinstance(value, float):
            value = int(value)
    return value


def build_args(tool):
    schema = tool.get("parameters", {}) or {}
    props = schema.get("properties", {}) or {}
    required = schema.get("required", []) or []
    args = {}
    for p in required:
        args[p] = _coerce_to_schema(value_for(p, props.get(p, {})), props.get(p, {}))
    return args


def classify(txt, success, error):
    low = txt.lower()
    stripped = txt.strip()
    # 成功返回实质数据载荷（如读到的文件正文、查询结果）时，正文里出现的
    # “未连接/不可用/not implemented”等词只是数据内容，不能据此判为缺硬件/空壳。
    if success and len(stripped) > 150:
        return "OK"
    if any(k in low for k in ("缺少必填", "missing required", "缺参数", "required 参数", "缺少参数", "required:")):
        return "BAD_ARG"
    todo_strong = ("not implemented", "尚未实现", "功能未实现", "未实现该功能", "待实现",
                   "coming soon", "this feature is not", "功能开发中")
    todo_weak = ("todo", "占位", "placeholder")
    if any(k in low for k in todo_strong) or (not success and any(k in low for k in todo_weak)):
        return "TODO"
    if any(k in low for k in ("未连接", "not connected", "设备未", "硬件未", "no device", "未插", "需先连接",
                              "无法打开", "failed to open", "no sdr", "未找到设备", "permission denied",
                              "could not open", " unavailable", "不可用", "请先连接", "not available",
                              "未发现可用", "未发现仪器", "无可用仪器",
                              # sdr_set_* 家族/set_ppm_correction 的诚实空态措辞
                              # （"当前无连接设备，请先 sdr_connect…"）——属缺设备前置，不是资源缺失
                              "无连接设备", "无连接仪器")):
        return "NEED_HW"
    # 前置资源不存在（子代理/录制/文件/内容段）——工具做了正确的业务校验，不是空壳也不是崩溃
    if any(k in low for k in ("子代理不存在", "录制不存在", "文件不存在", "未找到要替换", "no such",
                              "does not exist", "not found", "不存在", "未找到", "请先创建", "无数据",
                              "无法解析", "格式", "empty", "为空")):
        return "NEED_RESOURCE"
    # CRASH 只保留真逃逸：registry 兜底捕获的 handler 异常（error 以
    # "exception:" 开头）或输出里带 traceback。诚实失败不是崩溃——字符串契约的
    # handler_error、tool_not_found/missing_required_params、显式
    # ToolResult(False) 都是「错误:即失败」的正确实现，不应混入 CRASH 口径。
    if (error and str(error).startswith("exception")) or "traceback" in low:
        return "CRASH"
    if success and txt.strip():
        return "OK"
    return "OTHER"


# ============================================================================
# 解码类工具的正确性断言（替代单纯的 len(text)>150 判 OK）
# ============================================================================

# 某些工具需要仓库内真实测试文件，而非自动构造的 /tmp 占位文件
SPECIAL_ARGS = {
    "sdr_decode_sstv": {"input_path": os.path.join(_REPO_ROOT, "syn_robot36.wav")},
}


def _assert_morse_encode(txt, success, _args):
    """HELLO → Morse 应包含 H=.... 、E=. 、L=.-.. 、O=---"""
    if not success:
        return False, "工具返回失败"
    if "HELLO" not in txt:
        return False, "输出未包含原文 HELLO"
    if "...." not in txt:
        return False, "未编码出 H=...."
    if "---" not in txt:
        return False, "未编码出 O=---"
    return True, ""


def _assert_morse_decode(txt, success, _args):
    """输入是 HELLO 的 Morse 码（.... . .-.. .-.. ---），应解出 HELLO"""
    if not success:
        return False, "工具返回失败"
    if "HELLO" not in txt.upper():
        return False, f"未解码出 HELLO，输出: {txt[:100]}"
    return True, ""


def _assert_sstv_decode(txt, success, _args):
    """syn_robot36.wav 应解码出非空图（尺寸 > 0，解码行数 > 0）"""
    if not success:
        return False, "工具返回失败"
    if "SSTV 解码完成" not in txt:
        return False, f"未完成解码，输出: {txt[:120]}"
    import re
    m = re.search(r"尺寸:\s*(\d+)x(\d+)", txt)
    if not m:
        return False, "输出未包含尺寸信息"
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return False, f"图像尺寸为零: {w}x{h}"
    m2 = re.search(r"解码行数:\s*(\d+)", txt)
    if m2 and int(m2.group(1)) == 0:
        return False, "解码行数为 0"
    return True, f"图像 {w}x{h}"


SPECIAL_ASSERTS = {
    "morse_encode": _assert_morse_encode,
    "morse_decode": _assert_morse_decode,
    "sdr_decode_sstv": _assert_sstv_decode,
}


def main():
    ag = MBDSDRAgent(AgentConfig())
    register_sdr_tools(ag)
    reg = ag.tool_registry

    # 频谱/采集类工具大多要求先有设备；先连一个 mock 设备
    try:
        reg.call("sdr_connect", {"device_id": "mock"})
    except Exception as exc:  # noqa: BLE001
        _log.debug("mock 设备连接失败，后续按无设备继续体检: %s", exc)

    # 预建文件类工具需要的临时目录/文件
    os.makedirs("/tmp/mbdsdr_param_out", exist_ok=True)
    with open("/tmp/mbdsdr_param_in.bin", "wb") as f:
        f.write(b"\x00" * 256)

    tools = reg.list_tools()
    buckets = collections.defaultdict(list)
    detail = []

    for t in tools:
        name = t.get("name")
        schema = t.get("parameters", {}) or {}
        required = schema.get("required", []) or []
        if not required:
            continue  # 无参工具已在第一轮体检覆盖
        args = build_args(t)
        # 解码类工具可能需要仓库内真实测试文件（如 syn_robot36.wav），覆盖自动构造的占位参数
        if name in SPECIAL_ARGS:
            args = SPECIAL_ARGS[name]
        try:
            res = reg.call(name, args)
            txt = res.content if hasattr(res, "content") else str(res)
            success = getattr(res, "success", False)
            error = getattr(res, "error", "")
            cat = classify(txt, success, error)
            # 解码类工具的正确性断言：不满足则判 ASSERT_FAIL，避免空壳/长报错被误判 OK
            if cat == "OK" and name in SPECIAL_ASSERTS:
                passed, reason = SPECIAL_ASSERTS[name](txt, success, args)
                if not passed:
                    cat = "ASSERT_FAIL"
            snippet = (txt or str(error))[:90].replace("\n", " ")
            if cat == "ASSERT_FAIL":
                snippet = reason[:90]
        except Exception as e:
            _log.debug("工具 %s 带参调用抛异常，记为 CRASH: %s", name, e)
            cat, snippet = "CRASH", f"{type(e).__name__}: {e}"[:90]
        buckets[cat].append(name)
        detail.append((name, cat, args, snippet))

    for cat in ("OK", "NEED_HW", "NEED_RESOURCE", "BAD_ARG", "TODO", "ASSERT_FAIL", "CRASH", "OTHER"):
        items = buckets.get(cat, [])
        print(f"=== {cat}: {len(items)} ===")
        if cat in ("NEED_RESOURCE", "BAD_ARG", "TODO", "ASSERT_FAIL", "CRASH", "OTHER"):
            for n in items:
                snip = next((s for x, c, a, s in detail if x == n and c == cat), "")
                print(f"  - {n}: {snip}")
        else:
            for n in items[:15]:
                print(f"  - {n}")
            if len(items) > 15:
                print(f"  ... 另 {len(items)-15} 个")
        print()

    print("汇总:", {k: len(v) for k, v in buckets.items()})

    # 落盘明细，便于下一轮按 BAD_ARG 精确补值
    os.makedirs("paper/experiments", exist_ok=True)
    out = "tests/tool_param_smoke_result.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({n: {"cat": c, "args": a, "snippet": s} for n, c, a, s in detail},
                  f, ensure_ascii=False, indent=2)
    print("明细已写:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
