"""Output utilities for digital_asset_harvester."""

from .csv_writer import (
    CSV_HEADER,
    CsvValidationError,
    CsvValidationIssue,
    validate_purchase_csv,
    validate_purchase_records,
    write_purchase_data_to_csv,
)

__all__ = [
    "CSV_HEADER",
    "CsvValidationError",
    "CsvValidationIssue",
    "validate_purchase_csv",
    "validate_purchase_records",
    "write_purchase_data_to_csv",
]

# Koinly writer is optional and not yet implemented
try:
    from .koinly_writer import KoinlyReportGenerator, write_purchase_data_to_koinly_csv

    __all__.extend(["KoinlyReportGenerator", "write_purchase_data_to_koinly_csv"])
except ImportError:
    pass
