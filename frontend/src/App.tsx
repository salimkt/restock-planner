import { useCallback, useEffect, useRef, useState, type ChangeEvent, type ReactNode } from "react";
import { API_BASE, ApiError, api, ensureWorkspace, newIdempotencyKey, storage, waitForPlan } from "./api";
import { DemandChart } from "./components/DemandChart";
import { AuditLog, Fact, PurchaseOrders, QualityReport, StatusChip, SummaryTiles, statusLabel } from "./components/ui";
import { dateLabel, days, money, MODEL_LABEL, pct, qty } from "./format";
import type { AuditEvent, Dataset, LineDetail, LinesPage, Plan, PlanSettings, PurchaseOrder, Status } from "./types";
import { STATUSES } from "./types";

type ApiState = "checking" | "waking" | "ok" | "down";
type Tab = "plan" | "po" | "quality" | "audit";

const DEFAULT_SETTINGS: PlanSettings = {
  service_level_a: 0.98,
  service_level_b: 0.95,
  service_level_c: 0.9,
  review_days: 7,
  default_lead_time_days: 14,
  dead_stock_weeks: 13,
};

function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.requestId ? `${err.message} (request ${err.requestId.slice(0, 8)})` : err.message;
  return err instanceof Error ? err.message : String(err);
}

