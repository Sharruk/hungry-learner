"""
WhatsApp module repository layer exports.
"""
from app.modules.whatsapp.repositories.session_repository import (
    WhatsAppSession,
    WhatsAppSessionRepository,
)

__all__ = ["WhatsAppSession", "WhatsAppSessionRepository"]
