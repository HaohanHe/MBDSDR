# SPDX-License-Identifier: MIT
"""桌面热插拔自动恢复。

设备面板已经发出 device_unplugged/device_plugged；主窗必须在用户没有主动
断开时接管这两个信号：拔出后拆旧连接并排定重试，插回后立即重连。
离线模式与用户显式断开仍优先，不允许后台偷偷打开硬件。
"""
import logging
import os
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

import pytest  # noqa: E402

log = logging.getLogger(__name__)


@pytest.fixture(scope="module")
def qtapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


@pytest.fixture(scope="module")
def window(qtapp, isolated_profile):
    import main_window as mw
    w = mw.MainWindow()
    # 本文件验证“已开启后的恢复行为”；生产默认开启由专门用例覆盖。
    w._sdr_auto_reconnect_enabled = True
    w._sdr_auto_reconnect_source = "test"
    w._sdr_reconnect_max_attempts = 6
    w._sdr_reconnect_stopped_reason = ""
    w._sdr_reconnect_state = "stopped"
    yield w
    try:
        w._stop_sdr_auto_reconnect()
        w._teardown_connection()
        if not w._release_runtime_resources():
            log.warning("热插拔窗口 fixture 运行期资源未全部停止：%s",
                        w._runtime_shutdown_error)
        w.close()
        w.deleteLater()
        qtapp.sendPostedEvents(None, QEvent.DeferredDelete)
    except Exception as exc:  # noqa: BLE001 - 收尾失败必须留证，不静默
        log.warning("test_desktop_hotplug_autorecovery.py fixture 收尾失败（MainWindow._teardown_connection）：%s: %s",
                    type(exc).__name__, exc)


class _FakeBackend:
    """可被「拔出/插回」的假后端。PRESENT 模拟设备是否存在。"""

    PRESENT = True

    def __init__(self):
        self.device = SimpleNamespace(name="RTL-SDR", serial="audit-0001")
        self.connect_calls = 0
        self.disconnect_calls = 0

    def connect(self):
        self.connect_calls += 1
        return True

    def disconnect(self):
        self.disconnect_calls += 1

    def get_status(self):
        if not type(self).PRESENT:
            return SimpleNamespace(connected=False, error="USB 设备已拔出",
                                   last_data_age_s=None)
        return SimpleNamespace(connected=True, error="", last_data_age_s=0.0)

    def get_frequency(self):
        return 100_000_000.0

    def get_sample_rate(self):
        return 2_400_000.0


class _FakeRtlTcpBackend(_FakeBackend):
    """记录真实 rtl_tcp 端点；不打开网络。"""

    def __init__(self, host="rtl.invalid", port=1234, ppm=0):
        super().__init__()
        self._host = host
        self._port = port
        self._ppm = ppm
        self.device.device_type = "rtl_tcp"
        self.device.name = f"rtl_tcp {host}:{port}"
        self.status = SimpleNamespace(connected=True, error="", last_data_age_s=0.0)


def _connect_fake_remote(window, monkeypatch, backend):
    """走真实连接成功路径，只替换与硬件/UI 无关的后处理。"""
    monkeypatch.setattr(window, "_active_sdr_backend", None)
    monkeypatch.setattr(window, "_panels_set_sdr_connected", lambda *a, **k: None)
    monkeypatch.setattr(window, "_sync_adsb_tuner_limit", lambda: None)
    monkeypatch.setattr(window, "_apply_connect_params", lambda *a, **k: None)
    monkeypatch.setattr(window, "_backfill_real_rf_readings", lambda: None)
    monkeypatch.setattr(window, "_update_status_bar", lambda: None)
    monkeypatch.setattr(window, "_refresh_tx_readout", lambda: None)
    monkeypatch.setattr(window, "_refresh_tx_button_state", lambda: None)
    monkeypatch.setattr(window, "_start_iq_streams", lambda: None)
    assert window._connect_backend(
        backend, already_connected=True, sample_rate=2_400_000.0,
        gain=17.0, ppm=3, agc=False, offset_tuning=True)


def test_remote_rtl_tcp_reconnects_original_endpoint_after_loss(window, monkeypatch):
    """远端服务恢复后必须重拨原 host/port，而不是再次枚举本机 USB。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    _connect_fake_remote(w, monkeypatch, _FakeRtlTcpBackend())
    monkeypatch.setattr(
        w, "_teardown_connection", lambda: setattr(w, "_active_sdr_backend", None))

    w._handle_backend_lost("远端连接已断开")
    w._sdr_reconnect_timer.stop()
    constructed = []
    connected = []
    enumerated = []

    def make_backend(host, port, ppm=0):
        constructed.append((host, port, ppm))
        return _FakeRtlTcpBackend(host, port, ppm)

    def connect_backend(backend, **kwargs):
        connected.append((backend, kwargs))
        return True

    monkeypatch.setattr("mbdsdr_ai.rtltcp_client.RtlTcpBackend", make_backend)
    monkeypatch.setattr(w, "_connect_backend", connect_backend)
    monkeypatch.setattr(
        w, "_auto_enumerate_and_connect_async", lambda: enumerated.append(True))

    w._on_sdr_reconnect_timeout()

    assert constructed == [("rtl.invalid", 1234, 3)]
    assert enumerated == []
    assert len(connected) == 1
    assert connected[0][1]["sample_rate"] == 2_400_000.0
    assert connected[0][1]["gain"] == 17.0
    assert connected[0][1]["ppm"] == 3
    assert connected[0][1]["agc"] is False
    assert connected[0][1]["offset_tuning"] is True


def test_cancelled_device_switch_keeps_remote_recovery_target(window, monkeypatch):
    """取消发射/录音确认时，当前远端端点仍是后续自动恢复的唯一目标。"""
    import main_window as mw

    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    remote = _FakeRtlTcpBackend()
    _connect_fake_remote(w, monkeypatch, remote)
    target = w._sdr_recovery_target
    assert target is not None
    monkeypatch.setattr(
        mw.QMessageBox, "question",
        lambda *a, **k: mw.QMessageBox.No)
    w._tx_session = object()
    try:
        assert w._connect_backend(_FakeBackend()) is False
        assert w._active_sdr_backend is remote
        assert w._sdr_recovery_target is target, \
            "cancelled switch discarded the active rtl_tcp recovery endpoint"
    finally:
        w._tx_session = None
        w._active_sdr_backend = None
        w._sdr_recovery_target = None


def test_failed_new_connection_discards_old_remote_recovery_target(window, monkeypatch):
    """切换设备失败后不得在下一轮悄悄重拨上一个远端端点。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    _connect_fake_remote(w, monkeypatch, _FakeRtlTcpBackend())
    monkeypatch.setattr(
        w, "_teardown_connection", lambda: setattr(w, "_active_sdr_backend", None))
    w._handle_backend_lost("远端连接已断开")
    w._sdr_reconnect_timer.stop()
    monkeypatch.setattr(w, "_connect_backend_in_background", lambda *a, **k: False)
    monkeypatch.setattr(w, "_report_connect_failure", lambda *a, **k: None)

    assert w._connect_backend(_FakeBackend()) is False

    constructed = []
    enumerated = []
    monkeypatch.setattr(
        "mbdsdr_ai.rtltcp_client.RtlTcpBackend",
        lambda *a, **k: constructed.append((a, k)))
    monkeypatch.setattr(
        w, "_auto_enumerate_and_connect_async", lambda: enumerated.append(True))
    w._on_sdr_reconnect_timeout()

    assert constructed == []
    assert enumerated == [True]


