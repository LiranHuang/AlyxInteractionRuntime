# Pocket Palou Plugin

Top-level QQA plugin for Pocket Palou commands.

This plugin owns the Pocket Palou command boundary while reusing the mature legacy implementation in `qq_agent_service.skills.pocket_palou` during Stage 4b.

Handled capability areas:

- Palou help, status, and shop
- Capture, escape, release, and battle selection
- Duel, work, gym, and skill learning commands
- Palou coin recharge and withdrawal commands
- Legendary Palou announcement controls

The plugin exposes `admin_schema()` for the future QQAgent admin UI. The admin surface should manage group scope, economy mode, capture/duel balance profile, state inspection, ranking repair, and legendary announcement ticks.

Migration note: do not move this plugin under `plugins/group_games`. It is a peer plugin under `plugins/pocket_palou`.
