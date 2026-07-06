from __future__ import annotations

from copy import deepcopy
from typing import Any


CANONICAL_ORDER_FLOW_DOC = "docs/qqma_recharge_order_flow_canonical.md"
ORDER_FLOW_SOURCE_NAME = "QQMA 代充订单链路 Canonical"

SHOP_CATEGORY_LABELS = (
    "当红爆款",
    "优惠",
    "单人优惠",
    "资源",
    "坦克",
    "金币",
    "高级账号",
    "集装箱",
)

SCREEN_MACROS: dict[str, list[str]] = {
    "login_page": ["observe_page", "pause_for_master"],
    "loading_page": ["observe_page", "pause_for_master"],
    "news_popup": ["dismiss_popup"],
    "task_popup": ["dismiss_popup"],
    "product_popup": ["click_product_buy", "dismiss_popup", "pause_for_master"],
    "lobby_page": ["continue_to_shop"],
    "profile_page": ["continue_to_shop"],
    "shop_page": ["select_product", "scroll_store", "continue_to_shop", "pause_for_master"],
    "product_page": ["select_product", "scroll_store", "continue_to_shop", "pause_for_master"],
    "product_detail_page": ["select_product_variant", "click_product_buy", "return_to_shop", "pause_for_master"],
    "payment_page": ["reveal_payment_authorize", "confirm_payment", "logout_account"],
    "human_verification_page": ["pause_for_master", "abort_with_report"],
}

UNKNOWN_SCREEN_TOOLS = ["observe_page", "pause_for_master"]

