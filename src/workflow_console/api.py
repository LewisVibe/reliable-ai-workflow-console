from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.requests import Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .classifier import StructuredClassifier
from .config import Settings
from .engine import WorkflowEngine
from .integrations import ActionAdapter
from .models import (
    ActorActionRequest,
    DashboardSnapshot,
    IntakeRequest,
    RetryActionRequest,
    Source,
    WorkItem,
)
from .seed import DEMO_TENANT, seed_demo
from .store import InvalidTransition, ItemNotFound, SQLiteStore, VersionConflict
from .wiring import build_action_adapter, build_classifier


def create_app(
    *,
    database_path: str | Path | None = None,
    seed: bool = True,
    classifier: StructuredClassifier | None = None,
    action_adapter: ActionAdapter | None = None,
) -> FastAPI:
    settings = Settings.from_env()
    store = SQLiteStore(database_path or settings.database_path)
    selected_classifier = classifier or build_classifier(settings)
    selected_action_adapter = action_adapter or build_action_adapter(settings)
    engine = WorkflowEngine(
        store,
        classifier=selected_classifier,
        action_adapter=selected_action_adapter,
        review_threshold=settings.review_threshold,
    )

    if seed and not store.list_items(DEMO_TENANT):
        seed_demo(engine)

    app = FastAPI(
        title="Reliable AI Workflow Console",
        version="0.2.0",
        description=(
            "Reference implementation for structured intake, review gates, "
            "idempotent actions, and operational auditability."
        ),
    )
    app.state.engine = engine

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "base-uri 'none'; "
            "frame-ancestors 'none'; "
            "form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/health")
    def health() -> dict[str, str | bool]:
        return {
            "status": "ok",
            "mode": "demo",
            "classifier": settings.classifier_provider,
            "action_provider": selected_action_adapter.name,
            "external_actions": selected_action_adapter.external_actions_enabled,
        }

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

    @app.post("/api/actions/{receipt_id}/retry")
    def retry(receipt_id: str, action: RetryActionRequest) -> dict[str, object]:
        try:
            item, receipt = engine.retry(receipt_id, action)
            return {"item": item, "receipt": receipt}
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="Action receipt not found") from exc
        except InvalidTransition as exc:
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
