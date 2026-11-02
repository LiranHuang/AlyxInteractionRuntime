# P3.1 Join Request Auto-Approval Diagnosis Report - 2026-05-07

## 1. 本轮目标

诊断 QQA 自动审批加群申请未生效的问题，聚焦以下链路：

NapCat -> Bridge -> QQAgent -> join request review / decision -> NapCat approve group request API

目标是判断问题更接近：

- no_event_received
- bridge_not_forwarding
- qqagent_not_routing
- field_extraction_failed
- match_rule_failed
- approve_api_failed
- bot_permission_failed
- insufficient_logs

并在低风险前提下，只修复 join request 自身可确定的解析/可观测性问题。

## 2. 本轮读取文件

- `qq_agent_service/config/config.yaml`
- `qq_agent_service/app/router.py`
- `qq_agent_service/app/server.py`
- `qq_agent_service/app/outbound_service.py`
- `qq_agent_service/app/manager_client.py`
- `qq_agent_service/app/group_registry.py`
- `qq_agent_service/app/acl.py`
- `qq_agent_service/skills/join_request_review.py`
- `qq_agent_service/skills/join_request_admin.py`
- `qq_agent_service/skills/join_card_rename.py`
- `qq_agent_service/skills/join_welcome.py`
- `qq_agent_service/app/audit_logger.py`
- `docs/runtime_call_path.md`
- `docs/config_sources.md`
- `README.md`
- `app/main.py`
- `deploy/systemd/qqagent.service`
- `config/bridge.yaml`
- `qq_agent_service/app/napcat_client.py`
- `qq_agent_service/skills/wotb_stats.py`
- `logs/audit.jsonl`
- `qq_agent_service/logs/qqagent.log`
- `logs/bridge.out`
- `logs/bridge_server.log`

## 3. 日志检查结果

### 3.1 现场样例检索

已搜索：

- `FeliX`
- `ROSEHAISY`
- `hhcv`
- `HHC`
- `join_request`
- `group_request`
- `set_group_add_request`

结果：

- 未在当前 `logs/audit.jsonl`、`qq_agent_service/logs/*` 中找到与现场截图明确对应的 `FeliX / ROSEHAISY / hhcv / 2026-05-07 12:00` 事件
- `journalctl --user -u qqagent.service --since '2026-05-07 11:30:00' --until '2026-05-07 12:30:00'` 返回 `-- No entries --`
- `journalctl --user -u openclaw-message-bridge.service --since '2026-05-07 11:30:00' --until '2026-05-07 12:30:00'` 返回 `-- No entries --`

### 3.2 历史 join request 证据

`logs/audit.jsonl` 中可见历史事件：

- `join_request_received`
- `join_request_parse_started`
- `join_request_approve_response`
- `join_request_approve_failed`

历史失败样例包含：

- `http_status: 200`
- `status: failed`
- `message: No such request`

说明：

- 历史上这条链路曾经收到并处理过 join request
- 但这不是本次现场截图的直接证据

## 4. 是否确认收到 join request event

**未确认。**

对本次 `FeliX / hhcv ROSEHAISY / 12:00` 现场事件，当前没有 live log 证据证明 NapCat 已收到并送入当前可读日志。

## 5. 是否确认 Bridge 转发

**未确认。**

没有本次现场事件对应的 Bridge forwarded 证据。

## 6. 是否确认 QQAgent router / inbound 接收

**未确认本次现场事件。**

但代码路径已确认：

- 当前 systemd 运行入口实际是 `app.main:app`
- `app/main.py` 在 `POST /api/v1/webhooks/napcat` 中处理 `post_type=request`, `request_type=group`, `sub_type=add`
- 该入口会直接调用 `join_request_review.handle_group_add_request(...)`

## 7. 是否确认 join request skill 被触发

**未确认本次现场事件。**

原因同上，没有匹配到本次现场样例的 live log。

## 8. 字段提取逻辑判断

