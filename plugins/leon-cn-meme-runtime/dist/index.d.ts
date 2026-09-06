import { Type } from "typebox";
type JsonObject = Record<string, unknown>;
type PluginConfig = {
    actionUrl?: string;
    actionToken?: string;
    timeoutMs?: number;
};
export declare const PLUGIN_ID = "leon-cn-meme-runtime";
export declare const TOOL_NAME = "leon_meme_action";
export declare const OWNER_UID = "534612161";
export declare const configSchema: Type.TObject<{
    actionUrl: Type.TOptional<Type.TString>;
    actionToken: Type.TString;
    timeoutMs: Type.TOptional<Type.TNumber>;
}>;
export declare const ACTION_PARAMETERS: Type.TObject<{
    action: Type.TUnion<[Type.TLiteral<"upsert_candidates">, Type.TLiteral<"record_pending_evidence">, Type.TLiteral<"list">, Type.TLiteral<"activate">, Type.TLiteral<"promote">, Type.TLiteral<"retire">, Type.TLiteral<"quarantine">]>;
    actor_user_id: Type.TString;
    candidates: Type.TOptional<Type.TArray<Type.TObject<{
        template: Type.TString;
        explanation: Type.TString;
        good_contexts: Type.TArray<Type.TString>;
        forbidden_contexts: Type.TArray<Type.TString>;
        source_urls: Type.TOptional<Type.TArray<Type.TString>>;
        source_message_ids: Type.TOptional<Type.TArray<Type.TString>>;
    }>>>;
    discoveries: Type.TOptional<Type.TArray<Type.TObject<{
        phrase: Type.TString;
        explanation_hint: Type.TOptional<Type.TString>;
        source_type: Type.TString;
        source_ref: Type.TOptional<Type.TString>;
        source_url: Type.TOptional<Type.TString>;
        message_id: Type.TOptional<Type.TString>;
        source_platform: Type.TOptional<Type.TString>;
        evidence_text: Type.TOptional<Type.TString>;
        confidence: Type.TOptional<Type.TNumber>;
        missing_fields: Type.TOptional<Type.TArray<Type.TString>>;
    }>>>;
    meme_id: Type.TOptional<Type.TString>;
    reason: Type.TOptional<Type.TString>;
    limit: Type.TOptional<Type.TNumber>;
}>;
export declare function runAction(payload: JsonObject, config: PluginConfig, signal?: AbortSignal): Promise<JsonObject>;
declare const _default: import("openclaw/plugin-sdk/tool-plugin").DefinedToolPluginEntry;
export default _default;
