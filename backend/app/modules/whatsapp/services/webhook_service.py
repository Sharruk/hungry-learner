"""
Durable WhatsApp webhook ingestion, delivery-status processing,
and lease-based event recovery service.
"""

from datetime import datetime, timezone
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.modules.whatsapp.repositories.event_repository import WhatsAppEventRepository
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.repositories.session_repository import WhatsAppSessionRepository
from app.modules.whatsapp.services.bot_engine import WhatsAppBotEngine
from app.modules.whatsapp.services.meta_client import MetaWhatsAppClient
from app.modules.whatsapp.services.outbound_dispatcher import WhatsAppOutboundDispatcher
from app.modules.whatsapp.services.planned_collector import PlannedMessageCollector
from app.modules.whatsapp.services.quota_service import WhatsAppQuotaService

logger = logging.getLogger(__name__)


def _parse_unix_timestamp(ts_raw: Any) -> Optional[datetime]:
    """Convert Meta Unix epoch string/int to timezone-aware UTC datetime."""
    if ts_raw is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts_raw), tz=timezone.utc)
    except (ValueError, TypeError, OSError):
        return None


def _format_meta_errors(errors: Any) -> Optional[str]:
    """Extract concise human-readable error details from Meta statuses[].errors."""
    if not errors or not isinstance(errors, list):
        return None
    parts: List[str] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        code = err.get("code", "")
        title = err.get("title", "")
        msg = err.get("message") or err.get("error_data", {}).get("details", "")
        seg = f"[{code}] {title}".strip()
        if msg:
            seg = f"{seg}: {msg}" if seg else str(msg)
        if seg:
            parts.append(seg)
    return " | ".join(parts) if parts else None


def _extract_message_inputs(raw_msg: Any) -> tuple[Optional[str], Optional[str]]:
    """Extract (text_body, interactive_id) from a persisted Meta message dict."""
    if not isinstance(raw_msg, dict):
        return None, None
    msg_type = raw_msg.get("type")
    if msg_type == "text":
        return raw_msg.get("text", {}).get("body", ""), None
    if msg_type == "interactive":
        interactive = raw_msg.get("interactive", {})
        i_type = interactive.get("type")
        if i_type == "button_reply":
            return interactive.get("button_reply", {}).get("title"), interactive.get("button_reply", {}).get("id")
        if i_type == "list_reply":
            return interactive.get("list_reply", {}).get("title"), interactive.get("list_reply", {}).get("id")
    if msg_type == "button":
        return raw_msg.get("button", {}).get("text"), raw_msg.get("button", {}).get("payload")
    return None, None


