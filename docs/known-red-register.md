# 已知红台账（Known-Red Register）

> 目的：让"还没修"这件事**可见、可复跑、可销账**，而不是靠 `--deselect` 藏在命令行里。
> 规则：只有**实跑复现**过的节点才能进本表；不按 `.pytest_cache` 或记忆猜。
> 每条红必须带「转绿条件」，否则不许写成"已知红"。
> 状态口径：写「修好」必须带一次**可复跑的验证记录**（命令 + 实际输出）；
> 没有记录的只能写「实跑绿·待反证」，不得直接销账。
> 再检义务（机检 R8）：写「已转绿」的条目必须带一行「再检绑定」，写明
> 验证提交 `<sha>` 和文件集合（文件或目录，多个用「、」分隔，格式见 K17）。
> 只要这些文件/目录在 `<sha>` 之后又被改动，该条目**自动退回「待复核」**，
> 检查输出会点名「哪个文件在哪笔提交之后又变了」。判据只用 git 历史
> （`git log <sha>..HEAD -- <path>`），不用行号、不用 mtime。
> 机检命令：`python scripts/check_red_lifecycle.py --paths docs/known-red-register.md`
> ——在提交前/CI 手动跑，**不挂 pre-commit**（钩子只留便宜检查）。
> **绑定不可静默改写**：再检只许「重跑 → 写实际输出 → 把验证提交换成当次 HEAD」；
> 不许为了过检查只改 sha、不许删绑定文件集合、不许把「待复核」直接改回「已转绿」。
> **编号规矩：K 编号一旦分配不得复用、收口记录不得再占用同号。** 新条目的编号
> 只能取「现有最大值 + 1」；某条红的后续进展/销账记录要么并回该条目本节，要么
> 另起一个**不带 K 号**的标题（如「收口记录（原 Kxx，日期）」）——同一编号在
> 本文件里**只许出现一个小节标题**，否则任何按编号引用的出口都无从消歧。

字段说明：ID / nodeid / 首次记录 / 分类 / 症状 / 根因 / 转绿条件 / 复跑命令。
分类只有两种：**存量**（不是本轮引入）、**自引入**（本轮改动导致，必须当轮修）。

---

## K01–K04：星等门探针插件失效（4 条，存量；2026-11-18 已销账）

> 销账方式：**只修注入装置**，四条断言（含像素门限 `== 0` / `> 0`）一字未改。
> 本条始终是「测试装置失效」，不是产品缺陷。下面保留 2026-11-09 的原始记录，
> 收口证据另起「2026-11-18 销账」小节。

**统一复跑命令**

```bash
MBDSDR_TEST_LOCK=0 QT_QPA_PLATFORM=offscreen \
  python -m pytest tests/test_planet_brightness_model.py -q -rf
```

| ID | nodeid |
|---|---|
| K01 | `tests/test_planet_brightness_model.py::TestPickGateMatchesDrawGate::test_faint_star_inside_limit_is_pickable` |
| K02 | `tests/test_planet_brightness_model.py::TestStarExtinctionKeepsDrawAndPickInSync::test_faint_star_extinguished_near_horizon_draws_nothing` |
| K03 | `tests/test_planet_brightness_model.py::TestStarExtinctionKeepsDrawAndPickInSync::test_same_star_high_up_draws_and_is_pickable` |
| K04 | `tests/test_planet_brightness_model.py::TestStarExtinctionKeepsDrawAndPickInSync::test_visible_star_near_horizon_stays_pickable` |

- **首次记录**：2026-11-09（`51c01a57` 之后实跑确认；更早的 11-08 记录里这几条被笼统写成"7 条存量红"，没点名）
- **分类**：存量。**不是产品缺陷**——拾取返回 `HYG104742` / `Capella` 是真实存在的星，方向正确。
- **原始症状**：断言期望 `PickProbeStar`（合成探针），实际拿到真星表里的星：
  - K03 → `HYG104742`（RA 319.31°, Dec 55.80°, vmag 6.0）
  - K04 → `Capella`（RA 79.17°, Dec 46.00°, vmag 0.08）
  - K02 → 期望"近地平不画"，实测画出 25 个亮像素（真星被画了）
- **原始根因**（行号会漂，结论不变）：
  1. 探针注入用 `monkeypatch.setattr(rf_sky_view._constel, "merged_star_index", ...)`
     （旧行号 244/348 已作废；销账后改成 patch 正确链路，现注入点在
     `tests/test_planet_brightness_model.py:294` 的 `star_catalog.select_for_view`）；
  2. 但 `RFSkyView._star_selection()`
     （`desktop/rf_sky_view.py:6130`）走的是
     `mbdsdr_ai.skyengine.star_catalog.select_for_view(...)`，
     与 `merged_star_index` **完全不在同一条链上**——这个 monkeypatch 从写出来
     那天起就是空操作；
  3. `_new_view()` 的 `show()` + `processEvents` 已用真星表算过一次
     `self._star_sel` 并缓存；绘制层与拾取层共用这份缓存（这正是设计意图），
     所以两层都读真星。
  4. 2026-11-09 已尝试清缓存（`v._star_sel = None`，两处），**必要但不充分**：
     清掉后重算仍读真星表，四条依旧红。该行保留并注明了原因。
- **原始转绿条件**（任一条即可）：
  - 把 monkeypatch 目标改成 `mbdsdr_ai.skyengine.star_catalog.select_for_view`，
    返回只含探针星的 `StarSelection`；或
  - 直接 patch 实例方法 `v._star_selection`，返回同样的 fake；
  - 并在 patch 后清 `v._star_sel` / `v._star_sel_key`，确保缓存不复活旧集合。
  - 验收：`--runxfail` 后四条转绿；不再出现 `HYG104742` / `Capella`。
- **原「为什么当时不修」**（历史评估，已被本节收口取代）：修它要构造完整的
  `StarSelection`（19 个 numpy 字段）并重新核对 4 条断言里的像素门限，属于独立
  一小批；当时主线是地点面板，按用户决定先点名 + `xfail(strict=True)`。
- **原锁定方式**（已解除）：四条曾加
  `@pytest.mark.xfail(strict=True, reason="KNOWN-RED-K01…K04: ...")`。

### 2026-11-18 销账（注入装置修好，断言一字未改）

- **选了哪条注入路线**：转绿条件第 1 条——patch 真实链路
  `mbdsdr_ai.skyengine.star_catalog.select_for_view`，返回只含探针星（`PickProbeStar`）
  的 `StarSelection`。`_star_selection()` 里是函数内
  `from mbdsdr_ai.skyengine.star_catalog import select_for_view`，每次调用都重新
  取模块属性，所以 patch 模块属性即可命中真实链路（patch `_constel.merged_star_index`
  那条空操作已删除）。
- **改了哪些东西**（全部在 `tests/test_planet_brightness_model.py`）：
  - 新增 helper `_only_probe_star(monkeypatch, v, ra, dec, vmag, az, alt)`：
    按真实现签名接住 `bortle / limit_mag / extinction_k / max_count`，构造 19 字段
    的 `StarSelection`；`eff_mag` 用产品同一条 `extinction_delta_mag(alt, k)` 算，
    **不在假星表里预过滤极限门**——超限与否交给绘制/拾取共用的 `_star_visual` 判，
    那正是本组用例要钉的契约。
  - `_pick_star()` 与 `TestStarExtinctionKeepsDrawAndPickInSync._place()` 改调该 helper；
    `_place()` 的探针赤经赤纬仍由 `altaz_to_j2000` 现算，az/alt 直接用 `(AZ, alt)`。
  - patch 后**同时清 `v._star_sel` 与 `v._star_sel_key`**（清前者是必要的：`_new_view()` 的
    show 已把真星集合缓存在 `_star_sel`）。清 `_star_sel_key` 是**防御性**的，实测口径：
    临时只清 `_star_sel`、留着旧键跑这四条 → 仍 `4 passed in 1.63s`，因为拾取层走的是
    非缓存入口（`_find_body_at` 直接调 `_star_selection`），而 `_place` 改了视线中心、
    `_star_selection_cached` 的键本就变化；但只要有路径在键不变（同一中心/时刻/视场/
    Bortle/消光/太阳高度）时重画，它就会直接返回旧 `_star_sel_cached`，patch 失效。
    按转绿条件一并清，且反证读数如实写在这里，不把"没测到"说成"必须"。
- **为什么不会再弄丢探针**：注入点与消费点都是同一个模块属性；缓存键清空后
  绘制层（`_draw_stars → _star_selection_cached`）与拾取层
  （`_find_body_at` 在 `_star_sel is None` 时重算）各自重算，都只能拿到探针星。
- **实跑（HEAD `f12187b4` + 本节两份未提交改动；Windows PowerShell）**：

  ```powershell
  $env:QT_QPA_PLATFORM='offscreen'; $env:MBDSDR_NO_HW='1'
  python -m pytest tests/test_planet_brightness_model.py -q -rf
  # [mbdsdr-lock] 已获得 Qt 测试互斥锁（等待 0.0s，…）：D:\mbdsdr\.locks\qt_test.lock
  # ..................                                                       [100%]
  # 18 passed in 2.20s

  python -m pytest tests/test_planet_brightness_model.py -q -rf --runxfail
  # 18 passed in 2.09s

  python -m pytest tests/test_sky_constellations.py tests/test_sky_readouts.py -q --tb=short
  # 102 passed, 8 warnings in 3.89s
  ```

- **稳定性（连跑 3 次四条节点，`--runxfail`）**：`4 passed in 1.52s` /
  `4 passed in 1.67s` / `4 passed in 1.65s`。三次全绿，无抖动。
- **xfail 标记**：四条全部删除；删除前后 `--runxfail` 与普通跑的读数一致
  （18 passed），说明四条本来就是绿的，不是标记掩盖。
- **产品 bug**：**无**。修好装置后没有暴露「画了却点不中 / 点了没画」的分叉，
  `desktop/rf_sky_view.py` 一行未改。
- **再检绑定（义务仍在，待提交后补）**：本次改动尚未提交（任务禁止 `git add/commit`）。
  提交后必须补一行
  `- **再检绑定**：验证提交 \`<sha>\`；文件集合 \`tests/test_planet_brightness_model.py\``；
  在此之前本条只算「工作树已销账」，R8 不会把它当已绑定条目兜底。
- **剩余风险（如实写）**：
  - 假 `StarSelection` 只做到形状等价：`available`/`truncated`/`beyond_catalog_limit`
    与 `CATALOG_DEPTH_MAG` 夹断这些真实现细节没有复刻（探针仅 1 颗星，不触发预算
    与深度分支），所以这些分支仍只有真星表用例覆盖。
  - 探针星的 `bv` 固定 0.0、`spect`/`con` 为空串，不覆盖颜色/光谱分支；
    颜色与标签由既有真星用例覆盖。
  - `_star_sel_key` 的完整语义（含 `_star_sel_cached` 只在键命中时被读）是读代码
    结合实测确认的，没有单独的反证用例钉住「键不变时只清 `_star_sel` 会复活旧集合」。

---

## 维护约定

1. 新增红：先实跑拿 nodeid，再进表，再加 `xfail(strict=True, reason="KNOWN-RED-Kxx: …")`。
2. 修好：删 `xfail` 标记 + 在本表对应行写"已销账 + 提交 hash"，不留"曾经红过"的模糊表述。
3. 账目不许膨胀：每周检查一次条目数，只增不减说明没人修。
4. 不许用 `--deselect` 替代本表。命令行里排除的东西，必须在表里有对应行。

---

## K05 — desktop 全量确定性红（2026-11-09 16:09–17:10 权威复跑）

**本节取代上午那版 K05，上午的结论作废。** 上午用「日志点号序号 →
collect 清单」映射 nodeid 得到 15 条，并判成「单跑全绿 = 顺序依赖假红」（历史判断：2026-11-09 上午，本段另有结论）。
那套映射是错的：collect 顺序随代码变动整体偏移，跑的根本不是真失败的
用例，所以 `15 passed` 证明不了任何事。**以后一律从 pytest `-rf` 汇总的
`FAILED ...` 行取 nodeid，不许用点号序号猜。**

- **转绿条件（本节销账判据）**：本节 20 条全部有结论——18 条真修/自然销账，
  2 条顺序依赖单跑通过；未修的 2 条已转为 K06（静默吞噬棘轮）与 K07（UI 假活按钮），
  以 K06/K07 自己的转绿条件为准。验收：`-rf` 汇总不再出现本节 nodeid，
  且 K06/K07 仍如实标红。
- **首次记录**：2026-11-09 16:09–17:10（权威复跑窗口）。

### 权威结果（汇总行完整、数字可信）

```
python3 tools/evidence/test_suites.py --suite desktop --desktop-timeout 5400
→ 20 failed, 5553 passed, 4 skipped, 5 xfailed, 6 subtests in 2269.29s (37:49)
   exit 1 · counts_trustworthy=True · FAIL
```
日志 `output/evidence/bundle_desktop/test_suites/desktop.log`。
`git diff 60271ce3..ebefda93 --stat` 显示另一会话只改了 `web/product/`
的星表数据，没碰 `desktop/` 或 `tests/` —— 不是 astro 改动带出来的，
也不是 Qt 争用。

### 分类：20 条放进一个无并发进程复跑 → 18 failed / 2 passed

**顺序依赖 2 条**（单跑转绿）：
`test_record_replay_config::test_start_recording_stops_replay_first`、
`test_settings_corruption_recovery::test_two_processes_can_write_concurrently_without_losing_fields`。

**确定性真红 18 条**（单跑仍红），按根因分三组：

| 组 | 用例 | 症状 / 转绿方向 |
|---|---|---|
| A 契约基线 | `test_settings_ui_coverage::test_inventory_table_matches_script` | 数字表与脚本漂移 → 官方 `settings_inventory.py --write`（本轮处理） |
| A | `test_typing_annotation_guard` | `scripts/ui_interaction_audit.py` 漏导 `Optional`（CI 3.12 会 NameError）→ 补 import（本轮处理） |
| A | `test_time_input_guard` | `tests/test_first_open_welcome.py:137/162` 裸时钟 → 白名单补该文件 + `# timeguard: allow`（本轮处理） |
| A | `test_ui_interaction_guard` | 按钮 ⧉ 触发 `desktop/main_window.py:3679` 的 `MainWindow._return_all_panels` AttributeError；真方法名 `_return_all_panes`（多一个 l）→ 改名（本轮处理，AST 静态核验） |
| A | `test_source_pin_ratchet::test_no_new_source_text_pins` | 5 条存量新增 pin（`test_config_persistence_safety` / `test_iq_modulation_consistency` / `test_pipeline_iq_bus_wiring`×2 / `test_rtltcp_honest_write`）。基线只减不增，须改成行为断言 |
| A | `test_swallow_guard::test_repo_ratchet_within_baseline` | `desktop/adsb_map_panel.py` WARN 4 > 基线 1，空 `pass` 来自 `692fb3ce`（11-08）。补实现或登记理由 |
| A | `test_settings_ui_coverage::test_forward_every_field_has_ui_entry_or_reason` | `record_dir_inside_program_ack` 无 UI 入口/理由；该键由运行时对话框写入，需定夺补设置控件还是写 `INTERNAL_REASONS` |
| A | `test_help_path_truthfulness::test_doc_render_points_still_exist` | `desktop/ai_panel.py:584` 已不是渲染点，现落在 696/698/699/701/1159/1201 → 更新文档第三节渲染点行号 |
| B 文案契约 | `test_tooltip_guard` / `test_no_device_onboarding` | 录制采样率 tooltip 文案未落地；无设备横幅改成「还没接 SDR · 插上设备点连接」后不再直说「没找到设备」 |
| C 产品行为 | `test_headless_smoke`（98300000 vs 98500000）、`test_material_task_chains`（`doppler_to_frequency` 参数不合法）、`test_landscape_alpha`（assert 0 > 0）、`test_sky_dso_layer`（状态卡缺「本视图无银河图层」）、`test_sky_dual_loops`（156 != 156）、`test_sky_sun`（'恒星' == 'Star'）、`test_sky_sunlit_state`×2（受晒行应为「—」） | 需逐条判断是产品行为改变该更新断言，还是产品回归；不许直接改断言刷绿 |

另处理一条**本线自己引入**的 ratchet 噪声：`tests/test_station_sync.py` 的
三个键名字面量被扫描器当成源码文本 pin，收敛成模块级常量 + 集合交集后
该文件的 pin 归零；但 `test_source_pin_ratchet` 仍因上面 5 条存量而红。

**再检（2026-11-17，主工作树）**：`tests/test_help_path_truthfulness.py` 单跑
**12 passed / 1 failed**，失败的仍是 `test_doc_render_points_still_exist`：
越界引用是 HEAD 快照里 `docs/error-code-visibility.md` 的三条
`mbdsdr_ai/core/errors.py:158/173/179`（HEAD 的 `errors.py` 只有 55 行，
码 68/69/70 三个服务端 envelope 码早已不在那些行上）。

判定证据：该用例默认按 **HEAD 快照**读文档
（`check_help_paths.set_source("head")`），而工作区的同一文档已不再引用这三行；
`python scripts/check_help_paths.py --worktree` 的渲染点核验**通过**
（剩余 3 条是「设置 → 卫星与多普勒」旧分组，属他人占用、闸门外）。
也就是说：红只挂在「文档修正尚未进入 HEAD」这一点上，是**提交绑定红**，
不是代码回归；不要为了让工作区变绿去改断言或伪造 hash。提交该文档改动后
此红自然消失。

### 验证与口径

- 本轮处理 4 条全量红，`typing` / `timeguard` / `inventory 表` /
  `station_sync` 与 `test_first_open_welcome` 已按文件复跑通过
  （85 passed 批次 6 passed 单文件）；`ui_interaction_guard` 单进程会挂
  （6 分钟无输出，主动停止），用 AST 核验方法名与定义，未单独复跑。
- **37 分钟全量没有重跑**，不宣称修复后的新数字。
- 对外口径：`tests/` 全量 = `20 failed / 5553 passed`（修复前快照，带完整
  汇总行）；kernel 单组 = `2827 passed / 0 failed`。**不得对外宣称整体已经绿。**

---

## K06 — 静默吞噬棘轮基线越线（2026-11-09 18:20 实测，存量·未修）

**统一复跑命令**

```bash
python -m pytest tests/test_swallow_guard.py::test_repo_ratchet_within_baseline --runxfail -q
python -m pytest tests/test_swallow_guard.py -q -rf
```

- **分类**：存量，**113 处一处没修**。不是环境/并发假红。
- **症状**：`docs/code-guards-baseline.json` 是 2026-11-06 的快照
  （`total=1284` / 245 文件）；本轮实测 `total=1397`，40+ 文件越线，含
  `desktop/main_window.py` ERROR 239>227 / WARN 107>96、
  `mbdsdr_ai/agent.py` ERROR 14>11 / WARN 47>40，以及守卫建表之后新增的
  文件（`capability_drawer.py` 6 WARN、`local_agent_bridge.py` 7 WARN、
  `location_panel.py` 4 WARN、`time_machine.py` 2 WARN、`session_log.py`
  5 WARN、`web_bridge_mcp.py` 2 WARN 等）被判「基线中没有该文件」。
- **根因**：守卫按「新文件出现静默 catch-all 即红」设计；11-06 之后仓库
  持续新增 UI/agent 代码，其中确有 `except Exception: pass` 与无记录降级。
  **这些是真实的静默吞噬，不是误报**——按项目 P13 口径属于待修缺陷。
- **为什么不重定标**：`check_ratchet` 与测试注释明令「不允许修改
  `docs/code-guards-baseline.json` 来抬基线」。本轮既不抬基线，也不放宽
  断言、不删用例；把 113 处变成绿等于把未完成说成完成。
- **转绿条件**（须逐处做完，再删 `xfail` 标记）：每处要么补日志/状态字段
  让扫描器判 `RECORDED`，要么证明是外部边界后按白名单登记
  `reason/user_visible/test/trigger/review_by`；新文件全部降到 0 或登记。
  验收：`--runxfail` 后该条转绿，且 `total` 只减不增。
- **锁定方式**：`@pytest.mark.xfail(strict=True, reason="KNOWN-RED-K06: …")`。
  修好后 strict 会变 `XPASS` → 红，强制销账删标记。
- **诚实边界**：对外说「desktop 全量」时必须同时说明 K06 的 113 处存量
  静默吞噬**未修**，只是按已知红登记；`xfailed` 不等于绿。
- **现状读数（2026-12-15，HEAD `0085ea01` 之后 + 批次 CU 工作树）**：`silent=484` /
  `defects=483` / `whitelisted=1` / `whitelist_stale=0` /
  `ratchet_violations=32`，其中 **`mbdsdr_ai/` 内 ERROR 级
  已为 0**，**`tests/` 与 `mbdsdr_ai/tests` 下 K06 非 INFO 项已归零**。
  上面「113 处一处没修」与 `total=1397` 是 2026-11-09 的历史口径，
  **不是现状**；自 2026-12-13 起按批次 A–CU 逐批留痕（下方复核段逐批记账）。
  剩余面只有两块：`desktop/main_window.py`（372，归操作逻辑线）与
  `scripts/repro/`（112，一次性复现脚本，见下方 BH 段落口径，不入白名单）；
  合计 484 与实测 `silent` 自洽。`desktop/` 其余文件**曾有 13 个各 1 处**
  （此前「已清零」的写法不准确，批次 CU 已逐处收掉、不再有残余）。
- **2026-11-13 复核**（HEAD `99a61044`，独立 worktree，`--runxfail` 单跑）：
  `total=1626 > 基线 1284（新增 342）`，仍红、仍未改基线；上面 `1397` 是
  2026-11-09 的读数，结论（未修、不抬基线）不变。
