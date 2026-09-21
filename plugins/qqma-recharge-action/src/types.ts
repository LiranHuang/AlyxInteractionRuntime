export const RECHARGE_PAGE_TYPES = [
  "garage_page", "lobby_page", "login_page", "shop_page", "product_detail_page",
  "task_popup", "news_popup", "product_popup", "push_product_page", "payment_page", "loading_page",
] as const;
export type RechargePageType = (typeof RECHARGE_PAGE_TYPES)[number];

export const RECHARGE_ACTIONS = ["waiting", "coordinate_click", "scroll_store", "logout_account", "abort_with_report"] as const;
export type RechargeAction = (typeof RECHARGE_ACTIONS)[number];

export const ARSENAL_CATALOG_ACTIONS = [
  "waiting", "coordinate_click", "scroll_store", "category_complete",
  "recording_product", "logout_account", "abort_scan",
] as const;
export type ArsenalCatalogAction = (typeof ARSENAL_CATALOG_ACTIONS)[number];
export const ARSENAL_PAGE_TYPES = RECHARGE_PAGE_TYPES;
export type ArsenalPageType = RechargePageType;

export type RechargeToolParams = {
  action: RechargeAction;
  page_type?: RechargePageType;
  grid_cell?: string;
  wheel_delta?: number;
  precise_scroll?: boolean;
  reason?: string;
  report?: Record<string, unknown>;
  terminal_status?: string;
};
export type RechargeToolPayload = Omit<RechargeToolParams, "action">;

export type ArsenalCatalogFamilyMember = { title: string; price_text: string; contents: string[]; labels: string[]; remaining_delist_time: string; screenshot_path?: string };
export type ArsenalCatalogToolParams = {
  action: ArsenalCatalogAction; page_type?: ArsenalPageType; grid_cell?: string; family_navigation_direction?: "family_next" | "family_previous"; wheel_delta?: number;
  source_category?: string; product_title?: string; visible_product_title?: string; price_text?: string;
  labels?: string[]; contents?: string[]; is_family_product?: boolean;
  family_display_mode?: "all_visible" | "paged_next"; family_members?: ArsenalCatalogFamilyMember[];
  remaining_delist_time?: string; boundary_status?: string; completed_categories?: string[]; reason: string; waiting?: boolean;
};
export type ArsenalCatalogToolPayload = Omit<ArsenalCatalogToolParams, "action">;
export type RechargePluginConfig = { qqagentActionUrl?: string; arsenalCatalogActionUrl?: string; recordingProductUrl?: string; timeoutMs?: number; logoutTimeoutMs?: number; dryRun?: boolean };
export type RechargeClientOptions = { signal?: AbortSignal; fetchImpl?: typeof fetch };
export type JsonObject = Record<string, unknown>;