SCREEN_VISUAL_ANCHORS: dict[str, dict[str, list[str] | str]] = {
    "login_page": {
        "primary": ["center credential fields", "green login button", "bottom orange server label"],
        "ocr": ["登录", "密码", "服务器", "无法登录", "创建账号"],
        "exclude": ["left shop category rail", "Steam checkout toolbar", "product detail panel"],
        "safe_tools": SCREEN_MACROS["login_page"],
    },
    "news_popup": {
        "primary": ["modal overlay", "top-left close button", "news/announcement body"],
        "ocr": ["公告", "新闻", "活动", "更新"],
        "exclude": ["shop category rail", "Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["news_popup"],
    },
    "loading_page": {
        "primary": ["center loading/syncing text", "modal progress emblem", "no actionable shop/payment controls"],
        "ocr": ["同步数据", "同步数据中", "正在加载", "加载中", "loading"],
        "exclude": ["shop category rail", "Steam checkout toolbar", "login credential fields"],
        "safe_tools": SCREEN_MACROS["loading_page"],
    },
    "task_popup": {
        "primary": ["mission/task modal", "top-left close button", "task list body"],
        "ocr": ["任务", "每日任务", "战斗任务", "mission"],
        "exclude": ["Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["task_popup"],
    },
    "product_popup": {
        "primary": ["offer popup card", "product title", "buy/open action button"],
        "ocr": ["限时优惠", "特惠", "礼包详情", "立即购买"],
        "exclude": ["Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["product_popup"],
    },
    "lobby_page": {
        "primary": ["garage/hangar background", "battle/play button", "right shop cart or push tile"],
        "ocr": ["战斗", "车库", "大厅"],
        "exclude": ["login credential fields", "Steam checkout toolbar", "shop category rail"],
        "safe_tools": SCREEN_MACROS["lobby_page"],
    },
    "profile_page": {
        "primary": ["profile header", "orange/white player stats", "top-left back button"],
        "ocr": ["玩家档案", "更改头像", "更改名称", "战斗嘉奖", "平均伤害"],
        "exclude": ["shop category rail", "Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["profile_page"],
    },
    "shop_page": {
        "primary": ["left vertical category rail", "shop header/tabs", "product card grid with USD prices"],
        "ocr": ["当红爆款", "优惠", "资源", "坦克", "金币", "高级账号", "集装箱"],
        "exclude": ["Steam checkout toolbar", "login credential fields"],
        "safe_tools": SCREEN_MACROS["shop_page"],
    },
    "product_page": {
        "primary": ["shop product listing", "product card title", "USD price action area"],
        "ocr": ["购买", "商品", "价格", "USD", "US$", "$"],
        "exclude": ["gold-only purchase page without USD", "Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["product_page"],
    },
    "product_detail_page": {
        "primary": ["dark product detail panel", "target title/quantity", "green buy button or xN price/spec buttons"],
        "ocr": ["可能包含", "保底奖励", "每个", "集装箱", "x1", "x5", "x10", "x20"],
        "exclude": ["Steam checkout toolbar", "login credential fields"],
        "safe_tools": SCREEN_MACROS["product_detail_page"],
    },
    "payment_page": {
        "primary": ["Steam browser toolbar", "Steam checkout panel", "target product", "USD price", "green authorize/purchase button"],
        "ocr": ["Steam", "授权", "购买", "支付", "订单", "USD", "US$", "$"],
        "exclude": ["in-game green buy/open button", "shop category rail"],
        "safe_tools": SCREEN_MACROS["payment_page"],
    },
    "human_verification_page": {
        "primary": ["captcha or human-verification challenge", "verification prompt", "blocked automation state"],
        "ocr": ["验证码", "人机验证", "verification", "captcha"],
        "exclude": ["normal login credential fields", "Steam checkout toolbar"],
        "safe_tools": SCREEN_MACROS["human_verification_page"],
    },
    "training_room_page": {
        "primary": ["training-room frame", "green training-room action button", "top-left back button"],
        "ocr": ["训练房", "训练室", "training room", "队伍 A", "队伍 B", "随机地图", "战斗类型", "邀请至房间"],
        "exclude": ["shop category rail", "Steam checkout toolbar"],
        "safe_tools": ["logout_account", "pause_for_master"],
    },
}

DETAIL_NEXT_PREVIOUS_POLICY = {
    "max_next_attempts": 5,
    "on_mismatch": "switch_purchase_page next and re-check target quantity plus USD price",
    "on_exhausted": "pause_for_master",
}

PAYMENT_PAGE_POLICY = {
    "required_visible_signals": [
        "target_product_name_matches_order",
        "usd_price_matches_order",
        "steam_authorize_button_visible",
    ],
    "before_authorize_button_visible": ["reveal_payment_authorize", "observe_page", "logout_account"],
    "after_authorize_button_visible": ["observe_page", "confirm_payment", "logout_account"],
    "verification_order_rule": "skip_click_execution records verified boundary and never clicks final Steam authorize/purchase",
}

ORDER_FLOW_STEPS: tuple[dict[str, Any], ...] = (
    {
        "id": "login",
        "owner": "runner",
        "entry": "start game, classify login page",
        "rules": [
            "if current server matches target, submit account credentials",
            "if current server differs, switch server and return to login-page classification",
        ],
    },
    {
        "id": "popup_and_garage",
        "owner": "runner",
        "entry": "dismiss popups until stable garage/lobby classification",
        "on_not_garage": "restart game when garage/lobby cannot be reached",
    },
    {
        "id": "push_product",
        "owner": "runner",
        "entry": "click right-side push product panel when order targets a pushed product",
        "miss": "click next pushed item and re-check target",
    },
    {
        "id": "normal_shop",
        "owner": "runner",
        "entry": "open shop, select one of the 8 canonical categories, scan product cards",
        "miss": "after two category clicks or three downward scrolls, pause for QQMA/manual intervention",
    },
    {
        "id": "detail_or_confirm",
        "owner": "runner",
        "entry": "verify detail page target and USD price",
        "series_rule": "xN series products must click the matching x1/x3/x5/x10/x20 price/spec button, not the green open/use button",
    },
    {
        "id": "detail_next_previous",
        "owner": "runner",
        "entry": "when next/previous exists, loop next up to the bounded policy and re-check quantity plus USD",
        "policy": DETAIL_NEXT_PREVIOUS_POLICY,
    },
    {
        "id": "steam_authorization",
        "owner": "runner_then_qqma_boundary",
        "entry": "classify payment_page, verify product/order/USD, reveal until final authorize button is visible",
        "policy": PAYMENT_PAGE_POLICY,
    },
    {
        "id": "logout_return",
        "owner": "runner",
        "entry": "return from payment/detail/shop/profile/garage and perform verified logout",
    },
)


def build_runner_local_first_flow() -> dict[str, Any]:
    return {
        "source": ORDER_FLOW_SOURCE_NAME,
        "canonical_doc": CANONICAL_ORDER_FLOW_DOC,
        "owner": "runner screen_id + OCR/visual recognition",
        "qqma_boundary": "QQMA intervenes only after runner cannot classify the screen or cannot safely choose the next macro/action.",
        "shop_category_labels": list(SHOP_CATEGORY_LABELS),
        "screen_macros": deepcopy(SCREEN_MACROS),
        "screen_visual_anchors": deepcopy(SCREEN_VISUAL_ANCHORS),
        "unknown_screen_tools": list(UNKNOWN_SCREEN_TOOLS),
        "post_action_rule": "After any screen macro/action, observe_page must refresh local runner recognition before the next action.",
        "detail_next_previous_policy": deepcopy(DETAIL_NEXT_PREVIOUS_POLICY),
        "payment_page_policy": deepcopy(PAYMENT_PAGE_POLICY),
        "order_flow_steps": deepcopy(ORDER_FLOW_STEPS),
    }
