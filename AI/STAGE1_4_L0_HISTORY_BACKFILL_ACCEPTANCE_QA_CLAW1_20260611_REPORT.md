# STAGE1_4_L0_HISTORY_BACKFILL_ACCEPTANCE_QA_CLAW1_20260611

## 本轮目标

制定 2020-2023 historical L0 backfill 的 QA / acceptance contract，服务本轮 A50 pilot 与后续全量 backfill 决策。

边界：只读规划，不调 source/API，不改 L0 canonical `stock/` / `date/`，不 provider switch，不 fallback，不 retry BSE/920 blockers，不 promotion 到 current/model_input/training_ready。

## 具体实现

读取并继承上一轮 L0 daily layout QA 结论：

- canonical daily layout 已稳定：
  - `stock/{symbol}/daily/YYYY/l0_{symbol}_{YYYY}.csv`
  - `date/daily/YYYY/l0_{YYYYMMDD}.csv`
- 当前 2024-2026 stock/date 双视图 key/count/schema/前导零 QA 已通过。
- date-major byte drift 已由父层授权重建解决，后续派生应避免 pandas float round-trip，使用 CSV 字符串重组或显式 float serialization policy。

本 contract 将 historical backfill 分成四个边界：

1. Pilot namespace acceptance
2. Full backfill candidate acceptance
3. Canonical promotion gate
4. L1-L4 synchronization handoff

## Pilot A50 Acceptance Contract

Pilot scope:

- accepted universe subset: 50 non-BSE symbols
- date window: `2020-01-01` through `2023-12-31`
- provider route: `stock_zh_a_daily` daily-primary only
- namespace: `/mnt/f/QuantFlow-AI/l0_market_data/history_backfill_2020_2023_candidate_20260611/pilot_a50`
- no write to canonical `stock/` / `date/`

Required accounting:

- Every selected symbol must end in exactly one terminal state:
  - `candidate_ready`
  - `source_blocked`
  - `missing_year_caveat`
  - `out_of_scope_rejected`
- Attempt count must equal selected symbol count.
- Blockers and caveats are accounting records, not retry instructions.
- Parent merge decides continuation; shard-local task must not mutate global continuation state.

Required file/layout proofs:

- Candidate stock-major files must use:
  - `stock/{symbol}/daily/YYYY/l0_{symbol}_{YYYY}.csv`
- If pilot builds candidate date-major view, it must use:
  - `date/daily/YYYY/l0_{YYYYMMDD}.csv`
- `stock_code` must remain a 6-digit string.
- File path symbol/year must match row `stock_code` and `trade_date`.
- Row dates must be within 2020-2023 inclusive.
- Header must match current L0 daily schema exactly unless a parent-approved schema version bump exists.

Required row/schema proofs:

Schema:

```text
stock_code,trade_date,year,open,high,low,close,volume_shares,amount_rmb,turnover,pct_chg,source_provider,source_endpoint,adjust_policy,retrieved_at,as_of,non_authoritative,trainable_use_authorized
```

Rules:

- `(stock_code, trade_date)` duplicate count must be 0 inside the pilot namespace.
- `source_endpoint` must be `stock_zh_a_daily`.
- `source_provider` must be the existing approved provider label used by current L0 acquisition.
- `adjust_policy` must match current L0 daily convention.
- `non_authoritative` must stay true.
- `trainable_use_authorized` must stay false.
- No canonical/current/model_input/training_ready files may be created.

Required content QA:

- Date range min/max per symbol.
- Year row split for 2020, 2021, 2022, 2023.
- Missing-year ledger for selected symbols with no rows in one or more target years.
- Source blocker ledger for provider errors.
- Numeric sanity:
  - prices and volume/amount cannot be negative.
  - `high >= low` when both are present.
  - `open`, `high`, `low`, `close` must be parseable numeric when present.
- Trading calendar exact row count is not a pilot hard gate because symbol lifecycle and suspensions vary; it is a caveat/profiling signal.

## Full Backfill Candidate Acceptance Contract

Full backfill can only start after pilot parent acceptance. It should be chunked by bounded shards, not one monolithic run.

Recommended shard contract:

- shard size: 50-100 symbols
- one run_id and artifact prefix per shard
- independent candidate namespace per wave/shard
- parent-only merge into a 2020-2023 candidate root
- no shard-local promotion into canonical `stock/` / `date/`

Full candidate root should remain separate from current canonical until promotion:

```text
/mnt/f/QuantFlow-AI/l0_market_data/history_backfill_2020_2023_candidate_20260611/
```

