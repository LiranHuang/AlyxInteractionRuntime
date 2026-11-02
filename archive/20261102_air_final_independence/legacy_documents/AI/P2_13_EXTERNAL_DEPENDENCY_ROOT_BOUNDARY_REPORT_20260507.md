# P2.13 External Dependency Root Boundary Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.13 external dependency root boundary design and minimal config consolidation，聚焦 QQManagerAgent external roots 的最小配置化收口。

## 2. 本轮读取文件

- `qq_agent_service/app/config_service.py`
- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/knowledge_base.py`
- `qq_agent_service/skills/weekly_legion_report.py`
- `qq_agent_service/skills/wotb_stats.py`
- `qq_agent_service/skills/group_card_audit.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_12_CROSS_PROJECT_PATH_DEPENDENCY_REPORT_20260507.md`
- `README.md`

## 3. scoped grep 命中摘要

命中点主要为：

- `manager_core.py`
  - `QQManagerAgent/memory`
  - `QQManagerAgent/knowledge_base`
- `knowledge_base.py`
  - `QQManagerAgent/knowledge_base`
- `weekly_legion_report.py`
  - `QQManagerAgent/memory/knowledge_base`
- `wotb_stats.py`
  - `QQManagerAgent/memory/wotb`
- `config_service.py`
  - `QQManagerAgent/memory/wotb/bindings.json` fallback
- `config.yaml`
  - `wotb.bindings_path: QQManagerAgent/memory/wotb/bindings.json`

未发现新的 `message_bridge` 路径命中。

## 4. `config_service.py` 是否适合作为统一入口

适合。

理由：

- 已经是 runtime config 读取入口，直接读取 `qq_agent_service/config/config.yaml`
- 已有 path resolution helper，`get_wotb_bindings_path()` 已体现相同职责
- 无配置写回、副作用初始化、外部服务启动或业务逻辑触发
- import 面轻，作为只读 helper 风险低
- 本轮涉及模块已存在从 skill/runtime 层调用 config helper 的模式，未引入新的明显循环依赖

因此本轮优先复用 `config_service.py`，不新增 `external_paths.py`。

## 5. 是否新增 helper 或配置项

有。

新增 runtime config section：

- `external_dependencies.qqmanageragent.*`

新增只读 helper：

- `get_external_dependency_roots()`
- `get_qqmanager_project_root()`
- `get_qqmanager_memory_root()`
- `get_qqmanager_knowledge_root()`
- `get_qqmanager_wotb_state_root()`
- `get_qqmanager_memory_knowledge_root()`

同时将 `get_wotb_bindings_path()` 改为复用集中后的 WOTB external root。

## 6. external dependency roots 配置结构设计

本轮采用结构 A，并与现有 `config.yaml` 顶层 section 风格保持一致：

```yaml
external_dependencies:
  qqmanageragent:
    project_root: /home/leon/OpenClawWorkspaces/QQManagerAgent
    memory_root: /home/leon/OpenClawWorkspaces/QQManagerAgent/memory
    knowledge_root: /home/leon/OpenClawWorkspaces/QQManagerAgent/knowledge_base
    wotb_state_root: /home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb
    memory_knowledge_root: /home/leon/OpenClawWorkspaces/QQManagerAgent/memory/knowledge_base
