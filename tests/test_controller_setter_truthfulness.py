# SPDX-License-Identifier: MIT
"""SDRController setter 真值回归：后端拒绝时 get_* 不得回谎。

背景：控制器曾先把请求值写进本地缓存再调后端，且不消费后端返回的 False。
于是「UI/MCP 看到的是请求值、硬件没动」——与 SDR 侧状态撒谎同一形态。
本文件钉住：失败不更新缓存、get_* 以后端回读为准、set_bandwidth 真下发。
"""
import sys
import os
from types import SimpleNamespace

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mbdsdr_ai.core.controller import SDRController, _RCShim  # noqa: E402
from mbdsdr_ai.core.errors import (  # noqa: E402
    SampleRateNotSupportedError, SDRUserError,
)


class _FakeRadio:
    """最小 duck-type 后端；可逐项模拟「显式拒绝」。"""

    def __init__(self, freq=98e6, sr=2.4e6, gain=20.0, bw=12.5e3):
        self.freq = float(freq)
        self.sr = float(sr)
        self.gain = float(gain)
        self.bw = float(bw)
        self.reject_freq = False
        self.reject_gain = False
        self.reject_sr = False
        self.reject_bw = False
        self.status = SimpleNamespace(error="")
        self.bw_set_calls = []

    def get_frequency(self):
        return self.freq

    def get_gain(self):
        return self.gain

    def get_sample_rate(self):
        return self.sr

    def set_frequency(self, hz):
        if self.reject_freq:
            self.status.error = "调谐器未接受该频率，硬件仍停在旧频"
            return False
        self.freq = float(hz)
        return True

    def set_gain(self, db):
        if self.reject_gain:
            self.status.error = "增益设置未落到硬件"
            return False
        self.gain = float(db)
        return True

    def set_sample_rate(self, sr):
        if self.reject_sr:
            self.status.error = "设备未接受该采样率"
            return False
        self.sr = float(sr)
        return True

    def set_bandwidth(self, hz):
        self.bw_set_calls.append(float(hz))
        if self.reject_bw:
            self.status.error = "带宽设置未落到硬件"
            return False
        self.bw = float(hz)
        return True


def _mk(fake):
    c = SDRController(backend=fake)
    c._connected = True
    return c


def test_set_frequency_failure_does_not_lie():
    fake = _FakeRadio(freq=98e6)
    c = _mk(fake)
    fake.reject_freq = True

    assert c.set_frequency(145e6) is False
    assert c.get_frequency() == 98e6, "失败后不得返回请求值"
    assert c.get_status().frequency_hz == 98e6
    assert "未接受该频率" in fake.status.error


def test_set_gain_failure_does_not_lie():
    fake = _FakeRadio(gain=20.0)
    c = _mk(fake)
    fake.reject_gain = True

    assert c.set_gain(40.0) is False
    assert c.get_gain() == 20.0
    assert c.get_status().gain_db == 20.0


def test_set_sample_rate_failure_does_not_lie():
    fake = _FakeRadio(sr=2.4e6)
    c = _mk(fake)
    fake.reject_sr = True

    with pytest.raises(SampleRateNotSupportedError):
        c.set_sample_rate(8e6)
    assert c.get_sample_rate() == 2.4e6, "抛错也不得把请求值写进缓存"
    assert c.get_status().sample_rate_hz == 2.4e6


def test_set_bandwidth_reaches_backend_and_failure_keeps_old_value():
    fake = _FakeRadio(bw=12.5e3)
    c = _mk(fake)

    assert c.set_bandwidth(15e3) is True
    assert fake.bw_set_calls == [15e3], "set_bandwidth 必须真下发后端"
    assert fake.bw == 15e3

    fake.reject_bw = True
    assert c.set_bandwidth(20e3) is False
    assert fake.bw == 15e3
    assert c._bandwidth_hz == 15e3, "失败不得覆盖本地缓存"


def test_rc_shim_reports_backend_truth():
    fake = _FakeRadio(freq=98e6, gain=20.0)
    c = _mk(fake)
    shim = _RCShim(c)
    fake.reject_freq = True

    assert shim.set_freq(145e6) is False
    assert shim.get_freq() == 98e6
    assert shim.get_gain() == 20.0


class _RejectingInitialHardware:
    """真实 OpenDevice 背后的驱动：首次采样率下发即把句柄判死。"""

    def __init__(self):
        self.close_calls = 0
        self._sample_rate = 2_400_000.0

    def read_bytes(self, _count):
        return b""

    @property
    def sample_rate(self):
        return self._sample_rate

    @sample_rate.setter
    def sample_rate(self, _value):
        raise OSError("sample rate rejected")

    def close(self):
        self.close_calls += 1


