from __future__ import annotations

from typing import Any

QQMA_MAIN_CONTROL_TOOL_NAMES_LINE = (
    'tool_names: qqma_recharge_action'
)
QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA = -1800
QQMA_MAIN_CONTROL_TARGET_TYPES = (
    'shop_entry',
    'close_button',
    'shop_category',
    'target_product',
    'buy_button',
    'authorize_button',
    'verified_steam_authorization_skip_logout',
)
QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE = (
    'target_type_enum: '
    'shop_entry=only the right-top green button with the white cart icon; '
    'close_button=visible in-game X/close control on activity/carousel/promo popup, executed with coordinate_click and same-frame grid_cell; '
    'shop_category=visible left-rail shop category; '
    'target_product=exact target product card or same product_family member card on shop_page; '
    'buy_button=green purchase button on product_detail_page; '
    'authorize_button=final green Steam authorize button on payment_page; '
    'verified_steam_authorization_skip_logout=verification marker before logout_account'
)
QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE = (
    f'shop_page_scroll_contract: scroll_store on shop_page must use wheel_delta={QQMA_MAIN_CONTROL_SHOP_SCROLL_WHEEL_DELTA}'
)
QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE = (
    'current_grid_source 网格图是唯一真实界面参考；用它判断当前画面并选择同帧 grid_cell。'
)
QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE = (
    '关闭活动/轮播/促销页统一使用 action=coordinate_click + target_type=close_button + 同帧 grid_cell；若弹出“拒绝本次邀请”，用 coordinate_click 点击“确认”。'
)
QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE = (
    'main-control coordinate_click 必须使用同帧 visual_grid.grid_json + agent_decision.grid_cell；grid_cell 可写 RxxCyy 或 RxxCyy:1..4，1=左上、2=右上、3=左下、4=右下；禁止 relative_point。'
)
QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE = (
    '大厅/车库进入商店时，shop_entry 只能是右上角绿色底白色购物车按钮；16x24 网格优先选已验证的购物车按钮内部 cell R02C24；活动/轮播/促销 popup 必须先用 coordinate_click 点击可见关闭 X；不要把 popup 绿色 CTA、左侧竖栏箱子图标、右侧活动卡、新闻卡、抽奖卡或推送商品卡当作商店入口。'
)


def qqma_main_control_pre_shop_rulebook_lines() -> list[str]:
    return [
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE,
    ]


def qqma_main_control_rulebook_lines() -> list[str]:
    return [
        '【QQMA 主控代充最小入口 v5】',
        '主控只允许 qqma_recharge_action；不要输出 action JSON，不要手写 agent_decision 包装对象。',
        QQMA_MAIN_CONTROL_CURRENT_GRID_SOURCE_LINE,
        QQMA_MAIN_CONTROL_CLOSE_PAGE_LINE,
        QQMA_MAIN_CONTROL_COORDINATE_CLICK_LINE,
        QQMA_MAIN_CONTROL_TARGET_TYPE_ENUM_LINE,
        QQMA_MAIN_CONTROL_SHOP_SCROLL_CONTRACT_LINE,
        QQMA_MAIN_CONTROL_SHOP_ENTRY_LINE,
        '商品详情页点击绿色购买按钮时使用 page_type=product_detail_page、target_type=buy_button；验证单或 skip_click_execution=true 时，授权按钮可见后只核对不点击，直接走 logout_account。',
        'terminal report => output exactly NO_REPLY.',
    ]


def qqma_main_control_dispatch_rulebook_text() -> str:
    return '\n'.join(qqma_main_control_rulebook_lines())


def qqma_main_control_system_prompt() -> str:
    return (
        'Recharge loop only: inspect attached screenshots with native vision and call qqma_recharge_action directly. '
        'QQMA decides the next action in this session; runner executes and returns fresh screenshots/tool guidance. '
        'Only tool: qqma_recharge_action. No image tool, action JSON, shell, or command_path. '
        'Minimal recharge-flow contract; step guidance arrives in tool results. '
        'Terminal report => output exactly NO_REPLY.'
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
