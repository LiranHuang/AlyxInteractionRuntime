from __future__ import annotations

# Arsenal business implementation; loaded only through the Arsenal plugin.

from copy import deepcopy
from pathlib import Path
from typing import Any


CANONICAL_ORDER_FLOW_DOC_RELATIVE = "docs/qqma_recharge_order_flow_canonical.md"
CANONICAL_ORDER_FLOW_DOC = str(Path(__file__).resolve().parents[2] / "docs" / "qqma_recharge_order_flow_canonical.md")
AUTONOMOUS_RECHARGE_FLOW_NAME = "完整自主代充流程"
QQMA_INTERVENTION_RECHARGE_FLOW_NAME = "QQMA介入代充流程"
AUTONOMOUS_RECHARGE_FLOW_SOURCE_NAME = "完整自主代充链路 Canonical"
QQMA_INTERVENTION_RECHARGE_FLOW_SOURCE_NAME = "QQMA介入代充链路 Canonical"

SHOP_CATEGORY_LABELS = (
    "当红爆款",
    "优惠",
    "单人优惠",
    "资源",
    "坦克",
    "金币",
    "电竞",
    "高级账号",
    "集装箱",
    "涂装",
)

SESSION_LAUNCH_POLICY = {
    "entry": "After order confirmation or strict validation dispatch creation, AIR starts the autonomous login runner immediately and does not auto-submit a QQMA session.",
    "first_tool": "QQMA session is not auto-created at order start; only explicit later intervention tooling may attach when runner evidence requires it.",
    "runner_role": "The autonomous runner starts the game, logs in, handles post-login popups, enters the shop, searches products with local OCR/vision, handles payment boundary, skip-click, logout, and terminal reports.",
    "obsolete_paths": [
        "order-start QQMA runner-monitor session submitted in parallel with runner bootstrap",
        "runner pre-runs launch/login/shop bootstrap before handing off to QQMA",
        "one QQMA product-selection prompt per screenshot",
    ],
}

SHOP_CATEGORY_CANDIDATE_POLICY = {
    "business_category_field": "business_category",
    "business_category_legacy_input": "category",
    "search_categories_field": "shop_category_candidates",
    "search_categories_legacy_inputs": ["ingame_shop_category_hint", "category"],
    "allowed_categories": list(SHOP_CATEGORY_LABELS),
    "search_order": "Use the ordered shop_category_candidates list. After entering the shop or switching category, first read the category title above the product list and require it to match the intended target category; if it does not match or is unknown, switch to the intended category and verify the fresh title before any product scan or scroll. Once verified, keep scrolling downward inside that same category until the current page shows another category title; only then may runner treat the current category visit as exhausted and move to the next ordered category.",
    "category_exit_rule": "Never scan or scroll unless the product-list title confirms the intended target category. While the verified current page still shows the same category title and no other category title has appeared, keep scrolling downward and do not switch early to a fallback category or abort.",
    "exhausted": "Only after every candidate category is exhausted under the same-category-until-other-category-title rule may runner report live_store_not_found or request QQMA/manual intervention.",
}

PRODUCT_SELECTION_POLICY = {
    "owner": "runner local OCR/vision first; QQMA only for explicit manual intervention bottlenecks",
    "applies_to": ["shop_page", "push_product", "product_detail_page_variant_button"],
    "runner_role": "derive and execute strong local OCR/visual candidates first; when blocked, capture current screenshot and execute validated QQMA supplied commands",
    "required_agent_decision": ["page_type", "product_name_or_variant_label", "relative_point"],
    "same_title_priority": "When multiple visible cards share the same target title/keywords, select the card with the matching USD price; tool guards reject selecting a no-USD/non-USD same-title card while a same-title USD card is visible.",
    "single_session_contract": "Runner owns the normal purchase flow from order start. QQMA is not auto-attached; any later QQMA intervention must use the same runner artifact contract only after explicit evidence review.",
    "post_click_verification": "runner/QQMA must re-observe detail or Steam page and verify target product plus USD before any purchase action",
    "obsolete_path": "per-screenshot QQMA product selection as the default purchase driver, and product selection split into repeated QQMA prompt submissions",
}

