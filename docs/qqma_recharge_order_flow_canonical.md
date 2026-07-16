# QQMA 代充订单链路 Canonical

本文档是 QQMA 代充订单链路的唯一文字版修改基础和参考。后续修改先改本文档，再同步代码版 spec：`qq_agent_service/app/qqma_recharge_order_flow.py`。

## 总原则

- 页面 `page_type`、弹窗、登录、商店分类和滚动等初步判断优先由 runner 本地视觉/OCR 完成。
- 正式订单和严格验证单的唯一入口：创建 dispatch 后只启动 runner 自主完整代充链路；订单入口不再自动提交 QQMA runner-monitor 会话。
- 启动游戏、登录账号、处理登录后弹窗、入店、目标类别 bootstrap、商品搜索、详情页变体、Steam reveal/skip-click、logout 和终态报告都由 runner 自主执行；若后续需要人工/QQMA介入，必须基于 runner 已落下的 artifacts 明确触发。
- 非商店宏页面由 runner local-first 决策和执行点位：`lobby_page/profile_page -> continue_to_shop` 必须使用 runner 识别的右上绿色购物车锚点，不接受 QQMA 自由坐标；弹窗、支付页 reveal、登出返回同理优先使用 runner 安全宏动作。
- 商店页和推送商品的商品识别/商品选择由 QQMA 基于当前截图负责；runner 只执行 QQMA 给出的点位，并在详情页/Steam 页后验商品和价格。
- 当前截图中出现同标题/同关键词的多个商品卡时，必须优先选择带目标 USD 价格的商品卡；工具层拒绝同标题 USD 卡已可见时选择无 USD/非 USD 卡。
- QQMA 在商店页/推送商品页只做商品可见性和点位判断；商品详情页只允许 QQMA 对底部数量+USD 变体按钮给点位；类别切换、页面下滑、Steam reveal、skip-click 和登出都属于 runner local-first 宏链路。
- `product_popup` 和 `product_detail_page` 的视觉差异不能单独作为业务分流依据；主路径必须结合是否已经执行过 `continue_to_shop` 以及订单是否属于“推送”商品做强制归一：
  - 推送商品：一律按 `product_detail_page` 处理。
  - 非推送商品且尚未执行 `continue_to_shop`：若当前图被识别成 `product_detail_page`，仍按 `product_popup` 处理。
  - 非推送商品且已经执行过 `continue_to_shop`：`product_popup/product_detail_page` 一律按 `product_detail_page` 处理。
- runner 无法识别页面、无法安全选择下一步宏动作、或关键价格/按钮信号不一致时，先保留 runner 证据产物；若需要 QQMA介入，应基于该次 runner 产物显式触发，不得默认存在一个订单启动时就常驻的 QQMA 会话。
- 每个宏动作后必须有最新截图再决定下一步；如果工具结果已经返回 `post_action_capture/current_screen_summary`，同一 QQMA 会话应直接消费该截图和 `suggested_next_tools`，不得为了刷新截图额外调用只读 observe。
- 每个判断步骤只能使用该步骤自己的候选页面集合，不能用全局页面集合混判；中间加载态必须独立成步骤：先判断是否为 `loading_page`，为是则只允许等待/观察，为否则才进入下一步弹窗判断。不得把 `loading_page` 作为“是否为商店页”的候选项。
- Steam 授权页是高风险边界：必须看到目标商品、订单目标、USD 价格和最终“授权/购买”按钮，才能进入确认动作。
- 验证单或 `skip_click_execution=true` 时，只核对到最终按钮可见，不点击 Steam 最终授权/购买。

## 1. 启动与登录

1. 订单确认后，QQA 创建 dispatch，并立即启动 runner 自主完整代充链路。
2. 订单入口不自动提交 QQMA 监控会话，也不允许并行启动第二条登录/代充路径。
3. runner 自主启动游戏。
4. 判断是否为登录页面。
   - 是：进入登录页分支。
   - 否：判断是否为弹窗页面。
