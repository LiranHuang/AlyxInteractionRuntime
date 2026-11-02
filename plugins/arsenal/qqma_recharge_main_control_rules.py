from __future__ import annotations

# Arsenal business implementation; loaded only through the Arsenal plugin.

from typing import Any

QQMA_MAIN_CONTROL_TOOL_NAMES_LINE = (
    'tool_names: qqma_recharge_action'
)
QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA = -1800
QQMA_MAIN_CONTROL_TARGET_TYPES = (
    'shop_entry',
    'shop_category',
    'target_product',
    'buy_button',
    'authorize_button',
    'page_exit',
    'verified_steam_authorization_skip_logout',
)
# Retained as an API constant for the runner; movement prompts no longer emit target_type instructions.
QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE = ''

QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE = (
    'shop_page_scroll_contract: scroll_store uses a non-zero integer wheel_delta within [-1800,1800]; normally -1800 forward, or a small positive reverse scroll to recover clipped current-card evidence. The backend preserves the model-selected direction and distance.'
)
QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE = (
    'shop_category_identity_gate: 点击栏目图标后必须检查下一张截图，确认中央栏目标题与 intended target 完全一致；匹配后停止点击左栏图标并继续扫描，且在确认前不得点击商品、scroll_store 或再次尝试栏目。若不匹配，必须根据新截图重新识别正确图标。此为 QQMA 视觉状态规则，不是后端类别点击限制。左栏图标形状 + 橙色高亮仅作同帧识别证据；栏目确认只依据当前截图，不依赖后台 OCR 或栏目账本。'
)
QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE = (
    'current_grid_source 网格图是唯一真实界面参考；用它判断当前画面并选择同帧 grid_cell。'
)
QQMA_MAIN_CONTROL_EXIT_GUIDANCE_LINE = (
    '关闭/返回活动、轮播、促销页、商品详情、商店页、奖励或确认弹窗统一使用 action=coordinate_click，并填写当前截图判定的 page_type 与 grid_cell；QQMA 按当前截图选择可见动态退出控件，通常在左上区域，可能是 ← 或 X，也可能在最外角或靠内一圈；若弹出“拒绝本次邀请”，用 coordinate_click 点击可见“确认”。'
)
QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE = (
    'coordinate_click 只提交 action、当前截图判定的 page_type、同帧 grid_cell 和 reason；按工具 schema 选择控件内部的整格或四分格点击点，禁止提交 agent_decision、target_type、relative_point、栏目或家族字段。后端拒绝且 terminal=false 不代表任务结束；根据最新截图纠正参数或换一个安全策略，在本 turn 内继续。'
)
QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE = (
    'rail_icon_identity: 禁止按图标序号、栏目总数或纵向位置推断栏目。只按形状识别：'
    '降落伞吊箱=活动优惠/activity_offer，禁止把降落伞吊箱当作当红爆款；闪光切面钻石=当红爆款/hot；'
    '重叠百分比便签=优惠/discount；坦克入口是白色横向低矮坦克侧视剪影：上层是较短的炮塔和向右伸出的细炮管，下层是更长更厚的车体/履带，左后部呈阶梯状，两层轮廓都朝右；它正是“上短下长”的扁平装甲车辆剪影，不要求照片级炮塔细节。立方盒子=集装箱/container。'
    '竖立拳击手套具有腕带和弯曲手指轮廓=社区俱乐部，绝不是坦克；禁止把拳套内部黑白块误认为履带或炮塔。'
    '识别坦克时先找横向长轴明显大于高度、炮口朝右的扁平车辆轮廓；此语义只用于已进入 shop_page 后识别左侧栏目按钮，绝不能用于 garage_page 的左侧功能栏或车库中央真实坦克，绝不能把坦克科技树、兵营或其他车库功能入口当作商店入口。无法辨认这种整体结构时不得猜测坦克、不得凭位置点击。哪个图标具有橙色底/橙色侧边高亮，哪个就是当前栏目；'
    '金币、拳套、皇冠、奖杯、徽章等其他形状均不得冒充目标栏目。'
)
QQMA_MAIN_CONTROL_SHOP_CATEGORY_START_GATE_LINE = (
    'category_start_order: first identify rail shapes and the central title. If the exact next-target icon exists but is not selected, click only that icon and reclassify; never bind a substitute icon to the candidate. Dynamic 活动优惠 may be absent: when no parachute-box icon exists and a different central title is visible, arsenal scan uses category_unavailable instead of clicking. Only when the exact target icon is orange-selected but its title is clipped may scroll_store reacquire it; a matching title verifies category_start.'
)
QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE = (
    'page_type_owner: 普通截图的 page_type 初始为 waiting_for_judgment，由 QQMA 根据 current_grid_source 判断并在动作参数中写入；'
    'runner 不得推断或覆盖。只有登录页/已登出终态允许 runner 写 page_type=login_page。'
)
QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE = (
    '大厅/车库进入商店时，只能用当前截图选择右上角绿色底白色购物车按钮主体内的 grid_cell；16x24 网格优先选择 C23/C24 子格，不得把固定格子当作跨帧坐标。只要 page_type=garage_page，rail_icon_identity 全部停用：禁止点击左侧任何图标，即使它看起来像坦克；车库中央的真实坦克也不是入口。若进入资源兑换页、坦克科技树、兵营或其他非商店页，先用当前截图选择可见退出控件并等车库稳定后重新识别右上购物车主体；活动/轮播/促销 popup 必须先关闭，不要把 popup 绿色 CTA、左侧竖栏箱子图标、右侧活动卡、新闻卡、抽奖卡或推送商品卡当作商店入口。'
)
QQMA_MAIN_CONTROL_PUSH_ENTRY_HINT = 'garage_right_promo_panel'
QQMA_MAIN_CONTROL_PUSH_ENTRY_LINE = (
    'push_target_entry: store_entry_hint=garage_right_promo_panel 表示目标是从车库右侧推送区进入的推送商品，不是商店栏目。'
    '在稳定 garage_page 上不得点击右上角购物车、不得先进入商店；必须仅依据最新 current_grid_source 区分右侧卡片，'
    '选择可见的商品优惠/促销推送卡主体，不要选择抽奖、新闻或其他活动卡。'
    '调用 qqma_recharge_action(action=coordinate_click,page_type=garage_page,grid_cell=同帧推送卡内的格子,reason=当前截图中推送卡的视觉证据)；'
    'store_entry_hint 只决定路由，不提供坐标，禁止沿用旧帧或固定 grid_cell。'
)


