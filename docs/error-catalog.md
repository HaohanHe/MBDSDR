# 错误目录（面向用户失败话术的单一来源）

本表由 `mbdsdr_ai/error_catalog.py` 生成并镜像。**代码取文案，文档只读**：
任何面向用户的失败文案都必须来自本表，禁止在工具、接入层、录制库、TLE、
AI 层各自拼中文。守卫测试 `tests/test_error_catalog_guard.py` 校验两边不漂移。

## 1. 读表约定

- **错误码**：稳定 ASCII 标识；日志、审计、测试只认码，文案改版不改码。
- **用户看到的一句话**：完整句子，可含占位符；缺失占位符保留原样。
- **下一步建议**：用户/模型可直接执行的动作，必须与「可否重试」一致。
- **可否重试**：指*同一条件下*再试一次是否有意义。不可重试的条目，任何层
  都不得建议直接重试，只能建议改变输入/环境或换方法。
- **动态家族**：仅 `exception:<原始异常类型>`（工具/handler 抛出）与
  `playback_<底层码>`（回放打开失败）两组；表中各占一行，守卫按前缀放行。

## 2. 分层

| 层 | 说明 | 典型模块 |
|---|---|---|
| `tool` | 工具层（ToolRegistry / Agent 工具面） | tool_registry.py / sdr_tools.py / agent.py |
| `decode` | 解码层（decode_router / 专用解码器） | decode_router.py / gk2a_lrit.py / rds_lite.py |
| `access` | 接入层（SDR 后端 / 安全门 / 客户端） | sdr_backend.py / rtltcp_client.py / spyserver_client.py / core/ |
| `recorder` | 录制与回放层（recorder / playback / recording_library） | recorder.py / playback.py / recording_library.py |
| `tle` | TLE 层（tle_fetch / 缓存 / 新鲜度） | tle_fetch.py |
| `ai` | AI 层（model_manager / agent 并发） | model_manager.py / agent.py |
| `ui` | 界面/展示层（error_handler） | error_handler.py |
| `common` | 通用（缺上下文兜底） | tool_registry.py / sdr_tools.py / rtltcp_client.py |

## 3. 错误码表

| 错误码 | 层 | 含义 | 用户看到的一句话 | 下一步建议 | 可重试 |
|---|---|---|---|---|---|
| `NEED_HW` | tool | 需要真实硬件 | 本操作需要真实硬件（{detail}），当前为无硬件/离线环境。 | 接入对应设备后重试；无硬件时改用只读/模拟能力并明确标注。 | 否 |
| `capability_unknown` | tool | 设备能力未知 | 设备能力未声明，无法判断是否支持 {capability}。 | 改用已声明能力的设备，或先探测能力再重试。 | 否 |
| `compose_failed` | tool | 报文组装失败 | 报文组装失败：{detail} | 检查输入字段后重试。 | 否 |
| `device_unavailable` | tool | 设备不可用 | 设备不可用（{detail}）。 | 检查连接与驱动，或换一个可用设备。 | 否 |
| `empty_result_without_reason` | tool | 成功但无内容且无原因 | 工具 '{tool}' 返回了空结果且未提供原因（已按失败处理）。 | 检查输入是否为空/过短，或改用能给出诚实空态原因的工具。 | 否 |
| `empty_signal` | tool | 输入信号为空 | 输入信号为空（样本数为 0）；未执行。 | 提供非空采样后重试。 | 否 |
| `empty_taps` | tool | 滤波抽头为空 | 滤波器抽头为空（taps 列表长度为 0）；未执行。 | 提供至少一个非零抽头后重试。 | 否 |
| `exception` | tool | handler 抛异常（exception:<类型>） | 工具 '{tool}' 调用异常（{exc_type}）：{detail} | 同类参数重试不超过 2 次；仍失败则换方法或向用户说明已失败。 | 是 |