class _FakeGNSSMonitor:
    """无串口、无线程的 GNSS 监视器替身。"""

    def __init__(self, *, started=True, connected=False):
        from mbdsdr_ai.gnss_monitor import GNSSPosition
        self._position = GNSSPosition(source="none")
        self.started = started
        self.is_connected = connected
        self.port = "COM7"
        self.baudrate = 115200
        self.start_calls = []

    def start(self, port, baud):
        self.start_calls.append((port, baud))
        return False

    def stop(self):
        self.started = False
        self.is_connected = False

    def get_position(self):
        return self._position

    def get_gsv_frames(self):
        return []

    def get_gsa(self):
        return {}


def test_gnss_poll_restarts_previously_started_monitor(window, monkeypatch):
    """读线程终止后，桌面轮询必须重新触发自动连接。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    gnss = _FakeGNSSMonitor()
    monkeypatch.setattr(w, "_gnss", gnss)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    calls = []
    monkeypatch.setattr(w, "_auto_connect_gnss_async", lambda: calls.append(True))

    w._poll_gnss()

    assert calls == [True]


def test_replug_retries_unknown_disconnect_before_auto_connect(window, monkeypatch):
    """拔线时关闭抛异常留下「关闭未知」：设备重插先重试关闭，成功后再自动连接。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window

    class _FlakyBackend(_FakeBackend):
        def __init__(self):
            super().__init__()
            self.fail_disconnect = True
            self.disconnects = 0

        def disconnect(self):
            self.disconnects += 1
            if self.fail_disconnect:
                raise OSError("device gone")
            return super().disconnect()

    backend = _FlakyBackend()
    monkeypatch.setattr(w, "_sdr_auto_reconnect_enabled", True)
    monkeypatch.setattr(w, "_sdr_auto_reconnect_wanted", True)
    monkeypatch.setattr(w, "_sdr_auto_reconnect_disabled", False)
    monkeypatch.setattr(w, "_active_sdr_backend", backend)
    w._disconnect_sdr_backend(backend, why="测试拔线")
    assert id(backend) in w._sdr_disconnect_unknown
    monkeypatch.setattr(w, "_active_sdr_backend", None)
    backend.fail_disconnect = False

    calls = []
    monkeypatch.setattr(w, "_auto_enumerate_and_connect_async",
                        lambda: calls.append("connect"))
    w._on_device_plugged("RTL-SDR")

    assert id(backend) not in w._sdr_disconnect_unknown, "重插后必须重试关闭旧后端"
    assert backend.disconnects == 2
    assert calls == ["connect"], "旧后端确认关闭后应继续自动连接"


def test_gnss_setting_change_applies_immediately(window, monkeypatch):
    """改 GNSS 端口/波特率：停退避计时器、作废旧代次、断开旧会话并立即按新值重连。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    gnss = _FakeGNSSMonitor(started=True, connected=True)
    monkeypatch.setattr(w, "_gnss", gnss)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_generation", 5)
    monkeypatch.setattr(w, "_gnss_auto_tries", 3)
    monkeypatch.setattr(w, "_gnss_port", "")
    monkeypatch.setattr(w, "_gnss_baudrate", 9600)

    class _Timer:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    timer = _Timer()
    monkeypatch.setattr(w, "_gnss_retry_timer", timer)
    calls = []
    monkeypatch.setattr(w, "_auto_connect_gnss_async", lambda: calls.append(True))
    monkeypatch.setattr(
        w.settings, "get",
        lambda key, default=None: {"gnss_port": "COM11", "gnss_baudrate": 115200}.get(key, default))

    w._on_setting_changed("gnss_port", "COM11")

    assert w._gnss_port == "COM11" and w._gnss_baudrate == 115200
    assert timer.stopped is True
    assert w._gnss_auto_generation == 6
    assert w._gnss_auto_tries == 0
    assert gnss.started is False and gnss.is_connected is False
    assert calls == [True]


def test_gnss_setting_change_without_monitor_is_safe(window, monkeypatch):
    """gnss_monitor 不可用（_gnss is None）时改 GNSS 设置不得抛异常。"""
    w = window
    monkeypatch.setattr(w, "_gnss", None)
    monkeypatch.setattr(
        w.settings, "get",
        lambda key, default=None: {"gnss_port": "COM12", "gnss_baudrate": 9600}.get(key, default))
    w._on_setting_changed("gnss_port", "COM12")
    assert w._gnss_port == "COM12"


def test_gnss_recovery_uses_actual_endpoint_not_startup_config(window, monkeypatch):
    """自动识别成功的会话失联后，按实际 COM 口/波特率重启，不重扫配置。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    gnss = _FakeGNSSMonitor()
    monkeypatch.setattr(w, "_gnss", gnss)
    monkeypatch.setattr(w, "_gnss_port", "COM3")
    monkeypatch.setattr(w, "_gnss_baudrate", 9600)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", None)

    class ImmediateThread:
        def __init__(self, target, args=(), **kwargs):
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

        def is_alive(self):
            return False

    monkeypatch.setattr("main_window.threading.Thread", ImmediateThread)

    w._auto_connect_gnss_async()

    assert gnss.start_calls == [("COM7", 115200)]


