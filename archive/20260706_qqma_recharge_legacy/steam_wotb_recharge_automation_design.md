# Steam WOTB 自动化充值脚本设计

## 目标

设计一个可审计、可暂停、可回滚的自动化充值流程，用于在 Windows 环境中通过 Steam 启动《坦克世界闪电战》，登录用户账号，定位目标商品，完成购买流程，并向 master 返回充值结果。

核心策略是双层自动化：

1. 优先使用 Windows 原生界面控制能力执行窗口定位、输入、点击和状态等待。
2. 如果原生控制无法覆盖 Steam 或游戏内界面，则降级为截图、识图、虚拟键盘、网格化窗口和模拟指针。

付款动作必须经过风控闸门，不允许在信息不确定时继续自动点击。

## 边界

主路径：

- Windows UI 控制探测、窗口绑定、游戏启动、截图识别、登录、商店导航、商品定位、付款页识别、订单完成识别、登出和通知。

明确不在第一版实现：

- 绕过验证码、二次验证、风控验证或平台限制。
- 无条件全自动付款。
- 长期保存用户账号密码。
- 对非白名单商品、未知价格、未知付款页面继续执行付款。

## 总体架构

```text
QQA user_order_intake
  -> master payment confirmation gate
  -> QQMA recharge dedicated session
      -> recharge_state_machine
          -> windows_ui_controller
          -> vision_controller
          -> screen_recognizer
          -> secret_session
          -> audit_logger
          -> master_notifier
```

模块职责：

- `QQA user_order_intake`：接收用户自然语言订单，整理为待确认订单，不直接执行游戏控制。
- `master payment confirmation gate`：收款确认门。QQA 只有在 master 回复精确格式 `确认收款 <ARM订单号>`，且 ARM 订单号与待确认订单一致后，才可以生成并派发 QQMA 任务 JSON。
- `QQMA recharge dedicated session`：代充任务的 agent 执行上下文，接收 QQA JSON，明确目标、调度脚本、保留审计链，并向 master 汇报。
- `recharge_state_machine`：唯一流程 owner，负责状态转换、超时、重试、暂停和失败上报。
- `windows_ui_controller`：优先控制层，封装 pywinauto/UI Automation/WinAppDriver/AutoHotkey/PowerShell 窗口控制。
- `vision_controller`：备用控制层，封装窗口截图、全屏截图、网格点击、虚拟键盘、剪贴板输入和坐标换算。
- `screen_recognizer`：识别 Steam、WOTB 登录页、商店页、商品页、付款页、完成页、异常页。
- `secret_session`：一次性凭据注入、内存生命周期、剪贴板清理。
- `audit_logger`：关键页面截图、状态事件、订单证据，敏感区域遮挡。
- `master_notifier`：向 master 请求确认、发送成功/失败报告。

## QQMA 代充五阶段主路径

生产流程必须收束为一个 agent 自主操作链路：QQA 负责接收用户订单、等待 master 收款确认、派发 JSON 和用户侧转发；QQMA 使用专用 session 执行代充任务；Windows/WOTB 控制统一通过工程化脚本完成，不再依赖临场手工点击路径。

### 阶段 1：QQA 收款确认后派发，QQMA 接收需求

QQA 先生成待确认订单，但不得直接派发给 QQMA。唯一放行条件是 master 对同一个 ARM 订单号回复：

```text
确认收款 ARM订单号
```

其中 `ARM订单号` 必须与待确认订单的 `source_order_id` 完全一致。格式不一致、订单号不一致、未确认收款、或只说“已收款/收到/确认”等非精确文本时，QQA 必须停在 `waiting_master_payment_confirmation`，不能派发 JSON。

收款确认通过后，输入由 QQA 传入 JSON，不使用自由文本拼接作为执行依据：

```json
{
  "task_id": "string",
  "source_order_id": "string",
  "user_id": "string",
  "account_label": "masked-account",
  "username_secret_ref": "session-secret",
  "password_secret_ref": "session-secret",
  "target_product_name": "string",
  "expected_usd_price": "3.99",
  "max_usd_price": "3.99",
  "region": "string",
  "payment_confirmation": {
    "confirmed": true,
    "confirmed_order_id": "ARM订单号",
    "confirmed_at": "iso8601",
    "required_master_reply": "确认收款 ARM订单号"
  },
  "order_authorization": {
    "authorized": true,
    "expires_at": "iso8601",
    "whitelist_product_id": "string"
  }
}
```

