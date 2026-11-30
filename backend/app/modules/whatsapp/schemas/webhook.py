"""
Pydantic schemas for incoming Meta WhatsApp Business Platform Cloud API webhooks.
Designed with extra="ignore" for maximum resilience against schema additions by Meta.
"""

from typing import Any, List, Optional
from pydantic import BaseModel, ConfigDict, Field


class WebhookText(BaseModel):
    model_config = ConfigDict(extra="ignore")
    body: str


class ButtonReplyPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    title: str


class ListReplyPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    title: str
    description: Optional[str] = None


class WebhookInteractive(BaseModel):
    model_config = ConfigDict(extra="ignore")
    type: str  # "button_reply" or "list_reply"
    button_reply: Optional[ButtonReplyPayload] = None
    list_reply: Optional[ListReplyPayload] = None


class WebhookMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    from_: str = Field(..., alias="from")
    id: str
    timestamp: str
    type: str  # "text", "interactive", "button", etc.
    text: Optional[WebhookText] = None
    interactive: Optional[WebhookInteractive] = None


class WebhookContactProfile(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None


class WebhookContact(BaseModel):
    model_config = ConfigDict(extra="ignore")
    profile: Optional[WebhookContactProfile] = None
    wa_id: str


class WebhookMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore")
    display_phone_number: Optional[str] = None
    phone_number_id: Optional[str] = None


class WebhookStatus(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    status: str
    timestamp: str
    recipient_id: str


class WebhookValue(BaseModel):
    model_config = ConfigDict(extra="ignore")
    messaging_product: str = "whatsapp"
    metadata: Optional[WebhookMetadata] = None
    contacts: List[WebhookContact] = Field(default_factory=list)
    messages: List[WebhookMessage] = Field(default_factory=list)
    statuses: List[WebhookStatus] = Field(default_factory=list)


class WebhookChange(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: WebhookValue
    field: str


class WebhookEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    changes: List[WebhookChange] = Field(default_factory=list)


class MetaWebhookPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    object: str
    entry: List[WebhookEntry] = Field(default_factory=list)
