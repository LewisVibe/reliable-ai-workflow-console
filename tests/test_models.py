from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from workflow_console.models import IntakeRequest, Source


def valid_payload() -> dict[str, object]:
    return {
        "tenant_id": "valid-tenant",
        "source": Source.EMAIL,
        "external_id": "mail-1",
        "subject": "Customer request",
        "body": "A sufficiently detailed customer request.",
        "customer_email": "person@example.com",
        "received_at": "2026-07-24T10:30:00+01:00",
    }


def test_intake_requires_timezone() -> None:
    payload = valid_payload()
    payload["received_at"] = datetime(2026, 7, 24, 10, 30)
    with pytest.raises(ValidationError, match="timezone"):
        IntakeRequest.model_validate(payload)


def test_intake_rejects_unknown_fields() -> None:
    payload = valid_payload()
    payload["unexpected"] = True
    with pytest.raises(ValidationError, match="Extra inputs"):
        IntakeRequest.model_validate(payload)


def test_intake_rejects_invalid_tenant_slug() -> None:
    payload = valid_payload()
    payload["tenant_id"] = "Invalid Tenant"
    with pytest.raises(ValidationError):
        IntakeRequest.model_validate(payload)


def test_intake_accepts_optional_metadata() -> None:
    payload = valid_payload()
    payload["metadata"] = {"form_id": 42}
    request = IntakeRequest.model_validate(payload)
    assert request.metadata["form_id"] == 42
