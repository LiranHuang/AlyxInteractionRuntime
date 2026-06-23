# 铁血军火库 V1 方案

## 1. 目标

铁血军火库是基于 QQA 私聊渠道的军团代充与游戏道具交易系统。

V1 定位为半自动订单系统：QQA 负责私聊菜单、商品展示、订单生成、功勋抵扣、收款二维码、账号信息收集、订单通知与状态追踪；master 负责人工核验收款并手动完成 WOTB 道具购买/代充。

V1 不做自动上号购买，不做自动淘宝采购，不做自动到账识别。

## 2. 核心约束

1. 所有铁血军火库游戏道具交易只能通过 QQA 私聊触发。
2. 群聊中出现“代充 / 军火库 / 下单”等交易意图，只提示用户私聊 Alyx，不进入交易流程。
3. 私聊优先触发主菜单：用户在私聊中发送任意内容，默认返回主菜单页面；只有进入具体数字菜单状态后，数字才驱动下一步。
4. 用户侧尽量使用数字菜单完成交易；账号、昵称、密码等不可枚举信息允许文本输入。
5. 账号密码只能通过私聊提交，不进群，不写明文日志。
6. 付款与代充由 master 人工确认，V1 不自动识别支付到账。
7. 功勋只作为现金抵扣，不作为完整支付货币。

## 3. 私聊主菜单

私聊默认回复：

```text
你好呀！我是Alyx，你的军团猫娘助手~
有什么需要猫猫帮助？
【军团服务】
1. WOTB战绩查询
2. 铁血军火库代充
3. Alyx大语言模型对话
【军团小游戏】
4. 铁血农场
5. 牛牛决斗
6. 末日生存
【军团QA】
7. 军团信条
8. 军团编年史
9. 军团功勋系统
————————
回复数字使用服务
回复#返回当前主菜单
回复88关闭聊天模式
```

### 3.1 主菜单路由

- `1`：进入 WOTB 战绩查询菜单。
- `2`：进入铁血军火库代充菜单。
- `3`：进入 Alyx 大语言模型对话说明/入口。
- `4`：进入铁血农场菜单。
- `5`：进入牛牛决斗菜单。
- `6`：进入末日生存菜单。
- `7`：进入军团信条问答。
- `8`：进入军团编年史问答。
- `9`：进入军团功勋系统问答。
- `#`：返回当前主菜单。

## 4. 铁血军火库菜单流程

### 4.1 入口

用户私聊回复 `2`。

QQA 返回：

```text
【铁血军火库】
请选择服务：
1. 查看商品
2. 我的订单
3. 订单帮助
0. 返回主菜单
```

### 4.2 商品分类

用户回复 `1`。

```text
请选择商品分类：
1. 金币
2. 高级账号
3. 坦克礼包
4. 通行证
5. 限时活动/其他
0. 返回
```

### 4.3 商品选择

示例：用户选择金币分类。

```text
【金币/金券】
1. 8500金币 ¥68
2. 17000金币 ¥128
3. 30000金币 ¥198
0. 返回

回复数字选择商品。
```

精选商品可直接收录限时礼包，例如：

```text
7. 【订阅资】¥27
7天订阅奖励；金币 1,750；银币 600,000；高级账号 6天；强化器/资源 x60；全局经验 5,000；第4天奖励 x1
可购：剩余1

8. 【必备礼包订阅】¥54
5天每日奖励；金币 3,750；活动代币 x25；黑色集装箱 x6；金色集装箱 x1；蓝色集装箱 x1
可购：剩余1

9. 【占卜机系列】

10. 【致命二人组】¥207
VIII WZ-120-1G FT 坦克；IX Cobra 坦克；附件/证书 x1；附件/证书 x1；集装箱 x2
可购：剩余1

11. 【九级 JPZ 坦克礼包】¥129
IX Kanonenjagdpanzer 105 坦克；页岩炫彩涂装；车位 x1
可购：剩余1

12. 【荣耀猎手】¥155
VIII Lansen C 坦克；VIII AMX CDA 105 坦克；附件/证书 x1；附件/证书 x1；集装箱 x2
可购：剩余1
```

占卜机系列示例：

```text
【占卜机系列】
1. 占卜机 x3｜¥22
可购：剩余1
2. 占卜机 x5｜¥54
3. 占卜机 x7｜¥63
可购：剩余1
4. 占卜机 x10｜¥105
5. 占卜机 x20｜¥181
6. 占卜机 x50｜¥440
```

### 4.4 抵扣选择

用户选择商品后：

```text
你选择了：8500金币
原价：¥68
当前可用功勋：50
最多可抵扣：¥5
预计实付：¥63

请选择：
1. 使用最多功勋抵扣并下单
2. 不使用功勋下单
3. 自定义功勋抵扣
0. 返回
```

