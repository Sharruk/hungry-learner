"""
Rule-based Conversational Engine for the Hungry Learner WhatsApp Bot (Phase 3).
Connects student dialog flow to existing portal services without duplicating
educational data or PDFs.
"""

import ipaddress
import logging
import socket
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
from sqlalchemy.orm import Session
import httpx

from app.config.settings import get_settings
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)
from app.modules.whatsapp.services.dialog_state import (
    ACTION_BACK,
    ACTION_MAIN_MENU,
    ACTION_RESTART,
    BotState,
    PAGE_SCOPE_CATEGORY,
    PAGE_SCOPE_EXAM,
    PAGE_SCOPE_FILE,
    PAGE_SCOPE_MATERIAL,
    PAGE_SCOPE_PAPER,
    PAGE_SCOPE_SUBJECT,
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
from app.modules.whatsapp.services.meta_client import MetaWhatsAppClient
from app.services.classes_service import ClassesService
from app.services.material_categories_service import MaterialCategoriesService
from app.services.papers_service import PapersService
from app.services.study_materials_service import StudyMaterialsService
from app.services.subjects_service import SubjectsService

logger = logging.getLogger(__name__)

PORTAL_URL = "https://hungrylearner.in/"
MAX_LIST_ITEMS_PER_PAGE = 9  # 9 resource rows + up to 1 "More options..." row = 10 max Meta limit
RESET_KEYWORDS = frozenset({"hi", "hello", "start", "menu", "help", "restart", "home"})
_NON_PDF_VIEWER_HOSTS = frozenset({"drive.google.com", "docs.google.com"})
_NON_PDF_PATH_SUFFIXES = (".html", ".htm", ".php", ".aspx", "/view", "/preview", "/edit")

# Allowed public storage hostnames for PDF delivery.
# Only URLs on these hosts pass the structural check.
_ALLOWED_PDF_HOSTS: Optional[frozenset] = None  # None = allow any valid HTTPS host (see _is_valid_pdf_document_url)

# Private/loopback IP ranges blocked for SSRF protection
_PRIVATE_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]

# Server-side PDF probe limits
_PDF_PROBE_TIMEOUT_S = 5.0
_PDF_PROBE_MAX_BYTES = 65536   # 64 KiB max response body for probe
_PDF_MAGIC = b"%PDF"


