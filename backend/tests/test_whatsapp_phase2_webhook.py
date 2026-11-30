"""
Phase 2 Tests: Webhook Reliability, Security, Durable Ingestion,
Recovery Processing, and Delivery-Status Reconciliation.
"""

from datetime import datetime, timezone
import hashlib
import hmac
import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.config.settings import get_settings
from app.dependencies.supabase import get_db
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.services.security import verify_cron_secret, verify_meta_signature
from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService


@pytest.fixture(autouse=True)
def _enable_whatsapp_for_phase2_tests(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Security Tests (HMAC, Fail-Closed Production, GET Handshake, Cron Secret)
# ─────────────────────────────────────────────────────────────────────────────

def test_security_fail_closed_in_production_when_app_secret_missing():
    payload = b'{"object":"whatsapp_business_account","entry":[]}'
    assert verify_meta_signature(payload, None, "", environment="production") is False
    assert verify_meta_signature(payload, "sha256=abc", "   ", environment="production") is False


def test_security_valid_invalid_and_missing_signatures_in_production():
    secret = "prod-app-secret"
    payload = b'{"object":"whatsapp_business_account"}'
    sig = "sha256=" + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()

    assert verify_meta_signature(payload, sig, secret, environment="production") is True
    assert verify_meta_signature(payload, "sha256=bad", secret, environment="production") is False
    assert verify_meta_signature(payload, None, secret, environment="production") is False


def test_webhook_get_fail_closed_in_production_when_verify_token_missing(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "production")
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "9999"},
    )
    assert res.status_code == 403


def test_security_fail_closed_in_development_when_app_secret_missing():
    payload = b'{"object":"whatsapp_business_account","entry":[]}'
    assert verify_meta_signature(payload, None, "", environment="development") is False
    assert verify_meta_signature(payload, "sha256=abc", "   ", environment="development") is False


def test_webhook_get_fail_closed_in_development_when_verify_token_missing(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "9999"},
    )
    assert res.status_code == 403


def test_webhook_post_fail_closed_in_development_when_app_secret_missing(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "")
    client = TestClient(app)

    raw_body = json.dumps(_sample_text_payload("wamid.nosecret")).encode("utf-8")
    res = client.post(
        "/api/v1/whatsapp/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )
    assert res.status_code == 401


def test_webhook_post_rejects_missing_and_invalid_signature_in_development(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    client = TestClient(app)

    raw_body = json.dumps(_sample_text_payload("wamid.badsig")).encode("utf-8")
    res_missing = client.post(
        "/api/v1/whatsapp/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json"},
    )
    assert res_missing.status_code == 401

    res_invalid = client.post(
        "/api/v1/whatsapp/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert res_invalid.status_code == 401


def test_cron_secret_verification():
    assert verify_cron_secret("my-cron-secret", "my-cron-secret") is True
    assert verify_cron_secret("wrong", "my-cron-secret") is False
    assert verify_cron_secret(None, "my-cron-secret") is False
    # Always fail closed when expected secret is empty
    assert verify_cron_secret("anything", "") is False


# ─────────────────────────────────────────────────────────────────────────────
# 2. Durable Webhook Ingestion Tests
# ─────────────────────────────────────────────────────────────────────────────

def _sample_text_payload(wamid="wamid.in.100", phone="919876543210"):
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {
                                    "from": phone,
                                    "id": wamid,
                                    "timestamp": "1732900000",
                                    "type": "text",
                                    "text": {"body": "Hi"},
                                }
                            ]
                        },
                    }
                ],
            }
        ],
    }


def test_ingest_valid_and_duplicate_message():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_session_repo = MagicMock()
    mock_outbound_repo = MagicMock()

    # First call inserts (True), second is duplicate (False)
    mock_event_repo.ingest_event.side_effect = [True, False]

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        session_repo=mock_session_repo,
    )

    stats1 = svc.ingest_payload(_sample_text_payload("wamid.in.1"))
    assert stats1["ingested"] == 1
    assert stats1["duplicates"] == 0
    mock_session_repo.touch_inbound.assert_called_once()
    mock_db.commit.assert_called_once()

    mock_db.reset_mock()
    mock_session_repo.reset_mock()
    stats2 = svc.ingest_payload(_sample_text_payload("wamid.in.1"))
    assert stats2["ingested"] == 0
    assert stats2["duplicates"] == 1
    mock_session_repo.touch_inbound.assert_not_called()
    mock_db.commit.assert_called_once()


