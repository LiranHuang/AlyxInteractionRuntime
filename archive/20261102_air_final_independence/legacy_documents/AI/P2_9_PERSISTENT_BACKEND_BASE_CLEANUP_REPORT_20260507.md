# P2.9 Persistent Backend BASE Cleanup Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.9 persistent backend BASE path cleanup + read-only safe path sanity，重点包括：

- 收口 `qq_agent_service/app/openclaw_persistent_backend.py` 的绝对 `BASE`
- 做只读 safe path sanity pass
- 为 `config/qqagent.yaml` 与 `docs/rollback.md` 增加最小 historical/template note

## 2. 本轮读取文件

- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/app/security.py`
- `qq_agent_service/app/server.py`
- `qq_agent_service/config/config.yaml`
- `qq_agent_service/skills/pdf_reader.py`
- `config/qqagent.yaml`
- `docs/rollback.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_8_SAFE_ROOT_SINGLE_SOURCE_REPORT_20260507.md`
- `README.md`

## 3. BASE / absolute path 搜索结果摘要

### A. 本轮直接处理的 runtime code risk

- `qq_agent_service/app/openclaw_persistent_backend.py`
  - 仍使用硬编码绝对 `BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')`

### B. 仍存在但本轮未扩改的 runtime code risk

搜索结果显示，项目内仍有多个 app/skills 模块使用当前 `QQAgent` 绝对路径硬编码，例如：

- `qq_agent_service/app/blitzkit_definitions_loader.py`
- `qq_agent_service/app/group_identity_gate.py`
- `qq_agent_service/app/async_reply.py`
- `qq_agent_service/app/state.py`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/model_backend.py`
- 多个 `qq_agent_service/skills/*`

这些属于后续 path-source consistency workstream，本轮未扩大修改。

### C. Historical/material hits

- `config/qqagent.yaml`
  - 仍有 historical `message_bridge` 路径
- `docs/rollback.md`
  - 仍引用 historical rollback path
- `config/bridge.yaml`
  - historical `message_bridge` 路径

本轮只对 `config/qqagent.yaml` 与 `docs/rollback.md` 做最小说明性补丁。

## 4. `openclaw_persistent_backend.py` 原始 BASE 问题

原始问题：

```python
BASE = Path('/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service')
```

风险：

- 仍是硬编码绝对 workspace 路径
- 若 workspace 迁移，config/log/state/session-mapping 定位会一起失效
- 与 `server.py`、`pdf_reader.py` 已完成的相对推导方向不一致

## 5. `openclaw_persistent_backend.py` 修正方式

已改为：

```python
BASE = Path(__file__).resolve().parents[1]
```

确认前提：

- 文件位于 `qq_agent_service/app/openclaw_persistent_backend.py`
- `parents[1]` 正好对应 `qq_agent_service`

本轮未改变后续派生路径的相对语义，包括：

- `config/config.yaml`
- `logs/qqagent.log`
- `node_helpers/openclaw_gateway_worker.js`
- `node_helpers/openclaw_gateway_worker_server.js`
- `state/openclaw_sessions.json`
- `state/conversations.json`

## 6. 是否保持 config/state/session mapping 定位语义

- 是，保持不变

原因：

- 仅将 `BASE` 的获取方式从绝对路径改为当前文件相对推导
- 所有下游路径仍然是 `BASE / relative_path`
- 因而 config/state/session mapping 的相对定位语义不变

## 7. safe path sanity pass 结果

本轮执行的是 read-only sanity pass，不是完整安全审计。

结果摘要：

- `SAFE_ROOT` 输出为：
  - `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/`
- service 内路径被放行：
  - `SAFE_ROOT/state`
  - `SAFE_ROOT/config/config.yaml`
- 越界路径被拒绝：
  - `/etc/passwd`
  - `SAFE_ROOT.parent / 'outside'`
- `safe_join()` 语义未改，仍通过 `ensure_safe_path()` 保证结果位于 safe root 内

## 8. `config/qqagent.yaml` historical/template note 处理

已修改。

新增顶部说明：

- 当前文件不是 QQAgent runtime source of truth
- 当前 runtime config 是 `qq_agent_service/config/config.yaml`
- 此文件仅作为 template/reference

同时将顶部 `safe_root` 从 historical `message_bridge` 路径改为当前 `QQAgent/qq_agent_service` 路径，避免继续误导后续 agent/维护者。

## 9. `docs/rollback.md` historical note 处理

已修改。

新增说明：

- 这是 historical/deployment recovery material
- 当前 runtime architecture / config source 应参考：
  - `docs/architecture.md`
  - `docs/config_sources.md`
  - `docs/runtime_call_path.md`
- 文中 `message_bridge` 路径属于 historical rollback context

未删除原 rollback 内容，只加 clarifying note。

## 10. 本轮修改文件

- `qq_agent_service/app/openclaw_persistent_backend.py`
- `config/qqagent.yaml`
- `docs/rollback.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_9_PERSISTENT_BACKEND_BASE_CLEANUP_REPORT_20260507.md`

## 11. 本轮未修改内容

- 未修改 router 主逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未修改 ACL 策略语义
- 未清理 archive 历史快照

## 12. 是否做静态检查

是。

执行：

```bash
python3 -m py_compile qq_agent_service/app/openclaw_persistent_backend.py qq_agent_service/app/security.py qq_agent_service/app/server.py qq_agent_service/skills/pdf_reader.py
```

并执行了只读 safe path sanity pass。

## 13. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.
The safe path check was a read-only sanity pass, not a full security audit.

## 14. 当前风险

1. 搜索结果显示项目内仍有不少模块保留当前 `QQAgent` 绝对路径硬编码，这说明 path-source consistency 还未全局完成。
2. `config/qqagent.yaml` 现已加说明，但仍可能被不熟悉上下文的人误当成 runtime config；文档边界仍需继续强化。
3. `docs/rollback.md` 现已标注 historical，但 rollback 指令本身未做 live 验证。
4. 本轮 safe path 检查只验证了少量代表性路径，不应视为完整安全验证或集成测试。

## 15. 下一步建议

1. 开启下一轮 scoped absolute-path cleanup，优先处理 `qq_agent_service/app/` 中仍然硬编码 `QQAgent/qq_agent_service` 的核心模块。
2. 做一次只读 config/path inventory，把 runtime code / deploy template / historical docs 三类路径来源彻底分层列清。
3. 若用户允许，后续可补一个更系统的 path-sanity script，仅做只读检查，不接触运行服务。
