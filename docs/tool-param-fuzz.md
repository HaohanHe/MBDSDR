# 工具参数鲁棒性账本（P14 模糊测试）

- 覆盖：**430** 个一类工具，共 **4276** 次对抗调用
- 单次调用上限：常规 **10s**；长输入压力用例放宽到 **60s**（超预算才算挂死）；单用例 commit 增长闸 **1536MB**（超闸即判内存炸弹并中止）
- 环境：`MBDSDR_NO_HW=1` + `MBDSDR_OFFLINE=1` + `MBDSDR_NULL_AUDIO=1` + offscreen
- 结论：通过 4276 / 崩溃（异常逃逸）0 / 挂死 0 / 内存炸弹 0 / 静默接受 0 / 未结构化失败 0 / handler 内部异常（已兜底）0 / 长输入吞吐慢 0

判定只看三条：①异常不逃逸；②单次不超时；③失败有码有原因，且非法值不得被当成合法值静默执行。

> `HANDLED` = handler 抛出异常但被注册表兜住，返回 `exception:<类型>` 码与中文原因；按「异常逃逸」口径不算崩溃，但仍记在账上便于逐个收紧。

复跑：`python scripts/tool_param_fuzz.py`（`--only <工具>` 单跑，`--limit N` 抽样）。全量按 `--offset/--limit` 分块跑（每块独立进程，避免线程/内存累积），再用 `--render` 合并明细；超时项逐个隔离复测，后给的明细覆盖同 `(tool, case)` 的前值。

## 共享校验（不是逐个工具各修一遍）

- 共享校验 ①：`validate_arguments` 拒绝非有限数值（NaN/±Inf）——数字参数与 `"NaN"`/`"inf"` 字符串强转路径都在此收口。
- 共享校验 ②：`validate_arguments` 拒绝绝对值 > 1e15 的数值（1e300 这类 物理上不可能的极大值不再进入 handler 触发 OverflowError/内存爆炸）。
- 共享校验 ③：`validate_arguments` 对整数参数先做有限性检查，避免 `int(NaN)`/`int(Inf)` 在注册表层抛 ValueError/OverflowError（原为真·异常逃逸）。
- 共享校验 ④：语义不可为负的参数（sample_rate/bandwidth/duration/count/frequency 等）统一拒绝负值；offset/doppler/gain/经纬度等允许负值的参数不在此列。
- 共享校验 ⑤：`sample_rate`/`sample_rate_hz` 为 0 视为非法（后续除零/空 IQ 的直接来源）。
- 共享校验 ⑥：失败结果必须带错误码；注册表对无码失败统一补 `handler_error`。
- 共享校验 ⑦：速率/频率/时长类参数（含 `rate`/`slot_s`/`decimation`）的极小正值（<1e-9）一律拒绝——`1e-300` 的 slot 会把槽数算到爆炸（fhss_hop_track 实测挂死）。
- 共享校验 ⑧：必填数字数组非空、元素类型与 schema 一致且有限；整数数组拒浮点，避免 bytes()/索引运算在 handler 内抛 TypeError。
- 共享校验 ⑨：负数语义扩展到 `rate`/`decimation`/`max_iter`/`limit`/`last_n`/`order`/`fft`/`slot` 等，slice 负索引与负迭代次数不再进 handler。
- 回归锁：`tests/test_tool_param_fuzz_guard.py` 固定 NaN/Inf/负数采样率/1e300/NaN 数组元素等典型「静默接受」案例。
- 内存炸弹收口（2026-11-05 事故）：`feldhell_decode`/`psk31_decode`/`rtty_decode` 的波形从 Python float 列表改为 `array('d')`，FeldHell 包络与 RTTY 4 路正交能量改为流式累加；4000 字符实测 RSS feldhell 480MB / psk31 231MB / rtty 168MB（优化前 2000 字符 feldhell 已 1.1GB、4000 字符被 2.5GB 监控强杀）。文本往返上限同步收紧到 4000 字符并写入工具 schema 描述，超限秒回 `param_out_of_range`。模糊测试本身新增单用例内存闸（默认 1536MB）与长输入分档串行，逐档打印峰值内存。
- 显式 IQ 入参（2026-12-11）：`signal_extract_features`/`signal_identify_modulation` 先把实数列表按 I/Q 交替转复数，再用 `fftshift(fft)`——旧实现把 complex128 送进 `rfft` 必抛 TypeError，空/单点数组抛 ValueError，显式 IQ 这条路径从未成功过。样本数下限写进 schema（`minItems`），显式传了但不可用时结构化拒绝，不再静默回退演示/设备数据冒充分析结果。
- 读文件类失败改稳定码（2026-12-11）：`iq_manifest_audit`/`code_read_file` 的越界、不存在、非 UTF-8、超长路径、嵌入 NUL 统一映射为 `file_missing`/`forbidden`/`unreadable`/`bad_path`，不再让异常逃逸成 `exception:UnicodeDecodeError` 这类无法区分「已兜底」与「真崩溃」的码。
- 状态冲突结构化（2026-12-11）：`workflow_record_start` 重复开始返回 `session_active` 而不是抛 RuntimeError。
- 内部 API 不吃多余键（2026-12-11）：`memory_write/search`、`scheduler_add`、`evolution_propose`、`pose_update_imu/gps` 不再 `**args` 直灌，模型多带一个键不再变成 `TypeError: unexpected keyword argument`。
- 网络/路径边界校验（2026-12-11）：`ntrip_connect` 的 host 必须是 ASCII 域名/IP、mountpoint 不得含控制字符（idna 编码与 HTTP 请求行注入）；`i18n.load_catalog` 只接受 BCP-47 形态语言码，`list_tools(language=../../etc/passwd)` 不再穿目录。
- 计数/维度参数写界（2026-12-11）：`lro_od_demo.n_observations`、`fy3_hrpt_decode.img_width`、`fft_filter.n`、`downchannelize.baseband_sr/channel_sr` 补 `minimum`（0/负数是空数组 IndexError 与 reshape 负维度的来源）。
- LRPT Viterbi 向量化（2026-12-11）：ACS 改为按目标状态向量化，5 万符号 24.9s→0.6s 且逐位相同（`tests/satdump_test.py` BER 用例 + 新旧对拍 13 组 diff=0），`lrpt_decode_full` 的长输入不再判 SLOW。

## 非通过项分布（按用例，0 条）

| 对抗用例 | 缺陷数 | 说明 |
| --- | --- | --- |

## 非通过项逐项（0 条）

| 工具 | 用例 | 类别 | 证据 |
| --- | --- | --- | --- |
| — | — | — | 无（全部通过） |

## 一类工具里缺陷最多的前 20 个

| 工具 | 缺陷数 |
| --- | --- |
| — | 0 |
