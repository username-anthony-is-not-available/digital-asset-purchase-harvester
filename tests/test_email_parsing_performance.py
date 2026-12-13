"""Tests for email parsing performance work (issue #218).

Behaviour must be unchanged; the wins are a header-decode fast path,
precompiled HTML-stripping regexes, and opening the mbox once instead of
once for len() and again for iteration.
"""

from unittest.mock import patch

from digital_asset_harvester.ingest import email_parser
from digital_asset_harvester.ingest.email_parser import decode_header_value, strip_html_tags
from digital_asset_harvester.ingest.mbox_reader import MboxDataExtractor


def test_plain_header_skips_rfc2047_decoder():
    with patch.object(email_parser, "decode_header", side_effect=AssertionError("decoder called")):
        assert decode_header_value("Your Coinbase purchase") == "Your Coinbase purchase"


def test_encoded_header_still_decoded():
    assert decode_header_value("=?utf-8?q?Your_Coinbase_purchase?=") == "Your Coinbase purchase"


def test_strip_html_tags_unchanged():
    html = "<script>x</script><p>Fish &amp; Chips</p><br><div>Line 2</div>"
    assert strip_html_tags(html) == "Fish & Chips\n\nLine 2"


def test_mbox_opened_once_for_len_and_iteration(mbox_file_path):
    reader = MboxDataExtractor(mbox_file_path)
    with patch(
        "digital_asset_harvester.ingest.mbox_reader.mailbox.mbox", wraps=__import__("mailbox").mbox
    ) as mock_open:
        assert len(reader) == 10
        emails = list(reader.extract_emails())
        assert len(emails) == 10
        assert mock_open.call_count == 1
