from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(StrEnum):
    EMAIL = "email"
    WEB_FORM = "web_form"
    CRM = "crm"
    WEBHOOK = "webhook"


class Category(StrEnum):
    SCHEDULING = "scheduling"
    BILLING = "billing"
    CANCELLATION = "cancellation"
    SUPPORT = "support"
    OTHER = "other"


class Priority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class ItemStatus(StrEnum):
    NEEDS_REVIEW = "needs_review"
    READY = "ready"
    ACTION_PENDING = "action_pending"
    COMPLETED = "completed"
    REJECTED = "rejected"
    ACTION_FAILED = "action_failed"


class ActionStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


class IntakeRequest(StrictModel):
    tenant_id: str = Field(min_length=3, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]+$")
    source: Source
    external_id: str = Field(min_length=2, max_length=160)
    subject: str = Field(min_length=2, max_length=240)
    body: str = Field(min_length=5, max_length=10_000)
    customer_email: EmailStr | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    received_at: datetime

    @field_validator("received_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("received_at must include a timezone")
        return value


class IntakeIdentity(StrictModel):
    tenant_id: str = Field(min_length=3, max_length=80, pattern=r"^[a-z0-9][a-z0-9-]+$")
    source: Source
    external_id: str = Field(min_length=2, max_length=160)


class Classification(StrictModel):
    category: Category
    priority: Priority
    confidence: float = Field(ge=0, le=1)
    route_reason: str = Field(min_length=4, max_length=500)
    risk_flags: list[str] = Field(default_factory=list)


class WorkItem(StrictModel):
    id: str
    tenant_id: str
    source: Source
    external_id: str
    idempotency_key: str
    subject: str
    body: str
    customer_email: EmailStr | None
    metadata: dict[str, Any]
    category: Category
    priority: Priority
    confidence: float
    route_reason: str
    risk_flags: list[str]
    status: ItemStatus
    draft_reply: str
    version: int
    created_at: datetime
    updated_at: datetime


class AuditEvent(StrictModel):
    id: int
    tenant_id: str
    item_id: str | None
    event_type: str
    actor: str
    details: dict[str, Any]
    occurred_at: datetime


class ActionReceipt(StrictModel):
    id: str
    item_id: str
    idempotency_key: str
    action_kind: str
    status: ActionStatus
    attempt_count: int
    external_ref: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class SourceHealth(StrictModel):
    tenant_id: str
    source_id: str
    status: str
    item_count: int
    consecutive_failures: int
    last_error: str | None
    updated_at: datetime


class ActorActionRequest(StrictModel):
    actor: str = Field(min_length=2, max_length=120)
    expected_version: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=500)


class RetryActionRequest(StrictModel):
    actor: str = Field(min_length=2, max_length=120)
    note: str | None = Field(default=None, max_length=500)


class DashboardMetrics(StrictModel):
    total_items: int
    needs_review: int
    completed: int
    high_priority: int
    duplicate_events: int
    failed_actions: int


class DashboardSnapshot(StrictModel):
    tenant_id: str
    generated_at: datetime
    metrics: DashboardMetrics
    items: list[WorkItem]
    audit_events: list[AuditEvent]
    action_receipts: list[ActionReceipt]
    source_health: list[SourceHealth]


class IntakeReconciliation(StrictModel):
    found: bool
    item_id: str
    idempotency_key: str
    status: ItemStatus
    created_at: datetime
    updated_at: datetime