| `gimbal_stop_failed` | tool | 云台停止失败 | 云台停止指令未执行（{detail}）。 | 确认云台后端可用后重试。 | 是 |
| `handler_error` | tool | handler 返回失败 | 工具 '{tool}' 执行失败：{detail} | 按报错修正参数或换工具；不要把失败当成已执行。 | 否 |
| `invalid_arguments` | tool | 参数内容不合法 | 工具 '{tool}' 参数不合法：{detail} | 按参数说明修正后重试；detail 已列出具体参数名与允许范围。 | 否 |
| `invalid_arguments_type` | tool | 调用参数不是 JSON 对象 | 工具 '{tool}' 的调用参数必须是 JSON 对象，收到 {actual}；未执行该工具。 | 重新生成键值对形式的 JSON 对象（参数名作键、数值作值，单位按参数说明）；不要传数组、字符串或裸标量。 | 否 |
| `invalid_json_arguments` | tool | 工具调用参数 JSON 非法 | 工具 '{tool}' 的参数不是合法 JSON，未执行。收到原文（前 200 字符）：{preview} | 重新生成完整、闭合的 JSON 对象参数；不要截断字符串，不要用单引号/尾逗号/Python 字面量。 | 否 |
| `invalid_rs_shape` | tool | RS 矩阵形状错误 | 参数 '{param}' 的形状不符合要求：{detail} | 按说明传入二维 RS 矩阵后重试。 | 否 |
| `missing_required_params` | tool | 缺少必填参数 | 工具 '{tool}' 缺少必填参数：{missing}；各项允许范围见 {hints} | 按上面的参数说明补齐必填项后重试；可选参数不确定时省略即可，不要编造取值。 | 否 |
| `no_rssi` | tool | 未采到 RSSI | 本次扫描没有采到任何 RSSI 样本。 | 检查 SDR 连接与增益后重试。 | 是 |
| `not_connected` | tool | 未连接设备 | 尚未连接设备，无法执行 {action}。 | 先调用连接工具，连接成功后再执行。 | 否 |
| `offline_or_api_error` | tool | 联网接口失败或离线 | 联网接口未返回数据（{detail}）。 | 联网后重试；离线时改用本地数据并标注来源。 | 否 |
| `param_not_in_enum` | tool | 参数不在允许取值内 | 参数 '{param}' 的取值 {value} 不在允许取值 {allowed} 中；未执行该工具。 | 从允许取值中选一个后重试；不要编造枚举值。 | 否 |
| `param_out_of_range` | tool | 参数越界 | 参数 '{param}' 超出允许范围（{detail}）；未执行该工具。 | 把参数改到允许范围内后重试。 | 否 |
| `param_type_mismatch` | tool | 参数类型不符 | 参数 '{param}' 需要 {expected}，收到 {actual}；未执行该工具。 | 按参数类型修正后重试。 | 否 |
| `recording_not_found` | tool | 录像或模板不存在 | 记录/模板 '{name}' 不存在。 | 用列表工具确认名称后重试。 | 否 |
| `subagent_not_found` | tool | 子代理不存在 | 子代理 '{name}' 不存在或已结束。 | 先创建/列出子代理，再用其 ID 调用。 | 否 |
| `station_config_unreadable` | tool | 地面站配置存在但读不出来 | 地面站配置读取失败：{detail}。请修复 {origin}，或在参数中传入地面站坐标。 | 在「设置」页「卫星与多普勒」核对「观测地点纬度」「观测地点经度」是否为合法数字；配置文件损坏就修好 JSON 后重填，或直接在参数里传 observer_lat/observer_lon。 | 否 |
| `tool_timeout` | tool | 工具执行超时 | 工具 '{tool}' 执行超时（{timeout_s} 秒），已中止。 | 检查硬件是否响应；若工具本身耗时长，可增大超时或分步操作。 | 是 |
| `parallel_exec_error` | tool | 并发执行核自身异常（Sprint 5 并行工具面） | 工具并发执行异常: {detail}；该轮结果按失败处理，未伪装成功。 | 这是执行核内部异常，不是参数问题：不要原样重试；记录原始异常类型与上下文，改用串行执行并排查 _exec_one_tool。 | 否 |
| `tool_not_found` | tool | 工具名未注册 | 工具 '{tool}' 不存在。可用工具：{available} | 用 list_tools 查看全部工具名或按类别检索；确认名称拼写与前缀（如 sdr_/vna_）后重试。 | 否 |
| `tool_unavailable` | tool | 工具存在但当前不可用 | 工具 '{tool}' 当前不可用（设备未连接或功能未启用）。 | 先调用连接/枚举工具（如 sdr_list_devices → sdr_connect，或 vna_connect）；无硬件时改用返回诚实空态的只读工具，不要虚构数据。 | 否 |
| `unknown_tool` | tool | 工具名未知 | 未知工具 '{tool}'。 | 用 list_tools 确认工具名后重试。 | 否 |
| `workflow_executor_missing` | tool | 工作流执行器未接线 | 工作流执行器未设置，无法执行工具步骤。 | 先调用 set_tool_executor() 完成接线。 | 否 |
| `bad_hex` | decode | 十六进制输入非法 | 十六进制输入不合法：{detail} | 确认只含 0-9/a-f 且长度为偶数后重试。 | 否 |
| `crc_failed` | decode | 校验失败 | {mode} 校验失败（CRC/FCS）：{detail} | 确认信号质量与调制参数后重试。 | 否 |
| `decode_error` | decode | 解码失败 | 解码失败：{detail} | 检查样本完整性与参数；同一输入原样重试无用。 | 否 |
| `decode_failed` | decode | 无线电解码失败 | 解码失败（{detail}）；可能是信号质量不足。 | 改善天线/增益/频率后重试。 | 是 |
| `doppler_failed` | decode | 多普勒补偿失败 | 多普勒补偿计算失败：{detail} | 确认 TLE、时刻与频点有效后重试。 | 是 |
| `empty_input` | decode | 输入为空 | 输入为空：{detail} | 提供非空输入后重试。 | 否 |
| `insufficient_samples` | decode | 输入样本不足一帧 | {mode} 输入太短：{rule} 需要 ≥ {required} 样本，实际 {actual}。 | 补足至少一帧的采样后重试（样本长度不足，不是解码失败）。 | 否 |
| `invalid_input` | decode | 输入或参数非法 | 输入或参数不合法：{detail} | 按错误信息修正参数或换用合规输入后重试。 | 否 |
| `invalid_vcdu` | decode | VCDU 帧非法 | VCDU 帧校验/长度不合法：{detail} | 确认输入为完整 CADU/VCDU 帧后重试。 | 否 |
| `invalid_wav` | decode | WAV 不可解析 | WAV 无法作为单声道音频读取：{detail} | 换用 16-bit PCM 单声道 WAV，或修复容器后重试。 | 否 |
| `meta_failed` | decode | 云图元数据获取失败 | 元数据获取失败：{detail} | 检查产品编号后重试。 | 否 |
| `missing_dependency` | decode | 缺少内置依赖模块 | 缺少内置依赖模块 {module}（实现文件 {impl} 不可导入）。 | 安装/恢复该依赖模块后重试。 | 否 |
| `missing_iq` | decode | 缺少 IQ 输入 | 缺少 iq_base64 输入，无法解调。 | 提供 iq_base64 后重试。 | 否 |
| `missing_sample` | decode | 缺少输入样本 | 输入样本不存在或为空：{path}（这是缺样本，不是解码失败）。 | 先录制或指定存在的样本文件后重试。 | 否 |
| `no_frame_recovered` | decode | 未能恢复完整帧 | {mode} 未能恢复完整帧：{detail} | 补足样本或改善信噪比后重试。 | 否 |
| `not_implemented` | decode | 能力未接线 | {mode} 的通用入口未接线（实现文件 {impl}）。 | 改用已接线入口或外部工具；不要宣称已完成解码。 | 否 |
| `nothing_detected` | decode | 空结果（无信号） | {mode} 输入没有信号能量（静音/全零）：空结果，未检测到帧。 | 空结果不是解码失败：确认频点、天线与增益后重新录制，或换一段含信号的录音。 | 否 |
| `ogn_decode_failed` | decode | OGN 报文解码失败 | OGN 报文解码失败：{detail} | 检查信号质量与增益后重试。 | 是 |
| `preamble_not_found` | decode | 未找到前导 | {mode} 未找到前导/同步模板：{detail} | 这是「有信号但输入约定不满足」，不是没有信号：确认解调方式（AM/NFM/音频）与协议前导（如 ACARS 需 SYN,SYN,SOH）后重新采集。 | 否 |
| `signal_present_no_frame` | decode | 有信号但未解出 | {mode} 输入有信号能量，但解出 0 帧：调制/前导与本模式不符，或解码器未锁定。 | 这是「有信号但没解出」，既不是空结果也不是成功：先在「控制」页签核对调制方式、频偏与采样率，再确认协议前导（如 ACARS 需 SYN,SYN,SOH）后重试。 | 否 |
| `sample_rate_mismatch` | decode | 采样率不满足整数倍约束 | {mode} 要求 {rule}，收到 fs={actual} Hz（按当前采样率取整为 sps={sps}，拒绝静默取整）。 | 按解码器要求的整数倍采样率重新录制或重采样后重试。 | 否 |
| `schedule_failed` | decode | 云图排程失败 | 排程失败：{detail} | 检查时间与卫星参数后重试。 | 否 |
| `truncated_frame` | decode | 帧被截断 | {mode} 帧被截断：{detail} | 延长采集时长后重试。 | 否 |
| `unknown_device` | decode | 未知设备 | 未知设备 '{device}'。 | 从支持的设备列表中选择后重试。 | 否 |
| `unknown_device_type` | decode | 未知设备类型 | 未知设备类型 '{device}'。 | 从支持的设备类型中选择后重试。 | 否 |
| `unknown_mode` | decode | 未知数字模式 | 未知数字模式 '{mode}'；可用模式：{available} | 从可用模式中选择后重试。 | 否 |
| `unsupported_format` | decode | 输入格式不支持 | {mode} 需要 {allowed}，收到 {actual}。 | 换用支持的格式，或先转换文件后重试。 | 否 |
| `bad_arguments` | access | 客户端参数校验失败 | 参数校验失败：{detail} | 按参数说明修正后重试。 | 否 |
| `bad_command` | access | 指令不合法 | 指令不合法：{detail} | 从支持的指令列表中选择后重试。 | 否 |
| `bad_config` | access | 配置不合法 | 配置不合法：{detail} | 修正配置项后重试。 | 否 |
| `bad_json` | access | JSON 解析失败 | JSON 解析失败：{detail} | 确认输入为合法 JSON 后重试。 | 否 |
| `bad_payload` | access | 请求体不是 JSON 对象 | 桥接请求体不是 JSON 对象。 | 以 JSON 对象（键值对）提交参数后重试。 | 是 |
| `bad_token` | access | token 校验失败 | 一次性 token 校验失败（缺失、过期或已消费）。 | 刷新页面重新获取一次性 token 后重试，不要复用旧 token。 | 否 |
| `config_not_found` | access | 配置文件不存在 | 配置文件不存在：{detail} | 先创建配置或确认路径后重试。 | 否 |
| `confirm_disabled` | access | 确认通道被禁用（只读模式） | 确认通道已禁用（只读模式）：{detail} | 需要执行写操作时由宿主启用确认通道（MBDSDR_BRIDGE_CONFIRM）后重试。 | 否 |
| `confirm_rejected` | access | 确认请求被拒绝 | 确认请求被拒绝：{detail} | 等当前确认过期或完成后再提交同一操作。 | 是 |
| `decoder_not_available` | access | 解码器不可用 | 解码器不可用：{detail} | 安装对应解码依赖后重试。 | 否 |
| `decoder_not_streamable` | access | 解码器没有流式入口 | {mode} 只有文件级解码，没有流式 IQ 入口。 | 改用文件级入口：--decode-file <文件> --mode {mode}；流式 start_decoder 仅支持 adsb/rds。 | 否 |
| `denied_by_policy` | access | 策略拒绝执行 | denied_by_policy：策略拒绝执行 {tool}（规则集不可被 armed 覆盖）。 | 换用允许的工具或修改策略；不要重复尝试同一个被拒调用。 | 否 |
| `device_busy` | access | 设备被占用 | 设备被其它进程占用：{detail} | 关闭占用进程后重试；不要并发打开同一设备。 | 是 |
| `device_not_found` | access | 找不到设备 | 找不到 SDR 设备：{detail} | 检查 USB/驱动后重新枚举。 | 否 |
| `device_session_locked` | tool | 设备会话进行中，写参数被冻结 | 设备会话进行中（{detail}），本次写操作未下发；采样率/增益/PPM/带宽保持会话生效值。 | 先在「设备」面板断开（结束会话）再改参数；会话期间不要并发下发写操作，也不要绕过面板直接写后端。 | 是 |
| `dist_missing` | access | 前端构建产物缺失 | 前端构建产物缺失：{detail} | 运行 cd web/product && python run_all.py 生成 dist 后刷新页面。 | 是 |
| `doppler_compensation_failed` | access | 接收链多普勒补偿失败（预测不可用） | 多普勒补偿失败：{detail}。本块音频已跳过，未按 0 补偿。 | 检查卫星目标/TLE 是否有效、本站位置是否已设置；修复后重开补偿。 | 是 |
| `driver_not_found` | access | 找不到 SDR 驱动 | 找不到 SDR 驱动：{detail} | 安装驱动/DLL 后重启程序。 | 否 |
| `export_path_out_of_root` | access | 导出路径越界 | 导出路径越界，拒绝写入：{detail} | 把路径改到允许根目录内，或先设置 MBDSDR_EXPORT_ROOT。 | 否 |
| `forbidden` | access | 跨源/同源校验拒绝 | 请求被拒绝（同源校验未通过）：{detail} | 从宿主注入的本地页面发起请求，不要跨源调用桥接接口。 | 否 |
| `frequency_out_of_range` | access | 频率超出范围 | 频率 {freq} Hz 超出设备范围：{detail} | 改用设备可调范围内的频率。 | 否 |
| `hook_vetoed` | tool | 工具调用被 Hooks 否决 | 工具「{tool}」的调用被 Hooks 否决（{reason}），未执行。 | 检查 agent.pre_tool_use 的进程内钩子与 ~/.mbdsdr/hooks.json 规则，调整或关闭对应 hook 后再调用；改规则前不要原样重复同一被否决调用。 | 否 |
| `identity_mismatch` | access | 站点身份不匹配 | 站点身份不匹配：{detail} | 确认站点 ID 与数据库一致后重试。 | 否 |
| `internal_error` | access | 内部异常 | 内部错误（{exc_type}）：{detail} | 重试一次；仍失败请收集日志（含异常类型与上下文）反馈开发者。 | 是 |
| `invalid_argument` | access | 参数校验失败 | 参数校验失败：{detail} | 按参数说明修正后重试（本库不做静默钳位）。 | 否 |
| `manual_gate_required` | access | 需要外部确认 | 未执行 {tool}：缺少外部确认（{reason}）。模型自报的 arm_manual 不构成确认。 | 由真人经外部确认通道签发一次性 confirm_token 后重试；token 有有效期且只能消费一次。 | 否 |
| `manual_gate_unavailable` | access | 宿主未接确认通道 | 本宿主未接确认通道，写操作无法确认执行。 | 在支持确认通道的宿主里发起写操作；本宿主保持只读。 | 否 |
| `no_audio_output` | access | 没有可用音频输出 | 没有可用音频输出设备：{detail} | 检查系统音频设备后重试。 | 否 |
| `no_downlink_known` | access | 无已知下行频点 | 没有该卫星的已知下行频点：{detail} | 先补全频点库或显式指定频率。 | 否 |
| `no_pass` | access | 当前无过境 | 当前时间窗内没有可用过境：{detail} | 扩大时间窗或换卫星后重试。 | 否 |
| `not_available` | access | 能力不可用 | 能力不可用：{detail} | 接入所需后端后重试。 | 否 |
| `ptt_not_on` | access | PTT 未打开 | PTT 未打开，发射未执行。 | 确认 PTT 控制可用后再发射。 | 否 |
| `sample_rate_not_supported` | access | 采样率不支持 | 设备不支持采样率 {rate} Hz：{detail} | 改用设备支持的采样率。 | 否 |
| `sdr_error` | access | SDR 通用错误 | SDR 错误：{detail} | 按错误详情处理；必要时重启程序。 | 否 |
| `sdr_frequency_out_of_range` | access | 请求频率超出当前设备实际可调范围 | 当前{front_end}可调范围 {range_mhz} MHz，无法调谐到 {requested_mhz} MHz；未向硬件下发该请求。 | 改选范围内的频率；若必须收该频段，需换用覆盖它的前端（本机 FC0012 类 tuner 的上限实测约 948.5 MHz）。 | 否 |
| `sdr_set_agc_failed` | access | 设置 AGC 失败 | 设置 AGC 失败（{detail}），已回滚到原 AGC 状态。 | 确认设备支持 AGC 开关后重试；各后端是否支持 AGC 见 docs/backend-capability-matrix.md。 | 是 |
| `sdr_set_bandwidth_failed` | access | 设置带宽失败 | 设置带宽失败（{detail}），已回滚到原带宽。 | 确认带宽被设备支持后重试。 | 是 |
| `sdr_set_frequency_failed` | access | 设置频率失败 | 设置频率失败（{detail}），已回滚到原频率。 | 确认频率在设备可调范围内后重试。 | 是 |
| `sdr_set_gain_failed` | access | 设置增益失败 | 设置增益失败（{detail}），已回滚到原增益。 | 确认增益在设备范围内后重试；各后端的增益区间见 docs/backend-capability-matrix.md。 | 是 |
| `sdr_set_sample_rate_failed` | access | 设置采样率失败 | 设置采样率失败（{detail}），已回滚到原采样率。 | 确认采样率被设备支持后重试；各后端的采样率区间见 docs/backend-capability-matrix.md。 | 是 |
| `spill_write_failed` | access | 溢出数据落盘失败 | 大字段落盘失败：{detail} | 检查磁盘/临时目录后重试。 | 是 |
| `station_untrusted` | access | 站点不在可信列表 | 站点不在可信列表（{detail}）。 | 先把该站点加入可信列表，或换用可信站点。 | 否 |
| `unknown_command` | access | 未知指令 | 未知指令 '{detail}'。 | 从支持的指令列表中选择。 | 否 |
| `unknown_method` | access | 未知桥接方法 | 未知桥接方法：{detail} | 只调用 manifest 里列出的桥接方法名。 | 否 |
| `unknown_server` | access | 未知服务器 | 未知服务器 '{detail}'。 | 从已配置服务器列表中选择。 | 否 |
| `unsupported` | access | 不支持的操作 | 不支持的操作：{detail} | 改用受支持的操作。 | 否 |
| `usb_disconnected` | access | USB 已断开 | USB 设备已断开：{detail} | 重新插拔设备并重新连接。 | 是 |
| `usb_probe_failed` | access | USB 物理在位探针调用失败 | USB 物理在位探针调用失败：{detail} | 拔插一次设备或重启程序后看状态行是否恢复；持续失败时拔插只能按枚举判断（可能把「被占用」误报成「已拔出」），请把诊断页日志反馈开发者。 | 是 |
| `usb_permission` | access | USB 权限不足 | 没有权限打开 SDR 设备：{detail} | Linux 装 udev 规则（sudo cp rtl-sdr.rules /etc/udev/rules.d/）并重插设备；Windows 用 Zadig 给 RTL2838 装 WinUSB 驱动。 | 否 |
| `buffer_overflow` | access | 环形缓冲积压丢样 | 环形缓冲积压接近上限，旧样本被覆盖：{detail} | 降低采样率或减少订阅者，让读侧跟上；积压不降时会持续丢样。 | 否 |
| `link_half_open` | access | 链路半开 | 链路半开（连接仍在但没有 IQ 数据）：{detail} | 确认对端仍在采数、网络未丢包；连续两倍心跳仍无数据会自动断开，届时重新连接。 | 是 |
| `link_refused` | access | 远端拒绝连接 | 远端 SDR 拒绝连接：{detail} | 确认 rtl_tcp/SpyServer 服务已启动、地址与端口正确后重试。 | 否 |
| `link_reset` | access | 链路被对端重置 | 远端重置了连接：{detail} | 确认服务端未重启/未踢出本机后重新连接。 | 是 |
| `link_timeout` | access | 链路超时（连接/握手） | 与远端 SDR 的连接超时：{detail} | 检查网络、防火墙与对端服务是否在监听；对端无响应时不要反复立即重试。 | 是 |
| `already_exists` | recorder | 同名文件已存在，拒绝覆盖 | 同名文件已存在，拒绝覆盖：{detail} | 换一个文件名/路径，或显式指定 overwrite=True 再录制。 | 是 |
| `bad_field` | recorder | 字段不合法 | 录音库字段不合法：{detail}；只允许字段说明里列出的字段 | 按字段说明改用允许的字段名后重试。 | 否 |
| `bad_param` | recorder | 参数不合法（录音库） | 录音库参数不合法：{detail}；允许范围见该参数说明 | 修正参数取值后重试。 | 否 |
| `bad_parameter` | recorder | 参数不合法 | 发射/回放参数不合法：{detail}；具体参数名与允许范围见 detail | 按参数说明修正取值后重试。 | 否 |
| `corrupt` | recorder | 文件损坏 | 文件损坏：{detail} | 换一个完整的录制文件。 | 否 |
| `datatype` | recorder | SigMF 数据类型不支持 | SigMF 数据类型不支持：{detail} | 使用 cf32/complex64 录制。 | 否 |
| `deleted` | recorder | 回放文件被删除 | 回放文件在读取过程中被删除或移走。 | 恢复文件或改用其他文件。 | 否 |
| `dest_missing` | recorder | 目标不存在 | 目标不存在：{detail} | 确认目标路径存在后重试。 | 否 |
| `disk_full` | recorder | 磁盘空间不足 | 录制失败：磁盘空间不足（{detail}）。 | 清理磁盘或换目标目录后重新录制。 | 否 |
| `empty` | recorder | 文件为空 | 数据文件为空（0 字节）。 | 重新录制后再回放。 | 否 |
| `entry_not_found` | recorder | 条目不存在 | 录音条目不存在：{detail} | 刷新列表后用有效条目 ID 重试。 | 否 |
| `eof` | recorder | 读到文件末尾 | 已读到文件末尾（未循环）。 | 开启 loop 或重新开始回放。 | 否 |
| `file_missing` | recorder | 录音文件不存在 | 录音文件不存在：{detail} | 刷新录音库或确认文件路径后重试。 | 否 |
| `freq_reported_only` | recorder | 回放频率仅为上报值 | 回放源不能真的变频：数据实际中心频率仍是录制时的 {actual}，{requested} 仅为上报元数据。 | 频谱/解码请按录制时的中心频率解释，勿把上报值当真实调谐。 | 否 |
| `io` | recorder | 文件读写失败 | 录制文件读写失败（{detail}）。 | 检查磁盘与路径后重试。 | 是 |
| `io_error` | recorder | 录音库操作失败 | 录音库操作失败：{detail} | 检查路径、权限与索引后重试。 | 是 |
| `library_busy` | recorder | 录音库被占用 | 录音库正被另一进程占用（{detail}） | 等对方释放或关闭另一个实例后重试。 | 是 |
| `library_not_found` | recorder | 新目录无索引 | 新目录下没有索引：{detail} | 先在新目录完成扫描，再迁移/切换。 | 否 |
| `missing` | recorder | 文件不存在 | 找不到数据文件：{path} | 确认路径存在后重试。 | 否 |
| `no_data` | recorder | 回放源无更多数据 | 回放源无更多数据：{detail} | 检查文件状态或开启循环。 | 否 |
| `not_found` | recorder | 索引不存在 | 录音库索引不存在：{detail} | 先初始化/扫描录音目录后重试。 | 否 |
| `not_writable` | recorder | 目标不可写 | 录制失败：目标目录不可写（{detail}）。 | 检查权限或只读挂载后重试。 | 否 |
| `open_failed` | recorder | 回放文件打开失败 | 回放文件打开失败：{detail} | 确认数据文件与 meta 完整后重试。 | 是 |
| `playback` | recorder | 回放打开失败（playback:<底层码>） | 回放文件无法打开：{reason} | 确认录制文件与 SigMF 元数据完整后重试。 | 否 |

