# WOTB Query Plugin

`wotb_query` is the first real QQA plugin extracted from the legacy skill router.

It currently delegates to `qq_agent_service.skills.wotb_stats.try_handle` to preserve behavior while moving ownership into the plugin host. Later stages can split WOTB query internals into smaller services after dispatch boundaries are stable.

## Scope

- WOTB player and clan query commands.
- Existing WOTB selection and pending-query behavior while still delegated to the legacy handler.
- Existing group feature gates and identity checks used by the WOTB handler.

## Out of Scope

- WOTB binding extraction. That belongs to `plugins/wotb_binding` in the next stage.
- WOTB client/resolver package cleanup.
- UI or message wording changes.

## Rollback

Disable this plugin in `qq_agent_service/config/plugins.yaml` and remove the `legacy_skills.config.exclude_handlers` entry for `qq_agent_service.skills.wotb_stats.try_handle`.
