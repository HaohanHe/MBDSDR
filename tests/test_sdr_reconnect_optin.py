# SPDX-License-Identifier: MIT
"""SDR 常驻重连开关守卫。

全部使用调试信号源 / 假 connect / 临时配置目录：不打开真实硬件、不联网、
不依赖桌面 UI。开关默认开启，但只在**首次连接成功之后**生效，且不启动后台线程。
"""

from __future__ import annotations

import json
import os
import sys
import threading
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.core.controller import (  # noqa: E402
    SDR_AUTORECONNECT_ENV,
    SDR_AUTORECONNECT_KEY,
    SDR_RECONNECT_MAX_ATTEMPTS_KEY,
    SDRController,
    read_sdr_reconnect_policy,
)
from mbdsdr_ai.runtime_sources import RuntimeSources  # noqa: E402


@pytest.fixture(autouse=True)
def _no_switch_env(monkeypatch):
    """默认清掉开关环境变量，避免跑测机器的真实环境串进来。"""
    monkeypatch.delenv(SDR_AUTORECONNECT_ENV, raising=False)


def _controller(tmp_path) -> SDRController:
    return SDRController(backend=None, config_dir=str(tmp_path),
                         runtime_sources=RuntimeSources())


def _write_config(tmp_path, value, key=SDR_AUTORECONNECT_KEY) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({key: value}), encoding="utf-8")


class _FakeBackend:
    tuner_name = "FC0012"

    def __init__(self):
        self.closed = threading.Event()
        self.disconnect_calls = 0

    def set_sample_rate(self, _value):
        return True

    def set_frequency(self, _value):
        return True

    def set_gain(self, _value):
        return True

    def disconnect(self):
        self.disconnect_calls += 1
        self.closed.set()


def test_env_on_enables_only_after_first_successful_connect(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)

    # 还没连接：不启用、也没有监督器（不会自发连接）
    assert ctrl.sdr_reconnect_status()["enabled"] is False
    assert ctrl._sdr_supervisor is None

    assert ctrl.connect("debug") is True

    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is True
    assert status["source"] == "env"
    assert status["attempts"] == 0
    assert status["running"] is False, "自动 opt-in 不得启动后台线程"
    snap = ctrl.get_runtime_sources()["sdr"]["reconnect"]
    assert snap["enabled"] is True
    assert snap["source"] == "env"
    ctrl.shutdown()


@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_env_truthy_variants_enable(tmp_path, monkeypatch, value):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, value)
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    assert ctrl.sdr_reconnect_status()["enabled"] is True
    ctrl.shutdown()


def test_env_unset_enables_by_default_after_first_connect(tmp_path):
    ctrl = _controller(tmp_path)
    assert ctrl.sdr_reconnect_status()["enabled"] is False
    assert ctrl.connect("debug") is True
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is True
    assert status["source"] == "default"
    assert ctrl.get_runtime_sources()["sdr"]["reconnect"]["enabled"] is True
    ctrl.shutdown()


def test_config_false_disables_default_recovery(tmp_path):
    _write_config(tmp_path, False)
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is False
    assert status["source"] == "config"
    ctrl.shutdown()


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "maybe", ""])
def test_env_off_or_invalid_disables_and_beats_config(tmp_path, monkeypatch, value):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, value)
    # 配置文件写着开，但环境变量优先：必须仍为关
    _write_config(tmp_path, True)
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is False
    assert status["source"] == "env"
    ctrl.shutdown()


def test_config_key_enables_when_env_unset(tmp_path):
    _write_config(tmp_path, True)
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is True
    assert status["source"] == "config"
    assert status["max_attempts"] == 6
    ctrl.shutdown()


def test_configured_cap_reaches_actual_supervisor(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        SDR_AUTORECONNECT_KEY: True,
        SDR_RECONNECT_MAX_ATTEMPTS_KEY: 3,
    }), encoding="utf-8")
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is True
    assert status["max_attempts"] == 3
    assert ctrl.get_runtime_sources()["sdr"]["reconnect"]["max_attempts"] == 3
    ctrl.shutdown()


