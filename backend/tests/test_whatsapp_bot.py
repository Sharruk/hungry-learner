"""
Comprehensive unit and integration test suite for Hungry Learner WhatsApp Feature Module.
Tests:
  - Meta webhook GET verification (hub.challenge, token validation, 403 on mismatch)
  - Meta webhook POST HMAC-SHA256 signature verification (valid, tampered, missing)
  - Bot dialog flow & state transitions (Class -> Resource -> Subject -> Exam/Category -> Delivery)
  - PDF document delivery payload generation
  - Fallback and error handling (unrecognized input, restart action)
  - Session state persistence across consecutive requests
"""

import hashlib
import hmac
import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.config.settings import get_settings
from app.modules.whatsapp.services.security import verify_meta_signature
from app.modules.whatsapp.services.dialog_state import (
    ACTION_BACK,
    ACTION_RESTART,
    BotState,
    PREFIX_CATEGORY,
    PREFIX_CLASS,
    PREFIX_EXAM,
    PREFIX_PAPER,
    PREFIX_RESOURCE,
    PREFIX_SUBJECT,
    RESOURCE_ANSWER_KEY,
    RESOURCE_QUESTION_PAPER,
    RESOURCE_STUDY_MATERIAL,
)
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)
from app.modules.whatsapp.services.bot_engine import WhatsAppBotEngine


# ─────────────────────────────────────────────────────────────────────────────
# 1. Security & Signature Verification Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_signature_verification_success():
    secret = "test-meta-secret-12345"
    payload = b'{"object":"whatsapp_business_account","entry":[]}'
    computed_hash = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    header = f"sha256={computed_hash}"

    assert verify_meta_signature(payload, header, secret) is True


def test_signature_verification_tampered():
    secret = "test-meta-secret-12345"
    payload = b'{"object":"whatsapp_business_account","entry":[]}'
    tampered_payload = b'{"object":"tampered"}'
    computed_hash = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    header = f"sha256={computed_hash}"

    assert verify_meta_signature(tampered_payload, header, secret) is False


def test_signature_verification_missing_header():
    secret = "test-meta-secret-12345"
    payload = b'{"object":"whatsapp_business_account"}'
    assert verify_meta_signature(payload, None, secret) is False
    assert verify_meta_signature(payload, "", secret) is False


def test_signature_verification_fails_closed_when_unconfigured():
    payload = b'{"test":"data"}'
    # Missing/empty app_secret must always fail closed in all environments
    assert verify_meta_signature(payload, None, "") is False
    assert verify_meta_signature(payload, "sha256=abc", "", environment="development") is False


# ─────────────────────────────────────────────────────────────────────────────
# 2. Webhook GET Verification Handshake Endpoint Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_webhook_get_verification_success(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "my-secret-verify-token")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "my-secret-verify-token",
            "hub.challenge": "1158201444",
        },
    )
    assert res.status_code == 200
    assert res.text == "1158201444"


def test_webhook_get_verification_token_mismatch(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "correct-token")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong-token",
            "hub.challenge": "1158201444",
        },
    )
    assert res.status_code == 403
    assert "Verification token mismatch" in res.json()["detail"]


def test_webhook_get_missing_verify_token_fails_closed_in_dev(monkeypatch):
    monkeypatch.setattr(get_settings(), "ENVIRONMENT", "development")
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "",
            "hub.challenge": "1158201444",
        },
    )
    assert res.status_code == 403


def test_webhook_get_verification_invalid_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_VERIFY_TOKEN", "my-token")
    client = TestClient(app)

    res = client.get(
        "/api/v1/whatsapp/webhook",
        params={
            "hub.mode": "unsubscribe",
            "hub.verify_token": "my-token",
            "hub.challenge": "1158201444",
        },
    )
    assert res.status_code == 403


# ─────────────────────────────────────────────────────────────────────────────
# 3. Webhook POST Event Receiver Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_webhook_post_rejects_invalid_signature(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", "super-secret-key")
    client = TestClient(app)

    payload = json.dumps({"object": "whatsapp_business_account", "entry": []}).encode("utf-8")
    headers = {"X-Hub-Signature-256": "sha256=invalidhashvalue000000000000000000000000000"}

    res = client.post("/api/v1/whatsapp/webhook", content=payload, headers=headers)
    assert res.status_code == 401
    assert "Invalid Meta webhook signature" in res.json()["detail"]


