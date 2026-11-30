"""
WhatsApp module schemas.
"""
from app.modules.whatsapp.schemas.webhook import (
    MetaWebhookPayload,
    WebhookChange,
    WebhookContact,
    WebhookEntry,
    WebhookInteractive,
    WebhookMessage,
    WebhookMetadata,
    WebhookText,
    WebhookValue,
)
from app.modules.whatsapp.schemas.messages import (
    ButtonReply,
    DocumentMessage,
    InteractiveButtonMessage,
    InteractiveListMessage,
    ListRow,
    ListSection,
    TextMessage,
)

__all__ = [
    "MetaWebhookPayload",
    "WebhookChange",
    "WebhookContact",
    "WebhookEntry",
    "WebhookInteractive",
    "WebhookMessage",
    "WebhookMetadata",
    "WebhookText",
    "WebhookValue",
    "ButtonReply",
    "DocumentMessage",
    "InteractiveButtonMessage",
    "InteractiveListMessage",
    "ListRow",
    "ListSection",
    "TextMessage",
]
