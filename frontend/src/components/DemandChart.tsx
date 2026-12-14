import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { addDays, dateLabel, niceTicks, qty } from "../format";
import type { LineDetail } from "../types";

interface Point {
  week: string;
  actual: number | null;
  backtest: number | null;
  forecast: number | null;
}

const SERIES = [
  { key: "actual", label: "Actual", color: "var(--series-1)", dash: undefined },
  { key: "backtest", label: "Backtest fit", color: "var(--series-3)", dash: undefined },
  { key: "forecast", label: "Forecast", color: "var(--series-2)", dash: "6 4" },
] as const;

type SeriesKey = (typeof SERIES)[number]["key"];

/** Month tick: "Mar", with the year on the first tick and on January ("Jan 2026"). */
export function monthTick(iso: string, first: boolean): string {
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  const month = d.toLocaleDateString("en-GB", { month: "short", timeZone: "UTC" });
  return first || d.getUTCMonth() === 0 ? `${month} ${d.getUTCFullYear()}` : month;
}

export function buildPoints(d: LineDetail["detail"], weeksShown = 52): Point[] {
  const history = d.history.slice(-weeksShown);
  const start = d.history_start ? addDays(d.history_start, 7 * (d.history.length - history.length)) : d.forecast_start;
  const h = d.holdout_pred.length;
  const pts: Point[] = history.map((v, i) => ({
    week: addDays(start, 7 * i),
    actual: v,
    backtest: i >= history.length - h ? (d.holdout_pred[i - (history.length - h)] ?? null) : null,
    forecast: null,
  }));
  d.forecast.forEach((v, i) => pts.push({ week: addDays(d.forecast_start, 7 * i), actual: null, backtest: null, forecast: v }));
  // Join the forecast to the last actual so the line reads as a continuation.
  const lastActual = history.length - 1;
  if (lastActual >= 0 && pts[lastActual]) pts[lastActual] = { ...pts[lastActual]!, forecast: pts[lastActual]!.actual };
  return pts;
}

