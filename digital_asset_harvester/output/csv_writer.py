"""CSV output helpers."""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Union

from ..validation.validators import PurchaseValidator

logger = logging.getLogger(__name__)

CSV_HEADER = [
    "total_spent",
    "currency",
    "amount",
    "item_name",
    "vendor",
    "purchase_date",
    "transaction_id",
    "transaction_type",
    "fee_amount",
    "fee_currency",
    "extraction_notes",
]


@dataclass(frozen=True)
class CsvValidationIssue:
    """One validation problem in a purchase CSV (row is 1-based; 0 = file level)."""

    row: int
    field: str
    message: str

    def __str__(self) -> str:
        where = f"row {self.row}" if self.row else "file"
        return f"{where}: {self.field}: {self.message}"


class CsvValidationError(ValueError):
    """Raised when purchase records fail CSV validation before export."""

    def __init__(self, issues: List[CsvValidationIssue]):
        self.issues = issues
        super().__init__("CSV validation failed: " + "; ".join(str(i) for i in issues))


def _record_to_dict(rec: Union[object, Dict[str, Any]]) -> Dict[str, Any]:
    if isinstance(rec, dict):
        data = {field: rec.get(field) for field in CSV_HEADER}
    else:
        data = {field: getattr(rec, field, None) for field in CSV_HEADER}
    if data.get("transaction_type") is None:
        data["transaction_type"] = "buy"
    return data


def validate_purchase_records(
    records: Iterable[Union[object, Dict[str, Any]]],
) -> List[CsvValidationIssue]:
    """Validate records against the purchase schema before they are exported.

    Reuses PurchaseValidator/PurchaseRecord, so the CSV can never contain a
    row the extractor itself would have rejected (non-positive amount,
    negative totals/fees, malformed currency, missing item/vendor/date).
    """
    issues: List[CsvValidationIssue] = []
    for row, rec in enumerate(records, start=1):
        for issue in PurchaseValidator.validate_raw(_record_to_dict(rec)):
            issues.append(CsvValidationIssue(row=row, field=issue.field, message=issue.message))
    return issues


def validate_purchase_csv(filepath: str, include_header: bool = True) -> List[CsvValidationIssue]:
    """Validate a generated purchase CSV file for consistency and integrity.

    Checks the header (when present), that every row has exactly the header
    width, that there are no blank rows, and that each row satisfies the
    purchase schema. Returns an empty list for a valid file.
    """
    issues: List[CsvValidationIssue] = []
    try:
        with open(filepath, newline="", encoding="utf-8") as csvfile:
            rows = list(csv.reader(csvfile))
    except OSError as e:
        return [CsvValidationIssue(row=0, field="file", message=f"cannot read CSV: {e}")]

    if not rows:
        return [CsvValidationIssue(row=0, field="file", message="CSV file is empty")]

    data_rows = rows
    first_data_row = 1
    if include_header:
        if rows[0] != CSV_HEADER:
            issues.append(
                CsvValidationIssue(row=1, field="header", message=f"expected header {CSV_HEADER}, got {rows[0]}")
            )
            return issues
        data_rows = rows[1:]
        first_data_row = 2
        if not data_rows:
            issues.append(CsvValidationIssue(row=0, field="file", message="CSV has a header but no data rows"))
            return issues

    records = []
    for offset, row in enumerate(data_rows):
        row_number = first_data_row + offset
        if not row or all(not cell.strip() for cell in row):
            issues.append(CsvValidationIssue(row=row_number, field="row", message="blank row"))
            continue
        if len(row) != len(CSV_HEADER):
            issues.append(
                CsvValidationIssue(
                    row=row_number,
                    field="row",
                    message=f"expected {len(CSV_HEADER)} columns, got {len(row)}",
                )
            )
            continue
        records.append((row_number, dict(zip(CSV_HEADER, row))))

    for row_number, record in records:
        for issue in PurchaseValidator.validate_raw(record):
            issues.append(CsvValidationIssue(row=row_number, field=issue.field, message=issue.message))
    return issues


def write_purchase_data_to_csv(
    filepath: str,
    records: Iterable[Union[object, Dict[str, Any]]],
    include_header: bool = True,
    validate: bool = True,
) -> None:
    """Write purchase records to a CSV file.

    - `records` can be an iterable of objects or dictionaries with the keys:
      `total_spent`, `currency`, `amount`, `item_name`, `vendor`, `purchase_date`,
      `transaction_id`, `transaction_type`, `fee_amount`, `fee_currency`, `extraction_notes`.
    - If `records` is empty, the function does not create a file.
    - With `validate` (the default) records are checked against the purchase
      schema before export and CsvValidationError is raised, without creating
      the file, if any record is invalid. Pass validate=False to write
      incomplete records verbatim (e.g. for manual review).
    """
    records_list = list(records)
    if not records_list:
        return

    if validate:
        issues = validate_purchase_records(records_list)
        if issues:
            for issue in issues:
                logger.warning("CSV validation issue before export: %s", issue)
            raise CsvValidationError(issues)

    def _fmt(val):
        if val is None:
            return ""
        return str(val)

    with open(filepath, "w", newline="", encoding="utf-8") as csvfile:
        writer = csv.writer(csvfile)
        if include_header:
            writer.writerow(CSV_HEADER)
        for rec in records_list:
            data = _record_to_dict(rec)
            writer.writerow([_fmt(data[field]) for field in CSV_HEADER])
