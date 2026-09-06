# Zombie Base Plugin

Top-level QQA plugin for Last Base / Zombie Base commands.

This plugin owns the command boundary for the survival mini-game while reusing the mature legacy implementation in `qq_agent_service.skills.zombie_base` during Stage 4b.

Handled capability areas:

- Base status, warehouse, survivors, and resource pool commands
- Exploration and scavenging commands
- Rescue and clearing commands
- Facility construction and upgrades
- Alliance management
- Help and expanded rules text

The plugin exposes `admin_schema()` for the future QQAgent admin UI. The admin surface should manage group scope, action recovery policy, resource pool balance, state inspection, pool replenishment, and state repair.

Migration note: do not move this plugin under `plugins/group_games`. It is a peer plugin under `plugins/zombie`.
