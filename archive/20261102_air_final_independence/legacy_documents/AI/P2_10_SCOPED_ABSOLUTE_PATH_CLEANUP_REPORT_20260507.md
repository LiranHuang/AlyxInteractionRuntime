# P2.10 Scoped Absolute Path Cleanup Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.10 scoped absolute-path inventory and core runtime cleanup，重点包括：

- 对 `qq_agent_service/app/` 与 `qq_agent_service/skills/` 做 scoped absolute path inventory
- 仅收口明显低风险、仅用于 service 内路径定位的绝对路径
- 不扩展到 router 主业务逻辑、worker 协议、QQManagerAgent 相邻项目
- 更新文档并输出 inventory / report

## 2. 本轮读取文件

- `qq_agent_service/app/security.py`
- `qq_agent_service/app/server.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/skills/pdf_reader.py`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_9_PERSISTENT_BACKEND_BASE_CLEANUP_REPORT_20260507.md`
- `README.md`
- 以及 scoped grep 命中的相关 `qq_agent_service/app/*` / `qq_agent_service/skills/*` 文件

## 3. scoped grep 命中摘要

### 3.1 当前 `QQAgent/qq_agent_service` 绝对路径命中

命中较多，主要分为几类：

- runtime code 中的 `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
- runtime code 中的 `LOG_PATH / CONFIG_PATH / STATE_DIR / INDEX_DIR` 等派生路径
- skill code 中的 service 内 state/log/config 路径
- 少数 project-root 级绝对路径，如 `Path('/home/leon/OpenClawWorkspaces/QQAgent')`
- 少数 cross-project 外部路径，如 `QQManagerAgent/knowledge_base`、`QQManagerAgent/memory/wotb`
- 少数 test/debug-only 路径

### 3.2 旧 `message_bridge` 路径命中

本轮 scoped grep 在 `qq_agent_service/app/` 与 `qq_agent_service/skills/` 中未发现旧 `message_bridge` 路径命中。

## 4. path inventory 摘要

新增：

- `docs/runtime_path_inventory_20260507.md`

inventory 中将命中分为：

- 已转换为 service-root derivation
- 仅记录、暂不修改
- 需要 follow-up 的中等风险路径

本轮 inventory 明确不纳入：

- `archive/*`
- `../QQManagerAgent/*`
- 其他 scoped 之外目录

## 5. 修改了哪些 runtime code

本轮已修改的 runtime code：

- `qq_agent_service/app/blitzkit_definitions_loader.py`
- `qq_agent_service/app/group_identity_gate.py`
- `qq_agent_service/app/blitzkit_tank_resolver.py`
- `qq_agent_service/app/async_reply.py`
- `qq_agent_service/app/state.py`
- `qq_agent_service/app/group_registry.py`
- `qq_agent_service/app/local_tank_db.py`
- `qq_agent_service/app/audit_logger.py`
- `qq_agent_service/app/manager_client.py`
- `qq_agent_service/app/wotinspector_armor_client.py`
- `qq_agent_service/app/config_service.py`
- `qq_agent_service/app/output_filter.py`
- `qq_agent_service/app/outbound_service.py`
- `qq_agent_service/app/model_backend.py`
- `qq_agent_service/app/blitzkit_tank_formatter.py`
- `qq_agent_service/app/acl.py`

共同改法：

- 将当前 workspace/service-root 硬编码替换为 `Path(__file__).resolve().parents[...]`
- 保持原有相对路径语义不变
- 未引入新 config loader、未引入循环 import

## 6. 修改了哪些 skill code

本轮已修改的 skill code：

- `qq_agent_service/skills/join_request_review.py`
- `qq_agent_service/skills/join_card_rename.py`
- `qq_agent_service/skills/join_welcome.py`
- `qq_agent_service/skills/all_members_counter.py`
- `qq_agent_service/skills/join_request_admin.py`
- `qq_agent_service/skills/tank_stats.py`

共同改法：

- 将 service 内 `state/config/log` 绝对路径改为基于模块位置推导
- 未改业务逻辑、未改模型调用或附件/OCR策略

## 7. 哪些命中未修改及原因

### Runtime code 未修改

- `qq_agent_service/app/router.py`
  - 原因：router 是主热路径，本轮避免触碰主业务逻辑。
- `qq_agent_service/app/manager_core.py`
  - 原因：除 `BASE` 外还包含 audit payload 中的路径字面量，语义边界不止是路径定位。
- `qq_agent_service/app/knowledge_base.py`
  - 原因：混合了 service 内索引路径和跨项目 `QQManagerAgent` knowledge base 路径，需单独审视。
- `qq_agent_service/app/napcat_client.py`
  - 原因：涉及 project-root 级 adapter config 路径，建议和其余 root-level path 一起处理。
- `qq_agent_service/app/group_level_quota.py`
  - 原因：同时依赖 runtime config / root config / adapter config，边界比单纯 service-root 稍复杂。
- `qq_agent_service/app/random_reply.py`
  - 原因：虽可改，但模块含 config writeback 行为，适合单独做小心清理。

### Skill code 未修改

- `qq_agent_service/skills/weekly_legion_report.py`
  - 原因：大文件，路径涉及图片/OCR/长图/外部知识库，建议单独做专题 pass。
- `qq_agent_service/skills/team_match.py`
  - 原因：功能较大，含 timer/state/outbound 逻辑，本轮不扩大。
- `qq_agent_service/skills/group_card_audit.py`
  - 原因：混合 service-root、project-root、NapCat 和外部绑定路径，适合独立 pass。
- `qq_agent_service/skills/wotb_stats.py`
  - 原因：强依赖 `QQManagerAgent` 外部 state，属于跨项目路径耦合，不宜在本轮顺手改。
- `qq_agent_service/skills/image_source_test.py`
  - 原因：test/debug-only，用途明确，不属于生产主链核心 runtime 清理优先级。

## 8. 是否发现旧 `message_bridge` 路径

在本轮 scoped grep 范围内：

- 未发现 `qq_agent_service/app/` 与 `qq_agent_service/skills/` 下仍残留旧 `message_bridge` 路径命中。

## 9. 是否发现当前 `QQAgent/qq_agent_service` 绝对路径

是。

- 发现大量当前 `QQAgent/qq_agent_service` 绝对路径命中。
- 本轮仅收口其中低风险、明显仅用于 service 内路径定位的部分。
- 仍有一批中等风险 / 跨项目 / test-debug 路径留待后续。

## 10. 本轮修改文件

- `qq_agent_service/app/blitzkit_definitions_loader.py`
- `qq_agent_service/app/group_identity_gate.py`
- `qq_agent_service/app/blitzkit_tank_resolver.py`
- `qq_agent_service/app/async_reply.py`
- `qq_agent_service/app/state.py`
- `qq_agent_service/app/group_registry.py`
- `qq_agent_service/app/local_tank_db.py`
- `qq_agent_service/app/audit_logger.py`
- `qq_agent_service/app/manager_client.py`
- `qq_agent_service/app/wotinspector_armor_client.py`
- `qq_agent_service/app/config_service.py`
- `qq_agent_service/app/output_filter.py`
- `qq_agent_service/app/outbound_service.py`
- `qq_agent_service/app/model_backend.py`
- `qq_agent_service/app/blitzkit_tank_formatter.py`
- `qq_agent_service/app/acl.py`
- `qq_agent_service/skills/join_request_review.py`
- `qq_agent_service/skills/join_card_rename.py`
- `qq_agent_service/skills/join_welcome.py`
- `qq_agent_service/skills/all_members_counter.py`
- `qq_agent_service/skills/join_request_admin.py`
- `qq_agent_service/skills/tank_stats.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_10_SCOPED_ABSOLUTE_PATH_CLEANUP_REPORT_20260507.md`

## 11. 本轮未修改内容

- 未修改 router 主业务逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未修改 ACL 策略语义
- 未清理 archive 历史快照
- 未修改相邻 QQManagerAgent 项目

## 12. 是否做静态检查

是。

本轮优先尝试对实际修改过的 Python 文件做 `py_compile`，避免因为仓库内无关既有文件问题而扩大清理范围。

## 13. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.
This was a scoped static/path cleanup, not a runtime integration validation.

## 14. 当前风险

1. 仍有多处当前 `QQAgent` workspace 绝对路径残留，尤其在 `router.py`、`manager_core.py`、`knowledge_base.py`、`group_level_quota.py`、`random_reply.py`、`team_match.py`、`weekly_legion_report.py`、`wotb_stats.py`。
2. `config_service.py` 仍保留对 `QQManagerAgent` 外部 bindings path 的默认回退，只是本轮把它改成 project-root 相对推导，并未改变跨项目耦合事实。
3. `knowledge_base.py`、`wotb_stats.py`、`weekly_legion_report.py` 仍依赖外部 `QQManagerAgent` 路径，这不属于简单 service-root cleanup 可彻底解决的问题。
4. 本轮没有做 live endpoint / message flow / systemd 验证，因此不能宣称 runtime 路径迁移已完整验证。

## 15. 下一步建议

1. 做一轮 **core runtime follow-up pass**，优先处理 `router.py`、`manager_core.py`、`group_level_quota.py`、`random_reply.py` 中剩余的当前 workspace 绝对路径。
2. 为 `knowledge_base.py`、`wotb_stats.py`、`weekly_legion_report.py` 做一轮 **cross-project path dependency review**，明确哪些属于故意的 QQManagerAgent 外部依赖，哪些只是历史硬编码。
3. 如果允许，再做一次 **只读 post-cleanup path inventory verification**，结合 scoped grep 和 py_compile 输出，确认剩余命中是否都被合理分类为 follow-up / debug / cross-project dependency。
