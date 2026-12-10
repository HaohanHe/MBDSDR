# SPDX-License-Identifier: MIT
"""
截图基线受控更新
================

基线不允许"无脑覆盖"：
  * 必须带 ``reason``（人工确认的原因）；
  * 默认只允许颜色漂移：尺寸/宽高比（以及显式传入的刻度标签几何）
    变化即使带 reason 也拒绝；
  * 确属本次设计变更时，必须同时给出
    ``accept_geometry_change=True`` + 点名已声明设计变更的 reason，
    并打印几何 diff（尺寸/宽高比/变化行带/标签位置与尺寸）；
  * 每次更新都输出差异摘要：尺寸变化、粗/细色块漂移、变化像素占比。

供 ``tests/test_ui_layout_locks.py``（更新分支）与
``tests/test_baseline_update_guard.py`` 复用。
"""

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage

_SIG_COLS, _SIG_ROWS = 32, 24

# 已声明的设计变更清单：--accept-geometry-change 的 reason 必须点名其中之一。
# 新增项时同步在提交说明里点名（否则更新后的提交无法追溯几何变化来源）。
DESIGN_CHANGES = {
    "right-column-single-scroll-sdrpp":
        "用户 2026-11-10 对着 SDR++ 截图口述：「它这个侧边栏是改成了一个竖列"
        "长的一个可以滑动的，你给它改成一个又一个分的界面就他妈反人类」"
        "「他这顶上有没有你那些烦人的数值？当然不会有」「他在右边拿有三个"
        "滑杆：一个是广度（起始/截止频率），一个管波峰高度，第三个跟我类似」。"
        "落地：①右栏由 19 个页签改为单根可滚动长列（RightColumn，分组标题"
        "可折叠，前两节默认展开）；②频谱顶栏撤掉 SNR/跨度/RBW/瀑布秒数四个"
        "实时读数（悬停才出数）；③谱面右侧由两根竖杆改为三根（缩放/最大/"
        "最小），标签只写名字不写数值；④缩放改为显示跨度、不再写硬件采样率。"
        "⑤窗函数/FFT 点数也收进「更多」菜单：它们常驻时把频谱面板最小宽顶到"
        "364，而 1000 宽窗口的左栏只有约 340（频谱右侧被裁）；无设备提示条"
        "改水平策略 Ignored，其不换行文本的 minimumSizeHint 曾达 426，把整页"
        "最小宽顶到 426。「频谱」页实测最小宽 426→253。"
        "⑥控制面板下拉框统一「按最少字符数 + 水平 Ignored」，条目文本不再"
        "决定面板最小宽（334→268），右栏 310 视口不再硬裁右侧按钮；"
        "右栏默认只展开第一节（状态 4 列网格最小 368，展开时给横向滚动条）。"
        "几何变化：控制面板不再套内层 QScrollArea（少一条滚动条），"
        "freq_readout 270→304→246（下拉框不再撑宽后回落到真实列宽）；"
        "频谱面板归一化高随中栏宽度变化。",
    "three-column-right-320-sattrack":
        "用户 2026-11-10 口述：「默认布局直接冲上，显示不全」「卫星追踪，你"
        "应该往右边放」「有的东西没展示全」。三栏默认比例改 470/330/320"
        "（stretch 2:1:0，左栏 ≥ 中栏），右栏最小宽上限 380→320（更窄时出"
        "横向滚动条而不是把页签裁成一条边），窗口最小尺寸 860×680（内容真"
        "需要的高度），卫星跟踪页签从左栏移到右栏（紧跟 AI 智能体）。"
        "几何变化：左栏变宽 ⇒ 频谱面板按 320 宽归一化后更高；中栏 ADS-B "
        "面板归一化宽 300→320、高相应变短；频率读数因默认频点回到 98.5MHz "
        "（settings 0Hz 回退修复）宽度 278→270。",
    "default-theme-light-to-dark":
        "出厂默认主题 default（浅色米白）→ dark_car（深色）。星象仪天空与"
        "频谱画布物理上必须是深底，外壳用浅色时同一屏并存两套明度体系"
        "（截图里米白卡片直接贴着深蓝夜空）；深色主题对比度全项达标，"
        "浅色当时有 3 项不达标；同类工具（Stellarium/SDR++/SDR#/GQRX）"
        "默认都是深色外壳。浅色主题完整保留、菜单可切。"
        "几何不变、整图像素色值全变。",
    "spectrum-axis-nice-steps":
        "频谱频轴/dB 轴刻度改 1/2/5×10ⁿ 阶梯 + 按量程自动单位（MHz 右端单标）",
    "narrow-bottom-dock-74-to-48":
        "窄屏收高：底坞定高 74→48（Δ26）。窗口高度不变时三栏 splitter 得到 "
        "+26px；ADS-B 面板宽恒 300（归一化不缩放）故四尺寸均匀 +26；"
        "频谱面板归一化高 = 320×H/W，Δ = 320×26/W（W=390/670/990/1310，"
        "实测 +21/+12/+9/+6）",
    "focus-mode-hide-main-toolbar":
        "页面极简（用户 2026-11-07 口述）：主工具栏（主题/语言/布局/保存/"
        "删除/+VFO/静音/录音/回放等工程配置）默认收进「详细」抽屉，"
        "连同顶栏/底坞重复读数一起从明面撤下，配置归「设置」。"
        "窗口高度不变时三栏 splitter 得到 +39px（主工具栏实测高度），"
        "ADS-B 面板宽恒 300 故四尺寸均匀 +39；频谱归一化高按 "
        "Δ=320×39/W（W=390/670/990/1310 ⇒ +32/+19/+12/+9）",
    "groupbox-title-band-20px":
        "分组框标题带 margin-top 16→20px：16px 时标题字脚正好压在卡片顶边"
        "（2026-11-11 实拍字脚贴线、卡片左上圆角被标题盖住），20px 留 4px "
        "呼吸位。标题字 11pt/600 行高 20px，标题带高即 margin-top 本身，"
        "故 16px 必然重叠 4px。几何变化：每张含分组框的面板高度 +4px"
        "（spectrum 320x357→320x361，adsb_empty 同 +4），宽度不变。",
}