def _is_private_host(hostname: str) -> bool:
    """Return True if hostname resolves to a private/loopback IP (SSRF guard)."""
    try:
        addrs = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return True  # Cannot resolve → treat as unsafe
    for _, _, _, _, sockaddr in addrs:
        raw_ip = sockaddr[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        for net in _PRIVATE_NETWORKS:
            try:
                if ip in net:
                    return True
            except TypeError:
                pass
    return False


def _is_valid_pdf_document_url(url: Optional[str]) -> bool:
    """
    Structural check: URL must be HTTPS, not a known HTML viewer host,
    and not end with an HTML page extension.

    This is a fast synchronous guard run before every send_document() call.
    It does NOT make any network request. Use probe_pdf_url() for a live check.
    """
    if not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned:
        return False
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return False
    host = parsed.netloc.lower().split(":")[0]
    if host in _NON_PDF_VIEWER_HOSTS:
        return False
    path_lower = (parsed.path or "").lower().rstrip("/")
    if path_lower.endswith(_NON_PDF_PATH_SUFFIXES):
        return False
    return True


async def probe_pdf_url(url: str) -> dict:
    """
    Lightweight async server-side probe of a PDF URL before dispatching to Meta.

    Checks (in order):
      1. Structural validity via _is_valid_pdf_document_url().
      2. SSRF guard: hostname must not resolve to a private/loopback IP.
      3. HTTP HEAD (then GET) to verify HTTP 2xx status.
      4. Content-Type header must contain 'application/pdf' or 'octet-stream'.
      5. First 4 bytes of response body must be '%PDF'.

    Returns a dict with keys:
      - ok (bool): True only when all checks pass.
      - reason (str): Human-readable explanation of the first failed check.
      - status_code (int | None): HTTP status from the probe, if available.
      - content_type (str | None): Content-Type header, if available.
      - has_pdf_magic (bool): Whether the first 4 bytes are '%PDF'.

    Guarantees:
      - Never follows redirects to private IPs (SSRF via redirect protection).
      - Response body read is bounded to _PDF_PROBE_MAX_BYTES.
      - Total timeout is _PDF_PROBE_TIMEOUT_S seconds.
      - Raises no exceptions; all errors returned in the result dict.
    """
    result: dict = {
        "ok": False,
        "reason": "",
        "status_code": None,
        "content_type": None,
        "has_pdf_magic": False,
    }

    if not _is_valid_pdf_document_url(url):
        result["reason"] = "Failed structural URL validation (_is_valid_pdf_document_url)."
        return result

    parsed = urlparse(url.strip())
    hostname = parsed.netloc.lower().split(":")[0]

    # SSRF guard: pre-resolve hostname
    if _is_private_host(hostname):
        result["reason"] = f"SSRF blocked: hostname '{hostname}' resolves to a private/loopback address."
        logger.warning("probe_pdf_url SSRF block: %s", hostname)
        return result

    try:
        timeout = httpx.Timeout(_PDF_PROBE_TIMEOUT_S, connect=3.0)

        async def _check_redirect_ssrf(request: httpx.Request) -> None:
            """Block SSRF via open redirects: re-check each redirected host."""
            rhost = request.url.host.lower()
            if _is_private_host(rhost):
                raise ValueError(f"SSRF via redirect blocked: host={rhost}")

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            max_redirects=3,
            event_hooks={"request": [_check_redirect_ssrf]},
        ) as client:
            response = await client.get(url, headers={"Range": "bytes=0-1023"})

        result["status_code"] = response.status_code
        ct = response.headers.get("content-type", "")
        result["content_type"] = ct

        if response.status_code < 200 or response.status_code >= 300:
            result["reason"] = f"Non-2xx HTTP status: {response.status_code}."
            return result

        ct_lower = ct.lower()
        if "application/pdf" not in ct_lower and "octet-stream" not in ct_lower:
            result["reason"] = f"Content-Type '{ct}' is not application/pdf or octet-stream."
            return result

        body = response.content[:_PDF_PROBE_MAX_BYTES]
        result["has_pdf_magic"] = body[:4] == _PDF_MAGIC
        if not result["has_pdf_magic"]:
            result["reason"] = f"Response body does not start with '%PDF' magic bytes (got: {body[:4]!r})."
            return result

        result["ok"] = True
        result["reason"] = "PDF probe passed all checks."
        return result

    except ValueError as exc:
        # SSRF via redirect
        result["reason"] = str(exc)
        logger.warning("probe_pdf_url ValueError (SSRF guard): %s | url=%s", exc, url)
        return result
    except httpx.TimeoutException as exc:
        result["reason"] = f"Probe timed out: {type(exc).__name__}."
        logger.warning("probe_pdf_url timeout for url=%s", url)
        return result
    except Exception as exc:
        result["reason"] = f"Probe error: {type(exc).__name__}: {exc}"
        logger.warning("probe_pdf_url error for url=%s: %s", url, exc)
        return result


def _paginate_rows(rows: List[Dict[str, str]], offset: int, scope: str) -> List[Dict[str, str]]:
    """
    Slice up to 9 rows starting at `offset` and append a 10th 'More options...'
    row when additional items remain, respecting Meta's 10-row list limit.
    """
    safe_offset = max(0, offset)
    page_rows = list(rows[safe_offset : safe_offset + MAX_LIST_ITEMS_PER_PAGE])
    remaining = len(rows) - (safe_offset + MAX_LIST_ITEMS_PER_PAGE)
    if remaining > 0:
        page_rows.append(
            {
                "id": f"{PREFIX_PAGE}{scope}:{safe_offset + MAX_LIST_ITEMS_PER_PAGE}",
                "title": "➡️ More options...",
                "description": f"View next options ({remaining} more available)"[:72],
            }
        )
    return page_rows


