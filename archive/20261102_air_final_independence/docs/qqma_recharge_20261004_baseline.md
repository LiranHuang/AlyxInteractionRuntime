# QQMA shared-action and session baseline — 2026-10-04

This baseline adopts the shared arsenal/recharge desktop action framework and
the recharge session lifecycle. The canonical owners are documented in
`qqma_recharge_order_flow_canonical.md`, `qqma_recharge_plugin_runtime.md`, and
`qqma_recharge_session_lifecycle.md`. Retain this document with the baseline;
later acceptance records supersede its runtime observations, not its history.

## Runtime requirements and boundaries

- OpenClaw 2026.9.8 is the external runtime prerequisite. Use the canonical
  `scripts/sync_qqma_recharge_plugin_runtime.sh` integration path. The two retained
  QQAgent adapters cover session identity snapshots and managed-flow context
  compaction; this is not a claim that the entire installed package is unmodified.
- Arsenal and recharge use the shared desktop actions. Each action returns one
  actionable grid image. Ordinary coordinate clicks do not carry product-family
  or category-navigation fields. Nonterminal rejection requires correction or
  another safe strategy within the same model turn, not automatic task failure.
- Recharge lifecycle ownership includes admission, submission/run binding,
  terminal evidence, official session deletion and archive verification. Exact
  session identity fences and in-flight execution locks protect reuse. Unknown
  execution/deletion outcomes remain held for manual intervention; they do not
  authorize automatic business replay.
- Existing arsenal lifecycle behavior is retained. No real payment is implied
  by the no-final-payment acceptance below.

## Accepted live flow

The authorized Kampfpanzer 07 RH test on 2026-10-04 reached checkout for one item
at **8.99 USD**, using the existing scan test account and skipping final payment.
The model completed one turn without manual desktop intervention:

- 14 actions: nine coordinate clicks, three store scrolls, one wait and one logout;
- 313.9 seconds including login and initial capture;
- no explicit failed execution receipts;
- the payment authorization button was inspected but not executed;
- checkout was closed, logout was verified, and the production lifecycle reached
  `CLEANED` with official archive, session absence and a retained history receipt.

The local acceptance record is retained under the ignored
`artifacts/kampfpanzer_07rh_test_20261004T195610Z/acceptance.json`. Raw screenshots,
account identifiers, credentials, session archives and mutable runtime data are
intentionally excluded from Git. This test proves shopping navigation, the
authorization boundary, logout and cleanup, **not payment or item delivery**.

## Production scheduling and ownership

- Arsenal catalog refresh uses the existing QQAgent proactive scheduler as its
  only schedule owner. It is eligible Monday through Friday at 14:10
  `Asia/Shanghai`; the 15-second scheduler tick also catches up after 14:10 when
  the service was temporarily unavailable. A finalized or still-active run for
  the same date blocks duplicates, while a rejected/incomplete launch remains
  retryable through the existing bounded retry path.
- Recharge remains order-driven and has no daily scheduler. QQMA makes all
  same-turn decisions through `qqma_recharge_action`; successful, aborted and
  business-failed terminal runs enter the canonical session cleanup lifecycle.
- Both workflows are exposed by the installed `qqma-recharge-action` OpenClaw
  plugin as `arsenal_catalog_action` and `qqma_recharge_action`; the Python
  QQAgent service remains the backend execution owner.

## Verification scope

The implementation was exercised with lifecycle, official-runtime compatibility,
shared-action contract/runtime, arsenal recording and prompt-entry unit tests,
plus the recharge plugin tests. The live flow above supplies the end-to-end
no-payment evidence. Committing this baseline does not restart services or rerun
a purchase. Unrelated farm/proactive changes are not part of this baseline.

Commit-time checks: 407 focused Python tests and 37 plugin tests passed. Two
additional HTTP-handler tests were blocked during application import by the
test process's WSL mount-derived storage path permissions, before their business
assertions ran. They are not counted as passes. The accepted live flow is not a
claim that the entire repository test suite passes.