def qqma_main_control_store_entry_line(dispatch: dict[str, Any] | None = None) -> str:
    """Render the one store-entry contract selected by the dispatch owner."""
    route = dispatch if isinstance(dispatch, dict) else {}
    if str(route.get('store_entry_hint') or '').strip() == QQMA_MAIN_CONTROL_PUSH_ENTRY_HINT:
        return QQMA_MAIN_CONTROL_PUSH_ENTRY_LINE
    return QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE


def qqma_main_control_shop_category_rulebook_lines(*, tool_name: str = 'qqma_recharge_action', source_category_field: str = 'target_category') -> list[str]:
    return [
        QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
        (
            f'栏目切换：{tool_name}(action=coordinate_click,page_type=shop_page,grid_cell=同帧左栏目标按钮格子,reason=当前截图的栏目控件证据)。'
            '禁用旧帧、自造网格数据和 relative_point。'
            + ('栏目事实仅在 category_complete/category_unavailable 时填写 source_category。' if tool_name == 'arsenal_catalog_action' else '代充不使用 category_complete、category_unavailable 或 source_category。')
        ),
    ]


def qqma_main_control_pre_shop_rulebook_lines() -> list[str]:
    return [
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE,
        QQMA_MAIN_CONTROL_EXIT_GUIDANCE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE,
    ]


def qqma_main_control_rulebook_lines(dispatch: dict[str, Any] | None = None) -> list[str]:
    return [
        '【QQMA 主控代充最小入口 v5】',
        '主控只允许 qqma_recharge_action；不要输出 action JSON，不要手写 agent_decision 包装对象。',
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE,
        QQMA_MAIN_CONTROL_EXIT_GUIDANCE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE,
        *qqma_main_control_shop_category_rulebook_lines(),
        QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE,
        qqma_main_control_store_entry_line(dispatch),
        '商品详情页购买按钮用 page_type=product_detail_page 与当前截图的 grid_cell；授权后若仍在详情/商店/奖励或购买后弹窗，继续用 coordinate_click 选择当前截图左上区域的 ← 或 X 等动态退出控件，直到车库/登录页可见后才调用 logout_account。',
    ]


def qqma_main_control_dispatch_rulebook_text(dispatch: dict[str, Any] | None = None) -> str:
    return '\n'.join(qqma_main_control_rulebook_lines(dispatch))


def qqma_main_control_system_prompt() -> str:
    return (
        'Recharge loop only: inspect screenshot and call qqma_recharge_action directly. '
        'QQMA decides the next action in this session; runner executes and returns fresh screenshots/tool guidance. '
        'Only tool: qqma_recharge_action. No image tool, action JSON, shell, or command_path. '
        'First turn: call it from screenshot; never NO_REPLY before a tool call. '
        'Output NO_REPLY only after its result explicitly reports a terminal state.'
    )


def qqma_main_control_dispatch_header(dispatch: dict[str, Any], *, runner_started: bool, runner_pid: str, runner_mode: str, tool_script: str) -> list[str]:
    return [
        '【QQMA recharge main-control task v1】',
        (
            f'唯一会话：订单入口已启动 runner；QQMA 在这个单会话里主控代充决策，runner 只负责 fresh screenshot 观察、固化工具执行和终态落盘。 pid={runner_pid} mode={runner_mode or "autonomous_login_bootstrap"}'
            if runner_started
            else '唯一会话：订单入口未能启动 runner；不要自行启动登录，只能依据当前已知截图与工具回包行动。'
        ),
        f'tool_host: OpenClaw internal tool qqma_recharge_action -> {tool_script}',
        'QQMA 必须直接调用 internal tool，不允许输出动作 JSON，不允许直接写 shell/tool 调用。',
    ]


def canonicalize_shop_scroll_decision(
    action: str,
    decision: dict[str, Any] | None,
    *,
    assume_shop_page: bool = False,
) -> dict[str, Any]:
    """Validate, never replace, the model's Arsenal-compatible shop scroll."""
    normalized = dict(decision) if isinstance(decision, dict) else {}
    page_type = str(normalized.get('page_type') or '').strip()
    if str(action or '').strip() == 'scroll_store' and (assume_shop_page or page_type == 'shop_page'):
        from alyx_interaction_runtime.app.qqma_desktop_action_contract import validate_public_action
        validate_public_action('scroll_store', {
            'page_type': 'shop_page', 'wheel_delta': normalized.get('wheel_delta'),
            'reason': str(normalized.get('reason') or 'internal shop scroll validation'),
        })
    return normalized
