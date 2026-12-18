# MBDSDR 桌面端

AI 定义无线电（MBDSDR）桌面客户端，基于 PySide6。MIT License（独立实现）。

## 安装依赖

```bash
pip install -r requirements.txt
```

macOS（Apple Silicon / Intel）：

```bash
# 可选：直连 USB RTL-SDR 需要 librtlsdr（也可只用远端 rtl_tcp，无需任何硬件库）
brew install librtlsdr

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

> `requirements.txt` 已把 `setuptools` 钉在 `<81`：`pyrtlsdr 0.2.93` 导入期依赖
> `pkg_resources`，setuptools 81+ 不再随包提供它。

## 启动方式

### 普通启动（带控制台日志）

```bash
python main.py              # 默认模式；未接硬件时显示诚实「未连接」空状态
python main.py --theme dark # 可选主题：default / dark / high_contrast
python main.py --host 192.168.4.1 --port 81   # 连接真实硬件
python main.py --import-probe desktop.main_window  # 只做导入自检，不建窗口
```

### 无控制台启动

| 平台 | 方式 |
|------|------|
| Windows | 双击 `run_gui.bat`，或双击 `run_gui.pyw`（由 pythonw 运行，不弹黑框） |
| Linux / macOS | `./run_gui.sh`（后台运行，日志丢弃） |

`main.py` 只接受 `--host` / `--port` / `--theme` / `--import-probe` 四个参数，
**没有 `--sim` 开关**：无硬件时不会默认生成合成 IQ，界面直接呈现未连接空状态。

## 应用图标

图标资源位于 `assets/`：

- `assets/icon.png` — 256x256 主图标（Linux 标题栏 / 任务栏）
- `assets/icon.ico` — Windows 多尺寸图标（16/32/48/256）
- `assets/icon.svg` — 矢量版
- `assets/generate_icon.py` — 图标生成脚本（修改设计后重新生成：`python3 assets/generate_icon.py`）

配色：米白 `#F5F3EF` / 蓝灰 `#5B7B8C` / 橙 `#C4845C`（日式低饱和）。

## 打包为独立可执行文件（PyInstaller）

配置文件：`MBDSDR.spec`（onedir 模式，`--windowed` 无控制台，内嵌图标）。

- Windows：双击 `build_windows.bat`
- macOS：`./build_macos.sh` → 产出 `dist/MBDSDR.app`（`COLLECT` 的 `dist/MBDSDR/` 同时保留）
- Linux：`./build_linux.sh`

打包产物输出在 `dist/MBDSDR/`，其中 `MBDSDR.exe`（Windows）或 `MBDSDR`（Linux）即为可执行程序；
macOS 为 `dist/MBDSDR.app`（bundle id `app.mbdsdr.desktop`，图标 `assets/icon.icns`）。

macOS 端 2026-12-18 实测（macOS 27.2 arm64、Python 3.14、PySide6 6.12.1、PyInstaller 6.22.3）：
`MBDSDR.spec` 的 Windows 版本资源改为仅 Windows 导入；macOS 下包内数据走
`Contents/Resources/mbdsdr_ai/`（`VERSION`/locale/data/web 齐全）；
`MBDSDR.app` 可启动并常驻，界面字体回退到系统 `PingFang SC`，启动日志无缺 DLL /
缺 `pkg_resources` 误报。真实 SDR 硬件、音频出声与菜单交互仍待真机手测。

## 导出头显观测包

「文件 → 导出头显观测包...」把一份 `*.observation.json` 导出成 PICO 头显可读的
`mbdsdr.spatial/1` 离线包（`bundle.json`；可选音频由 CLI 的 `--audio-out` 生成）。

- 实现与 `scripts/export_spatial_bundle.py` **同一份**：桌面只做壳（选档案/输出目录），
  不重写星表、频谱与解调逻辑。
- 口径：头显只读离线包，**不含实时接收**；失败时弹 CLI 的原始报错，不谎报已导出。
- 默认输出到档案同级 `<档案名>_spatial/`。

## 观星指数（星象仪顶部按钮）

星象仪顶部「今夜」右邻的「观星指数」按钮：点一下按**当前站址**后台取云量、
并用本地历表算采样时刻的月光，给出 0–100 的指数与档位（如 `79.4/100 良好`）。

- 口径：云量为主、月光最多扣 35%，是**本项目经验权重**，不对应外部产品算法，
  也不是科学评分；只代表采样时刻，不外推整夜。
- 诚实分支：未设站址 → 直接「未知（未设置站址，不按别处云量给分）」；
  没云量 → 不给分并写明原因；缺月光 → 只按云量计分并标注「未计入月光」。
- 不自动联网：只有点按钮才取数；站址变更后旧指数立刻作废。
- 跨站点复用 15 分钟快照前先验站址（`snapshot_station_matches`），
  别站的云量不会写成你头顶的天空。

## 未完成录音提示（M5）

启动后约 1.5 s 扫一次录音目录（只扫当前目录，不递归）：

