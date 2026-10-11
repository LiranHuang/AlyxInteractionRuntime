# QQA Plugin Migration Plan

This document is the migration checklist for turning the development QQAgent codebase into a clear `QQA Core + Plugin SDK + plugins/*` architecture.

## Goal

The development QQA repository should stop growing business features directly inside `router.py`, `qq_agent_service/skills`, or shared app modules. New and migrated capabilities should enter through one plugin contract with explicit configuration, priority, permissions, per-plugin group scope, state ownership, and test coverage.

Target shape:

```text
QQAgent/
├── qqa_core/              # transport bridge, plugin host, backend fallback, outbound delivery
├── qqa_plugin_sdk/        # plugin context, result, manifest, services, protocol
├── plugins/               # isolated business capabilities
├── admin_ui/              # clean web UI for runtime monitoring and plugin management
└── qq_agent_service/       # current service runtime while migration is in progress
```

## Non-Goals

- Do not rewrite WOTB, group games, memory, or QQMA in one step.
- Do not move private state, live credentials, logs, or generated assets into plugins.
- Do not restart production for pure architecture changes until focused tests pass and the runtime owner explicitly accepts the cutover.
- Do not treat `QQAgent-Runtime` as the development migration source. It is the clean public runtime extraction; this plan applies to the full development QQA repository.
- Do not keep the current low-information web page as the target admin experience. The production admin UI should be redesigned around runtime observability and plugin-specific control surfaces.

## Plugin Contract

Each real plugin should have:

```text
plugins/<name>/
├── plugin.yaml              # package identity descriptor; runtime manifest is config/plugins.yaml
├── plugin.py
├── config.example.yaml
├── README.md
└── tests or script-level regression tests
```

`qq_agent_service/config/plugins.yaml` is the sole production runtime manifest. It owns plugin order, enablement, permissions, state roots, and runtime configuration. `plugins/<name>/plugin.yaml` is package identity metadata for tooling and must match the runtime manifest on `name`, `module`, and `factory`; it is not a second runtime configuration source.

The SDK-level factory contract is:

```python
create_plugin(config, services) -> QQAPlugin
```

Plugins must own their runtime scope. Each plugin should maintain its own group allowlist/denylist or `enabled_groups` policy in plugin-specific config, instead of relying on one global QQA group gate for all features. QQA Core may provide common group identity helpers, but the final decision to enable WOTB, group games, meme learning, multimodal companion, or any other feature in a group belongs to that plugin's declared scope.

Example:

```yaml
plugins:
  - name: wotb
    enabled: true
    priority: 30
    scope:
      default: disabled
      enabled_groups:
        - "1072756612"
        - "111840729"
      disabled_groups: []
```

Plugins receive `PluginContext` and return `PluginResult`:

- `PASS`: plugin does not handle this message.
- `REPLY`: plugin handled and produced a reply.
- `BLOCK`: plugin intentionally stops later handling.
- `DEFER`: plugin accepted async work.
- `HANDOFF`: plugin requests backend or agent fallback.
- `ERROR`: plugin failed without taking down QQA Core.

Plugin state and config must be isolated under plugin-specific paths such as:

```text
qq_agent_service/config/plugins/<name>.yaml
qq_agent_service/state/plugins/<name>/
```

## Stage 1 - SDK and Legacy Compatibility

Status: completed locally.

Scope:

- Add `qqa_plugin_sdk/` with context, manifest, services, result types, and plugin protocol.
- Add `qqa_core/plugin_host.py` with manifest loading and priority-based dispatch.
- Wrap existing `qq_agent_service/skills` order in `plugins/legacy_skills`.
- Route existing `skill_route(...)` through `PluginHost` without changing user-visible behavior.

Acceptance:

- `scripts/test_plugin_sdk_dispatcher.py` passes.
- Existing WOTB direct mention query still passes.
- `py_compile` passes for SDK, host, legacy plugin, and router.

Rollback:

- Restore `qq_agent_service/skills/router.py` to direct handler list.
- Disable `qq_agent_service/config/plugins.yaml` or leave only `legacy_skills` after reverting router.

## Stage 2 - First Real Plugin: WOTB Query

Status: completed locally; superseded by Stage 3 unified WOTB boundary.

Scope:

- Add `plugins/wotb_query/` as the first real Python plugin.
- Reuse current `qq_agent_service.skills.wotb_stats.try_handle` for query-like WOTB commands at first; do not split WOTB internals yet.
- Configure `wotb_query` before `legacy_skills`.
- Leave binding/account-mutation paths in `legacy_skills` until Stage 3 merges them into the unified `wotb` plugin.

Acceptance:

- `wotb_query` manifest loads through `PluginHost`.
- WOTB direct query still returns the same legacy result shape.
- Binding/account-mutation commands are not claimed by `wotb_query` and still fall through to legacy handling.
- Non-WOTB legacy skills such as `ping` still work.

Rollback:

- Remove or disable the `wotb_query` entry in `plugins.yaml`; `legacy_skills` still retains the full WOTB handler during this stage.
- After Stage 3, keep `wotb_query` as compatibility-only or remove it once no tests/scripts depend on the name.

## Stage 3 - Unified WOTB Plugin

Status: completed locally.

Scope:

- Merge the current `wotb_query` work with WOTB binding, delegated binding, unbind, pending binding selection, and identity-gate helpers into one unified `plugins/wotb` plugin.
- Treat WOTB query and binding as one capability boundary because commands such as `我的战绩` depend on both player lookup and account binding state.
- Keep shared WOTB client/resolver/formatter code in app-level services until a later WOTB package boundary is defined.
- Preserve the bound-account fast path that avoids synchronous cross-server WOTB lookups for already-bound users.
- Expose WOTB plugin settings for the future admin UI, including query API/provider selection, cache TTLs, identity-gate policy, and binding maintenance actions.

Acceptance:

- Query, binding, unbinding, delegated binding, pending candidate selection, and identity gate tests pass through the unified WOTB plugin.
- Bound and group-card-matching users do not trigger synchronous `_search_candidates()` in the chat gate.
- WOTB query and binding no longer compete across separate plugins or legacy paths.
- The plugin publishes a machine-readable admin schema for settings and status.

Current local evidence:

- `plugins/wotb/` is configured before `legacy_skills`.
- `legacy_skills.exclude_handlers` excludes the active WOTB handler key, so WOTB no longer has a legacy double-entry path.
- `scripts/test_wotb_plugin.py` verifies query commands, binding commands, legacy exclusion, non-WOTB legacy fallback, and `admin_schema()`.
- `scripts/test_group_identity_gate_bound_card_fast_path.py`, `scripts/test_wotb_direct_at_query.py`, and `scripts/test_wotb_strict_query_gate.py` pass.

Rollback:

- Disable the unified `wotb` plugin and remove the active WOTB handler key from `legacy_skills.exclude_handlers`.

## Stage 4a - Temporary Group Game Compatibility Boundary

Status: completed locally and retired. `plugins/group_games` has been removed after its handlers moved to top-level peer plugins.

Scope:

- Use `plugins/group_games` only as a short-lived compatibility boundary to remove legacy/non-at direct game bypasses.
- Do not add new game-specific logic under `plugins/group_games`.
- Do not create `plugins/group_games/<game>` subplugins.
- Keep existing game implementations in `qq_agent_service.skills` until each game receives its own top-level plugin.

Current local evidence:

- `plugins/group_games/` has been removed after `title_customization` moved to `plugins/title`. Shared economy commands such as item usage, purchases, assets, and merit are owned by `plugins/economy`.
- `plugins/economy/`, `plugins/deer/`, `plugins/niuniu/`, `plugins/pocket_palou/`, `plugins/zombie/`, `plugins/farm/`, `plugins/team_match/`, and `plugins/weekly_legion_report/` have already been split out as top-level peer plugins.
- `qq_agent_service/config/plugins.yaml` currently loads `wotb -> economy -> arsenal -> deer -> niuniu -> pocket_palou -> zombie -> farm -> team_match -> title -> weekly_legion_report -> legacy_skills`.
- Non-at commands for all migrated gameplay/economy/title handlers route through their top-level plugins; the temporary boundary currently owns no command handlers.

Exit criteria:

- Each game is migrated to a top-level peer plugin under `plugins/<game>`.
- `plugins/group_games` is removed from `plugins.yaml` and from the plugin tree, with no command ownership.

Rollback:

- Restore the affected top-level plugin handler to `legacy_skills` if a migrated plugin introduces production regressions.
- Restore non-at command specs to the previous direct skill handler only for the affected capability.

## Stage 4b - Top-Level Game Plugins