阶段验收：

- QQA 未收到精确 `确认收款 <ARM订单号>` 前，不生成、不派发 QQMA JSON。
- master 确认中的 ARM 订单号必须等于 `source_order_id`。
- JSON 字段完整，任务 ID、账号标识、目标商品、美元价格或上限、授权有效期存在。
- QQMA 明确拒绝缺少商品名、价格上限、账号 secret、收款确认、订单授权的任务。

入口校验 owner：`scripts/steam_wotb_qqma_task_schema.py`。QQMA 专用 recharge session 在打开游戏或读取任何 secret 前，必须先通过该校验器；缺字段、未收款确认、ARM 订单不一致、订单授权过期、原始账号/密码字段混入时，状态停在 `qqma_task_rejected`。

### 阶段 2：解析需求并登录

QQMA 明确任务目标后调用标准脚本链：

1. `steam_wotb_recharge_probe.py` 确认可用 Windows/Steam/WOTB 控制路径。
2. `steam_wotb_login_once.py` 打开或定位登录页。
3. 复用已成功路径：截图识别邮箱/密码输入栏和登录按钮，使用检测到的输入栏文本锚点聚焦，发送窗口消息点击脉冲，再使用 `WM_CHAR` 写入 Unity 输入框，凭据只从本次 secret/session stdin 注入。
4. 登录后采样并识别 `lobby_page`。

阶段验收：

- 后续登录操作必须复用 `steam_wotb_login_once.py` 的截图锚定输入栏 + `WM_CHAR` 输入主路径。
- 不允许回退到固定坐标邮箱/密码输入。
- 计时复现必须输出不含凭据的 timing JSON，至少包含窗口聚焦、截图、控件识别、邮箱填入、密码填入、提交和登录页退出等待耗时。
- 登录后能识别大厅；失败时上报错误截图，不继续商店/付款。

### 阶段 3：商店导航与目标商品命中

QQMA 调用安全动作计划器进入商店，在多个栏目中切换并寻找目标商品：

1. 打开商店页并采样 `shop_page`。
2. 在栏目间切换，生成候选商品列表。
3. 只接受 USD/cash 商品候选；金币商品、金币购买按钮、金币余额只作为排除信号。
4. 命中目标商品后进入商品详情，采样 `product_page`。

阶段验收：

- 商品名和美元价格至少双信号匹配用户需求。
- 目标商品不匹配、价格超过上限、页面 unknown 时停机上报。
- 当前已完成基础验证：登录后进入商店，采到 USD 商品详情页。

### 阶段 4：购买与 Steam 付款页校验

该阶段只在本次任务订单授权有效时执行，不做全局永久放行：

1. 点击游戏内目标商品购买按钮。
2. 等待 Steam 付款页出现并采样。
3. 再次识别商品名、价格、账号/订单上下文，确认与 QQA JSON 需求一致。
4. 识别并点击 Steam 付款页付款按钮。
5. 等待付款成功或订单完成页，保存确认截图。

阶段验收：

- 付款页商品名、价格、付款方式、任务授权必须全部匹配。
- 付款点击只允许执行一次；失败或状态不明不自动重复点击。
- 付款成功必须有完成页或到账证据截图。

### 阶段 5：登出、回传 master、再由 QQA 通知用户

1. QQMA 登出当前游戏账号，回到登录页或确认已退出当前账号。
2. QQMA 向 master 发送任务完成报告、商品/价格摘要、审计截图和结果状态。
3. master 确认后，QQA 再转发订单完成信息给用户。

阶段验收：

- 任务结束后不遗留用户账号登录态。
- QQA 面向用户只发送 master 确认后的完成信息。
- 审计截图遮挡敏感登录/付款信息，但保留商品、价格和完成状态证据。

## 自动化控制层

### 第一层：Windows 原生控制

启动时先探测以下能力：

- Steam 启动参数是否可用。
- 是否能拿到 Steam/WOTB 窗口句柄。
- 是否能读取窗口标题、进程名、尺寸和位置。
- 是否能通过 UI Automation 读取控件树。
- 是否能稳定聚焦窗口并执行键鼠事件。

优先级：

