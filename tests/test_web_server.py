# SPDX-License-Identifier: MIT
"""
test_web_server.py — WebServer HTTP / WebSocket 确定性单测。

验证：
  * 无后端时 GET /api/status -> connected=false，/api/spectrum -> connected=false（红线）
  * GET / 状态页 200
  * 接上假后端 + push IQ 后 /api/spectrum 返回真实 bins
  * WS /ws/spectrum 收到二进制频谱帧
  * WS /ws/audio 收到 PCM 帧
"""
import json
import os
import sys
import time
import urllib.request

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mbdsdr_ai.web import WebServer, decode_spectrum_frame, SPECTRUM_MARKER, AUDIO_MARKER


class _FakeBackend:
    def __init__(self, connected=True):
        self.connected = connected


def _get_json(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read().decode())


def test_no_backend_safe_fallback():
    with WebServer(host="127.0.0.1", port=0, backend=None) as srv:
        status = _get_json(f"http://127.0.0.1:{srv.port}/api/status")
        assert status["connected"] is False
        assert status["service"] == "mbdsdr_ai.web"

        spec = _get_json(f"http://127.0.0.1:{srv.port}/api/spectrum")
        assert spec == {"connected": False}


def test_index_page_and_404():
    with WebServer(host="127.0.0.1", port=0, backend=None) as srv:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/", timeout=5) as r:
            assert r.status == 200
            body = r.read().decode()
            assert "MBDSDR" in body
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/nope", timeout=5)
            assert False, "expected 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404


def test_spectrum_api_after_backend_pushes():
    be = _FakeBackend(connected=True)
    with WebServer(host="127.0.0.1", port=0, backend=be, fft_size=512, target_bins=128) as srv:
        status = _get_json(f"http://127.0.0.1:{srv.port}/api/status")
        assert status["connected"] is True

        # 后端还没推 IQ
        spec = _get_json(f"http://127.0.0.1:{srv.port}/api/spectrum")
        assert spec["connected"] is True
        assert spec["data"] is False

        # 推一帧已知正弦
        n = 512
        t = np.arange(n) / 1_000_000.0
        iq = (0.5 * np.exp(2j * np.pi * 50_000.0 * t)).astype(np.complex64)
        srv.spectrum_streamer.push_iq(iq, 100_000.0, 1_000_000.0, force=True)

        spec = _get_json(f"http://127.0.0.1:{srv.port}/api/spectrum")
        assert spec["connected"] is True and spec["data"] is True
        assert len(spec["bins"]) == 128
        assert spec["center_freq_hz"] == 100_000
        # 峰值在 150kHz 附近
        assert abs(spec["peak_freq_hz"] - 150_000.0) <= 1_000_000 / 128


def test_ws_spectrum_and_audio():
    websockets_sync = pytest.importorskip("websockets.sync.client")
    connect = websockets_sync.connect

    be = _FakeBackend(connected=True)
    srv = WebServer(host="127.0.0.1", port=0, backend=be, fft_size=512, target_bins=128)
    srv.start()
    try:
        # --- spectrum ws ---
        with connect(f"ws://127.0.0.1:{srv.port}/ws/spectrum", open_timeout=5) as ws:
            n = 512
            t = np.arange(n) / 1_000_000.0
            iq = (0.5 * np.exp(2j * np.pi * -20_000.0 * t)).astype(np.complex64)
            srv.spectrum_streamer.push_iq(iq, 100_000.0, 1_000_000.0, force=True)
            # 服务器连接后立即下发一条 JSON status（server.py:135，前端据此显示
            # 连接状态），其后才是二进制频谱帧；跳过文本 status 直到拿到二进制帧。
            while True:
                msg = ws.recv(timeout=5)
                if isinstance(msg, (bytes, bytearray)):
                    break
            assert msg[0] == SPECTRUM_MARKER
            decoded = decode_spectrum_frame(bytes(msg))
            assert len(decoded["bins"]) == 128

        # --- audio ws ---
        with connect(f"ws://127.0.0.1:{srv.port}/ws/audio", open_timeout=5) as ws:
            pcm = (np.ones(256, dtype=np.int16) * 1000)
            srv.audio_streamer.push_audio(pcm)
            # 同 spectrum：连接后先收到 JSON status，跳过直到二进制 PCM 帧。
            while True:
                msg = ws.recv(timeout=5)
                if isinstance(msg, (bytes, bytearray)):
                    break
            assert msg[0] == AUDIO_MARKER
            assert len(msg) == 1 + 256 * 2
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# 关闭竞态：客户端半途断开时，wfile.write/flush 可能抛 ValueError
# （"I/O operation on closed file"）。必须按断连处理，不能让异常冒进
# BaseHTTPRequestHandler 的线程。
# ---------------------------------------------------------------------------


class _ClosedWFile:
    def write(self, data):
        raise ValueError("I/O operation on closed file")

    def flush(self):
        raise ValueError("I/O operation on closed file")


class _ClosedRFile:
    def read(self, n):
        raise ValueError("I/O operation on closed file")


class _FakeRequest:
    def settimeout(self, timeout):
        pass


class _FakeStreamer:
    def __init__(self):
        self.added = []
        self.removed = []

    def add_subscriber(self, ws):
        self.added.append(ws)

    def remove_subscriber(self, ws):
        self.removed.append(ws)


class _ClosedConnHandler:
    def __init__(self):
        self.wfile = _ClosedWFile()
        self.rfile = _ClosedRFile()
        self.request = _FakeRequest()


def test_ws_send_loop_treats_closed_file_as_disconnect():
    from mbdsdr_ai.web.server import _WebSocket, _OPCODE_TEXT

    ws = _WebSocket(_ClosedConnHandler(), _FakeStreamer())
    ws._enqueue(_OPCODE_TEXT, b"{}")
    ws._send_loop()

    assert ws.socket_error is True
    assert ws.open is False


def test_ws_run_treats_closed_file_as_disconnect():
    from mbdsdr_ai.web.server import _WebSocket

    streamer = _FakeStreamer()
    ws = _WebSocket(_ClosedConnHandler(), streamer)
    ws.run()  # 不得抛出

    assert ws.socket_error is True
    assert ws.open is False
    assert streamer.removed == [ws]
