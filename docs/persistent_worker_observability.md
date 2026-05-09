# Persistent Worker Server 失败模式与观测点

更新时间：2026-05-07

## 1. 当前 persistent worker server 配置

运行时真源：`qq_agent_service/config/config.yaml`

当前关键配置：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_subprocess_worker = false`
- `persistent_backend.retry_on_transient_error = true`
- `persistent_backend.transient_retry_count = 1`
- `persistent_backend.retry_delay_ms = 300`
- `persistent_backend.timeout_seconds = 75`

结论：当前失败后不会自动回退到 CLI，也不会自动回退到 default session。

## 2. 当前代码中可确认的观测实现

主要实现位置：

- `qq_agent_service/app/openclaw_persistent_backend.py`

当前已存在的日志/观测事件包括：

- `persistent_attempted`
- `persistent_worker_mode`
- `worker_server_attempted`
- `worker_server_success`
- `worker_server_failed`
- `persistent_transient_connection_error`
- `persistent_retry_started`
- `persistent_retry_success`
- `persistent_retry_failed`
- `gateway_client_reset_failed`
- `openclaw_session_key_created`
- `openclaw_session_key_reused`
- `openclaw_session_key_failed`
- `openclaw_custom_session_supported`
- `openclaw_custom_session_unsupported`
- `persistent_success`
- `persistent_backend_elapsed_ms`
- `persistent_profile_received`
- `manager_tool_observation`
- `manager_tool_summary_found`
- `manager_tool_summary_missing`
- `manager_tool_observation_unavailable`
- `conversation_reset_requested`
- `conversation_reset_done`

## 3. 可能失败模式

### 3.1 worker server 未启动

表现：

- `worker_url` 连接失败
- `worker_server_failed`
- 请求直接失败

原因：

- `http://127.0.0.1:18916` 无监听

### 3.2 worker_url 不可达

表现：

- 连接拒绝
- timeout
- URL 拼接后 `/generate` 调用失败

说明：

- 当前主链依赖 server 模式
- `fallback_to_subprocess_worker = false`
- 因此不能指望自动退回 subprocess worker

### 3.3 OpenClaw gateway 不可达

表现：

- worker server 侧可能返回失败
- transient connection error
- gateway client reset 失败

说明：

- worker server 本身在线，不等于 gateway 可用

### 3.4 session key 映射异常

表现：

- `openclaw_session_key_failed`
- `state/openclaw_sessions.json` 写入异常
- per-conversation session 无法建立或复用

### 3.5 per-conversation session 创建失败

表现：

- custom session path 失败
- 若 `fallback_to_default_session = false`，则请求不会自动退回默认 session

### 3.6 fallback 被禁用导致请求直接失败

当前明确禁用：

- `fallback_to_cli = false`
- `fallback_to_default_session = false`
- `fallback_to_subprocess_worker = false`

结论：

- 这是当前设计选择
- 出错时失败会更直接暴露，不会被 legacy fallback 掩盖

### 3.7 reset 后远端 session 未清空

表现：

- 本地 context 已清理
- 本地 session mapping 已删除
- 但远端仍可能残留记忆

说明：

- 这是当前架构边界
- 不应第一时间误判为 bug

### 3.8 node_worker 返回结构异常

表现：

- reply 解析失败
- `no_assistant_reply`
- reply json shell 被阻断或回声检测命中

代码中已有相关处理：

- `_extract_clean_reply(...)`
- `echo_reply_detected`

### 3.9 timeout / retry 行为不明确

当前可确认：

- timeout 来自 `persistent_backend.timeout_seconds`
- transient retry 次数为 1
- retry delay 为 300ms

当前不完全清楚：

- worker server 内部是否还有更深层 retry
- gateway 层是否还有独立 timeout / retry 语义

这些属于待补齐观测项。

## 4. 当前可观测点

### 4.1 QQAgent 日志

位置：

- `qq_agent_service/logs/qqagent.log`

用途：

- backend 调用
- session key 创建/复用
- retry 行为
- tool observation
- reset 边界
- affinity 回写
- feature gate / quoted context / current speaker 等审计事件

### 4.2 Bridge 日志

当前文档层面可确认其应存在，但本轮未直接读取当前 Bridge 日志代码。