- sidecar 显式 `complete: false`（录制中止）与 `*.part/*.partial/*.tmp` 残片
  会被列出来，工具栏右侧出现「未完成录音 N」+ 状态栏提示；没有则不出现。
- 点击只**只读展示**原因，另给「打开录音目录」；**不会自动删除或修改文件**。
- 中止的录音仍可回放（回放前会提示是半成品）；确认不要的请自行在目录里删除。

## 录音库（M4）

工具栏「录音库」打开列表：文件 / 开始时间 / 时长 / 大小 / 状态 / 说明。

- 每次打开或点「刷新 / 核对磁盘」都会把磁盘与索引对齐：新录音纳入、
  丢文件标「文件不存在」；只写索引与留痕，**不移动/不删除录音**。
- 「回放到主窗口」把选中条目交给主窗口同一套回放链（与「回放」文件框同源）。
- 「移入回收站」只把文件移到录音目录的 `_trash/`，**不是物理删除**；
  文件已不存在时只把索引标记为已回收。
- 空目录、目录不存在、文件丢失都会把按钮置灰并写明原因，不显示假条目。

## 多设备网关（手机/头显配对）

「文件 → 多设备网关（配对）...」打开：

- 监听地址默认 `127.0.0.1`；下拉只列本机私有 IPv4，选到私有地址才允许局域网
  接入（公网/通配地址不会出现）。端口可改，0 表示随机。
- 启动后显示 6 位配对码：第二台手机（镜头/目镜/手持）或头显用它换 token。
  可轮换配对码（旧码立即失效，已配对设备不受影响）或复制。
- 名册每 2 s 刷新（角色/设备名/最近心跳）；关闭窗口会停止网关。
- 端点：`/health`、`/pair`、`/roster`、`/panorama`、`/passes`、`/status`、
  `/spectrum`、`/poses`、`/fuse`，以及仅镜头/目镜可用的 `POST /pose`。
  **没有任何写硬件/改站址端点**。
- `/status`（`mbdsdr.desktop-status/1`）：站址 + SDR 段 + `missing`；
  SDR 段明确 `dongle_probed=false`——只报「配置了 rtl_tcp 地址/租约状态」，
  不假装知道 dongle 正在收；未接入 provider 时 503，provider 失败 500。
- `/spectrum`（`mbdsdr.spectrum-snapshot/1`）：桌面 SDR 正在出帧时给**一帧**
  只读幅度谱快照（中心/采样率/bin/峰值/噪声底/帧龄）；`readonly=true`、
  `realtime=false`，不是流；未连接/已停止时 503「没有可读的频谱帧」，
  不拿示例谱或旧谱冒充。断开即清空，头显只能看快照、不能调谐。
  对话框「频谱快照」一行同步显示「SDR 在收（帧龄/bbin）／无帧→503／未接入」。
- SDR 一次性授权（M4.2 协议层）：CLI 以 `--rtl-tcp HOST:PORT` 启动网关后，
  头显可 `POST /sdr/lease` 申请**独占**租约（默认 300 s，可续租），
  `GET /sdr/lease` 查「谁占着/到何时」，`POST /sdr/release` 由持有者释放。
  新客户端使用 `/sdr/lease/v2` 与 `/sdr/release/v2`：新会话不接管已有租约，
  续租必须带匹配的 `renew_lease_id`，释放必须带匹配的 `lease_id`；旧 ID
  返回 `sdr_lease_stale`，不会误释放新租约。v2 可凭匹配 ID 升级 v1 租约，
  v1 不得续租或释放 v2 租约。v1 路由保持兼容。
  非 `headset` 角色 403；已有有效租约 409；桌面自报占用（或状态读不到）503。
  网关**不启动 rtl_tcp、不碰 dongle**，只维护授权；桌面/头显同时占用被拒。
  对话框已提供「rtl_tcp」输入与「桌面自报占用 SDR」勾选，状态行实时显示
  空闲/谁占用/剩余秒数；CLI 也可用 `--rtl-tcp HOST:PORT` 开启。
- `/panorama` 复用与 AI 工具同一份 `build_panorama`，每次都取主窗当前站址
  （GNSS/手填都生效）；缺测列在 `missing`，不按晴天/平静假设。
  默认只读 15 分钟内缓存，"允许现采"需手动勾选。
- 「TLE 文件」选一个本地 TLE 文本后启用离线 `/passes`（SGP4 现算，
  每次请求取当前站址）；留空则 `/passes` 回 503，不拿假过境顶替。
- 「融合位姿」把镜头+目镜两条位姿喂 `fuse_poses` 显示加权结果；
  「目镜识别」单列星名/HIP/角距（只来自目镜角色）。
- 未设站址仍可启动，但 `/panorama`/`/passes` 会回 500，窗口状态栏持续提示先设观测位置。

## 快捷键

- `Ctrl+Shift+O` 连接设备 / `Ctrl+D` 断开 / `Ctrl+M` 模拟模式
- `Ctrl+R` 录音开关 / `Ctrl+Q` 退出 / `F11` 全屏
