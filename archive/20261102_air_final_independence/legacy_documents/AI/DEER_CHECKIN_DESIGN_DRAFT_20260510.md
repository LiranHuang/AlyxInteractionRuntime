# Deer Check-in / 鹿管签到插件设计稿级方案（QQA）

生成时间：2026-05-10 12:00 Europe/Berlin  
状态：设计草案，待 Leon 审核后再实现

## 0. 回退锚点

已在当前 QQA 工作区创建回退锚点：

- Git HEAD：`736dee7e72d5d8d26946dc38ce02f384a3306dc1`
- 现有 HEAD tag：`baseline-qqa-2026-05-10-0105`
- 本次完整工作树锚点 tag：`pre-deer-calendar-qqa-20260510-120052`
- 本次完整工作树 stash commit：`b871304746973416a20b0ae69f67314de8d6030f`
- 快照目录：`AI/pre-deer-calendar-qqa-20260510-120052/`
  - `head.txt`
  - `head-oneline.txt`
  - `git-status.txt`
  - `worktree.diff`
  - `stash-commit.txt`

说明：当前 QQA 在开始前已有一个未提交改动：`qq_agent_service/app/router.py`。锚点 tag 指向包含该未提交改动的 stash commit，不改变当前工作树。

回退方式：

```bash
# 回到提交态基线，不含未提交 router.py 改动
git reset --hard baseline-qqa-2026-05-10-0105

# 如需回到“本次开始前的完整工作树状态”
git reset --hard pre-deer-calendar-qqa-20260510-120052
```

> 第二条会把工作树变成 stash commit 里的状态，适合完整撤回鹿管开发后恢复当前状态。

---

## 1. 目标

在 QQA Python skill 体系中新增 `deer_checkin` 插件，实现接近 Koishi `deer-pipe` 的漂亮签到日历体验，但不引入 Koishi、puppeteer 或 Node 渲染链路。

核心体验：

- 签到：`🦌` / `鹿` / `鹿管`
- 帮签：`🦌 @用户` / `鹿 @用户` / `帮鹿 @用户`
- 日历图：`看鹿` / `看看日历` / `看🦌` / `看鹿 @用户`
- 排行榜：`鹿榜` / `🦌榜` / `鹿管排行榜`
- 补签：`补🦌 15` / `补鹿 15`
- 取消签到：`戒🦌 15` / `戒鹿 15` / `寸止 15`

第一版先做“漂亮日历 + 基础玩法”。锁、钥匙、货币放第二阶段，避免把账户系统和签到图同时做复杂。

---

## 2. 集成位置

新增：

```text
qq_agent_service/skills/deer_checkin.py
qq_agent_service/state/deer_checkin.json
qq_agent_service/state/deer_checkin.lock
qq_agent_service/state/deer_checkin_images/
qq_agent_service/assets/deer_checkin/
  background.png
  stamp.png
  deer.png
  seal.png
  font.ttf
```

修改：

```text
qq_agent_service/skills/router.py
```

注册顺序建议放在 `group_level` 之后、`wotb_stats` 之前，原因：

- deer 指令很短，必须避免误吞其它核心命令。
- WOTB 查询、组队、群等级已经比较稳定，不应该被鹿管插件抢路由。

目标注册：

```python
from skills import ..., deer_checkin, ...

SKILLS = [
    ...,
    group_level.try_handle,
    deer_checkin.try_handle,
    wotb_stats.try_handle,
    ...,
]
```

---

## 3. 命令解析设计

### 3.1 只在群聊启用

```python
if context['scene'] != 'group': return None
```

私聊不响应，避免污染个人会话。

### 3.2 命令白名单

只匹配明确命令，不做模糊 NLP：

```text
签到：🦌 / 鹿 / 鹿管
帮签：🦌 @用户 / 鹿 @用户 / 帮鹿 @用户 / 帮🦌 @用户
日历：看鹿 / 看🦌 / 看看日历 / 查看日历
排行榜：鹿榜 / 🦌榜 / 鹿管排行榜
补签：补🦌 <1-31> / 补鹿 <1-31>
取消：戒🦌 [1-31] / 戒鹿 [1-31] / 寸止 [1-31]
```

