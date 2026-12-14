"""Plan settings. Frozen and canonically serialisable so they can be part of a cache key."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any


@dataclass(frozen=True)
class PlanSettings:
    service_level_a: float = 0.98
    service_level_b: float = 0.95
    service_level_c: float = 0.90
    review_days: int = 7
    as_of: date | None = None
    default_lead_time_days: float = 14.0
    default_lead_time_sd_days: float = 3.0
    dead_stock_weeks: int = 13
    holding_rate: float = 0.24  # annual carrying cost as a share of unit cost
    ordering_cost: float = 0.0  # cost per purchase order; 0 disables EOQ
    horizon_weeks: int = 12
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("service_level_a", "service_level_b", "service_level_c"):
            value = getattr(self, name)
            if not 0.5 <= value <= 0.999:
                raise ValueError(f"{name} must be between 0.5 and 0.999")
        if not 1 <= self.review_days <= 90:
            raise ValueError("review_days must be between 1 and 90")
        if self.default_lead_time_days < 1:
            raise ValueError("default_lead_time_days must be at least 1")
        if self.default_lead_time_sd_days < 0:
            raise ValueError("default_lead_time_sd_days must be >= 0")
        if not 4 <= self.dead_stock_weeks <= 104:
            raise ValueError("dead_stock_weeks must be between 4 and 104")
        if not 4 <= self.horizon_weeks <= 52:
            raise ValueError("horizon_weeks must be between 4 and 52")

    def service_level(self, abc: str) -> float:
        return {"A": self.service_level_a, "B": self.service_level_b}.get(abc, self.service_level_c)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["as_of"] = self.as_of.isoformat() if self.as_of else None
        return data

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlanSettings:
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in known}
        as_of = clean.get("as_of")
        if isinstance(as_of, str) and as_of:
            clean["as_of"] = date.fromisoformat(as_of)
        elif not as_of:
            clean["as_of"] = None
        return cls(**clean)
