import logging
import mailbox
import os
from typing import Any, Generator, Optional

from .email_parser import message_to_dict
from .mbox_validation import MboxValidationResult, validate_mbox_file

logger = logging.getLogger(__name__)


class MboxDataExtractor:
    """Extracts data from an mbox file.

    The underlying mailbox is opened lazily and shared between __len__ and
    extract_emails(): mailbox.mbox() builds a table of contents by scanning
    the whole file, and callers typically ask for the length (progress
    totals) before iterating, so opening it twice doubled that scan on
    large mbox files.
    """

    def __init__(self, mbox_file: str):
        self.mbox_file = mbox_file
        self._mbox: Optional[Any] = None

    def _open(self) -> Any:
        if self._mbox is None:
            self._mbox = mailbox.mbox(self.mbox_file)
        return self._mbox

    def __len__(self) -> int:
        """Returns the number of messages in the mbox file."""
        try:
            return len(self._open())
        except Exception as e:
            logger.warning("Could not read mbox %s to count messages: %s", os.path.basename(self.mbox_file), e)
            return 0

    def validate(self) -> MboxValidationResult:
        """Validate the mbox file's format/schema before processing it."""
        result = validate_mbox_file(self.mbox_file)
        result.log(os.path.basename(self.mbox_file))
        return result

    def extract_emails(self, raw: bool = False) -> Any:
        """Returns an iterable that yields emails from the mbox file."""
        try:
            opened = self._open()
        except Exception as e:
            logger.warning("Could not open mbox %s: %s", os.path.basename(self.mbox_file), e)
            opened = []
        return MboxEmailsIterable(self.mbox_file, raw, mbox=opened)


class MboxEmailsIterable:
    """Iterable for mbox emails that supports len()."""

    def __init__(self, mbox_file: str, raw: bool, mbox: Optional[Any] = None):
        self.mbox_file = mbox_file
        self.raw = raw
        if mbox is not None:
            self.mbox = mbox
            return
        try:
            self.mbox = mailbox.mbox(self.mbox_file)
        except Exception as e:
            logger.warning("Could not open mbox %s: %s", os.path.basename(self.mbox_file), e)
            self.mbox = []

    def __len__(self) -> int:
        try:
            return len(self.mbox)
        except Exception:
            return 0

    def __iter__(self) -> Generator[Any, None, None]:
        total = len(self)
        logger.info(
            "Reading %d message(s) from mbox %s (raw=%s)",
            total,
            os.path.basename(self.mbox_file),
            self.raw,
        )
        parsed = 0
        skipped = 0
        for index, message in enumerate(self.mbox, start=1):
            try:
                email = message.as_string() if self.raw else message_to_dict(message)
            except Exception as e:
                # One malformed message should not lose the rest of the file;
                # log its position so it can be found and inspected.
                skipped += 1
                logger.warning(
                    "Skipping message %d/%d in %s: failed to parse (%s: %s)",
                    index,
                    total,
                    os.path.basename(self.mbox_file),
                    type(e).__name__,
                    e,
                )
                continue
            parsed += 1
            yield email
        logger.info(
            "Finished mbox %s: %d message(s) parsed, %d skipped",
            os.path.basename(self.mbox_file),
            parsed,
            skipped,
        )
