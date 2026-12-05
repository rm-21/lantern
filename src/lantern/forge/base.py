"""The forge interface: the calls, plain types and typed errors shared by the service and the CLI (DESIGN.md §8.3).

A forge stores threads. Each thread is one question about a passage of a note, followed by its
messages. The forge returns message text raw, with its own hidden blocks removed; turning it into
safe HTML is the caller's job.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from lantern import space

META_VERSION = 1
"""The version of :class:`ThreadMeta` a forge writes; fields are only ever added."""
READER = "you"
"""The author of messages written on the page, and of any message without an author."""


@dataclass(frozen=True)
class ThreadMeta:
    """Where a thread points: the passage of a note it is about (DESIGN.md §8.2, §8.3).

    Attributes:
        note: The note's key, ``<project>/<id>``.
        page: The note's page when the thread was started.
        commit: The notes repo's commit the site was built from then.
        heading: The text of the heading above the passage, or empty.
        quote: The passage, as rendered text.
        prefix: The text just before it, within its block.
        suffix: The text just after it, within its block.
        v: The version of this record.
    """

    note: str
    page: str
    commit: str
    heading: str
    quote: str
    prefix: str
    suffix: str
    v: int = META_VERSION

    @property
    def project(self) -> str:
        """The project the note belongs to."""
        return space.key_project(self.note)


@dataclass(frozen=True)
class Closure:
    """How a thread was closed (DESIGN.md §3.5).

    Attributes:
        how: ``done`` (closed on the page, or on GitHub without saying how) or ``resolved``.
        commit: For ``resolved``: the commit that updated the note, if one did.
        note: For ``resolved``: why it is resolved without an update.
    """

    how: Literal["done", "resolved"]
    commit: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Message:
    """One message in a thread.

    Attributes:
        author: Who wrote it: :data:`READER`, or the name an agent replied as.
        body: Its Markdown text, raw.
        created_at: When it was written, in UTC.
    """

    author: str
    body: str
    created_at: datetime


@dataclass(frozen=True)
class Thread:
    """A thread: the question about a passage, then its messages.

    Attributes:
        number: The thread's number at the forge.
        meta: The passage it is about.
        messages: The question first, then the messages, oldest first; never empty.
        closure: How it was closed; None while it is open.
    """

    number: int
    meta: ThreadMeta
    messages: tuple[Message, ...]
    closure: Closure | None = None

    @property
    def open(self) -> bool:
        """True until the thread is closed, and again once it is reopened."""
        return self.closure is None


@dataclass(frozen=True)
class Health:
    """What a forge says about its access.

    Attributes:
        token_expires_at: When the token stops working; None when it doesn't expire.
    """

    token_expires_at: datetime | None


class ForgeError(Exception):
    """The forge can't be reached or failed; the message says what happened."""


class RateLimitedError(ForgeError):
    """The forge refuses more calls for now."""

    def __init__(self, message: str, retry_at: datetime) -> None:
        """Say why, and when calls may start again.

        Args:
            message: What the forge said.
            retry_at: When calls may start again, in UTC.
        """
        super().__init__(message)
        self.retry_at = retry_at


class AuthFailedError(ForgeError):
    """The forge refused the token: it is missing, expired or lacks a permission."""


class NotFoundError(ForgeError):
    """No thread has that number (an issue that isn't a Lantern thread counts as none)."""


class Forge(Protocol):
    """A place that stores threads. Every call may raise :class:`ForgeError` or one of its kinds."""

    def threads(self, project: str) -> list[Thread]:
        """Every thread, open and closed, on the project's notes."""
        ...

    def thread(self, number: int) -> Thread:
        """One thread; raises :class:`NotFoundError` when there is none with that number."""
        ...

    def create(self, meta: ThreadMeta, body: str) -> Thread:
        """Start a thread with the reader's question."""
        ...

    def add_message(self, number: int, body: str, author: str) -> Message:
        """Add a message to a thread, open or closed."""
        ...

    def close(self, number: int, closure: Closure) -> Thread:
        """Close a thread, saying how."""
        ...

    def reopen(self, number: int) -> None:
        """Open a closed thread again."""
        ...

    def health(self) -> Health:
        """Check access to the forge and report when the token expires."""
        ...
