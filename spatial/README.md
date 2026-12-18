# MBDSDR Spatial（PICO 空间观测台）

MBDSDR 的 PICO Spatial（Android/Kotlin）入口。它不是另一个产品：四块内容与桌面、手机共用同一套语义，数据默认来自导出的 **spatial bundle**；bundle 路径离线，网关与 SDR 只在用户操作下联网，不伪造星空。M4 的只读网关客户端与主窗网关面板已就绪，可在用户操作下读取权威端 `/panorama`、`/passes`；M4.2 已接授权、rtl_tcp 连接、调谐与相对幅度谱。四窗未用增量数据替换 bundle。

**默认入口是 Progressive Stage 天球**（`Stage("immersive-sky")`，`ImmersiveActivity` 持
`pico.spatial.stage.id`，`stage.style=2` Progressive；SDK 契约 1=Mixed/2=Progressive/3=Full，默认与 openStage 一致以支持皇冠混合）：戴上头显即整个空间为真实星表星空，
不是先看到一个平面窗口。手部追踪就绪时，抬起手/食指的 AimPose 射线直接反解
方位/高度并匹配命名星；不支持或未授权时如实显示「手部追踪不可用」并退回 HUD 步进，
绝不假装手部已就绪。四窗降为**可选工作台**，由天球 HUD 的「工作台」按需打开。
HUD 另有「今夜导览」：按月亮 → 五大行星（固定亮序）→ ≤1.6 等命名星（星等、
高度）排列，门槛 5°/10°/20°；一键把瞄准对到当前站，并显示「导览 i/n：
目标（类型）高度」，再点「下一站」循环。它只导览地平线以上的亮目标，
不判断云量/遮挡。跟着导览时，每分钟按站址/时刻重算这一站的方位与高度
（目标会随地球自转移动），目标落到地平线下就停手并写明原因；手动步进、
开手随、对准过境或跟过境都会交还控制权，不再自动改瞄准。站址切换、
时间倍率改变、随机一夜或回到此刻都会清空旧导览，避免继续指向已经不对的方位。

```
星穹  —— 默认：全天天球 + 手部瞄准 → 命名星（真实星表、按站址/时刻现算）
工作台 —— 可选：头顶 / 听见 / 回看 / 此刻（原四窗，按需打开）
```

## 版本基线（实测可构建）

| 项 | 版本 |
| --- | --- |
| Spatial BOM | 6.2.8 |
| AGP / Kotlin | 8.8.2 / 2.0.0 |
| compileSdk / minSdk / targetSdk | 35 / 34 / 35 |
| abiFilters | arm64-v8a + x86_64 |
| Gradle | 8.10.2 |

依赖仓库包含 `https://artifact.bytedance.com/repository/Volcengine`（Spatial 制品）。

## 构建

```powershell
# 用 Android Studio 自带 JBR，不要用 PATH 上的 Oracle java
$env:JAVA_HOME = '<Android Studio>\jbr'
$env:GRADLE_USER_HOME = 'D:/mbdsdr/toolchain/gradle-home' # 本机缓存放 D:，避免 C: 盘增长
cd spatial
.\gradlew.bat testDebugUnitTest --no-daemon
.\gradlew.bat :app:assembleDebug --no-daemon
```

产物：`app/build/outputs/apk/debug/app-debug.apk`。`ANDROID_HOME` 需指向含 platform 35 的 SDK；不要为此工程设置 `http.proxy`。

release 出包（2026-12-10 首次跑通）：

```powershell
.\gradlew.bat :app:assembleRelease
```

产物 `app/build/outputs/apk/release/app-release.apk`（R8 + lintVital 通过；体积随
内置资产与依赖变化，以实际产物为准）。
`.glb` 资产在 APK 内原样存储（`androidResources.noCompress`）：Spatial SDK 的
`Entity.load(AssetFileDescriptor)` 走 mmap、要求已知长度，而 Android 对压缩资产
不能 `openFd`；代价约 1.2 MB，流式与 fd 两条加载路径都成立。
没有正式签名材料时 release 回退 **debug 签名**（与 mobile 端一致），
侧载/比赛演示可直接 `adb install`，正式分发需另配正式 keystore。
首次 `--offline` 构建会因 `lint-gradle` 未缓存失败，联网跑通一次后即可离线复现。

出包后**必须**跑一遍安装面校验（不需要 Gradle，只读产物，1 秒内）：

```powershell
python spatial/tools/check_release_apk.py            # 自动找 ANDROID_HOME 下的 aapt2
python spatial/tools/check_release_apk.py --apk <路径> --json
```

判据是「装得上、点了能开」这件事本身：包名 `com.mbdsdr.planetarium`、版本号与
`gradle/libs.versions.toml` 的 `spatialBom` 一致、minSdk 34 / targetSdk 35、
权限恰好 `INTERNET/HAND_TRACKING/SPATIAL_ANCHOR`、`arm64-v8a`、设备模型 `.glb`
全部未压缩且数量与源码一致、合并清单里存在 MAIN+LAUNCHER 启动别名，
**合并清单声明的 component 类都还在 dex 里**（R8 看不到二进制清单里的
类名；入口类被洗掉/改名时 `assembleRelease` 照样成功，装上去点开即崩），
以及**代码按名字打开的 asset 都在包内**（用 Kotlin 里的 `assets.open`/
`openFd` 字面量对账，而不是手写清单；`openFd` 的必须未压缩），内置星表
`sky_base.json` 能解析出非空的星/具名星/星座线，内置回放档案
`replay/bundle.json` 自洽（schema、时间轴、频谱帧、音频路径与 WAV 头都在）。
退出码 `0` 全通过 / `1` 有判据失败 / `2` 有判据没跑到（缺 aapt2、缺 APK），
**`2` 不是通过**。这些都不会让 `assembleRelease` 失败，却会让「装到头显」
这一步出问题，所以单独钉死；根仓 `release_check.py` 看不到这个独立 Gradle
工程，故本校验只登记在 spatial 发版流程里。

## 安装到头显（侧载）

```powershell
adb devices                                                   # 先确认能看到头显序列号
adb install -r app/build/outputs/apk/release/app-release.apk
adb shell am start -n com.mbdsdr.planetarium/com.mbdsdr.spatial.SkyDemoLauncher      # 可选：直接拉起
```

- 包用的是 **debug 签名**（见上），只用于侧载/比赛演示。
  `INSTALL_PARSE_FAILED_NO_CERTIFICATES` 说明拿到的是 `*-unsigned.apk` 或签名
  材料坏了：重新 `assembleRelease`，再跑上面的安装面校验。