def test_gnss_recovery_backoff_is_exponential_and_capped(window, monkeypatch):
    """GNSS 重连失败按 1/2/4/8/16/30 秒退避，不固定每轮 15 秒。"""
    w = window
    monkeypatch.setattr(w, "_gnss", _FakeGNSSMonitor())
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_tries", 0)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_auto_connect_gnss_async", lambda: None)
    intervals = []
    for _ in range(7):
        if w._gnss_retry_timer is not None:
            w._gnss_retry_timer.stop()
        w._on_gnss_auto_done(False, "port busy")
        intervals.append(w._gnss_retry_timer.interval())

    assert intervals == [1000, 2000, 4000, 8000, 16000, 30000, 30000]
    w._gnss_retry_timer.stop()


def test_manual_gnss_disconnect_invalidates_pending_recovery(window, monkeypatch):
    """恢复线程排队期间手动断开，旧线程之后不得再打开串口。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    gnss = _FakeGNSSMonitor()
    monkeypatch.setattr(w, "_gnss", gnss)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", None)
    pending = []

    class DeferredThread:
        def __init__(self, target, args=(), **kwargs):
            pending.append((target, args))

        def start(self):
            pass

        def is_alive(self):
            return True

    monkeypatch.setattr("main_window.threading.Thread", DeferredThread)
    w._auto_connect_gnss_async()
    assert len(pending) == 1

    w._disconnect_gnss()
    target, args = pending[0]
    target(*args)

    assert gnss.start_calls == []


def test_manual_gnss_disconnect_does_not_wait_for_inflight_detection(
        window, monkeypatch):
    """手动断开不能卡在自动探测锁上；迟到打开成功后必须立即关闭。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window

    class _BlockingGNSS:
        def __init__(self):
            self.entered = threading.Event()
            self.release = threading.Event()
            self.stopped = threading.Event()
            self.started = False

        @property
        def is_connected(self):
            return self.started

        def start(self, _port, _baud):
            self.entered.set()
            assert self.release.wait(2.0)
            self.started = True
            return True

        def stop(self):
            self.started = False
            self.stopped.set()

    gnss = _BlockingGNSS()
    monkeypatch.setattr(w, "_gnss", gnss)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_start_lock", threading.Lock())
    monkeypatch.setattr(
        w, "statusBar",
        lambda: SimpleNamespace(showMessage=lambda *_args: None),
    )

    worker = threading.Thread(
        target=w._gnss_auto_worker, args=("COM3", 9600, 1), daemon=True)
    monkeypatch.setattr(w, "_gnss_auto_thread", worker)
    worker.start()
    assert gnss.entered.wait(1.0)

    disconnect_done = threading.Event()

    def disconnect():
        w._disconnect_gnss()
        disconnect_done.set()

    disconnect_thread = threading.Thread(target=disconnect, daemon=True)
    disconnect_thread.start()
    completed_promptly = disconnect_done.wait(0.2)
    gnss.release.set()
    worker.join(2.0)
    disconnect_thread.join(2.0)

    assert completed_promptly, "手动断开不应等待在途 GNSS 自动探测"
    assert not worker.is_alive()
    assert not disconnect_thread.is_alive()
    assert gnss.stopped.is_set(), "迟到打开的串口必须被关闭"
    assert gnss.started is False


def test_gnss_shutdown_worker_join_is_bounded(window):
    """关窗清理不得无限 join 一个卡在硬件 open 的 worker。"""
    import main_window as mw

    class PendingWorker:
        alive = True

        def __init__(self):
            # joins 必须是每实例一份：写在类体里会被所有实例共用，
            # 前一个用例 append 的 timeout 会漏进后一个用例。
            self.joins = []

        def is_alive(self):
            return self.alive

        def join(self, timeout=None):
            self.joins.append(timeout)

    class Monitor:
        stopped = False

        def stop(self):
            self.stopped = True

    worker = PendingWorker()
    monitor = Monitor()
    holder = SimpleNamespace(
        _gnss_start_lock=threading.Lock(),
        _gnss=monitor,
        _gnss_auto_generation=3,
    )
    result = []

    ok, error = mw.MainWindow._finish_gnss_shutdown(
        holder, monitor, worker, 3, worker_timeout=0.01, lock_timeout=0.01,
        result=result)

    assert ok is False
    assert error and "worker" in error.lower()
    assert worker.joins == [0.01]
    assert monitor.stopped is False
    assert result and result[0][0] is False


def test_close_event_refuses_success_while_shutdown_is_incomplete(monkeypatch):
    """资源未释放完时 closeEvent 必须 ignore，不能向用户假装已退出。"""
    import main_window as mw
    from PySide6.QtGui import QCloseEvent

    fake = SimpleNamespace(
        _return_all_panes=lambda **kwargs: None,
        _cap_panel=None,
        _tx_session=None,
        _recording=False,
        _stop_device_gateway_for_close=lambda: True,
        _stop_satellite_tracking=lambda: None,
        service_settings_panel=None,
        _save_window_state=lambda: None,
        settings=SimpleNamespace(flush=lambda: None),
        _save_gui_config=lambda: None,
        _disconnect=lambda: None,
        _release_runtime_resources=lambda: False,
        _runtime_shutdown_error="GNSS serial close is unconfirmed",
    )
    warnings = []
    monkeypatch.setattr(
        mw.QMessageBox, "warning",
        lambda *args: warnings.append(args[2]))
    event = QCloseEvent()

    mw.MainWindow.closeEvent(fake, event)

    assert event.isAccepted() is False
    assert warnings and "GNSS" in warnings[0]


