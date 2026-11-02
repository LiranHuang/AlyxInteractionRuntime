import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { isAbsolute, relative, resolve } from "node:path";
import {
  checkMessageReplyLimit,
  recordMessageReply,
  resolveQQBotAccount,
} from "@openclaw/qqbot/dist/api.js";
import { h as sendQQBotMedia } from "@openclaw/qqbot/dist/sender-CjDuU-uz.js";
import * as qqbotSenderRuntime from "@openclaw/qqbot/dist/sender-CjDuU-uz.js";
import { buildJsonPluginConfigSchema, definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import type { OpenClawPluginDefinition } from "openclaw/plugin-sdk/plugin-entry";
import type { PluginHookReplyDispatchContext, PluginHookReplyDispatchEvent } from "openclaw/plugin-sdk/core";

export const PLUGIN_ID = "alyx-qqbot-adapter";
const DEFAULT_AIR_URL = "http://wsl-host:18912/api/v1/webhooks/qqbot";
const DEFAULT_TIMEOUT_MS = 10_000;
const MAX_BODY_BYTES = 2 * 1024 * 1024;
const getQQBotAccessToken = (qqbotSenderRuntime as unknown as {
  o: (appId: string, clientSecret: string) => Promise<string>;
}).o;

type JsonRecord = Record<string, unknown>;

type OutboundPlan = {
  mode: "text";
  target: { type: "group" | "c2c"; id: string };
  accountId: string;
  replyToId: string;
  text: string;
} | {
  mode: "rich_media";
  target: { type: "group" | "c2c"; id: string };
  accountId: string;
  replyToId: string;
  content: string;
  media: { kind: "image"; source: { localPath: string } | { url: string } };
};

type ActionPlan = {
  action: "recall_message";
  target: { type: "group" | "c2c"; id: string };
  messageId: string;
} | {
  action: "set_group_mute";
  target: { type: "group"; id: string };
  memberOpenid: string;
  durationSeconds: number;
} | {
  action: "get_group_mute_state" | "get_group_info" | "get_bot_state";
  target: { type: "group"; id: string };
} | {
  action: "list_join_requests";
  target: { type: "group"; id: string };
  cursor: string;
  limit: number;
} | {
  action: "review_join_request";
  target: { type: "group"; id: string };
  memberOpenid: string;
  joinRequestId: string;
  approve: boolean;
  rejectReason: string;
  addToMemberBlacklist: boolean;
} | {
  action: "input_notify";
  target: { type: "c2c"; id: string };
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
  mentioned_users: Array<{ openid: string; name: string }>;
  reply_to_id: string;
  reply_to_body: string;
  media_paths: string[];
  media_urls: string[];
  media_types: string[];
  timestamp_seconds: number;
};

const configSchema = buildJsonPluginConfigSchema({
  type: "object",
  properties: {
    airUrl: { type: "string", default: DEFAULT_AIR_URL },
    sharedToken: { type: "string" },
    accountId: { type: "string", default: "default" },
    selfOpenids: { type: "array", items: { type: "string" }, default: [] },
    claimDirect: { type: "boolean", default: true },
    timeoutMs: { type: "number", minimum: 100, maximum: 60_000, default: DEFAULT_TIMEOUT_MS },
    mediaLocalRoots: { type: "array", items: { type: "string" }, default: ["/mnt/d/OpenClawWorkspaces", "/home/leon/.openclaw"] },
  },
  required: ["sharedToken"],
  additionalProperties: false,
});

function record(value: unknown): JsonRecord {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonRecord : {};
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

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : [];
}

type MediaPathConverter = (value: string) => string;

export function alyxReadableMediaPath(value: string): string {
  const source = text(value);
  if (!source || !source.startsWith("/")) return source;
  try {
    return text(execFileSync("wslpath", ["-w", source], {
      encoding: "utf8",
      timeout: 2_000,
      windowsHide: true,
    })) || source;
  } catch {
    return source;
  }
}

function outboundTarget(value: unknown): { type: "group" | "c2c"; id: string } {
  const match = /^qqbot:(group|c2c):(.+)$/.exec(text(value));
  if (!match || !match[2]) throw new Error("invalid qqbot target");
  return { type: match[1] as "group" | "c2c", id: match[2] };
}

export function buildOutboundPlan(body: JsonRecord): OutboundPlan {
  const target = outboundTarget(body.target);
  const accountId = text(body.account_id) || "default";
  const replyToId = text(body.reply_to_id);
  const media = record(body.media);
  const mediaKind = text(media.kind).toLowerCase();
  const mediaSource = text(media.source);
  if (mediaKind || mediaSource) {
    if (mediaKind !== "image" || !mediaSource) throw new Error("invalid structured media");
    const source = /^https?:\/\//i.test(mediaSource) ? { url: mediaSource } : { localPath: mediaSource };
    return {
      mode: "rich_media",
      target,
      accountId,
      replyToId,
      content: typeof body.content === "string" ? body.content.trim() : "",
      media: { kind: "image", source },
    };
  }
  const outboundText = text(body.text);
  if (!outboundText) throw new Error("empty outbound text");
  return { mode: "text", target, accountId, replyToId, text: outboundText };
}

function groupTarget(value: unknown): { type: "group"; id: string } {
  const target = outboundTarget(value);
  if (target.type !== "group") throw new Error("qqbot group target required");
  return { type: "group", id: target.id };
}

function c2cTarget(value: unknown): { type: "c2c"; id: string } {
  const target = outboundTarget(value);
  if (target.type !== "c2c") throw new Error("qqbot c2c target required");
  return { type: "c2c", id: target.id };
}

function boundedInteger(value: unknown, fallback: number, minimum: number, maximum: number): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.max(minimum, Math.min(maximum, Math.floor(parsed)));
}