5. 登录页分支。
   - 判断当前服务器是否为订单目标服务器。
   - 是：输入账号密码，点击登录按钮。
   - 否：点击底部橙色服务器字段，按当前服务器到目标服务器规则滑动/点击目标服务器，点击确认，回到“是否为登录页面”重新判断。
6. 登录后先判断是否为加载页面。
   - 是：只执行观察等待，回到“是否为加载页面”。
   - 否：进入弹窗判断。

## 2. 弹窗与车库

1. 判断是否为弹窗页面。
   - 是：关闭弹窗，回到“是否为弹窗页面”继续清理。
   - 否：判断是否为车库页面。
2. 判断是否为车库页面。
   - 是：判断订单购买是否为推送商品。
   - 否：重启游戏，回到“启动游戏”。

## 3. 推送商品路径

1. 判断订单购买是否为推送商品。
   - 是：QQMA 基于当前截图识别推送商品位；若目标推送商品可见，提供商品名和点击点给 runner 执行；点击后后续页面一律按 `product_detail_page` 链路处理，不再按 `product_popup` 分流。
   - 否：点击右上角商店按钮，进入普通商品路径。
2. 判断是否有目标推送商品。
   - 是：点击目标推送商品，进入商品详情 / 商品确认路径。
   - 否：点击“下一个”切换商品，回到“是否有目标推送商品”。

## 4. 普通商品路径

1. 点击右上角商店按钮。
2. 每个订单商品必须同时保留两类标签：
   - `business_category`：订单/军火库业务分类，用于商品归档和汇报。
   - `shop_category_candidates`：实机商店候选类别列表，用于 runner 切换/滚动类别并让 QQMA 在截图中识别商品卡；按优先级排列，可包含多个类别。
3. 旧字段兼容规则：
   - `category` 只作为 `business_category` 的兼容输入。
   - `ingame_shop_category_hint` 只作为 `shop_category_candidates` 的兼容输入之一。
   - 严格验证和普通订单主路径必须使用 `shop_category_candidates`，不得只取单个 `ingame_shop_category_hint or category`。
4. 候选类别固定来自左侧竖排 8 类：
   - 当红爆款
   - 优惠
   - 单人优惠
   - 资源
   - 坦克
   - 金币
   - 高级账号
   - 集装箱
5. 按轮次搜索 `shop_category_candidates`。
   - 按候选类别顺序逐个点击类别栏并搜索。
   - 进入某个候选类别后，只要当前页面还没有出现其他栏目标题，就继续在该类别内向下滑动。
   - 只有当当前页面已经出现其他栏目标题时，才允许把当前候选类别视为已扫尽，并切到下一个候选类别。
6. 判断当前候选类别页面是否有目标商品字段。
   - 是：QQMA 基于当前截图给出目标商品名和点击点；runner 执行点击，进入商品详情/商品确认路径。
   - 否：判断当前页面是否已经出现其他栏目标题。
7. 每个候选类别搜索规则：
   - 每轮先判断当前页面是否有目标商品字段。
   - 未找到且当前页面还没有出现其他栏目标题，则继续往下滑动页面，不设固定滑动上限。
   - 当前页面一旦出现其他栏目标题，才允许结束当前候选类别搜索并切换下一个候选类别。
   - 工具层强制执行该状态机：QQMA 不直接调用 `scroll_store/continue_to_shop`；只要当前页面还没有出现其他栏目标题，就不得提前切到 fallback 栏目，也不得提前 `abort_with_report`。
8. 当前候选类别仍未找到：
   - 若全部候选类别都按“出现其他栏目标题才允许结束当前类别”的规则扫描后仍未找到，人工介入；严格验证模式下记录 `live_store_not_found` 并执行完整登出。

## 4.1 QQMA 工具状态机硬门禁

1. runner 是唯一默认主执行者：启动/登录、弹窗、入店、切栏目、滚动、商品 OCR/本地视觉选择、详情页变体、Steam reveal/skip-click、logout、终态报告都由 runner 自主推进。
2. 订单启动时不自动创建 QQMA runner-monitor 会话。
3. 只有明确需要后续人工/QQMA介入时，才允许基于 runner artifacts 单次触发工具面处理瓶颈。
4. intervention 里的 QQMA 操作必须基于当前截图和工具契约；常规搜索不可退回为每张截图一轮 QQMA prompt，也不可用 QQMA 取代 runner 的正常本地 OCR/视觉链路。
5. 正式订单和严格验证链路默认不自动提交 QQMA 会话；不得保留旧的“订单启动即并行常驻监控”路径。

