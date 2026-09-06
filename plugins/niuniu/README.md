# Niuniu Plugin

Top-level QQA plugin for Niuniu duel commands.

This plugin owns Niuniu profile, duel, ranking, item, title, bounty, reset, and related game commands. It is a peer plugin under `plugins/niuniu`, not a child of `plugins/group_games`.

The first extraction stage keeps the mature legacy implementation in `qq_agent_service.skills.niuniu_duel` and routes it through the QQA Plugin SDK boundary. Later stages can move state, economy configuration, and admin actions behind this plugin without changing the runtime contract.

## Scope

Each deployment can restrict the plugin by group:

```yaml
scope:
  default: enabled
  enabled_groups: []
  disabled_groups: []
```

## Admin Surface

The plugin exposes an `admin_schema()` for the QQAgent frontend. The planned page should manage group scope, item price mode, win judgement mode, balance profile, and state inspection actions.
