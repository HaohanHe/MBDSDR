# SPDX-License-Identifier: MIT
"""桌面「多设备网关」对话框（M2.1b）：显式开关 + 配对码 + 名册。

不变量：
1. 默认回环；只有主机下拉选到非 127.0.0.1 才向内核传 allow_lan。
2. 关闭/停止对话框必须真的停掉监听（不留下无人看管的端口）。
3. 未设站址仍可启动，但状态栏明说 /panorama 会 500（不拿示例站顶替）。
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "desktop"))

from mbdsdr_ai.device_gateway import PairingRegistry  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _registry():
    codes = iter(["111111", "222222", "333333"])
    tokens = iter(["t1", "t2", "t3"])
    return PairingRegistry(code_factory=lambda: next(codes, "999999"),
                           token_factory=lambda: next(tokens, "tX"))


def _station(lat=45.0, lon=120.0, alt=10.0):
    return lambda: (lat, lon, alt)


def _destroy_main_window(qapp, window):
    """测试里直接调 closeEvent 不等于 Qt close；显式回收整棵控件树。

    只调 close() 不会销毁无 WA_DeleteOnClose 的窗口。若把 MainWindow 留到
    模块末，conftest 会一次强删几十颗顶层弹件并处理排队 timer 事件，曾在
    此拆卸段触发 SIGSEGV。这里先执行真实运行期清理，再派发 DeferredDelete。
    """
    from PySide6.QtCore import QEvent
    try:
        window._release_runtime_resources()
    finally:
        window.close()
        window.deleteLater()
        qapp.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture(autouse=True)
def _no_main_window_left_after_test(qapp):
    """防止关闭用例把完整主窗留到模块末，演变成 Qt 批量拆卸崩溃。"""
    yield
    leftovers = []
    for widget in list(qapp.topLevelWidgets()):
        try:
            if widget.__class__.__name__ == "MainWindow":
                leftovers.append(widget)
        except RuntimeError:
            pass
    for widget in leftovers:
        _destroy_main_window(qapp, widget)
    assert not leftovers, (
        "用例结束后仍有 MainWindow 顶层对象；请在 finally 中恢复并执行真实"
        "资源回收，不能用恒真替身跳过 _release_runtime_resources")


def test_policy_checkboxes_have_visible_feedback(qapp):
    """运行策略勾选有真实接收者与可见反馈，不是只被启动时读值的死控件。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        assert "只读 15 分钟内缓存" in dlg.status.text()
        dlg.allow_live_check.click()
        assert dlg.allow_live_check.isChecked() is True
        assert "允许现采网络数据" in dlg.status.text()
        dlg.allow_live_check.click()
        assert dlg.allow_live_check.isChecked() is False
        assert "只读 15 分钟内缓存" in dlg.status.text()

        dlg.desktop_busy_check.click()
        assert dlg.desktop_busy_check.isChecked() is True
        assert "桌面 SDR 占用：是" in dlg.status.text()
        dlg.desktop_busy_check.click()
        assert dlg.desktop_busy_check.isChecked() is False
        assert "桌面 SDR 占用：否" in dlg.status.text()
    finally:
        dlg.close()


def test_start_stop_and_code(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        assert dlg._gateway is None
        dlg.start_gateway()
        assert dlg._gateway is not None
        assert dlg.code_label.text() == "111111"
        assert "127.0.0.1" in dlg.url_label.text()
        assert dlg.start_btn.isEnabled() is False
        assert dlg.stop_btn.isEnabled() is True
        dlg.stop_gateway()
        assert dlg._gateway is None
        assert dlg.code_label.text() == "—"
        assert dlg.table.rowCount() == 0
    finally:
        dlg.close()


def test_link_lines_show_sdr_and_gnss_from_status(qapp):
    """「SDR 和 GNSS 时刻都插着」在桌面也要看得见：两条链路线常显且同源。

    以前对话框只有「SDR 授权」与「频谱快照」，GNSS 连有没有定位都无处可查。
    这两行必须读 `/status` 的同一份提供者，启停时跟着变。
    """
    from device_gateway_dialog import DeviceGatewayDialog

    def runtime():
        return {
            "sdr": {"connected": True, "device": "RTL-SDR", "data_age_s": 6},
            "gnss": {"connected": True, "fix": True, "fix_age_s": 1.5,
                     "satellites": 9, "antenna": "open",
                     "time_source": "pps"},
        }

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              runtime_sources_provider=runtime)
    try:
        assert dlg.link_sdr_label.text() == "SDR 链路：—"
        assert dlg.link_gnss_label.text() == "GNSS 链路：—"
        dlg.start_gateway()
        sdr_line = dlg.link_sdr_label.text()
        gnss_line = dlg.link_gnss_label.text()
        assert "已连接" in sdr_line and "距上次数据 6 s" in sdr_line
        assert "定位有效" in gnss_line
        assert "天线开路（检查馈线与接头）" in gnss_line
        assert "时基 GNSS-PPS" in gnss_line
        dlg.stop_gateway()
        assert dlg.link_sdr_label.text() == "SDR 链路：—"
        assert dlg.link_gnss_label.text() == "GNSS 链路：—"
    finally:
        dlg.close()


def test_link_lines_report_reader_failure_instead_of_stale_state(qapp):
    """状态提供者抛错：两行都写清「未接入（原因）」，不显示上一帧冒充现在。"""
    from device_gateway_dialog import DeviceGatewayDialog

    def broken():
        raise RuntimeError("快照读不到")

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              runtime_sources_provider=broken)
    try:
        dlg.start_gateway()
        assert "未接入" in dlg.link_sdr_label.text()
        assert "RuntimeError" in dlg.link_sdr_label.text()
        assert "未接入" in dlg.link_gnss_label.text()
        assert "RuntimeError" in dlg.link_gnss_label.text()
    finally:
        dlg.stop_gateway()
        dlg.close()


