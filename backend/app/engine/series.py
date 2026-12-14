"""Daily sales lines -> weekly demand matrix on a fixed Monday-start calendar."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


@dataclass(frozen=True)
class WeeklyDemand:
    skus: list[str]
    week_starts: list[date]  # Monday of each full week, oldest first
    demand: np.ndarray  # shape (n_skus, n_weeks), net of returns, floored at 0
    revenue: np.ndarray  # shape (n_skus,), over the whole history
    last_sale: list[date | None]  # last date with positive sales (any week, incl. partial)
    item_names: dict[str, str]
    as_of: date


def default_as_of(last_sale_date: date) -> date:
    """The day after the last sale."""
    return last_sale_date + timedelta(days=1)


def build_weekly(lines: pd.DataFrame, as_of: date, extra_skus: list[str] | None = None) -> WeeklyDemand:
    """Aggregate to full ISO weeks that end on or before ``as_of``.

    The week that contains ``as_of`` is partial and is left out of the demand matrix, so a planning date in
    mid-week does not show up as a low-demand week. Lines dated on or after ``as_of`` are ignored.
    """
    end_monday = monday(as_of)
    data = lines[lines["date"] < pd.Timestamp(as_of)]
    skus = sorted(set(data["sku"].unique()) | set(extra_skus or []))
    if data.empty:
        start_monday = end_monday - timedelta(days=7)
    else:
        start_monday = monday(pd.Timestamp(data["date"].min()).date())
    n_weeks = max(0, (end_monday - start_monday).days // 7)
    week_starts = [start_monday + timedelta(days=7 * i) for i in range(n_weeks)]

    index = {s: i for i, s in enumerate(skus)}
    demand = np.zeros((len(skus), n_weeks), dtype=float)
    revenue = np.zeros(len(skus), dtype=float)
    last_sale: list[date | None] = [None] * len(skus)
    names: dict[str, str] = {}

    if not data.empty:
        days = (data["date"].dt.normalize() - pd.Timestamp(start_monday)).dt.days.to_numpy()
        week_idx = days // 7
        rows = data["sku"].map(index).to_numpy()
        qty = data["qty"].to_numpy(dtype=float)
        in_full = week_idx < n_weeks
        np.add.at(demand, (rows[in_full], week_idx[in_full]), qty[in_full])
        np.add.at(revenue, rows, data["revenue"].to_numpy(dtype=float))
        positive = data[data["qty"] > 0]
        for sku, last in positive.groupby("sku")["date"].max().items():
            last_sale[index[str(sku)]] = pd.Timestamp(last).date()
        for sku, name in data.groupby("sku")["item_name"].first().items():
            names[str(sku)] = str(name)
    demand = np.clip(demand, 0.0, None)  # net returns above sales in a week count as zero demand
    revenue = np.clip(revenue, 0.0, None)
    return WeeklyDemand(
        skus=skus,
        week_starts=week_starts,
        demand=demand,
        revenue=revenue,
        last_sale=last_sale,
        item_names=names,
        as_of=as_of,
    )
