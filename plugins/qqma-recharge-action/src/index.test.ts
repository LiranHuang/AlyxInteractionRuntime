import { describe, expect, it, vi } from "vitest";
import { getToolPluginMetadata } from "openclaw/plugin-sdk/tool-plugin";
import { mkdtemp, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { Check } from "typebox/value";

import plugin, { ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS, ARSENAL_CATALOG_TOOL_NAME, ARSENAL_PAGE_TYPE_VALUES, PLUGIN_ID, RECORDING_PRODUCT_PARAMETERS, TARGET_TYPE_VALUES, TOOL_NAME, configSchema } from "./index.js";
import { DEFAULT_LOGOUT_TIMEOUT_MS, resolveRechargeConfig, timeoutMsForRechargeAction } from "./config.js";
import { runArsenalCatalogTool, runRechargeTool, runRecordingProductTool, sanitizeErrorMessage } from "./recharge-client.js";

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

describe("qqma recharge plugin metadata", () => {
  it("exports a loadable tool plugin with the stable plugin id", () => {
    const metadata = getToolPluginMetadata(plugin);
    expect(metadata?.id).toBe(PLUGIN_ID);
    expect(metadata?.id).toBe("qqma-recharge-action");
  });

  it("exposes exactly the recharge and arsenal top-level tools", () => {
    const metadata = getToolPluginMetadata(plugin);
    expect(metadata?.tools.map((tool) => tool.name)).toEqual([TOOL_NAME, ARSENAL_CATALOG_TOOL_NAME]);
    expect(metadata?.tools[0]?.optional).toBe(true);
    expect(metadata?.tools[1]?.optional).toBe(true);
    expect(metadata?.tools.map((tool) => tool.name)).not.toContain("recording_product");
    expect(TOOL_NAME).toBe("qqma_recharge_action");
    const schemaText = JSON.stringify(ACTION_PARAMETERS);
    for (const legacy of ["task_id", "source_order_id", "order_id", "schema_version", "relative_point", "grid_json", "visual_grid_json", "target_type", "metadata_json"]) {
      expect(schemaText).not.toContain(legacy);
    }
    expect(schemaText).toContain("same-frame grid_cell");
    expect(schemaText).toContain("-1800");
    expect(schemaText).toContain("480");
    expect(TARGET_TYPE_VALUES).toContain("buy_button");
  });

  it("accepts only canonical movement/abort shapes and rejects legacy public fields", () => {
    expect(Check(ACTION_PARAMETERS, { action: "waiting", page_type: "shop_page", reason: "observe category" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "coordinate_click", page_type: "shop_page", grid_cell: "R02C03", reason: "shop category" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta: -1800, reason: "scan shop" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "payment_page", wheel_delta: -480, precise_scroll: true, reason: "authorize reveal" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "abort_with_report", report: { code: "blocked" }, terminal_status: "aborted", reason: "OCR gate failed" })).toBe(true);
    for (const legacy of ["target_type", "grid_json", "relative_point", "task_id", "source_order_id", "order_id", "schema_version", "product_name", "metadata_json", "waiting"]) {
      expect(Check(ACTION_PARAMETERS, { action: "coordinate_click", page_type: "shop_page", grid_cell: "R01C01", reason: "category", [legacy]: "legacy" })).toBe(false);
    }
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "payment_page", wheel_delta: -481, reason: "reveal" })).toBe(false);
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta: -480, reason: "scan" })).toBe(false);
  });

  it("defines the fact-only recording payload for the arsenal recording_product action", () => {
    expect((RECORDING_PRODUCT_PARAMETERS as unknown as { additionalProperties: boolean }).additionalProperties).toBe(false);
    expect(Object.keys(RECORDING_PRODUCT_PARAMETERS.properties)).toEqual([
      "run_id",
      "product_title",
      "labels",
      "contents",
      "price_text",
      "is_family_product",
      "family_display_mode",
      "family_members",
      "remaining_delist_time",
      "source_category",
    ]);
    const recordingPriceText = RECORDING_PRODUCT_PARAMETERS.properties.price_text as unknown as { description?: string };
    const recordingProductTitle = RECORDING_PRODUCT_PARAMETERS.properties.product_title as unknown as { description?: string };
    expect(recordingProductTitle.description).toContain("ending in 系列");
    expect(recordingProductTitle.description).not.toContain("awaiting entry-card");
    expect(recordingPriceText.description).toContain("Optional/empty for all_visible");
    expect(recordingPriceText.description).toContain("child prices belong only in family_members");
    const familyMode = RECORDING_PRODUCT_PARAMETERS.properties.family_display_mode as unknown as { anyOf?: Array<{ const?: string }>; description?: string };
    expect(familyMode.description).toContain("all_visible");
    expect(familyMode.description).toContain("paged_next");
    expect(familyMode.anyOf?.map((item) => item.const)).toEqual(["all_visible", "paged_next"]);
    expect(recordingPriceText.description).toContain("explicit 下一个/上一个 label control");
    const familyMembers = RECORDING_PRODUCT_PARAMETERS.properties.family_members as unknown as {
      items?: { type?: string; properties?: Record<string, unknown>; required?: string[]; additionalProperties?: boolean };
      description?: string;
    };
    expect(familyMembers.items?.type).toBe("object");
    expect(Object.keys(familyMembers.items?.properties ?? {})).toEqual([
      "title",
      "price_text",
      "contents",
      "labels",
      "remaining_delist_time",
      "screenshot_path",
    ]);
    expect(familyMembers.items?.additionalProperties).toBe(false);
    expect(familyMembers.items?.properties?.screenshot_path).toMatchObject({ type: "string" });
    expect(familyMembers.items?.required ?? []).not.toContain("screenshot_path");
    expect(familyMembers.description).toContain("all_visible requires every visible member title/price here");
    expect(familyMembers.items?.minItems).toBeUndefined();
    const recordingSchema = RECORDING_PRODUCT_PARAMETERS as unknown as { allOf?: Array<{ if?: unknown; then?: { required?: string[] } }> };
    expect(recordingSchema.allOf).toHaveLength(3);
    expect(recordingSchema.allOf?.[0].then?.required).toEqual(["product_title", "family_members"]);
    expect(recordingSchema.allOf?.[1].then?.required).toEqual(["price_text"]);
    expect(recordingSchema.allOf?.[2].then?.required).toEqual(["price_text", "family_members"]);
    expect(familyMembers.description).toContain("paged_next members must exactly match the backend-observed closed traversal");
    expect(familyMembers.description).not.toContain("traverse a visible family control before recording");
  });

  it("exposes arsenal_catalog_action without recharge purchase fields", () => {
    expect(ARSENAL_CATALOG_TOOL_NAME).toBe("arsenal_catalog_action");
    expect((ARSENAL_CATALOG_ACTION_PARAMETERS as unknown as { additionalProperties: boolean }).additionalProperties).toBe(false);
    expect(new Set(ARSENAL_PAGE_TYPE_VALUES).size).toBe(ARSENAL_PAGE_TYPE_VALUES.length);
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).toEqual([
      "action",
      "page_type",
      "grid_cell",
      "family_navigation_direction",
      "wheel_delta",
      "source_category",
      "product_title",
      "visible_product_title",
      "price_text",
      "labels",
      "contents",
      "is_family_product",
      "family_display_mode",
      "family_members",
      "remaining_delist_time",
      "boundary_status",
      "reason",
      "waiting",
    ]);
    const action = ARSENAL_CATALOG_ACTION_PARAMETERS.properties.action as unknown as { enum?: string[]; description?: string };
    expect(action.enum).toEqual(["waiting", "coordinate_click", "scroll_store", "category_complete", "recording_product", "logout_account", "abort_scan"]);
    expect(action.enum).not.toContain("close_page");
    expect(action.enum).not.toContain("back_to_shop");
    expect(action.description).not.toContain("purchase");
    const boundaryStatus = ARSENAL_CATALOG_ACTION_PARAMETERS.properties.boundary_status as unknown as { enum?: string[]; description?: string };
    expect(boundaryStatus.enum).toContain("end_of_results");
    expect(boundaryStatus.enum).not.toContain(["next_section", "single_offer"].join("_"));
    expect(boundaryStatus.description).toContain("centered large section heading");
    expect(boundaryStatus.description).toContain("Product-card titles never count");
    const gridCell = ARSENAL_CATALOG_ACTION_PARAMETERS.properties.grid_cell as unknown as { description?: string };
    expect(gridCell.description).toContain("latest capture");
    expect(gridCell.description).toContain("infers catalog routing");
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).not.toContain("grid_json");
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).not.toContain("visual_grid_json");
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).not.toContain("target_type");
    const priceText = ARSENAL_CATALOG_ACTION_PARAMETERS.properties.price_text as unknown as { description?: string };
    expect(priceText.description).toContain("no price marker");
    expect(priceText.description).toContain("occluded/partial price");
    expect(priceText.description).toContain("Skip only clear gold/free/non-cash card markers");
    expect(priceText.description).not.toContain("Required when target_type=product_card");
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).not.toContain("product_name");
    expect(Object.keys(ARSENAL_CATALOG_ACTION_PARAMETERS.properties)).not.toContain("runner_post_click_flow");
    const conditionalRequirements = (ARSENAL_CATALOG_ACTION_PARAMETERS as unknown as {
      allOf?: Array<{
        if?: { properties?: Record<string, unknown> };
        then?: { type?: string; properties?: Record<string, unknown>; required?: string[]; additionalProperties?: boolean };
      }>;
    }).allOf ?? [];
    expect(conditionalRequirements).toHaveLength(4);
    expect(conditionalRequirements.map((item) => Object.keys(item.then?.properties ?? {}))).toEqual([
      ["action", "page_type", "grid_cell", "family_navigation_direction", "product_title", "visible_product_title", "price_text", "labels", "contents", "remaining_delist_time", "reason"],
      ["action", "page_type", "wheel_delta", "reason"],
      ["action", "page_type", "reason"],
      ["action", "source_category", "boundary_status", "reason"],
    ]);
    for (const conditional of conditionalRequirements) {
      expect(conditional.then?.type).toBe("object");
      expect(conditional.then?.additionalProperties).toBe(false);
    }
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "coordinate_click",
      page_type: "shop_page",
      grid_cell: "R04C10",
      reason: "visible product card is the next unobserved item",
    })).toBe(true);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "coordinate_click",
      page_type: "shop_page",
      grid_cell: "R04C10",
      target_type: "page_exit",
    })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "scroll_store",
      page_type: "shop_page",
      wheel_delta: -1800,
      reason: "the category continues below the current viewport",
    })).toBe(true);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "scroll_store",
      page_type: "shop_page",
      wheel_delta: -900,
    })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "scroll_store",
      page_type: "shop_page",
      wheel_delta: -1800,
      source_category: "优惠",
    })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "waiting", page_type: "loading_page", reason: "the page is still loading" })).toBe(true);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "waiting", page_type: "loading_page" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "waiting", page_type: "loading_page", reason: "" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      action: "waiting",
      page_type: "loading_page",
      reason: "the page is still loading",
      source_category: "优惠",
    })).toBe(false);
  });

  it("accepts the existing empty production config", () => {
    expect((configSchema as unknown as { additionalProperties: boolean }).additionalProperties).toBe(false);
    expect(resolveRechargeConfig({}).qqagentActionUrl).toBe("http://127.0.0.1:18910/internal/qqma-recharge-action");
    expect(resolveRechargeConfig({}).arsenalCatalogActionUrl).toBe("http://127.0.0.1:18910/internal/arsenal-catalog-action");
    expect(resolveRechargeConfig({}).recordingProductUrl).toBe("http://127.0.0.1:18910/internal/recording-product");
    expect(resolveRechargeConfig({}).logoutTimeoutMs).toBe(DEFAULT_LOGOUT_TIMEOUT_MS);
  });

  it("returns a clear error for invalid required config", () => {
    expect(() => resolveRechargeConfig({ qqagentActionUrl: "  " })).toThrow("qqma_recharge_action_missing_action_url");
    expect(() => resolveRechargeConfig({ timeoutMs: 0 })).toThrow("qqma_recharge_action_invalid_timeout_ms");
    expect(() => resolveRechargeConfig({ logoutTimeoutMs: 0 })).toThrow("qqma_recharge_action_invalid_logout_timeout_ms");
  });

  it("records arsenal product facts through the recording endpoint", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { ok: true, recorded: true, run_id: "run-1" } }));
    const result = await runRecordingProductTool({
      run_id: "run-1",
      product_title: "测试礼包",
      labels: ["限时"],
      contents: ["500金币", "1天高级账号"],
      price_text: "US$5.99",
      is_family_product: false,
      family_members: [],
      remaining_delist_time: "23h",
      source_category: "优惠",
    }, {}, { fetchImpl });
    expect(result).toEqual({ ok: true, recorded: true, run_id: "run-1" });
    const requestInit = (fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>)[0][1];
    expect(JSON.parse(String(requestInit.body))).toMatchObject({ product_title: "测试礼包", price_text: "US$5.99", contents: ["500金币", "1天高级账号"] });
  });

  it("routes arsenal_catalog_action(action=recording_product) through the recording endpoint and canonical result builder", async () => {
    const dir = await mkdtemp(join(tmpdir(), "qqma-recording-product-grid-"));
    const imagePath = join(dir, "grid.png");
    const imageBytes = Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=",
      "base64",
    );
    await writeFile(imagePath, imageBytes);
    const fetchImpl = vi.fn(async () => response(200, {
      ok: true,
      result: {
        ok: true,
        recorded: true,
        run_id: "run-1",
        terminal: false,
        _openclaw_tool_result_bridge: {
          text_payload: {
            status: "product_recorded",
            decision: { scan_progress: { current_category: "discount" } },
          },
          images: [{ path: imagePath, mimeType: "image/png" }],
        },
      },
    }));
    const oldFetch = globalThis.fetch;
    globalThis.fetch = fetchImpl as unknown as typeof fetch;
    try {
      let registeredTool: {
        execute: (toolCallId: string, params: unknown, signal?: AbortSignal) => Promise<unknown>;
      } | null = null;
      plugin.register({
        pluginConfig: {},
        registerTool: (factory: unknown) => {
          if (typeof factory !== "function") return;
          const candidate = factory({ api: {}, config: {}, toolContext: {} });
          if (candidate?.name === ARSENAL_CATALOG_TOOL_NAME) registeredTool = candidate;
        },
      } as never);

      const toolResult = await registeredTool?.execute("call_1", {
        action: "recording_product",
        run_id: "run-1",
        product_title: "测试礼包",
        labels: ["限时"],
        contents: ["500金币"],
        price_text: "US$5.99",
        is_family_product: false,
        family_members: [],
        remaining_delist_time: "23h",
        source_category: "优惠",
      });

      const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
      expect(calls).toHaveLength(1);
      expect(calls[0][0]).toBe("http://127.0.0.1:18910/internal/recording-product");
      expect(JSON.parse(String(calls[0][1].body))).toMatchObject({
        run_id: "run-1",
        product_title: "测试礼包",
        price_text: "US$5.99",
      });
      expect(JSON.parse(String(calls[0][1].body))).not.toHaveProperty("action");
      expect(toolResult).toMatchObject({
        terminate: false,
        content: [
          { type: "text" },
          { type: "image", mimeType: "image/png", data: imageBytes.toString("base64") },
        ],
      });
      expect((toolResult as { content: Array<{ text?: string }> }).content[0]?.text).toContain("scan_progress");
    } finally {
      globalThis.fetch = oldFetch;
    }
  });

  it("returns a canonical latest-detail mismatch as same-turn model feedback", async () => {
    const fetchImpl = vi.fn(async () => response(200, {
      ok: false,
      result: {
        ok: false,
        recorded: false,
        reason: "recording_product_must_match_latest_detail",
        message: "recording_product must use the latest opened detail page facts; expected product_title='VII Endurance'",
      },
    }));
    const result = await runRecordingProductTool({ run_id: "run-1" }, {}, { fetchImpl });
    expect(result).toMatchObject({ ok: false, reason: "recording_product_must_match_latest_detail" });
  });

  it("executes arsenal catalog actions through the independent catalog endpoint", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { ok: true, status: "observed" } }));
    const result = await runArsenalCatalogTool("scroll_store", { run_id: "run-1", wheel_delta: -1800, reason: "the category continues below the current viewport" }, {}, { fetchImpl });
    expect(result).toEqual({ ok: true, status: "observed" });
    const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls[0][0]).toBe("http://127.0.0.1:18910/internal/arsenal-catalog-action");
    expect(JSON.parse(String(calls[0][1].body))).toEqual({ action: "scroll_store", run_id: "run-1", wheel_delta: -1800, reason: "the category continues below the current viewport" });
  });

  it("returns HTTP 200 Arsenal blockers as structured same-turn feedback", async () => {
    const fetchImpl = vi.fn(async () => response(200, {
      ok: false,
      result: { ok: false, status: "bottom_product_card_requires_scroll", required_action: "scroll_store" },
    }));
    const result = await runArsenalCatalogTool("coordinate_click", { run_id: "run-1", grid_cell: "R16C06", reason: "bottom card" }, {}, { fetchImpl });
    expect(result).toEqual({ ok: false, status: "bottom_product_card_requires_scroll", required_action: "scroll_store" });
  });
});

