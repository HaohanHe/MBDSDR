# SPDX-License-Identifier: MIT
"""
NTRIP 图形化配置面板
=====================

NtripConfigDialog(QDialog) —— 非模态对话框，运行主窗口时可保持打开。

功能：
  - 表单：caster host / port(默认2101) / mountpoint(可编辑下拉) / 用户名 / 密码
  - 「拉取挂载点列表」：向 caster 发 HTTP GET /（带 Ntrip-Version: Ntrip/2.0 头），
    解析 sourcetable 的 STR 行填充 mountpoint 下拉框；失败弹提示但不崩溃。
  - 「连接 / 断开」：复用 mbdsdr_ai.rtklib_adapter.NTRIPManager。
  - 状态指示灯：红=未连接 / 黄=连接中 / 绿=已连接(字节数: N)。
  - QTimer 1s 轮询 NTRIPManager.stats() 刷新收流字节数。

风格：遵循 desktop/themes.py 默认低饱和主题，原生 PySide6，不引入 web。
密码仅明文存本地 ~/.mbdsdr/gui_config.json，绝不写入日志。
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import urllib.request
import urllib.error
from typing import Dict, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap, QPainter, QBrush
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QFormLayout, QHBoxLayout, QLineEdit, QSpinBox,
    QComboBox, QPushButton, QLabel, QMessageBox, QGroupBox, QWidget,
)

# 确保能导入仓库根下的 mbdsdr_ai 包
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from mbdsdr_ai.rtklib_adapter import NTRIPManager, NTRIP_DEFAULT_PORT  # noqa: E402
from mbdsdr_ai.tool_registry import clean_exc as _clean_exc  # noqa: E402
from tokens import tokens

#: 口令绝不进日志：debug 只写异常类型/状态，不写配置值。
logger = logging.getLogger(__name__)

# 指示灯颜色固定取全局 COLORS（深色一套），模块导入时求值一次：
# **切主题不会更新**，浅色主题下这三个值也不达标注（见 a11y 清单 A 类）。
_t = tokens()
_COLOR_IDLE = _t.COLORS["danger"]          # 低饱和红 = 未连接/未配置
_COLOR_BUSY = _t.COLORS["status_busy"]     # 低饱和黄 = 连接中
_COLOR_OK = _t.COLORS["success"]           # 低饱和青绿 = 已连接


def _make_dot(color_hex: str, size: int = 12) -> QPixmap:
    """画一个圆形状态点 QPixmap（抗锯齿、低饱和填充 + 细描边）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setBrush(QBrush(QColor(color_hex)))
    p.setPen(QColor(color_hex).darker(120))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return pm


def parse_sourcetable(text: str) -> list:
    """从 NTRIP sourcetable 文本里提取 STR 行的 mountpoint 列表。

    NTRIP 1.0 sourcetable STR 记录（逗号分隔）：
        STR,<country>,<lat>,<lon>,<ID>,<operator>,<format>,<format-detail>,
            <nav-system>,<network>,<mountpoint>,<solution>,<generator>,
            <encrypt>,<auth>,<fee>,<bitrate>
    mountpoint 为第 11 个字段（index 10）。解析失败/字段不足时安全跳过。
    """
    mounts = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("STR,"):
            continue
        parts = line.split(",")
        if len(parts) <= 10:
            continue
        mp = parts[10].strip()
        if mp and mp not in mounts:
            mounts.append(mp)
    return mounts


