import { describe, expect, it } from "vitest";

import { extractSourceReplyRelayPayload } from "./index.js";

const event = {
  toolName: "message",
  params: { action: "send", message: "收到，先处理喵。" },
  runId: "run-1",
  toolCallId: "call-1",
  result: {
    details: {
      sourceReplySink: "internal-ui",
      deliveryStatus: "sent",
      idempotencyKey: "reply-1",
      sourceReply: { text: "收到，先处理喵。" },
    },
  },
};

const context = {
  agentId: "qqmanageragent",
  sessionKey: "agent:qqmanageragent:conv:test",
  toolName: "message",
  runId: "run-1",
  toolCallId: "call-1",
};

describe("extractSourceReplyRelayPayload", () => {
  it("accepts a completed QQMA internal source reply", () => {
    expect(extractSourceReplyRelayPayload(event, context, "qqmanageragent", 1234)).toEqual({
      session_key: "agent:qqmanageragent:conv:test",
      text: "收到，先处理喵。",
      timestamp_ms: 1234,
      run_id: "run-1",
      tool_call_id: "call-1",
      idempotency_key: "reply-1",
    });
  });

  it("accepts snake_case runtime event fields", () => {
    const snakeCaseEvent = {
      tool_name: "message",
      run_id: "run-snake",
      tool_call_id: "call-snake",
      session_key: "agent:qqmanageragent:conv:test",
      details: {
        source_reply_sink: "internal-ui",
        delivery_status: "queued",
        idempotency_key: "reply-snake",
        source_reply: { message: "短回复 snake_case 喵。" },
      },
    };
    expect(extractSourceReplyRelayPayload(snakeCaseEvent, { agent_id: "qqmanageragent" }, "qqmanageragent", 1234)).toEqual({
      session_key: "agent:qqmanageragent:conv:test",
      text: "短回复 snake_case 喵。",
      timestamp_ms: 1234,
      run_id: "run-snake",
      tool_call_id: "call-snake",
      idempotency_key: "reply-snake",
    });
  });

  it.each(["queued", "accepted", "ok", "success", ""])("accepts non-failed delivery status %s", (deliveryStatus) => {
    const candidate = {
      ...event,
      result: {
        details: {
          ...event.result.details,
          deliveryStatus,
        },
      },
    };
    expect(extractSourceReplyRelayPayload(candidate, context, "qqmanageragent", 1234)?.text).toBe("收到，先处理喵。");
  });

  it.each([
    [{ ...event, toolName: "bash" }, context],
    [event, { ...context, agentId: "main" }],
    [{ ...event, error: "failed" }, context],
    [{ ...event, result: { details: { sourceReplySink: "telegram", sourceReply: { text: "no" } } } }, context],
    [{ ...event, result: { details: { sourceReplySink: "internal-ui", deliveryStatus: "failed", sourceReply: { text: "no" } } } }, context],
    [{ ...event, result: { details: { sourceReplySink: "internal-ui", sourceReply: {} } } }, context],
  ])("rejects non-source-reply cases", (candidateEvent, candidateContext) => {
    expect(extractSourceReplyRelayPayload(candidateEvent, candidateContext, "qqmanageragent", 1234)).toBeNull();
  });
});
