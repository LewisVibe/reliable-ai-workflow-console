from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .engine import WorkflowEngine
from .models import ActorActionRequest, DashboardSnapshot, IntakeRequest, Source, WorkItem
from .seed import DEMO_TENANT, seed_demo
from .store import InvalidTransition, ItemNotFound, SQLiteStore, VersionConflict


def create_app(
    *,
    database_path: str | Path | None = None,
    seed: bool = True,
) -> FastAPI:
    settings = Settings.from_env()
    store = SQLiteStore(database_path or settings.database_path)
    engine = WorkflowEngine(store, review_threshold=settings.review_threshold)

    if seed and not store.list_items(DEMO_TENANT):
        seed_demo(engine)

    app = FastAPI(
        title="Reliable AI Workflow Console",
        version="0.1.0",
        description=(
            "Reference implementation for structured intake, review gates, "
            "idempotent actions, and operational auditability."
        ),
    )
    app.state.engine = engine

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": "demo", "external_actions": "disabled"}

    @app.get("/api/dashboard", response_model=DashboardSnapshot)
    def dashboard(
        tenant_id: str = Query(default=DEMO_TENANT, min_length=3)
    ) -> DashboardSnapshot:
        return engine.dashboard(tenant_id)

    @app.get("/api/items/{item_id}", response_model=WorkItem)
    def get_item(item_id: str) -> WorkItem:
        try:
            return store.get_item(item_id)
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="Work item not found") from exc

    @app.post("/api/intake", status_code=201)
    def intake(request: IntakeRequest) -> dict[str, object]:
        item, created = engine.ingest(request)
        return {"created": created, "item": item}

    @app.post("/api/items/{item_id}/approve")
    def approve(item_id: str, action: ActorActionRequest) -> dict[str, object]:
        try:
            item, receipt = engine.approve(item_id, action)
            return {"item": item, "receipt": receipt}
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="Work item not found") from exc
        except (VersionConflict, InvalidTransition) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/items/{item_id}/reject", response_model=WorkItem)
    def reject(item_id: str, action: ActorActionRequest) -> WorkItem:
        try:
            return engine.reject(item_id, action)
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="Work item not found") from exc
        except (VersionConflict, InvalidTransition) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/demo/intake", status_code=201)
    def inject_demo_request() -> dict[str, object]:
        suffix = uuid4().hex[:8]
        request = IntakeRequest(
            tenant_id=DEMO_TENANT,
            source=Source.WEB_FORM,
            external_id=f"demo-{suffix}",
            subject="New appointment request for next Tuesday",
            body=(
                "Could a technician visit next Tuesday afternoon? "
                "The customer is available after 1pm."
            ),
            customer_email=f"demo-{suffix}@example.com",
            received_at=datetime.now(UTC),
        )
        item, created = engine.ingest(request)
        return {"created": created, "item": item}

    @app.post("/api/demo/reset")
    def reset_demo() -> dict[str, str]:
        store.reset_tenant(DEMO_TENANT)
        seed_demo(engine)
        return {"status": "reset"}

    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    return app


app = create_app()