def _fetch_mountpoints(url: str) -> "tuple[list, Optional[str]]":
    """同步拉取 sourcetable 并解析挂载点；不持有任何 QObject。

    返回 ``(mounts, err)``；失败时 mounts 为空、err 为中文可操作说明。
    """
    mounts: list = []
    err: Optional[str] = None
    try:
        req = urllib.request.Request(url, headers={
            "Ntrip-Version": "Ntrip/2.0",
            "User-Agent": "MBDSDR-NTRIP/0.1",
            "Accept": "*/*",
        })
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            raw = resp.read()
        text = raw.decode("latin-1", "ignore")
        mounts = parse_sourcetable(text)
        if not mounts:
            err = ("NTRIP 服务器没有返回可用的挂载点（数据流列表为空）。"
                   "请核对地址与端口，或换一个 CORS 源后重试。")
    except urllib.error.HTTPError as e:
        code = getattr(e, "code", None)
        if code in (401, 403):
            reason, hint = "账号或密码被拒", "请核对账号、密码与挂载点后重试。"
        elif code == 404:
            reason, hint = "地址或挂载点不存在", "请核对地址与挂载点后重试。"
        elif isinstance(code, int) and 500 <= code < 600:
            reason, hint = "服务器错误", "请稍后重试，仍失败请联系服务商。"
        else:
            reason, hint = "服务器返回错误", "请核对地址与端口后重试。"
        logger.debug("NTRIP sourcetable 拉取 HTTP 失败（不记口令）: %s", code)
        err = f"NTRIP 连接失败：{reason}（HTTP {code}）。{hint}"
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        err = f"NTRIP 连接失败：{_clean_exc(e)}。请核对地址与网络后重试。"
    except Exception as e:  # 兜底：拉取失败绝不崩
        err = f"NTRIP 拉取失败：{_clean_exc(e)}。请核对地址与网络后重试。"
    return mounts, err


class _WorkerBridge(QObject):
    """进程级信号桥：后台线程只碰它，永不碰任何 QWidget。

    ``token`` 是每个对话框自建的哨兵对象（按身份比较），用于把结果投递给
    发起请求的那个对话框；对话框销毁时 Qt 会自动断开它的槽，因此桥可以
    比对话框活得久。
    """

    pull_finished = Signal(object, object, str)   # token, mounts, err
    connect_finished = Signal(object, bool)       # token, ok


_BRIDGE: Optional[_WorkerBridge] = None


def _bridge() -> "_WorkerBridge":
    """取进程级桥（首次在 GUI 线程里懒创建）。"""
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = _WorkerBridge()
    return _BRIDGE


def _pull_mountpoints_worker(token, url: str) -> None:
    """后台拉取线程体：**完全不碰对话框**，结果经进程级信号桥回主线程。

    2026-11-19 实测（A/B group 0 全量 46% 处，单文件循环 3/20 复现）：
    worker 只要在执行期间持有对话框的强引用（绑定方法、或 emit 前后短暂
    取回），线程退出/释放引用的那一刻就可能成为最后一个持有者，从而在
    **非 GUI 线程**销毁 QDialog → 堆损坏（`0xC0000374` / `0xC0000005`）。
    因此这里连信号都不在对话框上发，只发到进程级 `_WorkerBridge`。

    结果回主线程必须走 Qt 信号（auto connection 把回调投到接收者线程）：
    旧实现用 `QTimer.singleShot(0, _apply)`，timer 建在 worker 线程上、
    该线程没有事件循环，回调永不执行，按钮会永久停在「拉取中...」。
    """
    mounts, err = _fetch_mountpoints(url)
    try:
        _bridge().pull_finished.emit(token, mounts, err or "")
    except RuntimeError:
        pass


def _connect_worker(mgr, token) -> None:
    """后台连接线程体：只持 manager（普通对象）与 token，不碰对话框。"""
    ok = False
    try:
        ok = bool(mgr.start())
    except Exception as exc:
        logger.debug("NTRIP 连接线程失败（不记口令）: %s", exc)
        ok = False
    try:
        _bridge().connect_finished.emit(token, ok)
    except RuntimeError:
        pass