| `playback_failed` | recorder | 回放失败 | 回放失败：{detail} | 确认文件完整后重试。 | 是 |
| `rate_mismatch` | recorder | 采样率不匹配 | 回放源采样率固定为 {actual} Hz，不能改为 {requested} Hz。 | 使用录制时的采样率。 | 否 |
| `rate_unknown` | recorder | 采样率未知 | 录制文件未声明采样率，拒绝猜测改写。 | 补全 SigMF 元数据后重试。 | 否 |
| `truncated` | recorder | 样本被截断 | 记录已截断：{detail} | 重新录制完整文件。 | 否 |
| `tx_source_deleted` | recorder | 发射源被删除 | 发射源文件在发射过程中被删除。 | 恢复文件后重新发射。 | 否 |
| `tx_source_failed` | recorder | 发射源失效 | 发射源在发射过程中失效：{detail} | 检查文件与设备后重新发射。 | 否 |
| `unsupported_kind` | recorder | 记录类型不支持 | 记录类型不支持：{detail} | 换用支持的类型后重试。 | 否 |
| `wav_error` | recorder | WAV 写入失败 | WAV 写入失败（{detail}）。 | 检查音频参数与磁盘后重试。 | 否 |
| `empty_response` | tle | 空响应 | TLE 源返回空响应。 | 稍后重试或换源。 | 是 |
| `http_4xx` | tle | 4xx 拒绝 | TLE 源拒绝请求（4xx）：{detail} | 确认卫星编号与 URL；不要立即重试。 | 否 |
| `http_5xx` | tle | 5xx 服务端错误 | TLE 源服务端错误（5xx）：{detail} | 按退避时间重试。 | 是 |
| `network_other` | tle | 其他网络错误 | TLE 源网络错误：{detail} | 稍后重试；持续失败换源。 | 是 |
| `network_timeout` | tle | 网络超时 | TLE 源请求超时：{detail} | 稍后重试；持续超时则换网络或换源。 | 是 |
| `network_unreachable` | tle | 网络不可达/DNS 失败 | TLE 源不可达（{detail}） | 检查网络/代理/DNS 后重试。 | 是 |
| `parse_failure` | tle | 返回内容解析失败 | TLE 返回内容不含合法两行根数：{detail} | 重试一次；持续失败换源。 | 是 |
| `rate_limited` | tle | 429 限流 | TLE 源限流（429）：{detail} | {retry_in} 秒后再试。 | 是 |
| `tle_unknown` | tle | 失败缺少上下文 | TLE 刷新失败，但未提供状态码/异常/响应体（调用方缺少上下文）。 | 检查抓取链路日志，补上失败上下文后再判断。 | 否 |
| `agent_busy` | ai | Agent 正忙 | Agent 正在处理另一请求，本次未执行。 | 等当前请求结束或取消后重试。 | 是 |
| `api_key_not_set` | ai | 未设置模型 API Key | 未设置模型 API Key（{detail}），无法调用模型。 | 在配置中填写 api_key 后重试。 | 否 |
| `cancelled` | ai | 请求已取消 | 请求已取消。 | 需要时重新发起。 | 否 |
| `llm_http_4xx` | ai | 模型请求被拒绝 | 模型接口返回 HTTP {status}：{detail} | 检查 API Key、模型名与请求参数；不要原样重试。 | 否 |
| `llm_http_5xx` | ai | 模型服务端错误 | 模型接口返回 HTTP {status}：{detail} | 退避后重试。 | 是 |
| `llm_offline` | ai | 离线模式拒绝联网 | 离线模式（MBDSDR_OFFLINE）：模型 API 需要联网，已拒绝调用（本地无模型可替代） | 关闭离线模式并联网后重试；或改用本地能力。 | 否 |
| `llm_rate_limited` | ai | 模型接口限流 | 模型接口限流（429）。 | {retry_in} 秒后重试。 | 是 |
| `llm_timeout` | ai | 模型请求超时 | 模型请求超时（{timeout} 秒）。 | 稍后重试或缩短上下文。 | 是 |
| `llm_unexpected` | ai | 模型调用异常 | 模型调用异常（{exc_type}）：{detail} | 不要自动重试；把异常类型与请求信息反馈开发者，或换模型/缩短上下文。 | 否 |
| `llm_unreachable` | ai | 模型服务不可达 | 连接失败：连不上模型服务（{detail}） | 检查网络/代理后重试。 | 是 |
| `unexpected_error` | ui | 未预期异常 | 意外错误（{exc_type}）：{detail} | 重试一次；反复出现请把日志（含异常类型与上下文）提交开发者。 | 是 |
| `missing_error_detail` | common | 缺少错误详情 | {context} 未提供错误详情。 | 查看日志，或让上游补上错误码/异常信息。 | 否 |
| `audio_start_failed` | tool | 音频启动失败 | 音频启动失败（无声卡/驱动不可用或采样率不支持）。 | 检查系统音频输出与驱动，或先用 list_audio_outputs 选定设备后重试。 | 是 |
| `audio_output_unavailable` | tool | 音频输出设备不可用 | 无法切换到该音频输出设备（索引 {detail}）。 | 先 list_audio_outputs 确认索引存在，或检查 PortAudio 是否可用。 | 否 |
| `decoder_not_found` | tool | 解码器句柄不存在 | 解码器句柄不存在：{detail} | 用 start_decoder 返回的 handle。 | 否 |
| `invalid_text` | tool | FST4 文本格式非法 | FST4 文本格式无法解析：{detail} | text 形如 'CQ BI1AAA OM74'（CQ/呼号 + 网格，空格分隔）。 | 否 |
| `scan_not_found` | tool | 扫描句柄不存在 | 扫描句柄不存在：{detail} | 用 start_scan 返回的 handle，或先 get_scan_results 核对。 | 否 |
| `vfo_not_found` | tool | VFO 不存在 | VFO 不存在：{detail} | 先 list_vfos 确认 vfo_id。 | 否 |

