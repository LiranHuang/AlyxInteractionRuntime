# P2.12 Cross-project Path Dependency Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.12 cross-project path dependency review and audit payload cleanup，重点包括：

- 审视 `manager_core.py` 中 `kb_pipeline_marker` 的 audit payload 路径字面量
- 审视 `knowledge_base.py`、`weekly_legion_report.py`、`team_match.py`、`group_card_audit.py`、`wotb_stats.py` 中的 cross-project path dependency
- 仅修明确低风险、service-internal 的 locator path
- 明确区分 runtime locator / cross-project dependency / audit payload / diagnostic hint / follow-up boundary
- 更新 inventory、文档与报告

## 2. 本轮读取文件

- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/knowledge_base.py`
- `qq_agent_service/skills/weekly_legion_report.py`
- `qq_agent_service/skills/team_match.py`
- `qq_agent_service/skills/group_card_audit.py`
- `qq_agent_service/skills/wotb_stats.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_11_HOTPATH_ABSOLUTE_PATH_CLEANUP_REPORT_20260507.md`
- `README.md`

## 3. scoped grep 命中摘要

### 3.1 当前 QQAgent workspace/service root 命中

初始命中：

- `qq_agent_service/app/manager_core.py`
  - `kb_pipeline_marker` payload 中 `router_file` / `knowledge_base_file`
- `qq_agent_service/app/knowledge_base.py`
  - `INDEX_DIR = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/kb_index').resolve()`
- `qq_agent_service/skills/weekly_legion_report.py`
  - `LOG_PATH`
  - `STATE_BASE`
  - `QQAGENT_CONFIG_PATH`
  - `inbound_images`
- `qq_agent_service/skills/team_match.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
- `qq_agent_service/skills/group_card_audit.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
- `qq_agent_service/skills/wotb_stats.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`

### 3.2 QQManagerAgent cross-project 命中

- `qq_agent_service/app/manager_core.py`
  - `QQManagerAgent/memory`
  - `QQManagerAgent/knowledge_base`
- `qq_agent_service/app/knowledge_base.py`
  - `QQManagerAgent/knowledge_base`
- `qq_agent_service/skills/weekly_legion_report.py`
  - `QQManagerAgent/memory/knowledge_base`
- `qq_agent_service/skills/wotb_stats.py`
  - `QQManagerAgent/memory/wotb`

### 3.3 仅字符串级 QQManagerAgent 命中

与 3.2 一致，无额外历史注释型命中。

### 3.4 `message_bridge` 命中

本轮 scoped grep 未发现旧 `message_bridge` 路径命中。

## 4. `manager_core.py` `kb_pipeline_marker` 判断

判断结果：

- `kb_pipeline_marker` 中的 `router_file` / `knowledge_base_file` 属于 audit payload / diagnostic marker
- 不参与 runtime path resolution
- 当前未见其作为文件读取定位器使用
- 当前未见其参与 manager request 外部协议决策语义

本轮处理：

- 将：
  - `router_file: '/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/app/router.py'`
  - `knowledge_base_file: '/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/app/knowledge_base.py'`
- 改为：
  - `router_module: 'qq_agent_service.app.router'`
  - `manager_core_module: 'qq_agent_service.app.manager_core'`
  - `knowledge_base_module: 'qq_agent_service.app.knowledge_base'`
  - `manager_core_file: Path(__file__).name`

判断依据：

- module identifier 对诊断语义更稳定，不依赖 workspace 绝对路径
- 不再携带当前机器/工作区耦合信息
- 仍保留足够的 observability / grep / audit 可读性

风险判断：

- 低风险
- 但若外部日志系统曾按旧字段名 `router_file` / `knowledge_base_file` 做精确检索，需后续确认是否需要兼容期字段

## 5. `knowledge_base.py` cross-project dependency 判断

结论：

- `INDEX_DIR` 属于 `service_internal_locator`
- `KB_ROOT = /home/leon/OpenClawWorkspaces/QQManagerAgent/knowledge_base` 属于 `cross_project_dependency`

本轮处理：