- `INSTALL_FAILED_OLDER_SDK`：设备 runtime 低于 minSdk 34。本工程按 PICO OS 6
  （Android 14）起的；不要改 minSdk 绕过——Spatial 6.2.8 需要对应 runtime。
- 首次进入即是 360° 天球（中性示例站址 0,0 + 内置真实星表），不需要网关；
  工作台、网关配对、内置回看都在 HUD 里。
- **以上三步未在 PICO 真机上验证**（本机没有可用目标，见「诚实边界」）。
  安装面校验只能证明「包本身没问题」，不能证明「这台设备装上了」。

## 数据：spatial bundle

由仓库根目录的 Python 侧导出（**头显不跑 Python**）：

```powershell
python scripts/export_spatial_bundle.py <档案>.observation.json -o <输出目录> `
  --frames 48 --bins 128 --stars-limit 2000 `
  --audio-out <输出目录>\audio.wav --demod wfm
```

导出目录是**自包含观测包**：PICO 应选择包含 `bundle.json` 的整个目录，而不是只选 JSON 文件。`--audio-out` 仍会把 WAV 写到指定路径；若该路径已在导出目录内，包内直接引用相对路径，若在目录外则复制到 `<输出目录>/audio/<basename>`，原文件可保留。复制失败会写入 `blockers`，不发布成功音频条目，也不会留下半截目标 WAV。

产出 `bundle.json`，字段：

- `site / time`：站址与时刻及其来源（`gnss|manual|system|none`）
- `sky.stars[]`：`name/ra_deg/dec_deg/mag/hyg_id/alt_deg/az_deg/visible`（alt/az 为**几何值、不折射**，北 0 东 90）
- `hyg_id`：HYG v4.1 星编号（随仓星表必有；外部 `--stars-json` 没给时为 `null`），用于查自行侧车
- `sky.altaz_pm_applied` / `sky.altaz_pm_missing`：参与地平计算的星里，自行传播成功 / 未传播（无 `hyg_id`、查不到或侧车缺失）的条数；站址或时刻不可用时都为 0
- `ra_deg/dec_deg` 仍是 J2000；只有 `alt/az` 含自行传播，与桌面同源，几何、不含折射
- `spectrum`：`center_freq_hz/sample_rate_hz/total_samples/frames[{at_s, db[]}]`（真实能量，Hann+FFT+分箱）
- `audio[]`：`path/label("demod:<mode>")/utc`（从真实 IQ 解调，非合成；`path` 为包内 POSIX 相对路径）
- `timeline[]`：与观测档案逐条一致
- `evidence / blockers`

缺什么就写进 `blockers`，界面对应窗口显示原因，不用默认值填充。

## 演示脚本（约 3 分钟，头显优先）

1. **0:00** 启动应用：直接进入 Stage 天球（默认演示站 43.84, 126.55，非用户位置；真实星表），
   整个空间是星空，不是四窗。
2. **0:30** 抬起手/食指指向一颗星：HUD 显示「手部 · 星名 · 星座 · 星等/光年/光谱」；
   手部追踪不可用时如实显示原因，并可用 HUD 步进按钮。
3. **1:00** 点「工作台」按需打开四窗；点「选择观测包目录」加载包含 `bundle.json`
   的整个包目录：站址/时刻切换到包内口径，四窗显示频谱、事件与可播放录音。
4. **1:40** 抬头看星空：念出选中星的 `alt/az`；说明「这是按站址与时刻现算的，没联网」。
5. **2:10** 点「播放录音」：播放从真实观测 IQ 解调出的包内 WAV；若条目存在但文件
   缺失，按钮禁用并说明原因。有 3D 场景时回放走 PICO SpatialAudio，面板写明
   声源方向（过境卫星此刻 / 选中星）；没有场景或绑定失败会写明「已降级为 2D」。
6. **2:40** 收尾：说明边界——天球是 J2000 等距柱状贴图、无岁差/自行/折射；
   手部追踪/PICO 真机渲染尚未验收；网关与 SDR 需用户显式发起。

## 三维地形预览（Tripo → PICO Spatial）

主窗口「头顶」提供「查看地形 / 收起地形」入口，使用 `SpatialView(initial)` 通过
`Entity.loadSuspend("asset://models/terrain-ground.glb")` 加载本地 GLB，并按米制设置
位置与统一缩放；收起时通过 `DisposableEffect` 显式销毁根 Entity，加载完成前已收起时
晚到实体也会直接销毁，不加入场景。资产为 Tripo P2 生成的**示意地景**：中央大平地、周边缓坡、稀疏树；
不参与地平线、遮挡、天体位置或卫星轨迹计算。来源、任务 ID、SHA-256、面数与许可状态
见 `app/src/main/assets/models/terrain-ground.provenance.json`；对外分发前必须复核
Tripo 账号条款。当前完成资产结构/体积/哈希单测与编译接入，PICO 实机显示仍
`not_verified`。

## 硬件模型演示画廊

主窗口「头顶」提供「查看硬件模型 / 收起硬件模型」入口。画廊以紧凑的响应式
按钮行选择模型，用 `SpatialView` 加载 `app/src/main/assets/models/` 下的六件
本地程序化 GLB（无需联网或付费生成）：

| 模型 | 本地资产 |
| --- | --- |
| 天文望远镜 | `models/astronomical-telescope.glb` |
| 八木天线 | `models/yagi-antenna.glb` |
| 无线电台 | `models/radio-station.glb` |
| 手机 | `models/phone.glb` |
| 抛物面天线 | `models/parabolic-antenna.glb` |
| 射电望远镜 | `models/radio-telescope.glb` |

这些资产仅用于外观与空间交互演示，界面明确标注 **“示意模型，不参与天文/射频/测绘计算”**；
它们不是仪器校准、方向图、链路预算、定位或测绘数据源。选择为空或未知时不显示旧模型，
加载失败会显示原因；切换或收起预览会销毁旧实体，晚到的异步实体也不会加入场景。
PICO 运行时显示与交互在获得可用真机前仍为 `not_verified`。

## 多设备网关（只读客户端，M4 数据层）

`app/src/main/java/com/mbdsdr/spatial/net/DeviceGatewayClient.kt` 是头显侧的
只读网关客户端，与手机/桌面共用同一 HTTP 契约：

- `GET /health`（免 token）、`POST /pair`（配对码换 token）
- `GET /roster`、`GET /panorama`、`GET /passes`、`GET /status`、`GET /spectrum`、
  `GET /poses`、`GET /fuse`
- `POST /pose` 仅 `lens/eyepiece`；`handheld/headset` 在**本地即拒绝**，不发请求