Status: completed locally for the current game/title split set; `plugins/deer`, `plugins/niuniu`, `plugins/pocket_palou`, `plugins/zombie`, `plugins/farm`, `plugins/team_match`, and `plugins/title` completed locally as top-level peer plugins.

Scope:

- Split game capabilities into top-level peer plugins, not nested modules under `group_games`.
- Target layout:
  - `plugins/deer/`
  - `plugins/niuniu/`
  - `plugins/farm/` completed locally
  - `plugins/pocket_palou/` completed locally
  - `plugins/zombie/` completed locally
  - `plugins/team_match/` completed locally
  - `plugins/title/` completed locally
  - `plugins/arsenal/` completed locally as a separate non-game arsenal plugin
- Each game plugin owns its `plugin.yaml` identity descriptor, `plugin.py`, `config.example.yaml`, `README.md`, `admin_schema()`, per-plugin group scope, state directory, and tests; its production configuration remains in the sole runtime manifest.
- Migrate one game at a time from the temporary `group_games` boundary and legacy handler exclusions.
- Current completed splits:
  - `plugins/deer` owns deer sign-in, helper sign-in, calendar, ranking, makeup, cancel, and help-lock commands through the plugin boundary while reusing the mature legacy implementation internally.
  - `plugins/niuniu` owns Niuniu profile, duel, ranking, item, title, bounty, reset, and related commands through the plugin boundary while reusing the mature legacy implementation internally.
  - `plugins/pocket_palou` owns Pocket Palou help, status, shop, capture, escape, release, duel, work, gym, skill learning, currency, and legendary announcement commands through the plugin boundary while reusing the mature legacy implementation internally.
  - `plugins/zombie` owns Last Base/Zombie Base status, warehouse, survivor, resource pool, exploration, rescue, clearing, construction, alliance, and help commands through the plugin boundary while reusing the mature legacy implementation internally.
  - `plugins/farm` owns Ironblood Farm status, planting, harvesting, fishing, shop, NPC commission, logistics, dex, ranking, terrain, and economy commands through the plugin boundary while reusing the mature legacy implementation internally.
  - `plugins/team_match` owns team matching requests, confirmations, cancellation, status, active joins, passive pairing, and matching tick controls through the plugin runtime; the old `qq_agent_service.skills.team_match` path is now only a compatibility alias.
  - `plugins/title` owns group title card confirmation, group special-title setting, permission fallback, and expiry checks through the plugin boundary while purchase and merit deduction remain in `plugins/economy`.

Acceptance:

- Each migrated game loads as a peer plugin in `qq_agent_service/config/plugins.yaml`, for example `wotb -> deer -> niuniu -> pocket_palou -> zombie -> farm -> legacy_skills`.
- Legacy excludes only handlers owned by already-migrated top-level game plugins.
- Non-at commands for migrated games route through their game plugin, not through `group_games` or direct skill handler calls.
- Existing focused game command tests pass for each migrated game.
- Game plugins do not import QQMA or WOTB command internals except through explicit shared services.

Rollback:

- Disable the affected game plugin and restore its handler to `legacy_skills` while keeping other game plugins active.

## Stage 4c - Economy Plugin

Status: completed locally.

Scope:

- Add `plugins/economy` as the top-level plugin for the shared economy boundary.
- Move merit, asset, purchase, and item-use commands out of `legacy_skills` and the temporary `group_games` plugin.
- The economy plugin owns commands such as `我的资产`, `我的功勋`, `我的资产流水`, `购买`, `购买道具`, `买`, `出售`, `使用道具`, `用道具`, `使用 <道具>`, and fund/ledger administration commands.
- Keep existing mature `merit_system` and `item_usage` implementations behind the plugin boundary for the first migration step.
- Do not put Ironblood Arsenal commands in `economy`; `铁血军火库`, `军火库`, `功勋充值`, catalog, and order workflows belong to the separate `arsenal` plugin.
- Expose `PluginServices.economy_service()` as the canonical facade for plugins that need merit or item mutations.
- All other plugins should route new merit income, merit spending, item grants, and item consumption through `EconomyService` instead of importing wallet, ledger, or warehouse helpers directly.

Acceptance:

- `economy` loads before gameplay plugins that can consume items.
- `legacy_skills` excludes `merit_system` and `item_usage` handlers.
- `group_games` no longer owns `item_usage`.
- Non-at economy commands route through the top-level `economy` plugin.
- Existing merit, asset, purchase, and item-use focused tests pass.

