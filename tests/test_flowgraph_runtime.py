# SPDX-License-Identifier: MIT
"""Deterministic tests for the thread-per-block FlowGraph scheduler.
非硬件 / NOT HARDWARE: all signals are synthetic."""
import logging
import threading
import time

import numpy as np
import pytest

_log = logging.getLogger(__name__)

from mbdsdr_ai.flowgraph_runtime import (
    FlowGraph,
    MultiplyConst,
    Scheduler,
    TpbBlock,
    TpbBuffer,
    VectorSink,
    VectorSource,
)


def test_simple_chain_source_gain_sink():
    """源 -> 增益 -> sink 跑通，sink 收到正确乘幅后的样本。"""
    src = VectorSource("src", np.array([1 + 0j, 2 + 0j, 3 + 0j, 4 + 0j], dtype=np.complex64))
    gain = MultiplyConst("gain", c=2.0 + 0j)
    sink = VectorSink("sink")

    fg = FlowGraph(buffer_capacity=64, chunk=4)
    fg.connect(src, 0, gain, 0)
    fg.connect(gain, 0, sink, 0)

    sch = Scheduler(fg)
    sch.run()
    # 等 sink 收集到 >= 16 个样本
    for _ in range(50):
        if len(sink.collected) >= 16:
            break
        time.sleep(0.02)
    sch.stop()
    sch.wait(timeout=2.0)

    assert len(sink.collected) >= 16
    # 样本应是 2*[1,2,3,4,...] = [2,4,6,8,...]
    for i in range(min(16, len(sink.collected))):
        expected = 2 * ((i % 4) + 1)
        assert np.isclose(sink.collected[i].real, expected, atol=1e-6)


def test_scheduler_waits_for_all_inputs_before_consuming_any():
    """第二个输入超时未齐时，第一个输入已读样本不得被丢弃。"""
    class RecordingSink(TpbBlock):
        def __init__(self):
            super().__init__("recorder", ninputs=2, noutputs=0)
            self.received = []
            self.work_called = threading.Event()

        def work(self, inputs, outputs):
            self.received.append([port.copy() for port in inputs])
            self.work_called.set()
            return 0

    fg = FlowGraph(chunk=4)
    sink = RecordingSink()
    fg.add_block(sink)
    first = TpbBuffer(capacity=8)
    second = TpbBuffer(capacity=8)
    assert first.write(np.arange(4, dtype=np.complex64))
    assert second.write(np.arange(10, 12, dtype=np.complex64))
    sink._in_bufs = [first, second]
    sch = Scheduler(fg)

    late = threading.Timer(0.25, lambda: second.write(
        np.arange(12, 14, dtype=np.complex64)))
    late.start()
    worker = threading.Thread(target=sch._block_thread, args=(sink,), daemon=True)
    worker.start()
    try:
        assert sink.work_called.wait(timeout=2.0), "两个输入到齐后必须执行 work"
    finally:
        sch.stop()
        worker.join(timeout=2.0)
        late.cancel()

    assert not worker.is_alive()
    assert len(sink.received) == 1
    assert sink.received[0][0].tolist() == [0j, 1 + 0j, 2 + 0j, 3 + 0j]
    assert sink.received[0][1].tolist() == [10 + 0j, 11 + 0j, 12 + 0j, 13 + 0j]


def test_output_fanout_reaches_every_sink_with_same_samples():
    """一个输出接多个下游时，每条边必须保留相同样本，不能互相抢走。"""
    class OneShotSink(VectorSink):
        def work(self, inputs, outputs):
            result = super().work(inputs, outputs)
            self._stop.set()  # 只结束本块循环，不停止共享输入
            return result

    class OneShotSource(VectorSource):
        def work(self, inputs, outputs):
            result = super().work(inputs, outputs)
            self._stop.set()
            return result

    src = OneShotSource("src", np.array([1, 2, 3, 4], dtype=np.complex64))
    first_sink = OneShotSink("first")
    second_sink = OneShotSink("second")
    fg = FlowGraph(buffer_capacity=64, chunk=4)
    fg.connect(src, 0, first_sink, 0)
    fg.connect(src, 0, second_sink, 0)
    fg.setup()
    sch = Scheduler(fg)

    sch._block_thread(src)
    sch._block_thread(first_sink)
    sch._block_thread(second_sink)

    assert first_sink.collected == [1 + 0j, 2 + 0j, 3 + 0j, 4 + 0j]
    assert second_sink.collected == [1 + 0j, 2 + 0j, 3 + 0j, 4 + 0j]


