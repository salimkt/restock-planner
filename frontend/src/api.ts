import type { AuditEvent, Dataset, Health, LineDetail, LinesPage, Plan, PlanSettings, PurchaseOrder, Workspace } from "./types";

export const API_BASE = (import.meta.env.VITE_API_URL ?? "http://localhost:8000").replace(/\/$/, "");
const KEY_STORAGE = "restock.apiKey";
const PLAN_STORAGE = "restock.planId";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public requestId?: string,
  ) {
    super(message);
  }
}

export const storage = {
  key: () => localStorage.getItem(KEY_STORAGE),
  setKey: (k: string) => localStorage.setItem(KEY_STORAGE, k),
  planId: () => localStorage.getItem(PLAN_STORAGE),
  setPlanId: (id: string | null) => (id ? localStorage.setItem(PLAN_STORAGE, id) : localStorage.removeItem(PLAN_STORAGE)),
  clear: () => {
    localStorage.removeItem(KEY_STORAGE);
    localStorage.removeItem(PLAN_STORAGE);
  },
};

interface Options {
  method?: string;
  body?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
  timeoutMs?: number;
  auth?: boolean;
}

async function raw(path: string, opts: Options = {}): Promise<Response> {
  const headers: Record<string, string> = { ...(opts.headers ?? {}) };
  if (opts.auth !== false) {
    const key = storage.key();
    if (key) headers["X-API-Key"] = key;
  }
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? 90_000);
  try {
    const res = await fetch(`${API_BASE}${path}`, { method: opts.method ?? "GET", headers, body, signal: controller.signal });
    if (!res.ok) {
      let code = "http_error";
      let message = `Request failed with status ${res.status}`;
      let requestId = res.headers.get("X-Request-ID") ?? undefined;
      try {
        const data = await res.json();
        if (data?.error) {
          code = data.error.code;
          message = data.error.message;
          requestId = data.error.request_id ?? requestId;
        }
      } catch {
        /* non-JSON error body */
      }
      throw new ApiError(res.status, code, message, requestId);
    }
    return res;
  } catch (err) {
    if (err instanceof ApiError) throw err;
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new ApiError(0, "timeout", "The API did not answer in time. It may be waking up; try again.");
    }
    throw new ApiError(0, "network", "Cannot reach the API. Check your connection or try again shortly.");
  } finally {
    clearTimeout(timer);
  }
}

async function json<T>(path: string, opts: Options = {}): Promise<T> {
  const res = await raw(path, opts);
  return (await res.json()) as T;
}

export const api = {
  health: () => json<Health>("/api/health", { auth: false, timeoutMs: 75_000 }),
  createWorkspace: (name: string) =>
    json<{ workspace: Workspace; api_key: string }>("/api/workspaces", { method: "POST", body: { name }, auth: false }),
  workspace: () => json<Workspace>("/api/workspace"),
  demoDataset: () => json<Dataset>("/api/datasets/demo", { method: "POST", timeoutMs: 120_000 }),
  upload: (sales: File, items: File | null, name: string) => {
    const form = new FormData();
    form.append("sales", sales);
    if (items) form.append("items", items);
    form.append("name", name);
    return json<Dataset>("/api/datasets", { method: "POST", form, timeoutMs: 120_000 });
  },
  dataset: (id: string) => json<Dataset>(`/api/datasets/${id}`),
  requestPlan: (datasetId: string, settings: Partial<PlanSettings>, idempotencyKey: string) =>
    json<Plan>("/api/plans", {
      method: "POST",
      body: { dataset_id: datasetId, settings },
      headers: { "Idempotency-Key": idempotencyKey },
    }),
  plan: (id: string) => json<Plan>(`/api/plans/${id}`),
  lines: (id: string, params: Record<string, string | number | undefined>) => {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") qs.set(k, String(v));
    return json<LinesPage>(`/api/plans/${id}/lines?${qs.toString()}`);
  },
  line: (id: string, sku: string) => json<LineDetail>(`/api/plans/${id}/lines/${encodeURIComponent(sku)}`),
  purchaseOrders: (id: string) => json<PurchaseOrder[]>(`/api/plans/${id}/purchase-orders`),
  audit: () => json<AuditEvent[]>("/api/audit?limit=50"),
  download: async (id: string, kind: "csv" | "xlsx") => {
    const res = await raw(`/api/plans/${id}/export.${kind}`, { timeoutMs: 120_000 });
    const blob = await res.blob();
    const disposition = res.headers.get("Content-Disposition") ?? "";
    const name = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `restock-plan.${kind}`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    URL.revokeObjectURL(url);
  },
};

/** Ensure a workspace key exists; create an anonymous workspace on first use. */
export async function ensureWorkspace(): Promise<void> {
  if (storage.key()) {
    try {
      await api.workspace();
      return;
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 401) throw err;
      storage.clear(); // key from an old database: start fresh
    }
  }
  const created = await api.createWorkspace("Browser workspace");
  storage.setKey(created.api_key);
}

/** Poll a plan with gentle backoff until it finishes. */
export async function waitForPlan(id: string, onTick?: (p: Plan) => void, timeoutMs = 180_000): Promise<Plan> {
  const started = Date.now();
  let delay = 700;
  for (;;) {
    const p = await api.plan(id);
    onTick?.(p);
    if (p.status === "succeeded") return p;
    if (p.status === "failed") throw new ApiError(500, "plan_failed", p.error ?? "The plan failed.");
    if (Date.now() - started > timeoutMs) throw new ApiError(0, "timeout", "The plan is taking too long. Refresh to check again.");
    await new Promise((r) => setTimeout(r, delay));
    delay = Math.min(delay * 1.5, 3000);
  }
}

export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}
