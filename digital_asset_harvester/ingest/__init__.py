"""Email ingestion utilities."""

from .gmail_client import GmailClient
from .imap_client import ImapClient
from .mbox_reader import MboxDataExtractor
from .mbox_validation import MboxValidationIssue, MboxValidationResult, validate_mbox_file
from .outlook_client import OutlookClient

__all__ = [
    "MboxDataExtractor",
    "MboxValidationIssue",
    "MboxValidationResult",
    "validate_mbox_file",
    "ImapClient",
    "GmailClient",
    "OutlookClient",
]
