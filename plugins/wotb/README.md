# WOTB Plugin

Unified WOTB capability plugin for AIR.

This plugin owns the WOTB boundary: player queries, clan queries, self statistics, binding, delegated binding, unbinding, pending candidate selection, identity gate helpers, and admin-facing WOTB settings.

The canonical WOTB implementation now lives in `plugins.wotb.runtime` and routes through the plugin contract. The former skill import path was removed after caller migration.

## Admin Surface

The plugin publishes a machine-readable schema through `admin_schema()` so the future AlyxInteractionRuntime admin UI can expose:

- Query provider selection
- Cache TTLs
- Bound-account fast path policy
- Binding maintenance actions
- Identity gate status

## Rollback

Disable `wotb` in `alyx_interaction_runtime/config/plugins.yaml` and restore the previous implementation from version control as one rollback unit. Do not reactivate a second legacy runtime owner.
