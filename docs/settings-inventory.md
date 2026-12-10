# 设置与配置盘点（settings-inventory）

> 本篇结论未经 commit 取证，引用前须复核（判据见 `scripts/verify_claims.py`；补齐四元组 `<结论> — <hash> — <path>:<line> — <改动后字面量>` 后可摘除本行）。

> 取证时间：2026-11-05。范围：`desktop/` 桌面端 + `mbdsdr_ai/config.py`。
> 本文件是"设置与配置架构线"的交付证据；所有行号以当前工作区为准（主窗口正在被
> 另一条线改动，行号可能小幅漂移，已尽量同时给出常量名/键名）。

## 0. 结论（先给数字）

| 项 | 数量 | 说明 |
|---|---|---|
| 盘点的配置/持久化入口 | **6 处** | DesktopSettings、gui_config、AI config、QSettings、layout_store、bookmarks |
| 盘点出的"硬编码但用户会想改"条目 | **39 条** | 见 §3 清单（2026-11-28 新增 #38 SDR 自动恢复、#39 最大重试次数） |
| 其中已暴露到设置面板 | **33 条** | 当前 schema 共 44 个 exposed 项：35 个 settings、7 个 ai_config、2 个 gui_config |
| 判定锁死、不暴露 | **6 类** | 理由见 §4（不是偷懒，每条都有具体消费点缺失或双入口风险） |
| schema 总条目 | **58** | 44 暴露 + 14 内部键 |
| 设置面板新增测试 | **116 个**（当时快照；2026-11-13 于 `97fc5fc8` 复跑为 136） | `tests/test_settings_schema.py` 2026-11-13 复跑 **136 passed**（含 10 对联动提示钉扎 + 14 项手改 JSON 非法值矩阵 + 5 项内部键消费端实测 + 6 项 demod_mode 枚举收口 + 39 项全枚举覆盖：13 个枚举 × 归一/合法值/落盘读回） |
| 相关回归 | **96 + 29 个** | 配置/主题/布局/触屏/i18n 96；三栏与面板集成 29 |

**接手时的现状（已在本轮修复，记录备查）**：用户点"设置"当时**不是空面板，而是只有
一个"服务设置"页签**——2 个开关（远程控制 TCP、Web 服务）+ 2 个端口输入框。
主题与触屏只藏在"视图"菜单，语言只有配置文件，观测站坐标、频谱偏好、AI 参数、
星象仪气象参数全都没有 UI。用户的抱怨成立。现在设置面板已有 7 个分组，
详见 §1 与 §5。

## 1. 现状取证：点"设置"到底能看到什么

| 交互项 | 位置 | 写哪个 key | 行为 |
|---|---|---|---|
| 启用远程控制（TCP） | `desktop/settings_panel.py` 服务页签 | `desktop_settings.json: rc_enabled` | 启动/停止 `RemoteControl` |
| 远程控制端口 | 同上 | `rc_port` | 改端口需重启该服务 |
| 启用 Web 服务 | 同上 | `web_enabled` | 启动/停止 `WebServer` |
| Web 服务端口 | 同上 | `web_port` | 同上 |
| （新增）恢复本组默认 | 同上 | 4 个键 | 回 schema 默认并停服务 |
| 主题 | "视图"菜单，不在设置页 | `theme` | 即时换主题 |
| 触屏适配 | "视图"菜单，不在设置页 | `touch_mode` | 即时 |
| 瀑布显示 | 频谱工具栏 | `show_waterfall` | 即时 |
| FFT/窗/平均/调色板/峰值阈值 | 频谱工具栏 | **不持久化** | 每次启动回硬编码 |
| 星象仪图层 | 星象仪底栏 | **不持久化** | 会话态 |
| 观测站坐标 | **无 UI**，只能手改 `gui_config.json` | `observer_lat/lon` | 启动读回 |
| 界面语言 | **无 UI**，只能手改 `desktop_settings.json` | `ui_language` | 启动安装翻译器 |
| AI 温度/top_p/上下文/超时 | **无 UI**，只能手改 `~/.mbdsdr/config.json` | `temperature` 等 | 下次建 agent 生效 |
| （新增）光害等级 Bortle | 设置 → 星象仪 | `bortle` | 即时 `set_bortle`，可见星数随之变化 |
| （新增）录音目录 | 设置 → 存储与日志 | `record_dir` | 写入后只影响新录音；可选/打开目录 |

## 2. 六处存储：谁管什么

| # | 文件 / 类 | 负责键 | 谁读 | 谁写 | schema | 默认值唯一来源 | 损坏时 |
|---|---|---|---|---|---|---|---|
| 1 | `~/.mbdsdr/desktop_settings.json` / `DesktopSettings` | 频率、增益、解调、带宽、采样率、呼号、GNSS、AGC、音量、瀑布、主题、触屏、4 个服务键、语言、形态 + 本次新增 11 个频谱/星象仪键 | `main_window`、`spectrum_widget`、`settings_panel` | `main_window`、`settings_panel`、`settings.py` 防抖写 | **有**（`config_schema.py`） | `config_schema.defaults("settings")` | 备份 `*.corrupt-时间戳` + 回默认 + `last_error` 可见 |
| 2 | `~/.mbdsdr/gui_config.json` | 观测站经纬度、窗口几何之外的 GUI 手工项 | `main_window._load_gui_config` | `main_window._save_gui_config` | 部分（经纬度已进 schema） | schema 默认 `None` | 既有 `*.corrupt-时间戳` + 原子写 |
| 3 | `~/.mbdsdr/config.json` / `mbdsdr_ai/config.py` | api_key、base_url、model、temperature、top_p、timeout、上下文/输出上限 | `AgentConfig` / AI 面板 | AI 面板、`save_config`、设置面板 | 部分（5 个采样键已进 schema） | `mbdsdr_ai/config.py DEFAULT_CONFIG` | AI 面板既有处理；设置面板读坏时备份并提示 |
| 4 | `QSettings("MBDSDR","Desktop")` | 窗口几何、停靠状态 | `main_window._restore_window_state` | `_save_window_state` | 否 | Qt 自身 | Qt 忽略坏值 |
| 5 | `%APPDATA%/MBDSDR/layouts.json` / `LayoutStore` | 用户自定义布局预设 | `LayoutStore` | `LayoutStore.save_preset` | 否 | 无（预设是用户数据，不是设置） | 既有 JSON 容错 |
| 6 | `~/.mbdsdr/bookmarks.json` / `BookmarkManager` | 用户书签/频率库 | 频率管理器 | `BookmarkManager.save` | 否 | 无（用户数据） | 既有容错 |

> 说明：`QSettings` 只做窗口几何，不承担"用户偏好"；`layouts.json` 与
> `bookmarks.json` 是**用户数据**而非默认值型配置，因此没有纳入 schema，
> 也不应出现在"设置"面板（放进去会把"数据"和"配置"混淆）。

## 3. 硬编码清单（39 条）

"现在在哪定义"一列给出当前证据；"改动方式"区分"改配置即可"与"要动消费代码"。

> 证据等级 E4：本段数字未验证，引用前须复核（判据见 docs/evidence-standard.md）。

| # | 用户会想改的东西 | 现在在哪定义 | 现在能改吗 | 结论 |
|---|---|---|---|---|
| 1 | 观测站纬度 | `main_window.py:447` 初始 None；`:7768` 读 gui_config | 只能手改 JSON | **暴露** `observer_lat` |
| 2 | 观测站经度 | 同上 `:7769` | 只能手改 JSON | **暴露** `observer_lon` |
| 3 | 界面语言 | 旧 `settings.py` `ui_language="zh"` | 只能手改 JSON | **暴露**，标注重启 |
| 4 | FFT 点数 | `spectrum_widget.py:151` 2048 | 工具栏即时，不持久 | **暴露** `fft_size` |
| 5 | 窗函数 | `spectrum_widget.py:150` Nuttall | 工具栏即时，不持久 | **暴露** `fft_window` |
| 6 | 平均帧数 | `spectrum_widget.py:152` 1 | 工具栏即时，不持久 | **暴露** `fft_avg_frames` |
| 7 | 瀑布配色 | `spectrum_widget.py` 第 0 项「SDR++ 经典」 | 工具栏即时，不持久 | **暴露** `waterfall_palette` |
| 8 | 峰值阈值 | `spectrum_widget.py:859` 6.0 dB | 工具栏即时，不持久 | **暴露** `peak_threshold_db` |
| 9 | 显示峰值 | `spectrum_widget.py:858` True | 工具栏即时，不持久 | **暴露** `show_peaks` |
| 10 | 瀑布平滑 | `spectrum_widget.py:173` False | 工具栏即时，不持久 | **暴露** `waterfall_smooth` |
| 11 | 显示书签 | `spectrum_widget.py:852` True | 工具栏即时，不持久 | **暴露** `show_bookmarks` |
| 12 | 显示频段彩带 | `spectrum_widget.py:855` True | 工具栏即时，不持久 | **暴露** `show_bandplan` |
| 13 | 瀑布可见 | 旧 `settings.py` `show_waterfall=True` | 菜单/工具栏 | **暴露** |
| 14 | 默认主题 | `themes.py:545` `default` | 视图菜单 | **暴露** |
| 15 | 触屏适配 | 旧 `settings.py` `touch_mode="auto"` | 视图菜单 | **暴露** |
| 16 | 星象仪大气压 | `rf_sky_view.py:227` 1013.25 hPa | **不能**（无 setter 之外的 UI） | **暴露**（`set_refraction_params`） |
| 17 | 星象仪气温 | `rf_sky_view.py:228` 10 ℃ | 同上 | **暴露** |
| 18 | AI 温度 | `mbdsdr_ai/config.py:24` 0.7 | 只能手改 JSON | **暴露** `ai_temperature` |
| 19 | AI top_p | `mbdsdr_ai/config.py:25` 0.9 | 只能手改 JSON | **暴露** |
| 20 | AI 单次输出上限 | `mbdsdr_ai/config.py:21` 2048 | 只能手改 JSON | **暴露** |
| 21 | AI 上下文窗口 | `mbdsdr_ai/config.py:20` 8192 | 只能手改 JSON | **暴露** |
| 22 | AI 超时 | `mbdsdr_ai/config.py:26` 60 s | 只能手改 JSON | **暴露** |
| 23 | Bortle / 肉眼极限星等 | `rf_sky_view.py:1714` 默认 3；新增公开 `set_bortle` | 设置面板 1–9 级 | **暴露** `bortle`（立即生效，实测 3↔8 星数 1456↔194） |
| 24 | 星象仪图层四开关 | `rf_sky_view.py:6944-6957` | 底栏即时，不持久 | **锁死**（双入口） |
| 25 | 调谐吸附步进 | 旧 `spectrum_widget.py:921` `snap_interval=10_000`；控制面板步进下拉 | 控制面板即时；本轮起也持久化 | **暴露** `tuning_step_hz`（与顶部「步进」双向同步，改哪边都落盘） |
| 26 | Max/Min hold、dB 范围 | `spectrum_widget.py` 会话态 | 工具栏 | **锁死**（测量态非偏好） |
| 27 | 录音目录 | `main_window.py:5749` 旧值 `~/mbdsdr_recordings`；新默认由 `settings.py:default_record_dir()` 给出 | 设置面板可改 + 选择/打开目录 | **暴露** `record_dir`（默认 `<用户目录>\MBDSDR\recordings`，删/升级程序目录不丢；手选到程序目录内时首次录音弹窗确认，见 `record_dir_inside_program_ack`，前者只影响新录音） |
| 28 | 日志级别 | 无 `basicConfig`，只有分散 `getLogger` | 不能 | **锁死**（没有消费点） |
| 29 | 采样率/带宽/增益/解调/音量 | 旧 `settings.py` + 设备/控制面板 | 面板即时且已持久 | **锁死**（已有单一入口） |
| 30 | AI provider/model/key/base_url | `ai_panel.py` 配置对话框 | 已有 UI | **锁死**（避免密钥双入口） |
| 31 | 星象仪 FOV / 时间倍率 | 星象仪底栏 | 已有 UI | **锁死**（会话态视图操作） |
| 32 | 静噪门限默认值 | `mbdsdr_ai/squelch.py` `DEFAULT_SQUELCH_DBFS=-50`（换算走 `margin_threshold_db()`） | 控制面板滑杆即时；本轮起也持久化 | **暴露** `squelch_default_db`（默认/范围直接取内核常量；与滑杆双向同步） |
| 33 | 瀑布历史保留行数 | `spectrum_widget.py` `WF_DEPTH_DEFAULT_ROWS=256`，环形缓冲固定深度 | 改前不可调；改后设置面板即时 | **暴露** `waterfall_depth_rows`（128–4096 行；改深度保留最近历史，内存随深度线性增长） |
| 34 | 大气消光系数 | `mbdsdr_ai/skyengine/stars.py` `EXTINCTION_K=0.2`；`extinction_delta_mag()` 已按 airmass 逐星算 | 改前不可调；改后设置面板即时 | **暴露** `sky_extinction_k`（0.0–0.5；只压低低仰角星，不动 Bortle 决定的天顶极限星等） |
| 35 | 过境最低仰角 | `new_spacetime_panel.refresh_passes()` 硬编码 `PASS_MIN_ALT_DEG` | 改前不可调 | **暴露** `pass_min_elevation_deg`（0–45°；读取入口 `settings.effective_pass_min_elevation_deg()`，消费点待卫星线接一行） |
| 36 | 过境搜索窗口 | `new_spacetime_panel.refresh_passes()` 硬编码 `hours_ahead=24.0`；`rf_sky_view.PASS_WIN_HOURS=24.0` | 改前不可调 | **暴露** `pass_window_hours`（1–72 小时；读取入口 `settings.effective_pass_window_hours()`） |
| 37 | 显示低仰角过境 | 两处过滤都只认 `PASS_MIN_ALT_DEG`（10°/5° 各自硬编码） | 改前不可调 | **暴露** `show_low_elevation_passes`（开时门降到 5°：`settings.effective_pass_visibility_gate_deg()`） |
| 38 | SDR 自动恢复 | `main_window.py` 原启动无条件枚举、断线无限退避 | 改前不可配 | **暴露** `sdr_autoreconnect`（`config.json`，默认开启；环境变量 `MBDSDR_SDR_AUTORECONNECT` 优先，可显式关闭） |
| 39 | SDR 最大重试次数 | `main_window.py:_sdr_reconnect_attempts` 原无上限 | 改前不可配 | **暴露** `sdr_reconnect_max_attempts`（`config.json`，默认 6、范围 1–20；达上限 `gave_up`） |

