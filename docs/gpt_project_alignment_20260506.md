# QQAgent 项目最新进度与 GPT 项目端对齐提示词

更新时间：2026-05-06 23:10 Europe/Berlin
项目路径：`\\wsl.localhost\ReflexSAM-Ubuntu-24.04\home\leon\OpenClawWorkspaces\QQAgent`
当前分支：`cleanup/qqa-qqma-slimdown`

## 一、给人看的最新进度总结

### 1. 当前项目定位
QQAgent 现在已经不是早期那种多后端混杂、Bridge 与 Agent 边界模糊的状态了，而是一个已经明显收口后的统一运行时：

- 入站链路仍然是 `NapCat -> Bridge -> QQAgent`
- QQAgent 负责 ACL、群功能开关、限流、上下文、引用消息处理、用户画像、亲密度、业务技能路由
- LLM 主链路已经收敛到 `OpenClaw persistent backend`，核心实现是 `node_worker server`
- 每个群/私聊会话已经有确定性的 per-conversation session key 映射
- WOTB 权限同步已经统一到单入口
- group registry 已经成为群功能开关的单一事实源

简单说，项目目前已经从“还在试很多路”进入“主架构基本定型，但还在清历史包袱和补文档/对齐”的阶段。

### 2. 最近已经完成/基本完成的东西

