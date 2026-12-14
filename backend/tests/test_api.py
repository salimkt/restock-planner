import io
import json
import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from app import services
from app.config import Settings
from app.db import make_engine
from app.jobs import Worker, backoff_seconds, claim
from app.main import create_app
from app.models import Job, PlanRun, utcnow

FIXTURES = Path(__file__).parent / "fixtures"


PG_URL = os.environ.get("TEST_DATABASE_URL")


def reset_postgres(url):
    """Give each test an empty database (tests run serially)."""
    engine = make_engine(url, pool_size=1)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    engine.dispose()


def make_settings(tmp_path, **kw):
    url = PG_URL or f"sqlite:///{tmp_path}/test.db"
    if PG_URL:
        reset_postgres(PG_URL)
    values = dict(
        database_url=url,
        worker_enabled=False,
        log_level="WARNING",
        rate_workspace_per_minute=1000,
        rate_upload_per_minute=1000,
        job_backoff_base_seconds=0.0,
    )
    values.update(kw)
    return Settings(**values)


@pytest.fixture
def ctx(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        worker = Worker(
            app.state.db,
            settings,
            {services.PLAN_JOB: lambda d, j: services.run_plan_job(d, j, settings)},
            on_dead=services.mark_plan_failed,
        )
        yield client, app, worker


def new_key(client, name="Test"):
    r = client.post("/api/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return {"X-API-Key": r.json()["api_key"]}


def demo_plan(client, worker, headers):
    ds = client.post("/api/datasets/demo", headers=headers).json()
    r = client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=headers)
    assert r.status_code == 202, r.text
    assert worker.run_once()
    plan = client.get(f"/api/plans/{r.json()['id']}", headers=headers).json()
    assert plan["status"] == "succeeded", plan
    return ds, plan


def test_health_and_root(ctx):
    client, _, _ = ctx
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["worker"] == "disabled"
    assert body["db"] == ("postgresql" if PG_URL else "sqlite")
    assert client.get("/").json()["docs"] == "/docs"


def test_auth_errors_use_one_shape(ctx):
    client, _, _ = ctx
    r = client.get("/api/workspace")
    assert r.status_code == 401
    err = r.json()["error"]
    assert err["code"] == "missing_api_key" and err["request_id"] == r.headers["X-Request-ID"]
    assert client.get("/api/workspace", headers={"X-API-Key": "rp_deadbeef_" + "x" * 40}).status_code == 401
    assert client.get("/api/workspace", headers={"X-API-Key": "nope"}).json()["error"]["code"] == "invalid_api_key"


def test_workspace_key_is_shown_once_and_hashed(ctx):
    client, app, _ = ctx
    r = client.post("/api/workspaces", json={"name": "Acme"})
    key = r.json()["api_key"]
    assert key.startswith("rp_") and len(key) > 40
    with app.state.db.session() as s:
        from app.models import ApiKey

        stored = s.scalars(select(ApiKey)).one()
        assert key.split("_", 2)[2] not in stored.key_hash
    me = client.get("/api/workspace", headers={"Authorization": f"Bearer {key}"})
    assert me.status_code == 200 and me.json()["name"] == "Acme"


def test_end_to_end_demo_plan(ctx):
    client, _, worker = ctx
    h = new_key(client)
    ds, plan = demo_plan(client, worker, h)
    assert ds["created"] is True and ds["sku_count"] == 120 and ds["erp"] == "tally"
    assert ds["quality"]["dropped"]["cancelled"] > 0
    s = plan["summary"]
    assert s["skus"] == 120 and sum(s["status_counts"].values()) == 120
    assert plan["as_of"] == ds["suggested_as_of"]
    assert len(plan["result_sha256"]) == 64

    urgent = client.get(f"/api/plans/{plan['id']}/lines", params={"status": "URGENT", "limit": 5}, headers=h).json()
    assert urgent["total"] == s["status_counts"]["URGENT"]
    assert all(x["status"] == "URGENT" for x in urgent["items"])
    values = [x["order_value"] for x in urgent["items"]]
    assert values == sorted(values, reverse=True)

    sku = urgent["items"][0]["sku"]
    detail = client.get(f"/api/plans/{plan['id']}/lines/{sku}", headers=h).json()
    assert detail["detail"]["history"] and len(detail["detail"]["forecast"]) == 12
    assert "Order" in detail["reason"]

    search = client.get(f"/api/plans/{plan['id']}/lines", params={"q": "tea dust"}, headers=h).json()
    assert search["total"] >= 1 and all("TEA DUST" in x["sku"] for x in search["items"])

    pos = client.get(f"/api/plans/{plan['id']}/purchase-orders", headers=h).json()
    assert sum(g["lines"] for g in pos) == s["lines_to_order"]
    assert round(sum(g["value"] for g in pos), 2) == pytest.approx(s["order_value"], abs=0.05)

    csv = client.get(f"/api/plans/{plan['id']}/export.csv", headers=h)
    assert csv.status_code == 200 and csv.text.lstrip("﻿").startswith("SKU,Item,Supplier,Status")
    xlsx = client.get(f"/api/plans/{plan['id']}/export.xlsx", headers=h)
    assert xlsx.content[:2] == b"PK" and "attachment" in xlsx.headers["content-disposition"]

    actions = [e["action"] for e in client.get("/api/audit", headers=h).json()]
    for a in (
        "workspace.created",
        "dataset.demo_created",
        "plan.requested",
        "plan.succeeded",
        "plan.exported_csv",
        "plan.exported_xlsx",
    ):
        assert a in actions


def test_duplicate_upload_returns_existing_dataset(ctx):
    client, _, _ = ctx
    h = new_key(client)
    a = client.post("/api/datasets/demo", headers=h).json()
    b = client.post("/api/datasets/demo", headers=h).json()
    assert a["id"] == b["id"] and b["created"] is False


def test_idempotency_key_and_cache(ctx):
    client, _, worker = ctx
    h = new_key(client)
    ds = client.post("/api/datasets/demo", headers=h).json()
    body = {"dataset_id": ds["id"], "settings": {"service_level_a": 0.97}}
    r1 = client.post("/api/plans", json=body, headers={**h, "Idempotency-Key": "abc-123"})
    r2 = client.post("/api/plans", json=body, headers={**h, "Idempotency-Key": "abc-123"})
    assert r1.status_code == 202 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"] and r2.json()["created"] is False
    # Same inputs without a key: served from the cache instead of a new job.
    r3 = client.post("/api/plans", json=body, headers=h)
    assert r3.status_code == 200 and r3.json()["id"] == r1.json()["id"]
    assert worker.run_once() and not worker.run_once()  # exactly one job ran
    # Different settings -> new plan.
    r4 = client.post("/api/plans", json={"dataset_id": ds["id"], "settings": {"service_level_a": 0.9}}, headers=h)
    assert r4.status_code == 202 and r4.json()["id"] != r1.json()["id"]


def test_plans_are_deterministic_across_workspaces(ctx):
    client, _, worker = ctx
    _, p1 = demo_plan(client, worker, new_key(client, "A"))
    _, p2 = demo_plan(client, worker, new_key(client, "B"))
    assert p1["result_sha256"] == p2["result_sha256"]
    assert p1["cache_key"] == p2["cache_key"]


def test_tenant_isolation(ctx):
    client, _, worker = ctx
    a, b = new_key(client, "A"), new_key(client, "B")
    ds, plan = demo_plan(client, worker, a)
    assert client.get(f"/api/datasets/{ds['id']}", headers=b).status_code == 404
    assert client.get(f"/api/plans/{plan['id']}", headers=b).status_code == 404
    assert client.get(f"/api/plans/{plan['id']}/lines", headers=b).status_code == 404
    assert client.get(f"/api/plans/{plan['id']}/export.csv", headers=b).status_code == 404
    r = client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=b)
    assert r.status_code == 404 and r.json()["error"]["code"] == "dataset_not_found"
    assert client.get("/api/datasets", headers=b).json() == []
    assert all(e["action"] != "plan.requested" for e in client.get("/api/audit", headers=b).json())