> 表中 `exception` 一行覆盖 `exception:<原始异常类型>`（如
> `exception:ValueError`）；`playback` 一行覆盖 `playback_<底层码>`。
> 两者都会把异常类型/底层码带进文案，不允许只剩一句「失败」。
| `owner_registry_unavailable` | access | 设备占用登记不可读（无法判断是否被占用） | 设备占用登记表不可用，无法判断设备是否已被占用：{detail}。这不是硬件故障，也没有可指认的占用者。 | 修复或移除设备占用登记文件（下次启动会重建），或到桌面端「设备」面板点「查看诊断」按提示处理；不要按「设备被占用」去关闭其它程序——两件事的补救动作不同。 | 否 |
| `no_tle` | access | 无 TLE，无法预报 | 无 TLE，无法预报：在线/缓存均未取到该星轨道根数，且仓内不再内置合成 TLE。 | 联网刷新 TLE 或导入用户 TLE 文件后重试；不要用占位轨道算过境。 | 否 |
| `read_error` | access | 读样本失败（设备可能已拔出） | 读样本失败，设备可能已拔出：{detail} | 重新插拔/重连设备后重试。 | 是 |
| `short_read` | access | 读样本不足，按设备断开处理 | 读样本不足（{actual}/{requested} 字节），设备断开。 | 重新插拔/重连设备后重试；短读不当作正常数据使用。 | 是 |
| `invalid_jd` | tool | jd_ut1 参数不是数值 | jd_ut1 必须是儒略日数值，收到 {actual}。 | 传入数值型儒略日（如 2460000.5）后重试。 | 否 |
| `jd_out_of_range` | tool | jd_ut1 超出可换算区间 | jd_ut1 超出可换算区间 {min}..{max}（2000-01-01 .. 2100-01-01），收到 {actual}。 | 把 jd_ut1 调到该区间后重试；不要让它换算到本地时间。 | 否 |
| `bad_input` | tool | 校准输入非法 | 校准输入不合法：{detail} | 按参数说明修正校准点/设备名/视场后重试。 | 否 |
| `too_few_points` | tool | 校准方向不足两个 | 校准至少需要 2 个方向，收到 {actual} 个。 | 补足至少两个不同方向（夹角 ≥ 5°）后重试。 | 否 |
| `pathological` | tool | 校准几何病态（方向过近/共线/近天顶） | 校准几何病态：{detail} | 换两个夹角足够大且不接近天顶的方向重新校准。 | 否 |
| `residual_too_large` | tool | 校准残差超过阈值 | 校准残差过大：最大 {worst}° > 阈值 {limit}°；拒绝写入。 | 核对观测目标后重新校准；不要放宽阈值硬存。 | 否 |
| `invalid` | tool | 校准档案未通过 schema 校验 | 校准档案字段未通过 schema 校验：{detail} | 按 schema v1 修正版本/设备名/视场/偏置/时间戳/来源后重试。 | 否 |
| `bad_path` | tool | 校准档案路径非法 | 校准档案路径非法：{detail} | 传入非空文件路径后重试（目录不存在会在写入时创建）。 | 否 |
| `write_failed` | tool | 校准档案写入失败，原文件未改动 | 校准档案写入失败（原文件未改动）：{detail} | 检查目标目录权限与磁盘后重试。 | 是 |
| `unreadable` | tool | 校准档案读取失败 | 校准档案读取失败：{detail} | 检查文件权限/编码后重试。 | 是 |
| `unsupported_version` | tool | 校准档案版本不支持或高于本机 | 不支持的校准档案版本：{detail} | 用支持的 schema 版本重新导出档案；不要改写原文件。 | 否 |
| `verify_failed` | tool | 校准档案写后读回校验失败，目标文件未替换 | 校准档案写后读回校验失败：{detail} | 检查磁盘/编码后重试；持续失败说明写盘或归一化有缺陷，不要强行替换原文件。 | 是 |
| `clock_skew` | tool | 读数时间戳晚于本机时钟（保留原值并告警） | 读数时间戳 {t_utc} 晚于当前时刻 {now_utc}，已保留原值并记录时钟偏移。 | 校准设备/系统时钟后重新读取；不要静默改写时间戳。 | 是 |
| `no_pose` | tool | 没有上一级位姿，无法应用解算结果 | 没有上一级位姿，不能用一次解算凭空造位姿。 | 先获得 IMU/GNSS/相机任一有效位姿，再应用解算修正。 | 否 |
| `residual_missing` | tool | 解算结果缺少残差，无法判断可信度 | 解算未给出残差，无法判断是否超阈值，未采用本次解算。 | 换用能报告残差的解算器，或检查其输出格式。 | 否 |
| `bad_points` | tool | 星点输入非法（不是 N×2 数值点集） | 星点输入非法：{detail} | 传入 (x, y) 数值序列或 StarCentroid 列表后重试；不要传标量/字符串。 | 否 |
| `no_match` | tool | quad 描述子没有落在容差内的候选 | 星场匹配失败：{detail} | 确认先验位姿误差小于视场量级、星表覆盖该天区后重试。 | 否 |
| `no_consistent_transform` | tool | quad 候选缺少足够内点的一致相似变换 | quad 匹配未得到一致的相似变换：{detail} | 增加检测星数或检查先验；镜像星场不受支持，不要硬套反射矩阵。 | 否 |
| `too_few_catalog_stars` | tool | 先验视场内可投影的星表星不足 | 先验视场内星表星不足：{detail} | 检查星表是否覆盖该天区，或缩小先验偏差后重试。 | 否 |
| `bad_widget_size` | tool | 画布/相机尺寸非法 | 画布尺寸非法：{detail} | 传入正的宽高（像素）后重试。 | 否 |
| `bad_projection` | tool | 投影缩放非法（先验视场/画幅不可用） | 投影缩放非法：{detail} | 检查视场与画幅参数后重试。 | 否 |
| `pose_fit_failed` | tool | 位姿增量最小二乘失败（点集退化） | 位姿增量最小二乘失败（点集退化）：{detail} | 剔除离群星点或换一组内点后重试；不要用失败结果更新指向。 | 否 |
| `subagent_depth_exceeded` | ai | 子代理嵌套深度超上限 | 子代理嵌套深度 {depth} 超过上限 {max_depth}。 | 减少嵌套层数：在子代理内直接完成任务，或由主 agent 调度后续步骤。 | 否 |