@pytest.mark.asyncio
async def test_webhook_post_success_processes_message(monkeypatch):
    secret = "test-app-secret"
    monkeypatch.setattr(get_settings(), "WHATSAPP_APP_SECRET", secret)
    client = TestClient(app)

    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "BIZ_ID",
                "changes": [
                    {
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": [
                                {
                                    "from": "919876543210",
                                    "id": "wamid.12345",
                                    "timestamp": "1710000000",
                                    "type": "text",
                                    "text": {"body": "Hi"},
                                }
                            ],
                        },
                        "field": "messages",
                    }
                ],
            }
        ],
    }
    raw_body = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    with patch(
        "app.modules.whatsapp.services.webhook_service.WhatsAppWebhookService.ingest_payload",
        return_value={"ingested": 1, "duplicates": 0, "malformed_skipped": 0, "statuses_updated": 0, "statuses_staged": 0, "statuses_duplicate": 0},
    ) as mock_ingest:
        res = client.post(
            "/api/v1/whatsapp/webhook",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
        )
        assert res.status_code == 200
        assert res.json()["status"] == "ok"
        assert res.json()["ingested"] == 1
        mock_ingest.assert_called_once_with(payload)


# ─────────────────────────────────────────────────────────────────────────────
# 4. Bot Engine Dialog Flow & State Transitions
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_bot_engine_welcome_message():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()
    mock_client.send_interactive_buttons = AsyncMock()

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client)

    # Mock classes service to return standard 4 classes
    c1 = MagicMock(id=9, subject_count=6)
    c1.name = "Class 9"
    c2 = MagicMock(id=10, subject_count=6)
    c2.name = "Class 10"
    c3 = MagicMock(id=11, subject_count=12)
    c3.name = "Class 11"
    c4 = MagicMock(id=12, subject_count=12)
    c4.name = "Class 12"

    engine._classes_service.list_classes = MagicMock(return_value=MagicMock(
        data=[c1, c2, c3, c4]
    ))

    await engine.handle_incoming(phone_number="919999999999", text_body="Hello")

    # Should send interactive list with classes
    mock_client.send_interactive_list.assert_awaited_once()
    call_args = mock_client.send_interactive_list.call_args[1]
    assert call_args["to"] == "919999999999"
    assert "Hungry Learner" in call_args["header_text"]
    rows = call_args["sections"][0]["rows"]
    assert len(rows) == 4
    assert rows[1]["id"] == "class_10"


@pytest.mark.asyncio
async def test_bot_engine_class_selection_to_resource_type():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_buttons = AsyncMock()

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client)
    c10 = MagicMock(id=10, subject_count=6)
    c10.name = "Class 10"
    engine._classes_service.list_classes = MagicMock(return_value=MagicMock(data=[c10]))

    await engine.handle_incoming(
        phone_number="919999999999",
        interactive_id="class_10",
    )

    # Should send 3 resource type buttons
    mock_client.send_interactive_buttons.assert_awaited_once()
    call_args = mock_client.send_interactive_buttons.call_args[1]
    assert call_args["to"] == "919999999999"
    buttons = call_args["buttons"]
    assert len(buttons) == 3
    assert buttons[0]["id"] == f"{PREFIX_RESOURCE}{RESOURCE_QUESTION_PAPER}"
    assert buttons[1]["id"] == f"{PREFIX_RESOURCE}{RESOURCE_ANSWER_KEY}"
    assert buttons[2]["id"] == f"{PREFIX_RESOURCE}{RESOURCE_STUDY_MATERIAL}"


@pytest.mark.asyncio
async def test_bot_engine_resource_type_to_subjects():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()

    session_repo = WhatsAppSessionRepository(db=None)
    session = WhatsAppSession(phone_number="919999999999", class_id=10)
    session_repo.save_session(session)

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client, session_repo=session_repo)
    s1 = MagicMock(id=1, is_practical=False)
    s1.name = "Mathematics"
    s2 = MagicMock(id=2, is_practical=True)
    s2.name = "Science"

    engine._subjects_service.list_subjects = MagicMock(return_value=MagicMock(
        data=[s1, s2]
    ))

    await engine.handle_incoming(
        phone_number="919999999999",
        interactive_id=f"{PREFIX_RESOURCE}{RESOURCE_QUESTION_PAPER}",
    )

    mock_client.send_interactive_list.assert_awaited_once()
    call_args = mock_client.send_interactive_list.call_args[1]
    rows = call_args["sections"][0]["rows"]
    assert len(rows) == 2
    assert rows[0]["id"] == "subj_1"
    assert rows[0]["title"] == "Mathematics"


