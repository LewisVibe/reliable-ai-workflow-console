from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .action_store import SQLiteActionStoreMixin
from .errors import InvalidTransition, ItemNotFound, StoreError, VersionConflict
from .models import (
    ActionReceipt,
    ActionStatus,
    AuditEvent,
    DashboardMetrics,
    DashboardSnapshot,
    ItemStatus,
    Source,
    SourceHealth,
    WorkItem,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_items (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    customer_email TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    category TEXT NOT NULL,
    priority TEXT NOT NULL,
    confidence REAL NOT NULL,
    route_reason TEXT NOT NULL,
    risk_flags_json TEXT NOT NULL,
    status TEXT NOT NULL,
    draft_reply TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_items_tenant_updated
ON work_items(tenant_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    item_id TEXT,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    details_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_tenant_time
ON audit_events(tenant_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS action_receipts (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    action_kind TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL,
    external_ref TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(item_id) REFERENCES work_items(id)
);

CREATE TABLE IF NOT EXISTS source_health (
    tenant_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    status TEXT NOT NULL,
    item_count INTEGER NOT NULL,
    consecutive_failures INTEGER NOT NULL,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(tenant_id, source_id)
);
"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


class SQLiteStore(SQLiteActionStoreMixin):
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialise()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialise(self) -> None:
        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(work_items)").fetchall()
            }
            if "metadata_json" not in columns:
                connection.execute(
                    "ALTER TABLE work_items "
                    "ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'"
                )

    @staticmethod
    def _item_from_row(row: sqlite3.Row) -> WorkItem:
        return WorkItem(
            id=row["id"],
            tenant_id=row["tenant_id"],
            source=Source(row["source"]),
            external_id=row["external_id"],
            idempotency_key=row["idempotency_key"],
            subject=row["subject"],
            body=row["body"],
            customer_email=row["customer_email"],
            metadata=json.loads(row["metadata_json"]),
            category=row["category"],
            priority=row["priority"],
            confidence=row["confidence"],
            route_reason=row["route_reason"],
            risk_flags=json.loads(row["risk_flags_json"]),
            status=ItemStatus(row["status"]),
            draft_reply=row["draft_reply"],
            version=row["version"],
            created_at=_parse_datetime(row["created_at"]),
            updated_at=_parse_datetime(row["updated_at"]),
        )

    @staticmethod
    def _audit_from_row(row: sqlite3.Row) -> AuditEvent:
        return AuditEvent(
            id=row["id"],
            tenant_id=row["tenant_id"],
            item_id=row["item_id"],
            event_type=row["event_type"],
            actor=row["actor"],
            details=json.loads(row["details_json"]),
            occurred_at=_parse_datetime(row["occurred_at"]),
        )

    @staticmethod
    def _receipt_from_row(row: sqlite3.Row) -> ActionReceipt:
        return ActionReceipt(
            id=row["id"],
            item_id=row["item_id"],
            idempotency_key=row["idempotency_key"],
            action_kind=row["action_kind"],
            status=ActionStatus(row["status"]),
            attempt_count=row["attempt_count"],
            external_ref=row["external_ref"],
            last_error=row["last_error"],
            created_at=_parse_datetime(row["created_at"]),
            updated_at=_parse_datetime(row["updated_at"]),
        )

    @staticmethod
    def _health_from_row(row: sqlite3.Row) -> SourceHealth:
        return SourceHealth(
            tenant_id=row["tenant_id"],
            source_id=row["source_id"],
            status=row["status"],
            item_count=row["item_count"],
            consecutive_failures=row["consecutive_failures"],
            last_error=row["last_error"],
            updated_at=_parse_datetime(row["updated_at"]),
        )

    @staticmethod
    def _insert_audit(
        connection: sqlite3.Connection,
        *,
        tenant_id: str,
        item_id: str | None,
        event_type: str,
        actor: str,
        details: dict[str, Any],
        occurred_at: datetime | None = None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO audit_events
                (tenant_id, item_id, event_type, actor, details_json, occurred_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                tenant_id,
                item_id,
                event_type,
                actor,
                json.dumps(details, sort_keys=True),
                (occurred_at or utc_now()).isoformat(),
            ),
        )

    def create_item(self, item: WorkItem) -> tuple[WorkItem, bool]:
        with self.connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO work_items (
                    id, tenant_id, source, external_id, idempotency_key, subject, body,
                    customer_email, metadata_json, category, priority, confidence, route_reason,
                    risk_flags_json, status, draft_reply, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.id,
                    item.tenant_id,
                    item.source.value,
                    item.external_id,
                    item.idempotency_key,
                    item.subject,
                    item.body,
                    str(item.customer_email) if item.customer_email else None,
                    json.dumps(item.metadata, sort_keys=True),
                    item.category.value,
                    item.priority.value,
                    item.confidence,
                    item.route_reason,
                    json.dumps(item.risk_flags),
                    item.status.value,
                    item.draft_reply,
                    item.version,
                    item.created_at.isoformat(),
                    item.updated_at.isoformat(),
                ),
            )
            if cursor.rowcount == 0:
                existing = connection.execute(
                    "SELECT * FROM work_items WHERE idempotency_key = ?",
                    (item.idempotency_key,),
                ).fetchone()
                if not existing:
                    raise StoreError("duplicate item could not be reloaded")
                existing_item = self._item_from_row(existing)
                self._insert_audit(
                    connection,
                    tenant_id=existing_item.tenant_id,
                    item_id=existing_item.id,
                    event_type="duplicate_ignored",
                    actor="workflow-engine",
                    details={"source": item.source.value, "external_id": item.external_id},
                )
                return existing_item, False

            self._insert_audit(
                connection,
                tenant_id=item.tenant_id,
                item_id=item.id,
                event_type="item_classified",
                actor="workflow-engine",
                details={
                    "category": item.category.value,
                    "priority": item.priority.value,
                    "confidence": item.confidence,
                    "status": item.status.value,
                },
                occurred_at=item.created_at,
            )
            return item, True

    def get_item(self, item_id: str) -> WorkItem:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (item_id,)
            ).fetchone()
        if not row:
            raise ItemNotFound(item_id)
        return self._item_from_row(row)

    def get_item_by_idempotency_key(self, idempotency_key: str) -> WorkItem:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM work_items WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        if not row:
            raise ItemNotFound(idempotency_key)
        return self._item_from_row(row)

    def list_items(self, tenant_id: str, limit: int = 50) -> list[WorkItem]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM work_items
                WHERE tenant_id = ?
                ORDER BY
                    CASE priority
                        WHEN 'urgent' THEN 0
                        WHEN 'high' THEN 1
                        WHEN 'normal' THEN 2
                        ELSE 3
                    END,
                    updated_at DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
        return [self._item_from_row(row) for row in rows]

    def list_audit_events(self, tenant_id: str, limit: int = 30) -> list[AuditEvent]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM audit_events
                WHERE tenant_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
        return [self._audit_from_row(row) for row in rows]

    def list_action_receipts(
        self, tenant_id: str, limit: int = 50
    ) -> list[ActionReceipt]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT action_receipts.*
                FROM action_receipts
                JOIN work_items ON work_items.id = action_receipts.item_id
                WHERE work_items.tenant_id = ?
                ORDER BY action_receipts.updated_at DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
        return [self._receipt_from_row(row) for row in rows]

    def add_audit(
        self,
        *,
        tenant_id: str,
        item_id: str | None,
        event_type: str,
        actor: str,
        details: dict[str, Any],
    ) -> None:
        with self.connection() as connection:
            self._insert_audit(
                connection,
                tenant_id=tenant_id,
                item_id=item_id,
                event_type=event_type,
                actor=actor,
                details=details,
            )

    @staticmethod
    def _validate_transition(
        row: sqlite3.Row,
        *,
        expected_version: int,
        allowed_statuses: set[ItemStatus],
    ) -> None:
        if row["version"] != expected_version:
            raise VersionConflict(
                f"expected version {expected_version}, found {row['version']}"
            )
        if ItemStatus(row["status"]) not in allowed_statuses:
            raise InvalidTransition(f"cannot transition from {row['status']}")

    def record_source_success(
        self, tenant_id: str, source_id: str, item_count: int
    ) -> SourceHealth:
        now = utc_now()
        with self.connection() as connection:
            connection.execute(
                """
                INSERT INTO source_health (
                    tenant_id, source_id, status, item_count, consecutive_failures,
                    last_error, updated_at
                ) VALUES (?, ?, 'healthy', ?, 0, NULL, ?)
                ON CONFLICT(tenant_id, source_id) DO UPDATE SET
                    status = 'healthy',
                    item_count = excluded.item_count,
                    consecutive_failures = 0,
                    last_error = NULL,
                    updated_at = excluded.updated_at
                """,
                (tenant_id, source_id, item_count, now.isoformat()),
            )
            row = connection.execute(
                """
                SELECT * FROM source_health
                WHERE tenant_id = ? AND source_id = ?
                """,
                (tenant_id, source_id),
            ).fetchone()
        return self._health_from_row(row)

    def record_source_failure(
        self, tenant_id: str, source_id: str, error: str
    ) -> SourceHealth:
        now = utc_now()
        with self.connection() as connection:
            existing = connection.execute(
                """
                SELECT * FROM source_health
                WHERE tenant_id = ? AND source_id = ?
                """,
                (tenant_id, source_id),
            ).fetchone()
            failures = 1 if not existing else existing["consecutive_failures"] + 1
            connection.execute(
                """
                INSERT INTO source_health (
                    tenant_id, source_id, status, item_count, consecutive_failures,
                    last_error, updated_at
                ) VALUES (?, ?, 'degraded', 0, ?, ?, ?)
                ON CONFLICT(tenant_id, source_id) DO UPDATE SET
                    status = 'degraded',
                    consecutive_failures = excluded.consecutive_failures,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (tenant_id, source_id, failures, error, now.isoformat()),
            )
            self._insert_audit(
                connection,
                tenant_id=tenant_id,
                item_id=None,
                event_type="source_degraded",
                actor="source-monitor",
                details={"source_id": source_id, "error": error, "failures": failures},
                occurred_at=now,
            )
            row = connection.execute(
                """
                SELECT * FROM source_health
                WHERE tenant_id = ? AND source_id = ?
                """,
                (tenant_id, source_id),
            ).fetchone()
        return self._health_from_row(row)

    def list_source_health(self, tenant_id: str) -> list[SourceHealth]:
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM source_health
                WHERE tenant_id = ?
                ORDER BY status DESC, source_id
                """,
                (tenant_id,),
            ).fetchall()
        return [self._health_from_row(row) for row in rows]

    def dashboard(self, tenant_id: str) -> DashboardSnapshot:
        items = self.list_items(tenant_id)
        audit_events = self.list_audit_events(tenant_id)
        with self.connection() as connection:
            totals = connection.execute(
                """
                SELECT
                    COUNT(*) AS total_items,
                    SUM(CASE WHEN status IN ('needs_review', 'ready') THEN 1 ELSE 0 END)
                        AS needs_review,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                    SUM(CASE WHEN priority IN ('urgent', 'high') THEN 1 ELSE 0 END)
                        AS high_priority,
                    SUM(CASE WHEN status = 'action_failed' THEN 1 ELSE 0 END)
                        AS failed_actions
                FROM work_items
                WHERE tenant_id = ?
                """,
                (tenant_id,),
            ).fetchone()
            duplicates = connection.execute(
                """
                SELECT COUNT(*) AS duplicate_events
                FROM audit_events
                WHERE tenant_id = ? AND event_type = 'duplicate_ignored'
                """,
                (tenant_id,),
            ).fetchone()
        metrics = DashboardMetrics(
            total_items=totals["total_items"],
            needs_review=totals["needs_review"] or 0,
            completed=totals["completed"] or 0,
            high_priority=totals["high_priority"] or 0,
            duplicate_events=duplicates["duplicate_events"],
            failed_actions=totals["failed_actions"] or 0,
        )
        return DashboardSnapshot(
            tenant_id=tenant_id,
            generated_at=utc_now(),
            metrics=metrics,
            items=items,
            audit_events=audit_events,
            action_receipts=self.list_action_receipts(tenant_id),
            source_health=self.list_source_health(tenant_id),
        )

    def reset_tenant(self, tenant_id: str) -> None:
        with self.connection() as connection:
            item_rows = connection.execute(
                "SELECT id FROM work_items WHERE tenant_id = ?", (tenant_id,)
            ).fetchall()
            item_ids = [row["id"] for row in item_rows]
            if item_ids:
                placeholders = ",".join("?" for _ in item_ids)
                connection.execute(
                    f"DELETE FROM action_receipts WHERE item_id IN ({placeholders})",
                    item_ids,
                )
            connection.execute(
                "DELETE FROM audit_events WHERE tenant_id = ?", (tenant_id,)
            )
            connection.execute(
                "DELETE FROM work_items WHERE tenant_id = ?", (tenant_id,)
            )
            connection.execute(
                "DELETE FROM source_health WHERE tenant_id = ?", (tenant_id,)
            )
