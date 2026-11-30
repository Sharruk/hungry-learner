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


def test_internal_process_pending_targeted_message_id_and_blank_rejected(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_CRON_SECRET", "cron-secret-123")
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)

        # Unauthenticated still fails closed even with message_id
        res_unauth = client.post("/api/v1/whatsapp/internal/process-pending?message_id=wamid.target.1")
        assert res_unauth.status_code == 401

        # Blank whitespace message_id rejected with 422
        res_blank = client.post(
            "/api/v1/whatsapp/internal/process-pending?message_id=%20%20%20",
            headers={"X-Cron-Secret": "cron-secret-123"},
        )
        assert res_blank.status_code == 422

        with patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.process_pending_events",
            return_value={"claimed": 1, "completed": 1, "recovered": 0, "failed_pre_dispatch": 0, "ambiguous_partial": 0},
        ) as mock_proc:
            res_ok = client.post(
                "/api/v1/whatsapp/internal/process-pending?message_id=wamid.target.1",
                headers={"X-Cron-Secret": "cron-secret-123"},
            )
            assert res_ok.status_code == 200
            mock_proc.assert_called_once_with(limit=20, message_id="wamid.target.1")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_service_process_pending_forwards_message_id_and_rejects_blank(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_event_repo.claim_pending_events.return_value = []

    svc = WhatsAppWebhookService(mock_db, event_repo=mock_event_repo)
    res = await svc.process_pending_events(limit=5, message_id="  wamid.only.1  ")
    assert res["claimed"] == 0
    mock_event_repo.claim_pending_events.assert_called_once_with(
        limit=5,
        lease_seconds=60,
        message_id="wamid.only.1",
    )

    with pytest.raises(ValueError, match="message_id must not be blank"):
        await svc.process_pending_events(message_id="   ")


# ─────────────────────────────────────────────────────────────────────────────
# 4. Immediate Event-Driven Webhook Processing & PDF URL Guard Tests
# ─────────────────────────────────────────────────────────────────────────────


def test_webhook_post_immediate_processing_when_enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)

    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
        payload = _sample_text_payload("wamid.imm.1")
        raw_body = json.dumps(payload).encode("utf-8")

        with patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.ingest_payload",
            return_value={"ingested": 1, "duplicates": 0, "malformed_skipped": 0, "statuses_updated": 0, "statuses_staged": 0, "statuses_duplicate": 0},
        ), patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.process_pending_events",
            new_callable=AsyncMock,
            return_value={"claimed": 1, "completed": 1, "recovered": 0, "failed_pre_dispatch": 0, "ambiguous_partial": 0},
        ) as mock_proc:
            res = client.post(
                "/api/v1/whatsapp/webhook",
                content=raw_body,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
            )
            assert res.status_code == 200
            assert res.json()["ingested"] == 1
            mock_proc.assert_awaited_once_with(limit=1, message_id="wamid.imm.1")
    finally:
        app.dependency_overrides.clear()


def test_webhook_post_skips_immediate_processing_when_disabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", False)

    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
        payload = _sample_text_payload("wamid.dis.1")
        raw_body = json.dumps(payload).encode("utf-8")

        with patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.ingest_payload",
            return_value={"ingested": 1, "duplicates": 0, "malformed_skipped": 0, "statuses_updated": 0, "statuses_staged": 0, "statuses_duplicate": 0},
        ), patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.process_pending_events",
            new_callable=AsyncMock,
        ) as mock_proc:
            res = client.post(
                "/api/v1/whatsapp/webhook",
                content=raw_body,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
            )
            assert res.status_code == 200
            mock_proc.assert_not_awaited()
    finally:
        app.dependency_overrides.clear()


