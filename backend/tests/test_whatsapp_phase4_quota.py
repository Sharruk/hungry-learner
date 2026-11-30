"""
Phase 4 Tests: QuotaService, PlannedMessageCollector, Invalid-Input Cooldown,
24-Hour Window, Transactional Session Rollback, and Multi-Message Pipeline Integration.
"""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.config.settings import get_settings
from app.modules.whatsapp.repositories.quota_repository import (
    QuotaReservationResult,
    WhatsAppQuotaRepository,
)
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)
from app.modules.whatsapp.services.bot_engine import WhatsAppBotEngine
from app.modules.whatsapp.services.planned_collector import PlannedMessageCollector
from app.modules.whatsapp.services.quota_service import (
    QuotaConfigurationError,
    WhatsAppQuotaService,
)
from app.modules.whatsapp.services.webhook_service import WhatsAppWebhookService


@pytest.fixture(autouse=True)
def _enable_whatsapp_for_phase4_tests(monkeypatch):
    monkeypatch.setattr(get_settings(), "WHATSAPP_ENABLED", True)


# ─────────────────────────────────────────────────────────────────────────────
# 1. QuotaService Billing Timezone & Planning Tests
# ─────────────────────────────────────────────────────────────────────────────

def test_quota_service_fails_closed_on_missing_or_invalid_timezone(monkeypatch):
    mock_db = MagicMock()
    monkeypatch.setattr(get_settings(), "WHATSAPP_BILLING_TIMEZONE", "")
    svc = WhatsAppQuotaService(mock_db)

    with pytest.raises(QuotaConfigurationError):
        svc.get_waba_timezone()

    svc_bad = WhatsAppQuotaService(mock_db, timezone_name="Invalid/Zone_XYZ")
    with pytest.raises(QuotaConfigurationError):
        svc_bad.get_waba_timezone()


def test_quota_service_resolves_waba_timezone_across_utc_midnight():
    mock_db = MagicMock()
    svc = WhatsAppQuotaService(mock_db, timezone_name="Asia/Kolkata")
    # 2026-11-30 19:00 UTC == 2026-12-01 00:30 IST
    utc_dt = datetime(2026, 11, 30, 19, 0, tzinfo=timezone.utc)
    ym, local_d = svc.get_billing_month_and_date(utc_dt)
    assert ym == "2026-12"
    assert local_d == date(2026, 12, 1)


# ─────────────────────────────────────────────────────────────────────────────
# 2. PlannedMessageCollector & BotEngine Intent Tagging
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_collector_records_bot_engine_messages_and_intents():
    collector = PlannedMessageCollector(inbound_message_id="wamid.in.1")
    mock_db = MagicMock()
    sess_repo = WhatsAppSessionRepository(db=None)
    engine = WhatsAppBotEngine(db=mock_db, meta_client=collector, session_repo=sess_repo, auto_commit_session=False)

    c10 = MagicMock(id=10, subject_count=6)
    c10.name = "Class 10"
    engine._classes_service.list_classes = MagicMock(return_value=MagicMock(data=[c10]))

    # 1. Greeting -> MENU intent
    await engine.handle_incoming("919876543210", text_body="Hi")
    assert len(collector.messages) == 1
    assert collector.messages[0].message_kind == "INTERACTIVE_MENU"
    assert collector.primary_intent == "MENU"

    # 2. Unrecognized text -> INVALID_INPUT intent
    collector2 = PlannedMessageCollector(inbound_message_id="wamid.in.2")
    engine2 = WhatsAppBotEngine(db=mock_db, meta_client=collector2, session_repo=sess_repo, auto_commit_session=False)
    await engine2.handle_incoming("919876543210", text_body="random gibberish")
    assert len(collector2.messages) == 1
    assert collector2.primary_intent == "INVALID_INPUT"


# ─────────────────────────────────────────────────────────────────────────────
# 3. Invalid-Input Cooldown vs Legitimate Navigation & Rollback on Drop
# ─────────────────────────────────────────────────────────────────────────────

