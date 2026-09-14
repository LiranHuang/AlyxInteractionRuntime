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
    "shop_entry",
    "page_exit",
    "shop_category",
    "target_product",
    "buy_button",
    "authorize_button",
    "verified_steam_authorization_skip_logout",
];
const TARGET_TYPE_PARAMETER = Type.Union([
    Type.Literal("shop_entry"),
    Type.Literal("page_exit"),
    Type.Literal("shop_category"),
    Type.Literal("target_product"),
    Type.Literal("buy_button"),
    Type.Literal("authorize_button"),
    Type.Literal("verified_steam_authorization_skip_logout"),
], {
    description: "QQMA main-control target_type enum: shop_entry is only the right-top green cart, not popup CTA; page_exit is the same-frame visible in-game upper-left X/back control on activity/carousel/promo/detail pages; shop_category, target_product, buy_button, authorize_button, verified_steam_authorization_skip_logout.",
});
export const configSchema = Type.Object({
    qqagentActionUrl: Type.Optional(Type.String({ default: DEFAULT_QQAGENT_ACTION_URL })),
    arsenalCatalogActionUrl: Type.Optional(Type.String({ default: DEFAULT_ARSENAL_CATALOG_ACTION_URL })),
    recordingProductUrl: Type.Optional(Type.String({ default: DEFAULT_RECORDING_PRODUCT_URL })),
    timeoutMs: Type.Optional(Type.Number({ minimum: 1, default: DEFAULT_TIMEOUT_MS })),
    logoutTimeoutMs: Type.Optional(Type.Number({ minimum: 1, default: DEFAULT_LOGOUT_TIMEOUT_MS })),
    dryRun: Type.Optional(Type.Boolean({ default: false })),
}, { additionalProperties: false });
export const ACTION_PARAMETERS = Type.Object({
    action: Type.String({
        enum: [
            "waiting",
            "coordinate_click",
            "scroll_store",
            "logout_account",
            "finalize_purchase_success",
            "abort_with_report",
        ],
        description: "Action to execute. Use coordinate_click with target_type=page_exit for the current page's visible upper-left X/back control; use same-frame grid_cell targets such as shop entry/category/product/buy/authorize.",
    }),
    task_id: Type.Optional(Type.String({
        description: "Exact recharge task id from the current QQMA dispatch. Forwarded to QQAgent so the action cannot drift to another active order.",
    })),
    source_order_id: Type.Optional(Type.String({
        description: "Exact source order id from the current QQMA dispatch. Forwarded to QQAgent for order-scoped action routing.",
    })),
    order_id: Type.Optional(Type.String({
        description: "Exact order id from the current QQMA dispatch. Forwarded to QQAgent for order-scoped action routing.",
    })),
    schema_version: Type.Optional(Type.String({
        description: "Recharge action schema version forwarded unchanged to QQAgent.",
    })),
    page_type: Type.Optional(Type.String()),
    relative_point: Type.Optional(Type.Array(Type.Number(), { minItems: 2, maxItems: 2 })),
    grid_json: Type.Optional(Type.String()),
    visual_grid_json: Type.Optional(Type.String()),
    grid_cell: Type.Optional(Type.String({
        description: "Same-frame grid cell id. Use RxxCyy for full-cell center, or RxxCyy:1..4 for quarter-cell center: 1=top-left, 2=top-right, 3=bottom-left, 4=bottom-right.",
    })),
    wheel_delta: Type.Optional(Type.Number({
        description: "scroll_store wheel delta. On shop_page use exactly -1800; on payment_page use default -480 and abs(wheel_delta)<=480.",
    })),
    product_name: Type.Optional(Type.String()),
    variant_label: Type.Optional(Type.String()),
    price_text: Type.Optional(Type.String()),
    target_type: Type.Optional(TARGET_TYPE_PARAMETER),
    metadata_json: Type.Optional(Type.String()),
    precise_scroll: Type.Optional(Type.Boolean()),
    reason: Type.Optional(Type.String()),
    waiting: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
const FAMILY_MEMBER_PARAMETERS = Type.Object({
    title: Type.String({ description: "Exact visible child-product title." }),
    price_text: Type.String({ description: "Exact visible child-product USD price." }),
    contents: Type.Array(Type.String(), { description: "Visible contents for this child product only." }),
    labels: Type.Array(Type.String(), { description: "Visible labels for this child product only." }),
    remaining_delist_time: Type.String({ description: "Visible delist time for this child product, or empty." }),
    screenshot_path: Type.String({ description: "Backend-bound evidence screenshot path returned by family traversal; copy it unchanged." }),
}, { additionalProperties: false });
export const RECORDING_PRODUCT_PARAMETERS = Type.Object({
    run_id: Type.String({
        description: "Arsenal catalog update run id from the dispatch.",
    }),
    product_title: Type.String({
        description: "For a single product, the exact latest detail title. For a family, the outer entry-card family title from awaiting_product_recording. Never reuse a previous payload.",
    }),
    labels: Type.Array(Type.String(), {
        description: "Visible labels/tags on the detail page.",
    }),
    contents: Type.Array(Type.String(), {
        description: "Visible product contents/reward lines from the detail page only. Do not put discount labels, remaining-count labels, delist timers, or generic store-item descriptions here. Use an empty array only when no real content lines are visible.",
    }),
    price_text: Type.String({
        description: "For a single product, the latest detail USD price. For a family, the outer entry-card price from awaiting_product_recording. Gold/non-USD and stale payloads are rejected; traverse a visible family control before recording.",
    }),
    is_family_product: Type.Boolean({
        description: "True only when the detail page clearly shows a family/series product.",
    }),
    family_members: Type.Array(FAMILY_MEMBER_PARAMETERS, {
        description: "Exact backend-observed closed-loop child list; required when is_family_product is true. Never invent, omit, duplicate, or edit members.",
    }),
    remaining_delist_time: Type.String({
        description: "Visible remaining delist time, or empty string if none is visible.",
    }),
    source_category: Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "popup", "hot", "discount", "tank", "container"],
        description: "Category where this product was observed.",
    }),
}, { additionalProperties: false });
const ARSENAL_CATALOG_TARGET_TYPE_PARAMETER = Type.Union([
    Type.Literal("shop_entry"),
    Type.Literal("page_exit"),
    Type.Literal("confirm_button"),
    Type.Literal("shop_category"),
    Type.Literal("category_start_reset"),
    Type.Literal("product_card"),
    Type.Literal("family_next"),
    Type.Literal("family_previous"),
    Type.Literal("back_button"),
    Type.Literal("logout_button"),
], {
    description: "Catalog scan target type. category_start_reset is valid only with scroll_store: the backend first checks the current stable frame and skips scrolling when the central category title is already visible; otherwise it moves toward the start until verified. family_next/family_previous are the only navigation allowed while traversing one family detail; page_exit is the visible dynamic upper-left X/back control elsewhere.",
});
export const FAMILY_NAVIGATION_REQUIRED_FIELDS = [
    "product_title",
    "price_text",
    "labels",
    "contents",
    "remaining_delist_time",
    "source_category",
];
const FAMILY_NAVIGATION_REQUIRED_SCHEMA = {
    if: {
        properties: {
            action: { const: "coordinate_click" },
            target_type: { enum: ["family_next", "family_previous"] },
        },
        required: ["action", "target_type"],
    },
    then: {
        required: [...FAMILY_NAVIGATION_REQUIRED_FIELDS],
    },
};
export const ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Object({
    action: Type.String({
        enum: [
            "waiting",
            "close_page",
            "coordinate_click",
            "scroll_store",
            "back_to_shop",
            "category_complete",
            "recording_product",
            "logout_account",
            "abort_scan",
        ],
        description: "Action for catalog scanning only: move through pages, inspect product cards/details, mark category boundaries, or record the current product detail with recording_product.",
    }),
    run_id: Type.Optional(Type.String({
        description: "Catalog update run id. Omit only when the QQAgent server has one active catalog update run.",
    })),
    page_type: Type.Optional(Type.String()),
    grid_json: Type.Optional(Type.String({
        description: "Exact same-frame Windows grid_json path returned by the latest arsenal_catalog_action result. Copy verbatim; never translate it to /mnt/... or reuse an older frame.",
    })),
    visual_grid_json: Type.Optional(Type.String({
        description: "Alias for grid_json; use only the exact latest same-frame Windows path without translating or reusing it.",
    })),
    grid_cell: Type.Optional(Type.String({
        description: "Same-frame grid cell id from current_grid_source. For shop_category, choose the visible left-rail category button cell for source_category.",
    })),
    wheel_delta: Type.Optional(Type.Number({
        description: "Catalog forward scan always executes -1800. With target_type=category_start_reset, the backend first checks the current stable frame; it executes +1800 only when the expected central title is absent, otherwise it verifies the start without scrolling.",
    })),
    target_type: Type.Optional(ARSENAL_CATALOG_TARGET_TYPE_PARAMETER),
    source_category: Type.Optional(Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "popup", "hot", "discount", "tank", "container"],
        description: "Current or target catalog category. For target_type=shop_category, this is the category QQMA is switching to.",
    })),
    product_title: Type.Optional(Type.String({
        description: "Visible product card title when available. For product_card, click cards with a visible USD price or with no/occluded/uncertain price marker so the detail page can confirm USD.",
    })),
    visible_product_title: Type.Optional(Type.String({
        description: "Alias for product_title when reading a visible product card.",
    })),
    price_text: Type.Optional(Type.String({
        description: "Visible product card price when present. For recording_product, the exact visible USD price from the latest opened detail page is required. Leave empty for product_card when the card has no price marker, an occluded/partial price, or uncertain USD/gold/free status; those cards must be opened for detail-page USD confirmation. Skip only clear gold/free/non-cash card markers.",
    })),
    labels: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.labels),
    contents: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.contents),
    is_family_product: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.is_family_product),
    family_members: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.family_members),
    remaining_delist_time: Type.Optional(RECORDING_PRODUCT_PARAMETERS.properties.remaining_delist_time),
    boundary_status: Type.Optional(Type.String({
        enum: ["bottom", "bottom_or_repeated_screen", "repeated_screen", "no_new_products", "next_section_single_offer"],
        description: "Optional QQMA boundary evidence for action=category_complete after that category reached category_start_verified and forward scanning reached bottom/repeated screen/no new products. Use next_section_single_offer only for source_category=优惠/discount when the visible title is 单人优惠, which is outside the discount category.",
    })),
    completed_categories: Type.Optional(Type.Array(Type.String({
        enum: ["当红爆款", "优惠", "坦克", "集装箱", "hot", "discount", "tank", "container"],
    }))),
    reason: Type.Optional(Type.String()),
    waiting: Type.Optional(Type.Boolean()),
}, {
    additionalProperties: false,
    allOf: [FAMILY_NAVIGATION_REQUIRED_SCHEMA],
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