describe("qqma recharge client", () => {
  it("does not perform network access in dry-run mode", async () => {
    const fetchImpl = vi.fn();
    const result = await runRechargeTool("waiting", { reason: "test" }, { dryRun: true }, { fetchImpl });
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(result).toMatchObject({ ok: true, dry_run: true, action: "waiting" });
  });

  it("returns the QQAgent result for a successful HTTP response", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    const result = await runRechargeTool("scroll_store", { wheel_delta: -3 }, {}, { fetchImpl });
    expect(result).toEqual({ status: "store_page_action_executed" });
    const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
    const requestInit = calls[0][1];
    expect(JSON.parse(String(requestInit.body))).toEqual({ action: "scroll_store", wheel_delta: -3 });
  });

  it("uses the logout action timeout for logout_account", async () => {
    const resolved = resolveRechargeConfig({ timeoutMs: 30_000, logoutTimeoutMs: 130_000 });
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    await runRechargeTool("logout_account", {}, { timeoutMs: 30_000, logoutTimeoutMs: 130_000 }, { fetchImpl });
    expect(timeoutMsForRechargeAction("logout_account", resolved)).toBe(130_000);
  });

  it("keeps the normal action timeout for non-logout actions", async () => {
    const resolved = resolveRechargeConfig({ timeoutMs: 30_000, logoutTimeoutMs: 130_000 });
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    await runRechargeTool("coordinate_click", {}, { timeoutMs: 30_000, logoutTimeoutMs: 130_000 }, { fetchImpl });
    expect(timeoutMsForRechargeAction("coordinate_click", resolved)).toBe(30_000);
  });

  it("preserves old pass-through duplicate-order behavior", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "waiting" } }));
    await runRechargeTool("waiting", { metadata_json: "{\"order_id\":\"A\"}" }, {}, { fetchImpl });
    await runRechargeTool("waiting", { metadata_json: "{\"order_id\":\"A\"}" }, {}, { fetchImpl });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("fails on non-2xx responses", async () => {
    const fetchImpl = vi.fn(async () => response(500, { ok: false, error: "backend_down" }));
    await expect(runRechargeTool("waiting", {}, {}, { fetchImpl })).rejects.toThrow("backend_down");
  });

  it("fails on invalid JSON responses", async () => {
    const fetchImpl = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => {
        throw new Error("invalid json");
      },
    } as unknown as Response));
    await expect(runRechargeTool("waiting", {}, {}, { fetchImpl })).rejects.toThrow("qqma_recharge_action_http_200");
  });

  it("fails on business error payloads", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: false, error: "order_cancelled_by_operator" }));
    await expect(runRechargeTool("abort_with_report", { reason: "operator cancelled" }, {}, { fetchImpl })).rejects.toThrow("order_cancelled_by_operator");
  });

  it("fails when the request is aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchImpl = vi.fn(async (_url, init) => {
      init?.signal?.throwIfAborted();
      return response(200, { ok: true, result: {} });
    });
    await expect(runRechargeTool("waiting", {}, {}, { signal: controller.signal, fetchImpl })).rejects.toThrow();
  });

  it("redacts secrets from error messages", () => {
    const text = sanitizeErrorMessage("Authorization: Bearer abc123 Cookie: sid=secret api_key=hidden");
    expect(text).not.toContain("abc123");
    expect(text).not.toContain("secret");
    expect(text).not.toContain("hidden");
  });

  it("registered runtime tool returns image content instead of JSON-wrapping it", async () => {
    const dir = await mkdtemp(join(tmpdir(), "qqma-recharge-runtime-grid-"));
    const imagePath = join(dir, "grid.png");
    const imageBytes = Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII=",
      "base64",
    );
    await writeFile(imagePath, imageBytes);

    const fetchImpl = vi.fn(async () => response(200, {
      ok: true,
      result: {
        status: "observed",
        _openclaw_tool_result_bridge: {
          text_payload: { status: "observed" },
          images: [{ path: imagePath, mimeType: "image/png" }],
        },
      },
    }));
    const oldFetch = globalThis.fetch;
    globalThis.fetch = fetchImpl as unknown as typeof fetch;
    try {
      let registeredTool: {
        execute: (toolCallId: string, params: unknown, signal?: AbortSignal) => Promise<{
          content: Array<{ type: string; text?: string; data?: string; mimeType?: string }>;
          details: unknown;
        }>;
      } | null = null;
      plugin.register({
        pluginConfig: {},
        registerTool: (factory: unknown) => {
          if (typeof factory !== "function") return;
          const candidate = factory({
            api: {},
            config: {},
            toolContext: {},
          });
          if (candidate?.name === TOOL_NAME) {
            registeredTool = candidate;
          }
        },
      } as never);

      const result = await registeredTool?.execute("call_1", { action: "waiting" });
      expect(result?.content.map((item) => item.type)).toEqual(["text", "image"]);
      expect(result?.content[0]?.text).toContain("\"status\": \"observed\"");
      expect(result?.content[0]?.text).not.toContain("\"content\"");
      expect(result?.content[1]).toMatchObject({
        type: "image",
        mimeType: "image/png",
        data: imageBytes.toString("base64"),
      });
      expect(result?.details).toEqual({ status: "observed" });
    } finally {
      globalThis.fetch = oldFetch;
    }
  });

  it("registered runtime tool forwards recharge dispatch identity for order-scoped execution", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "waiting" } }));
    const oldFetch = globalThis.fetch;
    globalThis.fetch = fetchImpl as unknown as typeof fetch;
    try {
      let registeredTool: {
        execute: (toolCallId: string, params: unknown, signal?: AbortSignal) => Promise<unknown>;
      } | null = null;
      plugin.register({
        pluginConfig: {},
        registerTool: (factory: unknown) => {
          if (typeof factory !== "function") return;
          const candidate = factory({
            api: {},
            config: {},
            toolContext: {},
          });
          if (candidate?.name === TOOL_NAME) {
            registeredTool = candidate;
          }
        },
      } as never);

      await registeredTool?.execute("call_1", {
        action: "waiting",
        task_id: "qqma-recharge-ARMTEST",
        source_order_id: "ARMTEST",
        order_id: "ARMTEST",
        schema_version: "steam_wotb_qqma_task_v1",
        reason: "handoff",
      });

      const requestInit = (fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>)[0][1];
      expect(JSON.parse(String(requestInit.body))).toEqual({
        action: "waiting",
        task_id: "qqma-recharge-ARMTEST",
        source_order_id: "ARMTEST",
        order_id: "ARMTEST",
        schema_version: "steam_wotb_qqma_task_v1",
        reason: "handoff",
      });
    } finally {
      globalThis.fetch = oldFetch;
    }
  });
});