def test_invalid_input_cooldown_drops_within_10s_and_rolls_back():
    now = datetime.now(timezone.utc)
    today = date(2026, 11, 29)

    ev_row = MagicMock()
    ev_row._mapping = {"status": "RECEIVED"}
    sess_row = MagicMock()
    sess_row._mapping = {
        "last_inbound_at": now - timedelta(seconds=1),
        "last_warned_month": None,
        "daily_outbound_count": 2,
        "daily_count_date": today,
        "last_invalid_reply_at": now - timedelta(seconds=5),  # Within 10s cooldown
    }

    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=ev_row)),
        MagicMock(),
        MagicMock(scalar=MagicMock(return_value=10)),
        MagicMock(fetchone=MagicMock(return_value=sess_row)),
        MagicMock(),  # _mark_dropped UPDATE
    ]

    svc = WhatsAppQuotaService(mock_db, timezone_name="Asia/Kolkata")
    collector = PlannedMessageCollector("wamid.inv.1")
    collector.set_intent("INVALID_INPUT")
    import asyncio
    asyncio.run(collector.send_text("919876543210", "Invalid"))

    res = svc.plan_and_reserve(
        inbound_message_id="wamid.inv.1",
        phone_number="919876543210",
        collected_messages=collector.messages,
        now=now,
    )
    assert res.outcome == "DROPPED_COOLDOWN"
    # Verify rollback cleared any uncommitted BotEngine navigation changes
    mock_db.rollback.assert_called_once()


def test_legitimate_menu_not_blocked_by_invalid_input_cooldown():
    now = datetime.now(timezone.utc)
    today = date(2026, 11, 29)

    ev_row = MagicMock()
    ev_row._mapping = {"status": "RECEIVED"}
    sess_row = MagicMock()
    sess_row._mapping = {
        "last_inbound_at": now - timedelta(seconds=1),
        "last_warned_month": None,
        "daily_outbound_count": 2,
        "daily_count_date": today,
        "last_invalid_reply_at": now - timedelta(seconds=3),  # Recent invalid reply
    }

    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=ev_row)),
        MagicMock(),
        MagicMock(scalar=MagicMock(return_value=10)),
        MagicMock(fetchone=MagicMock(return_value=sess_row)),
        MagicMock(),  # UPDATE monthly
        MagicMock(),  # UPDATE session
        MagicMock(),  # INSERT outbound
        MagicMock(),  # UPDATE event -> QUOTA_RESERVED
    ]

    svc = WhatsAppQuotaService(mock_db, timezone_name="Asia/Kolkata")
    collector = PlannedMessageCollector("wamid.menu.1")
    import asyncio
    asyncio.run(collector.send_interactive_buttons("919876543210", "Choose", [{"id": "a", "title": "A"}]))

    res = svc.plan_and_reserve(
        inbound_message_id="wamid.menu.1",
        phone_number="919876543210",
        collected_messages=collector.messages,
        now=now,
    )
    assert res.outcome == "ALLOW_MENU"
    assert res.slots_reserved == 1