def test_webhook_post_multiple_inbound_messages_and_failure_returns_200(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "dev-test-secret")
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)

    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    try:
        client = TestClient(app)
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
                                    {"from": "919876543210", "id": "wamid.m1", "timestamp": "1732900000", "type": "text", "text": {"body": "Hi"}},
                                    {"from": "919876543211", "id": "wamid.m2", "timestamp": "1732900001", "type": "text", "text": {"body": "Hello"}},
                                ]
                            },
                        }
                    ],
                }
            ],
        }
        raw_body = json.dumps(payload).encode("utf-8")

        with patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.ingest_payload",
            return_value={"ingested": 2, "duplicates": 0, "malformed_skipped": 0, "statuses_updated": 0, "statuses_staged": 0, "statuses_duplicate": 0},
        ), patch(
            "app.modules.whatsapp.api.webhook.WhatsAppWebhookService.process_pending_events",
            new_callable=AsyncMock,
            side_effect=[RuntimeError("meta down"), {"claimed": 1, "completed": 1}],
        ) as mock_proc:
            res = client.post(
                "/api/v1/whatsapp/webhook",
                content=raw_body,
                headers={"Content-Type": "application/json", "X-Hub-Signature-256": _sign_body(raw_body)},
            )
            # Durable ingest succeeded -> HTTP 200 even if immediate processing failed for m1
            assert res.status_code == 200
            assert res.json()["ingested"] == 2
            assert mock_proc.await_count == 2
            mock_proc.assert_any_await(limit=1, message_id="wamid.m1")
            mock_proc.assert_any_await(limit=1, message_id="wamid.m2")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_bot_engine_rejects_non_pdf_viewer_or_http_urls_before_send_document():
    from app.modules.whatsapp.repositories.session_repository import WhatsAppSession
    from app.modules.whatsapp.services.bot_engine import WhatsAppBotEngine, _is_valid_pdf_document_url

    assert _is_valid_pdf_document_url("https://xyz.supabase.co/storage/v1/object/public/papers/math.pdf") is True
    assert _is_valid_pdf_document_url("http://xyz.supabase.co/storage/v1/object/public/papers/math.pdf") is False
    assert _is_valid_pdf_document_url("https://drive.google.com/file/d/123/view") is False
    assert _is_valid_pdf_document_url("https://hungrylearner.in/papers/10.html") is False

    mock_db = MagicMock()
    mock_client = AsyncMock()
    mock_papers = MagicMock()
    mock_papers.get_paper.return_value = MagicMock(
        id=1,
        title="Math Paper",
        public_url="https://drive.google.com/file/d/abc/view",
        original_filename="math.pdf",
    )

    engine = WhatsAppBotEngine(mock_db, meta_client=mock_client)
    engine._papers_service = mock_papers

    session = WhatsAppSession(phone_number="919876543210", class_id=10)
    await engine._deliver_single_paper(session, paper_id=1)

    mock_client.send_document.assert_not_awaited()
    mock_client.send_interactive_buttons.assert_awaited_once()


# ── Phase 8.9N.11: probe_pdf_url tests ───────────────────────────────────────

@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_http_scheme():
    """probe_pdf_url must reject plain HTTP URLs immediately without a network call."""
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url
    result = await probe_pdf_url("http://example.com/file.pdf")
    assert result["ok"] is False
    assert "structural" in result["reason"].lower() or "_is_valid_pdf_document_url" in result["reason"]


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_google_drive_viewer():
    """probe_pdf_url must reject Google Drive viewer URLs without a network call."""
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url
    result = await probe_pdf_url("https://drive.google.com/file/d/abc123/view")
    assert result["ok"] is False
    assert result["status_code"] is None  # rejected before network


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_html_path():
    """probe_pdf_url must reject URLs ending in .html without a network call."""
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url
    result = await probe_pdf_url("https://hungrylearner.in/papers/index.html")
    assert result["ok"] is False
    assert result["status_code"] is None


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_loopback_ssrf():
    """probe_pdf_url must reject localhost/loopback URLs as SSRF guard."""
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url
    result = await probe_pdf_url("https://127.0.0.1/secret.pdf")
    assert result["ok"] is False
    assert "ssrf" in result["reason"].lower() or "private" in result["reason"].lower()


