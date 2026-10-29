import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";
export declare const PLUGIN_ID = "qqma-source-reply-relay";
type JsonRecord = Record<string, unknown>;
type RelayConfig = {
    agentRoutes: Record<string, string>;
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
export declare function readConfig(value: JsonRecord | undefined): RelayConfig;
export declare function extractFinalReplyRelayPayload(event: JsonRecord, context: JsonRecord, expectedAgentId?: string, timestampMs?: number): SourceReplyRelayPayload | null;
export declare function takeFinalReplyForCompletedRun(pending: Map<string, SourceReplyRelayPayload>, event: JsonRecord, context: JsonRecord): SourceReplyRelayPayload | null;
declare const plugin: OpenClawPluginDefinition;
export default plugin;
