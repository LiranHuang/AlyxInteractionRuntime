# WOTB Query Entry Unification - 2026-05-07

## Problem

同一昵称在不同 WOTB 入口上出现了三类不一致：

1. `MEME___` 普通绑定返回 0 场候选，而群名片识别 `MEME` 返回另一套有真实场次的候选。
2. 普通绑定、群名片自动绑定、代绑账号使用了不同的候选生成与补全路径。
3. bot 提示“代绑第1个”，但确认解析器并不真正支持 `代绑第1个` / `替他确认绑定第1个`，导致 pending 候选存在时仍提示“没有这个候选编号”。

本轮只处理 QQAgent 内部 WOTB 查询 / 绑定候选流，不处理 OpenClaw / Telegram / KB 插件问题。

## Screenshot Evidence

现场现象可归纳为：

- `绑定账号 MEME___` 返回：`MEME_ / ASIA / 0 场 / 0.0%` 等低信息候选。
- 随后群名片识别 `MEME` 返回：`Meme_enjoyers / ASIA / 7216 场 / 48.4%` 等另一套候选。
- `代绑账号 @用户 MEME___` 提示“发送 代绑第1个 继续”，但用户回复 `代绑第1个` 后被当成无效编号。

## Current Entry Points

| Entry | Command Example | Code Path | Resolver Used | Candidate Filtering | Candidate Cache | Confirmation Command |
|---|---|---|---|---|---|---|
| 普通绑定 | `绑定账号 MEME___` | `router.py -> wotb_stats.try_handle -> wotb_binding._bind_account` | **现在统一为** `resolve_wotb_account_candidates(...)` | 统一 query 清洗, battle hydrate, ranking | `pending_bindings.json` + `group_id:user_id` | `绑定第1个` / `确认绑定第1个` / `绑定 ASIA` |
| 群名片自动识别绑定 | chat gate 触发后自动提示 | `router.py -> wotb_stats.try_handle -> wotb_binding.suggest_auto_bind_for_unbound` | **现在统一为** `resolve_wotb_account_candidates(...)` | 与普通绑定一致, 只是在文案层加“从群名片识别到...” | `pending_auto_bindings.json` + `group_id:target_user_id` | `确认绑定第1个` / `替他确认绑定第1个` |
| 代绑账号 | `代绑账号 @用户 MEME___` | `router.py -> wotb_stats.try_handle -> wotb_binding._handle_delegate_bind_command` | **现在统一为** `resolve_wotb_account_candidates(...)` | 与普通绑定一致 | **现在统一到** `pending_bindings.json` + `group_id:operator_user_id` + `command_type=proxy_bind` | `代绑第1个` / `替他确认绑定第1个` / `代绑 ASIA` |
| 普通战绩查询 | `查战绩 MEME___` | `router.py -> wotb_stats._query_player -> _query_by_name` | 初始仍经 `resolve_wotb_player(...)` 判断未命中/可查，**多候选排序已改为** `resolve_wotb_account_candidates(...)` | 统一 query 清洗, battle hydrate, ranking | `pending_queries.json` + `group_id:user_id` | `查战绩第1个` / `查战绩 ASIA` |
| 入群申请自动审批 | `答案：hhcv ROSEHAISY` | `join_request_review.parse_join_request_comment(...)` | 不走账户候选 resolver，只做 division/game_id 解析 | 只抽取 division + game_id candidate，不做账户候选排序 | 无账户候选 cache | 不适用 |

## Root Cause

### 1. `MEME___` 与 `MEME` 候选差异的直接根因

旧逻辑里至少有两条不同路径：

- 普通绑定 / 代绑：直接把原始 `MEME___` 喂给 `resolve_wotb_player(...)`
- 群名片自动绑定：先经过群名片候选抽取，`extract_game_id_candidates_from_card(...)` 会把边缘 `_ - . /` 去掉，实际拿去搜的是 `MEME`

因此两个入口根本没有用同一条 query normalization 规则。

### 2. 候选内容不一致的直接根因

旧逻辑里：

- 普通绑定 / 代绑直接展示搜索结果里的 `statistics`
- 群名片自动绑定会对每个候选再走 `_build_profile_bundle(...)`，把 battles / winrate 补全后再展示

所以即使候选账号重叠，展示字段也会一边是 `0 场 / 0.0%`，另一边是有真实场次的结果。

### 3. `代绑第1个` 失败的直接根因

旧逻辑里：

- pending proxy bind 存在于 `pending_delegate_bindings.json`
- 但 `_extract_selection_token(...)` 只会剥掉 `绑定` / `选择` / `选` 等前缀，不会剥掉 `代绑` / `替他确认绑定`
- `代绑第1个` 最终 token 不是 `1`，`_pick_candidate(...)` 命中失败

这就是“bot 明明提示代绑第1个，但 parser 不支持代绑第1个”的根故障。

## Unified Candidate Resolver

本轮新增统一入口：

- `qq_agent_service/skills/wotb_stats.py::resolve_wotb_account_candidates(...)`

语义：

- 输入原始 query
- 先做统一清洗：保留原文，同时生成边缘分隔符去除后的 canonical query
- 用原 query + canonical query 合并搜候选
- 对候选统一补齐 schema
- 对前 5 个候选做 profile hydrate，补 battles / winrate
- 用统一 ranking 规则排序

当前已接入：

- 普通绑定
- 群名片自动绑定
- 代绑账号
- 普通战绩查询的多候选排序/展示

## Candidate Schema

本轮没有强推 dataclass，采用轻量统一 dict，核心字段固定为：

- `nickname`
- `account_id`
- `player_id`
- `region`
- `server`
- `battles`
- `winrate`
- `statistics.battles`
- `statistics.winrate`
- `source`
- `match_type`
- `normalized_query`
- `score`
- `rank`

