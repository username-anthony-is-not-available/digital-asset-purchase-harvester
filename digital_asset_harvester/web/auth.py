"""Authentication helpers for the single-user web interface."""

import base64
import hashlib
import hmac
import os
import secrets
import time
from typing import Optional

AUTH_COOKIE_NAME = "dap_web_session"
SESSION_TTL_SECONDS = 12 * 60 * 60

_configured_token = os.environ.get("DAP_WEB_AUTH_TOKEN")
if _configured_token and len(_configured_token) < 32:
    raise ValueError("DAP_WEB_AUTH_TOKEN must contain at least 32 characters")

AUTH_TOKEN_GENERATED = not _configured_token
AUTH_TOKEN = _configured_token or secrets.token_urlsafe(32)


def verify_auth_token(candidate: str) -> bool:
    """Compare a submitted login token without leaking timing information."""
    return isinstance(candidate, str) and hmac.compare_digest(candidate, AUTH_TOKEN)


def create_session_token(now: Optional[float] = None) -> str:
    """Create a signed session token that expires after the configured TTL."""
    expires_at = int((time.time() if now is None else now) + SESSION_TTL_SECONDS)
    payload = f"{expires_at}.{secrets.token_urlsafe(18)}"
    signature = hmac.new(AUTH_TOKEN.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"{payload}.{encoded_signature}"


def verify_session_token(token: Optional[str], now: Optional[float] = None) -> bool:
    """Verify session integrity and expiry; malformed cookies fail closed."""
    if not token:
        return False

    try:
        expires_at_text, nonce, supplied_signature = token.split(".", 2)
        expires_at = int(expires_at_text)
    except (AttributeError, TypeError, ValueError):
        return False

    current_time = time.time() if now is None else now
    if not nonce or expires_at <= current_time or expires_at > current_time + SESSION_TTL_SECONDS + 60:
        return False

    payload = f"{expires_at_text}.{nonce}"
    signature = hmac.new(AUTH_TOKEN.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    expected_signature = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return hmac.compare_digest(supplied_signature, expected_signature)
