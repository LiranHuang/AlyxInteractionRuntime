# P3.4 WOTB Stats Query Resolver Closure Report - 2026-05-07

## 1. 本轮目标

收口 WOTB stats query / generic player detection / ambiguous stats candidate display，使：

- `查战绩 MEME____`
- `查战绩 MEME____ ASIA`
- `查战绩 MEME_ ASIA`

不再落回旧式 `0 场 / 0.0%` 多候选列表和无效“请带服务器查询”。

## 2. 本轮读取文件

- `qq_agent_service/skills/wotb_stats.py`
- `qq_agent_service/app/wotb_binding.py`
- `qq_agent_service/app/wotb_pending.py`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/blitzkit_tank_resolver.py`
- `qq_agent_service/app/blitzkit_tank_formatter.py`
- `qq_agent_service/app/local_tank_db.py`
- `qq_agent_service/config/config.yaml`
- `docs/wotb_query_entry_unification_20260507.md`
- `AI/P3_2_WOTB_QUERY_ENTRY_UNIFICATION_REPORT_20260507.md`

并额外检查了：

- `qq_agent_service/app/wotb_formatter.py`
- `qq_agent_service/app/wotb_resolver.py`
- `qq_agent_service/logs/qqagent.log`
- `qq_agent_service/state/conversation_state.json`

## 3. 现场截图现象

现场表现为：

- `查战绩 MEME____`
- `查战绩 MEME____ ASIA`
- `查战绩 MEME_ ASIA`

都继续返回：

- `找到多个 ... 账号喵，请带服务器查询：`
- 候选行里 battles/winrate 仍是 `0 场 / 0.0%`

这说明 stats query 的 user-visible multi-candidate display 仍未真正闭环到 unified resolver + hydrate。

## 4. stats query 当前路径

当前显式 stats query 路径已经确认：

- `try_handle(...)`
- `QUERY_PREFIXES` 命中
- `_query_player(...)`
- `_parse_server_and_name(...)`
- `_query_by_name(...)`
- `resolve_wotb_account_candidates(...)`
- 若唯一候选，`_query_profile_by_candidate(...)`
- 若多候选，`_store_pending_entry('query', ...)` + `_query_candidate_reply(...)`

本轮还确认了：

- generic `查 ...` 的 player/clan target detection 之前仍经 `resolve_wotb_query_target(... search_candidates_fn=_search_candidates)`
- 这会保留旧 raw candidate source 作为 target detection 的 player source

## 5. `查战绩 MEME____` 解析结果

dry-run parser 结果：

- query: `MEME____`
- preferred_region: `None`

mock unified resolver 结果：

- canonical search 会补查 `MEME`
- top candidates 按 hydrated stats 排序
- user-visible reply 变为 hydrated multi-candidate list
- 在未指定 region 时，仍会提示用户带服务器查询

## 6. `查战绩 MEME____ ASIA` 解析结果

dry-run parser 结果：

- query: `MEME____`
- preferred_region: `asia`

本轮后行为：

- region 不进入 nickname query
- unified resolver 会优先过滤到 ASIA 子集
- 若 ASIA 仍多候选，则显示 hydrated ASIA candidates
- 回复不再机械写“请带服务器查询”，而是改成：
  - `ASIA 仍有多个 MEME____ 候选喵：...`
  - `请回复“查战绩第1个”继续，或发送“查战绩 MEME____ ASIA 第1个”。`

## 7. `查战绩 MEME_ ASIA` 解析结果

dry-run parser 结果：

- query: `MEME_`
- preferred_region: `asia`

本轮后行为：

- 只显示 ASIA region subset
- 候选列表改为 hydrated multi-candidate display
- 支持 follow-up：
  - `查战绩第1个`
  - `查战绩 MEME_ ASIA 第1个`

## 8. MEME____ / MEME_ / MEME canonicalization 判断

当前统一策略：

- `MEME____` -> canonical search key `MEME`
- `MEME___` -> canonical search key `MEME`
- `MEME_` -> canonical search key `MEME`
- `MEME` -> canonical search key `MEME`

关键点：

- 只清理首尾 `_ - . /`，不清理中间下划线
- 因此：
  - `MEMES_ARE_FUNNY` 不会被错误压成 `MEMESAREFUNNY`
  - `meme_meni` 不会被错误压成 `mememeni`
- 展示时继续保留用户原始 query，例如 `MEME____`，不把 user-visible prompt 硬改成半截 `MEME_`

## 9. region parser 判断

已确认 `_parse_server_and_name(...)` 能正确识别：

- `ASIA / asia / 亚服`
- `EU / eu / 欧服`
- `NA / na / 美服`

并且：

- `查战绩 MEME____ ASIA` -> query `MEME____`, server `asia`
- `查战绩 MEME_ ASIA` -> query `MEME_`, server `asia`
- region 不会进入 nickname query

## 10. 是否仍存在旧 `_search_candidates(...)` 用户可见路径

### 对 stats query / generic player detection 的 user-visible candidate display

- 已不再直接依赖 raw `_search_candidates(...)`
- 已改为 unified resolver + hydration

### 仍残留的 low-level `_search_candidates(...)` 使用

- chat gate 群名片身份校验的内部 lookup
- compare path 的 nickname subject lookup

这些残余路径当前不是本轮主修的 stats multi-candidate display，但说明 `_search_candidates(...)` 在整个文件里还未完全消失。

## 11. 本轮修复内容

1. `resolve_wotb_account_candidates(...)`
   - 修正 raw query / canonical query 的职责分离
   - 新增 preferred-region 子集过滤
   - hydrate 异常改为结构化日志，不再静默失败
2. `_query_candidate_reply(...)`
   - 改成 stats-query 自己的 region-aware formatter
   - region 未指定：继续提示 `查战绩 X ASIA`
   - region 已指定：改提示 `查战绩第1个` / `查战绩 X ASIA 第1个`
3. `_looks_like_query_selection(...)`
   - 支持完整 follow-up 形式，如 `查战绩 MEME____ ASIA 第1个`
4. `wotb_pending.extract_selection_token(...)`
   - 支持从完整 query follow-up 中抓取尾部 `第N个`
5. `_query_by_name(...)`
   - 改为 unified resolver 主路径
   - 只有 unified resolver 返回空时才回看 raw `resolve_reason`
   - 带 region 时不再重复“请带服务器查询”
6. `resolve_wotb_query_target(...)`
   - generic player detection 的 player candidate source 改为 unified resolver wrapper
7. `_handle_detail_stats(...)`
   - nickname -> player_id 补全改走 unified resolver

## 12. 修改文件

- `qq_agent_service/skills/wotb_stats.py`
- `qq_agent_service/app/wotb_pending.py`
- `docs/wotb_stats_query_resolver_closure_20260507.md`
- `docs/wotb_query_entry_unification_20260507.md`
- `AI/P3_4_WOTB_STATS_QUERY_RESOLVER_CLOSURE_REPORT_20260507.md`

## 13. dry-run 结果

### parser

- `MEME____` -> query `MEME____`, server `None`
- `MEME____ ASIA` -> query `MEME____`, server `asia`
- `MEME_ ASIA` -> query `MEME_`, server `asia`
- `MEME ASIA` -> query `MEME`, server `asia`
- `MEME EU` -> query `MEME`, server `eu`
- `ROSEHAISY ASIA` -> query `ROSEHAISY`, server `asia`

### query selection parser

- `查战绩第1个` -> token `1`
- `查战绩 MEME____ ASIA 第1个` -> token `1`
- `查战绩 MEME_ ASIA 第1个` -> token `1`
- `第1个` -> token `1`

### mocked unified resolver / stats path

- `MEME____` -> top candidates hydrated, active candidates outrank `0 场`
- `MEME____ ASIA` -> only ASIA subset remains in user-visible list
- `MEME_ ASIA` -> only ASIA subset remains in user-visible list
- `MEME ASIA` -> only ASIA subset remains in user-visible list
- `ROSEHAISY ASIA` mock 下可直进 profile reply path

## 14. 是否做真实 runtime 测试

No live runtime test was performed.
No real QQ message was sent by this step.
No real WOTB binding was written by test code.
This step used dry-run/parser/mock/local validation only.

## 15. 是否发送真实 QQ 消息

否。

## 16. 是否真实写入 binding

否。

No real WOTB binding was written by test code.

## 17. 安全边界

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

## 18. 当前风险

1. compare path 仍保留 raw `_search_candidates(...)` 作为 low-level lookup，尚未统一到 hydrated resolver。
2. chat gate 群名片身份校验仍使用 `_search_candidates(...)` 做内部只读 lookup。
3. 本轮没有 live QQ runtime 验证，不能声称线上已完全闭环成功。
4. auto-select 规则目前较保守，只有明显唯一高置信候选才会自动进入 profile query。

## 19. 下一步建议

1. 抓一条真实 post-patch `查战绩 MEME____ ASIA` / `查战绩第1个` 现场日志，验证 hydrated candidates 与 query pending selection 的 live 行为。
2. 如果 compare path 也要完全统一，再把 `_load_compare_subject(...)` 的 nickname lookup 切到 unified resolver。
3. 如果需要更强 observability，继续补 `region_filter_applied / hydrate_failed / auto_selected` 结构化日志字段。
