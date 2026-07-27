import type { JsonObject, RechargeAction, RechargeClientOptions, RechargePluginConfig, RechargeToolPayload } from "./types.js";
export declare function sanitizeErrorMessage(value: unknown): string;
export declare function runRechargeTool(action: RechargeAction, payload: RechargeToolPayload, config?: RechargePluginConfig, options?: RechargeClientOptions): Promise<JsonObject>;
