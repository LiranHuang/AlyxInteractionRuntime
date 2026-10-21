import { describe, expect, it } from "vitest";
import { buildActionPlan, buildInboundPayload, buildOutboundPlan, queueInboundClaim, wslHostIpv4 } from "./index.js";

const config = {
  qqaUrl: "http://wsl-host:18912/api/v1/webhooks/qqbot",
  sharedToken: "test",
  accountId: "default",
  selfOpenids: ["BOT"],
  claimDirect: true,
  timeoutMs: 1000,
  mediaLocalRoots: [],
};

describe("qqagent qqbot adapter", () => {
  it("resolves the WSL default gateway", () => {
    expect(wslHostIpv4("Iface Destination Gateway Flags\neth0 00000000 018011AC 0003")).toBe("172.17.128.1");
  });

  it("queues a slow QQA submission without waiting before the hook can claim", async () => {
    let finish: (() => void) | undefined;
    let completed = false;
    queueInboundClaim(
      config,
      { channel: "qqbot", account_id: "default", message_id: "slow", scene: "group", group_openid: "GROUP", sender_openid: "USER", sender_name: "Leon", text: "ping", mentioned: true, mentioned_user_ids: [], mentioned_users: [], reply_to_id: "", reply_to_body: "", media_paths: [], media_urls: [], media_types: [], timestamp_seconds: 1 },
      () => { completed = true; },
      () => { throw new Error("unexpected failure"); },
      async () => new Promise<void>((resolve) => { finish = resolve; }),
    );
    expect(completed).toBe(false);
    finish?.();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(completed).toBe(true);
  });

  it("builds a rich group payload and removes only the bot mention", () => {
    const payload = buildInboundPayload({
      ctx: {
        Provider: "qqbot",
        AccountId: "default",
        MessageSid: "m1",
        ChatType: "group",
        QQGroupOpenid: "GROUP",
        SenderId: "USER",
        SenderName: "Leon",
        RawBody: "<@BOT> ping <@OTHER>",
        QQMentionUsers: [
          { member_openid: "BOT", username: "Alyx" },
          { member_openid: "OTHER", username: "Xx." },
        ],
        ExplicitlyMentionedBot: false,
        MediaUrls: ["https://example.test/a.png"],
        MediaTypes: ["image/png"],
        Timestamp: 10000,
        CommandAuthorized: true,
      },
    } as never, config, { GROUP: {} });
    expect(payload).toMatchObject({
      message_id: "m1",
      scene: "group",
      group_openid: "GROUP",
      sender_openid: "USER",
      text: "ping <@OTHER>",
      mentioned: true,
      mentioned_user_ids: ["BOT", "OTHER"],
      mentioned_users: [
        { openid: "BOT", name: "Alyx" },
        { openid: "OTHER", name: "Xx." },
      ],
      media_urls: ["https://example.test/a.png"],
      timestamp_seconds: 10,
    });
  });

  it("maps OpenClaw supplemental quote context into the QQA payload", () => {
    const payload = buildInboundPayload({
      ctx: {
        Provider: "qqbot",
        AccountId: "default",
        MessageSid: "m-quote",
        ChatType: "group",
        QQGroupOpenid: "GROUP",
        SenderId: "USER",
        SenderName: "Leon",
        RawBody: "<@BOT> 这句呢",
        ExplicitlyMentionedBot: true,
        Supplemental: {
          quote: {
            id: "ref-msg-idx-1",
            body: "被引用的原始正文",
            sender: "Other",
            isQuote: true,
          },
        },
      },
    } as never, config, { GROUP: {} });

    expect(payload).toMatchObject({
      reply_to_id: "ref-msg-idx-1",
      reply_to_body: "被引用的原始正文",
    });
  });

  it("keeps old flat reply fields as a fallback", () => {
    const payload = buildInboundPayload({
      ctx: {
        Provider: "qqbot",
        AccountId: "default",
        MessageSid: "m-flat-quote",
        ChatType: "group",
        QQGroupOpenid: "GROUP",
        SenderId: "USER",
        RawBody: "<@BOT> 旧字段",
        ExplicitlyMentionedBot: true,
        ReplyToId: "flat-id",
        ReplyToBody: "flat body",
      },
    } as never, config, { GROUP: {} });

    expect(payload).toMatchObject({
      reply_to_id: "flat-id",
      reply_to_body: "flat body",
    });
  });

  it("converts WSL-downloaded inbound media to a Windows-readable path for hosted QQA", () => {
    const converted: string[] = [];
    const payload = buildInboundPayload({
      ctx: {
        Provider: "qqbot",
        AccountId: "default",
        MessageSid: "media-cross-runtime",
        ChatType: "group",
        QQGroupOpenid: "GROUP",
        SenderId: "USER",
        RawBody: "看图",
        MediaPaths: ["/home/leon/.openclaw/media/qqbot/downloads/a.png"],
        MediaTypes: ["image/png"],
      },
    } as never, config, { GROUP: {} }, (value) => {
      converted.push(value);
      return "\\\\wsl.localhost\\ReflexSAM-Ubuntu-24.04\\home\\leon\\.openclaw\\media\\qqbot\\downloads\\a.png";
    });

    expect(converted).toEqual(["/home/leon/.openclaw/media/qqbot/downloads/a.png"]);
    expect(payload?.media_paths).toEqual([
      "\\\\wsl.localhost\\ReflexSAM-Ubuntu-24.04\\home\\leon\\.openclaw\\media\\qqbot\\downloads\\a.png",
    ]);
  });

  it("does not claim unconfigured groups", () => {
    const payload = buildInboundPayload(
      { ctx: { Provider: "qqbot", AccountId: "default", ChatType: "group", QQGroupOpenid: "OTHER" } } as never,
      config,
      { GROUP: {} },
    );
    expect(payload).toBeNull();
  });

  it("claims every group covered by the official wildcard config", () => {
    const payload = buildInboundPayload(
      { ctx: { Provider: "qqbot", AccountId: "default", ChatType: "group", QQGroupOpenid: "OTHER", SenderId: "USER" } } as never,
      config,
      { "*": { requireMention: true } },
    );
    expect(payload).toMatchObject({ scene: "group", group_openid: "OTHER" });
  });

  it("plans one image plus content as one native rich-media send", () => {
    expect(buildOutboundPlan({
      target: "qqbot:group:GROUP",
      account_id: "default",
      reply_to_id: "MESSAGE",
      content: "正文\n\n(好感度: 不可见 | 特别)",
      media: { kind: "image", source: "/tmp/x.png" },
    })).toEqual({
      mode: "rich_media",
      target: { type: "group", id: "GROUP" },
      accountId: "default",
      replyToId: "MESSAGE",
      content: "正文\n\n(好感度: 不可见 | 特别)",
      media: { kind: "image", source: { localPath: "/tmp/x.png" } },
    });
  });

  it("plans official QQBot recall and group mute actions without touching Snowluma", () => {
    expect(buildActionPlan({
      action: "recall_message",
      target: "qqbot:group:GROUP",
      message_id: "MESSAGE",
    })).toEqual({
      action: "recall_message",
      target: { type: "group", id: "GROUP" },
      messageId: "MESSAGE",
    });
    expect(buildActionPlan({
      action: "set_group_mute",
      target: "qqbot:group:GROUP",
      member_openid: "MEMBER",
      duration_seconds: 90,
    })).toEqual({
      action: "set_group_mute",
      target: { type: "group", id: "GROUP" },
      memberOpenid: "MEMBER",
      durationSeconds: 90,
    });
  });

  it("plans join review, status reads and private input notify", () => {
    expect(buildActionPlan({
      action: "review_join_request",
      target: "qqbot:group:GROUP",
      member_openid: "MEMBER",
      join_request_id: "REQUEST",
      approve: false,
      reject_reason: "不符合要求",
      add_to_member_blacklist: true,
    })).toMatchObject({
      action: "review_join_request",
      target: { type: "group", id: "GROUP" },
      memberOpenid: "MEMBER",
      joinRequestId: "REQUEST",
      approve: false,
      addToMemberBlacklist: true,
    });
    expect(buildActionPlan({ action: "get_group_info", target: "qqbot:group:GROUP" })).toEqual({
      action: "get_group_info",
      target: { type: "group", id: "GROUP" },
    });
    expect(buildActionPlan({ action: "input_notify", target: "qqbot:c2c:USER", duration_seconds: 120 })).toEqual({
      action: "input_notify",
      target: { type: "c2c", id: "USER" },
      replyToId: "",
      durationSeconds: 60,
    });
  });

  it("rejects unsupported official actions instead of silently falling back", () => {
    expect(() => buildActionPlan({ action: "kick", target: "qqbot:group:GROUP" })).toThrow("unsupported qqbot action");
  });
});