# 已登记「旧基线记录缺陷态」的修正清单：同样是几何变化，但这不是设计变更，
# 而是把"缺陷时期拍下的错误基线"按控件真实布局纠正。reason 必须点名 token；
# 与设计变更分开登记，避免以后拿缺陷修正当设计变更的挡箭牌。
DEFECT_BASELINE_FIXES = {
    "freq-readout-bookmark-blowout":
        "旧 freq_readout 基线记录的是书签长名撑爆右栏的缺陷态："
        "FreqDisplay 被内容最小宽撑到 ~960px，归一化后成 320x20；"
        "右栏 300px 契约下的真实布局是 278x60（高 60 是控件 setMinimumHeight）",
    "ui-baseline-userdata-isolation":
        "旧基线绑定跑它的人：书签药丸来自开发者 ~/.mbdsdr/bookmarks.json"
        "（干净账号 worst=141>100 必红）、主题取自开发者 DesktopSettings"
        "（figma 与出厂 default 整图色值不同）、窗口状态取自 QSettings/"
        "layouts.json；且 QComboBox 首次 show 的 sizeHint 让同进程第 1 个"
        "窗口与后续窗口交替停在 270px/325px 两种稳态。夹具改为隔离用户目录"
        "（expanduser/APPDATA/layout_store/QSettings）+ 出厂默认主题 + "
        "拍前全量重抛光后按真实布局重建",
}

# 基线期望值的 provenance：每个被点名放行的 token 都必须能回答
# 「谁授权 / 依据什么算式 / 对应哪个源码提交 / 何时更新 / 当时实测多少」。
# 缺任一字段即拒绝更新——期望值不许是「人写的」，必须能回溯到提交与算式。
# 存量项（2026-11-06 补录）无法凭空补造历史，如实写「未留存」而不是编数字。
_PROVENANCE_FIELDS = ("authorized_by", "formula", "source_commit",
                      "updated_at", "measured")

