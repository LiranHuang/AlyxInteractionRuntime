import { describe, expect, it, vi } from "vitest";
import { getToolPluginMetadata } from "openclaw/plugin-sdk/tool-plugin";
import { mkdtemp, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { Check } from "typebox/value";

import plugin, { ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS, ARSENAL_CATALOG_TOOL_NAME, ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS, ARSENAL_COMMON_LOGOUT_PARAMETERS, ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS, ARSENAL_COMMON_WAITING_PARAMETERS, ARSENAL_PAGE_TYPE_VALUES, PLUGIN_ID, RECORDING_PRODUCT_PARAMETERS, TARGET_TYPE_VALUES, TOOL_NAME, configSchema } from "./index.js";
import { DEFAULT_TIMEOUT_MS, DEFAULT_LOGOUT_TIMEOUT_MS, resolveRechargeConfig, timeoutMsForRechargeAction } from "./config.js";
import { runArsenalCatalogTool, runRechargeTool, runRecordingProductTool, sanitizeErrorMessage } from "./recharge-client.js";
import { DSH_RECHARGE_PARAMETERS, DSH_ARSENAL_CATALOG_PARAMETERS, validateArsenalActionArguments } from "./tool-contract.js";

it("projects DSH model schemas while retaining exact canonical action validation", () => {
  expect(DSH_RECHARGE_PARAMETERS).toHaveProperty("oneOf");
  expect(DSH_ARSENAL_CATALOG_PARAMETERS).toHaveProperty("oneOf");
  expect(validateArsenalActionArguments("arsenal_catalog_action", { action: "coordinate_click", page_type: "shop_page", grid_cell: "R03C02", reason: "visible control" })).toBe(true);
  expect(validateArsenalActionArguments("arsenal_catalog_action", { action: "initialize", reason: "start this fresh catalog run" })).toBe(true);
  expect(validateArsenalActionArguments("arsenal_catalog_action", { action: "initialize", page_type: "loading_page", reason: "no frame exists yet" })).toBe(false);
  expect(validateArsenalActionArguments("arsenal_catalog_action", { action: "coordinate_click", page_type: "shop_page", grid_cell: "bad", reason: "visible control" })).toBe(false);
  expect(validateArsenalActionArguments("arsenal_catalog_action", { action: "coordinate_click", page_type: "shop_page", grid_cell: "R03C02", reason: "visible control", rogue: 1 })).toBe(false);
  expect(validateArsenalActionArguments("unknown", {})).toBe(false);
});

function response(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

const ordinaryLayout = (title: string, price_text: string) => ({
  visible_usd_options: [{ title, price_text }],
  visible_family_controls: [],
});
const allVisibleLayout = (members: Array<{ title: string; price_text: string }>) => ({
  visible_usd_options: members.map(({ title, price_text }) => ({ title, price_text })),
  visible_family_controls: [],
});
const pagedLayout = (title: string, price_text: string) => ({
  visible_usd_options: [{ title, price_text }],
  visible_family_controls: ["下一个"],
});

type OpenAIToolSchemaNormalizer = {
  normalizeToolParameterSchema: (value: unknown, options: { modelProvider: string; modelId: string }) => Record<string, unknown>;
  normalizeOpenAIStrictToolParameters: (value: unknown, strict: boolean) => Record<string, unknown>;
};

async function loadOpenAIToolSchemaNormalizer(): Promise<OpenAIToolSchemaNormalizer> {
  const localRequire = createRequire(import.meta.url);
  const peerRequire = createRequire(localRequire.resolve("openclaw/plugin-sdk/tool-plugin"));
  const normalizerPath = peerRequire.resolve("@openclaw/ai/internal/tool-schema");
  return await import(normalizerPath) as OpenAIToolSchemaNormalizer;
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

  it("keeps screenshot-returning tools directly visible instead of catalog wrapping them", () => {
    const registeredTools: Array<{ name?: string; catalogMode?: string }> = [];
    plugin.register({
      pluginConfig: {},
      registerTool: (factory: unknown) => {
        if (typeof factory !== "function") return;
        const candidate = factory({ api: {}, config: {}, toolContext: {} });
        if (candidate && !Array.isArray(candidate)) registeredTools.push(candidate);
      },
    } as never);
    const rechargeTool = registeredTools.find((tool) => tool.name === TOOL_NAME);
    const arsenalTool = registeredTools.find((tool) => tool.name === ARSENAL_CATALOG_TOOL_NAME);
    expect(Array.isArray(rechargeTool)).toBe(false);
    expect(Array.isArray(arsenalTool)).toBe(false);
    expect(rechargeTool).toMatchObject({ name: TOOL_NAME, catalogMode: "direct-only" });
    expect(arsenalTool).toMatchObject({ name: ARSENAL_CATALOG_TOOL_NAME, catalogMode: "direct-only" });
  });

  it("shares boundary-based click-point semantics without a special close shape", () => {
    for (const schema of [ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS]) {
      const text = JSON.stringify(schema);
      expect(text).toContain("Row headers R01");
      expect(text).toContain("R03 + C02 => R03C02");
      expect(text).toContain("Do NOT count the gutters as cells");
      expect(text).toContain("never add gutter offsets");
      expect(text).not.toContain("label's top-left corner");
      expect(text).toContain("row ABOVE that line");
      expect(text).toContain("CENTER OF THE WHOLE CELL");
      expect(text).toContain("center of its top-left/top-right/bottom-left/bottom-right quarter");
      expect(text).toContain("refresh does not erase that failed point");
      expect(Check(schema, { action: "coordinate_click", page_type: "product_detail_page", grid_cell: "R02C02:4", reason: "current-frame control lies in this quarter" })).toBe(true);
      expect(Check(schema, { action: "coordinate_click", page_type: "product_detail_page", grid_cell: "R02C02:4", reason: "close", close_button: true })).toBe(false);
    }
  });

  it("reuses the exact Arsenal generic action schemas for recharge", () => {
    const rechargeBranches = (ACTION_PARAMETERS as any).allOf[0].anyOf;
    const catalogBranches = (ARSENAL_CATALOG_ACTION_PARAMETERS as any).allOf[0].anyOf;
    for (const schema of [
      ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS,
      ARSENAL_COMMON_WAITING_PARAMETERS,
      ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS,
      ARSENAL_COMMON_LOGOUT_PARAMETERS,
    ]) {
      expect(rechargeBranches).toContain(schema);
      expect(catalogBranches).toContain(schema);
    }
    const click = { action: "coordinate_click", page_type: "shop_page", grid_cell: "R01C01", reason: "same-frame shop control" };
    expect(Check(ACTION_PARAMETERS, { ...click, product_title: "foreign" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, product_title: "foreign" })).toBe(false);
    expect(Check(ACTION_PARAMETERS, { action: "coordinate_click", page_type: "shop_page", grid_cell: "R01C01", click_subject: { kind: "product_card", product_title: "catalog only", price_text: "$1.00" }, reason: "must not enter recharge" })).toBe(false);
  });

  it("accepts only canonical movement/abort shapes and rejects legacy public fields", () => {
    for (const schema of [ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS]) {
      expect(Check(schema, { action: 'initialize', reason: 'start native Windows runner' })).toBe(true);
      expect(Check(schema, { action: 'initialize', page_type: 'loading_page', reason: 'no screenshot exists yet' })).toBe(false);
    }
    expect(Check(ACTION_PARAMETERS, { action: "waiting", page_type: "shop_page", reason: "observe category" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "coordinate_click", page_type: "shop_page", grid_cell: "R02C03", reason: "shop category" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta: -1800, reason: "scan shop" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "payment_page", wheel_delta: -480, precise_scroll: true, reason: "authorize reveal" })).toBe(true);
    expect(Check(ACTION_PARAMETERS, { action: "abort_with_report", report: { code: "blocked" }, terminal_status: "aborted", reason: "OCR gate failed" })).toBe(true);
    for (const legacy of ["target_type", "grid_json", "relative_point", "task_id", "source_order_id", "order_id", "schema_version", "product_name", "metadata_json", "waiting"]) {
      expect(Check(ACTION_PARAMETERS, { action: "coordinate_click", page_type: "shop_page", grid_cell: "R01C01", reason: "category", [legacy]: "legacy" })).toBe(false);
    }
    expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "payment_page", wheel_delta: -481, reason: "reveal" })).toBe(false);
    for (const wheel_delta of [0, -480.5, 0.5, 481]) {
      expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "payment_page", wheel_delta, reason: "invalid payment reveal" })).toBe(false);
    }
    for (const wheel_delta of [-1800, -480, 240, 1800]) {
      expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta, reason: "bounded scan" })).toBe(true);
    }
    for (const schema of [ACTION_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS]) {
      expect(Check(schema, { action: "scroll_store", page_type: "shop_page", grid_cell: "R08C02:1", wheel_delta: -240, reason: "reveal category rail" })).toBe(true);
      expect(Check(schema, { action: "scroll_store", page_type: "shop_page", grid_cell: "bad", wheel_delta: -240, reason: "rail" })).toBe(false);
    }
    for (const wheel_delta of [0, -1801, 1801, 0.5]) {
      expect(Check(ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta, reason: "invalid scroll" })).toBe(false);
    }
  });

  it("keeps recharge click, scroll, waiting and terminal fields separate through both provider projections", async () => {
    const normalizer = await loadOpenAIToolSchemaNormalizer();
    const normalized = normalizer.normalizeOpenAIStrictToolParameters(
      normalizer.normalizeToolParameterSchema(ACTION_PARAMETERS, { modelProvider: "openai", modelId: "gpt-5.6-terra" }), false,
    );
    const valid = [
      { action: "coordinate_click", page_type: "product_detail_page", grid_cell: "R03C02", reason: "close detail" },
      { action: "waiting", page_type: "loading_page", reason: "loading" },
      { action: "scroll_store", page_type: "shop_page", wheel_delta: -1800, reason: "continue" },
      { action: "scroll_store", page_type: "payment_page", wheel_delta: -480, precise_scroll: true, reason: "reveal authorization" },
      { action: "logout_account", page_type: "garage_page", reason: "finished" },
      { action: "abort_with_report", report: { code: "blocked" }, terminal_status: "aborted", reason: "blocked" },
    ];
    for (const request of valid) expect(Check(normalized as never, request)).toBe(true);
    for (const field of ["wheel_delta", "precise_scroll", "report", "terminal_status", "product_title", "family_navigation_direction"]) {
      expect(Check(normalized as never, { ...valid[0], [field]: field === "wheel_delta" ? -1800 : field === "precise_scroll" ? true : field === "report" ? {} : "foreign" })).toBe(false);
    }
    expect(Check(normalized as never, { ...valid[2], grid_cell: 'R08C02' })).toBe(true);
    for (const request of [valid[1], valid[3], valid[4], valid[5]]) {
      expect(Check(normalized as never, { ...request, grid_cell: "R01C01" })).toBe(false);
    }
    expect(Check(normalized as never, { ...valid[2], wheel_delta: 0 })).toBe(false);
  });

  it("uses the same closed recording_product union in the public arsenal schema", () => {
    const ordinary = { action: "recording_product", page_type: "product_detail_page", product_title: "测试礼包", price_text: "US$5.99", recording_structure: "single_product", remaining_delist_time: "", layout_evidence: ordinaryLayout("测试礼包", "US$5.99"), reason: "current detail confirms USD price" };
    const allVisibleMembers = [
      { title: "车长 x1", price_text: "$9.99", remaining_delist_time: "", contents: ["100金币"] },
      { title: "车长 x2", price_text: "$19.99", remaining_delist_time: "", contents: ["200金币"] },
    ];
    const allVisible = {
      action: "recording_product", page_type: "product_detail_page", product_title: "车长 x1", family_title: "车长系列", family_base_title: "车长", recording_structure: "all_visible_family", price_text: "",
      remaining_delist_time: "", family_members: allVisibleMembers, layout_evidence: allVisibleLayout(allVisibleMembers), reason: "all members visible on current detail",
    };
    const pagedNext = { action: "recording_product", page_type: "product_detail_page", product_title: "成员一", price_text: "$9.99", recording_structure: "paged_family", remaining_delist_time: "", layout_evidence: pagedLayout("成员一", "$9.99"), reason: "current member after visible next control" };
    for (const request of [ordinary, allVisible, pagedNext]) {
      expect(Check(RECORDING_PRODUCT_PARAMETERS, request)).toBe(true);
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, request)).toBe(true);
    }
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, page_type: undefined })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, page_type: "push_product_page" })).toBe(true);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, page_type: "shop_page" })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, family_members: [] })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...pagedNext, family_members: [{ title: "wrong", price_text: "$1" }] })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, family_title: "not a series" })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, family_title: "车长系列系列", family_base_title: "车长系列" })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, family_members: [] })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, price_text: "" })).toBe(true);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, price_text: "$9.99" })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...allVisible, family_members: [{ title: "成员一", price_text: "gold" }] })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, reason: "" })).toBe(false);
    const { layout_evidence: _omittedLayout, ...withoutLayout } = ordinary;
    expect(Check(RECORDING_PRODUCT_PARAMETERS, withoutLayout)).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, {
      ...ordinary,
      product_title: "黑箱子 x2",
      price_text: "$1.99",
      layout_evidence: {
        visible_usd_options: [
          { title: "黑箱子 x2", price_text: "$1.99" },
          { title: "黑箱子 x6", price_text: "$5.99" },
        ],
        visible_family_controls: [],
      },
      reason: "multiple visible USD tiers belong to one family",
    })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, is_family_product: false })).toBe(false);
    expect(Check(RECORDING_PRODUCT_PARAMETERS, { ...ordinary, recording_structure: "all_visible_family" })).toBe(false);
    for (const foreign of ["run_id", "source_category", "screenshot_path", "grid_cell", "family_navigation_direction", "visible_product_title"]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...ordinary, [foreign]: "backend-only" })).toBe(false);
    }
  });

  it("exposes Chinese paged-family controls in the model-facing schema", async () => {
    const publicSchemaText = JSON.stringify(RECORDING_PRODUCT_PARAMETERS);
    const normalizer = await loadOpenAIToolSchemaNormalizer();
    const normalizedSchemaText = JSON.stringify(normalizer.normalizeOpenAIStrictToolParameters(
      normalizer.normalizeToolParameterSchema(ARSENAL_CATALOG_ACTION_PARAMETERS, { modelProvider: "openai", modelId: "gpt-5.6-terra" }),
      false,
    ));

    for (const schemaText of [publicSchemaText, normalizedSchemaText]) {
      for (const label of ["“上个”", "“上一个”", "“下个”", "“下一个”"]) {
        expect(schemaText).toContain(label);
      }
      expect(schemaText).not.toContain("Next/previous controls");
    }
  });

  it("exposes nine action names with a single coordinate-click contract", () => {
    expect(ARSENAL_CATALOG_TOOL_NAME).toBe("arsenal_catalog_action");
    expect(new Set(ARSENAL_PAGE_TYPE_VALUES).size).toBe(ARSENAL_PAGE_TYPE_VALUES.length);
    const valid = [
      { action: "initialize", reason: "start this fresh catalog run" },
      { action: "waiting", page_type: "loading_page", reason: "still loading" },
      { action: "coordinate_click", page_type: "shop_page", grid_cell: "R04C10", reason: "close popup" },
      { action: "coordinate_click", page_type: "shop_page", grid_cell: "R06C15:2", reason: "open product" },
      { action: "scroll_store", page_type: "shop_page", wheel_delta: -1800, reason: "continue" },
      { action: "scroll_store", page_type: "shop_page", wheel_delta: -240, reason: "advance a partial viewport" },
      { action: "scroll_store", page_type: "shop_page", wheel_delta: 240, reason: "reveal the clipped current-card title" },
      { action: "category_complete", source_category: "优惠", boundary_status: "end_of_results", reason: "boundary visible" },
      { action: "category_complete", source_category: "活动优惠", boundary_status: "next_category_visible", boundary_grid_cell: "R10C12:2", reason: "hot heading visible and every activity-offer USD card above it is finished" },
      { action: "category_unavailable", page_type: "shop_page", source_category: "活动优惠", activity_offer_icon_present: false, observed_rail_icon_semantics: "visible diamond, percent, tank and cube icons; no parachute-box", visible_central_title: "当红爆款", reason: "same-frame icon and title evidence refutes activity_offer" },
      { action: "logout_account", page_type: "garage_page", reason: "finished" },
      { action: "abort_scan", reason: "control unreadable" },
    ];
    for (const request of valid) expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, request)).toBe(true);
    for (const boundary_status of ["bottom", "end_of_results", "duplicate_page", "bottom_or_repeated_screen", "repeated_screen"]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "category_complete", source_category: "优惠", boundary_status, reason: "verified visible category boundary after forward scan" })).toBe(true);
    }
    const nextBoundary = valid[8]!;
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "category_complete", source_category: "活动优惠", boundary_status: "next_category_visible", reason: "hot heading visible and every activity-offer USD card above it is finished" })).toBe(false);
    for (const boundary_grid_cell of ["R10C12:0", "R10C12:5", "not-a-cell"]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...nextBoundary, boundary_grid_cell })).toBe(false);
    }
    for (const boundary_status of ["bottom", "end_of_results", "duplicate_page", "bottom_or_repeated_screen", "repeated_screen"]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "category_complete", source_category: "优惠", boundary_status, boundary_grid_cell: "R10C12", reason: "visible end after forward scroll" })).toBe(false);
    }
    for (const source_category of ["push", "推送", "popup"]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "category_complete", source_category, boundary_status: "bottom", reason: "not a scan target" })).toBe(false);
    }
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "category_complete", source_category: "优惠", boundary_status: "no_new_products", reason: "empty ledger" })).toBe(false);
    const unavailable = valid[9]!;
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...unavailable, activity_offer_icon_present: true })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...unavailable, source_category: "当红爆款" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...unavailable, observed_rail_icon_semantics: "" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...unavailable, visible_central_title: "" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...unavailable, visible_central_title: "资源" })).toBe(true);
    for (const request of valid) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...request, run_id: "private" })).toBe(false);
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...request, source_category: "foreign" })).toBe(false);
    }
    const click = valid[2]!;
    const product = valid[3]!;
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...product, click_subject: { kind: "product_card", product_title: "测试商品", price_text: "$9.99" } })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, page_type: "product_detail_page" })).toBe(true);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, grid_cell: "R04C10:4" })).toBe(true);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, grid_cell: "R04C10:0" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, product_title: "foreign" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, family_navigation_direction: "family_next" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...click, boundary_grid_cell: "R10C12" })).toBe(false);
    expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { ...product, boundary_grid_cell: "R10C12" })).toBe(false);
    for (const wheel_delta of [0, -1801, 1801, -0.5, 0.5]) {
      expect(Check(ARSENAL_CATALOG_ACTION_PARAMETERS, { action: "scroll_store", page_type: "shop_page", wheel_delta, reason: "bounded catalog scroll" })).toBe(false);
    }
  });

  it("requires explicit timer placeholders in every recording branch and family member", async () => {
    const ordinary = { action: "recording_product", page_type: "product_detail_page", product_title: "测试礼包", price_text: "$9.99", recording_structure: "single_product", remaining_delist_time: "", layout_evidence: ordinaryLayout("测试礼包", "$9.99"), reason: "no delist countdown is visible" };
    const paged = { ...ordinary, recording_structure: "paged_family", layout_evidence: pagedLayout("测试礼包", "$9.99") };
    const allVisibleMembers = [{ title: "车长 x1", price_text: "$9.99", remaining_delist_time: "2天5时" }, { title: "车长 x2", price_text: "$19.99", remaining_delist_time: "2天5时" }];
    const allVisible = { action: "recording_product", page_type: "product_detail_page", product_title: "车长 x1", family_title: "车长系列", family_base_title: "车长", recording_structure: "all_visible_family", price_text: "", remaining_delist_time: "", family_members: allVisibleMembers, layout_evidence: allVisibleLayout(allVisibleMembers), reason: "member countdown is visible" };
    const normalizer = await loadOpenAIToolSchemaNormalizer();
    const normalized = normalizer.normalizeOpenAIStrictToolParameters(normalizer.normalizeToolParameterSchema(ARSENAL_CATALOG_ACTION_PARAMETERS, { modelProvider: "openai", modelId: "gpt-5.6-terra" }), false);
    for (const schema of [RECORDING_PRODUCT_PARAMETERS, ARSENAL_CATALOG_ACTION_PARAMETERS, normalized]) {
      for (const request of [ordinary, paged]) {
        expect(Check(schema as never, request)).toBe(true);
        const missing = Object.fromEntries(Object.entries(request).filter(([key]) => key !== "remaining_delist_time"));
        expect(Check(schema as never, missing)).toBe(false);
        for (const value of [null, 2, false]) expect(Check(schema as never, { ...request, remaining_delist_time: value })).toBe(false);
      }
      expect(Check(schema as never, allVisible)).toBe(true);
      const familyWithoutParentTimer = Object.fromEntries(Object.entries(allVisible).filter(([key]) => key !== "remaining_delist_time"));
      expect(Check(schema as never, familyWithoutParentTimer)).toBe(true);
      for (const value of [null, 2, false]) expect(Check(schema as never, { ...allVisible, remaining_delist_time: value })).toBe(false);
      expect(Check(schema as never, { ...allVisible, family_members: [{ title: "车长 x1", price_text: "$9.99" }] })).toBe(false);
      expect(Check(schema as never, { ...allVisible, family_members: [{ title: "车长 x1", price_text: "$9.99", remaining_delist_time: "" }] })).toBe(false);
    }
    const branches = (RECORDING_PRODUCT_PARAMETERS as any).anyOf;
    const timer = branches.find((branch: any) => branch.properties.recording_structure.const === "single_product").properties.remaining_delist_time;
    expect(timer.description).toContain("empty string as an unknown placeholder");
    expect(timer.description).toContain("without rounding to whole days");
    expect(timer.description).toContain("observation time");
    expect(branches.find((branch: any) => branch.properties.recording_structure.const === "all_visible_family").properties.family_members.items.properties.remaining_delist_time).toEqual(timer);
  });

  it("shares one evidence-bound contents contract across ordinary and family recordings", async () => {
    const branches = RECORDING_PRODUCT_PARAMETERS.anyOf;
    const contents = branches[0].properties.contents;
    for (const branch of branches) expect(branch.properties.contents).toEqual(contents);
    const allVisibleBranch = branches.find((branch: any) => branch.properties.recording_structure.const === "all_visible_family") as any;
    expect(allVisibleBranch.properties.family_members.items.properties.contents).toEqual(contents);
    expect(contents.description).toContain("An unlabeled icon and its count do not establish an item name");
    expect(contents.description).toContain("Use an empty array only when no reward names are readable");
    expect(contents.description).toContain("include every readable reward name");
    expect(contents.description).toContain("copy the name alone, never invent a count");
    expect(contents.description).toContain("omit that item, not the whole contents list");
    expect(contents.description).toContain("Copy each displayed quantity exactly");
    expect(contents.description).toContain("do not calculate totals from partial daily rewards");
    expect(contents.description).toContain("A written list explicitly naming this product's rewards and quantities is evidence");
    const normalizer = await loadOpenAIToolSchemaNormalizer();
    const normalized = normalizer.normalizeOpenAIStrictToolParameters(
      normalizer.normalizeToolParameterSchema(ARSENAL_CATALOG_ACTION_PARAMETERS, { modelProvider: "openai", modelId: "gpt-5.6-terra" }), false,
    );
    const text = JSON.stringify(normalized);
    expect(text.split(contents.description).length - 1).toBe(4);
    expect(text).not.toContain("Visible contents for this child product only.");
    expect(text).not.toContain("surrounding benefit prose");
    expect(text).not.toContain("pair them with their visible quantities");
    const request = {
      action: "recording_product", page_type: "product_detail_page", product_title: "测试礼包", price_text: "$9.99", recording_structure: "single_product",
      contents: [], remaining_delist_time: "", layout_evidence: ordinaryLayout("测试礼包", "$9.99"), reason: "detail shows only unlabeled reward icons and counts",
    };
    expect(Check(normalized as never, request)).toBe(true);
    expect(Check(normalized as never, { ...request, contents: ["金币 500"] })).toBe(true);
    expect(Check(normalized as never, { ...request, contents: ["VK 90.01 (P)", "Kanonenjagdpanzer"] })).toBe(true);
    expect(Check(normalized as never, { ...request, contents: ["金币 2,200", "橡木桶 13"] })).toBe(true);
  });

  it("survives the OpenAI Responses tool-schema normalizer without losing closed action branches", async () => {
    const normalizer = await loadOpenAIToolSchemaNormalizer();
    const normalized = normalizer.normalizeToolParameterSchema(ARSENAL_CATALOG_ACTION_PARAMETERS, {
      modelProvider: "openai",
      modelId: "gpt-5.6-terra",
    });
    const transportNormalized = normalizer.normalizeOpenAIStrictToolParameters(normalized, false);
    expect(transportNormalized).toMatchObject({ type: "object", additionalProperties: true });
    expect((transportNormalized.properties as Record<string, { enum?: string[] }>).action.enum).toEqual([
      "initialize", "waiting", "coordinate_click", "scroll_store", "category_complete", "category_unavailable", "discover_category", "recording_product", "logout_account", "abort_scan",
    ]);
    expect(transportNormalized.anyOf).toBeUndefined();
    expect(transportNormalized.oneOf).toBeUndefined();
    expect(transportNormalized.allOf).toHaveLength(1);
    expect(transportNormalized).toEqual(normalized);
    const normalizedText = JSON.stringify(transportNormalized);
    expect(normalizedText).toContain("next_category_visible requires a DIFFERENT central SECTION heading named in reason");
    expect(normalizedText).toContain("source_category is the section just scanned even if scrolling auto-highlights the next rail");
    expect(normalizedText).toContain("successful forward scroll at the current position");
    expect(normalizedText).toContain("clipped lower card, blank right columns, known/required products complete, an empty ledger, waiting/rejected calls, or a reverse scroll are never boundary evidence");
    expect(normalizedText).not.toContain("no_new_products");
    expect(normalizedText).not.toContain("click_subject");
    expect(normalizedText).not.toContain("newest clean image");
    expect(normalizedText).not.toContain("omit price_text");
    expect(normalizedText).toContain("refresh with waiting or try another visible safe route");
    expect(normalizedText).toContain("do not guess or treat uncertainty or a nonterminal rejection as task termination");
    expect(normalizedText).not.toContain("cannot be located confidently, abort_scan");
    expect(normalizedText).toContain("先根据当前整张详情页确定唯一 recording_structure");
    expect(normalizedText).toContain("每个选项恰好提交一次");
    expect(normalizedText).toContain("再点“下个”“下一个”会回到已见成员");
    expect(normalizedText).toContain("详情标题只代表当前选中的子商品");
    expect(normalizedText).not.toContain("is_family_product\":false");
    expect(normalizedText).not.toContain("Exact current-detail series title ending in 系列");
    for (const field of ["grid_cell", "product_title", "family_members", "wheel_delta", "boundary_status"]) {
      expect(normalizedText).toContain(field);
    }
    const ordinary = { action: "recording_product", page_type: "product_detail_page", product_title: "测试礼包", price_text: "US$5.99", recording_structure: "single_product", remaining_delist_time: "", layout_evidence: ordinaryLayout("测试礼包", "US$5.99"), reason: "current detail confirms USD price" };
    const visibleMembers = [{ title: "车长 x1", price_text: "$9.99", remaining_delist_time: "" }, { title: "车长 x2", price_text: "$19.99", remaining_delist_time: "" }];
    const allVisible = { action: "recording_product", page_type: "product_detail_page", product_title: "车长 x1", family_title: "车长系列", family_base_title: "车长", recording_structure: "all_visible_family", price_text: "", remaining_delist_time: "", family_members: visibleMembers, layout_evidence: allVisibleLayout(visibleMembers), reason: "all members visible" };
    const pagedNext = { action: "recording_product", page_type: "product_detail_page", product_title: "成员一", price_text: "$9.99", recording_structure: "paged_family", remaining_delist_time: "", layout_evidence: pagedLayout("成员一", "$9.99"), reason: "current member" };
    for (const request of [ordinary, allVisible, pagedNext]) expect(Check(transportNormalized as never, request)).toBe(true);
    const click = { action: "coordinate_click", page_type: "product_detail_page", grid_cell: "R04C10", reason: "close detail" };
    expect(Check(transportNormalized as never, click)).toBe(true);
    expect(Check(transportNormalized as never, { ...click, product_title: "foreign" })).toBe(false);
    expect(Check(transportNormalized as never, { ...click, family_navigation_direction: "family_next" })).toBe(false);
    expect(Check(transportNormalized as never, { action: "category_complete", source_category: "foreign", boundary_status: "end_of_results", reason: "bad category" })).toBe(false);
    expect(Check(transportNormalized as never, { action: "category_complete", source_category: "优惠", boundary_status: "no_new_products", reason: "empty ledger" })).toBe(false);
    const nextBoundary = { action: "category_complete", source_category: "当红爆款", boundary_status: "next_category_visible", boundary_grid_cell: "R10C12:2", reason: "优惠 heading below the finished hot USD cards" };
    expect(Check(transportNormalized as never, nextBoundary)).toBe(true);
    expect(Check(transportNormalized as never, { action: "category_complete", source_category: "当红爆款", boundary_status: "next_category_visible", reason: "优惠 heading below the finished hot USD cards" })).toBe(false);
    expect(Check(transportNormalized as never, { ...nextBoundary, boundary_grid_cell: "R10C12:5" })).toBe(false);
    expect(Check(transportNormalized as never, { action: "category_complete", source_category: "当红爆款", boundary_status: "end_of_results", boundary_grid_cell: "R10C12", reason: "visible end after forward scroll" })).toBe(false);
    expect(Check(transportNormalized as never, { ...click, boundary_grid_cell: "R10C12" })).toBe(false);
    expect(Check(transportNormalized as never, { action: "abort_scan", reason: "unreadable", page_type: "shop_page" })).toBe(false);
    expect(Check(transportNormalized as never, { action: "logout_account", page_type: "garage_page", reason: "done", grid_cell: "R01C01" })).toBe(false);
    for (const wheel_delta of [-1800, -240, 240, 1800]) {
      expect(Check(transportNormalized as never, { action: "scroll_store", page_type: "shop_page", wheel_delta, reason: "catalog scroll" })).toBe(true);
    }
    for (const wheel_delta of [0, -1801, 1801, -0.5, 0.5]) {
      expect(Check(transportNormalized as never, { action: "scroll_store", page_type: "shop_page", wheel_delta, reason: "catalog scroll" })).toBe(false);
    }
  });

  it("delivers backend audit failures beside native screenshots, never raw OCR", async () => {
    const imagePath = join(await mkdtemp(join(tmpdir(), "arsenal-evidence-")), "frame.png");
    await writeFile(imagePath, Buffer.from("test screenshot"));
    const oldFetch = globalThis.fetch;
    const evidence = [{ product_title: "新商品", price_text: "$9.99", disposition: "requires_detail" }];
    try {
      const registered: Array<{ name: string; execute: (id: string, params: unknown) => Promise<{ content: Array<{ type: string; text?: string }>; details: unknown }> }> = [];
      plugin.register({
        pluginConfig: {},
        registerTool: (factory: (ctx: unknown) => never) => registered.push(factory({ api: {}, config: {}, toolContext: {} })),
      } as never);
      const tool = registered.find((candidate) => candidate.name === ARSENAL_CATALOG_TOOL_NAME)!;
      for (const outcome of [
        { ok: true, status: "observed", unresolved_backend_usd_ledger: evidence },
        { ok: true, status: "existing_product_observed", action: "coordinate_click", terminal: false, executed: false, skipped_click: true, recovery_hint: "Known product; no click occurred. Continue shop scanning, not recording or closing a detail." },
        { ok: true, status: "existing_product_already_recorded", action: "coordinate_click", terminal: false, executed: false, skipped_click: true, recovery_hint: "Already recorded; same shop frame. Continue scanning or category_complete." },
        { ok: false, status: "backend_ledger_unresolved", terminal: false, executed: false, reason: "unrecorded USD card", recovery_hint: "Inspect the current card and finish its detail before scrolling" },
        { ok: true, status: "product_recorded_declaration_mismatch", recorded: true, terminal: false, reason: "Declared 钢铁捕食者 $6.99; saved model detail 进阶战令 $6.99", recovery_hint: "Recording succeeded; close the detail, re-read the shop, and continue this turn without reopening the same recorded card" },
      ]) {
        globalThis.fetch = vi.fn(async () => response(200, { ok: outcome.ok, result: {
          ...outcome, capture: { ocr_text: "must not reach model" },
          _openclaw_tool_result_bridge: { text_payload: { ok: true, scan_progress: { current_category: "discount" } }, images: [{ path: imagePath }] },
        } })) as typeof fetch;
        const request = outcome.status.startsWith("existing_product")
          ? { action: "coordinate_click", page_type: "shop_page", grid_cell: "R05C10", reason: "same-frame USD card" }
          : { action: "waiting", page_type: "shop_page", reason: "test" };
        const result = await tool.execute("evidence-test", request);
        const text = JSON.parse(result.content[0].text!);
        expect(text).toMatchObject(outcome);
        expect(text).toHaveProperty("scan_progress");
        expect(text).not.toHaveProperty("capture");
        expect(result.content[1].type).toBe("image");
        expect(result.details).toEqual(text);
      }
    } finally { globalThis.fetch = oldFetch; }
  });

  it("preserves clean and grid image roles immediately beside their native image bytes", async () => {
    const dir = await mkdtemp(join(tmpdir(), "arsenal-image-roles-"));
    const clean = join(dir, "clean.png");
    const grid = join(dir, "grid.png");
    await writeFile(clean, Buffer.from("clean evidence"));
    await writeFile(grid, Buffer.from("grid evidence"));
    const oldFetch = globalThis.fetch;
    try {
      globalThis.fetch = vi.fn(async () => response(200, { ok: true, result: {
        status: "observed", _openclaw_tool_result_bridge: {
          text_payload: { status: "observed" }, images: [
            { path: clean, role: "visual_judgment", label: "visual_judgment" },
            { path: grid, role: "grid_cell_selection", label: "grid_cell_selection" },
          ],
        },
      } })) as typeof fetch;
      const registered: Array<{ name: string; execute: (id: string, params: unknown) => Promise<{ content: Array<{ type: string; text?: string; data?: string }> }> }> = [];
      plugin.register({ pluginConfig: {}, registerTool: (factory: (ctx: unknown) => never) => registered.push(factory({ api: {}, config: {}, toolContext: {} })) } as never);
      const tool = registered.find((candidate) => candidate.name === ARSENAL_CATALOG_TOOL_NAME)!;
      const result = await tool.execute("roles", { action: "waiting", page_type: "shop_page", reason: "refresh" });
      expect(result.content.map((item) => item.type)).toEqual(["text", "text", "image", "text", "image"]);
      expect(JSON.parse(result.content[1].text!)).toEqual({ image_index: 1, role: "visual_judgment" });
      expect(result.content[2].data).toBe(Buffer.from("clean evidence").toString("base64"));
      expect(JSON.parse(result.content[3].text!)).toEqual({ image_index: 2, role: "grid_cell_selection" });
      expect(result.content[4].data).toBe(Buffer.from("grid evidence").toString("base64"));
    } finally {
      globalThis.fetch = oldFetch;
    }
  });

  it("accepts the existing empty production config", () => {
    expect((configSchema as unknown as { additionalProperties: boolean }).additionalProperties).toBe(false);
    expect(resolveRechargeConfig({}).alyxActionUrl).toBe("http://127.0.0.1:18910/internal/qqma-recharge-action");
    expect(resolveRechargeConfig({}).arsenalCatalogActionUrl).toBe("http://127.0.0.1:18910/internal/arsenal-catalog-action");
    expect(resolveRechargeConfig({}).recordingProductUrl).toBe("http://127.0.0.1:18910/internal/recording-product");
    expect(resolveRechargeConfig({}).logoutTimeoutMs).toBe(DEFAULT_LOGOUT_TIMEOUT_MS);
  });

  it("returns a clear error for invalid required config", () => {
    expect(() => resolveRechargeConfig({ alyxActionUrl: "  " })).toThrow("qqma_recharge_action_missing_action_url");
    expect(() => resolveRechargeConfig({ timeoutMs: 0 })).toThrow("qqma_recharge_action_invalid_timeout_ms");
    expect(() => resolveRechargeConfig({ logoutTimeoutMs: 0 })).toThrow("qqma_recharge_action_invalid_logout_timeout_ms");
  });

  it("records arsenal product facts through the recording endpoint", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { ok: true, recorded: true, run_id: "run-1" } }));
    const result = await runRecordingProductTool({
      product_title: "测试礼包",
      labels: ["限时"],
      contents: ["500金币", "1天高级账号"],
      price_text: "US$5.99",
      recording_structure: "single_product",
      layout_evidence: ordinaryLayout("测试礼包", "US$5.99"),
      remaining_delist_time: "23h",
      reason: "current detail confirms USD price",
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
        page_type: "product_detail_page",
        product_title: "测试礼包",
        labels: ["限时"],
        contents: ["500金币"],
        price_text: "US$5.99",
        recording_structure: "single_product",
        layout_evidence: ordinaryLayout("测试礼包", "US$5.99"),
        remaining_delist_time: "23h",
        reason: "current detail confirms USD price",
      });

      const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
      expect(calls).toHaveLength(1);
      expect(calls[0][0]).toBe("http://127.0.0.1:18910/internal/recording-product");
      expect(JSON.parse(String(calls[0][1].body))).toMatchObject({
        product_title: "测试礼包",
        price_text: "US$5.99",
      });
      expect(JSON.parse(String(calls[0][1].body))).not.toHaveProperty("run_id");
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
    const result = await runRecordingProductTool({ product_title: "wrong" }, {}, { fetchImpl });
    expect(result).toMatchObject({ ok: false, reason: "recording_product_must_match_latest_detail" });
  });

  it("executes arsenal catalog actions through the independent catalog endpoint", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { ok: true, status: "observed" } }));
    const result = await runArsenalCatalogTool("scroll_store", { page_type: "shop_page", wheel_delta: -1800, reason: "the category continues below the current viewport" }, {}, { fetchImpl });
    expect(result).toEqual({ ok: true, status: "observed" });
    const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls[0][0]).toBe("http://127.0.0.1:18910/internal/arsenal-catalog-action");
    expect(JSON.parse(String(calls[0][1].body))).toEqual({ action: "scroll_store", page_type: "shop_page", wheel_delta: -1800, reason: "the category continues below the current viewport" });
  });

  it("returns HTTP 200 Arsenal blockers as structured same-turn feedback", async () => {
    const fetchImpl = vi.fn(async () => response(200, {
      ok: false,
      result: { ok: false, status: "bottom_product_card_requires_scroll", required_action: "scroll_store" },
    }));
    const result = await runArsenalCatalogTool("coordinate_click", { page_type: "shop_page", grid_cell: "R16C06", reason: "bottom card" }, {}, { fetchImpl });
    expect(result).toEqual({ ok: false, status: "bottom_product_card_requires_scroll", required_action: "scroll_store" });
  });
});