Rollback:

- Disable `economy`, restore `item_usage` to the previous legacy path, and remove the economy handlers from `legacy_skills.exclude_handlers`.

## Stage 4d - Arsenal Plugin

Status: completed locally.

Scope:

- Add `plugins/arsenal` as the top-level plugin for Ironblood Arsenal.
- Move `铁血军火库`, `军火库`, `功勋充值`, catalog browsing, user order lookup, payment review, and order-management commands out of `economy`.
- Keep the existing mature `ironblood_arsenal` implementation behind the plugin boundary for the first migration step.
- Keep `arsenal` independent from `economy`, but require arsenal merit, asset, and item mutations to use `PluginServices.economy_service()` or the existing canonical economy service boundary.
- Expose an `admin_schema()` for catalog mode, order review mode, group scope, product maintenance, and order repair.

Acceptance:

- `arsenal` loads after `economy` and before gameplay plugins.
- `economy` no longer imports or routes `ironblood_arsenal`.
- `legacy_skills` excludes `ironblood_arsenal`.
- Non-at arsenal commands route through the top-level `arsenal` plugin.
- Existing arsenal focused tests pass.

Rollback:

- Disable `arsenal`, restore arsenal command detection to `economy` or legacy, and remove `ironblood_arsenal` from `legacy_skills.exclude_handlers`.

## Stage 5 - Learning Plugins

Status: Stage 5a completed locally; learning-plugin scope is complete for now.

Scope:

- Extract learning capabilities into top-level peer plugins, not into `group_games` or `legacy_skills`.
- Stage 5a completed locally: `plugins/meme_learning` owns meme candidate capture, pending evidence, feedback scoring, persona snippet rendering, and meme-pack/admin inspection.
- Stage 5a adds the QQA-side `/internal/leon-meme-action` action endpoint and writes only under `qq_agent_service/state/plugins/meme_learning`.
- Keep live learning writes behind explicit plugin-owned state paths such as `qq_agent_service/state/plugins/meme_learning`.
- Expose plugin-owned group scope, enable/disable state, retention settings, shadow-mode switches, and admin actions through `admin_schema()`.
- Learning plugins may observe messages/events, but they must not block core message delivery or gameplay command handling.

Acceptance:

- `meme_learning` loads as a peer plugin before `legacy_skills` and after direct command plugins.
- Disabling `meme_learning` does not affect normal QQ message delivery, WOTB, economy, arsenal, or game command handling.
- Learning writes land only under plugin-owned state directories.
- No-secret fixture checks and plugin dispatch tests pass.
- Admin schemas expose group allowlist/denylist, retention controls, and status/action surfaces.

Rollback:

- Disable the affected learning plugin entry and fall back to old modules if still present.
- Do not restore learning logic into command plugins or `group_games`.

## Stage 6 - Memory Plugin - Management Boundary and Runtime Prompt Migration Completed

Scope:

- Add `plugins/memory` as the top-level QQA memory management boundary.
- Expose `qqa_plugin_sdk.MemoryService` for status, L2/L3 recall debugging, front prompt assembly inspection, and reliability controls.
- Keep the existing `qqma_memory_v2` build, recall, dedupe, and prompt injection implementation in place during this Stage 6 pass.
- Enable prompt-facing L2 hybrid recall with `QQMA_L2_RECALL_BACKEND=qqma_hybrid_v2` after online validation.
- Preserve message forwarding semantics: L2/L3 recall is assembled with the original message, memory build/extract/refine requests skip recall and forward the original message alone, and rewrite mode recalls with the rewritten query while preserving the original user message.
- The later Stage 9 migration moved prompt assembly and L1 consumption behind `MemoryService`; current runtime callers no longer import the implementation assemblers directly.
- QQA Core should expose a memory service boundary, not own memory policy.

Acceptance:

- `memory` loads as a peer plugin after `meme_learning` and before `legacy_skills`.
- Owner-only memory commands such as `记忆状态`, `记忆召回 <query>`, `查看稳定记忆`, and `记忆审计` route through `plugins/memory`.
- Ordinary chat messages still pass through to QQMA/backend fallback.
- Prompt routing tests prove recall, build-only, and rewrite paths preserve the requested forwarding behavior.
- Memory can be disabled or switched to mock mode for tests.
- Cross-group and per-user recall scope tests pass before memory core migration continues.
- Admin schema exposes group allowlist/denylist, recall budgets, retention policy, reliability audit, and repair actions.

