"""Use cases. Everything takes the caller's workspace id; nothing trusts a workspace id from the client."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import demo_bundle, jobs
from .auth import Principal, new_key
from .config import Settings
from .db import Database
from .engine import ENGINE_VERSION, ingest, synthetic
from .engine.ingest import IngestError, SalesData
from .engine.plan import build_plan
from .engine.policy import STATUSES
from .engine.settings import PlanSettings
from .errors import ApiError, not_found
from .models import ApiKey, AuditEvent, Dataset, Job, PlanLineRow, PlanRun, Workspace, utcnow
from .observability import log

logger = logging.getLogger("restock.services")
PLAN_JOB = "plan"
STATUS_RANK = {s: i for i, s in enumerate(STATUSES)}


def audit(
    session: Session,
    workspace_id: uuid.UUID,
    actor: str,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    request_id: str | None = None,
    ip: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditEvent(
            workspace_id=workspace_id,
            actor=actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            request_id=request_id,
            ip=ip,
            data=data or {},
        )
    )


# --------------------------------------------------------------------------- workspaces
def create_workspace(session: Session, name: str, request_id: str | None, ip: str | None) -> tuple[Workspace, str]:
    ws = Workspace(name=name.strip()[:120] or "My workspace", settings={})
    session.add(ws)
    session.flush()
    full, prefix, digest = new_key()
    session.add(ApiKey(workspace_id=ws.id, prefix=prefix, key_hash=digest))
    audit(
        session,
        ws.id,
        "anonymous",
        "workspace.created",
        target_type="workspace",
        target_id=str(ws.id),
        request_id=request_id,
        ip=ip,
    )
    audit(
        session,
        ws.id,
        "anonymous",
        "api_key.created",
        target_type="api_key",
        target_id=prefix,
        request_id=request_id,
        ip=ip,
    )
    return ws, full


def get_workspace(session: Session, p: Principal) -> Workspace:
    ws = session.get(Workspace, p.workspace_id)
    if ws is None:
        raise not_found("workspace")
    return ws


# --------------------------------------------------------------------------- datasets
def _encode_payload(data: SalesData) -> bytes:
    lines = data.lines
    items = data.items.replace({np.nan: None})
    doc = {
        "lines": {
            "date": lines["date"].dt.strftime("%Y-%m-%d").tolist(),
            "sku": lines["sku"].astype(str).tolist(),
            "item_name": lines["item_name"].astype(str).tolist(),
            "qty": [float(v) for v in lines["qty"]],
            "revenue": [float(v) for v in lines["revenue"]],
        },
        "items": {col: items[col].tolist() for col in items.columns},
        "erp": data.erp,
        "quality": data.quality,
    }
    return gzip.compress(json.dumps(doc, separators=(",", ":"), default=str).encode(), mtime=0)


def decode_payload(raw: bytes) -> SalesData:
    doc = json.loads(gzip.decompress(raw))
    lines = pd.DataFrame(doc["lines"])
    lines["date"] = pd.to_datetime(lines["date"], format="%Y-%m-%d")
    lines["sku"] = lines["sku"].astype(str)
    lines["item_name"] = lines["item_name"].astype(str)
    lines["qty"] = lines["qty"].astype(float)
    lines["revenue"] = lines["revenue"].astype(float)
    items = pd.DataFrame(doc["items"]) if doc["items"] else ingest.empty_items()
    if items.empty:
        items = ingest.empty_items()
    for col in ingest.ITEM_NUMERIC:
        if col in items:
            items[col] = pd.to_numeric(items[col], errors="coerce")
    return SalesData(lines=lines, items=items, erp=doc["erp"], quality=doc["quality"])


@dataclass(frozen=True)
class PreparedDataset:
    """A parsed upload, ready to store. Pure data, so the demo one can be built once and reused."""

    sha256: str
    erp: str
    sku_count: int
    rows_used: int
    start_date: date
    end_date: date
    quality: dict[str, Any]
    payload: bytes


def dataset_sha(sales: bytes, items: bytes | None) -> str:
    digest = hashlib.sha256()
    digest.update(hashlib.sha256(sales).digest())
    digest.update(hashlib.sha256(items or b"").digest())
    return digest.hexdigest()


def prepare_dataset(sales: bytes, sales_name: str, items: bytes | None, items_name: str) -> PreparedDataset:
    try:
        data = ingest.load(sales, sales_name, items, items_name)
    except IngestError as exc:
        raise ApiError(422, "invalid_file", str(exc)) from exc
    lines = data.lines
    return PreparedDataset(
        sha256=dataset_sha(sales, items),
        erp=data.erp,
        sku_count=int(lines["sku"].nunique()),
        rows_used=len(lines),
        start_date=lines["date"].min().date(),
        end_date=lines["date"].max().date(),
        quality=data.quality,
        payload=_encode_payload(data),
    )


def _existing_dataset(session: Session, workspace_id: uuid.UUID, sha: str) -> Dataset | None:
    return session.scalar(select(Dataset).where(Dataset.workspace_id == workspace_id, Dataset.sha256 == sha))


def create_dataset(
    session: Session,
    p: Principal,
    settings: Settings,
    *,
    name: str,
    source: str,
    sales: bytes,
    sales_name: str,
    items: bytes | None,
    items_name: str,
    request_id: str | None,
    ip: str | None,
    suggested_as_of: date | None = None,
) -> tuple[Dataset, bool]:
    """Ingest and store a dataset. Returns (dataset, created). Same bytes -> existing dataset."""
    existing = _existing_dataset(session, p.workspace_id, dataset_sha(sales, items))
    if existing is not None:
        return existing, False
    prepared = prepare_dataset(sales, sales_name, items, items_name)
    return store_dataset(session, p, settings, prepared, name, source, request_id, ip, suggested_as_of)


def store_dataset(
    session: Session,
    p: Principal,
    settings: Settings,
    prepared: PreparedDataset,
    name: str,
    source: str,
    request_id: str | None,
    ip: str | None,
    suggested_as_of: date | None = None,
) -> tuple[Dataset, bool]:
    existing = _existing_dataset(session, p.workspace_id, prepared.sha256)
    if existing is not None:
        return existing, False
    ds = Dataset(
        workspace_id=p.workspace_id,
        name=name[:200],
        source=source,
        erp=prepared.erp,
        sha256=prepared.sha256,
        engine_version=ENGINE_VERSION,
        sku_count=prepared.sku_count,
        rows_used=prepared.rows_used,
        start_date=prepared.start_date,
        end_date=prepared.end_date,
        suggested_as_of=suggested_as_of,
        quality=prepared.quality,
        payload=prepared.payload,
    )
    session.add(ds)
    try:
        session.flush()
    except IntegrityError:  # concurrent upload of the same bytes
        session.rollback()
        again = _existing_dataset(session, p.workspace_id, prepared.sha256)
        if again is None:
            raise
        return again, False
    audit(
        session,
        p.workspace_id,
        p.actor,
        f"dataset.{source}_created",
        target_type="dataset",
        target_id=str(ds.id),
        request_id=request_id,
        ip=ip,
        data={"rows": ds.rows_used, "skus": ds.sku_count, "erp": ds.erp},
    )
    _retain_datasets(session, p.workspace_id, settings.retention_datasets)
    return ds, True


DEMO_NAME = "Demo distributor (synthetic, 120 SKUs, 3 years)"


def build_demo() -> tuple[PreparedDataset, date]:
    """Generate and ingest the synthetic demo. Deterministic: same bytes and payload on every call."""
    demo = synthetic.generate()
    prepared = prepare_dataset(demo.sales_csv, "demo_sales_register.csv", demo.items_csv, "demo_item_master.csv")
    return prepared, demo.as_of


def create_demo_dataset(
    session: Session, p: Principal, settings: Settings, request_id: str | None, ip: str | None
) -> tuple[Dataset, bool]:
    prepared, as_of = demo_bundle.get()
    return store_dataset(session, p, settings, prepared, DEMO_NAME, "demo", request_id, ip, as_of)


def _retain_datasets(session: Session, workspace_id: uuid.UUID, keep: int) -> None:
    ids = session.scalars(
        select(Dataset.id)
        .where(Dataset.workspace_id == workspace_id)
        .order_by(Dataset.created_at.desc(), Dataset.id)
        .offset(keep)
    ).all()
    if ids:
        session.execute(delete(Dataset).where(Dataset.id.in_(ids)))


def get_dataset(session: Session, p: Principal, dataset_id: uuid.UUID) -> Dataset:
    ds = session.scalar(select(Dataset).where(Dataset.id == dataset_id, Dataset.workspace_id == p.workspace_id))
    if ds is None:
        raise not_found("dataset")
    return ds


def list_datasets(session: Session, p: Principal) -> list[Dataset]:
    return list(
        session.scalars(
            select(Dataset).where(Dataset.workspace_id == p.workspace_id).order_by(Dataset.created_at.desc())
        ).all()
    )


# --------------------------------------------------------------------------- plans
def cache_key(dataset_sha: str, plan_settings: PlanSettings) -> str:
    raw = f"{dataset_sha}|{plan_settings.canonical_json()}|{ENGINE_VERSION}"
    return hashlib.sha256(raw.encode()).hexdigest()


def request_plan(
    session: Session,
    p: Principal,
    settings: Settings,
    *,
    dataset_id: uuid.UUID,
    plan_settings: PlanSettings,
    idempotency_key: str | None,
    request_id: str | None,
    ip: str | None,
) -> tuple[PlanRun, bool]:
    """Return (plan_run, created). Idempotency key or identical inputs return the existing run."""
    ds = get_dataset(session, p, dataset_id)
    if plan_settings.as_of is None and ds.suggested_as_of is not None:
        plan_settings = PlanSettings.from_dict({**plan_settings.to_dict(), "as_of": ds.suggested_as_of.isoformat()})
    if idempotency_key:
        job = session.scalar(
            select(Job).where(Job.workspace_id == p.workspace_id, Job.idempotency_key == idempotency_key)
        )
        if job is not None:
            run = session.scalar(select(PlanRun).where(PlanRun.job_id == job.id))
            if run is None:
                raise ApiError(409, "idempotency_conflict", "This Idempotency-Key was used for another request.")
            return run, False
    key = cache_key(ds.sha256, plan_settings)
    cached = session.scalar(
        select(PlanRun)
        .where(
            PlanRun.workspace_id == p.workspace_id,
            PlanRun.cache_key == key,
            PlanRun.status.in_(("queued", "running", "succeeded")),
        )
        .order_by(PlanRun.created_at.desc())
    )
    if cached is not None:
        audit(
            session,
            p.workspace_id,
            p.actor,
            "plan.cache_hit",
            target_type="plan",
            target_id=str(cached.id),
            request_id=request_id,
            ip=ip,
        )
        return cached, False
    run = PlanRun(
        workspace_id=p.workspace_id,
        dataset_id=ds.id,
        status="queued",
        settings=plan_settings.to_dict(),
        cache_key=key,
        engine_version=ENGINE_VERSION,
    )
    session.add(run)
    session.flush()
    try:
        job = jobs.enqueue(
            session,
            workspace_id=p.workspace_id,
            kind=PLAN_JOB,
            payload={"plan_run_id": str(run.id)},
            max_attempts=settings.job_max_attempts,
            idempotency_key=idempotency_key,
        )
    except IntegrityError as exc:  # same idempotency key raced in; the request transaction is rolled back
        raise ApiError(409, "idempotency_conflict", "A request with this Idempotency-Key is in progress.") from exc
    run.job_id = job.id
    audit(
        session,
        p.workspace_id,
        p.actor,
        "plan.requested",
        target_type="plan",
        target_id=str(run.id),
        request_id=request_id,
        ip=ip,
        data={"dataset_id": str(ds.id)},
    )
    return run, True


def run_plan_job(db: Database, job: Job, settings: Settings) -> None:
    """Job handler. Idempotent: deletes partial lines, writes lines + status + job completion in one transaction."""
    run_id = uuid.UUID(str(job.payload["plan_run_id"]))
    with db.session() as s:
        run = s.get(PlanRun, run_id)
        if run is None or run.status == "succeeded":
            jobs.complete(s, job.id)
            return
        run.status = "running"
        run.started_at = utcnow()
        ds = s.get(Dataset, run.dataset_id)
        if ds is None:
            raise RuntimeError("dataset was deleted")
        payload, plan_settings = ds.payload, PlanSettings.from_dict(run.settings)
        workspace_id = run.workspace_id

    started = time.perf_counter()
    result = build_plan(decode_payload(payload), plan_settings)
    duration_ms = round((time.perf_counter() - started) * 1000)
    rows = []
    for line in result.lines:
        d = line.to_dict()
        detail = d.pop("detail")
        rows.append(
            {
                "plan_run_id": run_id,
                "workspace_id": workspace_id,
                "sku": line.sku,
                "item_name": line.item_name[:300],
                "supplier": line.supplier[:200],
                "status": line.status,
                "status_rank": STATUS_RANK[line.status],
                "abc": line.abc,
                "order_qty": line.order_qty,
                "order_value": line.order_value,
                "data": d,
                "detail": detail,
            }
        )

    with db.session() as s:
        run = s.get(PlanRun, run_id)
        assert run is not None
        s.execute(delete(PlanLineRow).where(PlanLineRow.plan_run_id == run_id))
        for start in range(0, len(rows), 1000):
            s.execute(insert(PlanLineRow), rows[start : start + 1000])
        run.status = "succeeded"
        run.as_of = result.as_of
        run.summary = result.summary
        run.result_sha256 = result.digest()
        run.duration_ms = duration_ms
        run.finished_at = utcnow()
        run.error = None
        jobs.complete(s, job.id)
        audit(
            s,
            workspace_id,
            "worker",
            "plan.succeeded",
            target_type="plan",
            target_id=str(run_id),
            data={"skus": len(rows), "duration_ms": duration_ms},
        )
        _retain_plans(s, workspace_id, settings.retention_plans)
    log(logger, "plan computed", plan_run_id=str(run_id), skus=len(rows), duration_ms=duration_ms)


def mark_plan_failed(db: Database, job: Job, error: str) -> None:
    run_id = uuid.UUID(str(job.payload.get("plan_run_id")))
    with db.session() as s:
        run = s.get(PlanRun, run_id)
        if run is not None:
            run.status = "failed"
            run.error = error[:2000]
            run.finished_at = utcnow()
            audit(
                s,
                run.workspace_id,
                "worker",
                "plan.failed",
                target_type="plan",
                target_id=str(run_id),
                data={"error": error[:500]},
            )


def _retain_plans(session: Session, workspace_id: uuid.UUID, keep: int) -> None:
    ids = session.scalars(
        select(PlanRun.id)
        .where(PlanRun.workspace_id == workspace_id, PlanRun.status.in_(("succeeded", "failed")))
        .order_by(PlanRun.created_at.desc(), PlanRun.id)
        .offset(keep)
    ).all()
    if ids:
        session.execute(delete(PlanRun).where(PlanRun.id.in_(ids)))


def get_plan(session: Session, p: Principal, plan_id: uuid.UUID) -> PlanRun:
    run = session.scalar(select(PlanRun).where(PlanRun.id == plan_id, PlanRun.workspace_id == p.workspace_id))
    if run is None:
        raise not_found("plan")
    return run


def list_plans(session: Session, p: Principal, limit: int = 20) -> list[PlanRun]:
    return list(
        session.scalars(
            select(PlanRun)
            .where(PlanRun.workspace_id == p.workspace_id)
            .order_by(PlanRun.created_at.desc())
            .limit(limit)
        ).all()
    )


def require_succeeded(run: PlanRun) -> None:
    if run.status != "succeeded":
        raise ApiError(409, "plan_not_ready", f"The plan is {run.status}; wait until it has succeeded.")


def plan_lines(
    session: Session,
    p: Principal,
    plan_id: uuid.UUID,
    *,
    status: str | None,
    abc: str | None,
    supplier: str | None,
    q: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    run = get_plan(session, p, plan_id)
    require_succeeded(run)
    cond = [PlanLineRow.plan_run_id == run.id, PlanLineRow.workspace_id == p.workspace_id]
    if status:
        cond.append(PlanLineRow.status.in_([s.strip().upper() for s in status.split(",")]))
    if abc:
        cond.append(PlanLineRow.abc == abc.upper())
    if supplier:
        cond.append(PlanLineRow.supplier == supplier)
    if q:
        needle = f"%{q.lower()}%"
        cond.append(func.lower(PlanLineRow.sku).like(needle) | func.lower(PlanLineRow.item_name).like(needle))
    total = session.scalar(select(func.count()).select_from(PlanLineRow).where(*cond)) or 0
    rows = session.scalars(
        select(PlanLineRow.data)
        .where(*cond)
        .order_by(PlanLineRow.status_rank, PlanLineRow.order_value.desc(), PlanLineRow.sku)
        .limit(limit)
        .offset(offset)
    ).all()
    return list(rows), int(total)


def all_line_data(session: Session, run: PlanRun) -> list[dict[str, Any]]:
    return list(
        session.scalars(
            select(PlanLineRow.data)
            .where(PlanLineRow.plan_run_id == run.id)
            .order_by(PlanLineRow.status_rank, PlanLineRow.order_value.desc(), PlanLineRow.sku)
        ).all()
    )


def plan_line_detail(session: Session, p: Principal, plan_id: uuid.UUID, sku: str) -> dict[str, Any]:
    run = get_plan(session, p, plan_id)
    require_succeeded(run)
    row = session.scalar(
        select(PlanLineRow).where(
            PlanLineRow.plan_run_id == run.id, PlanLineRow.workspace_id == p.workspace_id, PlanLineRow.sku == sku
        )
    )
    if row is None:
        raise not_found("plan_line")
    return {**row.data, "detail": row.detail}


def list_audit(session: Session, p: Principal, limit: int) -> list[AuditEvent]:
    return list(
        session.scalars(
            select(AuditEvent)
            .where(AuditEvent.workspace_id == p.workspace_id)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(limit)
        ).all()
    )
