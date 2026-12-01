# SPDX-License-Identifier: MIT
import os
"""
MBDSDR AI 对话面板
===================
自然语言指令输入、对话历史、执行步骤视图（结构化步骤卡）。
AI 是技能触发入口（用户对模型说才触发），不是功能按钮。
使用真正的 MBDSDRAgent（LLM 驱动，支持工具调用、上下文管理、记忆系统）。
"""

import json
import logging
import re
from datetime import datetime
from html import escape as _esc
from typing import Optional, List, Dict, Any, Tuple

from PySide6.QtCore import Qt, Signal, Slot, QTimer, QThread, QObject, QUrl
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTextEdit, QLineEdit, QFrame, QGroupBox, QComboBox,
    QSplitter, QSizePolicy, QMessageBox, QScrollArea, QFileDialog,
    QDialog, QToolTip
)
from PySide6.QtGui import (
    QFont, QTextCursor, QTextDocument, QImage, QImageReader, QPixmap
)

logger = logging.getLogger(__name__)

# 尝试导入 AI 内核
try:
    from mbdsdr_ai import MBDSDRAgent, AgentConfig
    from mbdsdr_ai.config import ConfigStore, last_error, normalize_config_keys
    AI_CORE_AVAILABLE = True
except ImportError:
    AI_CORE_AVAILABLE = False
    normalize_config_keys = None
    ConfigStore = None  # type: ignore[assignment]
    last_error = None  # type: ignore[assignment]

try:  # pragma: no cover - 失败消息整形（clean_exc 战役先例），缺失时退化原文
    from mbdsdr_ai.tool_registry import clean_exc as _clean_exc
except Exception:  # noqa: BLE001
    def _clean_exc(e):  # type: ignore[misc]
        return str(e)

try:
    from local_agent_bridge import LocalAgentBridge
except ImportError:  # pragma: no cover - 模块缺失时对话栏退化为旧行为
    LocalAgentBridge = None
import ai_steps  # noqa: E402  # 步骤卡投影（Qt 无关）
import confirm_flow  # noqa: E402  # 模型链路确认条状态机（Qt 无关）
from tokens import tokens as _tok  # noqa: E402

# AI 调用失败分流：按 error_code / HTTP 状态给出**不同的**下一步。
# 旧写法把 401、模型名不存在、429、超时全说成「检查 API Key 与网络后重试」，
# 与 error_catalog 的「不可重试的码不得建议重试」直接冲突——401 原样重发
# 永远还是 401。这里只有「等一等还有意义」的类别才出现「重试」二字：
# 限流（429）、服务端 5xx、超时、连接失败；凭据 / 模型配置 / 离线 / 忙碌
# 一律给可执行动作，不诱导原样重试。
_AI_NEXT_STEPS = {
    "credential": (
        "发生了什么：服务端不认这次请求的身份（HTTP 401/403，或本地还没填 Key）。\n"
        "下一步：在右栏「AI 智能体」面板点右上角「配置」，重新粘贴完整的 "
        "API Key（sk- 开头），确认 Base URL 与服务商一致后点「确定」再发一次。"
        "同一个 Key 再发结果不会变，不要反复点「发送」。"
    ),
    "config": (
        "发生了什么：请求被服务端拒绝（HTTP 400）或模型名不存在——通常是模型名"
        "写错，或这个账号没有该模型的权限。\n"
        "下一步：在右栏「AI 智能体」→ 右上角「配置」，把「模型」改成服务商"
        "控制台里显示的完整模型 ID（如 Qwen/Qwen3-VL-8B-Thinking），Base URL 与模型"
        "必须属于同一家服务商。保存后重新发送。"
    ),
    "rate_limit": (
        "发生了什么：服务端限流（HTTP 429），请求没被拒绝，只是当前太频繁或"
        "额度用尽。\n"
        "下一步：等 60 秒再点「发送」重试；仍被限流就去服务商控制台看当日额度"
        "与并发上限。连续快速重发会延长限流时间。"
    ),
    "server": (
        "发生了什么：模型服务端出错（HTTP 5xx），与本地配置无关。\n"
        "下一步：等几十秒后点「发送」重试；连续多次 5xx 时去服务商状态页确认"
        "故障，不需要改 API Key 或模型名。"
    ),
    "timeout": (
        "发生了什么：模型请求超时（网络慢或上下文过长），连接本身是通的。\n"
        "下一步：直接点「发送」重试；反复超时就缩短问题（少带历史）或在"
        "「配置」里换更快的模型。"
    ),
    "network": (
        "发生了什么：连不上模型服务（DNS / 网络 / 代理拦截），请求没有到达"
        "服务端。\n"
        "下一步：确认本机网络与代理设置（Base URL 是否可达），关掉错误的系统"
        "代理后点「发送」重试；公司网络需要代理时在代理里放行该域名。"
    ),
    "offline": (
        "发生了什么：当前处于离线模式（MBDSDR_OFFLINE），模型 API 需要联网，"
        "已被本地拒绝。\n"
        "下一步：关闭离线模式并联网后再发；离线时仍可用本地工具协商"
        "（不经过语言模型）。"
    ),
    "busy": (
        "发生了什么：上一条请求还在处理，这次输入没有发出（没有排队）。\n"
        "下一步：等上一条结束再点「发送」，或先点「取消」中止当前请求。"
    ),
    "image": (
        "发生了什么：本轮附带的图片没有被接受（文件不存在、类型不支持、"
        "文件为空或 data URL 格式坏）。\n"
        "下一步：确认图片仍在原路径，扩展名为 png/jpg/jpeg/webp/gif 且文件"
        "非空，然后重新点「图片」选择附件再发送。本轮没有把图片悄悄当成"
        "纯文本发出去。"
    ),
    "unknown": (
        "发生了什么：AI 调用失败，错误原文见上。\n"
        "下一步：先看原文里的 HTTP 状态码或异常名——凭据问题在右栏「AI 智能体」"
        "→ 右上角「配置」里换 API Key / 模型，网络问题检查代理。"
        "在配置或网络没有任何变化时，不要反复点「发送」。"
    ),
}


def _ai_failure_kind(error_code: str = "", error_text: str = "") -> str:
    """把错误码 / 错误原文归到 _AI_NEXT_STEPS 的一个类别。

    优先用 error_code（模型链路总是带 llm_*），缺失时退回 HTTP 状态与关键词，
    兼容 ``_on_ai_error`` 只拿得到异常文本的路径。
    """
    code = (error_code or "").strip().lower()
    text = error_text or ""
    low = text.lower()
    status = 0
    m = re.search(r"HTTP\s*(\d{3})", text)
    if m:
        status = int(m.group(1))

    if code in ("image_not_found", "image_type_unsupported",
                "image_invalid", "image_read_failed"):
        return "image"
    if code == "api_key_not_set":
        return "credential"
    if code == "llm_offline":
        return "offline"
    if code == "agent_busy":
        return "busy"
    if code == "llm_rate_limited" or status == 429 or "429" in low \
            or "rate limit" in low or "限流" in text:
        return "rate_limit"
    if code == "llm_timeout" or "timeout" in low or "timed out" in low \
            or "超时" in text:
        return "timeout"
    if code == "llm_http_5xx" or status >= 500:
        return "server"
    if code == "llm_unreachable" or "connection" in low or "proxy" in low \
            or "不可达" in text or "连接失败" in text:
        return "network"
    if status in (401, 403) or "unauthorized" in low or "forbidden" in low \
            or "invalid api key" in low or "authentication" in low:
        return "credential"
    if code == "llm_http_4xx" or status:
        # 其余 4xx：本地请求内容/模型名不被接受，改配置才有意义。
        return "config"
    if "model" in low and ("not" in low or "invalid" in low):
        return "config"
    if "模型" in text and ("不存在" in text or "无效" in text):
        return "config"
    return "unknown"


def _failure_guidance(error_code: str = "", error_text: str = "") -> str:
    """失败说明：发生了什么 / 下一步（按类别分流，不可重试的类别不提「重试」）。"""
    return _AI_NEXT_STEPS[_ai_failure_kind(error_code, error_text)]


def _chat_colors() -> dict:
    """对话区配色（全部从 tokens 取，不再写死浅色）。

    历史包袱：本面板 2026-10 按浅色主题写的（light_* 令牌 = 米白气泡 +
    深灰字）。整机换 CarWith 深色后，对话区变成一块刺眼的米白色板砖，
    标题字 #3D3D3D 压在黑底上几乎看不见。这里统一映射到深色令牌：
    AI 气泡中性、用户气泡偏冷，角色靠左侧 3px 竖条 + 8pt 标签区分，
    不靠大面积亮色（SDR++ 原则：强调色只点一处）。
    """
    c = _tok().COLORS
    return {
        "panel_bg": c.get("card_1", "#1f1f1f"),
        # COLORS 顶层从来没有 "grid"（grid 只在 THEMES 的嵌套主题表里），
        # 旧写法恒走兜底。描边统一取 card_3，随当前主题走。
        "panel_border": c.get("grid", c.get("card_3", "#35373c")),
        "text": c.get("gray_100", "#d9d9d9"),
        "text_secondary": c.get("gray_200", "#939393"),
        "ai_bg": "#232528",
        "ai_edge": c.get("success", "#6BA89A"),
        "user_bg": c.get("card_2", "#2b2c2f"),
        "user_edge": c.get("accent", "#919cac"),
        "sys_bg": "#241f16",
        # 对话区是固定深底（不随主题变），状态色按真实底色取：浅色主题的
        # 压暗琥珀放到 #241f16 上只有 3.25:1。
        "sys_text": _tok().status_color("warning", bg="#241f16"),
    }


# 快捷指令（这些是提示用户可以说什么，不是直接执行的功能按钮）
QUICK_COMMANDS = [
    "找一个信号强的 FM 电台",
    "扫频 87-108 MHz 找所有电台",
    f"调谐到 {_tok().AI['demo_freq_mhz']} MHz 并录 30 秒",
    "当前信号质量怎么样",
    "获取 GPS 定位",
    "查看 9 轴姿态",
    "自动找干扰源方向",
    "识别当前信号制式",
]


class LocalWorker(QObject):
    """本地能力协商 Worker：工具可能是硬件读取，不能压在 UI 线程上。"""
    finished = Signal(dict)

    def __init__(self, bridge, text: str, confirm: bool,
                 only_tool=None, only_args=None):
        super().__init__()
        self.bridge = bridge
        self.text = text
        self.confirm = confirm
        self.only_tool = only_tool
        self.only_args = only_args

    @Slot()
    def run(self):
        try:
            self.finished.emit(self.bridge.handle(
                self.text, confirm=self.confirm,
                only_tool=self.only_tool, only_args=self.only_args))
        except Exception as e:
            self.finished.emit({
                "mode": "local", "status": "failed", "cards": [],
                "culture": [], "tasks": [], "hooks": [], "suggestions": [],
                "reply": "本地能力协商出错：%s: %s" % (type(e).__name__, e),
            })