BASELINE_PROVENANCE = {
    "right-column-single-scroll-sdrpp": {
        "authorized_by": "用户 2026-11-10 口述（原话）：「你看这它的这个侧边栏"
                         "它是改成了一个竖列长的一个那个可以滑动的结果，你给它"
                         "改成一个又一个那个分的界面你就他妈的……反人类」"
                         "「他这顶上有没有你那些烦人的数值？当然不会有，因为"
                         "没有人类会拿数值当表格」「他在右边拿有三个那个滑杆」",
        "formula": "右栏=RightColumn(QScrollArea, widgetResizable)，节宽="
                   "栏宽−16px 滚动条；freq_readout 实测=控制面板最小宽−22"
                   "（334→268 后为 246）+ 高度由控件 setMinimumHeight(60) 定；"
                   "频谱归一化高=round(320×H/W)，中栏宽随右栏最小宽变化",
        "source_commit": "工作区未提交（2026-11-10 右栏/频谱改版轮）",
        "updated_at": "2026-11-10",
        "measured": "1000x600 档窗口被最小高 680 夹成 1000x680；freq_readout "
                    "304x60→246x60（控制面板最小宽 334→268，频率显示回落到"
                    "真实列宽）；「频谱」页最小宽 426→253；spectrum/adsb_empty "
                    "按新中栏宽重新实测。此前基线在 HEAD 已因上一轮几何变更失效"
                    "（14 条红），本轮一并按真实布局重定标",
    },
    "three-column-right-320-sattrack": {
        "authorized_by": "用户 2026-11-10 口述（原话）：「默认布局直接冲上，"
                         "显示不全」「卫星追踪，你应该往右边放」「有的东西"
                         "没展示全」「状态不应该只有收听和不收听，还应该增加"
                         "停止解调，总共三档」",
        "formula": "三栏 setSizes([470,330,320]) + stretch(2,1,0)；右栏 "
                   "minimumWidth=min(page.minimumSizeHint()+24, 320)；窗口 "
                   "minimumSize=(max(860, min(1000, 0.94W)), max(560, "
                   "min(680, 0.94H)))。频谱/ADS-B 基线按 320 宽归一化，"
                   "故左栏变宽后频谱归一化高变化，ADS-B 归一化宽 300→320",
        "source_commit": "工作区未提交（2026-11-10 用户当场修复轮）",
        "updated_at": "2026-11-10",
        "measured": "1000x600 档窗口被最小高 680 夹成 1000x680，新建 3 张；"
                    "1280x720：spectrum 320x275、adsb_empty 320x465、"
                    "freq_readout 270x60；1600x900：320x283 / 320x458 / "
                    "270x60；1920x1080：320x288 / 320x453 / 270x60",
    },
    "default-theme-light-to-dark": {
        "authorized_by": "用户 2026-11-09 口述：「UI 啥的，你这个东西还是神奇，"
                         "就是设计语言呐这些的问题」；按三条可复核事实裁定："
                         "①星象仪天空/频谱画布物理上必须深底，外壳浅色必然"
                         "并存两套明度体系；②深色主题对比度全项达标、浅色当时"
                         "3 项不达标（强调 2.79/成功 2.46/选中态白字 3.09）；"
                         "③Stellarium/SDR++/SDR#/GQRX 默认均深色外壳",
        "formula": "默认主题由 \"default\" 改为 \"dark_car\"。dark_car 走 "
                   "tokens.to_stylesheet('dark')，其字号/内边距按 CarWith "
                   "设计稿（正文 20px、标题 24/32、按钮 8px 圆角）而非 "
                   "default 手写 QSS 的 10pt/11pt，故除配色外还有字体度量差。"
                   "本轮已先修根因再定标：_control_coverage_qss 补齐 QMenuBar"
                   "（菜单栏 31→33px 曾让中央区少 2px）与 QGroupBox"
                   "（dark_car/figma 原本没有这条规则，分组框吃 Qt 默认 3D 边，"
                   "把 adsb 面板撑高 9px）；补齐后 adsb 回归到 +2。"
                   "残余 = 字体度量：FreqDisplay 的 sizeHint 宽 270→278（+8，"
                   "高 60 不变）；三栏 splitter 可用高度 +2 ⇒ adsb（宽恒 300）"
                   "四档均匀 +2，频谱归一化高 =round(320×H/W) 逐档实测 "
                   "+3/+2/+2/+1",
        "source_commit": "cabba5cc（perf(ui): 冷启 6.36s→2.80s + 设计语言三处真修）",
        "updated_at": "2026-11-09",
        "measured": "四档尺寸（1000x600/1280x720/1600x900/1920x1080）× 三面板"
                    "共 12 张实测重定标："
                    "adsb_empty 300x449→451 / 569→571 / 749→751 / 929→931（+2）；"
                    "spectrum 320x293→296 / 228→230 / 212→214 / 204→205"
                    "（+3/+2/+2/+1）；"
                    "freq_readout 270x60→278x60（仅宽 +8）。"
                    "整图色值由浅色系切到深色系（bg #F5F3EF→#000000、"
                    "card #FFFFFF→#2b2c2f、text #4F6B79→#ffffff）。"
                    "重定标后 12 条转绿，其余 62 条布局锁不受影响",
    },
    "narrow-bottom-dock-74-to-48": {
        "authorized_by": "用户跨会话裁定：2026-11-05 零折叠优先 + 底坞 74→48；"
                         "2026-11-06 批准按算式重定标",
        "formula": "splitter_h = central_h − topBar(56) − dock(48)，"
                   "dock 74→48 ⇒ Δsplitter=+26；ADS-B 面板宽恒 300（归一化"
                   "不缩放）⇒ Δ=+26；频谱归一化高=round(320×H/W)，"
                   "Δ=320×26/W（W=390/670/990/1310 ⇒ +21/+12/+9/+6）；"
                   "FFT 曲线占纵向分屏 3/5 ⇒ 刻度标签 Δy=26×3/5=15.6→16",
        "source_commit": "代码 9d5fb92e（底坞 74→48）；基线 0d8e4fe8",
        "updated_at": "2026-11-06",
        "measured": "spectrum 320x240→261 / 197→209 / 191→200 / 189→195；"
                    "adsb_empty 384→410 / 504→530 / 684→710 / 864→890",
    },
    "focus-mode-hide-main-toolbar": {
        "authorized_by": "用户 2026-11-07 口述：「核心目标是让页面变成极简风，"
                         "不是整个软件极简」「把烦人的配置项移到设置里」"
                         "「用户只想看到频谱、看到天空」",
        "formula": "splitter_h = central_h − topBar − dock − mainToolBar(39)；"
                   "focus_mode 默认 true 收起 mainToolBar ⇒ Δsplitter=+39；"
                   "adsb_empty 宽恒 300（归一化不缩放）四尺寸均匀 +39；"
                   "频谱归一化高 = round(320×H/W)，Δ=320×39/W"
                   "（W=390/670/990/1310 ⇒ +32/+19/+12/+9）",
        "source_commit": "代码 b81ee50b（feat(ui): 页面极简 + 呼号归设置 + 自由窗口）",
        "updated_at": "2026-11-08",
        "measured": "1000×600/1280×720/1600×900/1920×1080 四档实测："
                    "spectrum 320x261→293 / 209→228 / 200→212 / 195→204；"
                    "adsb_empty 300x410→449 / 530→569 / 710→749 / "
                    "890→929；freq_readout 270x60 四档不变",
    },
    "spectrum-axis-nice-steps": {
        "authorized_by": "未留存原文（存量项，2026-11-06 补录）",
        "formula": "未留存（存量项）；源码改动见 source_commit",
        "source_commit": "d602eabb",
        "updated_at": "未留存（存量项）",
        "measured": "未留存（存量项）",
    },
    "freq-readout-bookmark-blowout": {
        "authorized_by": "未留存原文（存量项，2026-11-06 补录）",
        "formula": "未留存（存量项）；缺陷态与真值 278x60 见 token 描述",
        "source_commit": "eefa0817",
        "updated_at": "未留存（存量项）",
        "measured": "320x20（缺陷态）→ 278x60（真实布局）",
    },
    "ui-baseline-userdata-isolation": {
        "authorized_by": "未留存原文（存量项，2026-11-06 补录）",
        "formula": "未留存（存量项）；隔离口径见 token 描述",
        "source_commit": "b88c8456",
        "updated_at": "未留存（存量项）",
        "measured": "未留存（存量项）",
    },
    "groupbox-title-band-20px": {
        "authorized_by": "用户 2026-11-11 指令：「继续大量学习…一直去推进」；"
                         "判据是同轮截图对照，不是口味：margin 16 时标题字脚"
                         "压在卡片顶边、左上圆角被标题盖住；20 时字脚距边框 4px",
        "formula": "themes.py::_control_coverage_qss 的 QGroupBox "
                   "margin-top 16px→20px。标题带高 = margin-top；标题字 "
                   "11pt/600 行高 20px，故 16px 时字脚与边框重叠 4px。"
                   "Δh = +4 / 每个分组框，宽度与宽高比不变",
        "source_commit": "工作区未提交（2026-11-11 右栏视觉整改轮）",
        "updated_at": "2026-11-11",
        "measured": "spectrum 320x357→320x361（Δh=+4，Δw=0，宽高比 "
                    "0.8964→0.8864 在 ±0.0106 容差内）；adsb_empty 同 +4"
                    "（面板内 1 个分组框）",
    },
}