| `paired` | access | 设备配对成功 | 设备已成功配对，后续请使用返回的设备 token 认证。 | 保存设备 ID 与 token；token 仅在网关内存中有效，过期后需重新配对。 | 否 |
| `locked` | access | 配对失败过多，临时锁定 | 配对失败次数过多，配对入口已临时锁定：{detail} | 等待锁定到期后再用当前配对码配对；不要持续尝试。 | 是 |
| `bad_role` | access | 配对角色不受支持 | 设备配对角色不合法：{detail} | 从 lens、eyepiece、handheld、headset 中选择一个受支持的角色。 | 否 |
| `bad_name` | access | 设备名为空 | 设备名不能为空，未完成配对。 | 填写非空 device_name 后重新配对。 | 否 |
| `bad_code` | access | 配对码不正确或已轮换 | 配对码不正确或已经轮换，未完成配对。 | 向权威端核对当前配对码；已轮换时使用新码，不要反复猜测。 | 否 |
| `method_not_allowed` | access | 端点不支持该 HTTP 方法 | 该端点不接受此请求方法：{detail} | 按端点文档使用正确方法；只读端点用 GET，配对与位姿上报用 POST。 | 否 |
| `unauthorized` | access | 设备 token 缺失、无效或已过期 | 设备认证未通过：{detail} | 先用配对码调用 POST /pair 获取新 token，再放入 Authorization Bearer 请求头。 | 否 |
| `panorama_unavailable` | access | 全景数据提供者未接入 | 权威端尚未接入全景数据提供者：{detail} | 在权威端配置站址并接入全景提供者后再读取，不要使用示例站顶替。 | 否 |
| `panorama_failed` | access | 全景数据提供失败 | 全景数据获取失败：{detail} | 检查权威端站址与数据源日志，修复后重试一次；持续失败请反馈上下文。 | 是 |
| `panorama_bad_shape` | access | 全景提供者返回类型错误 | 全景数据提供者必须返回 JSON 对象：{detail} | 修正提供者实现，使其返回对象；不要将非对象响应当作全景数据。 | 否 |
| `bad_pose` | access | 位姿报文校验失败 | 位姿报文不合法，未保存：{detail} | 按 sky-pose/1 修正 schema、来源、角色、时间与角度字段后再上报。 | 否 |
| `passes_unavailable` | access | 过境数据提供者未接入 | 权威端尚未接入过境数据提供者：{detail} | 在权威端配置有效 TLE 与站址并接入过境提供者后再读取。 | 否 |
| `passes_failed` | access | 过境预报失败 | 过境预报获取失败：{detail} | 检查 TLE 文件、站址与预报参数，修复后重试一次。 | 是 |
| `passes_bad_shape` | access | 过境提供者返回类型错误 | 过境数据提供者必须返回 JSON 对象：{detail} | 修正提供者实现，使其返回包含 passes 列表的对象。 | 否 |
| `status_unavailable` | access | 状态数据提供者未接入 | 权威端尚未接入状态提供者：{detail} | 在权威端接入实时状态提供者后再读取，不要把缺失状态报告为正常。 | 否 |
| `status_failed` | access | 状态数据获取失败 | 权威端状态获取失败：{detail} | 检查站址与硬件状态提供者日志，修复后重试一次。 | 是 |
| `status_bad_shape` | access | 状态提供者返回类型错误 | 状态数据提供者必须返回 JSON 对象：{detail} | 修正提供者实现，使其返回状态对象并显式列出缺失项。 | 否 |
| `spectrum_unavailable` | access | 当前没有可读频谱快照 | 当前没有可读的频谱快照：{detail} | 连接 SDR 并启动采集后重试；无有效帧时保持空态，不要伪造谱线。 | 否 |
| `spectrum_failed` | access | 频谱快照生成失败 | 频谱快照获取失败：{detail} | 检查频谱帧的中心频率、采样率与功率字段，修复后重试一次。 | 是 |
| `spectrum_bad_shape` | access | 频谱提供者返回类型错误 | 频谱快照提供者必须返回 JSON 对象或 None：{detail} | 修正提供者返回值；无有效帧时返回 None，不要把其他类型当作频谱。 | 否 |
| `sdr_busy_desktop` | access | 桌面权威端正占用 SDR | 桌面权威端正在占用 SDR，未签发授权：{detail} | 先结束桌面占用，再由头显重新申请租约。 | 是 |
| `sdr_leased` | access | SDR 已被有效租约占用 | SDR 已被有效租约占用，未签发授权：{detail} | 等待现有租约到期或由持有者释放；v2 新会话不得接管已有租约。 | 是 |
| `no_lease` | access | 当前没有生效的 SDR 租约 | 当前没有生效的 SDR 租约，无需释放：{detail} | 如需使用 SDR，请先申请租约；已有有效租约时再执行释放。 | 否 |
| `not_holder` | access | 调用设备不是 SDR 租约持有者 | 只有当前租约持有者可以释放 SDR 授权：{detail} | 由持有设备执行释放，或等待租约到期；不要冒用他人租约。 | 否 |
| `sdr_lease_role_denied` | access | 当前角色无权申请 SDR 租约 | 当前设备角色不能申请 SDR 直连授权：{detail} | 仅由允许的角色（headset）申请，或使用桌面权威端接收能力。 | 否 |
| `sdr_not_configured` | access | 权威端未配置 rtl_tcp | 权威端未配置有效的 rtl_tcp 地址，不能签发 SDR 授权：{detail} | 先在权威端配置 rtl_tcp 主机与端口，再重新申请租约。 | 否 |
| `sdr_busy_unknown` | access | 无法确认桌面是否占用 SDR | 无法确认桌面 SDR 占用状态，已拒绝授权：{detail} | 修复桌面占用状态提供者后重试；状态未知时不要绕过授权。 | 是 |
| `bad_purpose` | access | SDR 租约用途不合法 | SDR 租约用途不合法：{detail} | 将 purpose 省略，或填写不超过 128 个字符的非空用途说明。 | 否 |
| `sdr_lease_stale` | access | SDR 租约标识已过期或被替换 | SDR 租约标识已过期、被替换或与当前租约不匹配：{detail} | 重新读取租约状态；不要用旧 lease_id 续租或释放新租约。 | 否 |
| `bad_lease_id` | access | SDR 租约标识不合法 | SDR 租约标识不合法：{detail} | 使用签发回执中的非空 lease_id；缺少标识时不要释放或续租。 | 否 |
| `bad_limit` | tool | 列表 limit 参数不合法 | limit 必须是允许范围内的整数，本次未查询。 | 省略 limit 使用默认值，或按工具说明传入非负整数后重试。 | 否 |
| `bad_history_limit` | tool | 历史记录条数参数不合法 | history limit 必须是允许范围内的整数，本次未读取历史。 | 按接口范围调整 limit；需要更多记录时分页读取，不要传负数或非数字。 | 否 |
| `bad_command_id` | access | 头显命令 ID 不合法 | command_id 缺失、为空或格式不合法，未查询或更新命令。 | 使用下发命令返回的完整 command_id；不要用标题、阶段名或空字符串代替。 | 否 |
| `bad_frame_id` | tool | 手机图像帧 ID 不合法 | frame_id 缺失或格式不合法，未取回图像。 | 先用 phone_capture_list 获取有效 frame_id，再请求原图。 | 否 |
| `operator_unauthorized` | access | 操作员权限不足 | 当前设备或操作员无权执行该动作：{detail} | 使用具备该角色的已配对设备，并在需要时由桌面操作员确认；不要复用他人 token。 | 否 |
| `command_role_denied` | access | 设备角色不能下发该命令 | 当前角色不能下发此类头显命令：{detail} | 核对 lens/eyepiece/handheld/headset 角色与命令目标，改用有权限的会话。 | 否 |
| `session_required` | access | 缺少有效设备会话 | 该操作要求已建立的设备会话，但请求未携带有效会话。 | 重新配对或建立会话，并在后续请求中携带返回的会话标识。 | 否 |
| `session_mismatch` | access | 设备会话与命令或租约不匹配 | 当前会话与目标设备、命令或租约不匹配，未执行：{detail} | 使用同一会话重新读取状态；旧会话失效后重新配对，不要跨设备复用 ID。 | 否 |
| `payload_too_large` | access | 网关请求体超过大小上限 | 请求体超过允许的最大字节数，服务端未处理。 | 压缩图像、减少一次提交的数据量或按接口分片上传；不要重复发送同一超大请求。 | 否 |
| `capture_not_found` | tool | 捕获记录或图像不存在 | 找不到指定的捕获记录或图像：{detail} | 先刷新捕获列表确认 ID；记录可能已清理或尚未完成，不要把缺失图像当成已拍摄。 | 否 |
| `bad_capture_schema` | access | 手机捕获上报 schema 不合法 | 捕获上报字段或类型不符合 capture schema，未保存：{detail} | 按接口 schema 补齐 frame_id、SHA-256、字节数与图像元数据后重传。 | 否 |
| `bad_capture` | access | 手机捕获内容不合法 | 捕获图像内容校验失败，未入库：{detail} | 重新拍摄或重新上传完整原图；若长度或哈希不一致，不要使用残缺文件。 | 否 |
| `bad_pointing` | access | 指向请求不合法 | 指向目标、角度或视场参数不合法，未执行：{detail} | 按 sky-pose/指向接口核对角度范围、目标名称与时间戳；未知视场不要编造。 | 否 |
| `bad_sensor_imu` | access | IMU 姿态数据不合法 | 加速度计/陀螺仪数据缺失或数值不合法，未用于姿态解算：{detail} | 检查手机传感器权限与采样值；重新上报有效 IMU 样本，不要用零值冒充静止。 | 否 |
| `bad_sensor_pose` | access | 设备位姿数据不合法 | heading/pitch/roll 或精度字段不合法，未更新指向：{detail} | 按角度单位和允许范围重新上报；没有航向时明确保持不可用，不要填 0° 冒充朝北。 | 否 |
| `sky_unavailable` | access | 天空数据提供者未接入 | 当前没有可用的天空快照：{detail} | 在权威端接入星表/天空提供者并配置站址后重试；缺失时保持空态。 | 否 |
| `sky_failed` | access | 天空快照生成失败 | 天空快照生成失败：{detail} | 检查星表、站址和时刻输入后重试一次；持续失败时查看权威端日志。 | 是 |
| `sky_bad_shape` | access | 天空提供者返回结构错误 | 天空提供者必须返回约定的 JSON 对象：{detail} | 修正提供者实现与字段类型；不要把列表、字符串或空响应当作完整星空快照。 | 否 |
| `command_expired` | access | 头显命令已过期 | 命令已超过有效期，不再允许派发或回执：{detail} | 重新获取当前任务状态并生成新命令；不要继续提交旧 command_id。 | 否 |
| `command_backlog_full` | access | 头显命令队列已满 | 待执行命令队列已达上限，新命令未入队。 | 先读取并处理现有命令，等队列腾出空间后再提交；不要并发堆积重复指令。 | 是 |
| `bad_ack` | access | 头显回执格式不合法 | 回执缺少 command_id、状态或结果字段，未推进命令状态。 | 按命令回执 schema 重新发送；成功回执不得伪造未执行的动作或原始敏感信息。 | 否 |
| `command_not_found` | access | 头显命令不存在 | 找不到指定 command_id，可能已清理或不属于当前设备。 | 用 command_history/status 核对 ID 与设备；不要猜测其他命令编号。 | 否 |
| `command_not_dispatched` | access | 命令尚未派发到目标设备 | 命令尚未派发，不能提交完成或失败回执：{detail} | 先读取状态并等待 dispatched；若命令已过期，重新下发而不是跳过状态机。 | 否 |
| `invalid_ack_transition` | access | 头显回执状态迁移非法 | 当前命令状态不允许这次回执迁移：{detail} | 读取命令当前状态后按 pending→dispatched→succeeded/failed 顺序处理；不要重复完成。 | 否 |
| `duplicate_command` | access | 头显命令重复提交 | 相同 command_id 已存在，未重复入队。 | 继续查询原命令状态；若确需新动作，生成新的 command_id，不要重复执行物理动作。 | 否 |
| `gateway_not_configured` | tool | 设备网关地址未配置 | 当前工具未配置设备网关地址，无法访问手机或头显。 | 在桌面端启动设备网关并配置 URL/token；不要用示例地址或伪造设备响应。 | 否 |
| `bad_gateway_response` | tool | 设备网关响应不符合契约 | 设备网关返回了无法解析或字段不完整的响应：{detail} | 核对网关版本与端点 schema；保留状态码和 command/frame ID，不要把错误响应当成功。 | 否 |
| `gateway_unreachable` | tool | 设备网关不可达 | 无法连接设备网关：{detail} | 检查手机/头显与桌面是否在同一网络、网关是否运行以及防火墙设置，然后重试。 | 是 |
| `capture_fetch_failed` | tool | 手机原图取回失败 | 手机图像取回失败：{detail} | 检查设备连接与捕获是否仍在本机，然后重新拉取；不要使用不完整图像继续解码。 | 是 |
| `capture_length_mismatch` | tool | 手机图像字节数不一致 | 取回图像的实际字节数与上报长度不一致，已拒绝保存。 | 重新下载完整原图；持续不一致时检查传输截断和网关分片限制。 | 否 |
| `capture_sha256_mismatch` | tool | 手机图像 SHA-256 校验失败 | 图像 SHA-256 与设备上报值不一致，文件未被当作可信捕获。 | 重新拍摄或重新传输；不要跳过哈希校验，也不要把损坏文件用于测量或解码。 | 否 |
| `session_active` | tool | 已有活动指向会话 | 当前已有活动指向会话，未创建新会话。 | 先查询或批准现有会话；需要重新开始时先中止并确认安全状态，不要并发驱动同一云台。 | 否 |
| `bad_request` | tool | 指向会话请求不完整 | 指向请求缺少目标、帧或人工批准所需参数：{detail} | 按 PointingRequest 补齐目标、观测站、相机/视场和时刻后重新发起。 | 否 |
| `coarse_not_dispatched` | tool | 粗指向尚未批准或派发 | 粗指向动作尚未获批并派发，不能直接进入精修或宣称对准。 | 先检查粗指向方案并完成人工确认；机械动作完成后再 poll 状态。 | 否 |
| `mount_capability_missing` | tool | 赤道仪缺少必要能力 | 当前支架不支持指向会话所需能力：{detail} | 连接支持绝对指向/状态查询的 Alpaca 支架，或改用手动引导；不要假定已对准。 | 否 |
| `fine_not_dispatched` | tool | 精修指向尚未派发 | 尚未执行图像精修动作，不能保存校准或报告精确对准。 | 先提供有效星点解算并批准精修；没有真实解算结果时仅保留粗指向状态。 | 否 |
| `abort_failed` | tool | 指向中止部分失败 | 中止指向时部分执行器未确认停止：{detail} | 立即在设备本地停止运动并检查云台/支架；在确认安全前不要重新下发指向。 | 是 |
| `coarse_timeout` | tool | 粗指向等待超时 | 粗指向在规定轮询次数内未确认完成。 | 检查机械连接、限位与支架状态；确认安全后增加轮询上限或重新发起，不要宣称已对准。 | 是 |
| `fine_timeout` | tool | 精修指向等待超时 | 精修指向在规定轮询次数内未完成，未宣称校准成功。 | 检查星点解算、云台响应与残差；获取新帧后再试，持续超时则转人工对准。 | 是 |
| `bad_solver_result` | tool | 星点解算结果不满足精修条件 | 解算结果缺少有效姿态、残差过大或视场不匹配：{detail} | 检查星图、曝光、视场与目标方向；重新拍帧，不要把未识别星点当作精确校准。 | 否 |
| `solver_exception` | tool | 星点解算器异常 | 星点解算过程异常：{detail} | 检查图像格式与解算依赖后用新帧重试；仍失败时改用手动认星，不要保存错误校准。 | 是 |
| `driver_exception` | tool | 云台或支架驱动异常 | 机械指向驱动返回异常：{detail} | 检查串口/网络、供电与设备协议；确认设备可安全停止后再重试。 | 是 |
| `wrong_stage` | tool | 指向会话阶段不允许该操作 | 当前会话阶段不接受此操作：{detail} | 先查询会话阶段并按批准、粗指向、解算、精修、完成/中止的顺序操作。 | 否 |
| `hardware_unavailable` | recorder | 捕获所需真实硬件不可用 | 真实 SDR/接收机不可用，捕获未执行：{detail} | 连接并枚举设备、检查驱动与占用后重试；不要用合成样本冒充本次真实捕获。 | 否 |
| `capture_exception` | recorder | 过境捕获执行异常 | 过境捕获异常中止：{detail} | 检查 SDR、TLE 与输出目录后重新规划；保留已有日志，不要把不完整录制标为成功。 | 是 |
| `report_write_failed` | recorder | 捕获报告写入失败 | 捕获数据可能已产生，但报告无法写入：{detail} | 检查输出目录权限与磁盘空间，修复后重新生成报告；不要仅凭报告缺失否认原始录制。 | 否 |
| `recorder_failed` | recorder | IQ 录制器启动或运行失败 | IQ 录制器失败：{detail} | 检查采样率、磁盘写入速度与设备连接；重新开始捕获前确认没有残留录制进程。 | 是 |
| `audio_recorder_failed` | recorder | 音频录制器失败 | 音频录制失败：{detail} | 检查音频设备、采样率与输出路径后重试；没有音频文件时不得生成解码产品。 | 是 |
| `restore_failed` | recorder | 捕获后恢复原接收机状态失败 | 捕获结束后恢复原频率/模式/增益失败：{detail} | 立即读取接收机实际状态并手动恢复；在确认状态前不要开始下一次捕获。 | 是 |
| `recorder_close_failed` | recorder | 录制器关闭失败 | 录制器未能正常关闭，文件可能仍被占用：{detail} | 停止残留录制并检查文件句柄；确认文件完整后再解码或移动。 | 是 |