- **2026-12-13 复核 + 批次 A/B 销账**（HEAD `270cf3ba` 起，扫描 `--no-fail`）：
  `silent=1894`、逐条 `defects=1892`、`ratchet_violations=233`。同轮把
  `mbdsdr_ai/sdr_backend.py` 的 11 处断开/切换/回读路径与
  `mbdsdr_ai/runtime_sources.py` 的 3 处时间引擎读取改为 `logger.debug`
  记录（仍吞异常但留痕），扫描读数降到 `silent=1880` / `defects=1878`；
  `sdr_backend.py` 96→85、`runtime_sources.py` 15→12。随后批次 B 再把
  AISDR（云台通道/WS 关闭）、HackRF、Soapy、USRP、Pluto 的 19 处断开/回读
  改为留痕：`silent=1861` / `defects=1859`，`sdr_backend.py` 85→66。批次 C
  再把 7 处高频路径（get_status 环形统计、_audio_loop 写声卡、_iq_reader_loop、
  _link_state、_ring_read 健康查询、RTLSDR 两处 read_samples）改为
  `_log_once`（同一种只记一条、重复只计数）：`silent=1854` / `defects=1852`，
  `sdr_backend.py` 66→59。批次 D 再把 10 处枚举/探测/可选依赖（按模式设带宽、
  IQ 订阅、调谐器型号探测、序列号与 DLL 路径准备、rtl_tcp 候选目录/动态端口、
  Pluto 的 pylibiio/SoapySDR）改为留痕：`silent=1844` / `defects=1842`，
  `sdr_backend.py` 59→49。批次 E 再把 `mbdsdr_ai/agent.py` 的 12 处
  「观测/日志/回调自身失败」留痕（工具调用录制、args 读取、状态登记与自检、
  会话事件写入、钩子分发、子代理冒泡、忙拒绝计数、流式回调、模型流关闭、
  请求指标登记）：`silent=1832` / `defects=1830`，`agent.py` 64→52，
  该文件 ERROR 级 10→0（剩下 52 处全是 WARN 级「降级有返回值」）。
  批次 F 再把 `mbdsdr_ai/core/controller.py`（5 处）、`mbdsdr_ai/device_manager.py`
  （8 处）、`mbdsdr_ai/subagents.py`（5 处）的「收尾/观测失败」留痕：
  `silent=1814` / `defects=1812`，三文件 ERROR 级合计 18→0。其中
  `device_manager` 的 SoapySDR `setupStream` 失败改为 **warning**（流没配起来
  后续读取必然失败，不能只当噪音）；`_audio_loop` 的声卡写入按「同一故障只记
  一次」处理（每块音频都会走，避免刷屏）。
  批次 G 再把 `mbdsdr_ai/sky_layer_tools.py`（2 处站点兜底 + 17 个
  「已返回结构化错误信封」的 handler）与 `mbdsdr_ai/sky_resolver.py`
  （太阳历表缺失、离线探测失败）留痕：`silent=1792` / `defects=1790`。
  **同批抓出并修掉两个真缺陷**（不是留痕顺带，是留痕暴露出来的）：
  ① `sky_resolver.visible_satellites_now` 与 `sky_weather._offline` 都写
  `from .orbit import _network_disabled`，而该别名在 2026-11-13 的下沉批次里
  已按「原语下沉 + 改调用点」删掉（见
  `docs/pending-patches/2026-11-13-d1-21-scc-closeout.md` §3.4「别名已删」），
  这两处是漏网调用点——ImportError 被各自的 `except` 吞掉，结果是
  **「可见卫星」清单永远空（reason=satellite_unavailable）+ 天气模块离线判定
  永远 False**；② 现在都改走 `mbdsdr_ai.net_policy.network_disabled` 公开名，
  并加三条钉扎（假轨道层必须出清单 / 空清单必须带 no_satellite_above_threshold /
  设 `MBDSDR_OFFLINE` 必须带 offline）。
  批次 H 再把 `mbdsdr_ai/device_gateway.py`（5 个数据提供者 500、2 处无法确认
  桌面占用 SDR 的 503、rtl_tcp 地址提供者失败、时基退墙钟、站址来源读失败、
  过境轨迹采样失败、/status 站址读失败）与 `mbdsdr_ai/sky_resolver.py`
  （时基退墙钟、中文星名索引、深空目录、HIP 定位、卫星状态、可见卫星失败、
  8 条 `notes.append` 降级链）留痕：`silent=1766` / `defects=1764`。
  网关的 500 用 `logger.warning`（权威端返回 5xx 必须能在服务端日志里对上），
  其余用 `logger.debug`。
  同轮把「死导入」这一类做成常驻守卫：
  `tests/test_import_identity_guard.py::test_private_import_targets_exist`
  扫 `mbdsdr_ai`/`desktop`/`tests` 全部 `from <mod> import _私有名`，目标模块
  能导入却没有该名字即红（环境缺依赖的条目跳过并计数，不算绿）。
  反证做过一次：临时加一行 `from .orbit import _network_disabled` 立刻红在
  `文件:行 + 名字`，删掉回绿。
  批次 I 收口 SDR/GNSS 链路的 ERROR 级静默：`sdr_backend.py` 9 处
  （Windows DLL 目录、USB 字符串签名、rtl_tcp 子进程终止、rtl_tcp 健康观测、
  手动增益模式两条路、AGC 前模式两条路、PPM ctypes 下发、Soapy 范围解析、
  切换 IQ 文件时旧源断开）、`gnss_monitor.py` 1 处（fix 发布到运行时源失败）、
  `runtime_sources.py` 2 处（RMC 时间两级解析器）全部改为留痕
  （rtl_tcp 健康观测每帧都走，用 `_log_once`）：`silent=1753` / `defects=1751`，
  三文件 **ERROR 级 12→0**（`sdr_backend` 49→38 / `gnss_monitor` 9→8 /
  `runtime_sources` 12→10，余下全是 WARN 级「降级有返回值」）。
  批次 J 收口启动/诊断两条收尾路径：`startup_sequence.py` 4 处
  （读 `backend.status.error` 失败、`player.stop` 失败、`backend.disconnect`
  失败、`_freq_bounds` 回落）与 `diag_guard.py` 3 处（`_default_terminate`、
  `stderr_file.close()`、残留 `proc.poll()`）全部改为留痕：`silent=1746` /
  `defects=1744`。其中 `backend.disconnect` 失败用 `logger.warning`——
  断开失败意味着 USB 句柄可能仍被占用，再启动一次会撞 `LIBUSB_ERROR_ACCESS`，
  属于必须进日志的收尾风险；其余是清理动作，用 `logger.debug`。
  批次 K 收口「工具信封型」静默：`orbit_tools.py` 13 处（13 块轨道原子积木
  的 `except -> _err(e)`）、`acquisition.py` 9 处（卫星接收 profile、ECEF、
  天线增益、指向容差、链路预算、馈电诊断、罐天线设计、ASTU 接收链 8 处
  `_err(e)`，加 1 处空间天气快照采集失败的三元组回落）全部改为先留痕再回
  错误信封：`silent=1724` / `defects=1722`。
  这一类的口径与批次 G 一致——**返回结构化错误信封不等于有日志**：模型拿到
  `success=False` 后往往只转述，服务端日志里就查不到原始异常；`debug` 级
  不会污染常规运行输出，但复现时打开就能看到 traceback 级的 `str(e)`。
  批次 L 收口过境预测链 `sat_passes.py` 12 处：中天细化/粗扫分块/峰值邻域
  三处批量仰角失败（`debug`，回落逐点采样）、`_alt_az` / `_range_and_rate` /
  `_is_sunlit_geometric` 三处（`_log_once`：一次 24h 扫描会调用上千次，
  逐次记录等于刷屏）、四处 SGP4 传播器构建失败（`warning`：返回空列表与
  「真的没有过境」不可区分）、DopplerSampler 初始化失败（`warning`）、
  单星预测失败跳过与多普勒曲线失败（`debug`）：`silent=1711` / `defects=1709`。
  同轮发现并删掉一处**死代码**：`sat_passes.py` 把 `sample_pass_track` 定义了
  两遍，后一份（多了 `max_step_deg` / `max_points`）把前一份 66 行整段遮蔽——
  改前一份毫无效果，也不报错。删后全仓 catch-all 处理器 2942→2941。
  举一反三：把「同一模块顶层重名定义」做成常驻守卫
  `tests/test_import_identity_guard.py::test_no_duplicate_top_level_definitions`
  （只查模块顶层，`try/except ImportError` 与 `if/else` 里的条件定义不收）。
  守卫上线即抓到第二处：`tests/test_planetarium_entry_visibility.py` 里
  `test_layer_popover_never_covers_ai_bar` 同名两遍——较新的版本（含面板
  不得露底、命令栏宽度复原、800/1000/1280 三档）正好写在旧版之前，被旧版
  遮蔽，等于那几条断言从未执行。修法：保留较新版本并把旧版独有的 1440 档
  并进去，删掉旧版 33 行；`tests/test_planetarium_entry_visibility.py`
  20 passed，守卫文件 6 passed。反证做过一次：临时写一个同名两遍的探针文件，
  守卫立刻红在「文件 + 两个行号」，删掉回绿。
  批次 M 收口解码链 14 处：`decoders.py` 10 处（TLE 获取失败进 300 s 冷却、
  卫星频率表导入失败返回空表、单条链路条目跳过、时间引擎退墙钟、NOAA APT /
  SSTV 的 IQ 读取与正交解调失败、IQ 正交鉴频失败、IQ 包络检波失败、
  FT4 与 WSPR 解码异常返回结构化拒绝）与 `sdrpp_decoders.py` 4 处
  （RDS / APT / ADS-B 解码失败、输入样本文件加载失败）：`silent=1697` /
  `defects=1695`。
  其中 TLE 那一处是真实的可诊断性缺口：失败后按卫星名静默冷却 300 s，
  界面只表现为「没有星历」，日志里连一次失败都没有；现在带上冷却秒数与
  原始异常，复现时能一眼区分「网络不通」与「编号查不到」。
  批次 N 收口 GNSS 串口链 `serial_gnss.py` 9 处（4 处 ERROR 级 + 5 处 WARN 级）：
  pyserial 缺失时的降级、串口枚举失败、探测期单行解码失败、探测结束关闭句柄
  失败、重连打开失败、读串口异常（拔线/USB 断开后进入重连）、读线程单行解码
  失败、TCP `on_data` 回调异常、关闭 socket 失败：`silent=1688` /
  `defects=1686`。
  两处判据特意分级：TCP 回调异常用 `warning`——静默吞掉会把「消费方 bug」
  伪装成「链路没数据」；重连打开失败用 `debug`——重连是无限重试，逐次
  `warning` 会刷屏，且 UI 已由 `last_error` 出话术。
  这条链正是「模块拔插」时的必经路径：热插拔期间读异常→关句柄→重连是常态，
  过去全过程零日志，事后只能靠「面板没数」猜是线松了还是模块坏了。
  批次 O 收口三条硬件周边链 18 处：`radio_control.py` 4 处（CI-V 回读频率
  解析失败沿用旧值、Yaesu/Kenwood 频率字段解析失败、断开串口失败、
  PTT 兜底 RTS 也失败）、`satellite_rx.py` 6 处（取活动后端失败、采集异常、
  录制器收尾关闭、音频/解码附加产物失败、LRPT 解码链失败、云台指向失败）、
  `solar_system.py` 8 处（DE421 多地址下载逐个失败、星历天体键缺失、
  skyfield 整体失败改 jplephem、astropy 星历不可用降级、下载后加载失败、
  skyfield Time 解析改走备用、jplephem 段缺失、取地心矢量失败）：
  `silent=1670` / `defects=1668`。
  三处按「会误导操作员」升级为 `warning`：PTT 两路都失败（发射没建立）、
  采集异常（IQ 为空但调用方可能只看到 0 秒）、星历打开失败沿用既有口径。
  其余是逐候选/逐段的回退，用 `debug`，避免一次 24h 预测把日志刷满。
  批次 P 收口 SDR 链路客户端与重连 24 处：`reconnection.py` 7 处（status 探测
  两路、抓拍设置、下发失败、读设备身份、读 `status.error`、回写 `reconnect_count`/
  `link_state`）、`rtltcp_client.py` 4 处（重连前释放旧连接、初始化失败后断开、
  关 socket、停环形读取线程）、`spyserver_client.py` 6 处（握手段解析、`__del__`
  停止、重连前释放、初始化失败后断开、停 socket、停环形线程）、
  `rtklib_adapter.py` 7 处（RINEX NAV 历元/单星块、NTRIP 回调、关 socket、
  重建流前清理旧流、RTCM 回调、RTK 浮点解退回 SPP）：`silent=1646` /
  `defects=1644`。
  这两条 NTRIP/RTCM 回调与 `serial_gnss` 的 TCP 回调同属一类：**消费方抛错被
  隔离是对的，但静默吞掉会把「消费方 bug」伪装成「链路没数据」**，统一用
  `warning`；其余是重连/断开时的尽力收尾，用 `debug`。
  批次 Q 收口 HAL/钩子/MCP/时区/DLL 搜索路径 19 处：`hal_enhanced.py` 4 处
  （NaN 检测、全零检测、`_sample_rate` 两路读取、psutil 采样、音频延迟估算）、
  `hooks.py` 4 处（stdout 写失败、诊断入队失败，外加删掉包住
  `logger.warning` 的那层冗余 try/except——stdlib logging 的 handler 异常
  由 `Handler.handleError` 自己吞掉，不会向上抛，再包一层只会把「日志没写出去」
  变成无痕失败）、`mcp_client.py` 4 处（子进程等待超时改强杀、握手失败/异常收尾/
  teardown 三处关 transport）、`time_format.py` 3 处（`TZ` 环境变量、
  `/etc/timezone`、`/etc/localtime` 三条时区探测）、`windows_setup.py` 3 处
  （当前目录、包目录、libusb 所在目录注册）：`silent=1627` / `defects=1625`，
  全仓 catch-all 处理器 2941→2940。
  `windows_setup` 那一处值得单独记：libusb 与 `rtlsdr.dll` 不同目录时注册失败，
  后续 import 会报「找不到 libusb-1.0.dll」——这是最难自查的一类启动失败。
  批次 R 收口 Agent 操作层的工具信封：用 AST 找出「handler 第一条语句就是
  `return ToolResult(...)`」的 48 处，逐处插入一条 `logger.debug`（消息带
  所属嵌套工具函数名与异常对象），K06 计数上 **33 处由静默变有记录**：
  `silent=1594` / `defects=1592`。覆盖 `sdr_signal_overview`、`baseband_save`、
  `ft8/fst4` 编解码、`adsb/rds/apt/aprs/acars` 解调、`mount_*`、`pointing_*`、
  `gimbal_move`、`ntp/evm/anr/squelch` 等。
  这一批只用脚本做「纯插入」，不改任何既有语句：AST 保证插入点落在 handler
  body 第一句之前，插完 `py_compile` 通过、8 个 agent 测试文件 94 passed。
  总量仍远高于基线，棘轮测试保持 xfail，**不抬基线**。
  批次 S 收口 `sdr_backend.py` 38 处「能力探测与降级」：`silent=1556` /
  `defects=1554`。覆盖 RTL-SDR 的发射就绪检查、多普勒读数、音频回退、频谱
  单帧、回退枚举的序列号/调谐器型号、pyrtlsdr 导入失败拉起 rtl_tcp、增益表
  载入、环形读链路丢失、rtl_tcp 回收 poll、频率范围协商、调谐回读不可用、
  AGC 两路、PPM 属性赋值、直采两路、偏置供电、AISDR Mini WebSocket；
  SoapySDR 的范围读取/枚举条目转换/天线列表/带宽选择；USRP 的频率、采样率、
  增益、收样本；PlutoSDR 的 USB 枚举逐个、网络探测、URI 回落、`rf_bandwidth`；
  以及管理器侧的枚举别名、设备清单文案与 VFO 增删查。
  分级口径与前几批一致：逐设备/逐候选/逐块的回退一律 `debug`（回退枚举会对
  每台设备试 USB 字符串与调谐器型号，USB 枚举会连试三个地址，写 `warning`
  会刷屏）；`_ring_read` 那处已有 `_mark_link_lost` 记账，补一条 `debug`
  把原始异常留在日志里，避免只看到「已断开」却查不到原因。
  批次 T 收口控制面 `core/controller.py` 20 处：`silent=1536` / `defects=1534`。
  覆盖主增益解析、重试关闭后端、后端 `start_audio` 两代签名、极简鉴频、
  后端 `read_audio` 两代签名、调制识别、解码器模块导入、TLE 来源分析、
  过境一致性对拍、过境预测、卫星调谐、录制器打开/快照/起点事件/关闭、
  远程控制与 Web 服务启动、ANR 噪声底学习。
  分级口径：这些都是「可选能力缺失 / 后端不支持」的降级，调用方已经拿到
  `{"error": "not_available"}`、空块或 `None`，日志用 `debug` 记原始异常
  即可；两处**签名自适应**（`start_audio`/`read_audio`）里 `TypeError` 是
  正常分支，必须用 `debug`——写成 `warning` 会让每次调用刷两条。
  批次 U 收口 `device_manager.py` 10 处：`silent=1526` / `defects=1524`，
  全仓 catch-all 处理器 2940→2938。覆盖写采样率/频率/增益失败（三处
  `_fault` 之前补原始异常）、建链失败、播放器创建失败、读线程读样本失败、
  有界队列投递/取块、音频链逐块处理。
  这一批有两处是**把 catch-all 收窄成精确类型**而不是加日志：`raw_q.put`
  只会抛 `queue.Full`、`raw_q.get` 只会抛 `queue.Empty`，原来
  `except Exception: continue` 会把真正的编程错误也吞掉；收窄后语义更准，
  也自然从静默清单里消失。两处高频泵（读样本、逐块处理）用「首个留痕 +
  后续只计数」的一次性标志，避免每 20 ms 刷一条。
  批次 V 收口运行时快照读取 `runtime_sources.py` 10 处：`silent=1516` /
  `defects=1514`。覆盖属性读取与回调（`_call_or_value` 两处）、连接态
  探测两路、重连状态读取、字段别名读取、NMEA 时间组合、ZDA 时间解析、
  读停顿来源适配器与后端回落。
  这一批的分级理由是**快照必须永远能出**：这些读取都在「给 UI/网关拼一份
  只读快照」的路径上，任何一处抛错都会让整份快照失败；因此逐处回退到
  `None`/`False` 并留 `debug`，读不到就如实写「缺」，绝不猜一个值。
  批次 W 收口 GNSS 监控读取 `gnss_monitor.py` 8 处：`silent=1508` /
  `defects=1506`。覆盖 `SerialGNSSReader` 两条导入路（相对/包外，后者失败
  升 `warning`——那是「本机没有串口能力」的真实事实）、`reader.start()`
  抛错、连接态读取、`get_fix` 抛错（走 `_publish_lost` 并返回
  `source="none"`）、GSV 帧、最近 RMC、GSA 三处透传。
  这条链是桌面每秒轮询的单一入口：透传层任何一处抛错都会让天空图/授时
  判定整块失效，因此全部「回退到空值 + 留痕」，绝不向上抛；
  GNSS 掉线时用户看到的仍是「无定位」，日志里能查到是哪一项读失败。
  批次 X 收口子代理 `subagents.py` 8 处：`silent=1500` / `defects=1498`。
  覆盖子代理深度读取、工具名清单、工具定义表、单条定义跳过、`input_data`
  序列化回落 `repr`、上下文 token 估算、工具执行异常（已作为 tool 消息回灌
  模型）、`max_concurrent` 转 int。
  这一批里「工具执行异常」特意只用 `debug`：异常正文已经作为 tool 消息交给
  模型并计入 `outcome="error"`，再写 `warning` 会把一次正常的工具失败
  重复报给操作员；其余是视图/上下文拼装时的降级，缺项就退到空集或 0。
  批次 Y 收口卫星跟踪与两级指向 14 处：`silent=1486` / `defects=1484`。
  `sat_tracker.py` 7 处（联网刷新请求异常交回调用方、时间引擎读数退墙钟、
  TLE 缓存目录不可用、`EarthSatellite` 构建失败、时钟守卫观测、多普勒
  变化率、过境预测）；`pointing_session.py` 7 处（粗指向、赤道仪能力、
  精调、Abort、粗/精状态轮询、图像解算回调）。
  分级：`EarthSatellite` 构建失败用 `warning`——那是「这颗星的 TLE 不可用，
  本次跟踪不会建立」的真实失败，操作员需要看见；其余回调失败已经写进
  `PointingSnapshot` 的 FAILED 文案，日志补 `debug` 记原始异常即可。
  批次 Z 收口代码编辑与天空工具 13 处：`silent=1473` / `defects=1471`。
  `code_editor.py` 7 处（git 可用性探测、`py_compile` 子进程、自定义测试
  命令、热加载、git 提交、git 状态、回滚）；`sky_tools.py` 6 处（时间引擎
  退墙钟、月球采样、`jd_to_utc` 格式化、中文星名匹配、星官名查询、全景
  的 `time_source` 标注）。
  两处共同点：失败原因都已经写进返回值/结构化结果（`results["tests"]`、
  `time_source`、`at_utc`），日志只补原始异常；`at_utc` 留空而不是编一个
  时刻，`time_source` 记 `wall_clock` 而不是冒充时间引擎。
  批次 AA 收口调制积木与多普勒定轨 13 处：`silent=1460` / `defects=1458`。
  `modulation.py` 7 处（调制/解调/星座质量/误码/链路误码/眼图/RRC 抽头，
  全部返回 `_err(e)` 或 `ToolResult(False, ...)`）；`orbit_determination.py`
  6 处（裸 IQ 旁注采样率、skyfield 惯性框架回落字符串 `J2000`、JPL 星历
  回退 Meeus 月球理论、多普勒定轨诚实错误、天空图出图、收敛曲线出图）。
  分级：这些都是「工具失败但已结构化返回」的路径，调用方拿到的是可读
  错误而不是异常；日志用 `debug` 记原始异常，避免与用户可见的错误文案
  重复。星历回退那一处是**有意的降级**（JPL 不可用仍能算月球），所以只
  记 `debug`，不把「本机没下载星历」报成故障。
  批次 AB 收口启动序列 / 诊断守卫 / 发射门 19 处：`silent=1441` /
  `defects=1439`。`startup_sequence.py` 7 处（sounddevice 导入、音频设备
  枚举、条目解析、`windows_setup` 导入、`start_audio` 枚举、体检里的驱动
  与音频两项）；`diag_guard.py` 6 处（进度 JSON 原子写、读 JSON、读进程
  命令行、进程清单、`poll()` 返回码、stderr 尾巴）；`tx_guard.py` 6 处
  （读 HAL 信息、`device_alive`/`is_underrun` 检查抛错、参数下发失败、
  写波异常、暂停接收失败）。
  发射门这一批有一条硬口径：两处「检查器自己抛错」都往保守方向降级——
  `device_alive` 抛错按掉线、`is_underrun` 抛错按欠载，宁可停发也不续发；
  参数下发/写波/暂停接收三处是「拒绝发射」的真实失败，原因码与文案已经
  给到调用方，日志补 `debug` 记原始异常。
  批次 AC 收口同步积木与天气/观测计划 12 处：`silent=1429` / `defects=1427`。
  `sync_tools.py` 6 处（FLL 锁频、符号同步、GMSK 调制/解调、频率轨迹、
  Costas 载波恢复，全部返回 `_err(e)`）；`sky_weather.py` 6 处（注入天气源、
  open-meteo 请求、晨昏时刻退固定窗口、天体趋势、可见天体清单、过境降级）。
  口径：晨昏时刻算不出时退回 20:00–06:00 固定窗口并标 `twilight_mode=
  fallback`，天体/过境失败写进 `notes`/`degraded` 让调用方看见缺项；日志只
  补 `debug` 记原始异常，不把「本地天气源不可用」升级成全局故障。
  批次 AD 收口音频输出与设备枚举 10 处：`silent=1419` / `defects=1418`，
  `whitelisted=1` / `whitelist_stale=0`。`audio_out.py` 5 处（模块级
  `sounddevice` 导入、`start()` 打开流、`write()` 单块、重采样、`set_gain`）；
  `audio_device_manager.py` 5 处（模块级导入、设备项字段规范化、`query_devices`
  返回值两路迭代回落、监视循环指纹计算）。
  这一批顺带做了**守正**的一步：`audio_out.py` 的模块级导入原先靠
  `scripts/swallow_whitelist.json` 豁免，现在自己写 `debug` 留痕，豁免失去
  依据（扫描器报 `whitelist_stale=1`），因此把该条从白名单删除，白名单只剩
  `scripts/hw_acceptance/ring6_sky_mode.py` 的 `_moon_reference`（skyfield +
  仓库外 de421.bsp 的真实外部边界）。`tests/test_swallow_guard.py` 的实数
  钉扎同步改为 `len(entries) == 1`——白名单只减不增，能自己留痕的边界不许
  再占豁免名额。分级：`query_devices` 本身失败用 `warning`（整块枚举拿不到，
  是能力缺失）；条目字段非法、DeviceList 不可迭代、按索引也失败、指纹算不出
  都只是单个设备/单轮轮询的降级，用 `debug`，且枚举结果始终是**空列表或跳过
  该项**，绝不编造设备。
  批次 AF 收口代理主循环 `agent.py` 19 处：`silent=1394` / `defects=1393`。
  覆盖克隆目标校验两条子进程失败、地面站配置读取（损坏按未配置）、天文
  时间的引擎退墙钟（`time_source` 已写 `system_fallback`）、工具选择四路
  （定义表、预算、分类表、选择器）、会话事件流读取、未确认硬件槽位、
  重复守卫的参数规范化、并发执行核兜底、流式请求失败（错误已回传调用方）、
  `tool_calls` 的 token 估算、观测层三段状态（会话日志/hook/子代理）、
  `/hooks` 与 `/session` 两个斜杠命令的清单读取。
  口径：这 19 处**全部已有用户可见或结构化出口**——克隆校验的失败原因串、
  `time_source=system_fallback`、工具选择「宁可超预算也不静默失去工具」、
  观测层的 `broken`/`available=False`、斜杠命令的「暂无」文案。日志一律
  `debug` 补原始异常，不把一次可降级的读取失败升级成 warning。
  批次 AG 收口卫星接收计划与硬件抽象层 11 处：`silent=1383` /
  `defects=1382`。`sat_reception.py` 6 处（时间引擎读数失败→显式
  `time_basis_unavailable` blocker 且**不退回墙钟**、本地 TLE 缓存读取失败、
  内置 TLE 快照导入失败、过境预测失败→`reason` 带异常类型、档案查询失败→
  `archive_unavailable` blocker、星历档案读取失败→`needs_tle` 保持
  `unknown`）；`hal.py` 5 处（Soapy `getHardwareKey` 失败→设备名报「未知」、
  VISA 单台资源跳过、SCPI 查询失败→返回「查询失败: …」、Soapy 与 VISA
  两处枚举失败→清单里如实写「…错误」条目）。
  口径：这一批**没有一处把失败藏起来**——计划用 blocker 明确拒绝执行，
  设备清单用错误条目明示不可用，SCPI 查询把异常正文交给调用方；日志只补
  `debug`。特别地，时基不可用时计划**不退回墙钟**（宁可不出计划，也不给
  假过境窗）。
  批次 AH 收口星图解算与 Web 网关 10 处：`silent=1373` / `defects=1372`。
  `sky_solve.py` 5 处（tetra3 导入非 `ImportError` 异常、Tetra3 初始化、
  `solve_from_centroids` 调用、tetra3 与 ASTAP 两处赤道→地平换算）；全部
  已结构化返回 `{"ok": False, "error": "solver_error"}`，日志只补原始异常。
  `web/server.py` 5 处（WebSocket 首帧状态下发失败、后端 `is_connected()`
  读取失败按未连接、`_backend_value` 单字段读取失败按未知、整体运行时快照
  失败先退回逐项快照、两路都失败按空快照）。
  口径：**连接态与读数一律宁缺勿假**——读不出就报「未连接/未知/空」，绝不
  沿用上一次值；首帧失败不关连接，前端仍可主动 `get_status`。
  批次 AI 收口云台控制、三路一致性校核与指向流水线 12 处：`silent=1361` /
  `defects=1360`。`gimbal.py` 4 处（`ping` 失败按不可达、IMU 与旋转器两路
  姿态回读失败——**两路都失败才撤销 `pose_valid`**，绝不沿用过期「已对准」、
  扫描单点 RSSI 读不到记 `None`）；`sat_consistency.py` 4 处（过境校核与
  时间一致性校核各自的 skyfield / sgp4 路径建立失败，`reason` 已写明哪条
  路径不可用）；`sky_pointing_pipeline.py` 4 处（观测时刻转儒略日、地平
  坐标反算 RA/Dec、解算器抛异常、赤道→地平换算）。
  口径：全部已结构化返回可机读原因（`reason` / `_fail` 码），日志只补原始
  异常；云台姿态这一批的硬约束是「读不到就撤销有效性」，不允许上层拿旧
  姿态当本次对准证据。