1. Steam URI 或命令行启动游戏。
2. 窗口句柄绑定和前台聚焦。
3. UI Automation 控件定位和操作。
4. AutoHotkey/PowerShell/Win32 API 坐标点击。

只要游戏内控件树不可读，就进入视觉路径；不要在原生控制层堆叠猜测逻辑。

### 第二层：视觉自动化

视觉路径只接受窗口区域或全屏截图作为输入，输出结构化识别结果和目标热区：

```text
screen_id: login_page | shop_page | product_page | payment_page | order_done | unknown
confidence: 0.00-1.00
anchors: [text, icon, region, color, template]
actions: [click_region, type_text, wait, ask_master, stop]
```

窗口区域网格化：

- 默认 12x8 网格，用于粗定位。
- 对商品卡、按钮、输入框使用二级细分网格。
- 识别器只输出目标区域，执行器负责换算窗口坐标。

输入策略：

1. 优先粘贴账号和密码，降低键入错误。
2. 粘贴失败时使用逐字键入。
3. 如果输入框捕获异常，再使用虚拟键盘或网格选区输入。
4. 登录结束后立即清理剪贴板。

## 状态机

```text
INIT
  -> LAUNCH_GAME
  -> LOCATE_WINDOW
  -> LOGIN
  -> OPEN_SHOP
  -> FIND_PRODUCT
  -> BUY_CONFIRM
  -> PAYMENT_GATE
  -> PAY
  -> VERIFY_ORDER
  -> LOGOUT
  -> REPORT
```

### INIT

检查：

- Windows 自动化依赖可用。
- Steam 可启动。
- 分辨率、缩放比例、网络状态可记录。
- 任务包含账号、密码、目标商品、期望价格或价格上限。
- master 确认策略存在。

失败条件：

- 缺少账号、密码、目标商品。
- 没有可用窗口控制能力且无法截图。
- 缺少付款确认策略。

### LAUNCH_GAME

动作：

- 通过 Steam 启动《坦克世界闪电战》。
- 等待 Steam 或游戏进程出现。
- 捕获初始窗口截图。

成功条件：

- 识别到 WOTB 窗口或可疑游戏窗口。

失败条件：

- 超时未出现窗口。
- Steam 报错、更新阻塞、登录 Steam 失败。

### LOCATE_WINDOW

动作：

- 绑定窗口句柄。
- 记录窗口位置和尺寸。
- 将后续截图限制在窗口区域。

成功条件：

- 识别出稳定窗口区域。

失败条件：

- 多窗口冲突无法判定。
- 窗口最小化或不可见。

### LOGIN

动作：

- 识别登录页。
- 输入账号密码。
- 点击登录。
- 等待登录结果。

成功条件：

- 识别进入大厅、主页或已登录状态。

暂停条件：

- 二次验证。
- 验证码。
- 异地登录确认。
- 密码错误或账号异常。

### OPEN_SHOP

动作：

- 识别大厅导航。
- 找到商店入口。
- 点击进入商店。

成功条件：

- 识别商店页。

失败条件：

- 商店入口不存在。
- 网络加载失败。
- 页面识别置信度低于阈值。

### FIND_PRODUCT

动作：

- 根据商品名、美元价格、图标、分类、页面位置寻找目标商品。
- 只允许对齐美元现金购买商品；金币购买、金币余额、金币商店按钮全部是排除项。
- 支持翻页或滚动，但次数有限。

成功条件：

- 商品至少命中两个信号，例如商品名 + 美元价格，或图标 + 美元价格。
- 目标必须带 `USD`、`$`、美元文案或可映射到美元商品清单；只有金币价格时不得视为目标商品。

失败条件：

- 多个候选无法区分。
- 价格超出任务上限。
- 商品缺货或不可购买。
- 页面只出现金币购买商品。

### BUY_CONFIRM

动作：

- 点击购买前生成摘要：
  - 用户账号标识。
  - 目标商品。
  - 识别价格。
  - 商品截图。
  - 付款方式候选。

成功条件：

- master 返回确认。

失败条件：

- master 拒绝。
- 摘要缺少商品或价格。

### PAYMENT_GATE

动作：

- 识别付款页。
- 二次校验商品、价格、账号、付款方式。
- 检查白名单商品、价格上限和任务限额。

成功条件：

- master 已确认。
- 页面识别置信度达标。
- 商品和价格完全匹配。