def test_policy_uses_bounded_default_and_config_cap(tmp_path, monkeypatch):
    monkeypatch.delenv(SDR_AUTORECONNECT_ENV, raising=False)
    policy = read_sdr_reconnect_policy(str(tmp_path))
    assert policy["enabled"] is True
    assert policy["max_attempts"] == 6
    assert policy["max_attempts_source"] == "default"

    _write_config(tmp_path, True)
    (tmp_path / "config.json").write_text(json.dumps({
        SDR_AUTORECONNECT_KEY: True,
        SDR_RECONNECT_MAX_ATTEMPTS_KEY: 3,
    }), encoding="utf-8")
    policy = read_sdr_reconnect_policy(str(tmp_path))
    assert policy["enabled"] is True
    assert policy["source"] == "config"
    assert policy["max_attempts"] == 3
    assert policy["max_attempts_source"] == "config"


def test_policy_invalid_cap_never_becomes_infinite(tmp_path, monkeypatch):
    monkeypatch.delenv(SDR_AUTORECONNECT_ENV, raising=False)
    for raw in (0, -4, 999, True, "many", None):
        (tmp_path / "config.json").write_text(json.dumps({
            SDR_AUTORECONNECT_KEY: True,
            SDR_RECONNECT_MAX_ATTEMPTS_KEY: raw,
        }), encoding="utf-8")
        policy = read_sdr_reconnect_policy(str(tmp_path))
        assert 1 <= policy["max_attempts"] <= 20
        assert policy["max_attempts"] == 6


def test_env_off_beats_config_policy(tmp_path, monkeypatch):
    _write_config(tmp_path, True)
    (tmp_path / "config.json").write_text(json.dumps({
        SDR_AUTORECONNECT_KEY: True,
        SDR_RECONNECT_MAX_ATTEMPTS_KEY: 4,
    }), encoding="utf-8")
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "0")
    policy = read_sdr_reconnect_policy(str(tmp_path))
    assert policy["enabled"] is False
    assert policy["source"] == "env"
    assert policy["max_attempts"] == 4


def test_no_spontaneous_connect_before_first_connect(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)
    calls = []
    monkeypatch.setattr(
        SDRController, "connect",
        lambda self, device_id: calls.append(device_id) or True)

    for _ in range(3):
        assert ctrl.sdr_reconnect_tick() is False
    assert calls == [], "未连接时不得自发尝试连接"
    assert ctrl._backend is None
    assert ctrl._last_device_id == ""
    assert ctrl.sdr_reconnect_status()["enabled"] is False


