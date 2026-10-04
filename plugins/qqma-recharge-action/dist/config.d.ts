import type { RechargePluginConfig } from "./types.js";
export declare const DEFAULT_QQAGENT_ACTION_URL = "http://127.0.0.1:18910/internal/qqma-recharge-action";
export declare const DEFAULT_ARSENAL_CATALOG_ACTION_URL = "http://127.0.0.1:18910/internal/arsenal-catalog-action";
export declare const DEFAULT_RECORDING_PRODUCT_URL = "http://127.0.0.1:18910/internal/recording-product";
export declare const DEFAULT_TIMEOUT_MS = 120000;
export declare const DEFAULT_LOGOUT_TIMEOUT_MS = 210000;
export type ResolvedRechargeConfig = {
    qqagentActionUrl: string;
    arsenalCatalogActionUrl: string;
    recordingProductUrl: string;
    timeoutMs: number;
    logoutTimeoutMs: number;
    dryRun: boolean;
};
export declare function resolveRechargeConfig(config?: RechargePluginConfig): ResolvedRechargeConfig;
export declare function timeoutMsForRechargeAction(action: string, config: ResolvedRechargeConfig): number;