**统计口径**：39 条中 33 条暴露（#1–#23、#25、#27、#32–#39），6 类锁死（#24、#26、#28–#31）。

## 4. 为什么锁死（逐条理由，当前真实状态）

以下 6 类**仍然锁死**，其余此前登记为锁死的 Bortle、录音目录、调谐步进已按实际
消费链改为暴露（见 §9 处置表）：

1. **星象仪图层**：底栏已有方位网格/赤道网格/罗盘/轨迹四个开关；设置里再开一套会
   出现"设置里打开、底栏显示关闭"的假象。持久化应由坐标视图线在底栏直接写 schema。
2. **Hold / dB 范围**：是测量态临时工具，重启清零是预期行为；持久化反而让用户以为
   下次还在测同一个信号。
3. **日志级别**：桌面端没有统一 logging 配置，只有分散 `getLogger`，没有可改的消费点。
   先补日志基础设施，再谈级别配置。
4. **采样率/带宽/增益/解调/音量**：设备面板与控制面板已有即时控件且已持久化，设置里
   重复暴露会产生两个入口（§2 表第 1 行已覆盖这些键，因此它们仍是 schema 的内部键）。
5. **AI provider/model/key/base_url**：AI 面板已有配置对话框（`ai_panel.py:355-415`），
   设置里再放一个 Key 输入框会导致两处密钥、两套保存路径。
6. **星象仪 FOV / 时间倍率**：底栏已有倍率与重置摄像机按钮，且属于会话态视图操作，
   不是长期偏好。

> 已移出锁死（按用户裁定与真实消费链修正）：
> - **Bortle**：此前以"无 setter"为由锁死是错误的——那是实现缺口。已补公开
>   `RFSkyView.set_bortle(level)`，进 schema（1–9），面板即时生效。
> - **录音目录**：此前以"消费点在主窗口线"为由锁死是协作问题而非产品理由。已进
>   schema 与面板（选择/打开目录），并提供公开读取入口 `DesktopSettings.record_dir`
>   与 `ensure_record_dir()`；主窗口消费点由操作逻辑线接入（改前需报备）。
> - **调谐步进**：此前担心"控制面板会覆盖设置值"；改为双向同步（顶部下拉改 → 写回
>   settings，设置改 → 同时推 `control_panel.step_combo` 与
>   `spectrum.set_snap_interval`）后不再是假配置，已进 schema（10 Hz–1 MHz）。

## 5. 暴露项三问（何时改 / 默认依据 / 改错校验）

> 证据等级 E4：本段数字未验证，引用前须复核（判据见 docs/evidence-standard.md）。

| 设置项 | ① 用户何时会改 | ② 默认值及依据 | ③ 改错会怎样（校验/范围） |
|---|---|---|---|
| 界面语言 | 换母语/给外国朋友演示 | zh：`tr()` 源文即中文（`l10n.py:5`） | 枚举 zh/en/ja；未知回 zh；重启生效并在行内提示 |
| 触屏适配 | 平板/二合一接鼠标 | auto：`touch_manager` 自动探测 QTouchDevice | 枚举 auto/on/off；未知回 auto |
| 主题 | 夜间/强光/无障碍 | default：`themes.py DEFAULT_THEME` | 枚举 5 套；未知回 default；即时 `_apply_theme` |
| 显示瀑布 | 弱机省绘制 / 只看谱线 | True：旧 settings 默认 | 布尔；即时 `toggle_waterfall` |
| 大气压 | 高原/低压天气 | 1013.25：标准大气（`rf_sky_view` 常量） | 800–1100，越界夹住并提示；即时 `set_refraction_params` |
| 气温 | 冬夏/高低温 | 10 ℃：该常量注释的标准大气 | -50–50，越界夹住；即时 |
| 光害等级（Bortle） | 换观测地（城里/乡下/山顶） | 3：`stars.py DEFAULT_BORTLE=3`（城郊） | 1–9，越界夹住；即时 `set_bortle`；同一 120° 视场实测可见星 Bortle 3=1456 颗、Bortle 8=194 颗 |
| 录音目录 | 换盘符/避免写满系统盘 | 留空 = 用户目录下 `MBDSDR\recordings`（删/升级程序目录不会连带删除录音）；旧配置相对路径按旧根解析；手选到程序目录内会首次弹窗确认 | 文本路径；留空回默认；选择/打开目录失败弹可读原因；只影响新录音 |
| FFT 点数 | 找弱信号/看细节 vs 要流畅 | 2048：现有默认；档位与 C++ `settings_dialog` 对齐 | 1024/2048/4096 三档枚举；未知/8192/16384 回 2048 并记原因；即时 `set_fft_size` |
| 窗函数 | 测幅度（Flattop）/低旁瓣（Nuttall） | Nuttall：现有默认 | 6 种枚举；未知回 Nuttall；即时 |
| 平均帧数 | 弱信号平滑 vs 快速响应 | 1：现有默认 | 1/4/8/16；未知回 1；即时 |
| 瀑布配色 | 弱信号层次 vs 不刺眼 | sdrpp：SDR++ Turbo 色表（默认） | sdrpp/soft；未知回 sdrpp；即时 |
| 峰值阈值 | 噪声大/信号密集 | 6.0 dB：既有 `peak_rel_db` | 1–30 dB，越界夹住；即时 |
| 标注峰值 | 只想看强信号 | True：既有默认 | 布尔；即时 |
| 瀑布平滑 | 追踪弱轨迹 | False：既有默认 | 布尔；即时 |
| 显示书签 | 小屏省空间 | True：既有默认 | 布尔；即时 |
| 显示频段彩带 | 只想看谱 | True：既有默认 | 布尔；即时 |
| 调谐步进 | 细调弱信号 vs 快速跨段 | 10 kHz：`spectrum_widget.py` 既有 `snap_interval`，档位同控制面板 | 10 Hz–1 MHz 六档枚举；未知回 10 kHz；即时推 `step_combo` + `set_snap_interval`；顶部改动反写设置 |
| 静噪门限 | 底噪大 / 弱信号被切断 | -50（≈6 dB 余量）：直接取 `mbdsdr_ai.squelch DEFAULT_SQUELCH_DBFS`，换算走 `margin_threshold_db()` | 刻度 -100～-20（相对余量 0～16 dB，非绝对 dBFS），越界夹住；即时推滑杆 + `_on_squelch_changed`；滑杆改动反写设置 |
| 瀑布历史行数 | 想回溯更久的信号历史 / 弱机省内存 | 256 行：既有环形缓冲默认；2048 行在 512 bin 下约 4 MiB、2048 bin 下约 16 MiB | 128–4096 行，越界夹住；即时 `SpectrumPanel.set_waterfall_depth_rows()`（保留最近历史，实时增量绘制耗时不变） |
| 大气消光系数 k | 换观测地（城郊雾霾 / 高山通透） | 0.2：`stars.py EXTINCTION_K`（晴朗海平面） | 0.0–0.5，越界夹住；即时 `RFSkyView.set_extinction()`（兼容别名 `set_extinction_k()`），按 airmass 逐星 `Δm = k/sin(仰角)` |
| 过境最低仰角 | 只看高仰角好机会 / 连贴地也列 | 10°：`settings.PASS_MIN_ELEVATION_DEFAULT_DEG`（schema 派生） | 0–45°，越界夹住；读取统一走 `settings.effective_pass_min_elevation_deg()`（消费方下次刷新生效） |
| 过境搜索窗口 | 今晚 / 未来三天 | 24 小时：`settings.PASS_WINDOW_HOURS_DEFAULT` | 1–72 小时，越界夹住；`settings.effective_pass_window_hours()` |
| 显示低仰角过境 | 追地平线附近的低轨机会 | False：`settings.effective_show_low_elevation_passes()` | 布尔；开时 `effective_pass_visibility_gate_deg()` 把门降到 5° |
| 观测站纬度 | 换城市/设台 | None：未配置就保持空状态，不编造位置 | -90–90，越界夹住；空白=未设置；即时写 gui_config + 重算过境 |
| 观测站经度 | 同上 | None | -180–180，同上 |
| AI 温度 | 要稳定操作建议/要发散 | 0.7：`DEFAULT_CONFIG` | 0–2，越界夹住；写 config.json + 现有 agent 即时生效 |
| AI top_p | 控制采样范围 | 0.9：`DEFAULT_CONFIG` | 0–1；同上 |
| AI 输出上限 | 长回答/省额度 | 2048：`DEFAULT_CONFIG` | 128–16384；同上 |
| AI 上下文 | 长对话/小模型 | 8192：`DEFAULT_CONFIG` | 1024–131072；同上 |
| AI 超时 | 本地模型慢/网络差 | 60 s：`DEFAULT_CONFIG` | 5–300；同上 |

> 服务 4 项（远程控制/Web 开关与端口）沿用既有页签；它们也进了 schema，因此参与
> 导入导出与"恢复全部默认"，默认值同样只有一处。

## 6. 落地机制（对应铁律）

- **单一事实源**：`desktop/config_schema.py` 的 `ALL_ITEMS` 同时定义 key、默认值、
  类型/范围、枚举、分组、人话文案、生效方式、存储后端。`settings.py` 的 `DEFAULTS`
  由 `defaults("settings")` 派生；`settings_panel.py` 只按 schema 渲染，服务页签的
  端口默认值也改成读 `SCHEMA`（测试钉住）。
- **立即生效**：主题/触屏 → 主窗口既有 `_apply_theme` / `_set_touch_mode`；
  频谱 → 既有 `generator.set_*` + 工具栏控件同步；星象仪 → `set_refraction_params` /
  **`set_bortle`**（新公开 setter，面板构造时也把持久化值推给天空图，重启不丢）；
  观测站 → 写 `gui_config` 并调 `_apply_observer_location` / `_save_gui_config`；
  录音目录 → 写入 settings 并即时更新生效路径提示（消费方读 `settings.record_dir`）；
  保存时立刻调 `ensure_record_dir()`，失败在弹窗+状态栏可见（值仍保留，方便用户插回外接盘）；
  **静噪/步进 → 同时推控制面板控件与消费点**（`_on_squelch_changed` /
  `set_snap_interval`），顶部控件改动也反写 settings；应用静噪默认值**不会**把
  「自动静噪」偷偷关掉（推送前记录、推送后恢复）；
  **瀑布深度 → `spectrum.set_waterfall_depth_rows()`**（保留最近历史、重建环形
  缓冲，回看缓存作废）；**消光 k → `sky_view.set_extinction()`**（改完即时按
  新 k 重算星表可见性与逐星亮度）；**过境筛选三键 → `settings.effective_pass_*`**
  （设置面板写盘后尽力调用 `host.new_spacetime_panel.refresh_passes()`，面板存在
  即即时刷新；消费方只需在刷新时调用函数读值）；
  AI → 写 `config.json`（保留 api_key）并同步现有 `agent.config`。
  **只有界面语言需要重启**：下拉框正下方橙色提示与 tooltip 原文为
  「重启后生效：Qt 翻译器必须在窗口创建前安装，切换后重启应用才生效。」，
  改值后的状态栏消息也追加「（重启后生效）」——不让人误以为已经切换。
