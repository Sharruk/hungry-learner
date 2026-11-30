"""
Real PostgreSQL Integration & Concurrency Test Suite for Hungry Learner WhatsApp Module.

HOW TO RUN LOCALLY WITH A DISPOSABLE POSTGRESQL DATABASE:
  1. Start a disposable local Postgres container (never production Supabase):
       docker run --name hl-pg-test -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=hungry_learner_test -p 5439:5432 -d postgres:17
  2. Set TEST_DATABASE_URL and run pytest:
       $env:TEST_DATABASE_URL="postgresql://postgres:postgres@localhost:5439/hungry_learner_test"
       pytest backend/tests/test_whatsapp_postgres_integration.py -v

SAFETY GUARDS:
  - Skips cleanly when TEST_DATABASE_URL is not set.
  - NEVER falls back to DATABASE_URL or SUPABASE_DATABASE_URL.
  - Refuses to run against any Supabase host or URL lacking 'test' in the DB name.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.modules.whatsapp.repositories.event_repository import WhatsAppEventRepository
from app.modules.whatsapp.repositories.outbound_repository import WhatsAppOutboundRepository
from app.modules.whatsapp.repositories.quota_repository import (
    PlannedOutboundMessage,
    WhatsAppQuotaRepository,
)
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)

# Strictly read TEST_DATABASE_URL only — NEVER fall back to DATABASE_URL or SUPABASE_DATABASE_URL
_TEST_DB_URL = os.getenv("TEST_DATABASE_URL", "").strip()
ROOT_DIR = Path(__file__).resolve().parents[2]


def _validate_disposable_test_db(url: str) -> None:
    """Refuse to run if the target URL looks like production or lacks 'test' in DB name."""
    lower = url.lower()
    if "supabase.co" in lower or "pooler.supabase.com" in lower:
        raise RuntimeError("SAFETY ABORT: Refusing to run integration tests against Supabase URL.")
    for prod_var in ("DATABASE_URL", "SUPABASE_DATABASE_URL", "POSTGRES_URL"):
        prod_val = os.getenv(prod_var, "").strip()
        if prod_val and prod_val == url:
            raise RuntimeError(f"SAFETY ABORT: TEST_DATABASE_URL matches {prod_var}.")
    parsed = urlparse(url)
    db_name = (parsed.path or "").lstrip("/").lower()
    if "test" not in db_name:
        raise RuntimeError(f"SAFETY ABORT: Test database name '{db_name}' must contain 'test'.")


pytestmark = pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="TEST_DATABASE_URL is not configured; skipping live PostgreSQL integration tests.",
)


@pytest.fixture(scope="module")
def pg_engine():
    _validate_disposable_test_db(_TEST_DB_URL)
    engine = create_engine(_TEST_DB_URL, pool_size=12, max_overflow=8)
    with engine.begin() as conn:
        # Minimal parent tables required by 037 FK references
        conn.execute(text("CREATE TABLE IF NOT EXISTS classes (id INTEGER PRIMARY KEY, name TEXT);"))
        conn.execute(text("CREATE TABLE IF NOT EXISTS subjects (id INTEGER PRIMARY KEY, name TEXT);"))
        conn.execute(text("CREATE TABLE IF NOT EXISTS material_categories (id INTEGER PRIMARY KEY, name TEXT);"))
        conn.execute(text("INSERT INTO classes (id, name) VALUES (10, 'Class 10') ON CONFLICT (id) DO NOTHING;"))

        sql_037 = (ROOT_DIR / "supabase" / "migrations" / "037_whatsapp_sessions.sql").read_text(encoding="utf-8")
        sql_038 = (ROOT_DIR / "supabase" / "migrations" / "038_whatsapp_quota_and_idempotency.sql").read_text(encoding="utf-8")
        conn.execute(text(sql_037))
        conn.execute(text(sql_038))
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_whatsapp_tables(pg_engine):
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                """
                TRUNCATE TABLE
                    whatsapp_unmatched_statuses,
                    whatsapp_outbound_messages,
                    whatsapp_webhook_events,
                    whatsapp_monthly_usage,
                    whatsapp_sessions
                RESTART IDENTITY CASCADE;
                """
            )
        )


def test_db_check_constraint_blocks_over_950(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    with SessionLocal() as db:
        with pytest.raises(IntegrityError):
            db.execute(
                text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-11', 951)")
            )
            db.commit()
        db.rollback()


def test_concurrent_quota_reservations_never_exceed_950(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)

    # Seed monthly_used = 947 (3 slots left before 950) and 6 distinct student sessions + events
    with SessionLocal() as db:
        db.execute(text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-11', 947)"))
        for i in range(6):
            phone = f"91980000000{i}"
            db.execute(
                text(
                    "INSERT INTO whatsapp_sessions (phone_number, current_state, last_inbound_at) VALUES (:p, 'INITIAL', :ts)"
                ),
                {"p": phone, "ts": now},
            )
            WhatsAppEventRepository(db).ingest_event(f"wamid.conc.{i}", phone, {"id": f"wamid.conc.{i}"}, commit=False)
        db.commit()

    def _worker(idx: int):
        with SessionLocal() as db:
            repo = WhatsAppQuotaRepository(db)
            return repo.reserve_and_enqueue(
                inbound_message_id=f"wamid.conc.{idx}",
                phone_number=f"91980000000{idx}",
                intent="PDF_DELIVERY",
                year_month="2026-11",
                today_date=today,
                primary_messages=[PlannedOutboundMessage("PDF_DOCUMENT", {"type": "document"})],
                warning_message=PlannedOutboundMessage("WARNING", {"type": "text"}),
                now=now,
            )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(6)))

    total_reserved = sum(r.slots_reserved for r in results)
    assert total_reserved == 3  # 947 + 3 == 950 exact ceiling

    with SessionLocal() as db:
        final_count = db.execute(
            text("SELECT outbound_count FROM whatsapp_monthly_usage WHERE year_month = '2026-11'")
        ).scalar()
        assert final_count == 950


def test_skip_locked_multi_worker_claims_disjoint_events(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    with SessionLocal() as db:
        repo = WhatsAppEventRepository(db)
        for i in range(10):
            repo.ingest_event(f"wamid.claim.{i}", "9198", {"i": i}, commit=False)
        db.commit()

    def _claim_batch(_):
        with SessionLocal() as db:
            return [e["message_id"] for e in WhatsAppEventRepository(db).claim_pending_events(limit=4, lease_seconds=60)]

    with ThreadPoolExecutor(max_workers=3) as pool:
        batches = list(pool.map(_claim_batch, range(3)))

    all_claimed = [mid for b in batches for mid in b]
    assert len(all_claimed) == 10
    assert len(set(all_claimed)) == 10  # Zero duplicate claims


def test_targeted_claim_pending_events_by_message_id(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    with SessionLocal() as db:
        repo = WhatsAppEventRepository(db)
        repo.ingest_event("wamid.t.1", "9198", {"id": "wamid.t.1"}, commit=False)
        repo.ingest_event("wamid.t.2", "9198", {"id": "wamid.t.2"}, commit=False)
        repo.ingest_event("wamid.t.3", "9198", {"id": "wamid.t.3"}, commit=False)
        db.commit()

        # Blank message_id rejected
        with pytest.raises(ValueError, match="message_id must not be blank"):
            repo.claim_pending_events(message_id="   ")

        # Non-existent message_id claims nothing
        assert repo.claim_pending_events(message_id="wamid.does.not.exist") == []

        # Claim only wamid.t.2; wamid.t.1 and wamid.t.3 remain untouched & claimable
        targeted = repo.claim_pending_events(limit=20, lease_seconds=60, message_id="wamid.t.2")
        assert [e["message_id"] for e in targeted] == ["wamid.t.2"]

        remaining = repo.claim_pending_events(limit=20, lease_seconds=60)
        assert [e["message_id"] for e in remaining] == ["wamid.t.1", "wamid.t.3"]


def test_duplicate_inbound_unmatched_reconciliation_and_rollback(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)

    with SessionLocal() as db:
        ev_repo = WhatsAppEventRepository(db)
        out_repo = WhatsAppOutboundRepository(db)
        sess_repo = WhatsAppSessionRepository(db)
        quota_repo = WhatsAppQuotaRepository(db)

        # 1. Duplicate inbound wamid blocked
        assert ev_repo.ingest_event("wamid.dup.1", "9198", {"id": "wamid.dup.1"}, commit=True) is True
        assert ev_repo.ingest_event("wamid.dup.1", "9198", {"id": "wamid.dup.1"}, commit=True) is False
        sess_repo.touch_inbound("9198", inbound_at=now, commit=True)

        # 2. Simulate uncommitted navigation + DROPPED_QUOTA rollback
        db.execute(text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-11', 950)"))
        db.commit()

        sess = sess_repo.get_session("9198")
        sess.class_id = 10
        sess.current_state = "AWAITING_RESOURCE_TYPE"
        sess_repo.save_session(sess, commit=False)

        res = quota_repo.reserve_and_enqueue(
            inbound_message_id="wamid.dup.1",
            phone_number="9198",
            intent="MENU",
            year_month="2026-11",
            today_date=today,
            primary_messages=[PlannedOutboundMessage("INTERACTIVE_MENU", {"type": "interactive"})],
            now=now,
        )
        assert res.outcome == "DROPPED_QUOTA"
        # Verify uncommitted navigation change was rolled back!
        persisted_sess = sess_repo.get_session("9198")
        assert persisted_sess.class_id is None
        assert persisted_sess.current_state == "INITIAL"

        # 3. Early status staging + reconciliation + idempotent cleanup
        assert out_repo.record_status_webhook("wamid.out.early1", "delivered", {"status": "delivered"}, commit=True) == "STAGED"
        assert out_repo.record_status_webhook("wamid.out.early1", "delivered", {"status": "delivered"}, commit=True) == "DUPLICATE_IGNORED"

        # Create outbound row & reconcile
        db.execute(
            text(
                """
                INSERT INTO whatsapp_outbound_messages (inbound_message_id, phone_number, message_kind, sequence_order, payload, dispatch_status)
                VALUES ('wamid.dup.1', '9198', 'TEXT', 1, '{}'::jsonb, 'PENDING')
                """
            )
        )
        db.commit()
        out_id = db.execute(text("SELECT id FROM whatsapp_outbound_messages LIMIT 1")).scalar()
        assert out_repo.mark_dispatch_started(out_id) is True
        assert out_repo.mark_dispatch_started(out_id) is False  # Idempotent
        final_st = out_repo.mark_meta_accepted_and_reconcile(out_id, "wamid.out.early1", {"ok": True})
        assert final_st == "DELIVERED"


def test_migrations_037_and_038_idempotent_rerun(pg_engine):
    sql_037 = (ROOT_DIR / "supabase" / "migrations" / "037_whatsapp_sessions.sql").read_text(encoding="utf-8")
    sql_038 = (ROOT_DIR / "supabase" / "migrations" / "038_whatsapp_quota_and_idempotency.sql").read_text(encoding="utf-8")
    with pg_engine.begin() as conn:
        conn.execute(text(sql_037))
        conn.execute(text(sql_038))
        tables = conn.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name LIKE 'whatsapp_%' ORDER BY table_name"
            )
        ).scalars().all()
    assert tables == [
        "whatsapp_monthly_usage",
        "whatsapp_outbound_messages",
        "whatsapp_sessions",
        "whatsapp_unmatched_statuses",
        "whatsapp_webhook_events",
    ]


def test_concurrent_quota_near_948_949_and_950(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)

    # Case A: At 948 with unwarned PDF_DELIVERY (needs 2 slots: WARNING + PDF -> 950)
    with SessionLocal() as db:
        db.execute(text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-11', 948)"))
        for i in range(5):
            phone = f"91981000000{i}"
            db.execute(
                text(
                    "INSERT INTO whatsapp_sessions (phone_number, current_state, last_inbound_at) "
                    "VALUES (:p, 'INITIAL', :ts)"
                ),
                {"p": phone, "ts": now},
            )
            WhatsAppEventRepository(db).ingest_event(f"wamid.near.{i}", phone, {"id": f"wamid.near.{i}"}, commit=False)
        db.commit()

    def _worker_948(idx: int):
        with SessionLocal() as db:
            return WhatsAppQuotaRepository(db).reserve_and_enqueue(
                inbound_message_id=f"wamid.near.{idx}",
                phone_number=f"91981000000{idx}",
                intent="PDF_DELIVERY",
                year_month="2026-11",
                today_date=today,
                primary_messages=[PlannedOutboundMessage("PDF_DOCUMENT", {"type": "document"})],
                warning_message=PlannedOutboundMessage("WARNING", {"type": "text"}),
                now=now,
            )

    with ThreadPoolExecutor(max_workers=5) as pool:
        results_948 = list(pool.map(_worker_948, range(5)))

    assert sum(r.slots_reserved for r in results_948) == 2
    assert sum(1 for r in results_948 if r.outcome == "ALLOW_WARNING_AND_PDF") == 1
    assert sum(1 for r in results_948 if r.outcome == "DROPPED_QUOTA") == 4
    with SessionLocal() as db:
        assert (
            db.execute(text("SELECT outbound_count FROM whatsapp_monthly_usage WHERE year_month = '2026-11'")).scalar()
            == 950
        )

    # Case B: At 949 in next month, only 1 worker gets ALLOW_FINAL_WARNING_ONLY -> 950
    with SessionLocal() as db:
        db.execute(text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-12', 949)"))
        for i in range(5):
            phone = f"91981000000{i}"
            WhatsAppEventRepository(db).ingest_event(f"wamid.cap949.{i}", phone, {"id": f"wamid.cap949.{i}"}, commit=False)
        db.commit()

    def _worker_949(idx: int):
        with SessionLocal() as db:
            return WhatsAppQuotaRepository(db).reserve_and_enqueue(
                inbound_message_id=f"wamid.cap949.{idx}",
                phone_number=f"91981000000{idx}",
                intent="PDF_DELIVERY",
                year_month="2026-12",
                today_date=today,
                primary_messages=[PlannedOutboundMessage("PDF_DOCUMENT", {"type": "document"})],
                warning_message=PlannedOutboundMessage("WARNING", {"type": "text"}),
                now=now,
            )

    with ThreadPoolExecutor(max_workers=5) as pool:
        results_949 = list(pool.map(_worker_949, range(5)))

    assert sum(r.slots_reserved for r in results_949) == 1
    assert sum(1 for r in results_949 if r.outcome == "ALLOW_FINAL_WARNING_ONLY") == 1
    assert sum(1 for r in results_949 if r.outcome == "DROPPED_QUOTA") == 4
    with SessionLocal() as db:
        assert (
            db.execute(text("SELECT outbound_count FROM whatsapp_monthly_usage WHERE year_month = '2026-12'")).scalar()
            == 950
        )


def test_expired_lease_recovery_with_skip_locked(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    with SessionLocal() as db:
        ev_repo = WhatsAppEventRepository(db)
        ev_repo.ingest_event("wamid.lease.expired", "9198", {"id": "wamid.lease.expired"}, commit=False)
        ev_repo.ingest_event("wamid.lease.active", "9198", {"id": "wamid.lease.active"}, commit=False)
        db.commit()

        claimed = ev_repo.claim_pending_events(limit=10, lease_seconds=60)
        assert len(claimed) == 2

        # Expire only one lease using real PostgreSQL interval arithmetic
        db.execute(
            text(
                "UPDATE whatsapp_webhook_events SET locked_until = NOW() - INTERVAL '2 minutes' "
                "WHERE message_id = 'wamid.lease.expired'"
            )
        )
        db.commit()

    with SessionLocal() as db2:
        reclaimed = [e["message_id"] for e in WhatsAppEventRepository(db2).claim_pending_events(limit=10, lease_seconds=60)]
        assert reclaimed == ["wamid.lease.expired"]


def test_ambiguous_and_meta_accepted_cannot_resend_or_refund(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    today = date(2026, 11, 29)

    with SessionLocal() as db:
        ev_repo = WhatsAppEventRepository(db)
        out_repo = WhatsAppOutboundRepository(db)
        quota_repo = WhatsAppQuotaRepository(db)

        db.execute(text("INSERT INTO whatsapp_monthly_usage (year_month, outbound_count) VALUES ('2026-11', 10)"))
        db.execute(
            text(
                "INSERT INTO whatsapp_sessions (phone_number, current_state, last_inbound_at) "
                "VALUES ('919822222222', 'INITIAL', :ts)"
            ),
            {"ts": now},
        )
        ev_repo.ingest_event("wamid.amb.1", "919822222222", {"id": "wamid.amb.1"}, commit=False)
        ev_repo.ingest_event("wamid.acc.1", "919822222222", {"id": "wamid.acc.1"}, commit=False)
        db.commit()

        r1 = quota_repo.reserve_and_enqueue(
            inbound_message_id="wamid.amb.1",
            phone_number="919822222222",
            intent="MENU",
            year_month="2026-11",
            today_date=today,
            primary_messages=[PlannedOutboundMessage("TEXT", {"type": "text"})],
            now=now,
        )
        r2 = quota_repo.reserve_and_enqueue(
            inbound_message_id="wamid.acc.1",
            phone_number="919822222222",
            intent="MENU",
            year_month="2026-11",
            today_date=today,
            primary_messages=[PlannedOutboundMessage("TEXT", {"type": "text"})],
            now=now,
        )
        assert r1.slots_reserved == 1
        assert r2.slots_reserved == 1

        # Unique (inbound_message_id, sequence_order) constraint blocks duplicate outbound row
        with pytest.raises(IntegrityError):
            db.execute(
                text(
                    "INSERT INTO whatsapp_outbound_messages "
                    "(inbound_message_id, phone_number, message_kind, sequence_order, payload, dispatch_status) "
                    "VALUES ('wamid.amb.1', '919822222222', 'TEXT', 1, '{}'::jsonb, 'PENDING')"
                )
            )
            db.commit()
        db.rollback()

        out_amb_id = db.execute(
            text("SELECT id FROM whatsapp_outbound_messages WHERE inbound_message_id = 'wamid.amb.1'")
        ).scalar()
        out_acc_id = db.execute(
            text("SELECT id FROM whatsapp_outbound_messages WHERE inbound_message_id = 'wamid.acc.1'")
        ).scalar()
        assert out_repo.mark_dispatch_started(out_amb_id) is True
        out_repo.mark_ambiguous(out_amb_id, "read timeout")
        assert out_repo.mark_dispatch_started(out_amb_id) is False  # Cannot re-claim AMBIGUOUS

        assert out_repo.mark_dispatch_started(out_acc_id) is True
        assert out_repo.mark_meta_accepted_and_reconcile(out_acc_id, "wamid.out.acc1", {"ok": True}) == "META_ACCEPTED"
        assert out_repo.mark_dispatch_started(out_acc_id) is False  # Cannot re-claim META_ACCEPTED

        # Verify persisted statuses remain AMBIGUOUS / META_ACCEPTED and quota was never refunded (10 + 2 = 12)
        statuses = db.execute(
            text("SELECT id, dispatch_status FROM whatsapp_outbound_messages ORDER BY id")
        ).fetchall()
        assert [(r[0], r[1]) for r in statuses] == [
            (out_amb_id, "AMBIGUOUS"),
            (out_acc_id, "META_ACCEPTED"),
        ]
        assert (
            db.execute(text("SELECT outbound_count FROM whatsapp_monthly_usage WHERE year_month = '2026-11'")).scalar()
            == 12
        )


def test_duplicate_webhook_resumes_eligible_event_and_skips_completed_or_leased(pg_engine):
    SessionLocal = sessionmaker(bind=pg_engine)

    # 1. Initial webhook persists wamid.retry.1 as RECEIVED (simulating crash before processing)
    with SessionLocal() as db:
        repo = WhatsAppEventRepository(db)
        assert repo.ingest_event("wamid.retry.1", "919833333333", {"type": "text"}, commit=True) is True

        # Duplicate webhook detects existing row and does NOT insert a second row
        assert repo.ingest_event("wamid.retry.1", "919833333333", {"type": "text"}, commit=True) is False
        count = db.execute(text("SELECT COUNT(*) FROM whatsapp_webhook_events WHERE message_id = 'wamid.retry.1'")).scalar()
        assert count == 1

        # Retry can claim and resume the eligible RECEIVED event (with 60s lease)
        claimed = repo.claim_pending_events(limit=1, lease_seconds=60, message_id="wamid.retry.1")
        assert len(claimed) == 1
        assert claimed[0]["message_id"] == "wamid.retry.1"

        # While leased (locked_until > NOW()), another duplicate retry CANNOT claim it concurrently
        claimed_while_leased = repo.claim_pending_events(limit=1, lease_seconds=60, message_id="wamid.retry.1")
        assert claimed_while_leased == []

        # Once marked COMPLETED, subsequent duplicate retries CANNOT claim or re-process it
        repo.mark_status("wamid.retry.1", "COMPLETED", redact_payload=True, commit=True)
        claimed_after_done = repo.claim_pending_events(limit=1, lease_seconds=60, message_id="wamid.retry.1")
        assert claimed_after_done == []