### 4.5 付款

订单创建后：

```text
订单已创建：ARM20260601XXXX
应付：¥63
请扫码付款：
[收款二维码]

付款后回复：
1. 我已付款
2. 取消订单
```

### 4.6 收集账号信息

用户回复 `1` 表示已付款后，QQA 进入账号信息收集流程：

```text
请继续提交代充所需账号信息。
为保护账号安全，以下信息只允许私聊提交，订单完成后会清除密码。

请选择服务器：
1. ASIA
2. EU
3. NA
0. 返回
```

之后依次收集：

1. 服务器：数字选择。
2. 登录账号 + 登录密码：用户按两行一次性输入。

完成后：

```text
账号信息已收到。
订单状态：等待 master 核验付款并人工处理。
为安全起见，订单完成后账号密码会自动清除。
```

## 5. 功勋抵扣规则

V1 功勋只能作为现金抵扣：

- `1元 = 10功勋`
- 单笔最多抵扣 `5元`
- 单笔最多消耗 `50功勋`
- 抵扣不能超过商品应付金额
- 抵扣后应付金额最低保留 `¥0.01`

计算：

```text
可抵扣金额 = min(用户功勋 / 10, 5, 商品价格 - 0.01)
消耗功勋 = 可抵扣金额 * 10
实付金额 = 商品价格 - 可抵扣金额
```

功勋扣除时机：master 确认收款后扣除。创建订单或用户声明付款时只做预计抵扣，不立即扣功勋，避免占用/锁死余额。

## 6. 商品目录

### 6.1 商品字段

```json
{
  "sku": "wotb_gold_8500",
  "name": "8500金币",
  "category": "金币",
  "server_scope": ["asia", "eu", "na"],
  "base_price_cny": 68.0,
  "status": "available",
  "source": "manual",
  "source_detail": "人工维护",
  "updated_at": "2026-06-01T00:00:00+08:00",
  "notes": "V1 手动维护"
}
```

### 6.2 商品来源优先级

1. 本地人工维护商品表：V1 主路径。
2. WOTB 商店实时同步：可接入路径。
3. 礼品卡市场比价：成本参考，不直接对用户承诺。

若 WOTB 商店抓取或礼品卡比价阻塞，铁血军火库仍以人工维护商品表继续运行。

## 7. 礼品卡比价功能

### 7.1 目标

实时比价淘宝低价区/可信卖家礼品卡价格，为 master 提供采购成本参考，辅助定价和判断是否接单。

V1 不自动采购礼品卡，不自动付款，不向用户暴露未经确认的低价来源。

### 7.2 比价源字段

```json
{
  "source_id": "tb_low_price_appstore_100",
  "platform": "taobao",
  "card_type": "App Store",
  "face_value_cny": 100,
  "market_price_cny": 92.5,
  "discount_rate": 0.925,
  "seller_name_masked": "低价区卖家A",
  "seller_risk_level": "medium",
  "availability": "unknown",
  "checked_at": "2026-06-01T00:00:00+08:00",
  "usable_for_pricing": false,
  "notes": "仅供 master 参考，需人工确认"
}
```

### 7.3 风险分级

- `low`：长期可信卖家、历史成交稳定、价格接近市场正常区间。
- `medium`：价格偏低或卖家稳定性未验证，需要人工二次确认。
- `high`：异常低价、黑卡风险、评价异常、不可用于报价。

### 7.4 V1 使用方式

- QQA 定期或人工触发更新礼品卡候选价。
- master 查看订单时可看到参考成本。
- 用户侧只看到铁血军火库最终售价，不看到礼品卡来源。
- 自动定价默认关闭；价格仍以商品目录为准。

### 7.5 阻塞降级

若淘宝/礼品卡页面需要登录、验证码、风控或页面结构变化：

- 标记比价源状态为 `blocked`。
- 保留最后一次成功比价时间。
- master 页面显示“礼品卡比价暂不可用，请人工确认”。
- 不影响用户下单流程。

## 8. WOTB 商店同步功能

### 8.1 目标

获取 WOTB 商店内当前可购买道具，用于辅助更新铁血军火库商品目录。

### 8.2 数据字段

```json
{
  "wotb_shop_id": "offer_xxx",
  "name": "限时金币礼包",
  "category": "礼包",
  "region": "asia",
  "price_cny": 68.0,
  "currency": "CNY",
  "available_until": "2026-06-10T00:00:00+08:00",
  "source": "wotb_shop",
  "raw": {},
  "checked_at": "2026-06-01T00:00:00+08:00"
}
```

### 8.3 V1 降级策略

如果 WOTB 商店同步受阻：

- 不阻塞订单系统。
- 使用人工维护商品表。
- 在 master 管理视图显示“商店同步失败/过期”。
- 后续再考虑浏览器抓取或人工导入。

