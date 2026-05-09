# archive_manifest

- archived_at: 2026-04-29T20:49:36Z
- reason: archive old docs/test/mock/runtime-phase files while keeping current production docs in place

## files
- category: obsolete_report
  - from: docs/qq_agent_isolated_runtime.md
  - to: archive/20260429_old_docs/docs/qq_agent_isolated_runtime.md
  - safe_to_delete: no
  - rollback: mv archive/20260429_old_docs/docs/qq_agent_isolated_runtime.md docs/qq_agent_isolated_runtime.md
