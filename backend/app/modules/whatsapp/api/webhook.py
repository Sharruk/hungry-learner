"""
WhatsApp Webhook API endpoints.
Provides:
  - GET  /api/v1/whatsapp/webhook: Meta webhook verification handshake (hub.challenge)
  - POST /api/v1/whatsapp/webhook: Durable inbound message & status receiver
  - POST /api/v1/whatsapp/internal/process-pending: Protected recovery/processing endpoint
"""

import json
import logging
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config.settings import get_settings
from app.dependencies.supabase import get_db
from app.modules.whatsapp.repositories.event_repository import WhatsAppEventRepository
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.services.quota_service import QuotaConfigurationError, WhatsAppQuotaService
from app.modules.whatsapp.services.security import verify_cron_secret, verify_meta_signature
from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp"])


@router.get(
    "/webhook",
    summary="Meta WhatsApp webhook verification",
    description="Handshake endpoint used by Meta to verify server ownership via hub.challenge.",
    response_class=PlainTextResponse,
)
def verify_webhook(
    hub_mode: Annotated[Optional[str], Query(alias="hub.mode")] = None,
    hub_verify_token: Annotated[Optional[str], Query(alias="hub.verify_token")] = None,
    hub_challenge: Annotated[Optional[str], Query(alias="hub.challenge")] = None,
) -> Response:
    """
    Handle Meta's GET verification request.
    Fail-closed in production when WHATSAPP_VERIFY_TOKEN is missing or mismatched.
    """
    settings = get_settings()
    expected_token = getattr(settings, "WHATSAPP_VERIFY_TOKEN", "")
    is_production = (getattr(settings, "ENVIRONMENT", "development") or "").strip().lower() == "production"

    logger.info("WhatsApp GET verification attempt: hub.mode=%s", hub_mode)

    if hub_mode == "subscribe":
        if expected_token and expected_token.strip():
            if hub_verify_token == expected_token:
                logger.info("WhatsApp webhook verified successfully.")
                return PlainTextResponse(content=hub_challenge or "", status_code=status.HTTP_200_OK)
        elif not is_production and hub_challenge:
            logger.warning("WHATSAPP_VERIFY_TOKEN unconfigured in non-production; accepting challenge.")
            return PlainTextResponse(content=hub_challenge, status_code=status.HTTP_200_OK)
        elif is_production:
            logger.error("WHATSAPP_VERIFY_TOKEN is missing in production; rejecting verification (fail-closed).")

    logger.warning("WhatsApp webhook verification failed: token mismatch or invalid mode.")
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verification token mismatch or invalid mode.",
    )