export function buildActionPlan(body: JsonRecord): ActionPlan {
  const action = text(body.action).toLowerCase();
  if (action === "recall_message") {
    const messageId = text(body.message_id);
    if (!messageId) throw new Error("message_id is required");
    return { action, target: outboundTarget(body.target), messageId };
  }
  if (action === "set_group_mute") {
    const memberOpenid = text(body.member_openid);
    if (!memberOpenid) throw new Error("member_openid is required");
    return {
      action,
      target: groupTarget(body.target),
      memberOpenid,
      durationSeconds: boundedInteger(body.duration_seconds, 0, 0, 30 * 24 * 60 * 60),
    };
  }
  if (action === "get_group_mute_state" || action === "get_group_info" || action === "get_bot_state") {
    return { action, target: groupTarget(body.target) };
  }
  if (action === "list_join_requests") {
    return {
      action,
      target: groupTarget(body.target),
      cursor: text(body.cursor),
      limit: boundedInteger(body.limit, 20, 1, 100),
    };
  }
  if (action === "review_join_request") {
    const memberOpenid = text(body.member_openid);
    const joinRequestId = text(body.join_request_id);
    if (!memberOpenid || !joinRequestId) throw new Error("member_openid and join_request_id are required");
    return {
      action,
      target: groupTarget(body.target),
      memberOpenid,
      joinRequestId,
      approve: body.approve === true,
      rejectReason: text(body.reject_reason),
      addToMemberBlacklist: body.add_to_member_blacklist === true,
    };
  }
  if (action === "input_notify") {
    return {
      action,
      target: c2cTarget(body.target),
      replyToId: text(body.reply_to_id),
      durationSeconds: boundedInteger(body.duration_seconds, 60, 1, 60),
    };
  }
  throw new Error("unsupported qqbot action");
}

function encodePath(value: string): string {
  return encodeURIComponent(value);
}

async function qqbotApiRequest(
  creds: { appId: string; clientSecret: string },
  method: "GET" | "POST" | "DELETE",
  path: string,
  body?: JsonRecord,
): Promise<{ status: number; data: JsonRecord }> {
  const accessToken = await getQQBotAccessToken(creds.appId, creds.clientSecret);
  const response = await fetch(`https://api.sgroup.qq.com${path}`, {
    method,
    headers: {
      authorization: `QQBot ${accessToken}`,
      "content-type": "application/json",
    },
    body: body && method !== "GET" && method !== "DELETE" ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(30_000),
  });
  const raw = await response.text();
  let data: JsonRecord = {};
  if (raw.trim()) {
    try {
      data = record(JSON.parse(raw));
    } catch {
      data = { raw: raw.slice(0, 500) };
    }
  }
  if (!response.ok) throw new Error(`QQBot API HTTP ${response.status}: ${text(data.message || data.raw) || "request failed"}`);
  return { status: response.status, data };
}

