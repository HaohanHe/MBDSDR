# 限制总账（Limitations Register）

> 证据状态：E4——本文件数字未逐条绑定原始件/复跑命令，引用前须复核（判据见 docs/evidence-standard.md）。
> 本篇结论未经 commit 取证，引用前须复核（判据见 `scripts/verify_claims.py`；补齐四元组 `<结论> — <hash> — <path>:<line> — <改动后字面量>` 后可摘除本行）。

> 维护口径：**P11 集成体检（2026-11-04）汇总**。本表只回答一个问题：
> 这个能力是「真验过」，还是「只用合成信号/假后端自测过」，还是「根本没验」。
>
> 三档定义：
> - **真验过**：有真机、真实样本或第三方真值背书（可写出证据文件/命令）。
> - **仅自测**：只有本仓合成 fixture、假后端或单测自洽，不构成外部验证。
> - **未验证**：本轮环境物理上做不到（无硬件/无过境/无 key/无网络/待用户决策）。
>
> 纪律：未验证项不得在汇报或文档里写成「已验证」。数字均为本轮实测快照，
> 会随提交浮动；以各条「复跑条件」里的命令重新取数为准。
>
> 编号口径：主表（第 1–5 节）与各附录**各自独立编号**，因此同一编号可能
> 出现在不同附录（例如主表 L43 是云台误差口径，附 E L43 是三后端
> `tx_verified`）。引用时必须带附录名（「附 E 的 L43」），只写 `Lxx`
> 视为歧义；2026-12-13 复核时发现 5 组同号（L43/L44/L48/L49/L68），
> 属本地命名空间而非漏改编号。

## 0. 一页判读

| 档位 | 条目 |
| --- | --- |
| 真验过 | RTL-SDR（FC0012）七环验收 R1–R5/R7；NanoVNA 真机 SOLT；FT8 外采 WSJT-X 官方样本；ADS-B 外采 dump1090 全量清单；LRPT 外采 TU Berlin 实录；GPS C/A IS-GPS-200E 矢量；DVB-S2 BCH/LDPC KAT |
| 仅自测 | 全量工具面与 schema 一致性；AI 上下文预算/工具裁剪/并发取消/错误恢复；录音库 P9 全系列；TLE 编号三方校验；发射门/状态机/半双工互斥（假后端）；天空/云台编排；端到端场景 A/B/C（假模型 + 合成 IQ/音频 + 时间拨盘，跨模块数值自洽） |
| 未验证 | 真实发射（PlutoSDR）；云台/rotator 闭环；真过境 APRS/NOAA-APT/Meteor OTA；真实 LLM 联调（工具选择/流式取消/token 计数）；celestrak/NTP/open API 实时网络；arm64 Chromebook 真机；听感验收；HackRF / USRP / Soapy / Pluto / BladeRF / LimeSDR 六个后端的**真机链路**（跨进程占用判据只用假后端验过，见附 U） |

## 1. 待真机（有代码、无硬件）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L1 | 发射链路真发（CW/IQ/回放发射/TC 上行） | 发射线 `2aa912c`/`6094b87`/`322aba4`/`899882c`；`tests/test_tx_no_hardware.py` 用假后端 | 仅自测 | PlutoSDR + 衰减器/假负载 + 一台接收机；设 `MBDSDR_TX_BANDS` 与 `MBDSDR_TX_TOKEN`，先失败路径（未 arm/错 token/超频段）再真发 |
| L2 | 云台/rotator 闭环（`gimbal_track_satellite`、`sky_gimbal_follow`、`gimbal_rssi_sweep`） | 天空/云台线；`sdr_tools._gimbal_rssi_sweep`（`agent.sdr_manager.get_active()` 先例） | 仅自测（误差口径边界见 L43） | 真 rotator（串口 RPRT）+ 真实过境；先验 `gimbal_read_pose` 回读一致，再验跟踪 |
| L4 | 听感验收（链内 AGC、长时音高漂移） | 同上文档「不可验声明」；本轮全程 `MBDSDR_NULL_AUDIO=1` | 未验证 | 用户放行声卡后人工听；数据面（导频/RMS/频谱含量）已另行验证 |
| L5 | NanoVNA 命令细节（`vbat`/`freqoffset`/`edelay`/`averages`） | `docs/learn/nanovna/protocol-study.md` 逐行标「待真机验证」；SOLT 已于 2026-10-23 真机验过 | 部分真验 | 真机逐条发命令并记录回显；单位/上限语义以实测为准 |
| L6 | 物理 arm64 Chromebook 启动/USB 直收/rtl_tcp | `docs/CHROMEOS_CROSTINI_SDR.md`（qemu 交叉编译已过，物理机未验） | 未验证 | 真机启动 + `QT_QPA_PLATFORM=offscreen` ctest + USB 直收 |
| L43 | 云台追踪误差口径：指令侧 vs 机械侧 | 天空/云台线 `25740f82`/`cac5d1a7`；`PointingErrorRecorder` + `MainWindow.gimbal_tracking_report()` / `gimbal_accuracy_text()`；模拟服务器 `scripts/hw_acceptance/rotctld_sim.py` + `ring5_gimbal_sim.py` | 仅自测 | 真 rotator/IMU；`pose_error_by_source.readback.samples > 0` 后 `pose_*` 才可作机械精度；模拟过境的 0.2° 不得对外称云台精度；UI 与文档在不可报时都写原因（tooltip/停机文案），绝不显示 0°。**模拟 rotctld 服务器只给「理想电机 + 传输延迟 + 量化 + 抖动」，不含齿隙/风力/电机曲线；其结论状态恒为 `SIMULATED`，不计 PASS，且 `mechanical_accuracy_claimable` 在模拟下永远 False**（`rotctld_sim` 的姿势样本进 `pose_error_by_source.simulated`，`readback` 桶必须 0 样本） |
| L44 | 7Timer ASTRO 视宁度/透明度运行时预报 | 官方文档 <https://www.7timer.info/doc.php?lang=zh-CN>；2026-11-29 用文档示例站址核到真实 JSON 的 `product/init/dataseries` 与 1–8 分档；代码接 `space_weather.astro`、`tonight.astro`、`sky_panorama` 与桌面 tooltip | 仅接口契约核对；本机未运行自动化测试，未做预报准确度或跨源校准。官方条款要求非商业使用并请作者知会，通知尚未代发 | 不得把数值预报称作实测，不得并入现有经验观星指数，不得用于商业分发而无另行授权 | 另一台电脑跑 `tests/test_space_weather_propagation.py`、`tests/test_tonight_sky.py`、`tests/test_sky_panorama.py`、`tests/test_ui_gap_fill.py`；真实网络记录 `init/fetched_at` 与缺测；商业用途前联系提供方 |

## 1.1 已结案：ADS-B 1090 MHz（本机物理不可达，不是待办）

| 编号 | 条目 | 结论 | 证据 | 后续 |
| --- | --- | --- | --- | --- |
| ~~L3~~ | ADS-B 1090 MHz 接收 | **结案**：本机物理不可达——当前棒子（FC0012）频率上限不足，需 R820T 系 | 2026-11-06 本机实测：948.5 MHz 写频回读一致；948.6/950/1000/1090 MHz 均报 `LIBUSB_ERROR_IO "Could not set center_freq"` + `[FC0012] no valid PLL combination found`（`docs/pending-patches/2026-11-06-limitation-adsb-1090-fc0012.md`；探针原件未入库，E3 不可复跑） | **不是待办**，不等设备；换 R820T/R820T2 后另起验收 `python scripts/real_hw_acceptance.py --ring 6` |

## 1.2 外部阻塞登记（Task 62；只登记，不以合成数据宣称完成）

| 编号 | 阻塞项 | 已验证到哪一步 | 未验证什么 | 不得如何宣称 | 解除条件 / 复跑 |
| --- | --- | --- | --- | --- | --- |
| X1 | **QGIS 本体不可导入** | GeoJSON 导出契约按 RFC 7946 生成（`scripts/export_geojson.py`），字段/坐标单测通过，产物是合法 JSON；只交付契约与导入说明 | 未在 QGIS（本机无 QGIS 本体）里实际打开图层、核对 CRS、中文属性、几何有效性 | 不得用合成/手写 GeoJSON 或本仓导出样本宣称「QGIS 互操作已验证」；验收清单对应项保持未勾选 | 安装 QGIS LTR 后，按 `docs` 导入说明逐项截图核对；在此之前互操作状态只算 `not_verified` |
| X2 | **真实 DeepSeek 权重/服务缺失** | 已验证到 provider 协议与请求构造、离线拒绝信封、假模型端到端链路、工具选择规则替身；token 估算仅为启发式 | 未联调真实 DeepSeek 服务或本地权重：工具选择准确率、流式取消/中断、真实 token 用量与计费、错误恢复 | 不得用假模型、脚本回放或合成回复宣称模型效果；不得把启发式估算当真实 usage | 提供真实 API key/endpoint 或本地权重后，跑 `scripts/ai_intent_regression.py` 与流式取消用例并记录真实 usage |
| X3 | **真实多类 IQ 样本缺失** | 已验证到合成 fixture 链路，以及单类真实 FM OTA 样本（`tests/fixtures/real_fm_88m1`）的 12 项真实性验证；AMR/DAB/DMR 等在无样本时显式拒绝 | 未验证多类真实 OTA/IQ（AMR、DAB、DMR、FT8、APRS、Meteor 等）的解码正确率与误码边界 | 不得用正弦/合成 IQ、空结果或「链路跑通」宣称解码通过；证据等级只能标 `synthetic_only` / `no_sample` | 采集真实多类样本后接 `scripts/decode_captures.py` 与对应 golden 用例，逐类登记命中/失败 |
| X4 | **手机端无 Flutter SDK** | 已验证到源码与跨语言 catalog 的静态钉扎（工具面/域集合一致性）；帮助页与 i18n 门禁测试在有 SDK 环境可跑 | 未编译、未跑 `flutter test`、未安装到真机；相机/GNSS/权限路径未验证 | 不得用未编译源码、UI mockup 或模拟截图宣称手机端可运行；验收清单对应项保持未勾选 | 安装 Flutter（SDK 约束 >=3.9）后执行 `flutter gen-l10n && flutter test`，再接真机验证相机/定位 |

## 2. 待真样本（有链路、无真实信号）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L7 | APRS / NOAA-APT / Meteor LRPT OTA 解码 | `docs/real_hw_acceptance_20261103.md` 环 6 | 未验证（文件级真录另有验证） | 等在轨过境/本地台活动，`python scripts/real_hw_acceptance.py --ring 6 --aprs-seconds 120` |
| L8 | FT8 本机 OTA 自采 | `docs/learn/capability-map.md`（外采真值 5/14 命中，本机 OTA 记录为零） | 部分真验（外采真值） | 自架天线录一段 OTA wav 接 `tests/test_ft8_wsjtx_golden.py` 同链 |
| L9 | LRPT Gardner 环修复（默认关） | 协作台账「LRPT 队列#9」（实验已测未入库；`mbdsdr_ai/lrpt_modem.py` 属他线在途，未代改） | 仅自测 | 用真实 Meteor 过境样本跑开关对照；先等该文件不在途 |
| L10 | 录音库迁移/回收站/损坏索引 | 录音库线 `b55420b`/`2de82f3`/`f902ba7`/`613665e`/`c4b1b36`/`8a3940d` | 仅自测（合成库 + 临时目录） | 复制一份真实录音库副本（不碰原件）跑迁移预演与回收站路径 |
| L11 | JAMX01 活动真过境 SSTV/SSDV | `docs/learn/phase34/event-rx-runbook.md`（多处【待真机确认】） | 未验证（合成级联 IQ 已出图） | 活动窗口真过境；SSTV 制式/行数与 SSDV 包流现场核对 |

## 3. 待真模型（有 agent、无真实 LLM）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L12 | token 预算与上下文压缩 | AI 线 `9ba99c3`（P7.3）；`context_manager.estimate_tokens` 在 tiktoken 缺失时按启发式估算 | 仅自测 | 装 `tiktoken` + 真模型，对同会话同时记录估算值与 usage 实际值 |
| L13 | 工具选择准确性 40/40 语料 | AI 线 `4da1944`（P7.1）；语料为自建；P12 已补离线因果探针 `tests/test_ai_tool_selection_semantics.py`（规则替身证明提示词/候选集改变选择，非真模型） | 仅自测 | 真模型跑 `scripts/ai_intent_regression.py`；语料是否够用待用户拍板 |
| L14 | 流式取消 / 错误恢复不谎报 | AI 线 `121b0b1`（P7.2）、`a7cfe3a`（P7.4）；测试用假模型 | 仅自测 | 真 provider 触发流中断/取消/超时，核对终态与计费留痕 |
| L15 | `tool_choice` 的 required/none/指定函数名 | `docs/learn/model-tool-calling/04-sf-chat-completions-api.md` 第 329 行（文档未覆盖） | 未验证 | 有 key 后逐个取值联调；默认只当 `auto` 用 |

## 4. 待网络（有代码、无外网）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L16 | TLE 编号-名称-来源三方校验 | P10-1 `f7f1d27`；离线只用内置/回退 TLE | 仅自测 | 联网拉 celestrak 实时 TLE，跑校验并记录 epoch/source |
| L17 | NTP / open API（ISS、天气、航班）/ web_fetch / 外部 MCP 客户端 | `docs/learn/capability-map.md` §外部依赖销账表（失败行为已核对，真实网络未验） | 仅自测（失败路径） | 联网逐项调用；失败路径由 `tests/test_external_api_honesty.py` 桩测已锁 |

## 5. 待用户拍板（行为与范围）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L18 | `arm_manual` 人工门策略（是否允许会话 token 自动 arm） | 发射线 `322aba4`；注册表 94 个写工具走门 | 仅自测（策略层） | 用户给出部署策略后再调 `tx_guard` 默认值 |
| L19 | 发射频段/合规策略（`MBDSDR_TX_BANDS` 未设时一律拒发） | `tx_guard.policy_from_env` | 仅自测 | 用户确认目标频段与合规边界 |
| L20 | 工具面是否全量暴露给模型（预算裁剪上限） | AI 线 `4da1944`；`tool_budget` 裁剪后 ≤8192 token | 仅自测 | 用户决定保留/隐藏分类；真模型侧看误选率 |
| L21 | MCP 面范围（控制器面 82 个 vs AI 注册表 495 个） | `mbdsdr_ai/core/mcp_server.py`、`docs/mcp_tools.md`；注册表 meta `mcp` 分类 = 0 | 设计分裂，未拍板 | 用户决定是否把 AI 工具镜像进 MCP；当前只在 Agent 面可用 |
| L22 | 本轮集成验收红线（哪些红必须清零才合并） | P11 任务书 | 待确认 | 用户对「环境红/真红」的处置口径 |
| L23 | 两个「天空可见」工具时间基准分叉：`sky_view_visible` 走 TimeEngine，`sdr_satellite_sky_view` 走墙钟 | P12 实测：把 TimeEngine 拨到 NOAA 19 仰角 23.3° 的时刻，前者列出该星、后者不列（`orbit.visible_satellites` 无 `timestamp` 参数）；与别线 P11-6/7/8 的时间基准统一同域 | 口径差，未拍板 | 待时间基准线定口径后，给 `orbit.visible_satellites` 加 `timestamp` 并把 `_satellite_sky_view` 接上 `get_time_engine().now_unix()`；复跑同一拨盘对照两工具 |

## 6. 天空绘制的模型简化（口径已明示，不冒充标准模型）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L24 | 白天恒星消隐 + 晨昏连续极限星等压制（量级近似，未实测标定） | `desktop/rf_sky_view.py::_star_selection` / `_twilight_penalty_mag`；`mbdsdr_ai/skyengine/twilight.py`；`tests/test_sky_daylight_stars.py`、`tests/test_sky_realism_batch.py` | 太阳高度 ≥ -0.833° 时恒星整层不画、不可点选；低于该值后不再一档切到夜空，而是按晨昏天空亮度连续压低极限星等（`limit = limit_magnitude(fov, bortle) - twilight_penalty`）。模型是天顶等效量级近似：气溶胶/臭氧/纬度/方位角未建模，也无本地实测标定；只用于显示层画不画，不参与指向/定轨/过境结论 | 若要辐射传输级模型：补方位依赖与本地标定，并同步改 `twilight.py`、真实度测试与状态卡文案；在此之前不得把晨昏显示当作精确肉眼可见星等判据 |
| L25 | **银河图层已有真实数据，默认关闭** | `mbdsdr_ai/data/milkyway_mellinger_2048x1024.png` + `milkyway_mellinger.json`；`mbdsdr_ai/astronomy/milkyway.py`；`desktop/rf_sky_view.py::_paint_milkyway`；`NOTICE.md` | 使用 Axel Mellinger 的 2048×1024 J2000 等距柱状全天光学全景，按 Stellarium `CREDITS.md` §4.4 的“署名后可修改再分发”授权落库。桌面 `milkyway` 图层默认关闭；开启后经既有 `screen_to_sky → altaz_to_j2000_many → radec_from_vec_many` 链采样，地平线下不画，按天空亮度连续消隐，夜视最后统一处理。纹理逐字节复制，未裁剪/旋转/重投影；移动端与 PICO 不包含此资产 | 本机不运行测试；另一台电脑需验证纹理 SHA/投影取向、四种投影、地平/白天门、缓存与缺失资产降级。若要提高窄视场分辨率，再提高采样网格并量帧耗时 |
| L26 | 深空天体图层是「精简星表 + 类型符号」，不是形态或表面亮度还原 | `dso.BUILTIN_CATALOG`（Messier 110 + 7 个常用亮 NGC；坐标/星等/视大小/类型来自 OpenNGC `NGC.csv` + `addendum.csv`（CC BY-SA 4.0），英文常用名取 `Common names` 列（36/117），中文名为 Wikidata 标签（29）与自译（5）共 34/117，缺失字段一律 `null`；旧版 Stellarium/GPL 来源数据已废弃，不再引用，源文件 SHA 见 `mbdsdr_ai/data/dso_catalog.json` 的 meta）；`desktop/rf_sky_view.py::_draw_dso`；`tests/test_sky_dso_layer.py`、`mbdsdr_ai/tests/test_dso_catalog.py` | 数据层有 6 类渲染类型（`galaxy`/`cluster`/`nebula`/`supernova_remnant`/`cluster_nebula`/`double_star`），默认 117 条 profile 保持原行为；桌面完整 11,608 条 profile 通过 `dso_selection.py` 做 FOV/星等/角径 LOD、消光与 512 候选上限，绘制和拾取共用同一选择集，未知星等不进入普通可见集合；视图 6 类全部有独立符号（`_draw_dso_glyph`：星系椭圆、星团点环、星云虚线菱形、超遗双圆、复合体虚线椭圆+内点环、双星两点），与 `tests/test_sky_dso_layer.py` 的 34 条断言同源（旧版「新增两类落到星云菱形 fallback」的描述已被批 2 实现取代）。符号为星系椭圆 / 星团点环 / 星云虚线菱形 / 超遗双圆 / 复合体椭圆+点环 / 双星两点；尺寸口径是**「真实视大小 + 超限时限幅并标注」**：角分→像素按投影采样，真实视半径 ≤ 视口短边 40% 时按真实视大小画；只有超出这一阈值的条目才截到 40%（`DSO_CLAMP_VIEW_FRAC`），并画虚线外框 +「已限幅」角标，拾取半径与画出的符号同源（`_dso_symbol_geometry`，不许「符号小、命中大」）。亮度取视星等并过与恒星同一套 Bortle 亮度门、同一地平门、同一白天门。不模拟表面亮度分布、不做曝光/滤镜效果，也不还原旋臂、尘埃带、电离区形态 | 若要形态：接入 DSS/POSS 图像或形状参数目录（位置角/轴比），并补授权与对拍；在此之前符号只作"类型提示"，不可当外观判据。若调整限幅阈值：同步改 `_dso_symbol_geometry` 与 `tests/test_sky_dso_layer.py` 的限幅/拾取用例，别让文档与实现打架 |
| L27 | 太阳地平门按**视高度 + 上缘**（旧的「圆心夹到地平」已删除） | `desktop/rf_sky_view.py::_sun_screen_geom`、`display_apparent_alt_deg`；`tests/test_sky_sun.py`、`tests/test_sky_refraction.py` | 太阳先经显示层折射得视高度，再判「上缘是否在地平上」：几何 -0.833°（标准日落）→ 视高度约 -0.213°，圆心画在地平线**下方**、上缘刚贴地平；不再用 `max(0.0, alt)` 把圆心整体抬高。视直径来自 `solar_system.get_sun_position`（随日地距离变），信息卡视星等 -26.74 仍是**标准常数**、非历表计算。地平门与恒星/行星/月亮/DSO 同一条「视高度 < 0 不画」，无夹取特例 | 若调整折射口径：同步改 `DISPLAY_REFRACTION_*`、`tests/test_sky_refraction.py` 与 `tests/test_sky_sun.py`；不得把圆心夹取加回来 |
| L28 | **银河图层接入交接单（实现已写入，验收待另一台电脑）** | `desktop/rf_sky_view.py::_paint_milkyway`；`mbdsdr_ai/astronomy/milkyway.py`；`mbdsdr_ai/tests/test_milkyway_texture.py`；`tests/test_sky_dso_layer.py`；`tests/test_ui_gap_fill.py` | 已选「低分辨率亮度贴图」方案：2048×1024 光学全景，加载时校验 SHA/尺寸/投影标识；绘制用最多约 1.2 万像素的低分辨率反采样网格，平滑放大并缓存，默认关闭。复用既有投影与坐标链，不新建第二套天球数学；`altaz_to_j2000_many`/`radec_from_vec_many` 是标量链的批量同口径实现。状态卡显示「未开启·Axel Mellinger」或实际错误；工具按钮与 `LAYER_KEYS` 同为 12 项。授权与修改说明见 `NOTICE.md` 与数据 meta | 另一台电脑运行 `mbdsdr_ai/tests/test_milkyway_texture.py`、`tests/test_sky_dso_layer.py`、`tests/test_ui_gap_fill.py` 与打包测试；重点看纹理取向、四种投影、地平/白天/夜视、缓存复用以缺失资产回退。若窄视场细节不足，先提高网格上限并量帧耗时，不做全天空逐像素重采样 |
| L29 | 快转（×60/×300/×1800）一致性是**按模拟时刻重算 + 诚实提示**，不是「延平滑」 | `desktop/rf_sky_view.py`：`LOCK_SMOOTH_K/LOCK_SMOOTH_MAX_STEP_DEG=0.25°/LOCK_FAST_SLIDE_STEP_DEG=25°`、`TRAJ_MIN/MAX_STALE_S`、`PASS_REFRESH_SIM_S=300s/PASS_REFRESH_WALL_S=1s`；`tests/test_sky_fast_time.py`（15 条） | 三处口径：① 锁定靶位每 tick 现算真 SGP4（无缓存）；|rate|>1 且单帧目标位移 >0.25° 时由 25% 指数平滑改为**逐帧直贴**，并一次性提示「×N 快转下单帧位移 X°，平滑跟随跟不上，已改为逐帧直贴」；位移 >25°/帧再加「画面按帧跳进，建议降速观察」——**不静默改手感，也不让滞后/追赶造成抽搐**。② 轨迹带 `anchor_unix`，快转下锚点落后当前模拟时刻 >max(10s, 2 帧模拟推进)（cap 120s）即用同一 TLE/坐标链重算未来 10 分钟；无 TLE 可重算则撤线（不画过期曲线）；1x 与不带锚点的旧调用语义不变。③ 过境面板峰值由 5 分钟粗采样 + 邻域 30 秒细化，行内 `peak_unix` 精确、`rise` 显示到**秒**（分钟取整会让近天顶过境与天空差出数度，实测 NOAA19 87° 峰整分钟处低 11.9°）；快转下按模拟时间差 ≥300s 重算（墙钟下限 1s 防每帧扫 24h），已过峰值由视图侧按 `peak_unix` 过滤，不再冒充「未来过境」。**已知量化边界**：×1800 时每帧模拟 60s，直贴也只能按帧跳进（这是倍率本身的表现）；面板基准在墙钟下限内最多滞后 ~30 分钟模拟时间（过期行已过滤，消失的行属诚实缺口而非错误）；轨迹重算频率受 33ms 帧节拍约束 | 若调整阈值：同步改 `rf_sky_view.py` 常量与 `tests/test_sky_fast_time.py`（含「1x 仍是 25% 平滑」「无 TLE 撤线」「秒级显示」三条钉死用例）；若要更频繁的面板重算，先量 `_refresh_passes` 单次成本再定 `PASS_REFRESH_WALL_S` |
| L30 | 屏幕读数：**单一格式化实现 + 显示值对拍 + 防误导舍入** | `desktop/rf_sky_view.py` 的 `_format_number/format_angle_deg/format_azimuth/format_distance_km/format_distance_au/format_magnitude/format_arcsec/format_arcmin/format_percent/format_utc_time/format_local_time`；`tests/test_sky_readouts.py`（21 条） | 所有界面数值只经这一处格式化：角度写 `°`、方位同时给 16 方位名（`210.3° SW`）、距离写 `km` / `AU · 万·亿 km`、星等写 `mag`、角径写 `″/′`；时间行标签写明 **UTC**，状态卡另给本地时刻与 `UTC±HH:MM` 偏移（偏移由 tzinfo 现算，夏令时切换自动正确）。舍入策略：非零但按显示精度会舍成 0 的量显示 `<0.1°`（负值 `>-0.1°`），百分数在 0/100 边界自动多给一位（`99.6%` 不显示 `100%`，`0.04%` 不显示 `0.0%`），角径至少 1 位小数（`1.4″` 不显示 `1″`）。对拍口径：同一时刻/站址、与后端同源（SGP4/历表/星表/过境峰值）独立算一遍，再把**显示串解析回来**按「半格显示精度」比对；卫星标签、对象文案、信息卡、过境面板、状态卡、时间标签逐项覆盖。**边界**：本视图不显示卫星自身视星等（无光度模型，信息卡如实 `—`）；本地行用系统时区，若运行环境 TZ 配置错误则本地行随系统错（UTC 行不受影响） | 新增读数必须走同一组 `format_*` 并补对拍用例；改显示精度时同步改 `tests/test_sky_readouts.py` 的半格容差与「一个显示单位可见」用例；校验格式化单点实现：`strftime(` 仅允许 3 处（UTC/UTC datetime/local）、度分秒模板仅 1 处 |
| L31 | 摄像机锁定与多普勒跟踪**双环并行**的状态一致性（四种组合 / 顺序 / 换目标 / 站址失效 / 诚实边界） | `desktop/rf_sky_view.py`：`loop_state_lines/track_target_name`、HUD 两行常驻状态、信息卡新增「视角 / 调谐」两行、`_track_notice`、`set_tracking_checked` 的诚实回写、`_on_station_lost`、`_update_tune_button` 的换星/失效分支；`tests/test_sky_dual_loops.py` | **确定语义**：① 两个环语义独立：勾选态、目标、解锁条件互不连带；只开一个时 HUD/状态卡必须写「仅视角，未在调谐」或「未锁定（仅调谐）」，不允许界面看起来两个都在跑。② 开环顺序无关：先视角后调谐、先调谐后视角的最终状态与状态行一致（只有用户可见提示的先后差）。③ 换选另一颗星：**摄像机跟随新选中并重锁**；调谐跟踪**停止且不偷偷换频**，提示「目标由 A 切换到 B，需重新开启跟踪」，云台跟随随跟踪停。反选（`on_object_picked(None)`）/站址失效（`set_observer(None…)`）：两个环都收口，摄像机解锁并说明原因（反选 / 观测站失效）。④ 诚实边界：调谐环启动失败（无 SDR / 启动被拒）或过境自动结束时，主窗口回写 `set_tracking_checked(False)`；若摄像机仍锁定，必须提示「调谐跟踪已停止（或未启动）…摄像机锁定仍保持（仅视角跟随，不会自动换频）」，且 HUD 调谐行显示「未开启」。反向同理：摄像机锁定被拒（轨道数据/站址不可信）时跟踪保持勾选，状态行显示「摄像机: 未锁定（仅调谐）」。**附修**：HUD 通知原用不存在的 `COLORS["warning"]` 键，任何通知一显示就 `KeyError`（潜伏崩溃）；本轮改用 `COLORS["danger"]`。**边界**：外部停止原因由主窗口判定，视图只能知道「原本勾选→被回写 False」，故文案用「已停止（或未启动）」而不臆测具体硬件原因；云台跟随是跟踪环的从属，不构成第三个独立环 | 新增任何跳过/停止路径必须走 `set_tracking_checked(False)` 或 `_stop_track_ui()`，否则会出现「看起来都在跑」的单边假状态；改 HUD/状态卡时同步改 `tests/test_sky_dual_loops.py` 的四种组合、顺序无关、换星停跟踪、反选/站址失效、外部回写五组断言；新增调色板键先查 `tokens.COLORS` 实际键名，勿用未定义键 |
| L32 | 时间控制与摄像机锁定的交互语义（倍率切换 / 一次性跳时 / 暂停 / 倒放） | `desktop/rf_sky_view.py`：`notify_time_jump/_pending_time_jump`、`_apply_camera_lock` 的跳转分支、`_set_rate` 暂停先钉时刻、`_update_label` 的「实时 / ⏸ 暂停 / ×N 模拟时间 / 倒放 ×N 模拟时间」；`tests/test_sky_time_lock.py` | **确定语义**：① 倍率切换只改 rate、不重置模拟时刻，锁定不断；|rate|>1 时逐帧直贴，切档首帧只吸收切档前的 1x 平滑残差（单向，不上冲、不回弹），之后画面位移 = 目标真实位移；回 1x 时 `_refresh_fast_time_positions` 复位直贴状态，恢复 25% 指数平滑（运动目标稳态滞后 ≈ 3 倍单帧位移，LEO 30fps 约 0.1–0.15°，已按实测修正旧注释里「<0.02°」的口径）。② 一次性跳时（面板 ±10m / 跳到此刻 / 引擎 set_unix）统一走 `notify_time_jump`：目标仍在地平线上 → 继续锁定并**直接贴住**新时刻位置，提示「时间跳转 X：…仍在天空…已按新时刻直接贴住并继续锁定」；目标已落地/轨道失效 → **诚实解锁**并提示「时间跳转 X 后…地平线下/数据失效」；未锁定则无副作用。③ 倍率是**模拟时间推进速度**、不是画面帧率：×1 标「· 实时」，暂停标「⏸ 暂停」，快转标「· ×N 模拟时间」，倒放标「· 倒放 ×N 模拟时间」；时间标签与各倍率按钮 tooltip 均写明「与画面帧率无关」。④ 暂停：跟随墙钟态（`_sim_jd=None`）下先 `set_unix(now)` 钉住再 `pause()`，否则 `tick` 早退导致「⏸ 点了没反应」（本轮修复）。倒放：引擎支持负 rate，锁定与轨迹按当前模拟时刻重算成立（独立 SGP4 对拍 <0.05°）；**界面不提供倒放按钮**（不留点了没反应的控件），仅在外部把引擎设为负倍率时标签如实显示。**边界**：×1800 每帧模拟 60s，直贴也只能按帧跳进（倍率本身的表现，提示文案已说明）；1x 平滑滞后是 25% 语义的固有量，不是跟踪失败 | 若调整 `LOCK_SMOOTH_K`/跳转语义：同步改 `tests/test_sky_time_lock.py`（切档首帧只许吸收残差、回 1x 走 0.025°/0.1°、落地必解锁、暂停冻结时刻四条）与 `tests/test_sky_fast_time.py`；新增一次性跳时入口必须调用 `notify_time_jump`，否则目标落地会假跟踪 〔证：`f6688f79` — `desktop/rf_sky_view.py:3055` — `notify_time_jump`（基准 `f6688f79`）〕 |
| L33 | goto 动画改为**最短大圆向量插值**（不再 az/alt 各自线性） | `mbdsdr_ai/sky_interaction.py`：`GotoAnimation.__post_init__` 的 `_v_from/_v_to`、`_slerp_unit()`、`step()` 的终点精确落位；`mbdsdr_ai/tests/test_goto_animation.py`、`tests/test_sky_goto_path.py` | 中心指向走单位向量 SLERP（最短大圆），fov 仍线性；OutCubic 200ms 时长与首段手感不变（1x 与 ×1800 都按墙钟驱动）。近天顶不再先俯冲再爬升，跨 0°/360° 不走 340° 远路，相邻帧路径连续；终点用 `target_az % 360 / target_alt` 精确落位，不走 SLERP 浮点尾差。对跖点（θ≈180°）大圆不唯一：取一条确定垂面路径，保证有限/连续（不做「物理正确」的随机选择）。**边界**：`rotation` 不参与插值（既有语义）；`_az_delta` 仍保留为最短弧展示量，但实际路径由向量插值决定 | 调时长/缓动同步改 `DEFAULT_GOTO_DURATION_MS` 与两个测试文件（中点 0.875、跨 0° 路径长=直连、近天顶不俯冲、终点精确）；不要把 az/alt 线性插值加回来 |
| L34 | 卫星受晒/地影**只做渲染侧**，判据由后端提供 | `desktop/rf_sky_view.py`：`SkyObject.sunlit`（True/False/None）+ `sunlit_status`（后端 `Illumination.status` 原文）、`_draw_objects` 卫星分支（仅本影压暗本体 + 暗色虚线描边）、状态卡「受晒」行、`sunlit_state_label()/sunlit_is_eclipsed()`；`tests/test_sky_sunlit_state.py` | **接入现状（已接通）**〔证：`fd3574db` — `mbdsdr_ai/orbit.py:538` — `boundary_uncertainty_s`（基准 `fd3574db`）〕：`orbit._state_from_satrec` 用内核已算出的 TEME 位置 + `sat_illumination.evaluate_illumination`（圆锥影，同 gpredict `sat-vis.c`，半影→`sunlit=None`）在快照里直接输出 `sunlit` / `sunlit_status` / `illumination_model` / `boundary_uncertainty_s`（`mbdsdr_ai/orbit.py:498-538`）；`SatelliteTracker` 构造 `SkyObject` 时透传四字段（`desktop/rf_sky_view.py:9802-9806`）。对拍：`mbdsdr_ai/tests/test_orbit_sunlit_snapshot.py`（快照 vs 同时刻直算逐字段一致）、`mbdsdr_ai/tests/test_sat_illumination.py`、`tests/test_sky_sunlit_state.py`。**本线口径**：只消费 `SkyObject.sunlit/sunlit_status`；`status=sunlit`→「受晒」、`umbra`→「地影」+ 暗色描边、`penumbra`→「半影（部分受照）」（**不画阴影**）、`unknown`/`None`→「未知（无受晒数据）」且**不画阴影**；非卫星→「—」。**绝不**在本视图自算太阳/地球阴影几何，也不把默认值当受晒。**已落地**：快照同时输出 `sunlit: Optional[bool]` 与 `sunlit_status: str`（`_build_selected_info` 透传两字段）；后端未给时保持 `unknown`，界面显示「未知」，不猜受晒。**边界**：地影描边是状态提示，不表示亮度/信号衰减；快照缺字段时如实显示「未知」，不在渲染层补算 | 若后端改字段名，同步改 `SkyObject`、`_build_selected_info` 与 `orbit._state_from_satrec` 三处；若后端只给 status 不给 sunlit，`sunlit_state_label()` 的 status 优先级已覆盖；不得用几何近似在渲染层补算 |


| L35 | 大气折射**只在显示层**，且只作用于天球对象；卫星/指向保持几何 | `desktop/rf_sky_view.py`：`display_refraction_delta_deg/display_apparent_alt_deg/format_alt_pair`、`RFSkyView._display_alt_deg/_format_alt_pair/set_refraction_params`；绘制点：`_draw_stars/_draw_dso/_draw_planets/_draw_constellations/_draw_eq_grid/_sun_screen_geom/_moon_screen_frame/_find_body_at`；`tests/test_sky_refraction.py`（9 条） | **口径**：Stellarium `RefractionExtinction.cpp:154-184` 同款分段式（> -3.54° Saemundsson 全式，-5.0°～-3.54° 线性过渡，≤ -5° 归零），默认 **1013.25 hPa / 10 °C**（Stellarium 构造默认 1013/10，差异 <0.03%，显示精度不可见）；可用 `set_refraction_params` 覆盖。**反证**：几何 0.5° → 视 0.918°（旧无折射差 0.418°≈25′）；几何 -0.5° → 视 +0.063°（"尚未升起却可见"）；0° → 0.485°。**读数**：天体信息卡显式「几何 X / 视(折射) Y」，卫星卡与标签显式「几何」，状态卡太阳高度标「视」，过境面板标「峰值(几何)」，天线行标「指向(几何)」——同一数字绝不跨口径。**取舍**：日出日落时刻仍用**几何 -0.833°**（Meeus 标准已含 34′ 折射 + 16′ 视半径，再叠显示折射即重复计一次）；实测 2026-03-20（站址坐标已脱敏）：标准 22:18:30 UTC，视高度上缘判据 22:18:10 UTC（差 20s，同事件），改用视高度圆心 0° 为 22:19:50 UTC（晚 80s），改用几何 0° 为 22:22:50 UTC（晚 260s）。卫星/过境/天线/GNSS/热力图仍是几何：这些是指向/跟踪数据，gpredict 对卫星指向也显式忽略折射（`sat-vis.c` 注释 + 本仓 `docs/learn/gpredict.md`），不能让画面位置与指向指令分叉 | 若接实时气象：调用 `set_refraction_params(气压, 温度)` 并在状态卡注明来源；改公式/默认值同步改 `DISPLAY_REFRACTION_*` 与 `tests/test_sky_refraction.py`；不要把折射写回 `SkyObject.elevation_deg`、`self._sun["alt"]` 或任何后端快照 |
| L36 | **没有真实地景遮挡**：地景是装饰性示意剪影，不是实测地形 | `desktop/rf_sky_view.py::_LANDSCAPE_LAYERS/_landscape_alt_profile/_draw_landscape`；地平基准 `HORIZON_ALT_DEG=0` + `_draw_horizon_line`；`tests/test_sky_landscape_layers.py`、`tests/test_sky_refraction.py::test_horizon_is_exactly_alt_zero` | **现状**：`_LANDSCAPE_LAYERS` 是固定值噪声轮廓（远山基线 1.5° + 起伏、树/房层更高），纯装饰；只在绘制层覆盖像素，**不参与天体可见性、不参与拾取、不来自观测站地形数据**。地平基准严格是 alt=0 的几何地平线（`_draw_horizon_line`，画在地景之前，山脊可盖住它但不移动基准），方位盘 N/E/S/W + 每 30° 数字以该线为基准。地平线下残点仍按视高度门剔除（几何 < 约 -0.57° 不画），不回退 | 若要做真实遮挡：接入观测站地平线剖面（DEM 或用户导入的 `.hr`/高度角表），在**绘制+拾取**同一判据里按方位插值遮挡高度，并明示数据来源与分辨率；在此之前不得把示意剪影写成"地形遮挡"，也不得为它接拾取逻辑 |
| L37 | DSO 未知字段在拾取路径曾**静默丢尽全部候选** | `desktop/rf_sky_view.py::_find_body_at`（修复前 `float(e.magnitude)` / `float(e.size_arcmin)`）；`tests/test_sky_dso_layer.py` | 换源后 7 条星等为 `null`。旧代码在 `try/except Exception: pass` 内执行 `float(None)`，抛 `TypeError` 后整段 DSO 候选构造被跳过：**所有 DSO 既不画也不可点，且无报错、无日志**。修复改为 `dso_magnitude(e)` / `dso_size_arcmin(e)`，未知值以 `None` 透传（轴比同理由 `dso_axis_ratio` 返回 `None`）。**规则（比事故本身更重要）**：`except Exception: pass` 只允许用于明确的外部边界降级（第三方库/网络/硬件），且必须同时满足 ① 记录降级原因（日志或计数）；② 有测试覆盖降级路径。编程错误（`TypeError`/`AttributeError`/`KeyError` 等）一律不得被 catch-all 吞掉——宁可让测试红，也不许静默丢功能 | 新增目录字段读取必须走 `dso_*` 访问器；`try/except Exception` 出现处必须能回答「降级后用户看到什么、哪里记录、哪条测试覆盖」；缺字段用例（M31 正常 + M22/M40 未知）必须进图层测试 |

## 7. 工具面参数模糊测试（2026-12-11 全量复跑，账本 `docs/tool-param-fuzz.md`）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L38 | 10 万字符文本输入在纯 Python 文本调制/解调器上超出 60s 预算 | `scripts/tool_param_fuzz.py`；`docs/tool-param-fuzz.md`；涉及 `feldhell_decode`、`psk31_decode`、`rtty_decode`、`bell103_modulate_text` | 前 3 个已收口：`c7376e3a` — `mbdsdr_ai/fldigi_modes.py:33` — `MAX_ROUNDTRIP_TEXT`（上限 3000，超限秒回 `param_out_of_range`，schema 描述里写明上限）；第 4 个 `bell103_modulate_text` 2026-12-11 补齐 `MAX_BELL103_TEXT = 3000` + schema `maxLength`（`mbdsdr_ai/minimodem_adapter.py`），超限不进 DSP | 复跑 `pytest tests/test_tool_param_fuzz_guard.py -k "long_text or bell103"`（5 passed）；两条新钉子覆盖「10 万字符 <5s 返回结构化错误」与「上限进 schema 且与 fldigi 同值」 |
| L39 | `pcm_psk_pm_modulate` 合法基线本身约 15.5s | `scripts/tool_param_fuzz.py`；`docs/tool-param-fuzz.md` | **已收口（2026-12-11）**：根因不是「纯 Python 慢」，而是合法组合的输出规模无上限——模糊基线的 `bit_rate_hz` 取通用兜底 1.0，160 bit @ 1.024 MS/s 即 1.6384e8 采样（complex64 1.3 GB，`exp` 中间量再翻倍）。补输出采样上限〔证：`bc9eaabd` — `mbdsdr_ai/tc_uplink.py:49` — `MAX_PCM_PSK_PM_SAMPLES = 8_000_000`〕：注册层超限即返回 `param_out_of_range` + `planned_samples`/`limit`，核心函数对直接调用同样抛错，描述里写明「不截断波形」 | 复跑 `python scripts/tool_param_fuzz.py --only pcm_psk_pm_modulate --no-write` → `calls=22 OK=22 HANG=0 SLOW=0`（默认 10s 预算内）；`pytest tests/test_tool_param_fuzz_guard.py mbdsdr_ai/tests/test_tc_uplink.py -q` → 85 passed |
| L40 | handler 内部异常仍以 `exception:<类型>` 形式返回（结构化，但非固定码） | 工具注册表兜底；`docs/tool-param-fuzz.md` | **已收口（2026-12-11）**：`amr_add_sample.label` 与 `mfsk_decode.mode` 的取值集合进 schema `enum`（分别取自 `ModulationType` 与 `MFSKModem.MODES`，不另写清单），越界值在注册层被拒、handler 不被调用〔证：`81490f3e` — `mbdsdr_ai/agent.py:4469` — `"enum": [m.value for m in ModulationType]`〕；同轮把显式 IQ、清单/源码读取、状态冲突、网络边界等 handler 逃逸逐个改成结构化失败码，全量复跑〔账本 `docs/tool-param-fuzz.md`：428 个一类工具 / 4257 次对抗调用，`HANDLED=0 CRASH=0 HANG=0 SLOW=0`〕 | 复跑 `python scripts/tool_param_fuzz.py`（分块 `--offset/--limit` + `--render` 合并）；`pytest tests/test_tool_param_fuzz_guard.py -k "enum_params"`（2 passed） |
| L41 | **已修（2026-11-17，`18d1a06b`）**：数组下限写进 schema；欠定 SPP 从「静默假解」改为显式失败 | `mbdsdr_ai/tool_registry.py:2228-2238`（`spp_locate` rs/dts/pr `minItems:4`）、`mbdsdr_ai/rtklib_adapter.py:567-573`（`n<4` 抛 `ValueError`）、`mbdsdr_ai/df_position.py:413-418`（阵元/快拍 `minItems:2`）、`:438-441`（TDOA 站数/时延 `minItems:3`）；`tests/rtklib_test.py::test_spp_below_four_satellites_fails_loudly`、`tests/test_tool_param_fuzz_guard.py` 2b 节四条 | 旧行为比 `IndexError` 更糟：`H` 为 `(n,4)` 时 `np.linalg.lstsq` 返回最小范数解且残差≈0，**1 颗星也能「解出」坐标并报 `rms_m=0.0`**。现 4 个未知数（X,Y,Z,钟差）的下限同时写在 schema（模型可读，注册层拒绝，`param_out_of_range`）与解算器（直接调用也失败），4 星合法输入仍正常解算（`n_sat=4`）。阵列测向 K<2、TDOA 站数<3 同理写进 schema。**证据**：`python -m pytest tests/test_tool_param_fuzz_guard.py tests/rtklib_test.py` → 56 passed（3.02 s） | 若将来支持「已知高程/钟差约束」的少星解算，须新增显式参数（如 `fixed_height_m`）并单独测试；不得放开 `minItems` 当作支持 |
| L42 | **C++ 桌面发射路径无多普勒预偏；仅接收侧 `vfoSetOffset`** | `cpp/src/ui/main_window.cpp`（无 TX 侧调谐/预偏调用）；对照 `mbdsdr_ai/sdr_tools.py::resolve_tx_doppler`（`sdr_transmit_cw` 与 `sdr_transmit_iq` 均已走 `doppler_link.tx_freq`）、`mbdsdr_ai/tc_uplink.py`（TC 上行缺省按跟踪状态自动预偏）；`mbdsdr_ai/tests/test_transmit_doppler.py` | **严重但不阻断**（用户判定倾向）。桌面形态发射不会自动预偏：145.8 MHz 下 ISS 视向速度 ~2 km/s 约偏 0.97 kHz、极限可到 ~1.5 kHz，对方可能收不到而用户以为在发射；比赛等场景外发射使用频率低，但一旦使用就是错频。**影响**：桌面形态发射需人工手动预偏，或改走 Python 工具面 `sdr_transmit_cw`/`sdr_transmit_iq`/`tc_uplink_transmit`（已自动预偏并在读数明示 `applied/mode/delta`）。C++ 接收侧 `vfoSetOffset` 不受影响 | C++ 侧在 TX 调谐处接同一预测源（或明确禁止 C++ TX 并路由到 Python 工具面）；**前提：若 C++ 侧加入 TX 预偏，必须先引入独立的 `tx_backend_comp_active`，否则接收侧的 `backend_comp_active` 闸会误关 Python TX 预偏**（当前无生产者，不加死代码）；验收用已知频偏反证：发波频率 − 标称 == 预测 Δ（接近压低），显式关预偏严格等于标称；Python 侧 `test_transmit_doppler.py` 可作对拍基线 |

## 附 A：工具面总账（本轮实测快照）

- 总数：**495**；分类：**75**；`available` 非 True：**0**；`handler` 缺失：**0**；
  `write=True`：**94**；注册表 meta `category="mcp"`：**0**。
- schema/handler 一致性：`scripts/ai_tool_consistency.py` 扫描 **495/495** 可读源码，
  结构性错误 **0**、漂移线索 **0**（P11 修复后）。
- sky 相关 8 个：`orbit_sky_plot`、`sdr_satellite_sky_view`、`sky_capability_report`、
  `sky_capability_state`、`sky_gimbal_follow`、`sky_track_satellite`、
  `sky_tune_satellite`、`sky_view_visible`。

> 复核（2026-11-17 重跑 `scripts/tool_availability_audit.py`）：实时注册表已是
> **503 个 / 76 类**，sky 相关 9 个（新增 `sky_look_at`：只改视角、不碰硬件）。
> 本节其余数字是更早的快照，引用前按当次审计输出核对。

- `tx` 前缀工具：**0**。发射能力不按 `tx_` 命名，实际入口是
  `sdr_transmit_cw`、`sdr_transmit_iq`、`tc_uplink_transmit`、`radio_ptt`。
- 不可用原因：注册表层面无（`available` 全 True）；**运行时**受硬件/样本/模型/网络限制，
  见第 1–4 节。
- MCP 面：`MCPToolSet` 暴露 **82** 个控制器方法面工具，不具备上述 495 个 AI 工具，
  也不含 sky/云台工具（见 L21）。
- 分类分布（快照，按数量降序）：satellite 44、decode 22、sdr_spectrum 16、sdr 15、
  orbit 15、sdr_decode 14、ham_modes 13、sdr_analysis 12、new_spacetime 12、
  digital_voice 12、gnss 11、digital_modes 10、sdr_device 10、code_editor 10、
  dsp 9、sdr_frequency 9、astronomy 9、acquisition 9、sdr_ui 9、signal_analysis 8、
  sdr_network 8、radio_control 8、spectrum 8，其余 52 类各 1–7 个。

复跑：

```bash
python scripts/ai_tool_consistency.py
python -c "from mbdsdr_ai.core.mcp_server import MCPToolSet; print(len(MCPToolSet().list_tools()))"
```

## 附 B：本轮环境特有测试事实

- `mbdsdr_ai/tests`：1 failed（`test_dtmf_handler_shape_guard`，**真红**，非环境：
  P7.2 注册层参数校验先于 handler，旧断言只认 handler 文案；已按新契约修正）。
- `tests/` A 组：1708 passed、1 skipped（约 10 分 50 秒）。
- `tests/` B 组：2 failed、1521 passed、3 skipped（约 12 分 28 秒）。两红：
  ① `test_costas_track_bad_psk_order_is_honest`——与 dtmf 同因（P7.2 注册层
     enum 校验先于 handler），**真红、已修**〔证：`269bcc6f` — `tests/test_costas_track_tool.py:71` — `param_not_in_enum`〕；
  ② `test_mainwindow_real_hardware_loop`——`LIBUSB_ERROR_ACCESS` 抢设备，
    单跑该文件 1 passed，判**环境特有**（A/B 两个套件并行共用同一 RTL-SDR）。
- `experiments/tests`：34 passed（17.22 秒）。
- `tools/onboarding` + `tools/hw_selfcheck`：54 passed、4 skipped（5.39 秒）。
- skip 口径：无硬件（RTL-TCP/设备）、可选依赖缺失（SatDump/reedsolo/zstandard）、
  无网络（真实 TLE），均为诚实 skip，不计失败。
- CI：`gh` 未安装；GitHub API 部分可用。最新 run `f7f1d27` 进行中；上一 run `b6c4cd9`
  结论：cpp/flutter/两个 tools/experiments 成功，tests A/B 被新推送取消，
  `mbdsdr_ai/tests` 失败（同一 `test_dtmf_handler_shape_guard`）。更早 run 均被并发取消除。

## 附 C：交互覆盖审计遗留（`26ed6c8` 快照）

- 全量结果：遍历 **130** 个动作（QAction 36 / QAbstractButton 94；enabled 104 /
  visible 60）；真死 0、假活 1、抛异常 0、置灰无理由 0；诚实禁用 26、未实时触发 13、
  输入控件 2。逐条证据见 `docs/interaction-audit.md`。
- 唯一假活「工具 / 停止卫星跟踪」：无跟踪任务时 `_stop_satellite_tracking` 在
  `desktop/main_window.py:6584-6590` 主动早退（刻意不刷「已停止」假提示），触发后
  状态栏/弹窗/控件状态均无变化。正确修法是按 `_sat_track_timer/gimbal_follow` 置灰
  菜单项；`main_window.py` 归操作逻辑线，已转交（登记表的假活白名单与置灰理由随之
  更新），本线不复测、不碰该文件。
- 两条「幂等刷新」白名单：`DevicePanel 刷新`（`device_panel._refresh_devices`）与
  `对话框:选择 SDR 设备` 刷新（`main_window._reload_devices`）。设备重枚举成功但
  集合未变时界面零变化，不是死按钮；本轮有 2 条未复现 warning（随设备枚举结果变化）。
  后一条已由操作逻辑线补状态栏结果提示；`desktop/device_panel.py` 那条同归操作
  逻辑线。
- 守卫：`tests/test_ui_interaction_guard.py` 遍历式断言（新增动作无接收者即红；
  白名单必须指向真实控件且带理由），本轮 3 passed。
- 复跑：`MBDSDR_OFFLINE=1 MBDSDR_NO_HW=1 python scripts/ui_interaction_audit.py`
  （刷新 `docs/interaction-audit.md`）；`python -m pytest tests/test_ui_interaction_guard.py -q`。

## 附 D：L34 受晒接线复核（2026-11-05）

- **后端已接入，L34「待后端」一句已过期**：`mbdsdr_ai/orbit.py::_state_from_satrec`
  （`fd3574d`「卫星状态快照透传受晒三态，统一过境口径」）已输出
  `sunlit` / `sunlit_status` / `illumination_model` / `boundary_uncertainty_s`，
  与 `mbdsdr_ai/sat_passes.py::_is_sunlit_geometric` 共用
  `sat_illumination.evaluate_illumination` 唯一口径（不再各算一套）。
- **视图侧只消费快照字段，不自算几何**：`desktop/rf_sky_view.py` 的
  `_sat_positions` 原样透传 `state.get("sunlit"/"sunlit_status"/"boundary_uncertainty_s")`；
  状态文案优先级 status > sunlit：`umbra`/`sunlit=False` → 「地影」并画压暗 + 暗色虚线描边；
  `penumbra` → 「半影（部分受照）」且**不画阴影**；`unknown`/`None` → 「未知（无受晒数据）」
  且**不画阴影**；非卫星 → 「—」。
- **如实缺口**：`illumination_model` 未进 `SkyObject`（渲染不需要该字符串；
  若将来要在卡上展示模型名，需加字段并透传，属可选扩展，不是数据造假）。
  `boundary_uncertainty_s` 只在 `SkyObject`/`_build_selected_info` 保留、不渲染，
  用于解释刚进/出影时的三态跳变。
- **证据**：`tests/test_sky_sunlit_state.py` 9 条；`mbdsdr_ai/tests/test_orbit_sunlit_snapshot.py`。
  2026-11-05 全量 `pytest tests -k sky`：443 passed / 1 failed；唯一红是跨线的
  `tests/test_main_window.py::TestPlanetariumSkyVisibility::test_planetarium_sky_paints_not_black_void`
  （持久化 `three_column_sizes` 使天空视图变高，底边落在 `ground_near_night` 地景层，
  与受晒无关，本线不碰 `main_window.py`）。

## 附 E：发射可见性与真机未验证（2026-11-05，追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L43 | **三后端发射全部 `tx_verified=False`**：HackRF / USRP / Pluto 都是「驱动级已实现、真机未验证」。PTT 按下前必须显示「本后端发射：驱动级已实现 / 真机未验证」，不得显示「支持发射」 | `SDRDevice.tx_verified`（`mbdsdr_ai/sdr_backend.py`）；`backend.tx_capability()` 四态 `declared/implemented/ready/verified`；`tests/test_backend_tx_capability.py::test_tx_capability_marks_all_three_unverified`；UI 契约见 `docs/doppler-compensation.md` §3.8.1 | 仅自测（mock 驱动 + 假后端真调 `write_tx`，无真机发波） | 每后端各备一台真机 + 衰减器/假负载 + 接收机，按 §3.8.1 先在 PTT 前显示「真机未验证」，再真发并核对频点/波形；通过后才可把该后端 `tx_verified` 置 True |
| L44 | **SoapySDR 通用路径的「把能说成不能」**：`supports_tx()` 恒为 False（本类无 `write_tx`），而 HAL `getNumTxChannels()` 对 HackRF/USRP/Pluto 常 >0。桌面旧 PTT 文案按 `supports_tx()` 显示「当前设备不支持发射（后端没有 TX 通道）」，会把「本路径未接写流」误报成「硬件不能发」 | `mbdsdr_ai/sdr_backend.py::SoapySDRBackend.tx_capability()` 给出 `driver_tx_channels` / `driver_capable` / `blocked_reason` / `notice`；`desktop/main_window.py::ptt_state()` 统一读它（不再按 `write_tx`/`supports_tx()` 布尔）；`tests/test_backend_tx_capability.py::test_soapy_generic_reports_driver_capable_third_state`、`tests/test_ptt_capability_rows.py` | **已接线（2026-12-11 复核，原「UI 仍显示旧文案」已过期）**：`driver_capable=true` 且本类无写流时，PTT 文案/置灰/tooltip 显示「驱动级可发 / 本路径未接入（不可发射）」〔证：`d0b585a0` — `desktop/main_window.py:652` — `驱动级可发 / 本路径未接入（不可发射）`〕；同文件 `_tx_block_reason()` 与常驻能力标签同走此出口。`pytest tests/test_ptt_capability_rows.py tests/test_backend_tx_capability.py` → 27 passed | 仍需真机：用 Soapy 路径接一台能发的 HackRF/USRP 复测第三态（无设备不可验）；此项通过也不得把 `tx_verified` 置 True |

## 附 F：真机发射验证清单（准备件，未执行；2026-11-05 追加）

> **本附录只写"怎么验、什么算过、谁能改状态"。当前三个后端仍是
> `tx_verified=False`，任何人（包括 AI/代理）不得自行改成 True。**

### F.1 通用安全前置（每后端都适用）

1. **必须接假负载或 ≥30 dB 衰减器 + 屏蔽**，禁止裸接天线；确有法规频段要求
   （业余执照/ISM/屏蔽箱）时以当地法规为准，拿不准就不发。
2. **最小功率起测**：发射增益置最低档，先短时长（≤5 s）单音，确认频点后再加。
3. 发射前确认目标频段无人使用；测试频点优先选 435 MHz（业余）或 915 MHz
   （ISM，按地区裁定），避开 GPS/航空/应急频段。
4. 全程有人值守；出现异常（驻波/过热/杂散超限）立即停发并断开。
5. 每次只验一个后端，不同时上电；记录设备序列号。

### F.2 每后端最小步骤与判据

| 后端 | 最小验证步骤 | 通过判据（全部满足才算过） |
| --- | --- | --- |
| **HackRF One** | ① 假负载 + 50 Ω 衰减；② 频率 435.000 MHz、采样率 2 MS/s、增益最低档；③ 走本仓 `write_tx` 发 3–5 s 单音（基带 +10 kHz 偏移）；④ 用第二台 SDR/频谱仪在同轴取样口观察；⑤ 再发一段 1 kHz 方波 IQ，确认波形结构；⑥ 记录 `status.error`、`last_tx_error`、`tx_error_count` | 中心频点落在 435.000 ±0.005 MHz；偏移单音位置与基带设置一致；谐波/杂散 ≤ −40 dBc 且不落在受保护频段；`write_tx` 返回 True、`last_tx_error` 为空、无 underrun；重复 3 次结果一致 |
| **USRP（UHD）** | ① 同 F.1；② `tx_gain` 最低、435 MHz、1 MS/s；③ `get_tx_stream` + `TXMetadata` 发 3–5 s 单音（含 EOF 收尾）；④ 频谱仪核对频点/功率/杂散；⑤ 记录 `TXMetadata` 返回与流关闭耗时 | 频点与功率符合设置（功率以实测为准，不采信标称）；EOF 正常收尾且无挂起；杂散 ≤ −40 dBc；无 `U`/`O` 溢出告警；重复 3 次一致 |
| **PlutoSDR** | ① 同 F.1；② `tx_attenuation` 最大（最低功率）、915 MHz（按地区）、2 MS/s；③ `Buffer.write/push` 发 3–5 s 单音；④ 频谱仪核对；⑤ 拔插复位后重跑一次，确认状态不残留 | 频点 915 ±0.005 MHz（或所选频点 ±5 kHz）；`push` 返回成功、无 `-EBUSY`/欠载；复位后 `tx_capability()` 回到未连接态且 `verified` 仍为 False（说明未被硬编码）；重复 3 次一致 |
| **Soapy 通用路径** | 本路径**未实现** `write_tx`，不列入"可发射验证"；只验第三态显示：接一台能发的 HackRF/USRP，确认 `tx_capability()` 给出 `driver_capable=true`、`blocked_reason=driver_capable_path_not_implemented` | UI 显示「驱动级可发 / 本路径未接入（不可发射）」且按钮置灰；不得显示「没有 TX 通道」。**此项通过也不得把 `tx_verified` 置 True**（本路径仍不能发） |

### F.3 「未验证」在界面上如何持续可见

- **常驻**：PTT 按下前显示 §3.8.1/§3.8.2 的「本后端发射：驱动级已实现 /
  真机未验证」，按钮可点但带黄色警示；不是 tooltip、不是按失败后弹一次。
- **字段驱动**：文案只读 `backend.tx_capability()["verified"]`（源头
  `SDRDevice.tx_verified`），UI 不得缓存成常量、不得按设备型号猜。
- **状态面**：`get_tx_gate().snapshot()` 与 `tx_capability()` 随每次连接重算，
  断开后回到「未知/未连接」，不会保留上次的"已验证"字样。
- **登记面**：本条 L43 在验证完成前不得删除或改成「已验证」；`verified=false`
  时任何界面/文档不得出现「支持发射」「已验证」用于三后端。

### F.4 谁能把 `tx_verified` 改成 True（硬门槛）

1. **只有实际执行 F.2 且拿到实测记录的真人**可以提交改动；AI/代理/自动化
   任务**一律不许**改这个字段，也不许用"测试通过"替代真机证据。
2. 提交必须同时附：日期、设备型号 + 序列号、频点/功率/衰减配置、频谱截图或
   数据文件路径、3 次重复结果、执行人 + 复核人；记录写入
   `docs/real_hw_acceptance_*.md`（新建当次文档，不改旧记录）。
3. 改动范围：`mbdsdr_ai/sdr_backend.py` 对应后端的 `SDRDevice.tx_verified=True`
   （只改已验证的那一个后端），同步更新 `tests/test_backend_tx_capability.py`
   的断言与 L43；两者必须同一提交。
4. 复核人未签字前，字段保持 False；验收记录缺失即视为未验证。

## 附 G：TX 审计日志落地策略（2026-11-05 追加）

> **结论**：发射审计默认落 `D:\mbdsdr\logs\tx_audit.jsonl`（不写 C 盘用户目录）；
> 超限**删最旧**而不是停写（停写会让 TX 变成不可发射）；每次真实发射另落一条
> 结果记录；任何密钥在落盘前打码。fail-closed 仍只作用于"发射前"的签发/放行，
> 发射后的结果记录失败不阻断（射频已发出，事后记录无法撤回）。

### G.1 默认路径与优先级

| 顺序 | 来源 | 值 |
|---|---|---|
| 1 | 环境变量 `MBDSDR_TX_AUDIT_PATH` | 原样使用（测试/受信任脚本显式指定） |
| 2 | 设置项 `tx_audit_path`（`~/.mbdsdr/config.json`） | 原样使用（支持 `~` 展开） |
| 3 | 内置（Windows 且有 D 盘） | `D:\mbdsdr\logs\tx_audit.jsonl` |
| 4 | 内置（无 D 盘） | `<第一个非 C 盘>:\mbdsdr\logs\tx_audit.jsonl`（D 优先） |
| 5 | 内置（机器只有 C 盘） | `<程序目录>\logs\tx_audit.jsonl` + 告警（仍**不是** C 盘用户目录） |

测试断言：`tests/test_tx_audit.py::test_default_path_is_not_c_drive`——盘符 ≠ `C:`，
且路径不在 `~`（用户目录）下。

### G.2 轮转与保留（超限删最旧，绝不停写）

| 设置项（磁盘键） | 默认 | 范围 | 单位 | 含义 |
|---|---|---|---|---|
| `tx_audit_max_mb` | 50 | 1–1024 | MB | 单个文件到上限即轮转 |
| `tx_audit_keep_files` | 10 | 2–100 | 个 | 当前文件 + 轮转备份的总数 |
| `tx_audit_retention_days` | 365 | 1–3650 | 天 | 备份最长保留天数（与份数取先到者） |

- **超限行为**：写前发现当前文件 ≥ 上限 → 删掉最旧的 `.N` → 依次后移 →
  当前文件改名 `.1` → 继续写。份数或天数任一超限都只删最旧；当前活动文件永不删除。
- **为什么必须删最旧**：若改成"超限停写"，审计写失败会按 fail-closed 拒绝签发/
  放行，等于 TX 永久不可发射；删最旧只损失最老的历史，保住发射可用性。
- **量级依据**：一次发射约 3 条记录（`armed` / `allowed` / `tx_ok`），单条约
  600 B；按 1,000 次发射/天估算 ≈ 1.8 MB/天 ≈ 650 MB/年。50 MB × 10 份 ≈
  500 MB，覆盖约 9 个月且磁盘占用有硬上界；峰值 5 次发射/秒时单文件约 4.6 小时
  写满，但只影响最旧文件，不停止写入。
- 测试：`test_rotation_deletes_oldest_and_keeps_newest`（`.3` 不存在、最新
  `tool-59` 完整、最旧 `tool-0` 已删）；`test_rotation_by_size`（轮转后仍只留
  token 前 8 位）。

### G.3 每次发射记什么

每次**过门之后**的真实发射尝试追加一条 `result=tx_ok` / `tx_failed`：

| 字段 | 内容 |
|---|---|
| `ts_local` / `ts_utc` | 本地与 UTC 时间（毫秒） |
| `tool` | 工具名（`TxSession` 记 `TxSession.transmit`） |
| `freq_hz` | 发射中心频率（Hz） |
| `args_summary` | 参数摘要（已剔除门参数，≤ 240 字符） |
| `token_prefix` | token 前 8 位；签发来源看同一次发射的 `armed` 记录 |
| `result` / `code` / `reason` | 成功或失败原因（如 `tx_write_failed`） |
| `source` | `desktop` / `test` / `script` |

**密钥红线**：`api_key` / `access_key` / `token` / `secret` / `password` /
`authorization` 等键名整值打码为 `***`；自由文本中的 `key=value`、
`Authorization: Bearer …`、`sk-…` 形态同样打码。测试：
`test_secrets_are_redacted_in_audit_file`、`test_args_summary_redacts_secret_named_keys`。

### G.4 交给设置线的可照抄条目（本线不直接改 `desktop/config_schema.py`）

> 说明：schema 键名以 `ai_` 开头时，设置面板按 `key[3:]` 映射到
> `~/.mbdsdr/config.json` 的 `AgentConfig` 字段（见
> `desktop/settings_panel.py:499` 的 `_disk_key`）。故下面四项都加 `ai_` 前缀。

```python
    # 「存储与日志」组：TX 发射审计（后端线 2026-11-05 拟定，设置线照抄）
    SettingItem(
        key="ai_tx_audit_path", group="存储与日志", kind="text",
        label="发射审计日志路径", default="",
        storage="ai_config",
        help=("每次发射（签发/放行/结果）的审计 JSONL 存到这里。留空 = 自动选"
              "非 C 盘：D:\\mbdsdr\\logs\\tx_audit.jsonl（无 D 盘则程序所在盘/"
              "程序目录 logs，绝不写 C 盘用户目录）。改路径只影响新记录，"
              "旧文件不动。"),
        source="mbdsdr_ai/tx_guard.py:default_audit_path（默认 D:\\mbdsdr\\logs）",
    ),
    SettingItem(
        key="ai_tx_audit_max_mb", group="存储与日志", kind="int",
        label="发射审计单文件上限", default=50, minimum=1, maximum=1024, step=1,
        storage="ai_config",
        help=("单个审计文件到多少 MB 就轮转。默认 50 MB：按 1,000 次发射/天、"
              "每次约 3 条、单条约 600 B 估算约 1.8 MB/天（约 650 MB/年）。"
              "超限删除最旧文件，不会停止写入（停写会导致无法发射）。"),
        source="mbdsdr_ai/tx_guard.py:TX_AUDIT_MAX_MB=50",
    ),
    SettingItem(
        key="ai_tx_audit_keep_files", group="存储与日志", kind="int",
        label="发射审计保留份数", default=10, minimum=2, maximum=100, step=1,
        storage="ai_config",
        help=("当前文件 + 轮转备份的总个数。默认 10（当前 + 9 份备份，配 50 MB "
              "上限共约 500 MB）。超限删除最旧，当前活动文件永不删除。"),
        source="mbdsdr_ai/tx_guard.py:TX_AUDIT_KEEP_FILES=10",
    ),
    SettingItem(
        key="ai_tx_audit_retention_days", group="存储与日志", kind="int",
        label="发射审计保留天数", default=365, minimum=1, maximum=3650, step=1,
        storage="ai_config",
        help=("备份文件超过多少天自动删除（与保留份数取先到者）。默认 365 天。"
              "当前活动文件不受此限，永不因天数删除。"),
        source="mbdsdr_ai/tx_guard.py:TX_AUDIT_RETENTION_DAYS=365",
    ),
```

对应 `mbdsdr_ai/config.py` 已加同名字段（`tx_audit_path=""`、
`tx_audit_max_mb=50`、`tx_audit_keep_files=10`、
`tx_audit_retention_days=365`），并支持 `MBDSDR_TX_AUDIT_MAX_MB` /
`MBDSDR_TX_AUDIT_KEEP_FILES` / `MBDSDR_TX_AUDIT_RETENTION_DAYS` 环境变量覆盖。

### G.5 已知边界（诚实记录）

- **只有 C 盘的机器**没有合法"非 C 盘"位置；此时退到 `<程序目录>\logs`（不是
  C 盘用户目录）并告警。`test_default_path_is_not_c_drive` 的"盘符 ≠ C:"断言
  只在存在 D 盘的本机成立，CI/纯 C 盘机器上会命中该边界。
- **轮转删旧失败**（最旧文件被其它进程锁住）时仍按 fail-closed 拒绝本次写入并
  限流告警；这是"删最旧"不可用时的安全降级，不是常态。
- **发射后的结果记录**写失败不阻断发射，只在 `tx_audit_status()` 的
  `write_failures` / `last_error` 如实计数；与"发射前"的 fail-closed 语义不同。
- 测试数字：`tests/test_tx_audit.py` 21 passed（含默认盘符、轮转删最旧、
  密钥打码、不可写路径 fail-closed、发射结果成功/失败）；关联回归
  `tests/test_tx_session.py` + `tests/test_tx_rx_exclusive.py` +
  `tests/test_config_key_migration.py` 共 31 passed。

## 附 H：静噪「同一数字、两种语义」处置（2026-11-05，参数治理线追加）

> **结论：采纳方案 ②**（禁止把桌面滑杆值直传 C++；C++ 内核只走自动门，
> 桌面滑杆只管 Python 解调链，界面明示当前生效的是哪一套）。
> 理由：不制造第二套语义、不改任何检测器数学、不假装统一；改动只在 4 个边界点。

### H.1 问题（已实测，非推测）

| 位置 | 数字 `-50` 的含义 | 往 `-20` 拧的后果 |
|---|---|---|
| 桌面 `BaselineSquelch` / `margin_threshold_db()` | 比该模式噪声基线高 **6 dB 余量** | 余量 16 dB，**更少放行** |
| C++ `SpectrumEngine::setSquelchThreshold` | 48 kHz 音频块 RMS **绝对 -50 dBFS** | 绝对门抬高到 -20，**几乎全开** |
| `mbdsdr_ai/receive_chain.py:Squelch(threshold_db=...)` | 同样是 **RMS dBFS 绝对门**（默认 -50） | 同样更开放门 |
| `mbdsdr_ai/analog_demod.py:_MODE_DEFAULTS` | IF 功率绝对门（am/fm -40、wfm -30、ssb -60） | 与滑杆完全无关 |

两条隐蔽通路会让语义串线，**且都是静默的**：

1. `mbdsdr_ai/sdr_backend.py:set_squelch` 现在只做 `status.squelch_db = db`，接收链重建时
   `receive_chain` 把这个值直接塞进 `Squelch(threshold_db=...)` → 桌面余量 `-50`
   被当成绝对 `-50 dBFS`。agent 工具 `sdr_set_squelch`、`remote_control_v2`
   的 `set_squelch` 都走这条。
2. `cpp/src/dsp/spectrum_engine.cpp:setSquelchThreshold` 里
   `squelchAuto_.store(false)` —— 任何一次手动下发都会**关掉自动门**。所以
   "把滑杆值发给 C++"这件事本身就会顺手破坏 C++ 的自动跟踪。

### H.2 三选一（代价与后果）

| 方案 | 改什么 | 后果 | 工作量 |
|---|---|---|---|
| ① C++ 改余量口径 | `cpp/src/dsp/spectrum_engine.cpp` 的 auto 推导改成 `floor + margin` 并让手动门也解释为余量；`cpp/src/dsp/squelch.cpp/h` 比较语义；C++ 滑杆文案；agent schema；C++ 单测 + 真机/录音回归 | 两端语义真统一，桌面滑杆可同时控 C++；但 **改变了 C++ 现有静噪行为**（口径变化），所有依赖绝对 dBFS 门限的扫描/校准/agent 调用都要重验 | 中-大：4–6 个 C++ 文件 + 两套测试 + 真机回归 |
| ② 禁止直传 + C++ 只走自动门（**采纳**） | 4 个边界点（见 H.3），加 `applied_by` 字段与界面文案；**不动任何检测器数学** | 桌面滑杆不再影响 C++ 内核静噪；C++ 用自己的滑杆/自动门（底噪 + 8 dB）。用户需要在界面上看到"当前生效：桌面余量 / 内核自动" | 小：3 个 Python 文件 + 2 个 C++ 文件 + 文案 |
| ③ 保留两套 + 只标注 `applied_by` | 只加字段和显示 | 若不阻断直传，`setSquelchThreshold` 仍会静默关掉 C++ 自动门 → 界面标注的是**假状态**；所以 ③ 必须包含 ② 的阻断才有意义，单独的 ③ 不可取 | 最小，但不可单独使用 |

### H.3 方案 ② 的具体落点

**字段（Python 侧，`mbdsdr_ai/sdr_backend.py:SDRStatus`）**

- `squelch_db`：语义固定为**桌面余量刻度**（-100..-20），不再解释为绝对 dBFS。
- 新增 `squelch_applied_by: str`：`desktop-margin` / `cpp-auto` / `cpp-manual` / `none`。
  沿用 `doppler_compensation.py` 已有的 `applied_by` 字段惯例。
- 新增 `squelch_threshold_dbfs: float`：**只有真正下发绝对门时才填**，且必须由
  `margin_threshold_db(squelch_db)` + 实测底噪推导，不允许等于滑杆原值。

**拦点（按数据流顺序，四处缺一不可）**

1. `mbdsdr_ai/sdr_backend.py:set_squelch`：写 `squelch_db` 与
   `squelch_applied_by="desktop-margin"`；**不再**把原值传给 `ReceiveChain` 的绝对门。
2. `mbdsdr_ai/receive_chain.py` 构造静噪：改读余量换算后的门限，或直接换用
   `BaselineSquelch`（与 `receive_pipeline` 同一个实现）。两者只能选一套，避免第三条语义。
3. `cpp/src/control/control_hub.cpp:cmdSetSquelch`：请求里增加 `domain`
   （`margin` / `dbfs`）。`domain=margin` 或 `auto=true` 时**不下发**
   `threshold_db` 给 `setSquelchThreshold`，只允许 `auto`；返回 `applied_by="cpp-auto"`。
   `cmdGetSquelchStatus` 同步返回 `applied_by` 与 `threshold_db_domain`。
4. `cpp/src/ui/main_window.cpp`：`squelchAutoBtn_` 勾选时把 `squelchSlider_`
   设为不可拖，`squelchValue_` 文案改为"自动：底噪 + 8 dB"；只有取消勾选才允许手动。
   防"拖一下就静默关自动"。

**怎么让用户看见**

- `desktop/status_panel.py` 读 `applied_by` 显示两种文案之一：
  "静噪 -50（6 dB 余量，桌面生效）" / "静噪 自动（底噪 + 8 dB，C++ 内核）"。
- `desktop/control_panel.py` 滑杆 tooltip 明说"此值只作用于桌面解调链；
  C++ 内核静噪自动跟踪底噪"。
- `mbdsdr_ai/sdr_tools.py:sdr_set_squelch` 描述改成"余量刻度（-100≈0 dB、
  -50≈6 dB、-20≈16 dB）"，返回值带上 `applied_by`，不再宣称直接设 C++ 门限。

**反证测试写法（四条，任一失败即方案 ② 失效）**

1. 新增 `tests/test_squelch_domain.py`（原计划名 test_squelch_applied_by.py，未单独建文件）：fake backend 记录"是否收到绝对门"。
   滑杆 -50→-20 后断言 `status.squelch_db == -20`、`applied_by == "desktop-margin"`、
   绝对门下发记录为空、`squelch_threshold_dbfs` 只可能等于"底噪 + 16"而不是 -20。
2. 同文件 `test_margin_scale_gates_noise_but_opens_weak_signal`（原计划名 test_receive_chain_squelch_domain.py，未单独建文件）：同一段噪声 IQ 用 -50 与 -20
   各跑一次 `ReceiveChain`，断言 -20 的**开门帧数严格更少**（今天会更开放门，
   这条会红，正是要修的）。
3. C++ 侧在现有静噪测试里加：`cmdSetSquelch({auto:true, threshold_db:-20})` 之后
   `get_squelch_status()` 的 `auto` 仍为 true、`threshold_db` 不等于 -20、
   `applied_by == "cpp-auto"`；同时保留"显式手动"用例断言 `setSquelchThreshold`
   后 `squelchAuto()` 为 false（旧语义只允许走手动路径）。
4. 扩展 `tests/test_hardcoded_parameter_registry.py::test_squelch_has_one_domain_and_one_constant_set`：
   断言 `SDRStatus.squelch_db` 的说明含"余量"、`Squelch.threshold_db` 的说明含"dBFS"，
   防止未来又把两个字段合并成一个。

### H.4 方案 ② 明确放弃的能力（必须写清，不能假装没有）

- 桌面滑杆**不再控制** C++ 内核静噪；C++ 用户要用它自己的滑杆/自动门。
- 同一台机器同时开桌面与 C++ 时，两端的静噪门限**可以不同**且都合法；
  这属于"两套实现各自的本地参数"，不是同一物理量的两次表达。
- 若以后产品要求"一个滑杆同时控两端"，必须回到方案 ①，不能在 ② 上叠补丁。

### H.5 与清零表的对应

- 本条目对应 `docs/parameter-unification.md` 第 1 组；该组状态列按「统一（收敛态）」口径登记
  （"桌面一条链、C++ 一条链、界面明示"），逐行四元组见该文件 §1。
- `receive_pipeline` 基线未动：当前 17 ERROR / 3 WARN / 1 INFO，`tests/test_swallow_guard.py` 21 passed。
  （2026-11-05 操作逻辑线 A 笔收口后为 **13 ERROR / 1 WARN / 1 INFO**，棘轮只降未升。）

## 附 I：中断/强杀退出 0xC0000005 与残留线程（2026-11-05，操作逻辑线追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L45 | **进程被强制结束（旧记录误归因于“Ctrl+C/中断越过 Qt 边界”）退出码 0xC0000005**；正常关窗不受影响 | 探针（`%TEMP%\kilo\mw_exit_probe*.py`，offscreen + `MBDSDR_NO_HW=1/MBDSDR_OFFLINE=1/MBDSDR_NULL_AUDIO=1`）：① `MainWindow()` 构造 → `close()` → 正常退出：退出码 **0**、`threading.enumerate()` 只剩 MainThread；② `app.exec()` 中 `_thread.interrupt_main()`：进程**卡在 `app.exec()`**，5 秒后探针看门狗打印 `MainThread` + 自己的守护线程，退出码 **-1073741819 = 0xC0000005**。原记录把看门狗 `faulthandler` 输出里的 `main_window.py::eventFilter` 帧当作崩溃栈；第二轮实测该帧是**错帧**（dump 线程的栈里混入了 MainThread 的帧） | **存量，非本轮引入**：同一步骤在 `bbc46e1`（`b74810f^`，我动 `main_window.py` 之前的提交）复现出**相同退出码 0xC0000005**（当时未核对 WER 模块/偏移，不能据此断言“同一根因”）。属既有 PySide6/shiboken 崩溃家族，但**原因果已证伪**（2026-11-05 第二轮实测，见 `docs/python-crash-20261105.md` §10）：PySide6 6.12 会捕获回调里的 `KeyboardInterrupt` 并只打印 `Error calling Python override`，事件循环继续，**不出界、不产生 0xC0000005**；真正可复现的 0xC0000005 是“进程被强制结束（`os._exit`/`TerminateProcess`/看门狗 kill）或此刻 `faulthandler.dump_traceback()` 遍历线程时 PySide/shiboken 仍持有活对象”（`MainWindow` 存活时 4/6；裸 `QWidget` 8/8 不崩）。新签名 `shiboken6.abi3.dll+0x2fe08`，旧签名 `pyside6.abi3.dll+0x1c91e`，两者**未证实同一根因**。**结论句**：**关窗正常退出是干净的；强制中断/强杀不干净，原因是收尾期 PySide/shiboken 活对象被访问（退出路径竞态），与本轮接收链/PTT 改动无关。** | 若要在中断时干净退出：在 Qt 入口回调（至少 `eventFilter`、`QTimer` 槽）外层捕获 `BaseException` 并转成 `app.quit()`，或安装 `signal.SIGINT` 处理器只置停止标志（不在 C++ 回调里抛 Python 异常）；改完需用同探针复跑断言退出码 0 且无残留线程。**在此之前不得把「强杀会 0xC0000005」当成新回归** |

**残留线程归因（实测+代码普查）**：产品代码里所有 14 处 `threading.Thread(` 创建点均为 `daemon=True`（`audio_device_manager.py:321`、`core/controller.py:568/796/865/1310`、`device_manager.py:242/244/642`、`mcp_client.py:304/307`、`remote_control.py:190`、`usb_watchdog.py:172`、`reconnection.py:355`、`scheduler.py:343`、`dsp.py:1294`）；正常构造/关闭路径实测无任何残留线程。因此复现里出现的 `Thread-1` **不是产品的非守护线程**：`DemodWorker` 与 rtlsdr 回调都是 native/QThread 线程，不出现在 `threading.enumerate()`；该 `Thread-1` 只能是复现脚本/宿主 harness 自己创建且未 join 的线程。也就是说，**不存在「产品非守护线程没 join 导致退不出」这一条**；卡住的原因是 Qt 事件循环没有返回（中断没被转成 `app.quit()`），而不是 Python 线程阻塞解释器退出。

**0xC0000005 判据（2026-11-05 第二轮实测后写死，替代“先看是否 KI 越过 Qt 边界”）**：
1. 先看**退出上下文**：是否发生在强制结束（`os._exit`/`TerminateProcess`/看门狗 kill/任务管理器结束进程）或 `faulthandler.dump_traceback()` 执行期间。是 → 已知家族（`shiboken6+0x2fe08` 或 `pyside6+0x1c91e`），**不算新回归**。
2. 再看**WER 模块+偏移**：`pyside6.abi3.dll+0x1c91e` / `shiboken6.abi3.dll+0x2fe08` 皆已知；出现**新偏移**才按新回归查。
3. 不要再把“`KeyboardInterrupt` 越过 Qt 边界”当根因：PySide6 6.12 会吞掉回调内的 `KeyboardInterrupt`，**实测 0 次崩溃**；它只造成“中断吃掉退出回调 → 事件循环不退出（卡住）”。
4. 正常关窗（含录音/回放/拔设备/发射中收尾）实测 5/5 退出码 0、无残留线程；出现异常退出码时先按 1–2 对照，不要从业务改动找。

| 用户可执行的退出方式 | 风险等级 | 实测 / 依据 | 能否修 | 给用户的建议 |
| --- | --- | --- | --- | --- |
| 关闭窗口（空闲 / 录音中 / 回放解码中 / 设备已拔出 / 发射中） | **低** | 5/5 路径退出码 0、无残留线程；录音空文件按 S7 删除，状态栏无报错 | 无需修 | 正常使用；收尾时等状态栏提示消失再关机 |
| 文件菜单「退出」 | **低** | `exit_action.triggered.connect(self.close)`，与关窗同一 `closeEvent` 路径 | 无需修 | 等同关窗 |
| 控制台 Ctrl+C（仅 `python desktop/main.py` 开发场景；pythonw/打包版无控制台） | **中，已降为低** | 修前：中断被 PySide 吞，可能吃掉退出回调 → 事件循环不退出（卡住）；修后（`10efa40c`）：2/2 退出码 0、无残留线程、override 报错 0 条〔证：`10efa40c` — `desktop/main.py:815` — `def _install_sigint_graceful_quit(app):`（基准 `10efa40c`）〕 | **已修**（`desktop/main.py::_install_sigint_graceful_quit`） | 用户侧遇不到；开发时按一次 Ctrl+C 即优雅退出 |
| 任务管理器结束进程 / CI 看门狗强杀 | **中（不可修）** | 20 次强退：**11 次 `0xC0000005`（`shiboken6.abi3.dll+0x2fe08`）**，9 次正常（55%，CI 34–74%）；裸 `QWidget` 8/8 不崩；无 PDB，无法定位到函数 | **不能修**：Windows `ExitProcess` 期间 PySide/shiboken 活对象收尾竞态 | 尽量用关窗/菜单退出；强杀出现 0xC0000005 属已知家族，**不代表数据损坏或新回归** |
| 断电 / 蓝屏 / 系统崩溃 | 不可评估 | 无数据 | 无法修 | 不属于本项 |




## 附 J：历表月相照度反转（已修 `056e0732`，2026-11-05，天空线追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L46 | **`solar_system` 三个后端把「日月距角」当成「月处相位角」直接套 `0.5*(1+cos)`，照度整条反转**：2026-11-09 13:30 UTC 新月（距角 6.05°）历表给 `illum=0.997`，渲染成满月；满月时刻给 0.003 | 天空线：旧矩阵「蛾眉」格真实距角 121.8–143.1°（物理是凸月）却被标成 0.10–0.24；同一旧 `phase_angle_deg` 字段实际存的是距角，字段名与语义也错位 | **已修**：换算收敛到 `moon_illum_from_elongation` 一处（`illum = 0.5*(1-cos 距角)`，月处相位角 `≈180°-距角`），skyfield/jplephem/astropy 三后端共用；渲染层 `cos α = 2·illum-1` 未改。顺带修好 jplephem 段方向（`spk[center, target]` 曾写反，后端整条不可用） | `pytest tests/test_moon_illumination_real_ephemeris.py`：新月 ≤0.02、满月 ≥0.98、上下弦 0.5±0.03、单调递增、skyfield/jplephem 差 ≤0.01、新月亮区面积 ≤0.02（旧值 0.997 必红）；astropy 未安装按环境 skip 〔证：`056e0732` — `mbdsdr_ai/solar_system.py:589` — `def moon_illum_from_elongation(elong_deg: float) -> float:`〕 |

> 口径说明（月相「细牙不可辨」）：新月 24 格实测 `illum 0.002–0.011`、**亮区面积 0.000–0.005**。意思是渲染**确实画了**亮区，但面积 <0.01（满盘约 10⁴ px² 时仅数 px²），视觉上不可辨——**不是「渲染没画」**。判词一律按「面积 <0.01 导致不可辨」表述。

## 附 K：历表行星照度三角形退化（已修 `12040e7d`，2026-11-05，天空线追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L47 | **`get_planet_position` 把行星日心距与地心距都填成 `pos.distance_au`**，日-行星-地球三角形退化为 `cos χ = R/(2Δ)`：内行星下合余弦被夹到 1（金星下合报告 1.000，物理应 0.006），外行星恒报 0.53–0.87 的假「半亮」（木星方照 0.549，实应 0.991） | 天空线：DE421 逐日扫描地心距角极值定位的真实时刻（2026-10-25 金星下合、2027-05-26 火星方照等）；外行星「合日」被误当新月处理（物理上仍接近满相，最小照度在方照） | **已修**：三边分别取日心距 / 地心距 / 日地距，唯一换算入口 `planet_illum_from_geometry`（`illum = 0.5*(1+cos χ)`），三后端共用；退化三角形直接报错，不静默兜底。天空视图经 `astronomy/planets.py`（Meeus，本就用真实日心距）未受此缺陷影响；该模块现也不再自写余弦定理，改为调用同一入口（交叉校验 9 时刻最大照度差 2.43×10⁻⁵；另加 4 时刻 × 4 行星的模型精度带约束：`|Δcos χ| ≤ 5×10⁻⁴`、`|Δillum| ≤ 3×10⁻⁴`，实测最坏 2.900×10⁻⁴ / 1.450×10⁻⁴，均出现在 mercury @ 2026-10-25。**这不是误差上限声明，是两套实现的最大分歧**（两条路径各自内部并不以此为准；该带宽只用于「谁悄悄改坏了一边」的回归判定，不能引用为「行星照度误差 ≤5×10⁻⁴」）。**1×10⁻⁶ 不可达**——公式已单源，剩余差只来自 Meeus ch.31 与 DE421 的星历精度；谁把任一侧改出该带宽，测试即红。**带宽不是「宽到能过」**：两条路径在固定时刻/固定星历下是确定性的，2.900×10⁻⁴ 是常量而非抽样，1.72 倍不是统计裕度；带宽要防的是 1e-2~1e0 量级的传参/公式错——反向变异实测最小 8.48×10⁻³（`r_sun`/`delta` 互换），`r_geo` 填进 `r_helio` 位有一个近退化例 2.24×10⁻⁵（土星 2026-12-30，r_helio≈delta），由同源 1e-12 精确网 `test_ephemeris_illum_matches_same_source_triangle` 兜住；历史错误值 0.86697 / 1.00000 / 0.60227 与当前正确值差 8.66×10⁻¹ / 9.94×10⁻¹ / 3.98×10⁻¹，带宽必红。**若有意升级星历或模型**（换 DE440、换高精度级数），重测后同时更新阈值与本条文档，不许为绿放宽） | `pytest tests/test_planet_illumination_real_ephemeris.py`：金星下合 ≤0.02、上合 ≥0.99 且严格 <1，水星上下合两极端，火星冲日 ≥0.99 / 方照 <0.95，木星土星方照 ≥0.98 且与 1 的差 ≥0.002（证明不是夹值），三后端同刻差 ≤0.01（astropy 未安装按环境 skip） 〔证：`12040e7d` — `mbdsdr_ai/solar_system.py:643` — `planet_illum_from_geometry`〕 |

## 附 L：频谱面板几何漂移（既有，冻结期不修；2026-11-05，可发现性线追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L48 | **频谱面板比基线矮 14px：320×347 vs 320×361，宽高比 0.9222 vs 0.8864** | 可发现性线；2026-12-11 复核：`QT_QPA_PLATFORM=windows python -m pytest tests/test_ui_layout_locks.py -k "panel_screenshot and spectrum and 1000x600"` 复现，断言原文 `AssertionError: spectrum 几何漂移: 当前 320x347 基线 320x361（Δw=+0 Δh=-14，像素容差 ±2px；宽高比 0.9222 vs 0.8864 Δ=+0.0358，比例容差 ±0.0105）`；同尺寸的 `adsb_empty` / `freq_readout` 均通过。**offscreen 下不会复现也不会通过**：虚拟屏可用宽 800px，四个尺寸档全被 `skip`（缺屏幕，不是绿）。该用例复用模块级窗口，几何依赖同尺寸组内前序用例留下的状态（左栏此时约 320 宽，单独起窗是 389），复现要按同组顺序跑，不能只起一个空窗口对。**2026-12-11 第二轮定位**：`_normalize()` 会把宽度按比例缩到 320，所以 Δh=−14 本质是**高宽比**变化（当前 422/389=1.085，基线 361/320=1.128），不是频谱控件最小高不够；实测窗口 1000×680 时 `left_tab` 高 525、`page` 492，页内只有 `QFrame`(38) + 横幅(24) + 间距 8 + 频谱(422)。基线那 1.128 的比例反推左栏当时约高 542（**推断**，基线图本身量不到左栏），即比本机当前 525 多约 17px；**但第三证（a2be554a 自身也红）说明这 17px 不是这一个月内的布局改动造成的，而是基线生成环境的字体/DPI/可用高度与门禁机不同**，所以不能按「顶栏/底坞长高」去改产品代码 | **非产品回归（2026-12-11 第三证），但锁在本机仍红**：在基线文件引入提交 `a2be554a` 上按同一命令复跑，仍是 **320×347 vs 320×361**（数字与 HEAD 逐位相同）→ 基线是在另一套字体/DPI 环境下生成的，本机从未匹配过，不是这一个月改坏的；旧记录 228/240 已过期。不手改 `tests/baselines/`：要么换回基线生成环境复跑，要么在门禁机上用受控 `--update-baselines --reason … --accept-geometry-change` 重拍并经人工复核（本轮未做）；在此之前不得把它当布局回归去改产品代码 | 复跑同上（必须 windows 平台插件，offscreen 会 skip）；在基线生成环境应为 320×361；在本机重拍基线必须走受控更新 + 人工复核，不得手改 `tests/baselines/`。2026-12-11 起 `guarded_update` 会把生成环境（DPR/字体/屏幕/Qt 版本）写进 `*.labels.json` 的 `meta`，几何失败时断言信息直接用 `env_diff_text()` 报「环境不一致」；旧基线没有 meta 时明说「无法区分」，不再让人靠 bisect 猜 |

## 附 M：采样率 0.250 MS/s 证据分级与真机验证（2026-11-05，参数治理线追加）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L49 | **250 kHz 档位：驱动合法区间有依据，真机稳定性未核实** | 驱动依据：librtlsdr 合法区间 `(225000,300000] ∪ (900000,3200000]`、`(300000,900000]` 为死区（本仓落点 `mbdsdr_ai/sdr_backend.py:_clamp_sample_rate`，规则来源 librtlsdr.c）；250k 是低段唯一档（SDR++ `main.cpp:27-39` 名单）。C++ 侧早已在用：`cpp/src/dsp/device_capabilities.cpp:kRtlsdrSrMinHz=250000.0`、`kCandidateRatesHz` 首项 250k、`cpp/tests/test_device_capabilities.cpp` 断言 `opts.contains(250000.0)`。真机依据**缺**：仓内无真机 `get_sample_rate()` 读回、无 10 s 丢样计数；`tests/fake_rtl.py` 接受任意 rate、不校验区间，**测试通过不等于硬件通过** | **未核实（真机）**；驱动侧“合法”已核实。处置已裁定：**不做默认值**；测试不得假定 `set_sample_rate(250_000)` 一定成功；失败必须回落 **1.024 MS/s** 并给可读错误，不许静默吞 | 按 M.2 清单在真机跑一次；通过前 250k 只能作为“可选档 + 失败可回落”，不得进默认、不得进验收基线 |

### M.1 实现约束（写进验收，不写进实现细节）

1. **不做默认**：`mbdsdr_ai/sdr_backend.py:DEFAULT_SAMPLE_RATE_HZ`、`desktop/config_schema.py:sample_rate_hz`、`cpp/src/core/tokens.h:kDefaultSampleRateHz` 一律保持 `2_400_000`；250k 只作为下拉可选档。
2. **测试不得假设 set 成功**：测试必须写成两分支——
   - 成功：`set_sample_rate(250_000) is True` 且 `get_sample_rate() == 250_000`（允许驱动读回 ±1 Hz，超出即红）；
   - 失败：返回 `False` 或抛异常时，必须走回落，**不得**把 `status.sample_rate_hz` 或配置写成 250k；断言最终 `get_sample_rate() == 1_024_000` 且错误文本含“0.250 MS/s”。
3. **失败回落目标固定 1.024 MS/s，不是“最近档”**：请求值本身是 250k 时，`nearest_sample_rate` 仍会返回 250k；因此失败回退必须是显式 `250k → 1.024M`，不能复用最近档（否则会一直在 250k 上重试）。
4. **可读错误**：桌面状态栏/日志必须写清“设备不接受 0.250 MS/s（回读 <实际>），已回落到 1.024 MS/s”；只记 `logger.info`、界面不提示 = 不合格。
5. **回填与写回**：下拉回填到 1.024M，并把实际生效值写回配置，避免每次启动重复回落。
6. **单位**：一律 `0.250 MS/s`（`desktop/constants.py:format_sample_rate`、移动端 3 位小数 `MS/s`），**不写 `250 kHz`**（文案审计线 U-03 口径）。

### M.2 可执行真机验证清单（RTL-SDR / R820T2，直插 USB，关闭其他占用进程）

| 步 | 操作（可直接复制） | 通过判据 | 失败记录 |
|---|---|---|---|
| 0 | `python -c "from mbdsdr_ai.sdr_backend import RTLSDRBackend; b=RTLSDRBackend(0); print(b.connect())"` | `True`，无 USB 权限错误 | 记设备型号/driver/libusb 版本 |
| 1 | 设 250k 并**立即读回**：`b.set_sample_rate(250_000)` → `b.get_sample_rate()` | 返回 `True`；读回 `250000`（±1 Hz）；`status.sample_rate_hz` 同步 | 记返回值、读回值、`status.last_error` |
| 2 | 跑 10 s 看丢样：`s0=b.get_status().dropped_samples; time.sleep(10); s1=b.get_status().dropped_samples` | `s1-s0 == 0` 记通过；`>0` 记“高频丢样”并附数值，**不判通过** | 记 `dropped_delta` / `samples_read` / TSC 负载 |
| 3 | 切回 2.4M：`b.set_sample_rate(2_400_000)` → `b.get_sample_rate()` | `True` 且读回 `2400000` | 记返回值/读回/异常栈 |
| 4 | 再切 250k 一次 → 读回 | 仍能 `250000`，**不锁死** | 记第几次失败 |
| 5 | 250k 下 span 观察谱线/瀑布 60 s，并记录 bin 宽 | 不卡死、谱线随频点变化；`250000/2048 ≈ 122.07 Hz`（FFT 2048） | 记截图/卡死时刻/CPU |
| 6 | 250k 下切一个 tuner 频点（如 88.1M → 145.0M） | 切频后仍返回 250k、无 overflow 激增 | 记读回与 `retune_dropped_samples` |

结果表模板：`设备型号 | 步1 读回 | 步2 dropped_delta | 步3 读回 | 步4 是否锁死 | 步5 bin 宽 | 结论（通过/未通过/部分）`。

### M.3 已知边界（250k 专属，验收时必须写清）

- `cpp/src/control/control_hub.cpp:kScanHalfWindowHz = 200e3`：半窗 200 kHz → 全窗 400 kHz，**超过 250k 档的奈奎斯特 125 kHz**。250k 档下 `start_scan_link` 不能按现参数工作；实现 C 时要么在该档禁用链路扫描并给可读原因，要么把半窗按采样率夹到 `< sr/2`（本项目前未裁定，登记为待办，不得静默给出空扫描结果）。
- 250k 档的 waterfall/谱线列宽按 FFT 自然变化，无额外最小宽度约束（见账本附录 C.5“瀑布最小宽度”）。
- 移动端若同时开放 250k，`mobile/lib/pages/spectrum_page.dart` 的“值不在集合回 `.first`”会把 250k 兜底成 1.024M；改档必须先改兜底。

### M.4 C++ 内核采样率「失败可见 + 硬件读回」证据（2026-11-06，内核线追加）

> 编号说明（2026-11-06，与限制总账 owner 对齐）：本附表原用 L50–L52，与附 O 的 L50–L52 撞号；按「全表编号唯一」规则改为 **L58–L60**，内容不变。

| 编号 | 条目 | 证据 | 现状 | 边界（必须照实说） |
| --- | --- | --- | --- | --- |
| L58 | **C++ 侧采样率写入失败此前不可见** | 旧形态：cpp/src/dsp/rtl_sdr_source.cpp 运行时 setSampleRate 调 rtlsdr_set_sample_rate 不看返回值；control_hub.cpp:cmdSetSampleRate 只 needDbl 后回填请求值 | **已修 — `dd72ba1c` — `cpp/src/dsp/rtl_sdr_source.cpp:489` — `pushSampleRate`**：RtlSdrSource::pushSampleRate 检查 rc；rc≠0 **保留原采样率**、记 sampleRateError_、qWarning，并由 SpectrumEngine 发 sourceError；control_hub::set_sample_rate 按 tokens::kSampleRatesHz 逐档比对、档外显式拒绝（与 agent_tools.cpp:3342-3354 同文案） | 注入反证：`test_rtl_sdr_tune.cpp:sampleRateRcFailureIsVisible/FailsStart`（假 ops 返回 `-22`）；`test_control_hub.cpp:setSampleRateRejectsOutOfTier` |
| L59 | **硬件采样率读回此前被当作「不可用」** | 实测：`C:\Users\xxhzb\src\librtlsdr\include\rtl-sdr.h` 声明 `uint32_t rtlsdr_get_sample_rate(rtlsdr_dev_t*)`（注释 “Get actual sample rate the device is configured to”）；`librtlsdr.c` 中 `rtlsdr_set_sample_rate` 末尾把**真实速率**写回 `dev->rate`，`rtlsdr_get_sample_rate` 直接返回它。`build-local/CMakeCache.txt` 锁定该移植树（`C:\Users\xxhzb\src\librtlsdr`） | **已用**：`rtl_sdr_ops.h` 新增 `getSampleRate`（追加在结构体末尾，旧位置初始化自动为 null）；`RtlSdrSource` 写入后读回，不一致时同时报「请求值/读回值」；`get_status` 增加 `sample_rate_readback_available` / `sample_rate_status` / `sample_rate_error` | 读回是**驱动自报值**（已含 PPM 修正、取整），不是独立时钟测量；ops 表无该项（旧假表/无 RTL 后端）时状态串必须是「采样率=请求值，硬件读回不可用」，**禁止**把请求值伪装成读回值。反证：`test_rtl_sdr_tune.cpp:sampleRateReadbackMismatchIsExposed/UnavailableIsHonest` |
| L60 | **真机逐档读回**（E2 可复跑，2026-11-06 03:05） | 脚本 `scripts/sample_rate_readback_check.py`（入库 `754f64e6`）；先验独占：`rtl_test -t` → `Found 1 device(s)` / `Generic RTL2832U` / `Found Fitipower FC0012 tuner` / `SN: 77771111153705700`；命令 `python scripts/sample_rate_readback_check.py --mode real`；**stdout 入库** `docs/evidence/sample-rate-readback-20261106-0305.txt`（867 B），**SHA-256 `17C6456A70FEC060A8092175E4E46CA46BF1439AB774EECCC41468DF009692A7`**；结果 **12 档：11 一致 + 1 不一致**（请求 `2,800,000` 读回 `2,880,000`，+80,000 Hz），退出码 **1**（失败点是这一档，不是 USB 打不开） | **E2 可复跑（仅限同型号 FC0012 + 相同驱动）**。历史 **E3**（2026-11-06 01:05–01:10）：原始 stdout 落 `D:\mbdsdr\.tmp\rb_real.txt`，按临时文件当删纪律已删除、未入库无哈希；复跑曾被 `LIBUSB_ERROR_IO (-1)` / `LIBUSB_ERROR_ACCESS (-3)` 挡住 → 该段只能按「当时有证据、现不可复跑」引用（保留为历史，不再作最新判据） | 独占 RTL（无 `rtl_tcp`/SDR 进程）→ 重跑同一命令 → **重算 SHA-256 并更新本行**；`2.8M` 档两次实跑均吸附到 `2.88M`（+80,000 Hz），与 `--mode clamp` 假后端同档抓到的一致，判为设备/驱动取整行为；读回是**驱动自报值**（含 PPM 修正/取整），不是独立时钟测量，引用须带日志路径与上面的 SHA-256 |

## 附 N：桌面自动重连 / 热插拔恢复（2026-11-26 接入）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L48 | **自动重连 / 设备热插拔：桌面已接入** | `desktop/main_window.py` 的 `_schedule_sdr_reconnect` / `_on_sdr_reconnect_timeout` / `_on_device_plugged` / `_on_auto_enum_ready`：曾连到设备且用户未主动断开时，掉线按 1/2/4/8/16/30 秒退避持续重试，插回信号立即触发；自动枚举只构造后端，硬件连接统一走 `_connect_backend` 的连接闸门与代次。`tests/test_desktop_hotplug_autorecovery.py` 已去掉 xfail，覆盖插回、主动断开抑制、退避封顶、离线禁硬件、迟到结果关闭、超时收尾不抢设备 | **已接入**。真实硬件探针验证启动自动连上 RTL-SDR，模拟掉线后自动重新打开成功；GNSS 自动探测也从“约 5 分钟放手”改为持续重试，直到成功或用户手动断开/指定端口 | 真机拔插回归：`pytest tests/test_desktop_hotplug_autorecovery.py tests/test_link_state_visibility.py -q`；硬件探针只记录连接状态，不把坐标写入 tracked 文件 |
| L49 | **状态栏文案不构成假承诺**（核查结论：通过） | `_handle_backend_lost` 仅在 `_sdr_auto_reconnect_wanted=True` 且未主动断开、非离线时显示“正在自动重连”；`_schedule_sdr_reconnect` 显示真实退避秒数；用户主动 `_disconnect()` 会置 disabled 并停定时器 | 诚实 | 任何自动重连文案必须保留对应定时器/闸门；删除实现时同步删文案与回归 |
| L68 | **跨端实时 SDR/GNSS 状态：配置不等于在线** | `desktop/main_window.py:_device_runtime_sources` 从主窗当前 `_active_sdr_backend` 与 `_gnss` 构造只读快照；`mbdsdr_ai/device_gateway.py:build_desktop_status_provider` 将实时 SDR 与 rtl_tcp/租约配置合并，GNSS 只投影端口/fix/卫星/HDOP/天线/更新时间，明确剔除经纬度与海拔。`tests/test_device_gateway.py`、`tests/test_desktop_device_gateway_dialog.py`、`tests/test_desktop_hotplug_autorecovery.py` 钉扎缺快照、坏形状、坐标不泄露与真实后端来源 | **已接入**。真实硬件探针 `D:/mbdsdr/output/realtime_gateway_status_1126.json`：启动后 SDR/GNSS 均在线，GNSS 有 fix；模拟 SDR 掉线后自动恢复并再次发布在线；两次 `/status` 均 HTTP 200、`missing=[]`、GNSS 无坐标。Android 15 模拟器装机证据 `D:/mbdsdr/output/mobile_realtime_status_acceptance_1126.json`：配对后自动读到真实 SDR/GNSS，暂停网关后标“未联网·上次结果”，恢复后自动清除且无需重新配对；截图/token/真实坐标均未落仓库 | `pytest tests/test_device_gateway.py tests/test_desktop_device_gateway_dialog.py tests/test_desktop_hotplug_autorecovery.py -q`；`flutter test test/settings_page_gateway_test.dart`；PICO 以 `GatewayControllerTest` 与 JVM 全量回归为准；PICO 真机/模拟器运行仍受任务 #130 的既有环境边界约束 |

> 与热插拔 10 次基线的关系：`tests/test_backend_reconnect_stress.py` 证明的是 **`SDRBackend`/接收流水线不泄漏**，不是「桌面产品能热插拔」。本条登记的桌面行为以 `test_desktop_hotplug_autorecovery.py` 与真实硬件探针为准。

## 附 O：卫星过境数据/文案三条实测（2026-11-05，卫星过境线追加）

> 口径：TLE 老化用 ISS 同根数合成 TLE（历元 = 运行时刻 − 0/30/90/365 天，校验和重算），
> 站址 [已脱敏]/20.0°E/0 m，24 h 窗口、峰值门 10°；新鲜基准首条中天 13:35:01 UTC / 17.58°。
> 「真实中天时刻」= 用新鲜 TLE 的首条中天时刻，再用老化 TLE 反算该瞬间仰角。
> 合成 TLE 只改历元、不含真实 ISS 的机动/大气漂移，故下列偏差是**下界**，不是上限。

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L50 | **TLE 老化后过境仍照算，且看起来和新 TLE 一样** | 30 天：首条预测 20:47:47 / 12.18°（较新鲜首条 +7h12m），真实中天时刻 **-43.38°**（地平线下）。90 天：01:28:54 / 88.55°（+11h53m），真实中天时刻 **-27.95°**。365 天：01:24:20 / 10.87°（+11h49m），真实中天时刻 **-25.30°**。三者 `tier=dead`、`accuracy_risk=unusable`、`time_precision_s=60`。注意 `time_precision_s=60` 是**预测时刻精度**约 60 秒，不是卫星位置精度 | **已修（可见性）**：`SatellitePass` 带 `tle_age_days/tle_tier/accuracy_note`（05f3a6b5）〔证：`05f3a6b5` — `mbdsdr_ai/new_spacetime_timeline.py:151` — `tle_age_days: Optional[float] = None`（基准 `05f3a6b5`）〕；面板表格追加「（TLE 失效 365 天）」，提示区按**年龄判定表**分级给文案（2026-11-06 补 `age_band`/`band_note`），365 天原文「TLE 提醒：1 颗（ISS (ZARYA)，逐条年龄见卫星名后标注）。TLE 已失效（365 天，超过 90 天）：轨道已严重不可信，过境时刻仅供占位，禁止用于跟踪/调谐，必须刷新星历（time_precision_s=60 是预测时刻精度约 60 秒，不是卫星位置精度）。」 | `pytest tests/test_tle_age_visibility.py tests/test_pass_ui_warnings.py`；把老 TLE 的 age/tier 去掉或改回「新鲜」即红；365 天不落到 dead 档即红 |
| L51 | **全表 ×72h 预算：面板只能走 TimelineEngine，禁止改回 `sat_passes`** | N=6（`DEFAULT_SATELLITES` **全表**，不是只算选中）：TimelineEngine 60s 步长 总 **0.187s** / 均 **0.028s** / 最慢 ISS **0.038s** / 83 条；N=12 实测 **0.232s** / 164 条。`orbit.predict_passes_report`（60s+2s）**1.311s** / 均 0.218s / 最慢 NOAA19 0.234s。`sat_passes.predict_passes`（单星控制器路径，含细扫）**16.5s** / 均 2.75s / 最慢 NOAA18 3.26s；线性外推 N=12 约 **33s** | **已确认 + 已约束**：面板对 `DEFAULT_SATELLITES` 全表计算；N 翻倍对 TimelineEngine 仍 <0.3s，可接受；`sat_passes` 路径**不可用于 UI 同步**（N=12 约 33s），只允许单星按需（`get_satellite_pass`）。谁把面板引擎换成 `sat_passes` 或改成只算选中，须重测并更新本条 | 按本条数字复跑；面板路径实测 <0.3s、全表条数随 N 翻倍；若改路径后 >1s 或条数不随 N 增长即红 |
| L52 | **`station_warning` 的真实可见面（不是「进了日志就算」）** | (0,0) 控制器实测返回 **2 条**并带 `station_warning="null_island_0_0（显式输入坐标恰为 0,0（几内亚湾）；照常计算，但位置可疑）"`。可见面：SDR 工具 `_satellite_passes` 首行、agent `_passes` 顶层字段、MCP `get_satellite_pass` 返回字段、控制器返回值、面板提示区（新增）；不可见面：状态栏不展示过境结果（仅天空图 3s 瞬态提醒）；仓库无过境导出功能，MCP JSON 是唯一导出面（含该字段） | **已修（面板 + AI 文本）**：`sdr_tools` 首行「站址提醒：…」（cff501fc）〔证：`cff501fc` — `mbdsdr_ai/sdr_tools.py:5639` — `out = f"站址提醒：{station_warning}\n\n" + out`（基准 `cff501fc`）〕；面板提示区原文「站址提醒：null_island_0_0（…几内亚湾）…」（0232887c）；`orbit.degraded` 中站址条目改到末尾，不再抢 `identity_mismatch`/`tle_dead` 首条（f2c65c46） | `pytest tests/test_station_warning_visibility.py tests/test_pass_ui_warnings.py mbdsdr_ai/tests/test_tle_integrity.py`；删掉首行文案、面板不显示，或站址条目回到 degraded 首位即红 |

> **TLE 年龄分级判定表（单一事实源：`mbdsdr_ai/tle_integrity.py` 的 `age_band()` /
> `band_note()`；面板、SDR 文本、AI/控制器返回与本文档同源，禁止各处另写一版）**
>
> `tier` 只有 4 档（fresh/usable/expired/dead），展示层把 dead 再拆成
> 「31–90 天」与「>90 天」两档：31 天和 365 天不能共用一句。

| 档位 | 年龄 | tier | accuracy_risk | time_precision_s | 确切文案（`band_note()` 原文） |
| --- | --- | --- | --- | --- | --- |
| fresh | ≤24 小时 | fresh | low | 1 | TLE 新鲜（N 天，≤24 小时）：过境时刻按秒级精度给出。 |
| usable | >24 小时，≤7 天 | usable | moderate | 1 | TLE 可用（N 天，≤7 天）：过境时刻可能有数十秒级漂移，临近时建议刷新 TLE。 |
| expired | >7 天，≤30 天 | expired | high | 60 | TLE 已过期（N 天）：传播误差可达数分钟，过境时刻仅按分钟级给出，不可默认用于精确跟踪（time_precision_s=60 是预测时刻精度约 60 秒，不是卫星位置精度）。 |
| stale | >30 天，≤90 天 | dead | unusable | 60 | TLE 已失效（N 天，31–90 天档）：轨道已不可信，过境时刻仅供占位，必须刷新星历后才能跟踪（time_precision_s=60 是预测时刻精度约 60 秒，不是卫星位置精度）。 |
| dead | >90 天（含 365 天） | dead | unusable | 60 | TLE 已失效（N 天，超过 90 天）：轨道已严重不可信，过境时刻仅供占位，禁止用于跟踪/调谐，必须刷新星历（time_precision_s=60 是预测时刻精度约 60 秒，不是卫星位置精度）。 |
| unknown | 历元不可解析 | unknown | unusable | 60 | TLE 年龄未知（历元无法解析）：无法判断星历是否新鲜，轨道不可信，必须刷新星历后才能跟踪（time_precision_s=60 是预测时刻精度约 60 秒，不是卫星位置精度）。 |

> **过境时刻的三条路径与精度（凡用户可见的时刻必须标来源；同屏不许混用两种精度而不标注）**

| 路径 | 用户可见面 | 采样/细化 | 实测偏差 | 界面标注 |
| --- | --- | --- | --- | --- |
| `TimelineEngine`（`new_spacetime_timeline`） | 新时空面板表格 + 提示区 | 60 秒粗扫网格 + **AOS/LOS 二分**（容差 0.5 秒，单一来源 `sat_passes.PASS_BISECT_TOL_S`）+ **2 秒细扫**校正中天/峰值仰角（与 `sat_passes.refine_culmination` 同一实现） | 中天时刻约 ±1 秒（2 秒网格半格）；AOS/LOS 二分容差 0.5 秒——固定 ISS 夹具（2008-09-20 06:00Z，[已脱敏]/20.0°E）实测升落仰角残差 ≤0.014°，同一过境最近的 60 秒网格点残差为 1.6°/2.4°；峰值仰角同 2 秒细扫口径。若二分区间不成立/端点仰角异常/传播失败，**保留粗扫网格点**并置 `aos_refined=False`/`los_refined=False`（`crossing_tol_s=0`），窗末截断的落下同样不标收敛，不静默声称已收敛 | 面板提示区已同步：全部收敛时给「±0.5 秒」；存在未收敛过境时明说「退回粗扫网格点，按 ≤60 秒承诺」。完整口径见本行。这是预测时刻精度，不是卫星位置精度。与 `sat_passes.predict_passes` 的逐条对拍已做（2026-11-22，同一 ISS TLE/站址/UTC 起点/仰角门，24 h 窗）：2008 TLE 夹具 6 条过境 AOS 差 ≤0.469 s、LOS 差 0 s、中天差 ≤1.531 s、最大仰角差 ≤0.0055°；2026 TLE 夹具 4 条过境时刻差全 0 s、最大仰角差 ≤0.0010°（`tests/test_pass_time_single_source.py::test_timeline_matches_sat_passes_predict_passes`）。仍未覆盖：非 ISS 倾角（极轨/太阳同步）、高轨与大偏心率、<5° 的极低仰角擦边门、超过 24 h 的窗末截断配对。 |
| `sat_passes.predict_passes` | SDR 工具文本 / controller / MCP `get_satellite_pass` / agent `_passes` | 60 秒粗扫 + **2 秒细扫** + 0.5 秒二分 | 升落二分容差 0.5 秒；中天为 2 秒细采样的一格（≤1 秒） | SDR 文本、controller 与 agent 的 `pass_time_source` 均消费 `sat_passes.grid_manifest()['accuracy_note']`，不再各自写秒数；controller/MCP 另带 `pass_time_sampling_precision_s=1.0` |
| `compute_pass_peaks`（`rf_sky_view`） | 天空图「未来过境」列表 | 60 秒粗扫 + 2 秒细扫（无二分） | 同 sat_passes 细扫口径（无 0.5 秒升落二分） | 列表标题追加「· 2s采样」；完整口径见本表与面板提示区 |

---

## 附 P：解码流水线（P5 续，2026-11-05 增补）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L53 | **「跟不上」的后果：本模块不丢样本，丢样本发生在 SDR 缓冲层** | `mbdsdr_ai/decode_pipeline.py:behind_report` 实测（3 帧 ADS-B fixture）：消费侧慢 4× 时 `keeps_up=False`、`backlog_samples=0`、`source_overflow=False`；瓶颈级由 `bottleneck_stage` 给（按耗时占比），同步离线处理无内部队列 | **口径已明写**：本模块不积压、不丢样本；源端溢出（SDR 缓冲覆盖）本模块观测不到，不伪造计数。**UI 与能力矩阵不得称「实时解码」**（矩阵「诚实边界」已加同句） | `pytest tests/test_decode_pipeline_e2e.py -k behind`；把 `backlog_samples` 改成非 0 或删掉 interpretation 原文即红 |
| L54 | **两种「丢」一个词不能覆盖** | `dropped_frames` 只在 AIS `sync`（HDLC/FCS）与 ADS-B `frame`（CRC-24）级计数；跟不上的样本丢失不经过此处。摘要 `performance_summary.drop_accounting` 与 `behind_report.drop_accounting` 都带原文区分 | **已分离表述**：FCS/CRC 失败 ≠ 未处理样本；后者不归本模块计数 | `pytest tests/test_decode_pipeline_e2e.py -k drop_semantics`；删掉 `drop_accounting` 或把它并入 `dropped_frames` 即红 |
| L55 | **ADS-B 频偏容差（显式混频，不是自动频偏估计）** | 8 MS/s、3 帧合成 fixture 实测：`±200 Hz → 3/3`；`±1 kHz → 2/3`（一帧 CRC 失败，`ok` 仍 True）；偏移增大**不单调**（`±2 kHz 3/3`、`±5 kHz 2/3`、`±10 kHz 3/3`）。原因是包络检波对相位不敏感，残余差异来自抽取滤波与位定时的边缘效应，不是频率选择性 | **已量化**；不承诺单调频偏容差，也没有自动频偏估计（C 侧 AFC 不在本模块） | `python -c "from mbdsdr_ai.decode_pipeline import sweep_frequency_offset; ..."`（见 `tests/test_decode_pipeline_e2e.py::test_adsb_frequency_offset_tolerance_200_and_1000_hz`）；把断言写成 ±1 kHz 全解即红 |
| L56 | **APRS：AFSK 链路已接线，但只有合成验证、无 OTA 证据** | `mbdsdr_ai/decode_pipeline.py`：`.cf32` 走 `run_aprs_pipeline`（NFM 鉴频 → Bell202 AFSK 1200bd → NRZI → HDLC 0x7E/去填充 → CRC-16/X.25 → AX.25 地址/路径/payload）；`.wav` 走 `run_aprs_wav_pipeline`（**16-bit PCM 单声道、任意 fs ≥ 4800**，44.1k/48k/8k 实测重采样到 48k；立体声/8-bit/浮点**不做静默下混或降位深**，报 `unsupported_format` 且 detail 点名声道数/位深/编码；格式合法但解不出时报具体解码失败码，不让格式门背锅）。`tests/test_decode_pipeline_e2e.py` 对合成 2 帧（含 digipeater 路径）从 cf32 与 44.1k/48k wav 两条入口逐字节对拍 `frame_hex/info_hex`；`decode_router._route_aprs` 接 `.cf32/.cfile/.wav`。灵敏度基线（鉴频后 48k **音频域** AWGN，种子 20261104、20 次/档、网格 -10..16 步长 2）：90% 成功率下限 **0 dB**、首次 100% 为 **2 dB**；该口径与复基带 AIS/ADS-B 不可横向换算，测试只钉单调性与临界档区间（-6..2 dB），不钉具体 dB | **已接线 + 合成验证**；能力矩阵 `aprs` 证据等级 `partial` 并写明「合成验证、无 OTA 证据」；**不得称「OTA 支持/空口验证通过」**，也不得把音频域 SNR 当空口灵敏度 | `python scripts/make_decode_fixtures.py --check`；`pytest tests/test_decode_pipeline_e2e.py tests/test_digital_modes_capability.py tests/test_decode_sensitivity.py`；`python scripts/decode_sensitivity.py --modes aprs --snr -6:6:2 --trials 10`；把 evidence 改成 `real`、文档写「OTA 已验」或声称支持立体声/8-bit/浮点即红 |
| L57 | **证据范围：fixture 是 synthetic / NOT OTA** | `tests/fixtures/decode_pipeline/manifest.json` 写明 `synthetic` 与 `NOT OTA`；`decode_pipeline` 模块 docstring 与 `performance_summary.evidence_scope` 带同句 | **口径已出摘要**：禁止把 `performance_summary` 截图当空口/天线结论；空口结论只来自 P2/P4 真实录证据 | `pytest tests/test_decode_pipeline_e2e.py -k synthetic`；从 manifest 或 `evidence_scope` 删除 synthetic/NOT OTA 字样即红 |

> 与 P2/P4 的关系：本附录只证明「流水线各级与已知真值逐字节一致」；真实空口灵敏度的证据仍在 P2 真录与 P4 长跑，两者不可互相替代。

## 附 Q：月相盘真实度（Q1 数据/几何层已做、像素层冻结；Q2–Q4 明确不做；2026-11-06 改写）

> 判定口径改为「**做 / 明确不能做**」，不再留「已知未做」这种含糊说法。
> **视觉冻结仍有效**：月相亮区半径、晨昏线椭圆、未知月相占位、行星/月亮标签形态在用户
> 裁定前一律不动。Q1 只做到**数据与几何层**，绘制层不调用（`desktop/rf_sky_view.py`
> 本轮 **0 行改动**）；所以「Q1 已做」指「可复跑的采样/反投影/亮度系数」，**不是**「月相盘
> 已经变真实了」。

### Q1 地形反照率

**结论：数据 + 几何层已做；像素应用不做（视觉冻结）。二者必须分开表述。**

采用的数据（可离线核对，`mbdsdr_ai/astronomy/moon_albedo.py`）：

| 项 | 值 |
| --- | --- |
| 数据源 | NASA PDS `LRO-L-LOLA-4-GDR-V1.0` 中的 `LDAM_4_FLOAT`（LOLA 1064 nm 月面法向反照率，Lemelin et al. 2016） |
| 下载地址 | `https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/cylindrical/float_img/ldam_4_float.img` |
| 原始文件 SHA256 | `465C537EDEB21B5CBBD2084A4F9B3F798D25B3750219998A0B4C80120768B6BD`（4,147,200 B = 720×1440 float32） |
| 原始分辨率 | 4 pix/deg（7,580.84 m/pix，赤道真值），Simple Cylindrical，行 0 = +90°N，列 0 = 0°E（`CENTER_LONGITUDE=180`、`WESTERNMOST=0`、`EASTERNMOST=360`、`POSITIVE_LONGITUDE_DIRECTION=EAST`） |
| 随包数据 | `mbdsdr_ai/data/moon_albedo_lola_2ppd.npz`（2×2 均值降采样 → 360×720 @ 2 pix/deg，float32，865,393 B）<br>`data_sha256 = aa23e2e8732895db0d25ecd6d94a6a279111be526f8ccbd9d58a956736f81c95` |
| 许可 | **Public Domain（U.S. Government Work）**。data.gov DCAT 记录（LRO-L-LOLA-4-GDR-V1.0）写死 `license = http://www.usa.gov/publicdomain/label/1.0/`、`accessLevel = public`；PDS Geosciences Node 原文「Data are free to the public and can be downloaded from our website」；法律依据 17 U.S.C. §105（USA.gov「Most U.S. government creative works … are copyright-free」）。**注意例外**：NASA 徽标/标识不在公有领域，本数据不含徽标，随包不提 NASA 标识 |
| 署名（请求，非强制） | NASA / Planetary Data System / LRO LOLA（NASA Goddard Space Flight Center）；DOI `10.17189/1520642` |

**反投影验证（三条互不相同的判据，全部可复跑：`tests/test_moon_albedo.py`，16 passed）**：

| 判据 | 方法 | 实测（2026-11-06） |
| --- | --- | --- |
| ① 往返角误差 | `inverse ∘ forward`，9 组次地球点（含 ±6°/±8° 天平动）× 全域经纬网 | **最大 5.180e-12°**（5,623 个非临边样本） |
| ② 径向恒等式（与投影公式无关） | `hypot(x,y)` 必须等于 `sin(c)`，`c` 由 **haversine** 独立给出 | **最大偏差 2.220e-16** |
| ③ 已知特征落点 | 标准光照（次地球点 (0,0) 的满月）下 8 个 IAU 目录特征反投影回自身经纬度 | **最大角误差 1.891e-14°**（第谷坑 1.041e-14°、危海 0.000e+00°；逐条表见测试输出） |

数据侧地标（用外部数据当第二真值，不是「看起来像」）：

* 月海均值 **0.1734** vs 高地均值 **0.3160**（差 +0.1426）；第谷坑 **0.3526**。
* 在目录坐标 ±3° 窗口内搜最亮格：最亮 0.3737 落在 (−42.81°, −12.61°)，距目录值 **1.04°**。
  这是「数据索引没整体错位」的证据；1.04° 的偏移属预期（格距 0.5°，第谷亮溅射毯不以
  坑心对称），**不**当作 0.5° 以内精确配准的证据。

**反证（改回错误必须红）**：

* 经度原点偏 180°（把 LDAM 当成 −180..180 读；本轮真实踩过的错）：雨海 0.1750 → **0.3289**，Δ=0.1539，测试红。
* 纬度翻转：雨海 0.1750 → **0.2922**，Δ=0.1172，测试红。
* **诚实边界**：单点反照率**抓不住经度符号翻转**——危海 (17°N, 59.1°E) 正确 0.1750，
  取反落进风暴洋仍是月海 0.1430，差 0.0320，不构成判据；经度符号由判据①③与
  `test_orientation_conventions` 的方向断言兜住。这条边界写死在测试里，防止下一个人
  把「地标对」当成「符号对」。

**误差口径（必须一起引用）**：

* 投影链自身误差 **≤ 2e-14°**（上表），这是代数逆的精度，不是月面纹理的定位精度。
* 临边（与次地球点角距 90°±0.057°）处 `asin(ρ)` 条件数发散，浮点误差被放大到 ~1e-6°；
  测试显式跳过该带（另有 `test_limb_is_ninety_degrees` 单点兜底 90° 恒等式）。
* **未接入真实天平动（Q3 不做）**：本层默认次地球点 (0,0)。真实光学天平动最大
  **±7.9°（经度）/ ±6.7°（纬度）**，纹理相对真实月面会整体偏移最多约 8°。这是输入缺失，
  不是投影错；接入 Q3 的真实天平动后该项归零。

**试过但不采用的数据源**：

| 数据源 | 许可 | 分辨率 | 不采用的原因 |
| --- | --- | --- | --- |
| NASA SVS 4720「CGI Moon Kit」`lroc_color_*.jpg/tif` | NASA 媒体使用指南（「generally … not subject to copyright in the US」，需署名；**不是** formal PD/CC0 标签） | 2K/4K/8K 等 | 它是 **base color map**（Hapke 归一 WAC 拼图的 gamma/白平衡/范围调整产物），**不是标量反照率**；拿它当 albedo 属「看起来像」。8 个 `lroc_albedo_*` 候选名全部 404，SVS 4720 不提供独立 albedo 资产 |
| USGS `Moon Clementine UVVIS 750nm Global Mosaic 118m` | **Public domain**（Access Constraints `None`、Use Constraints `Public domain`） | 118 m/px（46,080×92,160，8-bit）；完整 GeoTIFF 4 GB；页面只给 1024 px 浏览 JPG | 许可合格、可作为备选；不采用是因为完整文件 4 GB 无法随包分发，而 1024 px 浏览图没有标定元数据。**不是许可问题** |
| USGS `Lunar Orbiter – Clementine UVVISv2 Hybrid 59m` | Public domain | 59 m/px，完整 17 GB；浏览 1024 px | 同上：体量不可随包；hybrid 混入了 Lunar Orbiter 胶片细节，不是纯反照率 |
| PGDA / LOLA 1064 nm passive radiometry（PRADR） | NASA 公开 | 沿轨散点（radiance, W/m²/μm/sr） | 是沿轨辐射亮度、不是格网化反照率；要用得自己网格化并做相位函数反演，超出「最小实现」 |

### Q2 边缘暗化（limb darkening）：**不做**

* 需要什么前置：逐像素 `cos(入射角)` 着色 + **线性光强缓冲**（Lommel-Seeliger / Lambert 二选一）。
* 前置是否可得：球面几何可由现有相位角/距角推导（可得）；**线性光强缓冲不可得**——当前天空视图走 sRGB 直接混色，没有线性缓冲，叠暗会与抗锯齿糊边。
* 结论：**永久不做**（除非用户解冻视觉并接受重建整个天空视图的合成管线；这不是「加一段代码」）。

### Q3 月面天平动（libration）：**不做（Q1 的像素层不做则 Q3 不做）**

* 需要什么前置：Q1 的纹理**已落到像素上** + 观测时刻的天平动参数（经度/纬度/物理天平动）。
* 前置是否可得：天平动参数可由现有星历算出（可得）；但 **Q1 的像素层因视觉冻结不做**，没有可动的底图，单独做 libration 无处可施。
* 结论：**Q1 的像素层不做，则 Q3 不做**。本层已把 `sub_lat/sub_lon` 做成入参，等 Q1 解冻后接真实天平动即可；在此之前默认 (0,0)，附 Q1「误差口径」已写明最大 ±7.9°/±6.7° 的偏移。

### Q4 光照与背景的线性合成：**不做**

* 需要什么前置：与 Q2 同一根因——线性色彩空间 + 抗锯齿覆盖度 + 全视图合成顺序重排。
* 前置是否可得：**不可得**（仓内无线性合成管线）。
* 结论：**永久不做**（除非接受 Q2 的重建；不得只改月亮、让天空仍走 sRGB）。

> **已做的部分（不属于本节）**：亮区面积随真实日月距角变化（`illum = 0.5(1-cos 距角)`）、
> 视直径随地月距离变化、月处相位角与渲染 `cos α = 2·illum-1` 一致——这些是几何/照度，
> 已由 `tests/test_moon_illumination_real_ephemeris.py` 锁住，本轮不改。
> Q1 的「数据/几何层已做」只能引用 `tests/test_moon_albedo.py` 的 16 条与上面的数字；
> **不得**写成「月相盘已按真实反照率绘制」——像素层没接。

## 附 P：真机证据链复核（2026-11-05，只核查未改实现）

> 口径：按「原始证据」（命令输出/日志/二进制采集件/截图）逐条判定。只有文档叙述、
> 没有留存采集件的，一律降级为「未验证（证据不足）」，不再保留「已验证」表述。
> 复核方式：对已入库采集件做离线复算（不接硬件），并对无硬件环做现场重跑。

| 结论 | 数字 | 证据类型 | 证据位置 | 可否复跑 | 判定 |
| --- | --- | --- | --- | --- | --- |
| NanoVNA RH770 半拉谐振（深坑） | 408MHz / -28dB | 文档自述（侦察细扫，未入 24 平均存档） | `experiments/nanovna_rh770/README.md:32,50,53` | 否：无原始单扫数据，且需 VNA+手持 | **未验证（证据不足）** |
| NanoVNA RH770 全展谐振 | ≈419.5MHz | 文档自述，无采集件 | `docs/learn/agent-onboarding-runbook.md:192`；`docs/learn/sdr-rtltcp-agent-path.md:49-54` | 否 | **与存档矛盾**：存档 400–455MHz 总体单调下降（|S11| 全局最小在 400.0MHz 端 = 0.1786，RL 14.96dB；455MHz 最差 RL 4.94dB），仅 418–419MHz 有 0.1dB 级浅平台（418.0MHz |S11|=0.3046、RL 10.32dB、VSWR≈1.86），未见 419.5MHz 谐振；1MHz 步长也无法分辨 419.5 |
| RH770 430 段回损（全展，24 平均存档） | 400MHz 14.96dB；418MHz 10.32dB；419MHz 10.32dB；435MHz 6.66dB；455MHz 4.94dB | 入库扫频 JSON | `experiments/nanovna_rh770/data/rh770.json`（seg1，400–500MHz，101 点/1MHz，前 56 点 400–455） | 是（自动化：`pytest experiments/tests/test_measured_archive_evidence.py::test_rh770_419_5mhz_resonance_is_untrusted`；容差由数据二阶差分 MAD 推出） | **有证据**（不支持 419.5MHz 谐振） |
| 馈线 TDR 单程时延 | 4.89ns（复算 4.885–4.886ns） | 入库 S11 相位斜率 + 分析脚本 | `experiments/nanovna_rh770/data/cable_open.json`；`experiments/nanovna_rh770/scripts/vna_cable_analyze.py` | 是（`python -m experiments.nanovna_rh770.scripts.vna_cable_analyze`；自动化 `…::test_cable_tau_electrical_and_physical_length`，τ=4.866ns→Le=1.459m→L=0.963–1.021m） | **有证据（时延本体）**；长度换算两口径矛盾，见下注 |
| 相位残差 | 0.033rad | 无脚本、无输出记录 | 仅见于论文/说明文档 | 部分：复核复算 max 0.037rad / std 0.0155rad（段1） | **未核实** |
| NanoVNA TCXO 回读 | 26000000Hz | 文档自述 + 回放夹具 | `docs/learn/nanovna/feature-parity.md:674,705`；`mbdsdr_ai/nanovna_dump.py:249`（夹具） | 否：无原始串口日志 | **未验证（证据不足）**（夹具不算真机证据） |
| 设备抓帧 | 4 帧 320×240、每帧 153600B | 二进制采集件 + PNG | `experiments/nanovna_rh770/data/vna_screen_{live,detail,wide,2m}.{rgb,png}` | 是（自动化：`…::test_capture_frames_size_content_and_bmp_derivation`；尺寸/非空白比例/BMP=54+W·H·3） | **有证据** |
| RGB565→BMP 字节数 | 230454B | 由帧尺寸推导（54+320×240×3） | `docs/learn/nanovna/feature-parity.md:707` | 是（可由 rgb 离线生成） | **有证据（推导值）** |
| RTL-SDR 435.25MHz Welch PSD 窄带载波数 | 9 个 | 文档自述，无 PSD 图/IQ/脚本输出 | `docs/learn/agent-onboarding-runbook.md:192`；`sdr-rtltcp-agent-path.md:49` | 否 | **未验证（无证据）** |
| 435.274MHz 窄带 FM 解调 RMS | 0.49（噪声底 0.09） | 同上 | 同上 | 否 | **未验证（无证据）** |
| MCP 链 `list_devices→connect→set_frequency→set_demod→get_status` | 435274000 / FM / 20dB | 文档转述，无请求响应原始日志 | `docs/learn/sdr-rtltcp-agent-path.md:36-46` | 部分：`pytest mbdsdr_ai/tests/test_sdr_rtltcp_registration.py` 实测 14 passed / 2 skipped（活体用例无 rtl_tcp 时诚实跳过） | **未验证（文档级）** |
| RTL-SDR 七环 R1–R5/R7（2026-11-03） | results.json 内各值 | results.json + wav + SigMF + PNG | `.tmp-tool-results/hw_acceptance/20261103_191805/`（未入库，现存） | 需硬件；当前 `device_count=0` | **有证据（当时）**；本机不可复跑（缺设备） |
| hw-acceptance R5/R6/R7（无硬件环） | 仰角误差 0.03–0.05°、太阳 0.005°、7 门判定全过 | 现场重跑输出 | 本次重跑 `.tmp-tool-results/hw_acceptance/20261105_235725/summary.json` | 是（已实跑 PASS 3/FAIL 0） | **有证据** |

> 长度换算注（可复算式）：`Γ_open` 相位 `φ(f) = −4πfL/v`，斜率 `s = dφ/df = −4πL/v`。
> 单程时延 `τ = |s|/(4π)`；空气等效电气长度 `Le = c·τ`；**物理长度 `L = Le·VF`**（乘以 VF）。
> 存档复算：`|s| = 0.0611 rad/MHz` → `τ = 4.86ns` → `Le = 1.459m`；VF=0.66–0.70 时
> `L = 0.963–1.021m`，与「1 米」标签相符。原 `README.md:38-39` 写成 `VF = Le/L = 1.46`
> （**除以**而非**乘以** L），再按 `L = Le/VF` 反推「实际 1.7–2.2m 或标签不准」，方向算反，
> 该结论**未核实**；正文已同步改成上式，两种表述不得同时对外引用。
>
> 本次重跑原始输出（R5/R6/R7）：PASS 3 / FAIL 0 / SKIPPED 0 / UNVERIFIED 0；
> 证据目录 `D:\mbdsdr\MBDSDR\.tmp-tool-results\hw_acceptance\20261105_235725\`。

### 附 P.2 全仓「已验证/实测通过/真机验证」字样扫描（2026-11-06）

> 命令：`grep -rn "已验证\|实测通过\|真机验证\|真机实测" docs experiments`
> 命中：`docs/` 96 行、`experiments/` 3 行。命中中绝大多数本身是否定式（「未验证」
> 「待真机验证」「不得写成已验证」）或软件/静态证据（测试、构建、源码引用），
> 不属于真机事实。**仅文字、无原始件的正称条目统一列在下表，正文不得再当事实引用。**

| 文件:行 | 原字样 | 原声明 | 判定 / 处置 |
| --- | --- | --- | --- |
| `docs/learn/capability-map.md:451-454` | 真机实测 | USB CDC 320×240 帧「约 0.5s 传完」 | **无原始件**（无时间戳/日志；153600B 帧本身有采集件，耗时无记录）。正文已加保留说明 |
| `docs/learn/model-tool-calling/01-sf-function-calling-protocol.md:290` | 完整闭环已验证 | OpenAI 兼容 tools 循环 | **无原始件**（无请求/响应日志留存）。按「未验证」引用，已加注 |
| `docs/learn/stellarium_wasm_probe.md:117,153` | 已验证（构建产物/复现步骤） | wasm 构建可跑通 | **无原始件**（产物/日志未入库）；可复跑，重跑才算证据，已加注 |
| `docs/learn/phase63/windows-core-refactor-check.md:6` | Linux 侧已验证 | clean configure + 133/133 ctest | **无原始件**（构建日志未入库）；可复跑，已加注 |
| `docs/doppler-compensation.md:293,328,352` | 真机已验证（UI 文案） | `verified=true` 时的按钮文案 | **不可达文案**（当前无 `verified=True` 后端，`docs/PRD.md:1008`）；不构成对外事实，无需改代码 |
| `docs/hw-acceptance.md:66`；`docs/real_hw_acceptance_20261103.md:68` | 已验证（数据面） | R4 导频/音频 RMS/频谱 | **有原始件（当时）**：`.tmp-tool-results/hw_acceptance/20261103_191805/`；人耳听感仍**无原始件**，原文已标「需人工放行」 |
| `experiments/nanovna_rh770/README.md:37`；`experiments/nanovna_rh770/scripts/vna_screenshot.py:10` | 真机验证 | `capture_screen()` 代码路径 | **有原始件**：`data/vna_screen_*.rgb/.png` |

> 其余「已验证」均为测试/静态引用（如 `test_acars_consistency.py`、`network-layer.md` 46 用例、
> `redsea_real.md` 1024 双射、`protocol_analysis.md` 往返测试、`audit_r2` 源码事实），
> 属可复跑的软件证据，不列入真机证据链。

## 附 R：接入层健壮性（2026-11-06，接入层线追加）

> 编号说明：委托方原拟 L46/L47，但这两号已被附 J/附 K（天空线）占用（`L46` 见 494 行、
> `L47` 见 502 行），按「全表唯一」规则改用 L60 之后的两个空闲号 L61/L62；
> 落位改到文末新节，避免插进附 I（中断/强杀线）造成归属混淆。

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L61 | **真机 USB 拔插**（物理拔线 → 界面断开 → 重插恢复，含六状态文案逐帧核对） | 接入层健壮性线：`tests/test_s8_backend_loss.py`、`tests/test_reconnection.py`（假后端）、`scripts/hw_acceptance/manual_usb_cycle.py`；本机探测（`Get-PnpDevice` / `usbipd` / `pnputil`，2026-11-06） | **E4-with-procedure / `synthetic-only`** —— 硬件**在位**（`USB\VID_0BDA&PID_2832\77771111153705700`，RTL2832U，Status OK），但程序化拔插三路全不通：① `usbipd` 未安装且服务不存在，`winget` 源更新失败（装不上）；② 无 VirtualBox/VMware/Parallels，`HypervisorPresent=True` 但 `vmms` 不存在（没有可挂 USB 的 VM）；③ 非管理员，PnP 禁用被拒——`Disable-PnpDevice` → `常规故障`、`pnputil /disable-device` → `Access is denied.`，设备状态仍 `OK`（无副作用）。**结论：本机无法做程序化拔插，L61 只能到 E4-with-procedure**；`manual_usb_cycle.py --mode usb` 实跑 `SKIPPED(no_operator)`，结果落 `.tmp-tool-results/hw_acceptance/hotplug_usb/result.json` | 升 E2 需：① **管理员权限** + 任选一条注入通道（`usbipd-win` 的 `attach/detach`，或管理员下 `Disable-PnpDevice/Enable-PnpDevice`；Zadig 重绑不做）；② 独占 RTL-SDR（关掉 SDR++/SDR#/rtl_tcp 占用）；③ 注入脚本按时间戳 detach/attach，`manual_usb_cycle.py` 只计时判定；④ 期望值先用 loopback 上界（拔线 stale ≤5.10 s、硬判 ≤10.05 s、重插首帧 ≤1.0 s），真机须重取并落 `result.json`。升 E3 须保留 `result.json` + 时点 + 截图。注入原型未写：三路均不通，写了也无法实跑 |
| L62 | **真机设备身份校验**（`device_id`/`serial_number`，重连到陌生设备须拒绝下发设置） | `mbdsdr_ai/reconnection.py::_identity_mismatch`、`tests/test_reconnection.py` 三条用例（含半侧可读） | **E4 / `synthetic-only`**，且 **FC0012 无 EEPROM、大概率读不到 SN，真机上这条校验只能落到「不判定」** | 升 E2 需两台带 EEPROM 的 RTL（R820T/R820T2）依次接入同一路径，期望第二台接入时 `gave_up=True` 且 `set_frequency` 调用 0 次；缺 SN 时 `last_error=""` |

> **2026-11-06 修后终局复跑（HEAD `fc1f8076`，接入层四矩阵）**：
> `python tests/network_hotplug_regression.py` → `usb-unplug SKIP(MBDSDR_NO_HW=1)`，
> `port-switch` / `backend-crash` / `half-open` 三条 **PASS**（耗时 0.120s / 0.112s / 20.088s）；
> 同轮 `python -m pytest tests/test_backend_reconnect_stress.py -q` → 2 passed，
> 10 轮句柄 `+0`（基线改在首次建链后采样）。真机拔线仍**只能人工**按 L61 复跑条件执行，
> 终局表见 `docs/network-layer.md` §9。

## 附 S：真机采集链吞吐与丢样（2026-11-06，验收线追加）

> 与 §6.2 导频测法无关：那条已经定了「折叠假峰 + 段数不足」，本附录记的是另一层——
> **采集链供给能力**。本轮已把它摊开查清：**不是 USB 带宽不足**（异步读 2.370–2.398 MS/s、
> 丢样 0），主体是「MPX 转换占住读循环」（每 6 s 0.63–0.92 s，占 10.5–15.3%），
> 再加同步块读的传输间死区 1.3–3%。已用独立读线程 + 有界队列修复到 1.7–3.5%。
> 产品主路径另测（`capture_throughput.py --modes product`，开产品类 `RTLSDRBackend`）：
> 6 s 丢 **0.0–1.7%**（ring 供给 2.355–2.403 MS/s），audio/fft 订阅者 dropped **0.0 s**
> ——产品本来就是 ring 生产者 + 独立 worker，本次修复属验收仪器，不是产品性能证据
> （见 `docs/hw-acceptance.md` §6.2.2）。该探针是**非门限可选证据项**（不计入七环
> PASS/FAIL，判据见 §6.2.4）。`ring.dropped_total()` 的记账口径同轮改为
> 「Σ 各订阅者 `dropped`」，不再跟单消费者 `_count` 记账；旧口径会把订阅者读走的
> 整段误报成丢弃（假数字实例见 §6.2.2 判据 4）。

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L63 | **采集链吞吐/丢样：已归因并修复（12.6–16.3% → 1.7–3.5%）；本机同步块读边界 2.27–2.36 MS/s** | 归因仪器 `scripts/hw_acceptance/capture_throughput.py`：同台 93.305 MHz / 2.4 MS/s / 请求 6 s，块 65536/262144/1048576 各 3 次——sync+conv（旧 ring3）丢 **14.9–15.3 / 16.3–14.4 / 12.6 %**（三种块大小同阶，因为每 6 s 转换总量恒为 0.63–0.92 s）；sync_only（只读）丢 **1.2–1.7 %**、吞吐 **2.317–2.361 MS/s**；async（librtlsdr 异步）丢 **0.0 %**、吞吐 **2.370–2.398 MS/s**；逐块读耗时中位 27.7 / 112.9 / 451 ms，262144 的 112.9 ms = 109.2 ms 信号 + 3.7 ms 固定开销。修复前 ring3 5 次：captured **5.243/5.134/5.134/5.134/5.024 s**、丢 **12.6–16.3 %**（均值 14.4）。修复后 4 次有效：captured **5.898/5.789/5.898/5.789 s**、丢 **1.7/3.5/1.7/3.5 %**、吞吐 **2.272–2.285**、段数 **17–18**。产品主路径（`--modes product`，开产品类 `RTLSDRBackend`；3 个独立进程各 1 次 + 同进程连跑 5 次）：ring 供给 **5.888–6.001 s（2.355–2.403 MS/s）**、解调消费 **5.898–6.007 s**、丢 **0.0/0.0/1.7 %**（连跑批 0.0–0.4%）、audio 与 fft 订阅者 dropped **0.0 s**、CPU **2.61–3.25 s**、RSS 峰值 **126.5–127.4 MB**（独立进程）、ring 积压 max **≤6.8 ms**。`_pilot_from_ctrl` 记录 `pilot_requested_s / pilot_captured_s / pilot_wall_s / pilot_mpx_points / pilot_throughput_msps / pilot_drop_pct / pilot_reader_error`，判定文案打印实际采集时长 | **已量化、已修复（真机、可重复）**。修法：独立读线程 + 有界队列（6×262144 complex64 ≈ 12 MB，满则读线程阻塞，内存不随时间堆积；窗口仍是 6 s 墙钟，不引入额外延迟），窗口前预热 0.7 s（scipy 首次滤波设计），不把一次性成本算成丢样。**残留边界**：同步块读 2.27–2.36 MS/s < 请求 2.4（异步多缓冲可达 2.37–2.40，代价与决策见 `docs/hw-acceptance.md` §6.2.3：默认不做，满足条件再做），所以 6 s 墙钟最多拿约 5.9 s；再加 1 块量化（1.8%），3.5% 是上界。**对段数的直接影响**：修复前 15 段、修复后 17–18 段，dB 估计方差随之下降（93.305 MHz：5 段 10.4 dB、14 段 15.2 dB、22–26 段 16.7–20.1 dB），10 dB 门限未动。丢样不改变导频频率（每块各自鉴频，修复前后 18999.2–19002.1 Hz，极差 <3 Hz） | `python scripts\hw_acceptance\capture_throughput.py --seconds 6 --blocks 65536,262144,1048576 --modes sync,sync_only,thread,async --mode-runs sync=3,sync_only=1,thread=3,async=1`；`python scripts\hw_acceptance\capture_throughput.py --seconds 6 --blocks 16384 --modes product --mode-runs product=3`（产品主路径）；`python scripts\hw_acceptance\ring3_demod_audio.py --freq 93.305e6`，看 `pilot_captured_s/pilot_drop_pct/pilot_welch_segments`；契约测试 `test_pilot_capture_accounting_is_measured_not_faked`（假控制器只给 6 块）锁住「captured_s/drop 必须由真实样本数算出」，写成等于请求值即红；证据：`26fc39fc` — `scripts/hw_acceptance/capture_throughput.py:9` — `有界队列` |

> **〔推断〕口径修正（口算作废）**：上一轮用「15 × 65536 = 4.92 s」当实际采集时长，推出「约 18% 丢样」——
> 4.92 s 只是 **Welch 用掉的整段部分**，不含末尾不足一段的余量。真实 `pilot_mpx_points=1,026,762`
> → 5.13 s → 丢样 **14.4%**。以后这类数字只从 `result.json` 取，不再口算。依据：同轮 `result.json` 的 `pilot_mpx_points` 与 `pilot_captured_s` 实测值（口径修正非代码提交，故标推断）。

## 附 T：同型号多台无法区分（bus/port 别名数据源，2026-11-12，接入层线追加）

**一句话结论：同型号多台设备同时插着时，只能报「无法唯一确定设备」并拒绝，无法分辨是哪一台。**

背景是跨进程互斥（桌面端 / AI 抢同一根 RTL-SDR）。设备被占用时，竞争者枚举
读不到 serial（libusb 打不开），只能算出 `rtlsdr|index:0`；因此占用登记会带
别名（序号 / bus:port / 标签），任一命中即视为同一台。其中 bus/port 是唯一
「不需要 open 也读得到、且跟着物理插口走」的依据。

数据源查证（2026-11-12）：

| 途径 | 结论 |
| --- | --- |
| `requirements.txt` / `desktop/requirements.txt` | 无 `pyusb` / `libusb1` / `usb1` |
| 运行期 `importlib.util.find_spec` | `usb` / `pyusb` / `libusb1` / `usb1` 全部取不到 |
| librtlsdr C API | 不导出 bus/port（只有 count / usb_strings / open / tuner / close） |

**决策：不为这一个场景新增运行期依赖。** 引入 pyusb 只为「两根同型号同时插着
且其中一根被占用」这一种情况，代价（打包体积、许可证与驱动兼容面）大于收益。

因此：原生 RTL 目前只有 `index` / `label` 别名，没有 bus/port。当同一组别名
命中多条登记时，`mbdsdr_ai/sdr_backend.py` 返回 `AmbiguousOwners`（不是占用
记录，误当 holder 用会当场 AttributeError），`claim` 拒绝，用户可见文案给出
三条出路：断开其中一台、只想用一根时先拔掉另一根再刷新、或改用带独立地址的
设备（rtl_tcp / SpyServer）。

复跑条件：`pytest tests/test_device_owner_lock.py -q`（`test_ambiguous_alias_refuses_instead_of_guessing`
钉住「拒绝而不猜」+「文案给出路」）；若将来 pyusb 进入依赖，再用 libusb 设备
列表按 serial 反查 bus/port 补进 `device_identity_aliases`，届时本附录删除。


## 附 U：未验证能力清单（「代码已接、真机未验」落账，2026-11-12，接入层线）

**纪律（自本附录起）：代码注释、提交说明或汇报里写「代码已接、真机未验」，必须同时在
本附录加一行**——写清①哪条路径②验了什么③没验什么④怎么验。缺这一行，那句话不算数。
本附录只记「有代码、没真机」的部分；判据本身（先登记再 open）已用假后端验过，不在此列。

**背景**：跨进程设备占用判据已集中到 `mbdsdr_ai/sdr_backend.py:SDRBackend.connect()`
（先 `_claim_hardware()` 再 `_open_hardware()`，失败在 finally 归还，`disconnect()` 归还）。
六个硬件后端都在「真 open 之前」登记；`unverified` 的是**真机行为**，不是判据本身。

### U.0 通用复现骨架（U.1–U.6 只换「构造」与「通过判据」）

```powershell
# 终端 A：占住设备（保持 600 s；看到 KEY/CLAIM True 后用 Ctrl+C 结束）
python -c "import os,time;from mbdsdr_ai import sdr_backend as sb;from mbdsdr_ai.sdr_backend import HackRFBackend as K;be=K(device_index=0);key=be.hardware_owner_identity()[0];print('HOLDER',os.getpid(),'KEY',key);print('CLAIM',sb.claim_active_owner('desktop',key));time.sleep(600)"

# 终端 B：同一构造再 connect，必须拦在 open 之前
python -c "from mbdsdr_ai.sdr_backend import HackRFBackend as K;be=K(device_index=0);print('CONNECT',be.connect());print('ERR',be.status.error)"

# 终端 B（A 结束后）：应能真开并收流
python -c "from mbdsdr_ai.sdr_backend import HackRFBackend as K;be=K(device_index=0);assert be.connect();be.set_frequency(100e6);be.set_sample_rate(2e6);x=be.read_samples(65536);print('SAMPLES',0 if x is None else len(x));be.disconnect()"
```

**A 仍在跑时 B 的通过判据（六条通用）**：`CONNECT False`；`ERR` 含
「设备当前由桌面端持有（pid <A 的 HOLDER>，进程仍在运行）」；`be.last_claim_conflict`
非空；**期间设备没有任何 open 迹象**（无收流、系统 USB 无新 handle、A 的流不中断）。
若出现的是驱动自己的英文错（`LIBUSB_ERROR` / `no devices found` / `Device busy`）或
「检查 USB 棒」这类改写，即为**不通过**。

### U.1 HackRF（`sdr_backend.HackRFBackend._open_hardware`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/sdr_backend.py:HackRFBackend._open_hardware()`（内层 `mbdsdr_ai/hackrf_params.HackRFBackend` 的 ctypes/libhackrf） |
| 验了什么（假后端） | 占用命中时 `_open_hardware` 不被调用、`hackrf_params.HackRFBackend` 未被构造（libhackrf 未加载）；冲突文案分类为 None 且原文透传（`tests/test_owner_conflict_before_open.py::test_hackrf_refuses_before_libhackrf`）；反证：摘掉判据该用例立刻真进入 open |
| 没验什么 | 真机打开/收流；真机「A 已开流时 B 被拒且 A 不断流」；拔插后身份键从 `hackrf|index:0` 升到 `hackrf|serial:...` 的切换 |
| 怎么验 | 插 HackRF One（USB 2.0）。A 端用 U.0 骨架；B 端同骨架。通过判据见 U.0。A 结束后 B 应 `CONNECT True`、`SAMPLES ≥ 65536`；再 `python -c "from mbdsdr_ai import sdr_backend as sb;print(sb.get_active_owner('hackrf|index:0'))"` 应为 `None`。若 `sdr_list_devices` 显示带序列号，键以实际输出为准重复一遍 |

### U.2 USRP（`sdr_backend.USRPBackend._open_hardware`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/sdr_backend.py:USRPBackend._open_hardware()`（`uhd.usrp.MultiUSRP`） |
| 验了什么（假后端） | 占用命中时不构造 `uhd.MultiUSRP`（`sys.modules["uhd"]` 注入记录器）；文案不被二次分类（`test_usrp_refuses_before_uhd`）；反证同上 |
| 没验什么 | 真机（B210/N310 等）打开、收流、双进程互斥；`usrp|label:{args}` 在真实 args 串下的匹配 |
| 怎么验 | 插 USRP（USB3 或 1GbE），先 `uhd_find_devices` 必须列出。A 端把 U.0 的构造换成 `from mbdsdr_ai.sdr_backend import USRPBackend as K;be=K()`；B 端同。通过判据：B 的 `ERR` 是「设备当前由桌面端持有（pid N）」，**不是** UHD 的 `no devices found` / `Device busy`——UHD 自己也会拦，但只有这条判据能在开设备前给出中文结论。A 结束后 B 收流 `SAMPLES ≥ 65536` |

### U.3 SoapySDR（`sdr_backend.SoapySDRBackend._open_hardware`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/sdr_backend.py:SoapySDRBackend._open_hardware()`（`SoapySDR.Device`；具体驱动 rtlsdr/hackrf/airspy 等由 `device_args` 决定） |
| 验了什么（假后端） | 占用命中时不构造 `SoapySDR.Device`（`test_soapy_refuses_before_device_open`）；身份键规则 `{driver}|serial:...`（有序列号，精确匹配）> `{driver}|label:{name}`（无序列号，别名匹配） |
| 没验什么 | 任一真实 Soapy 驱动的打开/收流；无序列号时 label 匹配在真机的唯一性；双进程互斥 |
| 怎么验 | 先 `SoapySDRUtil --info`、`SoapySDRUtil --probe=driver=hackrf` 能列出设备。A/B 端构造 `SoapySDRBackend(device_args={"driver":"hackrf"}, device_info={"label":"..."})`（`label` 填 `SoapySDRUtil` 打印的名字）。通过判据见 U.0；A 结束后收流 `SAMPLES ≥ 65536`。**若两进程都没有序列号**，键会退到 label——必须在结论里写明「此设备无序列号，只能按名字匹配」 |

### U.4 PlutoSDR（`sdr_backend.PlutoSDRBackend._open_hardware`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/sdr_backend.py:PlutoSDRBackend._open_hardware()`（优先 `iio.Context`，回退 `SoapySDR.Device(driver="plutosdr")`） |
| 验了什么（假后端） | 占用命中时不进入 `iio.Context`（`test_plutosdr_refuses_before_iio_open`，走 `build_backend_for_device` 顺带验工厂填的 `uri:usb:...` 键与直接构造一致）；`ip:`/`host:` 网络 URI 的 `hardware_owner_identity()` 为 None、不被本机登记拦（`test_plutosdr_network_uri_does_not_claim`） |
| 没验什么 | 真机 USB 打开/收流；真机双进程互斥；网络 URI 下**两台机器**同时连（本机登记表管不到别的机器，这是一条已知边界，不是待修 bug） |
| 怎么验 | 插 ADALM-PLUTO，`iio_info -s` 能列出（USB 会打印 `usb:x.y.z`）。A 端构造 `PlutoSDRBackend()`（`uri=None` 会自动枚举）；B 端同。通过判据见 U.0，且冲突键应为 `uri:usb:...`。A 结束后 B 应 `CONNECT True`、`SAMPLES ≥ 65536`。网络机：`PlutoSDRBackend("ip:192.168.2.1")` 的 `hardware_owner_identity()` 必须返回 None（不登记），并记录两台机器同连时实际能否同时收流到数据 |

### U.5 bladeRF（`bladerf_params.BladeRFBackend.connect`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/bladerf_params.py:BladeRFBackend.connect()`（ctypes/libbladeRF；不是 `SDRBackend` 子类，显式调用 `sdr_backend.acquire_hardware_owner`） |
| 验了什么（假后端） | 占用命中时 `_load_lib` 不被调用（libbladeRF 未加载），`last_claim_conflict`/`get_status().error` 原样（`test_bladerf_refuses_before_lib_load`）；开成功后占用保留到 `disconnect()` 才归还（`test_bladerf_claim_held_until_disconnect`）；反证：摘掉判据立刻 `仍加载了 libbladeRF` |
| 没验什么 | 真机 bladeRF 1.0/2.0 打开、收流、双进程互斥；`device_identifier` 非空时的打开串 |
| 怎么验 | 插 bladeRF（USB3），`bladeRF-cli -p`（probe）能列出。A 端 `from mbdsdr_ai.bladerf_params import BladeRFBackend as K;be=K()`（键 `bladerf|label:auto`）；B 端同；A 结束后 `be.connect()` 为 True，`be.start_rx()` 后 `read_samples(65536)` 非空，`be.disconnect()` 后 `get_active_owner("bladerf|label:auto")` 为 None。另在 B 拒绝期间用 `bladeRF-cli -p` 确认设备未被 B 打开 |

### U.6 LimeSDR（`limesuite_params.LimeSDRBackend.connect`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/limesuite_params.py:LimeSDRBackend.connect()`（ctypes/libLimeSuite；同样不是 `SDRBackend` 子类） |
| 验了什么（假后端） | 占用命中时 `_load_lib` 不被调用（libLimeSuite 未加载）、文案原样（`test_limesdr_refuses_before_lib_load`）；反证：摘掉判据立刻 `仍加载了 libLimeSuite` |
| 没验什么 | 真机 LimeSDR-USB/Mini 打开、收流、双进程互斥；`limesdr|index:N` 在拔插后序号变化的后果（多台同型号时会退化成「按序号区分」） |
| 怎么验 | 插 LimeSDR，`LimeUtil --find` 能列出。A 端 `from mbdsdr_ai.limesuite_params import LimeSDRBackend as K;be=K(device_index=0)`；B 端同（键 `limesdr|index:0`）。A 结束后 `connect()` True、`start_rx()` 后 `read_samples(65536)` 非空、`disconnect()` 后 `get_active_owner("limesdr|index:0")` 为 None |

### U.7 待立项：`hal.SoapySDRBackend` 与 RX 共用设备时的占用引用计数

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/hal.py:SoapySDRBackend.connect()`（继承 `SDRBackendBase`；TX/HAL 通用层，当前无生产接线，`grep` 不到 `hal.SoapySDRBackend` 的 import） |
| 验了什么 | 只做了代码审计：它与 `sdr_backend.SoapySDRBackend` 可能打开**同一台物理设备**（同进程 TX/RX）。因此**故意没有**直接套用登记：同 pid 的第二次 claim 会覆盖第一条记录，先 disconnect 的一方会把另一方的占用提前释放 —— 那会把「互斥」变成「看起来有」 |
| 没验什么 | 同进程 TX/RX 共用设备时的占用生命周期；跨进程 TX 持有 vs RX 连接 |
| 怎么验（先实现再验） | ①实现引用计数（key → 本进程 hold 计数，计数归零才 release）；②假后端测试：同进程两个实例先后 connect 同一 key，第一个 disconnect 后 `get_active_owner(key)` 仍非 None，第二个 disconnect 后才为 None；③跨进程：TX 侧持有期间，另一进程 RX `connect()` 必须 False 且文案表明是占用；④真机：一台 Pluto/HackRF 同时走 RX 与 HAL TX 通道，两端各自收/发不互相踢掉。未实现前，见到「TX 能开、RX 也能开」不算 bug 结论，只是未覆盖 |

### U.8 解码器长尾 MCP 工具（`mcp_server._lt_*` 共 7 个 handler）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/core/mcp_server.py:_lt_dab_fic()`、`mbdsdr_ai/core/mcp_server.py:_lt_nrsc5_parse()`、`mbdsdr_ai/core/mcp_server.py:_lt_rtl433_list()`、`mbdsdr_ai/core/mcp_server.py:_lt_rtl433_decode()`、`mbdsdr_ai/core/mcp_server.py:_lt_gk2a_headers()`、`mbdsdr_ai/core/mcp_server.py:_lt_fst4_encode()`、`mbdsdr_ai/core/mcp_server.py:_lt_bladerf_params()`；登记在 `_build_tool_table()`「解码器长尾」段，工具名为 `decoder_dab_fic_decode` / `decoder_nrsc5_frame_parse` / `decoder_rtl433_list` / `decoder_rtl433_decode` / `decoder_gk2a_parse_headers` / `decoder_fst4_encode_text` / `device_bladerf_params_query` |
| 验了什么（合成钉扎） | `docs/learn/phase63/python-decoder-longtail.md` §2 记「合成钉扎可过」；§6 记 7 个长尾工具在表内且归属扩展域「解码器长尾」、该扩展域独立于冻结 8 域、默认/domain/detailed 三分支不丢工具、坏 hex/空输入/未知 device_type 返回诚实错误，`python3 -m pytest mbdsdr_ai/tests/ -q` 335 → 342 passed。handler 末尾仍固定回 `real_hardware_verified: false`（`mcp_server.py` 各 `_lt_*` 的 return），未因合成用例通过而改写 |
| 没验什么 | §5 PENDING 原文逐项：DAB 需真实 DAB 信号 + 已分帧 ETI；NRSC-5 需真实 HD Radio 信号；rtl433 需真实 433.92MHz 设备报文（`decoder_rtl433_list` 只返回协议元数据，不碰硬件）；GK-2A 需真实 LRIT 下行；FST4 需真机收发并待 WSJT-X 互操作；bladeRF 参数表未与真机 libbladeRF 读数逐项比对（设备连接由 `BladeRFBackend` 另判，见 U.5）。以上全部未在真机上跑过 |
| 怎么验 | 通用调用（已实测可调用）：`echo '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"<工具名>","arguments":{...}}}' \| python -m mbdsdr_ai.core.mcp_server`。①DAB：RTL-SDR 调本地 DAB 复用（如 12B/225.648MHz），`rtl_tcp -f 225648000 -s 2048000` 录 IQ 后按 EN 300 401 取 FIC 字节 hex → `decoder_dab_fic_decode`；通过=`ensemble.label`/`services` 与同频商用 DAB 收音机显示的台名/服务列表一致且无 `error`；不通过=返回 `bad_hex`、服务列表为空或台名不符。②NRSC-5：RTL-SDR 调本地 HD Radio 台，取一帧 L3/HDLC 字节 hex → `decoder_nrsc5_frame_parse`；通过=PSD 节目文字与收音机显示一致；不通过=空 PSD 或字段不符。③rtl433：真实 433.92MHz 传感器（如 Oregon 天气站）在场，`rtl_433 -f 433920000 -F json` 能收到同一设备；把该报文原始字节 hex 与 `decoder_rtl433_list` 给出的 device_type 传给 `decoder_rtl433_decode`；通过=设备 id/温度/湿度与传感器本体显示或 `rtl_433` 输出一致；不通过=`message_not_matched` 或数值不一致。④GK-2A：SDR 在 1692.14MHz 收 GK-2A LRIT 下行，取文件头缓冲 hex → `decoder_gk2a_parse_headers`；通过=输出的列数/行数/位深/分段数与随后落盘的 LRIT 图像实际尺寸一致且图像能按该尺寸打开；不通过=尺寸与落盘文件不符或字段异常。⑤FST4：用本工具生成 160 tones，按 FST4 时序在 15s 时隙内由 HF 电台（或声卡回环）发出，另一台接收机用 WSJT-X 解码；通过=WSJT-X 解出原文（如 `CQ BI1AAA OM74`）且无 CRC 错误；不通过=无解码或文本不一致。⑥bladeRF：接 bladeRF 2.0 micro（或 1.0），用 `bladeRF-cli -e "info"` 及 libbladeRF 的 `bladerf_get_frequency_range`/`bladerf_get_sample_rate_range` 读数与 `device_bladerf_params_query` 返回值逐项比对；通过=各 min/max 一致；不通过=任一量程不符。每项必须把「设备型号 + 命令 + 实际输出」贴回本条目才算验过，只跑合成用例不算 |

### U.9 运行期热插拔监听（`mbdsdr_ai/usb_hotplug.py`；接线 `desktop/device_panel.py`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | 判定核心 `mbdsdr_ai/usb_hotplug.py:HotplugMonitor.observe()`（身份 `resolve_hotplug_identities()` / `hotplug_grade()`，在位探针 `WindowsSetupApiProbe.probe()` 与 `LinuxSysfsProbe.probe()`→`scan_sysfs_usb()`）；接线 `desktop/device_panel.py:_hotplug_monitor()`、`_on_hotplug_devices()`、`set_connected()`（预登记 `expect()`）；旧 `mbdsdr_ai/usb_watchdog.py` 不在此列，也不再被面板使用 |
| 验了什么（假探针 + 临时目录，全部离线） | ①身份：有序列号→`driver\|serial:<serial>`（换口/换插拔顺序不变）；`uri:usb:1.2.5` 判为**端口级**且文案写明「换口会被当成另一台」；无序列号→`index`/`label` 判为 provisional，只出 `ambiguous`、永不判拔出。②单台拔出只影响单台：两台同型号（序列号 A/B）拔 A，事件只有 A 的 `unplugged(verified=True)`，B 连续多拍零事件；面板层同一场景下已连接 B 时拔 A，`_connected` 与 `_current_dev_key` 均不变、`device_unplugged` 不发射。③反证：把身份临时退回枚举序号后，上面两条当场变红——监听侧把拔出结论记成 `disappeared_unverified`（真正的 A 没被识别），面板侧直接把**正在用的 B** 断开（`_connected` 变 False），即被删 watchdog 的病根复现。④unplug vs 在位打不开：探针报该序列号仍在→`present_unopenable` 且不断开；权限不足/探针异常→`disappeared_unverified` 且连续多拍也不判拔出。⑤失败归因：`classify_poll_error` 把 `OSError`/`PermissionError`/`ImportError` 分到 `poll_failed`/`permission`/`unsupported` 三种文案；平台无探针时启动即发 `probe_problem(unsupported)`（文案含「本平台没有 USB 物理在位探针…只能按枚举判断」），随后按枚举连续 2 拍消失判 `unplugged(verified=False)`；枚举失败只报 `poll_problem` 并保留上一次快照，不产生任何拔出事件。⑥Windows SetupAPI 探针在本机（**未插 SDR**）跑通 ctypes 调用并返回可归因结果；Linux sysfs 解析用临时目录离线验证（含跳过根 hub/接口目录、无 `serial` 文件、权限/路径缺失）。⑦模块源码不含 `reconnection`/`reconnect`，不产出连接动作。`pytest tests/test_usb_hotplug.py tests/test_device_panel_unplug_identity.py -q` = 32 passed |
| 没验什么 | 真实 SDR 在运行中被拔/插（本机当前没插设备）；SetupAPI 的 InstanceId 末段与各驱动上报序列号是否逐一相同（RTL/HackRF 等若未实现 iSerialNumber，探针会答「不在」，会不会误判拔出**未验**）；Linux 真实 sysfs 拓扑与 libiio `usb:x.y.z` 的对应关系；两台真实同型号设备拔一台时下变频/音频数据流是否真不中断（只验到面板状态与事件层）；真实「设备在位但被别的进程占用」时枚举形态与探针结论是否一致；权限不足在真实 Windows/Linux 上如何触发（只用假探针验过归因） |
| 怎么验 | ①探针预检（不启动主程序）：插上两台后跑 `python -c "from mbdsdr_ai.usb_hotplug import WindowsSetupApiProbe as P;p=P().probe();print(p.status,sorted(p.serials))"`，通过=`ok` 且两台的序列号都出现（与 `rtlsdr_test`/`hackrf_info`/`bladeRF-cli -e info` 打印的序列号逐字相同）；若某台序列号不出现，说明它没暴露 iSerialNumber，本条对该设备按 `usb_path`/provisional 路径复核，不得直接判「已拔出」。②两台同类设备（两台 RTL-SDR 先用 `rtl_eeprom -s <8位不同序列号>` 写入并各自 `rtlsdr_test` 确认），主程序连接**第二台**，然后物理拔掉第一台：通过=`status_label` 仍为「已连接: <第二台>」、运行日志无 `device_unplugged`、第二台瀑布/音频继续 ≥30s、探针预检不再列出第一台序列号；不通过=正在用的第二台冻结、状态变「设备已拔出」或事件键是第二台。③拔掉正在用的第二台：通过=≤1 个轮询周期（2s + 本次枚举耗时）内状态为「设备已拔出」且只触发一次 `device_unplugged`，再插回只提示「发现新设备」、不自动连接（`tests/test_desktop_hotplug_autorecovery.py` 的 xfail 语义）。④在位打不开：另一进程先 `python -c "from mbdsdr_ai.sdr_backend import RTLSDRBackend as K;b=K(device_index=0);print(b.connect());import time;time.sleep(60)"` 占住设备，再刷新面板：通过=状态**不是**「设备已拔出」，探针预检仍列出该序列号，工具提示为「设备仍在，但枚举里读不到它」；不通过=给出拔出/权限结论。⑤失败归因（不依赖设备）：`python -m pytest tests/test_usb_hotplug.py -q -k "poll_failure or probe"` 覆盖三种文案；平台不支持一项在 macOS 上启动主程序，通过=状态行出现「本平台没有 USB 物理在位探针 · 拔插只能按枚举判断」，不通过=状态行没有任何与探针相关的字。⑥真机拔插通过后，把设备型号 + 上述命令实际输出 + 监听日志贴回本行；只跑假探针用例不算真机已验 |

### U.10 设备身份统一入口（`mbdsdr_ai/device_identity.py`；代码已接、真机未验）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | 唯一入口 `mbdsdr_ai/device_identity.py:describe()` / `describe_all()`（稳定键仍委托 `mbdsdr_ai/sdr_backend.py:device_identity_key` / `resolve_device_identities`，不复制规则）；消费方 `mbdsdr_ai/usb_hotplug.py:resolve_hotplug_identities()` / `HotplugMonitor._port_change_events()`、`desktop/connect_request_store.py:_identity_of()` / `resolve()`、`mbdsdr_ai/device_manager.py:DeviceInfo.device_key`（拼写定义 `device_identity.manager_key`）；反证用例 `tests/test_device_identity_unified.py` |
| 验了什么（合成枚举项，全部离线） | ①四套系统的稳定键逐字相同：`describe_all()` 与 `resolve_device_identities()` 的 `(key, quality)` 一致，`DeviceManager.device_key` 的拼写只在一处定义（`manager_key`）。②分歧点如实分开：`uri:usb:1.2.5` 的 `quality=stable`（占用可用作互斥键）而 `grade=usb_path`（热插拔按端口），两者同时给出，不再各算一套。③端口身份：`uri:usb:1.2.5` 与 `bus=1,port=2.5` 都给出 `port_key=1-2.5`；原生 RTL 枚举不给端口时 `port_key=""`（不猜）。④反证「同一台设备换 USB 口」三问：占用侧另一个活进程持有旧口上的同一台，换口后 `_claim_hardware()` 仍返回 False（拒绝双开），而按端口键 claim 会被放行（说明按端口算身份必然双开）；热插拔侧只出一条 `unplugged(port_changed=True, verified=True)`，文案含 `1-2.5 → 1-2.6` 与「仍是同一台设备」、不嵌内部键，不出 `plugged`；面板侧断开旧链路并把该文案写进状态行，参数仍挂在同一序列号键下（`request_for(key).sample_rate_hz` 不变）。⑤单台换口不影响邻居：A 换口时 B 零事件。⑥端口未知时序号/显示名变化不产生任何事件（不假装检测到换口）。⑦反证跑红：把 `resolve_hotplug_identities` 临时退回枚举序号，换口/邻机两条用例变红；去掉 `_port_change_events` 的端口比较，反证用例与面板用例变红（状态下停在「已连接」、旧口死链路无人断开）。本线 `pytest tests/test_device_identity_unified.py -q` = 7 passed；连同 `test_usb_hotplug` / `test_connect_request_store` / `test_device_manager` = 64 passed（另有 2 条 `test_device_panel_unplug_identity` 红在该文件被他人改动的基线里同样红，与本路径无关，见 git stash A/B）⑧制度机检（离线）落在 `tests/test_device_identity_guard.py`：身份拼写只许 `device_identity.py` / `sdr_backend.py` 两处实现（AST 扫 `mbdsdr_ai/` + `desktop/` 生产代码，现状 2 处未迁移按**计数**白名单登记、只报不改），`unplugged` 构造侧不得用 provisional 且必须显式声明 grade，行为侧多拍事件流断言 provisional 永不判拔出；两条反证均实测变红（临时在 `device_manager.py` 手拼 `f"{driver}|serial:{...}"` → 点名该行；把 provisional 分支改成发 `unplugged` → 两条行为用例红） |
| 没验什么 | 真实设备换口：原生 RTL 枚举不导出 bus/port，`port_key` 为空，换口检测对 RTL **当前不生效**；Pluto 枚举 `_make_entry` 固定 `serial=""`，只有 `uri:usb:`，换口会被当成另一台（走拔出/插入而非 `port_changed`）——两条都要等枚举补上「序列号 + 端口」才能真验。Windows SetupAPI 报的口路径与 `uri:usb:x.y.z` 的对应关系；真实拔线时下变频/音频数据流是否确实中断；两个真实进程 + 带序列号设备换口的双开对抗（只用活子进程登记模拟）；`DeviceManager.device_key` 除测试外的真实消费方；macOS 平台。**以上均为「代码已接、真机未验」** |
| 怎么验 | ①看真实枚举里到底有什么：`python -c "from mbdsdr_ai.sdr_backend import enumerate_all_sdr_devices as e;[print(d) for d in e()]"`，再用 `python -c "from mbdsdr_ai.device_identity import describe;import json;print(describe(json.loads(input())))"` 逐条喂入；通过=`serial` 存在时 `grade=serial`、`port_key` 仅在条目含 `uri:usb:` 或 `bus`/`port` 时非空；不通过=`port_key` 凭空出现或 `grade` 与字段不符。②换口（需要条目同时有序列号与端口，如 `iio_info -s` 列出 `usb:1.2.5` 的 Pluto）：记下 `describe(...).key` 与 `port_key`，把线换到另一个口后重跑同一命令；通过=`key` 逐字不变、`port_key` 变化。③双开对抗：进程 1 连接该设备；进程 2 跑 `python -c "from mbdsdr_ai.sdr_backend import claim_active_owner;print(claim_active_owner('ai','<步骤②的 key>'))"`；通过=`(False, ...)` 且原因含占用方 pid；换口后重跑仍为 False；不通过=换口后返回 True（即按端口算身份的双开）。④面板：连接后换口，通过=状态行为「换到了另一个 USB 口（旧 → 新）· 仍是同一台设备」，采样率/增益输入框数值不变，点「刷新」后新端口可重新连接；不通过=状态仍为「已连接」或参数被重置。⑤DeviceManager 拼写对照：`python -c "from mbdsdr_ai.device_manager import DeviceManager;print([d.device_key for d in DeviceManager().list_devices()])"` 与 `describe(...).manager_key` 逐台比对；通过=同一台两个拼写都指向同一 `serial`。每项把设备型号 + 命令 + 实际输出贴回本行才算真机已验；只跑合成用例不算 |


### U.11 CLI 占用闸门的最终文案（入口渠道已接线，真机双开未验）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/device_manager.py:_claim_owner()`（`DeviceManager.open()` 的占用前置）→ `mbdsdr_ai/core/cli.py:run()` 的 `错误:` / `建议:` 排版；结论文本唯一来源 `mbdsdr_ai/sdr_backend.py:owner_conflict_text()` |
| 验了什么（假设备 + 临时登记） | 闸门四条（活 pid 拒绝且不进入打开/枚举、登记不可读按 unknown 拒绝、打开前登记且 close 归还、打开失败归还）见 `tests/test_cli_open_owner_gate.py`；两种拒绝文案可区分、渠道只替换「可执行提示」一句见 `tests/test_cli_owner_conflict_text.py`。2026-12-05 将入口渠道贯穿 `cli.run → SDRController(owner_channel=OWNER_CHANNEL_CLI) → DeviceManager(owner_channel=...) → acquire_hardware_owner`，CLI 自建控制器的真实装配用例不再注入异常；修复前同一用例连续 3 次红在缺少 `--list-devices`，修复后下列离线回归命令通过（含连接/重连/参数下发/设备管理）。默认仍为 MCP，控制器测试替身与记录断言防止把 MCP 提示误改成 shell 命令。另已把 owner 名随打开句柄绑定：CLI 登记为 `cli`，默认设备管理器为 `mbdsdr-ai`；`open → close` 往返验证了即使进程默认 owner 中途变化，也按 claim 身份释放 |
| 没验什么 | **真实双进程 + 真设备的最终文案与互斥**：上述活 pid 是 `sleep` 子进程，占用登记是手工写入的临时快照，没有真的让另一个 SDR 程序持有 USB 设备；也未验证 Windows 上 CLI 与桌面端同时抢同一根棒时的驱动错误形态。旧式 `SDRBackendManager` 不传 owner 时仍读进程默认身份，其与统一控制器在同进程混合使用的场景未做并发实测；本条的离线登记测试不能替代这些验证 |
| 怎么验 | ①离线回归：`python -m pytest tests/test_cli_open_owner_gate.py tests/test_cli_owner_conflict_text.py tests/test_sdr_reconnect_optin.py tests/test_controller_setter_truthfulness.py tests/test_device_manager.py -q`；②手动：进程 A 跑 `python -c "from mbdsdr_ai import sdr_backend as sb;from mbdsdr_ai.sdr_backend import RTLSDRBackend as K;b=K(device_index=0);k=b.hardware_owner_identity()[0];print('KEY',k);sb.claim_active_owner('desktop',k);import time;time.sleep(120)"` 占住设备，进程 B 跑 `python -m mbdsdr_ai --connect rtlsdr:<序列号>`；通过=stderr 的 `建议:` 行含 `--list-devices` 且全文无 `sdr_list_devices`，设备未被第二次打开；不通过=出现 `sdr_list_devices`（即渠道未接线）或进入驱动打开路径。真机通过后把设备型号、两进程实际输出贴回本行 |

### U.12 云台 rotctld 真机指向（`mbdsdr_ai/gimbal.py:RotctldClient`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/gimbal.py:RotctldClient`（Hamlib rotctld TCP 客户端；`GimbalPose.angular_error` 同在此文件）；接线 `mbdsdr_ai/agent.py:_register_pointing_tools` 的云台工具（`gimbal_move` / `gimbal_point` / `gimbal_stop` / `gimbal_track_satellite` / `gimbal_rssi_sweep`）。对应声明位置：`docs/COORDINATION.md` §101（8659 行）、§103、§104；`docs/PRD.md` 217 行与 606 行（P1-10）；`docs/spec-status.md` 的 D4「第 71 行」生成项；`.trae/specs/mbdsdr-system-lifecycle/checklist.md` 第 71 行；`tasks.md` Task 140 / Task 141 |
| 验了什么（模拟服务器） | `python -m pytest tests/test_gimbal_rotctld_sim.py -q` → 6 passed：`scripts/hw_acceptance/rotctld_sim.py` 起本地假 rotctld，验 `P` / `p` 协议往返、角度插值的数值关系、`GimbalPose.angular_error` 的计算，以及连接超时/无应答时 `last_error` 如实上报；`tests/test_mount_tools.py` 另在假 Alpaca 上验 `mount_*` 工具注册、写分级与文案。模拟服务器只含理想电机 + 传输延迟 + 量化 + 抖动，不含齿隙、风力、电机曲线，其结论恒为 `SIMULATED`，不计机械精度 |
| 没验什么 | 真 rotctld + 真赤道仪/云台的物理指向：`p` 回读是否等于机械位置、重复定位误差、限位与急停的真实行为、长时跟踪的漂移；无编码器设备的回读只是模型推算，不能当机械真值；`angular_error` 的误差口径也只在模拟过境下对过账。以上均无真机证据 |
| 怎么验 | ①接真 rotctld（`rotctld -m 202 -r COM3 -s 9600 -t 4533`，型号与串口按实际改）；②跑 `python -c "from mbdsdr_ai.gimbal import RotctldClient;c=RotctldClient('127.0.0.1',4533);print(c.get_position())"`，通过=`az`/`el` 与手控器读数在度级一致且 `last_error` 为空；③从「AI 助手」页签依次调用 `gimbal_point`、`gimbal_stop`，通过=物理转动方向正确、`gimbal_stop` 后 1 s 内停住；④跟踪一次真实过境，记录 `pose_error_by_source.readback.samples > 0` 后才可谈机械误差，模拟器结果不计 PASS |

### U.13 赤道仪 Alpaca 客户端与 AI 工具面（`mbdsdr_ai/mount.py:AlpacaMount`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/mount.py:AlpacaMount`（ASCOM Alpaca `ITelescope` 最小客户端；`MountCapabilities` / `MountPosition` / `MountError` 同在此文件）；AI 工具面 `mbdsdr_ai/agent.py:_register_mount_tools`（`mount_status` 只读、`mount_slew` / `mount_abort` 写）；假服务用例 `tests/test_mount_alpaca.py` 与 `tests/test_mount_tools.py`。对应声明位置：`docs/COORDINATION.md` §103、§104；`docs/PRD.md` 217 行与 606 行（P1-10）；`docs/spec-status.md` 的 D4「第 71 行」生成项；`.trae/specs/mbdsdr-system-lifecycle/checklist.md` 第 71 行；`tasks.md` Task 140 / Task 141 |
| 验了什么（假 Alpaca 服务） | `python -m pytest tests/test_mount_alpaca.py -q` → 16 passed（`http.server` 后台假服务，端口 0）：能力位全 true、五类能力位为 false 时 PUT 数为 0、RA/Dec 与 Alt/Az 官方字段、坏信封、HTTP 500、不可达端口 0.2 s 超时、encoder/model 两态、读失败抛错；`python -m pytest tests/test_mount_tools.py -q` → 11 passed：三个工具的注册与写分级、能力位拒绝时零 PUT、abort 两态、`source=model`、连不上不报 0°、文案不含「已对准」 |
| 没验什么 | 真赤道仪/望远镜（ASCOM Alpaca 真服务或 ASCOM Remote）：`connect` 握手、`CanSlew*` 等能力位的真实取值、真实 slew 的异步完成时刻、`AbortSlew` 的物理停止距离、`hasencoder` 等非标准扩展是否上报；`source=model` 只是模型推算不是机械真值；「已对准」需 `mbdsdr_ai/sky_solve.py` 的图像解算残差，本轮只有假服务闭环。以上均无真机证据 |
| 怎么验 | ①准备真 Alpaca 服务（ASCOM Remote 或望远镜厂商驱动，默认 `http://<host>:11111`）或 ASCOM Alpaca 模拟器；②跑 `python -c "from mbdsdr_ai.mount import AlpacaMount;m=AlpacaMount('http://<host>:11111',0);m.connect();print(m.capabilities());print(m.position())"`，通过=能力位与厂商手册一致、无编码器时 `position().source` 为 `model`；③从「AI 助手」页签调用 `mount_status` 核对读数，再以小角度、有人看守为前提调 `mount_slew` 核对物理转动，最后 `mount_abort` 验证 1 s 内停止；④用 `sky_solve.py`（tetra3 或外部 ASTAP）解星点图，残差达标才可说「已对准」；无设备时保持未验证 |

### U.14 星点检测与帧级解算接线（`mbdsdr_ai/star_detect.py`；`sky_pointing_pipeline.solve_from_frame`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/star_detect.py:detect_stars`（二维数组 → 亚像素质心；`DetectConfig` / `DetectResult` 同在此文件）；`mbdsdr_ai/sky_pointing_pipeline.py:solve_from_frame`（检测 → `solve_and_verify`，检测失败不调解算器）；用例 `tests/test_star_detect.py`。对应声明位置：`.trae/specs/mbdsdr-system-lifecycle/spec.md` D4「帧级星点检测的输入边界」；`.trae/specs/mbdsdr-system-lifecycle/checklist.md` 第 136 行 |
| 验了什么（合成图） | `python -m pytest tests/test_star_detect.py tests/test_sky_pointing_pipeline.py -q` → 38 passed：已知真值高斯 PSF 的质心偏差 < 0.3 px、背景/噪声稳健估计、纯平场→`flat_image`、NaN/Inf/非二维/过小→`bad_image`、纯噪声→`no_stars`、单像素热点与超大面积块被面积过滤、贴边星被边界过滤、阈值单调性、`max_stars` 按流量降序截断、检测失败时解算器零调用、成功路径残差可算。全部为固定种子合成图，不接相机、不读磁盘、不联网 |
| 没验什么 | 真机相机采集（桌面无取景通道，手机端未接线）：曝光/增益、滚动快门、镜头畸变与暗角、真实 PSF 与拖线；真实夜空帧与真实星表上的检测率/误检率；高背景梯度（月光/光污染）下 MAD 噪声估计与四连通分割的行为；饱和星点的质心偏移；解算精度本身（tetra3/ASTAP 未在真实星表/二进制上验证）。以上均无真机证据，「合成图通过」不等于夜空可用 |
| 怎么验 | ①在真实夜空用固定三脚架拍一帧（建议 5–15 s，FOV 先验已知），存为 `.npy`；②`python -c "import numpy as np; from mbdsdr_ai.star_detect import detect_stars; r=detect_stars(np.load('frame.npy')); print(r.ok, len(r.centroids), r.background, r.noise_sigma, r.error)"`，通过=检出星数与同一天区星表目视计数同阶、无大面积误检；③把该帧交给 `solve_from_frame`（注入真实解算器或 `sky_solve.solve_frame`）看残差是否可算；④只有残差与重复性达标才可对用户说「指向准确」，检测成功本身不构成对准结论 |

### U.15 观测档案的接线与未覆盖形态（`mbdsdr_ai/observation_record.py`；`controller.stop_recording`；工具 `observation_export`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `mbdsdr_ai/observation_record.py`（`ObservationRecord` / `validate_for_export` / `record_from_snapshot` / `product_from_sigmf`）；`mbdsdr_ai/core/controller.py:stop_recording` 在录制结束后自动落 `*.observation.json`；`mbdsdr_ai/agent.py:_register_observation_tools` 注册 `observation_export`（`confirm` 级）。对应声明位置：`docs/PRD.md` P1-08；`.trae/specs/mbdsdr-system-lifecycle/tasks.md` Task 164 |
| 验了什么 | ①单元：`tests/test_observation_record.py` 14 条 + `tests/test_recording_observation.py` 6 条——空产物拒绝导出（JSON/CSV 都不留文件）、非法证据强度拒绝、`time.source=system` 不冒充 GNSS、`site.source=none` 时经纬度留 `None`、设备断开后从 SigMF meta 回填并在 `notes` 标注来源、`sdr.device` 是字符串的真实形状、原子写无 `.tmp` 残留、0 样本录制不落档、录制开始快照不被结束时的空快照覆盖、`timeline` 起止事件有序且空时不编造；②工具面：`tool_surface_audit.py` → registry/能力目录/文档 515/515/515 一致；③**真机端到端（无 GNSS）**：RTL-SDR 录 2 s IQ（4,849,664 样本 @2.4 MS/s、100.1 MHz）→ SigMF meta → `write_json` 成功；④**真机端到端（GNSS 在线）**：`RealGNSSMonitor` 18 星定位 → `controller.start_recording` → `stop_recording` → 档案内 `time.source=gnss` / `time_source=nmea` / 精度「约 0.1–1 秒级（无 PPS 对齐）」、`site.source=gnss` 带真实经纬度、`device.driver=rtlsdr`、`evidence=real_hw`；`timeline` 为 `record_start`+`record_stop` 两条，UTC 间隔与录制时长一致 |
| 没验什么 | ①**非录制类观测**没有自动落档：只解码不录 IQ、只看过境不录信号、只做指向解算这几种情形仍需手动调 `observation_export`，且参数（`observation_id` / `products`）要调用方自己填；②时间轴现在接入 `record_start`/`tune`/`gain`/`sample_rate`/`decode_hit`/`read_gap`/`record_stop`（`controller.note_observation_event`，`decode_hit` 按解码器节流聚合）；仍没验真实解码链路上 `decode_hit`/`read_gap` 的字段完整性与节流行为端到端；③回放现在有实现：`observation_record.replay_plan()` 产出按时间轴的调谐/增益/解码步骤，桌面 `main_window` 按计划重放（`tests/test_replay_plan.py`、`test_replay_timeline.py`、`test_replay_archive_ui.py`）；仍没验回放驱动真实电台/天线的硬件联动，以及跨文件缺失时的用户可见降级；④档案 `site.alt_m` 现在随站址输出（gnss 取 GGA 海拔、manual 原样透传、无站址 `None`）；仍没验 GNSS 海拔是 MSL、未做椭球高/正高换算，真机 GNSS 海拔链路未复测；⑤多产物合并（一次观测同时录 IQ + 解码输出）只在单元测试里用合成 meta 验过，没有真实多产物样本；⑥CSV 每观测一行，多产物只给总数/总字节，明细要读 JSON |
| 怎么验 | ①真机录一段同时开着 GNSS：`python scripts/sdr_diag.py --timeout 2.0` 确认设备后再录，检查生成的 `*.observation.json` 里 `time.source` 是否为 `nmea`、`site.source` 是否为 `gnss`、经纬度是否来自 GNSS 而非手填；②非录制类：带 `products` 指向一份真实 SigMF meta 调 `observation_export`，确认档案落盘且 `evidence` 与产物完整性一致；③时间轴回放：`replay_plan` + 桌面重放已有可复跑用例（见上），对外可写「可回放」，但不得声称「驱动真实硬件重演」——真机电台/天线联动仍未验 |

### U.16 PICO 沉浸式天空窗运行期验证（`spatial/app/src/main/java/com/mbdsdr/spatial/Main.kt:ImmersiveRoot`）

| 问题 | 答案 |
| --- | --- |
| 哪条路径 | `spatial/app/src/main/java/com/mbdsdr/spatial/Main.kt:ImmersiveRoot`（`Stage("immersive-sky")` 与 `ImmersiveActivity` 的根组合）；相关声明位置：`docs/COORDINATION.md` 沉浸式天空窗与工作台段落 |
| 验了什么（构建/静态接线） | 已检查 `ImmersiveRoot` 的入口、天空窗组合、站址/时刻前置门、天体拾取索引与硬件状态消费接线；对应源码可由 Kotlin 编译链验证。构建或静态检查通过只证明代码可编译、路径存在，不证明渲染画面、空间交互或真机行为正确 |
| 没验什么 | **`ImmersiveRoot` 模拟器渲染未目验、PICO 真机未验**：未在当前 PICO 模拟器实机渲染并截图核对沉浸式天空窗；未在真实 PICO 上验证显示、站址/时刻门、头部与手柄射线、天体拾取、硬件状态更新及性能；HUD 瞄准仍是步进按钮，不是头部/手柄射线 |
| 怎么验 | ①用与项目 SDK 兼容的 PICO 模拟器构建并安装当前 APK，启动 `immersive-sky`，确认无崩溃且天空窗可见；②分别提供有效/缺失站址与时刻，确认有效时渲染、缺失时按设计拒绝渲染并显示原因；③连接桌面网关，核对硬件在线/断开/陈旧状态随真实后端变化；④在真 PICO 上重复以上步骤并验证头部/手柄射线、控制器交互、帧率与长时稳定性；⑤保存安装日志、`logcat`、截图或录屏及每一步通过判据，未完成前不得把本条目改成已验证 |

## 附 V：RTL-SDR 3.2 MS/s 标称上限（代码照写、不二次确认；2026-11-13，G1采样率线追加）

**一句话结论：RTL-SDR 的 3.2 MS/s 是 librtlsdr 声明的合法区间上限，不是「这一档一定不丢样」的保证。代码层按驱动声明照写并如实回报请求值/吸附值，不做二次确认（不测丢样、不做时钟回读校验）；硬件侧是否丢样、丢多少，本仓尚未在 3.2 MS/s 档单独实测。这是已知边界，不是待修缺陷。**

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L64 | **RTL-SDR 3.2 MS/s：驱动声明合法 ≠ 硬件不丢样；代码层不做二次确认** | ①声明：`RTLSDRBackend.__init__` 的设备字典 `sample_rate_range=(225_001, 3_200_000)`、`capability_status={"sample_rate_range": "declared"}`、`capability_note` 原文「librtlsdr 合法区间（驱动常量）」——来自驱动常量，不是逐台探测。②下发：`RTLSDRBackend._apply_sample_rate` 先 `nearest_sample_rate` 吸附到 11 个离散档、再 `_clamp_sample_rate` 做死区/越界钳位，最后 `self._sdr.sample_rate = clamped`；只有赋值抛异常才返回 False。③回报：`RTLSDRBackend._resolve_applied_sample_rate` 用请求值按「吸附 + 钳位」推算生效值，**不读回设备**。④能力口径：`mbdsdr_ai/device_capabilities.py` 的 `STATUS_DECLARED` 文案是「声明支持，未验证」，`check_range` 对 declared 只做范围比较（3.2M 落在声明区间内即判通过）。⑤本机吞吐实测（见 L63，请求 2.4 MS/s，非 3.2 档）：同步块读 **2.27–2.36 MS/s**、异步 **2.370–2.398 MS/s**、产品路径 ring 供给 **2.355–2.403 MS/s** | **代码层行为已核实（单测 + 假驱动 + 源码）**：接受 3.2 MS/s 时全链路不报错、无失败事件；生效值按吸附/钳位推算。**硬件丢样未单独实测**：3.2 MS/s 档没有跑过 `capture_throughput.py`（该仪器当前固定请求 2.4 MS/s，未暴露速率参数）。**推断（非实测）**：若该机 2.4 档的供给上限 2.27–2.40 MS/s 在 3.2 档不变，则请求 3.2 MS/s 已高于供给能力，预期出现源端缓冲溢出/丢样——此推断在真机 3.2 档复跑前**不得**写成「已确认丢样」，也不得反向写成「无丢样」。**与面板持久标记的关系**：`desktop/device_panel.py::_on_connect_clicked` 的「本次能力未校验（采样率 X Hz）」只在来源缺失（`verdict is None`）时出现；RTL 是 `declared`，判定为通过，**不会触发该标记**——这正是本条必须单独落账的原因 | **用户自查现象（判据模板，不是本仓实测结论）**：把采样率切到 3.2 MS/s 后，若出现下列任意一条，优先怀疑「该档超出本机稳定供给」而非信号/天线问题：① 音频周期性断续或咔嗒（缓冲欠载），同一频点在 2.4 MS/s 下正常；② 数字模式（FT8 / ADS-B / APRS）CRC/FCS 失败率相对 2.4 档明显升高、成功条数下降；③ 瀑布图/频谱出现**规律性**缺口或水平条纹（与被丢弃的 URB 块同周期），而不是随机噪声起伏；④ 可量化项：`ring.dropped_total()` / `capture_throughput.py` 的 `pilot_drop_pct` 在 3.2 档高于 2.4 档（这是本仓可复跑的判据；当前仪器请求速率固定 2.4 MS/s，复跑 3.2 档前需先让仪器按 3.2 MS/s 请求）。**处置口径**：先降回 2.4 MS/s 或更低档对照，再判断是不是设备/驱动上限；不要在没有对照的情况下把问题归给解码器或天线 | 真机独占（关闭 SDR++/SDR#/rtl_tcp 等占用），同一根 RTL：先用现状仪器复跑 `python scripts\hw_acceptance\capture_throughput.py --seconds 6 --blocks 262144 --modes product,sync_only,async` 记录 2.4 档基线；再让仪器按 3.2 MS/s 请求（当前脚本 `FS` 固定 2.4e6，需支持速率参数后才能跑该档）复跑同一命令，比较 `pilot_drop_pct` / `pilot_captured_s` / `ring.dropped_total()`。通过判据：3.2 档与 2.4 档丢样同阶且音频/解码无可见退化；不通过判据：丢样显著升高或音频/解码退化——此时本条保持「可能丢样、代码不二次确认」口径，并在面板/文档继续按「声明支持，未验证」表述，**不得**把 3.2 MS/s 写成「已验可用」 |

## 附 W：claim 台账历史遗留「无凭据 claim」的处置口径（2026-11-13，claim 台账线追加）

**一句话结论：不给缺 `token_sha256` 的老 claim 开「凭 owner 名 release」的后门——凭名字判身份等于没有判据；这类 claim 只能等 TTL 自然过期，过期后走正常 `takeover`（三条判据 + 理由）。**

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 |
| --- | --- | --- | --- | --- |
| L65 | **历史遗留无凭据 claim（`current` 缺 `token_sha256`）：等 TTL，不开名字释放后门** | ①写方：`scripts/file_claim.py::_marker_payload` 只在拿到 token 时写 `token_sha256`，早期 claim 没有该字段。②读方均**单条降级、原因可读**，不判死整本台账：`release` 对无凭据 claim 一律拒（不能凭 owner 名放行）；`takeover` 对「持有者无 token」跳过「同 owner 带 token 拒绝」那一条检查；`legacy-token-repair` 要求 token，否则可读拒绝。③P2 之外的旁证：`pid_dead_or_reused` 恒真导致正常持有被抢，说明「凭名字/凭猜测判身份」会造出真实事故 | **2026-11-13 03:52 快照：`claims.json` 的 `current` 缺 `token_sha256` 的记录 67 条；按 `max(acquired_at, heartbeat_at) + ttl_min*60` 计算，67 条全部已过 TTL，最晚一条到期 2026-11-12 23:14:44**——即「最坏要等到几点」的答案是「已经过去，无需再等」。规则：过期前该文件归持有方，任何线不得接管；过期后按正常 takeover 走（三条判据 + 理由），仍**不得**以「我知道 owner 是谁」为由释放 | 复跑计数（只读，不改台账）：`python -c "import json,datetime,pathlib;d=json.loads(pathlib.Path(r'D:\mbdsdr\.locks\claims.json').read_text(encoding='utf-8'));now=datetime.datetime.now().timestamp();rows=[];[rows.append((max(float(v['current'].get('acquired_at') or 0),float(v['current'].get('heartbeat_at') or v['current'].get('acquired_at') or 0))+float(v['current'].get('ttl_min') or 0)*60,k)) for k,v in d['claims'].items() if isinstance(v.get('current'),dict) and not v['current'].get('token_sha256')];rows.sort();print('N=',len(rows),'未过期=',sum(1 for e,_ in rows if e>now),'最晚=',datetime.datetime.fromtimestamp(rows[-1][0]).strftime('%Y-%m-%d %H:%M:%S') if rows else None)"`。通过判据：未过期数只减不增，且没有任何代码路径能凭 owner 名释放无凭据 claim |

## 附 X：工具审计账本容量上限与查询入口（2026-11-14，审计账本轮转线追加）

**一句话结论：工具审计账本按 8 MiB 切文件、保留 5 份（当前 + 4 个备份）且不超过 180 天，单账本磁盘占用硬上限 40 MiB；查询只走 `query_audit_events()` / `AuditLog.query()` 一个入口，给时间范围就跨轮转文件取，调用方不需要知道 `.1`/`.2` 的存在。轮转与并发写由 `<ledger>.lock` 上的操作系统文件锁串行化，两个进程同写不丢行、不出半行。**

| 项 | 值 / 行为 | 依据 |
| --- | --- | --- |
| 轮转条件 | **写前**当前文件 `>= 8 MiB` 才轮转（`AUDIT_LOG_MAX_BYTES`）；单文件最坏为 8 MiB + 一行 | `mbdsdr_ai/tool_guard.py` 常量 + `rotating_jsonl.RotatingJsonlLog.append_line` |
| 切法（不丢记录） | 删最旧备份 → 依次改名后移 → 当前文件改名 `.1`；**不截断、不覆盖未到期备份** | 同上 `_rotate`；反证见下行 |
| 反证 | 把 `_rotate` 改成「直接截断当前文件」：`tests/test_audit_log_rotation.py` **3 条红**（轮转前后的记录查不到），并发写场景 300 条只剩 16 条 | 本轮实跑，恢复后 5 passed |
| 保留策略 | 份数：当前 + 4 份备份（`AUDIT_LOG_KEEP_FILES=5`）；天数：备份 mtime 早于 180 天在下次轮转时删除（`AUDIT_LOG_RETENTION_DAYS=180`）；两者**先到者**生效 | 同上 |
| 磁盘占用上限 | **40 MiB / 账本**（`AUDIT_LOG_DISK_CAP_BYTES = 8 MiB × 5`）。TX 审计账本另算（50 MB × 10 ≈ 500 MB，见附 G），两份账本各守各的上限 | 同上 + `tx_guard.TX_AUDIT_*` |
| 查询入口 | `tool_guard.query_audit_events(start, end, path=None)`；实例侧 `AuditLog.query(start, end)`。`start`/`end` 接受 epoch 秒、`datetime`、ISO-8601 字符串，闭区间，`None` 不限；返回 `(事件, 坏行数)`；按 `timestamp` 排序 | `mbdsdr_ai/tool_guard.py`、`mbdsdr_ai/rotating_jsonl.py:read_events` |
| 并发写（两个进程同写） | 「判大小 → 轮转 → 追加」整段在 `<ledger>.lock` 的 OS 文件锁内完成（Windows `msvcrt.locking` / POSIX `fcntl.flock`）；等不到锁按超时处理——工具审计账本 fail-open（跳过本次写入，但**漏记要计数**，见下节），TX 账本 fail-closed（拒绝发射） | `rotating_jsonl.file_lock`；`tests/test_audit_log_rotation.py::test_concurrent_writers_no_partial_or_lost_lines`（2 进程 × 150 条，300 条全在、无坏行） |
| 读侧并发 | 查询**不加写锁**：轮转是改名，读到正在写的最后一行可能是半行；这类行计入返回值的「坏行数」，不猜不补 | `read_events` 的 `skipped` |
| 与 TX 审计的关系 | 轮转/保留/文件锁只有一份实现（`mbdsdr_ai/rotating_jsonl.py`），`TxAuditLog` 与 `AuditLog` 都在用；TX 的 fail-closed 语义、token 打码、计数器仍在 `tx_guard`，未搬动 | 本线重构，`tests/test_tx_audit.py` 全绿 |
| 已知边界 | ① 跨进程 rename 与同文件追加在 Windows 本地盘上实测无丢行；网络盘 / 同步盘（OneDrive、SMB）未验，那里的 rename 原子性不保证。② 查询以事件自带 `timestamp` 为准，系统时钟回拨会让排序与范围过滤失真（账本本身不改正时钟）。③ 180 天清理依赖备份文件的 mtime，被外部工具 touch 过会延寿。④ 账本未开启（`MBDSDR_AUDIT_LOG` 未设）时不存在任何账本，本附录的容量约束只在开启后成立 | 本轮实测范围 |
| 复跑判据 | `python -m pytest tests/test_audit_log_rotation.py tests/test_tx_audit.py -q`（5 + 79 passed）；并发那条用 `multiprocessing` spawn 起两个真实进程 | 本轮实跑 |

### 附 X.1：fail-open 的漏记计数与界面可见（2026-11-14，审计漏记可见线追加）

**一句话结论：工具审计账本写不进时仍然 fail-open（不阻断工具调用），但每次漏记都会在账本之外的独立健康文件里 +1，并记录最近一次的时刻与原因（锁超时 / 磁盘满 / 权限 / 其他）。累计条数有统一查询入口，达到阈值（当前是 1 条）时桌面端状态栏常驻显示，不再只留一行 GUI 看不见的 stderr。**

| 项 | 值 / 行为 | 依据 |
| --- | --- | --- |
| 计数落点 | `~/.mbdsdr/audit_health.json`（`MBDSDR_AUDIT_HEALTH` 可覆盖）。**独立文件 + 独立 `<路径>.lock`**，不写进那个写不进去的账本——账本的锁/权限故障不会连带健康文件 | `mbdsdr_ai/audit_health.py::candidate_paths` |
| 一起失效时的退路 | 用户目录写不进 → 系统临时目录（`%TEMP%/mbdsdr/audit_health.json`）；两处都写不进 → 留在本次会话内存，界面仍显示；下次任一落点可写时**补记**这些增量 | `note_audit_drop` 的候选路径循环 + `_MEM.pending` |
| 记什么 | `dropped`（累计，只增不减）、`last_at`/`last_iso`（最近时刻）、`last_reason`/`last_reason_text`（`lock_timeout` / `disk_full` / `permission` / `other`）、`last_detail`、`last_ledger`、`by_reason`（按原因分组）、`state`（`ok` / `unknown`） | `audit_drop_snapshot()` 返回值 |
| 计数文件读不到时 | 文件存在但损坏/无权限读 → `state="unknown"` 且强制可见，界面显示「历史漏记状态未知」（若本次会话另有漏记，附「本次会话已漏记 N 条」）。**绝不显示 0 条**：0 会被读成「审计一直正常」 | `audit_health._read_file` 三态（`ok`/`missing`/`unreadable`）、`audit_alarm.alarm_text` |
| 查询入口（一个） | `python -m mbdsdr_ai.audit_health` 输出 JSON；代码内 `audit_drop_count()` / `audit_drop_snapshot()`；实例侧 `AuditLog.health()` | `mbdsdr_ai/audit_health.py::_main` |
| 界面可见 | 阈值 `AUDIT_DROP_VISIBLE_THRESHOLD = 1`（漏一条就显示，审计是「调用过就该有记录」的承诺）。`desktop/main.py` 启动时把 `audit_alarm` 的常驻标签挂到状态栏右侧，每 15 s 读一次健康文件；计数为 0 隐藏，命中显示「审计漏记 N 条 · 最近原因 · 时刻」，tooltip 给按原因分组、计数文件路径与查询命令 | `desktop/audit_alarm.py`、`desktop/main.py`（`install_audit_alarm`） |
| 为什么 audit 是 fail-open | 工具审计记录的是**已经发生**的调用。为留痕而阻断工具，是用「现在不能用」换「以后能查」，代价与收益倒挂；审计面自身故障应降级，不该成为工具链的单点。失效由计数 + 状态栏可见兜住 | `tool_guard.AuditLog` 类文档字符串 |
| 为什么 TX 是 fail-closed（**不是待统一项**） | TX 账本记录的是**即将发出的射频能量**。没有账本就无法证明谁在何时发了什么，这类不可逆操作必须先有账、后发射。把 TX 改成 fail-open 等于允许「无记录发射」，把 audit 改成 fail-closed 等于让审计故障阻断所有工具——两个方向都不许 | `tx_guard.TxAuditLog.write`（失败抛 `TxAuditError`）；`tests/test_audit_health.py::test_tx_audit_remains_fail_closed` |
| 判据（锁超时） | 同进程另持账本锁 + `lock_timeout=0.05` → `record()` 后 `dropped == 1`、`last_reason == "lock_timeout"`、时刻非空；健康文件原文里同样是 1；释放锁再写成功，`dropped` 仍为 1 | `tests/test_audit_health.py::test_lock_timeout_lands_in_health_file_not_only_stderr`、`..._count_survives_ledger_recovery` |
| 判据（磁盘满 / 权限） | 账本追加抛 `OSError(ENOSPC)` → 原因 `disk_full`；抛 `EACCES` → 原因 `permission`；恢复后计数不变 | `test_disk_full_counts_and_reason_is_queryable`、`test_permission_denied_counts_and_reason_is_queryable` |
| 判据（健康文件也写不进） | 父路径是普通文件 → 建目录失败：本次会话 `dropped == 1`、`visible == True`；换到可写路径后下一次写入把积压的 2 条一并补记 | `test_unwritable_health_file_still_visible_in_session`、`test_pending_drops_are_flushed_on_next_success` |
| 判据（跨进程查询） | 子进程执行 `python -m mbdsdr_ai.audit_health`，读到同一计数与原因 | `test_query_entry_reports_cumulative_count_in_new_process` |
| 界面端到端判据（真漏记） | 走生产路径造一次锁超时 → 状态栏子树里能找到告警标签且 `isVisible()`，文案同时含「审计漏记 1 条」、原因「等不到账本写锁（超时）」、ISO 时刻；账本恢复写入后，标签仍在、文案仍是 1 条 | `tests/test_audit_alarm.py::test_e2e_real_lock_timeout_appears_and_survives_recovery`（定时器 40ms 真实跑一拍） |
| 界面端到端判据（启动即有历史） | 启动前计数文件里已有 3 条 → `install` 返回时（不等轮询）状态栏就显示「审计漏记 3 条 · 磁盘空间不足 · 2026-11-14T09:05:06+08:00」 | `test_e2e_startup_with_history_shows_immediately` |
| 界面端到端判据（计数文件读不到） | 计数文件是坏 JSON → 标签可见、文案含「历史漏记状态未知」，且**不含**「审计漏记 0 条」 | `test_e2e_unreadable_count_file_shows_unknown_not_zero` |
| 反证（摘掉挂载） | 把 `install_audit_alarm` 里的 `bar.addPermanentWidget(label)` 摘掉 → 上面三条全红（`statusBar().findChild(QLabel, "audit_drop_alarm")` 为 None） | 本轮实跑：3 failed；恢复后 18 passed |
| 反证 | 把 `AuditLog.record` 的异常分支改回「只打 stderr」：`tests/test_audit_health.py` 10 条里 **5 条红**（读的是健康文件原文，不读内存：计数为 0 或文件不存在）；恢复后全绿 | 本轮实跑（5 failed, 5 passed → 恢复后 45 passed） |
| 已知边界 | ① 健康文件记录的是**本机累计**，不按账本路径分组（`last_ledger` 只保留最近一个）；多账本场景下 `by_reason` 是合计。② 健康文件损坏时先改名 `<path>.corrupt` 再按 0 起算，旧计数需人工从副本恢复。③ 计数文件本身也在用户磁盘上：整块盘写满且临时目录同样不可写时，只有本次会话内存可见（界面仍显示，重启归零）——这是「至少别完全消失」的下限，不冒充持久化。④ 界面轮询 15 s，别的进程刚发生的漏记最迟一个轮询周期后出现 | 本轮实测范围 |
| 复跑判据 | `python -m pytest tests/test_audit_health.py tests/test_audit_alarm.py tests/test_tx_audit.py -q`（39 passed） | 本轮实跑 |

## 附 Y：后端设备读仍无超时（Pluto IIO / bladeRF；2026-11-18，Task 93）

**一句话结论：RTL-SDR 的环缓冲生产线程已改为有界读**〔证：`18d1a06b` — `mbdsdr_ai/sdr_backend.py:1871` — `self._last_read_reason`（基准 `18d1a06b`）〕**（超时置 `stalled` + `last_read_reason`，见 Task 91/92），但 PlutoSDR 的 `buffer.refill()` 与 bladeRF 的 `bladerf_sync_rx` 仍未加超时；本轮只登记，未修改，不得宣称「所有后端读都已不阻塞」。**

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 / 解除条件 |
| --- | --- | --- | --- | --- |
| L66 | **PlutoSDR IIO 读无超时：`iio.Buffer.refill()` 可永久阻塞** | `mbdsdr_ai/sdr_backend.py::PlutoSDRBackend._read_samples_iio`（`self._buffer.refill()`；注释原文「buffer.refill() 阻塞直到填充满」）。`read_samples` 上层只捕获异常转 `status.error`，没有等待上限 | **`not_verified`**：真机未验；代码审计确认该调用无 timeout 形参。本轮 Task 91–93 **不改** | 真机（ADALM-PLUTO）断开/停流瞬间调用 `read_samples`，确认是否卡住；解除需给 IIO 读套有界等待（与 `bounded_read` 同机制）并在假设备上钉 pin「超时置 stalled」 |
| L67 | **bladeRF 同步读无超时：`bladerf_sync_rx` 依赖驱动自身超时，本仓未设上界** | `mbdsdr_ai/bladerf_params.py::BladeRFBackend.read_samples`（`self._lib.bladerf_sync_rx(...)`；`bladerf_sync_config` 的 `timeout_ms` 只影响驱动侧缓冲，不是调用方保证） | **`not_verified`**：真机未验；无仓库层等待上限。本轮 Task 91–93 **不改** | 真机 bladeRF 拔线/停流时调用 `read_samples` 记录实际返回耗时；解除需在调用侧加有界等待或显式短 `timeout_ms` + 超时原因，并用假设备测试锁死 |
| L68 | **SoapySDR `setupStream` 失败不 fail-closed：`open()` 仍返回句柄，失败在后续读取才暴露** | `mbdsdr_ai/device_manager.py::DeviceManager._open_soapysdr`（`backend.setupStream(SoapySDR.DIRECTION_RX, "CF32", [])`，失败只记 `logger.warning`）；`OpenDevice` 无「流未配置」字段，`DeviceInfo.capability_status` 也未标 | **未验证（本机无 Soapy 硬件）**。已知口径：这是「打开成功、读取必失败」的延迟暴露形态，不是假数据；改成抛 `DeviceNotFoundError` 会改动 `open()` 的返回契约（调用方按「拿到句柄=可读」写），需先定产品语义（是拒绝打开，还是在句柄上带 `stream_ready=false` 让上层决定）。在定口径前不改。 |

> 口径：本附录只登记，不代表缺陷已被处理；`stalled` / `last_read_reason` 目前只覆盖 RTLSDR 环缓冲与兜底同步读。Pluto / bladeRF 的读停顿在修好前仍可能把调用方线程拖住，任何「已全部有界」的表述都属越界宣称。

## 附 Z：本地 USB 直插（PICO Space Pro / PICO OS 6；2026-12-16）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 / 解除条件 |
| --- | --- | --- | --- | --- |
| L68 | **头显 USB host 开放性未验证**：官方只承诺系统级键鼠/手柄，未承诺任意 USB 外设可被 App 经 UsbManager 读写；OTG 供电能力未知 | `spatial/app/src/main/java/com/mbdsdr/spatial/usb/UsbHostProbe.kt`（feature 检测 + 诚实空态）；PICO OS 6 官方 FAQ 未提外设透传 | **`not_verified`**（无真机） | Space Pro 真机插 RTL2832U / GNSS 串口，看系统枚举与 App 本地设备卡结果；解除前材料不得写「直插已验证」 |
| L69 | **SDR 直插只在 FC0012 上可验，另一台电脑手机 OTG 尚未跑**：驱动序列以 librtlsdr 事实转录（控制传输框架/初始化/采样率/FC0012 PLL 与增益），本机只有 JVM 单测黄金向量 | `spatial/app/src/main/java/com/mbdsdr/spatial/sdr/usb/Rtl2832uDevice.kt`、`Fc0012Tuner.kt`、`Rtl2832uDeviceTest.kt`、`Fc0012TunerTest.kt` | **`not_verified`**（运行未跑；纯逻辑单测亦待另一台电脑） | `cd spatial && gradlew.bat :app:testDebugUnitTest :app:assembleDebug`；手机 OTG + dongle 用探针跑 bulk 字节率 ≥4MB/s 与频谱；失败则按 U2 降级路径只保留「枚举+授权+探测」层 |
| L70 | **GNSS 直插串口链路未真跑**：CH340 等驱动来自 usb-serial-for-android（MIT，JitPack 首次解析需联网），VID:PID 未在真机探针确认 | `spatial/app/src/main/java/com/mbdsdr/spatial/gnss/UsbGnssSession.kt`；`spatial/settings.gradle.kts` 新增 jitpack | **`not_verified`**（运行未跑） | 另一台电脑手机 OTG + GNSS 模块跑探针：NMEA 行稳定输出、fix 与站名「本地 GNSS（直插）」；不通过则只保留离线解析单测 |
| L71 | **观测包 U 盘导入：系统文件选择器是否能看到 U 盘未验**；不可见时需要后续引入 libaums 只读 FAT32 导入（本期未引） | 既有 `Main.kt` OpenDocumentTree + `data/BundleDocuments.kt`；`usb/LocalDeviceCard.kt` 文案 | **`not_verified`** | 手机/模拟器插 U 盘后在 OpenDocumentTree 里看是否出现存储卷；不可见再开 U3 后续批次 |
| L72 | **6.2.8 Stage 相对 placement 实测不生效**（既有布局结论同样适用于 U4 方位偏好）：LayoutMemory 记的是用户意图 | `spatial/app/src/main/java/com/mbdsdr/spatial/ui/WindowLayout.kt` 注释（6.2.8 实测）；`ui/LayoutMemory.kt` | 布局落位 **`not_verified`**；偏好编解码有 JVM 单测 | 新模拟器 / OS 6 真机看方位 chip 是否改变窗口落位 |
| L73 | **桌面不感知头显本地直插**：本地 USB SDR 不申请网关租约、/status 契约未改；GNSS fix 只随既有 /pointing 契约流向已配对网关 | `spatial/app/src/main/java/com/mbdsdr/spatial/sdr/UsbSdrSession.kt`、`gnss/LocalGnssHub.kt` | 有意的契约边界，不是缺陷 | 如需桌面感知，另开 /status 扩展批（不在本期） |

## 附 AA：三端 UX 全量补齐（X0–X11；2026-12-16）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 / 解除条件 |
| --- | --- | --- | --- | --- |
| L74 | **mobile 四页全量 l10n 未接线**：spectrum_page / recordings_page / activity_log_page / spacetime_status 大量硬编码中文未迁入 arb（熔断降级；仅本轮新增/改造的点位走 l10n） | `docs/ux-sprint-20261216.md` X9 节；`mobile/lib/pages/spectrum_page.dart` 等 | 欠账（有意降级） | 下一轮按页迁移，zh arb 值与现硬编码逐字节比对后接线 |
| L75 | **mobile 次级页 l10n 与散点样式欠账**：sky_page / tools_catalog_page 未全量 l10n；help_page 中文优先（页首已加诚实提示 `helpChineseOnlyNotice`）；remote_sky_page 等处裸 fontSize TextStyle 未全量 token 化 | `docs/ux-sprint-20261216.md` X10 节；`mobile/lib/pages/help_page.dart` | 欠账（有意降级） | 熔断后按页补；token 化后跑 `flutter test --concurrency=1` |
| L76 | **mobile 空态与触觉未全覆盖**：remote_sky_page 私有 _Empty 未换 EmptyState；频谱页手写空态（含「不显示模拟数据」尾句）未换工厂；触觉只接配对成功与录音起停（连接成功/过境提醒未接） | `mobile/lib/widgets/empty_state.dart`、`mobile/lib/widgets/haptics.dart`、`mobile/lib/pages/spectrum_page.dart` | 欠账 | 后续按 X0 四分类逐页替换；接触觉前确认 unit test 环境无 Binding 依赖 |
| L77 | **desktop 剩余未收编弹窗与豁免**：closeEvent 保存失败等路径保留 `QMessageBox.warning`（被 `tests/test_close_recording_guard.py` 钉住，改走漏斗会破测试）；55 处 painter 绘制期 `setPointSize` 不随字号档缩放（画布刻度 42 + painter 13） | `docs/ux-sprint-20261216.md` X5/X6 节；`tests/test_close_recording_guard.py` | 有意保留 / 豁免 | 改测试钉扎方式后再收编；画布字体缩放需要几何重构，不在竞赛窗内 |
| L78 | **spatial 剩余 bodySmall 欠账**：SkyCanvas 8 处、SpectrumCanvas 1 处、HardwareModelGallery 6 处、TerrainPreview 1 处；StationPanel 2 处属他线脏文件不碰 | `docs/ux-sprint-20261216.md` X4 节 | 欠账 | 画布类随几何重构评估；StationPanel 由持有线处理 |
| L79 | **X0–X11 全部运行验证未跑**：spatial JVM 单测/assembleDebug、desktop 定向 pytest+根 tests A/B+ui_baseline、mobile gen-l10n/analyze/test/iOS 权限弹窗、真机首启欢迎均 `not_verified` | `docs/ux-sprint-20261216.md`；仓库外 `RUNSHEET-20261219-截图录屏执行单.md` 第八章 | **`not_verified`** | 另一台电脑按 RUNSHEET 第八章逐项勾选；任一批红按 commit 回退或保底 `edec2c75` |

**补记（2026-12-16 晚）**：附 AA 的 L76 中「remote sky 私有 _Empty 未换 EmptyState」「过境提醒触觉未接」两项已在本日 `X9 补遗` 落地（`mobile/lib/pages/remote_sky_page.dart`；见 `docs/ux-sprint-20261216.md` X9 补遗节）；L74/L75/L76 其余欠账不变，运行验证仍 `not_verified`。

**补记（2026-12-16 晚·二）**：附 AA 的 L78（spatial 剩余 bodySmall）中 SkyCanvas 8 / SpectrumCanvas 1 / HardwareModelGallery 6 / TerrainPreview 1 共 16 处已收口为 `UiType.Caption`（`docs/ux-sprint-20261216.md` X4 补遗节）；仅余 `StationPanel.kt` 2 处（他线脏文件）。运行验证仍 `not_verified`。 〔证：`ec0b5aef` — `docs/ux-sprint-20261216.md:206` — `X4 补遗`〕

**补记（2026-12-16 晚·三）**：附 AA 的 L74 所列四页（spectrum / recordings / activity_log / spacetime_status）硬编码中文已全部迁入 arb 文案束（见 `docs/ux-sprint-20261216.md` X9 深化一至四节；spectrum 因 6 个 widget 测试无本地化 delegate，保留 Dart 内 zh 兜底常量，en/ja 走 arb）；L75 的 sky_page / tools_catalog 全量 l10n 与散点样式欠账不变。运行验证仍 `not_verified`。

**补记（2026-12-16 晚·四）**：附 AA 的 L75 所列 sky_page / tools_catalog_page 硬编码中文已迁入 arb 文案束（`SkyStrings` / `ToolsCatalogStrings`，见 `docs/ux-sprint-20261216.md` X9 深化五；与 spectrum 同理保留 Dart zh 兜底常量以免破无 delegate 的 widget 测试）；L75 的散点 TextStyle 其余项与所有运行验证仍待另一台电脑。


## 附 AB：常驻在线审计修复与参考项目对照文案批（2026-12-17）

| 编号 | 条目 | 来源线 / 证据 | 现状 | 复跑条件 / 解除条件 |
| --- | --- | --- | --- | --- |
| L80 | **三端常驻在线审计仍有未改项**：spatial 切工作台 Tab 会销毁 SDR 会话、SDR 中途断线不自动重连、退后台即停 SDR、热插拔监听只挂在「系统」页本地设备卡、快速断开→连接 GNSS 的 USB 抢占风险；mobile 无前台服务保活（仅加回前台立即重试与权限被拒回前台重试）；desktop 未知关闭态只在设备重插时重试，无定时重试 | `docs/always-on-20261216.md` 末节；两路只读审计结论（代码引用见该文） | 已修部分仅为静态核对与纯逻辑假对象实跑；未改项等真机/Compose/Qt 行为验证 | 另一台电脑跑 RUNSHEET §九与 spatial 单测/模拟器；按实测再决定是否上 hoist 会话/前台服务 |
| L81 | **参考项目对照文案批运行验证未跑**：三端文案修订、arb 530 键三语、USB GNSS/任务步骤/远程解码/极坐标方位等接入 l10n、定位永久拒绝按钮改「去系统设置」 | `docs/ux-reference-study-20261217.md`；仓库外 `FINAL-STATUS-20261216.md` | `flutter gen-l10n` / analyze / test、Gradle 单测、pytest 全部 `not_verified`；测试断言已按新文案同步（见 HANDOFF 补充） | 另一台电脑先 `flutter gen-l10n` 再 analyze/test（基线只增）；desktop/spatial 按 HANDOFF §三 |
| L82 | **mobile 剩余硬编码面（如实记录）**：`task_template.dart` 模板标题/草稿文本、`help_page.dart`（中文优先豁免）、`camera_capture.dart` 等内部错误文本，以及他线在途文件 `pointing_page.dart`、`device_info_card.dart` 未纳入 | `docs/ux-reference-study-20261217.md` 五节 | 未迁 arb；读数来源后缀已清 | 他线文件收口后再评估；help_page 需全量译文后才可解除豁免 |
| L83 | **Part B 预研全部为合成自检**：PoseTracker v2（准静态）、运动滞后表、双码/共面三码/非共面三码与几何误差敏感度、合成端到端检测→解位姿，均为本机合成数据 | `output/partB_markers/README.md`、`pose_proto_result.txt`、`multi_marker_result.txt`、`e2e_proto_result.txt` | B8-1 真手机夜拍与 B8-4 真机夜测 `not_verified`；合成端到端显示检测角点 ~0.5–0.8 px 系统偏移与高噪声偶发镜像翻转 | 按 README「使用步骤」打印 150 mm 码拍真照片回填；真机用 `rectifiedVSTAccess` 内参重跑 |
| L84 | **参考项目使用边界**：对照的得到大脑/眼镜手机投屏为反编译包（只读字符串/资源），Look4Sat/Notally/gqrx/gpredict/SDR++/Stellarium zh_CN/SatDump 仅观察文案与交互规律 | `docs/ux-reference-study-20261217.md` 一、四节 | 未复制受许可限制代码；反编译仅读取打包后的字符串与资源 | 后续继续遵守同一口径 |
| L85 | **Tripo 4 件生成件已接入但运行时未验**：sdr-host / pluto-sdr / dipole-antenna（12-01 生成，各 50 积分）+ gnss-antenna（12-17 新生成：text_to_model 110 + 低模 30 + 转 USDZ 5 = 145 积分）落在 `spatial/app/src/main/assets/models/tripo/` 并接入 `TripoHardwareCatalog`（「模型」面板可选可预览）；许可状态 `not_verified`；本机 Gradle 单测被既有 Kotlin stdlib 2.2.10 与编译器 2.0.0 元数据冲突挡住（`UsbPermissionGate.kt` 编译失败），PICO 实机/模拟器仍未跑 | `spatial/README.md` 硬件模型演示画廊节；各 `.provenance.json`；`TripoModelAssetTest.kt` | 资产大小/哈希/三角面/内置贴图由脚本与 `kt_balance` 静态核对；未编译通过 | 另一台电脑跑 `gradlew :app:testDebugUnitTest :app:assembleDebug` 与头显预览；对外分发前复核 Tripo 条款 |
| L86 | **手机 SDR 收音/录制/回放仅用合成 rtl_tcp 测试源验证**：2026-12-17 经 adb reverse + 本地 Python 合成 IQ 源（两路 FM 载波）跑通手机端 连接→频谱/瀑布→+100k 调谐→录制 19s WAV→列表出现→点播放（修复 MethodChannel 后台线程闪退后）→「回放中（非实时）」→19s 后自动恢复；本机未识别到真实 RTL-SDR/USB GNSS（rtl_test -t 无设备），真实射频与 USB GNSS 链路仍未验证 | `output/tmp/mock_rtl_tcp.py`；`output/PHONE-SMOKE-20261217.md` | 仅证明 UI/协议/落盘/回放链路；非真实硬件证据 | 接上真实 RTL-SDR/GNSS 后复跑；材料中不得写成真实收音已验证 |
| L87 | **空间端编译/单测已在本机跑通（2026-12-17）**：U1 引入的 usb-serial-for-android 3.12.0 依赖 kotlin-stdlib 2.2.10 而工程 Kotlin 锁 2.0.0 导致元数据不兼容编译失败；Kotlin 插件升至 2.2.10（AGP 8.8.2 / Gradle 8.10.2 不变），并修复 Main.kt 重复/缺失 @Composable 与 ErrorCopy 409 吞掉租约失效分支后，`gradlew :app:testDebugUnitTest :app:assembleDebug --offline` 成功：97 文件 830 测试 0 失败 2 跳过，产出 49.4 MB `app-debug.apk`（sha256 `c22114…`）；PICO 实机/模拟器显示交互仍未验证 | `output/tmp/spatial_full_test_build2.log`；`spatial/README.md` 版本基线；L85 的构建阻塞说明已被本行取代 | 本机实测编译+单测通过；未在 PICO 设备运行 | 另一台电脑/真机装包预览；Tripo 资产对外分发前仍需复核许可条款（L85） |
| L88 | **空间端 release 出包成功但 R8 有 Kotlin 元数据解析告警（未上机）**：2026-12-17 本机 `gradlew :app:assembleRelease --offline` BUILD SUCCESSFUL（2m5s），产出 `spatial/app/build/outputs/apk/release/app-release.apk` 24.0 MB（23,995,825 B，sha256 `066aab48…`，无正式 keystore 时按既有配置回退 debug 签名）；但 R8 记录 961 条 `An error occurred when parsing kotlin metadata`（Kotlin 2.2.10 新于 AGP 8.8.2 自带 R8 支持的 Kotlin 版本），虽非致命，release 包尚未在 PICO 真机/模拟器安装启动验证 | `output/tmp/spatial_release_build.log`；spatial/README.md | 仅证明 release 构建/打包通过；未安装运行，R8 告警对运行时反射/裁剪的影响未验证 | 在 PICO 真机/模拟器装 release 包跑冒烟；若出现类/反射缺失，考虑升级 AGP/R8 或回退 usb-serial 版本；正式分发需正式 keystore |
| L89 | **移动端 release APK 已出包并真机启动验证（合成源范围）**：2026-12-17 本机 `flutter build apk --release` 成功（126.2 s），`mobile/build/app/outputs/flutter-apk/app-release.apk` 59,158,310 B（56.4 MB，sha256 `48bda246…`，无 key.properties 时按配置回退 debug 签名，仅本机试跑）；`adb -s 42684b5d install -r` 覆盖安装成功并启动：天空页在 Celestrak 403 下显示随包离线 TLE 三标签与离线提示、活动日志清空确认可用。未覆盖：真实 RTL-SDR/USB GNSS 硬件、iOS/OTG、正式 keystore 签名；debug 版与 release 版的其余页面仅做前述 smoke | `output/tmp/flutter_release_build.log`；`output/android_smoke/phone_release_sky.png`、`phone_activity_cleared.png` | release 包在本机 Android 15 手机启动并渲染正常；非 PICO 头显证据 | 锁版日若需正式分发，另配正式 keystore；真实硬件链路待接上后复跑 |
| L90 | **空间端改用 Kotlin 2.0.0 + usb-serial-for-android 3.10.0，消除 R8 元数据告警（取代 L87/L88 的临时口径）**：3.11/3.12 依赖 kotlin-stdlib 2.2.10，会与 AGP 8.8.2 自带 R8 冲突（961 条 metadata 解析告警）；改用纯 Java 的 3.10.0 并把 Kotlin 插件回 2.0.0（保留 Main.kt @Composable 与 ErrorCopy/Fc0012 修复）。本机 2026-12-17 实测：`gradlew :app:testDebugUnitTest` 830 测试 0 失败 2 跳过；`assembleDebug` + `assembleRelease --offline` BUILD SUCCESSFUL（2m30s）、0 条 R8 metadata 告警；debug 49,263,711 B（sha256 `67a9798d…`）、release 23,914,578 B（sha256 `3cbcfb27…`，debug 签名回退）。未变：PICO 实机/模拟器显示交互与真实 USB GNSS/SDR 硬件仍未验证 | `output/tmp/spatial_test_usb310.log`、`spatial_builds_usb310.log`；`spatial/README.md` | 本机实测编译+单测+双包通过；未上 PICO | 真机/模拟器安装启动冒烟；对外分发前复核 Tripo 许可 |
| L91 | **移动端 release 缺失 INTERNET 权限已修并真机验证合成源全链路**：`main/AndroidManifest.xml` 原先只有 debug/profile 清单带 INTERNET，release 包连 rtl_tcp 直接中断；主清单补 `<uses-permission android:name="android.permission.INTERNET"/>` 后重建 release（33s，sha256 `11a41b0e…`）。真机（Android 15，adb `42684b5d`）实测（过程中手机系统全局 `restricted_networking_mode=1` 给本应用 UID 下 REJECT_ALL 策略，临时置 0 测试后已恢复为 1；这不是应用缺陷，日后连不上时先查该设置/省流模式）：连接局域网合成 rtl_tcp 源（`mock_rtl_tcp.py` 绑 0.0.0.0，非真实硬件）→ 实时频谱/瀑布 → 录制 17s WAV → 录音列表 → 点播放显示「回放中（非实时）」无崩溃（验证 R8 压缩后 native MethodChannel 修复仍有效）→ 删除确认；测后清空 rtlHost、删除测试录音、停 mock、移除 adb reverse 并重启 | `mobile/android/app/src/main/AndroidManifest.xml`；`output/android_smoke/phone_release_live_connected2.png`、`phone_release_recording.png`、`phone_release_playing.png` | 真机 release 合成源链路通过；非真实射频硬件 | 接上真实 RTL-SDR/GNSS 后复跑；正式分发另配正式 keystore 〔证：`dbde24f2` — `docs/limitations-register.md:1150` — `android.permission.INTERNET`〕 |
| L92 | **移动端范围扫描/固定频点标记/整行点击已真机合成源验证（非真实硬件）**：2026-12-17 release 包（sha256 `f1dae0e2…`）在手机实测：范围扫描对话框默认 143.5–144.5 MHz / 上行 / 驻留 2s / 步进 25 kHz / 门限 -50 dBFS → 开始后 mock 依次收到 setFrequency 143500000→143525000→…→143625000（步进 25 kHz），扫描中进度条与暂停/停止可用，停止后回到范围扫描行；活动日志出现「扫描」条目；固定标记添加后 chip「143.6250 MHz」正常；发现只点「范围扫描 / 收藏当前频点 / 钉住当前频点」文字无响应（仅前置图标可点），已改三行为整行 InkWell 可点，重建 release 后真机点「范围扫描」文字成功打开对话框 〔证：`417e858a` — `mobile/lib/pages/spectrum_page.dart:1608` — `InkWell`〕。扫描命中/活动日志、固定标记、书签、主机与测试数据均已清空；无 crash。未验证：真实硬件扫描/暂停继续全流程、WFM 模式 | `output/android_smoke/phone_rel_scan_dialog3.png`、`phone_rel_scanning2.png`、`phone_rel_pin2.png`、`phone_rel_scan_label_tap.png`；`mobile/lib/pages/spectrum_page.dart` | 真机 release 合成源验证；非真实射频 | 真实硬件复跑；其余控件仅人工点检 |
| L93 | **桌面端 offscreen 启动冒烟通过（非真实显示器/非硬件）**：2026-12-17 本机 `QT_QPA_PLATFORM=offscreen python desktop/main.py`（APPDATA/LOCALAPPDATA 隔离到 `output/tmp/desktop_smoke_profile`）连续运行 25s 由 timeout 结束（exit 124=进程仍存活，无崩溃）；stderr 无 Traceback/Critical/Exception；日志确认首帧渲染（右栏收窄与三栏比例缩放日志）及 `[smoke] 私有模块导入自检 13/13 通过（首帧后延后导入）`；SoapySDR 未安装、USB 无 RTL-SDR 时按预期仅告警不崩溃 〔证：`a7df75b3` — `desktop/main.py:401` — `私有模块导入自检`〕。未验证：真实显示器下的视觉/交互、真实音频输出、真实 SDR/GNSS 硬件 | `output/desktop_startup_offscreen_20261217.log`；`desktop/main.py` | 本机 offscreen 实跑 25s 启动冒烟；非可视/非硬件验证 | 真实桌面会话人工走查；接硬件后复跑 |
| L94 | **移动端 AI 空态「去设置」自动滚到 AI 助手分区已真机 release 验证**：2026-12-17 真机实测 AI 页无 API key 空态点「去设置」原先仅切到设置页顶部，需手动下滑找 API key；修复为 `_openAiSettings`（切设置页 + 递增 `aiFocusTick`），`SettingsPage` 收到新 tick 后对懒加载 ListView 逐步下跳（400px/帧）直到「AI 助手」分区构建，再 `Scrollable.ensureVisible` 平滑滚至视口上部 〔证：`4975727a` — `mobile/lib/app/home_shell.dart:474` — `_openAiSettings`〕。新增 `home_shell_nav_test` 用例（AI 空态去设置后「AI 助手」标题进入视口上部且 `API key` 可见）；home_shell_nav/settings/timing/chat 相关 85 项测试通过，`flutter analyze` 0 warning/0 error；重建 release（sha256 `f6ca219d…`，59,240,254 B）与 debug（`f384cecf…`，192,021,793 B）并真机复验：点「去设置」后设置页直接停在「AI 助手」分区（API key / 模型名 / AI 接管可见），无 crash。未验证：真实 AI 对话（无 API key）、iOS | `output/android_smoke/phone_rel2_ai_to_settings_scroll.png`；`mobile/lib/app/home_shell.dart`、`mobile/lib/pages/settings_page.dart` | 真机 release 实测；合成/交互 UI 验证 | iOS 复跑；配真实 key 后验证对话链路 |
| L95 | **移动端 AI API key 保存/清除（系统安全存储）与工具清单页面真机 release 验证（非真实模型对话）**：2026-12-17 真机 release（sha256 `f6ca219d…`）实测：从 AI 空态点「去设置」自动滚至「AI 助手」分区；在 API key 输入框输入测试值并提交，出现 toast「已保存 API key（仅写入系统安全存储）」，切到 AI 页由空态切为已配置对话界面（新会话空态、任务模板「手机架望远镜/扫频找信号/监听目标频率」、输入框、工具清单入口）；点右上工具图标进入「AI 工具清单」页（只读对照，逐项标「已接入/桌面端提供 移动端未接入」）；清除 key 后出现 toast「已清除 API key」，强制停止并重启 App 后 AI 页仍为无 key 空态（清空在安全存储生效） 〔证：`4975727a` — `mobile/lib/pages/settings_page.dart:1090` — `void _saveApiKey()`〕。全程无 crash；测试 key 已清除，未发起任何真实模型请求。未验证：真实 AI 对话/工具调用（需要有效 API key 与网络）、iOS Keychain | `output/android_smoke/phone_rel3_ai_key_saved_settings.png`、`phone_rel3_ai_chat_ui.png`、`phone_rel3_tools_catalog.png`、`phone_rel3_key_cleared.png`、`phone_rel3_ai_empty_after_clear.png`；`mobile/lib/pages/settings_page.dart` | 真机 release 交互验证；无真实模型请求 | 配有效 key 后验证对话与工具调用；iOS 复跑 |
| L96 | **子代理审计发现的移动端三处诚实/可达性缺陷已修并重建 release（未新增真机场景验证）**：① 天空页指向引导在仰角不可用（pitch=null）时无法判「已对准」，原代码 `aligned` 沿用方位命中导致「已对准 ✓」与「仰角不可用」同时出现 → pitch 空时强制 `aligned=false` 〔证：`d2301697` — `mobile/lib/pages/sky_page.dart:2083` — `aligned = false`〕；② 自动多普勒 Switch 已开启后若条件失效（断连/目标落山）原 `onChanged=null` 无法关闭、1 Hz 闭环仍挂起 → 已开启时始终可关；③ 时空状态「接收目标」带选中目标时未判断 `radioConnected` 就拼 `freqHz`，断连会显示陈旧/默认 144.0000 MHz → 连接后才附加频率（与无目标分支/录音页同口径）。新增 `spacetime_status_test` 用例（未连接目标不显示频率、连接后显示 `ISS · 137.1000 MHz`）；`spacetime_status_test` + `sky_page_test` 20 项通过，`flutter analyze` 0 warning/0 error；重建 release（sha256 `cdacd250…`，59,240,254 B）与 debug（`15bbf839…`，192,021,880 B），真机安装启动回天空页无 crash；`pointing_page_test` 2 项失败为本他线未提交文件既有问题（未触碰）。未验证：上述三处修复的真机专项复现（需断连/遮挡传感器等场景人工复跑） | `output/tmp/flutter_release_build_20261217c.log`、`phone_rel5_sky_after_truth_fix.png`；`mobile/lib/pages/sky_page.dart`、`mobile/lib/pages/spacetime_status.dart`、`mobile/test/spacetime_status_test.dart` | 代码修复 + 单测 + analyze + 重建装机；修复场景未逐项真机复现 | 真机复跑指向引导/断连目标状态/自动多普勒关闭 |
| L97 | **子代理审计发现的聊天重试重复累积半截错误行已修并重建 release**：原 `chat_page._retry` 注释称撤掉错误行存储但只改了 `_messages`；`_finalizeAssistantOnError` 已把出错时的半截 assistant 行 `appendLine` 落盘，重试成功后切会话/重启会同时出现旧半截错误行与新回复。修复：`ChatSessionStore.removeLastAssistantLine(id, tsMs)` 仅当最后一行是 assistant 且时间戳匹配（旧数据 0 兼容）时 removeLast 并落盘，`_retry` 调用它并把 `incomplete` 置 true 后再重跑 〔证：`dc4ca337` — `mobile/lib/services/chat_session_store.dart:296` — `void removeLastAssistantLine`〕。新增 `chat_session_store_test` 用例（时间戳不匹配不撤、匹配则撤回并落盘、最后一行是 user 不误删）；`chat_session_store_test` + `chat_page_test` 30 项通过，`flutter analyze` 0 warning/0 error；重建 release（sha256 `9338f200…`，59,240,254 B）与 debug（`b146a34a…`，192,022,956 B），真机安装启动回无 key 天空页/无 crash（首次安装因 adb 短暂断开失败，重试成功）。未验证：真实模型流中断后的重试持久化真机复现（无有效 API key）；`pointing_page_test` 2 失败仍为他线未提交文件既有问题 | `output/tmp/flutter_release_build_20261217d.log`、`phone_rel6_sky_after_chat_fix.png`；`mobile/lib/pages/chat_page.dart`、`mobile/lib/services/chat_session_store.dart`、`mobile/test/chat_session_store_test.dart` | 代码修复 + 单测 + analyze + 重建装机；真实流中断未真机复现 | 配有效 key 后真机复跑中断重试；他线指向页测试收口 |
| L98 | **移动端范围扫描方向按钮改为三语 l10n（去掉 en/ja 下硬编码「上行/下行」）并重建 release**：子代理审计发现 `spectrum_page` 扫描对话框方向 `SegmentedButton` 直接显示 `ScanDirection.label`（硬编码中文），英文/日文界面仍显中文「上行/下行」。修复：三语 arb 新增 `spectrumScanUp`/`spectrumScanDown`（zh 上行/下行、en Up/Down、ja アップ/ダウン），`SpectrumStrings` 增加 `scanUp/scanDown`，按钮改为按方向取本地化文案〔证：`fe07d8b6` — `mobile/lib/pages/spectrum_page.dart:275` — `scanUp: l10n.spectrumScanUp`〕；普通键 538→540、Dart l10n 引用 599→601。`flutter gen-l10n` rc=0；`spectrum_display_test` + `radio_scan_panel_test` + `l10n_locale_test` 14 项通过，`flutter analyze` 0 warning/0 error；重建 release（sha256 `03a59ca9…`，59,240,254 B）与 debug（`fc11913c…`，192,024,943 B），真机安装启动无 crash。未验证：en/ja 真机界面下打开扫描对话框的目视确认（验证需连接合成源，本轮仅静态/单测覆盖） | `output/tmp/gen_l10n_20261217e.log`、`flutter_release_build_20261217e.log`、`phone_rel7_sky_after_l10n_fix.png`；`mobile/lib/pages/spectrum_page.dart`、`mobile/lib/l10n/app_zh.arb`、`app_en.arb`、`app_ja.arb` | 代码 + gen-l10n + 单测 + analyze + 重建装机；en/ja 扫描弹窗未真机目视 | 切换 English/日本語后连合成源打开范围扫描弹窗目视一次 |
| L99 | **移动端主动 Agent v1：本地值守层与无 API key 简报面板已实现并出包（未真机安装——adb 设备断开）**：按产品设计 Audit 首要机会点，新增不依赖 API key 的本地主动循环——`ProactiveAgentController` 监听 SettingsService/RadioApi/StationController 真实状态，用确定性规则给出可执行建议（已配置 host 但断连→重连；缺本站位置→去设置）；用户点动作才执行；忽略后直到条件先恢复再出现才再次提醒；失败保留真实错误；不伪造状态、不自动发射、不落盘位置 〔证：`dec49ffb` — `mobile/lib/services/proactive_agent.dart:119` — `Future<bool> reconnectReceiver() async`〕。`ProactiveBriefingPanel` 显示本地值守标题、真实观察状态芯片（接收机/本站位置/模型对话配置）与建议卡片（动作/忽略/失败 SnackBar）；`ChatPage` 未配置时展示面板+紧凑配置卡（保留原空态文案），已配置时顶部 compact 面板；HomeShell 创建并注入控制器。l10n 新增 23 键到 zh/en/ja（普通键 540→563、l10n 引用 601→627、涉及文件 25→26），gen-l10n rc0；新增 proactive_agent_test 4 项 + home_shell_nav 用例；home_shell_nav/chat_page/proactive_agent 相关 30 项通过，flutter analyze 0 warning/0 error；重建 release（sha256 `2eec39c6…`，59,256,818 B）与 debug（`8d7e69c2…`，192,047,592 B）。**未验证**：真机安装/界面验证（安装时 adb 42684b5d 已断开，设备列表为空）；LLM 主动规划/过境事件/通知/后台常驻；真实硬件 | `output/tmp/flutter_release_build_20261217g.log`、`artifacts/SHA256SUMS.txt`；`mobile/lib/services/proactive_agent.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/lib/pages/chat_page.dart`、`mobile/lib/app/home_shell.dart` | 代码 + 单测 + analyze + 重建出包；未真机验证，仅确定性本地规则 v1 | 设备重新连接后真机安装截图；后续接过境/信号事件、权限矩阵与设置页 |
| L100 | **AI 默认模型改为 Qwen/Qwen3-8B（8B 级）+ Qwen3 文本模型显式关闭 thinking；真机真实对话首次跑通（低成本约束）**：用户提供 SiliconFlow 凭据并要求只用 ≤8B 模型。默认模型：mobile `AiClient.defaultModel`/`SettingsService kDefaultApiModel` 与 desktop `ai_panel` 兜底模型均改为 `Qwen/Qwen3-8B`（提交 `31497c24`）；成本保护：实测 SiliconFlow `Qwen/Qwen3-8B` 默认开思考时 max_tokens=8 的短回复 completion_tokens=283（reasoning 281），加 `enable_thinking:false` 后 completion_tokens=1（reasoning 0）；mobile `buildRequestJson` 对 `Qwen/Qwen3*` 非 VL 模型下发 `enable_thinking:false`，Python `model_manager.chat/chat_stream` 同样处理（提交 `9d69daea`） 〔证：`9d69daea` — `mobile/lib/services/ai_client.dart:345` — `static bool disableThinkingForModel`〕。真机实测（release sha256 `e25a95ef…`）：手机设置页默认显示 `Qwen/Qwen3-8B`，API key 写入系统安全存储；桌面 `~/.mbdsdr/config.json` 已写入同一模型/端点与凭据（不回显 key）；在手机临时将系统 `restricted_networking_mode` 置 0（该设置=1 会令本应用 DNS 失败；测后已恢复 1）后，发送 `hi` 收到模型中文回复「您好！有什么我可以帮您的吗？」；另观察到一次旧会话重试返回 `<error>{"message": "未提供有效请求内容"}</error>`，随后新消息正常，原因未定位（可能与重试/历史形状有关，保留待查）。测试：mobile `settings_service_test`+`ai_client_test` 61 项通过、`tests/test_ai_default_model.py` 4 项通过，`flutter analyze` 0 warning/0 error；重建 release（59,256,818 B）/debug（192,047,727 B）并装机。未验证：桌面端真实对话 UI 实跑；多次对话/tool-call 真实链路；key 与消耗账单未核对 | `output/android_smoke/phone_rel10_chat_reply4.png`、`phone_rel10_key_saved.png`；`mobile/lib/services/ai_client.dart`、`mobile/lib/services/settings_service.dart`、`desktop/ai_panel.py`、`mbdsdr_ai/model_manager.py` | 移动端真机真实模型单轮对话通过（8B+关思考）；桌面仅配置落盘未实跑 | 核对 SiliconFlow 用量；桌面实跑；定位重试异常 |
| L101 | **移动端设置页新增「主动 Agent」分区与本地值守开关，已真机 release 验证**：`SettingsService.proactiveLocalEnabled`（默认 true，持久化）控制本地规则值守；`ProactiveAgentController.suggestions` 在关闭时为空并暴露 `enabled`；`ProactiveBriefingPanel` 关闭时显示「本地值守已关闭（设置 → 主动 Agent 可开启）」；SettingsPage 在 AI 助手与本站位置之间新增「主动 Agent」分区（本地值守 Switch+说明） 〔证：`bc8ccf60` — `mobile/lib/pages/settings_page.dart:1904` — `l10n.settingsSectionAgent`〕。l10n 新增 4 键（settingsSectionAgent / settingsAgentLocalWatch / settingsAgentLocalWatchHelp / agentLocalDisabled），普通键 563→567、l10n 引用 627→631；新增关闭/重开用例；proactive_agent/settings_service/home_shell_nav 57 项通过，analyze 0 warning/0 error。重建 release（sha256 `6e0408b2…`，59,273,202 B）与 debug（`abaa70f9…`，192,050,946 B），真机安装并截图确认设置页显示「主动 Agent」分区（AI 接管已恢复开启、默认模型 Qwen/Qwen3-8B、本地值守开）；无 crash。未验证：关闭开关后的真机重连/站址提示消失场景仅由 widget 测试覆盖；其余主动事件（过境/信号/通知）未接入 | `output/android_smoke/phone_rel11_settings_agent_section2.png`、`phone_rel11_settings_ai_restored.png`；`mobile/lib/pages/settings_page.dart`、`mobile/lib/services/settings_service.dart`、`mobile/lib/services/proactive_agent.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart` | 代码 + 单测 + analyze + 重建装机截图；仅设置/本地规则层 | 接入过境/信号事件与通知；设置权限矩阵扩展 |
| L102 | **移动端会话删除二次确认与无 key AI 页工具清单入口已实现并重建 release**：按审计 audit-7/8——`chat_page` 新增 `_confirmDeleteSession`：删除前弹 AlertDialog（标题「删除这个会话？」/说明不可撤销/取消/危险色删除），取消保留、确认才 `deleteSession` 〔证：`67729b96` — `mobile/lib/pages/chat_page.dart:263` — `Future<void> _confirmDeleteSession(String id) async`〕；无 key 时紧凑配置卡下方新增「AI 工具清单」TextButton.icon，未配置 key 也可进入 `ToolsCatalogPage` 查看能力与缺口。l10n 新增 chatDeleteConfirmTitle/Body/Action（普通键 567→570、l10n 引用 631→636）；新增 chat_page_test「删除会话先弹确认：取消保留，确认才删除」；chat_page+home_shell_nav 26 项通过、analyze 0 warning/0 error；重建 release（sha256 `972e493d…`，59,273,202 B）与 debug（`1f0d78a5…`，192,052,481 B），真机安装启动无 crash。未验证：真机上手点删除确认/工具清单入口的目视（仅单测覆盖）；其余设置/能力矩阵缺口 | `mobile/lib/pages/chat_page.dart`、`mobile/test/chat_page_test.dart`、`mobile/lib/l10n/app_zh.arb` | 代码 + 单测 + analyze + 重建装机；新交互未逐项真机点检 | 设备上点检删除确认与无 key 工具清单；继续按审计补设置/能力矩阵 |
| L103 | **真机 AI 真实工具调用闭环首次跑通（Qwen/Qwen3-8B，低成本关思考）**：手机 release（sha256 `972e493d…`，`Qwen/Qwen3-8B`、AI 接管开启）发送 「Use the get_status tool to check radio status」；临时将系统 `restricted_networking_mode` 置 0（该设置=1 令本应用 DNS 失败；测后已恢复 1），模型真实调用 `get_status` 工具并基于结果用中文汇总：模式 NFM、增益 20.0 dB（AGC 使能）、采样率 2,048,000 Hz、未录制、音量 100% 未静音、静噪未使能/门限 -50 dBFS/实测 -120 dBFS、未扫描；全程无 crash（截图 `phone_rel13_ai_tool_call3.png`）。Python 侧 `mbdsdr_ai.model_manager.ModelManager.chat_stream`（读本机 `~/.mbdsdr/config.json` 的 Qwen/Qwen3-8B）实测 success=true、completion_tokens=11、reasoning_tokens=0 〔证：`91f36c27` — `mobile/lib/app/ai_tools.dart:539` — `name: 'get_status'`〕。另：旧会话一次重试曾返回 `<error>{"message": "未提供有效请求内容"}</error>`，本次网络恢复后重试同一消息成功，原因未完全定位（疑似瞬态/重试上下文）。未验证：桌面端 AI UI 实跑（仅 ModelManager 后端流式与配置落盘）；多轮写工具/真实硬件动作未执行；账单未核对 | `output/android_smoke/phone_rel13_ai_tool_call3.png`、`phone_rel10_chat_reply4.png`；`mobile/lib/app/ai_tools.dart`、`mobile/lib/services/ai_client.dart`、`mbdsdr_ai/model_manager.py` | 真机真实模型+只读工具调用通过；Python 后端流式通过 | 桌面 UI 实跑；核对用量；定位早期重试错误文案 |
| L104 | **天空页雷达标签加半透明底衬已真机 release 目视确认**：audit-19/26——原标签被空心标记圈/网格线穿过（像删除线）；`compass_dial._paintNavLabels` 与 `_paintSatellites` 在绘制文字前对 `chosen` 矩形（含 pad）画 `bgMain` alpha 0.78 圆角底衬 〔证：`35e547c1` — `mobile/lib/widgets/compass_dial.dart:550` — `void _paintLabelBackground(Canvas canvas, Rect rect)`〕。`sky_polar_test` + `sky_nav_overlay_test` + `sky_layout_small_screen_test` 22 项通过，analyze 0 warning/0 error；重建 release（sha256 `0e7575d9…`，59,273,202 B）与 debug（`1c137be5…`，192,051,384 B），真机安装后天空页截图 `phone_rel14_sky_label_bg.png` 确认标签（GPS BIIF-12 / BEIDOU-3 M3 等）清晰无穿过。边界：底衬仅提升可读性，不改变雷达/过境信息架构与 Stellarium 式交互差距（仍待重做）；未验证其它屏幕机型 | `output/android_smoke/phone_rel14_sky_label_bg.png`；`mobile/lib/widgets/compass_dial.dart` | 代码 + 单测 + analyze + 重建装机截图；仅标签可读性改善 | 按审计重做天空/过境主屏与过境卡 |
| L105 | **主动 Agent 接入真实下一场过境事件并真机验证（本地规则，无需 LLM）**：SkyPage 在几何重算后把最早一场未结束过境经 `onPassesChanged` 推给 `ProactiveAgentController.updateNextPass` 〔证：`8192a1ba` — `mobile/lib/services/proactive_agent.dart:85` — `void updateNextPass(Pass? pass)`〕；规则：站址就绪且过境 15 分钟内升起或正在进行（setTime > now）→ 生成 `pass_<name>_<riseMs>` 建议（action openSky），可忽略、过期自动消失；无站址不提示。ProactiveBriefingPanel 显示真实卫星名/升起本地时刻/最大仰角并提供「去天空页」「忽略」；ChatPage/HomeShell 透传 onOpenSky 与 onPassesChanged；l10n 新增 3 键（普通键 570→573、l10n 引用 636→639）。新增控制器/面板用例（15 分钟内生成、忽略后不提示、过期/null 不提示、卡片显示与回调）；proactive_agent+sky_polar+home_shell_nav 32 项通过、analyze 0 warning/0 error；重建 release（sha256 `c2afa619…`，59,338,738 B）与 debug（`346de931…`，192,056,865 B），真机安装启动后 AI 页真实出现「过境即将开始：DUPLEX 将于 19:01 升起，最高仰角 41°」+去天空页/忽略（截图 `phone_rel15_ai_pass_rule.png`），点「去天空页」成功切到天空页（`phone_rel15_ai_pass_go_sky.png`），无 crash。未验证：过境提醒推送到系统通知/后台常驻（当前仅应用前台运行时用天空页已算出的预测）；多场过境排队；写动作建议 | `output/android_smoke/phone_rel15_ai_pass_rule.png`、`phone_rel15_ai_pass_go_sky.png`；`mobile/lib/services/proactive_agent.dart`、`mobile/lib/pages/sky_page.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart` | 代码 + 单测 + analyze + 真机事件/切页验证；纯本地规则 | 接通知/后台；继续做设置权限矩阵与天空页 Stellarium 式重做 |
| L106 | **过境主动建议新增「捕获到真实下行」一键调谐（仅目录内卫星且接收机已连接）**：`ProactiveAgentController.station` 合并 USB/桌面/手填站址仲裁结果；`canCapturePass` 仅当建议带真实 Pass、`satelliteDownlink(catalogNumber)` 非空、且 `receiverConnected` 时返回 true；`capturePassFor` 调既有 `capturePass(radio, pass, tle: null, station, now)`（一次性多普勒偏置；无 TLE 时按标称下行频率，绝不猜频率） 〔证：`56bf238a` — `mobile/lib/services/proactive_agent.dart:164` — `bool canCapturePass(ProactiveSuggestion s) =>`〕。ProactiveBriefingPanel 过境建议卡增加「捕获」按钮（复用 `skyCapture` 文案），执行后 SnackBar 显示 CaptureApplied.describe() 或 CaptureUnavailable 原因；目录外卫星/未连接不显示捕获按钮。新增测试：ISS(ZARYA) 25544 过境 + 已连接 → 捕获真实调谐 145,800,000 Hz / NFM；proactive_agent_test 8 项通过、analyze 0 warning/0 error。重建 release（sha256 `a506ddaf…`，59,338,738 B）与 debug（`373f65bd…`，192,056,923 B）。未验证：真机过境时实际点捕获调谐（需连接合成 rtl_tcp 源并等/构造告警过境）；多普勒实时跟踪（产品仍明确不做） | `mobile/lib/services/proactive_agent.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/test/proactive_agent_test.dart` | 代码 + 单测 + analyze + 重建；捕获真机场景未实跑 | 接合成源+过境真机复跑捕获；后续做多场过境排队/通知 |
| L107 | **移动端主动 Agent 设置新增过境提醒开关（默认开，关闭后不提示近时过境）并重建 release**：`SettingsService.proactivePassReminders` 默认 true 持久化；`ProactiveAgentController` 的过境规则改为 `settings.proactivePassReminders && stationReady && pass != null`；SettingsPage「主动 Agent」分区新增「过境提醒」Switch + 说明 〔证：`f7cd5d1e` — `mobile/lib/pages/settings_page.dart:1981` — `value: widget.settings.proactivePassReminders`〕。l10n 新增 settingsAgentPassReminders/settingsAgentPassRemindersHelp 三语（普通键 573→575、l10n 引用 640→642）；新增关闭/恢复测试；proactive_agent_test + settings_service_test 49 项通过、analyze 0 warning/0 error；重建 release（sha256 `4d2ed180…`，59,338,738 B）与 debug（`2310f1e9…`，192,059,806 B），真机安装启动回天空页无 crash。未验证：真机目视设置分区新增行/关闭后过境提示消失（仅单测）；通知/后台 | `mobile/lib/services/settings_service.dart`、`mobile/lib/services/proactive_agent.dart`、`mobile/lib/pages/settings_page.dart` | 代码 + 单测 + analyze + 重建装机；新开关未真机目视 | 真机点检过境提醒开关；继续设置权限矩阵/通知 |
| L108 | **主动 Agent 接入真实信号活动事件（新静噪/扫描命中→检测到信号活动→去频谱）**：`ProactiveAgentController` 监听 `SettingsService.activities` 最新条目，仅对控制器构造之后新增的活动触发（旧日志不回溯、不旧事重提）：生成 `signal_<epochMsUtc>_<frequencyHz>` 建议（action openSpectrum，携带频率/模式/电平）；可忽略，新活动到来后重新提醒 〔证：`6ca22cc6` — `mobile/lib/services/proactive_agent.dart:154` — `final ActivityEntry? sig = _latestSignal;`〕。ProactiveBriefingPanel 信号卡显示「检测到信号活动」+ `频率 MHz · 模式 · 电平 dBFS` + 「去频谱/忽略」；ChatPage/HomeShell 透传 onOpenSpectrum 切到频谱页；l10n 新增 3 键（普通键 575→578、l10n 引用 642→645）；新增测试：旧日志不回溯、新活动生成、dismiss、新活动重提醒、卡片显示与回调；proactive_agent+home_shell_nav 23 项通过、analyze 0 warning/0 error。重建 release（sha256 `7c47f61e…`，59,338,738 B）与 debug（`1d66771c…`，192,064,112 B），真机安装启动回天空页无 crash。未验证：真机真实静噪/扫描命中触发信号卡（仅单测，需模拟源+开启静噪/扫描）；多活动合并/去重 | `mobile/lib/services/proactive_agent.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/test/proactive_agent_test.dart` | 代码 + 单测 + analyze + 重建装机；新事件真机触发未跑 | 接合成源开启值守/扫描真机复跑；后续通知/后台与权限矩阵 |
| L109 | **移动端顶栏常驻主动建议提示已实现并重建 release（新图标真机目视未做）**：HomeShell AppBar 在 `_proactiveAgent.suggestions` 非空时显示 `notifications_active_outlined` 铃铛图标（44dp 紧凑样式，避免 360dp 窄屏 AppBar 溢出 4px 问题），tooltip 本地化 `agentPendingTooltip(count)`（「本地值守：N 条建议待处理」），点击切到 AI 值守页（`_index=2`）；无建议时不显示 〔证：`68ef6214` — `mobile/lib/app/home_shell.dart:543` — `icon: const Icon(Icons.notifications_active_outlined),`〕。l10n 新增 agentPendingTooltip（普通键 578→579、引用 645→646）；home_shell_nav_test 新增「有主动建议时顶栏常驻提示图标，点击直达 AI 值守页」用例，home_shell_nav_test 13 项通过、analyze 0 warning/0 error；重建 release（sha256 `75328177…`，59,420,798 B）与 debug（`c4e95cdb…`，192,066,056 B），真机安装启动回天空页无 crash。未验证：真机带建议时顶栏图标目视/点击（仅单测）；通知/后台 | `mobile/lib/app/home_shell.dart`、`mobile/test/home_shell_nav_test.dart`、`mobile/lib/l10n/app_zh.arb` | 代码 + 单测 + analyze + 重建装机；新图标未真机带建议目视 | 真机复跑带建议顶栏图标；继续通知/后台/权限矩阵 |
| L110 | **主动 Agent v2：本次会话留痕 + 分项权限 + 下一事件行（已真机目视）**：`ProactiveAgentController` 新增 `audit`（`ProactiveAuditKind` proposed/accepted/dismissed/succeeded/failed；规则新触发记「已感知并提议」且同条件不重复、忽略/同意/成功/失败均留痕并保留真实错误；上限 30 条、仅本次会话内存；`clearAudit()`）〔证：`a8428aba` — `mobile/lib/services/proactive_agent.dart:116` — `List<ProactiveAuditEntry> get audit =>`〕；`SettingsService` 新增 `proactiveReceiverWatch` / `proactiveSignalReminders`（默认开、持久化）门控重连与信号建议；设置页「主动 Agent」分区新增「接收机断连值守」「信号活动提醒」两开关；面板新增「下一事件：<名> · HH:mm 升起」行（已展示过境建议卡时不重复）与默认折叠的「最近动作（本次会话）」（展开显示 4 条 + 清空；紧凑模式同样保留）。l10n 普通键 580→592（l10n 引用 648→665）；proactive_agent_test 新增 3 组测试本文件 14 项通过，home_shell_nav/chat_page/settings/l10n 共 102 项通过，analyze 0 error/0 warning。重建 release（sha256 `89494043…`，59,437,378 B）真机安装启动：AI 值守页显示「下一事件：POISK · 20:29 升起」+ 接收机未连接建议卡（127.0.0.1:1234）+ 折叠留痕行；展开显示「19:58 · 已感知并提议 · 接收机未连接 / 还没有本站位置/清空」；点忽略后卡片与顶栏铃铛消失并新增「19:59 · 已忽略 · 接收机未连接」；设置页截图可见 4 个开关（本地值守/接收机断连值守/信号活动提醒/过境提醒）；验证后已清空手机上 rtl_tcp 地址。未验证：真机点重连成功/失败留痕（仅单测）、信号开关真机触发 | `mobile/lib/services/proactive_agent.dart`、`mobile/lib/services/settings_service.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/lib/pages/settings_page.dart`、`mobile/test/proactive_agent_test.dart` | 代码 + 单测 + analyze + 重建装机目视（提议/忽略/清空/折叠/设置开关/下一事件） | 真机带建议点重连留痕；后台通知与持久留痕 |
| L111 | **移动端接收机常驻在线（冷启动自动连接已保存 rtl_tcp + 回前台断连立即重试；真机闭环）**：`_HomeShellState` 混入 `WidgetsBindingObserver`，首帧后（`addPostFrameCallback`，避免构建期 `notifyListeners` 撞 Provider `_dirty`）与 `resumed` 时，若 `proactiveReceiverWatch` 开启、`rtlHost` 非空且状态为 disconnected，自动 `radio.connect(host, port)`；连接失败由 RadioController 现有 1s→15s 封顶退避自愈；`dispose` 移除观察者 〔证：`454a19b8` — `mobile/lib/app/home_shell.dart:135` — `void _connectSavedReceiverIfDisconnected() {`〕。`ProactiveAgentController` 重连规则放宽为「非 connected 且非 connecting」：reconnecting 退避期间仍出建议，点「重连接收机」取消退避立即重试 〔证：`454a19b8` — `mobile/lib/services/proactive_agent.dart:178` — `radio.status != ConnectionStatus.connecting) {`〕。l10n `settingsAgentReceiverWatchHelp` 三语更新为自动连接语义（普通键仍 592）。测试：proactive_agent_test 15 项、home_shell_nav_test 30 项、相关 6 文件 113 项通过，analyze 0 error/0 warning。真机 release（sha256 `3d5f9dcb…`，59,437,378 B）+ 合成 rtl_tcp（非真实硬件，adb reverse）：保存 127.0.0.1:1234 后 force-stop 冷启动，零点击 mock 日志 20:11:43 收到 `CONNECT` + setSampleRate 2048000/setGainMode 0/setAgcMode 1/setFrequency 144000000，界面顶栏绿点「rtl_tcp 已连接」、频谱出现真实峰（`phone_rel21_boot_autoconnect.png`）；随后因合成信号过静噪门，AI 值守页真机出现「检测到信号活动 144.0000 MHz · NFM · -11.8 dBFS」卡与顶栏铃铛（`phone_rel21_ai_after_autoconnect.png`，补齐 L108 的真机触发）〔手机截图在 `output/android_smoke/`〕。未验证：回前台（resumed）路径真机（仅代码+单测）、无保存地址/关闭开关的真机不连接、真实 RTL-SDR 硬件、后台/锁屏保持（无前台服务） | `mobile/lib/app/home_shell.dart`、`mobile/lib/services/proactive_agent.dart`、`mobile/test/home_shell_nav_test.dart`、`mobile/test/proactive_agent_test.dart` | 代码 + 单测 + analyze + 真机冷启动自动连接/信号活动卡目视；回前台路径仅单测 | 真机验证回前台立即重试；前台服务/后台保持另行评估 |
| L112 | **天空页过境预测逐条离线降级徽标（离线星历·可能偏差）**：`_NextPassCard`（下一场过境主卡）与 `_PassList` 每条过境行在 `SkyController.usingOfflineTle` 为真时显示琥珀色「离线星历·可能偏差」（下一场卡为图标+徽标；列表行在「预测·SGP4」副标题下加一行徽标；在线预测不显示；仍保留 SGP4 来源后缀）〔证：`f34ef01c` — `mobile/lib/pages/sky_page.dart:2123` — `AppLocalizations.of(context)?.skyPassOfflineBadge ??`〕。调用点以同行合并方式传 `offline: _c.usingOfflineTle`，保持既有行号锚点 524/584/1744 不漂移（verify_claims rc=0）；l10n zh/en/ja 新增 `skyPassOfflineBadge`（普通键 592→593）；sky_page_test 新增离线徽标用例（`_OfflineTleClient`，断言徽标≥2 处且含 SGP4 来源），本文件 10 项通过，analyze 0 error/0 warning。真机 release（sha256 `6c6ee3f6…`，59,437,378 B）在 `restricted_networking_mode=1` 下打开天空页：离线提示条可见；滚动到过境列表，每条（CSS (TIANHE) 多条与 ISS (NAUKA)）副标题显示「离线星历·可能偏差」（`phone_rel22_sky_offline_badge.png`、`phone_rel22_sky_offline_badge2.png`）。未验证：真机下一场过境主卡上的离线徽标目视（在首屏折叠区外，未滚到；由 widget 测试覆盖）、联网正常时徽标不出现真机 | `mobile/lib/pages/sky_page.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_page_test.dart` | 代码 + 单测 + analyze + 重建装机真机列表徽标目视 | 真机联网在线对比；Agent 行动建议引用离线状态要求确认（audit-10 后半） |
| L113 | **过境主动建议引用离线星历状态（离线时建议卡标「离线星历·可能偏差」，audit-10 后半）**：`SkyController/SkyPage.onPassesChanged` 改为 `(Pass? pass, bool offline)`，推送下一场过境时带 `_usingOfflineTle`（清空时 false）；`HomeShell` 行内 lambda 透传（行数不变）；`ProactiveSuggestion.passOffline` + `updateNextPass(pass, {offline})`（同名同仰角同一场但离线/在线变化会刷新）〔证：`f8f826bf` — `mobile/lib/services/proactive_agent.dart:72` — `final Pass? pass; final bool passOffline;`〕；面板过境建议卡在 `passOffline` 时显示琥珀色云图标 +「离线星历·可能偏差」〔证：`f8f826bf` — `mobile/lib/widgets/proactive_briefing_panel.dart:519` — `if (suggestion.passOffline)`〕，动作仍需用户点按；proactive_agent.dart 改动全程行内合并，L110 锚点 :116 与 L111 锚点 :178 不漂移（verify_claims rc=0）；l10n 复用 `skyPassOfflineBadge`（普通键仍 593，l10n 引用 666→667）。proactive_agent_test 新增 passOffline 单元与卡片徽标 widget 测试；proactive_agent_test/sky_page_test/home_shell_nav_test 共 42 项通过，analyze 0 error/0 warning。真机 release（sha256 `ce67048e…`，59,437,378 B，restricted_networking_mode=1 离线星历）：打开天空页算出下一场后切 AI 页，显示「过境即将开始 / POISK 将于 20:29 升起，最高仰角 37°；要打开天空页查看吗？ / 离线星历·可能偏差 / [去天空页][忽略]」（`phone_rel23_ai_pass_offline.png`）。未验证：真机联网在线时不显示徽标；建议卡与过境列表对同场预测的一致性仅单测 | `mobile/lib/pages/sky_page.dart`、`mobile/lib/app/home_shell.dart`、`mobile/lib/services/proactive_agent.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/test/proactive_agent_test.dart` | 代码 + 单测 + analyze + 真机离线过境建议卡目视 | 真机联网态对照；Agent 写动作自动确认分级 |
| L114 | **主动值守系统通知（移动端；真机通知栏目视）**：新增 `ProactiveNotifier` 抽象与 `LocalProactiveNotifier`（flutter_local_notifications 独立渠道 `mbdsdr-agent`「主动值守」，复用 `@drawable/ic_stat_pass`，权限被拒/插件异常返回 false 不假装成功）〔证：`46b44a20` — `mobile/lib/services/proactive_notifier.dart:21` — `class LocalProactiveNotifier implements ProactiveNotifier {`〕；`HomeShell` 监听主动 Agent 建议变化，去抖 600ms 后调用 `_dispatchNotifications()` 把新建议发成系统通知（同一建议只发一次；按「标题+正文」签名去重——天空页重算导致 riseTime 毫秒变化/同一分钟不再重复；内容变化如改端口才再发；缺站址 `openSettings` 只留面板卡不发通知；过境离线时正文附「离线星历·可能偏差」；`dispose` 取消计时器）〔证：`46b44a20` — `mobile/lib/app/home_shell.dart:161` — `void _dispatchNotifications() {`〕。自测发现并已在同笔提交内修复：首版按逐字符输入发通知且同一场过境重复（真机出现 8 条分组通知）→ 改为 600ms 去抖 + 标题/正文签名去重。测试：home_shell_nav_test 新增通知去抖/去重/端口变化再发用例；home_shell_nav_test + proactive_agent_test + chat_page_test 共 48 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `e54cb6fe…`，59,437,378 B）：本机此前未授予通知权限且系统不再弹窗（`requestNotificationsPermission` 返回 false，代码按不可用处理）；以 `pm grant mbdsdr.app android.permission.POST_NOTIFICATIONS` 模拟用户在系统设置中开启后，设置页逐字符输入主机 `127.0.0.1` → 通知栏仅 1 条「MBDSDR · 接收机未连接 / 接收机 127.0.0.1:1234 未连接；要我重新连接吗？」（`phone_rel24_notif_ok.png`）。注意：为清掉测试遗留通知执行了 `adb uninstall`，清空了手机应用数据（API key 已通过设置页重新录入恢复，未写入任何文件；rtlHost 已清空并重启确认 0 条通知）。未验证：应用退后台/锁屏时的系统通知（无前台服务，仅应用存活期间触发）、点击通知直达对应页面（当前仅系统默认启动）、用户首次授权弹窗路径真机（仅代码同款插件调用）、iOS | `mobile/lib/services/proactive_notifier.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/home_shell_nav_test.dart` | 代码 + 单测 + analyze + 真机通知栏目视（1 条、去抖生效）；授权路径用 adb grant 模拟 | 后台/锁屏通知与前台服务另行评估；通知点击深链；首次授权弹窗真机复核 |
| L115 | **点主动值守系统通知直达 AI 值守页（应用存活期间；真机闭环）**：`LocalProactiveNotifier` 新增 `onTap` 回调并在 `initialize` 的 `onDidReceiveNotificationResponse` 中触发 〔证：`322793ff` — `mobile/lib/services/proactive_notifier.dart:122` — `onDidReceiveNotificationResponse: (NotificationResponse response) {`〕；`HomeShell` 注入 `_openAgentWatchTab` 回调（`setState(() => _index = 2)`，切 AI 值守页，见同一提交的 home_shell.dart）。真机 release（sha256 `bf974732…`，59,470,146 B）：设置页输入主机 `127.0.0.1` 触发 1 条通知 → 点通知栏卡片 → 应用回前台并切到 AI 页（底栏 AI 高亮，本地值守面板显示重连建议卡/下一事件/最近动作）（`phone_rel25_notif_before_tap.png`、`phone_rel25_after_notif_tap.png`）。同时更正 L114 记录：上轮通过输入后按返回键保存 API key 实际未提交（`onEditingComplete/onSubmitted` 才落盘），冷启动后 AI 页仍显示未配置；本轮重新录入并按回车触发「已保存 API key」提示，冷启动后本地值守徽标「已配置」确认已持久化（`phone_rel25_key_saved.png`、`phone_rel25_final_clean.png`），随后已清空主机、确认 0 条通知。测试：home_shell_nav_test/proactive_agent_test/chat_page_test 共 48 项通过（未新增回调单测，依赖 analyze + 真机）；analyze 0 error/0 warning；verify_claims rc=0。未验证：进程被杀后从通知冷启动（未做 launch details 深链，仍走默认入口）、锁屏/通知栏展开态点击的其它机型、iOS | `mobile/lib/services/proactive_notifier.dart`、`mobile/lib/app/home_shell.dart` | 代码 + analyze + 现有 48 项测试 + 真机点击通知闭环 | 冷启动 launch details 深链另行评估；补通知点击单测需可注入插件替身 |
| L116 | **桌面侧主动值守规则引擎（内核层，纯 Python 无 Qt；桌面 UI 尚未接线）**：新增 `mbdsdr_ai/proactive_briefing.py`——`ProactiveBriefingEngine` 以注入事件源（`set_receiver`/`set_station_ready`/`update_next_pass`/`observe_activity`）产出四类确定性建议：接收机未连接可重连（connecting 握手期不提示、reconnecting 退避期仍提示）、过境即将开始（15 分钟窗口且未落下，离线星历带 `pass_offline` 且正文附「离线星历·可能偏差」）、缺站址（open_settings，供面板提示）、新到信号活动（同键去重，新事件重提醒）；支持 `dismiss`（条件消失后恢复）、本次会话 `audit`（proposed/dismissed，上限 30，`clear_audit`）、`poll_dicts` JSON 序列化与 `pass_to_briefing` 适配 `sat_passes.SatellitePass`（skyfield Time → Unix 秒）〔证：`6cb7b224` — `mbdsdr_ai/proactive_briefing.py:102` — `class ProactiveBriefingEngine:`〕。本模块不连接设备、不发通知、不落盘；桌面 `main_window.py` 行数冻结未动，尚未把实时事件源/面板/系统通知接入。测试：`mbdsdr_ai/tests/test_proactive_briefing.py` 6 项通过（`python -m pytest mbdsdr_ai/tests/test_proactive_briefing.py -q`，固定时钟、无设备/无网络），覆盖重连四态与分项开关、缺站址忽略-恢复-审计、过境窗口/离线切换/关闭提醒、`pass_to_briefing`、信号活动去重/忽略/新事件、审计上限/清空/JSON 序列化。未验证：桌面运行态接线（事件源来自真实 SDR/GNSS/过境服务）、桌面面板/通知呈现、与移动端规则的逐字一致性仅靠同源设计（未做跨端对拍测试） | `mbdsdr_ai/proactive_briefing.py`、`mbdsdr_ai/tests/test_proactive_briefing.py` | 内核单测通过；未接桌面 UI/事件源 | 桌面事件源适配与面板（避开 main_window 行冻结）；跨端规则对拍 |
| L117 | **移动端回前台立即重试退避重连（真机闭环）**：`RadioController.retryReconnectNow()` 仅在 `reconnecting` 且非用户主动断开（`_userDisconnected=false`）时取消退避计时器并立即执行一次 `_reconnectTick`；已连接/断开态为空操作；`HomeShell` 在 `resumed` 时先调用该方法再走断连自动连接（行内保持行数，不移动既有锚点）〔证：`57a9e362` — `mobile/lib/services/radio_controller.dart:738` — `Future<void> retryReconnectNow() async {`〕。测试：radio_controller_test 新增 2 例（回前台取消退避立即重试成功且已连接空操作；用户主动断开后不重试）；radio_controller_test + home_shell_nav_test 共 65 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `3025201c…`，59,470,146 B，合成 rtl_tcp + adb reverse，非真实硬件）：保存主机 `127.0.0.1` 且 mock 未启动 → 冷启动自动连接失败进入「连接中断，自动重连中」退避（`phone_rel26_reconnecting.png`）；mock 于 20:59:11 LISTEN → 按 HOME 切后台再回前台 → mock 日志 20:59:14 收到 `CONNECT` 并完成 setSampleRate 2048000/setGainMode 0/setAgcMode 1/setFrequency 144000000（早于下一次 15s 定时重试），界面显示「断开」按钮与实时频谱（`phone_rel26_resume_connected.png`）；同时通知栏出现 heads-up「检测到信号活动 144.0000 MHz · NFM · -8.6 dBFS」（L114 系统通知在信号活动场景的又一次真机证据）。验证后已清空主机、移除 reverse、停 mock、恢复 `restricted_networking_mode=1`、确认 0 条通知（`phone_rel26_cleaned.png`）。未验证：真实硬件/真实网络断线回前台、锁屏长时间冻结后的恢复、iOS | `mobile/lib/services/radio_controller.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/radio_controller_test.dart` | 代码 + 单测 + analyze + 合成源真机回前台闭环 | 真实硬件长时后台/锁屏恢复；前台服务另行评估 |
| L118 | **通知点击冷启动直达 AI 值守页（进程被杀后；真机闭环）**：抽出 `ProactiveNotificationHost` 最小宿主接口（`_PluginHost` 包真实插件，测试可注入替身）；`LocalProactiveNotifier.handleLaunchTap()` 初始化插件后查询 `getNotificationAppLaunchDetails()`，仅当 `didNotificationLaunchApp` 为真时触发 `onTap`，且该路径不请求通知权限；`HomeShell` 首帧后调用（`unawaited`），命中即 `setState` 切 AI 值守页 〔证：`0561cc69` — `mobile/lib/services/proactive_notifier.dart:154` — `Future<void> handleLaunchTap() async {`〕。测试：新增 `test/proactive_notifier_test.dart` 3 项（点击回调触发 onTap 且不请求权限；冷启动 launch details 触发且不重复初始化；非通知启动不触发）；与 home_shell_nav_test/proactive_agent_test/radio_controller_test/chat_page_test 共 100 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `0b39e695…`，59,470,146 B）：保存主机 `127.0.0.1` 触发通知 → HOME 切后台并 `am kill mbdsdr.app`（pid 清空、通知保留）→ 展开通知组点单条「过境即将开始 KNACKSAT-2」→ 新 pid 冷启动直接落在 AI 值守页（本地值守「已配置」面板、重连建议卡可见；`phone_rel27_cold_tap_individual.png`）；实测点通知组**汇总卡**为系统默认入口（落频谱页），需展开点单条通知才走本深链（`phone_rel27_shade_before_cold_tap.png`、`phone_rel27_group_expanded.png`）。验证后已清空主机、force-stop 重启，确认 rtl_tcp 未连接/无铃铛/0 条通知（`phone_rel27_cleaned.png`）。未验证：锁屏态点通知、不同 ROM 分组默认行为、iOS | `mobile/lib/services/proactive_notifier.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/proactive_notifier_test.dart`、`mobile/test/home_shell_nav_test.dart` | 代码 + 单测 + analyze + 真机杀进程后通知冷启动闭环 | 锁屏/其它 ROM 通知样式复核；后台常驻另行评估 |
| L119 | **录音页未连接态任务化文案 + 「去连接」入口（audit-3）**：`RadioApi.status == disconnected` 时音频路由状态行不再显示「未连接 · 静噪旁路」术语堆叠，改为「尚未连接接收机：录制前请先连接」+「去连接」按钮（`onOpenConnect` 可选参数，外壳注入 `setState(() => _index = 0)` 切回频谱页连接）；连接中/重连/错误/已连接仍显示「连接态 · 静噪门」；〔证：`bbd679bb` — `mobile/lib/pages/recordings_page.dart:324` — `? l10n.recordingsDisconnectedHint`〕。l10n zh/en/ja 新增 `recordingsDisconnectedHint` / `recordingsGoConnect`（普通键 593→595）；recordings_page_test 新增任务化文案与去连接回调用例，recordings_page_test/home_shell_nav_test/l10n_locale_test 共 31 项通过，analyze 0 error/0 warning，verify_claims rc=0。全量回归（本笔改动前）：`flutter test --concurrency=1` → 940 通过，仅 2 失败（`pointing_page_test.dart` 两例他线既有失败，未触碰）。真机 release（sha256 `f3b01446…`，59,470,146 B）：录音页显示「尚未连接接收机：录制前请先连接」+「去连接」，无「静噪旁路」（`phone_rel28_recordings_disconnected.png`）；点「去连接」切回频谱页（`phone_rel28_after_go_connect.png`）。副产品证据：通知栏拍到离线过境通知正文「KNACKSAT-2 将于 21:18 升起，最高仰角 14°；要打开天空页查看吗？ · 离线星历·可能偏差」（`phone_rel28_shade2.png`，L114 过境离线正文再证）。收尾：force-stop 清空通知并重启，0 条通知、restricted_networking_mode=1、无 adb reverse。未验证：连接中/重连态真机文案、en/ja 真机目视 | `mobile/lib/pages/recordings_page.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/recordings_page_test.dart`、`mobile/lib/l10n/app_zh.arb` | 代码 + 单测 + analyze + 真机文案/去连接目视；全量回归在改动前 940 通过 | 改动后全量复跑；en/ja 目视 |
| L120 | **主动 Agent 设置新增「系统通知」开关（默认开，关闭只留应用内提示与顶栏铃铛）**：`SettingsService.proactiveNotifications` 默认 true 并持久化；`HomeShell` 系统通知派发前检查该开关，关闭时清空已通知签名集合且不调用 notifier（行内合并保持既有 home_shell 行号锚点）；设置页「主动 Agent」分区末尾新增 Switch + 说明〔证：`a881d331` — `mobile/lib/pages/settings_page.dart:1998` — `l10n.settingsAgentNotifications,`〕。l10n zh/en/ja 新增 `settingsAgentNotifications` / `settingsAgentNotificationsHelp`（普通键 595→597）。测试：home_shell_nav_test 新增「关闭开关不发系统通知；重新开启恢复」用例；home_shell_nav_test + settings_service_test + l10n_locale_test 共 62 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `6f6e9af4…`，59,470,146 B）：设置页主动 Agent 分区可见「信号活动提醒 / 过境提醒 / 系统通知（新）」及副文案「新建议出现时发系统通知（应用存活期间）；关闭后只保留应用内提示与顶栏铃铛。」（`phone_rel29_settings_agent_section3.png`）；点系统通知开关切到关闭态（`phone_rel29_notif_switch_off.png`）再点恢复默认开（`phone_rel29_notif_switch_on.png`）。未验证：真机在关闭开关后完整触发一次建议不发通知（由 widget 测试覆盖）；开关持久化重启真机复核 | `mobile/lib/services/settings_service.dart`、`mobile/lib/app/home_shell.dart`、`mobile/lib/pages/settings_page.dart`、`mobile/test/home_shell_nav_test.dart` | 代码 + 单测 + analyze + 真机开关目视 | 关闭态真机触发对照；设置页按意图重排（audit-4）另行推进 |
| L121 | **下一场过境主卡显示目录内卫星真实下行频率与模式（audit-5「听什么频点」）**：`_NextPassCard` 标题行右侧显示「下行 {mhz} MHz · {mode}」（复用既有 `remoteSkyPassDownlink` l10n 键），仅当 `satelliteDownlink(pass.catalogNumber)` 命中目录（目前 ISS 25544 → 145.800 MHz · NFM）才显示，目录外不显示、不猜；初版新增一行导致 800×600 横屏 `_NavSatList` 溢出 15px，改为并入既有标题行不增加卡片高度〔证：`44ac4b80` — `mobile/lib/pages/sky_page.dart:2082` — `'${AppLocalizations.of(context)?.remoteSkyPassDownlink((dl.downlinkHz / 1e6).toStringAsFixed(3)) ?? '下行 ${(dl.downlinkHz / 1e6).toStringAsFixed(3)} MHz'} · ${dl.mode.label}',`〕。l10n 普通键仍 597（复用键；本次调用经 AppLocalizations.of(context)?.，l10n 引用计数仍 680）。sky_page_test 新增「下一场过境主卡显示目录内卫星真实下行频率与模式」用例，本文件 11 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `f57a657f…`，59,470,146 B，离线星历）：滑动到「下一场过境」主卡完整可见「下一场过境 / 下行 145.800 MHz · NFM / ISS (ZARYA) / 22:06 升起 · 最高仰角 37° · 持续 10 分 · 升起方位 259° / ☁ 离线星历·可能偏差」，下方过境列表同场 ISS (ZARYA) 22:06 带「捕获」+「离线星历·可能偏差」，离线提示条与「重试」同屏（`phone_rel30_sky_nextpass_downlink3.png`）——同时补齐 L112「主卡离线徽标真机未目视」的缺口。未验证：非目录卫星（不显示下行）真机对照、en/ja 真机目视 | `mobile/lib/pages/sky_page.dart`、`mobile/test/sky_page_test.dart` | 代码 + 单测 + analyze + 真机主卡下行/离线徽标/列表同屏目视 | 目录扩充与「是否可听可录」更细说明另行评估 |
| L122 | **桌面主动值守接真实 SGP4 过境源（`next_pass_from_tle` → 规则引擎建议）**：新增 `next_pass_from_tle(tle_lines, ground_station, hours, start_unix, now_unix, min_alt)`：调用 `mbdsdr_ai.sat_passes.predict_passes`（真实 skyfield SGP4），经 `pass_to_briefing` 取「最早一场尚未结束（set_unix > now_unix）」的过境；TLE 空/无效或无过境返回 None 不造假；测站可为 `GroundStation` 或鸭子类型（lat_deg/lon_deg/alt_m）；时间可注入便于测试 〔证：`6e479232` — `mbdsdr_ai/proactive_briefing.py:337` — `def next_pass_from_tle(`〕。测试：`mbdsdr_ai/tests/test_proactive_briefing.py` 新增真实 SGP4 集成用例（`sat_tracker._BUILTIN_TLES[0]` + 固定起点 2026-09-25 12:00 UTC：过境字段合法、已结束场次被过滤、空 TLE 返回 None；引擎在升起前 5 分钟且站址就绪时给出 open_sky 建议、缺站址不提示）；`python -m pytest mbdsdr_ai/tests/test_proactive_briefing.py -q` → 7 passed（0.38s）。本封装只做真实过境计算到引擎入参的适配，不发起联网 TLE 拉取、不落盘、不改桌面 UI（`main_window.py` 行数冻结未动）；桌面运行态事件源/面板/通知仍未接线。未验证：桌面进程内实时调用（仅单测调用）；TLE 来源于静态快照（非在线最新）；未做与移动端过境结果逐场对拍 | `mbdsdr_ai/proactive_briefing.py`、`mbdsdr_ai/tests/test_proactive_briefing.py` | 内核单测通过（真实 SGP4）；桌面 UI 未接线 | 桌面事件源适配（SDR/GNSS/过境）与面板；跨端对拍 |
| L123 | **桌面主动值守状态源适配（SDRController / RealGNSSMonitor / TLE+测站 → 引擎）**：新增三个只读适配函数：`receiver_state_from_controller`（`is_connected()` / `sdr_reconnect_status()` → set_receiver 入参：connected / reconnecting（监督器启用且未 stopped）/ disconnected；`configured` 只认调用方非空 host，不猜地址；读状态异常保守按未连接/未配置）；`station_ready_from_sources`（手填优先；否则要求 GNSS 串口在线且 `get_position().source=='real'` 且有经纬度；异常返回 False）；`refresh_engine`（采样上述状态 + 可选 `next_pass` 或 `tle_lines`+`ground_station` 现算 + `offline` → `engine.poll()`；只读不连接设备、不改对象状态）〔证：`0352d7cc` — `mbdsdr_ai/proactive_briefing.py:377` — `def receiver_state_from_controller(`〕。测试：`mbdsdr_ai/tests/test_proactive_briefing.py` 新增 2 项（连接/重连/gave_up/未给 host/异常保守；GNSS 来源就绪与离线透传、gave_up 后仍给人工重连建议），全文件 9 项通过（0.40s）。边界：仅内核适配层（全部使用替身对象单测）；尚未有桌面计时器/面板调用它（`main_window.py` 行数冻结未动），无桌面运行态验证；未验证：真实 SDRController/RealGNSSMonitor 实例（已核对方法名/返回结构：`is_connected`、`sdr_reconnect_status`、`get_position`/`GNSSPosition.source|lat|lon`） | `mbdsdr_ai/proactive_briefing.py`、`mbdsdr_ai/tests/test_proactive_briefing.py` | 内核单测通过；桌面 UI/事件源未接线 | 桌面定时采样与面板/通知接线；真实实例联调 |
| L124 | **英文系统通知开关文案修正（避开授时面板 System 断言冲突）+ 全量回归**：全量 `flutter test --concurrency=1`（改动后）发现新失败 `timing_panel_placement_test.dart`「en locale：时间分区与授时面板显示英文」——`find.textContaining('System')` 期望唯一（UTC 时钟读数「System 13:40:25 UTC」），与 L120 新增英文开关标签「System notifications」冲突（2 个匹配）；将 en `settingsAgentNotifications` 改为「Notification alerts」〔证：`4e61a2d9` — `mobile/lib/l10n/app_en.arb:1151` — `"settingsAgentNotifications": "Notification alerts",`〕，zh/ja 不变。重跑 timing_panel_placement_test/l10n_locale_test/settings_page_*/home_shell_nav_test 共 69 项通过，analyze 0 error/0 warning，verify_claims rc=0。全量回归基线（修正前）：942 通过；失败 2 例 `pointing_page_test.dart`（他线既有）+ 1 例上述英文冲突（本笔已修）。重建 release（sha256 `5b5daa1a…`，59,470,146 B）与 debug（`4ff88404…`，192,100,936 B）；真机未重装（zh 界面无文案变化，仅英文资源修正） | `mobile/lib/l10n/app_en.arb` | 单测 + analyze + verify_claims；全量回归 942 通过（2 例他线）+ 本笔修复 1 例 | 修正后全量复跑；en 真机目视 |
| L125 | **USB GNSS 授权被拒状态行加应用内「重试」按钮**：`UsbGnssStatus.permissionDenied` 时状态行下方显示「重试」（复用 `emptyRetry` 文案）→ 调 `UsbGnssController.onAppResumed()`（清拒绝标记并立即重开串口，等同用户在系统设置允许后返回前台；仍无权限会重新置位并停下，不形成弹窗循环）〔证：`7872c5dc` — `mobile/lib/widgets/usb_gnss_status_line.dart:132` — `if (source.status == UsbGnssStatus.permissionDenied)`〕。测试：`usb_gnss_status_line_test` 授权被拒用例追加断言（出现「重试」、点按后 `port.openCalls` +1、拒绝态文案消失）；本文件 3 项通过，analyze 0 error/0 warning，verify_claims rc=0。另：修正后全量回归 `flutter test --concurrency=1` → **943 通过，仅 2 例 `pointing_page_test.dart` 他线既有失败**（`output/tmp/flutter_test_full_20261217i.log`），确认 L124 英文文案修复后全量恢复。未验证：真机 USB GNSS 授权被拒态目视与重试（本机无 USB GNSS 设备；仅 widget 测试用 FakeUsbSerialPort 覆盖）、真实权限弹窗/系统设置往返 | `mobile/lib/widgets/usb_gnss_status_line.dart`、`mobile/test/usb_gnss_status_line_test.dart` | 代码 + 单测 + analyze + 修正后全量回归 943 通过（2 例他线） | 真机 USB GNSS 授权往返（需硬件）；返回前台自动重试已有 L-e3e2b631 单测 |
| L126 | **桌面主动值守无头快照 CLI（真实 SGP4 + 规则引擎，只读）**：新增 `scripts/proactive_snapshot.py`（不依赖 Qt、不打开主窗、不连接设备）：`build_suggestions` 组合 `ProactiveBriefingEngine` + `next_pass_from_tle`（内置静态 TLE 快照一律按 `offline=True` 标注「离线星历·可能偏差」，不写成实时精密结果）；`--host` 只声明「已配置未连接」，不代表真实设备状态；支持 `--lat/--lon/--alt/--host/--port/--sat/--hours/--at-unix/--json` 〔证：`63cd9680` — `scripts/proactive_snapshot.py:49` — `def build_suggestions(`〕。实跑（本机 Python 3.14 + skyfield 1.54）：无参数 → 仅 `station_missing`（还没有本站位置）；`--lat 40 --lon -100 --host 192.168.1.50 --port 1234 --hours 12 --json` → `reconnect_receiver`「接收机 192.168.1.50:1234 未连接；要我重新连接吗？」；`--lat 40 --lon -100 --at-unix 1790340465 --hours 6 --json` → `pass_NOAA 15_1790340765234`（open_sky：NOAA 15 将于 20:52 升起，最高仰角 25° · 离线星历·可能偏差，`pass_offline=true`）。verify_claims rc=0。边界：脚本无独立单测（由语法门 + 实跑验证）；未接入桌面主窗/托盘；TLE 是静态快照非在线最新；未用真实 SDRController/RealGNSSMonitor 实例联调 | `scripts/proactive_snapshot.py` | 实跑 CLI 输出 JSON 验证 + verify_claims | 接入桌面定时采样/面板；脚本单测；在线 TLE |
| L127 | **补 L126 无头快照 CLI 单测（5 项）**：新增 `mbdsdr_ai/tests/test_proactive_snapshot_cli.py`，用 `importlib` 直接加载 `scripts/proactive_snapshot.py`：缺站址→仅 station_missing；给 host→声明式 reconnect_receiver（host 去空白、坐标就绪不再提示缺站址）；真实 SGP4（NOAA 15 内置快照 + `at_unix=1790340465`）→ open_sky 且 `pass_offline=True`、详情含「离线星历·可能偏差」、`pass_rise_unix > at_unix`；未知卫星→返回「未找到内置 TLE」note 且不产生假过境；`main([...--json])` 输出可被 `json.loads` 解析且含 reconnect_receiver 〔证：`a190e10c` — `mbdsdr_ai/tests/test_proactive_snapshot_cli.py:40` — `def test_pass_suggestion_from_real_sgp4_is_marked_offline():`〕。运行：`python -m pytest mbdsdr_ai/tests/test_proactive_snapshot_cli.py mbdsdr_ai/tests/test_proactive_briefing.py -q` → **14 passed**（0.47s）。不改 APK | `mbdsdr_ai/tests/test_proactive_snapshot_cli.py` | 单测通过（固定时刻、无设备/无网络） | 桌面主窗/托盘接线；在线 TLE |
| L128 | **帮助页新增「主动值守（本地 Agent）」分节（audit-24 帮助文档）**：帮助页新增五条说明与两条 FAQ——它看什么（只读本机真实状态：接收机连接/本站位置/15 分钟内或进行中过境/静噪扫描新信号活动；无需 API key、不联网）、它怎么做（AI 页「本地值守」建议卡、顶栏铃铛、应用存活期间系统通知）、谁说了算（任何动作需点按钮；忽略后同条件不再提示；不自己发射不改频）、在哪关（设置页主动 Agent 五个开关）、离线星历（列表/主卡/建议均标「离线星历·可能偏差」）；FAQ「主动值守会自己调频率或录音吗？」「为什么没收到系统通知？」；同步更新「AI」「设置」两行描述 〔证：`961c0015` — `mobile/lib/pages/help_page.dart:99` — `title: '主动值守（本地 Agent）',`〕。help_and_onboarding_test 分节清单加入新节，本文件 5 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `6fca4262…`，59,470,146 B）：帮助页顶部「AI」行已显示「主动值守（无需 API key 的本地规则提示）+ 对话式操作电台…」（`phone_rel31_help_top.png`）；滚动到「主动值守（本地 Agent）」分节与两条 FAQ 完整可见（`phone_rel31_help_proactive2.png`）。未验证：en/ja 界面（帮助页本为中文版，页顶已声明） | `mobile/lib/pages/help_page.dart`、`mobile/test/help_and_onboarding_test.dart` | 代码 + 单测 + analyze + 真机帮助页目视 | 后续帮助页多语化另行评估 |
| L129 | **天空主视图重做为 Stellarium 风格全天星图 `SkyDome`（反编译学习 base.apk + 参考 Look4Sat 后重做）**：用户指出天空页「一个球顶上画一堆圆圈」既不优美也不科学、全应用无动效；本轮反编译 `D:/mbdsdr/base.apk`（`com.noctuasoftware.stellarium_free` 1.17.0，apktool 资源/smali + Stellarium Web 引擎源码）并对照 `D:/OpATA/参考/Look4Sat`（GPLv3：只借鉴机制/思路，不抄代码）。新增 `mobile/lib/widgets/sky_dome.dart`：球面立体投影 `skyDomeProject/Unproject`、夜空渐层、地平线辉光+地面+四正方位（N 强调）、`stars.bin` 真实星点（视星等→半径/亮度、B−V→黑体近似色、亮星光晕、Ticker 驱动的 60fps 闪烁）、星官连线、银河点云（分桶加法混合）、亮 DSO 小环、真实 SGP4 在视卫星（选中脉冲准星 + ±10 分钟真实轨迹、其余 20 分钟未来弧，标签避让）；手势/动效：拖动环视 + 惯性 fling（520ms decelerate）、双指缩放 FOV 26–140°、点选卫星、回中 420ms easeOutCubic、星图/雷达 360ms 淡入缩放切换；`SkyPage` 默认主视图改为星图，浮层切换条（星图/雷达）不占主视图高度 〔证：`dd25c0d2` — `mobile/lib/widgets/sky_dome.dart:82` — `Offset? skyDomeProject({`〕。测试：新增 `test/sky_dome_test.dart` 5 项（投影方向/±0.2° 往返/星色/真实数据渲染+点选/拖动无异常）；`first_run_success_test` 真星空判据改为 SkyDome（并切雷达复核真实数据）、`sky_layout_small_screen_test` 双模式最小高；相关 27 项通过，analyze 0 error/0 warning。真机 release（sha256 `f3d893a9…`，59,781,542 B）：默认星图渲染真实星表星点/星官/银河/地平线 S（`phone_rel32_sky_dome2.png`）；拖动后 AZ 262° ALT 62° FOV 96° 换区（`phone_rel32_sky_dome_dragged.png`）；点「雷达」切换正常（`phone_rel32_sky_radar_toggle.png`）。l10n 普通键 597→602（+5：skyDomeHint/skyDomeReset/skyViewChart/skyViewRadar/skyDomeAssetUnavailable）。L96/L112/L121 的 sky_page 锚点按 §7.7 重定位（1744→1885、1904→2045、1863→2004）。未做/未验证：太阳/月亮/行星、星座艺术图与西名、搜索与对象信息卡、传感器朝向跟随（手机罗盘驱动视角）、AR 相机透视、真实硬件上帧率实测；星图仅真机目视+单测 | `mobile/lib/widgets/sky_dome.dart`、`mobile/lib/pages/sky_page.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + analyze + 真机星图/拖动/切雷达目视 | 传感器朝向跟随、搜索/信息卡、动效覆盖其它页面、NFC/无感互联 |
| L130 | **动效体系首批：切页淡入 / 顶栏铃铛缩放淡入 / 主动建议卡入场（回应用户「一点动效都没有」）**：`HomeShell` 混入 `SingleTickerProviderStateMixin`，新增 `_switchTab(i)`（相同页不触发）与 240ms `easeOutCubic` 的 `_tabOpacity`（0.72→1.0）；`FadeTransition` 包住 `IndexedStack`（页面状态保持，仅做淡入）；全部 `_index` 切换统一走 `_switchTab`/`_tabFade`；顶栏主动建议铃铛改为 `AnimatedSwitcher`（260ms 淡入 + 0.6→1.0 缩放）；`ProactiveBriefingPanel` 建议卡入场 260ms 上滑 12px + 淡入（`TweenAnimationBuilder`） 〔证：`553555f3` — `mobile/lib/app/home_shell.dart:119` — `void _switchTab(int i) {`〕。测试：`home_shell_nav_test` 新增「切页中间态 opacity<1 且 ≥0.72、300ms 后回 1.0 且 IndexedStack 仍在」断言；home_shell_nav/proactive_agent/sky_dome/first_run_success 共 45 项通过，analyze 0 error/0 warning。真机录屏：`output/android_smoke/phone_rel33_motion_demo.mp4`（9s：启动→天空星图→AI 值守→频谱切换）；home_shell 既有锚点按 §7.7 重定位（114→134、140→160、230→415、297→484）。未做/未验证：其余页面（设置/录音/活动）专项动效、启动闪屏动效、录屏帧级目视检查（仅文件存在与时长确认） | `mobile/lib/app/home_shell.dart`、`mobile/lib/widgets/proactive_briefing_panel.dart`、`mobile/test/home_shell_nav_test.dart` | 代码 + 单测 + analyze + 真机录屏文件 | 传感器朝向跟随、NFC/无感互联、更多页面动效 |
| L131 | **天空星图接入传感器朝向跟随（罗盘航向 + 俯仰，低通平滑；回应用户「这些传感器是白长的呀」）**：`SkyDome` 新增右下「跟随朝向」圆钮（`key: sky-dome-follow`，开启变绿）→ 调用 `_toggleFollow()`：首次开启时自建 `ImuOrientationService`（不进入页面就启动传感器；可注入 `orientationService` 替身测试），订阅 `DeviceOrientation` 取真实航向/俯仰；航向走 α=0.22 最短弧低通、俯仰 α=0.22 平滑；3 秒无数据自动退出并提示「未取到罗盘/姿态」；手指拖动星图或点「回中」即回手动；平放桌面（俯仰为负）时 ALT 下限钳到 0°（地平线居中），上限 82° 〔证：`e890bcd6` — `mobile/lib/widgets/sky_dome.dart:569` — `void _toggleFollow() {`〕。l10n zh/en/ja 新增 `skyDomeFollow` / `skyDomeFollowWaiting` / `skyDomeFollowFailed`（普通键 602→605）。测试：`sky_dome_test` 新增「跟随朝向」用例（假朝向源：等待文案→首拍同步 120°/40°→第二拍低通 160°/33°→拖动退出后后续事件不再影响视角），本文件 6 项通过，analyze 0 error/0 warning，verify_claims rc=0。真机 release（sha256 `bd573ceb…`，59,781,598 B）：点按钮变绿并取到真实姿态；首版平放桌面 ALT -10° 整屏偏地面（`phone_rel34_sky_follow_on.png`）→ 钳到 0° 后 AZ 222° ALT 0° 地平线居中（`phone_rel34_sky_follow_horizon.png`）。未做/未验证：磁偏角修正、校准质量提示、低通参数可调、光线传感器自动夜间模式、AR 相机透视；真机仅目视静态截图（未拍摄转动手机过程录屏） | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart`、`mobile/lib/l10n/app_zh.arb` | 代码 + 单测 + analyze + 真机朝向跟随目视 | 磁偏角/校准提示、光线传感器自动夜间模式、NFC/无感互联 |
| L132 | **局域网无感发现（手机 UDP 广播找电脑，自动填网关地址/端口；回应用户「都得能互联、无感互联」）**：桌面新增 `mbdsdr_ai/lan_discovery.py`（`MBDSDR_DISCOVER_V1` 探针 → JSON 应答 `{"service":"mbdsdr-gateway","version":1,"name":...,"http_port":...,"pair_path":"/pair"}`，**绝不含配对码/token**）；`DeviceGateway` 新增 `discovery_port`/`discovery_name`，仅在 `allow_lan=True` 时随网关启动应答线程、`stop()` 先停发现器，绑定失败不影响 HTTP 网关；手机新增 `mobile/lib/services/lan_discovery.dart`（严格解析器 `parseDiscoveryReply` + `LanDesktopDiscovery` 广播 `255.255.255.255:8772`，2.2s 超时/无网卡/无应答返回空列表、不伪造设备）；设置页「多设备网关」分区新增「发现电脑（局域网）」按钮（`key: settings-gateway-discover`）与结果 `ActionChip`（`书房电脑 · IP:端口`），点选自动填 host/port 并提示配对码仍需输入；l10n zh/en/ja 新增 5 键（普通键 605→610）〔证：`10f72321` — `mobile/lib/pages/settings_page.dart:334` — `Future<void> _discoverDesktop() async {`〕。测试：`mbdsdr_ai/tests/test_lan_discovery.py` 4 项通过（应答无密钥字段/探针严格/回环 UDP 应答并忽略非探针/网关联动启停）；`mobile/test/lan_discovery_test.dart`（解析器 + 回环 UDP 真实收发）与 `settings_page_gateway_test.dart` 新用例（发现→chip→填 host 192.168.1.77/port 8771 且配对码为空）通过，`flutter analyze` 0 error/0 warning。真机 release（sha256 `ccb6a767…`，59,880,054 B，PC 网关绑 10.64.225.87:8771 + 同 Wi-Fi 真机）实测：点按钮出现 chip「书房电脑 · 10.64.225.87:8771」，点选后端口 8771、地址 10.64.225.87、底部提示「已填入 10.64.225.87:8771，请继续输入电脑端的 6 位配对码」（截图 `phone_discover_result.png` / `phone_discover_applied.png`）。未做/未验证：NFC 碰一碰、二维码配对、发现后免输配对码（刻意不传密钥）、跨网段/AP 隔离/防火墙拦截场景、桌面主窗口菜单尚未接入界面（本轮以 `DeviceGateway(...)` 程序方式启动网关）；真机验证后已恢复 `restricted_networking_mode=1` | `mbdsdr_ai/lan_discovery.py`、`mbdsdr_ai/device_gateway.py`、`mobile/lib/services/lan_discovery.dart`、`mobile/lib/pages/settings_page.dart` | 代码 + 单测 + analyze + 真机同 Wi-Fi 发现与自动填值 | NFC/二维码、自动配对、桌面 UI 菜单接线、跨网段 |
| L133 | **NFC 碰一碰读写网关地址（NDEF URI，不含配对码；回应用户「无感互联那个 NFC 呀什么各种这个都运用上」）**：原生 `NfcGatewayBridge.kt`（通道 `mbdsdr/nfc`：`enableReaderMode` flags 15 读 NDEF URI/Text/JSON、写 URI 到 NDEF/NdefFormatable；30s 超时/取消/onPause/onDestroy 清理，结果回主线程；`MainActivity` 接线，清单声明 `android.permission.NFC` + `uses-feature android.hardware.nfc required=false`）；Dart `lib/services/nfc_connect.dart`：纯函数 `parseNfcGatewayUri`（`mbdsdr://gateway?host=&port=[&name=]`、`mbdsdr://connect?...`、`mbdsdr://discover`、兼容纯 JSON；非法 host/端口越界返回 null）、`buildNfcGatewayUri`、`NfcGatewayService`（无原生通道/缺插件如实返回 unavailable）；设置页多设备网关分区新增「NFC 碰一碰读取」（`key: settings-gateway-nfc-read`）与「写入 NFC 标签」（`key: settings-gateway-nfc-write`）按钮与等待文案「请把手机贴近 NFC 标签…」；读到网关地址自动填 host/port（配对码仍手输），读到 `mbdsdr://discover` 直接触发局域网 UDP 发现〔证：`915df6cf` — `mobile/lib/pages/settings_page.dart:367` — `Future<void> _nfcReadGateway() async {`〕。l10n zh/en/ja 新增 9 键（普通键 610→619）；测试：`mobile/test/nfc_connect_test.dart` 9 项（URI/JSON 解析与非法输入/不含配对码/build 互逆/mock 通道 read/write/cancel/无通道 unavailable）、`settings_page_gateway_test.dart` 新增 5 项（读取填值且 token 为空/discover 触发发现/超时/未开启/写入只发 URI 不含 token）全部通过（本文件 46 项），analyze 0 error/0 warning。真机 release（sha256 `a523d370…`，60,027,730 B）实测：点「NFC 碰一碰读取」→ 截屏见等待态 + 按钮禁用/转圈（`phone_nfc_waiting.png`），`dumpsys nfc` 记录 `reader_mode_change mbdsdr.app flags: 15`（23:24:21.535）→ 30s 后 `flags: 0`（23:24:51.605）→ 红色提示「未检测到 NFC 标签（已超时）」（`phone_nfc_timeout3.png`）；手机具备 `android.hardware.nfc/hce` 且 NFC 已开、应用获 `android.permission.NFC`。未做/未验证：**无实体 NFC 标签，贴卡读取与写入标签的数据通路未真机验证**；桌面端写卡/NFC 读卡器未做；手机作为 HCE 卡被另一台手机读取未做；NFC 关闭态提示仅单测覆盖 | `mobile/android/app/src/main/kotlin/mbdsdr/app/NfcGatewayBridge.kt`、`mobile/lib/services/nfc_connect.dart`、`mobile/lib/pages/settings_page.dart` | 原生编译 + 单测 + analyze + 真机读卡模式/等待/超时目视 | 实体标签读/写、HCE、桌面写卡 |
| L134 | **环境光传感器驱动星图夜间模式（<8 lux 红滤色叠加，回差 ≥20 lux 退出；「这些传感器是白长的呀」续）**：原生 `LightSensorBridge.kt`（EventChannel `mbdsdr/light`：`SensorManager.TYPE_LIGHT`，`SENSOR_DELAY_NORMAL`，无传感器 onListen 报 `unavailable` 不伪造读数）；`MainActivity` 接线并销毁清理；Dart `services/light_sensor.dart`（`lux()` 流，测试可注入）；`SkyDome` 挂载时订阅环境光，lux<8 进入夜间模式：叠加半透明红色滤色层（`key: sky-dome-night`，`0x33FF2D2D`）并在左下信息条追加「夜间（环境光）」，`_nightMode ? lux<20 : lux<8` 回差避免闪烁；无传感器/出错静默保持正常亮度〔证：`04345ecf` — `mobile/lib/widgets/sky_dome.dart:505` — `void _startLightWatch() {`〕。l10n zh/en/ja 新增 `skyDomeNightOn`（普通键 619→620）；测试：`sky_dome_test.dart` 新增「环境光夜间模式：暗环境叠加红滤色，回差退出」（假光源 120→无、3→出现+文案、12→保持、30→退出），本文件 7 项通过；analyze 0 error/0 warning。真机 release（sha256 `9ca3e62c…`，60,027,730 B）：**本机（Xiaomi）SensorService 传感器类型列表无 `android.sensor.light`**（`dumpsys sensorservice` 仅 accel/gyro/mag/rotation/pressure/proximity/step 等；logcat 亦见系统应用 `Failed to get default Light Sensor`），故本机通知桥返回 unavailable、不触发夜间叠加；有光线传感器的设备走同一代码路径。未做/未验证：**夜间模式触发未在带光线传感器的真机验证**（仅单测+假光源）；未做手动夜间模式开关/亮度滑杆；回差阈值未经户外实测调参 | `mobile/android/app/src/main/kotlin/mbdsdr/app/LightSensorBridge.kt`、`mobile/lib/services/light_sensor.dart`、`mobile/lib/widgets/sky_dome.dart` | 原生编译 + 单测 + analyze + 真机传感器清单核对 | 带光线传感器真机触发、手动夜间开关 |
| L135 | **星图叠加太阳/月亮月相 + 修复儒略日偏大 1.3 天（科学性与美感：`Sgp4.julianDate` 曾把 `(153m+2)/5` 写成浮点除且漏 −0.5，JD 偏大 1.3 天 → GMST 偏约 100°，星图/卫星方位/过境整体错位）**：`Sgp4.julianDate` 改用 Unix 纪元偏移（与 `julianDateFromUtc` 同式）；新增 `test/sgp4_julian_test.dart` 2 项回归（1970=2440587.5、J2000 正午=2451545.0、GMST 280.46°）；新增 `lib/astro/sun_moon.dart`（太阳 Meeus 25 章低精度、月亮 Schlyter 轨道根数+主要摄动、月相照亮比/盈亏、`sunAltAz/moonAltAz`，诚实标注低精度不支持精密指向）〔证：`0e1c4900` — `mobile/lib/astro/sun_moon.dart:48` — `EquatorialPosition sunEquatorial(double jd) {`〕；SkyDome 投影叠加太阳（暖色辉光+亮盘+「太阳」标签）与月亮（月相盘：双等半径圆错位近似照亮比、盈/亏方向、「月亮 xx%」标签），地平以下不画；l10n zh/en/ja 新增 `skyDomeSun`/`skyDomeMoon`（普通键 620→622）；`light_sensor.dart` 增 `kLightSensorAutoStart`（flutter test 不自动订阅平台通道，测试注入假服务）；`first_run_success_test` 在视卫星搜索改逐分钟扫描（真实过境峰值窗口约 3 分钟，15 分钟步长会漏）。测试：`sun_moon_test` 4 项、`sgp4_julian_test` 2 项、`sky_dome_test` 8 项、`first_run_success_test` 5 项及 coordinates/passes/sky_page/sky_calibration_page/sky_time_scrub/sky_screenshot/sky_transform/milkyway/home_shell_nav/proactive_agent 等相关套件 147 项通过。真机 release（sha256 `21505736…`，60,060,498 B）：在天空页划到西边地平（AZ 257°）首版月亮不可见（旧儒略日把月亮算到地平下 −35°）→ 修复后可见「月亮 54%」月相盘（与低精度计算 54.2% 一致；截图 `phone_sky_moon.png`）。未做/未验证：未与桌面高精度历表逐点比对误差；不含章动/视差/折射；未做行星；太阳仅正午渲染单测（真机为夜间看不到太阳） | `mobile/lib/astro/sgp4.dart`、`mobile/lib/astro/sun_moon.dart`、`mobile/lib/widgets/sky_dome.dart` | 代码 + 单测 + 相关套件 147 项 + 真机月相目视 | 与桌面高精度对比、行星、折射/视差 |
| L136 | **列表入场动效第二批（「你一点动效都没有」续）：活动日志 / 录音列表条目淡入 + 上移错峰**：新增公共组件 `lib/widgets/fade_slide_in.dart`（`AnimationController` 总时长 = delay + 240ms，`Interval(delay/total,1,easeOutCubic)` 淡入 + `Transform.translate` 上移 10px→0；`delay` 按条目 24ms×i 上限 8 实现错峰；`MediaQuery.disableAnimations` 时直接显示；仅首次挂载，不循环、不改布局尺寸）〔证：`af5963da` — `mobile/lib/widgets/fade_slide_in.dart:7` — `class FadeSlideIn extends StatefulWidget {`〕；`ActivityLogPage` ListView 与 `RecordingsPage` `_RecordingList` 条目各包一层（ValueKey 绑定条目身份，删除/重排不串动画）。测试：新增 `fade_slide_in_test.dart` 2 项（延迟保持透明/下移 10px → 中段 0<opacity<1 → 到位 1/0；`disableAnimations` 直接显示）；连同 `activity_log_test`、`recordings_page_test` 共 20 项通过。全量回归（`flutter test --concurrency=1`，日志 `output/tmp/flutter_test_full_20261217j.log`）：975 通过，仅他线 2 个既有 `pointing_page_test` 失败（与上一轮一致）。真机 release（sha256 `aac5eacc…`，60,060,498 B）：点顶栏历史进入活动日志，条目入场录屏 `phone_motion_activity.mp4`（2.79 MB 8s）与截图 `phone_activity_motion.png`（1 条真实值守记录）。未做/未验证：未对设置页全部卡片/帮助页做入场（避免影响现有交互测试）；动效时长/缓动未做逐帧录屏对比；无真机「减弱动态效果」开关实测 | `mobile/lib/widgets/fade_slide_in.dart`、`mobile/lib/pages/activity_log_page.dart`、`mobile/lib/pages/recordings_page.dart` | 代码 + 单测 + 全量回归 975 + 真机录屏 | 更多页面动效、逐帧对比 |
| L137 | **星图叠加亮星名标签（星名层去「无名星点」化）**：`_recomputeAstro` 从 `assets.names`（HIP→星名）取视星等 ≤1.8 且地平上（alt>0）的星，按亮度排序取前 16 颗缓存为 `_starLabels`；build 按界面语言选名（zh/ja 用中文名，其余优先西名 `en`，缺失回退中文）〔证：`5dc26ba6` — `mobile/lib/widgets/sky_dome.dart:2071` — `void _paintStarLabels(`〕；画笔在日月之后、卫星之前以 9.5px 半透明淡蓝小字绘制，复用 `_placeLabelAvoiding` 与已占用矩形避让，放不下就跳过（不叠成一团）；无星名层（`names` 空）时静默不画、不伪造。测试：`sky_dome_test.dart` 新增「亮星名标签：有星名层时传给画笔并按语言取中文/西名」（假星名层：0.1 等星入列、2.5 等暗星被过滤、默认 en 取西名），本文件 9 项通过。真机 release（sha256 `b10a2779…`，60,060,498 B）：默认星图（AZ180/ALT28/FOV96，系统定位站址）可见「轩辕十四、南河三、参宿四、参宿五、毕宿五、参宿二、参宿七、天狼、弧矢七」等中文亮星名（截图 `phone_sky_starnames.png`）。未做/未验证：未做星名点击弹出对象信息卡；未显示星官连线名/星座拉丁名全称；西名路径仅单测 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机目视 | 对象信息卡、星座/星官名层 |
| L138 | **星图点选对象信息卡（亮星 / 太阳 / 月亮，可关闭）**：`_onTapUp` 保持先判在视卫星（命中仍走 `onSelect`），未中则按投影距离挑太阳/月亮（≤24px）或亮星名星（≤20px），点空白清卡；信息卡 `_SkyInfoCard`（`key: sky-dome-info-card`，位于左上、`key: sky-dome-info-close` 关闭）〔证：`b0e6d0b3` — `mobile/lib/widgets/sky_dome.dart:1638` — `class _SkyInfoCard extends StatelessWidget {`〕：星=名称（按语言 zh/en/ja）、视星等、星座 `con`、星官（`asterisms.first`）、高度/方位；月亮=照亮百分比 + 盈/亏 + 高度方位 + 「低精度历表」标注；太阳=高度方位 + 低精度标注；无星名层时星不可点选、不伪造。l10n zh/en/ja 新增 9 键（`skyDomeInfoStarMag/StarCon/StarAsterism/AltAz/MoonPhase/Waxing/Waning/LowPrecision/Close`，普通键 622→631）；`sky_dome_test.dart` 新增「点选亮星弹信息卡：名称/星等/星官/高度方位，可关闭」（中文环境假星名层，用画笔实际星名方位反投影取点，验证卡片字段与关闭），本文件 10 项通过。真机 release（sha256 `8dc6fb4a…`，60,076,882 B）：默认星图点天狼星位弹出「天狼 / 视星等 -1.4 · 星座 CMa · 星官 天狼 · 高度 29° · 方位 173°」+ ✕（截图 `phone_sky_info_card3.png`）；点偏 60px 不弹（阈值生效，前两次试探点未中）。未做/未验证：太阳信息卡已由 L148 时间锁定真机补验（`phone_sky_sun_card3.png`）；月亮信息卡仅代码路径、未真机点按；未做星官连线名；卡片不随视角拖动自动刷新（点选时快照） | `mobile/lib/widgets/sky_dome.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机目视 | 月亮/太阳点按真机、卡片随视角刷新 |
| L139 | **星图叠加五大行星（水星/金星/火星/木星/土星：低精度历表 + 彩色点/名称 + 点选信息卡含距离 AU）**：新增 `lib/astro/planets.dart`（Schlyter 轨道根数 + 开普勒固定点迭代 + 日心→地心黄道直角→赤道；`planetPositions(jd)` 返回五星地心赤道坐标/距离/色，`planetAltAz` 用 `altAzFromDate`；未加木星/土星互摄动与大行星摄动，诚实标注低精度、不用于精密指向）〔证：`1dac9e04` — `mobile/lib/astro/planets.dart:83` — `List<PlanetPosition> planetPositions(double jd) {`〕；`SkyDome._recomputeAstro` 只保留地平上的行星，画笔在亮星名之后绘制彩色点 + 光晕 + 细环 + 名称（zh/en 按语言），`_placeLabelAvoiding` 避让；点选阈值 ≤22px 弹信息卡 kind=planet：名称 / 「距离 {au} AU」/ 高度方位 / 「低精度历表」；l10n zh/en/ja 新增 `skyDomeInfoDistanceAu`（普通键 631→632）。测试：新增 `test/planets_test.dart` 4 项（多日期水星距日 ≤29°、金星 ≤48.5°；木星 2024-12-07 冲日 RA≈75.5°±4 / Dec≈22.4°±3 / 距离 3.9–4.7 AU；五星距离范围与 RA/Dec 合法；地平转换合法且正午不全在地平下）+ `sky_dome_test` 行渲染用例，共 15 项通过。真机 release（sha256 `85d84868…`，60,076,882 B）：天空页划到 AZ106° 可见「木星」「火星」彩色点与名称（`phone_sky_planets2.png`）；点火星星位弹「火星 / 距离 1.03 AU · 高度 27° · 方位 100° · 低精度历表」（`phone_sky_planet_card2.png`）；同位置稍上点中轩辕十四弹其信息卡（`phone_sky_planet_card.png`，星卡真机二验）。未做/未验证：未与桌面高精度星历逐点比对误差；未画行星轨迹/合相；水星/金星/土星真机点按未逐一验证（当夜土星低空、水金在地平下） | `mobile/lib/astro/planets.dart`、`mobile/lib/widgets/sky_dome.dart` | 代码 + 单测 + 真机目视（木星/火星/轩辕十四卡片） | 与桌面高精度比对、行星轨迹 |
| L140 | **星图搜索（亮星名 / 行星 / 月亮 / 太阳 → 聚焦视角并弹对象信息卡）**：SkyDome 右下按钮列顶部新增搜索圆钮（`key: sky-dome-search`）切换搜索面板；面板 `TextField`（`key: sky-dome-search-field`，autofocus）实时匹配 `_starLabels` 中/西名、`_planets` 中/西名、月亮（「月亮/moon」）、太阳（「太阳/sun」），最多 6 个 `ActionChip`（`sky-dome-search-hit-<kind>-<zh>-<en>`），回车取首项；无匹配显示「没有匹配的亮星/行星」；点/回车 `_focusSkyObject`：关面板 → `_animateViewTo(az, alt, 当前 FOV)` 聚焦 → 弹对应信息卡〔证：`883e189b` — `mobile/lib/widgets/sky_dome.dart:979` — `void _focusSkyObject(_SkyInfo info) {`〕；仅搜索当前地平上的对象（与星图/信息卡同一份缓存，不造未出升对象）。l10n zh/en/ja 新增 `skyDomeSearch`/`skyDomeSearchHint`/`skyDomeSearchNoResult`（普通键 632→635）；`sky_dome_test` 新增「搜索亮星：输入名称出结果、点结果聚焦并弹信息卡；无匹配如实提示」用例，本文件 12 项通过。真机 release（sha256 `b290adcb…`，60,109,734 B）：默认星图点搜索输入 `jupiter` → 出「木星」chip（`phone_sky_search_panel.png`，软键盘弹起）→ 回车 → 视角转到 AZ108°/ALT37° 并弹「木星 / 距离 4.79 AU · 高度 37° · 方位 108° · 低精度历表」（`phone_sky_search_jupiter.png`）；同屏可见火星与轩辕十四。未做/未验证：搜索面板打开时略带半透明会与顶部提示条视觉叠加（可读）；搜不到地平下对象为设计；拼音/别名搜索未做；键盘遮挡时结果 chip 在键盘上方可见但未做滚动；原「太阳信息卡点按仍待真机」已由 L148 时间锁定在真机补验（`phone_sky_sun_card3.png`） | `mobile/lib/widgets/sky_dome.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机输入/回车/聚焦/弹卡目视 | 别名/拼音、地平下对象 |
| L141 | **星图昼夜/晨昏天空（按太阳高度插值渐层；星点/银河/星官/星名随日出淡出）**：新增纯函数 `skyDomeBackgroundColors(sunAltDeg)`（夜→晨昏 −14°..+2°→昼 +2°..+12°+，4 段色线性插值）〔证：`4d8dfadb` — `mobile/lib/widgets/sky_dome.dart:46` — `List<Color> skyDomeBackgroundColors(double sunAltDeg) {`〕与 `skyDomeStarVisibilityFactor(sunAltDeg)`（太阳 ≤−6° 为 1、≥+2° 为 0、中间线性）；`_SkyDomePainter` 新增 `sunAltDeg`（来自 `_sunPos?.alt`）：背景渐层改用动态配色，银河点云/星官线/深空环/星点与光晕 alpha 乘 `starVis`（≤0.02 跳过循环），亮星名白天不画；太阳（辉光）/月亮/行星/卫星始终绘制。测试：`sky_dome_test.dart` 新增「天空配色与星点可见度：夜/晨昏/昼三段且随太阳高度单调淡出」（夜首色 0xFF03070F、昼首色 0xFF12335E、晨昏介于且不等、天顶亮度<地平；可见度 −20→1、−6→1、0→0.25、+2→0、+30→0、−10>−2），本文件 13 项通过。真机 release（sha256 `8eded3fc…`，60,109,734 B）：夜间默认星图渲染与上一版一致（`phone_sky_daysky_night.png`）。**边界：昼景/晨昏已由 L142 的 ±12 小时时间预览在真机目视**（正午蓝昼天空 `phone_sky_preview_noon.png`、晨昏 07:07:49 紫蓝渐层+太阳暖晕 `phone_sky_preview_twilight2.png`）；初版仅纯函数+渲染单测；未做日间大气散射/月光照明建模 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机夜间回归 | 昼景/晨昏真机目视、月光照明 |
| L142 | **天空时间预览窗口 ±30 分 → ±12 小时（拖到正午/黄昏看昼景、晨昏、日月行星；也让上一轮昼景/晨昏在真机目视成为可能）**：`SkyController.previewRangeMinutes` 30→720〔证：`e0f130d1` — `mobile/lib/pages/sky_page.dart:378` — `static const double previewRangeMinutes = 720;`〕；滑块改 48 档（30 分钟一档，避免 1440 个刻度糊成一片）；预览徽标由「+N 分」改为按小时/分格式化（`previewSpan`：<60 分→「N 分」、整小时→「N 小时」、其余→「N 小时 M 分」；`skyPreviewPlusSpan/MinusSpan/HourMinute/HourOnly/MinuteOnly` zh/en/ja 新增 5 键，普通键 635→640）；松开仍立刻回实时（`endPreview`）；预览期间 SkyDome 用 `_geometryTime`，太阳高度/星空配色/行星/月亮按预览时刻重算。`sky_time_scrub_test` 夹取测试改为 ±720 分（seek 1000 分 → 720 分），与 `sky_page_test` 共 18 项通过。真机 release（sha256 `3501d3dd…`，60,109,734 B）：天空页按住滑块拖到最右 → 顶栏「12:01:56 预览 +11 小时 30 分」，星图变蓝昼天空：星点/银河/星名淡出，太阳辉光 +「太阳」、水星（紧邻太阳）、金星与导航卫星预测空心圈可见（`phone_sky_preview_noon.png`）；松开自动回实时。未做/未验证：晨昏已补验（+6h30 → 07:07:49 紫蓝晨昏+太阳暖晕，见 L141 注）；预览时未重算 24h 过境表（原设计）；太阳信息卡点按仍待真机（昼景预览时单指按住滑块无法同时点太阳） | `mobile/lib/pages/sky_page.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_time_scrub_test.dart` | 代码 + 单测 + 真机昼景目视 | 晨昏真机目视、昼间太阳信息卡点按 |
| L143 | **低精度历表对照 Skyfield de421 实测（外部基准校验，修正误差标注）**：用桌面 Skyfield 1.54 + `de421.bsp`（`observe(...).apparent()`、`radec(epoch="date")`、`altaz()` 不折折射）在 4 个历元（2024-03-20 12:00、2024-12-07 00:00、2025-06-01 06:00、2026-12-17 16:00 UTC）、测站 lat 43.787/lon 126.629 对照移动端 `sun_moon.dart` / `planets.dart`〔证：`5f909873` — `mobile/lib/astro/sun_moon.dart:48` — `EquatorialPosition sunEquatorial(double jd) {`〕；结果（max|ΔRA|/|ΔDec|/|ΔAz|/|ΔAlt| 度）：太阳 0.004/0.002/0.006/0.004；月亮 0.677/0.617/0.150/0.909；水星 0.192/0.065/0.310/0.124；金星 0.012/0.007/0.007/0.012；火星 0.307/0.104/0.268/0.244；木星 0.078/0.015/0.084/0.048；土星 0.141/0.060/0.053/0.141。据实测更正注释（仅注释不改行为）：`sun_moon.dart` 删去月亮「1–2′ 级」旧说法改为「高度 ≤0.91°、方位 ≤0.15°」；`planets.dart` 写明水/火 0.31°、土 0.14°、木 0.08°；对照脚本 `output/tmp/ephemeris_crosscheck_skyfield.py`、Dart 导出 `output/tmp/bodypos_dart.txt`、报告 `output/EPHEMERIS-CROSSCHECK-20261218.md`。未含章动/视差/折射/行星摄动；月亮 0.9° 误差含低精度公式与未修正视差/折射；结论：星图展示与信息卡足够，不用于精密指向/测控。另将 L141/L142 的「晨昏未真机目视」边界按收尾 55 的真机目视结果更正 | `mobile/lib/astro/sun_moon.dart`、`mobile/lib/astro/planets.dart` | 外部基准对照实测 + 注释更正 + 报告 | 章动/视差/折射、行星摄动、更高精度星辰历表 |
| L144 | **桌面「多设备网关」对话框接入局域网发现提示（L132 后端 → 桌面 UI 前端）**：`DeviceGatewayDialog(__init__)` 新增 `discovery_port: Optional[int] = None` 并透传 `DeviceGateway(..., discovery_port=...)`（测试传 0 取随机端口）；提示文案补「选私有网段地址时同时开启局域网发现（UDP 8772），手机设置里点『发现电脑（局域网）』即可自动填入地址与端口（不含配对码）」；新增 `_lan_discovery_note()`〔证：`977463c5` — `desktop/device_gateway_dialog.py:525` — `def _lan_discovery_note(self) -> str:`〕：启动状态与每 2s 名册刷新状态都按网关真实状态追加——`allow_lan` 且 `gw.discovery.port` 存在→「局域网发现已开启（UDP <真实端口>）…仍需输入配对码」；`allow_lan` 但 `discovery is None`→「局域网发现未启动（UDP 端口绑定失败）：手机可手动填地址，或贴 NFC 标签/写入 NFC 标签」；回环地址不宣称。`tests/test_desktop_device_gateway_dialog.py` 新增 2 用例（非回环 127.0.0.2 + `discovery_port=0`：`gateway.discovery` 非空且端口≠8772、状态栏含「局域网发现已开启」「UDP <port>」「发现电脑（局域网）」「仍需输入配对码」；回环 127.0.0.1：`gateway.discovery is None` 且状态栏不宣称），整文件 `pytest tests/test_desktop_device_gateway_dialog.py -q` **33 passed**（rc=0，日志 `output/tmp/pytest_gateway_dialog_20261218.log`）。`desktop/main_window.py` 保持 18909 行未动；边界：对话框未在真实显示器上人工点击验证（仅 offscreen pytest）；Windows 防火墙/AP 隔离场景未验 | `desktop/device_gateway_dialog.py`、`tests/test_desktop_device_gateway_dialog.py` | 代码 + offscreen pytest 33 项 | 真实显示器点击、防火墙场景 |
| L145 | **底栏/侧栏选中图标弹跳（动效第三批：导航反馈）**：新增公共组件 `NavBounceIcon`〔证：`b15dd202` — `mobile/lib/widgets/nav_bounce_icon.dart:7` — `class NavBounceIcon extends StatefulWidget {`〕——`active` 变 true 时 `AnimationController` 260ms 从 0.80→1.0（`Curves.easeOutBack`）`ScaleTransition`；`MediaQuery.disableAnimations` 时直接返回 `Icon` 不缩放；`active` 从 false→true 重播，true→false 复位。`home_shell.dart`：窄屏 `BottomNavigationBar` 的 `activeIcon` 与宽屏 `NavigationRail` 的 `selectedIcon` 全部改用 `NavBounceIcon`（`key` 带选中状态，选中即重建重播）；底栏在「活动记录」页（不在底栏、占位 index 0）传 `-1`，不弹任何项。测试：新增 `test/nav_bounce_icon_test.dart` 3 项（选中从 <0.95 放大到 1.0；false→true 重播；减弱动态时无 ScaleTransition 图标仍显示），与 `home_shell_nav_test.dart` 共 21 项通过。真机 release（sha256 `2511f535…`，60,109,734 B）：安装后点底栏「天空」正常切页（tab 240ms 淡入 + 图标弹跳），uiautomator 确认 5 个标签正常、无布局异常（`phone_nav_bounce.png`）；弹跳为 260ms 瞬时动效，未做逐帧录屏。未做/未验证：未对弹跳做逐帧录屏；设置/帮助页未另加入场动效（依赖 tab 淡入） | `mobile/lib/widgets/nav_bounce_icon.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/nav_bounce_icon_test.dart` | 代码 + 单测 + 真机切页 | 逐帧录屏、设置/帮助页独立入场 |
| L146 | **星图深空天体（DSO）环可点选弹信息卡**：`_SkyInfo` 增 `sizeArcmin`；`_recomputeAstro` 在构建 `_dsos` 时同步缓存 `_dsoInfos`（az/alt/name/zhName/constellation/magnitude/sizeArcmin，仍只收亮于 8.6 等且地平上的 OpenNGC 对象）；点选顺序保持 卫星→太阳/月亮→行星→亮星名，未中再按 ≤15px 命中 DSO（不破坏原卫星选中）；信息卡新分支 `kind='dso'`〔证：`3c1f0f2d` — `mobile/lib/widgets/sky_dome.dart:1683` — `} else if (info.kind == 'dso') {`〕：名称（zhName 优先，按语言取西名）、视星等、星座、视大小（≥10′ 取整、否则 1 位小数）、高度/方位；l10n zh/en/ja 新增 `skyDomeInfoSizeArcmin`（普通键 640→641）。测试：`sky_dome_test.dart` 新增「点选深空天体环弹信息卡：名称/星等/星座/视大小」（假 DSO 目录 TST1/测试星团 5.8 等 20′，赤道测站春分正午按投影点选→卡片字段→关闭），本文件 14 项通过。真机 release（sha256 `10eb3bb3…`，60,109,734 B）：默认星图点青绿 DSO 环（物理 462,985）弹出「M48 / 视星等 5.8 · 星座 Hya · 视大小 28′ · 高度 38° · 方位 160°」+ ✕（`phone_sky_dso_card.png`）。未做/未验证：DSO 类型缩写未翻译展示；拖尾/椭圆旋臂形状未画（类型着色与角径缩放已由 L153 补上）；其他 DSO 未逐一真机点按 | `mobile/lib/widgets/sky_dome.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机点选 M48 目视 | DSO 类型翻译/形状、多 DSO 点按 |
| L147 | **DSO 信息卡增加本地化类型行（星团/星系/星云/超新星遗迹/双星/星团+星云）**：`_dsoInfos` 记录与 `_SkyInfo.dsoType` 透传 `DsoObject.dsoType`；新增 `_dsoTypeLabel(type, l10n)` 映射 6 种打包目录实际出现类型（cluster/galaxy/nebula/supernova_remnant/double_star/cluster_nebula），未知类型返回空串不硬译〔证：`997e00d4` — `mobile/lib/widgets/sky_dome.dart:245` — `String _dsoTypeLabel(String type, AppLocalizations? l10n) {`〕；`_SkyInfoCard` 的 `kind='dso'` 分支在视星等之前插入类型标签。l10n zh/en/ja 新增 6 键（`skyDsoType*`，普通键 641→647）；`sky_dome_test` DSO 用例改用 `dsoType: 'cluster'` 并断言出现「星团」，本文件 14 项通过。真机 release（sha256 `2ae7732a…`，60,191,654 B）：点 M48 弹「M48 / 星团 · 视星等 5.8 · 星座 Hya · 视大小 28′ · 高度 39° · 方位 163°」（`phone_sky_dso_card2.png`）。未做/未验证：DSO 形状/拖尾仍未画；英文/日文类型标签仅单测级别（未切换语言真机目视）；本轮改动后全量 990 为改动前结果 | `mobile/lib/widgets/sky_dome.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机 M48 类型目视 | DSO 形状、多语言真机目视 |
| L148 | **天空时间预览「锁定时刻」+ 刷新时保留预览时刻几何（并据此真机补验太阳信息卡，闭合 L138 边界）**：`_SkyPageState` 新增 `_previewLocked` 与 `_togglePreviewLock`；`_TimeScrubber` 新增 `locked/previewOffset/onToggleLock`，滑条行新增锁按钮（`key: sky-preview-lock`，lock/lock_open 图标，锁定警示色）——锁定后拖动松手不再 `endPreview`，滑块与「预览 +…」徽标停在预览偏移，可自由点选该时刻的太阳/月亮/行星/亮星/DSO；再点解锁回实时。修复 `_recomputeGeometry`：`_previewOffset != 0` 时 `geomNow = now + previewOffset`〔证：`82e5e7ea` — `mobile/lib/pages/sky_page.dart:738` — `final DateTime geomNow = _previewOffset == Duration.zero`〕，定位/TLE 刷新不再把几何时间拉回实时（真机首次锁定时曾因刷新瞬间变回夜景，点太阳误中 M79，本次修复后静置 3s+ 仍保持昼景）。l10n zh/en/ja 新增 `skyPreviewLock`/`skyPreviewUnlock`（普通键 647→649）；`sky_time_scrub_test` 新增 2 项（锁定时刻：拖滑块松手不回实时、解锁回实时；预览中 refresh 保留偏移与预览时刻几何），本文件 9 项通过。真机 release（sha256 `732923d5…`，60,191,774 B）：锁按钮 → 拖到 +12 小时（13:25:59）→ 静置 3 秒仍蓝昼天空、左侧「月亮 60%」可见（`phone_sky_lock_noon2.png`）→ 点太阳核心（物理 712,1127）弹「太阳 / 高度 18° · 方位 208° · 低精度历表」+ ✕（`phone_sky_sun_card3.png`）。未做/未验证：月亮信息卡已于 L150 真机补验（锁定 +12h 拖到 AZ97 点月盘弹出「月亮 · 照亮 60%（盈）」）；锁定状态下跨过过境时间不重算 24h 过境表（沿用原设计）；上次单指针按住尝试无效已作废 | `mobile/lib/pages/sky_page.dart`、`mobile/lib/l10n/app_zh.arb`、`mobile/test/sky_time_scrub_test.dart` | 代码 + 单测 + 真机锁定预览并点太阳弹卡 | 月亮卡真机点按、锁定态过境表重算 |
| L149 | **修复时间锁定按钮导致矮屏列表溢出（全量回归 o 暴露的新失败）**：全量回归 o 出现第 3 个失败 `sky_page_test`「系统定位：本站坐标标『系统定位』」——`RenderFlex overflowed by 8.0 pixels` in `_NavSatList`（`sky_page.dart:2333`）：`IconButton` 的最小点击尺寸把滑条行抬高，按 800×600 逻辑分辨率的既有测试被挤掉下方列表高度；改为 `Tooltip + InkResponse` 紧凑锁按钮（`key: sky-preview-lock`〔证：`63cbf8f0` — `mobile/lib/pages/sky_page.dart:1741` — `key: const Key('sky-preview-lock'),`〕，图标 16 + 上下 padding 3，高度与既有徽标持平）并把滑条行上下 padding 收紧为 2；行为不变（点按 toggle、锁定警示色）。回归：`flutter test test/sky_page_test.dart test/sky_layout_small_screen_test.dart test/sky_time_scrub_test.dart` **26 项通过**；真机 release（sha256 `1c8b9036…`，60,191,774 B）：紧凑锁按钮可点，锁定后拖到 +12 小时显示警示锁 + 「预览 +12 小时」与预览时间（`row_crop.png`）；L148 的太阳卡真机验证在旧按钮尺寸下完成，逻辑未变。未做/未验证：修复后已由全量回归 p 确认（992 通过）；锁定按钮触控区 22×22 的缺口已由 L152 恢复为 44×44（IconButton + `_NavSatList` 紧凑自适应） | `mobile/lib/pages/sky_page.dart` | 定向 26 项 + 真机点按/拖动 | 修复后全量复跑、触控区放大 |
| L150 | **月亮信息卡真机补验（闭合 L138/L148 最后一个月亮边界；无代码改动）**：沿用 L148 锁定时刻（`63cbf8f0` — `mobile/lib/pages/sky_page.dart:1741` — `key: const Key('sky-preview-lock'),`）锁定 +12 小时（预览时间 13:41:16），从 AZ180° 右划到 AZ97° 把月盘移入视场中心（`手机 MoonPhase` 与低精度历表一致：照亮 60% 盈、az≈101.5 alt≈21），点月盘（物理 563,1083；与土星叠在同一小片区域但点选按最近距离命中月亮）→ 左上弹出「月亮 · 照亮 60%（盈）/ 高度 21° · 方位 101° · 低精度历表」+ ✕（截图 `phone_moon_card.png`，前置视图 `phone_moon_view.png`）。边界：月亮与土星/标签在真机画面重叠（13:41 本地该天区月土相近），标签略有叠字；昼间月盘为等半径错位近似月相（非精确光照模型）；本轮不改代码、未重跑全量（上轮全量 p 992 通过仍对应当前代码 HEAD） | `docs/limitations-register.md`（验证记录） | 真机点按验证（无代码改动） | 月相光照模型精度、月土重叠避让 |
| L151 | **帮助页同步新能力（星图/时间锁定/信息卡、发现电脑、NFC、多设备网关）**：`help_page.dart`「快速开始」第 4 步补「发现电脑（局域网）」自动填地址（只带地址端口）与写/读 NFC 标签（不含配对码，仍需手输 6 位码）；「天空」行描述改为全天星图能力（真实星表/星官连线/银河/亮星名/五大行星/日月月相/亮深空天体；点选星/行星/太阳/月亮/DSO 环看信息卡、可搜索、拖动缩放、时间预览可锁定看昼景/晨昏），保留过境/多普勒/指天说明与「相机图像识别尚未接入」；「每个页面做什么」新增「多设备网关」条目〔证：`c1f3f20e` — `mobile/lib/pages/help_page.dart:70` — `desc: '全天星图：真实星表/星官连线/银河/亮星名/五大行星/日月月相/`〕。测试：`test/help_and_onboarding_test.dart` 5 项通过（含 6 个分区可达与远程天空/过境提醒排障/设备网关关键内容抽查）。锚点 `help_page.dart` 91→99 已重定位；APK 随本批重建（见收尾 73）。未做/未验证：帮助页仍仅中文（原设计，页面顶部有说明）；未做英文/日文帮助翻译 | `mobile/lib/pages/help_page.dart` | 代码 + 单测 | 帮助页多语言 |
| L152 | **锁按钮恢复 44×44 触控目标（_NavSatList 紧凑自适应消化矮屏高度）**：把 L149 的 22×22 紧凑 `InkResponse` 换回 `IconButton`（`constraints: 44×44`、`iconSize: 18`，保留 `key: sky-preview-lock` / tooltip / 锁定警示色）〔证：`e55dd9e8` — `mobile/lib/pages/sky_page.dart:1741` — `key: const Key('sky-preview-lock'),`〕；`_NavSatList` 改用 `LayoutBuilder`：可用高度 <72 时只渲染正文（空态文案包 `SingleChildScrollView`、卫星列表仍 `ListView` 可滚动、不渲染标题与间距），高度充足时保持原标题+内容布局——从根上消化 L148/L149 的矮屏溢出，而不是压小按钮。回归：`flutter test test/sky_page_test.dart test/sky_layout_small_screen_test.dart test/sky_time_scrub_test.dart` **26 项通过**（含 800×600 的「系统定位」用例——上一版 IconButton 曾溢出 8px 的场景）。真机 release（sha256 `9d037320…`，60,191,774 B）：44dp 锁按钮可点，锁定后拖到 +12 小时显示警示锁与「预览 +12 小时」14:01:59（`row_crop44.png` / `row_crop44_locked.png`）；本轮改动后需再跑全量回归 r 确认。未做/验证备注：测试期一次 `input keyevent 4` 误退出 App 落到系统短信界面，截屏已立即删除、未入库未引用；随后 `am start` 重启回 App 完成验证。未做/未验证：高度充足时 _NavSatList 布局与旧版一致（既有测试覆盖）；本轮后全量回归待复跑 | `mobile/lib/pages/sky_page.dart` | 定向 26 项 + 真机 44dp 按钮锁定拖动 | 改动后全量复跑 |
| L153 | **DSO 标记按类型着色 + 角径随视场放大增长（Stellarium 风格符号，不再是统一青环）**：`_DomePoint` 增可选 `dsoType`；`_recomputeAstro` 的 DSO 环缓存改存 `sizeArcmin` 与 `dsoType`（银河点云不受影响）；新增纯函数 `skyDomeDsoRadiusPx(baseRadius, sizeArcmin, domeRadius, fovDeg)`〔证：`5e779ec6` — `mobile/lib/widgets/sky_dome.dart:298` — `double skyDomeDsoRadiusPx({`〕= `max(基础符号半径, f×半角径)`，封顶 14 逻辑像素（默认 FOV 96° 时小目标仍用基础符号，26° 放大时 10° 大目标变大）；画笔 DSO 环按类型着色：cluster 青、galaxy 蓝、nebula 紫（含淡填充）、supernova_remnant 橙红（含淡填充）、double_star 暖黄，未知类型回落青；仍乘 `starVis` 白天淡出。测试：`sky_dome_test` 新增「DSO 标记半径」纯函数测试（1′@FOV96 保持基础、10°@FOV26 大于基础且 ≤14、越放大半径不减），本文件 15 项通过。真机 release（sha256 `751bc574…`，60,191,774 B）：默认星图 DSO 环呈青/蓝/紫等类型色正常渲染、无异常（`phone_sky_dso_colors.png`）。未做/未验证：椭圆轴比/位置角已由 L154 补上；旋臂形状、DSO 名称标签未画 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 真机渲染目视 | 椭圆/旋臂、DSO 标签、全量复跑 |
| L154 | **DSO 椭圆绘制（轴比 + 位置角按天球 PA 投影旋转）**：`_DomePoint` 增 `axisRatio/positionAngleDeg/sizeMinor`，recompute 透传 OpenNGC 的 `axisRatio/positionAngleDeg/sizeMinorArcmin`；画笔对 星系/星云/星团+星云 在轴比（或短轴/长轴比）<0.95 时改用 `canvas.drawOval` 绘制椭圆：位置角已知时取 ±0.5° 步长沿 PA（北起向东：Δalt=δcosPA、Δaz=δsinPA/cos alt）投影到屏幕求旋转角〔证：`0ab6d3a7` — `mobile/lib/widgets/sky_dome.dart:2301` — `canvas.drawOval(`〕，PA 未知取屏幕水平（不臆造角度）；星团/超新星遗迹/双星仍画圆，默认 FOV 下令牌半径仍由 `skyDomeDsoRadiusPx` 决定。测试：`sky_dome_test` DSO 用例新增星系对象（视大小 30′、短轴 12′、轴比 0.4、PA 35）并断言渲染 `takeException()==null`，本文件 15 项通过。未做/未验证：DSO 名称标签已由 L155 补上（FOV≤72° 放大时显示）；旋臂形状未画；椭圆在小尺寸下仅数像素，真机未放大到单星系特写逐像素核对 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 + 渲染无异常 | 旋臂、标签、放大特写目视、全量复跑 |
| L155 | **放大到 FOV≤72° 时显示 DSO 名称标签（默认 96° 全景不堆名字）**：`_DomePoint` 增 `dsoZh/dsoEn`（recompute 传 `zhName` 与目录名）；新增阈值纯函数 `skyDomeShowDsoLabels(fovDeg) => fovDeg <= 72`；画笔在 DSO 标记右侧绘制 9px 半透明标签（`preferEn` 取西名否则中文名、随 `starVis` 淡出、位置 clamp 在画布内，紧贴标记不参与星名避让）〔证：`294a6a38` — `mobile/lib/widgets/sky_dome.dart:2313` — `if (skyDomeShowDsoLabels(fov) && (d.dsoZh.isNotEmpty || d.dsoEn.isNotEmpty)) {`〕。测试：`sky_dome_test` 新增「DSO 名称标签阈值」（96/73 不显示、72/26 显示），本文件 16 项通过。未做/未验证：DSO 标签已由 L156 用 _placeLabelAvoiding 互避（与亮星名仍各自独立，可能相邻）；真机未做双指缩小到 ≤72° 截标签截图 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 | 标签避让、放大真机截图、全量复跑 |
| L156 | **DSO 名称标签互避（_placeLabelAvoiding）**：DSO 绘制循环前维护 `dsoOccupied` 矩形表，标签改用既有 `_placeLabelAvoiding(point, labelWidth, labelHeight, canvasSize, occupied, pad: 2, anchorRadius: r+2)` 找空位〔证：`1812468e` — `mobile/lib/widgets/sky_dome.dart:2328` — `final ({Rect rect, Offset anchor})? placed = _placeLabelAvoiding(`〕，放不下就跳过（不叠成一团）；不改变默认全景（FOV>72° 不显示标签）。测试：`sky_dome_test` 16 项通过；APK 重建 release（`573cf9cb…`，60,257,310 B）/ debug（`09f78411…`，192,265,712 B）。未做/未验证：DSO 标签与亮星名标签仍是两套独立 occupied（跨层可能相邻/重叠）；真机未截放大标签避让截图；本轮后全量回归 v 正在复跑 | `mobile/lib/widgets/sky_dome.dart` | 代码 + 单测 | 跨层标签避让、放大真机截图、全量复跑 |
| L157 | **移动端首跑引导与空态下一步收口**：首跑引导只在频谱页（index 0）挂出，不再挤压天空/过境页；三步文案按真实流程重写（电脑开网关+rtl_tcp/GNSS → 设置里发现电脑或手填 → 回频谱点连接），按钮为主「去设置」/次「去看天空」/文字「知道了」〔证：`3eef9a00` — `mobile/lib/app/home_shell.dart:604` — `final bool showGuide = !settings.firstRunGuideSeen && _index == 0;`〕；频谱页已填主机未连接时给出可点「连接」（`spectrum_page.dart` 使用 `emptyConnect`）；天空页定位空态新增「手动填写坐标」（`sky_page.dart` key `sky-manual-station`）→ `_openStationSettings` 切设置页并懒加载滚到「本站位置」；Chat 空会话 CTA 改为聚焦输入框（`chat_page.dart`，新增 `chatStartTyping`）；各页裸 SnackBar 收口到 `AppToast`（支持 `duration` / `showOn`）。测试：`help_and_onboarding_test` 5 项（含新标题、仅频谱页可见、去看天空后隐藏）、`l10n_locale_test` 同步英文标题；`flutter analyze --no-fatal-infos` 0 error / 0 warning（203 info）；真机 Android 15（`42684b5d`，release `34128c4c…`，60,257,446 B，清数据后首启）：频谱页见新引导（`phone_guide_spectrum.png`）→ 点「知道了」切页再回不再出现（`phone_guide_dismissed_revisit.png`）；天空页无引导且定位空态见「手动填写坐标」（`phone_sky_no_guide_location_empty.png`）→ 点击后设置页滚到「本站位置」（`phone_manual_station_settings.png`）。真机补验（收尾 93，release `842fb3f6…`，Android 15 `42684b5d`，合成 rtl_tcp + adb reverse，非真实硬件）：填 127.0.0.1:1234 连通（mock 日志 05:59:21 收到 CONNECT+setSampleRate/setGainMode/setAgcMode/setFrequency）→ 点主胶囊「断开」进入未连接态，空态显示新增「连接」按钮（`phone_spectrum_disconnected_host.png`）→ 点「连接」重新连通（mock 05:59:52 再次收到 CONNECT+4 条命令；`phone_spectrum_reconnected_via_empty_button.png`、`phone_synthetic_connected.png`）；验后已移除 adb reverse、停合成源、清除主机并重启（`phone_final_clean.png`，restricted_networking_mode 保持 1）。未做/未验证：未逐帧录设置页滚入动画/转场动画；未点「知道了」前切回频谱引导仍会出现（设计如此）；连接验证用合成 rtl_tcp（非真实 RTL-SDR 硬件） | `mobile/lib/app/home_shell.dart`、`mobile/lib/pages/spectrum_page.dart`、`mobile/lib/pages/sky_page.dart`、`mobile/lib/pages/chat_page.dart`、`mobile/lib/widgets/app_toast.dart`、`mobile/lib/widgets/first_run_guide.dart`、l10n ARB | 代码 + 单测 + 真机 | 频谱连接真机点按、全量复跑 |
| L158 | **桌面网关对话框接通头显指令环**：启动网关后把网关 URL 与 operator token 导出到进程 env（`MBDSDR_DEVICE_GATEWAY_URL` / `MBDSDR_HEADSET_OPERATOR_TOKEN` / `MBDSDR_DEVICE_OPERATOR_TOKEN`，不显示在界面、不写日志；停止时只清理值仍等于自己写入的键）〔证：`0790d439` — `desktop/device_gateway_dialog.py:558` — `def _export_headset_runtime(self, gw, url: str) -> None:`〕；新增「头显指令」发送条（`headset.point_target` / `select_site` / `start_pass` / `open_workbench`）与最近指令、最近指向状态行（同进程 `gw.headset_commands.submit` 入队，`recent_pointings` 标新鲜/陈旧）；`HeadsetCommandTools` / `PhoneBridgeTools` 构造时 env 为空则每次请求动态回退读 env（桌面先构造 Agent、后启动网关）。测试：`pytest tests/test_desktop_device_gateway_dialog.py tests/test_headset_command.py -q` 57 passed（新增用例覆盖 env 导出、面板入队、启动时未配置的 Agent 工具经 HTTP+token 入队与 `/pointing` 可读、停止清理 env）；`tests/test_identity_redline.py` 6 passed。未做/未验证：对话框仅 offscreen pytest，未在真实显示器人工点按；头显真机未联调；命令队列仍为进程内存、网关重启会丢 | `desktop/device_gateway_dialog.py`、`mbdsdr_ai/headset_tools.py`、`mbdsdr_ai/phone_bridge_tools.py` | 代码 + 单测 | 真实显示器点按、头显真机联调 |
| L159 | **头显侧局域网发现桌面网关（UDP 8772）**：新增 `LanGatewayDiscovery`（广播 `MBDSDR_DISCOVER_V1` 到 UDP 8772，解析 `mbdsdr-gateway` 应答；与手机/桌面同协议，应答不含配对码/token，只自动填地址与端口）〔证：`61832836` — `spatial/app/src/main/java/com/mbdsdr/spatial/net/LanGatewayDiscovery.kt:64` — `fun discover(`〕；`GatewayController.discoverDesktop()`（`GatewayController.kt`）成功后自动填 host/port 并清旧 token/paired，失败保留原地址并提示；`GatewayPanel` 地址行新增「发现电脑（局域网）」按钮（`GatewayPanel.kt`）。测试：离线 `gradlew testDebugUnitTest --no-daemon --offline`：98 文件 838 测试 0 失败 2 跳过（新增 `LanGatewayDiscoveryTest` 6 项 + `GatewayControllerTest` 2 项）；重建 spatial debug（`3e14631e…`，50,029,048 B）/ release（`18f3e612…`，23,914,578 B）。未做/未验证：未在 PICO 真机/模拟器安装运行；真实局域网双机广播未实测（JVM 用回环 UDP 验证协议端到端，广播目标默认 255.255.255.255） | `spatial/app/src/main/java/com/mbdsdr/spatial/net/LanGatewayDiscovery.kt`、`GatewayController.kt`、`GatewayPanel.kt` | 代码 + JVM 单测 + 构建 | PICO 真机、真实双机广播 |
| L160 | **帮助页 en/ja 全量本地化（不再「仅中文」）**：帮助页全部 71 条文案抽成 `HelpStrings`（zh 内置兜底、en/ja 经 gen-l10n）〔证：`badb8621` — `mobile/lib/pages/help_page.dart:17` — `class HelpStrings {`〕；新增 71 个 `help*` 三语 ARB 键并删除 `helpChineseOnlyNotice` 与「仅中文」提示条；术语列宽 72→96 且可换行以容纳英文长词（Sample rate / Device gateway）。测试：`help_and_onboarding_test` 新增英文界面用例（Help / Quick start，无中文与仅中文提示），与 `l10n_locale_test` 共 12 项通过；`flutter analyze --no-fatal-infos` 0 error / 0 warning（159 info）；ARB 651→721（三语键集相等），Dart l10n 引用 744→815。未做/未验证：日文界面仅靠键集/占位符门禁校验，未新增日文渲染用例；未在真机截图英文/日文帮助页 | `mobile/lib/pages/help_page.dart`、`mobile/lib/l10n/app_{zh,en,ja}.arb`、`mobile/test/help_and_onboarding_test.dart` | 代码 + 单测 | 日文渲染用例、真机英文帮助页截图 |
| L161 | **星图跨层标签共用避让表（DSO 名 / 亮星名 / 行星名 / 卫星标签）**：在 DSO 绘制层前创建 `labelOccupied`，DSO 名先占位，`_paintStarLabels` 与 `_paintPlanets` 改为接收该列表（不再各自新建局部 occupied），卫星标签直接复用同一列表〔证：`098ffe25` — `mobile/lib/widgets/sky_dome.dart:2249` — `final List<Rect> labelOccupied = <Rect>[];`〕；各层绘制顺序、候选位与字号颜色不变，放不下仍跳过。测试：`sky_dome_test` 16 项通过；`flutter analyze --no-fatal-infos` 0 error / 0 warning（159 info）。未做/未验证：太阳/月亮文字（`_paintBodyText` 固定偏移）仍不走该避让器；未在真机放大截图层叠对比图 | `mobile/lib/widgets/sky_dome.dart` | 代码 + 单测 | 日月文字避让、真机层叠截图 |
| L162 | **语言切换提示随新 locale 刷新**：设置页语言 ChoiceChip 在 `setState` 后用 `addPostFrameCallback` 等下一帧 `MaterialApp` 重建、取新 `AppLocalizations` 的 `toastLanguageSaved` 再弹 `AppToast`〔证：`88509bfc` — `mobile/lib/pages/settings_page.dart:2182` — `WidgetsBinding.instance.addPostFrameCallback((_) {`〕；`l10n_locale_test` 新增断言切 English 后显示 `Language switched` 且无「已切换语言」；与 settings 测试合计 51 项通过；analyze 0 error / 0 warning（159 info）。真机补验（收尾 90，release `c657bd50…`）：设置页切 English 后底部 toast 显示 `Language switched`（`phone_settings_en_toast.png`）；切回简体中文后 toast 显示「已切换语言」（`phone_settings_zh_restored.png`，并已停在该中文界面）。未做/未验证：日文界面 toast 未截 | `mobile/lib/pages/settings_page.dart`、`mobile/test/l10n_locale_test.dart` | 代码 + 单测 | 真机语言切换 toast 截图 |
| L163 | **头显指令面板校验/失败提示保留 5 秒**：`DeviceGatewayDialog` 增加 `_command_feedback/_command_feedback_at`，缺参/提交失败经 `_set_command_feedback` 显示，`_update_command_label` 在 5 秒内不被 2 秒名册轮询覆盖；成功入队或停止网关后清空〔证：`c803a329` — `desktop/device_gateway_dialog.py:623` — `def _set_command_feedback(self, message: str) -> None:`〕；pytest 断言空参数 `point_target` 提示后调用 `_refresh_roster()` 仍保留，桌面网关+头显命令 57 passed。未做/未验证：仅 offscreen pytest，未真实显示器人工点按 | `desktop/device_gateway_dialog.py`、`tests/test_desktop_device_gateway_dialog.py` | 代码 + 单测 | 真实显示器点按 |
| L164 | **首跑引导「去设置」直达「多设备网关（配对）」分区**：HomeShell 新增 `_openGatewaySettings`（切设置页并递增 gatewayFocusTick）〔证：`ff963c94` — `mobile/lib/app/home_shell.dart:496` — `void _openGatewaySettings() {`〕；SettingsPage 增加 `gatewayFocusTick`/`_gatewaySectionKey`，三套滚动逻辑合并为 `_scrollToSection`，并在 `initState` 处理非 0 初始 tick（引导切页改变树结构会重建设置页状态，didUpdateWidget 不触发）；测试 `help_and_onboarding_test` 点「去设置」后断言「多设备网关（配对）」标题进入首屏（top<420）且「发现电脑」按钮可见；help/l10n/settings 58 项通过；analyze 0 error / 0 warning（159 info）。真机补验（收尾 91，release `966f4617…`，Android 15 `42684b5d`，pm clear 后首启）：频谱页首跑引导点「去设置」→ 直接落在设置页「多设备网关（配对）」分区（三步配对、发现电脑（局域网）、NFC、配对码输入均首屏可见，`phone_guide_to_gateway_settings.png`；中途系统再次弹定位授权已选「不允许」）；验后回频谱点「知道了」留在频谱空态（`phone_clean_after_gwfocus.png`）。未做/未验证：未逐帧录滚动动画 | `mobile/lib/app/home_shell.dart`、`mobile/lib/pages/settings_page.dart`、`mobile/test/help_and_onboarding_test.dart` | 代码 + 单测 | 真机引导跳转截图 |
| L165 | **远程天空未配对空态新增「去设置」出口**：`RemoteSkyPage` 增加可选 `onOpenSettings`，未配对 `EmptyState` 渲染 `l10n.chatOpenSettings` 按钮，点击先 `maybePop` 退出本页再回调；HomeShell 注入 `_openGatewaySettings`（切设置页并滚到多设备网关分区）〔证：`f915a152` — `mobile/lib/pages/remote_sky_page.dart:514` — `actionLabel: widget.onOpenSettings == null`〕；无回调时保持旧空态（不渲染假按钮）。测试：`remote_sky_page_test` 覆盖无回调无按钮、有回调点「去设置」触发 1 次且不发 `/sky`，同步 home_shell 源码断言；remote_sky/help 27 项通过；analyze 0 error / 0 warning（159 info）。真机补验（收尾 92，release `842fb3f6…`，Android 15 `42684b5d`）：未配对点顶栏云朵 → 远程天空空态显示「尚未配对桌面网关」+说明+「去设置」按钮（`phone_remote_sky_unpaired.png`）；点「去设置」→ 退出本页并落入设置页「多设备网关（配对）」分区（`phone_remote_sky_to_gateway.png`）。未做/未验证：未逐帧录转场动画 | `mobile/lib/pages/remote_sky_page.dart`、`mobile/lib/app/home_shell.dart`、`mobile/test/remote_sky_page_test.dart` | 代码 + 单测 | 真机未配对页截图 |
| L166 | **星图放大到 FOV≤60° 显示中文星官名称**：`SkyDome` 几何重算对每个星官取地平以上成员星的水平坐标单位向量平均方向（跨 0/360° 不失真，≥2 颗可见成员才标注），按成员数排序最多 16 个〔证：`870bcd63` — `mobile/lib/widgets/sky_dome.dart:313` — `bool skyDomeShowAsterismLabels(double fovDeg) => fovDeg <= 60.0;`〕；图标 10px 半透明蓝灰、字距 1.2，与 DSO 名/亮星名/行星名/卫星标签共用 `labelOccupied` 避让表（放不下跳过）；默认 96° 全景不显示。测试：`sky_dome_test` 新增阈值与合成星官传递用例，18 项通过；`flutter analyze --no-fatal-infos` 0 error / 0 warning（163 info）。未做/未验证：仅中文星官名（无拉丁星座名/星座艺术图）；真机未做双指缩小到 ≤60° 的星官名截图（adb 单点输入难注入双指手势） | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 | 真机放大星官名截图、星座拉丁名/艺术图 |
| L167 | **星官英文译名（英文界面星官名称显示英文）**：`Asterism` 新增可选 `enName`，`parseAsterismsJson` 读取数据里的 `en`（274 个星官全有 `en`，缺失回退空串）〔证：`0d52b079` — `mobile/lib/astro/asterism_overlay.dart:202` — `enName: (a['en'] as String?) ?? '',`〕；`sky_dome` 构图时按 locale 选文案（zh/ja 中文，其他 en，空 enName 回退中文），绘制/避让/阈值不变。测试：`asterism_overlay_test` 断言解析与缺失回退；`sky_dome_test` 合成星官 enName 在默认 en 环境期望 `Test Asterism`；29 项通过；analyze 0 error / 0 warning（163 info）。未做/未验证：真机未做英文界面放大星官名截图（双指手势难注入）；日文界面本文案沿用中文星官名 | `mobile/lib/astro/asterism_overlay.dart`、`mobile/lib/widgets/sky_dome.dart`、`mobile/test/asterism_overlay_test.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 | 真机英文星官名截图 |
| L168 | **星图五大行星 ±5 天逐日轨迹弧线**：`SkyDome` 几何重算对 jd±5 天逐日调用 `planetPositions`/`planetAltAz` 采样（每星 11 点，同一地方时刻），`_paintPlanetTrails` 在行星标记前画相邻采样点连线（两端地平以上、投影连续才画；行星色 alpha 0.26×星点可见度，白天淡出）〔证：`d1e2c5d7` — `mobile/lib/widgets/sky_dome.dart:2129` — `void _paintPlanetTrails(`〕；`shouldRepaint` 纳入 planetTrails。测试：`sky_dome_test` 新增「5 条轨迹 × 11 点且经纬有限」用例，sky_dome+planets 23 项通过；analyze 0 error / 0 warning（164 info）。未做/未验证：轨迹沿用低精度行星历表（未含摄动）；真机未目视轨迹弧线/未截图 | `mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_dome_test.dart` | 代码 + 单测 | 真机目视/截图 |
| L169 | **星图几何时刻不再等待 TLE（修复手填站后星图长时间空白）**：`SkyController._recomputeGeometry` 先按站址与时刻设 `_geometryTime` 再判 `_tles`——无 TLE 时仅清空卫星层（可见/过境/选中/多普勒）并通知主动 Agent，不再整张星图空白；`refresh()` 在站址就绪、TLE 拉取前若 `_tles` 为空先算一次几何并 `notifyListeners()`〔证：`49cc2e39` — `mobile/lib/pages/sky_page.dart:741` — `_geometryTime = geomNow;`〕。真机自测（收尾 96 补验前，release `1a9c707c…`，受限网络 `restricted_networking_mode=1`）：手填 40N/116E 后较长等待星图仍只有地平线（`phone_sky_after_update.png`、`phone_station_filled.png`），定位到根因是 `geometryTime` 等 TLE；真机复核（修复后 release）：受限网络 `restricted_networking_mode=1` 下安装修复包并重启，手填 40N/116E 打开天空页 2 秒内即显示完整星图（恒星/银河/五行星/星官连线/DSO 环，`phone_sky_fixed_geotime.png`），TLE 未就绪提示仍在但不再阻塞星图；验后 `pm clear` 并停回频谱空态（`phone_final_clean.png`）。测试：`sky_time_scrub_test` 无 TLE 用例断言 `geometryTime==fixedNow`；sky_page+time_scrub 20 项通过；analyze 0 error / 0 warning（164 info）。未做/未验证：行星轨迹/星官名需双指放大截图（未做，adb 单点难注入双指手势） | `mobile/lib/pages/sky_page.dart`、`mobile/test/sky_time_scrub_test.dart` | 代码 + 单测 | 修复后真机截图 |
| L170 | **有随包离线 TLE 快照时在线等待上限 4s（弱网/离线快速可用离线星历）**：`TleClient` 新增 `offlineFallbackAfter`（默认 4s）〔证：`502fc38d` — `mobile/lib/services/tle_client.dart:56` — `this.offlineFallbackAfter = const Duration(seconds: 4),`〕；仅在提供 `offlineLoader` 时对在线拉取套外层 timeout，超时即返回随包快照并标 `usedOffline`（`lastUpdated` 取快照抓取时间），不再被 15s×多次网络超时拖住卫星/过境首屏；无兜底时仍按原 15s 超时抛 `TleFetchException`。测试：`tle_offline_fallback_test` 新增「网络永久挂起，30ms 上限后快速返回离线快照并标记离线」；tle/tle_freshness/sky_page/sky_time_scrub 合计 35 项通过；analyze 0 error / 0 warning（164 info）。真机验证（收尾 99，release `c946feed` 含本改动，Android 15 `42684b5d`，受限网络 `restricted_networking_mode=1`）：手填 40N/116E 进入天空页约 14s 内（两组 TLE 各 4s 上限）出现离线星历黄条「联网拉取失败，正在使用随包离线星历（2026-12-17 抓取，非实时，过境时刻可能有偏差）」、时间滑条启用（滑块+锁+实时）、轨道数据更新时间可见（`phone_sky_tle_autofetch.png`）；验后 `pm clear` 回频谱空态（`phone_final_clean.png`）。未做/未验证：后台被放弃的在线请求若稍后成功仍可能直接写缓存（仅影响缓存时间，不改变离线标记直到下次刷新）；约 8s（两组串行）才完成过境就绪，未做并行拉取优化 | `mobile/lib/services/tle_client.dart`、`mobile/test/tle_offline_fallback_test.dart` | 代码 + 单测 | 真机离线星历徽标截图 |
| L171 | **站址晚到（先无定位后手填/GNSS/网关）时自动补拉一次 TLE**：首次 `refresh()` 因无站址直接返回不会拉 TLE；用户在设置补填坐标后原先只有几何重算，卫星/过境/时间滑条一直空缺直到手动点刷新（真机发现）。`SkyController._onStationChanged` 在 `station != null && _tles.isEmpty && !_refreshing` 时 `unawaited(refresh())`〔证：`c946feed` — `mobile/lib/pages/sky_page.dart:589` — `unawaited(refresh());`〕；拉取中 `_refreshing` 防重入，站点后续变化只重算几何不重复拉星历。测试：`sky_page_test` 新增「站址晚到自动补拉一次 TLE，卫星/过境就绪」；sky_page+time_scrub 21 项通过；analyze 0 error / 0 warning（164 info）。真机验证见 L170 收尾 99（同一包同一场景：手填站后自动出现离线星历与启用时间滑条）。未做/未验证：未单独测 GNSS/网关来源晚到场景（同一 `_onStationChanged` 通道） | `mobile/lib/pages/sky_page.dart`、`mobile/test/sky_page_test.dart` | 代码 + 单测 + 真机 | GNSS/网关来源晚到场景实测 |
| L172 | **主 TLE 分组就绪即通知 UI（不等 GNSS 导航星历）**：`refresh()` 在主分组 `_recomputeGeometry()` 后立即 `notifyListeners()`，卫星/过境/离线星历徽标/时间滑条提前一个 GNSS 拉取周期（4s 离线兜底或 15s 超时）可见〔证：`c6db84fb` — `mobile/lib/pages/sky_page.dart:714` — `notifyListeners();`〕；GNSS 导航星历仍单独尽力拉取，失败保持空态。测试：`sky_page_test` 新增「主 TLE 就绪即通知 UI（不等 GNSS 导航星历挂起）」；sky_page+time_scrub 22 项通过；analyze 0 error / 0 warning（164 info）。未做/未验证：该时序优化仅单测覆盖，未重新真机计时截图（收尾 99 真机为约 14s 就绪；本改动后主分组约 4s 即可先显示） | `mobile/lib/pages/sky_page.dart`、`mobile/test/sky_page_test.dart` | 代码 + 单测 | 真机计时截图 |
| L173 | **桌面主动值守接线（网关 `/proactive` + 对话框「主动值守」行）**：新增 `mbdsdr_ai/proactive_gateway.py` 把真实 `/status`（站址/接收机/reconnect）与 `/passes`（本地 TLE SGP4 现算，一律标离线星历）快照喂给 `ProactiveBriefingEngine`〔证：`488685cd` — `mbdsdr_ai/proactive_gateway.py:83` — `def build_proactive_payload(`〕；`DeviceGateway.proactive_snapshot()` 与 `GET /proactive`（需已配对设备 token，POST 405，`/health` 列出端点）；`DeviceGatewayDialog` 新增只读「主动值守」行（启动即评估、之后约每 10s 刷新，最多展示 3 条标题，失败如实写失败）。测试：新增 `tests/test_proactive_gateway.py` 8 项（缺站/未连接/重连中/即将过境标离线/已结束与远期不提示/dismiss/HTTP 鉴权/health）；与 proactive_briefing、对话框、头显命令合计 74 passed。未做/未验证：仅在 offscreen pytest/渲染冒烟验证，未在真实显示器人工点按；建议仅展示不自动执行（与移动端同口径）；过境来自本地 TLE 文件一律按离线星历标注（即使文件较新） | `mbdsdr_ai/proactive_gateway.py`、`mbdsdr_ai/device_gateway.py`、`desktop/device_gateway_dialog.py`、`tests/test_proactive_gateway.py` | 代码 + 单测 | 真实显示器点按 |
| L174 | **手机远程天空接入桌面 `/proactive` 只读主动值守建议行**：`DeviceGatewayClient.proactive(token)` 调 `GET /proactive`；`RemoteSkyPage` 进入/刷新/每 30s 拉取并最多展示 3 条「标题（详情）」，空列表写「桌面值守: 当前没有待处理建议」，首次失败写「桌面值守暂不可用」，失败保留上次结果并在行尾标 `未联网·上次结果`（不改写为无建议）〔证：`300196c9` — `mobile/lib/pages/remote_sky_page.dart:287` — `Future<void> _refreshProactive() async {`〕；新增三语键 `remoteSkyProactive`/`remoteSkyProactiveNone`/`remoteSkyProactiveFailed`（ARB 721→724，Dart l10n 引用 816→823）。测试：`remote_sky_page_test` 新增建议展示、空态、失败诚实三用例（22 项通过）；analyze 0 error / 0 warning（164 info）。未做/未验证：真机未与桌面配对后截图建议行（桌面/手机双端联调未在真机做）；建议只读不提供手机端执行按钮（执行需用户在桌面确认） | `mobile/lib/services/device_gateway_client.dart`、`mobile/lib/pages/remote_sky_page.dart`、`mobile/lib/l10n/app_{zh,en,ja}.arb`、`mobile/test/remote_sky_page_test.dart` | 代码 + 单测 | 真机双端联调截图 |
| L175 | **VibeLab 提交 1.0.0：应用名统一 MBDSDR、新几何图标、版本 1.0.0、包名 com.mbdsdr.planetarium、团队名单**：VibeLab 独立提交仓库 `D:/mbdsdr/vibelab-spatial`（GitHub `HaohanHe/mbdsdr-spatial`，public）新增 `vibelab.yaml`（名称/描述/标签/素材/版本/构建信息）与 `/assets/` 忽略项；`app_name` 由「MBDSDR 空间观测台」统一为 `MBDSDR`〔证：`97eba5b0` — `spatial/app/src/main/res/values/strings.xml:3` — `name="app_name"`〕；新几何 logo 矢量（轨道环右侧开口 + 黄铜四角星 + 三道射电波 + 卫星点，只用圆/弧/四角星，居中收在自适应安全区）〔证：`97eba5b0` — `spatial/app/src/main/res/drawable/ic_launcher_foreground.xml:16` — `轨道环（右侧开口）`〕；`versionName` 由借用 SDK BOM 的 6.2.8 改为作品版本 `1.0.0`〔证：`97eba5b0` — `spatial/app/build.gradle.kts:19` — `versionName = "1.0.0"`〕；`applicationId` 改为 `com.mbdsdr.planetarium`（VibeLab 打包校验报原 `com.mbdsdr.spatial` 已被占用；namespace/Kotlin 包名不动）〔证：`97eba5b0` — `spatial/app/build.gradle.kts:12` — `com.mbdsdr.planetarium`〕；`vibelab.yaml` 填 `version.name=1.0.0`、`build.teammates=[林毅远, 王浩, 路萱]`（用户提供）；素材为 `icon.jpg`（按新矢量渲染 1024×1024 JPEG）、`landscape.png`（2026-12-10 真实运行截图裁掉旧卡片 + 新标题/新 logo 文案）、`detail-1.png`（唯一真实运行截图；其余派生裁切已按用户要求删除）。平台流程：首次以 6.2.8 提交（19:16，未等用户签字，已向用户认错）→ 19:24 打包校验失败（作品包名已被占用）→ 修复后 `add/commit` 出 1.0.0 草稿（App `7720570932267417609`，版本 `7720570932267433993`，commit `7cf57bb9…`）→ 用户在预览页签署协议后于 19:52 提交（平台状态：Build Validating/审核中）。本地验证：`vibelab-spatial` JVM 单测 98 文件 838 测试 0 失败 2 跳过；离线 `:app:assembleRelease` BUILD SUCCESSFUL；aapt2 核对 `package=com.mbdsdr.planetarium`、`versionName=1.0.0`、`application-label=MBDSDR`。未验证/边界：PICO 真机/模拟器未安装启动（新图标与新包名未实机目视）；详情图仅 2026-12-10 旧版运行截图一张；VibeLab 依赖 GitHub 公仓构建；审核/构建终态以 Release `state` 为准 | `vibelab-spatial/vibelab.yaml`、`vibelab-spatial/assets/`、`spatial/app/build.gradle.kts`、`spatial/app/src/main/res/values/strings.xml`、`spatial/app/src/main/res/drawable/ic_launcher_foreground.xml` | 静态 + 本地构建 + 平台提交回执 | PICO 真机验证 / 审核结果 / 新运行截图 |
| L176 | **PICO 端运行截图暴露的三处工作台 UI 修复**：2026-12-18 PICO 端运行截图（14 张，归档 `output/android_smoke/pico_stage_20261218/`）显示：① 系统页多设备网关表单把端口挤成「87」、配对码被「配对」按钮压住、「发现电脑（局域网）」按钮文字折三行并重叠 → 拆为标题行 + 三输入（桌面地址 weight / 端口 104dp / 配对码 128dp）+ 配对按钮 + 第二行发现按钮与说明〔证：`b2a913a0` — `spatial/app/src/main/java/com/mbdsdr/spatial/ui/GatewayPanel.kt:84` — `网关表单`〕；② 射电页底部「收听 / NFM / AM / WFM」行被工作台底边裁掉 → 工作台默认高 500→600dp 且射电滚动列改 `weight(1f)`〔证：`b2a913a0` — `spatial/app/src/main/java/com/mbdsdr/spatial/ui/WindowLayout.kt:53` — `heightDp = 600`〕；③「此刻」窗口证据直露内部码 `real_hw` →「真实硬件采集（real_hw）」〔证：`b2a913a0` — `spatial/app/src/main/java/com/mbdsdr/spatial/data/StationFormat.kt:90` — `真实硬件采集`〕。测试同步：WindowLayoutTest 820×600、StationFormatTest 证据文案；vibelab-spatial 离线 `:app:testDebugUnitTest` 98 文件 838 测试 0 失败 2 跳过、`:app:assembleDebug` 成功。未验证：新布局未再上 PICO 目视（本机无连接设备），仅静态+JVM 验证 | `spatial/app/src/main/java/com/mbdsdr/spatial/ui/GatewayPanel.kt`、`spatial/app/src/main/java/com/mbdsdr/spatial/ui/WindowLayout.kt`、`spatial/app/src/main/java/com/mbdsdr/spatial/Main.kt`、`spatial/app/src/main/java/com/mbdsdr/spatial/data/StationFormat.kt`、`spatial/app/src/test/java/com/mbdsdr/spatial/WindowLayoutTest.kt`、`spatial/app/src/test/java/com/mbdsdr/spatial/StationFormatTest.kt` | 静态 + 本地构建/单测 | PICO 复看新布局 |
| L177 | **PICO 端运行截图证据 + 主线合并 + VibeLab 1.0.1 准备**：用户提供的 14 张 PICO 端运行截图（归档 `output/android_smoke/pico_stage_20261218/`）显示空间端实际运行：Stage 星空+银河、天穹工作台五页（观测/任务/射电/档案/系统）、听见回放窗、回看时间线、此刻窗、只听 SDR、教学设备（望远镜/八木）；同批截图暴露的三处 UI 问题已由 L176 修复。主仓库与 `MBDSDR/MBDSDR` 远端 main 完成合并并推送（29 个冲突文件由四组子 agent 解完；合并引入的 `SdrPanel.kt` `PicoTheme.typography.bodySmall` 未导入已改为 `UiType.Caption`；再并入远端 macOS/CI 两批提交；远端 main `7c50d8af`，本地工作区已快进对齐）；合并后空间端 JVM 单测 110 文件 981 测试 0 失败 2 跳过；`verify_claims --check-lines --strict-lines` 合并后 74 条行号对不上经重定位后 rc=0。`vibelab-spatial` 同步合并源码并升 1.0.1/versionCode 2，素材换为 PICO 截图（landscape + detail-1..6），提交 `fdebd20e` 已推 `MBDSDR/mbdsdr-spatial`，`add` 校验通过，离线 `:app:testDebugUnitTest` 981 测试 0 失败 2 跳过、`:app:assembleRelease` 成功（未签名 23,927,746 B）；因平台 1.0.0 处于 Reviewing 锁定，1.0.1 草稿 `commit` 待审核出结果后执行（届时只 commit，预览页由用户勾协议后确认才 push）。未验证：新工作台布局未再上 PICO 复看；桌面定向 pytest 240s 超时未完成（非失败结论）；真实 RTL-SDR/USB GNSS 硬件未接入 | `spatial/`、`desktop/`、`mobile/`、`vibelab-spatial/vibelab.yaml`、`output/android_smoke/pico_stage_20261218/` | 静态 + 本地构建/单测 + 用户截图证据 | PICO 复看新布局 / 平台审核结果 |
| L178 | **VibeLab 1.0.0 上线、1.0.1 提交与桌面/移动端统一推进**：2026-12-18 23:16 平台状态 1.0.0 `status=4, is_online=true`（App online）；用户预览页签署协议后提交 1.0.1（`version_create`，version_id `7720652235952144393`，commit `f645e84d`，素材为新海报 + 6 张 PICO 真机截图），23:19 状态 `Build Validating(5)`。为绕过平台「作品已绑定 GitHub 仓库，不能更换仓库」拒绝，`vibelab.yaml` repo_url 保持绑定原 URL `https://github.com/HaohanHe/mbdsdr-spatial`（仓库已转组织 MBDSDR，GitHub 重定向到 `MBDSDR/mbdsdr-spatial`）。桌面端：合并后 offscreen 冒烟 25s 存活（无 Traceback），`icon.png/48/16/ico/icns/svg` 与 `generate_icon.py` 统一为同款几何 logo，`applicationDisplayName` 与两处主窗标题统一 `MBDSDR`（`bf207511`）。移动端：`flutter gen-l10n` rc=0；定向 58 项测试通过（remote_sky/usb_gnss/l10n/sky_usb_gnss/usb_gnss_controller）；Android `drawable/ic_launcher.xml` 换同款几何 logo、iOS AppIcon PNG 全尺寸生成（`.gitignore` 排除 png 未入库）、`Info.plist` CFBundleDisplayName→`MBDSDR`；新增星图搜索别名/拼音/传统星名/星座星官匹配（`sky_search.dart` + `sky_dome` 接入，新测试 5 组；sky_search_test+sky_dome_test 24 项通过，`997a2114`）。`verify_claims --check-lines --strict-lines` rc=0。未验证：桌面/手机新图标与新搜索未在真机目视；1.0.1 平台构建/审核结果待出（若拒绝/失败以线上 1.0.0 为准） | `vibelab-spatial/vibelab.yaml`、`desktop/assets/`、`desktop/main.py`、`desktop/main_window.py`、`mobile/lib/astro/sky_search.dart`、`mobile/lib/widgets/sky_dome.dart`、`mobile/test/sky_search_test.dart`、`mobile/android/app/src/main/res/drawable/ic_launcher.xml`、`mobile/ios/Runner/Info.plist` | 静态 + 本地测试 + 平台回执 | 桌面/手机真机目视 / 1.0.1 审核 |
| L179 | **移动端/桌面端 UI/UX 多批修复（过境筛选、工具与录音搜索/排序、时间滑条窄屏两行、星图无障碍语义、帮助页折叠、桌面快捷键避让/单一 TLE 更新/通知条 Esc/ADS-B 空态列提示/禁用原因 tooltip）**：移动端：AppBar 状态条两行显示连接与桌面硬件并可点入网关设置（〔证：`daa50860` — `mobile/lib/app/home_shell.dart:525` — `title: const Text('MBDSDR'),`〕）；过境列表加最低仰角/只看可捕获筛选、显示 X/Y 场、筛选空态清除与真空态刷新；工具清单加搜索与接入/读写筛选，录音列表（>1 条）加搜索与最新/最早/按频率排序；时间预览滑条 <460dp 改两行、Slider 占满整行；星图 CustomPaint 与时间 Slider 补 Semantics；帮助页六分区改可折叠卡片（默认只展开快速开始）。桌面端：`file.connect` 改 Ctrl+Shift+O、`vfo.cycle` 改 Ctrl+Shift+M（〔证：`f0377217` — `desktop/shortcuts.py:112` — `Shortcut("vfo.cycle", "Ctrl+Shift+M", "切换主听",`〕）；卫星面板去掉重复「刷新星历」只留「更新 TLE」；通知条补无障碍名 + Esc 关闭；ADS-B 表格空态占位 + 8 列头 tooltip；观测档案三处弹窗补「下一步」；禁用控件补原因 tooltip 与 VFO 表头/行按钮无障碍名；网关可见文案去 `/spectrum` 等内部细节。三语 ARB 普通键 776（zh=en=ja），Dart l10n 引用 886；移动端天空相关测试 165 项通过、全量 flutter test 1044 通过/2 失败（均在另一线在途 `pointing_page.dart` 用例），桌面定向 pytest 175+86+138 项通过，analyze 0 error/0 warning；release APK 按 HEAD 重建 | `mobile/lib/pages/`、`mobile/lib/widgets/sky_dome.dart`、`mobile/lib/l10n/`、`mobile/test/`、`desktop/shortcuts.py`、`desktop/sat_track_panel.py`、`desktop/notification_bar.py`、`desktop/adsb_panel.py`、`desktop/vfo_panel.py`、`desktop/modulation_panel.py`、`desktop/scanner_panel.py`、`desktop/gain_panel.py`、`desktop/device_gateway_dialog.py`、`tests/` | 代码 + 单测 + 构建 | 桌面/手机真机目视；另一线 `pointing_page` 两失败待其自修 |
