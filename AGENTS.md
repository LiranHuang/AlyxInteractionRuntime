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
- JSON or text exports are read-only views; no other writable ledger is permitted.

