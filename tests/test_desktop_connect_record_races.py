# SPDX-License-Identifier: MIT
"""Deterministic desktop connect/record race regressions (no hardware).

Each race is held at its callback boundary, invalidated by a newer user/session
intent, then released.  Assertions cover the resulting files and live backend,
not timing distributions or sleeps.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from types import SimpleNamespace

_log = logging.getLogger(__name__)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MBDSDR_OFFLINE", "1")
os.environ.setdefault("MBDSDR_NULL_AUDIO", "1")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _path in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import pytest  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp(isolated_profile):
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture(scope="module")
def window(qapp, isolated_profile):
    from main_window import MainWindow

    w = MainWindow()
    yield w
    try:
        w._teardown_connection()
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask the test result
        _log.debug("夹具收尾拆连接失败（不影响断言结论）: %s", exc)
    w.close()


class _GatedConnectBackend:
    """connect() stays blocked until the test invalidates the attempt."""

    def __init__(self):
        self.device = SimpleNamespace(name="GatedSDR", max_gain=0.0)
        self.status = SimpleNamespace(error="", connected=False)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.disconnect_calls = 0

    def connect(self):
        self.entered.set()
        if not self.release.wait(2.0):
            raise RuntimeError("test did not release gated connect")
        self.status.connected = True
        return True

    def disconnect(self):
        self.disconnect_calls += 1
        self.status.connected = False

    def get_status(self):
        return self.status


def _stub_connect_side_effects(window, monkeypatch):
    started = []
    monkeypatch.setattr(window, "_start_iq_streams", lambda: started.append(True))
    for name in ("_apply_connect_params", "_sync_adsb_tuner_limit",
                 "_backfill_real_rf_readings", "_refresh_tx_readout",
                 "_refresh_tx_button_state", "_update_status_bar"):
        monkeypatch.setattr(window, name, lambda *args, **kwargs: None,
                            raising=False)
    return started


def test_active_gateway_lease_blocks_desktop_connect(window, monkeypatch):
    """活动头显租约必须在拆旧连接/开硬件前否决桌面连接。"""
    from types import SimpleNamespace

    window._teardown_connection()
    calls = []

    class Backend:
        device = SimpleNamespace(name="LeaseBlockedSDR", max_gain=0.0)
        status = SimpleNamespace(connected=False, error="")

        def connect(self):
            calls.append("connect")
            return True

    lease = {"active": True, "lease": {
        "lease_id": "lease-test", "role": "headset", "name": "头显",
        "expires_unix": 4_000_000_000.0}}
    window._device_gateway_dialog = SimpleNamespace(
        _gateway=SimpleNamespace(
            sdr_lease_enabled=True,
            sdr_leases=SimpleNamespace(status=lambda: lease)))
    try:
        assert window._connect_backend(Backend()) is False
        assert calls == [], "租约冲突时不得打开硬件"
        assert window._active_sdr_backend is None
        assert "租约" in window.statusBar().currentMessage()
    finally:
        window._device_gateway_dialog = None
        window._teardown_connection()


def test_unknown_gateway_lease_state_blocks_desktop_connect(window):
    """租约状态不可读时按未知处理，不能绕过仲裁强连。"""
    from types import SimpleNamespace

    window._teardown_connection()
    calls = []

    class Backend:
        device = SimpleNamespace(name="UnknownLeaseSDR", max_gain=0.0)
        status = SimpleNamespace(connected=False, error="")

        def connect(self):
            calls.append("connect")
            return True

    def broken():
        raise RuntimeError("lease registry unavailable")

    window._device_gateway_dialog = SimpleNamespace(
        _gateway=SimpleNamespace(
            sdr_lease_enabled=True,
            sdr_leases=SimpleNamespace(status=broken)))
    try:
        assert window._connect_backend(Backend()) is False
        assert calls == [], "租约未知时不得打开硬件"
        assert "无法确认" in window.statusBar().currentMessage()
    finally:
        window._device_gateway_dialog = None
        window._teardown_connection()


def test_failed_late_disconnect_keeps_desktop_arbitration_busy(window):
    """迟到后端关闭失败时仍可能持硬件，不得释放占用给头显。"""
    class Backend:
        status = SimpleNamespace(connected=True, error="")

        def disconnect(self):
            raise RuntimeError("close failed")

    window._teardown_connection()
    backend = Backend()
    token = window._reserve_sdr_connect()[0]
    assert token is not None
    try:
        window._close_late_backend(backend, "test close failure",
                                   reservation_token=token)
        assert window._device_sdr_busy() is True
        assert id(backend) in window._sdr_disconnect_unknown
    finally:
        with window._sdr_arbitration_lock:
            window._sdr_disconnect_unknown.clear()
            window._sdr_connect_reservation = None


def test_failed_active_disconnect_keeps_desktop_arbitration_busy(window):
    """活动后端断开失败时保留占用所有者，不能签发新租约。"""
    class Backend:
        device = SimpleNamespace(name="CloseFailSDR", max_gain=0.0)
        status = SimpleNamespace(connected=True, error="")

        def disconnect(self):
            raise RuntimeError("close failed")

    window._teardown_connection()
    backend = Backend()
    token = window._reserve_sdr_connect()[0]
    window._active_sdr_backend = backend
    try:
        window._teardown_connection()
        assert window._device_sdr_busy() is True
        assert id(backend) in window._sdr_disconnect_unknown
    finally:
        with window._sdr_arbitration_lock:
            window._sdr_disconnect_unknown.clear()
            window._sdr_connect_reservation = None
            window._active_sdr_backend = None


def test_auto_connect_timeout_completion_invalidates_before_close(
        window, monkeypatch):
    """超时后才完成的当前尝试，关闭前必须作废回调，不能重新安装已关闭后端。"""
    calls = []

    class Backend:
        device = SimpleNamespace(name="TimeoutSDR", max_gain=0.0)
        status = SimpleNamespace(connected=True, error="")

        def disconnect(self):
            calls.append("disconnect")
            self.status.connected = False

    window._teardown_connection()
    backend = Backend()
    attempt = window._connect_attempt + 1
    token = object()
    window._connect_attempt = attempt
    window._connect_in_flight = False
    window._connect_worker = SimpleNamespace(is_alive=lambda: False)
    window._connect_contexts[attempt] = {
        "attempt": attempt, "backend": backend,
        "box": {"ok": True}, "waiting": False,
        "reservation_token": token,
    }
    monkeypatch.setattr(window, "_connect_backend", lambda *a, **k: False)
    monkeypatch.setattr(window, "_schedule_sdr_reconnect", lambda: None)
    try:
        window._on_auto_enum_ready({
            "auto_attempt": window._auto_enum_attempt,
            "backend": backend,
            "device": {"driver": "rtlsdr"},
        })
        assert calls == ["disconnect"]
        assert attempt not in window._connect_contexts
        assert window._connect_attempt != attempt
        window._on_connect_finished(attempt)
        assert window._active_sdr_backend is None
    finally:
        window._connect_contexts.clear()
        window._teardown_connection()


def test_stale_reservation_cleanup_cannot_clear_newer_attempt(window):
    """旧尝试的迟到清理只能释放自己的令牌，不能撤销新预留。"""
    window._teardown_connection()
    first = window._reserve_sdr_connect()[0]
    second = window._reserve_sdr_connect()[0]
    assert first is not None and second is not None and first is not second
    try:
        window._release_sdr_connect_reservation(first)
        assert window._device_sdr_busy() is True
        window._release_sdr_connect_reservation(second)
        assert window._device_sdr_busy() is False
    finally:
        window._release_sdr_connect_reservation(second)


def test_concurrent_desktop_reserve_and_headset_lease_have_one_winner(window):
    """共享仲裁锁下，桌面预留与头显签租约不能同时成功。"""
    from mbdsdr_ai.device_gateway import DeviceGateway, PairingRegistry

    window._teardown_connection()
    try:
        for _ in range(20):
            with window._sdr_arbitration_lock:
                window._sdr_connect_reservation = None
                window._sdr_disconnect_unknown.clear()
            registry = PairingRegistry(
                code_factory=lambda: "111111",
                token_factory=lambda: "headset-token")
            gw = DeviceGateway(
                registry=registry,
                rtl_tcp_provider=lambda: ("127.0.0.1", 1234),
                desktop_sdr_busy=window._device_sdr_busy,
                sdr_arbitration_lock=window._sdr_arbitration_lock)
            paired = registry.pair("111111", "头显", "headset")
            assert paired["ok"] is True
            window._device_gateway_dialog = SimpleNamespace(_gateway=gw)
            barrier = threading.Barrier(3)
            outcome = {}

            def reserve():
                barrier.wait()
                outcome["reserve"] = window._reserve_sdr_connect()

            def lease():
                barrier.wait()
                outcome["lease"] = gw.dispatch(
                    "POST", "/sdr/lease/v2", b"",
                    {"Authorization": "Bearer headset-token"})[0]

            a = threading.Thread(target=reserve, daemon=True)
            b = threading.Thread(target=lease, daemon=True)
            a.start()
            b.start()
            barrier.wait()
            a.join(2.0)
            b.join(2.0)
            assert not a.is_alive() and not b.is_alive()
            token, code, _ = outcome["reserve"]
            lease_status = outcome["lease"]
            assert ((token is not None and lease_status == 503)
                    or (token is None and code == "sdr_leased"
                        and lease_status == 200)), outcome
    finally:
        window._device_gateway_dialog = None
        with window._sdr_arbitration_lock:
            window._sdr_connect_reservation = None
            window._sdr_disconnect_unknown.clear()


def test_failed_old_disconnect_prevents_opening_replacement(window):
    """切换设备时旧后端关闭未知，必须中止新硬件 open。"""
    calls = []

    class OldBackend:
        device = SimpleNamespace(name="OldSDR", max_gain=0.0)
        status = SimpleNamespace(connected=True, error="")

        def disconnect(self):
            raise RuntimeError("old close failed")

    class NewBackend:
        device = SimpleNamespace(name="NewSDR", max_gain=0.0)
        status = SimpleNamespace(connected=False, error="")

        def connect(self):
            calls.append("connect")
            return True

    window._teardown_connection()
    old = OldBackend()
    window._active_sdr_backend = old
    window._sdr_connect_reservation = window._reserve_sdr_connect()[0]
    try:
        assert window._connect_backend(NewBackend()) is False
        assert calls == []
        assert window._device_sdr_busy() is True
        assert id(old) in window._sdr_disconnect_unknown
    finally:
        with window._sdr_arbitration_lock:
            window._sdr_disconnect_unknown.clear()
            window._sdr_connect_reservation = None
            window._active_sdr_backend = None


def test_disconnect_during_connect_rejects_normal_path_success(
        window, monkeypatch):
    """Task #285: a completed connect must not install/start after disconnect."""
    window._teardown_connection()
    backend = _GatedConnectBackend()
    started = _stub_connect_side_effects(window, monkeypatch)

    def disconnect_then_release():
        window._disconnect()
        backend.release.set()

    QTimer.singleShot(50, disconnect_then_release)
    try:
        ok = window._connect_backend(backend)
        QApplication.processEvents()

        assert backend.entered.is_set(), "gated connect was never exercised"
        assert ok is False, "success invalidated by disconnect must not be consumed"
        assert started == [], "invalidated success must not start the IQ pipeline"
        assert window._active_sdr_backend is None, \
            "invalidated success must not be installed as the live backend"
        assert backend.disconnect_calls == 1, \
            "the stale successful backend must be closed by the settling path"
    finally:
        backend.release.set()
        window._teardown_connection()


