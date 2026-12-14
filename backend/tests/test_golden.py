"""Golden-file tests: a committed input fixture must produce the committed plan.

Regenerate after an intended engine change (and bump ENGINE_VERSION):
    UPDATE_GOLDEN=1 pytest tests/test_golden.py
"""

import json
import math
import os
from datetime import date
from pathlib import Path

import pytest

from app.engine import ingest
from app.engine.plan import build_plan
from app.engine.settings import PlanSettings

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GOLDEN = HERE / "golden" / "plan_fixture.json"
AS_OF = date(2025, 12, 22)


def run_plan():
    data = ingest.load(
        (FIXTURES / "sales_small.csv").read_bytes(),
        "sales_small.csv",
        (FIXTURES / "items_small.csv").read_bytes(),
        "items_small.csv",
        as_of=AS_OF,
    )
    return build_plan(data, PlanSettings(as_of=AS_OF))


def assert_close(actual, expected, path="$"):
    if isinstance(expected, dict):
        assert isinstance(actual, dict), path
        assert sorted(actual) == sorted(expected), f"keys differ at {path}"
        for key in expected:
            assert_close(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), f"length differs at {path}"
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            assert_close(a, e, f"{path}[{i}]")
    elif isinstance(expected, float) and not isinstance(expected, bool):
        assert isinstance(actual, int | float), path
        assert math.isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-4), f"{path}: {actual} != {expected}"
    else:
        assert actual == expected, f"{path}: {actual!r} != {expected!r}"


def test_plan_matches_golden_file():
    plan = run_plan().to_dict()
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(exist_ok=True)
        GOLDEN.write_text(json.dumps(plan, sort_keys=True, indent=1, ensure_ascii=False) + "\n")
        pytest.skip("golden file updated")
    expected = json.loads(GOLDEN.read_text())
    assert_close(plan, expected)


def test_plan_is_byte_identical_across_runs():
    assert run_plan().digest() == run_plan().digest()


def test_golden_plan_sanity():
    plan = run_plan()
    statuses = {ln.status for ln in plan.lines}
    assert {"URGENT", "ORDER", "OK"} <= statuses
    for ln in plan.lines:
        assert ln.reason
        if ln.order_qty > 0:
            assert ln.status in ("URGENT", "ORDER")
    assert plan.summary["backtest"]["wape"] is not None
