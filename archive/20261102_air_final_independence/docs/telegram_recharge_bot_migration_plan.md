# Telegram Recharge Bot Migration Plan

## Lifecycle

- owner: QQAgent / QQMA recharge lane
- purpose: migrate the Ironblood Arsenal WOTB recharge ordering entry and the user-facing Alyx chat entry from QQ text menus to a Telegram bot with button-first mode selection
- scope: Telegram user/admin interface, shared arsenal order service boundary, OpenClaw Telegram binding to QQMA session, and integration with the existing QQMA recharge runner
- status: stage_artifact
- cleanup: supersede or archive after Telegram recharge bot reaches production and the accepted implementation docs become the canonical runtime reference
- reference: `docs/qqma_recharge_order_flow_canonical.md`, `docs/ironblood_arsenal_v1.md`

## Goal

Build `@Alyx_leon_2026_bot` as the private-chat Telegram entrypoint for both:

- Ironblood Arsenal / WOTB recharge orders
- real-time Alyx / QQMA LLM conversation backed by OpenClaw QQMA sessions

The Telegram product flow should use inline buttons wherever possible. Free-text input should be limited to fields that cannot be represented as buttons, primarily WOTB login account, password, payment note, or manual support messages.

The Telegram chat flow should be explicit-mode rather than accidental. The main menu should let the user choose `代充` or `对话`; after the user enters `对话`, ordinary free text is handled by the existing OpenClaw Telegram binding routed to the QQMA session until they return to the main menu or enter the recharge flow.

Current scope is private chat only. Do not implement group entry, group launch notices, group checkout, or group deep-link flows in the MVP.

## Current Architecture To Reuse

The migration should keep the existing recharge execution path. Telegram should become a new channel adapter, not a second recharge engine.

Reusable owners:

- product catalog and pricing: `qq_agent_service/app/arsenal_catalog.py`
- order state, sessions, credential encryption, completion, cancellation: `qq_agent_service/app/arsenal_orders.py`
- recharge queue and runner dispatch: `qq_agent_service/app/qqma_recharge_queue.py`
- runner launch: `qq_agent_service/app/qqma_recharge_runner_launcher.py`
- QQMA session dispatch and visual handoff: `qq_agent_service/app/qqma_recharge_dispatcher.py`
- runner and action contract: `qq_agent_service/app/qqma_recharge_runner.py`, `scripts/qqma_recharge_tool.py`
- OpenClaw persistent QQMA chat backend: `qq_agent_service/app/openclaw_persistent_backend.py`
- model/backend normalization wrapper: `qq_agent_service/app/model_backend.py`
- QQMA private-session route keys: `qq_agent_service/app/qqma_session_routes.py`
- OpenClaw Telegram account binding and session routing: `/home/leon/.openclaw/openclaw.json`
- canonical flow rules: `docs/qqma_recharge_order_flow_canonical.md`

New Telegram-specific owners:

- Telegram webhook / polling ingress
- Telegram outbound sender
- inline keyboard renderer
- callback router
- Telegram session state wrapper
- private admin order card actions
- OpenClaw Telegram binding handoff for chat mode
- mode router for `main_menu`, `recharge`, and `chat`

Do not copy the QQ numeric reply state machine into Telegram.
Do not create a second LLM backend or a second Telegram-to-LLM bridge for Telegram. Telegram chat should use the existing OpenClaw Telegram binding routed to QQMA. QQAgent should only call the persistent QQMA backend directly if an accepted implementation slice proves the OpenClaw binding cannot host the required chat-mode handoff.

## Bot Identity

The Telegram recharge bot is:

- bot: `Alyx`
- username: `@Alyx_leon_2026_bot`
- bot_id: `8657854052`
- secret location: `/home/leon/.config/qqagent-telegram-recharge.env`

The token must not be written into docs, memory, logs, tests, or visible reports.

Only one runtime may own the Telegram webhook for this bot token. If `@Alyx_leon_2026_bot` is registered as an OpenClaw Telegram account, OpenClaw should own inbound updates and QQAgent should expose recharge behavior through an OpenClaw-integrated action/callback path rather than also calling Telegram `setWebhook` for the same token.

## Current Binding Status

Status as of 2026-08-09:

