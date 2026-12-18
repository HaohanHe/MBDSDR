# SPDX-License-Identifier: MIT
"""右栏的延迟回调不得打到已删除的 C++ 对象。

背景：`RightColumn.addTab/setCurrentIndex` 用 ``QTimer.singleShot(0, ...)`` 把
「按内容 sizeHint 校准容器最小高」「移交焦点」「校准滚动上限」推迟到下一轮
事件循环。排队期间窗口可能已经被关掉、节可能已经被移走（测试里更是常态）；
PySide6 仍会把这条排队消息派给已绑定的 Python 槽，于是
``section.body().layout()` / `self._container.minimumHeight()` 在已删对象上抛
``RuntimeError: libshiboken: Internal C++ object already deleted``。

2026-12-12 全量跑根套件时，这条排队回调把
`test_sat_track_panel_timer_lifecycle.py::test_hidden_panel_destroyed_before_idle_...`
判红（异常栈落在 `desktop/right_column.py` 的 `_sync_container_height`）。
本文件把这条**单点**钉住：不依赖别的用例制造的顺序，自己造「先排队、后销毁」。
"""
from __future__ import annotations

import os
import sys
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "desktop")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import pytest  # noqa: E402
import shiboken6  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qtapp(isolated_profile):
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


class _ExcCapture:
    """把槽里抛出的异常记下来（PySide6 用 sys.excepthook 报告）。"""

    def __init__(self):
        self.messages = []
        self._old = None

    def __enter__(self):
        self._old = sys.excepthook
        sys.excepthook = lambda t, v, tb: self.messages.append(
            "".join(traceback.format_exception(t, v, tb)))
        return self

    def __exit__(self, *exc_info):
        sys.excepthook = self._old
        return False


def _column_with_tabs(n: int = 2):
    from desktop.right_column import RightColumn
    col = RightColumn()
    for i in range(n):
        col.addTab(QWidget(), f"节{i + 1}")
    return col


@pytest.mark.usefixtures("qtapp")
def test_pending_height_sync_after_delete_raises_nothing():
    """`_sync_container_height` 排队后整栏被销毁 → 必须静默返回。"""
    with _ExcCapture() as cap:
        for _ in range(10):
            col = _column_with_tabs()
            shiboken6.delete(col)
            QApplication.instance().processEvents()
    assert cap.messages == [], (
        "右栏销毁后高度校准仍回调到已删除对象：\n" + "\n".join(cap.messages))


@pytest.mark.usefixtures("qtapp")
def test_pending_focus_and_reveal_after_delete_raises_nothing():
    """切节排队的焦点/滚动回调同样不得打到已删对象。"""
    with _ExcCapture() as cap:
        for _ in range(10):
            col = _column_with_tabs(3)
            col.setCurrentIndex(2)   # 排队 _focus_section / _reveal_section
            shiboken6.delete(col)
            QApplication.instance().processEvents()
    assert cap.messages == [], (
        "右栏销毁后焦点/滚动回调仍打到已删除对象：\n" + "\n".join(cap.messages))


@pytest.mark.usefixtures("qtapp")
def test_counterproof_deleted_column_really_raises_on_raw_access():
    """反证：对象确实已被删——否则上面的「0 异常」可能只是用例没造出场景。

    绕开 `_alive` 自检直接摸 C++ 属性时必须抛 RuntimeError；这一条保证
    「先排队、后销毁」的时序真的成立，守卫不是在空转。
    """
    col = _column_with_tabs()
    shiboken6.delete(col)
    assert shiboken6.isValid(col) is False
    with pytest.raises(RuntimeError):
        col._container.minimumHeight()
