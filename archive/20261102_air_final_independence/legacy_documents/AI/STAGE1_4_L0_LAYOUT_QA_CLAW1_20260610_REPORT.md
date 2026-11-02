# STAGE1_4_L0_LAYOUT_QA_CLAW1_20260610

## 本轮目标

执行 L0 layout QA，只读验证 `/mnt/f/QuantFlow-AI/l0_market_data` 新 daily layout 的 stock/date 双视图一致性。

边界：不修改 L0 数据，不 source/API call，不 provider switch，不 fallback，不 retry BSE/920 blockers，不 promotion 到 current/model_input/training_ready。

## 具体实现

执行全量只读 CSV 扫描：

- stock-major: `/mnt/f/QuantFlow-AI/l0_market_data/stock/{symbol}/daily/YYYY/l0_{symbol}_{YYYY}.csv`
- date-major: `/mnt/f/QuantFlow-AI/l0_market_data/date/daily/YYYY/l0_{YYYYMMDD}.csv`

验证项：

- path naming 与 row 内 `stock_code` / `trade_date` / `year` 对齐
- header schema 一致性
- `stock_code` 为 6 位数字字符串，前导零未丢失
- stock/date 两视图 row count、symbol count、date count 对齐
- stock/date 两视图 `(stock_code, trade_date)` key set 完全一致
- stock/date 两视图内部 duplicate key 为 0
- deterministic content sample 复核字段级差异

## QA 结果

PASS:

- stock-year files: 15464
- date daily files: 588
- stock rows: 2996623
- date rows: 2996623
- stock symbols: 5210
- date symbols: 5210
- stock dates: 588
- date dates: 588
- stock duplicate keys: 0
- date duplicate keys: 0
- stock-only keys: 0
- date-only keys: 0
- empty stock files: 0
- empty date files: 0
- bad stock paths: 0
- bad date paths: 0
- stock row/path mismatch: 0
- date row/path mismatch: 0
- bad stock_code examples: 0
- header variants: 1

Year file split:

- stock-year files: 2024=5095, 2025=5177, 2026=5192
- date files: 2024=242, 2025=243, 2026=103

Year row split:

- stock rows: 2024=1221227, 2025=1242937, 2026=532459
- date rows: 2024=1221227, 2025=1242937, 2026=532459

Header:

```text
stock_code,trade_date,year,open,high,low,close,volume_shares,amount_rmb,turnover,pct_chg,source_provider,source_endpoint,adjust_policy,retrieved_at,as_of,non_authoritative,trainable_use_authorized
```

## 内容抽样说明

严格字符串比对发现 `turnover` 字段存在浮点序列化长度差异，例如：

- stock side: `0.005969254321893771`
- date side: `0.0059692543218937`

进一步抽样 500 个 `(stock_code, trade_date)` 做数值容差复核：

- strict string mismatches: 468/500
- diff field: only `turnover`
- numeric tolerance mismatches at `rel_tol=1e-12, abs_tol=1e-12`: 0

判定：这是 date-major 生成时的浮点文本格式差异，不是 key 缺失、代码丢前导零、行错位或行情值实质不一致。若后续需要 byte-level canonical equivalence，应统一 float serialization policy 后重建 date-major 派生视图；本轮不改数据。

## 剩余问题

- date-major 与 stock-major 在 `turnover` 文本精度上不是 byte-identical，但数值抽样一致。
- 本 QA 未处理 BSE/920 coverage；这属于后续 Class D route/provider policy gate。
- 本 QA 未 promotion 到 authoritative/current/model_input/training_ready。

## 是否遵守阶段目标进展最大化

遵守。完成 L0 layout 全量只读验收，确认 stock/date 双视图在结构、key set、row count、重复键、前导零方面一致；未修改 L0 数据，未调用 source/API，未切 provider，未 fallback，未 retry blockers，未触碰 protected surfaces。

## 下一步计划或决策按钮卡

无需按钮卡。

建议父层把本项记录为 `completed-with-caveat`：layout/key/count QA PASS，byte-level content caveat 为 `turnover` 浮点文本精度差异。后续如要 freeze 为严格 canonical 派生层，需要单独决定 float serialization policy 并重建 date-major。