export function DemandChart({ line }: { line: LineDetail }) {
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [hover, setHover] = useState<number | null>(null);
  const [asTable, setAsTable] = useState(false);
  const points = useMemo(() => buildPoints(line.detail), [line]);

  useEffect(() => {
    if (!wrap.current) return;
    const ro = new ResizeObserver(([entry]) => entry && setWidth(Math.max(320, entry.contentRect.width)));
    ro.observe(wrap.current);
    return () => ro.disconnect();
  }, []);

  const height = 240;
  const m = { top: 12, right: 92, bottom: 28, left: 44 };
  const iw = width - m.left - m.right;
  const ih = height - m.top - m.bottom;
  const maxY = Math.max(1, ...points.flatMap((p) => [p.actual ?? 0, p.backtest ?? 0, p.forecast ?? 0]));
  const ticks = niceTicks(maxY);
  const top = ticks[ticks.length - 1] ?? maxY;
  const x = (i: number) => m.left + (points.length <= 1 ? 0 : (i / (points.length - 1)) * iw);
  const y = (v: number) => m.top + ih - (v / top) * ih;

  const path = (key: SeriesKey) => {
    let d = "";
    let pen = false;
    points.forEach((p, i) => {
      const v = p[key];
      if (v === null || v === undefined) {
        pen = false;
        return;
      }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
      pen = true;
    });
    return d;
  };

  const lastIndex = (key: SeriesKey) => {
    for (let i = points.length - 1; i >= 0; i--) if (points[i]?.[key] !== null && points[i]?.[key] !== undefined) return i;
    return -1;
  };

  // Direct end labels, nudged apart so they never overlap.
  const labels = SERIES.map((s) => {
    const i = lastIndex(s.key);
    const v = i >= 0 ? (points[i]?.[s.key] ?? 0) : 0;
    return { ...s, i, yPos: i >= 0 ? y(v) : -100 };
  })
    .filter((l) => l.i >= 0)
    .sort((a, b) => a.yPos - b.yPos);
  for (let k = 1; k < labels.length; k++) {
    const prev = labels[k - 1]!;
    const cur = labels[k]!;
    if (cur.yPos - prev.yPos < 14) cur.yPos = prev.yPos + 14;
  }

  const months = points
    .map((p, i) => ({ i, d: p.week }))
    .filter(({ d }, idx, arr) => idx === 0 || d.slice(5, 7) !== arr[idx - 1]!.d.slice(5, 7))
    .filter((_, idx) => idx % 2 === 0);
  const forecastStart = points.findIndex((p) => p.actual === null);

  const onMove = (evt: PointerEvent<SVGRectElement>) => {
    const rect = (evt.currentTarget as SVGRectElement).getBoundingClientRect();
    const rel = ((evt.clientX - rect.left) / rect.width) * iw;
    const i = Math.round((rel / iw) * (points.length - 1));
    setHover(Math.max(0, Math.min(points.length - 1, i)));
  };

  const hp = hover !== null ? points[hover] : undefined;

  return (
    <figure className="chart" aria-label={`Weekly demand for ${line.item_name}`}>
      <div className="chart-head">
        <ul className="legend" aria-label="Series">
          {SERIES.map((s) => (
            <li key={s.key}>
              <svg width="18" height="8" aria-hidden="true">
                <line x1="1" y1="4" x2="17" y2="4" stroke={s.color} strokeWidth="2" strokeDasharray={s.dash} strokeLinecap="round" />
              </svg>
              {s.label}
            </li>
          ))}
        </ul>
        <button type="button" className="link" onClick={() => setAsTable((t) => !t)}>
          {asTable ? "Show chart" : "Show as table"}
        </button>
      </div>
      {asTable ? (
        <div className="table-scroll small">
          <table>
            <thead>
              <tr>
                <th>Week of</th>
                <th className="num">Actual</th>
                <th className="num">Backtest fit</th>
                <th className="num">Forecast</th>
              </tr>
            </thead>
            <tbody>
              {points.map((p) => (
                <tr key={p.week}>
                  <td>{dateLabel(p.week)}</td>
                  <td className="num">{qty(p.actual)}</td>
                  <td className="num">{qty(p.backtest)}</td>
                  <td className="num">{p.actual === null ? qty(p.forecast) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div ref={wrap} className="chart-wrap">
          <svg width={width} height={height} role="img" aria-label="Weekly demand history, backtest and forecast">
            {ticks.map((t) => (
              <g key={t}>
                <line x1={m.left} x2={m.left + iw} y1={y(t)} y2={y(t)} className={t === 0 ? "axis" : "grid"} />
                <text x={m.left - 8} y={y(t)} dy="0.32em" textAnchor="end" className="tick">
                  {qty(t)}
                </text>
              </g>
            ))}
            {months.map(({ i, d }, k) => (
              <text key={d} x={x(i)} y={height - 8} textAnchor="middle" className="tick">
                {monthTick(d, k === 0)}
              </text>
            ))}
            {forecastStart > 0 && (
              <rect x={x(forecastStart - 1)} y={m.top} width={x(points.length - 1) - x(forecastStart - 1)} height={ih} className="forecast-zone" />
            )}
            {SERIES.map((s) => (
              <path key={s.key} d={path(s.key)} fill="none" stroke={s.color} strokeWidth={2} strokeDasharray={s.dash} strokeLinejoin="round" strokeLinecap="round" />
            ))}
            {labels.map((l) => (
              <text key={l.key} x={x(l.i) + 8} y={l.yPos} dy="0.32em" className="end-label">
                {l.label}
              </text>
            ))}
            {hp && hover !== null && (
              <g pointerEvents="none">
                <line x1={x(hover)} x2={x(hover)} y1={m.top} y2={m.top + ih} className="crosshair" />
                {SERIES.map((s) => {
                  const v = hp[s.key];
                  if (v === null || v === undefined || (s.key === "forecast" && hp.actual !== null)) return null;
                  return <circle key={s.key} cx={x(hover)} cy={y(v)} r={4.5} fill={s.color} className="dot" />;
                })}
              </g>
            )}
            <rect
              x={m.left}
              y={m.top}
              width={iw}
              height={ih}
              fill="transparent"
              onPointerMove={onMove}
              onPointerLeave={() => setHover(null)}
            />
          </svg>
          {hp && hover !== null && (
            <div className="tooltip" style={{ left: Math.min(x(hover) + 12, width - 180), top: 8 }} role="status">
              <div className="tooltip-title">Week of {dateLabel(hp.week)}</div>
              {SERIES.map((s) => {
                const v = hp[s.key];
                if (v === null || v === undefined || (s.key === "forecast" && hp.actual !== null)) return null;
                return (
                  <div key={s.key} className="tooltip-row">
                    <span className="swatch" style={{ background: s.color }} />
                    <span>{s.label}</span>
                    <strong className="num">{qty(v)}</strong>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </figure>
  );
}
