# AlyxInteractionRuntime project instructions

## Canonical artifact lifecycle ledger

- Writable authority: `D:\OpenClawWorkspaces\AlyxInteractionRuntime\state\artifact_lifecycle.sqlite3`.
- Only writer/reader interface: `python scripts/artifact_ledger.py` from the repository root on Windows.
- Host/filesystem domain: Windows NTFS. WSL callers must invoke the Windows CLI rather than opening the database through `/mnt/d`.
- Schema version: `1`.
- Governed roots:
  - `D:\OpenClawWorkspaces\AlyxInteractionRuntime`
  - `D:\OpenClawWorkspaces\QQManagerAgent\memory`
  - `D:\OpenClawWorkspaces\QQManagerAgent\AGENTS.md`
  - `D:\OpenClawWorkspaces\QQManagerAgent\SOUL.md`
- JSON or text exports are read-only views; no other writable ledger is permitted.

## Development and runtime changes

- `agent-engineering-mindset` owns every Git-backed code, configuration, test, documentation, merge, deployment, restart, or runtime-promotion task; concrete repairs also use `clean-direct-fix`.
- The development runtime owner is the per-account Docker Compose project defined by `compose.yaml`. Use `scripts/restart.sh <instance-env-file>` and `scripts/status.sh <instance-env-file>` from a clean adopted main checkout. Each AIR instance owns one `air` container and exactly two listeners: SnowLuma ingress on container port `18910` and authenticated AIR MCP on `18911`; no standalone Worker or auxiliary account daemon belongs to the instance.