- **损坏/写失败可见**：读取失败 → 备份 `*.corrupt-时间戳` + `last_error` 文案；
  写盘失败 → `on_error` 回调（设置面板状态栏显示"设置保存失败"）。服务面板的
  回填/保存/启动/停止失败也都写到可见状态行（有测试），不再有静默 pass。
  扫描器 `scripts/lint_swallow_all.py` 下 `settings.py`、`config_schema.py`、
  **`settings_panel.py` 全部为 0**（此前 11 处已清零：导入缺失收窄为 `ImportError`，
  端口/服务边界收窄为 `OSError/RuntimeError/ValueError` 或 `TypeError/ValueError`）。
- **恢复默认**：每行一个"默认"按钮（单项）；底部"恢复全部默认"（settings + 观测站清空
  + AI 采样参数 + 服务关闭）。恢复后控件回填、host 行为同步（测试
  `test_panel_reset_all_restores_behavior`）。
- **导入/导出**：导出一份可读 JSON，含 `schema_version=1` 与 `exported_at`；
  导出**永不含 api_key**（`build_export` 过滤 secret）。导入按**主版本**判定：
  同主版本（含 `1` / `"1.0"` / `"1.9"`）允许导入并迁移——文件缺少的字段按当前
  schema 默认补齐（逐项记入 `filled`，结果写"已按默认补齐 N 项"）、文件多出的字段
  进 `unknown` 并弹窗列出（"忽略 N 项"），**不静默丢弃**；跨主版本才拒绝，并在
  错误文案里写明"为什么不能导入 + 该怎么办（重新导出/手抄少数项/换对应版本）"。
  跨段字段进 `rejected`；越界值夹取并写进 `warnings`。
- **文案**：不出现 `min_fov`、`fft_size` 这类内部词；标题用"频谱分辨率（FFT 点数）"
  "最远/最近能看到的天空范围"之外的现有术语均配一句话解释。

## 7. 测试证据

- 新增：`tests/test_settings_schema.py` **45 passed**，覆盖
  单一事实源、越界/坏类型不崩、损坏备份、写失败可见、落盘往返、单项/全部恢复默认、
  导出含版本且无密钥、同主版本旧文件补齐迁移/较新次版本未知字段列出/跨主版本拒绝、
  面板分组齐全、真实控件信号→落盘→生效、观测站写 gui_config、AI 参数不动密钥、
  重启项标注、锁死项有理由；Bortle 1–9 schema + 即时生效 + 重启仍生效 + **同 FOV
  星数反证（Bortle 3=1456、Bortle 8=194）** + setter 越界/坏值；录音目录默认不落
  用户目录、留空回默认、`ensure_record_dir` 建目录、盘不可用时返回可执行文案且
  状态栏与弹窗同时可见、面板行与"选择/打开目录"按钮；
  **A5 静噪** schema 默认/范围与 `mbdsdr_ai.squelch` 常量逐值相等 + 改设置后
  滑杆与门控都变 + 滑杆反写设置 + 旧配置迁移提示（提示同时把新键按默认值落盘，
  下次启动不再重复；不覆盖旧文件里已有的键）；**A5 二次裁定**文案含「余量」、
  -50 显示为 ≈6 dB 余量、不再出现旧绝对 dBFS/ -80 解释；**A11 调谐步进**改设置后
  `snap_interval` 与下拉框都变 + 下拉反写设置；
  **A7 瀑布深度** 改设置后真实 `SpectrumDataGenerator` 的缓冲行数/内存时长按新深度
  变化（256→2048 实测 0.5→4 MiB @512 bin），越界（4096+）夹到上限；
  **A8 消光 k** 改设置后真实星表选择与逐星亮度都变（同 FOV 120°：k=0 见 1650 颗、
  k=0.5 见 488 颗 @alt20°），且分别对 Bortle 3/8 验证——k 只改低仰角衰减，
  不改变天顶极限星等；
  **A1/A2/A9** 读取函数 `settings.effective_pass_*()` 从真实 `DesktopSettings` 读到
  新值（默认 10° / 24h / 关；改成 30° / 48h / 开后门降到 5°），越界与坏值夹取；
  服务面板保存/启动/停止失败都在状态行可见。
- 回归：`test_settings_convergence` / `test_settings_semantics` / `test_theme_switch` /
  `test_theme_tokens` / `test_layout_store` / `test_touch_adaptation` /
  `test_desktop_i18n` = **96 passed**（另有本文件 45 项专项测试，合计 141）。
  `test_settings_convergence::test_satellite_tune_updates_control_panel` 现按 AST
  取 `main_window.py` 的**同一函数体**匹配，不扫全文件（避免启动恢复里的同名调用
  在联动点断线时误过）。
- 集成：`test_three_column_layout` + `test_ui_panels_integration` = **29 passed**
  （含新"设置"页签停靠与三栏布局不回归）。
- 棘轮：`lint_swallow_all.py --no-fail` 扫描，`desktop/settings.py` 0、
  `desktop/config_schema.py` 0、`desktop/settings_panel.py` **0（基线 11 → 0）**、
  `tests/test_settings_schema.py` 0；本线文件全部不越线。

## 8. 与其它线的边界 / 在途冲突

- `desktop/main_window.py` 仅做了**最小停靠接线**（已提交 `49eddcf`，9 insertions / 1 deletion）：新增 `SettingsPanel` 导入 + 在服务页签之后创建"设置"页签，未改任何既有逻辑。〔证：`49eddcf` — `desktop/main_window.py:775` — `from settings_panel import ServiceSettingsPanel, SettingsPanel`（基准 `49eddcfd`）〕
- `desktop/spectrum_widget.py`：既有配置仍走它的公开方法/控件；本轮按 A7 只**新增**
  `set_waterfall_depth()` / `wf_rows_at()` / `SpectrumPanel.set_waterfall_depth_rows()`
  与瀑布滚轮回看，不改既有绘制语义（实时增量绘制路径不变）。
- `mbdsdr_ai/skyengine/star_catalog.py`：按 A8 给 `select_for_view()` /
  `effective_limit_mag()` 增加可选 `extinction_k` 参数（默认仍是 `EXTINCTION_K`，
  旧调用方行为不变），透传逐星 `Δm = k/sin(仰角)`。
- `desktop/rf_sky_view.py`：在既有 `set_bortle()` 旁新增公开 `set_extinction()`
  （`set_extinction_k()` 为同一函数的兼容别名；不改既有逻辑/私有状态调用），
  面板与持久化都走它；该文件另有坐标视图线的未提交
  logging 改动，本线提交时只取自己那段 hunk，不覆盖对方修改。
- **`gain_db` 一行接线**：已派给操作逻辑线，位置 `main_window.py::_on_gain_changed`
  （增益改动写回 `SharedDemodConfig.gain_db`，变化才触发静噪基线重标）。本线只登记
  契约，不改该文件。
- 录音目录消费点：`desktop/main_window.py::_start_recording` 走
  `settings.ensure_record_dir()`，默认由 `settings.default_record_dir()` 给
  用户目录 `MBDSDR/recordings`（2026-11-06 起，删/升级程序目录不再连带删录音）；
  回放对话框仍归操作逻辑线。旧值 `~/mbdsdr_recordings` 不再出现。
- 现场另有他人未提交改动（`desktop/spectrum_widget.py` 峰值检测重写归频谱线、
  `desktop/rf_sky_view.py` 标签分级归天空线、`desktop/receive_pipeline.py` 等），
  本线**只提交自己的 hunk**：共享文件先用 `git hash-object` 构造「HEAD + 本线改动」
  的 blob 再 `update-index`，不 stash、不 checkout 对方工作区；对他人改动零覆盖。
  占用登记（`scripts/file_claim.py`）显示这两个文件当时分别被频谱线/天空线持有，
  本线的 A7/A8 提交需等其释放后再落（或由对方提交后基于新 HEAD 重放本线 hunk）。
  `receive_pipeline.py` 的棘轮越线由审计线另案处理。

### 8.1 录音目录接入说明（给操作逻辑线，可直接照抄）

1. **读哪个属性**：`self.settings.record_dir`。它已把设置值归一成绝对路径；
   设置留空时返回默认 `D:\mbdsdr\recordings`（程序目录同级，不写 C 盘用户目录）。
2. **什么时候建目录**：真正要写文件前调用 `self.settings.ensure_record_dir()`，
   返回 `(path, error)`；`path` 就是本次要用的目录，`error is None` 表示可用。
3. **失败怎么显示**：`error` 非空时必须在状态栏/对话框显示该文案，并**拒绝开始
   本次录音**；不要再静默退到 `tempfile.gettempdir()`（那会让用户以为录到了目标盘）。
   **盘不存在（外接盘拔了/盘符没挂载）的约定**：`ensure_record_dir()` 返回
   `(原路径, "录音目录不可用（<路径>）：<系统错误>。请检查该磁盘/网盘是否已连接，
   或在「设置 → 存储与日志」重新选择目录。")`——**保留用户填的路径**，不擅自改回
   默认值，也不抛异常。界面用同一段文字：弹窗标题「录音目录不可用」，正文即上面
   的 error 全文；同时写进设置页状态栏。设置值仍会保存（用户可能只是暂时拔盘），
   但本次录音必须被拒绝。
4. **要替换的旧点**：`desktop/main_window.py:5749` 的
   `rec_dir = os.path.expanduser("~/mbdsdr_recordings")` 及随后的
   `makedirs`/兜底；`desktop/main_window.py:6957` 回放文件对话框的初始目录也改读
   `self.settings.record_dir`。
5. **语义**：改目录只影响新录音，已有录音不迁移、不删除。

## 9. 参数治理线 A1–A11 处置表（按 `docs/hardcoded-parameters.md` §4）

原则：**没有真实消费点的不进 schema**（进了也没人读 = 假设置）；消费点在别人文件、
且没有公开 setter 的，本线只登记读取入口与接入代码，不越界修改对方文件。
A1/A2/A9 例外：读取入口已做成真实函数（`settings.effective_pass_*()`，有反证测试），
消费方只需把硬编码换成函数调用（§9.1），因此允许先进 schema 暴露给用户。

