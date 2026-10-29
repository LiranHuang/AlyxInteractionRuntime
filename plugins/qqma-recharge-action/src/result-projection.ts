import type { JsonObject } from "./types.js";

function jsonObject(value: unknown): JsonObject | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : null;
}

export function bridgeTextPayload(result: JsonObject): JsonObject {
  const bridge = jsonObject(result._openclaw_tool_result_bridge);
  const textPayload = jsonObject(bridge?.text_payload);
  if (textPayload) {
    // Screenshot guidance is not the action outcome. Preserve model-owned
    // evidence and rejection facts without leaking raw capture/OCR internals.
    const payload = { ...textPayload };
    for (const field of [
      "ok", "status", "action", "terminal", "recorded", "source_category",
      "reason", "message", "required_action", "disposition", "unresolved_backend_usd_ledger", "family_traversal_complete", "executed", "skipped_click", "recovery_hint",
    ]) {
      if (Object.prototype.hasOwnProperty.call(result, field)) payload[field] = result[field];
    }
    return payload;
  }
  return result;
}

export function bridgeImages(result: JsonObject): JsonObject[] {
  const bridge = jsonObject(result._openclaw_tool_result_bridge);
  const images = Array.isArray(bridge?.images) ? bridge.images : [];
  const out: JsonObject[] = [];
  for (const image of images) {
    const item = jsonObject(image);
    const path = String(item?.path ?? "").trim();
    if (item && path) out.push(item);
  }
  return out;
}

