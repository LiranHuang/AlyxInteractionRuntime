# Ironblood Farm Plugin

Top-level QQA plugin boundary for Ironblood Farm commands.

This plugin owns farm command routing and admin metadata. It currently reuses the mature legacy implementation in `qq_agent_service.skills.ironblood_farm` for state, economy, rendering, and command execution.

Owned command areas:

- farm status and help
- planting, harvesting, care, stealing, and expansion
- fishing, fishing spots, bait, and fishing contests
- farm shop, warehouse, dex, rankings, and terrain
- NPC commissions, logistics, processing, disasters, and house/building controls

Admin UI surface:

- plugin group scope
- economy profile
- energy/growth profile
- status-card rendering mode
- state inspection and repair actions

Migration note: keep game-specific logic directly under `plugins/farm`; do not place farm code under `plugins/group_games`.
