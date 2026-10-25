import { createHash } from "node:crypto";

import { describe, expect, it, vi } from "vitest";

import { QQA_GROUP_SEND_URL, runGroupSend } from "./index.js";

const KEY = "correction-111840729-20261025";
const HASH = "a".repeat(64);

function sha256(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("runGroupSend", () => {
  it("sends exact text once to the fixed authenticated QQA lane", async () => {
    const exactText = "@1990236739 找到了。\n\n第二段保持不变。";
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      result: {
        success: true,
        outcome: "sent",
        group_id: "111840729",
        idempotency_key: KEY,
        text_sha256: sha256(exactText),
        delivery_status: "success",
        deduplicated: false,
        retry_safe: false,
        reason: "",
        transport: "snowluma",
        message_id: "msg-42",
      },
    }));

    const result = await runGroupSend(
      { group_id: "111840729", text: exactText, idempotency_key: KEY, reason: "user authorized correction" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    );

    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl.mock.calls[0]?.[0]).toBe(QQA_GROUP_SEND_URL);
    const init = fetchImpl.mock.calls[0]?.[1] as RequestInit;
    expect((init.headers as Record<string, string>)["x-qqma-group-send-token"]).toBe("secret-token");
    expect(JSON.parse(String(init.body))).toEqual({
      lane: "qqma_group_send_v1",
      group_id: "111840729",
      text: exactText,
      idempotency_key: KEY,
      authorization_reason: "user authorized correction",
    });
    expect(result.outcome).toBe("sent");
    expect(result.message_id).toBe("msg-42");
  });

  it("accepts only a confirmed canonical deduplication", async () => {
    const exactText = "same message";
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      result: {
        success: true,
        outcome: "deduplicated",
        group_id: "111840729",
        idempotency_key: KEY,
        text_sha256: sha256(exactText),
        delivery_status: "success",
        deduplicated: true,
        retry_safe: false,
        reason: "duplicate_suppressed",
        transport: "snowluma",
        message_id: "msg-42",
      },
    }));
    const result = await runGroupSend(
      { group_id: "111840729", text: exactText, idempotency_key: KEY, reason: "authorized retry" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    );
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(result.outcome).toBe("deduplicated");
    expect(result.deduplicated).toBe(true);
  });

  it("rejects a confirmed response whose group is masked instead of exactly bound", async () => {
    const exactText = "group binding";
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      result: {
        success: true,
        outcome: "sent",
        group_id: "840729",
        idempotency_key: KEY,
        text_sha256: sha256(exactText),
        delivery_status: "success",
        deduplicated: false,
        retry_safe: false,
        reason: "",
        transport: "snowluma",
        message_id: "msg-42",
      },
    }));
    await expect(runGroupSend(
      { group_id: "111840729", text: exactText, idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_response_binding_mismatch");
  });

  it.each([
    ["group_id", " 111840729 ", "qqa_group_send_response_binding_mismatch"],
    ["idempotency_key", ` ${KEY} `, "qqa_group_send_response_binding_mismatch"],
    ["text_sha256", ` ${sha256("strict response")} `, "qqa_group_send_response_hash_missing"],
    ["transport", 123, "qqa_group_send_response_schema_invalid"],
    ["message_id", 123, "qqa_group_send_response_schema_invalid"],
  ])("rejects malformed or padded response field %s", async (field, value, expectedError) => {
    const exactText = "strict response";
    const result: Record<string, unknown> = {
      success: true,
      outcome: "sent",
      group_id: "111840729",
      idempotency_key: KEY,
      text_sha256: sha256(exactText),
      delivery_status: "success",
      deduplicated: false,
      retry_safe: false,
      reason: "",
      transport: "snowluma",
      message_id: "msg-42",
    };
    result[field] = value;
    const fetchImpl = vi.fn(async () => jsonResponse({ accepted: true, result }));
    await expect(runGroupSend(
      { group_id: "111840729", text: exactText, idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "***" },
    )).rejects.toThrow(expectedError);
  });

  it("rejects a confirmed response whose text hash is not bound to the request", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      result: {
        success: true,
        outcome: "sent",
        group_id: "111840729",
        idempotency_key: KEY,
        text_sha256: HASH,
        delivery_status: "success",
        deduplicated: false,
        retry_safe: false,
        reason: "",
        transport: "snowluma",
        message_id: "msg-42",
      },
    }));
    await expect(runGroupSend(
      { group_id: "111840729", text: "different hash", idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_response_hash_mismatch");
  });

  it.each([
    ["group_id", " 111840729 ", "qqa_group_send_invalid_group_id"],
    ["idempotency_key", ` ${KEY} `, "qqa_group_send_invalid_idempotency_key"],
    ["reason", " authorized ", "qqa_group_send_reason_required"],
  ])("rejects padded request field %s before network access", async (field, value, expectedError) => {
    const fetchImpl = vi.fn();
    const params = {
      group_id: "111840729",
      text: "message",
      idempotency_key: KEY,
      reason: "authorized",
    };
    (params as Record<string, string>)[String(field)] = String(value);
    await expect(runGroupSend(
      params,
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow(expectedError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("fails closed before network access for an unlisted group", async () => {
    const fetchImpl = vi.fn();
    await expect(runGroupSend(
      { group_id: "222222222", text: "blocked", idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_group_not_allowed");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("does not retry when transport outcome is unknown", async () => {
    const fetchImpl = vi.fn(async () => { throw new Error("socket timeout"); });
    await expect(runGroupSend(
      { group_id: "111840729", text: "one attempt", idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_delivery_outcome_unknown");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it.each(["unknown", "failed", "blocked"])("rejects a non-confirmed %s delivery result", async (status) => {
    const fetchImpl = vi.fn(async () => jsonResponse({
      accepted: true,
      result: {
        success: status === "unknown",
        outcome: status === "unknown" ? "delivery_unknown" : status,
        group_id: "111840729",
        idempotency_key: KEY,
        text_sha256: HASH,
        delivery_status: status,
        deduplicated: false,
        retry_safe: false,
        reason: status,
        transport: "snowluma",
        message_id: "",
      },
    }));
    await expect(runGroupSend(
      { group_id: "111840729", text: "not confirmed", idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_not_confirmed");
  });

  it("rejects media directives before network access", async () => {
    const fetchImpl = vi.fn();
    await expect(runGroupSend(
      { group_id: "111840729", text: "MEDIA:/tmp/image.png", idempotency_key: KEY, reason: "test" },
      { allowedGroupIds: ["111840729"] },
      { fetchImpl, token: "secret-token" },
    )).rejects.toThrow("qqa_group_send_media_directives_not_allowed");
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("requires an internal token before network access", async () => {
    vi.stubEnv("QQMA_GROUP_SEND_TOKEN", "");
    const fetchImpl = vi.fn();
    try {
      await expect(runGroupSend(
        { group_id: "111840729", text: "token required", idempotency_key: KEY, reason: "test" },
        { allowedGroupIds: ["111840729"] },
        { fetchImpl, token: "" },
      )).rejects.toThrow("qqa_group_send_token_not_configured");
      expect(fetchImpl).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllEnvs();
    }
  });
});
