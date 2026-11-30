"""
Atomic WhatsApp quota reservation repository.
Coordinates monthly quota, per-student daily limit, monthly warning tracking,
24-hour customer service window validation, event status transition, and
PENDING outbound message creation inside ONE PostgreSQL transaction.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, List, Literal, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

ReservationOutcome = Literal[
    "ALLOW_MENU",
    "ALLOW_PDF_ONLY",
    "ALLOW_WARNING_AND_PDF",
    "ALLOW_FINAL_WARNING_ONLY",
    "DROPPED_QUOTA",
    "DROPPED_WINDOW",
    "DROPPED_DAILY_LIMIT",
    "DROPPED_COOLDOWN",
    "ALREADY_RESERVED",
]


@dataclass
class PlannedOutboundMessage:
    message_kind: Literal["WARNING", "PDF_DOCUMENT", "INTERACTIVE_MENU", "TEXT"]
    payload: Dict[str, Any]


@dataclass
class QuotaReservationResult:
    outcome: ReservationOutcome
    slots_reserved: int = 0
    monthly_used_after: int = 0
    daily_used_after: int = 0


class WhatsAppQuotaRepository:
    """Executes single-transaction atomic quota & outbound message reservations."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def reserve_and_enqueue(
        self,
        *,
        inbound_message_id: str,
        phone_number: str,
        intent: Literal["MENU", "PDF_DELIVERY", "INVALID_INPUT"],
        year_month: str,
        today_date: date,
        hard_cap: int = 950,
        warning_threshold: int = 850,
        daily_limit: int = 20,
        invalid_cooldown_seconds: int = 10,
        service_window_minutes: int = 1435,
        primary_message: Optional[PlannedOutboundMessage] = None,
        primary_messages: Optional[List[PlannedOutboundMessage]] = None,
        warning_message: Optional[PlannedOutboundMessage] = None,
        now: Optional[datetime] = None,
    ) -> QuotaReservationResult:
        """
        Atomically check 24h window, daily limit, monthly ceiling (<= hard_cap),
        per-student warning status, reserve slots, and insert PENDING rows into
        whatsapp_outbound_messages in a single PostgreSQL transaction.
        """
        base_messages = (
            list(primary_messages)
            if primary_messages is not None
            else ([primary_message] if primary_message is not None else [])
        )
        if not base_messages:
            raise ValueError("At least one primary outbound message is required for quota reservation.")

        ref_now = now or datetime.now(timezone.utc)
        try:
            # 1. Lock inbound event row to prevent double-reservation across workers
            ev_stmt = text(
                """
                SELECT status
                FROM whatsapp_webhook_events
                WHERE message_id = :msg_id
                FOR UPDATE
                """
            )
            ev_row = self._db.execute(ev_stmt, {"msg_id": inbound_message_id}).fetchone()
            if not ev_row or ev_row._mapping["status"] not in ("RECEIVED", "FAILED_PRE_DISPATCH"):
                self._db.rollback()
                return QuotaReservationResult(outcome="ALREADY_RESERVED")

            # 2. Ensure monthly counter row exists and lock it
            init_month_stmt = text(
                """
                INSERT INTO whatsapp_monthly_usage (year_month, outbound_count, updated_at)
                VALUES (:ym, 0, :now)
                ON CONFLICT (year_month) DO NOTHING
                """
            )
            self._db.execute(init_month_stmt, {"ym": year_month, "now": ref_now})

            month_stmt = text(
                """
                SELECT outbound_count
                FROM whatsapp_monthly_usage
                WHERE year_month = :ym
                FOR UPDATE
                """
            )
            monthly_used = int(self._db.execute(month_stmt, {"ym": year_month}).scalar() or 0)

            # 3. Lock session row
            sess_stmt = text(
                """
                SELECT last_inbound_at, last_warned_month, daily_outbound_count,
                       daily_count_date, last_invalid_reply_at
                FROM whatsapp_sessions
                WHERE phone_number = :phone
                FOR UPDATE
                """
            )
            sess_row = self._db.execute(sess_stmt, {"phone": phone_number}).fetchone()
            if not sess_row:
                self._mark_dropped(inbound_message_id, "DROPPED_WINDOW", ref_now)
                return QuotaReservationResult(outcome="DROPPED_WINDOW", monthly_used_after=monthly_used)

            s_data = sess_row._mapping
            last_inbound = s_data["last_inbound_at"]
            if last_inbound is None:
                self._mark_dropped(inbound_message_id, "DROPPED_WINDOW", ref_now)
                return QuotaReservationResult(outcome="DROPPED_WINDOW", monthly_used_after=monthly_used)

            if last_inbound.tzinfo is None:
                last_inbound = last_inbound.replace(tzinfo=timezone.utc)

            if (ref_now - last_inbound) >= timedelta(minutes=service_window_minutes):
                self._mark_dropped(inbound_message_id, "DROPPED_WINDOW", ref_now)
                return QuotaReservationResult(outcome="DROPPED_WINDOW", monthly_used_after=monthly_used)

            # 3b. Invalid-input cooldown check (only applies to INVALID_INPUT, never normal MENU/PDF)
            if intent == "INVALID_INPUT":
                last_invalid = s_data.get("last_invalid_reply_at")
                if last_invalid is not None:
                    if last_invalid.tzinfo is None:
                        last_invalid = last_invalid.replace(tzinfo=timezone.utc)
                    if (ref_now - last_invalid) < timedelta(seconds=invalid_cooldown_seconds):
                        self._mark_dropped(inbound_message_id, "DROPPED_COOLDOWN", ref_now)
                        return QuotaReservationResult(outcome="DROPPED_COOLDOWN", monthly_used_after=monthly_used)

            # 4. Daily per-student limit calculation
            current_daily = int(s_data["daily_outbound_count"] or 0)
            if s_data["daily_count_date"] != today_date:
                current_daily = 0

            # 5. Evaluate monthly rules + intent
            already_warned = (s_data["last_warned_month"] == year_month)
            planned: List[PlannedOutboundMessage] = []
            outcome: ReservationOutcome
            mark_warned = False

            if monthly_used >= hard_cap:
                self._mark_dropped(inbound_message_id, "DROPPED_QUOTA", ref_now)
                return QuotaReservationResult(outcome="DROPPED_QUOTA", monthly_used_after=monthly_used)

            if intent in ("MENU", "INVALID_INPUT"):
                # At 949 (hard_cap - 1), reserve final slot only for final warning, not menus
                if monthly_used + len(base_messages) > hard_cap - 1:
                    self._mark_dropped(inbound_message_id, "DROPPED_QUOTA", ref_now)
                    return QuotaReservationResult(outcome="DROPPED_QUOTA", monthly_used_after=monthly_used)
                planned = list(base_messages)
                outcome = "ALLOW_MENU"
            else:
                # PDF_DELIVERY
                if monthly_used < warning_threshold:
                    planned = list(base_messages)
                    outcome = "ALLOW_PDF_ONLY"
                elif monthly_used <= hard_cap - 2:  # 850..948 when hard_cap=950
                    if not already_warned and warning_message is not None:
                        planned = [warning_message] + list(base_messages)
                        outcome = "ALLOW_WARNING_AND_PDF"
                        mark_warned = True
                    else:
                        planned = list(base_messages)
                        outcome = "ALLOW_PDF_ONLY"
                else:
                    # monthly_used == 949 (1 slot left)
                    if not already_warned and warning_message is not None:
                        planned = [warning_message]
                        outcome = "ALLOW_FINAL_WARNING_ONLY"
                        mark_warned = True
                    else:
                        self._mark_dropped(inbound_message_id, "DROPPED_QUOTA", ref_now)
                        return QuotaReservationResult(outcome="DROPPED_QUOTA", monthly_used_after=monthly_used)

            slots_needed = len(planned)
            if monthly_used + slots_needed > hard_cap:
                self._mark_dropped(inbound_message_id, "DROPPED_QUOTA", ref_now)
                return QuotaReservationResult(outcome="DROPPED_QUOTA", monthly_used_after=monthly_used)

            if current_daily + slots_needed > daily_limit:
                self._mark_dropped(inbound_message_id, "DROPPED_DAILY_LIMIT", ref_now)
                return QuotaReservationResult(
                    outcome="DROPPED_DAILY_LIMIT",
                    monthly_used_after=monthly_used,
                    daily_used_after=current_daily,
                )

            # 6. Commit atomic updates across all 4 tables in ONE transaction
            new_monthly = monthly_used + slots_needed
            new_daily = current_daily + slots_needed

            self._db.execute(
                text(
                    """
                    UPDATE whatsapp_monthly_usage
                    SET outbound_count = :new_count, updated_at = :now
                    WHERE year_month = :ym
                    """
                ),
                {"new_count": new_monthly, "ym": year_month, "now": ref_now},
            )

            self._db.execute(
                text(
                    """
                    UPDATE whatsapp_sessions
                    SET daily_outbound_count = :new_daily,
                        daily_count_date = :today,
                        last_warned_month = CASE WHEN :mark_warned THEN :ym ELSE last_warned_month END,
                        last_invalid_reply_at = CASE WHEN :is_invalid THEN :now ELSE last_invalid_reply_at END
                    WHERE phone_number = :phone
                    """
                ),
                {
                    "new_daily": new_daily,
                    "today": today_date,
                    "mark_warned": mark_warned,
                    "is_invalid": (intent == "INVALID_INPUT"),
                    "now": ref_now,
                    "ym": year_month,
                    "phone": phone_number,
                },
            )

            for idx, msg in enumerate(planned, start=1):
                self._db.execute(
                    text(
                        """
                        INSERT INTO whatsapp_outbound_messages (
                            inbound_message_id, phone_number, message_kind,
                            sequence_order, payload, dispatch_status, created_at, updated_at
                        )
                        VALUES (
                            :inbound_id, :phone, :kind,
                            :seq, CAST(:payload AS JSONB), 'PENDING', :now, :now
                        )
                        """
                    ),
                    {
                        "inbound_id": inbound_message_id,
                        "phone": phone_number,
                        "kind": msg.message_kind,
                        "seq": idx,
                        "payload": json.dumps(msg.payload),
                        "now": ref_now,
                    },
                )

            self._db.execute(
                text(
                    """
                    UPDATE whatsapp_webhook_events
                    SET status = 'QUOTA_RESERVED', updated_at = :now
                    WHERE message_id = :msg_id
                    """
                ),
                {"msg_id": inbound_message_id, "now": ref_now},
            )

            self._db.commit()
            return QuotaReservationResult(
                outcome=outcome,
                slots_reserved=slots_needed,
                monthly_used_after=new_monthly,
                daily_used_after=new_daily,
            )
        except Exception:
            self._db.rollback()
            raise

    def _mark_dropped(self, message_id: str, drop_status: str, now: datetime) -> None:
        # Roll back any uncommitted navigation changes (e.g. BotEngine save_session(commit=False))
        # before recording the drop status so rejected requests never mutate session navigation.
        self._db.rollback()
        self._db.execute(
            text(
                """
                UPDATE whatsapp_webhook_events
                SET status = :status,
                    raw_payload = '{}'::jsonb,
                    updated_at = :now
                WHERE message_id = :msg_id
                """
            ),
            {"status": drop_status, "msg_id": message_id, "now": now},
        )
        self._db.commit()