def test_forecast_shrinking_keeps_already_read_excess_for_next_work():
    """forecast 从 4 缩到 2 时，另外两个已读样本不能随本轮清空。"""
    class DynamicSink(TpbBlock):
        def __init__(self):
            super().__init__("dynamic", ninputs=2, noutputs=0)
            self.forecast_calls = 0
            self.batches = []

        def forecast(self, noutput_items):
            self.forecast_calls += 1
            if self.forecast_calls == 1:
                return [4, 4]
            if self.forecast_calls == 2:
                assert self._in_bufs[1].write(np.array([12, 13], dtype=np.complex64))
            return [2, 2]

        def work(self, inputs, outputs):
            self.batches.append(inputs[0].copy())
            if len(self.batches) == 2:
                self._stop.set()
            return 0

    fg = FlowGraph(chunk=4)
    sink = DynamicSink()
    fg.add_block(sink)
    first = TpbBuffer(capacity=8)
    second = TpbBuffer(capacity=8)
    assert first.write(np.arange(4, dtype=np.complex64))
    assert second.write(np.array([10, 11], dtype=np.complex64))
    sink._in_bufs = [first, second]
    sch = Scheduler(fg)

    worker = threading.Thread(target=lambda: sch._block_thread(sink), daemon=True)
    worker.start()
    worker.join(timeout=3.0)

    assert not worker.is_alive()
    assert [batch.tolist() for batch in sink.batches] == [[0j, 1 + 0j], [2 + 0j, 3 + 0j]]
    assert sink.nitems_read[0] == 4


def test_slow_downstream_backpressure_waits_without_fatal_timeout():
    """活跃下游超过一秒才腾空间时，上游应继续等待且不丢输出。"""
    class OneShotSource(VectorSource):
        def work(self, inputs, outputs):
            result = super().work(inputs, outputs)
            self._stop.set()
            return result

    src = OneShotSource("src", np.array([1, 2, 3, 4], dtype=np.complex64))
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=4, chunk=4)
    fg.connect(src, 0, sink, 0)
    fg.setup()
    edge = src._out_edges[0][0]
    assert edge.write(np.array([9, 9, 9, 9], dtype=np.complex64))
    sch = Scheduler(fg)
    worker = threading.Thread(target=lambda: sch._block_thread(src), daemon=True)
    delayed_read = threading.Timer(1.2, lambda: edge.read(4, timeout=1.0))
    worker.start()
    delayed_read.start()
    try:
        worker.join(timeout=4.0)
        assert not worker.is_alive(), "慢下游不应被一秒写超时误判为故障"
        assert sch._exceptions == []
        assert edge.read(4, timeout=1.0).tolist() == [1 + 0j, 2 + 0j, 3 + 0j, 4 + 0j]
    finally:
        delayed_read.cancel()
        edge.stop()
        worker.join(timeout=2.0)


def test_wait_timeout_reports_still_running_blocks():
    """join 超时后仍有 block 存活时，wait 不得静默返回。"""
    class SlowBlock(TpbBlock):
        def __init__(self):
            super().__init__("slow", ninputs=0, noutputs=0)
            self.entered = threading.Event()
            self.release = threading.Event()

        def work(self, inputs, outputs):
            self.entered.set()
            self.release.wait(timeout=5.0)
            return 0

    block = SlowBlock()
    fg = FlowGraph()
    fg.add_block(block)
    sch = Scheduler(fg)
    sch.run()
    assert block.entered.wait(timeout=1.0)
    try:
        with pytest.raises(TimeoutError, match=r"did not stop:.*slow"):
            sch.wait(timeout=0.05)
    finally:
        block.release.set()
        sch.stop()
        sch.wait(timeout=2.0)


