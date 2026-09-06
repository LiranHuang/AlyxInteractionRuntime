# WOTB Plugin

Unified WOTB capability plugin for QQA.

This plugin owns the WOTB boundary: player queries, clan queries, self statistics, binding, delegated binding, unbinding, pending candidate selection, identity gate helpers, and admin-facing WOTB settings.

The first migration step keeps the mature WOTB implementation in `qq_agent_service.skills.wotb_stats` and routes it through the plugin contract. Later steps can split resolver, formatter, binding store, and identity gate services behind this same plugin boundary without changing QQA Core.

## Admin Surface

The plugin publishes a machine-readable schema through `admin_schema()` so the future QQAgent admin UI can expose:

- Query provider selection
- Cache TTLs
- Bound-account fast path policy
- Binding maintenance actions
- Identity gate status

## Rollback

Disable `wotb` in `qq_agent_service/config/plugins.yaml` and remove `qq_agent_service.skills.wotb_stats.try_handle` from `legacy_skills.exclude_handlers`.
