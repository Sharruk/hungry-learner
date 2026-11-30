"""
Phase 6 Operational Tests: Retention Cleanup, Internal Status Endpoint,
Unmatched Status Retention Safety, and Non-PII Guarantees (Mocked DB).
"""

from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient

from app.config.settings import get_settings
from app.dependencies.supabase import get_db
from app.main import app
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository


def test_cleanup_unmatched_statuses_preserves_recent_unreconciled():
    mock_db = MagicMock()
    mock_db.execute.return_value = MagicMock(rowcount=3)
    repo = WhatsAppOutboundRepository(mock_db)

    deleted = repo.cleanup_unmatched_statuses(retention_days=7, failed_retention_days=30)
    assert deleted == 3
    sql_text = str(mock_db.execute.call_args[0][0].text)
    assert "reconciled = TRUE AND created_at < :reconciled_cutoff" in sql_text
    assert "reconciled = FALSE AND created_at < :unreconciled_cutoff" in sql_text
    mock_db.commit.assert_called_once()


def test_internal_cleanup_endpoint_auth_and_idempotency(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_CRON_SECRET", "cron-secret-xyz")
    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(rowcount=5),   # cleanup_expired_events
        MagicMock(rowcount=2),   # cleanup_unmatched_statuses
        MagicMock(rowcount=0),   # 2nd idempotent run
        MagicMock(rowcount=0),
    ]
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
        assert client.post("/api/v1/whatsapp/internal/cleanup").status_code == 401
        assert client.post("/api/v1/whatsapp/internal/cleanup", headers={"X-Cron-Secret": "wrong"}).status_code == 401

        res1 = client.post("/api/v1/whatsapp/internal/cleanup", headers={"X-Cron-Secret": "cron-secret-xyz"})
        assert res1.status_code == 200
        assert res1.json() == {"status": "ok", "events_deleted": 5, "unmatched_statuses_deleted": 2}

        res2 = client.post("/api/v1/whatsapp/internal/cleanup", headers={"X-Cron-Secret": "cron-secret-xyz"})
        assert res2.status_code == 200
        assert res2.json() == {"status": "ok", "events_deleted": 0, "unmatched_statuses_deleted": 0}
    finally:
        app.dependency_overrides.clear()


def test_internal_status_endpoint_auth_timezone_guard_and_non_pii(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_CRON_SECRET", "cron-secret-xyz")
    monkeypatch.setattr(get_settings(), "WHATSAPP_BILLING_TIMEZONE", "Asia/Kolkata")

    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(scalar=MagicMock(return_value=120)),  # monthly_outbound_count
        MagicMock(scalar=MagicMock(return_value=3)),    # pending_inbound_events
        MagicMock(scalar=MagicMock(return_value=1)),    # ambiguous_outbound_events
        MagicMock(scalar=MagicMock(return_value=2)),    # unmatched_status_count
    ]
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
        assert client.get("/api/v1/whatsapp/internal/status").status_code == 401

        res = client.get("/api/v1/whatsapp/internal/status", headers={"X-Cron-Secret": "cron-secret-xyz"})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["monthly_cap"] == 950
        assert body["monthly_outbound_count"] == 120
        assert body["remaining_monthly_quota"] == 830
        assert body["pending_inbound_events"] == 3
        assert body["ambiguous_outbound_events"] == 1
        assert body["unmatched_status_count"] == 2
        # Read-only: must never commit/mutate state
        mock_db.commit.assert_not_called()
        # No PII keys
        assert "phone_number" not in body
        assert "raw_payload" not in body

        # Missing billing timezone -> safe 503
        monkeypatch.setattr(get_settings(), "WHATSAPP_BILLING_TIMEZONE", "")
        res_err = client.get("/api/v1/whatsapp/internal/status", headers={"X-Cron-Secret": "cron-secret-xyz"})
        assert res_err.status_code == 503
    finally:
        app.dependency_overrides.clear()


# ─────────────────────────────────────────────────────────────────────────────
# Emergency WhatsApp Kill-Switch (WHATSAPP_ENABLED) Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_whatsapp_enabled_defaults_false_and_rejects_invalid_bool():
    from pydantic import ValidationError
    from app.config.settings import Settings
    import pytest

    s = Settings(_env_file=None)
    assert s.WHATSAPP_ENABLED is False

    with pytest.raises(ValidationError):
        Settings(_env_file=None, WHATSAPP_ENABLED="not_a_boolean")