def test_normal_eof_flushes_short_tail_through_scheduler():
    """上游正常结束时，不足一个 forecast 批次的尾段必须交付 sink。"""
    class FiniteSource(TpbBlock):
        def __init__(self):
            super().__init__("finite", ninputs=0, noutputs=1)

        def work(self, inputs, outputs):
            outputs[0][:2] = np.array([1, 2], dtype=np.complex64)
            self._stop.set()
            return 2

    src = FiniteSource()
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        sch.wait(timeout=2.0)

    assert sink.collected == [1 + 0j, 2 + 0j]
    assert sink.nitems_read[0] == 2


def test_uneven_multiinput_fanout_does_not_deadlock():
    """同一源接两个输入且 forecast 不等时，不得先耗尽一条边再等另一条。"""
    class Merge(TpbBlock):
        def __init__(self):
            super().__init__("merge", ninputs=2, noutputs=0)
            self.called = threading.Event()

        def forecast(self, noutput_items):
            return [4, 8]

        def work(self, inputs, outputs):
            assert [len(x) for x in inputs] == [4, 8]
            self.called.set()
            self._stop.set()
            return 0

    src = VectorSource("src", np.arange(8, dtype=np.complex64), repeat=False)
    merge = Merge()
    fg = FlowGraph(buffer_capacity=8, chunk=8)
    fg.connect(src, 0, merge, 0)
    fg.connect(src, 0, merge, 1)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        sch.wait(timeout=2.0)

    assert merge.called.is_set()


def test_uneven_multiinput_fanout_repeats_without_premature_stall():
    """4/8 需求的积压总量为 32；给足容量后两条边都必须完整推进。"""
    class Merge(TpbBlock):
        def __init__(self):
            super().__init__("merge", ninputs=2, noutputs=0)
            self.batches = []

        def forecast(self, noutput_items):
            return [4, 8]

        def work(self, inputs, outputs):
            self.batches.append([port.copy() for port in inputs])
            if len(self.batches) == 8:
                self._stop.set()
            return 0

    src = VectorSource("src", np.arange(8, dtype=np.complex64))
    merge = Merge()
    fg = FlowGraph(buffer_capacity=32, chunk=8)
    fg.connect(src, 0, merge, 0)
    fg.connect(src, 0, merge, 1)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=3.0)
    finally:
        sch.stop()
        sch.wait(timeout=2.0)

    assert len(merge.batches) == 8
    assert all(len(batch[0]) == 4 and len(batch[1]) == 8 for batch in merge.batches)
    assert sum(len(batch[0]) for batch in merge.batches) == 32
    assert sum(len(batch[1]) for batch in merge.batches) == 64


def test_source_stops_when_last_downstream_edge_is_closed():
    """唯一 sink 正常退出后，源不得在空边列表上无限 work 和计数。"""
    class OneShotSink(VectorSink):
        def work(self, inputs, outputs):
            result = super().work(inputs, outputs)
            self._stop.set()
            return result

    src = VectorSource("src", np.arange(4, dtype=np.complex64))
    sink = OneShotSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        sch.wait(timeout=2.0)

    assert len(sink.collected) >= 4


def test_nonrepeating_vector_source_ends_without_zero_padding():
    """repeat=False 的有限源只能发送已有样本，不得补零后继续无限运行。"""
    src = VectorSource("finite", np.array([1, 2], dtype=np.complex64), repeat=False)
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except Exception as exc:
            _log.debug("清理期等待调度器退出超时，继续断言: %s", exc)

    assert sink.collected == [1 + 0j, 2 + 0j]
    assert src.nitems_written[0] == 2


