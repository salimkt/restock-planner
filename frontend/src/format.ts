const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const qty1 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 });

export function money(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  return `₹${inr.format(v)}`;
}

/** Compact Indian notation for tiles: ₹3.9 L, ₹1.2 Cr. */
export function moneyShort(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  const abs = Math.abs(v);
  if (abs >= 1e7) return `₹${(v / 1e7).toFixed(2)} Cr`;
  if (abs >= 1e5) return `₹${(v / 1e5).toFixed(1)} L`;
  return money(v);
}

export function qty(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  return qty1.format(v);
}

export function pct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined) return "–";
  return `${(v * 100).toFixed(digits)}%`;
}

export function days(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  if (v > 999) return "999+ d";
  return `${v.toFixed(v < 10 ? 1 : 0)} d`;
}

export function dateLabel(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

export function addDays(iso: string, n: number): string {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** "Nice" axis ticks covering [0, max]. */
export function niceTicks(max: number, count = 4): number[] {
  if (!(max > 0)) return [0, 1];
  const raw = max / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10) * mag;
  const ticks: number[] = [];
  for (let v = 0; v <= max + step * 0.999; v += step) ticks.push(Number(v.toFixed(10)));
  return ticks;
}

export const MODEL_LABEL: Record<string, string> = {
  naive_mean: "8-week mean",
  seasonal_naive: "Seasonal naive",
  ses: "Exponential smoothing",
  holt_damped: "Damped trend (Holt)",
  hw_additive: "Holt-Winters seasonal",
  croston: "Croston",
  sba: "Croston-SBA",
  tsb: "TSB",
  zero: "No demand",
};