async function executeActionPlan(plan: ActionPlan, creds: { appId: string; clientSecret: string }): Promise<{ status: number; data: JsonRecord }> {
  const targetId = encodePath(plan.target.id);
  if (plan.action === "recall_message") {
    const scope = plan.target.type === "group" ? "groups" : "users";
    return qqbotApiRequest(creds, "DELETE", `/v2/${scope}/${targetId}/messages/${encodePath(plan.messageId)}`);
  }
  if (plan.action === "set_group_mute") {
    const op = plan.durationSeconds > 0 ? "add" : "del";
    const muteExpireAt = plan.durationSeconds > 0 ? new Date(Date.now() + plan.durationSeconds * 1000).toISOString() : "";
    return qqbotApiRequest(creds, "POST", `/v2/groups/${targetId}/restrict_chat_setting`, {
      members: [{ op, member_openid: plan.memberOpenid, mute_expire_at: muteExpireAt }],
    });
  }
  if (plan.action === "get_group_mute_state") {
    return qqbotApiRequest(creds, "GET", `/v2/groups/${targetId}/restrict_chat_setting`);
  }
  if (plan.action === "get_group_info") {
    return qqbotApiRequest(creds, "GET", `/v2/groups/${targetId}/info`);
  }
  if (plan.action === "get_bot_state") {
    return qqbotApiRequest(creds, "GET", `/v2/groups/${targetId}/bot_state`);
  }
  if (plan.action === "list_join_requests") {
    const query = new URLSearchParams({ limit: String(plan.limit) });
    if (plan.cursor) query.set("cursor", plan.cursor);
    return qqbotApiRequest(creds, "GET", `/v2/groups/${targetId}/join_request_list?${query.toString()}`);
  }
  if (plan.action === "review_join_request") {
    return qqbotApiRequest(creds, "POST", `/v2/groups/${targetId}/approval_join_request/${encodePath(plan.memberOpenid)}`, {
      op: plan.approve ? "approve" : "decline",
      join_request_id: plan.joinRequestId,
      ...(plan.approve ? {} : {
        reject_reason: plan.rejectReason,
        add_to_member_blacklist: plan.addToMemberBlacklist,
      }),
    });
  }
  if (plan.action !== "input_notify") throw new Error("unsupported qqbot action plan");
  return qqbotApiRequest(creds, "POST", `/v2/users/${targetId}/messages`, {
    msg_type: 6,
    input_notify: { input_type: 1, input_second: plan.durationSeconds },
    ...(plan.replyToId ? { msg_id: plan.replyToId, msg_seq: 1 } : {}),
  });
}

function assertAllowedMediaSource(source: { localPath: string } | { url: string }, roots: string[]): void {
  if (!("localPath" in source)) return;
  if (!isAbsolute(source.localPath)) throw new Error("media local path must be absolute");
  const candidate = resolve(source.localPath);
  const allowed = roots.some((root) => {
    const rel = relative(resolve(root), candidate);
    return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel));
  });
  if (!allowed) throw new Error("media local path is outside configured roots");
}

