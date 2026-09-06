import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { payloadTextResult } from "openclaw/plugin-sdk/agent-runtime";
import { Type } from "typebox";
export const PLUGIN_ID = "leon-cn-meme-runtime";
export const TOOL_NAME = "leon_meme_action";
export const OWNER_UID = "534612161";
export const configSchema = Type.Object({
    actionUrl: Type.Optional(Type.String({ default: "http://127.0.0.1:18912/internal/leon-meme-action" })),
    actionToken: Type.String({ minLength: 16 }),
    timeoutMs: Type.Optional(Type.Number({ minimum: 1, default: 15000 })),
}, { additionalProperties: false });
const Candidate = Type.Object({
    template: Type.String({ minLength: 1, maxLength: 120 }),
    explanation: Type.String({ minLength: 1, maxLength: 240 }),
    good_contexts: Type.Array(Type.String({ minLength: 1 }), { minItems: 1, maxItems: 12 }),
    forbidden_contexts: Type.Array(Type.String({ minLength: 1 }), { minItems: 1, maxItems: 12 }),
    source_urls: Type.Optional(Type.Array(Type.String({ minLength: 8 }), { maxItems: 8 })),
    source_message_ids: Type.Optional(Type.Array(Type.String({ minLength: 1 }), { maxItems: 12 })),
}, { additionalProperties: false });
const PendingDiscovery = Type.Object({
    phrase: Type.String({ minLength: 1, maxLength: 160 }),
    explanation_hint: Type.Optional(Type.String({ maxLength: 240 })),
    source_type: Type.String({ minLength: 1, maxLength: 48 }),
    source_ref: Type.Optional(Type.String({ maxLength: 500 })),
    source_url: Type.Optional(Type.String({ maxLength: 500 })),
    message_id: Type.Optional(Type.String({ maxLength: 160 })),
    source_platform: Type.Optional(Type.String({ maxLength: 32 })),
    evidence_text: Type.Optional(Type.String({ maxLength: 500 })),
    confidence: Type.Optional(Type.Number({ minimum: 0, maximum: 0.69 })),
    missing_fields: Type.Optional(Type.Array(Type.String({ minLength: 1 }), { maxItems: 12 })),
}, { additionalProperties: false });
export const ACTION_PARAMETERS = Type.Object({
    action: Type.Union([
        Type.Literal("upsert_candidates"), Type.Literal("record_pending_evidence"), Type.Literal("list"), Type.Literal("activate"),
        Type.Literal("promote"), Type.Literal("retire"), Type.Literal("quarantine"),
    ]),
    actor_user_id: Type.String({
        description: `Must be Leon owner UID ${OWNER_UID}. Never infer or substitute another UID.`,
    }),
    candidates: Type.Optional(Type.Array(Candidate, { maxItems: 30 })),
    discoveries: Type.Optional(Type.Array(PendingDiscovery, { maxItems: 100 })),
    meme_id: Type.Optional(Type.String()),
    reason: Type.Optional(Type.String({ maxLength: 160 })),
    limit: Type.Optional(Type.Number({ minimum: 1, maximum: 50 })),
}, { additionalProperties: false });
function sanitized(value) {
    return String(value ?? "")
        .replace(/Bearer\s+\S+/gi, "Bearer [REDACTED]")
        .replace(/(token\s*[:=]\s*)[^\s,}]+/gi, "$1[REDACTED]")
        .slice(0, 500);
}
export async function runAction(payload, config, signal) {
    if (String(payload.actor_user_id ?? "") !== OWNER_UID)
        throw new Error("leon_meme_owner_required");
    const actionUrl = String(config.actionUrl || "http://127.0.0.1:18912/internal/leon-meme-action").trim();
    const token = String(config.actionToken || "").trim();
    if (!actionUrl || token.length < 16)
        throw new Error("leon_meme_runtime_not_configured");
    const timeout = AbortSignal.timeout(Number(config.timeoutMs || 15000));
    const combined = signal && typeof AbortSignal.any === "function" ? AbortSignal.any([signal, timeout]) : timeout;
    const response = await fetch(actionUrl, {
        method: "POST",
        headers: { "content-type": "application/json; charset=utf-8", "x-qqagent-token": token },
        body: JSON.stringify(payload),
        signal: combined,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok !== true)
        throw new Error(sanitized(data.detail ?? data.error ?? `leon_meme_action_http_${response.status}`));
    return data;
}
export default defineToolPlugin({
    id: PLUGIN_ID,
    name: "Leon Chinese Meme Runtime",
    description: "Manage Leon's one canonical Chinese meme candidate and promotion runtime.",
    configSchema,
    tools: (tool) => [tool({
            name: TOOL_NAME,
            label: "Leon Meme Action",
            description: "After web_search or approved-human screening learns Chinese memes, call upsert_candidates when template and safety boundaries are ready; otherwise call record_pending_evidence so discoveries are not lost. list returns candidates, approved-human sources, and pending evidence. This tool never sends chat messages or edits SOUL/IDENTITY.",
            parameters: ACTION_PARAMETERS,
            optional: true,
            factory: ({ config }) => ({
                name: TOOL_NAME,
                label: "Leon Meme Action",
                description: "Persist ready meme candidates, retain incomplete discoveries, or manage lifecycle in Leon's canonical runtime.",
                parameters: ACTION_PARAMETERS,
                execute: async (_toolCallId, params, signal) => payloadTextResult(await runAction(params, config, signal)),
            }),
        })],
});
//# sourceMappingURL=index.js.map