export default function App() {
  const [apiState, setApiState] = useState<ApiState>("checking");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [dataset, setDataset] = useState<Dataset | null>(null);

  useEffect(() => {
    const slow = setTimeout(() => setApiState((s) => (s === "checking" ? "waking" : s)), 2500);
    api
      .health()
      .then(() => setApiState("ok"))
      .catch(() => setApiState("down"))
      .finally(() => clearTimeout(slow));
    return () => clearTimeout(slow);
  }, []);

  // Restore the last plan for this browser.
  useEffect(() => {
    const id = storage.planId();
    if (apiState !== "ok" || !id || !storage.key()) return;
    api
      .plan(id)
      .then(async (p) => {
        const ready = p.status === "succeeded" ? p : await waitForPlan(p.id);
        setPlan(ready);
        setDataset(await api.dataset(ready.dataset_id));
      })
      .catch(() => storage.setPlanId(null));
  }, [apiState]);

  const runPlan = useCallback(async (ds: Dataset, settings: Partial<PlanSettings>) => {
    setBusy("Computing the plan…");
    const requested = await api.requestPlan(ds.id, settings, newIdempotencyKey());
    const done = requested.status === "succeeded" ? requested : await waitForPlan(requested.id);
    storage.setPlanId(done.id);
    setDataset(ds);
    setPlan(done);
  }, []);

  const guarded = useCallback(async (label: string, fn: () => Promise<void>) => {
    setError(null);
    setBusy(label);
    try {
      await fn();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }, []);

  const startDemo = () =>
    guarded("Loading the demo distributor…", async () => {
      await ensureWorkspace();
      const ds = await api.demoDataset();
      await runPlan(ds, {});
    });

  const startUpload = (sales: File, items: File | null) =>
    guarded("Reading your files…", async () => {
      await ensureWorkspace();
      const ds = await api.upload(sales, items, sales.name.replace(/\.[^.]+$/, ""));
      await runPlan(ds, {});
    });

  const rerun = (settings: PlanSettings) =>
    guarded("Re-running with new settings…", async () => {
      if (dataset) await runPlan(dataset, settings);
    });

  const reset = () => {
    storage.setPlanId(null);
    setPlan(null);
    setDataset(null);
    setError(null);
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <svg viewBox="0 0 32 32" width="28" height="28" aria-hidden="true">
            <rect width="32" height="32" rx="7" fill="var(--brand)" />
            <path d="M8 21h16M8 15h10M8 9h6" stroke="#fff" strokeWidth="3" strokeLinecap="round" />
          </svg>
          <div>
            <div className="brand-name">Restock Planner</div>
            <div className="brand-tag">Explainable reorder planning · no AI at runtime</div>
          </div>
        </div>
        <ApiPill state={apiState} />
      </header>

      <main>
        {error && (
          <div className="alert" role="alert">
            {error}
            <button type="button" className="link" onClick={() => setError(null)}>
              Dismiss
            </button>
          </div>
        )}
        {busy && (
          <div className="busy" role="status" aria-live="polite">
            <span className="spinner" aria-hidden="true" /> {busy}
            {apiState === "waking" && " The free-tier API can take up to a minute to wake."}
          </div>
        )}
        {plan && dataset ? (
          <PlanView plan={plan} dataset={dataset} onReset={reset} onRerun={rerun} disabled={!!busy} />
        ) : (
          <StartPanel onDemo={startDemo} onUpload={startUpload} disabled={!!busy || apiState === "down"} />
        )}
      </main>

      <footer className="footer">
        <span>
          Deterministic engine: classical forecasts (SES, Holt, Holt-Winters, Croston/SBA/TSB) chosen by backtest, then
          safety stock, reorder point and order-up-to. Same input, same plan.
        </span>
        <span className="muted">
          API: <code>{API_BASE.replace(/^https?:\/\//, "")}</code>
        </span>
      </footer>
    </div>
  );
}

function ApiPill({ state }: { state: ApiState }) {
  const text = { checking: "Connecting…", waking: "Waking the API…", ok: "API online", down: "API offline" }[state];
  return (
    <span className={`pill pill-${state}`} role="status">
      <span className="pill-dot" aria-hidden="true" />
      {text}
    </span>
  );
}

function StartPanel({
  onDemo,
  onUpload,
  disabled,
}: {
  onDemo: () => void;
  onUpload: (sales: File, items: File | null) => void;
  disabled: boolean;
}) {
  const sales = useRef<HTMLInputElement>(null);
  const items = useRef<HTMLInputElement>(null);
  const [salesName, setSalesName] = useState("");
  const base = import.meta.env.BASE_URL;
  return (
    <>
      <section className="hero">
        <h1>Know what to reorder this week, and why.</h1>
        <p>
          Upload the item-wise sales register from Tally, Marg or Vyapar. Restock Planner forecasts each item, sets
          safety stock for your service level and gives you supplier-wise purchase orders. Every number shows its
          formula.
        </p>
      </section>
      <section className="grid-2">
        <div className="card start-card">
          <h2>Try it on a demo distributor</h2>
          <p className="muted">
            120 FMCG items, 3 years of synthetic sales with festival peaks, returns, cancelled vouchers and duplicates.
          </p>
          <button type="button" className="primary" onClick={onDemo} disabled={disabled}>
            Run the demo plan
          </button>
        </div>
        <form
          className="card start-card"
          onSubmit={(e) => {
            e.preventDefault();
            const f = sales.current?.files?.[0];
            if (f) onUpload(f, items.current?.files?.[0] ?? null);
          }}
        >
          <h2>Use your own exports</h2>
          <label className="field">
            <span>Sales register (CSV or XLSX)</span>
            <input ref={sales} type="file" accept=".csv,.xlsx,.txt,.tsv" required onChange={(e) => setSalesName(e.target.files?.[0]?.name ?? "")} />
          </label>
          <label className="field">
            <span>Item master with stock, lead time, MOQ, case pack (optional)</span>
            <input ref={items} type="file" accept=".csv,.xlsx,.txt,.tsv" />
          </label>
          <p className="muted small">
            Templates:{" "}
            <a href={`${base}samples/sales-register-sample.csv`} download>
              sales register
            </a>{" "}
            ·{" "}
            <a href={`${base}samples/item-master-sample.csv`} download>
              item master
            </a>
            . Files are processed on the server and kept in your private workspace only.
          </p>
          <button type="submit" className="primary" disabled={disabled || !salesName}>
            Upload and plan
          </button>
        </form>
      </section>
      <section className="how">
        <div>
          <h3>1. Clean</h3>
          <p>Detects the export format, drops cancelled and non-sales vouchers, nets credit notes and duplicates.</p>
        </div>
        <div>
          <h3>2. Forecast</h3>
          <p>Classifies each item (smooth, intermittent, lumpy) and picks the classical model that wins a 12-week backtest.</p>
        </div>
        <div>
          <h3>3. Decide</h3>
          <p>
            SS = z·√((L+R)/7·σ² + d²·σ<sub>L</sub>²), ROP = d·L + SS, order up to d·(L+R) + SS, rounded to MOQ and case
            pack.
          </p>
        </div>
      </section>
    </>
  );
}

function PlanView({
  plan,
  dataset,
  onReset,
  onRerun,
  disabled,
}: {
  plan: Plan;
  dataset: Dataset;
  onReset: () => void;
  onRerun: (s: PlanSettings) => void;
  disabled: boolean;
}) {
  const [tab, setTab] = useState<Tab>("plan");
  const [showSettings, setShowSettings] = useState(false);
  const s = plan.summary;
  return (
    <>
      <section className="plan-head">
        <div>
          <h1>{dataset.name}</h1>
          <p className="muted">
            Plan as of {dateLabel(plan.as_of)} · {s.skus} items · {s.weeks} weeks of history · computed in{" "}
            {plan.duration_ms ?? "–"} ms · engine {plan.engine_version} ·{" "}
            <span title="SHA-256 of the full plan; identical inputs give an identical hash">
              hash <code>{plan.result_sha256?.slice(0, 10)}</code>
            </span>
          </p>
        </div>
        <div className="actions">
          <button type="button" onClick={() => api.download(plan.id, "xlsx")}>
            Export Excel
          </button>
          <button type="button" onClick={() => api.download(plan.id, "csv")}>
            Export CSV
          </button>
          <button type="button" onClick={() => setShowSettings((v) => !v)} aria-expanded={showSettings}>
            Settings
          </button>
          <button type="button" className="ghost" onClick={onReset}>
            New plan
          </button>
        </div>
      </section>
      {showSettings && <SettingsPanel initial={{ ...DEFAULT_SETTINGS, ...plan.settings }} onRun={onRerun} disabled={disabled} />}
      <SummaryTiles s={s} />
      <nav className="tabs" role="tablist">
        {(
          [
            ["plan", "Reorder plan"],
            ["po", `Purchase orders (${s.suppliers_to_order})`],
            ["quality", "Data quality"],
            ["audit", "Audit log"],
          ] as [Tab, string][]
        ).map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "tab active" : "tab"} onClick={() => setTab(key)}>
            {label}
          </button>
        ))}
      </nav>
      {tab === "plan" && <PlanTable plan={plan} />}
      {tab === "po" && <Loader load={() => api.purchaseOrders(plan.id)} render={(o: PurchaseOrder[]) => <PurchaseOrders orders={o} />} deps={[plan.id]} />}
      {tab === "quality" && <QualityReport q={dataset.quality} />}
      {tab === "audit" && <Loader load={() => api.audit()} render={(e: AuditEvent[]) => <AuditLog events={e} />} deps={[plan.id]} />}
    </>
  );
}