- `@Alyx_leon_2026_bot` is registered as OpenClaw Telegram account `alyx`.
- OpenClaw owns inbound delivery for this bot via polling; Telegram `getWebhookInfo` has no webhook URL set.
- OpenClaw routing is configured as `telegram accountId=alyx -> qqmanageragent`.
- Group handling is disabled for `alyx`.
- Private DM allowlist currently includes Telegram user `5689208206`.
- End-to-end smoke has passed:
  - inbound: `telegram:5689208206 -> @Alyx_leon_2026_bot`
  - session: `agent:qqmanageragent:telegram:alyx:direct:5689208206`
  - outbound: `accountId=alyx -> telegram:5689208206`

Current architectural decision:

- OpenClaw is the canonical Telegram ingress and chat-session owner for `alyx`.
- QQAgent must not call Telegram `setWebhook` for this bot while OpenClaw owns the token.
- QQAgent should expose recharge behavior as an internal action/callback surface consumed from the OpenClaw Telegram flow.
- The existing QQAgent Telegram webhook skeleton is not the production ingress path unless OpenClaw recharge callbacks are later proven blocked and an explicit fallback decision is made.

## Target User Flow

### 1. Entry

Supported entrypoints:

- `/start`
- `/menu`
- `/arsenal`
- `/chat`

Out of scope for the current MVP:

- group entry buttons
- public group launch notices
- deep links from group messages

First screen:

- `代充`
- `对话`
- `我的订单`
- `联系客服`

`代充` opens the Ironblood Arsenal menu:

- `当红爆款`
- `优惠`
- `坦克`
- `金币`
- `集装箱`
- `战令`
- `我的订单`
- `联系客服`

`对话` enters Alyx chat mode:

- ordinary text is treated as an LLM chat message
- `/menu` or `返回主菜单` leaves chat mode
- `代充` button can switch back to the recharge flow
- order/credential collection state has priority over chat mode while an active order is waiting for required fields

### 1A. Main Menu Mode Routing

Telegram must have a first-level mode router similar to the QQ main menu, but button-first:

```text
/start
-> 主菜单
   -> 代充
      -> 军火库分类 / 商品 / 下单
   -> 对话
      -> OpenClaw QQMA session
   -> 我的订单
   -> 联系客服
```

Routing rules:

- callback `tg:v1:mode:recharge` enters recharge browsing
- callback `tg:v1:mode:chat` enters chat mode
- callback `tg:v1:mode:menu` returns to the first-level menu
- text commands `/start`, `/menu`, `菜单`, `返回主菜单` render the first-level menu
- text commands `/arsenal`, `军火库`, `代充` enter recharge mode
- text commands `/chat`, `对话`, `聊天` enter chat mode
- while an order is waiting for server/account/password/payment evidence, expected order input wins over chat
- otherwise free text in chat mode is sent to the QQMA chat bridge

The main menu owner should be the Telegram mode router. The Ironblood Arsenal renderer should only own recharge screens below `代充`.

### 2. Category Browsing

Each category page renders product buttons.

Button labels should be compact:

- `<product_name> | ¥<price>`
- `<family_name> | 多规格`
- `上一页`
- `下一页`
- `返回`

Callback data should carry only a short action and opaque id, not raw product titles or secrets.

Example:

```text
ars:v1:cat:discount:2
ars:v1:prd:SKU023
ars:v1:fam:kame_containers
```

### 3. Product Detail

The detail screen shows:

- product name
- price
- category
- stock / availability if present
- content summary
- optional product screenshot

Buttons:

- `下单`
- `返回列表`
- `联系客服`

Family products render spec buttons before order creation:

- `x1`
- `x3`
- `x5`
- `x10`
- `x20`
- `返回`

### 4. Order Creation

When the user presses `下单`, create an order through the shared order service.

Expected status:

- new order: `pending_pay`

The bot returns an order card:

- order id
- item name
- amount
- payment instructions
- warning that this is a digital WOTB recharge service

Buttons:

- `我已付款`
- `取消订单`
- `联系客服`

### 5. Payment Declaration

When the user presses `我已付款`:

- call the equivalent of `arsenal_orders.declare_paid(order_id, telegram_user_id)`
- move toward credential collection
- notify admin channel / admin user with an order card

