# SPDX-License-Identifier: MIT
"""
MBDSDR 桌面端设置单一事实源（desktop/config_schema.py）
=========================================================

本模块是**唯一**定义"设置项"的地方：键名、默认值、类型、取值范围、枚举选项、
分组、人话文案、是否需重启、存储后端。UI（settings_panel.py）只按 schema 渲染，
不许再写第二份默认值；settings.py 的 DEFAULTS 也从这里派生。

设计红线：
  * 默认值必须有出处：每条 ``source`` 写清取自哪个文件/哪一行/哪个上游约定，
    不允许"拍脑袋"。
  * source 机检口径（tests/test_config_schema_source_symbols.py）：该检查
    **只钉「引用的符号还在不在」**，不比对整句文案——
      - 能证明：写到的 ``desktop/xxx.py`` 里的 ``SYM`` / C++ 文件里的
        ``kFoo`` 此刻确实存在（改成不存在的名字会立刻红）；
      - 不能证明：这条 source 对默认值的描述仍然准确。数值/语义可能已经
        改过、符号名没跟着变，机检照样绿；
      - 「符号还在、语义已变」只能人工复核：改默认值或改语义时顺手读一眼
        source 指向的代码，别把机检绿灯当成描述正确的证据。
    纯散文（历史沿革等确无符号可判定的段落）须显式标注
    「历史说明，不参与机检」，机检据此跳过；没标注的散文会进
    unverifiable_mentions() 清单等人工处理。
  * 答不出"用户何时想改 / 默认依据 / 改错怎么办"的项，不进 exposed，
    在本文件底部 LOCKED 区登记原因（文档 docs/settings-inventory.md 同步）。
  * 越界/坏值绝不崩：数值夹到范围、未知枚举回默认，并让调用方能看见原因
    （:func:`validate_value` 返回 reason，导入流程据此汇报，不静默吞掉）。

存储后端（storage）：
  * ``settings``   → desktop_settings.json（DesktopSettings，原子写 + 防抖）
  * ``gui_config`` → ~/.mbdsdr/gui_config.json（观测站坐标，沿用既有权威源）
  * ``ai_config``  → ~/.mbdsdr/config.json（AI 参数，沿用 mbdsdr_ai.config）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# 静噪默认值/范围取自内核常量，schema 不再写第二份字面量（A5 交付说明）。
# 内核缺失（如裁剪打包）时退回同值，避免整个设置页签导入失败。
try:
    from mbdsdr_ai.squelch import (
        DEFAULT_SQUELCH_DBFS, SQUELCH_MAX_DBFS, SQUELCH_MIN_DBFS,
    )
except ImportError:  # pragma: no cover - 仅内核缺失时
    DEFAULT_SQUELCH_DBFS = -50.0
    SQUELCH_MAX_DBFS = -20.0
    SQUELCH_MIN_DBFS = -100.0

try:
    from mbdsdr_ai.skyengine.stars import EXTINCTION_K as _SKY_EXTINCTION_K
except ImportError:  # pragma: no cover - 仅内核缺失时
    _SKY_EXTINCTION_K = 0.2

# 采样率默认值的单一事实源是 desktop/constants.py（它又派生自
# mbdsdr_ai.sdr_backend.DEFAULT_SAMPLE_RATE_HZ=2.4 MS/s）；这里不写第二份字面量。
try:
    from desktop.constants import DEFAULT_SAMPLE_RATE_HZ as _DEFAULT_SAMPLE_RATE_HZ
except ImportError:  # desktop 目录直接上 sys.path（脚本/测试）时
    try:
        from constants import DEFAULT_SAMPLE_RATE_HZ as _DEFAULT_SAMPLE_RATE_HZ
    except ImportError:  # 常量模块也不可用时退回同值，保证 schema 仍可导入
        _DEFAULT_SAMPLE_RATE_HZ = 2_400_000

#: 合法解调模式 = 「UI 能选中」∩「后端接受」，不手写第二份清单：
#:   * desktop/mode_registry.py 的 analog 模式（下拉项见 desktop/control_panel.py:314，
#:     由 _PANEL_MODE_ORDER 过滤注册表，两者集合相等）；
#:   * mbdsdr_ai/core/controller.py:43 VALID_MODES（set_demod 的校验集合）。
#: decode_router 的 DIGITAL_MODE_CAPABILITIES 是 adsb/ft8 等数字解码器，
#: 与模拟解调模式不是同一概念，故不并入。
try:
    from mode_registry import mode_names as _mode_names
except ImportError:  # 包内导入
    from .mode_registry import mode_names as _mode_names

try:
    from mbdsdr_ai.core.controller import VALID_MODES as _BACKEND_VALID_MODES
except ImportError:  # 裁剪打包没有后端控制器时，以 UI 可选项为准
    _BACKEND_VALID_MODES = ()

_UI_DEMOD_MODES = tuple(_mode_names("analog"))
_LEGAL_DEMOD_MODES = (
    tuple(m for m in _UI_DEMOD_MODES if m in _BACKEND_VALID_MODES)
    if _BACKEND_VALID_MODES else _UI_DEMOD_MODES
)

#: 配置导出格式版本（导出文件里写这个整数）。
#: 版本策略：**同主版本允许导入并迁移**（缺字段按默认补齐、多字段列出后忽略），
#: 只有跨主版本才拒绝——主版本变化意味着字段语义/取值范围可能重定义，
#: 按旧语义解释会写坏设置。
CONFIG_SCHEMA_VERSION = 1
CONFIG_SCHEMA_MAJOR = 1
CONFIG_SCHEMA_MINOR = 0

#: 分组展示顺序（设置面板页签）。未列分组不会显示。
GROUP_ORDER: Tuple[str, ...] = (
    "通用",
    "显示与主题",
    "星象仪",
    "频谱与解码",
    "卫星与多普勒",
    "AI",
    "存储与日志",
    "服务与远程访问",
)


@dataclass(frozen=True)
class SettingItem:
    """一个设置项的完整定义（默认值 + 校验 + 文案 + 生效方式）。"""

    key: str
    group: str
    label: str
    help: str
    kind: str                      # bool | int | float | enum | text
    default: Any
    source: str                    # 默认值出处（文件:行号 / 上游约定）
    choices: Tuple[Tuple[Any, str], ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    step: Optional[float] = None
    requires_restart: bool = False
    restart_note: str = ""
    #: 非「重启应用」但也不是下一帧生效的项（重连 / 重启某个服务 / 下次录音）。
    #: 面板渲染成同款橙色提示，避免用户以为改完立刻生效。结构化 apply_mode
    #: 字段是后续独立一项；在那之前这里如实写一句话，不允许留空装没事。
    apply_note: str = ""
    storage: str = "settings"
    exposed: bool = True           # False = 内部键（不在面板出现，但仍参与导入导出）
    secret: bool = False           # True = 永不写入导出文件

    @property
    def choice_values(self) -> Tuple[Any, ...]:
        return tuple(v for v, _ in self.choices)

    @property
    def choice_labels(self) -> Tuple[str, ...]:
        return tuple(lbl for _, lbl in self.choices)


def _e(value: Any, label: str) -> Tuple[Any, str]:
    return (value, label)


# ---------------------------------------------------------------------------
# 设置项定义（全量）
# ---------------------------------------------------------------------------
ALL_ITEMS: Tuple[SettingItem, ...] = (
    # ---------------------------------------------------------------- 通用
    SettingItem(
        key="ui_language", group="通用", kind="enum",
        label="界面语言", default="zh",
        help="切换界面语言。译文未构建时保持简体中文，不会出现半坏翻译。",
        source="desktop/settings.py DEFAULTS['ui_language']；源语言约定见 "
               "desktop/l10n.py SUPPORTED_UI_LANGUAGES（zh/en/ja）",
        choices=(_e("zh", "简体中文"), _e("en", "English"), _e("ja", "日本語")),
        requires_restart=True,
        restart_note="Qt 翻译器必须在窗口创建前安装，切换后重启应用才生效。",
    ),
    SettingItem(
        key="touch_mode", group="通用", kind="enum",
        label="触屏适配", default="auto",
        help="默认自动：检测到触屏硬件（Qt 指针设备 / Windows 数字化仪标志），"
             "或收到真实触控事件时，自动放大按钮与滚动条；强制项仅用于排障。",
        source="desktop/settings.py DEFAULTS['touch_mode']；检测语义见 desktop/touch_manager.py TouchManager",
        choices=(_e("auto", "自动检测（推荐）"), _e("on", "强制触屏"), _e("off", "强制鼠标")),
    ),

    # --- 身份与硬件接线：从主界面收进设置（用户 2026-11-07 明确要求） ---
    # 这三项原先是 exposed=False 的「内部键」，靠顶栏常驻输入框 / 连接对话框
    # 修改，结果主界面被配置框占满、设置页反而空的。现在统一收进设置：
    # 主界面只展示频谱与天空，身份/接线这类「改一次就不管」的东西留在这里。
    SettingItem(
        key="callsign", group="通用", kind="text",
        label="操作员呼号", default="",
        help=("业余无线电呼号。用于日志/通联标识，属于身份配置，不在主界面常驻展示；"
              "留空表示未设置，绝不写死示例呼号。"),
        source="desktop/settings.py DEFAULTS['callsign']=\"\"（原顶栏输入框同一键）",
    ),
    SettingItem(
        key="gnss_port", group="通用", kind="text",
        label="GNSS 串口", default="",
        help=("GNSS 接收机所接串口（如 COM4）。留空 = 自动探测；"
              "改动在下次连接 GNSS 时生效。"),
        apply_note="改完需重新连接 GNSS 才生效（不必重启应用）",
        source="desktop/settings.py DEFAULTS['gnss_port']=\"\"（原 GNSS 连接对话框同一键）",
    ),
    SettingItem(
        key="gnss_baudrate", group="通用", kind="enum",
        label="GNSS 波特率", default=9600,
        help="与 GNSS 接收机一致的波特率；多数模块出厂为 9600。",
        apply_note="改完需重新连接 GNSS 才生效（不必重启应用）",
        source="desktop/main_window.py baud_combo（GNSS 连接对话框，"
               "9600/19200/38400/57600/115200）；默认值取 desktop/settings.py "
               "DEFAULTS['gnss_baudrate']",
        choices=tuple(_e(b, str(b)) for b in
                      (9600, 19200, 38400, 57600, 115200)),
    ),
    SettingItem(
        key="sdr_autoreconnect", group="通用", kind="bool",
        label="SDR 自动恢复", default=True,
        help=("默认开启：桌面在设备断线或重新插入时按有限次数自动重连；"
              "关闭时才只允许手动连接。环境变量 MBDSDR_SDR_AUTORECONNECT 优先。"),
        apply_note="立即生效；新策略会重置本轮重试预算",
        storage="ai_config",
        source="mbdsdr_ai/core/controller.py read_sdr_autoreconnect_setting；"
               "PRD §10.6 要求重试可数、可停、可解释",
    ),
    SettingItem(
        key="sdr_reconnect_max_attempts", group="通用", kind="int",
        label="SDR 最大重试次数", default=6, minimum=1, maximum=20, step=1,
        help=("每轮断线最多自动尝试的次数；达到上限后停止并提示手动重连，"
              "不会无限循环。成功连接或新热插拔会开始新一轮预算。"),
        apply_note="立即生效；建议 6（1/2/4/8/16/30 秒退避）",
        storage="ai_config",
        source="mbdsdr_ai/reconnection.py DEFAULT_MAX_ATTEMPTS=6；"
               "PRD §10.7.3 AC-R11 gave_up",
    ),
    SettingItem(
        key="perf_profile", group="通用", kind="enum",
        label="接收性能档", default="eco",
        help=("决定**默认接收采样率 / 频谱与 GNSS 刷新率**。"
              "省电档 1.024 MS/s：普通笔记本上 CPU 约为 2.4 MS/s 的三分之一，"
              "GNSS 与设置页不会再被 IQ 流水线挤得原地不动；"
              "均衡/精细档给宽带解码与录制用。切档即时改 GNSS 轮询 / 频谱刷新；"
              "采样率只作为下次连接的默认值，不覆盖控制面板手动选的档、"
              "也不重建已连接的流水线（重建会卡住 UI）。FFT 点数不归本档管，"
              "唯一真值源是「FFT 点数」设置项。"),
        apply_note="刷新与 GNSS 轮询立即生效；采样率默认值下次连接生效",
        source="desktop/perf_profile.py PROFILES（档位采样率取自 "
               "mbdsdr_ai.sdr_backend.RTLSDRBackend.SAMPLE_RATES）；"
               "默认值口径见用户 2026-11-10「电脑没有那么强大…得让路」",
        choices=(_e("eco", "省电（1.024 MS/s）"),
                 _e("balanced", "均衡（2.048 MS/s）"),
                 _e("quality", "精细（2.400 MS/s）")),
    ),

    # ---------------------------------------------------------------- 显示与主题
    SettingItem(
        key="focus_mode", group="显示与主题", kind="bool",
        label="专注页面（默认极简）", default=True,
        help=("开启时主界面只保留频谱/天空与最小状态行：频率/采样率/GNSS/"
              "多普勒/发射/增益等工程读数收进「详细」按钮，点开即见。"
              "功能一个不删，只是不再占用户注意力——极简的是页面，不是软件。"),
        source="desktop/main_window.py set_focus_mode()"
               "（用户 2026-11-07 口径：页面极简，不是整个软件极简）",
    ),
    SettingItem(
        key="free_float_panels", group="显示与主题", kind="bool",
        label="自由窗口（面板可拖出）", default=True,
        help=("开启时顶栏出现「⧉」：左栏/右栏可弹出成自由浮层，"
              "标题条按住即拖、可折叠、可提升为独立窗口、可归位，"
              "位置随窗口状态记住。关闭则退回固定三栏。"),
        source="desktop/main_window.py set_free_float_enabled()"
               "（对齐原型 index.html 的 position:absolute 浮层 / 自由窗口）",
    ),
    SettingItem(
        key="theme", group="显示与主题", kind="enum",
        label="主题", default="dark_car",
        help="整套配色与控件样式；频谱/瀑布会同步换色。",
        # 必须与 themes.DEFAULT_THEME 一致：DEFAULTS 由本表生成，写死旧值会
        # 让 settings.get("theme", DEFAULT_THEME) 永远拿到旧主题——2026-11-09
        # 改默认主题时这里没跟着改，截图仍是浅色，白折腾一轮。
        # tests/test_theme_switch.py::test_schema_default_matches_themes 钉住。
        source="desktop/themes.DEFAULT_THEME（出厂深色；浅色仍可在此切换）",
        choices=(_e("default", "默认浅色"), _e("dark", "深色"),
                 _e("high_contrast", "高对比（无障碍）"),
                 _e("dark_car", "CarWith 深色"), _e("figma", "Figma 深色")),
    ),
    SettingItem(
        key="show_waterfall", group="显示与主题", kind="bool",
        label="显示瀑布图", default=True,
        help=("关闭后只保留频谱曲线，可省一点绘制开销。"
              "联动：关闭时「瀑布历史深度」与「瀑布时间平滑」不再可见，"
              "但两项取值仍保留，重新打开即恢复。"),
        source="desktop/settings.py DEFAULTS['show_waterfall']；消费点 desktop/spectrum_widget.py show_waterfall",
    ),

    # ---------------------------------------------------------------- 星象仪
    SettingItem(
        key="sky_pressure_hpa", group="星象仪", kind="float",
        label="当地大气压", default=1013.25, minimum=800.0, maximum=1100.0,
        step=1.0,
        help="用于地平线附近的大气折射修正；与当地气象站读数一致时高度角更准。",
        source="desktop/rf_sky_view.DISPLAY_REFRACTION_PRESSURE_HPA（1013.25 hPa）",
    ),
    SettingItem(
        key="sky_temperature_c", group="星象仪", kind="float",
        label="当地气温", default=10.0, minimum=-50.0, maximum=50.0,
        step=1.0,
        help="与气压一起决定折射强度；极端高温/低温下地平线附近高度角会有差异。",
        source="desktop/rf_sky_view.DISPLAY_REFRACTION_TEMPERATURE_C（10.0 °C）",
    ),
    SettingItem(
        key="bortle", group="星象仪", kind="int",
        label="光害等级（Bortle）", default=3, minimum=1, maximum=9, step=1,
        help=("你头顶天空的光害程度：1=极暗乡村（银河照亮地面），"
              "5=郊外可见银河但无细节，9=市中心（几乎看不到银河）。"
              "等级越高可见星数越少——同一视场下 Bortle 3 的可见星数约为 "
              "Bortle 8 的 7 倍（本星表实测 1456 对 194 颗）。"
              "本模型对 1–3 档统一取裸眼极限 6.5 等，4 档起每档少约 0.35 等。"
              "联动：与「大气消光系数 k」叠加——本项定天顶极限星等，"
              "消光只按仰角压低低空天体，两者不重复计。"),
        source="mbdsdr_ai/skyengine/stars.py:155 DEFAULT_BORTLE=3",
    ),

    # ---------------------------------------------------------------- 频谱与解码
    SettingItem(
        key="fft_size", group="频谱与解码", kind="enum",
        label="FFT 点数（计算分辨率）", default=2048,
        help=("本项决定计算分辨率（RBW 与峰值测量精度）：点数越大，相邻频率越容易"
              "被分开，但单帧 FFT 越慢。"
              "显示分辨率不由本项决定——谱线会按 max 抽取到「画布像素宽 / 性能档」"
              "允许的根数，因此选 4096 时屏幕上的列数通常仍是 512 根左右；"
              "实际「计算 N / 显示 M」见频谱工具栏「更多 → FFT」行。"
              "更大的点数（8192/16384）当前内核不支持：C++ 侧与 AI 工具只认 "
              "1024/2048/4096，越界会被回退 2048（分辨率骤降 4×/8×），"
              "因此这里只暴露三档。"
              "联动：与「频谱平均帧数」叠加——点数越大单帧越慢，再平均多帧会更迟钝。"),
        source="desktop/spectrum_widget.py SpectrumDataGenerator.FFT_SIZES"
               "（1024/2048/4096，默认 2048）；C++ 档位见 "
               "cpp/src/ui/settings_dialog.h displayFftSize()"
               "（与 cpp/src/dsp/spectrum_engine.h setFftSize() 同三档）",
        choices=(_e(1024, "1024（快）"), _e(2048, "2048（均衡）"),
                 _e(4096, "4096")),
    ),
    SettingItem(
        key="fft_window", group="频谱与解码", kind="enum",
        label="频谱窗函数", default="Nuttall",
        help="抑制频谱泄漏；Nuttall 旁瓣最低，Flattop 更适合测幅度。",
        source="desktop/spectrum_widget.py SpectrumDataGenerator.WINDOWS"
               "（Nuttall/Hann/Hamming/Blackman/Flattop/None）；上游 "
               "cpp/src/dsp/spectrum_engine.h setWindowType()"
               "（0=Hann 1=Flattop 2=Blackman）",
        choices=tuple((w, w) for w in
                      ("Nuttall", "Hann", "Hamming", "Blackman", "Flattop", "None")),
    ),
    SettingItem(
        key="fft_avg_frames", group="频谱与解码", kind="enum",
        label="频谱平均帧数", default=1,
        help=("多帧平均让底噪更平滑、弱信号更易读，但会拖慢响应。"
              "联动：与「FFT 点数（计算分辨率）」叠加，点数越大单帧越慢，"
              "平均帧数越多总延迟越高。"),
        source=("desktop/spectrum_widget.SpectrumDataGenerator.AVG_FRAMES"
                "（默认第 0 项 1；档位 1/4/8/16）"),
        choices=(_e(1, "不平均"), _e(4, "4 帧"), _e(8, "8 帧"), _e(16, "16 帧")),
    ),
    SettingItem(
        key="waterfall_palette", group="频谱与解码", kind="enum",
        label="瀑布配色", default="sdrpp",
        help=("默认用 SDR++ 的 Turbo 色表（深紫蓝→蓝→青→绿→黄→红），"
              "底噪落冷端、强信号烧到红端，弱信号层次最清楚；"
              "低饱和米白色带旧方案，长时间盯屏不刺眼但层次弱。"),
        source="desktop/spectrum_widget.py: WATERFALL_COLORS（默认 Turbo）/ WATERFALL_COLORS_SOFT",
        choices=(_e("sdrpp", "SDR++ Turbo（默认）"), _e("soft", "低饱和（米白）")),
    ),
    SettingItem(
        key="peak_threshold_db", group="频谱与解码", kind="float",
        label="峰值判定阈值", default=6.0, minimum=1.0, maximum=30.0, step=1.0,
        help=("峰值显示门：高于「本帧全部有限 bin 的中位数」多少 dB 才算一个峰。"
              "这是相对余量，不是绝对 dBFS 电平（中位数随信号环境浮动，"
              "所以同一阈值在不同噪声下卡到的峰不同）。"
              "调大只标强信号，调小会标出更多弱峰。"
              "联动：仅当「标注峰值」开启时才会在谱面画出峰点，关闭后本阈值仍保存。"),
        source="desktop/spectrum_widget.py: _PEAK_REL_DB_DEFAULT"
               "（峰值显示门，默认 6.0 dB，基准为全帧中位数）",
    ),
    SettingItem(
        key="show_peaks", group="频谱与解码", kind="bool",
        label="标注峰值", default=False,
        help=("在谱面上画出超过阈值的峰点与频率标签。默认关：峰位按每帧现算，"
              "谱线一抖标签就逐帧换位置，静止时也读不稳。"
              "联动：标不标由「峰值判定阈值」决定，阈值越大画出的峰越少。"),
        source="desktop/spectrum_widget.py: _PlotState.show_peaks（默认 False）",
    ),
    SettingItem(
        key="waterfall_smooth", group="频谱与解码", kind="bool",
        label="瀑布时间平滑", default=False,
        help=("对瀑布逐行做轻度 IIR 平滑，弱信号轨迹更连贯，但快速突发会被抹淡。"
              "联动：仅当「显示瀑布图」开启时有意义，关闭后平滑不参与绘制。"),
        source="desktop/spectrum_widget.py:173 wf_smooth=False；UI 默认见 :1795",
    ),
    SettingItem(
        key="show_bookmarks", group="频谱与解码", kind="bool",
        label="显示书签旗标", default=True,
        help="在谱面顶部显示书签竖旗，点击可直接调到该频点。",
        source="desktop/spectrum_widget.py:852 show_bookmarks=True",
    ),
    SettingItem(
        key="show_bandplan", group="频谱与解码", kind="bool",
        label="显示频段彩带", default=True,
        help="按 bandplan.json 在谱面标注短波/航空/业余/卫星等频段。",
        source="desktop/spectrum_widget.py:855 show_bandplan=True",
    ),
    SettingItem(
        key="squelch_default_db", group="频谱与解码", kind="int",
        label="静噪门限默认值", default=int(DEFAULT_SQUELCH_DBFS),
        minimum=int(SQUELCH_MIN_DBFS), maximum=int(SQUELCH_MAX_DBFS), step=1,
        help=("静噪门限＝比该模式「噪声基线」高多少的余量（相对值，不是绝对音频 dBFS）。"
              "刻度映射：-100 ≈ 0 dB（几乎常开）、-50 ≈ 6 dB（默认）、"
              "-20 ≈ 16 dB（只放行强信号）。滑块数字沿用旧键名，但含义已是相对余量；"
              "噪声基线由解调后的谱峰/谱中位自动标定，切换模式或改变增益会重标。"
              "余量越高越容易切断弱信号，越低越容易放过底噪。"),
        source="mbdsdr_ai/squelch.py SQUELCH_MIN_DBFS/SQUELCH_MAX_DBFS/"
               "DEFAULT_SQUELCH_DBFS 与余量映射；margin_threshold_db() 为唯一换算入口",
    ),
    SettingItem(
        key="tuning_step_hz", group="频谱与解码", kind="enum",
        label="调谐步进", default=10_000,
        help=("滚轮/方向键与频谱吸附网格按这个步进走，与顶部「步进」下拉框同值。"
              "10 kHz 是默认平衡点；细调选 1/10/100 Hz，快速跨越选 1 MHz。"
              "七档与 C++ kStepValuesHz 一致（含 1 Hz）。"),
        source="desktop/spectrum_widget.py:921 snap_interval=10_000；"
               "档位同 desktop/control_panel.py step_combo（七档，按位置映射）；"
               "cpp/src/ui/main_window.cpp kStepValuesHz（七档）",
        choices=(_e(1, "1 Hz"), _e(10, "10 Hz"), _e(100, "100 Hz"),
                 _e(1_000, "1 kHz"), _e(10_000, "10 kHz"),
                 _e(100_000, "100 kHz"), _e(1_000_000, "1 MHz")),
    ),

    SettingItem(
        key="waterfall_depth_rows", group="频谱与解码", kind="enum",
        label="瀑布历史深度", default=256,
        help=("瀑布图保留多少行历史，决定能向上回溯多久。"
              "只提供六档（128/256/512/1024/2048/4096 行），与 C++ 界面和 AI "
              "工具同一枚举；非档位值（如 384）回落 256 并在状态栏说明原因。"
              "2048 行在 512 bin 下约 4 MB、2048 bin 下约 16 MB。"
              "深度只影响回看长度与内存，不拖慢每帧刷新；"
              "在瀑布窗口滚轮上滚即可回看，下滚回到最新。"
              "联动：仅当「显示瀑布图」开启时才有可见效果，关闭时本项设置仍保留。"),
        source="desktop/spectrum_widget.py WF_DEPTH_CHOICES / set_waterfall_depth()；"
               "cpp/src/core/tokens.h kWaterfallDepthChoices 同六档",
        choices=(_e(128, "128 行"), _e(256, "256 行"), _e(512, "512 行"),
                 _e(1024, "1024 行"), _e(2048, "2048 行"), _e(4096, "4096 行")),
    ),
    SettingItem(
        key="sky_extinction_k", group="星象仪", kind="float",
        label="大气消光系数 k", default=float(_SKY_EXTINCTION_K),
        minimum=0.0, maximum=0.5, step=0.01,
        help=("大气对星光的消光强度：Δm = k / sin(仰角)，逐星按各自高度计算。"
              "0=理想无消光，0.2=晴朗海平面（默认），0.5=雾霾/低空污染。"
              "它只压低低仰角天体，不改变 Bortle 决定的天顶极限星等，两者不重复计。"
              "联动：与「光害等级（Bortle）」一起决定可见星数，改一个而另一个不动时星数仍会变。"),
        source="mbdsdr_ai/skyengine/stars.py EXTINCTION_K=0.2；"
               "desktop/rf_sky_view.py set_extinction()（set_extinction_k() 为同函数别名）",
    ),

    # ---------------------------------------------------------------- 存储与日志
    SettingItem(
        key="record_dir", group="存储与日志", kind="text",
        label="录音目录", default="",
        help=("录制的 IQ/音频文件存到这里。留空 = 用户目录下的 "
              "MBDSDR/recordings（删/升级程序目录不会连带删除录音）。"
              "改目录只影响新录音，已有录音不动。"),
        apply_note="只影响新录音；当前录音会话与已有文件不受影响",
        source=("desktop/main_window.py 旧实现写死 ~/mbdsdr_recordings"
                "（历史说明，不参与机检）；"
                "新唯一来源 desktop/settings.py resolve_record_dir()"),
    ),
    SettingItem(
        key="record_dir_inside_program_ack", group="存储与日志", kind="bool",
        label="已确认允许录音写进程序目录", default=False,
        help=("内部键：只有用户把录音目录手选到程序目录内、并在首次录音弹窗里"
              "选「仍用当前目录」时才置真。置真后不再重复提示；目录一旦移出"
              "程序目录即失效（判定见 settings.record_dir_inside_program）。"),
        source="desktop/main_window.py:_start_recording 前置确认",
        exposed=False,
    ),
    SettingItem(
        key="log_level", group="存储与日志", kind="enum",
        label="日志级别", default="INFO",
        help=("默认 INFO 只记常规信息；DEBUG 会多出调试细节，便于排查设备/解码问题。"
              "级别在启动阶段读取，改完需重启应用才生效。"),
        source=("desktop/logging_setup.py:configure_logging（默认 INFO；"
                "消费点 desktop/main.py:main 启动时调用）"),
        choices=(_e("INFO", "INFO（常规）"), _e("DEBUG", "DEBUG（调试）")),
        requires_restart=True,
        restart_note="日志级别在启动阶段读取，切换后重启应用才生效。",
    ),

    # ---------------------------------------------------------------- 卫星与多普勒
    SettingItem(
        key="observer_lat", group="卫星与多普勒", kind="float",
        label="观测地点纬度", default=None, minimum=-90.0, maximum=90.0, step=0.000001,
        storage="gui_config",
        help=("北纬为正。未设置时卫星过境/天空图保持空状态，不编造位置。"
              "联动：需与「观测地点经度」一起填写，缺任一项过境列表都为空。"),
        source="desktop/main_window.py _observer_lat（初始 None；从 gui_config.json 读回）",
    ),
    SettingItem(
        key="observer_lon", group="卫星与多普勒", kind="float",
        label="观测地点经度", default=None, minimum=-180.0, maximum=180.0, step=0.000001,
        storage="gui_config",
        help=("东经为正。与纬度一起决定过境时刻与多普勒曲线。"
              "联动：需与「观测地点纬度」一起填写，缺任一项过境列表都为空。"),
        source="desktop/main_window.py _observer_lon（初始 None；从 gui_config.json 读回）",
    ),
    SettingItem(
        key="pass_min_elevation_deg", group="卫星与多普勒", kind="float",
        label="过境最低仰角", default=10.0, minimum=0.0, maximum=45.0, step=1.0,
        help=("过境列表只保留「峰值仰角」不低于该值的过境（度）。"
              "0=连贴地过境也列；45=只留头顶高仰角的好机会。"
              "联动：打开「显示低仰角过境」时，下限让位到 5°。"),
        source="desktop/settings.py: effective_pass_min_elevation_deg()"
               "（消费点接线见 docs/settings-inventory.md §9.1）",
    ),
    SettingItem(
        key="pass_window_hours", group="卫星与多普勒", kind="int",
        label="过境搜索窗口", default=24, minimum=1, maximum=72, step=1,
        help=("向未来搜索多少小时的过境（1–72）。窗口越长列表越多、算得越久。"),
        source="desktop/settings.py: effective_pass_window_hours()"
               "（消费点接线见 docs/settings-inventory.md §9.1）",
    ),
    SettingItem(
        key="show_low_elevation_passes", group="卫星与多普勒", kind="bool",
        label="显示低仰角过境", default=False,
        help=("联动：与「过境最低仰角」联动——打开后把峰值仰角 5°–"
              "「过境最低仰角」之间的过境也列出来"
              "（适合追低轨/地平线附近的机会）；关闭只列达到最低仰角的过境。"),
        source="desktop/settings.py: effective_show_low_elevation_passes() / "
               "effective_pass_visibility_gate_deg()",
    ),

    # ---------------------------------------------------------------- AI
    SettingItem(
        key="ai_temperature", group="AI", kind="float",
        label="回答随机度（temperature）", default=0.7,
        minimum=0.0, maximum=2.0, step=0.05,
        storage="ai_config",
        help=("越高越发散、越低越保守；无线电操作建议 0.2–0.8。"
              "联动：与「采样截断（top_p）」一起控制回答风格。"),
        source="mbdsdr_ai/config.py:24 DEFAULT_CONFIG temperature=0.7",
    ),
    SettingItem(
        key="ai_top_p", group="AI", kind="float",
        label="采样截断（top_p）", default=0.9,
        minimum=0.0, maximum=1.0, step=0.05,
        storage="ai_config",
        help=("只从累计概率前 top_p 的词里采样。"
              "联动：与「回答随机度（temperature）」一起控制回答风格。"),
        source="mbdsdr_ai/config.py:25 DEFAULT_CONFIG top_p=0.9",
    ),
    SettingItem(
        key="ai_max_output_tokens", group="AI", kind="int",
        label="单次回答长度上限", default=2048, minimum=128, maximum=16384,
        step=128, storage="ai_config",
        help="太小会截断长回答；太大更慢也更费额度。",
        source="mbdsdr_ai/config.py:21 max_output_tokens=2048",
    ),
    SettingItem(
        key="ai_max_context_tokens", group="AI", kind="int",
        label="上下文窗口", default=8192, minimum=1024, maximum=131072,
        step=1024, storage="ai_config",
        help="模型一次能记住的对话长度；超出后按压缩阈值自动摘要。",
        source="mbdsdr_ai/config.py:20 max_context_tokens=8192",
    ),
    SettingItem(
        key="ai_timeout", group="AI", kind="int",
        label="请求超时（秒）", default=60, minimum=5, maximum=300, step=5,
        storage="ai_config",
        help="本地小模型可调大；网络差时调大能减少超时失败。",
        source="mbdsdr_ai/config.py:26 timeout=60",
    ),

    # ---------------------------------------------------------------- 内部键（不暴露）
    SettingItem(key="frequency_hz", group="", kind="float", label="", help="",
                default=98_000_000.0, source="desktop/settings.py DEFAULTS['frequency_hz']", exposed=False),
    SettingItem(key="gain_db", group="", kind="float", label="", help="",
                default=20.0, source="desktop/settings.py DEFAULTS['gain_db']", exposed=False),
    SettingItem(key="demod_mode", group="", kind="enum", label="", help="",
                default="FM",
                source="desktop/mode_registry.py mode_names(\"analog\") ∩ "
                       "mbdsdr_ai/core/controller.py:43 VALID_MODES"
                       "（下拉项见 desktop/control_panel.py:314 _PANEL_MODE_ORDER）",
                choices=tuple(_e(m, m) for m in _LEGAL_DEMOD_MODES),
                exposed=False),
    SettingItem(key="bandwidth_hz", group="", kind="float", label="", help="",
                default=0.0, source="desktop/settings.py DEFAULTS['bandwidth_hz']", exposed=False),
    SettingItem(key="sample_rate_hz", group="", kind="float", label="", help="",
                default=float(_DEFAULT_SAMPLE_RATE_HZ),
                source="desktop/constants.py: DEFAULT_SAMPLE_RATE_HZ"
                       "（派生自 mbdsdr_ai/sdr_backend.DEFAULT_SAMPLE_RATE_HZ，2.4 MS/s）",
                exposed=False),
    SettingItem(key="agc_enabled", group="", kind="bool", label="", help="",
                default=True, source="desktop/settings.py DEFAULTS['agc_enabled']", exposed=False),
    SettingItem(key="agc_speed", group="", kind="enum", label="", help="",
                default="medium",
                source="desktop/control_panel.py agc_speed_combo 与 "
                       "desktop/main_window.py _on_agc_speed_changed 共同认的"
                       "四档（off/fast/medium/slow）",
                choices=(_e("off", "off"), _e("fast", "fast"),
                         _e("medium", "medium"), _e("slow", "slow")),
                exposed=False),
    SettingItem(key="volume", group="", kind="int", label="", help="",
                default=48, minimum=0, maximum=100,
                source="desktop/settings.py DEFAULTS['volume']；0–100 人类量纲见 "
                       "desktop/settings.py volume_pct_to_hw / volume_hw_to_pct"
                       "（0–63 只是硬件寄存器量纲）",
                exposed=False),
    SettingItem(key="volume_scale_v2", group="", kind="bool", label="", help="",
                default=True, source="desktop/settings.py DEFAULTS['volume_scale_v2']", exposed=False),
    SettingItem(key="app_mode", group="", kind="enum", label="", help="",
                default="ide",
                source="desktop/main_window.py:2190 _restore_app_mode 只认 "
                       "ide/planetarium（写入点 :2117/:2153）",
                choices=(_e("ide", "ide"), _e("planetarium", "planetarium")),
                exposed=False),
    SettingItem(key="app_mode_default", group="", kind="enum", label="",
                help="", default="ide",
                source="desktop/main_window.py:_build_mode_shell 原先写死 "
                       "_app_mode = \"ide\"（默认值出处）；合法值只认 "
                       "ide/planetarium，坏值/读异常回落 ide，随后交给 "
                       "set_app_mode",
                choices=(_e("ide", "ide"), _e("planetarium", "planetarium")),
                exposed=False),
    SettingItem(key="settings_expanded_groups", group="", kind="text", label="",
                help="", default="",
                source="W51（D-10 裁定）：设置面板 6 个用途分组的展开态，"
                       "逗号分隔的分组标题；空/坏值/未知标题一律回落「只展开首组」"
                       "（desktop/settings_panel.py SettingsPanel._restore_expanded_state）",
                exposed=False),
    SettingItem(key="right_column_expanded_section", group="", kind="text",
                label="", help="", default="",
                source="区块 8（右栏手风琴）：右栏当前展开节的 id（稳定 id 取自 "
                       "desktop/right_column.py setTabData()）；空串 = 未设置，坏值/未知 id 由"
                       "消费方回落「只展开首节」，本键只负责持久化",
                exposed=False),
    # 服务开关（既有面板，保留）
    SettingItem(key="rc_enabled", group="服务与远程访问", kind="bool",
                label="启用远程控制（TCP）", default=False,
                help=("hamlib rigctld 风格；只监听 127.0.0.1，默认关闭。"
                      "联动：启用后才监听「远程控制端口」，改端口需重启该服务。"),
                source="desktop/settings.py DEFAULTS['rc_enabled']"),
    SettingItem(key="rc_port", group="服务与远程访问", kind="int",
                label="远程控制端口", default=7356, minimum=1, maximum=65535,
                step=1, help=("hamlib/rigctld 兼容端口；仅本机监听，改完需重启服务。"
                              "联动：仅当「启用远程控制（TCP）」开启时生效。"),
                apply_note="改完需重启远程控制服务（关掉再启用）才生效",
                source="mbdsdr_ai/remote_control.py:40 DEFAULT_RC_PORT=7356"),
    SettingItem(key="web_enabled", group="服务与远程访问", kind="bool",
                label="启用 Web 服务", default=False,
                help=("HTTP + WebSocket 频谱/音频流；只监听 127.0.0.1，默认关闭。"
                      "联动：启用后才监听「Web 服务端口」。"),
                source="desktop/settings.py DEFAULTS['web_enabled']"),
    SettingItem(key="web_port", group="服务与远程访问", kind="int",
                label="Web 服务端口", default=8080, minimum=1, maximum=65535,
                step=1, help=("浏览器访问 http://127.0.0.1:端口/ 的端口；仅本机监听。"
                              "联动：仅当「启用 Web 服务」开启时生效，改端口需重启该服务。"),
                apply_note="改完需重启 Web 服务（关掉再启用）才生效",
                source="git HEAD:desktop/settings_panel.py DEFAULT_WEB_PORT=8080"),
)

#: key -> item（单一事实源索引）
SCHEMA: Dict[str, SettingItem] = {it.key: it for it in ALL_ITEMS}

#: 面板里可见的项（按 GROUP_ORDER + 定义顺序）
EXPOSED_ITEMS: Tuple[SettingItem, ...] = tuple(it for it in ALL_ITEMS if it.exposed)

#: 设置面板不展示、但确实锁死的条目及原因（文档与 UI 提示共用）。
LOCKED: Tuple[Tuple[str, str], ...] = (
    ("星象仪图层（方位网格/赤道网格/罗盘/轨迹）",
     "星象仪底栏已有四个图层开关（rf_sky_view.py:8373-8387），"
     "设置里再开一套会出现两个不同步入口；持久化需坐标视图线在底栏直接写配置。"),
    ("Max/Min hold、dB 显示范围",
     "它们是测量态临时工具，不是长期偏好；重启清零是预期行为，持久化反而制造困惑。"),
    ("采样率 / 带宽 / 增益 / 解调模式 / 音量",
     "控制面板与设备面板已有即时控件并已持久化（main_window.py:3939-4226），"
     "重复暴露会产生两个入口；保持单一交互入口。"),
    ("AI 的 provider / 模型 / API Key / Base URL",
     "AI 助手面板已有配置对话框（ai_panel.py:355-415，写入 ~/.mbdsdr/config.json）；"
     "设置里重复暴露会与密钥输入框形成双入口。本面板只补未暴露的采样参数。"),
    ("星象仪 FOV / 时间倍率",
     "星象仪底栏已有倍率与重置摄像机按钮，且它们是会话态视图操作，非长期偏好。"),
)


# ---------------------------------------------------------------------------
# 默认值 / 校验
# ---------------------------------------------------------------------------
def defaults(storage: Optional[str] = None) -> Dict[str, Any]:
    """按 storage 返回 {key: default}（settings.py 的 DEFAULTS 由此派生）。"""
    out: Dict[str, Any] = {}
    for it in ALL_ITEMS:
        if storage is not None and it.storage != storage:
            continue
        out[it.key] = it.default
    return out


def items_for_group(group: str) -> Tuple[SettingItem, ...]:
    """该分组全部暴露项（含 gui_config / ai_config 存储后端）。"""
    return tuple(it for it in EXPOSED_ITEMS if it.group == group)


def validate_value(item: SettingItem, value: Any) -> Tuple[Any, Optional[str]]:
    """把外部输入归一为合法值；返回 (归一值, 说明)。

    - 数值越界 → 夹到范围并说明（不崩）；
    - 未知枚举 → 回默认并说明；
    - 类型完全不可解析 → 回默认并说明；
    - 合法值 → 说明为 None。
    """
    reason: Optional[str] = None
    if item.kind == "bool":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value), None
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True, None
            if low in ("0", "false", "no", "off"):
                return False, None
            return item.default, f"无法识别的布尔值 {value!r}，已回默认"
        # 列表/对象/null 不是布尔值：不能按 Python 真值静默转成 True/False。
        return item.default, (
            f"布尔字段收到 {type(value).__name__} 类型（{value!r}），已回默认")

    if item.kind in ("int", "float"):
        if value is None or (isinstance(value, str) and not value.strip()):
            return item.default, None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return item.default, f"无法解析为数字 {value!r}，已回默认"
        if item.minimum is not None and num < item.minimum:
            num = item.minimum
            reason = f"低于下限 {item.minimum:g}，已夹到下限"
        if item.maximum is not None and num > item.maximum:
            num = item.maximum
            reason = f"高于上限 {item.maximum:g}，已夹到上限"
        return (int(round(num)) if item.kind == "int" else float(num)), reason

    if item.kind == "enum":
        # 三步顺序（顺序不可颠倒）：归一 → 判合法 → 才回落。
        # 归一只改变写法、不改变值：先 strip，再对字符串档位做大小写不敏感
        # 比对，再对数字档位按数值比对（容忍 "2048" 这类 JSON 字符串）。
        # 归一命中必须留痕——用户要看见文件被改写过一次，不能静默采用另一写法。
        if value in item.choice_values:
            return value, None
        raw = value
        if isinstance(value, str):
            stripped = value.strip()
            for v in item.choice_values:
                if isinstance(v, str) and v.strip().upper() == stripped.upper():
                    return v, f"大小写/空白已归一：{raw!r} → {v!r}"
            try:
                num = float(stripped)
            except ValueError:
                num = None
            if num is not None:
                for v in item.choice_values:
                    if (isinstance(v, (int, float)) and not isinstance(v, bool)
                            and float(v) == num):
                        return v, f"数字档位已归一：{raw!r} → {v!r}"
        # 归一后仍不在可选值内才回落；说明里带原值与回落值，不许静默。
        return item.default, (
            f"值 {raw!r} 不在可选值 {item.choice_values} 内，"
            f"已回默认 {item.default!r}")

    # text：只接受标量；None 视为缺省。列表/对象是类型错误，必须留痕，
    # 不许 str({'a': 1}) 这种"看起来像文本"的静默转换。
    if value is None:
        return item.default, None
    if isinstance(value, (str, int, float, bool)):
        return str(value), None
    return item.default, (
        f"文本字段收到 {type(value).__name__} 类型（{value!r}），已回默认")


# ---------------------------------------------------------------------------
# 导入 / 导出（纯函数，IO 由调用方负责）
# ---------------------------------------------------------------------------
@dataclass
class ImportResult:
    accepted: Dict[str, Any] = field(default_factory=dict)
    unknown: List[str] = field(default_factory=list)
    rejected: List[Tuple[str, str]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: 文件里没有提到、因而**保持现值**的已知键（合并语义；不写盘）。
    absent: List[str] = field(default_factory=list)
    #: 逐项差异 (键, 旧值, 新值)；没有 current 基准时旧值为 None。
    changes: List[Tuple[str, Any, Any]] = field(default_factory=list)
    #: 会被清空成空的项 (键, 旧值)。
    clears: List[Tuple[str, Any]] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None

    def summary(self) -> str:
        """人话结果：修改 N 项 / 清空 N 项 / 保持 N 项 / 忽略 N 项 / 拒绝 N 项。"""
        parts = [f"修改 {len(self.changes)} 项",
                 f"清空 {len(self.clears)} 项",
                 f"保持 {len(self.absent)} 项",
                 f"忽略未知 {len(self.unknown)} 项"]
        if self.rejected:
            parts.append(f"拒绝 {len(self.rejected)} 项")
        return "，".join(parts)


def build_export(settings_values: Dict[str, Any],
                 extra: Optional[Dict[str, Dict[str, Any]]] = None,
                 exported_at: str = "") -> Dict[str, Any]:
    """构造可读导出 JSON（含版本号；密钥类字段永不写入）。

    settings_values 只接受 settings 后端；extra 可带 ``{"gui_config": {...},
    "ai_config": {...}}``。
    """
    payload: Dict[str, Any] = {
        "app": "MBDSDR",
        "schema_version": CONFIG_SCHEMA_VERSION,
        "exported_at": exported_at,
        "settings": {},
        "gui_config": {},
        "ai_config": {},
    }
    for key, value in settings_values.items():
        item = SCHEMA.get(key)
        if item is None or item.storage != "settings" or item.secret:
            continue
        payload["settings"][key] = value
    if extra:
        for section in ("gui_config", "ai_config"):
            for key, value in (extra.get(section) or {}).items():
                item = SCHEMA.get(key)
                if item is None or item.storage != section or item.secret:
                    continue
                payload[section][key] = value
    return payload


def _parse_version(raw: Any) -> Tuple[int, int]:
    """把 1 / "1" / "1.0" / "1.2" 解析成 (主版本, 次版本)；非法抛 ValueError。"""
    if isinstance(raw, bool):
        raise ValueError("布尔值不是版本号")
    if isinstance(raw, int):
        major, minor = raw, 0
    elif isinstance(raw, float) and raw.is_integer():
        major, minor = int(raw), 0
    else:
        text = str(raw).strip()
        if not text:
            raise ValueError("空版本号")
        parts = text.split(".")
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    if major < 0 or minor < 0:
        raise ValueError("版本号不能为负")
    return major, minor


_NORMALIZATION_PREFIXES = ("大小写/空白已归一", "数字档位已归一")


def _is_normalization(reason: str) -> bool:
    """写法归一（值语义不变）可以接受；其余说明一律视为非法值拒绝。"""
    return reason.startswith(_NORMALIZATION_PREFIXES)


def parse_import(payload: Any,
                 current: Optional[Dict[str, Any]] = None) -> ImportResult:
    """解析导入 JSON：同主版本**合并**，跨主版本拒绝。

    合并口径（缺键 ≠ 改回默认）：
      * 只接受文件里**实际出现**且合法的键；文件没提的键记入 ``absent``，
        保持现值，不写盘；
      * 非法值（越界/未知枚举/坏类型/null）进 ``rejected`` 与 ``warnings``，
        **不回落默认**、不写入；
      * 给了 ``current`` 时产出逐项 ``changes``（旧值 → 新值）与 ``clears``；
      * 未知键列进 ``unknown`` 并忽略；跨主版本拒绝并说明原因与下一步。
    """
    res = ImportResult()
    if not isinstance(payload, dict):
        res.error = "文件顶层不是 JSON 对象"
        return res
    if "schema_version" not in payload:
        res.error = "缺少 schema_version，无法确认版本兼容性"
        return res
    try:
        major, minor = _parse_version(payload["schema_version"])
    except (TypeError, ValueError):
        res.error = f"schema_version 不是合法版本号：{payload['schema_version']!r}"
        return res
    if major != CONFIG_SCHEMA_MAJOR:
        res.error = (
            f"配置版本 {major}.{minor} 的主版本与当前 {CONFIG_SCHEMA_MAJOR} 不同，"
            "已拒绝导入：跨主版本时字段语义/取值范围可能已重定义，"
            "按旧语义写入会把设置改坏。"
            f"怎么办：① 用当前版本重新导出一次作为新基线；"
            f"② 或手工把旧文件里想保留的少数项抄进新导出；"
            f"③ 或先用主版本 {major} 对应的程序版本导入。")
        return res
    if (major, minor) < (CONFIG_SCHEMA_MAJOR, CONFIG_SCHEMA_MINOR):
        res.warnings.append(
            f"导入文件版本 {major}.{minor} 较早（当前 "
            f"{CONFIG_SCHEMA_MAJOR}.{CONFIG_SCHEMA_MINOR}），按当前 schema 合并")
    elif (major, minor) > (CONFIG_SCHEMA_MAJOR, CONFIG_SCHEMA_MINOR):
        res.warnings.append(
            f"导入文件版本 {major}.{minor} 较新（当前 "
            f"{CONFIG_SCHEMA_MAJOR}.{CONFIG_SCHEMA_MINOR}），"
            "不认识的字段会列在“忽略”里")

    seen: set = set()
    for section in ("settings", "gui_config", "ai_config"):
        seg = payload.get(section, {})
        if seg is None:
            continue
        if not isinstance(seg, dict):
            res.error = f"{section} 段不是对象"
            return res
        for key, value in seg.items():
            seen.add(key)
            item = SCHEMA.get(key)
            if item is None:
                res.unknown.append(f"{section}.{key}")
                continue
            if item.storage != section:
                res.rejected.append(
                    (key, f"属于 {item.storage} 存储，不应出现在 {section} 段"))
                continue
            if value is None and item.default is not None:
                res.rejected.append(
                    (key, "空值（null）不是该字段的合法值，未导入"))
                res.warnings.append(f"{key}: 空值不是合法值（已拒绝，未写入）")
                continue
            norm, reason = validate_value(item, value)
            if reason and not _is_normalization(reason):
                res.rejected.append((key, reason))
                res.warnings.append(f"{key}: {reason}（已拒绝，未写入）")
                continue
            res.accepted[key] = norm
            if reason:
                res.warnings.append(f"{key}: {reason}")

    # 合并语义：文件没提到的键保持现值，只记录、不写盘。
    res.absent = [it.key for it in ALL_ITEMS
                  if not it.secret and it.key not in seen]
    for key, new in res.accepted.items():
        old = None if current is None else current.get(key)
        if new is None:
            if current is None or old is not None:
                res.clears.append((key, old))
            continue
        if current is not None and old == new:
            continue
        res.changes.append((key, old, new))
    return res