def provenance_missing(token: str) -> list[str]:
    """返回 token 缺失的 provenance 字段名；无登记则返回全部字段。"""
    prov = BASELINE_PROVENANCE.get(token) or {}
    return [k for k in _PROVENANCE_FIELDS
            if not str(prov.get(k) or "").strip()]


class BaselineUpdateRefused(RuntimeError):
    """基线更新被拒绝（缺原因 / 几何漂移 / 未声明设计变更）。"""


def matching_design_change(reason: str) -> str | None:
    """返回 reason 命中的已声明设计变更 token；未命中返回 None。"""
    text = (reason or "").strip().lower()
    if not text:
        return None
    for token in DESIGN_CHANGES:
        if token.lower() in text:
            return token
    return None


def matching_defect_baseline(reason: str) -> str | None:
    """返回 reason 命中的已登记缺陷基线修正 token；未命中返回 None。"""
    text = (reason or "").strip().lower()
    if not text:
        return None
    for token in DEFECT_BASELINE_FIXES:
        if token.lower() in text:
            return token
    return None


def signature(img: QImage, cols: int = _SIG_COLS, rows: int = _SIG_ROWS):
    """把图缩到 cols×rows 后取每格 RGB（与布局锁同一套色块签名）。"""
    small = img.scaled(cols, rows, Qt.IgnoreAspectRatio,
                       Qt.SmoothTransformation)
    cells = []
    for y in range(small.height()):
        for x in range(small.width()):
            c = QColor(small.pixel(x, y))
            cells.append((c.red(), c.green(), c.blue()))
    return cells


def diff_stats(cur, old):
    """逐格最大通道差 / 平均通道差。"""
    diffs = [max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))
             for a, b in zip(cur, old)]
    return max(diffs), sum(diffs) / len(diffs)