def test_upload_csv_with_item_master(ctx):
    client, _, worker = ctx
    h = new_key(client)
    files = {
        "sales": ("sales_small.csv", (FIXTURES / "sales_small.csv").read_bytes(), "text/csv"),
        "items": ("items_small.csv", (FIXTURES / "items_small.csv").read_bytes(), "text/csv"),
    }
    r = client.post("/api/datasets", files=files, data={"name": "Fixture"}, headers=h)
    assert r.status_code == 201, r.text
    ds = r.json()
    assert ds["quality"]["items_matched"] == 30 and ds["quality"]["warnings"] == []
    plan = client.post("/api/plans", json={"dataset_id": ds["id"], "settings": {"as_of": "2025-12-22"}}, headers=h)
    worker.run_once()
    got = client.get(f"/api/plans/{plan.json()['id']}", headers=h).json()
    expected = json.loads((Path(__file__).parent / "golden" / "plan_fixture.json").read_text())
    assert got["summary"]["status_counts"] == expected["summary"]["status_counts"]


def test_upload_errors(tmp_path):
    settings = make_settings(tmp_path, max_upload_mb=0.001)
    with TestClient(create_app(settings)) as client:
        h = new_key(client)
        big = {"sales": ("s.csv", b"date,sku,qty\n" + b"2025-01-01,a,1\n" * 200, "text/csv")}
        r = client.post("/api/datasets", files=big, headers=h)
        assert r.status_code == 413 and r.json()["error"]["code"] == "file_too_large"
        bad = {"sales": ("s.csv", b"foo,bar\n1,2\n", "text/csv")}
        r = client.post("/api/datasets", files=bad, headers=h)
        assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_file"


