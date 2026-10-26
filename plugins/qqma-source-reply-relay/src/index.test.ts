import { describe, expect, it } from "vitest";

import { extractFinalReplyRelayPayload, takeFinalReplyForCompletedRun } from "./index.js";

const context = {
  agentId: "qqmanageragent",
  sessionKey: "agent:qqmanageragent:qqbot:group:1051881741",
  runId: "run-1",
};
const finalEvent = { runId: "run-1", lastAssistantMessage: '{"reply":"收到，正在处理喵。"}' };

describe("QQMA final reply relay", () => {
  it("captures a valid QQMA terminal reply without sending it", () => {
    expect(extractFinalReplyRelayPayload(finalEvent, context, "qqmanageragent", 1234)).toEqual({
      session_key: "agent:qqmanageragent:qqbot:group:1051881741",
      text: '{"reply":"收到，正在处理喵。"}',
      timestamp_ms: 1234,
      run_id: "run-1",
      tool_call_id: "",
      idempotency_key: "final:run-1",
    });
  });

  it("posts exactly the last captured candidate only after a successful matching end", () => {
    const pending = new Map();
    const first = extractFinalReplyRelayPayload(finalEvent, context, "qqmanageragent", 1234)!;
    const latest = extractFinalReplyRelayPayload({ ...finalEvent, lastAssistantMessage: "最终文本喵。" }, context, "qqmanageragent", 1235)!;
    pending.set(first.run_id, first);
    pending.set(latest.run_id, latest);
    expect(takeFinalReplyForCompletedRun(pending, { success: true, runId: "run-1" }, context)).toEqual(latest);
    expect(takeFinalReplyForCompletedRun(pending, { success: true, runId: "run-1" }, context)).toBeNull();
  });

  it("drops failed terminal runs and invalid capture candidates", () => {
    const pending = new Map<string, any>();
    pending.set("run-1", extractFinalReplyRelayPayload(finalEvent, context, "qqmanageragent", 1234));
    expect(takeFinalReplyForCompletedRun(pending, { success: false, runId: "run-1" }, context)).toBeNull();
    expect(pending.size).toBe(0);
    for (const event of [
      { ...finalEvent, lastAssistantMessage: "" },
      { ...finalEvent, lastAssistantMessage: "NO_REPLY" },
      { ...finalEvent, lastAssistantMessage: "x".repeat(5001) },
    ]) expect(extractFinalReplyRelayPayload(event, context, "qqmanageragent", 1234)).toBeNull();
    expect(extractFinalReplyRelayPayload({ ...finalEvent, runId: "" }, { ...context, runId: "" }, "qqmanageragent", 1234)).toBeNull();
    expect(extractFinalReplyRelayPayload(finalEvent, { ...context, agentId: "main" }, "qqmanageragent", 1234)).toBeNull();
    expect(extractFinalReplyRelayPayload(finalEvent, { ...context, sessionKey: "agent:main:qqbot:group:1051881741" }, "qqmanageragent", 1234)).toBeNull();
  });
});
