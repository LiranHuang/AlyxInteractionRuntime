import { createHash } from "node:crypto";

import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { Type } from "typebox";

export const PLUGIN_ID = "qqma-group-send-action";
export const TOOL_NAME = "qqa_group_send";
export const QQA_GROUP_SEND_URL = "http://127.0.0.1:18910/api/v1/messages/send";
export const DEFAULT_TIMEOUT_MS = 10_000;

export type JsonObject = Record<string, unknown>;
export type GroupSendPluginConfig = {
  allowedGroupIds?: string[];
  timeoutMs?: number;
};
export type GroupSendParams = {
  group_id: string;
  text: string;
  idempotency_key: string;
  reason: string;
};
export type GroupSendResult = {
  success: true;
  outcome: "sent" | "deduplicated";
  group_id: string;
  idempotency_key: string;
  text_sha256: string;
  delivery_status: "success";
  deduplicated: boolean;
  retry_safe: false;
  reason: string;
  transport: string;
  message_id: string;
};

type FetchLike = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;

export const configSchema = Type.Object({
  allowedGroupIds: Type.Array(Type.String({ pattern: "^[1-9]\\d{4,19}$" }), { minItems: 1 }),
  timeoutMs: Type.Optional(Type.Number({ minimum: 100, maximum: 60_000, default: DEFAULT_TIMEOUT_MS })),
}, { additionalProperties: false });

