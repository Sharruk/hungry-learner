"""
Outbound WhatsApp message & delivery-status repository.
Tracks every outbound message independently (WARNING, PDF_DOCUMENT, INTERACTIVE_MENU, TEXT)
and reconciles Meta statuses[] webhooks safely against out-of-order and early arrivals.
"""

from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, List, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Forward progression ranks for non-failure states only.
_FORWARD_RANK: Dict[str, int] = {
    "PENDING": 0,
    "DISPATCH_STARTED": 0,
    "META_ACCEPTED": 1,
    "DELIVERED": 2,
    "READ": 3,
}

_META_TO_INTERNAL_STATUS: Dict[str, str] = {
    "sent": "META_ACCEPTED",
    "delivered": "DELIVERED",
    "read": "READ",
    "failed": "FAILED_DELIVERY",
}


def resolve_next_dispatch_status(current_status: str, meta_status: str) -> str:
    """
    Compute the next dispatch_status with strict contradiction protection:
      - Normal forward progression: META_ACCEPTED -> DELIVERED -> READ.
      - FAILED_DELIVERY can only transition from PENDING / DISPATCH_STARTED / META_ACCEPTED.
      - FAILED_DELIVERY never overwrites DELIVERED or READ.
      - Delayed 'sent' never overwrites FAILED_DELIVERY.
      - Contradictory 'delivered'/'read' after FAILED_DELIVERY preserves FAILED_DELIVERY
        and logs a warning for observability.
    """
    candidate = _META_TO_INTERNAL_STATUS.get((meta_status or "").lower())
    if not candidate or candidate == current_status:
        return current_status

    if current_status in ("FAILED_REJECTED", "AMBIGUOUS"):
        logger.warning(
            "Ignoring Meta status '%s' (%s) for terminal outbound state '%s'.",
            meta_status,
            candidate,
            current_status,
        )
        return current_status

    if current_status == "FAILED_DELIVERY":
        if candidate in ("DELIVERED", "READ"):
            logger.warning(
                "Contradictory Meta status '%s' received after FAILED_DELIVERY; preserving FAILED_DELIVERY.",
                meta_status,
            )
        return "FAILED_DELIVERY"

    if candidate == "FAILED_DELIVERY":
        if current_status in ("DELIVERED", "READ"):
            logger.warning(
                "Contradictory Meta status 'failed' received after '%s'; preserving '%s'.",
                current_status,
                current_status,
            )
            return current_status
        return "FAILED_DELIVERY"

    current_rank = _FORWARD_RANK.get(current_status, 0)
    candidate_rank = _FORWARD_RANK.get(candidate, 0)
    if candidate_rank > current_rank:
        return candidate
    return current_status


