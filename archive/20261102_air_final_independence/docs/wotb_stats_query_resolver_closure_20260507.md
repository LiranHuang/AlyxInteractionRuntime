# WOTB Stats Query Resolver Closure - 2026-05-07

## Problem

P3.2 收口了绑定/代绑候选入口，但 `查战绩` 自己的候选消歧链仍然残留了两类问题：

1. 带服务器查询后，仍然机械回复“请带服务器查询”。
2. stats path 的多候选回复仍可能落回旧 raw candidate 展示，导致 `0 场 / 0.0%` 继续暴露给用户。

本轮只处理 QQAgent 内部 WOTB stats query / generic player detection / ambiguous stats candidate display，不处理 Telegram、OpenClaw、KB plugin。

## Screenshot Evidence

现场现象：

- `查战绩 MEME____`
- `查战绩 MEME____ ASIA`
- `查战绩 MEME_ ASIA`

都没有进入真正 hydrated 的候选或战绩查询，而是继续返回旧式：

- `找到多个 ... 账号喵，请带服务器查询：`
- 候选列表里 battles/winrate 全是 `0 场 / 0.0%`

这说明 stats query path 的用户可见多候选展示没有完全闭合到统一 resolver + hydration。

## Current Query Path

| User Input | Parsed Query | Parsed Region | Code Path | Resolver Used | Hydration | User-visible Result |
|---|---|---|---|---|---|---|
| `查战绩 MEME____` | `MEME____` | `None` | `try_handle -> _query_player -> _query_by_name` | 现在为 `resolve_wotb_account_candidates(...)` | 是，top candidates hydrate | hydrated 多候选，提示继续带服务器 |
| `查战绩 MEME____ ASIA` | `MEME____` | `asia` | `try_handle -> _query_player -> _query_by_name` | 现在为 `resolve_wotb_account_candidates(..., preferred_region='asia')` | 是，且会做 region 过滤 | 若 ASIA 仍多候选，展示 hydrated ASIA 候选，不再重复“请带服务器查询” |
| `查战绩 MEME_ ASIA` | `MEME_` | `asia` | `try_handle -> _query_player -> _query_by_name` | 现在为 `resolve_wotb_account_candidates(..., preferred_region='asia')` | 是 | hydrated ASIA 多候选，支持 `查战绩第1个` / `查战绩 MEME_ ASIA 第1个` |
| `查战绩 MEME ASIA` | `MEME` | `asia` | `try_handle -> _query_player -> _query_by_name` | 现在为 `resolve_wotb_account_candidates(..., preferred_region='asia')` | 是 | hydrated ASIA 多候选 |
| generic `查 MEME ASIA` player detection | `MEME` | `asia` | `_handle_generic_query -> resolve_wotb_query_target -> _query_player` | target detection 现在也通过 unified resolver wrapper | 是 | 玩家路径进入统一 stats resolver |

## Root Cause

### 1. stats query formatter 仍然是“未带服务器”的旧文案

旧 `query_candidate_reply(...)` 无论用户是否已经带了 `ASIA/EU/NA`，都固定输出：

- `找到多个 X 账号喵，请带服务器查询：`

因此即使 region 已正确解析，也会误导用户重复无效动作。

### 2. region 在 stats resolver 中只参与排序，没有强过滤

P3.2 的 `resolve_wotb_account_candidates(...)` 已经把 `preferred_region` 作为排序偏好，但还没有在 stats-query 场景下把候选收敛到该 region 子集。

因此 `查战绩 MEME____ ASIA` 仍可能携带完整多服候选集进入 formatter。

### 3. query selection parser 不支持完整 follow-up 形式

旧 query selection parser 只稳定支持：

- `查战绩第1个`
- `第1个`

不稳定支持：

- `查战绩 MEME____ ASIA 第1个`

因此即使想提示“region 内多个候选，请选第 N 个”，也缺少稳妥 parser 支持。

### 4. generic player detection 仍把 raw `_search_candidates(...)` 作为 target detection 的候选来源

虽然显式 `查战绩` 路由会进入 `_query_player -> _query_by_name`，但 generic `查 ...` 的 player/clan target detection 之前仍依赖 raw `_search_candidates(...)`。

## Target Query Flow

目标闭环：

1. `查战绩 ...` 解析 query 和 region
2. 进入 `resolve_wotb_account_candidates(...)`
3. 同时保留 raw query 和 canonical query
4. hydrate top candidates
5. 如果用户指定了 region，则优先过滤到该 region 子集
6. 如果 region 子集只剩唯一高置信候选，直接查具体战绩
7. 如果仍有多个候选，展示 hydrated candidates
8. 如果用户回复 `查战绩第1个` 或 `查战绩 MEME____ ASIA 第1个`，可继续命中 pending query candidate

## Fix Plan

本轮实际落地的修复：

1. `resolve_wotb_account_candidates(...)`
   - 修正 raw query / canonical query 的职责分离
   - 增加 preferred_region 子集过滤
   - hydrate 异常改为结构化日志而不是静默掉线
2. `_query_by_name(...)`
   - 改为以 unified resolver 为主
   - 只有 unified resolver 返回空时，才回落读取 `resolve_reason`
   - 带 region 的场景不再走旧机械提示
3. `_query_candidate_reply(...)`
   - 改为 stats-query 自己的 server-aware formatter
   - 未指定 region：继续提示 `查战绩 X ASIA`
   - 已指定 region：改提示 `查战绩第1个` / `查战绩 X ASIA 第1个`
4. `_looks_like_query_selection(...)` + `extract_selection_token(...)`
   - 新增对完整 follow-up 形式的支持
5. `resolve_wotb_query_target(...)`
   - generic player detection 的 player candidate source 改为 unified resolver wrapper
6. detail-stats 的 nickname -> player_id 补全也切到 unified resolver

## Dry-run Cases

### Parser

- `查战绩 MEME____` -> query `MEME____`, region `None`
- `查战绩 MEME____ ASIA` -> query `MEME____`, region `asia`
- `查战绩 MEME_ ASIA` -> query `MEME_`, region `asia`
- `查战绩 MEME ASIA` -> query `MEME`, region `asia`
- `查战绩 MEME EU` -> query `MEME`, region `eu`
- `查战绩 ROSEHAISY ASIA` -> query `ROSEHAISY`, region `asia`

### Query selection parser

- `查战绩第1个` -> token `1`
- `查战绩 MEME____ ASIA 第1个` -> token `1`
- `查战绩 MEME_ ASIA 第1个` -> token `1`
- `第1个` -> token `1`

### Mock resolver results

- `MEME____` -> canonical search `MEME`, top candidates hydrated
- `MEME____ ASIA` -> only ASIA subset kept in user-visible list
- `MEME_ ASIA` -> only ASIA subset kept in user-visible list
- `MEME ASIA` -> only ASIA subset kept in user-visible list
- active candidates outrank `0 场` candidates

### Unique-query sanity check

- `ROSEHAISY ASIA` mock 下可直接进入 profile reply path，而不是停在候选列表