## 5. 商品详情 / 商品确认路径

进入本路径前，先执行详情面业务归一：

1. 判断订单是否为推送商品。
   - 是：当前页面按 `product_detail_page` 处理。
   - 否：进入下一步。
2. 判断当前 dispatch 是否已经执行过 `continue_to_shop`。
   - 是：当前页面按 `product_detail_page` 处理。
   - 否：如果当前图被识别成 `product_detail_page`，仍按 `product_popup` 处理；若被识别成 `product_popup`，保持 `product_popup`。

3. 判断目标商品是否为系列商品。
   - 是：判断当前页面是否有商品规格 `x1 / x3 / x5 / x10 / x20 ...`。
   - 否：判断目标价格和识别价格是否一致。
4. 判断购买价格和识别价格是否一致。
   - 是：点击购买按钮，进入 Steam 授权页面路径。
   - 否：退出商品详情页，回到普通商品路径。

## 6. 商品规格路径

1. 判断当前页面是否有商品规格 `x1 / x3 / x5 / x10 / x20 ...`。
   - 是：判断目标数量和目标价格是否与识别匹配。
   - 否：判断当前页面是否有“下一个/上一个”。
2. 判断目标数量和目标价格是否与识别匹配。
   - 是：点击对应 `xX` 价格/规格按钮，进入 Steam 授权页面路径。
   - 否：人工介入。

## 7. “下一件 / 上一件”路径

1. 判断当前页面是否有“下一件/上一个”。
   - 是：判断目标数量和目标价格是否与识别匹配。
   - 否：人工介入。
2. 判断目标数量和购买价格是否与识别匹配。
   - 是：点击购买按钮，进入 Steam 授权页面路径。
   - 否：判断是否点击“下一个”按钮次数大于 5 次。
3. 判断是否点击“下一个”按钮次数大于 5 次。
   - 是：人工介入。
   - 否：点击“下一个”按钮，回到“目标数量和购买价格是否与识别匹配”。

## 8. Steam 授权页面路径

1. 判断是否为 Steam 授权页面。
   - 是：判断目标商品名、订单目标、USD 价格是否与识别匹配。
   - 否：人工介入。
2. 判断目标商品名、订单目标、USD 价格是否与识别匹配。
   - 是：`advance_runner` 内部执行有界 reveal。
   - 否：人工介入。
3. 判断是否出现最终“授权/购买”按钮。
   - 是：进入确认边界。
   - 否：`advance_runner` 继续有界 reveal，直到按钮可见或达到 runner 限制。
4. 确认边界。
   - 正式授权且所有信号一致：由 `advance_runner` 内部 payment gate 执行最终按钮策略。
   - 验证单或 `skip_click_execution=true`：`advance_runner` 只记录授权页已核对，不点击最终按钮。

## 9. 登出返回路径

1. 判断是否为商品自动使用弹窗页面。
   - 是：点击 3 次返回，继续登出返回路径。
2. 判断是否为商品详情页面。
   - 是：点击 2 次返回，继续登出返回路径。
3. 判断是否为商店页面。
   - 是：点击 1 次返回，继续登出返回路径。
4. 判断是否有玩家档案页面。
   - 是：点击 1 次返回，继续登出返回路径。
5. 判断是否为车库页面。
   - 是：执行登出操作，订单结束。

## 10. 页面视觉锚点记录

本节是 runner 快速识别当前页面的视觉/OCR 锚点基准。代码版同步位置：`qq_agent_service/app/qqma_recharge_order_flow.py` 的 `SCREEN_VISUAL_ANCHORS`。

