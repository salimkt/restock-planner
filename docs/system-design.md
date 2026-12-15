# Restock Planner: system design

Explainable reorder and safety-stock planning for distributors and wholesalers who run Tally, Marg or Vyapar (any other ERP works through a canonical CSV: date, sku, qty).
It runs **no AI at runtime**: no LLM or inference calls, no vector store, no GPU. Every number in a plan comes from a
published formula, and the output for a given input, settings and engine version is identical on every run.

Status: MVP. Version 0.1.0. Last updated 2026-12-14.

---

## 1. Context

Indian distributors with 500 to 20,000 SKUs usually reorder by habit. They run out of fast movers and carry
dead stock. Planning tools exist, but they are either enterprise priced (Netstock from about $900 a month) or
quote-only, and the cheap inventory apps list no reorder-point or forecasting features. The data these firms
already have is an item-wise sales register exported from their accounting software, plus a stock summary.

Restock Planner takes those exports and returns, per SKU:

- a demand forecast chosen by backtest from classical models (SES, damped Holt, Holt-Winters, seasonal naive,
  Croston, SBA, TSB);
- safety stock, reorder point and order-up-to level for a target service level;
- a recommended order quantity rounded to MOQ and case pack;
- a status (URGENT, ORDER, OK, OVERSTOCK, DEAD, NO_DEMAND) and a plain-English reason;
- supplier-wise purchase orders and an Excel export.

### Users and personas

| Persona | Goal | Uses |
|---|---|---|
| Distributor owner / purchase manager | Know what to order this week and what is stuck | Upload, plan table, PO export |
| Tally partner / CA firm | Offer planning to many clients | One workspace per client, API |
| Analyst (later) | Tune service levels, audit numbers | Item detail, backtest metrics, audit log |

### Out of scope for the MVP

Direct Tally ODBC/XML sync, multi-warehouse transfers, supplier portals, user accounts with SSO, billing.
They are listed in the scaling path (section 12).

---

## 2. Requirements

### Functional

1. **F1 Workspaces.** Create a workspace and receive an API key once. Every resource belongs to one workspace.
2. **F2 Ingest.** Upload a sales register (CSV or XLSX) and an optional item master. Detect the source format
   (Tally, Marg, Vyapar or canonical), map columns, parse Indian date formats, drop cancelled and
   non-sales vouchers, treat credit notes as negative demand, and return a data-quality report.
3. **F3 Demo data.** Generate a deterministic synthetic distributor dataset (fixed seed) so anyone can try it.
4. **F4 Plan.** Run a plan asynchronously for a dataset with settings (service level per ABC class,
   review period, as-of date). Re-running the same input and settings returns the cached result.
5. **F5 Explain.** For every SKU show the history, the forecast, the model chosen and why, backtest error
   against a naive baseline, and the arithmetic behind the order quantity.
6. **F6 Export.** Download the plan as Excel or CSV, and purchase orders grouped by supplier.
7. **F7 Audit.** Record every state-changing action with actor, request id and target.

### Non-functional

| Area | Requirement |
|---|---|
| Determinism | Same input bytes + settings + engine version → the same plan and the same plan SHA-256 (on one platform and pinned library versions). Golden tests compare every number to 1e-6 and assert a stable digest across runs. |
| Explainability | Each plan line carries a reason string and the inputs to every formula. |
| Latency (warm) | Read endpoints p95 < 300 ms. Upload validation p95 < 3 s for 50k rows. |
| Plan time | p95 < 60 s for 5,000 SKUs × 3 years of weekly history on one shared vCPU. |
| Availability | Paid tier target 99.5% monthly. Free tier is best effort (cold starts of 30–60 s). |
| Durability | RPO 24 h, RTO 1 h on a paid Postgres tier with daily backups. |
| Security | API keys hashed at rest, tenant isolation on every query, RLS on all tables, no secrets in git. |
| Cost | Runs on one small container and one Postgres database; under $0.20 per tenant per month at 200 tenants (estimate, section 11). |
| Portability | One Docker image; Postgres in production, SQLite for local development and tests. |

### Service level objectives (paid tier)

