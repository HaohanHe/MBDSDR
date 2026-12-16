# 参考项目对照学习记录（2026-12-17）

- 目的：按用户要求，对照本机已有的本地参考项目与反编译项目，逐条检查 MBDSDR 三端用户可见文案（首次引导、空态、错误、连接/硬件状态、术语、语气），只吸收写法规律，不拷贝受许可限制的代码。
- 记录口径：每个参考项写「它怎么写 → 我们取什么」；不写行号坐标；改动清单只列提交号与文件作用。

## 一、对照对象

| 来源 | 位置 | 性质 |
| --- | --- | --- |
| 得到大脑（com.biji.getnotes）反编译 | `D:\OpATA\base_decompiled`（Flutter AOT，文案在 `lib/arm64-v8a/libapp.so` 的 UTF-16LE 串中；`res/values` 为第三方 SDK 残留） | 反编译项目 |
| 眼镜手机投屏（com.llvision.glass3.appstore）反编译 | `D:\glassback\眼镜手机投屏_decompiled`（res/smali/AndroidManifest） | 反编译项目 |
| Look4Sat（Android 卫星追踪，Kotlin） | `D:\OpATA\参考\Look4Sat`（core/feature 模块 `strings.xml` 含 zh） | 本地参考项目 |
| Notally（Android 笔记） | `D:\OpATA\参考\Notally`（`values`、`values-zh-rCN`） | 本地参考项目 |
| gqrx / gpredict / SDR++ / Stellarium zh_CN / SatDump zh-cn | `D:\mbdsdr\reference\*` | 本地参考项目 |

## 二、读到的规律（逐字样本）

### 2.1 空态 = 事实 + 一句出路

- 得到大脑：「暂无知识库，快去新建一个吧~」「暂无搜索结果，换个词试试吧」「这一天没有留下任何笔记」「没有搜到你要的书籍？手动添加」。
- Look4Sat 过境空态两段式：通用句 + 具体原因「Make sure your filters are correct and you have selected satellites」（zh「请确保您的过滤器设置正确，并且已选择卫星」）；另有过境失败「There are no upcoming satellite passes to display」。
- MBDSDR 采用：过境空态保持事实句「未来 24 小时无可见过境」并补一行原因/下一步（可能未加载轨道数据、未设本站位置，或确实没有过境；可先刷新轨道数据）；手机活动/录音空态去掉「静噪门真实开门」「真实录制」等工程自述，只陈述会发生什么；连接失败空态改「连不上接收机」+ 检查地址/端口/电脑端 rtl_tcp 是否在运行再重试。

### 2.2 错误 = 问题事实 + 手能做的动作；内部词不上标题

- 眼镜手机投屏：`glxss_connect_title`「无法连接GLXSS」+ `glxss_connect_fail`「请插拔眼镜重试」；加载态「正在同步数据，请不要拔出智能眼镜」；错误码只在死串里，不露给用户。
- gqrx：标题「Failed to set input device」+ 正文给「Please select another device」；记录失败给单句「Error starting audio recorder」。
- 得到大脑：「网络异常，点击重试」「请先到系统设置中打开WIFI，否则无法开启快传」。
- MBDSDR 采用：桌面对话框标题去术语（「GNSS」→「无法连接 GNSS 接收机」；「无可用云台」→「还没有可用的旋转器」；「缺目标坐标」→「这个目标没有位置数据」；「网关启动失败」→「网关没有启动」+ 行动建议在前、异常类名作为 detail）；设备面板「提示 / 未选择 SDR 设备」改为结论标题 + 下一步；空间端角色提示不再露内部 role key「headset」（改「头显角色」）。

### 2.3 同一状态只用一套词；缺失值有专用占位

- 眼镜手机投屏只有「已连接 / 未连接」两个状态词，热插拔直接切换；SDR++ 缺测写 `---.-dB`，gpredict 缺测写 `N/A` / `ERR`，不写假值。
- MBDSDR 采用：空间端链路状态由「实时链路 已配对 / 网关已配对 / 离线 · 档案可用 / 离线 · 本地档案」四种写法归并为「实时链路已连接 / 离线 · 仅本地档案」；GNSS 状态行标明「GNSS 已连接（N baud）· 等待定位 / 定位有效 / 等待有效定位」；手机端静噪三套说法归并为「静噪打开 · 有声 / 静噪关闭 · 静音」；空间端 HUD 瞄准行与仰角按钮统一「方位 / 仰角」（不再中英混写 az/alt）；手机端过境行分隔符统一全角「：」，并区分「未知（桌面端未提供数据）」与真实零结果「未来 24 小时无过境」。

### 2.4 权限与设置引导：一句用途 + 一句隐私，再给路径

- 得到大脑：「得到大脑需要获得您的录制音频权限，以提供语音笔记的功能服务。」「请先到系统设置中允许“设备发现和连接”，否则无法搜索和连接设备。」「只有你可以访问并使用笔记」。
- Notally：「Please grant Notally the permission to record audio. Recordings never leave your device」+ 永久拒绝后直达应用设置。
- MBDSDR 采用：手机定位文案去掉「您」混用，永久拒绝给出「系统设置 → 应用 → MBDSDR → 权限 → 位置」路径；引导三步改口语（同一 Wi-Fi、瀑布图动起来就成了、选对解调模式就能听）。