`/passes` 由桌面权威端用本地 TLE 文件做离线 SGP4 预报（`--tle-file`），
返回 `mbdsdr.sat-passes/1`（AOS/中天/LOS、方位、峰值仰角、时长、日照）；
未启用时回 503，不拿假过境顶替。返回里还带 TLE 龄：每条过境有
`tle_epoch_utc`（来自该条 TLE 第 1 行），并汇总 `tle_epoch_oldest_utc` /
`tle_age_hours`（返回条目里**最旧**的一条——预报精度按最旧算）；解析不出
就是 `null`，不猜历元，龄为负表示历元在未来（时钟可疑）。工作台「今晚」
抬头据此写「TLE 距今 30 分钟 / 2.4 小时」，老网关没给字段才写「最新 TLE」
（指最新取到），刷新失败仍优先写「上次结果」。轨迹按天球角距自适应采样（整秒 SGP4 点，
点数随过境变化且有上限），除时刻/方位/仰角外，还带斜距与径向速度（远离为正）；
若能查到公开下行频点，再给该频点的
`doppler_hz`（`f_d=-v_r/c·f0`）。头显 HUD 只在轨迹时间范围内显示
「多普勒 ±x.x kHz（此刻）」。过境窗口内天球上另有一个亮青点代表这颗卫星：
按同一轨迹做球面插值移动，窗口外或低于地平线就不显示（**不夹在端点**，
避免「卫星停在地平线上不动」）；同一条轨迹里地平线以上的采样点还会连成
一串暗青小点，标出它升起/落下的整段弧。HUD 同时报「此刻在天球上：方位/高度
· 约 N 分钟后飞出」。天球 HUD 另有「换过境 i/n」：在本次 `/passes` 返回的、
仍可追的过境里按起飞时刻循环下一条（不足两条不显示）；换过境会先停掉
「跟过境」并清空导览，避免瞄准/多普勒还指向上一颗。一旦轨迹末点过去，
HUD 行首改为「过境已结束」并提示回工作台刷新；「对准此刻/跟过境」会拒绝
执行并写明原因，天球也不再保留静止的弧线——不拿夹在端点的位置假装还在飞。
SDR 面板另有「多普勒跟随」：接收中且轨迹覆盖
此刻时，每秒按 `f0 + f_d` 重调一次中心频率，状态行显示偏移与当前频率；过境
结束或手动停止会恢复到原始下行频点。**只重发 0x01 频率命令**，不重新申请
授权、不改采样率/增益/PPM；没有轨迹/下行频点或不在轨迹时间内时按钮不可用。

SDR 授权（M4.2 客户端）：面板「SDR 状态 / 申请 SDR / 释放 SDR」调用
`GET /sdr/lease`、`POST /sdr/lease/v2`、`POST /sdr/release/v2`。只有 `headset`
能申请（其它角色本地即拒）；显示「空闲 / 谁占用到何时 / 本机持有 + rtl_tcp
地址」。v2 新会话不接管已有租约，续租与释放都必须绑定本会话的 `lease_id`，
旧 ID 不会误释放新租约。主窗的「SDR 接收（头显直连）」已把授权、rtl_tcp
连接、调谐和 1024 点相对幅度谱串起来；真实 I/Q 与硬件接收仍需端到端验证。

融合位姿（M3.2 消费端）：面板「刷新融合」调用 `GET /fuse`，显示
「方位/高度/精度/观测条数/来源」；不可用时只转述权威端原因
（如「observations 为空」「陈旧」），不猜朝向。它只是读，不参与四窗星图。
天球 HUD 另有一枚「按手机指」：只在 `/fuse` 的 `valid=true` 且方位/高度合法时
出现，把瞄准对到融合方位/高度；融合结果超过 10 秒就拒绝执行并写「已陈旧，
回工作台刷新融合」——不用上一次的手机姿态冒充当前指向。`/fuse` 本身仍由人
在工作台手动刷新，不做后台轮询。

桌面状态（M2.5 消费端）：面板「桌面状态」调用 `GET /status`，显示站址 /
SDR 实时 connected/stalled/reconnect / GNSS connected/fix / 缺项；配置地址不等于
已连接。配对后每 2 秒自动刷新，失败保留旧摘要并标陈旧；401 清失效凭据并停止
轮询，明确要求重新配对。

频谱快照（M2.6 消费端）：面板「频谱快照」调用 `GET /spectrum`，显示
「中心/采样率/bin/峰值/噪声底/帧龄」，并明确标「只读·非实时」；`powers_db`
按 -100…0 dB 线性映射成画柱，复用实时谱画布画**一帧静态快照**（黄线为局部峰）。
桌面只有 SDR 正在出帧时才给数据；否则 503「没有可读的频谱帧」，面板如实
转述、不改写成假快照。它不调谐、不写回，也不替换「听见」窗口的包内回放。

直连 SDR 的实时谱（M4.2）：画布按峰值归一化绘制相对幅度，并对局部峰
（严格高于邻居、≥50% 全局峰）画黄色短标线；面板同时给「估算峰值 x.xxx MHz」。
RTL-SDR 的零中频 DC 尖峰落在谱中心，会一直抢走「最强峰」：峰值检测、黄标与
峰-噪都跳过中心 ±2 bin（N≥64 时生效），面板写明「已忽略中心 DC 尖峰」。
真机实测（FC0012，400 MHz 安静频点 32 帧）：不做这一步时 81% 的帧把峰报在
中心 ±2 bin 内，做之后为 0%；100.1 MHz 强广播的峰位置不受影响（都在中心外
约 425 bin）。代价是真实载波恰好落在中心 ±2 bin（约 ±4.7 kHz）时会被一并跳过。
下方瀑布图为 256×48 环形缓冲：新行在底部向上滚，色阶 0→黑蓝…1→白，
`downsampleMax` 抽取保住窄峰。峰值、高度与瀑布色阶都是相对量，不是 dBm，
也不是校准过的载波频率。每个完整 IQ8 帧（含首帧）从读取前开始限时 10 秒；
每次短读后与解码前用 `elapsedRealtime` 检查，超时或时钟回退都会明确中断，
单次阻塞读取仍由 socket 的 6 秒超时兜底。读取或启动失败时，当前会话的旧
`spectrum`、瀑布缓冲、瀑布 tick 与 `tunedCenterHz` 全部清空，不把停流旧图
当作仍在更新的实时数据。