停止条件：

- 未知付款页。
- 价格变化。
- 商品名变化。
- 付款方式异常。

### PAY

动作：

- 执行付款点击。
- 不在付款动作失败后自动重复点击。

成功条件：

- 页面进入订单完成、支付处理中或明确成功状态。

失败条件：

- 支付失败。
- 页面无响应。
- 出现未知弹窗。

### VERIFY_ORDER

动作：

- 识别订单完成状态。
- 提取订单号、成功提示、商品到账提示。
- 保存完成截图。

成功条件：

- 完成页或到账提示识别达标。

失败条件：

- 无法确认支付成功。
- 支付成功但商品未到账，需要人工复核。

### LOGOUT

动作：

- 登出游戏账号。
- 清理剪贴板和敏感内存。
- 关闭或重置游戏窗口。

成功条件：

- 回到登录页或确认账号已退出。

失败条件：

- 登出入口不可识别，转人工接管。

### REPORT

成功报告包含：

- 任务 ID。
- 用户账号脱敏标识。
- 商品名。
- 识别价格。
- 订单号或完成截图。
- 开始/结束时间。
- 自动化路径：原生控制或视觉控制。

失败报告包含：

- 失败状态。
- 失败原因。
- 最后一张安全截图。
- 是否需要人工接管。
- 是否已发生付款动作。

## 风控规则

硬性停止：

- 验证码、二次验证、账号异常。
- 商品名或价格无法确认。
- 付款页识别置信度不足。
- 价格超过任务上限。
- 出现未知支付弹窗。
- 付款点击后状态不明。

付款前必须满足：

- 目标商品在白名单中。
- 价格等于预期或低于价格上限。
- master 已确认本次订单。
- 截图审计已保存。
- 识别器命中至少两个独立信号。

无人值守授权策略：

- 测试期保留登录、页面切换、商品定位、购买和付款的分层授权门，便于隔离风险。
- 生产自动化期，登录、页面切换和商品定位可由任务级预授权自动放行。
- 购买和付款不做全局永久放行；它们只能由本次任务的订单授权放行。
- 订单授权必须绑定：账号标识、目标商品、美元价格或价格上限、商品白名单、任务 ID、有效期和审计截图。
- 任务授权过期、价格不符、商品不符、页面未知、付款方式未知时，仍然停机上报。

敏感信息处理：

- 账号密码只在本次任务内存中存在。
- 不写入日志。
- 不写入截图文件名。
- 使用剪贴板后立即清空。
- 审计截图遮挡登录输入框和付款敏感区域。

## 数据结构草案

```yaml
RechargeTask:
  task_id: string
  account_label: string
  username_secret_ref: string
  password_secret_ref: string
  product_name: string
  expected_price: string
  max_price: string
  region: string
  require_master_confirm: true

ScreenObservation:
  state: string
  screen_id: string
  confidence: float
  window_rect: [x, y, width, height]
  anchors: list
  screenshot_ref: string

ActionResult:
  action: string
  ok: bool
  reason: string
  next_state: string
  audit_refs: list
```

## 模块接口草案

```python
class WindowController:
    def launch_game(self) -> ActionResult: ...
    def locate_window(self) -> ScreenObservation: ...
    def focus_window(self) -> ActionResult: ...
    def click_region(self, region_id: str) -> ActionResult: ...
    def type_secret(self, secret_ref: str) -> ActionResult: ...

class ScreenRecognizer:
    def classify(self, screenshot_ref: str) -> ScreenObservation: ...
    def find_product(self, screenshot_ref: str, product_name: str) -> ScreenObservation: ...
    def verify_payment_page(self, screenshot_ref: str, task: RechargeTask) -> ScreenObservation: ...
    def verify_order_done(self, screenshot_ref: str) -> ScreenObservation: ...

class RechargeFlow:
    def run(self, task: RechargeTask) -> ActionResult: ...
    def pause_for_master(self, reason: str, observation: ScreenObservation) -> ActionResult: ...
    def stop(self, reason: str, observation: ScreenObservation) -> ActionResult: ...
```

## MVP 执行顺序

### M0：环境探测

交付：

- 探测 Windows 控制方法可用性。
- 探测 Steam 启动方式。
- 生成窗口句柄和截图能力报告。

验收：

- 能打开或识别 Steam/WOTB 窗口。
- 能输出窗口坐标和截图。

