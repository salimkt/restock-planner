"""Classical, deterministic weekly demand forecasting.

Every model is a short recursion over the series. Parameters come from a fixed grid, chosen by the lowest
in-sample one-step SSE (first grid point wins ties). The model is chosen on a holdout window by MAE, and a
more complex model must beat the current best by ``SWITCH_MARGIN`` to be picked. Same input, same output.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

import numpy as np

SEASON = 52
HOLDOUT_MAX = 12
MIN_HOLDOUT_SERIES = 12
SWITCH_MARGIN = 0.02
SIGMA_FLOOR_SHARE = 0.10
NAIVE_WINDOW = 8

Forecaster = Callable[[int], np.ndarray]

SES_ALPHAS = (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)
HOLT_GRID = tuple((a, b, p) for a in (0.1, 0.2, 0.3, 0.5) for b in (0.05, 0.1, 0.2) for p in (0.9, 0.98))
HW_GRID = tuple((a, b, g) for a in (0.1, 0.3) for b in (0.0, 0.05) for g in (0.1, 0.3))
CROSTON_ALPHAS = (0.05, 0.1, 0.2, 0.3)
TSB_GRID = tuple((a, b) for a in (0.05, 0.1, 0.2, 0.3) for b in (0.05, 0.1, 0.2, 0.3))

# Order used to break ties and to prefer simpler models.
SIMPLICITY = ("naive_mean", "ses", "seasonal_naive", "croston", "sba", "tsb", "holt_damped", "hw_additive")


@dataclass(frozen=True)
class Fit:
    model: str
    params: tuple[tuple[str, float], ...]
    sse: float
    predict: Forecaster = field(compare=False, repr=False)


@dataclass(frozen=True)
class ForecastResult:
    model: str
    params: dict[str, float]
    forecast: np.ndarray  # next horizon weeks
    sigma: float  # weekly forecast error SD used for safety stock
    n_weeks: int
    holdout_actual: np.ndarray
    holdout_pred: np.ndarray
    naive_pred: np.ndarray
    reason: str

    @property
    def abs_error(self) -> float:
        return float(np.abs(self.holdout_actual - self.holdout_pred).sum())

    @property
    def naive_abs_error(self) -> float:
        return float(np.abs(self.holdout_actual - self.naive_pred).sum())

    @property
    def actual_total(self) -> float:
        return float(np.abs(self.holdout_actual).sum())

    @property
    def wape(self) -> float | None:
        total = self.actual_total
        return self.abs_error / total if total > 0 else None

    @property
    def naive_wape(self) -> float | None:
        total = self.actual_total
        return self.naive_abs_error / total if total > 0 else None


def _clip(values: Iterable[float]) -> np.ndarray:
    out: np.ndarray = np.maximum(np.fromiter(values, dtype=float), 0.0)
    return out


# --------------------------------------------------------------------------- model recursions
def naive_mean(y: Sequence[float]) -> Fit:
    window = list(y[-NAIVE_WINDOW:]) or [0.0]
    level = sum(window) / len(window)
    return Fit("naive_mean", (("window", float(NAIVE_WINDOW)),), math.nan, lambda h: np.full(h, max(level, 0.0)))


def seasonal_naive(y: Sequence[float], m: int = SEASON) -> Fit:
    n = len(y)
    last = [float(v) for v in y[n - m :]]
    return Fit("seasonal_naive", (("m", float(m)),), math.nan, lambda h: _clip(last[i % m] for i in range(h)))


def ses(y: Sequence[float], alpha: float) -> Fit:
    k = min(4, len(y))
    level = sum(y[:k]) / k
    sse = 0.0
    for v in y:
        err = v - level
        sse += err * err
        level += alpha * err
    final = max(level, 0.0)
    return Fit("ses", (("alpha", alpha),), sse, lambda h: np.full(h, final))


def holt_damped(y: Sequence[float], alpha: float, beta: float, phi: float) -> Fit:
    n = len(y)
    level = float(y[0])
    k = min(4, n - 1)
    trend = (y[k] - y[0]) / k if k > 0 else 0.0
    sse = 0.0
    for t in range(1, n):
        fitted = level + phi * trend
        err = y[t] - fitted
        sse += err * err
        level = fitted + alpha * err
        trend = phi * trend + alpha * beta * err
    lvl, trd = level, trend

    def predict(h: int) -> np.ndarray:
        out = []
        damp = 0.0
        power = 1.0
        for _ in range(h):
            power *= phi
            damp += power
            out.append(lvl + damp * trd)
        return _clip(out)

    return Fit("holt_damped", (("alpha", alpha), ("beta", beta), ("phi", phi)), sse, predict)


def hw_additive(y: Sequence[float], alpha: float, beta: float, gamma: float, m: int = SEASON) -> Fit:
    n = len(y)
    first = sum(y[:m]) / m
    second = sum(y[m : 2 * m]) / m
    level = first
    trend = (second - first) / m
    season = [float(y[i]) - first for i in range(m)]
    sse = 0.0
    for t in range(m, n):
        s = season[t % m]
        fitted = level + trend + s
        err = y[t] - fitted
        sse += err * err
        level = level + trend + alpha * err
        trend = trend + alpha * beta * err
        season[t % m] = s + gamma * err
    lvl, trd, seas = level, trend, list(season)
    return Fit(
        "hw_additive",
        (("alpha", alpha), ("beta", beta), ("gamma", gamma)),
        sse,
        lambda h: _clip(lvl + (i + 1) * trd + seas[(n + i) % m] for i in range(h)),
    )


def croston(y: Sequence[float], alpha: float, sba: bool = False) -> Fit:
    name = "sba" if sba else "croston"
    factor = 1.0 - alpha / 2.0 if sba else 1.0
    nonzero = [i for i, v in enumerate(y) if v > 0]
    if not nonzero:
        return Fit(name, (("alpha", alpha),), 0.0, lambda h: np.zeros(h))
    first = nonzero[0]
    size = float(y[first])
    interval = float(first + 1)
    since = 1
    sse = 0.0
    for t in range(first + 1, len(y)):
        fitted = factor * size / interval
        err = y[t] - fitted
        sse += err * err
        if y[t] > 0:
            size += alpha * (y[t] - size)
            interval += alpha * (since - interval)
            since = 1
        else:
            since += 1
    rate = max(factor * size / interval, 0.0)
    return Fit(name, (("alpha", alpha),), sse, lambda h: np.full(h, rate))


def tsb(y: Sequence[float], alpha: float, beta: float) -> Fit:
    """Teunter-Syntetos-Babai: smooths demand probability every period, so obsolete items decay to 0."""
    nonzero = [v for v in y if v > 0]
    if not nonzero:
        return Fit("tsb", (("alpha", alpha), ("beta", beta)), 0.0, lambda h: np.zeros(h))
    prob = len(nonzero) / len(y)
    size = float(nonzero[0])
    sse = 0.0
    for v in y:
        fitted = prob * size
        err = v - fitted
        sse += err * err
        if v > 0:
            prob += beta * (1.0 - prob)
            size += alpha * (v - size)
        else:
            prob -= beta * prob
    rate = max(prob * size, 0.0)
    return Fit("tsb", (("alpha", alpha), ("beta", beta)), sse, lambda h: np.full(h, rate))


# --------------------------------------------------------------------------- fitting and selection
def _best(fits: Iterable[Fit]) -> Fit:
    best: Fit | None = None
    for fit in fits:
        if best is None or fit.sse < best.sse:
            best = fit
    assert best is not None
    return best


def fit_model(model: str, y: Sequence[float]) -> Fit:
    if model == "naive_mean":
        return naive_mean(y)
    if model == "seasonal_naive":
        return seasonal_naive(y)
    if model == "ses":
        return _best(ses(y, a) for a in SES_ALPHAS)
    if model == "holt_damped":
        return _best(holt_damped(y, a, b, p) for a, b, p in HOLT_GRID)
    if model == "hw_additive":
        return _best(hw_additive(y, a, b, g) for a, b, g in HW_GRID)
    if model == "croston":
        return _best(croston(y, a) for a in CROSTON_ALPHAS)
    if model == "sba":
        return _best(croston(y, a, sba=True) for a in CROSTON_ALPHAS)
    if model == "tsb":
        return _best(tsb(y, a, b) for a, b in TSB_GRID)
    raise ValueError(f"unknown model {model}")


def candidates(demand_class: str, n: int) -> list[str]:
    """Eligible models for a series of length n, in simplicity order."""
    if demand_class in ("intermittent", "lumpy"):
        pool = {"naive_mean", "ses", "croston", "sba", "tsb"}
    else:
        pool = {"naive_mean", "ses"}
        if n >= 16:
            pool.add("holt_damped")
        if n >= 2 * SEASON:
            pool.update({"seasonal_naive", "hw_additive"})
    return [m for m in SIMPLICITY if m in pool]


def forecast_series(y_in: np.ndarray, demand_class: str, horizon: int = 12) -> ForecastResult:
    y = [float(v) for v in y_in]
    n = len(y)
    empty = np.zeros(0)
    if n == 0 or demand_class == "none" or not any(v > 0 for v in y):
        return ForecastResult("zero", {}, np.zeros(horizon), 0.0, n, empty, empty, empty, "no demand in history")

    recent = y[-SEASON:]
    floor = SIGMA_FLOOR_SHARE * (sum(recent) / len(recent))

    if n < MIN_HOLDOUT_SERIES:
        fit = naive_mean(y)
        mean = sum(y) / n
        sd = math.sqrt(sum((v - mean) ** 2 for v in y) / n)
        return ForecastResult(
            "naive_mean",
            {"window": float(NAIVE_WINDOW)},
            fit.predict(horizon),
            max(sd, floor),
            n,
            empty,
            empty,
            empty,
            f"only {n} weeks of history: mean of the last {NAIVE_WINDOW} weeks",
        )

    h = min(HOLDOUT_MAX, n // 4)
    train, test = y[:-h], np.asarray(y[-h:])
    naive_pred = naive_mean(train).predict(h)

    best_model = ""
    best_mae = math.inf
    best_pred = naive_pred
    scores: dict[str, float] = {}
    for model in candidates(demand_class, len(train)):
        pred = fit_model(model, train).predict(h)
        mae = float(np.abs(test - pred).mean())
        scores[model] = mae
        if not best_model or mae < best_mae * (1.0 - SWITCH_MARGIN):
            best_model, best_mae, best_pred = model, mae, pred

    final = fit_model(best_model, y)
    errors = test - best_pred
    sigma = max(float(np.sqrt(np.mean(errors**2))), floor)
    ranked = ", ".join(f"{m} {scores[m]:.2f}" for m in sorted(scores, key=lambda k: (scores[k], k)))
    reason = f"{best_model} chosen on a {h}-week holdout ({demand_class} demand); holdout MAE: {ranked}"
    return ForecastResult(
        best_model, dict(final.params), final.predict(horizon), sigma, n, test, best_pred, naive_pred, reason
    )
