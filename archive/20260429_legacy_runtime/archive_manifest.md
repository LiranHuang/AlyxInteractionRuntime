# Legacy Runtime Archive Manifest

This archive preserves moved mock/test/legacy runtime files while keeping the current production path intact.

## Production runtime kept active

- `openclaw-message-bridge.service`
- `qqagent.service`
- Runtime path: `NapCat -> Bridge(18910) -> QQAgent(18913) -> inprocess manager_core -> OpenClaw CLI -> Bridge outbound -> NapCat`

## Rollback notes

### Restore `qq_manager_service/`
1. Move `archive/<date>_legacy_runtime/qq_manager_service/` back to repository root as `qq_manager_service/`.
2. Confirm `qq_manager_service/app/server.py` and `qq_manager_service/config/config.yaml` exist again.

### Re-enable and start `qqmanager.service`
1. `systemctl --user enable qqmanager.service`
2. `systemctl --user start qqmanager.service`
3. Confirm port `18914` is listening.

### Switch manager mode back to HTTP
1. Edit `qq_agent_service/config/config.yaml`
2. Set `manager.mode: "http"`
3. Restart `qqagent.service`

### Restore old scripts
Move archived files under `scripts/` and top-level startup scripts back to their original paths.

## Archived items and reasons
- `mock_openclaw.py` -> archived because old mock inbound server, not used by production runtime.
- `mock_napcat.py` -> archived because old NapCat mock, not used by production runtime.
- `start_mock_napcat.sh` -> archived because starts mock-only runtime.
- `test_commands.md` -> archived because manual test notes for earlier staging/test flow.
- `docs/phase_a_stable_test_runtime.md` -> archived because phase-specific legacy runtime doc.
- `deploy/systemd/openclaw-mock-inbound.service` -> archived because mock inbound service unit, not production.
- `scripts/bridge_status.sh` -> archived because superseded by scripts/status.sh.
- `scripts/bridge_restart.sh` -> archived because superseded by scripts/restart.sh.
- `scripts/bridge_logs.sh` -> archived because superseded by scripts/logs.sh.
- `scripts/install_user_services.sh` -> archived because legacy install helper, not needed for steady-state runtime ops.
- `start_bridge.sh` -> archived because old manual startup entrypoint, superseded by systemd + scripts/restart.sh.
- `qq_manager_service` -> archived because legacy standalone HTTP manager kept in archive after inprocess path verified; rollback documented in manifest.
- `config/bridge.yaml.bak.1777398539` -> archived because legacy backup/runtime artifact archived during runtime cleanup.

## Preserved local systemd unit not moved
- `/home/leon/.config/systemd/user/qqmanager.service` kept in place for manual rollback; service disabled and stopped, file not deleted.

## qqmanager.service archive update
- `qq_manager_service/deploy/systemd/qqmanager.service` archived as legacy rollback service definition inside repo; local user unit `~/.config/systemd/user/qqmanager.service` intentionally kept in place for manual emergency rollback.