### M1：窗口与页面识别

交付：

- WOTB 启动、窗口定位、登录页/大厅/商店页识别。
- 不输入真实账号，不付款。

验收：

- 每个页面输出 `screen_id` 和置信度。
- 未知页面可停止并上报。

### M2：登录与登出

交付：

- 非付款点击计划器：把网格 cell 或窗口相对点位映射为窗口绝对坐标，默认只 dry-run。
- 动作守门：付款页、订单完成页、购买/付款文本、金币商品全部拒绝；登录页动作需要单独显式授权。
- 使用测试账号完成登录和登出。
- 支持验证码/二次验证暂停。

验收：

- 未显式允许时不会移动鼠标。
- 未显式允许登录时不会点击登录页按钮。
- 任何购买、付款或金币商品动作都不能生成可执行计划。
- 登录成功后能识别大厅。
- 任务结束能回到登录页或确认退出。

### M3：商品定位

交付：

- 商店入口识别。
- 目标商品候选识别。
- 商品摘要生成。

验收：

- 只输出候选商品，不点击购买。
- 商品名和美元价格至少双信号确认。
- 金币购买商品必须被识别为排除项；不能作为候选商品进入 M4。

### M4：购买前确认

交付：

- 点击购买前生成 master 确认消息。
- master 确认后才允许进入购买动作。

验收：

- 未确认时不会点击购买。
- 确认消息包含商品、价格、账号脱敏标识和截图引用。

### M5：付款页识别

交付：

- 识别付款页。
- 校验商品、价格、付款方式。
- 默认人工接管付款。

验收：

- 未知付款页停止。
- 价格变化停止。

### M6：受限自动付款

交付：

- 白名单商品和限额内，在本次任务订单授权存在时可执行付款点击。
- 付款后识别订单完成。
- 发送 master 成功/失败报告。

验收：

- 付款前必须存在本次任务订单授权记录；测试期来自 master 确认，生产期可来自预授权任务。
- 付款失败不自动重复点击。
- 成功报告包含订单证据。

## 第一阶段设计结论

第一版不应把“点击付款”做成默认自动动作。正确主路径是：

1. 先证明 Windows 控制和视觉识别能稳定定位窗口和页面。
2. 再证明登录、商店、商品定位可重复。
3. 然后接入任务级订单授权、商品白名单和限额。
4. 最后才开放白名单、限额内、任务授权内的自动购买/付款。

这样能保留自动化效率，同时避免误购、错号、错商品、错价格和付款状态不明的问题。

## 下一步计划

当前已部分完成 QQMA 五阶段中的阶段 2 和阶段 3：可在当前 Windows 主机启动/定位 WOTB，复用截图锚定邮箱/密码输入栏 + `WM_CHAR` 的标准登录路径进入大厅，并从大厅进入商店和 USD 商品详情页。下一步按以下顺序推进：

1. 已完成：固化 QQA 派单门：接入 `steam_wotb_qqa_dispatch_gate.py`，只有 master 精确回复 `确认收款 <ARM订单号>` 且订单号匹配时，才输出 QQMA dispatch JSON。
2. 已完成：固化任务入口：新增 `steam_wotb_qqma_task_schema.py`，拒绝缺少账号 secret、目标商品、美元价格上限、收款确认、订单授权的任务。
3. 已完成：固化登录主路径：`steam_wotb_login_once.py` 是唯一登录 owner，默认输入路径为截图识别输入栏 + 窗口消息点击脉冲 + `WM_CHAR`；临场补邮箱/密码的 append 调试 CLI 已清理，agent 视觉只作为显式复核包。
4. 商品搜索自动化：实现多栏目切换、候选卡片提取、USD/cash 商品过滤、商品名/价格双信号匹配和失败上报。
5. 购买前校验：实现游戏内商品详情页的购买按钮定位，但执行前必须校验任务授权、商品白名单、价格上限和当前截图。
6. Steam 付款页识别：采集并识别 Steam 付款页，建立商品名/价格/付款方式二次校验，不通过则停机。
7. 受限付款执行：在本次订单授权有效、白名单和价格一致时点击一次付款按钮，保存付款前、付款后、完成页截图；失败或状态不明不重试付款。
8. 登出与回传：实现登出/回登录页检查，QQMA 向 master 汇报，master 确认后由 QQA 转发用户完成通知。

