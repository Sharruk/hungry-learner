"""
Phase 3 Tests: Deterministic Student Conversation Flow, Pagination,
Multi-PDF Study Material Selection, Navigation, Session Expiry, and Error Handling.
"""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)
from app.modules.whatsapp.services.bot_engine import PORTAL_URL, WhatsAppBotEngine
from app.modules.whatsapp.services.dialog_state import (
    ACTION_BACK,
    ACTION_MAIN_MENU,
    ACTION_RESTART,
    BotState,
    PREFIX_CATEGORY,
    PREFIX_CLASS,
    PREFIX_EXAM,
    PREFIX_FILE,
    PREFIX_MATERIAL,
    PREFIX_PAGE,
    PREFIX_PAPER,
    PREFIX_RESOURCE,
    PREFIX_SUBJECT,
    RESOURCE_ANSWER_KEY,
    RESOURCE_QUESTION_PAPER,
    RESOURCE_STUDY_MATERIAL,
)


def _make_engine(session: WhatsAppSession | None = None):
    mock_db = MagicMock()
    mock_client = MagicMock()
    mock_client.send_interactive_list = AsyncMock()
    mock_client.send_interactive_buttons = AsyncMock()
    mock_client.send_document = AsyncMock()
    mock_client.send_text = AsyncMock()

    session_repo = WhatsAppSessionRepository(db=None)
    if session is not None:
        session_repo.save_session(session)

    engine = WhatsAppBotEngine(db=mock_db, meta_client=mock_client, session_repo=session_repo)

    classes = []
    for cid in (9, 10, 11, 12):
        c = MagicMock(id=cid, subject_count=6)
        c.name = f"Class {cid}"
        classes.append(c)
    engine._classes_service.list_classes = MagicMock(return_value=MagicMock(data=classes))
    return engine, mock_client, session_repo


# ─────────────────────────────────────────────────────────────────────────────
# 1. Greetings, Combined Welcome + Class List, and 15-Minute Expiry
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("greeting", ["Hi", "hello", "START", "Menu", "help", "restart"])
@pytest.mark.asyncio
async def test_greetings_combine_welcome_website_and_classes_and_preserve_quota(greeting):
    phone = f"91980000{abs(hash(greeting)) % 10000:04d}"
    sess = WhatsAppSession(
        phone_number=phone,
        current_state=BotState.AWAITING_SUBJECT,
        class_id=10,
        resource_type=RESOURCE_QUESTION_PAPER,
        last_warned_month="2026-11",
        daily_outbound_count=7,
        daily_count_date=date(2026, 11, 29),
    )
    engine, mock_client, session_repo = _make_engine(sess)

    await engine.handle_incoming(phone_number=phone, text_body=greeting)

    mock_client.send_interactive_list.assert_awaited_once()
    kwargs = mock_client.send_interactive_list.call_args[1]
    assert PORTAL_URL in kwargs["body_text"]
    assert "monthly messaging restrictions" in kwargs["body_text"]
    assert len(kwargs["sections"][0]["rows"]) == 4

    updated = session_repo.get_session(phone)
    assert updated.current_state == BotState.AWAITING_CLASS
    assert updated.class_id is None
    assert updated.last_warned_month == "2026-11"
    assert updated.daily_outbound_count == 7


@pytest.mark.asyncio
async def test_session_expiry_after_15_minutes_resets_to_welcome():
    phone = "919811111111"
    sess = WhatsAppSession(
        phone_number=phone,
        current_state=BotState.AWAITING_EXAM_OR_CATEGORY,
        class_id=12,
        resource_type=RESOURCE_ANSWER_KEY,
        subject_id=5,
        last_warned_month="2026-11",
    )
    engine, mock_client, session_repo = _make_engine(sess)
    # Force last_interaction_at to 16 minutes ago after save_session
    sess.last_interaction_at = datetime.now(timezone.utc) - timedelta(minutes=16)
    session_repo._db = None
    from app.modules.whatsapp.repositories.session_repository import _IN_MEMORY_SESSIONS
    _IN_MEMORY_SESSIONS[phone] = sess.to_dict()

    await engine.handle_incoming(phone_number=phone, interactive_id="exam_Quarterly")

    mock_client.send_interactive_list.assert_awaited_once()
    updated = session_repo.get_session(phone)
    assert updated.current_state == BotState.AWAITING_CLASS
    assert updated.class_id is None
    assert updated.last_warned_month == "2026-11"


