declare module "@openclaw/qqbot/dist/api.js" {
  export function checkMessageReplyLimit(messageId: string): {
    allowed: boolean;
    shouldFallbackToProactive: boolean;
    message?: string;
  };

  export function recordMessageReply(messageId: string): void;

  export function resolveQQBotAccount(config: unknown, accountId?: string): {
    appId: string;
    clientSecret: string;
  };

}

declare module "@openclaw/qqbot/dist/sender-CjDuU-uz.js" {
  export function h(options: {
    target: { type: "group" | "c2c"; id: string };
    kind: "image";
    source: { localPath: string } | { url: string };
    content?: string;
    creds: { appId: string; clientSecret: string };
    msgId?: string;
  }): Promise<{ id?: string }>;
}
