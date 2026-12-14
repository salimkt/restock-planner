"""Postgres-backed job queue: at-least-once delivery with leases, retries and a dead-letter state.

Claiming uses ``UPDATE ... WHERE id = (SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id`` so several
workers can poll the same table without double-claiming. On SQLite (local/tests) ``FOR UPDATE`` is a no-op
and one process is assumed. Handlers must be idempotent: a job can run again after a lease expires.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from .config import Settings
from .db import Database
from .models import Job, utcnow
from .observability import HEARTBEAT, METRICS, log

logger = logging.getLogger("restock.jobs")
Handler = Callable[[Database, Job], None]


def backoff_seconds(attempts: int, base: float, cap: float) -> float:
    return float(min(base * (2 ** max(attempts - 1, 0)), cap))


def enqueue(
    session: Session,
    *,
    workspace_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    max_attempts: int,
    idempotency_key: str | None = None,
) -> Job:
    job = Job(
        workspace_id=workspace_id,
        kind=kind,
        payload=payload,
        max_attempts=max_attempts,
        idempotency_key=idempotency_key,
        status="queued",
        run_after=utcnow(),
    )
    session.add(job)
    session.flush()
    METRICS.inc("jobs_total", kind=kind, status="queued")
    return job


def claim(db: Database, worker_id: str, lease_seconds: int) -> Job | None:
    now = utcnow()
    with db.session() as s:
        candidate = (
            select(Job.id)
            .where(
                or_(
                    and_(Job.status == "queued", Job.run_after <= now),
                    and_(Job.status == "running", Job.locked_until < now),
                )
            )
            .order_by(Job.run_after, Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        job_id = s.execute(
            update(Job)
            .where(Job.id == candidate)
            .values(
                status="running",
                attempts=Job.attempts + 1,
                locked_by=worker_id,
                locked_until=now + timedelta(seconds=lease_seconds),
                started_at=now,
                updated_at=now,
            )
            .returning(Job.id)
        ).scalar_one_or_none()
        if job_id is None:
            return None
        job = s.get(Job, job_id)
        assert job is not None
        s.expunge(job)
        return job


def complete(session: Session, job_id: uuid.UUID) -> None:
    session.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(status="succeeded", finished_at=utcnow(), locked_until=None, last_error=None)
    )


def fail(db: Database, job: Job, error: str, settings: Settings) -> str:
    """Return the new status: queued (retry later) or dead."""
    now = utcnow()
    dead = job.attempts >= job.max_attempts
    status = "dead" if dead else "queued"
    delay = backoff_seconds(job.attempts, settings.job_backoff_base_seconds, settings.job_backoff_cap_seconds)
    with db.session() as s:
        s.execute(
            update(Job)
            .where(Job.id == job.id)
            .values(
                status=status,
                last_error=error[:4000],
                locked_until=None,
                updated_at=now,
                run_after=now if dead else now + timedelta(seconds=delay),
                finished_at=now if dead else None,
            )
        )
    METRICS.inc("jobs_total", kind=job.kind, status=status)
    return status


class Worker:
    """Polls the jobs table in a background thread. Concurrency 1 per process by design."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        handlers: dict[str, Handler],
        on_dead: Callable[[Database, Job, str], None] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.handlers = handlers
        self.on_dead = on_dead
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="restock-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def run_once(self) -> bool:
        """Claim and run at most one job. Returns True if a job was processed."""
        job = claim(self.db, self.worker_id, self.settings.job_lease_seconds)
        if job is None:
            return False
        handler = self.handlers.get(job.kind)
        started = time.perf_counter()
        log(logger, "job started", job_id=str(job.id), kind=job.kind, attempt=job.attempts)
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind {job.kind!r}")
            handler(self.db, job)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            status = fail(self.db, job, err + "\n" + traceback.format_exc(limit=5), self.settings)
            log(
                logger,
                "job failed",
                logging.WARNING,
                job_id=str(job.id),
                kind=job.kind,
                attempt=job.attempts,
                status=status,
                error=err,
            )
            if status == "dead" and self.on_dead:
                self.on_dead(self.db, job, err)
        else:
            METRICS.inc("jobs_total", kind=job.kind, status="succeeded")
            log(
                logger,
                "job succeeded",
                job_id=str(job.id),
                kind=job.kind,
                attempt=job.attempts,
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        finally:
            METRICS.observe("jobs_duration_seconds", time.perf_counter() - started, kind=job.kind)
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            HEARTBEAT.beat()
            try:
                busy = self.run_once()
            except Exception:  # DB outage etc.: log and keep polling
                logger.exception("worker loop error")
                busy = False
            if not busy:
                self._stop.wait(self.settings.worker_poll_seconds)
