# QQMA Recharge Action

OpenClaw tool plugin exposing QQAgent's stable `qqma_recharge_action` agent tool and the fact-only `recording_product` tool for QQMA-controlled arsenal catalog scans.

This package uses the public OpenClaw Plugin SDK entrypoint `openclaw/plugin-sdk/tool-plugin`. It does not import OpenClaw internal `dist` files.

`qqma_recharge_action` forwards one bounded action to QQAgent's local `/internal/qqma-recharge-action` endpoint and returns the JSON `result` object from QQAgent. `recording_product` forwards one product detail fact record to `/internal/recording-product`; it never clicks or buys. Tests mock all network calls; no real recharge is performed by the test suite.

## Release Runbook

Use this sequence whenever the plugin source or `dist/` changes:

```bash
cd /home/leon/OpenClawWorkspaces/QQAgent/plugins/qqma-recharge-action
npm test
npm run build
npm run plugin:validate
```

Then sync the built runtime files to the installed OpenClaw npm plugin package:

```bash
rsync -a dist/ /home/leon/.openclaw/npm/projects/qqma-recharge-action__openclaw-generation__g-56282b5c5c74c487/node_modules/qqma-recharge-action/dist/
rsync -a openclaw.plugin.json package.json README.md /home/leon/.openclaw/npm/projects/qqma-recharge-action__openclaw-generation__g-56282b5c5c74c487/node_modules/qqma-recharge-action/
```

Restart the OpenClaw gateway after syncing runtime files. Restarting only QQAgent services is not enough because the gateway owns the dynamic tool registry.

```bash
systemctl --user restart openclaw-gateway.service
```

Finally verify tool injection before running recharge orders:

```bash
openclaw plugins inspect qqma-recharge-action --runtime
openclaw agent --agent qqmanageragent "tool injection probe: reply NO_REPLY"
```

The compiled tool list for `qqmanageragent` must include `qqma_recharge_action` and `recording_product`.