def _make_mock_httpx_response(status_code: int, content_type: str, body: bytes):
    """Build a mock httpx.Response for use in probe_pdf_url tests."""
    import httpx
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = status_code
    mock_resp.headers = httpx.Headers({"content-type": content_type})
    mock_resp.content = body
    return mock_resp


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_non_pdf_content_type():
    """probe_pdf_url must reject URLs that return text/html even if structurally valid."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    url = "https://example.supabase.co/storage/v1/object/public/papers/fake.pdf"
    mock_resp = _make_mock_httpx_response(200, "text/html; charset=utf-8", b"<html>Not a PDF</html>")

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=MagicMock(get=AsyncMock(return_value=mock_resp)))
    mock_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", return_value=False),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", return_value=mock_ctx),
    ):
        result = await probe_pdf_url(url)
    assert result["ok"] is False
    assert result["status_code"] == 200
    assert "text/html" in result["reason"]


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_missing_pdf_magic():
    """probe_pdf_url must reject URLs where Content-Type is pdf but bytes don't start with %PDF."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    url = "https://example.supabase.co/storage/v1/object/public/papers/corrupt.pdf"
    mock_resp = _make_mock_httpx_response(200, "application/pdf", b"\x00\x00\x00\x00corrupted")

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=MagicMock(get=AsyncMock(return_value=mock_resp)))
    mock_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", return_value=False),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", return_value=mock_ctx),
    ):
        result = await probe_pdf_url(url)
    assert result["ok"] is False
    assert result["has_pdf_magic"] is False
    assert "%PDF" in result["reason"]


@pytest.mark.asyncio
async def test_probe_pdf_url_accepts_valid_pdf():
    """probe_pdf_url must return ok=True for a URL returning application/pdf with %PDF magic."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    url = "https://example.supabase.co/storage/v1/object/public/papers/real.pdf"
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"
    mock_resp = _make_mock_httpx_response(200, "application/pdf", pdf_bytes)

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=MagicMock(get=AsyncMock(return_value=mock_resp)))
    mock_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", return_value=False),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", return_value=mock_ctx),
    ):
        result = await probe_pdf_url(url)
    assert result["ok"] is True
    assert result["status_code"] == 200
    assert result["has_pdf_magic"] is True


@pytest.mark.asyncio
async def test_probe_pdf_url_rejects_non_200_status():
    """probe_pdf_url must reject URLs returning 404."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    url = "https://example.supabase.co/storage/v1/object/public/papers/missing.pdf"
    mock_resp = _make_mock_httpx_response(404, "text/plain", b"Not Found")

    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=MagicMock(get=AsyncMock(return_value=mock_resp)))
    mock_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", return_value=False),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", return_value=mock_ctx),
    ):
        result = await probe_pdf_url(url)
    assert result["ok"] is False
    assert result["status_code"] == 404
    assert "404" in result["reason"]


@pytest.mark.asyncio
async def test_probe_pdf_url_handles_timeout_gracefully():
    """probe_pdf_url must return ok=False gracefully on timeout without raising."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    url = "https://example.supabase.co/storage/v1/object/public/papers/slow.pdf"

    async def _timeout_get(*args, **kwargs):
        raise httpx.ReadTimeout("timed out", request=None)

    mock_inner = MagicMock()
    mock_inner.get = _timeout_get
    mock_ctx = AsyncMock()
    mock_ctx.__aenter__ = AsyncMock(return_value=mock_inner)
    mock_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", return_value=False),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", return_value=mock_ctx),
    ):
        result = await probe_pdf_url(url)
    assert result["ok"] is False
    assert "timeout" in result["reason"].lower() or "ReadTimeout" in result["reason"]


@pytest.mark.asyncio
async def test_probe_pdf_url_blocks_ssrf_via_redirect():
    """probe_pdf_url must block redirects targeting private/loopback hosts via async request hook."""
    import httpx
    from app.modules.whatsapp.services.bot_engine import probe_pdf_url

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.org":
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/internal.pdf"})
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4")

    transport = httpx.MockTransport(_handler)
    real_async_client = httpx.AsyncClient

    def _client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    def _mock_private(host: str) -> bool:
        return host == "127.0.0.1"

    with (
        patch("app.modules.whatsapp.services.bot_engine._is_private_host", side_effect=_mock_private),
        patch("app.modules.whatsapp.services.bot_engine.httpx.AsyncClient", side_effect=_client_factory),
    ):
        result = await probe_pdf_url("https://public.example.org/paper.pdf")
    assert result["ok"] is False
    assert "ssrf via redirect blocked" in result["reason"].lower()
