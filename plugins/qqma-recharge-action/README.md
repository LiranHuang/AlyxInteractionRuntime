# QQMA Recharge Action

OpenClaw tool plugin exposing the QQAgent recharge action endpoint as the stable `qqma_recharge_action` agent tool.

This package uses the public OpenClaw Plugin SDK entrypoint `openclaw/plugin-sdk/tool-plugin`. It does not import OpenClaw internal `dist` files.

The tool forwards one bounded action to QQAgent's local `/internal/qqma-recharge-action` endpoint and returns the JSON `result` object from QQAgent. Tests mock all network calls; no real recharge is performed by the test suite.
