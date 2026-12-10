# -*- coding: utf-8 -*-
"""P14 参数空间鲁棒性守卫（CI 抽样口径）。

全量轰炸是手动的：``python scripts/tool_param_fuzz.py``。
本文件只做两件事：

1. **共享校验回归锁**：NaN/±Inf、1e300、负数采样率/频率、空数字数组、
   NaN 数组元素、整数数组混浮点——这些非法值必须在注册表层被拒绝，
   不能被 handler 当成合法值静默执行（典型例：NaN 频率被当成 100 MHz 调）。
2. **抽样轰炸**：对账本里的一小组一类工具跑真实对抗调用，断言没有
   崩溃（异常逃逸）/挂死/静默接受/无码失败。

离线、无硬件、静音、offscreen；不联网。
"""
import math
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_NO_HW", "1")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")
os.environ.setdefault("MBDSDR_OFFLINE", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import pytest  # noqa: E402

from mbdsdr_ai.tool_registry import (  # noqa: E402
    ToolRegistry, ToolResult, validate_arguments,
)

#: 抽样工具：覆盖「数值频率类」「数组/字节类」「坐标类」三种输入形态。
SAMPLE_TOOLS = (
    "cantenna_design", "dish_gain", "fe_link_budget", "geo_pointing",
    "pointing_tolerance", "acars_parse_message", "dab_fic_decode",
    "coord_ecef_to_eci",
)


def _schema(**props):
    return {"type": "object", "properties": props, "required": list(props)}


# ── 1. 共享校验回归锁 ───────────────────────────────────────────
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_number_is_rejected(bad):
    problems = validate_arguments(
        {"type": "object",
         "properties": {"frequency_hz": {"type": "number"}},
         "required": ["frequency_hz"]},
        {"frequency_hz": bad})
    assert problems and problems[0]["error"] == "param_out_of_range"
    assert "有限数值" in problems[0]["message"]


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_integer_does_not_raise(bad):
    """整数参数收到 NaN/Inf 时，validate_arguments 不能抛 int(nan) 异常。"""
    problems = validate_arguments(
        {"type": "object",
         "properties": {"n": {"type": "integer"}},
         "required": ["n"]},
        {"n": bad})
    assert problems and problems[0]["error"] == "param_out_of_range"


def test_nan_string_is_not_coerced_into_valid_number():
    problems = validate_arguments(
        {"type": "object",
         "properties": {"frequency_hz": {"type": "number"}},
         "required": ["frequency_hz"]},
        {"frequency_hz": "NaN"})
    assert problems and problems[0]["error"] == "param_out_of_range"


def test_huge_number_is_rejected():
    problems = validate_arguments(
        {"type": "object",
         "properties": {"frequency_hz": {"type": "number"}},
         "required": ["frequency_hz"]},
        {"frequency_hz": 1e300})
    assert problems and problems[0]["error"] == "param_out_of_range"
    assert "上界" in problems[0]["message"]


@pytest.mark.parametrize("name,value", [
    ("sample_rate", -1024000),
    ("sample_rate_hz", 0),
    ("bandwidth_hz", -1),
    ("frequency_hz", -100e6),
    ("count", -1),
    ("duration_s", -1),
    ("rate", -1),
    ("decimation", -1),
    ("max_iter", -1),
    ("limit", -1),
])
def test_semantically_non_negative_param_rejects_negative(name, value):
    problems = validate_arguments(
        {"type": "object", "properties": {name: {"type": "number"}},
         "required": [name]},
        {name: value})
    assert problems and problems[0]["error"] == "param_out_of_range"


@pytest.mark.parametrize("name", ["sample_rate", "baud", "bandwidth_hz",
                                  "frequency_hz", "rate"])
def test_tiny_rate_is_rejected(name):
    """1e-300 的速率/频率会让采样点数爆量，必须按非法值拒绝。"""
    problems = validate_arguments(
        {"type": "object", "properties": {name: {"type": "number"}},
         "required": [name]},
        {name: 1e-300})
    assert problems and problems[0]["error"] == "param_out_of_range"
    assert "速率" in problems[0]["message"]


def test_negative_offsets_and_gains_still_allowed():
    """offset/doppler/gain 允许为负，共享校验不能误伤。"""
    schema = {"type": "object", "properties": {
        "offset_hz": {"type": "number"},
        "doppler_hz": {"type": "number"},
        "gain_db": {"type": "number"},
    }, "required": ["offset_hz", "doppler_hz", "gain_db"]}
    assert validate_arguments(schema, {"offset_hz": -1000,
                                       "doppler_hz": -250,
                                       "gain_db": -12}) == []


def test_required_numeric_array_cannot_be_empty():
    problems = validate_arguments(
        {"type": "object",
         "properties": {"iq": {"type": "array", "items": {"type": "number"}}},
         "required": ["iq"]},
        {"iq": []})
    assert problems and problems[0]["error"] == "param_out_of_range"
    assert "不能为空" in problems[0]["message"]


def test_numeric_array_nan_element_is_rejected():
    problems = validate_arguments(
        {"type": "object",
         "properties": {"iq": {"type": "array", "items": {"type": "number"}}},
         "required": ["iq"]},
        {"iq": [0.5, float("nan"), -0.5]})
    assert problems and problems[0]["error"] == "param_type_mismatch"
    assert "NaN" in problems[0]["message"]


def test_integer_array_rejects_float_items():
    """bytes()/索引运算吃不下浮点项，必须在注册表层拒，不能等 handler 抛。"""
    problems = validate_arguments(
        {"type": "object",
         "properties": {"data": {"type": "array", "items": {"type": "integer"}}},
         "required": ["data"]},
        {"data": [0.5, 1.0]})
    assert problems and problems[0]["error"] == "param_type_mismatch"


def test_integer_scalar_float_is_coerced_or_rejected():
    """整数参数收到整数值浮点必须转成 int，不能把 float 漏进 handler。

    实测 2026-12-11：`sdr_kiss_encode` 的 port=-12345.0 / `sdr_encode_ax25`
    的同类参数走到 `port << 4`，抛 TypeError 被兜成 `exception:TypeError`。
    0.0 / 3.0 这类整数值浮点是模型常见写法，应当就地转 int 而不是拒绝；
    带小数（3.5）仍按类型不符拒绝。
    """
    schema = {"type": "object",
              "properties": {"port": {"type": "integer"}},
              "required": ["port"]}
    args = {"port": 3.0}
    assert validate_arguments(schema, args) == []
    assert args["port"] == 3 and isinstance(args["port"], int)

    bad = {"port": 3.5}
    problems = validate_arguments(schema, bad)
    assert problems and problems[0]["error"] == "param_type_mismatch"


def test_kiss_and_ax25_integer_params_are_bounded_and_coerced():
    """KISS/AX.25 的 4 位/8 位字段必须在 schema 里定界，负值不得进 handler。

    2026-12-11 定向模糊实测：`sdr_kiss_encode.command=-12345.0`（整数浮点被
    放行）让 `command << 4` 抛 TypeError；补 int 强转后又变成
    `byte must be in range(0, 256)`。根因是 schema 只写 `type: integer`，
    没有 0–15 / 0–255 的界。这里同时钉住界与「整数浮点被强转」。
    """
    import types as _types

    from mbdsdr_ai import sdr_tools

    agent = _types.SimpleNamespace(tool_registry=ToolRegistry())
    sdr_tools.register_sdr_tools(agent)
    reg = agent.tool_registry

    kiss = (reg.tools["sdr_kiss_encode"]["definition"]["function"]
            ["parameters"]["properties"])
    assert (kiss["port"]["minimum"], kiss["port"]["maximum"]) == (0, 15)
    assert (kiss["command"]["minimum"], kiss["command"]["maximum"]) == (0, 15)
    ax25 = (reg.tools["sdr_encode_ax25"]["definition"]["function"]
            ["parameters"]["properties"])
    assert (ax25["control"]["minimum"], ax25["control"]["maximum"]) == (0, 255)
    assert (ax25["pid"]["minimum"], ax25["pid"]["maximum"]) == (0, 255)

    ok = reg.call("sdr_kiss_encode",
                  {"ax25_hex": "3e82", "port": 0.0, "command": 0.0})
    assert ok.success is True, ok.content
    for bad in (-1, 16, -12345.0):
        res = reg.call("sdr_kiss_encode", {"ax25_hex": "3e82", "command": bad})
        assert res.success is False, (bad, res.content)
        assert res.error == "param_out_of_range", (bad, res.error)


def test_signal_features_compute_real_spectrum_from_explicit_iq():
    """显式 iq_data 必须真算频谱，且频率轴取向正确。

    2026-12-11 定向模糊实测：`np.asarray(iq, complex128)` 之后调 `rfft`
    必抛 `TypeError: ufunc 'rfft_n_odd' not supported`，空/单点数组抛
    ValueError——显式传 IQ 这条路径从来没成功过，而 handler 恒 `success=True`。
    这里用 +125 kHz 单音钉住修复后的 fftshift(fft) 取向：峰值应落在
    100.125 MHz 而不是镜像的 99.875 MHz。
    """
    import numpy as np
    import types as _types

    from mbdsdr_ai import sdr_tools

    agent = _types.SimpleNamespace(tool_registry=ToolRegistry())
    sdr_tools.register_sdr_tools(agent)
    reg = agent.tool_registry

    n, fs = 2048, 1e6
    iq = np.exp(2j * np.pi * (fs / 8) * np.arange(n) / fs)
    interleaved = np.empty(2 * n)
    interleaved[0::2] = iq.real
    interleaved[1::2] = iq.imag

    res = reg.call("signal_extract_features", {
        "iq_data": interleaved.tolist(),
        "center_freq_hz": 100e6, "sample_rate": fs})
    assert res.success is True, res.content
    assert "显式传入 IQ" in res.content
    peak = float(res.content.split("中心频率: ")[1].split(" MHz")[0])
    assert abs(peak - 100.125) < 0.001, res.content

    # 调制识别同源：显式 IQ 不再抛异常
    res2 = reg.call("signal_identify_modulation",
                    {"iq_data": interleaved.tolist(), "sample_rate": fs})
    assert res2.success is True, res2.content
    assert "显式传入 IQ" in res2.content


def test_signal_features_reject_unusable_explicit_iq_instead_of_demo_fallback():
    """显式传了 IQ 但不可用 → 结构化拒绝，不得静默回退演示/设备数据。"""
    import types as _types

    from mbdsdr_ai import sdr_tools

    agent = _types.SimpleNamespace(tool_registry=ToolRegistry())
    sdr_tools.register_sdr_tools(agent)
    reg = agent.tool_registry

    for bad in ([], [0.5], [0.5] * 4):
        res = reg.call("signal_extract_features", {"iq_data": bad})
        assert res.success is False, (bad, res.content)
        # 共享校验层（minItems）先拦：码在 error 字段，与 spp_locate 同口径
        assert res.error == "param_out_of_range", (bad, res.error)
        assert "未执行" in res.content
        assert "数据来源" not in res.content

    # handler 直调（绕过 schema）也必须守住，不能靠 schema 单点兜底
    direct = sdr_tools._signal_extract_features({"iq_data": [0.5] * 4})
    assert direct.success is False
    assert direct.error_code == "param_out_of_range"
    assert direct.data["samples"] == 2
    assert direct.data["min_samples"] == sdr_tools._MIN_TOOL_IQ_SAMPLES


def test_iq_manifest_audit_unreadable_path_is_structured(tmp_path):
    """读不了清单（二进制 / 超长路径 / NUL / 空串）不得逃逸成 `exception:<类型>`。

    2026-12-11 定向模糊实测 3 条 HANDLED：UnicodeDecodeError（路径指向二进制）
    与 ValueError（Windows 超长路径、嵌入 NUL）。机器人只看到"工具异常"，
    拿不到"路径太长 / 不是文本 / 必须给路径"这类可操作理由。
    """
    import types as _types

    from mbdsdr_ai.iq_tools import register_iq_tools

    agent = _types.SimpleNamespace(tool_registry=ToolRegistry())
    register_iq_tools(agent)
    reg = agent.tool_registry

    binary = tmp_path / "manifest.jsonl"
    binary.write_bytes(b"\xbd\xbd\xbd\xbd")
    for bad in (str(binary), "A" * 5000, "abc\x00def"):
        res = reg.call("iq_manifest_audit", {"path": bad})
        assert res.success is False, (bad[:20], res.content)
        assert not res.error.startswith("exception"), (bad[:20], res.error)
        assert res.error_code in ("unreadable", "bad_path", "file_missing"), (
            bad[:20], res.error_code)

    empty = reg.call("iq_manifest_audit", {"path": ""})
    assert empty.success is False
    assert empty.error_code == "missing"
    assert "清单" in empty.content


def test_code_read_file_failures_are_structured(tmp_path):
    """越界 / 不存在 / 非法路径必须回结构化失败码，不是 `exception:<类型>`。"""
    import types as _types

    from mbdsdr_ai.agent import MBDSDRAgent
    from mbdsdr_ai.code_editor import CodeEditor

    (tmp_path / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    agent = _types.SimpleNamespace(
        tool_registry=ToolRegistry(),
        code_editor=CodeEditor(project_root=str(tmp_path),
                               backup_dir=str(tmp_path / "bak"),
                               git_enabled=False))
    MBDSDRAgent._register_code_editor_tools(agent)
    reg = agent.tool_registry

    ok = reg.call("code_read_file", {"file_path": "hello.py"})
    assert ok.success is True, ok.content
    assert "print('hi')" in ok.content

    for bad in ("../../../../etc/passwd", "A" * 5000, "abc\x00def"):
        res = reg.call("code_read_file", {"file_path": bad})
        assert res.success is False, (bad[:20], res.content)
        assert not res.error.startswith("exception"), (bad[:20], res.error)
        assert res.error_code in ("forbidden", "file_missing", "bad_path"), (
            bad[:20], res.error_code)


# ── 1b. 全量模糊（2026-12-11）暴露的 handler 边界缺陷 ──────────────
@pytest.fixture(scope="module")
def full_agent():
    """完整 Agent（工具面齐全）：handler 边界缺陷要在真实注册态上验。"""
    from mbdsdr_ai import model_manager as _mm
    from mbdsdr_ai.agent import MBDSDRAgent
    from mbdsdr_ai.config import AgentConfig

    original = _mm.ModelManager.fetch_models
    _mm.ModelManager.fetch_models = lambda self, *a, **k: None
    try:
        return MBDSDRAgent(AgentConfig(api_key="sk-test", model="test-model"))
    finally:
        _mm.ModelManager.fetch_models = original


def test_extra_unknown_keys_do_not_crash_stateful_handlers(full_agent):
    """多余键必须被忽略，不能 `**args` 直灌内部 API 抛 TypeError。

    2026-12-11 全量模糊实测 6 个工具：memory_write/search、scheduler_add、
    evolution_propose、pose_update_imu/gps 把 args 原样展开，`__fuzz_unknown_key__`
    直接变成 `TypeError: ... got an unexpected keyword argument`。
    """
    reg = full_agent.tool_registry
    extra = {"__fuzz_unknown_key__": {"nested": [1, 2, 3]},
             "unknown_scalar": "whatever"}
    cases = {
        "memory_write": {"content": "fuzz-probe"},
        "memory_search": {"query": "fuzz-probe"},
        "scheduler_add": {"name": "fuzz-probe", "task_type": "tool",
                          "target": "list_tools"},
        "evolution_propose": {"target_type": "tool_description",
                              "target_name": "ft8_encode",
                              "description": "probe", "proposed_change": "probe"},
        "pose_update_imu": {"accel_x": 1.0, "accel_y": 1.0, "accel_z": 1.0,
                            "gyro_x": 1.0, "gyro_y": 1.0, "gyro_z": 1.0},
        "pose_update_gps": {"latitude": 10.0, "longitude": 20.0},
    }
    for name, args in cases.items():
        res = reg.call(name, dict(args, **extra))
        assert res.success is True, (name, res.content)
        assert not str(res.error).startswith("exception"), (name, res.error)


def test_workflow_record_double_start_is_structured(full_agent):
    """「已有录制进行中」是状态冲突，必须回结构化失败而非抛 RuntimeError。"""
    reg = full_agent.tool_registry
    first = reg.call("workflow_record_start", {"name": "probe"})
    assert first.success is True, first.content
    try:
        second = reg.call("workflow_record_start", {"name": "probe-2"})
        assert second.success is False
        assert second.error == "session_active", second.error
        assert "workflow_record_stop" in second.content
    finally:
        reg.call("workflow_record_stop", {})


def test_observation_export_null_path_is_structured(full_agent):
    """导出路径含 NUL 时 open() 抛 ValueError，必须是结构化失败。"""
    res = full_agent.tool_registry.call("observation_export", {
        "observation_id": "probe", "path": "abc\x00def", "format": "json",
        "evidence": "self_test", "products": ["probe.meta"]})
    assert res.success is False
    assert res.error in ("bad_path", "write_failed"), res.error
    assert not str(res.error).startswith("exception")


def test_ntrip_connect_rejects_bad_host_before_socket():
    """非 ASCII/带路径的主机名不得进 getaddrinfo（idna 会抛 UnicodeEncodeError）。"""
    import types as _types

    from mbdsdr_ai import tool_registry as tr

    reg = ToolRegistry()
    # ntrip_connect 由 Agent 的 GNSS 注册方法挂上；这里直接调注册方法
    # 需要 agent_ref，故退回最小替身：只取该方法注册的工具。
    for method in ("register_rtklib_tools", "register_gnss_tools"):
        fn = getattr(reg, method, None)
        if fn is not None:
            try:
                fn()
            except TypeError:
                continue
            if "ntrip_connect" in reg.tools:
                break
    if "ntrip_connect" not in reg.tools:
        pytest.skip("当前注册入口未暴露 ntrip_connect")
    for bad in ("../../../../etc/passwd", "abc\x00\x01\x1b\u202e汉🙂",
                "A" * 2000):
        res = reg.call("ntrip_connect", {"host": bad, "mountpoint": "test"})
        assert res.success is False, (bad[:20], res.content)
        assert res.error == "bad_param", (bad[:20], res.error)


def test_i18n_language_code_cannot_traverse_paths(full_agent):
    """language 是路径片段：非法码必须回退原文，不能读仓库外 JSON。"""
    from mbdsdr_ai.i18n import load_catalog

    assert load_catalog("../../../../etc/passwd") == {}
    assert load_catalog("abc\x00def") == {}
    assert load_catalog("en") is not None  # 正常码仍可加载

    res = full_agent.tool_registry.call(
        "list_tools", {"language": "../../../../etc/passwd"})
    assert res.success is True, res.content
    assert res.data["tools"]


def test_rds_pi_must_be_hex(full_agent):
    reg = full_agent.tool_registry
    for bad in ("../../../../etc/passwd", "abc\x00def", "ZZZZ", "10000"):
        res = reg.call("rds_extract_ps_rt", {"pi": bad})
        assert res.success is False, (bad, res.content)
        assert res.error == "bad_hex", (bad, res.error)
    ok = reg.call("rds_extract_ps_rt", {"pi": "DDEE"})
    assert ok.success is True, ok.content


def test_count_and_dimension_params_declare_minimum(full_agent):
    """0/负数是 np.arange/reshape/EKF 的空数组来源，界要写进 schema（模型可见）。"""
    reg = full_agent.tool_registry

    def props(name):
        return (reg.tools[name]["definition"]["function"]["parameters"]
                ["properties"])

    assert props("lro_od_demo")["n_observations"]["minimum"] >= 2
    assert props("fy3_hrpt_decode")["img_width"]["minimum"] >= 1
    assert props("fft_filter")["n"]["minimum"] >= 1
    assert props("downchannelize")["baseband_sr"]["minimum"] >= 1
    assert props("downchannelize")["channel_sr"]["minimum"] >= 1

    for name, args in (
            ("lro_od_demo", {"n_observations": -12345.0}),
            ("fy3_hrpt_decode", {"soft_bits": [0.5] * 8, "img_width": -12345}),
            ("fft_filter", {"taps": [0.5] * 4, "n": -12345}),
            ("downchannelize", {"baseband_sr": -12345, "channel_sr": 1})):
        res = reg.call(name, args)
        assert res.success is False, (name, res.content)
        assert res.error == "param_out_of_range", (name, res.error)


def test_sky_dso_lookup_empty_args_returns_failure_envelope(full_agent):
    """空入参是参数缺失，不是内部错误。"""
    res = full_agent.tool_registry.call("sky_dso_lookup", {})
    assert res.success is False
    assert res.error == "bad_param", res.error
    assert "name" in res.content


def test_lrpt_viterbi_vectorized_is_bit_exact_and_bounded():
    """向量化 ACS 必须与编码器往返一致（BER=0），且不能再出现 30s 级吞吐。

    2026-12-11 全量模糊：`lrpt_decode_full` 给 5 万符号耗时 30.3s（SLOW）。
    旧实现逐状态做 np.array 小分配；向量化后同样的输入 0.6s，逐位相同。
    """
    import time

    import numpy as np

    from mbdsdr_ai import satdump_adapter as SA

    n = 20000
    rng = np.random.default_rng(11)
    info = rng.integers(0, 2, n)
    g1, g2 = SA.LRPT_VITERBI_POLYS
    state = 0
    enc = np.empty(2 * (n + 6), dtype=float)
    for i, bit in enumerate(np.concatenate([info, np.zeros(6, dtype=int)])):
        reg = (state << 1) | int(bit)
        enc[2 * i] = 1.0 if bin(reg & g1).count("1") % 2 else -1.0
        enc[2 * i + 1] = 1.0 if bin(reg & g2).count("1") % 2 else -1.0
        state = (state >> 1) | (int(bit) << 5)

    t0 = time.time()
    bits = SA.LRPTDecoder().viterbi_decode(enc)
    elapsed = time.time() - t0
    assert np.array_equal(bits[:n], info)
    # 旧实现 2 万符号约 10s；6s 阈值给向量化实现留足机器噪声余量
    assert elapsed < 6.0, f"{elapsed:.1f}s"


def test_harness_baseline_respects_declared_numeric_range():
    """审计/模糊的替身值必须满足工具自己声明的区间。

    2026-12-11：`fft_filter_design` 的 f1/f2 是归一化频率（≤0.5），通用替身
    给 1.0，注册层拒绝后可用性审计把它记成「诚实不可用」——证据是假的。
    这里钉住：替身值落在 schema 的 `minimum`/`maximum` 内。
    """
    sys.path.insert(0, os.path.join(_ROOT, "tests"))
    import tool_param_smoke as tps

    assert tps._coerce_to_schema(
        1.0, {"type": "number", "minimum": 0, "maximum": 0.5}) == 0.5
    assert tps._coerce_to_schema(-5, {"type": "number", "minimum": 0}) == 0
    assert tps._coerce_to_schema(1, {"type": "integer", "minimum": 2}) == 2
    assert tps._coerce_to_schema(1.5, {"type": "integer", "minimum": 2}) == 2
    assert tps._coerce_to_schema(1.0, {"type": "number"}) == 1.0


def test_valid_numeric_args_still_pass():
    schema = {"type": "object", "properties": {
        "frequency_hz": {"type": "number"},
        "sample_rate": {"type": "number"},
        "iq": {"type": "array", "items": {"type": "number"}},
    }, "required": ["frequency_hz", "sample_rate", "iq"]}
    assert validate_arguments(schema, {
        "frequency_hz": 100e6, "sample_rate": 2.4e6,
        "iq": [0.5, -0.5] * 4}) == []


# ── 2. 注册表层：非法值不得进入 handler ──────────────────────────
def _registry_with(handler, props, required=None):
    reg = ToolRegistry()
    reg.register(
        name="probe_tool", description="P14 守卫探针",
        parameters={"type": "object", "properties": props,
                    "required": required or list(props)},
        handler=handler, category="test")
    return reg


def test_nan_frequency_never_reaches_handler():
    """典型静默接受：NaN 频率被当成 100 MHz 调——必须在 handler 之前拒绝。"""
    called = []

    def handler(args):
        called.append(args)
        return ToolResult(success=True, content="已调谐到 100 MHz")

    reg = _registry_with(handler, {"frequency_hz": {"type": "number"}})
    for bad in (float("nan"), float("inf"), "NaN", 1e300, -100e6):
        r = reg.call("probe_tool", {"frequency_hz": bad})
        assert r.success is False
        assert r.error == "param_out_of_range"
        assert r.content.strip()
    assert called == []  # handler 一次都没被调用


def test_failure_without_error_code_is_structured():
    """handler 只回失败正文、不给码时，注册表统一补 handler_error。"""
    reg = _registry_with(
        lambda a: {"success": False, "content": "样本为空，未执行"},
        {"x": {"type": "number"}})
    r = reg.call("probe_tool", {"x": 1})
    assert r.success is False
    assert r.error == "handler_error"
    assert r.content.strip()


# ── 2b. 数组下限（minItems）必须写进真实 schema ──────────────────
# 背景：handler 里的「至少 N 个」是运行期知识，模型看不到；schema 才是
# 模型可读的契约。更糟的是欠定最小二乘会静默给出 rms≈0 的假解。
def test_spp_locate_schema_requires_four_satellites():
    reg = ToolRegistry()
    reg.register_rtklib_tools()
    sat3 = [[15600000.0, 7540000.0, 20100000.0]] * 3
    res = reg.call("spp_locate", {
        "rs": sat3, "dts": [0.0, 0.0, 0.0], "pr": [2.1e7] * 3})
    assert res.success is False
    assert res.error == "param_out_of_range"
    assert "4" in res.content


def test_spp_locate_with_four_satellites_still_solves():
    import numpy as np
    from mbdsdr_ai import rtklib_adapter as ra

    rr_true = np.array([6378137.0 + 100.0, 0.0, 0.0])
    rs_l, pr_l = [], []
    for d in [(1.0, 0.3, 0.2), (0.2, 1.0, 0.3), (0.3, 0.2, 1.0),
              (-0.5, 0.6, 0.6)]:
        dv = np.array(d) / np.linalg.norm(d)
        rs = dv * 26560000.0
        r, _ = ra.CoordinateConverter.geodist(rs, rr_true)
        rs_l.append(rs.tolist())
        pr_l.append(float(r))
    reg = ToolRegistry()
    reg.register_rtklib_tools()
    res = reg.call("spp_locate",
                   {"rs": rs_l, "dts": [0.0] * 4, "pr": pr_l})
    assert res.success is True, res.content
    assert res.data["n_sat"] == 4


def test_array_df_schema_requires_two_elements():
    from mbdsdr_ai.df_position import register_tool_registry as reg_df
    reg = ToolRegistry()
    reg_df(reg)
    res = reg.call("array_correlator_df", {
        "snapshots": [[1 + 0j, 0 + 0j]],
        "freq_hz": 145e6,
        "element_positions_m": [[0.0, 0.0]],
    })
    assert res.success is False
    assert res.error == "param_out_of_range"
    assert "2" in res.content


def test_tdoa_schema_requires_three_stations():
    from mbdsdr_ai.df_position import register_tool_registry as reg_df
    reg = ToolRegistry()
    reg_df(reg)
    res = reg.call("multistation_tdoa_fix", {
        "stations_m": [[0.0, 0.0], [1000.0, 0.0]],
        "tdoa_s": [0.0, 1e-6],
    })
    assert res.success is False
    assert res.error == "param_out_of_range"
    assert "3" in res.content


# ── 3. 抽样轰炸（全量手动跑 scripts/tool_param_fuzz.py）───────────
@pytest.fixture(scope="module")
def fuzz_sample():
    import tool_param_fuzz as fuzz

    names = fuzz._first_class_names() or []
    sample = [n for n in SAMPLE_TOOLS if n in names] or list(SAMPLE_TOOLS)
    return fuzz.run_fuzz(only=sample, timeout=3.0)


def test_sample_has_no_crash_hang_or_silent_accept(fuzz_sample):
    assert len(fuzz_sample) >= 20, "抽样调用数过少，用例生成可能失效"
    bad = [r for r in fuzz_sample
           if r["class"] in ("CRASH", "HANG", "SILENT", "UNSTRUCT")]
    assert not bad, "\n".join(
        f"[{r['class']}] {r['tool']} {r['case']}: {r['detail']}" for r in bad)


def test_typical_silent_accept_lock(fuzz_sample):
    """cantenna_design 的 NaN 频率曾被当成合法频率算出结果——回归锁。"""
    rec = [r for r in fuzz_sample
           if r["tool"] == "cantenna_design" and r["case"] == "numeric_nan"]
    assert rec, "抽样里缺少 cantenna_design 的 NaN 频率用例"
    assert rec[0]["class"] == "OK"
    assert "param_out_of_range" in rec[0]["detail"]


def test_long_text_roundtrip_is_bounded():
    """P13 挂死收口：10 万字符文本必须秒回结构化错误，不许跑 DSP 挂死。

    实测（见 docs/code-guards.md）：优化前 feldhell 2000 字符已 1.1GB RSS、
    4000 字符被 2.5GB 监控强杀；psk31 8000 字符 884MB；rtty 8000 字符超 2.5GB。
    上限 3000 字符后，超限路径不做调制解调。
    """
    import time

    from mbdsdr_ai.fldigi_modes import register_fldigi_modes_tools

    reg = ToolRegistry()
    register_fldigi_modes_tools(reg)
    for name in ("feldhell_decode", "psk31_decode", "rtty_decode"):
        started = time.perf_counter()
        res = reg.call(name, {"text": "A" * 100_000})
        elapsed = time.perf_counter() - started
        assert res.success is False, name
        assert res.error == "param_out_of_range", f"{name}: {res.error!r}"
        assert elapsed < 5.0, f"{name} 仍可能挂死：{elapsed:.2f}s"


def test_text_roundtrip_limit_is_declared_in_schema():
    """上限必须写进工具 schema 描述：模型/用户提前知道，不是偷偷截断。"""
    from mbdsdr_ai.fldigi_modes import register_fldigi_modes_tools

    reg = ToolRegistry()
    register_fldigi_modes_tools(reg)
    for name in ("feldhell_decode", "psk31_decode", "rtty_decode"):
        params = reg.tools[name]["definition"]["function"]["parameters"]
        desc = params["properties"]["text"]["description"]
        assert "3000" in desc, f"{name} schema 未声明上限：{desc}"
        assert "上限" in desc


def test_over_limit_boundary_is_rejected_instantly():
    from mbdsdr_ai.fldigi_modes import MAX_ROUNDTRIP_TEXT, register_fldigi_modes_tools

    reg = ToolRegistry()
    register_fldigi_modes_tools(reg)
    res = reg.call("rtty_decode", {"text": "A" * (MAX_ROUNDTRIP_TEXT + 1)})
    assert res.success is False
    assert res.error == "param_out_of_range"
    assert res.data["limit"] == MAX_ROUNDTRIP_TEXT


def test_bell103_modulate_also_caps_text_length():
    """L38 的第 4 个工具：Bell103 调制此前没有上限，10 万字符直接进 DSP。

    300 baud / 48 kHz 下每字符扩成 1600 采样，10 万字符 ≈ 1.6e8 个 float；
    与三个 fldigi 文本工具同口径：超限秒回 `param_out_of_range`，不截断。
    """
    import time

    from mbdsdr_ai.minimodem_adapter import (
        MAX_BELL103_TEXT, register_minimodem_tools,
    )

    reg = ToolRegistry()
    register_minimodem_tools(reg)
    started = time.perf_counter()
    res = reg.call("bell103_modulate_text", {"text": "A" * 100_000})
    elapsed = time.perf_counter() - started
    assert res.success is False
    assert res.error == "param_out_of_range"
    assert res.data == {"param": "text", "length": 100_000,
                        "limit": MAX_BELL103_TEXT}
    assert elapsed < 5.0, f"bell103_modulate_text 仍可能挂死：{elapsed:.2f}s"

    ok = reg.call("bell103_modulate_text", {"text": "A" * MAX_BELL103_TEXT})
    assert ok.success is True, ok.content


def test_bell103_limit_is_declared_in_schema_and_matches_fldigi():
    """上限要写进 schema（模型提前知道），且与 fldigi 的往返上限同值。"""
    from mbdsdr_ai.fldigi_modes import MAX_ROUNDTRIP_TEXT
    from mbdsdr_ai.minimodem_adapter import (
        MAX_BELL103_TEXT, register_minimodem_tools,
    )

    assert MAX_BELL103_TEXT == MAX_ROUNDTRIP_TEXT, (
        "Bell103 与 fldigi 文本工具的上限必须同口径，否则文档与用户预期会分叉")
    reg = ToolRegistry()
    register_minimodem_tools(reg)
    text_schema = (reg.tools["bell103_modulate_text"]["definition"]
                   ["function"]["parameters"]["properties"]["text"])
    assert text_schema["maxLength"] == MAX_BELL103_TEXT
    assert str(MAX_BELL103_TEXT) in text_schema["description"]
    assert "不截断" in text_schema["description"]


def _amr_agent():
    """只搭 AMR 工具面，不构造整个 Agent（后者会拉起全部工具与外部依赖）。"""
    from mbdsdr_ai.agent import MBDSDRAgent
    from mbdsdr_ai.amr import AMRClassifier

    agent = object.__new__(MBDSDRAgent)
    agent.tool_registry = ToolRegistry()
    agent.amr_classifier = AMRClassifier()
    agent._register_amr_tools()
    return agent


def test_enum_params_reject_out_of_range_values_before_handler():
    """L40：枚举值进 schema 后，越界值在注册表层被拒，不进 handler 抛 ValueError。

    `amr_add_sample` 的 handler 里是 ``ModulationType(args["label"])``，
    `mfsk_decode` 的 handler 里是 ``MFSKModem(mode)``——两者对非法值都会
    抛 ValueError，被上层兜成 ``exception:ValueError``，调用方既不知道
    可选值，也拿不到结构化错误码。
    """
    from mbdsdr_ai.fldigi_modes import register_fldigi_modes_tools

    agent = _amr_agent()
    before = agent.amr_classifier.get_stats()["total_samples"]
    res = agent.tool_registry.call(
        "amr_add_sample", {"iq_samples": [0.5, 0.0] * 32, "label": "BOGUS"})
    assert res.success is False
    assert res.error == "param_not_in_enum", res.error
    assert "BOGUS" in res.content
    # handler 没跑：训练集不能被非法标注污染
    assert agent.amr_classifier.get_stats()["total_samples"] == before

    reg = ToolRegistry()
    register_fldigi_modes_tools(reg)
    res = reg.call("mfsk_decode", {"mode": "MFSK64"})
    assert res.success is False
    assert res.error == "param_not_in_enum", res.error

    # 合法值仍照常工作（拒绝只针对越界）
    ok = agent.tool_registry.call(
        "amr_add_sample", {"iq_samples": [0.5, 0.0] * 32, "label": "FSK"})
    assert ok.success is True, ok.content
    assert agent.amr_classifier.get_stats()["total_samples"] == before + 1
    ok = reg.call("mfsk_decode", {"mode": "MFSK8"})
    assert ok.success is True, ok.content


def test_enum_params_declared_in_schema_match_sources():
    """schema 的 enum 必须与代码里的枚举源同源，否则两边会静默分叉。"""
    from mbdsdr_ai.amr import ModulationType
    from mbdsdr_ai.fldigi_modes import MFSKModem, register_fldigi_modes_tools

    agent = _amr_agent()
    label = (agent.tool_registry.tools["amr_add_sample"]["definition"]
             ["function"]["parameters"]["properties"]["label"])
    assert label["enum"] == [m.value for m in ModulationType]
    assert "schema 层被拒" in label["description"]

    reg = ToolRegistry()
    register_fldigi_modes_tools(reg)
    mode = (reg.tools["mfsk_decode"]["definition"]["function"]
            ["parameters"]["properties"]["mode"])
    assert mode["enum"] == sorted(MFSKModem.MODES)
    assert "schema 层被拒" in mode["description"]


def test_pcm_psk_pm_output_cap_rejects_instead_of_huge_alloc():
    """L39：合法参数组合也能产出 1.6e8 采样（160 bit @ 1.024 MS/s ÷ 1 bps）。

    旧行为是直接分配（complex64 1.3 GB，exp 中间量再翻倍），默认 10s 预算被
    记成超时。现按输出采样数上限结构化拒绝，不截断波形。
    """
    import time

    from mbdsdr_ai.tc_uplink import MAX_PCM_PSK_PM_SAMPLES, register_tool_registry

    reg = ToolRegistry()
    register_tool_registry(reg)
    started = time.perf_counter()
    res = reg.call("pcm_psk_pm_modulate",
                   {"bits": [1, 0] * 80,
                    "sample_rate_hz": 1_024_000.0,
                    "bit_rate_hz": 1.0,
                    "subcarrier_hz": 12_000.0})
    elapsed = time.perf_counter() - started
    assert res.success is False
    assert res.error == "param_out_of_range", res.error
    assert res.data["limit"] == MAX_PCM_PSK_PM_SAMPLES
    assert res.data["planned_samples"] == 160 * 1_024_000
    assert elapsed < 5.0, f"超限仍可能大分配：{elapsed:.2f}s"


def test_pcm_psk_pm_cap_in_schema_and_normal_case_works():
    from mbdsdr_ai.tc_uplink import MAX_PCM_PSK_PM_SAMPLES, register_tool_registry

    reg = ToolRegistry()
    register_tool_registry(reg)
    fn = (reg.tools["pcm_psk_pm_modulate"]["definition"]["function"])
    params = fn["parameters"]
    assert str(MAX_PCM_PSK_PM_SAMPLES) in fn["description"]
    for name in ("sample_rate_hz", "bit_rate_hz"):
        assert str(MAX_PCM_PSK_PM_SAMPLES) in params["properties"][name]["description"]

    ok = reg.call("pcm_psk_pm_modulate",
                  {"bits": [1, 0] * 80,
                   "sample_rate_hz": 48_000.0,
                   "bit_rate_hz": 1_200.0,
                   "subcarrier_hz": 12_000.0})
    assert ok.success is True, ok.content
    assert ok.data["params"]["n_bits"] == 160
    assert ok.data["params"]["sps"] == 40.0


def test_fuzz_harness_rejects_unknown_only_names():
    """`--only` 打错名字必须报错退出，不许跑出 calls=0 的假绿。

    旧行为：`--only no_such_tool` → `calls=0 tools=0` 且退出码 0，看起来像
    「这个工具跑过了、全绿」，实际零覆盖。与本仓「空结果不得冒充成功」同族。
    """
    import importlib.util

    path = os.path.join(_ROOT, "scripts", "tool_param_fuzz.py")
    spec = importlib.util.spec_from_file_location("tool_param_fuzz_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _FakeReg:
        tools = {"known_tool": {}}

    orig = mod._build_agent
    mod._build_agent = lambda tmp: (object(), _FakeReg())
    try:
        with pytest.raises(mod.UnknownToolsError) as exc:
            mod.run_fuzz(only=["known_tool", "typo_tool"], timeout=1.0)
        assert exc.value.names == ["typo_tool"]
    finally:
        mod._build_agent = orig


def test_fuzz_render_escapes_control_bytes_in_evidence():
    """账本明细不得把回显原文里的 NUL/换行/竖线原样写进 markdown。

    2026-12-11 实测：`unicode_control` 用例回显了带 NUL 的路径，
    `--render` 落盘后 `docs/tool-param-fuzz.md` 被 grep 当成二进制文件
    （"binary file matches"），整份证据账不可检索。
    """
    import importlib.util

    path = os.path.join(_ROOT, "scripts", "tool_param_fuzz.py")
    spec = importlib.util.spec_from_file_location("tool_param_fuzz_render", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rec = {"tool": "probe_tool", "case": "unicode_control", "class": mod.HANDLED,
           "detail": "路径 abc\x00\x01\x1b\u202e汉\n第二行 | 竖线", "note": "",
           "must_reject": False, "stress": False, "input_size": 0,
           "mem_rss_peak_mb": 0.0, "mem_commit_peak_mb": 0.0,
           "mem_growth_mb": 0.0, "latency_s": 0.0, "args": "", "snippet": ""}
    md, counts = mod.render_md([rec])
    assert counts[mod.HANDLED] == 1
    assert "\x00" not in md and "\u202e" not in md
    assert "\\x00" in md and "\\n" in md and "\\|" in md
    # 单行表格：非通过项逐项那一行不能被换行截断
    row = next(l for l in md.splitlines() if "`probe_tool`" in l)
    assert "第二行" in row


def test_fuzz_memory_cap_aborts_case():
    """模糊测试自身的闸：单用例 commit 增长超限必须判 MEMORY 并中止。

    回归 2026-11-05 事故——`long_string` 把解码器喂到 17.2GB，拖死整机。
    """
    import time

    import tool_param_fuzz as fuzz

    if not fuzz._mem_probe_supported():
        pytest.skip(
            "缺：当前平台没有进程内存探针（非 Windows 且无 /proc/self/status）"
            "｜可跑：在 Windows 或带 /proc 的 Linux 上重跑"
            "｜区分：只有平台判定不支持才跳过；平台支持但 _mem_probe() 返回 None "
            "或抛错都会直接红")
    assert fuzz._mem_probe() is not None, (
        "平台应支持进程内存探针，但 _mem_probe() 返回 None：探针代码回归")

    held = []

    def handler(args):
        held.append(bytearray(64 * 1024 * 1024))
        time.sleep(0.6)
        return ToolResult(success=True, content="分配完成")

    reg = _registry_with(handler, {"x": {"type": "number"}})
    case = fuzz.Case("memory_bomb", {"x": 1}, False, "分配 64MB", stress=True, size=1)
    (res, exc, elapsed, hung, rss, commit, exceeded, growth) = fuzz._call_with_timeout(
        reg, "probe_tool", case.args, 10.0, mem_cap_mb=16.0)
    cat, detail = fuzz._judge(case, res, exc, elapsed, 10.0, 10.0,
                              commit, growth, exceeded, 16.0)
    assert cat == fuzz.MEMORY, detail
    assert growth > 16.0, f"commit 增长 {growth:.1f}MB 未被采样到"
    held.clear()
