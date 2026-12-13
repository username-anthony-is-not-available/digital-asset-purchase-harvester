"""Tests for email-processing logging (issue #220)."""

import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest.mock import patch

from digital_asset_harvester.ingest import email_parser
from digital_asset_harvester.ingest.email_parser import decode_header_value, extract_body
from digital_asset_harvester.ingest.mbox_reader import MboxDataExtractor, MboxEmailsIterable

PARSER_LOGGER = "digital_asset_harvester.ingest.email_parser"
MBOX_LOGGER = "digital_asset_harvester.ingest.mbox_reader"


def test_header_decode_failure_is_logged_without_value(caplog):
    with patch.object(email_parser, "decode_header", side_effect=ValueError("bad header")):
        with caplog.at_level(logging.WARNING, logger=PARSER_LOGGER):
            assert decode_header_value("=?utf-8?q?secret_subject?=") == "=?utf-8?q?secret_subject?="
    assert "Failed to decode email header" in caplog.text
    assert "secret_subject" not in caplog.text


def test_html_fallback_is_logged(caplog):
    msg = MIMEText("<html><body>HTML only</body></html>", "html")
    with caplog.at_level(logging.DEBUG, logger=PARSER_LOGGER):
        assert extract_body(msg) == "HTML only"
    assert "falling back to stripped HTML" in caplog.text


def test_missing_body_is_logged(caplog):
    msg = MIMEMultipart("alternative")
    msg.attach(MIMEText("", "plain"))
    with caplog.at_level(logging.DEBUG, logger=PARSER_LOGGER):
        assert extract_body(msg) == ""
    assert "no usable text/plain or text/html body" in caplog.text


def test_mbox_iteration_logs_counts(mbox_file_path, caplog):
    reader = MboxDataExtractor(mbox_file_path)
    with caplog.at_level(logging.INFO, logger=MBOX_LOGGER):
        emails = list(reader.extract_emails())
    assert len(emails) == 10
    assert "Reading 10 message(s) from mbox" in caplog.text
    assert "10 message(s) parsed, 0 skipped" in caplog.text


def test_mbox_unparseable_message_is_logged_and_skipped(mbox_file_path, caplog):
    iterable = MboxEmailsIterable(mbox_file_path, raw=False)
    real = list(iterable.mbox)
    with patch(
        "digital_asset_harvester.ingest.mbox_reader.message_to_dict",
        side_effect=[ValueError("boom")] + [lambda m: {"subject": "ok"}] * (len(real) - 1),
    ):
        with caplog.at_level(logging.WARNING, logger=MBOX_LOGGER):
            emails = list(iterable)
    assert len(emails) == len(real) - 1
    assert "Skipping message 1/10" in caplog.text


def test_mbox_open_failure_is_warning_not_debug(tmp_path, caplog):
    with patch("mailbox.mbox", side_effect=OSError("permission denied")):
        reader = MboxDataExtractor(str(tmp_path / "secret.mbox"))
        with caplog.at_level(logging.WARNING, logger=MBOX_LOGGER):
            assert len(reader) == 0
    assert "Could not read mbox secret.mbox" in caplog.text
