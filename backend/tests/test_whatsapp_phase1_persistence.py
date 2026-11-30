"""
Phase 1 Database & Persistence Tests for the Hungry Learner WhatsApp Module.
Tests migration SQL compatibility, settings defaults, session 15-min expiry,
out-of-order status precedence, unmatched status staging/reconciliation,
and single-transaction atomic quota reservation boundaries (849, 850, 948, 949, 950).
"""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock
import pytest

from app.config.settings import Settings
from app.modules.whatsapp.repositories.event_repository import WhatsAppEventRepository
from app.modules.whatsapp.repositories.outbound_repository import (
    WhatsAppOutboundRepository,
    resolve_next_dispatch_status,
)
from app.modules.whatsapp.repositories.quota_repository import (
    PlannedOutboundMessage,
    WhatsAppQuotaRepository,
)
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)


ROOT_DIR = Path(__file__).resolve().parents[2]
MIGRATION_037 = ROOT_DIR / "supabase" / "migrations" / "037_whatsapp_sessions.sql"
MIGRATION_038 = ROOT_DIR / "supabase" / "migrations" / "038_whatsapp_quota_and_idempotency.sql"


# ─────────────────────────────────────────────────────────────────────────────
# 1. Migration SQL & Settings Compatibility
# ─────────────────────────────────────────────────────────────────────────────

def test_migrations_037_and_038_exist_and_align():
    sql_037 = MIGRATION_037.read_text(encoding="utf-8")
    sql_038 = MIGRATION_038.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS whatsapp_sessions" in sql_037
    assert "ALTER TABLE whatsapp_sessions" in sql_038
    assert "CREATE TABLE IF NOT EXISTS whatsapp_monthly_usage" in sql_038
    assert "outbound_count <= 950" in sql_038
    assert "CREATE TABLE IF NOT EXISTS whatsapp_webhook_events" in sql_038
    assert "'DROPPED_COOLDOWN'" in sql_038
    assert "'DROPPED_DAILY_LIMIT'" in sql_038
    assert "CREATE TABLE IF NOT EXISTS whatsapp_outbound_messages" in sql_038
    assert "'FAILED_REJECTED'" in sql_038
    assert "'FAILED_DELIVERY'" in sql_038
    assert "'AMBIGUOUS'" in sql_038
    assert "CREATE TABLE IF NOT EXISTS whatsapp_unmatched_statuses" in sql_038
    assert "UNIQUE (outbound_wamid, meta_status)" in sql_038


def test_phase1_settings_defaults():
    s = Settings(_env_file=None)
    assert s.WHATSAPP_MONTHLY_HARD_CAP == 950
    assert s.WHATSAPP_WARNING_THRESHOLD == 850
    assert s.WHATSAPP_BILLING_TIMEZONE == ""
    assert s.WHATSAPP_USER_DAILY_LIMIT == 20
    assert s.WHATSAPP_INVALID_COOLDOWN_SEC == 10
    assert s.WHATSAPP_SESSION_TTL_MIN == 15
    assert s.WHATSAPP_LEASE_SEC == 60
    assert s.WHATSAPP_SERVICE_WINDOW_MIN == 1435


# ─────────────────────────────────────────────────────────────────────────────
# 2. Session Expiry & Metadata Preservation
# ─────────────────────────────────────────────────────────────────────────────

def test_session_15_min_expiry_preserves_quota_and_warning_fields():
    now = datetime.now(timezone.utc)
    sess = WhatsAppSession(
        phone_number="919876543210",
        current_state="AWAITING_SUBJECT",
        class_id=10,
        resource_type="question",
        subject_id=3,
        last_interaction_at=now - timedelta(minutes=16),
        last_inbound_at=now - timedelta(minutes=16),
        last_warned_month="2026-11",
        daily_outbound_count=5,
        daily_count_date=date(2026, 11, 29),
    )

    assert sess.is_expired(ttl_minutes=15, now=now) is True
    sess.clear_navigation()

    assert sess.current_state == "INITIAL"
    assert sess.class_id is None
    assert sess.subject_id is None
    # Critical: warning & daily limits must survive session navigation reset
    assert sess.last_warned_month == "2026-11"
    assert sess.daily_outbound_count == 5
    assert sess.last_inbound_at is not None


def test_session_not_expired_within_15_minutes():
    now = datetime.now(timezone.utc)
    sess = WhatsAppSession(
        phone_number="919876543210",
        last_interaction_at=now - timedelta(minutes=10),
    )
    assert sess.is_expired(ttl_minutes=15, now=now) is False


# ─────────────────────────────────────────────────────────────────────────────
# 3. Out-of-Order Delivery Status Precedence & Unmatched Staging
# ─────────────────────────────────────────────────────────────────────────────