同时保留老字段兼容下游 formatter / finalize path，例如：

- `canonical_nickname`
- `display_nickname`
- `_id`

## Candidate Ranking / Filtering Contract

当前统一规则为：

1. 强 raw exact 命中优先
2. `battle_count > 0` 优先于同等低信息候选
3. 区服偏好优先，未指定区服时 ASIA 轻微优先
4. normalized similarity 参与排序
5. battle count 用作尾部细排

解释：

- 0 场候选不再因为“名字更像”就稳定压过明显更可信的活跃候选
- 但 raw exact 强命中仍然保留最高优先权，不会被完全抹掉

## Candidate Cache Contract

### 普通绑定 / 代绑 统一 pending contract

本轮把普通绑定与代绑的多候选确认统一到同一套 bind pending 机制：

- 文件：`pending_bindings.json`
- key：`group_id:user_id`，其中 `user_id` 是发起人 / operator
- 额外 metadata：
  - `operator_user_id`
  - `target_user_id`
  - `target_display_name`
  - `command_type` = `self_bind | proxy_bind`
  - `allow_replace`
  - `bypass_daily_limit`

### auto-bind 仍单独保留

群名片 chat gate 的 auto-bind 仍使用 `pending_auto_bindings.json`，因为它本来就带“从群名片识别到...”的独立确认语义。

## Confirmation Command Parser

本轮修复后，统一支持：

- `绑定第1个`
- `确认绑定第1个`
- `代绑第1个`
- `代绑第 1 个`
- `代绑第１个`
- `代绑第1个。`
- `替他确认绑定第1个`
- `绑定 ASIA`
- `代绑 ASIA`

修复点：

- `wotb_pending.extract_selection_token(...)` 现在会剥掉 `代绑` / `确认绑定` / `替他确认绑定` / `确认给他绑定` 等前缀
- 支持全角数字与尾随中文标点
- `wotb_stats._looks_like_bind_selection(...)` 已与提示语保持一致

## Formatter Contract

本轮新增统一 formatter wrapper：

- `format_bind_candidate_reply(...)`

普通绑定与代绑现在共用同一套候选列表字段格式：

- `1. nickname / REGION / battles 场 / winrate%`

差异仅保留在确认文案：

- 普通绑定：`绑定第1个` / `绑定 ASIA`
- 代绑：`代绑第1个` / `代绑 ASIA`

## Safety Boundaries

本轮没有做以下事情：

- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步主线
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置语义
- 未扩大自动绑定/代绑安全边界
- 未修改 QQManagerAgent 项目文件
- 未恢复 KB 主链
- 未处理 `qqmanager-kb-native` warning
- 未真实写入用户绑定状态作为测试

同时明确：

- `QQManagerAgent` knowledge base 已归档/禁用，不是这次 bug 的组成部分
- `qqmanager-kb-native missing knowledge_base` warning 与本次候选/代绑问题无关

## Test / Dry-run Cases

本轮做的是本地 dry-run，不触发真实 QQ 消息或真实绑定写入。

### Parser dry-run

已验证：

- `确认绑定第1个` -> token `1`
- `代绑第1个` -> token `1`
- `代绑第 1 个` -> token `1`
- `代绑第１个` -> token `1`
- `替他确认绑定第1个` -> token `1`
- `代绑第1个。` -> token `1`

### Pending context dry-run

已验证 `pending_bindings.json` 中可安全存取：

- `operator_user_id`
- `target_user_id`
- `command_type=proxy_bind`
- `allow_replace`
- `bypass_daily_limit`

### Candidate resolver mock dry-run

用 mock 数据验证：

- `MEME___` 与 `MEME` 会先被拉到同一个 canonical query `meme`
- 活跃候选会排到 0 场低信息候选前面
- 0 场 `MEME_` 没被粗暴删除，只是降到后位
- `ROSEHAISY` raw exact 仍保持强优先级

## Follow-up

最值得继续的后续项：

1. 把 `resolve_wotb_query_target(...)` / generic query player detection 也切到统一候选 resolver，彻底消除查询入口残余差异。
2. 如果需要更强 observability，可给 unified resolver 增加 `query_raw / query_canonical / hydrate_source / ranking_reason` 结构化日志聚合。
3. 等拿到一次真实 post-patch 现场消息后，再核对 live log 是否按预期产出 bind pending / proxy bind confirm 事件。
## P3.4 Stats Query Resolver Closure

- stats query path issue
  - `查战绩` 的 explicit query 虽已在 P3.2 接入 unified resolver，但 formatter 和 region disambiguation 仍残留旧行为，导致用户带了 `ASIA` 之后还会继续收到“请带服务器查询”。
- region disambiguation issue
  - `preferred_region` 在 unified resolver 中原本只参与排序，不足以收敛 user-visible candidate list；P3.4 增加了 region 子集过滤，并把 query selection follow-up 扩展到 `查战绩 MEME____ ASIA 第1个` 这类真实提示语。
- fix summary
  - stats query 现在以 `resolve_wotb_account_candidates(...)` 为主路径，带 region 时展示 hydrated 的 region-filtered candidates；generic player detection 的 candidate source 也切到 unified resolver wrapper；detail-stats 的 nickname -> player_id 补全也复用了统一 resolver。
- remaining risks
  - chat gate 和 compare path 仍保留 `_search_candidates(...)` 作为非候选展示型 low-level lookup，因此 `_search_candidates(...)` 还没有从整个文件中彻底消失，但 stats query / generic player detection 的用户可见多候选展示已不再直接依赖 raw `_search_candidates(...)`。