def test_link_lines_show_why_not_connected(qapp):
    """「未连接」要带原因：口开着没数据 vs 真的没连、重连为什么一直失败。

    原因在库层与状态里都有（`gnss.port_error` / `sdr.reconnect.last_error`），
    但用户只看得见这两行；对话框不转述，等于链路在最后一米断掉。
    """
    from device_gateway_dialog import DeviceGatewayDialog

    def runtime():
        return {
            "sdr": {
                "connected": False,
                "reconnect": {"enabled": True, "attempts": 3,
                              "next_retry_in_s": 2,
                              "last_error": "OSError: 设备被占用"},
            },
            "gnss": {
                "connected": False,
                "port_error": ("串口 COM6 已打开，但 5 s 内没有收到任何数据："
                               "检查波特率/接线"),
                "time_source": "system",
            },
        }

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              runtime_sources_provider=runtime)
    try:
        dlg.start_gateway()
        sdr_line = dlg.link_sdr_label.text()
        gnss_line = dlg.link_gnss_label.text()
        assert "未连接" in sdr_line
        assert "重连第 3 次" in sdr_line
        assert "最近错误：OSError" in sdr_line
        assert "未连接" in gnss_line
        assert "串口 COM6 已打开" in gnss_line
        # 先说结论再说原因：句子不能读成「口开着」= 好消息。
        assert gnss_line.index("未连接") < gnss_line.index("串口 COM6 已打开")
    finally:
        dlg.stop_gateway()
        dlg.close()


def test_stop_failure_keeps_gateway_retryable_and_visible(qapp):
    """stop() 抛错时不能显示“已停止”并丢掉唯一句柄。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        real_stop = gw.stop

        def _fail_stop():
            raise OSError("listener busy")

        gw.stop = _fail_stop
        dlg.stop_gateway()

        assert dlg._gateway is gw
        assert dlg.stop_btn.isEnabled() is True
        assert "停止未完成" in dlg.status.text()
        assert "可能仍在运行" in dlg.status.text()
        assert "listener busy" in dlg.status.text()
        dlg._refresh_roster()
        assert "停止未完成" in dlg.status.text(), \
            "定时刷新名册不得覆盖停止失败原因"
        assert "listener busy" in dlg.status.text()

        stopped = []

        def _real_stop_and_record():
            stopped.append(True)
            real_stop()

        gw.stop = _real_stop_and_record
        dlg.stop_gateway()
        assert stopped == [True]
        assert dlg._gateway is None
        assert "网关已停止" in dlg.status.text()

        # 返回 False（线程仍 alive）同样不能清空句柄。
        dlg.start_gateway()
        gw = dlg._gateway
        real_stop = gw.stop

        def _half_stop():
            return False

        gw.stop = _half_stop
        assert dlg.stop_gateway() is False
        assert dlg._gateway is gw

        # 关窗走同一道门：停止失败时忽略关闭，成功后才接受。
        gw.stop = _fail_stop
        from PySide6.QtGui import QCloseEvent
        event = QCloseEvent()
        dlg.closeEvent(event)
        assert event.isAccepted() is False
        assert dlg._gateway is gw
        gw.stop = real_stop
        event = QCloseEvent()
        dlg.closeEvent(event)
        assert event.isAccepted() is True
        assert gw._thread is None
    finally:
        if dlg._gateway is not None:
            dlg._gateway.stop = real_stop
            try:
                real_stop()
            except OSError:
                pass
            dlg._gateway = None
        dlg.close()


def test_roster_and_rotation(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "镜头手机", "lens")
        assert paired["ok"] is True
        dlg._refresh_roster()
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 0).text() == "lens"
        assert dlg.table.item(0, 1).text() == "镜头手机"
        dlg.rotate_code()
        assert dlg.code_label.text() == "222222"
        # 旧码失效，新码可用
        assert gw.registry.pair("111111", "x", "lens")["ok"] is False
        assert gw.registry.pair("222222", "手持", "handheld")["ok"] is True
    finally:
        dlg.close()


def test_sky_provider_reaches_running_gateway(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    payload = {"ok": True, "schema": "mbdsdr.sky-view/1", "stars": []}
    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry(),
        sky_provider=lambda: payload)
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "浏览器", "handheld")
        status, raw, _ = gw.dispatch(
            "GET", "/sky", b"",
            {"Authorization": "Bearer " + paired["token"]})
        assert status == 200
        assert json.loads(raw) == payload
    finally:
        dlg.close()


def test_station_source_kind_never_fakes_gnss(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    def dialog(provider):
        return DeviceGatewayDialog(
            _station(), port=0, hosts=["127.0.0.1"],
            registry=_registry(), station_source_kind_provider=provider)

    cases = [
        (lambda: "gnss", "gnss"),
        (lambda: " MANUAL ", "manual"),
        (lambda: "preview", "none"),
        (lambda: None, "none"),
        (lambda: "config", "none"),
    ]
    for provider, expected in cases:
        dlg = dialog(provider)
        try:
            assert dlg._station_source_kind() == expected
        finally:
            dlg.close()

    def boom():
        raise RuntimeError("读来源失败")

    dlg = dialog(boom)
    try:
        # 读取失败也按 none：不能让头显把未知来源当成 GNSS。
        assert dlg._station_source_kind() == "none"
    finally:
        dlg.close()


def test_close_really_stops_listener(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    dlg.start_gateway()
    gw = dlg._gateway
    assert gw is not None
    dlg.close()
    assert dlg._gateway is None
    assert gw._server is None  # 监听已关闭


def test_without_station_starts_but_warns(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(lambda: (None, None, None), port=0,
                              hosts=["127.0.0.1"], registry=_registry())
    try:
        dlg.start_gateway()
        assert dlg._gateway is not None
        assert "还没有设置观测地点" in dlg.status.text()
        dlg._gateway.registry.pair("111111", "手机", "handheld")
        status, raw, _ = dlg._gateway.dispatch(
            "GET", "/panorama", b"", {"Authorization": "Bearer t1"})
        assert status == 500
        assert "未配置站址" in raw.decode("utf-8")
    finally:
        dlg.close()


def test_private_host_requires_allow_lan_path(qapp, monkeypatch):
    """下拉只有私有地址时才可能传 allow_lan；公网/通配不在候选里。"""
    from device_gateway_dialog import local_private_ips

    ips = local_private_ips()
    for ip in ips:
        import ipaddress
        assert ipaddress.ip_address(ip).is_private
        assert ip != "0.0.0.0"


def test_tle_file_enables_offline_passes(qapp, tmp_path):
    """选本地 TLE 后 /passes 可用；停网关再把 TLE 输入解锁。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    tle = tmp_path / "tle.txt"
    tle.write_text("\n".join([
        "ISS (ZARYA)",
        "1 25544U 98067A   24001.50000000  .00016717  00000-0  30303-3 0  9993",
        "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.49309023 42596",
    ]), encoding="utf-8")
    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.tle_edit.setText(str(tle))
        dlg.start_gateway()
        assert "passes 已启用" in dlg.status.text()
        assert dlg.tle_edit.isEnabled() is False
        assert dlg.tle_browse_btn.isEnabled() is False

        paired = dlg._gateway.registry.pair("111111", "头显", "headset")
        status, raw, _ = dlg._gateway.dispatch(
            "GET", "/passes", b"",
            {"Authorization": "Bearer " + paired["token"]})
        assert status == 200
        data = json.loads(raw)
        assert data["schema"] == "mbdsdr.sat-passes/1"
        # `count` 是窗口内总数，`returned` 才是这次带回的条数（截断上限 3）。
        # 旧断言「count == len(passes)」在窗口里恰有 4 条过境时必红——那是把
        # 截断当成了总数，属于测试自身的假设错误，不是信封错。
        assert data["returned"] == len(data["passes"]) <= 3
        assert data["count"] >= data["returned"] >= 1
        assert data["station"]["lat_deg"] == 45.0

        dlg.stop_gateway()
        assert dlg.tle_edit.isEnabled() is True
    finally:
        dlg.close()


