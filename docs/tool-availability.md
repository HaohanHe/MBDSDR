# 工具可用性总账（P13 逐项审计）

- 工具总数：**565**（分类 83 个）
- 审计环境：`QT_QPA_PLATFORM=offscreen` + `MBDSDR_NO_HW=1` + `MBDSDR_NULL_AUDIO=1` + `MBDSDR_OFFLINE=1`，**无真机；输入为合成替身**
- 结论：一类 432 / 二类 133 / 三类 0 / 四类 0

复跑：`python scripts/tool_availability_audit.py`（`--only <工具名>` 单跑）。
证据列：`OK` = 当次调用成功且非空；`断言:`= 往返/还原断言；`降级:`= 诚实不可用原因；`坏:`= 真坏原因。

## 补齐清单（二类按「需要什么」分组）

分组计数合计 **133** = 二类 133

| 补齐组 | 数量 | 最少补齐动作 |
| --- | --- | --- |
| ① SDR | 39 | 接一根 RTL-SDR（或 rtl_tcp / SoapySDR 后端），sdr_connect 后重跑 |
| ② 额外硬件/外部程序 | 21 | 接对应外设：云台 rotctld、GNSS/串口仪器、NanoVNA、电台或发射设备；SatDump 类需安装外部程序；界面类需在桌面端运行（UI 执行器） |
| ③ 真样本 | 52 | 提供真实 OTA 录音 / IQ 文件（含合法同步字与完整帧），或按协议构造的合法帧；或先录制/先建提案 |
| ④ 网络/API | 10 | 联网或填 API key；离线时保持诚实拒绝 |
| ⑤ 人工确认 | 11 | 显式 arm_manual=true（写文件/发射的人工确认门） |

各组工具名（与上表「补齐组」列逐行一致）：

- ① SDR（39）：`sdr_adsb_decode`、`sdr_ai_find_center`、`sdr_ai_sweep`、`sdr_bookmark_goto`、`sdr_connect`、`sdr_decode_noaa_apt`、`sdr_demodulate`、`sdr_detect_fhss`、`sdr_doppler_compensation`、`sdr_fm_scan`、`sdr_get_frequency`、`sdr_get_gps`、`sdr_get_imu`、`sdr_identify_modulation`、`sdr_iq_correct`、`sdr_listen_fm`、`sdr_measure_signal`、`sdr_rds_decode`、`sdr_record_start`、`sdr_satellite_doppler_track`、`sdr_set_agc`、`sdr_set_bandwidth`、`sdr_set_demod`、`sdr_set_frequency`、`sdr_set_gain`、`sdr_set_sample_rate`、`sdr_set_squelch`、`sdr_set_volume`、`sdr_spectrum_analyze`、`sdr_spectrum_center_offset`、`sdr_spectrum_find_signals`、`sdr_spectrum_screenshot`、`sdr_spectrum_text`、`sdr_sstv_receive`、`sdr_sweep_scan`、`sdr_watch_capture`、`sdr_wfm_stereo`、`signal_detect`、`signal_detect_interference`
- ② 额外硬件/外部程序（21）：`gimbal_move`、`gimbal_rssi_sweep`、`instrument_query`、`mount_abort`、`mount_slew`、`mount_status`、`pointing_approve`、`radio_send_cw`、`satdump_compose_image`、`satdump_live`、`satdump_process`、`sky_gimbal_follow`、`sky_look_at`、`sky_pointing_check`、`sky_receive_satellite`、`sky_track_satellite`、`sky_tune_satellite`、`ui_layout_control`、`ui_layout_undo`、`vna_list_ports`、`vna_sweep`
- ③ 真样本（52）：`acars_decode_iq`、`amr_classify`、`amr_extract_features`、`astro_object_info`、`astu_telemetry_decode`、`camera_capture_plan`、`cma_equalize`、`code_git_commit`、`code_modify_file`、`code_modify_section`、`code_rollback`、`dab_decode_iq`、`dab_eti_parse`、`dmr_decode`、`doppler_orbit_determine`、`fy4_lrit_decode`、`fy4_lrit_decode_iq`、`gk2a_lrit_decode`、`gnss_estimate_heading`、`gnss_orientation_chain`、`gnss_sky_fit`、`gnss_sky_view`、`goes_extract_image`、`goes_hrit_parse`、`goes_lrit_parse`、`gps_code_acquire`、`headset_command_status`、`headset_latest_pointing`、`interferometry_tdoa`、`iq_split_plan`、`meteor_lrpt_decode_iq`、`meteor_lrpt_demod`、`noaa_apt_decode`、`orientation_from_reference`、`pcm_psk_pm_modulate`、`phone_capture_list`、`phone_sensor_snapshot`、`pointing_solve`、`sat_image_enhance`、`sat_pass_capture`、`sat_rx_plan`、`sat_rx_session`、`sdr_decode_cw`、`sdr_decode_ft8`、`sdr_lnb_receive`、`sdr_switch_device`、`sdrangel_ogn_decode`、`sky_asterism_lookup`、`sky_culture_lookup`、`sky_object_lookup`、`ssdv_ccsds_decode`、`verify_decode_chain`
- ④ 网络/API（10）：`astro_weather`、`git_clone_repo`、`openapi_aircraft_nearby`、`openapi_iss_position`、`openapi_people_in_space`、`openapi_weather`、`subagent_execute`、`time_baseline_sync`、`time_sync_ntp`、`web_fetch_url`
- ⑤ 人工确认（11）：`headset_send_command`、`observation_decode_product`、`observation_point_target`、`observation_tune_and_record`、`orbit_error_plot`、`orbit_sky_plot`、`phone_capture_fetch`、`sdr_transmit_cw`、`sdr_transmit_iq`、`set_ppm_correction`、`tc_uplink_transmit`

## 疑似「成功文案里藏虚构」（0 项）

判据：success=True 但正文出现失败/未执行措辞。逐项人工复核后要么改失败，要么在正文写明「未确认送达」。
- 无

## 逐项总表

