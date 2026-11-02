# Join Request Auto-Approval Diagnostics - 2026-05-07

## Problem

QQA 自动审批加群申请未生效。现场截图样例：

- 用户：FeliX
- 来源：通过群搜索申请加入群
- 问题：所在分团+游戏昵称
- 答案：`hhcv ROSEHAISY`
- 时间：2026-05-07 12:00（用户口述时间）

本轮目标不是盲改审批逻辑，而是判断问题更接近：

- 没收到事件
- 收到了但字段提取失败
- 字段提取成功但匹配失败
- 匹配成功但 approve API 失败
- API 调用后被 NapCat / QQ 拒绝或权限不足

## Expected Event Path

NapCat -> Bridge -> QQAgent (`app.main:app`, `POST /api/v1/webhooks/napcat`) -> `join_request_review.handle_group_add_request(...)` -> parser -> match / review decision -> NapCat `set_group_add_request`

## Screenshot Case

- Question: 所在分团+游戏昵称
- Answer: `hhcv ROSEHAISY`

## Diagnostic Decision Tree

| Step | Check | Evidence | Result |
|---|---|---|---|
| 1 | 当前运行入口是否真是 `server.py` | `deploy/systemd/qqagent.service` 的 `ExecStart` 实际是 `uvicorn app.main:app --port 18910` | 当前 live entrypoint 更接近 `app.main:app`，不是文档声称的 `qq_agent_service/app/server.py` |
| 2 | join request 入口是否存在 | `app/main.py` 对 `post_type=request`, `request_type=group`, `sub_type=add` 直接分发到 `join_request_review.handle_group_add_request(...)` | 是 |
| 3 | 现场样例是否在当前日志中可见 | `logs/audit.jsonl`、`qq_agent_service/logs/*`、`journalctl` 中未找到 `FeliX` / `ROSEHAISY` / `hhcv` / 2026-05-07 12:00 对应 join request 证据 | 未确认收到现场事件 |
| 4 | 历史上 join request 链是否曾触发过 | `logs/audit.jsonl` 可见历史 `join_request_received` / `join_request_approve_response` / `No such request` | 历史上触发过，但不是本次现场证据 |
| 5 | 当前字段提取是否兼容 `答案：hhcv ROSEHAISY` | 修复前 parser 不识别 `hhcv/HHCv` 为分团提示，且会把 `hhcv` 当成首个 game_id candidate | 有缺陷 |
| 6 | 当前代码是否还有更早硬故障 | `join_request_review.py` 之前调用 `wotb_stats._join_wotb_identity_cfg()`，但该函数在当前 `wotb_stats.py` 不存在 | 有硬故障，收到事件后可能直接异常 |
| 7 | approve API 路径是否存在 | `join_request_review.py` 调用 NapCat `/set_group_add_request`；历史日志出现 `No such request` 返回 | API 路径存在，但本次现场未确认是否实际调用 |

## Field Extraction Contract

当前 join request 审核代码在 `qq_agent_service/skills/join_request_review.py` 中按以下顺序取申请备注：

1. `comment`
2. `answer`
3. `reason`
4. `message`

本轮补充了最小归一化：

- 去除首尾空白
- 全角空格转半角空格
- 兼容 `答案:` / `答案：`
- 如果存在“问题/答案”格式，优先抽取最后一个 `答案:` 后的内容
- 对 `hhcv` / `HHCv` 这类紧凑 tag 形式做安全归一，只用于解析提示，不直接扩大 approve 安全边界
- 从 candidate 列表中过滤掉分团/军团 tag 本身，避免把 `hhcv` 错当作游戏昵称

本轮 dry-run 结果：

- `hhcv ROSEHAISY` -> `division_hint=HHC-V`, `selected_game_id=ROSEHAISY`
- `HHCv ROSEHAISY` -> `division_hint=HHC-V`, `selected_game_id=ROSEHAISY`
- `问题：所在分团+游戏昵称\n答案：hhcv ROSEHAISY` -> `division_hint=HHC-V`, `selected_game_id=ROSEHAISY`
- `答案：hhcv ROSEHAISY` -> `division_hint=HHC-V`, `selected_game_id=ROSEHAISY`

## Match Rules

### Feature gate

join request 自动审批首先受群功能开关约束：

- `groups.registry.<group_id>.features.join_request_auto_approve`
- `groups.registry.<group_id>.features.join_request_review`