class _PipelineBackend:
    """Minimal backend for building the real desktop pipeline without hardware."""

    def __init__(self):
        self.device = SimpleNamespace(name="PipelineSDR", max_gain=0.0)
        self.status = SimpleNamespace(connected=True, error="")
        self.sr = 1_000_000.0
        self.freq = 100_000_000.0

    def subscribe_iq(self, _name):
        return SimpleNamespace(read=lambda _n: None)

    def get_status(self):
        return self.status

    def get_sample_rate(self):
        return self.sr

    def set_sample_rate(self, rate):
        self.sr = float(rate)
        return True

    def get_frequency(self):
        return self.freq


class _OneBlockStream:
    def __init__(self, iq):
        self.iq = iq
        self.reads = 0
        self.flushes = 0

    def read(self):
        self.reads += 1
        if self.reads > 1:
            return None, -1
        return self.iq, len(self.iq)

    def flush(self):
        self.flushes += 1

    def stop_reader(self):
        pass


def _prepare_recording(window, path, sr=1_000_000.0):
    import numpy as np

    window._recording = True
    window._record_session_path = str(path)
    window._record_segments = []
    window._record_segment_index = 1
    window._record_rate_changes = []
    window._record_seconds = 0
    window._record_gain_db = 0.0
    window._record_device = "PipelineSDR"
    window._record_driver = "Stub"
    window._record_start_time = "2026-11-28T00:00:00"
    assert window._open_record_segment(
        str(path), sr, 100_000_000.0, window._record_start_time, 1)