### QQ 端实际购买测试模式

当前 QQ 端实测的终点是 Steam 授权页，并且必须露出最终“授权”按钮；测试模式不点击最终授权按钮。正式测试任务必须走 `artifacts/qqma_recharge_runs/<task_id>_dispatch.json`，先由 `scripts/steam_wotb_qqma_task_schema.py` 校验，再由 `scripts/steam_wotb_recharge_flow.py --task-json ...` 进入 `qq_order_to_steam_authorization_page` 模式。

该模式的 canonical runner 是 `scripts/steam_wotb_store_page_runner.py`：登录后每一步都必须由当前截图的 `agent_decision` 驱动，商品相关命令必须携带本轮 `target_product_name`，并且 agent 识别商品名、USD 价格、dispatch 目标三者一致后才能继续。测试 dispatch 中不得包含 `final_purchase_execution`；即使 Steam 页商品名和价格双信号一致，也必须继续滚动/定位到最终“授权”按钮可见，随后停住回报，不生成最终 `confirm_payment` 点击。

## M0 执行设计

M0 只验证环境和控制能力，不处理真实账号、不进入付款链路。

当前 M0 探测器：

- 脚本：`scripts/steam_wotb_recharge_probe.py`
- 最新报告：`artifacts/steam_wotb_probe_latest.json`
- 运行命令：`python3 scripts/steam_wotb_recharge_probe.py --pretty --output artifacts/steam_wotb_probe_latest.json`

M1 前置脚本：

- 页面样本采集：`scripts/steam_wotb_capture_sample.py`
- 状态机 dry-run：`scripts/steam_wotb_recharge_flow.py`
- 离线页面识别：`scripts/steam_wotb_screen_recognizer.py`
- 批量页面识别：`scripts/steam_wotb_recognize_samples.py`
- 网格热区预览：`scripts/steam_wotb_grid_overlay.py`
- QQA 派单收款确认门：`scripts/steam_wotb_qqa_dispatch_gate.py`
- M2 安全动作计划：`scripts/steam_wotb_safe_action_plan.py`
- 一次性登录提交：`scripts/steam_wotb_login_once.py`
- Windows 采样包生成：`scripts/steam_wotb_prepare_windows_bundle.py`
- 工具回归测试：`scripts/test_steam_wotb_recharge_tools.py`
- Windows 运行手册：`docs/steam_wotb_windows_m0_m1_runbook.md`

### 探测项

```text
WindowsControlProbe
  - os_version
  - python_version
  - steam_installed
  - steam_executable
  - steam_uri_supported
  - wotb_app_id_or_launch_target
  - pywinauto_available
  - uia_available
  - win32gui_available
  - autohotkey_available
  - screenshot_available
  - active_windows
  - candidate_game_windows
```

### 输出报告

```yaml
ProbeReport:
  ok: bool
  preferred_control_path: windows_ui | vision | blocked
  blockers:
    - string
  windows:
    - title: string
      process: string
      pid: int
      rect: [x, y, width, height]
  capabilities:
    launch_steam: bool
    locate_window: bool
    focus_window: bool
    capture_window: bool
    click_window: bool
    type_text: bool
```

### 成功标准

- 能确认 Steam 是否存在。
- 能确认 WOTB 启动方式是否存在。
- 能列出当前窗口并筛选 Steam/WOTB 候选窗口。
- 能完成至少一种截图路径：窗口截图或全屏截图。
- 能给出后续应该走 `windows_ui` 还是 `vision`。

### 失败标准

- 无法访问 Windows 图形会话。
- Steam 不存在且没有安装路径。
- 无法截图。
- 无法执行任何前台窗口输入或点击。

### M0 后续动作

M0 完成后才进入 M1：

1. 如果 `preferred_control_path = windows_ui`，优先写 UIA/Win32 窗口绑定。
2. 如果 `preferred_control_path = vision`，优先写截图、OCR、模板匹配和网格点击。
3. 如果 `preferred_control_path = blocked`，只向 master 报告缺失依赖，不继续自动化。

## 立即可执行任务清单