def test_without_tle_file_passes_is_503(qapp):
    """TLE 留空时 /passes 明确 503，不拿假过境顶替。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        assert "passes 未启用" in dlg.status.text()
        paired = dlg._gateway.registry.pair("111111", "手机", "handheld")
        status, raw, _ = dlg._gateway.dispatch(
            "GET", "/passes", b"",
            {"Authorization": "Bearer " + paired["token"]})
        assert status == 503
        assert '"passes_unavailable"' in raw.decode("utf-8")
    finally:
        dlg.close()


def test_main_window_wires_gateway_action(monkeypatch):
    """主窗口真实构造网关对话框，注入站址/频谱/运行时来源并复用同一实例。"""
    import sys
    import types

    from main_window import MainWindow

    shown = []
    constructed = []

    class FakeDialog:
        def __init__(self, station, parent, **providers):
            constructed.append((station, parent, providers))
            self.shown = 0

        def show(self):
            self.shown += 1
            shown.append(self)

        def raise_(self):
            pass

        def activateWindow(self):
            pass

    module = types.ModuleType("device_gateway_dialog")
    module.DeviceGatewayDialog = FakeDialog
    monkeypatch.setitem(sys.modules, "device_gateway_dialog", module)

    def station():
        return (45.0, 120.0, 10.0)

    def spectrum():
        return None

    def runtime():
        return {}

    def busy():
        return False

    def sky():
        return {"ok": True}

    def source_kind():
        return "gnss"

    stub = types.SimpleNamespace(
        _device_gateway_dialog=None,
        _device_station_triplet=station,
        _device_spectrum_frame=spectrum,
        _device_runtime_sources=runtime,
        _device_sky_view=sky,
        _device_sdr_busy=busy,
        _device_station_source_kind=source_kind,
        _sdr_arbitration_lock=object())
    MainWindow._open_device_gateway(stub)
    MainWindow._open_device_gateway(stub)

    assert len(constructed) == 1
    got_station, parent, providers = constructed[0]
    assert got_station is station
    assert parent is stub
    assert providers["spectrum_frame_provider"] is spectrum
    assert providers["runtime_sources_provider"] is runtime
    assert providers["sky_provider"] is sky
    assert providers["desktop_sdr_busy_provider"] is busy
    assert providers["station_source_kind_provider"] is source_kind
    assert providers["sdr_arbitration_lock"] is stub._sdr_arbitration_lock
    assert stub._device_gateway_dialog.shown == 2
    assert shown == [stub._device_gateway_dialog] * 2


def test_main_window_close_stops_gateway_and_fail_closed(qapp, isolated_profile,
                                                          monkeypatch):
    """主窗退出不能把独立网关对话框和 HTTP 线程留在后台。"""
    from PySide6.QtGui import QCloseEvent
    import main_window as mw

    window = mw.MainWindow()
    disconnected = []
    warnings = []

    class _GatewayDialog:
        def __init__(self):
            self.stop_result = False
            self.stop_calls = 0
            self.close_calls = 0

        def stop_gateway(self):
            self.stop_calls += 1
            return self.stop_result

        def close(self):
            self.close_calls += 1
            return True

    dlg = _GatewayDialog()
    window._device_gateway_dialog = dlg
    monkeypatch.setattr(window, "_stop_satellite_tracking", lambda: None)
    monkeypatch.setattr(window, "_save_window_state", lambda: None)
    monkeypatch.setattr(window, "_save_gui_config", lambda: None)
    monkeypatch.setattr(window, "_disconnect",
                        lambda: disconnected.append(True))
    # 不替换真实资源回收：否则模块末会留下 MainWindow 的定时器、事件过滤器
    # 与全局总线/面板引用，在批量 deleteLater 时形成偶发 Qt 拆卸崩溃。
    monkeypatch.setattr(
        mw.QMessageBox, "warning",
        lambda *args, **kwargs: warnings.append(args))

    try:
        event = QCloseEvent()
        window.closeEvent(event)
        assert event.isAccepted() is False
        assert dlg.stop_calls == 1
        assert dlg.close_calls == 0
        assert disconnected == [], "网关仍可能监听时不得继续退出并断开现场"
        assert warnings and "网关" in warnings[0][1]

        dlg.stop_result = True
        event = QCloseEvent()
        window.closeEvent(event)
        assert event.isAccepted() is True
        assert dlg.stop_calls == 2
        assert dlg.close_calls == 1, "停止成功后还必须关闭对话框及其定时器"
        assert disconnected == [True]
    finally:
        window._device_gateway_dialog = None
        try:
            window._teardown_connection()
        finally:
            _destroy_main_window(qapp, window)


def test_main_window_close_with_real_gateway_stops_http(qapp, isolated_profile,
                                                        monkeypatch):
    """主窗真实关闭路径要走到 HTTP server/thread，不只调用一个停止替身。"""
    from PySide6.QtGui import QCloseEvent
    import main_window as mw
    from device_gateway_dialog import DeviceGatewayDialog

    window = mw.MainWindow()
    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    dlg.start_gateway()
    gw = dlg._gateway
    assert gw is not None
    window._device_gateway_dialog = dlg
    monkeypatch.setattr(window, "_stop_satellite_tracking", lambda: None)
    monkeypatch.setattr(window, "_save_window_state", lambda: None)
    monkeypatch.setattr(window, "_save_gui_config", lambda: None)
    monkeypatch.setattr(window, "_disconnect", lambda: None)

    try:
        event = QCloseEvent()
        window.closeEvent(event)
        assert event.isAccepted() is True
        assert gw._server is None
        assert gw._thread is None
        assert dlg._gateway is None
        assert dlg._timer.isActive() is False, "关闭后刷新定时器不得继续空转"
    finally:
        if dlg._gateway is not None:
            dlg.stop_gateway()
        window._device_gateway_dialog = None
        try:
            window._teardown_connection()
        finally:
            _destroy_main_window(qapp, window)


def test_main_window_close_refuses_unknown_sdr_close(qapp, isolated_profile,
                                                       monkeypatch):
    """SDR 关闭结果未知时，主窗不能 accept 并失去窗内重试入口。"""
    from PySide6.QtGui import QCloseEvent
    import main_window as mw

    class _CloseFails:
        def __init__(self):
            self.fail_close = True

        def disconnect(self):
            if self.fail_close:
                raise OSError("USB close unconfirmed")

    window = mw.MainWindow()
    backend = _CloseFails()
    window._active_sdr_backend = backend
    monkeypatch.setattr(window, "_stop_satellite_tracking", lambda: None)
    monkeypatch.setattr(window, "_save_window_state", lambda: None)
    monkeypatch.setattr(window, "_save_gui_config", lambda: None)
    warnings = []
    monkeypatch.setattr(
        mw.QMessageBox, "warning",
        lambda *args, **kwargs: warnings.append(args))

    try:
        event = QCloseEvent()
        window.closeEvent(event)
        assert event.isAccepted() is False
        assert backend in window._sdr_disconnect_unknown.values()
        assert warnings and "SDR" in warnings[0][1]

        backend.fail_close = False
        retry_event = QCloseEvent()
        window.closeEvent(retry_event)
        assert retry_event.isAccepted() is True
        assert not window._sdr_disconnect_unknown
    finally:
        backend.fail_close = False
        window._retry_sdr_disconnects()
        window._active_sdr_backend = None
        _destroy_main_window(qapp, window)


def test_main_window_close_refuses_live_connect_worker(qapp, isolated_profile,
                                                        monkeypatch):
    """后台 connect 未退出时，主窗不得 accept 并跳过迟到句柄清理。"""
    import threading
    from PySide6.QtGui import QCloseEvent
    import main_window as mw

    release_worker = threading.Event()
    entered = threading.Event()

    def _worker():
        entered.set()
        release_worker.wait(30.0)

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    assert entered.wait(1.0)

    window = mw.MainWindow()
    # MainWindow 初始化会重置连接状态，必须在构造后安装本次在途 worker。
    window._connect_worker = worker
    window._connect_in_flight = True
    assert window._connect_worker_alive() is True
    disconnected = []
    monkeypatch.setattr(window, "_stop_satellite_tracking", lambda: None)
    monkeypatch.setattr(window, "_disconnect",
                        lambda: disconnected.append(True))
    warnings = []
    monkeypatch.setattr(
        mw.QMessageBox, "warning",
        lambda *args, **kwargs: warnings.append(args))
    try:
        event = QCloseEvent()
        window.closeEvent(event)
        assert event.isAccepted() is False
        assert disconnected == []
        assert warnings and "连接" in warnings[0][1]
    finally:
        release_worker.set()
        worker.join(2.0)
        window._connect_in_flight = False
        window._connect_worker = None
        _destroy_main_window(qapp, window)


def test_eyepiece_identification_line(qapp):
    """目镜识别结果单独一行显示，不并进融合位姿。"""
    import json
    import time

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        lens = gw.registry.pair("111111", "镜头手机", "lens")
        eye = gw.registry.pair("111111", "目镜手机", "eyepiece")
        dlg._refresh_roster()
        assert dlg.eye_id_label.text() == "目镜识别：—"

        now = time.time()
        for paired, role, extra in [
            (lens, "lens", {}),
            (eye, "eyepiece", {"identification": {
                "name": "织女一", "hip": 91262, "separation_deg": 0.35}}),
        ]:
            body = {
                "schema": "sky-pose/1",
                "source": paired["device"]["id"],
                "role": role,
                "t_utc": now,
                "az_deg": 100.0,
                "alt_deg": 40.0,
                "accuracy_deg": 2.0,
                "roll_deg": 0.0,
                **extra,
            }
            status, raw, _ = gw.dispatch(
                "POST", "/pose", json.dumps(body).encode(),
                {"Authorization": "Bearer " + paired["token"]})
            assert status == 200, raw

        dlg._refresh_roster()
        text = dlg.eye_id_label.text()
        assert text.startswith("目镜识别：")
        assert "织女一" in text
        assert "HIP 91262" in text
        assert "角距 0.35°" in text
    finally:
        dlg.close()


def test_fuse_label_shows_weighted_pose_and_reason(qapp):
    """对话框把 lens+eyepiece 两条真实上报喂 fuse，显示加权结果与不可用原因。"""
    import json
    import time

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        lens = gw.registry.pair("111111", "镜头手机", "lens")
        eye = gw.registry.pair("111111", "目镜手机", "eyepiece")
        dlg._refresh_roster()
        # 还没位姿：如实说不可用，并带原因，不显示猜测朝向。
        assert "不可用" in dlg.fuse_label.text()
        assert "observations 为空" in dlg.fuse_label.text()

        now = time.time()
        rows = [
            (lens, "lens", 100.0, 40.0, 4.0),
            (eye, "eyepiece", 110.0, 44.0, 1.0),
        ]
        for paired, role, az, alt, acc in rows:
            body = {
                "schema": "sky-pose/1",
                "source": paired["device"]["id"],
                "role": role,
                "t_utc": now,
                "az_deg": az,
                "alt_deg": alt,
                "accuracy_deg": acc,
                "roll_deg": 0.0,
            }
            status, raw, _ = gw.dispatch(
                "POST", "/pose", json.dumps(body).encode(),
                {"Authorization": "Bearer " + paired["token"]})
            assert status == 200, raw

        dlg._refresh_roster()
        text = dlg.fuse_label.text()
        assert text.startswith("融合位姿：方位")
        assert "多机融合" in text
        assert "2 条观测" in text
        # 精度加权：目镜 1° 权重大，融合方位更靠近 110°。
        az_text = text.split("方位 ")[1].split("°")[0]
        assert 105.0 < float(az_text) < 110.0
    finally:
        dlg.close()


def test_poses_label_lists_each_device(qapp):
    """对话框逐设备列出位姿；目镜识别跟在行尾，不并入粗指向。"""
    import json
    import time

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        lens = gw.registry.pair("111111", "镜头手机", "lens")
        eye = gw.registry.pair("111111", "目镜手机", "eyepiece")
        dlg._refresh_roster()
        assert dlg.poses_label.text() == "逐设备位姿：—"

        now = time.time()
        lens_body = {
            "schema": "sky-pose/1", "source": lens["device"]["id"],
            "role": "lens", "t_utc": now, "az_deg": 100.0,
            "alt_deg": 40.0, "accuracy_deg": 4.0, "roll_deg": 0.0,
        }
        eye_body = {
            "schema": "sky-pose/1", "source": eye["device"]["id"],
            "role": "eyepiece", "t_utc": now, "az_deg": 110.0,
            "alt_deg": 44.0, "accuracy_deg": 1.0, "roll_deg": 0.0,
            "identification": {"name": "织女一", "hip": 91262,
                               "separation_deg": 0.35},
        }
        for paired, body in ((lens, lens_body), (eye, eye_body)):
            status, raw, _ = gw.dispatch(
                "POST", "/pose", json.dumps(body).encode(),
                {"Authorization": "Bearer " + paired["token"]})
            assert status == 200, raw

        dlg._refresh_roster()
        text = dlg.poses_label.text()
        assert text.startswith("逐设备位姿：")
        lines = text.split("\n")
        assert len(lines) == 2, text
        # recent_poses 按 role 排序：eyepiece 在 lens 之前。
        assert "目镜·方位 110.0° 高度 44.0° ±1.0°" in lines[0]
        assert "织女一 HIP 91262 0.35°" in lines[0]
        assert "镜头·方位 100.0° 高度 40.0° ±4.0°" in lines[1]
        # 识别只跟在目镜一行，不混进镜头行。
        assert "织女一" not in lines[1]
    finally:
        dlg.close()


def test_invalid_rtl_tcp_blocks_start(qapp):
    """rtl_tcp 写法非法时不启动网关，状态栏给具体原因。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.sdr_edit.setText("127.0.0.1")
        dlg.start_gateway()
        assert dlg._gateway is None
        assert "rtl_tcp 地址必须是 HOST:PORT" in dlg.status.text()
        assert "网关未启动" in dlg.status.text()
    finally:
        dlg.close()


