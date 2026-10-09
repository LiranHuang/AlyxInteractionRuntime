export const ARSENAL_PAGE_TYPES = [
    "garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page",
    "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page",
];
// Recharge has no independent page taxonomy; it uses the Arsenal baseline.
export const RECHARGE_PAGE_TYPES = ARSENAL_PAGE_TYPES;
export const RECHARGE_ACTIONS = ["waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report"];
export const ARSENAL_CATALOG_ACTIONS = [
    "waiting", "coordinate_click", "open_product_detail", "scroll_store", "category_complete",
    "category_unavailable", "recording_product", "logout_account", "abort_scan",
];
//# sourceMappingURL=types.js.map