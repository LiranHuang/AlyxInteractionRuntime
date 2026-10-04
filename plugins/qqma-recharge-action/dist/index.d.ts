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
export declare const ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    reason: Type.TString;
}>;
export declare const RECORDING_PRODUCT_PARAMETERS: Type.TUnion<[Type.TObject<{
    price_text: Type.TString;
    is_family_product: Type.TLiteral<false>;
    product_title: Type.TString;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    remaining_delist_time: Type.TString;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>, Type.TObject<{
    product_title: Type.TString;
    is_family_product: Type.TLiteral<true>;
    family_display_mode: Type.TLiteral<"all_visible">;
    family_members: Type.TArray<Type.TObject<{
        title: Type.TString;
        price_text: Type.TString;
        contents: Type.TOptional<Type.TArray<Type.TString>>;
        labels: Type.TOptional<Type.TArray<Type.TString>>;
        remaining_delist_time: Type.TString;
    }>>;
    price_text: Type.TOptional<Type.TLiteral<"">>;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    remaining_delist_time: Type.TString;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>, Type.TObject<{
    price_text: Type.TString;
    is_family_product: Type.TLiteral<true>;
    family_display_mode: Type.TLiteral<"paged_next">;
    product_title: Type.TString;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    remaining_delist_time: Type.TString;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>]>;
export declare const ARSENAL_PAGE_TYPE_VALUES: readonly ["garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page", "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page"];
export declare const ARSENAL_CATALOG_ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    reason: Type.TString;
}>;
declare const _default: import("openclaw/plugin-sdk/tool-plugin").DefinedToolPluginEntry;
export default _default;
