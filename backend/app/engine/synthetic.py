"""Seeded synthetic distributor data, written in a Tally-style sales register layout.

The output deliberately contains the mess real exports have (a title row, credit notes, cancelled
vouchers, receipts, duplicate rows, mixed date formats) so the demo exercises the ingest rules.
All names are fictional.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

CATEGORIES = [
    ("Sunflower Oil 1L Pouch", 160.0, 12),
    ("Matta Rice 10kg Bag", 620.0, 1),
    ("Tea Dust 250g", 125.0, 24),
    ("Detergent Powder 1kg", 110.0, 12),
    ("Marie Biscuits 200g", 30.0, 48),
    ("Toilet Soap 4x100g", 150.0, 12),
    ("Coconut Oil 500ml", 140.0, 24),
    ("Toor Dal 1kg", 165.0, 10),
    ("Wheat Atta 5kg", 260.0, 4),
    ("Instant Coffee 100g", 280.0, 12),
    ("Dishwash Bar 300g", 35.0, 36),
    ("Floor Cleaner 1L", 190.0, 12),
    ("Sugar 1kg", 46.0, 25),
    ("Salt 1kg", 24.0, 25),
    ("Chilli Powder 500g", 120.0, 20),
    ("Turmeric Powder 200g", 55.0, 40),
    ("Toothpaste 150g", 95.0, 24),
    ("Shampoo Sachet x16", 32.0, 50),
    ("Rava 1kg", 58.0, 20),
    ("Vermicelli 400g", 45.0, 30),
]
SUPPLIERS = [
    ("Supplier North", 7, 1.5),
    ("Supplier Coast", 10, 2.5),
    ("Supplier Hills", 14, 3.0),
    ("Supplier Metro", 5, 1.0),
    ("Supplier Delta", 21, 5.0),
]
PARTIES = [f"Retailer {i:03d}" for i in range(1, 61)]


@dataclass(frozen=True)
class SyntheticDataset:
    sales_csv: bytes
    items_csv: bytes
    as_of: date
    n_skus: int
    weeks: int


def _festival_lift(week_start: date) -> float:
    """Kerala-style calendar: Onam (late Aug-Sep), Diwali (Oct-Nov), Christmas, monsoon dip (Jun-Jul)."""
    m, d = week_start.month, week_start.day
    if (m == 8 and d >= 20) or (m == 9 and d <= 10):
        return 1.45
    if (m == 10 and d >= 20) or (m == 11 and d <= 10):
        return 1.30
    if m == 12 and 15 <= d <= 31:
        return 1.20
    if m in (6, 7):
        return 0.85
    return 1.0


def generate(n_skus: int = 120, weeks: int = 156, seed: int = 7, start: date = date(2023, 12, 4)) -> SyntheticDataset:
    if start.weekday() != 0:
        raise ValueError("start must be a Monday")
    rng = np.random.default_rng(seed)
    week_starts = [start + timedelta(days=7 * w) for w in range(weeks)]
    lift = np.array([_festival_lift(w) for w in week_starts])
    rows: list[tuple[str, str, str, str, str, float, float]] = []
    items: list[dict[str, object]] = []
    voucher = 1

    for k in range(n_skus):
        base_name, price, pack = CATEGORIES[k % len(CATEGORIES)]
        variant = k // len(CATEGORIES)
        name = base_name if variant == 0 else f"{base_name} (Brand {chr(65 + variant)})"
        sku = f"SKU-{k + 1:04d}"
        supplier, lead, lead_sd = SUPPLIERS[int(rng.integers(len(SUPPLIERS)))]
        kind = rng.choice(
            ["smooth", "smooth", "smooth", "intermittent", "lumpy", "obsolete", "new"],
            p=[0.22, 0.2, 0.15, 0.2, 0.1, 0.06, 0.07],
        )
        level = float(rng.lognormal(mean=3.0, sigma=0.9))
        trend = float(rng.uniform(-0.25, 0.35))
        seasonal = float(rng.uniform(0.0, 1.0))
        t = np.arange(weeks) / weeks
        mean = level * (1 + trend * t) * (1 + seasonal * (lift - 1))
        if kind == "smooth":
            demand = rng.gamma(shape=6.0, scale=mean / 6.0)
        elif kind == "intermittent":
            occurs = rng.random(weeks) < rng.uniform(0.15, 0.45)
            demand = np.where(occurs, rng.poisson(lam=max(level / 2, 2.0), size=weeks) + 1, 0)
        elif kind == "lumpy":
            occurs = rng.random(weeks) < rng.uniform(0.1, 0.3)
            demand = np.where(occurs, rng.lognormal(np.log(max(level, 3.0)), 0.9, size=weeks), 0)
        elif kind == "obsolete":
            stop = int(weeks - rng.integers(16, 40))
            demand = rng.gamma(shape=4.0, scale=mean / 4.0)
            demand[stop:] = 0
        else:  # new item launched in the last 10-40 weeks
            launch = int(weeks - rng.integers(10, 40))
            demand = rng.gamma(shape=5.0, scale=mean / 5.0)
            demand[:launch] = 0
        demand = np.round(np.asarray(demand, dtype=float))

        for w, qty in enumerate(demand):
            remaining = int(qty)
            while remaining > 0:
                part = remaining if remaining <= 3 else int(rng.integers(1, remaining + 1))
                day = week_starts[w] + timedelta(days=int(rng.integers(0, 6)))
                rate = round(price * float(rng.uniform(0.95, 1.03)), 2)
                party = PARTIES[int(rng.integers(len(PARTIES)))]
                rows.append((day.isoformat(), party, "Sales", f"S/{voucher:06d}", name, float(part), rate))
                voucher += 1
                remaining -= part

        weekly_mean = float(demand[-12:].mean()) if weeks >= 12 else float(demand.mean())
        cover_target = weekly_mean * (lead + 7) / 7
        profile = rng.choice(["low", "ok", "high"], p=[0.35, 0.45, 0.2])
        factor = {"low": rng.uniform(0.1, 0.9), "ok": rng.uniform(1.2, 2.2), "high": rng.uniform(4, 9)}[str(profile)]
        on_hand = round(cover_target * float(factor))
        if kind == "obsolete":
            on_hand = int(rng.integers(20, 120))
        on_order = int(pack * rng.integers(1, 4)) if rng.random() < 0.15 else 0
        items.append(
            {
                "Item Code": sku,
                "Stock Item": name,
                "Supplier": supplier,
                "Cost Price": round(price * 0.82, 2),
                "Lead Time Days": lead,
                "Lead Time SD": lead_sd,
                "MOQ": int(pack * 2) if rng.random() < 0.3 else 0,
                "Case Pack": pack,
                "Closing Stock": on_hand,
                "On Order": on_order,
            }
        )

    sales = pd.DataFrame(rows, columns=["Date", "Particulars", "Vch Type", "Vch No.", "Stock Item", "Quantity", "Rate"])
    sales["Value"] = (sales["Quantity"] * sales["Rate"]).round(2)

    # Real-world mess: returns, cancellations, non-sales vouchers, duplicates, Indian date formats.
    n = len(sales)
    pick = rng.choice(n, size=max(1, n // 200), replace=False)
    returns = sales.iloc[pick].copy()
    returns["Vch Type"] = "Credit Note"
    returns["Quantity"] = (returns["Quantity"] / 2).clip(lower=1).round()
    returns["Value"] = (returns["Quantity"] * returns["Rate"]).round(2)
    cancelled = sales.iloc[rng.choice(n, size=max(1, n // 400), replace=False)].copy()
    cancelled["Vch Type"] = "Sales (Cancelled)"
    receipts = sales.iloc[rng.choice(n, size=max(1, n // 500), replace=False)].copy()
    receipts["Vch Type"] = "Receipt"
    dupes = sales.iloc[rng.choice(n, size=max(1, n // 300), replace=False)].copy()
    sales = pd.concat([sales, returns, cancelled, receipts, dupes], ignore_index=True)
    sales = sales.sort_values(["Date", "Vch No."], kind="stable").reset_index(drop=True)
    indian = rng.random(len(sales)) < 0.5
    as_dt = pd.to_datetime(sales["Date"], format="%Y-%m-%d")
    sales["Date"] = np.where(indian, as_dt.dt.strftime("%d-%m-%Y"), sales["Date"])

    buf = io.StringIO()
    buf.write("Demo Distributors Pvt Ltd - Sales Register (synthetic)\n")
    sales.to_csv(buf, index=False)
    items_buf = io.StringIO()
    pd.DataFrame(items).to_csv(items_buf, index=False)
    as_of = start + timedelta(days=7 * weeks)
    return SyntheticDataset(
        sales_csv=buf.getvalue().encode(),
        items_csv=items_buf.getvalue().encode(),
        as_of=as_of,
        n_skus=n_skus,
        weeks=weeks,
    )