- **2026-12-14 七次整组全量**（HEAD `513a4cd1`，批次 AD–AI 之后）：
  - 根套件组 0：`5307 passed / 5 skipped`（20:58，0 failed）
  - 根套件组 1：`8303 passed / 8 skipped / 1 xfailed`（34:29，0 failed）
  - `mbdsdr_ai/tests`：`3306 passed / 14 skipped`（3:36）
  - 三处合计 **16 916 passed / 27 skipped / 1 xfailed / 0 failed**；
    唯一 xfailed 仍是 K06 棘轮（`strict=True`），不是新红。
  - 同轮扫描读数：`silent=1361` / `defects=1360` / `whitelisted=1` /
    `whitelist_stale=0`。
  批次 AJ 收口七个小模块的 14 处 **ERROR 级**静默：`silent=1347` /
  `defects=1346`。`audio_out.py`（`stop()` 的 stop/close 两路）、
  `module_graph.py`（源模块断开、模块图反向停止）、`multi_user.py`
  （共享后端 start/stop，**用 `warning`**——启动失败用户只表现为收不到
  数据、停止失败下次会撞句柄占用）、`new_spacetime.py`（`utc_to_jd` /
  `jd_to_utc` 的 skyfield 时标回退，用整进程只报一次的 `_log_ts_fallback`，
  避免每次天文计算刷屏）、`sandbox.py`（临时文件删除、工作目录清理）、
  `spacetime_features.py`（订阅回放、广播单订阅者失败）、`time_baseline.py`
  （后台同步重试、重置旧实例）。
  这一批的价值是**把 ERROR 级从 35 处降到 21 处**：ERROR 级是扫描器眼里
  「异常被完全吞掉、无任何记录」，比 WARN 级更接近真实事故形态。
  批次 AK 继续收口十个模块的 ERROR 级与相邻 WARN 共 15 处：`silent=1332` /
  `defects=1331`，**内核 ERROR 级 21→10**。`aprs_parser.py`（注释/气象段
  解析、位置中枢上报）、`position_service.py`（订阅者回调）、`adsb_map.py`
  （位置中枢上报）、`builtin_tle_meta.py`（来源表生成失败按空表）、
  `device_owner.py`（损坏证据理由写入）、`guardian.py`（快照单文件复制）、
  `playback.py`（mmap 关闭）、`web/streamer.py`（广播投递异常与死连接关闭）、
  `sstv_decoder.py`（三处 scipy 不可用降级 + WAV 读取失败正文回传）、
  `sky_tools.py`（星官索引缓存附加）。
  口径：这十处**全部已有结构化返回值或显式降级**（空表、空列表、unknown
  模式、`success=False` 正文），日志只补 `debug`；`position_service` /
  `adsb_map` 两处特别写明「本帧仍返回结果，只是地图少一个点」，避免把
  可观测性故障误当解码失败。
  批次 AL 收口剩余 10 处内核 ERROR 级：`silent=1322` / `defects=1321`，
  **`mbdsdr_ai/` 内 ERROR 级清零（10→0）**。`__init__.py`（Windows DLL
  引导失败不再静默）、`core/mcp_server.py`（shutdown 断开外部 MCP 客户端）、
  `limesuite_params.py`（LimeSDR 停止流）、`nanovna_dump.py`（重试前半开
  连接清理）、`orbit_determination.py`（skyfield `framelib` 不可用改试
  `frames`）、`sat_pipeline_runner.py`（进度回调）、`satellite/tracker.py`
  （下行目录回落内置表）、`self_evolution.py`（回归 pytest 失败退静态检查，
  留痕避免「只做了静态检查」被当成跑过测试）、`skill_registry.py`（技能
  激活事件分发）、`tx_guard.py`（拒绝计数写入后端失败）。
  这一批之后，**`mbdsdr_ai/` 内 ERROR 级为 0**；内核 1894→253 的降幅里
  剩下的 253 处全部是 WARN 级「降级有返回值」。批次 AL 时 1322 处的分布是：
  桌面 671（`main_window.py` 372）、内核 253（全部 WARN）、`scripts/` 222、
  `tests/` 124、`experiments/` 32、`tools/` 15 —— 内核不再有「异常被完全
  吞掉、零记录」的形态。
  批次 AM 收口 SDR/GNSS **真机验收**工具链 14 处：`silent=1308` /
  `defects=1307`。`scripts/gnss_diag.py` 4 处（候选串口关闭、`reader.start`
  抛异常、收尾关闭、`stdout.flush`）、`scripts/sdr_diag.py` 3 处（产品错误
  树导入失败、收尾关闭设备、阶段记录反序列化）、
  `scripts/hw_acceptance/common.py` 4 处（RTL 设备计数、设备字符串枚举、
  设备枚举回落、`open_controller` 失败清理）、
  `scripts/hw_acceptance/ring1_connection.py` 3 处（tuner 识别、连接失败、
  循环后末检）。
  口径：这些脚本的失败**本来就写进 `stages` / `checks` / 错误清单**给操作员
  看，日志只补 `debug` 记原始异常。为什么专门收这一组：它们正是「SDR 插着
  时到底能不能验收」的证据生成器——工具自身静默失败会让环判 SKIP/FAIL
  看起来像「没插设备」，与「不伪造硬件数据」同一条红线。
  批次 AR 收「GUI 冒烟 / 路线图阻塞判定 / 工具一致性」10 处：`silent=1231` /
  `defects=1230`。`scripts/gui_panel_smoke.py` 4 处（主题导入、`Theme.apply`、
  单面板构造失败、`sendPostedEvents(DeferredDelete)` 清不掉延迟删除）、
  `scripts/check_roadmap_blocking.py` 3 处（逐标的 claim 状态解析失败 →
  `UNKNOWN` 且原因可见、claim 台账整体读不到、`stdout` 切 UTF-8 失败）、
  `scripts/ai_tool_consistency.py` 3 处（取 handler 源码失败返回空串＝没扫到、
  取 lambda 内被调函数源码失败、`tokenize` 去注释失败退回含注释扫描）。
  口径：这 10 处结论**本来就有可见出口**（报告 `applied=False` 行、
  `UNKNOWN` 行带缺失字段、`source_scanned` 口径），日志只补 `debug` 原始异常；
  两处特别写明「返回空串＝没扫到，不冒充通过」，避免一致性扫描把「没扫到」
  读成「没有漂移」。
  批次 AS 收「AI 指导/意图回归、文化长廊、空间包导出、解码灵敏度」10 处：
  `silent=1221` / `defects=1220`，`ratchet_violations` 185→181。
  `scripts/ai_guidance_smoke.py` 2 处（Agent 配置读不到按空配置继续、修复建议
  投递失败）、`scripts/ai_intent_regression.py` 2 处（单用例客户端异常记
  `client_exception` 不冒充通过、短超时探针终态）、`scripts/culture_gallery.py`
  2 处（`sendPostedEvents` 延迟删除残留、文化条目元数据读取）、
  `scripts/export_spatial_bundle.py` 2 处（过境预测失败原样进 `blockers`、
  解调失败原样进 `derr`）、`scripts/decode_sensitivity.py` 2 处
  （AIS / ADS-B 解码异常记 `decode_error:<类型>`）。
  口径：这 10 处结论**本来就有可见出口**（`blockers` / `derr` /
  `decode_error:` 前缀 / `client_exception` 终态），日志只补 `debug` 原始异常，
  不改判定；特别写清「解调/解码失败仍按失败计，只是日志留痕」，避免把留痕
  误读成「改成通过了」。
  批次 AT 收「审计/自检脚本」9 处非 repro 静默：`silent=1212` / `defects=1211`，
  `ratchet_violations` 181→173。`access_layer_fault_injection.py` 1 处（场景
  抛异常仍记失败并带 `exception` 正文）、`audit_source_text_pins.py` 1 处
  （取源码片段失败返回空串＝「片段不可用」，不冒充已校验）、
  `audit_unclaimed_changes.py` 1 处（路径归一化失败→台账里查不到这个名字）、
  `check_generated_artifacts.py` 1 处（检查抛异常记 `error`＝红，不能读成
  「没差异」）、`head_symbol_check.py` 1 处（读取进程收尾失败改 `kill`）、
  `perf_probe_deep.py` 1 处（CPU 名退回 `platform.processor()`）、
  `report_token_dual_values.py` 1 处（`stdout` 切 UTF-8 失败）、
  `system_diag.py` 1 处（单侧 runner 崩记 `runner_error`）、
  `ui_interaction_audit.py` 1 处（窗口标题取不到退回类名，仍算「确实弹了窗」）。
  口径：这 9 处**结论本来就在报告/返回结构里可见**（失败正文、`error`/`runner_error`、
  空串＝没取到、类名兜底），日志只补 `debug` 原始异常；三处特别写明
  「空串/`error` 不冒充通过」的语义，防止留痕被读成判定放宽。
  批次 AU 收「公理检查器 + 硬件自检 + 引导工具 + MCP 桥 + 卫星实测脚本」50 处：
  `silent=1162` / `defects=1161`，`ratchet_violations` 173→170。
  `tools/axioms/checks.py` 7 处（A01/A02/A05/A13 取表达式或断言源码失败、
  `_literal_text`/`_receiver_text` 返回空串、A14 豁免表读不出来按空表）、
  `tools/axioms/model.py` 2 处（一元运算/比较求值失败按「非常量」）、
  `tools/axioms/survey.py` 1 处（检查器自身崩溃已记 `<scanner>` 条目）、
  `tools/hw_selfcheck/selfcheck.py` 3 处（命令未预期异常、用户名/组读取失败、
  模块探测失败）、`tools/onboarding/onboard.py` 2 处（IQPlayback 回读验证异常、
  频谱图生成失败——原因本来就在 `evidence` 里）、`mbdsdr_mcp_client.py` 3 处
  （关 WebSocket 失败、`tools/list` 与 `tools/call` 失败——原因本来就在
  JSON-RPC `error.message` / `isError` 正文里）、`experiments/` 20 处
  （`satellite_rx/scripts` 的 `stack_up` 8 / `passes_leo` 2 / `sat_radar` 2 /
  `sat_catch` 1 / `pass_recorder` 2 / `mbdsdr_ctl` 2，加
  `nanovna_rh770/scripts` 的 `vna_capture2` 2 / `vna_capture3` 1，加实验入口
  `exp_digital_modes` 1 / `exp_fhss_detection` 1 / `exp_llm_baseline` 2 /
  `exp_ota_run` 3 / `exp_sstv_identification` 3 / `exp_weak_model_toolcall` 1 /
  `satellite_rx/data/check_tles` 1）。
  口径：`experiments/` 这批正是「SDR/GNSS 插着时怎么实测」的脚本，失败信息
  本来就打印给操作员（`[warn]`、`{"ok": False, "error": ...}`、跳过坏 TLE），
  日志只补 `debug`；三处**进程/串口收尾失败**（录音进程、串口关闭）特别注明
  「没关干净会让下一次打开报占用」，避免把「没释放」读成「硬件坏了」。
  一处**如实降级说明**：`exp_weak_model_toolcall` 刻意
  `logging.disable(WARNING)`（论文数据要纯净），所以那行 `debug` 只在放开
  日志级别时才可见——不把「写了留痕」读成「运行时会打印」。
  批次 AV 收 1 处（`docs/learn/phase14/pass_predict.py` 在线拉 TLE 失败——
  原因本来作为返回值正文交给调用方，日志补同一份）：`silent=1161` /
  `defects=1160`。同批**按实测对齐一条 spec 事实**：原文把
  `astronomy.compute_refraction` 与 `astronomy/refraction.py` 一起写成
  「两个 API-only 入口」，实测只有后者是 API-only（全仓引用仅
  `atmosphere.py` 的口径注释与 `tests/test_refraction.py`），前者有产品调用方
  （`agent.py` 指向引导、`pointing_solver.py` 求解器、`astronomy.py` 内部两处），
  调用面已写进 `mbdsdr_ai/astronomy/refraction.py` 的模块文档。
  这类按实测对齐的价值在于：把有调用方的函数写成「没人用」，会让后续清理误删。
  批次 AW 收 **GNSS/GPS 内核** 14 处：`silent=1147` / `defects=1146`，
  `ratchet_violations` 170→168。`gnss_orientation.py` 3 处（标准 NMEA 解析器
  不可用时退回宽松解析、GSV 校验和不可判的行跳过、numpy 缺失退回仅航向估计）、
  `gnss_timestamps.py` 2 处（包内/扁平两路 `NMEAParser` 导入失败——两路都失败才置
  `None`，后续按无 GNSS 处理）、`gnss_tools.py` 1 处（读运行时 GSV 快照失败＝
  「没有真实观测」）、`gps_bit_sync.py` 3 处、`gps_ca.py` 2 处、`gps_nav.py` 3 处
  （工具返回 `ToolResult(success=False, content="…失败: 原因")`，日志补同一份）。
  口径：这 14 处**结论本来就写给调用方/模型**（`skipped` 计数、`note` 里的
  「numpy 不可用」、`success=False` 正文），日志只补 `debug`；`gnss_timestamps`
  特别注明「两路导入都失败才置 `None`」，避免把「解析器缺失」读成「没有星历」。
  批次 AX 收**信号处理/帧协议工具** 10 处：`silent=1137` / `defects=1136`，
  ratchet 保持 168。`bch_codecs.py` 3 处（生成式推导、编码、译码）、
  `blind_param_est.py` 3 处（调制识别、符号率估计、滚降系数估计）、
  `ccsds_tools.py` 4 处（帧构造、ASRTU 遥测解帧、比特层同步、IQ 解调+同步）。
  口径：这 10 处**错误正文本来就随 `ToolResult(success=False, content="…失败: 原因")`
  返回给模型**（CCSDS 另有 `_err()` 统一信封），日志只补 `debug` 原始异常；
  不把「日志里没写」当成「没失败」，也不把留痕读成判定放宽。
  批次 AY 收**第三方数字语音/软件无线电适配器** 12 处：`silent=1125` /
  `defects=1124`，ratchet 保持 168。`m17_adapter.py` 4 处（CRC / 卷积码 /
  4FSK 往返、LSF 构造）、`op25_adapter.py` 4 处（NID 解码与往返、IMBE 解析、
  Phase2 信息）、`sdrsharp_adapter.py` 4 处（设备枚举、窗函数、FFT、插件契约）。
  口径同 AX：这些适配器的错误正文都已随 `ToolResult(False, "…失败: 原因")`
  返回，日志只补 `debug`。为什么专门收这一组：它们正是「SDR 插着但第三方
  工具/插件不可用」时唯一能看到的原因来源，静默会让失败看起来像「设备没插」。
  批次 AZ 收**在线接收/集群无线电适配器** 12 处：`silent=1113` / `defects=1112`，
  ratchet 保持 168。`openwebrx_adapter.py` 4 处（FFT 规划、调色板、FFT 平均、
  设备适配）、`sdrtrunk_adapter.py` 4 处（grant、affiliation、snapshot、
  状态转换检查）、`urh_adapter.py` 4 处（调制、解调、位判决、同步字检测）。
  口径同 AY：错误正文已随 `ToolResult(False, "…失败: 原因")` 返回，日志只补 `debug`。
  批次 BA 收**业余无线电传输与外部在线 API** 8 处：`silent=1105` / `defects=1104`，
  ratchet 保持 168。`pat_adapter.py` 4 处（传输方式列举、B2F 编码/解码、MID 列表）、
  `openapi_integration.py` 4 处（ISS 位置、在轨人员、天气、附近航空器——一律
  `{"success": False, "error": 原因}`）。口径：在线 API 失败**不是**产品失败，
  但必须留下「哪次请求为什么失败」，否则「没有数据」会被误读成「天上是空的」。
  批次 BB 收**空间天气 / 帧布局 / 时空时间轴** 12 处：`silent=1093` / `defects=1092`，
  ratchet 168→166。`space_weather.py` 4 处（六项并发采集中单项失败记在样本
  `error` 字段、站址配置读不到按未设置、最新快照读不出、快照落盘失败）、
  `frame_layout_tool.py` 4 处（PyYAML 可选依赖缺失只支持 dict spec、布局加载/
  字段提取/CRC 校验）、`new_spacetime_timeline.py` 4 处（坏 TLE 跳过、峰值细扫
  失败保留粗扫、单个 NTP 服务器异常换下一个、轨道根数解析失败跳过）。
  口径：这 12 处**失败都已写进返回结构**（样本 `error`、`ToolResult` 正文、
  跳过计数），日志只补 `debug`；两处特别注明「保留粗扫/不造假峰值」与
  「没配置站址就按未设置」，避免把缺省值读成真实测量。
  批次 BC 收**桌面 SDR 图形界面适配器** 12 处：`silent=1081` / `defects=1080`，
  ratchet 保持 166。`cubicsdr_adapter.py` 3 处（调色板、VFO 状态机、drag-tune）、
  `gqrx_receiver.py` 3 处（AGC、IQ 校正、接收机创建）、`hdsdr_adapter.py` 3 处
  （RF 增益计算、带宽预设、增益表）、`inspectrum_adapter.py` 3 处（带宽/周期/
  占空比测量）。口径同 AY/AZ：错误正文已随 `ToolResult(False, …)` 返回，日志补 `debug`。
  批次 BD 收**气象卫星下行链** 12 处：`silent=1069` / `defects=1068`，ratchet 保持 166。
  `fengyun_sat.py` 3 处（FY-4 IQ 解调、PNG 落盘、工具侧读 IQ 失败）、
  `lrpt_vcdu.py` 3 处（段重组、熵解码、PNG 落盘）、`ardop_adapter.py` 3 处
  （星座图、帧构造、状态机）、`js8call_adapter.py` 3 处（子模式、编码、解码）。
  口径：这些失败**都带 `stage` 或「…失败: 原因」正文**（面板/模型可见），
  日志只补 `debug`；FY-4/Meteor 的 `stage` 是排障关键（demod / frame_sync /
  reassemble / entropy_decode / save_png），静默会让「段不全」看起来像「没信号」。
  批次 BE 收**轨道传播 / 过境捕获 / 指向解算** 12 处：`silent=1057` / `defects=1056`，
  ratchet 166→164。`orbit.py` 3 处（TLE 下载线程异常原样上抛、单星取 TLE 失败
  返回 None、过境预报取 TLE 记录失败）、`pass_capture.py` 3 处（采集循环异常、
  录制器 close 失败——句柄没关会被资源哨戒算泄漏、恢复调谐失败）、
  `pointing_solver.py` 3 处（折射修正按 0、视差角置 None、时间引擎不可用回退
  墙钟）、`skyengine/satellites.py` 3 处（COSPAR 解析返回空串、NORAD 解析返回
  None、升落扫描单点传播失败跳过）。口径：`None`/空串一律是「没解出来」的
  占位，日志只补 `debug`，不把缺省值写成测量值；`orbit` 的下载线程异常本来
  就要原样上抛给调用方，日志只记是哪个 URL 失败。
  批次 BF 收**剩余第三方无线电/观测软件适配器与 DSP 块** 12 处：`silent=1045` /
  `defects=1044`，ratchet 保持 164。`xastir_adapter.py` 3 处（APRS 对象编码、
  帧解码、地理围栏）、`sigdigger_adapter.py` 3 处（信道检测、调制识别、峰值
  检测）、`gpredict_adapter.py` 2 处（粗采样站位解算失败置 None、时间引擎
  不可用回退墙钟）、`r2cloud_adapter.py` 2 处（调度 `schedule_failed`、
  元数据 `meta_failed`）、`gnuradio_blocks.py` 2 处（无 scipy 时
  `_design_taps` 退矩形窗、`process` 走手写内插抽取）。口径：前两个适配器的
  失败已随 `ToolResult(False, "…失败: 原因")` 返回；`gnuradio_blocks` 两处
  **是降级不是等价实现**（通带不等波纹、边界效应不同），必须留痕，否则会被
  当成设计好的滤波器读。
  批次 BG 收**设备接入面** 12 处：`silent=1033` / `defects=1032`，ratchet
  164→158。`preconnect.py` 3 处（读配置失败按未配置、保存/清除预配置失败）、
  `usb_hotplug.py` 2 处（SetupAPI 探针失败、探针抛异常，一律报
  `PROBE_FAILED` 而不是「设备不在」）、`device_gateway.py` 2 处（配置态 SDR
  状态读取失败、运行时快照整体读不到 → `sdr.live`/`gnss` 同时记缺失）、
  `device_identity.py` 2 处（canonical 键解析失败降级临时身份、别名解析失败
  按空别名）、`device_owner.py` 1 处（进程启动时刻读取失败按 `PROC_UNKNOWN`，
  宁可拒连也不清掉活着的持有者）、`sdr_tools.py` 2 处（枚举失败跳过预配置
  提示、运行时快照不可用退回 `mgr.gnss`）。这一组正对「SDR 和 GNSS 时刻都
  插着」：**「探不出来」与「确认没插」必须分开**，否则拔设备与探针故障在
  面板上是同一行字。
  另记一条**不为省事而改历史**：复核 `error-code-visibility.md` 时发现该表
  「修复前/修复后」两列的 `sdr_tools.py` 行号已与现树不符（如 `no_rssi` 现
  8757、表内 7846），但那是当轮审计的时间点快照，机械平移等于改写历史证据，
  故**保持原样**；今后新增引用一律走四元组 + 基准提交。
  批次 BH 收**会话日志 / 模型管理 / 自进化 / 评判与干扰评估** 12 处：
  `silent=1021` / `defects=1020`，ratchet 158→157。`session_log.py` 3 处
  （初始化建目录失败、事件序列化失败、事件写盘失败——一律停写并留痕，
  因为「没日志」最容易被读成「没事件」）、`model_manager.py` 3 处
  （工具参数二次解析失败原样回传、弱模型 JSON 直解失败、容错修复仍失败
  按无调用处理）、`llm_judge.py` 2 处（LLM 评判失败回退规则分、评判响应
  解析失败回退默认 5 分——两处都是**占位分不是真实评判**，必须留痕）、
  `self_evolution.py` 2 处（`py_compile` 自身执行异常按不通过、真实文件
  回滚失败立刻中止）、`interference_eval.py` 2 处（干扰合成/评估失败）。
  **口径新增（`scripts/repro/` 不入白名单）**：剩余 113 处全部在
  `scripts/repro/` 的 25 个**带日期的一次性复现/剖析脚本**里。按
  `scripts/swallow_whitelist.json` 的四问（外部边界 reason + user_visible +
  覆盖测试 + trigger 源码级校验），它们一条都不成立——不是第三方/网络/硬件
  边界，也没有覆盖测试，硬登记会被门禁判「不合格」。所以**不登记、不放宽
  闸门、不为了降数字去改一次性脚本**：它们不进产品面质量口径，数字保持
  可见，逐批推进只在 `mbdsdr_ai/` 与 `scripts/`（非 repro）上做。
  批次 BI 收**卫星下行/服务链路** 12 处：`silent=1009` / `defects=1008`，
  ratchet 157→155。`sat_links.py` 3 处（链路书签、卫星档案、频率反查）、
  `sat_links_fetch.py` 2 处（下载线程原始异常对应关系、单星发射机库拉取失败
  ——后者下面还有 `warning`，这里补 `debug` 是为了对上 URL/NORAD）、
  `sat_profile.py` 2 处（卫星参数、帧布局）、`tc_uplink.py` 3 处（TC 帧构建、
  TC 帧解析、PCM/PSK/PM 调制）、`doppler_link.py` 2 处（取目标位置失败按
  失效降级、时间引擎不可用不写溯源时刻）。口径：**三对「失败 ≠ 没有」必须
  分清**——`sat_links` 的频率反查失败 ≠「这段频谱没有已知卫星」（后者是成功且
  `hits` 为空）、`tc_uplink` 的解析失败 ≠ CRC 不过（后者是 `CRC=FAIL` 的成功
  返回）、`sat_profile` 的取不到参数 ≠ 该星没有参数。
  同笔重定位：`limitations-register.md` L39 四元组随 `tc_uplink` 顶部增行
  46→49（保留基准 `bc9eaabd`）。
  批次 BJ 收**定位/测向/多普勒/扰动** 12 处：`silent=997` / `defects=996`，
  ratchet 155→154。`df_position` 2 处（阵列测向、TDOA 定位）、`df_amplitude`
  1 处（比幅测向）、`interferometry` 2 处（互相关测向、分辨率/可见度）、
  `fhss_dehop` 2 处（跳频跟踪、解跳解调）、`doppler_compensation` 1 处
  （读源读数失败按空表）、`orbit_perturbation` 2 处（J2 STM 传播、Laplace
  初轨）、`time_format` 2 处（`tzwinlocal`/`tzlocal` 不可用）。
  口径：这批几乎全是「**算不出来 ≠ 值是 0/没有来波**」——`df_position` 与
  `interferometry` 的抛异常路径与「`azimuth_deg is None` 的成功返回」是两条
  不同的路，`doppler_compensation` 的空表是「读不到」而不是「没信号」。
  同笔重定位：`limitations-register.md` L41 两处 schema 行号 406-411→413-418、
  431-434→438-441（`df_position` 顶部增行所致）。
  批次 BK 收**星图叠加 / 天文时基 / 星下点** 13 处：`silent=984` / `defects=983`，
  ratchet 154→147。`overlay_asterisms` 3 处（站址对象转换、星官数据源导入、
  投影函数抛异常）、`astronomy` 2 处（`unix_to_jd` 与过境缺省时刻的时间引擎
  回退）、`ground_track` 1 处（TLE 新鲜度算不出按 `none`）、`new_spacetime`
  1 处（skyfield timescale 回退纯 Python）、`satellite/tracker` 1 处（时间引擎
  回退墙钟）、`sky_calibration` 1 处（档案迁移失败）、`sky_resolver` 1 处
  （行星历表**只保留恒星/DSO**）、`sky_satellites` 1 处（卫星位置计算失败
  → `matched=False` + `reason`）、`spacetime_features` 1 处（引擎不可用按
  `TemporalContext.unknown()`）、`time_baseline` 1 处（NTP 查询异常不改基准）。
  口径：**「缺数据 / 算不出 / 引擎不可用」三者都要留下是哪一种**——尤其
  `sky_resolver` 的行星失败仍会列出恒星，`ground_track` 的 `status=none` 是
  「不知道」而不是「新鲜」。同笔把活文档里的行号按现树重定位：
  `reference-mechanisms.md` `astronomy.py:303-309→306-312`、
  `new_spacetime.py:158-207→160-209`、`:142-190→144-192`；
  `PRD.md` 与 `PRD-现状对照.md` 的 `new_spacetime.py:142-190→144-192`、
  `:121→123`（含 `#L121→#L123` 锚点）。
  **一处自伤当场复原**：按行号批量替换时 `tests/test_astronomy.py:296` 被
  `astronomy.py:296` 的子串匹配误改，读回后已逐行核对并复原——这也是为什么
  行号改写必须「读回逐行核对」，不能只信脚本跑成功。
  批次 BL 收**工具注册 / 协议栈 / 链路校验** 12 处：`silent=972` / `defects=971`，
  ratchet 147→146。`ax25` 2 处（APRS 信息字段解码失败按非 APRS、AFSK 音频
  解调失败按无数据）、`digital_modes` 2 处（`demod` 的包内/扁平两路导入，
  两路都失败才置 None）、`protocol_stack` 3 处（协议解码失败带 `error` 字段、
  列出协议、工具侧协议解码）、`tool_registry` 3 处（形似 JSON 解析失败不造假
  结构化结果、像素投影失败、`gpredict_adapter` 导入失败跳过该检查）、
  `verify_chain` 2 处（验证链整体失败、单项锚点失败照常进 `items`）。
  口径：**空表 / None / 少一项，都必须能查到是哪一种**——`ax25` 的空表不是
  「没有报文」的证据，`tool_registry` 的 `data` 为空不是「没有结构化结果」，
  `verify_chain` 的单项 `ok=False` 要能指出是哪个任务哪条异常。
  本轮无活文档行号需要改：引用集中在 `error-code-visibility.md`、
  `COORDINATION.md`、`axioms-first-run.md` 三份历史记录，按既有口径保持原样。
  批次 BM 收**外部适配器 / 服务链路** 12 处：`silent=960` / `defects=959`，
  ratchet 146→145。`kismet_adapter` 1 处（SSID UTF-8 解码失败回落 latin-1）、
  `mobile_server` 1 处（单连接广播失败标记待清理）、`nanovna_dump` 1 处
  （截图失败照旧回诚实信封）、`osmosdr_source` 2 处（RTL-SDR 型号名/序列号
  读取失败：前者用通用名占位、后者留空不编造）、`remote_control` 1 处
  （请求行解码失败按空行交给 `process_line` 回错误）、`satnogs_adapter` 1 处
  （多普勒曲线非参数类崩溃）、`sdrangel_plugins` 1 处（OGN/FLARM 位域解析
  崩溃）、`tle_fetch` 2 处（单对象取数与群组拉取的失败分类）、`web_bridge_mcp`
  2 处（确认 token 签发失败按不可用拒绝、MCP 后端构造失败回落诚实离线）。
  口径：**「设备读不到字段」与「设备没有这个字段」要分开**——`osmosdr_source`
  的 `serial=""` 是读不到而不是无序列号，`web_bridge_mcp` 的离线桥不是
  「用户拒绝了动作」。
  同笔重定位：`limitations-register.md` L747 与 `learn/nanovna/feature-parity.md`
  的 `nanovna_dump.py:247→249`（顶部增日志行所致）。
  批次 BN 收**任务编排 / 流水线守护** 12 处：`silent=948` / `defects=947`，
  ratchet 145→143。`feature_manager` 1 处（单个特性处理失败只置自身 ERROR）、
  `guardian` 1 处（回滚失败带异常类型回给调用方）、`module_graph` 1 处
  （RDS 解码器构造失败 → 本节点不出 RDS，`None` 不是「没有 RDS 信号」）、
  `pointing_runner` 1 处（驱动器自身故障也发 FAILED 终态）、
  `sat_image_processing` 1 处（增强链失败回失败信封）、`sat_pipeline_runner`
  1 处（阶段异常收敛为失败并带阶段名）、`scheduler` 1 处（cron 解析失败按
  3600s 兜底）、`skill_registry` 1 处（技能正文读取失败）、`star_detect` 1 处
  （内部异常折成 `bad_image` 而不是「没有星」）、`tool_budget` 1 处
  （定义序列化失败按 0 token）、`vna_pipeline` 1 处（TDR 段带 error，其余段
  照常）、`workflow_engine` 1 处（条件求值异常按成立继续）。
  口径：**「失败」与「没东西」不能共用一个返回值**——`module_graph` 的
  `None`、`star_detect` 的 `bad_image`、`scheduler` 的 3600s 兜底，
  都必须能查到是「哪一环坏了」而不是「本来就没有」。
  批次 BO 收**SDR 数字信号处理与解码链** 12 处：`silent=936` / `defects=935`，
  ratchet 143→142。`channelizer` 1 处（抗混叠设计失败停在已排好的级数）、
  `cma_equalizer` 1 处（均衡失败带星座与符号数）、`dsp` 1 处（重采样窗预设计
  失败退回逐帧 sinc）、`fec` 1 处（差分编解码工具失败带工具名）、
  `audio_resampler` 1 处（scipy 不可用改手工 Hann 窗）、`fm_scan` 1 处
  （单频点采集失败跳过）、`background_decoder` 1 处（单解码器异常只标本条）、
  `decode_router` 1 处（逐协议错误进 `protocol_errors`）、`mimo_v2` 1 处
  （硬件时间戳不可用退回墙钟）、`meteor_sat` 1 处（CADU 条目归一化失败计未知）、
  `lrpt_image` 1 处（坏码截断保留已解块）、`lrpt_pipeline` 1 处（Viterbi 失败
  不伪造 CADU）。
  口径：**「用兜底值继续」必须能查出来**——`mimo_v2` 退回墙钟会掉同步精度、
  `dsp` 退回逐帧 sinc 会慢、`channelizer` 停在少数级会留混叠，三者都不是
  「等价实现」。同笔按 §7.7 重定位 `reference-mechanisms.md` D6 四元组
  `lrpt_pipeline.py:143→146`。
  批次 BP 收**动作总线 / 星图 / 资产 / 审计面** 12 处：`silent=924` /
  `defects=923`，ratchet 142→137。`tripo_assets` 3 处（下载/提交/轮询三类异常
  分别归自己的错误码）、`ui_actions` 2 处（执行与撤销失败都把逆操作放回栈）、
  `sky_actions` 1 处（天空动作失败回执）、`sky_hud` 1 处（口语文本失败留空串，
  不编一句假话）、`sky_layer_tools` 1 处（坏 TLE 计入 `degraded`）、
  `time_sync` 1 处（NTP 不可达如实 `reachable=False`）、`golden_regression` 1 处
  （golden 断言失败）、`bounded_read` 1 处（异常原样回传调用线程）、
  `tool_guard` 1 处（连漏记计数都失败时给 `-1` 表示「不知道」）。
  口径：**「降级结果」要能区分是哪一层降的**——`time_sync` 的
  `reachable=False` 与「服务器回了个坏包」不是一回事，`tool_guard` 的
  `total=-1` 是「不知道」而不是「0 条漏记」。
  同笔重定位：`PRD-现状对照.md` P0-11 的 `ui_actions.py:37→40`、
  撤销栈 `:60→63`（顶部增日志行所致，原文两处已各差 1 行）。
  批次 BQ 收**GNSS/定位与解析收尾** 6 处（内核顶层清零）：`silent=918` /
  `defects=917`，ratchet 137→136。`aprs_parser` 1 处（信息字段 latin-1 解码
  失败按「不是可解析载荷」返回骨架）、`atmosphere` 1 处（`GroundStation`
  导入失败置 None 兜底）、`audio_io` 1 处（WAV 读取失败照旧回 `(None,0.0,原因)`）、
  `orbit_dynamics` 1 处（scipy 缺失改纯 numpy RK4——**不是等价路径**）、
  `rtcm3_decoder` 1 处（解不出仍回 `supported=False` 不丢帧）、`rtk_solver`
  1 处（HDOP 算不出给 99 而不是编一个像样的数）。
  口径：**兜底值必须是「明显的异常值」**——`hdop=99` 与
  `supported=False` 都是让调用方一眼能判不可信，而不是伪装成正常结果。
  同笔按 §7.7 重定位 `reference-mechanisms.md` 的 `atmosphere.py:213→219`。
  **内核顶层清零后的边界（2026-12-15 按现树复核）**：这不等于「全仓无静默吞噬」——
  桌面 `desktop/main_window.py` 372 处归操作逻辑线、`scripts/repro/` 112 处属
  一次性脚本；`mbdsdr_ai/core` 与 `mbdsdr_ai/web` 在批次 BR 之后已无 K06
  非 INFO 项（见下方 BR 段），两块合计 484 与实测 `silent` 自洽。
  这条「repro 属一次性取证、不进产品面」的豁免口径**不再只靠口头**：由
  `tests/test_repro_scripts_scope.py` 机械钉住三条——目录内脚本必须按日期命名
  或在 `SUPPORT_MODULES` 登记理由、产品/测试代码不得反向 import repro 模块、
  目录内不得出现 `test_*.py`；并做了两处反证（临时放无日期脚本 / 临时在
  `tests/` 里 import `_qsettings_startup`，两条都必须红）。
  批次 BR 收**内核服务面（MCP/CLI/工具面映射）** 4 处：`silent=914` /
  `defects=913`，ratchet 136→134。`core/cli.py` 1 处（连设备名都读不到时
  文案照旧「未知设备」，debug 分清「后端没连」与「get_status 炸了」）、
  `core/mcp_server.py` 2 处（数组转 JSON 失败留 shape/dtype；请求处理异常
  除 stderr 外另进文件日志）、`core/tool_surface_map.py` 1 处（「没有解析器」
  与「解析器炸了」都返回 None，debug 分开）。
  口径：**协议通道上的提示（stderr/stdout）不能替代日志**——stdio MCP 的
  stdout 是协议面、stderr 在 GUI 里看不见，所以文件日志必须另留一条。
  **至此内核产品代码清零**：`mbdsdr_ai/` 顶层 0、`core/` 0、`web/` 0；剩下
  `mbdsdr_ai/tests` 6 处属测试装置（可选依赖探测、竞态辅助函数），按「测试
  装置不登记进产品棘轮」的既有口径不并入本批。
  批次 BS 收**桌面接收流水线关停路径** 12 处（单文件）：`silent=902` /
  `defects=901`，ratchet 仍 134（桌面文件不在棘轮基线内）。全部是
  `except: pass`：`_reap_pipeline_threads` 3 处（下游/reader 的 `wait` 失败、
  `threads_stale` 信号发射失败）、`IqReaderThread` 2 处（`read_failed` 信号、
  `stop_writer`）、`FftWorker`/`DemodWorker`/`RecordTap` 各 1 处（`stop_reader`）、
  `ReceivePipeline.shutdown` 4 处（reader/splitter/下游/五条流的关闭）。
  口径：**关停路径的异常不是「无所谓」，而是「已经尽力」**——吞掉它会让
  「界面为什么没弹残留线程告警」「为什么某条流还在跑」变成无从查起；
  这里一律 `log.debug` 后再继续，不改变关停顺序与耗时预算。
  同笔按 §7.7 重定位 `PRD-现状对照.md` 第 10 行的
  `desktop/receive_pipeline.py:133→156`（基准 `7f518fe6` 不变）。
  批次 BT 收**桌面频谱控件** 12 处（单文件）：`silent=890` / `defects=889`，
  ratchet 134→133。4 处可选依赖兜底（`VfoManager`、`tokens`、`mode_registry`、
  `touch_helpers`）与 8 处 `except: pass`（分隔条宽/分区比令牌读取、IQ 总线发布、
  调谐与频段气泡、离开控件隐藏气泡、触屏信号连接、渲染平台探测）。
  口径：**「可选依赖缺失」和「这段代码算错了」必须分开**——前者的正确行为是
  降级（VFO/触屏/令牌不进 UI），后者是 bug；只加一行 debug 就把两者分开了。
  批次 BU 收**桌面状态面板 / 扫频面板** 12 处（`status_panel.py` 7 +
  `scanner_panel.py` 5）：`silent=878` / `defects=877`，ratchet 133→131。
  `status_panel.py`：连接时长换算、连接卡片刷新（原为 `except: pass`，ERROR 级）、
  `_safe_get` 属性读取、运行时快照读取、GNSS 天线状态、卫星 SNR 排序、时间戳解析。
  `scanner_panel.py`：`clean_exc` 退化、采样率兜底、调谐失败、读样本失败、
  活动段 `to_dict` 失败（后两处 debug 带 MHz 频率读数，便于事后对上「哪一步没读回」）。
  口径：**面板上的 `—` / `unknown` 是结论，不是借口**——`_safe_get` 吞掉的是
  「后端对象属性怎么取都炸」，`_gnss_antenna_state` 吞掉的是「快照读不出来」；
  两者对用户都显示占位，但没有日志就分不清「设备没报」和「我们没读到」。
  扫频侧同理：「未连接 / 读取失败 / 已取消」三类结论一字未改，只补原始异常，
  避免把「设备没给数据」记成「这个频段干净」。
  批次 BV 收**触屏助手 / 能力矩阵** 12 处（`touch_helpers.py` 6 +
  `capability_drawer.py` 6）：`silent=866` / `defects=865`，ratchet 131→130。
  `touch_helpers.py`：QtGui 触屏事件类/手势类导入、`WA_AcceptTouchEvents`、
  触控最小尺寸、`grabGesture`、滚动区触屏标记；`capability_drawer.py`：
  `list_tools`、Hooks `EventType` 枚举、Hooks 统计、编排器统计、本地桥
  `live_state`、任务/事件明细。
  口径：**触屏能力缺失是降级，不是失败**——鼠标模式旁路本来就零开销，
  但没有日志就分不清「用户设备不支持」和「我们的手势注册炸了」；
  能力矩阵同理，卡片上的「统计不可用 / 已装载 / 暂无」必须能追到原始异常。
  批次 BW 收**地面站地图 / 通知条** 12 处（`sat_ground_map.py` 9 +
  `notification_bar.py` 3）：`silent=854` / `defects=853`，ratchet 130→128。
  地图侧：时空要素层初始化、时间广播订阅、位置中枢订阅、总线退订、
  要素层关闭、位置上报入图（debug 带来源名）、星下点覆盖圈发布、
  台址数据模块缺失、地图缩放读取；通知条侧：错误码查层失败、
  状态色令牌读取失败、主题色板不可用。
  口径：**「地图没画」与「数据没来」必须能分开**——订阅失败、要素层缺失、
  上报异常三者对用户都是「图上什么都没有」，只有日志能指出断在哪一环。
  批次 BX 收**设备面板 / 面板注册表** 12 处（`device_panel.py` 9 +
  `panel_registry.py` 3）：`silent=842` / `defects=841`，ratchet 128→126。
  设备面板侧：枚举/身份/占用内核导入、性能档采样率兜底、声卡输出枚举、
  后台枚举任务、同步枚举入口、身份别名计算、`args.index` 转换、
  占用状态查询、损坏证据文件枚举；注册表侧：可选面板导入/构造失败、
  星象仪工厂回退。
  口径：**「枚举不可用」和「一台设备都没插」是两件事**——前者是依赖缺失，
  后者是现场事实，面板上文案已经分开（`_ENUM_FAILED_COMBO` /
  `_NO_DEVICE_COMBO`），日志再补一层原始异常，才能区分「谁把枚举打挂了」。
  代价：`device_panel.py` 顶部插入 logging/logger 两行，行号整体下移，
  历史失败消息里的 `:365` / `:494` 按新行重定位为 `:371` / `:501`。
  批次 BY 收**卫星图像面板 / 地点面板** 12 处（`satellite_image_panel.py` 8 +
  `location_panel.py` 4）：`silent=830` / `defects=829`，ratchet 126→124。
  图像面板侧：APT 解码器与 `clean_exc` 导入、APT/SSTV 解码线程边界、
  LRPT 解码器导入、内存解码、出图保存、云图另存（线程与出图 debug 带路径）；
  地点面板侧：检索数据层/OSM 控件降级、检索异常（带关键字）、provider 构造。
  口径：**「解码失败」不能只有一句"失败"**——用户看到的是同一句
  「解码失败（原因见下方状态行）」，但原因可能是解码器没装、文件读不了、
  PNG 存不下；日志把三者拆开，状态行文案一字未改。
  批次 BZ 收**AI 面板 / 设备网关对话框** 16 处（`ai_panel.py` 8 +
  `device_gateway_dialog.py` 8）：`silent=814` / `defects=813`，ratchet 124→122。
  AI 面板侧：`clean_exc` 退化、上下文用量读取、本地端点体检、观测站同步回调、
  本地能力协商桥构造与刷新、本地桥实时状态、流式增量写入；网关对话框侧：
  频谱快照帧来源、链路状态来源、站址提供者、站址来源三态、名册读取、
  融合位姿、SDR 租约状态、桌面 SDR 占用状态。
  口径：**面板上的"读取失败"必须是可归因的失败**——网关对话框每行状态都
  把原因写进可见文案（`读取失败（XxxError: …）`、`计算失败（…）`、
  `桌面占用状态未知…暂停签发`），日志只补原始异常，避免同一个短句
  掩盖「提供者抛异常」与「提供者返回 None」两种完全不同的故障。
  另外两处原本是 `except: pass`（上下文用量、流式增量），改为 debug 后继续。
  批次 CA 收**OSM 地图 / 本地能力协商** 14 处（`osm_map.py` 7 +
  `local_agent_bridge.py` 7）：`silent=800` / `defects=799`，ratchet 122→120。
  地图侧：系统代理探测、瓦片请求头/超时、暗色瓦片写盘、触屏手势 mixin 导入、
  手势信号连接、图层绘制、注入瓦片源（请求与瓦片几处带 URL / z-x-y）；
  协商层：工具清单读取、Hooks 否决查询、编排任务登记、工具调用抛异常、
  Hooks 统计、任务清单、编排统计。
  口径：**"没有底图"与"底图加载失败"要能分开**——无网/无代理是不画假海岸线
  的诚实边界，日志只补原始异常，不新增任何兜底瓦片；
  协商层同理，`veto` 查询失败回落「未否决」是设计，但必须留痕，
  否则「谁把 Hooks 打挂了」永远查不到。
  批次 CB 收**触屏管理 / 分段增益 / NTRIP 面板** 16 处（`touch_manager.py` 5 +
  `gain_panel.py` 5 + `ntrip_panel.py` 6）：`silent=784` / `defects=783`，
  ratchet 120→117。触屏管理：Qt5/Qt6 触控类导入与两路设备枚举、Win32
  数字化仪能力查询；增益面板：分级模块导入、回读、`stage_info`、分级信息、
  总增益累加；NTRIP：连接线程、配置下发、停止、字节数、1s 轮询、关闭事件。
  口径：**"查不到触屏"不等于"没有触屏"，也不等于"有触屏"**——三态必须靠
  日志分开；增益面板继续坚持「未知 / 不支持」不拿滑杆下限冒充设备读数；
  NTRIP 面板的 debug **不写口令与配置值**（模块红线：密码不入日志）。
  批次 CC 收**APRS / 时空要素层 / 书签面板** 15 处（`aprs_panel.py` 5 +
  `spacetime_map_layer.py` 5 + `bookmark_panel.py` 5）：`silent=769` /
  `defects=768`，ratchet 117→115。APRS：AX.25 与解析模块导入、解调异常、
  去重签名序列化、帧解析；要素层：picked 连接/断开、状态色令牌、详情回调、
  广播退订；书签：`clean_exc` 退化、管理器初始化、列表读取、两处当前频率。
  口径：**「没收到包」与「收到但解不开」必须分开**——APRS 面板空态一律写
  「等待 144.390MHz 数据包」，解调/解析失败只在日志里区分；书签面板的
  「书签加载失败：…」多步修复指引一字未改，日志只补原始异常。
  批次 CD 收**停靠布局管理器** 19 处（`dock_layout_manager.py` 单文件）：
  `silent=750` / `defects=749`，ratchet 115 不变（桌面文件不在棘轮基线内）。
  站点：双击分隔条复位、布局清单读取、内置判定、主窗口停靠状态快照、
  三栏 splitter 状态与尺寸、页签可见性读取/恢复、停靠与三栏恢复、
  删除用户布局、回到出厂、浮动 Dock 边距、频谱分隔条复位、
  分隔条复位过滤器安装、活动布局读取、启动恢复与启动读盘。
  口径：**布局恢复失败必须"退到上一个可用状态"，不能半套布局**——
  这些分支的返回值/控制流一字未改，只补 debug；已带 `logger.warning`
  的三处（应用布局、恢复页签顺序、保存布局）保持 warning 级不动。
  行号影响：文档里没有以该文件为锚的四元组，两道快文档门与
  `verify_claims` 均无需重定位（163|0|0|0）。
  批次 CF 收**主题 / 搜索源 / VFO / 天气 / 布局仓库** 16 处（`themes.py` 4 +
  `search_providers.py` 3 + `vfo_panel.py` 3 + `weather_panel.py` 3 +
  `layout_store.py` 3）：`silent=719` / `defects=718`，ratchet 112→109。
  主题：微调箭头/对勾位图生成失败、平台字号读取失败（原为空体 `pass`）、
  palette 与 QSS 比较失败；搜索源：卫星目录与两处书签库读取失败；
  VFO：内核导入/管理器构造失败、中心频率回调失败；天气：`clean_exc`
  降级、云图另存与后处理失败；布局仓库：base64 双向转换失败、标准配置目录
  不可用。
  口径：**「降级」不等于「随便返回个空就行」**——位图生成失败退回无箭头、
  书签库读失败按无书签、布局配置目录不可用退回空基路径，这些返回值与控制流
  一字未动，只把原始异常留到 debug；面板原有的用户可见提示（状态行/空态原因）
  一条不减。
  行号影响：`desktop/themes.py` 焦点环那条四元组随本批下移，
  `docs/2026-11-12-user-decisions.md` 的 `themes.py:571` 已按
  `git blame -L 577,577` 重定位为 `:577`（基准 `96e5ff2c` 不变），
  `verify_claims` 复跑 163|0|0|0。
  批次 CG 收**ADS-B / 降噪 / 模块 / 调制面板** 8 处（`adsb_panel.py` 2 +
  `anr_panel.py` 2 + `module_panel.py` 2 + `modulation_panel.py` 2）：
  `silent=711` / `defects=710`，ratchet 保持 109。
  ADS-B：解码内核导入降级、解码异常（带样本数与采样率）；降噪：内核导入与
  实例构造失败；模块：`clean_exc` 降级、SDR 枚举异常（仍回传面板）；
  调制：内核导入降级、`clean_exc` 降级、采样率读取失败。
  口径：**「解不出来」和「没信号」必须留下不同证据**——ADS-B 这条以前两者
  都只是 `return`，现在异常带样本数入 debug，界面空态文案一字未改。
  行号影响：`desktop/module_panel.py` 整体下移 2 行，
  `docs/redundancy-register.md` 的 B5 四元组（`:101`、`:776`）已按
  `git blame -L 768,768` 重定位为 `:768`（基准 `7bea149a` 不变），
  同格 `_fill_sample_rate_options` 引用校正为 `:761`。
  批次 CH 收**远端天空 / 录音库 / 卫星跟踪 / 时空面板** 8 处
  （`remote_sky.py` 2 + `recording_library_dialog.py` 2 + `sat_track_panel.py` 2 +
  `new_spacetime_panel.py` 2）：`silent=703` / `defects=702`，ratchet 109→105。
  远端天空：行星位置计算失败（快照不带行星行）、单颗行星换算失败（带行星名）；
  录音库：条目取路径失败（显示为空）、回收站确认框取路径失败（按路径未知）；
  卫星跟踪：时间引擎不可用（仍**不**回退 `time.time()`）、内置目录缺失退回单星；
  时空面板：刷新计算失败（错误结果仍带回 GUI 线程）、刷新线程 `join` 异常
  （原为空体 `pass`，收尾继续）。
  口径：**「时间基准拿不到」不许悄悄换一个**——`sat_track_panel` 的
  `_now_unix_or_none` 依旧返回 None，debug 只说明为什么没拿到；
  界面上的空态/失败说明一条不减。
  行号影响：`sat_track_panel.py` +4 行 → `docs/narrow-screen-plan.md:460`
  的 `_make_collapsible` 四元组 `:782→:786`（基准 `3a4f09b4` 不变）；
  `recording_library_dialog.py` +3 行 → `docs/PRD-现状对照.md:52` 的
  `class RecordingLibraryDialog` `:96→:99`（基准 `792186c6` 不变）；
  K20 的再检绑定文件集合含 `sat_track_panel.py`，已重跑四个绑定测试文件
  （`27 passed`）并把绑定提交更新为 `58a060b4`（见 K20 节）。
  批次 CI 收**启动入口与星图视图前半** 34 处（`main.py` 3 + `rf_sky_view.py` 31）：
  `silent=656` / `defects=655`，ratchet 105→103。
  main.py 沿用本文件既有的启动日志通道 `_append_startup_log`（不引入第二套
  日志设施）：延后导入失败、导入探针异常、splash 收尾失败（原为 `pass`）。
  rf_sky_view：模块级触屏助手；星等门统计字段/星表 meta/DSO 轴比与名称字段；
  卫星 TLE 与状态解算、轨迹采样、选中星 TLE、跟踪内核、调谐计算；时间倍率与
  儒略日/模拟秒的引擎回退；站址可信度与运行时快照；赤道网格环、行星位置与
  坐标换算、恒星视觉模型（标量 + 向量两版）；全天星表/深空目录不可用；
  星座系统名、星系朝向基点、链路目录/候选、上下文时间格式化。
  口径：**回退分支可以「按默认继续」，但必须留下为什么回退**——所有返回值、
  控制流、界面提示条文案一字未改，只加 `_log.debug`。
  行号影响：`main.py` +4、`rf_sky_view.py` 向前累计下移，11 条四元组按
  `git blame -L <新行>,<新行>` 重定位（基准提交全部不变，明细见提交
  `02a66b31`）：packaging `main.py:639→643`、prototype-gap `:847→849`、
  user-decisions `:8047→8084`、COORDINATION `:5746→5774`/`:6861→6896`/
  `:1456→1462`、limitations-register `:3006→3023` 与 `main.py:790→794`、
  performance-baseline `main.py:990→994`、reference-mechanisms `:11467→11506`、
  sky_ar_pointing_plan `:2304→2313`。
  批次 CJ 收**星图视图后半** 28 处（单文件 `rf_sky_view.py`）：
  `silent=628` / `defects=627`，ratchet 保持 103；**该文件非 INFO 项归零**。
  信息卡（升降扫描、文化星名与系统名、高亮环、实时方位高度）、控制器
  （日月与天色、太阳视直径、月球历表、时间标签/模拟时刻/跳时/回到此刻/
  设置倍率、双指与单指手势、过境刷新）、目录（提供方失败保留上一份、TLE
  解算、过境 TLE 与仰角采样、轨迹点）、视口（沉浸读数卡几何）、链路
  （下行频率兜底）。
  口径：**「保留上一份」和「按默认继续」都要写清为什么**——回退返回值一个
  没改，用户可见行为（手势、时间、过境、标签）一字未动。
  行号影响：`PASS_REFRESH_SIM_S` 四元组 `:11506→11516`（基准 `8d3ea22c`
  不变）；参考机制表的 prose 锚点按当前实现校正（S5 折射 `:330/:343/:2342/
  :7331/:7547-7575`、S6 `:955/:7678`、S10 地景 alpha `:2014-2025`、
  S12 `:550/:589/:8442`）——其中地景那条此前指到 `:3323-3327` 早已不是实现处。
  批次 CK 收**测试装置** 18 处（`tests/conftest.py` 9 +
  `tests/test_flowgraph_runtime.py` 5 + `tests/test_ui_hard_defects.py` 4）：
  `silent=610` / `defects=609`，ratchet 103→100。
  conftest 新增模块级 `_log`（放在 sys.path 铺垫之前）：PySide6 裁剪判定、
  模块属性取不到、QSettings 隔离守卫与两处恢复失败、QApplication 取不到、
  时间引擎复位、themes 缺失、Qt 缺失时的顶层回收跳过；flowgraph 是同一
  清理模式的 5 处 `sch.wait()` 超时；UI 硬缺陷是窗口几何前置清理、停启动
  定时器、两处收尾 `_disconnect()` 失败。
  口径：**测试装置的 `except: pass` 也要能解释自己**——失败仍不阻断用例，
  只把原因写进 debug；断言、夹具顺序、清理流程一律未改。
  行号影响：`tests/conftest.py` 下移 5 行，
  `docs/python-crash-20261105.md:6` 的看门狗注释四元组 `:693→:698`
  （基准 `11472b89` 不变）。
  批次 CL 收**四个 UI 行为测试文件** 12 处（`test_app_mode_default.py` 3 +
  `test_gui_real_hardware.py` 3 + `test_copy_entry_points.py` 3 +
  `test_default_surface_no_mechanism_terms.py` 3）：`silent=598` / `defects=597`，
  ratchet 100→97。停启动定时器、收尾复位 app_mode、收尾 `_disconnect()`、
  Windows RTL 驱动铺垫与无设备跳过、控件无 `text()`/非 item 型、前置清理
  窗口几何。
  口径同 CK：**测试装置的兜底分支也要能解释自己**，无硬件时照旧诚实跳过
  （`test_gui_real_hardware` 本机 1 skipped）。
  批次 CU 收**desktop 残余 13 + 内核测试 4 + 验收脚本 1，共 18 处**：
  `silent=484` / `defects=483`，ratchet 42→32。desktop 侧
  （`ai_sdr_session`/`ai_steps`/`connect_request_store`/`constants`/
  `diagnostics_data`/`mode_registry`/`perf_profile`/`pointing_dialog`/
  `satellite_reception`/`settings_panel`/`situation_sound`/`spatial_export`/
  `tokens`）全部是「依赖/能力不可用 → 退回字面量或跳过该动作」的降级分支，
  其中 `constants.py` 与 `connect_request_store.py` 的 logger 被上移到
  模块级 try 之前（否则回退分支自己会 NameError）；`satellite_reception`
  那处是 ERROR 级 EMPTY，改用 `error` 级留痕。
  口径：**降级方向与返回值全都没改**——退回 2_400_000、退回 str()、
  退回 10.0pt、按放行处理、按空提示，逐项原样；只有异常文本进日志。
  另：此前「`desktop/` 其余产品文件已清零」的说法与实测不符（实际曾有
  13 个文件各 1 处），本批逐处收掉后归零——代码提交 `9256afa3` —
  `desktop/satellite_reception.py:84` — `_log.error("状态提示回调抛异常…")`。
  行号影响：`constants.py`（→`:44`）、`tokens.py`（→`:214` / `:404`）、
  `connect_request_store.py`（→`:344`）四处 prose 锚点按 §7.7 只改行号，
  基准 `d0b585a0` / `f6b84942` / `5ba61b70` / `f336aed9` 均不变
  （提交 `0085ea01`）；verify_claims 回 163|0|0|0。
  批次 CT 收**tests/ 剩余 35 个文件各 1 处**（三分组并行处理）：`silent=502` /
  `defects=501`，ratchet 68→42，**`tests/` 下 K06 非 INFO 项归零
  （0 文件 / 0 项）**。覆盖面：桌面夹具收尾 `_disconnect` /
  `_teardown_connection` / 关窗（22 个文件）、控制器与 worker 收尾
  （`cli`、`decoder_streamability`、`four_entry_state_parity`、
  `start_decoder_capability_honesty`、`floating_layout_memory`、
  `escape_cancels_long_ops`）、以及 9 个兜底分支（`fake_rtl` 同步 import
  rtlsdr 失败仍装 fake 包、`bookmark_tags` 写回配置落盘失败、`clean_exc`
  的 numpy 空数组 max、`full_integration` 的 dry-call 计入崩溃清单、
  `gk2a_jp2` 截断 JP2 交断言判红、`identity_redline` 的 git 清单退化目录扫描、
  `sky_track_frame_merge` 停跟踪、`ui_gap_fill` 切回 ide、`tool_health_check`
  无参调用异常归 CRASH 继续）。
  口径：**「计入崩溃清单 / 交断言判红 / 退化扫描」这些判定一个没改成放过**，
  日志只补异常文本；`clean_exc` 那条的语义是「本用例正是要它处理这个异常」。
  行号影响：三个被四元组引用的文件整体下移 3 行，已按 §7.7 只改行号——
  `test_identity_redline.py:201→205`、`test_user_layouts.py:33→36`、
  `test_ui_wiring_audit.py:73→76`（基准 `fe43c747` / `692fb3ce` /
  `86fdbd0b` 均不变，提交 `17d9afcc`）；verify_claims 回 163|0|0|0。
  批次 CS 收**九个测试文件** 9 处（`test_main_window_session_gate.py` /
  `test_hw_rejection_visible.py` 的收尾 `_disconnect`，
  `test_listen_state_machine.py` / `test_shortcuts_guard.py` /
  `test_keyboard_main_flow.py` 的收尾 `_teardown_connection`，
  `test_mcp_decoder_registry.py` / `test_headless_smoke.py` 的控制器关闭，
  `test_sky_daylight_stars.py` 的星历换算失败跳过该星，
  `test_ground_track.py` 的 skyfield 缺失按 skip）：
  `silent=537` / `defects=536`，ratchet 75→68。
  口径：**跳过的语义仍是「本环境不具备条件」**——skyfield 缺失照旧
  `_HAS_SKYFIELD = False`、星历换算失败照旧 `continue`；只有异常文本进 debug。
  行号影响：无四元组引用这 9 个文件。
  批次 CR 收**九个测试文件** 9 处（`test_panel_registry_factory.py` /
  `test_orphan_connection.py` / `test_notification_bar.py` /
  `test_record_center_freq_changes.py` / `test_settings_schema.py` 的收尾
  `_disconnect`，`test_sample_rate_single_source.py` 的 git 退回磁盘，
  `test_mcp_server.py` 的控制器关闭，`test_link_state_visibility.py` 的停重连
  与拆连接，`test_layout_store_corruption_recovery.py` 的预设读失败按空预设）：
  `silent=546` / `defects=545`，ratchet 82→75。
  口径：**退回/兜底的返回值一个没改**——`git show` 失败仍读磁盘、坏预设仍
  返回空预设、收尾失败仍不影响断言；只有异常文本进 debug。行号影响：无
  四元组引用这 9 个文件。
  批次 CQ 收**八个测试装置文件** 9 处（`tool_param_smoke.py` 2 +
  `test_right_column_collapse.py` / `test_recording_stop_guard.py` /
  `test_sat_tune_failure_surfaced.py` / `test_settings_convergence.py` /
  `test_serial_gnss.py` / `test_sdr_toolchain_helper.py` /
  `test_record_replay_config.py` 各 1）：`silent=555` / `defects=554`，
  ratchet 88→82。覆盖 mock 设备连接与带参调用（记 CRASH）、四处夹具收尾、
  残缺 GGA 解析（仍 `pytest.fail` 判红）、连接首设备异常（仍区分 skip 与红）、
  回放定时器/线程已销毁时的停止失败。
  口径：**判红与跳过的分支一个都没改成"放过"**——`pytest.fail` 仍是 fail，
  `type(e) is AssertionError` 的断言仍守着 skip 不能冒充通过；日志只补异常文本。
  行号影响：无四元组引用这 8 个文件。
  批次 CP 收**五个测试文件** 10 处（`test_bookmark_bandwidth.py` 2 +
  `test_import_identity_guard.py` 2 + `test_lrpt_meteor_real_golden.py` 2 +
  `test_theme_switch_feedback.py` 2 + `test_ui_vfo_constellation.py` 2）：
  `silent=564` / `defects=563`，ratchet 91→88。覆盖夹具收尾拆连接与还原
  设置落盘、私有导入点目标模块导入失败（按环境缺依赖跳过）、真录
  Viterbi 与 CADU 擦除解码失败、模块级窗口关闭与收尾切回原主题、停热插拔
  轮询定时器。
  口径：**「跳过/继续」的判定一个字没改**——尤其 LRPT 真录两条是「该朝向
  /该候选不可解，继续下一个」，日志只带上异常文本；`skip` 语义仍是
  「环境缺依赖不算绿」。行号影响：无四元组引用这 5 个文件。
  批次 CO 收**五个 UI 行为测试文件** 10 处（`test_interaction_wiring.py` 2 +
  `test_record_replay_fidelity.py` 2 + `test_ui_interaction_guard.py` 2 +
  `test_ui_layout_actions.py` 2 + `test_ui_stability_resources.py` 2）：
  `silent=574` / `defects=573`，ratchet 93→91。覆盖的是停启动定时器
  （不自动连真硬件）、收尾 `_disconnect()`/`_stop_replay()`、清理窗口几何
  配置失败保留原文件、复原观测点后重套用站址失败。
  口径：**这些 `except: pass` 存在的理由就是「不连真硬件/不影响断言」，
  日志只把理由与被吞的异常对齐**——夹具顺序、清理流程与断言一字未动；
  该批五个文件的 K06 非 INFO 项归零。行号影响：无四元组引用这 5 个文件。
  批次 CN 收**三个测试装置文件** 6 处（`mbdsdr_ai/tests/test_sat_links_machine.py` 2 +
  `tests/test_sdr_backend_audio.py` 2 + `tests/tool_selftest.py` 2）：
  `silent=584` / `defects=583`，ratchet 94→93。卫星发射机机器数据源的
  「旧实现无锁直写」与「修复版刷新」两条子进程路径，退回主进程前先留
  原始异常；假后端断开时停音频失败、读样本失败按无数据返回 `None`；
  自检脚本取不到工具 `definition` 时按空参数继续、工具调用抛异常记为
  `crash` 前留痕。
  口径：**失败仍走原来的降级方向，日志只说为什么**——子进程仍回报
  `EXC`、假后端仍返回 `None`、自检仍记 `crash` 并继续下一条工具；
  断言与用例流程未动。行号影响：无四元组引用这 3 个文件。
  批次 CM 收**四个测试装置文件** 8 处（`tests/network_hotplug_regression.py` 2 +
  `tests/test_replay_archive_ui.py` 2 +
  `tests/test_tab_order_after_panel_roundtrip.py` 2 +
  `tests/test_sat_tracking_gate.py` 2）：`silent=590` / `defects=589`，
  ratchet 97→94。hotplug 是 `pyrtlsdr` 缺失与设备枚举失败两条 SKIP 分支；
  回放档案是 fixture 收回面板/拆连接收尾；tab order 是 fixture 收尾与控件
  `text()`/`title()` 取不到时回退空串；卫星闸门是模块级窗口与闸门 fixture
  收尾停跟踪。
  口径：**SKIP 的原因已经在返回值里，日志只补原始异常**——`network_hotplug`
  的 verdict/原因文案一字未改，仍是「SKIP 不算通过」；三个 GUI 测试的断言、
  夹具顺序与清理流程同样未动。行号影响：无四元组引用这 4 个文件，
  `verify_claims` 163 条全绿（错引 0 / 需重定位 0）。
  批次 CE 收**ADS-B 地图 / MCP Worker / 右栏** 15 处（`adsb_map_panel.py` 8 +
  `mcp_worker.py` 4 + `right_column.py` 3）：`silent=735` / `defects=734`，
  ratchet 115→112。ADS-B：触屏/地图/解码模块导入、表格滚动模式、解码异常
  （带样本数）、IQ 总线异常、主题深浅、底图风格回退；MCP：`clean_exc`、
  两处关闭客户端、同步工具调用失败；右栏：`tokens`/`shiboken6` 导入降级、
  `_alive` 的 `isValid` 异常。
  口径：**「解码器坏了」和「没信号」在界面上必须留下不同证据**——
  ADS-B 面板的空态诊断行本来就区分两者，debug 再补原始异常与样本数；
  右栏延迟回调的「对象已死」判定不变，只把 `isValid` 自身抛异常这件事留痕。
  批次 AQ 收「发布检查与哨兵公共层」9 处：`silent=1241` / `defects=1240`。
  `scripts/release_check.py` 2 处（任一步骤抛异常一律记 FAIL、渲染点闸门
  导入失败也算「没查」）、`scripts/release_manifest.py` 2 处（marker 求值
  失败返回 None 表示「无法判定」、机检项自身炸掉记 FAIL）、
  `scripts/guard_common.py` 2 处（两处退出前 `flush` 失败——进程马上
  `os._exit(3)`，报告可能缺尾）、`scripts/config_write_guard.py` 1 处
  （哨兵自己的审计日志落盘失败：不写日志的哨兵等于没有哨兵）、
  `scripts/bench_dsp_throughput.py` 2 处（录制文件与录制器收尾关闭，
  没关掉的句柄会被资源哨戒算成泄漏）。
  口径：这 9 处结论**本来就在报告/表格里可见**（FAIL 条目、`None`＝无法判定、
  `problems` 文案），日志只补 `debug` 记原始异常；两处「哨兵自身落盘失败」
  按最严口径补，因为静默会让「没记录」被读成「没写」。
  批次 AP 收「闸门与审计」脚本 21 处：`silent=1250` / `defects=1249`。
  `scripts/qsettings_guard.py` 5 处（审计日志落盘失败、`fileName()` 不可用时
  记 `<unavailable>`、判定 store 是否临时失败按真实存储拦截、某模块换不掉
  `QSettings` 符号、导入钩子安装失败——最后一条最关键：钩子没装上，被测脚本
  会直连真实注册表，静默就等于「隔离生效」的假象）+
  `scripts/demo_chain.py` 6 处（观测站/星表/星官/下行目录/TLE/卫星索引六路
  降级，失败原因本来就在演示输出里）+ `scripts/release_gate.py` 4 处
  （天空指向两处模块导入、L1 HUD 构建、任一检查项执行失败 → 一律
  `NOT_VERIFIED`，不冒充通过）+ `scripts/perf_probe.py` 3 处（提升进程优先级、
  CPU 型号、单行 profile 解析失败）+ `scripts/tool_availability_audit.py` 3 处
  （上游工具调用失败、逐工具基线清理、往返断言器自身抛异常）。
  口径：这 21 处失败**全部已有可见结论**（`NOT_VERIFIED` 文案、演示输出、
  审计分组、`<unavailable>` 记账），日志只补 `debug` 原始异常，不改判定。
  批次 AO 把同一主题的长跑/探针脚本 11 处补齐：`silent=1271` / `defects=1270`。
  `scripts/soak_receive_chain.py` 5 处（RSS/句柄数/线程数/GC 四项资源采样失败
  一律记 `-1` 表示「本点缺样」，录制文件收尾关闭失败）、
  `scripts/real_hw_acceptance.py` 3 处（R6 GNSS 观测站读取异常、逐星过境预报
  失败、释放末检新句柄打不开）、`scripts/rtl_selfcheck.py` 2 处（numpy 导入、
  采样抛异常）、`scripts/serial_gnss_probe.py` 1 处（扫波特率时串口关闭失败）。
  口径：这些脚本的失败**都已有可见出口**（`fail()` 文案、`resources=-1` 缺样
  口径、`passes[norad]["error"]`、`release_final_check`），日志只补 `debug`
  记原始异常。两处**资源释放失败**（soak 录制文件、GNSS 串口）特别注明后果：
  句柄/串口没关会被下一段趋势或下一个波特率算进去，看起来像「泄漏/口坏了」。
  批次 AN 继续收同一套验收套件的其余八个脚本 26 处：`silent=1282` /
  `defects=1281`。`capture_throughput.py` 7 处（收尾断开、打开控制器重试、
  采样率/频率/增益配置重试、读线程异常、异步读线程异常、取消异步读、
  关闭 pyrtlsdr 句柄）、`manual_usb_cycle.py` 6 处（首帧轮询读、断开检测读、
  插回重连、插回首帧读、建连失败后清理、收尾断开）、`station_stability.py`
  5 处（scan/pilot/floor 三处收尾断开、逐档采样率打开失败）、
  `acceptance_suite.py` 4 处（R1 tuner 探测、R1 disconnect、R4 连接失败、
  R6 GNSS 模块导入）、`ring5_satellite_passes.py`（坏快照不可解析）、
  `ring6_sky_mode.py`（站点解析失败按未设置处理）、`ring7_tx_gate.py`
  （审计行不可解析，补行号与原文）、`run_all.py`（子进程输出非 JSON）。
  口径：26 处全部是「失败已写进 `checks` / `metrics` / 错误清单」的路径，
  日志只补 `debug` 原始异常；两处**句柄释放失败**（`capture_throughput` 的
  `_close` 与 `manual_usb_cycle` 的收尾断开）特别注明「没释放会让下一次
  打开报 ACCESS」，避免把「上一环没关干净」误判成「设备坏了/没插」。
  同批把 `scripts/swallow_whitelist.json` 里 ring6 `_moon_reference` 的行号
  随 logger 插入重定位（107→110），并修掉 `docs/code-guards-baseline.json`
  登记行号长期与白名单不一致（105 vs 107）的历史错位——该错位每次扫描都会
  报「登记无对应有效白名单」，属于基线自身的维护性红，不是产品缺陷。
  棘轮违规数 202→197（减少，未抬基线）。
  批次 AE 收口上下文管理器 `context_manager.py` 6 处：`silent=1413` /
  `defects=1412`。覆盖 `tiktoken` 惰性加载（可选依赖缺失即退启发式估算，
  `_ENC_FAILED` 保证整进程只记一次）、编码器对极端输入抛错、状态值无法
  JSON 序列化（退 `repr` 保住该键）、摘要回调两种失败（新签名抛错后退旧
  签名、旧签名也失败，两者都写占位摘要）、能力账本文案拼接失败（系统提示
  退回原文）。
  口径：**这四处降级都会直接让用户看见后果**——摘要正文写「历史摘要生成
  失败」、状态段仍带出 `repr`、账本拼不上就退回原提示；日志补 `debug` 记
  原始异常，避免和用户可见文案重复。token 估算是全链路高频调用（每条消息
  都算），因此 tiktoken 缺失只记一次 `debug`，不回落到每消息刷屏。
