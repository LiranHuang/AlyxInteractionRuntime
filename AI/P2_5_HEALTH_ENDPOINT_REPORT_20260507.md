# P2.5 Health Endpoint Report

日期：2026-05-07

## 1. 本轮目标

增强 QQAgent `/health` endpoint，使其在不触发业务主链的前提下，暴露 persistent backend 与 worker server 的最小健康摘要。

## 2. 本轮读取文件

- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/server.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `docs/persistent_worker_observability.md`
- `docs/persistent_worker_observability_plan_20260507.md`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `README.md`

## 3. 当前 `/health` 原始状态

修改前：

- 定义位置：`qq_agent_service/app/server.py`
- 返回内容：`{"status": "ok"}`

也就是说，原始 `/health` 只能说明 QQAgent Web 服务本身可响应，无法说明 persistent backend / worker server 的可用性。

## 4. 本轮修改内容

### 4.1 `qq_agent_service/app/server.py`

新增：

- 从 `openclaw_persistent_backend.py` 复用：
  - `load_config`
  - `_probe_worker_health`
- 新增 `_health_backend_summary()` helper
- 增强 `GET /health` 返回结构
- worker probe 异常捕获，避免 `/health` 抛 500

### 4.2 `docs/persistent_worker_observability.md`

新增 `## QQAgent Health Endpoint` 章节，补充：

- `/health` 用途
- `/health` 不触发 LLM 生成
- `/health` 不污染 conversation/session
- 字段说明
- 成功/失败示例
- `ok` 与 `backend.degraded` 的区别

## 5. 新 `/health` 输出字段摘要

顶层：

- `ok`
- `status`
- `service`

`backend`：

- `mode`
- `persistent_enabled`
- `implementation`
- `worker_mode`
- `worker_url`
- `per_conversation_session`
- `fallback_to_cli`
- `fallback_to_default_session`
- `fallback_to_subprocess_worker`
- `degraded`

`worker`：

- `reachable`
- `status`
- `gateway_client_ready`
- `last_error`

## 6. worker probe 调用方式

调用方式：

- 复用 `qq_agent_service/app/openclaw_persistent_backend.py` 中的 `_probe_worker_health(worker_url, timeout_seconds=3)`
- 本质是对 worker server 的 `GET /health` 做一个短超时 HTTP probe

确认结论：

- 不触发真实 LLM generate
- 不创建 conversation_id
- 不创建 session_key mapping
- 不污染 session
- 不依赖 CLI fallback

## 7. 是否存在循环 import 风险

本轮实现方式：

- `server.py` -> import `openclaw_persistent_backend.py`

当前未发现循环 import：

- `openclaw_persistent_backend.py` 不 import `server.py`
- `server.py` 只复用 config loader 与 health probe helper

风险等级：低。

## 8. 是否做静态检查

是。

执行：

```bash
python3 -m py_compile qq_agent_service/app/server.py qq_agent_service/app/openclaw_persistent_backend.py
```

## 9. 是否做运行调用验证

本轮做了本地 health endpoint 调用验证前检查，但未确认服务当前一定在运行。

必须明确：

No runtime health endpoint call was performed.

## 10. 是否改动业务逻辑

没有改动业务逻辑。

必须明确：

- This P2.5 step does not change router business routing.
- This P2.5 step does not change persistent generate protocol.
- This P2.5 step does not restore CLI fallback.
- This P2.5 step does not change WOTB authorization logic.
- This P2.5 step does not change user_profile / affinity scoring.

## 11. 当前风险

### 11.1 BASE 路径仍显示旧 workspace 路径

`server.py` 当前 `BASE` 仍指向：

- `/home/leon/OpenClawWorkspaces/message_bridge/qq_agent_service`

而 backend 文件使用：

- `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service`

这说明项目中仍有路径历史残留风险。
本轮未扩大修复，只按当前代码最小补丁处理。

### 11.2 fallback_to_subprocess_worker 默认值策略

runtime config 真实值为：

- `fallback_to_subprocess_worker = false`

但 backend 代码默认读取仍有 `True` 默认值路径。
当前配置下不会误触发，但默认值策略仍值得后续单独收口。

### 11.3 health 结果是“摘要”，不是端到端业务成功保证

`/health` 当前只说明：

- QQAgent 是否活着
- worker 是否可达
- gateway client 是否 ready

它不保证：

- 某条真实消息一定成功生成
- 某个特定 session 一定可见
- 某个 tool path 一定成功

## 12. 下一步建议

1. 若需要更强运维可见性，可在 `/health` 基础上补一个只读 debug endpoint，输出更细但仍不含敏感内容。
2. 继续统一 worker server / gateway 的 request_id 透传日志。
3. 后续单独评估 `server.py` 与其他模块中的历史 BASE 路径残留问题。
