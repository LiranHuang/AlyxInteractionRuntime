# QQAgent 下一阶段推进报告：真实架构对齐与文档纠偏

报告日期：2026-05-07
本轮性质：文档对齐与一致性审计

## 1. 本轮读取的文件列表

按要求优先读取：

1. `qq_agent_service/config/config.yaml`
2. `docs/group_registry.md`
3. `docs/conversation_mode.md`
4. `qq_agent_service/app/openclaw_persistent_backend.py`
5. `qq_agent_service/app/router.py`
6. `qq_agent_service/app/user_profile_service.py`
7. `qq_agent_service/app/wotb_binding.py`
8. `docs/wotb_permission_sync.md`
9. `docs/cleanup_report_20260505-195717.md`
10. `README.md`
11. `MIGRATION_FROM_MESSAGE_BRIDGE.md`
12. `docs/backend_decisions.md`
13. `archive/*` 文件列表

额外读取：

- `docs/architecture.md`
- `docs/admin_web.md`
- `config/qqagent.yaml`

## 2. 当前真实架构总结

### 已确认

当前生产主链是：

- NapCat -> Bridge -> QQAgent -> `openclaw_persistent_backend.py` -> node worker server -> OpenClaw gateway / QQManagerAgent

当前 backend 真实状态：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`

QQAgent 当前负责：

- ACL
- feature gate
- rate limit
- conversation_id 真源
- quoted context
- current speaker
- user_profile_context
- affinity metadata 回写
- WOTB 路由
- outbound orchestration

QQManagerAgent / OpenClaw 负责：

- 生成
- memory
- knowledge
- tool reasoning

### 边界说明

- QQAgent 拥有业务 conversation 真源
- OpenClaw session key 只是派生值
- reset 只保证本地 conversation context 和本地 session mapping 清理
- reset 不保证 OpenClaw 远端 session 强制清空

## 3. 当前生产主链调用路径

### 已确认

- Bridge 把统一消息交给 QQAgent 的 bridge-inbound 入口
- `router.py` 负责 ACL、feature gate、rate limit、命令路由、quoted context、current speaker、user_profile_context、affinity、WOTB 硬路由和 persistent payload 构造
- 普通 LLM 回复进入 `openclaw_persistent_backend.py`
- persistent backend 生成 `group:<group_id>` / `private:<user_id>` conversation_id
- persistent backend 生成 `agent:qqmanageragent:conv:<sha256前12位>` session key
- session 映射写入 `qq_agent_service/state/openclaw_sessions.json`
- worker server URL 当前为 `http://127.0.0.1:18916`
- outbound 通过 Bridge URL `http://127.0.0.1:18910/api/v1/messages/send` 回发

### 待确认

- NapCat webhook 精确入站 path
- Bridge 内部 envelope 归一细节
- worker server 内部日志与 health 接口细节

这些本轮未做额外代码验证，因此保持待确认，不编造。

## 4. 已发现的文档冲突

### 已确认冲突

1. `README.md` 仍写 CLI fallback enabled，与当前 runtime config 冲突。
2. `docs/backend_decisions.md` 仍写 production backend = cli，与当前 persistent 主链冲突。
3. `docs/conversation_mode.md` 仍保留 CLI fallback retained 叙事，与当前 backend runtime 冲突。
4. `docs/admin_web.md` 当前为空标题，占位但未说明未落地。
5. 根目录 `config/qqagent.yaml` 容易被误判为运行真源，必须以后者 `qq_agent_service/config/config.yaml` 为准。
6. archive 中 cutover / legacy runtime / old docs 材料若脱离上下文阅读，会误导当前架构判断。

## 5. 本轮新增/修改文件列表

### 新增或重写

- `docs/architecture.md`
- `docs/runtime_call_path.md`
- `docs/doc_consistency_audit_20260506.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `docs/user_profile_affinity_policy.md`
- `docs/readme_correction_plan_20260506.md`
- `AI/NEXTSTEP_ARCHITECTURE_ALIGNMENT_REPORT_20260506.md`

## 6. 未修改但建议后续修复的文件

- `README.md`
- `docs/conversation_mode.md`
- `docs/backend_decisions.md`
- `docs/admin_web.md`
- `MIGRATION_FROM_MESSAGE_BRIDGE.md`
- archive 目录索引或说明文件

## 7. 当前风险

### 7.1 文档旧

当前代码主链已收口，但旧文档仍在传播 legacy 叙事。

### 7.2 配置新

runtime config 已经指向 persistent node worker server，但 README / 决策文档没有同步。

### 7.3 双配置误判

- `config/qqagent.yaml`
- `qq_agent_service/config/config.yaml`

两者并存，极易让维护者读错真源。

### 7.4 reset 远端一致性不完整

当前 reset 不保证远端 session 强制清空，存在认知误判风险。

### 7.5 affinity 越界风险

当前 `soulmate` 文案含“满足所有请求”风险表达，容易越界影响模型行为理解。

### 7.6 persistent worker server failure visibility 不足

虽然已有基础日志，但：

- healthcheck 说明不足
- worker server / gateway 分层可观测性不够清晰
- fallback disabled 时缺少更直观的错误解释

### 7.7 git 状态较脏，不能贸然全仓提交

本轮检查到仓库内存在大量既有未跟踪/未提交文件，且不只限于本轮文档改动。

## 8. 下一步建议

### P0：文档真源和架构图落地

已完成基础版本：

- `docs/architecture.md`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`

后续应继续把 README / conversation_mode / backend_decisions 对齐到这些专题文档。

### P1：README 小范围纠偏

建议按 `docs/readme_correction_plan_20260506.md` 做保守修订：

- 修 backend 主链描述
- 修 CLI fallback 误导
- 加配置真源说明

### P2：persistent worker healthcheck / observability 增强

建议后续补：

- worker_url healthcheck
- request_id 全链路日志
- conversation_id / session_key 映射日志强化
- fallback disabled 显式错误提示

### P3：affinity 文案和行为边界硬约束

建议后续优先收紧：

- soulmate 文案
- 系统提示中关于 affinity 的边界表述

### P4：reset 远端一致性方案评估

建议后续评估：

- 是否需要可选远端 session reset
- 若需要，应如何与当前 session key 派生和 worker 主链对齐

## 9. 本轮完成情况

### 已完成

- 按指定优先级读取关键配置、代码、文档
- 输出真实架构图文字版
- 输出当前生产主链调用路径文档
- 输出文档一致性审计
- 输出配置真源说明
- 输出 persistent worker observability 文档
- 输出 user_profile / affinity 边界文档
- 输出 README 修订草案
- 输出本轮推进报告

### 仅提出建议，未执行

- README 实际修订
- `docs/conversation_mode.md` 纠偏
- `docs/backend_decisions.md` historical 标记
- `docs/admin_web.md` 占位说明补充
- persistent worker 运行逻辑或 healthcheck 代码增强
- affinity 代码或 prompt 逻辑收紧

## 10. 验证声明

本轮未进行运行测试。

因此本报告不声称：

- 已验证运行成功
- 已验证 Bridge / worker / gateway 全链路健康
- 已验证远端 session reset 行为

本轮结论以：

- runtime config
- 当前代码
- 当前专题文档与清理报告

为依据。