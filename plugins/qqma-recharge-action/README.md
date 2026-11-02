# QQMA Recharge Action

OpenClaw tool plugin exposing AlyxInteractionRuntime's stable `qqma_recharge_action` agent tool and the independent `arsenal_catalog_action` scan tool for QQMA-controlled arsenal catalog scans.

This package uses the public OpenClaw Plugin SDK entrypoint `openclaw/plugin-sdk/tool-plugin`. It does not import OpenClaw internal `dist` files.

`qqma_recharge_action` forwards one bounded action to AlyxInteractionRuntime's local `/internal/qqma-recharge-action` endpoint and returns the JSON `result` object from AlyxInteractionRuntime. `arsenal_catalog_action` forwards scan movement to `/internal/arsenal-catalog-action`; its `recording_product` action forwards one product-detail fact record to `/internal/recording-product` and never clicks. Every action variant requires a non-empty `reason` describing the screenshot evidence and decision; the backend retains it in command history/audit artifacts. Tests mock all network calls.

## Release Runbook

Use this sequence whenever the plugin source or `dist/` changes:

```bash
cd /home/leon/OpenClawWorkspaces/AlyxInteractionRuntime/plugins/qqma-recharge-action
npm test
npm run build
npm run plugin:validate
```

Then sync the built runtime files to the installed OpenClaw npm plugin package:

```bash
rsync -a dist/ /home/leon/.openclaw/npm/projects/qqma-recharge-action__openclaw-generation__g-56282b5c5c74c487/node_modules/qqma-recharge-action/dist/
rsync -a openclaw.plugin.json package.json README.md /home/leon/.openclaw/npm/projects/qqma-recharge-action__openclaw-generation__g-56282b5c5c74c487/node_modules/qqma-recharge-action/
```

Do not restart the OpenClaw gateway from this foreground runbook. This
Telegram/Codex conversation is served through the gateway; if a gateway reload is
needed, run it only as a separately approved detached maintenance job.

Finally verify tool injection before running recharge orders:

```bash
openclaw plugins inspect qqma-recharge-action --runtime
openclaw agent --agent qqmanageragent "tool injection probe: reply NO_REPLY"
```

The compiled tool list for `qqmanageragent` must include exactly `qqma_recharge_action` and `arsenal_catalog_action`; `recording_product` is an `arsenal_catalog_action` action, not a top-level tool.
