import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";
import { dispatchInboundMessageWithDispatcher } from "openclaw/plugin-sdk/reply-runtime";
export declare const PLUGIN_ID = "qqma-trusted-ingress";
export declare const GATEWAY_METHOD = "qqma.trustedIngress";
type JsonRecord = Record<string, unknown>;
type PluginConfig = {
    accountId: string;
    agentId: string;
    sharedSecret: string;
};
type TrustedIngress = {
    secret: string;
    senderId: string;
    groupId: string;
    messageId: string;
    text: string;
    scene: "private" | "group";
    idempotencyKey: string;
};
export declare function parseTrustedIngress(params: JsonRecord, config: PluginConfig): TrustedIngress;
export declare function buildNativeInboundInput(request: TrustedIngress, config: PluginConfig): JsonRecord;
type InboundDispatcher = typeof dispatchInboundMessageWithDispatcher;
export declare function dispatchTrustedIngress(runtime: any, request: TrustedIngress, config: PluginConfig, cfg: unknown, dispatch?: InboundDispatcher): Promise<{
    reply: string;
    sessionKey: string;
    dispatchResult: unknown;
}>;
declare const plugin: OpenClawPluginDefinition;
export default plugin;