RUNNER_LOCAL_FIRST_MACRO_POLICY = {
    "owner": "runner local screen recognition and visual anchors",
    "applies_to": "login_page, news_popup, task_popup, lobby_page, profile_page, payment_page, logout_return",
    "lobby_profile_continue_to_shop": "runner must ignore QQMA free coordinates and use the top-right green shop cart visual anchor",
    "shop_category_navigation": "runner uses the left category rail anchor for target_category; QQMA may provide target_category intent, not arbitrary coordinates",
    "qqma_role": "QQMA is outside the default order-start path and only uses tools when an explicit later intervention is requested against runner artifacts",
}

STEP_SCREEN_CANDIDATE_POLICY = {
    "rule": "Each decision step uses only its own candidate screens. Do not mix global screen candidates into a step-specific judgment.",
    "loading_before_popup": "After launch/login/navigation, first decide whether the screen is loading_page. If yes, only observe/wait. Only when loading_page is false may the next popup step run.",
    "loading_not_shop_candidate": "loading_page is a transition step, not a candidate for the shop_page decision.",
    "steps": {
        "post_login_loading_check": ["loading_page"],
        "post_login_popup_check": ["news_popup", "task_popup"],
        "post_login_garage_check": ["lobby_page", "profile_page", "product_popup"],
        "open_shop_loading_check": ["loading_page"],
        "open_shop_result_check": ["shop_page"],
        "shop_category_check": ["shop_page"],
        "shop_product_selection_check": ["shop_page", "push_product_page", "product_detail_page"],
        "payment_page_check": ["payment_page"],
        "logout_return_check": ["product_detail_page", "push_product_page", "shop_page", "profile_page", "lobby_page", "login_page"],
    },
}

SCREEN_MACROS: dict[str, list[str]] = {
    "login_page": ["coordinate_click"],
    "loading_page": ["waiting"],
    "news_popup": ["coordinate_click"],
    "task_popup": ["coordinate_click"],
    "product_popup": ["coordinate_click"],
    "lobby_page": ["coordinate_click"],
    "profile_page": ["coordinate_click"],
    "shop_page": ["select_product"],
    "push_product_page": ["coordinate_click"],
    "product_detail_page": ["select_product_variant"],
    "payment_page": ["coordinate_click", "logout_account"],
    "human_verification_page": ["abort_with_report"],
}

UNKNOWN_SCREEN_TOOLS = ["abort_with_report"]

AUTONOMOUS_SCREEN_MACROS: dict[str, list[str]] = {
    "login_page": ["advance_runner"],
    "loading_page": ["advance_runner"],
    "news_popup": ["advance_runner"],
    "task_popup": ["advance_runner"],
    "product_popup": ["advance_runner"],
    "lobby_page": ["advance_runner"],
    "profile_page": ["advance_runner"],
    "shop_page": ["select_product", "advance_runner"],
    "push_product_page": ["advance_runner"],
    "product_detail_page": ["select_product_variant", "advance_runner"],
    "payment_page": ["advance_runner"],
    "human_verification_page": ["advance_runner"],
}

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
        "primary": ["promo/detail modal over garage", "product hero card", "close button but no next switch button"],
        "ocr": ["礼包", "优惠", "商品", "立即购买", "限时"],
        "exclude": ["left shop category rail", "Steam checkout toolbar", "next switch button/pager dots"],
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
        "ocr": ["当红爆款", "优惠", "单人优惠", "资源", "坦克", "金币", "电竞", "高级账号", "集装箱", "涂装"],
        "exclude": ["Steam checkout toolbar", "login credential fields"],
        "safe_tools": SCREEN_MACROS["shop_page"],
    },
    "push_product_page": {
        "primary": ["push promo detail page", "next switch button or pager dots", "green buy button or xN price/spec buttons"],
        "ocr": ["下一个", "礼包", "商品", "购买", "USD", "US$", "$"],
        "exclude": ["left shop category rail", "Steam checkout toolbar", "plain garage-only battle layout"],
        "safe_tools": SCREEN_MACROS["push_product_page"],
    },
    "product_detail_page": {
        "primary": ["dark product detail panel", "target title/quantity", "green buy button or xN price/spec buttons", "USD price action area"],
        "ocr": ["可能包含", "保底奖励", "每个", "集装箱", "x1", "x5", "x10", "x20", "购买", "商品", "价格", "USD", "US$", "$"],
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
        "safe_tools": ["abort_with_report"],
    },
}