class WhatsAppWebhookService:
    """Orchestrates durable Meta webhook ingestion and lease-based pending event processing."""

    def __init__(
        self,
        db: Session,
        event_repo: Optional[WhatsAppEventRepository] = None,
        outbound_repo: Optional[WhatsAppOutboundRepository] = None,
        session_repo: Optional[WhatsAppSessionRepository] = None,
        quota_service: Optional[WhatsAppQuotaService] = None,
        meta_client: Optional[MetaWhatsAppClient] = None,
    ) -> None:
        self._db = db
        self._event_repo = event_repo or WhatsAppEventRepository(db)
        self._outbound_repo = outbound_repo or WhatsAppOutboundRepository(db)
        self._session_repo = session_repo or WhatsAppSessionRepository(db)
        self._quota_service = quota_service
        self._meta_client = meta_client

    def ingest_payload(self, payload: Dict[str, Any]) -> Dict[str, int]:
        """
        Validate, persist inbound messages[] as RECEIVED, update last_inbound_at,
        and process/stage delivery statuses[] inside ONE database transaction.
        Commits before returning so HTTP 200 is only sent after durable persistence.
        """
        if not isinstance(payload, dict):
            raise ValueError("Webhook payload must be a JSON object.")

        entries = payload.get("entry")
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ValueError("Webhook payload 'entry' field must be a list.")

        settings = get_settings()
        lease_seconds = getattr(settings, "WHATSAPP_LEASE_SEC", 60)

        stats = {
            "ingested": 0,
            "duplicates": 0,
            "malformed_skipped": 0,
            "statuses_updated": 0,
            "statuses_staged": 0,
            "statuses_duplicate": 0,
        }

        try:
            for entry in entries:
                if not isinstance(entry, dict):
                    stats["malformed_skipped"] += 1
                    continue
                changes = entry.get("changes", [])
                if not isinstance(changes, list):
                    stats["malformed_skipped"] += 1
                    continue

                for change in changes:
                    if not isinstance(change, dict):
                        stats["malformed_skipped"] += 1
                        continue
                    value = change.get("value", {})
                    if not isinstance(value, dict):
                        stats["malformed_skipped"] += 1
                        continue

                    # 1. Durable inbound message ingestion (idempotent by wamid)
                    messages = value.get("messages", [])
                    if isinstance(messages, list):
                        for msg in messages:
                            if not isinstance(msg, dict):
                                stats["malformed_skipped"] += 1
                                continue
                            wamid = msg.get("id")
                            phone_number = msg.get("from")
                            if not wamid or not isinstance(wamid, str) or not phone_number or not isinstance(phone_number, str):
                                stats["malformed_skipped"] += 1
                                continue

                            inserted = self._event_repo.ingest_event(
                                message_id=wamid,
                                phone_number=phone_number,
                                raw_payload=msg,
                                lease_seconds=lease_seconds,
                                commit=False,
                            )
                            if inserted:
                                inbound_ts = _parse_unix_timestamp(msg.get("timestamp"))
                                self._session_repo.touch_inbound(
                                    phone_number=phone_number,
                                    inbound_at=inbound_ts,
                                    commit=False,
                                )
                                stats["ingested"] += 1
                            else:
                                stats["duplicates"] += 1

                    # 2. Delivery status updates & early-arrival staging
                    statuses = value.get("statuses", [])
                    if isinstance(statuses, list):
                        for st in statuses:
                            if not isinstance(st, dict):
                                stats["malformed_skipped"] += 1
                                continue
                            out_wamid = st.get("id")
                            meta_status = st.get("status")
                            if (
                                not out_wamid
                                or not isinstance(out_wamid, str)
                                or not meta_status
                                or not isinstance(meta_status, str)
                            ):
                                stats["malformed_skipped"] += 1
                                continue

                            status_ts = _parse_unix_timestamp(st.get("timestamp"))
                            err_detail = _format_meta_errors(st.get("errors"))
                            outcome = self._outbound_repo.record_status_webhook(
                                outbound_wamid=out_wamid,
                                meta_status=meta_status,
                                raw_status=st,
                                status_timestamp=status_ts,
                                error_detail=err_detail,
                                commit=False,
                            )
                            if outcome == "UPDATED":
                                stats["statuses_updated"] += 1
                            elif outcome == "STAGED":
                                stats["statuses_staged"] += 1
                            else:
                                stats["statuses_duplicate"] += 1

            self._db.commit()
            return stats
        except Exception:
            self._db.rollback()
            raise

    async def process_pending_events(
        self,
        limit: int = 20,
        lease_seconds: Optional[int] = None,
        inbound_handler: Optional[Callable[[Dict[str, Any]], Awaitable[str]]] = None,
        outbound_dispatcher: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        message_id: Optional[str] = None,
    ) -> Dict[str, int]:
        """
        Claim pending or expired-lease events via SKIP LOCKED and execute recovery/processing.
        Never retries DISPATCH_STARTED outbound rows (marks AMBIGUOUS to avoid duplicate PDFs).
        """
        normalized_msg_id: Optional[str] = None
        if message_id is not None:
            normalized_msg_id = message_id.strip()
            if not normalized_msg_id:
                raise ValueError("message_id must not be blank.")

        settings = get_settings()
        if getattr(settings, "WHATSAPP_ENABLED", False) is not True:
            logger.info("WHATSAPP_ENABLED is false; skipping pending event processing (kill switch active).")
            return {
                "claimed": 0,
                "completed": 0,
                "recovered": 0,
                "failed_pre_dispatch": 0,
                "ambiguous_partial": 0,
                "skipped_disabled": True,
            }

        effective_lease = lease_seconds if lease_seconds is not None else getattr(settings, "WHATSAPP_LEASE_SEC", 60)

        claimed_events = self._event_repo.claim_pending_events(
            limit=limit,
            lease_seconds=effective_lease,
            message_id=normalized_msg_id,
        )
        stats = {
            "claimed": len(claimed_events),
            "completed": 0,
            "recovered": 0,
            "failed_pre_dispatch": 0,
            "ambiguous_partial": 0,
        }

        for ev in claimed_events:
            msg_id = ev["message_id"]
            ev_status = ev["status"]

            try:
                if ev_status in ("QUOTA_RESERVED", "PROCESSING_OUTBOUND"):
                    stats["recovered"] += 1
                    outcome = await self._dispatch_outbound_for_event(msg_id, outbound_dispatcher)
                    if outcome == "AMBIGUOUS_PARTIAL":
                        stats["ambiguous_partial"] += 1
                    else:
                        stats["completed"] += 1
                else:
                    # RECEIVED or FAILED_PRE_DISPATCH
                    if ev_status == "FAILED_PRE_DISPATCH":
                        stats["recovered"] += 1

                    if inbound_handler is not None:
                        result_status = await inbound_handler(ev)
                        if result_status == "COMPLETED":
                            self._event_repo.mark_status(msg_id, "COMPLETED", redact_payload=True, commit=True)
                            stats["completed"] += 1
                        elif result_status == "AMBIGUOUS_PARTIAL":
                            self._event_repo.mark_status(msg_id, "AMBIGUOUS_PARTIAL", redact_payload=False, commit=True)
                            stats["ambiguous_partial"] += 1
                        else:
                            self._event_repo.mark_status(msg_id, result_status, redact_payload=True, commit=True)
                            stats["completed"] += 1
                    else:
                        # Phase 4 integrated pipeline: BotEngine -> PlannedMessageCollector -> QuotaService -> Outbound
                        collector = PlannedMessageCollector(inbound_message_id=msg_id)
                        engine = WhatsAppBotEngine(
                            self._db,
                            meta_client=collector,
                            session_repo=self._session_repo,
                            auto_commit_session=False,
                        )
                        text_body, interactive_id = _extract_message_inputs(ev.get("raw_payload"))
                        await engine.handle_incoming(
                            phone_number=ev["phone_number"],
                            text_body=text_body,
                            interactive_id=interactive_id,
                        )

                        if not collector.messages:
                            self._event_repo.mark_status(msg_id, "COMPLETED", redact_payload=True, commit=True)
                            stats["completed"] += 1
                        else:
                            quota_svc = self._quota_service or WhatsAppQuotaService(self._db)
                            res = quota_svc.plan_and_reserve(
                                inbound_message_id=msg_id,
                                phone_number=ev["phone_number"],
                                collected_messages=collector.messages,
                            )
                            if res.outcome.startswith("ALLOW_"):
                                outcome = await self._dispatch_outbound_for_event(msg_id, outbound_dispatcher)
                                if outcome == "AMBIGUOUS_PARTIAL":
                                    stats["ambiguous_partial"] += 1
                                else:
                                    stats["completed"] += 1
                            else:
                                stats.setdefault("dropped", 0)
                                stats["dropped"] += 1

            except Exception as exc:
                logger.error("Error processing event %s: %s", msg_id, exc, exc_info=True)
                try:
                    self._db.rollback()
                    resulting_status = self._event_repo.record_processing_exception(msg_id, str(exc)[:500])
                    if resulting_status == "FAILED_PRE_DISPATCH":
                        stats["failed_pre_dispatch"] += 1
                    else:
                        stats.setdefault("errors", 0)
                        stats["errors"] += 1
                except Exception as db_exc:
                    # DB unavailable: do not pretend state update succeeded; lease expiry will recover.
                    logger.error("Failed to record exception state for %s: %s", msg_id, db_exc)
                    stats.setdefault("errors", 0)
                    stats["errors"] += 1

        return stats

    async def _dispatch_outbound_for_event(
        self,
        msg_id: str,
        outbound_dispatcher: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> str:
        """
        Dispatch all PENDING outbound rows for an event in sequence_order.
        Never retries DISPATCH_STARTED rows (marks AMBIGUOUS to prevent duplicate PDFs).
        Uses a simulated mock acceptance in Phase 4 when no dispatcher is injected.
        """
        self._event_repo.mark_status(msg_id, "PROCESSING_OUTBOUND", commit=True)
        outbound_rows = self._outbound_repo.get_messages_for_inbound(msg_id)
        has_ambiguous = False

        disabled_mid_dispatch = False
        for row in outbound_rows:
            d_status = row["dispatch_status"]
            if d_status == "DISPATCH_STARTED":
                self._outbound_repo.mark_ambiguous(
                    row["id"],
                    "Worker lease expired during DISPATCH_STARTED; ambiguous dispatch outcome.",
                )
                has_ambiguous = True
            elif d_status == "PENDING":
                if getattr(get_settings(), "WHATSAPP_ENABLED", False) is not True:
                    logger.warning("WHATSAPP_ENABLED disabled before dispatching outbound id=%s; halting.", row["id"])
                    disabled_mid_dispatch = True
                    break
                if outbound_dispatcher is not None:
                    await outbound_dispatcher(row)
                else:
                    dispatcher = WhatsAppOutboundDispatcher(self._outbound_repo, self._meta_client)
                    dispatch_res = await dispatcher.dispatch_row(row)
                    if dispatch_res == "DISABLED_KILL_SWITCH":
                        disabled_mid_dispatch = True
                        break
            elif d_status == "AMBIGUOUS":
                has_ambiguous = True

        if disabled_mid_dispatch:
            # Leave parent event in PROCESSING_OUTBOUND so remaining PENDING rows stay recoverable
            return "PROCESSING_OUTBOUND"

        if outbound_dispatcher is not None:
            refreshed = self._outbound_repo.get_messages_for_inbound(msg_id)
            has_ambiguous = has_ambiguous or any(r["dispatch_status"] == "AMBIGUOUS" for r in refreshed)

        if has_ambiguous:
            self._event_repo.mark_status(msg_id, "AMBIGUOUS_PARTIAL", redact_payload=False, commit=True)
            return "AMBIGUOUS_PARTIAL"

        self._event_repo.mark_status(msg_id, "COMPLETED", redact_payload=True, commit=True)
        return "COMPLETED"
