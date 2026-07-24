from __future__ import annotations

from datetime import UTC, datetime

import pytest

from workflow_console.engine import WorkflowEngine
from workflow_console.models import ActorActionRequest, IntakeRequest, ItemStatus, Source
from workflow_console.seed import DEMO_TENANT, seed_demo
from workflow_console.store import (
    InvalidTransition,
    ItemNotFound,
    SQLiteStore,
    VersionConflict,
)


def test_ingest_creates_ready_item(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, created = engine.ingest(scheduling_request)
    assert created is True
    assert item.status is ItemStatus.READY
    assert item.category.value == "scheduling"
    assert "never" not in item.draft_reply.lower()


def test_replayed_event_is_ignored(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    first, first_created = engine.ingest(scheduling_request)
    second, second_created = engine.ingest(scheduling_request)
    assert first_created is True
    assert second_created is False
    assert first.id == second.id
    assert engine.dashboard("test-tenant").metrics.duplicate_events == 1


def test_idempotency_key_changes_by_source(scheduling_request: IntakeRequest) -> None:
    email_key = WorkflowEngine.idempotency_key(scheduling_request)
    webhook = scheduling_request.model_copy(update={"source": Source.WEBHOOK})
    assert WorkflowEngine.idempotency_key(webhook) != email_key


def test_low_confidence_item_requires_review(engine: WorkflowEngine) -> None:
    request = IntakeRequest(
        tenant_id="test-tenant",
        source=Source.CRM,
        external_id="note-1",
        subject="Call them back",
        body="A short and ambiguous note from the phone.",
        received_at=datetime.now(UTC),
    )
    item, _ = engine.ingest(request)
    assert item.status is ItemStatus.NEEDS_REVIEW
    assert item.confidence < engine.review_threshold


def test_high_risk_item_requires_review(engine: WorkflowEngine) -> None:
    request = IntakeRequest(
        tenant_id="test-tenant",
        source=Source.EMAIL,
        external_id="mail-risk",
        subject="Refund requested",
        body="Please refund the duplicate payment today.",
        customer_email="customer@example.com",
        received_at=datetime.now(UTC),
    )
    item, _ = engine.ingest(request)
    assert item.status is ItemStatus.NEEDS_REVIEW
    assert item.risk_flags == ["financial_action"]


def test_approve_records_completed_receipt(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    updated, receipt = engine.approve(
        item.id,
        ActorActionRequest(actor="reviewer", expected_version=1),
    )
    assert updated.status is ItemStatus.COMPLETED
    assert updated.version == 2
    assert receipt.external_ref == f"demo://approved-draft/{item.id}"


def test_repeated_approve_returns_same_receipt(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    action = ActorActionRequest(actor="reviewer", expected_version=1)
    _, first = engine.approve(item.id, action)
    _, second = engine.approve(item.id, action)
    assert second.id == first.id
    assert len(engine.store.list_audit_events("test-tenant")) == 2


def test_version_conflict_prevents_stale_action(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    with pytest.raises(VersionConflict):
        engine.approve(
            item.id,
            ActorActionRequest(actor="reviewer", expected_version=99),
        )


def test_reject_closes_item(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    rejected = engine.reject(
        item.id,
        ActorActionRequest(actor="reviewer", expected_version=1, note="Needs edits"),
    )
    assert rejected.status is ItemStatus.REJECTED
    assert rejected.version == 2


def test_cannot_reject_completed_item(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    engine.approve(item.id, ActorActionRequest(actor="reviewer", expected_version=1))
    with pytest.raises(InvalidTransition):
        engine.reject(
            item.id,
            ActorActionRequest(actor="reviewer", expected_version=2),
        )


def test_missing_item_raises(store: SQLiteStore) -> None:
    with pytest.raises(ItemNotFound):
        store.get_item("does-not-exist")


def test_source_failure_accumulates(store: SQLiteStore) -> None:
    first = store.record_source_failure("test-tenant", "calendar", "timeout")
    second = store.record_source_failure("test-tenant", "calendar", "still timing out")
    assert first.consecutive_failures == 1
    assert second.consecutive_failures == 2
    assert second.status == "degraded"


def test_source_success_recovers_degraded_source(store: SQLiteStore) -> None:
    store.record_source_failure("test-tenant", "calendar", "timeout")
    health = store.record_source_success("test-tenant", "calendar", 12)
    assert health.status == "healthy"
    assert health.consecutive_failures == 0
    assert health.item_count == 12


def test_demo_seed_has_mixed_operational_state(store: SQLiteStore) -> None:
    engine = WorkflowEngine(store)
    seed_demo(engine)
    snapshot = engine.dashboard(DEMO_TENANT)
    assert snapshot.metrics.total_items == 6
    assert snapshot.metrics.completed == 1
    assert snapshot.metrics.high_priority == 2
    assert snapshot.metrics.duplicate_events == 1
    assert any(source.status == "degraded" for source in snapshot.source_health)


def test_reset_removes_all_tenant_data(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    engine.ingest(scheduling_request)
    engine.store.reset_tenant("test-tenant")
    snapshot = engine.dashboard("test-tenant")
    assert snapshot.metrics.total_items == 0
    assert snapshot.audit_events == []
    assert snapshot.source_health == []
