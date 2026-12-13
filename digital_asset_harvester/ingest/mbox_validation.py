"""Schema validation for input mbox files.

Flags incompatible or malformed input before email processing starts, so a
wrong file (a single .eml, a text file renamed to .mbox, a truncated export)
is reported up front instead of silently yielding zero purchases.
"""

from __future__ import annotations

import logging
import mailbox
import os
from dataclasses import dataclass, field
from typing import List, Optional

logger = logging.getLogger(__name__)

# Headers every message in a well-formed mbox is expected to carry. A missing
# From makes a message unusable for purchase extraction (error); missing
# Subject/Date degrades extraction but does not block it (warning).
REQUIRED_HEADERS = ("From",)
EXPECTED_HEADERS = ("Subject", "Date")

# Header checks parse each message, so bound them: file-level format plus a
# sample of messages establishes compatibility without re-parsing a huge
# mailbox that processing is about to read anyway.
DEFAULT_MAX_MESSAGES_CHECKED = 100


@dataclass(frozen=True)
class MboxValidationIssue:
    """One validation problem. message_index is 1-based; None = file level."""

    message_index: Optional[int]
    field: str
    message: str

    def __str__(self) -> str:
        where = f"message {self.message_index}" if self.message_index else "file"
        return f"{where}: {self.field}: {self.message}"


@dataclass(frozen=True)
class MboxValidationResult:
    message_count: int
    errors: List[MboxValidationIssue] = field(default_factory=list)
    warnings: List[MboxValidationIssue] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors

    def log(self, source: str) -> None:
        """Log every issue against a display name (basename, never contents)."""
        for issue in self.errors:
            logger.warning("Mbox validation error in %s: %s", source, issue)
        for issue in self.warnings:
            logger.warning("Mbox validation warning in %s: %s", source, issue)


def validate_mbox_file(
    path: str,
    max_messages_checked: int = DEFAULT_MAX_MESSAGES_CHECKED,
) -> MboxValidationResult:
    """Validate that `path` is a compatible mbox file.

    Checks, in order: the file exists and is non-empty; it starts with an
    mbox ``From `` separator line; the mailbox parser finds at least one
    message; and sampled messages carry the required/expected headers and
    parse without defects.
    """
    errors: List[MboxValidationIssue] = []
    warnings: List[MboxValidationIssue] = []

    if not os.path.isfile(path):
        errors.append(MboxValidationIssue(None, "file", "mbox file does not exist or is not a file"))
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    if os.path.getsize(path) == 0:
        errors.append(MboxValidationIssue(None, "file", "mbox file is empty"))
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    try:
        with open(path, "rb") as f:
            first_line = f.readline()
    except OSError as e:
        errors.append(MboxValidationIssue(None, "file", f"cannot read mbox file: {e}"))
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    if not first_line.startswith(b"From "):
        errors.append(
            MboxValidationIssue(
                None,
                "format",
                "file does not start with an mbox 'From ' separator line; "
                "it may be a single .eml message or another format",
            )
        )
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    try:
        mbox = mailbox.mbox(path)
        message_count = len(mbox)
    except Exception as e:
        errors.append(MboxValidationIssue(None, "format", f"mailbox parser failed: {e}"))
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    if message_count == 0:
        errors.append(MboxValidationIssue(None, "format", "no messages found in mbox file"))
        return MboxValidationResult(message_count=0, errors=errors, warnings=warnings)

    for index, message in enumerate(mbox, start=1):
        if index > max_messages_checked:
            break
        headers = {key.lower() for key in message.keys()}
        if not headers:
            errors.append(MboxValidationIssue(index, "headers", "message has no headers"))
            continue
        for header in REQUIRED_HEADERS:
            if header.lower() not in headers:
                errors.append(MboxValidationIssue(index, header, f"missing required {header} header"))
        for header in EXPECTED_HEADERS:
            if header.lower() not in headers:
                warnings.append(MboxValidationIssue(index, header, f"missing {header} header"))
        for defect in message.defects:
            warnings.append(MboxValidationIssue(index, "parse", f"parse defect: {type(defect).__name__}"))

    return MboxValidationResult(message_count=message_count, errors=errors, warnings=warnings)