DETAIL_NEXT_PREVIOUS_POLICY = {
    "max_next_attempts": 5,
    "on_mismatch": "advance_runner switches purchase page only inside the runner-owned macro chain and re-checks target quantity plus USD price",
    "on_exhausted": "runner terminal report",
}

PAYMENT_PAGE_POLICY = {
    "required_visible_signals": [
        "target_product_name_matches_order",
        "usd_price_matches_order",
        "steam_authorize_button_visible",
    ],
    "before_authorize_button_visible": ["advance_runner"],
    "after_authorize_button_visible": ["advance_runner"],
    "verification_order_rule": "skip_click_execution records verified boundary and never clicks final Steam authorize/purchase",
}

QQMA_MAIN_CONTROL_PAYMENT_PAGE_POLICY = {
    "runner_reveal_owner": "runner performs only the bounded post-buy 2s plus small downward reveal and returns the fresh Steam screenshot",
    "required_visual_signals": [
        "target_product_name_matches_order",
        "usd_price_matches_order",
        "final_authorize_button_visible",
    ],
    "before_authorize_button_visible": ["advance_runner"],
    "after_authorize_button_visible": ["coordinate_click", "logout_account"],
    "verification_order_rule": "QQMA reads the returned Steam screenshot directly, verifies product name plus USD price plus authorize button, then issues coordinate_click with target_type=authorize_button",
}

QQMA_TOOL_STATE_MACHINE_POLICY = {
    "owner": "qqma_recharge_tool hard gate",
    "visible_tools": "QQMA-visible tools are the full bottleneck intervention contract; QQMA may use them only after runner reports needs_qqma_intervention.",
    "state_aware_suggestions": "Normal shop/category/scroll/detail/payment/logout actions are generated by the local runner; QQMA follows recommended_actions only inside intervention reports.",
    "scroll_limit": "Within one candidate category visit, runner/QQMA continue scroll_store with no fixed count limit; the visit ends only after the current page shows another category title.",
    "duplicate_select_product": "Duplicate manual select_product remains rejected by the tool layer when QQMA intervenes.",
    "duplicate_select_product_variant": "Duplicate manual select_product_variant remains rejected by the tool layer when QQMA intervenes.",
    "skip_click_exit": "After skip_click_execution confirm_payment is recorded, runner-owned logout continues until verified logout.",
}

