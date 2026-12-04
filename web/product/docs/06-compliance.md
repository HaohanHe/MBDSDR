# 06 · 许可证纪律与来源

## 1. 结论

**本工程（MIT）不引入任何 AGPL 代码。** `reference/stellarium-web-engine/` 是 AGPL-3.0，我们只做机制学习，全部实现独立重写。

| 对象 | 许可证 | 我们的用法 |
|---|---|---|
| Stellarium Web Engine（WebGL 天象引擎） | AGPL-3.0 | **只学机制**：地景固定地平系、FOV 缩放、grab-the-sky、加法大气、2s 呼吸指针；不复制源码、不复制贴图、不复制星表 |
| Stellarium Web（stellarium-web.org） | 同上 | 只参照**交互形态**：搜索胶囊、信息卡、底栏、方位字、地景剪影 |
| `.figma` 导出稿 | 用户提供 | 提炼设计 token（色板/字族/圆角/阴影），不嵌导出组件代码 |
| MBDSDR 仓库 | MIT | 数据契约、工具名、能力语义与金色测试口径沿用 |
| 本工程 | MIT | 全部自研 |

> 若将来直接嵌 AGPL 引擎做天球渲染，网络分发需按 AGPL 开源衍生部分；当前方案不触发该义务。当前方案不触发该义务。机制笔记已并入 [08-engine-mechanism-notes.md](08-engine-mechanism-notes.md)，只记数学/几何/算法，不含源码原文。

## 2. 学到的机制（思想层，可自由复用）

| 机制 | 我们的独立实现 |
|---|---|
| 地景 = 球面全景、无穷远、固定在 OBSERVED 地平系；随 `ro2v` 同矩阵运动 | Canvas 2D 世界坐标高度场 + 树，随相机平移/缩放，不随时间转 |
| 缩放 = 改 FOV，不推拉相机 | `cam.ts` 指数变化 → `scale` 缓动 |
| 拖拽 = grab-the-sky（按下点钉在光标下） | `screenToWorld` 反投影，拖拽全程反补 `cam.tx/ty` |
| zoom-to-cursor | 缩放前后反补视角，光标下天体不动 |
| 选中指针 2D 层逐帧重投影、2 秒呼吸 | `sin(t·π/1000)` 半径抖动 + 4 段十字准星 |
| 大气 = 解析散射 + 加法混合，星空后地景前 | 渐变辉光 + 雾带，`globalCompositeOperation = "lighter"` |
| 放大到贴图极限淡出（`alpha_fov`） | `cam.ts > 2.6` 地景渐隐 |
| 渲染顺序（大气 35 → 地景 40 → 标签 100 → 指针 199） | `drawSky()` 的分层顺序一致 |

## 3. 独有资源不复用

- HiPS 球面地景贴图、星表、Gaia/Hipparcos 数据：本工程用程序化星点与世界坐标高度场替代，**未拷贝任何贴图/星表**。
- 界面文案、图标、布局比例：按 `.figma` 设计语言自行实现。
- Wikipedia 外链只做超链接跳转，不抓取、不内嵌正文。

## 4. 数据出处与诚实口径

| 数据 | 来源 | 状态 |
|---|---|---|
| 卫星编号 / 频段 / 体制 | 公开卫星资料与仓库协议栈口径 | 演示值，非实时 |
| **恒星 RA/Dec / V 星等 / B-V** | **HYG v4.1**（真下载，25,792 颗，J2000） | **真实星表**，CC BY-SA 4.0 署名；见 [10-sky-catalog.md](10-sky-catalog.md) |
| 星座连线 / 中文星官 / DSO | 仓库 `constellations.py` / `dso.py` / `data/*_culture.json` | 常识级对照，端点全部可查 |
| 卫星天球轨迹 | `sat_tracker.py::_BUILTIN_TLES`（Celestrak 真实抓取，`BUILTIN_TLE_DATE`）+ sgp4 2.27 + 仓库逆岁差转 J2000 | **真实地心方向**；未做站址视差 / 严格 TEME→ITRF，不给升落·过境结论 |
| TLE（运行时） | 离线时 `getTle()` 返回 `null` | **诚实空态**；构建期轨迹用仓库内置快照，不是实时 TLE |
| `decoders.BUILTIN_TLE` 占位值 | 历史合成/凑整根数（`builtin_tle_meta.py`） | 保留仅供离线演示，**禁止**精确过境；与上两行不是同一份数据 |
| 站址 | 中性示例 `0.0, 0.0`，`trusted=false`（身份红线） | 未校准时拒绝给出可信锁定/过境结论 |
| 频谱 / 瀑布 | 无 IQ 输入时只画网格 | **诚实空态**，不合成谱线 |
| 银河图层 | 无数据 | **不提供**，不画装饰光带 |
| 极限星等（Bortle 基线 + FOV LOD） | 内核 `skyengine` 事实源镜像（`stars.py::naked_eye_limit_mag` + `star_catalog.py::detail_gain_mag/limit_magnitude`），跨语言金标准钉扎 1e-12 等 | **已对齐内核**；LOD 增益非望远镜口径增益；完整天空亮度→极限星等光度学模型（月相/实际标定天光）仍未做（内核 limitations L24；晨昏见下条）；入场暗适应淡入是 Web 呈现层 |
| 晨昏连续压暗（天顶亮度→惩罚） | 内核 `skyengine/twilight.py` 事实源镜像（`sky_brightness_mag_arcsec2` 分段线性表 + `twilight_limit_penalty_mag`=max(0,21.6−L)），与桌面 `rf_sky_view.py:4246` 同式 base−penalty，跨语言金标准钉扎 1e-12 等 + 镜像 `TestTwilightPenalty` 不变量 | **已对齐内核**；布尔白天门（−0.833°）保留，低于阈值连续压暗（不再一档到底）；量级近似文献曲线、未辐射标定（±1 等/天顶等效/无方位依赖/无月光），仅显示层，不参与指向/定轨/过境 |
| 状态栏数值 | 已移除历史金样数字 | 不硬编码能力数字、不暗示页面正在实时解码 |

## 5. 隐私

- 无账号、无云同步、无遥测上报、不发网络请求（Wikipedia 链接需用户主动点击）。
- localStorage 只存界面偏好（形态/语言/图层/能力开关/站址），可随时清空。
- 文档中心内容由构建脚本编译进 `70-docs-data.js`，离线可读。

## 6. 内容红线

交付物不写个人身份细节、申请/谈判叙事、未公开背景材料；只写工程、产品与可验证事实。


## 与原仓库红线对齐（0.3.0）

- `AGENTS.md §1`：禁止真实地理位置默认值、禁止硬编码能力数字；本工程默认中性示例站点。
- `AGENTS.md §2`：无硬件显式空态，绝不 mock 假数据；本工程删除了合成频谱与预填充瀑布。
- `AGENTS.md §3`：写工具须经宿主写开关 / 外部 `confirm_token` 确认，模型自报 `arm_manual` 无效；本工程前端只透传、不签发，并区分 `gated` 与失败。
- `LICENSING.md` / `NOTICE.md`：全仓 MIT，GPL 组件独立进程、不随包分发；
  Stellarium Web Engine（AGPL-3.0）只学机制，不引代码 / 贴图 / 星表。
- 07 历史设计稿里的真实地点默认坐标、GPL-3.0 声明、未落地 API 均**不作为事实源**。