If payment screenshot upload is enabled, accept an image before or after the button press and attach it to order evidence.

### 6. Credential Collection

Use buttons for server:

- `ASIA`
- `EU`
- `NA`

Then collect login account and password as text.

Rules:

- never echo the password
- immediately encrypt with the existing `encrypt_secret()` path
- store only encrypted password and password hint
- allow `重新填写账号密码`
- allow `取消订单`

Preferred later upgrade:

- use Telegram WebApp form for server, account, and password in one submission
- keep chat text out of the credential path when possible

### 7. Admin Confirmation

After payment declaration and credential submission, admin receives an order card.

Admin buttons:

- `确认收款并开始代充`
- `驳回付款`
- `要求重填凭据`
- `转人工`
- `取消订单`

`确认收款并开始代充` should call:

```text
confirm_payment(order_id, operator_user_id)
dispatch_order(order_id, operator_user_id)
```

This must reuse the existing runner launch and QQMA intervention path.

### 8. Execution Status

User-facing statuses should be short:

- `已提交订单，等待付款`
- `已收到付款声明，等待确认`
- `凭据已提交，等待处理`
- `已确认收款，代充排队中`
- `代充执行中`
- `已完成，请及时修改密码`
- `已转人工处理`
- `已取消`

Private admin-facing status can include:

- order id
- runner pid
- queue status
- current order status
- artifact path
- failure reason
- whether credentials were cleared

### 9. Completion And Failure

On successful verified logout:

- keep the current runner-owned finalization path
- complete the order through the existing order service
- clear credentials
- notify user
- notify admin

On runner failure or QQMA abort:

- notify admin with exact blocker
- present admin buttons:
  - `重试`
  - `转人工`
  - `重新收集凭据`
  - `取消订单`

Do not auto-cancel paid orders without an explicit operator action or a separately approved policy.

## OpenClaw Telegram QQMA Chat Binding

Telegram chat mode should use the existing OpenClaw Telegram account binding and attach each private Telegram user to an OpenClaw QQMA private session. This gives the bot real-time LLM conversation ability while keeping the recharge engine separate.

Canonical owner:

- Telegram inbound account binding and visible reply delivery: OpenClaw Telegram connector/config
- QQMA session route for Telegram DMs: OpenClaw session routing, with `qqmanageragent` as the target agent
- QQAgent fallback/direct backend only if needed: `openclaw_persistent_backend.generate_reply_via_persistent_session()` and `model_backend.generate_reply()`
- QQAgent route/session helpers for compatibility: `qqma_session_routes.route_key_for()` and `session_key_for_route()`

Preferred implementation:

```text
Telegram private message
-> OpenClaw Telegram binding for @Alyx_leon_2026_bot
-> first-level mode router
   -> 对话: OpenClaw routes text to QQMA session
   -> 代充: OpenClaw invokes QQAgent recharge action/callback surface
-> response through the same Telegram account
```

Fallback implementation if OpenClaw cannot host the required recharge callback surface:

```text
Telegram private message
-> QQAgent Telegram webhook owner
-> 对话 mode calls existing QQMA persistent backend
-> 代充 mode calls QQAgent recharge service
```

The preferred path should be attempted first because it avoids duplicate Telegram ingress and duplicate Telegram-to-LLM ownership.

Recommended fallback/direct payload shape if QQAgent must call the persistent backend itself:

```python
{
    "task_type": "chat",
    "channel": "telegram",
    "message_id": telegram_message_id,
    "current_text": text,
    "user": {
        "user_id": f"telegram:{telegram_user_id}",
        "nickname": telegram_display_name,
    },
    "group": {
        "group_id": "",
    },
    "telegram": {
        "chat_id": telegram_chat_id,
        "username": telegram_username,
    },
}
```

Routing rules:

- each Telegram private user gets a stable private QQMA route, equivalent to `private:<telegram_user_id>`
- Telegram chat must not reuse group QQMA sessions
- Telegram chat must not use the recharge main-control session key
- LLM output is sent back to the same Telegram private chat
- if QQAgent uses the fallback direct backend and the persistent session submit path returns `reply_suppressed`, the Telegram layer should either poll for the final output or send a bounded "处理中" status, depending on the accepted implementation slice
- failures should produce a short user-safe error and a detailed admin/runtime log