## 4. 守卫测试（三条落地方式）

文件：`tests/test_error_catalog_guard.py`。扫描范围：`mbdsdr_ai/` 生产代码
（排除 `tests/`、`__pycache__` 与目录模块自身）。`desktop/` 不在 Python 侧
纪律范围，不扫描。

| 编号 | 约束 | 落地 |
|---|---|---|
| ① | 表内每个码至少被一处代码引用（无死条目） | `test_every_catalog_code_is_used`：对每个码/家族前缀，在所有生产文件中查字面量引用 |
| ② | 代码里出现的码都在表里（无野码） | `test_no_wild_codes`：AST 扫描 `error=`、`error_code=`、`"code":`、`*.error=`、`class code=`、`ERR_*` 常量；只校验小写标识符形状，白名单须写理由 |
| ③ | 面向用户字符串不许出现空话 | `test_no_empty_user_facing_phrases`：扫字符串常量（跳过 docstring），黑名单 `未知错误/未知失败/未知异常/出错了/发生错误` 与整串 `失败`；白名单须写理由 |

另加两条防漂移/防糊弄断言：

- `test_catalog_doc_matches_module`：本表的码集合必须与模块 `ERRORS` 完全一致。
- `test_exception_code_is_traceable` / `test_unknown_code_fallback_is_honest`：
  未登记码的兜底必须带码 + 上下文，exception 家族必须带异常类型。