Current local status:

- Completed: `MemoryService`, `plugins/memory`, plugin config, owner-only status/recall/inspect/audit commands, admin schema, plugin chain regression, online restart, and the management-boundary memory plugin tests.
- Completed later in Stage 9: `openclaw_persistent_backend` routes front/tick prompt assembly and L1 consumption through `MemoryService`; the former direct implementation imports are absent.

Rollback:

- Disable the `memory` plugin entry; direct QQMA memory assembly remains available through the current `openclaw_persistent_backend` path until a later migration explicitly moves it behind `MemoryService`.

## Stage 7 - Multimodal Companion Plugin

Scope:

- Add `plugins/multimodal_companion` for LLM workflow routing, memory recall strategy, ComfyUI image generation, TTS voice reply, and text-image-voice response orchestration.
- Keep media generation adapters isolated behind plugin config and service interfaces.

Acceptance:

- Text-only, image, voice, and combined multimodal reply tests pass through the injected provider contract.
- The production ComfyUI workflow completes a real prompt/history/view round trip, and production TTS produces a valid Chinese WAV.
- Provider health is probed before activation and unavailable providers fail closed.
- No credentials, real chat history, or private paths are included in fixtures.
- Runtime can disable the plugin and still process normal QQ messages.

Current local status (2026-09-12):

- Completed: plugin package, SDK protocol, optional L2/L3 recall, text/image/voice/combined orchestration, shared MEDIA/AUDIO outbound directives, provider probes, and disabled-scope isolation.
- Production text uses the persistent QQA backend, production images use the standard local ComfyUI API with a repository-owned SFW workflow, and production voice uses Windows System.Speech with the Chinese Huihui voice.
- ComfyUI is managed by `qqagent-comfyui.service`; a real 768x768 generation and a real Chinese WAV were verified.
- The plugin is enabled for private chat only. Group scope remains disabled until explicitly configured.

Rollback:

- Disable the plugin and stop `qqagent-comfyui.service`; QQA Core and other plugins continue to work.

## Stage 8 - QQAgent Frontend UI Management

Scope:

- Redesign the existing QQAgent web page into a clean admin console rather than keeping the current low-visibility, low-information page.
- Provide a runtime status dashboard for the full message chain: Snowluma/NapCat connection, QQAgent service health, worker health, OpenClaw/Hermes/QQMA backend connectivity, recent ingress/egress events, latency by node, and plugin dispatch results.
- Add a plugin management area backed by plugin-provided admin schemas. Each plugin can expose its own status, settings, actions, group allowlist/denylist, and validation rules without hardcoding all UI pages in core.
- Support custom plugin pages, for example:
  - WOTB plugin: switch query API/provider, tune cache TTLs, inspect binding health, repair user bindings, and review identity-gate status.
  - Niuniu duel plugin: adjust item prices, win-condition logic, cooldowns, and economy balancing.
  - Arsenal plugin: maintain catalog entries, availability, pricing, aliases, and live update status.
- Use a clean, simple default theme with a light futuristic technical style, while allowing users to customize theme colors, density, and display preferences in settings.
- Keep the UI as an operator/admin surface. Do not expose secrets, raw private chat logs, or unsafe direct mutation endpoints.

Acceptance:

- Admin UI shows live status for Snowluma/NapCat, QQA core, worker, and backend/QQMA connections.
- Plugin list, enable/disable state, per-plugin group scope, health, version, priority, and recent dispatch results are visible.
- At least one plugin-specific admin page is implemented from a plugin schema rather than hardcoded only in the frontend.
- Theme settings persist and can switch away from the default light futuristic style.
- UI actions are permission-gated and audited.

Current local status (2026-09-12, outline re-executed):