| SLI | SLO | Measured from |
|---|---|---|
| Successful API responses (non-5xx) / all | ≥ 99.5% over 30 days | `http_requests_total` by status |
| Plan jobs finished within 120 s of enqueue | ≥ 99% over 30 days | `jobs_duration_seconds` histogram |
| Jobs that end in `dead` | ≤ 0.5% | `jobs_total{status="dead"}` |

---

## 3. Architecture

```mermaid
flowchart LR
  subgraph Browser
    UI[React SPA<br/>GitHub Pages]
  end
  subgraph API["API container (Render)"]
    MW[Middleware<br/>request id, JSON logs,<br/>security headers, rate limit]
    R[FastAPI routers<br/>workspaces, datasets,<br/>plans, audit, health]
    W[In-process worker<br/>claims jobs with<br/>FOR UPDATE SKIP LOCKED]
    E[Deterministic engine<br/>ingest → classify →<br/>forecast → policy]
  end
  DB[(Managed Postgres<br/>Aiven today, RLS on)]
  UI -- HTTPS + X-API-Key --> MW --> R
  R -- enqueue job --> DB
  W -- claim with lease / finish --> DB
  W --> E
  R -- read plans --> DB
```

**Why this shape.**

- **One deployable.** The API and the worker share one container and one Postgres. A plan is CPU-bound for
  a few seconds, so a separate queue broker (Redis) adds cost and moving parts without benefit at this scale.
- **Postgres as the queue.** A `jobs` table with `FOR UPDATE SKIP LOCKED` gives at-least-once delivery,
  leases, retries and a dead-letter state with no extra service. The worker can move to its own process
  (`python -m app.worker`) unchanged when load grows.
- **Engine is pure.** `app/engine` has no I/O, no clock and no randomness except the seeded synthetic
  generator. It takes data frames and settings and returns dataclasses. This is what makes golden-file tests
  and determinism possible, and it lets the same engine run in a CLI, a worker or (later) the browser via Pyodide.

### Components

| Component | Responsibility | Key files |
|---|---|---|
| Ingest | Format detection, column aliasing, date and quantity parsing, cleaning rules, quality report | `engine/ingest.py` |
| Series | Daily lines → weekly demand per SKU on a fixed calendar | `engine/series.py` |
| Classify | ABC by revenue share; XYZ by coefficient of variation; Syntetos-Boylan demand class (ADI, CV²) | `engine/classify.py` |
| Forecast | Model zoo, parameter grid search on in-sample SSE, model choice on a holdout window | `engine/forecast.py` |
| Policy | Safety stock, reorder point, order-up-to, EOQ, MOQ/case-pack rounding, status and reason | `engine/policy.py` |
| Plan | Orchestrates the above, produces `PlanResult` | `engine/plan.py` |
| Jobs | Enqueue with idempotency key, claim with a lease, re-deliver expired leases, retry with backoff, dead-letter | `app/jobs.py` |
| API | Routers, auth, schemas, export | `app/api/*`, `app/auth.py`, `app/schemas.py` |
| Observability | JSON logs, request ids, Prometheus metrics | `app/observability.py` |

---

## 4. Main flows

### 4.1 Upload and plan

```mermaid
sequenceDiagram
  autonumber
  participant U as Browser
  participant A as API
  participant D as Postgres
  participant W as Worker
  U->>A: POST /api/datasets (multipart, X-API-Key)
  A->>A: size + type checks, ingest + validate (engine)
  A->>D: INSERT dataset (payload gz, sha256, quality)
  A-->>U: 201 dataset + quality report
  U->>A: POST /api/plans {dataset_id, settings} + Idempotency-Key
  A->>D: cache lookup (input_sha256, settings_hash, engine_version)
  alt cached plan exists
    A-->>U: 200 existing plan (status succeeded)
  else new
    A->>D: INSERT plan_run (queued) + job (idempotency key unique)
    A-->>U: 202 plan (status queued)
  end
  loop every 1 s
    W->>D: UPDATE jobs ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING
  end
  W->>W: run engine in a thread
  W->>D: INSERT plan_lines, UPDATE plan_run succeeded, job succeeded
  U->>A: GET /api/plans/{id} (poll with backoff)
  A-->>U: status, summary
  U->>A: GET /api/plans/{id}/lines?status=ORDER
```