白名单当前为空。新增白名单必须写明「为什么它不是错误码/为什么这句话不是空话」，
并由 `test_whitelist_entries_have_reasons` 校验理由非空。

## 5. 新增/修改错误码流程

1. 在 `mbdsdr_ai/error_catalog.py` 增加/修改 `ErrorSpec`（码不改，文案可改）。
2. 重新生成本表（保持码集合一致），或在表中同步同一行。
3. 在调用点用 `user_message(code, **fields)` / `suggestion(code)` /
   `retryable(code)`，不再拼中文。
4. 跑 `pytest tests/test_error_catalog_guard.py`：死条目、野码、空话、文档漂移
   任何一条红都说明没收敛干净。

## 6. 本轮收敛记录

- 新建 `mbdsdr_ai/error_catalog.py`（单一来源）与本表。
- 工具层：`tool_registry.py` 的参数校验/缺失参数/异常/空结果全部改为查表；
  `sdr_tools.py` 的「未知错误」兜底改为 `missing_error_detail`。
- 解码层：`decode_router.py` 的 6 个错误码、`gk2a_lrit.py` 的解码失败文案改为查表。
- 录制层：`recorder.py`、`playback.py`、`recording_library.py` 的失败文案改为查表；
  回放状态码 `playback_*` 归入 `playback` 家族。
- TLE 层：`tle_fetch.py` 的失败标签与可重试性改为查表；`unknown` → `tle_unknown`，
  文案明确写出「缺少状态码/异常/响应体」。
- AI 层：`model_manager.py` 的 HTTP/超时/连接/未知异常统一为 `llm_*` 码，
  返回值新增 `error_code`；`llm_unexpected` 明确不可重试（与既有 break 行为一致）。
- 接入层：`sdr_backend.py` 四个 setter 的失败文案改为查表；
  `core/mcp_server.py` 的策略拒绝/人工门/hex 解析改为查表。
- 界面层：`error_handler.format_error` 的「未知错误」标题改为
  `unexpected_error`（必带异常类型与上下文）。
- 面向用户字符串中的「未知错误」已清零（docstring 说明句除外）。
