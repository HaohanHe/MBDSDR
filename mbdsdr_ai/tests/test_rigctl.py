# SPDX-License-Identifier: MIT
"""rigctld 行协议客户端：用本地假 TCP 服务验证命令/回复解析与诚实报错。"""
from __future__ import annotations

import socket
import threading

import pytest

from mbdsdr_ai.rigctl import RigCtlClient, RigCtlError


class _FakeRigCtlServer:
    def __init__(self, replies):
        self.replies = list(replies)
        self.received: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(1)
        self._sock.settimeout(5.0)
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self):
        try:
            conn, _ = self._sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(5.0)
            buf = b""
            while True:
                try:
                    data = conn.recv(256)
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("ascii", "replace")
                    self.received.append(line)
                    if not self.replies:
                        continue
                    reply = self.replies.pop(0)
                    conn.sendall(reply.encode("ascii"))


def test_rigctl_full_session_requests_and_replies():
    replies = [
        "14074000\nRPRT 0\n",  # f
        "RPRT 0\n",             # F
        "USB 2400\nRPRT 0\n",   # m
        "RPRT 0\n",             # M
        "1\nRPRT 0\n",          # t
        "RPRT 0\n",             # T 1
        "RPRT 0\n",             # T 0
    ]
    with _FakeRigCtlServer(replies) as srv:
        c = RigCtlClient(port=srv.port, timeout=2.0)
        c.connect()
        assert c.is_connected()
        assert c.get_frequency() == 14074000
        c.set_frequency(14200000)
        assert c.get_mode() == ("USB", 2400)
        c.set_mode("cw", 500)
        assert c.get_ptt() is True
        c.set_ptt(True)
        c.set_ptt(False)
        c.close()
        assert not c.is_connected()
    assert srv.received == [
        "f", "F 14200000", "m", "M CW 500", "t", "T 1", "T 0",
    ]


def test_rigctl_nonzero_rprt_is_actionable_error():
    replies = ["RPRT -1\n"]  # F rejected
    with _FakeRigCtlServer(replies) as srv:
        c = RigCtlClient(port=srv.port, timeout=2.0)
        c.connect()
        with pytest.raises(RigCtlError) as ei:
            c.set_frequency(1000)
        msg = str(ei.value)
        assert "设置频率" in msg and "RPRT -1" in msg and "下一步" in msg
        c.close()


def test_rigctl_get_mode_bad_rprt_and_zero_freq_rejected():
    replies = ["USB 2400\nRPRT -5\n", "0\nRPRT 0\n"]
    with _FakeRigCtlServer(replies) as srv:
        c = RigCtlClient(port=srv.port, timeout=2.0)
        c.connect()
        with pytest.raises(RigCtlError) as ei:
            c.get_mode()
        assert "RPRT -5" in str(ei.value) and "下一步" in str(ei.value)
        with pytest.raises(RigCtlError) as ei2:
            c.get_frequency()
        assert "0 Hz" in str(ei2.value)
        c.close()


def test_rigctl_connect_refused_and_unconnected_are_honest():
    # 拿一个临时端口并立刻关闭，保证本机无监听。
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    c = RigCtlClient(port=port, timeout=0.5)
    with pytest.raises(RigCtlError) as ei:
        c.connect()
    assert "下一个步" in str(ei.value) or "下一步" in str(ei.value)
    assert "rigctld" in str(ei.value)
    with pytest.raises(RigCtlError) as ei2:
        c.get_frequency()
    assert "尚未连接" in str(ei2.value)


def test_adapter_roundtrip_and_honest_failure():
    from mbdsdr_ai.rigctl import RigCtlRadioAdapter

    replies = ["14074000\nRPRT 0\n", "RPRT 0\n", "RPRT 0\n", "RPRT 0\n"]
    with _FakeRigCtlServer(replies) as srv:
        a = RigCtlRadioAdapter(port=srv.port, timeout=2.0)
        assert a.connect() is True
        assert a.port_label == f"127.0.0.1:{srv.port}"
        assert a.get_frequency() == 14074000
        assert a.set_frequency(14200000) is True
        assert a.set_mode("USB") is True
        assert a.set_ptt(False) is True
        a.disconnect()
    assert srv.received == ["f", "F 14200000", "M USB 0", "T 0"]
    # 无监听端口：connect 返回 False 且给中文原因，不抛异常
    import socket
    tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tmp.bind(("127.0.0.1", 0))
    port = tmp.getsockname()[1]
    tmp.close()
    bad = RigCtlRadioAdapter(port=port, timeout=0.5)
    assert bad.connect() is False
    assert "rigctld" in bad.last_error and "下一步" in bad.last_error


def test_radio_connect_tool_rigctl_branch(monkeypatch):
    import mbdsdr_ai.rigctl as rig_mod
    import mbdsdr_ai.sdr_tools as sdr_tools

    made = []

    class FakeAdapter:
        def __init__(self, host="127.0.0.1", port=4532, timeout=1.5):
            self.host, self.port = host, port
            self.last_error = ""
            self.ptt_method = "rigctld"
            made.append(self)

        def connect(self):
            return True

    monkeypatch.setattr(rig_mod, "RigCtlRadioAdapter", FakeAdapter)
    old = getattr(sdr_tools, "_radio_instance", None)
    try:
        out = sdr_tools._radio_connect({
            "port": "", "rigctl_host": "192.168.1.5", "rigctl_port": 4533})
        assert "Hamlib rigctld" in out and "已连接" in out
        assert made and (made[-1].host, made[-1].port) == ("192.168.1.5", 4533)
        assert sdr_tools._radio_instance is made[-1]
    finally:
        sdr_tools._radio_instance = old


def test_radio_set_handlers_report_failure_honestly(monkeypatch):
    import mbdsdr_ai.sdr_tools as sdr_tools

    class FailRadio:
        last_error = "电台拒绝或无应答"

        def set_frequency(self, hz):
            return False

        def set_mode(self, mode):
            return False

        def set_ptt(self, on):
            return False

    old = getattr(sdr_tools, "_radio_instance", None)
    sdr_tools._radio_instance = FailRadio()
    try:
        out_f = sdr_tools._radio_set_frequency({"frequency_hz": 14200000})
        assert "失败" in out_f and "下一步" in out_f
        out_m = sdr_tools._radio_set_mode({"mode": "USB"})
        assert "失败" in out_m and "下一步" in out_m
        out_p = sdr_tools._radio_ptt({"state": "on"})
        assert "失败" in out_p and "下一步" in out_p
    finally:
        sdr_tools._radio_instance = old
