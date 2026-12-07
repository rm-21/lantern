"""Threads for the API: the checks, the cache and the write limits, over a forge (DESIGN.md §8.1, §8.4).

A project's threads are fetched when one of its pages asks, and kept for ``CACHE_FOR``; a write
makes that project's entry due again, kept to read while the forge is out. While the forge is
rate-limited no call is made until it allows calls again, and pages read what is cached. Every
forge failure other than a missing thread becomes :class:`UnavailableError`, saying why, and
``health`` reports it for ``/api/status``. A write counts towards the limits once it passes the
checks, whatever the forge then says. Files attached to threads are kept by the forge too, and a copy
of each, read or sent, in a folder of the service's own: named by their contents, they never change.

Beside the requests, :func:`maintain` sets the forge up and exports every thread once a day, keeping
``BACKUP_DAYS`` of exports: the forge holds the only live copy.
"""

import json
import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from lantern import attachments, auth, space
from lantern.forge.base import (
    READER,
    AuthFailedError,
    Closure,
    Forge,
    ForgeError,
    Message,
    NotFoundError,
    RateLimitedError,
    Thread,
    ThreadMeta,
)
from lantern.service.build_loop import Clock, Served
from lantern.site.model import NoteEntry

CACHE_FOR = timedelta(seconds=60)
"""How long a project's threads, and the forge's health, are kept before being asked again."""
BODY_BYTES = 10 * 1024
"""The longest message, in bytes of UTF-8."""
PASSAGE_CHARS = 500
"""The longest quote, and the longest prefix, suffix and heading around it."""
PASSAGE_FIELDS = ("quote", "prefix", "suffix", "heading")
"""The fields of a new thread that ``PASSAGE_CHARS`` limits."""
WRITE_LIMITS = ((timedelta(minutes=1), 20, "a minute"), (timedelta(days=1), 200, "a day"))
"""How many writes each span of time allows, with the span's name for messages."""
TOKEN_WARNING = timedelta(days=30)
"""How long before the token expires ``/api/status`` starts flagging it."""
FILES_REFUSED = "GitHub refused the service's token for files (expired, or lacking Contents read and write)"
"""Why a file wasn't kept, when GitHub refuses the token: keeping files takes more than threads do."""
CLOSED_ON_THE_PAGE = Closure(how="done")
"""How a thread closed with **Done** on the page is closed."""
BACKUP_DAYS = 30
"""How many days of exports are kept."""
BACKUP_VERSION = 1
"""The version of the export's format; fields are only ever added."""
UPKEEP_SECONDS = 60 * 60.0
"""How often :func:`maintain` looks for work: a missing export, or a setup that failed."""

_log = logging.getLogger(__name__)


class ThreadsError(Exception):
    """A threads request can't be done; the message says why, and ``retry_at`` when to try again, if known."""

    def __init__(self, message: str, retry_at: datetime | None = None) -> None:
        """Say why, and when to try again if that is known.

        Args:
            message: Why, and what fixes it.
            retry_at: When the request may work again, if known.
        """
        super().__init__(message)
        self.retry_at = retry_at


class InvalidRequestError(ThreadsError):
    """The request breaks a rule: an empty or too long field, or a page that isn't the note's."""


class NoSuchNoteError(ThreadsError):
    """The note isn't on the site being served."""


class NoSuchThreadError(ThreadsError):
    """No Lantern thread has that number."""


class NoSuchFileError(ThreadsError):
    """No file attached to a thread has that name."""


class TooManyWritesError(ThreadsError):
    """A write limit is reached; ``retry_at`` says when a write is allowed again."""


class UnavailableError(ThreadsError):
    """The forge can't be used now: rate-limited, the token refused, or unreachable."""


@dataclass(frozen=True)
class NewThread:
    """A thread to start, as the page sends it (DESIGN.md §8.1, §8.2).

    Attributes:
        note: The note's key, ``<project>/<id>``.
        page: The note's page, as the page knows it.
        quote: The passage, as rendered text.
        prefix: The text just before it, within its block.
        suffix: The text just after it, within its block.
        heading: The text of the heading above it, or empty.
        body: The reader's question.
    """

    note: str
    page: str
    quote: str
    prefix: str
    suffix: str
    heading: str
    body: str


@dataclass(frozen=True)
class Health:
    """What ``/api/status`` reports about threads.

    Attributes:
        ok: False while the forge is rate-limited, and once a call to it failed, until one works.
        token_expires_at: When the service's token expires; None when it doesn't, or isn't known yet.
        token_expires_soon: True within ``TOKEN_WARNING`` of that.
    """

    ok: bool
    token_expires_at: datetime | None
    token_expires_soon: bool