State rules:

- chat mode state is separate from order state
- active credential prompts override chat mode
- `/menu` and menu callbacks should cancel only the current chat-mode view, not paid orders
- chat history and memory should follow the existing OpenClaw/QQMA persistent session policy; do not add Telegram-only long-term memory storage in this migration

Tests:

- `对话` button enters chat mode
- free text in chat mode reaches the OpenClaw QQMA Telegram session
- no second Telegram-to-LLM bridge is active for the same bot account
- free text outside chat mode returns menu or support guidance instead of silently invoking LLM
- active credential collection is not routed to LLM
- each Telegram user maps to an isolated private session route

## Channel-Agnostic Service Boundary

Create or extract a thin service layer that both QQ and Telegram can use.

Recommended API shape:

```python
list_categories() -> list[CategoryView]
list_products(category, page) -> ProductPageView
get_product(product_id) -> ProductDetailView
get_family_options(family_id) -> FamilyView
create_order(channel_user, product_id, variant_id=None) -> OrderView
declare_paid(channel_user, order_id, evidence=None) -> OrderView
set_order_server(channel_user, order_id, server) -> OrderView
set_order_login(channel_user, order_id, login_account) -> OrderView
set_order_password(channel_user, order_id, password) -> OrderView
admin_confirm_payment(operator, order_id) -> DispatchView
admin_reject_payment(operator, order_id, reason) -> OrderView
admin_cancel_order(operator, order_id, reason) -> OrderView
admin_return_to_credential_collection(operator, order_id, reason) -> OrderView
```

This service should call existing `arsenal_orders` and dispatch modules. It should not duplicate order storage.

## Telegram Callback Contract

Callback data should be:

- short enough for Telegram callback limits
- versioned
- opaque when referencing mutable entities
- idempotent
- signed or validated against server-side session state for admin actions

Recommended pattern:

```text
tg:v1:<action>:<opaque_id>
ars:v1:<action>:<opaque_id>
adm:v1:<action>:<order_id>:<nonce>
```

Examples:

```text
tg:v1:mode:menu
tg:v1:mode:recharge
tg:v1:mode:chat
ars:v1:cat:discount
ars:v1:prd:SKU023
ars:v1:buy:SKU023
ars:v1:srv:ARM20260808ABC:asia
adm:v1:confirm:ARM20260808ABC:n7k2
adm:v1:manual:ARM20260808ABC:n7k2
```

Admin callbacks must verify:

- operator allowlist
- order status
- nonce/session validity
- duplicate-click idempotency

## Data Model Additions

Avoid a second order database.

Small additions may be needed:

- `channel`: `telegram`
- `channel_user_id`
- `telegram_chat_id`
- `telegram_username`
- `telegram_message_refs`
- `telegram_mode`: `main_menu`, `recharge`, or `chat`
- `telegram_qqma_session_key`
- `telegram_last_chat_message_id`
- `payment_evidence`
- `admin_action_nonce`

These should be additive fields on existing order/session state where practical.

## Security Rules

- never store the Telegram bot token outside the local secret env
- never log password plaintext
- never echo password plaintext to user or admin
- redact callback payloads in audit logs if they can contain user input
- make admin actions allowlist-only
- do not expose runner artifact paths to customers
- send product/order status to the customer, detailed runner evidence to admin only
- credentials must be cleared on completion/cancel exactly like the current order path
- never route password/account credential prompts to the LLM chat bridge
- do not mix Telegram chat mode with QQ group sessions or recharge main-control sessions

## Implementation Stages

### Stage 0 - Inventory And Contract Freeze

Acceptance:

- confirm current catalog source path: done
- confirm current order API calls used by QQ private menu: done
- confirm whether `@Alyx_leon_2026_bot` should be registered as an OpenClaw Telegram account and become the single inbound owner: done, OpenClaw owns inbound via polling
- confirm current OpenClaw Telegram binding route to `qqmanageragent`: done
- confirm Telegram private user to QQMA private session route policy inside OpenClaw: done, `agent:qqmanageragent:telegram:alyx:direct:<telegram_user_id>`
- confirm whether OpenClaw can host recharge mode callbacks directly or should call a QQAgent internal recharge API: next implementation decision, preferred path is OpenClaw calling QQAgent internal recharge API/action
- confirm admin operator ids and target private admin chat/user: pending
- confirm payment copy and QR/payment evidence policy
- confirm whether MVP uses text credential collection or Telegram WebApp

