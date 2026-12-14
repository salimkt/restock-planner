"""Orchestrates ingest output -> classification -> forecast -> policy, producing a PlanResult."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from . import ENGINE_VERSION
from .classify import abc_classes, demand_class, xyz_class
from .forecast import forecast_series
from .ingest import SalesData
from .policy import STATUSES, PolicyInput, decide
from .series import build_weekly, default_as_of
from .settings import PlanSettings

HISTORY_WEEKS_IN_DETAIL = 104


def _r(x: float | None, nd: int = 4) -> float | None:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


def _num(value: Any, default: float) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(f) else f


@dataclass
class PlanLine:
    sku: str
    item_name: str
    supplier: str
    abc: str
    xyz: str
    demand_class: str
    model: str
    status: str
    order_qty: float
    order_value: float
    unit_cost: float
    weekly_forecast: float
    daily_demand: float
    lead_time_days: float
    lead_time_sd_days: float
    service_level: float
    safety_stock: float
    reorder_point: float
    order_up_to: float
    on_hand: float
    on_order: float
    backorders: float
    inventory_position: float
    days_of_cover: float | None
    eoq: float | None
    holdout_wape: float | None
    naive_wape: float | None
    last_sale: str | None
    reason: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in self.__dict__.items():
            out[key] = _r(value) if isinstance(value, float) else value
        return out


@dataclass
class PlanResult:
    as_of: date
    engine_version: str
    settings: dict[str, Any]
    lines: list[PlanLine]
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "engine_version": self.engine_version,
            "settings": self.settings,
            "summary": self.summary,
            "lines": [line.to_dict() for line in self.lines],
        }

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()


def _master_lookup(items: pd.DataFrame) -> dict[str, dict[str, Any]]:
    return {str(row["sku"]): {str(k): v for k, v in row.items()} for row in items.to_dict("records")}


def build_plan(data: SalesData, settings: PlanSettings) -> PlanResult:
    as_of = settings.as_of or default_as_of(data.last_date)
    master = _master_lookup(data.items)
    weekly = build_weekly(data.lines, as_of, extra_skus=sorted(master))
    abc = abc_classes(weekly.revenue if weekly.revenue.sum() > 0 else weekly.demand.sum(axis=1))

    sold = data.lines[data.lines["qty"] > 0]
    avg_rate = (sold.groupby("sku")["revenue"].sum() / sold.groupby("sku")["qty"].sum()).to_dict()
    end_monday = weekly.week_starts[-1] + timedelta(days=7) if weekly.week_starts else as_of

    lines: list[PlanLine] = []
    agg_err = agg_naive = agg_actual = 0.0
    for i, sku in enumerate(weekly.skus):
        y = weekly.demand[i]
        nonzero = np.nonzero(y > 0)[0]
        series = y[nonzero[0] :] if len(nonzero) else y[:0]  # start each item at its first sale
        cls = demand_class(series)
        fc = forecast_series(series, cls, settings.horizon_weeks)

        m = master.get(sku, {})
        lead = max(_num(m.get("lead_time_days"), settings.default_lead_time_days), 1.0)
        lead_sd = max(_num(m.get("lead_time_sd_days"), settings.default_lead_time_sd_days), 0.0)
        review = settings.review_days
        cover_weeks = max(1, math.ceil((lead + review) / 7.0))
        weekly_rate = float(fc.forecast[:cover_weeks].mean()) if len(fc.forecast) else 0.0
        unit_cost = _num(m.get("unit_cost"), float(avg_rate.get(sku, 0.0) or 0.0))

        last = weekly.last_sale[i]
        weeks_since = None if last is None else max(0, (end_monday - last).days // 7)
        sl = settings.service_level(abc[i])
        res = decide(
            PolicyInput(
                weekly_demand=weekly_rate,
                sigma_weekly=fc.sigma,
                lead_time_days=lead,
                lead_time_sd_days=lead_sd,
                review_days=review,
                service_level=sl,
                on_hand=max(_num(m.get("on_hand"), 0.0), 0.0),
                on_order=max(_num(m.get("on_order"), 0.0), 0.0),
                backorders=max(_num(m.get("backorders"), 0.0), 0.0),
                moq=max(_num(m.get("moq"), 0.0), 0.0),
                case_pack=max(_num(m.get("case_pack"), 1.0), 1.0),
                unit_cost=max(unit_cost, 0.0),
                weeks_since_sale=weeks_since,
                dead_stock_weeks=settings.dead_stock_weeks,
                holding_rate=settings.holding_rate,
                ordering_cost=settings.ordering_cost,
            )
        )

        if len(fc.holdout_actual):
            agg_err += fc.abs_error
            agg_naive += fc.naive_abs_error
            agg_actual += fc.actual_total

        history = y[-HISTORY_WEEKS_IN_DETAIL:]
        hist_start = weekly.week_starts[-len(history)] if len(history) else None
        detail = {
            "history_start": hist_start.isoformat() if hist_start else None,
            "history": [_r(v, 3) for v in history],
            "forecast": [_r(v, 3) for v in fc.forecast],
            "forecast_start": end_monday.isoformat(),
            "holdout_actual": [_r(v, 3) for v in fc.holdout_actual],
            "holdout_pred": [_r(v, 3) for v in fc.holdout_pred],
            "naive_pred": [_r(v, 3) for v in fc.naive_pred],
            "params": {k: _r(v) for k, v in fc.params.items()},
            "model_reason": fc.reason,
            "sigma_weekly": _r(fc.sigma),
            "z": _r(res.z),
            "lead_time_demand": _r(res.lead_time_demand),
            "cover_weeks": cover_weeks,
            "weeks_of_history": fc.n_weeks,
            "in_master": bool(m),
        }
        lines.append(
            PlanLine(
                sku=sku,
                item_name=str(m.get("item_name") or weekly.item_names.get(sku, sku)),
                supplier=str(m.get("supplier") or "Unassigned") or "Unassigned",
                abc=abc[i],
                xyz=xyz_class(series),
                demand_class=cls,
                model=fc.model,
                status=res.status,
                order_qty=res.order_qty,
                order_value=res.order_value,
                unit_cost=max(unit_cost, 0.0),
                weekly_forecast=weekly_rate,
                daily_demand=res.daily_demand,
                lead_time_days=lead,
                lead_time_sd_days=lead_sd,
                service_level=sl,
                safety_stock=res.safety_stock,
                reorder_point=res.reorder_point,
                order_up_to=res.order_up_to,
                on_hand=max(_num(m.get("on_hand"), 0.0), 0.0),
                on_order=max(_num(m.get("on_order"), 0.0), 0.0),
                backorders=max(_num(m.get("backorders"), 0.0), 0.0),
                inventory_position=res.inventory_position,
                days_of_cover=res.days_of_cover,
                eoq=res.eoq,
                holdout_wape=fc.wape,
                naive_wape=fc.naive_wape,
                last_sale=last.isoformat() if last else None,
                reason=res.reason,
                detail=detail,
            )
        )

    order = {s: k for k, s in enumerate(STATUSES)}
    lines.sort(key=lambda ln: (order[ln.status], -ln.order_value, ln.sku))
    summary = _summary(lines, weekly.week_starts, agg_err, agg_naive, agg_actual)
    return PlanResult(
        as_of=as_of, engine_version=ENGINE_VERSION, settings=settings.to_dict(), lines=lines, summary=summary
    )


def _summary(lines: list[PlanLine], weeks: list[date], err: float, naive: float, actual: float) -> dict[str, Any]:
    counts = {s: 0 for s in STATUSES}
    for ln in lines:
        counts[ln.status] += 1
    to_order = [ln for ln in lines if ln.order_qty > 0]
    models: dict[str, int] = {}
    for ln in lines:
        models[ln.model] = models.get(ln.model, 0) + 1
    wape = err / actual if actual > 0 else None
    naive_wape = naive / actual if actual > 0 else None
    improvement = (1 - wape / naive_wape) if wape is not None and naive_wape else None
    return {
        "skus": len(lines),
        "weeks": len(weeks),
        "history_from": weeks[0].isoformat() if weeks else None,
        "history_to": (weeks[-1] + timedelta(days=6)).isoformat() if weeks else None,
        "status_counts": counts,
        "lines_to_order": len(to_order),
        "order_value": _r(sum(ln.order_value for ln in to_order), 2),
        "suppliers_to_order": len({ln.supplier for ln in to_order}),
        "dead_stock_value": _r(sum(ln.on_hand * ln.unit_cost for ln in lines if ln.status == "DEAD"), 2),
        "overstock_value": _r(sum(ln.on_hand * ln.unit_cost for ln in lines if ln.status == "OVERSTOCK"), 2),
        "inventory_value": _r(sum(ln.on_hand * ln.unit_cost for ln in lines), 2),
        "models": dict(sorted(models.items())),
        "backtest": {"wape": _r(wape), "naive_wape": _r(naive_wape), "improvement": _r(improvement)},
    }


def purchase_orders(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group order lines by supplier (input: PlanLine dicts)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for ln in lines:
        if (ln.get("order_qty") or 0) > 0:
            groups.setdefault(str(ln.get("supplier") or "Unassigned"), []).append(ln)
    out = []
    for supplier in sorted(groups):
        items = sorted(groups[supplier], key=lambda x: (x["status"] != "URGENT", x["sku"]))
        out.append(
            {
                "supplier": supplier,
                "lines": len(items),
                "urgent": sum(1 for x in items if x["status"] == "URGENT"),
                "value": round(sum(float(x.get("order_value") or 0) for x in items), 2),
                "items": [
                    {k: x[k] for k in ("sku", "item_name", "order_qty", "unit_cost", "order_value", "status")}
                    for x in items
                ],
            }
        )
    return out