def test_eof_short_tail_passes_through_intermediate_block():
    """有限源的 2 样本尾段经过 1:1 中间块时，输出不能仍按 chunk 分配。"""
    class FiniteSource(TpbBlock):
        def __init__(self):
            super().__init__("finite", ninputs=0, noutputs=1)

        def work(self, inputs, outputs):
            outputs[0][:2] = np.array([1, 2], dtype=np.complex64)
            self._stop.set()
            return 2

    src = FiniteSource()
    mid = MultiplyConst("mid", 2 + 0j)
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, mid, 0)
    fg.connect(mid, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except Exception as exc:
            _log.debug("清理期等待调度器退出超时，继续断言: %s", exc)

    assert sink.collected == [2 + 0j, 4 + 0j]


def test_eof_empty_input_does_not_discard_other_tail():
    """一个输入为空 EOF 时，另一端口已读出的 2 样本尾段仍必须交给 work。"""
    class FiniteSource(TpbBlock):
        def __init__(self, name, values):
            super().__init__(name, ninputs=0, noutputs=1)
            self.values = np.asarray(values, dtype=np.complex64)
            self.done = False

        def work(self, inputs, outputs):
            if self.done:
                return 0
            self.done = True
            self._stop.set()
            outputs[0][:len(self.values)] = self.values
            return len(self.values)

    class Merge(TpbBlock):
        def __init__(self):
            super().__init__("merge", ninputs=2, noutputs=0)
            self.batches = []

        def work(self, inputs, outputs):
            self.batches.append([port.copy() for port in inputs])
            return 0

    first = FiniteSource("first", [1, 2])
    empty = FiniteSource("empty", [])
    merge = Merge()
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(first, 0, merge, 0)
    fg.connect(empty, 0, merge, 1)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except Exception as exc:
            _log.debug("清理期等待调度器退出超时，继续断言: %s", exc)

    assert len(merge.batches) == 1
    assert [len(x) for x in merge.batches[0]] == [2, 0]
    assert merge.batches[0][0].tolist() == [1 + 0j, 2 + 0j]


def test_source_exception_aborts_waiting_graph_and_is_reported():
    """一个源异常后，等待其他输入的块必须被唤醒，wait 报告原始异常。"""
    class FailingSource(TpbBlock):
        def __init__(self):
            super().__init__("bad", ninputs=0, noutputs=1)

        def work(self, inputs, outputs):
            raise RuntimeError("source failed")

    class QuietSource(TpbBlock):
        def __init__(self):
            super().__init__("quiet", ninputs=0, noutputs=1)

        def work(self, inputs, outputs):
            return 0

    class Merge(TpbBlock):
        def __init__(self):
            super().__init__("merge", ninputs=2, noutputs=0)

    bad = FailingSource()
    quiet = QuietSource()
    merge = Merge()
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(bad, 0, merge, 0)
    fg.connect(quiet, 0, merge, 1)
    sch = Scheduler(fg)
    sch.run()
    try:
        with pytest.raises(RuntimeError, match="source failed"):
            sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except RuntimeError:
            pass


def test_closed_downstream_ends_waiting_intermediate_and_source():
    """唯一 sink 退出后，正在等输入的中间块与源都不能继续空转。"""
    class IdleSource(TpbBlock):
        def __init__(self):
            super().__init__("idle", ninputs=0, noutputs=1)
            self.sent = False

        def work(self, inputs, outputs):
            if self.sent:
                return 0
            self.sent = True
            outputs[0][:4] = np.arange(4, dtype=np.complex64)
            return 4

    class OneShotSink(VectorSink):
        def work(self, inputs, outputs):
            result = super().work(inputs, outputs)
            self._stop.set()
            return result

    src = IdleSource()
    mid = MultiplyConst("mid")
    sink = OneShotSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, mid, 0)
    fg.connect(mid, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except Exception as exc:
            _log.debug("清理期等待调度器退出超时，继续断言: %s", exc)

    assert sink.collected == [0j, 1 + 0j, 2 + 0j, 3 + 0j]


def test_interpolation_output_capacity_is_not_derived_from_input_forecast():
    """2 倍插值需要 2 个输入、产生 4 个输出；不能把输出槽位缩成 2。"""
    class Interpolate2(TpbBlock):
        def __init__(self):
            super().__init__("interp", ninputs=1, noutputs=1)

        def forecast(self, noutput_items):
            return [noutput_items // 2]

        def work(self, inputs, outputs):
            assert len(outputs[0]) >= 2 * len(inputs[0])
            for i, value in enumerate(inputs[0]):
                outputs[0][2 * i] = value
                outputs[0][2 * i + 1] = value
            return 2 * len(inputs[0])

    src = VectorSource("finite", np.arange(8, dtype=np.complex64), repeat=False)
    interp = Interpolate2()
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=32, chunk=4)
    fg.connect(src, 0, interp, 0)
    fg.connect(interp, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    try:
        sch.wait(timeout=2.0)
    finally:
        sch.stop()
        try:
            sch.wait(timeout=2.0)
        except Exception as exc:
            _log.debug("清理期等待调度器退出超时，继续断言: %s", exc)

    assert sink.collected == [float(i // 2) for i in range(16)]


def test_empty_repeating_vector_source_can_stop():
    """空向量 repeat=True 不得在 work 内零产出无限自旋，stop 必须生效。"""
    src = VectorSource("empty", np.array([], dtype=np.complex64), repeat=True)
    sink = VectorSink("sink")
    fg = FlowGraph(buffer_capacity=8, chunk=4)
    fg.connect(src, 0, sink, 0)
    sch = Scheduler(fg)
    sch.run()
    time.sleep(0.05)
    sch.stop()

    sch.wait(timeout=2.0)
    assert sink.collected == []


def test_cycle_detected():
    """有环的图必须抛 RuntimeError。"""
    a = MultiplyConst("a", 1.0)
    b = MultiplyConst("b", 1.0)
    fg = FlowGraph()
    fg.connect(a, 0, b, 0)
    fg.connect(b, 0, a, 0)  # 环
    with pytest.raises(RuntimeError):
        fg.validate()


def test_multiple_edges_to_same_input_are_rejected():
    """同一输入端口只能有一个生产者；静默覆盖会让另一条链的数据消失。"""
    first = VectorSource("first", np.array([1], dtype=np.complex64))
    second = VectorSource("second", np.array([2], dtype=np.complex64))
    sink = VectorSink("sink")
    fg = FlowGraph()
    fg.connect(first, 0, sink, 0)
    fg.connect(second, 0, sink, 0)

    with pytest.raises(ValueError, match="input port 0.*already connected"):
        fg.validate()


@pytest.mark.parametrize("src_port,dst_port", [(1, 0), (0, 1)])
def test_invalid_edge_ports_are_rejected_before_setup(src_port, dst_port):
    """越界端口必须给出图配置错误，而不是在分配缓冲时抛 IndexError。"""
    src = VectorSource("src", np.array([1], dtype=np.complex64))
    sink = VectorSink("sink")
    fg = FlowGraph()
    fg.connect(src, src_port, sink, dst_port)

    with pytest.raises(ValueError, match="port"):
        fg.validate()


def test_unconnected_port_detected():
    """输出端口未连接必须抛 ValueError。"""
    src = VectorSource("src", np.array([1 + 0j]))
    fg = FlowGraph()
    fg.add_block(src)  # src 有 1 个输出但没接
    with pytest.raises(ValueError):
        fg.validate()


def test_partition_independent_chains():
    """两条独立 source->sink 链应被 partition 成两组。"""
    s1 = VectorSource("s1", np.array([1 + 0j]))
    k1 = MultiplyConst("k1", 1.0)
    sk1 = VectorSink("sk1")
    s2 = VectorSource("s2", np.array([2 + 0j]))
    k2 = MultiplyConst("k2", 1.0)
    sk2 = VectorSink("sk2")

    fg = FlowGraph()
    fg.connect(s1, 0, k1, 0)
    fg.connect(k1, 0, sk1, 0)
    fg.connect(s2, 0, k2, 0)
    fg.connect(k2, 0, sk2, 0)

    groups = fg.partition()
    assert len(groups) == 2


def test_backpressure_blocks_when_sink_slow():
    """sink 慢读时，上游 write 阻塞（不丢数据）。"""
    buf = TpbBuffer(capacity=8, dtype=np.complex64)
    # 写 8 个填满
    data = np.ones(8, dtype=np.complex64)
    assert buf.write(data, timeout=1.0) is True
    # 再写 1 个应该阻塞（超时返回 False）
    assert buf.write(np.ones(1, dtype=np.complex64), timeout=0.3) is False
    # 读走 4 个后再写应成功
    got = buf.read(4, timeout=1.0)
    assert got is not None and len(got) == 4
    assert buf.write(np.ones(1, dtype=np.complex64), timeout=1.0) is True


def test_read_timeout_returns_partial_data_instead_of_eof():
    """等待超时不是停止：已有部分样本必须返回，不能伪装成 EOF。"""
    buf = TpbBuffer(capacity=8)
    assert buf.write(np.arange(2, dtype=np.complex64)) is True

    got = buf.read(4, timeout=0.01)

    assert got is not None, "超时不得与 stop/EOF 混用"
    assert got.tolist() == [0j, 1 + 0j]


def test_stop_wakes_blocked_reader():
    """stop() 应唤醒阻塞在 read() 上的线程。"""
    buf = TpbBuffer(capacity=8)

    def _reader():
        # 满容量是合法但暂无足够数据的请求；超过容量由独立用例拒绝。
        buf.read(8, timeout=5.0)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    time.sleep(0.2)
    buf.stop()
    t.join(timeout=2.0)
    assert not t.is_alive()


def test_stop_before_read_does_not_wait_again():
    """停止先于 read 到达时，不足量的读者也不能再次进入无限等待。"""
    buf = TpbBuffer(capacity=8)
    buf.stop()
    result = []

    t = threading.Thread(target=lambda: result.append(buf.read(1)), daemon=True)
    t.start()
    t.join(timeout=1.0)

    assert not t.is_alive(), "已停止缓冲区上的 read() 不得永久阻塞"
    assert result == [None]


def test_stop_with_partial_buffer_returns_tail_then_eof():
    """停止时已有的不足量尾段允许读走；随后读取必须立即结束。"""
    buf = TpbBuffer(capacity=8)
    assert buf.write(np.arange(3, dtype=np.complex64)) is True
    buf.stop()
    result = []

    t = threading.Thread(target=lambda: result.append(buf.read(4)), daemon=True)
    t.start()
    t.join(timeout=1.0)

    assert not t.is_alive(), "停止后不足量的尾段不能让读者再次等待"
    assert result and result[0] is not None
    assert result[0].tolist() == [0j, 1 + 0j, 2 + 0j]
    assert buf.read(4) is None


def test_rejects_write_after_stop_even_when_space_is_available():
    """stop 后不得再接受新数据，即使缓冲区仍有空位。"""
    buf = TpbBuffer(capacity=8)
    buf.stop()

    assert buf.write(np.ones(1, dtype=np.complex64)) is False
    assert buf.available() == 0


@pytest.mark.parametrize("operation", ["read", "write"])
def test_request_larger_than_capacity_is_rejected(operation):
    """超过容量的单次请求永远无法满足，必须立即报告参数错误。"""
    buf = TpbBuffer(capacity=4)
    with pytest.raises(ValueError, match="capacity"):
        if operation == "read":
            buf.read(5, timeout=0.01)
        else:
            buf.write(np.ones(5, dtype=np.complex64), timeout=0.01)


def test_stop_before_full_write_does_not_wait_again():
    """停止先于写者到达且空间不足时，write 必须立即失败而非再次等待。"""
    buf = TpbBuffer(capacity=4)
    assert buf.write(np.ones(4, dtype=np.complex64)) is True
    buf.stop()
    result = []

    t = threading.Thread(
        target=lambda: result.append(buf.write(np.ones(1, dtype=np.complex64))),
        daemon=True,
    )
    t.start()
    t.join(timeout=1.0)

    assert not t.is_alive(), "已停止且无空间的 write() 不得永久阻塞"
    assert result == [False]
