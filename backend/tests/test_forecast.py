import math

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine import forecast as fc
from app.engine.classify import demand_class

MODELS = {"zero", *fc.SIMPLICITY}


def test_ses_constant_series_has_zero_error_and_flat_forecast():
    fit = fc.fit_model("ses", [10.0] * 30)
    assert fit.sse == pytest.approx(0.0)
    assert np.allclose(fit.predict(4), 10.0)


def test_croston_hand_computed_rate_and_sba_correction():
    # Demand of 3 every third week: size 3, interval 3 -> rate 1.0; SBA multiplies by (1 - alpha/2).
    y = [0, 0, 3, 0, 0, 3, 0, 0, 3, 0, 0, 3]
    c = fc.croston(y, 0.1)
    s = fc.croston(y, 0.1, sba=True)
    assert c.predict(1)[0] == pytest.approx(1.0)
    assert s.predict(1)[0] == pytest.approx(0.95)


def test_seasonal_naive_repeats_last_season():
    season = list(range(1, 53))
    fit = fc.seasonal_naive([float(v) for v in season * 2])
    assert fit.predict(3).tolist() == [1.0, 2.0, 3.0]
    assert fit.predict(54)[52] == 1.0


def test_holt_winters_recovers_a_clean_seasonal_pattern():
    pattern = [20 + 10 * math.sin(2 * math.pi * k / 52) for k in range(52)]
    y = pattern * 3
    best = fc.fit_model("hw_additive", y)
    assert np.allclose(best.predict(52), pattern, atol=0.5)


def test_holt_damped_follows_a_trend():
    y = [float(10 + 2 * t) for t in range(40)]
    pred = fc.fit_model("holt_damped", y).predict(5)
    assert pred[0] > y[-1]
    assert np.all(np.diff(pred) > 0)


def test_tsb_decays_for_an_item_that_stopped_selling():
    y = [5.0, 0, 4, 0, 6, 0, 5, 3] + [0.0] * 30
    tsb = fc.fit_model("tsb", y).predict(1)[0]
    croston = fc.fit_model("croston", y).predict(1)[0]
    assert tsb < croston
    assert tsb < 1.0


def test_candidates_depend_on_class_and_length():
    assert "hw_additive" in fc.candidates("smooth", 104)
    assert "hw_additive" not in fc.candidates("smooth", 103)
    assert "croston" in fc.candidates("lumpy", 50)
    assert "holt_damped" not in fc.candidates("intermittent", 200)
    assert fc.candidates("smooth", 20)[0] == "naive_mean"  # simplicity order


def test_short_history_uses_naive_mean_with_sd():
    res = fc.forecast_series(np.array([4.0, 6.0, 5.0]), "smooth", 6)
    assert res.model == "naive_mean"
    assert res.forecast.tolist() == [5.0] * 6
    assert res.sigma == pytest.approx(math.sqrt(2 / 3))


def test_no_demand_gives_zero_forecast():
    res = fc.forecast_series(np.zeros(30), "none", 12)
    assert res.model == "zero"
    assert res.forecast.sum() == 0
    assert res.sigma == 0


def test_forecast_is_deterministic():
    rng = np.random.default_rng(3)
    y = rng.poisson(8, size=130).astype(float)
    a = fc.forecast_series(y, demand_class(y), 12)
    b = fc.forecast_series(y.copy(), demand_class(y), 12)
    assert a.model == b.model and a.reason == b.reason
    assert a.forecast.tobytes() == b.forecast.tobytes()
    assert a.sigma == b.sigma


def test_sigma_is_floored_at_ten_percent_of_mean_demand():
    y = np.full(60, 10.0)
    res = fc.forecast_series(y, "smooth", 12)
    assert res.sigma == pytest.approx(1.0)


series = st.lists(
    st.floats(min_value=0, max_value=5000, allow_nan=False, allow_infinity=False), min_size=0, max_size=160
)


@settings(max_examples=150, deadline=None)
@given(series, st.integers(min_value=4, max_value=26))
def test_forecast_properties(values, horizon):
    y = np.asarray(values, dtype=float)
    res = fc.forecast_series(y, demand_class(y), horizon)
    assert res.model in MODELS
    assert len(res.forecast) == horizon
    assert np.all(np.isfinite(res.forecast))
    assert np.all(res.forecast >= 0)
    assert math.isfinite(res.sigma) and res.sigma >= 0
    if res.wape is not None:
        assert res.wape >= 0


@settings(max_examples=60, deadline=None)
@given(
    st.lists(st.integers(min_value=0, max_value=50), min_size=12, max_size=120),
    st.sampled_from([0.25, 0.5, 2.0, 4.0, 8.0]),
)
def test_forecast_scales_with_demand(values, factor):
    """Scaling every observation scales the forecast by the same factor (all models are linear in y).

    Powers of two scale IEEE floats exactly, so grid and model choices must not change at all."""
    y = np.asarray(values, dtype=float)
    cls = demand_class(y)
    base = fc.forecast_series(y, cls, 8)
    scaled = fc.forecast_series(y * factor, cls, 8)
    assert scaled.model == base.model
    assert np.allclose(scaled.forecast, base.forecast * factor, rtol=1e-6, atol=1e-6)
