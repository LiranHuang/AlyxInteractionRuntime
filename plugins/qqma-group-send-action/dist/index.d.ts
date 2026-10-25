import { Type } from "typebox";
export declare const PLUGIN_ID = "qqma-group-send-action";
export declare const TOOL_NAME = "qqa_group_send";
export declare const QQA_GROUP_SEND_URL = "http://127.0.0.1:18910/api/v1/messages/send";
export declare const DEFAULT_TIMEOUT_MS = 10000;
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
export declare const configSchema: Type.TObject<{
    allowedGroupIds: Type.TArray<Type.TString>;
    timeoutMs: Type.TOptional<Type.TNumber>;
}>;
export declare const GROUP_SEND_PARAMETERS: Type.TObject<{
    group_id: Type.TString;
    text: Type.TString;
    idempotency_key: Type.TString;
    reason: Type.TString;
}>;
export declare function runGroupSend(params: GroupSendParams, pluginConfig: GroupSendPluginConfig, options?: {
    fetchImpl?: FetchLike;
    signal?: AbortSignal;
    token?: string;
}): Promise<GroupSendResult>;
declare const _default: import("openclaw/plugin-sdk/tool-plugin").DefinedToolPluginEntry;
export default _default;