- 已将 `INDEX_DIR` 改为基于：
  - `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
  推导

保留内容：

- `KB_ROOT`
- `MANIFEST_PATH`
- `ALIASES_PATH`

原因：

- 当前知识库内容明确位于 QQManagerAgent 外部知识库目录
- 这是实际运行数据依赖，不是单纯 service 内 locator
- 本轮不应误改到 QQAgent 内部目录

后续建议：

- 应配置化为显式 external knowledge root，而不是长期保留硬编码 literal
- 但本轮不重构知识库策略或工具调用逻辑

## 6. `weekly_legion_report.py` 判断

结论：

- 同时混合：
  - service-internal locator
  - cross-project dependency
- service 内路径包括：
  - `LOG_PATH`
  - `STATE_BASE`
  - `QQAGENT_CONFIG_PATH`
  - `state/inbound_images`
- cross-project 路径包括：
  - `KB_BASE = /home/leon/OpenClawWorkspaces/QQManagerAgent/memory/knowledge_base`

本轮处理：

- 已将 service-internal locator 改为 `SERVICE_ROOT` 推导
- 保留 `KB_BASE`

原因：

- `KB_BASE` 代表外部知识数据依赖，不是 service 内路径
- 本轮不改变图片/OCR/报告生成流程

## 7. `team_match.py` 判断

结论：

- 命中均为 service-internal locator
- 未发现 QQManagerAgent cross-project 路径
- 未发现明显 debug/test only 路径

本轮处理：

- 已将：
  - `LOG_PATH`
  - `CONFIG_PATH`
  - `STATE_DIR`
- 改为 `SERVICE_ROOT` 推导

风险判断：

- 低风险
- 不影响 team matching 业务逻辑、数据结构或 feature gate

## 8. `group_card_audit.py` 判断

结论：

- 混合：
  - service-internal locator
  - project-level runtime config path
  - config_service 提供的 external/cross-project binding boundary
- `STATE_DIR` 属于 service-internal locator
- `NAPCAT_CFG_PATH` 属于 project-level runtime locator
- `WOTB_BINDINGS_PATH = get_wotb_bindings_path()` 属于配置边界，不应在本轮误判为本地 service 路径

本轮处理：

- 已将 `STATE_DIR` 改为 `SERVICE_ROOT` 推导
- 保留 `NAPCAT_CFG_PATH`
- 保留 `WOTB_BINDINGS_PATH`

原因：

- `WOTB_BINDINGS_PATH` 的来源边界在 `config_service`，本轮不重写其策略
- 不改群名片整改规则、输出格式、WOTB 判定逻辑

## 9. `wotb_stats.py` 判断

结论：

- 强耦合 QQManagerAgent external state
- `STATE_DIR = /home/leon/OpenClawWorkspaces/QQManagerAgent/memory/wotb` 属于当前 canonical cross-project data source
- 同时存在 service-internal path：
  - `LEGACY_STATE_DIR`
  - `LOG_PATH`
  - `QQ_CFG_PATH`

本轮处理：

- 已将 service-internal locator 改为 `SERVICE_ROOT` 推导
- 保留 `STATE_DIR`

原因：

- 当前 WOTB 共享状态显式依赖 QQManagerAgent memory/wotb
- 不应在本轮把数据源从 cross-project 改写为 QQAgent 本地目录
- 更合适的后续方向是配置化，而不是直接迁移数据路径

## 10. 本轮修改了哪些路径

- `qq_agent_service/app/manager_core.py`
  - `load_config()` service-internal config path 改为 `SERVICE_ROOT`
  - `kb_pipeline_marker` 中 QQAgent 绝对路径 marker 改为 module identifier / basename hint
- `qq_agent_service/app/knowledge_base.py`
  - `INDEX_DIR` 改为 `SERVICE_ROOT / 'state/kb_index'`
- `qq_agent_service/skills/weekly_legion_report.py`
  - `LOG_PATH`
  - `STATE_BASE`
  - `QQAGENT_CONFIG_PATH`
  - `inbound_images`
  改为 `SERVICE_ROOT` 推导
- `qq_agent_service/skills/team_match.py`
  - `LOG_PATH`
  - `CONFIG_PATH`
  - `STATE_DIR`
  改为 `SERVICE_ROOT` 推导
- `qq_agent_service/skills/group_card_audit.py`
  - `STATE_DIR` 改为 `SERVICE_ROOT` 推导
- `qq_agent_service/skills/wotb_stats.py`
  - `LEGACY_STATE_DIR`
  - `LOG_PATH`
  - `QQ_CFG_PATH`
  改为 `SERVICE_ROOT` 推导

## 11. 哪些路径保留及原因

- `qq_agent_service/app/manager_core.py`
  - `QQManagerAgent/memory`
  - `QQManagerAgent/knowledge_base`
  - 原因：active cross-project dependency
- `qq_agent_service/app/knowledge_base.py`
  - `QQManagerAgent/knowledge_base`
  - 原因：external KB corpus dependency
- `qq_agent_service/skills/weekly_legion_report.py`
  - `QQManagerAgent/memory/knowledge_base`
  - 原因：external subgroup/knowledge data dependency
- `qq_agent_service/skills/group_card_audit.py`
  - `WOTB_BINDINGS_PATH = get_wotb_bindings_path()`
  - 原因：config boundary, not a simple hardcoded local path rewrite target
- `qq_agent_service/skills/wotb_stats.py`
  - `QQManagerAgent/memory/wotb`
  - 原因：canonical shared WOTB external state source

## 12. 哪些路径应后续配置化

建议后续配置化边界：

- `qq_agent_service/app/manager_core.py`
  - `MEMORY_DIR`
  - `KNOWLEDGE_BASE_DIR`
- `qq_agent_service/app/knowledge_base.py`
  - `KB_ROOT`
- `qq_agent_service/skills/weekly_legion_report.py`
  - `KB_BASE`
- `qq_agent_service/skills/wotb_stats.py`
  - `STATE_DIR`
- `qq_agent_service/skills/group_card_audit.py`
  - `get_wotb_bindings_path()` 的 runtime source contract 文档化

建议方向：

- 通过 runtime config 或 config_service 显式声明 external dependency root
- 不要在多个模块中散落不同的 QQManagerAgent 绝对路径 literal

## 13. 是否仍有 `message_bridge` 路径

否。

本轮 scoped grep 范围内未发现 `message_bridge` 路径。

## 14. 是否仍有当前 QQAgent workspace 绝对路径

有，但范围已缩小。

本轮后仍可能存在当前 QQAgent workspace 绝对路径于：

- `weekly_legion_report.py` 之外的其他 scoped 以外模块
- 本轮未覆盖文件

在本轮 6 个目标文件中，`/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service` 命中应主要被清理为仅剩无关范围外或已转为 file-relative。

## 15. 是否仍有 QQManagerAgent cross-project 绝对路径

有。

保留于：

- `manager_core.py`
- `knowledge_base.py`
- `weekly_legion_report.py`
- `wotb_stats.py`

这些命中已分类为 cross-project dependency，而不是 service-internal locator。

## 16. 本轮修改文件

- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/knowledge_base.py`
- `qq_agent_service/skills/weekly_legion_report.py`
- `qq_agent_service/skills/team_match.py`
- `qq_agent_service/skills/group_card_audit.py`
- `qq_agent_service/skills/wotb_stats.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_12_CROSS_PROJECT_PATH_DEPENDENCY_REPORT_20260507.md`