基带录制（M5.3 首块）：面板「录制 IQ8」把 rtl_tcp 的原始无符号 8 位 I/Q
逐字节写成标准 8-bit 立体声 WAV（I=左、Q=右，采样率＝复数样本率），
不做解调、不做量化/缩放，任何 WAV 工具都能离线回放/分析。文件落在应用私有
外部目录 `iq/`（免存储权限、卸载即清理），文件名带中心频率、采样率与 UTC
时刻，例如 `iq_145.800MHz_2400ksps_20261129T123456Z.wav`；停止时回填 RIFF/data
长度并显示时长与大小。`write` 与 `close` 互斥，关闭后写入直接报错；写盘失败
只停录制、不中断接收，并在面板写明原因。WAV 头是 32 位长度，单文件上限约
4 GiB（2.4 Msps 下约 15 分钟），到上限即收尾并要求另开新文件；录制中途杀进程
会留下长度字段为 0 的文件（数据仍在，但工具可能读不全），所以要用「停止录制」
收尾。**这是基带录制，不是 SSTV/APT 解调**；头显仍不做解调。

录制回放：面板「回放最近录制」读取 `iq/` 里最新的 WAV，按 5 帧/秒把每步
末尾的 1024 个复数样本重画成频谱与瀑布，从文件名还原中心频率（只认
`iq_<MHz>MHz_<ksps>ksps_<UTC>.wav`），状态行显示位置/时长。只读 44 字节
规范头：16-bit、单声道、追加块、截断或「录制未正常收尾」的文件都直接报错，
不猜格式、不补零造谱。回放与实时接收互斥，**只显示频谱/瀑布，不解调不出声**。

rtl_tcp 线协议（M4.2 基础层）：`net/RtlTcpProtocol.kt` 只做纯字节编解码——
解析 12 字节 `RTL0` 头、生成 5 字节命令（中心频率/采样率/增益模式/增益/
ppm/AGC），并把 8-bit 无符号 I/Q 归一化到 [-1, 1)。越界值本地即拒。
**问候头与命令参数都是网络字节序（大端）**；2026-11-29 用本机 rtl_tcp 实机
核对：FC0012 头是 `52 54 4c 30 00 00 00 02 00 00 00 05`（tuner=2、5 档），
修正后的客户端让服务端日志打印 `set sample rate 2400000`、`set freq 100100000`、
`set gain mode 1`、`set gain 123`、`set freq correction -3`。此前按小端收发，
rtl_tcp 实际收到的是 `10429440 Hz`、`-1603799291 Hz`、`50331648 ppm` 等垃圾值；
这条路径直到真机联调才暴露，现已用真机日志锁死。

`net/RtlTcpClient.kt` 在其上做连接生命周期：`connect` 循环补读问候头
（短读安全，坏魔数/EOF 关闭并报原因）、`tune` 按「采样率→频率→增益→ppm」
下发（先构造全部命令再写，参数越界时一个字节都不发）、`readIq` 允许短读、
`close` 幂等。传输可注入（`RtlTcpTransport`），JVM 单测完全离线；
已接 `SdrSession` 与主窗实时谱面板。

`dsp/SpectrumAnalyzer.kt` 是显示前最后一块纯数值：Hamming 窗 + radix-2 FFT，
输出**已搬移**的 N 点幅度谱（`N/2` 是中心频率，右正左负），并给逐点频率。
它不依赖 Android、不做 dB/平滑；已接主窗实时谱与瀑布图。

`sdr/SdrSession.kt` 把「授权 → 连接 → 调谐」串成一次会话：`start` 先调用
`/sdr/lease/v2` 申请新租约，用回执里的 rtl_tcp 地址连接并调谐；续租必须带
本会话 `lease_id`，任何一步失败都会关闭半开连接并尝试按同一 ID 释放授权；
`close` 关闭连接并绑定 ID 释放，失败保留 ID 供重试。`readIq` 只读一段，
不自己起循环、不做 FFT；完整帧拼装、租约到期检查与取消检查在
`sdr/SpectrumReader.kt`，面板只负责把帧回调切到 UI 线程并更新状态。

`sdr/SdrFormat.kt` + `ui/SdrPanel.kt` 是入口层：「头顶」主窗新增
「SDR 接收（头显直连）」——输入 MHz、增益（留空=AGC，0–49.6 dB）与 PPM
（-1000–1000），点「开始接收」→ 申请授权 → 连接 → 调谐 → 后台按 1024 点
读满一帧 → Hamming/FFT → 画相对幅度谱；增益/PPM 在启动时下发，运行中改下次
生效。「停止」或离开窗口会关连接并释放授权。频率/增益/PPM/端口不合法、未配对、
非 headset 都直接写原因，不发请求。常用频率可把当前「频率+增益+PPM」存到本机
（SharedPreferences，最多 8 条，同频覆盖旧条目），点标签只填表、不自动开始；
「清空」一次删完。它只是本机便签，不进观测包、不上传，也不替用户判断该听什么。
点频谱画布任意横向位置，会把该处频率（按左端=中心−sr/2、右端=中心+sr/2
换算）填入频率框：未接收时只填表；接收中会立即用一条 0x01 重调；录制中或
多普勒跟随中只填表并写明原因，不偷偷改调谐。

天球 HUD 另有一行「SDR：」摘要：没有会话时写「未连接（在「工作台」开始
接收）」，会话中显示中心频率、接收中、收听模式、录制中、多普勒跟随，
以及每秒更新一次的「峰-噪 x dB（相对）」。峰-噪是**本帧最强 bin ÷ 中位 bin**
的 20·log10，只说明这一帧里有没有明显高于本底的东西；它不是 dBm、不是噪声
系数，也没有跨帧平均。样本不足或非有限值不会硬凑一个数（直接不写）。切换
窗口或销毁面板即清空，不会把上一次的频率或旧裕度留在 HUD 上。

