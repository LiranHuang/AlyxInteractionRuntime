# P2.11 Hot-path Absolute Path Cleanup Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.11 hot-path absolute path follow-up cleanup，范围仅限：

- `qq_agent_service/app/router.py`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/group_level_quota.py`
- `qq_agent_service/app/random_reply.py`

目标是只处理明确低风险的 service-internal absolute path，并同步更新 inventory / 文档 / 报告。

## 2. 本轮读取文件

- `qq_agent_service/app/router.py`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/group_level_quota.py`
- `qq_agent_service/app/random_reply.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_10_SCOPED_ABSOLUTE_PATH_CLEANUP_REPORT_20260507.md`

## 3. scoped grep 命中摘要

### 3.1 `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service` 命中

初始命中：

- `qq_agent_service/app/router.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
- `qq_agent_service/app/manager_core.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
  - `kb_pipeline_marker` audit payload 中的 `router.py` / `knowledge_base.py` 绝对路径字面量
- `qq_agent_service/app/group_level_quota.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
- `qq_agent_service/app/random_reply.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`

### 3.2 `OpenClawWorkspaces/message_bridge` 命中

本轮 scoped grep 未发现旧 `message_bridge` 路径命中。

## 4. `group_level_quota.py` 处理结果

处理内容：

- 将 service root 从硬编码绝对路径改为：
  - `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- 保持：
  - `QQAGENT_ROOT = SERVICE_ROOT.parent`
  - `RUNTIME_CONFIG_PATH`
  - `STATE_DIR`
  - `LOG_PATH`
  的原有目标语义不变

未改内容：

- `ROOT_CONFIG_PATH = QQAGENT_ROOT / 'config/qqagent.yaml'`
- `NAPCAT_CONFIG_PATH = QQAGENT_ROOT / 'config/adapters/napcat.yaml'`
- runtime/root config 双源读取逻辑
- 配额算法、等级规则、group registry 语义

判断：

- 本文件命中属于 service-internal runtime/state/log locator，可低风险修改。
- 多配置源边界仍保留原状，本轮未改变配置优先级或写回目标。

## 5. `random_reply.py` 处理结果

处理内容：

- 将 service root 从硬编码绝对路径改为：
  - `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- 保持以下路径指向不变，只改变定位方式：
  - `STATE_DIR`
  - `LOG_PATH`
  - `CONFIG_PATH`

未改内容：

- random reply 概率/策略
- 群功能开关逻辑
- config writeback 行为
- 写回目标文件语义

判断：

- 本文件的绝对路径命中属于 service 内 state/log/runtime config 定位。
- `CONFIG_PATH.write_text(...)` 仍写回同一个 service 内 `qq_agent_service/config/config.yaml`，语义未变。

## 6. `manager_core.py` 处理结果

处理内容：

- 将 service root 从硬编码绝对路径改为：
  - `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- 仅改动明确 service-internal locator：
  - `LONG_TERM_STATE_PATH`
  - `LOG_PATH`

保留内容：

- `MEMORY_DIR = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/memory')`
- `KNOWLEDGE_BASE_DIR = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/knowledge_base')`
- `OPENCLAW_BIN = '/home/leon/.npm-global/bin/openclaw'`
- `kb_pipeline_marker` audit payload 中：
  - `router_file: '/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/app/router.py'`
  - `knowledge_base_file: '/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/app/knowledge_base.py'`

原因：

- `MEMORY_DIR` / `KNOWLEDGE_BASE_DIR` 属于 cross-project QQManagerAgent 依赖，不在本轮改动范围。
- `OPENCLAW_BIN` 不是 service root locator。
- `kb_pipeline_marker` 命中属于 audit payload / observability 字段，不是实际 runtime 定位器。本轮保留，避免改变外部审计语义。

## 7. `router.py` 处理结果

处理内容：