def test_gnss_shutdown_lock_wait_is_bounded(window):
    """没有 worker 但 start 锁被占用时，关窗也必须限时返回。"""
    import main_window as mw

    class Monitor:
        stopped = False

        def stop(self):
            self.stopped = True

    monitor = Monitor()
    lock = threading.Lock()
    lock.acquire()
    holder = SimpleNamespace(
        _gnss_start_lock=lock,
        _gnss=monitor,
        _gnss_auto_generation=3,
    )
    result = []
    try:
        ok, error = mw.MainWindow._finish_gnss_shutdown(
            holder, monitor, None, 3, worker_timeout=0.01,
            lock_timeout=0.01, result=result)
    finally:
        lock.release()

    assert ok is False
    assert error and "lock" in error.lower()
    assert monitor.stopped is False


def test_manual_gnss_disconnect_reports_unconfirmed_serial_release(
        window, monkeypatch):
    """stop 失败时状态栏不得继续显示无条件的“已断开”。"""
    from mbdsdr_ai.gnss_monitor import GNSSPosition

    class StopFailureMonitor:
        started = False
        is_connected = False
        port = "COM3"
        baudrate = 9600
        last_stop_error = "device still busy"

        def stop(self):
            return False

        def get_position(self):
            return GNSSPosition(source="none")

        def get_gsv_frames(self):
            return []

        def get_gsa(self):
            return {}

    messages = []
    monkeypatch.setattr(window, "_gnss", StopFailureMonitor())
    monkeypatch.setattr(window, "_gnss_auto_thread", None)
    monkeypatch.setattr(window, "_gnss_cleanup_thread", None)
    monkeypatch.setattr(window, "_gnss_auto_disabled", False)
    monkeypatch.setattr(window, "_gnss_auto_generation", 1)
    monkeypatch.setattr(window, "_gnss_retry_timer", None)
    monkeypatch.setattr(
        window, "statusBar",
        lambda: SimpleNamespace(showMessage=lambda text, *_args: messages.append(text)),
    )

    window._disconnect_gnss()

    assert messages and "串口释放未确认" in messages[-1]


def test_manual_gnss_disconnect_immediately_hides_pending_monitor_fix(
        window, monkeypatch):
    """清理线程未返回时，手动断开也必须立即撤销 UI/天空/网关的旧 fix。"""
    from mbdsdr_ai.gnss_monitor import GNSSPosition

    w = window
    position = GNSSPosition(
        source="real", lat=1.0, lon=2.0, alt=3.0, sats=9, hdop=1.0,
        timestamp=1_700_000_000.0,
    )

    class _PendingGNSS:
        started = True
        is_connected = True
        port = "COM7"
        baudrate = 9600

        def __init__(self):
            self.position_reads = 0
            self.gsv_reads = 0
            self.gsa_reads = 0

        def get_position(self):
            self.position_reads += 1
            return position

        def get_gsv_frames(self):
            self.gsv_reads += 1
            return []

        def get_gsa(self):
            self.gsa_reads += 1
            return None

        def stop(self):
            self.is_connected = False
            self.started = False

    class _PendingWorker:
        def is_alive(self):
            return True

        def join(self):
            pass

    monitor = _PendingGNSS()
    monkeypatch.setattr(w, "_gnss", monitor)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", _PendingWorker())
    monkeypatch.setattr(w, "_stop_gnss_after_worker", lambda *_args: None)
    monkeypatch.setattr(w, "_observer_lat", 1.0)
    monkeypatch.setattr(w, "_observer_lon", 2.0)
    monkeypatch.setattr(w, "_observer_alt_m", 3.0)
    monkeypatch.setattr(w, "_observer_source", "gnss")
    monkeypatch.setattr(w, "_observer_from_gnss", True)
    w.sky_view.set_gnss_position({
        "source": "real", "latitude": 1.0, "longitude": 2.0,
        "altitude_m": 3.0,
    })

    w._disconnect_gnss()

    assert w.status_gps.text() == "GNSS: 未连接"
    assert w.status_panel.gps_fix.text() == "未连接"
    assert w.sky_view._observer is None
    assert w._observer_lat is None and w._observer_lon is None
    assert w._observer_from_gnss is False
    assert monitor.position_reads == 0
    assert monitor.gsv_reads == 0 and monitor.gsa_reads == 0

    w._poll_gnss()
    assert monitor.position_reads == 0
    assert monitor.gsv_reads == 0 and monitor.gsa_reads == 0
    snapshot = w._device_runtime_sources()["gnss"]
    assert snapshot["connected"] is False
    assert snapshot["fix"] is False
    assert "lat_deg" not in snapshot and "lon_deg" not in snapshot


def test_manual_gnss_disconnect_preserves_configured_station(window, monkeypatch):
    w = window
    monitor = _FakeGNSSMonitor(started=True, connected=True)
    worker = SimpleNamespace(is_alive=lambda: True, join=lambda: None)
    monkeypatch.setattr(w, "_gnss", monitor)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", worker)
    monkeypatch.setattr(w, "_stop_gnss_after_worker", lambda *_args: None)
    from mbdsdr_ai.runtime_sources import get_runtime_sources
    runtime = get_runtime_sources()
    runtime.record_fix({
        "source": "real", "latitude": 1.0, "longitude": 2.0,
        "altitude_m": 3.0, "connected": True,
    })
    w.set_observer_site(4.0, 5.0, source="config", persist=False)

    w._disconnect_gnss()

    assert w.status_gps.text() == "GNSS: 未连接"
    assert w._observer_source == "config"
    assert w._observer_lat == 4.0 and w._observer_lon == 5.0
    observer = w.sky_view.get_observer()
    assert observer is not None
    assert observer["lat"] == 4.0 and observer["lon"] == 5.0
    runtime_gnss = runtime.snapshot()["gnss"]
    assert runtime_gnss["connected"] is False
    assert runtime_gnss["fix"] is False
    assert runtime_gnss["lat_deg"] is None and runtime_gnss["lon_deg"] is None