class ConfirmedToolWorker(QObject):
    """用户在确认条上点「允许执行」后，带一次性 token 重放那一次工具调用。

    执行入口仍是 ``ToolRegistry.call_from_model``——与模型链路完全同一条门，
    不在桌面另造放行逻辑。token 由 ``tx_guard.issue_confirmation`` 签发，
    绑定工具名 + 参数摘要，消费一次即作废。
    """
    finished = Signal(str, dict)  # (request_id, ToolResult.to_dict())

    def __init__(self, agent, request_id: str, tool_name: str,
                 args: Dict[str, Any], token: str):
        super().__init__()
        self.agent = agent
        self.request_id = request_id
        self.tool_name = tool_name
        self.args = dict(args or {})
        self.token = token

    @Slot()
    def run(self):
        request_id = self.request_id
        try:
            call_args = dict(self.args)
            call_args["confirm_token"] = self.token
            tool_call = {
                "id": "confirm_" + request_id,
                "type": "function",
                "function": {
                    "name": self.tool_name,
                    "arguments": json.dumps(call_args, ensure_ascii=False),
                },
            }
            result = self.agent.tool_registry.call_from_model(tool_call)
            payload = (result.to_dict() if hasattr(result, "to_dict")
                       else dict(result or {}))
        except Exception as e:  # noqa: BLE001 —— 执行失败必须回执，不静默
            payload = {
                "success": False,
                "content": f"确认后执行失败：{type(e).__name__}: {e}",
                "tool_name": self.tool_name,
                "args": dict(self.args),
                "error": f"{type(e).__name__}: {e}",
            }
        self.finished.emit(request_id, payload)


class AIWorker(QObject):
    """后台 AI 调用 Worker（避免 UI 卡顿）。"""
    finished = Signal(dict)  # 结果
    error = Signal(str)     # 错误
    delta = Signal(str)     # 流式增量文本

    def __init__(self, agent: "MBDSDRAgent", user_input: str,
                 images: Optional[List[str]] = None):
        super().__init__()
        self.agent = agent
        self.user_input = user_input
        self.images = list(images or [])

    @Slot()
    def run(self):
        try:
            if self.images:
                result = self.agent.chat(
                    self.user_input,
                    on_delta=lambda d: self.delta.emit(d),
                    images=list(self.images),
                )
            else:
                # 无附件时保持旧调用签名（不给所有 agent 替身强加 images 参数）
                result = self.agent.chat(
                    self.user_input,
                    on_delta=lambda d: self.delta.emit(d),
                )
            self.finished.emit(result)
        except Exception as e:
            # 只给可读失败原因，不把英文堆栈漏进对话区（clean_exc 战役先例）
            self.error.emit(_clean_exc(e))