@router.post(
    "/webhook",
    status_code=status.HTTP_200_OK,
    summary="Meta WhatsApp incoming event receiver",
    description="Verifies signature, durably persists incoming messages and status updates, then acknowledges Meta.",
)
async def receive_webhook_event(
    request: Request,
    x_hub_signature_256: Annotated[Optional[str], Header(alias="X-Hub-Signature-256")] = None,
    db: Session = Depends(get_db),
) -> dict:
    """
    Handle Meta's POST webhook event.
    Commits persistence BEFORE returning HTTP 200; never uses in-memory BackgroundTasks.
    """
    settings = get_settings()
    app_secret = getattr(settings, "WHATSAPP_APP_SECRET", "")
    environment = getattr(settings, "ENVIRONMENT", "development")

    raw_body = await request.body()

    # 1. Signature Verification (fail-closed in production)
    if not verify_meta_signature(raw_body, x_hub_signature_256, app_secret, environment=environment):
        logger.error("Rejecting Meta webhook request due to invalid HMAC signature.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Meta webhook signature.",
        )

    # 2. Parse JSON payload safely
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception as exc:
        logger.warning("Malformed JSON in Meta webhook body: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    # 3. Durable persistence BEFORE acknowledging HTTP 200
    webhook_service = WhatsAppWebhookService(db)
    try:
        stats = webhook_service.ingest_payload(payload)
    except ValueError as exc:
        logger.warning("Invalid Meta webhook payload structure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid webhook payload structure.",
        ) from exc
    except Exception as exc:
        logger.error("Database persistence failed during WhatsApp webhook ingestion: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist webhook event.",
        ) from exc

    return {"status": "ok", **stats}


@router.post(
    "/internal/process-pending",
    status_code=status.HTTP_200_OK,
    summary="Process pending and expired-lease WhatsApp events",
    description="Protected internal endpoint for durable recovery and asynchronous processing of persisted webhook events.",
)
async def process_pending_events(
    x_cron_secret: Annotated[Optional[str], Header(alias="X-Cron-Secret")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db),
) -> dict:
    """Claim and process pending/expired-lease events using SKIP LOCKED."""
    settings = get_settings()
    expected_secret = getattr(settings, "WHATSAPP_CRON_SECRET", "")

    if not verify_cron_secret(x_cron_secret, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized internal processing request.",
        )

    webhook_service = WhatsAppWebhookService(db)
    stats = await webhook_service.process_pending_events(limit=limit)
    return {"status": "ok", **stats}


@router.post(
    "/internal/cleanup",
    status_code=status.HTTP_200_OK,
    summary="Clean up expired WhatsApp retention records",
    description="Idempotently deletes expired completed/failed webhook events and reconciled unmatched statuses.",
)
def cleanup_expired_records(
    x_cron_secret: Annotated[Optional[str], Header(alias="X-Cron-Secret")] = None,
    db: Session = Depends(get_db),
) -> dict:
    """Run retention cleanup without deleting events/statuses still required for recovery."""
    settings = get_settings()
    if not verify_cron_secret(x_cron_secret, getattr(settings, "WHATSAPP_CRON_SECRET", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized internal cleanup request.",
        )

    retention_days = getattr(settings, "WHATSAPP_EVENT_RETENTION_DAYS", 7)
    failed_retention_days = getattr(settings, "WHATSAPP_FAILED_RETENTION_DAYS", 30)

    event_repo = WhatsAppEventRepository(db)
    outbound_repo = WhatsAppOutboundRepository(db)

    events_deleted = event_repo.cleanup_expired_events(
        retention_days=retention_days,
        failed_retention_days=failed_retention_days,
    )
    unmatched_deleted = outbound_repo.cleanup_unmatched_statuses(
        retention_days=retention_days,
        failed_retention_days=failed_retention_days,
    )

    return {
        "status": "ok",
        "events_deleted": events_deleted,
        "unmatched_statuses_deleted": unmatched_deleted,
    }


@router.get(
    "/internal/status",
    status_code=status.HTTP_200_OK,
    summary="Read-only WhatsApp operational & quota status",
    description="Returns non-PII monthly quota usage and queue counts. Protected by X-Cron-Secret.",
)
def get_operational_status(
    x_cron_secret: Annotated[Optional[str], Header(alias="X-Cron-Secret")] = None,
    db: Session = Depends(get_db),
) -> dict:
    """Return non-PII operational metrics without modifying database state."""
    settings = get_settings()
    if not verify_cron_secret(x_cron_secret, getattr(settings, "WHATSAPP_CRON_SECRET", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized internal status request.",
        )

    quota_svc = WhatsAppQuotaService(db)
    try:
        year_month, _ = quota_svc.get_billing_month_and_date()
    except QuotaConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    hard_cap = getattr(settings, "WHATSAPP_MONTHLY_HARD_CAP", 950)

    monthly_count = int(
        db.execute(
            text("SELECT COALESCE((SELECT outbound_count FROM whatsapp_monthly_usage WHERE year_month = :ym), 0)"),
            {"ym": year_month},
        ).scalar()
        or 0
    )
    pending_inbound = int(
        db.execute(
            text(
                """
                SELECT COUNT(*) FROM whatsapp_webhook_events
                WHERE status IN ('RECEIVED', 'FAILED_PRE_DISPATCH', 'QUOTA_RESERVED', 'PROCESSING_OUTBOUND')
                """
            )
        ).scalar()
        or 0
    )
    ambiguous_outbound = int(
        db.execute(
            text("SELECT COUNT(*) FROM whatsapp_outbound_messages WHERE dispatch_status = 'AMBIGUOUS'")
        ).scalar()
        or 0
    )
    unmatched_statuses = int(
        db.execute(
            text("SELECT COUNT(*) FROM whatsapp_unmatched_statuses WHERE reconciled = FALSE")
        ).scalar()
        or 0
    )

    return {
        "status": "ok",
        "whatsapp_enabled": getattr(settings, "WHATSAPP_ENABLED", False) is True,
        "billing_month": year_month,
        "monthly_cap": hard_cap,
        "monthly_outbound_count": monthly_count,
        "remaining_monthly_quota": max(0, hard_cap - monthly_count),
        "pending_inbound_events": pending_inbound,
        "ambiguous_outbound_events": ambiguous_outbound,
        "unmatched_status_count": unmatched_statuses,
    }
