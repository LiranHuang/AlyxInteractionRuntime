# Team Match Plugin

Top-level QQA plugin boundary for team matching commands.

This plugin owns the team-matching command route and admin metadata. It currently reuses the mature legacy implementation in `qq_agent_service.skills.team_match` for matching state, passive pairing, outbound prompts, and tick behavior.

Owned command areas:

- team request detection
- confirmation, cancellation, and status commands
- active join handling
- passive candidate matching
- team-match tick inspection and manual execution

Admin UI surface:

- plugin group scope
- matching aggressiveness profile
- passive tick enablement
- state inspection and clearing actions

Migration note: keep team-specific logic directly under `plugins/team_match`; do not place team matching under `plugins/group_games`.
