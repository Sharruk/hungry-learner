"""
Phase 5 Tests: Meta WhatsApp Cloud API Outbound Dispatch Integration.
Uses mocked httpx responses only — zero real WhatsApp messages or credentials.
"""

from unittest.mock import AsyncMock, MagicMock
import httpx
import pytest

from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.services.meta_client import MetaDispatchResult, MetaWhatsAppClient
from app.modules.whatsapp.services.outbound_dispatcher import WhatsAppOutboundDispatcher
from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService


@pytest.fixture(autouse=True)
def _enable_whatsapp_for_phase5_tests(monkeypatch):
    from app.config.settings import get_settings
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)


def _mock_http_response(status_code: int, json_body=None, text_body: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text_body
    if isinstance(json_body, Exception):
        resp.json.side_effect = json_body
    else:
        resp.json.return_value = json_body
    return resp


def _make_client(mock_http_client, phone_id="1234567890", token="EAAG_TEST_SECRET_TOKEN_XYZ", version="v21.0"):
    return MetaWhatsAppClient(
        phone_number_id=phone_id,
        access_token=token,
        api_version=version,
        http_client=mock_http_client,
    )


# ─────────────────────────────────────────────────────────────────────────────
# 1. Successful Dispatch for All 4 Message Types
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,payload_fn",
    [
        ("text", lambda c: c.send_text("919876543210", "Hello")),
        ("button", lambda c: c.send_interactive_buttons("919876543210", "Pick", [{"id": "b1", "title": "B1"}])),
        ("list", lambda c: c.send_interactive_list("919876543210", "Pick", "Menu", [{"title": "S", "rows": [{"id": "r1", "title": "R1"}]}])),
        ("document", lambda c: c.send_document("919876543210", "https://example.supabase.co/papers/1.pdf", "1.pdf", "Caption")),
    ],
)
async def test_successful_dispatch_all_message_types(kind, payload_fn):
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(200, {"messaging_product": "whatsapp", "messages": [{"id": f"wamid.{kind}.1"}]})
    )
    client = _make_client(http_client)
    res = await payload_fn(client)

    assert res["messages"][0]["id"] == f"wamid.{kind}.1"
    http_client.post.assert_awaited_once()
    call_url = http_client.post.call_args[0][0]
    assert call_url == "https://graph.facebook.com/v21.0/1234567890/messages"


# ─────────────────────────────────────────────────────────────────────────────
# 2. Credential Validation & Token Redaction
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phone_id,token,version",
    [
        ("", "EAAG_VALID_TOKEN_12345", "v21.0"),
        ("1234567890", "", "v21.0"),
        ("1234 567", "EAAG_VALID_TOKEN_12345", "v21.0"),
        ("1234567890", "short", "v21.0"),
        ("1234567890", "EAAG_VALID_TOKEN_12345", "21.0"),
        ("1234567890", "EAAG_VALID_TOKEN_12345", "v"),
        ("1234567890", "EAAG_VALID_TOKEN_12345", "vabc"),
        ("1234567890", "EAAG_VALID_TOKEN_12345", "v21"),
        ("1234567890", "EAAG_VALID_TOKEN_12345", ""),
    ],
)
async def test_missing_or_invalid_credentials_fail_closed(phone_id, token, version):
    http_client = MagicMock()
    http_client.post = AsyncMock()
    client = _make_client(http_client, phone_id=phone_id, token=token, version=version)

    res = await client.send_raw_payload({"type": "text", "to": "9198"})
    assert res.status == "REJECTED"
    assert res.error_detail is not None
    http_client.post.assert_not_called()


