from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from .classifier import RuleClassifier, StructuredClassifier
from .models import (
    ActionReceipt,
    ActorActionRequest,
    DashboardSnapshot,
    IntakeRequest,
    ItemStatus,
    Priority,
    WorkItem,
)
from .store import SQLiteStore


class WorkflowEngine:
    """Coordinates intake, classification, review gates, and durable actions."""

    def __init__(
        self,
        store: SQLiteStore,
        classifier: StructuredClassifier | None = None,
        review_threshold: float = 0.78,
    ) -> None:
        self.store = store
        self.classifier = classifier or RuleClassifier()
        self.review_threshold = review_threshold

    @staticmethod
    def idempotency_key(request: IntakeRequest) -> str:
        raw = f"{request.tenant_id}|{request.source.value}|{request.external_id}"
        return sha256(raw.encode()).hexdigest()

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

    def ingest(self, request: IntakeRequest) -> tuple[WorkItem, bool]:
        classification = self.classifier.classify(request)
        key = self.idempotency_key(request)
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
        source_count = sum(
            existing.source == request.source
            for existing in self.store.list_items(request.tenant_id, limit=500)
        )
        self.store.record_source_success(
            request.tenant_id, request.source.value, source_count
        )
        return saved, created

    def approve(
        self, item_id: str, action: ActorActionRequest
    ) -> tuple[WorkItem, ActionReceipt]:
        return self.store.approve(
            item_id,
            expected_version=action.expected_version,
            actor=action.actor,
            note=action.note,
        )

    def reject(self, item_id: str, action: ActorActionRequest) -> WorkItem:
        return self.store.reject(
            item_id,
            expected_version=action.expected_version,
            actor=action.actor,
            note=action.note,
        )

    def dashboard(self, tenant_id: str) -> DashboardSnapshot:
        return self.store.dashboard(tenant_id)