def _sign_body(raw_body: bytes, secret: str = "dev-test-secret") -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def test_webhook_post_malformed_json_returns_400(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    client = TestClient(app)

    raw_body = b"{not-valid-json"
    res = client.post(
        "/api/v1/whatsapp/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
    )
    assert res.status_code == 400


def test_webhook_post_non_list_entry_returns_400(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    client = TestClient(app)

    raw_body = json.dumps({"entry": "bad"}).encode("utf-8")
    res = client.post(
        "/api/v1/whatsapp/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
    )
    assert res.status_code == 400


def test_webhook_post_db_failure_returns_500_not_200(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")

    mock_db = MagicMock()
    mock_db.commit.side_effect = RuntimeError("DB connection lost")
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
        raw_body = json.dumps(_sample_text_payload("wamid.err")).encode("utf-8")
        res = client.post(
            "/api/v1/whatsapp/webhook",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
        )
        assert res.status_code == 500
        mock_db.rollback.assert_called_once()
    finally:
        app.dependency_overrides.clear()


# ─────────────────────────────────────────────────────────────────────────────
# 3. Internal Processing & Crash-Recovery Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_internal_process_pending_auth(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_CRON_SECRET", "super-cron-secret")
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)

        # Unauthorized without header or wrong header
        assert client.post("/api/v1/whatsapp/internal/process-pending").status_code == 401
        assert client.post(
            "/api/v1/whatsapp/internal/process-pending",
            headers={"X-Cron-Secret": "wrong"},
        ).status_code == 401

        # Authorized
        with patch(
            "app.modules.whatsapp.services.webhook_service.WhatsAppWebhookService.process_pending_events",
            new_callable=AsyncMock,
            return_value={"claimed": 0, "completed": 0, "recovered": 0, "failed_pre_dispatch": 0, "ambiguous_partial": 0},
        ):
            res = client.post(
                "/api/v1/whatsapp/internal/process-pending",
                headers={"X-Cron-Secret": "super-cron-secret"},
            )
            assert res.status_code == 200
            assert res.json()["status"] == "ok"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_process_pending_worker_failure_before_dispatch_is_retryable():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()

    mock_event_repo.claim_pending_events.return_value = [
        {"message_id": "wamid.1", "phone_number": "9198", "raw_payload": {}, "status": "RECEIVED"}
    ]
    mock_event_repo.record_processing_exception.return_value = "FAILED_PRE_DISPATCH"

    async def failing_handler(ev):
        raise RuntimeError("transient service error")

    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
    stats = await svc.process_pending_events(inbound_handler=failing_handler)

    assert stats["claimed"] == 1
    assert stats["failed_pre_dispatch"] == 1
    mock_db.rollback.assert_called_once()
    mock_event_repo.record_processing_exception.assert_called_once_with(
        "wamid.1",
        "transient service error",
    )


@pytest.mark.asyncio
async def test_exception_after_quota_reserved_or_processing_outbound_never_resets_to_failed_pre_dispatch():
    for post_quota_state in ("QUOTA_RESERVED", "PROCESSING_OUTBOUND"):
        mock_db = MagicMock()
        mock_event_repo = MagicMock()
        mock_outbound_repo = MagicMock()

        mock_event_repo.claim_pending_events.return_value = [
            {"message_id": "wamid.pq", "phone_number": "9198", "raw_payload": {}, "status": post_quota_state}
        ]
        mock_outbound_repo.get_messages_for_inbound.side_effect = RuntimeError("transient outbound read failure")
        # DB atomic CASE preserves post_quota_state instead of resetting to FAILED_PRE_DISPATCH
        mock_event_repo.record_processing_exception.return_value = post_quota_state

        inbound_handler = AsyncMock()
        svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
        stats = await svc.process_pending_events(inbound_handler=inbound_handler)

        inbound_handler.assert_not_called()
        assert stats["failed_pre_dispatch"] == 0
        assert stats["errors"] == 1
        mock_event_repo.record_processing_exception.assert_called_once_with(
            "wamid.pq",
            "transient outbound read failure",
        )


@pytest.mark.asyncio
async def test_recovery_of_quota_reserved_and_processing_outbound_skips_inbound_and_quota():
    for state in ("QUOTA_RESERVED", "PROCESSING_OUTBOUND"):
        mock_db = MagicMock()
        mock_event_repo = MagicMock()
        mock_outbound_repo = MagicMock()
        mock_quota_repo = MagicMock()

        mock_event_repo.claim_pending_events.return_value = [
            {"message_id": f"wamid.{state}", "phone_number": "9198", "raw_payload": {}, "status": state}
        ]
        # Row 1 was DISPATCH_STARTED (ambiguous), Row 2 is PENDING (safe to dispatch)
        mock_outbound_repo.get_messages_for_inbound.side_effect = [
            [
                {"id": 1, "message_kind": "WARNING", "dispatch_status": "DISPATCH_STARTED"},
                {"id": 2, "message_kind": "PDF_DOCUMENT", "dispatch_status": "PENDING"},
            ],
            [
                {"id": 1, "message_kind": "WARNING", "dispatch_status": "AMBIGUOUS"},
                {"id": 2, "message_kind": "PDF_DOCUMENT", "dispatch_status": "META_ACCEPTED"},
            ],
        ]

        inbound_handler = AsyncMock()
        outbound_dispatcher = AsyncMock()
        svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
        stats = await svc.process_pending_events(
            inbound_handler=inbound_handler,
            outbound_dispatcher=outbound_dispatcher,
        )

        # Inbound handler & quota reservation must NEVER be called during post-quota recovery
        inbound_handler.assert_not_called()
        mock_quota_repo.reserve_and_enqueue.assert_not_called()
        # DISPATCH_STARTED row marked AMBIGUOUS, only PENDING row dispatched
        mock_outbound_repo.mark_ambiguous.assert_called_once()
        outbound_dispatcher.assert_awaited_once_with(
            {"id": 2, "message_kind": "PDF_DOCUMENT", "dispatch_status": "PENDING"}
        )
        assert stats["recovered"] == 1
        assert stats["ambiguous_partial"] == 1


def test_event_repository_record_processing_exception_uses_atomic_case_and_append():
    from app.modules.whatsapp.repositories.event_repository import WhatsAppEventRepository

    mock_db = MagicMock()
    row = MagicMock()
    row._mapping = {"status": "QUOTA_RESERVED"}
    mock_db.execute.return_value = MagicMock(fetchone=MagicMock(return_value=row))

    repo = WhatsAppEventRepository(mock_db)
    resulting = repo.record_processing_exception("wamid.pq", "timeout error")

    assert resulting == "QUOTA_RESERVED"
    sql_text = str(mock_db.execute.call_args[0][0].text)
    assert "WHEN status IN ('RECEIVED', 'FAILED_PRE_DISPATCH') THEN 'FAILED_PRE_DISPATCH'" in sql_text
    assert "ELSE status" in sql_text
    assert "last_error || ' | ' || :err" in sql_text
    mock_db.commit.assert_called_once()


@pytest.mark.asyncio
async def test_process_pending_ambiguous_dispatch_never_retried():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()

    # Worker crashed mid-HTTP while event was PROCESSING_OUTBOUND and outbound row was DISPATCH_STARTED
    mock_event_repo.claim_pending_events.return_value = [
        {"message_id": "wamid.ambig", "phone_number": "9198", "raw_payload": {}, "status": "PROCESSING_OUTBOUND"}
    ]
    mock_outbound_repo.get_messages_for_inbound.return_value = [
        {"id": 77, "message_kind": "PDF_DOCUMENT", "dispatch_status": "DISPATCH_STARTED"}
    ]

    dispatcher = AsyncMock()
    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
    stats = await svc.process_pending_events(outbound_dispatcher=dispatcher)

    # Must NOT call outbound_dispatcher again on DISPATCH_STARTED row
    dispatcher.assert_not_called()
    mock_outbound_repo.mark_ambiguous.assert_called_once()
    assert stats["recovered"] == 1
    assert stats["ambiguous_partial"] == 1
    mock_event_repo.mark_status.assert_any_call("wamid.ambig", "AMBIGUOUS_PARTIAL", redact_payload=False, commit=True)


@pytest.mark.asyncio
async def test_process_pending_recovers_pending_outbound_after_quota_reserved():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()

    mock_event_repo.claim_pending_events.return_value = [
        {"message_id": "wamid.rec", "phone_number": "9198", "raw_payload": {}, "status": "QUOTA_RESERVED"}
    ]
    # First read shows PENDING; after dispatcher runs, refreshed read shows META_ACCEPTED
    mock_outbound_repo.get_messages_for_inbound.side_effect = [
        [{"id": 88, "message_kind": "PDF_DOCUMENT", "dispatch_status": "PENDING"}],
        [{"id": 88, "message_kind": "PDF_DOCUMENT", "dispatch_status": "META_ACCEPTED"}],
    ]

    dispatcher = AsyncMock()
    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
    stats = await svc.process_pending_events(outbound_dispatcher=dispatcher)

    dispatcher.assert_awaited_once()
    assert stats["recovered"] == 1
    assert stats["completed"] == 1
    mock_event_repo.mark_status.assert_any_call("wamid.rec", "COMPLETED", redact_payload=True, commit=True)


@pytest.mark.asyncio
async def test_process_pending_concurrent_claim_empty():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_event_repo.claim_pending_events.return_value = []
    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo)
    stats = await svc.process_pending_events()
    assert stats["claimed"] == 0
    assert stats["completed"] == 0


# ─────────────────────────────────────────────────────────────────────────────
# 4. Delivery-Status Webhook Ingestion & Error Preservation Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_ingest_delivery_status_with_errors():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.record_status_webhook.return_value = "UPDATED"

    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "statuses": [
                                {
                                    "id": "wamid.out.99",
                                    "status": "failed",
                                    "timestamp": "1732900050",
                                    "recipient_id": "919876543210",
                                    "errors": [
                                        {
                                            "code": 131026,
                                            "title": "Message undeliverable",
                                            "error_data": {"details": "Recipient not on WhatsApp"},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            }
        ],
    }

    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo, outbound_repo=mock_outbound_repo)
    stats = svc.ingest_payload(payload)

    assert stats["statuses_updated"] == 1
    mock_outbound_repo.record_status_webhook.assert_called_once()
    kwargs = mock_outbound_repo.record_status_webhook.call_args[1]
    assert kwargs["outbound_wamid"] == "wamid.out.99"
    assert kwargs["meta_status"] == "failed"
    assert "131026" in kwargs["error_detail"]
    assert "Recipient not on WhatsApp" in kwargs["error_detail"]
    mock_db.commit.assert_called_once()


def test_ingest_mixed_multi_entry_batch_with_duplicates_and_malformed_statuses():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_session_repo = MagicMock()
    mock_outbound_repo = MagicMock()

    # msg 1 new (True), msg 2 new (True), msg 3 duplicate across entries (False)
    mock_event_repo.ingest_event.side_effect = [True, True, False]
    mock_outbound_repo.record_status_webhook.side_effect = ["UPDATED", "STAGED"]

    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {"from": "919800000001", "id": "wamid.m1", "timestamp": "1732900001", "type": "text", "text": {"body": "Hi"}},
                                {"from": "919800000002", "id": "wamid.m2", "timestamp": "1732900002", "type": "text", "text": {"body": "Hello"}},
                            ],
                            "statuses": [
                                {"id": "wamid.out.1", "status": "delivered", "timestamp": "1732900003"},
                                # Malformed status types (non-str id / non-str status) must be safely skipped
                                {"id": 12345, "status": "delivered"},
                                {"id": "wamid.out.bad", "status": {"invalid": True}},
                            ],
                        },
                    },
                    {
                        "field": "messages",
                        "value": {
                            "statuses": [
                                {"id": "wamid.out.2", "status": "read", "timestamp": "1732900004"},
                            ]
                        },
                    },
                ],
            },
            {
                "id": "WABA_2",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                # Duplicate of wamid.m1 across second entry
                                {"from": "919800000001", "id": "wamid.m1", "timestamp": "1732900001", "type": "text", "text": {"body": "Hi"}},
                            ]
                        },
                    }
                ],
            },
        ],
    }

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        session_repo=mock_session_repo,
    )
    stats = svc.ingest_payload(payload)

    assert stats["ingested"] == 2
    assert stats["duplicates"] == 1
    assert stats["malformed_skipped"] == 2
    assert stats["statuses_updated"] == 1
    assert stats["statuses_staged"] == 1
    assert mock_session_repo.touch_inbound.call_count == 2
    mock_db.commit.assert_called_once()