```

说明：

- 保持了所有现有实际目标路径不变
- 明确表达这是 external dependency，而不是 QQAgent service-internal path
- 额外补了 `memory_knowledge_root`，用于承接 `weekly_legion_report.py` 的特殊路径语义

## 7. `manager_core.py` 处理结果

已改为：

- `MEMORY_DIR = get_qqmanager_memory_root()`
- `KNOWLEDGE_BASE_DIR = get_qqmanager_knowledge_root()`

未改变：

- long-term memory 读写语义
- KB pipeline 行为
- manager_core 对外协议语义

## 8. `knowledge_base.py` 处理结果

已改为：

- `KB_ROOT = get_qqmanager_knowledge_root().resolve()`

未改变：

- `INDEX_DIR`
- retrieval / native_tool / local search 开关
- knowledge retrieval 业务行为

## 9. `weekly_legion_report.py` 处理结果

判断结果：

- 该路径实际语义是 `QQManagerAgent/memory/knowledge_base`
- 与 `knowledge_root` 不是同义路径

本轮处理：

- 新增 `get_qqmanager_memory_knowledge_root()`
- `KB_BASE` 改为该 helper

这样保留了原始特殊 external root 语义，没有误改为 `knowledge_root`。

## 10. `wotb_stats.py` 处理结果

已改为：

- `STATE_DIR = get_qqmanager_wotb_state_root()`

未改变：

- WOTB state 文件结构
- 权限同步逻辑
- profile 读取逻辑

## 11. `group_card_audit.py` 处理结果

未改代码。

判断结果：

- `get_wotb_bindings_path()` 已经是合理边界 helper
- `NAPCAT_CFG_PATH` 属于 QQAgent project-level runtime config boundary，不属于 QQManagerAgent external root
- 本轮只做文档化说明，不做额外重构

## 12. 本轮修改了哪些 external paths

本轮未改变任何 external dependency 的实际目标路径。

本轮仅将以下外部路径读取方式从 scattered hardcoded literal 收敛为集中 helper/config 读取：

- QQManagerAgent memory root
- QQManagerAgent knowledge root
- QQManagerAgent WOTB state root
- QQManagerAgent memory knowledge root
- WOTB bindings fallback root

## 13. 哪些 paths 保留及原因

保留：

- `group_card_audit.py` 的 `get_wotb_bindings_path()`
  - 原因：已是合理 helper boundary
- `group_card_audit.py` 的 `NAPCAT_CFG_PATH`
  - 原因：属于 QQAgent project-level runtime locator，不是 QQManagerAgent external root
- `config.yaml` 中 `wotb.bindings_path: QQManagerAgent/memory/wotb/bindings.json`
  - 原因：这是 runtime-configured external dependency，不是 service-internal path

## 14. 哪些 paths 仍需后续配置化

本轮主要 external roots 已收敛。

仍可后续继续收口或增强的点：

- `wotb.bindings_path` 可在未来选择显式引用 external root 约定，但本轮未改语义
- scoped 范围外模块若还有 QQManagerAgent literal，需要单独 inventory
- 若后续需要更强 observability，可单独实现 external root existence diagnostics

## 15. 是否仍有 `message_bridge` 路径

否。

本轮 scoped grep 未发现 `message_bridge` 路径。

## 16. 是否仍有 current QQAgent service-root absolute path

本轮 scoped 范围内，未新增当前 QQAgent service-root absolute path 问题。

P2.13 目标文件中本轮关注的是 QQManagerAgent cross-project root 收敛，不涉及新的 service-root literal 引入。

## 17. 是否仍有 QQManagerAgent cross-project absolute path

有。

但语义已经变化：

- 仍保留于 runtime config 默认值和 config-driven path 中
- 不再散落为多个模块中的独立 hardcoded locator
- 现在属于集中式 configured external dependency / centralized fallback external root

## 18. 本轮修改文件

- `qq_agent_service/app/config_service.py`
- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/knowledge_base.py`
- `qq_agent_service/skills/weekly_legion_report.py`
- `qq_agent_service/skills/wotb_stats.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_13_EXTERNAL_DEPENDENCY_ROOT_BOUNDARY_REPORT_20260507.md`

## 19. 本轮未修改内容

- 未修改 router 业务判断逻辑
- 未修改 manager_core 外部协议语义
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未修改 ACL 策略语义
- 未修改相邻 QQManagerAgent 项目文件
- 未迁移、复制或重建 QQManagerAgent 数据
- 未清理 archive 历史快照

## 20. 是否做静态检查

是。

对本轮修改过的 Python 文件执行最小 `py_compile` 检查。

## 21. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.
This was a scoped static/config-boundary step, not a runtime integration validation.

## 22. 当前风险

1. `config_service.py` 现在承担更多 external root helper 职责，后续若该文件引入重逻辑，需要继续防止 helper 污染。
2. 本轮未做 live validation，不能声明 cross-project root 在当前部署下一定存在且可读。
3. `weekly_legion_report.py` 的 `memory_knowledge_root` 是 special external root，后续维护时需要避免误并到 `knowledge_root`。
4. `wotb.bindings_path` 仍是单独配置键，虽然 fallback 已集中，但它与 `external_dependencies` 的协同仍需文档保持清晰。

## 23. 下一步建议

1. 做一次 scoped runtime-read-only validation，检查 configured external roots 的存在性与可读性，但不启动服务、不改数据。
2. 继续 inventory scoped 范围外模块，确认是否还有残留 QQManagerAgent literal 未收敛。
3. 如果后续需要运维可见性，再单独设计 external-root diagnostics surface，而不是混入本轮最小补丁。