# ─────────────────────────────────────────────────────────────────────────────
# 2. Pagination (Subjects > 9 items, Papers > 9 items)
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_subject_pagination_preserves_session_and_shows_more_options():
    phone = "919822222222"
    sess = WhatsAppSession(phone_number=phone, current_state=BotState.AWAITING_RESOURCE_TYPE, class_id=12)
    engine, mock_client, session_repo = _make_engine(sess)

    subjects = []
    for i in range(1, 13):  # 12 subjects -> Page 1: 9 + More options, Page 2: 3
        s = MagicMock(id=i, is_practical=(i % 2 == 0))
        s.name = f"Subject {i}"
        subjects.append(s)
    engine._subjects_service.list_subjects = MagicMock(return_value=MagicMock(data=subjects))

    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_RESOURCE}{RESOURCE_ANSWER_KEY}")
    rows_p1 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p1) == 10
    assert rows_p1[9]["id"] == f"{PREFIX_PAGE}subj:9"
    assert rows_p1[9]["title"] == "➡️ More options..."

    # Tap More options -> Page 2
    mock_client.send_interactive_list.reset_mock()
    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_PAGE}subj:9")
    rows_p2 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p2) == 3
    assert rows_p2[0]["id"] == f"{PREFIX_SUBJECT}10"

    updated = session_repo.get_session(phone)
    assert updated.class_id == 12
    assert updated.resource_type == RESOURCE_ANSWER_KEY


@pytest.mark.asyncio
async def test_multiple_papers_pagination_and_single_message_delivery():
    phone = "919833333333"
    sess = WhatsAppSession(
        phone_number=phone,
        current_state=BotState.AWAITING_EXAM_OR_CATEGORY,
        class_id=10,
        resource_type=RESOURCE_QUESTION_PAPER,
        subject_id=1,
    )
    engine, mock_client, _ = _make_engine(sess)

    papers = []
    for i in range(1, 12):  # 11 matching papers
        p = MagicMock(
            id=i,
            title=f"Class 10 Maths Public {2014 + i}",
            exam_type="Public Exam",
            year=2014 + i,
            month="March",
            district=None,
            public_url=f"https://example.supabase.co/papers/{i}.pdf",
            original_filename=f"Maths_{2014 + i}.pdf",
            contributor_name="Sharruk",
            class_name="Class 10",
        )
        papers.append(p)
    engine._papers_service.list_by_subject = MagicMock(return_value=MagicMock(data=papers))
    engine._papers_service.get_paper = MagicMock(return_value=papers[10])
    engine._papers_service.record_download = MagicMock()

    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_EXAM}Public Exam")
    rows_p1 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p1) == 10
    assert rows_p1[9]["id"] == f"{PREFIX_PAGE}paper:9"

    # Page 2 -> select paper 11
    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_PAGE}paper:9")
    rows_p2 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p2) == 2

    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_PAPER}11")
    mock_client.send_document.assert_awaited_once()
    # Strictly single PDF message (no follow-up button message!)
    mock_client.send_interactive_buttons.assert_not_called()
    # Website download_count must NOT be incremented
    engine._papers_service.record_download.assert_not_called()

    caption = mock_client.send_document.call_args[1]["caption"]
    assert "Class 10" in caption
    assert "2025" in caption
    assert "Sharruk" in caption
    assert PORTAL_URL in caption
    assert 'Reply "Hi"' in caption