- **2026-12-13 整组全量**（HEAD `f56ac6f3`，批次 C/D 与折射收口之后）：
  组 0 `5307 passed / 5 skipped`（21:26），组 1 `8300 passed / 8 skipped /
  1 xfailed`（34:59），合计 **13 607 passed / 13 skipped / 1 xfailed / 0 failed**。
  唯一 xfailed 就是本节 K06 棘轮（`strict=True` 锁住），不是新红。
- **2026-12-13 二次整组全量**（HEAD `8da1a67f`，批次 E/F/G 与死导入修复之后）：
  根套件组 0 `5307 passed / 5 skipped`（20:37）、组 1 `8300 passed / 8 skipped /
  1 xfailed`（34:56），`mbdsdr_ai/tests` 另跑 `3306 passed / 14 skipped`（3:45），
  三处合计 **16 913 passed / 27 skipped / 1 xfailed / 0 failed**。
  两轮组 0/1 数字相同是因为 `ci_pytest_groups.py` 只收根 `tests/`（新增的钉扎
  落在 `mbdsdr_ai/tests/test_sky_layer.py`，属内核包，另跑口径），不是漏跑。
  唯一 xfailed 仍是 K06 棘轮。
- **2026-12-13 四次整组全量**（批次 I–N 与两条新守卫之后）：
  - 根套件组 0：`5307 passed / 5 skipped`（37:47，HEAD `fdb90632`）
  - 根套件组 1：`8302 passed / 8 skipped / 1 xfailed / 1 failed`（57:35，
    同 HEAD）。唯一失败是 `tests/test_axioms_doc_current_stats.py::
    test_doc_block_is_verifiable`：`docs/axioms.md` 的计数基准生成于
    25.5 小时前，超过 `MAX_STALE_HOURS=24` 的上限，判据要求重跑
    `python -m tools.axioms.current_stats`。已重跑（新基准 `fdb90632`，
    违规 702 条：应修 89 / 复核 453 / 豁免 160），该文件 10 passed。
  - `mbdsdr_ai/tests`：`3306 passed / 14 skipped`（5:12，跑在 `945e1c3b`；
    其后只有批次 N 改了 `serial_gnss.py`，由
    `test_serial_gnss*` / `test_gnss_tools` / `test_gnss_timestamp_alignment`
    共 60 passed 覆盖，提交后再整跑一次复核）。
  - 结论：除「计数基准过期」这条维护性红外，**0 产品失败**；K06 棘轮仍是
    唯一 xfailed。
- **2026-12-13 五次整组全量**（批次 P/Q/R 与一次 §7.7 重定位之后，HEAD
  `e3699ea2`）：
  - 根套件组 0：`5307 passed / 5 skipped`（34:21）
  - 根套件组 1：`8302 passed / 8 skipped / 1 xfailed / **1 failed**`（59:36）。
    唯一失败 `tests/test_doc_prose_refs.py::
    test_living_docs_prose_refs_point_at_content`：
    `docs/limitations-register.md:123` 的 prose 引用（指向 `rtklib_adapter.py`
    的 `parse_nav` 留痕块，当时写的旧行号 562-566）起点落到空行——批次 P 在
    `parse_nav` 补留痕后该块整体下移到 567-573。修法：只改这一处行号
    （567-573），复跑 3 passed。
    **这条红正好证明「四元组闸门绿 ≠ 文档引用全绿」**：prose 引用不带
    基准 hash，`verify_claims` 不查它，只有这道 prose 门能咬到。
  - `mbdsdr_ai/tests`：`3306 passed / 14 skipped`（5:26）。
  - 结论：0 产品失败；K06 棘轮仍是唯一 xfailed；新增的这 1 红是文档引用
    漂移，当轮修掉。
- **2026-12-13 三次整组全量**（批次 H + 死导入守卫 + S4 定口径之后）：
  - 根套件组 0：`5307 passed / 5 skipped`（21:44，跑在 `1074599e`；此后只追加了
    一条测试与文档，源码未变）
  - 根套件组 1：`8302 passed / 8 skipped / 1 xfailed`（58:29，HEAD `f175ce6b`，
    已含新增的 `test_private_import_targets_exist` 与
    `test_extinction_uses_sec_z_not_kasten_young`，比上一轮 +2）
  - `mbdsdr_ai/tests`：`3306 passed / 14 skipped`（5:17，批次 H 改过
    `device_gateway`/`sky_resolver` 之后复跑）
  合计 **16 915 passed / 27 skipped / 1 xfailed / 0 failed**。
  组 1 本轮耗时 58:29（此前约 35 分），原因是新增的死导入守卫会 import 大量
  模块；结果仍 0 failed，未做进一步优化。
  唯一 xfailed 仍是 K06 棘轮。

- **2026-12-14 六次整组全量（组 0）**（批次 S–AA 与文档复核之后，HEAD
  `18ee4bee`）：
  - 根套件组 0：`5305 passed / 5 skipped / **2 failed**`（39:38）。
  - 失败 1：`tests/test_new_spacetime_timeline.py::test_pass_timeline_rise_max_set`
    ——按墙钟取 `well[0]`，此刻首个完整过境是峰值 5.27° 的掠射过境，
    60 s 采样只落 1 个点，`len(p.trajectory) >= 2` 判红。改取轨迹最完整的
    那次过境（`max(well, key=len(q.trajectory))`），语义不变、去掉墙钟依赖，
    复跑 12 passed。
  - 失败 2：`tests/test_reference_mechanisms_refs.py::
    test_reference_mechanisms_doc_refs_are_not_a_empty_scan`
    ——本线把 H3 的验收门引用从「带行号」改成「不带行号的裸路径」，
    `tests/` 前缀覆盖面断言失去唯一命中。改为
    `tests/test_desktop_hotplug_autorecovery.py:884`
    （`test_main_window_auto_recovers_after_replug`），复跑 3 passed。
  - 结论：0 产品失败；两条都是**本线自己引入/暴露的测试与文档脆弱性**，
    当轮修掉；组 1 与 `mbdsdr_ai/tests` 待跑。
  - 组 1（同 HEAD `413c3d93`）：`8303 passed / 8 skipped / 1 xfailed`
    （35:15，0 failed）；`mbdsdr_ai/tests`：`3306 passed / 14 skipped`
    （3:47）。三处合计 **16 914 passed / 27 skipped / 1 xfailed / 0 failed**。
    唯一 xfailed 仍是 K06 棘轮。
  - **诚实边界**：组 0 跑在 `18ee4bee`，两条红修完后只单独复跑了对应文件
    （12 passed / 3 passed）与组 1 全量，**组 0 未整组重跑**；两条红都不在
    组 1 的用例集里，因此组 1 的 0 failed 不能替代组 0 的整组证据。