def test_out_of_order_status_precedence(caplog):
    # Normal forward progression
    assert resolve_next_dispatch_status("PENDING", "sent") == "META_ACCEPTED"
    assert resolve_next_dispatch_status("DISPATCH_STARTED", "sent") == "META_ACCEPTED"
    assert resolve_next_dispatch_status("META_ACCEPTED", "delivered") == "DELIVERED"
    assert resolve_next_dispatch_status("DELIVERED", "read") == "READ"
    assert resolve_next_dispatch_status("META_ACCEPTED", "failed") == "FAILED_DELIVERY"

    # Delayed 'sent' must NEVER overwrite DELIVERED, READ, or FAILED_DELIVERY
    assert resolve_next_dispatch_status("DELIVERED", "sent") == "DELIVERED"
    assert resolve_next_dispatch_status("READ", "delivered") == "READ"
    assert resolve_next_dispatch_status("FAILED_DELIVERY", "sent") == "FAILED_DELIVERY"

    # Fix 2: FAILED_DELIVERY must NEVER overwrite DELIVERED or READ
    with caplog.at_level("WARNING"):
        assert resolve_next_dispatch_status("DELIVERED", "failed") == "DELIVERED"
        assert resolve_next_dispatch_status("READ", "failed") == "READ"
        # Contradictory delivered/read after FAILED_DELIVERY preserves FAILED_DELIVERY & logs warning
        assert resolve_next_dispatch_status("FAILED_DELIVERY", "delivered") == "FAILED_DELIVERY"
        assert resolve_next_dispatch_status("FAILED_DELIVERY", "read") == "FAILED_DELIVERY"
        # Terminal rejection/ambiguous states preserved
        assert resolve_next_dispatch_status("FAILED_REJECTED", "delivered") == "FAILED_REJECTED"
        assert resolve_next_dispatch_status("AMBIGUOUS", "read") == "AMBIGUOUS"

    assert "Contradictory Meta status 'failed' received after 'DELIVERED'" in caplog.text
    assert "Contradictory Meta status 'delivered' received after FAILED_DELIVERY" in caplog.text


def test_record_status_webhook_records_diagnostic_on_contradiction():
    # 1. Existing Meta error + contradictory status -> append-only SQL preserves original & appends diagnostic
    mock_db = MagicMock()
    existing = MagicMock()
    existing._mapping = {
        "id": 99,
        "dispatch_status": "FAILED_DELIVERY",
        "error_detail": "Recipient not on WhatsApp (131026)",
    }
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=existing)),
        MagicMock(),
    ]
    repo = WhatsAppOutboundRepository(mock_db)
    res = repo.record_status_webhook("wamid.out.contra", "delivered", {"status": "delivered"}, commit=True)
    assert res == "UPDATED"
    update_sql = str(mock_db.execute.call_args_list[1][0][0].text)
    update_params = mock_db.execute.call_args_list[1][0][1]
    assert update_params["next_status"] == "FAILED_DELIVERY"
    assert "contradictory status 'delivered'" in update_params["err"]
    assert "error_detail || ' | ' || :err" in update_sql
    assert "POSITION(:err IN error_detail) > 0" in update_sql

    # 2 & 3. Empty or NULL error_detail + diagnostic -> diagnostic stored without leading separator
    for empty_val in ("", None):
        mock_db.reset_mock()
        row = MagicMock()
        row._mapping = {"id": 100, "dispatch_status": "DELIVERED", "error_detail": empty_val}
        mock_db.execute.side_effect = [MagicMock(fetchone=MagicMock(return_value=row)), MagicMock()]
        repo.record_status_webhook("wamid.out.deliv", "failed", {"status": "failed"}, commit=True)
        params = mock_db.execute.call_args_list[1][0][1]
        assert params["next_status"] == "DELIVERED"
        assert "[contradictory status 'failed' ignored while in 'DELIVERED']" in params["err"]

    # 4 & 5. Repeated identical diagnostic -> no duplicate appended & dispatch_status unchanged
    mock_db.reset_mock()
    row_repeat = MagicMock()
    row_repeat._mapping = {
        "id": 101,
        "dispatch_status": "FAILED_DELIVERY",
        "error_detail": "Recipient not on WhatsApp (131026) | [contradictory status 'delivered' ignored while in 'FAILED_DELIVERY']",
    }
    mock_db.execute.side_effect = [MagicMock(fetchone=MagicMock(return_value=row_repeat))]
    res_repeat = repo.record_status_webhook("wamid.out.contra", "delivered", {"status": "delivered"}, commit=True)
    assert res_repeat == "UPDATED"
    # Only SELECT executed; no redundant UPDATE issued
    assert mock_db.execute.call_count == 1