def _forwardable_args(raw_args: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """把 tool_call 的 arguments 归一成可下发的 dict。

    返回 ``(args, "")`` 表示可下发；``(None, 原因)`` 表示参数不可用、不得下发。
    None / 空白串视为「这次调用本来就没参数」（可下发空 dict）；字符串按 JSON
    解析，解析失败或结果不是对象都算参数坏——转发的是硬件指令，宁可不下发
    也不拿空参数去猜。
    """
    if raw_args is None:
        return {}, ""
    if isinstance(raw_args, dict):
        return raw_args, ""
    if isinstance(raw_args, str):
        if not raw_args.strip():
            return {}, ""
        try:
            parsed = json.loads(raw_args)
        except ValueError as exc:
            return None, f"参数不是合法 JSON（{type(exc).__name__}: {exc}）"
        if not isinstance(parsed, dict):
            return None, f"参数解析结果不是 JSON 对象（{type(parsed).__name__}）"
        return parsed, ""
    return None, f"参数类型不受支持（{type(raw_args).__name__}）"


def issue_desktop_confirmation(tool_name: str,
                               args: Optional[Dict[str, Any]]) -> str:
    """桌面确认面：为这次真实点击签发绑定动作摘要的一次性 token。

    只有这里（以及测试/受信任脚本）可以调用，模型永远拿不到签发能力。
    ``source="desktop"`` 让审计能区分「用户在本机点过」与「模型自报」。
    """
    from mbdsdr_ai.tx_guard import issue_confirmation
    return issue_confirmation(tool_name, args, source="desktop",
                              note="桌面确认执行")


#: 对话区用户气泡缩略图的最大边（px）。QTextEdit 不能嵌入 QWidget，
#: 缩略图以文档内嵌图片（外层包可点击锚点）呈现，尺寸信息同时写进
#: QTextImageFormat，便于按「最大边 + 等比」校验。
THUMBNAIL_MAX_EDGE = 144


class _ConversationView(QTextEdit):
    """只读对话历史视图：内嵌缩略图可点击。

    QTextEdit 没有 ``anchorClicked``（那是 QTextBrowser 的），这里在
    ``mouseReleaseEvent`` 里用 ``anchorAt`` 取锚点，只对缩略图的
    ``mbdsdr-image:N`` href 发信号；普通文本消息行为不变。
    文档图片本身没有 tooltip 语义，悬停时按锚点反查文件名——只显示文件名，
    绝不把本机路径带到用户可见面。
    """

    image_clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thumb_names: Dict[str, str] = {}
        self.setMouseTracking(True)

    def set_thumbnail_name(self, href: str, name: str) -> None:
        self._thumb_names[href] = name

    def mouseReleaseEvent(self, event):
        href = self.anchorAt(event.position().toPoint())
        if href:
            self.image_clicked.emit(href)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        href = self.anchorAt(event.position().toPoint())
        name = self._thumb_names.get(href, "") if href else ""
        if name:
            QToolTip.showText(event.globalPosition().toPoint(), name, self)
        super().mouseMoveEvent(event)


class AIPanel(QWidget):
    """AI 对话面板。"""

    # 配置文件路径
    CONFIG_DIR = os.path.expanduser("~/.mbdsdr")
    CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
    #: 附件选择过滤；真正的类型/存在性校验在 agent（backend 权威），
    #: 前端只负责把用户选的路径原样交出去，不自己判成功。
    IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.webp *.gif)"

    # 信号：请求调用工具（外部 MCP 客户端处理）
    tool_call_requested = Signal(str, dict)  # (tool_name, params)
    # 信号：自然语言指令
    command_submitted = Signal(str)
    # 信号：一轮 AI 回复的最终文本（流式内容的完整版；星象仪形态覆盖卡用）。
    # 与对话区解耦：覆盖卡只读不复写面板，历史仍以面板为准。
    reply_received = Signal(str)
    # 信号：天空动作请求的一轮协商结束（action, satellite, tool_requested）。
    # 主窗口据此把「意图」与「真实状态」对齐（模型判定不执行时要把按钮回弹）。
    sky_action_resolved = Signal(str, str, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._conversation: List[Dict] = []
        self._tool_log: List[ai_steps.StepRecord] = []
        self.agent: Optional["MBDSDRAgent"] = None
        #: AI 侧 SDR 会话（桌面委托）。惰性解析宿主窗口，首次工具调用才取，
        #: 见 desktop/ai_sdr_session.py 与 docs/COORDINATION.md 等待项。
        self._sdr_session_obj = None
        self._worker_thread: Optional[QThread] = None
        self._worker: Optional[AIWorker] = None
        self._is_processing = False
        # 待发送的图片附件（本机路径）。只在面板里显示文件名；路径仅交给 agent，
        # 不进对话文本、不写日志（agent 的会话日志只记图片数量）。
        self._attachments: List[str] = []
        # 已发送消息的缩略图登记：href → (本机路径, 文件名)。路径只用于点击
        # 预览时重新读原图，绝不写进文档资源名/会话文本/工具提示。
        self._thumb_sources: Dict[str, Tuple[str, str]] = {}
        self._thumb_seq = 0
        # 非模态大图预览对话框；持有引用避免 Python 侧提前回收。
        self._preview_dialogs: List[QDialog] = []
        # 流式状态默认位：finished 槽可能先于（或压根没有）_call_ai 被触发，
        # 没有默认位会在 _on_ai_finished 里 AttributeError 撞死。
        self._streamed_any = False
        # MCP 硬件工具挂起区：agent 可能稍后才创建（配置 API Key 后），
        # 已取到的硬件工具 schema + 调用 handler 缓存起来，重建 agent 时补注册。
        self._pending_mcp: Optional[tuple] = None
        self._mcp_tool_names: set = set()
        # 天空动作请求的待结算状态（按钮触发的协商轮次）
        self._pending_sky: Optional[Dict[str, str]] = None
        # 本地能力协商（无 API Key 时的真实工具路由）+ 常驻状态
        self._bridge = None
        self._local_thread = None
        self._local_worker = None
        self._local_busy = False
        self._saved_config = self._load_config()
        self._build_ui()
        self._init_model_confirm()
        self._add_welcome_message()

    #: 本面板在 config.json 里**拥有**的键。写盘只提交这几个键，绝不整份写回
    #: 构造期快照（那会把设置面板刚写入的排序/观测站等键顶掉，典型事故是
    #: api_key 被旧快照回滚）。
    OWNED_KEYS = ("api_key", "base_url", "model")

    @classmethod
    def _load_config(cls) -> Dict[str, Any]:
        """从配置文件加载 API 配置。

        读后迁移：旧键 api_base 一次性归一为 base_url 并回写（见
        mbdsdr_ai.config.normalize_config_keys），消除同文件键名打架。
        回写同样走 :class:`ConfigStore`，锁内重读后才改，不覆盖并发写入。
        """
        if ConfigStore is None:
            try:
                if os.path.exists(cls.CONFIG_FILE):
                    with open(cls.CONFIG_FILE, "r", encoding="utf-8") as f:
                        return json.load(f)
            except Exception as exc:
                # 兜底路径（AI 内核不可用时）：读坏了仍按空配置继续，但原因要
                # 可查——否则「没配过」和「配置坏了」在界面上是同一件事。
                logger.warning("兜底读配置失败，按空配置继续：%s | %s: %s",
                               cls.CONFIG_FILE, type(exc).__name__, exc)
            return {}
        store = ConfigStore(cls.CONFIG_FILE)
        try:
            data = store.read()
        except Exception as exc:
            # 读盘失败（损坏/权限/IO）与「还没配过」不能同貌：界面仍按空配置
            # 降级（调用方拿 {} 走未配置态），但路径与异常类型必须可查。
            logger.warning("读取配置失败，按空配置继续：%s | %s: %s",
                           cls.CONFIG_FILE, type(exc).__name__, exc)
            return {}
        if normalize_config_keys is None:
            return data
        normalized = normalize_config_keys(data)
        if normalized != data:
            def _migrate(disk: Dict[str, Any]) -> None:
                migrated = normalize_config_keys(disk)
                disk.clear()
                disk.update(migrated)
            store.update(_migrate)        # 一次性迁移回写
        return normalized

    #: 最近一次 ``_save_config`` 的失败原因；成功时为 None。调用方据此
    #: 决定能不能说「已保存」（写盘失败仍报完成态会让人重启后才发现丢配置）。
    _last_save_error: Optional[str] = None

    @classmethod
    def _save_config(cls, config: Dict[str, Any]) -> bool:
        """保存 API 配置（统一键名 base_url）。返回是否真的写盘成功。

        **只提交本面板拥有的 3 个键**（:attr:`OWNED_KEYS`），基线由
        :class:`ConfigStore` 在锁内从磁盘重读——文件里其他键（设置面板的
        采样参数、观测站坐标等）原样保留。
        """
        if ConfigStore is None:
            cls._last_save_error = "AI 内核不可用：配置未写入"
            return False
        if normalize_config_keys is not None:
            config = normalize_config_keys(config)
        payload = {k: config[k] for k in cls.OWNED_KEYS if k in config}

        def _submit(disk: Dict[str, Any]) -> None:
            disk.update(payload)

        try:
            os.makedirs(cls.CONFIG_DIR, exist_ok=True)
            ok = ConfigStore(cls.CONFIG_FILE).update(_submit)
        except Exception as e:  # noqa: BLE001 - 不抛给 UI，但必须让失败可见
            cls._last_save_error = f"{e.__class__.__name__}: {e}"
            return False
        cls._last_save_error = None if ok else (
            (last_error() if last_error else None) or "配置写入失败")
        return ok

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # 标题栏
        title_bar = QHBoxLayout()
        _t = _tok()
        title_label = QLabel(self.tr("AI 智能体"))
        # 标题/内核状态/常驻状态条三处随主题走（palette 角色）：浅色主题下
        # 原来的白字只有 1.11:1。对话区仍是固定深底，见 _chat_colors。
        title_label.setStyleSheet(
            "font-size: 11pt; font-weight: 600; color: palette(window-text);")
        title_bar.addWidget(title_label)
        title_bar.addStretch()

        # AI 内核状态指示
        self.ai_status_label = QLabel()
        self.ai_status_label.setStyleSheet(
            "font-size: 8pt; color: palette(placeholder-text);")
        self._update_ai_status()
        title_bar.addWidget(self.ai_status_label)

        # API Key 配置按钮
        self.config_btn = QPushButton(self.tr("配置"))
        self.config_btn.setMinimumHeight(24)
        self.config_btn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.config_btn.setStyleSheet("font-size: 8pt; padding: 2px 8px;")
        self.config_btn.clicked.connect(self._show_config)
        title_bar.addWidget(self.config_btn)

        # 弹出成自由窗口：右栏窄时对话挤成一团，用户自己决定它多大放哪。
        # 对齐用户「像真实桌面，想放哪儿放哪儿」「别老给他决定」。
        self.pop_btn = QPushButton("↗")
        self.pop_btn.setObjectName("aiPopBtn")
        self.pop_btn.setFixedWidth(26)
        self.pop_btn.setMinimumHeight(24)
        # 图标用「↗」（拿出去、单独开）：旧值「⧉」在部分字体上缺字形，
        # 显示成空方框；真正的空框是下面 padding 被子类样式吃掉造成的。
        self.pop_btn.setToolTip("把这个面板弹出成可拖动的自由窗口（也能再归位）")
        self.pop_btn.setStyleSheet(
            "font-size:10pt;background:transparent;"
            "color:palette(placeholder-text);"
            "border:1px solid palette(mid);border-radius:5px;"
            "padding:0px;")  # 全局 QSS 的 8px/18px 内边距会把这个 26px 窄按钮的
                              # 内容区压成负宽度——文字一个像素都画不出来（实拍空方框）
        self.pop_btn.clicked.connect(self._pop_out)
        title_bar.addWidget(self.pop_btn)

        layout.addLayout(title_bar)

        # ---- 常驻状态条：Agent 内核 / 编排任务 / Hooks 事件一直看得见 ----
        # 用户 2026-11-08：「人工智能编排有没有？包括 Hooks，包括常驻化」。
        # 数字全部从 live_state() 读本进程真实对象，不是 UI 上画的假状态。
        self.live_btn = QPushButton()
        self.live_btn.setObjectName("agentLiveBar")
        self.live_btn.setMinimumHeight(22)
        self.live_btn.setMaximumHeight(30)
        self.live_btn.setStyleSheet(
            "QPushButton { text-align: left; padding: 2px 8px;"
            " background-color: palette(alternate-base);"
            " color: palette(window-text); border: 1px solid palette(mid);"
            " border-radius: 5px; font-size: 8pt; }"
            "QPushButton:hover { background-color: palette(button); }")
        self.live_btn.clicked.connect(self._toggle_live_details)
        layout.addWidget(self.live_btn)
        self.live_details = QLabel("")
        self.live_details.setWordWrap(True)
        self.live_details.setTextFormat(Qt.RichText)
        self.live_details.setVisible(False)
        self.live_details.setStyleSheet(
            "color: palette(placeholder-text); font-size: 8pt;"
            " padding: 4px 8px; background: palette(alternate-base);"
            " border-radius: 4px;")
        layout.addWidget(self.live_details)
        self._refresh_live_bar()

        # 对话历史
        _chat = _chat_colors()
        self.conversation_view = _ConversationView()
        self.conversation_view.image_clicked.connect(self._open_image_preview)
        self.conversation_view.setReadOnly(True)
        self.conversation_view.setStyleSheet(f"""
            QTextEdit {{
                background: {_chat['panel_bg']};
                border: 1px solid {_chat['panel_border']};
                border-radius: 6px;
                padding: 8px;
                font-size: 9pt;
                color: {_chat['text']};
            }}
        """)
        self.conversation_view.setMinimumHeight(150)
        layout.addWidget(self.conversation_view, 1)

        # 快捷指令：一行下拉，选一条即发送。
        # 旧实现把 4 条长中文按钮横排，右栏 340px 根本放不下，文字互相
        # 挤压/被裁（用户 2026-11-10：「里面内容写得乱七八糟」）。
        quick_group = QGroupBox("快捷指令（选一条即发送）")
        quick_group.setStyleSheet(
            f"QGroupBox {{ font-size: 8pt; color: {_t.COLORS['text_muted']}; "
            f"border: none; margin-top: 4px; }}")
        quick_layout = QHBoxLayout()
        quick_layout.setSpacing(6)
        quick_layout.setContentsMargins(0, 4, 0, 0)
        self.quick_combo = QComboBox()
        self.quick_combo.setMinimumHeight(26)
        self.quick_combo.addItem("选一条示例说法…", "")
        for cmd in QUICK_COMMANDS:
            self.quick_combo.addItem(cmd, cmd)
        self.quick_combo.activated.connect(self._on_quick_picked)
        quick_layout.addWidget(self.quick_combo, 1)
        quick_group.setLayout(quick_layout)
        layout.addWidget(quick_group)

        # 人工门确认条：gated 工具在这里显式确认，绝不自动动设备。
        # QTextEdit 不能嵌入 QWidget，所以按钮挂在真实容器上而非对话流里。
        self._confirm_bar = QWidget()
        self._confirm_bar.setVisible(False)
        self._confirm_layout = QHBoxLayout(self._confirm_bar)
        self._confirm_layout.setContentsMargins(0, 0, 0, 0)
        self._confirm_layout.setSpacing(6)
        self._confirm_layout.addStretch(1)
        layout.addWidget(self._confirm_bar)

        # 模型链路确认条：每张卡写清「做什么 / 哪台设备或目标 / 多久 /
        # 能不能撤回」，并保留执行后的状态流转（已受理·未完成 → 完成/失败）。
        self._model_confirm_bar = QWidget()
        self._model_confirm_bar.setVisible(False)
        self._model_confirm_layout = QVBoxLayout(self._model_confirm_bar)
        self._model_confirm_layout.setContentsMargins(0, 0, 0, 0)
        self._model_confirm_layout.setSpacing(4)
        layout.addWidget(self._model_confirm_bar)

        # 图片附件条：选中后显示「文件名 + 移除」chip，不预览大图。
        # 路径不写进对话文本；发送后整条清空。
        self.attach_bar = QWidget()
        self.attach_layout = QHBoxLayout(self.attach_bar)
        self.attach_layout.setContentsMargins(0, 0, 0, 0)
        self.attach_layout.setSpacing(4)
        self.attach_layout.addStretch(1)
        self.attach_bar.setVisible(False)
        layout.addWidget(self.attach_bar)

        # 输入栏
        input_bar = QHBoxLayout()
        input_bar.setSpacing(6)

        self.attach_btn = QPushButton(self.tr("图片"))
        self.attach_btn.setObjectName("aiAttachBtn")
        self.attach_btn.setFixedWidth(44)
        self.attach_btn.setMinimumHeight(28)
        self.attach_btn.setMaximumHeight(40)
        self.attach_btn.setToolTip(
            "附加本地图片（png/jpg/jpeg/webp/gif，可多选）")
        self.attach_btn.setStyleSheet(
            "QPushButton { font-size: 8pt; background: transparent;"
            " color: palette(placeholder-text);"
            " border: 1px solid palette(mid); border-radius: 6px;"
            " padding: 0px; }"
            "QPushButton:hover { background: palette(button); }")
        self.attach_btn.clicked.connect(self._on_pick_images)
        input_bar.addWidget(self.attach_btn)

        self.input_field = QLineEdit()
        self.input_field.setPlaceholderText("对 AI 说点什么...（如：扫频找台、调谐、录音）")
        self.input_field.setMinimumHeight(22)
        self.input_field.setStyleSheet(f"""
            QLineEdit {{
                padding: 6px 10px;
                border: 1px solid {_t.COLORS['gray_200']};
                border-radius: 6px;
                font-size: 9pt;
                background: {_t.COLORS['card_1']};
                color: {_t.COLORS['gray_100']};
            }}
            QLineEdit:focus {{ border-color: {_t.COLORS['accent']}; }}
        """)
        self.input_field.returnPressed.connect(self._on_submit)
        input_bar.addWidget(self.input_field, 1)

        self.send_btn = QPushButton(self.tr("发送"))
        self.send_btn.setMinimumHeight(28)
        self.send_btn.setMaximumHeight(40)
        self.send_btn.setStyleSheet(f"""
            QPushButton {{
                padding: 4px 16px;
                background: {_t.COLORS['accent_warm']};
                color: white;
                border: none;
                border-radius: 6px;
                font-size: 9pt;
                font-weight: 500;
            }}
            QPushButton:hover {{ background: {_t.COLORS['accent_warm_hover']}; }}
            QPushButton:disabled {{ background: {_t.COLORS['disabled_gray']}; }}
        """)
        self.send_btn.clicked.connect(self._on_submit)
        input_bar.addWidget(self.send_btn)

        layout.addLayout(input_bar)

        # 执行步骤视图（可折叠）：结构化步骤卡，字段对齐
        # cpp/src/ui/task_steps_view.h（StepResult：工具/关键参数/状态/结果摘要/耗时）
        self.tool_log_group = QGroupBox("执行步骤")
        self.tool_log_group.setStyleSheet(
            f"QGroupBox {{ font-size: 8pt; color: {_t.COLORS['text_muted']}; "
            f"border: none; margin-top: 4px; }}")
        tool_log_layout = QVBoxLayout()
        tool_log_layout.setContentsMargins(0, 4, 0, 0)
        self.step_list_host = QWidget()
        self.step_list_layout = QVBoxLayout(self.step_list_host)
        self.step_list_layout.setContentsMargins(2, 2, 2, 2)
        self.step_list_layout.setSpacing(4)
        self.step_list_layout.addStretch(1)
        step_scroll = QScrollArea()
        step_scroll.setWidgetResizable(True)
        step_scroll.setFrameShape(QFrame.NoFrame)
        step_scroll.setWidget(self.step_list_host)
        step_scroll.setMaximumHeight(160)
        step_scroll.setStyleSheet(f"""
            QScrollArea {{
                background: {_t.COLORS['card_1']};
                border: 1px solid {_t.COLORS['gray_400']};
                border-radius: 4px;
            }}
        """)
        tool_log_layout.addWidget(step_scroll)
        self.tool_log_group.setLayout(tool_log_layout)
        self.tool_log_group.setVisible(False)  # 默认隐藏
        layout.addWidget(self.tool_log_group)

        # 切换步骤视图显示按钮
        self.toggle_log_btn = QPushButton(self.tr("显示执行步骤"))
        # 以前 max 28 但全局 QSS 给按钮上下各 8px 内边距（内容高 31），
        # 于是文字被按钮底边裁掉半行。这里自己压平内边距再限高。
        self.toggle_log_btn.setMinimumHeight(20)
        self.toggle_log_btn.setMaximumHeight(22)
        self.toggle_log_btn.setStyleSheet(
            f"font-size: 8pt; color: {_t.COLORS['gray_200']}; border: none;"
            f" background: transparent; padding: 0 4px; text-align: left;")
        self.toggle_log_btn.clicked.connect(self._toggle_log)
        layout.addWidget(self.toggle_log_btn)

    def _update_ai_status(self):
        """更新 AI 内核状态指示（含上下文 token 使用情况）。"""
        if AI_CORE_AVAILABLE and self.agent:
            # 常驻内核（c47cdce9）：无 Key 时 agent 也在，但模型对话不可用——
            # 状态条必须如实写「未配置」，不能挂绿 LLM 标签冒充模型就绪。
            if not getattr(self.agent.config, "api_key", ""):
                self.ai_status_label.setText(self.tr("未配置 API"))
                self.ai_status_label.setStyleSheet(
                    f"font-size: 8pt; color: "
                    f"{_tok().status_color('warning', bg=_chat_colors()['panel_bg'])};")
                return
            model = self.agent.model_manager.model
            # 获取上下文状态
            ctx_info = ""
            try:
                cm = self.agent.context_manager
                current = getattr(cm, 'current_tokens', 0)
                maximum = getattr(cm, 'max_tokens', 8192)
                msg_count = getattr(cm, 'message_count', 0)
                compressions = getattr(cm, 'compression_count', 0)
                if current > 0:
                    pct = current * 100 // maximum
                    ctx_info = f" | ctx: {current}/{maximum} ({pct}%) | msgs: {msg_count}"
            except Exception:
                pass
            self.ai_status_label.setText(f"LLM: {model.split('/')[-1]}{ctx_info}")
            self.ai_status_label.setStyleSheet(
                f"font-size: 8pt; color: {_tok().COLORS['status_success']};")
        elif AI_CORE_AVAILABLE:
            self.ai_status_label.setText(self.tr("未配置 API"))
            self.ai_status_label.setStyleSheet(
                f"font-size: 8pt; color: "
                f"{_tok().status_color('warning', bg=_chat_colors()['panel_bg'])};")
        else:
            self.ai_status_label.setText(self.tr("AI 内核不可用"))
            self.ai_status_label.setStyleSheet(
                f"font-size: 8pt; color: "
                f"{_tok().status_color('danger', bg=_chat_colors()['panel_bg'])};")

    def _show_config(self):
        """显示 API 配置对话框。"""
        if not AI_CORE_AVAILABLE:
            QMessageBox.warning(self, "AI 内核不可用", "mbdsdr_ai 模块未找到，请检查安装。")
            return

        from PySide6.QtWidgets import (
            QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
        )

        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("AI 配置"))
        dialog.setMinimumWidth(400)
        form = QFormLayout(dialog)

        api_key_edit = QLineEdit()
        api_key_edit.setEchoMode(QLineEdit.Password)
        api_key_edit.setPlaceholderText(
            "sk-...（云端必填；本机/内网端点如 Ollama 可留空）")
        if self.agent and self.agent.config.api_key:
            api_key_edit.setText(self.agent.config.api_key)
        elif self._saved_config.get("api_key"):
            api_key_edit.setText(self._saved_config["api_key"])
        form.addRow("API Key:", api_key_edit)

        base_url_edit = QLineEdit()
        base_url_edit.setText(
            (self.agent.config.base_url if self.agent else None)
            or self._saved_config.get("base_url", "https://api.siliconflow.cn/v1")
        )
        form.addRow("Base URL:", base_url_edit)

        model_edit = QLineEdit()
        model_edit.setText(
            (self.agent.config.model if self.agent else None)
            or self._saved_config.get("model", "Qwen/Qwen3-VL-8B-Thinking")
        )
        form.addRow(self.tr("模型:"), model_edit)

        # 端点体检：只打死 GET /v1/models，不加载模型、不生成文本。
        # 结果必须区分「没启动 / 没模型 / 名字不对 / 认证失败 / 离线」，
        # 只写「不可用」用户修不了（见 mbdsdr_ai/local_ai_probe.py）。
        probe_row = QHBoxLayout()
        probe_btn = QPushButton(self.tr("检测端点"))
        probe_btn.setToolTip("GET /v1/models：只探测，不加载模型、不生成文本")
        probe_row.addWidget(probe_btn)
        probe_row.addStretch(1)
        form.addRow(self.tr("端点状态:"), probe_row)

        probe_label = QLabel(self.tr("尚未检测"))
        probe_label.setWordWrap(True)
        probe_label.setStyleSheet(
            "font-size: 8pt; color: palette(placeholder-text);")
        form.addRow("", probe_label)

        def _detect():
            probe_btn.setEnabled(False)
            probe_label.setText(self.tr("检测中…"))
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                QApplication.processEvents()
                text, level = self._probe_local_endpoint(
                    base_url_edit.text().strip(),
                    api_key_edit.text().strip(),
                    model_edit.text().strip())
                probe_label.setText(text)
                probe_label.setStyleSheet(
                    f"font-size: 8pt; color: {_tok().status_color(level)};")
            finally:
                QApplication.restoreOverrideCursor()
                probe_btn.setEnabled(True)

        probe_btn.clicked.connect(_detect)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        if dialog.exec() == QDialog.Accepted:
            self._apply_config_from_dialog(
                api_key_edit.text().strip(),
                base_url_edit.text().strip(),
                model_edit.text().strip())

    def _probe_local_endpoint(self, base_url: str, api_key: str = "",
                              model: str = "", *, http_get=None):
        """端点体检 → (人话结论, 主题等级)；``http_get`` 供测试注入。

        只读 GET ``/v1/models``：不加载模型、不生成、不改配置。
        探测异常不抛给 UI——配置对话框里弹异常栈，用户还是不知道该修哪。
        """
        try:
            from mbdsdr_ai.local_ai_probe import format_probe, probe_endpoint
            result = probe_endpoint(base_url, api_key=api_key, model=model,
                                    http_get=http_get)
        except Exception as exc:  # pragma: no cover - 导入/探测异常兜底
            return (f"端点体检失败（{type(exc).__name__}: {exc}）", "danger")
        status = str(result.get("status") or "error")
        # 只有真的可用才挂绿；离线/无模型/模型名不在列表是 warning，
        # 其余是 danger。「服务在但名字写错」不能显示成可用。
        if status == "ready" and result.get("model_present") is False:
            level = "warning"
        else:
            level = {"ready": "success", "offline": "warning",
                     "no_models": "warning"}.get(status, "danger")
        return format_probe(result), level

    def _apply_config_from_dialog(self, api_key: str, base_url: str,
                                  model: str) -> None:
        """落盘并生效对话框结果：写盘失败时绝不报「已配置并保存」。"""
        # 保存到配置文件（统一键名 base_url；其余既有键原样保留）
        self._saved_config = {
            **self._saved_config,
            "api_key": api_key,
            "base_url": base_url,
            "model": model,
        }
        saved = self._save_config(self._saved_config)

        from mbdsdr_ai.model_manager import is_local_endpoint
        keyless_local = bool(base_url) and is_local_endpoint(base_url)
        if not api_key and not keyless_local:
            # 未填写 API Key 且不是本机/内网端点：不初始化 agent，避免后续调用失败
            self.agent = None
            self._update_ai_status()
            self._add_system_message(
                "未填写 API Key，AI 将不可用。请在配置对话框中填入 API Key 后重启对话。"
            )
            QMessageBox.information(
                self, "未配置 API Key",
                "未填写 API Key，AI 对话功能将不可用。\n"
                "请重新点击「配置」填入 API Key。"
            )
            return

        # 重新初始化 agent
        config = AgentConfig(api_key=api_key, base_url=base_url, model=model)
        self.agent = self._create_agent(config)
        self._sync_observer_from_host()
        self._apply_pending_mcp_tools()
        self._update_ai_status()
        if saved:
            self._add_system_message(
                f"AI 已配置并保存: {model}（配置文件: ~/.mbdsdr/config.json）"
                + ("（本地端点，无需 API Key）" if keyless_local else ""))
        else:
            self._add_system_message(
                f"AI 配置未能写入磁盘（{self._last_save_error}）："
                "本次设置只在本次运行中生效，重启后需要重新填写。")

    def _create_agent(self, config):
        """创建 agent，并沿用旧会话的天空硬件能力账本（不重新追问）。"""
        old_ledger = getattr(self.agent, "sky_ledger", None) if self.agent else None
        agent = MBDSDRAgent(config, sdr_session=self._sdr_session())
        if old_ledger is not None:
            agent.sky_ledger = old_ledger
            agent.context_manager.capability_ledger = old_ledger
        return agent

    def _sdr_session(self):
        """AI 的 SDR 管理器：桌面会话委托（不是另开一套后端）。

        窗口惰性解析：``lambda: self.window()`` 在首次工具调用时才求值——
        本面板是无 parent 构造、后入布局的，构造期 window() 还是 None。
        """
        session = self._sdr_session_obj
        if session is None:
            try:  # 包上下文（测试 / 其它 desktop 模块）
                from .ai_sdr_session import DesktopSdrSession
            except ImportError:  # 脚本上下文（python desktop/main.py）
                from ai_sdr_session import DesktopSdrSession
            session = DesktopSdrSession(window=lambda: self.window())
            self._sdr_session_obj = session
        return session

    def _sync_observer_from_host(self) -> None:
        """建好 agent 后把主窗当前站址回灌给它的 Observer。

        主窗站址可能早于 AI 面板初始化；只靠站址写入时同步会漏掉这种顺序。
        """
        host = self.window()
        sync = getattr(host, "sync_agent_observer", None)
        if callable(sync):
            try:
                sync()
            except Exception:
                pass

    def init_agent(self, api_key: str = "", base_url: str = "", model: str = ""):
        """初始化 AI Agent（由外部调用）。

        配置优先级：传入参数 > 配置文件(~/.mbdsdr/config.json) > 环境变量 > 默认值
        """
        if not AI_CORE_AVAILABLE:
            self._add_system_message("警告: mbdsdr_ai 模块不可用，AI 对话与工具调用均不可用（不提供假降级）。")
            return

        # 优先级：参数 > 配置文件 > 环境变量 > 默认值
        final_api_key = (
            api_key
            or self._saved_config.get("api_key", "")
            or os.environ.get("MBDSDR_API_KEY", "")
        )
        final_base_url = (
            base_url
            or self._saved_config.get("base_url", "")
            or os.environ.get("MBDSDR_BASE_URL", "")
            or os.environ.get("MBDSDR_API_BASE", "https://api.siliconflow.cn/v1")
        )
        final_model = (
            model
            or self._saved_config.get("model", "")
            or os.environ.get("MBDSDR_MODEL", "Qwen/Qwen3-VL-8B-Thinking")
        )

        from mbdsdr_ai.model_manager import is_local_endpoint
        keyless_local = bool(final_base_url) and is_local_endpoint(final_base_url)
        if not final_api_key and not keyless_local:
            # 没有 API Key 也装载 Agent 内核（用户 2026-11-08：「作为 Agent」
            # 「常驻化」「人工智能编排 / Hooks 有没有」）。
            # 工具注册表、Hooks、编排器、插件系统都是本进程的能力，不该因为
            # "没配模型" 就整体消失 —— 模型只是 Agent 的一个部件。缺模型时
            # 对话如实降级，能力位与常驻状态照旧可见、可查、可被点用。
            config = AgentConfig(api_key="", base_url=final_base_url,
                                 model=final_model)
            self.agent = self._create_agent(config)
            self._apply_pending_mcp_tools()
            self._update_ai_status()
            self._add_system_message(
                "AI 内核已常驻（工具 / Hooks / 编排可用）；未配置 API Key，"
                "模型对话暂不可用，点「配置」填入即可。"
            )
            return

        config = AgentConfig(api_key=final_api_key, base_url=final_base_url, model=final_model)
        self.agent = self._create_agent(config)
        self._sync_observer_from_host()
        self._apply_pending_mcp_tools()
        self._update_ai_status()
        if keyless_local and not final_api_key:
            self._add_system_message(
                f"AI 内核已初始化: {final_model}（本地端点 {final_base_url}，"
                "无需 API Key；服务未启动时请先启动本地推理服务）")
            return
        source = "参数" if api_key else ("配置文件" if self._saved_config.get("api_key") else ("环境变量" if os.environ.get("MBDSDR_API_KEY") else "默认"))
        self._add_system_message(f"AI 内核已初始化: {final_model}（配置来源: {source}）")

    def register_mcp_tools(self, mcp_tools: List[Dict], mcp_call_handler):
        """注册 MCP 硬件工具到 AI Agent（让模型硬件调用直接走 MCP handler 执行）。

        agent 尚未创建（未配 API Key）时挂起缓存，等 init_agent/_show_config
        重建 agent 后由 _apply_pending_mcp_tools 补注册；工具 schema 来自真实
        设备 list_tools，未连接时列表为空（如实空态，不注册任何工具）。
        """
        mcp_tools = list(mcp_tools or [])
        self._pending_mcp = (mcp_tools, mcp_call_handler)
        self._mcp_tool_names = {t.get("name", "") for t in mcp_tools if t.get("name")}
        if self.agent:
            self.agent.register_mcp_tools(mcp_tools, mcp_call_handler)
            if mcp_tools:
                self._add_system_message(f"已注册 {len(mcp_tools)} 个 MCP 硬件工具")
            else:
                self._add_system_message("硬件未连接（或未报告工具）：MCP 硬件工具未注册")
        elif mcp_tools:
            self._add_system_message(
                f"已缓存 {len(mcp_tools)} 个硬件工具 schema，配置 API Key 后自动注册")

    def _apply_pending_mcp_tools(self):
        """agent 重建后补注册挂起的 MCP 硬件工具（无挂起则 no-op）。"""
        if self.agent and self._pending_mcp:
            mcp_tools, handler = self._pending_mcp
            self.agent.register_mcp_tools(mcp_tools, handler)
            if mcp_tools:
                self._add_system_message(f"已注册 {len(mcp_tools)} 个 MCP 硬件工具")

    def _add_welcome_message(self):
        self._add_ai_message(
            "我是 MBDSDR AI 智能体。可以直接说：扫频找台、调谐录音、"
            "识别信号、查卫星过境。\n\n"
            "没配 API Key 时走本地工具协商（按工具描述匹配，不是语言模型理解）。"
        )

    def _add_user_message(self, text: str, image_count: int = 0,
                          images: Optional[List[str]] = None):
        """追加一条用户气泡。

        ``images`` 给出时在气泡内画缩略图（可点击放大）；没给时保持旧行为
        （只有 ``image_count`` 时显示「附图 N 张」）。会话记录只存用户原话，
        附件只登记缩略图句柄，绝不把本机路径写进会话文本。
        """
        self._conversation.append({"role": "user", "content": text, "time": datetime.now()})
        c = _chat_colors()
        # 用户原话原文入视图：<&> 等字符必须先转义，否则被 rich text 当标签吞掉
        # （实测 "a < b" 只剩 "a "、"<script>..." 整句消失），显示与原文不符。
        images = list(images or [])
        if images:
            attach_note = "".join(self._thumbnail_html(path) for path in images)
        else:
            attach_note = (
                f'<br><span style="color: {c["text_secondary"]}; font-size: 8pt;">'
                f'（附图 {image_count} 张）</span>' if image_count else "")
        self._append_to_view(
            f'<div style="margin: 6px 0; padding: 8px; background: {c["user_bg"]};'
            f' border-radius: 6px; border-left: 3px solid {c["user_edge"]};'
            f'"><span style="color: {c["user_edge"]}; font-size: 8pt;">你</span><br>'
            f'<span style="color: {c["text"]};">{_esc(text)}</span>'
            f'{attach_note}</div>')

    def _thumbnail_html(self, path: str) -> str:
        """把一张本地图片做成对话框内嵌缩略图（失败则「无法预览」占位）。

        只显示文件名：文档资源名 / 锚点 href / 悬停提示都不含目录。
        读图失败（文件被移走、伪造扩展名、空文件）不抛异常，也不留空白。
        """
        name = os.path.basename(str(path)) or "图片"
        c = _chat_colors()
        image = self._load_thumbnail(path)
        if image is None:
            return (f'<br><span style="color: {c["text_secondary"]};'
                    f' font-size: 8pt;">（无法预览：{_esc(name)}）</span>')
        self._thumb_seq += 1
        token = str(self._thumb_seq)
        href = f"mbdsdr-image:{token}"
        src = f"mbdsdr-thumb-{token}"
        # 文档资源用 token，不放路径——toHtml() 里也不会出现本机目录。
        self.conversation_view.document().addResource(
            QTextDocument.ImageResource, QUrl(src), image)
        self._thumb_sources[href] = (str(path), name)
        self.conversation_view.set_thumbnail_name(href, name)
        return (f'<br><a href="{href}" style="text-decoration: none;">'
                f'<img src="{src}" width="{image.width()}"'
                f' height="{image.height()}" alt="{_esc(name)}"></a>')

    @staticmethod
    def _load_thumbnail(path: str) -> Optional[QImage]:
        """按最大边等比缩放读取图片；不可读/不是图片时返回 None。"""
        try:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and size.width() > 0 and size.height() > 0:
                w, h = size.width(), size.height()
                if max(w, h) > THUMBNAIL_MAX_EDGE:
                    scale = THUMBNAIL_MAX_EDGE / float(max(w, h))
                    w = max(1, int(round(w * scale)))
                    h = max(1, int(round(h * scale)))
                reader.setScaledSize(size.scaled(w, h, Qt.IgnoreAspectRatio))
            image = reader.read()
            if not image.isNull():
                # 某些格式 reader.size() 在 read 之前不可用：补一次等比上限，
                # 保证任何路径下缩略图的最大边都不超过常量。
                if max(image.width(), image.height()) > THUMBNAIL_MAX_EDGE:
                    image = image.scaled(
                        THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE,
                        Qt.KeepAspectRatio, Qt.SmoothTransformation)
                return image
        except Exception as exc:  # noqa: BLE001 - 坏文件只降级为占位
            logger.debug("缩略图读取失败 %s: %s", os.path.basename(str(path)),
                         _clean_exc(exc))
        return None

    @Slot(str)
    def _open_image_preview(self, href: str):
        """缩略图点击 → 非模态大图预览（纯 Qt，不依赖系统图片关联）。"""
        item = self._thumb_sources.get(href)
        if not item:
            return
        path, name = item
        dialog = QDialog(self)
        dialog.setWindowTitle(name)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        lay = QVBoxLayout(dialog)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        image = self._load_preview(path)
        if image is None:
            label = QLabel(f"无法预览：{name}\n（文件可能已被移动，或不是图片）")
            label.setWordWrap(True)
        else:
            label = QLabel()
            label.setPixmap(QPixmap.fromImage(image))
        lay.addWidget(label)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(dialog.close)
        lay.addWidget(close_btn, 0, Qt.AlignRight)
        dialog.finished.connect(
            lambda _r=0, d=dialog: self._forget_preview(d))
        self._preview_dialogs.append(dialog)
        dialog.open()

    @staticmethod
    def _load_preview(path: str) -> Optional[QImage]:
        """读原图用于预览；超大图按 1200px 等比收一下，失败返回 None。"""
        try:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and max(size.width(), size.height()) > 1200:
                reader.setScaledSize(
                    size.scaled(1200, 1200, Qt.KeepAspectRatio))
            image = reader.read()
            if not image.isNull():
                if max(image.width(), image.height()) > 1200:
                    image = image.scaled(1200, 1200, Qt.KeepAspectRatio,
                                         Qt.SmoothTransformation)
                return image
        except Exception as exc:  # noqa: BLE001 - 预览失败只显示占位
            logger.debug("预览读取失败 %s: %s", os.path.basename(str(path)),
                         _clean_exc(exc))
        return None

    def _forget_preview(self, dialog: QDialog):
        try:
            self._preview_dialogs.remove(dialog)
        except ValueError:
            pass

    def _add_ai_message(self, text: str):
        self._conversation.append({"role": "assistant", "content": text, "time": datetime.now()})
        # 简单的换行处理（同样先转义，模型/工具文本里的 <> 不得被当标签吞掉）
        safe_text = _esc(text).replace("\n", "<br>")
        c = _chat_colors()
        self._append_to_view(
            f'<div style="margin: 6px 0; padding: 8px; background: {c["ai_bg"]};'
            f' border-radius: 6px; border-left: 3px solid {c["ai_edge"]};'
            f'"><span style="color: {c["ai_edge"]}; font-size: 8pt;">AI</span><br>'
            f'<span style="color: {c["text"]};">{safe_text}</span></div>')

    def _add_system_message(self, text: str):
        c = _chat_colors()
        self._append_to_view(
            f'<div style="margin: 4px 0; padding: 4px 8px; background: {c["sys_bg"]};'
            f' border-radius: 4px; font-size: 8pt; color: {c["sys_text"]};'
            f'">{_esc(text)}</div>')

    def append_sky_action_result(self, result: Dict[str, Any]) -> None:
        """把天空动作的**执行结果**写进对话（定时器排水后调用）。

        ``ACCEPTED`` 只是受理；这里收到的是执行器真正跑过后的结果。
        失败必须落到对话里，而不是只写状态栏——否则用户看到成功卡、
        模型也拿不到原因。
        """
        if not isinstance(result, dict):
            return
        action_id = str(result.get("action_id") or "")
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is not None and action_id:
            # 长时动作的完成/失败回填到确认条；卡片不因确认完就消失。
            ctrl.record_action_result(action_id, result)
        action = str((result.get("action") or {}).get("action", "") or "")
        label = {"tune": "调谐", "track": "跟踪",
                 "gimbal_follow": "云台跟随", "receive": "接收",
                 "look_at": "视角"}.get(action, action or "天空动作")
        status = str(result.get("status") or "")
        ok = bool(result.get("ok"))
        reason = str(result.get("reason") or "").strip()
        if ok:
            text = f"{label}执行结果：已完成（{status or 'DONE'}）"
            if reason:
                text += f"｜{reason}"
        else:
            text = f"{label}执行结果：未完成（{status or 'ERROR'}）"
            text += f"｜{reason}" if reason else "｜执行器未给出原因"
            text += "。请按原因修正后重试。"
        self._add_system_message(text)

    # ── 执行步骤卡（字段语义对齐 cpp StepResult / mobile TaskStep）─────

    def _append_step_card(self, step: ai_steps.StepRecord):
        """渲染一张结构化步骤卡：序号/工具名/关键参数/状态/结果摘要/耗时。"""
        self._tool_log.append(step)
        idx = len(self._tool_log)
        _t = _tok().COLORS
        _c = _chat_colors()
        status_color = {
            ai_steps.STATUS_SUCCESS: _t["status_success"],
            ai_steps.STATUS_FAILED: _tok().status_color("danger", bg=_t["card_1"]),
            ai_steps.STATUS_RUNNING: _tok().status_color("warning", bg=_t["card_1"]),
            ai_steps.STATUS_ACCEPTED: _tok().status_color("warning", bg=_t["card_1"]),
            ai_steps.STATUS_GATED: _tok().status_color("warning", bg=_t["card_1"]),
            ai_steps.STATUS_SKIPPED: _t["disabled_gray"],
        }.get(step.status, _t["text_muted"])
        status_label = {
            ai_steps.STATUS_SUCCESS: "OK",
            ai_steps.STATUS_FAILED: "FAIL",
            ai_steps.STATUS_RUNNING: "运行中",
            ai_steps.STATUS_ACCEPTED: "已受理·未完成",
            ai_steps.STATUS_GATED: "等待确认",
            ai_steps.STATUS_SKIPPED: "跳过",
        }.get(step.status, step.status)

        # 耗时缺值显示「—」：0ms 会被读成「瞬间完成」，与「没测到」是两回事。
        elapsed_txt = ("—" if step.elapsed_ms is None
                       else f"{step.elapsed_ms:.0f}ms")
        html = (
            f'<div>'
            f'<span style="color:{_t["text_muted"]}; font-family: monospace;">'
            f'{idx:02d}</span> '
            f'<b style="color:{_t["text_primary"]};">{_esc(step.tool)}</b> '
            f'<span style="color:{status_color};">{status_label}</span> '
            f'<span style="color:{_t["disabled_gray"]};">{elapsed_txt}</span>'
        )
        if step.args_preview:
            html += (f'<br><span style="color:{_t["gray_200"]};">'
                     f'参数 {_esc(step.args_preview)}</span>')
        if step.summary:
            html += (f'<br><span style="color:{status_color};">'
                     f'{_esc(step.summary)}</span>')
        if step.error and step.error not in step.summary:
            html += (f'<br><span style="color:'
                     f'{_tok().status_color("danger", bg=_t["card_1"])};">'
                     f'错误 {_esc(step.error)}</span>')
        html += '</div>'

        card = QFrame()
        card.setStyleSheet(
            f"QFrame {{ background: {_t['card_1']};"
            # 旧写法 _t['grid'] 在 COLORS 顶层不存在，工具结果一回来就
            # KeyError 崩掉（真实链路 bug，不是测试环境差异）。
            f" border: 1px solid {_c['panel_border']};"
            f" border-radius: 4px; }}")
        lay = QVBoxLayout(card)
        # 子步骤（workflow_execute / subagent_execute 展开）左缩进
        lay.setContentsMargins(20 if step.depth > 0 else 6, 4, 6, 4)
        lay.setSpacing(2)
        label = QLabel(html)
        label.setWordWrap(True)
        label.setTextFormat(Qt.RichText)
        label.setStyleSheet(
            f"font-size: 8pt; color: {_t['gray_100']}; background: transparent;")
        lay.addWidget(label)
        # 插在尾部 stretch 之前
        self.step_list_layout.insertWidget(self.step_list_layout.count() - 1, card)

        self.tool_log_group.setVisible(True)
        self.toggle_log_btn.setText(self.tr("隐藏执行步骤"))

    @Slot(str, dict)
    def on_tool_result(self, tool_name: str, result: dict):
        """Worker 异步工具调用结果（UI→worker 转发链）→ 追加一张步骤卡。

        软件工具不二次转发（skipped）——不是硬件执行，不进步骤卡、不制造噪声。
        """
        if not isinstance(result, dict):
            result = {"result": str(result)}
        step = ai_steps.steps_from_tool_result(tool_name, result)
        if step.status == ai_steps.STATUS_SKIPPED:
            return
        self._append_step_card(step)

    def _forward_unexecuted_mcp_calls(self, tool_calls: List[Dict[str, Any]],
                                     executed: int) -> None:
        """把「模型请求但工具环未执行」的 MCP 硬件调用转给桌面执行。

        参数不可用时**不下发**：转发的是一条硬件指令，拿空参数去执行会让设备
        在「看起来执行了」的名义下做错动作，比不执行更糟。跳过时必须在对话里
        明说「这次没执行」，否则用户只看到一张停在「运行中」的步骤卡，分不清
        是没跑还是跑了没效果。
        """
        for i, tc in enumerate(tool_calls):
            if i < executed:
                continue
            name = tc.get("name", "")
            if name not in self._mcp_tool_names:
                continue
            args, why = _forwardable_args(tc.get("arguments", {}))
            if args is None:
                note = (f"未执行工具 {name}：{why}。"
                        f"已跳过本次硬件转发，未向设备下发任何指令。")
                logger.warning(note)
                self._add_system_message(note)
                continue
            self.tool_call_requested.emit(name, args)

    def _append_to_view(self, html: str):
        cursor = self.conversation_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertHtml(html)
        self.conversation_view.setTextCursor(cursor)
        self.conversation_view.ensureCursorVisible()

    def _send_quick_command(self, cmd: str):
        self.input_field.setText(cmd)
        self._on_submit()

    def _on_quick_picked(self, index: int):
        """快捷指令下拉选中即发送；发完回位到占位项，不残留上次选择。"""
        combo = getattr(self, "quick_combo", None)
        cmd = ""
        if combo is not None:
            cmd = str(combo.itemData(index) or "")
            try:
                combo.setCurrentIndex(0)
            except (AttributeError, RuntimeError):
                pass
        if cmd:
            self._send_quick_command(cmd)

    # ── 图片附件（chip 只显示文件名；路径只交 agent）────────────────
    def _on_pick_images(self):
        """选择本地图片附件（可多选）。

        这里不做扩展名预判，也不检查文件是否能读——不存在/类型不支持/空图
        都由 agent 的 ``image_to_data_url`` 返回错误信封，界面按后端结果展示。
        """
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("选择图片附件"), "", self.IMAGE_FILTER)
        if not paths:
            return
        for path in paths:
            path = str(path)
            if path and path not in self._attachments:
                self._attachments.append(path)
        self._render_attachment_chips()

    def _remove_attachment(self, path: str):
        try:
            self._attachments.remove(path)
        except ValueError:
            pass
        self._render_attachment_chips()

    def _clear_attachments(self):
        self._attachments.clear()
        self._render_attachment_chips()

    def _render_attachment_chips(self):
        """重建附件 chip 行：文件名 + 「×」移除按钮，不预览大图。"""
        lay = getattr(self, "attach_layout", None)
        if lay is None:
            return
        while lay.count() > 1:  # 保留末位 stretch
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        _t = _tok().COLORS
        for path in self._attachments:
            chip = QFrame()
            chip.setObjectName("aiAttachmentChip")
            chip.setStyleSheet(
                f"QFrame#aiAttachmentChip {{ background: {_t['card_1']};"
                f" border: 1px solid {_t['gray_400']}; border-radius: 9px; }}")
            row = QHBoxLayout(chip)
            row.setContentsMargins(8, 1, 2, 1)
            row.setSpacing(2)
            name = QLabel(os.path.basename(path))
            name.setMaximumWidth(180)
            name.setStyleSheet(
                f"font-size: 8pt; color: {_t['gray_100']};"
                " background: transparent; border: none;")
            row.addWidget(name)
            remove = QPushButton("×")
            remove.setFixedSize(16, 16)
            remove.setToolTip("移除这个附件（不会删除本地文件）")
            remove.setStyleSheet(
                "QPushButton { font-size: 9pt; border: none;"
                " background: transparent; color: palette(placeholder-text);"
                " padding: 0px; }"
                "QPushButton:hover { color: palette(window-text); }")
            remove.clicked.connect(
                lambda _checked=False, p=path: self._remove_attachment(p))
            row.addWidget(remove)
            lay.insertWidget(lay.count() - 1, chip)
        self.attach_bar.setVisible(bool(self._attachments))

    @Slot()
    def _on_submit(self):
        text = self.input_field.text().strip()
        images = list(self._attachments)
        if (not text and not images) or self._is_processing:
            return

        # 斜杠命令
        if text.startswith("/"):
            self._add_user_message(text)
            if self.agent:
                response = self.agent.run_command(text)
                self._add_ai_message(response)
            else:
                self._add_ai_message("AI 未初始化，请先配置 API Key。")
            self.input_field.clear()
            return

        self.input_field.clear()
        # 发送即消费：无论下面走模型、本地协商还是未配置，附件都不滞留输入区。
        self._clear_attachments()
        self._add_user_message(text, image_count=len(images), images=images)
        self.command_submitted.emit(text)

        # 使用真正的 AI Agent
        if self.agent and AI_CORE_AVAILABLE:
            if images:
                self._call_ai(text, images=images)
            else:
                # 无附件时保持旧调用形状（外部/测试对 _call_ai 的猴子补丁不受影响）
                self._call_ai(text)
        elif not AI_CORE_AVAILABLE:
            # AI 内核完全不可用
            if images:
                self._add_system_message(
                    f"本轮 {len(images)} 张图片未发送（AI 内核不可用）")
            self._add_ai_message(
                "AI 内核模块未安装（mbdsdr_ai 不可用）。\n"
                "请先安装依赖：pip install -r requirements.txt。"
            )
        else:
            # AI 内核可用但未配置 API Key —— 不编造回复，不假装执行工具
            if images:
                self._add_system_message(
                    f"本轮 {len(images)} 张图片未发送：图片需要已配置的模型通道。")
            self._add_ai_message(
                "AI 未配置 API Key。\n\n"
                "请点击右上角「配置」按钮填入 API Key 后使用完整 AI 功能。\n"
                "未配置时仍可用本地能力协商：按工具描述匹配并执行本进程的真实工具"
                "（这是匹配，不是模型理解）；写/发射类工具仍需人工确认。"
            )

    def _call_ai(self, text: str, images: Optional[List[str]] = None) -> bool:
        """调用真正的 AI Agent（后台线程）。忙时拒绝并返回 False。

        没配 API Key 时不返回「错误: API key 未设置」就撂挑子：转本地能力
        协商，用本进程真实装载的工具 / 编排器 / Hooks 回话。UI 会明确写
        「模型未配置」，绝不让工具回执冒充模型说的话。
        """
        # S10：星象仪命令栏直接调本方法，绕过 _on_submit 的忙锁会再起一个
        # AIWorker 覆盖 self._worker/_worker_thread；先结束的那个还会提前解锁。
        # 本地能力协商同样起 LocalWorker 占线程，两把锁任一忙都拒绝。
        if self._is_processing or self._local_busy:
            self._add_system_message("AI 正在处理上一条请求，本次指令未提交，请稍后再试")
            return False
        if self._bridge_obj() is not None and not bool(
                getattr(getattr(self.agent, "config", None), "api_key", "")):
            if images:
                # 本地能力协商只吃文字：不把图片悄悄丢掉，也不假装看过。
                self._add_system_message(
                    f"本轮 {len(images)} 张图片未发送：图片需要已配置的模型"
                    "通道；本地能力协商只处理文字。")
            return self._local_dispatch(text)
        self._is_processing = True
        self.send_btn.setEnabled(False)
        self.send_btn.setText("思考中...")
        self._add_system_message("AI 正在思考...")

        # 创建后台线程
        self._worker_thread = QThread()
        self._worker = AIWorker(self.agent, text, images=images)
        self._worker.moveToThread(self._worker_thread)

        self._worker_thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_ai_finished)
        self._worker.error.connect(self._on_ai_error)
        self._worker.delta.connect(self._on_stream_delta)
        self._worker.finished.connect(self._worker_thread.quit)
        self._worker.error.connect(self._worker_thread.quit)
        self._worker_thread.finished.connect(self._worker.deleteLater)
        self._worker_thread.finished.connect(self._worker_thread.deleteLater)

        # 新建一条空 AI 消息用于流式追加
        self._stream_html = ""
        self._streamed_any = False  # 标记是否收到过流式增量，避免 finished 时重复追加
        _c = _chat_colors()
        self._append_to_view(
            f'<div style="margin: 6px 0; padding: 8px; background: {_c["ai_bg"]}; '
            f'border-radius: 6px; border-left: 3px solid {_c["ai_edge"]};">'
            f'<span style="color: {_c["ai_edge"]}; font-size: 8pt;">AI</span><br>')

        self._worker_thread.start()
        return True

    # ── 本地能力协商（无模型时的通用 Agent 通路）──────────────────
    def _pop_out(self) -> None:
        """把 AI 助手页签交给主窗口的自由窗口管理器弹出（不复制控件）。"""
        w = self.window()
        fn = getattr(w, "_pop_out_tab", None)
        tabs = getattr(w, "right_tab", None)
        if fn is None or tabs is None:
            return
        for i in range(tabs.count()):
            host = tabs.widget(i)
            if host is self or (host is not None and
                                host.findChild(type(self)) is not None):
                fn("right", i)
                return

    def _bridge_obj(self):
        if self._bridge is None and LocalAgentBridge is not None \
                and self.agent is not None:
            try:
                self._bridge = LocalAgentBridge(self.agent)
            except Exception:
                return None
        if self._bridge is not None and self.agent is not None:
            try:
                self._bridge.agent = self.agent
                self._bridge.refresh()
            except Exception:
                pass
        return self._bridge

    def _local_dispatch(self, text: str, confirm: bool = False,
                        only_tool: Optional[str] = None,
                        only_args: Optional[Dict] = None) -> bool:
        bridge = self._bridge_obj()
        if bridge is None or self._local_busy:
            if bridge is None:
                self._add_system_message("本地能力协商不可用（工具注册表未装载）")
            else:
                self._add_system_message("上一条本地指令还在执行，请稍等")
            return False
        self._local_busy = True
        self.send_btn.setEnabled(False)
        self.send_btn.setText("执行中...")
        self._add_system_message("模型未配置 · 本地能力协商（按工具描述匹配，不是语言模型理解）")
        self._local_thread = QThread()
        self._local_worker = LocalWorker(bridge, text, confirm,
                                          only_tool, only_args)
        self._local_worker.moveToThread(self._local_thread)
        self._local_thread.started.connect(self._local_worker.run)
        self._local_worker.finished.connect(self._on_local_result)
        self._local_worker.finished.connect(self._local_thread.quit)
        self._local_thread.start()
        return True

    @Slot(dict)
    def _on_local_result(self, out: dict):
        self._local_busy = False
        self.send_btn.setEnabled(True)
        self.send_btn.setText("发送")
        # 上一轮的人工门按钮失效：避免攒一排过期确认把用户带偏
        lay = getattr(self, "_confirm_layout", None)
        if lay is not None:
            for i in reversed(range(lay.count())):
                item = lay.itemAt(i)
                w = item.widget() if item is not None else None
                if w is not None:
                    w.hide()
                    w.setParent(None)
            self._confirm_bar.setVisible(False)
        if not isinstance(out, dict):
            self._add_ai_message("本地能力协商返回了无法识别的结果。")
            return
        _t = _tok().COLORS
        # 工具卡底是 rgba(20,26,36,.65) 叠在 panel 上，比 card_1 更暗；按更亮的
        # card_1 取色是保守算法（真实底色只会让对比度更高）。
        _warn = _tok().status_color("warning", bg=_t["card_1"])
        _danger = _tok().status_color("danger", bg=_t["card_1"])
        status_label = {
            "ok": ("已执行", _t["status_success"]),
            "gated": ("等待确认", _warn),
            "not_connected": ("设备未连接", _t["text_muted"]),
            "denied": ("被 Hooks 否决", _danger),
            "failed": ("执行失败", _danger),
            "no_match": ("没有匹配能力", _t["text_muted"]),
        }
        for card in out.get("cards", []):
            self._render_tool_card(card, status_label)
        for hit in out.get("culture", []):
            self._add_system_message(
                "星名文化（仓库数据）：%s %s · %s %s" %
                (hit.get("kind", ""), hit.get("name", ""),
                 hit.get("zh", ""), hit.get("note", "")))
        reply = out.get("reply", "")
        if reply:
            self._add_ai_message(reply)
        # 原型 quicks：给真实能力位，不预制流程；点了只是把名字送进输入栏
        sugs = [s for s in out.get("suggestions", []) if s]
        if sugs and out.get("status") in ("no_match", "culture"):
            self._add_system_message("现在在位的能力（点名字可提问）：" +
                                     " · ".join(sugs[:4]))
        tasks = out.get("tasks", [])
        hooks = out.get("hooks", [])
        if tasks or hooks:
            self._add_system_message(
                "编排任务 %d 条 · Hooks 事件 %d 条（状态条可展开看明细）" %
                (len(tasks), len(hooks)))
        self._refresh_live_bar()
        self.reply_received.emit(reply or "")

    # ── 模型链路确认条（Qt 渲染；状态机在 confirm_flow）──────────────
    def _init_model_confirm(self) -> None:
        """接入模型链路的确认条状态机。

        ``issue_token`` 复用桌面确认面（``issue_desktop_confirmation``），
        ``execute`` 走 ``ToolRegistry.call_from_model``——与模型链路同一条
        token 门，不新增任何放行分支。
        """
        self._model_confirm_cards: Dict[str, QFrame] = {}
        self._model_confirm_status: Dict[str, QLabel] = {}
        self._model_confirm_buttons: Dict[str, tuple] = {}
        self._confirm_threads: Dict[str, tuple] = {}
        self._model_confirm = confirm_flow.ConfirmController(
            issue_token=issue_desktop_confirmation,
            execute=self._start_confirmed_execution,
            on_update=self._on_confirm_update,
            on_message=self._add_system_message,
        )
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._expire_confirmations)
        self._confirm_timer.start()

    def _expire_confirmations(self) -> None:
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is not None:
            ctrl.expire_due()

    def _ingest_model_confirmations(self, tool_calls: List[Dict[str, Any]],
                                    tool_results: List[Dict[str, Any]]) -> list:
        """把模型这一轮被门拦下的动作变成确认条（不执行）。"""
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is None:
            return []
        try:
            created = ctrl.ingest(tool_calls, tool_results)
        except Exception as e:  # noqa: BLE001 —— 渲染失败要说清，不静默
            self._add_system_message(
                f"确认条生成失败：{type(e).__name__}: {e}。"
                "这些动作没有被执行，可以重新发起。")
            return []
        if created:
            self._add_system_message(
                f"有 {len(created)} 个操作需要你确认：请在下方的确认条上选择"
                "「允许执行」或「拒绝」；超时不会执行。")
        return created

    def _confirm_color(self, status: str) -> str:
        _t = _tok().COLORS
        if status == confirm_flow.STATUS_COMPLETED:
            return _t["status_success"]
        if status == confirm_flow.STATUS_FAILED:
            return _tok().status_color("danger", bg=_t["card_1"])
        if status in (confirm_flow.STATUS_PENDING,
                      confirm_flow.STATUS_ALLOWED,
                      confirm_flow.STATUS_ACCEPTED):
            return _tok().status_color("warning", bg=_t["card_1"])
        return _t["text_muted"]

    def _on_confirm_update(self, record) -> None:
        """状态机每次变化 → 新建或更新确认条卡片（卡片执行后不消失）。"""
        rid = record.request_id
        card = self._model_confirm_cards.get(rid)
        if card is None:
            _t = _tok().COLORS
            _c = _chat_colors()
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background: {_t['card_1']};"
                f" border: 1px solid {_c['panel_border']};"
                f" border-radius: 5px; }}")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(8, 6, 8, 6)
            lay.setSpacing(3)
            grade_label = {
                "hard_gate": "高危动作",
                "confirm": "写入动作",
            }.get(record.grade, record.grade)
            title = QLabel(
                f'<b style="color:{_t["text_primary"]};">确认执行：'
                f'{_esc(record.tool)}</b> '
                f'<span style="color:{_t["disabled_gray"]};">'
                f'{_esc(grade_label)}</span>')
            title.setWordWrap(True)
            title.setTextFormat(Qt.RichText)
            lay.addWidget(title)
            details = QLabel(
                f'<span style="color:{_t["gray_200"]};">'
                f'要做什么：{_esc(record.what)}<br>'
                f'设备/目标：{_esc(record.target)}<br>'
                f'持续时间：{_esc(record.duration)}<br>'
                f'能否撤回：{_esc(record.undo)}</span>')
            details.setWordWrap(True)
            details.setTextFormat(Qt.RichText)
            lay.addWidget(details)
            status = QLabel("")
            status.setWordWrap(True)
            status.setTextFormat(Qt.PlainText)
            lay.addWidget(status)
            btns = QHBoxLayout()
            btns.setSpacing(6)
            allow = QPushButton("允许执行")
            allow.setMinimumHeight(24)
            allow.setStyleSheet(
                "font-size:8pt;padding:2px 10px;background:#B8792F;"
                "color:#0B0E14;border:none;border-radius:5px;")
            reject = QPushButton("拒绝")
            reject.setMinimumHeight(24)
            reject.setStyleSheet(
                "font-size:8pt;padding:2px 10px;background:transparent;"
                "color:palette(text);border:1px solid palette(mid);"
                "border-radius:5px;")
            allow.clicked.connect(
                lambda _c=False, r=rid: self._confirm_allow(r))
            reject.clicked.connect(
                lambda _c=False, r=rid: self._confirm_reject(r))
            btns.addWidget(allow)
            btns.addWidget(reject)
            btns.addStretch(1)
            lay.addLayout(btns)
            self._model_confirm_layout.addWidget(card)
            self._model_confirm_cards[rid] = card
            self._model_confirm_status[rid] = status
            self._model_confirm_buttons[rid] = (allow, reject)
            self._model_confirm_bar.setVisible(True)
        status_label = self._model_confirm_status.get(rid)
        if status_label is not None:
            color = self._confirm_color(record.status)
            status_label.setText(record.status_text())
            status_label.setStyleSheet(
                f"color: {color}; font-size: 8pt; background: transparent;")
        allow, reject = self._model_confirm_buttons.get(rid, (None, None))
        enabled = record.status == confirm_flow.STATUS_PENDING
        for btn in (allow, reject):
            if btn is not None:
                btn.setEnabled(enabled)
                btn.setVisible(enabled)

    def _confirm_allow(self, request_id: str) -> None:
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is not None:
            ctrl.allow(request_id)

    def _confirm_reject(self, request_id: str) -> None:
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is not None:
            ctrl.reject(request_id)

    def _start_confirmed_execution(self, record) -> None:
        """后台线程执行确认后的那一次工具调用（带一次性 token）。"""
        agent = self.agent
        if agent is None or not hasattr(agent, "tool_registry"):
            self._model_confirm.record_result(record.request_id, {
                "success": False, "error": "tool_registry_unavailable",
                "content": "AI 内核不可用，本次未执行；可以重新发起。"})
            return
        thread = QThread()
        worker = ConfirmedToolWorker(
            agent, record.request_id, record.tool, record.args, record.token)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_confirmed_tool_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(
            lambda rid=record.request_id: self._confirm_threads.pop(rid, None))
        self._confirm_threads[record.request_id] = (thread, worker)
        thread.start()

    @Slot(str, dict)
    def _on_confirmed_tool_finished(self, request_id: str, result: dict) -> None:
        ctrl = getattr(self, "_model_confirm", None)
        if ctrl is None:
            return
        record = ctrl.get(request_id)
        tool = record.tool if record is not None else ""
        ctrl.record_result(request_id, result)
        # 确认后的真实执行也进步骤卡；天空动作保留 ACCEPTED 态，
        # 后续结果由主窗口排水回填到确认条。
        self.on_tool_result(tool, result)

    def _confirm_execute(self, tool_name: str,
                         args: Optional[Dict[str, Any]]) -> bool:
        """用户点击「确认执行」：签发一次性 token 后再交给执行方。

        布尔 ``confirm=True`` 已不再是授权——执行方只认绑定动作摘要的
        token。签发失败（审计不可写等）时 fail-closed，不执行。
        """
        try:
            token = issue_desktop_confirmation(tool_name, args)
        except Exception as e:  # noqa: BLE001 - 签发失败必须可见且不执行
            self._add_system_message(
                "确认授权签发失败，本次未执行：%s: %s"
                % (type(e).__name__, e))
            return False
        payload = dict(args or {})
        payload["confirm_token"] = token
        return self._local_dispatch("确认执行 " + tool_name, confirm=True,
                                    only_tool=tool_name, only_args=payload)

    def _render_tool_card(self, card: dict, status_label: dict) -> None:
        """工具回执卡（对齐原型 .toolcard）：工具名 + 真实状态 + 真实结果。"""
        status = card.get("status", "failed")
        label, color = status_label.get(status, ("未知", "#AAAAAA"))
        tool = _esc(str(card.get("tool", "")))
        content = _esc(str(card.get("content", ""))[:900]).replace("\n", "<br>")
        args = card.get("args") or {}
        args_txt = _esc(json.dumps(args, ensure_ascii=False)[:120]) if args else "—"
        lat = card.get("latency_ms")
        lat_txt = ("—" if lat is None else "%.0fms" % float(lat))
        html = (
            '<div style="margin:6px 0;padding:8px;background:%s;'
            'border:1px solid %s;border-radius:6px;">'
            '<b style="color:#DCE6F5;">%s</b> '
            '<span style="color:%s;">%s</span> '
            '<span style="color:#8FA0B8;">%s</span><br>'
            '<span style="color:#9AA8BC;font-size:8pt;">参数 %s</span><br>'
            '<span style="color:#CFDAEA;">%s</span></div>'
            % ("rgba(20,26,36,0.65)", color, tool, color, label,
               lat_txt, args_txt, content))
        self._append_to_view(html)
        if status == "gated" and card.get("confirm_tool"):
            name = str(card["confirm_tool"])
            cargs = dict(card.get("confirm_args") or {})
            btn = QPushButton("确认执行 " + name)
            btn.setMinimumHeight(24)
            btn.setStyleSheet(
                "font-size:8pt;padding:2px 10px;background:#B8792F;"
                "color:#0B0E14;border:none;border-radius:5px;")
            btn.clicked.connect(
                lambda _c=False, n=name, a=cargs:
                    self._confirm_execute(n, a))
            lay = getattr(self, "_confirm_layout", None)
            if lay is not None:
                lay.insertWidget(lay.count() - 1, btn)
                self._confirm_bar.setVisible(True)

    def _refresh_live_bar(self) -> None:
        bridge = self._bridge_obj()
        btn = getattr(self, "live_btn", None)
        if btn is None:
            return
        if bridge is None:
            btn.setText("● AI 内核未装载")
            return
        try:
            st = bridge.live_state()
        except Exception:
            btn.setText("● 状态读取失败")
            return
        model = "模型已配置" if st.get("model") else "模型未配置·本地协商"
        btn.setText("● %s · 工具 %s/%s ▾" %
                    (model, st.get("tools_available"), st.get("tools")))
        btn.setToolTip("内核在线；点开看真实任务与 Hooks 事件明细。"
                       "模型未配置时对话走本地能力协商，不编造模型回复。")
        rows = []
        for t in st.get("task_rows", [])[-4:]:
            rows.append("任务 %s · %s · %s" %
                        (_esc(str(t.get("id", ""))), _esc(str(t.get("name", ""))),
                         _esc(str(t.get("status", "")))))
        for e in st.get("event_rows", [])[-4:]:
            rows.append("事件 %s · %s" %
                        (_esc(str(e.get("event_type", ""))),
                         _esc(str((e.get("data") or {}).get("tool", "")))))
        rows.append("星名文化 %s 条 · 星座文化 %s 条（仓库数据）" %
                    (st.get("star_culture"), st.get("constellation_culture")))
        self.live_details.setText("<br>".join(rows) or "暂无任务与事件")

    def _toggle_live_details(self) -> None:
        self._refresh_live_bar()
        # 同上：isVisible() 受祖先可见性影响，非当前页签时恒 False，
        # 会让这一栏"永远展开"、点第二下没反应。
        self.live_details.setVisible(not self.live_details.isVisibleTo(self))

    # ── 天空动作 → 能力协商（按钮不得直连硬件）──────────────────

    def request_sky_action(self, context: Dict[str, Any]) -> bool:
        """把一次天空动作交给 agent 会话（携带真实目标上下文）。

        这不是问卷：只发一条上下文，模型据此自行判断要不要探测/询问，
        以及本轮能执行哪些工具。AI 不可用时诚实拒绝，不退回直连硬件。
        """
        action = str(context.get("action", ""))
        satellite = str(context.get("satellite_name")
                        or context.get("satellite") or "")
        if self._is_processing:
            self._add_system_message("AI 正在处理上一条请求，天空动作未提交，请稍后再试")
            return False
        if not AI_CORE_AVAILABLE or not self.agent:
            self._add_system_message(
                "AI 未配置，无法就硬件能力进行协商；天空动作未执行。"
                "请先配置 API Key，或改用控制面板手动操作。")
            return False

        try:
            from mbdsdr_ai.sky_negotiation import (SatelliteActionContext,
                                                  action_label,
                                                  build_action_prompt)
            ctx = SatelliteActionContext.from_mapping(context)
            ledger = getattr(self.agent, "sky_ledger", None)
            prompt = build_action_prompt(ctx, ledger)
            label = action_label(action)
        except Exception as e:  # noqa: BLE001 —— 上下文构造失败诚实拒绝
            self._add_system_message(f"天空动作上下文构造失败：{_clean_exc(e)}")
            return False

        self._pending_sky = {"action": action, "satellite": satellite}
        self._add_system_message(
            f"天空动作已交由 AI 协商硬件现实：{label}｜{satellite or '未选择卫星'}")
        self._call_ai(prompt)
        return True

    _SKY_ACTION_TOOLS = {
        "track": "sky_track_satellite",
        "tune": "sky_tune_satellite",
        "gimbal_follow": "sky_gimbal_follow",
        "receive": "sky_receive_satellite",
    }

    def _resolve_pending_sky(self, tool_calls: List[Dict]) -> None:
        """一轮协商结束：告知主窗口模型是否提交了对应动作工具。"""
        pending = self._pending_sky
        if not pending:
            return
        self._pending_sky = None
        action = pending.get("action", "")
        satellite = pending.get("satellite", "")
        expected = self._SKY_ACTION_TOOLS.get(action, "")
        requested = any(
            str(tc.get("name", "")) == expected for tc in (tool_calls or [])
        ) if expected else False
        self.sky_action_resolved.emit(action, satellite, requested)

    @Slot(str)
    def _on_stream_delta(self, piece: str):
        """流式增量实时打字到 AI 消息末尾。"""
        try:
            self._streamed_any = True
            cursor = self.conversation_view.textCursor()
            cursor.movePosition(QTextCursor.End)
            cursor.insertText(piece)
            self.conversation_view.setTextCursor(cursor)
            self.conversation_view.ensureCursorVisible()
        except Exception:
            pass

    @Slot(dict)
    def _on_ai_finished(self, result: dict):
        """AI 调用完成。"""
        self._is_processing = False
        self.send_btn.setEnabled(True)
        self.send_btn.setText("发送")

        content = result.get("content", "")
        tool_calls = result.get("tool_calls", [])
        tool_results = result.get("tool_results", [])
        compacted = result.get("compacted", False)
        # 缺 latency_ms = 没测到：None，绝不当成 0ms。
        latency = ai_steps.latency_ms(result)
        error = result.get("error")

        # 结构化步骤卡：本轮全部工具调用（含 workflow_execute / subagent_execute
        # 多步 JSON 结果的子步骤投影）
        steps = []
        if tool_calls:
            steps = ai_steps.steps_from_chat(tool_calls, tool_results)
            for step in steps:
                self._append_step_card(step)
            # 被 token 门拦下的写动作 → 确认条（用户点允许才带一次性 token
            # 重放同一调用；拒绝/超时都不执行）。
            self._ingest_model_confirmations(tool_calls, tool_results)
            # 转发链只服务「模型请求但工具环未执行」的硬件调用（MCP 注册名）：
            # 已执行的调用在工具环内已经走 MCP handler 落到硬件，不再事后转发
            # （"先执行再转发"是被拆除的坏结构）；软件工具一律不过二次转发。
            self._forward_unexecuted_mcp_calls(tool_calls, len(tool_results))

        # 配了 API Key 走的是模型链路，但工具调用同样要进真实编排器 /
        # Hooks —— 两条入口、一份事实源，状态条数字才不会一半真一半假。
        bridge = self._bridge_obj()
        if bridge is not None and tool_calls:
            for i, tc in enumerate(tool_calls):
                name = str(tc.get("name", ""))
                if not name:
                    continue
                raw = tc.get("arguments", {})
                if isinstance(raw, dict):
                    args = dict(raw)
                elif isinstance(raw, str):
                    try:
                        args = json.loads(raw)
                    except Exception:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                else:
                    args = {}
                res = tool_results[i] if i < len(tool_results) else None
                if res is None:
                    # 工具环没回结果（未执行 / 流被截断）：步骤卡已如实落
                    # running，这里不登记任务、不写 tool_result 事件——
                    # 记成功是伪造，记失败同样是伪造。
                    continue
                bridge.record_external_call(name, args, res)
            self._refresh_live_bar()

        if compacted:
            self._add_system_message("上下文已自动压缩")

        if error:
            guide = _failure_guidance(str(result.get("error_code") or ""),
                                      str(error))
            self._add_ai_message(f"[错误] {error}\n\n{guide}\n\n{content}")
        elif self._streamed_any:
            # 流式已把 content 打字到对话区，不再重复追加完整内容；
            # 仅在流式内容为空（模型不支持流）时才补一条消息。
            if not content:
                self._add_ai_message("（AI 未返回文本内容，可能只执行了工具调用）")
        elif content:
            self._add_ai_message(content)
        else:
            self._add_ai_message("（AI 未返回文本内容，可能只执行了工具调用）")

        failed = [s for s in steps if s.status == ai_steps.STATUS_FAILED]
        if failed:
            names = []
            for step in failed:
                if step.tool not in names:
                    names.append(step.tool)
            self._add_system_message(
                f"本轮有 {len(failed)} 个操作未成功：{'、'.join(names)}。"
                "AI 的文字回复可能没有反映这些失败；"
                "请按「执行步骤」中的错误原因处理后重试。")

        # 没测到耗时就不渲染这一整段，绝不写「耗时 0ms」。
        if latency is None:
            footer = f"调用 {len(tool_calls)} 个工具"
        else:
            footer = f"耗时 {latency:.0f}ms，调用 {len(tool_calls)} 个工具"
        if failed:
            footer += f"，其中 {len(failed)} 个失败"
        self._add_system_message(footer)
        self._resolve_pending_sky(tool_calls)
        self.reply_received.emit(content or "")

    @Slot(str)
    def _on_ai_error(self, error: str):
        """AI 调用出错。"""
        self._is_processing = False
        self.send_btn.setEnabled(True)
        self.send_btn.setText("发送")
        self._add_ai_message(f"AI 调用出错: {error}\n\n"
                             f"{_failure_guidance('', error)}")
        # 协商轮次失败：主窗口必须把按钮回弹，不留下「假装已执行」的勾选
        self._resolve_pending_sky([])
        self.reply_received.emit(f"[错误] {error}")

    def _toggle_log(self):
        # 用 isVisibleTo(self) 而不是 isVisible()：面板在非当前页签/未 show 时
        # 祖先不可见，isVisible() 恒为 False —— 那样每次点击都是"设为可见"，
        # 按钮永远停在「隐藏执行步骤」，点了看不到任何变化
        # （2026-11-10 交互审计记为假活，属真 bug）。
        visible = self.tool_log_group.isVisibleTo(self)
        self.tool_log_group.setVisible(not visible)
        self.toggle_log_btn.setText(
            "隐藏执行步骤" if not visible else "显示执行步骤")

    def get_conversation(self) -> List[Dict]:
        return self._conversation

    def clear_conversation(self):
        self._conversation.clear()
        self.conversation_view.clear()
        self._thumb_sources.clear()
        self.conversation_view._thumb_names.clear()
        self._tool_log.clear()
        while self.step_list_layout.count() > 1:  # 末位 stretch 保留
            item = self.step_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._add_welcome_message()
        if self.agent:
            self.agent.context_manager.clear_history()
