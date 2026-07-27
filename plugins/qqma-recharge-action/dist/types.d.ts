export declare const RECHARGE_ACTIONS: readonly ["waiting", "close_page", "coordinate_click", "scroll_store", "logout_account", "finalize_purchase_success", "abort_with_report"];
export type RechargeAction = (typeof RECHARGE_ACTIONS)[number];
export type RechargeToolParams = {
    action: RechargeAction;
    page_type?: string;
    relative_point?: number[];
    grid_json?: string;
    visual_grid_json?: string;
    grid_cell?: string;
    wheel_delta?: number;
    product_name?: string;
    variant_label?: string;
    price_text?: string;
    target_type?: string;
    metadata_json?: string;
    precise_scroll?: boolean;
    reason?: string;
    waiting?: boolean;
};
export type RechargeToolPayload = Omit<RechargeToolParams, "action">;
export type RechargePluginConfig = {
    qqagentActionUrl?: string;
    recordingProductUrl?: string;
    timeoutMs?: number;
    logoutTimeoutMs?: number;
    dryRun?: boolean;
};
export type RechargeClientOptions = {
    signal?: AbortSignal;
    fetchImpl?: typeof fetch;
};
export type JsonObject = Record<string, unknown>;