def test_held_old_record_copy_cannot_enter_new_rate_segment(
        window, monkeypatch, tmp_path):
    """Task #287: a pre-rollover copy must be rejected by the new rate segment."""
    import json
    import threading

    import numpy as np
    import receive_pipeline
    from receive_pipeline import ReceivePipeline

    first = tmp_path / "baseband_20261128_000000.iq"
    second = tmp_path / "baseband_20261128_000000_part2.iq"
    backend = _PipelineBackend()
    window._active_sdr_backend = backend
    window._iq_frontend = None
    _prepare_recording(window, first)
    window._record_write_chunk(np.full(128, 1 + 2j, dtype=np.complex64))

    # Build the real MainWindow -> ReceivePipeline -> RecordTap callback wiring,
    # but do not start hardware-reading threads; the test drives one tap block.
    monkeypatch.setattr(ReceivePipeline, "start", lambda self: None)
    window._start_iq_streams()
    pipe = window._pipeline
    assert pipe is not None and pipe._record is not None
    tap = pipe._record
    old_iq = np.full(64, 7 + 9j, dtype=np.complex64)
    tap._in = _OneBlockStream(old_iq)

    copy_entered = threading.Event()
    release_copy = threading.Event()
    real_array = np.array

    def held_copy(value, *args, **kwargs):
        copied = real_array(value, *args, **kwargs)
        copy_entered.set()
        if not release_copy.wait(2.0):
            raise RuntimeError("test did not release held record copy")
        return copied

    monkeypatch.setattr(receive_pipeline.np, "array", held_copy)
    # Rate rollover must not start another real pipeline in this deterministic
    # single-block test; callback construction above is the path under test.
    monkeypatch.setattr(window, "_start_iq_streams", lambda: None)
    errors = []

    def run_old_tap():
        tap._running = True
        try:
            tap._run_loop()
        except Exception as exc:  # noqa: BLE001 - surface worker failures
            errors.append(exc)
        finally:
            tap._running = False

    worker = threading.Thread(target=run_old_tap, daemon=True)
    worker.start()
    try:
        assert copy_entered.wait(2.0), "old IQ copy did not reach the held gate"
        window._on_sample_rate_changed(2_000_000.0)
        assert second.exists(), "rate change did not open the next segment"
        release_copy.set()
        worker.join(2.0)
        assert not worker.is_alive(), "held RecordTap callback did not finish"
        assert errors == [], errors

        # The current segment remains writable; only the old copied block is
        # stale.  This also proves the guard is not a global recording stop.
        fresh = np.full(32, 3 + 4j, dtype=np.complex64)
        window._on_pipeline_record_iq(fresh)
        window._stop_recording()

        meta1 = json.loads(first.with_suffix(".iq.json").read_text(encoding="utf-8"))
        meta2 = json.loads(second.with_suffix(".iq.json").read_text(encoding="utf-8"))
        assert (meta1["samples"], meta2["samples"]) == (128, 32), \
            "an old copied block crossed the recording segment boundary"
        assert meta1["sample_rate"] == 1_000_000.0
        assert meta2["sample_rate"] == 2_000_000.0
        assert np.all(np.fromfile(second, dtype=np.complex64) == fresh)
    finally:
        release_copy.set()
        worker.join(2.0)
        if window._recording:
            window._stop_recording()
        window._stop_iq_streams()


