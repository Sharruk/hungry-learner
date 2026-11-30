"""
WhatsApp session state repository.
Persists conversation state, 24h inbound window, monthly warning tracking,
and per-student daily rate-limiting counters in PostgreSQL, with an in-memory
fallback for unit tests.
"""

from datetime import date, datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Fallback in-memory session store (used only when DB is None in unit tests)
_IN_MEMORY_SESSIONS: Dict[str, Dict[str, Any]] = {}


class WhatsAppSession:
    """In-memory representation of a whatsapp_sessions row."""

    def __init__(
        self,
        phone_number: str,
        current_state: str = "INITIAL",
        class_id: Optional[int] = None,
        resource_type: Optional[str] = None,
        subject_id: Optional[int] = None,
        exam_type: Optional[str] = None,
        category_id: Optional[int] = None,
        material_id: Optional[str] = None,
        last_interaction_at: Optional[datetime] = None,
        last_inbound_at: Optional[datetime] = None,
        last_warned_month: Optional[str] = None,
        daily_outbound_count: int = 0,
        daily_count_date: Optional[date] = None,
        last_invalid_reply_at: Optional[datetime] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.phone_number = phone_number
        self.current_state = current_state
        self.class_id = class_id
        self.resource_type = resource_type
        self.subject_id = subject_id
        self.exam_type = exam_type
        self.category_id = category_id
        self.material_id = material_id
        self.last_interaction_at = last_interaction_at or datetime.now(timezone.utc)
        self.last_inbound_at = last_inbound_at
        self.last_warned_month = last_warned_month
        self.daily_outbound_count = daily_outbound_count
        self.daily_count_date = daily_count_date
        self.last_invalid_reply_at = last_invalid_reply_at
        self.metadata = metadata if metadata is not None else {}

    def is_expired(self, ttl_minutes: int = 15, now: Optional[datetime] = None) -> bool:
        """Return True if the session has been inactive longer than ttl_minutes."""
        if not self.last_interaction_at:
            return False
        ref_now = now or datetime.now(timezone.utc)
        last_at = self.last_interaction_at
        if last_at.tzinfo is None:
            last_at = last_at.replace(tzinfo=timezone.utc)
        return (ref_now - last_at) > timedelta(minutes=ttl_minutes)

    def clear_navigation(self) -> None:
        """Reset dialog navigation fields while preserving quota/warning/window state."""
        self.current_state = "INITIAL"
        self.class_id = None
        self.resource_type = None
        self.subject_id = None
        self.exam_type = None
        self.category_id = None
        self.material_id = None
        self.metadata = {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "phone_number": self.phone_number,
            "current_state": self.current_state,
            "class_id": self.class_id,
            "resource_type": self.resource_type,
            "subject_id": self.subject_id,
            "exam_type": self.exam_type,
            "category_id": self.category_id,
            "material_id": str(self.material_id) if self.material_id else None,
            "last_interaction_at": self.last_interaction_at,
            "last_inbound_at": self.last_inbound_at,
            "last_warned_month": self.last_warned_month,
            "daily_outbound_count": self.daily_outbound_count,
            "daily_count_date": self.daily_count_date,
            "last_invalid_reply_at": self.last_invalid_reply_at,
            "metadata": self.metadata,
        }


class WhatsAppSessionRepository:
    """Repository managing session state transitions for WhatsApp students."""

    def __init__(self, db: Optional[Session] = None) -> None:
        self._db = db

    def get_session(self, phone_number: str) -> WhatsAppSession:
        """Fetch existing session or return a new INITIAL session."""
        if self._db is not None:
            stmt = text(
                """
                SELECT phone_number, current_state, class_id, resource_type,
                       subject_id, exam_type, category_id, material_id,
                       last_interaction_at, last_inbound_at, last_warned_month,
                       daily_outbound_count, daily_count_date, last_invalid_reply_at,
                       metadata
                FROM whatsapp_sessions
                WHERE phone_number = :phone
                """
            )
            row = self._db.execute(stmt, {"phone": phone_number}).fetchone()
            if row and isinstance(row._mapping.get("phone_number"), str):
                data = row._mapping
                raw_meta = data.get("metadata")
                if isinstance(raw_meta, dict):
                    meta_dict = raw_meta
                elif isinstance(raw_meta, (str, bytes, bytearray)) and raw_meta:
                    meta_dict = json.loads(raw_meta)
                else:
                    meta_dict = {}
                return WhatsAppSession(
                    phone_number=data["phone_number"],
                    current_state=data["current_state"] or "INITIAL",
                    class_id=data["class_id"],
                    resource_type=data["resource_type"],
                    subject_id=data["subject_id"],
                    exam_type=data["exam_type"],
                    category_id=data["category_id"],
                    material_id=str(data["material_id"]) if data["material_id"] else None,
                    last_interaction_at=data["last_interaction_at"],
                    last_inbound_at=data["last_inbound_at"],
                    last_warned_month=data["last_warned_month"],
                    daily_outbound_count=data["daily_outbound_count"] or 0,
                    daily_count_date=data["daily_count_date"],
                    last_invalid_reply_at=data["last_invalid_reply_at"],
                    metadata=meta_dict,
                )
            if row is None:
                return WhatsAppSession(phone_number=phone_number, current_state="INITIAL")

        if phone_number in _IN_MEMORY_SESSIONS:
            return WhatsAppSession(**_IN_MEMORY_SESSIONS[phone_number])

        return WhatsAppSession(phone_number=phone_number, current_state="INITIAL")

    def get_active_session(self, phone_number: str, ttl_minutes: int = 15) -> WhatsAppSession:
        """Fetch session and reset navigation fields if inactive longer than ttl_minutes."""
        session = self.get_session(phone_number)
        if session.is_expired(ttl_minutes=ttl_minutes):
            session.clear_navigation()
        return session

    def save_session(self, session: WhatsAppSession, commit: bool = True) -> None:
        """Upsert conversation session state."""
        session.last_interaction_at = datetime.now(timezone.utc)
        _IN_MEMORY_SESSIONS[session.phone_number] = session.to_dict()

        if self._db is not None:
            stmt = text(
                """
                INSERT INTO whatsapp_sessions (
                    phone_number, current_state, class_id, resource_type,
                    subject_id, exam_type, category_id, material_id,
                    last_interaction_at, last_inbound_at, last_warned_month,
                    daily_outbound_count, daily_count_date, last_invalid_reply_at,
                    metadata
                )
                VALUES (
                    :phone, :state, :class_id, :res_type,
                    :subj_id, :exam_type, :cat_id, CAST(:mat_id AS UUID),
                    :last_active, :last_inbound, :warned_month,
                    :daily_count, :daily_date, :last_invalid,
                    CAST(:metadata AS JSONB)
                )
                ON CONFLICT (phone_number) DO UPDATE SET
                    current_state = EXCLUDED.current_state,
                    class_id = EXCLUDED.class_id,
                    resource_type = EXCLUDED.resource_type,
                    subject_id = EXCLUDED.subject_id,
                    exam_type = EXCLUDED.exam_type,
                    category_id = EXCLUDED.category_id,
                    material_id = EXCLUDED.material_id,
                    last_interaction_at = EXCLUDED.last_interaction_at,
                    metadata = EXCLUDED.metadata
                """
            )
            self._db.execute(
                stmt,
                {
                    "phone": session.phone_number,
                    "state": session.current_state,
                    "class_id": session.class_id,
                    "res_type": session.resource_type,
                    "subj_id": session.subject_id,
                    "exam_type": session.exam_type,
                    "cat_id": session.category_id,
                    "mat_id": str(session.material_id) if session.material_id else None,
                    "last_active": session.last_interaction_at,
                    "last_inbound": session.last_inbound_at,
                    "warned_month": session.last_warned_month,
                    "daily_count": session.daily_outbound_count,
                    "daily_date": session.daily_count_date,
                    "last_invalid": session.last_invalid_reply_at,
                    "metadata": json.dumps(session.metadata or {}),
                },
            )
            if commit:
                self._db.commit()

    def touch_inbound(self, phone_number: str, inbound_at: Optional[datetime] = None, commit: bool = False) -> None:
        """Upsert session row to record last_inbound_at for the 24-hour service window."""
        ts = inbound_at or datetime.now(timezone.utc)
        if self._db is None:
            session = self.get_session(phone_number)
            session.last_inbound_at = ts
            _IN_MEMORY_SESSIONS[phone_number] = session.to_dict()
            return

        stmt = text(
            """
            INSERT INTO whatsapp_sessions (phone_number, current_state, last_inbound_at, last_interaction_at)
            VALUES (:phone, 'INITIAL', :ts, :ts)
            ON CONFLICT (phone_number) DO UPDATE SET
                last_inbound_at = EXCLUDED.last_inbound_at
            """
        )
        self._db.execute(stmt, {"phone": phone_number, "ts": ts})
        if commit:
            self._db.commit()

    def reset_session(self, phone_number: str, commit: bool = True) -> WhatsAppSession:
        """Reset navigation fields back to INITIAL while preserving quota/warning/window metadata."""
        session = self.get_session(phone_number)
        session.clear_navigation()
        self.save_session(session, commit=commit)
        return session
