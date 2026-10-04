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

function composeSignal(signal: AbortSignal | undefined, timer: AbortSignal): AbortSignal {
  if (!signal) return timer;
  if (typeof AbortSignal.any === "function") {
    return AbortSignal.any([signal, timer]);
  }
  if (signal.aborted) return signal;
  return timer;
}

async function fetchToolRequest(
  tool: string, action: string, url: string, body: unknown,
  timeoutMs: number, options: RechargeClientOptions,
): Promise<Response> {
  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") throw new Error(`${tool}_fetch_unavailable`);
  const timer = timeoutSignal(timeoutMs);
  const signal = composeSignal(options.signal, timer);
  const started = performance.now();
  // Private bounded transport evidence, shared by both workflows. Never log
  // request bodies, order/account data, URLs, screenshots, or abort reasons.
  const record = (phase: string, error?: unknown) => {
    try {
      console.info(JSON.stringify({
        event: "qqma_action_transport", tool, action, phase,
        tool_call_id: String(options.toolCallId ?? "").slice(0, 128),
        at: new Date().toISOString(), elapsed_ms: Math.round(performance.now() - started),
        timeout_ms: timeoutMs, caller_aborted: options.signal?.aborted ?? false,
        local_timeout_aborted: timer.aborted,
        ...(error instanceof Error ? { error_name: error.name } : {}),
      }));
    } catch { /* Diagnostics must not alter action semantics. */ }
  };
  record("start");
  try {
    const result = await fetchImpl(url, {
      method: "POST",
      headers: { "content-type": "application/json; charset=utf-8" },
      body: JSON.stringify(body), signal,
    });
    record("headers");
    return result;
  } catch (error) {
    record("failed", error);
    throw error; // Preserve the original error; never replay a request.
  }
}

export async function runRechargeTool<Action extends RechargeAction>(
  action: Action,
  payload: RechargeToolPayload<Action>,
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

  const response = await fetchToolRequest("qqma_recharge_action", action,
    resolved.qqagentActionUrl, { action, ...payload }, timeoutMsForRechargeAction(action, resolved), options);

  const data = jsonObject(await response.json().catch(() => ({})));
  const result = jsonObject(data?.result);
  if (!response.ok || !data || !result) {
    const detail = result?.reason ?? result?.error ?? result?.status ?? data?.detail ?? data?.error ?? `qqma_recharge_action_http_${response.status}`;
    throw new Error(sanitizeErrorMessage(detail));
  }
  // HTTP 200 validation and lifecycle blockers are same-turn model feedback,
  // not transport failures. This matches arsenal_catalog_action.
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

  const response = await fetchToolRequest("recording_product", "recording_product",
    resolved.recordingProductUrl, payload, resolved.timeoutMs, options);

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

  const response = await fetchToolRequest("arsenal_catalog_action", action,
    resolved.arsenalCatalogActionUrl, { action, ...payload }, timeoutMsForRechargeAction(action, resolved), options);

  const data = jsonObject(await response.json().catch(() => ({})));
  const result = jsonObject(data?.result);
  if (!response.ok || !data || !result) {
    const detail = result?.reason ?? result?.error ?? result?.status ?? data?.detail ?? data?.error ?? `arsenal_catalog_action_http_${response.status}`;
    throw new Error(sanitizeErrorMessage(detail));
  }
  // Validation and lifecycle blockers are model-facing feedback, not transport failures.
  return result;
}
