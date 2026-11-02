# README 修订草案

草案日期：2026-05-07
目标：先做保守纠偏，不在本轮直接大改 README。

## 1. README 当前与真实状态不一致的地方

### 1.1 backend 描述过时

README 当前写法包括：

- `CLI backend 保留为 fallback`
- `CLI fallback: enabled`

这与当前 runtime config 冲突：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `model_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_cli = false`

### 1.2 conversation 叙事落后

README 仍把当前状态写成：

- `conversation mode: hybrid`
- 同时强调 CLI fallback retained

问题不是 `hybrid` 这个词本身，而是它伴随的 backend 叙事过时。

### 1.3 配置真源说明不足

README 没有清晰强调：

- `qq_agent_service/config/config.yaml` 才是运行时真源
- 根目录 `config/qqagent.yaml` 已删除；archive 快照仅为历史材料

### 1.4 架构总览不够精确

README 当前虽有链路描述，但没有明确：

- persistent backend 实现是 node worker server
- QQAgent 拥有 business conversation 真源
- reset 不保证远端 session 清空

## 2. 建议替换的 backend 描述

建议把 README 中当前 backend 相关描述替换为：

- 当前生产 backend: `persistent`
- 当前 persistent 实现: `node_worker` + `server`
- worker URL: `http://127.0.0.1:18916`
- 当前 backend CLI fallback: `disabled by runtime config`
- 当前 default session fallback: `disabled by runtime config`

建议避免再写：

- “production backend = cli”
- “CLI fallback enabled”
- “gateway_single 是当前主链候选”

## 3. 建议加入的配置真源说明

建议新增小节：

### 配置真源

- 运行时主配置：`qq_agent_service/config/config.yaml`
- 根目录 `config/qqagent.yaml` 已删除，不参与运行
- 若两者冲突，以运行时配置为准
- 判断优先级：runtime config > current code > fresh docs > README > old decisions

## 4. 建议加入的架构总览

建议新增简版架构总览：

- NapCat 负责 QQ 接入
- Bridge 负责 inbound / outbound envelope
- QQAgent 负责 ACL、feature gate、rate limit、conversation_id、quoted context、current speaker、user profile、affinity、WOTB routing
- `openclaw_persistent_backend.py` 负责 per-conversation session 与 worker server 请求
- node worker server 通过 OpenClaw gateway 调用 QQManagerAgent
- QQManagerAgent 负责自然语言生成、memory、knowledge、tool reasoning

## 5. 建议把旧 backend / CLI fallback 描述移入 historical notes

建议把以下内容移出主 README 正文，放到 historical notes 或迁移说明：

- legacy CLI 主 backend 叙事
- old HTTP backend 叙事
- gateway_single 试验性主链叙事
- direct_model 被当成主回答主链的描述
- 旧 fallback 结构说明

## 6. 建议增加“当前生产主链”小节

建议加入：

### 当前生产主链

- NapCat -> Bridge -> QQAgent -> persistent node worker server -> OpenClaw / QQManagerAgent
- 当前 backend 主模式：persistent
- 当前 worker 模式：server
- 当前按 conversation 隔离 session
- 当前 reset 只保证本地清理，不保证远端 session 强制清空

## 7. 根配置镜像清理已完成

建议显式写：

- `根目录配置镜像已删除，唯一运行真源是 `qq_agent_service/config/config.yaml`
- 不要仅根据根目录配置判断当前 backend / group features / runtime behavior
- 运行判断必须先看 `qq_agent_service/config/config.yaml`

## 8. 建议修订策略

本轮建议采用保守策略：

### P0

- 修 backend 主链描述
- 修 CLI fallback 误导
- 加配置真源说明

### P1

- 加架构总览
- 加当前生产主链小节

### P2

- 把 historical backend notes 独立出去
- README 正文只保留当前真实状态

## 9. 不建议本轮直接做的事

- 不建议整份 README 大重写
- 不建议在 README 混入过多 archive 历史
- 不建议在 README 里展开所有 WOTB / affinity / observability 细节

README 本轮目标应该是：

- 消除关键误导
- 建立正确入口
- 引导读者去读新的专题文档

## 10. 建议 README 最终引用的专题文档

建议 README 链接到：

- `docs/architecture.md`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `docs/user_profile_affinity_policy.md`
- `docs/persistent_worker_observability.md`
