# P3.2 WOTB Query Entry Unification Report - 2026-05-07

## 1. 本轮目标

修复 WOTB / 数据查询入口不统一导致的：

- 候选结果不一致
- 普通绑定 / 群名片绑定 / 代绑账号的候选上下文不一致
- `代绑第1个` 无法命中候选编号

## 2. 本轮读取文件

已读取或复查的关键文件：

- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/wotb_binding.py`
- `qq_agent_service/app/config_service.py`
- `qq_agent_service/app/wotb_resolver.py`
- `qq_agent_service/app/wotb_pending.py`
- `qq_agent_service/app/wotb_formatter.py`
- `qq_agent_service/skills/wotb_stats.py`
- `qq_agent_service/skills/tank_stats.py`
- `qq_agent_service/skills/join_request_review.py`
- `qq_agent_service/skills/join_request_admin.py`
- `qq_agent_service/app/group_registry.py`
- `qq_agent_service/app/acl.py`
- `qq_agent_service/app/audit_logger.py`
- `qq_agent_service/app/wotb_blitzstars_client.py`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `AI/P2_13_EXTERNAL_DEPENDENCY_ROOT_BOUNDARY_REPORT_20260507.md`

## 3. 当前入口列表

### 普通绑定

- 命令：`绑定账号 MEME___`
- 路径：`router.py -> wotb_stats.try_handle -> wotb_binding._bind_account`
- 本轮后 resolver：`resolve_wotb_account_candidates(...)`
- pending：`pending_bindings.json`
- 确认：`绑定第1个` / `确认绑定第1个` / `绑定 ASIA`

### 群名片自动识别绑定

- 入口：chat gate 未绑定用户触发
- 路径：`router.py -> wotb_stats.try_handle -> wotb_binding.suggest_auto_bind_for_unbound`
- 本轮后 resolver：`resolve_wotb_account_candidates(...)`
- pending：`pending_auto_bindings.json`
- 确认：`确认绑定第1个` / `替他确认绑定第1个`

### 代绑账号

- 命令：`代绑账号 @用户 MEME___`
- 路径：`router.py -> wotb_stats.try_handle -> wotb_binding._handle_delegate_bind_command`
- 本轮后 resolver：`resolve_wotb_account_candidates(...)`
- pending：**已统一到** `pending_bindings.json`
- 确认：`代绑第1个` / `替他确认绑定第1个` / `代绑 ASIA`

### 普通战绩查询

- 命令：`查战绩 昵称`
- 路径：`router.py -> wotb_stats._query_player -> _query_by_name`
- 当前状态：未命中判断仍用 `resolve_wotb_player(...)`，多候选排序/展示已切到 `resolve_wotb_account_candidates(...)`
- pending：`pending_queries.json`
- 确认：`查战绩第1个` / `查战绩 ASIA`

### 入群申请自动审批

- 入口：`答案：hhcv ROSEHAISY`
- 路径：`join_request_review.parse_join_request_comment(...)`
- 说明：这里只做 division/game_id 解析，不进入账户候选 resolver

## 4. MEME___ / MEME 候选差异根因

根因分两层：

### A. query normalization 不一致

旧逻辑：

- 普通绑定 / 代绑：直接查 `MEME___`
- 群名片：先清洗边缘符号，再查 `MEME`

所以两个入口根本不是在查同一个 query。

### B. candidate hydrate 不一致

旧逻辑：

- 普通绑定 / 代绑：直接展示搜索返回候选，很多只有空 `statistics`
- 群名片绑定：对候选额外跑 `_build_profile_bundle(...)`，把 battles / winrate 补齐后再展示

所以即使账号重叠，展示结果也会一边是 `0 场 / 0.0%`，另一边是有真实场次。

## 5. 是否存在多个 resolver

存在，且这正是本轮问题的主因之一。

旧状态至少有：

1. `resolve_wotb_player(...)`
2. `_search_candidates(...)`（只是前者的包装）
3. 群名片绑定内部单独的 candidate hydrate + summary path
4. 代绑单独 pending / confirm 路径

本轮后：

- 普通绑定 / 群名片绑定 / 代绑账号 已统一到 `resolve_wotb_account_candidates(...)`
- 普通战绩查询的多候选展示也已切到同一 resolver
- generic query target detection 仍有残余旧 path，留作后续项

## 6. 是否存在多个 formatter

存在过多层文案路径，但本轮已把 bind/proxy bind 的候选展示统一到同一个 wrapper：

- `format_bind_candidate_reply(...)`

统一字段格式为：

- `1. nickname / REGION / battles 场 / winrate%`

差异只保留在确认提示词本身：

- `绑定第1个`
- `代绑第1个`

## 7. 是否存在多个 candidate cache key 逻辑

旧状态存在：

- 普通绑定：`pending_bindings.json`
- 代绑：`pending_delegate_bindings.json`
- auto-bind：`pending_auto_bindings.json`

其中代绑与普通绑定不是同一套 pending contract。

本轮后：

- 普通绑定 + 代绑：统一到 `pending_bindings.json`
- key 仍是 `group_id:user_id`，其中 `user_id` 为发起人/operator
- 通过 metadata 区分：
  - `operator_user_id`
  - `target_user_id`
  - `command_type=self_bind|proxy_bind`

auto-bind 仍保留独立 pending，因为它是 chat gate 专用确认流。

## 8. 代绑第1个失败根因

直接根因：

- `_extract_selection_token(...)` 不支持 `代绑` / `替他确认绑定` 前缀
- `代绑第1个` 无法解析成 token `1`
- `_pick_candidate(...)` 拿不到合法 index
- 因此明明有 pending，仍返回“没有这个候选编号”

本轮已修复：

- 支持 `代绑第1个`
- 支持 `代绑第 1 个`
- 支持 `代绑第１个`
- 支持 `代绑第1个。`
- 支持 `替他确认绑定第1个`

## 9. 本轮修复内容

### 代码修复

1. 新增统一 resolver：`resolve_wotb_account_candidates(...)`
2. 统一 query 清洗：保留原 query，同时追加 canonical query（去掉边缘 `_ - . /`）
3. 统一 candidate schema：补齐 `nickname/account_id/region/battles/winrate/source/match_type/normalized_query/score/rank`
4. 统一 candidate ranking：raw exact -> active candidates -> region preference -> normalized similarity -> battles
5. 普通绑定改接入统一 resolver
6. 群名片自动绑定改接入统一 resolver
7. 代绑账号改接入统一 resolver
8. 普通战绩查询的多候选排序/展示改接入统一 resolver
9. 代绑 pending 从独立 `pending_delegate_bindings.json` 迁到通用 bind pending contract
10. 修复选择解析器，支持 `代绑第1个` 等真实提示语
11. 统一 bind/proxy bind 候选列表 formatter
12. 保留 legacy delegate pending 兼容读取，避免现场旧 pending 瞬断

## 10. 修改文件

- `qq_agent_service/skills/wotb_stats.py`
- `qq_agent_service/app/wotb_binding.py`
- `qq_agent_service/app/wotb_pending.py`
- `docs/wotb_query_entry_unification_20260507.md`
- `AI/P3_2_WOTB_QUERY_ENTRY_UNIFICATION_REPORT_20260507.md`

## 11. dry-run / parser test 结果

### parser dry-run

已本地验证：

- `确认绑定第1个` -> token `1`
- `代绑第1个` -> token `1`
- `代绑第 1 个` -> token `1`
- `代绑第１个` -> token `1`
- `替他确认绑定第1个` -> token `1`
- `代绑第1个。` -> token `1`

### candidate cache dry-run

已用临时文件验证 `pending_bindings.json` 可正常存取：

- `operator_user_id`
- `target_user_id`
- `command_type=proxy_bind`
- `allow_replace`
- `bypass_daily_limit`

### candidate resolver mock dry-run

已用 mock 数据验证：

- `MEME___` 会被 canonical 到 `meme`
- 活跃候选会排到 0 场候选前面
- `MEME_` 0 场候选仍保留，但不再压在最前
- `ROSEHAISY` raw exact 仍保留强优先级

## 12. 是否做真实 runtime 测试

No live runtime test was performed.
No real QQ message was sent by this diagnostic step.
No real WOTB binding was written by test code.

## 13. 是否真实修改用户绑定状态

否。

No real WOTB binding was written by test code.

## 14. 安全边界

本轮未修改内容：

- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步主线
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置语义
- 未扩大自动绑定/代绑安全边界
- 未修改 QQManagerAgent 项目文件
- 未恢复 KB 主链
- 未处理 qqmanager-kb-native warning
- 未真实写入用户绑定状态作为测试

补充说明：

- KB archived/disabled is not part of this bug.
- `qqmanager-kb-native` missing `knowledge_base` warning is unrelated.

## 15. 当前风险

1. generic query target detection 仍有残余旧 `_search_candidates(...)` path，尚未完全全链统一。
2. 当前 ranking 更偏向“有实绩的候选优先”，和旧的“名字像就排前面”不同，现场若依赖旧顺序需要适应。
3. 本轮是静态补丁 + 本地 dry-run，没有 live QQ runtime 证据，不能声称线上已完全闭环成功。
4. 代绑 legacy pending 虽有兼容读取，但仍建议尽快观察一次真实 post-patch 现场消息。

## 16. 下一步建议

1. 抓一条真实 post-patch `绑定账号 MEME___` / `代绑账号 ...` 日志，确认 live pending / confirm / finalize 事件都走新 contract。
2. 把 generic player detection / ambiguous query path 也切到统一 resolver，彻底收口所有玩家候选入口。
3. 如需更稳定的候选顺序，可在真实数据基础上微调 `score` 权重，而不是再拆出第二套 resolver。
