# Stage 9.14b: PluginRuntime Closure for Approved Routes 1–4

- User authorization: complete items 1–4 as PluginRuntime-owned boundaries: non-@ team-match, WOTB gate/command routing, help exclusive ownership, Arsenal private-menu/state service.
- Canonical repository: /mnt/d/OpenClawWorkspaces/QQAgent, branch main.
- Admitted base: 7d9b3b1283768cc8e07f38cf2fe093f12659bb89.
- Single writer: b22_executor in /mnt/d/OpenClawWorkspaces/.worktrees/qqa-stage-9-14b-pluginruntime-closure on feature/qqa-stage-9-14b-pluginruntime-closure after this anchor commit.
- Candidate policy: one atomic verified candidate, with separable internal commits for host API, team, WOTB, help, and Arsenal. WOTB unit must never deploy partially.
- Core design: configured PluginRuntime remains the only route owner. Named dispatch handles command/reply paths. Typed plugin services handle classifiers, identity-gate and private-state/query semantics that are not ordinary message dispatch.
- Mandatory host invariant: typed target lookup may target-load one enabled configured plugin before full-chain dispatch, but later full load must initialize every remaining enabled plugin exactly once, preserve configured priority, and never skip or double-setup a target-loaded plugin.
- Active ingress scope: app/main.py, qq_agent_service/app/router.py, and plugins/non_at_business/runtime.py must all use the same configured PluginRuntime boundary; router-only cleanup is insufficient.
- Allowed implementation paths: qqa_core/plugin_host.py; app/main.py; qq_agent_service/app/router.py; plugins/{wotb,team_match,help,arsenal}/ plugin/runtime/service files; plugins/non_at_business/runtime.py; focused scripts tests; docs/qqa_plugin_architecture.md; docs/qqa_plugin_migration_plan.md; this anchor.
- Forbidden: plugin configuration/order/priority changes; state schema/data migration; PDF, meme, proactive, moderation, admin/catalog redesign; credentials; unrelated cleanup; production restart/merge by executor.
- Preserve order: chat-gate bypass/classification before WOTB gate; all_members_counter after gate; observed non-@ team direct route before QQMA forwarding; help at existing post-newcomer and mention positions; WOTB unbind/confirmation before hard command; Arsenal default private menu only after generic plugin PASS/access checks.
- Fail closed: configured chat gate with unavailable WOTB service must not silently bypass enforcement. Missing/disabled ordinary named routes PASS without runtime-module fallback.
- Acceptance: no direct WOTB/team/Arsenal runtime imports or calls in active ingress; no direct manager_core help reply/parser path; non_at_business has no ad-hoc owners for these four; target-load/full-load lifecycle is tested; behavioral WOTB/team/help/Arsenal regressions pass; Stage 9.14a/9.13/9.10/10 pass; independent verifier PASS; canonical merge/retest/restart health; clean canonical and worktree lifecycle.