状态：待确认具体位置。

### 4.3 worker server 日志

当前主链依赖：

- `qq_agent_service/node_helpers/openclaw_gateway_worker_server.js`

本轮已确认 worker server 当前具备：

- `GET /health`
- `POST /health/reset`
- `POST /generate`
- `worker_server_started`
- `gateway_first_rpc_sent`
- `gateway_first_rpc_failed`
- `gateway_client_initialized`
- `gateway_client_init_failed`
- `gateway_client_retry_scheduled`
- `gateway_client_reset`
- `gateway_client_reinitialized`
- `worker_payload_user_context_received`

`/health` 当前返回：

- `status`
- `service`
- `gateway_client_ready`
- `session_key`
- `last_error`

### 4.4 session 映射文件

位置：

- `qq_agent_service/state/openclaw_sessions.json`

用途：

- 验证 conversation_id 与 session_key 映射
- 验证 reset 后本地 mapping 是否删除

### 4.5 user_profile state

位置：

- `QQManagerAgent/memory/user_profiles/*.json`

用途：

- 验证 `groups_seen / wotb / roles / affinity`
- 验证 affinity delta 是否落地

### 4.6 group feature gate 审计

router 有相关审计事件与 feature check 调用。

状态：已有部分日志，建议后续补更明确 feature gate deny 结构。

### 4.7 team_match timer tick

本轮未直接读取 team_match 定时实现。

状态：待确认日志点。

### 4.8 persistent backend error log

位置同 QQAgent 主日志。

可观测事件见第 2 节。

## 5. 建议增加的观测点

以下是建议项，不代表当前已存在。

### 5.1 worker_url healthcheck

当前已存在：

- `GET http://127.0.0.1:18916/health`
- `POST http://127.0.0.1:18916/health/reset`

本轮已补最小方案：

- QQAgent persistent backend 侧新增 worker health probe helper，用于失败时附带 health 摘要日志

建议继续做：

- 将 health probe 暴露到更显式的 debug / admin 路径
- 区分“worker server 不在线”与“server 在线但 gateway 不在线”

### 5.2 persistent request id 全链路可见

当前 request 已生成：

- `request_id = qqagent-<timestamp_ms>`

本轮已补：

- QQAgent 关键 persistent 日志增加 `request_id`
- 同时补充 `conversation_id` / `session_key` 日志上下文

后续建议：

- 在 worker server 和 gateway 侧继续确保 request_id 全链路可串联

### 5.3 conversation_id / session_key 映射日志强化

当前已有创建/复用日志。

建议补充：

- 每次 request 明确打印 `conversation_id -> session_key`
- 标明是否为 reused / created / mapping_missing

### 5.4 reset 审计日志强化

当前已有：

- `conversation_reset_requested`
- `conversation_reset_done`

本轮已补：

- `local_conversation_deleted`
- `local_session_mapping_deleted`
- `remote_session_reset = unsupported`
- `boundary_note = remote_session_not_guaranteed`

### 5.5 backend response type / latency / error category

本轮已补最小错误分类方案，当前日志中可附带：

- `timeout`
- `transport`
- `gateway`
- `session_mapping`
- `no_reply`
- `echo`
- `parse`
- `backend_response`
- `unknown`

用途：

- 便于排查失败热点
- 不改变原有异常流转逻辑

### 5.6 fallback disabled 的显式错误提示

当前已有：

- `fallback_to_subprocess_worker_enabled`
- runtime config 中 `fallback_to_cli = false`
- runtime config 中 `fallback_to_default_session = false`

建议继续补：

- 在更高层 user-facing debug 文档或运维命令中明确显示 fallback disabled

## 6. QQAgent Health Endpoint

### 6.1 用途

QQAgent 当前提供：

- `GET /health`

用途：

- 确认 QQAgent Web 服务本身存活
- 暴露 persistent backend 配置摘要
- 暴露 worker server reachability 与 gateway readiness 摘要

### 6.2 重要边界

`/health`：

- 不触发真实 LLM 生成
- 不创建 conversation_id
- 不创建 session_key mapping
- 不污染 conversation/session
- 不依赖 CLI fallback
- 不返回 user_profile / recent message / session_key

