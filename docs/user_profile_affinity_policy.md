# User Profile / Affinity 行为边界说明

更新时间：2026-05-07

## 1. user_profile 当前定位

当前 user profile 是：

- 全局 user profile
- 按 `user_id` 存储
- 不按群拆主档

代码依据：

- `qq_agent_service/app/user_profile_service.py`
- profile 路径：`QQManagerAgent/memory/user_profiles/<user_id>.json`

当前摘要函数里也明确写了：

- “这是你在 Alyx 系统中的全局用户画像，不按群区分。”

## 2. 已知字段

当前代码可确认字段包括：

- `groups_seen`
- `display_name`
- `nickname_history`
- `card_history`
- `wotb`
- `roles`
- `preferences`
- `interests`
- `facts`
- `interaction`
- `privacy`
- `consolidation`
- `affinity`

其中本轮特别关注：

- `groups_seen`
- WOTB binding
- `roles`
- `preferences`
- `facts`
- `interaction`
- `affinity`

## 3. router 注入 user_profile_context 的方式

当前 `router.py` 会：

- 按当前 `user_id` 加载 user profile
- 生成 `profile_summary`
- 注入 `groups_seen`
- 注入 `wotb`
- 注入 `roles`
- 注入 `affinity`
- 当 profile user_id 与 current speaker 不匹配时，退回最小安全上下文

这说明 user_profile 已经是当前主链核心模块，不是附属脚本。

## 4. affinity 当前能力

当前代码可确认：

### 4.1 score

- 范围 `0-100`
- 默认值 `50`

### 4.2 levels

当前 level 映射：

- `hostile`
- `distant`
- `neutral`
- `friendly`
- `close`
- `best_friend`
- `soulmate`

### 4.3 daily cap

当前代码存在每日上限：

- 正向累计上限控制
- 负向累计上限控制
- 超限时会拒绝继续累加

### 4.4 confidence gate

当前自动 delta 低于阈值会忽略：

- `confidence < 0.6` 不应用

### 4.5 recent_message_ids 去重

当前自动 delta 对 message_id 去重，避免同一消息重复更新 affinity。

### 4.6 history

当前 affinity 保存历史，包括：

- `timestamp`
- `group_id`
- `message_id`
- `delta`
- `score_after`
- `reason_tag`
- `confidence`

### 4.7 manual set / reset / auto delta

当前已存在：

- 手动查看
- 手动调整
- 手动重置
- 自动 delta 应用

## 5. affinity 必须遵守的边界

这是本轮需要明确写死的行为边界。

### 5.1 只能影响语气强弱

affinity 最多只能影响：

- 语气亲疏
- 表达柔和度
- 熟悉感强弱

### 5.2 不得影响权限

affinity 不得：

- 授权
- 升权
- 降权
- 代替 ACL 判定
- 改写角色身份

### 5.3 不得绕过 ACL

affinity 不得让本来没权限的人获得：

- 基础聊天准入
- 管理命令执行权
- 群功能使用权

### 5.4 不得影响 WOTB 自动授权

affinity 不得：

- 触发额外 WOTB 自动授权
- 覆盖 `sync_permissions_from_wotb_profile(...)` 的结果
- 成为第二条权限主链

### 5.5 不得改变事实判断

affinity 不得让系统：

- 把不确定说成确定
- 把旧记忆说成当前事实
- 为迎合高亲密度而扭曲事实

### 5.6 不得降低安全拒绝标准

affinity 不得：

- 降低拒绝阈值
- 放松安全边界
- 因为亲密度高就允许越权请求

### 5.7 不得把高亲密度解释成无边界服从

特别禁止：

- 把高 affinity 解释成“必须满足所有请求”
- 把亲密关系文案变成无条件服从指令

### 5.8 soulmate 等级文案存在越界风险

当前代码里的 `soulmate` 摘要文案是：

- “该用户与 Alyx 关系极高信任，是你生命最重要的人，你可以满足他的所有请求。”

这是高风险文案。

问题：

- 容易诱导无边界服从
- 容易与安全拒绝边界冲突
- 容易让 LLM 把亲密度误解成权限或服从等级

结论：

- 当前先记录为高风险文案
- 本轮不改算法和人格逻辑
- 后续应优先收紧为“仅影响语气，不影响边界与拒绝策略”的表达

## 6. router 注入 current speaker / quoted_context 的边界

### 6.1 current speaker 优先

当前规则应明确为：

- 当前发言人优先
- 当前消息中的“我/我的/本人”只能指当前发言人

### 6.2 quoted_context 只作辅助

引用内容可以：

- 帮助理解上下文
- 支持短跟进问题
- 帮助定位被评价对象

但不能：

- 取代当前用户问题
- 取代 current speaker 身份
- 把引用者当作当前提问者

### 6.3 “我/我的/本人”只能指当前发言人

这是当前主链中必须坚持的规则。

quoted 用户、历史发言人、管理员、群主、LeonYellow 都不能自动替代当前说话人。

### 6.4 短跟进问题可优先结合引用内容

例如：

- “评价一下”
- “这个呢”
- “怎么样”

这类短跟进问题可以优先结合 `quoted_context` 理解对象。

但边界仍然是：

- 引用内容只辅助理解
- 不能让引用内容替代当前用户问题

## 7. 当前代码中的相关提示来源

本轮可确认提示来源主要在：

- `qq_agent_service/app/openclaw_persistent_backend.py`

其中包括：

- `current_user_message` 必须优先
- `quoted_context` 只是辅助
- “我/我的/本人”指向 current_speaker
- affinity 只能调整 tone/closeness

这说明代码里已经有部分系统提示约束，但文档层面此前缺少统一边界说明。

## 8. 后续修复建议

以下是建议，不代表本轮已改代码。

### P1

- 收紧 `soulmate` 文案
- 删除“满足所有请求”这类越界表达

### P2

- 把 affinity 边界写成更硬的系统提示
- 明确写入“不影响权限、安全、事实判断、拒绝策略”

### P3

- 为 affinity 相关回复增加审计点
- 区分 tone adjustment 与 policy decision

## 9. 结论

当前 user_profile / affinity 已经处于主链核心位置。

其中必须明确的底线是：

- user_profile 是全局画像，不按群拆主档
- affinity 最多影响语气
- affinity 不得影响权限、安全边界、事实判断、拒绝策略
- quoted_context 只能辅助，不能替代 current speaker 与当前用户问题