@pytest.mark.asyncio
async def test_access_token_recursively_redacted_from_api_response_errors_and_logs(caplog):
    import json
    secret_token = "EAAG_SUPER_SECRET_TOKEN_DO_NOT_LEAK"
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(
            401,
            {
                "top_level": f"Failed auth with {secret_token}",
                "error": {
                    "code": 190,
                    "message": f"Invalid OAuth access token {secret_token}",
                    "nested_dict": {"bearer": f"Bearer {secret_token}"},
                    "nested_list": ["first", f"leak={secret_token}", {"deep": secret_token}],
                },
            },
        )
    )
    client = _make_client(http_client, token=secret_token)
    with caplog.at_level("ERROR"):
        res = await client.send_raw_payload({"type": "text", "to": "9198"})

    assert res.status == "REJECTED"
    assert res.api_response is not None
    serialized_api_resp = json.dumps(res.api_response)
    assert secret_token not in serialized_api_resp
    assert "[REDACTED]" in res.api_response["top_level"]
    assert "[REDACTED]" in res.api_response["error"]["nested_dict"]["bearer"]
    assert "[REDACTED]" in res.api_response["error"]["nested_list"][1]
    assert "[REDACTED]" in res.api_response["error"]["nested_list"][2]["deep"]
    # Non-sensitive diagnostic code preserved
    assert res.api_response["error"]["code"] == 190
    assert secret_token not in (res.error_detail or "")
    assert "[REDACTED]" in (res.error_detail or "")
    assert secret_token not in caplog.text


# ─────────────────────────────────────────────────────────────────────────────
# 3. HTTP Errors (4xx vs 5xx), Timeouts, Malformed JSON, Missing WAMID & Invalid 200
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 401, 403, 429])
async def test_meta_http_4xx_error_codes_return_rejected(code):
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(code, {"error": {"code": code, "message": f"Error {code}"}})
    )
    client = _make_client(http_client)
    res = await client.send_raw_payload({"type": "text", "to": "9198"})
    assert res.status == "REJECTED"
    assert res.status_code == code


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [500, 502, 503, 504])
async def test_meta_http_5xx_error_codes_return_ambiguous_and_persist_ambiguous(code):
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(code, {"error": {"code": code, "message": f"Server error {code}"}})
    )
    client = _make_client(http_client)
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = True

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, client)
    persisted = await dispatcher.dispatch_row({"id": 500 + code, "dispatch_status": "PENDING", "payload": {"type": "text"}})

    assert persisted == "AMBIGUOUS"
    mock_outbound_repo.mark_ambiguous.assert_called_once()
    mock_outbound_repo.mark_failed_rejected.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("exc", [httpx.ConnectTimeout("connect timeout"), httpx.ReadTimeout("read timeout")])
async def test_timeouts_return_ambiguous_timeout(exc):
    http_client = MagicMock()
    http_client.post = AsyncMock(side_effect=exc)
    client = _make_client(http_client)
    res = await client.send_raw_payload({"type": "document", "to": "9198"})
    assert res.status == "AMBIGUOUS_TIMEOUT"


@pytest.mark.asyncio
async def test_http_200_malformed_json_returns_ambiguous():
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(200, ValueError("invalid json"), text_body="not-json")
    )
    client = _make_client(http_client)
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = True

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, client)
    persisted = await dispatcher.dispatch_row({"id": 201, "dispatch_status": "PENDING", "payload": {"type": "text"}})
    assert persisted == "AMBIGUOUS"
    mock_outbound_repo.mark_ambiguous.assert_called_once()


@pytest.mark.asyncio
async def test_http_200_missing_wamid_returns_ambiguous():
    http_client = MagicMock()
    http_client.post = AsyncMock(
        return_value=_mock_http_response(200, {"messaging_product": "whatsapp", "messages": []})
    )
    client = _make_client(http_client)
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = True

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, client)
    persisted = await dispatcher.dispatch_row({"id": 202, "dispatch_status": "PENDING", "payload": {"type": "text"}})
    assert persisted == "AMBIGUOUS"
    mock_outbound_repo.mark_ambiguous.assert_called_once()


@pytest.mark.asyncio
async def test_http_200_invalid_structure_returns_ambiguous():
    http_client = MagicMock()
    http_client.post = AsyncMock(return_value=_mock_http_response(200, ["unexpected", "list"]))
    client = _make_client(http_client)
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = True

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, client)
    persisted = await dispatcher.dispatch_row({"id": 203, "dispatch_status": "PENDING", "payload": {"type": "text"}})
    assert persisted == "AMBIGUOUS"
    mock_outbound_repo.mark_ambiguous.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# 4. OutboundDispatcher State Machine, Duplicate Prevention, Ordering & Recovery
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_dispatcher_prevents_duplicate_dispatch_when_already_claimed():
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = False
    mock_meta = MagicMock()
    mock_meta.send_raw_payload = AsyncMock()

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, mock_meta)
    res = await dispatcher.dispatch_row({"id": 1, "dispatch_status": "PENDING", "payload": {}})

    assert res == "SKIPPED"
    mock_meta.send_raw_payload.assert_not_called()