### 6.3 字段说明

顶层字段：

- `ok`: QQAgent server 是否存活并成功返回 health 响应
- `status`: 当前固定为 `ok`
- `service`: 当前服务名，`qq_agent_service`

`backend` 字段：

- `backend.mode`
- `backend.persistent_enabled`
- `backend.implementation`
- `backend.worker_mode`
- `backend.worker_url`
- `backend.per_conversation_session`
- `backend.fallback_to_cli`
- `backend.fallback_to_default_session`
- `backend.fallback_to_subprocess_worker`
- `backend.degraded`

`worker` 字段：

- `worker.reachable`
- `worker.status`
- `worker.gateway_client_ready`
- `worker.last_error`

### 6.4 成功示例

```json
{
  "ok": true,
  "status": "ok",
  "service": "qq_agent_service",
  "backend": {
    "mode": "persistent",
    "persistent_enabled": true,
    "implementation": "node_worker",
    "worker_mode": "server",
    "worker_url": "http://127.0.0.1:18916",
    "per_conversation_session": true,
    "fallback_to_cli": false,
    "fallback_to_default_session": false,
    "fallback_to_subprocess_worker": false,
    "degraded": false
  },
  "worker": {
    "reachable": true,
    "status": "ok",
    "gateway_client_ready": true,
    "last_error": null
  }
}
```

### 6.5 失败/降级示例

```json
{
  "ok": true,
  "status": "ok",
  "service": "qq_agent_service",
  "backend": {
    "mode": "persistent",
    "persistent_enabled": true,
    "implementation": "node_worker",
    "worker_mode": "server",
    "worker_url": "http://127.0.0.1:18916",
    "per_conversation_session": true,
    "fallback_to_cli": false,
    "fallback_to_default_session": false,
    "fallback_to_subprocess_worker": false,
    "degraded": true
  },
  "worker": {
    "reachable": false,
    "status": "unreachable",
    "gateway_client_ready": false,
    "last_error": "worker_unreachable"
  }
}
```

### 6.6 解释规则

- QQAgent alive 不等于 worker / gateway 可用。
- 当 worker 不可达时，`ok` 仍可为 `true`，但 `backend.degraded = true`。
- 当前 fallback disabled 时，不会自动恢复 CLI。
- `/health` 依赖同一个 runtime config 真源，不应依赖历史 workspace 路径。
- `fallback_to_subprocess_worker` 被显式暴露，便于运维判断 legacy subprocess fallback 是否真的开启。
- health 与 observability 端点虽然可以返回正常摘要，但如果 `safe_root` 或 service-root 相关路径仍指向陈旧 workspace，skill 级文件访问仍可能失败。
- `/health` 成功不代表 safe_root enforcement 一定正确；排查文件、附件、skill 访问失败时，仍应单独检查 safe-root source consistency。
- health 与 tracing helper 也依赖 service-root 路径推导；当 workspace 迁移时，使用 `Path(__file__).resolve()` 的模块应继续相对 `qq_agent_service` 正确定位 config/state。
- Observability success does not prove that every skill/resource path is portable. Runtime path inventory should be checked when workspace relocation or deployment template changes happen.
- Some absolute path literals may be audit payloads or external dependency hints rather than runtime path locators. Observability/path cleanup should distinguish locator paths from payload/documentation paths.
- Observability may report QQAgent and persistent worker health as OK while cross-project dependencies such as QQManagerAgent knowledge/state paths are unavailable. These dependencies need separate diagnostics.
- QQAgent `/health` and persistent worker health do not validate external QQManagerAgent roots. Diagnostics for knowledge, memory, and WOTB state should check those external roots separately.
- Future debug/health surfaces may expose configured external-root status, but that is not implemented in this scoped step.

## 7. 当前结论

当前 persistent worker server 主链已经具备基础日志，并已通过 QQAgent `/health` 暴露最小 backend/worker 健康摘要，但仍有几个后续可继续增强的点：

- worker server 与 gateway 日志中的 request_id 还可继续统一
- gateway 不可达与 worker server 不可达还可以更清晰分层
- fallback disabled 虽然是设计事实，但错误提示还可以更直接
- reset 本地成功与远端未清空之间，仍需要更明确的运维解释文本
