from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime
from urllib.error import URLError

import pytest

from workflow_console.classifier import ModelBackedClassifier, RuleClassifier
from workflow_console.config import Settings
from workflow_console.integrations import (
    IntegrationError,
    SignedWebhookActionAdapter,
    SignedWebhookJsonModelClient,
)
from workflow_console.models import (
    Category,
    IntakeRequest,
    ItemStatus,
    Priority,
    Source,
    WorkItem,
)
from workflow_console.wiring import build_action_adapter, build_classifier

TEST_SIGNING_KEY = secrets.token_hex(32)


class FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def work_item() -> WorkItem:
    now = datetime.now(UTC)
    return WorkItem(
        id="wi_test",
        tenant_id="test-tenant",
        source=Source.WEB_FORM,
        external_id="lead-42",
        idempotency_key="item-key",
        subject="New style consultation",
        body="I would like help planning a premium living-room redesign.",
        customer_email="customer@example.com",
        metadata={"campaign": "style-quiz"},
        category=Category.OTHER,
        priority=Priority.NORMAL,
        confidence=0.88,
        route_reason="Qualified consultation request.",
        risk_flags=[],
        status=ItemStatus.ACTION_PENDING,
        draft_reply="Thanks for completing the style quiz.",
        version=2,
        created_at=now,
        updated_at=now,
    )


def test_signed_action_webhook_sends_contract_and_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse({"external_ref": "pipedrive://deal/42"})

    monkeypatch.setattr("workflow_console.integrations.urlopen", fake_urlopen)
    adapter = SignedWebhookActionAdapter(
        url="https://automation.example.com/relayops",
        secret=TEST_SIGNING_KEY,
    )
    result = adapter.execute(work_item(), idempotency_key="approval-key")

    request = captured["request"]
    payload = json.loads(request.data)
    assert result.external_ref == "pipedrive://deal/42"
    assert request.headers["Idempotency-key"] == "approval-key"
    assert request.headers["X-relayops-signature"].startswith("sha256=")
    assert payload["event"] == "draft.approved"
    assert payload["work_item"]["metadata"]["campaign"] == "style-quiz"
    assert captured["timeout"] == 8.0


def test_signed_webhook_rejects_insecure_remote_url() -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        SignedWebhookActionAdapter(
            url="http://automation.example.com/relayops",
            secret=TEST_SIGNING_KEY,
        )


def test_signed_webhook_reports_network_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(*args, **kwargs):
        raise URLError("offline")

    monkeypatch.setattr("workflow_console.integrations.urlopen", unavailable)
    adapter = SignedWebhookActionAdapter(
        url="https://automation.example.com/relayops",
        secret=TEST_SIGNING_KEY,
    )
    with pytest.raises(IntegrationError, match="could not be reached"):
        adapter.execute(work_item(), idempotency_key="approval-key")


def test_model_webhook_returns_validated_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_urlopen(request, timeout):
        del request, timeout
        return FakeResponse(
            {
                "result": {
                    "category": "support",
                    "priority": "normal",
                    "confidence": 0.91,
                    "route_reason": "Customer reports a product problem.",
                    "risk_flags": [],
                }
            }
        )

    monkeypatch.setattr("workflow_console.integrations.urlopen", fake_urlopen)
    classifier = ModelBackedClassifier(
        SignedWebhookJsonModelClient(
            url="https://automation.example.com/classify",
            secret=TEST_SIGNING_KEY,
        )
    )
    request = IntakeRequest(
        tenant_id="test-tenant",
        source=Source.EMAIL,
        external_id="mail-42",
        subject="Controller error",
        body="The controller is not working after installation.",
        customer_email="customer@example.com",
        received_at=datetime.now(UTC),
    )
    assert classifier.classify(request).category is Category.SUPPORT


def test_wiring_keeps_safe_defaults(tmp_path) -> None:
    settings = Settings(database_path=tmp_path / "test.db")
    assert isinstance(build_classifier(settings), RuleClassifier)
    assert build_action_adapter(settings).external_actions_enabled is False


def test_wiring_fails_loudly_when_webhook_configuration_is_incomplete(
    tmp_path,
) -> None:
    settings = Settings(
        database_path=tmp_path / "test.db",
        classifier_provider="signed_webhook",
    )
    with pytest.raises(ValueError, match="requires"):
        build_classifier(settings)
