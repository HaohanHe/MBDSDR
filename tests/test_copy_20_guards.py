"""文案审计「最该先改的 20 条」的机检守卫。

原则：每条只做**可机检**的断言——旧文案不存在 / 新文案存在 / 行为可观察。
不跑 Flutter、Gradle 或真机：跨端用源码文本断言，Python 行为用函数调用断言。

对应审计条目编号见各测试名（A01、A09……A36）。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---- A01 采样率：不再声称未发生的自动切换 ---------------------------------

def test_a01_sample_rate_states_fact_not_autoswitch():
    text = _read("desktop/error_remedy.py")
    assert "已自动切换" not in text
    assert "该采样率不被设备支持，未切换" in text
    assert "请选择其中一档后重试" in text


# ---- A09 移动端频谱空态：给原因 + 永远可重试 ------------------------------

def test_a09_spectrum_empty_state_has_reason_and_retry():
    page = _read("mobile/lib/pages/spectrum_page.dart")
    assert "'未知错误'" not in page
    assert "spectrumNoIqError" in page
    assert "spectrumNoIqReasonUnknown" in page
    assert "spectrumRetry" in page
    assert "onRetry" in page

    for name in ("app_zh.arb", "app_en.arb", "app_ja.arb"):
        arb = _read(f"mobile/lib/l10n/{name}")
        for key in ("spectrumNoIqError", "spectrumNoIqReasonUnknown",
                    "spectrumNoIqMessage", "spectrumRetry"):
            assert f'"{key}"' in arb, f"{name} 缺少 {key}"


# ---- A12 spatial：不再有「未知错误/未知原因」，UI 兜底走资源 ---------------

def test_a12_spatial_fallbacks_are_specific_and_resource_backed():
    gc = _read("spatial/app/src/main/java/com/mbdsdr/spatial/net/GatewayController.kt")
    panel = _read("spatial/app/src/main/java/com/mbdsdr/spatial/ui/SdrPanel.kt")
    for text, name in ((gc, "GatewayController.kt"), (panel, "SdrPanel.kt")):
        assert "未知错误" not in text, name
        assert "未知原因" not in text, name
    assert "桌面未返回原因（超时或连接断开）；点刷新重试" in gc
    assert "R.string.sdr_reason_unavailable" in panel

    for res in ("values", "values-en"):
        xml = _read(f"spatial/app/src/main/res/{res}/strings.xml")
        for key in ("sdr_reason_unavailable", "sdr_record_create_failed",
                    "sdr_record_close_failed", "sdr_audio_open_failed"):
            assert f'name="{key}"' in xml, f"{res} 缺少 {key}"


# ---- A13 配置写入失败：点名路径/权限/空间，不写「未知原因」 ---------------

def test_a13_config_write_failure_is_actionable():
    text = _read("desktop/settings_panel.py")
    assert "未知原因" not in text
    assert "_describe_write_failure" in text
    for phrase in ("权限不足", "磁盘已满", "目录或文件不存在",
                   "检查目录权限与磁盘空间", "本次修改仅存在内存中"):
        assert phrase in text


# ---- A14/A15/A16/A17 零信息兜底：改成具体缺什么 --------------------------

def test_a14_a17_missing_reason_fallbacks_are_specific():
    assert "未知原因" not in _read("desktop/weather_panel.py")
    assert "解码器未返回原因" in _read("desktop/weather_panel.py")

    assert "未知原因" not in _read("desktop/satellite_image_panel.py")
    assert "解码器未返回原因" in _read("desktop/satellite_image_panel.py")

    assert "未知原因" not in _read("desktop/device_gateway_dialog.py")
    assert "缺 GNSS 位置" in _read("desktop/device_gateway_dialog.py")

    for rel in ("mbdsdr_ai/sdr_tools.py", "mbdsdr_ai/tripo_assets.py",
                "mbdsdr_ai/sat_links_fetch.py"):
        assert "未知原因" not in _read(rel), rel
    assert "未清除预配置" in _read("mbdsdr_ai/sdr_tools.py")
    assert "未保存预配置" in _read("mbdsdr_ai/sdr_tools.py")
    assert "底层未返回原因" in _read("mbdsdr_ai/tripo_assets.py")


# ---- A18 未登记解码错误码：保留 code，先给可执行动作 ----------------------

def test_a18_unregistered_decode_code_keeps_code_and_next_step():
    text = _read("desktop/status_panel.py")
    assert "请把「详情」原文反馈给开发者" not in text
    assert "未知错误码 {code}" in text
    assert "本次解码未完成" in text
    assert "请先重试或更换样本" in text


# ---- A21 系统异常分类：权限/路径/网络不再伪装成内部故障 -------------------

def test_a21_system_exceptions_are_classified():
    from mbdsdr_ai.error_handler import format_error

    permission = format_error(PermissionError(13, "Permission denied", "/tmp/x"))
    assert permission["title"] == "权限不足"
    assert "/tmp/x" in permission["message"]
    assert "权限" in permission["suggestion"]

    missing = format_error(FileNotFoundError(2, "No such file", "/tmp/y"))
    assert missing["title"] == "路径不存在"
    assert "/tmp/y" in missing["message"]

    network = format_error(ConnectionError("connection refused"))
    assert network["title"] == "网络连接失败"


# ---- A22/A23/A24 错误目录：可执行建议，不暴露内部接线 --------------------

def test_a22_a24_error_catalog_suggestions_are_executable():
    text = _read("mbdsdr_ai/error_catalog.py")
    assert "按错误详情处理" not in text
    assert "打开失败先拔插设备" in text

    assert "内部错误（{exc_type}）" not in text
    assert "内部不变量被破坏" in text
    assert "401 检查 API Key" in text
    assert "429 降低请求频率" in text

    assert "set_tool_executor" not in text
    assert "_exec_one_tool" not in text
    assert "改用串行执行或重启应用" in text


# ---- A26 AI 组件缺失：面向终端用户，不甩 pip 命令 -------------------------

def test_a26_ai_missing_message_is_user_facing():
    text = _read("desktop/ai_panel.py")
    assert "pip install -r requirements.txt" not in text
    assert "请重新运行安装程序或使用完整安装包后重启" in text


# ---- A27 语言选项：标注「部分界面」 --------------------------------------

def test_a27_language_options_disclose_partial_coverage():
    text = _read("desktop/l10n.py")
    assert '"en": "English（部分界面）"' in text
    assert '"ja": "日本語（部分界面）"' in text
    assert "当前仅少量界面已翻译，其余保持中文" in _read("desktop/main_window.py")


# ---- A02 AMR 描述：客观参数，不写「真正的机器学习分类器」 -----------------

def test_a02_amr_description_is_objective():
    text = _read("mbdsdr_ai/agent.py")
    assert "真正的机器学习分类器" not in text
    assert "未做 OTA 与弱信号验证" in text
    assert "128 个内置合成模板" in text
    assert "25 维特征" in text


# ---- A04 MCP：不声称任意 AI IDE 可直接控制硬件 ---------------------------

def test_a04_mcp_claim_is_bounded():
    text = _read("desktop/main_window.py")
    assert "任意 AI IDE" not in text
    assert "需在支持 MCP 的客户端中完成配置后才能调用工具" in text
    assert "未验证所有客户端" in text


# ---- A36 设备占用：不确认持有者就不下断言 --------------------------------

def test_a36_device_busy_does_not_assert_holder():
    handler = _read("mbdsdr_ai/error_handler.py")
    assert "SDR 设备被其他程序占用，无法打开" not in handler
    assert "也可能是 USB 权限或驱动问题" in handler
    assert "程序无法自动确认占用者" in handler

    remedy = _read("desktop/error_remedy.py")
    assert "（无法自动确认占用者）" in remedy


# ---- A05/A06（含同型 A07）工具描述：只写输入输出与限制 --------------------

def test_a05_a06_tool_descriptions_have_no_self_praise():
    text = _read("mbdsdr_ai/sdr_tools.py")
    for phrase in (
        "这是 SDR 最核心的功能",
        "这是 AI 视觉分析 SDR 信号的关键工具",
        "这是 AI 辅助信号分析的核心工具",
        "这是 AI 自主找台的核心工具",
        "新时空核心功能",
    ):
        assert phrase not in text, phrase
    assert "限制：只截当前画面" in text
    assert "不支持数字语音解码" in text
    assert "仅支持常见类型" in text


# ---- A33 移动端未配置提示：不把某一个服务商写成唯一前提 ------------------

def test_a33_chat_unconfigured_message_names_service_as_default():
    zh = _read("mobile/lib/l10n/app_zh.arb")
    assert "当前内置端点：硅基流动；模型可改" in zh
    assert "配置硅基流动 API key 后即可开始对话" not in zh
    for name in ("app_en.arb", "app_ja.arb"):
        arb = _read(f"mobile/lib/l10n/{name}")
        assert '"chatUnconfiguredMessage"' in arb


# ---- A34 帮助面板入口失败：说清哪一步没做成 + 下一步 ---------------------

def test_a34_help_panel_route_failure_is_actionable():
    text = _read("desktop/help_panel.py")
    assert "入口执行失败" not in text
    assert "未找到唯一的真实命令入口" not in text
    assert "请先在主窗口打开对应面板后重试" in text


# ---- A28「诚实」自证式标签：改成行为与返回值 -----------------------------

def test_a28_honesty_labels_replaced_with_behavior():
    agent = _read("mbdsdr_ai/agent.py")
    for phrase in ("【诚实标注】", "诚实空态", "诚实报错", "诚实返回",
                   "诚实报 UNAVAILABLE", "诚实 EMPTY"):
        assert phrase not in agent, phrase
    assert "当前原型无硬件传感器实时推流" in agent
    assert "无信号 active 为 false" in _read("mobile/lib/app/tool_catalog.dart")
    assert "诚实" not in _read("mobile/lib/app/tool_catalog.dart")
    assert "诚实" not in _read("mobile/lib/pages/tools_catalog_page.dart")


# ---- A32 解码器长尾：真机验证状态用可核对事实 ----------------------------

def test_a32_decoder_tail_verification_state_is_factual():
    text = _read("mbdsdr_ai/core/mcp_server.py")
    assert "真机验证多为 PENDING" not in text
    assert "真机验证：未验证（0 项）" in text


# ---- 合规限定语：审计第七节 12 条必须原样保留 ----------------------------

COMPLIANCE_QUALIFIERS = [
    ("desktop/main_window.py", "中性示例站 45.0°N 120.0°E · 非你的位置"),
    ("desktop/main_window.py",
     "缺少 freq_mhz：拒绝执行 tune_fm（不接受演示频率）。"),
    ("desktop/rf_sky_view.py", "示例位置会全程标注，不会当成你的位置"),
    ("desktop/spectrum_widget.py", "没有真实采样就不画噪声条"),
    ("desktop/control_panel.py", "已连接：增益读数为请求值，硬件未回读"),
    ("desktop/main_window.py",
     "SDR 断开结果未知；保持桌面占用，请重试断开确认释放"),
    ("desktop/capability_catalog.py", "无样本，仅按协议数学性质钉扎（不宣称已支持）"),
    ("mbdsdr_ai/decoders.py", "不据此声明 OTA 或弱信号灵敏度已验收。"),
    ("spatial/app/src/main/java/com/mbdsdr/spatial/Main.kt",
     "手部追踪不可用（HUD 步进仍可用）"),
    ("desktop/module_panel.py",
     "现在可以：点「刷新」重试；反复超时就拔插设备后重启程序。"),
    ("spatial/app/src/main/java/com/mbdsdr/spatial/ui/HardwareModelGallery.kt",
     "示意光学望远镜；仅展示外形，不提供焦距、集光能力或星等极限计算。"),
]


def test_compliance_qualifiers_are_preserved():
    """审计第七节的正面样本一条都不许在这一批改写里被删掉。"""
    for rel, phrase in COMPLIANCE_QUALIFIERS:
        assert phrase in _read(rel), f"{rel} 丢失限定语：{phrase}"

    # 第 12 条从 Dart 源码迁到了中文资源；语义必须逐字保留。
    assert "当前无实时 IQ，不显示模拟数据。" in _read("mobile/lib/l10n/app_zh.arb")
