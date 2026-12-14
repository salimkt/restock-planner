"""Print the OpenAPI document: ``python -m app.openapi > ../docs/openapi.json``."""

from __future__ import annotations

import json
import sys

from .config import Settings
from .main import create_app


def main() -> None:
    app = create_app(Settings(worker_enabled=False, run_migrations_on_start=False, database_url="sqlite://"))
    sys.stdout.write(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