#### 2.1 persistent backend 已成为主路径
从代码和配置看，当前真实运行配置不是旧文档里写的 `cli`，而是：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`

这意味着当前主链路已经不是“先想 persistent，不行再 CLI”，而是明确偏向 persistent worker，且不再默认退回 CLI。

#### 2.2 会话隔离已经做成 deterministic mapping
`qq_agent_service/app/openclaw_persistent_backend.py` 已实现：

- 群会话：`group:<group_id>`
- 私聊会话：`private:<user_id>`
- session key: `agent:qqmanageragent:conv:<sha256前12位>`
- 映射存储于 `qq_agent_service/state/openclaw_sessions.json`

这说明 QQAgent 已经掌握“业务侧 conversation_id”，OpenClaw 持久层只是消费 session key，不是反过来当业务真源。

#### 2.3 reset 能力已收口为“本地重置”
当前支持：

- `重置本群上下文`
- `重置我的私聊上下文`

保证项：

- QQAgent 本地 conversation context 清理
- QQAgent 本地 session mapping 清理

不保证项：

- OpenClaw 远端 session 强制清空

也就是说，reset 已被明确降格为“业务侧本地 reset”，这个边界是清楚的。

#### 2.4 用户画像体系明显升级了
`qq_agent_service/app/user_profile_service.py` 不是小修，是已经形成较完整的全局用户画像层，包含：

- 全局 user profile，按 user_id 存储，不按群拆主档
- groups_seen、昵称历史、群名片历史
- WOTB 绑定信息
- leader / deputy / detected clan role
- preferences / interests / facts
- interaction 活跃轨迹
- privacy 字段
- consolidation 字段
- affinity 亲密度系统

其中 affinity 已具备：

- score 0-100
- level 分层：hostile / distant / neutral / friendly / close / best_friend / soulmate
- daily cap
- confidence gate
- recent_message_ids 去重
- history 轨迹
- 手动设定 / 重置 / 自动 delta 应用

这已经不是简单记忆，而是开始进入“用户关系状态机”了。

#### 2.5 router 已把 current speaker / quoted context / user profile context 接到 persistent payload
`qq_agent_service/app/router.py` 现在会向下游 payload 注入：

- `current_speaker`
- `quoted_context`
- `quoted_context_text`
- `user_profile_context`
- `affinity`
- WOTB 绑定上下文

而 `openclaw_persistent_backend.py` 还追加了系统提示约束，例如：

- “我/我的/本人”必须只指当前发言人
- `quoted_context` 只是辅助，不可替代当前用户问题
- 若是短跟进问题，要优先回答引用内容
- 可根据 affinity 调整语气

这说明 QQAgent 正在把“QQ 场景语义歧义”前置解决，而不是把原始消息裸扔给模型。

#### 2.6 WOTB 权限同步主线已统一
`docs/wotb_permission_sync.md` 和代码表明：

- 唯一入口：`sync_permissions_from_wotb_profile(...)`
- 绑定成功、查战绩、强刷、命中已绑定目标用户等都会触发同步
- 只对 managed clan tags 自动授权
- 不自动降级 leader
- member/private 只记 revocation_candidate，不自动撤权
- system_master 不受覆盖

这是非常关键的“权限边界稳定化”。

#### 2.7 group registry 已成为功能开关真源
`docs/group_registry.md` 已写得很明确：

- 运行时主配置：`qq_agent_service/config/config.yaml`
- `groups.registry.<group_id>.features.<feature>` 才是功能开关真源
- `acl.allowed_groups` 只表示基础聊天准入，不代表具体业务功能可用
- 不要在代码里硬编码生产群号

从运行配置看，多个群的 feature flags 已经显式配置，说明架构上已经从“散落判断”转为“配置驱动”。

#### 2.8 项目最近做过一次明显的瘦身/清理
`docs/cleanup_report_20260505-195717.md` 记录了最近一次清理，核心包括：

- 删除旧的 `direct_model_backend.py`
- 删除 `openclaw_backend_http.py`
- 删除旧 gateway helper
- 删除旧 search wrapper
- 删除旧 user memory consolidate 脚本
- 删除 model_backend 中多后端 fallback 分支
- 保留 `state.py` 的最小运行实现

这说明现在的方向是：减少历史分叉，尽量只保留 persistent 主链路。

### 3. 当前正在运行的明显状态
根据日志尾部，至少能确认：

- team_match timer 仍在稳定 tick
- group feature gate 在正常工作
- user memory global write 在正常写入
- 近期日志里没有明显 persistent backend crash 痕迹
- bridge 日志尾部几乎空白，说明近期重点观测主要落在 qqagent 日志

### 4. 当前文档与真实运行状态存在的不一致
这是最需要 GPT 项目端注意的地方。

#### 4.1 README 与 backend_decisions 明显落后
README 写的是：

- 生产 backend: `persistent`
- CLI fallback: `enabled`

但实际配置是：

- `persistent_backend.fallback_to_cli = false`
- `model_backend.fallback_to_cli = false`
- 主实现是 `node_worker server`

`docs/backend_decisions.md` 甚至还写着：

- production backend = `cli`
- experimental backend = `gateway_single`

这显然已经不是最新真实状态。

所以，GPT 项目端不能把 README 或旧 decision 文档直接当真源，必须以当前配置和代码为准。

#### 4.2 architecture.md 基本空白
`docs/architecture.md` 目前只有标题，无法作为交接依据。

#### 4.3 admin_web.md 基本空白
说明这部分还没真正文档化，可能还没正式落地，或者只是占位。

### 5. 当前最像“下一步工作”的方向
从代码形态、配置、文档缺口看，当前下一步最合理的是：

1. 补齐“真实架构文档”，把旧文档和现状对齐
2. 明确 persistent worker server 与 OpenClaw gateway 的真实失败面和观测手段
3. 整理 user_profile / affinity 的对外行为规范，避免人格/权限越界
4. 把 root config 与 runtime config 的关系写死，避免误改镜像配置
5. 给 GPT 项目端一份严格的“读取顺序 + 真源判断规则”

---

## 二、GPT 项目端必须掌握的关键事实

### 1. 真正的运行时主配置
以这个文件为准：

- `QQAgent/qq_agent_service/config/config.yaml`

不是以这些为准：

- 已删除的 `QQAgent/config/qqagent.yaml` 根配置镜像（仅 archive 快照保留）
- README 里的描述
- `docs/backend_decisions.md` 里的旧描述

### 2. 当前运行主链路
当前最可信的主链路应理解为：

- NapCat webhook/event 进入 Bridge
- Bridge 统一封装后转给 QQAgent
- QQAgent 做 ACL、功能 gating、上下文构造、引用消息分离、用户画像、亲密度、业务技能判断
- 普通 LLM 回复主路径走 `openclaw_persistent_backend.py`
- persistent backend 通过 node worker server 调 OpenClaw gateway
- QQManagerAgent 是被 persistent session 调用的目标 agent

### 3. QQAgent 与 QQManagerAgent 的职责边界
当前边界大致是：

#### QQAgent 负责
- 输入治理
- 群/私聊 conversation 归一
- 限流
- feature gate
- 路由
- QQ 业务指令识别
- 当前发言人身份建模
- 引用消息上下文抽取
- 用户画像挂载
- WOTB 权限同步入口
- outbound 过滤与回发编排

#### QQManagerAgent / OpenClaw 侧负责
- 更强的自然语言生成
- memory / knowledge / tool 使用
- 对长图或知识问题的高层总结
- 更长会话的持续 reasoning

### 4. 当前会话模型不是纯 OpenClaw 原生会话模型
不要误解为“只要 OpenClaw session 在，就等于业务上下文对了”。

实际情况是：

- QQAgent 拥有业务 conversation_id 真源
- QQAgent 决定群聊与私聊隔离
- QQAgent 决定何时 reset 本地上下文
- OpenClaw session key 只是 QQAgent 持久化策略的派生物

### 5. 当前知识库能力状态
配置中：

- `knowledge_base.mode = native_tool`
- `qqagent_retrieval_enabled = false`
- `local_knowledge_search_enabled = false`
- `answer_draft_enabled = false`

说明当前知识类问题更偏向“交给 manager 侧工具原生处理”，不是 QQAgent 本地先做一轮检索改写。

### 6. 当前 direct_model 仍存在，但更像旁路/保留件
配置里 `direct_model.enabled = true`，但主回复路径代码已经从 `model_backend.generate_reply()` 直通 persistent session。清理报告也显示 direct backend 已被移除主线。

所以 GPT 项目端应把 direct model 视为历史残余或备用配置，不要假设它仍是生产主链路。

---

## 三、风险与注意事项

### 1. 最大风险不是代码坏，而是“认知错位”
眼下最危险的问题不是某个函数报错，而是：

- 文档旧
- 配置新
- 部分目录是迁移残留
- README 还保留旧叙事

如果 GPT 项目端按旧文档决策，很容易做出错误修改。

### 2. 运行时目录和根目录存在“双配置感”
必须记住：

- runtime primary source 是 `qq_agent_service/config/config.yaml`
- 已删除根目录配置镜像不应恢复为运行真源

### 3. user_profile / affinity 已经足够强，必须防越界
特别是 `soulmate` 级别文案里有明显越界风险。GPT 项目端若继续扩展人格关系机制，必须谨慎处理：

- 不要把亲密度变成无边界服从逻辑
- 不要让 affinity 影响权限判断
- 不要让 affinity 破坏事实性、拒绝策略或安全边界

### 4. reset 的远端一致性仍不完整
当前 reset 只清本地，不保证 OpenClaw 远端 session 真清空。所以若出现“明明 reset 了但模型还记得”，这不一定是 bug，而是当前架构已知边界。

### 5. 仓库 git 状态很脏
当前 `git status` 显示大量未跟踪/跨项目变更，很多还来自 workspace 相邻项目。GPT 项目端不要贸然做全仓整理式提交，应该尽量限制提交范围。

---

## 四、建议 GPT 项目端采用的读取顺序

当 GPT 项目端接手分析或继续开发 QQAgent 时，建议严格按下面顺序读：

1. `qq_agent_service/config/config.yaml`
2. `docs/group_registry.md`
3. `docs/conversation_mode.md`
4. `qq_agent_service/app/openclaw_persistent_backend.py`
5. `qq_agent_service/app/router.py`
6. `qq_agent_service/app/user_profile_service.py`
7. `qq_agent_service/app/wotb_binding.py`
8. `docs/wotb_permission_sync.md`
9. `docs/cleanup_report_20260505-195717.md`
10. 再回头看 README / MIGRATION / backend_decisions 作为历史材料

判断优先级规则：

- 配置 > 当前代码 > 新清理报告/专题文档 > README > 旧决策文档

---

## 五、可直接发给 GPT 项目端的对齐提示词

下面这段可以直接作为新的 md 内容发给 GPT 项目端。

---

# QQAgent 对齐提示词

你现在接手的是 `\\wsl.localhost\ReflexSAM-Ubuntu-24.04\home\leon\OpenClawWorkspaces\QQAgent` 项目。你的任务不是按旧文档脑补架构，而是先恢复对当前真实运行状态的准确模型，再进行分析、开发或重构。

## 你的工作原则

1. 不要把 README 或旧决策文档当成运行真相。
2. 优先相信运行时配置和当前代码，不要优先相信历史叙事。
3. 明确区分“当前生产主路径”“历史残留路径”“模板/镜像配置”“迁移存档”。
4. 如果文档和配置冲突，以配置和实际代码调用链为准。
5. 如果根目录配置与 `qq_agent_service/config/config.yaml` 冲突，以后者为准。

## 你必须先建立的真实架构认知

当前项目应按下面模型理解：

- NapCat 负责 QQ 接入
- Bridge 负责统一 inbound/outbound envelope
- QQAgent 是真正的业务编排层
- QQAgent 负责 ACL、feature gate、限流、conversation_id、quoted context、current speaker、user profile、affinity、WOTB 业务路由
- LLM 主回复链路走 `qq_agent_service/app/openclaw_persistent_backend.py`
- backend 主模式是 persistent，不是 legacy CLI 主模式
- persistent 实现是 node worker server，不是旧 gateway_single 试验稿
- OpenClaw/QQManagerAgent 负责更高层的生成、memory、knowledge、tool reasoning

## 你必须掌握的关键事实

### 1. 运行时真配置文件
唯一优先真源：

- `qq_agent_service/config/config.yaml`

不要误当真源：

- archive 下的历史配置快照（非运行态）
- README
- `docs/backend_decisions.md`

### 2. 当前 backend 真实状态
重点以实际配置判断，而不是旧文档：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`

