from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_path: Path
    demo_tenant: str = "northstar-field-services"
    review_threshold: float = 0.78

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_path=Path(
                os.getenv("WORKFLOW_DB_PATH", "./workflow-console.db")
            ).resolve()
        )
