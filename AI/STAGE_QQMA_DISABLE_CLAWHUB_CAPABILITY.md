# Stage: disable QQMA ClawHub capability

- Baseline: 80043874336b3b93d498cb3cc38c0064a6a63d02
- Canonical owner: QQMA worker request contract + qqmanageragent tool policy
- Replace output suppression with capability removal
- Acceptance: no QQMA request enables message_tool_only; qqmanageragent denies message; mirror suppression deleted; focused tests pass