不接受“我要鹿一下”“今天鹿了吗”这类自然语言触发，避免误触。

### 3.3 @ 用户解析

沿用 QQA 现有 segment 结构：

```python
context['message_segments']
```

提取 `type == 'at'` 的 `data.qq`。过滤 bot 自身 QQ：`2267236706`。

多 @ 处理：

- 日历：一次只能看一个人。
- 帮签：一次只能帮一个人。
- 多 @ 返回短提示。

---

## 4. 状态结构

第一版用 JSON + 文件锁 + 原子写。后续高频使用再迁移 SQLite。

```json
{
  "version": 1,
  "groups": {
    "1072756612": {
      "users": {
        "534612161": {
          "name": "LeonYellow",
          "first_seen_at": "2026-05-10T10:00:00Z",
          "last_seen_at": "2026-05-10T10:00:00Z",
          "allow_help": true,
          "items": [],
          "months": {
            "2026-05": {
              "days": {
                "10": {
                  "count": 1,
                  "by": ["534612161"],
                  "updated_at": "2026-05-10T10:00:00Z"
                }
              },
              "total": 1
            }
          },
          "total_all_time": 1
        }
      }
    }
  }
}
```

### 4.1 为什么 days 不是简单数组

Koishi 原版只需要记录日期，但 QQA 版建议保留：

- 当天次数 `count`
- 谁帮签 `by`
- 更新时间 `updated_at`

这样后面做重复签到、帮签限制、审计都不用重构。

---

## 5. 签到规则

第一版配置常量写在 `deer_checkin.py` 顶部，后续再挪进 yaml：

```python
MAX_SELF_CHECKIN_PER_DAY = 1
MAX_HELP_CHECKIN_PER_DAY = 5
MONTH_RESET_MODE = "monthly"  # 排行榜默认按月
ENABLE_REPEAT_CHECKIN = False
```

规则：

- 自己 `🦌`：当天未签则记 1 次。
- 重复 `🦌`：提示今天已经鹿过了。
- `🦌 @用户`：帮对方签到。
- 帮签上限：同一发起者每天最多帮 5 次。
- 被帮签对象默认允许。
- 锁/钥匙第二阶段再做，第一版先保留字段。

---

## 6. 日历图片设计稿

### 6.1 画布

- 尺寸：`960 × 720`
- 格式：PNG
- 背景：柔和渐变/插画背景，圆角面板
- 输出路径：`qq_agent_service/state/deer_checkin_images/<group_id>_<user_id>_<yyyy-mm>.png`

### 6.2 布局

```text
┌──────────────────────────────────────┐
│  Alyx Deer Calendar                   │
│  LeonYellow · 2026年05月              │
│  本月鹿管 8 次 / 总计 42 次             │
├──────────────────────────────────────┤
│  Mon Tue Wed Thu Fri Sat Sun          │
│   1   2   3   4   5   6   7           │
│   8   9  [10✓] 11  12  13 14          │
│  15  16  17  18  19  20 21            │
│  ...                                  │
├──────────────────────────────────────┤
│  今日也有好好鹿，哼。                  │
└──────────────────────────────────────┘
```

### 6.3 视觉元素

- 已签到日期：红色圆形盖章 / 鹿爪印 / `✓`
- 今天：金色描边高亮
- 未到日期：浅灰
- 已过未签：半透明
- 周末：轻微暖色
- 右下角：小鹿贴图

### 6.4 字体策略

优先级：

1. `assets/deer_checkin/font.ttf`
2. `/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc`
3. `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc`
4. Pillow 默认字体兜底

为了稳定，建议最终把一个可用中文字体放进 assets，但不要提交过大字体；如果字体太大，记录下载/部署步骤而不是进仓库。

