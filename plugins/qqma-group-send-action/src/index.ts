import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { Type } from "typebox";

export const PLUGIN_ID = "qqma-group-send-action";
export const TOOL_NAME = "qqa_group_send";
export const DEFAULT_QQA_URL = "http://127.0.0.1:18910/api/v1/messages/send";
export const DEFAULT_TIMEOUT_MS = 10_000;

export type JsonObject = Record<string, unknown>;
export type GroupSendPluginConfig = {
  qqaUrl?: string;
  allowedGroupIds?: string[];
  timeoutMs?: number;
};
export type GroupSendParams = {
  group_id: string;
  text: string;
  reason: string;
};
export type GroupSendResult = {
  accepted: true;
  success: true;
  group_id: string;
  delivery_status: string;
  skipped: boolean;
  reason: string;
  transport: string;
  message_id: string;
};

type FetchLike = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;

export const configSchema = Type.Object({
  qqaUrl: Type.Optional(Type.String({ default: DEFAULT_QQA_URL })),
  allowedGroupIds: Type.Array(Type.String({ pattern: "^[1-9]\\d{4,19}$" }), { minItems: 1 }),
  timeoutMs: Type.Optional(Type.Number({ minimum: 100, maximum: 60_000, default: DEFAULT_TIMEOUT_MS })),
}, { additionalProperties: false });

export const GROUP_SEND_PARAMETERS = Type.Object({
  group_id: Type.String({
    pattern: "^[1-9]\\d{4,19}$",
    description: "Exact QQ group ID. The configured plugin allowlist must also authorize it.",
  }),
  text: Type.String({
    minLength: 1,
    maxLength: 12_000,
    description: "Exact message body to send through QQA. Keep wording and line breaks unchanged. Plain @QQ-number tokens are converted by QQA into native mentions.",
  }),
  reason: Type.String({
    minLength: 1,
    maxLength: 500,
    description: "Concise user authorization and purpose for this external group send.",
  }),
}, { additionalProperties: false });

function record(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function boundedTimeout(value: unknown): number {
  const parsed = Number(value ?? DEFAULT_TIMEOUT_MS);
  if (!Number.isFinite(parsed)) return DEFAULT_TIMEOUT_MS;
  return Math.max(100, Math.min(60_000, Math.floor(parsed)));
}

function sanitizedError(value: unknown): string {
  return String(value ?? "")
    .replace(/Bearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [REDACTED]")
    .replace(/(authorization\s*[:=]\s*)[^\s,}]+/gi, "$1[REDACTED]")
    .replace(/(cookie\s*[:=]\s*)[^,}]+/gi, "$1[REDACTED]")
    .slice(0, 500);
}

function responseMessageId(adapter: JsonObject): string {
  const body = record(adapter.body);
  const data = record(body?.data);
  for (const value of [adapter.message_id, data?.message_id, data?.message_seq, body?.message_id]) {
    const candidate = text(value);
    if (candidate) return candidate;
  }
  return "";
}

export async function runGroupSend(
  params: GroupSendParams,
  pluginConfig: GroupSendPluginConfig,
  options: { fetchImpl?: FetchLike; signal?: AbortSignal } = {},
): Promise<GroupSendResult> {
  const groupId = text(params.group_id);
  const allowedGroupIds = new Set((pluginConfig.allowedGroupIds ?? []).map(text).filter(Boolean));
  if (!allowedGroupIds.has(groupId)) throw new Error("qqa_group_send_group_not_allowed");
  if (typeof params.text !== "string" || !params.text.trim()) throw new Error("qqa_group_send_empty_text");

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") throw new Error("qqa_group_send_fetch_unavailable");
  const qqaUrl = text(pluginConfig.qqaUrl) || DEFAULT_QQA_URL;
  const timeoutSignal = AbortSignal.timeout(boundedTimeout(pluginConfig.timeoutMs));
  const signal = options.signal && typeof AbortSignal.any === "function"
    ? AbortSignal.any([options.signal, timeoutSignal])
    : options.signal ?? timeoutSignal;

  let response: Response;
  try {
    response = await fetchImpl(qqaUrl, {
      method: "POST",
      headers: { "content-type": "application/json; charset=utf-8" },
      body: JSON.stringify({
        channel: "qq_group_default",
        target: { id: groupId },
        content: { text: params.text },
      }),
      signal,
    });
  } catch (error) {
    throw new Error(`qqa_group_send_delivery_outcome_unknown:${sanitizedError(error)}`);
  }

  const payload = record(await response.json().catch(() => null));
  const adapter = record(payload?.adapter_response);
  if (!response.ok || payload?.accepted !== true || !adapter || adapter.success !== true) {
    const detail = adapter?.reason ?? payload?.detail ?? payload?.error ?? `http_${response.status}`;
    throw new Error(`qqa_group_send_rejected:${sanitizedError(detail)}`);
  }

  return {
    accepted: true,
    success: true,
    group_id: groupId,
    delivery_status: text(adapter.delivery_status) || (adapter.skipped === true ? "duplicate_suppressed" : "success"),
    skipped: adapter.skipped === true,
    reason: text(adapter.reason),
    transport: text(adapter.transport),
    message_id: responseMessageId(adapter),
  };
}

export default defineToolPlugin({
  id: PLUGIN_ID,
  name: "QQA Group Send Action",
  description: "Controlled QQManagerAgent group-message delivery through QQA's canonical outbound service.",
  configSchema,
  tools: (tool) => [
    tool({
      name: TOOL_NAME,
      label: "QQA Group Send",
      description: "Send one exact, user-authorized QQ group message through QQA. QQA owns mention conversion, transport selection, deduplication, auditing, and delivery validation.",
      parameters: GROUP_SEND_PARAMETERS,
      optional: true,
      factory: ({ config }) => ({
        name: TOOL_NAME,
        label: "QQA Group Send",
        catalogMode: "direct-only",
        description: "Send one exact, user-authorized QQ group message through QQA. QQA owns mention conversion, transport selection, deduplication, auditing, and delivery validation.",
        parameters: GROUP_SEND_PARAMETERS,
        execute: async (_toolCallId, params, signal) => {
          const result = await runGroupSend(params as GroupSendParams, config as GroupSendPluginConfig, { signal });
          return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
            details: result,
          };
        },
      }),
    }),
  ],
});
