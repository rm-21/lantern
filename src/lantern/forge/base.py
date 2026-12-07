"""The forge interface: the calls, plain types and typed errors shared by the service and the CLI (DESIGN.md §8.3).

A forge stores threads. Each thread is one question about a passage of a note, followed by its
messages. The forge returns message text raw, with its own hidden blocks removed; turning it into
safe HTML is the caller's job.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from lantern import space

META_VERSION = 1
"""The version of :class:`ThreadMeta` a forge writes; fields are only ever added."""
READER = "you"
"""The author of messages written on the page, and of any message without an author."""
AUTHOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
"""A name a message can be written as (``--as``, ``LANTERN_AGENT``); match it with ``fullmatch``."""


def author_problem(name: str) -> str | None:
    """Say what keeps ``name`` from being a message's author (:data:`AUTHOR`), if anything."""
    if AUTHOR.fullmatch(name) is None:
        return "a name is 1 to 40 letters, digits, '.', '_' and '-', starting with a letter or digit"
    return None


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

    @property
    def said(self) -> str:
        """How it was closed, as page and CLI say it: ``done``, ``updated in <short commit>``, ``resolved: …``."""
        if self.how == "done":
            return "done"
        if self.commit is not None:
            return f"updated in {self.commit[:7]}"
        return f"resolved: {self.note}" if self.note else "resolved"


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
    """No thread has that number, or no file has that name.

    An issue that isn't a Lantern thread counts as no thread.
    """


class Forge(Protocol):
    """A place that stores threads. Every call may raise :class:`ForgeError` or one of its kinds."""

    def setup(self) -> None:
        """Make what the forge needs before the first thread, if it is missing (GitHub: the ``lantern`` label)."""
        ...

    def threads(self, project: str | None) -> list[Thread]:
        """Every thread, open and closed, on the project's notes, or on every project's for None."""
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

    def add_file(self, name: str, data: bytes) -> None:
        """Keep a file attached to a thread under ``name`` (:mod:`lantern.attachments`); again, it does nothing."""
        ...

    def file(self, name: str) -> bytes:
        """A file kept with :meth:`add_file`; raises :class:`NotFoundError` when there is none with that name."""
        ...

    def health(self) -> Health:
        """Check access to the forge and report when the token expires."""
        ...
