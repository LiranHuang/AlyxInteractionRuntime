# Arsenal Plugin

`arsenal` is the top-level AIR plugin for the Ironblood Arsenal workflow.

It owns the user-facing arsenal commands that were previously routed through
`ironblood_arsenal` or temporarily grouped under `economy`:

- `铁血军火库`, `军火库`, `军火库帮助`
- `查看商品`, `军火库商品`, `金币商品`, `金币/金券`
- `功勋充值`
- `我的订单`, `查看我的订单`, `订单帮助`
- order management commands such as `军火库订单`, `确认收款`, `开始处理`, `完成订单`, `驳回付款`, `取消订单`
- active numeric arsenal menu sessions

The first migration stage keeps the existing mature `ironblood_arsenal` handler
behind the plugin boundary. The plugin is independent from `economy`, but it
uses the shared economy service boundary for future merit, asset, and item
mutations.

## Admin Surface

The plugin exposes `admin_schema()` for the future AlyxInteractionRuntime frontend UI:

- group allowlist and denylist
- catalog mode
- order review mode
- catalog and order inspection actions
- catalog update and order repair actions

## Migration Notes

`arsenal` runs after `economy` and before game plugins. Economy continues to own
wallets, assets, purchases, and generic item usage. Arsenal owns recharge,
product catalog, order workflow, and arsenal-specific live maintenance.