1. 已完成：建立脚本目录和 M0 探测器。
2. 已完成：实现 Windows 图形会话/Steam/截图能力检测。
3. 已完成：输出 `ProbeReport` JSON。
4. 已完成：建立 Windows M0/M1 运行手册。
5. 已完成：建立 M1 页面样本采集脚本。
6. 已完成：建立充值状态机 dry-run 脚本，M0 blocked 时停在 `INIT`。
7. 已完成：建立离线页面识别脚本，读取截图或采集元数据并输出 `ScreenObservation`。
8. 已完成：建立网格热区预览脚本，输出 12x8 默认网格坐标和叠加图。
9. 已完成：建立批量样本识别脚本，输出识别汇总和 unknown 清单。
10. 已完成：建立独立回归测试，覆盖 blocked 流程、dry-run 边界、metadata/filename 识别、unknown 汇总、网格坐标。
11. 已完成：建立 Windows M0/M1 采样包生成脚本，输出 bundle 目录、zip、README、PowerShell 引导入口和 manifest 校验清单；该路径只作为跨主机备用。
12. 已完成：当前宿主机直接从 WSL 调 Windows PowerShell 跑 M0/M1，无需用户搬运 zip。
13. 已完成：使用标准登录路径进入大厅，采集大厅、商店和 USD 商品详情页样本。
14. 下一步：接入 QQMA 专用 session 任务 JSON、商品搜索自动化、Steam 付款页识别和订单授权执行链。

## 当前 M0 运行结果

本工作区运行环境是 WSL/Linux，不是 Windows GUI 游戏主机，因此探测结果为 `blocked`。这是预期结果，不代表脚本失败。

已确认：

- 脚本可执行并能输出 JSON。
- 当前环境不是 Windows。
- 当前环境找不到 Steam 启动路径。
- 当前环境无法完成可用截图。

后续必须在 Windows 游戏主机运行同一脚本，才进入 M1。

本机也验证了 M1 前置脚本的安全边界：

- `scripts/steam_wotb_recharge_flow.py` 读取本机 blocked 报告后停在 `INIT`。
- `scripts/steam_wotb_capture_sample.py` 在 WSL 无图形环境下只输出 blocked 元数据，不执行任何点击或输入。
- `scripts/steam_wotb_screen_recognizer.py` 可读取采集元数据并输出 `ScreenObservation`；本机未知样本输出 `screen_id=unknown`。
- `scripts/steam_wotb_grid_overlay.py` 可生成 12x8 网格坐标和叠加图；本机使用非游戏图片完成工具验证。
- `scripts/steam_wotb_recognize_samples.py` 可批量识别样本目录；本机只有 unknown 元数据，因此汇总结果为 `ok=false`、`unknown=1`，符合预期。
- `scripts/steam_wotb_safe_action_plan.py` 可把网格 cell 或窗口相对点映射成窗口绝对坐标，默认 dry-run，并阻止未授权登录、购买、付款、金币商品和付款页动作。
- `scripts/steam_wotb_login_once.py` 可在显式授权后提交一次登录；凭据从 stdin 进入当前进程，不作为命令参数，也不写入文件。
- `scripts/steam_wotb_prepare_windows_bundle.py` 可生成 Windows 采样包，包含 PowerShell 引导入口、manifest 校验清单和 zip；当前同主机任务不走该主路径，只作为跨主机备用。
- 当前宿主 Windows 侧已直接运行 M0：Steam 存在，WOTB app id 为 `444200`，截图可用，`win32gui/win32api` 可用，首选路径为 `vision`。
- DPI awareness 已加入探测和采样脚本，避免 Windows 缩放导致窗口坐标与截图像素错位。
- 已通过 Steam URI 启动 `WoT Blitz`；当前会话已用标准登录路径进入大厅。
- 授权登录测试修正了输入栏定位问题：`scripts/steam_wotb_login_once.py` 是唯一登录 owner，后续登录操作都必须复用从当前截图识别邮箱/密码输入栏和登录按钮、再使用 `WM_CHAR` 写入 Unity 输入框的主路径；凭据从 stdin/secret session 进入当前进程、不写文件。修正后测试账号已进入大厅。
- 登录后已完成大厅、商店和 USD 商品详情采样；商店页能区分金币商品和美元现金商品，后续只对齐美元现金商品。USD 商品详情页出现“购买”按钮时，安全动作计划器仍拦截购买/付款动作。
- `scripts/test_steam_wotb_recharge_tools.py` 作为离线工具回归入口，确保当前阶段不会越过登录/付款边界。
