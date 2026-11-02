# Rollback

> Historical/deployment recovery material only.
>
> Current runtime architecture and config source are documented in:
> - `docs/architecture.md`
> - `docs/config_sources.md`
> - `docs/runtime_call_path.md`
>
> Paths below may refer to historical `message_bridge` rollback context and should not be mistaken for the current QQAgent runtime workspace.

1. `systemctl --user stop qqagent.service`
2. `systemctl --user start openclaw-message-bridge.service`
3. `systemctl --user start qqagent.service` (old 18913 service unit after restoring original unit file if needed)
4. If required, run services from `/home/leon/OpenClawWorkspaces/message_bridge` (historical rollback path)

Keep `message_bridge/` untouched as rollback source when using this historical rollback flow.
