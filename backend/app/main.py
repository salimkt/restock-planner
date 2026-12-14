"""FastAPI application factory: middleware, error handlers, migrations and the in-process worker."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import services
from .api.routes import router
from .config import VERSION, Settings, get_settings
from .db import Database, normalize_url
from .errors import ApiError, error_body
from .jobs import Worker
from .observability import METRICS, log, setup_logging
from .ratelimit import TokenBucket

logger = logging.getLogger("restock.http")
BACKEND_DIR = Path(__file__).resolve().parent.parent
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


def run_migrations(settings: Settings) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.attributes["url"] = normalize_url(settings.migration_database_url or settings.database_url)
    command.upgrade(cfg, "head")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level)
    db = Database(settings.database_url, settings.db_pool_size)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.run_migrations_on_start:
            run_migrations(settings)
        worker: Worker | None = None
        if settings.worker_enabled:
            worker = Worker(
                db,
                settings,
                {services.PLAN_JOB: lambda d, j: services.run_plan_job(d, j, settings)},
                on_dead=services.mark_plan_failed,
            )
            worker.start()
        app.state.worker = worker
        log(logger, "startup", version=VERSION, db=db.dialect, worker=bool(worker), env=settings.environment)
        yield
        if worker:
            worker.stop()
        db.engine.dispose()

    app = FastAPI(
        title="Restock Planner API",
        version=VERSION,
        description="Explainable reorder and safety-stock planning for distributors. Deterministic: no AI at "
        "runtime. Authenticate with the workspace key in the `X-API-Key` header.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.limiters = {
        "workspace": TokenBucket(settings.rate_workspace_per_minute),
        "upload": TokenBucket(settings.rate_upload_per_minute),
    }

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_list,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["X-API-Key", "Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
        expose_headers=["X-Request-ID", "Content-Disposition"],
        max_age=600,
    )

    @app.middleware("http")
    async def observe(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 8 <= len(incoming) <= 64 and incoming.replace("-", "").isalnum() else uuid.uuid4().hex
        request.state.request_id = rid
        request.state.workspace = None
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            elapsed = time.perf_counter() - started
            route = request.scope.get("route")
            path = getattr(route, "path", "unmatched")
            METRICS.inc("http_requests_total", method=request.method, route=path, status=str(status))
            METRICS.observe("http_request_duration_seconds", elapsed, method=request.method, route=path)
            log(
                logger,
                "request",
                request_id=rid,
                method=request.method,
                path=path,
                status=status,
                duration_ms=round(elapsed * 1000, 1),
                workspace=request.state.workspace,
            )
        response.headers["X-Request-ID"] = rid
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith(DOCS_PATHS):
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        if request.headers.get("x-forwarded-proto") == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    def rid(request: Request) -> str | None:
        return getattr(request.state, "request_id", None)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, rid(request), exc.details), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": list(e.get("loc", [])), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse(
            error_body("validation_error", "The request is not valid.", rid(request), details), status_code=422
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return JSONResponse(error_body(code, str(exc.detail), rid(request)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", extra={"fields": {"request_id": rid(request)}})
        return JSONResponse(
            error_body("internal_error", "Something went wrong on our side.", rid(request)), status_code=500
        )

    @app.get("/", include_in_schema=False)
    def root() -> dict[str, str]:
        return {"name": "Restock Planner API", "version": VERSION, "docs": "/docs", "health": "/api/health"}

    app.include_router(router)
    return app


app = create_app()
