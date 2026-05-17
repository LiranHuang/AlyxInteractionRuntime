# QQAgent 配置真源说明

更新时间：2026-05-07

## 1. 运行时真源

唯一运行时主配置：

- `qq_agent_service/config/config.yaml`

判断当前真实运行状态时，优先读取这个文件。

## 2. 非运行时真源

以下不是运行时主真源：

- `config/qqagent.yaml`
- README 中的示例配置
- archive 下的旧配置
- cutover 目录中的历史配置快照

这些文件只能作为：

- 模板
- 镜像
- 部署参考
- 历史材料

不能直接当作当前运行事实。

## 3. 判断规则

统一判断优先级：

1. runtime config
2. current code
3. fresh docs / cleanup report /专题文档
4. README
5. old decisions / archive

如果根目录配置与 runtime config 冲突：

- 以 `qq_agent_service/config/config.yaml` 为准

不要自动圆冲突，必须显式指出。

## 4. 当前 backend 配置真实状态

当前真实 backend 状态：

- `model_backend.mode = persistent`
- `persistent_backend.enabled = true`
- `persistent_backend.implementation = node_worker`
- `persistent_backend.worker_mode = server`
- `persistent_backend.worker_url = http://127.0.0.1:18916`
- `persistent_backend.per_conversation_session = true`
- `persistent_backend.fallback_to_default_session = false`
- `persistent_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_subprocess_worker = false`

结论：

- 当前主链是 persistent node worker server
- 不是 legacy CLI 主模式
- 不是旧 HTTP backend 主模式
- 不是 direct_model 主模式

## 5. 会话配置真实状态

当前 conversation 规则：

- 群聊 `conversation_id = group:<group_id>`
- 私聊 `conversation_id = private:<user_id>`

当前 session key 规则：

- `agent:qqmanageragent:conv:<sha256前12位>`

映射文件：

- `qq_agent_service/state/openclaw_sessions.json`

## 6. group registry 真源

group feature 唯一治理方式：

- `groups.registry.<group_id>.features.<feature>`

这是具体业务能力开关真源。

不要：

- 用 `acl.allowed_groups` 代替 feature gate
- 在代码中新增生产群号硬编码

## 7. ACL 与 feature gate 的区别

### ACL

- `acl.allowed_groups` 表示基础聊天准入
- `acl.private_allowed_users` 表示私聊基础准入
- `acl.group_open_access` 表示群基础开放准入的例外集合

### Feature gate

- `groups.registry.<group_id>.features.<feature>` 表示具体能力是否开放

例如：

- chat
- wotb / wotb_compare / wotb_clan_search / tank_stats
- group_card_audit / team_match / all_members_counter / group_level / weekly_report
- join_request_auto_approve / join_request_review / join_card_rename / join_welcome
- deer_checkin / niuniu_duel / ironblood_farm / zombie_base
- random_reply / local_docs / knowledge / startup_wake_notice

结论：

- ACL 决定“能不能进来”
- feature gate 决定“进来后能不能用某个功能”

## 8. 相关误判风险

常见误判包括：

- 把 `config/qqagent.yaml` 当成运行真源
- 把 README 中的 backend 描述当成当前事实
- 把 old `backend_decisions.md` 当成当前 backend 说明
- 把 direct_model / old HTTP backend / old gateway helper 当成当然可复用主链

这些判断都应避免。

## 9. 路径与默认值策略

运行时代码应避免依赖历史 workspace 绝对路径。

canonical service root 应优先通过当前文件位置推导，或通过明确的运行时配置获得，而不是从历史 `message_bridge` 路径硬编码继承。

fallback 默认值也应保持保守，并与当前 persistent-first 策略一致。

缺失配置时，不应静默重新启用 legacy subprocess fallback 或 CLI fallback。

runtime `safe_root` 也不应默认指向历史 `message_bridge` workspace，除非确实为了迁移兼容并且已有明确说明。

当 QQAgent workspace 发生迁移时，应同时复查这类 path-like runtime config 字段。

safe_root source of truth:

- Primary configured source: `qq_agent_service/config/config.yaml`
- Runtime security fallback: service root derived from `qq_agent_service/app/security.py`
- Historical `config/qqagent.yaml` is not runtime truth

`security.py` now consumes runtime config `safe_root` when available and falls back to the service root if config is missing or invalid.

运行时模块也应优先通过自己的文件位置推导 service root，而不是硬编码绝对 workspace 路径。

Runtime modules should avoid absolute workspace paths even when they point to the current QQAgent workspace. Service-internal paths should be derived from the module location or from the runtime config source.

Hot-path modules such as `router.py` should avoid service-root absolute paths, but path cleanup must not alter route decisions or business payload semantics.

Cross-project dependencies, especially QQManagerAgent state/knowledge paths, must be documented as external dependency boundaries rather than silently treated as QQAgent service-internal paths.

Service-internal path cleanup should not automatically rewrite intentional external dependency paths.

External dependency roots should be treated as explicit configuration boundaries:
- QQManagerAgent project root
- QQManagerAgent memory root
- QQManagerAgent knowledge root
- QQManagerAgent WOTB state root
- QQManagerAgent memory knowledge root

They are not QQAgent service-internal paths and should not be silently rewritten during service-root cleanup.

External roots are now read through `qq_agent_service/app/config_service.py`, with runtime config sourced from `qq_agent_service/config/config.yaml` and fallback defaults matching the previous hardcoded paths.

当前已按这个方向对齐的模块包括：

- `qq_agent_service/app/server.py`
- `qq_agent_service/skills/pdf_reader.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`

`config/qqagent.yaml` 仅应视为 template/reference/historical material，除非部署流程明确把它接入当前运行时。

本轮 scoped inventory 见：`docs/runtime_path_inventory_20260507.md`

## 10. 快速结论

如果只记一条：

- 看运行时配置先看 `qq_agent_service/config/config.yaml`

如果只记两条：

- backend 主链看 `persistent_backend.*`
- 群功能开关看 `groups.registry.<group_id>.features.*`