class Threads:
    """The threads API's rules, over a forge; safe to call from many request threads at once."""

    def __init__(self, forge: Forge, served: Callable[[], Served | None], clock: Clock, files: Path) -> None:
        """Nothing is asked of the forge until a request needs it.

        Args:
            forge: Where threads are stored.
            served: Gives the build being served, whose note index requests are checked against.
            clock: Gives the time, in UTC.
            files: The folder of the copies of attached files; made when the first is kept.
        """
        self._forge = forge
        self._files = files
        self._served = served
        self._now = clock
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[datetime, list[Thread]]] = {}
        self._generation: dict[str, int] = {}
        self._writes: deque[datetime] = deque()
        self._blocked_until: datetime | None = None
        self._problem: str | None = None
        self._health_at: datetime | None = None
        self._token_expires_at: datetime | None = None

    def for_note(self, note: str) -> list[Thread]:
        """Every thread, open and closed, on a note of the site being served.

        Raises:
            NoSuchNoteError: The note isn't on the site.
            UnavailableError: The forge can't be used and nothing is cached.
        """
        self._entry(note)
        project = space.key_project(note)
        now = self._now()
        with self._lock:
            cached = self._cache.get(project)
            generation = self._generation.get(project, 0)
        if cached is None or now - cached[0] >= CACHE_FOR:
            try:
                threads = self._call(lambda: self._forge.threads(project))
            except UnavailableError:
                if cached is None:
                    raise
                threads = cached[1]  # what was read before beats nothing while the forge is out
            else:
                with self._lock:
                    if self._generation.get(project, 0) == generation:  # no write made it due meanwhile
                        self._cache[project] = (now, threads)
        else:
            threads = cached[1]
        return [thread for thread in threads if thread.meta.note == note]

    def create(self, new: NewThread) -> Thread:
        """Start a thread on a passage of a note, with the reader's question.

        Raises:
            NoSuchNoteError: The note isn't on the site.
            InvalidRequestError: The page isn't the note's, or a field is empty or too long.
            TooManyWritesError: A write limit is reached.
            UnavailableError: The forge can't be used.
        """
        served, entry = self._entry(new.note)
        if new.page != entry.page:
            raise InvalidRequestError(f"page {new.page} isn't note {new.note}'s page: that is {entry.page}")
        if not new.quote.strip():
            raise InvalidRequestError("the quote is empty: select a passage")
        for name in PASSAGE_FIELDS:
            if len(getattr(new, name)) > PASSAGE_CHARS:
                raise InvalidRequestError(f"the {name} is over {PASSAGE_CHARS} characters: shorten it")
        _check_body(new.body)
        meta = ThreadMeta(
            note=new.note,
            page=new.page,
            commit=served.commit,
            heading=new.heading,
            quote=new.quote,
            prefix=new.prefix,
            suffix=new.suffix,
        )
        self._take_write()
        try:
            return self._call(lambda: self._forge.create(meta, new.body))
        finally:
            self._expire(meta.project)

    def add_message(self, number: int, body: str) -> Message:
        """Write in a thread as the reader, reopening it if it was closed.

        Raises:
            InvalidRequestError: The message is empty or too long.
            NoSuchThreadError: No Lantern thread has that number.
            TooManyWritesError: A write limit is reached.
            UnavailableError: The forge can't be used.
        """
        _check_body(body)
        thread = self._call(lambda: self._forge.thread(number))
        self._take_write()
        try:
            if not thread.open:
                self._call(lambda: self._forge.reopen(number))  # first, so a failure here leaves no message to retry
            return self._call(lambda: self._forge.add_message(number, body, READER))
        finally:
            self._expire(thread.meta.project)

    def close(self, number: int) -> Thread:
        """Close a thread as done; a closed thread is returned as it is.

        Raises:
            NoSuchThreadError: No Lantern thread has that number.
            TooManyWritesError: A write limit is reached.
            UnavailableError: The forge can't be used.
        """
        thread = self._call(lambda: self._forge.thread(number))
        if not thread.open:
            return thread
        self._take_write()
        try:
            return self._call(lambda: self._forge.close(number, CLOSED_ON_THE_PAGE))
        finally:
            self._expire(thread.meta.project)

    def add_file(self, kind: attachments.Kind, data: bytes) -> str:
        """Keep a file of a kind taken, to attach to a message, and give its name (:mod:`lantern.attachments`).

        Raises:
            InvalidRequestError: The file is empty, too large, or not of its kind.
            TooManyWritesError: A write limit is reached.
            UnavailableError: The forge can't be used.
        """
        try:
            name = attachments.name_of(kind, data)
        except attachments.FileRefusedError as problem:
            raise InvalidRequestError(str(problem)) from None
        self._take_write()
        self._call(lambda: self._forge.add_file(name, data), refused=FILES_REFUSED)
        self._keep(name, data)
        return name

    def file(self, name: str) -> tuple[attachments.Kind, bytes]:
        """A file attached to a thread, with its kind: the copy kept, else the forge's, kept from then on.

        Raises:
            NoSuchFileError: No file has that name.
            UnavailableError: The forge can't be used, or gave other contents than the name says.
        """
        kind = attachments.kind_named(name)
        if kind is None:
            raise NoSuchFileError(f"no file {name}: a file's name is its SHA-256, then its extension")
        try:
            kept = (self._files / name).read_bytes()
        except OSError:
            kept = None  # none kept, or the copy can't be read: GitHub has the file
        if kept is not None and attachments.matches(name, kept):
            return kind, kept
        data = self._call(lambda: self._forge.file(name), missing=NoSuchFileError)
        if not attachments.matches(name, data):
            raise self._failed(
                UnavailableError(
                    f"GitHub gave other contents for the file {name}: it was changed there; attach the file again"
                )
            )
        self._keep(name, data)
        return kind, data

    def _keep(self, name: str, data: bytes) -> None:
        """Keep a copy of a file, to serve it without asking GitHub; a copy that can't be written is only logged."""
        try:
            attachments.keep(self._files, name, data)
        except OSError as problem:
            _log.warning("couldn't keep a copy of the file %s in %s: %s", name, self._files, problem)

    def health(self) -> Health:
        """Whether threads work, and when the token expires; the forge is asked at most once per ``CACHE_FOR``."""
        now = self._now()
        with self._lock:
            due = self._health_at is None or now - self._health_at >= CACHE_FOR
            if due:
                self._health_at = now  # one request asks; the others report what is known
        if due:
            try:
                expires = self._call(self._forge.health).token_expires_at
            except ThreadsError:
                pass  # recorded by _call; status reports what is known
            else:
                with self._lock:
                    self._token_expires_at = expires
        with self._lock:
            expires = self._token_expires_at
            limited = self._blocked_until is not None and now < self._blocked_until
            ok = self._problem is None and not limited  # a call that ended after the limit may have cleared it
        return Health(ok, expires, expires is not None and expires - now <= TOKEN_WARNING)

    def _entry(self, note: str) -> tuple[Served, NoteEntry]:
        served = self._served()
        if served is None:
            raise NoSuchNoteError(f"no note {note}: the site isn't built yet")
        entry = served.notes.get(note)
        if entry is None:
            raise NoSuchNoteError(f"no note {note} on the site: reload the page")
        return served, entry

    def _take_write(self) -> None:
        """Count a write, or refuse it when a limit is reached, saying when every limit allows one."""
        now = self._now()
        with self._lock:
            longest = max(span for span, _, _ in WRITE_LIMITS)
            while self._writes and now - self._writes[0] >= longest:
                self._writes.popleft()  # keeps the record bounded: a day's writes at most
            reached = []
            for span, most, name in WRITE_LIMITS:
                recent = [when for when in self._writes if now - when < span]
                if len(recent) >= most:
                    reached.append((recent[-most] + span, most, name))
            if reached:
                retry_at, most, name = max(reached)
                raise TooManyWritesError(
                    f"{most} writes in {name} is the limit: try again at {_minute(retry_at)}", retry_at
                )
            self._writes.append(now)

    def _expire(self, project: str) -> None:
        """After a write, worked or not: the next read asks the forge, and falls back on what was read before.

        A failed write may still have written part of itself, and a refused one may have started a rate
        limit, during which pages read the cached threads.
        """
        stale = self._now() - CACHE_FOR
        with self._lock:
            cached = self._cache.get(project)
            if cached is not None:
                self._cache[project] = (stale, cached[1])
            self._generation[project] = self._generation.get(project, 0) + 1

    def _call[T](
        self,
        call: Callable[[], T],
        missing: type[ThreadsError] = NoSuchThreadError,
        refused: str = "GitHub refused the service's token (expired, or lacking a permission)",
    ) -> T:
        """Call the forge, unless it is rate-limited; record how it went, and turn its errors into ours.

        A thread or file the forge hasn't becomes ``missing``; a refused token is said as ``refused``, then the fix.
        """
        now = self._now()
        with self._lock:
            blocked_until = self._blocked_until
        if blocked_until is not None and now < blocked_until:
            raise UnavailableError(_rate_limited(blocked_until), blocked_until)
        try:
            result = call()
        except NotFoundError as problem:
            self._record(None)
            raise missing(str(problem)) from None
        except RateLimitedError as problem:
            with self._lock:
                self._blocked_until = problem.retry_at
            raise self._failed(UnavailableError(_rate_limited(problem.retry_at), problem.retry_at)) from None
        except AuthFailedError:
            raise self._failed(UnavailableError(f"{refused}: {auth.service_token_fix()}")) from None
        except ForgeError as problem:
            raise self._failed(UnavailableError(f"GitHub can't be reached: {problem}")) from None
        self._record(None)
        return result

    def _failed(self, problem: UnavailableError) -> UnavailableError:
        """Record a failed forge call, and return its problem to raise."""
        self._record(str(problem))
        _log.warning("threads unavailable: %s", problem)
        return problem

    def _record(self, problem: str | None) -> None:
        """Note how the last forge call went, for ``health``."""
        with self._lock:
            self._problem = problem