# ─────────────────────────────────────────────────────────────────────────────
# 4. End-to-End Durable Phase 4 Pipeline in WebhookService
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_webhook_service_phase4_pipeline_warning_and_pdf_ordered_dispatch():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()
    mock_session_repo = WhatsAppSessionRepository(db=None)
    mock_quota_svc = MagicMock()

    # Student already at exam selection -> requests paper -> triggers 2-message Warning + PDF
    sess = WhatsAppSession(
        phone_number="919876543210",
        current_state="AWAITING_EXAM_OR_CATEGORY",
        class_id=10,
        resource_type="question",
        subject_id=1,
    )
    mock_session_repo.save_session(sess)

    mock_event_repo.claim_pending_events.return_value = [
        {
            "message_id": "wamid.in.pdf",
            "phone_number": "919876543210",
            "status": "RECEIVED",
            "raw_payload": {
                "from": "919876543210",
                "id": "wamid.in.pdf",
                "type": "interactive",
                "interactive": {"type": "list_reply", "list_reply": {"id": "exam_Quarterly", "title": "Quarterly"}},
            },
        }
    ]
    mock_quota_svc.plan_and_reserve.return_value = QuotaReservationResult(
        outcome="ALLOW_WARNING_AND_PDF",
        slots_reserved=2,
        monthly_used_after=852,
        daily_used_after=2,
    )
    mock_outbound_repo.get_messages_for_inbound.return_value = [
        {"id": 101, "message_kind": "WARNING", "sequence_order": 1, "dispatch_status": "PENDING", "payload": {"type": "text"}},
        {"id": 102, "message_kind": "PDF_DOCUMENT", "sequence_order": 2, "dispatch_status": "PENDING", "payload": {"type": "document"}},
    ]
    mock_outbound_repo.mark_dispatch_started.return_value = True

    from app.modules.whatsapp.services.meta_client import MetaDispatchResult

    mock_meta_client = MagicMock()
    mock_meta_client.send_raw_payload = AsyncMock(
        side_effect=[
            MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.mock.101", status_code=200, api_response={}),
            MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.mock.102", status_code=200, api_response={}),
        ]
    )

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        session_repo=mock_session_repo,
        quota_service=mock_quota_svc,
        meta_client=mock_meta_client,
    )

    # Mock paper lookup on BotEngine via PapersService
    from unittest.mock import patch
    mock_paper = MagicMock(
        id=42,
        title="Class 10 Maths Quarterly 2024",
        exam_type="Quarterly",
        year=2024,
        month=None,
        district=None,
        public_url="https://example.supabase.co/papers/42.pdf",
        original_filename="Maths_Q_2024.pdf",
        contributor_name="Sharruk",
        class_name="Class 10",
    )
    with patch("app.services.papers_service.PapersService.list_by_subject", return_value=MagicMock(data=[mock_paper])), \
         patch("app.services.papers_service.PapersService.get_paper", return_value=mock_paper):
        stats = await svc.process_pending_events()

    assert stats["completed"] == 1
    assert mock_outbound_repo.mark_dispatch_started.call_count == 2
    assert mock_outbound_repo.mark_meta_accepted_and_reconcile.call_count == 2
    mock_event_repo.mark_status.assert_any_call("wamid.in.pdf", "COMPLETED", redact_payload=True, commit=True)


@pytest.mark.asyncio
async def test_webhook_service_phase4_hard_stop_at_950_drops_cleanly():
    mock_db = MagicMock()
    mock_event_repo = MagicMock()
    mock_outbound_repo = MagicMock()
    mock_session_repo = WhatsAppSessionRepository(db=None)
    mock_quota_svc = MagicMock()

    mock_event_repo.claim_pending_events.return_value = [
        {
            "message_id": "wamid.in.950",
            "phone_number": "919876543210",
            "status": "RECEIVED",
            "raw_payload": {"from": "919876543210", "id": "wamid.in.950", "type": "text", "text": {"body": "Hi"}},
        }
    ]
    mock_quota_svc.plan_and_reserve.return_value = QuotaReservationResult(
        outcome="DROPPED_QUOTA",
        slots_reserved=0,
        monthly_used_after=950,
    )

    from app.modules.whatsapp.services.meta_client import MetaDispatchResult

    mock_meta_client = MagicMock()
    mock_meta_client.send_raw_payload = AsyncMock(
        side_effect=[
            MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.mock.101", status_code=200, api_response={}),
            MetaDispatchResult(status="ACCEPTED", outbound_wamid="wamid.mock.102", status_code=200, api_response={}),
        ]
    )

    svc = WhatsAppWebhookService(
        mock_db,
        event_repo=mock_event_repo,
        outbound_repo=mock_outbound_repo,
        session_repo=mock_session_repo,
        quota_service=mock_quota_svc,
        meta_client=mock_meta_client,
    )
    c10 = MagicMock(id=10, subject_count=6)
    c10.name = "Class 10"
    from unittest.mock import patch
    with patch("app.services.classes_service.ClassesService.list_classes", return_value=MagicMock(data=[c10])):
        stats = await svc.process_pending_events()

    assert stats["dropped"] == 1
    assert stats["completed"] == 0
    mock_outbound_repo.mark_dispatch_started.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# 5. Multi-Message Collection, Daily Boundaries (18/19/20), Monthly (849-950),
