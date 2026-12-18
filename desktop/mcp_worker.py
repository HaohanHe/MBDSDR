# SPDX-License-Identifier: MIT
"""
MBDSDR MCP 后台 Worker
=======================
在后台线程连接 ai-sdr Mini，定时轮询状态，
通过 Qt 信号通知 UI 更新。支持调用工具（调谐、音量、录音等）。

架构原则：只对接真实硬件后端；连接失败时显式"未连接"，
绝不回退到模拟数据并报成功。
"""

import sys
import json
import logging
import os
import time
import threading
from typing import Optional, Dict, Any, List

from PySide6.QtCore import QMetaObject, QObject, QThread, Qt, Signal, QTimer, Slot

# 确保能导入上层目录的 mbdsdr_mcp_client
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger(__name__)

# Qt 无关的编排纯逻辑：端点解析 / schema 归一 / 可配置别名表 / 转发策略
from mcp_protocol import (
    MCP_TOOL_ALIASES,
    annotate_write_gate,
    firmware_tools_to_mcp_schema,
    normalize_tool_call,
    resolve_mcp_endpoint,
)

try:
    from mbdsdr_mcp_client import MBDSDRClient
    HAS_MCP_CLIENT = True
except ImportError:
    HAS_MCP_CLIENT = False
    print("警告: 无法导入 mbdsdr_mcp_client，硬件将处于未连接状态", file=sys.stderr)

try:  # pragma: no cover - 失败消息整形（clean_exc 战役先例），缺失时退化原文
    from mbdsdr_ai.tool_registry import clean_exc as _clean_exc
except Exception as exc:  # noqa: BLE001
    logger.debug("clean_exc 不可用，错误文本退化为原文: %s", exc)

    def _clean_exc(e):  # type: ignore[misc]
        return str(e)


# ============================================================================
# MCP Worker (后台线程)
# ============================================================================

