# SPDX-License-Identifier: MIT
"""FFT worker 失败必须可见，且不能再发布“已算好”的假帧。"""
from __future__ import annotations

import logging
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (_ROOT, os.path.join(_ROOT, "desktop")):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


class _FakeStream:
    def __init__(self, blocks=3):
        self.blocks = blocks
        self.reads = 0
        self.flushes = 0

    def read(self):
        if self.reads >= self.blocks:
            return None, -1
        self.reads += 1
        buf = np.zeros(64, dtype=np.complex64)
        return buf, len(buf)

    def flush(self):
        self.flushes += 1

    def stop_reader(self):
        pass


class _FakeGen:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    def push_iq(self, iq, center, sr):
        self.calls += 1
        if self.error is not None:
            raise self.error


def _worker(*, gen=None, center_getter=None):
    from receive_pipeline import FftWorker
    stream = _FakeStream()
    worker = FftWorker(
        stream, gen or _FakeGen(), 2.4e6,
        center_getter or (lambda: 100e6))
    return worker, stream


def test_fft_error_reports_and_stops_without_frame(qapp, caplog):
    from receive_pipeline import FftWorker

    caplog.set_level(logging.ERROR, logger="receive_pipeline")
    gen = _FakeGen(ValueError("FFT 输入非法"))
    worker, stream = _worker(gen=gen)
    failures, frames = [], []
    worker.frame_failed.connect(failures.append)
    worker.frame_ready.connect(lambda iq, sr: frames.append((iq, sr)))

    worker.run()

    assert gen.calls == 1
    assert stream.reads == 1, "失败后不得继续消费后续块"
    assert stream.flushes == 1, "失败退出也要释放当前流槽"
    assert frames == [], "FFT 失败时不得再发 frame_ready 冒充成功"
    assert len(failures) == 1
    assert failures[0].startswith("fft: ValueError: FFT 输入非法")
    assert worker._running is False
    assert any("FFT 输入非法" in r.getMessage() for r in caplog.records)


def test_center_error_is_not_replaced_with_zero(qapp):
    def broken_center():
        raise RuntimeError("中心频率不可读")

    gen = _FakeGen()
    worker, stream = _worker(gen=gen, center_getter=broken_center)
    failures, frames = [], []
    worker.frame_failed.connect(failures.append)
    worker.frame_ready.connect(lambda iq, sr: frames.append((iq, sr)))

    worker.run()

    assert gen.calls == 0, "中心频率未知时不得拿 0 Hz 继续算谱"
    assert stream.reads == 1
    assert frames == []
    assert len(failures) == 1
    assert failures[0].startswith("center: RuntimeError: 中心频率不可读")


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_nonfinite_center_is_rejected(qapp, value):
    gen = _FakeGen()
    worker, _stream = _worker(gen=gen, center_getter=lambda: value)
    failures, frames = [], []
    worker.frame_failed.connect(failures.append)
    worker.frame_ready.connect(lambda iq, sr: frames.append((iq, sr)))

    worker.run()

    assert gen.calls == 0
    assert frames == []
    assert len(failures) == 1
    assert failures[0].startswith("center: ValueError: 中心频率不是有限值")


def test_publish_error_is_reported(qapp):
    class BrokenSignal:
        def emit(self, *_args):
            raise RuntimeError("Qt 信号发布失败")

    worker, _stream = _worker()
    failures = []
    worker.frame_failed.connect(failures.append)
    worker.frame_ready = BrokenSignal()

    worker.run()

    assert len(failures) == 1
    assert failures[0].startswith("publish: RuntimeError: Qt 信号发布失败")
    assert worker._running is False


def test_pipeline_forwards_fft_failure(qapp):
    from receive_pipeline import ReceivePipeline, SharedDemodConfig

    class Vfo:
        def process(self, iq):
            return np.zeros(8, dtype=np.float32)

    class Player:
        available = False

        def write(self, audio):
            pass

        def set_muted(self, muted):
            pass

    pipe = ReceivePipeline(
        read_fn=lambda n: np.zeros(n, dtype=np.complex64), sr=2.4e6,
        gen=_FakeGen(), center_getter=lambda: 100e6,
        main_vfo_dsp=Vfo(), vfo2_dsp=None, player=Player(),
        config=SharedDemodConfig(), on_record_iq=lambda iq: None)
    got = []
    pipe.frame_failed.connect(got.append)
    try:
        pipe._fft.frame_failed.emit("fft: injected")
        assert got == ["fft: injected"]
    finally:
        pipe.shutdown()


def test_main_window_ignores_old_pipeline_failure_and_tears_down_current():
    from main_window import MainWindow

    current = object()
    lost = []
    stub = SimpleNamespace(
        _pipeline=current,
        _health_has_data=True,
        _handle_backend_lost=lambda msg, code="": lost.append((msg, code)),
    )

    MainWindow._on_pipeline_frame_failed(stub, object(), "fft: old")
    assert lost == []
    assert stub._health_has_data is True

    MainWindow._on_pipeline_frame_failed(stub, current, "fft: ValueError: bad")
    assert stub._health_has_data is False
    assert lost == [("频谱 FFT 工作线程失败：fft: ValueError: bad", "sdr_error")]