#    and Transactional Rollback Integrity Tests (Mocked SQLAlchemy Session)
# ─────────────────────────────────────────────────────────────────────────────

def _make_mock_db_for_quota(
    *,
    monthly_used: int,
    daily_count: int,
    already_warned: bool,
    now: datetime,
    today: date,
):
    ev_row = MagicMock()
    ev_row._mapping = {"status": "RECEIVED"}
    sess_row = MagicMock()
    sess_row._mapping = {
        "last_inbound_at": now - timedelta(seconds=5),
        "last_warned_month": "2026-11" if already_warned else None,
        "daily_outbound_count": daily_count,
        "daily_count_date": today,
        "last_invalid_reply_at": None,
    }
    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=ev_row)),       # SELECT event
        MagicMock(),                                             # INSERT monthly ON CONFLICT
        MagicMock(scalar=MagicMock(return_value=monthly_used)),  # SELECT monthly FOR UPDATE
        MagicMock(fetchone=MagicMock(return_value=sess_row)),    # SELECT session FOR UPDATE
        MagicMock(),  # UPDATE monthly / OR _mark_dropped
        MagicMock(),  # UPDATE session
        MagicMock(),  # INSERT outbound #1
        MagicMock(),  # INSERT outbound #2
        MagicMock(),  # INSERT outbound #3
        MagicMock(),  # UPDATE event -> QUOTA_RESERVED
    ]
    return mock_db


@pytest.mark.asyncio
async def test_multi_message_collection_preserves_all_messages_and_rejects_unsupported():
    now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)

    # 2 collected messages (TEXT + PDF) at usage 850 (unwarned) -> 1 warning + 2 collected = 3 slots
    mock_db = _make_mock_db_for_quota(monthly_used=850, daily_count=0, already_warned=False, now=now, today=today)
    svc = WhatsAppQuotaService(mock_db, timezone_name="UTC")

    collector = PlannedMessageCollector("wamid.multi.1")
    await collector.send_text("919876543210", "Preparing your PDF...")
    await collector.send_document("919876543210", "https://example.com/1.pdf", "1.pdf", "Caption")

    res = svc.plan_and_reserve(
        inbound_message_id="wamid.multi.1",
        phone_number="919876543210",
        collected_messages=collector.messages,
        now=now,
    )
    assert res.outcome == "ALLOW_WARNING_AND_PDF"
    assert res.slots_reserved == 3
    assert res.monthly_used_after == 853

    # Verify all 3 outbound INSERTs ran in sequence_order 1, 2, 3
    insert_calls = [
        c for c in mock_db.execute.call_args_list
        if "INSERT INTO whatsapp_outbound_messages" in str(c[0][0].text)
    ]
    assert len(insert_calls) == 3
    assert [c[0][1]["kind"] for c in insert_calls] == ["WARNING", "TEXT", "PDF_DOCUMENT"]
    assert [c[0][1]["seq"] for c in insert_calls] == [1, 2, 3]

    # Unsupported combination: PDF_DELIVERY + INVALID_INPUT must raise ValueError
    bad_collector = PlannedMessageCollector("wamid.bad")
    bad_collector.set_intent("INVALID_INPUT")
    await bad_collector.send_text("919876543210", "Invalid")
    await bad_collector.send_document("919876543210", "https://example.com/1.pdf", "1.pdf")
    with pytest.raises(ValueError, match="Unsupported collected message combination"):
        svc.plan_and_reserve(
            inbound_message_id="wamid.bad",
            phone_number="919876543210",
            collected_messages=bad_collector.messages,
            now=now,
        )