def _changed_regions(cur: QImage, old: QImage, threshold: int = 8):
    """尺寸不一致时把旧图缩到新图尺寸再统计；返回
    (变化像素占比, bbox, 变化行带)。行带用于定位刻度/标签带。"""
    if (cur.width(), cur.height()) == (old.width(), old.height()):
        ref = old
    else:
        ref = old.scaled(cur.width(), cur.height(), Qt.IgnoreAspectRatio,
                         Qt.SmoothTransformation)
    total = cur.width() * cur.height()
    changed = 0
    x0, y0, x1, y1 = cur.width(), cur.height(), -1, -1
    hit_rows = []
    for y in range(cur.height()):
        row_hit = False
        for x in range(cur.width()):
            a = QColor(cur.pixel(x, y))
            b = QColor(ref.pixel(x, y))
            if max(abs(a.red() - b.red()), abs(a.green() - b.green()),
                   abs(a.blue() - b.blue())) > threshold:
                changed += 1
                row_hit = True
                x0, y0 = min(x0, x), min(y0, y)
                x1, y1 = max(x1, x), max(y1, y)
        if row_hit:
            hit_rows.append(y)
    bands = []
    for y in hit_rows:
        if bands and y - bands[-1][1] <= 1:
            bands[-1][1] = y
        else:
            bands.append([y, y])
    ratio = changed / total if total else 0.0
    bbox = (x0, y0, x1, y1) if changed else None
    return ratio, bbox, [tuple(b) for b in bands]


def geometry_diff(old: QImage, new: QImage) -> dict:
    """打印/返回几何差异：尺寸、宽高比、变化像素、变化行带、bbox。"""
    ratio, bbox, bands = _changed_regions(new, old)
    ow, oh = old.width(), old.height()
    nw, nh = new.width(), new.height()
    oa = ow / oh if oh else 0.0
    na = nw / nh if nh else 0.0
    bbox_txt = ("无" if bbox is None
                else f"({bbox[0]},{bbox[1]})-({bbox[2]},{bbox[3]})")
    band_txt = ("无" if not bands else
                "、".join(f"y{a}-{b}" for a, b in bands))
    text = (f"size {ow}x{oh}→{nw}x{nh}（Δ{nh - oh:+d}h,{nw - ow:+d}w）；"
            f"宽高比 {oa:.4f}→{na:.4f}（Δ{na - oa:+.4f}）；"
            f"变化像素 {ratio * 100:.2f}%；bbox={bbox_txt}；"
            f"变化行带 {len(bands)} 段：{band_txt}")
    return {
        "size": (ow, oh, nw, nh),
        "aspect": (oa, na),
        "pixel_ratio": ratio,
        "bbox": bbox,
        "bands": bands,
        "text": text,
    }


def _label_item(item):
    """标签项统一成 (group, text, x0, x1, y0, y1)；dict 与序列都支持。"""
    if isinstance(item, dict):
        vals = (item.get("group", ""), item["text"],
                item["x0"], item["x1"], item["y0"], item["y1"])
    else:
        vals = ("",) + tuple(item)
    return ((str(vals[0]), str(vals[1]))
            + tuple(round(float(v), 1) for v in vals[2:]))


def _grouped(labels):
    groups = {}
    for item in labels or []:
        key = _label_item(item)
        groups.setdefault(key[0], []).append(key)
    return groups


def label_diff(old_labels, new_labels, tol: float = 1.0) -> dict:
    """刻度/标签几何 diff：数量、增删、按序位置变化、尺寸变化。

    ``labels`` 每项为 ``{"group", "text", "x0", "x1", "y0", "y1"}``
    （逻辑像素）。频轴与 dB 轴分组比较，避免两条轴互相错配；
    文本集合用多重集比较，按序配对给"位置变化几处/最大位移"。
    """
    old_g = _grouped(old_labels)
    new_g = _grouped(new_labels)
    old = [x for g in sorted(old_g) for x in old_g[g]]
    new = [x for g in sorted(new_g) for x in new_g[g]]
    old_ms, new_ms = {}, {}
    for it in old:
        k = (it[0], it[1])
        old_ms[k] = old_ms.get(k, 0) + 1
    for it in new:
        k = (it[0], it[1])
        new_ms[k] = new_ms.get(k, 0) + 1
    removed = sorted(t for (g, t), n in old_ms.items()
                     for _ in range(n - new_ms.get((g, t), 0)))
    added = sorted(t for (g, t), n in new_ms.items()
                   for _ in range(n - old_ms.get((g, t), 0)))
    moves, resized, per_group = [], [], []
    for g in sorted(set(old_g) | set(new_g)):
        # 按几何位置（先 y 后 x）配对，避免绘制顺序变化被误报成位移。
        o_items = sorted(old_g.get(g, []), key=lambda it: (it[4], it[2]))
        n_items = sorted(new_g.get(g, []), key=lambda it: (it[4], it[2]))
        g_moves = 0
        for i in range(min(len(o_items), len(n_items))):
            o, n = o_items[i], n_items[i]
            ocx, ncx = (o[2] + o[3]) / 2, (n[2] + n[3]) / 2
            ocy, ncy = (o[4] + o[5]) / 2, (n[4] + n[5]) / 2
            dx, dy = ncx - ocx, ncy - ocy
            if max(abs(dx), abs(dy)) > tol:
                g_moves += 1
                moves.append((f"{g}#{i}", o[1], n[1], round(dx, 1),
                              round(dy, 1)))
            dw = (n[3] - n[2]) - (o[3] - o[2])
            dh = (n[5] - n[4]) - (o[5] - o[4])
            if max(abs(dw), abs(dh)) > tol:
                resized.append((f"{g}#{i}", o[1], n[1], round(dw, 1),
                                round(dh, 1)))
        per_group.append(f"{g or '标签'} {len(o_items)}→{len(n_items)}，"
                         f"位置变化 {g_moves} 处")
    max_dx = max((abs(m[3]) for m in moves), default=0.0)
    max_dy = max((abs(m[4]) for m in moves), default=0.0)
    text = (f"{'；'.join(per_group)}；移除 {len(removed)} {removed}；"
            f"新增 {len(added)} {added}；位置变化合计 {len(moves)} 处"
            f"（最大 Δx={max_dx:.1f}px/Δy={max_dy:.1f}px）；"
            f"尺寸变化 {len(resized)} 处")
    return {
        "count": (len(old), len(new)),
        "removed": removed,
        "added": added,
        "moves": moves,
        "resized": resized,
        "text": text,
    }


