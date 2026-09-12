# Team Match Plugin

Top-level QQA plugin runtime for team matching commands.

This plugin owns the team-matching command route, runtime implementation, tick behavior, and admin metadata. The canonical implementation now lives in `plugins.team_match.runtime`; `qq_agent_service.skills.team_match` remains as a compatibility import for older scripts and app call sites.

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
