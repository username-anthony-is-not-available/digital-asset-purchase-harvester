"""Tests for CSV output validation (issue #217)."""

import csv
import os
from decimal import Decimal

import pytest

from digital_asset_harvester.output.csv_writer import (
    CSV_HEADER,
    CsvValidationError,
    validate_purchase_csv,
    validate_purchase_records,
    write_purchase_data_to_csv,
)
from digital_asset_harvester.validation import PurchaseRecord

VALID = {
    "total_spent": "100.00",
    "currency": "USD",
    "amount": "0.01",
    "item_name": "BTC",
    "vendor": "Coinbase",
    "purchase_date": "2024-01-10",
    "transaction_id": "TX1",
    "transaction_type": "buy",
    "fee_amount": "1.00",
    "fee_currency": "USD",
    "extraction_notes": "",
}


def test_valid_records_pass_validation():
    assert validate_purchase_records([VALID]) == []


def test_invalid_record_reports_row_and_field():
    bad = dict(VALID, amount="-1", vendor="")
    issues = validate_purchase_records([VALID, bad])
    assert {(i.row, i.field) for i in issues} == {(2, "amount"), (2, "vendor")}


def test_write_rejects_invalid_records_without_creating_file(tmp_path):
    filepath = os.path.join(tmp_path, "purchases.csv")
    with pytest.raises(CsvValidationError) as excinfo:
        write_purchase_data_to_csv(filepath, [dict(VALID, currency="US DOLLARS")])
    assert excinfo.value.issues[0].field == "currency"
    assert not os.path.exists(filepath)


def test_write_validate_false_writes_incomplete_records(tmp_path):
    filepath = os.path.join(tmp_path, "purchases.csv")
    write_purchase_data_to_csv(filepath, [dict(VALID, vendor="")], validate=False)
    assert os.path.exists(filepath)


def test_generated_csv_validates_clean(tmp_path):
    filepath = os.path.join(tmp_path, "purchases.csv")
    record = PurchaseRecord(
        total_spent=Decimal("123.45"),
        currency="USD",
        amount=Decimal("0.01"),
        item_name="BTC",
        vendor="Coinbase",
        purchase_date="2024-01-10 10:00:00 UTC",
    )
    write_purchase_data_to_csv(filepath, [record])
    assert validate_purchase_csv(filepath) == []


def test_validate_csv_flags_bad_header(tmp_path):
    filepath = os.path.join(tmp_path, "purchases.csv")
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["wrong", "header"])
        writer.writerow(["1", "2"])
    issues = validate_purchase_csv(filepath)
    assert len(issues) == 1
    assert issues[0].field == "header"


def test_validate_csv_flags_wrong_width_and_invalid_row(tmp_path):
    filepath = os.path.join(tmp_path, "purchases.csv")
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADER)
        writer.writerow(["only", "three", "cells"])
        writer.writerow([dict(VALID, amount="0")[field] for field in CSV_HEADER])
    issues = validate_purchase_csv(filepath)
    assert (2, "row") in {(i.row, i.field) for i in issues}
    assert (3, "amount") in {(i.row, i.field) for i in issues}


def test_validate_csv_missing_and_empty_file(tmp_path):
    assert validate_purchase_csv(str(tmp_path / "nope.csv"))[0].field == "file"
    empty = tmp_path / "empty.csv"
    empty.write_text("")
    assert validate_purchase_csv(str(empty))[0].message == "CSV file is empty"