def test_event_repository_lease_protection_on_all_claimable_states():
    mock_db = MagicMock()
    mock_db.execute.return_value = MagicMock(fetchall=MagicMock(return_value=[]))
    repo = WhatsAppEventRepository(mock_db)

    repo.claim_pending_events(limit=10, lease_seconds=60)
    sql_text = str(mock_db.execute.call_args[0][0].text)
    assert "'RECEIVED'" in sql_text
    assert "'FAILED_PRE_DISPATCH'" in sql_text
    assert "'QUOTA_RESERVED'" in sql_text
    assert "'PROCESSING_OUTBOUND'" in sql_text
    assert "locked_until <= :now" in sql_text
    assert "FOR UPDATE SKIP LOCKED" in sql_text

    # Newly ingested event sets locked_until = now so it is immediately claimable
    mock_db.reset_mock()
    mock_db.execute.return_value = MagicMock(fetchone=MagicMock(return_value=("wamid.new",)))
    assert repo.ingest_event("wamid.new", "919876543210", {"id": "wamid.new"}, commit=True) is True
    ingest_params = mock_db.execute.call_args[0][1]
    assert ingest_params["locked_until"] == ingest_params["now"]


def test_save_session_does_not_overwrite_quota_owned_fields():
    mock_db = MagicMock()
    repo = WhatsAppSessionRepository(mock_db)
    sess = WhatsAppSession(
        phone_number="919876543210",
        current_state="AWAITING_SUBJECT",
        class_id=10,
        daily_outbound_count=0,
        last_warned_month=None,
    )
    repo.save_session(sess, commit=True)

    sql_text = str(mock_db.execute.call_args[0][0].text)
    update_clause = sql_text.split("DO UPDATE SET", 1)[1]
    assert "daily_outbound_count" not in update_clause
    assert "daily_count_date" not in update_clause
    assert "last_warned_month" not in update_clause
    assert "last_inbound_at" not in update_clause
    assert "current_state = EXCLUDED.current_state" in update_clause


def test_unmatched_status_staged_idempotently_and_reconciled():
    mock_db = MagicMock()
    repo = WhatsAppOutboundRepository(mock_db)

    # First call: outbound_wamid not found -> staged
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=None)),       # SELECT outbound
        MagicMock(fetchone=MagicMock(return_value=(1,))),        # INSERT unmatched RETURNING id
    ]
    res1 = repo.record_status_webhook("wamid.out.1", "delivered", {"status": "delivered"}, commit=True)
    assert res1 == "STAGED"
    mock_db.commit.assert_called_once()

    # Second duplicate call: ON CONFLICT DO NOTHING returns None -> DUPLICATE_IGNORED
    mock_db.reset_mock()
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=None)),
        MagicMock(fetchone=MagicMock(return_value=None)),
    ]
    res2 = repo.record_status_webhook("wamid.out.1", "delivered", {"status": "delivered"}, commit=True)
    assert res2 == "DUPLICATE_IGNORED"


def test_mark_meta_accepted_reconciles_early_status_in_same_tx():
    mock_db = MagicMock()
    repo = WhatsAppOutboundRepository(mock_db)

    unmatched_row = MagicMock()
    unmatched_row._mapping = {"id": 10, "meta_status": "delivered", "error_detail": None}

    mock_db.execute.side_effect = [
        MagicMock(fetchall=MagicMock(return_value=[unmatched_row])),  # SELECT unmatched
        MagicMock(),  # UPDATE whatsapp_outbound_messages
        MagicMock(),  # UPDATE whatsapp_unmatched_statuses SET reconciled = TRUE
    ]

    final_status = repo.mark_meta_accepted_and_reconcile(
        outbound_id=5,
        outbound_wamid="wamid.out.early",
        api_response={"messages": [{"id": "wamid.out.early"}]},
    )
    assert final_status == "DELIVERED"
    mock_db.commit.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# 4. Single-Transaction Quota Reservation Boundaries (849, 850, 948, 949, 950)
# ─────────────────────────────────────────────────────────────────────────────

