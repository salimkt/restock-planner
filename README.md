# Restock Planner

[![ci](https://github.com/salimkt/restock-planner/actions/workflows/ci.yml/badge.svg)](https://github.com/salimkt/restock-planner/actions/workflows/ci.yml)
[![pages](https://github.com/salimkt/restock-planner/actions/workflows/pages.yml/badge.svg)](https://github.com/salimkt/restock-planner/actions/workflows/pages.yml)

**Explainable reorder and safety-stock planning for distributors on Tally, Marg and Vyapar.**
Upload a sales register and get a reorder plan per item, purchase orders per supplier and the formula behind every number.
The engine is deterministic: classical statistics only, with no AI or LLM calls at runtime. The same input always gives the same plan.

**Live demo:** https://salimkt.github.io/restock-planner/ · **API:** https://restock-planner-api.onrender.com/docs
(The API runs on a free instance, so the first request after it has been idle can take up to a minute.)

![Reorder plan](docs/screenshots/plan.png)

## Why

Small and mid-size distributors reorder from memory or from a min/max column that nobody updates. Their ERP already holds
3+ years of item-wise sales, but it does not forecast and it does not explain. Restock Planner reads the export as it
is and turns it into this week's purchase list, with the reasoning a purchase manager can check:

> `URGENT: stock lasts 5.1 days, lead time is 7 days. Order 180 = up-to 246 − position 71 = 175, case pack 10 (SS 78.4 at 98%, lead-time demand 83.6, ROP 162).`

| Item detail: history, backtest, forecast and the arithmetic | Supplier-wise purchase orders |
|---|---|
| ![Item detail](docs/screenshots/item-detail.png) | ![Purchase orders](docs/screenshots/purchase-orders.png) |

| Data-quality report for the uploaded export | Dark mode |
|---|---|
| ![Data quality](docs/screenshots/data-quality.png) | ![Dark mode](docs/screenshots/plan-dark.png) |

## How it works

1. **Clean.** Detects Tally, Marg or Vyapar exports (or a canonical `date, sku, qty` CSV), finds the header row under
   title rows, parses Indian date formats (day-first unless the column proves month-first) and quantities such as `12 Box`.
   It drops cancelled and non-sales vouchers and exact duplicates, and turns credit notes into negative demand. Every rule
   is counted in a data-quality report.
2. **Classify.** Weekly demand per item; ABC by revenue share, XYZ by coefficient of variation, and the
   Syntetos-Boylan demand class (smooth, erratic, intermittent, lumpy) from ADI and CV².
3. **Forecast.** Candidate models depend on the class: 8-week mean, seasonal naive, SES, damped Holt and Holt-Winters
   for regular demand; Croston, SBA and TSB for intermittent demand. Parameters come from a fixed grid (lowest in-sample SSE)
   and the model is chosen on a 12-week holdout by MAE, with a 2% margin that favours the simpler model.
4. **Decide.** Periodic review, order-up-to policy:
   - safety stock `SS = z · √((L+R)/7 · σ²_week + d² · σ²_L)`, with z from the service level for the item's ABC class
   - reorder point `ROP = d · L + SS`, order-up-to `S = d · (L+R) + SS`
   - order `S − inventory position`, rounded up to the case pack and lifted to the MOQ; EOQ shown when an ordering cost is set
   - status: URGENT, ORDER, OK, OVERSTOCK, DEAD or NO_DEMAND, each with an icon, label and reason string

The design is documented in [docs/system-design.md](docs/system-design.md): requirements and SLOs, architecture, job state
machine, data model, API, tenancy, failure modes, security, scaling and cost.

## Architecture

```mermaid
flowchart LR
  UI[React SPA<br/>GitHub Pages] -- HTTPS + X-API-Key --> API
  subgraph API["FastAPI container (Render)"]
    R[Routers + middleware<br/>request id, JSON logs,<br/>rate limit, security headers]
    W[In-process worker<br/>FOR UPDATE SKIP LOCKED]
    E[Pure engine<br/>ingest → classify →<br/>forecast → policy]
  end
  R -- enqueue --> DB[(Managed Postgres<br/>Aiven today, RLS on)]
  W -- claim with lease --> DB
  W --> E
```

- **One deployable, Postgres as the queue.** Plans run as jobs in a `jobs` table: `FOR UPDATE SKIP LOCKED` claims,
  leases that re-deliver after a crash or a sleeping instance, exponential backoff and a dead-letter state. There is no Redis.
  The same worker runs on its own with `python -m app.worker`.
- **Idempotent and cached.** `POST /api/plans` takes an `Idempotency-Key`. Results are cached by
  `sha256(dataset + settings + engine version)`, and uploads are deduplicated by content hash.
- **Pure engine.** `app/engine` has no I/O, no clock and no randomness, so it is covered by golden-file tests.
- **Demo built once.** The synthetic demo is parsed at build time (`python -m app.demo_bundle`), so a demo request only
  inserts a row. On a 0.1-CPU container this takes 0.05–0.5 s instead of 12–14 s.
- **Tenancy and security.** Workspace API keys (`rp_<prefix>_<secret>`) are stored only as SHA-256 hashes and compared in
  constant time. Every query is scoped by workspace. Row-level security is on for every table with no policies, as
  defence in depth: the API connects as the table owner, and if the database were ever exposed through a REST layer
  (such as Supabase's public roles), those roles would read nothing. Other protections: a CORS allow-list, security
  headers, per-IP rate limits, upload size and row limits, a CSV/Excel formula-injection guard on exports, and an audit
  log of every state change.
- **Operations.** Alembic migrations run at start-up under a Postgres advisory lock. The API serves `/api/health` (DB and
  worker heartbeat) and `/api/metrics` in Prometheus text format, and writes JSON logs with request ids.

## Measured performance

Measured on macOS arm64 (Apple M-series), Python 3.12, synthetic data with 156 weeks of history.
Run `python -m bench.bench` in `backend/` to reproduce; raw output is in [docs/benchmarks.json](docs/benchmarks.json).

| SKUs | Plan time | Per SKU | Backtest WAPE | 8-week-mean WAPE | Improvement |
|---|---|---|---|---|---|
| 120 (demo) | 0.11 s | 0.9 ms | 0.421 | 0.450 | 6.6% |
| 1,000 | 0.65 s | 0.65 ms | 0.526 | 0.589 | 10.7% |
| 2,500 | 1.61 s | 0.65 ms | 0.548 | 0.614 | 10.7% |
| 5,000 | 3.25 s | 0.65 ms | 0.549 | 0.614 | 10.7% |

API through the full stack (in-process, SQLite): demo upload and parse 1.13 s, plan enqueue 6.5 ms, plan job 134 ms,
plan lines p50 2.6 ms and p95 2.8 ms. Peak memory for 5,000 SKUs is 225 MB.

On the live free Render instance (a fraction of one shared CPU) with the managed Postgres, the demo plan job takes
about 1.4–2.0 s. From India, a 50-line page of plan lines takes about 0.54 s and a demo request about 0.59 s, against
0.25 s for a request that skips the database, so database round trips add roughly 0.2–0.3 s per request (on SQLite the
same page took about 0.24 s). The plan hash there matches the local macOS run exactly, and data survives restarts.

The 8-week mean wins the holdout for about half the items. That is reported per line rather than hidden: when a simple
average is the honest forecast, the plan says so.

## Tests

| Suite | Count | What it covers |
|---|---|---|
| `test_ingest_classify.py` | 25 | ERP detection, header search, date and number parsing, voucher rules, item-master join, ABC/XYZ/demand class |
| `test_forecast.py` | 13 | model recursions, grid search, model choice; Hypothesis properties (finite, non-negative, scale-invariant) |
| `test_policy.py` | 17 | hand-checked safety stock, ROP, order-up-to, rounding; Hypothesis invariants |
| `test_golden.py` | 3 | full plan on a fixed fixture against a golden file (1e-6), stable digest across runs |
| `test_api.py` + `test_demo_bundle.py` | 20 + 2 | auth and error shape, blank-env fallback, demo bundle round trip and staleness, idempotency and cache, tenant isolation, uploads, retries and dead letter, lease re-delivery, rate limit, headers, CORS, OpenAPI drift, export formula guard |
| `frontend` (vitest) | 9 | axis ticks, Indian number formats, chart point layout |

CI runs ruff, `mypy --strict`, the backend suite on SQLite and the API suite again on Postgres 17. It also type-checks,
tests and builds the UI, and builds and smoke-tests the Docker image.

## Run locally

```bash
cd backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload            # SQLite at backend/var/restock.db, migrations run on start
```

```bash
cd frontend
npm ci
npm run dev                              # http://localhost:5173, talks to http://localhost:8000
```

Checks: `ruff check . && mypy && pytest` in `backend/`, and `npm run typecheck && npm test` in `frontend/`.
To run the API tests against Postgres, set `TEST_DATABASE_URL=postgresql://…` first.

### API quick start

```bash
KEY=$(curl -s -X POST localhost:8000/api/workspaces -H 'content-type: application/json' -d '{"name":"me"}' | jq -r .api_key)
DS=$(curl -s -X POST localhost:8000/api/datasets/demo -H "X-API-Key: $KEY" | jq -r .id)
PLAN=$(curl -s -X POST localhost:8000/api/plans -H "X-API-Key: $KEY" -H "Idempotency-Key: $(uuidgen)" \
  -H 'content-type: application/json' -d "{\"dataset_id\":\"$DS\"}" | jq -r .id)
curl -s "localhost:8000/api/plans/$PLAN/lines?status=URGENT&limit=5" -H "X-API-Key: $KEY" | jq '.items[].reason'
```

The full contract is in [docs/openapi.json](docs/openapi.json) and at `/docs` on a running API.

## Deploy

- **API:** create a Render Blueprint from `render.yaml` (free web service, `rootDir: backend`). In the Render dashboard set
  `DATABASE_URL` to the database's connection string (`postgres://` or `postgresql://`, with `sslmode` in the query
  string if the provider requires it). Never commit it.
- **Database:** any managed Postgres. Production uses an Aiven Postgres service today; the first start ran the migration,
  which enables RLS on all tables. On Aiven's free plan (about 20 connections, no pooler) keep `DB_POOL_SIZE` at 3: an
  instance opens at most twice that, and a deploy briefly runs two instances. Aiven may power off a free service that
  has been idle; `/api/health` then reports `"db":"error"` until it is powered on again in the Aiven console.
- **Supabase instead:** set `DATABASE_URL` to the **transaction pooler** string (port 6543) and `MIGRATION_DATABASE_URL`
  to the **session pooler** string (port 5432); Supabase's direct host is IPv6-only on the free plan.
- **UI:** GitHub Pages from `.github/workflows/pages.yml`. Set the repository variable `VITE_API_URL` if the API URL differs
  from the default.
- **Anywhere else:** `docker build -t restock-planner-api backend` produces one image. Without `DATABASE_URL` it uses SQLite.

## Project layout

```
backend/
  app/engine/      pure engine: ingest, series, classify, forecast, policy, plan, export, synthetic data
  app/             FastAPI app, auth, jobs queue, services, schemas, observability, rate limit
  migrations/      Alembic (0001: schema + RLS)
  tests/           unit, property, golden and API tests
  bench/           benchmark script
frontend/          React 19 + Vite + TypeScript, hand-built SVG chart, no UI framework
docs/              system design, OpenAPI, benchmarks, screenshots
scripts/           screenshot capture (headless Chrome over CDP)
```

## Limits and next steps

The free demo caps uploads at 10 MB, 300,000 rows and 5,000 items, and keeps the last 10 datasets and plans per workspace.
Next on the roadmap: a Tally XML connector with scheduled weekly plans, stock-out censoring from closing-stock history,
supplier lead times learned from purchase history, and named users.

## License

[MIT](LICENSE)
