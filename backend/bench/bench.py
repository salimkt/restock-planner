"""Benchmarks: engine throughput, forecast accuracy vs a naive baseline, API latency.

    python -m bench.bench            # writes ../docs/benchmarks.json and prints a markdown table

Scale tests build weekly series directly (one sales line per SKU-week) because a 5,000-SKU daily register
would exceed the upload limit; the engine path after ingest is identical.
"""

from __future__ import annotations

import json
import platform
import resource
import statistics
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.engine import ENGINE_VERSION, ingest, synthetic
from app.engine.ingest import SalesData
from app.engine.plan import build_plan
from app.engine.settings import PlanSettings

OUT = Path(__file__).resolve().parents[2] / "docs" / "benchmarks.json"


def weekly_dataset(n_skus: int, weeks: int = 156, seed: int = 1) -> SalesData:
    rng = np.random.default_rng(seed)
    start = date(2023, 1, 2)
    t = np.arange(weeks)
    season = 1 + 0.3 * np.sin(2 * np.pi * t / 52)
    rows_sku, rows_week, rows_qty = [], [], []
    for k in range(n_skus):
        level = rng.lognormal(3.0, 0.9)
        kind = k % 4
        if kind in (0, 1):
            y = rng.gamma(6.0, level * season / 6.0)
        elif kind == 2:
            y = np.where(rng.random(weeks) < 0.3, rng.poisson(max(level / 2, 2), weeks) + 1, 0)
        else:
            y = np.where(rng.random(weeks) < 0.2, rng.lognormal(np.log(max(level, 3)), 0.9, weeks), 0)
        y = np.round(y)
        nz = np.nonzero(y)[0]
        rows_sku.extend([f"SKU-{k:05d}"] * len(nz))
        rows_week.extend(nz.tolist())
        rows_qty.extend(y[nz].tolist())
    dates = pd.to_datetime([start + timedelta(days=7 * int(w)) for w in rows_week])
    lines = pd.DataFrame({"date": dates, "sku": rows_sku, "item_name": rows_sku, "qty": rows_qty})
    lines["revenue"] = lines["qty"] * 100.0
    items = pd.DataFrame(
        {
            "sku": [f"SKU-{k:05d}" for k in range(n_skus)],
            "item_name": [f"SKU-{k:05d}" for k in range(n_skus)],
            "supplier": [f"Supplier {k % 7}" for k in range(n_skus)],
            "unit_cost": 80.0,
            "lead_time_days": 14.0,
            "lead_time_sd_days": 3.0,
            "moq": 0.0,
            "case_pack": 12.0,
            "on_hand": rng.integers(0, 400, n_skus).astype(float),
            "on_order": 0.0,
            "backorders": 0.0,
        }
    )
    return SalesData(lines=lines, items=items, erp="canonical", quality={})


def peak_rss_mb() -> float:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024


def bench_engine() -> list[dict[str, object]]:
    out = []
    for n in (1000, 2500, 5000):
        data = weekly_dataset(n)
        as_of = date(2023, 1, 2) + timedelta(days=7 * 156)
        times = []
        plan = None
        for _ in range(2):
            t0 = time.perf_counter()
            plan = build_plan(data, PlanSettings(as_of=as_of))
            times.append(time.perf_counter() - t0)
        assert plan is not None
        bt = plan.summary["backtest"]
        out.append(
            {
                "skus": n,
                "weeks": 156,
                "plan_seconds_best": round(min(times), 2),
                "ms_per_sku": round(min(times) / n * 1000, 2),
                "wape": bt["wape"],
                "naive_wape": bt["naive_wape"],
                "improvement": bt["improvement"],
                "models": plan.summary["models"],
            }
        )
    return out


def bench_demo() -> dict[str, object]:
    t0 = time.perf_counter()
    demo = synthetic.generate()
    t1 = time.perf_counter()
    data = ingest.load(demo.sales_csv, "sales.csv", demo.items_csv, "items.csv")
    t2 = time.perf_counter()
    plan = build_plan(data, PlanSettings(as_of=demo.as_of))
    t3 = time.perf_counter()
    return {
        "skus": demo.n_skus,
        "weeks": demo.weeks,
        "register_rows": data.quality["rows_in"],
        "register_mb": round(len(demo.sales_csv) / 1e6, 2),
        "ingest_seconds": round(t2 - t1, 2),
        "plan_seconds": round(t3 - t2, 2),
        "generate_seconds": round(t1 - t0, 2),
        "backtest": plan.summary["backtest"],
        "status_counts": plan.summary["status_counts"],
    }


def bench_api() -> dict[str, object]:
    from fastapi.testclient import TestClient

    from app import services
    from app.config import Settings
    from app.jobs import Worker
    from app.main import create_app

    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(database_url=f"sqlite:///{tmp}/bench.db", worker_enabled=False, log_level="ERROR")
        app = create_app(settings)
        with TestClient(app) as client:
            worker = Worker(
                app.state.db, settings, {services.PLAN_JOB: lambda d, j: services.run_plan_job(d, j, settings)}
            )
            key = client.post("/api/workspaces", json={"name": "bench"}).json()["api_key"]
            h = {"X-API-Key": key}
            t0 = time.perf_counter()
            ds = client.post("/api/datasets/demo", headers=h).json()
            t1 = time.perf_counter()
            plan = client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=h).json()
            t2 = time.perf_counter()
            worker.run_once()
            t3 = time.perf_counter()
            lat = []
            for i in range(200):
                s = time.perf_counter()
                r = client.get(
                    f"/api/plans/{plan['id']}/lines", params={"limit": 50, "offset": (i % 3) * 50}, headers=h
                )
                assert r.status_code == 200
                lat.append((time.perf_counter() - s) * 1000)
            lat.sort()
            return {
                "db": "sqlite (in-process TestClient, no network)",
                "demo_upload_ms": round((t1 - t0) * 1000),
                "plan_enqueue_ms": round((t2 - t1) * 1000, 1),
                "plan_job_ms": round((t3 - t2) * 1000),
                "lines_p50_ms": round(statistics.median(lat), 1),
                "lines_p95_ms": round(lat[int(len(lat) * 0.95) - 1], 1),
            }


def main() -> None:
    result = {
        "engine_version": ENGINE_VERSION,
        "machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}",
        "demo": bench_demo(),
        "scale": bench_engine(),
        "api": bench_api(),
        "peak_rss_mb": round(peak_rss_mb(), 1),
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