class MCPWorker(QObject):
    """MCP 后台 Worker，在独立线程中运行。"""

    # 信号
    status_updated = Signal(dict)       # get_status 结果
    gps_updated = Signal(dict)          # get_gps 结果
    imu_updated = Signal(dict)          # get_imu 结果
    connection_changed = Signal(bool, str)  # 连接状态 (connected, message)
    tool_result = Signal(str, dict)     # 工具调用结果 (tool_name, result)
    request_tool = Signal(str, dict)    # UI 请求调用工具 (tool_name, params)，worker 线程执行
    error_occurred = Signal(str)        # 错误信息
    log_message = Signal(str)           # 日志
    finished = Signal()                 # Worker 生命周期结束（stop 完成）→ 线程退出

    def __init__(self, host: str = "", port: int = 0, parent=None):
        super().__init__(parent)
        # 端点：显式参数 > 环境变量(MBDSDR_MCP_HOST/PORT) > tokens.MCP 默认值
        self.host, self.port = resolve_mcp_endpoint(
            host or None, port if port else None)
        self.client: Optional[MBDSDRClient] = None
        self.connected = False
        self.running = False
        self._started = False
        self._stopped = False
        self._stop_requested = False
        self._finished_emitted = False
        # stop 跨线程取消时，锁内的每次状态读写都校验本次连接；防止迟到的
        # get_version 成功/失败覆盖停止态，也防止 stop 前排队的 start 复活。
        self._generation = 0
        self._generation_lock = threading.Lock()
        self.poll_interval_ms = 1000  # 轮询间隔
        self._timer: Optional[QTimer] = None
        # 客户端调用互斥锁：轮询（worker 线程）与 AI 线程的同步转发共用一个
        # WebSocket，序列化收发避免响应 id 错位。
        self._call_lock = threading.Lock()
        # 设备 list_tools 报告的硬件工具注册名（硬件面事实源；未连接时为空）
        self._mcp_tool_names: set = set()
        # UI 线程 emit request_tool → worker 线程在 call_tool 槽中执行（跨线程自动排队）
        self.request_tool.connect(self.call_tool)

    def _connect_generation(self) -> int:
        """返回当前连接代次；停止后的实例永久失效，不允许再次 start。"""
        with self._generation_lock:
            if self._stopped or self._stop_requested:
                return -1
            if not self._started:
                self._started = True
            return self._generation

    def _connect_is_current_locked(self, generation: int) -> bool:
        return (generation >= 0 and not self._stopped
                and not self._stop_requested
                and generation == self._generation)

    def _connect_is_current(self, generation: int) -> bool:
        with self._generation_lock:
            return self._connect_is_current_locked(generation)

    def _emit_finished_once(self) -> None:
        with self._generation_lock:
            if self._finished_emitted:
                return
            self._finished_emitted = True
        self.finished.emit()

    def request_stop(self) -> None:
        """跨线程立即使途连接失效，并关闭客户端以唤醒阻塞调用。

        信号/定时器仍由 worker 自己的 stop 槽发布；这里不能只排队等待，
        否则卡在 ``get_version`` 的线程永远轮不到执行 stop。
        """
        with self._generation_lock:
            self._stop_requested = True
            self.running = False
            self.connected = False
            self._generation += 1
            client = self.client
            self.client = None
            self._mcp_tool_names = set()
        if (client is not None):
            try:
                client.close()
            except Exception as exc:
                logger.debug("request_stop 关闭 MCP 客户端失败，随后丢弃引用: %s",
                             exc)

    @Slot()
    def start(self):
        """启动 Worker（在新线程中调用）。"""
        generation = self._connect_generation()
        if generation < 0:
            return
        with self._generation_lock:
            if (self._stopped or self._stop_requested
                    or generation != self._generation or self.running):
                return
            self.running = True
        self.log_message.emit(f"MCP Worker 启动 (host={self.host}, port={self.port})")
        # 连接尝试结束（成功或失败）都不是 Worker 生命周期结束。只有显式
        # stop 才发布 finished/退出线程；否则成功连接会立即 quit，永远轮询
        # 不到硬件状态，失败连接也会留下 running=True 的假活线程。
        self._connect(generation)

        # 连接期间可能已在其他线程 stop；旧 start 不得再武装定时器。
        timer = None
        with self._generation_lock:
            if self._connect_is_current_locked(generation):
                timer = QTimer()
                self._timer = timer
        if timer is None:
            return
        timer.timeout.connect(self._poll)
        timer.start(self.poll_interval_ms)
        with self._generation_lock:
            current = self._connect_is_current_locked(generation)
            if timer.isActive() and self._timer is timer and current:
                self.log_message.emit(f"轮询定时器启动，间隔 {self.poll_interval_ms}ms")
            else:
                timer.stop()

    @Slot()
    def stop(self):
        """停止 Worker，原子作废在途连接，并保证停止信号先于 finished。"""
        with self._generation_lock:
            first_stop = not self._stopped
            self._stopped = True
            self.running = False
            self.connected = False
            self._generation += 1
            timer = self._timer
            self._timer = None
            client = self.client
            self.client = None
            self._mcp_tool_names = set()
        if timer is not None:
            timer.stop()
        if client is not None:
            # 先 detach 所有权再关客户端：get_version 最多阻塞到客户端超时，
            # stop 本身不能被它拖住，更不能用有界 wait 后仍把实例借给旧回调。
            try:
                client.close()
            except Exception as exc:
                logger.debug("stop 关闭 MCP 客户端失败，所有权仍不回交旧回调: %s",
                             exc)
            finally:
                # WebSocket.close() 可能与在途 recv 并发；给它一个短窗口退出，
                # 但绝不把所有权交还给迟到的 _connect 回调。
                acquired = self._call_lock.acquire(timeout=1.0)
            if acquired:
                self._call_lock.release()
        if first_stop:
            self.connection_changed.emit(False, "已断开")
            self.log_message.emit("MCP Worker 已停止")
        self._emit_finished_once()

    def _connect(self, generation: Optional[int] = None):
        """连接 ai-sdr Mini。失败时显式未连接，绝不回退模拟数据。"""
        if generation is None:
            generation = self._connect_generation()
        if generation < 0:
            return

        client = None
        try:
            if not HAS_MCP_CLIENT:
                if self._connect_is_current(generation):
                    self.error_occurred.emit("未连接: mbdsdr_mcp_client 库不可用")
                    self.connection_changed.emit(False, "未连接：缺少 mbdsdr_mcp_client 客户端库")
                return

            candidate = MBDSDRClient(self.host, self.port, timeout=5)
            with self._generation_lock:
                if not self._connect_is_current_locked(generation):
                    candidate.close()
                    return
                client = candidate
                self.client = client
            with self._call_lock:
                if not self._connect_is_current(generation):
                    return
                if not client.connect():
                    raise ConnectionError("WebSocket 连接失败")
                # 测试连接：必须拿到成功结果。「错误:即失败」——get_version 回
                # 错误信封时绝不能报"已连接 (固件 unknown)"伪装成功。
                resp = client.call("get_version")
            with self._generation_lock:
                if not self._connect_is_current_locked(generation):
                    return
                if "error" in resp:
                    raise ConnectionError(f"get_version 返回错误: {resp['error']}")
                version = resp.get("result") or {}
                self.connected = True
            fw = version.get("firmware", "unknown")
            self.connection_changed.emit(True, f"已连接 {self.host}:{self.port} (固件 {fw})")
            self.log_message.emit(f"连接成功，固件版本: {fw}")
        except Exception as e:
            with self._generation_lock:
                if not self._connect_is_current_locked(generation):
                    return
                self.connected = False
                if self.client is client:
                    self.client = None
            message = _clean_exc(e)
            self.error_occurred.emit(f"连接失败: {message}")
            self.log_message.emit(f"连接失败: {message}（不回退模拟数据）")
            self.connection_changed.emit(False, f"连接失败：{message}")

    def _poll(self):
        """定时轮询状态。仅在真实硬件已连接时轮询；未连接时不产生任何数据。"""
        if not self.running:
            return

        try:
            if not (self.client and self.connected):
                # 未连接：不 emit 任何合成数据，UI 维持"未连接"态
                return

            try:
                with self._call_lock:
                    resp = self.client.call("get_status")
                if "error" in resp:
                    # 「错误:即失败」：错误信封不得冒充状态数据下发，
                    # 否则下游会把 {"code","message"} 当状态字典消费。
                    self.log_message.emit(f"get_status 失败: {resp['error']}")
                else:
                    self.status_updated.emit(resp.get("result") or {})
            except Exception as e:
                self.log_message.emit(f"get_status 失败: {_clean_exc(e)}")

            try:
                with self._call_lock:
                    gps = self.client.get_gps()
                # 真实硬件：仅在有 fix 时标注 source="real"；
                # 否则按"未连接"处理，emit 全 None 字典，避免 UI 用旧值/0 伪装。
                if isinstance(gps, dict) and gps.get("fix"):
                    gps["source"] = "real"
                    gps["timestamp"] = time.time()
                    self.gps_updated.emit(gps)
                else:
                    self.gps_updated.emit({
                        "fix": False, "source": "none",
                        "lat": None, "lon": None, "alt": None,
                        "sats": 0, "hdop": None,
                        "timestamp": time.time(),
                    })
            except Exception as e:
                self.log_message.emit(f"get_gps 失败: {_clean_exc(e)}")
                self.gps_updated.emit({
                    "fix": False, "source": "none",
                    "lat": None, "lon": None, "alt": None,
                    "sats": 0, "hdop": None,
                    "timestamp": time.time(),
                })

            try:
                with self._call_lock:
                    imu = self.client.get_imu()
                # 真实硬件：有有效 acc 数据才标注 source="real"；
                # 否则 emit 全 None 字典。
                if isinstance(imu, dict) and imu.get("acc") is not None:
                    imu["source"] = "real"
                    imu["timestamp"] = time.time()
                    self.imu_updated.emit(imu)
                else:
                    self.imu_updated.emit({
                        "source": "none",
                        "acc": None, "gyr": None,
                        "mag": None, "temp": None,
                        "timestamp": time.time(),
                    })
            except Exception as e:
                self.log_message.emit(f"get_imu 失败: {_clean_exc(e)}")
                self.imu_updated.emit({
                    "source": "none",
                    "acc": None, "gyr": None,
                    "mag": None, "temp": None,
                    "timestamp": time.time(),
                })
        except Exception as e:
            self.error_occurred.emit(f"轮询异常: {_clean_exc(e)}")
            self.log_message.emit(f"轮询异常: {_clean_exc(e)}")

    # ========================================================================
    # 工具调用（从 UI 线程调用，通过信号返回结果）
    # ========================================================================

    @Slot(str, dict)
    def call_tool(self, tool_name: str, params: Dict):
        """调用 MCP 工具（异步路径：UI 请求 → worker 线程执行 → tool_result 信号）。

        只走真实硬件路径；未连接时返回错误。软件工具名不二次转发（skipped）。
        """
        self.log_message.emit(f"调用工具: {tool_name} params={params}")

        try:
            if self.client and self.connected:
                # 与轮询、AI 线程同步转发共用同一把锁：三条路径都走同一条
                # WebSocket，不串行会把响应 id 配错到别的调用上。
                with self._call_lock:
                    result = self._real_tool(tool_name, params)
            else:
                result = {"error": "未连接", "success": False}

            self.tool_result.emit(tool_name, result)
        except Exception as e:
            self.error_occurred.emit(f"工具调用失败: {_clean_exc(e)}")
            self.tool_result.emit(tool_name,
                                  {"error": _clean_exc(e), "success": False})

    def call_tool_sync(self, tool_name: str, params: Dict) -> Dict:
        """同步调用硬件工具（供 AI 工具环内的 MCP handler 用，任意线程可调）。

        与轮询共用 _call_lock，序列化对同一 WebSocket 的收发；不 emit
        tool_result（结果由调用方直接拿到，避免与步骤卡重复记账）。
        """
        if not (self.client and self.connected):
            return {"error": "未连接", "success": False}
        try:
            with self._call_lock:
                return self._real_tool(tool_name, params)
        except Exception as e:
            logger.debug("同步工具调用失败（%s）: %s", tool_name, e)
            return {"error": _clean_exc(e), "success": False}

    def fetch_mcp_tools(self) -> List[Dict]:
        """从设备 list_tools 取硬件工具 schema（MCP 标准形状）。

        顺带记录注册名（硬件面事实源）。未连接/失败时返回空列表——
        不臆造工具 schema；调用方按空态如实提示。
        """
        if not (self.client and self.connected):
            return []
        try:
            with self._call_lock:
                raw = self.client.list_tools()
        except Exception as e:
            self.log_message.emit(f"list_tools 失败: {_clean_exc(e)}（不注册任何工具）")
            return []
        tools = annotate_write_gate(
            firmware_tools_to_mcp_schema(raw if isinstance(raw, list) else []))
        self._mcp_tool_names = {t["name"] for t in tools}
        self.log_message.emit(f"设备报告 {len(tools)} 个硬件工具")
        return tools

    def is_hardware_tool(self, tool_name: str) -> bool:
        """是否属于硬件面（设备注册名 ∪ 可配置别名表）——转发链的准入判据。"""
        name = (tool_name or "").strip()
        return bool(name) and (name in self._mcp_tool_names
                               or name in MCP_TOOL_ALIASES)

    def _real_tool(self, tool_name: str, params: Dict) -> Dict:
        """通用 JSON-RPC 转发：只转发硬件面，软件工具不二次转发。

        - 转发目标由 normalize_tool_call 决定（设备注册名或可配置别名表，
          不再内联写死方法名映射）；
        - 非硬件面的调用如实返回 skipped（不是失败，不制造「未知工具」噪声）。
        """
        if not self.client:
            return {"error": "客户端未初始化", "success": False}

        plan = normalize_tool_call(tool_name, params, self._mcp_tool_names)
        if plan is None:
            return {"skipped": True, "success": True,
                    "reason": f"软件工具 {tool_name} 不二次转发"}

        resp = self.client.call(plan["method"], plan["params"])
        if "error" in resp:
            return {"error": resp["error"], "success": False}
        result = resp.get("result", {})
        # 三条返回（未连接/失败/成功）都必须带 success：下游只认这一个字段。
        # 设备只回 ok 的（MCP 信封口径）在产出端折算成 success，不让展示层再猜。
        if isinstance(result, dict):
            if "success" not in result:
                result["success"] = bool(result["ok"]) if "ok" in result else True
            return result
        return {"success": True, "result": result}