@pytest.mark.parametrize(
    "daily_count,already_warned,expected_outcome,expected_slots,expected_daily",
    [
        (18, False, "ALLOW_WARNING_AND_PDF", 2, 20),  # Case A: 18 + 2 = 20 allowed
        (19, False, "DROPPED_DAILY_LIMIT", 0, 19),    # Case B: 19 + 2 > 20 dropped cleanly
        (20, True,  "DROPPED_DAILY_LIMIT", 0, 20),    # Case C: 20 + 1 > 20 dropped cleanly
        (19, True,  "ALLOW_PDF_ONLY", 1, 20),         # Case D: 19 + 1 = 20 allowed
    ],
)
@pytest.mark.asyncio
async def test_daily_limit_multi_message_boundaries(
    daily_count, already_warned, expected_outcome, expected_slots, expected_daily
):
    now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)
    mock_db = _make_mock_db_for_quota(
        monthly_used=860,
        daily_count=daily_count,
        already_warned=already_warned,
        now=now,
        today=today,
    )
    svc = WhatsAppQuotaService(mock_db, timezone_name="UTC")
    collector = PlannedMessageCollector("wamid.daily")
    await collector.send_document("919876543210", "https://example.com/1.pdf", "1.pdf")

    res = svc.plan_and_reserve(
        inbound_message_id="wamid.daily",
        phone_number="919876543210",
        collected_messages=collector.messages,
        now=now,
    )
    assert res.outcome == expected_outcome
    assert res.slots_reserved == expected_slots
    assert res.daily_used_after == expected_daily

    if expected_outcome == "DROPPED_DAILY_LIMIT":
        # Transactional integrity: rollback called & ZERO writes to usage, session, or outbound
        mock_db.rollback.assert_called_once()
        executed_sqls = [str(c[0][0].text) for c in mock_db.execute.call_args_list]
        assert not any("UPDATE whatsapp_monthly_usage" in s for s in executed_sqls)
        assert not any("UPDATE whatsapp_sessions" in s for s in executed_sqls)
        assert not any("INSERT INTO whatsapp_outbound_messages" in s for s in executed_sqls)


@pytest.mark.parametrize(
    "monthly_used,already_warned,expected_outcome,expected_slots",
    [
        (849, False, "ALLOW_PDF_ONLY", 1),
        (850, False, "ALLOW_WARNING_AND_PDF", 2),
        (948, False, "ALLOW_WARNING_AND_PDF", 2),
        (948, True,  "ALLOW_PDF_ONLY", 1),
        (949, False, "ALLOW_FINAL_WARNING_ONLY", 1),
        (949, True,  "DROPPED_QUOTA", 0),
        (950, False, "DROPPED_QUOTA", 0),
    ],
)
@pytest.mark.asyncio
async def test_monthly_boundaries_via_quota_service(monthly_used, already_warned, expected_outcome, expected_slots):
    now = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)
    mock_db = _make_mock_db_for_quota(
        monthly_used=monthly_used,
        daily_count=0,
        already_warned=already_warned,
        now=now,
        today=today,
    )
    svc = WhatsAppQuotaService(mock_db, timezone_name="UTC")
    collector = PlannedMessageCollector("wamid.monthly")
    await collector.send_document("919876543210", "https://example.com/1.pdf", "1.pdf")

    res = svc.plan_and_reserve(
        inbound_message_id="wamid.monthly",
        phone_number="919876543210",
        collected_messages=collector.messages,
        now=now,
    )
    assert res.outcome == expected_outcome
    assert res.slots_reserved == expected_slots
    assert res.monthly_used_after == monthly_used + expected_slots

