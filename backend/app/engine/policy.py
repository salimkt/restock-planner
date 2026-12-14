"""Periodic-review, order-up-to inventory policy with explicit arithmetic for every number."""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist

STATUSES = ("URGENT", "ORDER", "OK", "OVERSTOCK", "DEAD", "NO_DEMAND")


@dataclass(frozen=True)
class PolicyInput:
    weekly_demand: float  # forecast demand per week over the cover window
    sigma_weekly: float  # SD of weekly forecast error
    lead_time_days: float
    lead_time_sd_days: float
    review_days: int
    service_level: float
    on_hand: float
    on_order: float
    backorders: float
    moq: float
    case_pack: float
    unit_cost: float
    weeks_since_sale: int | None  # None when the item never sold
    dead_stock_weeks: int
    holding_rate: float = 0.24
    ordering_cost: float = 0.0


@dataclass(frozen=True)
class PolicyResult:
    status: str
    order_qty: float
    order_value: float
    daily_demand: float
    lead_time_demand: float
    safety_stock: float
    reorder_point: float
    order_up_to: float
    inventory_position: float
    days_of_cover: float | None
    z: float
    eoq: float | None
    reason: str


def z_for(service_level: float) -> float:
    return NormalDist().inv_cdf(service_level)


def safety_stock(
    z: float, sigma_weekly: float, cover_days: float, daily_demand: float, lead_time_sd_days: float
) -> float:
    """SS = z * sqrt(cover/7 * sigma_w^2 + d_day^2 * sigma_L^2), cover = lead time + review period."""
    variance = (cover_days / 7.0) * sigma_weekly**2 + (daily_demand**2) * (lead_time_sd_days**2)
    return max(z, 0.0) * math.sqrt(max(variance, 0.0))


def round_order(raw: float, moq: float, case_pack: float) -> float:
    """Round up to the case pack, then lift to the MOQ (also rounded up to the case pack)."""
    if raw <= 0:
        return 0.0
    pack = case_pack if case_pack >= 1 else 1.0
    qty = math.ceil(raw / pack - 1e-9) * pack
    if moq > qty:
        qty = math.ceil(moq / pack - 1e-9) * pack
    return float(qty)


def eoq(annual_demand: float, ordering_cost: float, unit_cost: float, holding_rate: float) -> float | None:
    if ordering_cost <= 0 or unit_cost <= 0 or holding_rate <= 0 or annual_demand <= 0:
        return None
    return math.sqrt(2.0 * annual_demand * ordering_cost / (holding_rate * unit_cost))


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9 or abs(x) >= 100:
        return f"{round(x):,}"
    return f"{x:,.1f}"


def decide(p: PolicyInput) -> PolicyResult:
    lead = max(p.lead_time_days, 1.0)
    review = max(p.review_days, 1)
    cover = lead + review
    d_day = max(p.weekly_demand, 0.0) / 7.0
    z = z_for(p.service_level)
    ss = safety_stock(z, p.sigma_weekly, cover, d_day, max(p.lead_time_sd_days, 0.0))
    ltd = d_day * lead
    rop = ltd + ss
    up_to = d_day * cover + ss
    position = p.on_hand + p.on_order - p.backorders
    cover_days = p.on_hand / d_day if d_day > 0 else None
    econ = eoq(d_day * 365.0, p.ordering_cost, p.unit_cost, p.holding_rate)
    pct = f"{p.service_level * 100:.0f}%"

    def result(status: str, qty: float, reason: str) -> PolicyResult:
        return PolicyResult(
            status, qty, qty * max(p.unit_cost, 0.0), d_day, ltd, ss, rop, up_to, position, cover_days, z, econ, reason
        )

    never_sold = p.weeks_since_sale is None
    if d_day <= 0 and p.on_hand <= 0 and never_sold:
        return result("NO_DEMAND", 0.0, "No sales in the history and no stock on hand.")
    if p.on_hand > 0 and (never_sold or (p.weeks_since_sale or 0) >= p.dead_stock_weeks):
        since = "never sold" if never_sold else f"no sale for {p.weeks_since_sale} weeks"
        return result("DEAD", 0.0, f"DEAD: {_fmt(p.on_hand)} on hand, {since}. Do not reorder; clear the stock.")

    if d_day > 0 and position <= rop:
        raw = up_to - position
        qty = round_order(raw, p.moq, p.case_pack)
        steps = f"up-to {_fmt(up_to)} − position {_fmt(position)} = {_fmt(raw)}"
        if p.case_pack > 1:
            steps += f", case pack {_fmt(p.case_pack)}"
        if p.moq > 0:
            steps += f", MOQ {_fmt(p.moq)}"
        basis = f"(SS {_fmt(ss)} at {pct}, lead-time demand {_fmt(ltd)}, ROP {_fmt(rop)})"
        urgent = cover_days is not None and cover_days < lead
        if urgent:
            assert cover_days is not None
            return result(
                "URGENT",
                qty,
                f"URGENT: stock lasts {cover_days:.1f} days, lead time is {lead:.0f} days. "
                f"Order {_fmt(qty)} = {steps} {basis}.",
            )
        return result("ORDER", qty, f"ORDER {_fmt(qty)} = {steps} {basis}.")

    overstock_days = max(90.0, 3.0 * cover)
    if cover_days is not None and cover_days > overstock_days:
        return result(
            "OVERSTOCK",
            0.0,
            f"OVERSTOCK: {cover_days:.0f} days of cover against a {overstock_days:.0f}-day limit. Hold purchases.",
        )
    if d_day <= 0:
        return result("OK", 0.0, "No forecast demand; existing stock covers it.")
    return result(
        "OK", 0.0, f"OK: position {_fmt(position)} is above the reorder point {_fmt(rop)} (SS {_fmt(ss)} at {pct})."
    )