实时收听（NFM/AM/WFM）：接收中先选模式再点「收听」，都写单声道 16-bit PCM
到 `AudioTrack`；音频写入是**非阻塞**的，缓冲满就丢这一小段，绝不拖住读
SDR/画频谱的线程。NFM 抽取到约 48 kHz 后先做两级四阶巴特沃斯信道低通
（4.5 kHz，音频率 45% 封顶），再相位差鉴频（窄带话音）。合成对照：叠加
+20 kHz 强干扰时，不滤波的鉴频器被推到满幅（RMS 32767），加滤波后回到与
无干扰相同的 4623；真机安静频点（145.8/400 MHz）RMS 由约 29k/28k 降到
17k/16.5k——抑制的是带外/邻道，不是把底噪变成静音。AM 取包络
并用约 20 Hz 一阶高通去掉载波（航空波段）；WFM 先到约 240 kHz 中频鉴频
（75 kHz 满量程），两级 15 kHz 低通 + 5 倍抽取到约 48 kHz，再做 50 µs
去加重，**只解 L+R 单声道，不解立体声导频/RDS**。没有静噪与音量管理
（走系统媒体音量）；SSB 不在范围。真实 100.1 MHz FM 广播离线对比：WFM
削顶 1.44%、15 kHz 以上能量占 0.07%，NFM 则削顶 72.79%、19 kHz 导频附近
占 24.5%——广播用 WFM 才不炸耳。AM 只有合成单音单测，**未在真实航空波段
验过**；**PICO 真机是否出声/延迟也未验收**。**画的是按峰值归一化的相对幅度，不是 dBm**；
面板 UI 未在 PICO 真机跑过；但**头显 Kotlin 链已用真机验过**：设置
`MBDSDR_RTL_TCP=host:port` 后运行 `RealSdrHardwareTest`，真实 socket 连
本机 rtl_tcp（FC0012、tuner=2、5 档增益）→ 调谐 100.1 MHz/2.4 MS/s →
读 64 帧 IQ → FFT（跳过 DC 伪峰）→ 峰值 99.091 MHz、峰-噪 34.6 dB →
NFM 解出 1309 个音频样本、RMS 29545。它验证的是协议/频谱/解调链，
**不是 PICO 头显里的 UI 或扬声器出声**；无硬件时该用例诚实 skip。
`SocketRtlTcpTransport` 另有一条**真实回环 TCP** 用例：本地假 rtl_tcp
服务器走完问候头→3 条调谐命令→I/Q 读回，验证真实 socket 路径而非假连接。

空间音频（本次第七批）：工作台主窗里有一个 1 dp 的离屏 `SpatialView`，只负责
把 `SpatialAudioAnchor` 的 Entity 挂进真实场景；沉浸天球则直接复用天球
`SpatialView` 的 content。实时收听用 `SpatialAudioTrackExtension` 的 OBJECT
模式把 `AudioTrack` 绑到该 Entity；包内回放改用 `AudioResource` +
`ObjectAudioComponent`，不再走 2D `MediaPlayer`。声源方向统一由
`SpatialPlacement.worldDirection` 计算，再经 `engineDirection` 翻 z 轴到
PICO Stage（+z=南），界面写「方位/高度 + 来自哪颗过境卫星/选中星」。卫星
真实斜距是数百到数千公里，按真实距离衰减会直接静音，因此节点固定在 3 m、
用固定增益：**只保方向，不保距离感**。没有 3D 场景、Entity 绑定失败、或
`enableSpatialAudio` 返回 false 时，实时收听与回放都会退回 2D，并在面板/回放
按钮下写明原因，不假装已经空间化。**PICO 真机的声音方位、延迟、模型/窗口
遮挡与 HRTF 效果仍未验收**。

SSTV VIS 识别 + Robot 36 灰度/彩色出图（实验）：收听时把 48 kHz PCM 同时
喂给 `SstvVisDetector`，按 10 ms 窗做 Goertzel，走「1900 Hz 引导 → 1200 Hz
间隔 → 1900 Hz 引导 → 7 位 + 偶校验 + 1200 Hz 停止位」的握手；识别到就在
面板写「检测到 SSTV VIS：Robot 36（VIS 8）」。已登记 Robot 36（VIS 8）/
Robot 72（VIS 12）/ Martin M1/M2 / Scottie 1/2 / PD120/180，未知码保留码值。

只有 **Robot 36（VIS 8）或 Robot 72（VIS 12）且当前是 NFM** 才会创建
对应解码器；两者共用 `SstvToneDsp`（逐样点过零插值瞬时频率 + ±40% 像素
窗均值 + Goertzel + BT.601）。Robot 36 每行 150 ms：9 ms 1200 同步 →
3 ms 1500 门廊 → 88 ms 亮度（1500=黑…2300=白，320 px）→ 4.5 ms 分隔 →
1.5 ms 门廊 → 44 ms 色度（320 px，奇数行 Cb、偶数行 Cr）。解满 240 行后
按偶数行 Cb、奇数行 Cr、缺的一路取相邻行，先做**全帧色差中值对齐 128**
（真实录音常带频偏/削波，整幅偏色），再 BT.601 转 RGB。行首不是找
「一段 1200 的开头」，而是锚定 **1200→1500 跳变**再回退 9 ms——VIS
停止位也是 1200，锚在长 1200 段中间会让第一行整体前移。

Robot 72 每行 300 ms：9 ms 同步 → 1 ms 门廊 → 96.67 ms Y → 96.67 ms Cr
（R-Y）→ 96.67 ms Cb（B-Y），色度**不隔行共享**；行首改扫 **1200 段起点**
并要求前 3 ms 不是 1200（它门廊只有 1 ms，Robot 36 的跳变窗口会跨进亮度），
其余估频/定标/中值对齐与 Robot 36 相同。面板每解出一行更新进度与灰度
预览（未解到的行透明），解满 240 行替换成彩色。行首判定都要求单频功率占
该窗总功率 ≥20%，白噪里某个 bin 偶然高出 3 倍也冒充不了连续单音。
**只有合成编码验证**（Robot 36：渐变 240 行、503 样本分块、VIS 停止位
不偏移第一行、Cb/Cr 彩色、纯噪声；Robot 72：渐变 240 行、Cb/Cr 彩色、
纯噪声 0 行；VIS 8/12 识别），没有接真实 SSTV 空中信号；黑/白电平按
1500/2300 Hz 硬映射，未做斜率校准；色度依赖全帧中值，传输被中途掐断时
只保留灰度；PICO 真机预览未目验。

离线 SSTV：真实 SSTV 多是偶发单次传输，实时守听容易错过。面板
「离线解 SSTV」读取 `iq/` 里最新的 IQ8 WAV，用与实时完全相同的
`NfmDemodulator` → `SstvVisDetector` → Robot 36/72 解码；与接收/回放/
录制互斥，最多处理 100 秒（覆盖一整幅 Robot 72），解满 240 行即停。
非本应用写出的规范 IQ8 WAV 直接报错；找不到 VIS 就写「未找到」并给处理
时长，不拿噪声出图。**只有合成 IQ 往返验证**（VIS 8 + 2 行 Robot 36 写进
真实 WAV 头再读回；纯噪声不识别；非 WAV 拒绝），没有真实空中样本；
PICO 真机未目验。