# ─────────────────────────────────────────────────────────────────────────────
# 3. Study Material with Multiple PDFs + Pagination
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_study_material_multiple_pdfs_selection_and_pagination():
    phone = "919844444444"
    sess = WhatsAppSession(
        phone_number=phone,
        current_state=BotState.AWAITING_EXAM_OR_CATEGORY,
        class_id=11,
        resource_type=RESOURCE_STUDY_MATERIAL,
        subject_id=2,
    )
    engine, mock_client, session_repo = _make_engine(sess)

    files = []
    for i in range(1, 12):  # 11 PDFs inside one study material
        files.append(
            MagicMock(
                id=f"uuid-file-{i}",
                file_title=f"Chapter {i} Notes",
                display_filename=f"ch_{i}.pdf",
                file_type="pdf",
                public_url=f"https://example.supabase.co/study-materials/ch_{i}.pdf",
            )
        )

    material = MagicMock(
        id="mat-uuid-1",
        title="Class 11 Physics Complete Notes",
        slug="class-11-physics-notes",
        medium="english",
        file_count=11,
        author_name="Prof. Kumar",
        contributor_name="Anita",
        class_name="Class 11",
        files=files,
    )
    engine._materials_service.list_materials = MagicMock(return_value=MagicMock(data=[material]))
    engine._materials_service.get_material_by_id = MagicMock(return_value=material)

    # Category selected -> 1 material with 11 PDFs -> shows paginated file list
    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_CATEGORY}1")
    rows_p1 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p1) == 10
    assert rows_p1[9]["id"] == f"{PREFIX_PAGE}file:9"
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_MATERIAL_FILE

    # Paginate to page 2 and select file 10
    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_PAGE}file:9")
    rows_p2 = mock_client.send_interactive_list.call_args[1]["sections"][0]["rows"]
    assert len(rows_p2) == 2

    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_FILE}uuid-file-10")
    mock_client.send_document.assert_awaited_once()
    doc_kwargs = mock_client.send_document.call_args[1]
    assert doc_kwargs["filename"] == "ch_10.pdf"
    assert "Prof. Kumar" in doc_kwargs["caption"]
    assert "Anita" in doc_kwargs["caption"]
    mock_client.send_interactive_buttons.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# 4. Back Navigation at Every Stage & Error / Edge-Case Resilience
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_back_navigation_across_all_stages():
    phone = "919855555555"
    sess = WhatsAppSession(
        phone_number=phone,
        current_state=BotState.AWAITING_MATERIAL_FILE,
        class_id=10,
        resource_type=RESOURCE_STUDY_MATERIAL,
        subject_id=1,
        category_id=2,
        material_id="mat-1",
    )
    engine, mock_client, session_repo = _make_engine(sess)
    s1 = MagicMock(id=1, is_practical=False)
    s1.name = "Maths"
    engine._subjects_service.list_subjects = MagicMock(return_value=MagicMock(data=[s1]))
    c1 = MagicMock(id=2, description="Guides")
    c1.name = "Full Guides"
    engine._categories_service.list_categories = MagicMock(return_value=MagicMock(data=[c1]))
    m1 = MagicMock(id="mat-1", title="Guide 1", medium="english", file_count=1)
    m2 = MagicMock(id="mat-2", title="Guide 2", medium="tamil", file_count=1)
    engine._materials_service.list_materials = MagicMock(return_value=MagicMock(data=[m1, m2]))

    # AWAITING_MATERIAL_FILE -> Back -> Material list (AWAITING_ITEM_SELECTION)
    await engine.handle_incoming(phone_number=phone, interactive_id=ACTION_BACK)
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_ITEM_SELECTION

    # AWAITING_ITEM_SELECTION -> Back -> Category list (AWAITING_EXAM_OR_CATEGORY)
    await engine.handle_incoming(phone_number=phone, interactive_id=ACTION_BACK)
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_EXAM_OR_CATEGORY

    # AWAITING_EXAM_OR_CATEGORY -> Back -> Subject list (AWAITING_SUBJECT)
    await engine.handle_incoming(phone_number=phone, interactive_id=ACTION_BACK)
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_SUBJECT

    # AWAITING_SUBJECT -> Back -> Resource type (AWAITING_RESOURCE_TYPE)
    await engine.handle_incoming(phone_number=phone, interactive_id=ACTION_BACK)
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_RESOURCE_TYPE

    # AWAITING_RESOURCE_TYPE -> Back -> Class list (AWAITING_CLASS)
    await engine.handle_incoming(phone_number=phone, interactive_id=ACTION_BACK)
    assert session_repo.get_session(phone).current_state == BotState.AWAITING_CLASS


@pytest.mark.asyncio
async def test_invalid_ids_missing_pdf_and_service_errors_handled_gracefully():
    phone = "919866666666"
    sess = WhatsAppSession(phone_number=phone, current_state=BotState.AWAITING_CLASS)
    engine, mock_client, session_repo = _make_engine(sess)

    # 1. Invalid class ID (not in DB) must not corrupt session
    await engine.handle_incoming(phone_number=phone, interactive_id="class_999")
    assert session_repo.get_session(phone).class_id is None
    mock_client.send_interactive_buttons.assert_awaited()

    # 2. Missing PDF URL / deleted paper
    mock_client.send_interactive_buttons.reset_mock()
    engine._papers_service.get_paper = MagicMock(side_effect=RuntimeError("NotFound"))
    await engine.handle_incoming(phone_number=phone, interactive_id="paper_404")
    body = mock_client.send_interactive_buttons.call_args[1]["body_text"]
    assert "unavailable" in body.lower()
    assert "NotFound" not in body  # Never expose internal errors

    # 3. Empty subjects list
    mock_client.send_interactive_buttons.reset_mock()
    sess.class_id = 10
    session_repo.save_session(sess)
    engine._subjects_service.list_subjects = MagicMock(return_value=MagicMock(data=[]))
    await engine.handle_incoming(phone_number=phone, interactive_id=f"{PREFIX_RESOURCE}{RESOURCE_QUESTION_PAPER}")
    assert "No subjects found" in mock_client.send_interactive_buttons.call_args[1]["body_text"]

    # 4. Invalid pagination token
    mock_client.send_interactive_buttons.reset_mock()
    await engine.handle_incoming(phone_number=phone, interactive_id="page_bad:-1")
    assert "Invalid page" in mock_client.send_interactive_buttons.call_args[1]["body_text"]