class NtripConfigDialog(QDialog):
    """NTRIP caster 配置对话框（非模态）。

    用法：
        dlg = NtripConfigDialog(parent=main_window)
        dlg.apply_config(saved_dict)   # 从 gui_config.json 回填
        dlg.show()                     # 非模态
        # 关闭/保存时 main_window 调 dlg.get_config() 取当前配置
    """

    #: 后台线程连接完成后回主线程更新 UI（线程安全）
    _connect_finished = Signal(bool)
    #: 后台拉取挂载点结果回主线程：(mounts, err)。worker 线程不能直接碰控件。
    _pull_finished = Signal(object, str)

    def __init__(self, parent: Optional[QWidget] = None,
                 manager: Optional[NTRIPManager] = None):
        super().__init__(parent)
        self.setWindowTitle("NTRIP 设置")
        self.setMinimumWidth(460)
        self.setModal(False)  # 非模态：主窗口运行时可保持打开

        # 复用外部传入的 manager，否则自建一个（测试时可 mock）
        self._manager: NTRIPManager = manager if manager is not None else NTRIPManager()

        self._build_ui()

        # 1s 轮询 manager 收流字节数 + 连接状态
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self._refresh_status)
        # 状态轮询只在面板可见时跑：不可见时没人看，1s 一次纯空转。

        # 后台连接/拉取结果回主线程（同步调用路径仍走本对象信号）
        self._connect_finished.connect(self._on_connect_finished)
        self._pull_finished.connect(self._on_pull_finished)

        # 后台线程的结果经进程级桥投递；token 按身份区分本对话框的请求
        self._worker_token = object()
        self._workers = _bridge()
        self._workers.pull_finished.connect(self._on_worker_pull_finished)
        self._workers.connect_finished.connect(
            self._on_worker_connect_finished)

        self._set_state("idle")

    def showEvent(self, event):  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def hideEvent(self, event):  # noqa: N802 - Qt 命名
        self._poll_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # ---- 状态行：颜色圆点 + 文字 ----
        status_row = QHBoxLayout()
        self._dot_label = QLabel()
        self._dot_label.setMinimumWidth(14)
        self._dot_label.setMaximumWidth(24)
        self._state_label = QLabel("未连接")
        self._state_label.setStyleSheet("font-weight: 600;")
        status_row.addWidget(self._dot_label)
        status_row.addWidget(self._state_label)
        status_row.addStretch()
        root.addLayout(status_row)

        # ---- caster 表单 ----
        group = QGroupBox("Caster 配置")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)

        self.host_edit = QLineEdit()
        self.host_edit.setPlaceholderText("ntrip.example.com")
        self.host_edit.setToolTip(
            "Caster 是分发 NTRIP 差分改正数的服务器；这里填它的域名或 IP"
            "（如 ntrip.example.com），不清楚就问服务商，端口通常是 2101")
        form.addRow("Caster 主机:", self.host_edit)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(NTRIP_DEFAULT_PORT)  # 默认 2101
        self.port_spin.setToolTip(
            "服务器端口；NTRIP 服务默认 2101，服务商另有说明时按说明填")
        form.addRow("端口:", self.port_spin)

        # mountpoint 下拉（可编辑，允许手输）
        self.mount_combo = QComboBox()
        self.mount_combo.setEditable(True)
        self.mount_combo.setMinimumWidth(220)
        self.mount_combo.setToolTip(
            "挂载点（Mountpoint）：caster 上的数据流名称，"
            "可点「拉取挂载点列表」选取")
        form.addRow("挂载点:", self.mount_combo)

        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("anonymous")
        form.addRow("用户名:", self.user_edit)

        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.Password)  # 密码遮挡
        self.pass_edit.setPlaceholderText("(本地明文保存，不打印日志)")
        form.addRow("密码:", self.pass_edit)

        root.addWidget(group)

        # ---- 拉取挂载点列表 ----
        pull_row = QHBoxLayout()
        self.pull_btn = QPushButton("拉取挂载点列表")
        self.pull_btn.clicked.connect(self._pull_mountpoints)
        pull_row.addStretch()
        pull_row.addWidget(self.pull_btn)
        root.addLayout(pull_row)

        # ---- 连接 / 断开 ----
        btn_row = QHBoxLayout()
        self.connect_btn = QPushButton("连接")
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.disconnect_btn = QPushButton("断开")
        self.disconnect_btn.clicked.connect(self._on_disconnect_clicked)
        self.disconnect_btn.setEnabled(False)
        btn_row.addStretch()
        btn_row.addWidget(self.connect_btn)
        btn_row.addWidget(self.disconnect_btn)
        root.addLayout(btn_row)

    # ------------------------------------------------------------------
    # 配置读写（供 main_window 持久化往返）
    # ------------------------------------------------------------------
    def get_config(self) -> Dict[str, object]:
        """取当前表单值，返回可写入 gui_config.json 的 ntrip 段。

        注意：键名用 "username"（与任务约定一致）；密码明文返回，绝不 log。
        """
        return {
            "host": self.host_edit.text().strip(),
            "port": int(self.port_spin.value()),
            "mountpoint": self.mount_combo.currentText().strip(),
            "username": self.user_edit.text(),
            "password": self.pass_edit.text(),
        }

    def apply_config(self, cfg: Optional[Dict]) -> None:
        """把 gui_config.json 里的 ntrip 段回填到表单（缺字段安全兜底）。"""
        if not isinstance(cfg, dict):
            return
        self.host_edit.setText(str(cfg.get("host", "") or ""))
        try:
            self.port_spin.setValue(int(cfg.get("port", NTRIP_DEFAULT_PORT)
                                        or NTRIP_DEFAULT_PORT))
        except (TypeError, ValueError):
            self.port_spin.setValue(NTRIP_DEFAULT_PORT)
        mp = str(cfg.get("mountpoint", "") or "")
        if mp:
            # 已有项则选中，否则先加进去（可编辑下拉）
            idx = self.mount_combo.findText(mp)
            if idx >= 0:
                self.mount_combo.setCurrentIndex(idx)
            else:
                self.mount_combo.addItem(mp)
                self.mount_combo.setCurrentText(mp)
        self.user_edit.setText(str(cfg.get("username", "") or ""))
        self.pass_edit.setText(str(cfg.get("password", "") or ""))

    # ------------------------------------------------------------------
    # 拉取挂载点列表（HTTP GET / + Ntrip-Version 头）
    # ------------------------------------------------------------------
    def _pull_mountpoints(self):
        host = self.host_edit.text().strip()
        if not host:
            QMessageBox.warning(self, "拉取失败", "请先填写 Caster Host。")
            return
        port = int(self.port_spin.value())
        url = f"http://{host}:{port}/"

        self.pull_btn.setEnabled(False)
        self.pull_btn.setText("拉取中...")
        # 网络请求放后台线程，避免卡死 UI；线程只持 token + url，不碰对话框
        # （见 _pull_mountpoints_worker 的实测记录）。
        threading.Thread(
            target=_pull_mountpoints_worker,
            args=(self._worker_token, url), daemon=True
        ).start()

    def _on_worker_pull_finished(self, token, mounts, err: str) -> None:
        """桥回调（主线程）：只认本对话框发出的那一笔请求。"""
        if token is not self._worker_token:
            return
        self._on_pull_finished(mounts, err)

    def _pull_worker(self, url: str):
        """同步拉取版（测试与旧调用点）：结果经信号投回 GUI 线程。"""
        mounts, err = _fetch_mountpoints(url)
        try:
            self._pull_finished.emit(mounts, err or "")
        except RuntimeError:
            # 对话框已销毁、接收端自动断开：结果无人接收，安静丢弃。
            pass

    def _on_pull_finished(self, mounts, err: str) -> None:
        """拉取收尾（主线程）：先恢复按钮，再按结果写列表或给出原因。"""
        self.pull_btn.setEnabled(True)
        self.pull_btn.setText("拉取挂载点列表")
        mounts = list(mounts or [])
        if err and not mounts:
            QMessageBox.warning(self, "拉取挂载点失败", err)
            return
        # 保留当前已填的 mountpoint，其余清空后填入
        current = self.mount_combo.currentText()
        self.mount_combo.clear()
        self.mount_combo.addItems(mounts)
        if current:
            idx = self.mount_combo.findText(current)
            self.mount_combo.setCurrentIndex(idx if idx >= 0 else 0)
        QMessageBox.information(
            self, "拉取完成", f"共获取 {len(mounts)} 个挂载点。")

    # ------------------------------------------------------------------
    # 连接 / 断开（复用 NTRIPManager）
    # ------------------------------------------------------------------
    def _on_connect_clicked(self):
        cfg = self.get_config()
        if not cfg["host"] or not cfg["mountpoint"]:
            QMessageBox.warning(
                self, "无法连接", "请填写 Caster Host 与 Mountpoint。")
            return

        # 构造 NTRIPManager 配置（注意 NTRIPManager.load_config 读 "user" 键）
        mgr_cfg = {
            "host": cfg["host"],
            "port": cfg["port"],
            "mountpoint": cfg["mountpoint"],
            "user": cfg["username"],
            "password": cfg["password"],
            "enabled": True,
        }
        try:
            self._manager.load_config(mgr_cfg)
        except Exception as exc:
            logger.debug("NTRIP 配置下发失败（不记口令）: %s", exc)

        self._set_state("busy")
        self.connect_btn.setEnabled(False)

        # NTRIPStream.connect() 会阻塞在 socket 握手（最长 timeout），放后台线程。
        # 线程体只持 manager，不持对话框（见 _connect_worker 的实测记录）。
        threading.Thread(target=_connect_worker,
                         args=(self._manager, self._worker_token),
                         daemon=True).start()

    def _on_worker_connect_finished(self, token, ok: bool) -> None:
        """桥回调（主线程）：只认本对话框发出的那一笔请求。"""
        if token is not self._worker_token:
            return
        self._on_connect_finished(ok)

    def _on_connect_finished(self, ok: bool):
        self.connect_btn.setEnabled(True)
        if ok:
            self._set_state("connected")
        else:
            self._set_state("idle")
            QMessageBox.warning(
                self, "连接失败",
                "无法连接 NTRIP caster。\n请检查 host/port/挂载点/账号后重试。")

    def _on_disconnect_clicked(self):
        try:
            self._manager.stop()
        except Exception as exc:
            logger.debug("NTRIP 停止失败，界面仍按未连接呈现: %s", exc)
        self._set_state("idle")

    # ------------------------------------------------------------------
    # 状态指示（红/黄/绿 + 字节数）
    # ------------------------------------------------------------------
    def _set_state(self, state: str):
        """state: idle / busy / connected / unconfigured。"""
        if state == "connected":
            color, text = _COLOR_OK, "已连接"
        elif state == "busy":
            color, text = _COLOR_BUSY, "连接中..."
        elif state == "unconfigured":
            color, text = _COLOR_IDLE, "未配置"
        else:
            color, text = _COLOR_IDLE, "未连接"
        self._dot_label.setPixmap(_make_dot(color))
        self._state_label.setText(text)
        self._state_label.setStyleSheet(f"color: {color}; font-weight: 600;")
        # 按钮可用性
        if state == "connected":
            self.disconnect_btn.setEnabled(True)
            self.connect_btn.setEnabled(False)
        elif state == "busy":
            self.disconnect_btn.setEnabled(False)
            self.connect_btn.setEnabled(False)
        else:
            self.disconnect_btn.setEnabled(False)
            self.connect_btn.setEnabled(True)
        self._refresh_bytes_only()

    def _refresh_bytes_only(self):
        """仅刷新字节数后缀（_set_state 与 1s 轮询共用）。"""
        base = self._state_label.text().split(" (字节数")[0]
        try:
            stats = self._manager.stats()
        except Exception as exc:
            logger.debug("NTRIP 字节数读取失败，按 0 显示: %s", exc)
            stats = {}
        if base == "已连接":
            n = int(stats.get("bytes_received", 0) or 0)
            self._state_label.setText(f"已连接 (字节数: {n})")
        else:
            self._state_label.setText(base)

    def _refresh_status(self):
        """1s QTimer：根据 manager.stats() 同步连接状态与字节数。"""
        try:
            stats = self._manager.stats()
            connected = bool(stats.get("connected", False))
        except Exception as exc:
            logger.debug("NTRIP 轮询状态读取失败，回落未连接: %s", exc)
            connected = False
        cur = self._state_label.text()
        if connected:
            if cur.split(" (字节数")[0] != "已连接":
                self._set_state("connected")
            else:
                self._refresh_bytes_only()
        else:
            # 若之前认为已连接但流断了，回落未连接
            if cur.split(" (字节数")[0] == "已连接":
                self._set_state("idle")

    # ------------------------------------------------------------------
    # 关闭时清理
    # ------------------------------------------------------------------
    def closeEvent(self, event):
        try:
            self._poll_timer.stop()
        except Exception as exc:
            logger.debug("NTRIP 轮询定时器停止失败，随对话框析构回收: %s", exc)
        super().closeEvent(event)