NOAA APT 气象云图（实验）：先把频率调到 NOAA 137.1/137.5/137.9 MHz 并
NFM 收听，再点「APT 收集」。**APT 用独立的一路 NFM 解调：±17 kHz 频偏 +
20 kHz I/Q 信道低通**。NOAA APT 的频偏约 ±17 kHz，沿用语音档的 5 kHz /
4.5 kHz 会让解调输出削顶、并把 17 kHz 偏频的边带削掉只剩载波——2400 Hz
副载波的幅度包络随之丢失，看着像「没信号」。独立解调只在 APT 收集期间
运行，语音/SSTV 仍走 5 kHz / 4.5 kHz，互不影响。面板把解调后的 48 kHz
音频攒进 60 秒缓冲，每 4 秒在后台跑一遍 `AptDecoder` 完整链：线性重采样
到 12 480 Hz → 2400 Hz AM 副载波包络 → 2080 Hz Kaiser 窗 sinc 低通 →
抽取到 4160 Hz（一像素一样本、2 行/秒）→ 38 样本 ±1 同步方波做归一化
互相关，取中间 15%–85% 的最强峰作锚，再按 2080 样点网格回溯/前推；
锁定率 <0.6 或行数 <4 就写「暂无同步」，不拿噪声拼图。每行按 sync 39 +
space 47 + 图像 909 + 遥测 45 取 A/B 两通道（A 偏移 86、B 偏移 1126），
2%–98% 分位定标后并排预览（A │ 分界线 │ B）。

离线 APT：面板「离线解 APT」读取 `iq/` 里最新的 IQ8 WAV，用同一条
±17 kHz / 20 kHz 链路解到 A/B 图，最多 120 秒（整幅 240 行）；与接收/
回放/录制互斥。**只有合成音频往返验证**（A=水平渐变、B=竖条；锁率 >0.6、
行数 ≥10；纯噪声与过短音频拒绝；离线用 ±17 kHz 频偏写真实 IQ8 WAV 再
读回），没有真的收过 NOAA 过境；遥测/温度、像素时钟微调、正北校正与
地图投影都没做；极性默认「亮=高幅度」；PICO 真机预览未目验。

传输可注入（`GatewayTransport`），JVM 单测完全离线；默认实现是
`HttpURLConnection`（6 s 超时）。主窗口「头顶」已接一个只读网关面板：
填主机/端口/6 位配对码 →「配对」→「刷新全景」「刷新过境」，结果显示为
一行摘要（缺项如实列 `—`/`missing`）。断网时保留上次摘要并加前缀
「（未联网·上次结果）」；从未成功过则明说「无上次结果，请回看包内内容」。
**诚实边界**：token 只在进程内存；四窗星图/回看仍只读 bundle，未用增量数据替换；
未在 PICO 真机验证。

APK 已声明 `INTERNET` 并允许 HTTP 明文，否则 targetSdk 35 会直接阻断局域网
网关。为把明文范围收窄，`DeviceGatewayClient` 只接受私有/回环/链路本地 IPv4
（`10/8`、`127/8`、`169.254/16`、`172.16/12`、`192.168/16`）；公网地址、域名、
`0.0.0.0`、前导零与歧义主机在构造时即拒，不发请求。配对后改 host 也会诚实报错，
不卡在忙碌态。

「此刻」窗口多一行「网关」：只转述 `/panorama` 的站址/太阳高度/缺项（外加
`host:port` 与断网标记），并显示权威 `tonight.index` 的观星指数；**不覆盖**包内站址/时刻；从未取到时写「未取（在
「头顶」配对后刷新全景）」，不拿包内数据冒充当面数据。
天球右上角另有一行权威端时钟：`权威端 <at_utc>（<时基>） · 取数时差 ±N s`。
时基按 `time_source` 映射（`time_engine`→权威端时基、`wall_clock`→本机时钟、
未知原样保留）；时差含 HTTP 往返，≤5 s 只写「≤5 s」，是「两边时钟大概差多少」
的提示而**不是 NTP 校准**；缺 `at_utc` 或时间串坏了就不写，不拿本机时间冒充
权威端时间。它不改变天球用哪个时刻算星（仍按包内/本机时间）。另有独立「硬件」行，只投影
SDR/GNSS/租约/缺项，**不含 station 坐标**；快照超过 6 秒自动标「状态已陈旧」，
刷新成功或重新配对后恢复。网关控制器与快照放在进程级，窗口间共享。

## MR 持久世界锚点、追踪与电脑命令

`sense:6.2.8` 提供持久 WorldAnchor；`AnchorEntity(camera)` 仍只用于跟随相机的 HUD，不能替代世界锚点。`WorldAnchorManager` 封装 `WorldTrackingManager` 的 `createAnchor/loadAnchor/removeAnchor/subscribeAnchorUpdate`，UUID 仅在 SDK 成功后写入应用私有存储；加载或订阅失败不会偷偷重建。沉浸 Stage 的「观测站」在 HMD 位姿可用时创建，之后优先按 UUID 恢复，并在 HUD 显示创建、加载、订阅、无位姿与失败原因。世界锚点与 HMD/Controller provider 的 Stage 位姿统一经 `convertPositionFrom/convertRotationFrom` 进入 ECS。`TrackingHub` 负责启停、支持状态与最新 pose，后台停止并清空旧帧。详见 `docs/pico-spatial-reference.md`。Sense 6.2.8 AAR 已取得，生产桥接的方法签名已经字节码核对与 Kotlin 编译验证；真机锚点服务、跨进程恢复和空间位姿仍待验收。命令轮询与 ACK 的同步 HTTP 调用通过 `Dispatchers.IO` 离开主线程；HMD/Controller 回调在移除时按同一 SDK listener 实例反注册。

电脑命令使用同一已配对局域网网关与 Bearer token：

- issuer：`POST /command`，body 为 `mbdsdr.headset-command/1`：`{schema,command_id,action,arguments,issued_at}`（`issued_at` 为有限非负 Unix 秒）。
- headset：`GET /command/next?session_id=...`；当前 `session_id` 复用配对回执的 `deviceId`，权威端须按此会话路由。无命令回 204 或 `{command:null}`。
- headset：`POST /command/ack`：`{command_id,status,result,error}`；`status` 为 `succeeded|rejected|failed`，`error` 为 `{code,message}` 或 `null`。

已实现 `headset.point_target{target}`（真实星表反解并指向）、`headset.select_site{site}`（站点名或索引，清除旧包选择）、`headset.open_workbench`。`headset.start_pass{pass_id}` 由 `net/PassCommand.kt` 解析当前 `/passes` 快照：接受 `name@rise_unix`、唯一 `name` 或 `next`；歧义/未知/已结束/快照过期分别回 `pass_ambiguous`/`pass_not_found`/`pass_ended`/`passes_stale`。成功只做“对准轨迹点或 AOS 方位 + 预填 SDR 面板”，回执固定 `preset_only=true`、`started=false`、`confirmation_required=true`，开始接收与解调仍需人工在面板确认——命令通道不越过硬件确认门。未知动作同样拒绝。执行异常返回 `failed`，ACK 失败单独显示，不把“已执行但未确认”改成“未执行”。重复 `command_id` 不重复执行。命令仅在用户配对后由沉浸 Stage 轮询，不把输入命令当成硬件确认。