---

## 收口记录（原 K05，2026-11-09 18:30）

本轮把 K05 的 20 条里 **18 条真修/自然销账**，逐条依据见提交信息与
`output/goal_completion_audit.md`：

| 组 | 处理 |
|---|---|
| 产品真 bug（4） | 扫频结束还原设备中心频率（controller.py）；`range_rate_mps` 负值豁免（tool_registry.py）；太阳卡 `kind_label` 回归英文 `Star`；Windows 并发写锁 `open` 重试降级（settings.py） |
| 测试装置漂移（4） | 地景探针把视轴压到地平线；状态卡像素裁剪按逐行实测基线重算（银河 208 / 视角 154 / 调谐 172 / 受晒 190），断言表达式一字未改 |
| 文案契约（2） | tooltip 追平产品 4 处（MS/s 单位、Caster、频率控件）；无设备横幅按「短句在横幅 + 三段式在 tooltip」的页面极简分层重写断言 |
| 契约基线（5） | 5 条源码文本 pin 改成行为断言（键集合、code object 全局引用、真实帧入口发布/喂帧、假 client 下发失败）；文档渲染点行号按实测重钉；`record_dir_inside_program_ack` 写明无 UI 入口的理由并重生成盘点表 |
| 前轮落盘（4） | typing / timeguard / inventory 表 / `_return_all_panes` 菜单拼写 |
| 顺序依赖（1） | `test_start_recording_stops_replay_first` 隔离复跑自然转绿 |
| 未修转登记（2） | K06 静默吞噬棘轮（当时 113 处，现按批次 A–CU 降到 484，只剩 `desktop/main_window.py` 与 `scripts/repro/`）；K07 UI 交互守卫 9 个假活按钮（当时 xfail 锁定；2026-12-15 全仓 grep 只剩 `tests/test_swallow_guard.py:329` 一处 `@pytest.mark.xfail`，K07 侧现无标记，见 `tests/test_keyboard_main_flow.py:19` 注释） |

**验证**：无并发进程下实跑的轻量批次 `30 passed`（产品/测试装置）、
`13 passed + 1 随后重生成`（文案/文档/盘点）、`14 passed`（pin 退役）、
`3 passed / 1 xfailed`（UI 守卫全文件，28.84s 从挂死变成跑完）。
**第一次 35:54 全量重跑**：`1 failed, 5571 passed, 4 skipped, 7 xfailed,
6 subtests`，`counts_trustworthy=True`，日志
`output/evidence/bundle_desktop_rerun/test_suites/desktop.log`；
唯一剩余节点是跨线程竞态（见 K08），K06/K07 以 `xfailed` 计入，**不算绿**。
此后又修了 K08（`11 passed` 局部复验）。**第二次 35:35 全量**：
`2 failed, 5571 passed, 4 skipped, 7 xfailed, 6 subtests`，
`counts_trustworthy=True`；K08 节点转绿，但冒出两条墙钟时间依赖（K09）。
`bundle_desktop_final/test_suites/desktop.log` 是**修复 K09 之前**的权威
快照；K09 局部 `4 passed`。**K09 修复后的最终全量数字见 K09 节：
`5573 passed / 0 failed`（`bundle_desktop_final2`）。**

- **转绿条件（本节销账判据）**：表中 18 条各有实跑批次记录；K06/K07 未修项
  保持 `xfail`，不算绿。验收：对应节点单跑或上下文批次通过，且汇总里
  `xfailed` 不被计为 `passed`。
- **记录日期**：2026-11-09 18:30（本节标题时刻）。

---

## K08 — 录音/回放跨线程竞态（2026-11-09 20:00，真 bug·本轮修）

- **首次记录**：2026-11-09 全量重跑的 `-rf` 汇总：
  `FAILED tests/test_record_replay_config.py::test_start_recording_stops_replay_first`
  （`1 failed / 5571 passed` 里的唯一一条）。K05 曾把它归为「顺序依赖、
  单跑转绿」，那是**没找到竞态窗口**时的粗判，本节取代该结论。
- **症状**：`assert (False is True)`（`window._recording`），日志伴随
  `录音中止：录音流句柄丢失（本段未成功打开）（已写 0 字节 …）`。
  单跑、整文件跑都绿，只在 5571 例固定顺序里红。
- **根因**（`desktop/main_window.py`，改动前）：`_start_recording()` 先把
  `self._recording = True`，随后才调 `_open_record_segment()` 建文件句柄；
  而 `_on_pipeline_record_iq` / `_on_pipeline_frame_ready` 的写者来自
  **独立 RecordTap 线程**，会撞进「已开录但句柄仍是 None」的窗口，
  被 `_record_write_chunk` 判成句柄丢失 → `_report_record_abort` →
  `_stop_recording()` 把整场状态复位。线程调度决定是否撞上，所以
  单跑不复现。
- **处置**（改产品，不动断言）：
  ① `_open_record_segment()` 成功之后才置 `_recording=True` 并同步天空层，
  让写者看到的「录音态」与「句柄就绪」不再有缝；
  ② `_start_recording()` 开头清「录音态真、句柄为空」的半开残骸；
  ③ 测试加 autouse 装置隔离（module-scope 窗口跨用例复用，前序会留
  定时器/回放状态），**所有断言一字未改**；
  ④ 新增反证 `test_start_recording_recovers_from_half_open_state`，
  手工构造半开态后开录必须成功。
- **验证**：`tests/test_record_replay_config.py` + `test_headless_smoke.py`
  → `11 passed`（12.46s）；加装置隔离后该竞态在局部可稳定复现，修前
  `1 failed / 10 passed`、修后 `11 passed`，反证成立。
- **转绿条件**：全量固定顺序重跑该节点转绿，且汇总行 `0 failed`。
  第二次 35:35 全量里该节点**已转绿**（两条红换成 K09），K08 销账。
- **复跑命令**：

  ```bash
  MBDSDR_TEST_LOCK=0 QT_QPA_PLATFORM=offscreen python -m pytest \
    tests/test_record_replay_config.py::test_start_recording_stops_replay_first -q -rf
  ```

---

## K09 — 过境预测的墙钟窗口漂移（2026-11-09 21:05，测试装置·本轮修）

- **首次记录**：第二次全量 `-rf` 汇总：
  `FAILED tests/test_e2e_operation_scenarios.py::test_scenario_a_pass_to_archive`
  与 `::test_scenario_c_plan_and_degrade`
  （`2 failed, 5571 passed, 4 skipped, 7 xfailed in 2135.46s`）。
- **症状**：`报告里没有目标过境的中天（20:39:57±3s）`；工具报告里
  「预测起点」是 `20:40:01Z / 20:40:08Z`（本地），只剩后续过境。
- **根因**：`tests/test_e2e_operation_scenarios.py:94` 的 `pass_case` 是
  **module scope**，在本文件第一次用到时缓存了一份「当前起 24h」的
  NOAA 19 过境（中天 20:39:57）；场景 A/C 在 25 分钟后才调
  `sdr_satellite_passes`，工具从**那时的墙钟**重新起算 24h，那场已经
  滑出窗口。第一次全量在 19:17 跑到该用例，间隔短，所以绿。
  **不是产品回归**，是测试装置把墙钟相对量缓存成了会话级常量。
- **处置**：`pass_case` 改为 function scope（每例重算 24h 预测，约 0.2s），
  并在 docstring 写明为什么不能缓存；`_isolate_global_time` 的 autouse
  复位保持不变。**断言一字未改**。
- **验证**：`tests/test_e2e_operation_scenarios.py` → `4 passed`（13.42s），
  运行时已是 21:1x，与失败时的 20:40 不同时段，窗口错开场景覆盖到。
- **第三次全量（35:41，K09 修复后）**：`5573 passed, 4 skipped,
  7 xfailed, 6 subtests`，**0 failed**，exit 0，`counts_trustworthy=True`，
  日志 `bundle_desktop_final2/test_suites/desktop.log`。K09 节点转绿并销账；
  **这是当前代码 `fbd27f9f` 的唯一权威全量数字**。
- **诚实边界**：`7 xfailed` 里 K06（113 处静默吞噬）与 K07（九个假活
  按钮）一处没修，只是按已知红登记；**全量 PASS 不等于没有欠账**。
  *2026-12-15 复核*：上面 `7 xfailed` 属 `fbd27f9f` 那次全量快照，**不是现状**——
  全仓 `@pytest.mark.xfail` 只剩 `tests/test_swallow_guard.py:329`（K06 棘轮）
  一处；K07 侧现无 xfail 标记（`tests/test_keyboard_main_flow.py:19` 注释记
  「原 xfail 已摘」）。K06 读数现为 `silent=484`，见本文档顶部现状段。
  kernel 组本轮未重跑（上次 `2827 passed` 属改动前）；真机 RTL2832U / GNSS
  不在位、硬件项由套件自己 skip，因此均继续 `not_verified`——原因是本机没有
  SDR 棒与 GNSS 串口（缺设备，按诚实边界不动）。
- **转绿条件**：`test_scenario_a_pass_to_archive` / `test_scenario_c_plan_and_degrade`
  在任意运行时刻单跑与固定顺序全量均绿；`pass_case` 保持 function scope
  （改回 module scope 必须红）。
- **复跑命令**：

  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest \
    tests/test_e2e_operation_scenarios.py -q -rf
  ```
- **首次记录日期**：2026-11-09。

---

## K07 — UI 交互守卫的假活清单（2026-11-09 19:00 立；23:50 全额销账）

**统一复跑命令**

```bash
MBDSDR_TEST_LOCK=0 QT_QPA_PLATFORM=offscreen python -m pytest \
  tests/test_ui_interaction_guard.py -q -rf --runxfail
```

### 已真修：守卫挂死（本轮 P0）

`main_window.py:3679` 的 `menu.exec(QPoint)` 在 offscreen 下进模态事件循环
永不返回：faulthandler 抓栈于 `「按钮 ⧉」` 后 6 分钟零输出，守卫等于没跑完。
`QMenu.exec` 是 Shiboken 重载，Python 侧给 `QMenu.exec` 赋打桩函数拦不住
（实测无效，已撤销那段假桩）。**产品侧改成非模态 `menu.popup(同位置)`**：
同样弹出、同样触发 action、返回值本就没用。修后全文件 28.84s 跑完。
反证：`test_float_menu_is_nonmodal` 钉住 popup 必须被调用。

### 未修：9 个按钮被判「假活」

```
按钮 ⧉ @ MainWindow
按钮 本后端发射：未连接设备（能力未知） @ MainWindow
按钮 更改地点… @ newSpacetimePanel
按钮 刷新过境 @ newSpacetimePanel
按钮 ● 模型未配置·本地协商 · 工具 496/496 · 任务 0 · 事件 0  ▾ @ AIPanel
按钮 📍 地点 @ MainWindow
按钮 ⤢ / ⤶ @ floatingPanel
按钮 回到现在 @ 对话框:时间机器
```

- **分类**：存量（本轮新增 UI 与既有异步动作混合），**9 处未修**。
- **症状**：`receivers()` 非 0，但审计真触发后 `_diff` 看不到可观察变化
  （状态栏/对话框/窗口/信号）。其中一部分可能是**幂等动作**（如
  「回到现在」当前已在现在）或**异步刷新**（刷新过境），另一部分可能是
  本线新增 UI 的「点了没反应」——用户红线明确禁止假开关，**不许把清单
  整体塞进白名单了事**。
- **根因方向**：逐条读槽实现；真没反馈的补产品反馈（状态栏/对话框/可见
  状态变化），确实是幂等/异步的才按 `FALSE_ALIVE_WHITELIST` 写明理由。
- **转绿条件**：9 条逐条判定并落地后 `--runxfail` 转绿；删 `xfail` 标记。
- **锁定方式**：曾用 `@pytest.mark.xfail(strict=True, reason="KNOWN-RED-K07: …")`。

### 2026-11-09 23:50 销账（9 条全清，xfail 已删）

真机插上后重跑守卫，先炸出**三处运行时崩溃**（比假活严重）：
ControlPanel 的 `−` / `+` / 「收藏当前频率」在「后端连接成功但没回读到频率」
时抛 `TypeError: NoneType + float`。根因是产品把「连接成功」当成「频率真值已知」。

**产品修复（6 处，全部真修）：**

1. `control_panel._sync_freq_actions_enabled()`：新增。`_freq_hz is None` 时
   ±步进/收藏保持置灰（tooltip 写明原因），`set_frequency_hz`/`_set_freq_hz`
   一拿到真值立刻放开。`set_sdr_connected` 末尾统一收口。
2. `_apply_step` / `_on_bookmark_add` 加 None 守卫（内部调用也不崩）。
3. `main_window._open_location_panel`：面板已开时补状态栏回执（幂等动作）。
4. `main_window._return_panel`：`info is None` 时提示「已在原位」；成功归位
   提示「已归位「X」」。
5. `main_window._hide_capability_drawer`：区分「已收起」与「本来就未打开」。
6. `time_machine._go_now`：区分「已在现在」与「已回到现在」。

**审计观察面补全（4 处，不是放宽标准）：**

| 补的维度 | 此前误判的按钮 |
|---|---|
| `QLineEdit.styleSheet` | 调谐（空输入变红是唯一反馈） |
| `QLabel.visible` | AI 状态条 ▾（只切一个 label 的可见性） |
| 点击后新出现的可见顶层窗口（`evidence["new_top"]` 此前**只读不写**） | 📍 地点（`QFrame(Qt.Tool)` 不是 QDialog）、更改地点…、⧉ 菜单、⤢ detach |
| 点击瞬间快照 | 刷新过境（后台线程太快，「更新中…」被下一轮事件循环撤掉） |

**反证（防止扩大观察面 = 放宽标准）：**
`test_probe_still_catches_noop_button` —— 注入一个接了槽但什么都不做的按钮，
断言它仍被判「无变化」：不弹窗、不写状态栏、不开对话框、无界面变化。

**结果**：`tests/test_ui_interaction_guard.py` → **5 passed**（无 xfail、无失败）。
置灰的 ± 步进/收藏登记进 `DISABLED_REASONS`，写明「拿到频率真值即启用」。

- **诚实边界**：销账的是「守卫能看见的假活」。守卫看不见的（比如状态变化
  只发生在别的进程/网络侧）不在覆盖内；异步按钮的中间态靠「点击瞬间快照」
  兜，若某按钮的反馈延迟超过一轮事件循环仍需单独复核。


---

## K10 — 真机 rtl_tcp 路径的两条能力告警（2026-11-09 22:15，存量；2026-12-07 离线两项已处置，真机待复核）

真机（RTL2832U + FC0012）经 `rtl_tcp 127.0.0.1:1234` 接入 GUI 时，连接本身
成功、频谱正常，但日志/状态栏出现两句：

```
连接后参数 Offset Tuning 下发异常: AttributeError:
    'RtlTcpBackend' object has no attribute 'set_offset_tuning'