def test_disconnect_failure_retains_backend_for_retry(monkeypatch):
    """关闭未知不能丢句柄；旧后端未确认释放前不得打开新设备。"""
    class _CloseUntilRecovered:
        def __init__(self):
            self.close_calls = 0
            self.fail_close = True

        def close(self):
            self.close_calls += 1
            if self.fail_close:
                raise OSError("close unconfirmed")

    backend = _CloseUntilRecovered()
    c = SDRController(backend=backend)
    c._connected = True

    with pytest.raises(OSError, match="unconfirmed"):
        c.disconnect()
    assert c._pending_backend_closes[id(backend)] is backend

    # 尚未恢复时，connect 必须 fail-closed，不能去枚举/打开新硬件。
    import mbdsdr_ai.device_manager as dm
    opened = []

    class _DM:
        def list_devices(self):
            return []

        def open(self, target):
            opened.append(target)
            raise AssertionError("旧后端关闭未知时不应打开新设备")

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    with pytest.raises(SDRUserError, match="关闭结果未知"):
        c.connect("fake")
    assert opened == []

    backend.fail_close = False
    c.disconnect()
    assert backend.close_calls == 3
    assert c._pending_backend_closes == {}


def test_connect_waits_for_backend_already_closing(monkeypatch):
    """close() 尚在执行时，新 connect 不得穿过 pending 门打开新硬件。"""
    import threading

    entered = threading.Event()
    release_close = threading.Event()

    class _BlockingClose:
        def close(self):
            entered.set()
            assert release_close.wait(2.0)

    backend = _BlockingClose()
    c = SDRController(backend=backend)
    c._connected = True

    closer = threading.Thread(target=c.disconnect)
    closer.start()
    assert entered.wait(1.0)

    import mbdsdr_ai.device_manager as dm
    opened = []

    class _DM:
        def __init__(self, *args, **kwargs):
            pass

        def list_devices(self):
            return []

        def open(self, target):
            opened.append(target)
            raise AssertionError("旧后端仍在 close，不应打开新设备")

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    try:
        with pytest.raises(SDRUserError, match="正在关闭"):
            c.connect("fake")
        assert opened == []
    finally:
        release_close.set()
        closer.join(2.0)
    assert not closer.is_alive()


def test_connect_blocked_rollback_close_blocks_new_open(monkeypatch):
    """初始化失败的回滚 close 阻塞时，也必须对新 connect 关上闸门。"""
    import threading
    import mbdsdr_ai.device_manager as dm

    entered = threading.Event()
    release_close = threading.Event()

    class _Hardware:
        def read_bytes(self, _count):
            return b""

        @property
        def sample_rate(self):
            return 2_400_000.0

        @sample_rate.setter
        def sample_rate(self, _value):
            raise OSError("initial set failed")

        def close(self):
            entered.set()
            assert release_close.wait(2.0)

    info = dm.DeviceInfo(name="Fake", driver="rtlsdr", serial="SN-ROLLBACK",
                         identity={"driver": "rtlsdr", "serial": "SN-ROLLBACK"})

    class _DM:
        def __init__(self, *args, **kwargs):
            pass

        def list_devices(self):
            return [info]

        def open(self, target):
            return dm.OpenDevice(info, _Hardware())

    monkeypatch.setattr(dm, "DeviceManager", _DM)
    c = SDRController(owner_channel="cli")
    first = threading.Thread(
        target=lambda: _ignore_user_error(c, "SN-ROLLBACK"))
    first.start()
    assert entered.wait(1.0)
    try:
        with pytest.raises(SDRUserError, match="正在关闭"):
            c.connect("SN-ROLLBACK")
    finally:
        release_close.set()
        first.join(2.0)
    assert not first.is_alive()


def _ignore_user_error(controller, device_id):
    try:
        controller.connect(device_id)
    except SDRUserError:
        pass


def test_connect_failure_closes_real_handle_and_releases_claim(monkeypatch):
    """初始化失败不能只丢控制器引用；驱动和占用登记都必须归还。"""
    import mbdsdr_ai.device_manager as dm

    hardware = _RejectingInitialHardware()
    info = dm.DeviceInfo(
        name="FakeRadio", driver="rtlsdr", serial="SN-CLEANUP",
        identity={"driver": "rtlsdr", "serial": "SN-CLEANUP"})
    opened = dm.OpenDevice(info, hardware)
    opened._claim_key = "rtlsdr|serial:SN-CLEANUP"
    opened._claim_owner = "cli"
    released = []
    monkeypatch.setattr(
        dm, "_release_owner_claim",
        lambda key, owner=None, claim_id=None: released.append(
            (key, owner, claim_id)))

    class _DM:
        def __init__(self, owner_channel="mcp", owner_name=None):
            self.owner_channel = owner_channel
            self.owner_name = owner_name

        @staticmethod
        def list_devices():
            return [info]

        @staticmethod
        def open(target):
            return opened

    constructed = []

    class _RecordingDM(_DM):
        def __init__(self, owner_channel="mcp", owner_name=None):
            super().__init__(owner_channel, owner_name)
            constructed.append((owner_channel, owner_name))

    monkeypatch.setattr(dm, "DeviceManager", _RecordingDM)
    c = SDRController(owner_channel="cli")

    with pytest.raises(SDRUserError, match="初始参数未能生效"):
        c.connect("SN-CLEANUP")
    assert c.is_connected() is False
    assert c._backend is None
    assert hardware.close_calls == 1, "回滚必须真正关闭后端，不能只清空控制器引用"
    assert released == [("rtlsdr|serial:SN-CLEANUP", "cli", None)]
    assert constructed == [("cli", "mbdsdr-ai")]
