# Message Latency Model (2026-05-07)

## Scope

This document defines the baseline latency segmentation for the current production message path:

NapCat -> Bridge -> QQAgent -> persistent backend -> worker server -> OpenClaw / QQManagerAgent -> QQAgent -> Bridge -> NapCat

This is a profiling-preparation document, not an optimization claim.

## Segment model

### 1. NapCat receive -> Bridge receive

- QQAgent observable: no
- Existing QQAgent log fields: none
- Missing log fields: NapCat receive timestamp, Bridge inbound receive timestamp, cross-hop request/correlation id
- Possible bottlenecks:
  - NapCat webhook dispatch delay
  - Bridge inbound queue/backpressure
  - Bridge ingress parsing or normalization cost

### 2. Bridge receive -> QQAgent inbound

- QQAgent observable: partial only
- Existing QQAgent log fields:
  - `message_id`
  - inbound body fields once received in `server.py`
- Missing log fields:
  - Bridge forward start timestamp
  - Bridge forward end timestamp
  - Bridge request id propagated into QQAgent
- Possible bottlenecks:
  - Bridge -> QQAgent HTTP forwarding delay
  - Bridge-side retries / sync I/O
  - envelope transformation overhead

### 3. QQAgent inbound -> router start

- QQAgent observable: yes
- Existing QQAgent log fields:
  - currently implicit only, via `server.py` calling `handle_message(...)`
  - `_ingress_started_at` is injected later in router payload, not at raw inbound boundary
- Missing log fields:
  - explicit inbound receive timestamp
  - explicit router-start event with `request_id`
- Possible bottlenecks:
  - request JSON parsing
  - server-layer preprocessing before `handle_message(...)`
  - any future middleware cost

### 4. router start -> route decision done

- QQAgent observable: yes
- Existing QQAgent log fields:
  - many route-specific audit events
  - no unified router-stage elapsed metric
- Missing log fields:
  - unified route decision done event
  - normalized `route_type`
  - router elapsed metric bound to the final request path
- Possible bottlenecks:
  - quoted message fetch
  - ACL / quota / profile load / feature gate sync I/O
  - WOTB route parsing / candidate preparation
  - user profile read / summary generation

### 5. route decision done -> persistent backend start

- QQAgent observable: yes
- Existing QQAgent log fields:
  - `persistent_direct_dispatch`
  - `persistent_attempted`
  - `perf_marker stage=persistent_start`
- Missing log fields:
  - a single stable route-decision-complete timestamp
  - explicit handoff elapsed from router start to persistent start
- Possible bottlenecks:
  - payload assembly
  - attachment preparation
  - quoted context packaging

### 6. persistent backend start -> worker server request

- QQAgent observable: yes
- Existing QQAgent log fields:
  - `persistent_request_context`
  - `persistent_worker_mode`
  - `worker_server_attempted`
- Missing log fields:
  - elapsed between persistent entry and actual HTTP request dispatch
  - request body size / attachment count summary (safe, non-content)
- Possible bottlenecks:
  - session key mapping file I/O
  - worker request construction
  - local JSON serialization

### 7. worker server request -> QQMA response

- QQAgent observable: partial
- Existing QQAgent log fields:
  - `worker_server_attempted`
  - `worker_server_success`
  - `worker_server_failed`
  - `persistent_backend_elapsed_ms`
  - optional `profile.rpc_timings`
  - optional `profile.persistent_elapsed_ms`
  - optional `profile.agent_elapsed_ms`
- Missing log fields:
  - guaranteed worker-server-only elapsed metric in QQAgent logs
  - guaranteed QQMA/agent generation elapsed metric for every request
  - queue wait inside worker/gateway/QQMA
- Possible bottlenecks:
  - worker server queueing
  - gateway RPC latency
  - session load / session wait
  - QQManagerAgent tool work
  - QQManagerAgent generation latency

### 8. persistent parse done

- QQAgent observable: partial yes
- Existing QQAgent log fields:
  - `reply_json_shell_unwrapped`
  - `reply_json_shell_blocked`
  - `persistent_success`
  - `persistent_profile_received`
- Missing log fields:
  - explicit parse-done stage timestamp
  - parse elapsed metric separated from upstream backend time
- Possible bottlenecks:
  - nested reply extraction / normalization
  - tool observation extraction
  - echo-detection retry/failure handling

### 9. QQAgent outbound start -> Bridge outbound

