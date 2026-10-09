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
// These generic movement branches are the sole public definitions for both
// Arsenal and recharge. Business-specific actions extend them below.
const ARSENAL_PAGE_TYPE_PARAMETER = Type.Union([
    Type.Literal("garage_page"), Type.Literal("lobby_page"), Type.Literal("login_page"),
    Type.Literal("shop_page"), Type.Literal("product_detail_page"), Type.Literal("task_popup"),
    Type.Literal("news_popup"), Type.Literal("product_popup"), Type.Literal("push_product_page"),
    Type.Literal("payment_page"), Type.Literal("loading_page"),
], {
    description: "QQMA actual page class classified from current_grid_source: garage_page/lobby_page/login_page, shop_page, product_detail_page, task_popup/news_popup/product_popup, push_product_page, payment_page, or loading_page. waiting_for_judgment is a backend-only initial placeholder and must not be sent.",
});
const ARSENAL_ACTION_REASON = Type.String({ minLength: 1, description: "Concise current-frame evidence for this action." });
const ARSENAL_GRID_CELL_DESCRIPTION = "Choose a same-frame grid_cell from the newest grid_cell_selection image. The dark gutters outside the screenshot are coordinate guides, not UI. Row headers R01... run down the side; column headers C01... run across the top. First locate a point INSIDE the visible control, trace its enclosing horizontal and vertical grid boundaries to those headers, then combine the row and column (R03 + C02 => R03C02). Do NOT count the gutters as cells or choose the nearest header. A control just above a horizontal line belongs to the row ABOVE that line. Bare RxxCyy clicks the CENTER OF THE WHOLE CELL, not the control center. Optional :1/:2/:3/:4 clicks the center of its top-left/top-right/bottom-left/bottom-right quarter. Choose the cell or quarter whose actual click point lies inside the control; use a quarter for an edge/corner control when the whole-cell center misses it. The backend maps cells to the original screenshot coordinates; never add gutter offsets or submit image pixel coordinates. These rules apply to all controls and page types. Re-read the current frame; never memorize a close-button cell. An unchanged page after a click means that point failed: refresh does not erase that failed point or reset its retry budget. Re-locate before a corrected retry; do not resubmit the same failed point on unchanged geometry. If the control cannot be located confidently, refresh with waiting or try another visible safe route; do not guess or treat uncertainty or a nonterminal rejection as task termination.";
const ARSENAL_GRID_CELL = Type.String({ pattern: "^[Rr]\\d{1,2}[Cc]\\d{1,2}(?::[1-4])?$", description: ARSENAL_GRID_CELL_DESCRIPTION });
export const ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS = Type.Object({ action: Type.Literal("coordinate_click"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, grid_cell: ARSENAL_GRID_CELL, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
export const ARSENAL_COMMON_WAITING_PARAMETERS = Type.Object({ action: Type.Literal("waiting"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
export const ARSENAL_COMMON_LOGOUT_PARAMETERS = Type.Object({ action: Type.Literal("logout_account"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const ARSENAL_SHOP_SCROLL_DELTA = Type.Union([
    Type.Integer({ minimum: -1800, maximum: -1 }),
    Type.Integer({ minimum: 1, maximum: 1800 }),
], {
    description: "Bounded non-zero shop scroll. Use -1800 for normal forward catalog scanning. Use a small positive reverse scroll only to reveal a clipped title or recover the current card association; the model owns direction from the newest frame.",
});
export const ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS = Type.Object({ action: Type.Literal("scroll_store"), page_type: Type.Literal("shop_page"), wheel_delta: ARSENAL_SHOP_SCROLL_DELTA, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const PAYMENT_SCROLL_DELTA = Type.Union([
    Type.Integer({ minimum: -480, maximum: -1 }),
    Type.Integer({ minimum: 1, maximum: 480 }),
], { description: "Bounded non-zero payment scroll for controlled authorization-page recovery." });
const PAYMENT_SCROLL = Type.Object({ action: Type.Literal("scroll_store"), page_type: Type.Literal("payment_page"), wheel_delta: PAYMENT_SCROLL_DELTA, precise_scroll: Type.Optional(Type.Boolean()), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const ABORT = Type.Object({ action: Type.Literal("abort_with_report"), report: Type.Record(Type.String(), Type.Unknown()), terminal_status: Type.String(), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const CLOSED_RECHARGE_ACTION_PARAMETERS = Type.Union([ARSENAL_COMMON_WAITING_PARAMETERS, ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS, ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS, PAYMENT_SCROLL, ARSENAL_COMMON_LOGOUT_PARAMETERS, ABORT]);
// Keep per-action fields closed through the same provider projection as catalog actions.
export const ACTION_PARAMETERS = Type.Object({
    action: Type.String({ enum: ["waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report"] }),
    reason: ARSENAL_ACTION_REASON,
}, {
    additionalProperties: true,
    allOf: [CLOSED_RECHARGE_ACTION_PARAMETERS],
    description: "Canonical QQMA recharge action: each closed action owns only its specified fields; backend binds identity, grid and routing.",
});
// All recording branches share the same evidence standard for reward names.
const PRODUCT_CONTENTS = Type.Optional(Type.Array(Type.String(), {
    description: "Record contents item by item from the current product/member detail: include every readable reward name in its package-content area or explicit written reward list. A readable name without a displayed quantity is still a recordable item: copy the name alone, never invent a count. Keep these named items even when other rewards are unlabeled. Copy each displayed quantity exactly, checking its digits against that same item's text before submitting; do not calculate totals from partial daily rewards, round numbers or borrow quantities from adjacent items. An unlabeled icon and its count do not establish an item name: omit that item, not the whole contents list. Do not infer rewards from appearance, memory, general benefit claims, the product title or another member. A written list explicitly naming this product's rewards and quantities is evidence, not a general benefit claim. You may inspect a visible safe information control for missing labels. Use an empty array only when no reward names are readable; unknown items do not terminate the scan. Do not include discounts, remaining-count labels or delist timers.",
}));
const REMAINING_DELIST_TIME = Type.String({
    description: "Required remaining time until this product/member leaves the shop, read from its current detail screenshot (for example 2天5时 or 5时). Copy the visible days/hours/minutes without rounding to whole days. If no delist countdown is visible, submit the empty string as an unknown placeholder for a later scan; never omit the field or invent a duration. Do not confuse purchase limits, reward quantities, or daily claim intervals with the delist timer. The backend anchors any visible countdown to this observation time; push products still use their fixed five-day lifetime.",
});
const FAMILY_MEMBER_PARAMETERS = Type.Object({
    title: Type.String({ description: "Visible member title. For quantity selectors, combine the detail's shared product name with that selector's exact quantity (for example, Brennos集装箱 x3); never reuse the selected x1 title for every member." }),
    price_text: Type.String({ pattern: "\\$", description: "Exact visible child-product USD price." }),
    contents: PRODUCT_CONTENTS,
    labels: Type.Optional(Type.Array(Type.String(), { description: "Visible labels for this child product only." })),
    remaining_delist_time: REMAINING_DELIST_TIME,
}, { additionalProperties: false });
const USD_PRICE = Type.String({ pattern: "\\$", description: "Exact visible USD price." });
const ALL_VISIBLE_PARENT_PRICE = Type.Literal("", { description: "Omit this parent price, or use empty string; member prices belong in family_members." });
const DETAIL_FACTS = {
    product_title: Type.String({
        minLength: 1,
        description: "Exact current-detail title; never copy an entry-card title.",
    }),
    labels: Type.Optional(Type.Array(Type.String(), {
        description: "Visible labels/tags on the detail page.",
    })),
    contents: PRODUCT_CONTENTS,
    remaining_delist_time: REMAINING_DELIST_TIME,
    reason: Type.String({ minLength: 1, description: "Concise current-detail evidence for this recording." }),
};
const RECORDING_ORDINARY_PARAMETERS = Type.Object({
    action: Type.Literal("recording_product"),
    ...DETAIL_FACTS,
    price_text: USD_PRICE,
    is_family_product: Type.Literal(false),
}, {
    additionalProperties: false,
});
const RECORDING_ALL_VISIBLE_PARAMETERS = Type.Object({
    action: Type.Literal("recording_product"),
    ...DETAIL_FACTS,
    product_title: Type.String({ minLength: 1, pattern: "系列\\s*$", description: "Family label derived from the visible shared product name plus 系列, without the selected quantity suffix. The screen need not literally show 系列; member titles and USD prices must remain visible facts." }),
    is_family_product: Type.Literal(true),
    family_display_mode: Type.Literal("all_visible"),
    family_members: Type.Array(FAMILY_MEMBER_PARAMETERS, {
        minItems: 1,
        description: "Every currently visible family member, each with an exact title and USD price.",
    }),
    price_text: Type.Optional(ALL_VISIBLE_PARENT_PRICE),
}, { additionalProperties: false });
const RECORDING_PAGED_NEXT_PARAMETERS = Type.Object({
    action: Type.Literal("recording_product"),
    ...DETAIL_FACTS,
    price_text: USD_PRICE,
    is_family_product: Type.Literal(true),
    family_display_mode: Type.Literal("paged_next", {
        description: "Record each visible USD member on its detail page; the backend binds each screenshot and collects the family. Do not record gold/free members: inspect them, continue with ordinary coordinate_click in one consistent direction, then submit the first USD member again after returning to it. Backend-observed intervening detail frames close a family with only one USD member. Otherwise continue until recording returns recorded=true after revisiting the first USD member following another distinct USD member. An unchanged member is a missed click, not traversal completion; follow Click recovery. Never submit family_members or screenshot paths for paged_next.",
    }),
}, { additionalProperties: false });
// This is the public recording_product schema and the exact branch embedded in
// arsenal_catalog_action. No parallel fact-only schema can drift from it.
export const RECORDING_PRODUCT_PARAMETERS = Type.Union([
    RECORDING_ORDINARY_PARAMETERS,
    RECORDING_ALL_VISIBLE_PARAMETERS,
    RECORDING_PAGED_NEXT_PARAMETERS,
], {
    description: "Choose the recording branch from the WHOLE current detail image, including its bottom offer selectors, not just the selected title. Multiple quantity/variant buttons with their USD prices visible together => is_family_product=true, family_display_mode=all_visible: submit EVERY visible USD option once in family_members, pairing each quantity/title with its own price; omit gold/free options. A default x1 title or a previously recorded selected member does not make the whole family ordinary or complete. Do not click offer buttons merely to rename the selected title, and do not close/reopen the card to collect these already-visible options. Next/previous controls with member prices revealed one page at a time => is_family_product=true, family_display_mode=paged_next; record USD members, skip gold/free members, and follow that branch's traversal contract. Only a single USD offer with no uncollected USD variants uses is_family_product=false. If the offer layout is unclear, refresh/reinspect before recording; never guess ordinary to bypass family collection. In reason identify the visible layout and the USD options covered. OCR does not choose this branch.",
});
const CATALOG_SOURCE_CATEGORY = Type.String({ enum: ["活动优惠", "当红爆款", "优惠", "坦克", "集装箱", "activity_offer", "hot", "discount", "tank", "container"] });
const CATALOG_OPEN_PRODUCT_DETAIL = Type.Object({
    action: Type.Literal("open_product_detail"),
    page_type: Type.Literal("shop_page"),
    grid_cell: ARSENAL_GRID_CELL,
    product_title: Type.String({ minLength: 1, description: "Title above the selected card artwork in the newest same-frame grid image." }),
    price_text: Type.Union([
        Type.String({ pattern: "^\\$[0-9]+\\.[0-9]{2}$" }),
        Type.Literal(""),
    ], { description: "From this selected card's newest same-frame grid price area BELOW its artwork, classify currency BEFORE copying the amount: USD requires a visible $ or USD on that same card price line. Digits alone, a gold icon, a discount percentage, or a quantity never establish USD. Normally submit the exact USD price. Empty is accepted only when the backend ledger has bound a standalone purchase-count marker such as 1/2 to this exact title/card; the backend rejects every other empty price. Never synthesize a dollar price from known catalog data, an earlier frame, exchange conversion, or a guess. Explicit gold/free/non-USD cards must be skipped unless the bound purchase-count marker requires detail verification. If the price or currency is clipped, offscreen, or ambiguous without such a backend marker, use scroll_store or reframe; do not open." }),
    reason: ARSENAL_ACTION_REASON,
}, {
    additionalProperties: false,
    description: "Open one physical product card only after price_text has same-frame USD evidence, except when the backend ledger explicitly requires detail verification for a bound standalone purchase-count marker. Bind product_title, price_text and grid_cell to that SAME card: read its title, then the artwork immediately BELOW that title, then that artwork's own price BEFORE the next card title. A price ABOVE a title belongs to the previous card. Transfer the selected artwork location to the same-frame grid and choose a cell INSIDE that artwork; check that the title directly above this selected artwork is product_title. Never combine a lower-row title with an upper-row price or coordinate. If the card-to-coordinate association is uncertain, scroll to reveal it instead of guessing. A rotating quantity label alone does not make a previously inspected gold-only family a new USD offer; only the backend-bound marker obligation authorizes the empty-price exception.",
});
const CATALOG_BOUNDARY_GRID_CELL = Type.String({
    pattern: "^[Rr]\\d{1,2}[Cc]\\d{1,2}(?::[1-4])?$",
    description: "Same-frame grid cell locating the visible DIFFERENT central SECTION heading. It separates finished current-section cards above from next-section cards below; cards below belong to the next section, never use a card or rail cell.",
});
const CATALOG_NEXT_CATEGORY_BOUNDARY_STATUS = Type.Literal("next_category_visible", {
    description: "next_category_visible requires a DIFFERENT central SECTION heading named in reason and located by boundary_grid_cell. source_category is the section just scanned even if scrolling auto-highlights the next rail; completion comes before next-category navigation.",
});
const CATALOG_OTHER_BOUNDARY_STATUS = Type.String({
    enum: ["bottom", "end_of_results", "duplicate_page", "bottom_or_repeated_screen", "repeated_screen"],
    description: "All bottom/end/repeated variants require a successful forward scroll at the current position and a visible end or unchanged content after that EXECUTED forward scroll. A clipped lower card, blank right columns, known/required products complete, an empty ledger, waiting/rejected calls, or a reverse scroll are never boundary evidence.",
});
const CATALOG_BOUNDARY_REASON = Type.String({ minLength: 1, description: "Name the actual visible boundary and explain coverage of current-section cards. For next_category_visible, name the heading at boundary_grid_cell and confirm every current-section USD card above it is finished; do not claim completion from a clipped card, blank column, ledger state, waiting/rejection, or reverse scroll." });
const CATALOG_CATEGORY_COMPLETE = Type.Union([
    Type.Object({ action: Type.Literal("category_complete"), source_category: CATALOG_SOURCE_CATEGORY, boundary_status: CATALOG_NEXT_CATEGORY_BOUNDARY_STATUS, boundary_grid_cell: CATALOG_BOUNDARY_GRID_CELL, reason: CATALOG_BOUNDARY_REASON }, { additionalProperties: false }),
    Type.Object({ action: Type.Literal("category_complete"), source_category: CATALOG_SOURCE_CATEGORY, boundary_status: CATALOG_OTHER_BOUNDARY_STATUS, reason: CATALOG_BOUNDARY_REASON }, { additionalProperties: false }),
]);
const CATALOG_CATEGORY_UNAVAILABLE = Type.Object({
    action: Type.Literal("category_unavailable"),
    page_type: Type.Literal("shop_page"),
    source_category: Type.String({ enum: ["活动优惠", "activity_offer"] }),
    activity_offer_icon_present: Type.Literal(false),
    observed_rail_icon_semantics: Type.String({ minLength: 1, description: "Describe the visible left-rail icon shapes and explicitly distinguish them from the parachute-suspended-box activity_offer icon. Never use icon order or position." }),
    visible_central_title: Type.String({ minLength: 1, description: "Exact non-activity central section title visible in the same newest grid image. It may be a non-target shop section such as 资源; never rename it to a target category." }),
    reason: ARSENAL_ACTION_REASON,
}, {
    additionalProperties: false,
    description: "Refute the dynamic activity_offer candidate only when the newest shop frame shows no parachute-suspended-box rail icon and a different central title. This settles absence without clicking or reclassifying another category. OCR cannot trigger it.",
});
const CATALOG_ABORT = Type.Object({ action: Type.Literal("abort_scan"), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const CLOSED_ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Union([
    ARSENAL_COMMON_WAITING_PARAMETERS,
    ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS,
    CATALOG_OPEN_PRODUCT_DETAIL,
    ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS,
    CATALOG_CATEGORY_COMPLETE,
    CATALOG_CATEGORY_UNAVAILABLE,
    RECORDING_PRODUCT_PARAMETERS,
    ARSENAL_COMMON_LOGOUT_PARAMETERS,
    CATALOG_ABORT,
], { description: "Closed catalog actions. The backend owns identity, routing, page ledger, and traversal state." });
// OpenClaw's provider normalizer flattens only root anyOf/oneOf schemas.
// Keep the closed union as the single validator in allOf, while the root object
// makes the action menu and reason visible to model-facing OpenAI projections.
export const ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Object({
    action: Type.String({ enum: ["waiting", "coordinate_click", "open_product_detail", "scroll_store", "category_complete", "category_unavailable", "recording_product", "logout_account", "abort_scan"] }),
    reason: ARSENAL_ACTION_REASON,
}, {
    additionalProperties: true,
    allOf: [CLOSED_ARSENAL_CATALOG_ACTION_PARAMETERS],
    description: "Closed catalog action request. The allOf branch enforces each action's exact fields; backend identity, routing, page ledger, and traversal state remain private.",
});
function jsonObject(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : null;
}
function bridgeTextPayload(result) {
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
            if (Object.prototype.hasOwnProperty.call(result, field))
                payload[field] = result[field];
        }
        return payload;
    }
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
        // Preserve the backend's image identity through the native-content adapter.
        // Guidance names these roles; unlabelled adjacent images erase that binding.
        if (typeof image.role === "string" && image.role) {
            content.push({ type: "text", text: JSON.stringify({ image_index: index + 1, role: image.role }) });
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
                    catalogMode: "direct-only",
                    description: "Execute exactly one bounded QQAgent recharge action and return the fresh screenshot/result JSON for the next in-session decision.",
                    parameters: ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        const result = await runRechargeTool(action, payload, config, {
                            signal, toolCallId: _toolCallId,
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
                    catalogMode: "direct-only",
                    description: "Execute one bounded WOTB arsenal catalog scan action and return a fresh screenshot for catalog enumeration.",
                    parameters: ARSENAL_CATALOG_ACTION_PARAMETERS,
                    execute: async (_toolCallId, params, signal) => {
                        signal?.throwIfAborted();
                        const { action, ...payload } = params;
                        if (action === "recording_product") {
                            const result = await runRecordingProductTool(payload, config, { signal, toolCallId: _toolCallId });
                            const toolResult = await buildRechargeToolResult(result);
                            return {
                                ...toolResult,
                                terminate: Boolean(result.terminal),
                            };
                        }
                        const result = await runArsenalCatalogTool(action, payload, config, { signal, toolCallId: _toolCallId });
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