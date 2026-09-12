# WOTB Plugin

Unified WOTB capability plugin for QQA.

This plugin owns the WOTB boundary: player queries, clan queries, self statistics, binding, delegated binding, unbinding, pending candidate selection, identity gate helpers, and admin-facing WOTB settings.

The canonical WOTB implementation now lives in `plugins.wotb.runtime` and routes through the plugin contract. The old `qq_agent_service.skills.wotb_stats` path is a temporary compatibility alias for scripts and imports that have not moved yet.

## Admin Surface

The plugin publishes a machine-readable schema through `admin_schema()` so the future QQAgent admin UI can expose:

- Query provider selection
- Cache TTLs
- Bound-account fast path policy
- Binding maintenance actions
- Identity gate status

## Rollback

Disable `wotb` in `qq_agent_service/config/plugins.yaml` and restore the previous implementation from version control as one rollback unit. Do not reactivate a second legacy runtime owner.