- Completed: the extracted `admin_ui/` console now replaces the former inline `/admin` page. `/admin/console` is a compatibility redirect to the canonical `/admin` surface; the old embedded HTML, `ADMIN_FEATURES`, and duplicate feature/resource APIs have been removed.
- Completed: live service/worker/backend/NapCat status, recent pipeline events and latency summary, 27-plugin catalog with schema-owned settings/status/actions, schema-validated atomic writes, runtime reload, audit events, and fail-closed action dispatch.
- Completed: schema-generated featured workspaces for WOTB, Niuniu, and Arsenal. WOTB now exposes parameterized identity-gate inspection and canonical binding repair; Niuniu exposes canonical probability/economy analysis; Arsenal publishes editable catalog operations plus recorded-vs-applied live-update status.
- Completed: admin action fields are rendered from plugin schemas, validated for type/range/required values, confirmed when dangerous, and audited without parameter values.
- Completed: default light futuristic presentation plus persistent light/dark/system mode, five accent themes, comfortable/compact density, and per-panel visibility preferences.
- Completed: the catalog suppresses schema-declared actions when the plugin has no callable `admin_action()` handler, so the UI never presents a known-broken mutation path.
- Completed: real Microsoft Edge acceptance covered the desktop overview, WOTB/Niuniu/Arsenal workspaces, action and resource forms, and the 390x844 responsive layout. No login/app overlap, horizontal overflow, or blocked primary controls were observed.

Rollback:

- Restore the prior `/admin` implementation from version control as one rollback unit. Do not reintroduce a second live admin page or the removed hardcoded `ADMIN_FEATURES` registry.

## Stage 9 - Plugin Deep Migration

Status: completed locally through Stage 9.13; Stage 9.14a adds the named-dispatch canary. All configured feature handlers and event workflows have canonical plugin owners, and the compatibility bridge has been removed, memory prompt/tick/L1 consumption is behind `MemoryService`, and the Stage 10 entry gate has passed.

Scope:

- Convert wrapper plugins into self-contained plugin packages after their routing boundaries are stable.
- Move implementation code, state helpers, admin schemas, and plugin-specific tests from `qq_agent_service/skills/*` or shared one-off modules into `plugins/<name>/`.
- Compatibility aliases were permitted only during staged migration; all tracked callers have now moved and the alias tree has been deleted.
- The high-risk QQMA memory prompt path now runs behind `MemoryService`; direct implementation imports have been removed.
- Migrate one plugin at a time, starting with low-risk, well-tested capabilities.

Deep migration order:

1. `plugins/title` - completed locally as the first canary: title customization implementation now lives in `plugins/title/runtime.py`, and `qq_agent_service/skills/title_customization.py` is a compatibility re-export shim.
2. `plugins/deer` - completed locally as the second canary: deer check-in implementation now lives in `plugins/deer/runtime.py`, and `qq_agent_service/skills/deer_checkin.py` is a compatibility module alias.
3. `plugins/team_match` - completed locally as the third canary: team matching implementation now lives in `plugins/team_match/runtime.py`, and `qq_agent_service/skills/team_match.py` is a compatibility module alias.
4. `plugins/weekly_legion_report` - completed locally as the fourth canary: weekly progress upload, QQMA image validation, status, report generation, forwarding, and merit settlement now live in `plugins/weekly_legion_report/runtime.py`; `qq_agent_service/skills/weekly_legion_report.py` is a compatibility module alias.
5. `plugins/economy` - completed locally as the fifth canary: merit wallet, assets, purchases, fund ledger, weekly salary, and item-usage handlers now live in `plugins/economy/runtime_merit.py` and `plugins/economy/runtime_item_usage.py`; `qq_agent_service/skills/merit_system.py` and `qq_agent_service/skills/item_usage.py` are compatibility module aliases.
6. `plugins/arsenal` - completed locally as the sixth canary: Ironblood Arsenal catalog, recharge, private menu, order workflow, payment review, and management commands now live in `plugins/arsenal/runtime.py`; `qq_agent_service/skills/ironblood_arsenal.py` is a compatibility module alias.
7. `plugins/wotb` - completed locally as the seventh canary: WOTB query, binding, delegated binding, unbind, pending candidate selection, profile provider, comparison, clan helpers, and identity-gate implementation now live in `plugins/wotb/runtime.py`; `qq_agent_service/skills/wotb_stats.py` is a compatibility module alias. Binding now records the resolved account identity directly, while realtime profile hydrate is owned by query/refresh paths with per-step API timing logs.
8. `plugins/niuniu`, `plugins/pocket_palou`, `plugins/zombie`, and `plugins/farm` - completed locally: all four mature game implementations now live in their plugin `runtime.py`; the old skill modules are temporary compatibility aliases, plugin/config handler keys point to the new runtimes, and state/assets remain under the original `qq_agent_service` paths.
9. `plugins/meme_learning` - completed locally: candidate storage, evidence retention, feedback, lifecycle actions, persona rendering, owner commands, admin status, and the internal action endpoint now use `plugins/meme_learning/runtime.py`; `qq_agent_service/app/meme_learning.py` is a temporary compatibility alias and the original state path is preserved.
10. Eight former `legacy_skills` handlers - completed locally: `image_source_test`, `all_members_counter`, `join_request_admin`, `group_card_audit`, `group_level`, `pdf_reader`, `ping`, and `summarize` now own canonical runtimes and plugin entries under `plugins/<name>/`; old skill modules are compatibility aliases, original state paths are preserved, and `legacy_skills` owns zero business handlers.
11. Completed locally: join review/welcome, non-at business commands, proactive scheduling, and moderation business actions now live under `plugins/join_workflows`, `plugins/non_at_business`, `plugins/proactive`, and `plugins/moderation`; old app/skill paths are compatibility aliases where retained.
12. Completed locally: front prompt, tick prompt, and L1 prompt-consumption ownership now runs through `MemoryService`; runtime callers no longer import the tick assembler or consumption implementation directly.
13. Completed locally: `legacy_skills` owns zero handlers, configured plugin load/priority and canonical-owner scans pass, focused plugin/join/non-at/ACL/memory regressions pass, and the runtime restart/real-chain verification passed. Stage 10 is now unblocked.
14. Stage 9.14a: the router early `all_members_counter` hook now uses `PluginRuntime` named dispatch to the loaded, enabled configured plugin instance; missing or disabled names PASS without importing or calling its runtime directly.

