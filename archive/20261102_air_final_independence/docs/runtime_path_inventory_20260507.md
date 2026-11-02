# Runtime Path Inventory - 2026-05-07

## Scope

本轮仅覆盖：

- `qq_agent_service/app/`
- `qq_agent_service/skills/`

不包含：

- `archive/*`
- `../QQManagerAgent/*`
- 仓库外相邻项目
- deploy templates 与仓库根历史材料的全量清点

## Summary

本轮对 scoped grep 命中的绝对路径做了分层判断：

- **低风险、明显仅用于 service 内 config/state/log 路径定位** 的模块，已改为基于 `Path(__file__).resolve()` 的 service-root 推导。
- **涉及跨项目外部路径、审计语义、测试/调试用途、或业务上下文不够清晰** 的命中，暂不修改，只记录 follow-up。
- 本轮 scoped grep 未在 `qq_agent_service/app/` 与 `qq_agent_service/skills/` 中发现旧 `message_bridge` 路径命中。

## Findings

| File | Path Literal | Category | Runtime Risk | Recommended Action | Status |
|---|---|---|---|---|---|
| `qq_agent_service/app/blitzkit_definitions_loader.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/group_identity_gate.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/blitzkit_tank_resolver.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/async_reply.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/state.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/group_registry.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service/project root from module path | Converted to service-root derivation |
| `qq_agent_service/app/local_tank_db.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/audit_logger.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/manager_client.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/wotinspector_armor_client.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/config_service.py` | current `QQAgent/qq_agent_service` and `/home/leon/OpenClawWorkspaces` | Runtime code | relocation risk for runtime config / external binding path fallback | derive service/project root from module path | Converted to service/project-root derivation |
| `qq_agent_service/app/output_filter.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/outbound_service.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/model_backend.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/blitzkit_tank_formatter.py` | absolute log path under current service root | Runtime code | workspace relocation risk | derive log path from module path | Converted to service-root derivation |
| `qq_agent_service/app/acl.py` | current `QQAgent/qq_agent_service` service root | Runtime code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/join_request_review.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/join_card_rename.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/join_welcome.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/all_members_counter.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/join_request_admin.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/skills/tank_stats.py` | current `QQAgent/qq_agent_service` service root | Skill code | workspace relocation risk | derive service root from module path | Converted to service-root derivation |
| `qq_agent_service/app/router.py` | current `QQAgent/qq_agent_service` service root | Runtime code | medium, but router is hot path | leave this round, handle in dedicated follow-up | Needs follow-up |
| `qq_agent_service/app/manager_core.py` | current service-root literals plus audit payload file paths | Runtime code | medium, path literals partly audit semantics | leave this round to avoid router/manager-core logic churn | Needs follow-up |
| `qq_agent_service/app/knowledge_base.py` | current service-root index path and external QQManagerAgent KB path | Runtime code | mixed, includes cross-project dependency | leave until dedicated external-path review | Left unchanged with reason |
| `qq_agent_service/app/napcat_client.py` | project-root absolute path | Runtime code | medium, affects adapter config path | follow up with project-root derivation pass | Needs follow-up |
| `qq_agent_service/app/group_level_quota.py` | service root + root config + adapter config | Runtime code | medium, multiple config sources | follow up after runtime/root-config boundary review | Needs follow-up |
| `qq_agent_service/app/random_reply.py` | service root absolute path | Runtime code | medium, includes admin writeback to config | follow up separately | Needs follow-up |
| `qq_agent_service/app/manager_client.py` | config path use | Runtime code | already low-risk and fixed | none | Converted to service-root derivation |
| `qq_agent_service/skills/weekly_legion_report.py` | service-root literals + cross-project KB path | Skill code | medium, large file and image/report pipeline | leave this round, do dedicated weekly-report path pass | Needs follow-up |
| `qq_agent_service/skills/team_match.py` | service-root absolute path | Skill code | medium, large feature module with timers/state | leave this round | Needs follow-up |
| `qq_agent_service/skills/group_card_audit.py` | service-root + project-root + external bindings path | Skill code | medium, touches NapCat and audit flow | leave until dedicated pass | Needs follow-up |
| `qq_agent_service/skills/wotb_stats.py` | service-root + project-root + QQManagerAgent external state | Skill code | high, heavily coupled cross-project path usage | leave unchanged this round | Left unchanged with reason |
| `qq_agent_service/skills/image_source_test.py` | project-root absolute path | Test/debug only | low runtime risk, test-only | keep as debug/test path for now | Left unchanged with reason |

