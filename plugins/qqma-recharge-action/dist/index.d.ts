import { Type } from "typebox";
export declare const PLUGIN_ID = "qqma-recharge-action";
export declare const TOOL_NAME = "qqma_recharge_action";
export declare const TARGET_TYPE_VALUES: readonly ["shop_entry", "close_button", "shop_category", "target_product", "buy_button", "authorize_button", "verified_steam_authorization_skip_logout"];
export declare const configSchema: Type.TObject<{
    qqagentActionUrl: Type.TOptional<Type.TString>;
    timeoutMs: Type.TOptional<Type.TNumber>;
    logoutTimeoutMs: Type.TOptional<Type.TNumber>;
    dryRun: Type.TOptional<Type.TBoolean>;
}>;
export declare const ACTION_PARAMETERS: Type.TObject<{
    action: Type.TString;
    page_type: Type.TOptional<Type.TString>;
    relative_point: Type.TOptional<Type.TArray<Type.TNumber>>;
    grid_json: Type.TOptional<Type.TString>;
    visual_grid_json: Type.TOptional<Type.TString>;
    grid_cell: Type.TOptional<Type.TString>;
    wheel_delta: Type.TOptional<Type.TNumber>;
    product_name: Type.TOptional<Type.TString>;
    variant_label: Type.TOptional<Type.TString>;
    price_text: Type.TOptional<Type.TString>;
    target_type: Type.TOptional<Type.TUnion<[Type.TLiteral<"shop_entry">, Type.TLiteral<"close_button">, Type.TLiteral<"shop_category">, Type.TLiteral<"target_product">, Type.TLiteral<"buy_button">, Type.TLiteral<"authorize_button">, Type.TLiteral<"verified_steam_authorization_skip_logout">]>>;
    metadata_json: Type.TOptional<Type.TString>;
    precise_scroll: Type.TOptional<Type.TBoolean>;
    reason: Type.TOptional<Type.TString>;
    waiting: Type.TOptional<Type.TBoolean>;
}>;
declare const _default: import("openclaw/plugin-sdk/tool-plugin").DefinedToolPluginEntry;
export default _default;