Compatibility cleanup completed on 2026-09-12: all tracked callers now import canonical plugin runtimes or public service boundaries; `qq_agent_service/skills`, `plugins/legacy_skills`, `plugins/wotb_query`, and the temporary meme/moderation/proactive app aliases have been removed. Compatibility wording in items 1-11 above describes the historical migration sequence, not the current filesystem.

Acceptance:

- The plugin directory owns the implementation code, not only a wrapper around `qq_agent_service/skills/*`.
- Old skill and app compatibility aliases are absent; callers import canonical plugin runtimes or public service protocols.
- Existing command behavior and focused tests pass.
- The plugin still exposes a package identity descriptor, runtime-manifest configuration, group scope, admin schema, and rollback path.
- The removed `legacy_skills` bridge stays absent, and non-at routes remain consistent with the migrated plugins.

Rollback:

- Restore the old skill implementation from VCS or backup and point the plugin wrapper back to it.
- Keep the migration limited to one plugin per rollback unit.

## Stage 10 - Core Cleanup and Public Runtime Alignment

Status: completed locally on 2026-09-11.

Completed:

- Production `qq_agent_service/app/router.py` owns one lazy `qqa_core.PluginRuntime` and no longer imports `qq_agent_service/skills/router.py`.
- The former `qq_agent_service/skills/router.py` external-import shim has been removed after tracked caller migration.
- The configured chain contains 29 canonical plugins and no `legacy_skills` entry; missing, malformed, empty, or duplicate plugin configuration fails closed.
- `qqa_core` exports the runtime/host boundary and `qqa_plugin_sdk` exports the stable plugin contracts. A static gate prevents these public packages from importing app, service, or plugin implementations.
- Backend fallback policy remains explicit and disabled (`fallback_to_cli`, subprocess worker fallback, and default-session fallback are false).
- Core gates cover configured order, failure isolation, lifecycle shutdown/reset, backend fallback policy, canonical envelope normalization, and direct production ownership.
- Focused WOTB, peer game, memory, media, QQBot, QQMA Gateway, and Stage 9.13 completion tests pass.

Public repository release:

- Synchronized `qqa_core` and `qqa_plugin_sdk` to the independent `LiranHuang/QQAgent-Runtime` repository on 2026-09-12. Runtime `0.2.0` now uses the public SDK/host contract, preserves backend fallback when no plugin handles a message, passes 17 tests and wheel smoke validation, and is published at commit `4ead666` with tag `v0.2.0`.

Rollback:

- Revert `qqa_core`, router ownership, plugin configuration, and the affected plugin set as one version-controlled unit. Do not restore `legacy_skills` as a parallel runtime owner.

## Operational Rules

- Migrate one capability at a time.
- Keep a plugin disabled-by-config rollback path.
- Add focused tests before production restart.
- Update this plan and daily memory after each completed stage.
- Do not mix plugin migration with unrelated behavior changes.
