import type { ArsenalCatalogAction, ArsenalCatalogToolPayload, JsonObject, RechargeAction, RechargeClientOptions, RechargePluginConfig, RechargeToolPayload } from "./types.js";
export declare function sanitizeErrorMessage(value: unknown): string;
export declare function runRechargeTool<Action extends RechargeAction>(action: Action, payload: RechargeToolPayload<Action>, config?: RechargePluginConfig, options?: RechargeClientOptions): Promise<JsonObject>;
export declare function runRecordingProductTool(payload: JsonObject, config?: RechargePluginConfig, options?: RechargeClientOptions): Promise<JsonObject>;
export declare function runArsenalCatalogTool(action: ArsenalCatalogAction, payload: ArsenalCatalogToolPayload, config?: RechargePluginConfig, options?: RechargeClientOptions): Promise<JsonObject>;
