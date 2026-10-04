import type { RechargePluginConfig } from "./types.js";

export const DEFAULT_QQAGENT_ACTION_URL = "http://127.0.0.1:18910/internal/qqma-recharge-action";
export const DEFAULT_ARSENAL_CATALOG_ACTION_URL = "http://127.0.0.1:18910/internal/arsenal-catalog-action";
export const DEFAULT_RECORDING_PRODUCT_URL = "http://127.0.0.1:18910/internal/recording-product";
// The HTTP deadline covers execution AND the fresh-frame response, not just
// mouse input: normal host execution allows 45s + 5s transport padding and
// capture allows 35s. Reserve time for existing evidence processing and images.
// Logout has a 120s host allowance. These are ceilings, never added delays.
export const DEFAULT_TIMEOUT_MS = 120_000;
export const DEFAULT_LOGOUT_TIMEOUT_MS = 210_000;

export type ResolvedRechargeConfig = {
  qqagentActionUrl: string;
  arsenalCatalogActionUrl: string;
  recordingProductUrl: string;
  timeoutMs: number;
  logoutTimeoutMs: number;
  dryRun: boolean;
};

export function resolveRechargeConfig(config: RechargePluginConfig = {}): ResolvedRechargeConfig {
  const url = String(config.qqagentActionUrl || process.env.QQAGENT_RECHARGE_ACTION_URL || DEFAULT_QQAGENT_ACTION_URL).trim();
  if (!url) {
    throw new Error("qqma_recharge_action_missing_action_url");
  }
  const arsenalCatalogActionUrl = String(config.arsenalCatalogActionUrl || process.env.QQAGENT_ARSENAL_CATALOG_ACTION_URL || DEFAULT_ARSENAL_CATALOG_ACTION_URL).trim();
  if (!arsenalCatalogActionUrl) {
    throw new Error("arsenal_catalog_action_missing_action_url");
  }
  const recordingProductUrl = String(config.recordingProductUrl || process.env.QQAGENT_RECORDING_PRODUCT_URL || DEFAULT_RECORDING_PRODUCT_URL).trim();
  if (!recordingProductUrl) {
    throw new Error("recording_product_missing_action_url");
  }
  const timeoutMs = Number(config.timeoutMs ?? process.env.QQAGENT_RECHARGE_ACTION_TIMEOUT_MS ?? DEFAULT_TIMEOUT_MS);
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    throw new Error("qqma_recharge_action_invalid_timeout_ms");
  }
  const logoutTimeoutMs = Number(config.logoutTimeoutMs ?? process.env.QQAGENT_RECHARGE_LOGOUT_ACTION_TIMEOUT_MS ?? DEFAULT_LOGOUT_TIMEOUT_MS);
  if (!Number.isFinite(logoutTimeoutMs) || logoutTimeoutMs <= 0) {
    throw new Error("qqma_recharge_action_invalid_logout_timeout_ms");
  }
  return {
    qqagentActionUrl: url,
    arsenalCatalogActionUrl,
    recordingProductUrl,
    timeoutMs,
    logoutTimeoutMs,
    dryRun: Boolean(config.dryRun),
  };
}

export function timeoutMsForRechargeAction(action: string, config: ResolvedRechargeConfig): number {
  if (action === "logout_account") {
    return Math.max(config.timeoutMs, config.logoutTimeoutMs);
  }
  return config.timeoutMs;
}
