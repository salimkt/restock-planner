"""Standalone worker process (scaling path): ``python -m app.worker``.

Runs the same job loop as the API's in-process worker. Set WORKER_ENABLED=false on API instances once
dedicated workers run.
"""

from __future__ import annotations

import signal
import threading

from . import services
from .config import get_settings
from .db import Database
from .jobs import Worker
from .main import run_migrations
from .observability import setup_logging


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    if settings.run_migrations_on_start:
        run_migrations(settings)
    db = Database(settings.database_url, settings.db_pool_size)
    worker = Worker(
        db,
        settings,
        {services.PLAN_JOB: lambda d, j: services.run_plan_job(d, j, settings)},
        on_dead=services.mark_plan_failed,
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    worker.start()
    stop.wait()
    worker.stop()


if __name__ == "__main__":
    main()
