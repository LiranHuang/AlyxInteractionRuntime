import { buildJsonPluginConfigSchema, definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
export const PLUGIN_ID = "qqma-source-reply-relay";
const DEFAULT_WORKER_URL = "http://127.0.0.1:18910/internal/qqma-source-reply-event";
const DEFAULT_AGENT_ID = "qqmanageragent";
const DEFAULT_TIMEOUT_MS = 1500;
const MAX_REPLY_CHARS = 5000;
const MAX_PENDING_FINALS = 256;
const configSchema = buildJsonPluginConfigSchema({
    type: "object",
    properties: {
        workerUrl: { type: "string", default: DEFAULT_WORKER_URL },
        agentId: { type: "string", default: DEFAULT_AGENT_ID },
        agentRoutes: { type: "object", additionalProperties: { type: "string" } },
        timeoutMs: { type: "number", minimum: 1, maximum: 5000, default: DEFAULT_TIMEOUT_MS },
    },
    additionalProperties: false,
});
function record(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}
function text(value) {
    return typeof value === "string" ? value.trim() : "";
}
function firstText(...values) {
    for (const value of values) {
        const out = text(value);
        if (out)
            return out;
    }
    return "";
}
function agentIdFromSessionKey(sessionKey) {
    const parts = sessionKey.split(":");
    return parts[0] === "agent" ? text(parts[1]) : "";
}
export function readConfig(value) {
    const timeout = Number(value?.timeoutMs ?? DEFAULT_TIMEOUT_MS);
    const agentRoutes = Object.create(null);
    if (value && Object.prototype.hasOwnProperty.call(value, "agentRoutes")) {
        for (const [agentId, url] of Object.entries(record(value.agentRoutes) ?? {})) {
            if (/^[a-z0-9][a-z0-9_-]{0,63}$/.test(agentId) && text(url))
                agentRoutes[agentId] = text(url);
        }
    }
    else {
        const agentId = text(value?.agentId) || DEFAULT_AGENT_ID;
        if (/^[a-z0-9][a-z0-9_-]{0,63}$/.test(agentId))
            agentRoutes[agentId] = text(value?.workerUrl) || DEFAULT_WORKER_URL;
    }
    return {
        agentRoutes,
        timeoutMs: Number.isFinite(timeout) ? Math.max(1, Math.min(5000, Math.floor(timeout))) : DEFAULT_TIMEOUT_MS,
    };
}
export function extractFinalReplyRelayPayload(event, context, expectedAgentId = DEFAULT_AGENT_ID, timestampMs = Date.now()) {
    const sessionKey = firstText(context.sessionKey, context.session_key, event.sessionKey, event.session_key);
    const observedAgentId = firstText(context.agentId, context.agent_id, event.agentId, event.agent_id) || agentIdFromSessionKey(sessionKey);
    const runId = firstText(event.runId, event.run_id, context.runId, context.run_id);
    const replyText = firstText(event.lastAssistantMessage, event.last_assistant_message);
    if (!sessionKey || !runId || observedAgentId !== expectedAgentId ||
        agentIdFromSessionKey(sessionKey) !== expectedAgentId || !replyText ||
        replyText === "NO_REPLY" || replyText.length > MAX_REPLY_CHARS)
        return null;
    return {
        session_key: sessionKey,
        text: replyText,
        timestamp_ms: Math.floor(timestampMs),
        run_id: runId,
        tool_call_id: "",
        idempotency_key: `final:${runId}`,
    };
}
export function takeFinalReplyForCompletedRun(pending, event, context) {
    const runId = firstText(event.runId, event.run_id, context.runId, context.run_id);
    if (!runId)
        return null;
    const payload = pending.get(runId) ?? null;
    pending.delete(runId);
    return event.success === true ? payload : null;
}
async function postSourceReply(workerUrl, payload, timeoutMs) {
    const response = await fetch(workerUrl, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(timeoutMs),
    });
    if (!response.ok)
        throw new Error(`QQAgent source-reply relay returned HTTP ${response.status}`);
    const result = record(await response.json());
    if (result?.ok !== true)
        throw new Error(`QQAgent source-reply relay rejected event: ${text(result?.error_message) || "unknown error"}`);
}
const plugin = definePluginEntry({
    id: PLUGIN_ID,
    name: "QQMA Source Reply Relay",
    description: "Relays each successful QQMA terminal reply once to the canonical QQAgent mirror queue.",
    configSchema,
    register(api) {
        const config = readConfig(api.pluginConfig);
        const pendingFinals = new Map();
        const ambiguousRuns = new Set();
        api.on("before_agent_finalize", async (event, context) => {
            const eventRecord = event;
            const contextRecord = context;
            const sessionKey = firstText(contextRecord.sessionKey, contextRecord.session_key, eventRecord.sessionKey, eventRecord.session_key);
            const agentId = agentIdFromSessionKey(sessionKey);
            if (!config.agentRoutes[agentId])
                return;
            const payload = extractFinalReplyRelayPayload(eventRecord, contextRecord, agentId);
            if (!payload)
                return;
            if (ambiguousRuns.has(payload.run_id))
                return;
            const previous = pendingFinals.get(payload.run_id);
            if (previous && previous.session_key !== payload.session_key) {
                pendingFinals.delete(payload.run_id);
                ambiguousRuns.add(payload.run_id);
                while (ambiguousRuns.size > MAX_PENDING_FINALS)
                    ambiguousRuns.delete(ambiguousRuns.values().next().value);
                api.logger.error(`qqma_final_reply_ambiguous_run run=${payload.run_id}`);
                return;
            }
            pendingFinals.set(payload.run_id, payload);
            while (pendingFinals.size > MAX_PENDING_FINALS)
                pendingFinals.delete(pendingFinals.keys().next().value);
            api.logger.info(`qqma_final_reply_captured session=${payload.session_key} run=${payload.run_id}`);
        }, { priority: 50, timeoutMs: 5000 });
        api.on("agent_end", async (event, context) => {
            const payload = takeFinalReplyForCompletedRun(pendingFinals, event, context);
            if (!payload)
                return;
            try {
                await postSourceReply(config.agentRoutes[agentIdFromSessionKey(payload.session_key)], payload, config.timeoutMs);
                api.logger.info(`qqma_final_reply_relayed session=${payload.session_key} run=${payload.run_id}`);
            }
            catch (error) {
                api.logger.error(`qqma_final_reply_relay_failed session=${payload.session_key} run=${payload.run_id} error=${String(error)}`);
            }
        }, { priority: 50, timeoutMs: 5000 });
    },
});
export default plugin;
//# sourceMappingURL=index.js.map