#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
桌面 UI 稳定性 / 资源清理 / 异常不崩
=====================================

守护四条红线（以读码 + offscreen 实测为准，不凭空造缺陷）：

1. **关窗即回收运行期资源**：QTimer 不随 ``close()`` 停——只有 C++ 对象销毁才停。
   主窗口未设 WA_DeleteOnClose，关窗后 ``_frame_timer``（天空/跟踪共用） /
   ``_utc_timer`` / ``_gnss_timer`` / ``_record_timer`` / ``_replay_timer``
   以及面板自备的定时器会继续按周期回调本窗口。跨文件跑测时每构造一个
   MainWindow 就多一组常驻定时器 + 一次真实 USB 热插拔枚举。
2. **关窗即摘全局钩子**：``__init__`` 里装的 ``app.installEventFilter(self)``
   和 ``touch_manager().touch_mode_changed.connect(...)`` 都是进程级副作用。
   不摘的话已关窗口永久留在 QApplication 过滤链 / 单例信号上——后者槽里还有
   ``app.setStyleSheet`` 全量重抛光（源码注释里已点名它是根 tests 累积变慢的真因）。
3. **无后端 / 极端入参不崩**：后端为 None、负频率、超大采样率、NaN 增益、
   空 IQ、超大文本都必须走显式空态，绝不抛异常。
4. **NaN 不得被伪造成真值**：NaN 比较恒为 False，``min/max`` 夹取会静默产出
   边界极值（49 dB 满增益 / 6 GHz / 满刻度 S9+），而 ``int(round(nan))`` 直接
   抛 ValueError 打断 S-meter 刷新链。两者都违反诚实红线。

运行:
    QT_QPA_PLATFORM=offscreen python3 -m pytest tests/test_ui_stability_resources.py -v
