# 电脑 Agent → PICO 头显命令通道

## 固定契约

所有请求使用 `Authorization: Bearer <token>`，时间戳为 Unix 秒。

### 生产命令

`POST /command`，仅桌面 Agent 的 operator token 可调用：

```json
{
  "schema": "mbdsdr.headset-command/1",
  "command_id": "cmd-唯一ID",
  "action": "headset.point_target",
  "arguments": { "target_id": "target-1" },
  "issued_at": 1760000000.0
}
```

| action | arguments（严格 schema，未知字段拒绝） |
| --- | --- |
| `headset.point_target` | `{"target_id": "..."}` |
| `headset.select_site` | `{"site_id": "..."}` |
| `headset.start_pass` | `{"pass_id": "..."}` |
| `headset.open_workbench` | `{}` |

- `headset.start_pass` 的 `pass_id` 由头显按当前 `/passes` 快照解析：
  接受 `name@rise_unix`（规范写法）、唯一匹配的 `name` 或 `next`；
  歧义/未知/已结束/快照过期分别回
  `pass_ambiguous`/`pass_not_found`/`pass_ended`/`passes_stale`
  （stale 或超过 `PASSES_TTL_SEC`，避免按旧 AOS 对准）。
  成功只做「对准当前轨迹点或 AOS 方位 + 预填 SDR」，回执固定
  `preset_only=true`、`started=false`、`confirmation_required=true`，
  开始接收与解调仍需人工在面板确认——命令通道不越过硬件确认门。
- 默认 TTL 为 30 秒；`issued_at` 超过当前时间 5 秒或已过期即拒绝。
- 同一 `command_id` 重复提交返回 `409 duplicate_command`，不会二次入队。
- 非 operator token、未配对 token、角色不符分别返回 401/403。

### 头显轮询

`GET /command/next?session_id=<device.id>`，使用已配对 `headset` 的设备 token。
`session_id` 必须等于配对响应中的 `device.id`。成功返回：

```json
{
  "schema": "mbdsdr.headset-command-next/1",
  "command": {
    "schema": "mbdsdr.headset-command/1",
    "command_id": "cmd-唯一ID",
    "action": "headset.point_target",
    "arguments": { "target_id": "target-1" },
    "issued_at": 1760000000.0,
    "expires_at": 1760000030.0,
    "attempts": 1
  }
}
```

无命令时 `command` 为 `null`。一次只向一个头发送命令；派发Claim 默认 10 秒。
头显断线或丢失响应后，Claim 超时会重新入队，因此是 TTL 内至少一次交付。

### 头显回执

`POST /command/ack`，使用持有当前派发Claim 的 headset token：

```json
{
  "command_id": "cmd-唯一ID",
  "status": "succeeded",
  "result": {},
  "error": null
}
```

- `status`：`accepted`、`succeeded`、`failed`。
- `failed` 必须带非空 `error`；其它状态 `error` 必须为 `null`。
- 状态迁移：`dispatched → accepted/succeeded/failed`；`accepted → succeeded/failed`。
- 相同终态重复回执幂等返回；冲突迁移返回 `409 invalid_ack_transition`。
- 过期后回执返回 `410 command_expired`。

## 指向回传（头显 → 电脑 Agent）

`POST /pointing`，使用已配对 `headset` 的设备 token，body 为
`mbdsdr.headset-pointing/1`：

```json
{
  "schema": "mbdsdr.headset-pointing/1",
  "marker_id": "m-1760000000-star:Vega",
  "target_name": "star:Vega",
  "display_name": "织女星",
  "kind": "STAR",
  "az_deg": 123.5,
  "alt_deg": 42.0,
  "ra_deg": 279.2,
  "dec_deg": 38.8,
  "mag": 0.03,
  "captured_at_unix": 1760000000,
  "site_lat_deg": 40.0,
  "site_lon_deg": 116.4,
  "source_hand": "RIGHT",
  "note": "pointing"
}
```

- 只接受 `headset` 角色；`kind` 为 `STAR|PLANET|SATELLITE`，`source_hand` 为
  `LEFT|RIGHT`，`alt_deg` 必须在 `[0,90]`。
- 未知字段、缺站址、低于地平线、或 `captured_at_unix` 与网关时钟相差超过
  300 s 一律 400 拒收；不用 0,0 或当前时刻冒充。
- 每台设备只保留最近一条。`GET /pointing` 仅 operator token 可读，返回
  `{"schema":"mbdsdr.headset-pointing-list/1","pointings":[...]}`，每条附
  `received_at`、`age_s`、`fresh`。`fresh=false` 表示这是历史指向。
- Agent/MCP 工具：`headset_latest_pointing`（只读）。网关重启后指向结果丢失，
  工具会明确返回空列表而不是编造。

## 安全与可恢复性边界

- 复用现有配对 token/Bearer 认证；operator token 与设备 token 分离。
- 审计只记录时间、`command_id`、action 和生命周期状态，不记录 token、参数、result 或原始 error。
- 队列、去重台账、派发Claim、审计均为进程内存；网关重启全部丢失。
- `command_id` 幂等仅在当前进程和有限保留窗口内有效。重启后不得复用旧 ID 并假定服务端仍能去重。
- 本通道不提供崩溃后的 exactly-once 保证；若需要，应后续接入持久命令账本。

### 电脑 Agent 状态与审计

以下端点同样仅 operator token 可调用：

- `GET /command/status?command_id=...`：返回队列、派发或回执状态。
- `GET /command/history?limit=50`：返回脱敏生命周期审计，`limit` 为 1–200。

Agent/MCP 工具名为 `headset_send_command`、`headset_command_status`、
`headset_command_history`、`headset_latest_pointing`。默认使用进程内队列；设置
`MBDSDR_DEVICE_GATEWAY_URL` 与 `MBDSDR_HEADSET_OPERATOR_TOKEN` 后，工具通过
HTTP 连接独立运行的设备网关。提交命令是写操作，仍需外部确认 token。

## 后续 Agent 工具接线点

桌面 Agent 在执行工具前生成唯一 `command_id`，携带 `gw.command_operator_token`
调用 `POST /command`，再依据业务需要轮询头显回执。PICO 客户端只需实现
`/command/next` 与 `/command/ack`；本通道不替代 SDR 租约，也不直接写射频硬件。