| # | 条目 | 处置 | schema 键 / 默认 / 范围 / 单位 | 生效方式 | 消费点与证据 |
|---|---|---|---|---|---|
| A1 | 过境最低仰角 | **已落地（读取入口）** | `pass_min_elevation_deg` / 10 / 0–45 / 度 | 设置面板写盘；消费方下次刷新调用函数读值 | `settings.effective_pass_min_elevation_deg()`（真实函数，越界夹取）；消费点待接一行：`new_spacetime_panel.refresh_passes`、`rf_sky_view._refresh_passes`（§9.1） 取证 `2614c7f8` — `desktop/config_schema.py:500` — `pass_min_elevation_deg`（基准 `2614c7f8`）（基准 `2614c7f8`，该行 blame） |
| A2 | 过境搜索窗口 | **已落地（读取入口）** | `pass_window_hours` / 24 / 1–72 / 小时 | 同上 | `settings.effective_pass_window_hours()`；消费点待接一行：`refresh_passes` 的 `hours_ahead`、`rf_sky_view.PASS_WIN_HOURS`（§9.1） 取证 `2614c7f8` — `desktop/config_schema.py:509` — `pass_window_hours`（基准 `2614c7f8`）（基准 `2614c7f8`，该行 blame） |
| A3 | 录音总容量保留上限 | **不做**（无消费点） | 拟 `recording_retention_total_gb` / 0–2000 / GB | — | `RetentionPolicy` 存在但 desktop 无调用者；加了也没人执行 |
| A4 | 录音保留天数 | **不做**（无消费点） | 拟 `recording_retention_days` / 0–3650 / 天 | — | 同上 |
| A5 | 静噪门限 | **已落地** | `squelch_default_db` / `int(DEFAULT_SQUELCH_DBFS)`=-50 / `int(SQUELCH_MIN_DBFS)`=-100 ～ `int(SQUELCH_MAX_DBFS)`=-20 / 刻度=**相对噪声基线余量**（-100≈0、-50≈6、-20≈16 dB），不是绝对 dBFS | **即时**：滑杆 + 门控；滑杆反写设置 | `control_panel.squelch_slider` → `main_window._on_squelch_changed`；默认/范围/换算取自 `mbdsdr_ai/squelch.py`，schema 无第二份字面量 取证 `45832a57` — `desktop/config_schema.py:397` — `squelch_default_db`（基准 `45832a57`）（基准 `45832a57`，该行 blame） |
| A6 | AI 工具超时 | **不做**（无消费点） | 拟 `ai_tool_timeout_s` / 120 / 10–600 / 秒 | — | `mbdsdr_ai/agent.py:630` 为常量，无配置字段可读，改了不生效 |
| A7 | 瀑布深度行数 | **已落地** | `waterfall_depth_rows` / 256 / 128–4096 / 行 | **即时**：`spectrum.set_waterfall_depth_rows()`；保留最近历史、重建环形缓冲 | `SpectrumDataGenerator.set_waterfall_depth()` + `wf_rows_at()` + 瀑布滚轮回看。实测（512 bin、真实 IQ 灌 2048/4096 帧）：256 行 = 0.5 MiB，整段历史重绘 3.2 ms；2048 行 = 4 MiB，整段重绘 21.6 ms、实际视口(240 行) 2.3 ms；4096 行 = 8 MiB，整段重绘 28–40 ms、视口 2.1–2.8 ms；实时每帧只画 1 行 0.09–0.15 ms（不随深度变慢）。2048 bin 时内存线性放大 4×（2048 行 16 MiB、4096 行 32 MiB）。4096 是实测可用上限（整段重绘 <100 ms），越界夹取；截图 `a7_history_256.png` / `a7_history_2048.png` 对应历史长度 256 vs 2048 行（高度 8×） 取证 `d4b2a807` — `desktop/config_schema.py:423` — `waterfall_depth_rows`（基准 `d4b2a807`）（基准 `d4b2a807`，该行 blame） |
| A8 | 大气消光系数 | **已落地** | `sky_extinction_k` / 0.2 / 0.0–0.5 / 星等 | **即时**：`sky_view.set_extinction_k()`，重算星表可见性与亮度 | `star_catalog.effective_limit_mag()/select_for_view(extinction_k=)` + `stars.extinction_delta_mag(alt,k)`。实测同 FOV 120°、alt 20°：k=0 见 1650 颗、k=0.5 见 488 颗；alt 60° 2292→858；天顶 2372→1076。极限星等 Δm：天顶 -0.50、60° -0.58、20° -1.46、15° -1.93、5° -3.50（证明按 airmass 逐星衰减，Bortle 只定天顶极限，两者不重复） 取证 `d4b2a807` — `desktop/config_schema.py:438` — `sky_extinction_k`（基准 `d4b2a807`）（基准 `d4b2a807`，该行 blame） |
| A9 | 显示低仰角过境 | **已落地（读取入口）** | `show_low_elevation_passes` / False / 布尔 | 同上 | `settings.effective_show_low_elevation_passes()` + `effective_pass_visibility_gate_deg()`（开时门降到 5°）；消费点与 A1 同一调用点（§9.1） 取证 `2614c7f8` — `desktop/config_schema.py:516` — `show_low_elevation_passes`（基准 `2614c7f8`）（基准 `2614c7f8`，该行 blame） |
| A10 | 默认采样率 | **已落地（统一 2.4 MS/s）** | 复用既有 `sample_rate_hz`，默认**派生自** `desktop/constants.py: DEFAULT_SAMPLE_RATE_HZ`（2.4 MS/s，源头 `sdr_status`），不写字面量 | 即时 | 三值相等有测试：schema 默认 / `settings.DEFAULTS` / `control_panel.sample_rate_combo.currentData()`。**遗留（他线文件）**：`desktop/main_window.py` 兜底项文案仍写「2.048 MS/s」却绑 `DEFAULT_SAMPLE_RATE_HZ`（2.4M）数据，需操作逻辑线统一为同一常量，本线未越界修改 取证 `bb7dda23` — `mbdsdr_ai/sdr_status.py:21` — `DEFAULT_SAMPLE_RATE_HZ = 2_400_000`（基准 `bb7dda23`；原始落地 `6ed9ee7d`，D1 下沉后常量移到 `sdr_status`） |
| A11 | 调谐步进 | **已落地** | `tuning_step_hz` / 10 000 / 10–1 000 000 / Hz（六档） | **即时**：`step_combo` + `spectrum.set_snap_interval`；顶部下拉反写设置 | `control_panel.step_combo`、`desktop/spectrum_widget.py` 的 `snap_interval`；无代码缺口（本项为「无缺口更正」） 取证 `45832a57` — `desktop/config_schema.py:409` — `tuning_step_hz`（基准 `45832a57`）（基准 `45832a57`，该行 blame） |

### 9.1 A1 / A2 / A9「待接线清单」（转操作逻辑线）

前置：**函数已经写好并有测试**（`desktop/settings.py`）：

```python
from settings import (
    effective_pass_min_elevation_deg,      # A1：0–45°，默认 10°
    effective_pass_window_hours,           # A2：1–72h，默认 24
    effective_show_low_elevation_passes,   # A9：bool，默认 False
    effective_pass_visibility_gate_deg,    # A1+A9：compute_passes 实际用的门（开低仰角时降到 5°）
)
```

消费方**只需把硬编码换成函数调用**（传 `self.settings`；没注入就传 `None`，函数回默认）：

| # | 文件 | 函数 / 符号（**引用符号名，不写行号**） | 怎么接（一行） | 期望行为（一句话） |
|---|---|---|---|---|
| 1 | `desktop/new_spacetime_panel.py` | `NewSpacetimePanel.refresh_passes()` | `hours_ahead=effective_pass_window_hours(self.settings)`；`min_elevation=effective_pass_visibility_gate_deg(self.settings)`（替换硬编码 `24.0` / `PASS_MIN_ALT_DEG`） | 点「刷新过境」按用户小时数算窗口、按用户峰值门筛列表；开低仰角后 5°–A1 的过境也进表 |
| 2 | 同上 | `NewSpacetimePanel._build_passes_section()`（`passes_filter_label`）与 `refresh_passes()` 内的 `passes_hint` 文案 | 文案里用同样两个函数值拼字符串，不再写死「24 小时 / ≥10°」 | 标签与空提示必须和刷新逻辑同源，不许出现「面板说 24h、实际算 72h」 |
| 3 | 同上 | `NewSpacetimePanel.__init__()`（现只收 `parent`） | 加 `settings=None` 形参并保存为 `self.settings`（或 `attach_settings()`），冒烟时传 `None` 也不崩 | 面板能拿到 `DesktopSettings`，设置面板改完下次刷新即生效 |
| 4 | `desktop/rf_sky_view.py` | `RFSkyView._refresh_passes()`；类常量 `RFSkyView.PASS_WIN_HOURS` | 窗口改用 `effective_pass_window_hours(self.settings)`；过滤门改用 `effective_pass_visibility_gate_deg(self.settings)` | 天空图过境列表与时空面板用同一组窗口/门槛，两个界面不许出现不同数 |
| 5 | `desktop/sat_track_panel.py` | `SatTrackPanel.update_position()`；常量 `_MIN_ELEVATION_DEG = VISIBLE_MIN_ALT_DEG` | **不接这三条** | 这里的 5° 是「当前还能不能收 / 过境是否结束」的可见门，不是列表筛选门；拿 A1 覆盖它会把「过境结束」提示改错 |

> 设置面板已把三项写入 `DesktopSettings`，并在写盘后尽力调用
> `host.new_spacetime_panel.refresh_passes()`；消费方接上函数后即“改设置 → 下次刷新生效”。

> A1/A2/A9 的三项设置已在 schema/面板可见并可保存；反证测试覆盖「改设置 → 函数读到
> 新值」。消费点接上后即可端到端生效。

## 10. 本轮机恢复与提交（2026-11-05）

| 提交 | 内容 |
|---|---|
| `b742f89` | A5/A7/A8 落地 + 导入迁移/全局恢复默认测试（真造旧格式 JSON、漏项即红） |
| `4ef3a15` | 采样率统一 2.4 MS/s：schema 默认派生自 `constants.DEFAULT_SAMPLE_RATE_HZ` |
| `605e89d` | FFT 收紧到 1024/2048/4096；旧 8192/16384 回落 2048 并记 `migration_notes` |

导入迁移口径（`config_schema.parse_import`）：**同主版本允许迁移**，缺字段取默认并
报告「已按默认补齐 N 项」，多出字段按 `section.key` 逐条列名（不静默丢）；
**只有跨主版本拒绝**，错误文案说明「按旧语义解释会写坏设置」及怎么办。

冻结表缺口（C）：`tests/test_hardcoded_parameter_registry.py` 在 `5ece441` 已同时
冻结 `kPeakThresholdDefault=15` 与 `kPeakRelDb=6.0`，本线复核通过，未改动该文件。

## 11. 分组与呈现架构（2026-11-05 实测）

入口分层：右栏停靠页签「设置」（`SettingsPanel`）→ 组页签（`QTabWidget`）→
组内滚动区（`QScrollArea`）→ 每项一行（`QGroupBox`：控件 + 「默认」按钮 + help 文案）。
**服务与远程访问不在这个面板**：四个键在独立停靠页签「服务设置」
（`ServiceSettingsPanel`），避免两个面板各持一套 `RemoteControl`/`WebServer`；
「存储与日志」是特殊页签（`_build_storage_tab`），只有录音目录一项。
每行 help 由 `QLabel(item.help)` 渲染，因此 §12 的联动提示**只改 schema 文案即可显示**，
不需要动布局。

| 分组 | 面板位置 | 项数 | 项（生效方式） | 找一个项要几层 |
|---|---|---|---|---|
| 通用 | 设置页签「通用」 | 2 | 界面语言（**需重启应用**）、触屏适配（即时） | 3 |
| 显示与主题 | 设置页签 | 2 | 主题（即时）、显示瀑布图（即时） | 3 |
| 星象仪 | 设置页签 | 4 | 大气压（即时）、气温（即时）、光害等级 Bortle（即时）、大气消光 k（即时） | 3 |
| 频谱与解码 | 设置页签 | 12 | FFT 点数/窗/平均帧数、瀑布配色/深度/平滑、峰值阈值/标注、书签/频段彩带、静噪默认、调谐步进（均即时） | 3 |
| 卫星与多普勒 | 设置页签 | 5 | 地面站纬度/经度（即时写 `gui_config` 并重算）、过境最低仰角/搜索窗口/显示低仰角（即时保存，过境列表**下次刷新**生效） | 3 |
| AI | 设置页签 | 5 | 温度/top_p/输出上限/上下文/超时（即时写 `config.json`，下一轮请求即用） | 3 |
| 存储与日志 | 设置页签（特殊页） | 1 | 录音目录（只影响新录音） | 3 |
| 服务与远程访问 | **独立「服务设置」页签** | 4 | 启用 RC/Web（即时启停）、RC/Web 端口（即时保存，**服务需重启**） | 3（主窗口 **2 次点击**，见 §16） |

合计 35 个暴露项（设置面板 31 个，含 AI 与观测站坐标；独立「服务设置」4 个），
与 §0 口径一致。

**「翻几层」结论**：普通项 3 层（设置入口 → 组页签 → 行）；服务四项同为 3 层
（服务设置页签 → 组框 → 行），只是它与「设置」是**同一右栏页签组的另一个页签**，
从主窗口算 **2 次点击**即可到端口（§16 实测），并不是 4 层。

### 11.1 错位分组（只记录，视觉冻结不动布局）

| # | 现状 | 问题 | 建议（文案/信息架构，非本轮改动） |
|---|---|---|---|
| 1 | `ui_language`（需重启）与 `touch_mode`（即时）同在「通用」 | 生效方式不同的项混排；用户可能以为语言已切换 | 面板已有橙色「重启后生效」行内提示，不误导；若要更清楚可把重启项单列一节 |
| 2 | `show_waterfall` 在「显示与主题」，`waterfall_depth_rows`/`waterfall_smooth` 在「频谱与解码」 | 同一「瀑布」概念拆两个页签，用户找深度要换页 | 保留现状（瀑布深度属频谱渲染参数）；help 已互相点名 |
| 3 | `squelch_default_db`/`tuning_step_hz` 在「频谱与解码」，实际控件在顶部控制面板 | 用户可能先去「通用」找静噪/步进 | help 写明「与顶部控件双向同步/换算入口」 |
| 4 | `observer_lat/lon` 在「卫星与多普勒」，同时驱动星象仪过境列表 | 天空线用户会去「星象仪」找坐标 | help 写明两者共同决定过境；不搬组 |
| 5 | 服务四项不在设置面板 | 与「设置」并列的另一个右栏页签（2 次点击可达，不是 4 层） | 属于既有设计（单一服务实例）；保持 |

## 12. 依赖约束表（改 A 必须同时改 B 才成立）

机械护栏：`tests/test_settings_schema.py::test_dependency_help_carries_cross_hint`
断言下列 10 对项**两侧 help 都点名对方 label 且含「联动」**。面板每行 help 是
`QLabel(item.help)`，所以提示直接可见，不涉及布局/颜色/尺寸。

