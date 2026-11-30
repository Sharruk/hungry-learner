"""
WhatsApp Quota & 24-Hour Customer Service Window Service (Phase 4).
Enforces explicit WABA billing timezone resolution (no silent UTC fallback),
monthly 950 hard cap, 850 warning threshold, 949 final warning,
20/day per-student limit, and 10-second invalid-input cooldown.
"""

from datetime import date, datetime, timezone
import logging
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.modules.whatsapp.repositories.quota_repository import (
    PlannedOutboundMessage,
    QuotaReservationResult,
    WhatsAppQuotaRepository,
)
from app.modules.whatsapp.services.planned_collector import CollectedOutboundMessage

logger = logging.getLogger(__name__)

MONTHLY_WARNING_TEXT = (
    "⚠️ Hungry Learner WhatsApp Update\n\n"
    "Our monthly WhatsApp message limit is almost reached!\n\n"
    "You can continue accessing all our educational resources through our website:\n\n"
    "🌐 https://hungrylearner.in/\n\n"
    "Thank you for using Hungry Learner! ❤️\n\n"
    "Stay Hungry. Keep Learning! 🚀"
)


class QuotaConfigurationError(RuntimeError):
    """Raised when WHATSAPP_BILLING_TIMEZONE is missing or invalid."""


class WhatsAppQuotaService:
    """Coordinates billing timezone resolution and atomic quota reservation."""

    def __init__(
        self,
        db: Session,
        quota_repo: Optional[WhatsAppQuotaRepository] = None,
        timezone_name: Optional[str] = None,
    ) -> None:
        self._db = db
        self._quota_repo = quota_repo or WhatsAppQuotaRepository(db)
        self._timezone_name = timezone_name

    def get_waba_timezone(self) -> ZoneInfo:
        """
        Resolve the configured WABA billing timezone.
        Never silently falls back to UTC when unconfigured or invalid.
        """
        settings = get_settings()
        tz_name = (
            self._timezone_name
            if self._timezone_name is not None
            else getattr(settings, "WHATSAPP_BILLING_TIMEZONE", "")
        )
        tz_clean = (tz_name or "").strip()
        if not tz_clean:
            raise QuotaConfigurationError(
                "WHATSAPP_BILLING_TIMEZONE must be explicitly configured and verified against Meta WABA settings."
            )
        try:
            return ZoneInfo(tz_clean)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise QuotaConfigurationError(f"Invalid WHATSAPP_BILLING_TIMEZONE '{tz_clean}': {exc}") from exc

    def get_billing_month_and_date(self, now: Optional[datetime] = None) -> Tuple[str, date]:
        """Return (year_month 'YYYY-MM', local_date) in the verified WABA timezone."""
        tz = self.get_waba_timezone()
        utc_now = now or datetime.now(timezone.utc)
        if utc_now.tzinfo is None:
            utc_now = utc_now.replace(tzinfo=timezone.utc)
        local_dt = utc_now.astimezone(tz)
        return local_dt.strftime("%Y-%m"), local_dt.date()

    @staticmethod
    def build_warning_message(phone_number: str) -> PlannedOutboundMessage:
        """Construct the monthly-limit warning message payload."""
        return PlannedOutboundMessage(
            message_kind="WARNING",
            payload={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": phone_number,
                "type": "text",
                "text": {"preview_url": False, "body": MONTHLY_WARNING_TEXT},
            },
        )

    def plan_and_reserve(
        self,
        *,
        inbound_message_id: str,
        phone_number: str,
        collected_messages: List[CollectedOutboundMessage],
        now: Optional[datetime] = None,
    ) -> QuotaReservationResult:
        """
        Validate WABA timezone and atomically reserve quota + enqueue PENDING
        outbound rows in a single PostgreSQL transaction.
        """
        if not collected_messages:
            raise ValueError("Cannot reserve quota for an empty collected_messages list.")

        settings = get_settings()
        ref_now = now or datetime.now(timezone.utc)
        year_month, today_date = self.get_billing_month_and_date(ref_now)

        # Reject unsupported mixed/explicit WARNING combinations rather than silently dropping
        intents = {m.intent for m in collected_messages}
        if "WARNING" in intents:
            raise ValueError("Unsupported collected message combination: WARNING must be planned by QuotaService.")
        if "PDF_DELIVERY" in intents and "INVALID_INPUT" in intents:
            raise ValueError("Unsupported collected message combination: cannot mix PDF_DELIVERY and INVALID_INPUT.")

        if "PDF_DELIVERY" in intents:
            intent = "PDF_DELIVERY"
        elif "INVALID_INPUT" in intents:
            intent = "INVALID_INPUT"
        else:
            intent = "MENU"

        ordered = sorted(collected_messages, key=lambda m: m.sequence_order)
        primary_planned_list = [m.to_planned() for m in ordered]
        warning_planned = self.build_warning_message(phone_number) if intent == "PDF_DELIVERY" else None

        return self._quota_repo.reserve_and_enqueue(
            inbound_message_id=inbound_message_id,
            phone_number=phone_number,
            intent=intent,
            year_month=year_month,
            today_date=today_date,
            hard_cap=getattr(settings, "WHATSAPP_MONTHLY_HARD_CAP", 950),
            warning_threshold=getattr(settings, "WHATSAPP_WARNING_THRESHOLD", 850),
            daily_limit=getattr(settings, "WHATSAPP_USER_DAILY_LIMIT", 20),
            invalid_cooldown_seconds=getattr(settings, "WHATSAPP_INVALID_COOLDOWN_SEC", 10),
            service_window_minutes=getattr(settings, "WHATSAPP_SERVICE_WINDOW_MIN", 1435),
            primary_messages=primary_planned_list,
            warning_message=warning_planned,
            now=ref_now,
        )