@pytest.mark.asyncio
async def test_dispatcher_records_ambiguous_and_rejected_without_retry():
    mock_outbound_repo = MagicMock()
    mock_outbound_repo.mark_dispatch_started.return_value = True
    mock_meta = MagicMock()
    mock_meta.send_raw_payload = AsyncMock(
        side_effect=[
            MetaDispatchResult(status="AMBIGUOUS_TIMEOUT", error_detail="ReadTimeout"),
            MetaDispatchResult(status="REJECTED", status_code=429, api_response={"err": 429}, error_detail="Rate limit"),
        ]
    )

    dispatcher = WhatsAppOutboundDispatcher(mock_outbound_repo, mock_meta)
    r1 = await dispatcher.dispatch_row({"id": 10, "dispatch_status": "PENDING", "payload": {}})
    r2 = await dispatcher.dispatch_row({"id": 11, "dispatch_status": "PENDING", "payload": {}})

    assert r1 == "AMBIGUOUS"
    mock_outbound_repo.mark_ambiguous.assert_called_once_with(outbound_id=10, error_detail="ReadTimeout")
    assert r2 == "FAILED_REJECTED"
    mock_outbound_repo.mark_failed_rejected.assert_called_once()


@pytest.mark.asyncio
async def test_warning_failure_does_not_mark_pdf_delivered_and_recovery_skips_quota():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()
    mock_quota_svc = MagicMock()

    # Recovery of QUOTA_RESERVED event with 2 PENDING rows: Warning (seq=1) fails 401, PDF (seq=2) accepted
    mock_event_repo.claim_pending_events.return_value = [
        {"message_id": "wamid.in.rec5", "phone_number": "9198", "status": "QUOTA_RESERVED", "raw_payload": {}}
    ]
    mock_outbound_repo.get_messages_for_inbound.side_effect = [
        [
            {"id": 1, "message_kind": "WARNING", "sequence_order": 1, "dispatch_status": "PENDING", "payload": {"type": "text"}},
            {"id": 2, "message_kind": "PDF_DOCUMENT", "sequence_order": 2, "dispatch_status": "PENDING", "payload": {"type": "document"}},
        ],
        [
            {"id": 1, "message_kind": "WARNING", "sequence_order": 1, "dispatch_status": "FAILED_REJECTED"},
            {"id": 2, "message_kind": "PDF_DOCUMENT", "sequence_order": 2, "dispatch_status": "META_ACCEPTED"},
        ],
    ]
    mock_outbound_repo.mark_dispatch_started.return_value = True
    mock_outbound_repo.mark_meta_accepted_and_reconcile.return_value = "META_ACCEPTED"

    mock_meta = MagicMock()
    mock_meta.send_raw_payload = AsyncMock(
        side_effect=[
            MetaDispatchResult(status="REJECTED", status_code=400, error_detail="Bad request"),
            MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.out.pdf2", status_code=200, api_response={}),
        ]
    )

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        quota_service=mock_quota_svc,
        meta_client=mock_meta,
    )
    stats = await svc.process_pending_events()

    # Recovery must NEVER re-reserve quota
    mock_quota_svc.plan_and_reserve.assert_not_called()
    assert stats["recovered"] == 1
    assert mock_meta.send_raw_payload.await_count == 2
    # Warning marked FAILED_REJECTED; PDF marked META_ACCEPTED (never DELIVERED before statuses[] webhook)
    mock_outbound_repo.mark_failed_rejected.assert_called_once()
    mock_outbound_repo.mark_meta_accepted_and_reconcile.assert_called_once_with(
        outbound_id=2,
        outbound_wamid="wamid.out.pdf2",
        api_response={},
    )
