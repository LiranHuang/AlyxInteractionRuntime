# Economy Plugin

`economy` is the top-level AIR plugin for the shared economy boundary.

It owns the user-facing economy commands that were previously split across
`merit_system` and `item_usage`:

- `我的资产`, `我的功勋`, `我的资产流水`
- `购买`, `购买道具`, `买`, `出售`
- `使用道具`, `用道具`, `使用 <道具>`
- fund and ledger administration commands

The first migration stage keeps the existing mature handlers behind the plugin
boundary. `铁血军火库` is owned by the separate `arsenal` plugin. New plugins,
including `arsenal`, should access merit and item mutations through
`PluginServices.economy_service()` instead of importing wallet or warehouse
helpers directly.

## Admin Surface

The plugin exposes `admin_schema()` for the future AlyxInteractionRuntime frontend UI:

- group allowlist and denylist
- ledger mode
- purchase mode
- wallet, asset, and ledger inspection actions
- asset repair and catalog update actions

## Migration Notes

`economy` must run before game plugins that can consume items so that generic
`使用道具` commands have one canonical owner. Game-specific plugins may still
own their direct gameplay commands, but merit and item balance changes should
flow through the shared economy service boundary.