当前 join request 审核代码会按以下顺序读取申请备注：

1. `comment`
2. `answer`
3. `reason`
4. `message`

本轮发现两个明确问题：

### 8.1 旧 parser 对 `hhcv/HHCv` 不兼容

修复前：

- 不会把 `hhcv` 识别为有效分团提示
- `extract_game_id_candidates_from_card(...)` 会给出 `['hhcv', 'ROSEHAISY']`
- 旧逻辑会把第一个 candidate `hhcv` 直接当成 `selected_game_id`

这会导致：

- 分团提示缺失
- 游戏昵称误选
- 后续 WOTB / QQMA 决策质量下降

### 8.2 当前代码存在硬故障

修复前：

- `join_request_review.py` 调用 `wotb_stats._join_wotb_identity_cfg()`
- 但当前 `qq_agent_service/skills/wotb_stats.py` 中不存在该函数

这意味着：

- 只要真实事件打进当前 `join_request_review.py`
- 代码很可能在 parse 后半段直接异常

## 9. 截图样例 `hhcv ROSEHAISY` 的 parser 结果

本轮加入纯函数 `parse_join_request_comment(...)` 后，用 `.venv/bin/python` 做 dry-run，结果如下：

### 输入

- `hhcv ROSEHAISY`
- `HHCv ROSEHAISY`
- `问题：所在分团+游戏昵称\n答案：hhcv ROSEHAISY`
- `问题: 所在分团+游戏昵称\n答案: hhcv ROSEHAISY`
- `答案：HHCv ROSEHAISY`
- `答案：hhcv ROSEHAISY`

### 结果摘要

- `division_hint = HHC-V`
- `game_id_candidates = ['ROSEHAISY']`
- `selected_game_id = ROSEHAISY`
- `parse_success = true`

### 额外观察

- `HHC ROSEHAISY` 当前仍不会自动给出 division success，只会留下 `ROSEHAISY`
- 这次修复只覆盖当前现场焦点 `hhcv/HHCv`，没有盲目扩大解析边界

## 10. 匹配逻辑判断

### 10.1 Feature gate

相关群功能由 `groups.registry.<group_id>.features` 控制。

当前启用了 join request 相关功能的群包括：

- `1072756612`
- `469117293`
- `111840729`
- `894271601`

### 10.2 Core strict group

- `join_request_review.core_strict_groups = ['111840729']`
- 只有 `111840729` 是 core strict group

### 10.3 Managed clan tags

当前合法 managed tags：

- `HHC`
- `HHC-A`
- `HHC-B`
- `HHC-C`
- `HHC-K`
- `HHC-L`
- `HHC-M`
- `HHC-V`
- `HCSR`

### 10.4 对 `hhcv ROSEHAISY` 的理论判断

在 parser 层面修复后：

- `hhcv` 会被归一为 `HHC-V`
- `ROSEHAISY` 会被视为游戏昵称候选

因此，这个样例**不应该再因为 parser 自身失败而被直接卡死**。

但最终是否自动同意，还取决于：

- 实际目标群是否启用了 join_request feature
- 是否 core strict
- `ROSEHAISY` 的 WOTB / QQMA 后续验证结果
- risk flags

所以，修复后该样例的合理状态应是：

- 至少进入**可判定路径**
- 在满足 policy 时进入 `auto_approve`
- 不满足时进入 `manual_review`

## 11. 自动同意 API 调用判断

代码路径已确认：

- NapCat API：`set_group_add_request`
- payload：
  - `flag`
  - `sub_type: add`
  - `approve: true`
  - `reason: ''`

本轮新增：

- `join_request_review_approve_response`
- 会记录 `http_status`, `retcode`, `status`, `message`, `wording`, `has_data`

历史日志说明：

- API 调用路径存在
- 历史上曾出现 `No such request`
- 但没有本次现场事件的 live response 证据

## 12. 根因分类

### 对本次现场事件的诚实结论

**主分类：`insufficient_logs`**

