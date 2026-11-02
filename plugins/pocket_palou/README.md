# Pocket Palou Plugin

Top-level AIR plugin for Pocket Palou commands.

This plugin owns the Pocket Palou command boundary and canonical implementation in `plugins.pocket_palou.runtime`. The former skill import path was removed after caller migration.

Handled capability areas:

- Palou help, status, and shop
- Capture, escape, release, and battle selection
- Duel, work, gym, and skill learning commands
- Palou coin recharge and withdrawal commands
- Legendary Palou announcement controls

The plugin exposes `admin_schema()` for the future AlyxInteractionRuntime admin UI. The admin surface should manage group scope, economy mode, capture/duel balance profile, state inspection, ranking repair, and legendary announcement ticks.

Migration note: do not move this plugin under `plugins/group_games`. It is a peer plugin under `plugins/pocket_palou`.
