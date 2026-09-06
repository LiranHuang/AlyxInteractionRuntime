import { buildJsonPluginConfigSchema, definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";

export const PLUGIN_ID = "qqma-source-reply-relay";
const DEFAULT_WORKER_URL = "http://127.0.0.1:18910/internal/qqma-source-reply-event";
const DEFAULT_AGENT_ID = "qqmanageragent";
const DEFAULT_TIMEOUT_MS = 1500;

type JsonRecord = Record<string, unknown>;

type RelayConfig = {
  workerUrl: string;
  agentId: string;
  timeoutMs: number;
};

export type SourceReplyRelayPayload = {
  session_key: string;
  text: string;
  timestamp_ms: number;
  run_id: string;
  tool_call_id: string;
  idempotency_key: string;
};

const configSchema = buildJsonPluginConfigSchema({
  type: "object",
  properties: {
    workerUrl: { type: "string", default: DEFAULT_WORKER_URL },
    agentId: { type: "string", default: DEFAULT_AGENT_ID },
    timeoutMs: { type: "number", minimum: 1, maximum: 5000, default: DEFAULT_TIMEOUT_MS },
  },
  additionalProperties: false,
});

function record(value: unknown): JsonRecord | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonRecord : null;
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function firstText(...values: unknown[]): string {
  for (const value of values) {
    const out = text(value);
    if (out) return out;
  }
  return "";
}

function agentIdFromSessionKey(sessionKey: string): string {
  const parts = sessionKey.split(":");
  return parts[0] === "agent" ? text(parts[1]) : "";
}

function readConfig(value: JsonRecord | undefined): RelayConfig {
  const timeout = Number(value?.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  return {
    workerUrl: text(value?.workerUrl) || DEFAULT_WORKER_URL,
    agentId: text(value?.agentId) || DEFAULT_AGENT_ID,
    timeoutMs: Number.isFinite(timeout) ? Math.max(1, Math.min(5000, Math.floor(timeout))) : DEFAULT_TIMEOUT_MS,
  };
}

export function extractSourceReplyRelayPayload(
  event: JsonRecord,
  context: JsonRecord,
  expectedAgentId = DEFAULT_AGENT_ID,
  timestampMs = Date.now(),
): SourceReplyRelayPayload | null {
  const toolName = firstText(event.toolName, event.tool_name, event.name, event.tool);
  if (toolName !== "message" || firstText(event.error, event.errorMessage, event.error_message)) return null;
  const sessionKey = firstText(context.sessionKey, context.session_key, event.sessionKey, event.session_key);
  const observedAgentId = firstText(context.agentId, context.agent_id, event.agentId, event.agent_id) || agentIdFromSessionKey(sessionKey);
  if (!sessionKey || observedAgentId !== expectedAgentId) return null;

  const result = record(event.result);
  const details = record(result?.details) ?? record(event.details);
  const sourceReply = record(details?.sourceReply ?? details?.source_reply);
  const deliveryStatus = text(details?.deliveryStatus ?? details?.delivery_status).toLowerCase();
  if (!details || text(details.sourceReplySink ?? details.source_reply_sink) !== "internal-ui") return null;
  const successStatuses = new Set(["sent", "queued", "accepted", "ok", "success"]);
  if (deliveryStatus && !successStatuses.has(deliveryStatus)) return null;
  const replyText = text(sourceReply?.text ?? sourceReply?.message ?? sourceReply?.content);
  if (!replyText) return null;

  return {
    session_key: sessionKey,
    text: replyText,
    timestamp_ms: Math.floor(timestampMs),
    run_id: firstText(event.runId, event.run_id, context.runId, context.run_id),
    tool_call_id: firstText(event.toolCallId, event.tool_call_id, context.toolCallId, context.tool_call_id),
    idempotency_key: text(details.idempotencyKey ?? details.idempotency_key),
  };
}

async function postSourceReply(workerUrl: string, payload: SourceReplyRelayPayload, timeoutMs: number): Promise<void> {
  const response = await fetch(workerUrl, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(timeoutMs),
  });
  if (!response.ok) throw new Error(`QQAgent source-reply relay returned HTTP ${response.status}`);
  const result = record(await response.json());
  if (result?.ok !== true) throw new Error(`QQAgent source-reply relay rejected event: ${text(result?.error_message) || "unknown error"}`);
}

const plugin: OpenClawPluginDefinition = definePluginEntry({
  id: PLUGIN_ID,
  name: "QQMA Source Reply Relay",
  description: "Relays completed QQMA internal source replies to the canonical QQAgent mirror queue.",
  configSchema,
  register(api) {
    const config = readConfig(api.pluginConfig);
    api.on("after_tool_call", async (event, context) => {
      const payload = extractSourceReplyRelayPayload(event as unknown as JsonRecord, context as unknown as JsonRecord, config.agentId);
      if (!payload) return;
      try {
        await postSourceReply(config.workerUrl, payload, config.timeoutMs);
        api.logger.info(`qqma_source_reply_relayed session=${payload.session_key} run=${payload.run_id} tool_call=${payload.tool_call_id}`);
      } catch (error) {
        api.logger.error(`qqma_source_reply_relay_failed session=${payload.session_key} run=${payload.run_id} tool_call=${payload.tool_call_id} error=${String(error)}`);
      }
    }, { priority: 50, timeoutMs: 5000 });
  },
});

export default plugin;
