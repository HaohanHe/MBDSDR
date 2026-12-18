# SPDX-License-Identifier: MIT
"""多设备网关对话框：显式开启、配对码、已配对设备名册（M2.1b）。

诚实边界
========
* 默认只绑回环；只有地址下拉里选到本机私有网段地址时，才向内核传
  ``allow_lan=True``。公网/通配地址根本不出现在下拉里。
* 网关本身没有任何写硬件/改站址端点；本对话框也不提供。
* 没有站址时仍可启动，但 ``/panorama`` 会回 500 并说明「先设置观测位置」，
  对话框状态栏同步提示——不拿示例站顶替。
* 关闭对话框会停止网关（不留下无人看管的监听）。
"""
from __future__ import annotations

import ipaddress
import logging
import os
import socket
import sys
import threading
import time
import uuid
from typing import Callable, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtGui import QGuiApplication, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from mbdsdr_ai.device_gateway import (  # noqa: E402
    DeviceGateway, SdrLeaseRegistry, build_desktop_spectrum_provider,
    build_desktop_status_provider,
    build_station_panorama_provider, build_station_passes_provider,
)
from mbdsdr_ai.headset_command import COMMAND_SCHEMA  # noqa: E402
from mbdsdr_ai.link_status_text import (  # noqa: E402
    gnss_status_line, sdr_status_line,
)

logger = logging.getLogger(__name__)


def local_private_ips() -> List[str]:
    """本机可选私有 IPv4（不含回环；拿不到就空列表，不猜）。"""
    found = set()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if addr.version == 4 and not addr.is_loopback and addr.is_private:
                found.add(ip)
    except OSError:
        pass
    return sorted(found)


