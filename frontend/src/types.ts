export type Status = "URGENT" | "ORDER" | "OK" | "OVERSTOCK" | "DEAD" | "NO_DEMAND";
export const STATUSES: Status[] = ["URGENT", "ORDER", "OK", "OVERSTOCK", "DEAD", "NO_DEMAND"];

export interface Health {
  status: string;
  db: string;
  worker: string;
  version: string;
  engine_version: string;
}

export interface Workspace {
  id: string;
  name: string;
  created_at: string;
}

export interface Quality {
  erp: string;
  rows_in: number;
  rows_used: number;
  dropped: Record<string, number>;
  returns: number;
  sku_count: number;
  date_from: string;
  date_to: string;
  has_revenue: boolean;
  sku_from: string;
  columns: Record<string, string>;
  items_matched: number;
  items_without_master: number;
  master_items_without_sales?: number;
  item_master?: { rows_in: number; items: number; columns: Record<string, string>; joined_on?: string };
  warnings: string[];
}

export interface Dataset {
  id: string;
  name: string;
  source: string;
  erp: string;
  sku_count: number;
  rows_used: number;
  start_date: string;
  end_date: string;
  suggested_as_of: string | null;
  quality: Quality;
  created_at: string;
  created?: boolean;
}

export interface PlanSummary {
  skus: number;
  weeks: number;
  history_from: string | null;
  history_to: string | null;
  status_counts: Record<Status, number>;
  lines_to_order: number;
  order_value: number;
  suppliers_to_order: number;
  dead_stock_value: number;
  overstock_value: number;
  inventory_value: number;
  models: Record<string, number>;
  backtest: { wape: number | null; naive_wape: number | null; improvement: number | null };
}

export interface PlanSettings {
  service_level_a: number;
  service_level_b: number;
  service_level_c: number;
  review_days: number;
  default_lead_time_days: number;
  dead_stock_weeks: number;
  as_of?: string | null;
}

export interface Plan {
  id: string;
  dataset_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  settings: PlanSettings & Record<string, unknown>;
  engine_version: string;
  as_of: string | null;
  summary: PlanSummary;
  result_sha256: string | null;
  error: string | null;
  duration_ms: number | null;
  created_at: string;
  created?: boolean;
}

export interface PlanLine {
  sku: string;
  item_name: string;
  supplier: string;
  abc: string;
  xyz: string;
  demand_class: string;
  model: string;
  status: Status;
  order_qty: number;
  order_value: number;
  unit_cost: number;
  weekly_forecast: number;
  daily_demand: number;
  lead_time_days: number;
  lead_time_sd_days: number;
  service_level: number;
  safety_stock: number;
  reorder_point: number;
  order_up_to: number;
  on_hand: number;
  on_order: number;
  backorders: number;
  inventory_position: number;
  days_of_cover: number | null;
  eoq: number | null;
  holdout_wape: number | null;
  naive_wape: number | null;
  last_sale: string | null;
  reason: string;
}

export interface LineDetail extends PlanLine {
  detail: {
    history_start: string | null;
    history: (number | null)[];
    forecast: (number | null)[];
    forecast_start: string;
    holdout_actual: (number | null)[];
    holdout_pred: (number | null)[];
    naive_pred: (number | null)[];
    params: Record<string, number | null>;
    model_reason: string;
    sigma_weekly: number | null;
    z: number | null;
    lead_time_demand: number | null;
    cover_weeks: number;
    weeks_of_history: number;
    in_master: boolean;
  };
}

export interface LinesPage {
  items: PlanLine[];
  total: number;
  limit: number;
  offset: number;
}

export interface PurchaseOrder {
  supplier: string;
  lines: number;
  urgent: number;
  value: number;
  items: { sku: string; item_name: string; order_qty: number; unit_cost: number; order_value: number; status: Status }[];
}

export interface AuditEvent {
  id: number;
  actor: string;
  action: string;
  target_type: string | null;
  target_id: string | null;
  request_id: string | null;
  data: Record<string, unknown>;
  created_at: string;
}
