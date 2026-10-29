import { describe, expect, it, vi } from "vitest";

import plugin, { extractFinalReplyRelayPayload, readConfig, takeFinalReplyForCompletedRun } from "./index.js";

const context = {
  agentId: "qqmanageragent",
  sessionKey: "agent:qqmanageragent:qqbot:group:1051881741",
  runId: "run-1",
};
const finalEvent = { runId: "run-1", lastAssistantMessage: '{"reply":"收到，正在处理喵。"}' };

describe("QQMA final reply relay", () => {
  it("keeps the legacy single-agent route and fails closed for an empty route map", () => {
    expect(readConfig({}).agentRoutes.qqmanageragent).toBe("http://127.0.0.1:18910/internal/qqma-source-reply-event");
    expect(Object.keys(readConfig({ agentRoutes: {} }).agentRoutes)).toEqual([]);
    expect(Object.keys(readConfig({ agentRoutes: { "../bad": "http://invalid" } }).agentRoutes)).toEqual([]);
  });

  it("routes each agent's final output only to its configured AIR", async () => {
    const hooks: Record<string, (event: any, context: any) => Promise<void>> = {};
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({ ok: true }) }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      (plugin as any).register({
        pluginConfig: { agentRoutes: { qqmanageragent: "http://air-a/reply", leonyellow: "http://air-b/reply" } },
        on: (name: string, callback: (event: any, context: any) => Promise<void>) => { hooks[name] = callback; },
        logger: { info: vi.fn(), error: vi.fn() },
      });
      const second = { agentId: "leonyellow", sessionKey: "agent:leonyellow:qqbot:group:1051881741", runId: "run-2" };
      await hooks.before_agent_finalize(finalEvent, context);
      await hooks.before_agent_finalize({ runId: "run-2", lastAssistantMessage: "second" }, second);
      await hooks.agent_end({ success: true, runId: "run-2" }, second);
      await hooks.agent_end({ success: true, runId: "run-1" }, context);
      expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(["http://air-b/reply", "http://air-a/reply"]);
      await hooks.before_agent_finalize({ runId: "run-3", lastAssistantMessage: "ignored" }, { agentId: "other", sessionKey: "agent:other:main", runId: "run-3" });
      await hooks.agent_end({ success: true, runId: "run-3" }, {});
      expect(fetchMock).toHaveBeenCalledTimes(2);
      const collisionA = { ...context, runId: "collision" };
      const collisionB = { ...second, runId: "collision" };
      await hooks.before_agent_finalize({ runId: "collision", lastAssistantMessage: "first" }, collisionA);
      await hooks.before_agent_finalize({ runId: "collision", lastAssistantMessage: "second" }, collisionB);
      await hooks.agent_end({ success: true, runId: "collision" }, collisionA);
      await hooks.agent_end({ success: true, runId: "collision" }, collisionB);
      expect(fetchMock).toHaveBeenCalledTimes(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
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