def test_sdr_lease_label_and_desktop_busy_refusal(qapp):
    """填 rtl_tcp 后：状态行/标签显示空闲与占用；桌面自报占用拒绝新授权。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        assert "SDR 授权已启用" in dlg.status.text()
        assert dlg.sdr_edit.isEnabled() is False
        assert dlg.desktop_busy_check.isEnabled() is False
        assert dlg.sdr_label.text().startswith("SDR 授权：空闲")
        assert "127.0.0.1:1234" in dlg.sdr_label.text()

        status, raw, _ = gw.dispatch("GET", "/health", b"", {})
        assert status == 200
        assert json.loads(raw)["sdr_lease"] is True

        headset = gw.registry.pair("111111", "头显", "headset")
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease", json.dumps({"purpose": "直连频谱"}).encode(),
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 200, raw
        dlg._refresh_roster()
        text = dlg.sdr_label.text()
        assert "头显" in text and "占用中" in text

        # 桌面自报占用后，另一台头显申请被拒（503），标签也标注暂停签发。
        dlg.desktop_busy_check.setChecked(True)
        second = gw.registry.pair("111111", "头显2", "headset")
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease", b"",
            {"Authorization": "Bearer " + second["token"]})
        assert status == 503
        assert json.loads(raw)["error"] == "sdr_busy_desktop"
        dlg._refresh_roster()
        assert "暂停签发" in dlg.sdr_label.text()

        dlg.stop_gateway()
        assert dlg.sdr_edit.isEnabled() is True
        assert dlg.sdr_label.text() == "SDR 授权：—"
    finally:
        dlg.close()


def test_live_desktop_backend_blocks_new_sdr_lease(qapp):
    """生产占用提供者必须否决新租约，不能依赖人工勾选框。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    state = {"connected": False}
    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry(),
        desktop_sdr_busy_provider=lambda: state["connected"])
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")
        dlg.start_gateway()
        gw = dlg._gateway
        headset = gw.registry.pair("111111", "头显", "headset")

        state["connected"] = True
        assert dlg.desktop_busy_check.isChecked() is False
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease/v2", b"",
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 503
        assert json.loads(raw)["error"] == "sdr_busy_desktop"
        assert gw.sdr_leases.status()["active"] is False
        dlg._refresh_roster()
        assert "桌面占用" in dlg.sdr_label.text()

        state["connected"] = False
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease/v2", b"",
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 200, raw
    finally:
        dlg.close()