因为当前没有找到 `FeliX / hhcv / ROSEHAISY / 12:00` 对应的 live log，不能诚实断言现场问题最终停在 A、D 还是 E。

### 对当前代码的确定性缺陷判断

本轮已确认两个确定性代码问题：

1. **`field_extraction_failed` / `match_rule_failed` 倾向成立**
   - 修复前 parser 不支持 `hhcv/HHCv` 样式
   - 会把 `hhcv` 错当 `game_id`

2. **更早的代码硬故障实际存在**
   - 修复前 `join_request_review.py` 对缺失 `_join_wotb_identity_cfg()` 有错误依赖
   - 如果事件实际进入当前代码，可能直接异常，中断到达 D/E 前的流程

因此，本轮最稳妥的判断是：

- 现场根因：`insufficient_logs`
- 当前代码已知缺陷：`field_extraction_failed` + pre-approval code fault

## 13. 是否做代码补丁

**是。**

本轮做了低风险、只限 join request 自身的代码补丁。

## 14. 修改了哪些文件

- `qq_agent_service/skills/join_request_review.py`
- `docs/join_request_auto_approval_diagnostics_20260507.md`
- `AI/P3_1_JOIN_REQUEST_AUTO_APPROVAL_DIAGNOSIS_REPORT_20260507.md`

## 15. 代码补丁内容

### `qq_agent_service/skills/join_request_review.py`

新增或修复：

- 本地 `_join_wotb_identity_cfg()`，不再错误依赖 `wotb_stats._join_wotb_identity_cfg()`
- `parse_join_request_comment(...)` 纯 parser
- `答案：...` / `答案: ...` 提取
- `hhcv/HHCv` -> `HHC-V` 解析提示
- 过滤 division/clan token，避免 `hhcv` 被当成 `game_id`
- `join_request_review_comment_normalized` 日志
- `join_request_review_approve_response` 日志

### 安全边界保持不变

- 没有放宽 approve policy
- 没有让无法识别的申请自动通过
- 没有修改 feature gate 语义

## 16. 本轮未修改内容

- 未修改 persistent generate 协议
- 未修改 worker server 通信协议
- 未恢复 CLI fallback
- 未修改 WOTB 权限同步主线
- 未修改 user_profile / affinity 算法
- 未修改 group registry 功能配置语义
- 未扩大自动审批安全边界
- 未清理 archive 历史快照

## 17. 是否做静态检查

**是。**

执行：

```bash
python3 -m py_compile qq_agent_service/skills/join_request_review.py
```

通过，无报错。

## 18. 是否做 runtime 测试

No runtime execution test was performed.
No live join request approval was triggered.
No production join request was approved by this diagnostic step.

## 19. 当前风险

1. **现场事件仍未被 live 证实**
   - 不能证明 NapCat / Bridge 对这条具体 join request 的接收状态

2. **运行入口认知冲突仍存在**
   - 文档多处仍偏向 `qq_agent_service/app/server.py`
   - 实际 systemd 入口是 `app.main:app`
   - 容易误判真正的日志和入口链路

3. **approve API 成功性仍未验证**
   - 历史日志已出现 `No such request`
   - 现场是否仍会出现 flag 生命周期或权限失败，尚未知

## 20. 下一步建议

1. **抓一条真实线上 join request 样本**
   - 重点看是否出现：
     - `join_request_dispatch_started`
     - `join_request_review_received`
     - `join_request_review_comment_normalized`
     - `join_request_review_parse_success`
     - `join_request_review_approve_response`

2. **如果事件已进入但 approve 失败，单独排查 D/E**
   - flag 是否过期
   - `sub_type=add` 是否正确
   - bot 是否有管理员权限
   - NapCat 返回是否仍是 `No such request` 或权限类错误

3. **后续补一轮入口/文档统一**
   - 把“当前 live 入口是 `app.main:app`”这一事实明确进专题文档
   - 避免继续按 `server.py` 误找 join request 现场链路
