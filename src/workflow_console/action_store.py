from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from .errors import InvalidTransition, ItemNotFound
from .models import ActionReceipt, ActionStatus, ItemStatus, WorkItem


def utc_now() -> datetime:
    return datetime.now(UTC)


class SQLiteActionStoreMixin:
    """Transactional lifecycle for approvals, dispatch results, and retries."""

    def prepare_approval(
        self, item_id: str, *, expected_version: int, actor: str, note: str | None
    ) -> tuple[WorkItem, ActionReceipt, bool]:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                raise ItemNotFound(item_id)

            existing_receipt = connection.execute(
                "SELECT * FROM action_receipts WHERE idempotency_key = ?",
                (f"{item_id}:draft-approved",),
            ).fetchone()
            if existing_receipt:
                return (
                    self._item_from_row(row),
                    self._receipt_from_row(existing_receipt),
                    False,
                )

            self._validate_transition(
                row,
                expected_version=expected_version,
                allowed_statuses={ItemStatus.NEEDS_REVIEW, ItemStatus.READY},
            )
            now = utc_now()
            receipt = ActionReceipt(
                id=uuid4().hex,
                item_id=item_id,
                idempotency_key=f"{item_id}:draft-approved",
                action_kind="draft_reply_approved",
                status=ActionStatus.PENDING,
                attempt_count=0,
                external_ref=None,
                last_error=None,
                created_at=now,
                updated_at=now,
            )
            connection.execute(
                """
                INSERT INTO action_receipts (
                    id, item_id, idempotency_key, action_kind, status, attempt_count,
                    external_ref, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt.id,
                    receipt.item_id,
                    receipt.idempotency_key,
                    receipt.action_kind,
                    receipt.status.value,
                    receipt.attempt_count,
                    receipt.external_ref,
                    receipt.last_error,
                    receipt.created_at.isoformat(),
                    receipt.updated_at.isoformat(),
                ),
            )
            connection.execute(
                """
                UPDATE work_items
                SET status = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (ItemStatus.ACTION_PENDING.value, now.isoformat(), item_id),
            )
            self._insert_audit(
                connection,
                tenant_id=row["tenant_id"],
                item_id=item_id,
                event_type="action_queued",
                actor=actor,
                details={"receipt_id": receipt.id, "note": note},
                occurred_at=now,
            )
            updated = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (item_id,)
            ).fetchone()
            return self._item_from_row(updated), receipt, True

    def get_receipt(self, receipt_id: str) -> ActionReceipt:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM action_receipts WHERE id = ?", (receipt_id,)
            ).fetchone()
        if not row:
            raise ItemNotFound(receipt_id)
        return self._receipt_from_row(row)

    def complete_action(
        self, receipt_id: str, *, external_ref: str
    ) -> tuple[WorkItem, ActionReceipt]:
        with self.connection() as connection:
            receipt_row = connection.execute(
                "SELECT * FROM action_receipts WHERE id = ?", (receipt_id,)
            ).fetchone()
            if not receipt_row:
                raise ItemNotFound(receipt_id)
            if ActionStatus(receipt_row["status"]) is ActionStatus.COMPLETED:
                item_row = connection.execute(
                    "SELECT * FROM work_items WHERE id = ?", (receipt_row["item_id"],)
                ).fetchone()
                return self._item_from_row(item_row), self._receipt_from_row(receipt_row)

            item_row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (receipt_row["item_id"],)
            ).fetchone()
            now = utc_now()
            connection.execute(
                """
                UPDATE action_receipts
                SET status = ?, attempt_count = attempt_count + 1, external_ref = ?,
                    last_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    ActionStatus.COMPLETED.value,
                    external_ref,
                    now.isoformat(),
                    receipt_id,
                ),
            )
            connection.execute(
                """
                UPDATE work_items
                SET status = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    ItemStatus.COMPLETED.value,
                    now.isoformat(),
                    receipt_row["item_id"],
                ),
            )
            self._insert_audit(
                connection,
                tenant_id=item_row["tenant_id"],
                item_id=receipt_row["item_id"],
                event_type="action_completed",
                actor="action-dispatcher",
                details={"receipt_id": receipt_id, "external_ref": external_ref},
                occurred_at=now,
            )
            return self._action_result_rows(connection, receipt_row["item_id"], receipt_id)

    def fail_action(
        self, receipt_id: str, *, error: str
    ) -> tuple[WorkItem, ActionReceipt]:
        with self.connection() as connection:
            receipt_row = connection.execute(
                "SELECT * FROM action_receipts WHERE id = ?", (receipt_id,)
            ).fetchone()
            if not receipt_row:
                raise ItemNotFound(receipt_id)
            if ActionStatus(receipt_row["status"]) is ActionStatus.COMPLETED:
                item_row = connection.execute(
                    "SELECT * FROM work_items WHERE id = ?", (receipt_row["item_id"],)
                ).fetchone()
                return self._item_from_row(item_row), self._receipt_from_row(receipt_row)

            item_row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (receipt_row["item_id"],)
            ).fetchone()
            now = utc_now()
            safe_error = error[:500]
            connection.execute(
                """
                UPDATE action_receipts
                SET status = ?, attempt_count = attempt_count + 1, last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    ActionStatus.FAILED.value,
                    safe_error,
                    now.isoformat(),
                    receipt_id,
                ),
            )
            connection.execute(
                """
                UPDATE work_items
                SET status = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    ItemStatus.ACTION_FAILED.value,
                    now.isoformat(),
                    receipt_row["item_id"],
                ),
            )
            self._insert_audit(
                connection,
                tenant_id=item_row["tenant_id"],
                item_id=receipt_row["item_id"],
                event_type="action_failed",
                actor="action-dispatcher",
                details={"receipt_id": receipt_id, "error": safe_error},
                occurred_at=now,
            )
            return self._action_result_rows(connection, receipt_row["item_id"], receipt_id)

    def prepare_retry(
        self, receipt_id: str, *, actor: str, note: str | None
    ) -> tuple[WorkItem, ActionReceipt]:
        with self.connection() as connection:
            receipt_row = connection.execute(
                "SELECT * FROM action_receipts WHERE id = ?", (receipt_id,)
            ).fetchone()
            if not receipt_row:
                raise ItemNotFound(receipt_id)
            if ActionStatus(receipt_row["status"]) is not ActionStatus.FAILED:
                raise InvalidTransition(
                    f"cannot retry action from {receipt_row['status']}"
                )
            item_row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (receipt_row["item_id"],)
            ).fetchone()
            now = utc_now()
            connection.execute(
                """
                UPDATE action_receipts
                SET status = ?, last_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (ActionStatus.PENDING.value, now.isoformat(), receipt_id),
            )
            connection.execute(
                """
                UPDATE work_items
                SET status = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    ItemStatus.ACTION_PENDING.value,
                    now.isoformat(),
                    receipt_row["item_id"],
                ),
            )
            self._insert_audit(
                connection,
                tenant_id=item_row["tenant_id"],
                item_id=receipt_row["item_id"],
                event_type="action_retry_requested",
                actor=actor,
                details={"receipt_id": receipt_id, "note": note},
                occurred_at=now,
            )
            return self._action_result_rows(connection, receipt_row["item_id"], receipt_id)

    def reject(
        self, item_id: str, *, expected_version: int, actor: str, note: str | None
    ) -> WorkItem:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (item_id,)
            ).fetchone()
            if not row:
                raise ItemNotFound(item_id)
            self._validate_transition(
                row,
                expected_version=expected_version,
                allowed_statuses={ItemStatus.NEEDS_REVIEW, ItemStatus.READY},
            )
            now = utc_now()
            connection.execute(
                """
                UPDATE work_items
                SET status = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (ItemStatus.REJECTED.value, now.isoformat(), item_id),
            )
            self._insert_audit(
                connection,
                tenant_id=row["tenant_id"],
                item_id=item_id,
                event_type="draft_rejected",
                actor=actor,
                details={"note": note},
                occurred_at=now,
            )
            updated = connection.execute(
                "SELECT * FROM work_items WHERE id = ?", (item_id,)
            ).fetchone()
            return self._item_from_row(updated)

    def _action_result_rows(
        self, connection, item_id: str, receipt_id: str
    ) -> tuple[WorkItem, ActionReceipt]:
        updated_item = connection.execute(
            "SELECT * FROM work_items WHERE id = ?", (item_id,)
        ).fetchone()
        updated_receipt = connection.execute(
            "SELECT * FROM action_receipts WHERE id = ?", (receipt_id,)
        ).fetchone()
        return (
            self._item_from_row(updated_item),
            self._receipt_from_row(updated_receipt),
        )
