import { Type } from "typebox";
export declare const PLUGIN_ID = "qqma-recharge-action";
export declare const TOOL_NAME = "qqma_recharge_action";
export declare const ARSENAL_CATALOG_TOOL_NAME = "arsenal_catalog_action";
export declare const TARGET_TYPE_VALUES: readonly ["shop_entry", "page_exit", "shop_category", "target_product", "buy_button", "authorize_button", "verified_steam_authorization_skip_logout"];
export declare const configSchema: Type.TObject<{
    qqagentActionUrl: Type.TOptional<Type.TString>;
    arsenalCatalogActionUrl: Type.TOptional<Type.TString>;
    recordingProductUrl: Type.TOptional<Type.TString>;
    timeoutMs: Type.TOptional<Type.TNumber>;
    logoutTimeoutMs: Type.TOptional<Type.TNumber>;
    dryRun: Type.TOptional<Type.TBoolean>;
}>;
export declare const ACTION_PARAMETERS: Type.TUnion<[Type.TObject<{
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    reason: Type.TString;
    action: Type.TLiteral<"waiting">;
}>, Type.TObject<{
    grid_cell: Type.TString;
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    reason: Type.TString;
    action: Type.TLiteral<"coordinate_click">;
}>, Type.TObject<{
    action: Type.TLiteral<"scroll_store">;
    page_type: Type.TLiteral<"shop_page">;
    wheel_delta: Type.TLiteral<-1800>;
    reason: Type.TString;
}>, Type.TObject<{
    action: Type.TLiteral<"scroll_store">;
    page_type: Type.TLiteral<"payment_page">;
    wheel_delta: Type.TNumber;
    precise_scroll: Type.TOptional<Type.TBoolean>;
    reason: Type.TString;
}>, Type.TObject<{
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    reason: Type.TString;
    action: Type.TLiteral<"logout_account">;
}>, Type.TObject<{
    action: Type.TLiteral<"abort_with_report">;
    report: Type.TRecord<"^.*$", Type.TUnknown>;
    terminal_status: Type.TString;
    reason: Type.TString;
}>]>;
export declare const RECORDING_PRODUCT_PARAMETERS: Type.TObject<{
    run_id: Type.TString;
    product_title: Type.TString;
    labels: Type.TArray<Type.TString>;
    contents: Type.TArray<Type.TString>;
    price_text: Type.TOptional<Type.TString>;
    is_family_product: Type.TBoolean;
    family_display_mode: Type.TOptional<Type.TUnion<[Type.TLiteral<"all_visible">, Type.TLiteral<"paged_next">]>>;
    family_members: Type.TArray<Type.TObject<{
        title: Type.TString;
        price_text: Type.TString;
        contents: Type.TArray<Type.TString>;
        labels: Type.TArray<Type.TString>;
        remaining_delist_time: Type.TString;
        screenshot_path: Type.TOptional<Type.TString>;
    }>>;
    remaining_delist_time: Type.TString;
    source_category: Type.TString;
}>;
export declare const ARSENAL_PAGE_TYPE_VALUES: readonly ["garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page", "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page"];
export declare const ARSENAL_CATALOG_ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    page_type: Type.TOptional<Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>>;
    grid_cell: Type.TOptional<Type.TString>;
    family_navigation_direction: Type.TOptional<Type.TUnion<[Type.TLiteral<"family_next">, Type.TLiteral<"family_previous">]>>;
    wheel_delta: Type.TOptional<Type.TNumber>;
    source_category: Type.TOptional<Type.TString>;
    product_title: Type.TOptional<Type.TString>;
    visible_product_title: Type.TOptional<Type.TString>;
    price_text: Type.TOptional<Type.TString>;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    is_family_product: Type.TOptional<Type.TBoolean>;
    family_display_mode: Type.TOptional<Type.TUnion<[Type.TLiteral<"all_visible">, Type.TLiteral<"paged_next">]>>;
    family_members: Type.TOptional<Type.TArray<Type.TObject<{
        title: Type.TString;
        price_text: Type.TString;
        contents: Type.TArray<Type.TString>;
        labels: Type.TArray<Type.TString>;
        remaining_delist_time: Type.TString;
        screenshot_path: Type.TOptional<Type.TString>;
    }>>>;
    remaining_delist_time: Type.TOptional<Type.TString>;
    boundary_status: Type.TOptional<Type.TString>;
    completed_categories: Type.TOptional<Type.TArray<Type.TString>>;
    reason: Type.TString;
    waiting: Type.TOptional<Type.TBoolean>;
}>;
declare const _default: import("openclaw/plugin-sdk/tool-plugin").DefinedToolPluginEntry;
export default _default;
