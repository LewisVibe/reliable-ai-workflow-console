from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workflow_console.api import create_app
from workflow_console.engine import WorkflowEngine
from workflow_console.models import IntakeRequest, Source
from workflow_console.store import SQLiteStore


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "test.db")


@pytest.fixture
def engine(store: SQLiteStore) -> WorkflowEngine:
    return WorkflowEngine(store)


@pytest.fixture
def scheduling_request() -> IntakeRequest:
    return IntakeRequest(
        tenant_id="test-tenant",
        source=Source.EMAIL,
        external_id="message-100",
        subject="Please reschedule my appointment",
        body="Can the technician visit on Friday afternoon instead?",
        customer_email="customer@example.com",
        received_at=datetime.now(UTC),
    )


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(database_path=tmp_path / "api.db", seed=False)
    return TestClient(app)
