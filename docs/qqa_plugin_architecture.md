# QQA Plugin Architecture

QQA is being split into three boundaries:

- `qqa_core/`: transport-neutral runtime services such as message normalization, plugin dispatch, backend handoff, outbound delivery, health checks, and configuration loading.
- `qqa_plugin_sdk/`: the public contract used by all QQA plugins. It defines `PluginContext`, `PluginResult`, `PluginManifest`, `PluginServices`, per-plugin group scope, and the `QQAPlugin` lifecycle.
- `plugins/`: business capabilities implemented as isolated peer plugins. The configured production chain contains 29 canonical plugins; the `legacy_skills` bridge and obsolete `wotb_query` package have been removed. Games remain peer plugins such as `plugins/niuniu` or `plugins/farm`, not nested under `plugins/group_games`.
- `admin_ui/`: the QQAgent operator console. It should replace the current low-information web page with a clean runtime dashboard and plugin management UI.

## Result Contract

Plugins return one of these result types:

- `PASS`: the plugin did not handle the message. Continue dispatch.
- `REPLY`: return a direct reply and stop dispatch.
- `BLOCK`: stop dispatch and optionally return a reply.
- `DEFER`: accept the message for asynchronous handling.
- `HANDOFF`: request backend handoff, usually to OpenClaw/Hermes/QQMA.
- `ERROR`: plugin failed; core should log and continue or fail closed according to policy.

## Current Runtime Boundary

`qq_agent_service/app/router.py` owns one process-local `qqa_core.PluginRuntime` and dispatches directly through it. Stage 9.14a routes the early `all_members_counter` hook through named dispatch to its loaded, enabled configured owner; a missing or disabled name passes without a direct-runtime fallback. The former `qq_agent_service/skills/router.py` compatibility shim has been removed after all tracked callers migrated. Plugin configuration is mandatory and fails closed when missing, malformed, empty, or duplicated. The configured chain starts with `wotb`, then `economy`, `arsenal`, the peer game/workflow plugins, and ends with `help`, `join_workflows`, `non_at_business`, `proactive`, `alyx_daily_welfare`, and `moderation`.

Each plugin owns its group scope. The core should provide common identity and group metadata, but feature availability should be configured per plugin through `scope.default`, `scope.enabled_groups`, and optional `scope.disabled_groups`. For example, WOTB may be enabled only in tank-related groups, while niuniu, economy, or multimodal companion can have different allowed groups.

`plugins/economy` is the canonical shared economy boundary. It owns merit, assets, purchases, and item usage, and exposes `PluginServices.economy_service()` for other plugins. `plugins/arsenal` is a separate top-level plugin for Ironblood Arsenal catalog, recharge, and order workflows; it must use the economy service boundary for merit, asset, or item mutations instead of owning wallet logic itself. New plugin code should send merit income, spending, item grants, and item consumption through this service boundary instead of importing wallet, ledger, or warehouse modules directly.

`plugins/memory` is the canonical memory management boundary. It exposes `PluginServices.memory_service()` for L1/L2/L3 status, recall debugging, prompt inspection, retention controls, reliability audits, front prompt assembly, tick prompt assembly, and L1 consumption marking. Front, tick, and L1-consumption callers now go through `MemoryService`; recall/build/rewrite routing semantics remain unchanged.

`qq_agent_service/config/plugins.yaml` is the sole production runtime manifest: it owns plugin order, enablement, permissions, state roots, and runtime configuration. Each `plugins/<name>/plugin.yaml` is a package identity descriptor for tooling and must agree with that manifest on `name`, `module`, and `factory`; it must not be treated as an alternate runtime configuration source.

This keeps current behavior stable while establishing the migration path:

1. Add or extend a plugin package under `plugins/<name>/`.
2. Give it a `plugin.yaml` package identity descriptor and `create_plugin(config, services)` factory.
3. Add it to `qq_agent_service/config/plugins.yaml` with an explicit priority and plugin-owned group scope.
4. Import canonical plugin runtimes or public SDK services directly; do not recreate skill aliases or parallel runtime owners.
5. Remove superseded one-off migration plugins after their callers and configuration entries are gone.

## Migration Depth

The dispatch and deep-migration layers are complete for the configured business chain: each plugin owns its implementation or a plugin-local service boundary, and the former `qq_agent_service/skills/*` alias tree has been removed. `qqa_core` and `qqa_plugin_sdk` remain transport-neutral public packages: they do not import `app`, `qq_agent_service`, or plugin implementations.

## First Migration Targets

Recommended order and current status:

1. `wotb_query` - completed as the first real plugin and then superseded by the unified WOTB boundary.
2. `wotb` unified plugin - completed locally as the active WOTB entry point for query, binding, delegated binding, unbind, pending candidates, profile provider, comparison, clan helpers, and identity-gate helpers. Its canonical runtime now lives under `plugins/wotb`.
3. `group_games` - retired after all handlers moved to top-level plugins.
4. Top-level game/title/workflow plugins - completed locally for `deer`, `niuniu`, `pocket_palou`, `zombie`, `farm`, `team_match`, `title`, and `weekly_legion_report`. Each owns its own manifest, config, group scope, admin schema, state root, and tests; `title`, `deer`, `team_match`, `weekly_legion_report`, `economy`, `arsenal`, and `wotb` have also completed Stage 9 deep migration into plugin-local runtimes.
5. `economy` - completed locally as the top-level plugin for merit, assets, purchases, item usage, and the shared `EconomyService` facade. Its canonical merit and item-usage handlers now live under `plugins/economy`.
6. `arsenal` - completed locally as the separate top-level plugin for Ironblood Arsenal catalog, recharge, and order workflows. Its canonical runtime now lives under `plugins/arsenal`.
7. `meme_learning` - completed locally as the top-level plugin for meme candidates, pending evidence, feedback scoring, persona snippet rendering, and owner/admin inspection.
8. `memory` - completed locally for the management and runtime boundary: L1/L2/L3 status, recall debugging, prompt inspection, retention controls, reliability audits, admin visibility, front/tick prompt assembly, and L1 consumption marking all use `MemoryService`.
9. `multimodal_companion`
10. `admin_ui` - redesign the existing web page into an operator console for runtime status, backend connectivity, plugin management, plugin-specific pages, and customizable light futuristic theming.

See `docs/qqa_plugin_migration_plan.md` for stage acceptance checks, rollback paths, and migration rules.
