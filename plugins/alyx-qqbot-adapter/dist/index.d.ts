import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";
import type { PluginHookReplyDispatchEvent } from "openclaw/plugin-sdk/core";
export declare const PLUGIN_ID = "alyx-qqbot-adapter";
type JsonRecord = Record<string, unknown>;
type OutboundPlan = {
    mode: "text";
    target: {
        type: "group" | "c2c";
        id: string;
    };
    accountId: string;
    replyToId: string;
    text: string;
} | {
    mode: "rich_media";
    target: {
        type: "group" | "c2c";
        id: string;
    };
    accountId: string;
    replyToId: string;
    content: string;
    media: {
        kind: "image";
        source: {
            localPath: string;
        } | {
            url: string;
        };
    };
};
type ActionPlan = {
    action: "recall_message";
    target: {
        type: "group" | "c2c";
        id: string;
    };
    messageId: string;
} | {
    action: "set_group_mute";
    target: {
        type: "group";
        id: string;
    };
    memberOpenid: string;
    durationSeconds: number;
} | {
    action: "get_group_mute_state" | "get_group_info" | "get_bot_state";
    target: {
        type: "group";
        id: string;
    };
} | {
    action: "list_join_requests";
    target: {
        type: "group";
        id: string;
    };
    cursor: string;
    limit: number;
} | {
    action: "review_join_request";
    target: {
        type: "group";
        id: string;
    };
    memberOpenid: string;
    joinRequestId: string;
    approve: boolean;
    rejectReason: string;
    addToMemberBlacklist: boolean;
} | {
    action: "input_notify";
    target: {
        type: "c2c";
        id: string;
    };
    replyToId: string;
    durationSeconds: number;
};
type AdapterConfig = {
    airUrl: string;
    sharedToken: string;
    accountId: string;
    selfOpenids: string[];
    claimDirect: boolean;
    timeoutMs: number;
    mediaLocalRoots: string[];
};
export type AlyxInteractionRuntimeInboundPayload = {
    channel: "qqbot";
    account_id: string;
    message_id: string;
    scene: "group" | "private";
    group_openid: string;
    sender_openid: string;
    sender_name: string;
    text: string;
    mentioned: boolean;
    mentioned_user_ids: string[];
    mentioned_users: Array<{
        openid: string;
        name: string;
    }>;
    reply_to_id: string;
    reply_to_body: string;
    media_paths: string[];
    media_urls: string[];
    media_types: string[];
    timestamp_seconds: number;
};
type MediaPathConverter = (value: string) => string;
export declare function alyxReadableMediaPath(value: string): string;
export declare function buildOutboundPlan(body: JsonRecord): OutboundPlan;
export declare function buildActionPlan(body: JsonRecord): ActionPlan;
export declare function wslHostIpv4(routeTable?: string): string;
export declare function buildInboundPayload(event: PluginHookReplyDispatchEvent, config: AdapterConfig, groups?: JsonRecord, mediaPathConverter?: MediaPathConverter): AlyxInteractionRuntimeInboundPayload | null;
export declare function queueInboundClaim(config: AdapterConfig, payload: AlyxInteractionRuntimeInboundPayload, onSuccess: () => void, onFailure: (error: unknown) => void, submit?: (config: AdapterConfig, payload: AlyxInteractionRuntimeInboundPayload) => Promise<void>): void;
declare const plugin: OpenClawPluginDefinition;
export default plugin;
