"""
WhatsApp module security — HMAC-SHA256 webhook signature verification
and internal cron-secret authentication.
"""

import hashlib
import hmac
import logging

logger = logging.getLogger(__name__)


def verify_meta_signature(
    payload_bytes: bytes,
    signature_header: str | None,
    app_secret: str,
    environment: str = "development",
) -> bool:
    """
    Verify the X-Hub-Signature-256 header sent by Meta using the application secret.

    Fail-closed in production: if environment == 'production' and app_secret is
    missing/empty, verification ALWAYS returns False.
    In non-production environments, missing app_secret logs a warning and allows
    local test execution without live Meta credentials.
    """
    is_production = (environment or "").strip().lower() == "production"

    if not app_secret or not app_secret.strip():
        if is_production:
            logger.error("WHATSAPP_APP_SECRET is missing in production; rejecting webhook request (fail-closed).")
            return False
        logger.warning("WHATSAPP_APP_SECRET is not configured in %s mode. Webhook signature verification bypassed.", environment)
        return True

    if not signature_header or not signature_header.strip():
        logger.warning("Missing X-Hub-Signature-256 header in incoming Meta webhook.")
        return False

    prefix = "sha256="
    if not signature_header.startswith(prefix):
        logger.warning("Malformed X-Hub-Signature-256 header: does not start with 'sha256='.")
        return False

    expected_hash = signature_header[len(prefix):].strip()
    if not expected_hash:
        logger.warning("Empty hash in X-Hub-Signature-256 header.")
        return False

    computed_hash = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=payload_bytes,
        digestmod=hashlib.sha256,
    ).hexdigest()

    is_valid = hmac.compare_digest(computed_hash.lower(), expected_hash.lower())
    if not is_valid:
        logger.warning("Meta webhook HMAC signature mismatch.")
    return is_valid


def verify_cron_secret(provided_secret: str | None, expected_secret: str) -> bool:
    """
    Verify the X-Cron-Secret header for internal processing/recovery endpoints.
    Always fails closed when expected_secret is empty or missing.
    """
    if not expected_secret or not expected_secret.strip():
        logger.error("WHATSAPP_CRON_SECRET is not configured; rejecting internal processing request.")
        return False

    if not provided_secret or not provided_secret.strip():
        logger.warning("Missing X-Cron-Secret header on internal processing request.")
        return False

    return hmac.compare_digest(provided_secret.strip().encode("utf-8"), expected_secret.strip().encode("utf-8"))
