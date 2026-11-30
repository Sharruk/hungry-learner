"""
Pydantic schemas and builders for outbound Meta WhatsApp Cloud API messages.
Supports plain text, interactive quick reply buttons, interactive lists, and PDF documents.
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class TextMessage(BaseModel):
    messaging_product: str = "whatsapp"
    recipient_type: str = "individual"
    to: str
    type: str = "text"
    text: Dict[str, Any]


class ButtonReply(BaseModel):
    id: str
    title: str


class InteractiveButtonMessage(BaseModel):
    messaging_product: str = "whatsapp"
    recipient_type: str = "individual"
    to: str
    type: str = "interactive"
    interactive: Dict[str, Any]


class ListRow(BaseModel):
    id: str
    title: str
    description: Optional[str] = None


class ListSection(BaseModel):
    title: str
    rows: List[ListRow]


class InteractiveListMessage(BaseModel):
    messaging_product: str = "whatsapp"
    recipient_type: str = "individual"
    to: str
    type: str = "interactive"
    interactive: Dict[str, Any]


class DocumentMessage(BaseModel):
    messaging_product: str = "whatsapp"
    recipient_type: str = "individual"
    to: str
    type: str = "document"
    document: Dict[str, Any]
