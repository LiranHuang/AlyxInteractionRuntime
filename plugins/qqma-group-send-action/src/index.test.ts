import { describe, expect, it, vi } from "vitest";

import { DEFAULT_QQA_URL, runGroupSend } from "./index.js";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("runGroupSend", () => {
  it("sends the exact message through the canonical QQA endpoint", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      adapter_response: {
        success: true,
        delivery_status: "success",
        transport: "snowluma",
        body: { data: { message_id: "msg-42" } },
      },
    }));
    const exactText = "@1990236739 找到了。\n\n第二段保持不变。";

    const result = await runGroupSend(
      { group_id: "111840729", text: exactText, reason: "user authorized correction" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl },
    );

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl.mock.calls[0]?.[0]).toBe(DEFAULT_QQA_URL);
    const init = fetchImpl.mock.calls[0]?.[1] as RequestInit;
    expect(JSON.parse(String(init.body))).toEqual({
      channel: "qq_group_default",
      target: { id: "111840729" },
      content: { text: exactText },
    });
    expect(result).toEqual({
      accepted: true,
      success: true,
      group_id: "111840729",
      delivery_status: "success",
      skipped: false,
      reason: "",
      transport: "snowluma",
      message_id: "msg-42",
    });
  });

  it("reports canonical duplicate suppression without replaying", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      adapter_response: { success: true, skipped: true, reason: "duplicate_suppressed" },
    }));

    const result = await runGroupSend(
      { group_id: "111840729", text: "same message", reason: "authorized retry" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl },
    );

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(result.delivery_status).toBe("duplicate_suppressed");
    expect(result.skipped).toBe(true);
  });

  it("fails closed before network access for an unlisted group", async () => {
    const fetchImpl = vi.fn();
    await expect(runGroupSend(
      { group_id: "222222222", text: "blocked", reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl },
    )).rejects.toThrow("qqa_group_send_group_not_allowed");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("does not retry when transport outcome is unknown", async () => {
    const fetchImpl = vi.fn(async () => { throw new Error("socket timeout"); });
    await expect(runGroupSend(
      { group_id: "111840729", text: "one attempt", reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl },
    )).rejects.toThrow("qqa_group_send_delivery_outcome_unknown");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("rejects non-accepted QQA responses", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({ detail: "transport_failed" }, 502));
    await expect(runGroupSend(
      { group_id: "111840729", text: "not accepted", reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl },
    )).rejects.toThrow("qqa_group_send_rejected:transport_failed");
  });
});
