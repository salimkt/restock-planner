import type { ReactNode } from "react";
import { days, money, moneyShort, pct, qty } from "../format";
import type { AuditEvent, PlanSummary, PurchaseOrder, Quality, Status } from "../types";

const STATUS_META: Record<Status, { label: string; tone: string; help: string }> = {
  URGENT: { label: "Urgent", tone: "critical", help: "Stock runs out before a new order can arrive" },
  ORDER: { label: "Order", tone: "warning", help: "At or below the reorder point" },
  OK: { label: "OK", tone: "good", help: "Above the reorder point" },
  OVERSTOCK: { label: "Overstock", tone: "serious", help: "More cover than needed; hold purchases" },
  DEAD: { label: "Dead stock", tone: "neutral", help: "Stock on hand but no recent sales" },
  NO_DEMAND: { label: "No demand", tone: "neutral", help: "No sales and no stock" },
};

function StatusIcon({ tone }: { tone: string }) {
  switch (tone) {
    case "critical":
      return (
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <circle cx="6" cy="6" r="5.5" fill="currentColor" />
          <path d="M6 3v3.5M6 8.6v.1" stroke="#fff" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      );
    case "warning":
      return (
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path d="M6 .8 11.4 10.6H.6Z" fill="currentColor" />
          <path d="M6 4.3v3M6 9v.1" stroke="#0b0b0b" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      );
    case "serious":
      return (
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path d="M6 .6 11.4 6 6 11.4.6 6Z" fill="currentColor" />
          <path d="M3.6 6h4.8" stroke="#fff" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      );
    case "good":
      return (
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <circle cx="6" cy="6" r="5.5" fill="currentColor" />
          <path d="m3.4 6.2 1.8 1.8 3.4-3.6" stroke="#fff" strokeWidth="1.5" fill="none" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      );
    default:
      return (
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <circle cx="6" cy="6" r="5" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <path d="M3.8 6h4.4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      );
  }
}

export function StatusChip({ status }: { status: Status }) {
  const meta = STATUS_META[status];
  return (
    <span className={`chip tone-${meta.tone}`} title={meta.help}>
      <StatusIcon tone={meta.tone} />
      {meta.label}
    </span>
  );
}

export function statusLabel(s: Status): string {
  return STATUS_META[s].label;
}

export function Tile({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: string }) {
  return (
    <div className={`tile ${tone ? `tile-${tone}` : ""}`}>
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      {sub && <div className="tile-sub">{sub}</div>}
    </div>
  );
}

export function SummaryTiles({ s }: { s: PlanSummary }) {
  const bt = s.backtest;
  return (
    <section className="tiles" aria-label="Plan summary">
      <Tile label="Items to order" value={s.lines_to_order} sub={`${moneyShort(s.order_value)} across ${s.suppliers_to_order} suppliers`} />
      <Tile label="Urgent" value={s.status_counts.URGENT} sub="run out before a new order lands" tone="critical" />
      <Tile label="Dead stock" value={moneyShort(s.dead_stock_value)} sub={`${s.status_counts.DEAD} items with no recent sales`} />
      <Tile label="Overstock" value={moneyShort(s.overstock_value)} sub={`${s.status_counts.OVERSTOCK} items above target cover`} />
      <Tile
        label="Forecast error (WAPE)"
        value={pct(bt.wape)}
        sub={bt.improvement !== null ? `${pct(bt.improvement)} lower than an 8-week average (${pct(bt.naive_wape)})` : "not enough history"}
      />
    </section>
  );
}

export function PurchaseOrders({ orders }: { orders: PurchaseOrder[] }) {
  if (!orders.length) return <p className="muted">Nothing to order in this plan.</p>;
  const total = orders.reduce((acc, po) => acc + po.value, 0);
  return (
    <div className="po-list">
      <div className="po-toolbar">
        <span className="muted">
          {orders.length} suppliers · {money(total)} in total
        </span>
        <button type="button" onClick={() => window.print()}>
          Print purchase orders
        </button>
      </div>
      {orders.map((po) => (
        <article key={po.supplier} className="card po">
          <header className="po-head">
            <h3>{po.supplier}</h3>
            <span className="muted">
              {po.lines} lines{po.urgent ? ` · ${po.urgent} urgent` : ""} · <strong>{money(po.value)}</strong>
            </span>
          </header>
          <div className="table-scroll">
            <table className="po-table">
              <colgroup>
                <col />
                <col style={{ width: "8.5rem" }} />
                <col style={{ width: "6rem" }} />
                <col style={{ width: "7.5rem" }} />
                <col style={{ width: "8.5rem" }} />
              </colgroup>
              <thead>
                <tr>
                  <th>Item</th>
                  <th>Status</th>
                  <th className="num">Qty</th>
                  <th className="num">Unit cost</th>
                  <th className="num">Value</th>
                </tr>
              </thead>
              <tbody>
                {po.items.map((it) => (
                  <tr key={it.sku}>
                    <td>{it.item_name}</td>
                    <td>
                      <StatusChip status={it.status} />
                    </td>
                    <td className="num">{qty(it.order_qty)}</td>
                    <td className="num">{money(it.unit_cost)}</td>
                    <td className="num">{money(it.order_value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </article>
      ))}
    </div>
  );
}

const DROP_LABEL: Record<string, string> = {
  cancelled: "Cancelled vouchers",
  non_sales_voucher: "Non-sales vouchers (receipts, purchases…)",
  blank_item: "Rows with no item",
  bad_date: "Unreadable dates",
  bad_qty: "Unreadable quantities",
  duplicate: "Exact duplicate rows",
  zero_qty: "Zero quantities",
  on_or_after_as_of: "Dated on or after the plan date",
};

export function QualityReport({ q }: { q: Quality }) {
  return (
    <div className="grid-2">
      <div className="card">
        <h3>What we read</h3>
        <dl className="facts">
          <dt>Detected format</dt>
          <dd className="cap">{q.erp}</dd>
          <dt>Rows in file</dt>
          <dd>{qty(q.rows_in)}</dd>
          <dt>Rows used</dt>
          <dd>{qty(q.rows_used)}</dd>
          <dt>Returns / credit notes</dt>
          <dd>{qty(q.returns)} (counted as negative demand)</dd>
          <dt>Items</dt>
          <dd>{qty(q.sku_count)}</dd>
          <dt>Sales from</dt>
          <dd>
            {q.date_from} to {q.date_to}
          </dd>
          <dt>Item master</dt>
          <dd>
            {q.items_matched} matched, {q.items_without_master} missing
            {q.item_master?.joined_on ? " (joined on item name)" : ""}
          </dd>
        </dl>
      </div>
      <div className="card">
        <h3>Rows dropped by cleaning rules</h3>
        <table>
          <tbody>
            {Object.entries(q.dropped).map(([k, v]) => (
              <tr key={k}>
                <td>{DROP_LABEL[k] ?? k}</td>
                <td className="num">{qty(v)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <h3>Column mapping</h3>
        <p className="muted small">
          {Object.entries(q.columns)
            .map(([role, col]) => `${role} ← ${col}`)
            .join(" · ")}
        </p>
        {q.warnings.length > 0 && (
          <ul className="warnings">
            {q.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

export function AuditLog({ events }: { events: AuditEvent[] }) {
  return (
    <div className="card">
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>When (UTC)</th>
              <th>Actor</th>
              <th>Action</th>
              <th>Target</th>
              <th>Request id</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.id}>
                <td className="mono">{e.created_at.replace("T", " ").slice(0, 19)}</td>
                <td className="mono">{e.actor}</td>
                <td>{e.action}</td>
                <td className="mono">{e.target_id ? `${e.target_type}:${e.target_id.slice(0, 8)}` : "–"}</td>
                <td className="mono">{e.request_id ? e.request_id.slice(0, 12) : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function Fact({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="fact">
      <div className="fact-label">{label}</div>
      <div className="fact-value">{value}</div>
    </div>
  );
}

export { days };
