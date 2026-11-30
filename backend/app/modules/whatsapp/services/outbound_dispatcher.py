"""
Durable Meta WhatsApp Outbound Dispatcher (Phase 5).
Connects OutboundRepository state transitions with MetaWhatsAppClient.
"""

import logging
from typing import Any, Dict, Optional

from app.config.settings import get_settings
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.services.meta_client import MetaWhatsAppClient

logger = logging.getLogger(__name__)


class WhatsAppOutboundDispatcher:
    """Dispatches PENDING outbound rows through MetaWhatsAppClient durably."""

    def __init__(
        self,
        outbound_repo: WhatsAppOutboundRepository,
        meta_client: Optional[MetaWhatsAppClient] = None,
    ) -> None:
        self._outbound_repo = outbound_repo
        self._meta_client = meta_client or MetaWhatsAppClient()

    async def dispatch_row(self, row: Dict[str, Any]) -> str:
        """
        Dispatch a single PENDING outbound row:
          1. Atomically mark DISPATCH_STARTED before calling Meta.
          2. Send payload via MetaWhatsAppClient.
          3. Persist ACCEPTED (+ reconcile early statuses), FAILED_REJECTED, or AMBIGUOUS.
        """
        if getattr(get_settings(), "WHATSAPP_ENABLED", False) is not True:
            logger.warning("WHATSAPP_ENABLED is false/unconfigured; skipping outbound dispatch for id=%s.", row.get("id"))
            return "DISABLED_KILL_SWITCH"

        if row.get("dispatch_status") != "PENDING":
            return "SKIPPED"

        outbound_id = row["id"]
        if not self._outbound_repo.mark_dispatch_started(outbound_id):
            return "SKIPPED"

        result = await self._meta_client.send_raw_payload(row["payload"])

        if result.status == "ACCEPTED" and result.outbound_wamid:
            return self._outbound_repo.mark_meta_accepted_and_reconcile(
                outbound_id=outbound_id,
                outbound_wamid=result.outbound_wamid,
                api_response=result.api_response,
            )

        if result.status == "AMBIGUOUS_TIMEOUT":
            self._outbound_repo.mark_ambiguous(
                outbound_id=outbound_id,
                error_detail=result.error_detail or "Ambiguous Meta API timeout.",
            )
            return "AMBIGUOUS"

        self._outbound_repo.mark_failed_rejected(
            outbound_id=outbound_id,
            api_response=result.api_response,
            error_detail=result.error_detail or "Meta API rejected request.",
        )
        return "FAILED_REJECTED"