function Loader<T>({ load, render, deps }: { load: () => Promise<T>; render: (v: T) => ReactNode; deps: unknown[] }) {
  const [value, setValue] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setValue(null);
    load()
      .then((v) => live && setValue(v))
      .catch((e) => live && setErr(errorText(e)));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  if (err) return <div className="alert">{err}</div>;
  if (value === null) return <p className="muted">Loading…</p>;
  return <>{render(value)}</>;
}

function SettingsPanel({ initial, onRun, disabled }: { initial: PlanSettings; onRun: (s: PlanSettings) => void; disabled: boolean }) {
  const [s, setS] = useState(initial);
  const num = (k: keyof PlanSettings, scale = 1) => ({
    value: Number(s[k] ?? 0) * scale,
    onChange: (e: ChangeEvent<HTMLInputElement>) => setS({ ...s, [k]: Number(e.target.value) / scale }),
  });
  return (
    <form
      className="card settings"
      onSubmit={(e) => {
        e.preventDefault();
        onRun({ ...s, as_of: initial.as_of ?? null });
      }}
    >
      <label className="field">
        <span>Service level A (%)</span>
        <input type="number" min={50} max={99.9} step={0.5} {...num("service_level_a", 100)} />
      </label>
      <label className="field">
        <span>Service level B (%)</span>
        <input type="number" min={50} max={99.9} step={0.5} {...num("service_level_b", 100)} />
      </label>
      <label className="field">
        <span>Service level C (%)</span>
        <input type="number" min={50} max={99.9} step={0.5} {...num("service_level_c", 100)} />
      </label>
      <label className="field">
        <span>Review period (days)</span>
        <input type="number" min={1} max={90} {...num("review_days")} />
      </label>
      <label className="field">
        <span>Default lead time (days)</span>
        <input type="number" min={1} max={365} {...num("default_lead_time_days")} />
      </label>
      <label className="field">
        <span>Dead stock after (weeks)</span>
        <input type="number" min={4} max={104} {...num("dead_stock_weeks")} />
      </label>
      <button type="submit" className="primary" disabled={disabled}>
        Re-run plan
      </button>
    </form>
  );
}

