# MIGRATION_FROM_MESSAGE_BRIDGE

> Historical migration record only.
>
> This file documents the 2026-05-01 cutover context from `message_bridge` workspace into `QQAgent` workspace.
> It is not the current runtime truth source, and should not be used alone to infer the active production backend or architecture.
>
> For current runtime truth, use:
> - `qq_agent_service/config/config.yaml`
> - `docs/architecture.md`
> - `docs/runtime_call_path.md`
> - `docs/config_sources.md`

- migration_time: 2026-05-01T00:10:36+02:00
- source_path: /home/leon/OpenClawWorkspaces/message_bridge
- target_path: /home/leon/OpenClawWorkspaces/QQAgent
- staging_port: 18915
- production_port: 18910
- rollback: stop new qqagent.service, restart old openclaw-message-bridge.service and old qqagent.service from /home/leon/OpenClawWorkspaces/message_bridge