def test_unknown_desktop_backend_state_fails_closed(qapp):
    """占用状态读取失败时不得签发新租约。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    def broken():
        raise RuntimeError("backend status unavailable")

    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry(),
        desktop_sdr_busy_provider=broken)
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")
        dlg.start_gateway()
        gw = dlg._gateway
        headset = gw.registry.pair("111111", "头显", "headset")
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease/v2", b"",
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 503
        assert json.loads(raw)["error"] == "sdr_busy_unknown"
        assert gw.sdr_leases.status()["active"] is False
    finally:
        dlg.close()


def test_stop_retains_active_lease_until_expiry(qapp):
    """停机只停监听，未到期租约仍阻塞桌面连接并可在重启后继续释放。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry())
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")
        dlg.start_gateway()
        gw = dlg._gateway
        headset = gw.registry.pair("111111", "头显", "headset")
        status, raw, _ = gw.dispatch(
            "POST", "/sdr/lease/v2", b"",
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 200, raw
        lease_id = json.loads(raw)["lease"]["lease_id"]

        dlg.stop_gateway()
        retained = dlg.sdr_lease_status()
        assert retained["active"] is True
        assert retained["lease"]["lease_id"] == lease_id

        dlg.start_gateway()
        restarted = dlg._gateway
        assert restarted.sdr_leases.status()["lease"]["lease_id"] == lease_id
        status, raw, _ = restarted.dispatch(
            "POST", "/sdr/release/v2",
            json.dumps({"lease_id": lease_id}).encode(),
            {"Authorization": "Bearer " + headset["token"]})
        assert status == 200, raw
        assert dlg.sdr_lease_status()["active"] is False
    finally:
        dlg.close()


def test_status_endpoint_from_dialog(qapp):
    """/status 合并真实硬件快照与租约配置，且不暴露 GNSS 坐标。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    snapshot = {
        "sdr": {
            "connected": True,
            "device": "RTL-SDR",
            "stalled": False,
            "last_read_reason": "",
            "last_update_utc": "2026-11-26T06:00:00Z",
            "reconnect": {"enabled": True, "attempts": 0},
            "reason": "",
        },
        "gnss": {
            "connected": True,
            "port": "COM10",
            "fix": True,
            "lat_deg": 45.0,
            "lon_deg": 120.0,
            "satellites": 8,
            "hdop": 0.8,
            "antenna": "ok",
            "last_update_utc": "2026-11-26T06:00:01Z",
            "reason": "GNSS 已连接且定位有效",
        },
    }
    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry(),
        runtime_sources_provider=lambda: snapshot,
        station_source_kind_provider=lambda: "gnss")
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "手机", "handheld")
        status, raw, _ = gw.dispatch(
            "GET", "/status", b"",
            {"Authorization": "Bearer " + paired["token"]})
        assert status == 200
        data = json.loads(raw)
        assert data["schema"] == "mbdsdr.desktop-status/1"
        assert data["authority"] == "desktop"
        assert data["station"] == {
            "lat_deg": 45.0, "lon_deg": 120.0, "alt_m": 10.0,
            # 对话框把 GNSS 来源注入 /status，手机端据此不把手填读成定位。
            "source_kind": "gnss"}
        assert data["sdr"]["rtl_tcp"] == {"host": "127.0.0.1", "port": 1234}
        assert data["sdr"]["lease_active"] is False
        assert data["sdr"]["connected"] is True
        assert "dongle_probed" not in data["sdr"]
        assert data["gnss"]["fix"] is True
        assert "lat_deg" not in data["gnss"]
        assert "lon_deg" not in data["gnss"]
        assert data["missing"] == []
    finally:
        dlg.close()


def test_station_source_kind_follows_runtime_changes(qapp):
    """运行中换站址来源（GNSS/手填）：/panorama 与 /status 都要跟着变。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    kind = {"value": "manual"}
    dlg = DeviceGatewayDialog(
        _station(), port=0, hosts=["127.0.0.1"], registry=_registry(),
        station_source_kind_provider=lambda: kind["value"])
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "手机", "handheld")
        headers = {"Authorization": "Bearer " + paired["token"]}

        status, raw, _ = gw.dispatch("GET", "/panorama", b"", headers)
        assert status == 200, raw
        assert json.loads(raw)["site"]["source_kind"] == "manual"

        kind["value"] = "gnss"
        status, raw, _ = gw.dispatch("GET", "/panorama", b"", headers)
        assert status == 200, raw
        assert json.loads(raw)["site"]["source_kind"] == "gnss"

        status, raw, _ = gw.dispatch("GET", "/status", b"", headers)
        assert status == 200, raw
        assert json.loads(raw)["station"]["source_kind"] == "gnss"

        kind["value"] = "preview"        # 示例站：客户端必须读成「来源未知」
        status, raw, _ = gw.dispatch("GET", "/status", b"", headers)
        assert json.loads(raw)["station"]["source_kind"] == "none"
    finally:
        dlg.close()


