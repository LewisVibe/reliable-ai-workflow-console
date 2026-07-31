from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from .classifier import RuleClassifier, StructuredClassifier
from .errors import IdempotencyConflict, ItemNotFound
from .integrations import ActionAdapter, DryRunActionAdapter, IntegrationError
from .models import (
    ActionReceipt,
    ActorActionRequest,
    DashboardSnapshot,
    IntakeIdentity,
    IntakeReconciliation,
    IntakeRequest,
    ItemStatus,
    Priority,
    RetryActionRequest,
    Source,
    WorkItem,
)
from .store import SQLiteStore


class WorkflowEngine:
    """Coordinates intake, classification, review gates, and durable actions."""

    def __init__(
        self,
        store: SQLiteStore,
        classifier: StructuredClassifier | None = None,
        action_adapter: ActionAdapter | None = None,
        review_threshold: float = 0.78,
    ) -> None:
        self.store = store
        self.classifier = classifier or RuleClassifier()
        self.action_adapter = action_adapter or DryRunActionAdapter()
        self.review_threshold = review_threshold

    @staticmethod
    def idempotency_key_for(
        tenant_id: str,
        source: Source,
        external_id: str,
    ) -> str:
        raw = f"{tenant_id}|{source.value}|{external_id}"
        return sha256(raw.encode()).hexdigest()

    @classmethod
    def idempotency_key(cls, request: IntakeRequest) -> str:
        return cls.idempotency_key_for(
            request.tenant_id,
            request.source,
            request.external_id,
        )

    @staticmethod
    def _draft_reply(request: IntakeRequest, category: str) -> str:
        first_line = {
            "scheduling": "Thanks for getting in touch about your appointment.",
            "billing": "Thanks for flagging this billing query.",
            "cancellation": "Thanks for contacting us about your service.",
            "support": "Thanks for letting us know there is a problem.",
            "other": "Thanks for getting in touch.",
        }[category]
        return (
            f"{first_line}\n\n"
            "I have passed the details to the right person for review. "
            "We will confirm the next step shortly.\n\n"
            "Best,\nNorthstar Support"
        )

    @staticmethod
    def _changed_intake_fields(
        saved: WorkItem,
        request: IntakeRequest,
    ) -> list[str]:
        return [
            field
            for field in (
                "subject",
                "body",
                "customer_email",
                "metadata",
            )
            if getattr(saved, field) != getattr(request, field)
        ]

    def _reject_changed_replay(
        self,
        saved: WorkItem,
        request: IntakeRequest,
    ) -> None:
        changed_fields = self._changed_intake_fields(saved, request)
        if not changed_fields:
            return
        self.store.add_audit(
            tenant_id=request.tenant_id,
            item_id=saved.id,
            event_type="duplicate_payload_mismatch",
            actor="workflow-engine",
            details={"changed_fields": changed_fields},
        )
        raise IdempotencyConflict(
            "external event identity was reused with different content"
        )

    def _record_source_success(self, request: IntakeRequest) -> None:
        source_count = sum(
            existing.source == request.source
            for existing in self.store.list_items(request.tenant_id, limit=500)
        )
        self.store.record_source_success(
            request.tenant_id, request.source.value, source_count
        )

    def ingest(self, request: IntakeRequest) -> tuple[WorkItem, bool]:
        key = self.idempotency_key(request)
        try:
            existing = self.store.get_item_by_idempotency_key(key)
        except ItemNotFound:
            existing = None
        if existing is not None:
            self.store.add_audit(
                tenant_id=existing.tenant_id,
                item_id=existing.id,
                event_type="duplicate_ignored",
                actor="workflow-engine",
                details={
                    "source": request.source.value,
                    "external_id": request.external_id,
                },
            )
            self._reject_changed_replay(existing, request)
            self._record_source_success(request)
            return existing, False

        classification = self.classifier.classify(request)
        now = datetime.now(UTC)
        requires_review = (
            classification.confidence < self.review_threshold
            or classification.priority in {Priority.HIGH, Priority.URGENT}
            or bool(classification.risk_flags)
            or request.customer_email is None
        )
        status = ItemStatus.NEEDS_REVIEW if requires_review else ItemStatus.READY
        item = WorkItem(
            id=f"wi_{key[:18]}",
            tenant_id=request.tenant_id,
            source=request.source,
            external_id=request.external_id,
            idempotency_key=key,
            subject=request.subject,
            body=request.body,
            customer_email=request.customer_email,
            metadata=request.metadata,
            category=classification.category,
            priority=classification.priority,
            confidence=classification.confidence,
            route_reason=classification.route_reason,
            risk_flags=classification.risk_flags,
            status=status,
            draft_reply=self._draft_reply(request, classification.category.value),
            version=1,
            created_at=now,
            updated_at=now,
        )
        saved, created = self.store.create_item(item)
        if not created:
            self._reject_changed_replay(saved, request)
        self._record_source_success(request)
        return saved, created

    def reconcile(self, identity: IntakeIdentity) -> IntakeReconciliation:
        key = self.idempotency_key_for(
            identity.tenant_id,
            identity.source,
            identity.external_id,
        )
        try:
            item = self.store.get_item_by_idempotency_key(key)
        except ItemNotFound:
            self.store.add_audit(
                tenant_id=identity.tenant_id,
                item_id=None,
                event_type="integration_reconciliation_miss",
                actor="n8n-integration",
                details={"source": identity.source.value},
            )
            raise
        self.store.add_audit(
            tenant_id=item.tenant_id,
            item_id=item.id,
            event_type="integration_reconciled",
            actor="n8n-integration",
            details={"source": identity.source.value},
        )
        return IntakeReconciliation(
            found=True,
            item_id=item.id,
            idempotency_key=item.idempotency_key,
            status=item.status,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )

    def approve(
        self, item_id: str, action: ActorActionRequest
    ) -> tuple[WorkItem, ActionReceipt]:
        item, receipt, should_dispatch = self.store.prepare_approval(
            item_id,
            expected_version=action.expected_version,
            actor=action.actor,
            note=action.note,
        )
        if not should_dispatch:
            return item, receipt
        return self._dispatch(item, receipt)

    def _dispatch(
        self, item: WorkItem, receipt: ActionReceipt
    ) -> tuple[WorkItem, ActionReceipt]:
        try:
            result = self.action_adapter.execute(
                item, idempotency_key=receipt.idempotency_key
            )
        except IntegrationError as exc:
            return self.store.fail_action(receipt.id, error=str(exc))
        return self.store.complete_action(
            receipt.id,
            external_ref=result.external_ref,
        )

    def retry(
        self, receipt_id: str, action: RetryActionRequest
    ) -> tuple[WorkItem, ActionReceipt]:
        item, receipt = self.store.prepare_retry(
            receipt_id,
            actor=action.actor,
            note=action.note,
        )
        return self._dispatch(item, receipt)

    def reject(self, item_id: str, action: ActorActionRequest) -> WorkItem:
        return self.store.reject(
            item_id,
            expected_version=action.expected_version,
            actor=action.actor,
            note=action.note,
        )

    def dashboard(self, tenant_id: str) -> DashboardSnapshot:
        return self.store.dashboard(tenant_id)
