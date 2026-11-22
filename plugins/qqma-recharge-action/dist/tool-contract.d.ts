import { Type } from "typebox";
export declare const PLUGIN_ID = "qqma-recharge-action";
export declare const TOOL_NAME = "qqma_recharge_action";
export declare const ARSENAL_CATALOG_TOOL_NAME = "arsenal_catalog_action";
export declare const TARGET_TYPE_VALUES: readonly ["shop_entry", "page_exit", "shop_category", "target_product", "buy_button", "authorize_button", "verified_steam_authorization_skip_logout"];
export declare const configSchema: Type.TObject<{
    alyxActionUrl: Type.TOptional<Type.TString>;
    arsenalCatalogActionUrl: Type.TOptional<Type.TString>;
    recordingProductUrl: Type.TOptional<Type.TString>;
    timeoutMs: Type.TOptional<Type.TNumber>;
    logoutTimeoutMs: Type.TOptional<Type.TNumber>;
    dryRun: Type.TOptional<Type.TBoolean>;
}>;
export declare const ARSENAL_PAGE_TYPE_VALUES: readonly ["garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page", "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page"];
export declare const ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS: Type.TObject<{
    action: Type.TLiteral<"coordinate_click">;
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    grid_cell: Type.TString;
    reason: Type.TString;
}>;
export declare const ARSENAL_COMMON_WAITING_PARAMETERS: Type.TObject<{
    action: Type.TLiteral<"waiting">;
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    reason: Type.TString;
}>;
export declare const ARSENAL_COMMON_LOGOUT_PARAMETERS: Type.TObject<{
    action: Type.TLiteral<"logout_account">;
    page_type: Type.TUnion<[Type.TLiteral<"garage_page">, Type.TLiteral<"lobby_page">, Type.TLiteral<"login_page">, Type.TLiteral<"shop_page">, Type.TLiteral<"product_detail_page">, Type.TLiteral<"task_popup">, Type.TLiteral<"news_popup">, Type.TLiteral<"product_popup">, Type.TLiteral<"push_product_page">, Type.TLiteral<"payment_page">, Type.TLiteral<"loading_page">]>;
    reason: Type.TString;
}>;
export declare const ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS: Type.TObject<{
    action: Type.TLiteral<"scroll_store">;
    page_type: Type.TLiteral<"shop_page">;
    wheel_delta: Type.TUnion<[Type.TInteger, Type.TInteger]>;
    grid_cell: Type.TOptional<Type.TString>;
    reason: Type.TString;
}>;
export declare const ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    reason: Type.TString;
}>;
export declare const RECORDING_PRODUCT_PARAMETERS: Type.TUnion<[Type.TObject<{
    remaining_delist_time: Type.TOptional<Type.TString>;
    recording_structure: Type.TLiteral<"all_visible_family">;
    layout_evidence: Type.TObject<{
        visible_usd_options: Type.TArray<Type.TObject<{
            title: Type.TString;
            price_text: Type.TString;
        }>>;
        visible_family_controls: Type.TArray<Type.TString>;
    }>;
    product_title: Type.TString;
    family_title: Type.TString;
    family_base_title: Type.TString;
    family_members: Type.TArray<Type.TObject<{
        title: Type.TString;
        price_text: Type.TString;
        contents: Type.TOptional<Type.TArray<Type.TString>>;
        labels: Type.TOptional<Type.TArray<Type.TString>>;
        remaining_delist_time: Type.TString;
    }>>;
    price_text: Type.TLiteral<"">;
    page_type: Type.TUnion<[Type.TLiteral<"product_detail_page">, Type.TLiteral<"push_product_page">]>;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>, Type.TObject<{
    recording_structure: Type.TLiteral<"paged_family">;
    layout_evidence: Type.TObject<{
        visible_usd_options: Type.TArray<Type.TObject<{
            title: Type.TString;
            price_text: Type.TString;
        }>>;
        visible_family_controls: Type.TArray<Type.TUnion<[Type.TLiteral<"上个">, Type.TLiteral<"上一个">, Type.TLiteral<"下个">, Type.TLiteral<"下一个">, Type.TLiteral<"同组箭头">, Type.TLiteral<"页码圆点">]>>;
    }>;
    price_text: Type.TString;
    family_collection_complete: Type.TOptional<Type.TBoolean>;
    page_type: Type.TUnion<[Type.TLiteral<"product_detail_page">, Type.TLiteral<"push_product_page">]>;
    product_title: Type.TString;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    remaining_delist_time: Type.TString;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>, Type.TObject<{
    recording_structure: Type.TLiteral<"single_product">;
    layout_evidence: Type.TObject<{
        visible_usd_options: Type.TArray<Type.TObject<{
            title: Type.TString;
            price_text: Type.TString;
        }>>;
        visible_family_controls: Type.TArray<Type.TString>;
    }>;
    price_text: Type.TString;
    page_type: Type.TUnion<[Type.TLiteral<"product_detail_page">, Type.TLiteral<"push_product_page">]>;
    product_title: Type.TString;
    labels: Type.TOptional<Type.TArray<Type.TString>>;
    contents: Type.TOptional<Type.TArray<Type.TString>>;
    remaining_delist_time: Type.TString;
    reason: Type.TString;
    action: Type.TLiteral<"recording_product">;
}>]>;
export declare const ARSENAL_CATALOG_ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    reason: Type.TString;
}>;
export declare const DSH_RECHARGE_PARAMETERS: Record<string, unknown>;
export declare const DSH_ARSENAL_CATALOG_PARAMETERS: Record<string, unknown>;
/** Validate full canonical constraints immediately before any business action. */
export declare function validateArsenalActionArguments(tool: string, value: unknown): boolean;