### 6.5 贴图策略

第一版用小体积 PNG：

- `background.png`：背景图，可选
- `stamp.png`：签到章
- `deer.png`：右下角装饰
- `seal.png`：补签/特殊标记

若 assets 缺失，不失败，自动降级为纯 Pillow 绘制图形。

---

## 7. 图片发送方案

QQA 已有：

```python
from qq_agent_service.app.outbound_service import send_group_image
```

日历命令返回 dict：

```python
{
  "handled": True,
  "action": "send_image",
  "image_path": "...",
  "reply": "LeonYellow 的鹿管日历喵："
}
```

但当前 skill router 通常是返回 `reply` 文本，是否自动处理 image dict 需要确认。如果主路由不支持 `image_path`，则插件内部直接调用 `send_group_image(group_id, image_path, text=...)`，然后返回：

```python
{"handled": True, "action": "image_sent"}
```

推荐第一版采用插件内发送，减少主路由改动面。

---

## 8. 文件锁与原子写

实现：

- `fcntl.flock` 锁住 `deer_checkin.lock`
- 读 JSON
- 更新内存对象
- 写到 `.tmp`
- `os.replace(tmp, STATE_PATH)` 原子替换

坏 JSON 处理：

- 将坏文件移动到：`deer_checkin.json.corrupt.<timestamp>`
- 新建空状态
- 返回友好提示，不崩服务

---

## 9. 事件日志

写入现有 audit logger，事件名前缀：`deer_checkin_*`

关键事件：

- `deer_checkin_requested`
- `deer_checkin_success`
- `deer_checkin_duplicate`
- `deer_calendar_render_started`
- `deer_calendar_render_success`
- `deer_calendar_send_result`
- `deer_state_corrupt_recovered`

---

## 10. 第一阶段交付清单

### 10.1 代码

- [ ] `deer_checkin.py` 基础结构
- [ ] 命令识别
- [ ] @ 用户解析
- [ ] JSON 状态读写 + 文件锁
- [ ] 自签/帮签
- [ ] 排行榜
- [ ] 补签/戒鹿
- [ ] Pillow 日历渲染
- [ ] 图片发送
- [ ] 注册到 `skills/router.py`

### 10.2 资源

- [ ] 默认背景生成/放置
- [ ] 默认贴图生成/放置
- [ ] 字体路径检测
- [ ] 缺资源降级策略

### 10.3 测试

- [ ] `🦌` 首签
- [ ] `🦌` 重复签到
- [ ] `🦌 @用户` 帮签
- [ ] `看鹿` 生成本人日历
- [ ] `看鹿 @用户` 生成别人日历
- [ ] `鹿榜` 排行
- [ ] `补🦌 15`
- [ ] `戒🦌 15`
- [ ] 多 @ 拒绝
- [ ] 私聊不响应
- [ ] 图片文件生成成功
- [ ] 图片发送链路成功
- [ ] WOTB/组队/群等级指令不受影响

---

## 11. 风险与取舍

### 风险 1：图片发送 dict 是否被主路由支持

规避：插件内部调用 `send_group_image`，不要求主路由新增媒体协议。

### 风险 2：字体缺失

规避：assets 字体优先；缺失降级。

### 风险 3：JSON 并发写坏

规避：文件锁 + 原子写。

### 风险 4：短命令误触

规避：严格白名单，必须完全等于命令或命令 + @。

### 风险 5：现有 router.py 已有未提交改动

规避：本次实现只做最小 router 注册改动；所有其它逻辑放入新 skill 文件。

---

## 12. 审核决策点

需要 Leon 确认：

1. 第一版是否先不做货币/锁/钥匙？推荐：是。
2. 日历图尺寸是否用 `960×720`？推荐：是。
3. 签到是否默认每天只能一次？推荐：是。
4. 帮签是否默认每天最多 5 次？推荐：是。
5. 是否允许帮别人补签？推荐：第一版否，避免管理争议。

确认后进入实现阶段。
