import { describe, expect, it, vi } from "vitest";
import { ACTION_PARAMETERS, OWNER_UID, PLUGIN_ID, TOOL_NAME, runAction } from "./index.js";

describe("leon meme runtime plugin", () => {
  it("exports the canonical identities", () => {
    expect(PLUGIN_ID).toBe("leon-cn-meme-runtime");
    expect(TOOL_NAME).toBe("leon_meme_action");
  });

  it("exposes owner-message evidence and pending-discovery fields exactly once", () => {
    const schema = JSON.stringify(ACTION_PARAMETERS);
    expect(schema.match(/source_message_ids/g)).toHaveLength(1);
    expect(schema.match(/record_pending_evidence/g)).toHaveLength(1);
    expect(schema.match(/discoveries/g)).toHaveLength(1);
  });

  it("rejects non-owner actions without network access", async () => {
    await expect(runAction({action: "list", actor_user_id: "1"}, {actionToken: "1234567890123456"})).rejects.toThrow("owner_required");
  });

  it("sends one authenticated action", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ok: true, candidates: []}), {status: 200, headers: {"content-type": "application/json"}}));
    vi.stubGlobal("fetch", fetchMock);
    const result = await runAction({action: "list", actor_user_id: OWNER_UID}, {actionToken: "1234567890123456"});
    expect(result.ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });
});