def test_spectrum_endpoint_from_dialog(qapp):
    """/spectrum 只转桌面当前帧：没帧 503，有帧给只读快照。"""
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    live = {"frame": None}
    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              spectrum_frame_provider=lambda: live["frame"])
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "头显", "headset")
        headers = {"Authorization": "Bearer " + paired["token"]}

        status, raw, _ = gw.dispatch("GET", "/spectrum", b"", headers)
        assert status == 503
        assert json.loads(raw)["error"] == "spectrum_unavailable"

        live["frame"] = {
            "center_freq_hz": 100e6,
            "sample_rate_hz": 1e6,
            "fft_size": 2,
            "powers_db": [-90.0, -30.0],
            "source": "live",
        }
        status, raw, _ = gw.dispatch("GET", "/spectrum", b"", headers)
        assert status == 200
        data = json.loads(raw)
        assert data["schema"] == "mbdsdr.spectrum-snapshot/1"
        assert data["readonly"] is True and data["realtime"] is False
        assert data["bins"] == 2
        assert data["peak_freq_hz"] == 100.25e6
        assert data["powers_db"] == [-90.0, -30.0]
    finally:
        dlg.close()


def test_spectrum_label_reflects_frame_source(qapp):
    """桌面状态行如实反映 /spectrum 有没有帧，不造假帧。"""
    from device_gateway_dialog import DeviceGatewayDialog

    live = {"frame": None}
    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              spectrum_frame_provider=lambda: live["frame"])
    try:
        dlg._refresh_spectrum_label()
        assert "无帧" in dlg.spectrum_label.text()

        live["frame"] = {
            "center_freq_hz": 100e6,
            "sample_rate_hz": 1e6,
            "fft_size": 2,
            "powers_db": [-90.0, -20.0],
        }
        dlg._refresh_spectrum_label()
        text = dlg.spectrum_label.text()
        assert "SDR 在收" in text
        assert "2 bin" in text
        assert "帧龄 未知" in text
    finally:
        dlg.close()