- QQAgent observable: partial yes
- Existing QQAgent log fields:
  - `outbound_send_attempt`
  - `outbound_segments_send_attempt`
  - `outbound_send_result`
  - `outbound_segments_send_result`
  - `outbound_send_failed`
- Missing log fields:
  - unified outbound-start event with request correlation
  - elapsed from reply-ready to outbound HTTP completion
  - direct correlation to inbound `request_id`
- Possible bottlenecks:
  - outbound dedupe file I/O
  - napcat client HTTP call latency
  - segment assembly / image normalization

### 10. Bridge outbound -> NapCat send done

- QQAgent observable: no
- Existing QQAgent log fields: only indirect success/failure of its own outbound client call
- Missing log fields:
  - Bridge outbound receive timestamp
  - Bridge -> NapCat send start/end
  - NapCat provider ack timestamp
- Possible bottlenecks:
  - Bridge outbound queue delay
  - NapCat send API latency
  - platform-side throttling or retries

## Current observability summary

### Strongly observable in QQAgent

- router internal work after `handle_message(...)` begins
- persistent backend entry
- worker request attempt / success / failure
- total persistent backend elapsed
- outbound send attempt / result

### Weakly or partially observable in QQAgent

- raw inbound receive boundary in `server.py`
- router total decision elapsed
- pure worker-server elapsed
- async queue delay vs actual generation time
- outbound elapsed as a distinct stage metric

### Not observable from QQAgent alone

- NapCat -> Bridge ingress latency
- Bridge -> QQAgent transfer latency origin-side timestamp
- Bridge -> NapCat final send latency

## Existing request / timing correlation status

### request_id

Current request id is generated inside `openclaw_persistent_backend._build_worker_request(...)` as `qqagent-<timestamp_ms>` and is visible from persistent backend onward.

Implication:

- request correlation is reasonably good from persistent dispatch -> worker server -> persistent parse/result
- request correlation is not yet guaranteed from server inbound -> router early stages -> outbound

### elapsed metrics

Current metrics already available:

- `persistent_backend_elapsed_ms`
- `profile.persistent_elapsed_ms` when returned by worker path
- `profile.agent_elapsed_ms` when returned by worker path
- async reply `elapsed_ms`
- some skill-specific latency events (outside the generic message path)

Current gaps:

- no unified `router_ms`
- no guaranteed `worker_server_ms`
- no unified `outbound_ms`
- no unified `total_qqagent_ms`
- no measured async queue delay metric

## Initial low-risk instrumentation plan

If instrumentation is added, keep it minimal and non-blocking.

Suggested stage events:

- `latency_inbound_received`
- `latency_router_start`
- `latency_route_decision_done`
- `latency_persistent_start`
- `latency_persistent_done`
- `latency_outbound_start`
- `latency_outbound_done`

Suggested safe fields:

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

Rules:

- do not log raw message text
- do not log full user profile
- do not change router logic
- do not change persistent protocol
- logging failure must not affect the main path

## Baseline collection plan

Collect 5 samples per scenario, manually, without load testing:

1. private short normal question
2. group short normal question
3. group @bot normal question
4. `查战绩 MEME____ ASIA`
5. `绑定账号 MEME___` candidate flow
6. persistent normal LLM reply

For each sample, collect when available:

- `total_qqagent_ms`
- `router_ms`
- `persistent_backend_ms`
- `worker_server_ms`
- `outbound_ms`
- `async_queue_delay_ms`

## Bottleneck hypothesis checklist

1. Bridge -> QQAgent forwarding delay
   - observe Bridge ingress/outbound logs and compare against QQAgent inbound timestamp
2. router sync I/O
   - observe router elapsed and quoted/profile loading branches
3. config/state file I/O
   - observe session map writes, dedupe writes, conversation/profile state access
4. user_profile write/read blocking
   - compare profile-heavy routes vs plain chat routes
5. WOTB query / hydrate latency
   - compare WOTB scenarios against plain persistent replies
6. persistent worker queue delay
   - inspect worker/gateway-side per-request timing if available
7. QQManagerAgent generation/tool latency
   - inspect `profile.agent_elapsed_ms`, tool observation, worker RPC timings
8. session mapping file I/O
   - inspect routes with `per_conversation_session` enabled and repeated mapping writes
9. outbound / NapCat send latency
   - compare outbound attempt/result timestamps and Bridge/NapCat logs
10. async reply queue delay
   - compare defer decision time, async start, async complete, and deferred send time
