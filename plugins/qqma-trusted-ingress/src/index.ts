import { timingSafeEqual } from "node:crypto";
import { buildJsonPluginConfigSchema, definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";
import { dispatchInboundMessageWithDispatcher } from "openclaw/plugin-sdk/reply-runtime";
import type { ReplyPayload } from "openclaw/plugin-sdk/reply-runtime";

export const PLUGIN_ID = "qqma-trusted-ingress";
export const GATEWAY_METHOD = "qqma.trustedIngress";
type JsonRecord = Record<string, unknown>;
type PluginConfig = { accountId: string; agentId: string; sharedSecret: string };
type TrustedIngress = { secret: string; senderId: string; groupId: string; messageId: string; text: string; scene: "private" | "group"; idempotencyKey: string };
function text(value: unknown): string { return typeof value === "string" ? value.trim() : ""; }
function fail(message: string): never { throw new Error("qqma_trusted_ingress_" + message); }
function constantTimeEqual(left: string, right: string): boolean { const a = Buffer.from(left); const b = Buffer.from(right); return a.length === b.length && timingSafeEqual(a, b); }
export function parseTrustedIngress(params: JsonRecord, config: PluginConfig): TrustedIngress {
  const secret = text(params.secret); if (!secret || !constantTimeEqual(secret, config.sharedSecret)) fail("bad_secret");
  const senderId = text(params.senderId), groupId = text(params.groupId), messageId = text(params.messageId), textBody = text(params.text), scene = text(params.scene), idempotencyKey = text(params.idempotencyKey);
  if (!senderId || !messageId || !textBody || !idempotencyKey) fail("missing_required_field");
  if (scene !== "private" && scene !== "group") fail("bad_scene");
  if ((scene === "group") !== Boolean(groupId)) fail("bad_group_binding");
  if (senderId.length > 128 || groupId.length > 128 || messageId.length > 256 || textBody.length > 20000 || idempotencyKey.length > 256) fail("field_too_large");
  if ("accountId" in params || "agentId" in params || "inboundAccessAuthorized" in params) fail("caller_selected_owner");
  return { secret, senderId, groupId, messageId, text: textBody, scene, idempotencyKey };
}
export function buildNativeInboundInput(request: TrustedIngress, config: PluginConfig): JsonRecord {
  const conversationId = request.scene === "group" ? request.groupId : request.senderId;
  return { channel: "qq", accountId: config.accountId, provider: "qq", surface: "qq", messageId: request.messageId, from: request.senderId, sender: { id: request.senderId, displayLabel: request.senderId }, conversation: { kind: request.scene === "group" ? "group" : "direct", id: conversationId, ...(request.scene === "group" ? { groupId: request.groupId } : {}) }, reply: { to: conversationId, replyToId: request.messageId, sourceReplyDeliveryMode: "none" }, message: { rawBody: request.text, body: request.text, bodyForAgent: request.text, inboundEventKind: "user_request" }, route: { agentId: config.agentId, accountId: config.accountId, routeSessionKey: "agent:" + config.agentId + ":qq:" + request.scene + ":" + conversationId }, access: { commands: { authorized: false }, mentions: { canDetectMention: true, wasMentioned: true, effectiveWasMentioned: true } }, extra: { OriginatingChannel: "qq", AccountId: config.accountId, SenderId: request.senderId, InboundAccessAuthorized: true }, idempotencyKey: request.idempotencyKey };
}
type InboundDispatcher = typeof dispatchInboundMessageWithDispatcher;
function payloadText(payload: ReplyPayload): string {
  return typeof payload.text === "string" ? payload.text.trim() : "";
}
export async function dispatchTrustedIngress(runtime: any, request: TrustedIngress, config: PluginConfig, cfg: unknown, dispatch: InboundDispatcher = dispatchInboundMessageWithDispatcher): Promise<{ reply: string; sessionKey: string; dispatchResult: unknown }> {
  const inbound = runtime?.channel?.inbound; if (!inbound?.buildContext) fail("native_inbound_unavailable");
  const input = buildNativeInboundInput(request, config); const context = await inbound.buildContext(input);
  const replies: string[] = [];
  const dispatchResult = await dispatch({
    ctx: context,
    cfg: cfg as Parameters<InboundDispatcher>[0]["cfg"],
    dispatcherOptions: {
      deliver: async (payload) => { const value = payloadText(payload); if (value) replies.push(value); },
    },
  });
  return { reply: replies.join("\n").trim(), sessionKey: String(context.SessionKey || ""), dispatchResult };
}
const plugin: OpenClawPluginDefinition = definePluginEntry({ id: PLUGIN_ID, name: "QQMA Trusted Ingress", description: "Native trusted QQ user ingress.", configSchema: buildJsonPluginConfigSchema({ type: "object", properties: { accountId: { type: "string" }, agentId: { type: "string" }, sharedSecret: { type: "string" } }, required: ["accountId", "agentId", "sharedSecret"], additionalProperties: false }), register(api: any) {
  const raw = (api.pluginConfig || {}) as JsonRecord; const config: PluginConfig = { accountId: text(raw.accountId), agentId: text(raw.agentId), sharedSecret: text(raw.sharedSecret) };
  if (!config.accountId || !config.agentId || !config.sharedSecret) throw new Error("qqma_trusted_ingress_missing_plugin_config");
  api.registerGatewayMethod(GATEWAY_METHOD, async ({ params, respond }: any) => { try { const request = parseTrustedIngress((params && typeof params === "object" ? params : {}) as JsonRecord, config); const result = await dispatchTrustedIngress(api.runtime, request, config, api.config); respond(true, { accepted: true, nativeDispatch: true, reply: result.reply, sessionKey: result.sessionKey }); } catch (error) { respond(false, undefined, { code: "INVALID_REQUEST", message: error instanceof Error ? error.message : String(error) }); } }, { scope: "operator.write" });
}}); export default plugin;
