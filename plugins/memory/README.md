# Memory Plugin

Top-level AIR plugin for QQMA memory runtime administration.

## Scope

This plugin owns the management boundary for the existing `qqma_memory_v2` runtime:

- L1 recent context visibility and retention controls
- L2 stable memory status and recall debugging
- L3 user/group profile and knowledge graph recall debugging
- front prompt assembly inspection
- reliability audit entry points
- future admin UI schema for memory settings

The current prompt injection path remains in `alyx_interaction_runtime.app.openclaw_persistent_backend` during Stage 6. This plugin exposes a stable `MemoryService` facade first, then later stages can move prompt assembly behind that service boundary.

## Commands

Owner-only management commands:

- `记忆状态`
- `记忆召回 <query>`
- `查看稳定记忆`
- `记忆审计`

Ordinary chat messages return `PASS` and continue to QQMA/backend fallback.

## State

Plugin-local state and generated artifacts should live under:

```text
alyx_interaction_runtime/state/plugins/memory
```

Existing memory databases and profiles stay in the current QQMA memory root until a separate data migration is approved.
