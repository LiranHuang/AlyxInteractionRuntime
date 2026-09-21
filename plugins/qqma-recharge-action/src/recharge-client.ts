import { resolveRechargeConfig, timeoutMsForRechargeAction, type ResolvedRechargeConfig } from "./config.js";
import type { ArsenalCatalogAction, ArsenalCatalogToolPayload, JsonObject, RechargeAction, RechargeClientOptions, RechargePluginConfig, RechargeToolPayload } from "./types.js";

function jsonObject(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : null;
}

export function sanitizeErrorMessage(value: unknown): string {
  return String(value ?? "")
    .replace(/Bearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [REDACTED]")
    .replace(/(authorization\s*[:=]\s*)[^\s,}]+/gi, "$1[REDACTED]")
    .replace(/(cookie\s*[:=]\s*)[^,}]+/gi, "$1[REDACTED]")
    .replace(/(api[_-]?key\s*[:=]\s*)[^\s,}]+/gi, "$1[REDACTED]")
    .slice(0, 500);
}

function timeoutSignal(timeoutMs: number): AbortSignal {
  if (typeof AbortSignal.timeout === "function") {
    return AbortSignal.timeout(timeoutMs);
  }
  const controller = new AbortController();
  setTimeout(() => controller.abort(new Error("qqma_recharge_action_timeout")), timeoutMs);
  return controller.signal;
}

function composeSignal(signal: AbortSignal | undefined, timeoutMs: number): AbortSignal {
  const timer = timeoutSignal(timeoutMs);
  if (!signal) return timer;
  if (typeof AbortSignal.any === "function") {
    return AbortSignal.any([signal, timer]);
  }
  if (signal.aborted) return signal;
  return timer;
}

export async function runRechargeTool(
  action: RechargeAction,
  payload: RechargeToolPayload,
  config: RechargePluginConfig = {},
  options: RechargeClientOptions = {},
): Promise<JsonObject> {
  const resolved: ResolvedRechargeConfig = resolveRechargeConfig(config);
  if (resolved.dryRun) {
    return {
      ok: true,
      dry_run: true,
      action,
      payload,
    };
  }

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") {
    throw new Error("qqma_recharge_action_fetch_unavailable");
  }

  const response = await fetchImpl(resolved.qqagentActionUrl, {
    method: "POST",
    headers: { "content-type": "application/json; charset=utf-8" },
    body: JSON.stringify({ action, ...payload }),
    signal: composeSignal(options.signal, timeoutMsForRechargeAction(action, resolved)),
  });

  const data = jsonObject(await response.json().catch(() => ({})));
  const result = jsonObject(data?.result);
  if (!response.ok || !data || data.ok !== true || !result) {
    const detail = result?.reason ?? result?.error ?? result?.status ?? data?.detail ?? data?.error ?? `qqma_recharge_action_http_${response.status}`;
    throw new Error(sanitizeErrorMessage(detail));
  }
  return result;
}

export async function runRecordingProductTool(
  payload: JsonObject,
  config: RechargePluginConfig = {},
  options: RechargeClientOptions = {},
): Promise<JsonObject> {
  const resolved: ResolvedRechargeConfig = resolveRechargeConfig(config);
  if (resolved.dryRun) {
    return {
      ok: true,
      dry_run: true,
      tool: "recording_product",
      payload,
    };
  }

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") {
    throw new Error("recording_product_fetch_unavailable");
  }

  const response = await fetchImpl(resolved.recordingProductUrl, {
    method: "POST",
    headers: { "content-type": "application/json; charset=utf-8" },
    body: JSON.stringify(payload),
    signal: composeSignal(options.signal, resolved.timeoutMs),
  });

  const data = jsonObject(await response.json().catch(() => ({})));
  const result = jsonObject(data?.result);
  if (!response.ok || !data || !result) {
    const detail = result?.message ?? result?.reason ?? data?.detail ?? data?.error ?? `recording_product_http_${response.status}`;
    throw new Error(sanitizeErrorMessage(detail));
  }
  // HTTP 200 business rejections are ordinary same-turn tool results. They may
  // carry the bound screenshot/next-action bridge and must not become opaque exceptions.
  return result;
}

export async function runArsenalCatalogTool(
  action: ArsenalCatalogAction,
  payload: ArsenalCatalogToolPayload,
  config: RechargePluginConfig = {},
  options: RechargeClientOptions = {},
): Promise<JsonObject> {
  const resolved: ResolvedRechargeConfig = resolveRechargeConfig(config);
  if (resolved.dryRun) {
    return {
      ok: true,
      dry_run: true,
      action,
      tool: "arsenal_catalog_action",
      payload,
    };
  }

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") {
    throw new Error("arsenal_catalog_action_fetch_unavailable");
  }

  const response = await fetchImpl(resolved.arsenalCatalogActionUrl, {
    method: "POST",
    headers: { "content-type": "application/json; charset=utf-8" },
    body: JSON.stringify({ action, ...payload }),
    signal: composeSignal(options.signal, timeoutMsForRechargeAction(action, resolved)),
  });

  const data = jsonObject(await response.json().catch(() => ({})));
  const result = jsonObject(data?.result);
  if (!response.ok || !data || !result) {
    const detail = result?.reason ?? result?.error ?? result?.status ?? data?.detail ?? data?.error ?? `arsenal_catalog_action_http_${response.status}`;
    throw new Error(sanitizeErrorMessage(detail));
  }
  // Validation and lifecycle blockers are model-facing feedback, not transport failures.
  return result;
}
