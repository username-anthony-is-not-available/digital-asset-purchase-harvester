import email
import logging
import re
from email.header import decode_header, make_header
from typing import Any, Dict

logger = logging.getLogger(__name__)


# Precompiled once at import: strip_html_tags runs per HTML email body, and
# re-compiling (or relying on the re cache) on every call is wasted work when
# processing large mbox files.
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_BLOCK_TAG_RE = re.compile(r"<(p|br|div|tr|h1|h2|h3|h4|h5|h6)[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_BLANK_LINES_RE = re.compile(r"\n\s*\n")


def decode_header_value(value: str) -> str:
    """Safely decodes email header values."""
    if not value:
        return ""
    if "=?" not in value:
        # Fast path: no RFC 2047 encoded-word, so decode_header/make_header
        # would return the value unchanged. This is the common case and runs
        # three times per email (subject/from/date).
        return str(value)
    try:
        return str(make_header(decode_header(value)))
    except (ValueError, TypeError, HeaderParseError) as e:
        # Do not log the header value itself: subjects/senders are user data.
        logger.warning("Failed to decode email header (%s); using raw value", type(e).__name__)
        return str(value)


class HeaderParseError(Exception):
    """Exception raised for errors during header parsing."""

    pass


def strip_html_tags(html: str) -> str:
    """Basic HTML tag stripping using regex."""
    # Remove script and style elements
    html = _SCRIPT_STYLE_RE.sub("", html)
    # Replace common block elements with newlines to preserve some structure
    html = _BLOCK_TAG_RE.sub("\n", html)
    # Remove all remaining tags
    text = _TAG_RE.sub("", html)
    # Unescape common entities
    text = (
        text.replace("&nbsp;", " ")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&amp;", "&")
        .replace("&quot;", '"')
    )
    # Cleanup whitespace
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


def extract_body(message: email.message.Message) -> str:
    """Extracts the body from an email message, falling back to HTML if plain text is missing."""
    html_content = ""

    if message.is_multipart():
        for part in message.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition") or "")

            if "attachment" in content_disposition:
                continue

            if content_type == "text/plain":
                try:
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        plain_text = payload.decode(charset, errors="ignore")
                        if plain_text.strip():
                            return plain_text
                except (UnicodeDecodeError, AttributeError) as e:
                    logger.warning("Failed to decode text/plain part (%s); trying other parts", type(e).__name__)
            elif content_type == "text/html" and not html_content:
                try:
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        html_content = payload.decode(charset, errors="ignore")
                except (UnicodeDecodeError, AttributeError) as e:
                    logger.warning("Failed to decode text/html part (%s)", type(e).__name__)
    else:
        content_type = message.get_content_type()
        body = ""
        try:
            payload = message.get_payload(decode=True)
            if payload:
                charset = message.get_content_charset() or "utf-8"
                body = payload.decode(charset, errors="ignore")
        except (UnicodeDecodeError, AttributeError) as e:
            logger.warning("Failed to decode %s body (%s)", content_type, type(e).__name__)

        if content_type == "text/plain":
            return body
        elif content_type == "text/html":
            html_content = body

    if html_content.strip():
        logger.debug("No usable text/plain part; falling back to stripped HTML body")
        return strip_html_tags(html_content)

    logger.debug("Email has no usable text/plain or text/html body")
    return ""


def message_to_dict(message: email.message.Message) -> Dict[str, Any]:
    """Converts an email.message.Message to a dictionary."""
    return {
        "subject": decode_header_value(message.get("subject", "")),
        "sender": decode_header_value(message.get("from", "")),
        "date": decode_header_value(message.get("date", "")),
        "body": extract_body(message),
        "message_id": message.get("Message-ID", ""),
    }