"""
import ast
import logging
import os
import sys
import threading
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
import shiboken6  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from PySide6.QtCore import QEvent, QTimer, QThread  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget  # noqa: E402

_log = logging.getLogger(__name__)

NAN = float("nan")
INF = float("inf")


class _ExcCapture:
    """捕获 Qt 槽经 sys.excepthook 报告的异常。"""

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


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def _pump(app, ms=60):
    QTimer.singleShot(ms, app.quit)
    app.exec()


@pytest.fixture(scope="module")
def mw(qapp, isolated_profile):
    """构造一次 MainWindow（构造代价高，模块内共享）。

    **必须走 ``isolated_profile``**：MainWindow 内部 load 真实
    ``%APPDATA%/mbdsdr/desktop_settings.json`` / QSettings / layout_store，
    而 settings 的防抖写盘会在 close 时把测试值写回真实配置。现场实测
    （2026-11-05 会话守卫）：1074 -> 1074 bytes、sha256 不变、mtime 变
    （+0 bytes 的同内容写入同样不允许）。
    """
    from main_window import MainWindow
    w = MainWindow()
    w.show()
    _pump(qapp, 150)
    return w


@pytest.fixture(scope="module")
def mw_closed(mw, qapp):
    """同一个窗口走完真实 closeEvent 后的状态（资源清理断言全靠它）。"""
    mw.close()
    _pump(qapp, 50)
    return mw


def _live_timers(w):
    return [t for t in w.findChildren(QTimer) if t.isActive()]


# ===========================================================================
# 1) 关窗后定时器必须全停
# ===========================================================================
class TestCloseStopsTimers:

    def test_named_window_timers_inactive_after_close(self, mw_closed):
        """_frame_timer / _utc_timer / _gnss_timer 等关窗后必须 inactive。

        回归钉扎：修复前 closeEvent 只停 _gnss_timer，其余（含单帧定时器：
        500ms 跟踪 + 每 10 帧的天空刷新、1s UTC 钟）在关窗后照跑不误。
        """
        for attr in ("_frame_timer", "_utc_timer", "_gnss_timer",
                     "_iq_poll_timer"):
            t = getattr(mw_closed, attr, None)
            assert t is not None, f"{attr} 应已在 __init__ 里创建"
            assert not t.isActive(), f"{attr} 关窗后仍在跑"

    def test_no_active_timer_left_in_window_subtree(self, mw_closed):
        """整棵控件树（含面板自备定时器）关窗后不应再有活动定时器。

        panel 侧的常驻典型：status_panel 的 1s UTC 钟、device_panel 的 2s
        热插拔枚举（会周期性枚举真实 USB 硬件）、spectrum/rf_sky_view 重绘钟。
        """
        live = _live_timers(mw_closed)
        details = []
        for timer in live:
            parent = timer.parent()
            details.append({
                "object": timer.objectName(),
                "interval_ms": timer.interval(),
                "parent": type(parent).__name__ if parent is not None else None,
                "parent_name": parent.objectName() if parent is not None else "",
            })
        assert not live, f"关窗后仍有 {len(live)} 个活动定时器: {details}"

    def test_no_running_qthread_in_window_subtree(self, mw_closed):
        """构造期不启动后台线程；关窗后也不留 running 的 QThread。

        真实线程（扫频 _SweepWorker / 流水线 worker）都是按需启动、断开即回收，
        这里钉住"构造即开线程"这条回归。
        """
        running = [t for t in mw_closed.findChildren(QThread) if t.isRunning()]
        assert not running, f"窗口子树里仍有 running 的 QThread: {running}"

    def test_deferred_startup_callbacks_cancelled_after_close(self, mw_closed,
                                                              qapp):
        """关窗后延迟启动回调不得再打进本窗口。

        回归钉扎：修复前 _load_gui_config(100ms) / _auto_enumerate_and_connect
        (200ms) / _update_sky_satellites(1200ms) 用的是 QTimer.singleShot 静态版
        ——造出的定时器没有 QObject parent，findChildren 扫不到、关窗也停不掉，
        于是窗口早就关了、它们才跑：_auto_enumerate_and_connect 会去枚举真实
        硬件并往已关窗口的状态栏写提示，还挂一个 8s 的自动清消息定时器。
        """
        mw_closed.statusBar().clearMessage()
        startup = getattr(mw_closed, "_startup_timers", [])
        assert startup, "延迟启动定时器应挂在 self 上（可被统一停掉）"
        for t in startup:
            assert not t.isActive(), "延迟启动定时器关窗后必须停掉"
        _pump(qapp, 500)   # 远超 200ms：修复前这里会打进已关窗口
        assert mw_closed.statusBar().currentMessage() == "", \
            "关窗后仍有延迟启动回调往状态栏写消息"

    def test_sky_strip_deferred_callback_skips_destroyed_tab(
            self, qapp, isolated_profile, monkeypatch):
        """构造后立即销毁页签，排队 singleShot 不得访问已删 C++ 对象。"""
        import main_window as mw_module
        original_single_shot = QTimer.singleShot
        captured = []

        def capture_zero_callbacks(delay, callback, *args):
            if delay == 0 and callable(callback):
                captured.append(callback)
                return
            return original_single_shot(delay, callback, *args)

        monkeypatch.setattr(mw_module.QTimer, "singleShot",
                            staticmethod(capture_zero_callbacks))
        window = mw_module.MainWindow()
        tabs = window.findChildren(QTabWidget)
        left_tab = next(
            tab for tab in tabs
            if tab.count() and tab.tabText(0) == "星象仪模式")
        callback = next(
            cb for cb in captured
            if "left_tab" in getattr(cb.__code__, "co_freevars", ()))
        monkeypatch.setattr(window, "_release_runtime_resources", lambda: True)
        monkeypatch.setattr(window, "_stop_satellite_tracking", lambda: None)
        try:
            left_tab.deleteLater()
            qapp.sendPostedEvents(None, QEvent.DeferredDelete)
            assert not shiboken6.isValid(left_tab)
            callback()  # 未保护时在 left_tab.currentIndex() 处抛 RuntimeError
        finally:
            window.close()
            window.deleteLater()
            qapp.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_compat_widgets_have_window_parent(self, qapp, isolated_profile):
        """不再加入布局的兼容控件也必须由主窗拥有，不得成为无主顶层残件。"""
        import main_window as mw_module

        window = mw_module.MainWindow()
        attrs = ("theme_combo", "lang_combo", "layout_combo",
                 "layout_save_btn", "layout_delete_btn", "callsign_edit")
        widgets = {name: getattr(window, name) for name in attrs}
        try:
            for name, widget in widgets.items():
                assert widget.parent() is window, (
                    f"{name} 未挂到主窗；主窗 C++ 析构后它会成为无主顶层控件")
            window._release_runtime_resources()
            window.close()
            window.deleteLater()
            qapp.sendPostedEvents(None, QEvent.DeferredDelete)
            assert not shiboken6.isValid(window)
            leaked = [name for name, widget in widgets.items()
                      if shiboken6.isValid(widget)]
            assert leaked == [], f"主窗删除后仍有无主兼容控件: {leaked}"
        finally:
            if shiboken6.isValid(window):
                window._release_runtime_resources()
                window.close()
                window.deleteLater()
                qapp.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_main_window_right_mode_shot_cancelled_when_deleted(
            self, qapp, isolated_profile):
        """无 receiver 的 bound-method singleShot 会打到 C++ 死对象。"""
        import main_window as mw_module

        with _ExcCapture() as cap:
            window = mw_module.MainWindow()
            qapp.processEvents()
            window._schedule_right_column_mode_update()
            shiboken6.delete(window)
            qapp.processEvents()
        assert cap.messages == [], (
            "主窗销毁后右栏延迟更新仍被回调：\n" + "\n".join(cap.messages))

    def test_main_window_bound_self_shots_have_explicit_receiver(self):
        """主窗 self 延迟槽必须随 C++ receiver 销毁而由 Qt 取消。"""
        path = os.path.join(_ROOT, "desktop", "main_window.py")
        tree = ast.parse(open(path, encoding="utf-8").read(), path)
        unsafe = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute)
                    and func.attr == "singleShot" and len(node.args) == 2):
                continue
            callback = node.args[1]
            if (isinstance(callback, ast.Attribute)
                    and isinstance(callback.value, ast.Name)
                    and callback.value.id == "self"):
                unsafe.append(f"{path}:{node.lineno}")
        assert unsafe == [], "缺少 receiver 的主窗 singleShot：\n" + "\n".join(unsafe)

    def test_disconnect_does_not_stop_window_timers(self, mw):
        """反向钉扎：_disconnect 只断 SDR，窗口还开着，定时器必须继续跑。

        防止把清理误做到 _disconnect 上——那样用户一点"断开"，UTC 钟和天空
        刷新就一起死了。
        """
        mw._utc_timer.start()
        mw._frame_timer.start()
        try:
            mw._disconnect()
            assert mw._utc_timer.isActive(), "_disconnect 不该停 UTC 钟"
            assert mw._frame_timer.isActive(), "_disconnect 不该停单帧定时器"
        finally:
            mw._utc_timer.stop()
            mw._frame_timer.stop()


# ===========================================================================
# 2) 关窗后必须摘掉全局钩子（每实例全局副作用）
# ===========================================================================
class TestEventFilterThreadAffinity:
    """应用级事件过滤器只许在「构造它的线程」上碰事件对象。

    2026-11-07 真实闪退回归钉：``app.installEventFilter(self)`` 是应用级，
    任何线程调 ``QCoreApplication::notify`` 都会遍历到它——包括 QThread 的
    事件循环。启动后台枚举/连接线程一上线，过滤器就被非 GUI 线程调到，而
    PySide 在该线程读那个 C++ QEvent 会踩空：实测第 70587 个事件（来源
    QThread、obj=QVBoxLayout）在 ``event.type()`` 处 access violation，
    进程无栈退出。修法＝非本线程一律放行，且**一次都不碰 event**。
    """

    def test_off_thread_event_is_passed_without_touching_it(self, mw):
        class _SpyEvent:
            touched = False

            def type(self):
                _SpyEvent.touched = True
                raise AssertionError(
                    "非 GUI 线程读取了 QEvent——真实进程在这里 access violation")

        box = {}

        def _worker():
            try:
                box["ret"] = mw.eventFilter(None, _SpyEvent())
            except BaseException as e:  # noqa: BLE001 - 抛了就是回归
                box["exc"] = e

        t = threading.Thread(target=_worker, name="probe-offthread-filter")
        t.start()
        t.join(10)
        assert not t.is_alive(), "工作线程里的 eventFilter 卡死"
        assert "exc" not in box, f"eventFilter 在非 GUI 线程抛了：{box.get('exc')!r}"
        assert box.get("ret") is False, "非 GUI 线程的事件必须放行"
        assert _SpyEvent.touched is False, "非 GUI 线程不得读取事件对象"

    def test_gui_thread_still_filters(self, mw, qapp):
        """放行只针对别的线程：本线程的 Resize 仍要触发天空槽重排。

        2026-11-11 命令栏改成布局内控件（no-op ``_position_ai_cmd_bar``）后，
        Resize 分派只剩两条活路径：天空槽 → AI 回复卡重排、天空视图 → 按钮/
        浮层重排。这里钉前者——它也正是被旧 ``_ai_cmd_parent`` 分支截胡的那条。
        """
        parent = getattr(mw, "_planetarium_sky_slot", None)
        assert parent is not None, "缺少星象仪天空槽，Resize 分派链已断"
        hits = {"n": 0}
        orig = mw._position_planetarium_ai_card
        mw._position_planetarium_ai_card = (
            lambda: hits.__setitem__("n", hits["n"] + 1))
        try:
            qapp.sendEvent(parent, QEvent(QEvent.Type.Resize))
        finally:
            mw._position_planetarium_ai_card = orig
        assert hits["n"] >= 1, "本线程 Resize 未触发天空槽重排（过滤链失效）"


class TestCloseReleasesGlobalHooks:

    def test_app_event_filter_removed_after_close(self, mw_closed, qapp):
        """关窗后本窗口不得再出现在 QApplication 的事件过滤链上。

        回归钉扎：修复前 installEventFilter(self) 从不 removeEventFilter，
        已关窗口永久留在链上，之后每个事件都要过一遍它的 eventFilter。
        """
        hits = {"n": 0}
        orig = mw_closed.eventFilter

        def counting(obj, event):
            hits["n"] += 1
            return orig(obj, event)

        mw_closed.eventFilter = counting
        try:
            lbl = QLabel("probe")
            qapp.sendEvent(lbl, QEvent(QEvent.Type.User))
            qapp.processEvents()
        finally:
            mw_closed.eventFilter = orig
        assert hits["n"] == 0, \
            f"关窗后 eventFilter 仍被调用 {hits['n']} 次（未摘除应用级过滤）"

    def test_touch_manager_signal_disconnected_after_close(self, mw_closed, qapp):
        """关窗后全局触屏单例信号不得再打进本窗口的槽。

        回归钉扎：touch_manager 是进程级单例，修复前从不 disconnect；模式一
        切换，已关窗口的 _on_touch_mode_changed 照被调用（槽内含
        app.setStyleSheet 全量重抛光）。
        """
        from touch_manager import touch_manager

        hits = {"n": 0}
        orig = mw_closed._on_touch_mode_changed

        def counting(on):
            hits["n"] += 1
            return orig(on)

        mw_closed._on_touch_mode_changed = counting
        tm = touch_manager()
        prev = tm._mode_override
        try:
            tm.set_override(True)
            qapp.processEvents()
        finally:
            tm.set_override(prev)
            qapp.processEvents()
            mw_closed._on_touch_mode_changed = orig
        assert hits["n"] == 0, \
            f"关窗后仍收到 touch_mode_changed {hits['n']} 次（信号未断开）"

    def test_action_bus_executors_released_after_close(self, mw_closed):
        """关窗后全局动作总线不得再把执行器指向本窗口的绑定方法。

        回归钉扎：ui_actions.get_ui_bus() / sky_actions.get_sky_bus() 是进程级
        单例，executor 存的是 self._execute_ui_action 这类绑定方法——不摘就是
        一条从全局单例直通整棵窗口子树的强引用链，窗口永不回收。累积窗口让
        每次新建窗口的 app 级 setStyleSheet 全量重抛光成本线性上涨，实测同进程
        第 1 个窗口 2.8s、第 6 个 16.6s（tests/ 大套件整跑挂死的真因之一）。
        总线原生支持 executor=None（enqueue/drain 诚实回 UNAVAILABLE），
        所以摘除不会让 AI 侧崩，只会诚实报"界面未改变"。
        """
        from mbdsdr_ai.sky_actions import get_sky_bus
        from mbdsdr_ai.ui_actions import get_ui_bus

        # 反向用例：确认"本来有东西可摘"，否则下面的空态断言是空转
        assert callable(getattr(mw_closed, "_execute_ui_action", None)), \
            "窗口应定义 _execute_ui_action（否则本断言无意义）"
        for name, bus in (("ui_bus", get_ui_bus()), ("sky_bus", get_sky_bus())):
            ex = getattr(bus, "executor", None)
            assert getattr(ex, "__self__", None) is not mw_closed, \
                f"关窗后 {name}.executor 仍绑定本窗口（强引用未摘，窗口不可回收）"

    def test_panel_registry_unmounted_after_close(self, mw_closed):
        """关窗后面板全局注册表不得再持有本窗口的控件。

        回归钉扎：PanelRegistry 是单例，_widgets 是强引用表；MainWindow 构造期
        attach_widget 挂 10 个面板却从不摘除，旧窗整棵子树因而常驻。
        """
        from panel_registry import registry

        attached = list(getattr(mw_closed, "_panel_attachments", ()))
        # 反向用例：挂载记录非空，"全部已摘"才是有意义的空态而非空转
        assert len(attached) >= 10, \
            f"应记录 10 个面板挂载，实得 {len(attached)}（挂载记账缺失）"
        reg = registry()
        for pid, wgt in attached:
            assert reg.widget(pid) is not wgt, \
                f"关窗后注册表 {pid} 仍指向本窗口控件（未摘除）"

    def test_detach_widget_only_removes_same_widget(self):
        """detach_widget 是条件摘除：只摘"正是这个控件"的挂载。

        钉住摘除的边界语义——旧窗口关闭时不得误摘新窗口已挂载的同 id 控件
        （新旧窗口短暂共存是真实场景：布局恢复/重开窗口期间）。
        """
        from panel_registry import registry

        reg = registry()
        pid = "control"
        saved = reg.widget(pid)
        old_w, new_w = QLabel("old"), QLabel("new")
        try:
            reg.attach_widget(pid, new_w)      # 新窗口已挂载
            reg.detach_widget(pid, old_w)      # 旧窗口来摘自己的
            assert reg.widget(pid) is new_w, \
                "旧窗口摘除误伤了新窗口的同 id 挂载（应条件摘除）"
            reg.detach_widget(pid, new_w)      # 新窗口摘自己的
            assert reg.widget(pid) is None, "自身摘除应生效"
            # 边界：未挂载 id 传 None 不得抛 KeyError（get 缺失键返回 None，
            # 只比 is 就会去 del 不存在的键）
            reg.detach_widget(pid, None)
            assert reg.widget(pid) is None
        finally:
            if saved is None:
                reg.detach_widget(pid, reg.widget(pid))
            else:
                reg.attach_widget(pid, saved)
            old_w.deleteLater()
            new_w.deleteLater()


# ===========================================================================
# 3) 无后端 / 极端入参不崩
# ===========================================================================
class TestNoBackendAndExtremeInputs:

    def test_status_bar_refresh_without_backend_shows_dash(self, mw, qapp):
        """后端为 None：状态栏全部回落 '—'，不抛异常、不保留旧值。"""
        mw._active_sdr_backend = None
        mw._update_status_bar()
        qapp.processEvents()
        for attr in ("status_freq", "status_sr", "status_bw",
                     "status_gain", "status_dev", "status_rssi"):
            assert "—" in getattr(mw, attr).text(), attr

    def test_iq_sky_gnss_poll_paths_without_backend(self, mw, qapp):
        """无后端/无串口时各条轮询回调直接跑也必须不崩。"""
        mw._active_sdr_backend = None
        mw._poll_sdr_iq()
        mw._update_sky_satellites()
        mw._poll_gnss()
        mw._update_utc_clock()
        qapp.processEvents()

    def test_gnss_connected_shows_coordinates_not_disconnected(self, mw, qapp):
        """``is_connected`` 是 @property：真连接时底栏必须显示经纬度。

        2026-11-22 真机：状态面板已有有效 fix，底栏却恒写「GNSS: 未连接」——
        旧代码把@property 当方法调用（``is_connected()``），TypeError 被吞后
        connected 恒 False。本用例用布尔属性替身钉住，防回退。
        """
        from types import SimpleNamespace

        pos = SimpleNamespace(
            source="real", lat=10.0, lon=20.0, alt=266.0,
            sats=17, hdop=0.8, speed=None, course=None,
            utc_time=None, timestamp=None)

        class _FakeMonitor:
            is_connected = True

            def get_position(self):
                return pos

            def get_gsv_frames(self):
                return []

            def get_gsa(self):
                return None

        saved = (mw._gnss, mw._observer_source, mw._observer_lat,
                 mw._observer_lon, mw._observer_from_gnss,
                 mw._gnss_auto_disabled)
        mw._gnss = _FakeMonitor()
        mw._gnss_auto_disabled = False
        try:
            mw._poll_gnss()
            qapp.processEvents()
            text = mw.status_gps.text()
            assert text.startswith("GNSS: 10.0"), text
            assert "未连接" not in text
        finally:
            (mw._gnss, mw._observer_source, mw._observer_lat,
             mw._observer_lon, mw._observer_from_gnss,
             mw._gnss_auto_disabled) = saved

    def test_status_panel_update_from_backend_none(self, mw, qapp):
        mw.status_panel.update_from_backend(None)
        qapp.processEvents()
        assert mw.status_panel.dev_name.text() == "未连接"

    def test_gnss_fix_does_not_override_configured_site(self, mw, qapp):
        """有配置站址时 GNSS fix 不改站址（gui_config 静态事实优先）。

        2026-11-22 真机：主窗站址来自 gui_config，`_poll_gnss` 却把 sky_view
        覆盖成 GNSS 坐标；起录时两处坐标不一致 → 档案 `site.source=none`，
        回放直接拒绝。本用例同时钉住主窗与天空必须指向同一个站址。
        """
        from types import SimpleNamespace

        CONFIG_LAT, CONFIG_LON = 10.0, 20.0
        pos = SimpleNamespace(
            source="real", lat=10.0, lon=20.0, alt=266.0,
            sats=17, hdop=0.8, speed=None, course=None,
            utc_time=None, timestamp=None)

        class _FakeMonitor:
            is_connected = True

            def get_position(self):
                return pos

            def get_gsv_frames(self):
                return []

            def get_gsa(self):
                return None

        saved = (mw._gnss, mw._observer_source, mw._observer_lat,
                 mw._observer_lon, mw._observer_from_gnss,
                 mw._gnss_auto_disabled)
        mw._gnss = _FakeMonitor()
        mw._gnss_auto_disabled = False
        try:
            mw.set_observer_site(CONFIG_LAT, CONFIG_LON, source="config",
                                 persist=False)
            mw._poll_gnss()
            qapp.processEvents()

            assert mw._observer_source == "config"
            assert mw._observer_lat == CONFIG_LAT
            observer = mw.sky_view.get_observer()
            assert observer is not None
            assert abs(observer["lat"] - CONFIG_LAT) < 1e-9
            assert abs(observer["lon"] - CONFIG_LON) < 1e-9
        finally:
            (mw._gnss, mw._observer_source, mw._observer_lat,
             mw._observer_lon, mw._observer_from_gnss,
             mw._gnss_auto_disabled) = saved
            try:
                mw._apply_observer_location()
            except Exception as exc:  # noqa: BLE001 - 复原失败不影响断言结果
                _log.debug("复原观测点后重套用站址失败（不影响断言）: %s", exc)

    def test_recording_snapshot_keeps_config_site_when_gnss_differs(
            self, mw, monkeypatch):
        """GNSS 在别处有定位 ≠ 配置站址无效：档案仍按配置站址落盘。

        2026-11-22 真机 7s 录制：两份坐标相差约 100 km，旧逻辑写
        「起录时 GNSS 定位与桌面站址冲突」并把 site 置 none，回放报
        「没有可用站址」。站址来源不是 gnss 时不该要求与 GNSS 一致。
        """
        import mbdsdr_ai.runtime_sources as rs

        CONFIG_LAT, CONFIG_LON = 43.78697533333333, 126.62898983333334

        class _Snap:
            def snapshot(self):
                return {"time": {}, "gnss": {
                    "connected": True, "fix": True,
                    "lat_deg": 43.7732, "lon_deg": 125.3934}}

        saved = (mw._observer_source, mw._observer_lat,
                 mw._observer_lon, mw._observer_from_gnss)
        try:
            mw.set_observer_site(CONFIG_LAT, CONFIG_LON, source="config",
                                 persist=False)
            monkeypatch.setattr(rs, "get_runtime_sources", lambda: _Snap())
            snap = mw._snapshot_recording_context()

            site = snap["site"]
            assert site["source"] == "manual"
            assert site["lat_deg"] == pytest.approx(CONFIG_LAT)
            assert site["lon_deg"] == pytest.approx(CONFIG_LON)
            assert "冲突" not in str(site.get("reason") or "")
            assert any("GNSS" in n for n in snap.get("recording_notes", []))
        finally:
            (mw._observer_source, mw._observer_lat,
             mw._observer_lon, mw._observer_from_gnss) = saved
            try:
                mw._apply_observer_location()
            except Exception as exc:  # noqa: BLE001
                _log.debug("复原观测点后重套用站址失败（不影响断言）: %s", exc)

    def test_startup_sample_rate_prefers_explicit_choice(self, mw):
        """启动自动连接沿用用户显式选过的采样率，性能档只做兜底。

        2026-11-22 真机：设置里显式写着 1.536 MS/s，自动连接却按性能档开
        2.4 MS/s，状态栏随后拿设置值对比实际值，打出假的「配置请求未生效」。
        """
        class _FakeSettings:
            def __init__(self, explicit, value):
                self.explicit = explicit
                self.value = value

            def is_explicit(self, key):
                return self.explicit

            def get(self, key, default=None):
                if key == "sample_rate_hz":
                    return self.value
                return default

        saved = mw.settings
        try:
            mw.settings = _FakeSettings(True, 1_536_000.0)
            assert mw._startup_sample_rate() == 1_536_000.0

            # 没显式选过 / 值非法 → 跟随性能档默认（假 settings 的未知档回落 eco）
            mw.settings = _FakeSettings(False, 1_536_000.0)
            assert mw._startup_sample_rate() == 1_024_000.0
            mw.settings = _FakeSettings(True, 0.0)
            assert mw._startup_sample_rate() == 1_024_000.0
        finally:
            mw.settings = saved

    def test_spectrum_extreme_inputs_no_crash(self, mw, qapp):
        import numpy as np

        mw.spectrum.set_center_freq(-1e9)
        mw.spectrum.set_center_freq(NAN)
        mw.spectrum.update_iq(np.zeros(0, dtype=np.complex64), 0.0, 0.0)
        mw.spectrum.update_iq(np.ones(3, dtype=np.complex64), 0.0, 0.0)
        mw.spectrum.update_iq(
            np.ones(4096, dtype=np.complex64), -100e6, -2.4e6)
        mw.spectrum.update_iq(
            np.full(4096, 1e30 + 1e30j, dtype=np.complex64), 1e30, 1e30)
        mw.spectrum.set_markers([])
        mw.spectrum.set_markers([NAN, 1e9])
        mw.spectrum.reset_splitter()
        qapp.processEvents()

    def test_control_panel_extreme_inputs_no_crash(self, mw, qapp):
        mw.control_panel.set_frequency_hz(-1e9)
        mw.control_panel.set_frequency_hz(1e30)
        mw.control_panel.set_sample_rate(1e30)
        mw.control_panel.set_sample_rate(-2.4e6)
        mw.control_panel.set_vfo_bandwidth(NAN)
        mw.control_panel.set_volume(10 ** 9)
        qapp.processEvents()
        # 负/超大频率必须被夹进合法区间，不得漏出去
        assert 10_000.0 <= mw.control_panel._freq_hz <= 6.0e9

    def test_huge_text_does_not_crash(self, mw, qapp):
        mw.statusBar().showMessage("A" * 200_000, 10)
        mw.status_freq.setText("F" * 200_000)
        mw.dock_freq_label.setText("D" * 200_000)
        qapp.processEvents()
        assert mw.status_freq.text().startswith("FFF")


# ===========================================================================
# 4) NaN 必须走空态，不得被伪造成真值
# ===========================================================================
class TestNanIsEmptyNotFabricated:

    def test_dbfs_to_smeter_nan_returns_dash(self):
        """回归钉扎：修复前 int(round(nan)) 抛 ValueError，整条 S-meter 刷新被打断。"""
        from status_panel import _dbfs_to_smeter

        assert _dbfs_to_smeter(NAN) == "—"
        assert _dbfs_to_smeter(INF) == "—"
        assert _dbfs_to_smeter(-INF) == "—"
        assert _dbfs_to_smeter(None) == "—"
        # 有效值不受影响（口径不变，不放宽比较）
        assert _dbfs_to_smeter(-73.0) == "S9 +0 dB"
        assert _dbfs_to_smeter(-127.0) == "S0"

    def test_status_panel_nan_dbfs_shows_empty(self, mw, qapp):
        mw.status_panel.update_signal_level(NAN)
        qapp.processEvents()
        assert mw.status_panel.rssi_value.text() == "—"
        assert mw.status_panel.smeter_value.text() == "—"
        assert mw.status_panel.level_bar.value() == 0, \
            "NaN 电平不得被夹成满刻度（会把空值伪装成爆表信号）"

    def test_control_panel_nan_dbfs_shows_empty(self, mw, qapp):
        mw.control_panel.update_signal_level(NAN)
        qapp.processEvents()
        assert mw.control_panel.smeter_label.text() == "--"
        assert mw.control_panel.smeter_bar.value() == \
            mw.control_panel.smeter_bar.minimum()

    def test_control_panel_nan_gain_keeps_previous(self, mw, qapp):
        """回归钉扎：修复前 int(max(0, min(49, nan))) == 49，NaN 增益被显示成满增益。"""
        mw.control_panel.set_gain(20.0)
        assert mw.control_panel.gain_slider.value() == 20, "增益意图应进滑杆"
        assert mw.control_panel.gain_val.text() == "—", "未连接时不许人造读数"
        mw.control_panel.set_gain(NAN)
        assert mw.control_panel.gain_slider.value() == 20, \
            "NaN 增益必须保持原滑杆值，绝不静默夹到 49 dB"
        assert mw.control_panel.gain_val.text() == "—"

    def test_control_panel_nan_frequency_keeps_previous(self, mw, qapp):
        """回归钉扎：修复前 max(FREQ_MIN, min(FREQ_MAX, nan)) == FREQ_MAX(6 GHz)。"""
        mw.control_panel.set_frequency_hz(98.5e6)
        assert mw.control_panel._freq_hz == 98.5e6
        mw.control_panel.set_frequency_hz(NAN)
        assert mw.control_panel._freq_hz == 98.5e6, \
            "NaN 频率必须保持原值，绝不静默夹到 6 GHz"


# ===========================================================================
# 5) 布局 / 面板身份一致性
# ===========================================================================
class TestPanelIdentityConsistency:

    def test_panel_registry_ids_all_ascii(self):
        """面板 id 是全仓布局落盘的身份键，必须全 ASCII（译文不得混进来）。"""
        from panel_registry import registry

        ids = registry().ids()
        assert ids, "注册表不得为空"
        for pid in ids:
            assert pid.isascii(), f"面板 id 含非 ASCII: {pid!r}"
            assert pid.strip() == pid and pid, f"面板 id 有空白/空串: {pid!r}"

    def test_dock_layout_hardcoded_ids_are_registered(self, qapp, tmp_path):
        """DockLayoutManager 里硬编码的面板 id 必须都在注册表里。

        静态扫源码里的字面量调用点（_raise_center_tab / _tab_key 比较）+ 动态取
        docks 属性，两头对拍；抓不到 id 视为正则失效（测试空转）直接判红。
        """
        import inspect
        import re

        import dock_layout_manager as dlm
        from layout_store import LayoutStore
        from panel_registry import registry

        known = set(registry().ids())
        src = inspect.getsource(dlm)
        hardcoded = set(re.findall(
            r'_raise_center_tab\(\s*"([A-Za-z_][A-Za-z0-9_]*)"', src))
        hardcoded |= set(re.findall(
            r'_tab_key\([^)]*\)\s*==\s*"([A-Za-z_][A-Za-z0-9_]*)"', src))
        assert hardcoded, "没抓到任何硬编码 id（正则失效，测试会空转）"
        assert hardcoded <= known, \
            f"硬编码 id 未注册: {sorted(hardcoded - known)}"

        class _Stub:
            control_dock = object()
            status_dock = object()
            ai_dock = object()

        mgr = dlm.DockLayoutManager(
            _Stub(), store=LayoutStore(path=str(tmp_path / "layouts.json")))
        dock_ids = set(mgr.docks)
        assert dock_ids, "docks 属性没取到任何 dock"
        assert dock_ids <= known, f"dock id 未注册: {sorted(dock_ids - known)}"

    def test_builtin_layout_names_are_not_panel_ids(self):
        """内置布局显示名是用户可见译文，绝不能当面板 id 用（切语言即失效）。"""
        from layout_store import BUILTIN_LAYOUTS
        from panel_registry import registry

        known = set(registry().ids())
        assert not (set(BUILTIN_LAYOUTS) & known), \
            "内置布局名与面板 id 撞名，身份会混淆"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