def test_spectrum_label_without_provider(qapp):
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg._refresh_spectrum_label()
        assert "未接入" in dlg.spectrum_label.text()
    finally:
        dlg.close()


def test_status_without_station_marks_missing(qapp):
    import json

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(lambda: (None, None, None), port=0,
                              hosts=["127.0.0.1"], registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        paired = gw.registry.pair("111111", "手机", "handheld")
        status, raw, _ = gw.dispatch(
            "GET", "/status", b"",
            {"Authorization": "Bearer " + paired["token"]})
        assert status == 200
        data = json.loads(raw)
        assert data["station"] is None
        assert "station" in data["missing"]
        assert "sdr" in data["missing"]  # rtl_tcp 留空
    finally:
        dlg.close()


def test_desktop_busy_forced_snapshot_is_thread_safe(qapp):
    """网关 HTTP 线程只读普通 bool，不得跨线程访问 QCheckBox。"""
    import threading

    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.desktop_busy_check.setChecked(True)
        assert dlg._desktop_busy_forced is True

        original = dlg.desktop_busy_check.isChecked

        def _boom():
            raise RuntimeError("QCheckBox 被跨线程读取")

        dlg.desktop_busy_check.isChecked = _boom
        result = {}

        def worker():
            try:
                result["value"] = dlg._desktop_sdr_busy()
            except Exception as exc:  # noqa: BLE001
                result["error"] = exc

        try:
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(timeout=5)
        finally:
            dlg.desktop_busy_check.isChecked = original

        assert "error" not in result, result.get("error")
        assert result["value"] is True
    finally:
        dlg.close()


def test_stop_while_lease_requests_run_keeps_snapshot_and_releases_listener(qapp):
    """并发申请 SDR 租约时停止网关：线程只读快照，停止后不留监听/线程。

    这是「Qt/网关混合进程 stop() 原生冲突」线索的重复复跑：租约端点在工作
    线程里调用桌面占用回调，旧实现会跨线程读 QCheckBox；现在只读普通 bool。
    """
    import threading

    from device_gateway_dialog import DeviceGatewayDialog

    calls = []

    def _busy():
        calls.append(threading.current_thread().name)
        return False

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(),
                              desktop_sdr_busy_provider=_busy)
    try:
        dlg.sdr_edit.setText("127.0.0.1:1234")  # 启用 /sdr/lease
        dlg.desktop_busy_check.setChecked(False)
        for _ in range(3):
            dlg.start_gateway()
            gw = dlg._gateway
            assert gw is not None
            paired = gw.registry.pair(dlg.code_label.text(), "并发头显", "headset")
            assert paired["ok"] is True, paired
            headers = {"Authorization": "Bearer " + paired["token"]}
            errors = []
            barrier = threading.Barrier(9)

            def worker():
                try:
                    barrier.wait(timeout=5)
                    for _ in range(5):
                        status, _raw, _ctype = gw.dispatch(
                            "POST", "/sdr/lease", b"{}", headers)
                        assert status in (200, 201, 409, 503), status
                except Exception as exc:  # noqa: BLE001 - 统一收集后断言
                    errors.append(exc)

            threads = [threading.Thread(target=worker, name=f"lease-{i}")
                       for i in range(8)]
            for t in threads:
                t.start()
            barrier.wait(timeout=5)
            assert dlg.stop_gateway() is True
            for t in threads:
                t.join(timeout=5)
            assert all(not t.is_alive() for t in threads)
            assert errors == [], errors
            assert gw._server is None and gw._thread is None
            assert calls, "桌面占用回调没有被租约端点调用（用例没打到目标路径）"
    finally:
        if dlg._gateway is not None:
            dlg.stop_gateway()
        dlg.close()


