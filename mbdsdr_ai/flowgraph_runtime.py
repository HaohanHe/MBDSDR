# SPDX-License-Identifier: MIT
"""
A thread-per-block streaming flow-graph runtime.

This runtime executes a graph of signal-processing blocks with one OS thread per
block.  Blocks exchange samples through bounded ring buffers that apply
back-pressure: a writer blocks when the buffer is full, a reader blocks when it
is empty, and a ``stop()`` wakes everyone up so threads can exit cleanly.

Components:
  * :class:`TpbBuffer`   condition-variable bounded ring buffer (blocking I/O)
  * :class:`TpbBlock`    processing unit with ``forecast``/``work`` hooks
  * :class:`FlowGraph`   wiring, cycle/unconnected-port validation, and
                         Kahn topological ordering; independent sub-graphs can
                         be grouped with :meth:`FlowGraph.partition`
  * :class:`Scheduler`   launches one thread per block and drives the
                         forecast -> read input -> work -> write output loop

The runtime is written from scratch in Python (NumPy + ``threading``); blocks
are plain Python objects.  It does not rely on any external project's code.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Thread-safe blocking ring buffer
# ---------------------------------------------------------------------------
class TpbBuffer:
    """Bounded ring buffer that blocks on a full write / empty read.

    One writer (an upstream block thread) and one or more readers (downstream
    block threads).  Unlike a non-blocking queue, a full write waits on a
    ``not_full`` condition and an empty read waits on ``not_empty``; ``stop()``
    broadcasts both so all waiters can leave.
    """

    def __init__(self, capacity: int = 4096, dtype=np.complex64):
        if capacity < 2:
            raise ValueError("capacity must be >= 2")
        self.capacity = capacity
        self.data = np.zeros(capacity, dtype=dtype)
        self._w = 0            # ring write index
        self._r = 0            # ring read index
        self._count = 0        # number of samples currently buffered
        self._lock = threading.Lock()
        self._not_full = threading.Condition(self._lock)
        self._not_empty = threading.Condition(self._lock)
        self._stopped = False
        self._eof = False

    def write(self, items: np.ndarray, timeout: Optional[float] = None) -> bool:
        """Append ``items``; block while the buffer is full.

        Returns ``False`` if woken by ``stop()`` rather than completing the
        write.
        """
        n = len(items)
        deadline = None if timeout is None else time.time() + timeout
        with self._lock:
            if self._stopped or self._eof:
                return False
            if n > self.capacity:
                raise ValueError(
                    f"write size {n} exceeds buffer capacity {self.capacity}"
                )
            if n == 0:
                return True
            while self._count + n > self.capacity:
                if self._stopped:
                    return False
                remaining = None
                if deadline is not None:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        return False
                if not self._not_full.wait(timeout=remaining):
                    return False
                if self._stopped:
                    return False
            end = self._w + n
            if end <= self.capacity:
                self.data[self._w:end] = items
            else:
                first = self.capacity - self._w
                self.data[self._w:] = items[:first]
                self.data[: n - first] = items[first:]
            self._w = (self._w + n) % self.capacity
            self._count += n
            self._not_empty.notify_all()
            return True

    def read(self, n: int, timeout: Optional[float] = None) -> Optional[np.ndarray]:
        """Read up to ``n`` samples; block until they are available.

        Returns ``None`` if woken by ``stop()``.
        """
        if n <= 0:
            return np.empty(0, dtype=self.data.dtype)
        if n > self.capacity:
            raise ValueError(
                f"read size {n} exceeds buffer capacity {self.capacity}"
            )
        deadline = None if timeout is None else time.time() + timeout
        with self._lock:
            while self._count < n:
                if self._stopped or self._eof:
                    if self._count == 0:
                        return None
                    # 停止/EOF 只结束等待，不丢弃已经接收的尾段。
                    break
                remaining = None
                if deadline is not None:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        # Time out: return whatever is buffered.
                        if self._count == 0:
                            return None if self._stopped else np.empty(0, dtype=self.data.dtype)
                        break
                if not self._not_empty.wait(timeout=remaining):
                    if self._count == 0:
                        return None if self._stopped else np.empty(
                            0, dtype=self.data.dtype)
                    break
                if self._stopped and self._count == 0:
                    return None
            take = min(n, self._count)
            out = np.empty(take, dtype=self.data.dtype)
            end = self._r + take
            if end <= self.capacity:
                out[:] = self.data[self._r:end]
            else:
                first = self.capacity - self._r
                out[:first] = self.data[self._r:]
                out[first:] = self.data[: take - first]
            self._r = (self._r + take) % self.capacity
            self._count -= take
            self._not_full.notify_all()
            if take == 0 and (self._stopped or self._eof):
                return None
            return out

    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    @property
    def eof(self) -> bool:
        with self._lock:
            return self._eof

    def finish(self) -> None:
        """Mark normal upstream EOF without cancelling buffered tail data."""
        with self._lock:
            self._eof = True
            self._not_full.notify_all()
            self._not_empty.notify_all()
            self._stopped = True
            self._not_full.notify_all()
            self._not_empty.notify_all()

    def available(self) -> int:
        with self._lock:
            return self._count

    def space(self) -> int:
        with self._lock:
            return self.capacity - self._count

    def stop(self) -> None:
        """Wake every waiter so its loop can exit."""
        with self._lock:
            self._stopped = True
            self._not_full.notify_all()
            self._not_empty.notify_all()


# ---------------------------------------------------------------------------
# Block base class
# ---------------------------------------------------------------------------
class TpbBlock:
    """Base class for a processing block; subclasses override :meth:`work`.

    Per-thread lifecycle (driven by :class:`Scheduler`):
      1. ``forecast(nout)`` reports required input per port;
      2. read enough samples from each input buffer;
      3. run ``work(inputs, outputs)``;
      4. write the produced samples into each output buffer (blocking on space).
    """

    def __init__(self, name: str, ninputs: int = 1, noutputs: int = 1):
        self.name = name
        self.ninputs = ninputs
        self.noutputs = noutputs
        # Runtime wiring (filled by FlowGraph.setup). Each graph edge owns an
        # input buffer; an output port may fan out to multiple edge buffers.
        self._in_bufs: List[Optional[TpbBuffer]] = [None] * ninputs
        self._out_bufs: List[Optional[TpbBuffer]] = [None] * noutputs
        self._out_edges: List[List[TpbBuffer]] = [[] for _ in range(noutputs)]
        # Statistics.
        self.nitems_read = [0] * ninputs
        self.nitems_written = [0] * noutputs
        self._stop = threading.Event()

    # -- subclass hooks ------------------------------------------------------
    def forecast(self, noutput_items: int) -> List[int]:
        """Samples needed on each input port to emit ``noutput_items``."""
        return [noutput_items] * self.ninputs

    def work(self, inputs: List[np.ndarray], outputs: List[np.ndarray]) -> int:
        """Process data; ``outputs`` are pre-allocated. Return samples produced."""
        raise NotImplementedError

    def stop(self) -> None:
        self._stop.set()
        for b in self._in_bufs:
            if b is not None:
                b.stop()

    def finish_outputs(self) -> None:
        for edges in self._out_edges:
            for b in edges:
                b.finish()


# ---------------------------------------------------------------------------
# Built-in reference blocks (deterministic)
# ---------------------------------------------------------------------------
class VectorSource(TpbBlock):
    """A source (ninputs=0) that emits a fixed vector, repeating it."""

    def __init__(self, name: str, vector: np.ndarray, repeat: bool = True):
        super().__init__(name, ninputs=0, noutputs=1)
        self._vec = np.asarray(vector, dtype=np.complex64)
        self._pos = 0
        self.repeat = repeat

    def work(self, inputs, outputs):
        n = len(outputs[0])
        out = outputs[0]
        if len(self._vec) == 0 or (not self.repeat and self._pos >= len(self._vec)):
            self._stop.set()
            return 0
        written = 0
        while written < n:
            if self._pos >= len(self._vec):
                if not self.repeat:
                    self._stop.set()
                    break
                self._pos = 0
            chunk = min(n - written, len(self._vec) - self._pos)
            out[written:written + chunk] = self._vec[self._pos:self._pos + chunk]
            written += chunk
            self._pos += chunk
        return written


class VectorSink(TpbBlock):
    """A sink (noutputs=0) that collects samples into a list."""

    def __init__(self, name: str):
        super().__init__(name, ninputs=1, noutputs=0)
        self.collected: List[complex] = []

    def work(self, inputs, outputs):
        self.collected.extend(inputs[0].tolist())
        return 0


class MultiplyConst(TpbBlock):
    """y = c * x (1:1)."""

    def __init__(self, name: str, c: complex = 1.0 + 0j):
        super().__init__(name, ninputs=1, noutputs=1)
        self.c = complex(c)

    def work(self, inputs, outputs):
        n = len(inputs[0])
        outputs[0][:n] = self.c * inputs[0]
        return n


# ---------------------------------------------------------------------------
# Flow graph: wiring / validation / ordering
# ---------------------------------------------------------------------------
class FlowGraph:
    """A graph of connected blocks."""

    def __init__(self, buffer_capacity: int = 4096, chunk: int = 1024):
        self.buffer_capacity = buffer_capacity
        self.chunk = chunk
        self.blocks: List[TpbBlock] = []
        # edges: (src_block, src_port, dst_block, dst_port)
        self.edges: List[Tuple[TpbBlock, int, TpbBlock, int]] = []

    # -- wiring --------------------------------------------------------------
    def add_block(self, blk: TpbBlock) -> None:
        if blk not in self.blocks:
            self.blocks.append(blk)

    def connect(self, src: TpbBlock, src_port: int, dst: TpbBlock, dst_port: int) -> None:
        if src not in self.blocks:
            self.add_block(src)
        if dst not in self.blocks:
            self.add_block(dst)
        self.edges.append((src, src_port, dst, dst_port))

    # -- validation ----------------------------------------------------------
    def validate(self) -> None:
        """Detect cycles and unconnected ports."""
        if not self.blocks:
            return
        # Three-colour DFS cycle detection.
        WHITE, GREY, BLACK = 0, 1, 2
        color = {b: WHITE for b in self.blocks}
        adj: Dict[TpbBlock, List[TpbBlock]] = {b: [] for b in self.blocks}
        indeg: Dict[TpbBlock, int] = {b: 0 for b in self.blocks}
        for src, _, dst, _ in self.edges:
            adj[src].append(dst)
            indeg[dst] += 1

        def dfs(b: TpbBlock) -> None:
            color[b] = GREY
            for nxt in adj[b]:
                if color[nxt] == GREY:
                    raise RuntimeError(
                        f"flow graph has loops! (edge {b.name} -> {nxt.name})"
                    )
                if color[nxt] == WHITE:
                    dfs(nxt)
            color[b] = BLACK

        for b in self.blocks:
            if color[b] == WHITE:
                dfs(b)

        # Unconnected and multiply-driven input port check.
        connected_in = set()
        connected_out = {(src, src_port) for src, src_port, _, _ in self.edges}
        for src, src_port, dst, dst_port in self.edges:
            if not 0 <= src_port < src.noutputs:
                raise ValueError(f"block {src.name} output port {src_port} is out of range")
            if not 0 <= dst_port < dst.ninputs:
                raise ValueError(f"block {dst.name} input port {dst_port} is out of range")
            if (dst, dst_port) in connected_in:
                raise ValueError(
                    f"block {dst.name} input port {dst_port} is already connected"
                )
            connected_in.add((dst, dst_port))
        for b in self.blocks:
            for p in range(b.ninputs):
                if (b, p) not in connected_in and b.ninputs > 0:
                    raise ValueError(
                        f"block {b.name} input port {p} is not connected"
                    )
            for p in range(b.noutputs):
                if (b, p) not in connected_out and b.noutputs > 0:
                    raise ValueError(
                        f"block {b.name} output port {p} is not connected"
                    )

    # -- topological order ---------------------------------------------------
    def topological_sort(self) -> List[TpbBlock]:
        indeg: Dict[TpbBlock, int] = {b: 0 for b in self.blocks}
        adj: Dict[TpbBlock, List[TpbBlock]] = {b: [] for b in self.blocks}
        for src, _, dst, _ in self.edges:
            adj[src].append(dst)
            indeg[dst] += 1
        queue = [b for b in self.blocks if indeg[b] == 0]
        order: List[TpbBlock] = []
        while queue:
            b = queue.pop(0)
            order.append(b)
            for nxt in adj[b]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(self.blocks):
            raise RuntimeError("flow graph has loops!")
        return order

    # -- split into independent connected components -------------------------
    def partition(self) -> List[List[TpbBlock]]:
        """Group blocks into connected components (independent source->sink chains).

        Independent components may run in separate thread groups.
        """
        parent = {b: b for b in self.blocks}

        def find(x: TpbBlock) -> TpbBlock:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: TpbBlock, b: TpbBlock) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for src, _, dst, _ in self.edges:
            union(src, dst)
        groups: Dict[TpbBlock, List[TpbBlock]] = {}
        for b in self.blocks:
            root = find(b)
            groups.setdefault(root, []).append(b)
        return list(groups.values())

    # -- assembly: allocate buffers and wire ports ---------------------------
    def setup(self) -> None:
        self.validate()
        for b in self.blocks:
            b._in_bufs = [None] * b.ninputs
            b._out_bufs = [None] * b.noutputs
            b._out_edges = [[] for _ in range(b.noutputs)]
        # Every directed edge owns a ring buffer. Fan-out therefore copies the
        # upstream output into each edge instead of letting consumers steal
        # samples from a shared read pointer.
        for src, src_port, dst, dst_port in self.edges:
            edge = TpbBuffer(capacity=self.buffer_capacity)
            src._out_edges[src_port].append(edge)
            dst._in_bufs[dst_port] = edge
        for b in self.blocks:
            for p, edges in enumerate(b._out_edges):
                # Compatibility alias for callers that only inspect one edge.
                b._out_bufs[p] = edges[0] if edges else None


# ---------------------------------------------------------------------------
# Scheduler: one thread per block
# ---------------------------------------------------------------------------
class Scheduler:
    """Runs the graph with one thread per block.

    Each block thread loops: forecast -> wait for input -> work -> write output,
    until stopped.
    """

    def __init__(self, fg: FlowGraph):
        self.fg = fg
        self._threads: List[threading.Thread] = []
        self._stop_evt = threading.Event()
        self._failed_evt = threading.Event()
        self._exceptions: List[BaseException] = []

    def _block_thread(self, blk: TpbBlock) -> None:
        """Main loop of one block thread."""
        pending: List[List[np.ndarray]] = [[] for _ in range(blk.ninputs)]
        normal_exit = False

        def discard_pending_inputs() -> None:
            # 已 read() 的样本已离开环形缓冲；停止/异常退出时必须显式丢弃，
            # 不能让下一轮或另一个 block 误用。正常凑齐输入时不会走到这里。
            for chunks in pending:
                chunks.clear()

        try:
            while not self._stop_evt.is_set() and not blk._stop.is_set():
                for edges in blk._out_edges:
                    edges[:] = [edge for edge in edges if not (edge.stopped or edge.eof)]
                if blk.noutputs > 0 and not any(
                    blk._out_edges[p] for p in range(blk.noutputs)
                ):
                    normal_exit = True
                    return
                # 1) read required input (sources need no input). Partial reads
                # belong to this block and must be retained until every port has
                # enough data; reading port 1 must not discard port 0's samples.
                if blk.ninputs > 0:
                    nout = self.fg.chunk
                    req = blk.forecast(nout)
                    if len(req) != blk.ninputs or any(n < 0 for n in req):
                        raise ValueError(
                            f"block {blk.name} forecast must return one nonnegative "
                            "requirement per input port"
                        )
                    ready = []
                    eof = []
                    for i, ibuf in enumerate(blk._in_bufs):
                        assert ibuf is not None
                        buffered = sum(len(chunk) for chunk in pending[i])
                        if buffered < req[i]:
                            # Poll every port's available tail without consuming
                            # an entire early port before later ports are ready.
                            data = ibuf.read(req[i] - buffered, timeout=0)
                            if data is not None and len(data):
                                pending[i].append(data)
                                buffered += len(data)
                        ready.append(buffered >= req[i])
                        eof.append(ibuf.eof or ibuf.stopped)
                    if not all(ready):
                        if self._failed_evt.is_set():
                            return
                        for edges in blk._out_edges:
                            edges[:] = [
                                edge for edge in edges
                                if not (edge.stopped or edge.eof)
                            ]
                        if blk.noutputs > 0 and not any(
                            blk._out_edges[p] for p in range(blk.noutputs)
                        ):
                            normal_exit = True
                            return
                        if any(eof):
                            if self._stop_evt.is_set() or blk._stop.is_set():
                                return
                            # An active port may still receive enough data for
                            # its final batch. Wait unless every port is either
                            # ready or at EOF, then deliver available tails;
                            # blocks may legitimately see different final lengths.
                            if not all(eof[j] or ready[j] for j in range(blk.ninputs)):
                                time.sleep(0.001)
                                continue
                            req = [
                                min(req[j], sum(len(c) for c in pending[j]))
                                for j in range(blk.ninputs)
                            ]
                        else:
                            time.sleep(0.001)
                            continue
                    if all(req[i] == 0 for i in range(blk.ninputs)):
                        normal_exit = True
                        return
                    inputs = []
                    combined_inputs = []
                    for i, ibuf in enumerate(blk._in_bufs):
                        combined = np.concatenate(pending[i]) if pending[i] else np.empty(
                            0, dtype=ibuf.data.dtype)
                        combined_inputs.append(combined)
                        inputs.append(combined[:req[i]].copy())
                    for i, combined in enumerate(combined_inputs):
                        pending[i] = (
                            [combined[req[i]:].copy()]
                            if len(combined) > req[i] else []
                        )
                else:
                    nout = self.fg.chunk
                    req = []
                    inputs = []

                # 2) pre-allocate the configured output chunk. Input forecast
                # says nothing about interpolation ratio; 1:1 blocks return a
                # shorter nproduced on EOF instead of requiring shorter arrays.
                outputs = [
                    np.empty(nout, dtype=np.complex64) for _ in range(blk.noutputs)
                ]

                # 3) run the block
                nproduced = blk.work(inputs, outputs)
                if nproduced < 0:
                    nproduced = 0

                # 4) deliver the same output to every fan-out edge. A full
                # edge must not block writes to the other edges: poll their
                # available space round-robin and retain each offset until
                # that edge accepts the complete output.
                for p in range(blk.noutputs):
                    out_data = outputs[p][:nproduced]
                    pending_writes: Dict[TpbBuffer, int] = {
                        edge: 0 for edge in blk._out_edges[p]
                    }
                    while pending_writes and not self._stop_evt.is_set():
                        progressed = False
                        for edge, offset in list(pending_writes.items()):
                            if edge.stopped or edge.eof:
                                pending_writes.pop(edge, None)
                                blk._out_edges[p].remove(edge)
                                progressed = True
                                continue
                            remaining = len(out_data) - offset
                            if remaining <= 0:
                                pending_writes.pop(edge, None)
                                continue
                            n = min(remaining, edge.space())
                            if n <= 0:
                                continue
                            if edge.write(out_data[offset:offset + n], timeout=0):
                                offset += n
                                progressed = True
                                if offset >= len(out_data):
                                    pending_writes.pop(edge, None)
                                else:
                                    pending_writes[edge] = offset
                        if pending_writes and not progressed:
                            time.sleep(0.001)
                    if self._stop_evt.is_set():
                        return
                    blk.nitems_written[p] += nproduced

                # 5) read() already consumed samples from the ring. Inputs
                # handed to work are exactly req[i]; excess remains pending.
                for i, n in enumerate(req):
                    blk.nitems_read[i] += n
        except Exception as e:
            self._exceptions.append(e)
            self._failed_evt.set()
            self.stop()
            logger.exception("block %s thread exception", blk.name)
        else:
            if not self._stop_evt.is_set():
                normal_exit = True
        finally:
            discard_pending_inputs()
            for ibuf in blk._in_bufs:
                if ibuf is not None:
                    ibuf.stop()
            for edges in blk._out_edges:
                for obuf in edges:
                    if normal_exit:
                        obuf.finish()
                    else:
                        obuf.stop()

    def run(self) -> None:
        """Launch all block threads (non-blocking)."""
        self.fg.setup()
        self._threads = []
        for blk in self.fg.blocks:
            t = threading.Thread(
                target=self._block_thread, args=(blk,),
                name=f"tpb:{blk.name}", daemon=True,
            )
            self._threads.append(t)
            t.start()

    def stop(self) -> None:
        """Request that all blocks stop."""
        self._stop_evt.set()
        for blk in self.fg.blocks:
            blk.stop()

    def wait(self, timeout: Optional[float] = None) -> None:
        """Wait for all block threads; raise if shutdown or work failed.

        A join timeout is not proof that the graph stopped. If per-thread
        timeouts are used, the budget applies to the whole wait rather than
        restarting the full timeout for every block.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        for t in self._threads:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            t.join(timeout=remaining)
        running = [t.name for t in self._threads if t.is_alive()]
        if self._exceptions:
            if running:
                logger.error("graph failed; threads still running: %s", ", ".join(running))
            raise self._exceptions[0]
        if running:
            raise TimeoutError(f"block threads did not stop: {', '.join(running)}")