@pytest.mark.asyncio
async def test_kill_switch_disabled_prevents_bot_engine_quota_and_meta_calls(monkeypatch):
    import pytest
    from unittest.mock import AsyncMock, patch
    from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService

    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", False)
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()
    mock_quota_svc = MagicMock()
    mock_meta = MagicMock()
    mock_meta.send_raw_payload = AsyncMock()

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        quota_service=mock_quota_svc,
        meta_client=mock_meta,
    )
    with patch("app.modules.whatsapp.services.bot_engine.WhatsAppBotEngine.handle_incoming", new_callable=AsyncMock) as mock_bot:
        stats = await svc.process_pending_events()

    assert stats["skipped_disabled"] is True
    assert stats["claimed"] == 0
    mock_event_repo.claim_pending_events.assert_not_called()
    mock_bot.assert_not_called()
    mock_quota_svc.plan_and_reserve.assert_not_called()
    mock_meta.send_raw_payload.assert_not_called()


@pytest.mark.asyncio
async def test_kill_switch_at_dispatch_boundary_preserves_pending_and_re_enabling_resumes(monkeypatch):
    from unittest.mock import AsyncMock
    from app.modules.whatsapp.services.meta_client import MetaDispatchResult
    from app.modules.whatsapp.services.outbound_dispatcher import WhatsAppOutboundDispatcher
    from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService

    # 1. Direct dispatch boundary test when WHATSAPP_ENABLED=False
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", False)
    mock_outbound_repo = MagicMock()
    mock_meta = MagicMock()
    mock_meta.send_raw_payload = AsyncMock()

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, mock_meta)
    row_pending = {"id": 10, "dispatch_status": "PENDING", "payload": {"type": "text"}}
    assert await dispatcher.dispatch_row(row_pending) == "DISABLED_KILL_SWITCH"
    # Must NOT mark DISPATCH_STARTED, FAILED_REJECTED, or AMBIGUOUS
    mock_outbound_repo.mark_dispatch_started.assert_not_called()
    mock_outbound_repo.mark_failed_rejected.assert_not_called()
    mock_outbound_repo.mark_ambiguous.assert_not_called()
    mock_meta.send_raw_payload.assert_not_called()

    # 2. Re-enable WHATSAPP_ENABLED=True -> resumes ONLY PENDING rows, skips META_ACCEPTED & AMBIGUOUS
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_quota_svc = MagicMock()
    mock_outbound_repo.reset_mock()
    mock_outbound_repo.mark_dispatch_started.return_value = True
    mock_outbound_repo.mark_meta_accepted_and_reconcile.return_value = "META_ACCEPTED"

    mock_event_repo.claim_pending_events.return_value = [
        {"message_id": "wamid.resume", "phone_number": "9198", "status": "PROCESSING_OUTBOUND", "raw_payload": {}}
    ]
    mock_outbound_repo.get_messages_for_inbound.side_effect = [
        [
            {"id": 1, "message_kind": "WARNING", "sequence_order": 1, "dispatch_status": "META_ACCEPTED"},
            {"id": 2, "message_kind": "PDF_DOCUMENT", "sequence_order": 2, "dispatch_status": "PENDING", "payload": {"type": "document"}},
            {"id": 3, "message_kind": "TEXT", "sequence_order": 3, "dispatch_status": "AMBIGUOUS"},
        ],
        [
            {"id": 1, "message_kind": "WARNING", "sequence_order": 1, "dispatch_status": "META_ACCEPTED"},
            {"id": 2, "message_kind": "PDF_DOCUMENT", "sequence_order": 2, "dispatch_status": "META_ACCEPTED"},
            {"id": 3, "message_kind": "TEXT", "sequence_order": 3, "dispatch_status": "AMBIGUOUS"},
        ],
    ]
    mock_meta.send_raw_payload = AsyncMock(
        return_value=MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.out.2", status_code=200, api_response={})
    )

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        quota_service=mock_quota_svc,
        meta_client=mock_meta,
    )
    stats = await svc.process_pending_events()

    # Quota never re-reserved; only id=2 (PENDING) dispatched; id=1 & id=3 untouched
    mock_quota_svc.plan_and_reserve.assert_not_called()
    mock_outbound_repo.mark_dispatch_started.assert_called_once_with(2)
    mock_meta.send_raw_payload.assert_awaited_once()
    assert stats["recovered"] == 1
    assert stats["ambiguous_partial"] == 1