头显「一指」结果用同一个 Bearer token 回传电脑：

- headset：`POST /pointing`，body 为 `mbdsdr.headset-pointing/1`：`{schema,marker_id,target_name,display_name,kind,az_deg,alt_deg,ra_deg?,dec_deg?,mag?,captured_at_unix,site_lat_deg,site_lon_deg,source_hand,note?}`。只允许 `headset` 角色；`alt_deg` 必须在 `[0,90]`，站址缺失或时钟偏差超过 300 s 直接拒收，不用 0,0 兜底。
- 电脑 Agent：`GET /pointing`（操作员 token）读取每台头显最近一条，并附 `age_s/fresh`；MCP 工具为 `headset_latest_pointing`。`fresh=false` 时必须如实告知“这是上一次指向”，不能当成当前指向。
- 头显侧实现：`net/HeadsetPointingClient.kt`，每次目标变化异步 POST；未配对时只显示“本机 · 未配对”，发送失败显示具体原因，不显示“已发送”。

## 与官方样本的关系

参照了 `PICO-Spatial-SDK-Sample-SpatialUI` / `SpatialAudio` / `WelcomeSpace` 的**调用方式**（`launch(::mainApp)`、`DefaultWindowContainer`、`WindowContainer` + `Placement`、`PicoTheme`、manifest 的 `pico.spatial.windowcontainer.*`）。样本为 Apache-2.0；本工程**未复制**其图片、3D 图标、模型或页面代码，也未引入 Coil/导航/Spotless 等示例模块。

## 参赛说明（旧项目的空间化升级）

按 PICO Space Program 2026 规则，本作品属于「已有项目的重大空间化升级」，不是重复参赛：

- **赛前已有**：MBDSDR 桌面端（PySide6）、CLI、手机端（Flutter）、AR 指天；观测档案 `*.observation.json` 与时间轴、真实录制/解调、星表与过境。
- **赛期内新增**：`spatial/` 工程（Kotlin Spatial）、`mbdsdr_ai/spatial_bundle.py` + `scripts/export_spatial_bundle.py`、Kotlin 侧 bundle 解析/投影/四窗/选星/档案/站址/过境/播放与 JVM 单测。
- **复用而非重做**：星表 HYG、解调链、观测档案 schema、噪声与空态规则全部来自既有内核；头显只读离线包，不另造数据格式。

## 本地直插（USB host，U0–U4）

PICO Space Pro / PICO OS 6 把主机全功能 Type-C 作为外部接口，系统层支持键盘/鼠标/手柄；
**官方没有承诺任意 USB 外设可被 App 经 Android UsbManager 读写**——本期按「能力协商」实现，
系统不给就诚实显示未开放，绝不假设。

- **平台层（U0）**：Manifest 声明 `<uses-feature android:name="android.hardware.usb.host" android:required="false" />`；
  `usb/UsbHostProbe`（feature 检测 + 枚举）、`usb/UsbDeviceCatalog`（VID:PID/设备类识别，未知设备不猜）、
  `usb/UsbPermissionGate`（`FLAG_MUTABLE` + `RECEIVER_NOT_EXPORTED`，90 秒超时）；工作台「系统」页
  「本地设备」卡：无 host / 无设备走诚实空态。**不声明 `USB_DEVICE_ATTACHED` intent-filter**——
  热插拔只挂面板内的运行时接收器，不重启界面、不打断演示剧本。
- **GNSS 直插（U1）**：`gnss/` 纯 Kotlin NMEA 解析/合并（GGA/RMC/GLL 等子集、XOR 校验和、talker 白名单；
  RMC V 与 GGA quality=0 清坐标；10 秒分项过期，无数据 `source=none`）；`UsbGnssSession` 用
  usb-serial-for-android 3.12.0（MIT）驱动 CH340/CP2102/FTDI 等串口，逐档波特率试读 ≥3 条合法 NMEA 才锁定；
  fix **只进进程内存、不落盘**。站址要用户在本地设备卡里显式点「使用本地站址」才生效
  （未启用/失效时自动回落既有来源），HUD 站名显示「本地 GNSS（直插）」。
- **SDR 直插（U2）**：`sdr/SdrSource` 统一契约（`SdrSession` 网关 rtl_tcp 与 `UsbSdrSession` 本地 USB 同形，
  DSP/解调/音频/UI 零改动复用）；`sdr/usb/Rtl2832uDevice` 纯 Kotlin 寄存器层（vendor 控制传输框架、
  demod 页寄存器、I2C 中继、GPIO、默认 FIR、基带初始化、采样率含 300k–900k 死区拒绝、ppm 校正、复位 FIFO）
  与 `Fc0012Tuner`（初始化表、PLL 方案、VCO 校准切段、5 档增益；上界用实测 **948.5 MHz**）。
  寄存器事实来源见 `NOTICE.md` §三。SdrPanel 只有在本地设备卡里**授权了 RTL2832U** 才出现
  「源：网关 / 本地 USB」chip；本地源不申请网关租约、不改 /status；默认仍走网关路径。
- **观测包 USB 导入（U3，探针先行）**：现有 `OpenDocumentTree` + `BundleDocuments` 走 SAF；若系统文件
  选择器能看到 U 盘（OS 挂载为存储卷），零新代码即可选目录；看不到才考虑 libaums 只读导入——是否
  可见由另一台电脑手机 OTG / 模拟器探针确认，本批不引入新依赖。
- **共享空间多窗口（U4）**：`ui/LayoutMemory` 把伴随窗（频谱/档案/站址/任务）的方位偏好落到私有 prefs，
  重启恢复；工作台「系统」页方位 chip 循环切换 + 恢复默认；缺省仍是 `WindowLayout` 冻结默认值。
  不做跨应用数据共享。
- **诚实边界**：以上全部只在另一台电脑的手机 OTG / 模拟器上可验，**PICO Space Pro 真机未验证**
  （头显固件是否把 USB 外设透传给应用、OTG 供电能力均为外部未知事实）；Android USB host 层结论
  也不代表 PICO OS 6 的固件行为。静态检查仅证明语法与范围。

## 诚实边界

