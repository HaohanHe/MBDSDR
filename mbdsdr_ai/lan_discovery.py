# SPDX-License-Identifier: MIT
"""局域网无感发现（桌面侧 UDP 应答器）。

手机在同一 Wi-Fi 广播探针 ``MBDSDR_DISCOVER_V1``（UDP 8772），桌面上的
「多设备网关」回一条 JSON：服务名 / 友好名称 / HTTP 端口 / 配对路径。

诚实与安全边界：
* 只回答「网关在哪」，**绝不携带配对码、token 或任何密钥**——配对仍要
  用户在电脑端看到 6 位配对码后在手机上输入；
* 只在显式开启多设备网关（``allow_lan``）时启动；绑定失败不影响 HTTP 网关；
* 纯标准库（socket/threading/json），无 Qt / 无额外依赖。
"""
from __future__ import annotations

import json
import socket
import threading
from typing import Any, Dict, Optional

DEFAULT_DISCOVERY_PORT = 8772
PROBE_BYTES = b"MBDSDR_DISCOVER_V1"
SERVICE_NAME = "mbdsdr-gateway"
DEFAULT_DEVICE_NAME = "MBDSDR Desktop"


def build_discovery_reply(*, http_port: int, name: str = DEFAULT_DEVICE_NAME) -> bytes:
    """构造发现应答（不含配对码/token）。端口非法时抛 ValueError。"""
    port = int(http_port)
    if not (1 <= port <= 65535):
        raise ValueError("http_port 必须在 1..65535")
    clean_name = str(name or DEFAULT_DEVICE_NAME).strip()[:64] or DEFAULT_DEVICE_NAME
    payload: Dict[str, Any] = {
        "service": SERVICE_NAME,
        "version": 1,
        "name": clean_name,
        "http_port": port,
        "pair_path": "/pair",
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_discovery_probe(data: bytes) -> bool:
    """只认约定探针（去空白后逐字节相等），其它数据一律忽略。"""
    return bytes(data or b"").strip() == PROBE_BYTES


class GatewayDiscoveryResponder:
    """UDP 发现应答线程（守护线程；start/stop 幂等）。"""

    def __init__(
        self,
        *,
        http_port: int,
        name: str = DEFAULT_DEVICE_NAME,
        bind_host: str = "0.0.0.0",
        port: int = DEFAULT_DISCOVERY_PORT,
    ) -> None:
        self._reply = build_discovery_reply(http_port=http_port, name=name)
        self._bind_host = str(bind_host or "0.0.0.0")
        self._port = int(port)
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.port = self._port

    def start(self) -> int:
        """绑定并开始应答；返回实际 UDP 端口（port=0 时由系统分配）。"""
        if self._sock is not None:
            return int(self.port)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.settimeout(0.4)
            sock.bind((self._bind_host, self._port))
        except OSError:
            sock.close()
            raise
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="mbdsdr-gateway-discovery", daemon=True
        )
        self._thread.start()
        return self.port

    def _run(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            if not parse_discovery_probe(data):
                continue
            try:
                sock.sendto(self._reply, addr)
            except OSError:
                continue

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._sock = None
        self._thread = None


__all__ = [
    "DEFAULT_DEVICE_NAME",
    "DEFAULT_DISCOVERY_PORT",
    "PROBE_BYTES",
    "SERVICE_NAME",
    "GatewayDiscoveryResponder",
    "build_discovery_reply",
    "parse_discovery_probe",
]