def test_rate_rollover_while_record_read_is_returning_cannot_relabel_old_iq(
        window, monkeypatch, tmp_path):
    """A block already read by the old tap must keep the old segment identity."""
    import json
    import threading

    import numpy as np
    from receive_pipeline import ReceivePipeline

    first = tmp_path / "baseband_20261128_000000.iq"
    second = tmp_path / "baseband_20261128_000000_part2.iq"
    backend = _PipelineBackend()
    window._active_sdr_backend = backend
    window._iq_frontend = None
    _prepare_recording(window, first)
    window._record_write_chunk(np.full(128, 1 + 2j, dtype=np.complex64))

    monkeypatch.setattr(ReceivePipeline, "start", lambda self: None)
    window._start_iq_streams()
    tap = window._pipeline._record
    old_iq = np.full(64, 7 + 9j, dtype=np.complex64)
    read_returned = threading.Event()
    release_read = threading.Event()

    class GatedReadStream(_OneBlockStream):
        def read(self):
            result = super().read()
            read_returned.set()
            if not release_read.wait(2.0):
                raise RuntimeError("test did not release gated record read")
            return result

    tap._in = GatedReadStream(old_iq)
    monkeypatch.setattr(window, "_start_iq_streams", lambda: None)
    errors = []

    def run_old_tap():
        tap._running = True
        try:
            tap._run_loop()
        except Exception as exc:  # noqa: BLE001 - surface worker failures
            errors.append(exc)
        finally:
            tap._running = False

    worker = threading.Thread(target=run_old_tap, daemon=True)
    worker.start()
    try:
        assert read_returned.wait(2.0), "old tap did not reach the read boundary"
        window._on_sample_rate_changed(2_000_000.0)
        assert second.exists(), "rate change did not open the next segment"
        release_read.set()
        worker.join(2.0)
        assert not worker.is_alive(), "gated RecordTap read did not finish"
        assert errors == [], errors

        fresh = np.full(32, 3 + 4j, dtype=np.complex64)
        window._on_pipeline_record_iq(fresh)
        window._stop_recording()

        meta1 = json.loads(first.with_suffix(".iq.json").read_text(encoding="utf-8"))
        meta2 = json.loads(second.with_suffix(".iq.json").read_text(encoding="utf-8"))
        assert (meta1["samples"], meta2["samples"]) == (128, 32), \
            "an old read block was relabeled with the replacement segment generation"
        assert np.all(np.fromfile(second, dtype=np.complex64) == fresh)
    finally:
        release_read.set()
        worker.join(2.0)
        if window._recording:
            window._stop_recording()
        window._stop_iq_streams()