def test_stale_gnss_disconnect_cleanup_cannot_stop_reconnected_session(
        window, monkeypatch):
    w = window
    monitor = _FakeGNSSMonitor(started=True, connected=True)
    worker = SimpleNamespace(is_alive=lambda: True, join=lambda: None)
    monkeypatch.setattr(w, "_gnss", monitor)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", worker)
    monkeypatch.setattr(w, "_stop_gnss_after_worker", lambda *_args: None)

    w._disconnect_gnss()
    # 模拟用户在旧清理完成前显式重连：代次与禁用状态都已更新。
    w._gnss_auto_generation = 2
    w._gnss_auto_disabled = False
    w._stop_gnss_after_worker(monitor, worker, 1)

    assert monitor.started is True
    assert monitor.is_connected is True


def test_explicit_gnss_reconnect_returns_before_auto_detection_finishes(
        window, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QDialog, QLineEdit

    w = window

    class _BlockingGNSS:
        def __init__(self):
            self.entered = threading.Event()
            self.release = threading.Event()
            self.started = False
            self.calls = []

        @property
        def is_connected(self):
            return self.started

        def start(self, port, baud):
            self.calls.append((port, baud))
            if len(self.calls) == 1:
                self.entered.set()
                assert self.release.wait(2.0)
            self.started = True
            return True

        def stop(self):
            self.started = False

    monitor = _BlockingGNSS()
    monkeypatch.setattr(w, "_gnss", monitor)
    monkeypatch.setattr(w, "_gnss_auto_disabled", False)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_start_lock", threading.Lock())
    auto_worker = threading.Thread(
        target=w._gnss_auto_worker, args=(None, 9600, 1), daemon=True)
    monkeypatch.setattr(w, "_gnss_auto_thread", auto_worker)
    auto_worker.start()
    assert monitor.entered.wait(1.0)

    def accept_dialog(dlg):
        edits = dlg.findChildren(QLineEdit)
        combos = dlg.findChildren(QComboBox)
        edits[0].setText("COM9")
        combos[0].setCurrentIndex(combos[0].findData(115200))
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", accept_dialog, raising=False)
    watchdog = threading.Timer(1.0, monitor.release.set)
    watchdog.start()
    started_at = time.monotonic()
    try:
        w._open_gnss_dialog()
        elapsed = time.monotonic() - started_at
        assert elapsed < 0.4, "显式 GNSS 重连不得等待后台自动探测"
        assert not monitor.release.is_set()
    finally:
        monitor.release.set()
        watchdog.cancel()
        auto_worker.join(2.0)

    explicit_worker = w._gnss_auto_thread
    assert explicit_worker is not None and explicit_worker is not auto_worker
    explicit_worker.join(2.0)
    assert not explicit_worker.is_alive()
    assert monitor.calls == [(None, 9600), ("COM9", 115200)]
    assert monitor.started is True


def test_failed_explicit_gnss_reconnect_schedules_retry(window, monkeypatch):
    from PySide6.QtWidgets import QComboBox, QDialog, QLineEdit

    w = window

    class _FailingGNSS:
        started = False
        is_connected = False
        port = "COM7"
        baudrate = 9600

        def stop(self):
            self.started = False

        def start(self, _port, _baud):
            return False

        def get_position(self):
            from mbdsdr_ai.gnss_monitor import GNSSPosition
            return GNSSPosition(source="none")

        def get_gsv_frames(self):
            return []

        def get_gsa(self):
            return None

    monkeypatch.setattr(w, "_gnss", _FailingGNSS())
    monkeypatch.setattr(w, "_gnss_auto_disabled", True)
    monkeypatch.setattr(w, "_gnss_auto_generation", 1)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_tries", 0)

    def accept_dialog(dlg):
        edits = dlg.findChildren(QLineEdit)
        combos = dlg.findChildren(QComboBox)
        edits[0].setText("COM9")
        combos[0].setCurrentIndex(combos[0].findData(115200))
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", accept_dialog, raising=False)
    w._open_gnss_dialog()
    worker = w._gnss_auto_thread
    assert worker is not None
    worker.join(2.0)
    generation = w._gnss_auto_generation

    w._on_gnss_explicit_done(False, "port busy", generation)

    assert w._gnss_retry_timer is not None
    assert w._gnss_retry_timer.isActive()
    assert w._gnss_auto_tries == 1
    assert w._gnss_port == "COM9"
    assert w._gnss_baudrate == 115200
    w._gnss_retry_timer.stop()


@pytest.mark.parametrize("started,connected,disabled,offline", [
    (False, False, False, False),
    (True, True, False, False),
    (True, False, True, False),
    (True, False, False, True),
], ids=["never-started", "already-connected", "manual-disconnect", "offline"])
def test_gnss_poll_does_not_restart_inactive_sessions(
        window, monkeypatch, started, connected, disabled, offline):
    """空态、已连接、手动断开与离线模式均不得触发后台重连。"""
    w = window
    monkeypatch.setattr(w, "_gnss", _FakeGNSSMonitor(
        started=started, connected=connected))
    monkeypatch.setattr(w, "_gnss_auto_disabled", disabled)
    monkeypatch.setattr(w, "_gnss_retry_timer", None)
    monkeypatch.setattr(w, "_gnss_auto_thread", None)
    if offline:
        monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    else:
        monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    calls = []
    monkeypatch.setattr(w, "_auto_connect_gnss_async", lambda: calls.append(True))

    w._poll_gnss()

    assert calls == []


def test_remote_rtl_tcp_keeps_retrying_while_service_is_down(window, monkeypatch):
    """远端仍不可达时连续重拨同一端点，不退化成 USB 枚举。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    _connect_fake_remote(w, monkeypatch, _FakeRtlTcpBackend())
    monkeypatch.setattr(
        w, "_teardown_connection", lambda: setattr(w, "_active_sdr_backend", None))
    w._handle_backend_lost("远端连接已断开")
    w._sdr_reconnect_timer.stop()
    constructed = []
    enumerated = []
    monkeypatch.setattr(
        "mbdsdr_ai.rtltcp_client.RtlTcpBackend",
        lambda host, port, ppm=0: constructed.append((host, port, ppm))
        or _FakeRtlTcpBackend(host, port, ppm))
    monkeypatch.setattr(w, "_connect_backend_in_background", lambda *a, **k: False)
    monkeypatch.setattr(w, "_report_connect_failure", lambda *a, **k: None)
    monkeypatch.setattr(
        w, "_auto_enumerate_and_connect_async", lambda: enumerated.append(True))

    intervals = []
    for _ in range(2):
        w._on_sdr_reconnect_timeout()
        intervals.append(w._sdr_reconnect_timer.interval())
        w._sdr_reconnect_timer.stop()

    assert constructed == [("rtl.invalid", 1234, 3)] * 2
    assert enumerated == []
    assert intervals == [2000, 4000]


def test_manual_disconnect_suppresses_remote_rtl_tcp_recovery(window, monkeypatch):
    """用户主动断开后，即使旧定时器回调到达也不能重拨远端。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    _connect_fake_remote(w, monkeypatch, _FakeRtlTcpBackend())
    monkeypatch.setattr(
        w, "_teardown_connection", lambda: setattr(w, "_active_sdr_backend", None))
    w._disconnect()
    constructed = []
    monkeypatch.setattr(
        "mbdsdr_ai.rtltcp_client.RtlTcpBackend",
        lambda *a, **k: constructed.append((a, k)))

    w._on_sdr_reconnect_timeout()

    assert constructed == []


def test_main_window_auto_recovers_after_replug(window, monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    backend = _FakeBackend()
    type(backend).PRESENT = True
    w._active_sdr_backend = backend
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._backend_lost_handled = False

    type(backend).PRESENT = False
    w._handle_backend_lost("USB 设备已拔出")
    assert w._active_sdr_backend is None
    assert w._sdr_reconnect_timer.isActive(), "掉线后必须排定自动恢复"
    assert "自动重连" in w.status_conn.text()

    type(backend).PRESENT = True
    calls = []
    monkeypatch.setattr(
        w, "_auto_enumerate_and_connect_async", lambda: calls.append("connect"))
    w._on_device_plugged("RTL-SDR")

    assert calls == ["connect"], "插回信号必须触发自动连接"
    assert not w._sdr_reconnect_timer.isActive(), "立即重连后应取消旧退避定时器"


def test_user_disconnect_suppresses_auto_reconnect(window, monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    backend = _FakeBackend()
    w._active_sdr_backend = backend
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False

    w._disconnect()
    assert w._sdr_auto_reconnect_disabled is True

    calls = []
    monkeypatch.setattr(
        w, "_auto_enumerate_and_connect_async", lambda: calls.append("connect"))
    w._on_device_plugged("RTL-SDR")
    assert calls == [], "用户主动断开后不允许偷偷重连"


def test_reconnect_backoff_caps_at_thirty_seconds(window, monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._sdr_reconnect_max_attempts = 8
    w._sdr_reconnect_attempts = 0
    w._stop_sdr_auto_reconnect()

    intervals = []
    for _ in range(7):
        w._sdr_reconnect_timer.stop()
        w._schedule_sdr_reconnect()
        intervals.append(w._sdr_reconnect_timer.interval())

    assert intervals == [1000, 2000, 4000, 8000, 16000, 30000, 30000]
    w._schedule_sdr_reconnect()
    snapshot = w._device_runtime_sources()
    assert snapshot["sdr"]["reconnect"]["next_retry_in_s"] > 0.0
    w._stop_sdr_auto_reconnect()
    assert w._sdr_reconnect_due_monotonic == 0.0


def test_startup_connect_respects_enabled_policy(window, monkeypatch):
    """桌面启动主动枚举受开关控制；关闭时不枚举，开启后才连接。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    calls = []
    monkeypatch.setattr(w, "_auto_enumerate_and_connect_async",
                        lambda: calls.append("enumerate"))
    w._sdr_auto_reconnect_disabled = False
    w._sdr_auto_reconnect_enabled = False
    w._startup_connect_sdr()
    assert calls == []

    w._sdr_auto_reconnect_enabled = True
    w._startup_connect_sdr()
    assert calls == ["enumerate"]
    assert w._sdr_reconnect_state == "retrying"
    w._stop_sdr_auto_reconnect()


def test_opt_out_never_schedules_or_enumerates(window, monkeypatch):
    """默认/显式关闭自动恢复时，掉线与热插拔都不能偷偷打开硬件。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._sdr_auto_reconnect_enabled = False
    w._sdr_reconnect_attempts = 0
    w._stop_sdr_auto_reconnect()
    calls = []
    monkeypatch.setattr(w, "_auto_enumerate_and_connect_async",
                        lambda: calls.append("enumerate"))

    w._schedule_sdr_reconnect()
    w._on_device_plugged("RTL-SDR")

    assert calls == []
    assert not w._sdr_reconnect_timer.isActive()


def test_reconnect_stops_at_configured_limit_with_manual_next_step(
        window, monkeypatch):
    """第 N 次失败后进入 gave_up，不再安排 N+1，快照报告真实上限。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._sdr_auto_reconnect_enabled = True
    w._sdr_reconnect_max_attempts = 3
    w._sdr_reconnect_attempts = 0
    w._sdr_reconnect_stopped_reason = ""
    w._stop_sdr_auto_reconnect()
    calls = []
    monkeypatch.setattr(w, "_auto_enumerate_and_connect_async",
                        lambda: calls.append("attempt"))

    for _ in range(3):
        w._sdr_reconnect_timer.stop()
        w._schedule_sdr_reconnect()
        assert w._sdr_reconnect_timer.isActive()
        w._on_sdr_reconnect_timeout()
    w._schedule_sdr_reconnect()

    assert len(calls) == 3
    assert not w._sdr_reconnect_timer.isActive()
    assert w._sdr_reconnect_state == "gave_up"
    assert "手动" in w.statusBar().currentMessage()
    snap = w._device_runtime_sources()["sdr"]["reconnect"]
    assert snap["max_attempts"] == 3
    assert snap["state"] == "gave_up"
    assert snap["stopped_reason"] == "max_attempts"
    w._stop_sdr_auto_reconnect()


def test_success_and_hotplug_reset_reconnect_budget(window, monkeypatch):
    """成功连接与新鲜热插拔开始新一轮预算，不继承上一轮 gave_up。"""
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._sdr_auto_reconnect_enabled = True
    w._sdr_reconnect_attempts = 3
    w._sdr_reconnect_state = "gave_up"
    calls = []
    monkeypatch.setattr(w, "_auto_enumerate_and_connect_async",
                        lambda: calls.append("enumerate"))

    w._on_device_plugged("RTL-SDR")
    assert calls == ["enumerate"]
    assert w._sdr_reconnect_attempts == 0
    assert w._sdr_reconnect_state == "retrying"

    backend = _FakeBackend()
    _connect_fake_remote(w, monkeypatch, backend)
    assert w._sdr_reconnect_attempts == 0
    assert w._sdr_reconnect_state == "connected"
    w._active_sdr_backend = None


def test_nonretryable_connect_error_stops_auto_recovery(window, monkeypatch):
    """设备占用/权限等不可重试错误立即停止，不进入退避循环。"""
    from mbdsdr_ai.error_catalog import retryable

    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._sdr_auto_reconnect_enabled = True
    w._sdr_reconnect_attempts = 0
    w._last_connect_code = "usb_permission"
    assert retryable("usb_permission") is False

    w._schedule_sdr_reconnect()

    assert not w._sdr_reconnect_timer.isActive()
    assert w._sdr_reconnect_state == "gave_up"
    assert w._sdr_reconnect_stopped_reason == "usb_permission"
    w._last_connect_code = None
    w._stop_sdr_auto_reconnect()


def test_offline_mode_never_schedules_reconnect(window, monkeypatch):
    monkeypatch.setenv("MBDSDR_OFFLINE", "1")
    w = window
    w._active_sdr_backend = None
    w._sdr_auto_reconnect_wanted = True
    w._sdr_auto_reconnect_disabled = False
    w._stop_sdr_auto_reconnect()

    w._schedule_sdr_reconnect()

    assert not w._sdr_reconnect_timer.isActive()


def test_stale_auto_enum_result_is_closed(window):
    w = window
    backend = _FakeBackend()
    w._auto_enum_attempt = 2
    w._auto_enum_pending = True

    w._on_auto_enum_ready({
        "auto_attempt": 1,
        "backend": backend,
        "device": {"driver": "rtlsdr"},
    })

    assert backend.disconnect_calls == 1
    assert w._active_sdr_backend is None
    assert w._auto_enum_pending is True, \
        "stale result must not clear the newer attempt's pending state"


def test_auto_enum_worker_without_attempt_uses_current_generation(window, monkeypatch):
    import mbdsdr_ai.sdr_backend as sdr_backend

    w = window
    w._auto_enum_attempt = 7
    emitted = []
    monkeypatch.setattr(
        sdr_backend, "enumerate_all_sdr_devices", lambda: [])
    monkeypatch.setattr(w, "_emit_auto_enum", lambda payload, attempt: emitted.append(attempt))

    w._auto_enum_worker()

    assert emitted == [7]


def test_auto_enum_worker_does_not_open_hardware(window, monkeypatch):
    import mbdsdr_ai.sdr_backend as sdr_backend

    w = window
    backend = _FakeBackend()
    monkeypatch.setattr(
        sdr_backend, "enumerate_all_sdr_devices", lambda: [{"driver": "rtlsdr"}])
    monkeypatch.setattr(
        sdr_backend, "build_backend_for_device", lambda device: backend)

    w._auto_enum_worker(1)

    assert backend.connect_calls == 0


def test_auto_connect_timeout_keeps_backend_for_late_result(window, monkeypatch):
    w = window
    backend = _FakeBackend()
    w._auto_enum_attempt = 1
    w._auto_enum_pending = True
    w._connect_in_flight = False
    w._connect_worker = None

    def _timeout_connect(*args, **kwargs):
        w._connect_in_flight = True
        w._connect_worker = SimpleNamespace(is_alive=lambda: True)
        return False

    monkeypatch.setattr(w, "_connect_backend", _timeout_connect)

    w._on_auto_enum_ready({
        "auto_attempt": 1,
        "backend": backend,
        "device": {"driver": "rtlsdr"},
    })

    assert backend.disconnect_calls == 0, "超时收尾态不能提前关闭硬件"
    assert not w._sdr_reconnect_timer.isActive(), "收尾态不能另排一轮抢硬件"
    w._connect_in_flight = False
    w._connect_worker = None


def test_auto_enum_backend_success_does_not_fall_through_to_no_device_hint(
        window, monkeypatch):
    """带后端的当前尝试连接成功后必须结束，不能落到无设备提示把状态改回未连接。"""
    w = window
    backend = _FakeBackend()
    w._auto_enum_attempt = 4
    w._auto_enum_pending = True
    w._connect_in_flight = False
    w._active_sdr_backend = None
    went = []

    def _fake_connect(*args, **kwargs):
        went.append("connect")
        w.status_conn.setText("RTL-SDR #0")
        return True

    monkeypatch.setattr(w, "_connect_backend", _fake_connect)
    monkeypatch.setattr(w, "_auto_select_and_connect",
                        lambda devices: went.append(("select", list(devices))))
    monkeypatch.setattr(w, "_show_no_rtl_hint",
                        lambda *a, **k: went.append(("hint", a)))

    w._on_auto_enum_ready({
        "auto_attempt": 4,
        "backend": backend,
        "device": {"driver": "rtlsdr"},
    })

    assert went == ["connect"]
    assert w.status_conn.text() == "RTL-SDR #0"
    assert w._auto_enum_pending is False


def test_device_runtime_sources_use_current_desktop_hardware(window, monkeypatch):
    backend = SimpleNamespace(
        device=SimpleNamespace(name="RTL-SDR"),
        status=SimpleNamespace(connected=True, error="", last_data_age_s=0.25),
        stalled=True,
        last_read_reason={"message": "读超时"},
    )
    position = SimpleNamespace(
        source="real", lat=45.0, lon=120.0, sats=8, hdop=0.8,
        antenna="ok", timestamp=1_764_140_400.0,
    )
    gnss = SimpleNamespace(
        is_connected=True,
        port="COM10",
        get_position=lambda: position,
        # 模块级 window 会在 fixture 拆卸时执行真实 GNSS 关闭路径。
        stop=lambda: None,
    )
    monkeypatch.setattr(window, "_active_sdr_backend", backend)
    monkeypatch.setattr(window, "_gnss", gnss)
    monkeypatch.setattr(window, "_sdr_auto_reconnect_wanted", True)
    monkeypatch.setattr(window, "_sdr_auto_reconnect_disabled", False)
    monkeypatch.setattr(window, "_sdr_reconnect_attempts", 3)
    window._sdr_reconnect_timer.stop()

    snapshot = window._device_runtime_sources()

    assert snapshot["sdr"]["connected"] is True
    assert snapshot["sdr"]["device"] == "RTL-SDR"
    assert snapshot["sdr"]["stalled"] is True
    assert snapshot["sdr"]["last_read_reason"] == "读超时"
    assert snapshot["sdr"]["reconnect"]["enabled"] is True
    assert snapshot["sdr"]["reconnect"]["attempts"] == 3
    assert snapshot["sdr"]["reconnect"]["next_retry_in_s"] == 0.0
    assert snapshot["gnss"]["connected"] is True
    assert snapshot["gnss"]["fix"] is True
    assert snapshot["gnss"]["port"] == "COM10"
    assert snapshot["gnss"]["satellites"] == 8
    assert "lat_deg" not in snapshot["gnss"]
    assert "lon_deg" not in snapshot["gnss"]


def test_device_runtime_sources_reports_gnss_fix_age(window, monkeypatch):
    """「已定位」必须带年龄：串口连着但不再出 NMEA 时旧解会一直被读成已定位。"""
    # 先取「此刻」再减 12 s：这里是测量层（被测对象就是与墙钟比较的年龄），
    # 写法必须走局部变量，不能把 time.time() 直接写进被测入参——否则
    # tests/test_time_input_guard.py 会判「把裸系统时钟当测试输入」。
    now = time.time()
    backend = SimpleNamespace(
        device=SimpleNamespace(name="RTL-SDR"),
        status=SimpleNamespace(connected=True, error="", last_data_age_s=0.2),
    )
    position = SimpleNamespace(
        source="real", lat=45.0, lon=120.0, sats=8, hdop=0.8,
        antenna="ok", timestamp=now - 12.0,
    )
    gnss = SimpleNamespace(
        is_connected=True,
        port="COM10",
        get_position=lambda: position,
        stop=lambda: None,
    )
    monkeypatch.setattr(window, "_active_sdr_backend", backend)
    monkeypatch.setattr(window, "_gnss", gnss)

    snapshot = window._device_runtime_sources()

    assert snapshot["gnss"]["fix"] is True
    assert snapshot["gnss"]["fix_age_s"] == pytest.approx(12.0, abs=1.5)

    # 没定位就没有年龄（不拿 null 当 0 说「刚刚定位」）。
    position.source = "none"
    snapshot = window._device_runtime_sources()
    assert snapshot["gnss"]["fix"] is False
    assert snapshot["gnss"]["fix_age_s"] is None


def test_device_runtime_sources_project_link_stale_and_data_age(window, monkeypatch):
    backend = SimpleNamespace(
        device=SimpleNamespace(name="RTL-SDR"),
        status=SimpleNamespace(
            connected=True,
            error="",
            last_data_age_s=6.0,
            link_state="stale",
        ),
    )
    monkeypatch.setattr(window, "_active_sdr_backend", backend)
    monkeypatch.setattr(window, "_gnss", None)
    monkeypatch.setattr(window, "_link_degraded", False)

    snapshot = window._device_runtime_sources()
    assert snapshot["sdr"]["connected"] is True
    assert snapshot["sdr"]["stalled"] is True
    # 在线但读停顿：光给 last_update_utc 说不清停了多久，秒数要原样带出。
    assert snapshot["sdr"]["data_age_s"] == 6.0

    backend.status.link_state = "connected"
    backend.status.last_data_age_s = 3.0
    snapshot = window._device_runtime_sources()
    assert snapshot["sdr"]["stalled"] is True
    assert snapshot["sdr"]["data_age_s"] == 3.0

    backend.status.last_data_age_s = 0.25
    snapshot = window._device_runtime_sources()
    assert snapshot["sdr"]["stalled"] is False
    assert snapshot["sdr"]["data_age_s"] == 0.25


def test_gnss_retry_continues_after_twenty_failures(window, monkeypatch):
    monkeypatch.delenv("MBDSDR_OFFLINE", raising=False)
    w = window
    w._gnss = SimpleNamespace(
        start=lambda port, baud: False,
        stop=lambda: None,
        is_connected=False,
        port=None,
        baudrate=None,
    )
    w._gnss_auto_tries = 20
    w._gnss_auto_disabled = False
    w._gnss_retry_timer = None

    w._on_gnss_auto_done(False, "port busy")

    assert w._gnss_auto_tries == 21
    assert w._gnss_retry_timer.isActive()
    w._gnss_retry_timer.stop()
