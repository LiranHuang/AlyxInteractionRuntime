# QQMA Recharge Plugin Runtime

The canonical source for the QQMA recharge OpenClaw tool plugin is:

```text
plugins/qqma-recharge-action/
```

Do not edit or commit a separate local-only plugin repository for this tool.
Do not commit an unbacked gitlink/submodule for the old migration directory.

## Sync Flow

After changing the plugin source or schema:

```bash
scripts/sync_qqma_recharge_plugin_runtime.sh
```

The script runs:

1. `npm test`
2. `npm run build`
3. `npm run plugin:validate`
4. Syncs `dist/` and package metadata into the installed OpenClaw npm package root.
5. Restarts `openclaw-gateway.service`.
6. Verifies runtime import exposes `qqma_recharge_action`.

## Required Follow-Up

After the sync script succeeds, submit a QQMA agent/tool-injection probe before running
live recharge orders. The compiled tool list for `qqmanageragent` must include:

```text
qqma_recharge_action
```

Previously, syncing installed plugin `dist/` without restarting OpenClaw gateway left
the gateway registry in a loaded-but-not-imported state. This runbook keeps source,
installed runtime, and gateway registry aligned.
