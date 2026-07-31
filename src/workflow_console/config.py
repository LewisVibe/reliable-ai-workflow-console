from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path
    demo_tenant: str = "northstar-field-services"
    review_threshold: float = 0.78
    n8n_intake_token: str | None = None
    classifier_provider: str = "rules"
    classifier_webhook_url: str | None = None
    classifier_webhook_secret: str | None = None
    action_provider: str = "dry_run"
    action_webhook_url: str | None = None
    action_webhook_secret: str | None = None
    outbound_timeout_seconds: float = 8.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_path=Path(
                os.getenv("WORKFLOW_DB_PATH", "./workflow-console.db")
            ).resolve(),
            review_threshold=float(os.getenv("WORKFLOW_REVIEW_THRESHOLD", "0.78")),
            n8n_intake_token=os.getenv("RELAYOPS_N8N_TOKEN"),
            classifier_provider=os.getenv("WORKFLOW_CLASSIFIER_PROVIDER", "rules"),
            classifier_webhook_url=os.getenv("WORKFLOW_CLASSIFIER_WEBHOOK_URL"),
            classifier_webhook_secret=os.getenv("WORKFLOW_CLASSIFIER_WEBHOOK_SECRET"),
            action_provider=os.getenv("WORKFLOW_ACTION_PROVIDER", "dry_run"),
            action_webhook_url=os.getenv("WORKFLOW_ACTION_WEBHOOK_URL"),
            action_webhook_secret=os.getenv("WORKFLOW_ACTION_WEBHOOK_SECRET"),
            outbound_timeout_seconds=float(
                os.getenv("WORKFLOW_OUTBOUND_TIMEOUT_SECONDS", "8")
            ),
        )