| # | 项对（A ↔ B） | 约束 | 只改 A 不改 B 的后果 | 面板联动提示（当前实现） |
|---|---|---|---|---|
| 1 | `show_low_elevation_passes` ↔ `pass_min_elevation_deg` | 开启低仰角时实际门降到 5°（`PASS_LOW_ELEVATION_FLOOR_DEG`）；`pass_min` 本身 ≤5° 时开低仰角不再增加任何过境 | 门已是 5° 时勾选开关「没反应」，用户以为坏了 | `show_low...` 点名「过境最低仰角」；`pass_min...` 点名「显示低仰角过境」 |
| 2 | `sky_extinction_k` ↔ `bortle` | 两项独立叠加：Bortle 定天顶极限星等，k 只按 `Δm=k/sin(仰角)` 压低低空天体 | 只调 Bortle 时低仰角变化不足；只调 k 时天顶星数不变——都正常，但不能互相替代 | `bortle` 点名「大气消光系数 k」；`sky_extinction_k` 点名「光害等级（Bortle）」 |
| 3 | `fft_size` ↔ `fft_avg_frames` | 延迟随两者乘积增长：4096 点 + 16 帧最慢 | 只调点数以为「只是更细」，实际刷新明显变慢 | 两侧都写明「叠加」 |
| 4 | `show_waterfall` ↔ `waterfall_depth_rows` | 瀑布关闭时深度没有可见效果，但数值保留 | 关闭瀑布后改深度「看不出变化」，误以为设置失效 | 两侧互相点名，注明关闭时保留取值 |
| 5 | `show_peaks` ↔ `peak_threshold_db` | 阈值只在「标注峰值」开启时才参与绘制 | 只调阈值但峰值开关关着，谱面毫无变化 | 两侧互相点名 |
| 6 | `waterfall_smooth` ↔ `show_waterfall` | 平滑只在瀑布绘制时生效 | 关闭瀑布后改平滑无效果 | 两侧互相点名 |
| 7 | `rc_enabled` ↔ `rc_port` | 端口只在启用远程控制时监听；运行中改端口必须重启该服务 | 只改端口不重启 → 实际仍监听旧端口 | `rc_enabled` 点名「远程控制端口」；`rc_port` 点名「启用远程控制（TCP）」 |
| 8 | `web_enabled` ↔ `web_port` | 同上（Web 服务） | 同上 | 两侧互相点名 |
| 9 | `observer_lat` ↔ `observer_lon` | 经纬度缺一不可算过境；只填一个时过境列表保持空态 | 只填纬度 → 没有任何过境，用户以为 TLE 坏了 | 两侧写明「缺任一项过境列表都为空」 |
| 10 | `ai_temperature` ↔ `ai_top_p` | 两个采样参数共同决定回答风格 | 只调温度可能与 top_p 截断冲突，效果被抵消 | 两侧互相点名 |

不在约束表内的「伪依赖」（避免过度联动）：`squelch_default_db` 与增益/模式之间是
**基线重标**关系（切模式或改增益会重标噪声基线），不是同一组设置必须同时改；
`bortle` 与 `sky_pressure_hpa/temperature_c` 是独立物理量，互不覆盖。

## 13. 手改 JSON 非法值实测（逐项：夹取 / 回默认 / 拒绝）

同主版本迁移已覆盖「旧导出文件缺字段」；本节补的是**用户直接手改
`desktop_settings.json` 写入非法值**的路径。`DesktopSettings.load` 对每个已知键调用
`_coerce` → `validate_value`，归一成功即落地，原因写入 `migration_notes`（不静默）。
以下每行都有参数化测试
`test_hand_edited_json_outliers_are_clamped_and_recorded` 钉住。

| 键 | 非法输入 | 实测落地 | 处理方式 | 原因可见 |
|---|---|---|---|---|
| `bortle` | `99` | `9` | 夹到上限 | 是（“高于上限 9，已夹到上限”） |
| `sky_extinction_k` | `9.0` | `0.5` | 夹到上限 | 是 |
| `pass_min_elevation_deg` | `-5` | `0.0` | 夹到下限 | 是 |
| `pass_window_hours` | `999` | `72` | 夹到上限 | 是 |
| `peak_threshold_db` | `100` | `30.0` | 夹到上限 | 是 |
| `squelch_default_db` | `100` | `-20` | 夹到上限（内核常量上界） | 是 |
| `rc_port` | `70000` | `65535` | 夹到上限 | 是 |
| `web_port` | `0` | `1` | 夹到下限 | 是 |
| `waterfall_depth_rows` | `384` | `256` | **非档位值回默认**（六档枚举） | 是 |
| `fft_size` | `8192` | `2048` | 非档位值回默认（三档枚举） | 是 |
| `ui_language` | `"fr"` | `"zh"` | 未知枚举回默认 | 是 |
| `tuning_step_hz` | `5000` | `10000` | 非档位值回默认（七档枚举） | 是 |
| `show_low_elevation_passes` | `"maybe"` | `False` | 无法识别布尔 → 回默认 | 是 |
| `demod_mode`（内部键） | `"NBEM"` | `"FM"` | 不在合法模式集合 → 回默认（§13.2） | 是 |
| `agc_speed`（内部键） | `"JUNK"` | `"medium"` | 四档枚举 → 回默认（§13.3） | 是 |
| `app_mode`（内部键） | `"Planetarium"` | `"planetarium"` | 大小写归一后采用（不是回落，§13.3） | 是 |
| `gnss_baudrate`（内部键） | `12345` | `9600` | 五档枚举 → 回默认（§13.3） | 是 |
| `show_waterfall` | `"yes"` | `True` | 合法别名（`1/true/yes/on`），**不记原因** | 否（预期） |
| `record_dir` | `123` | `"123"` | text 强制转字符串 | 否（预期） |
| 枚举字符串 `"2048"` | `"2048"`（fft_size） | `2048`（int） | 数字档位归一，**记原因**（§13.3） | **是** |

**已确认的缺口（本线不改，登记给对应线）**：

1. **内部键没有上下限**：`frequency_hz` / `gain_db` / `bandwidth_hz` / `sample_rate_hz`
   等 13 个内部键没有 `minimum/maximum`，手改 `frequency_hz: 1e9`、`gain_db: 999`
   会被原样接受（测试 `test_internal_keys_from_hand_edited_json_are_not_bounded` 钉住
   现状）。实测三种输入均由消费方兜底、不崩（§13.1）；是否在 schema 补范围仍需
   设备线确认（补错范围会把合法的频率/带宽夹坏）。
2. **其余内部 text 键无受限集合**：`callsign` / `gnss_port` / `record_dir` 是真正的
   自由文本，schema 只保证转字符串，不定义合法集合。原先有集合却按 text 收下的
   `agc_speed` / `app_mode` 已于本轮收窄为枚举（§13.3）；`gnss_baudrate` 的
   五档波特率也一并收窄。消费端兜底仍保留（用于非 settings 来源的调用），但
   落盘/读回路径现在由 schema 归一并留痕，不再静默变值。
3. **“拒绝”路径只有跨主版本**：同主版本内一律归一（夹取/回默认），不拒绝单个键；
   这是有意选择——手改一个键不应让整份配置导入失败。跨主版本由
   `parse_import` 整体拒绝并给出原因与替代做法（§10）。

### 13.1 内部键三种输入的实测（`frequency_hz` / `gain_db` / `bandwidth_hz` / `sample_rate_hz`）

方法：手写 JSON → `DesktopSettings.load` → 按主窗口 `_apply_restored_settings`
的顺序喂给 `ControlPanel` 的恢复 setter（offscreen 实测，测试
`test_internal_frequency_three_inputs_are_consumer_clamped`、
`test_internal_gain_bandwidth_sample_rate_consumers_clamp`）。

| 键 | 手改值 | `load` 后磁盘值 | 消费后实际值 | 兜底函数（文件:符号） | 记 `migration_notes` |
|---|---|---|---|---|---|
| `frequency_hz` | `1e12` | `1e12` | **6 GHz**（上限） | `control_panel.py:set_frequency_hz`（夹到 `FREQ_MIN_HZ..FREQ_MAX_HZ`） | 否 |
| `frequency_hz` | `-1` | `-1` | **10 kHz**（下限） | 同上 | 否 |
| `frequency_hz` | `"abc"` | **98 MHz**（默认） | 98 MHz | `settings.py:_coerce` → `validate_value` | **是** |
| `gain_db` | `1e12` | `1e12` | **49 dB**（滑杆上限） | `control_panel.py:set_gain` | 否 |
| `gain_db` | `-1` | `-1` | **0 dB**（滑杆下限） | 同上 | 否 |
| `gain_db` | `"abc"` | **20 dB**（默认） | 20 dB | `settings.py:_coerce` | **是** |
| `bandwidth_hz` | `1e12` | `1e12` | **180 kHz**（最近档 WFM） | `control_panel.py:set_vfo_bandwidth`（最近档） | 否 |
| `bandwidth_hz` | `-1` | `-1` | **12.5 kHz**（模式默认，不覆盖） | `main_window._apply_restored_settings: if bw > 0` | 否 |
| `bandwidth_hz` | `"abc"` | **0.0**（默认） | 12.5 kHz（同上不覆盖） | `settings.py:_coerce` + `if bw > 0` | **是** |
| `sample_rate_hz` | `1e12` | `1e12` | **3.2 MS/s**（最高档） | `control_panel.py:set_sample_rate`（最近档） | 否 |
| `sample_rate_hz` | `-1` | `-1` | **250 kS/s**（最低档，主窗口无 `>0` 守卫） | 同上 | 否 |
| `sample_rate_hz` | `"abc"` | **2.4 MS/s**（默认） | 2.4 MS/s | `settings.py:_coerce` | **是** |

**结论**：三种输入都**不崩、不显示非法数字**——`frequency_hz` 断连时显示保持
`"--"`，连接后显示消费端夹过的值；**兜底在消费方**（`ControlPanel` 的四个
setter + `main_window` 的 `bw > 0` 守卫），不是 schema。**因此本轮不加 schema
上下限**（加了反而可能把合法的宽带/频率夹坏，且需要设备线给范围）。
需要登记的一点：夹取只发生在消费端，**磁盘上的 `1e12` 不会被改写**，下次启动
仍会再夹一次；等用户改任意设置触发保存才会覆盖。

### 13.2 `demod_mode`：枚举 + 归一后判合法（2026-11-05 收口）

**判定顺序（三步，顺序不可颠倒）**：

1. **归一**：字符串先 `strip()` 去首尾空白，再按 `upper()` 大小写归一比对。
   归一命中即采用该规范值，并**必须**写入 `migration_notes`，例如
   `demod_mode: 大小写/空白已归一：'usb' → 'USB'`——不许静默归一，
   用户得知道文件被改写过一次。
2. **判合法**：归一后的值与 7 项集合逐项比对，命中即采用。
3. **才回落**：只有归一后仍不在集合（`"NBEM"`、`"USB2"`、空串）才回 `FM`，
   `migration_notes` 写明原值与回落值。

> 先判合法再归一是错的：`"usb"` 会被判非法并回落成 `FM`——那是另一个模式，
> 不是用户本意。实现见 `desktop/config_schema.py:validate_value` 的 enum 分支。

**合法集合来源（不手写清单）**：`desktop/mode_registry.py` 的 analog 模式 ∩
`mbdsdr_ai/core/controller.py:43 VALID_MODES`。

* 下拉项事实：`desktop/control_panel.py:314` 用 `_PANEL_MODE_ORDER` 过滤注册表，
  集合与注册表 analog 模式相同（7 项）。
* 为什么取**交集**而不是并集（以后还会有人问，写全）：
  - **并集** = 注册表 analog ∪ 后端 `VALID_MODES` ∪ 下拉项。多出来的项会让「写进
    文件的值」与「用户能选的值」脱节：`DSB` 后端 `VALID_MODES` 接受，但注册表
    analog 与下拉都没有 → 手改 `DSB` 能过枚举，落盘后下拉反而空白；
    `RAW`/`DIG` 在注册表里有、下拉不列，用户选不到，也不该成为持久化目标。
  - **交集** = 两个事实源都承认的 7 项：既保证「UI 能选中」，又保证「后端
    set_demod 不拒绝」，落盘值读回后下拉一定有对应项。
  - `decode_router.DIGITAL_MODE_CAPABILITIES`（adsb/ft8 等）是**数字解码器**能力表，
    与模拟解调模式不是同一概念，既不在交集也不在并集里。
  - 结论：合法集 = `mode_names("analog")` ∩ `VALID_MODES`，不是并集；测试
    `test_demod_mode_choices_are_ui_backend_intersection_exact` 逐项钉住。