| 页面 | 主视觉锚点 | OCR/文字锚点 | 排除锚点 | 安全动作 |
| --- | --- | --- | --- | --- |
| `login_page` | 中央账号/密码输入框；绿色登录按钮；底部橙色服务器字段 | 登录；密码；服务器；无法登录；创建账号 | 左侧商店分类栏；Steam checkout 工具栏；商品详情面板 | `advance_runner` |
| `loading_page` | 中央加载/同步文字；进度徽标；无可操作商店/支付控件 | 同步数据；同步数据中；正在加载；加载中；loading | 商店分类栏；Steam checkout 工具栏；登录输入框 | `advance_runner` |
| `news_popup` | 弹窗遮罩；左上关闭按钮；新闻/公告正文 | 公告；新闻；活动；更新 | 商店分类栏；Steam checkout 工具栏 | `advance_runner` |
| `task_popup` | 任务弹窗；左上关闭按钮；任务列表正文 | 任务；每日任务；战斗任务；mission | Steam checkout 工具栏 | `advance_runner` |
| `product_popup` | 优惠弹窗商品卡；商品标题；购买/打开按钮 | 限时优惠；特惠；礼包详情；立即购买 | Steam checkout 工具栏 | `advance_runner` |
| `lobby_page` | 车库/大厅背景；战斗按钮；右侧商店入口或推送商品栏 | 战斗；车库；大厅 | 登录输入框；Steam checkout 工具栏；商店分类栏 | `advance_runner` |
| `profile_page` | 玩家档案页头；橙/白玩家数据区；左上返回按钮 | 玩家档案；更改头像；更改名称；战斗嘉奖；平均伤害 | 商店分类栏；Steam checkout 工具栏 | `advance_runner` |
| `shop_page` | 左侧竖排 8 类分类栏；商店页头/标签；商品卡网格和 USD 价格 | 当红爆款；优惠；资源；坦克；金币；高级账号；集装箱 | Steam checkout 工具栏；登录输入框 | `select_product` / `advance_runner` |
| `product_detail_page` | 深色商品详情面板；目标标题/数量；绿色购买按钮或 `xN` 价格/规格按钮 | 可能包含；保底奖励；每个；集装箱；x1；x5；x10；x20 | Steam checkout 工具栏；登录输入框 | `select_product_variant` / `advance_runner` |
| `payment_page` | Steam 浏览器工具栏；Steam checkout 面板；目标商品；USD 价格；绿色授权/购买按钮 | Steam；授权；购买；支付；订单；USD；US$；$ | 游戏内绿色购买/打开按钮；商店分类栏 | `advance_runner` |
| `human_verification_page` | 验证码/人机验证挑战；验证提示；自动化阻断状态 | 验证码；人机验证；verification；captcha | 普通登录输入框；Steam checkout 工具栏 | `advance_runner` |
| `training_room_page` | 训练房框架；绿色训练房动作按钮；左上返回按钮；A/B 队伍栏 | 训练房；训练室；training room；队伍 A；队伍 B；随机地图；战斗类型；邀请至房间 | 商店分类栏；Steam checkout 工具栏 | `advance_runner` |

识别优先级要求：

1. 高风险边界优先：`payment_page` 必须先于商品详情/商店兜底识别。
2. 加载页优先于商店/车库兜底：看到“同步数据中/正在加载”等中间态时必须识别为 `loading_page`，只允许观察等待。
3. 训练房页优先于商店/车库兜底：看到训练房绿色加入按钮、A/B 队伍栏、随机地图/战斗类型时，必须识别为 `training_room_page`。
4. 登录页优先于低置信窗口兜底：看到登录输入框、绿色登录按钮、底部服务器字段时必须识别为 `login_page`，不得落到 `lobby_page`。
5. 商品页必须区分 USD 购买和金币/资源内部购买；没有 USD 锚点时不得进入真钱购买链路。
6. 页面类型识别先尝试 runner 本地视觉/OCR；商店页/推送商品的商品卡选择由 QQMA 图片识别负责，runner 本地 OCR 只能作为观察材料，不得自动补 select_product 点位。
7. `product_popup` / `product_detail_page` 允许视觉误判，但不允许业务分流漂移：必须按“推送优先、`continue_to_shop` 前后次之”的强制归一合同执行，不得仅凭当前一张图的视觉直觉改回旧分支。
