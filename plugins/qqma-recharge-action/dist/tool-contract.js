import { Type } from "typebox";
import { Check } from "typebox/value";
import { DEFAULT_ARSENAL_CATALOG_ACTION_URL, DEFAULT_LOGOUT_TIMEOUT_MS, DEFAULT_ALYX_ACTION_URL, DEFAULT_RECORDING_PRODUCT_URL, DEFAULT_TIMEOUT_MS } from "./config.js";
export const PLUGIN_ID = "qqma-recharge-action";
export const TOOL_NAME = "qqma_recharge_action";
export const ARSENAL_CATALOG_TOOL_NAME = "arsenal_catalog_action";
export const TARGET_TYPE_VALUES = [
    "shop_entry", "page_exit", "shop_category", "target_product", "buy_button",
    "authorize_button", "verified_steam_authorization_skip_logout",
];
export const configSchema = Type.Object({
    alyxActionUrl: Type.Optional(Type.String({ default: DEFAULT_ALYX_ACTION_URL })),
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
const NATIVE_INITIALIZE_PARAMETERS = Type.Object({
    action: Type.Literal("initialize"),
    reason: Type.String({
        minLength: 1,
        description: "原生任务的首个动作：启动 Windows runner 并返回首帧；此时没有截图，waiting 不能代替 initialize。",
    }),
}, {
    additionalProperties: false,
    description: "原生初始化仅需 action 和 reason，不携带页面或坐标字段。",
});
const ARSENAL_GRID_CELL_DESCRIPTION = "Choose a same-frame grid_cell from the newest grid_cell_selection image. The dark gutters outside the screenshot are coordinate guides, not UI. Row headers R01... run down the side; column headers C01... run across the top. First locate a point INSIDE the visible control, trace its enclosing horizontal and vertical grid boundaries to those headers, then combine the row and column (R03 + C02 => R03C02). Do NOT count the gutters as cells or choose the nearest header. A control just above a horizontal line belongs to the row ABOVE that line. Bare RxxCyy clicks the CENTER OF THE WHOLE CELL, not the control center. Optional :1/:2/:3/:4 clicks the center of its top-left/top-right/bottom-left/bottom-right quarter. Choose the cell or quarter whose actual click point lies inside the control; use a quarter for an edge/corner control when the whole-cell center misses it. The backend maps cells to the original screenshot coordinates; never add gutter offsets or submit image pixel coordinates. These rules apply to all controls and page types. Re-read the current frame; never memorize a close-button cell. An unchanged page after a click means that point failed: refresh does not erase that failed point or reset its retry budget. Re-locate before a corrected retry; do not resubmit the same failed point on unchanged geometry. If the control cannot be located confidently, refresh with waiting or try another visible safe route; do not guess or treat uncertainty or a nonterminal rejection as task termination.";
const ARSENAL_GRID_CELL = Type.String({ pattern: "^[Rr]\\d{1,2}[Cc]\\d{1,2}(?::[1-4])?$", description: ARSENAL_GRID_CELL_DESCRIPTION });
export const ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS = Type.Object({ action: Type.Literal("coordinate_click"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, grid_cell: ARSENAL_GRID_CELL, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
export const ARSENAL_COMMON_WAITING_PARAMETERS = Type.Object({ action: Type.Literal("waiting"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
export const ARSENAL_COMMON_LOGOUT_PARAMETERS = Type.Object({ action: Type.Literal("logout_account"), page_type: ARSENAL_PAGE_TYPE_PARAMETER, reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const ARSENAL_SHOP_SCROLL_DELTA = Type.Union([
    Type.Integer({ minimum: -1800, maximum: -1 }),
    Type.Integer({ minimum: 1, maximum: 1800 }),
], {
    description: "Nonzero shop scroll: negative moves down, positive up, bounded to ±1800. Use -1800 for normal product scanning; use smaller steps on the category rail or to recover clipped content.",
});
export const ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS = Type.Object({
    action: Type.Literal("scroll_store"), page_type: Type.Literal("shop_page"), wheel_delta: ARSENAL_SHOP_SCROLL_DELTA,
    grid_cell: Type.Optional(Type.String({ pattern: "^[Rr]\\d{1,2}[Cc]\\d{1,2}(?::[1-4])?$", description: "Optional scroll origin on the newest grid; same cell/quarter mapping as coordinate_click. Omit to scroll the product area. If a category icon is off-screen, select a point inside the left category rail and scroll it until the icon is visible; do not guess an icon or scroll the product area to reveal rail entries. Scrolling moves the pointer and wheel only, without a click." })),
    reason: ARSENAL_ACTION_REASON,
}, { additionalProperties: false });
const PAYMENT_SCROLL_DELTA = Type.Union([
    Type.Integer({ minimum: -480, maximum: -1 }),
    Type.Integer({ minimum: 1, maximum: 480 }),
], { description: "Bounded non-zero payment scroll for controlled authorization-page recovery." });
const PAYMENT_SCROLL = Type.Object({ action: Type.Literal("scroll_store"), page_type: Type.Literal("payment_page"), wheel_delta: PAYMENT_SCROLL_DELTA, precise_scroll: Type.Optional(Type.Boolean()), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const ABORT = Type.Object({ action: Type.Literal("abort_with_report"), report: Type.Record(Type.String(), Type.Unknown()), terminal_status: Type.String(), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const CLOSED_RECHARGE_ACTION_PARAMETERS = Type.Union([NATIVE_INITIALIZE_PARAMETERS, ARSENAL_COMMON_WAITING_PARAMETERS, ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS, ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS, PAYMENT_SCROLL, ARSENAL_COMMON_LOGOUT_PARAMETERS, ABORT]);
// Keep per-action fields closed through the same provider projection as catalog actions.
export const ACTION_PARAMETERS = Type.Object({
    action: Type.String({ enum: ["initialize", "waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report"] }),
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
    description: "Copy the detail's visible delist countdown (e.g. 2天5时), without rounding or inventing time. Purchase limits, reward quantities and benefit duration are not countdowns. Use an empty string when absent for ordinary products; push products require a visible countdown and use the backend's fixed 24-hour lifetime.",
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
const VISIBLE_USD_OPTION = Type.Object({
    title: Type.String({ minLength: 1 }),
    price_text: USD_PRICE,
}, { additionalProperties: false });
const FAMILY_CONTROL = Type.Union([
    Type.Literal("上个"), Type.Literal("上一个"), Type.Literal("下个"),
    Type.Literal("下一个"), Type.Literal("同组箭头"), Type.Literal("页码圆点"),
]);
const ORDINARY_LAYOUT_EVIDENCE = Type.Object({
    visible_usd_options: Type.Array(VISIBLE_USD_OPTION, { minItems: 1, maxItems: 1, description: "当前整张详情页唯一可见的 USD 选项，标题和价格必须分别等于 product_title、price_text。若同屏可见两个及以上 USD 选项，禁止选择 single_product。" }),
    visible_family_controls: Type.Array(Type.String(), { maxItems: 0, description: "必须为空。只要出现“上个”“上一个”“下个”“下一个”、同组箭头或页码圆点，就禁止选择 single_product。" }),
}, { additionalProperties: false });
const ALL_VISIBLE_LAYOUT_EVIDENCE = Type.Object({
    visible_usd_options: Type.Array(VISIBLE_USD_OPTION, { minItems: 2, description: "当前详情页同屏可见的全部 USD 选项。X2/X5/X10 等数量按钮各自配有 USD 价格时，它们就是同一家族的子商品；用共享基础名称加每个可见数量生成子商品标题。该集合必须与 family_members 完全一致。" }),
    visible_family_controls: Type.Array(Type.String(), { maxItems: 0, description: "必须为空。出现“上个”“上一个”“下个”“下一个”、同组箭头或页码圆点时必须选择 paged_family。" }),
}, { additionalProperties: false });
const PAGED_LAYOUT_EVIDENCE = Type.Object({
    visible_usd_options: Type.Array(VISIBLE_USD_OPTION, { minItems: 1, description: "当前家族页可见的全部 USD 选项，必须包含本次 product_title 与 price_text。" }),
    visible_family_controls: Type.Array(FAMILY_CONTROL, { minItems: 1, uniqueItems: true, description: "逐项抄录当前详情页可见的家族导航语义。这些控件使 paged_family 成为唯一合法结构。" }),
}, { additionalProperties: false });
const RECORDING_PAGE_TYPE = Type.Union([
    Type.Literal("product_detail_page"),
    Type.Literal("push_product_page"),
], {
    description: "Classify the newest current product image. Use push_product_page for a push offer and product_detail_page for a shop detail. Record current visible facts directly; no card-to-detail binding is required.",
});
const DETAIL_FACTS = {
    page_type: RECORDING_PAGE_TYPE,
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
    recording_structure: Type.Literal("single_product", {
        description: "仅当整张详情页恰好只有一个 USD 选项，且没有家族分页控件时使用。该字段是唯一的商品结构判决；不要再提交 is_family_product 或 family_display_mode。",
    }),
    layout_evidence: ORDINARY_LAYOUT_EVIDENCE,
    price_text: USD_PRICE,
}, {
    additionalProperties: false,
});
const RECORDING_ALL_VISIBLE_PARAMETERS = Type.Object({
    action: Type.Literal("recording_product"),
    ...DETAIL_FACTS,
    // The parent is a catalog grouping, not another purchasable product. Every
    // actual child still requires its own explicit timer/empty placeholder.
    remaining_delist_time: Type.Optional(REMAINING_DELIST_TIME),
    recording_structure: Type.Literal("all_visible_family", {
        description: "同屏可见两个及以上 USD 数量/组选项时必须使用。详情标题只代表当前选中的子商品，不能因此降级为普通商品。该字段是唯一的商品结构判决。",
    }),
    layout_evidence: ALL_VISIBLE_LAYOUT_EVIDENCE,
    product_title: Type.String({ minLength: 1, description: "当前详情页标题中的精确已选子商品名，例如“黑箱子 x2”。禁止用派生的“系列”名称替代。" }),
    family_title: Type.String({ minLength: 1, pattern: "系列\\s*$", description: "目录家族名：family_base_title 加“系列”，例如“黑箱子系列”。它不是当前画面的已选子商品标题。" }),
    family_base_title: Type.String({ minLength: 1, pattern: "^(?!.*系列\\s*$).+$", description: "全部可见子商品去掉数量/组选项后缀后共有的基础名称，例如“黑箱子”。这里禁止附加“系列”；每个 family_members.title 都必须以该名称开头并带非空子项后缀。" }),
    family_members: Type.Array(FAMILY_MEMBER_PARAMETERS, {
        minItems: 2,
        description: "提交当前画面里同时可见的全部同一家族子商品；每个子商品都必须用共享基础名称加各自可见数量/组选项形成准确标题，并记录各自 USD 价格。",
    }),
    price_text: ALL_VISIBLE_PARENT_PRICE,
}, { additionalProperties: false });
const RECORDING_PAGED_NEXT_PARAMETERS = Type.Object({
    action: Type.Literal("recording_product"),
    ...DETAIL_FACTS,
    recording_structure: Type.Literal("paged_family", {
        description: "出现“上个”“上一个”“下个”“下一个”、同组箭头或页码圆点时必须使用。逐页记录同一家族成员；该字段是唯一的商品结构判决。",
    }),
    layout_evidence: PAGED_LAYOUT_EVIDENCE,
    price_text: USD_PRICE,
    family_collection_complete: Type.Optional(Type.Boolean({
        description: "当本次记录或重提的是最后一个可见子商品，且全部家族子商品都已检查时设为 true。页码圆点显示最后一页，或再点“下个”“下一个”会回到已见成员，都表示当前成员就是最后成员。该字段会硬停止遍历；禁止再点“上个”“上一个”“下个”或“下一个”回访已见成员来证明闭环。",
    })),
}, { additionalProperties: false });
// This is the public recording_product schema and the exact branch embedded in
// arsenal_catalog_action. No parallel fact-only schema can drift from it.
export const RECORDING_PRODUCT_PARAMETERS = Type.Union([
    RECORDING_ALL_VISIBLE_PARAMETERS,
    RECORDING_PAGED_NEXT_PARAMETERS,
    RECORDING_ORDINARY_PARAMETERS,
], {
    description: "先根据当前整张详情页确定唯一 recording_structure，再填写该分支。不要单独判断或提交 is_family_product/family_display_mode：后端只从 recording_structure 派生它们。同屏可见多个 USD 价格或 X2/X5/X10 等数量按钮时必须选择 all_visible_family，并把同一共享基础名称下的每个选项恰好提交一次；详情标题只代表当前选中的子商品。出现“上个”“上一个”“下个”“下一个”、同组箭头或页码圆点时必须选择 paged_family，逐页记录 USD 成员并跳过金币或免费页。只有一个 USD 商品且没有任何家族控件时才选择 single_product。布局不清楚时刷新后继续核对，不能绕过家族录入。",
});
const CATALOG_SOURCE_CATEGORY = Type.Union([
    Type.String({ enum: ["活动优惠", "当红爆款", "优惠", "坦克", "集装箱", "activity_offer", "hot", "discount", "tank", "container"] }),
    Type.String({ pattern: "^shop:[^\\r\\n]{1,40}$", description: "Copy the exact source_category returned after naming a discovered section." }),
]);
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
const CATALOG_DISCOVER_CATEGORY = Type.Union([
    Type.Object({
        action: Type.Literal("discover_category"), stage: Type.Literal("open"),
        grid_cell: CATALOG_BOUNDARY_GRID_CELL,
        reason: Type.String({ minLength: 1, description: "Describe the unfamiliar left-rail icon on the newest shop grid. This clicks the rail cell. Use only before starting a section or after finishing the current section." }),
    }, { additionalProperties: false }),
    Type.Object({
        action: Type.Literal("discover_category"), stage: Type.Literal("name"),
        title: Type.String({ minLength: 1, maxLength: 40 }),
        title_grid_cell: CATALOG_BOUNDARY_GRID_CELL,
        reason: Type.String({ minLength: 1, description: "After the new icon opens, copy the exact central section heading into title and locate it with title_grid_cell. Never use the icon shape, the generic 商店 title, or a product title as the section name." }),
    }, { additionalProperties: false }),
    Type.Object({
        action: Type.Literal("discover_category"), stage: Type.Literal("finish"),
        reason: Type.String({ minLength: 1, description: "After every named and fixed section is complete, confirm that all observed left-rail icons were checked and no unfamiliar section remains to open." }),
    }, { additionalProperties: false }),
]);
const CATALOG_ABORT = Type.Object({ action: Type.Literal("abort_scan"), reason: ARSENAL_ACTION_REASON }, { additionalProperties: false });
const CLOSED_ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Union([
    NATIVE_INITIALIZE_PARAMETERS,
    ARSENAL_COMMON_WAITING_PARAMETERS,
    ARSENAL_COMMON_COORDINATE_CLICK_PARAMETERS,
    ARSENAL_COMMON_SHOP_SCROLL_PARAMETERS,
    CATALOG_CATEGORY_COMPLETE,
    CATALOG_CATEGORY_UNAVAILABLE,
    CATALOG_DISCOVER_CATEGORY,
    RECORDING_PRODUCT_PARAMETERS,
    ARSENAL_COMMON_LOGOUT_PARAMETERS,
    CATALOG_ABORT,
], { description: "Closed catalog actions. The backend owns identity, routing, page ledger, and traversal state." });
// OpenClaw's provider normalizer flattens only root anyOf/oneOf schemas.
// Keep the closed union as the single validator in allOf, while the root object
// makes the action menu and reason visible to model-facing OpenAI projections.
export const ARSENAL_CATALOG_ACTION_PARAMETERS = Type.Object({
    action: Type.String({ enum: ["initialize", "waiting", "coordinate_click", "scroll_store", "category_complete", "category_unavailable", "discover_category", "recording_product", "logout_account", "abort_scan"] }),
    reason: ARSENAL_ACTION_REASON,
}, {
    additionalProperties: true,
    allOf: [CLOSED_ARSENAL_CATALOG_ACTION_PARAMETERS],
    description: "Closed catalog action request. The allOf branch enforces each action's exact fields; backend identity, routing, page ledger, and traversal state remain private.",
});
/** DSH accepts a JSON Schema subset; the canonical schema still validates every call. */
function dshSchema(node) {
    if (!node || typeof node !== "object" || Array.isArray(node))
        throw new TypeError("invalid tool schema");
    const schema = node;
    if (Array.isArray(schema.allOf)) {
        if (schema.allOf.length !== 1 || !Array.isArray(schema.allOf[0]?.anyOf))
            throw new TypeError("unsupported tool schema intersection");
        return dshSchema(schema.allOf[0]);
    }
    if (Array.isArray(schema.anyOf))
        return { oneOf: schema.anyOf.map(dshSchema), ...(schema.description ? { description: schema.description } : {}) };
    const projected = {};
    for (const key of ["type", "description", "title", "default", "examples", "enum", "const"]) {
        if (Object.prototype.hasOwnProperty.call(schema, key))
            projected[key] = schema[key];
    }
    if (schema.type === "object") {
        if (schema.properties)
            projected.properties = Object.fromEntries(Object.entries(schema.properties).map(([key, value]) => [key, dshSchema(value)]));
        if (schema.required)
            projected.required = schema.required;
        projected.additionalProperties = typeof schema.additionalProperties === "boolean" ? schema.additionalProperties : true;
    }
    if (schema.type === "array" && schema.items)
        projected.items = dshSchema(schema.items);
    return projected;
}
export const DSH_RECHARGE_PARAMETERS = dshSchema(ACTION_PARAMETERS);
export const DSH_ARSENAL_CATALOG_PARAMETERS = dshSchema(ARSENAL_CATALOG_ACTION_PARAMETERS);
/** Validate full canonical constraints immediately before any business action. */
export function validateArsenalActionArguments(tool, value) {
    if (tool === TOOL_NAME)
        return Check(ACTION_PARAMETERS, value);
    if (tool === ARSENAL_CATALOG_TOOL_NAME)
        return Check(ARSENAL_CATALOG_ACTION_PARAMETERS, value);
    return false;
}
//# sourceMappingURL=tool-contract.js.map