# Title Plugin

Top-level QQA plugin for group title customization.

## Scope

- Handles title confirmation after a user purchases a title card through the economy plugin.
- Sets group special titles through the current NapCat client.
- Falls back to owner notification when the bot lacks title-setting permission.
- Runs title expiry checks and revokes expired titles when possible.

## Boundary

Purchasing and merit deduction stay in `plugins/economy`. This plugin owns the post-purchase title confirmation and group title lifecycle.

The implementation has completed the first deep-migration pass: title runtime code lives in `plugins/title/runtime.py`. The old `qq_agent_service/skills/title_customization.py` path is only a compatibility shim for older imports.

## Admin Surface

`admin_schema()` exposes group allowlist settings, title length rules, expiry check interval, state inspection, manual expiry checks, and cleanup actions.
