# Deer Plugin

Top-level QQA plugin for deer check-in commands.

This plugin owns deer sign-in, help sign-in, calendar rendering, rankings, makeup, cancel, and help-lock commands. It is a peer plugin under `plugins/deer`, not a child of `plugins/group_games`.

The deep migration stage moved the mature implementation into `plugins.deer.runtime`. The legacy `qq_agent_service.skills.deer_checkin` module is now a compatibility shim for older imports.

## Scope

```yaml
scope:
  default: enabled
  enabled_groups: []
  disabled_groups: []
```

## Admin Surface

The plugin exposes an `admin_schema()` for the QQAgent frontend. The planned page should manage group scope, calendar rendering, makeup/cancel policy, state inspection, and leaderboard recalculation.
