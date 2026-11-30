"""
Planned outbound message collector for WhatsAppBotEngine.
Implements the MetaWhatsAppClient async send interface, but records
Meta-formatted payloads in memory instead of performing HTTP calls, allowing
QuotaService to reserve capacity and persist durable outbound rows atomically.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional

from app.modules.whatsapp.repositories.quota_repository import PlannedOutboundMessage

OutboundKind = Literal["WARNING", "PDF_DOCUMENT", "INTERACTIVE_MENU", "TEXT"]
OutboundIntent = Literal["MENU", "PDF_DELIVERY", "INVALID_INPUT", "WARNING"]


@dataclass
class CollectedOutboundMessage:
    inbound_message_id: str
    sequence_order: int
    message_kind: OutboundKind
    payload: Dict[str, Any]
    intent: OutboundIntent

    def to_planned(self) -> PlannedOutboundMessage:
        return PlannedOutboundMessage(message_kind=self.message_kind, payload=self.payload)


class PlannedMessageCollector:
    """Drop-in async collector matching MetaWhatsAppClient's send_* methods."""

    def __init__(self, inbound_message_id: str = "") -> None:
        self.inbound_message_id = inbound_message_id
        self.messages: List[CollectedOutboundMessage] = []
        self._next_intent: OutboundIntent = "MENU"

    def set_intent(self, intent: OutboundIntent) -> None:
        """Set intent for the next collected message (e.g. INVALID_INPUT)."""
        self._next_intent = intent

    @property
    def primary_intent(self) -> Literal["MENU", "PDF_DELIVERY", "INVALID_INPUT"]:
        """Determine the overall reservation intent for the collected batch."""
        if any(m.intent == "PDF_DELIVERY" for m in self.messages):
            return "PDF_DELIVERY"
        if any(m.intent == "INVALID_INPUT" for m in self.messages):
            return "INVALID_INPUT"
        return "MENU"

    def _append(self, kind: OutboundKind, payload: Dict[str, Any], default_intent: OutboundIntent) -> Dict[str, Any]:
        intent = self._next_intent if self._next_intent != "MENU" else default_intent
        seq = len(self.messages) + 1
        self.messages.append(
            CollectedOutboundMessage(
                inbound_message_id=self.inbound_message_id,
                sequence_order=seq,
                message_kind=kind,
                payload=payload,
                intent=intent,
            )
        )
        # Reset per-message override back to default
        self._next_intent = "MENU"
        return {"messaging_product": "whatsapp", "planned": True, "sequence_order": seq}

    async def send_text(self, to: str, text: str, preview_url: bool = False) -> Dict[str, Any]:
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"preview_url": preview_url, "body": text},
        }
        return self._append("TEXT", payload, "MENU")

    async def send_interactive_buttons(
        self,
        to: str,
        body_text: str,
        buttons: List[Dict[str, str]],
        header_text: Optional[str] = None,
        footer_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        formatted_buttons = [
            {
                "type": "reply",
                "reply": {
                    "id": btn["id"],
                    "title": btn["title"][:20],
                },
            }
            for btn in buttons[:3]
        ]
        interactive: Dict[str, Any] = {
            "type": "button",
            "body": {"text": body_text},
            "action": {"buttons": formatted_buttons},
        }
        if header_text:
            interactive["header"] = {"type": "text", "text": header_text}
        if footer_text:
            interactive["footer"] = {"text": footer_text}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "interactive",
            "interactive": interactive,
        }
        return self._append("INTERACTIVE_MENU", payload, "MENU")

    async def send_interactive_list(
        self,
        to: str,
        body_text: str,
        button_label: str,
        sections: List[Dict[str, Any]],
        header_text: Optional[str] = None,
        footer_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        interactive: Dict[str, Any] = {
            "type": "list",
            "body": {"text": body_text},
            "action": {
                "button": button_label[:20],
                "sections": sections,
            },
        }
        if header_text:
            interactive["header"] = {"type": "text", "text": header_text}
        if footer_text:
            interactive["footer"] = {"text": footer_text}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "interactive",
            "interactive": interactive,
        }
        return self._append("INTERACTIVE_MENU", payload, "MENU")

    async def send_document(
        self,
        to: str,
        document_url: str,
        filename: str,
        caption: Optional[str] = None,
    ) -> Dict[str, Any]:
        doc_payload: Dict[str, Any] = {
            "link": document_url,
            "filename": filename,
        }
        if caption:
            doc_payload["caption"] = caption

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "document",
            "document": doc_payload,
        }
        return self._append("PDF_DOCUMENT", payload, "PDF_DELIVERY")