* 集合内容（7 项，逐项由测试钉住）：`FM` / `WFM` / `NFM` / `AM` / `USB` / `LSB` / `CW`。
* 实现位置：`desktop/config_schema.py` 的 `_LEGAL_DEMOD_MODES` 在导入时从两处事实源
  求交，`demod_mode` 的 `SettingItem(kind="enum")` 直接用它，没有第二份清单。

**处置对照（收窄前 → 归一 → 判合法 → 才回落）**：

| 输入 `demod_mode` | 归一后 | 收窄前（2026-11-05 上午实测） | 收窄后（三步判定） |
|---|---|---|---|
| `"usb"` | `USB` | 原样接受 | **采用 `USB`**；notes = `demod_mode: 大小写/空白已归一：'usb' → 'USB'` |
| `" Usb "` | `USB` | 原样接受 | **采用 `USB`**；notes 同上格式（含原值与归一值） |
| `"USB"` 等 7 个合法值 | 同值 | 原样 | 原样，`migration_notes` 为空 |
| `"NBEM"` / `"USB2"` / `""` | 仍不合法 | 原样接受；`migration_notes` 空；`_current_mode="NBEM"`；下拉空白（index -1）；带宽 12.5 kHz | 落 `FM`；notes = `demod_mode: 值 'NBEM' 不在可选值 (...) 内，已回默认 'FM'`；下拉恢复 index 0；设置面板状态行显示原因 |

**用户可见**：`demod_mode` 是内部键，没有独立设置行；修复原因由
`SettingsPanel._announce_migration_notes` 显示在设置面板**状态行**
（“启动时已修正配置：…”），不静默写日志。视觉冻结：只加文本，不碰布局/颜色/尺寸。

**测试（红 → 绿）**：

* `test_demod_mode_choices_are_ui_backend_intersection_exact`（与注册表∩后端逐项
  相等，且与下拉项相等；多一项/少一项都红）
* `test_hand_edited_demod_mode_is_normalized_before_rejecting`
  （`"usb"` / `" Usb "` → `USB` 且 notes 含归一说明）
* `test_hand_edited_demod_mode_falls_back_to_fm_with_reason`（`"NBEM"` → `FM` 且 notes 非空）
* `test_legal_demod_mode_is_not_rewritten_and_has_no_note`（7 个合法值不被改写、无 notes）
* `test_settings_panel_shows_demod_migration_reason`（面板状态行含 `demod_mode`/`NBEM`/`FM`）

### 13.3 全枚举字段：归一 → 判合法 → 才回落

实现只有一处：`desktop/config_schema.py:validate_value` 的 `enum` 分支，13 个枚举
字段共用；不存在「先回落再判」的字段，也没有每个字段各写一份归一逻辑。

**三步顺序（不可颠倒）**：

1. **归一**：字符串先 `strip()`；字符串档位再按 `upper()` 做大小写不敏感比对；
   数字档位先把 `"2048"` / `" 2048 "` 这类字符串转成数值再比对档位。
2. **判合法**：归一后的值与 `choice_values` 逐项比对，命中即采用。
3. **才回落**：归一后仍不在集合 → `item.default`，`migration_notes` 写原值 +
   回落值（`settings.py:_coerce` 统一加键名前缀）。

| 字段 | 合法集来源 | 归一步骤 | 非法回落 | 写 notes |
|---|---|---|---|---|
| `ui_language` | `desktop/settings.py:59`；l10n 三语 | strip → 大小写不敏感 | `zh` | 是 |
| `touch_mode` | `desktop/settings.py:49`；`touch_manager.py` | strip → 大小写不敏感 | `auto` | 是 |
| `theme` | `desktop/themes.py:545` | strip → 大小写不敏感 | `default` | 是 |
| `fft_size` | `desktop/spectrum_widget.py:151`；C++ `settings_dialog` | strip → 数字字符串转数值 | `2048` | 是 |
| `fft_window` | `desktop/spectrum_widget.py:150` | strip → 大小写不敏感 | `Nuttall` | 是 |
| `fft_avg_frames` | `desktop/spectrum_widget.py:152` | strip → 数字字符串转数值 | `1` | 是 |
| `waterfall_palette` | `desktop/spectrum_widget.py` `_PlotState.wf_colors` | strip → 大小写不敏感 | `sdrpp`（SDR++ Turbo） | 是 |
| `tuning_step_hz` | 控制面板步进下拉（`step_combo`） | strip → 数字字符串转数值 | `10000` | 是 |
| `waterfall_depth_rows` | `desktop/spectrum_widget.py` 六档 `WF_DEPTH_*` | strip → 数字字符串转数值 | `256` | 是 |
| `demod_mode` | `mode_registry.py` analog ∩ `mbdsdr_ai/core/controller.py:43`（§13.2） | strip → 大小写不敏感 | `FM` | 是 |
| `gnss_baudrate`（本轮收窄） | `desktop/main_window.py:8426` 五档波特率 | strip → 数字字符串转数值 | `9600` | 是 |
| `agc_speed`（本轮收窄） | `desktop/control_panel.py:1332` / `desktop/main_window.py:3319` 四档 | strip → 大小写不敏感 | `medium` | 是 |
| `app_mode`（本轮收窄） | `desktop/main_window.py:2190 _restore_app_mode` | strip → 大小写不敏感 | `ide` | 是 |

**收窄范围说明**：`agc_speed` / `app_mode` 原先 `kind="text"`（消费端兜底、notes
为空）；`gnss_baudrate` 原先是无范围 `int`。三项本轮改为枚举，落盘/读回路径
统一归一并留痕。真正的自由文本 `callsign` / `gnss_port` / `record_dir` 没有受限
集合，不套三步（只保证转字符串）。

**落盘/读回等价性测试**（13 个枚举 × 3，自动随 `SCHEMA` 枚举项增删）：

* `test_every_enum_normalizes_spelling_before_judging`：写法变体（大小写 + 首尾
  空白）归一命中，说明含“归一”。
* `test_every_enum_legal_value_is_not_rewritten`：每个合法值原样通过、无说明。
* `test_every_enum_roundtrip_records_normalization_and_fallback`：写盘 → `load` →
  写法变体得规范值 + notes（含原值与归一值）；非法值得默认值 + notes（含原值），
  非法值不会静默变成另一个合法值。

## 14. A7 / A8 遗留收尾确认

| 遗留 | 状态 | 证据 |
|---|---|---|
| A7 瀑布深度六档枚举的非法值处理 | **已收** | schema `choices=(128,256,512,1024,2048,4096)`，帮助文案写明「非档位值（如 384）回落 256 并在状态栏说明原因」；`test_waterfall_depth_schema_is_six_tier_enum` + 本轮参数化 `384 → 256`（带 `migration_notes`） |
| A8 消光范围与 `set_extinction` 对齐 | **已收** | schema `minimum=0.0, maximum=0.5`（与 `rf_sky_view.EXTINCTION_K_MIN/MAX` 一致）；`RFSkyView.set_extinction()` 越界夹取并回显，`set_extinction_k()` 是**同一函数对象**的别名（`test_set_extinction_clamps_and_returns_effective_value`）；本轮参数化 `9.0 → 0.5`；端到端星数测试 `test_extinction_setting_end_to_end_changes_visible_star_count` 仍绿 |

## 15. 错位分组待裁定表（视觉冻结期只列表，不动布局）

原型核查口径：`D:\mbdsdr\output\mbdsdr-product\dist\index.html`（955 KB 交互意图基准）、
仓库 `mbdsdr-ui-mockup/index.html`、`D:\mbdsdr\.figma\284_*`（30 个节点目录，均为
小组件占位，最大 `284_131/index.jsx` 约 2.8 KB；按「设置/服务/语言/主题/瀑布/消光/
仰角」检索 0 命中）。**原型没有设置分组面板**，只有入口和标签。

| # | 项/组 | ① 现状页签归属 | ② 建议归属 | ③ 原型参照 |
|---|---|---|---|---|
| 1 | `ui_language` + `touch_mode` | 「通用」同组混排（语言行已有「重启后生效」橙色标识） | 保留「通用」；语言固定排组末并保留重启标识，**不建议为单个项开新页签** | **原型无参照**：`dist/index.html:444` 只有侧栏「视图设置」入口（i18n `sidebar.viewSettings`，L1743），没有分组面板；`.figma` 无设置节点 |
| 2 | `show_waterfall` / `waterfall_depth_rows` / `waterfall_smooth` | 显示与主题 / 频谱与解码（拆两页） | 三项统一到「频谱与解码」，`show_waterfall` 移过去（渲染参数同页） | **原型无参照**：`dist/index.html:579` 只有「频谱 · 瀑布」演示标签，无设置项参照 |
| 3 | `squelch_default_db` / `tuning_step_hz` | 「频谱与解码」，但实际控件在顶部控制面板 | 保留；help 已写明与顶部控件双向同步/换算入口 | **原型无参照** |
| 4 | `observer_lat` / `observer_lon` | 「卫星与多普勒」，同时驱动天空图/过境 | 保留；help 已写明两者共同决定过境，缺一为空 | **原型无参照** |
| 5 | 服务四项（RC/Web 开关与端口） | 独立「服务设置」右栏页签，不在「设置」面板内 | 保留独立页签（避免两个面板各持一套服务实例）；可发现性见 §16 | **原型无参照**：`dist/index.html:967` 仅在能力矩阵提到「音频/服务开关」，不是设置面板 |

## 16. 主窗口 → 远程控制端口的点击路径（实测）

接线：`main_window.py:6455-6461` 用 `_add_right_tab("服务设置", ServiceSettingsPanel, ...)`
挂载，`6470-6473` 用同样方式挂「设置」——两者是**同一右栏页签组的两个页签**，
不是父子层级。

| 步 | 动作 | 点击次数 |
|---|---|---|
| 1 | 右栏点「服务设置」页签 | 1 |
| 2 | 「远程控制 (TCP, GQRX/hamlib 风格)」组框内的端口行首屏可见（无组页签/子页） | 0 |
| 3 | 点端口 `QSpinBox` | 1 |

**结果：2 次点击 / 3 层可见层级（页签 → 组框 → 行）**。按协调方「≥4 步才进
可发现性线待判清单」的规则，**不列入**；从「设置」页签出发也只多 1 次切页签。

## 17. schema ↔ UI 双向一致性守卫（脚本生成，手改即红）

`tests/test_settings_ui_coverage.py` 钉住：正向（每个字段有 UI 入口或明确理由）、反向（desktop/ 的 settings 字面键都在 schema）、往返（每字段 `set → flush → load`，且归一说明留痕）。下表由
`python scripts/settings_inventory.py --write` 生成；手改块内数字会被
`test_inventory_table_matches_script` 判红。

<!-- settings-guard:begin -->

