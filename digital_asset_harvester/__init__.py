"""Digital Asset Purchase Harvester package."""

__version__ = "0.1.0"

from .config import HarvesterSettings, get_settings, get_settings_with_overrides, reload_settings
from .ingest.eml_reader import EmlDataExtractor
from .ingest.mbox_data_extractor import MboxDataExtractor
from .llm import get_llm_client
from .output.csv_writer import validate_purchase_csv, write_purchase_data_to_csv
from .processing.email_purchase_extractor import EmailPurchaseExtractor
from .prompts import PromptManager, PromptTemplate
from .telemetry import MetricsTracker, StructuredLoggerAdapter, StructuredLoggerFactory, log_event
from .validation import PurchaseRecord, PurchaseValidator, ValidationIssue

__all__ = [
    "EmailPurchaseExtractor",
    "HarvesterSettings",
    "get_llm_client",
    "MboxDataExtractor",
    "EmlDataExtractor",
    "PurchaseRecord",
    "PurchaseValidator",
    "PromptManager",
    "PromptTemplate",
    "StructuredLoggerAdapter",
    "StructuredLoggerFactory",
    "get_settings",
    "get_settings_with_overrides",
    "log_event",
    "reload_settings",
    "validate_purchase_csv",
    "write_purchase_data_to_csv",
    "ValidationIssue",
    "MetricsTracker",
    "__version__",
]
