# Stage 9.14a: Named plugin dispatch canary

- Objective: route the early all_members_counter hook through the configured PluginRuntime owner instead of importing its runtime directly from router.py.
- Canonical repository: /mnt/d/OpenClawWorkspaces/QQAgent, branch main.
- Admitted base: dd1b3ce756ae2b3a5a129f55d673af418e4f4b42.
- Single writer: b22_executor in /mnt/d/OpenClawWorkspaces/.worktrees/qqa-stage-9-14a-named-dispatch on feature/qqa-stage-9-14a-named-dispatch after this anchor commit.
- Allowed paths: qqa_core/plugin_host.py, qq_agent_service/app/router.py, focused tests under scripts/, docs/qqa_plugin_architecture.md, docs/qqa_plugin_migration_plan.md, and this anchor.
- Non-goals: no WOTB, team-match, PDF, Arsenal, proactive, moderation, event-hook, config, state-schema, or behavior changes; do not alter plugin-chain ordering.
- Required behavior: named dispatch uses only loaded enabled configured plugin instances; missing or disabled name returns PASS without direct fallback; exceptions use the normal audit/error policy; legacy reply shape remains unchanged.
- Acceptance: direct all_members_counter runtime import/call is absent from router; handled/pass/disabled/missing cases pass; Stage 9.13 and Stage 9.10 gates pass; candidate receives independent PASS; canonical merged runtime is healthy and workspaces are clean.
