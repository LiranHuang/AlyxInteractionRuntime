# QQMA Recharge Legacy Archive - 2026-07-06

This archive contains QQMA/WOTB recharge materials that are no longer the active order-flow source.

Active source of truth:

- Text canonical: `docs/qqma_recharge_order_flow_canonical.md`
- Code canonical: `qq_agent_service/app/qqma_recharge_order_flow.py`
- Runtime owner: `qq_agent_service/app/qqma_recharge_runner.py` plus `scripts/qqma_recharge_tool.py`

Archived files:

- `steam_wotb_recharge_flow.py`
  - Old M0/M1 dry-run and authorization-page preflight state machine.
  - It still rejected `final_purchase_execution`, which conflicts with the current verification-order rule that uses `skip_click_execution=true` for no-click Steam authorization validation.
- `steam_wotb_recharge_automation_design.md`
  - Old design narrative with pre-canonical instructions.
  - Useful as historical context only; do not use it for future order-flow edits.

Do not edit archived copies to change current behavior. Update the canonical text first, then sync the code spec.
