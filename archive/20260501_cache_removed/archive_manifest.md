# QQAgent cache archive manifest

- Archived at: 2026-05-01T17:54:36

## Archived files

- Original: `/home/leon/OpenClawWorkspaces/QQAgent/qq_agent_service/state/response_cache.json`
  - Archived: `/home/leon/OpenClawWorkspaces/QQAgent/archive/20260501_cache_removed/qq_agent_service/state/response_cache.json`
  - Reason: QQAgent response cache store, no longer used after runtime-path cache removal.
  - Rollback: move the file back to its original path and restore pre-removal code/config commits.

## Notes

- Fast path, persistent backend, weekly report state, persona memory, group profile, and knowledge base were intentionally kept in place.
- This archive is rollback-safe because files were moved, not deleted.