| 工具 | 分类 | 结论 | 证据（本次调用） | 不可用时缺什么 | 补齐组 |
| --- | --- | --- | --- | --- | --- |
| `iq_split_plan` | ai | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "path": "C:\\Users\\xxhzb\\AppData\\Local\\Temp\\mbdsdr_audit__a5n6twp\\path.bin", "reason": "va | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `amr_classify` | amr | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：未提供足够的 IQ 样本（至少 2 个交替 I/Q 实数）。AMR 只对真实信号分类；为空时不会用正弦/模拟数据冒充输入，请从接收机或录制文件提供 iq_samples。 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `amr_extract_features` | amr | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：未提供足够的 IQ 样本（至少 2 个交替 I/Q 实数）。为空时不会用正弦/模拟数据冒充输入，请提供真实 iq_samples。 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `astro_object_info` | astronomy | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜错误：未找到天体 'test'；可尝试英文 proper 名、M/NGC 编号、行星中文名或内置卫星名 | 前置资源：需先创建/采集 | ③ 真样本 |
| `astro_weather` | astronomy | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜天气服务请求失败: <urlopen error [WinError 10061] 由于目标计算机积极拒绝，无法连接。> | 网络：外网访问/在线数据源 | ④ 网络/API |
| `dab_decode_iq` | broadcast | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜DAB 解码失败：未找到 ETI FSYNC 同步——请确认输入为 ETI(NI) 字节流（可含前缀杂质，工具会自动搜索同步），制式为 DAB Mode I | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `dab_eti_parse` | broadcast | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜ETI 解析失败：FSYNC 已同步但后续校验失败（ERR 标志/头 CRC/MSC CRC）：帧可能损坏，或输入制式不是 DAB Mode I ETI(NI) | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `camera_capture_plan` | camera | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "reason": "no_device_profile", "hint": "先插入手机并跑 tools/probe_device.py collect，把解析后的能力档案写到 ~/.mbd | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `code_git_commit` | code_editor | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜未执行 code_git_commit：授权 token 不存在：门从未打开或已吊销 | 前置资源：需先创建/采集 | ③ 真样本 |
| `code_modify_file` | code_editor | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜未执行 code_modify_file：授权 token 不存在：门从未打开或已吊销 | 前置资源：需先创建/采集 | ③ 真样本 |
| `code_modify_section` | code_editor | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜未执行 code_modify_section：授权 token 不存在：门从未打开或已吊销 | 前置资源：需先创建/采集 | ③ 真样本 |
| `code_rollback` | code_editor | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜未执行 code_rollback：授权 token 不存在：门从未打开或已吊销 | 前置资源：需先创建/采集 | ③ 真样本 |
| `acars_decode_iq` | decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜未检测到 ACARS 帧（诚实空态：输入音频无同步/CRC 未通过；请用含真实报文的中频录音，合成正弦不会被当作报文） | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `dmr_decode` | digital | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜DMR 解码失败：未匹配到 DMR 同步字（容差内最近偏差 sync_errors=12）：请确认 dibit 流以同步字段对齐，且制式为 DMR 4FSK (4800 sym/s) | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gimbal_rssi_sweep` | gimbal | 二类·诚实不可用 | 降级：硬件：SDR 设备｜=== 定向天线方位测向扫描 ===  模式: 自动, 步进 1.0°, 仰角 45.0°  方位(°)   RSSI(读数 dB)       未采到 RSSI（SDR 未连接或无读数）；可切 manual 模式人工测 | 硬件：SDR 设备 | ② 额外硬件/外部程序 |
| `instrument_query` | hal | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 未发现可用仪器 | 硬件：SDR 设备 | ② 额外硬件/外部程序 |
| `sdr_transmit_cw` | hal | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 CW 发射（gate_not_armed: 未过人工门：需外部确认通道签发的一次性 token） | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `sdr_transmit_iq` | hal | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 IQ 发射（gate_not_armed: 未过人工门：需外部确认通道签发的一次性 token） | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `doppler_orbit_determine` | orbit | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜轨道半径异常: 5985.560 km | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `orbit_error_plot` | orbit | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 orbit_error_plot（gate_not_armed: 未过人工门：需外部确认通道签发的一次性 token）；PNG 落盘属写操作，需外部确认通道签发一次性 confirm_token | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `orbit_sky_plot` | orbit | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 orbit_sky_plot（gate_not_armed: 未过人工门：需外部确认通道签发的一次性 token）；PNG 落盘属写操作，需外部确认通道签发一次性 confirm_token | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `time_sync_ntp` | orbit | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜NTP 查询失败: 离线模式（MBDSDR_OFFLINE）：NTP 授时需要联网，已拒绝；时间源保持系统时钟（未校准） | 网络：外网访问/在线数据源 | ④ 网络/API |
| `gimbal_move` | pointing | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜云台连接失败，检查 rotctld 是否运行 | 有效输入：合成替身不满足该工具的输入要求 | ② 额外硬件/外部程序 |
| `mount_abort` | pointing | 二类·诚实不可用 | 降级：硬件：赤道仪/望远镜（Alpaca）｜赤道仪中止指令未下发：timeout: GET canslew 连接失败/超时（3s）：[WinError 10061] 由于目标计算机积极拒绝，无法连接。 | 硬件：赤道仪/望远镜（Alpaca） | ② 额外硬件/外部程序 |
| `mount_slew` | pointing | 二类·诚实不可用 | 降级：硬件：赤道仪/望远镜（Alpaca）｜赤道仪指向指令未下发：timeout: GET canslew 连接失败/超时（3s）：[WinError 10061] 由于目标计算机积极拒绝，无法连接。 | 硬件：赤道仪/望远镜（Alpaca） | ② 额外硬件/外部程序 |
| `mount_status` | pointing | 二类·诚实不可用 | 降级：硬件：赤道仪/望远镜（Alpaca）｜赤道仪未连接：timeout: GET canslew 连接失败/超时（3s）：[WinError 10061] 由于目标计算机积极拒绝，无法连接。 | 硬件：赤道仪/望远镜（Alpaca） | ② 额外硬件/外部程序 |
| `pointing_solve` | pointing | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：target 需要 name / ra_deg+dec_deg / az_deg+alt_deg 之一 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sky_pointing_check` | pointing | 二类·诚实不可用 | 降级：外部程序/依赖：未安装｜未解算：solver_failed（未安装 tetra3；ASTAP 需外部可执行文件；内置解算：没有 quad 描述子落在容差内） | 外部程序/依赖：未安装 | ② 额外硬件/外部程序 |
| `gnss_estimate_heading` | positioning | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：没有可用的（真实方位, 设备方位）配对；请提供至少一条带 gnss_az_deg 与 device_az_deg 的记录 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gnss_orientation_chain` | positioning | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：缺少 sky_view 或 lines：需要 GNSS 天空视图/GSV 数据 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gnss_sky_view` | positioning | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误：缺少 NMEA 数据：请传 lines（字符串数组）或 nmea 文本 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `orientation_from_reference` | positioning | 二类·诚实不可用 | 降级：前置资源：需先创建/采集｜错误：没有可用的参考对；每条需同时含真实与设备 az/el | 前置资源：需先创建/采集 | ③ 真样本 |
| `radio_send_cw` | radio_control | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜=== CW 发送 === 文本: HELLO 速度: 20 WPM Morse: .... . .-.. .-.. --- 状态: 失败（需先PTT on）  提示: 先调用 radio_ptt on 切换到发射，再调 | 有效输入：合成替身不满足该工具的输入要求 | ② 额外硬件/外部程序 |
| `sdrangel_ogn_decode` | sat_groundstation | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误: OGN/FLARM 帧解析失败: 非 V6 帧: proto=8 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `astu_telemetry_decode` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜参数/计算错误: 需要 iq（复数采样列表）或 iq_path（complex64 raw 文件）或 iq_base64（float32 交错 base64） | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `fy4_lrit_decode` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜FY-4 解码失败: VCDU 长度必须为 892 字节，实际 24 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `fy4_lrit_decode_iq` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"success": false, "stage": "frame_sync", "error": "未从 IQ 中解出完整 CCSDS 帧", "diagnostic": {"n_bits_demodded": 81 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gk2a_lrit_decode` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"png": "", "width": 0, "height": 0, "annotation": "", "error": "解码失败：软符号长度不足"} | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `goes_extract_image` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜错误: 参数 files[0] 不是合法的十六进制字符串（收到 'TEST'），无法解析为字节 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `goes_hrit_parse` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜LRIT 解析失败: VCDU 长度必须为 892 字节，实际 24 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `goes_lrit_parse` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜LRIT 解析失败: VCDU 长度必须为 892 字节，实际 24 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gps_code_acquire` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"per_code": {"PRN1": {"peak": 2.181236839175987, "chip_phase": 174, "doppler_hz": -4100.0}, "PRN2": {"peak":  | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `interferometry_tdoa` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"lag_samples": 1548.2356462052346, "delay_s": 0.19352945577565434, "peak": 0.15542614220190815, "min_peak": 0 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `pcm_psk_pm_modulate` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜PCM/PSK/PM 调制失败: 输出采样数 163840000 超过上限 8000000（160 bit × fs/码率）；未分配波形，未截断 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sat_image_enhance` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜工具 'sat_image_enhance' 参数不合法： - 参数 'image' 需要 number 数组，收到 第 1 项类型不是 number（收到 list）；未执行该工具。 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sat_pass_capture` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜过境捕获失败: exception:ValueError LOS 必须晚于 AOS | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sat_rx_plan` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜接收计划失败: 未知卫星: noaa19_apt（链路目录可用: ao91_fox1b, asrtu_1, funcube_1, iss_zarya, jingan_dream_star, meteor_m_n2, no | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sat_rx_session` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜接收会话失败: 卫星名不能为空 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `satdump_compose_image` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜=== 云图合成 ===  输入目录: test 输出文件: C:\Users\xxhzb\AppData\Local\Temp\mbdsdr_audit__a5n6twp\output_file.bin 增强: 是   | 有效输入：合成替身不满足该工具的输入要求 | ② 额外硬件/外部程序 |
| `satdump_live` | satellite | 二类·诚实不可用 | 降级：外部程序/依赖：未安装｜=== SatDump 实时接收 ===  卫星: noaa19_apt 频率: 100.000 MHz 输出目录: C:\Users\xxhzb\AppData\Local\Temp\mbdsdr_audit__a5n | 外部程序/依赖：未安装 | ② 额外硬件/外部程序 |
| `satdump_process` | satellite | 二类·诚实不可用 | 降级：外部程序/依赖：未安装｜=== SatDump 离线处理 ===  输入文件: C:\Users\xxhzb\AppData\Local\Temp\mbdsdr_audit__a5n6twp\input_file.bin 卫星: noaa19_ | 外部程序/依赖：未安装 | ② 额外硬件/外部程序 |
| `tc_uplink_transmit` | satellite | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜{"status": "GATED", "code": "gate_not_armed", "reason_code": "gate_not_armed", "gate_state": "disarmed", "reas | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `verify_decode_chain` | satellite | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜验证链失败: CRC crc16_ccitt_false 校验失败：帧 5555 ≠ 计算 75B0——帧内容损坏，不产出字段结论 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `openapi_aircraft_nearby` | sdr_ai | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜=== 附近飞机（ADS-B） ===  位置: 10.0000°, 20.0000° 半径: 50 km  错误: 离线模式（MBDSDR_OFFLINE）：附近飞机（OpenSky ADS-B） 需要联网，已拒绝；这 | 网络：外网访问/在线数据源 | ④ 网络/API |
| `openapi_iss_position` | sdr_ai | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜=== 国际空间站（ISS）位置 ===  错误: 离线模式（MBDSDR_OFFLINE）：ISS 实时位置（open-notify） 需要联网，已拒绝；这些公开 API 无本地缓存可降级 | 网络：外网访问/在线数据源 | ④ 网络/API |
| `openapi_people_in_space` | sdr_ai | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜=== 当前太空人员 ===  错误: 离线模式（MBDSDR_OFFLINE）：太空人数（open-notify） 需要联网，已拒绝；这些公开 API 无本地缓存可降级 | 网络：外网访问/在线数据源 | ④ 网络/API |
| `openapi_weather` | sdr_ai | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜=== 天气预报 ===  位置: 10.0000°, 20.0000°  错误: 离线模式（MBDSDR_OFFLINE）：实时天气（open-meteo） 需要联网，已拒绝；这些公开 API 无本地缓存可降级 | 网络：外网访问/在线数据源 | ④ 网络/API |
| `sdr_ai_find_center` | sdr_ai | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_ai_sweep` | sdr_ai | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_detect_fhss` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_identify_modulation` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_iq_correct` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_measure_signal` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `signal_detect` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，请先调用 sdr_connect | 硬件：SDR 设备 | ① SDR |
| `signal_detect_interference` | sdr_analysis | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，请先调用 sdr_connect | 硬件：SDR 设备 | ① SDR |
| `meteor_lrpt_decode_iq` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜未解出任何 LRPT 帧（四种相位旋转都未命中同步字/RS 块）——检查采样率、sps 与信号质量。 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `meteor_lrpt_demod` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜Meteor LRPT 解调失败: Meteor LRPT 要求 fs ≥ 144000 且为 72k 符号率的整数倍，收到 fs=1.024e+06 Hz（按当前采样率取整为 sps=14，拒绝静默取整） | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `noaa_apt_decode` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜读取 WAV 失败: File format b'\x00\x00\x00\x00' not understood. Only 'RIFF', 'RIFX', and 'RF64' supported. | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sdr_adsb_decode` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_decode_cw` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜CW 解码失败: file does not start with RIFF id | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sdr_decode_ft8` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜=== FT8 分析 === 输入: C:\Users\xxhzb\AppData\Local\Temp\mbdsdr_audit__a5n6twp\input_path.bin 内置分析异常: file does no | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sdr_decode_noaa_apt` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接（给 input_path 可离线解码 WAV/IQ 文件） | 硬件：SDR 设备 | ① SDR |
| `sdr_listen_fm` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜设备未连接，无法收听。请先 sdr_connect 连接 SDR 设备（RTL-SDR/HackRF 等），。 | 硬件：SDR 设备 | ① SDR |
| `sdr_lnb_receive` | sdr_decode | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜LNB 参数错误: LNB 本振与射频相同，无法得到有效中频 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sdr_rds_decode` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_sstv_receive` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜缺 SDR 接收设备或未连接：SSTV 实时解调需要 SDR + 天线；若已有录音，可直接给 input_path（WAV/IQ）做完全离线的解码 | 硬件：SDR 设备 | ① SDR |
| `sdr_wfm_stereo` | sdr_decode | 二类·诚实不可用 | 降级：硬件：SDR 设备｜设备未连接（给 input_path 可离线解码 IQ 文件） | 硬件：SDR 设备 | ① SDR |
| `sdr_demodulate` | sdr_demod | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_set_demod` | sdr_demod | 二类·诚实不可用 | 降级：硬件：SDR 设备｜解调模式设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_set_squelch` | sdr_demod | 二类·诚实不可用 | 降级：硬件：SDR 设备｜操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_set_volume` | sdr_demod | 二类·诚实不可用 | 降级：硬件：SDR 设备｜操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_bookmark_goto` | sdr_device | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，无法跳转频率 | 硬件：SDR 设备 | ① SDR |
| `sdr_connect` | sdr_device | 二类·诚实不可用 | 降级：硬件：SDR 设备｜连接失败：上次使用的设备 'usb' 当前不在枚举列表中，未连接。可用设备：（未发现任何设备） | 硬件：SDR 设备 | ① SDR |
| `sdr_switch_device` | sdr_device | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜切换失败：未知设备: mock。先用 sdr_list_devices 核对 device_id | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sdr_get_frequency` | sdr_frequency | 二类·诚实不可用 | 降级：硬件：SDR 设备｜未连接设备或未打开 IQ 文件，无法查询频率（先 sdr_connect / sdr_open_iq_file） | 硬件：SDR 设备 | ① SDR |
| `sdr_set_bandwidth` | sdr_frequency | 二类·诚实不可用 | 降级：硬件：SDR 设备｜操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_set_frequency` | sdr_frequency | 二类·诚实不可用 | 降级：硬件：SDR 设备｜频率设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_set_sample_rate` | sdr_frequency | 二类·诚实不可用 | 降级：硬件：SDR 设备｜采样率设置失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `set_ppm_correction` | sdr_frequency | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 set_ppm_correction（gate_not_armed: 未过人工门：需外部确认通道签发的一次性 token） | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `sdr_set_agc` | sdr_gain | 二类·诚实不可用 | 降级：硬件：SDR 设备｜操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_set_gain` | sdr_gain | 二类·诚实不可用 | 降级：硬件：SDR 设备｜操作失败：当前无连接设备，请先 sdr_connect 或 sdr_open_iq_file | 硬件：SDR 设备 | ① SDR |
| `sdr_get_gps` | sdr_location | 二类·诚实不可用 | 降级：硬件：SDR 设备｜GPS 定位: 未连接（未检测到 GNSS 串口） | 硬件：SDR 设备 | ① SDR |
| `sdr_get_imu` | sdr_location | 二类·诚实不可用 | 降级：硬件：SDR 设备｜IMU 姿态: 未连接（未检测到九轴硬件） | 硬件：SDR 设备 | ① SDR |
| `sdr_record_start` | sdr_record | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_doppler_compensation` | sdr_satellite | 二类·诚实不可用 | 降级：硬件：SDR 设备｜尚未连接设备，无法执行 接收链多普勒补偿。 | 硬件：SDR 设备 | ① SDR |
| `sdr_satellite_doppler_track` | sdr_satellite | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，无法跟踪录制 | 硬件：SDR 设备 | ① SDR |
| `sdr_fm_scan` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜当前无可用的实时 SDR 设备（离线 IQ 回放源是单段固定录制，也不能步进调谐扫频）。请先 sdr_connect 连接真实设备后再扫频。 | 硬件：SDR 设备 | ① SDR |
| `sdr_spectrum_analyze` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，请先调用 sdr_connect | 硬件：SDR 设备 | ① SDR |
| `sdr_spectrum_center_offset` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_spectrum_find_signals` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_spectrum_screenshot` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_spectrum_text` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接 | 硬件：SDR 设备 | ① SDR |
| `sdr_sweep_scan` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，无法扫频 | 硬件：SDR 设备 | ① SDR |
| `sdr_watch_capture` | sdr_spectrum | 二类·诚实不可用 | 降级：硬件：SDR 设备｜错误: 设备未连接，无法守听 | 硬件：SDR 设备 | ① SDR |
| `cma_equalize` | signal_analysis | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"cost_initial": 1.437035, "cost_final": 1.320546, "evm_before_db": 0.012, "evm_after_db": -1.059, "samples_us | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `gnss_sky_fit` | sky | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "reason": "no_satellites", "hint": "未给 frames 时会读本机最近一帧 GSV（10 秒内）；需要 NMEA GSV 帧（serial_gnss 的 g | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sky_asterism_lookup` | sky | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "reason": "星官数据里没有 'test'", "hint": "可尝试其中一些：三公、三师、五帝内座、传舍、八谷、六甲、内厨、内阶、势、勾陈、北斗、北极、华盖、四辅、大理、天乙、天厨 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sky_culture_lookup` | sky | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "matched": false, "hip": 1, "reason": "HIP 1 不在任何文化包的名称或连线里", "hint": "只报数据里真实出现的 HIP；不返回最近邻，也不猜 | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sky_gimbal_follow` | sky | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "天空动作执行器未挂载（非桌面环境），硬件未动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `sky_look_at` | sky | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "天空动作执行器未挂载（非桌面环境），硬件未动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `sky_object_lookup` | sky | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "reason": "星表里找不到 'test'", "hint": "可尝试：西名（如 Vega）、HIP 号（如 HIP 91262）、中文星名（如 织女一）。如果这是星官名请改用 sky | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `sky_receive_satellite` | sky | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "天空动作执行器未挂载（非桌面环境），硬件未动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `sky_track_satellite` | sky | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "天空动作执行器未挂载（非桌面环境），硬件未动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `sky_tune_satellite` | sky | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "天空动作执行器未挂载（非桌面环境），硬件未动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `ssdv_ccsds_decode` | ssdv_rx | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜asm=0 rs=[] mcu=0/0 jpeg=0B | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `subagent_execute` | subagent | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜{   "success": false,   "output": "",   "data": {     "depth": 1   },   "error": "模型调用失败: 离线模式（MBDSDR_OFFLINE） | 网络：外网访问/在线数据源 | ④ 网络/API |
| `time_baseline_sync` | time | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜离线模式（MBDSDR_OFFLINE）：NTP 授时需要联网，已拒绝；时间源保持系统时钟（未校准） | 网络：外网访问/在线数据源 | ④ 网络/API |
| `ui_layout_control` | ui | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "UNAVAILABLE", "reason": "UI 执行器未挂载（非桌面环境），界面未改变"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `ui_layout_undo` | ui | 二类·诚实不可用 | 降级：桌面：需在桌面端运行（UI 执行器未挂载）｜{"ok": false, "status": "EMPTY", "reason": "没有可撤销的界面动作"} | 桌面：需在桌面端运行（UI 执行器未挂载） | ② 额外硬件/外部程序 |
| `vna_list_ports` | vna | 二类·诚实不可用 | 降级：硬件：SDR 设备｜未探测到 NanoVNA（VID:PID 0x0483:0x5740）。设备未连接、被占用或无 pyserial 时均为此诚实空态。 | 硬件：SDR 设备 | ② 额外硬件/外部程序 |
| `vna_sweep` | vna | 二类·诚实不可用 | 降级：硬件：SDR 设备｜扫频未执行（无可用设备或参数被拒）：未探测到 NanoVNA（VID:PID 0x0483:0x5740）。 请用 --port 显式指定串口（Linux /dev/ttyACM0，Windows COMx），并确认 U | 硬件：SDR 设备 | ② 额外硬件/外部程序 |
| `git_clone_repo` | web | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜离线模式（MBDSDR_OFFLINE）：git clone 需要联网，已拒绝；工作区 repos/ 下已有的仓库仍可直接使用 | 网络：外网访问/在线数据源 | ④ 网络/API |
| `web_fetch_url` | web | 二类·诚实不可用 | 降级：网络：外网访问/在线数据源｜离线模式（MBDSDR_OFFLINE）：web_fetch_url 需要联网，已拒绝；本工具无本地缓存可降级（离线请用本地文件/SDR 数据） | 网络：外网访问/在线数据源 | ④ 网络/API |
| `headset_command_status` | 头显编排 | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "error": "command_not_found", "http_status": 404} | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `headset_latest_pointing` | 头显编排 | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "error": "gateway_not_configured", "message": "指向回传只存在于设备网关进程内，请设置 MBDSDR_DEVICE_GATEWAY_URL", " | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `headset_send_command` | 头显编排 | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜{"ok": false, "error": "manual_gate_required", "code": "manual_gate_required", "gated": true, "policy": "ask", | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `pointing_approve` | 指向会话 | 二类·诚实不可用 | 降级：硬件：赤道仪/望远镜（Alpaca）｜{"error": "hardware_unavailable", "message": "未注入真实云台/赤道仪/解算器会话工厂；拒绝模拟指向或宣称运动。", "stage": "await_coarse_approv | 硬件：赤道仪/望远镜（Alpaca） | ② 额外硬件/外部程序 |
| `observation_decode_product` | 观测会话 | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 observation_decode_product：缺少外部确认（未提供一次性 confirm_token）。模型自报的 arm_manual 不构成确认。 | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `observation_point_target` | 观测会话 | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 observation_point_target：缺少外部确认（未提供一次性 confirm_token）。模型自报的 arm_manual 不构成确认。 | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `observation_tune_and_record` | 观测会话 | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜未执行 observation_tune_and_record：缺少外部确认（未提供一次性 confirm_token）。模型自报的 arm_manual 不构成确认。 | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `phone_capture_fetch` | 观测会话 | 二类·诚实不可用 | 降级：人工确认：arm_manual 安全门｜{"ok": false, "error": "manual_gate_required", "code": "manual_gate_required", "gated": true, "policy": "ask", | 人工确认：arm_manual 安全门 | ⑤ 人工确认 |
| `phone_capture_list` | 观测会话 | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "error": "gateway_not_configured", "message": "需要 MBDSDR_DEVICE_GATEWAY_URL 与 MBDSDR_DEVICE_OPER | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `phone_sensor_snapshot` | 观测会话 | 二类·诚实不可用 | 降级：有效输入：合成替身不满足该工具的输入要求｜{"ok": false, "error": "gateway_not_configured", "message": "需要 MBDSDR_DEVICE_GATEWAY_URL 与 MBDSDR_DEVICE_OPER | 有效输入：合成替身不满足该工具的输入要求 | ③ 真样本 |
| `cantenna_design` | acquisition | 一类·真跑 | OK（299 字符，data=有） |  | — |
| `dish_gain` | acquisition | 一类·真跑 | OK（77 字符，data=有） |  | — |
| `fe_diagnose` | acquisition | 一类·真跑 | OK（742 字符，data=有） |  | — |
| `fe_link_budget` | acquisition | 一类·真跑 | OK（235 字符，data=有） |  | — |
| `geo_pointing` | acquisition | 一类·真跑 | OK（92 字符，data=有） |  | — |
| `pointing_tolerance` | acquisition | 一类·真跑 | OK（79 字符，data=有） |  | — |
| `rx_acceptance` | acquisition | 一类·真跑 | OK（919 字符，data=有） |  | — |
| `sat_rx_profile` | acquisition | 一类·真跑 | OK（245 字符，data=有） |  | — |
| `telemetry_rx_chain` | acquisition | 一类·真跑 | OK（454 字符，data=有） |  | — |
| `iq_manifest_audit` | ai | 一类·真跑 | OK（797 字符，data=有） |  | — |
| `amr_add_sample` | amr | 一类·真跑 | OK（25 字符，data=无） |  | — |
| `amr_stats` | amr | 一类·真跑 | OK（320 字符，data=有） |  | — |
| `astro_altaz_to_equatorial` | astronomy | 一类·真跑 | OK（145 字符，data=有） |  | — |
| `astro_antenna_params` | astronomy | 一类·真跑 | OK（245 字符，data=有） |  | — |
| `astro_compute_airmass` | astronomy | 一类·真跑 | OK（20 字符，data=无） |  | — |
| `astro_compute_refraction` | astronomy | 一类·真跑 | OK（92 字符，data=无） |  | — |
| `astro_equatorial_to_altaz` | astronomy | 一类·真跑 | OK（208 字符，data=有） |  | — |
| `astro_get_observer` | astronomy | 一类·真跑 | OK（273 字符，data=有） |  | — |
| `astro_night_plan` | astronomy | 一类·真跑 | OK（7150 字符，data=有） |  | — |
| `astro_pointing_guidance` | astronomy | 一类·真跑 | OK（618 字符，data=有） |  | — |
| `astro_resolve_pointing` | astronomy | 一类·真跑 | OK（1000 字符，data=有） |  | — |
| `astro_set_observer` | astronomy | 一类·真跑 | OK（101 字符，data=无） |  | — |
| `astro_time_info` | astronomy | 一类·真跑 | OK（190 字符，data=有） |  | — |
| `astro_visible_objects` | astronomy | 一类·真跑 | OK（8195 字符，data=有） |  | — |
| `dab_fic_decode` | broadcast | 一类·真跑 | OK（78 字符，data=有） |  | — |
| `hdradio_decode_iq` | broadcast | 一类·真跑 | OK（58 字符，data=有） |  | — |
| `hdradio_frame_parse` | broadcast | 一类·真跑 | OK（29 字符，data=有） |  | — |
| `hdradio_ofdm_demod` | broadcast | 一类·真跑 | OK（69 字符，data=有） |  | — |
| `baseband_save` | capture | 一类·真跑 | OK（386 字符，data=有） |  | — |
| `code_git_status` | code_editor | 一类·真跑 | OK（776 字符，data=有） |  | — |
| `code_hot_reload` | code_editor | 一类·真跑 | OK（15 字符，data=无） |  | — |
| `code_list_edits` | code_editor | 一类·真跑 | OK（2 字符，data=无） |  | — |
| `code_read_file` | code_editor | 一类·真跑 | OK（8180 字符，data=无） |  | — |
| `code_run_tests` | code_editor | 一类·真跑 | OK（50 字符，data=有） |  | — |
| `code_stats` | code_editor | 一类·真跑 | OK（206 字符，data=有） |  | — |
| `coord_ecef_to_eci` | coord | 一类·真跑 | OK（101 字符，data=有） |  | — |
| `coord_ecef_to_enu` | coord | 一类·真跑 | OK（22 字符，data=有） |  | — |
| `coord_ecef_to_geodetic` | coord | 一类·真跑 | OK（44 字符，data=有） |  | — |
| `coord_eci_to_ecef` | coord | 一类·真跑 | OK（100 字符，data=有） |  | — |
| `coord_enu_to_az_el` | coord | 一类·真跑 | OK（20 字符，data=有） |  | — |
| `coord_geodetic_to_ecef` | coord | 一类·真跑 | OK（63 字符，data=有） |  | — |
| `acars_msk_demod` | decode | 一类·真跑 | OK（44 字符，data=有） |  | — |
| `acars_parse_message` | decode | 一类·真跑 | OK（38 字符，data=有） |  | — |
| `adsb_decode_iq` | decode | 一类·真跑 | OK（257 字符，data=有） |  | — |
| `afsk_demodulate` | decode | 一类·真跑 | OK（26 字符，data=有） |  | — |
| `aprs_decode_audio` | decode | 一类·真跑 | OK（26 字符，data=有） |  | — |
| `aprs_parse` | decode | 一类·真跑 | OK（308 字符，data=有） |  | — |
| `apt_decode_audio` | decode | 一类·真跑 | OK（45 字符，data=有） |  | — |
| `ax25_decode` | decode | 一类·真跑 | OK（142 字符，data=有） |  | — |
| `ccsds_decode_bits` | decode | 一类·真跑 | OK（26 字符，data=有） |  | — |
| `ccsds_decode_iq` | decode | 一类·真跑 | OK（115 字符，data=有） |  | — |
| `ccsds_encode_frame` | decode | 一类·真跑 | OK（51 字符，data=有） |  | — |
| `cw_decode_audio` | decode | 一类·真跑 | OK（2580 字符，data=有） |  | — |
| `fst4_encode` | decode | 一类·真跑 | OK（566 字符，data=有） |  | — |
| `fst4_ldpc_decode` | decode | 一类·真跑 | OK（767 字符，data=有） |  | — |
| `ft8_decode_audio` | decode | 一类·真跑 | OK（45 字符，data=有） |  | — |
| `ft8_encode` | decode | 一类·真跑 | OK（329 字符，data=有） |  | — |
| `ft8_ldpc_decode` | decode | 一类·真跑 | OK（859 字符，data=有） |  | — |
| `ft8_soft_decode` | decode | 一类·真跑 | OK（330 字符，data=有） |  | — |
| `ft8_unpack_callsign` | decode | 一类·真跑 | OK（34 字符，data=有） |  | — |
| `ft8_unpack_message` | decode | 一类·真跑 | OK（98 字符，data=有） |  | — |
| `rds_decode_mpx` | decode | 一类·真跑 | OK（45 字符，data=有） |  | — |
| `demod_analog_audio` | demod | 一类·真跑 | OK（125 字符，data=有） |  | — |
| `demod_wfm_stereo` | demod | 一类·真跑 | OK（80 字符，data=有） |  | — |
| `dsd_decode_iq` | digital | 一类·真跑 | OK（42 字符，data=有） |  | — |
| `fourfsk_demod` | digital | 一类·真跑 | OK（48 字符，data=有） |  | — |
| `p25_decode` | digital | 一类·真跑 | OK（37 字符，data=有） |  | — |
| `feldhell_decode` | digital_mode | 一类·真跑 | OK（33 字符，data=有） |  | — |
| `mfsk_decode` | digital_mode | 一类·真跑 | OK（81 字符，data=有） |  | — |
| `psk31_decode` | digital_mode | 一类·真跑 | OK（35 字符，data=有） |  | — |
| `psk31_encode` | digital_mode | 一类·真跑 | OK（79 字符，data=有） |  | — |
| `rtty_decode` | digital_mode | 一类·真跑 | OK（34 字符，data=有） |  | — |
| `baudot_decode` | digital_modes | 一类·真跑 | OK（18 字符，data=有） |  | — |
| `baudot_encode` | digital_modes | 一类·真跑 | OK（31 字符，data=有） |  | — |
| `bell103_demodulate_text` | digital_modes | 一类·真跑 | OK（30 字符，data=有） |  | — |
| `bell103_modulate_text` | digital_modes | 一类·真跑 | OK（64 字符，data=有） |  | — |
| `digital_mode_frequencies` | digital_modes | 一类·真跑 | OK（455 字符，data=无） |  | — |
| `digital_mode_params` | digital_modes | 一类·真跑 | OK（52 字符，data=无） |  | — |
| `fsk_demodulate` | digital_modes | 一类·真跑 | OK（45 字符，data=有） |  | — |
| `fsk_modulate` | digital_modes | 一类·真跑 | OK（37 字符，data=有） |  | — |
| `minimodem_decode_audio` | digital_modes | 一类·真跑 | OK（33 字符，data=有） |  | — |
| `wsjtx_read_decodes` | digital_modes | 一类·真跑 | OK（137 字符，data=无） |  | — |
| `m17_4fsk_roundtrip` | digital_voice | 一类·真跑 | OK（209 字符，data=有） |  | — |
| `m17_conv_roundtrip` | digital_voice | 一类·真跑 | OK（159 字符，data=有） |  | — |
| `m17_crc16` | digital_voice | 一类·真跑 | OK（134 字符，data=有） |  | — |
| `m17_lsf_build` | digital_voice | 一类·真跑 | OK（172 字符，data=有） |  | — |
| `p25_imbe_parse` | digital_voice | 一类·真跑 | OK（204 字符，data=有） |  | — |
| `p25_nid_decode` | digital_voice | 一类·真跑 | OK（195 字符，data=有） |  | — |
| `p25_nid_roundtrip` | digital_voice | 一类·真跑 | OK（156 字符，data=有） |  | — |
| `p25_phase2_info` | digital_voice | 一类·真跑 | OK（284 字符，data=有） |  | — |
| `sdrtrunk_affiliation` | digital_voice | 一类·真跑 | OK（118 字符，data=有） |  | — |
| `sdrtrunk_channel_grant` | digital_voice | 一类·真跑 | OK（119 字符，data=有） |  | — |
| `sdrtrunk_snapshot` | digital_voice | 一类·真跑 | OK（275 字符，data=有） |  | — |
| `sdrtrunk_state_transition` | digital_voice | 一类·真跑 | OK（160 字符，data=有） |  | — |
| `doppler_from_frequency` | doppler | 一类·真跑 | OK（55 字符，data=有） |  | — |
| `doppler_to_frequency` | doppler | 一类·真跑 | OK（55 字符，data=有） |  | — |
| `agc2_process` | dsp | 一类·真跑 | OK（48 字符，data=有） |  | — |
| `diff_decode` | dsp | 一类·真跑 | OK（20 字符，data=有） |  | — |
| `diff_encode` | dsp | 一类·真跑 | OK（20 字符，data=有） |  | — |
| `downchannelize` | dsp | 一类·真跑 | OK（43 字符，data=有） |  | — |
| `dsp_engine_create` | dsp | 一类·真跑 | OK（61 字符，data=有） |  | — |
| `fft_filter` | dsp | 一类·真跑 | OK（69 字符，data=有） |  | — |
| `fft_filter_design` | dsp | 一类·真跑 | OK（58 字符，data=有） |  | — |
| `fir_filter` | dsp | 一类·真跑 | OK（53 字符，data=有） |  | — |
| `iq_freq_track` | dsp | 一类·真跑 | OK（30 字符，data=有） |  | — |
| `pfb_resample` | dsp | 一类·真跑 | OK（50 字符，data=有） |  | — |
| `rational_resample` | dsp | 一类·真跑 | OK（70 字符，data=有） |  | — |
| `afsk_modulate` | encode | 一类·真跑 | OK（101 字符，data=有） |  | — |
| `ax25_encode` | encode | 一类·真跑 | OK（152 字符，data=有） |  | — |
| `evolution_commit` | evolution | 一类·真跑 | OK（31 字符，data=无） |  | — |
| `evolution_evaluate` | evolution | 一类·真跑 | OK（28 字符，data=有） |  | — |
| `evolution_history` | evolution | 一类·真跑 | OK（789 字符，data=有） |  | — |
| `evolution_propose` | evolution | 一类·真跑 | OK（78 字符，data=无） |  | — |
| `evolution_rollback` | evolution | 一类·真跑 | OK（58 字符，data=无） |  | — |
| `evolution_status` | evolution | 一类·真跑 | OK（70 字符，data=无） |  | — |
| `bch_decode` | fec | 一类·真跑 | OK（12 字符，data=有） |  | — |
| `bch_encode` | fec | 一类·真跑 | OK（19 字符，data=有） |  | — |
| `bch_generator` | fec | 一类·真跑 | OK（29 字符，data=有） |  | — |
| `file_change_changelog` | file_tracker | 一类·真跑 | OK（8197 字符，data=无） |  | — |
| `file_change_history` | file_tracker | 一类·真跑 | OK（1945 字符，data=有） |  | — |
| `file_change_revert` | file_tracker | 一类·真跑 | OK（483 字符，data=有） |  | — |
| `file_change_stats` | file_tracker | 一类·真跑 | OK（284 字符，data=有） |  | — |
| `file_change_track` | file_tracker | 一类·真跑 | OK（296 字符，data=有） |  | — |
| `gimbal_connect` | gimbal | 一类·真跑 | OK（41 字符，data=无） |  | — |
| `gimbal_modes` | gimbal | 一类·真跑 | OK（333 字符，data=无） |  | — |
| `gimbal_point` | gimbal | 一类·真跑 | OK（125 字符，data=无） |  | — |
| `gimbal_read_pose` | gimbal | 一类·真跑 | OK（92 字符，data=无） |  | — |
| `gimbal_stop` | gimbal | 一类·真跑 | OK（21 字符，data=无） |  | — |
| `gimbal_track_satellite` | gimbal | 一类·真跑 | OK（125 字符，data=无） |  | — |
| `ecef_to_llh` | gnss | 一类·真跑 | OK（154 字符，data=有） |  | — |
| `gps_ephemeris_satpos` | gnss | 一类·真跑 | OK（62 字符，data=有） |  | — |
| `gps_nav_decode` | gnss | 一类·真跑 | OK（53 字符，data=有） |  | — |
| `gps_pvt_solve` | gnss | 一类·真跑 | OK（67 字符，data=有） |  | — |
| `gps_time_to_utc` | gnss | 一类·真跑 | OK（146 字符，data=有） |  | — |
| `how_validate` | gnss | 一类·真跑 | OK（133 字符，data=有） |  | — |
| `nav_bit_sync` | gnss | 一类·真跑 | OK（323 字符，data=有） |  | — |
| `ntrip_connect` | gnss | 一类·真跑 | OK（85 字符，data=有） |  | — |
| `rinex_parse` | gnss | 一类·真跑 | OK（36 字符，data=有） |  | — |
| `spp_locate` | gnss | 一类·真跑 | OK（760 字符，data=有） |  | — |
| `subframe_assemble` | gnss | 一类·真跑 | OK（39 字符，data=有） |  | — |
| `gnss_direction_find` | gnss_monitor | 一类·真跑 | OK（129 字符，data=有） |  | — |
| `gnss_monitor_all` | gnss_monitor | 一类·真跑 | OK（814 字符，data=无） |  | — |
| `gnss_monitor_band` | gnss_monitor | 一类·真跑 | OK（223 字符，data=无） |  | — |
| `guardian_list` | guardian | 一类·真跑 | OK（2 字符，data=无） |  | — |
| `guardian_rollback` | guardian | 一类·真跑 | OK（11 字符，data=无） |  | — |
| `guardian_status` | guardian | 一类·真跑 | OK（119 字符，data=无） |  | — |
| `instrument_list` | hal | 一类·真跑 | OK（508 字符，data=无） |  | — |
| `platform_info` | hal | 一类·真跑 | OK（130 字符，data=无） |  | — |
| `sdr_connect_hardware` | hal | 一类·真跑 | OK（51 字符，data=无） |  | — |
| `sdr_list_hardware` | hal | 一类·真跑 | OK（1913 字符，data=无） |  | — |
| `ardop_build_frame` | ham_modes | 一类·真跑 | OK（43 字符，data=有） |  | — |
| `ardop_constellation` | ham_modes | 一类·真跑 | OK（39 字符，data=有） |  | — |
| `ardop_state_machine` | ham_modes | 一类·真跑 | OK（77 字符，data=有） |  | — |
| `js8_decode_message` | ham_modes | 一类·真跑 | OK（36 字符，data=有） |  | — |
| `js8_encode_message` | ham_modes | 一类·真跑 | OK（72 字符，data=有） |  | — |
| `js8_submodes` | ham_modes | 一类·真跑 | OK（60 字符，data=有） |  | — |
| `pat_b2f_decode` | ham_modes | 一类·真跑 | OK（68 字符，data=有） |  | — |
| `pat_b2f_encode` | ham_modes | 一类·真跑 | OK（32 字符，data=有） |  | — |
| `pat_list_transports` | ham_modes | 一类·真跑 | OK（765 字符，data=有） |  | — |
| `pat_mid_list` | ham_modes | 一类·真跑 | OK（19 字符，data=有） |  | — |
| `xastir_decode_frame` | ham_modes | 一类·真跑 | OK（37 字符，data=有） |  | — |
| `xastir_encode_object` | ham_modes | 一类·真跑 | OK（40 字符，data=有） |  | — |
| `xastir_geofence` | ham_modes | 一类·真跑 | OK（24 字符，data=有） |  | — |
| `judge_evaluate` | judge | 一类·真跑 | OK（400 字符，data=有） |  | — |
| `judge_history` | judge | 一类·真跑 | OK（444 字符，data=有） |  | — |
| `judge_stats` | judge | 一类·真跑 | OK（347 字符，data=有） |  | — |
| `learning_experiences` | learning | 一类·真跑 | OK（5967 字符，data=有） |  | — |
| `learning_patterns` | learning | 一类·真跑 | OK（2 字符，data=无） |  | — |
| `learning_record` | learning | 一类·真跑 | OK（270 字符，data=有） |  | — |
| `learning_stats` | learning | 一类·真跑 | OK（357 字符，data=有） |  | — |
| `memory_search` | memory | 一类·真跑 | OK（2926 字符，data=有） |  | — |
| `memory_write` | memory | 一类·真跑 | OK（12 字符，data=无） |  | — |
| `context_status` | meta | 一类·真跑 | OK（109 字符，data=有） |  | — |
| `list_models` | meta | 一类·真跑 | OK（4 字符，data=有） |  | — |
| `list_tools` | meta | 一类·真跑 | OK（8175 字符，data=有） |  | — |
| `model_status` | meta | 一类·真跑 | OK（170 字符，data=有） |  | — |
| `switch_model` | meta | 一类·真跑 | OK（31 字符，data=无） |  | — |
| `tool_log` | meta | 一类·真跑 | OK（173 字符，data=有） |  | — |
| `gmsk_demodulate` | modem | 一类·真跑 | OK（15 字符，data=有） |  | — |
| `gmsk_modulate` | modem | 一类·真跑 | OK（32 字符，data=有） |  | — |
| `constellation_metrics` | modulation | 一类·真跑 | OK（66 字符，data=有） |  | — |
| `demodulate_symbols` | modulation | 一类·真跑 | OK（31 字符，data=有） |  | — |
| `eye_diagram` | modulation | 一类·真跑 | OK（70 字符，data=有） |  | — |
| `link_ber_test` | modulation | 一类·真跑 | OK（58 字符，data=有） |  | — |
| `measure_ber` | modulation | 一类·真跑 | OK（38 字符，data=有） |  | — |
| `modulate_symbols` | modulation | 一类·真跑 | OK（40 字符，data=有） |  | — |
| `pulse_shape_taps` | modulation | 一类·真跑 | OK（51 字符，data=有） |  | — |
| `afsk1200_demod` | multimon | 一类·真跑 | OK（1359 字符，data=有） |  | — |
| `dtmf_decode` | multimon | 一类·真跑 | OK（31 字符，data=有） |  | — |
| `pocsag_bch_correct` | multimon | 一类·真跑 | OK（100 字符，data=有） |  | — |
| `pocsag_decode` | multimon | 一类·真跑 | OK（15 字符，data=有） |  | — |
| `zvei_decode` | multimon | 一类·真跑 | OK（34 字符，data=有） |  | — |
| `gis_bearing` | new_spacetime | 一类·真跑 | OK（96 字符，data=无） |  | — |
| `gis_destination` | new_spacetime | 一类·真跑 | OK（95 字符，data=无） |  | — |
| `gis_distance` | new_spacetime | 一类·真跑 | OK（111 字符，data=无） |  | — |
| `gnss_parse_rmc` | new_spacetime | 一类·真跑 | OK（27 字符，data=无） |  | — |
| `gnss_system_info` | new_spacetime | 一类·真跑 | OK（361 字符，data=无） |  | — |
| `pnt_get_state` | new_spacetime | 一类·真跑 | OK（37 字符，data=无） |  | — |
| `pnt_update_source` | new_spacetime | 一类·真跑 | OK（186 字符，data=无） |  | — |
| `satellite_predict_all` | new_spacetime | 一类·真跑 | OK（89 字符，data=无） |  | — |
| `satellite_predict_pass` | new_spacetime | 一类·真跑 | OK（100 字符，data=无） |  | — |
| `satellite_receive_plan` | new_spacetime | 一类·真跑 | OK（2276 字符，data=有） |  | — |
| `sky_view_visible` | new_spacetime | 一类·真跑 | OK（90 字符，data=无） |  | — |
| `time_get_info` | new_spacetime | 一类·真跑 | OK（124 字符，data=无） |  | — |
| `time_ntp_sync` | new_spacetime | 一类·真跑 | OK（78 字符，data=无） |  | — |
| `observation_export` | observation | 一类·真跑 | OK（109 字符，data=无） |  | — |
| `calibrate_time_offset` | orbit | 一类·真跑 | OK（56 字符，data=有） |  | — |
| `doppler_tune_frequency` | orbit | 一类·真跑 | OK（351 字符，data=有） |  | — |
| `initial_orbit_laplace` | orbit | 一类·真跑 | OK（530 字符，data=有） |  | — |
| `lro_track` | orbit | 一类·真跑 | OK（51 字符，data=有） |  | — |
| `orbit_propagate_stm_j2` | orbit | 一类·真跑 | OK（615 字符，data=有） |  | — |
| `predict_satellite_passes` | orbit | 一类·真跑 | OK（180 字符，data=有） |  | — |
| `propagate_state_stm` | orbit | 一类·真跑 | OK（34 字符，data=有） |  | — |
| `pseudorange_rate_model` | orbit | 一类·真跑 | OK（28 字符，data=有） |  | — |
| `rls_update` | orbit | 一类·真跑 | OK（53 字符，data=有） |  | — |
| `satellite_now_pointing` | orbit | 一类·真跑 | OK（395 字符，data=有） |  | — |
| `satellite_pass_windows` | orbit | 一类·真跑 | OK（8199 字符，data=有） |  | — |
| `tle_state_ecef` | orbit | 一类·真跑 | OK（66 字符，data=有） |  | — |
| `sdr_plan` | planning | 一类·真跑 | OK（80 字符，data=无） |  | — |
| `sdr_spill_read` | planning | 一类·真跑 | OK（34 字符，data=无） |  | — |
| `sdr_spill_save` | planning | 一类·真跑 | OK（104 字符，data=无） |  | — |
| `sdr_todo` | planning | 一类·真跑 | OK（29 字符，data=无） |  | — |
| `ar_pointing_guidance` | pose | 一类·真跑 | OK（278 字符，data=有） |  | — |
| `ar_project_satellite` | pose | 一类·真跑 | OK（234 字符，data=有） |  | — |
| `pose_get` | pose | 一类·真跑 | OK（312 字符，data=有） |  | — |
| `pose_update_gps` | pose | 一类·真跑 | OK（313 字符，data=有） |  | — |
| `pose_update_imu` | pose | 一类·真跑 | OK（308 字符，data=有） |  | — |
| `crc_check` | protocol | 一类·真跑 | OK（83 字符，data=有） |  | — |
| `field_extract` | protocol | 一类·真跑 | OK（8 字符，data=有） |  | — |
| `frame_layout_spec_load` | protocol | 一类·真跑 | OK（105 字符，data=有） |  | — |
| `audio_input_list` | radio_control | 一类·真跑 | OK（设备枚举，data=无） |  | — |
| `audio_record` | radio_control | 一类·真跑 | OK（WAV 落盘，data=有） |  | — |
| `morse_decode` | radio_control | 一类·真跑 | OK（54 字符，data=有） |  | — |
| `morse_encode` | radio_control | 一类·真跑 | OK（54 字符，data=有） |  | — |
| `radio_connect` | radio_control | 一类·真跑 | OK（189 字符，data=无） |  | — |
| `radio_list_ports` | radio_control | 一类·真跑 | OK（52 字符，data=无） |  | — |
| `radio_ptt` | radio_control | 一类·真跑 | OK（27 字符，data=无） |  | — |
| `radio_set_frequency` | radio_control | 一类·真跑 | OK（51 字符，data=无） |  | — |
| `radio_set_mode` | radio_control | 一类·真跑 | OK（28 字符，data=无） |  | — |
| `rds_decode_groups` | rds_decoder | 一类·真跑 | OK（74 字符，data=有） |  | — |
| `rds_extract_ps_rt` | rds_decoder | 一类·真跑 | OK（104 字符，data=有） |  | — |
| `r2cloud_recording_meta` | sat_groundstation | 一类·真跑 | OK（8 字符，data=有） |  | — |
| `r2cloud_schedule` | sat_groundstation | 一类·真跑 | OK（20 字符，data=有） |  | — |
| `satnogs_doppler_plan` | sat_groundstation | 一类·真跑 | OK（27 字符，data=有） |  | — |
| `satnogs_list_modes` | sat_groundstation | 一类·真跑 | OK（18 字符，data=有） |  | — |
| `sdrangel_firedetector` | sat_groundstation | 一类·真跑 | OK（9 字符，data=有） |  | — |
| `sdrangel_remotecontrol` | sat_groundstation | 一类·真跑 | OK（22 字符，data=有） |  | — |
| `frame_layout_list` | sat_profile | 一类·真跑 | OK（111 字符，data=有） |  | — |
| `frame_layout_load` | sat_profile | 一类·真跑 | OK（819 字符，data=有） |  | — |
| `sat_profile_list` | sat_profile | 一类·真跑 | OK（120 字符，data=有） |  | — |
| `sat_profile_load` | sat_profile | 一类·真跑 | OK（729 字符，data=有） |  | — |
| `array_correlator_df` | satellite | 一类·真跑 | OK（255 字符，data=有） |  | — |
| `df_amplitude_compare` | satellite | 一类·真跑 | OK（194 字符，data=有） |  | — |
| `doppler_calc` | satellite | 一类·真跑 | OK（241 字符，data=有） |  | — |
| `fy3_hrpt_decode` | satellite | 一类·真跑 | OK（22 字符，data=有） |  | — |
| `fy3_pass_predict` | satellite | 一类·真跑 | OK（44 字符，data=有） |  | — |
| `gps_prn_sequence` | satellite | 一类·真跑 | OK（382 字符，data=有） |  | — |
| `interferometry_resolution` | satellite | 一类·真跑 | OK（391 字符，data=有） |  | — |
| `lro_doppler_predict` | satellite | 一类·真跑 | OK（222 字符，data=无） |  | — |
| `lro_od_demo` | satellite | 一类·真跑 | OK（238 字符，data=无） |  | — |
| `lro_orbit_info` | satellite | 一类·真跑 | OK（282 字符，data=无） |  | — |
| `lrpt_decode_full` | satellite | 一类·真跑 | OK（7 字符，data=有） |  | — |
| `meteor_demod_setup` | satellite | 一类·真跑 | OK（284 字符，data=无） |  | — |
| `meteor_get_params` | satellite | 一类·真跑 | OK（185 字符，data=无） |  | — |
| `meteor_list_satellites` | satellite | 一类·真跑 | OK（1810 字符，data=无） |  | — |
| `multistation_tdoa_fix` | satellite | 一类·真跑 | OK（673 字符，data=有） |  | — |
| `sat_archive_get` | satellite | 一类·真跑 | OK（4473 字符，data=有） |  | — |
| `sat_compose_falsecolor` | satellite | 一类·真跑 | OK（26 字符，data=有） |  | — |
| `sat_link_get` | satellite | 一类·真跑 | OK（670 字符，data=有） |  | — |
| `sat_link_identify` | satellite | 一类·真跑 | OK（51 字符，data=有） |  | — |
| `sat_link_list` | satellite | 一类·真跑 | OK（128 字符，data=有） |  | — |
| `sat_link_tuning` | satellite | 一类·真跑 | OK（29 字符，data=有） |  | — |
| `sat_pass_predict` | satellite | 一类·真跑 | OK（1575 字符，data=有） |  | — |
| `sat_project_image` | satellite | 一类·真跑 | OK（25 字符，data=有） |  | — |
| `sat_rx_diagnose` | satellite | 一类·真跑 | OK（276 字符，data=有） |  | — |
| `satdump_check` | satellite | 一类·真跑 | OK（202 字符，data=无） |  | — |
| `satdump_list_sats` | satellite | 一类·真跑 | OK（704 字符，data=无） |  | — |
| `sgp4_propagate` | satellite | 一类·真跑 | OK（235 字符，data=有） |  | — |
| `tc_build_frame` | satellite | 一类·真跑 | OK（31 字符，data=有） |  | — |
| `tc_frame_parse` | satellite | 一类·真跑 | OK（27 字符，data=有） |  | — |
| `tle_parse` | satellite | 一类·真跑 | OK（401 字符，data=有） |  | — |
| `scheduler_add` | scheduler | 一类·真跑 | OK（38 字符，data=无） |  | — |
| `scheduler_disable` | scheduler | 一类·真跑 | OK（5 字符，data=无） |  | — |
| `scheduler_enable` | scheduler | 一类·真跑 | OK（5 字符，data=无） |  | — |
| `scheduler_list` | scheduler | 一类·真跑 | OK（8183 字符，data=有） |  | — |
| `scheduler_status` | scheduler | 一类·真跑 | OK（8187 字符，data=无） |  | — |
| `scheduler_tick` | scheduler | 一类·真跑 | OK（11 字符，data=无） |  | — |
| `bladerf_get_freq_range` | sdr | 一类·真跑 | OK（291 字符，data=有） |  | — |
| `bladerf_list_gains` | sdr | 一类·真跑 | OK（3312 字符，data=有） |  | — |
| `bladerf_set_params` | sdr | 一类·真跑 | OK（949 字符，data=有） |  | — |
| `hackrf_get_freq_range` | sdr | 一类·真跑 | OK（280 字符，data=有） |  | — |
| `hackrf_list_gains` | sdr | 一类·真跑 | OK（1829 字符，data=有） |  | — |
| `hackrf_set_params` | sdr | 一类·真跑 | OK（270 字符，data=有） |  | — |
| `limesdr_get_freq_range` | sdr | 一类·真跑 | OK（492 字符，data=有） |  | — |
| `limesdr_list_gains` | sdr | 一类·真跑 | OK（1700 字符，data=有） |  | — |
| `limesdr_set_params` | sdr | 一类·真跑 | OK（383 字符，data=有） |  | — |
| `osmosdr_create_source` | sdr | 一类·真跑 | OK（329 字符，data=有） |  | — |
| `osmosdr_get_gain_ranges` | sdr | 一类·真跑 | OK（96 字符，data=有） |  | — |
| `osmosdr_list_devices` | sdr | 一类·真跑 | OK（2 字符，data=有） |  | — |
| `rtlsdr_get_freq_range` | sdr | 一类·真跑 | OK（353 字符，data=有） |  | — |
| `rtlsdr_list_gains` | sdr | 一类·真跑 | OK（617 字符，data=有） |  | — |
| `rtlsdr_set_params` | sdr | 一类·真跑 | OK（580 字符，data=有） |  | — |
| `openapi_list_apis` | sdr_ai | 一类·真跑 | OK（309 字符，data=无） |  | — |
| `energy_sense` | sdr_analysis | 一类·真跑 | OK（164 字符，data=无） |  | — |
| `estimate_ppm_offset` | sdr_analysis | 一类·真跑 | OK（246 字符，data=有） |  | — |
| `sdr_analyze_recording` | sdr_analysis | 一类·真跑 | OK（391 字符，data=无） |  | — |
| `sdr_cfo_correct` | sdr_analysis | 一类·真跑 | OK（293 字符，data=无） |  | — |
| `signal_extract_features` | sdr_analysis | 一类·真跑 | OK（156 字符，data=无） |  | — |
| `signal_identify_modulation` | sdr_analysis | 一类·真跑 | OK（169 字符，data=无） |  | — |
| `meteor_viterbi_decode` | sdr_decode | 一类·真跑 | OK（131 字符，data=有） |  | — |
| `sdr_decode_adsb` | sdr_decode | 一类·真跑 | OK（35 字符，data=无） |  | — |
| `sdr_decode_aprs` | sdr_decode | 一类·真跑 | OK（40 字符，data=无） |  | — |
| `sdr_decode_sstv` | sdr_decode | 一类·真跑 | OK（106 字符，data=无） |  | — |
| `gqrx_receiver_create` | sdr_demod | 一类·真跑 | OK（216 字符，data=有） |  | — |
| `hdsdr_bandwidth_preset` | sdr_demod | 一类·真跑 | OK（167 字符，data=有） |  | — |
| `sdr_play_audio` | sdr_demod | 一类·真跑 | OK（66 字符，data=无） |  | — |
| `sdr_bookmark_add` | sdr_device | 一类·真跑 | OK（34 字符，data=无） |  | — |
| `sdr_bookmark_list` | sdr_device | 一类·真跑 | OK（8189 字符，data=无） |  | — |
| `sdr_disconnect` | sdr_device | 一类·真跑 | OK（8 字符，data=无） |  | — |
| `sdr_fm_preset` | sdr_device | 一类·真跑 | OK（83 字符，data=有） |  | — |
| `sdr_list_devices` | sdr_device | 一类·真跑 | OK（2 字符，data=无） |  | — |
| `sdr_open_iq_file` | sdr_device | 一类·真跑 | OK（119 字符，data=无） |  | — |
| `sdr_preconnect` | sdr_device | 一类·真跑 | OK（118 字符，data=无） |  | — |
| `sdr_status` | sdr_device | 一类·真跑 | OK（8 字符，data=无） |  | — |
| `agc_process` | sdr_dsp | 一类·真跑 | OK（134 字符，data=有） |  | — |
| `iq_correct` | sdr_dsp | 一类·真跑 | OK（214 字符，data=有） |  | — |
| `owrx_fft_average` | sdr_dsp | 一类·真跑 | OK（177 字符，data=有） |  | — |
| `owrx_plan_fft` | sdr_dsp | 一类·真跑 | OK（223 字符，data=有） |  | — |
| `sdrsharp_make_window` | sdr_dsp | 一类·真跑 | OK（224 字符，data=有） |  | — |
| `sdrsharp_spectrum_fft` | sdr_dsp | 一类·真跑 | OK（171 字符，data=有） |  | — |
| `vfo_add` | sdr_frequency | 一类·真跑 | OK（60 字符，data=无） |  | — |
| `vfo_list` | sdr_frequency | 一类·真跑 | OK（138 字符，data=无） |  | — |
| `vfo_remove` | sdr_frequency | 一类·真跑 | OK（14 字符，data=无） |  | — |
| `vfo_select` | sdr_frequency | 一类·真跑 | OK（63 字符，data=无） |  | — |
| `sdr_aprs_decode` | sdr_network | 一类·真跑 | OK（114 字符，data=有） |  | — |
| `sdr_aprs_encode` | sdr_network | 一类·真跑 | OK（223 字符，data=有） |  | — |
| `sdr_aprs_send_position` | sdr_network | 一类·真跑 | OK（352 字符，data=无） |  | — |
| `sdr_decode_ax25` | sdr_network | 一类·真跑 | OK（113 字符，data=无） |  | — |
| `sdr_digipeater_process` | sdr_network | 一类·真跑 | OK（100 字符，data=无） |  | — |
| `sdr_encode_ax25` | sdr_network | 一类·真跑 | OK（142 字符，data=有） |  | — |
| `sdr_kiss_decode` | sdr_network | 一类·真跑 | OK（46 字符，data=有） |  | — |
| `sdr_kiss_encode` | sdr_network | 一类·真跑 | OK（183 字符，data=有） |  | — |
| `protocol_stack_decode` | sdr_protocol | 一类·真跑 | OK（176 字符，data=有） |  | — |
| `protocol_stack_list` | sdr_protocol | 一类·真跑 | OK（186 字符，data=有） |  | — |
| `protocol_stack_split_frames` | sdr_protocol | 一类·真跑 | OK（565 字符，data=有） |  | — |
| `urh_decode_iq` | sdr_protocol | 一类·真跑 | OK（887 字符，data=有） |  | — |
| `urh_demodulate` | sdr_protocol | 一类·真跑 | OK（213 字符，data=有） |  | — |
| `urh_modulate` | sdr_protocol | 一类·真跑 | OK（141 字符，data=有） |  | — |
| `urh_sync_detect` | sdr_protocol | 一类·真跑 | OK（77 字符，data=有） |  | — |
| `sdr_record_stop` | sdr_record | 一类·真跑 | OK（9 字符，data=无） |  | — |
| `sdr_recordings_list` | sdr_record | 一类·真跑 | OK（202 字符，data=有） |  | — |
| `sdr_satellite_doppler` | sdr_satellite | 一类·真跑 | OK（202 字符，data=有） |  | — |
| `sdr_satellite_passes` | sdr_satellite | 一类·真跑 | OK（991 字符，data=无） |  | — |
| `sdr_satellite_sky_view` | sdr_satellite | 一类·真跑 | OK（217 字符，data=无） |  | — |
| `inspectrum_measure_bandwidth` | sdr_spectrum | 一类·真跑 | OK（153 字符，data=有） |  | — |
| `inspectrum_measure_duty_cycle` | sdr_spectrum | 一类·真跑 | OK（129 字符，data=有） |  | — |
| `inspectrum_measure_period` | sdr_spectrum | 一类·真跑 | OK（199 字符，data=有） |  | — |
| `sdr_spectrum_pan` | sdr_spectrum | 一类·真跑 | OK（13 字符，data=无） |  | — |
| `sdr_spectrum_zoom` | sdr_spectrum | 一类·真跑 | OK（10 字符，data=无） |  | — |
| `sigutils_detect_channels` | sdr_spectrum | 一类·真跑 | OK（131 字符，data=有） |  | — |
| `sigutils_identify_modulation` | sdr_spectrum | 一类·真跑 | OK（250 字符，data=有） |  | — |
| `sigutils_peak_detector` | sdr_spectrum | 一类·真跑 | OK（74 字符，data=有） |  | — |
| `cubicsdr_drag_tune` | sdr_ui | 一类·真跑 | OK（170 字符，data=有） |  | — |
| `cubicsdr_vfo_state_machine` | sdr_ui | 一类·真跑 | OK（177 字符，data=有） |  | — |
| `cubicsdr_waterfall_colormap` | sdr_ui | 一类·真跑 | OK（207 字符，data=有） |  | — |
| `hdsdr_gain_table` | sdr_ui | 一类·真跑 | OK（375 字符，data=有） |  | — |
| `hdsdr_rf_gain` | sdr_ui | 一类·真跑 | OK（178 字符，data=有） |  | — |
| `owrx_device_bandwidth_adapt` | sdr_ui | 一类·真跑 | OK（286 字符，data=有） |  | — |
| `owrx_waterfall_colormap` | sdr_ui | 一类·真跑 | OK（161 字符，data=有） |  | — |
| `sdrsharp_list_devices` | sdr_ui | 一类·真跑 | OK（1958 字符，data=有） |  | — |
| `sdrsharp_plugin_contract` | sdr_ui | 一类·真跑 | OK（424 字符，data=有） |  | — |
| `alpha_estimate` | signal_analysis | 一类·真跑 | OK（126 字符，data=有） |  | — |
| `dehop_demod` | signal_analysis | 一类·真跑 | OK（249 字符，data=有） |  | — |
| `fhss_hop_track` | signal_analysis | 一类·真跑 | OK（168 字符，data=有） |  | — |
| `interference_assess` | signal_analysis | 一类·真跑 | OK（404 字符，data=有） |  | — |
| `jammer_generate` | signal_analysis | 一类·真跑 | OK（210 字符，data=有） |  | — |
| `modulation_classify` | signal_analysis | 一类·真跑 | OK（422 字符，data=有） |  | — |
| `symbol_rate_estimate` | signal_analysis | 一类·真跑 | OK（65 字符，data=有） |  | — |
| `skill_list` | skill | 一类·真跑 | OK（1172 字符，data=有） |  | — |
| `skill_load` | skill | 一类·真跑 | OK（600 字符，data=无） |  | — |
| `sky_calibration_save` | sky | 一类·真跑 | OK（386 字符，data=有） |  | — |
| `sky_capability_report` | sky | 一类·真跑 | OK（651 字符，data=有） |  | — |
| `sky_capability_state` | sky | 一类·真跑 | OK（906 字符，data=有） |  | — |
| `sky_dso_lookup` | sky | 一类·真跑 | OK（105 字符，data=有） |  | — |
| `sky_health` | sky | 一类·真跑 | OK（636 字符，data=有） |  | — |
| `sky_identify_at` | sky | 一类·真跑 | OK（920 字符，data=有） |  | — |
| `sky_meteor_showers` | sky | 一类·真跑 | OK（322 字符，data=有） |  | — |
| `sky_observing_sites` | sky | 一类·真跑 | OK（619 字符，data=有） |  | — |
| `sky_panorama` | sky | 一类·真跑 | OK（2407 字符，data=有） |  | — |
| `sky_pose_fuse` | sky | 一类·真跑 | OK（448 字符，data=有） |  | — |
| `sky_solve_status` | sky | 一类·真跑 | OK（224 字符，data=有） |  | — |
| `sky_tonight` | sky | 一类·真跑 | OK（2388 字符，data=有） |  | — |
| `sky_whats_here` | sky | 一类·真跑 | OK（539 字符，data=有） |  | — |
| `constellation_evm` | spectrum | 一类·真跑 | OK（105 字符，data=有） |  | — |
| `sdr_anr_denoise` | spectrum | 一类·真跑 | OK（8185 字符，data=有） |  | — |
| `sdr_constellation_scatter` | spectrum | 一类·真跑 | OK（58 字符，data=有） |  | — |
| `sdr_signal_overview` | spectrum | 一类·真跑 | OK（462 字符，data=有） |  | — |
| `sdr_spectrum_peaks` | spectrum | 一类·真跑 | OK（95 字符，data=有） |  | — |
| `sdr_squelch_gate` | spectrum | 一类·真跑 | OK（122 字符，data=有） |  | — |
| `signal_quality_stats` | spectrum | 一类·真跑 | OK（162 字符，data=有） |  | — |
| `spectrum_analyze_iq` | spectrum | 一类·真跑 | OK（225 字符，data=有） |  | — |
| `subagent_create` | subagent | 一类·真跑 | OK（49 字符，data=无） |  | — |
| `subagent_list` | subagent | 一类·真跑 | OK（667 字符，data=有） |  | — |
| `subagent_stats` | subagent | 一类·真跑 | OK（266 字符，data=有） |  | — |
| `costas_track` | sync | 一类·真跑 | OK（126 字符，data=有） |  | — |
| `fll_track` | sync | 一类·真跑 | OK（44 字符，data=有） |  | — |
| `symbol_sync_recover` | sync | 一类·真跑 | OK（36 字符，data=有） |  | — |
| `golden_assert` | testing | 一类·真跑 | OK（141 字符，data=有） |  | — |
| `time_baseline_now` | time | 一类·真跑 | OK（681 字符，data=有） |  | — |
| `time_baseline_start` | time | 一类·真跑 | OK（586 字符，data=有） |  | — |
| `time_baseline_status` | time | 一类·真跑 | OK（475 字符，data=有） |  | — |
| `time_baseline_stop` | time | 一类·真跑 | OK（557 字符，data=有） |  | — |
| `vna_analyze` | vna | 一类·真跑 | OK（1875 字符，data=有） |  | — |
| `codec2_decode` | voice | 一类·真跑 | OK（43 字符，data=有） |  | — |
| `codec2_encode` | voice | 一类·真跑 | OK（50 字符，data=有） |  | — |
| `freedv_demodulate` | voice | 一类·真跑 | OK（66 字符，data=有） |  | — |
| `freedv_modulate` | voice | 一类·真跑 | OK（51 字符，data=有） |  | — |
| `kismet_device_list` | wireless | 一类·真跑 | OK（413 字符，data=有） |  | — |
| `kismet_discover_devices` | wireless | 一类·真跑 | OK（413 字符，data=有） |  | — |
| `kismet_parse_dot11` | wireless | 一类·真跑 | OK（215 字符，data=有） |  | — |
| `workflow_execute` | workflow | 一类·真跑 | OK（272 字符，data=有） |  | — |
| `workflow_list` | workflow | 一类·真跑 | OK（2 字符，data=无） |  | — |
| `workflow_record_start` | workflow_recorder | 一类·真跑 | OK（38 字符，data=无） |  | — |
| `workflow_record_stop` | workflow_recorder | 一类·真跑 | OK（258 字符，data=有） |  | — |
| `workflow_recorder_status` | workflow_recorder | 一类·真跑 | OK（226 字符，data=有） |  | — |
| `workflow_template_create` | workflow_recorder | 一类·真跑 | OK（230 字符，data=有） |  | — |
| `workflow_template_list` | workflow_recorder | 一类·真跑 | OK（8195 字符，data=有） |  | — |
| `headset_command_history` | 头显编排 | 一类·真跑 | OK（58 字符，data=有） |  | — |
| `pointing_abort` | 指向会话 | 一类·真跑 | OK（424 字符，data=有） |  | — |
| `pointing_poll` | 指向会话 | 一类·真跑 | OK（214 字符，data=有） |  | — |
| `pointing_start` | 指向会话 | 一类·真跑 | OK（446 字符，data=有） |  | — |
| `observation_identify_target` | 观测会话 | 一类·真跑 | OK（150 字符，data=有） |  | — |
