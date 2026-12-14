import math

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from app.engine.policy import STATUSES, PolicyInput, decide, eoq, round_order, safety_stock, z_for


def base(**kw):
    values = dict(
        weekly_demand=70.0,
        sigma_weekly=10.0,
        lead_time_days=7.0,
        lead_time_sd_days=0.0,
        review_days=7,
        service_level=0.95,
        on_hand=60.0,
        on_order=0.0,
        backorders=0.0,
        moq=0.0,
        case_pack=1.0,
        unit_cost=50.0,
        weeks_since_sale=0,
        dead_stock_weeks=13,
    )
    values.update(kw)
    return PolicyInput(**values)


def test_z_values():
    assert z_for(0.95) == pytest.approx(1.6449, abs=1e-4)
    assert z_for(0.98) == pytest.approx(2.0537, abs=1e-4)


def test_safety_stock_hand_calculation():
    # sigma_w 10, cover 14 days -> sqrt(2 * 100) = 14.142; z 1.645 -> 23.26
    assert safety_stock(1.645, 10.0, 14.0, 5.0, 0.0) == pytest.approx(23.263, abs=1e-3)
    # adding lead-time variability: 200 + 5^2 * 2^2 = 300 -> sqrt 17.32
    assert safety_stock(1.645, 10.0, 14.0, 5.0, 2.0) == pytest.approx(1.645 * math.sqrt(300), abs=1e-9)


@pytest.mark.parametrize(
    ("raw", "moq", "pack", "expected"),
    [
        (42.6, 0, 12, 48),
        (42.6, 60, 12, 60),
        (10, 50, 12, 60),
        (0, 10, 6, 0),
        (-3, 10, 6, 0),
        (7.0, 0, 1, 7),
        (12.0, 0, 12, 12),
    ],
)
def test_round_order(raw, moq, pack, expected):
    assert round_order(raw, moq, pack) == expected


def test_worked_example_from_design_doc():
    # d = 10/day, L = 7, R = 7, sigma_w = 10, 95% -> SS 23.26, ROP 93.26, up-to 163.26
    res = decide(base(case_pack=12.0))
    assert res.status == "URGENT"  # 60 on hand lasts 6 days < 7-day lead time
    assert res.safety_stock == pytest.approx(23.26, abs=0.01)
    assert res.reorder_point == pytest.approx(93.26, abs=0.01)
    assert res.order_up_to == pytest.approx(163.26, abs=0.01)
    assert res.order_qty == 108  # 163.26 - 60 = 103.26 -> case pack 12 -> 108
    assert res.order_value == 108 * 50
    assert "case pack 12" in res.reason and "ROP 93" in res.reason


def test_order_when_position_below_rop_but_enough_cover():
    res = decide(base(on_hand=80.0))  # 8 days of cover >= 7-day lead time
    assert res.status == "ORDER"
    assert res.order_qty == pytest.approx(84)  # ceil(163.26 - 80)


def test_ok_and_overstock():
    assert decide(base(on_hand=120.0)).status == "OK"
    over = decide(base(on_hand=2000.0))
    assert over.status == "OVERSTOCK" and over.order_qty == 0


def test_dead_and_no_demand():
    dead = decide(base(weekly_demand=0.0, on_hand=40.0, weeks_since_sale=20))
    assert dead.status == "DEAD" and dead.order_qty == 0
    never = decide(base(weekly_demand=0.0, on_hand=0.0, weeks_since_sale=None))
    assert never.status == "NO_DEMAND"


def test_on_order_counts_towards_position():
    res = decide(base(on_hand=60.0, on_order=60.0))
    assert res.inventory_position == 120.0
    assert res.status == "OK"


def test_eoq():
    assert eoq(1000, 50, 10, 0.25) == pytest.approx(math.sqrt(2 * 1000 * 50 / 2.5))
    assert eoq(1000, 0, 10, 0.25) is None


inputs = st.builds(
    PolicyInput,
    weekly_demand=st.floats(0, 5000),
    sigma_weekly=st.floats(0, 2000),
    lead_time_days=st.floats(1, 120),
    lead_time_sd_days=st.floats(0, 30),
    review_days=st.integers(1, 30),
    service_level=st.floats(0.5, 0.999),
    on_hand=st.floats(0, 1e5),
    on_order=st.floats(0, 1e4),
    backorders=st.floats(0, 1e3),
    moq=st.floats(0, 500),
    case_pack=st.sampled_from([1.0, 6.0, 10.0, 12.0, 24.0, 48.0]),
    unit_cost=st.floats(0, 1e4),
    weeks_since_sale=st.one_of(st.none(), st.integers(0, 200)),
    dead_stock_weeks=st.integers(4, 52),
)


@settings(max_examples=300, deadline=None)
@given(inputs)
def test_policy_invariants(p):
    res = decide(p)
    assert res.status in STATUSES
    assert res.order_qty >= 0
    assert res.safety_stock >= 0
    assert res.reorder_point <= res.order_up_to + 1e-9
    if res.order_qty > 0:
        assert res.status in ("URGENT", "ORDER")
        assert res.order_qty / p.case_pack == pytest.approx(round(res.order_qty / p.case_pack))
        assert res.order_qty + 1e-9 >= p.moq
        assert res.inventory_position + res.order_qty >= res.order_up_to - 1e-6
    else:
        assert res.status != "URGENT" or res.order_up_to <= res.inventory_position + 1e-9


@settings(max_examples=200, deadline=None)
@given(inputs, st.floats(0.5, 0.99), st.floats(0.001, 0.009))
def test_safety_stock_rises_with_service_level(p, low, step):
    assume(p.weekly_demand > 0 or p.sigma_weekly > 0)
    a = decide(PolicyInput(**{**p.__dict__, "service_level": low}))
    b = decide(PolicyInput(**{**p.__dict__, "service_level": low + step}))
    assert b.safety_stock >= a.safety_stock - 1e-9