def _check_body(body: str) -> None:
    if not body.strip():
        raise InvalidRequestError("the message is empty: write something")
    if len(body.encode()) > BODY_BYTES:
        raise InvalidRequestError(f"the message is over {BODY_BYTES // 1024} KB: shorten it")


def _rate_limited(retry_at: datetime) -> str:
    return f"GitHub's rate limit is reached: threads are back at {_minute(retry_at)}"


def _minute(when: datetime) -> str:
    """The time as a reader is told it: rounded up to the minute, so never before ``when``."""
    rounded = when.replace(second=0, microsecond=0)
    if rounded < when:
        rounded += timedelta(minutes=1)
    return f"{rounded:%H:%M} UTC"


def maintain(forge: Forge, folder: Path, clock: Clock, stop: threading.Event) -> None:
    """Set the forge up, then export every thread once a day, until ``stop`` is set; failures are logged and retried.

    Args:
        forge: Where threads are stored.
        folder: Where the exports go (``/data/backup``).
        clock: Gives the time, in UTC.
        stop: Set to end the loop.
    """
    ready = False
    while not stop.is_set():
        try:
            if not ready:
                forge.setup()
                ready = True
            backup(forge, folder, clock())
        except (ForgeError, OSError) as problem:
            _log.warning("threads upkeep failed, tried again in an hour: %s", problem)
        except Exception:  # a bug must not end the upkeep: log it, and try again in an hour
            _log.exception("threads upkeep failed unexpectedly, tried again in an hour")
        stop.wait(UPKEEP_SECONDS)


