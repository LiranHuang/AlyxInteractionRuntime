# Pocket Palou Group Notification Scope

- Status: completed
- Base revision: `2523bd31c085368ecaed27009816891cbdd72b6f`
- Goal: disable unsolicited Pocket Palou notifications in QQ group `1138387946` while preserving interactive Pocket Palou commands there.
- Continuation base: Pocket Palou is enabled for the group; legendary ranking, gym-success, and work-completion paths can emit proactive group messages.
- True target surfaces: `qq_agent_service/config/config.yaml`, `plugins/pocket_palou/runtime.py`, and focused Pocket Palou tests.
- Allowed support surface: existing `pocket_palou_notifications` group feature flag semantics; no new service, scheduler, or state owner.
- Forbidden substitute: disabling the entire `pocket_palou` feature, muting unrelated QQAgent notices, or changing other groups.
- Compatibility: groups without an explicit notification flag retain existing notification behavior.
- Acceptance: group `1138387946` keeps `pocket_palou: true`, has notifications explicitly disabled, and receives none of the three proactive Pocket Palou notification types; other enabled groups remain unchanged; tests and runtime health pass.
- Verification: canonical merge `4793be5be58a869200dc4de964139d870121ac98`; 59 focused tests pass; runtime config probe reports commands enabled, target notifications disabled, and control-group notifications enabled; independent review passed all three notification paths; canonical `scripts/restart.sh` returned healthy services on ports 18910 and 18916.
- Lifecycle: completed stage artifact retained as project evidence.
