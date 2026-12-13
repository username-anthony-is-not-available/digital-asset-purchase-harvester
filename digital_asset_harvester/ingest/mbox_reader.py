import logging
import mailbox
from typing import Any, Generator, Optional

from .email_parser import message_to_dict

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
            logger.debug(f"Error getting mbox length: {e}")
            return 0

    def extract_emails(self, raw: bool = False) -> Any:
        """Returns an iterable that yields emails from the mbox file."""
        try:
            opened = self._open()
        except Exception as e:
            logger.debug(f"Error opening mbox: {e}")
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
            logger.debug(f"Error opening mbox: {e}")
            self.mbox = []

    def __len__(self) -> int:
        try:
            return len(self.mbox)
        except Exception:
            return 0

    def __iter__(self) -> Generator[Any, None, None]:
        for message in self.mbox:
            if self.raw:
                yield message.as_string()
            else:
                yield message_to_dict(message)