## Categories

- Runtime code
- Skill code
- Deploy template
- Current documentation
- Historical documentation
- Archive snapshot
- Test/debug only

## P2.11 Hot-path Follow-up

| File | Path Literal | Decision | Reason | Status |
|---|---|---|---|---|
| `qq_agent_service/app/group_level_quota.py` | current `QQAgent/qq_agent_service` service root | Converted to service-root derivation | Service-internal runtime/state/log path only. Root config and adapter config boundaries were preserved unchanged. | Done, low risk |
| `qq_agent_service/app/random_reply.py` | current `QQAgent/qq_agent_service` service root | Converted to service-root derivation | Service-internal state/log/runtime-config writeback target only. Writeback semantics remain the same service-local file. | Done, low risk |
| `qq_agent_service/app/router.py` | current `QQAgent/qq_agent_service` service root | Converted to service-root derivation | Hit was limited to service root for runtime config and inbound image cache location. No route decision or payload semantics changed. | Done, low risk on path layer; hot-path file kept otherwise unchanged |
| `qq_agent_service/app/manager_core.py` | current `QQAgent/qq_agent_service` service root; audit payload literals for `router.py` and `knowledge_base.py` | Partially converted, partially retained | Converted only service-internal runtime/log/state locator paths. Retained audit payload literals because they are payload/observability fields rather than required runtime locators, and changing them could alter downstream audit semantics. | Partial, medium follow-up remains for payload literal review |

### P2.11 Notes

- 本轮未扩展到 cross-project 模块：`knowledge_base.py`、`weekly_legion_report.py`、`team_match.py`、`group_card_audit.py`、`wotb_stats.py`。
- `manager_core.py` 仍保留当前 QQAgent workspace 绝对路径命中，但仅位于 `kb_pipeline_marker` audit payload 中，不再作为 service-root locator。
- 本轮四个 hot-path 文件 scoped grep 仍未发现旧 `message_bridge` 路径。

## P2.12 Cross-project Dependency Review

| File | Path Literal / Dependency | Category | Decision | Reason | Status |
|---|---|---|---|---|---|
| `qq_agent_service/app/manager_core.py` | `kb_pipeline_marker` path literals for router / knowledge_base | audit_payload_marker | Converted to module identifiers and basename hint | Marker is diagnostic/audit metadata, not runtime path resolution. Module identifiers preserve searchability while removing workspace-coupled absolute paths. | converted |
| `qq_agent_service/app/manager_core.py` | `QQManagerAgent/memory`, `QQManagerAgent/knowledge_base` | cross_project_dependency | Kept intentionally | These are active external data dependencies for persona memory / knowledge context, not service-internal locators. | kept_intentionally |
| `qq_agent_service/app/knowledge_base.py` | QQAgent `state/kb_index` | service_internal_locator | Converted to service-root derivation | Service-local index/cache path, low-risk to derive from module location. | converted |
| `qq_agent_service/app/knowledge_base.py` | `QQManagerAgent/knowledge_base` | cross_project_dependency | Kept, follow-up config boundary needed | Current KB corpus lives outside QQAgent. This is a real external dependency and should be configuration-backed in a later pass, not silently rewritten now. | needs_config_boundary |
| `qq_agent_service/skills/weekly_legion_report.py` | QQAgent `logs/`, `state/weekly_reports`, `config/config.yaml`, `state/inbound_images` | service_internal_locator | Converted to service-root derivation | These are service-local runtime/state paths. Conversion does not change weekly report business logic. | converted |
| `qq_agent_service/skills/weekly_legion_report.py` | `QQManagerAgent/memory/knowledge_base` | cross_project_dependency | Kept intentionally | Weekly report subgroup data depends on external QQManagerAgent knowledge data. Not safe to retarget in this pass. | kept_intentionally |
| `qq_agent_service/skills/team_match.py` | QQAgent `logs/`, `config/config.yaml`, `state/team_match` | service_internal_locator | Converted to service-root derivation | Pure service-local state/config/log locator paths. | converted |
| `qq_agent_service/skills/group_card_audit.py` | QQAgent `state/group_card_audit` | service_internal_locator | Converted to service-root derivation | Service-local audit state path only. | converted |
| `qq_agent_service/skills/group_card_audit.py` | `get_wotb_bindings_path()` / NapCat adapter config | diagnostic_hint / cross_project_dependency | Kept intentionally | Bindings path comes from config service boundary; NapCat adapter config is project-level runtime config, not a QQManagerAgent file rewrite target. | kept_intentionally |
| `qq_agent_service/skills/wotb_stats.py` | QQAgent legacy state/log/config paths | service_internal_locator | Converted to service-root derivation | Service-local legacy/cache/log paths can be safely derived. | converted |
| `qq_agent_service/skills/wotb_stats.py` | `QQManagerAgent/memory/wotb` | cross_project_dependency | Kept, follow-up config boundary needed | Current WOTB canonical state is external to QQAgent and intentionally shared. This should later become an explicit config boundary rather than an in-file literal. | needs_config_boundary |