function readConfig(value: JsonRecord | undefined): AdapterConfig {
  const timeout = Number(value?.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  return {
    airUrl: text(value?.airUrl) || DEFAULT_AIR_URL,
    sharedToken: text(value?.sharedToken),
    accountId: text(value?.accountId) || "default",
    selfOpenids: strings(value?.selfOpenids),
    claimDirect: value?.claimDirect !== false,
    timeoutMs: Number.isFinite(timeout) ? Math.max(100, Math.min(60_000, Math.floor(timeout))) : DEFAULT_TIMEOUT_MS,
    mediaLocalRoots: strings(value?.mediaLocalRoots),
  };
}

export function wslHostIpv4(routeTable = readFileSync("/proc/net/route", "utf8")): string {
  for (const line of routeTable.split(/\r?\n/).slice(1)) {
    const fields = line.trim().split(/\s+/);
    if (fields.length < 3 || fields[1] !== "00000000") continue;
    const hex = fields[2];
    if (!/^[0-9A-Fa-f]{8}$/.test(hex)) continue;
    return [6, 4, 2, 0].map((offset) => Number.parseInt(hex.slice(offset, offset + 2), 16)).join(".");
  }
  throw new Error("WSL default gateway not found");
}

function resolvedAirUrl(configured: string): string {
  return configured.replace("wsl-host", wslHostIpv4());
}

function stripSelfMention(raw: string, selfOpenids: string[]): string {
  let value = raw;
  for (const openid of selfOpenids) {
    value = value.replace(new RegExp(`<@${openid}>\\s*`, "ig"), "");
  }
  return value.trim();
}

function nativeMentionIds(raw: string, declared: string[]): string[] {
  const result: string[] = [];
  const seen = new Set<string>();
  for (const value of declared) {
    if (!value || seen.has(value)) continue;
    seen.add(value);
    result.push(value);
  }
  for (const match of raw.matchAll(/<@!?([A-Za-z0-9._-]+)>/g)) {
    const value = text(match[1]);
    if (!value || seen.has(value)) continue;
    seen.add(value);
    result.push(value);
  }
  return result;
}

function nativeMentionUsers(raw: string, declaredIds: string[], declaredUsers: unknown): Array<{ openid: string; name: string }> {
  const names = new Map<string, string>();
  if (Array.isArray(declaredUsers)) {
    for (const value of declaredUsers) {
      const row = record(value);
      const openid = text(row.openid || row.member_openid || row.user_openid || row.id);
      if (!openid) continue;
      names.set(openid, text(row.name || row.username || row.nickname));
    }
  }
  return nativeMentionIds(raw, declaredIds).map((openid) => ({ openid, name: names.get(openid) || "" }));
}

function sourceQuote(ctx: JsonRecord): { id: string; body: string } {
  const supplemental = record(ctx.Supplemental || ctx.supplemental);
  const quote = record(
    supplemental.quote ||
    supplemental.Quote ||
    ctx.Quote ||
    ctx.quote ||
    ctx.ReplyTo ||
    ctx.replyTo,
  );
  return {
    id: firstText(ctx.ReplyToIdFull, ctx.ReplyToId, quote.id, quote.messageId, quote.message_id),
    body: firstText(ctx.ReplyToBody, ctx.QuotedBody, ctx.QuotedMessage, quote.body, quote.text, quote.content, quote.message),
  };
}

function configuredGroup(groups: JsonRecord, groupOpenid: string): JsonRecord | null {
  if (Object.prototype.hasOwnProperty.call(groups, groupOpenid)) return record(groups[groupOpenid]);
  if (Object.prototype.hasOwnProperty.call(groups, "*")) return record(groups["*"]);
  return null;
}

export function buildInboundPayload(
  event: PluginHookReplyDispatchEvent,
  config: AdapterConfig,
  groups: JsonRecord = {},
  mediaPathConverter: MediaPathConverter = alyxReadableMediaPath,
): AlyxInteractionRuntimeInboundPayload | null {
  const ctx = event.ctx as unknown as JsonRecord;
  const provider = text(ctx.Provider || ctx.Surface).toLowerCase();
  if (provider !== "qqbot") return null;
  const accountId = text(ctx.AccountId) || "default";
  if (accountId !== config.accountId) return null;
  const senderOpenid = text(ctx.SenderId);
  const groupOpenid = text(ctx.QQGroupOpenid);
  const scene: "group" | "private" = groupOpenid || text(ctx.ChatType).toLowerCase() === "group" ? "group" : "private";
  const groupConfig = scene === "group" ? configuredGroup(groups, groupOpenid) : null;
  if (scene === "group" && !groupConfig) return null;
  if (scene === "private" && !config.claimDirect) return null;
  const raw = text(ctx.CommandBody || ctx.RawBody || ctx.Body);
  const quote = sourceQuote(ctx);
  const mentionedUserIds = nativeMentionIds(raw, strings(ctx.MentionedUserIds));
  const mentionedUsers = nativeMentionUsers(raw, strings(ctx.MentionedUserIds), ctx.QQMentionUsers);
  const selfMentioned = config.selfOpenids.some((openid) =>
    mentionedUserIds.includes(openid) || raw.toLowerCase().includes(`<@${openid}>`.toLowerCase()),
  );
  return {
    channel: "qqbot",
    account_id: accountId,
    message_id: text(ctx.MessageSidFull || ctx.MessageSid),
    scene,
    group_openid: groupOpenid,
    sender_openid: senderOpenid,
    sender_name: text(ctx.SenderName),
    text: stripSelfMention(raw, config.selfOpenids),
    mentioned: scene === "private" || ctx.ExplicitlyMentionedBot === true || ctx.WasMentioned === true || selfMentioned,
    mentioned_user_ids: mentionedUserIds,
    mentioned_users: mentionedUsers,
    reply_to_id: quote.id,
    reply_to_body: quote.body,
    media_paths: strings(ctx.MediaPaths || (ctx.MediaPath ? [ctx.MediaPath] : [])).map((value) =>
      config.airUrl.includes("wsl-host") ? mediaPathConverter(value) : value
    ),
    media_urls: strings(ctx.MediaUrls || (ctx.MediaUrl ? [ctx.MediaUrl] : [])),
    media_types: strings(ctx.MediaTypes || (ctx.MediaType ? [ctx.MediaType] : [])),
    timestamp_seconds: Math.floor(Number(ctx.Timestamp || Date.now()) / 1000),
  };
}

async function postInbound(config: AdapterConfig, payload: AlyxInteractionRuntimeInboundPayload): Promise<void> {
  const response = await fetch(resolvedAirUrl(config.airUrl), {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-alyx-token": config.sharedToken,
    },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(config.timeoutMs),
  });
  if (!response.ok) throw new Error(`AlyxInteractionRuntime inbound returned HTTP ${response.status}`);
  const result = record(await response.json());
  if (result.accepted !== true) throw new Error(`AlyxInteractionRuntime inbound rejected: ${text(result.reason) || "unknown"}`);
}