@pytest.mark.asyncio
async def test_bot_engine_subject_to_exams_and_delivery():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()
    mock_client.send_document = AsyncMock()
    mock_client.send_interactive_buttons = AsyncMock()

    session_repo = WhatsAppSessionRepository(db=None)
    session = WhatsAppSession(
        phone_number="919999999999",
        class_id=10,
        resource_type=RESOURCE_QUESTION_PAPER,
    )
    session_repo.save_session(session)

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client, session_repo=session_repo)
    s1 = MagicMock(id=1, is_practical=False)
    s1.name = "Mathematics"
    engine._subjects_service.list_subjects = MagicMock(return_value=MagicMock(data=[s1]))

    # Mock single paper matching Quarterly Exam
    mock_paper = MagicMock(
        id=42,
        title="Class 10 Mathematics Quarterly Exam 2024",
        exam_type="Quarterly Exam",
        year=2024,
        month="September",
        district=None,
        public_url="https://fcxvrsgcvmlowehpilvr.supabase.co/storage/v1/object/public/papers/math_qp.pdf",
        original_filename="Class10_Maths_Quarterly_2024.pdf",
        contributor_name="Ramanathan T",
    )

    engine._papers_service.list_by_subject = MagicMock(return_value=MagicMock(
        data=[mock_paper]
    ))
    engine._papers_service.get_paper = MagicMock(return_value=mock_paper)

    # 1. Subject selected -> sends available exams
    await engine.handle_incoming(
        phone_number="919999999999",
        interactive_id="subj_1",
    )
    mock_client.send_interactive_list.assert_awaited_once()
    call_args = mock_client.send_interactive_list.call_args[1]
    assert call_args["sections"][0]["rows"][0]["id"] == f"{PREFIX_EXAM}Quarterly Exam"

    # 2. Exam selected -> exactly 1 paper exists -> delivers PDF immediately
    await engine.handle_incoming(
        phone_number="919999999999",
        interactive_id=f"{PREFIX_EXAM}Quarterly Exam",
    )
    mock_client.send_document.assert_awaited_once()
    doc_call = mock_client.send_document.call_args[1]
    assert doc_call["to"] == "919999999999"
    assert doc_call["document_url"] == mock_paper.public_url
    assert doc_call["filename"] == "Class10_Maths_Quarterly_2024.pdf"
    assert "Ramanathan T" in doc_call["caption"]


@pytest.mark.asyncio
async def test_bot_engine_handles_study_material_delivery():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()
    mock_client.send_document = AsyncMock()
    mock_client.send_interactive_buttons = AsyncMock()

    session_repo = WhatsAppSessionRepository(db=None)
    session = WhatsAppSession(
        phone_number="919999999999",
        class_id=10,
        resource_type=RESOURCE_STUDY_MATERIAL,
        subject_id=1,
    )
    session_repo.save_session(session)

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client, session_repo=session_repo)

    mock_material = MagicMock(
        id="11111111-2222-3333-4444-555555555555",
        title="Class 10 Science Formula Sheet",
        slug="class-10-science-formula-sheet",
        medium="both",
        author_name="Prof. Sharma",
        contributor_name="Sharruk",
        files=[
            MagicMock(
                file_title="Complete Formula Handbook",
                display_filename="Formula_Handbook.pdf",
                file_type="pdf",
                public_url="https://fcxvrsgcvmlowehpilvr.supabase.co/storage/v1/object/public/study-materials/formula.pdf",
            )
        ],
    )

    engine._materials_service.list_materials = MagicMock(return_value=MagicMock(
        data=[mock_material]
    ))
    engine._materials_service.get_material_by_id = MagicMock(return_value=mock_material)

    # Deliver material
    await engine.handle_incoming(
        phone_number="919999999999",
        interactive_id=f"{PREFIX_CATEGORY}2",
    )

    mock_client.send_document.assert_awaited_once()
    doc_call = mock_client.send_document.call_args[1]
    assert doc_call["filename"] == "Formula_Handbook.pdf"
    assert "Prof. Sharma" in doc_call["caption"]
    assert "Sharruk" in doc_call["caption"]


@pytest.mark.asyncio
async def test_bot_engine_restart_action():
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()
    mock_client.send_text = AsyncMock()

    session_repo = WhatsAppSessionRepository(db=None)
    session = WhatsAppSession(phone_number="919999999999", class_id=12, resource_type="question")
    session_repo.save_session(session)

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client, session_repo=session_repo)
    c12 = MagicMock(id=12, subject_count=6)
    c12.name = "Class 12"
    engine._classes_service.list_classes = MagicMock(return_value=MagicMock(data=[c12]))

    await engine.handle_incoming(phone_number="919999999999", interactive_id=ACTION_RESTART)

    # Session should be reset to INITIAL
    updated = session_repo.get_session("919999999999")
    assert updated.current_state == BotState.AWAITING_CLASS
    assert updated.class_id is None
    assert updated.resource_type is None