describe("qqma recharge client", () => {
  it.each(["caller", "local"])("identifies %s cancellation without replay or private payload logging", async (origin) => {
    const caller = new AbortController();
    const local = new AbortController();
    const abortError = new DOMException("private abort reason", "TimeoutError");
    const timeoutSpy = vi.spyOn(AbortSignal, "timeout").mockReturnValue(local.signal);
    const logs = vi.spyOn(console, "info").mockImplementation(() => {});
    const fetchImpl = vi.fn(async (_url, init) => {
      (origin === "caller" ? caller : local).abort(abortError);
      init?.signal?.throwIfAborted();
      return response(200, {});
    });
    try {
      await expect(runRechargeTool("waiting", { page_type: "shop_page", reason: "private order data" }, {},
        { signal: caller.signal, fetchImpl, toolCallId: "call-test" })).rejects.toBe(abortError);
      expect(fetchImpl).toHaveBeenCalledTimes(1);
      const emitted = logs.mock.calls.map(([line]) => JSON.parse(String(line)));
      expect(emitted.at(-1)).toMatchObject({ phase: "failed", timeout_ms: 120_000,
        caller_aborted: origin === "caller", local_timeout_aborted: origin === "local",
        tool_call_id: "call-test", error_name: "TimeoutError" });
      expect(JSON.stringify(emitted)).not.toContain("private");
    } finally { logs.mockRestore(); timeoutSpy.mockRestore(); }
  });

  it("budgets the complete shared action and capture response in both workflows", async () => {
    const resolved = resolveRechargeConfig();
    expect(DEFAULT_TIMEOUT_MS).toBe(120_000);
    expect(DEFAULT_LOGOUT_TIMEOUT_MS).toBe(210_000);
    expect(configSchema.properties.timeoutMs.default).toBe(DEFAULT_TIMEOUT_MS);
    expect(configSchema.properties.logoutTimeoutMs.default).toBe(DEFAULT_LOGOUT_TIMEOUT_MS);
    const timeoutSpy = vi.spyOn(AbortSignal, "timeout");
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { ok: true } }));
    try {
      const payload = { page_type: "shop_page" as const, grid_cell: "R01C01", reason: "visible control" };
      await runRechargeTool("coordinate_click", payload, {}, { fetchImpl });
      await runArsenalCatalogTool("coordinate_click", payload, {}, { fetchImpl });
      expect(timeoutSpy.mock.calls.map(([ms]) => ms)).toEqual([120_000, 120_000]);
      expect(timeoutMsForRechargeAction("logout_account", resolved)).toBe(210_000);
      expect(fetchImpl).toHaveBeenCalledTimes(2); // No transport replay.
    } finally {
      timeoutSpy.mockRestore();
    }
  });

  it("does not perform network access in dry-run mode", async () => {
    const fetchImpl = vi.fn();
    const result = await runRechargeTool("waiting", { page_type: "shop_page", reason: "test" }, { dryRun: true }, { fetchImpl });
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(result).toMatchObject({ ok: true, dry_run: true, action: "waiting" });
  });

  it("returns the AlyxInteractionRuntime result for a successful HTTP response", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    const result = await runRechargeTool("scroll_store", { page_type: "shop_page", wheel_delta: -3, reason: "continue shop scan" }, {}, { fetchImpl });
    expect(result).toEqual({ status: "store_page_action_executed" });
    const calls = fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>;
    const requestInit = calls[0][1];
    expect(JSON.parse(String(requestInit.body))).toEqual({ action: "scroll_store", page_type: "shop_page", wheel_delta: -3, reason: "continue shop scan" });
  });

  it("uses the logout action timeout for logout_account", async () => {
    const resolved = resolveRechargeConfig({ timeoutMs: 30_000, logoutTimeoutMs: 130_000 });
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    await runRechargeTool("logout_account", { page_type: "garage_page", reason: "logout verified" }, { timeoutMs: 30_000, logoutTimeoutMs: 130_000 }, { fetchImpl });
    expect(timeoutMsForRechargeAction("logout_account", resolved)).toBe(130_000);
  });

  it("keeps the normal action timeout for non-logout actions", async () => {
    const resolved = resolveRechargeConfig({ timeoutMs: 30_000, logoutTimeoutMs: 130_000 });
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "store_page_action_executed" } }));
    await runRechargeTool("coordinate_click", { page_type: "shop_page", grid_cell: "R01C01", reason: "current-frame control" }, { timeoutMs: 30_000, logoutTimeoutMs: 130_000 }, { fetchImpl });
    expect(timeoutMsForRechargeAction("coordinate_click", resolved)).toBe(30_000);
  });

  it("preserves old pass-through duplicate-order behavior", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: true, result: { status: "waiting" } }));
    const legacyTransportPayload = { metadata_json: "{\"order_id\":\"A\"}" } as never;
    await runRechargeTool("waiting", legacyTransportPayload, {}, { fetchImpl });
    await runRechargeTool("waiting", legacyTransportPayload, {}, { fetchImpl });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("fails on non-2xx responses", async () => {
    const fetchImpl = vi.fn(async () => response(500, { ok: false, error: "backend_down" }));
    await expect(runRechargeTool("waiting", { page_type: "shop_page", reason: "refresh" }, {}, { fetchImpl })).rejects.toThrow("backend_down");
  });

  it("fails on invalid JSON responses", async () => {
    const fetchImpl = vi.fn(async () => ({
      ok: true,
      status: 200,
      json: async () => {
        throw new Error("invalid json");
      },
    } as unknown as Response));
    await expect(runRechargeTool("waiting", { page_type: "shop_page", reason: "refresh" }, {}, { fetchImpl })).rejects.toThrow("qqma_recharge_action_http_200");
  });

  it("fails on business error payloads", async () => {
    const fetchImpl = vi.fn(async () => response(200, { ok: false, error: "order_cancelled_by_operator" }));
    await expect(runRechargeTool("abort_with_report", { report: {}, terminal_status: "aborted", reason: "operator cancelled" }, {}, { fetchImpl })).rejects.toThrow("order_cancelled_by_operator");
  });

  it("returns HTTP 200 recharge blockers as structured same-turn feedback", async () => {
    const fetchImpl = vi.fn(async () => response(200, {
      ok: false,
      result: { ok: false, status: "current_frame_requires_refresh", terminal: false, recovery_hint: "Refresh the current frame before retrying." },
    }));
    const result = await runRechargeTool("waiting", { page_type: "shop_page", reason: "refresh current frame" }, {}, { fetchImpl });
    expect(result).toEqual({ ok: false, status: "current_frame_requires_refresh", terminal: false, recovery_hint: "Refresh the current frame before retrying." });
  });

  it("fails when the request is aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchImpl = vi.fn(async (_url, init) => {
      init?.signal?.throwIfAborted();
      return response(200, { ok: true, result: {} });
    });
    await expect(runRechargeTool("waiting", { page_type: "shop_page", reason: "refresh" }, {}, { signal: controller.signal, fetchImpl })).rejects.toThrow();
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
        ok: false,
        status: "current_frame_requires_refresh",
        terminal: false,
        recovery_hint: "Refresh the current frame before retrying.",
        _openclaw_tool_result_bridge: {
          text_payload: { status: "current_frame_requires_refresh" },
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

      const result = await registeredTool?.execute("call_1", { action: "waiting", page_type: "shop_page", reason: "refresh current frame" });
      expect(result?.content.map((item) => item.type)).toEqual(["text", "image"]);
      expect(result?.content[0]?.text).toContain("\"status\": \"current_frame_requires_refresh\"");
      expect(result?.content[0]?.text).toContain("\"terminal\": false");
      expect(result?.content[0]?.text).not.toContain("\"content\"");
      expect(result?.content.filter((item) => item.type === "image")).toHaveLength(1);
      expect(result?.content[1]).toMatchObject({
        type: "image",
        mimeType: "image/png",
        data: imageBytes.toString("base64"),
      });
      expect(result?.details).toEqual({ status: "current_frame_requires_refresh", ok: false, terminal: false, recovery_hint: "Refresh the current frame before retrying." });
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
