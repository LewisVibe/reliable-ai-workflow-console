from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from workflow_console.api import create_app
from workflow_console.integrations import ActionResult, IntegrationError


def intake_payload(external_id: str = "api-message-1") -> dict[str, object]:
    return {
        "tenant_id": "api-tenant",
        "source": "email",
        "external_id": external_id,
        "subject": "Please reschedule my appointment",
        "body": "Can the technician attend on Friday afternoon?",
        "customer_email": "customer@example.com",
        "received_at": datetime.now(UTC).isoformat(),
    }


def test_health_reports_safe_demo_mode(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["external_actions"] is False
    assert response.json()["action_provider"] == "dry_run"


def test_security_headers_are_applied(client: TestClient) -> None:
    response = client.get("/")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_root_serves_dashboard(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "RelayOps" in response.text


def test_intake_creates_and_fetches_item(client: TestClient) -> None:
    payload = intake_payload()
    payload["metadata"] = {"form_id": "lead-42"}
    created = client.post("/api/intake", json=payload)
    assert created.status_code == 201
    payload = created.json()
    assert payload["created"] is True
    item_id = payload["item"]["id"]

    fetched = client.get(f"/api/items/{item_id}")
    assert fetched.status_code == 200
    assert fetched.json()["external_id"] == "api-message-1"
    assert fetched.json()["metadata"] == {"form_id": "lead-42"}


def test_intake_replay_returns_existing_item(client: TestClient) -> None:
    first = client.post("/api/intake", json=intake_payload()).json()
    second = client.post("/api/intake", json=intake_payload()).json()
    assert first["item"]["id"] == second["item"]["id"]
    assert second["created"] is False


def test_invalid_intake_is_rejected(client: TestClient) -> None:
    payload = intake_payload()
    payload["received_at"] = "2026-07-24T10:00:00"
    response = client.post("/api/intake", json=payload)
    assert response.status_code == 422


def test_dashboard_summarises_tenant(client: TestClient) -> None:
    client.post("/api/intake", json=intake_payload())
    response = client.get("/api/dashboard", params={"tenant_id": "api-tenant"})
    assert response.status_code == 200
    assert response.json()["metrics"]["total_items"] == 1


def test_approve_item(client: TestClient) -> None:
    item = client.post("/api/intake", json=intake_payload()).json()["item"]
    response = client.post(
        f"/api/items/{item['id']}/approve",
        json={"actor": "api-reviewer", "expected_version": 1, "note": "Looks good"},
    )
    assert response.status_code == 200
    assert response.json()["item"]["status"] == "completed"
    assert response.json()["receipt"]["action_kind"] == "draft_reply_approved"
    assert response.json()["receipt"]["external_ref"].startswith("dry-run://crm/")


def test_reject_item(client: TestClient) -> None:
    item = client.post("/api/intake", json=intake_payload()).json()["item"]
    response = client.post(
        f"/api/items/{item['id']}/reject",
        json={"actor": "api-reviewer", "expected_version": 1},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"


def test_stale_action_returns_conflict(client: TestClient) -> None:
    item = client.post("/api/intake", json=intake_payload()).json()["item"]
    response = client.post(
        f"/api/items/{item['id']}/approve",
        json={"actor": "api-reviewer", "expected_version": 9},
    )
    assert response.status_code == 409


def test_missing_item_returns_not_found(client: TestClient) -> None:
    assert client.get("/api/items/missing").status_code == 404
    response = client.post(
        "/api/items/missing/approve",
        json={"actor": "api-reviewer", "expected_version": 1},
    )
    assert response.status_code == 404


def test_demo_injection_creates_sample(client: TestClient) -> None:
    response = client.post("/api/demo/intake")
    assert response.status_code == 201
    assert response.json()["item"]["category"] == "scheduling"


def test_demo_reset_restores_seed_state(client: TestClient) -> None:
    response = client.post("/api/demo/reset")
    assert response.status_code == 200
    dashboard = client.get(
        "/api/dashboard", params={"tenant_id": "northstar-field-services"}
    ).json()
    assert dashboard["metrics"]["total_items"] == 6


class ApiRecoveringAdapter:
    name = "test"
    external_actions_enabled = True

    def __init__(self) -> None:
        self.calls = 0

    def execute(self, item, *, idempotency_key: str) -> ActionResult:
        del idempotency_key
        self.calls += 1
        if self.calls == 1:
            raise IntegrationError("temporary CRM outage")
        return ActionResult(external_ref=f"crm://deal/{item.id}")


def test_failed_action_can_be_retried_through_api(tmp_path: Path) -> None:
    adapter = ApiRecoveringAdapter()
    app = create_app(
        database_path=tmp_path / "retry.db",
        seed=False,
        action_adapter=adapter,
    )
    client = TestClient(app)
    item = client.post("/api/intake", json=intake_payload()).json()["item"]

    failed = client.post(
        f"/api/items/{item['id']}/approve",
        json={"actor": "api-reviewer", "expected_version": 1},
    ).json()
    assert failed["receipt"]["status"] == "failed"

    retried = client.post(
        f"/api/actions/{failed['receipt']['id']}/retry",
        json={"actor": "api-reviewer", "note": "CRM recovered"},
    )
    assert retried.status_code == 200
    assert retried.json()["receipt"]["status"] == "completed"
