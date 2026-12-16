# SPDX-License-Identifier: MIT
"""Always-on 批：GNSS 串口在「自动探测端口」模式下拔插改号后重连会自动重新探测。

显式端口（用户指定）永不触发自动探测（保持既有钉扎语义）。
"""
import os
import sys
import time
import threading
import queue

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from mbdsdr_ai.serial_gnss import SerialGNSSReader  # noqa: E402


class _QuietSerial:
    def __init__(self):
        self.q = queue.Queue()
        self.closed = False

    def readline(self):
        try:
            return self.q.get(timeout=0.05)
        except queue.Empty:
            return b""

    def close(self):
        self.closed = True


def test_auto_detected_start_remembers_autodetect_flag():
    reader = SerialGNSSReader()
    reader._data_timeout = 0.5
    opened = []
    reader.auto_detect = lambda: {"port": "COM5", "baudrate": 9600}
    reader._open_serial = lambda port, baud: opened.append((port, baud)) or _QuietSerial()
    try:
        assert reader.start(None) is True
        assert opened == [("COM5", 9600)]
        assert reader.port == "COM5"
        assert reader._port_autodetected is True
    finally:
        reader.stop()


def test_reconnect_redetects_new_port_when_autodetected_port_fails():
    reader = SerialGNSSReader()
    reader._port = "COM5"
    reader._baudrate = 9600
    reader._port_autodetected = True
    reader._reconnect_interval = 0.01
    reader._running.set()
    attempts = []
    new_ser = _QuietSerial()

    def fake_open(port, baud):
        attempts.append((port, baud))
        if port == "COM5":
            raise OSError("no such port")
        return new_ser

    reader._open_serial = fake_open
    reader.auto_detect = lambda: {"port": "COM7", "baudrate": 115200}
    result = reader._reconnect()

    assert result is True
    assert attempts == [("COM5", 9600), ("COM7", 115200)]
    assert reader.port == "COM7"
    assert reader.baudrate == 115200
    assert reader.is_connected() is True
    reader._running.clear()


def test_explicit_port_never_autodetects_on_reconnect():
    reader = SerialGNSSReader()
    reader._port = "COM10"
    reader._baudrate = 9600
    reader._port_autodetected = False
    reader._reconnect_interval = 0.01
    reader._running.set()
    detected = []

    def fake_open(port, baud):
        raise OSError("no such port")

    reader._open_serial = fake_open
    reader.auto_detect = lambda: detected.append("detect") or {"port": "COM7", "baudrate": 115200}
    worker = threading.Thread(target=reader._reconnect, daemon=True)
    worker.start()
    try:
        time.sleep(0.08)
    finally:
        reader._running.clear()
        worker.join(1.0)

    assert detected == [], "显式端口重连不得走自动探测"
    assert reader.port == "COM10"


def test_explicit_port_start_is_not_marked_autodetected():
    reader = SerialGNSSReader()
    called = []

    def boom(*_a, **_k):
        called.append("auto")
        raise AssertionError("显式端口不应调用 auto_detect")

    reader.auto_detect = boom
    reader._open_serial = lambda port, baud: (_ for _ in ()).throw(OSError("no port"))
    assert reader.start("COM10", 9600) is False
    assert called == []
    assert reader._port_autodetected is False


def test_restart_same_autodetected_port_keeps_autodetect_semantics():
    """主窗重连会用真实端点重启同一个自动探测来的口，该会话仍须保持自动语义。"""
    reader = SerialGNSSReader()
    reader._data_timeout = 0.5
    reader.auto_detect = lambda: {"port": "COM5", "baudrate": 9600}
    reader._open_serial = lambda port, baud: _QuietSerial()
    try:
        assert reader.start(None) is True
        assert reader._port_autodetected is True
        assert reader.start(reader.port, reader.baudrate) is True
        assert reader._port_autodetected is True, "同一自动探测口重启不得退化成显式端口"
        assert reader.start("COM10", 9600) is True
        assert reader._port_autodetected is False, "换了显式端口后不再自动探测"
    finally:
        reader.stop()
