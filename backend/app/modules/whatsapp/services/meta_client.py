"""
Meta WhatsApp Business Platform Cloud API Client (Phase 5).
Handles async outbound HTTPS calls to send pre-built payloads (text, interactive
buttons, interactive lists, and PDF documents) with strict credential validation,
token redaction, bounded timeouts, and explicit ACCEPTED / REJECTED / AMBIGUOUS classification.
"""

from dataclasses import dataclass
import logging
import re
from typing import Any, Dict, List, Literal, Optional
import httpx

from app.config.settings import get_settings

logger = logging.getLogger(__name__)
_API_VERSION_RE = re.compile(r"^v[0-9]+\.[0-9]+$")


@dataclass
class MetaDispatchResult:
    status: Literal["ACCEPTED", "REJECTED", "AMBIGUOUS_TIMEOUT"]
    outbound_wamid: Optional[str] = None
    status_code: Optional[int] = None
    api_response: Optional[Dict[str, Any]] = None
    error_detail: Optional[str] = None


class MetaWhatsAppClient:
    """
    HTTPS client for Meta WhatsApp Cloud API.
    Communicates via https://graph.facebook.com/{API_VERSION}/{PHONE_NUMBER_ID}/messages.
    """

    def __init__(
        self,
        phone_number_id: Optional[str] = None,
        access_token: Optional[str] = None,
        api_version: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        settings = get_settings()
        self.phone_number_id = (
            phone_number_id
            if phone_number_id is not None
            else getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "")
        )
        self.access_token = (
            access_token
            if access_token is not None
            else getattr(settings, "WHATSAPP_ACCESS_TOKEN", "")
        )
        self.api_version = (
            api_version
            if api_version is not None
            else getattr(settings, "WHATSAPP_API_VERSION", "v21.0")
        )
        self._http_client = http_client

    @property
    def base_url(self) -> str:
        return f"https://graph.facebook.com/{self.api_version.strip()}/{self.phone_number_id.strip()}/messages"

    @property
    def headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token.strip()}",
            "Content-Type": "application/json",
        }

    def _redact(self, text: str) -> str:
        """Ensure access_token never leaks into logs, exceptions, or DB records."""
        if not text:
            return text
        token = (self.access_token or "").strip()
        if token and token in text:
            return text.replace(token, "[REDACTED]")
        return text

    def _redact_value(self, value: Any) -> Any:
        """Recursively redact access_token from dicts, lists, and nested strings."""
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, dict):
            return {
                (self._redact(k) if isinstance(k, str) else k): self._redact_value(v)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._redact_value(item) for item in value]
        return value

    def _validate_credentials(self) -> Optional[str]:
        """Fail closed when required Meta credentials are missing or malformed."""
        pid = (self.phone_number_id or "").strip()
        tok = (self.access_token or "").strip()
        ver = (self.api_version or "").strip()

        if not pid or not tok or not ver:
            return "Meta WhatsApp credentials are missing (WHATSAPP_PHONE_NUMBER_ID / WHATSAPP_ACCESS_TOKEN)."
        if any(ch.isspace() for ch in pid) or "/" in pid:
            return "Invalid WHATSAPP_PHONE_NUMBER_ID format."
        if any(ch.isspace() for ch in tok) or len(tok) < 10:
            return "Invalid WHATSAPP_ACCESS_TOKEN format."
        if not _API_VERSION_RE.match(ver):
            return "Invalid WHATSAPP_API_VERSION format (expected e.g. 'v21.0')."
        return None

    async def send_raw_payload(self, payload: Dict[str, Any]) -> MetaDispatchResult:
        """
        Dispatch a pre-built Meta Graph API payload over HTTPS.
        Never retries timeouts/transport errors (returns AMBIGUOUS_TIMEOUT).
        Fails closed if credentials are missing or invalid (returns REJECTED).
        """
        cred_err = self._validate_credentials()
        if cred_err:
            logger.error("Meta outbound dispatch blocked: %s", cred_err)
            return MetaDispatchResult(status="REJECTED", error_detail=cred_err)

        timeout = httpx.Timeout(5.0, connect=3.0)
        try:
            if self._http_client is not None:
                response = await self._http_client.post(
                    self.base_url,
                    json=payload,
                    headers=self.headers,
                    timeout=timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.post(self.base_url, json=payload, headers=self.headers)
        except httpx.TimeoutException as exc:
            err = self._redact(f"Meta API timeout: {type(exc).__name__}")
            logger.warning("Ambiguous Meta dispatch timeout for payload type=%s", payload.get("type"))
            return MetaDispatchResult(status="AMBIGUOUS_TIMEOUT", error_detail=err)
        except httpx.RequestError as exc:
            err = self._redact(f"Meta transport error: {type(exc).__name__}")
            logger.warning("Ambiguous Meta transport error for payload type=%s", payload.get("type"))
            return MetaDispatchResult(status="AMBIGUOUS_TIMEOUT", error_detail=err)

        status_code = response.status_code
        if status_code >= 400:
            try:
                raw_err_body = response.json()
                err_body = self._redact_value(raw_err_body)
            except Exception:
                err_body = {"raw_text": self._redact(response.text[:300])}
            err_msg = self._redact(f"Meta API HTTP {status_code}")
            if isinstance(err_body, dict) and isinstance(err_body.get("error"), dict):
                meta_err = err_body["error"]
                code = meta_err.get("code", "")
                message = self._redact(str(meta_err.get("message", "")))
                err_msg = f"Meta API HTTP {status_code} (code={code}): {message}".strip()

            # HTTP 5xx is ambiguous (Meta may have processed the request before proxy/server error);
            # HTTP 4xx is a definitive client/API rejection.
            classification: Literal["REJECTED", "AMBIGUOUS_TIMEOUT"] = (
                "AMBIGUOUS_TIMEOUT" if status_code >= 500 else "REJECTED"
            )
            logger.error("Meta API error HTTP %s (classified=%s)", status_code, classification)
            return MetaDispatchResult(
                status=classification,
                status_code=status_code,
                api_response=err_body if isinstance(err_body, dict) else {"error": err_body},
                error_detail=err_msg[:500],
            )

        try:
            data = response.json()
        except Exception:
            logger.error("Meta API returned malformed JSON on HTTP %s (classified=AMBIGUOUS_TIMEOUT)", status_code)
            return MetaDispatchResult(
                status="AMBIGUOUS_TIMEOUT",
                status_code=status_code,
                api_response={"raw_text": self._redact(response.text[:300])},
                error_detail="Malformed JSON response from Meta Graph API.",
            )

        if not isinstance(data, dict):
            return MetaDispatchResult(
                status="AMBIGUOUS_TIMEOUT",
                status_code=status_code,
                api_response={"raw_value": self._redact_value(data)},
                error_detail="Unexpected non-object JSON response from Meta Graph API.",
            )

        messages = data.get("messages")
        if (
            not isinstance(messages, list)
            or not messages
            or not isinstance(messages[0], dict)
            or not isinstance(messages[0].get("id"), str)
            or not messages[0]["id"].strip()
        ):
            logger.error("Meta API HTTP %s response missing outbound WAMID (classified=AMBIGUOUS_TIMEOUT).", status_code)
            return MetaDispatchResult(
                status="AMBIGUOUS_TIMEOUT",
                status_code=status_code,
                api_response=self._redact_value(data),
                error_detail="Meta API response missing outbound WAMID.",
            )

        return MetaDispatchResult(
            status="ACCEPTED",
            outbound_wamid=messages[0]["id"].strip(),
            status_code=status_code,
            api_response=data,
        )

    # ── Convenience builders (preserved for direct unit test compatibility) ───

    async def _post_message(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        result = await self.send_raw_payload(payload)
        if result.status == "ACCEPTED" and result.api_response is not None:
            return result.api_response
        return {"error": result.error_detail, "status_code": result.status_code, "dispatch_status": result.status}

    async def send_text(self, to: str, text: str, preview_url: bool = False) -> Dict[str, Any]:
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"preview_url": preview_url, "body": text},
        }
        return await self._post_message(payload)

    async def send_interactive_buttons(
        self,
        to: str,
        body_text: str,
        buttons: List[Dict[str, str]],
        header_text: Optional[str] = None,
        footer_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        formatted_buttons = [
            {"type": "reply", "reply": {"id": btn["id"], "title": btn["title"][:20]}}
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
        return await self._post_message(payload)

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
            "action": {"button": button_label[:20], "sections": sections},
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
        return await self._post_message(payload)

    async def send_document(
        self,
        to: str,
        document_url: str,
        filename: str,
        caption: Optional[str] = None,
    ) -> Dict[str, Any]:
        doc_payload: Dict[str, Any] = {"link": document_url, "filename": filename}
        if caption:
            doc_payload["caption"] = caption

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "document",
            "document": doc_payload,
        }
        return await self._post_message(payload)
