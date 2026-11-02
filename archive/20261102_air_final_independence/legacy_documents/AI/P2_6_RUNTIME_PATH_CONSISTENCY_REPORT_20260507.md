# P2.6 Runtime Path Consistency Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.6 runtime path consistency cleanup，低风险收口以下两类一致性问题：

- `server.py` 中历史 workspace 路径残留
- `fallback_to_subprocess_worker` 缺省默认值与当前 no-legacy-fallback runtime policy 不一致

## 2. 本轮读取文件

- `qq_agent_service/app/server.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/config/config.yaml`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_5_HEALTH_ENDPOINT_REPORT_20260507.md`
- `README.md`

## 3. grep / 搜索结果摘要

### A. Runtime code risk

发现当前运行代码中的明确风险：

- `qq_agent_service/app/server.py`
  - 仍硬编码旧路径 `/home/leon/OpenClawWorkspaces/message_bridge/qq_agent_service`
- `qq_agent_service/app/openclaw_persistent_backend.py`
  - `fallback_to_subprocess_worker` 缺省默认值为 `True`
- `qq_agent_service/skills/pdf_reader.py`
  - 仍存在旧 `message_bridge` 路径残留，但本轮未纳入变更范围，已列入后续风险观察

### B. Current documentation risk

grep 命中当前文档中的现状/风险说明：

- `AI/P2_5_HEALTH_ENDPOINT_REPORT_20260507.md`
  - 明确记录了旧路径风险，这是有效现状记录，不是新的误导源
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`

本轮对后两者做了小范围补充。

### C. Historical/deprecated docs

grep 命中但本轮未改：

- `MIGRATION_FROM_MESSAGE_BRIDGE.md`
- `docs/rollback.md`
- `config/qqagent.yaml`
- `config/bridge.yaml`
- `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
- `deploy/systemd/weekly-legion-report.service`

这些内容包含历史迁移/部署路径，当前不应直接当运行真源，但保留其追溯价值。

### D. Archive snapshots

grep 命中大量 archive 快照，未修改：

- `archive/*`

这些属于历史快照，本轮不应改写。

### E. Environment-local residue

grep 还命中：

- `.venv/bin/*`

这是本地虚拟环境 shebang/activate 残留，不属于本轮文档或运行代码改动范围，未修改。

## 4. `server.py` BASE 原始问题

原始问题：

- `qq_agent_service/app/server.py` 使用硬编码旧路径：
  - `/home/leon/OpenClawWorkspaces/message_bridge/qq_agent_service`

风险：

- 与当前项目根实际位置不一致
- 容易误导后续维护
- 迁移 workspace 或复用代码时脆弱

## 5. `server.py` BASE 修正方式

已改为相对路径推导：

```python
BASE = Path(__file__).resolve().parents[1]
```

确认结果：

- `server.py` 位于 `qq_agent_service/app/server.py`
- `parents[1]` 正确指向 `qq_agent_service`

本轮也做了只读 sanity check，确认：

- `Path("qq_agent_service/app/server.py").resolve().parents[1]`
- 输出为 `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service`

受影响但按原意继续工作的路径包括：

- `config/config.yaml`
- `logs/qqagent.log`
- `state/weekly_reports`
- `sys.path` 注入的 service root

## 6. fallback_to_subprocess_worker 默认值问题

发现代码中存在：

```python
allow_server_fallback = bool(cfg.get('fallback_to_subprocess_worker', True))
```

风险：

- runtime config 明确为 `false`
- 但缺省路径仍偏向 legacy subprocess fallback
- 与当前 persistent-first / no-legacy-fallback policy 不完全一致

## 7. fallback 默认值修正说明

已改为：

```python
allow_server_fallback = bool(cfg.get('fallback_to_subprocess_worker', False))
```

明确说明：

This change does not alter the current configured runtime behavior because fallback_to_subprocess_worker is already false in runtime config.
It only changes the missing-config default to align with the current no-legacy-fallback policy.

本轮未删除 fallback 逻辑，只修正缺省默认值。

## 8. 本轮修改文件

- `qq_agent_service/app/server.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_6_RUNTIME_PATH_CONSISTENCY_REPORT_20260507.md`

## 9. 本轮未修改内容

- 未修改 router 主逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 运行配置

此外，本轮也未修改：

- `qq_agent_service/config/config.yaml`
- `config/qqagent.yaml`
- `MIGRATION_FROM_MESSAGE_BRIDGE.md`
- `archive/*`
- `qq_agent_service/deploy/systemd/*`
- `.venv/*`

## 10. 是否做静态检查

是。

执行：

```bash
python3 -m py_compile qq_agent_service/app/server.py qq_agent_service/app/openclaw_persistent_backend.py
```

并执行了路径推导 sanity check：

```bash
python3 - <<'PY'
from pathlib import Path
p = Path('qq_agent_service/app/server.py').resolve()
print(p)
print(p.parents[1])
PY
```

## 11. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed unless explicitly stated above.

## 12. 当前风险

1. `qq_agent_service/skills/pdf_reader.py` 仍存在旧 workspace 路径残留，可能属于下一轮低风险 runtime-path cleanup 候选。
2. `qq_agent_service/config/config.yaml` 的 `safe_root` 仍是历史 `message_bridge` 路径，但按照当前约束，本轮未改 runtime config；这属于配置层已知历史残留，需要后续单独评估其实际运行影响。
3. `qq_agent_service/deploy/systemd/openclaw-qqagent.service` 仍引用旧 workspace 路径，属于部署/运维材料层面的当前风险，但本轮未纳入修改范围。
4. 当前 README 仍存在一些 `message_bridge/` 运维命令描述，虽然不被视为 runtime truth source，但后续可继续收口入口文档中的路径一致性。
5. 本轮仅做静态检查，未进行 live endpoint 或端到端验证。

## 13. 下一步建议

1. 做一轮更小范围的 runtime-path follow-up，优先检查并收口：
   - `qq_agent_service/skills/pdf_reader.py`
   - `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
2. 单独评估 `qq_agent_service/config/config.yaml` 中 `safe_root` 历史路径是否仍被实际依赖，以及是否适合改为当前部署可接受的配置值。
3. 对 README 和运维文档做一次仅路径一致性的最小补丁，明确哪些 `message_bridge` 命令是历史说明，哪些是当前有效入口。