def _make_quota_mock_db(
    *,
    event_status="RECEIVED",
    monthly_used=0,
    last_inbound_at=None,
    last_warned_month=None,
    daily_count=0,
    daily_date=None,
):
    now = datetime.now(timezone.utc)
    if last_inbound_at is None:
        last_inbound_at = now - timedelta(minutes=1)

    ev_row = MagicMock()
    ev_row._mapping = {"status": event_status}

    sess_row = MagicMock()
    sess_row._mapping = {
        "last_inbound_at": last_inbound_at,
        "last_warned_month": last_warned_month,
        "daily_outbound_count": daily_count,
        "daily_count_date": daily_date or date(2026, 11, 29),
    }

    mock_db = MagicMock()
    mock_db.execute.side_effect = [
        MagicMock(fetchone=MagicMock(return_value=ev_row)),       # SELECT event
        MagicMock(),                                             # INSERT monthly ON CONFLICT
        MagicMock(scalar=MagicMock(return_value=monthly_used)),  # SELECT monthly FOR UPDATE
        MagicMock(fetchone=MagicMock(return_value=sess_row)),    # SELECT session FOR UPDATE
        MagicMock(),  # UPDATE monthly
        MagicMock(),  # UPDATE session
        MagicMock(),  # INSERT outbound #1
        MagicMock(),  # INSERT outbound #2 (if 2 slots)
        MagicMock(),  # UPDATE event -> QUOTA_RESERVED
    ]
    return mock_db


@pytest.mark.parametrize(
    "monthly_used,already_warned,expected_outcome,expected_slots",
    [
        (849, False, "ALLOW_PDF_ONLY", 1),
        (850, False, "ALLOW_WARNING_AND_PDF", 2),
        (850, True,  "ALLOW_PDF_ONLY", 1),
        (948, False, "ALLOW_WARNING_AND_PDF", 2),
        (949, False, "ALLOW_FINAL_WARNING_ONLY", 1),
        (949, True,  "DROPPED_QUOTA", 0),
        (950, False, "DROPPED_QUOTA", 0),
    ],
)
def test_quota_boundaries_for_pdf_delivery(monthly_used, already_warned, expected_outcome, expected_slots):
    today = date(2026, 11, 29)
    mock_db = _make_quota_mock_db(
        monthly_used=monthly_used,
        last_warned_month="2026-11" if already_warned else None,
        daily_date=today,
    )
    repo = WhatsAppQuotaRepository(mock_db)

    res = repo.reserve_and_enqueue(
        inbound_message_id="wamid.in.1",
        phone_number="919876543210",
        intent="PDF_DELIVERY",
        year_month="2026-11",
        today_date=today,
        primary_message=PlannedOutboundMessage("PDF_DOCUMENT", {"type": "document"}),
        warning_message=PlannedOutboundMessage("WARNING", {"type": "text"}),
    )

    assert res.outcome == expected_outcome
    assert res.slots_reserved == expected_slots
    assert res.monthly_used_after == monthly_used + expected_slots
    mock_db.commit.assert_called_once()


def test_quota_blocks_expired_24h_window():
    now = datetime.now(timezone.utc)
    today = date(2026, 11, 29)
    mock_db = _make_quota_mock_db(
        monthly_used=10,
        last_inbound_at=now - timedelta(hours=23, minutes=56),
        daily_date=today,
    )
    repo = WhatsAppQuotaRepository(mock_db)
    res = repo.reserve_and_enqueue(
        inbound_message_id="wamid.in.2",
        phone_number="919876543210",
        intent="MENU",
        year_month="2026-11",
        today_date=today,
        primary_message=PlannedOutboundMessage("INTERACTIVE_MENU", {"type": "interactive"}),
        now=now,
    )
    assert res.outcome == "DROPPED_WINDOW"
    assert res.slots_reserved == 0


def test_quota_blocks_per_student_daily_limit():
    today = date(2026, 11, 29)
    mock_db = _make_quota_mock_db(
        monthly_used=100,
        daily_count=20,
        daily_date=today,
    )
    repo = WhatsAppQuotaRepository(mock_db)
    res = repo.reserve_and_enqueue(
        inbound_message_id="wamid.in.3",
        phone_number="919876543210",
        intent="MENU",
        year_month="2026-11",
        today_date=today,
        daily_limit=20,
        primary_message=PlannedOutboundMessage("INTERACTIVE_MENU", {"type": "interactive"}),
    )
    assert res.outcome == "DROPPED_DAILY_LIMIT"
    assert res.slots_reserved == 0


def test_quota_rollback_on_db_error():
    mock_db = MagicMock()
    mock_db.execute.side_effect = RuntimeError("simulated DB failure")
    repo = WhatsAppQuotaRepository(mock_db)

    with pytest.raises(RuntimeError):
        repo.reserve_and_enqueue(
            inbound_message_id="wamid.in.err",
            phone_number="919876543210",
            intent="MENU",
            year_month="2026-11",
            today_date=date(2026, 11, 29),
            primary_message=PlannedOutboundMessage("INTERACTIVE_MENU", {}),
        )
    mock_db.rollback.assert_called_once()
