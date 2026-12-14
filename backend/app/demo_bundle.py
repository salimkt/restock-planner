"""The demo dataset is identical for every workspace, so it is generated and parsed once.

`python -m app.demo_bundle` runs at build time and writes var/demo_bundle.json.gz. At runtime the API loads that
file, or builds the bundle on first use when the file is missing or stale. Either way a demo request only inserts a
row; it no longer spends seconds of CPU re-parsing the same 42,000-line register (about 12 s on a free instance).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import logging
import threading
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .engine import ENGINE_VERSION

if TYPE_CHECKING:
    from .services import PreparedDataset

logger = logging.getLogger("restock.demo")
BUNDLE_PATH = Path(__file__).resolve().parent.parent / "var" / "demo_bundle.json.gz"
_SOURCES = ("engine/synthetic.py", "engine/ingest.py", "services.py")
_lock = threading.Lock()
_cached: tuple[PreparedDataset, date] | None = None


def source_digest() -> str:
    """Changes whenever the code that shapes the demo payload changes, so a stale file is never served."""
    h = hashlib.sha256(ENGINE_VERSION.encode())
    root = Path(__file__).resolve().parent
    for rel in _SOURCES:
        h.update((root / rel).read_bytes())
    return h.hexdigest()


def _to_doc(prepared: PreparedDataset, as_of: date) -> dict[str, Any]:
    return {
        "source_digest": source_digest(),
        "as_of": as_of.isoformat(),
        "sha256": prepared.sha256,
        "erp": prepared.erp,
        "sku_count": prepared.sku_count,
        "rows_used": prepared.rows_used,
        "start_date": prepared.start_date.isoformat(),
        "end_date": prepared.end_date.isoformat(),
        "quality": prepared.quality,
        "payload": base64.b64encode(prepared.payload).decode(),
    }


def _from_doc(doc: dict[str, Any]) -> tuple[PreparedDataset, date]:
    from .services import PreparedDataset

    prepared = PreparedDataset(
        sha256=str(doc["sha256"]),
        erp=str(doc["erp"]),
        sku_count=int(doc["sku_count"]),
        rows_used=int(doc["rows_used"]),
        start_date=date.fromisoformat(doc["start_date"]),
        end_date=date.fromisoformat(doc["end_date"]),
        quality=dict(doc["quality"]),
        payload=base64.b64decode(doc["payload"]),
    )
    return prepared, date.fromisoformat(doc["as_of"])


def write(path: Path = BUNDLE_PATH) -> Path:
    from .services import build_demo

    prepared, as_of = build_demo()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(_to_doc(prepared, as_of), sort_keys=True).encode(), mtime=0))
    return path


def load(path: Path = BUNDLE_PATH) -> tuple[PreparedDataset, date] | None:
    if not path.exists():
        return None
    try:
        doc = json.loads(gzip.decompress(path.read_bytes()))
    except (OSError, ValueError):
        logger.warning("demo bundle unreadable, rebuilding", extra={"path": str(path)})
        return None
    if doc.get("source_digest") != source_digest():
        logger.info("demo bundle is stale, rebuilding", extra={"path": str(path)})
        return None
    return _from_doc(doc)


def get() -> tuple[PreparedDataset, date]:
    global _cached
    with _lock:
        if _cached is None:
            from .services import build_demo

            _cached = load() or build_demo()
        return _cached


if __name__ == "__main__":
    out = write()
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