## 17. 本轮未修改内容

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
- 未清理 archive 历史快照

## 18. 是否做静态检查

是。

本轮对修改过的 Python 文件执行 `py_compile` 最小静态检查。

## 19. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.
This was a scoped static/path dependency review, not a runtime integration validation.

## 20. 当前风险

1. `manager_core.py` 的 marker 字段名发生了诊断层变化，若外部日志系统依赖旧 key 名，后续需确认检索兼容性。
2. `knowledge_base.py`、`weekly_legion_report.py`、`wotb_stats.py` 仍显式依赖 QQManagerAgent 绝对路径，迁移 workspace 时仍可能带来配置/部署耦合风险。
3. `group_card_audit.py` 的 WOTB bindings boundary 通过 `config_service` 提供，若其 fallback 策略变化，仍需连带审视。
4. 本轮未做 live runtime 验证，因此不能宣称 cross-project dependency 在当前部署下完全可用。

## 21. 下一步建议

1. 为 QQManagerAgent external roots 增加统一配置边界，优先收口：
   - knowledge root
   - memory root
   - wotb state root
2. 检查 `config_service.py` / `get_wotb_bindings_path()` 是否应继续统一承载 cross-project dependency source-of-truth。
3. 如果允许，做一次只读 runtime validation：
   - `/health`
   - 关键日志
   - knowledge / weekly_report / wotb cross-project path exist check