export const GROUP_SEND_PARAMETERS = Type.Object({
  group_id: Type.String({
    pattern: "^[1-9]\\d{4,19}$",
    description: "Exact QQ group ID. The configured plugin allowlist and QQA's canonical group ACL must both authorize it.",
  }),
  text: Type.String({
    minLength: 1,
    maxLength: 5_000,
    description: "Exact text to send through QQA. Keep wording and line breaks unchanged. Valid plain @QQ-number tokens become native mentions; media directives are not allowed.",
  }),
  idempotency_key: Type.String({
    pattern: "^[A-Za-z0-9._:-]{16,128}$",
    description: "Stable key for this intended send. Reuse the same key only when retrying the exact same group and text.",
  }),
  reason: Type.String({
    minLength: 1,
    maxLength: 500,
    description: "Concise user authorization and purpose recorded by QQA for this external group send.",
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
    .replace(/(token\s*[:=]\s*)[^\s,}]+/gi, "$1[REDACTED]")
    .slice(0, 500);
}

function groupSendToken(): string {
  return text(process.env.QQMA_GROUP_SEND_TOKEN);
}

function confirmedResult(
  result: JsonObject,
  groupId: string,
  idempotencyKey: string,
  expectedTextSha256: string,
): GroupSendResult {
  if (
    typeof result.outcome !== "string"
    || typeof result.delivery_status !== "string"
    || typeof result.reason !== "string"
    || typeof result.group_id !== "string"
    || typeof result.idempotency_key !== "string"
    || typeof result.text_sha256 !== "string"
    || typeof result.transport !== "string"
    || typeof result.message_id !== "string"
    || result.retry_safe !== false
  ) {
    throw new Error("qqa_group_send_response_schema_invalid");
  }
  const outcome = result.outcome;
  const deliveryStatus = result.delivery_status;
  const deduplicated = result.deduplicated === true;
  const sent = outcome === "sent" && result.deduplicated === false;
  const duplicate = outcome === "deduplicated" && deduplicated && result.reason === "duplicate_suppressed";
  if (result.success !== true || deliveryStatus !== "success" || (!sent && !duplicate)) {
    const reason = result.reason || "delivery_not_confirmed";
    throw new Error(`qqa_group_send_not_confirmed:${sanitizedError(`${outcome}:${deliveryStatus}:${reason}`)}`);
  }
  if (result.group_id !== groupId || result.idempotency_key !== idempotencyKey) {
    throw new Error("qqa_group_send_response_binding_mismatch");
  }
  const textSha256 = result.text_sha256;
  if (!/^[a-f0-9]{64}$/.test(textSha256)) throw new Error("qqa_group_send_response_hash_missing");
  if (textSha256 !== expectedTextSha256) throw new Error("qqa_group_send_response_hash_mismatch");
  if (!new Set(["snowluma", "qqbot"]).has(result.transport)) {
    throw new Error("qqa_group_send_response_schema_invalid");
  }
  return {
    success: true,
    outcome: duplicate ? "deduplicated" : "sent",
    group_id: groupId,
    idempotency_key: idempotencyKey,
    text_sha256: textSha256,
    delivery_status: "success",
    deduplicated: duplicate,
    retry_safe: false,
    reason: result.reason,
    transport: result.transport,
    message_id: result.message_id,
  };
}

export async function runGroupSend(
  params: GroupSendParams,
  pluginConfig: GroupSendPluginConfig,
  options: { fetchImpl?: FetchLike; signal?: AbortSignal; token?: string } = {},
): Promise<GroupSendResult> {
  const groupId = params.group_id;
  if (typeof groupId !== "string" || !/^[1-9]\d{4,19}$/.test(groupId)) {
    throw new Error("qqa_group_send_invalid_group_id");
  }
  const allowedGroupIds = new Set(pluginConfig.allowedGroupIds ?? []);
  if (!allowedGroupIds.has(groupId)) throw new Error("qqa_group_send_group_not_allowed");
  if (typeof params.text !== "string" || !params.text.trim()) throw new Error("qqa_group_send_empty_text");
  if (/^\s*(?:MEDIA|AUDIO)\s*:/im.test(params.text)) throw new Error("qqa_group_send_media_directives_not_allowed");
  const idempotencyKey = params.idempotency_key;
  if (typeof idempotencyKey !== "string" || !/^[A-Za-z0-9._:-]{16,128}$/.test(idempotencyKey)) {
    throw new Error("qqa_group_send_invalid_idempotency_key");
  }
  const reason = params.reason;
  if (typeof reason !== "string" || !reason || reason !== reason.trim()) {
    throw new Error("qqa_group_send_reason_required");
  }
  const token = text(options.token) || groupSendToken();
  if (!token) throw new Error("qqa_group_send_token_not_configured");

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== "function") throw new Error("qqa_group_send_fetch_unavailable");
  const timeoutSignal = AbortSignal.timeout(boundedTimeout(pluginConfig.timeoutMs));
  const signal = options.signal && typeof AbortSignal.any === "function"
    ? AbortSignal.any([options.signal, timeoutSignal])
    : options.signal ?? timeoutSignal;

  let response: Response;
  try {
    response = await fetchImpl(QQA_GROUP_SEND_URL, {
      method: "POST",
      headers: {
        "content-type": "application/json; charset=utf-8",
        "x-qqma-group-send-token": token,
      },
      body: JSON.stringify({
        lane: "qqma_group_send_v1",
        group_id: groupId,
        text: params.text,
        idempotency_key: idempotencyKey,
        authorization_reason: reason,
      }),
      signal,
    });
  } catch (error) {
    throw new Error(`qqa_group_send_delivery_outcome_unknown:${sanitizedError(error)}`);
  }

  const payload = record(await response.json().catch(() => null));
  const result = record(payload?.result);
  if (!result) {
    const detail = payload?.detail ?? payload?.error ?? `http_${response.status}`;
    throw new Error(`qqa_group_send_rejected:${sanitizedError(detail)}`);
  }
  if (!response.ok || payload?.accepted !== true) {
    const detail = result.reason ?? payload?.detail ?? payload?.error ?? `http_${response.status}`;
    throw new Error(`qqa_group_send_rejected:${sanitizedError(detail)}`);
  }
  const expectedTextSha256 = createHash("sha256").update(params.text, "utf8").digest("hex");
  return confirmedResult(result, groupId, idempotencyKey, expectedTextSha256);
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
      description: "Send one exact, user-authorized QQ group message through QQA. QQA owns native mention conversion, transport selection, durable idempotency, auditing, and delivery validation.",
      parameters: GROUP_SEND_PARAMETERS,
      optional: true,
      factory: ({ config }) => ({
        name: TOOL_NAME,
        label: "QQA Group Send",
        catalogMode: "direct-only",
        description: "Send one exact, user-authorized QQ group message through QQA. QQA owns native mention conversion, transport selection, durable idempotency, auditing, and delivery validation.",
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