### P2.12 Notes

- 本轮 review 范围内未发现旧 `message_bridge` 路径命中。
- `manager_core.py` 的 `kb_pipeline_marker` 已从 workspace 绝对路径改为 module identifier / file basename 组合，不再携带当前 QQAgent workspace 路径。
- `knowledge_base.py`、`weekly_legion_report.py`、`wotb_stats.py` 仍保留 QQManagerAgent cross-project 绝对路径，已分类为外部依赖边界而非 service-internal locator。
- `team_match.py` 与 `group_card_audit.py` 在本轮 review 中未发现新的 QQManagerAgent 绝对路径命中。

## P2.13 External Dependency Root Boundary

| File | External Dependency | Current Source | Decision | Reason | Status |
|---|---|---|---|---|---|
| `qq_agent_service/app/manager_core.py` | `QQManagerAgent/memory` | configured_external_root via `get_qqmanager_memory_root()` | centralize in `config_service.py` | Memory root is an active external dependency boundary and can be read-only centralized without changing memory semantics. | centralized |
| `qq_agent_service/app/manager_core.py` | `QQManagerAgent/knowledge_base` | configured_external_root via `get_qqmanager_knowledge_root()` | centralize in `config_service.py` | KB corpus root is external, not service-internal; helper keeps semantics unchanged while removing scattered literals. | centralized |
| `qq_agent_service/app/knowledge_base.py` | `QQManagerAgent/knowledge_base` | configured_external_root via `get_qqmanager_knowledge_root()` | centralize in `config_service.py` | Retrieval corpus remains external; only locator source changed. `INDEX_DIR` remains service-internal. | centralized |
| `qq_agent_service/skills/weekly_legion_report.py` | `QQManagerAgent/memory/knowledge_base` | special_external_root via `get_qqmanager_memory_knowledge_root()` | centralize as special external root | This path is not the same as `knowledge_root`; it intentionally points at `memory/knowledge_base`. | centralized |
| `qq_agent_service/skills/wotb_stats.py` | `QQManagerAgent/memory/wotb` | configured_external_root via `get_qqmanager_wotb_state_root()` | centralize in `config_service.py` | WOTB canonical state remains external and shared; helper preserves file layout and behavior. | centralized |
| `qq_agent_service/skills/group_card_audit.py` | `get_wotb_bindings_path()` | already_boundary_helper | keep helper boundary | Bindings path was already config-driven and should stay separate from service-internal path cleanup. | documented_boundary |
| `qq_agent_service/skills/group_card_audit.py` | `NAPCAT_CFG_PATH` | service_internal_locator / project-level runtime locator | keep intentionally | NapCat adapter config is a QQAgent project/runtime boundary, not a QQManagerAgent external root. | kept_intentionally |
| `qq_agent_service/app/config_service.py` | QQManagerAgent project, memory, knowledge, WOTB, memory-knowledge roots | configured_external_root + centralized_fallback_external_root | make central read-only entrypoint | Module already reads runtime config, has path-resolution helpers, and has no runtime side effects beyond config load. | centralized |

## Actions

- Converted to service-root derivation
- Left unchanged with reason
- Needs follow-up
