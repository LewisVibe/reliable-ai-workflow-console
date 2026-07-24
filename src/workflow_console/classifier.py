from __future__ import annotations

from typing import Any, Protocol

from pydantic import ValidationError

from .models import Category, Classification, IntakeRequest, Priority


class StructuredClassifier(Protocol):
    """Provider boundary for deterministic or model-backed classification."""

    def classify(self, request: IntakeRequest) -> Classification: ...


class JsonModelClient(Protocol):
    """Small provider seam; an Anthropic, OpenAI, or local client can sit behind it."""

    def complete_json(
        self,
        *,
        system: str,
        input_text: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]: ...


class ModelBackedClassifier:
    """Validates model output at the boundary before the workflow may use it."""

    def __init__(self, client: JsonModelClient) -> None:
        self.client = client

    def classify(self, request: IntakeRequest) -> Classification:
        payload = self.client.complete_json(
            system=(
                "Classify one customer request. Use only the allowed enum values. "
                "Set a risk flag whenever a financial, legal, safety, or security "
                "action needs human review."
            ),
            input_text=f"Subject: {request.subject}\n\n{request.body}",
            schema=Classification.model_json_schema(),
        )
        return Classification.model_validate(payload)


class ReviewOnClassifierError:
    """Convert provider or schema failures into an explicit human-review decision."""

    def __init__(self, classifier: StructuredClassifier) -> None:
        self.classifier = classifier

    def classify(self, request: IntakeRequest) -> Classification:
        try:
            return self.classifier.classify(request)
        except (RuntimeError, ValidationError):
            return Classification(
                category=Category.OTHER,
                priority=Priority.HIGH,
                confidence=0,
                route_reason=(
                    "The configured classifier failed or returned invalid structured "
                    "output. No automated routing decision was trusted."
                ),
                risk_flags=["classifier_failure"],
            )


CATEGORY_SIGNALS: list[tuple[Category, tuple[str, ...]]] = [
    (
        Category.CANCELLATION,
        ("cancel", "terminate", "close my account", "end service"),
    ),
    (
        Category.BILLING,
        ("invoice", "payment", "charged", "chargeback", "refund", "billing"),
    ),
    (
        Category.SCHEDULING,
        ("appointment", "availability", "reschedule", "booking", "technician"),
    ),
    (
        Category.SUPPORT,
        ("not working", "broken", "error", "issue", "help", "support"),
    ),
]

URGENT_SIGNALS = (
    "urgent",
    "immediately",
    "today",
    "safety",
    "gas leak",
    "flood",
    "security breach",
)

HIGH_SIGNALS = ("complaint", "escalate", "manager", "failed twice", "overdue")

RISK_SIGNALS: dict[str, tuple[str, ...]] = {
    "financial_action": ("refund", "chargeback", "bank details", "payment reversal"),
    "legal_or_regulatory": ("solicitor", "legal action", "regulator", "gdpr"),
    "safety": ("gas leak", "fire", "flood", "unsafe", "injury"),
    "security": ("security breach", "password", "account takeover", "fraud"),
}


class RuleClassifier:
    """Transparent baseline that satisfies the same schema as an LLM adapter."""

    def classify(self, request: IntakeRequest) -> Classification:
        text = f"{request.subject}\n{request.body}".lower()

        category = Category.OTHER
        matched_signal: str | None = None
        for candidate, signals in CATEGORY_SIGNALS:
            match = next((signal for signal in signals if signal in text), None)
            if match:
                category = candidate
                matched_signal = match
                break

        risk_flags = [
            flag
            for flag, signals in RISK_SIGNALS.items()
            if any(signal in text for signal in signals)
        ]

        if any(signal in text for signal in URGENT_SIGNALS):
            priority = Priority.URGENT
        elif risk_flags or any(signal in text for signal in HIGH_SIGNALS):
            priority = Priority.HIGH
        elif category is Category.OTHER:
            priority = Priority.LOW
        else:
            priority = Priority.NORMAL

        if matched_signal:
            confidence = 0.92
            reason = f'Matched the {category.value} signal "{matched_signal}".'
        else:
            confidence = 0.52
            reason = "No supported category signal was strong enough for automatic routing."

        if risk_flags:
            reason += f" Human review flags: {', '.join(risk_flags)}."

        return Classification(
            category=category,
            priority=priority,
            confidence=confidence,
            route_reason=reason,
            risk_flags=risk_flags,
        )