def test_validation_error_shape(ctx):
    client, _, _ = ctx
    h = new_key(client)
    ds = client.post("/api/datasets/demo", headers=h).json()
    r = client.post("/api/plans", json={"dataset_id": ds["id"], "settings": {"service_level_a": 1.5}}, headers=h)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error" and r.json()["error"]["details"]


def test_plan_not_ready_is_409(ctx):
    client, _, _ = ctx
    h = new_key(client)
    ds = client.post("/api/datasets/demo", headers=h).json()
    run = client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=h).json()
    r = client.get(f"/api/plans/{run['id']}/lines", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "plan_not_ready"


def test_rate_limit(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, rate_workspace_per_minute=2))) as client:
        codes = [client.post("/api/workspaces", json={"name": "x"}).status_code for _ in range(3)]
        assert codes == [201, 201, 429]


def test_job_retries_then_dead_letters(tmp_path):
    settings = make_settings(tmp_path, job_max_attempts=2)
    app = create_app(settings)
    with TestClient(app) as client:
        h = new_key(client)
        ds = client.post("/api/datasets/demo", headers=h).json()
        run = client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=h).json()

        def boom(db, job):
            raise ValueError("bad input")

        worker = Worker(app.state.db, settings, {services.PLAN_JOB: boom}, on_dead=services.mark_plan_failed)
        assert worker.run_once()
        with app.state.db.session() as s:
            job = s.scalars(select(Job)).one()
            assert job.status == "queued" and job.attempts == 1 and "bad input" in job.last_error
        assert worker.run_once()
        with app.state.db.session() as s:
            job = s.scalars(select(Job)).one()
            assert job.status == "dead" and job.attempts == 2
            assert s.get(PlanRun, uuid.UUID(run["id"])).status == "failed"
        got = client.get(f"/api/plans/{run['id']}", headers=h).json()
        assert got["status"] == "failed" and "bad input" in got["error"]


def test_expired_lease_is_redelivered(ctx):
    client, app, _ = ctx
    h = new_key(client)
    ds = client.post("/api/datasets/demo", headers=h).json()
    client.post("/api/plans", json={"dataset_id": ds["id"]}, headers=h)
    db = app.state.db
    first = claim(db, "dead-worker", lease_seconds=60)
    assert first is not None and claim(db, "other", 60) is None  # leased
    with db.session() as s:
        s.execute(update(Job).values(locked_until=utcnow() - timedelta(seconds=1)))
    again = claim(db, "other", 60)
    assert again is not None and again.id == first.id and again.attempts == 2


def test_backoff():
    assert [backoff_seconds(a, 5, 300) for a in (1, 2, 3, 4, 10)] == [5, 10, 20, 40, 300]


def test_metrics_and_security_headers(ctx):
    client, _, _ = ctx
    r = client.get("/api/health")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    text = client.get("/api/metrics").text
    assert 'http_requests_total{method="GET",route="/api/health",status="200"}' in text
    pre = client.options(
        "/api/plans",
        headers={
            "Origin": "https://salimkt.github.io",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-api-key,idempotency-key",
        },
    )
    assert pre.headers["access-control-allow-origin"] == "https://salimkt.github.io"
    blocked = client.options(
        "/api/plans", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in blocked.headers


def test_openapi_document_is_committed_and_current(ctx):
    client, _, _ = ctx
    path = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"
    current = client.get("/openapi.json").json()
    assert path.exists(), "run: python -m app.openapi > ../docs/openapi.json"
    assert json.loads(path.read_text()) == current, "docs/openapi.json is stale: python -m app.openapi"


def test_xlsx_export_guards_formulas():
    from openpyxl import load_workbook

    from app.engine.export import to_xlsx

    body = to_xlsx(
        [
            {
                "sku": "=HYPERLINK(1)",
                "item_name": "x",
                "status": "ORDER",
                "order_qty": 1,
                "unit_cost": 1,
                "order_value": 1,
                "supplier": "+bad",
            }
        ],
        {},
        {},
        "2025-01-01",
    )
    ws = load_workbook(io.BytesIO(body))["Plan"]
    assert ws["A2"].value == "'=HYPERLINK(1)"


def test_blank_database_env_falls_back_to_sqlite(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("DATABASE_URL", "  ")
    monkeypatch.setenv("MIGRATION_DATABASE_URL", "")
    s = Settings(_env_file=None)
    assert s.database_url.startswith("sqlite:///")
    assert s.migration_database_url is None
