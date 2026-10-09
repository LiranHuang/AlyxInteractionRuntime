# QQAgent 当前生产主链调用路径

更新时间：2026-05-07
判断依据优先级：运行时配置 > 当前代码 > 新专题文档/清理报告 > README > 旧决策文档

## 1. 总览

当前生产主链：

NapCat -> Bridge -> QQAgent -> `router.py` -> `openclaw_persistent_backend.py` -> node worker server (`http://127.0.0.1:18916`) -> OpenClaw gateway / QQManagerAgent -> QQAgent -> Bridge -> NapCat

## 2. Inbound: NapCat 到 Bridge

### 当前真实状态

- NapCat 负责 QQ 接入。
- Bridge 负责接收 NapCat webhook / event，并统一为 inbound envelope。
- 现有文档和 README 都把 Bridge 放在 NapCat 与 QQAgent 之间。
- QQAgent runtime config 中 outbound 明确指向 Bridge：`bridge.outbound_url = http://127.0.0.1:18910/api/v1/messages/send`

### 待确认

以下细节当前在本轮读取范围内无法完全从 QQAgent 仓库代码单独确认：

- NapCat webhook 的精确 endpoint 定义
- Bridge 内部 inbound envelope 的完整字段归一过程
- Bridge 到 QQAgent 的 HTTP path 是否还有兼容层

这些部分应后续以 Bridge 当前代码和运行日志补齐，不应编造。

## 3. NapCat 到 QQAgent unified runtime

### 当前真实状态

QQAgent Web 服务入口在：

- `app/main.py`（`qqagent.service` → `uvicorn app.main:app --port 18910`）

可确认接口：

- `POST /api/v1/webhooks/napcat`（统一 runtime 的 NapCat webhook）

当前可确认行为：

- 接收 NapCat webhook body
- 提取 `content / user_id / group_id / media / message_segments / timestamp` 等字段
- 调用 `handle_message(...)`
- 生成 `reply / segments / task_type`

### 边界

- Bridge/NapCat envelope 在进入 QQAgent 前的额外字段裁剪，以当前 adapter 和运行日志为准。

## 4. QQAgent router 当前处理路径

主入口：

- `qq_agent_service/app/router.py: handle_message(...)`

### 4.1 预处理

router 先做：

- textual bot mention 检测与归一
- 审计事件写入
- 安全拒绝检查

### 4.2 ACL

router 做：

- ACL 指令识别与执行
- 基础准入判断
- `group_open_access` 特判

说明：

- `acl.allowed_groups` 是群消息接收与发送共用的唯一基础准入名单，不代表所有业务功能都开放。
- 这与 `groups.registry.<group_id>.features.<feature>` 是两层治理，不可混淆。

### 4.3 Group feature gate

当前 feature gate 真源：

- `groups.registry.<group_id>.features.<feature>`

代码中明确存在按 feature 检查的使用场景，例如：

- `is_feature_enabled(group_id, 'weekly_report')`

当前判断：

- 群功能治理唯一方式是 group registry feature。
- 不应新增生产群号硬编码来替代 feature gate。

### 4.4 Rate limit / quota

router 做：

- `check_rate_limit(...)`
- `group_level_quota` 检查与计数
- `weekly_report` 控制路径豁免

### 4.5 Command / skill route

router 处理：

- ACL 命令
- affinity 命令
- reset 命令
- help / fast path
- skill route
- tank_stats 硬路由
- WOTB 硬路由
- random reply

结论：router 当前不是简单消息转发器。

### 4.6 quoted message / quoted context

router 会：

- 从 `message_segments` 中提取 reply segment
- 通过 NapCat API `/get_msg` 拉取被引用消息
- 抽取 quoted text / sender / image_count
- 构造 `quoted_context`
- 把 quoted context 注入 persistent payload

### 4.7 current speaker

router 会：

- 基于当前消息 user_id / group_id / card / nickname 构建 `current_speaker`
- 附带 WOTB 绑定信息
- 附带 role label

边界：

- 当前发言人优先
- quoted 用户不能替代 current speaker
- “我/我的/本人”应解释为 current speaker

### 4.8 user_profile_context

router 会：

- 按当前 user_id 加载全局 user profile
- 注入 `profile_summary`
- 注入 `groups_seen / wotb / roles / affinity`
- 当 profile user_id 与 current speaker 不匹配时，退回最小安全上下文

### 4.9 affinity

router 会：

- 读取 affinity context 注入 payload
- 接收 backend 返回的 affinity metadata
- 调用 `apply_affinity_delta(...)` 回写

边界说明应以后续 `docs/user_profile_affinity_policy.md` 为准。

## 5. 普通 LLM 回复如何进入 persistent backend

当消息未被以下路径提前消费时，会进入普通 LLM 回复主链：

- ACL / affinity / reset 等命令
- help / fast path
- skill route
- WOTB / tank_stats 等业务硬路由
- random reply

随后 router 构造 payload，并调用：

- `qq_agent_service.app.model_backend.generate_reply(...)`

根据 runtime config，主模式为：

- `model_backend.mode = persistent`

最终进入：

- `qq_agent_service/app/openclaw_persistent_backend.py`

## 6. persistent backend 如何生成 per-conversation session key

当前逻辑位于：

- `build_conversation_id(...)`
- `_session_key_for_conversation(...)`

规则：

- 群聊 conversation_id = `group:<group_id>`
- 私聊 conversation_id = `private:<user_id>`
- session key = `agent:qqmanageragent:conv:<sha256(conversation_id)前12位>`

映射会写入：

- `qq_agent_service/state/openclaw_sessions.json`

## 7. node worker server URL 与当前配置

当前 runtime config：

- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.fallback_to_subprocess_worker = false`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`

因此当前主链是：

- QQAgent -> worker server `/generate`

而不是：

- CLI fallback 主链
- 旧 gateway helper 主链
- 旧 HTTP backend 主链

## 8. outbound: QQAgent 回到 Bridge / NapCat

### 当前真实状态

runtime config 可确认：

- `bridge.outbound_url = http://127.0.0.1:18910/api/v1/messages/send`

因此当前 outbound 至少包含：

- QQAgent 生成 reply
- 通过 Bridge outbound API 回发
- Bridge 再交由 NapCat 发送到 QQ

### 待确认

以下细节当前在本轮读取范围内不能完全确认：

- Bridge outbound 是否统一支持 text / mixed / segment 两种以上格式
- NapCat 最终发送层是否还有平台适配分支

这些应以后续读取 Bridge 当前代码与实际日志确认。

## 9. 已确认的旧文档冲突

1. `README.md` 仍把 CLI fallback 写成当前生产策略，但 runtime config 显示 `fallback_to_cli = false`。
2. `docs/backend_decisions.md` 仍把 `production backend = cli` 写成当前状态，与 `model_backend.mode = persistent` 冲突。
3. `docs/conversation_mode.md` 仍写 “persistent production path is usable with CLI fallback retained”，与当前 backend runtime 禁用 CLI fallback 不一致。
4. 已删除根目录配置镜像；当前运行时只读取 `qq_agent_service/config/config.yaml`。

## 10. 结论

当前生产主链调用路径已经统一为：

NapCat -> Bridge -> QQAgent router -> persistent backend -> node worker server -> OpenClaw / QQManagerAgent -> QQAgent -> Bridge -> NapCat

其中最关键的事实是：

- QQAgent router 承担实质业务编排
- persistent backend 是当前主回复链路
- per-conversation session key 已落地
- CLI / direct / old HTTP backend 只能作为历史残留理解