ORDER_FLOW_STEPS: tuple[dict[str, Any], ...] = (
    {
        "id": "login",
        "owner": "autonomous runner monitored by QQMA session",
        "entry": "AIR starts the runner at order dispatch time, then QQMA observes status/screenshots in the same session",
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
        "owner": "QQMA image recognition + runner execution",
        "entry": "When store_entry_hint=garage_right_promo_panel, QQMA stays on the stable garage_page and uses same-frame coordinate_click on the visible right-side product promotion card instead of the top-right shop cart; it must distinguish that card from draw/news/event cards. After entry, QQMA distinguishes product_popup vs push_product_page: product_popup has no next switch, while push_product_page must show the next switch/pager feature.",
        "miss": "product_popup without target: exit/branch away from the popup context; push_product_page without target: click next pushed item and re-check target",
    },
    {
        "id": "normal_shop",
        "owner": "runner category navigation + QQMA image product selection",
        "entry": "open shop, search ordered shop_category_candidates, then QQMA selects the visible target product card from the screenshot",
        "policy": SHOP_CATEGORY_CANDIDATE_POLICY,
        "miss": "after every candidate category is exhausted only when another category title becomes visible and still no target match is found, abort with report for manual intervention",
    },
    {
        "id": "detail_or_confirm",
        "owner": "runner verification + QQMA variant-button visual point when needed",
        "entry": "verify detail page target and USD price; for bottom quantity+USD variants, QQMA may provide the exact button point and runner verifies payment page after click",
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


def _base_recharge_flow() -> dict[str, Any]:
    return {
        "canonical_doc": CANONICAL_ORDER_FLOW_DOC_RELATIVE,
        "product_selection_policy": deepcopy(PRODUCT_SELECTION_POLICY),
        "runner_local_first_macro_policy": deepcopy(RUNNER_LOCAL_FIRST_MACRO_POLICY),
        "step_screen_candidate_policy": deepcopy(STEP_SCREEN_CANDIDATE_POLICY),
        "shop_category_labels": list(SHOP_CATEGORY_LABELS),
        "shop_category_candidate_policy": deepcopy(SHOP_CATEGORY_CANDIDATE_POLICY),
        "screen_macros": deepcopy(SCREEN_MACROS),
        "screen_visual_anchors": deepcopy(SCREEN_VISUAL_ANCHORS),
        "unknown_screen_tools": list(UNKNOWN_SCREEN_TOOLS),
        "post_action_rule": "After a screen macro/action, reuse post_action_capture/current_screen_summary when present; use waiting only on loading_page when a bounded 5-second wait is actually needed.",
        "detail_next_previous_policy": deepcopy(DETAIL_NEXT_PREVIOUS_POLICY),
        "payment_page_policy": deepcopy(PAYMENT_PAGE_POLICY),
        "qqma_tool_state_machine_policy": deepcopy(QQMA_TOOL_STATE_MACHINE_POLICY),
        "order_flow_steps": deepcopy(ORDER_FLOW_STEPS),
    }


def build_autonomous_full_recharge_flow() -> dict[str, Any]:
    flow = _base_recharge_flow()
    flow.update(
        {
            "flow_name": AUTONOMOUS_RECHARGE_FLOW_NAME,
            "source": AUTONOMOUS_RECHARGE_FLOW_SOURCE_NAME,
            "session_launch_policy": deepcopy(SESSION_LAUNCH_POLICY),
            "owner": "runner local OCR/vision full recharge flow",
            "qqma_boundary": "QQMA is not auto-attached at order start. Runner owns the normal purchase chain end-to-end and only later explicit intervention may attach to runner artifacts.",
            "screen_macros": deepcopy(AUTONOMOUS_SCREEN_MACROS),
            "unknown_screen_tools": ["advance_runner"],
        }
    )
    return flow


def build_qqma_intervention_recharge_flow() -> dict[str, Any]:
    flow = _base_recharge_flow()
    session_launch_policy = deepcopy(SESSION_LAUNCH_POLICY)
    qqma_tool_policy = deepcopy(QQMA_TOOL_STATE_MACHINE_POLICY)
    order_flow_steps = deepcopy(ORDER_FLOW_STEPS)
    for step in order_flow_steps:
        if str(step.get("id") or "") == "steam_authorization":
            step["owner"] = "runner_reveal_then_qqma_visual_authorization"
            step["entry"] = "runner performs the bounded post-buy reveal, then QQMA reads the returned Steam screenshot and decides the final authorize-button coordinate click"
            step["policy"] = QQMA_MAIN_CONTROL_PAYMENT_PAGE_POLICY
    session_launch_policy.update(
        {
            "entry": "After order confirmation or strict validation dispatch creation, AIR starts the runner and also submits one QQMA single-session main-control task for the same order.",
            "first_tool": "QQMA receives the initial current screenshot from the dispatch entry and must read that screenshot with the image tool before choosing the next recharge tool.",
            "runner_role": "Runner is the raw-screenshot observer, guarded tool executor, and terminal recorder; QQMA is the main controller that directly reads the current screenshot and chooses the next tool inside the same session.",
        }
    )
    qqma_tool_policy.update(
        {
            "owner": "QQMA main-control tool loop with runner raw screenshot observation",
            "visible_tools": "QQMA uses the same guarded recharge tools inside one session and must choose actions from the fresh screenshot/current page returned by each bounded tool result.",
            "state_aware_suggestions": "waiting is only legal on loading_page; all other page decisions must come from the current screenshot and use explicit bounded tools.",
        }
    )
    flow.update(
        {
            "flow_name": QQMA_INTERVENTION_RECHARGE_FLOW_NAME,
            "source": QQMA_INTERVENTION_RECHARGE_FLOW_SOURCE_NAME,
            "session_launch_policy": session_launch_policy,
            "payment_page_policy": deepcopy(QQMA_MAIN_CONTROL_PAYMENT_PAGE_POLICY),
            "qqma_tool_state_machine_policy": qqma_tool_policy,
            "order_flow_steps": order_flow_steps,
            "owner": "QQMA main-control flow with runner fresh screenshot observation and guarded tool execution",
            "qqma_boundary": "One QQMA session is attached from order start and remains the main controller. QQMA directly reads the current screenshot returned by the latest tool result and chooses the next bounded tool, while runner executes the bounded actions and terminal bookkeeping.",
            "unknown_screen_tools": ["advance_runner"],
        }
    )
    return flow
