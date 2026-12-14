"""Request and response models (the public API contract)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .engine.settings import PlanSettings


class Health(BaseModel):
    status: str
    db: str
    worker: str
    version: str
    engine_version: str


class WorkspaceIn(BaseModel):
    name: str = Field(default="My workspace", min_length=1, max_length=120)


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    created_at: datetime


class WorkspaceCreated(BaseModel):
    workspace: WorkspaceOut
    api_key: str = Field(description="Shown once. Store it; only its hash is kept on the server.")


class DatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    source: str
    erp: str
    sha256: str
    engine_version: str
    sku_count: int
    rows_used: int
    start_date: date
    end_date: date
    suggested_as_of: date | None
    quality: dict[str, Any]
    created_at: datetime


class DatasetCreated(DatasetOut):
    created: bool


class PlanSettingsIn(BaseModel):
    service_level_a: float = Field(default=0.98, ge=0.5, le=0.999)
    service_level_b: float = Field(default=0.95, ge=0.5, le=0.999)
    service_level_c: float = Field(default=0.90, ge=0.5, le=0.999)
    review_days: int = Field(default=7, ge=1, le=90)
    as_of: date | None = None
    default_lead_time_days: float = Field(default=14.0, ge=1, le=365)
    default_lead_time_sd_days: float = Field(default=3.0, ge=0, le=120)
    dead_stock_weeks: int = Field(default=13, ge=4, le=104)
    holding_rate: float = Field(default=0.24, ge=0, le=2)
    ordering_cost: float = Field(default=0.0, ge=0)
    horizon_weeks: int = Field(default=12, ge=4, le=52)

    def to_engine(self) -> PlanSettings:
        return PlanSettings(**self.model_dump())


class PlanIn(BaseModel):
    dataset_id: uuid.UUID
    settings: PlanSettingsIn = Field(default_factory=PlanSettingsIn)


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    dataset_id: uuid.UUID
    status: str
    settings: dict[str, Any]
    cache_key: str
    engine_version: str
    as_of: date | None
    summary: dict[str, Any]
    result_sha256: str | None
    error: str | None
    duration_ms: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class PlanRequested(PlanOut):
    created: bool


class LinesPage(BaseModel):
    items: list[dict[str, Any]]
    total: int
    limit: int
    offset: int


class PurchaseOrder(BaseModel):
    supplier: str
    lines: int
    urgent: int
    value: float
    items: list[dict[str, Any]]


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    actor: str
    action: str
    target_type: str | None
    target_id: str | None
    request_id: str | None
    data: dict[str, Any]
    created_at: datetime


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str | None
    details: Any = None


class ErrorOut(BaseModel):
    error: ErrorBody
