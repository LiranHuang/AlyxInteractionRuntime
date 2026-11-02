# P4.0 Message Latency Baseline Report (2026-05-07)

## 1. 本轮目标

对当前生产消息链路做 baseline / profiling 准备，先建立延迟分段模型、检查现有 request_id 与 latency 日志覆盖、判断是否需要最小 instrumentation。

This step is baseline/profiling preparation, not optimization validation.
No runtime performance improvement is claimed in this step.
No load test was performed.

## 2. 读取文件

已读取：

- `qq_agent_service/app/server.py`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/openclaw_persistent_backend.py`
- `qq_agent_service/app/outbound_service.py`
- `qq_agent_service/app/async_reply.py`
- `qq_agent_service/app/manager_client.py`
- `qq_agent_service/app/manager_core.py`
- `qq_agent_service/app/model_backend.py`
- `qq_agent_service/app/audit_logger.py`
- `qq_agent_service/config/config.yaml`
- `docs/runtime_call_path.md`
- `docs/persistent_worker_observability.md`
- `AI/P3_5_WOTB_LIVE_VALIDATION_REPORT_20260507.md`

并做了 repo 内 grep：

- `request_id|elapsed|latency|duration|perf_counter|time.time|persistent_backend_elapsed_ms|worker_server_attempted|worker_server_success|worker_server_failed`

## 3. 当前消息链路模型

当前生产主链保持为：

NapCat -> Bridge -> QQAgent -> router -> persistent backend -> worker server -> OpenClaw / QQManagerAgent -> QQAgent -> Bridge -> NapCat

本轮新增了专门的延迟分段模型文档：

- `docs/message_latency_model_20260507.md`

核心分段：

1. NapCat receive -> Bridge receive
2. Bridge receive -> QQAgent inbound
3. QQAgent inbound -> router start
4. router start -> route decision done
5. route decision done -> persistent backend start
6. persistent backend start -> worker server request
7. worker server request -> QQMA response
8. persistent parse done
9. QQAgent outbound start -> Bridge outbound
10. Bridge outbound -> NapCat send done

## 4. 已有 latency / request_id 日志

### 已有 request/timing 相关实现

在 `openclaw_persistent_backend.py` 已存在：

- `request_id = qqagent-<timestamp_ms>`
- `persistent_request_context`
- `persistent_worker_mode`
- `worker_server_attempted`
- `worker_server_success`
- `worker_server_failed`
- `persistent_transient_connection_error`
- `persistent_retry_started`
- `persistent_retry_success`
- `persistent_retry_failed`
- `persistent_success`
- `persistent_backend_elapsed_ms`
- `perf_marker stage=persistent_start`
- `perf_marker stage=openclaw_first_reply`

在 `async_reply.py` 已存在：

- `async_reply_started`
- `async_reply_completed`
- `async_reply_failed`
- `defer_wait_timeout`
- `async_reply_sent`
- worker total `elapsed_ms`

在 `outbound_service.py` 已存在：

- `outbound_send_attempt`
- `outbound_segments_send_attempt`
- `outbound_send_result`
- `outbound_segments_send_result`
- `outbound_send_failed`
- `outbound_duplicate_suppressed`

在 `router.py` 已存在很多 route-specific audit event，但没有统一 router latency 事件。

## 5. request_id 贯通状态

### 结论

**部分贯通，不是全链路贯通。**

### 已贯通范围

`request_id` 当前从 persistent backend 开始生成并带入：

- persistent backend request context
- worker server attempt / success / fail
- retry / transient error
- persistent success / elapsed

这说明：

- `router -> persistent backend -> worker server -> persistent result` 这一段已有较好的 request-level 串联基础

### 未贯通范围

`request_id` 当前**没有在以下边界稳定出现**：

- `server.py` 原始 inbound receive
- router early-stage decision path
- outbound_service outbound send attempt/result
- Bridge / NapCat side

因此当前无法仅靠一个统一 `request_id` 串起：

NapCat / Bridge ingress -> QQAgent router full decision -> persistent backend -> outbound -> NapCat final send

## 6. 是否新增 instrumentation

**本轮没有加代码 instrumentation。**

原因：

1. 本轮目标明确是 baseline / profiling preparation
2. 当前 repo 已有一批 persistent observability，足够先完成分段模型和缺口判断
3. 要把 `request_id` 从 server/router 早期一路稳定带到 outbound，需要跨 `server.py` / `router.py` / `model_backend.py` / `openclaw_persistent_backend.py` / `outbound_service.py` 统一字段传播，虽然不算大改，但已经超出“最小无风险文档轮”的最佳边界
4. 先把采集模型与缺口写清楚，下一轮可以更有针对性地补最小代码点

## 7. 如果新增，建议 stage

建议的最小 stage event：

- `latency_inbound_received`
- `latency_router_start`
- `latency_route_decision_done`
- `latency_persistent_start`
- `latency_persistent_done`
- `latency_outbound_start`
- `latency_outbound_done`

建议字段：

- `request_id`
- `message_id`
- `group_id`
- `user_id`
- `conversation_id`
- `route_type`
- `stage`
- `elapsed_ms`
- `backend_mode`
- `worker_mode`
- `error_category`
- `ok`

要求保持：

- 不记录消息全文
- 不记录 user_profile 全量
- 不改 router 判断
- 不改 persistent 协议
- 不增加 healthcheck
- 不阻塞主流程
- 日志失败不能影响主流程

## 8. baseline collection plan

手动采集，每类 5 条，不做压测。

### 场景

1. 私聊普通短问题
2. 群聊普通短问题
3. 群聊 @bot 普通问题
4. `查战绩 MEME____ ASIA`
5. `绑定账号 MEME___` 候选流
6. persistent LLM 普通回复

### 采集指标

能拿多少拿多少，优先统一口径：

- `total_qqagent_ms`
- `router_ms`
- `persistent_backend_ms`
- `worker_server_ms`
- `outbound_ms`
- `async_queue_delay_ms`（如果可观测）

### 当前静态判定的可采性

- `persistent_backend_ms`: **已有**，来自 `persistent_backend_elapsed_ms`
- `worker_server_ms`: **可能部分已有**，取决于 worker profile / rpc_timings 是否稳定返回
- `async_queue_delay_ms`: **当前不足**，只有 async total elapsed 和 timeout/deferred 事件，没有独立 queue delay
- `router_ms`: **当前缺失统一指标**
- `outbound_ms`: **当前缺失统一指标**
- `total_qqagent_ms`: **当前缺失统一指标**

所以按当前代码，baseline 可先采：

- persistent backend total
- async total (for async paths)
- request path success/failure timing hints

若要完整拿到目标指标，下一轮需要补最小 instrumentation。

## 9. 初步瓶颈假设

### 1) Bridge -> QQAgent 转发慢

观测点：

- Bridge inbound receive timestamp
- Bridge forward start/end
- QQAgent inbound receive timestamp

### 2) router 同步 I/O

观测点：

- router start -> route decision done
- quoted message fetch branches
- profile load / summarize branches

### 3) config/state 频繁读写

观测点：

- `openclaw_sessions.json` 读写
- outbound dedupe JSON 读写
- conversation/profile state 文件读写

### 4) user_profile 写入阻塞

观测点：

- affinity/update path elapsed
- profile-heavy message vs plain chat latency差异

### 5) WOTB 查询 / hydrate 慢

观测点：

- `查战绩` 与普通 persistent 回复对比
- 现有 WOTB latency summary 日志

### 6) persistent worker queue 慢

观测点：

- worker attempt -> worker success
- worker profile `rpc_timings`
- worker-side queue or request start/end if available

### 7) QQManagerAgent 生成慢

观测点：

- `profile.agent_elapsed_ms`
- tool observation and source count
- scenario with/without tool work

### 8) session mapping 文件 I/O

观测点：

- per-conversation session create/reuse paths
- repeated session map writes under load-like manual bursts

### 9) outbound / NapCat send 慢

观测点：

- outbound attempt/result timestamps
- Bridge outbound logs
- NapCat send completion timestamps

### 10) async_reply queue delay

观测点：

- `should_async` decision time
- `async_reply_started`
- `async_reply_completed`
- `async_reply_sent`

当前缺口：没有独立 queue delay 字段。

## 10. 是否做 runtime 测试

**没有做新的 runtime latency 测试。**

本轮只做：

- 静态代码/配置/文档读取
- grep 检查
- baseline 设计

可以引用的 runtime truth 仅限于已有 P3.5 和 persistent observability 文档中的既有运行路径事实，不构成新的性能验证。

## 11. 是否做压测

**No load test was performed.**

本轮没有压测，也不声称任何吞吐/性能提升。

## 12. 当前风险

1. 当前 `request_id` 不是端到端贯通，问题定位仍要靠多事件拼接
2. `router_ms / outbound_ms / total_qqagent_ms` 当前没有统一指标
3. async 路径没有单独 queue delay
4. Bridge/NapCat 两侧日志未纳入本轮读取，因此前后两段仍是黑箱
5. `persistent_backend_elapsed_ms` 能说明总 persistent cost，但不能总是拆出 worker queue vs QQMA generation vs parse cost

## 13. 下一步建议

1. 做一轮**最小 instrumentation**，优先只补：
   - `server.py` inbound receive
   - `router.py` router start / route decision done
   - `outbound_service.py` outbound start / done
   - 统一将现成 `request_id` 前移或在 router 预生成并透传
2. 保持只打安全字段，不打消息全文
3. 补完后再做 6 个手动场景 * 5 条 baseline 样本采集
4. 再根据数据决定是否优化 router sync I/O、worker queue、QQMA generation 或 outbound path

## Bottom line

- No load test was performed.
- No runtime performance improvement is claimed in this step.
- This step is baseline/profiling preparation, not optimization validation.