const inboundTasks = new Set<Promise<void>>();

export function queueInboundClaim(
  config: AdapterConfig,
  payload: AlyxInteractionRuntimeInboundPayload,
  onSuccess: () => void,
  onFailure: (error: unknown) => void,
  submit: (config: AdapterConfig, payload: AlyxInteractionRuntimeInboundPayload) => Promise<void> = postInbound,
): void {
  const task = submit(config, payload).then(onSuccess, onFailure);
  inboundTasks.add(task);
  void task.finally(() => inboundTasks.delete(task));
}

async function readJsonBody(req: AsyncIterable<unknown>): Promise<JsonRecord> {
  const chunks: Uint8Array[] = [];
  let size = 0;
  for await (const chunk of req) {
    const buffer = typeof chunk === "string" ? new TextEncoder().encode(chunk) : new Uint8Array(chunk as ArrayBufferLike);
    size += buffer.length;
    if (size > MAX_BODY_BYTES) throw new Error("request body too large");
    chunks.push(buffer);
  }
  const combined = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.length;
  }
  return record(JSON.parse(new TextDecoder().decode(combined) || "{}"));
}

function writeJson(res: { statusCode?: number; setHeader?: (name: string, value: string) => void; end: (value?: string) => void }, status: number, body: JsonRecord): void {
  res.statusCode = status;
  res.setHeader?.("content-type", "application/json; charset=utf-8");
  res.end(JSON.stringify(body));
}

