# P2.7 Secondary Runtime Path Cleanup Report

日期：2026-05-07

## 1. 本轮目标

完成 P2.7 secondary runtime path cleanup，继续低风险收口第二层路径残留，重点覆盖：

- runtime config 中的 `safe_root`
- `qq_agent_service/skills/pdf_reader.py`
- `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
- `README.md` 中仍可能误导当前 workspace 的运维路径描述

## 2. 本轮读取文件

- `qq_agent_service/config/config.yaml`
- `qq_agent_service/skills/pdf_reader.py`
- `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
- `README.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_6_RUNTIME_PATH_CONSISTENCY_REPORT_20260507.md`
- `qq_agent_service/app/security.py`

## 3. grep / 搜索结果摘要

### A. Runtime risk

命中并处理：

- `qq_agent_service/config/config.yaml`
  - `safe_root` 仍指向历史 `message_bridge` 路径
- `qq_agent_service/skills/pdf_reader.py`
  - `STATE_DIR` 仍硬编码历史 `message_bridge` 路径

### B. Deploy risk

命中并处理：

- `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
  - `WorkingDirectory`
  - `ExecStart`
  - `Environment=PYTHONPATH`
  - 均仍指向历史 `message_bridge` 路径

### C. Documentation risk

命中并处理：

- `README.md`
  - 运维命令段落仍以历史 `message_bridge/` workspace 作为当前路径说明
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`

### D. Historical records not modified

命中但本轮未改：

- `docs/rollback.md`
- `config/qqagent.yaml`
- `config/bridge.yaml`
- `qq_agent_service/config/config.yaml.bak.20260505-125809`

这些内容仍属于历史材料、模板、或备份，不作为本轮真源修正对象。

## 4. config.yaml safe_root 评估

检查结果：

- `safe_root` 原值为：
  - `/home/leon/OpenClawWorkspaces/message_bridge/qq_agent_service/`

进一步检查了：

- `qq_agent_service/app/security.py`

可确认：

- 当前 `ensure_safe_path()` 实际使用的是 `security.py` 中基于 `BASE_DIR` 推导的 `SAFE_ROOT`
- 也就是说，当前 `config.yaml` 中的 `safe_root` 并未直接驱动该安全检查逻辑

判断：

- 该字段当前更像 path policy / future runtime config residue
- 即使当前主安全逻辑未直接依赖它，它仍会误导后续维护、技能实现或新代码接入

## 5. safe_root 是否修改及理由

已修改。

修改后：

- `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/`

理由：

- 它不应继续指向历史 `message_bridge` workspace
- 即使当前未被 `security.py` 直接消费，也属于 runtime config 真源中的 path-like 字段
- 保持与当前项目真实 service root 一致，能降低后续技能/附件/文件访问实现时的误用风险

## 6. pdf_reader.py 路径残留及修正方式

原始问题：

- `STATE_DIR` 硬编码为历史 `message_bridge` 路径

修正方式：

```python
SERVICE_ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = SERVICE_ROOT / 'state/pdf_ingest'
```

理由：

- `pdf_reader.py` 位于 `qq_agent_service/skills/pdf_reader.py`
- `parents[1]` 正好对应 `qq_agent_service`
- 不再依赖硬编码 workspace 绝对路径
- 未改变 PDF 解析逻辑、依赖策略或 skill 行为

## 7. systemd service 路径残留及修正方式

检查结果：

- 当前文件属于项目 deploy 模板，适合作为本轮最小路径一致性补丁的一部分

已修改字段：

- `WorkingDirectory`
- `ExecStart`
- `Environment=PYTHONPATH`

修正方向：

- 从 `/home/leon/OpenClawWorkspaces/message_bridge/...`
- 改为 `/home/leon/OpenClawWorkspaces/QQAgent/...`

注意：

- 本轮只修 deploy template
- 不代表 live systemd 已 reload / restart

## 8. README 路径纠偏摘要

已做最小纠偏：

- 增加说明：当前运行路径应使用 `QQAgent/` workspace，而不是历史 `message_bridge/`
- 增加 historical note：迁移/归档材料里仍可能出现 `message_bridge` 路径
- 将运维命令块改为显式 `cd /home/leon/OpenClawWorkspaces/QQAgent`

本轮没有做 README 大重写，只修正当前态容易误导的路径表述。

## 9. 本轮修改文件

- `qq_agent_service/config/config.yaml`
- `qq_agent_service/skills/pdf_reader.py`
- `qq_agent_service/deploy/systemd/openclaw-qqagent.service`
- `README.md`
- `docs/config_sources.md`
- `docs/persistent_worker_observability.md`
- `AI/P2_7_SECONDARY_RUNTIME_PATH_CLEANUP_REPORT_20260507.md`

## 10. 本轮未修改内容

- 未修改 router 主逻辑
- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步逻辑
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置
- 未清理 archive 历史快照

此外，本轮也未修改：

- `config/qqagent.yaml`
- `docs/rollback.md`
- `archive/*`
- `.venv/*`

## 11. 是否做静态检查

是。

执行：

```bash
python3 -m py_compile qq_agent_service/skills/pdf_reader.py qq_agent_service/app/server.py qq_agent_service/app/openclaw_persistent_backend.py
```

并执行：

```bash
grep -n "message_bridge" qq_agent_service/deploy/systemd/openclaw-qqagent.service || true
```

## 12. 是否做 runtime 测试

No runtime execution test was performed.
No live /health endpoint call was performed.
No systemd reload or restart was performed.

## 13. 当前风险

1. `qq_agent_service/app/security.py` 当前并未从 `config.yaml.safe_root` 读取安全根路径，这意味着配置中的 `safe_root` 与实际强制生效的安全根仍可能在未来再次漂移。
2. README 已做最小路径纠偏，但仓库中仍有 historical/deploy/migration 文档保留 `message_bridge` 路径，需要继续靠文档边界说明避免误判。
3. `config/qqagent.yaml` 仍保留历史 `safe_root`，但它不是 runtime truth source，本轮未改。
4. `docs/rollback.md` 与 `config/bridge.yaml` 仍包含历史路径，当前属于历史/部署材料层风险。
5. 本轮未做 live systemd 校验、live `/health` 调用或端到端文件访问验证。

## 14. 下一步建议

1. 单独评估 `qq_agent_service/app/security.py` 是否应显式对齐 `config.yaml.safe_root`，或者反过来删减该配置字段以避免双重真源。
2. 做一轮更小范围的 deploy/docs cleanup，优先处理：
   - `config/qqagent.yaml`
   - `docs/rollback.md`
   - `config/bridge.yaml`
3. 做一次只读 runtime sanity pass，验证：
   - `/health` 仍正常返回
   - `pdf_reader.py` 路径推导正常
   - systemd 模板内不再含 `message_bridge` 路径
