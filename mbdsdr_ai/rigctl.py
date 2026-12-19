# SPDX-License-Identifier: MIT
"""Hamlib ``rigctld`` 文本协议客户端（通用电台 CAT 生态桥）。

用途：MBDSDR 不直接依赖 Hamlib C 库，而是通过本机/局域网已运行的
``rigctld``（Hamlib 自带守护进程，默认 127.0.0.1:4532）用其行文本协议控制
电台。这样一次覆盖 Icom / Yaesu / Kenwood / Elecraft / Xiegu 等 Hamlib 支持
的型号，也能与 WSJT-X / FLRig / fldigi 共用同一个 rigctld。

协议（Hamlib rigctl protocol，每行一条命令，回复一行或多行）：
  - ``f`` 读频率 → 频率 Hz（浮点/整数文本）
  - ``F <hz>`` 设频率 → ``RPRT 0``
  - ``m`` 读模式 → ``<MODE> <passband>`` 再跟 ``RPRT 0``
  - ``M <MODE> <passband>`` 设模式 → ``RPRT 0``
  - ``t`` 读 PTT → ``0`` / ``1`` 再跟 ``RPRT 0``
  - ``T <0|1>`` 设 PTT → ``RPRT 0``
  - ``q`` 退出 rigctld（本客户端不发送，断开只关闭 TCP）

诚实边界：任何连接失败 / 超时 / 非 0 RPRT 都抛 :class:`RigCtlError`（带中文
原因与下一步提示），绝不伪造成功；本模块不直接操作串口，也不自动启动 rigctld。
"""
from __future__ import annotations

import logging
import socket
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = ["RigCtlClient", "RigCtlError", "RigCtlRadioAdapter",
           "DEFAULT_RIGCTLD_HOST", "DEFAULT_RIGCTLD_PORT"]

DEFAULT_RIGCTLD_HOST = "127.0.0.1"
DEFAULT_RIGCTLD_PORT = 4532