### 4.2 Job state machine

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: claimed (lease 120 s)
  running --> succeeded
  running --> queued: error and attempts < max (run_after = now + backoff)
  running --> dead: error and attempts = max
  running --> queued: lease expired (worker died / instance slept)
  succeeded --> [*]
  dead --> [*]
```

Backoff is `min(base × 2^(attempts-1), cap)` with base 5 s and cap 300 s, three attempts by default.
A plan job is idempotent: it deletes any partial `plan_lines` for its plan run before inserting, inside one
transaction, so a retried or duplicated delivery cannot double-write.

---

## 5. Deterministic engine

### 5.1 Ingest rules

- **Format detection** by column signature: Tally (`particulars`, `stock_item`, `gstin_uin`), Marg
  (`bill_date` or `bill_no`, `product`), Vyapar (`party_name`, `item_name`, `price_unit` or
  `transaction_type`), else canonical (`date`, `sku`, `qty`). Column aliases cover common header variants.
- **Dates**: ISO, `dd-mm-yyyy`, `dd/mm/yyyy`, `d-Mon-yy`, Tally `yyyymmdd`. A slash date is read day-first,
  unless a value proves month-first (second part > 12 with first ≤ 12 everywhere).
- **Quantities**: numbers, or strings such as `12 Box`, `4.5 kg`; the number is taken, the unit kept.
- **Voucher rules**: drop cancelled rows and non-sales vouchers (purchase, receipt, journal, payment);
  credit notes and sales returns become negative quantities.
- **Cleaning**: drop exact duplicates, blank SKUs and unparseable dates; each rule is counted in the quality report.
- **Limits**: 10 MB per file, 300,000 rows, 5,000 SKUs per dataset (free tier).

### 5.2 Calendar and series

Weekly buckets (ISO weeks starting Monday) from the first sale to the as-of date. Missing weeks are zero.
Weekly buckets suit distributors: daily sales are noisy and purchase decisions are weekly.

### 5.3 Classification

- **ABC**: SKUs sorted by revenue (qty × rate; qty when no rate); cumulative share ≤ 80% → A, ≤ 95% → B, else C.
- **XYZ**: coefficient of variation of weekly demand, zero weeks included; < 0.5 → X, < 1.0 → Y, else Z.
- **Demand class** (Syntetos-Boylan 2005): ADI = periods per non-zero demand, CV² of non-zero sizes.
  ADI < 1.32 and CV² < 0.49 → smooth; ADI < 1.32 → erratic; CV² < 0.49 → intermittent; else lumpy.

### 5.4 Forecast models

| Model | Used for | Parameters (grid) |
|---|---|---|
| Naive mean (last 8 weeks) | baseline for every SKU | none |
| Seasonal naive (52) | smooth/erratic with ≥ 104 weeks | none |
| SES | smooth/erratic | α ∈ {0.05, 0.1, …, 0.9} |
| Damped Holt | smooth/erratic with ≥ 16 weeks | α ∈ {0.1, 0.2, 0.3, 0.5}, β ∈ {0.05, 0.1, 0.2}, φ ∈ {0.9, 0.98} |
| Holt-Winters additive (52) | smooth/erratic with ≥ 104 weeks | α ∈ {0.1, 0.3}, β ∈ {0.0, 0.05}, γ ∈ {0.1, 0.3} |
| Croston | intermittent/lumpy | α ∈ {0.05, 0.1, 0.2, 0.3} |
| SBA | intermittent/lumpy | Croston × (1 − α/2) |
| TSB | intermittent/lumpy, obsolescence | α, β ∈ {0.05, 0.1, 0.2, 0.3} |

**Fitting.** For each candidate and parameter set, run the recursion once and keep the parameters with the
lowest in-sample one-step SSE (ties broken by grid order, so the choice is deterministic).

**Model choice.** Hold out the last *h* = min(12, ⌊n/4⌋) weeks. Fit each candidate on the rest, forecast
*h* weeks, and score with MAE. The lowest MAE wins (ties: the simpler model, by a fixed order). The winner is
refitted on all data. The plan reports holdout WAPE for the winner and for the naive baseline.

**Forecast error σ.** RMSE of the winner's holdout errors, floored at 10% of mean weekly demand so a lucky
holdout cannot produce zero safety stock.

### 5.5 Inventory policy (periodic review, order-up-to)

With weekly demand forecast *d* (converted to daily *d/7*), lead time *L* days, lead-time standard deviation
*σ_L* days, review period *R* days, and target cycle service level *p* (z = Φ⁻¹(p)):

- Lead-time demand: `LTD = d_day × L`
- Safety stock: `SS = z × sqrt( (L + R)/7 × σ_w² + d_day² × σ_L² )`
- Reorder point: `ROP = LTD + SS`
- Order-up-to: `S = d_day × (L + R) + SS`
- Inventory position: `IP = on_hand + on_order − backorders`
- If `IP ≤ ROP`: `raw = S − IP`; `qty = max(MOQ, ceil(raw / pack) × pack)`; otherwise `qty = 0`.
- EOQ (shown when ordering cost and holding rate are set): `sqrt(2 × D_year × K / (h × unit_cost))`.

Status rules, in priority order:

| Status | Rule |
|---|---|
| NO_DEMAND | no demand in history and no stock |
| DEAD | on hand > 0 and no sale in the last 13 weeks |
| URGENT | `IP ≤ ROP` and days of cover (`on_hand / d_day`) < `L` (stock-out before a new order can land) |
| ORDER | `IP ≤ ROP` |
| OVERSTOCK | days of cover > max(90, 3 × (L + R)) |
| OK | otherwise |

Each line carries a reason string, for example (from the demo plan):
`URGENT: stock lasts 5.1 days, lead time is 7 days. Order 180 = up-to 246 − position 71 = 175, case pack 10
(SS 78.4 at 98%, lead-time demand 83.6, ROP 162).`

### 5.6 Determinism guarantees

- No wall clock in the engine: `as_of` is an input (defaults to the day after the last sale).
- No randomness except the synthetic generator, which uses `numpy.random.default_rng(seed)`.
- Grid order and tie-break order are fixed; floats are rounded to 4 decimals at the output boundary.
- The plan digest is SHA-256 over canonical JSON (sorted keys, fixed separators). It is stable across runs and
  workspaces on one platform; across CPU architectures or numpy builds the last bits of a float can differ, which is
  why golden tests compare numbers with a 1e-6 tolerance rather than bytes.
- `engine_version` is part of the cache key, so any change to formulas produces a new cache entry.

---

## 6. Data model

```mermaid
erDiagram
  workspaces ||--o{ api_keys : has
  workspaces ||--o{ datasets : owns
  workspaces ||--o{ plan_runs : owns
  workspaces ||--o{ jobs : owns
  workspaces ||--o{ audit_events : records
  datasets ||--o{ plan_runs : planned_by
  plan_runs ||--o{ plan_lines : contains
  jobs ||--o| plan_runs : executes

  workspaces {
    uuid id PK
    text name
    jsonb settings
    timestamptz created_at
  }
  api_keys {
    uuid id PK
    uuid workspace_id FK
    text prefix UK
    text key_hash
    timestamptz last_used_at
    timestamptz revoked_at
  }
  datasets {
    uuid id PK
    uuid workspace_id FK
    text name
    text source
    text erp
    char64 sha256
    int sku_count
    date start_date
    date end_date
    jsonb quality
    bytea payload
  }
  jobs {
    uuid id PK
    uuid workspace_id FK
    text kind
    text status
    int attempts
    int max_attempts
    timestamptz run_after
    timestamptz locked_until
    text idempotency_key
    text last_error
  }
  plan_runs {
    uuid id PK
    uuid workspace_id FK
    uuid dataset_id FK
    uuid job_id FK
    text status
    jsonb settings
    char64 cache_key
    text engine_version
    jsonb summary
    int duration_ms
  }
  plan_lines {
    bigint id PK
    uuid plan_run_id FK
    uuid workspace_id FK
    text sku
    text status
    numeric order_qty
    numeric order_value
    jsonb detail
  }
  audit_events {
    bigint id PK
    uuid workspace_id FK
    text actor
    text action
    text target_id
    text request_id
    timestamptz created_at
  }
```

Indexes: `api_keys(prefix)` unique; `datasets(workspace_id, sha256)` unique (re-upload of the same bytes
returns the existing dataset); `jobs(status, run_after)`; `jobs(workspace_id, idempotency_key)` unique;
`plan_runs(workspace_id, cache_key)`; `plan_lines(plan_run_id, status)`; `audit_events(workspace_id, created_at)`.

Retention: keep the latest 10 plan runs and 10 datasets per workspace on the free tier; older ones are deleted
by the API after a successful plan (cascade to lines).

Migrations are Alembic revisions under `backend/migrations`. They run at start-up under a Postgres advisory
lock, so two instances starting together cannot race.

---

## 7. API contract

The full OpenAPI 3.1 document is generated from the code and committed at [`docs/openapi.json`](openapi.json)
(CI fails if it drifts). Summary:

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/health` | none | liveness + DB check + worker heartbeat |
| GET | `/api/metrics` | none | Prometheus text format |
| POST | `/api/workspaces` | none (rate limited) | create workspace, returns API key once |
| GET | `/api/workspace` | key | current workspace |
| POST | `/api/datasets` | key | upload sales register (+ item master) |
| POST | `/api/datasets/demo` | key | create the seeded synthetic dataset |
| GET | `/api/datasets` | key | list datasets |
| GET | `/api/datasets/{id}` | key | dataset with quality report |
| POST | `/api/plans` | key, optional `Idempotency-Key` | enqueue plan (202) or return cached (200) |
| GET | `/api/plans` | key | list plan runs |
| GET | `/api/plans/{id}` | key | status + summary |
| GET | `/api/plans/{id}/lines` | key | filter by status, ABC, supplier, search; paginated |
| GET | `/api/plans/{id}/lines/{sku}` | key | full detail with history, forecast, backtest |
| GET | `/api/plans/{id}/purchase-orders` | key | order lines grouped by supplier |
| GET | `/api/plans/{id}/export.xlsx` | key | Excel workbook (plan, POs, settings) |
| GET | `/api/plans/{id}/export.csv` | key | plan as CSV (formula-injection safe) |
| GET | `/api/audit` | key | audit events, newest first |

Errors use one shape: `{"error": {"code": "dataset_not_found", "message": "...", "request_id": "..."}}`.
Every response carries `X-Request-ID`.

---

## 8. Multi-tenancy and auth

- **Tenant = workspace.** Every table except `workspaces` has `workspace_id`. The data-access layer takes the
  workspace from the authenticated key and adds it to every query; there is no endpoint that accepts a
  workspace id from the client. API tests check that workspace B gets 404 for workspace A's ids.
- **API keys** look like `rp_<prefix>_<secret>`: an 8-character public prefix and a 32-byte random secret
  (`secrets.token_urlsafe`). Only `sha256(secret)` is stored. Lookup is by prefix, comparison with
  `hmac.compare_digest`. Keys are shown once at creation. High-entropy random secrets do not need a slow hash.
- **Row-level security.** The first migration enables RLS on every table, with no policies. The API connects as
  the table owner, which RLS does not restrict, and enforces tenancy in code; RLS is defence in depth, so if the
  database were ever exposed through a REST layer (for example Supabase's PostgREST `anon` and `authenticated`
  roles), those roles would read nothing. The frontend never receives a database key.
- **Later:** Supabase Auth or OIDC for named users, roles per workspace, key rotation and scopes.

---

## 9. Reliability: idempotency, retries, failure modes

| Concern | Mechanism |
|---|---|
| Client retries `POST /api/plans` | `Idempotency-Key` header, unique per workspace in `jobs`; the same key returns the same plan run |
| Same plan requested twice without a key | `cache_key = sha256(dataset.sha256 + settings_json + engine_version)`; a succeeded run with that key is returned |
| Duplicate upload | `datasets(workspace_id, sha256)` unique; returns the existing dataset |
| Worker crash mid-job | lease (`locked_until`) expires, job returns to `queued`, attempts counted |
| Partial writes | plan lines and run status are written in one transaction; retries delete partial lines first |
| Poison input | after `max_attempts` the job is `dead` and the plan run `failed` with the error message |
| Instance sleeps (free tier) | jobs wait in Postgres; the worker resumes them on the next start |
| Connection limits (Aiven free: about 20, no pooler) | `DB_POOL_SIZE=3` in production, so at most 6 connections per instance (pool plus overflow); prepared statements disabled so a transaction pooler also works |

### Failure modes and trade-offs

| Failure | Effect | Mitigation |
|---|---|---|
| Postgres down or powered off | API returns 503 on DB calls; health reports `db: error` | managed Postgres; an idle Aiven free service is powered on again from its console; retry with backoff in client |
| Free-tier cold start | First request 30–60 s | UI shows a "waking the API" state; paid tier removes it |
| Very large upload | Memory spike | hard limits (10 MB, 300k rows); streaming parse is a later step |
| Bad master data (lead time 0, pack 0) | Wrong quantities | validation clamps (pack ≥ 1, L ≥ 1 day) and flags in the quality report |
| Rule change in formulas | Old plans differ from new | `engine_version` in cache key and on every plan run |

**Trade-offs taken.** In-process worker over a separate broker (simpler, but CPU work competes with requests;
mitigated by running the engine in a thread and capping concurrency at 1). Weekly buckets over daily (less
noise, but slower reaction to sudden spikes). Classical models over ML (explainable and deterministic, but
less accurate on rich data than gradient-boosted models; that trade is the product's point).

---

## 10. Security and observability

### Security (OWASP API Top 10 basics)

| Risk | Control |
|---|---|
| Broken object-level authorization | workspace scoping in every query; cross-tenant tests |
| Broken authentication | hashed random keys, constant-time compare, no keys in URLs or logs |
| Unrestricted resource consumption | upload size/row/SKU limits; per-IP token-bucket rate limits on workspace creation and uploads; one concurrent plan per worker |
| Injection | SQLAlchemy parameters only; no string-built SQL; CSV export prefixes `= + - @` cells with `'` |
| Security misconfiguration | strict CORS allow-list; security headers (`X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, CSP on API responses) |
| Secrets | `DATABASE_URL` set only in the Render dashboard or GitHub secrets; `.env` git-ignored; `.env.example` has placeholders |
| Audit | `audit_events` for workspace creation, uploads, plan requests, exports |
| Supply chain | pinned dependencies; CI runs on every push |

### Observability

- **Logs**: one JSON line per request (`ts, level, request_id, method, path, status, duration_ms, workspace`)
  and per job transition (`job_id, kind, attempt, status, duration_ms, error`). No request bodies, no keys.
- **Metrics** at `/api/metrics` (Prometheus text): `http_requests_total{method,route,status}`,
  `http_request_duration_seconds` (histogram), `jobs_total{kind,status}`, `jobs_duration_seconds`,
  `worker_last_heartbeat_seconds`.
- **Health** at `/api/health`: `{"status":"ok","db":"postgresql|sqlite","worker":"alive","version":"0.1.0"}`.

---

## 11. Scaling path and cost per tenant

| Stage | Tenants | Setup | Monthly cost |
|---|---|---|---|
| Demo | any | Render free web + Aiven free Postgres (Supabase free also works) | $0 (cold starts; free databases power off or pause when idle) |
| Launch | up to ~200 | Render Starter ($7) + a paid managed Postgres (Aiven Developer from about $5, or Supabase Pro $25) | about $12–32 → under $0.16 per tenant (estimate) |
| Growth | ~200–2,000 | separate worker process(es), 2 API instances, Postgres read replica for exports | about $100–250 (estimate) |
| Self-hosted | 1 per box | single Docker image + bundled Postgres or SQLite | customer pays the box |

**Per-tenant footprint (estimate).** One dataset payload (parsed lines as gzip JSON) is 0.5–3 MB; one plan run for 2,000 SKUs
is about 2,000 lines × ~1.5 KB detail ≈ 3 MB. With 10 runs retained, about 30–40 MB per active tenant.
Compute is about 0.65 ms per SKU on an Apple M-series core (measured, section 13), so roughly 1.3 s for 2,000
SKUs; a shared cloud vCPU is slower (assume 3–5×, estimate).

**Next steps when load grows.** Move the worker to its own service (same code, `python -m app.worker`);
store payloads in object storage (Supabase Storage / R2) instead of `bytea`; partition `plan_lines` by
`plan_run_id` hash; add per-tenant quotas; run the engine in the browser with Pyodide for privacy-sensitive
customers.

---

## 12. Deployment

| Piece | Where | Notes |
|---|---|---|
| SPA | GitHub Pages | Built by `.github/workflows/pages.yml`; `VITE_API_URL` points at the API. |
| API + worker | Render free web service | `render.yaml` Blueprint, `rootDir: backend`, health check `/api/health`. |
| Postgres | Managed Postgres: an Aiven service today (Supabase also works) | The first migration enables RLS on every table, with no policies. |

Connection strings are set only in the Render dashboard, never in git:

- `DATABASE_URL`: the provider's connection string. `postgres://` and `postgresql://` are both accepted, and
  `sslmode` is read from the query string. psycopg runs with `prepare_threshold=None`, so the same build also works
  behind a transaction pooler, which cannot keep server-side prepared statements.
- `MIGRATION_DATABASE_URL` (optional): a **session** connection for Alembic. When unset, as in production today,
  migrations use `DATABASE_URL`. Alembic runs in one transaction under `pg_advisory_xact_lock`, so it also works
  through a transaction pooler.

**Aiven free plan (production today).** About 20 connections, of which Aiven reserves up to six, and no PgBouncer.
Each API instance opens at most 2 × `DB_POOL_SIZE` connections (pool plus overflow): 6 with `DB_POOL_SIZE=3`, or 12
while a deploy or restart briefly runs two instances. The worker polls the jobs table every second while the instance
is awake, but a free Render instance sleeps after 15 idle minutes, and Aiven may power off a free service with no
ongoing activity (it sends a notice first). `/api/health` then reports `"db":"error"` until the service is powered
on again in the Aiven console.

**Supabase (alternative).** Use the Supavisor **transaction** pooler (port 6543) for `DATABASE_URL` and the
**session** pooler (port 5432) for `MIGRATION_DATABASE_URL`: the direct host is IPv6-only on the free plan.

---

## 13. Measured performance

Measured with `python -m bench.bench` on macOS arm64 (Apple M-series), Python 3.12, synthetic data with
156 weeks of history. Raw numbers are in `docs/benchmarks.json`.

| SKUs | Plan time | Per SKU | Backtest WAPE | 8-week-mean WAPE | Improvement |
|---|---|---|---|---|---|
| 120 (demo) | 0.11 s | 0.9 ms | 0.421 | 0.450 | 6.6% |
| 1,000 | 0.65 s | 0.65 ms | 0.526 | 0.589 | 10.7% |
| 2,500 | 1.61 s | 0.65 ms | 0.548 | 0.614 | 10.7% |
| 5,000 | 3.25 s | 0.65 ms | 0.549 | 0.614 | 10.7% |

Live on the Render free instance with the managed Postgres (measured 15 Dec 2026): plan job 1.4–2.0 s for the demo,
and the same plan SHA-256 as the local run. Round trips from India: a 50-line page of plan lines about 0.54 s and a
demo request about 0.59 s (medians of 7), against 0.25 s for a request that skips the database, so database round
trips add roughly 0.2–0.3 s per request; on SQLite in the container the same page took about 0.24 s. A restarted
instance serves the same workspaces, datasets and plans. The demo dataset is parsed once at build time (`python -m app.demo_bundle`,
invalidated by a digest of the code that shapes it), which cut a demo request on a 0.1-CPU container from 12–14 s
to 0.05–0.5 s.

API (in-process, SQLite): demo upload and parse 1.13 s, plan enqueue 6.5 ms, plan job 134 ms, plan lines
p50 2.6 ms and p95 2.8 ms. Peak RSS for the 5,000-SKU run is 225 MB, inside a 512 MB free instance.
The 8-week mean wins the holdout for about half the SKUs; the model choice is reported per line, so a planner can
see when a simple average is the honest answer.

---

## 14. Roadmap

1. Tally XML/ODBC connector and scheduled weekly plans.
2. Stock-out censoring when daily closing stock is supplied (demand on zero-stock days is unobserved).
3. Supplier lead-time learning from purchase history (still deterministic: rolling mean and SD).
4. WhatsApp-ready PO PDFs per supplier.
5. Named users (Supabase Auth), roles and billing (Paddle or Dodo Payments as merchant of record).
