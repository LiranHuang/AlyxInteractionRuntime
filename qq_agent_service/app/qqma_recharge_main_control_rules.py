from __future__ import annotations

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
QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE = (
    'target_type_enum: '
    'shop_entry=only the right-top green button with the white cart icon; '
    'shop_category=visible left-rail shop category; '
    'target_product=exact target product card or same product_family member card on shop_page; '
    'buy_button=green purchase button on product_detail_page; '
    'authorize_button=final green Steam authorize button on payment_page; '
    'page_exit=visible dynamic in-game page exit control such as upper-left X, upper-left back arrow, or confirm/close button; '
    'verified_steam_authorization_skip_logout=verification marker before logout_account'
)
QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE = (
    f'shop_page_scroll_contract: scroll_store on shop_page must use wheel_delta={QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA}'
)
QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE = (
    'shop_category_identity_gate: 左栏图标形状 + 橙色高亮是当前栏目唯一身份依据；栏目标题只作辅助阅读，'
    '标题 OCR 缺失或冲突不得覆盖高亮图标结论。切换后必须从新截图确认目标形状已高亮，再扫描商品或 scroll_store。'
)
QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE = (
    'current_grid_source 网格图是唯一真实界面参考；用它判断当前画面并选择同帧 grid_cell。'
)
QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE = (
    '关闭/返回活动、轮播、促销页、商品详情、商店页、奖励或确认弹窗统一使用 action=coordinate_click + target_type=page_exit；QQMA 按当前截图自由点击可见动态退出控件，通常在左上区域，可能是 ← 或 X，也可能在最外角或靠内一圈；若弹出“拒绝本次邀请”，用 coordinate_click 点击可见“确认”。'
)
QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE = (
    'main-control coordinate_click 必须使用同帧 visual_grid.grid_json + agent_decision.grid_cell；所有点击全局优先四宫格精确选点，grid_cell 优先写 RxxCyy:1..4（1=左上、2=右上、3=左下、4=右下），根据当前网格图选择目标控件内部最准确的子格；禁止 relative_point。'
)
QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE = (
    'rail_icon_identity: 禁止按图标序号、栏目总数或纵向位置推断栏目。只按形状识别：'
    '降落伞吊箱=活动优惠（非四个商店扫描目标）；闪光切面钻石=当红爆款/hot；'
    '重叠百分比便签=优惠/discount；坦克剪影=坦克/tank；立方盒子=集装箱/container。'
    '哪个图标具有橙色底/橙色侧边高亮，哪个就是当前栏目；金币、奖杯、徽章等其他形状均不得冒充目标栏目。'
)
QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE = (
    'page_type_owner: 普通截图的 page_type 初始为 waiting_for_judgment，由 QQMA 根据 current_grid_source 判断并在动作参数中写入；'
    'runner 不得推断或覆盖。只有登录页/已登出终态允许 runner 写 page_type=login_page。'
)
QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE = (
    '大厅/车库进入商店时，shop_entry 只能是右上角绿色底白色购物车按钮；16x24 网格必须按当前帧选择购物车按钮主体内部的 C23/C24 子格，不得把固定格子当作跨帧坐标；若进入资源兑换页，先退出并等车库稳定后重新识别购物车主体；活动/轮播/促销 popup 必须先用 coordinate_click + target_type=page_exit 点击当前可见动态退出控件；不要把 popup 绿色 CTA、左侧竖栏箱子图标、右侧活动卡、新闻卡、抽奖卡或推送商品卡当作商店入口。'
)


def qqma_main_control_shop_category_rulebook_lines(*, tool_name: str = 'qqma_recharge_action', source_category_field: str = 'target_category') -> list[str]:
    return [
        QQMA_MAIN_CONTROL_SHOP_CATEGORY_RAIL_GUIDE_LINE,
        (
            f'栏目切换：{tool_name}(action=coordinate_click,target_type=shop_category,'
            f'{source_category_field}=目标栏目,grid_json=同帧 visual_grid.grid_json,grid_cell=左栏目标按钮格子)。'
            '禁用旧帧、自造 grid_json 和 relative_point。'
        ),
    ]


def qqma_main_control_pre_shop_rulebook_lines() -> list[str]:
    return [
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE,
        QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE,
    ]


def qqma_main_control_rulebook_lines() -> list[str]:
    return [
        '【QQMA 主控代充最小入口 v5】',
        '主控只允许 qqma_recharge_action；不要输出 action JSON，不要手写 agent_decision 包装对象。',
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_PAGE_TYPE_OWNER_LINE,
        QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE,
        QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE,
        *qqma_main_control_shop_category_rulebook_lines(),
        QQMA_MAIN_CONTROL_SHOP_CATEGORY_TITLE_GATE_LINE,
        QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE,
        '商品详情页购买按钮用 page_type=product_detail_page、target_type=buy_button；授权后若仍在详情/商店/奖励或购买后弹窗，继续 coordinate_click + target_type=page_exit 点击左上区域的 ← 或 X 等动态退出控件，直到车库/登录页可见后才调用 logout_account。',
    ]


def qqma_main_control_dispatch_rulebook_text() -> str:
    return '\n'.join(qqma_main_control_rulebook_lines())


def qqma_main_control_system_prompt() -> str:
    return (
        'Recharge loop only: inspect attached screenshots with native vision and call qqma_recharge_action directly. '
        'QQMA decides the next action in this session; runner executes and returns fresh screenshots/tool guidance. '
        'Only tool: qqma_recharge_action. No image tool, action JSON, shell, or command_path. '
        'Minimal recharge-flow contract; step guidance arrives in tool results. '
        'The first turn must call qqma_recharge_action exactly as required by the current screenshot; never return NO_REPLY before any recharge tool call. '
        'Output exactly NO_REPLY only after a qqma_recharge_action result explicitly reports a terminal state.'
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
    """Return the one canonical main-control decision for shop-page scrolling."""
    normalized = dict(decision) if isinstance(decision, dict) else {}
    page_type = str(normalized.get('page_type') or '').strip()
    if str(action or '').strip() == 'scroll_store' and (assume_shop_page or page_type == 'shop_page'):
        normalized['wheel_delta'] = QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA
    return normalized