- 将 service root 从硬编码绝对路径改为：
  - `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- 保持以下路径目标不变：
  - `QQAGENT_ROOT`
  - `NAPCAT_CFG_PATH`
  - `INBOUND_IMAGE_DIR`
  - `load_config()` 中 `config/config.yaml` 读取路径

未改内容：

- route decision
- current_speaker / quoted_context / user_profile_context / affinity / WOTB / feature gate 行为
- audit payload 结构
- persistent dispatch / manager request 协议

判断：

- 本文件命中仅为 service root locator，用于配置文件和 inbound image state 目录定位。
- 本轮未触碰主业务判断逻辑。

## 8. 哪些路径被修改

- `qq_agent_service/app/group_level_quota.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
  - 改为 `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- `qq_agent_service/app/random_reply.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
  - 改为 `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- `qq_agent_service/app/manager_core.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
  - 改为 `SERVICE_ROOT = Path(__file__).resolve().parents[1]`
- `qq_agent_service/app/router.py`
  - `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`
  - 改为 `SERVICE_ROOT = Path(__file__).resolve().parents[1]`

## 9. 哪些路径被保留及原因

- `qq_agent_service/app/manager_core.py`
  - `QQManagerAgent/memory`
  - `QQManagerAgent/knowledge_base`
  - 原因：cross-project 强依赖，不在本轮范围
- `qq_agent_service/app/manager_core.py`
  - `kb_pipeline_marker` 中 `router_file` / `knowledge_base_file` 绝对路径
  - 原因：audit payload 字面量，不是 runtime locator，改动可能改变观测/兼容语义
- `qq_agent_service/app/manager_core.py`
  - `OPENCLAW_BIN`
  - 原因：不是 service-root absolute path cleanup 目标

## 10. 是否仍有当前 QQAgent workspace 绝对路径残留

有。

本轮结束后，四个目标文件中仍有当前 QQAgent workspace 绝对路径残留，但仅位于：

- `qq_agent_service/app/manager_core.py`
  - `kb_pipeline_marker` audit payload 的 `router_file`
  - `kb_pipeline_marker` audit payload 的 `knowledge_base_file`

这些残留不再承担 service-root locator 作用。

## 11. 是否发现旧 `message_bridge` 路径

否。

本轮 scoped grep 在四个目标文件中未发现旧 `message_bridge` 路径。

## 12. 本轮修改文件

- `qq_agent_service/app/router.py`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/group_level_quota.py`
- `qq_agent_service/app/random_reply.py`
- `docs/runtime_path_inventory_20260507.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_11_HOTPATH_ABSOLUTE_PATH_CLEANUP_REPORT_20260507.md`

## 13. 本轮未修改内容

- 未修改 router 业务判断逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未修改 ACL 策略语义
- 未修改 cross-project QQManagerAgent 依赖
- 未清理 archive 历史快照

## 14. 是否做静态检查

是。

本轮对相关 Python 文件执行 `python3 -m py_compile` 最小静态检查。

## 15. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.
This was a scoped static/path cleanup, not a runtime integration validation.

## 16. 当前风险

1. `manager_core.py` 仍保留 audit payload 形式的当前 QQAgent workspace 绝对路径字面量。
2. `manager_core.py` 中 cross-project QQManagerAgent 依赖仍是显式绝对路径，本轮未处理。
3. 本轮未做 runtime message flow / `/health` / service restart 验证，不能宣称运行链路已实证通过。
4. hot-path 文件虽只做路径层修改，但 `router.py` / `manager_core.py` 仍属于主链核心，应在后续真实运行验证中重点关注。

## 17. 下一步建议

1. 对 `manager_core.py` 做一次更细的 payload-literal review，判断 `kb_pipeline_marker` 中的绝对路径字段是否可以安全改成相对描述或结构化模块标识。
2. 进入 cross-project path dependency review，专门处理但不贸然修改：
   - `knowledge_base.py`
   - `weekly_legion_report.py`
   - `team_match.py`
   - `group_card_audit.py`
   - `wotb_stats.py`
3. 如果允许，做一次只读运行验证：
   - scoped `/health` 检查
   - 关键日志观察
   - 不改配置前提下确认 hot-path 模块在当前 workspace 下正常定位 config/state/log。