const PAGE = 50;

function PlanTable({ plan }: { plan: Plan }) {
  const [status, setStatus] = useState<Status | "">("");
  const [abc, setAbc] = useState("");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<LinesPage | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const counts = plan.summary.status_counts;

  useEffect(() => {
    const t = setTimeout(() => setQuery(q.trim()), 250);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => setOffset(0), [status, abc, query]);
  useEffect(() => {
    let live = true;
    api
      .lines(plan.id, { status, abc, q: query, limit: PAGE, offset })
      .then((p) => live && setPage(p))
      .catch((e) => live && setErr(errorText(e)));
    return () => {
      live = false;
    };
  }, [plan.id, status, abc, query, offset]);

  return (
    <section>
      <div className="filters">
        <div className="chips" role="group" aria-label="Filter by status">
          <button type="button" className={status === "" ? "filter active" : "filter"} onClick={() => setStatus("")}>
            All {plan.summary.skus}
          </button>
          {STATUSES.filter((st) => counts[st] > 0).map((st) => (
            <button key={st} type="button" className={status === st ? "filter active" : "filter"} onClick={() => setStatus(st)}>
              {statusLabel(st)} {counts[st]}
            </button>
          ))}
        </div>
        <div className="filter-right">
          <select value={abc} onChange={(e) => setAbc(e.target.value)} aria-label="ABC class">
            <option value="">All ABC classes</option>
            <option value="A">A items (top 80% of sales)</option>
            <option value="B">B items</option>
            <option value="C">C items</option>
          </select>
          <input type="search" placeholder="Search item or SKU" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search" />
        </div>
      </div>
      {err && <div className="alert">{err}</div>}
      <div className="card table-card">
        <div className="table-scroll">
          <table className="plan-table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Item</th>
                <th>Supplier</th>
                <th className="num">Order qty</th>
                <th className="num">Order value</th>
                <th className="num">On hand</th>
                <th className="num">Cover</th>
                <th className="num">Reorder pt</th>
                <th className="num">Forecast/wk</th>
                <th>Model</th>
                <th>ABC</th>
              </tr>
            </thead>
            <tbody>
              {page?.items.map((ln) => (
                <tr
                  key={ln.sku}
                  className={selected === ln.sku ? "selected" : ""}
                  onClick={() => setSelected(ln.sku)}
                  onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && setSelected(ln.sku)}
                  tabIndex={0}
                  aria-label={`${ln.item_name}: ${statusLabel(ln.status)}`}
                >
                  <td>
                    <StatusChip status={ln.status} />
                  </td>
                  <td>
                    <div className="item-name">{ln.item_name}</div>
                    {ln.sku.toUpperCase() !== ln.item_name.toUpperCase() && <div className="muted small mono">{ln.sku}</div>}
                  </td>
                  <td>{ln.supplier}</td>
                  <td className="num strong">{ln.order_qty ? qty(ln.order_qty) : "–"}</td>
                  <td className="num">{ln.order_value ? money(ln.order_value) : "–"}</td>
                  <td className="num">{qty(ln.on_hand)}</td>
                  <td className="num">{days(ln.days_of_cover)}</td>
                  <td className="num">{qty(ln.reorder_point)}</td>
                  <td className="num">{qty(ln.weekly_forecast)}</td>
                  <td className="small">{MODEL_LABEL[ln.model] ?? ln.model}</td>
                  <td>{ln.abc}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {page && (
          <div className="pager">
            <span className="muted">
              {page.total === 0 ? "No items" : `${offset + 1}–${Math.min(offset + PAGE, page.total)} of ${page.total}`}
            </span>
            <div>
              <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                Previous
              </button>
              <button type="button" disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>
                Next
              </button>
            </div>
          </div>
        )}
      </div>
      {selected && <LineDrawer planId={plan.id} sku={selected} onClose={() => setSelected(null)} />}
    </section>
  );
}

function LineDrawer({ planId, sku, onClose }: { planId: string; sku: string; onClose: () => void }) {
  const [line, setLine] = useState<LineDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setLine(null);
    api
      .line(planId, sku)
      .then((l) => live && setLine(l))
      .catch((e) => live && setErr(errorText(e)));
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => {
      live = false;
      window.removeEventListener("keydown", esc);
    };
  }, [planId, sku, onClose]);

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="Item detail" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="close" onClick={onClose} aria-label="Close">
          ×
        </button>
        {err && <div className="alert">{err}</div>}
        {!line && !err && <p className="muted">Loading…</p>}
        {line && (
          <>
            <div className="drawer-head">
              <StatusChip status={line.status} />
              <h2>{line.item_name}</h2>
              <p className="muted">
                {line.supplier} · class {line.abc}
                {line.xyz} · {line.demand_class} demand · {line.detail.weeks_of_history} weeks of history
              </p>
            </div>
            <p className="reason">{line.reason}</p>
            <DemandChart line={line} />
            <div className="facts-grid">
              <Fact label="Forecast per week" value={qty(line.weekly_forecast)} />
              <Fact label="Safety stock" value={qty(line.safety_stock)} />
              <Fact label="Reorder point" value={qty(line.reorder_point)} />
              <Fact label="Order up to" value={qty(line.order_up_to)} />
              <Fact label="On hand + on order − backorders" value={`${qty(line.on_hand)} + ${qty(line.on_order)} − ${qty(line.backorders)} = ${qty(line.inventory_position)}`} />
              <Fact label="Lead time" value={`${qty(line.lead_time_days)} d ± ${qty(line.lead_time_sd_days)} d`} />
              <Fact label="Service level" value={`${pct(line.service_level, 1)} (z = ${qty(line.detail.z)})`} />
              <Fact label="Forecast error σ / week" value={qty(line.detail.sigma_weekly)} />
              <Fact label="Holdout WAPE" value={`${pct(line.holdout_wape)} vs ${pct(line.naive_wape)} naive`} />
              <Fact label="EOQ" value={line.eoq ? qty(line.eoq) : "set ordering cost to see"} />
            </div>
            <p className="muted small">
              <strong>Model: {MODEL_LABEL[line.model] ?? line.model}.</strong> {line.detail.model_reason.replace(/\.?$/, ".")}
              {Object.keys(line.detail.params).length > 0 &&
                ` Parameters: ${Object.entries(line.detail.params)
                  .map(([k, v]) => `${k} = ${v}`)
                  .join(", ")}.`}
            </p>
          </>
        )}
      </aside>
    </div>
  );
}