- 本机构建与 JVM 单元测试可验证；PICO CLI 0.7.0、Qoder CLI、Java 21、Android SDK 35 与 Spatial 6.2.8 工具链已配置。官方 PICO 6.2.1 模拟器包已下载、修复并完成 ZIP 全量 CRC 校验，QEMU 与系统镜像齐全；原 `Pico` AVD 未删除。C: 盘 SDK 已逐文件校验后迁到 `D:/mbdsdr/toolchain/pico-home/sdk`，原路径以目录联接保持 CLI 兼容；Gradle 缓存也改走 D:。
- PICO 模拟器已确认能启动到 Android `sys.boot_completed=1`，但默认图形路径会在 Spatial 服务创建上下文后触发 gfxstream `ResetStatus: 8255`；关闭 `GLDirectMem` 后宿主不再立即崩溃，guest 的 `com.pico.spatial.runtime` 却在 `gfxstream::vk::ResourceTracker::getCoherentMemory` 反复 `SIGABRT`，日志为 `Unsupported virtual memory feature`。同一配置下 `screencap` 也会触发 `Assertion failed: !rcEnc->featureInfo()->hasReadColorBufferDma`，因此表现为开机后黑屏，应用进程无法留存。标准 Android Emulator 37.3.10 的 SwiftShader 路径会触发 `GLPipeChecksum` 崩溃；关闭该检查后宿主不再立即崩溃，但 PICO 镜像无法完成启动，并持续报 `Unhandled GL format 1`。本机已停止继续组合试验；下一步需要 PICO 真机或上游模拟器/镜像修复，当前安装、启动、显示与交互仍 `not_verified`。仓库已构建 `x86_64` APK（不是仅 `arm64-v8a`），但尚未在可用的 PICO 目标上安装。四窗、地形预览、手势、空间音频、SAF 与 WAV 播放仍**未在 PICO 运行验证**。
- 官方兼容边界（2026-11-26 复核）：PICO Spatial 文档要求 **runtime ≥ SDK**，本工程使用 SDK **6.2.8**，现有模拟器 runtime **6.2.1** 属于明确不支持组合；Windows 开发环境最低 GPU 要求为 **NVIDIA GeForce GTX 1060**，本机 Intel UHD Graphics 低于该最低要求。官方知识库未收录 `getCoherentMemory`/`ResetStatus 8255`/`GLDirectMem` 的已知修复或后端矩阵，因此不能把继续切换图形参数当成受支持修复；精确安装 6.2.8 模拟器包返回 `no managed bundle discovered`。
- 频谱是回放，不显示任何「实时/正在接收」字样。
- `alt/az` 为几何值，不做大气折射；站址缺失时不渲染星空。
- 空间音频已接 PICO SpatialAudio 节点：实时收听走 `SpatialAudioTrackExtension`
  （OBJECT），包内回放走 `AudioResource` + `ObjectAudioComponent`；声源方向由
  `SpatialPlacement.worldDirection` 决定，经 `engineDirection` 翻 z 轴进 PICO
  Stage。没有可用 3D 场景/绑定失败/启用失败时退回 2D 并显示原因；卫星斜距
  不做真实距离衰减（会静音），节点固定 3 m、固定增益，只保方向。**PICO 真机
  的声音方位、延迟、模型/窗口遮挡与 HRTF 效果未验证**。
- 指向镜与星信息卡已按选中星方向世界锚定：工作台按第一人称投影把 200 dp
  预览镜与信息卡贴到星的位置（视野外贴边并写「在左/右/上/下」）；沉浸天球把
  GLB 放到星方向 3.2 m，信息卡挂在该方向的 AttachmentPanel 上，相机读数另给
  转向指引。**世界锚定面板的朝向/遮挡与真机可读性未验证**。
- 未在真实夜空、未在 PICO 设备上做端到端验收。

## 本地直插 UX 加固（X1–X4，2026-12-16）

- `ui/ErrorCopy.kt` `FriendlyError`：连不上网关/超时/DNS/401/锁定/配对码/角色/SDR 租约忙/4xx/5xx 给两段式标题，原始串保留在 detail；已接入 `GatewayController.pair()`、`SdrPanel` 14 处异常直出、`Main.kt` 7 处兜底。
- `ui/Chrome.kt` `IndeterminateProgress`：呼吸光点 + 可选「已等 N s」，不做假百分比；`ActionChip` 选中态加 6dp 圆点（色+形双通道）。
- `ui/WelcomeMemory.kt`：首启欢迎卡只在「未读 && 非演示运行 && 用户打开工作台观测页」三条件同时成立时出现；HUD「帮助」pill 重看欢迎与手势提示；12 秒手势提示改为只自动出现一次、可重召；演示剧本未改。
- 字号：主界面各页（SdrPanel / SkyCanvas / SpectrumCanvas / HardwareModelGallery / TerrainPreview）由 `PicoTheme.typography.bodySmall` 统一改为 `UiType.Caption`（14sp Medium）；仅 `StationPanel.kt` 尚余 2 处（他线在途）。`SdrStatusTone` 纯函数替换「含未即警告」的色调启发式。
- 运行验证待另一台电脑（`gradlew :app:testDebugUnitTest :app:assembleDebug` + 模拟器手检）；批次-commit 对照见 `docs/ux-sprint-20261216.md`。

## 硬件模型画廊：Tripo 生成件（2026-12-17 接入，追加在文末以保旧行号）

「模型」面板的 `HardwareModelGallery` 在六件程序化模型 + 两件工作台件
（`models/equipment/spectrum-analyzer.glb`、`models/equipment/sdr-chain.glb`）之后，
再追加四件 Tripo 生成件（`TripoHardwareCatalog`，`models/tripo/`，均 < 1 MiB、≤ 8000 三角面、
自带烘焙贴图，来源/任务 ID/SHA-256/许可状态见各自 `.provenance.json`）：

| 模型 | 本地资产 | 来源 |
| --- | --- | --- |
| RTL-SDR 接收棒 + 天线 + USB 线 | `models/tripo/pluto-sdr.glb` | Tripo image_to_model（2026-12-01，50 积分） |
| 双振子偶极天线套件 | `models/tripo/dipole-antenna.glb` | Tripo image_to_model（2026-12-01，50 积分） |
| SDR 主机屏蔽盒 | `models/tripo/sdr-host.glb` | Tripo image_to_model（2026-12-01，50 积分） |
| 磁吸 GNSS 蘑菇头天线 | `models/tripo/gnss-antenna.glb` | Tripo text_to_model P2 → 低模（2026-12-17，共 145 积分）→ 本地 512 贴图/1394 面整理 |

Tripo 资产许可状态均为 `not_verified`，对外分发前必须复核 Tripo 账号条款；均只作示意模型，
不表示真实尺寸、增益、方向图或接收性能，同样受「示意模型，不参与天文/射频/测绘计算」边界约束。
