# QQMA Recharge Order Flow Canonical

唯一文字版修改基础和参考。

## 1. 入口约束

- 默认 runner 本地推进主链，QQMA 只在显式 intervention/main-control 场景接管。
- 商品列入口必须保留 `shop_category_candidates`，不得只取单个 `ingame_shop_category_hint or category`。
- 验证单或 `skip_click_execution=true` 时，授权按钮可见后只核对不点击。

## 2. 登录后阶段先验

- 常见顺序：`loading_page` / popup(可连续多次) -> `lobby_page` / profile -> `shop_page` -> detail / `payment_page`
- popup 数量通常最多；popup/lobby 证据未排干净前禁止抢判商店。

## 3. 商品页分流

- `store_entry_hint=garage_right_promo_panel`：目标是推送商品时，QQMA 在稳定车库页使用通用 `coordinate_click(page_type=garage_page, grid_cell, reason)` 点击当前网格图中右侧商品优惠/促销推送卡，不得点击右上角购物车或先进入商店；同帧排除抽奖、新闻和其他活动卡，不得使用固定格子。
- `product_popup`：shop 前推送弹窗，无 next/pager。
- `push_product_page`：主动进入推送区后的后续商品页，必须有 next/pager。
- `product_detail_page`：只应出现在 `shop_page` 之后。

## 4. 自主链关键动作

- `shop_page`：优先选商品，再滚动，再切类。
- `product_detail_page`：先核对标题/数量/USD，再选变体或买入。
- `payment_page`：只做 bounded reveal / 授权核对 / logout 收尾。

## 5. 推送页与详情页预算

- 判断是否点击“下一个”按钮次数大于 5 次：若是，停止继续 next，回退或上报。

## 6. 类别扫描

- runner/QQMA 都使用同一组前台类别：hot / discount / single_discount / resource / tank / gold / premium / container / paint。

## 7. 支付边界

- runner same-operation reveal 与 QQMA follow-up payment scroll 是两个 owner，不得混用 pre-click 语义。
- QQMA 点击 Steam 授权后，不直接进入终态，也不把后续页面交给 logout 宏兜底。
- 授权后若仍在 `product_detail_page` / `shop_page` / 奖励弹窗 / 购买后弹窗，QQMA 必须继续使用通用 `coordinate_click` 逐层关闭或返回；公开参数与军火库扫描一致，只使用 `page_type`、`grid_cell`、`reason`，不得附带 `target_type` 等内部字段。
- 只有 `lobby_page` 或已确认 `login_page` 可见后，QQMA 才能调用 `logout_account`。

## 8. 终态

- logout 成功回到 `login_page` 之后，abort/terminal 文案必须按当前终态页清洗。
- `finalize_purchase_success` 由 runner 在 verified logout 后内部触发，不暴露为 QQMA 主控可选动作。

## 9. 同步要求

- 本文与 `qqma_recharge_order_flow.py` 同步维护；流程/页面/宏定义修改时先改 canonical owner，再回写文档。

## 10. 页面视觉锚点记录

- `login_page`
- `loading_page`
- `lobby_page`
- `profile_page`
- `shop_page`
- `product_popup`
- `push_product_page`
- `product_detail_page`
- `payment_page`
- `news_popup`
- `task_popup`
