# Backend Decisions

> Historical note: this file records earlier backend decision context and is **not** the source of current runtime truth.
>
> For current runtime truth, use:
> - `qq_agent_service/config/config.yaml`
> - current code, especially `qq_agent_service/app/openclaw_persistent_backend.py`
> - `docs/architecture.md`
> - `docs/runtime_call_path.md`
>
> As of 2026-05-07, the current production runtime is persistent node worker server, not CLI.

## Historical backend status at time of writing

- production backend was recorded as `cli`
- experimental backend was recorded as `gateway_single`
- disabled was recorded as `long_ws`

## Historical gateway_single status

- recorded failure point: `gateway_rpc / GatewayError`
- recorded fallback path: `gateway -> CLI`

## Historical decision

Protocol-layer optimization was paused at that time.
This should now be treated as background context only, not current production guidance.

## If you need current backend status

Read current runtime truth from:

- `qq_agent_service/config/config.yaml`
- `docs/config_sources.md`
- `docs/architecture.md`
- `docs/runtime_call_path.md`
