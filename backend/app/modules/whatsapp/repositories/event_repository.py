"""
Durable inbound WhatsApp webhook event repository.
Handles idempotent ingestion (keyed by inbound wamid), lease-based claiming
for recovery workers, and PII-minimizing payload retention cleanup.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, List, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class WhatsAppEventRepository:
    """Manages durable lifecycle of whatsapp_webhook_events."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def ingest_event(
        self,
        message_id: str,
        phone_number: str,
        raw_payload: Dict[str, Any],
        lease_seconds: int = 60,
        commit: bool = False,
    ) -> bool:
        """
        Durably persist an incoming webhook message as RECEIVED.
        Returns True if newly inserted, False if duplicate wamid already exists.
        """
        now = datetime.now(timezone.utc)
        stmt = text(
            """
            INSERT INTO whatsapp_webhook_events (
                message_id, phone_number, raw_payload, status, locked_until, created_at, updated_at
            )
            VALUES (
                :msg_id, :phone, CAST(:payload AS JSONB), 'RECEIVED', :locked_until, :now, :now
            )
            ON CONFLICT (message_id) DO NOTHING
            RETURNING message_id
            """
        )
        row = self._db.execute(
            stmt,
            {
                "msg_id": message_id,
                "phone": phone_number,
                "payload": json.dumps(raw_payload),
                "locked_until": now,  # Immediately claimable by processor
                "now": now,
            },
        ).fetchone()
        if commit:
            self._db.commit()
        return row is not None

    def claim_pending_events(
        self,
        limit: int = 20,
        lease_seconds: int = 60,
        message_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Atomically claim pending or expired-lease events for processing using SKIP LOCKED.
        When message_id is provided, filters to that exact event inside the candidates CTE.
        """
        normalized_msg_id: Optional[str] = None
        if message_id is not None:
            normalized_msg_id = message_id.strip()
            if not normalized_msg_id:
                raise ValueError("message_id must not be blank.")

        now = datetime.now(timezone.utc)
        new_lease = now + timedelta(seconds=lease_seconds)
        msg_filter = "AND message_id = :msg_id\n" if normalized_msg_id is not None else ""
        stmt = text(
            f"""
            WITH candidates AS (
                SELECT message_id
                FROM whatsapp_webhook_events
                WHERE status IN (
                    'RECEIVED',
                    'FAILED_PRE_DISPATCH',
                    'QUOTA_RESERVED',
                    'PROCESSING_OUTBOUND'
                )
                  AND locked_until <= :now
                  {msg_filter}
                ORDER BY created_at ASC
                LIMIT :limit
                FOR UPDATE SKIP LOCKED
            )
            UPDATE whatsapp_webhook_events e
            SET locked_until = :new_lease,
                updated_at = :now
            FROM candidates c
            WHERE e.message_id = c.message_id
            RETURNING e.message_id, e.phone_number, e.raw_payload, e.status, e.created_at
            """
        )
        params: Dict[str, Any] = {"now": now, "new_lease": new_lease, "limit": limit}
        if normalized_msg_id is not None:
            params["msg_id"] = normalized_msg_id

        rows = self._db.execute(stmt, params).fetchall()
        self._db.commit()
        return [dict(r._mapping) for r in rows]

    def mark_status(
        self,
        message_id: str,
        status: str,
        last_error: Optional[str] = None,
        redact_payload: bool = False,
        commit: bool = True,
    ) -> None:
        """Update event status and optionally redact raw_payload for PII minimization."""
        now = datetime.now(timezone.utc)
        if redact_payload:
            stmt = text(
                """
                UPDATE whatsapp_webhook_events
                SET status = :status,
                    last_error = COALESCE(:err, last_error),
                    raw_payload = '{}'::jsonb,
                    updated_at = :now
                WHERE message_id = :msg_id
                """
            )
        else:
            stmt = text(
                """
                UPDATE whatsapp_webhook_events
                SET status = :status,
                    last_error = COALESCE(:err, last_error),
                    updated_at = :now
                WHERE message_id = :msg_id
                """
            )
        self._db.execute(stmt, {"msg_id": message_id, "status": status, "err": last_error, "now": now})
        if commit:
            self._db.commit()

    def record_processing_exception(self, message_id: str, error_detail: str) -> Optional[str]:
        """
        Atomically record a processing exception based on the CURRENT persisted DB status:
          - RECEIVED / FAILED_PRE_DISPATCH -> FAILED_PRE_DISPATCH (retryable)
          - QUOTA_RESERVED / PROCESSING_OUTBOUND -> status preserved (outbound-only recovery)
        Appends error_detail without overwriting existing diagnostics.
        Returns the resulting persisted status, or None if not updated.
        """
        now = datetime.now(timezone.utc)
        stmt = text(
            """
            UPDATE whatsapp_webhook_events
            SET status = CASE
                    WHEN status IN ('RECEIVED', 'FAILED_PRE_DISPATCH') THEN 'FAILED_PRE_DISPATCH'
                    ELSE status
                END,
                last_error = CASE
                    WHEN :err IS NULL OR :err = '' THEN last_error
                    WHEN last_error IS NULL OR last_error = '' THEN :err
                    ELSE last_error || ' | ' || :err
                END,
                updated_at = :now
            WHERE message_id = :msg_id
              AND status IN ('RECEIVED', 'FAILED_PRE_DISPATCH', 'QUOTA_RESERVED', 'PROCESSING_OUTBOUND')
            RETURNING status
            """
        )
        row = self._db.execute(stmt, {"msg_id": message_id, "err": error_detail, "now": now}).fetchone()
        self._db.commit()
        return row._mapping["status"] if row else None

    def cleanup_expired_events(self, retention_days: int = 7, failed_retention_days: int = 30) -> int:
        """Delete old completed/dropped events and expired failed/ambiguous events."""
        now = datetime.now(timezone.utc)
        completed_cutoff = now - timedelta(days=retention_days)
        failed_cutoff = now - timedelta(days=failed_retention_days)

        stmt = text(
            """
            DELETE FROM whatsapp_webhook_events
            WHERE (
                status IN ('COMPLETED', 'DROPPED_QUOTA', 'DROPPED_WINDOW', 'DROPPED_COOLDOWN', 'DROPPED_DAILY_LIMIT')
                AND created_at < :completed_cutoff
            )
            OR (
                status IN ('FAILED_PRE_DISPATCH', 'AMBIGUOUS_PARTIAL')
                AND created_at < :failed_cutoff
            )
            """
        )
        result = self._db.execute(
            stmt,
            {"completed_cutoff": completed_cutoff, "failed_cutoff": failed_cutoff},
        )
        self._db.commit()
        return result.rowcount or 0
