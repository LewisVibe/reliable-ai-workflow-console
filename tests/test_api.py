from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient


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
    assert response.json()["external_actions"] == "disabled"


def test_root_serves_dashboard(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "RelayOps" in response.text


def test_intake_creates_and_fetches_item(client: TestClient) -> None:
    created = client.post("/api/intake", json=intake_payload())
    assert created.status_code == 201
    payload = created.json()
    assert payload["created"] is True
    item_id = payload["item"]["id"]

    fetched = client.get(f"/api/items/{item_id}")
    assert fetched.status_code == 200
    assert fetched.json()["external_id"] == "api-message-1"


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