class DeviceGatewayDialog(QDialog):
    """开机/停机 + 配对码 + 名册；不提供任何写操作。"""

    def __init__(self, station_provider: Callable[[], Tuple[
                     Optional[float], Optional[float], Optional[float]]],
                 parent=None, *, port: int = 8771,
                 hosts: Optional[List[str]] = None,
                 registry=None,
                 spectrum_frame_provider: Optional[
                     Callable[[], Optional[dict]]] = None,
                 runtime_sources_provider: Optional[
                     Callable[[], dict]] = None,
                 sky_provider: Optional[Callable[[], dict]] = None,
                 desktop_sdr_busy_provider: Optional[
                     Callable[[], bool]] = None,
                 sdr_arbitration_lock=None,
                 discovery_port: Optional[int] = None,
                 station_source_kind_provider: Optional[
                     Callable[[], str]] = None):
        super().__init__(parent)
        self._station_provider = station_provider
        #: 站址来源严格三态（gnss/manual/none）；缺入口时一律 none，不冒充 GNSS。
        self._station_source_kind_provider = station_source_kind_provider
        self._registry = registry
        #: 桌面当前频谱帧（None = 未连接/已停止）；只转成只读快照，不造数据。
        self._spectrum_frame_provider = spectrum_frame_provider
        #: 主窗当前真实 SDR/GNSS 快照；缺入口时 /status 明确标 missing。
        self._runtime_sources_provider = runtime_sources_provider
        #: 当前天空视图缓存（GUI 线程刷新，HTTP 线程只读副本）。
        self._sky_provider = sky_provider
        #: 主窗真实 SDR 占用（含连接预留）；人工勾选只是额外强制占用。
        self._desktop_sdr_busy_provider = desktop_sdr_busy_provider
        #: HTTP handler 线程只读这个普通 bool；不得跨线程读 QCheckBox。
        self._desktop_busy_forced = False
        #: 最近一次已显示的观测帧 id；相同 id 不重复解码。
        self._capture_frame_id = ""
        self._sdr_arbitration_lock = sdr_arbitration_lock or threading.RLock()
        #: 局域网 UDP 发现端口（None=默认 8772；测试传 0 取随机端口）。
        self._discovery_port = discovery_port
        #: 停机只停监听，不抹掉未到期租约；远端 rtl_tcp 会话可能仍在。
        self._sdr_leases = SdrLeaseRegistry()
        self._gateway: Optional[DeviceGateway] = None
        #: 与 `/status` 同一个提供者；链路线直接读它，保证「界面 == 对外信封」。
        self._status_provider: Optional[Callable[[], dict]] = None
        self._stop_error = ""
        #: 本对话框写入进程 env 的键值（停止时只清理值仍相等的项）。
        self._exported_env: dict = {}
        #: 指令面板即时反馈（错误/校验提示）；5 秒内不被 2 秒轮询覆盖。
        self._command_feedback = ""
        self._command_feedback_at = 0.0
        #: 主动值守每 5 次名册刷新（约 10s）评估一次，避免频繁现算过境。
        self._proactive_tick = 0
        self.setWindowTitle("多设备网关（手机/头显配对）")
        self.resize(680, 520)
        self._build_ui(port, hosts)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._refresh_roster)
        # 空闲时没有名册可刷新；启动网关后再开表，停止成功立即停表。
        self._refresh_state()

    # ------------------------------------------------------------------
    def _build_ui(self, port: int, hosts: Optional[List[str]]) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        tip = QLabel(
            "给第二台手机（镜头/目镜/手持）或头显配对用。网关只有只读端点，"
            "不改站址、不调谐、不发射；选本地 TLE 文件后额外启用离线 /passes；"
            "填 rtl_tcp 地址后可给头显签发 SDR 独占授权（网关不碰 dongle）；"
            "SDR 在收时 /spectrum 提供只读幅度谱快照（不是实时流）；"
            "/sky 提供当前天空视图快照（星/行星/卫星/日月，不含录音或控制）。"
            "选私有网段地址时同时开启局域网发现（UDP 8772），手机设置里点"
            "「发现电脑（局域网）」即可自动填入地址与端口（不含配对码）。"
            "关闭本窗口会停止网关。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#5B7B8C;")
        outer.addWidget(tip)

        form = QFormLayout()
        self.host_combo = QComboBox()
        choices = ["127.0.0.1"] + list(hosts if hosts is not None
                                       else local_private_ips())
        self.host_combo.addItems(choices)
        self.host_combo.setToolTip(
            "127.0.0.1 只给本机/模拟器；选私有网段地址才允许局域网设备接入")
        form.addRow("监听地址", self.host_combo)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(0, 65535)
        self.port_spin.setValue(int(port))
        self.port_spin.setToolTip("0 表示随机端口（启动后按状态栏显示的地址为准）")
        form.addRow("端口", self.port_spin)

        self.allow_live_check = QCheckBox(
            "允许 /panorama 现采网络数据（默认只读 15 分钟内缓存）")
        self.allow_live_check.setObjectName("gatewayAllowLive")
        self.allow_live_check.toggled.connect(self._on_policy_changed)
        form.addRow("", self.allow_live_check)

        tle_row = QHBoxLayout()
        self.tle_edit = QLineEdit()
        self.tle_edit.setPlaceholderText(
            "可选：本地 TLE 文件（卫星轨道根数，供离线预测过境）")
        tle_row.addWidget(self.tle_edit)
        self.tle_browse_btn = QPushButton("浏览…")
        self.tle_browse_btn.clicked.connect(self.browse_tle)
        tle_row.addWidget(self.tle_browse_btn)
        form.addRow("TLE 文件", tle_row)

        self.sdr_edit = QLineEdit()
        self.sdr_edit.setPlaceholderText(
            "可选：电脑上 rtl_tcp 服务的地址，形如 127.0.0.1:1234；"
            "填了才允许头显临时借用 SDR")
        form.addRow("rtl_tcp", self.sdr_edit)
        self.desktop_busy_check = QCheckBox(
            "我这边正在用 SDR（勾选后不再批准头显借用）")
        self.desktop_busy_check.setObjectName("gatewayDesktopBusy")
        self.desktop_busy_check.toggled.connect(self._on_policy_changed)
        form.addRow("", self.desktop_busy_check)
        outer.addLayout(form)

        row = QHBoxLayout()
        self.start_btn = QPushButton("启动网关")
        self.start_btn.clicked.connect(self.start_gateway)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(self.stop_gateway)
        row.addWidget(self.stop_btn)
        self.rotate_btn = QPushButton("轮换配对码")
        self.rotate_btn.setToolTip("请先启动网关，再轮换配对码使旧配对码失效")
        self.rotate_btn.clicked.connect(self.rotate_code)
        row.addWidget(self.rotate_btn)
        self.copy_btn = QPushButton("复制配对码")
        self.copy_btn.setToolTip("请先启动网关，再复制当前配对码到剪贴板")
        self.copy_btn.clicked.connect(self.copy_code)
        row.addWidget(self.copy_btn)
        row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        outer.addLayout(row)

        code_row = QHBoxLayout()
        code_row.addWidget(QLabel("配对码："))
        self.code_label = QLabel("—")
        font = self.code_label.font()
        font.setPointSize(max(font.pointSize() + 6, 14))
        font.setBold(True)
        self.code_label.setFont(font)
        self.code_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        code_row.addWidget(self.code_label)
        code_row.addStretch(1)
        outer.addLayout(code_row)

        self.url_label = QLabel("网关未启动：填好上面的选项后点「启动网关」，配对码会显示在这里")
        self.url_label.setWordWrap(True)
        self.url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.url_label)

        self.fuse_label = QLabel("融合位姿：—")
        self.fuse_label.setWordWrap(True)
        self.fuse_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.fuse_label)

        self.poses_label = QLabel("逐设备位姿：—")
        self.poses_label.setWordWrap(True)
        self.poses_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.poses_label)

        self.capture_label = QLabel("最近观测帧：—")
        self.capture_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_label.setMinimumHeight(120)
        self.capture_label.setToolTip(
            "手机配对后带 capture 上报的最近一帧（只读，来自内存队列）")
        outer.addWidget(self.capture_label)

        self.eye_id_label = QLabel("目镜识别：—")
        self.eye_id_label.setWordWrap(True)
        self.eye_id_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.eye_id_label)

        self.sdr_label = QLabel("SDR 授权：—")
        self.sdr_label.setWordWrap(True)
        self.sdr_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.sdr_label)

        self.spectrum_label = QLabel("频谱快照：—")
        self.spectrum_label.setWordWrap(True)
        self.spectrum_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.spectrum_label)

        # 头显/手机编排：operator token 不显示在界面，只在进程内用于本面板
        # 与本地 Agent 工具；发送走同进程权威 headset_commands 队列。
        cmd_row = QHBoxLayout()
        self.cmd_action = QComboBox()
        for label, action in (
            ("指向目标", "headset.point_target"),
            ("切换观测站", "headset.select_site"),
            ("开始过境", "headset.start_pass"),
            ("打开工作台", "headset.open_workbench"),
        ):
            # 下拉只显示人话，原始 action ID 存在 itemData 里供提交（不再直接露给用户）。
            self.cmd_action.addItem(label, action)
        self.cmd_action.setToolTip(
            "指向目标：填目标编号；切换观测站：填站址编号；开始过境：填过境编号；"
            "打开工作台：不用填参数")
        self.cmd_arg = QLineEdit()
        self.cmd_arg.setPlaceholderText("目标 / 站址 / 过境编号（打开工作台留空）")
        self.cmd_send = QPushButton("发送到头显")
        self.cmd_send.clicked.connect(self._send_headset_command)
        cmd_row.addWidget(QLabel("头显指令："))
        cmd_row.addWidget(self.cmd_action)
        cmd_row.addWidget(self.cmd_arg, 1)
        cmd_row.addWidget(self.cmd_send)
        outer.addLayout(cmd_row)
        self.command_label = QLabel("头显指令：—")
        self.command_label.setWordWrap(True)
        outer.addWidget(self.command_label)
        self.proactive_label = QLabel("主动值守：—")
        self.proactive_label.setWordWrap(True)
        outer.addWidget(self.proactive_label)

        # 「SDR 和 GNSS 时刻都插着」在桌面这一侧也得看得见：以前只有 SDR 授权
        # 与频谱快照，GNSS 连「有没有定位」都无处可查。这两行直接读 `/status`
        # 的同一份快照（与手机/头显同源），不另探测。
        self.link_sdr_label = QLabel("SDR 链路：—")
        self.link_sdr_label.setWordWrap(True)
        self.link_sdr_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.link_sdr_label)

        self.link_gnss_label = QLabel("GNSS 链路：—")
        self.link_gnss_label.setWordWrap(True)
        self.link_gnss_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.link_gnss_label)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["角色", "设备名", "最近心跳"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        outer.addWidget(self.table, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

    # ------------------------------------------------------------------
    def _refresh_state(self) -> None:
        running = self._gateway is not None
        self._refresh_spectrum_label()
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.rotate_btn.setEnabled(running)
        self.copy_btn.setEnabled(running)
        self.host_combo.setEnabled(not running)
        self.port_spin.setEnabled(not running)
        self.allow_live_check.setEnabled(not running)
        self.tle_edit.setEnabled(not running)
        self.tle_browse_btn.setEnabled(not running)
        self.sdr_edit.setEnabled(not running)
        self.desktop_busy_check.setEnabled(not running)
        for widget in (self.cmd_action, self.cmd_arg, self.cmd_send):
            widget.setEnabled(running)
        self.cmd_send.setToolTip(
            "发送这条指令：头显下次轮询 /command/next 取走" if running
            else "先启动网关，再发送头显指令")
        if not running:
            self._command_feedback = ""
            self._proactive_tick = 0
            self.command_label.setText("头显指令：—（启动网关后可发送，头显轮询 /command/next 取走）")
            self.proactive_label.setText("主动值守：—（启动网关后按真实状态评估）")
            self.code_label.setText("—")
            self.url_label.setText("网关未启动：填好上面的选项后点「启动网关」，配对码会显示在这里")
            self.fuse_label.setText("融合位姿：—")
            self.poses_label.setText("逐设备位姿：—")
            self.eye_id_label.setText("目镜识别：—")
            self.sdr_label.setText("SDR 授权：—")
            self.spectrum_label.setText("频谱快照：—")
            self.link_sdr_label.setText("SDR 链路：—")
            self.link_gnss_label.setText("GNSS 链路：—")
            self.capture_label.setPixmap(QPixmap())
            self.capture_label.setText("最近观测帧：—")
            self._capture_frame_id = ""
            self.table.setRowCount(0)
            self._show_idle_policy_status()

    def _show_idle_policy_status(self) -> None:
        live_note = ("/panorama 允许现采网络数据"
                     if self.allow_live_check.isChecked()
                     else "/panorama 只读 15 分钟内缓存")
        busy_note = ("是" if self.desktop_busy_check.isChecked() else "否")
        self.status.setText(
            f"未启动。{live_note}；桌面 SDR 占用：{busy_note}。"
            "选地址后点「启动网关」。")

    def _on_policy_changed(self, checked: bool) -> None:
        """启动前改策略立即可见；运行中两项锁定，不在后台偷改已生效配置。

        GUI 线程在这里把勾选状态落成普通 bool，供网关 HTTP 线程读取，
        避免 HTTP 线程直接访问 QCheckBox（跨线程 Qt 访问）。
        """
        self._desktop_busy_forced = bool(checked)
        if self._gateway is None:
            self._show_idle_policy_status()

    def _refresh_spectrum_label(self) -> None:
        """频谱快照状态：只读当前帧，不造帧；与 `/spectrum` 的 503 口径一致。"""
        provider = self._spectrum_frame_provider
        if provider is None:
            self.spectrum_label.setText("频谱快照：未接入（对话框未提供帧来源）")
            self.spectrum_label.setToolTip(
                "网关 /spectrum 会回 503：对话框没有提供频谱帧来源")
            return
        try:
            frame = provider()
        except Exception as exc:  # noqa: BLE001 - 失败要可见
            logger.debug("频谱快照帧来源抛异常，标签落「读取失败」: %s", exc)
            self.spectrum_label.setText(
                f"频谱快照：读取失败（{type(exc).__name__}: {exc}）")
            self.spectrum_label.setToolTip(
                f"读取频谱帧失败，网关 /spectrum 也会回 503（{type(exc).__name__}）")
            return
        if not isinstance(frame, dict):
            self.spectrum_label.setText(
                "频谱快照：无帧（SDR 未连接或已停止）")
            self.spectrum_label.setToolTip(
                "网关 /spectrum 当前回 503：桌面没有可转发的频谱帧")
            return
        raw = frame.get("powers_db")
        try:
            bins = 0 if raw is None else len(raw)
        except TypeError:
            bins = 0
        age = None
        captured = frame.get("captured_monotonic")
        if captured is not None:
            try:
                age = max(0.0, time.monotonic() - float(captured))
            except (TypeError, ValueError):
                age = None
        age_text = "未知" if age is None else f"{age:.1f} s"
        self.spectrum_label.setText(
            f"频谱快照：SDR 在收（帧龄 {age_text}，{bins} bin）")
        self.spectrum_label.setToolTip(
            "网关 /spectrum 可读：桌面当前帧已就绪（只读快照，非实时）")

    def _refresh_link_labels(self) -> None:
        """SDR / GNSS 两条链路的现状：直接读 `/status` 的同一份提供者。

        「时刻都插着」要能一眼看见：连没连、数据多旧、有没有定位、天线开短路、
        时基是什么。读失败原样写在标签里——不拿上一帧的旧状态冒充现在。
        """
        provider = self._status_provider
        if provider is None:
            self.link_sdr_label.setText("SDR 链路：—")
            self.link_gnss_label.setText("GNSS 链路：—")
            return
        try:
            payload = provider()
        except Exception as exc:  # noqa: BLE001 - 状态读取失败必须可见
            logger.debug("链路状态来源抛异常，两行链路都落「读取失败」: %s", exc)
            note = f"读取失败（{type(exc).__name__}: {exc}）"
            self.link_sdr_label.setText(f"SDR 链路：{note}")
            self.link_gnss_label.setText(f"GNSS 链路：{note}")
            return
        if not isinstance(payload, dict):
            note = "读取失败（提供者必须返回对象）"
            self.link_sdr_label.setText(f"SDR 链路：{note}")
            self.link_gnss_label.setText(f"GNSS 链路：{note}")
            return
        missing = payload.get("missing")
        self.link_sdr_label.setText(sdr_status_line(payload.get("sdr"), missing))
        self.link_gnss_label.setText(
            gnss_status_line(payload.get("gnss"), missing))

    def start_gateway(self) -> None:
        if self._gateway is not None:
            return
        host = self.host_combo.currentText().strip() or "127.0.0.1"
        allow_lan = host != "127.0.0.1"
        rtl_provider, rtl_error = self._parse_rtl_tcp()
        if rtl_error is not None:
            self.status.setText(f"{rtl_error}；网关未启动")
            return
        # GUI 线程：把当前勾选状态同步进普通快照，供 HTTP 线程只读。
        self._desktop_busy_forced = self.desktop_busy_check.isChecked()
        provider = build_station_panorama_provider(
            self._station_provider,
            allow_live=self.allow_live_check.isChecked(),
            site_note="桌面权威端",
            # 传提供者而不是启动时的快照：运行中换站址来源（GNSS/手填）时，
            # `/panorama` 与 `/status` 的来源标签必须跟着变，不能停在启动那一刻。
            site_source=self._station_source_kind)
        passes_provider = self._build_passes_provider()
        status_provider = build_desktop_status_provider(
            self._safe_station,
            sdr_status_provider=self._sdr_status_for_status,
            runtime_sources_provider=self._runtime_sources_provider,
            site_source=self._station_source_kind)
        spectrum_provider = (None if self._spectrum_frame_provider is None
                             else build_desktop_spectrum_provider(
                                 self._spectrum_frame_provider))
        try:
            gw = DeviceGateway(host=host, port=self.port_spin.value(),
                               allow_lan=allow_lan,
                               registry=self._registry,
                               sdr_lease=self._sdr_leases,
                               panorama_provider=provider,
                               passes_provider=passes_provider,
                               status_provider=status_provider,
                               sky_provider=self._sky_provider,
                               spectrum_provider=spectrum_provider,
                               rtl_tcp_provider=rtl_provider,
                               desktop_sdr_busy=self._desktop_sdr_busy,
                               sdr_arbitration_lock=self._sdr_arbitration_lock,
                               discovery_port=self._discovery_port)
            url = gw.start()
        except Exception as exc:  # noqa: BLE001 - 启动失败必须可见
            QMessageBox.warning(self, "网关没有启动",
                                f"端口可能被占用或没有权限；换个端口或检查防火墙后重试。\n{type(exc).__name__}: {exc}")
            self.status.setText(
                "启动失败：端口可能被占用或无权限；"
                "换端口或检查防火墙后重试（详情见弹窗）")
            self.status.setToolTip(f"启动失败详情：{type(exc).__name__}: {exc}")
            return
        self._gateway = gw
        self._export_headset_runtime(gw, url)
        # 与 `/status` 共用同一份提供者：界面上的链路线不会和对外信封说两套话。
        self._status_provider = status_provider
        self._timer.start()
        self._passes_enabled = passes_provider is not None
        self.port_spin.setValue(gw.port)
        self.url_label.setText(f"服务地址：{url}")
        self.code_label.setText(gw.registry.code)
        self._refresh_state()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.rotate_btn.setEnabled(True)
        self.copy_btn.setEnabled(True)
        la, lo, _ = self._safe_station()
        self._station_missing = la is None or lo is None
        passes_note = ("；/passes 已启用（本地 TLE 离线 SGP4）"
                       if passes_provider is not None
                       else "；/passes 未启用（TLE 文件留空）")
        sdr_note = ("；SDR 授权已启用（可签发给头显）"
                    if rtl_provider is not None
                    else "；SDR 授权未启用（rtl_tcp 留空）")
        lan_note = self._lan_discovery_note()
        if self._station_missing:
            self.status.setText(
                "网关已启动，但还没有设置观测地点：手机端的全景请求会被拒绝，"
                "请先用 GNSS 或手填设置观测地点。" + passes_note + sdr_note
                + lan_note)
        else:
            self.status.setText(
                "网关已启动。手机/头显用配对码换 token 后即可读取全景、星空与"
                "设备名册；没有写硬件端点。" + passes_note + sdr_note
                + lan_note)
        self._refresh_roster()

    def _parse_rtl_tcp(self):
        """解析「rtl_tcp」输入：空 = 不启用；非法 = 返回 (None, 原因)。"""
        raw = self.sdr_edit.text().strip()
        if not raw:
            return None, None
        host, _, port_text = raw.rpartition(":")
        try:
            port = int(port_text)
        except ValueError:
            port = 0
        host = host.strip()
        if not host or not (1 <= port <= 65535):
            return None, f"rtl_tcp 地址必须是 HOST:PORT（1–65535），当前是 {raw!r}"
        return (lambda h=host, p=port: (h, p)), None

    def _desktop_sdr_busy(self) -> bool:
        """真实后端占用或人工强制占用；读取异常原样上抛供网关 fail-closed。"""
        if self._desktop_busy_forced:
            return True
        if self._desktop_sdr_busy_provider is None:
            return False
        value = self._desktop_sdr_busy_provider()
        if not isinstance(value, bool):
            raise RuntimeError("桌面 SDR 占用提供者必须返回 bool")
        return value

    def _safe_station(self):
        try:
            return self._station_provider()
        except Exception as exc:
            logger.debug("站址提供者读取失败，按未知站址处理: %s", exc)
            return None, None, None

    def _station_source_kind(self) -> str:
        """站址来源三态：只认 gnss/manual，其余（含 preview/None）一律 none。

        读取失败也按 none：宁可让头显写「来源未知」，也不能把没证明的来源说成 GNSS。
        """
        provider = self._station_source_kind_provider
        if provider is None:
            return "none"
        try:
            value = str(provider() or "").strip().lower()
        except Exception as exc:
            logger.debug("站址来源读取失败，按 none 呈现（不猜 GNSS）: %s", exc)
            return "none"
        return value if value in ("gnss", "manual") else "none"

    def _sdr_status_for_status(self):
        """给 `/status` 的 SDR 段：只报配置/租约，明确「未探测 dongle」。"""
        gw = self._gateway
        if gw is None or not gw.sdr_lease_enabled:
            return None
        endpoint = gw.sdr_lease_endpoint
        data = gw.sdr_leases.status()
        return {
            "rtl_tcp": (None if endpoint is None
                        else {"host": endpoint[0], "port": endpoint[1]}),
            "lease_active": bool(data.get("active")),
            "lease": data.get("lease"),
            "dongle_probed": False,
            "reason": "仅配置了 rtl_tcp 地址与租约状态，未探测 dongle",
        }

    def browse_tle(self) -> None:
        """选择本地 TLE 文件；留空 = 不启用 /passes。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 TLE 文件", "",
            "TLE/文本 (*.txt *.tle *.tle3);;所有文件 (*)")
        if path:
            self.tle_edit.setText(path)

    def _build_passes_provider(self):
        path = self.tle_edit.text().strip()
        if not path:
            return None
        return build_station_passes_provider(path, self._safe_station)

    def sdr_lease_status(self) -> dict:
        """停机后仍返回未到期租约，供桌面连接仲裁 fail-closed。"""
        return self._sdr_leases.status()

    def stop_gateway(self) -> bool:
        """停止网关；失败保留句柄并返回 False，绝不谎报已停止。"""
        gw = self._gateway
        if gw is None:
            return True
        try:
            stopped = gw.stop()
        except Exception as exc:
            logger.exception("多设备网关停止失败，服务可能仍在运行")
            stopped = False
            detail = f"{type(exc).__name__}: {exc}"
        else:
            detail = "服务线程尚未退出"
        if stopped is False:  # None 仅兼容旧式无返回值 stop()
            self._stop_error = detail
            self._refresh_state()
            self._show_stop_error()
            return False
        self._stop_error = ""
        self._timer.stop()
        self._clear_headset_runtime()
        with self._sdr_arbitration_lock:
            self._gateway = None
            self._station_missing = False
            self._passes_enabled = False
        self._status_provider = None
        self._refresh_state()
        self.status.setText("网关已停止。")
        return True

    def _show_stop_error(self) -> None:
        self.status.setText(
            f"停止未完成：{self._stop_error}；"
            "服务可能仍在运行，请重试停止或检查监听端口。")

    def rotate_code(self) -> None:
        if self._gateway is None:
            return
        code = self._gateway.registry.rotate_code()
        self.code_label.setText(code)
        self.status.setText("配对码已轮换：旧码立即失效，已配对设备不受影响。")

    def copy_code(self) -> None:
        if self._gateway is None:
            return
        QGuiApplication.clipboard().setText(self.code_label.text())
        self.status.setText("配对码已复制到剪贴板。")

    # ------------------------------------------------------ 头显编排接线
    def _export_headset_runtime(self, gw, url: str) -> None:
        """把网关地址与 operator token 交给同进程 Agent 工具（不打印、不落盘）。"""
        self._clear_headset_runtime()
        values = {
            "MBDSDR_DEVICE_GATEWAY_URL": str(url),
            "MBDSDR_HEADSET_OPERATOR_TOKEN": str(
                getattr(gw, "command_operator_token", "") or ""),
            "MBDSDR_DEVICE_OPERATOR_TOKEN": str(
                getattr(gw, "command_operator_token", "") or ""),
        }
        for key, value in values.items():
            if value:
                os.environ[key] = value
                self._exported_env[key] = value

    def _clear_headset_runtime(self) -> None:
        for key, value in list(self._exported_env.items()):
            if os.environ.get(key) == value:
                os.environ.pop(key, None)
        self._exported_env = {}

    def _send_headset_command(self) -> None:
        """把面板输入变成一条 headset-command 入队（同进程，权威校验）。"""
        gw = self._gateway
        if gw is None:
            self.command_label.setText("头显指令：网关未启动")
            return
        action = str(self.cmd_action.currentData() or self.cmd_action.currentText()).strip()
        arg = self.cmd_arg.text().strip()
        args = {}
        field = {
            "headset.point_target": "target_id",
            "headset.select_site": "site_id",
            "headset.start_pass": "pass_id",
        }.get(action)
        if field is not None:
            if not arg:
                self._set_command_feedback(f"头显指令：{action} 需要填写 {field}")
                return
            args[field] = arg
        payload = {
            "schema": COMMAND_SCHEMA,
            "command_id": uuid.uuid4().hex,
            "action": action,
            "arguments": args,
            "issued_at": time.time(),
        }
        try:
            status, result = gw.headset_commands.submit(payload)
        except Exception as exc:  # noqa: BLE001 - 失败必须可见
            logger.debug("头显指令提交失败: %s", exc)
            self._set_command_feedback(
                "头显指令失败：未能提交（下一步：看桌面日志或稍后重试）")
            self.command_label.setToolTip(
                f"头显指令提交失败详情：{type(exc).__name__}: {exc}")
            return
        if 200 <= status < 300 and result.get("ok", False):
            self.cmd_arg.clear()
            self._command_feedback = ""
            self._command_feedback_at = 0.0
            self.command_label.setToolTip("")
            self._update_command_label(gw)
        else:
            reason = result.get("reason") or result.get("error") or f"HTTP {status}"
            self._set_command_feedback(f"头显指令失败：{reason}")

    def _set_command_feedback(self, message: str) -> None:
        self._command_feedback = message
        self._command_feedback_at = time.monotonic()
        self.command_label.setText(message)
        self.command_label.setToolTip("")

    def _update_proactive_label(self, gw) -> None:
        """主动值守一行：只读建议（不自动执行）；失败如实说失败，不编建议。"""
        try:
            data = gw.proactive_snapshot()
        except Exception as exc:  # noqa: BLE001
            logger.debug("主动值守评估失败: %s", exc)
            self.proactive_label.setText(
                "主动值守：评估失败（下一步：看桌面日志或稍后重试）")
            self.proactive_label.setToolTip(
                f"主动值守评估失败详情：{type(exc).__name__}: {exc}")
            return
        self.proactive_label.setToolTip("")
        items = data.get("suggestions") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            self.proactive_label.setText("主动值守：当前没有待处理建议")
            return
        parts = []
        for item in items[:3]:
            if isinstance(item, dict):
                parts.append(f"{item.get('title') or '建议'}（{item.get('action') or '?'}）")
        self.proactive_label.setText(
            f"主动值守（{len(items)}，只读建议，需用户确认）：" + "；".join(parts))

    def _update_command_label(self, gw, *, keep_feedback: bool = False) -> None:
        """状态行：最近审计事件 + 最近一次头显指向；没有就如实写没有。"""
        # 面板刚给出的校验/失败提示先保留 5 秒，不被 2 秒名册轮询立刻盖掉。
        if (not keep_feedback and self._command_feedback
                and time.monotonic() - self._command_feedback_at < 5.0):
            self.command_label.setText(self._command_feedback)
            return
        try:
            events = gw.headset_commands.audit()[-3:]
            pointings = gw.recent_pointings()
        except Exception:  # noqa: BLE001
            return
        parts = []
        if events:
            rows = []
            for ev in events:
                rows.append(f"{ev.get('event') or ev.get('type') or '?'}"
                            f"·{ev.get('action') or '?'}")
            parts.append("最近指令：" + " / ".join(rows))
        if pointings:
            p = pointings[0]
            name = p.get("display_name") or p.get("target_name") or p.get("marker_id") or "—"
            fresh = "新鲜" if p.get("fresh") else "已陈旧"
            parts.append(
                f"最近指向：{name} az {float(p.get('az_deg') or 0):.1f}° "
                f"alt {float(p.get('alt_deg') or 0):.1f}°（{fresh}）")
        if not parts:
            if not keep_feedback:
                self.command_label.setText(
                    "头显指令：暂无（上方可发一条；头显轮询 /command/next 取走）")
            return
        self.command_label.setText("；".join(parts))

    def _lan_discovery_note(self) -> str:
        """运行状态里的局域网发现说明：只按网关真实状态写，不粉饰。"""
        gw = self._gateway
        if gw is None or not getattr(gw, "allow_lan", False):
            return ""
        disc = getattr(gw, "discovery", None)
        if disc is not None and getattr(disc, "port", None):
            return (
                f"；局域网发现已开启（UDP {disc.port}）：手机设置里点"
                "「发现电脑（局域网）」即可自动填入地址与端口（仍需输入配对码）")
        return ("；局域网发现未启动（UDP 端口绑定失败）：手机可手动填地址，"
                "或贴 NFC 标签/写入 NFC 标签")

    def _refresh_roster(self) -> None:
        gw = self._gateway
        if gw is None:
            return
        try:
            roster = gw.registry.roster()
        except Exception as exc:  # noqa: BLE001
            logger.debug("名册读取失败，状态行如实提示: %s", exc)
            self.status.setText("名册读取失败（下一步：看桌面日志或稍后重试）")
            self.status.setToolTip(f"名册读取失败详情：{type(exc).__name__}: {exc}")
            return
        self.status.setToolTip("")
        devices = roster.get("devices") or []
        self.table.setRowCount(len(devices))
        for row, dev in enumerate(devices):
            values = [str(dev.get("role") or ""), str(dev.get("name") or ""),
                      str(dev.get("last_seen") or "")]
            for col, text in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(text))
        poses = gw.recent_poses()
        self._update_fuse_label(gw)
        self._update_poses_label(poses)
        self._update_eyepiece_id_label(poses)
        self._update_sdr_label(gw)
        self._update_capture_preview(gw)
        self._update_command_label(gw)
        self._proactive_tick += 1
        if self._proactive_tick == 1 or self._proactive_tick % 5 == 0:
            self._update_proactive_label(gw)
        self._refresh_link_labels()
        passes_note = ("；/passes 已启用（本地 TLE 离线 SGP4）"
                       if getattr(self, "_passes_enabled", False)
                       else "；/passes 未启用（TLE 文件留空）")
        sdr_note = ("；SDR 授权已启用"
                    if gw.sdr_lease_enabled
                    else "；SDR 授权未启用")
        if getattr(self, "_station_missing", False):
            self.status.setText(
                f"已配对 {len(devices)} 台；还没有设置观测地点（手机端的全景请求会被拒绝，"
                "请先用 GNSS 或手填设置观测地点）。" + passes_note + sdr_note
                + self._lan_discovery_note())
        elif poses:
            self.status.setText(
                f"已配对 {len(devices)} 台；收到 {len(poses)} 个设备的位姿。"
                + passes_note + sdr_note + self._lan_discovery_note())
        else:
            self.status.setText(
                f"已配对 {len(devices)} 台；暂无位姿上报。"
                + passes_note + sdr_note + self._lan_discovery_note())
        if self._stop_error:
            self._show_stop_error()

    def _update_poses_label(self, poses) -> None:
        """逐设备位姿如实列出；目镜识别跟在行尾，不并入粗指向。

        一台设备一行（`recent_poses` 已每设备只留最新一条）；没有上报时
        写「—」，不拿融合结果反推或补 0°。
        """
        if not poses:
            self.poses_label.setText("逐设备位姿：—")
            return
        role_text = {"lens": "镜头", "eyepiece": "目镜",
                     "handheld": "手持", "headset": "头显"}
        rows = []
        for pose in poses:
            role = str(pose.get("role") or "")
            role = role_text.get(role, role)

            def fmt(key: str, digits: int = 1) -> str:
                value = pose.get(key)
                if isinstance(value, (int, float)):
                    return f"{float(value):.{digits}f}°"
                return "—"

            row = (f"{role}·方位 {fmt('az_deg')} 高度 {fmt('alt_deg')} "
                   f"±{fmt('accuracy_deg')}")
            ident = pose.get("identification")
            if isinstance(ident, dict):
                name = str(ident.get("name") or "").strip()
                if name:
                    row += f"·{name}"
                    hip = ident.get("hip")
                    if isinstance(hip, int):
                        row += f" HIP {hip}"
                    sep = ident.get("separation_deg")
                    if isinstance(sep, (int, float)):
                        row += f" {float(sep):.2f}°"
            rows.append(row)
        self.poses_label.setText("逐设备位姿：" + "\n".join(rows))

    def _update_fuse_label(self, gw: DeviceGateway) -> None:
        """把 lens+eyepiece 的融合结果如实显示；不可用时给原因，不猜朝向。"""
        try:
            fused = gw.fuse_now()
        except Exception as exc:  # noqa: BLE001 - 失败要可见
            logger.debug("融合位姿计算失败，标签写明原因: %s", exc)
            self.fuse_label.setText(
                "融合位姿：计算失败（下一步：看桌面日志或稍后重试）")
            self.fuse_label.setToolTip(
                f"融合位姿计算失败详情：{type(exc).__name__}: {exc}")
            return
        self.fuse_label.setToolTip("")
        if not fused.get("valid"):
            reason = str(fused.get("reason") or "未知原因")
            self.fuse_label.setText(f"融合位姿：不可用（{reason}）")
            return
        level = {"single": "单条", "fused": "多机融合"}.get(
            str(fused.get("level")), str(fused.get("level")))
        self.fuse_label.setText(
            "融合位姿：方位 {az:.1f}° 高度 {alt:.1f}° · 精度 {acc:.2f}°"
            " · {level}（{n} 条观测：{src}）".format(
                az=float(fused["az_deg"]), alt=float(fused["alt_deg"]),
                acc=float(fused["accuracy_deg"]), level=level,
                n=fused.get("observations", 0),
                src=", ".join(str(s) for s in fused.get("sources") or [])))

    def _update_sdr_label(self, gw: DeviceGateway) -> None:
        """SDR 授权状态：空闲/谁占用/剩余秒数；未配置 rtl_tcp 时明说未启用。"""
        if not gw.sdr_lease_enabled:
            self.sdr_label.setText("SDR 授权：未启用（rtl_tcp 留空）")
            return
        endpoint = gw.sdr_lease_endpoint
        endpoint_text = (f"{endpoint[0]}:{endpoint[1]}"
                         if endpoint is not None else "配置无效")
        try:
            data = gw.sdr_leases.status()
        except Exception as exc:  # noqa: BLE001 - 失败要可见
            logger.debug("SDR 租约状态读取失败，标签如实提示: %s", exc)
            self.sdr_label.setText(
                "SDR 授权：状态读取失败（下一步：稍后重试或查看桌面日志）")
            self.sdr_label.setToolTip(
                f"SDR 授权状态读取失败详情：{type(exc).__name__}: {exc}")
            return
        self.sdr_label.setToolTip("")
        lease = data.get("lease")
        try:
            desktop_busy = self._desktop_sdr_busy()
        except Exception as exc:  # noqa: BLE001 - 未知占用必须可见
            logger.debug("桌面 SDR 占用状态未知，按暂停签发处理: %s", exc)
            suffix = "（桌面占用状态未知，暂停签发）"
            self.sdr_label.setToolTip(
                f"桌面 SDR 占用状态读取失败详情：{type(exc).__name__}: {exc}")
        else:
            suffix = "（桌面占用，暂停签发）" if desktop_busy else ""
        if not lease:
            self.sdr_label.setText(
                f"SDR 授权：空闲（rtl_tcp {endpoint_text}，可签发给头显）{suffix}")
            return
        remaining = max(0, int(float(lease["expires_unix"]) - time.time()))
        self.sdr_label.setText(
            f"SDR 授权：{lease['role']}「{lease['name']}」占用中，"
            f"剩 {remaining}s（rtl_tcp {endpoint_text}）{suffix}")

    def _update_capture_preview(self, gw: DeviceGateway) -> None:
        """显示最近一帧手机观测图；只在帧 id 变化时解码，失败原因可见。"""
        try:
            rows = gw.recent_captures(1)
        except Exception as exc:  # noqa: BLE001 - 失败要可见
            logger.debug("最近观测帧读取失败: %s", exc)
            self.capture_label.setPixmap(QPixmap())
            self.capture_label.setText(
                "最近观测帧：读取失败（下一步：看桌面日志或稍后重试）")
            self.capture_label.setToolTip(
                f"最近观测帧读取失败详情：{type(exc).__name__}: {exc}")
            self._capture_frame_id = ""
            return
        if not rows:
            if self._capture_frame_id:
                self.capture_label.setPixmap(QPixmap())
                self.capture_label.setText("最近观测帧：—")
                self._capture_frame_id = ""
            return
        meta = rows[0]
        frame_id = str(meta.get("frame_id") or "")
        if not frame_id or frame_id == self._capture_frame_id:
            return
        row = gw.capture_frame(frame_id)
        self.capture_label.setPixmap(QPixmap())
        if row is None:
            self.capture_label.setText(
                f"最近观测帧：{frame_id} 已淘汰（仅留最近 8 帧）")
            self._capture_frame_id = frame_id
            return
        pix = QPixmap()
        if not pix.loadFromData(row.get("bytes") or b""):
            self.capture_label.setText(f"最近观测帧：{frame_id} 无法解码")
            self._capture_frame_id = frame_id
            return
        image = meta.get("image") or {}
        self.capture_label.setPixmap(pix.scaledToHeight(
            140, Qt.TransformationMode.SmoothTransformation))
        self.capture_label.setText("")
        digest = str(image.get("sha256") or "")
        self.capture_label.setToolTip(
            f"最近观测帧 {frame_id} · {image.get('width_px')}×"
            f"{image.get('height_px')} · {row.get('mime')} · "
            f"sha256 {digest[:12]}…")
        self._capture_frame_id = frame_id

    def _update_eyepiece_id_label(self, poses) -> None:
        """目镜识别结果单独一行，不并进粗指向/融合位姿。"""
        eyepiece = next(
            (p for p in poses if str(p.get("role") or "") == "eyepiece"), None)
        ident = (eyepiece or {}).get("identification")
        if not isinstance(ident, dict) or not ident:
            self.eye_id_label.setText("目镜识别：—")
            return
        parts = []
        if ident.get("name"):
            parts.append(str(ident["name"]))
        if ident.get("hip"):
            parts.append(f"HIP {int(ident['hip'])}")
        if ident.get("separation_deg") is not None:
            parts.append(f"角距 {float(ident['separation_deg']):.2f}°")
        self.eye_id_label.setText(
            "目镜识别：" + (" · ".join(parts) if parts else "—"))

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        if self.stop_gateway():
            super().closeEvent(event)
        else:
            # 服务可能仍在监听；把对话框留在屏幕上，让用户看到原因并重试。
            event.ignore()

    def reject(self) -> None:
        if self.stop_gateway():
            super().reject()
