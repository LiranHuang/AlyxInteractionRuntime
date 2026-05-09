# QQAgent 当前真实架构

更新时间：2026-05-07
判断依据优先级：运行时配置 > 当前代码 > 新清理报告/专题文档 > README > 旧决策文档

## 1. 当前真实状态

### 1.1 生产主链
当前生产主链是：

1. NapCat 负责 QQ 接入。
2. Bridge 负责统一 inbound / outbound envelope。
3. QQAgent 负责业务编排。
4. `qq_agent_service/app/router.py` 负责输入治理、路由、上下文构造。
5. 普通 LLM 回复进入 `qq_agent_service/app/openclaw_persistent_backend.py`。
6. persistent backend 调用 node worker server。
7. node worker server 通过 OpenClaw gateway 与 QQManagerAgent 交互。
8. 结果回到 QQAgent，再经 Bridge 回发到 NapCat / QQ。

### 1.2 当前 backend 真实配置
运行时真源：`qq_agent_service/config/config.yaml`

当前 backend 关键状态：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_subprocess_worker = false`

结论：当前生产主链不是 legacy CLI 主模式，也不是旧 `gateway_single` 试验主模式。

### 1.3 会话隔离模型
QQAgent 拥有业务 conversation 真源：

- 群聊：`group:<group_id>`
- 私聊：`private:<user_id>`

OpenClaw session key 是派生值：

- `agent:qqmanageragent:conv:<sha256前12位>`

映射文件：

- `qq_agent_service/state/openclaw_sessions.json`

结论：QQAgent 拥有业务 conversation 真源，OpenClaw session key 只是派生值，不是业务真源。

### 1.4 reset 当前边界
当前 reset 保证：

- QQAgent 本地 conversation context 清理
- QQAgent 本地 session mapping 清理

当前 reset 不保证：

- OpenClaw 远端 session 强制清空

因此 reset 后若仍有远端记忆残留，应先按架构边界解释，不能直接视为本地 reset bug。

## 2. QQAgent 内部职责

`qq_agent_service/app/router.py` 当前不是纯转发胶水层，而是业务编排核心。当前职责至少包括：

- ACL 准入
- group feature gate
- rate limit
- group level quota
- 命令识别
- fast path / help path / skill route
- conversation_id 归一
- quoted context 提取
- current speaker 身份绑定
- user profile context 注入
- affinity metadata 回写
- weekly_report 控制路径豁免
- random reply 判定
- WOTB 绑定与路由上下文挂载
- persistent payload 构造
- outbound filter / reply orchestration

## 3. QQAgent 与 QQManagerAgent 的边界

### 3.1 QQAgent 负责

- 输入治理
- QQ 场景语义归一
- 群聊/私聊隔离
- ACL / 权限入口
- feature gate
- rate limit
- current speaker 决定
- quoted_context 解析
- user_profile_context 注入
- affinity metadata 应用
- WOTB 业务路由
- reset 本地清理
- 回复编排与回发前过滤

### 3.2 QQManagerAgent / OpenClaw 负责

- 自然语言生成
- memory
- knowledge
- tool reasoning
- 更长会话中的持续推理
- 持久 session 内的 agent 执行

## 4. 核心模块定位

### 4.1 `openclaw_persistent_backend.py`
负责：

- 生成 `conversation_id`
- 生成 deterministic `session_key`
- 维护 `state/openclaw_sessions.json`
- 本地 reset conversation 与 session mapping
- 构造 worker request
- 调用 worker server `/generate`
- 记录 retry / elapsed / error / tool observation 日志
- 处理 echo reply 检测

### 4.2 `user_profile_service.py`
当前是核心模块，不是附属脚本。负责：

- 全局 user profile 存储
- `groups_seen`
- `nickname_history`
- `card_history`
- `wotb`
- `roles`
- `preferences`
- `interests`
- `facts`
- `interaction`
- `privacy`
- `consolidation`
- `affinity`

### 4.3 `wotb_binding.py`
当前 WOTB 权限同步唯一入口：

- `sync_permissions_from_wotb_profile(...)`

不要新增第二条自动授权主链。绑定成功、查战绩、强刷、命中已绑定目标用户等场景，都应回到这条主线。

## 5. 当前主链、历史残留、模板配置、未来草稿

### 5.1 当前生产主链
应作为当前生产事实描述的只有：

- persistent backend
- node_worker server
- per-conversation session
- QQAgent conversation 真源
- QQManagerAgent 作为上游 agent 生成层

### 5.2 历史残留路径
以下只能视为历史残留或历史材料：

- legacy CLI backend 主链叙事
- `gateway_single` 主生产叙事
- 旧 HTTP backend
- 旧 direct backend
- 旧 gateway helper
- archive 下 cutover / legacy runtime 资料

### 5.3 模板/镜像配置
以下不是运行时真源：

- `config/qqagent.yaml`
- README 中的示例配置
- archive 下历史配置

### 5.4 未来设计草稿
以下不能当作已落地生产能力：

- `docs/admin_web.md` 当前仅标题，占位文档
- 其他 design / draft 类文档，如果未被当前代码与运行时配置印证，只能视为草稿

## 6. 当前真实状态与历史文档写法的区别

### 6.1 当前真实状态
当前应写成：

- backend 主模式是 persistent
- persistent 实现是 node worker server
- CLI fallback 不是当前主链，且 runtime config 中已禁用 backend CLI fallback
- QQAgent 拥有 conversation 真源
- reset 只保证本地清理，不保证远端 session 清空

### 6.2 历史文档曾经怎么写
当前已发现旧写法包括：

- README 把 CLI fallback 写成当前策略
- `docs/backend_decisions.md` 把 `production backend = cli` 写成当前状态
- 部分文档把 `config/qqagent.yaml` 写成接近运行真源
- `docs/conversation_mode.md` 仍保留 “CLI fallback retained” 叙事

这些旧写法不能继续当作当前架构描述。

## 7. 已确认冲突

1. `docs/backend_decisions.md` 与 runtime config 冲突：文档写 production backend = cli，配置显示 production mode = persistent。
2. `README.md` 与 runtime config 冲突：文档写 CLI fallback enabled，但运行时配置中 `fallback_to_cli = false`。
3. `docs/conversation_mode.md` 与 runtime config 冲突：文档写 persistent path 可用且保留 CLI fallback，当前 backend runtime 已禁用 CLI fallback。
4. 根目录 `config/qqagent.yaml` 与 runtime config 存在可见差异时，应以后者为准，不能把前者当运行真源。

## 8. 结论

当前 QQAgent 已进入统一运行时阶段：

- NapCat -> Bridge -> QQAgent -> persistent node worker server -> OpenClaw / QQManagerAgent

本阶段重点应是：

- 文档真相对齐
- 配置真源说明
- persistent worker 失败面梳理
- user_profile / affinity 边界说明

不应再按旧 README、旧 backend_decisions 或 archive 材料脑补当前主架构。