class RigCtlError(Exception):
    """rigctld 连接/协议失败（message 为中文可读原因）。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class RigCtlClient:
    """最小 rigctld 行协议客户端。"""

    def __init__(self, host: str = DEFAULT_RIGCTLD_HOST,
                 port: int = DEFAULT_RIGCTLD_PORT, timeout: float = 1.5):
        self.host = host or DEFAULT_RIGCTLD_HOST
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._rfile = None

    # ------------------------------------------------------------- lifecycle
    def connect(self) -> None:
        """连接 rigctld；失败抛 RigCtlError（含下一步提示）。"""
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port),
                                            timeout=self.timeout)
            sock.settimeout(self.timeout)
            self._sock = sock
            self._rfile = sock.makefile("rb")
        except OSError as exc:
            self._sock = None
            self._rfile = None
            logger.debug("连接 rigctld %s:%d 失败: %s", self.host, self.port, exc)
            raise RigCtlError(
                f"连接 rigctld {self.host}:{self.port} 失败。下一步：确认已启动 "
                f"Hamlib rigctld（rigctld -m <型号> -r <串口>）且主机/端口正确后重试。")

    def close(self) -> None:
        rfile, sock = self._rfile, self._sock
        self._rfile = None
        self._sock = None
        try:
            if rfile is not None:
                rfile.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if sock is not None:
                sock.close()
        except Exception:  # noqa: BLE001
            pass

    def is_connected(self) -> bool:
        return self._sock is not None

    # ---------------------------------------------------------------- io core
    def _send(self, line: str) -> None:
        sock = self._sock
        if sock is None:
            raise RigCtlError("尚未连接 rigctld。下一步：先点「连接」再操作。")
        try:
            sock.sendall((line.strip() + "\n").encode("ascii"))
        except OSError as exc:
            logger.debug("rigctld 发送失败: %s", exc)
            self.close()
            raise RigCtlError(
                "rigctld 连接已断开。下一步：确认 rigctld 仍在运行后重新连接。")

    def _readline(self) -> str:
        rfile = self._rfile
        if rfile is None:
            raise RigCtlError("尚未连接 rigctld。下一步：先点「连接」再操作。")
        try:
            raw = rfile.readline(1024)
        except OSError as exc:
            logger.debug("rigctld 读取失败: %s", exc)
            self.close()
            raise RigCtlError(
                "读取 rigctld 回复超时或断开。下一步：检查 rigctld 与电台串口状态后重连。")
        if not raw:
            self.close()
            raise RigCtlError(
                "rigctld 已关闭连接。下一步：确认 rigctld 仍在运行后重新连接。")
        return raw.decode("utf-8", "replace").strip()

    @staticmethod
    def _check_rprt(line: str, action: str) -> None:
        if line.upper().startswith("RPRT"):
            parts = line.split()
            code = parts[1] if len(parts) > 1 else "?"
            try:
                ok = int(code) == 0
            except ValueError:
                ok = False
            if not ok:
                raise RigCtlError(
                    f"rigctld 拒绝{action}（RPRT {code}）。下一步：确认电台已连接且"
                    "该频率/模式/操作被当前电台支持后重试。")

    # --------------------------------------------------------------- commands
    def get_frequency(self) -> int:
        self._send("f")
        line = self._readline()
        if line.upper().startswith("RPRT"):
            self._check_rprt(line, "读频率")
            raise RigCtlError("rigctld 未返回频率值。下一步：确认电台连接正常后重试。")
        try:
            hz = int(round(float(line.split()[0])))
        except (ValueError, IndexError):
            raise RigCtlError(
                f"rigctld 返回的频率无法解析（{line[:40]}）。下一步：确认 rigctld "
                "版本/电台驱动正常后重试。")
        self._check_rprt(self._readline(), "读频率")
        if hz <= 0:
            raise RigCtlError("读取到的频率为 0 Hz。下一步：确认电台已连到 rigctld 后重试。")
        return hz

    def set_frequency(self, hz: int) -> None:
        try:
            value = int(round(float(hz)))
        except (TypeError, ValueError):
            raise RigCtlError("频率参数无效。下一步：填写正数 Hz 频率后重试。")
        if value <= 0:
            raise RigCtlError("频率必须大于 0 Hz。下一步：填写有效频率后重试。")
        self._send(f"F {value}")
        self._check_rprt(self._readline(), "设置频率")

    def get_mode(self) -> Tuple[str, int]:
        self._send("m")
        line = self._readline()
        self._check_rprt(line, "读模式")
        parts = line.replace(" ", "\t", 1).split("\t") if line else []
        mode = parts[0].strip().upper() if parts else ""
        if not mode:
            raise RigCtlError("rigctld 未返回模式。下一步：确认电台连接正常后重试。")
        passband = 0
        if len(parts) > 1:
            try:
                passband = int(float(parts[1].strip() or 0))
            except ValueError:
                passband = 0
        self._check_rprt(self._readline(), "读模式")
        return mode, passband

    def set_mode(self, mode: str, passband: int = 0) -> None:
        m = (mode or "").strip().upper()
        if not m:
            raise RigCtlError("模式不能为空。下一步：选择 USB/LSB/CW/AM/FM 后重试。")
        try:
            pb = int(passband)
        except (TypeError, ValueError):
            pb = 0
        self._send(f"M {m} {pb}")
        self._check_rprt(self._readline(), f"设置模式 {m}")

    def get_ptt(self) -> bool:
        self._send("t")
        line = self._readline()
        if line.upper().startswith("RPRT"):
            self._check_rprt(line, "读 PTT")
            raise RigCtlError("rigctld 未返回 PTT 状态。下一步：确认电台连接正常后重试。")
        self._check_rprt(self._readline(), "读 PTT")
        return line.strip().startswith("1")

    def set_ptt(self, on: bool) -> None:
        self._send("T 1" if on else "T 0")
        self._check_rprt(self._readline(), "PTT 发射" if on else "PTT 释放")


class RigCtlRadioAdapter:
    """把 rigctld 适配成 RadioCAT 风格接口，供 radio_* 工具透明使用。

    失败不抛异常，返回 False 并把中文原因放在 ``last_error``，调用方据此如实
    汇报；PTT/写频仍受工具层硬门约束。
    """

    def __init__(self, host: str = DEFAULT_RIGCTLD_HOST,
                 port: int = DEFAULT_RIGCTLD_PORT, timeout: float = 1.5):
        self.host = host or DEFAULT_RIGCTLD_HOST
        self.port = int(port)
        self.port_label = f"{self.host}:{self.port}"
        self.baudrate = 0
        self.model = "rigctl"
        self.ptt_method = "rigctld"
        self.last_error = ""
        self._client = RigCtlClient(host=self.host, port=self.port,
                                    timeout=timeout)
        self._connected = False

    def connect(self, *_args, **_kwargs) -> bool:
        try:
            self._client.connect()
            self._connected = True
            self.last_error = ""
            return True
        except RigCtlError as exc:
            self._connected = False
            self.last_error = exc.message
            return False

    def disconnect(self) -> None:
        self._connected = False
        self._client.close()

    def set_frequency(self, freq_hz: int) -> bool:
        try:
            self._client.set_frequency(freq_hz)
            return True
        except RigCtlError as exc:
            self.last_error = exc.message
            return False

    def get_frequency(self) -> Optional[int]:
        try:
            return self._client.get_frequency()
        except RigCtlError as exc:
            self.last_error = exc.message
            return None

    def set_mode(self, mode: str) -> bool:
        try:
            self._client.set_mode(mode)
            return True
        except RigCtlError as exc:
            self.last_error = exc.message
            return False

    def set_ptt(self, on: bool) -> bool:
        try:
            self._client.set_ptt(on)
            return True
        except RigCtlError as exc:
            self.last_error = exc.message
            return False