def backup(forge: Forge, folder: Path, now: datetime) -> Path | None:
    """Export every thread with its messages to ``threads-<UTC date>.json``, unless today's is there.

    Exports older than ``BACKUP_DAYS`` are then deleted; other files in the folder are left alone.

    Args:
        forge: Where threads are stored.
        folder: Where the exports go; made if missing.
        now: The time, in UTC.

    Returns:
        The file written; None when today's export was already there.

    Raises:
        ForgeError: When the forge can't list the threads.
        OSError: When the file can't be written.
    """
    today = now.date()
    target = folder / _backup_name(today)
    if target.exists():
        return None
    document = {
        "v": BACKUP_VERSION,
        "exported_at": now.isoformat(timespec="seconds"),
        "threads": [_export_document(thread) for thread in forge.threads(None)],
    }
    folder.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.partial")
    partial.write_text(json.dumps(document, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    partial.replace(target)  # a crash never leaves half a file under the export's name
    for old in folder.iterdir():
        made = _backup_date(old.name)
        if made is not None and (today - made).days >= BACKUP_DAYS:
            old.unlink()
    return target


def _backup_date(name: str) -> date | None:
    """The day an export's file name says it was made; None for any other file, or a date that doesn't exist."""
    try:
        made = date.fromisoformat(name.removeprefix("threads-").removesuffix(".json"))
    except ValueError:
        return None
    return made if _backup_name(made) == name else None


def _backup_name(day: date) -> str:
    """The file name of the export made on ``day``."""
    return f"threads-{day.isoformat()}.json"


def _export_document(thread: Thread) -> dict[str, object]:
    """A thread as the export holds it: its passage, how it was closed, and each message's raw Markdown."""
    closure = thread.closure
    return {
        "number": thread.number,
        **asdict(thread.meta),
        "open": thread.open,
        "closure": None if closure is None else asdict(closure),
        "messages": [
            {"author": message.author, "body": message.body, "created_at": message.created_at.isoformat()}
            for message in thread.messages
        ],
    }
