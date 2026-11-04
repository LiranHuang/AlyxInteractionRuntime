export declare const ARSENAL_PAGE_TYPES: readonly ["garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page", "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page"];
export type ArsenalPageType = (typeof ARSENAL_PAGE_TYPES)[number];
export declare const RECHARGE_PAGE_TYPES: readonly ["garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page", "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page"];
export type RechargePageType = ArsenalPageType;
export declare const RECHARGE_ACTIONS: readonly ["waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report"];
export type RechargeAction = (typeof RECHARGE_ACTIONS)[number];
export declare const ARSENAL_CATALOG_ACTIONS: readonly ["waiting", "coordinate_click", "open_product_detail", "scroll_store", "category_complete", "category_unavailable", "recording_product", "logout_account", "abort_scan"];
export type ArsenalCatalogAction = (typeof ARSENAL_CATALOG_ACTIONS)[number];
export type ArsenalCommonActionReason = {
    reason: string;
};
export type ArsenalCommonCoordinateClick = {
    action: "coordinate_click";
    page_type: ArsenalPageType;
    grid_cell: string;
} & ArsenalCommonActionReason;
export type ArsenalCommonWaiting = {
    action: "waiting";
    page_type: ArsenalPageType;
} & ArsenalCommonActionReason;
export type ArsenalCommonShopScroll = {
    action: "scroll_store";
    page_type: "shop_page";
    wheel_delta: number;
} & ArsenalCommonActionReason;
export type ArsenalCommonLogout = {
    action: "logout_account";
    page_type: ArsenalPageType;
} & ArsenalCommonActionReason;
type RechargePaymentScroll = {
    action: "scroll_store";
    page_type: "payment_page";
    wheel_delta: number;
    precise_scroll?: boolean;
} & ArsenalCommonActionReason;
type RechargeAbort = {
    action: "abort_with_report";
    report: Record<string, unknown>;
    terminal_status: string;
} & ArsenalCommonActionReason;
export type RechargeToolParams = ArsenalCommonWaiting | ArsenalCommonCoordinateClick | ArsenalCommonShopScroll | RechargePaymentScroll | ArsenalCommonLogout | RechargeAbort;
type WithoutAction<T> = T extends {
    action: string;
} ? Omit<T, "action"> : never;
export type RechargeToolPayload<Action extends RechargeAction = RechargeAction> = WithoutAction<Extract<RechargeToolParams, {
    action: Action;
}>>;
export type ArsenalCatalogFamilyMember = {
    title: string;
    price_text: string;
    contents?: string[];
    labels?: string[];
    remaining_delist_time: string;
};
export type ArsenalCatalogSourceCategory = "活动优惠" | "当红爆款" | "优惠" | "坦克" | "集装箱" | "activity_offer" | "hot" | "discount" | "tank" | "container";
export type ArsenalCatalogBoundaryStatus = "bottom" | "end_of_results" | "duplicate_page" | "next_category_visible" | "bottom_or_repeated_screen" | "repeated_screen";
export type ArsenalCatalogNonNextBoundaryStatus = Exclude<ArsenalCatalogBoundaryStatus, "next_category_visible">;
type ArsenalCatalogDetailFacts = {
    page_type: "product_detail_page";
    product_title: string;
    labels?: string[];
    contents?: string[];
    remaining_delist_time: string;
    reason: string;
};
export type ArsenalCatalogToolParams = ArsenalCommonWaiting | ArsenalCommonCoordinateClick | ArsenalCommonShopScroll | ArsenalCommonLogout | ({
    action: "open_product_detail";
    page_type: "shop_page";
    grid_cell: string;
    product_title: string;
    price_text: string;
} & ArsenalCommonActionReason) | ({
    action: "category_complete";
    source_category: ArsenalCatalogSourceCategory;
    boundary_status: "next_category_visible";
    boundary_grid_cell: string;
} & ArsenalCommonActionReason) | ({
    action: "category_complete";
    source_category: ArsenalCatalogSourceCategory;
    boundary_status: ArsenalCatalogNonNextBoundaryStatus;
} & ArsenalCommonActionReason) | ({
    action: "category_unavailable";
    page_type: "shop_page";
    source_category: "活动优惠" | "activity_offer";
    activity_offer_icon_present: false;
    observed_rail_icon_semantics: string;
    visible_central_title: string;
} & ArsenalCommonActionReason) | ({
    action: "abort_scan";
} & ArsenalCommonActionReason) | ({
    action: "recording_product";
    is_family_product: false;
    price_text: string;
} & ArsenalCatalogDetailFacts) | ({
    action: "recording_product";
    page_type: "product_detail_page";
    is_family_product: true;
    family_display_mode: "all_visible";
    product_title: string;
    family_members: ArsenalCatalogFamilyMember[];
    price_text?: "";
    labels?: string[];
    contents?: string[];
    remaining_delist_time: string;
    reason: string;
}) | ({
    action: "recording_product";
    is_family_product: true;
    family_display_mode: "paged_next";
    price_text: string;
} & ArsenalCatalogDetailFacts);
export type ArsenalCatalogToolPayload = ArsenalCatalogToolParams extends infer Param ? Param extends {
    action: ArsenalCatalogAction;
} ? Omit<Param, "action"> : never : never;
export type RechargePluginConfig = {
    alyxActionUrl?: string;
    arsenalCatalogActionUrl?: string;
    recordingProductUrl?: string;
    timeoutMs?: number;
    logoutTimeoutMs?: number;
    dryRun?: boolean;
};
export type RechargeClientOptions = {
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
    toolCallId?: string;
};
export type JsonObject = Record<string, unknown>;
export {};
