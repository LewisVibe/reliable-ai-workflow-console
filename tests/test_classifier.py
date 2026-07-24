from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from workflow_console.classifier import (
    ModelBackedClassifier,
    ReviewOnClassifierError,
    RuleClassifier,
)
from workflow_console.models import Category, IntakeRequest, Priority, Source


def request_for(text: str) -> IntakeRequest:
    return IntakeRequest(
        tenant_id="classification-tests",
        source=Source.WEB_FORM,
        external_id=f"test-{abs(hash(text))}",
        subject=text,
        body="Please review this customer request.",
        customer_email="customer@example.com",
        received_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("Please cancel my plan", Category.CANCELLATION),
        ("Question about an invoice", Category.BILLING),
        ("Move my appointment", Category.SCHEDULING),
        ("Controller is not working", Category.SUPPORT),
    ],
)
def test_detects_supported_categories(text: str, category: Category) -> None:
    result = RuleClassifier().classify(request_for(text))
    assert result.category is category
    assert result.confidence == 0.92


def test_unknown_request_is_low_confidence() -> None:
    result = RuleClassifier().classify(request_for("A quick general question"))
    assert result.category is Category.OTHER
    assert result.priority is Priority.LOW
    assert result.confidence == 0.52


def test_safety_language_is_urgent_and_flagged() -> None:
    result = RuleClassifier().classify(request_for("Urgent gas leak reported"))
    assert result.priority is Priority.URGENT
    assert "safety" in result.risk_flags
    assert "Human review flags" in result.route_reason


def test_financial_action_is_high_priority() -> None:
    result = RuleClassifier().classify(request_for("Please issue a refund"))
    assert result.category is Category.BILLING
    assert result.priority is Priority.HIGH
    assert result.risk_flags == ["financial_action"]


def test_security_risk_is_detected() -> None:
    result = RuleClassifier().classify(request_for("Possible account takeover"))
    assert "security" in result.risk_flags
    assert result.priority is Priority.HIGH


class FakeModelClient:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.schema: dict[str, object] | None = None

    def complete_json(
        self,
        *,
        system: str,
        input_text: str,
        schema: dict[str, object],
    ) -> dict[str, object]:
        assert "Classify" in system
        assert "Subject:" in input_text
        self.schema = schema
        return self.payload


def test_model_adapter_validates_structured_output() -> None:
    client = FakeModelClient(
        {
            "category": "support",
            "priority": "normal",
            "confidence": 0.86,
            "route_reason": "The customer reports a product fault.",
            "risk_flags": [],
        }
    )
    result = ModelBackedClassifier(client).classify(request_for("Product fault"))
    assert result.category is Category.SUPPORT
    assert client.schema is not None
    assert "properties" in client.schema


def test_model_adapter_rejects_invalid_output() -> None:
    client = FakeModelClient(
        {
            "category": "invented-category",
            "priority": "normal",
            "confidence": 2,
            "route_reason": "Invalid output should never reach the workflow.",
            "risk_flags": [],
        }
    )
    with pytest.raises(ValidationError):
        ModelBackedClassifier(client).classify(request_for("Product fault"))


def test_provider_failure_is_converted_to_review_decision() -> None:
    invalid = ModelBackedClassifier(
        FakeModelClient(
            {
                "category": "invented-category",
                "priority": "normal",
                "confidence": 2,
                "route_reason": "Invalid output should never reach the workflow.",
                "risk_flags": [],
            }
        )
    )
    result = ReviewOnClassifierError(invalid).classify(request_for("Product fault"))
    assert result.confidence == 0
    assert result.priority is Priority.HIGH
    assert result.risk_flags == ["classifier_failure"]