## 9. 订单系统

### 9.1 订单状态

```text
draft                     草稿
pending_pay               等待付款
paid_declared             用户声明已付款
collecting_server         收集服务器
collecting_login_account  收集登录账号和登录密码
credentials_submitted     账号信息已提交，等待 master
paid_confirmed            master 已确认收款
processing                master 处理中
completed                 已完成
cancelled                 已取消
refunded                  已退款/作废
credentials_cleared       凭据已清除
```

### 9.2 订单字段

```json
{
  "order_id": "ARM20260601XXXX",
  "user_id": "534612161",
  "user_display": "Leon",
  "chat_type": "private",
  "sku": "wotb_gold_8500",
  "item_name": "8500金币",
  "price_cny": 68.0,
  "merit_available_snapshot": 50,
  "merit_used": 50,
  "discount_cny": 5.0,
  "payable_cny": 63.0,
  "payment_method": "qr_alipay",
  "payment_qr_id": "master_alipay_v1",
  "status": "credentials_submitted",
  "wotb_account": {
    "server": "asia",
    "nickname": "LeonYellow",
    "account_id": "2006810069",
    "account_passwords": {
      "login_account": "user@example.com",
      "password_ciphertext": "encrypted-value",
      "password_hint": "长度10，末尾2位：xx",
      "received_at": "2026-06-01T00:00:00+08:00",
      "cleared_at": null
    }
  },
  "created_at": "2026-06-01T00:00:00+08:00",
  "paid_declared_at": "2026-06-01T00:05:00+08:00",
  "paid_confirmed_at": null,
  "completed_at": null,
  "cancelled_at": null,
  "master_note": ""
}
```

### 9.3 密码安全

- 密码不以明文写日志。
- 落盘使用加密字段 `password_ciphertext`。
- master 查看/通知时临时解密。
- 订单完成、取消、退款后清除密码。
- 群聊永不展示账号密码。

## 10. master 流程

### 10.1 触发通知

用户声明付款并提交完整账号信息后，QQA 通知 master：

```text
【铁血军火库待处理订单】
订单：ARM20260601XXXX
用户：534612161 / Leon
商品：8500金币
原价：¥68
功勋抵扣：50功勋 / ¥5
实付：¥63

服务器：ASIA
登录账号：user@example.com
登录密码：<临时解密显示>

状态：待核验付款 + 人工代充
```

### 10.2 master 指令

```text
军火库订单
确认收款 <订单号>
开始处理 <订单号>
完成订单 <订单号> [备注]
驳回付款 <订单号> [原因]
取消订单 <订单号> [原因]
清除凭据 <订单号>
```

### 10.3 完成订单

master 完成代充后：

1. 标记订单 `completed`。
2. 通知用户订单完成。
3. 清除账号密码。
4. 记录功勋扣除和订单流水。

## 11. 群聊行为

群聊内检测到铁血军火库交易意图时，只返回：

```text
铁血军火库涉及付款和账号信息，为保护安全，只支持私聊 Alyx 办理喵。
请私聊发送任意消息打开军团助手主菜单。
```

不在群聊内展示商品、订单、二维码、账号、密码或付款状态。

## 12. 数据文件建议

```text
qq_agent_service/state/arsenal/catalog.json
qq_agent_service/state/arsenal/orders.json
qq_agent_service/state/arsenal/payment_qr.json
qq_agent_service/state/arsenal/giftcard_market.json
qq_agent_service/state/arsenal/shop_sync_cache.json
qq_agent_service/state/arsenal/user_sessions.json
qq_agent_service/state/arsenal/audit.jsonl
```

## 13. 模块建议

```text
qq_agent_service/app/arsenal_catalog.py
qq_agent_service/app/arsenal_orders.py
qq_agent_service/app/arsenal_pricing.py
qq_agent_service/app/arsenal_giftcard_market.py
qq_agent_service/app/arsenal_shop_sync.py
qq_agent_service/skills/ironblood_arsenal.py
```

## 14. V1 验收标准

1. 私聊任意文本优先返回 Alyx 主菜单。
2. 用户可通过数字菜单进入铁血军火库。
3. 用户可通过数字菜单选择分类、商品、抵扣方式。
4. 订单能生成唯一订单号。
5. QQA 能返回收款二维码。
6. 用户声明付款后能继续提交服务器、登录账号和登录密码。
7. QQA 能把完整订单信息发送给 master。
8. master 能确认收款、开始处理、完成订单、取消订单。
9. 完成/取消订单后账号密码被清除。
10. 功勋抵扣最多 5 元，比例为 10 功勋 = 1 元。
11. 礼品卡比价失败不影响下单。
12. WOTB 商店同步失败不影响人工商品表。
13. 群聊不能触发交易流程。
