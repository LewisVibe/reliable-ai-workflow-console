from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest

from workflow_console.classifier import RuleClassifier
from workflow_console.engine import WorkflowEngine
from workflow_console.errors import IdempotencyConflict
from workflow_console.integrations import ActionResult, IntegrationError
from workflow_console.models import (
    ActorActionRequest,
    Classification,
    IntakeRequest,
    ItemStatus,
    RetryActionRequest,
    Source,
)
from workflow_console.seed import DEMO_TENANT, seed_demo
from workflow_console.store import (
    InvalidTransition,
    ItemNotFound,
    SQLiteStore,
    VersionConflict,
)


class CountingClassifier:
    def __init__(self) -> None:
        self.calls = 0
        self.delegate = RuleClassifier()

    def classify(self, request: IntakeRequest) -> Classification:
        self.calls += 1
        return self.delegate.classify(request)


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


def test_sequential_replay_skips_classification_work(
    store: SQLiteStore,
    scheduling_request: IntakeRequest,
) -> None:
    classifier = CountingClassifier()
    engine = WorkflowEngine(store, classifier=classifier)

    first, first_created = engine.ingest(scheduling_request)
    second, second_created = engine.ingest(scheduling_request)

    assert first_created is True
    assert second_created is False
    assert second.id == first.id
    assert classifier.calls == 1


def test_reused_event_identity_with_changed_content_is_rejected(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    engine.ingest(scheduling_request)
    changed = scheduling_request.model_copy(
        update={"body": "Please move this appointment to Monday morning instead."}
    )

    with pytest.raises(IdempotencyConflict, match="reused with different content"):
        engine.ingest(changed)

    snapshot = engine.dashboard("test-tenant")
    assert snapshot.metrics.total_items == 1
    assert snapshot.metrics.duplicate_events == 1
    assert any(
        event.event_type == "duplicate_payload_mismatch"
        and event.details == {"changed_fields": ["body"]}
        for event in snapshot.audit_events
    )


def test_concurrent_duplicate_delivery_creates_exactly_one_item(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(
            executor.map(lambda _: engine.ingest(scheduling_request), range(12))
        )

    items = [item for item, _ in results]
    assert sum(created for _, created in results) == 1
    assert {item.id for item in items} == {items[0].id}
    snapshot = engine.dashboard("test-tenant")
    assert snapshot.metrics.total_items == 1
    assert snapshot.metrics.duplicate_events == 11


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
    assert updated.version == 3
    assert receipt.external_ref == f"dry-run://crm/{item.id}"
    assert receipt.attempt_count == 1


def test_repeated_approve_returns_same_receipt(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    item, _ = engine.ingest(scheduling_request)
    action = ActorActionRequest(actor="reviewer", expected_version=1)
    _, first = engine.approve(item.id, action)
    _, second = engine.approve(item.id, action)
    assert second.id == first.id
    assert len(engine.store.list_audit_events("test-tenant")) == 3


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
            ActorActionRequest(actor="reviewer", expected_version=3),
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


class RecoveringActionAdapter:
    name = "test"
    external_actions_enabled = True

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, item, *, idempotency_key: str) -> ActionResult:
        self.calls += 1
        if self.calls == 1:
            raise IntegrationError("temporary CRM outage")
        return ActionResult(external_ref=f"crm://deal/{item.id}")


def test_failed_action_can_be_retried_safely(
    store: SQLiteStore, scheduling_request: IntakeRequest
) -> None:
    adapter = RecoveringActionAdapter()
    engine = WorkflowEngine(store, action_adapter=adapter)
    item, _ = engine.ingest(scheduling_request)

    failed_item, failed_receipt = engine.approve(
        item.id,
        ActorActionRequest(actor="reviewer", expected_version=1),
    )
    assert failed_item.status is ItemStatus.ACTION_FAILED
    assert failed_receipt.status.value == "failed"
    assert failed_receipt.attempt_count == 1

    completed_item, completed_receipt = engine.retry(
        failed_receipt.id,
        RetryActionRequest(actor="reviewer", note="CRM recovered"),
    )
    assert completed_item.status is ItemStatus.COMPLETED
    assert completed_receipt.attempt_count == 2
    assert completed_receipt.external_ref == f"crm://deal/{item.id}"
    assert adapter.calls == 2


def test_dashboard_metrics_are_not_truncated_to_display_limit(store: SQLiteStore) -> None:
    engine = WorkflowEngine(store)
    for index in range(55):
        request = IntakeRequest(
            tenant_id="large-tenant",
            source=Source.WEB_FORM,
            external_id=f"lead-{index}",
            subject="Move my appointment",
            body="Please move the appointment to Friday afternoon.",
            customer_email="customer@example.com",
            metadata={"batch": "load-test"},
            received_at=datetime.now(UTC),
        )
        engine.ingest(request)

    snapshot = engine.dashboard("large-tenant")
    assert snapshot.metrics.total_items == 55
    assert len(snapshot.items) == 50


def test_duplicate_metric_is_not_truncated_to_audit_display_limit(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    engine.ingest(scheduling_request)
    for _ in range(35):
        engine.ingest(scheduling_request)
    snapshot = engine.dashboard("test-tenant")
    assert snapshot.metrics.duplicate_events == 35
    assert len(snapshot.audit_events) == 30


def test_reset_removes_all_tenant_data(
    engine: WorkflowEngine, scheduling_request: IntakeRequest
) -> None:
    engine.ingest(scheduling_request)
    engine.store.reset_tenant("test-tenant")
    snapshot = engine.dashboard("test-tenant")
    assert snapshot.metrics.total_items == 0
    assert snapshot.audit_events == []
    assert snapshot.source_health == []