class WhatsAppOutboundRepository:
    """Manages whatsapp_outbound_messages and whatsapp_unmatched_statuses."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_messages_for_inbound(self, inbound_message_id: str) -> List[Dict[str, Any]]:
        """Fetch all outbound message rows for an inbound webhook event ordered by sequence."""
        stmt = text(
            """
            SELECT id, inbound_message_id, phone_number, message_kind, sequence_order,
                   payload, dispatch_status, outbound_wamid, api_response, error_detail
            FROM whatsapp_outbound_messages
            WHERE inbound_message_id = :inbound_id
            ORDER BY sequence_order ASC
            """
        )
        rows = self._db.execute(stmt, {"inbound_id": inbound_message_id}).fetchall()
        return [dict(r._mapping) for r in rows]

    def mark_dispatch_started(self, outbound_id: int) -> bool:
        """
        Atomically transition a PENDING outbound message to DISPATCH_STARTED.
        Returns True if claimed, False if already started/completed/ambiguous.
        """
        now = datetime.now(timezone.utc)
        stmt = text(
            """
            UPDATE whatsapp_outbound_messages
            SET dispatch_status = 'DISPATCH_STARTED',
                updated_at = :now
            WHERE id = :id AND dispatch_status = 'PENDING'
            RETURNING id
            """
        )
        row = self._db.execute(stmt, {"id": outbound_id, "now": now}).fetchone()
        self._db.commit()
        return row is not None

    def mark_meta_accepted_and_reconcile(
        self,
        outbound_id: int,
        outbound_wamid: str,
        api_response: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Mark outbound message as META_ACCEPTED with outbound_wamid, then immediately
        reconcile any early delivery-status webhooks staged in whatsapp_unmatched_statuses
        inside the same transaction. Returns final dispatch_status.
        """
        now = datetime.now(timezone.utc)
        final_status = "META_ACCEPTED"
        final_error: Optional[str] = None

        # Check for any unmatched status webhooks that arrived before this commit
        unmatched_stmt = text(
            """
            SELECT id, meta_status, error_detail
            FROM whatsapp_unmatched_statuses
            WHERE outbound_wamid = :wamid AND reconciled = FALSE
            ORDER BY id ASC
            FOR UPDATE
            """
        )
        unmatched_rows = self._db.execute(unmatched_stmt, {"wamid": outbound_wamid}).fetchall()
        for row in unmatched_rows:
            data = row._mapping
            final_status = resolve_next_dispatch_status(final_status, data["meta_status"])
            if data["error_detail"]:
                final_error = data["error_detail"]

        update_stmt = text(
            """
            UPDATE whatsapp_outbound_messages
            SET dispatch_status = :status,
                outbound_wamid = :wamid,
                api_response = CAST(:resp AS JSONB),
                error_detail = COALESCE(:err, error_detail),
                updated_at = :now
            WHERE id = :id
            """
        )
        self._db.execute(
            update_stmt,
            {
                "id": outbound_id,
                "status": final_status,
                "wamid": outbound_wamid,
                "resp": json.dumps(api_response or {}),
                "err": final_error,
                "now": now,
            },
        )

        if unmatched_rows:
            reconcile_stmt = text(
                """
                UPDATE whatsapp_unmatched_statuses
                SET reconciled = TRUE
                WHERE outbound_wamid = :wamid AND reconciled = FALSE
                """
            )
            self._db.execute(reconcile_stmt, {"wamid": outbound_wamid})

        self._db.commit()
        return final_status

    def mark_failed_rejected(
        self,
        outbound_id: int,
        api_response: Optional[Dict[str, Any]],
        error_detail: str,
    ) -> None:
        """Record synchronous Meta 4xx/5xx API rejection (no auto-retry)."""
        now = datetime.now(timezone.utc)
        stmt = text(
            """
            UPDATE whatsapp_outbound_messages
            SET dispatch_status = 'FAILED_REJECTED',
                api_response = CAST(:resp AS JSONB),
                error_detail = :err,
                updated_at = :now
            WHERE id = :id
            """
        )
        self._db.execute(
            stmt,
            {
                "id": outbound_id,
                "resp": json.dumps(api_response or {}),
                "err": error_detail,
                "now": now,
            },
        )
        self._db.commit()

    def mark_ambiguous(self, outbound_id: int, error_detail: str) -> None:
        """Record ambiguous HTTP timeout or crash during DISPATCH_STARTED (never auto-retried)."""
        now = datetime.now(timezone.utc)
        stmt = text(
            """
            UPDATE whatsapp_outbound_messages
            SET dispatch_status = 'AMBIGUOUS',
                error_detail = :err,
                updated_at = :now
            WHERE id = :id
            """
        )
        self._db.execute(stmt, {"id": outbound_id, "err": error_detail, "now": now})
        self._db.commit()

    def record_status_webhook(
        self,
        outbound_wamid: str,
        meta_status: str,
        raw_status: Dict[str, Any],
        status_timestamp: Optional[datetime] = None,
        error_detail: Optional[str] = None,
        commit: bool = False,
    ) -> str:
        """
        Apply a Meta statuses[] update to whatsapp_outbound_messages if found
        (enforcing status precedence), or stage idempotently in whatsapp_unmatched_statuses
        if outbound_wamid is not yet persisted.
        Returns 'UPDATED', 'STAGED', or 'DUPLICATE_IGNORED'.
        """
        now = datetime.now(timezone.utc)
        select_stmt = text(
            """
            SELECT id, dispatch_status, error_detail
            FROM whatsapp_outbound_messages
            WHERE outbound_wamid = :wamid
            FOR UPDATE
            """
        )
        row = self._db.execute(select_stmt, {"wamid": outbound_wamid}).fetchone()

        if row:
            data = row._mapping
            current = data["dispatch_status"]
            existing_err = data.get("error_detail") or ""
            next_status = resolve_next_dispatch_status(current, meta_status)
            diag_err = error_detail
            norm_meta = (meta_status or "").lower()
            if (current == "FAILED_DELIVERY" and norm_meta in ("delivered", "read")) or (
                current in ("DELIVERED", "READ") and norm_meta == "failed"
            ):
                diag_note = f"[contradictory status '{norm_meta}' ignored while in '{current}']"
                diag_err = f"{diag_err} {diag_note}".strip() if diag_err else diag_note

            if diag_err and diag_err in existing_err:
                diag_err = None

            if next_status != current or diag_err:
                upd = text(
                    """
                    UPDATE whatsapp_outbound_messages
                    SET dispatch_status = :next_status,
                        error_detail = CASE
                            WHEN :err IS NULL OR :err = '' THEN error_detail
                            WHEN error_detail IS NULL OR error_detail = '' THEN :err
                            WHEN POSITION(:err IN error_detail) > 0 THEN error_detail
                            ELSE error_detail || ' | ' || :err
                        END,
                        updated_at = :now
                    WHERE id = :id
                    """
                )
                self._db.execute(
                    upd,
                    {
                        "id": data["id"],
                        "next_status": next_status,
                        "err": diag_err,
                        "now": now,
                    },
                )
            if commit:
                self._db.commit()
            return "UPDATED"

        # Race condition: status arrived before outbound_wamid was committed -> stage idempotently
        stage_stmt = text(
            """
            INSERT INTO whatsapp_unmatched_statuses (
                outbound_wamid, meta_status, status_timestamp, error_detail, raw_status, reconciled, created_at
            )
            VALUES (
                :wamid, :meta_status, :ts, :err, CAST(:raw AS JSONB), FALSE, :now
            )
            ON CONFLICT (outbound_wamid, meta_status) DO NOTHING
            RETURNING id
            """
        )
        inserted = self._db.execute(
            stage_stmt,
            {
                "wamid": outbound_wamid,
                "meta_status": (meta_status or "").lower(),
                "ts": status_timestamp,
                "err": error_detail,
                "raw": json.dumps(raw_status or {}),
                "now": now,
            },
        ).fetchone()
        if commit:
            self._db.commit()
        return "STAGED" if inserted is not None else "DUPLICATE_IGNORED"

    def cleanup_unmatched_statuses(self, retention_days: int = 7, failed_retention_days: int = 30) -> int:
        """
        Idempotently delete old whatsapp_unmatched_statuses rows:
          - Reconciled rows older than retention_days (7 days).
          - Unreconciled rows older than failed_retention_days (30 days),
            preserving recent unmatched statuses for late reconciliation.
        """
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        reconciled_cutoff = now - timedelta(days=retention_days)
        unreconciled_cutoff = now - timedelta(days=failed_retention_days)

        stmt = text(
            """
            DELETE FROM whatsapp_unmatched_statuses
            WHERE (reconciled = TRUE AND created_at < :reconciled_cutoff)
               OR (reconciled = FALSE AND created_at < :unreconciled_cutoff)
            """
        )
        result = self._db.execute(
            stmt,
            {"reconciled_cutoff": reconciled_cutoff, "unreconciled_cutoff": unreconciled_cutoff},
        )
        self._db.commit()
        return result.rowcount or 0
