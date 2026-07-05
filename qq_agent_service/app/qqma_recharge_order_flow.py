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
        "unknown_screen_tools": list(UNKNOWN_SCREEN_TOOLS),
        "post_action_rule": "After any screen macro/action, observe_page must refresh local runner recognition before the next action.",
        "detail_next_previous_policy": deepcopy(DETAIL_NEXT_PREVIOUS_POLICY),
        "payment_page_policy": deepcopy(PAYMENT_PAGE_POLICY),
        "order_flow_steps": deepcopy(ORDER_FLOW_STEPS),
    }