### 2.5 破坏性操作：短问句标题 + 写清删什么、可不可撤销

- Notally：「Delete all notes?」「Delete note forever?」；得到大脑：「删除笔记后无法找回，请谨慎操作」「此操作仅删除书籍信息，笔记内容不受影响」。
- MBDSDR 采用：手机删除/清空确认标题改「永久删除这条录音？ / 永久删除全部录音？」，确认按钮统一为动词「全部删除」；正文保留「将同时删除本机 WAV、对应的信息文件（JSON）和索引记录。此操作不可撤销。」

### 2.6 长任务/数据新鲜度：说清受什么影响，不玩翻译腔

- Look4Sat 欢迎提示要求每周更新数据库以保证预测准确。
- MBDSDR 采用：手机 TLE 新鲜度不再硬编码中文「TLE N 天前 · 新鲜」，改为可本地化模板「轨道数据 N 天前更新 / 轨道数据已 N 天未更新，过境时刻可能有偏差；建议刷新」，英文/日文界面随语言切换。

### 2.7 不把「诚实」写成元话语

- 参考项目把限制写成用户后果（「暂无 / 未锁定 / 请不要拔出」），不解释自己的实现动机。
- MBDSDR 采用：`toolsCatalogIntro` 去掉「是诚实缺口而非能力声明」，直接说「已接入」可用、「桌面端提供」手机端暂不可用；`settingsTimingHelp` 去掉「不伪造 fix」，改为「不会把系统钟当成 GNSS 时间」；`spectrumNoRealtimeIq` 去掉「不显示模拟数据」，改为「连接接收机后这里会显示频谱」；`calibrationWaitOrientation` 去掉「没有真实姿态不会记录」，改为「拿到有效姿态后才开始记录」。

### 2.8 参考里不值得学的

- Stellarium zh_CN 的误译/错字（「Not Available → 连接不可用」「详见l日志文件」）、Look4Sat 的「Warning!」感叹号与隐含责怪用户的空态、得到大脑的「~」语气（仅其 AI 招呼与空态偶用，领域工具不宜照搬）、眼镜手机投屏未本地化的英文权限弹窗——均为反例，不采用。

## 三、落地批次（按提交）

- `1936a950`：空间端 HUD 与站点提示文案、ErrorCopy 角色名（`spatial` 两份 `strings.xml` + `ui/ErrorCopy.kt`）。
- `6bfc358f`：手机端空态/错误/定位/删除确认/静噪/TLE 本地化与去元话语（`mobile/lib/l10n/app_{zh,en,ja}.arb`、`pages/sky_page.dart`、`remote_sky_page.dart`、`recordings_page.dart`、`spectrum_page.dart`、`tools_catalog_page.dart`、`astro/tle_freshness.dart` 及配套测试）。
- `4ce24e7c`：桌面端对话框/状态栏/网关状态文案（`desktop/main_window.py`、`device_panel.py`、`device_gateway_dialog.py` 及网关对话框测试）。
- `d0a7113f`：空间端 GNSS/SDR 状态行与配对状态归并（`gnss/UsbGnssSession.kt`、`net/GatewayController.kt`、`Main.kt` 及 `GatewayControllerTest.kt`）。
- `e2eab965`：手机端 USB GNSS 状态行、实时音频失败回退、S-meter 空态接入三语 arb（`widgets/usb_gnss_status_line.dart`、`connection_status_line.dart`、`s_meter.dart`）。
- `e8007828`：手机端 AI 任务步骤与远程解码面板接入三语 arb（`widgets/task_progress.dart`、`remote_decoder_panel.dart`）。

## 四、边界

- 参考项目只用于观察文案与交互规律，未复制任何 GPL/闭源代码；反编译项目只读取打包后的字符串与资源。
- 本轮全部改动只经本机静态核对（arb JSON 与键集/占位符比对、Dart/Kotlin 括号配对、Python `ast.parse`、等行数/等行尾断言、`verify_claims`）；`flutter gen-l10n` / `analyze` / `test`、Gradle 单测、pytest、模拟器均 `not_verified`，待另一台电脑一次验收。
- 诚实标注（未校准、档案回放非实时、缺测/未知、估算）全部保留；身份红线与桌面铁律（不出现受限词、不写具体居住地指代词）在原位复核。
- 未纳入本轮的移动端硬编码面（如实记欠账）：`readout_source.dart` 读数来源后缀常量、`task_template.dart` 模板标题/提示、`help_page.dart`（中文优先豁免）、`camera_capture.dart` 等内部异常文案，以及他线在途文件 `pointing_page.dart`、`device_info_card.dart`。

## 五、后续补批（同日）

- `2d7f8d5a`：手机端极坐标图方位基点（北/东/南/西 → N/E/S/W）与导航星前缀、任务模板条标题接入三语 arb（arb 普通键 518=518=518；无 delegate 测试走原中文兜底）。
- `0caf44fe`：定位权限永久拒绝后按钮如实显示「去系统设置」（原「开启定位」实际执行 openAppSettings），配套测试同步；arb 普通键 519=519=519，Dart l10n 引用 580 处/24 文件。
