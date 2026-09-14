export const RECHARGE_ACTIONS = [
  "waiting",
  "coordinate_click",
  "scroll_store",
  "logout_account",
  "finalize_purchase_success",
  "abort_with_report",
] as const;

export type RechargeAction = (typeof RECHARGE_ACTIONS)[number];

export const ARSENAL_CATALOG_ACTIONS = [
  "waiting",
  "close_page",
  "coordinate_click",
  "scroll_store",
  "back_to_shop",
  "category_complete",
  "recording_product",
  "logout_account",
  "abort_scan",
] as const;

export type ArsenalCatalogAction = (typeof ARSENAL_CATALOG_ACTIONS)[number];

export type RechargeToolParams = {
  action: RechargeAction;
  task_id?: string;
  source_order_id?: string;
  order_id?: string;
  schema_version?: string;
  page_type?: string;
  relative_point?: number[];
  grid_json?: string;
  visual_grid_json?: string;
  grid_cell?: string;
  wheel_delta?: number;
  product_name?: string;
  variant_label?: string;
  price_text?: string;
  target_type?: string;
  metadata_json?: string;
  precise_scroll?: boolean;
  reason?: string;
  waiting?: boolean;
};

export type RechargeToolPayload = Omit<RechargeToolParams, "action">;

export type ArsenalCatalogFamilyMember = {
  title: string;
  price_text: string;
  contents: string[];
  labels: string[];
  remaining_delist_time: string;
  screenshot_path: string;
};

export type ArsenalCatalogToolParams = {
  action: ArsenalCatalogAction;
  run_id?: string;
  page_type?: string;
  grid_json?: string;
  visual_grid_json?: string;
  grid_cell?: string;
  wheel_delta?: number;
  target_type?: string;
  source_category?: string;
  product_title?: string;
  visible_product_title?: string;
  price_text?: string;
  labels?: string[];
  contents?: string[];
  is_family_product?: boolean;
  family_members?: ArsenalCatalogFamilyMember[];
  remaining_delist_time?: string;
  boundary_status?: string;
  completed_categories?: string[];
  reason?: string;
  waiting?: boolean;
};

export type ArsenalCatalogToolPayload = Omit<ArsenalCatalogToolParams, "action">;

export type RechargePluginConfig = {
  qqagentActionUrl?: string;
  arsenalCatalogActionUrl?: string;
  recordingProductUrl?: string;
  timeoutMs?: number;
  logoutTimeoutMs?: number;
  dryRun?: boolean;
};

export type RechargeClientOptions = {
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
};

export type JsonObject = Record<string, unknown>;