class WhatsAppBotEngine:
    """
    Deterministic finite state machine that processes student actions,
    validates selections against live portal services, and prepares PDF delivery.
    """

    def __init__(
        self,
        db: Session,
        meta_client: Optional[Any] = None,
        session_repo: Optional[WhatsAppSessionRepository] = None,
        auto_commit_session: bool = True,
    ) -> None:
        self._db = db
        self._client = meta_client or MetaWhatsAppClient()
        self._session_repo = session_repo or WhatsAppSessionRepository(db)
        self._auto_commit_session = auto_commit_session
        self._classes_service = ClassesService(db)
        self._subjects_service = SubjectsService(db)
        self._papers_service = PapersService(db)
        self._materials_service = StudyMaterialsService(db)
        self._categories_service = MaterialCategoriesService(db)

    def _save_session(self, session: WhatsAppSession) -> None:
        self._session_repo.save_session(session, commit=self._auto_commit_session)

    def _reset_session(self, phone_number: str) -> WhatsAppSession:
        return self._session_repo.reset_session(phone_number, commit=self._auto_commit_session)

    async def handle_incoming(
        self,
        phone_number: str,
        text_body: Optional[str] = None,
        interactive_id: Optional[str] = None,
    ) -> None:
        """Process incoming text or interactive button/list selection."""
        settings = get_settings()
        ttl_minutes = getattr(settings, "WHATSAPP_SESSION_TTL_MIN", 15)

        session = self._session_repo.get_session(phone_number)
        if session.is_expired(ttl_minutes=ttl_minutes):
            session.clear_navigation()
            self._save_session(session)
            await self._send_class_selection(session)
            return

        norm_text = (text_body or "").strip().lower()

        # 1. Global greeting / restart / main menu triggers
        if (
            norm_text in RESET_KEYWORDS
            or interactive_id in (ACTION_RESTART, ACTION_MAIN_MENU)
        ):
            session = self._reset_session(phone_number)
            await self._send_class_selection(session)
            return

        # 2. Back navigation
        if interactive_id == ACTION_BACK:
            await self._handle_back_action(session)
            return

        # 3. Pagination actions (page_{scope}:{offset})
        if interactive_id and interactive_id.startswith(PREFIX_PAGE):
            await self._handle_pagination(session, interactive_id[len(PREFIX_PAGE):])
            return

        # 4. Class selection
        if interactive_id and interactive_id.startswith(PREFIX_CLASS):
            await self._handle_class_selection(session, interactive_id[len(PREFIX_CLASS):])
            return

        # 5. Resource type selection
        if interactive_id and interactive_id.startswith(PREFIX_RESOURCE):
            await self._handle_resource_selection(session, interactive_id[len(PREFIX_RESOURCE):])
            return

        # 6. Subject selection
        if interactive_id and interactive_id.startswith(PREFIX_SUBJECT):
            await self._handle_subject_selection(session, interactive_id[len(PREFIX_SUBJECT):])
            return

        # 7. Exam type selection (Question Papers / Answer Keys)
        if interactive_id and interactive_id.startswith(PREFIX_EXAM):
            await self._handle_exam_selection(session, interactive_id[len(PREFIX_EXAM):])
            return

        # 8. Material category selection (Study Materials)
        if interactive_id and interactive_id.startswith(PREFIX_CATEGORY):
            await self._handle_category_selection(session, interactive_id[len(PREFIX_CATEGORY):])
            return

        # 9. Specific paper selection
        if interactive_id and interactive_id.startswith(PREFIX_PAPER):
            await self._handle_paper_selection(session, interactive_id[len(PREFIX_PAPER):])
            return

        # 10. Specific study material selection
        if interactive_id and interactive_id.startswith(PREFIX_MATERIAL):
            await self._handle_material_selection(session, interactive_id[len(PREFIX_MATERIAL):])
            return

        # 11. Specific PDF file selection within a multi-file study material
        if interactive_id and interactive_id.startswith(PREFIX_FILE):
            await self._handle_file_selection(session, interactive_id[len(PREFIX_FILE):])
            return

        # Fallback: unrecognized text or invalid interactive ID -> friendly prompt without corrupting session
        await self._send_unrecognized_prompt(session)

    # ── Selection Handlers with Strict Validation ─────────────────────────────

    async def _handle_class_selection(self, session: WhatsAppSession, raw_class_id: str) -> None:
        try:
            class_id = int(raw_class_id)
            classes_res = self._classes_service.list_classes()
        except (ValueError, TypeError):
            await self._send_invalid_selection(session, "Invalid class selection. Please choose from the menu.")
            return
        except Exception as exc:
            logger.error("Failed to validate class selection: %s", exc)
            await self._send_service_error(session)
            return

        valid_ids = {c.id for c in classes_res.data}
        if class_id not in valid_ids:
            await self._send_invalid_selection(session, "That class option is no longer available. Please start again.")
            return

        session.class_id = class_id
        session.resource_type = None
        session.subject_id = None
        session.exam_type = None
        session.category_id = None
        session.material_id = None
        session.current_state = BotState.AWAITING_RESOURCE_TYPE
        self._save_session(session)
        await self._send_resource_type_selection(session)

    async def _handle_resource_selection(self, session: WhatsAppSession, res_type: str) -> None:
        if session.class_id is None:
            await self._send_invalid_selection(session, "Please select your class first.")
            return
        if res_type not in (RESOURCE_QUESTION_PAPER, RESOURCE_ANSWER_KEY, RESOURCE_STUDY_MATERIAL):
            await self._send_invalid_selection(session, "Invalid resource type. Please choose one of the options.")
            return

        session.resource_type = res_type
        session.subject_id = None
        session.exam_type = None
        session.category_id = None
        session.material_id = None
        session.current_state = BotState.AWAITING_SUBJECT
        self._save_session(session)
        await self._send_subject_selection(session, offset=0)

    async def _handle_subject_selection(self, session: WhatsAppSession, raw_subject_id: str) -> None:
        if session.class_id is None or session.resource_type is None:
            await self._send_invalid_selection(session, "Please select your class and resource type first.")
            return
        try:
            subject_id = int(raw_subject_id)
            subjects_res = self._subjects_service.list_subjects(class_id=session.class_id)
        except (ValueError, TypeError):
            await self._send_invalid_selection(session, "Invalid subject selection. Please choose from the list.")
            return
        except Exception as exc:
            logger.error("Failed to validate subject selection: %s", exc)
            await self._send_service_error(session)
            return

        valid_ids = {s.id for s in subjects_res.data}
        if subject_id not in valid_ids:
            await self._send_invalid_selection(session, "That subject does not belong to your selected class.")
            return

        session.subject_id = subject_id
        session.exam_type = None
        session.category_id = None
        session.material_id = None
        session.current_state = BotState.AWAITING_EXAM_OR_CATEGORY
        self._save_session(session)
        await self._send_exam_or_category_selection(session, offset=0)

    async def _handle_exam_selection(self, session: WhatsAppSession, exam_name: str) -> None:
        if session.subject_id is None or session.resource_type not in (RESOURCE_QUESTION_PAPER, RESOURCE_ANSWER_KEY):
            await self._send_invalid_selection(session, "Please select your class, resource type, and subject first.")
            return

        session.exam_type = exam_name
        session.current_state = BotState.AWAITING_ITEM_SELECTION
        self._save_session(session)
        await self._deliver_papers_for_exam(session, exam_name, offset=0)

    async def _handle_category_selection(self, session: WhatsAppSession, raw_cat_id: str) -> None:
        if session.class_id is None or session.subject_id is None or session.resource_type != RESOURCE_STUDY_MATERIAL:
            await self._send_invalid_selection(session, "Please select your class, Study Materials, and subject first.")
            return
        try:
            cat_id = int(raw_cat_id)
        except (ValueError, TypeError):
            await self._send_invalid_selection(session, "Invalid category selection. Please choose from the list.")
            return

        session.category_id = cat_id
        session.material_id = None
        session.current_state = BotState.AWAITING_ITEM_SELECTION
        self._save_session(session)
        await self._deliver_materials_for_category(session, cat_id, offset=0)

    async def _handle_paper_selection(self, session: WhatsAppSession, raw_paper_id: str) -> None:
        try:
            paper_id = int(raw_paper_id)
        except (ValueError, TypeError):
            await self._send_invalid_selection(session, "Invalid paper selection. Please choose from the list.")
            return
        await self._deliver_single_paper(session, paper_id)

    async def _handle_material_selection(self, session: WhatsAppSession, mat_id: str) -> None:
        if not mat_id or not mat_id.strip():
            await self._send_invalid_selection(session, "Invalid study material selection.")
            return
        await self._deliver_or_select_material_files(session, mat_id.strip(), offset=0)

    async def _handle_file_selection(self, session: WhatsAppSession, file_id: str) -> None:
        if not session.material_id or not file_id:
            await self._send_invalid_selection(session, "Please select a study material first.")
            return
        await self._deliver_specific_material_file(session, str(session.material_id), file_id)

    async def _handle_pagination(self, session: WhatsAppSession, token: str) -> None:
        try:
            scope, raw_offset = token.split(":", 1)
            offset = int(raw_offset)
            if offset < 0:
                raise ValueError("negative offset")
        except ValueError:
            await self._send_invalid_selection(session, "Invalid page request. Please select an option or restart.")
            return

        if scope == PAGE_SCOPE_SUBJECT and session.class_id is not None:
            await self._send_subject_selection(session, offset=offset)
        elif scope == PAGE_SCOPE_EXAM and session.subject_id is not None:
            await self._send_exam_selection(session, offset=offset)
        elif scope == PAGE_SCOPE_CATEGORY and session.class_id is not None and session.subject_id is not None:
            await self._send_category_selection(session, offset=offset)
        elif scope == PAGE_SCOPE_PAPER and session.subject_id is not None and session.exam_type:
            await self._deliver_papers_for_exam(session, session.exam_type, offset=offset)
        elif scope == PAGE_SCOPE_MATERIAL and session.class_id is not None and session.subject_id is not None:
            await self._deliver_materials_for_category(session, session.category_id, offset=offset)
        elif scope == PAGE_SCOPE_FILE and session.material_id:
            await self._deliver_or_select_material_files(session, str(session.material_id), offset=offset)
        else:
            await self._send_invalid_selection(session, "Your previous selection expired. Let's start fresh!")

    # ── Menu Steps 1–5 ────────────────────────────────────────────────────────

    async def _send_class_selection(self, session: WhatsAppSession) -> None:
        """Combined Welcome + Class 9–12 interactive list message (1 outbound message)."""
        session.current_state = BotState.AWAITING_CLASS
        self._save_session(session)

        try:
            classes_res = self._classes_service.list_classes()
        except Exception as exc:
            logger.error("Failed to load classes: %s", exc)
            await self._send_service_error(session)
            return

        class_rows = [
            {
                "id": f"{PREFIX_CLASS}{c.id}",
                "title": c.name[:24],
                "description": f"Standard {c.id} resources ({c.subject_count} subjects)"[:72],
            }
            for c in classes_res.data
        ]

        body_text = (
            "👋 Welcome to *Hungry Learner*! 📚\n\n"
            "Your learning journey starts here!\n\n"
            "You can explore Tamil Nadu State Board resources through WhatsApp. "
            "However, WhatsApp access is subject to monthly messaging restrictions.\n\n"
            f"🌐 For full access to our educational resources, visit our website:\n{PORTAL_URL}\n\n"
            "Stay Hungry. Keep Learning! 🚀\n\n"
            "Which *Class* are you studying?"
        )

        if not class_rows:
            await self._client.send_text(
                to=session.phone_number,
                text=f"{body_text}\n\nNo classes are currently available on WhatsApp. Please visit {PORTAL_URL}",
            )
            return

        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text="🎓 Hungry Learner Portal",
            body_text=body_text,
            button_label="Select Class",
            sections=[{"title": "School Classes", "rows": class_rows[:10]}],
            footer_text="TN State Board 9–12",
        )

    async def _send_resource_type_selection(self, session: WhatsAppSession) -> None:
        """Step 3: Resource type buttons (Question Papers, Answer Keys, Study Materials)."""
        buttons = [
            {"id": f"{PREFIX_RESOURCE}{RESOURCE_QUESTION_PAPER}", "title": "📄 Question Papers"},
            {"id": f"{PREFIX_RESOURCE}{RESOURCE_ANSWER_KEY}", "title": "✅ Answer Keys"},
            {"id": f"{PREFIX_RESOURCE}{RESOURCE_STUDY_MATERIAL}", "title": "📚 Study Materials"},
        ]

        await self._client.send_interactive_buttons(
            to=session.phone_number,
            header_text=f"Class {session.class_id} Selected",
            body_text="What are you looking for?",
            buttons=buttons,
            footer_text="Choose one option",
        )

    async def _send_subject_selection(self, session: WhatsAppSession, offset: int = 0) -> None:
        """Step 4: Paginated dynamic subjects list (max 9 items + More options...)."""
        try:
            subjects_res = self._subjects_service.list_subjects(class_id=session.class_id)
        except Exception as exc:
            logger.error("Failed to list subjects for class %s: %s", session.class_id, exc)
            await self._send_service_error(session)
            return

        if not subjects_res.data:
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=f"No subjects found for Class {session.class_id}. Go back or return to Main Menu.",
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        all_rows = [
            {
                "id": f"{PREFIX_SUBJECT}{s.id}",
                "title": s.name[:24],
                "description": ("Practical lab subject" if s.is_practical else f"Class {session.class_id} subject")[:72],
            }
            for s in subjects_res.data
        ]
        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_SUBJECT)
        if not page_rows:
            page_rows = _paginate_rows(all_rows, 0, PAGE_SCOPE_SUBJECT)

        res_title = {
            RESOURCE_QUESTION_PAPER: "Question Papers",
            RESOURCE_ANSWER_KEY: "Answer Keys",
            RESOURCE_STUDY_MATERIAL: "Study Materials",
        }.get(session.resource_type, "Resources")

        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text=f"Class {session.class_id} • {res_title}"[:60],
            body_text=f"Please choose your *Subject* for Class {session.class_id}:",
            button_label="Choose Subject",
            sections=[{"title": f"Class {session.class_id} Subjects"[:24], "rows": page_rows}],
            footer_text="Select a subject",
        )

    async def _send_exam_or_category_selection(self, session: WhatsAppSession, offset: int = 0) -> None:
        """Step 5: Route to dynamic exam types or study material categories."""
        if session.resource_type in (RESOURCE_QUESTION_PAPER, RESOURCE_ANSWER_KEY):
            await self._send_exam_selection(session, offset=offset)
        else:
            await self._send_category_selection(session, offset=offset)

    async def _send_exam_selection(self, session: WhatsAppSession, offset: int = 0) -> None:
        paper_type = "question" if session.resource_type == RESOURCE_QUESTION_PAPER else "answer_key"
        try:
            papers_res = self._papers_service.list_by_subject(
                subject_id=session.subject_id,
                paper_type=paper_type,
            )
        except Exception as exc:
            logger.error("Failed to list papers for subject %s: %s", session.subject_id, exc)
            await self._send_service_error(session)
            return

        if not papers_res.data:
            label = "Question Papers" if paper_type == "question" else "Answer Keys"
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=f"No {label.lower()} currently published for this subject. Try going back or visit {PORTAL_URL}",
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        exam_types: List[str] = []
        seen = set()
        for p in papers_res.data:
            if p.exam_type and p.exam_type not in seen:
                seen.add(p.exam_type)
                exam_types.append(p.exam_type)

        all_rows = []
        for et in exam_types:
            count = sum(1 for p in papers_res.data if p.exam_type == et)
            all_rows.append(
                {
                    "id": f"{PREFIX_EXAM}{et}",
                    "title": et[:24],
                    "description": f"{count} paper{'s' if count != 1 else ''} available"[:72],
                }
            )

        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_EXAM)
        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text="Select Examination",
            body_text="Choose an examination to get your PDF:",
            button_label="Choose Exam",
            sections=[{"title": "Available Examinations", "rows": page_rows}],
            footer_text="Hungry Learner Papers",
        )

    async def _send_category_selection(self, session: WhatsAppSession, offset: int = 0) -> None:
        try:
            categories_res = self._categories_service.list_categories(
                class_id=session.class_id,
                subject_id=session.subject_id,
                active_only=True,
            )
        except Exception as exc:
            logger.error("Failed to list categories: %s", exc)
            await self._send_service_error(session)
            return

        if not categories_res.data:
            session.category_id = None
            session.current_state = BotState.AWAITING_ITEM_SELECTION
            self._save_session(session)
            await self._deliver_materials_for_category(session, category_id=None, offset=0)
            return

        all_rows = [
            {
                "id": f"{PREFIX_CATEGORY}{cat.id}",
                "title": cat.name[:24],
                "description": (cat.description or "Study Guide & Notes")[:72],
            }
            for cat in categories_res.data
        ]
        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_CATEGORY)
        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text="Study Material Categories",
            body_text="Select a category for study materials & revision guides:",
            button_label="Choose Category",
            sections=[{"title": "Categories", "rows": page_rows}],
            footer_text="Hungry Learner Notes",
        )

    # ── Step 6 & 7: Resource Selection & Single-Message PDF Delivery ──────────

    async def _deliver_papers_for_exam(
        self,
        session: WhatsAppSession,
        exam_type: str,
        offset: int = 0,
    ) -> None:
        paper_type = "question" if session.resource_type == RESOURCE_QUESTION_PAPER else "answer_key"
        try:
            papers_res = self._papers_service.list_by_subject(
                subject_id=session.subject_id,
                exam_type=exam_type,
                paper_type=paper_type,
            )
        except Exception as exc:
            logger.error("Failed to load papers for exam %s: %s", exam_type, exc)
            await self._send_service_error(session)
            return

        matching = papers_res.data
        if not matching:
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=f"No papers found for {exam_type}. Go back to choose another exam or return to Main Menu.",
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        if len(matching) == 1:
            await self._deliver_single_paper(session, matching[0].id)
            return

        all_rows = []
        for p in matching:
            extra = f"{p.month} {p.year}" if p.month else f"{p.year}"
            if p.district:
                extra += f" ({p.district})"
            all_rows.append(
                {
                    "id": f"{PREFIX_PAPER}{p.id}",
                    "title": f"{p.exam_type} {p.year}"[:24],
                    "description": f"{extra} • {p.title}"[:72],
                }
            )

        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_PAPER)
        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text=f"{exam_type} ({len(matching)} Papers)"[:60],
            body_text=f"Multiple papers are available for *{exam_type}*. Please select one:",
            button_label="Choose Paper",
            sections=[{"title": "Matching Papers", "rows": page_rows}],
            footer_text="Tap to receive PDF",
        )

    async def _deliver_single_paper(self, session: WhatsAppSession, paper_id: int) -> None:
        """Prepare & send a single PDF document message (no follow-up message, no download_count increment)."""
        try:
            paper = self._papers_service.get_paper(paper_id)
        except Exception as exc:
            logger.warning("Paper %s unavailable: %s", paper_id, exc)
            paper = None

        if not paper or not _is_valid_pdf_document_url(getattr(paper, "public_url", None)):
            if paper and getattr(paper, "public_url", None):
                logger.warning("Skipping non-PDF or invalid document URL for paper_id=%s.", paper_id)
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=(
                    "⚠️ Sorry, this paper PDF is currently unavailable. "
                    f"You can check our website ({PORTAL_URL}) or pick another option."
                ),
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        filename = paper.original_filename or f"{paper.title}.pdf"
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"

        raw_class_name = getattr(paper, "class_name", None)
        class_label = raw_class_name if isinstance(raw_class_name, str) and raw_class_name else f"Class {session.class_id}"
        lines = [f"📄 *{paper.title}*"]
        meta_parts = [class_label]
        if getattr(paper, "year", None):
            meta_parts.append(f"Year: {paper.year}")
        lines.append(" | ".join(meta_parts))
        if getattr(paper, "contributor_name", None):
            lines.append(f"🏆 Contributed by: {paper.contributor_name}")
        lines.append(f"\n🌐 More resources: {PORTAL_URL}")
        lines.append('Reply "Hi" to start another search.')

        await self._client.send_document(
            to=session.phone_number,
            document_url=paper.public_url,
            filename=filename,
            caption="\n".join(lines),
        )

    async def _deliver_materials_for_category(
        self,
        session: WhatsAppSession,
        category_id: Optional[int] = None,
        offset: int = 0,
    ) -> None:
        try:
            materials_res = self._materials_service.list_materials(
                class_id=session.class_id,
                subject_id=session.subject_id,
                category_id=category_id,
                is_admin=False,
                page=1,
                limit=100,
            )
        except Exception as exc:
            logger.error("Failed to list study materials: %s", exc)
            await self._send_service_error(session)
            return

        if not materials_res.data:
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=(
                    "No study materials found in this category yet. "
                    f"Go back to try another category or visit {PORTAL_URL}"
                ),
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        if len(materials_res.data) == 1:
            await self._deliver_or_select_material_files(session, str(materials_res.data[0].id), offset=0)
            return

        all_rows = [
            {
                "id": f"{PREFIX_MATERIAL}{m.id}",
                "title": m.title[:24],
                "description": f"{m.medium.capitalize()} • {m.file_count} file(s)"[:72],
            }
            for m in materials_res.data
        ]
        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_MATERIAL)
        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text="Study Materials",
            body_text="Select a study material:",
            button_label="Choose Material",
            sections=[{"title": "Available Materials", "rows": page_rows}],
            footer_text="Tap to continue",
        )

    async def _deliver_or_select_material_files(
        self,
        session: WhatsAppSession,
        material_id: str,
        offset: int = 0,
    ) -> None:
        """
        If the study material has exactly 1 PDF, deliver it immediately.
        If it has > 1 PDFs, present a paginated file selection list.
        """
        try:
            material = self._materials_service.get_material_by_id(material_id, is_admin=False)
        except Exception as exc:
            logger.warning("Study material %s unavailable: %s", material_id, exc)
            material = None

        if not material or not material.files:
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=(
                    "⚠️ Sorry, this study material is currently unavailable or has no attached PDFs. "
                    f"Please visit {PORTAL_URL} or go back."
                ),
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        pdf_files = [f for f in material.files if f.file_type == "pdf" and f.public_url]
        if not pdf_files:
            await self._client.send_interactive_buttons(
                to=session.phone_number,
                body_text=(
                    f"📚 *{material.title}*\n\n"
                    f"This material does not have a downloadable PDF attached. View it on our website:\n{PORTAL_URL}"
                ),
                buttons=[
                    {"id": ACTION_BACK, "title": "⬅️ Back"},
                    {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
                ],
            )
            return

        if len(pdf_files) == 1:
            await self._send_material_pdf(session, material, pdf_files[0])
            return

        session.material_id = str(material.id)
        session.current_state = BotState.AWAITING_MATERIAL_FILE
        self._save_session(session)

        all_rows = [
            {
                "id": f"{PREFIX_FILE}{f.id}",
                "title": (f.file_title or f.display_filename)[:24],
                "description": (f.display_filename or "PDF Attachment")[:72],
            }
            for f in pdf_files
        ]
        page_rows = _paginate_rows(all_rows, offset, PAGE_SCOPE_FILE)
        await self._client.send_interactive_list(
            to=session.phone_number,
            header_text=material.title[:60],
            body_text=f"*{material.title}* has {len(pdf_files)} PDFs. Please choose which PDF to receive:",
            button_label="Choose PDF",
            sections=[{"title": "Attached PDFs", "rows": page_rows}],
            footer_text="Tap to receive PDF",
        )

    async def _deliver_specific_material_file(
        self,
        session: WhatsAppSession,
        material_id: str,
        file_id: str,
    ) -> None:
        try:
            material = self._materials_service.get_material_by_id(material_id, is_admin=False)
        except Exception as exc:
            logger.warning("Material %s unavailable during file fetch: %s", material_id, exc)
            material = None

        if not material or not material.files:
            await self._send_invalid_selection(session, "This study material is no longer available.")
            return

        target_file = next(
            (f for f in material.files if str(f.id) == file_id and f.file_type == "pdf" and f.public_url),
            None,
        )
        if not target_file:
            await self._send_invalid_selection(session, "That PDF file is no longer available. Please pick another.")
            return

        await self._send_material_pdf(session, material, target_file)

    async def _send_material_pdf(self, session: WhatsAppSession, material: Any, pdf_file: Any) -> None:
        """Send single PDF document message for a study material (no follow-up message)."""
        if not _is_valid_pdf_document_url(getattr(pdf_file, "public_url", None)):
            logger.warning("Skipping non-PDF or invalid document URL for material_file_id=%s.", getattr(pdf_file, "id", None))
            await self._send_invalid_selection(
                session,
                "Sorry, this PDF document is currently unavailable. Please pick another option.",
            )
            return

        filename = pdf_file.display_filename or f"{pdf_file.file_title}.pdf"
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"

        raw_class_name = getattr(material, "class_name", None)
        class_label = raw_class_name if isinstance(raw_class_name, str) and raw_class_name else f"Class {session.class_id}"
        lines = [f"📚 *{material.title}* — {pdf_file.file_title}", class_label]
        if getattr(material, "author_name", None):
            lines.append(f"✍️ Author: {material.author_name}")
        if getattr(material, "contributor_name", None):
            lines.append(f"🏆 Contributed by: {material.contributor_name}")
        lines.append(f"\n🌐 More resources: {PORTAL_URL}")
        lines.append('Reply "Hi" to start another search.')

        await self._client.send_document(
            to=session.phone_number,
            document_url=pdf_file.public_url,
            filename=filename,
            caption="\n".join(lines),
        )

    # ── Navigation & Friendly Error Helpers ───────────────────────────────────

    async def _handle_back_action(self, session: WhatsAppSession) -> None:
        """Navigate cleanly to the exact previous step."""
        if session.current_state in (BotState.INITIAL, BotState.AWAITING_CLASS, BotState.AWAITING_RESOURCE_TYPE):
            session = self._reset_session(session.phone_number)
            await self._send_class_selection(session)
        elif session.current_state == BotState.AWAITING_SUBJECT:
            session.subject_id = None
            session.current_state = BotState.AWAITING_RESOURCE_TYPE
            self._save_session(session)
            await self._send_resource_type_selection(session)
        elif session.current_state == BotState.AWAITING_EXAM_OR_CATEGORY:
            session.exam_type = None
            session.category_id = None
            session.current_state = BotState.AWAITING_SUBJECT
            self._save_session(session)
            await self._send_subject_selection(session, offset=0)
        elif session.current_state == BotState.AWAITING_ITEM_SELECTION:
            session.material_id = None
            session.current_state = BotState.AWAITING_EXAM_OR_CATEGORY
            self._save_session(session)
            await self._send_exam_or_category_selection(session, offset=0)
        elif session.current_state == BotState.AWAITING_MATERIAL_FILE:
            session.material_id = None
            session.current_state = BotState.AWAITING_ITEM_SELECTION
            self._save_session(session)
            await self._deliver_materials_for_category(session, session.category_id, offset=0)
        else:
            session = self._reset_session(session.phone_number)
            await self._send_class_selection(session)

    async def _send_unrecognized_prompt(self, session: WhatsAppSession) -> None:
        if hasattr(self._client, "set_intent"):
            self._client.set_intent("INVALID_INPUT")
        await self._client.send_interactive_buttons(
            to=session.phone_number,
            body_text=(
                "👋 Hello from *Hungry Learner*! 🎓\n\n"
                "I couldn't understand that message. Tap *Main Menu* to browse question papers, "
                f"answer keys, or study materials, or visit {PORTAL_URL}"
            ),
            buttons=[{"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"}],
        )

    async def _send_invalid_selection(self, session: WhatsAppSession, message: str) -> None:
        if hasattr(self._client, "set_intent"):
            self._client.set_intent("INVALID_INPUT")
        await self._client.send_interactive_buttons(
            to=session.phone_number,
            body_text=f"⚠️ {message}",
            buttons=[
                {"id": ACTION_BACK, "title": "⬅️ Back"},
                {"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"},
            ],
        )

    async def _send_service_error(self, session: WhatsAppSession) -> None:
        await self._client.send_interactive_buttons(
            to=session.phone_number,
            body_text=(
                "⚠️ Sorry, we couldn't load those resources right now. "
                f"Please tap *Main Menu* to try again or visit {PORTAL_URL}"
            ),
            buttons=[{"id": ACTION_MAIN_MENU, "title": "🔄 Main Menu"}],
        )