Full candidate acceptance requires:

- selected universe accounting covers all intended non-BSE symbols.
- all terminal states are accounted.
- no index/symbol overlap between shards.
- no duplicate `(stock_code, trade_date)` across merged candidate.
- schema matches current L0 daily schema.
- stock-major and any date-major candidate views are key-identical.
- if date-major is materialized, it must be byte-exact from stock-major rows or carry an explicit float serialization policy.
- blocker/caveat ledgers are preserved and not silently dropped.

## Canonical Promotion Gate

Historical backfill must not be written into canonical `stock/` / `date/` until a separate parent gate approves promotion.

Promotion gate prerequisites:

- pilot accepted.
- full candidate QA accepted.
- L1-L4 synchronization review accepted.
- metadata/security-master join strategy accepted or explicitly deferred.
- storage backup/rollback plan for canonical merge exists.
- date-major derivation method is frozen as byte-exact or intentionally serialized.

Promotion must decide one of these modes:

- `append_missing_years_only`: add 2020-2023 files without touching existing 2024-2026.
- `rebuild_full_daily_view`: rebuild 2020-2026 stock/date views from a single canonical candidate input.
- `archive_only`: keep history candidate separate for research, not canonical.

Default recommendation:

- For now, use `append_missing_years_only` only after full candidate QA passes.
- Do not rebuild 2024-2026 unless a separate canonical rebuild gate is opened.

## L1-L4 Synchronization Constraints

L1:

- Rolling features need warmup windows. If L1 starts at 2020-01-01, indicators needing 60/120/250 sessions require either warmup caveats or earlier L0 warmup data.
- Cross-section rank/normalization must use date-major view after promotion, not ad hoc per-stock concatenation.

L2:

- Fundamentals must use point-in-time `as_of` joins, not report-period joins.
- Backfill history should not be declared training-ready until metadata/security master can represent listing, delisting, ST, board, and symbol lifecycle.

L3:

- Events/industry/company state must be effective-dated.
- Missing metadata for older years should be explicit caveat columns, not silent nulls.

L4:

- Training labels must only be built after survivorship-bias and no-lookahead checks.
- 2020-2023 can be a modern-history expansion window, but not automatically equivalent to production training data.
- `trainable_use_authorized=false` must remain until a separate training-readiness gate.

## Reject / Stop Conditions

Immediate reject:

- Any write to canonical `stock/` / `date/` during pilot.
- Any provider switch or fallback.
- Any BSE/920 retry under this task.
- Any source/API call by claw1 contract task.
- Any promotion to current/model_input/training_ready.
- Any `stock_code` losing leading zero.
- Any schema drift without parent-approved schema version.
- Any row outside 2020-2023 in the pilot namespace.
- Any duplicate `(stock_code, trade_date)` that is not explicitly quarantined.

Completed-with-blockers:

- Provider returns source errors for some symbols.
- Selected symbol has no rows for one or more years.
- Lifecycle/listing explains partial year coverage.

Completed-with-caveats:

- Trading-day count deviates but rows remain internally consistent.
- Metadata needed to explain lifecycle/ST/listing is not yet available.
- Date-major exists but byte-exact proof is absent; this should block promotion, not pilot accounting.

## Required Callback Shape For Pilot Executors

Pilot callback must include:

- selected symbols count and list hash/path
- attempted count
- candidate_ready count
- source_blocked count
- missing-year caveat count
- rows total
- year row split 2020/2021/2022/2023
- endpoint proof
- fallback/retry/provider-switch counts
- duplicate key count
- schema proof
- path proof
- canonical mutation proof
- artifact/report paths

## 剩余问题

- This is an acceptance contract only; no 2020-2023 data was acquired by claw1.
- Trading calendar expectations should be finalized after pilot row profiles are available.
- Metadata/security master is still planning-only; full training authorization must wait for point-in-time metadata.
- BSE/920 coverage remains outside this backfill pilot unless a separate route/provider gate opens.

## 是否遵守阶段目标进展最大化

遵守。claw1 produced a bounded QA/acceptance contract for historical L0 backfill without source/API calls, provider changes, fallback, blocker retry, canonical L0 mutation, or training-surface promotion.

## 下一步计划或决策按钮卡

无需按钮卡。

建议父层等待 claw2 A50 pilot and claw3 L1-L4 sync review 回调后，按本 contract classify pilot as accepted / completed-with-blockers / rejected. Do not promote candidate history into canonical until a separate parent gate is opened.
