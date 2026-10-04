# QQMA Recharge Plugin Runtime

The canonical source for the QQMA recharge OpenClaw tool plugin is:

```text
plugins/qqma-recharge-action/
```

Do not edit or commit a separate local-only plugin repository for this tool.
Do not commit an unbacked gitlink/submodule for the old migration directory.

## Shared desktop actions (Arsenal baseline)

`arsenal_catalog_action` and `qqma_recharge_action` consume the same public
definitions for `coordinate_click`, `waiting`, shop `scroll_store`, and
`logout_account`. The definitions retain the Arsenal scanning contract:

- Click: `page_type`, same-frame `grid_cell`, and `reason` only.
- Wait/logout: `page_type` and `reason` only. Waiting uses the shared stabilized
  capture path, without an extra recharge-only delay.
- Shop scroll: nonzero integer `wheel_delta` from -1800 to 1800, preserving
  model-selected direction and distance.
- The backend binds identity, grid files and routing. Model-facing responses
  expose one grid image, not backend page classifications or OCR decisions.
- Nonterminal business refusals remain structured results with correction
  guidance; they do not become transport failures or end the model turn.

The Python public validator is `qqma_desktop_action_contract.py`; the plugin
reuses shared TypeBox action objects rather than parallel workflow definitions.
Recharge's bounded payment-page scroll and payment/order authorization remain
business-specific. Catalog recording, completion, and `open_product_detail`
remain catalog-specific. Do not expose either workflow's business fields on
ordinary clicks. An interrupted terminal run is not automatically resumed.

The execution framework is `qqma_desktop_action_runtime.py`, extracted from
the Arsenal path. Both workflows bind the current capture, prepare the generic
command, execute it, capture one new frame, attach its grid, and persist that
frame through this owner. Recharge main-control actions enter it directly;
they do not pass through the legacy autonomous command builder, category-visit
gate, pending-feedback gate, or extra observation loop. The legacy autonomous
mode is separate and is not a fallback for main-control actions.

Business hooks stay outside the shared runtime: Arsenal owns its private OCR
ledger and catalog commit; recharge owns order/payment authorization markers,
the no-final-click test policy, and verified-logout finalization. A fresh frame
does not turn a rejected action into a successful action.

An empty execution receipt is unconfirmed, even when the process exits normally.
Ordinary navigation must not overwrite an existing authorization marker. For an
explicit no-final-click validation, a model-declared payment-page close retains
the authorization-boundary declaration with the exact pre-close frame;
only verified logout can close the test successfully. This exception never
permits an authorization click or reports a real purchase.
For test orders only, an ordinary payment-page close click declares that the model has visually
verified the target, USD and visible authorization button; its reason and exact
pre-close frame are retained as the evidence. The marker does not block ordinary
dialog/shop exit clicks. Payment-page logout is rejected: the model closes checkout
and remaining dialogs, returns to the garage, then invokes the shared logout action.
Backend OCR/pixel guesses do not
make that declaration. Every test response explicitly forbids final authorization,
and a requested authorize click is rejected before Windows execution. Real-payment
authorization guards are unchanged and this test declaration cannot satisfy them.

Payment-page exit routing identifies close intent only. In model-controlled
recharge and Arsenal, ordinary coordinate clicks preserve the model's current
grid point; they never replace it with a fixed checkout X or OCR-selected cancel
point. Coordinate snapping remains only in the separate legacy autonomous
planner and must be removed with that planner when its callers are retired.

The shared HTTP deadline covers the entire action plus fresh capture/image
response: 120 seconds normally, 210 seconds for logout. These are upper bounds,
not delays. The former 30-second deadline could discard a completed action's
response while its evidence processing was still finishing. Explicit deployment
overrides remain supported. A transport timeout is not proof of non-execution;
never automatically replay input, and inspect a fresh frame before deciding.
The Windows host action boundary likewise returns an unconfirmed nonterminal
receipt on timeout/unavailability; its legacy subprocess replay path is removed.
An explicit failed receipt outranks a late result-file write from that host.
Both workflows use the same HTTP request helper. Its private
`qqma_action_transport` journal events bind the tool call id to the effective
deadline, elapsed time and caller/local cancellation flags. They contain no
request body, account, order, screenshot, URL or abort reason. Existing journal
retention owns their lifecycle; there is no separate diagnostic data store.

Focused regression entry: `scripts/test_recharge_shared_actions.py` together
with the desktop-contract, catalog-recording, and plugin tests. These checks
mock execution and must not perform a purchase.

## Sync Flow

The admitted runtime for this deployment path is official OpenClaw `2026.9.8`.
Integrity proof admission, same-process lease handling, and uncheckpointed-close
retention are upstream-owned. The sync script must not install the former
`ensure_openclaw_agent_validation_handoff.py` or generic
`ensure_openclaw_plugin_replay_safety.py` modifications. Both desktop tools
declare `replaySafe: false`: a service restart must not replay interrupted input.

Two bounded QQAgent adapters remain, with exact-version/signature guards:

- `ensure_openclaw_session_identity_snapshot.py` exposes the authorized
  `sessions.describe` identity and activity fields needed for conditional cleanup.
  Remove it when the official response provides the same tested CAS projection.
- `ensure_openclaw_managed_flow_context_compaction.py` retains the newest actionable
  grid while removing superseded same-turn tool results from model context.
  Remove it when an official managed-context hook provides equivalent behavior.

Neither adapter changes database integrity or deletes session history. A future
OpenClaw version requires explicit compatibility review before deployment.

After changing the plugin source or schema:

```bash
scripts/sync_qqma_recharge_plugin_runtime.sh
```

The script runs:

1. `npm test`
2. `npm run build`
3. `npm run plugin:validate`
4. Syncs `dist/` and package metadata into the installed OpenClaw npm package root.
5. Verifies the installed runtime package exposes `qqma_recharge_action`.

## Required Follow-Up

After the sync script succeeds, submit a QQMA agent/tool-injection probe before running
live recharge orders. The compiled tool list for `qqmanageragent` must include:

```text
qqma_recharge_action
```

Do not restart `openclaw-gateway.service` from this foreground runbook. This
Telegram/Codex conversation is served through the gateway, so gateway restarts
must be handled as a separately approved detached maintenance job when needed.
