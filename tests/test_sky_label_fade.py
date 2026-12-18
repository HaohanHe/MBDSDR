# SPDX-License-Identifier: MIT
"""
tests/test_sky_label_fade.py
============================
天空视图标签淡入（参考表 S6(b)：stellarium-web-engine `labels.c` 的
``fader.target`` + 150 ms）。

覆盖：
  1. 首帧不打动画——视图刚建好那一帧所有标签 alpha = 1.0（否则截图类
     用例会撞上中间态，真窗口首屏也不该是「慢慢浮现」的）；
  2. 后出现的新标签按真实 dt 从 0 抬到 1（0.15 s 到位）；
  3. 消失即清态，不做淡出（逐帧重排的标签层做淡出会与新的避让结果叠字）；
  4. 像素级：alpha 0.3 的标签比 alpha 1.0 的更淡（证明 alpha 真接到了画笔，
     不是只记在字典里）；
  5. 标签层关闭时清态，重开后不会「诈尸」旧标签。

反证：把 ``_paint_label_block`` 里的 alpha 乘法删掉（恒用原色），第 4 条必红。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

import pytest  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import rf_sky_view  # noqa: E402
from rf_sky_view import (  # noqa: E402
    LABEL_FADE_S,
    RFSkyView,
    _label_fade_forget,
    _label_fade_state,
)


class _Clock:
    """可控单调时钟：``rf_sky_view.time.monotonic`` 的替身。"""

    def __init__(self, t: float = 1000.0):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += float(dt)


@pytest.fixture()
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(rf_sky_view.time, "monotonic", c)
    return c


def _view() -> RFSkyView:
    v = RFSkyView()
    v.resize(300, 200)
    v._show_labels = True
    return v


def _label(text: str, x: float = 10.0, y: float = 20.0):
    return (1.0, QPointF(x, y), [(text, False, 0.0)], QColor("#FFFFFF"))


def _new_img() -> QImage:
    img = QImage(120, 60, QImage.Format_ARGB32)
    img.fill(QColor(0, 0, 0))
    return img


def _flush_image(v: RFSkyView, items) -> QImage:
    img = _new_img()
    painter = QPainter(img)
    try:
        v._label_items = list(items)
        v._flush_labels(painter)
    finally:
        painter.end()
    return img


def _flush(v: RFSkyView, items) -> None:
    _flush_image(v, items)


def _luminance_mass(img: QImage) -> int:
    """整幅亮度总和：文字越淡，和越小（阈值计数会把 30% 白也数成「有字」）。"""
    total = 0
    for y in range(img.height()):
        for x in range(img.width()):
            total += img.pixelColor(x, y).lightness()
    return total


def test_first_frame_shows_labels_at_full_alpha(clock):
    v = _view()
    try:
        _flush(v, [_label("织女一")])
        st = _label_fade_state(v)
        assert st["alpha"] == {("织女一",): 1.0}, \
            "首帧不该打动画：截图/首屏要的就是完整标签"
    finally:
        v.close()


def test_new_label_fades_in_over_150ms(clock):
    v = _view()
    try:
        _flush(v, [_label("金星")])          # 第 1 帧：满 alpha，建立时钟
        clock.advance(0.033)
        _flush(v, [_label("金星"), _label("木星", y=40.0)])   # 新标签从 0 起
        st = _label_fade_state(v)
        assert st["alpha"][("木星",)] == pytest.approx(0.033 / LABEL_FADE_S)
        assert st["alpha"][("金星",)] == 1.0, "老标签不该被动画重置"
        clock.advance(0.2)
        _flush(v, [_label("金星"), _label("木星", y=40.0)])
        assert st["alpha"][("木星",)] == 1.0, "150 ms 后必须到位"
    finally:
        v.close()


def test_removed_label_is_dropped_not_faded_out(clock):
    """消失即时清态：逐帧重排的标签层做淡出会与新的避让结果叠字。"""
    v = _view()
    try:
        _flush(v, [_label("金星"), _label("木星", y=40.0)])
        clock.advance(0.033)
        _flush(v, [_label("金星")])
        st = _label_fade_state(v)
        assert ("木星",) not in st["alpha"]
    finally:
        v.close()


def test_hidden_label_layer_clears_fade_state(clock):
    v = _view()
    try:
        _flush(v, [_label("金星")])
        v._show_labels = False
        _flush(v, [_label("金星")])
        st = _label_fade_state(v)
        assert st["alpha"] == {} and st["t"] is None, \
            "关标签层要清态，否则重开时旧标签直接满 alpha「诈尸」"
        v._show_labels = True
        _flush(v, [_label("金星")])
        assert _label_fade_state(v)["alpha"][("金星",)] == 1.0, \
            "重开后又是首帧语义：直接可见"
    finally:
        v.close()


def test_alpha_reaches_the_pen(clock):
    """alpha 必须真接到画笔：0.3 的标签比 1.0 的更淡（不是只记在字典里）。"""
    v = _view()
    try:
        full = _luminance_mass(_flush_image(v, [_label("织女一")]))
        # 手工把 alpha 压到 0.3 再画同一块标签（等价于淡入到一半的那一帧）
        img = _new_img()
        painter = QPainter(img)
        try:
            _label_fade_forget(v)
            st = _label_fade_state(v)
            st["t"] = clock()
            st["alpha"][("织女一",)] = 0.3
            v._label_items = [_label("织女一")]
            v._flush_labels(painter)
        finally:
            painter.end()
        dim = _luminance_mass(img)
        assert full > 0, "满 alpha 下应有文字像素（取样区/字体假设失效）"
        assert dim < full * 0.6, \
            f"alpha 0.3 的文字应明显更淡（full {full} / dim {dim}）——画笔没吃到 alpha？"
    finally:
        v.close()
