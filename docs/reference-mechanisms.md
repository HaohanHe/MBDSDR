# 参考项目机制目录（天空 / 频谱）

> 本篇结论未经 commit 取证，引用前须复核（判据见 `scripts/verify_claims.py`；补齐四元组 `<结论> — <hash> — <path>:<line> — <改动后字面量>` 后可摘除本行）。

> 只读研究产出。范围：`D:\mbdsdr\reference\` 下 5 个 C/C++/JS 参考项目。
> 目的：把「别人怎么做的」拆成可派活的机制条目，并诚实标注我们已实现的部分。
> 行号核验：下表所有「参考位置」均由本人用 Read/Grep 直接核对到行；子 agent 仅用于初筛候选文件。少数条目明确标注「推断，未验证」。

## 0. 结论先行

1. 五个参考项目本次共核到 **37 个关键模块**（Stellarium 10、stellarium-web-engine 8、SDR++ 8、gqrx 7、gpredict 4），整理成 **34 条机制条目**（天空 14、频谱 15、交互/配置 5）。
2. **大部分常被点名的机制我们已经有了，而且部分做得更好**：光标锚定缩放、频段标签碰撞剔除、3 行书签堆放、VFO 带内 SNR、Max/Min hold、设置逐键迁移、快捷键冲突守卫、主题令牌、行星视大小+相位。这些不要再造一遍。
3. §6 那批「下一批可立即开工的 5 条」**已全部落地**（2026-12-12 逐条复核，证据行在 §6）：goto 大圆插值、峰值双通道、频率/dB 刻度阶梯与单位、卫星受晒/地影、dB 自动量程 + Y 轴拖动。**下面 §2/§3「我们现状」列的仍是 2026-11 的旧口径，已按现树改写**；下一批候选改到 §6 末尾，其中 **S4（消光 `k/sin` 与 Kasten-Young airmass 两处近似）是唯一涉及「同一物理量两套算法」的一条，但统一前要先定口径**，其余是体验项。
   > 教训：本表曾是「再实现一遍已完成功能」的诱因（§6 五条全部已有实现却仍写着「建议开工」）。**派活前先按条目里的行号去读现树**，行号对不上就是陈旧，不能照抄结论。
4. 最该警惕的包袱（详见 §5）：Stellarium 把消光公式同时写在 C++ 与 GLSL（双份数学源）、SDR++ 的频段标签“窄了就丢”与 ImGui/DSP 紧耦合、gqrx 的 QSettings 分散 + 硬编码快捷键、gpredict 的“只有实时时间”。
5. 未读：`satdump`、`decoders`、`blackmagic` 等目录存在但不在本次「天空+频谱」范围；Stellarium 全仓标签碰撞只抽查了 `LabelMgr.cpp` 与 `StelSkyDrawer.cpp`，属「未找到」而非严格证明。

## 1. 路径与规模核实

| 项目 | 绝对路径 | 关键模块数 | 本次核到的模块（简） |
|---|---|---|---|
| Stellarium（C++/Qt） | `D:\mbdsdr\reference\stellarium` | 10 | MovementMgr、Core 时间、ProjectorClasses、SkyDrawer、RefractionExtinction、Landscape、Planet、ActionMgr、ScriptMgr、LabelMgr（反例） |
| stellarium-web-engine（C/JS） | `D:\mbdsdr\reference\stellarium-web-engine` | 8 | core/projection、navigation（时间+方向）、movements、labels、landscape、skybrightness、planets |
| SDR++（C++/ImGui） | `D:\mbdsdr\reference\sdrpp` | 8 | waterfall（刻度/瀑布/调色板/autoRange/VFO 信息）、vfo_manager、config、style、flog、bandplan 菜单 |
| gqrx（C++/Qt） | `D:\mbdsdr\reference\gqrx` | 7 | plotter（缩放锚定/Y 轴/峰值/书签堆放）、dockfft（QSettings）、bandplan、bookmarks、agc、快捷键 |
| gpredict（C/GTK） | `D:\mbdsdr\reference\gpredict` | 4 | gtk-polar-view、gtk-azel-plot、sat-vis（地影）、配置持久化 |

以下路径均按 `项目/相对路径:行号` 书写。

## 2. 天空侧机制

| # | 问题 | 我们现状 | 参考实现位置 | 建议做法 | 优先级 | 风险 |
|---|---|---|---|---|---|---|
| S1 | 视角锁定（目标随时间移动） | `desktop/rf_sky_view.py:1351-1359` 锁定状态；`:1464-1467` 33ms tick；`:1605-1606` 重算目标+指数趋近；有 `test_sky_camera_lock.py` | `stellarium/src/core/StelMovementMgr.cpp:319-321`（flagLockEquPos）；`StelCore.cpp:537-551`（每帧 updateMotion）；`stellarium-web-engine/src/navigation.c:87-109`（四元数 slerp 锁定） | **不抄**。我们的「重算目标 + 指数趋近」与 SWE 的 slerp 语义等价，且已有速率钳制；无需引入四元数 | 低 | 无 |
| S2 | goto 飞行路径 | **已落地（2026-12-12 复核，旧口径作废）**：`mbdsdr_ai/sky_interaction.py:100` 的 `_slerp_unit` 做单位向量最短大圆插值，`GotoAnimation.step`（`:164`）用它取中心指向、再反解 az/alt；az 最短弧（`:143-147`）与 OutCubic（`:159`）只负责端点归一与缓动。用例 `tests/test_sky_goto_path.py`（近天顶不俯冲、跨 0° 不抽搐、终点精确、1800× 快转下仍有限） | `stellarium/src/core/StelMovementMgr.cpp:1482-1527`（aim/aimUp 向量 + 统一 speed）；`stellarium-web-engine/src/navigation.c:44-82`（时间用 smoothstep） | **已按参考做法实现**，duration/OutCubic 手感不变；不再引四元数 | 低 | 截图基线未复查（路径形状确实变了）；真机观感未目验 |
| S3 | 天顶/天底奇异 | **随 S2 一并解决**：`ViewState._clamp`（`mbdsdr_ai/sky_interaction.py:250-257`）仍把 alt 夹到 ±(90−1e-4)°，但插值已不发生在 az/alt 空间，极点处不会出现 az 跳变 | `stellarium/src/core/StelMovementMgr.cpp:1494-1521`（从 up 向量解出 az，并把起点 alt 退 1e-4°） | **不移植**：参考的「起转前解一次 az」是为 az/alt 插值打补丁，问题形态与我们不同；极点仍由 alt 夹取兜底 | 低 | 端点落在天顶时 az 在数学上无定义，属坐标奇异固有性质，显示层按夹取后 alt 处理 |
| S4 | 大气消光模型 | `mbdsdr_ai/skyengine/stars.py:196-207` 用 `k/sin(alt)`；而 `mbdsdr_ai/atmosphere.py:170-190` 已有 Kasten-Young airmass，渲染链未使用 | `stellarium/src/core/RefractionExtinction.cpp:35-61`（apparent z 用 Rozenberg 1966，true z 用 Young 1994） | 渲染统一为 `Δm = airmass(alt) * k`，删除重复公式（与 `1/sin` 的差异随仰角降低增大：30° 约 0.3%、10° 约 3%、5° 约 10%，且低仰角本就被 3.5 等截断吸收） | 中 | 不是视觉升级而是**去重复**；地平线附近仍应保留 3.5 等截断，截图基线可能轻微变化 |
| S5 | 大气折射 | **已落地（2026-12-12 复核，旧「天空渲染无折射」作废）**：绘制与读数走 `desktop/rf_sky_view.py:330` 的 `display_apparent_alt_deg`（标量事实源）与 `:343` 的批量版，开关 `_refraction_enabled`（`:2342` 默认开、`:7331` 设置入口）；**卫星/过境/天线/热力图/GNSS 仍用几何高度**并在读数处标「几何」，两套口径不混（`:7547-7575`）。公式与读取口径另有 `mbdsdr_ai/astronomy.py:306-312` 的跟踪链实现 | `stellarium/src/core/RefractionExtinction.cpp:64-101`（折射/消光变换；具体绘制链调用点未逐行核对，**推断，未验证**） | 已按「只给绘制加折射、跟踪仍用真高度」实现，比参考少了随气压/温度以外的可调项（够用即可） | 低 | 低仰角位移约 0.5°，会改变「点亮星等」判定；真机/真窗口观感未目验 |
| S6 | 标签避让 | `desktop/rf_sky_view.py:955`（`label_boxes_keep` 二维剔除，`pad=2`）；`:7678` 统一 flush。**2026-12-12 实测（离屏 700²、FOV 120/60/30、夜侧天区）**：FOV 120 时 24 个标签框剔除 5 个，FOV 60 剔除 2 个，FOV 30 剔除 0 个；被剔除的 7 个**全部**与已放置框的重叠 ≥50%（按较小框面积），≤50% 的边际重叠一个都没有 | `stellarium-web-engine/src/modules/labels.c:128-145`（重叠 = 交叠矩形的 min(dx,dy)）；`:162-198`（`fader.target` + 掩星即隐） | **(a) 重叠面积阈值**：实测无收益，**不做**（布尔规则并未误杀边际重叠；加阈值只会引入一个没有证据的魔数）。**(b) 150 ms 淡入**：`11afd1f4` — `desktop/rf_sky_view.py:12058` — `LABEL_FADE_S = 0.15`（`_flush_labels` 在 `:7642` 按块的行文本缓存 alpha，首帧满 alpha；`_label_fade_state` 在 `:12061`、`_paint_label_block` 在 `:12086`）。**只做淡入不做淡出**：本层标签逐帧重排，淡出要按旧位置继续画，鬼影会与新的避让结果叠字 | 低 | 淡入中间态下若不重置状态，单帧截图对拍会得到「几乎没画」；`tests/test_sky_label_fade.py` 5 条专测 + `test_sky_label_collision.py` 对拍前按首帧语义渲染 |
| S7 | 标签优先级/密度 | `desktop/rf_sky_view.py:3147-3150`（DSO 小而不亮不挂名）；其余调用以 `2.0+vmag` 为优先级 | `stellarium-web-engine/src/modules/labels.c:136`（priority 比较）、`:148-154`（远→近排序） | **不抄**。按星等/类型分级已足够；SWE 的优先级语义与我们等价 | 低 | 无 |
| S8 | 星等→半径/亮度 | `mbdsdr_ai/skyengine/stars.py:150-187`（含 sqrt 压缩、亮度补偿、<0.3px 丢弃） | `stellarium/src/core/StelSkyDrawer.cpp:403-417`（`radius<0.3` 丢弃、`1.2px` 防闪烁） | **不抄**（已同构，连防闪烁思路都有） | 低 | 无 |
| S9 | 天体符号按视大小 | `desktop/rf_sky_view.py:4093-4116`（真实半径圆面 + 相位亮区）；`:4177` 读 `angular_diameter_arcsec` | `stellarium/src/core/modules/Planet.cpp:3904`（`screenRd = getAngularRadius * pixelPerRadAtCenter`） | **不抄**（已实现；行星 LOD 细分对我们 2D 矢量绘制无意义） | 低 | 无 |
| S10 | 地平线/地景 | `desktop/rf_sky_view.py:2014-2025`（地景 alpha：紧 FOV 淡出、俯视地下渐隐）；`test_sky_landscape_layers.py` | `stellarium/src/core/modules/Landscape.cpp:1030-1046`（ground/decor/fog 的绘制顺序与混合） | **不抄**全景贴图/fog；只核对「地景在星之后、地平线下不画天体」——现状已满足 | 低 | 无 |
| S11 | 脚本化导览 | **内核/只读 CLI/桌面播放已接线（待运行验收）**：`mbdsdr_ai/sky_tour.py` 严格校验 `mbdsdr.sky-tour/1`，五类步骤确定性执行/定位，支持暂停/取消；`scripts/sky_tour.py` 只读列出/校验/快照；`desktop/sky_tour_dialog.py` 提供播放/暂停/停止/步骤定位，关闭恢复原时刻/倍率 | `stellarium/scripts/messier_marathon.ssc:27-51`（可选目标+moveTo+wait）；`stellarium/src/scripting/StelScriptMgr.cpp:927-936`（脚本改时间倍率并同步移动速度） | 已实现**数据驱动导览**：JSON 步骤 `select/goto/wait/set_rate/label`，不引入脚本语言；复用 GotoAnimation/TimeEngine | 中 | Qt 事件循环、真实观感与 UI 交互守卫仍待另一台电脑验收；必须保持可中断/可回放 |
| S12 | 卫星地影/受晒 | **已落地（2026-12-12 复核，旧「全仓无此字段」作废）**：`mbdsdr_ai/sat_illumination.py:238` `evaluate_illumination`（圆锥影，与 gpredict `Sat_Eclipsed` 同构；半影 `sunlit=None` 不二值化）、`:129` `optical_visibility`；轨道快照 `mbdsdr_ai/orbit.py:517-537` 带 `sunlit/sunlit_status/illumination_model`；过境 `mbdsdr_ai/sat_passes.py:675-691`；天空图 `desktop/rf_sky_view.py:550`（文案）、`:589`（是否画地影）、`:8442`（本影压暗 + 虚线描边）；工具 `mbdsdr_ai/sdr_tools.py:1671` 的 `require_sunlit`。用例 `mbdsdr_ai/tests/test_sat_illumination.py`（含 `test_matches_gpredict_sat_eclipsed_over_grid` 网格对拍）、`tests/test_sky_sunlit_state.py` | `gpredict/src/sat-vis.c:55-105`（太阳矢量 + `Sat_Eclipsed` → ECLIPSED/DAYLIGHT/VISIBLE，含晨昏门限） | **已按参考做法实现**，并比参考多保留半影三态（gpredict 把半影当受晒）；口径正本在 `docs/sat-illumination.md` | 低 | 真机上压暗/虚线描边的可辨性未目验；与 gpredict 只做判据同构 + 网格对拍，未做逐时刻产品级对拍 |
| S13 | 卫星 az/el 极图 | `desktop/rf_sky_view.py:2841` 保留固定等距极坐标兼容接口；主视图走投影 | `gpredict/src/gtk-polar-view.c:202-246`（`r = r*(1 - el/90)` 线性仰角→半径，含方向枚举） | **不抄**主视图；仅轨道小图可借它的“方向枚举”（N-up/E-up 切换） | 低 | 与主视图视觉口径不一致，只可作小部件 |
| S14 | 时间倍率/暂停/倒放 | `mbdsdr_ai/new_spacetime.py:160-209`（rate=0 暂停、负值倒流、JD_SECOND 换算） | `stellarium/src/core/StelCore.cpp:1386-1413`（setTimeRate/getTimeRate/toggle/revert） | **不抄**（我们已具备且语义更显式） | 低 | 无 |

## 3. 频谱侧机制

| # | 问题 | 我们现状 | 参考实现位置 | 建议做法 | 优先级 | 风险 |
|---|---|---|---|---|---|---|
| P1 | 频率轴刻度（步长与单位） | **已落地（2026-12-12 复核，旧「固定等分 + MHz 两位」作废）**：`desktop/spectrum_widget.py:1455` `_nice_step`（1/2/5×10ⁿ）、`:1482` `_nice_ticks`、`:1506` `_freq_unit`（kHz/MHz/GHz）、`:1530` `_freq_scale_ticks`（按真实字宽模拟落位，压字就减刻度数，极端窄面退化为两端点并逐级减小数）；单位只在轴右端画一次 | `sdrpp/core/src/gui/widgets/waterfall.cpp:40-47`（1/2/5×10^n 阶梯 `findBestRange`）；`:49-62`（Hz/K/M/G 自动单位）；`:145-160`（按 range 画刻度） | **已按参考做法实现**；另加参考没有的「按字宽试排」，避免标签互相压字 | 低 | 截图基线已随实现变化；真实窗口观感未目验 |
| P2 | 瀑布/频谱 dB 刻度 | `a2be554a` — `desktop/spectrum_widget.py:1770` — `_nice_ticks(state.db_min, state.db_max, 5)`；dB 轴与 P1 共用同一阶梯函数，刻度落在整数 dB 上，不再是固定 5 等分 | `sdrpp/core/src/gui/widgets/waterfall.cpp:120-143`（`vRange` 由 `findBestRange` 生成） | 已实现共用同一阶梯函数（与 P1 同一套，不留两套刻度逻辑） | 低 | 与 P1 同批，基线随实现变化 |
| P3 | dB 量程交互（拖动） | **已落地（2026-12-12 复核，旧「只有两个滑杆」作废）**：左缘 `_DB_AXIS_DRAG_W = 40`（`desktop/spectrum_widget.py:1420`）为 Y 轴热区，`:3853`/`:4067` 分发拖动与滚轮；`apply_db_range`（`:3112`）是唯一入口，滑杆/拖动/滚轮/自动量程全走它，边界回夹在 `_clamp_db_span` | `gqrx/src/qtgui/plotter.cpp:350-368`（Y 轴捕获模式：按像素位移换算 dB 平移，越界回滚） | **已按参考做法实现**；另加 Ctrl+竖拖锚定缩放（`_DB_ZOOM_PER_HEIGHT`），滚轮在该带只缩跨度不调谐 | 低 | 热区宽度 40px 会吃掉左缘的谱面点击，真机/真窗口手感未目验 |
| P4 | dB 自动量程 | **已实现（待运行验收）**：`compute_auto_db_range`（`desktop/spectrum_widget.py:1787`）取有限 bin 的 P5/P95 ±5 dB，3 dB 滞回，10 dB 最小跨度并夹到 [-160,0]；`_auto_db_range`（`:1818`）同步状态与滑杆，手动拖动后转手动 | `sdrpp/core/src/gui/widgets/waterfall.cpp:976-990`（`autoRange`：min−5 / max+5） | 已实现同款分位数口径；保留手动优先与滞回，不用 min/max 被单个尖峰带跑 | 中 | 强 CW 仍可能压缩底噪可见度；分位数避免单点极值，但真实观感待运行验收 |
| P5 | 峰值检测 | **已落地（2026-12-12 复核，旧「单遍局部极大」作废）**：`desktop/spectrum_widget.py:888` `_detect_peak_bins` 双通道（原始谱窄峰 + 平滑宽峰，宽峰支撑区吸收邻近窄峰后只留最强代表）；`:873` `find_peaks` 只做转发；~2 Hz 缓存与 `max_peaks` 上限不变 | `gqrx/src/qtgui/plotter.cpp:1699-1755`：窄峰（原谱）+ 宽峰（5×平滑），判据 `vi==maxV && vi>2*avg && vi>4*min`，宽峰若近旁已有窄峰则丢弃 | **已按参考做法实现**；门限基准用全帧中位数（不是 gqrx 的 2×avg/4×min 双绝对门），并保留绝对电平门 `_PEAK_ABS_FLOOR_DBFS` | 低 | 阈值是按本仓口径标定的，不能直接套 gqrx 的数；真实强信号下的选峰观感未目验 |
| P6 | Max/Min hold | **已落地**：`2eb67565` — `desktop/spectrum_widget.py:330` — `def set_hold_decay_db`。`hold_decay_db` 默认 0（永久，旧行为不变，`:318`）；`_update_hold`（`:344`）在 decay>0 时走衰减口径 `np.maximum(spec, hold - decay)`（`:357`，Min 侧对称 +decay）；「更多」菜单是**三档下拉** `_hold_decay_combo`（`:3028` 起，档位常量 `HOLD_DECAY_CHOICES = (0.0, 0.5, 1.5, 3.0)` 在文件尾部），数值与 `cpp/src/core/tokens.h:151-153`（`kMaxHoldDecaySlow/Medium/Fast`，C++ 默认 1.5）同源，由 `tests/test_hold_decay_tiers.py` 逐档对拍 | `sdrpp/core/src/gui/widgets/waterfall.cpp:889-939`（`pushFFT` 里 `latestFFTHold[i] = max(latestFFT[i], latestFFTHold[i] - fftHoldSpeed)`，见 `:937`；速度按 `menus/display.cpp:41-45` 由帧率折算） | 按参考语义实现，但速度显式写成「dB/帧」而不是内部的 `value/(rate*10)`，用户不用反推；0 是真的永久（不是极小衰减） | 低 | 与纯 max hold 共用同一条包络线，靠档位区分「永久 / 衰减」；真机手感未目验 |
| P7 | 瀑布调色板 LUT | `desktop/spectrum_widget.py:2507-2518` 256 项 LUT（`_wf_build_lut`），逐项 `value_to_color` | `sdrpp/core/src/gui/widgets/waterfall.cpp:944-974`（1024 项 + 线性插值到色表） | 可升到 1024（成本可忽略）或保持 256；**不优先** | 低 | 渐变带可能在高对比色表下可见 |
| P8 | 瀑布行缩放 | `desktop/spectrum_widget.py:1296-1305` numpy 索引重采样 + LUT | `sdrpp/core/src/gui/widgets/waterfall.cpp:601-630`（按 viewOffset/带宽重采样）（子 agent 标定，本人未逐行核对，**推断，未验证**） | **不抄**（我们的 numpy 实现等价且更快） | 低 | 无 |
| P9 | 缩放锚定光标 | `desktop/spectrum_widget.py:3738-3764`（`_zoom_span`：锚点频率不变，`new_view_center = anchor_freq - (r - 0.5) * new_span`）；`test_zoom_to_cursor.py` | `gqrx/src/qtgui/plotter.cpp:842-869`（`new_FftCenter = old + offset*(1-step)`，并做边界回夹、span 取偶） | **不抄**（已实现同款锚定公式） | 低 | 无 |
| P10 | 频段标签放置 | `desktop/spectrum_widget.py:709-739`：forced/high/low 三级 + 碰撞剔除 + 带太窄不画 | `sdrpp/core/src/gui/widgets/waterfall.cpp:697-700`（只判 `txtSz.x <= width`，**无碰撞**）；`gqrx/src/qtgui/plotter.cpp:2062-2079`（`elidedText` 截断，无碰撞） | **不抄**。我们的分级剔除优于两者；保留 | 低 | 无 |
| P11 | 多频段重叠提示 | **已补齐（待运行验收）**：`_band_matches` 列出全部覆盖频段并按带宽窄→宽稳定排序；`_band_overlap_tip_text` 最多 3 条、其余 `+N`；悬停按重叠集合变化刷新，点击摘要用调谐前频率 | `gqrx/src/qtgui/plotter.cpp:299-313`（`getBandsEncompassing` 列出**全部**覆盖频段） | 已实现同款全部覆盖 + 3 条上限；保留最窄条目仅用于高亮/选中 | 低 | 文案变长，注意窄栏截断；Qt 视觉验收待另一台电脑 |
| P12 | 书签多层堆放 | `desktop/spectrum_widget.py:1099-1147` 3 行 + 放不下只留虚线旗 | `gqrx/src/qtgui/plotter.cpp:2014-2031`（`tagEnd[level]` 逐层试放，找不到层则跳过） | **不抄**（我们已是同一 shelf-packing 思路） | 低 | 无 |
| P13 | VFO 带内 SNR | `desktop/spectrum_widget.py:1875` `compute_snr_db()`；`test_hold_snr.py` | `sdrpp/core/src/gui/widgets/waterfall.cpp:558-585`（带内 max、带外均值、SNR=max−avg） | **不抄**（已实现，且带外强峰反向用例已覆盖） | 低 | 无 |
| P14 | VFO 拖拽与 snap | `desktop/spectrum_widget.py:2066-2072`（中心对齐 snap 网格） | `sdrpp/core/src/gui/widgets/waterfall.cpp:465-476`（拖动后 `round(off/snap)*snap`） | **不抄**（语义一致） | 低 | 无 |
| P15 | 频段彩带边界线 | **已落地**：`2d51c823` — `desktop/spectrum_widget.py:2166` — `def _draw_band_edges`（后续提交 `9c6e658f` 让瀑布顶缘条也走它：`_draw_bandplan_wf_strip` 在 `:2181` 调 `:2210`，几何取同 x/宽、高 4 px 的条带矩形，线不伸进瀑布数据区）。调用点在 overlay 遍（`:2103`），纯判据 `_band_edges_visible`（`:2134`）只在边界真落在视口内的一侧画 1px 竖线、两侧相距 <3 px 时不画，透明度常量 `_BAND_EDGE_ALPHA = 120`（`:2130`）/悬停选中 180；线条画在各自频段内侧半像素处，共享边界时是相邻两列 | `sdrpp/core/src/gui/widgets/waterfall.cpp:633-702`（`startVis/endVis` 判据见 `:692-695`、宽度门槛 `width >= 1.0`） | 判据照参考（被视口裁掉的一侧不画）；**多一处「画在谱迹之上」**——垫在谱迹渐变填充下时有数据实测几乎看不见，那时只对空谱面有效 | 低 | 1px 线会在那一列压过谱迹；有数据/无数据两种离屏画面已目验，真窗口高 DPI 未目验 |

## 4. 交互 / 配置 / 可观察性

| # | 问题 | 我们现状 | 参考实现位置 | 建议做法 | 优先级 | 风险 |
|---|---|---|---|---|---|---|
| I1 | 快捷键体系 | `desktop/main_window.py:641-654` 等全部经 `shortcuts.py` 的 `_key()`；`test_shortcuts_guard.py` 反向核对 | `stellarium/src/core/StelActionMgr.cpp:53-77`（conf `shortcuts/<id>` 覆盖、主/备两键、冲突告警）；`gqrx/src/applications/gqrx/mainwindow.cpp:159-174`（硬编码 `setShortcut`） | **不抄** Stellarium 的 QAction 双轨；我们的注册表+守卫已优于 gqrx | 低 | 无 |
| I2 | 设置持久化与迁移 | `desktop/settings.py:40-44` 逐键迁移标记（`volume_scale_v2`，幂等，不猜量纲）；`test_config_key_migration.py` | `sdrpp/core/src/config.cpp:18-52`（缺字段/坏文件重置默认）；`gqrx/src/qtgui/dockfft.cpp:223-260`（各 dock 分散 `QSettings`） | **不抄**。逐键迁移比 SDR++ 的整文件重置安全；继续保持 | 低 | 无 |
| I3 | 主题/样式令牌 | `desktop/tokens.py` + `themes.py`；`test_theme_tokens.py` | `sdrpp/core/src/gui/theme_manager.cpp:8-38`（按目录批量加载 `*.json` 主题）；`:40-70`（缺 `name`/类型错误/重名即拒绝，不半途应用） | **不抄**令牌结构（我们的 Python 令牌表更直接）；可借「目录装载 + 严格校验 + 重名拒绝」的加载器语义 | 低 | 校验失败要整体回退到当前主题，不能只应用一半 |
| I4 | 可观察性/日志 | `desktop/main_window.py:32` `logger = logging.getLogger(__name__)`；启动时统一初始化：`desktop/logging_setup.py:27` `configure_logging`（按 `config_schema.py` 的 `log_level` 取 INFO/DEBUG，写 stderr；打包版由 `main.py:_ensure_stdio_for_pythonw()` 把 stderr 接启动日志文件） | `sdrpp/core/src/utils/flog.cpp:25-39`（DEBUG/INFO/WARN/ERROR + 终端着色） | 分级与单点初始化照参考做法落；单文件轮转也补了：日志超 `LOG_MAX_BYTES`（2 MiB）在下次写入前滚成 `<path>.1`、只留一代（`desktop/startup_paths.py:84` `rotate_log_if_needed`，滚动失败降级为继续追加、不改落点），由 `tests/test_startup_log_policy.py` 五条用例锁住；**flush 做到行级**：`desktop/startup_paths.py:103` `open_log_append` 以行缓冲打开（换行即落盘，打包版 stderr 同用它），解释器被硬杀仍可能丢最后半行、不做更强承诺；会话内日志仍会增长，由下次启动滚动兜住 | 低 | 轮转参数需与既有日志路径兼容 |
| I5 | 导览脚本（交互侧） | 同 S11：内核/只读 CLI/桌面播放已接线，待运行验收 | 同 S11 | 作为「观测会话」而非脚本引擎；保持数据驱动与可中断/可回放 | 中 | 运行验收前不得宣称桌面体验已完成 |

## 5. 明确不抄：参考项目的历史包袱

1. **Stellarium 把同一套消光数学写两份**：C++ 一份、GLSL 一份（`stellarium/src/core/RefractionExtinction.cpp:64-101`）。我们是单语言渲染，绝不能把 `airmass`、`extinction` 再复制到第二个模块——S4 的目标就是消灭这种重复。
2. **SDR++ 的频段标签策略太粗**：只判“文字比带宽窄”，无碰撞（`sdrpp/core/src/gui/widgets/waterfall.cpp:697-700`）。我们已有三级优先级 + 碰撞剔除，不要倒退。
3. **SDR++ 把 GUI 与 DSP 绑在同一个 VFO 对象里**（`sdrpp/core/src/signal_path/vfo_manager.cpp:5-18`：构造时同时建 DSP VFO、ImGui VFO 并注册进全局 waterfall）。我们频谱与 DSP 通过信号解耦，保持现状。
4. **gqrx 的配置与快捷键是散的**：`QSettings` 键分散在各 dock（`gqrx/src/qtgui/dockfft.cpp:223-260`），快捷键硬编码在窗口构造（`mainwindow.cpp:159-174`）；本次抽查未见统一 schema/冲突检测（**未穷尽全仓，推断**）。我们的 `settings.py` + `shortcuts.py` 更好。
5. **gpredict 只有实时时间、无倍率/倒放**（`gpredict/src/gtk-polar-view.c:202-246` 仅跟踪绘制；时间源未逐行核对，**推断**）。不要为了“卫星页签”把天空时间引擎退回实时。
6. **Stellarium 的 JS 脚本引擎不适合当导览底座**（`StelScriptMgr.cpp:927-936` 把脚本 rate 双写进 core 与 movement）。Python 主程序里再嵌一门脚本语言，成本远大于 JSON 步骤表。

## 6. 下一批可立即开工的 5 条（含验收）

> **2026-12-12 复核：五条已全部落地**，逐条证据写在各小节末尾；只有「截图基线 / 真窗口观感」这类需要人眼的部分仍记为未目验（见 §7）。派下一批活请直接用本节末尾的候选。

### ① goto 改为大圆向量插值 + 天顶补丁
- 改动点：`mbdsdr_ai/sky_interaction.py` 的 `GotoAnimation`（现 `:108-140`）。
- 验收：
  1. 新用例「az 0→180、alt 80→80」采样 20 个中间点，相邻点角距变化率 < 5%，总角距 = 起终点角距 ±0.5°；
  2. 过天顶用例单帧 az 跳变 < 90°；
  3. `tests/test_goto_anim_driver.py` 全绿（历史快照，非当前树：2026-11-13 于 `97fc5fc8` 复跑 → 9 passed），duration 语义不变；
  4. 截图基线仅路径形状变化，标注可接受。
- **状态：已落地**。`50910f5d` — `mbdsdr_ai/sky_interaction.py:100` — `def _slerp_unit`；`GotoAnimation.step`（`:164`）走单位向量大圆；az 最短弧与 OutCubic 保留。验收 1–3 由 `tests/test_sky_goto_path.py` 覆盖（`test_near_zenith_does_not_swoop` / `test_crossing_zero_no_zigzag_and_lands_exact` / `test_duration_and_easing_unchanged` / `test_goto_under_1800x_lands_exact` / `test_antipodal_target_under_1800x_finite`）；验收 4 无自动截图基线，记「未目验」。

### ② 峰值检测双通道（窄峰 + 宽峰）
- 改动点：`desktop/spectrum_widget.py:873` `find_peaks`。
- 验收：
  1. 合成谱「两个窄峰 + 一个宽平台」→ 恰好 3 个峰、无重复报告；
  2. 纯噪声（±1 dB 抖动）→ 0 峰；
  3. 带外强峰不抑制带内弱峰（反向用例）；
  4. 2 Hz 缓存语义与 `max_peaks` 上限不变；现有频谱测试全绿（历史验收记录：2026-11-13 登记，未在现树整体复核）。
- **状态：已落地**。`d602eabb` — `desktop/spectrum_widget.py:888` — `def _detect_peak_bins`；`find_peaks`（`:864`）只转发。`tests/test_spectrum_scale_peak_range.py` 的 `test_new_dual_channel_merges_wideband_to_one_peak` / `keeps_wide_peak_without_ripple` / `keeps_narrow_spike` / `keeps_two_far_apart_carriers` 覆盖验收 1–2，`test_counterproof_legacy_splits_wideband_signal` 是「旧实现会把宽带拆成一串」的反证；验收 3（带外强峰不抑制带内弱峰）由 SNR 侧用例钉住。

### ③ 频率/dB 刻度阶梯与单位
- 改动点：`desktop/spectrum_widget.py:1389-1428`，先抽成纯函数再接线。
- 验收：
  1. span ∈ {48k, 96k, 500k, 2.4M, 20M} 时步长均为 1/2/5×10^n，标签数 ≤6；
  2. 48k span 下标签精度 ≤1 kHz，且无重复文本；
  3. 相邻标签最小间距 ≥ 字宽 1.5 倍；
  4. 新增纯函数单测；截图基线更新。
- **状态：已落地**。`d602eabb` — `desktop/spectrum_widget.py:1488` — `def _nice_step`；同一批还有 `_nice_ticks`（`:1506`）、`_freq_unit`（`:1530`）、`_freq_scale_ticks`（`:1554`），dB 轴共用 `_nice_ticks`（`:1794`、`:2356`、`:2706` 三处）。验收 1–3 由 `tests/test_spectrum_scale_peak_range.py` 的 `test_freq_ticks_use_nice_ladder_and_auto_unit`、`test_new_freq_scale_never_overlaps_or_clips`、`test_db_axis_labels_never_clipped_top_or_bottom` 覆盖，`test_counterproof_legacy_freq_scale_presses_text_on_narrow_plot` 是旧实现压字的反证；验收 4 的纯函数单测已补，截图基线无自动比对。

### ④ 卫星地影/受晒标记
- 改动点：轨道快照增字段 + `desktop/rf_sky_view.py` 卫星绘制。
- 验收：
  1. 3 个已知时刻（受晒/地影/晨昏）判定与 gpredict 判据（`sat-vis.c:55-105`）一致，可用独立脚本对照；
  2. 无太阳矢量时 `sunlit=None`，UI 显示“未知”，不得渲染成受晒；
  3. 天空图两种状态颜色可辨（对比度按 `test_ui_contrast` 口径）；
  4. 新增纯几何单测，不依赖硬件。
- **状态：已落地**。`3fc46b98` — `mbdsdr_ai/sat_illumination.py:238` — `def evaluate_illumination`（圆锥影/圆柱影两模型，三态 sunlit/umbra/penumbra）；`optical_visibility`（`:129`）把三态收敛成「能否看见」，快照字段在 `mbdsdr_ai/orbit.py:517-537`，天空图 `desktop/rf_sky_view.py:550`（文案）/`:589`（只在本影画阴影）/`:8442`（压暗 + 虚线描边）。验收 1 由 `mbdsdr_ai/tests/test_sat_illumination.py::test_matches_gpredict_sat_eclipsed_over_grid`（网格对拍）覆盖，验收 2 由 `test_no_sun_data_is_unknown_not_guessed` + `tests/test_sky_sunlit_state.py` 覆盖，验收 3（颜色可辨）未做对比度断言，记「未目验」。

### ⑤ dB 量程自动 + Y 轴拖动
- 改动点：`desktop/spectrum_widget.py:1820` `compute_auto_db_range` 与 `_draw_db_scale:2714`。
- 验收：
  1. “自动”用 P5/P95 ±5 dB，滞回 ≥3 dB；
  2. 拖动 Y 轴 30px 后量程平移量与像素位移线性对应（误差 ≤5%），越界自动回夹；
  3. 滑杆与拖动双向同步，无循环触发；
  4. 强 CW 用例下底噪仍可见（不被压成全黑）。
- **状态：已落地**。`91f36c27` — `desktop/spectrum_widget.py:1820` — `def compute_auto_db_range`（分位数 + 3 dB 滞回）；`apply_db_range`（`:3215`）是滑杆/拖动/滚轮/自动的唯一入口，热区 `_DB_AXIS_DRAG_W`（`:1444`）。验收 1–3 由 `tests/test_spectrum_scale_peak_range.py` 的 `test_auto_db_range_uses_p5_p95_padding_and_three_db_hysteresis`、`test_auto_db_range_updates_shared_sliders_without_leaving_auto_mode`、`test_db_axis_drag_updates_readout_and_shared_sliders`、`test_db_drag_clamps_to_axis_bounds`、`test_slider_and_apply_share_same_range` 覆盖；验收 4（强 CW 下底噪仍可见）无专门断言，记「未覆盖」。

> 次批候选（2026-12-12 复核后重排；S11 对话导览与 P11 多频段气泡已分别在 §2/§3 记为落地，不再列为候选）：
> **S4 消光/airmass 口径**（同一物理量两处近似：渲染链 `k/sin(alt)`＝平面平行大气的 `sec z`，`atmosphere.py`/`astronomy.py` 是 Kasten-Young；**统一前要先定口径**——`extinction_delta_mag(30°) = 2k` 已被 `tests/test_astronomy.py` 钉住，换成 KY 会改动这个定律，而低仰角差异（5° 约 0.23 等）会被 3.5 等截断部分吸收）、
> S4 消光/airmass 口径（见上一行）。**airmass 已收口**（2026-12-13 起 `atmosphere.kasten_young_airmass` 是唯一公式源；`atmosphere.airmass` 与 `astronomy.compute_airmass` 只保留各自地平线口径，由 `tests/test_airmass_single_source.py` 逐位对拍）；**折射低仰角口径（2026-12-13 按 airmass 同一布局统一）**：公式本体只剩 `atmosphere.saemundsson_arcmin` / `bennett_arcmin` 一份，三个入口只保留各自的高度域取舍——`atmosphere.atmospheric_refraction` ≤ -3.54° 归零、`astronomy.compute_refraction` 气象未实测返回 None 且 < -2° 归零、`astronomy/refraction.py` ≤ -5° 归零；旧 `compute_refraction` 在 -0.5° 以下改用 Bennett 系数的写法是「视→几何」的反向公式用错方向，按唯一公式源纠正。钉扎 `tests/test_refraction.py` 的 `test_same_formula_source_as_atmosphere` / `test_compute_refraction_uses_same_formula` / `test_forward_path_below_zero_altitude_is_saemundsson_not_bennett`。S4 另一半（渲染链 `k/sin(alt)`＝`sec z` 与 Kasten-Young 的取舍）的定口径见下一行。**S6(b) 标签淡入**按 §2 的 S6 行复核（含四元组），只做淡入、不做淡出。**S5 的开关本身现树已有**（`_refraction_enabled`，见 §2 的 S5 行），候选只剩「低仰角位移是否改「点亮星等」判定」这一条待目验，没有代码活。P15 频段彩带边界线与 P6 衰减 hold 见 §3 对应行（含四元组），不再列入候选。（证据：`aab3c611` — `mbdsdr_ai/atmosphere.py:219` — `def kasten_young_airmass(alt_deg: float) -> float:`）
> **S4 另一半定口径（2026-12-13，有意分口径）**：物理 airmass 用 Kasten-Young（`atmosphere.kasten_young_airmass` 唯一源），渲染链消光**保持** `k/sin(alt)`＝`sec z`——理由是渲染是每帧每星的绘制热路径、低仰角另有 0.5° 夹取与 3.5 等上限主导可见性、换 KY 会改动 `tests/test_astronomy.py::test_extinction_delta_mag_law` 钉住的「30° = 2k」定律。两边差异由 `tests/test_astronomy.py::test_extinction_uses_sec_z_not_kasten_young` 钉成可执行事实（5° 处 KY 的 m 比 sec z 小约 23%，方向明确）。（证据：`156154907` — `mbdsdr_ai/skyengine/stars.py:263` — `def extinction_delta_mag(alt_deg: float, k: float = EXTINCTION_K) -> float:`）
> 另记：`atmosphere.airmass` 与 `astronomy.compute_airmass` 现在共用 `kasten_young_airmass`，地平线以下分别返回 0 与 99 是调用方语义（消光链 vs 指向/可见性），不是公式分叉；折射的公式本体也只剩 `atmosphere.saemundsson_arcmin` / `bennett_arcmin` 一份（见上一行），仓内唯一「另一份数学」是渲染链的 `k/sin(alt)`，按 S4 决定保留（有意分口径，见上一行）。

## 7. 未验证项与盲区

- `stellarium` 全仓是否还有别处的标签碰撞逻辑：仅抽查 `core/modules/LabelMgr.cpp` 与 `core/StelSkyDrawer.cpp`，**未找到**不等于不存在。
- `RefractionExtinction` 的渲染调用点（恒星/行星具体在何处加折射）未逐行核对，S5 中标为「推断，未验证」。
- `sdrpp/core/src/gui/widgets/waterfall.cpp:601-630` 的瀑布重采样细节来自子 agent，本人未逐行核对，故 P8 标为「推断，未验证」，且结论是“不抄”。
- 我们日志是否有统一 handler/轮转：仅查 `desktop/*.py` 的 `getLogger`，入口脚本未查，I4 标为「推断，未验证」。
- `satdump`、`decoders`、`blackmagic` 等目录未读（不在本次天空+频谱范围）。
- **本表的「我们现状」会过期**：2026-12-12 按现树复核时，S2/S3/S5/S12/P1–P5 七行原结论（「现为 az/alt 独立线性」「天空渲染无折射」「全仓无受晒字段」「固定 5 等分」「只有两个滑杆」「单遍局部极大」）全部已作废——相关条目在 2026-11 之后已实现；同期还查出 `mbdsdr_ai/device_watchdog.py` 早在 `a3a54a7b` 就搬到了 `desktop/device_watchdog.py`，H2/H4/H5 三处一直指着旧路径与旧行号（`:51-186` 已超出迁移后文件的 178 行）。行号同样会随后续改文件漂移，引用前必须按 `AGENTS.md` §4 重核，不能照抄本表结论去派活。
  **机械护栏**：`tests/test_reference_mechanisms_refs.py` 扫本表的自有路径引用（`mbdsdr_ai/`、`desktop/`、`tests/` 等前缀），文件不存在或行号超长度即红，并配反证用例（参考仓路径与「无路径续写」不误报）。它只证明「路径还能打开」，**不证明那一行写着本表说的结论**——语义仍靠四元组闸门与人工复核。
- **「已落地」的口径**：本文只表示「有实现 + 有行为用例（含反证）」。需要人眼的验收（截图基线、真窗口排版、真机颜色可辨、强 CW 下底噪观感）没有自动比对系统，一律仍算未目验。

> **2026-11-05 更正**：`reference/` 下不存在 `decoders`、`blackmagic` 目录；`satdump` 已在本轮补读。见 §8。

---

## 8. 参考仓库全量清点（2026-11-05）

本轮逐个核到 `D:\mbdsdr\reference\` 下 **18 个目录**，其中 7 个是完整应用/引擎源码，5 个是解码器源码，2 个是 FEC 上游源码，2 个是数据/规范仓，1 个是 WSJT-X 证据包，1 个是 WSJT-X 派生的 WSPR 源码。天空与频谱的既有条目（S1–S14、P1–P15、I1–I5）不重复展开；新增四类机制（H/D/T/X）与配置补充（C）在 §9–§13。

### 8.1 目录 → 项目 → 许可证

| 目录 | 项目 / 性质 | 许可证（证据文件） | 本文件覆盖 | 能否进 MIT 主库 |
|---|---|---|---|---|
| `stellarium` | 桌面星象仪（C++/Qt） | GPL-2.0（`stellarium/COPYING`） | S1–S10、S14、I1 | 否；只读思想 |
| `stellarium-web-engine` | Web 星图引擎（C/JS） | AGPL-3.0（`stellarium-web-engine/LICENSE-AGPL-3.0.txt`） | S1、S2、S6、S7 | 否；AGPL 更强 |
| `sdrpp` | SDR++ 桌面 SDR | GPL-3.0（`sdrpp/license`） | P1–P16、H1–H4、C1–C3 | 否；只读 |
| `gqrx` | Qt SDR 接收机 | GPL-3.0（`gqrx/COPYING`） | P3、P5、P9、P11、P12、H5、C4、C5 | 否；只读 |
| `gpredict` | 卫星追踪/过境/旋转器（C/GTK） | GPL-2.0（`gpredict/COPYING`） | T1、T3、T6、T7、X4、C6 | 否；只读 |
| `satdump` | 卫星数据处理（C++） | GPL-3.0（`satdump/LICENSE`） | H7、H8、D1、D2、T2、T4 | 否；只读 |
| `onair` | 多模式 SDR 接收机（C++/Kotlin） | GPL-3.0（`onair/LICENSE`） | H6、D7、T1、T5 | 否；只读 |
| `goestools` | GOES 接收/解调/解码（C++） | BSD-2-Clause（`goestools/LICENSE`） | D3 | 可入（保留声明），但未复制 |
| `noaa-apt` | NOAA APT 解码（Rust） | GPL-3.0（`noaa-apt/LICENSE`） | D5 | 否；只读 |
| `meteor_demod` | Meteor LRPT 解调（C） | MIT（`meteor_demod/LICENSE`） | D6 | 可入，未复制 |
| `xrit-rx` | LRIT/HRIT 处理（Python） | MIT（`xrit-rx/LICENSE`） | D4 | 可入，未复制 |
| `rtl_433` | ISM 设备解码（C） | GPL-2.0（`rtl_433/COPYING`） | D8 | 否；只读 |
| `openngc` | NGC/IC 星表数据（CSV） | CC-BY-SA-4.0（上游 README；本地目录无 LICENSE 文件） | 天空数据 | 数据可入；须署名 + 同许可 |
| `sigmf` | IQ 记录元数据规范 | CC-BY-SA-4.0（`sigmf/LICENSE.md`） | 记录格式 | 事实可用；规范文本不整段拷贝 |
| `dvbs2_bch_external` | gr-dvbs2rx 上游源码 | GPL-3.0（`.../upstream_rx/COPYING`） | D9 | 否；只做向量对拍 |
| `dvbs2_ldpc_external` | gr-dvbs2 上游源码 | GPL-3.0（`.../upstream/COPYING`） | D9 | 否；只做向量对拍 |
| `wsjtx` | 仅解码样本/证据（无源码） | 上游 WSJT-X 为 GPL-3.0；目录内无 LICENSE（**推断，未验证**） | 对拍证据 | 否 |
| `wspr_audio` | WSJT-X 的 wsprsim/wsprd 源码 | 上游 WSJT-X 为 GPL-3.0；目录内无 LICENSE（**推断，未验证**） | D10 | 否；只读 |

**约束结论**：GPL-2.0/3.0/AGPL-3.0 只允许「读思想、写自己的表达」，不得复制源码、注释、字符串表、数据文件进 `mbdsdr_ai/` 或 `desktop/`；CC-BY-SA-4.0 的数据（OpenNGC）可随仓，但必须保留署名并对其衍生数据保持同许可。执行细节见 `LICENSING.md` §7。

### 8.2 天空 / 星图渲染：既有条目映射

| 机制 | 参考位置（见 §2 对应行） | 我们现状 | 结论 |
|---|---|---|---|
| 摄像机锁定 | S1（`StelMovementMgr.cpp:319-321`；`navigation.c:87-109`） | `desktop/rf_sky_view.py:1351-1359` | 实现位置：`desktop/rf_sky_view.py:1351-1359`（语义可对照） |
| goto 飞行路径 | S2（`StelMovementMgr.cpp:1482-1527`；`navigation.c:44-82`） | `mbdsdr_ai/sky_interaction.py:108-140` | **明确不做（本轮）**，裁决与理由见 §17 S2（改 slerp 会动 160° 全天投影截图基线，近天顶无夹具） |
| 天顶奇异 | S3（`StelMovementMgr.cpp:1494-1521`） | `sky_interaction.py:171-175` | **明确不做**，见 §17 S3（极点 az 无物理意义，目标在 FOV 外） |
| 消光 | S4（`RefractionExtinction.cpp:35-61`） | `skyengine/stars.py:196-207`（`k/sin`） | 部分对齐（双份公式，见 §14） |
| 折射 | S5（`RefractionExtinction.cpp:64-101`） | `celestial_geometry.py:402-405` 无折射 | **明确不做**，见 §17 S5（跟踪/指向必须真高度，绘制加折射会让口径分叉） |
| 标签避让 | S6（`labels.c:128-198`） | `rf_sky_view.py:357-376` | 部分对齐（无淡入淡出/面积阈值） |
| 标签优先级 | S7（`labels.c:136-154`） | `rf_sky_view.py:3147-3150` | 有意不抄（现分级已够） |
| 星等→半径 | S8（`StelSkyDrawer.cpp:403-417`） | `skyengine/stars.py:150-187` | 实现位置：`skyengine/stars.py:150-187`（语义可对照） |
| 视大小符号 | S9（`Planet.cpp:3904`） | `rf_sky_view.py:4093-4116` | 实现位置：`rf_sky_view.py:4093-4116`（语义可对照） |
| 地景 | S10（`Landscape.cpp:1030-1046`） | `rf_sky_view.py:3323-3327` | 实现位置：`rf_sky_view.py:3323-3327`（语义可对照） |
| 脚本导览 | S11（`messier_marathon.ssc:27-51`；`StelScriptMgr.cpp:927-936`） | 实现：`mbdsdr_ai/sky_tour.py` + `desktop/sky_tour_dialog.py` | 见 §17 S11（已入库，待运行验收） |
| 卫星地影 | S12（`gpredict/src/sat-vis.c:82-105`） | 实现：`mbdsdr_ai/sat_illumination.py:204-303`；`sat_passes.py:441-446` | 实现位置：`mbdsdr_ai/sat_illumination.py:204-303`（本轮补正 S12） |
| 卫星极图 | S13（`gtk-polar-view.c:202-246`） | `rf_sky_view.py:2841` 兼容接口 | 有意不抄（仅小部件可用） |
| 时间倍率 | S14（`StelCore.cpp:1386-1413`） | `new_spacetime.py:144-192` | 实现位置：`new_spacetime.py:144-192`（语义可对照） |

**S12 更正细节**：上一轮记为「无」，本轮核实已实现。`sat_illumination.py:78-80` 定义 `sunlit/umbra/penumbra` 三态，`:204` 起为圆锥影判定；`sat_passes.py:441-446` 明确注明「与 gpredict `Sat_Eclipsed` 同构」，并把半影按受晒处理以保持二值语义。与 gpredict 的差异只有一处：gpredict 还叠加「太阳高度 ≤ 晨昏门限」的肉眼可见判定（`sat-vis.c:92-105`），**有意不抄**——本产品不做肉眼观测预报，只回答卫星是否受晒。

### 8.3 频谱渲染与瀑布：既有条目 + P16

P1–P15 覆盖刻度、dB 量程、峰值、hold、调色板、缩放锚定、频段标签、书签堆放、VFO SNR/snap。新增一条本轮核到的机制：

| # | 机制 | 参考位置 | 我们对应 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| P16 | 瀑布历史环形缓冲（可调深度、回看重绘） | `sdrpp/core/src/gui/widgets/waterfall.cpp:611-616`（`((i+currentFFTLine)%waterfallHeight)`）；`waterfall.h:284-288`（`rawFFTs` 裸指针 + `latestFFT`/`latestFFTHold`） | `desktop/spectrum_widget.py:239-243`（`_wf_buf/_wf_head/_wf_count`），`:302-346`（按行回看 + `set_waterfall_depth` 后重建） | 同一环形缓冲语义；SDR++ 用手工裸指针与 `recursive_mutex`，我们用 numpy 定长数组 | 实现位置：`desktop/spectrum_widget.py:239-243`；**不抄**其手工缓冲/递归锁（见 §14） |

**频谱侧不再新增行**：P1–P15 的参考位置与差异已在本文件 §3 逐条钉过，且本轮复核代码未漂移（`desktop/spectrum_widget.py` 行号仍落在原区间）。

---

## 9. 设备抽象与热插拔（H）

| # | 机制 | 参考位置 | 我们对应实现 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| H1 | 统一信号源注册表（注册/选择/注销） | `sdrpp/core/src/signal_path/source.h:9-31`；`source.cpp:10-60` | `mbdsdr_ai/device_manager.py:687`（`DeviceManager`）、`:846`（`list_devices`）、`:884`（`open`）；`mbdsdr_ai/hal.py:71`（`DeviceCapability`） | SDR++ 用函数指针 handler + 全局 selected；我们 `open()` 返回可替换后端对象，失败抛异常 | 实现位置：`mbdsdr_ai/device_manager.py:687`（抽象等价）；不抄全局单例选择 |
| H2 | 注销当前源时回落 `nullSource` | `sdrpp/core/src/signal_path/source.cpp:19-33` | `device_manager.py:884`（打开失败抛错）+ `desktop/device_watchdog.py:66`（`DeviceWatchdog` 状态机 `:58-60`、自动重连 `:146`） | SDR++ 设备消失后静默换成空源继续跑；我们把「设备消失」当错误上报并重连 | **有意不抄**：空源会让 UI 继续显示「在接收」而实际无数据，属于假阳性；本项目选择失败可见 |
| H3 | 设备枚举与刷新 | `sdrpp/source_modules/rtl_sdr_source/src/main.cpp:117-122`（`refresh` 只由菜单触发）、`:164-177`（`selectFirst`）、`:394-395`（Refresh 按钮） | `device_manager.py:1087-1113`（`start_monitor` 后台轮询，回调 `added/removed`） | SDR++ 手动刷新；我们 2s 轮询热插拔 | 实现位置：`device_manager.py:1087-1113`（具体差异：自动轮询 vs 手动按钮） |
| H4 | 单设备打开失败隔离 | `sdrpp/source_modules/rtl_sdr_source/src/main.cpp:185-195`（`rtlsdr_open` 失败仅 `flog::error`，不崩） | `device_manager.py:884`（`open`）、`:971`（`_open_checked`，逐设备 open/异常）；`desktop/device_watchdog.py:146` 重连 | 同等隔离；我们多一层自动重连 | 实现位置：`device_manager.py:884-922`、`:971-991` |
| H5 | 设备错误要求重启应用 | `gqrx/src/applications/gqrx/mainwindow.cpp:602-611`（「reconnect … and restart gqrx」）；`:364`（仅启动时 `getDeviceList`） | `desktop/device_watchdog.py:146-166`（`_try_reconnect`：断线→`reconnecting`→恢复 `connected`） | 上游把恢复推给用户；我们自动重连 | **有意不抄**：要求重启是可用性缺陷；仅当设备被物理占用时保留「请重插」提示 |
| H6 | USB attach/detach 事件 + 补扫 | `onair/android/app/src/main/java/io/github/adswill/onair/usb/UsbRadioController.kt:68`（`rescan`）、`:104-107`（detach→`onLost`） | `device_manager.py:1087-1113` 轮询 | 事件驱动 vs 轮询 | **有意不抄**：Android USB/JNI 事件模型不适用于 Windows/SoapySDR；轮询已覆盖同一语义 |
| H7 | 设备表 + 模式枚举 + 歧义抛错 | `satdump/src-core/dsp/device/dev.h:11-21`（`DeviceInfo`）、`:30-36`（`MODE_SINGLE_RX/TX/RX_TX`）；`dev.cpp:9-31`（`getDeviceList`，>1 实例即 `throw "Got more than one device instance"`） | `device_manager.py:89-158`（`DeviceInfo`，`:139` 的 `device_key` = `driver:serial` 去重）；`hal.py:71`（能力位） | 上游按静态 mode 枚举；我们按能力位 + 运行时 `tx_capability()["verified"]` | 实现位置：`device_manager.py:89-158`（歧义同样失败）；不抄静态 mode 假设 |
| H8 | `DeviceInfo` 相等性比较 | `satdump/src-core/dsp/device/dev.h:18`（`(name == b.type)`，应为 `b.name`） | `device_manager.py:89-158` 用 `device_key`（`:139`） | 上游实现缺陷：名字与类型错位比较 | **有意不抄**（上游 bug，去重/判重会误判） |

---

## 10. 解码流水线（D）

| # | 机制 | 参考位置 | 我们对应实现 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| D1 | CCSDS 卷积+RS 解码链的质量门与统计 | `satdump/src-core/pipeline/modules/ccsds/module_ccsds_conv_concat_decoder.cpp:105-118`（`viterbi_ber_thresold`/`outsync` 参数）、`:180-196`（RS 每块 `errors[i]==-1` 即判帧无效）、`:202-213`（`viterbi_ber`/`lock`/`deframer_state` 统计） | `47427fd0` — `mbdsdr_ai/lrpt_modem.py:331` — `lock_state`；实现位置：`mbdsdr_ai/lrpt_fec.py:298-350`（跳 ASM→解扰→4 路解交织→RS→4 块全可纠才有效）；`mbdsdr_ai/lrpt_pipeline.py:357-366`（`stats["demod_lock"]`，同步失败原因直接写明载波环「已锁定/曾锁定后失锁/未锁定」与相位残差）；`mbdsdr_ai/lrpt_modem.py:321-339`（`lock_state()`：`locked`/`locked_once`/`unlock_events`/`lock_ratio`/`phase_error_avg_rad`/`symbols`，未跑过时是诚实空态）；`desktop/weather_panel.py:355` 消费该字段 | **改良后做（锁态已落地，BER 数值仍未输出）**：不抄上游的 BER 阈值丢帧（会产出不可解释的丢帧）；把软判决锁态与相位残差一路接到 UI 与失败原因，`viterbi_ber` 数值本身仍无估计 |
| D2 | Viterbi 失锁与 BER 阈值作为参数 | `satdump/.../module_ccsds_conv_concat_decoder.cpp:105-118` | `mbdsdr_ai/lrpt_fec.py:151`（整帧一次性 Viterbi） | 我们离线整帧，没有「实时失锁」概念 | **有意不抄**：批处理链引入阈值只会产生不可解释的丢帧 |
| D3 | 预暖机 + 重编码统计纠正位数 | `goestools/src/decoder/packetizer.cc:11-20`（frame prelude 预暖 Viterbi）、`:129-136`（重编码后统计纠正比特） | `lrpt_fec.py:151-190`（从同步字起整帧解码） | 我们没有 prelude 暖机，也没有「纠正位数」质量指标 | **明确不做（本轮）**，见 §17 D3（prelude 只影响首帧边缘；纠正位数无 UI 消费方） |
| D4 | 虚拟信道（VCID）路由/黑名单/填充包丢弃 | `xrit-rx/src/demuxer.py:48-111`（线程+队列、VCID 分流、填充包丢弃、未知航天器显式跳过） | `mbdsdr_ai/lrpt_pipeline.py:61-192`（`LrptE2EPipeline` 单 VCID 端到端） | 我们没有多虚拟信道分流与「未知平台」显式拒绝 | **明确不做**，见 §17 D4（产品只做 LRPT 单虚拟信道，多 VCID 无需求） |
| D5 | 全文件同步帧对齐（≥5 帧） | `noaa-apt/src/decode.rs:106-118`（同步帧不足 5 个即报错，不输出图） | `mbdsdr_ai/noaa_apt_lite.py:263-325`（`find_line_starts` 逐行互相关找同步头 + 网格锁定率） | 上游两遍扫描全文件再统一定位；我们流式逐行对齐 | **有意不抄**：整文件两遍扫描不适合实时流；逐行相关已有单测 |
| D6 | AGC→Costas→Gardner 闭环解调 | `meteor_demod/demod.c:8-12`（PLL 初始化）、`:36-40`（AGC→混频→鉴相） | `lrpt_pipeline.py:119-127` + `lrpt_modem.py`（前馈 CFO + 符号恢复） | 功能等价，路线不同；闭环 Gardner 已实验证伪（COORDINATION LRPT 队列#9） | 实现位置：`lrpt_pipeline.py:119-127`；不抄闭环结构 |
| D7 | FEC API（RS(204,188)、交织、纠错计数） | `onair/core/include/dect2/fec/fec_proto.h:13-20` | `lrpt_fec.py:246-350`；`mbdsdr_ai/dvbs2_bch.py` | 同等 RS 语义与每块纠错数；我们额外做 CCSDS 4 路解交织 | 实现位置：`lrpt_fec.py:246-350`（独立实现） |
| D8 | 分级解码器 + 失败原因计数 | `rtl_433/include/r_device.h:73`（`priority` 字段）、`:85-87`（`decode_ok`/`decode_fails[5]`）；`rtl_433/src/r_api.c:443-454`（低优先级仅在无更优事件时运行）、`:867-874`（失败原因计数） | `mbdsdr_ai/decoder_registry.py:119`（`select_by_frequency` 单选解码器） | 上游允许同频多协议竞争；我们单车道 | **有意不抄**：盲试多协议会产生误报，违反「不伪造解码结果」红线；失败计数可借（低优先） |
| D9 | GPL 上游源码作 KAT 生成器 | `dvbs2_bch_external/upstream_rx/`；`dvbs2_ldpc_external/upstream/` | `mbdsdr_ai/dvbs2_bch.py`、`dvbs2_ldpc.py`（独立实现） | 只使用测试向量，不复制实现 | **有意不抄代码**；金样在 `tests/golden/` |
| D10 | WSPR 模拟器/证据 | `wspr_audio/refsrc/wsprsim.c`；`wsjtx/` 仅样本 | `mbdsdr_ai/wspr_*`/FT8 解码 | 证据链而非机制来源 | 不适用（许可证见 §8.1） |

**解码侧的质量可见性缺口已收口一半**：D1 的锁态（`47427fd0` — `mbdsdr_ai/lrpt_modem.py:331` — `lock_state`）已从解调器接到
流水线 `stats`、同步失败原因与天气面板；Viterbi 的 **BER 数值**仍没有估计，
帧质量还只能靠同步汉明距离与每块纠错数反推——要补就得让软判决输出置信度分布，
属于改解码内核，不在本轮。

---

## 11. 卫星追踪与过境（T）

| # | 机制 | 参考位置 | 我们对应实现 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| T1 | 过境预测（AOS/LOS/TCA/maxEl） | `gpredict/src/predict-tools.c:413-421`（最小仰角取配置，0→1°）、`:129-160`（AOS 搜索）；`onair/core/src/geo/passes.cpp:248-292`（20s 扫描 + 0.5s 二分 + 黄金分割求 TCA）；`satdump/.../scheduler/passes.cpp:62-72`（AOS/LOS + 50 等分求最大仰角） | `mbdsdr_ai/orbit.py:678-706`（`_bisect_threshold`）、`:806-816`（60s 粗扫/二分细扫）、`:928-958`（`predict_passes` 入口）；`sat_tracker.py:598` 起 `next_pass` | 我们 60s 粗扫 + 2s 细扫 + 二分；OnAir 20s + 黄金分割；SatDump 50 等分且不细化 | 实现位置：`mbdsdr_ai/orbit.py:678-706`（同解）；不抄 SatDump 的 50 等分（精度低于我们的 2s 细扫） |
| T2 | 多星自动调度与冲突仲裁 | `satdump/src-core/common/tracking/scheduler/scheduler.cpp:183`（按最小仰角过滤）、`:192`（选择过境）；`scheduler/passes.cpp:146-183`（逐秒取最大仰角，旧算法 `:129-145` 已注释） | 无调度器；单星、由用户/AI 显式触发（`sat_tracker.py`） | 上游多星自动切换；我们不做自动切换 | **有意不抄**：(a) 当前无旋转器硬件；(b) 自动切换=预制流程，违反「追踪只由用户显式触发」的既定红线（COORDINATION 11-04） |
| T3 | 旋转器机械限位与过境后归位 | `gpredict/src/gtk-rot-ctrl.c:787-788`（`SAFE_AZI`/`SAFE_ELE` 夹取）、`:796-817`（地平线下归位到 AOS/LOS 方位） | `mbdsdr_ai/gimbal.py`：`set_limits()` 严格校验区间；`resolve_gimbal_target()` 统一归一化/夹取；`point_to()` 返回 requested/applied/note；扫描记录实际角度 | 上游用配置的机械限位并在地平线下归位；我们的机械限位已接线，**过境后自动归位仍未实现** | **部分对齐**：限位执行代码在 `09b53221` — `mbdsdr_ai/gimbal.py:438` — `requested_az`，待运行验收；自动归位保留为后续 |
| T4 | 旋转器通信失败关闭 | `satdump/src-core/common/tracking/rotator/rotcl_handler.h:16`（`MAX_CORRUPTED_CMD=3`）、`rotcl_handler.cpp:105-136`（连续 3 条损坏指令即停止） | `gimbal.py`：`MAX_CORRUPTED_COMMANDS=3`，非空坏 RPRT 累计，成功后清零，达阈值 `faulted` 闭锁；`reset_fault()` 显式复位 | 上游失败即停；我们连续 3 次损坏应答后闭锁，空应答/网络失败不伪装成损坏计数 | **已实现 / 待运行验收** |
| T5 | TLE 新鲜度与重试节流 | `onair/core/src/geo/passes.cpp:296-306`（`tleUpdateDue`：1 天成功间隔 / 6 小时失败重试） | `mbdsdr_ai/tle_integrity.py:264`（`def freshness`）、`:341`（`def accuracy`）；`orbit.py:781-788`（`allow_stale` + `degraded`） | 上游「到点才抓取」；我们「读取时评估并如实降级标注」，不自动抓 | 实现位置：`mbdsdr_ai/tle_integrity.py:266-274`（docstring 明写过期/失效条目仍可显示与查询，只是 `pass_eligible=False`） |
| T6 | 多普勒频移 | `gpredict/src/gtk-sat-list.c:626-631`（`-f*v/c`）；`onair/core/include/dect2/geo/passes.h:56-57`（`dopplerHz`） | `sat_tracker.py` 的多普勒修正 + `sat_passes.py` 的 `range_rate` | 同一公式；我们仅在追踪开启时下发到电台 | 实现位置：`sat_tracker.py:563-584`（多普勒修正）、`sat_passes.py:551`（`range_rate`） |
| T7 | 受晒/地影判定 | `gpredict/src/sat-vis.c:82-105`（`Sat_Eclipsed` + 晨昏门限） | `sat_illumination.py:204-303`（三态）；`sat_passes.py:441-446` | 我们三态（本影/半影/受晒）；不叠加肉眼可见门限 | 实现位置：`sat_illumination.py:204-303`；**有意不抄**可见过境判定 |
| T8 | Stellarium 卫星插件 | 本克隆无 `Satellites` 插件目录（全仓目录检索 0 命中） | — | 无过境/地影机制可对照 | 不适用（**未找到 ≠ 不存在**） |

---

## 12. 配置与持久化（C）

| # | 机制 | 参考位置 | 我们对应实现 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| C1 | 坏配置恢复 | `sdrpp/core/src/config.cpp:34-43`（解析异常→`conf=def`→立即覆盖写） | `desktop/settings.py:350-356`（先备份 `*.corrupt-时间戳` 再回默认） | 上游直接覆盖丢失原文件；我们先留证据 | 实现位置：`desktop/settings.py:350-356`；**有意不抄**其破坏性恢复 |
| C2 | 原子写 | `sdrpp/core/src/config.cpp:47-52`（直接 `ofstream` 覆盖） | `desktop/settings.py:454-462`（写 `.tmp` + `os.replace`） | 我们不做非原子写 | **有意不抄**（上游是反例） |
| C3 | 定时自动保存线程 | `sdrpp/core/src/config.cpp:82-100`（1s `try_lock` + 写盘） | `desktop/settings.py` 按需 `flush` | 上游每秒尝试写；我们变更后写 | **有意不抄**：无收益且与原子写重复 |
| C4 | 崩溃自检与配置重载提示 | `gqrx/src/applications/gqrx/mainwindow.cpp:500-521`（`crashed` 标志 + 询问是否重载配置） | 无 | 上游能识别上次非正常退出；我们没有 | **未实现**（可选项，低优先；原子写+备份已降低丢配置概率） |
| C5 | 默认值不落盘 | `gqrx/src/qtgui/dockfft.cpp:238-324`（值等于默认则 `settings->remove(key)`） | `desktop/settings.py` 全量落盘 | 上游保持配置文件最小；我们全量写 | **有意不抄**：全量写更利于单一事实源、审计与逐键迁移 |
| C6 | 版本化迁移 | `gpredict/src/sat-cfg.c:302-330`（1.1→1.4 分支重写键） | `desktop/settings.py:250-258`（`_coerce`）、`:334-338`（`migration_notes`） | 文件级版本块 vs 逐键类型迁移 | 实现位置：`desktop/settings.py:250-258`（语义等价，粒度更细） |
| C7 | 分段 JSON 配置 | `satdump/src-core/common/tracking/sat_finder/sat_finder_ui.cpp:107`（`db->get_user_json("satellite_finder")` 按模块存） | 单一 `settings.json` + schema | 上游每模块独立 blob；我们集中 | **有意不抄**：集中式更易做原子写/迁移/审计 |

---

## 13. TX 安全闸（X）

| # | 机制 | 参考位置 | 我们对应实现 | 差异一句话 | 结论 |
|---|---|---|---|---|---|
| X1 | 参考项目的 TX 能力 | `sdrpp/sink_modules/` 仅有 `audio_sink`/`network_sink` 等（无发射）；`gqrx`、`onair`、`satdump` 全仓 `transmit/ptt/interlock` 检索无命中 | — | 参考项目均为接收链，没有可对照的 TX 闸 | **不适用**（无实现可抄） |
| X2 | 人工确认 → 一次性 token → 有效期 → 审计 | 无（参考项目没有） | `mbdsdr_ai/tx_guard.py:543-597`（`arm`：TTL/动作绑定/单次）、`:599-620`（`revoke`/过期）、`:622` 起（`authorize`）、`:441-484`（审计记录）；`hal.py:721-741`（CW 路径）、`:765-779`（IQ/调制路径）均先 `authorize` 再 `write_tx` | 自研；无参考对照 | 已有，自研（本轮只登记「对照缺席」） |
| X3 | 能力声明 | `satdump/dev.h:30-36`（静态 `MODE_SINGLE_TX` 枚举） | `hal.py:139-141`（`supports_tx()` + `tx_capability()["verified"]`）；`docs/limitations-register.md:213-218`（附 E：三后端 `tx_verified=False`、未验证前不得显示「支持发射」） | 上游静态声明；我们运行时验证后才置位 | 实现位置：`hal.py:139-141`；**不抄**静态假设（避免把「声明」当「能力」） |
| X4 | 执行器安全（旋转器限位/失败关闭） | `gpredict/gtk-rot-ctrl.c:787-817`；`satdump/rotcl_handler.h:16` + `.cpp:105-136` | `gimbal.py` 配置限位 + 连续 3 次损坏 RPRT 闭锁均已接线 | 上游两套执行器保护；我们已落实限位与失败关闭 | **已实现 / 待运行验收** |
| X5 | 发射波形模拟器 | `wspr_audio/refsrc/wsprsim.c`（离线生成波形，无硬件门） | — | 模拟器不是安全机制 | **有意不抄**：不能把「能生成波形」误当「可安全发射」 |

---

## 14. 明确别学的历史包袱

| 项目 | 包袱 | 证据 | 为什么别学 |
|---|---|---|---|
| Stellarium | 消光公式在 C++ 与 GLSL 各写一份 | S4；`RefractionExtinction.cpp:35-61` + `skyengine/stars.py` 同式 | 双份数学源必然漂移；我们只保留一处并复用 `atmosphere.py` |
| SDR++ | 设备消失静默回落 `nullSource` | `source.cpp:19-33` | UI 会继续显示「在接收」但无数据，制造假阳性 |
| SDR++ | 瀑布手工裸指针 + `recursive_mutex` + 注释掉的 `vector` 方案 | `waterfall.h:250-288` | 内存与并发风险；我们已用 numpy 定长环形数组 |
| SDR++ | 非原子配置写 + 坏文件直接覆盖 | `config.cpp:34-52` | 崩溃时丢配置；我们已用 `.tmp`+`replace`+备份 |
| SDR++ | 设备只在菜单点 Refresh 时重扫 | `rtl main.cpp:117-122,394-395` | 热插拔需要用户干预；我们已后台轮询 |
| gqrx | 设备错误要求重启应用 | `mainwindow.cpp:602-611` | 把恢复成本推给用户；我们自动重连 |
| gqrx | 各 dock 分散 `QSettings` + 默认值手写 `remove` | `dockfft.cpp:238-324` | 配置面难以审计；我们集中 schema |
| SatDump | `DeviceInfo` 相等性写成 `name == b.type` | `dev.h:18` | 上游 bug，设备比较会错位 |
| SatDump | 过境最大仰角只做 50 等分采样 | `passes.cpp:62-72` | 峰值时刻误差可达分钟级；我们 2s 细扫 + 二分 |
| SatDump | 多星调度逐秒 × 全过境表扫描（旧实现还留注释） | `passes.cpp:129-183` | O(秒数×过境数)，且业务上是预制流程，我们不需要 |
| gpredict | 只做实时时间（无时间倍率/暂停/倒放） | 本文件 S14 对照 | 我们需要复盘与时间快进；已自研 `new_spacetime.py` |
| OnAir | Android USB/JNI 事件式热插拔 | `UsbRadioController.kt:68,104-107` | 平台专属，Windows/SoapySDR 不适用 |
| noaa-apt | 全文件两遍扫描同步 | `decode.rs:106-118` | 不适合实时流；我们逐行同步 |

---

## 15. 本轮可立即开工的 5 条

> 2026-12-12 注：这是 2026-11-05 批次的原始写法，「可立即开工」只反映当时状态；落地与否以 §17.1 判定表与现树为准（其中第 4 条即 S2 的大圆插值，证据见 §6 ①）。**不要照本节字面直接派活**，先按条目行号读现树。

1. **旋转器机械限位接线**（T3）：已补 `set_limits()` + `resolve_gimbal_target()`，越界命令夹取并返回原因；自动归位仍未实现。验收：越界命令被夹取且记录原因；3 个边界用例（0°/90°/超范围）通过。
2. **Viterbi 质量统计**（D1）：`lrpt_fec.py` 增加可选 BER/失锁/定界状态，进 `E2EResult`；不改解码输出。验收：同一 IQ 样本解码结果逐字节不变，新增字段可读；无样本时显式 `None`。
3. **旋转器损坏指令失败关闭**（T4）：连续 3 条无效响应即 `stop()` 并置错误态。验收：注入 3 条损坏响应后不再下发指令；恢复需显式重连。
4. **goto 大圆插值**（S2）：起点/目标单位向量 slerp，az/alt 仅重投影。验收：过天顶用例无跳变；现有飞行时长/OutCubic 语义不变。
5. **纠正位质量指标**（D3）：对齐 goestools 的「重编码统计纠正位数」，作为 D1 的补充字段。验收：已知无误码样本纠正位=0；注入 N 位错误后计数与注入一致（±1）。

> 下一批（不进本轮）：D4 VCID 路由、C4 崩溃自检、P11 多频段气泡、S6 标签淡入淡出、X3 能力声明 UI 复核。

---

## 16. 本轮验证边界

- 许可证均以仓库内 `LICENSE/COPYING` 首段为准；`openngc` 本地无许可证文件，按其上游 README 记为 CC-BY-SA-4.0；`wsjtx`、`wspr_audio` 目录内无许可证文件，按上游 WSJT-X 推断为 GPL-3.0（**推断，未验证**）。
- `stellarium` 本克隆无卫星插件目录：结论是「本克隆未找到」，不代表上游没有。
- TX 的「无命中」是限定目录的文本检索结果（`sdrpp/`、`gqrx/`、`onair/`、`satdump/`），不代表这些项目在所有分支都没有发射能力。
- 本轮只读参考源码与自家代码，未运行任何测试；表中「实现位置」只表示代码位置与语义可对照，不是行为等价证明。

---

## 17. 「照着做，还是不做」判定表（2026-11-06）

> 判定口径：**逐条裁决**，不写「整体一致」。
> - 「我们现状」的提交号是**行级 blame**（`git blame -L n,n -- 文件` 的首个提交），表示当前这一行由该提交引入或最后改写，不等于该机制的最初引入提交。
> - 「决定」三态：**照做**（机制已按参考思路实现，保持）／**改良后做**（路线不同或只落一半，已实现或已排给某条线）／**明确不做**（给理由与可追踪的挂账/验收门）。
> - 本表是裁决，**覆盖 §15 的候选清单**：S2、D1、D3 从「建议开工」改为「明确不做（本轮）」，理由写在对应行。

### 17.1 主表：§8–§16 共 53 条

#### 天空 / 星图（S1–S14）

| 机制 | 参考做法（文件:符号） | 我们现状（提交号 + 位置 / 缺什么） | 决定与动作 |
|---|---|---|---|
| S1 摄像机锁定 | `StelMovementMgr.cpp:319-321`（`flagLockEquPos`）；`navigation.c:87-109`（slerp） | 实现位置：`desktop/rf_sky_view.py:1351-1359` 锁定态、`:1464-1467` 33ms tick、`:1605-1606` 重算并指数趋近 | **照做**（保持） |
| S2 goto 大圆插值 | `StelMovementMgr.cpp:1482-1527`（aim 向量 + 统一 speed）；`navigation.c:44-82`（smoothstep） | 未做：`sky_interaction.py:108-140` 仍是 az 最短弧 + alt 线性 | **明确不做（本轮）**：相机锁定路径每 tick 重算目标，goto 多为短时过渡；改 slerp 会改 160° 全天投影截图基线（`944d8b66`），近天顶又无夹具 |
| S3 天顶/天底奇异 | `StelMovementMgr.cpp:1494-1521`（从 up 向量解 az、起点 alt 退 1e-4°） | 未做：`sky_interaction.py:171-175` 只夹 alt | **明确不做**：极点 az 无物理意义且目标在 FOV 外；与 S2 同批才会做 |
| S4 消光公式 | `RefractionExtinction.cpp`（35-61）（Rozenberg / Young） | `179ce20d` — `mbdsdr_ai/skyengine/stars.py:199` — `computeRCMag`；实现位置：`mbdsdr_ai/skyengine/stars.py:196-207` 用 `k/sin(alt)`，`mbdsdr_ai/atmosphere.py:170-190` 另有 Kasten-Young，渲染未用 | **明确不做（本轮）**：10° 以上差异 <0.03 mag，5° 约 0.2 mag 且被 3.5 等截断吸收；并轨要改截图基线，观测上不可见 |
| S5 大气折射 | `RefractionExtinction.cpp:64-101` | 未做：`celestial_geometry.py:402-405` 无折射 | **明确不做**：跟踪/指向必须真高度；绘制加折射会让点亮判定与跟踪口径分叉，`test_refraction.py` 已 pin 公式 |
| S6 标签避让 | `labels.c:128-145`（面积阈值）、`:162-198`（淡入+掩星即隐） | 实现位置：`desktop/rf_sky_view.py:357-376` 二维布尔剔除、`:3288-3318` 集中 flush；无面积阈值/淡入 | **明确不做**：布尔剔除已保证不重叠；淡入会让无头截图出现中间态，破坏像素回归 |
| S7 标签优先级 | `labels.c:136-154`（priority + 远近排序） | 实现位置：`desktop/rf_sky_view.py:3147-3150` 按星等/类型分级 | **明确不做**：现有分级已覆盖遮挡优先级，引入 priority 字段要重标全部标签 |
| S8 星等→半径/亮度 | `StelSkyDrawer.cpp:403-417`（<0.3px 丢弃、1.2px 防闪） | 实现位置：`mbdsdr_ai/skyengine/stars.py:150-187` | **照做**（保持） |
| S9 视大小符号 | `Planet.cpp:3904`（`screenRd = angularRadius * pixelPerRad`） | 实现位置：`desktop/rf_sky_view.py:4093-4116`、`:4177` | **照做**（保持） |
| S10 地平线/地景 | `Landscape.cpp:1030-1046`（ground/decor/fog 顺序） | 实现位置：`desktop/rf_sky_view.py:2014-2025` 地景 alpha | **照做**（保持；不抄全景贴图/fog） |
| S11 脚本化导览 | `messier_marathon.ssc:27-51`；`StelScriptMgr.cpp:927-936` | 内核 `mbdsdr_ai/sky_tour.py`（严格校验 `mbdsdr.sky-tour/1`，五类步骤确定性执行/定位，可暂停/取消）、只读 `scripts/sky_tour.py`、桌面 `desktop/sky_tour_dialog.py`（播放/暂停/停止/步骤定位，关闭恢复原时刻与倍率）均已入库；用例 `tests/test_sky_tour_cli.py`、`tests/test_sky_tour_dialog.py`、`mbdsdr_ai/tests/test_sky_tour.py`（2026-12-11 复跑 **24 passed**）。来历：2026-12 云端大合并带入，`git log -S TourTarget` 只命中该合并、无单笔功能提交，故不写四元组 | **改判（早先「明确不做」已不成立）**：产品把它做成数据驱动的「观测会话」，保留可中断/可回放；仍不引入脚本引擎（扩攻击面与维护面） |
| S12 卫星地影 | `sat-vis.c:82-105`（`Sat_Eclipsed` + 晨昏门限） | 实现位置：`mbdsdr_ai/sat_illumination.py:204-303`；`mbdsdr_ai/sat_passes.py:441-446` | **照做**（保持；不叠加肉眼可见门限，见 T7） |
| S13 卫星 az/el 极图 | `gtk-polar-view.c:202-246`（`r*(1-el/90)` + 方向枚举） | 实现位置：`desktop/rf_sky_view.py:2841` 兼容接口；主视图走投影 | **明确不做主视图**：投影已够；只有「方向枚举」可给小部件，当前无该部件 |
| S14 时间倍率/暂停/倒放 | `StelCore.cpp:1386-1413` | 实现位置：`mbdsdr_ai/new_spacetime.py:160-209` | **照做**（保持） |

#### 频谱 / 瀑布（P16）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| P16 瀑布环形缓冲 | `sdrpp/core/src/gui/widgets/waterfall.cpp:611-616`（`(i+current)%height`）；`waterfall.h:284-288`（裸指针+`recursive_mutex`） | 实现位置：`desktop/spectrum_widget.py:239-243`（`_wf_buf/_wf_head/_wf_count`）、`:302-346` 回看与深度重建 | **照做**（保持；不抄裸指针/递归锁，见 §14） |

#### 设备抽象与热插拔（H1–H8）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| H1 统一信号源注册表 | `sdrpp/core/src/signal_path/source.h:9-31`；`source.cpp:10-60` | 实现位置：`mbdsdr_ai/device_manager.py:687`、`:846`、`:884`；`mbdsdr_ai/hal.py:71` 能力位 | **照做**（保持；不抄全局单例选择） |
| H2 注销回落空源 | `source.cpp:19-33`（`nullSource`） | 实现位置（相反策略）：`mbdsdr_ai/device_manager.py:884` 抛错；`desktop/device_watchdog.py:66`（`DeviceWatchdog`，重连 `:146`） | **明确不做**：空源会让 UI 显示「在接收」而实际无数据，是假阳性 |
| H3 设备枚举/刷新 | `rtl_sdr_source/src/main.cpp`（117-122）手动 `refresh`、（394-395）按钮 | `d4ebd5bf` — `mbdsdr_ai/device_manager.py:1087` — `start_monitor`；实现位置：`mbdsdr_ai/device_manager.py:1087-1113` 2s 轮询；`desktop/` 对 `start_monitor` 引用 0 处 | **改良后做**：库层保留轮询；桌面接线见 `docs/limitations-register.md:582`（附 N 的 L48，已接入），验收门 `tests/test_desktop_hotplug_autorecovery.py:884`（`test_main_window_auto_recovers_after_replug`）已去掉 xfail |
| H4 单设备打开失败隔离 | `rtl main.cpp:185-195`（失败仅 `flog::error`） | 实现位置：`mbdsdr_ai/device_manager.py:884-922`、`:971-991` 逐设备异常 | **照做**（保持） |
| H5 设备错误要求重启 | `gqrx/src/applications/gqrx/mainwindow.cpp:602-611`、`:364` | 实现位置（相反策略）：`desktop/device_watchdog.py:146`（`_try_reconnect`）自动重连 | **明确不做**：把恢复推给用户是可用性缺陷 |
| H6 USB 事件式热插拔 | `UsbRadioController.kt:68`、`:104-107` | 实现位置（替代）：`mbdsdr_ai/device_manager.py:1087-1113` 轮询 | **明确不做**：Android USB/JNI 事件模型不适用 Windows/SoapySDR |
| H7 设备表 + 歧义抛错 | `satdump/.../dev.h:11-21`、`:30-36`；`dev.cpp:9-31`（>1 实例即 throw） | 实现位置：`mbdsdr_ai/device_manager.py:89-158`（`device_key=driver:serial`，`:139`）；`mbdsdr_ai/hal.py:71` | **照做**（保持；不抄静态 mode） |
| H8 `DeviceInfo` 相等性 | `dev.h:18`（`name == b.type`） | 未做（也不做）：`device_manager.py:89-158` 用 `device_key`（`:139`） | **明确不做**：上游实现缺陷，去重会错位 |

#### 解码流水线（D1–D10）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| D1 CCSDS 质量门 + BER/锁态 | `module_ccsds_conv_concat_decoder.cpp`（105-118）、（180-196）、（202-213） | `7d04a3de` — `mbdsdr_ai/lrpt_fec.py:298` — `decode_cadu`；实现位置：`mbdsdr_ai/lrpt_fec.py:298-350`；`mbdsdr_ai/lrpt_pipeline.py:37-45` 只有 `sync_hamming/rs_errors`，无 BER/锁态 | **明确不做（本轮）**：批处理离线链没有实时失锁消费点；现有两字段已够解释失败；加字段要同时改 E2E 契约与 UI，收益只在离线诊断（推翻 §15 第 2 条） |
| D2 Viterbi 失锁阈值参数 | 同文件 `:105-118` | `lrpt_fec.py:151` 整帧一次性 Viterbi | **明确不做**：批处理引入阈值只会产生不可解释的丢帧 |
| D3 预暖机 + 纠正位数 | `goestools/src/decoder/packetizer.cc:11-20`、`:129-136` | `lrpt_fec.py:151-190` 从同步字起整帧；无纠正位统计 | **明确不做**：prelude 只影响首帧边缘；纠正位数可由 `rs_errors` 推导，无 UI 消费方（推翻 §15 第 5 条） |
| D4 VCID 路由/黑名单/填充包 | `xrit-rx/src/demuxer.py:48-111` | 未做：`lrpt_pipeline.py:48-165` 单 VCID 端到端 | **明确不做**：产品只做 LRPT 单虚拟信道，多 VCID 无需求 |
| D5 全文件同步对齐 | `noaa-apt/src/decode.rs:106-118`（≥5 帧） | 实现位置（替代）：`mbdsdr_ai/noaa_apt_lite.py:263-325`（`find_line_starts` 逐行互相关找同步头 + 网格锁定率） | **明确不做**（两遍扫描）：整文件两遍不适合实时流；逐行已有单测 |
| D6 AGC→Costas→Gardner 闭环 | `meteor_demod/demod.c`（8-12）、（36-40） | `560f6564` — `mbdsdr_ai/lrpt_pipeline.py:146` — `_estimate_cfo_4thpower`（基准 `560f6564`）；实现位置：`mbdsdr_ai/lrpt_pipeline.py:144-152` 前馈 CFO + 符号恢复 | **改良后做**（已落地）：闭环 Gardner 已实验证伪（COORDINATION LRPT 队列 #9） |
| D7 FEC API（RS(204,188)） | `onair/.../fec_proto.h:13-20` | 实现位置：`mbdsdr_ai/lrpt_fec.py:246-350`；另做 CCSDS 4 路解交织 | **照做**（保持） |
| D8 分级解码器 + 失败计数 | `rtl_433/include/r_device.h:73`、`:85-87`；`r_api.c:443-454`、`:867-874` | 实现位置（替代）：`mbdsdr_ai/decoder_registry.py:119` 单车道选择 | **明确不做**（多协议竞争）：盲试会误报，违反「不伪造解码结果」；失败计数可低优先再借 |
| D9 GPL 上游作 KAT 生成器 | `dvbs2_bch_external/upstream_rx/`、`dvbs2_ldpc_external/upstream/` | 独立实现 `mbdsdr_ai/dvbs2_bch.py`、`dvbs2_ldpc.py`；金样 `tests/golden/` | **明确不做**（复制代码）：只对拍向量，见 §17.3 |
| D10 WSPR 模拟器/证据 | `wspr_audio/refsrc/wsprsim.c`；`wsjtx/` 样本 | 证据链 | **不适用**（非机制来源） |

#### 卫星追踪与过境（T1–T8）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| T1 过境预测 | `gpredict/predict-tools.c:413-421`；`onair/.../passes.cpp:248-292`；`satdump/.../passes.cpp:62-72`（50 等分） | 实现位置：`mbdsdr_ai/orbit.py:678-706` 二分、`:806-816` 60s 粗扫/2s 细扫；`mbdsdr_ai/sat_tracker.py:845`（`doppler_hz` 落条目） | **照做**（保持；不抄 50 等分，精度低于 2s 细扫） |
| T2 多星自动调度 | `scheduler.cpp:183`、`:192`；`passes.cpp:146-183` | 未做（有意）：无调度器，单星显式触发 | **明确不做**：无旋转器硬件；自动切换违反「追踪只由用户显式触发」（COORDINATION 11-04） |
| T3 旋转器机械限位/归位 | `gtk-rot-ctrl.c:787-788`（`SAFE_AZI/ELE`）、`:796-817`（地平线下归位） | `09b53221` — `mbdsdr_ai/gimbal.py:446` — `requested_az`；实现位置：`mbdsdr_ai/gimbal.py:82-85`（`az_min/az_max/el_min/el_max` 默认值）、`:107-147`（`resolve_gimbal_target` 按 status 限位夹取并把「已夹到/已归一」写进 note）、`:410-424`（`set_limits` 校验 `0<=az_min<az_max<=360`、`0<=el_min<el_max<=90`）；用例 `mbdsdr_ai/tests/test_gimbal_limits.py`（14 passed，2026-12-11 复跑）；`RotctldClient.set_position` 仍保留 el 0–90 的协议级兜底 | **改良后做（限位已落地，自动归位未做）**：越界命令一律夹取并回原因，不再硬编码 0–90；`gtk-rot-ctrl.c:796-817` 的「地平线下归位」不做——无真机、且跟踪只由用户显式触发（COORDINATION 11-04） |
| T4 旋转器失败关闭 | `satdump/.../rotcl_handler.h:16`（`MAX_CORRUPTED_CMD=3`）、`.cpp:105-136` | `1b39269f` — `mbdsdr_ai/gimbal.py:248` — `_reply_ok`（严格只认 `RPRT 0`，坏应答才进损坏计数）；实现位置：`mbdsdr_ai/gimbal.py:37`（阈值 3）、`:214-228`（`_record_rprt` 累计 + 闭锁）、`:230-234`（`reset_fault`）；用例 `mbdsdr_ai/tests/test_rotctld_fault_latch.py`（4 passed，2026-12-11 复跑） | **改良后做（已落地）**：连续 3 条**损坏/被拒**应答即闭锁，`set_position`/`stop`/`get_position` 一律拒发，恢复需显式 `reset_fault()`；空应答与连接失败不计入损坏（留在网络错误语义里，不冒充协议损坏） |
| T5 TLE 新鲜度/重试 | `onair/.../passes.cpp`（296-306）（1 天/6 小时） | `f7f1d278` — `mbdsdr_ai/tle_integrity.py:185` — `CatalogEntry`（基准 `f7f1d278`，该行 blame）；实现位置：`mbdsdr_ai/tle_integrity.py:264`（`freshness`）、`:327`；`mbdsdr_ai/orbit.py:781-788` 显式降级 | **改良后做**（已落地）：不自动抓，读取时评估并如实降级（不隐藏过期 TLE） |
| T6 多普勒频移 | `gtk-sat-list.c:626-631`；`onair/.../passes.h:56-57` | 实现位置：`mbdsdr_ai/sat_tracker.py:583-584`（`doppler_hz`） | **照做**（保持） |
| T7 受晒/地影 | `sat-vis.c`（82-105） | `3fc46b98` — `mbdsdr_ai/sat_illumination.py:238` — `evaluate_illumination`（基准 `3fc46b98`）；实现位置：`mbdsdr_ai/sat_illumination.py:204-303`；`mbdsdr_ai/sat_passes.py:441-446`；行为：三态（本影/半影/受晒） | **改良后做**（已落地）：不叠加肉眼可见门限 |
| T8 Stellarium 卫星插件 | 本克隆无 `Satellites` 目录（全仓 0 命中） | — | **不适用**（未找到 ≠ 不存在） |

#### 配置与持久化（C1–C7）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| C1 坏配置恢复 | `sdrpp/core/src/config.cpp`（34-43）（直接覆盖写默认） | `a96c010f` — `desktop/settings.py:304` — `os.replace(path, backup)`（基准 `a96c010f`）；实现位置：`desktop/settings.py:304` 先备份 `*.corrupt-时间戳` | **改良后做**（已落地）：先留证据再回默认 |
| C2 原子写 | `config.cpp`（47-52）（`ofstream` 直接覆盖） | `357076eb` — `desktop/settings.py:737` — `_write_to_disk`（基准 `357076eb`，该行 blame）；实现位置：`desktop/settings.py:737-800`（`tmp_path = ...pid...tmp` + `os.replace(tmp_path, self._path)`） | **改良后做**（已落地；上游是反例） |
| C3 定时自动保存线程 | `config.cpp:82-100`（1s `try_lock` + 写） | 按需 `flush` | **明确不做**：无收益且与原子写重复 |
| C4 崩溃自检/配置重载提示 | `gqrx/.../mainwindow.cpp:500-521`（`crashed` 标志） | 未做 | **明确不做**：原子写+备份已降低丢配置概率；崩溃标记无法区分断电/强杀，误报成本高于收益 |
| C5 默认值不落盘 | `gqrx/.../dockfft.cpp:238-324`（等于默认就 `remove(key)`） | 全量落盘 | **明确不做**：全量写是单一事实源，利于审计与逐键迁移 |
| C6 版本化迁移 | `gpredict/src/sat-cfg.c`（302-330）（1.1→1.4 重写键） | `605e89da` — `desktop/settings.py:361` — `migration_notes`（基准 `605e89da`）；实现位置：`desktop/settings.py:253`（`_coerce`）、`:361`（`migration_notes`） | **改良后做**（已落地）：逐键迁移，粒度比文件级版本块更细 |
| C7 分段 JSON 配置 | `satdump/.../sat_finder_ui.cpp:107`（按模块 `get_user_json`） | 单一 `settings.json` | **明确不做**：集中式更易原子写/迁移/审计 |

#### TX 安全闸（X1–X5）

| 机制 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| X1 参考项目 TX 能力 | `sdrpp/sink_modules/` 无发射；`gqrx`/`onair`/`satdump` 检索 `transmit/ptt/interlock` 无命中 | — | **不适用**（无对照可抄） |
| X2 人工确认→一次性 token→审计 | 无参考实现 | `440424b9` — `mbdsdr_ai/tx_guard.py:520` — `ttl_s`（基准 `440424b9`）；实现位置：`mbdsdr_ai/tx_guard.py:543-597`（`arm`）、`:599-620`（`revoke`）、`:622`（`authorize`）、`:441-484`（审计）；`mbdsdr_ai/hal.py:721-741`、`:765-779` 先 `authorize` 再 `write_tx` | **照做**（自研，已落地；无许可涉入） |
| X3 能力声明 | `satdump/dev.h`（30-36）（静态 `MODE_SINGLE_TX`） | `1869648b` — `mbdsdr_ai/hal.py:461` — `supports_tx`（基准 `1869648b`）；实现位置：`mbdsdr_ai/hal.py:139-141`（`supports_tx()` + `tx_capability()["verified"]`）；行为：运行时验证后才置位 | **改良后做**（已落地）：运行时验证后才置位，不把声明当能力 |
| X4 执行器安全 | `gtk-rot-ctrl.c:787-817`；`rotcl_handler.h:16` + `.cpp:105-136` | `1b39269f` — `mbdsdr_ai/gimbal.py:248` — `_reply_ok`；已接线：机械限位走 `resolve_gimbal_target()` + `set_limits()` 严格校验（§11 T3）；连续 3 条损坏应答闭锁 + `reset_fault()` 显式恢复（§11 T4）；`RotctldClient.set_position` 另保留 el 0–90 协议级兜底 | **改良后做（已落地）**：限位与失败关闭都在，缺的是真机/模拟旋转器上的运行验收 |
| X5 发射波形模拟器 | `wspr_audio/refsrc/wsprsim.c`（离线生成，无硬件门） | — | **明确不做**：模拟器不是安全机制，不能把「能生成波形」当「可安全发射」 |

### 17.2 五项重点补充核验（不计入 53 条）

| 重点项 | 参考做法 | 我们现状 | 决定与动作 |
|---|---|---|---|
| 热插拔自动发现与恢复 | `rtl main.cpp:117-122,394-395` 手动刷新；`UsbRadioController.kt:68,104-107` 事件 | `2b69e3df` — `desktop/main_window.py:13765` — `_on_device_unplugged`；库层 `device_manager.py:608-640` 2s 轮询；桌面已把 `device_panel.device_unplugged/device_plugged` 接进主窗（`:13647`），拔出拆旧连接并按次数排定重试、插回立即重连；用例 `tests/test_desktop_hotplug_autorecovery.py`（39 passed，2026-12-11 复跑，**无 xfail**） | **改良后做（已落地）**：离线模式与用户显式断开仍优先，后台不偷偷开硬件；仍缺 USB 级拔插真机目验（本沙箱无设备） |
| 频谱显示与检测的职责划分 | `cpp/src/dsp/peak_detector.cpp:30-32,40-41,49-61` 检测；`cpp/src/ui/spectrum_display.cpp:1129-1164` 成熟/保持/显示 | Python 把检测+成熟+显示集中在 `desktop/spectrum_widget.py:879`（`_detect_peak_bins`）、`:795-835`（`advance_peak_tracks` 成熟/遗忘）、`:2388`（`_draw_peaks`）；两边 **8 条定义差异**见 `docs/parameter-unification.md:560-573` | **明确不做（本线）**：另一条线在改 `peak_detector.cpp` / `spectrum_widget.py` 的说法已过期——C++ 侧最后一次改动是 `dd72ba1c`（2026-11-06），本工作树无在途改动；30 条单条判定已记在 `docs/parameter-unification.md` D.7（完整定义链 30/30、本地极大子定义 4/30，剩余差异归因为宽通道合并 + 跟踪保持）。本线仍只登记口径，不改 Python 显示路径 |
| 卫星过境缓存与刷新 | gpredict 只实时时间；onair `passes.cpp`（296-306）到点抓取 | `8d3ea22c` — `desktop/rf_sky_view.py:11563` — `PASS_REFRESH_SIM_S`（基准 `8d3ea22c`）；实现位置：`desktop/rf_sky_view.py:11934-11937`（`PASS_REFRESH_SIM_S` 模拟时间差 + `PASS_REFRESH_WALL_S` 墙钟下限）；`e6ff34bd` → `desktop/new_spacetime_panel.py:602-617` 手动刷新+重入锁 | **改良后做**（已落地）：不抄「每次重算」也不抄「只实时」，保留双时间基准防快转跳帧 |
| 错误呈现与日志分级 | satdump `flog`、gqrx `qDebug` 分级输出 | 呈现已落地：`90813ad0` → `desktop/error_remedy.py:45`（`REMEDY_BY_CODE` 的守卫不变式：`mapping_gaps()` 非空即红；映射表在 `:42`、`def mapping_gaps` 在 `:127`，基准 `7f91c6d3`）；日志已补基础设施：`33f3b1d7` → `desktop/logging_setup.py:configure_logging`、`desktop/main.py:main` 启动时按 `config_schema.py:log_level` 初始化 | **改良后做（已落地 `33f3b1d7`）**：默认 INFO、可切 DEBUG，重启生效；导入无副作用（不建 handler、不写文件） |
| 配置/书签存储格式与迁移 | gpredict `sat-cfg.c`（302-330） 版本块；satdump 模块分段 JSON | `33f3b1d7` — `mbdsdr_ai/frequency_manager_v2.py:210` — `UnsupportedBookmarkVersion`；实现位置：`mbdsdr_ai/frequency_manager_v2.py:92`（类）、`:210`（`raise`）；行为：缺失按 v1 语义读并补写 2，`!=2` 拒绝且不改写；产品书签仍走 `mbdsdr_ai/frequency_manager.py:205,216`（`~/.mbdsdr/bookmarks.json`，无版本字段、原子写） | **改良后做**（已落地 `33f3b1d7`）：`UnsupportedBookmarkVersion` + `logger.error`，测试 `tests/test_frequency_manager_v2.py:107,125`；v2 接线仍未启用 |

> 取证格式：B 类行（完成/量纲断言）以 `hash` — `path:line` — `字面量` 开头；四元组的 `path:line` 只指本方实现位置，参考列的仓外引用写作 `文件（行号）`，不与取证目标混淆。A 类行（位置/对照）只写「实现位置：`文件:行号`」，不写完成态谓词。

### 17.3 计数与许可复核

- **照做 14 条**：S1、S8、S9、S10、S12、S14、P16、H1、H4、H7、D7、T1、T6、X2。
- **改良后做 11 条**：H3、D6、T3、T4、T5、T7、C1、C2、C6、X3、X4。
- **明确不做 27 条**：S2、S3、S4、S5、S6、S7、S13、H2、H5、H6、H8、D1、D2、D3、D4、D5、D8、D9、D10、T2、T8、C3、C4、C5、C7、X1、X5。
  - S11 已于 2026-12 落实为数据驱动的观测会话，从本条移出（见 §17 S11）。
  - D1 在本条只指「不抄 BER 阈值丢帧」；锁态统计不在本条范围内，见 §10 D1。
- 合计 **14 + 11 + 28 = 53**；另有 §17.2 五项重点补充核验，计数单列。
- **许可复核**：14 条「照做」与 11 条「改良」均**只借鉴思路，无代码复制**；`stellarium`(GPL-2.0)、`stellarium-web-engine`(AGPL-3.0)、`sdrpp`/`gqrx`/`satdump`/`onair`/`noaa-apt`(GPL-3.0)、`gpredict`/`rtl_433`(GPL-2.0) 未复制任何源码、注释、常量表、数据或着色器；`goestools`(BSD-2) 亦未复制。D9 仅用 GPL 上游生成 KAT 向量（`tests/golden/`），实现独立。本轮无新增复制，`LICENSING.md` §7 约束表不变；若将来由「照做」改为「复制代码」，先按 §7 判定并登记 `NOTICE.md`。
