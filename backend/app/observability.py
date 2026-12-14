"""Structured JSON logs, request ids and a small dependency-free Prometheus metrics registry."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            data.update(extra)
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, default=str)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("uvicorn.access",):
        logging.getLogger(noisy).disabled = True


def log(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, msg, extra={"fields": fields})


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self.hist: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = {}
        self.gauges: dict[str, float] = {}

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        with self._lock:
            self.counters[(name, tuple(sorted(labels.items())))] += value

    def observe(self, name: str, seconds: float, **labels: str) -> None:
        key = (name, tuple(sorted(labels.items())))
        with self._lock:
            h = self.hist.setdefault(key, [0.0] * (len(BUCKETS) + 2))  # buckets..., +Inf count, sum
            for i, b in enumerate(BUCKETS):
                if seconds <= b:
                    h[i] += 1
            h[len(BUCKETS)] += 1
            h[len(BUCKETS) + 1] += seconds

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self.gauges[name] = value

    def render(self) -> str:
        def fmt(labels: tuple[tuple[str, str], ...], extra: str = "") -> str:
            parts = [f'{k}="{v}"' for k, v in labels]
            if extra:
                parts.append(extra)
            return "{" + ",".join(parts) + "}" if parts else ""

        lines: list[str] = []
        with self._lock:
            for (name, labels), value in sorted(self.counters.items()):
                lines.append(f"{name}{fmt(labels)} {value:g}")
            for (name, labels), h in sorted(self.hist.items()):
                for i, b in enumerate(BUCKETS):
                    lines.append(f"{name}_bucket{fmt(labels, f'le="{b}"')} {h[i]:g}")
                lines.append(f"{name}_bucket{fmt(labels, 'le="+Inf"')} {h[len(BUCKETS)]:g}")
                lines.append(f"{name}_count{fmt(labels)} {h[len(BUCKETS)]:g}")
                lines.append(f"{name}_sum{fmt(labels)} {h[len(BUCKETS) + 1]:.6f}")
            for name, value in sorted(self.gauges.items()):
                lines.append(f"{name} {value:g}")
        return "\n".join(lines) + "\n"


METRICS = Metrics()


class Heartbeat:
    def __init__(self) -> None:
        self.last: float | None = None

    def beat(self) -> None:
        self.last = time.time()
        METRICS.set_gauge("worker_last_heartbeat_seconds", self.last)

    def status(self, enabled: bool, max_age: float = 15.0) -> str:
        if not enabled:
            return "disabled"
        if self.last is None:
            return "starting"
        return "alive" if time.time() - self.last < max_age else "stalled"


HEARTBEAT = Heartbeat()
