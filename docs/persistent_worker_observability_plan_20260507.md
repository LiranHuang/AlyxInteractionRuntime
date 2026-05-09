# Persistent Worker Observability P2 最小闭环方案

更新时间：2026-05-07
范围：实现草案 + 最小低风险实现方案
原则：不改主业务逻辑，不重构 persistent backend / router / WOTB / affinity 算法

## 1. 当前已存在的基础能力

本轮复查后，可确认当前主链已经具备以下基础能力：

### 1.1 QQAgent persistent backend

位置：`qq_agent_service/app/openclaw_persistent_backend.py`

已存在：

- `request_id = qqagent-<timestamp_ms>`
- `conversation_id` 构造
- per-conversation `session_key` 派生与映射写入
- `worker_server_attempted / success / failed`
- transient retry
- `/health/reset` 调用
- `persistent_backend_elapsed_ms`
- reset 审计日志

### 1.2 worker server

位置：`qq_agent_service/node_helpers/openclaw_gateway_worker_server.js`

已存在：

- `GET /health`
- `POST /health/reset`
- `POST /generate`
- gateway warmup / retry 定时器
- gateway client initialized / failed / reset / reinitialized 日志
- worker payload user context received 日志

结论：本轮不是从零补 observability，而是把现有零散能力整理成一个更可用的最小闭环。

## 2. 本轮目标

实现一个最小闭环，至少覆盖：

1. health probe 可被明确调用
2. request_id 在 QQAgent 日志中更容易串联
3. conversation_id / session_key / request_id 形成统一请求上下文
4. persistent 失败时有稳定错误分类
5. reset 审计更清楚地说明本地清理了什么、没清理什么

## 3. 建议的最小闭环模型

### 3.1 health

#### 当前状态

worker server 已有：

- `GET /health`
- 返回 `gateway_client_ready / session_key / last_error`

#### 最小实现建议

- QQAgent 侧新增一个轻量 helper，用于主动探测 `worker_url/health`
- 仅文档化和实现 helper，不要求本轮把它接入所有请求前置检查
- 推荐后续用于：
  - 手动排障
  - 启动后自检
  - heartbeat / admin debug 路径

### 3.2 trace

#### 当前状态

- request_id 已生成
- worker server 响应已回带 request_id
- 但 QQAgent 关键日志并非都显式带 request_id

#### 最小实现建议

增加统一日志上下文字段：

- `request_id`
- `conversation_id`
- `session_key`
- `worker_url`

优先补到：

- `persistent_attempted`
- `persistent_worker_mode`
- `worker_server_attempted`
- `worker_server_success`
- `worker_server_failed`
- `persistent_success`
- `persistent_backend_elapsed_ms`

### 3.3 error category

#### 当前状态

当前已有 error_type / error_message，但缺少稳定的错误类别归一。

#### 最小实现建议

新增一个本地分类函数，把错误归类为：

- `transport`
- `timeout`
- `gateway`
- `session_mapping`
- `session_visibility`
- `no_reply`
- `echo`
- `parse`
- `backend_response`
- `unknown`

本轮只要求：

- 日志里打出 `error_category`
- 不改变原有异常流转逻辑

### 3.4 reset audit

#### 当前状态

当前只有：

- `conversation_reset_requested`
- `conversation_reset_done`

但 `conversation_reset_done` 只写：

- `openclaw_session_reset = unsupported`

#### 最小实现建议

把 reset done 日志补成更可读结构：

- `conversation_id`
- `local_conversation_deleted: true/false`
- `local_session_mapping_deleted: true/false`
- `remote_session_reset: unsupported`
- `boundary_note: remote_session_not_guaranteed`

这样可以避免 reset 后残留远端记忆时被误判。

## 4. 最小低风险代码改动建议

## 4.1 QQAgent persistent backend

建议只做 3 类轻改：

### A. 新增 health probe helper

新增函数，例如：

- `_probe_worker_health(worker_url: str, timeout_seconds: int = 5) -> dict`

返回示例：

- `reachable`
- `status`
- `gateway_client_ready`
- `last_error`
- `worker_url`

用途：

- 文档化当前健康接口
- 后续 debug / heartbeat / 管理命令可直接复用

### B. 新增 error category helper

新增函数，例如：

- `_classify_persistent_error(exc: Exception) -> str`

行为：

- 只做日志分类
- 不改变重试和抛错行为

### C. 统一日志上下文

为关键日志增加：

- `request_id`
- `conversation_id`
- `session_key`
- `worker_url`（适用时）
- `error_category`（失败类日志）

## 4.2 worker server

本轮建议不改主协议。

可选最小改动只有一项：

- `/health` 响应里增加 `default_session_key` 或 `service_version` 不是必须

结论：worker server 本轮可以不改，先把 QQAgent 侧闭环做好。

## 5. 推荐本轮落地项

### 必做

- 观测方案文档落地
- QQAgent persistent backend 增加：
  - health probe helper
  - error category helper
  - request context 日志补强
  - reset audit 结构补强

### 不做

- 不加复杂 metrics 系统
- 不引入 Prometheus / tracing SDK
- 不改 worker 协议主结构
- 不改 retry 策略
- 不改 fallback 策略
- 不改 router 主逻辑

## 6. 预期收益

落地后，至少能更快回答这些问题：

- worker server 到底是否在线
- gateway client 是否 ready
- 某次失败对应哪个 request_id
- 某次失败属于 transport 还是 gateway 还是 no_reply
- 某个 conversation_id 对应哪个 session_key
- reset 到底删了哪些本地状态
- reset 后远端没清空是不是当前边界而不是 bug

## 7. 后续可以继续做但不在本轮做

### P2.5

- 给 QQAgent `/health` 增加 worker health 摘要
- 增加 debug endpoint 或管理命令查看 worker health

### P3

- worker server 与 gateway 日志中的 request_id 全链路统一
- backend error category 统计
- session visibility / sessions_get fallback 异常专项审计

## 8. 本轮实施边界

本轮如果改代码，只允许：

- `qq_agent_service/app/openclaw_persistent_backend.py`
- 文档文件

不改：

- `router.py`
- WOTB 权限同步逻辑
- affinity 算法
- persistent worker server 主调用协议
- bridge 主逻辑