const plugin: OpenClawPluginDefinition = definePluginEntry({
  id: PLUGIN_ID,
  name: "AlyxInteractionRuntime QQBot Adapter",
  description: "Lets canonical AlyxInteractionRuntime own QQBot ingress and sends AlyxInteractionRuntime output through QQBot.",
  configSchema,
  register(api) {
    const config = readConfig(api.pluginConfig);
    const configuredGroups = record(record(record(api.config).channels).qqbot).groups;
    if (!config.sharedToken) throw new Error("alyx-qqbot-adapter sharedToken is required");

    api.on("reply_dispatch", async (event, hookContext: PluginHookReplyDispatchContext) => {
      const payload = buildInboundPayload(event, config, record(configuredGroups));
      if (!payload) return;
      if (config.selfOpenids.includes(payload.sender_openid)) {
        hookContext.recordProcessed("skipped", { reason: "alyx_qqbot_self_message" });
        hookContext.markIdle("alyx_qqbot_self_message");
        return { handled: true, queuedFinal: false, counts: { tool: 0, block: 0, final: 0 } };
      }
      // Claim before any network wait.  A slow or unavailable AIR must fail
      // closed instead of letting the official QQBot dispatcher fall through
      // to the workspace default agent.
      hookContext.recordProcessed("completed", { reason: "alyx_qqbot_claim_queued" });
      hookContext.markIdle("alyx_qqbot_claim_queued");
      queueInboundClaim(
        config,
        payload,
        () => api.logger.info(`alyx_qqbot_inbound_claimed message=${payload.message_id} scene=${payload.scene}`),
        (error) => api.logger.error(`alyx_qqbot_inbound_failed message=${payload.message_id} error=${String(error)}`),
      );
      return {
        handled: true,
        queuedFinal: false,
        counts: { tool: 0, block: 0, final: 0 },
      };
    }, { priority: 100, timeoutMs: 20_000 });

    api.registerHttpRoute({
      path: "/plugins/alyx-qqbot/outbound",
      auth: "plugin",
      handler: async (req, res) => {
        if (text(req.headers["x-alyx-token"]) !== config.sharedToken) {
          writeJson(res, 401, { ok: false, error: "unauthorized" });
          return true;
        }
        if (req.method !== "POST") {
          writeJson(res, 405, { ok: false, error: "method_not_allowed" });
          return true;
        }
        try {
          const body = await readJsonBody(req as unknown as AsyncIterable<unknown>);
          const plan = buildOutboundPlan(body);
          if (plan.accountId !== config.accountId) throw new Error("account not allowed");
          let result: { channel?: string; messageId?: string; conversationId?: string; id?: string };
          if (plan.mode === "rich_media") {
            assertAllowedMediaSource(plan.media.source, config.mediaLocalRoots);
            const account = resolveQQBotAccount(api.config, plan.accountId);
            if (!account.appId || !account.clientSecret) throw new Error("qqbot account is not configured");
            let passiveMessageId = plan.replyToId;
            if (passiveMessageId) {
              const limit = checkMessageReplyLimit(passiveMessageId);
              if (!limit.allowed) {
                if (!limit.shouldFallbackToProactive) throw new Error(limit.message || "qqbot passive reply unavailable");
                passiveMessageId = "";
              }
            }
            const sent = await sendQQBotMedia({
              target: plan.target,
              kind: plan.media.kind,
              source: plan.media.source,
              content: plan.content || undefined,
              creds: { appId: account.appId, clientSecret: account.clientSecret },
              msgId: passiveMessageId || undefined,
            });
            if (passiveMessageId) recordMessageReply(passiveMessageId);
            result = { channel: "qqbot", messageId: sent.id || "" };
            api.logger.info(`alyx_qqbot_rich_media_sent target=${plan.target.type} message=${sent.id || ""}`);
          } else {
            const adapter = await api.runtime.channel.outbound.loadAdapter("qqbot");
            if (!adapter?.sendText) throw new Error("qqbot outbound adapter unavailable");
            result = await adapter.sendText({
              cfg: api.config,
              to: `qqbot:${plan.target.type}:${plan.target.id}`,
              text: plan.text,
              accountId: plan.accountId,
              replyToId: plan.replyToId || undefined,
              mediaLocalRoots: config.mediaLocalRoots,
            });
          }
          writeJson(res, 200, {
            ok: true,
            channel: result.channel || "qqbot",
            message_id: result.messageId || "",
            conversation_id: result.conversationId || "",
          });
        } catch (error) {
          api.logger.error(`alyx_qqbot_outbound_failed error=${String(error)}`);
          writeJson(res, 502, { ok: false, error: String(error) });
        }
        return true;
      },
    });

    api.registerHttpRoute({
      path: "/plugins/alyx-qqbot/action",
      auth: "plugin",
      handler: async (req, res) => {
        if (text(req.headers["x-alyx-token"]) !== config.sharedToken) {
          writeJson(res, 401, { ok: false, error: "unauthorized" });
          return true;
        }
        if (req.method !== "POST") {
          writeJson(res, 405, { ok: false, error: "method_not_allowed" });
          return true;
        }
        try {
          const body = await readJsonBody(req as unknown as AsyncIterable<unknown>);
          const accountId = text(body.account_id) || "default";
          if (accountId !== config.accountId) throw new Error("account not allowed");
          const account = resolveQQBotAccount(api.config, accountId);
          if (!account.appId || !account.clientSecret) throw new Error("qqbot account is not configured");
          const plan = buildActionPlan(body);
          const result = await executeActionPlan(plan, { appId: account.appId, clientSecret: account.clientSecret });
          api.logger.info(`alyx_qqbot_action_completed action=${plan.action} target=${plan.target.type}`);
          writeJson(res, 200, { ok: true, status_code: result.status, data: result.data });
        } catch (error) {
          api.logger.error(`alyx_qqbot_action_failed error=${String(error)}`);
          writeJson(res, 502, { ok: false, error: String(error) });
        }
        return true;
      },
    });
  },
});

export default plugin;