def test_delayed_read_failure_from_retired_pipeline_cannot_tear_down_replacement(
        window, monkeypatch):
    """Task #288: only the current pipeline may report a read failure."""
    from receive_pipeline import ReceivePipeline

    backend = _PipelineBackend()
    window._active_sdr_backend = backend
    window._iq_frontend = None
    monkeypatch.setattr(ReceivePipeline, "start", lambda self: None)
    window._start_iq_streams()
    retired = window._pipeline
    assert retired is not None

    # Replace the source while retaining the old object, exactly as the async
    # retire path does.  Its delayed read_failed callback is released afterwards.
    window._build_pipeline()
    current = window._pipeline
    assert current is not None and current is not retired
    window._health_has_data = True
    window._read_fail_signals = 2
    lost = []
    monkeypatch.setattr(
        window, "_handle_backend_lost",
        lambda message, code="": lost.append((message, code)))

    try:
        retired.read_failed.emit("retired reader stalled")
        assert lost == [], "a retired source must not invoke current-link teardown"
        assert window._read_fail_signals == 2, \
            "a retired source must not advance the current stall counter"
        assert window._pipeline is current
        assert window._active_sdr_backend is backend

        # Positive control: the same signal from the current source still reaches
        # the real loss policy on its third stall period.
        current.read_failed.emit("current reader stalled")
        assert lost == [("current reader stalled", "")]
    finally:
        window._stop_iq_streams()
