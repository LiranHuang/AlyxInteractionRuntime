# Deer Plugin

Top-level AIR plugin for deer check-in commands.

This plugin owns deer sign-in, help sign-in, calendar rendering, rankings, makeup, cancel, and help-lock commands. It is a peer plugin under `plugins/deer`, not a child of `plugins/group_games`.

The mature implementation is owned by `plugins.deer.runtime`; the former skill import path was removed after caller migration.

## Scope

```yaml
scope:
  default: enabled
  enabled_groups: []
  disabled_groups: []
```

## Admin Surface

The plugin exposes an `admin_schema()` for the AlyxInteractionRuntime frontend. The planned page should manage group scope, calendar rendering, makeup/cancel policy, state inspection, and leaderboard recalculation.
