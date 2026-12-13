"""Tests for mbox input schema validation (issue #221)."""

import logging

from digital_asset_harvester.ingest.mbox_reader import MboxDataExtractor
from digital_asset_harvester.ingest.mbox_validation import validate_mbox_file

VALID_MBOX = """From MAILER-DAEMON Mon Nov 12 11:30:00 2023
From: Coinbase <no-reply@coinbase.com>
Subject: Your Coinbase purchase of 0.001 BTC
Date: Mon, 12 Nov 2023 11:30:00 +0000

You successfully purchased 0.001 BTC for $100.00 USD.
"""


def test_valid_mbox_passes(mbox_file_path):
    result = validate_mbox_file(mbox_file_path)
    assert result.valid
    assert result.message_count == 10
    assert result.errors == []


def test_valid_single_message_mbox(tmp_path):
    path = tmp_path / "one.mbox"
    path.write_text(VALID_MBOX)
    result = validate_mbox_file(str(path))
    assert result.valid
    assert result.message_count == 1


def test_missing_file_is_error(tmp_path):
    result = validate_mbox_file(str(tmp_path / "nope.mbox"))
    assert not result.valid
    assert result.message_count == 0
    assert "does not exist" in result.errors[0].message


def test_empty_file_is_error(tmp_path):
    path = tmp_path / "empty.mbox"
    path.write_text("")
    result = validate_mbox_file(str(path))
    assert not result.valid
    assert result.errors[0].message == "mbox file is empty"


def test_non_mbox_content_is_flagged_before_processing(tmp_path):
    path = tmp_path / "renamed.mbox"
    path.write_text("dummy content\nnot an mbox at all\n")
    result = validate_mbox_file(str(path))
    assert not result.valid
    assert result.errors[0].field == "format"
    assert "'From ' separator" in result.errors[0].message


def test_single_eml_is_flagged(tmp_path):
    path = tmp_path / "one.mbox"
    path.write_text("From: a@example.com\nSubject: Hi\n\nBody\n")
    result = validate_mbox_file(str(path))
    assert not result.valid
    assert result.errors[0].field == "format"


def test_missing_from_header_is_error_missing_subject_date_are_warnings(tmp_path):
    path = tmp_path / "sparse.mbox"
    path.write_text("From MAILER-DAEMON Mon Nov 12 11:30:00 2023\nX-Custom: 1\n\nBody\n")
    result = validate_mbox_file(str(path))
    assert not result.valid
    assert {(i.message_index, i.field) for i in result.errors} == {(1, "From")}
    assert {i.field for i in result.warnings} == {"Subject", "Date"}


def test_extractor_validate_logs_issues(tmp_path, caplog):
    path = tmp_path / "bad.mbox"
    path.write_text("dummy content\n")
    reader = MboxDataExtractor(str(path))
    with caplog.at_level(logging.WARNING, logger="digital_asset_harvester.ingest.mbox_validation"):
        result = reader.validate()
    assert not result.valid
    assert "Mbox validation error in bad.mbox" in caplog.text
