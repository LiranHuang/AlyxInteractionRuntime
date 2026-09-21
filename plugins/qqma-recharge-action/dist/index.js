import { readFile } from "node:fs/promises";
import { extname } from "node:path";
import { defineToolPlugin } from "openclaw/plugin-sdk/tool-plugin";
import { Type } from "typebox";
import { DEFAULT_ARSENAL_CATALOG_ACTION_URL, DEFAULT_LOGOUT_TIMEOUT_MS, DEFAULT_QQAGENT_ACTION_URL, DEFAULT_RECORDING_PRODUCT_URL, DEFAULT_TIMEOUT_MS } from "./config.js";
import { runArsenalCatalogTool, runRechargeTool, runRecordingProductTool } from "./recharge-client.js";
export const PLUGIN_ID = "qqma-recharge-action";
export const TOOL_NAME = "qqma_recharge_action";
export const ARSENAL_CATALOG_TOOL_NAME = "arsenal_catalog_action";
export const TARGET_TYPE_VALUES = [
    "shop_entry", "page_exit", "shop_category", "target_product", "buy_button",
    "authorize_button", "verified_steam_authorization_skip_logout",
];
export const configSchema = Type.Object({
    qqagentActionUrl: Type.Optional(Type.String({ default: DEFAULT_QQAGENT_ACTION_URL })),
    arsenalCatalogActionUrl: Type.Optional(Type.String({ default: DEFAULT_ARSENAL_CATALOG_ACTION_URL })),
    recordingProductUrl: Type.Optional(Type.String({ default: DEFAULT_RECORDING_PRODUCT_URL })),
    timeoutMs: Type.Optional(Type.Number({ minimum: 1, default: DEFAULT_TIMEOUT_MS })),
    logoutTimeoutMs: Type.Optional(Type.Number({ minimum: 1, default: DEFAULT_LOGOUT_TIMEOUT_MS })),
    dryRun: Type.Optional(Type.Boolean({ default: false })),
}, { additionalProperties: false });
const RECHARGE_PAGE_TYPE = Type.Union([
    Type.Literal("garage_page"), Type.Literal("lobby_page"), Type.Literal("login_page"),
    Type.Literal("shop_page"), Type.Literal("product_detail_page"), Type.Literal("task_popup"),
    Type.Literal("news_popup"), Type.Literal("product_popup"), Type.Literal("push_product_page"),
    Type.Literal("payment_page"), Type.Literal("loading_page"),
]);
const REASON = Type.String({ minLength: 1, description: "Same-frame evidence and semantic intent: shop entry/category/product/buy/authorize/page exit." });
const MOVEMENT_COMMON = { page_type: RECHARGE_PAGE_TYPE, reason: REASON };
const COORDINATE_CLICK = Type.Object({ action: Type.Literal("coordinate_click"), ...MOVEMENT_COMMON, grid_cell: Type.String({ minLength: 1, description: "same-frame grid_cell from the latest capture" }) }, { additionalProperties: false });
const WAITING = Type.Object({ action: Type.Literal("waiting"), ...MOVEMENT_COMMON }, { additionalProperties: false });
const LOGOUT = Type.Object({ action: Type.Literal("logout_account"), ...MOVEMENT_COMMON }, { additionalProperties: false });
const SHOP_SCROLL = Type.Object({ action: Type.Literal("scroll_store"), page_type: Type.Literal("shop_page"), wheel_delta: Type.Literal(-1800), reason: REASON }, { additionalProperties: false });
const PAYMENT_SCROLL = Type.Object({ action: Type.Literal("scroll_store"), page_type: Type.Literal("payment_page"), wheel_delta: Type.Number({ minimum: -480, maximum: 480 }), precise_scroll: Type.Optional(Type.Boolean()), reason: REASON }, { additionalProperties: false });
const ABORT = Type.Object({ action: Type.Literal("abort_with_report"), report: Type.Record(Type.String(), Type.Unknown()), terminal_status: Type.String(), reason: REASON }, { additionalProperties: false });
export const ACTION_PARAMETERS = Type.Union([WAITING, COORDINATE_CLICK, SHOP_SCROLL, PAYMENT_SCROLL, LOGOUT, ABORT], { description: "Canonical QQMA recharge action: model supplies only page_type/grid_cell/wheel_delta/precise_scroll/reason; backend binds identity, grid and routing." });
const FAMILY_MEMBER_PARAMETERS = Type.Object({
    title: Type.String({ description: "Exact visible child-product title." }),
    price_text: Type.String({ description: "Exact visible child-product USD price." }),
    contents: Type.Array(Type.String(), { description: "Visible contents for this child product only." }),
    labels: Type.Array(Type.String(), { description: "Visible labels for this child product only." }),
    remaining_delist_time: Type.String({ description: "Visible delist time for this child product, or empty." }),
    screenshot_path: Type.Optional(Type.String({ description: "For paged_next, backend-observed member screenshot path; for all_visible, omit and backend binds the current detail screenshot." })),
}, { additionalProperties: false });
export const RECORDING_PRODUCT_PARAMETERS = Type.Object({
    run_id: Type.String({
        description: "Arsenal catalog update run id from the dispatch.",
    }),
    product_title: Type.String({
        description: "For a single product, the exact latest detail title. For all_visible, use the current detail's series title ending in 系列; do not copy an entry-card title.",
    }),
    labels: Type.Array(Type.String(), {
        description: "Visible labels/tags on the detail page.",
    }),
    contents: Type.Array(Type.String(), {
        description: "Visible product contents/reward lines from the detail page only. Do not put discount labels, remaining-count labels, delist timers, or generic store-item descriptions here. Use an empty array only when no real content lines are visible.",
    }),
    price_text: Type.Optional(Type.String({
        description: "Required for an ordinary product and for paged_next: exact current-detail USD price. Optional/empty for all_visible; child prices belong only in family_members. Gold/non-USD and stale payloads are rejected; paged_next requires an explicit 下一个/上一个 label control.",
    })),
    is_family_product: Type.Boolean({
        description: "True only when the detail page clearly shows a family/series product.",
    }),
    family_display_mode: Type.Optional(Type.Union([Type.Literal("all_visible"), Type.Literal("paged_next")], {
        description: "Family display contract: all_visible means every member/spec/price is already visible and no family control, price, or purchase button may be clicked; paged_next means one member per page and only an explicit 下一个/上一个 control may navigate.",
    })),
    family_members: Type.Array(FAMILY_MEMBER_PARAMETERS, {
        minItems: 1,
        description: "Non-empty exact family members. all_visible requires every visible member title/price here and binds them to the current detail screenshot; paged_next members must exactly match the backend-observed closed traversal.",
    }),
    remaining_delist_time: Type.String({
        description: "Visible remaining delist time, or empty string if none is visible.",
    }),
    source_category: Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "popup", "hot", "discount", "tank", "container"],
        description: "Category where this product was observed.",
    }),
}, {
    additionalProperties: false,
    allOf: [
        {
            if: { required: ["is_family_product", "family_display_mode"], properties: { is_family_product: { const: true }, family_display_mode: { const: "all_visible" } } },
            then: {
                required: ["product_title", "family_members"],
                properties: {
                    product_title: { type: "string", pattern: "系列\\s*$" },
                    family_members: { type: "array", minItems: 1 },
                },
            },
        },
        {
            if: { required: ["is_family_product"], properties: { is_family_product: { const: false } } },
            then: { required: ["price_text"] },
        },
        {
            if: { required: ["family_display_mode"], properties: { family_display_mode: { const: "paged_next" } } },
            then: { required: ["price_text", "family_members"] },
        },
    ],
});
export const ARSENAL_PAGE_TYPE_VALUES = [
    "garage_page",
    "lobby_page",
    "login_page",
    "shop_page",
    "product_detail_page",
    "task_popup",
    "news_popup",
    "product_popup",
    "push_product_page",
    "payment_page",
    "loading_page",
];
const ARSENAL_PAGE_TYPE_PARAMETER = Type.Union([
    Type.Literal("garage_page"),
    Type.Literal("lobby_page"),
    Type.Literal("login_page"),
    Type.Literal("shop_page"),
    Type.Literal("product_detail_page"),
    Type.Literal("task_popup"),
    Type.Literal("news_popup"),
    Type.Literal("product_popup"),
    Type.Literal("push_product_page"),
    Type.Literal("payment_page"),
    Type.Literal("loading_page"),
], {
    description: "QQMA actual page class classified from current_grid_source: garage_page/lobby_page/login_page, shop_page, product_detail_page, task_popup/news_popup/product_popup, push_product_page, payment_page, or loading_page. waiting_for_judgment is a backend-only initial placeholder and must not be sent.",
});
export const ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Object({
    action: Type.String({
        enum: [
            "waiting",
            "coordinate_click",
            "scroll_store",
            "category_complete",
            "recording_product",
            "logout_account",
            "abort_scan",
        ],
        description: "Action for catalog scanning only: move through pages, inspect product cards/details, mark category boundaries, or record the current product detail with recording_product.",
    }),
    page_type: Type.Optional(ARSENAL_PAGE_TYPE_PARAMETER),
    grid_cell: Type.Optional(Type.String({
        description: "Same-frame grid cell id from the latest capture. The backend binds the capture and infers catalog routing from canonical scan state.",
    })),
    family_navigation_direction: Type.Optional(Type.Union([Type.Literal("family_next"), Type.Literal("family_previous")], { description: "Only for coordinate_click on a detail page. Pair the explicit direction with the same-frame grid_cell from the current detail frame; never infer this from reason text." })),
    wheel_delta: Type.Optional(Type.Number({
        const: -1800,
        description: "Canonical catalog scroll delta. Must be exactly -1800.",
    })),
    source_category: Type.Optional(Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "popup", "hot", "discount", "tank", "container"],
        description: "Canonical category fact used only by category_complete or recording_product actions."
    })),
    product_title: Type.Optional(Type.String({
        description: "Visible product card or detail title when available for recording and scan-state facts."
    })),
    visible_product_title: Type.Optional(Type.String({
        description: "Alias for product_title when reading a visible product card.",
    })),
    price_text: Type.Optional(Type.String({
        description: "Visible product card price when present. For recording_product, ordinary and paged_next require the exact current-detail USD price; all_visible may leave top-level price_text empty because child prices belong in family_members. Leave empty for product_card when the card has no price marker, an occluded/partial price, or uncertain USD/gold/free status; those cards must be opened for detail-page USD confirmation. Skip only clear gold/free/non-cash card markers.",
    })),
    labels: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.labels),
    contents: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.contents),
    is_family_product: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.is_family_product),
    family_display_mode: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.family_display_mode),
    family_members: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.family_members),
    remaining_delist_time: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.remaining_delist_time),
    boundary_status: Type.Optional(Type.String({
        enum: ["bottom", "end_of_results", "duplicate_page", "next_category_visible", "bottom_or_repeated_screen", "repeated_screen", "no_new_products", "next_section_single_offer"],
        description: "Optional QQMA boundary evidence for action=category_complete after QQMA visually confirmed the category and scanned forward to bottom/repeated screen/no new products. Use next_section_single_offer only for source_category=优惠/discount when the visible title is 单人优惠, which is outside the discount category.",
    })),
    completed_categories: Type.Optional(Type.Array(Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "hot", "discount", "tank", "container"],
    }))),
    reason: Type.String({
        minLength: 1,
        description: "Required concise explanation of the current screenshot evidence and why QQMA chose this action. Never leave blank.",
    }),
    waiting: Type.Optional(Type.Boolean()),
}, {
    additionalProperties: false,
    allOf: [
        {
            if: { properties: { action: { const: "coordinate_click" } } },
            then: Type.Object({
                action: Type.Literal("coordinate_click"),
                page_type: ARSENAL_PAGE_TYPE_PARAMETER,
                grid_cell: Type.String(),
                family_navigation_direction: Type.Optional(Type.Union([Type.Literal("family_next"), Type.Literal("family_previous")])),
                product_title: Type.Optional(Type.String()),
                visible_product_title: Type.Optional(Type.String()),
                price_text: Type.Optional(Type.String()),
                labels: Type.Optional(Type.Array(Type.String())),
                contents: Type.Optional(Type.Array(Type.String())),
                remaining_delist_time: Type.Optional(Type.String()),
                reason: Type.String({ minLength: 1 }),
            }, { additionalProperties: false }),
        },
        {
            if: { properties: { action: { const: "scroll_store" } } },
            then: Type.Object({
                action: Type.Literal("scroll_store"),
                page_type: Type.Literal("shop_page"),
                wheel_delta: Type.Number({ const: -1800 }),
                reason: Type.String({ minLength: 1 }),
            }, { additionalProperties: false }),
        },
        {
            if: { properties: { action: { const: "waiting" } } },
            then: Type.Object({
                action: Type.Literal("waiting"),
                page_type: ARSENAL_PAGE_TYPE_PARAMETER,
                reason: Type.String({ minLength: 1 }),
            }, { additionalProperties: false }),
        },
        {
            if: { properties: { action: { const: "category_complete" } } },
            then: Type.Object({
                action: Type.Literal("category_complete"),
                source_category: Type.String({ minLength: 1 }),
                boundary_status: Type.String({ enum: ["bottom", "end_of_results", "duplicate_page", "next_category_visible", "bottom_or_repeated_screen", "repeated_screen", "no_new_products", "next_section_single_offer"] }),
                reason: Type.String({ minLength: 1 }),
            }, { additionalProperties: false }),
        },
    ],
});
function jsonObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}
function bridgeTextPayload(result) {
    const bridge = jsonObject(result._openclaw_tool_result_bridge);
    const textPayload = jsonObject(bridge?.text_payload);
    if (textPayload)
        return textPayload;
    return result;
}
function bridgeImages(result) {
    const bridge = jsonObject(result._openclaw_tool_result_bridge);
    const images = Array.isArray(bridge?.images) ? bridge.images : [];
    const out = [];
    for (const image of images) {
        const item = jsonObject(image);
        const path = String(item?.path ?? "").trim();
        if (item && path)
            out.push(item);
    }
    return out;
}
function imageMimeType(path) {
    const suffix = extname(path).toLowerCase();
    if (suffix === ".jpg" || suffix === ".jpeg")
        return "image/jpeg";
    if (suffix === ".webp")
        return "image/webp";
    if (suffix === ".gif")
        return "image/gif";
    return "image/png";
}
function payloadTextResult(payload) {
    return {
        content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
        details: payload,
    };
}
async function buildRechargeToolResult(result) {
    const images = bridgeImages(result);
    if (!images.length)
        return payloadTextResult(bridgeTextPayload(result));
    const content = [];
    for (const [index, image] of images.entries()) {
        const imagePath = String(image.path ?? "").trim();
        if (index === 0) {
            content.push({ type: "text", text: JSON.stringify(bridgeTextPayload(result), null, 2) });
        }
        const imageBytes = await readFile(imagePath);
        content.push({
            type: "image",
            data: imageBytes.toString("base64"),
            mimeType: imageMimeType(imagePath),
        });
    }
    return { content, details: bridgeTextPayload(result) };
}
export default defineToolPlugin({
    id: PLUGIN_ID,
    name: "QQMA Recharge Action",
    description: "Real internal recharge action tool for QQMA main-control sessions.",
    configSchema,
    tools: (tool) => [
        tool({
            name: TOOL_NAME,
            label: "QQMA Recharge Action",
            description: "Execute exactly one bounded QQAgent recharge action and return the fresh screenshot/result JSON for the next in-session decision.",
            parameters: ACTION_PARAMETERS,
            optional: true,
            factory: ({ config }) => {
                return {
                    name: TOOL_NAME,
                    label: "QQMA Recharge Action",
                    description: "Execute exactly one bounded QQAgent recharge action and return the fresh screenshot/result JSON for the next in-session decision.",
                    parameters: ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        const result = await runRechargeTool(action, payload, config, {
                            signal,
                        });
                        const toolResult = await buildRechargeToolResult(result);
                        return {
                            ...toolResult,
                            terminate: Boolean(result.terminal),
                        };
                    },
                };
            },
        }),
        tool({
            name: ARSENAL_CATALOG_TOOL_NAME,
            label: "Arsenal Catalog Action",
            description: "Execute one bounded WOTB arsenal catalog scan action and return a fresh screenshot for catalog enumeration.",
            parameters: ARSENAL_CATALOG_ACTION_PARAMETERS,
            optional: true,
            factory: ({ config }) => {
                return {
                    name: ARSENAL_CATALOG_TOOL_NAME,
                    label: "Arsenal Catalog Action",
                    description: "Execute one bounded WOTB arsenal catalog scan action and return a fresh screenshot for catalog enumeration.",
                    parameters: ARSENAL_CATALOG_ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        if (action === "recording_product") {
                            const result = await runRecordingProductTool(payload, config, { signal });
                            const toolResult = await buildRechargeToolResult(result);
                            return {
                                ...toolResult,
                                terminate: Boolean(result.terminal),
                            };
                        }
                        const result = await runArsenalCatalogTool(action, payload, config, { signal });
                        const toolResult = await buildRechargeToolResult(result);
                        return {
                            ...toolResult,
                            terminate: Boolean(result.terminal),
                        };
                    },
                };
            },
        }),
    ],
});
//# sourceMappingURL=index.js.map