| 指标 | 数值 | 口径 |
|---|---|---|
| schema 字段数 | **58** | `config_schema.ALL_ITEMS` 全量 |
| 有 UI 入口 | **53** | 设置面板渲染 + 服务页签控件 + 内部键控件锚点 |
| 无 UI 但有明确理由 | **5** | 理由见「字段 → 位置」表的「说明」列 |
| 缺失（无入口且无理由） | **0** | >0 即守卫红 |
| 幽灵键（未在 schema 声明） | **0** | 扫描 desktop/*.py 的 settings 字面键 |
| source_commit | `91f36c27` | `git log -1 --format=%h -- desktop/config_schema.py` |

<!-- settings-guard:end -->

## 18. 损坏与恢复行为（实测）

守卫用例：[tests/test_settings_corruption_recovery.py](../tests/test_settings_corruption_recovery.py)（24 passed）。
下表是"造一份真文件 → 跑真实 `DesktopSettings.load`"的实测结论，不是设计承诺。

| 输入 | 实际行为 | 痕迹 | 可接受？ |
|---|---|---|---|
| 非法 JSON / 空文件 / 顶层是数组或字符串 | 不崩；原文件改名 `*.corrupt-时间戳`，回全部默认 | `last_error` 写明读取失败原因 + 备份路径；`corrupt_backup` 指向备份 | 可接受 |
| 数字字段给字符串（`sample_rate_hz: "abc"`） | 回默认 | `migration_notes`："无法解析为数字 'abc'，已回默认" | 可接受 |
| 数字字段给对象/数组 | 回默认 | 同上（逐键一条） | 可接受 |
| bool 字段给数组/对象（`show_waterfall: []`） | 回默认 `True`（不再按 Python 真值静默转 `False`） | `migration_notes`："布尔字段收到 list 类型，已回默认" | 可接受（本轮修） |
| 文本字段给对象（`callsign: {...}`） | 回默认空串（不再 `str(dict)` 混过去） | `migration_notes`："文本字段收到 dict 类型，已回默认" | 可接受（本轮修） |
| 越界：`peak_threshold_db: 999` / `bortle: 42` | 夹到上限 30 / 9 | `migration_notes`："高于上限 …，已夹到上限" | 可接受 |
| 越界：当前格式 `volume: -5`（有 v2 标记） | 夹到下限 0 | `migration_notes`："低于下限 0，已夹到下限" | 可接受（本轮加界） |
| 旧格式 `volume: -5`（无 v2 标记） | 夹到 0 → 换算 0 | 两条说明：超出 0–63 已夹取 + 量纲换算 | 可接受（本轮修：原来静默变 0） |
| 缺键 | 按默认补齐 | 不写 notes（这是版本升级的正常路径）；`has_file_key()` 可区分"原文件里有"与"补齐" | 可接受 |
| 多余未知键 | 不进设置表面；`migration_notes` 列出键名 | 写盘时按磁盘现值合并，未知键**保留在文件中**（旧版本不吃掉新版本设置） | 可接受（本轮修：原来静默丢） |
| `sample_rate_hz: 999000000`（999 MS/s） | 配置层**接受，不改不夹**；控制面板显示时按设备能力打 ⚠ | `migration_notes` 无记录；控制面板 `sr_label` 变"采样率 ⚠"、双 tooltip 写原因并 `logger.warning` | 可接受（不拦是设计，失败可见） |

**采样率为什么没有上限**：采样率的事实源是"当前设备能力"，不是 schema。
`mbdsdr_ai/sdr_backend.py` 的 `network_iq` 后端声明可达 1 GHz，所以 schema 层
无法把 999 MS/s 判成非法。**实测（2026-11-06，offscreen）**：把
`sample_rate_hz: 1000000000` 写进配置文件、以 RTL 11 档（0.250–3.200 MS/s）
启动，修复前的真实 `MainWindow` 会**静默吸附**到 3.200 MS/s：磁盘仍是
1 GHz、状态栏无提示、UI 与磁盘不一致。修复后（`ControlPanel.set_sample_rate`
能力前置校验）：

```
applied= 3200000.0
label= '采样率 ⚠'
combo_text= '3.200 MS/s'
label_tip= 配置请求 1000.000 MS/s 超出当前设备能力 [0.250 MS/s, 3.200 MS/s]，
           已按最近档 3.200 MS/s 显示（配置文件未改）
combo_tip= 同上
```

即：**不静默接受，也不回写配置**——用户意图（1 GHz）留在文件里，界面用
⚠ + tooltip 说明"当前设备做不到、显示的是最近档"。选回合法档位时提示自动
清除。断言见 `tests/test_settings_robustness_extras.py::test_out_of_capability_sample_rate_is_flagged`。

### 18.1 原子写与并发（生产侧）

写盘路径：跨进程锁（`desktop_settings.json.lock`）→ 锁内读磁盘现值 →
按**本次改动的键**合并（未知键保留）→ 写**唯一临时文件**
（`<path>.<pid>-<uuid>.tmp`）→ `os.replace`。三点缺一不可：

| 场景 | 修复前实测 | 当前实测 |
|---|---|---|
| 两个进程各写 100 次 | 63 + 13 次 `PermissionError`；最终文件只剩后写者的字段（A 的 `frequency_hz`/`callsign` 被 B 的旧快照顶回默认） | 0–2 次锁超时（`last_error` 报"本次未写入，稍后重试"，保留脏标记下次重试）；最终 JSON 完整，A/B 四字段全在，无 `.tmp` 残留 |
| `os.replace` 失败（磁盘满/只读） | — | 不抛；`last_error` 报"设置保存失败"；旧文件字节不变；临时文件被清理 |
| 同一次写同一个键 | — | 后写者胜（逐键 last-write-wins），不同键互不影响；**输的那次留痕**：赢了但看到磁盘现值偏离自己基线时 `logger.warning("设置键 X 被并发写入覆盖：磁盘值 <输家值> → 本次值 <赢家值>")` |

### 18.2 迁移链

* v1 文件（`volume` 存在、无 `volume_scale_v2`）：`42` → `67`，标记写 `true`，
  `migration_notes` 记"0–63 量纲 42 已换算为 0–100 量纲 67"。
  迁移结果会标脏并随下次 `flush`（含退出时）落盘；二次读取不再迁移（幂等）。
* 旧格式越界（`-5`）：先夹到寄存器范围 0–63（记说明），再换算，最终 `0`。
* settings 后端**没有** default 为 `None` 的字段（用例
  `test_settings_backend_fields_all_have_defaults` 钉住）；`observer_lat/lon`
  的 `default=None` 属 `gui_config` 后端，不在 `desktop_settings.json` 内。

### 18.3 反证（守卫有牙）

`test_removing_type_check_makes_the_guard_red` 把 `sample_rate_hz` 的 `kind`
临时改成 `text`（等价于删掉数字类型校验），同一份 `"abc"` 文件立刻被原样接受、
且不再留痕——证明上面"类型错 → 回默认 + note"确实由校验代码兜住，不是测试
自己写死的期望。

### 18.4 锁超时后重试是否真的发生（实测）

`test_lock_timeout_keeps_dirty_and_next_flush_writes` 用 monkeypatch 让第一次
`_exclusive_lock` 返回"未拿到锁"，实测序列：

1. 第一次 `flush()`：`last_error` = "配置写锁等待超过 2s … 本次未写入，稍后重试"，
   `_dirty` 仍为 `True`、`_dirty_keys == {"theme"}`，配置文件**未被创建**；
2. 第二次 `flush()`：同一份内存状态重试，文件出现且 `theme == "dark"`，
   `_dirty == False`、`_dirty_keys` 清空、`last_error == None`。

即：脏标记不是摆设，下一次 flush（防抖定时器或退出）**确实会把那次没写进去的
改动落盘**。另有 `test_single_instance_edit_is_not_a_false_overwrite` 反证
并发告警不会把"自己改自己的值"误判成覆盖。

### 18.5 同名键并发覆盖：谁赢、有没有留痕（两进程实测）

探针：两个独立 Python 进程各自 `load`（基线都是 SEED）→ 同一时刻各写
`callsign` → `flush`，跑 20 轮。

| 指标 | 实测（20 轮） |
|---|---|
| 谁赢 | 后拿到写锁并落盘者：A 13 / B 7（随机分布，没有固定赢家） |
| 覆盖留痕 | **20/20 轮**出现一条 `被并发写入覆盖` warning，且文案里带**输家的值**（`磁盘值 STATION-A → 本次值 STATION-B`） |
| 是否引入冲突解决 | 否（无法判断谁"对"；后写者胜，只保证失败可见） |

补充：若第二个进程是在第一个进程**写完之后**才 `load`，它读到的是对方的
新值、再改成自己的值——这属于"看到现值后的正常编辑"，不产生告警；只有
"我们 load 之后、flush 之前磁盘被别人改过"（真正的丢更新）才告警。
这个无法区分的情形已登记为已知限制，见 §18.8。

### 18.6 显示采样率的入口清单（逐个核对，2026-11-06）

| # | 入口 | 是否可能显示"设备做不到的值" | 现状 |
|---|---|---|---|
| 1 | 控制面板采样率下拉 + "采样率"标签（`control_panel.py`） | 是（配置恢复/外部 `set_sample_rate` 可塞任意值） | **已加能力前置校验**：不在当前档位时标签变"采样率 ⚠"、双 tooltip 写请求值/能力区间/实际显示档，`logger.warning` 留痕；配置原值不回写。突变见 §18.7 |
| 2 | 顶栏状态栏 `status_sr`（`main_window.py`） | 否 | 取值是后端回报的**实际生效** `SDRStatus.sample_rate_hz`，不显示请求值；所以不会出现 1 GHz 这种"不可能的值"。但它也不提示"配置里的请求值未生效"——这是剩余缺口，`main_window.py` 当时被其他线持有，本轮未改 |
| 3 | 连接设备参数档的采样率下拉（`main_window.py` 的 `sr_combo`） | 否 | 选项来自 `device_capabilities.sample_rate_options(device)`（设备能力表），没有自由输入；设备不报范围时只显示"未知（默认）"一项 |
| 4 | 设备面板手工输入（`device_panel.py` 的 `sr_edit`） | 否 | 连接前用 `check_range(report,"sample_rate_range",sr)` 校验：越界弹"采样率超出设备能力"并拒绝；范围未知时状态栏写"采样率范围未知，无法校验；将以 … 下发"，不假装通过 |
| 5 | 设置页（`settings_panel.py`） | 否 | `sample_rate_hz` 是内部项（`exposed=False`），设置页没有该行；只能手改 JSON，手改值启动后由 #1 入口提示 |
| 6 | SDR 工具栏 / 顶栏工具栏 | 否 | 工具栏只有频率/模式/带宽，没有采样率字段 |

结论：能"凭空显示一个设备做不到的采样率"的只有 #1（配置恢复路径），已修（取证 `bf2db0d2` — `desktop/control_panel.py:2070` — `超出当前设备能力`（基准 `b4c2d1f9`）（基准 `b4c2d1f9`，该行 blame））；
其余入口要么读设备真值、要么只提供能力档、要么显式拒绝并报错。

### 18.7 schema 为什么不加 1 GHz 上限：按后端能力逐条判定

采样率的事实源是"当前设备的可接受范围"，schema 只能声明"这个字段是浮点 Hz"。
同一数值在不同后端合法/非法如下（声明值取自 `mbdsdr_ai/sdr_backend.py` 各
`SDRDevice(... sample_rate_range=...)`）：

| 后端 | 声明的采样率范围（Hz） | 1 GHz（1 000 000 000） |
|---|---|---|
| `network_iq`（`NetworkIQBackend`） | 1 – 1 000 000 000 | **合法**（恰为上界） |
| `rtl_sdr`（`RTLSDRBackend`） | 225 001 – 3 200 000 | 非法（超出上限） |
| `ai_sdr_mini`（`AISDRMiniBackend`） | 48 000 – 48 000 | 非法 |
| `hackrf`（`HackRFBackend`） | 2 000 000 – 20 000 000 | 非法 |
| `usrp`（`USRPBackend`） | 100 000 – 56 000 000 | 非法 |
| `plutosdr`（`PlutoSDRBackend`） | 521 000 – 61 440 000 | 非法 |
| `file`（`FileIQBackend`，离线回放） | 1 – 61 440 000 | 非法（采样率来自录制文件） |
| `soapy`（`SoapySDRBackend`） | 由驱动上报，可能未知 | 取决于驱动；未知时 UI 只显示"未知"并拒绝编造档位 |

如果 schema 硬写 `maximum=1e9`，对 `network_iq` 恰好合法、对其它所有后端都
"合法但设备做不到"——上限拦不住真正的错误（数值合法、能力不满足），反而
让 schema 冒充能力事实源。所以判定放在"有当前后端能力表"的 UI/连接路径。

非法时提示走哪条路径：

1. **配置恢复 / 外部塞值** → `ControlPanel.set_sample_rate`：选最近可见档显示，
   标签 `采样率 ⚠` + 两个 tooltip（`配置请求 X 超出当前设备能力 [lo, hi]，已按
   最近档 Y 显示（配置文件未改）`）+ `logger.warning`；磁盘原值不回写。
   - 范围内但非精确档（连续后端只暴露两端，如 network_iq 请求 999 MS/s）文案
     是"不在当前可见档位"，不诬称"超出能力"。
2. **用户在下拉里选档** → 只能选到能力表里的值；若设备实际拒绝（声明范围
   边缘但不接受），`_on_sample_rate_changed` 显示"该采样率未被设备接受
   （保持 …）"并把控制面板回读为实际生效值。
3. **连接前手工填** → `device_panel` 的 `check_range` 直接拒绝并弹
   "采样率超出设备能力"；范围未知则如实提示"无法校验"后放行。

断言：`test_out_of_capability_sample_rate_is_flagged`（RTL 1 GHz → ⚠）、
`test_in_range_rate_outside_visible_gears_is_not_called_over_capability`
（network_iq 999 MS/s → "不在当前可见档位"）、
`test_exact_upper_bound_of_network_iq_is_not_flagged`（1 GHz 合法 → 无 ⚠）。

### 18.8 已知限制：后写者若在对方落盘之后才 `load`，覆盖无痕

**现象**：两个进程同时改同一个键，只有"先 `load`、后 `flush`，且 flush 前
磁盘已被别人改过"的那一方会触发 `被并发写入覆盖` warning。若 B 在 A 落盘
**之后**才 `load`，B 读到的基线就是 A 的新值，B 再改成自己的值——文件层面
与"看到现值后的正常编辑"完全一样，无痕。

**为什么无法区分**：磁盘上只有值，没有"这行是谁、什么时候写的"。`load` 之后
的基线只能证明"此后没人写过"，无法证明"此前这个值是并发写还是上次会话遗留"。
区分需要额外的持久化元数据。

**真要解决需要什么**（本轮不做）：单靠"世代号/版本号"**不够**——B `load`
到 `rev=5` 时仍无法判断这 5 是 A 刚写的还是昨天写的。要识别"写发生在本实例
启动之后"，需要落盘**写入时间 + 写者身份**：

```json
"_meta": {"rev": 5, "last_write_at": 1762400000.123, "writer": "<pid-or-uuid>"}
```

本实例在启动时记下 `started_at`；`load` 读 `_meta.last_write_at`，若它晚于
`started_at`（同机时钟偏差可忽略），就说明"本进程启动后别的进程写过文件"，
B 也能对这次覆盖留痕（但仍无法还原 A 的意图，只能证明"被并发覆盖"）。
更严格的做法是活动实例表（锁文件 + 心跳），成本更高。

代价：文件格式变更、旧版迁移、依赖墙钟；收益只是"多一条 warning"，写盘仍是
last-write-wins。故本轮只登记、不实现。

**边界**：当前告警覆盖窗口 = 本实例 `load` → `flush`；窗口外（含"对方先写、
我方后 load"）不可见。即便无痕，也不会丢"多份配置"：每次写入都是完整 payload，
丢的是被覆盖的那个键的旧值，磁盘上仍有赢家的完整配置。

### 18.9 数值型恢复项的逐个审计（除采样率外，2026-11-06）

口径与 §18.6 的采样率一致：**恢复 setter 只改控件显示，不向 main_window 发
变更信号，因此不直接下发后端**；真正的下发发生在 `_connect_backend`（连接时
参数）或用户再次操作控件时。逐项判"会不会塞进后端做不到的值 / 有没有可见
提示 / 缺口在哪"：

| 项名（settings 键） | 恢复路径 | 现在会不会塞进后端做不到的值 | 有没有可见提示 | 缺口在哪 |
|---|---|---|---|---|
| `frequency_hz`（取证 `abc52bd8` — `desktop/control_panel.py:1744` — `全局调谐范围`（基准 `abc52bd8`）（基准 `abc52bd8`，该行 blame）） | `_apply_restored_settings` → `control_panel.set_frequency_hz`（全局钳位 10 kHz–6 GHz）；连接时 `_connect_backend` 把 `control_panel.get_frequency_hz()` 交给 `backend.set_frequency` | 恢复本身不下发；连接时会把钳位后的值下发。若超出 `backend.device.frequency_range`，基类 `set_frequency` 直接 `return False`（不设 `status.error`），调用处只 catch 异常、不检查返回值 → **后端未生效、界面仍显示配置值** | 本轮补：恢复被全局钳位时 `freq_input` tooltip 追加「⚠ 配置请求 X 低于/高于全局调谐范围 […]，已按边界 Y 显示（配置文件未改）」+ `logger.warning`；合法值还原静态说明。**设备能力层越界下发仍无提示** | 设备能力校验缺在 `main_window._connect_backend`（该文件被操作逻辑线持有，补丁口径见 §18.10 末尾）。本行其余部分已修 |
| `sample_rate_hz`（取证 `bf2db0d2` — `desktop/control_panel.py:2070` — `超出当前设备能力`（基准 `b4c2d1f9`）（基准 `b4c2d1f9`，该行 blame）） | `control_panel.set_sample_rate`（最近档 + ⚠/tooltip/warning） | 恢复值不下发；连接时下发的是对话框档位（`device_panel.sr_edit` 已有 `check_range`）或自动连接常量 2.048 MS/s | 有（§18.6 已修） | 无（"恢复值不参与连接"见 §18.10 的 `status_sr` 口径） |
| `gain_db` | `control_panel.set_gain`（未连接按 [0, 49] dB 钳位）；连接后 `main_window` 调 `control_panel.set_gain_range(0, device.max_gain)` 收放滑杆 | 恢复值不下发（连接用 `gain` 参数=对话框值/常量 20；AGC 开时更不下发）。连接后收放滑杆时，QSlider.setRange 会把超界值夹到设备上限并触发 `valueChanged`——此前会经 `_on_gain_changed` 写回 `settings` | 本轮补：`set_gain` 被钳位时 `gain_slider` tooltip 追加「⚠ 配置请求 X dB 超出未连接时的显示范围 [0, 49] dB，已按 Y dB 显示（配置文件未改）」；`set_gain_range` 夹值时追加「⚠ 当前增益 X dB 超出所连设备能力 […] dB，已按 Y dB 显示（配置文件未改）」，并 **blockSignals 防回写** | 无能力越界缺口；"恢复值不参与连接下发"属 main_window 面（行为与 `agc_enabled` 同：恢复的是界面意图，不是连接参数） |
| `bandwidth_hz`（取证 `abc52bd8` — `desktop/control_panel.py:2115` — `解调带宽不在当前可见档位`（基准 `abc52bd8`）（基准 `abc52bd8`，该行 blame）） | `control_panel.set_vfo_bandwidth`（无精确档位时选最近可见档） | 恢复本身不下发；连接时 `_connect_backend(bandwidth=…)` 默认 0.0（自动），恢复值不下发。用户之后再选档才走 `_on_vfo_bandwidth_changed` → `backend.set_bandwidth` | 本轮补：替换时 `vfo_bw_combo` tooltip 追加「⚠ 配置请求 X Hz 解调带宽不在当前可见档位，已按最近档 Y Hz 显示（配置文件未改）」+ `logger.warning`；精确命中/用户选档/切模式时还原静态说明 | 静默替换已修；"恢复值不下发"在 main_window 面（与之相对，用户手动选档的值是下发的） |
| `ppm` | **无 settings 键**（`config_schema.py` 无此键），无恢复路径 | 否：只有连接对话框 `ppm_spin`（控件范围 -1000–1000）与 rtl_tcp 构造参数 | 不适用 | 无 |
| `offset_tuning` / `dc_removal` / `iq_balance` | **无 settings 键**，无恢复路径（`set_offset_tuning` 等只在用户操作时下发） | 否（每次启动回到默认） | 不适用 | 无（如需持久化，属功能缺口而非能力缺口） |
| `agc_enabled` | `control_panel.set_agc`（bool） | 否（无越界概念）；恢复值不参与连接下发 | 静态 tooltip 说明勾选语义 | 无能力缺口；"恢复值不下发"同上 |
| `agc_speed` | `control_panel.set_agc_speed`（枚举归一，非法回落 medium） | 否（音频 AGC 档位，非硬件能力） | 下拉自解释 | 无 |
| `volume` | `main_window` 恢复 → `control_panel.set_volume`；schema 0–100、slider 0–100 | 否（音频增益，非 SDR 后端能力） | 滑块即时读数 | 无 |
| `squelch_default_db` | 桌面 DSP 默认余量；schema [-100, -20] | 否（不下发 SDR 硬件；语义为余量刻度） | 滑块即时读数 | 无 |

**落库状态（2026-11-06 03:00）**：`desktop/control_panel.py` 被 `采样率真值线`
claim（pid=7052，acquired 02:49，TTL 至 03:49）。表中标注「本轮补」的
control_panel 改动**已完成并本地验证**，但按占用纪律不在持有期内提交；等释放后
与 `tests/test_settings_robustness_extras.py` 同一提交落库，交接说明见
`docs/pending-patches/2026-11-06-restore-capability-hints.md`。`frequency_hz` 的
设备能力层与 `status_sr` 仍按 §18.10 转给 `main_window.py` 持有线。

**不在本表**：`sky_pressure_hpa`、`sky_temperature_c`、`bortle`、`peak_threshold_db`、
`sky_extinction_k`、`pass_min_elevation_deg`、`pass_window_hours`、`rc_port`、
`web_port` —— 这些是本地天文计算/服务端口项，**不向 SDR 后端下发**，schema
边界即校验，不适用"设备能力"判定。

**本轮修复的共同做法**（与 §18.6 采样率一致）：恢复值被替换/钳位时——
① 控件 tooltip 追加「⚠ 配置请求 … 已按 … 显示（配置文件未改）」，保留原静态说明；
② `logger.warning` 留痕；③ **不把替换后的值写回 `desktop_settings.json`**（用户
原始意图保留）；④ 请求值与显示值相等时不得添加任何字符（用户再次操作后提示清除）。
`set_gain_range` 还额外 `blockSignals`，阻断 QSlider 夹值经 `_on_gain_changed`
写回配置。

### 18.10 `status_sr`（`main_window.py:2710`）判定口径（转操作逻辑线）

**目标**：状态栏的采样率读数必须能回答"配置请求的采样率到底生效了没有"，
且**不得**给正常情况添加任何修饰。

**比对对象**
- 请求值：`self.settings.get("sample_rate_hz")`（配置文件原值，不做归一）；
- 生效值：当前活跃后端的真实值 `backend.get_sample_rate()`（等价于
  `SDRStatus.sample_rate_hz`，各后端在 `connect()`/`set_sample_rate()` 后写入
  实际生效档，不保证等于请求值）。

**判定规则**
1. 无活跃后端、或生效值为 `None`/NaN/≤0（后端未报告）→ **不比较**，保持现状
   （`采样率: —`），不追加任何字符；
2. 请求值缺失/非法（`None`/NaN/≤0）→ **不比较**，不追加；
3. 否则按浮点近似比较：`math.isclose(requested, effective, rel_tol=1e-6,
   abs_tol=1.0)`（采样率是整数 Hz，1 Hz 以内视为相等；禁止逐字符串比较）；
4. 相等 → 文本必须是 `采样率: {format_sample_rate(effective)}`，**不得**追加
   括号、空格、星号或任何字符；
5. 不等 → 在既有读数后追加固定格式：
   `采样率: {format_sample_rate(effective)}（配置请求 {format_sample_rate(requested)} 未生效）`
   （两个数值都走 `format_sample_rate`，即 `MS/s`、3 位小数，与 §18.6/§U-03
   同一口径；中文全角括号，前后无额外空格）。

**为什么是"追加"而不是"替换"**：状态栏的主读数永远是**后端实际生效值**，
配置请求只作为括号里的解释；绝不能把请求值伪装成生效值。

**反证设想**（给持有线的验收用例）
- 配置 `sample_rate_hz = 1_000_000_000`（1 GHz），假后端 `get_sample_rate()`
  返回 `3_200_000`（3.2 MS/s）→ `_update_status_bar` 后 `status_sr.text()`
  必须包含 `未生效`，且同时出现 `3.200 MS/s` 与 `1000.000 MS/s`；
- 配置 1 GHz、后端生效 1 GHz（如 network_iq 真实支持该档）→ 文本**不得**包含
  `未生效`，且与"不比较"分支输出逐字符相同（例如
  `采样率: 1000.000 MS/s`）——用 `==` 断言整串，防止偷偷加空格/符号。

**与恢复链的关系（已知设计缺口，一并转交）**：目前启动自动连接固定用
`sample_rate=DEFAULT_SAMPLE_RATE_HZ`，手动连接用对话框档位；`_apply_restored_settings`
恢复的 `sample_rate_hz` 并不参与连接下发。因此上述口径一旦落地，只要配置文件
与连接参数不同，状态栏就会持续显示「未生效」——这是**如实反映**，不是误报。
两条出路由持有线裁定：(a) 连接时把恢复值作为首选档下发（先过 §18.7 的设备
能力校验，后端不支持则由后端按最近档回落）；(b) 保留现状，把持续「未生效」
作为可观测的已知限制。无论选哪条，**不得**通过改写配置文件来消除这句提示。

**同批转交：`frequency_hz` 连接下发缺口补丁口径**
- 位置：`_connect_backend` 中 `backend.set_frequency(default_freq)`（约 3673 行）；
- 改法：记录返回值 `ok = backend.set_frequency(default_freq)`；调用前用
  `backend.device.frequency_range` 判定，越界或 `ok is False` 时向状态栏追加
  `初始频率 {请求值} 超出设备能力 [{lo}, {hi}]，未下发`，并**保留配置原值**
  （不写回、不把界面显示改成钳位值之外的值）；基类 `set_frequency` 越界时
  只是 `return False`，不写 `status.error`，所以调用处必须自己检查返回值；
- 反证：假设备 `frequency_range=(24e6, 1766e6)` + 配置 `frequency_hz=2.4e9`
  → 连接后状态栏必须出现「超出设备能力 / 未下发」；配置落在范围内且
  `set_frequency` 返回 True → 不得出现。
- 同位置如要一并修 `bandwidth_hz` 恢复值不下发：把调用处
  `backend.set_bandwidth(float(bandwidth))` 的实参改为"恢复后可见档位"
  （当前 `_connect_backend` 默认 `bandwidth=0.0`），取值来源必须是
  `control_panel` 的当前解调带宽，不得直接读配置原值（原值可能不在可见档位）。


