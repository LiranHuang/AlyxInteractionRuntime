# QQAgent 文档一致性审计

审计日期：2026-05-07
判断依据优先级：运行时配置 > 当前代码 > 新清理报告/专题文档 > README > 旧决策文档

| File | Current Problem | Truth Source | Recommended Fix | Priority |
|---|---|---|---|---|
| `README.md` | 仍写当前生产链路含 CLI fallback enabled，且把 conversation mode 写成 `hybrid` + CLI fallback retained，落后于当前 runtime config | `qq_agent_service/config/config.yaml`, `qq_agent_service/app/openclaw_persistent_backend.py`, `qq_agent_service/app/router.py` | 小范围纠偏 backend 描述，加入“当前生产主链”与“配置真源”说明，把 CLI/旧 backend 移到 historical notes | P0 |
| `docs/backend_decisions.md` | 明确写 `production backend = cli`，与当前 `model_backend.mode = persistent` 冲突 | `qq_agent_service/config/config.yaml` | 标记为 historical / deprecated，或重写为“历史决策记录”，并加顶部警告：不可作为当前运行事实 | P0 |
| `docs/architecture.md` | 之前为空白或信息不足，无法承载当前真实架构 | 当前代码与 runtime config | 已在本轮补齐为真实架构文档，后续按代码继续维护 | Done/P0 |
| `docs/admin_web.md` | 当前只有标题，无落地能力说明，容易让人误判已有 admin web | 文件本身 + 当前代码未体现落地主链 | 标记为 placeholder / not implemented；若保留，至少补一行“当前未落地”说明 | P1 |
| `MIGRATION_FROM_MESSAGE_BRIDGE.md` | 只有迁移时间与路径，缺少“历史迁移材料”定位，容易被误读成当前运行说明 | 文件本身 + 当前 runtime chain | 加顶部说明：这是迁移记录，不是当前架构真源 | P2 |
| `docs/conversation_mode.md` | 写有 “persistent production path is usable with CLI fallback retained”，与当前 backend runtime `fallback_to_cli = false` 冲突 | `qq_agent_service/config/config.yaml`, `qq_agent_service/app/openclaw_persistent_backend.py` | 修正 reset 边界与 hybrid 定义，移除 CLI fallback retained 当前态表述 | P0 |
| `docs/group_registry.md` | 整体方向正确，但示例与当前实际配置细节未必完全同步 | `qq_agent_service/config/config.yaml` | 保持为当前专题文档，后续按 registry 新字段小修 | P2 |
| `docs/wotb_permission_sync.md` | 当前内容基本与代码一致，风险较低 | `qq_agent_service/app/wotb_binding.py` | 维持现状，后续仅在权限逻辑变更时同步 | Keep |
| `config/qqagent.yaml` | 容易被误读为运行时主配置；且与 `qq_agent_service/config/config.yaml` 存在潜在冲突风险 | `qq_agent_service/config/config.yaml`, `docs/group_registry.md` | 不一定改内容，但必须在文档中明确标注其为 template/mirror/deployment reference，不是 runtime truth | P0 |
| `archive/20260429_legacy_runtime/*` | 包含 `mock_napcat.py`, `mock_openclaw.py`, `start_bridge.sh`, `test_commands.md` 等，容易让人误判当前仍依赖 mock/legacy runtime | archive 目录名 + 当前 runtime config | 保留归档，但在审计文档和后续 index 中标记为 legacy runtime only | P2 |
| `archive/cutover_20260501_011456/*` | 包含旧 service / qqagent.yaml / bridge.yaml 快照，可能被误读为当前部署真源 | archive 目录名 + 当前 config | 标记 historical snapshot，不作为当前配置说明来源 | P2 |
| `archive/cutover_20260501_090627/*` | 同上，属于 cutover 快照，不应参与当前架构判断 | archive 目录名 + 当前 config | 标记 historical snapshot | P2 |
| `archive/20260429_old_docs/*` | 目录名已提示 old docs，但仍可能被引用为当前事实 | archive 目录名 + 当前 code/config | 在 archive 索引或审计里明确“不要用于当前运行判断” | P3 |

## 重点冲突结论

### 1. README 是否仍写 CLI fallback enabled

是。

当前 README 明确写：

- `CLI backend 保留为 fallback`
- `CLI fallback: enabled`

这与当前 runtime config 冲突：

- `model_backend.fallback_to_cli = false`
- `persistent_backend.fallback_to_cli = false`

### 2. backend_decisions 是否仍写 production backend = cli

是。

`docs/backend_decisions.md` 当前仍写：

- `production backend = cli`

这与当前运行配置直接冲突。

### 3. architecture.md 是否仍为空白

本轮前近似空白/不完整。

本轮已补齐。

### 4. admin_web.md 是否仍为空白或未落地

是。

当前只有：

- `# Admin Web`

没有任何落地说明。

### 5. 是否存在把 `config/qqagent.yaml` 误描述为运行真源的内容

存在风险。

已知当前专题文档 `docs/group_registry.md` 已明确说明 runtime primary config 是：

- `qq_agent_service/config/config.yaml`

但 README 和历史材料仍足以诱导误判，必须补统一说明。

### 6. 是否存在把 direct_model / old gateway helper 误描述为主链的内容

本轮未在 README 顶层直接看到 direct_model 被写成主链，但旧 backend 决策文档与 cleanup 之前的叙事仍会让人误以为：

- CLI 是主链
- gateway_single 是实验中的准主链
- old helper 仍是当前候选

这需要通过架构文档与 README 修订草案纠偏。

## 建议处理方式

### 应更新

- `README.md`
- `docs/conversation_mode.md`
- `docs/admin_web.md`

### 应标记 historical / deprecated

- `docs/backend_decisions.md`
- `MIGRATION_FROM_MESSAGE_BRIDGE.md`
- `archive/*` 中 cutover / legacy runtime / old docs 相关材料

### 已在本轮补强

- `docs/architecture.md`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `docs/user_profile_affinity_policy.md`

## 审计结论

当前最大问题不是代码主链混乱，而是文档层级还没有完全追上真实运行状态。

最关键的纠偏点有三个：

1. 把 runtime config 重新立为唯一运行真源
2. 把 persistent node worker server 写清楚为当前生产主链
3. 把 CLI / gateway_single / old HTTP backend 明确降级为历史材料