def test_latest_capture_is_previewed_then_cleared_on_stop(qapp):
    """手机捕获帧在网关对话框可见；停止后不留旧图。"""
    import hashlib

    from PySide6.QtCore import QBuffer
    from PySide6.QtGui import QColor, QPixmap

    from device_gateway_dialog import DeviceGatewayDialog

    pix = QPixmap(2, 2)
    pix.fill(QColor("#336699"))
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    assert pix.save(buf, "PNG")
    raw = bytes(buf.data())
    assert raw

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry())
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        paired = gw.registry.pair(dlg.code_label.text(), "镜头手机", "lens")
        assert paired["ok"] is True
        gw._store_capture({
            "frame_id": "frame-1",
            "captured_at_utc": 1.0,
            "image": {
                "mime": "image/png",
                "_frame_bytes": raw,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "width_px": 2,
                "height_px": 2,
            },
        }, paired["device"]["id"])

        dlg._refresh_roster()
        shown = dlg.capture_label.pixmap()
        assert shown is not None and not shown.isNull()
        assert dlg.capture_label.text() == ""
        assert "frame-1" in dlg.capture_label.toolTip()

        dlg.stop_gateway()
        assert dlg.capture_label.pixmap() is None or \
            dlg.capture_label.pixmap().isNull()
        assert dlg.capture_label.text() == "最近观测帧：—"
    finally:
        if dlg._gateway is not None:
            dlg.stop_gateway()
        dlg.close()


def test_lan_host_status_mentions_udp_discovery(qapp):
    """选私有/非回环 127.0.0.2 时：开启 allow_lan 与 UDP 发现，状态栏告知手机怎么发现。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.2"],
                              registry=_registry(), discovery_port=0)
    dlg.show()
    dlg.host_combo.setCurrentText("127.0.0.2")
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        assert gw.discovery is not None, "allow_lan 时发现应答器应随网关启动"
        assert gw.discovery.port and gw.discovery.port != 8772
        text = dlg.status.text()
        assert "局域网发现已开启" in text
        assert f"UDP {gw.discovery.port}" in text
        assert "发现电脑（局域网）" in text
        assert "仍需输入配对码" in text
    finally:
        dlg.stop_gateway()
        dlg.close()


def test_loopback_host_status_does_not_claim_lan_discovery(qapp):
    """默认回环：不开启局域网发现，状态栏不宣称发现已开启。"""
    from device_gateway_dialog import DeviceGatewayDialog

    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(), discovery_port=0)
    dlg.show()
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        assert gw.discovery is None
        text = dlg.status.text()
        assert "局域网发现已开启" not in text
    finally:
        dlg.stop_gateway()
        dlg.close()


def test_headset_command_panel_exports_operator_env_and_enqueues(qapp):
    """网关启动后把 URL+operator token 交给同进程 Agent 工具，并能发头显指令。"""
    import time
    import uuid

    from device_gateway_dialog import DeviceGatewayDialog
    from mbdsdr_ai.headset_command import COMMAND_SCHEMA
    from mbdsdr_ai.headset_tools import HeadsetCommandTools

    keys = ("MBDSDR_DEVICE_GATEWAY_URL", "MBDSDR_HEADSET_OPERATOR_TOKEN",
            "MBDSDR_DEVICE_OPERATOR_TOKEN")
    saved = {k: os.environ.pop(k, None) for k in keys}
    # 模拟桌面主窗：Agent 在网关启动之前就构造好工具（当时 env 为空）。
    tools = HeadsetCommandTools(gateway_url="", operator_token="")
    dlg = DeviceGatewayDialog(_station(), port=0, hosts=["127.0.0.1"],
                              registry=_registry(), discovery_port=0)
    dlg.show()
    try:
        dlg.start_gateway()
        gw = dlg._gateway
        assert gw is not None
        # 1) env 已导出（token 不显示在界面上，只在进程内）。
        assert os.environ.get("MBDSDR_DEVICE_GATEWAY_URL", "").startswith("http://")
        assert os.environ.get("MBDSDR_HEADSET_OPERATOR_TOKEN") == gw.command_operator_token
        assert gw.command_operator_token not in dlg.command_label.text()
        assert gw.command_operator_token not in dlg.status.text()
        # 2) 面板发送一条无需参数的指令 → 权威队列收到。
        dlg.cmd_action.setCurrentIndex(
            dlg.cmd_action.findData("headset.open_workbench"))
        dlg.cmd_send.click()
        events = gw.headset_commands.audit()
        assert any(ev.get("event") == "queued"
                   and ev.get("action") == "headset.open_workbench"
                   for ev in events)
        assert "headset.open_workbench" in dlg.command_label.text()
        # 2b) 校验失败提示在 2 秒轮询刷新后仍保留（不被最近指令盖掉）。
        dlg.cmd_action.setCurrentIndex(
            dlg.cmd_action.findData("headset.point_target"))
        dlg.cmd_arg.setText("")
        dlg.cmd_send.click()
        assert "需要填写 target_id" in dlg.command_label.text()
        dlg._refresh_roster()
        assert "需要填写 target_id" in dlg.command_label.text()
        # 3) 启动时未配置的 Agent 工具，现在能经 HTTP + operator token 入队。
        payload = {
            "schema": COMMAND_SCHEMA,
            "command_id": uuid.uuid4().hex,
            "action": "headset.open_workbench",
            "arguments": {},
            "issued_at": time.time(),
        }
        status, data = tools.submit(payload)
        assert status == 201 and data.get("ok") is True, (status, data)
        status, data = tools.latest_pointing()
        assert status == 200 and "pointings" in data, (status, data)
    finally:
        dlg.stop_gateway()
        dlg.close()
        for k in keys:
            os.environ.pop(k, None)
            if saved[k] is not None:
                os.environ[k] = saved[k]
    # 4) 停止网关后清理自己导出的 env，不把 token 留在进程里。
    assert "MBDSDR_HEADSET_OPERATOR_TOKEN" not in os.environ
