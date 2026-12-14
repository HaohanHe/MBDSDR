# SPDX-License-Identifier: MIT
"""PointingSession 的后台驱动器。

设备调用可能阻塞数秒，因此状态机只允许在 daemon worker 中运行；UI 线程通过
``emit`` 接收不可变快照，并通过命令队列表达人工确认/Abort。这里不依赖 Qt，
同一驱动器可用于桌面、脚本和测试。
"""
from __future__ import annotations

import logging
import queue
import threading
from typing import Callable, Optional

from .pointing_session import PointingRequest, PointingSession, PointingSnapshot, PointingStage

logger = logging.getLogger(__name__)


class PointingRunner:
    """一次运行一个任务；终态后线程退出，``start`` 可复用同一状态机。"""

    def __init__(self, session: PointingSession,
                 emit: Callable[[PointingSnapshot], None],
                 poll_interval_s: float = 0.25):
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s 必须为正数")
        self._session = session
        self._emit = emit
        self._poll_interval_s = float(poll_interval_s)
        self._commands: "queue.Queue[str]" = queue.Queue()
        self._abort_requested = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, request: PointingRequest) -> bool:
        if self.is_alive():
            return False
        self._commands = queue.Queue()
        self._abort_requested.clear()
        self._thread = threading.Thread(
            target=self._run, args=(request,), name="mbdsdr-pointing", daemon=True)
        self._thread.start()
        return True

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def approve_coarse(self) -> None:
        self._commands.put("approve_coarse")

    def approve_fine(self) -> None:
        self._commands.put("approve_fine")

    def abort(self) -> None:
        self._abort_requested.set()
        self._commands.put("abort")

    def join(self, timeout_s: Optional[float] = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout_s)

    def _run(self, request: PointingRequest) -> None:
        try:
            self._publish(self._session.start(request))
            while True:
                stage = self._session.snapshot().stage
                if stage in _TERMINAL:
                    return
                if self._abort_requested.is_set():
                    self._publish(self._session.abort())
                    return
                if stage in (PointingStage.AWAIT_COARSE_APPROVAL,
                             PointingStage.AWAIT_FINE_APPROVAL):
                    try:
                        command = self._commands.get(timeout=self._poll_interval_s)
                    except queue.Empty:
                        continue
                    if command == "abort":
                        self._publish(self._session.abort())
                        return
                    if stage is PointingStage.AWAIT_COARSE_APPROVAL:
                        if command == "approve_coarse":
                            self._publish(self._session.approve_coarse())
                    elif command == "approve_fine":
                        self._publish(self._session.approve_fine())
                    continue
                try:
                    command = self._commands.get(timeout=self._poll_interval_s)
                except queue.Empty:
                    self._publish(self._session.poll())
                    continue
                if command == "abort":
                    self._publish(self._session.abort())
                    return
                # 移动/验证阶段忽略迟到的确认，不让旧点击推进新阶段。
        except Exception as exc:  # 驱动器自身故障也必须让 UI 收到终态
            # UI 收到 FAILED 终态；debug 留目标名与异常，便于区分「设备拒绝」
            # 与「驱动器自身炸了」——两者对外都是失败，但归因不同
            logger.debug("指向驱动器异常（目标 %s）: %s",
                         getattr(request, "target_name", "?"), exc)
            self._publish(PointingSnapshot(
                PointingStage.FAILED, f"指向驱动器异常：{exc}",
                error="driver_exception", target_name=request.target_name))

    def _publish(self, snapshot: PointingSnapshot) -> None:
        self._emit(snapshot)


_TERMINAL = {PointingStage.ALIGNED, PointingStage.FAILED, PointingStage.ABORTED}
