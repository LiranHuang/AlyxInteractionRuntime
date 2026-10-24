# QQAgent project instructions

## Canonical artifact lifecycle ledger

- Writable authority: `D:\OpenClawWorkspaces\QQAgent\state\artifact_lifecycle.sqlite3`.
- Only writer/reader interface: `python scripts/artifact_ledger.py` from the repository root on Windows.
- Host/filesystem domain: Windows NTFS. WSL callers must invoke the Windows CLI rather than opening the database through `/mnt/d`.
- Schema version: `1`.
- Governed roots:
  - `D:\OpenClawWorkspaces\QQAgent`
  - `D:\OpenClawWorkspaces\QQManagerAgent\memory`
  - `D:\OpenClawWorkspaces\QQManagerAgent\AGENTS.md`
  - `D:\OpenClawWorkspaces\QQManagerAgent\SOUL.md`
- JSON or text exports are read-only views; no other writable ledger is permitted.

## Development and runtime changes

- `agent-engineering-mindset` owns every Git-backed code, configuration, test, documentation, merge, deployment, restart, or runtime-promotion task; concrete repairs also use `clean-direct-fix`.
- The development runtime owner is `scripts/restart.sh` under WSL user systemd. It restarts `qqagent-worker.service` and `qqagent.service` and verifies ports `18916` and `18910`; ports `18912` and `18926` are release deployment and do not prove development health. Run it only from a clean adopted QQAgent main checkout, and never restart the OpenClaw gateway for a QQAgent change.