连接后参数未全部生效: Offset Tuning
listGains 失败（设备可能不支持分档）: 'SDRDevice' object has no attribute 'listGains'
```

- **判定**：误报措辞，不是链路失败。rtl_tcp 协议本身没有 offset tuning
  命令（`RtlTcpDeviceAdapter.set_offset_tuning` 是显式 no-op），SoapySDR
  分档增益本机未安装。
- **为什么没修**：本轮不改产品代码以保住 `f9c3bb92` 的权威全量数字
  （`5573 passed / 0 failed`）。改 `RtlTcpBackend` 会让那个数字失效。
- **修法（下轮）**：`RtlTcpBackend` 补 `set_offset_tuning` 委托到 adapter
  并返回「协议不支持」，或让 `_connect_backend` 用能力探测跳过；
  `gain_panel` 的 `listGains` 探测前先 `hasattr`。
- **诚实边界**：真机 GUI 链路可用（帧推进 6575→7115、`finite_ratio=1.0`），
  但这两条告警会误导用户以为参数没生效。
- **为什么没有 nodeid**：K10 描述的是真机 GUI 连接后的日志/状态栏现象，不是断言；
  仓库没有对应的 pytest 节点，`RtlTcpBackend`（`mbdsdr_ai/rtltcp_client.py:655`）
  只在真机连接路径触发。
- **现在能否机检**：**否**。需要 RTL2832U + FC0012 真机与 `rtl_tcp` 服务；离线侧
  只能另立静态断言（`hasattr(RtlTcpBackend, "set_offset_tuning")`、`gain_panel`
  的 `listGains` 探测前 `hasattr`），但本条目记录的两句运行期告警仍无法离线复现
  ——静态断言即使建立也不等于本条目可机检。
- **人工复核（谁/多久/看什么）**：硬件验收线（`scripts/hw_acceptance/*`；串口入口
  `scripts/real_hw_acceptance.py` 当前 claim=打包线），每个真机验收批次 + 发版前
  各 1 次，连真机后看日志是否仍出现上面两句；出现即条目保持打开。
- **转绿条件**：① `RtlTcpBackend` 补 `set_offset_tuning` 委托到 adapter 并显式
  返回「协议不支持」，或 `_connect_backend` 先做能力探测再跳过；② `gain_panel`
  的 `listGains` 探测前先 `hasattr`；③ 离线静态断言（`hasattr(RtlTcpBackend,
  "set_offset_tuning")`、探测前 `hasattr`）转绿，**且**真机批次日志不再出现
  「Offset Tuning 下发异常」「listGains 失败」两句。
- **仍红判据**：任一真机验收批次日志出现上述任一句，条目保持打开；离线静态断言
  即使转绿也不单独销账（它证明不了运行期告警消失）。
- **2026-12-07 离线处置（未销账）**：当前代码已有
  `RtlTcpBackend.supports_offset_tuning() -> False` 与显式失败的
  `set_offset_tuning()`，连接流程先探测并跳过；`tests/test_rtltcp_unsupported_controls.py`
  实跑 **5 passed**。`GainStager._query_elems()` 增加可调用 `listGains` 探测：
  缺少该接口的固定增益后端直接返回空列表，不再把 `AttributeError` 打成
  「listGains 失败」warning；真实调用抛异常仍保留 warning，不吞查询故障。
  `tests/test_dsp_backend_gain_staging.py` 新增行为回归，先实跑 **1 failed**
  （warning 复现），修复后该文件 **6 passed**。这只证明离线能力边界，
  **没有连接 RTL2832U/FC0012 真机，也没有重跑 GUI 连接日志**，故不满足
  本条第③项的真机条件，K10 继续打开；下次真机验收仍须检查上述两句。
- **首次记录**：2026-11-09 22:15。

---

## K11 — R4 `playback_audio` 判据擦线（2026-11-09 22:20，判据缺陷·未改）

七环 R4 的判据是「文件回放 RMS / 实时 RMS ∈ (0.3, 3.0)」。真机实测三次
分别是 **0.28 / 0.33 / 0.61** —— 0.28 那次判 FAIL。

- **判定**：判据设计缺陷，不是产品回归。它比的是**两个不同时间窗**的 RMS
  （录完的 IQ 解调 vs 当前实时音频），受电台调制内容/静音段影响。
- **为什么没改阈值**：把 0.3 调成 0.2 就是拿标准换绿字，本轮不做。
- **修法（下轮）**：改成同一段 IQ 的「文件回放 vs 内存直解」对拍，
  消掉时间窗变量；或判据改为「回放 RMS 有能量且与实时同量级」并写明依据。
- **诚实边界**：R4 在其他子项均通过（流式增长、完整性、改速跟随）。本轮
  单跑 `PASS`、全跑曾 `FAIL`，属判据抖动。
- **为什么没有 nodeid**：实现在 `scripts/hw_acceptance/ring4_recording_playback.py`；
  需要真机 SDR 录制 + 声卡回放，不是 pytest 节点。
- **现在能否机检**：**否**。判据比较的是两个不同时间窗的 RMS，离线无射频/音频
  输入无法复现，接 CI 只会得到环境噪声。
- **人工复核（谁/多久/看什么）**：硬件验收线（该脚本无活跃 claim），每批真机验收
  跑一次 `python scripts/hw_acceptance/ring4_recording_playback.py --freq <Hz>`，
  看 `playback_ratio` 是否仍擦线（0.3 附近）；发版前至少 1 次。
- **转绿条件**：R4 判据改为同一段 IQ 的「文件回放 vs 内存直解」对拍（消掉时间窗
  变量），或改为「回放 RMS 有能量且与实时同量级」并写明依据；改后连续两批真机
  验收判定稳定，`playback_ratio` 不再落在 0.3 擦线区。
- **仍红判据**：任一真机批次 `playback_ratio ∈ [0.28, 0.33]` 或判 FAIL，条目保持
  打开；只调阈值不算转绿。
- **首次记录**：2026-11-09 22:20。

---

## K12 — 门限边缘掠射过境漏检（2026-11-09 22:46，真差异·未修）

R5 用中性示例站（45°N/120°E、**200 m**）跑时，NOAA-19 两边过境集合不一致：

```
我方 24h 列表：5 场，首场 08:52:58（峰值 7.5°）
skyfield 参考：首场峰值 5.025°（贴 5° 门限的掠射场）
最近一场差 31991 s ≈ 8.9 h → 我方漏了那场掠射过境
```

- **判定**：真实差异（漏检），不是配对问题。同一坐标、同一 TLE、同一 24h
  窗口，我方没抓到峰值 5.025° 的那一场。
- **旁证**：旧默认站高度是 0 m 时该场低于门限、不出现；换成 `SAMPLE_SITE`
  的 200 m 后暴露。**之前 PASS 是因为高度被写成 0（近似真实站址），不是
  因为算得准。**
- **为什么没修**：`predict_passes` 的粗扫步长（60 s）+ 门限判定需要单独
  设计边缘捕获策略（二分收敛是否覆盖「峰值刚好过门限」的掠射场），
  涉及时刻精度回归面，本轮不动。
- **转绿条件**：我方列表含该场，且 `el_err_33591` / `rise_err_33591` 转绿；
  或证明参考侧门限判定有误并给出反证。
- **间歇性**：22:46 实测 FAIL（漏 5.025° 场）；22:36 与 22:36 之后的
  最终一轮 R5 判 PASS——24h 窗口随墙钟滑动，该掠射场不总是落在窗口内。
  **不许拿「最后跑那次 PASS」说这条不存在**；它是窗口依赖的偶发漏检。
- **诚实边界**：R5 PASS 的那几轮里其余 3 颗误差 0.01–0.05°、升起时刻
  1–5 s；FAIL 那轮同一批数字也是这个量级，差异只在 NOAA-19 这一场。
- **为什么没有 nodeid**：实现在 `scripts/hw_acceptance/ring5_satellite_passes.py`；
  不需射频硬件，但依赖 skyfield/TLE 与随墙钟滑动的 24h 窗口，仓库里没有固定
  时刻/TLE 的 pytest 节点。
- **现在能否机检**：**半可机检**。脚本可离线跑（`--lat/--lon/--alt/--out`），
  但窗口与 TLE 可变，直接接 CI 会抖动；当前不满足「可复跑」的稳定性要求。
- **人工复核（谁/多久/看什么）**：硬件验收线（该脚本无活跃 claim），每两周 1 次
  （发版前必跑），固定 TLE + 固定观测时刻跑
  `python scripts/hw_acceptance/ring5_satellite_passes.py --lat 45 --lon 120 --alt 200`，
  专看 NOAA-19 的 5.025° 掠射场是否在列；连续两轮不在列即保持红。
- **2026-11-14 机制修复（条目仍未转绿）**：漏检根因是「擦边补点只探 60 s
  单元中点」，不是仰角门也不是二分容差。新判据
  `tests/test_grazing_pass_detection.py` 用固定 TLE（ISS 2026-297）与固定
  时刻复现同类掠射场：峰 5.0062°、过 5° 仅 13 s；60 s 粗扫两端
  4.949°/4.749°，峰距单元中点 10.9 s（中点仰角 4.998°），旧实现 0 检出。
  改为单元内按 `PASS_FINE_STEP_S`（2 s）细分找峰后 1 检出，峰值与 1 s 参照
  差 ≤0.01°、AOS/LOS ≤1.5 s；把门限抬到 5.0112° 时仍 0 检出（证明确实没有
  放低门限）。本条目**不因新用例转绿**：原 NOAA-19 场的 TLE/观测时刻未入库，
  `el_err_33591`/`rise_err_33591` 无法复跑，仍需硬件验收线按原 TLE 复核。
- **2026-11-14 原场溯源结论：原始素材已不可得。** 检索范围与结果：
  ① 全仓检索 `33591`/`NOAA-19` 只命中 TLE 数据文件与源码默认值，没有 R5 运行产物；
  ② `git log --all -S "5.025"` / `-S "31991"` 只命中本台账文字本身，没有任何带
  TLE+观测时刻的输出；`git log --all -S "1 33591U"` 命中的都是 TLE 数据文件；
  ③ 已删文件历史（`--diff-filter=D`，路径/内容含 `33591`）为空，`output/` 与
  `.tmp*`/`.locks` 各 worktree 副本里也只有同一份源码与台账；
  ④ 根因：`scripts/hw_acceptance/ring5_satellite_passes.py` 每次
  `fetch_tle_record(norad, max_age_hours=24.0)` 现取 TLE、窗口起点取
  `time.time()`，运行结果不落库。原场的 TLE 与时刻**无法复原**。
- **2026-11-14 替代场（替代场，不是原场）**：用仓库历史里真实出现过的
  NOAA-19 TLE（epoch `26268.85039999`，`mbdsdr_ai/sat_tracker.py` 的
  `2a4a87d9` 版本）加原站点 45°N/120°E/200 m，造一个等效掠射场：
  2026-10-04 05:26:48Z 峰值 **5.0027°**、过 5° 门限约 11 s；60 s 网格端点
  最大 4.9896°、30 s 单元中点最大 4.9740°——旧「只探中点」实现 0 检出。
  **明确标注这是替代场，不宣称还原了原场。**
- **检出判据（替代场）**：`tests/test_grazing_pass_detection.py` 新增 4 条
  （`test_noaa19_substitute_case_is_real_and_narrower_than_one_coarse_cell`、
  `test_noaa19_coarse_grid_and_midpoints_stay_below_gate`、
  `test_predict_passes_detects_noaa19_substitute_grazing_pass`、
  `test_noaa19_gate_not_relaxed`）：固定 TLE + 固定 24 h 窗口（起点
  2026-10-04T00:00:00Z），要求该场恰好检出 1 次，峰值与 1 s 参照差 ≤0.01°、
  AOS/LOS ≤1.5 s；门限抬到 5.0077° 时 0 检出。门限仍 5.0°、二分容差仍 0.5 s。
- **反证实测（2026-11-14）**：把擦边补点临时改回「只探单元中点」后，本文件
  `2 failed, 5 passed`——ISS 场与 NOAA-19 替代场两条检出用例同时红（均为
  0 次）；恢复 2 s 细分后 `7 passed`。
- **口径**：替代场判据绿 ≠ K12 转绿。原场 `el_err_33591`/`rise_err_33591`
  仍不可复跑；本条继续以「原场素材不可得 + 替代场已过判据」打开，等硬件
  验收线按真实 TLE 复核后再定。
- **首次记录**：2026-11-09 22:46。

---

## K13 — 场景 B 天空视图仰角与 sgp4 直算差 0.23°（2026-11-09 23:05，已转绿 `dad6324f`）

- **再检绑定**：验证提交 `85926a51`；文件集合 `mbdsdr_ai/decoders.py`、`tests/test_e2e_operation_scenarios.py`
- **再检（2026-12-15，Windows 主工作树，R8 清账）**：`befc9169` 之后解码链被第十二批与
  BE/BG 两轮留痕碰过，按再检义务离线复跑（`MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen`）：
  `python -m pytest tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live -q`
  → `2 passed in 2.79s`。时间拨表、人工确认与合成 IQ 仍是测试替身，**不是真机接收证据**。
  绑定更新为 `85926a51`。
- **再检（2026-12-06，Linux 沙箱，真实 TLE）**：显式 `MBDSDR_OFFLINE=0 MBDSDR_ALLOW_NETWORK=1`
  （仅取消 `MBDSDR_OFFLINE` 不够，根 `tests/conftest.py` 会补设为 1），使用新获取的真实
  NOAA 19 TLE；`python -m pytest tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live -q`
  → `2 passed in 6.50s`。时间拨表、人工确认与合成 IQ 仍是测试替身，不是真机接收证据。
  两个绑定文件在本工作树无未提交修改；再检基线 `befc9169`。
- **再检（2026-11-18，主工作树，R8 清账）**：`dad6324f` 之后 `decoders.py` 有 5 笔、本文件
  1 笔后继改动（见 R8 点名），按再检义务重跑：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live -q`
  → `2 passed in 2.08s`。绑定更新为 `87141024`。

```
tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum
assert abs(elev - st["elevation"]) <= 0.2
  → elev=37.8（工具回执） vs st=38.0272（compute_satellite_state）
  → 差 0.227，超阈值 0.013
```

- **根因（2026-11-13 修订，推翻原「历表缓存 10 秒一刷」）**：该链路
  `sky_view_visible → new_spacetime.compute_visible_satellite_count →
  decoders.list_visible_satellites → decoders.compute_satellite_position`
  **没有任何缓存/刷新**，每次现算。真正的分叉是
  `decoders.compute_satellite_position` 用 `time.gmtime(timestamp)` 把时刻
  截到整秒；而 TimeEngine `set_unix(整数)` 后 `now_unix()` 因 JD 往返落在
  整秒下方约 18µs，截断后整整退回 **1 秒**，参考侧
  `orbit.compute_satellite_state(when=t_off)` 用精确时刻。差值 = 该几何下
  1 秒的仰角变化量：2026-11-13 当天首场 0.074°（绿），24h 内最大 0.2598°（红），
  历史 0.227° 是同一机制下更陡的一场。即「1 秒量化 × 当天过境几何」，
  不是「跳时刻后没等刷新」。
- **不是抖动（保留原文）**：连跑两次都红（7.86s / 7.92s），是当前时刻的确定性差异。
- **修复**：`decoders.compute_satellite_position` 改为直接用 Unix 秒算儒略日
  （`jd_utc = timestamp/86400 + 2440587.5`，`jd=int(jd_utc)`，`fr=jd_utc-jd`），
  保留亚秒，与 `orbit` 同一口径；删除 `time.gmtime` + `jday` 的整秒截断。
- **确定性反证**（固定偏移、无 sleep、不依赖运行时刻）：
  `tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live`
  把工具物理时刻固定回退 60 s（等价「跳时刻后没跟上」），同一仰角判据必须
  `AssertionError`。
- **改前/改后（独立 worktree 实测）**：
  - 改前 worktree `d:\mbdsdr\_wt\k13-before`（HEAD `99a61044`）
    - 当日单跑：`test_scenario_b_sky_to_spectrum` **1 passed**（该场几何恰好
      只差 0.074°，说明原「绿」不代表修好）；
    - 固定 epoch `1794576350`（2026-11-13T13:25:50Z，当日 1s 仰角变化最大处，
      取本地 TLE 缓存算得）：工具 49.8272° vs 直算 50.0732°，差 **-0.2459°**
      → 判据**红**（工具走 TimeEngine 缺省时刻，参考侧显式同刻）。
  - 改后 worktree `d:\mbdsdr\_wt\kred-99a61044`
    - 同固定 epoch：差 **-0.0001°** → 绿；
    - `tests/test_e2e_operation_scenarios.py` 全文件 **5 passed**；
      K13 两条节点连跑 3 次均 `2 passed`。
- **复跑命令**：

  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest \
    tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum \
    tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live -q
  ```
- **转绿条件**：`test_scenario_b_sky_to_spectrum` 与 `test_scenario_b_sky_guard_is_live`
  在**固定 epoch** 下确定性地「主用例绿 + 反证红」——主用例仰角差 ≤0.2°，反证把
  工具时刻固定回退 60 s 时必须 `AssertionError`；任一运行时刻单跑不得因当天过境
  几何在绿/红间摇摆。
- **诚实边界**：用例仍依赖「24h 内有一场 NOAA 19 过境 + 本地有可用 TLE」，
  无 TLE 时 skip（环境前置条件，与本红无关）；但判据本身不再随当天过境几何
  在绿/红之间摇摆——1 秒级时间差已消除（改前/改后同刻差 0.2459° → 0.0001°）。
- **状态**：已转绿（首次修复提交 `34a1fd11`「K13 收口——去掉卫星位置的整秒截断
  并加确定性反证」；2026-11-13 在干净 worktree `D:\mbdsdr\_wt\kcheck-dad6324f`
  （`dad6324f`）复跑 `2 passed`，见下）。历史原文保留不改，仅追加本次结论。
- **本次复跑（2026-11-13，`dad6324f` 干净 worktree）**：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_to_spectrum tests/test_e2e_operation_scenarios.py::test_scenario_b_sky_guard_is_live -q`
  → `2 passed, 1 warning in 6.54s`。绑定验证提交取本次跑绿的 `dad6324f`；
  `34a1fd11` 是首次修复提交，供追溯。

---

## K14–K16 — 读数一致线交叉撞到的三条存量红（2026-11-12，均非本线引入）

**验证方式**：独立 worktree 检出 HEAD `859b7003`（不读工作区，避免「HEAD 红」与
「本地半截改动」混成一个现象），三条各单节点跑一次，均**确定性红**（非抖动）。
首次变红均用 `git log -S` 限定到具体文件定位，并用父提交内容核对「红之前是绿的」。

**统一复跑命令**

```bash
QT_QPA_PLATFORM=offscreen python -m pytest "<nodeid>" -q
```

| ID | nodeid | 首次变红 | 当前文件 owner |
|---|---|---|---|
| K14 | `tests/test_copy_units_audit.py::test_t02_help_uses_real_topbar_demod_labels` | `a287ef63`（2026-11-11 23:20） | `desktop/help_panel.py` 无活跃 claim；提交时持有者 NONE（无台账） |
| K15 | `tests/test_copy_units_audit.py::test_discoverability_ports_are_findable_from_settings_tab` | `3c23faa2`（2026-11-12 00:09） | `desktop/settings_panel.py` = 设置三环线（pid 3484，TTL 30min）；提交时持有者 性能线/6ae85f56 |
| K16 | `tests/test_main_window.py::TestThreeColumnSplitter::test_three_panes_present` | `c204e945`（2026-11-12 11:20） | `tests/test_main_window.py` = 布局锁线/59ca04d1（claim 已过期，pid 26460）；提交时持有者 右栏收窄A |

### K14 — 帮助页解调模式列表被改写，断言仍按旧全字匹配

- **失败消息首行**：`assert 'FM / WFM / NFM / AM / USB / LSB / CW' in _HELP`
- **分类**：存量（他线文案改动引入）。
- **根因**：`a287ef63` 在 `desktop/help_panel.py` 把
  `"（FM / WFM / NFM / AM / USB / LSB / CW）"` 改成
  `"（可切 WFM / NFM / AM / USB / LSB / CW）"`；该提交只改了
  `help_panel.py` / `troubleshooting.py` / `test_copy_entry_points.py`，
  没有改 `tests/test_copy_units_audit.py`。父提交 `a287ef63^` 的
  `help_panel.py` 仍含旧串，所以红是这一笔引入的，不是从最初就红。
- **转绿条件**（任一条，并说明为何不是放宽）：
  - 把 `FM` 重新写进该句（例如「模式」后补全 `FM / WFM / …` 的实际顶栏列表）；或
  - 断言改为从 `mode_registry` 取真实模式 label 拼串再比对 `_HELP`，
    避免再被文案改写打断。
  验收：该节点单跑 `1 passed`，且断言仍能抓到「列表少一个模式」的回归。
- **收口（2026-11-13）**：判定为**产品文案漏字**，修文案，断言不动。
  - 依据：`desktop/mode_registry.py:96` 注册了 `FM`（`_BUILTIN_MODES["FM"]`，
    频偏 75 kHz，解调函数 `mbdsdr_ai.dsp:fm_demod`）；
    `desktop/control_panel.py:159` 的 `_PANEL_MODE_ORDER` 首项就是 `FM`，
    `:462` 按「已注册」过滤后填进模式下拉；`desktop/main_window.py:2177-2185`
    的顶栏 `toolbar_mode_combo` 同一列表也含 `FM`。即 FM 是真可选的解调模式，
    `a287ef63` 只是把它从列举里漏掉，不是产品删了 FM，故修文案不改断言。
  - 改动：`desktop/help_panel.py:44` 的「（可切 …）」列表补回 `FM`。
  - 验证（均在独立 worktree 单跑该节点，不跑全量）：
    - HEAD `d7715275`（worktree `d:\mbdsdr\_wt\k14-head`）：
      `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_copy_units_audit.py::test_t02_help_uses_real_topbar_demod_labels -q`
      → `1 failed`（断言消息与上面登记的首行一致）；
    - `a287ef63^` = `4aa0514`（worktree `d:\mbdsdr\_wt\k14-parent`）同一命令
      → `1 passed`；
    - 改后同一 HEAD worktree 跑 K14 节点 +
      `tests/test_copy_entry_points.py::test_onboarding_entries_resolve_to_live_widgets`
      → `2 passed`（后者证明「FM」仍是真窗口控件树里点得到的原文）。
  - 提交：K14 收口提交 `a58dc94d`（2026-11-13，`git cat-file -t a58dc94d`
    已验证为 commit）。`git cat-file -t` 可验证的引用：`a287ef63`=commit、
    `4aa0514`=commit、`d7715275`=commit。

### K15 — 设置页惰性构建后，可发现性断言扫不到控件

- **失败消息首行**：`AssertionError: 服务开关与端口见右栏「服务设置」一节。`
- **分类**：存量（他线启动性能改动引入）。
- **根因**：`3c23faa2` 把 `SettingsPanel._build_ui()` 从 `__init__` 移到
  首次显示时构建（`_ui_built` / `showEvent`）；用例直接 `SettingsPanel()`
  不 `show()`，实测 `findChildren(QLabel)` 为 **0**（`QGroupBox` 也为 0），
  扫不到任何文案。父提交 `3c23faa2^` 的 `__init__` 里直接调 `_build_ui()`
  （两处命中），所以红是这一笔引入的。
- **转绿条件**：用例先触发一次构建（`panel.show()` 或显式调用面板的惰性构建
  入口）再扫文案；**不许删掉该断言**。验收：单跑 `1 passed`，且构造后不
  `show()` 时控件仍为零（惰性构建这个行为不能被改回去）。
- **注意**：工作区 `desktop/settings_panel.py` 有他线未提交修改，修复需与其
  合并后复核，别用旧 blob 覆盖。
- **收口（2026-11-13）**：只改用例，产品代码未动（工作区他线的
  `desktop/settings_panel.py` 改动未碰、未覆盖）。
  - 改动：`tests/test_copy_units_audit.py` 的用例在扫文案前对两个面板调用
    `panel.show()`，走产品自己的 `showEvent → _ensure_ui_built()` 显示入口，
    扫完再 `close()`；7 条 needle 断言一条没删、没放宽。
  - 为什么不是「把断言改成能过」：`show()` 只是复现用户真正打开设置页的路径；
    为证明用例仍依赖这条构建路径，做了行为级反证——在独立 worktree 里把
    `showEvent` 首行的 `self._ensure_ui_built()` 临时换成 `pass`，同一节点立刻
    回到 `1 failed`（仍是同一条断言消息）；恢复后 `1 passed`。若只是放宽断言，
    这条反证不会红。
  - 验证（独立 worktree 单跑该节点，不跑全量）：
    - HEAD `a58dc94d`（worktree `d:\mbdsdr\_wt\k15-head`）改前：
      `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_copy_units_audit.py::test_discoverability_ports_are_findable_from_settings_tab -q`
      → `1 failed`（断言消息与上面登记的首行一致）；
    - `3c23faa2^` = `4d156159`（worktree `d:\mbdsdr\_wt\k15-parent`）同一命令
      → `1 passed`；
    - 改后同一 HEAD worktree：该节点 `1 passed`；另跑
      `tests/test_settings_panel_lazy.py` → `3 passed`（构造后不 `show()` 时控件
      仍为零，惰性构建契约没被改回去）。
  - 提交：K15 收口提交 `6789bc85`（2026-11-13，`git cat-file -t 6789bc85`
    已验证为 commit）。`git cat-file -t` 可验证的引用：`3c23faa2`=commit、
    `4d156159`=commit、`a58dc94d`=commit。

### K16 — 右栏收窄加了一层 host，splitter 断言仍按旧父件

- **失败消息首行**：
  `assert <QWidget name="rightColumnHost"> is <QWidget name="rightColumn">`
- **分类**：存量（他线布局改动引入）。
- **根因**：`c204e945` 给右栏加 `rightColumnHost`（QStackedLayout：0=展开态
  长列 / 1=48px 图标条），`_main_splitter` 第 2 栏从 `RightColumn` 变成
  `_right_stack_host`；该提交只改 `desktop/main_window.py`，未更新
  `tests/test_main_window.py`。父提交 `c204e945^` 里是
  `_main_splitter.addWidget(right_col)`，HEAD 里是 `addWidget(self._right_stack_host)`。
- **现状**：工作区 `tests/test_main_window.py` 的修复已确认归属本线（布局锁线）
  ——diff 与登记描述逐条对应：点名 `rightColumnHost`、`_right_stack` 两页顺序
  （`_right_col` / `right_strip`）、`right_tab` 父件是 `_right_col`，docstring
  引用 `c204e945`。不再按「孤儿改动」处理。
- **2026-11-13 复核**：HEAD `99a61044` 独立 worktree 单跑仍 `1 failed`；主工作区
  那份未提交断言仍在，但 claim 持有进程 pid 26460 已不存在（`Get-Process` 查无），
  claim（2026-11-12 20:39 取得，TTL 10min）已过期。
- **转绿条件**：提交工作区那份 `test_main_window.py`；验收单跑 `1 passed`，
  且断言仍点名 host 层（拆掉这层要能红）。不许为了让测试绿去改产品结构。
- **收口（2026-11-13）**：随本线「conftest 每用例配置隔离 / 锁可见性」同批提交。
  验收证据：同一次全量运行（6889 tests）里
  `tests/test_main_window.py::TestThreeColumnSplitter::test_three_panes_present`
  **不在 82 条失败清单中**，其余失败照常红（不是整批变绿的假象）。
  反证方向写在断言里：拆掉 `rightColumnHost` 这层后 `sp.widget(2)` 不再是 host
  且两页顺序断言失效，必红；旧的 `sp.widget(2) is right_tab.parent()` 在拆层后
  反而仍绿，这就是必须点名该层的原因。修复只动测试断言，未改产品结构。

---

## K17 — 设置向前覆盖：3 个字段无 UI 入口也无理由（2026-11-13 实跑，已转绿 `dad6324f`）

- **再检绑定**：验证提交 `446b4245`；文件集合 `scripts/settings_inventory.py`、`tests/test_settings_ui_coverage.py`、`desktop/config_schema.py`、`desktop/control_panel.py`、`desktop/settings_panel.py`
- **再检（2026-12-15，Windows 主工作树，R8 清账）**：`befc9169` 之后 `desktop/settings_panel.py`
  被 `73a8cbdc` 的合并碰过，按再检义务复跑：
  `python -m pytest tests/test_settings_ui_coverage.py -q` → `69 passed in 2.05s`；
  `python scripts/settings_inventory.py --check` → `文档块一致`（exit 0）。
- **再检（2026-12-15，Windows 主工作树，R8 二次复核）**：`85926a51` 之后
  `desktop/settings_panel.py` 又被 `9256afa3`（K06 批次 CU）碰过，按再检义务复跑：
  `python -m pytest tests/test_settings_ui_coverage.py -q` → `69 passed in 1.76s`；
  `python scripts/settings_inventory.py --check` → `文档块一致`（exit 0）。
  条数与 2026-12-06 记录的 `69 passed` 一致，判据未放宽。绑定更新为 `85926a51`。
- **再检（2026-12-06，Linux 沙箱）**：`python -m pytest tests/test_settings_ui_coverage.py -q`
  → `69 passed in 1.35s`；`python scripts/settings_inventory.py` →
  `字段 58 / 有 UI 入口 53 / 有理由 5 / 缺失 0 / 幽灵键 0 / source_commit 91f36c27`；
  `python scripts/settings_inventory.py --check` → `文档块一致`。绑定文件无未提交修改，
  再检基线 `befc9169`；字段数由 56 增至 58 是现有 schema 的真实增量，未放宽判据。
- **再检（2026-11-19，主工作树，R8 清账）**：`87141024` 之后 `6b21ddfd`（手机指天页 + AR 指向闭环 + 赤道仪抽象落地）
  改了 `desktop/config_schema.py` 与 `scripts/settings_inventory.py`，按再检义务重跑：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_settings_ui_coverage.py -q`
  → `69 passed in 2.27s`；`python scripts/settings_inventory.py` →
  `字段 56 / 有 UI 入口 51 / 有理由 5 / 缺失 0 / 幽灵键 0 / source_commit 6b21ddfd`
  （与 `87141024` 时点的 55/51/4/0/0 相比，是 `app_mode_default` 字段落地带来的真实增量，不是判据放宽）。
  绑定更新为 `ae392d09`。
- **再检（2026-11-18，主工作树，R8 清账）**：`f549f78a` 之后 `desktop/control_panel.py` 有 4 笔、
  `desktop/settings_panel.py` 有 3 笔、`desktop/config_schema.py` 有 1 笔后继改动，按再检义务重跑：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_settings_ui_coverage.py::test_forward_every_field_has_ui_entry_or_reason -q`
  → `1 passed`；`python scripts/settings_inventory.py` →
  `字段 55 / 有 UI 入口 51 / 有理由 4 / 缺失 0 / 幽灵键 0 / source_commit 30f62a49`。
  绑定更新为 `87141024`。
- **再检（2026-11-13，R8 第二轮清账）**：`d7448d2d` 之后绑定文件又被两笔 tooltip 去重改动
  碰过——`01ce69f9` 改 `desktop/control_panel.py`（折叠头 tooltip 去掉重复分组标题，未动
  `AGC` 控件文案/锚点）、`ec2e20f5` 改 `desktop/settings_panel.py`（删与相邻注释逐字重复的
  tooltip 并缩 baseline，未动任何字段入口控件）。两笔都不改变本条判据，但按 R8 必须重跑并换绑定。
  在干净 worktree `D:\mbdsdr\.wt-k17rebind`（`f549f78a`，不含其他线未提交改动）重跑：
  - `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_settings_ui_coverage.py::test_forward_every_field_has_ui_entry_or_reason -q`
    → `1 passed in 1.24s`；
  - `python scripts/settings_inventory.py` →
    `字段 55 / 有 UI 入口 51 / 有理由 4 / 缺失 0 / 幽灵键 0 / source_commit ce1ed9ef`
    （与 `d7448d2d` 时点逐项相同，即上述两笔改动对盘点结论无影响）。
  绑定验证提交已从 `d7448d2d` 更新为本次跑绿的 `f549f78a`（`f549f78a..HEAD` 期间新增的
  `fe870899`/`d6bd34d0` 只碰 `docs/COORDINATION.md` 与 `tests/test_safe_commit_exclude.py`，
  不在本文件集合内，绑定仍成立）。
- **再检（2026-11-13，R8 首轮清账）**：旧验证提交 `ffeeb7c5` 之后
  `desktop/control_panel.py` / `desktop/settings_panel.py` 又有改动，曾被 R8 退回
  待复核；改用 `dad6324f` 复跑后，`desktop/control_panel.py` 又被 `08e61bd5`
  （AGC/增益能力探测改「真是否实现」）碰过，R8 再次退回。本次在干净 worktree
  `D:\mbdsdr\_wt\kcheck-k17`（`d7448d2d`，不含其他线未提交改动）重跑：
  - `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_settings_ui_coverage.py::test_forward_every_field_has_ui_entry_or_reason -q`
    → `1 passed in 1.55s`；
  - `python scripts/settings_inventory.py` →
    `字段 55 / 有 UI 入口 51 / 有理由 4 / 缺失 0 / 幽灵键 0 / source_commit ce1ed9ef`。
  绑定验证提交已从 `dad6324f` 更新为本次跑绿的 `d7448d2d`。

- **nodeid**：`tests/test_settings_ui_coverage.py::test_forward_every_field_has_ui_entry_or_reason`
- **复跑命令**：
  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen \
    python -m pytest tests/test_settings_ui_coverage.py::test_forward_every_field_has_ui_entry_or_reason -q -rf
  ```
- **失败消息首行**：
  `AssertionError: 以下 schema 字段既没有 UI 入口也没有登记理由（配置漂移源头）：`
  实测 `Report(fields=55, ui_entries=50, reasons=2, missing=['agc_enabled',
  'settings_expanded_groups', 'right_column_expanded_section'])`。
- **首次记录**：2026-11-13（HEAD `99a61044`，独立 worktree
  `d:\mbdsdr\_wt\kred-99a61044` 单跑）。
- **首次变红**：`2a07f344`（2026-11-11 22:14「术语统一：扫频/书签」）。该提交把
  `desktop/control_panel.py` 的 `self.agc_check = QCheckBox("AGC 自动增益")` 改成
  `QCheckBox("硬件 AGC")`，而 `scripts/settings_inventory.py` 的 `agc_enabled` 锚点
  仍是旧文案 → UI 入口 51→50。另两键由 `20652e90`（2026-11-11 22:26「登记两个
  持久化键」）写入 `desktop/config_schema.py`，但无 UI 也未进 `INTERNAL_REASONS`。
  定位方式：`git log -S`（未逐提交 checkout 复跑）。
- **根因**：盘点锚点跟着产品文案走，文案改了锚点没跟；内部持久化键入库时没有
  同步登记「为什么没有 UI」。
- **当前 owner**：无（K17 已于 2026-11-13 在 `dad6324f` 干净 worktree 复跑转绿）；
  `scripts/settings_inventory.py` 无活跃 claim；`desktop/settings_panel.py` 仍属
  设置三环线，本笔未触碰。
- **收口判定（逐字段）**：
  - `agc_enabled`：不是缺控件，是锚点过时。控件文案早在 `2a07f344` 改为
    `QCheckBox("硬件 AGC")`，产品形态正确，**不补新控件/不改 UI**，按实际控件
    更新 `INTERNAL_UI_ANCHORS`。
  - `settings_expanded_groups` / `right_column_expanded_section`：持久化的是设置页
    分组与右栏手风琴的「上次展开态」界面记忆——用户的表达方式就是点分组/节标题
    本身；再补设置项会形成两个真相源，且没有可通过它表达的长期偏好。**不补入口**，
    在 `INTERNAL_REASONS` 写明「为什么不该暴露」。
- **转绿提交**：`ffeeb7c5`（`git cat-file -t ffeeb7c5` = commit）。
- **验证（实跑）**：单跑该 nodeid → `1 passed`；
  `python scripts/settings_inventory.py` → `字段 55 / 有 UI 入口 51 / 有理由 4 /
  缺失 0 / 幽灵键 0`。
- **反证（实跑）**：
  - 删掉 `settings_expanded_groups` 理由 → 红，报
    `missing=['settings_expanded_groups']`（`ui_entries=51, reasons=3`）；恢复后绿。
  - 把 `agc_enabled` 锚点改回旧文案 `AGC 自动增益` → 红，报
    `missing=['agc_enabled']`（`ui_entries=50, reasons=4`）；恢复后绿。
- **转绿条件**：上述逐字段判定落地后，单跑该 nodeid `1 passed`，
  `python scripts/settings_inventory.py` 报「字段 55 / 有 UI 入口 51 /
  有理由 4 / 缺失 0」；反证：删任一 `INTERNAL_REASONS` 条目或把
  `agc_enabled` 锚点改回旧文案，该节点必须红。

---

## K18 — 设置盘点表与脚本读数不一致（2026-11-13 实跑，已转绿 `dad6324f`）

- **再检绑定**：验证提交 `85926a51`；文件集合 `docs/settings-inventory.md`、`scripts/settings_inventory.py`、`tests/test_settings_ui_coverage.py`、`desktop/config_schema.py`
- **再检（2026-12-15，Windows 主工作树，R8 清账）**：`befc9169` 之后
  `docs/settings-inventory.md` 被 `61e50a4d`、`4b507f99` 两笔文档重定位碰过（只改行号引用，
  未改字段读数），按再检义务实测：
  `python scripts/settings_inventory.py --check` → `文档块一致`（exit 0）；
  `python -m pytest tests/test_settings_ui_coverage.py -q` → `69 passed in 2.05s`。
  生成文档与脚本一致，无需 `--write`。绑定更新为 `85926a51`。
- **再检（2026-12-06，Linux 沙箱）**：`python scripts/settings_inventory.py --check` →
  `文档块一致`；`python -m pytest tests/test_settings_ui_coverage.py -q` → `69 passed`。
  当前 `source_commit 91f36c27`，58/53/5/0/0；生成文档与脚本一致，无需 `--write`。
  绑定文件无未提交修改，再检基线 `befc9169`。
- **再检（2026-11-19，主工作树，R8 清账）**：`87141024` 之后 `6b21ddfd` 改了 `docs/settings-inventory.md`
  与 `desktop/config_schema.py`，复跑 `test_inventory_table_matches_script` 红：块内 `source_commit` 仍是
  `30f62a49`，脚本已算到 `6b21ddfd`（`app_mode_default` 落地）。按生成器口径
  `python scripts/settings_inventory.py --write` 重生成后：`--check` → `文档块一致`；
  `python -m pytest tests/test_settings_ui_coverage.py -q` → `69 passed in 2.27s`；
  `python scripts/settings_inventory.py` → `字段 56 / 有 UI 入口 51 / 有理由 5 / 缺失 0 / 幽灵键 0 / source_commit 6b21ddfd`。
  **未提交披露**：本次 `--write` 改动（仅 `source_commit` 单元格）仍在工作树；提交后本绑定会按 R8 自动退回，
  需换绑到含该改动的提交。
- **再检（2026-11-18，主工作树，R8 清账）**：`20d71e92` 之后 `docs/settings-inventory.md` 被两笔
  文档提交、`desktop/config_schema.py` 被 `30f62a49` 碰过，R8 退回待复核。复跑发现**真漂移**：
  `test_inventory_table_matches_script` 红，块内 `source_commit` 仍是 `ce1ed9ef`
  （`30f62a49` 之后 `config_schema.py` 已变），数字三项一致。
  按生成器的设计口径 `python scripts/settings_inventory.py --write` 重生成后：
  `python -m pytest tests/test_settings_ui_coverage.py::test_inventory_table_matches_script -q`
  → `1 passed`；`python scripts/settings_inventory.py --check` → `文档块一致`；
  `python scripts/settings_inventory.py` → `字段 55 / 有 UI 入口 51 / 有理由 4 / 缺失 0 / 幽灵键 0 / source_commit 30f62a49`。
  **未提交披露**：本次 `--write` 改动（`ce1ed9ef`→`30f62a49`，仅 commit 单元格一行）
  仍在工作树；提交后本绑定会按 R8 自动退回，需换绑到含该改动的提交。
- **再检（2026-11-13 晨，R8 三次清账）**：`docs/settings-inventory.md` 在 `8199fcd2`
  之后又被 `b6b2bb34`（块级标记后补空行）与 `cda691ae`（块级 E4 标记第 2 批）
  改动，R8 再次退回待复核。本次在 `20d71e92` 工作树实跑
  `python -m pytest tests/test_settings_ui_coverage.py::test_inventory_table_matches_script -q`
  → `1 passed`，`python scripts/settings_inventory.py --check` → `文档块一致`；
  两笔改动只加块级标记，未动盘点数字。绑定更新为 `20d71e92`。
- **再检（2026-11-13 深夜，R8 二次清账）**：`docs/settings-inventory.md` 又被
  `8199fcd2`（12 条行号按 HEAD 重定位）改动，R8 把本条退回待复核；在当前
  工作树实跑 `pytest tests/test_settings_ui_coverage.py::test_inventory_table_matches_script`
  → `1 passed`，`python scripts/settings_inventory.py --check` → `文档块一致`，
  绑定更新为 `8199fcd2`。
- **再检（2026-11-13，R8 清账）**：`docs/settings-inventory.md` 在旧验证提交
  `a92d74c4` 之后被重生成 3 笔，曾被 R8 退回待复核。本次在
  `D:\mbdsdr\_wt\kcheck-dad6324f`（`dad6324f`）实跑：
  - `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_settings_ui_coverage.py::test_inventory_table_matches_script -q`
    → `1 passed`；
  - `python scripts/settings_inventory.py --check` → `文档块一致`。
  绑定验证提交已从 `a92d74c4` 更新为本次跑绿的 `dad6324f`。

- **nodeid**：`tests/test_settings_ui_coverage.py::test_inventory_table_matches_script`
- **复跑命令**：
  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen \
    python -m pytest tests/test_settings_ui_coverage.py::test_inventory_table_matches_script -q -rf
  ```
- **失败消息首行**：
  `AssertionError: docs/settings-inventory.md 数字表与脚本盘点结果不一致：`
  文档块实际为 `53 字段 / 51 有 UI / 0 缺失 / source_commit a2be554a`；
  当前脚本盘点为 `55 / 50 / 3 / ce1ed9ef`。
- **首次变红**：`2a07f344`（2026-11-11 22:14，UI 入口 51→50、缺失 0→1），随后
  `20652e90`（22:26，字段 53→55、缺失 1→3）；表最后一次生成在 `a2be554a`
  （2026-11-11）。定位方式 `git log -S`。
- **当前 owner**：无（K18 已于 2026-11-13 在 `dad6324f` 干净 worktree 复跑转绿）。
  `docs/settings-inventory.md` 原为机制线孤儿 claim（pid 34636 已退出、心跳过期
  +1611.8min、工作区无在途改动），按 COORDINATION §6.1.4 2026-11-13 记录型接管，
  提交后已释放。
- **根因复核（修正原判断）**：表**不是手写**的——块由
  `scripts/settings_inventory.py --write` 生成，`test_inventory_table_matches_script`
  整块比对脚本产出，手改即红。真实根因是 `config_schema` 两次变更
  （`2a07f344`、`20652e90`）后没有重新生成，块内数字停在 `a2be554a` 的快照。
- **转绿提交**：`a92d74c4`（`git cat-file -t a92d74c4` = commit，含接管记录）。
- **验证（实跑）**：`python scripts/settings_inventory.py --write` 后单跑 → `1 passed`；
  整文件 `tests/test_settings_ui_coverage.py` → `67 passed`；
  `python scripts/settings_inventory.py --check` → `文档块一致`；
  `source_commit = ce1ed9ef` 与 `git log -1 --format=%h -- desktop/config_schema.py` 一致。
- **反证（实跑）**：把块内 `55` 改成 `54` → 该 nodeid 红，diff 显示
  `+ 字段数 | **54**` vs `- 字段数 | **55**`；还原后绿。
- **转绿条件**：`python scripts/settings_inventory.py --write` 生成的数字块与
  `--check` 一致，单跑该 nodeid `1 passed`；反证：手改块内任一数字必须红。
- **残留说明**：§0 的 2026-11-05 取证表是历史快照，不在本守卫范围，未改。

---

## K19 — 源码文本 pin 棘轮（2026-11-13 收口后 2026-11-17 复红，未清）

- **收口（2026-11-22，工作树，未提交）**：复红根因是 `tests/test_pass_time_single_source.py` 的 **14 处新增 pin 未登记**。逐条判定：TimelineEngine 台账行 12 处（数值由 `grid_manifest()` 拼出；「无细扫/7.6」是负向守卫，「不是卫星位置精度/保留粗扫网格点/AOS-LOS 二分」是定性口径）与三处消费方文本守卫 2 处（`agent/controller/sdr_tools` 必须引用 `accuracy_note` 且不得再手写旧秒数）——行为测试无法等价覆盖。按棘轮允许的例外逐条写入基线（`owner=时间线（AOS/LOS 二分）` + 理由），基线 **58→72**，`BUILT_AT` 同步 72。
  复跑 `python -m pytest tests/test_source_pin_ratchet.py tests/test_pass_time_single_source.py -q` → **21 passed**；`tests/test_help_path_truthfulness.py` 同批 **17 passed**（上一读数的另一条存量红已不存在）。
  **未清原因**：仍不允许提交，条目保留「待提交后换绑 hash」；工作树已绿。

- **历史绑定（已失效：2026-11-17 复红）**：验证提交 `d3b91c19`；文件集合 `tests/test_usb_hotplug.py`、`tests/test_file_source_robust.py`、`tests/test_safe_commit_exclude.py`、`tests/test_source_pin_ratchet.py`
- **再检（2026-11-18，主工作树，本轮收尾）**：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_source_pin_ratchet.py -q`
  → `1 failed, 4 passed`（4 passed 含本轮新增的两条扫描器精度用例）；
  `python scripts/audit_source_text_pins.py` →
  `扫描 900 个测试文件；命中 100 处 / 31 个文件（其中 47 处读的是 tmp_path 运行期数据，不计入源码 pin）`。
  按 `(path, func, pinned)` 与基线 `docs/source-pin-ratchet-baseline.json`（58 条）做差集
  （跳过 `origin=tmp`）：**源码 pin 53 处，新增 2 处**（上一读数是新增 14 处）。
  本轮改写/删除的结构性 pin：`test_spacetime_features` 的源码扫描用例删除
  （`test_station_upsert_and_clear_never_invents_coordinates` 补 `assert len(col) == 0`）、
  `test_klobuchar_no_default` / `test_rtk_no_dead_states` 的源码扫描用例删除（同文件行为用例已覆盖）、
  `test_physical_constant_registry` 的首个 if 分支守卫删除
  （`compute_refraction(-23.0, Observer()) is None` 已覆盖「气象未知不许返回 0.0」）、
  `test_satellite_catnr_identity` 改为直接取 `sat_catalog.BUILTIN_META`，并新增
  `test_loader_labels_builtin_from_sat_catalog`（注入目录 → 内置/本地缓存标签跟着变）、
  `test_tle_policy_single_source` 改为 `test_display_policy_delegates_to_tracking_policy`
  （面板 `_tle_policy(age)` 与 `tracking_policy(...)` 逐档对拍）、
  `test_claim_liveness_one_source` 改为 spy 行为计数（两边 `claim_active` 都必须被调用）；
  `desktop/rf_sky_view.py` 删除从未使用的局部 `SATELLITE_META` 及其 `BUILTIN_META` 导入。
  **余 2 处改写为 Dart 行为用例**：
  - 删 `tests/test_mobile_asterism_overlay.py::test_dart_declares_unverified`（只扫 Dart 注释里的
    `flutter test` / `未验证` 字样，无运行时等价），改为 `mobile/test/asterism_overlay_test.dart`
    的 11 条行为用例（合成 `stars.bin` 字节解析、坏字节必抛、星官 JSON、`compute` 对准/裁边/转开）。
  **工作树 0 条新增 pin；销账待提交后换绑 hash**：本轮不允许提交，条目状态保持未清。
  **本条不宣称已绿**；转绿条件见下（逐条改行为/AST 断言，不许加基线行）。
- **再检（2026-11-13 07:05，R8 清账）**：`tests/test_safe_commit_exclude.py` 在验证提交
  `d3b91c19` 之后又被三笔改动——`c18976f4`（`--files` 重复传参合并）、`d6bd34d0`
  （计时探针行误带入）、`d0881d80`（把探针行移除），R8 退回待复核。本次在 `d0881d80`
  工作树按下方复跑命令重跑四个文件：
  `python -m pytest tests/test_source_pin_ratchet.py tests/test_file_source_robust.py
  tests/test_usb_hotplug.py tests/test_safe_commit_exclude.py -q -rf`
  → **49 passed in 20.83s**（比上次 48 passed 多 1 条：本轮新增的
  `test_repeated_files_flag_commits_every_declared_file`，不属于源码文本 pin）。
- **收口（2026-11-13，验证提交 `d3b91c19`）**：4 条回加的 pin 逐条判定后全部改写，
  不再靠再删一遍（`cc2f8109` 已证明删了会被加回来）：
  - `test_usb_hotplug.py::test_module_has_no_reconnection_dependency` 的
    `"reconnect"` / `"reconnection"` → AST 结构断言：模块里不存在以 reconnect
    命名的函数/方法/属性/导入；行为侧由
    `test_replug_same_identity_is_a_plug_event_not_another_device` 兜底（拔插只产
    事件、不产连接动作）。注释里提到 reconnect 不再误红。
  - `test_file_source_robust.py::test_recover_backs_up_corrupt_meta_with_recovery_reason`
    的 `"恢复流程触发"` / `"不是用户删除"` → 断言对象其实是运行期生成的
    `.reason.txt`（`write_reason` 压成一行），不是源码；改为取整行后按行断言。
  - 收口时又发现 `f418d8d5` 新增的
    `test_safe_commit_exclude.py::test_exclude_pure_deletion_hunk` 两条同型 pin
    （临时 git 仓库里的 `doc.md`），一并改为按行成员断言。
  - 实跑 `python -m pytest tests/test_source_pin_ratchet.py
    tests/test_file_source_robust.py tests/test_usb_hotplug.py
    tests/test_safe_commit_exclude.py -q` → **48 passed in 19.94s**；干净 worktree
    `D:\mbdsdr\_wt\kcheck-k19`（`d3b91c19`）连同 tooltip 两组共 **65 passed**。
  - 仍然保留的 2 条文本 pin（`docs/source-pin-ratchet-baseline.json` 里带 owner +
    reason 的人工验收卡串）不动，理由见本节「该留 2 条」。
- **为什么失守（2026-11-13 在 HEAD 实跑）**：当时 `748a2992` / `b00a73d3` / `ce31ff20`
  确实把 33 条清到 0，但后继提交又往同一批测试文件加回 4 条源码文本 pin：
  - `cc2f8109`（恢复流程覆盖损坏 meta 前必须备份留证）→
    `tests/test_file_source_robust.py::test_recover_backs_up_corrupt_meta_with_recovery_reason`
    新增 `"不是用户删除"`、`"恢复流程触发"` 两条；
  - `64b0b397`（接入运行期热插拔监听）→
    `tests/test_usb_hotplug.py::test_module_has_no_reconnection_dependency`
    新增 `"reconnect"`、`"reconnection"` 两条。
  2026-11-13 在干净 worktree `D:\mbdsdr\_wt\kcheck-dad6324f`（`dad6324f`）单跑
  `python -m pytest tests/test_source_pin_ratchet.py -q` → **1 failed, 2 passed**，
  失败首行
  `AssertionError: 新增源码文本 pin（必须改成行为断言，或由 owner 在基线写明理由）：`。
  不是当时写错，而是「已转绿」只核了一次：没有「验证提交之后同文件再变就退回
  待复核」的机制。本条现由 R8 自动退回待复核；2026-11-13 已按上面的判定逐条
  改写并重跑，绑定更新为 `d3b91c19`。

- **再检（2026-11-17，主工作树）**：本条再次红，维持未清。实跑
  `python -m pytest tests/test_source_pin_ratchet.py -q` → **1 failed, 2 passed**，
  `新增源码文本 pin` **51 处 / 17 个文件**；对应
  `python scripts/audit_source_text_pins.py` 首行「扫描 813 个测试文件；命中 108 处 / 35 个文件」，
  基线仍是 58 条（`BUILT_AT` 未上调）。为区分「本地未提交改动」与「HEAD 既有」，
  另把 HEAD 的 `tests/` 与基线归档到临时目录复算：**108 处 / 基线 58 / 新增 52**，
  说明这不是本轮改动引入的，而是基线之后的提交又往测试里加回 pin（同一失守形态）。
  主要来源（按处数）：`tests/test_append_coordination_row.py` 8、
  `tests/test_safe_commit_exclude.py` 8、`tests/test_spacetime_features.py` 5、
  `tests/test_gmst_single_source.py` 4、`tests/test_tle_policy_single_source.py` 4；
  其余 12 个文件各 1–3 处。转绿条件不变：逐条改成行为/AST 断言，**不许往基线加行**，
  改完按下面复跑命令复核。
- **再检（2026-11-17，grp0b 分段全量跑）**：`tests/test_source_pin_ratchet.py::test_no_new_source_text_pins`
  仍在红，报**新增 51 处 / 17 个文件**，与上一条再检的 51 处逐一对应（同一批
  存量 pin，非本轮改动引入）。日志 `d:/mbdsdr/output/_grp0b_20261117.log`
  （该分段 `2 failed, 2086 passed`，另一条红是 swallow 白名单行号随注释漂移，
  已按扫描器行号把 `scripts/swallow_whitelist.json` 的 ring6 条目 105→107 改正，
  见 COORDINATION「2026-11-17 续四」13）。转绿条件与判定口径不变。
- **nodeid**：`tests/test_source_pin_ratchet.py::test_no_new_source_text_pins`
- **复跑命令**：
  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen \
    python -m pytest tests/test_source_pin_ratchet.py -q -rf
  ```
- **失败消息首行**：
  `AssertionError: 新增源码文本 pin（必须改成行为断言，或由 owner 在基线写明理由）：`
- **首次变红**：`469de07c`（2026-11-11 22:43，`test_tooltip_guard` 新增
  `"配置意图，不是设备读数"` pin）。基线最后更新是 `01cf93de`（2026-11-06），
  其后任何新增 pin 都会让该节点红；定位方式 `git log -S`（按文件取最早一条，
  未逐提交 checkout 复跑）。
- **逐条判定结果（33 条，不按文件成批）**：**删 16 / 改 15 / 留 2**。

### 该删 16 条（能用行为断言替代，或已被既有断言覆盖）

- 4 条与既有行为用例/AST 硬闸重复，直接删：
  `".setText("`、`"QApplication.clipboard"` 已有
  `test_copy_path_button_copies_without_opening_directory` 覆盖；
  `"QDesktopServices"`、`"startfile"` 已由同文件 AST 硬闸
  `test_module_has_no_write_or_delete_calls` 覆盖（含参数化反证）。
- 3 条 `"QScrollArea"` / `"QTextEdit"` / `"setPlainText"` 改为新增行为用例
  `test_reason_text_renders_full_inside_scroll_area`：真的构造对话框，断言
  长理由 `toPlainText() == long_reason`、只读、且祖先链上有 `QScrollArea`。
- 2 条 tooltip（`"配置意图，不是设备读数"`、`"（默认 · 未确认）"`）改为
  构造 `DevicePanel` 读渲染后的 `sr_edit.toolTip()`。
- 3 条 `payload["_gain"/"_ppm"/"_bandwidth"]` 改为
  `test_store_fills_every_connect_payload_key`：写入意图后直接断言
  `fill_payload` 带出四个键。
- 2 条岛内对比度负向 pin（`"QPen(_GRID"`、`"p.setPen(MUTED)"`）改为
  渲染时收集 `setPen` 颜色（`_pens_from_paint`），断言 `_GRID`/`MUTED`
  不在实际画笔集合里。
- 2 条注释文本 pin（`"此值不适用于产品立体声探测"`、
  `"此值不适用于硬件验收"`）直接删：注释不承载行为，两阈值分离已由
  命名、不等与大小关系四条断言覆盖；注释措辞变更不应让用例红。

### 该改 15 条（pin 写法让结果不可靠）

- 9 条断言的其实是**运行期生成的文件**（`.reason.txt` / 启动日志 /
  临时 git 仓库里的 doc.md），不是源码文本；扫描器按
  `read_text()` / `open().read()` 误判成源码 pin。原写法把整份文本当
  子串匹配，换行与空白一变就抖。改为按行断言（行数 / 逐行包含 /
  精确行成员），语义不变且更严格：`test_config_persistence_safety.py`（3）、
  `test_device_owner_lock.py`（2）、`test_startup_selfcheck.py`（3）、
  `test_safe_commit_exclude.py`（1）。
- 3 条 ring3 文本匹配改为 AST：`count("PILOT_FREQ_TOL_HZ") >= 2` →
  「至少 2 个函数引用该常量」；两条 `"abs(f_p - 19000) < 100/300" not in src`
  → 「不存在 `abs(f_p …)` 与裸 100/300 字面量比较」。空格/换行不再影响判据。
- 1 条 `f"def {name}("` → AST `FunctionDef` 判定，避免命中注释或调用。
- 2 条时间机器描边 pin（`"QPushButton:hover { border-color: #8f95a3; }"`、
  `src.count("border: 1px solid #6A7284")`）改为构造对话框读实际
  `styleSheet()`，按选择器提取描边色与 hover 色。

### 该留 2 条（只能文本断言）

已按现有 schema 登记到 `docs/source-pin-ratchet-baseline.json`，
baseline 56 → 58（`BUILT_AT` 同步 58），每条带 owner + reason：

| pinned | 为什么不能被重构掉 |
|---|---|
| `f"19000±{tol:.0f} Hz 且峰/邻域 >{snr:.0f} dB"` | 人工验收卡 `docs/hw-acceptance.md` 是给操作员逐字核对的判据表，产品代码没有可断言的消费入口；串由 ring3 两个常量拼出，改常量或改文档任一侧都会红。 |
| `f"{lo} – {hi}"` | 回放比区间只在人工卡里以文本呈现，ring4 常量没有行为调用点；串由两个常量拼出，任一侧改动都会红。 |

两条的共同出路写在 reason 里：**要让验收卡由常量生成**，之后即可改为行为断言。

### 反证（两类都实跑，不是推理）

- **行为断言类**：临时把 `desktop/module_panel.py:154` 空态画笔
  `p.setPen(CANVAS_MUTED)` 改成 `p.setPen(MUTED)` →
  `test_module_canvas_empty_state_uses_canvas_ink` 红：
  `AssertionError: 空态文字没有用画布墨色 / assert '#939393' in {'#606060'}`；
  还原后绿（`git diff` 为空）。
- **保留 pin 类**：临时把 `docs/hw-acceptance.md:169` 的 `>10 dB` 改成
  `>12 dB` → `test_pilot_acceptance_thresholds_match_doc_card` 红：
  `AssertionError: 人工卡与 ring3 导频阈值已分叉：文档里找不到由常量拼出的判据串`；
  还原后绿（`git diff` 为空）。

### 验证

- 11 个相关测试文件同会话运行：**117 passed**（37.55s，持 Qt 锁）。
- 中途另一会话（PID 24992）持锁时，单跑 ratchet 曾用 `MBDSDR_TEST_LOCK=0`
  得到 3 passed；最终结论以持锁的 117 passed 为准。
- **转绿条件**：33 条逐条处置（删 16 / 改 15 / 留 2）后，
  `test_no_new_source_text_pins` 与 11 个相关测试文件全绿（本条是销账判据，不是已绿事实；当前树复核见下条 `97fc5fc8`，结论为未满足）；留下的 2 条必须继续
  带 owner + reason，且基线只降不升（当前 56 → 58 是这 2 条的登记，不许再涨）。
  反证：把任一「改」过的断言退回文本 pin，该节点必须红。
- **2026-11-13 复核**（`97fc5fc8` 独立 worktree）：
  `python -m pytest tests/test_source_pin_ratchet.py -q` → **1 failed, 2 passed**，
  `tests/test_usb_hotplug.py::test_module_has_no_reconnection_dependency` 仍有
  `"reconnect"` / `"reconnection"` 两处文本 pin。上面那句判断尚未成立于当前树，
  本条按未清处理，不销账。
- **判断**：33 条里只有 2 条真的在钉「产品必须给操作员看到的文档判据」，
  其余 31 条钉的是实现写法——4 条与既有行为用例/AST 硬闸重复、10 条改写为
  行为或运行时取值、2 条是注释文本、9 条是扫描器把运行期文件误判成源码、
  6 条改写成 AST/运行时取值。**31/33 是「我们自己给自己写的答案」**。

---

## K20 — tooltip 守卫 4 条（2026-11-13 收口，已转绿 `5e0bb563`）

- **再检绑定**：验证提交 `94462cf4`；文件集合 `desktop/sat_track_panel.py`、`tests/test_tooltip_guard.py`、`tests/test_tooltip_dynamic_runtime.py`、`tests/test_sat_track_tle_landing.py`、`tests/test_sat_track_panel_timer_lifecycle.py`
- **再检（2026-12-16，Windows 主工作树，R8：`94462cf4` 动了本条绑定的
  `tests/test_tooltip_dynamic_runtime.py`）**：该笔只新增一条用例
  （状态面板 `port_error` tooltip 的运行时兜底）并把 constellation 的登记表达式
  改成新调用形态，判定面未变。在干净树（HEAD `94462cf4`）实跑：
  `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py tests/test_sat_track_tle_landing.py tests/test_sat_track_panel_timer_lifecycle.py -q`
  → `28 passed, 1 warning in 26.32s`。绑定更新为 `94462cf4`；
- **再检（2026-12-15，Windows 主工作树，K06 批次 CH 之后）**：
  `desktop/sat_track_panel.py` 在批次 CH 补了 2 处 `logger.debug`（时间引擎不可用
  按无时间基准处理、内置卫星目录缺失退回单星），判定与文案未变；按再检义务
  重跑四个绑定测试文件：
  `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py tests/test_sat_track_tle_landing.py tests/test_sat_track_panel_timer_lifecycle.py -q`
  → `27 passed, 1 warning in 27.12s`。绑定提交已更新为 `58a060b4`（那一笔只动本文件）；
- **本轮复跑（2026-12-06，Linux 沙箱）**：原始五个绑定文件中，四个测试文件
  `tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py tests/test_sat_track_tle_landing.py tests/test_sat_track_panel_timer_lifecycle.py`
  → `27 passed in 25.59s`；`desktop/sat_track_panel.py` 无改动。主窗延迟槽与无主兼容
  控件回归归入 `tests/test_ui_stability_resources.py`，该文件 `34 passed`，不扩大
  K20 的文件绑定。五个绑定文件均无未提交修改，再检基线 `befc9169`。
- **再检（2026-11-18，主工作树，R8 清账）**：`d4277a3d` 之后 `desktop/sat_track_panel.py` 有 8 笔、
  `tests/test_tooltip_guard.py` 有 1 笔后继改动，按再检义务重跑：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py tests/test_sat_track_tle_landing.py tests/test_sat_track_panel_timer_lifecycle.py -q`
  → `26 passed, 1 warning in 19.43s`。绑定更新为 `87141024`。
- **再检（2026-11-13，R8 三次清账）**：`d4277a3d` 只改 `desktop/sat_track_panel.py`
  （删掉逐字复写可见文字的冗余透传 tooltip）。在该 sha 的干净 worktree 上实跑：
  `pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py`
  → **17 passed（38.08s）**；
  `pytest tests/test_sat_track_tle_landing.py tests/test_sat_track_panel_timer_lifecycle.py`
  → **9 passed（1.76s）**。绑定更新为 `d4277a3d`。
- **再检（2026-11-13 深夜，R8 二次清账）**：`desktop/device_panel.py` 被
  `a33eca46`（采样率输入收 Hz 与 MS/s）改动，R8 退回待复核；在干净 worktree
  `D:\mbdsdr\_wt\kcheck-a33eca46`（`a33eca46`）实跑
  `pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py`
  → **17 passed**，当次绑定 `a33eca46`（已被上面的三次清账覆盖）。主工作树当前那 1 条红是
  `desktop/sat_track_panel.py:400 :: text`（卫星过境线**未提交**改动），
  按本节下方「未处理并点名」不计入本条。
- **收口（2026-11-13，验证提交 `5e0bb563`）**：逐处判定（不是整批豁免），并把
  `08e61bd5` 新引入的 2 处同型透传一并清掉：

  | 位置 | 判定 | 依据 |
  |---|---|---|
  | `event.detail` ×5（监听失败 / 拔出 / 拔出后复写 / 在位打不开 / 歧义） | 登记 | detail 是 `usb_hotplug` 生成的完整原因与判定依据；标签只放短句 `user_text`，悬停看完整因果；不是裸值。解除条件：detail 退化成裸数值或常量短语时，在调用点补「监听原始信息：」前缀并删登记。 |
  | `identity_note` | 登记 | `hotplug_grade` 生成完整句子（识别方式 + 换口/重启后被当成另一台设备的后果），是用户要看的限制说明。 |
  | `owner_state_label.setToolTip(text)` | 该修（已删） | 标签 `setWordWrap(True)` 会完整显示 `text`，tooltip 逐字重复、不增加信息。 |
  | `重新读取设备占用登记` too_short | 该修（文案太短，不是判据过严） | 原文只说了做什么，没说为什么/何时用；补成「重新读取设备占用登记：确认这台设备是否被其它程序占用」，不往基线塞第 4 条豁免。 |
  | `control_panel.py` 的 `base_tip` / `f'{base_tip}\n{reason}' if …`（`08e61bd5` 引入） | 登记 | 与既有 `base` / `f'{base}\n{_why}'` 同型：基础说明由 `set_*_applied` 生成，`reason` 是常量原因句。 |

  - 每条登记的 `note` 字段都写了「为什么不是裸值」与解除条件；`reason` 仍用
    schema 允许的 `passthrough`（机检把 `reason` 当闭集，说明放 `note`）。
  - 运行时兜底同步扩触发：device_panel 用假 monitor 回放四类热插拔事件 + 连接一台
    无序列号设备；control_panel 调 `set_device_capabilities(gain=True, agc=False, …)`，
    让「支持 → 只写基础说明」「不支持 → 基础说明 + 原因」两支都渲染。登记了就必须
    有非空渲染文本，否则运行时用例红（不是登记即豁免）。
  - 实跑：干净 worktree `D:\mbdsdr\_wt\kcheck-k20b`（`5e0bb563`）
    `python -m pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py -q`
    → **17 passed**。
  - 未处理并点名：`desktop/sat_track_panel.py:400 :: text` 是卫星过境线**未提交**
    改动引入的同型透传，不属本线；它一旦提交，守卫会再次红，需由该线登记或改文案。
- **为什么失守（2026-11-13 在干净 worktree 实跑）**：`294beef4` 当时 7 passed，但
  后继提交继续往同文件加透传 tooltip，登记表没跟：
  - `64b0b397` → `desktop/device_panel.py` 的 5 处 `event.detail`
    （`dad6324f` 树内为 `:537` / `:555` / `:561` / `:568` / `:572`）、
    `:677 :: text`、`:860 :: identity_note` 未登记；
  - `03fe46c0` → `desktop/device_panel.py`「重新读取设备占用登记」tooltip 长度 <12。
  2026-11-13 在 `D:\mbdsdr\_wt\kcheck-dad6324f`（`dad6324f`）单跑
  `python -m pytest tests/test_tooltip_guard.py -q` → **3 failed, 4 passed**：
  `test_every_passthrough_tooltip_is_registered` 点名 **7 处**未登记；
  `test_tooltip_baseline_only_shrinks` 点名
  `desktop/device_panel.py::重新读取设备占用登记::too_short`；
  `test_baseline_file_stays_in_sync_with_counter` → `assert 3 == 4`。
  与 K19 同因：当时真绿、后继提交打破、缺再检机制。本条当时保持待复核
  （2026-11-13 已在 `5e0bb563` 收口，见上）。
  注：主工作树里另一线未提交的 `device_panel` / `sat_track_panel` 改动会让未登记
  列表临时变长（含 `sat_track_panel.py:400 :: text`），本条以干净提交 `dad6324f`
  的读数为准，不把那部分算进 K20。该状态已于 2026-11-13 在 `5e0bb563` 收口。

**重开（2026-11-14 全量体检，基线 `0afd039e`）**：`5e0bb563` 收口后**再次失守**，
本次不抬基线，按「改文案 / 删透传 / 补自述」逐处判：

- **回归提交**：`c2bbcfeb`（11-14 05:27「非模态通知条：有 remedy 的错误不再只有模态框」）
  在 `desktop/notification_bar.py` 新增 2 处——`:126` `关闭通知`（4 字 <12）、
  `:281` `setToolTip(suggestion)`（与标签可见文字逐字相同）；
  `7db6cc09`（11-14 11:43「审计漏记」）在 `desktop/audit_alarm.py:155` 新增纯透传
  `alarm_tooltip(self._snapshot)` 且未登记。
- **体检读数**：`0afd039e` 上 3 failed——
  `test_tooltip_baseline_only_shrinks`（点名 `notification_bar.py::关闭通知::too_short`）、
  `test_baseline_file_stays_in_sync_with_counter`（`assert 3 == 4`）、
  `test_upgraded_tooltips_meet_the_rules`；当前 HEAD 上另加
  `test_every_passthrough_tooltip_is_registered` 点名 2 处
  （`audit_alarm.py:155 :: alarm_tooltip(self._snapshot)`、`notification_bar.py:281 :: suggestion`）。
- **处置**（`8f0c8c43`）：关闭按钮文案改成说明性长句
  「关闭这条通知；同一问题再次触发时会重新出现」，**不往基线塞第 4 条**；
  `suggestion_label` 的逐字透传直接删除（标签自己显示全文）；
  审计 tooltip 补「为什么漏记、在哪查：」前缀让 tooltip 自述用途，不新增登记。
- **基线只减**：`docs/tooltip-baseline.json` 仍 **3 条**、
  `docs/tooltip-dynamic-baseline.json` 仍 **45 条**，两表一条未增。
- **再检**：`python -m pytest tests/test_tooltip_guard.py tests/test_tooltip_dynamic_runtime.py
  tests/test_audit_alarm.py -q` → **25 passed（20.62s）**。绑定价改为 `8f0c8c43`。

**合并为一条而非四条**：同一文件、同一契约（`docs/discoverability.md` 三条规矩）、
同一批转绿动作（补登记 / 改文案 / 删数值），拆开只会把一个修复批次记成 4 笔账。

| nodeid | 失败消息首行 | 首次变红 |
|---|---|---|
| `test_dynamic_tooltips_are_honest` | `AssertionError: 动态 tooltip 有量纲却没写来源/置信标注：`（`desktop/device_panel.py:371` / `:501`） | `ff7e3288`（2026-11-12 22:36，设备枚举看门狗文案） |
| `test_every_passthrough_tooltip_is_registered` | `AssertionError: 以下透传 tooltip 没有进登记表（也就不可能有运行时兜底）：`（`desktop/control_panel.py:506` / `:1045` `_step_tooltip_text()`） | `b97b0cd1`（2026-11-11 23:34，步进 tooltip 随当前档位生成） |
| `test_tooltip_baseline_only_shrinks` | `AssertionError: 新增了不合规 tooltip（长度 <12 或与控件可见文字逐字相同）：`（`main_window.py::收起右栏浮层（Esc）::too_short`） | `c204e945`（2026-11-12 11:20，右栏浮层临时展开按钮） |
| `test_baseline_file_stays_in_sync_with_counter` | `AssertionError: assert 3 == 4`（基线 3 条 vs 当前 4 条） | `c204e945`（同上，出现第 4 条违规） |

- **复跑命令**：
  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen \
    python -m pytest tests/test_tooltip_guard.py -q -rf
  ```
- **当前 owner**：`desktop/device_panel.py`、`desktop/control_panel.py`、
  `desktop/main_window.py`、`docs/tooltip-baseline.json` 均无活跃 claim。按引入线：
  `ff7e3288` = 设备面板线、`b97b0cd1` = 控制面板线、`c204e945` = 右栏收窄线。
- **转绿条件**：4 条全部通过——动态 tooltip 补「未确认 / 配置意图 / 以设备为准」
  标注或删数值；透传 tooltip 进登记表；`收起右栏浮层（Esc）` 改写到 ≥12 字且不等于
  可见文字；基线只降不升（当前 3 条，不许把第 4 条塞进去）。验收：整文件
  `7 passed`；反证：恢复任一违规，对应节点必须红。

- **转绿记录**（2026-11-13，提交 `294beef4`，`git cat-file -t` 可验）：
  - 动态 tooltip：`desktop/device_panel.py` 两处枚举看门狗文案补「这是本程序设置
    的等待上限，不是设备读数」，`test_dynamic_tooltips_are_honest` 绿。
  - 透传登记：`desktop/control_panel.py:506` / `:1045` 的 `_step_tooltip_text()`
    逐处进 `docs/tooltip-dynamic-baseline.json`（passthrough，复用现有运行时
    兜底用例）；运行时用例补一次切档位触发，让 `:1045` 也被实际渲染校验。
  - 文案：`desktop/main_window.py:12091` 的「收起右栏浮层（Esc）」补全为完整
    说明，并钉进 `test_upgraded_tooltips_meet_the_rules`；基线仍为 3 条，
    未上调。
  - 守卫收紧：透传登记由「(file, expr) 集合去重」改为按调用点计数，与运行时
    逐处配对一致；同一表达式两处只登记一条不再能蒙绿。
  - 本段此前有一截重复粘贴的尾巴（含孤儿行），已在同一笔登记表提交中删除，
    此处为唯一版本。
- **反证（均实跑）**：
  - 删掉 `:1045` 一条登记 → `test_every_passthrough_tooltip_is_registered` 红，
    点名 `desktop/control_panel.py:1045 :: self._step_tooltip_text()`。
  - `main_window` tooltip 改回空字符串 → `test_upgraded_tooltips_meet_the_rules`
    红（文案未落地）。
  - 去掉 `desktop/device_panel.py:529` 的来源标注 → `test_dynamic_tooltips_are_honest`
    红，点名 `desktop/device_panel.py:528`。
- **验证**：`tests/test_tooltip_guard.py` 7 passed；
  `tests/test_tooltip_dynamic_runtime.py` 除 `settings_panel` 外 16 passed /
  1 deselected。`test_settings_panel_passthrough_tooltips_self_describe` 在 HEAD
  独立 worktree 复跑即红（`settings_panel` 懒构建，构造期不生成 UI），属存量
  问题，不在 K20 范围，未改该文件。**该条已于 2026-11-13 升级为正式 K21**，
  不再只写在正文里。

---

## K21 — 设置页透传 tooltip 运行时用例在懒构建下拿不到 UI（2026-11-13 收口，已转绿 `879b4793`）

> 标题里的 `879b4793` 是修复提交（补 `show()` 触发）；下方再检绑定里的
> `d3b91c19` 是把它连同 K19 一起复跑跑绿的那一笔。两者分开写，是因为 R6 要求
> 标题 hash 碰到本条描述的文件，而 R8 要求绑定的是最近一次复跑。

> 本条原为 K20 段末一句「属存量问题」，没有 K 编号：机检抓不到、下一班翻 K 表
> 也看不到。2026-11-13 按正式条目补编号，结论（存量、非 K20 引入）不变。

- **再检绑定**：验证提交 `94462cf4`；文件集合 `tests/test_tooltip_dynamic_runtime.py`、`desktop/settings_panel.py`
- **再检（2026-12-16，Windows 主工作树，R8：`94462cf4` 动了本条绑定的
  `tests/test_tooltip_dynamic_runtime.py`）**：该笔只在同一文件里新增状态面板
  用例，`desktop/settings_panel.py` 未动。在干净树（HEAD `94462cf4`）复跑单节点：
  `python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
  → `1 passed in 23.26s`。绑定更新为 `94462cf4`。
- **再检（2026-12-15，Windows 主工作树，R8 清账）**：`befc9169` 之后 `desktop/settings_panel.py`
  被 `73a8cbdc` 的合并碰过，按再检义务复跑单节点：
  `python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
  → `1 passed in 1.79s`。绑定更新为 `85926a51`。
- **再检（2026-12-15，Windows 主工作树，R8 二次复核）**：`85926a51` 之后
  `desktop/settings_panel.py` 又被 `9256afa3`（K06 批次 CU）碰过，复跑单节点：
  `python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
  → `1 passed in 1.73s`。
- **再检（2026-12-06，Linux 沙箱）**：`python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
  → `1 passed in 1.61s`；同文件与 tooltip 守卫、卫星 TLE/定时器组合计 `29 passed`。
  本条两个绑定文件无未提交修改，再检基线 `befc9169`；K20 新增的主窗生命周期修复单独披露，
  不混入本条绑定。
- **再检（2026-11-18，主工作树，R8 清账）**：`f549f78a` 之后 `desktop/settings_panel.py` 有 3 笔后继改动，
  按再检义务重跑：
  `MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
  → `1 passed in 1.50s`；同文件另一组 `tests/test_tooltip_guard.py` + 本文件 → `26 passed`。绑定更新为 `87141024`。
- **再检（2026-11-13，R8 第二轮清账）**：`d3b91c19` 之后 `desktop/settings_panel.py` 被
  `ec2e20f5`（删与相邻注释逐字重复的 tooltip、同步缩 baseline）碰过，按 R8 重跑换绑定。
  在干净 worktree `D:\mbdsdr\.wt-k17rebind`（`f549f78a`）实跑：
  - `python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
    → `1 passed in 2.99s`；
  - `tests/test_tooltip_guard.py` + `tests/test_tooltip_dynamic_runtime.py` 两套 → `17 passed`。
  **登记条数已变**：baseline 里 `settings_panel` 只剩 1 条（`purpose`，现落在
  `desktop/settings_panel.py:1072` 的 `section.header.setToolTip(purpose)`），原 `:1424`/`:1432`
  两条随去重删除；下文「登记的 3 条」只在 `d3b91c19` 时点成立，不是当前事实。
- **判定（2026-11-13，不是产品缺陷）**：设置页在 `showEvent → _ensure_ui_built()`
  时才建控件；用户打开设置页后 tooltip 正常渲染——补 `show()` 触发后，当时登记的 3 条
  `:1072` / `:1424` / `:1432` 全部拿到非空文本并通过自描述校验（现仅剩 `:1072` 一条，
  见上方第二轮再检）。用户不会「看不到 tooltip」，因此按转绿条件第 1 条**修测试，不改产品**。
- **收口与反证**：
  - `_record` 的 triggers 增加 `p.show()` + `processEvents()`；实跑
    `python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q`
    → **1 passed in 2.42s**；干净 worktree `D:\mbdsdr\_wt\kcheck-k19`（`d3b91c19`）
    连同 tooltip 两组共 **65 passed**。
  - 反证：去掉 `show()` 触发（恢复只构造）→ 该 nodeid 重新报 3 处
    `settings_panel.py:1072/1424/1432` 没有渲染出 tooltip，即旧写法红的原因；
    说明触发是必要而非空转。

- **nodeid**：`tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe`
- **复跑命令**：
  ```bash
  MBDSDR_OFFLINE=1 QT_QPA_PLATFORM=offscreen \
    python -m pytest tests/test_tooltip_dynamic_runtime.py::test_settings_panel_passthrough_tooltips_self_describe -q -rf
  ```
- **失败消息首行**（2026-11-13 在干净 worktree `D:\mbdsdr\_wt\kcheck-dad6324f`
  （`dad6324f`）实跑）：
  `AssertionError: 以下透传条目在构造/触发后没有渲染出 tooltip（运行时兜底失效，请补触发步骤或从登记表移除）：`
  实测缺 3 处：`desktop/settings_panel.py:1072`、`:1424`、`:1432`；
  pytest 汇总 `1 failed in 2.22s`。
- **首次记录**：2026-11-13（先在工作树 HEAD `66a43516` 复现，随后在干净提交
  `dad6324f` 的独立 worktree 复跑，结论一致；持 Qt 锁单跑）。
- **首次变红**：未逐提交 bisect；按 K15 的懒构建改动推定早于 K20 的 `294beef4`，
  属存量。定位方式：读 `tests/test_tooltip_dynamic_runtime.py` 的 `_record`
  （只构造面板、不 `show()`）与 K15 记录。
- **分类**：存量（不是本轮引入）。
- **根因**：`_record(SettingsPanel)` 只构造面板就比对 tooltip，而设置页是懒构建：
  不 `show()`/不切分组时 UI 树尚未生成，`setToolTip` 调用为 0。K15 收口时只让
  设置页自身用例先触发构建，这条跨页运行时用例没同步触发。
- **转绿条件**（任一条即可）：
  - 运行时用例对 `SettingsPanel` 先 `show()` + `processEvents()`（或切到对应分组）
    再比对；
  - 或设置页构造期就生成这 3 个控件的 tooltip（需评估懒构建的启动收益，不默认选）。
  验收：该 nodeid `1 passed`；反证：去掉 `_record` 里的构建触发，必须重新变红。
- **当前 owner**：`tests/test_tooltip_dynamic_runtime.py` 与
  `desktop/settings_panel.py` 均无活跃 claim；按引入线归设置页线（K15）。
- **再检**：已按上面的绑定登记；`settings_panel.py` 或该运行时用例任一变动，R8 都会
  把本条退回待复核（判据只用 git 历史）。

---

## K22 — `check_destructive_ops` 有 27 笔 reflog 破坏性操作未审计（2026-11-13 实测，存量·未修）

- **首次记录**：2026-11-13（工作树 HEAD `90452159`，`python scripts/check_destructive_ops.py`）。
- **分类**：存量。27 笔 reset 发生在 2026-11-05～11-11 的多条 worktree 线
  （`backend-opt`、`wt-p017`、`readme-opt` 与 main），不是本线引入。
- **症状**：reflog 里 27 笔 `reset: moving to ...` / `forced-update` 候选，在
  `.locks/destructive_ops.log` 里 `allowed=true` 的放行记录 **0 笔**，脚本退出 1。
- **根因**：这些操作发生时没有留下审计记录。reflog 不记录 reset 模式，
  soft/mixed/hard/no-op 一律算候选，所以「确实只是 no-op」也无法从 reflog 自证；
  只能逐笔由操作人补审计，不能靠改判据或清空 log 变绿。
- **转绿条件**：27 笔逐笔复核，分别补一条 `destructive_ops.log` 审计记录
  （操作人 / 目的 / 可回滚点 / 结论），或由操作 owner 明确裁定「无需放行」并把
  裁定理由写进同一日志。禁止删日志、放宽 `allowed` 判据、或把候选数写死。
  验收：脚本退出 0，且 `未审计 0 笔`。
- **复跑命令 + 实际输出**：
  ```bash
  python scripts/check_destructive_ops.py
  # reflog 破坏性候选 27 笔；有放行记录 0 笔；未审计 27 笔
  ```
- **owner / 复核**：各笔操作执行人（main 与三条 worktree 线）；复核期限 2026-12。

---

## K23 — `audit_evidence` 2703 条数字断言无证据：分层、收敛机制与残量（2026-11-13 实测并落地，终值 905）

- **首次记录**：2026-11-13（工作树 HEAD `90452159`，`python scripts/audit_evidence.py`）。
- **分类**：存量。扫描 643 个文件 / 3470 条数字断言
  （`有证据 636 / 无证据 2701 / 已显式标未验证 131`）。
  复算（HEAD `116b4b11`）为 2703，漂移 +2 来自他线新增断言；分层以 2701 为基线。
- **分层 A：缺什么**
  | 层 | 条数 | 说明 |
  |---|---|---|
  | 三无 | 2320 | 无 commit、无原始件、无可复跑命令、无未验证标记 |
  | 仅 commit | 381 | 只有 E3 时点线索（单笔最高 33 条，`29ce257c`） |
- **分层 B：文档类型**：`docs/other` 1029、`docs/learn` 815、`docs/research` 459、
  `docs/audit_r2` 261、`docs/pending-patches` 71、`experiments/` 66。
- **分层 C：形态与块**：表格行 1611 / 正文 1090；991 个连续块，
  块内 ≥10 行覆盖 766 条、≥5 行覆盖 1217 条、≥3 行覆盖 1789 条。
- **分层 D：是否同一模板复制**：归一化后最高重复 23 / 19 / 19 / 16 / 15 / 13 条，
  集中在 `docs/research/2026-11-11-roadmap.md`、`docs/performance-baseline.md`、
  `docs/learn/phase7/paper/CHANGES.md` 的成段模板（同结论表/变更记录复制 N 份）。
- **大头文件（前 8）**：`performance-baseline.md` 242、
  `research/2026-11-11-roadmap.md` 200、`parameter-unification.md` 132、
  `limitations-register.md` 100、`hw-acceptance.md` 79、
  `learn/decoder-capability-matrix.md` 66、`experiments/nanovna_rh770/README.md` 56、
  `hardcoded-parameters.md` 55。
- **收敛机制**（1 条落成脚本闸门 + 测试，其余为一次性规则）：
  1. **R1 文件级 E4 横幅（已实现）**：`scripts/audit_evidence.py` 新增
     `FILE_BANNER_RE`，只认文件前 80 行的显式写法（「本文件…未验证」
     「证据状态：E4」），命中后整份文件的无证据行记「已显式标未验证」；
     **不按目录名猜**。反证见 `tests/test_audit_evidence.py`
     （有横幅→整份标记；无横幅→照旧无证据；本行自带工件→仍算有证据）。
     对历史快照类 187 个文件各加一行横幅（12 批、每批 ≤20 文件、逐文件 claim；
     实写 183 个文件，现存 182）。实测 2703 → 1349（−1354），比估算 −1291 多降
     63 条：+241 块级标记带出、−162 沿旧口径已计、−16 为两条 pending-patch 的
     横幅被并行进程回写覆盖（自本笔起由 `scripts/check_banner_coverage.py` 机检）。
  2. **R2/R5 块级标记（用现有窗口分类，不改代码）**：表格块的证据窗口是
     「表标题 + 表头 + 本行」，所以表头写一行「未验证（E4）」即可覆盖整表；
     正文窗口是同一段 ±2 行，段首标记只覆盖到第 3 行，长段落要按段切分。
     按真实窗口模拟：块内 ≥5 行覆盖 356 条，再对 ≥3 行覆盖 153 条
     （一次性脚本按块插入，不逐条贴）。**实测落地 26 处标记 / 18 个文件 / 3 笔
     提交 + 1 笔修正**（表格标记后补空行，恢复表头跳过语义）：1349 → 905
     （−444：②−226、①−197、④−21）。
  3. **R0/R3/R4 按分诊桶一次性处理**：桶①「定义/规格/判据无需证据」164 条不计红
     （判据单一事实源：`docs/evidence-standard.md` §6.1，扫描器直接读该清单）；
     桶③「有工件缺路径」70 条补 `path:line`；桶⑤「删除/改写」6 条。
  - **实测终值 905 条**（2703 → 905，−1798 / −66.5%）：
    桶①164 / ②640 / ③70 / ④25 / ⑤6；有证据 630、已显式标未验证 1935、
    file_banners 182。自本条起口径一律用实测，不再保留「约 308」的估算。
    收工后他线并行的新断言使复算升到 **908**（②+3），这 3 条由新增方补证，
    **不回填**本条 −1798 的收口数。
- **残量（905 条，必须逐条补证）**：桶②640 条是主体（`performance-baseline.md`、
  `research/2026-11-11-roadmap.md`、`parameter-unification.md`、
  `limitations-register.md`、`hw-acceptance.md` 等，完整清单见
  `output/audit_final.json` 的 `buckets`/`rows`）；其余为桶③70 / 桶④25 / 桶⑤6。
  桶②这 640 条不再享有块/文件级批量豁免，一条一证。
- **转绿条件**：`无证据` 只降不升（收工快照 905；复算 908 = 905 + 他线新增 3）；
  按文件逐项清零；退出 0。
  禁止把脚本排除出守卫清单、禁止把阈值写死成当前值。
- **复跑命令**：
  ```bash
  python scripts/audit_evidence.py --json --classify > output/audit_evidence_classified.json
  # counts: 有证据 630 / 无证据 905（基线 2703）/ 已显式标未验证 1935
  # buckets: ①164 / ②640 / ③70 / ④25 / ⑤6
  # file_banners: 182
  ```
- **owner / 复核**：证据标准 owner；复核期限 2026-12。

---

## K24 — `release_manifest` 发布清单 5 项 FAIL：逐项定性与处置（2026-11-13，3 类已修 `aaf98c44`/`686f8313`/`cb5602f4`·登记表已落库）

- **再检绑定**：验证提交 `85926a51`；文件集合 `scripts/release_manifest.py`、`desktop/settings.py`、`pyproject.toml`、`desktop/requirements.txt`、`desktop/MBDSDR.spec`
- **再检（2026-12-15，Windows 主工作树，真实产物 `D:\mbdsdr\.tmp\pyi-dist19`，R8 清账）**：
  本次不再是「无 Windows 发布目录」的环境阻塞——本机就有该产物，故按原命令重跑三条：
  - `python scripts/release_manifest.py --dist D:\mbdsdr\.tmp\pyi-dist19 --only version`
    → `FAIL=0 WARN=0 PASS=16 BY-DESIGN=1 SKIP=0 -> PASS`；
  - `python scripts/release_manifest.py --dist D:\mbdsdr\.tmp\pyi-dist19 --only deps`
    → `FAIL=0 WARN=0 PASS=42 BY-DESIGN=0 SKIP=1 -> PASS`，
    SKIP 项是 `tomli`（`tomli>=2.0; python_version < "3.11"`，产物是 3.14，环境标记为假，
    按设计不进产物、不计缺）。**如实标注差异**：2026-11-19 记的是 `PASS=43 / SKIP=1`，
    本次 `42 / 1`，差在 tomli 这条的归类；`FAIL=0` 不变，且该差值与 `pyproject.toml`
    在 `ae392d09` 之后的改动同时存在，**重建产物后需再核这条归类**，不在本笔放宽判据；
  - `python scripts/release_manifest.py --dist D:\mbdsdr\.tmp\pyi-dist19 --only secrets`
    → `FAIL=0 WARN=0 PASS=1 -> PASS`。
  绑定更新为 `85926a51`。
- **本轮边界（2026-12-06，Linux 沙箱）**：当前环境没有 Windows 发布目录
  `D:\mbdsdr\.tmp\pyi-dist19`，也没有对应的 Windows PyInstaller 产物；因此不能复跑
  下列 `version/deps/secrets` 产物检查，**不换绑、不声称本轮 PASS**。需在原 Windows
  产物或重新构建的同版发布目录上执行三条命令并保留实际输出后，才能更新 R8 绑定。
  `scripts/release_manifest.py` 与 `pyproject.toml` 的源码现状不能替代产物内依赖、
  版本与密钥扫描。
- **再检（2026-11-19，主工作树，R8 清账）**：`87141024` 之后 `6b21ddfd` 改了 `pyproject.toml`，
  按再检义务在产物 `D:\mbdsdr\.tmp\pyi-dist19` 上重跑三条：
  - `python scripts/release_manifest.py --only version` → `FAIL=0 WARN=0 PASS=16 BY-DESIGN=1 SKIP=0 -> PASS`；
  - `python scripts/release_manifest.py --only deps` → `FAIL=0 WARN=0 PASS=43 BY-DESIGN=0 SKIP=1 -> PASS`；
  - `python scripts/release_manifest.py --only secrets` → `FAIL=0 WARN=0 PASS=1 -> PASS`。
  绑定更新为 `ae392d09`。
- **再检（2026-11-18，主工作树，R8 清账）**：`20d71e92` 之后 `desktop/settings.py` 被 `47640254`、
  `pyproject.toml` 被 `bcca2200` 碰过，按再检义务在产物 `D:\mbdsdr\.tmp\pyi-dist19` 上重跑三条：
  - `python scripts/release_manifest.py --only version` → `FAIL=0 WARN=0 PASS=16 BY-DESIGN=1 SKIP=0 -> PASS`；
  - `python scripts/release_manifest.py --only deps` → `FAIL=0 WARN=0 PASS=43 BY-DESIGN=0 SKIP=1 -> PASS`；
  - `python scripts/release_manifest.py --only secrets` → `FAIL=0 WARN=0 PASS=1 -> PASS`（4 处登记误报）。
  期间 `--only version` 曾红 1 条（`tests/test_readme_contract.py:77` 写死当时的版本号字面量），
  已把该反证改为从 README 首行动态取版本再篡改（`9 passed`），版本号升级后不再复发。
  绑定更新为 `87141024`。
- **首次记录**：2026-11-13（工作树 HEAD `90452159`，`python scripts/release_manifest.py`，
  自动取到 `.tmp/pyi-dist16`）。
- **复跑口径**：产物 `pyi-dist16` 由 HEAD `6b19aa89` 构建，**比当前 HEAD 旧**；
  版本/依赖/凭据三类都按「产物 + 工作树」双口径判定。

| # | FAIL 原文 | 定性 | 处置 |
|---|---|---|---|
| 1 | `pyproject.toml` 写死版本字面量：第 70/75 行 | **误报**：两处都是 sdist 残留目录名 `mbdsdr_ai-<canonical>`，不是版本声明 | **按误报销账**：第 75 行现为 `"mbdsdr_ai-[0-9]*"`（排除任意版本残留目录），注释同步；改动 `686f8313` |
| 2 | 全仓手写 canonical 字面量（先 4 处、后 6 处） | **5 处误报 + 1 处文案**：`pyproject`/`.gitignore`/`COORDINATION` 4 处同为 `<name>-<x.y.z>` 目录名；`desktop/settings.py` 第 143 行是「0.2 系列及更早」的历史文案；另 2 处是**本 K24 段落自己**引用 canonical | 已修：扫描器只跳过「紧跟在 `name-` 后的版本」（文件名片段），独立字面量照旧拦（`aaf98c44` — `scripts/release_manifest.py:133` — `ARTIFACT_VERSION_PREFIX_RE`，基准 `aaf98c44`）；文案改「0.2 系列及更早」（`cb5602f4`，`desktop/settings.py:143`）；本段改写消除自触发 2 处；复跑 `--only version` → PASS 16 / FAIL 0 |
| 3 | `tomli` ← 声明了但产物没有 | **口径缺陷，不是产品缺陷**：`tomli` 只在 `requirements.txt` 以 `python_version < "3.11"` 声明，产物解释器是 3.14；产品代码零导入，仅 3.10 测试用 | 已修：依赖检查按**产物解释器版本**评估环境标记（`aaf98c44` — `scripts/release_manifest.py:504` — `_marker_applies`，基准 `aaf98c44`），标记为假记 SKIP；取不到产物版本时仍按声明面校验（宁可报缺，不静默放过）；复跑 `--only deps` → tomli SKIP（环境标记为假） |
| 4 | 差集①「声明了但产物没有」：tomli | 与 #3 同一根因的第二条计数 | 同 #3 |
| 5 | 产物凭据形状 4 个第三方二进制 | **误报**，逐条核定：3 个 Qt TLS 模块命中的是 PEM **头标记字符串**（`-----BEGIN … PRIVATE KEY-----`，无密钥正文）；scipy `.pyd` 的 `ghs_` 是 40 字符 base62 串嵌在更长标识符中（GitHub PAT 不会嵌在标识符内部） | 已修：新增产物二进制登记（`aaf98c44` — `scripts/release_manifest.py:1077` — `ARTIFACT_SECRET_ALLOWLIST`，基准 `aaf98c44`），**路径 + sha256 + 规则名 + review_by** 四元组；sha 变、规则变、过期任一发生即重新 FAIL；复跑 `--only secrets` → PASS（4 处登记误报命中） |

- **当前结果（2026-11-13，产物 `pyi-dist19` / 构建 HEAD `c9bb1572`）**：
  `--only version` **PASS（16 项，0 FAIL）**；`--only secrets` **PASS**
  （4 处登记误报，复核期限 2027-03-31）；`--only deps` **PASS（0 FAIL）**——
  差集②「产物里有但没声明」22 个**全部已归因**（Requires-Dist 传递 8 /
  pyproject optional 14 / import 链 0），差集①空。
  处置：`pandas`/`openpyxl`/`lxml`/`xlsxwriter` 属纯过度收集（产品零 import，
  且实测 `import matplotlib.pyplot` 不加载 pandas），已在 `desktop/MBDSDR.spec`
  的 `excludes` 移除；`matplotlib`/`psutil`/`zstandard` 与 `brotli`/`cryptography`
  是运行期按需导入且有 guard/降级，按 optional 声明（`viz`/`net` 组注释写明
  guard 行号；新增 `http = ["brotli", "cryptography"]`）；`setuptools` 是
  pyrtlsdr 导入期 `pkg_resources` 的硬需求（`rtlsdr/__init__.py:19`），补进
  `desktop/requirements.txt` 作为运行期必需依赖。
- **同批产物口径（`pyi-dist19`）**：`check_dist_head_parity --dist <dist>\MBDSDR`
  → **0 缺失 / 0 哈希不一致 / 0 禁止路径**；`release_check --steps smoke --skip-build`
  → 窗口起、`[smoke]` 13/13；`MBDSDR.exe --resource-probe` → 版本 / locale /
  `data/dso_catalog.json`(117 条) / `data/moon_albedo_*.npz` / `assets/icon.ico`
  五项全 OK。
- **缺什么才能全绿**：无——五类已全 PASS（安装器为 BY-DESIGN；2026-11-13 复核，绑定本节「再检绑定」`20d71e92`）。
- **转绿条件**：上列三条复跑命令在同一构建产物上 0 FAIL，且「再检绑定」的文件集合自 `20d71e92` 之后未被改动；任一文件再被改动则本条按再检义务自动退回「待复核」。
- **复跑命令**：
  ```bash
  python scripts/release_manifest.py --only version
  python scripts/release_manifest.py --only deps
  python scripts/release_manifest.py --only secrets
  ```
- **owner / 复核**：发版人（版本与打包）＋ 安全 owner（二进制登记）；复核期限 2026-12。

## K25 — 录音落盘 R5 只有历史手测，断言闸门按「已知红」登记（2026-11-13）

> 编号说明：本条最初误编为 K20，与「tooltip 守卫 4 条」重号（K20 已被 `5e0bb563`
> 绑定）。2026-11-13 改为当前最大号 K24 之后的下一个空号 K25。同日消歧了 K05：
> 正式条仍是 `## K05 — …`，原先同号的「收口后的销账记录」小节改为不带 K 号的
> 标题，本文件每个 K 编号只剩一个小节标题。

**现象**：`docs/real_hw_acceptance_20261103.md:31` 的 R5「录音落盘 PASS」是真机手测
结论（E3），该行自己写着「历史，E3 不可复跑」「产物未入库，不可复核」——没有提交号、
没有可复核路径，断言闸门的「四元组」永远补不出来。

**为什么不建白名单**：`docs/claim-waivers.md` 只减不增，新增豁免等于把闸门重新变回
摆设。所以这条按**已知红**登记，而不是按「暂不补证」豁免。

**转绿条件（唯一）**：重做一次真机验收（E3），产出可复核物证——录制文件 + 采样率
sidecar + 采样率变更跟随的记录，然后在该行补
`<hash> — <path>:<line> — <改动后字面量>` 四元组。缺任一项都保持红。

**原机器出口（2026-11-26 已销账）**：`tests/test_claims_guard.py::_registered_red_fps`
曾只认 K25 小节内的 `claims-gate-exempt` 标记。该出口 fail closed，四条都查：
① K 编号非空且本文件有该小节；② 该 K 的小节标题**有且只有一个**（重号无法
消歧 → 红）；③ 标记必须落在该小节正文内（挂到别的小节下 → 红）；④ 该小节
正文必须提到被登记的文档路径（只借号 → 红）。这条出口只放行**已登记**的那一条
断言，不放行任何新断言；当前标记已按下方销账记录删除。

**2026-11-26 销账**：新增 known-red 失效棘轮后复跑，指纹 `37c1a8926f3a`
已不在当前未证实断言集合中；对应 `claims-gate-exempt` 标记已删除。本节仅保留
历史事故记录，不再放行任何断言。

<!-- K25 原 claims-gate-exempt: docs/real_hw_acceptance_20261103.md#37c1a8926f3a（已销账） -->



---

## K26 — §6.1 表格两行在途快照被 claims 闸门判未证实（2026-11-14，存量）

**现象**：`docs/COORDINATION.md` §6.1 表格的两行在途快照（现 2318 / 2534 行）
被当作技术断言扫描，判「未证实（文档过期）」：行内的线名标识不是提交号，
`git cat-file -e` 查不到，四元组无法就地补齐。

**分类**：存量。在干净基线 `38d1ebd4` 上单跑
`tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims`，同样
3 条红（2318 / 2533）复现，与三条成果分支的整合无关。

**为什么不直接改行**：§6.1.8 规定登记表格行只许追加、不许改写，pre-commit ⑤
「只增检查」会把行内补证据段判成改写并拒绝提交。两条规矩冲突时保留历史行，
改走本表登记出口，不绕钩子、不加白名单、不放宽判据。

**真实证据（已核对，未写回表格）**：两处改动都能定位到真实提交与唯一字面量，
`git show --name-only` 与 `git log -S` 均命中同一提交：
- `mbdsdr_ai/acquisition.py` — 提交 `bddd9265`，`:678` 引入 `_resolve_propagation`
- `docs/audit_r2/25_orbit.md` — 提交 `38d1ebd4`，`:120` 引入 `8be5af66 后复核`

**转绿条件（唯一）**：由人工裁定改写 §6.1 历史行并在事故记录写明，或按 §6.1.8
追加一条新的证据登记行后由 claims 守卫改判；在此之前保持登记，不放行新断言。

**复跑命令**：`python -m pytest tests/test_claims_guard.py -q`

<!-- claims-gate-exempt: K26 docs/COORDINATION.md#92c3474fea24 -->
<!-- claims-gate-exempt: K26 docs/COORDINATION.md#e11553c8edbb -->

---

## K27 — 历史协作正文与 PRD 的存量断言缺四元组（2026-11-26，存量）

**现象**：`tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims`
在 `docs/COORDINATION.md` 与 `docs/PRD-现状对照.md` 报出十条「未证实（无 hash）」。
该测试扫描整个工作树，不以名称为准判定增量；登记时十条字面量均存在于 HEAD
`e6cb0f31ceb066a0f1346017de9c9139469dc496`。

**分类**：存量。`docs/COORDINATION.md` 当前只追加 §6.1 登记行，正文历史行按
§6.1.8 不得改写。PRD 的 P0-10 行已在后续补证或改写，原指纹
`127663634178` 于 2026-12-05 复核为 stale，对应标记已删除；本节只保留
其余九条仍有效的协作正文标记，不新增放行范围。

**为什么不改历史正文**：协作正文有单写者与追加约束，PRD 行属于既有现状结论；
在没有新证据前改写文字只会制造未经复核的新断言。此处按 K26 的机器出口登记
精确指纹，不放行后续新增或改写。

**复跑命令**：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 python -m pytest \
  tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims -q
```

**转绿条件（唯一）**：文档 owner 为每条结论补齐可复核四元组，或在取得新证据后
按正文约束改写并删除对应 K27 标记。任一标记失效时由
`test_registered_red_entries_are_not_stale` 判红；本登记不覆盖新断言。

<!-- claims-gate-exempt: K27 docs/COORDINATION.md#9cfa87155f6c -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#5a7f0b419127 -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#373bb1a62a77 -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#249bd7bb13ae -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#a5d4cda57be6 -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#e3e9f64952b6 -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#a12c55f06485 -->
<!-- claims-gate-exempt: K27 docs/COORDINATION.md#e1333f627f5a -->

---

## K28 — §276 spec 推进叙述的「依据」行缺四元组（2026-12-08 复核，存量）

**现象**：`tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims`
在 `docs/COORDINATION.md` 第 14052 行报「未证实（无 hash）」；该行是
§276 推进 spec 段落的动机说明，引用了「根据现状不断推进 spec」这一要求。

该行由提交 `d637736f`（2026-11-23，§276 推进 spec）新增，属于协作正文的
动机说明，不是可复核的代码结论；它没有 `hash — path:line — 字面量` 四元组。

**分类**：存量，非本轮改动引入。`docs/COORDINATION.md` 正文按 §6.1.8 不便
重写历史叙述；此处按 K26/K27 的机器出口登记精确指纹，不放行后续新增断言。

**为什么不改写正文**：该段是 2026-11-23 的单写者历史叙述，改写文字会制造
未经复核的新断言，也会破坏协作日志的可追溯性。四元组补证更适合新的代码类
结论，而不是历史动机说明。

**复跑命令**：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 python -m pytest \
  tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims -q
```

**转绿条件（唯一）**：文档 owner 在取得新证据后按正文约束改写并删除对应
K28 标记。任一标记失效时由 `test_registered_red_entries_are_not_stale` 判红；
本登记不覆盖新断言。

<!-- claims-gate-exempt: K28 docs/COORDINATION.md#bac196bf4060 -->

## K29 — §6.1 两条台账行的注记命中完成态关键词（2026-12-12，存量·不改写）

**现象**：`tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims`
在 `docs/COORDINATION.md` §6.1 的两行登记上报「未证实（文档过期）」。两处都是
自然语言里的动作词，不是可复核的代码结论：

| 台账行 | 注记片段 | 为什么不可四元组化 |
|---|---|---|
| 3738 | 「远程天空跳过已落地平线的过境…」 | 这里的该词指卫星已落到地平线以下，是天文动作；同行 owner 后缀 `248c3a42` 又被闸门读成 commit hash，于是判「有 hash 但缺 path:line」 |
| 3821 | 「S5 折射行…改写该行并更正 §7 计数」 | 该动作词指向本笔对文档的改写，不是代码结论 |

**为什么不在行内补四元组**：§6.1 登记表按 §6.1.8 只允许增长，既有行不许改写
（`scripts/check_coordination_append_only.py` 机械比对）。改行会被判违约，代价
比补证更大；这两条本身也不需要「代码结论」级证据。

**分类**：存量，非本轮改动引入（3738 为同日更早一笔，3821 为本笔）。按
K26/K27/K28 同一出口登记精确指纹，只放行这两条，不放行后续新增断言。

**给后续的纪律**：协调台账的注记里不要写闸门的完成态关键词（闸门按词面判，
不按语义判）；要表达同一意思，写「按现树改写该行」。owner 名里的十六进制串
会被当 commit hash，同样会触发这条误判，所以注记里更不该再出现这些词。

**复跑命令**：

```bash
PYTHONUTF8=1 PYTHONIOENCODING=utf-8 python -m pytest \
  tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims -q
```

**转绿条件（唯一）**：这两行的注记被替换成不含完成态关键词的写法（需 §6.1
owner 按 §6.1.8 的释放标记流程操作）后，删除对应标记。

<!-- claims-gate-exempt: K29 docs/COORDINATION.md#fc358ac2fb52 -->
<!-- claims-gate-exempt: K29 docs/COORDINATION.md#ab1c7a999d3b -->

## K30 — §6.1 新增台账行注记命中完成态关键词（2026-12-13，本笔引入；不改写）

**现象**：`tests/test_claims_guard.py::test_no_new_or_modified_unverified_claims`
在 `docs/COORDINATION.md` §6.1 第 3927 行上报「未证实（文档过期）」：该行注记
含完成态关键词「已收口」，同行 owner 后缀 `248c3a42` 又被闸门读成 commit hash，
于是判「有 hash 但缺 path:line」。

**为什么不改写该行**：§6.1.8 规定表格行只追加、不许改写
（`scripts/check_coordination_append_only.py` 按多重集机械比对；改行等于删行）。
与 K26/K27/K28/K29 同一出口：按精确指纹登记，只放行这一条，不放行后续新增断言。

**根因与护栏**：注记是自然语言，闸门按词面判。已在
`scripts/append_coordination_row.py` 增加前置校验：`--note` 命中与
`verify_claims.CLAIM_RE` 同一组完成态关键词即拒绝（
`tests/test_append_coordination_row.py` 有反证），从源头避免再造这种行。

**转绿条件**：该行按 §6.1.8 的释放流程被替换成不含完成态关键词的注记后，
删除下面这行标记。

<!-- claims-gate-exempt: K30 docs/COORDINATION.md#39bfadc4676a -->

## K31 — `check_claim_coordination.py` 全量模式常红：19 条「文档有、台账无」（2026-12-15，存量）

**现象**：`python scripts\check_claim_coordination.py`（无参数 = 全量交叉校验）
退出码 3，末段报 `[文档有、台账无] 19 条`。三条来源互不相同：

1. **6 条指向 `.trae/specs/multi-device-interconnect/spec.md`**（文档线名=多机线/42）。
   该路径不在版本控制里，`file_claim` 永远不可能为它留下台账记录；
2. **9 条是多人共写文件**：`docs/known-red-register.md` 六行、
   `docs/code-guards.md` 一行、`tests/test_file_claim.py` 一行、
   `mobile/test/sky_layout_small_screen_test.dart` 一行。台账**有**这些路径的记录，
   只是 owner 是另外几个名字（身份归一与行交接之前登记的）；
3. **4 条台账零记录**：`tests/test_settings_explicit_defaults.py`、
   `tests/test_release_check_log_scan.py`、`tests/test_claim_gate.py`、
   `mbdsdr_ai/net_utils.py`。

**分类**：存量（不是本轮改动引入；本轮只是第一次把它当闸来跑）。

**根因**：§6.1 是只增表（`check_coordination_append_only.py` 按多重集比对），
释放 claim 不删行；身份归一之后旧行的线名与台账 owner 自然对不上；`.trae` 下的
行更是无法认领。全量模式把「历史行」与「登记了却没认领」判成同一类红，于是这
19 条按现有判据永远清不掉。

**影响面**：pre-commit ④ 用的是 `--staged` 分支（只查本笔要提交的文件），那条是绿的；
红只出现在无参数的全量模式，因此不阻断提交，但会让「跑一遍所有闸」的人看到一条
无账的常红。

**复跑命令**：

```bash
python scripts\check_claim_coordination.py; echo "rc=$?"
python scripts\check_claim_coordination.py --staged; echo "rc=$?"   # pre-commit 用的那条
```

**转绿条件（任一条成立即可）**：

1. 全量模式把「路径未被版本控制跟踪」与「台账有记录但 owner 不同（历史/归一前）」
   两类降为 INFO，只在「被跟踪且台账零记录」时判红，并为三类各配一条判据用例；
2. 或裁定全量模式只作人工审计视图、退出码恒 0，红项留在报告里；
3. 验收：改后全量模式退出码与裁定一致，且 `--staged` 行为不变
   （`python -m pytest tests\test_claims_guard.py -q` 仍 8 passed）。

**为什么本轮不动**：这条闸的语义归「claim/协调」那条线，`--staged` 是它正在用的
入口；替别人改红判据，比在账上写清它为什么红更糟。

## K32 — `check_destructive_ops.py` 常红：8 笔历史破坏性操作无放行记录（2026-12-15，存量）

**现象**：`python scripts\check_destructive_ops.py` 退出码 1：

```
reflog 破坏性候选 8 笔；有放行记录 0 笔；未审计 8 笔
```

8 笔全部发生在 **2026-11-11 22:04–23:36**，`kind=reset`，涉及 `main` 与
`worktrees/wt-p017/HEAD`（前者 old `546298a4` → new `adc6f819`，后者多次推进）。

**分类**：存量（不是本轮引入；本轮只是「只读闸巡检」第一次跑它）。

**根因**：`destructive_ops.log` 自 2026-11-06 起就有记录，但那 8 笔**没有对应的
`allowed=true` 行**——它们发生在另一个工作树（`worktrees/wt-p017`）里，且当时
那条路径没有经过带日志的包装。审计只认 `allowed=true` 的记录，而「已经发生过
的操作」无法事后补出可信的放行记录（补写等于自证清白，没有证据价值）。

**影响面**：不阻断提交（不在 pre-commit 里），但「跑一遍所有闸」会看到一条常红，
且看起来像当前仓库有未审计的破坏性操作。

**复跑命令**：

```bash
python scripts\check_destructive_ops.py; echo "rc=$?"
python scripts\check_destructive_ops.py --json   # 逐笔 old/new/时间
```

**转绿条件（任一条成立即可）**：

1. 工具把「审计日志首行时间之前的候选」或「明确标注的历史基线」单列为
   `PRE-AUDIT / 历史`（不计入退出码），并为该豁免配一条反证用例（证明真新增的
   未审计操作仍判红）；
2. 或由当时那条线的 owner 在账本里写一段带来源的历史说明，工具据此放行这 8 笔
   精确指纹（按 old/new 成对放行，不放行后续新增）；
3. 验收：改后退出码为 0，且人为制造一笔新的未审计 reset（在一次性 worktree 里）
   仍判红。

**为什么本轮不动**：这 8 笔不是本线做的，也不在当前工作树里；「事后放行」需要
当时那条线的证据，本线只能如实记账，不能代签。