Deliverables:

- this plan accepted or amended: done
- Alyx OpenClaw Telegram binding: done
- QQMA chat smoke through Alyx private DM: done

### Stage 1 - Shared Arsenal Service

Acceptance:

- category list, product list, product detail, family variants are available without QQ text parsing
- create order and declare paid work through existing `arsenal_orders`
- credential collection writes to the existing encrypted fields
- no duplicate order storage

Tests:

- product list view
- family variant selection
- create order
- declare paid
- server/account/password collection
- cancellation

### Stage 2 - Telegram Bot Skeleton

Acceptance:

- bot reads token from `/home/leon/.config/qqagent-telegram-recharge.env`
- `/start` renders the first-level menu with `代充` and `对话`
- `/arsenal` and `代充` enter recharge browsing
- `/chat` and `对话` enter chat mode
- inline keyboard callback routing works
- callback idempotency and stale callback handling work
- user sessions are isolated by Telegram user id

Tests:

- webhook or polling update normalization
- first-level mode menu rendering
- button callback routing
- mode switch callback routing
- invalid/stale callback rejection
- private chat only for customer ordering

### Stage 2A - OpenClaw Telegram QQMA Chat MVP

Acceptance:

- raw Alyx private text reaches QQMA through the existing OpenClaw Telegram binding: done
- each Telegram private user maps to an isolated private QQMA route/session: done for `5689208206`
- LLM replies are returned to the same Telegram private chat: done
- `对话` mode sends free text through the existing OpenClaw Telegram binding to QQMA
- `/menu` and `代充` leave chat mode cleanly
- active order input states are not routed to LLM
- failures produce a short user-facing message and detailed runtime log

Tests:

- OpenClaw receives Telegram text for the Alyx bot account: passed
- the active route target is `qqmanageragent`: passed
- Telegram user id is used in the private route key: passed
- Alyx returns a Telegram reply to the same private chat: passed
- non-chat free text does not call the LLM backend
- credential collection suppresses chat routing
- OpenClaw binding failure is handled without losing session/order state

### Stage 3 - Customer Order MVP

Acceptance:

- browse category
- view product
- choose variant
- create order
- mark paid
- choose server
- submit account and password
- view current order status
- cancel before processing

Tests:

- full customer order path
- wrong server rejected
- password is encrypted and not echoed
- duplicate button presses do not create duplicate orders

### Stage 4 - Admin Console In Telegram

Acceptance:

- admin receives order card after paid declaration / credential submission
- admin can confirm payment and launch runner
- admin can reject payment
- admin can return order to credential collection
- admin can cancel
- admin can mark manual handling

Tests:

- admin allowlist
- confirm payment dispatches exactly one runner
- duplicate confirm click is idempotent
- wrong status actions are rejected

### Stage 5 - Runner Integration And Notifications

Acceptance:

- confirmed Telegram order starts existing runner
- status changes notify user and admin
- completion clears credentials
- abort/failure notifies admin with next-action buttons
- paid orders are not auto-cancelled on runner failure

Tests:

- dry-run dispatch
- fake runner success finalization
- fake runner abort
- credential clearing
- queue behavior when another order is processing

### Stage 6 - Product Media And Private Navigation Upgrade

Acceptance:

- product screenshots render in Telegram where available
- private product navigation supports direct product/category links generated inside the bot
- customer status page supports `我的订单`

Tests:

- media send
- missing media fallback
- private navigation callback parse

### Stage 7 - Optional WebApp Credential Form

Acceptance:

- Telegram WebApp submits server/account/password
- payload is verified
- credentials are encrypted through the same order path
- chat-based credential collection remains as fallback or is disabled by policy

Tests:

- signed WebApp payload verification
- expired form rejection
- credential overwrite path

## Estimated Effort