当前配置中以下群启用了相关能力：

- `1072756612`
- `469117293`
- `111840729`
- `894271601`

### Core vs non-core

- `join_request_review.core_strict_groups = ['111840729']`
- 只有 `111840729` 是 core strict group
- `469117293`、`1072756612`、`894271601` 属于 non-core path

### Managed clan tags

来自 `wotb_identity.managed_clan_tags`：

- `HHC`
- `HHC-A`
- `HHC-B`
- `HHC-C`
- `HHC-K`
- `HHC-L`
- `HHC-M`
- `HHC-V`
- `HCSR`

本轮没有把 `hhcv` 直接加入 managed_clan_tags；而是只在 parser 中将其安全归一为 `HHC-V` 提示形式。

### Approval decision summary

- core strict group：要求更严格，通常要求分团 + game_id + WOTB 验证 + QQMA 高置信建议
- non-core group：允许 QQMA assisted approve，但仍受置信度和 risk flags 约束
- 无法识别时默认 `manual_review`，不会扩大自动同意范围

### Theoretical outcome for `hhcv ROSEHAISY`

如果：

- 事件确实送达 QQAgent
- 目标群 feature 已开启
- `ROSEHAISY` 能通过后续验证或 QQMA 给出足够高置信建议

则该样例在 parser 层面**应进入可自动审批候选**，而不应该因为 `hhcv` 解析失败直接掉进人工审核。

如果后续 WOTB / QQMA / policy 不满足条件，仍可能进入 `manual_review`。本轮修复不改变这一安全边界。

## Approve API Contract

当前 approve 调用路径：

- NapCat API: `set_group_add_request`
- payload:
  - `flag`
  - `sub_type: add`
  - `approve: true`
  - `reason: ''`

本轮补充了最小响应日志：

- `join_request_review_approve_response`
- 记录 `http_status`, `retcode`, `status`, `message`, `wording`, `has_data`

历史日志说明：

- 过去曾出现 `http_status=200` 但 `status=failed`, `message=No such request`
- 这说明“API 被调”与“审批成功”是两回事

## Known Failure Modes

1. **运行入口认知冲突**
   - 文档多处仍写 `qq_agent_service/app/server.py`
   - 但当前 systemd 实际运行 `app.main:app`
   - 这会误导日志定位和入口判断

2. **现场事件缺少直接证据**
   - 本次 `FeliX / hhcv / ROSEHAISY / 12:00` 未在当前可读日志中命中
   - 所以不能诚实断言 A / D / E 已被 live 证伪

3. **旧 parser 无法处理 `hhcv/HHCv`**
   - 之前无法把 `hhcv` 识别成有效分团提示
   - 还会把 `hhcv` 错当成首个游戏昵称候选

4. **代码硬故障**
   - `join_request_review.py` 曾引用当前 `wotb_stats.py` 中不存在的 `_join_wotb_identity_cfg()`
   - 如果真实事件打到这段代码，可能在解析后半段直接异常

5. **Approve API 仍可能失败**
   - 历史日志已证明存在 `No such request` 场景
   - 即使 parser 修好，也不能自动推出生产审批必然成功

6. **权限 / 平台拒绝仍未排除**
   - 本轮没有 live approve 测试
   - 因此不能排除 bot 权限、flag 生命周期、NapCat/QQ 平台返回失败

## Recommended Fix

本轮已落地的最小低风险修复：

1. 修复 `join_request_review.py` 对缺失 `_join_wotb_identity_cfg()` 的错误依赖
2. 新增纯 parser：`parse_join_request_comment(...)`
3. 支持 `答案：...` / `答案: ...` 提取
4. 支持 `hhcv` / `HHCv` -> `HHC-V` 解析提示
5. 过滤掉分团 token，避免把 `hhcv` 当作 `game_id`
6. 新增 `join_request_review_comment_normalized` 日志
7. 新增 `join_request_review_approve_response` 日志

推荐下一步：

1. 在线上再次捕获一条真实 join request，确认是否进入 `join_request_dispatch_started` / `join_request_review_received`
2. 如果进入了，再看是否落到 `manual_review`、异常，还是 `approve_response`
3. 如果出现 `approve_response` 失败，再单独排查 flag 生命周期、NapCat 返回和 bot 管理员权限