def _labels_path(path: str) -> str:
    """刻度标签几何 sidecar：与 PNG 同名放在同目录。"""
    return os.path.splitext(path)[0] + ".labels.json"


def load_labels(path: str):
    """读取基线旁的刻度标签几何 sidecar；缺失返回 None。"""
    lp = _labels_path(path)
    if not os.path.exists(lp):
        return None
    try:
        with open(lp, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("labels")
    except (OSError, ValueError, AttributeError):
        return None


def load_meta(path: str) -> dict:
    """读取基线生成环境（DPR/字体/屏幕/Qt 版本）；旧基线没有则返回空 dict。"""
    lp = _labels_path(path)
    if not os.path.exists(lp):
        return {}
    try:
        with open(lp, "r", encoding="utf-8") as f:
            data = json.load(f)
        meta = data.get("meta")
        return dict(meta) if isinstance(meta, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


#: meta 里参与「生成环境一致性」比较的键与中文名。
_ENV_META_LABELS = (
    ("dpr", "DPR"),
    ("font", "字体"),
    ("font_pt", "字号"),
    ("screen", "屏幕可用"),
    ("qt", "Qt"),
)


def env_diff_text(old_meta, current) -> str:
    """一句话说明基线生成环境与当前环境的差异（供失败信息直接附带）。

    截图基线的几何判据只认像素与比例；同一份代码在不同字体/DPI 下会得到
    不同高度（实测 2026-12-11：基线引入提交在本机复跑也差 14px）。没有这行
    提示时，人会把环境差异当布局回归去改产品代码。旧基线没有 meta 时要如实
    说明「无法区分」，不能默认一致。
    """
    old_meta = old_meta or {}
    current = current or {}
    if not old_meta:
        return ("基线未记录生成环境（旧基线没有 meta）——无法区分「环境差异」"
                "与「真实布局漂移」；下次受控重拍会写入 DPR/字体/屏幕/Qt 版本")
    if not current:
        return "当前环境未提供快照——无法比较生成环境，先别改产品代码"
    missing = [label for key, label in _ENV_META_LABELS
               if old_meta.get(key) is None or current.get(key) is None]
    if missing:
        return ("生成环境快照不完整（缺 " + "、".join(missing)
                + "）——无法区分环境差异与真实漂移")
    diffs = []
    for key, label in _ENV_META_LABELS:
        a, b = old_meta.get(key), current.get(key)
        if a is None or b is None:
            continue
        if a != b:
            diffs.append(f"{label}: 基线 {a} → 当前 {b}")
    if not diffs:
        return "生成环境一致（DPR/字体/屏幕/Qt 版本相同），漂移应按真实布局变化排查"
    return ("生成环境不一致（先排除环境再改产品代码）：" + "；".join(diffs))


def save_labels(path: str, labels, meta=None) -> str:
    """写入刻度标签 sidecar；``meta`` 为生成环境快照（可缺省，旧调用不受影响）。"""
    lp = _labels_path(path)
    payload = {"labels": list(labels)}
    if meta:
        payload["meta"] = dict(meta)
    with open(lp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return lp


#: 归一化截图的几何量化误差上界（像素）。推导见 geometry_tolerance()。
GEOMETRY_PX_TOL = 2.0


def geometry_tolerance(width: int, height: int) -> tuple:
    """由量化误差上界推出的 ``(像素容差, 比例容差)``，不是拍的常量。

    像素容差 2px 的推导（为什么是 2 而不是 3）：

      * ``grab()`` 把逻辑尺寸落到整数像素，每边误差 ≤0.5 raw px；
        除以 DPR（125%/150%/200%）后仍 ≤0.5 逻辑 px；
      * ``_normalize()`` 的 ``round(tw)`` / ``round(th)`` 再引入
        ≤0.5 逻辑 px；高度先算 ``th = tw * lh / lw``，其中 ``tw/lw ≤ 1``
        不会放大第一步的误差（放大系数 ≤1）；
      → 单张图归一化误差 ≤1.0 px；被测图与基线各一张，最坏 **2.0 px**。
      3px 已无法由取整解释，只可能来自 ≥1px 的真实布局变化，所以不放宽。

    比例容差用同一 2px 预算的最坏组合（宽、高各偏满、方向相反）::

        Δ(w/h) ≤ px/h + w * px/h² = px * (1/h + w/h²)

    旧实现的固定 1% 会误杀纯取整误差：320×240 的图高差 2px 就有
    Δ(w/h)=0.011 > 1%，把「尺子精度」记成了「产品漂移」。
    """
    if height <= 0:
        return GEOMETRY_PX_TOL, 0.0
    ratio = GEOMETRY_PX_TOL * (1.0 / height + width / float(height) ** 2)
    return GEOMETRY_PX_TOL, ratio


def geometry_within_tolerance(new_w: int, new_h: int,
                              old_w: int, old_h: int,
                              px_tol: float = GEOMETRY_PX_TOL) -> bool:
    """绝对像素 + 比例双条件：两条都满足才算同一几何。"""
    if (new_w, new_h) == (old_w, old_h):
        return True
    if old_h <= 0 or new_h <= 0 or old_w <= 0 or new_w <= 0:
        return False
    px, ratio = geometry_tolerance(old_w, old_h)
    px = max(px, float(px_tol))
    if abs(new_w - old_w) > px or abs(new_h - old_h) > px:
        return False
    return abs(new_w / new_h - old_w / old_h) <= ratio


def _geometry_changed(old: QImage, new: QImage,
                      max_height_delta: int) -> bool:
    return not geometry_within_tolerance(
        new.width(), new.height(), old.width(), old.height(),
        px_tol=max_height_delta)


def summarize(old: QImage, new: QImage, allow_geometry: bool = False) -> dict:
    """一次更新的可复核摘要（尺寸 / 两档色块 / 像素占比）。"""
    if (old.width(), old.height()) != (new.width(), new.height()):
        if not allow_geometry:
            raise BaselineUpdateRefused(
                f"尺寸不一致：旧 {old.width()}x{old.height()} "
                f"新 {new.width()}x{new.height()}")
        ref = old.scaled(new.width(), new.height(), Qt.IgnoreAspectRatio,
                         Qt.SmoothTransformation)
    else:
        ref = old
    coarse = diff_stats(signature(new, 8, 6), signature(ref, 8, 6))
    fine = diff_stats(signature(new), signature(ref))
    ratio, bbox, bands = _changed_regions(new, old)
    return {
        "size": (old.width(), old.height(), new.width(), new.height()),
        "coarse": coarse,
        "fine": fine,
        "pixel_ratio": ratio,
        "bbox": bbox,
        "bands": bands,
        "text": (f"size {old.width()}x{old.height()}→{new.width()}x{new.height()}；"
                 f"8×6 worst={coarse[0]}/mean={coarse[1]:.1f}；"
                 f"32×24 worst={fine[0]}/mean={fine[1]:.1f}；"
                 f"变化像素 {ratio * 100:.1f}%"),
    }


def guarded_update(path: str, image: QImage, reason: str,
                   max_height_delta: int = 2, allow_create: bool = True,
                   accept_geometry_change: bool = False,
                   label_geometry=None, env_meta=None) -> dict:
    """受控写入基线；返回差异摘要（调用方负责打印与复核）。

    默认判定与布局锁一致：几何同时满足「宽高各 ±2px（量化误差上界，
    推导见 :func:`geometry_tolerance`）」与「比例在由同一 2px 预算推出的
    容差内」，且显式传入的刻度标签几何必须一致。几何不符时抛
    BaselineUpdateRefused——**即使带 reason 也不放行**。

    确属本次设计变更时走第二通道：``accept_geometry_change=True`` 且
    reason 必须点名 ``DESIGN_CHANGES`` 里的声明 token；此时打印几何 diff
    （尺寸/宽高比/变化行带 + 标签位置/尺寸变化）并写入摘要。
    """
    if not reason or not reason.strip():
        raise BaselineUpdateRefused(
            "基线更新必须提供 --reason \"<原因>\"（人工确认后才允许覆盖）")
    if image.isNull():
        raise BaselineUpdateRefused("新截图为空")

    old = QImage(path) if os.path.exists(path) else None
    if old is not None and not old.isNull():
        old_labels = load_labels(path)
        geom_changed = _geometry_changed(old, image, max_height_delta)
        labels_changed = False
        labels_diff = None
        if label_geometry is not None and old_labels is not None:
            labels_diff = label_diff(old_labels, label_geometry)
            labels_changed = bool(labels_diff["removed"] or
                                  labels_diff["added"] or
                                  labels_diff["moves"] or
                                  labels_diff["resized"])

        if geom_changed or labels_changed:
            what = "几何漂移" if geom_changed else "刻度标签几何变化"
            if not accept_geometry_change:
                raise BaselineUpdateRefused(
                    f"{what}，拒绝更新：旧 {old.width()}x{old.height()} "
                    f"新 {image.width()}x{image.height()}；"
                    f"确属本次设计变更须加 --accept-geometry-change 且 "
                    f"reason 点名已声明变更（{', '.join(DESIGN_CHANGES)}）；"
                    f"旧基线记录缺陷态则点名已登记修正"
                    f"（{', '.join(DEFECT_BASELINE_FIXES)}）")
            token = matching_design_change(reason)
            defect = matching_defect_baseline(reason)
            if token is None and defect is None:
                raise BaselineUpdateRefused(
                    "--accept-geometry-change 的 reason 必须点名已声明的设计变更"
                    "或已登记的缺陷基线修正："
                    + "、".join(f"{k}（{v}）" for k, v in DESIGN_CHANGES.items())
                    + "；缺陷基线修正 "
                    + "、".join(f"{k}（{v}）"
                               for k, v in DEFECT_BASELINE_FIXES.items())
                    + f"；当前 reason={reason.strip()!r}")
            chosen = token or defect
            missing = provenance_missing(chosen)
            if missing:
                raise BaselineUpdateRefused(
                    f"基线更新缺少 provenance 字段 {missing}（token={chosen}）："
                    "在 scripts/ui_baseline.py 的 BASELINE_PROVENANCE 补齐 "
                    "authorized_by / formula / source_commit / updated_at / "
                    "measured——算不出来、指不到提交的期望值不许写进基线")
            prov = dict(BASELINE_PROVENANCE[chosen])
            print(f"[baseline][provenance] {chosen}: "
                  f"source_commit={prov['source_commit']} "
                  f"authorized_by={prov['authorized_by']}", flush=True)
            gdiff = geometry_diff(old, image)
            if token is not None:
                # token 是设计变更的 UI 元素标识，不是凭据
                label = f"[baseline][geometry] 已声明 {token}: {gdiff['text']}"
                print(label, flush=True)  # pragma: allowlist secret — UI 元素标识，非凭据
            else:
                print(f"[baseline][defect-fix] 已登记缺陷基线 {defect}: "
                      f"{gdiff['text']}", flush=True)
            if labels_diff is not None:
                print(f"[baseline][labels] {labels_diff['text']}", flush=True)
            for i, ot, nt, dx, dy in (labels_diff["moves"]
                                      if labels_diff else []):
                print(f"[baseline][labels] #{i} {ot!r}→{nt!r} "
                      f"Δx={dx:+.1f}px Δy={dy:+.1f}px", flush=True)
            summary = summarize(old, image, allow_geometry=True)
            summary["geometry"] = gdiff
            summary["labels"] = labels_diff
            summary["provenance"] = prov
            if token is not None:
                summary["design_change"] = token
                summary["defect_baseline"] = None
                summary["text"] += ("；几何变更已声明 " + token
                                    + "：" + gdiff["text"]
                                    + ("；" + labels_diff["text"]
                                       if labels_diff else ""))
            else:
                summary["design_change"] = None
                summary["defect_baseline"] = defect
                summary["text"] += ("；缺陷基线修正已登记 " + defect
                                    + "：" + gdiff["text"]
                                    + ("；" + labels_diff["text"]
                                       if labels_diff else ""))
        else:
            # ±2px 取整差不算几何变更，但尺寸确实不相等（缩图比色块需要
            # allow_geometry=True，否则 summarize 会按"尺寸不一致"拒绝）。
            summary = summarize(old, image, allow_geometry=True)
            summary["geometry"] = None
            summary["labels"] = None
    else:
        if not allow_create:
            raise BaselineUpdateRefused(f"基线缺失且禁止新建: {path}")
        summary = {
            "size": (0, 0, image.width(), image.height()),
            "coarse": (0, 0.0),
            "fine": (0, 0.0),
            "pixel_ratio": 1.0,
            "geometry": None,
            "labels": None,
            "text": f"新建基线 {image.width()}x{image.height()}",
        }

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if not image.save(path, "PNG"):
        raise BaselineUpdateRefused(f"基线写入失败: {path}")
    if label_geometry is not None or env_meta is not None:
        save_labels(path, label_geometry if label_geometry is not None else [],
                    meta=env_meta)
    summary["reason"] = reason.strip()
    return summary