因此你应默认：当前生产 LLM 主路径是 persistent worker server。

### 3. 当前会话隔离模型
QQAgent 自己拥有 conversation 真源：

- 群聊：`group:<group_id>`
- 私聊：`private:<user_id>`

session key 是派生值：

- `agent:qqmanageragent:conv:<sha256前12位>`

映射存储：

- `qq_agent_service/state/openclaw_sessions.json`

结论：不要把 OpenClaw session 视为业务上下文真源，业务真源在 QQAgent。

### 4. reset 的真实边界
当前 reset 只保证：

- 本地 conversation context 清理
- 本地 session mapping 清理

不保证：

- OpenClaw 远端 session 强制清空

如果看到 reset 后仍有记忆残留，不要第一时间误判为 bug，先按当前架构边界解释。

### 5. 用户画像与亲密度已经是重要子系统
`qq_agent_service/app/user_profile_service.py` 已经是一个核心模块，不是附属脚本。分析回复风格、身份歧义、关系变化、WOTB 绑定同步时，都要把它纳入主链。

至少要理解这些字段：

- `groups_seen`
- `wotb`
- `roles`
- `preferences`
- `facts`
- `interaction`
- `affinity`

尤其注意：affinity 只能影响语气，不应影响权限、安全边界或事实判断。