# ============================================================================
# Worker 管理器（在 UI 线程中使用）
# ============================================================================

class MCPWorkerManager:
    """管理 MCP Worker 的生命周期（UI 线程使用）。"""

    def __init__(self):
        self.thread: Optional[QThread] = None
        self.worker: Optional[MCPWorker] = None

    def start(self, host: str = "", port: int = 0) -> MCPWorker:
        """启动 Worker 线程。端点缺省时按 mcp_protocol.resolve_mcp_endpoint
        解析（环境变量可覆盖 tokens.MCP 默认值）。"""
        self.stop()  # 先停止旧的

        self.thread = QThread()
        self.worker = MCPWorker(host, port)
        self.worker.moveToThread(self.thread)

        self.thread.started.connect(self.worker.start)
        # 自定义信号 finished（stop 完成时发出）→ 线程退出；必须 connect，
        # 不能 `worker.finished = thread.quit` 赋值个 bound method 冒充信号。
        self.worker.finished.connect(self.thread.quit, Qt.DirectConnection)
        self.thread.finished.connect(
            lambda done=self.thread: self._release_if_current(done))
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)

        self.thread.start()
        return self.worker

    def _release_if_current(self, thread):
        """线程确实退出后才交还所有权；旧线程不得清理新启动的实例。"""
        if self.thread is thread:
            self.worker = None
            self.thread = None

    def stop(self):
        """停止 Worker 线程；有界 wait 超时时保留所有权，等待真实 finished。"""
        worker = self.worker
        thread = self.thread
        if worker is not None and thread is not None:
            if thread.isRunning():
                # QObject 归 worker 线程所有。跨线程直接调用 stop 会让
                # connection_changed 排队到即将退出的线程，从而丢失终态；
                # 显式排队后，由 worker 自己在退出前发布停止信号。
                worker.request_stop()
                QMetaObject.invokeMethod(worker, "stop", Qt.QueuedConnection)
            else:
                self._release_if_current(thread)
                return
        elif worker is not None:
            worker.stop()
        if thread is not None:
            # worker.finished 已连接 thread.quit；不提前 quit，避免越过排队 stop。
            if thread.wait(3000):
                self._release_if_current(thread)
