from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .engine import WorkflowEngine
from .models import ActorActionRequest, IntakeRequest, Source

DEMO_TENANT = "northstar-field-services"


def _request(
    *,
    external_id: str,
    source: Source,
    subject: str,
    body: str,
    customer_email: str | None,
    minutes_ago: int,
) -> IntakeRequest:
    return IntakeRequest(
        tenant_id=DEMO_TENANT,
        source=source,
        external_id=external_id,
        subject=subject,
        body=body,
        customer_email=customer_email,
        received_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )


def demo_requests() -> list[IntakeRequest]:
    return [
        _request(
            external_id="gmail-84201",
            source=Source.EMAIL,
            subject="Urgent: possible gas leak after today's visit",
            body=(
                "There is a strong smell of gas near the boiler. "
                "Please treat this as a safety issue and call immediately."
            ),
            customer_email="sarah.jones@example.com",
            minutes_ago=7,
        ),
        _request(
            external_id="form-1844",
            source=Source.WEB_FORM,
            subject="Charged twice for the same call-out",
            body="The payment appears twice. Please arrange a refund and confirm by email.",
            customer_email="alex.green@example.com",
            minutes_ago=18,
        ),
        _request(
            external_id="gmail-84197",
            source=Source.EMAIL,
            subject="Move Thursday appointment",
            body="Can I reschedule my appointment from Thursday morning to Friday afternoon?",
            customer_email="morgan.lee@example.com",
            minutes_ago=34,
        ),
        _request(
            external_id="webhook-901",
            source=Source.WEBHOOK,
            subject="Heating controller not working",
            body=(
                "The new controller shows an error and the heating will not start. "
                "Please help."
            ),
            customer_email="jamie.taylor@example.com",
            minutes_ago=48,
        ),
        _request(
            external_id="crm-5582",
            source=Source.CRM,
            subject="Call customer back",
            body="Customer left a short phone note asking for someone to call back.",
            customer_email=None,
            minutes_ago=63,
        ),
        _request(
            external_id="gmail-84170",
            source=Source.EMAIL,
            subject="Cancel maintenance plan",
            body="Please cancel the annual maintenance plan at the end of the current term.",
            customer_email="casey.wilson@example.com",
            minutes_ago=91,
        ),
    ]


def seed_demo(engine: WorkflowEngine) -> None:
    requests = demo_requests()
    items = [engine.ingest(request)[0] for request in requests]

    # Replaying an inbound event demonstrates the idempotency boundary.
    engine.ingest(requests[2])

    ready_item = next(item for item in items if item.status.value == "ready")
    engine.approve(
        ready_item.id,
        ActorActionRequest(
            actor="ops.lead@northstar.example",
            expected_version=ready_item.version,
            note="Customer details checked; draft approved in demo mode.",
        ),
    )

    engine.store.record_source_failure(
        DEMO_TENANT,
        "calendar-api",
        "Upstream request timed out; retry scheduled with backoff.",
    )