### 6. router 的真实职责非常重
`qq_agent_service/app/router.py` 不是简单转发器，它已经负责：

- 命令识别
- feature gate
- rate limit
- quoted message 提取
- current speaker 身份绑定
- user profile context 注入
- affinity metadata 回写
- weekly_report 控制路径豁免
- random reply 判定

所以做架构调整时，不要误把 router 当成可随意拆薄的纯胶水层。

### 7. WOTB 权限同步唯一入口
统一入口：

- `sync_permissions_from_wotb_profile(...)`

不要再新造第二条自动授权主链。若要改权限逻辑，应在这条主线上改。

### 8. group feature 的唯一治理方式
群能力开关应通过：

- `groups.registry.<group_id>.features.<feature>`

不要在代码里追加硬编码群号判断，除非只是测试临时探针且最终会删。

## 你的建议阅读顺序

必须先读：

1. `qq_agent_service/config/config.yaml`
2. `docs/group_registry.md`
3. `docs/conversation_mode.md`
4. `qq_agent_service/app/openclaw_persistent_backend.py`
5. `qq_agent_service/app/router.py`
6. `qq_agent_service/app/user_profile_service.py`
7. `qq_agent_service/app/wotb_binding.py`
8. `docs/wotb_permission_sync.md`
9. `docs/cleanup_report_20260505-195717.md`

后读，且只作为历史参考：

- `README.md`
- `MIGRATION_FROM_MESSAGE_BRIDGE.md`
- `docs/backend_decisions.md`
- `archive/*`

## 你输出分析时必须遵守的判断规则

- 先说“当前真实状态”，再说“旧文档怎么写”。
- 明确标注哪些是“生产主链”，哪些是“历史残留”，哪些是“未来设计草稿”。
- 如果发现配置、代码、文档冲突，必须显式指出冲突，不可自动圆过去。
- 不要建议恢复已被清理掉的 legacy backend，除非你能证明当前 persistent 主链无法满足目标。
- 不要把 direct_model、旧 http backend、旧 gateway helper 当成当然可复用主链。

## 当前你最应该帮助推进的方向

优先帮助这些工作：

1. 把真实架构写成新文档，取代旧叙事。
2. 盘清 persistent worker server 的失败模式、重试逻辑、观测点。
3. 收敛 user_profile / affinity 的行为边界说明。
4. 统一配置真源说明，消除双配置误判。
5. 对 README 和 backend_decisions 做一次“以现状为准”的纠偏。

如果你需要进一步接管，请先输出：

1. 当前真实架构图的文字版
2. 当前生产主链调用路径
3. 当前已过时文档列表
4. 当前最值得先修的 5 个一致性问题

---

## 六、结论

一句话总结：

QQAgent 现在最核心的成果，不是又加了几个功能，而是主运行链路、会话隔离、群功能治理、WOTB 权限同步、用户画像注入这几条主骨架已经逐渐定型；但项目文档层明显落后于真实实现，所以当前最重要的不是继续盲改功能，而是先让 GPT 项目端对“什么才是真实状态”达成统一。