def test_disable_prevents_further_attempts(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    assert ctrl.sdr_reconnect_status()["enabled"] is True

    closed = ctrl.disable_sdr_autoreconnect()
    assert closed["enabled"] is False

    calls = []
    monkeypatch.setattr(
        ctrl, "connect", lambda device_id: calls.append(device_id) or True)
    for _ in range(3):
        ctrl.sdr_reconnect_tick()
    assert calls == [], "显式关闭后 tick 不得再发起连接"
    ctrl.shutdown()


def test_manual_connect_after_disable_does_not_reenable(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    ctrl.disable_sdr_autoreconnect()

    # 用户显式关闭的意图压过 opt-in：再手动连接成功也不自动拉起
    assert ctrl.connect("debug") is True
    assert ctrl.sdr_reconnect_status()["enabled"] is False
    ctrl.shutdown()


def test_disconnect_stops_supervisor(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    assert ctrl.sdr_reconnect_status()["enabled"] is True

    ctrl.disconnect()
    assert ctrl.is_connected() is False
    assert ctrl.sdr_reconnect_status()["enabled"] is False
    ctrl.shutdown()


def test_disconnect_during_inflight_reconnect_closes_late_backend(
        tmp_path, monkeypatch):
    """显式断开必须取消在途自动连接，迟到的句柄不能重新上线。"""
    import mbdsdr_ai.device_manager as dm

    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    class _LateBackend:
        tuner_name = "FC0012"

        def set_sample_rate(self, _value):
            return True

        def set_frequency(self, _value):
            return True

        def set_gain(self, _value):
            return True

        def disconnect(self):
            closed.set()

    backend = _LateBackend()

    class _DM:
        def __init__(self, owner_channel="mcp", owner_name=None):
            self.owner_channel = owner_channel
            self.owner_name = owner_name

        @staticmethod
        def list_devices():
            return [SimpleNamespace(device_key="fake", serial="", name="FakeRadio")]

        @staticmethod
        def open(_target):
            entered.set()
            assert release.wait(2.0)
            return backend

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    ctrl = _controller(tmp_path)
    ctrl.enable_sdr_autoreconnect("fake", start_thread=False)

    result = []
    worker = threading.Thread(
        target=lambda: result.append(ctrl.sdr_reconnect_tick()), daemon=True)
    worker.start()
    assert entered.wait(1.0), "自动重连未进入设备打开"

    ctrl.disconnect()
    release.set()
    worker.join(2.0)

    assert not worker.is_alive()
    assert result == [False]
    assert ctrl.is_connected() is False
    assert ctrl._backend is None
    assert ctrl.sdr_reconnect_status()["enabled"] is False
    assert closed.is_set(), "迟到打开的 backend 必须关闭，不能遗留在后台占用设备"
    ctrl.shutdown()


def test_explicit_disconnect_after_teardown_invalidates_pending_connect(
        tmp_path, monkeypatch):
    """connect 预留代次后发生的显式断开，必须让本次 connect 失效。"""
    import mbdsdr_ai.device_manager as dm

    opened = []

    class _DM:
        def __init__(self, owner_channel="mcp", owner_name=None):
            self.owner_channel = owner_channel
            self.owner_name = owner_name

        @staticmethod
        def list_devices():
            return [SimpleNamespace(device_key="fake", serial="", name="FakeRadio")]

        @staticmethod
        def open(_target):
            backend = _FakeBackend()
            opened.append(backend)
            return backend

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    ctrl = _controller(tmp_path)
    original_disconnect = ctrl._disconnect_current
    raced = False

    def _disconnect_then_race(**kwargs):
        nonlocal raced
        result = original_disconnect(**kwargs)
        if not raced:
            raced = True
            # 精确卡在旧实现的 teardown 与 generation snapshot 之间。
            ctrl.disconnect()
        return result

    monkeypatch.setattr(ctrl, "_disconnect_current", _disconnect_then_race)

    assert ctrl.connect("fake") is False
    assert raced is True
    assert opened == [], "已失效的 connect 不应再打开设备"
    assert ctrl.is_connected() is False
    assert ctrl._backend is None
    ctrl.shutdown()


def test_stale_teardown_cannot_stop_newer_derived_resources(tmp_path, monkeypatch):
    """旧 teardown 越过首次检查后，不得继续停掉新连接的音视频/扫描/解码。"""
    ctrl = _controller(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    later_calls = []

    def blocked_stop_audio():
        entered.set()
        assert release.wait(2.0)

    monkeypatch.setattr(ctrl, "stop_audio", blocked_stop_audio)
    monkeypatch.setattr(ctrl, "_stop_all_scans", lambda: later_calls.append("scans"))
    monkeypatch.setattr(ctrl, "_stop_all_decoders", lambda: later_calls.append("decoders"))
    monkeypatch.setattr(ctrl, "stop_recording", lambda: later_calls.append("recording"))
    with ctrl._connection_state_lock:
        ctrl._connection_generation = 1
    worker = threading.Thread(
        target=ctrl._disconnect_current,
        kwargs={"preserve_reconnect": False, "connection_generation": 1},
        daemon=True,
    )
    worker.start()
    try:
        assert entered.wait(1.0)
        with ctrl._connection_state_lock:
            ctrl._connection_generation = 2
        release.set()
        worker.join(2.0)
    finally:
        release.set()
        worker.join(2.0)

    assert not worker.is_alive()
    assert later_calls == [], "旧代次清理触发了新连接的派生资源"
    ctrl.shutdown()


def test_concurrent_connects_cannot_overwrite_or_leak_late_backend(
        tmp_path, monkeypatch):
    """两个 connect 即使同时越过 teardown，也只能安装最后预留的代次。"""
    import mbdsdr_ai.device_manager as dm

    teardown_barrier = threading.Barrier(2)
    teardown_lock = threading.Lock()
    teardown_calls = 0
    entered = {name: threading.Event() for name in ("first", "second")}
    release = {name: threading.Event() for name in ("first", "second")}
    backends = {name: _FakeBackend() for name in ("first", "second")}

    class _DM:
        def __init__(self, owner_channel="mcp", owner_name=None):
            self.owner_channel = owner_channel
            self.owner_name = owner_name

        @staticmethod
        def list_devices():
            return [
                SimpleNamespace(device_key=name, serial="", name=name)
                for name in ("first", "second")
            ]

        @staticmethod
        def open(target):
            name = target.device_key
            entered[name].set()
            assert release[name].wait(2.0)
            return backends[name]

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    ctrl = _controller(tmp_path)
    original_disconnect = ctrl._disconnect_current

    def _barrier_teardown(**kwargs):
        nonlocal teardown_calls
        result = original_disconnect(**kwargs)
        with teardown_lock:
            teardown_calls += 1
            wait_at_barrier = teardown_calls <= 2
        if wait_at_barrier:
            teardown_barrier.wait(timeout=2.0)
        return result

    monkeypatch.setattr(ctrl, "_disconnect_current", _barrier_teardown)
    results = {}
    errors = {}

    def _connect(name):
        try:
            results[name] = ctrl.connect(name)
        except Exception as exc:  # 把线程内失败带回主断言，避免假通过。
            errors[name] = exc

    threads = {
        name: threading.Thread(target=_connect, args=(name,), daemon=True)
        for name in ("first", "second")
    }
    for thread in threads.values():
        thread.start()
    try:
        assert entered["second"].wait(1.0), "第二个 connect 未进入设备打开"

        # 新实现会在 barrier 后的代次检查处拒绝旧 attempt，根本不 open；
        # 旧实现两边读到同一代次，first 会进入 open 并错误安装。
        release["first"].set()
        threads["first"].join(2.0)
        assert not threads["first"].is_alive()
        assert not errors, errors
        assert results["first"] is False, "旧代次即使先完成也不能安装"
        assert entered["first"].is_set() is False
        assert backends["first"].disconnect_calls == 0
        assert ctrl._backend is None
        assert ctrl.is_connected() is False

        release["second"].set()
        threads["second"].join(2.0)
        assert not threads["second"].is_alive()
        assert not errors, errors
        assert results["second"] is True
        assert ctrl._backend is backends["second"]
        assert ctrl.is_connected() is True
        assert backends["second"].closed.is_set() is False
    finally:
        for event in release.values():
            event.set()
        for thread in threads.values():
            thread.join(2.0)
        ctrl.shutdown()

    assert backends["first"].disconnect_calls == 0
    assert backends["second"].disconnect_calls == 1


def test_concurrent_connect_closes_late_handle_without_replacing_newer_backend(
        tmp_path, monkeypatch):
    """旧 connect 的 open 即使已经返回，也只能关闭句柄，不能覆盖新连接。"""
    import mbdsdr_ai.device_manager as dm

    entered = {name: threading.Event() for name in ("first", "second")}
    release = {name: threading.Event() for name in ("first", "second")}
    backends = {name: _FakeBackend() for name in ("first", "second")}

    class _DM:
        def __init__(self, owner_channel="mcp", owner_name=None):
            self.owner_channel = owner_channel
            self.owner_name = owner_name

        @staticmethod
        def list_devices():
            return [
                SimpleNamespace(device_key=name, serial="", name=name)
                for name in ("first", "second")
            ]

        @staticmethod
        def open(target):
            name = target.device_key
            entered[name].set()
            assert release[name].wait(2.0)
            return backends[name]

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    ctrl = _controller(tmp_path)
    results = {}
    errors = {}

    def _connect(name):
        try:
            results[name] = ctrl.connect(name)
        except Exception as exc:
            errors[name] = exc

    threads = {
        name: threading.Thread(target=_connect, args=(name,), daemon=True)
        for name in ("first", "second")
    }
    threads["first"].start()
    try:
        assert entered["first"].wait(1.0)
        threads["second"].start()
        assert entered["second"].wait(1.0)

        release["second"].set()
        threads["second"].join(2.0)
        assert not threads["second"].is_alive()
        assert not errors, errors
        assert results["second"] is True
        assert ctrl._backend is backends["second"]

        release["first"].set()
        threads["first"].join(2.0)
        assert not threads["first"].is_alive()
        assert not errors, errors
        assert results["first"] is False
        assert backends["first"].closed.is_set()
        assert backends["first"].disconnect_calls == 1
        assert ctrl._backend is backends["second"]
        assert ctrl.is_connected() is True
        assert backends["second"].closed.is_set() is False
    finally:
        for event in release.values():
            event.set()
        for thread in threads.values():
            if thread.ident is not None:
                thread.join(2.0)
        ctrl.shutdown()

    assert backends["second"].disconnect_calls == 1


def test_shutdown_stops_supervisor(tmp_path, monkeypatch):
    monkeypatch.setenv(SDR_AUTORECONNECT_ENV, "1")
    ctrl = _controller(tmp_path)
    assert ctrl.connect("debug") is True
    assert ctrl.sdr_reconnect_status()["enabled"] is True

    ctrl.shutdown()
    assert ctrl.is_connected() is False
    status = ctrl.sdr_reconnect_status()
    assert status["enabled"] is False
    assert status["running"] is False
