"""HTTP routes. Thin: parse, authorize, call a service, shape the response."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import services
from ..auth import Principal, authenticate
from ..config import VERSION, Settings
from ..db import Database
from ..engine import ENGINE_VERSION
from ..engine.export import to_csv, to_xlsx
from ..engine.plan import purchase_orders
from ..errors import ApiError
from ..observability import HEARTBEAT, METRICS
from ..ratelimit import TokenBucket
from ..schemas import (
    AuditOut,
    DatasetCreated,
    DatasetOut,
    ErrorOut,
    Health,
    LinesPage,
    PlanIn,
    PlanOut,
    PlanRequested,
    PurchaseOrder,
    WorkspaceCreated,
    WorkspaceIn,
    WorkspaceOut,
)

router = APIRouter(prefix="/api")
ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorOut},
    404: {"model": ErrorOut},
    409: {"model": ErrorOut},
    422: {"model": ErrorOut},
    429: {"model": ErrorOut},
}


# --------------------------------------------------------------------------- dependencies
def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def get_session(db: Annotated[Database, Depends(get_db)]) -> Iterator[Session]:
    with db.session() as s:
        yield s


def client_ip(request: Request) -> str:
    settings: Settings = request.app.state.settings
    forwarded = request.headers.get("x-forwarded-for")
    if settings.trust_proxy and forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def request_id(request: Request) -> str:
    rid: str = request.state.request_id
    return rid


def principal(
    request: Request,
    session: Annotated[Session, Depends(get_session)],
    x_api_key: Annotated[str | None, Header()] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    raw = x_api_key
    if not raw and authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:]
    p = authenticate(session, raw)
    request.state.workspace = str(p.workspace_id)
    return p


SessionDep = Annotated[Session, Depends(get_session)]
AuthDep = Annotated[Principal, Depends(principal)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def limiter(request: Request, name: str) -> TokenBucket:
    buckets: dict[str, TokenBucket] = request.app.state.limiters
    return buckets[name]


# --------------------------------------------------------------------------- system
@router.get("/health", response_model=Health, tags=["system"])
def health(request: Request, db: Annotated[Database, Depends(get_db)], settings: SettingsDep) -> Health:
    try:
        with db.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_status = db.dialect
    except Exception:
        db_status = "error"
    worker = HEARTBEAT.status(settings.worker_enabled)
    status = "ok" if db_status != "error" else "degraded"
    return Health(status=status, db=db_status, worker=worker, version=VERSION, engine_version=ENGINE_VERSION)


@router.get("/metrics", response_class=PlainTextResponse, tags=["system"])
def metrics() -> str:
    return METRICS.render()


# --------------------------------------------------------------------------- workspaces
@router.post("/workspaces", response_model=WorkspaceCreated, status_code=201, responses=ERRORS, tags=["workspaces"])
def create_workspace(body: WorkspaceIn, request: Request, session: SessionDep) -> WorkspaceCreated:
    ip = client_ip(request)
    limiter(request, "workspace").check(ip)
    ws, key = services.create_workspace(session, body.name, request_id(request), ip)
    return WorkspaceCreated(workspace=WorkspaceOut.model_validate(ws), api_key=key)


@router.get("/workspace", response_model=WorkspaceOut, responses=ERRORS, tags=["workspaces"])
def current_workspace(p: AuthDep, session: SessionDep) -> WorkspaceOut:
    return WorkspaceOut.model_validate(services.get_workspace(session, p))


# --------------------------------------------------------------------------- datasets
async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "file_too_large", f"{upload.filename} is larger than {limit // (1024 * 1024)} MB.")
    if not data:
        raise ApiError(422, "invalid_file", f"{upload.filename} is empty.")
    return data


@router.post("/datasets", response_model=DatasetCreated, status_code=201, responses=ERRORS, tags=["datasets"])
async def upload_dataset(
    request: Request,
    p: AuthDep,
    session: SessionDep,
    settings: SettingsDep,
    sales: Annotated[UploadFile, File(description="Sales register, CSV or XLSX")],
    items: Annotated[UploadFile | None, File(description="Optional item master")] = None,
    name: Annotated[str, Form(max_length=200)] = "Uploaded dataset",
) -> DatasetCreated:
    ip = client_ip(request)
    limiter(request, "upload").check(ip)
    sales_raw = await _read_limited(sales, settings.max_upload_bytes)
    items_raw = await _read_limited(items, settings.max_upload_bytes) if items and items.filename else None
    ds, created = services.create_dataset(
        session,
        p,
        settings,
        name=name,
        source="upload",
        sales=sales_raw,
        sales_name=sales.filename or "sales.csv",
        items=items_raw,
        items_name=(items.filename if items else "") or "",
        request_id=request_id(request),
        ip=ip,
    )
    return DatasetCreated(**DatasetOut.model_validate(ds).model_dump(), created=created)


@router.post("/datasets/demo", response_model=DatasetCreated, status_code=201, responses=ERRORS, tags=["datasets"])
def demo_dataset(request: Request, p: AuthDep, session: SessionDep, settings: SettingsDep) -> DatasetCreated:
    ip = client_ip(request)
    limiter(request, "upload").check(ip)
    ds, created = services.create_demo_dataset(session, p, settings, request_id(request), ip)
    return DatasetCreated(**DatasetOut.model_validate(ds).model_dump(), created=created)


@router.get("/datasets", response_model=list[DatasetOut], responses=ERRORS, tags=["datasets"])
def list_datasets(p: AuthDep, session: SessionDep) -> list[DatasetOut]:
    return [DatasetOut.model_validate(d) for d in services.list_datasets(session, p)]


@router.get("/datasets/{dataset_id}", response_model=DatasetOut, responses=ERRORS, tags=["datasets"])
def get_dataset(dataset_id: uuid.UUID, p: AuthDep, session: SessionDep) -> DatasetOut:
    return DatasetOut.model_validate(services.get_dataset(session, p, dataset_id))


# --------------------------------------------------------------------------- plans
@router.post("/plans", response_model=PlanRequested, status_code=202, responses=ERRORS, tags=["plans"])
def create_plan(
    body: PlanIn,
    request: Request,
    response: Response,
    p: AuthDep,
    session: SessionDep,
    settings: SettingsDep,
    idempotency_key: Annotated[str | None, Header(max_length=100)] = None,
) -> PlanRequested:
    run, created = services.request_plan(
        session,
        p,
        settings,
        dataset_id=body.dataset_id,
        plan_settings=body.settings.to_engine(),
        idempotency_key=idempotency_key,
        request_id=request_id(request),
        ip=client_ip(request),
    )
    if not created:
        response.status_code = 200
    return PlanRequested(**PlanOut.model_validate(run).model_dump(), created=created)


@router.get("/plans", response_model=list[PlanOut], responses=ERRORS, tags=["plans"])
def list_plans(p: AuthDep, session: SessionDep) -> list[PlanOut]:
    return [PlanOut.model_validate(r) for r in services.list_plans(session, p)]


@router.get("/plans/{plan_id}", response_model=PlanOut, responses=ERRORS, tags=["plans"])
def get_plan(plan_id: uuid.UUID, p: AuthDep, session: SessionDep) -> PlanOut:
    return PlanOut.model_validate(services.get_plan(session, p, plan_id))


@router.get("/plans/{plan_id}/lines", response_model=LinesPage, responses=ERRORS, tags=["plans"])
def plan_lines(
    plan_id: uuid.UUID,
    p: AuthDep,
    session: SessionDep,
    status: Annotated[str | None, Query(max_length=80, description="Comma-separated statuses")] = None,
    abc: Annotated[str | None, Query(pattern="^[ABCabc]$")] = None,
    supplier: Annotated[str | None, Query(max_length=200)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LinesPage:
    items, total = services.plan_lines(
        session, p, plan_id, status=status, abc=abc, supplier=supplier, q=q, limit=limit, offset=offset
    )
    return LinesPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/plans/{plan_id}/lines/{sku}", responses=ERRORS, tags=["plans"])
def plan_line(plan_id: uuid.UUID, sku: str, p: AuthDep, session: SessionDep) -> dict[str, Any]:
    return services.plan_line_detail(session, p, plan_id, sku)


@router.get("/plans/{plan_id}/purchase-orders", response_model=list[PurchaseOrder], responses=ERRORS, tags=["plans"])
def plan_purchase_orders(plan_id: uuid.UUID, p: AuthDep, session: SessionDep) -> list[PurchaseOrder]:
    run = services.get_plan(session, p, plan_id)
    services.require_succeeded(run)
    return [PurchaseOrder(**g) for g in purchase_orders(services.all_line_data(session, run))]


def _export(request: Request, p: Principal, session: Session, plan_id: uuid.UUID, kind: str) -> Response:
    run = services.get_plan(session, p, plan_id)
    services.require_succeeded(run)
    lines = services.all_line_data(session, run)
    services.audit(
        session,
        p.workspace_id,
        p.actor,
        f"plan.exported_{kind}",
        target_type="plan",
        target_id=str(run.id),
        request_id=request_id(request),
        ip=client_ip(request),
    )
    stamp = run.as_of.isoformat() if run.as_of else "plan"
    if kind == "csv":
        return Response(
            to_csv(lines),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="restock-plan-{stamp}.csv"'},
        )
    body = to_xlsx(lines, run.summary, run.settings, stamp)
    return Response(
        body,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="restock-plan-{stamp}.xlsx"'},
    )


@router.get("/plans/{plan_id}/export.csv", responses=ERRORS, tags=["plans"])
def export_csv(plan_id: uuid.UUID, request: Request, p: AuthDep, session: SessionDep) -> Response:
    return _export(request, p, session, plan_id, "csv")


@router.get("/plans/{plan_id}/export.xlsx", responses=ERRORS, tags=["plans"])
def export_xlsx(plan_id: uuid.UUID, request: Request, p: AuthDep, session: SessionDep) -> Response:
    return _export(request, p, session, plan_id, "xlsx")


# --------------------------------------------------------------------------- audit
@router.get("/audit", response_model=list[AuditOut], responses=ERRORS, tags=["audit"])
def audit_events(p: AuthDep, session: SessionDep, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[AuditOut]:
    return [AuditOut.model_validate(e) for e in services.list_audit(session, p, limit)]