- recharge MVP with chat-text credentials: 2-4 days
- QQMA chat MVP after bot skeleton: 0.5-1 day if using the existing OpenClaw Telegram binding; 1-2 days if QQAgent must use the fallback direct backend
- combined private bot MVP with `代充 / 对话` mode selection: 3-5 days
- production-ready button bot with admin console and chat bridge: 6-10 days
- production-ready plus WebApp credential form: 9-14 days

The largest risk is not the recharge runner. The largest risk is choosing one Telegram ingress owner and keeping the channel adapter clean without duplicating the QQ text-menu state machine or creating a second LLM/session backend.

## Open Decisions

- Should customer credential collection use chat text for MVP or WebApp from day one?
- Which Telegram private chat/user receives admin order cards?
- Should payment proof image be mandatory before `我已付款`?
- Should Telegram customer order ids share the `ARM...` namespace or include a channel prefix?
- Should private bot messages use product photos in the first MVP, or text-only cards first?
- Should Telegram chat inherit QQ private quota / merit rules, or be free during the initial private MVP?

Resolved decisions:

- `@Alyx_leon_2026_bot` is added to OpenClaw Telegram accounts as the single inbound owner.
- QQAgent must not own the Telegram webhook for Alyx in the main path.
- QQMA chat must use OpenClaw Telegram binding, not a second QQAgent Telegram-to-LLM bridge.
- The current MVP remains private chat only; no group entry, group checkout, or group deep-link flow.

## Next Implementation Plan

### Next Slice 1 - OpenClaw Mode Router For Alyx

Goal:

- Add a first-level private DM router for Alyx with `代充`, `对话`, `我的订单`, and `联系客服`.

Main path:

- OpenClaw Telegram account `alyx` remains the single inbound owner.
- The router decides whether a private message/callback belongs to chat or recharge.
- Chat text continues to route to `qqmanageragent`.
- Recharge callbacks call QQAgent internal recharge action/API.

Acceptance:

- `/start` or menu action renders the first-level menu.
- `对话` keeps the current QQMA chat behavior.
- `代充` enters the recharge browsing flow without handing the text to QQMA.
- Free text outside chat mode returns menu/help instead of accidental QQMA chat.
- Active recharge input states override chat.

### Next Slice 2 - QQAgent Recharge Action Surface

Goal:

- Expose the existing Ironblood Arsenal catalog/order functions through a small internal action/callback API that OpenClaw can call.

Main path:

- Reuse `arsenal_catalog.py` and `arsenal_orders.py`.
- Do not create a second Telegram bot runtime in QQAgent.
- Do not duplicate the QQ numeric reply state machine.

Acceptance:

- list categories
- list products
- render product detail
- create `pending_pay` order for Telegram channel user
- idempotent callback handling

### Next Slice 3 - Customer Order MVP

Goal:

- Complete the private DM customer path from product button to credentials submitted.

Acceptance:

- product detail has `下单`
- order card has `我已付款` and `取消订单`
- server is selected by button
- account/password are collected as text
- password is encrypted through existing order code and never echoed

### Next Slice 4 - Admin Confirmation And Runner Dispatch

Goal:

- Let the admin confirm payment and start the existing runner from Telegram.

Acceptance:

- admin order card is sent to the configured private admin target
- `确认收款并开始代充` calls existing payment confirm and dispatch path
- duplicate admin clicks are idempotent
- runner success/failure notifications return to user/admin
- credentials are cleared on verified completion

## First Implementation Slice

Tracer-bullet goal:

One private Telegram user can choose between `代充` and `对话`. The recharge branch can order one product and dispatch through the existing runner without using any QQ numeric reply path. The chat branch can send one free-text message through the existing OpenClaw Telegram binding to QQMA and receive the reply in Telegram.

Scope:

- first-level mode menu
- one category
- one product
- one price
- one customer
- one admin
- one OpenClaw-routed private QQMA chat session per Telegram user
- dry-run runner first, then real runner after approval

Expected path:

```text
/start
-> 代充
-> product button
-> 下单
-> 我已付款
-> ASIA/EU/NA
-> account text
-> password text
-> admin 确认收款并开始代充
-> existing dispatch_order()
-> runner status notification

/start
-> 对话
-> user free text
-> existing OpenClaw Telegram binding to QQMA session
-> Telegram reply
-> 返回主菜单
```
