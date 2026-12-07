"""The threads API's rules over a fake forge: checks, cache, write limits and forge errors (DESIGN.md §8.1, §8.4)."""

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from helpers import KIND, NOTE_ID, PNG, PNG_NAME, SERVICE_START, Clock, FakeForge

from lantern.forge.base import READER, AuthFailedError, Closure, ForgeError, NotFoundError, RateLimitedError
from lantern.service import threads
from lantern.service.build_loop import Served
from lantern.service.threads import NewThread, Threads
from lantern.site.model import NoteEntry

NOTE = f"orbit/{NOTE_ID}"
OTHER = "orbit/01JF3K8V2N"
COMMIT = "abc123"


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.forge = FakeForge(self.clock)
        self.served: Served | None = Served(
            COMMIT,
            {
                NOTE: NoteEntry("orbit/a", "orbit/a.md"),
                OTHER: NoteEntry("orbit/b", "orbit/b.md"),
                "moon/01JF3K8V2P": NoteEntry("moon/c", "moon/c.md"),
            },
        )
        self.files = tmp_path / "files"
        self.threads = Threads(self.forge, lambda: self.served, self.clock, self.files)


@pytest.fixture
def s(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def new(**changes: str) -> NewThread:
    fields = {
        "note": NOTE,
        "page": "orbit/a",
        "quote": "the passage",
        "prefix": "before ",
        "suffix": " after",
        "heading": "Heading",
        "body": "Why?",
    }
    return NewThread(**(fields | changes))


# ── reading ──────────────────────────────────────────────────────────────────


def test_a_notes_threads_are_its_own_open_and_closed(s: Setup) -> None:
    first = s.threads.create(new())
    s.threads.close(first.number)
    second = s.threads.create(new())
    s.threads.create(new(note=OTHER, page="orbit/b"))
    s.threads.create(new(note="moon/01JF3K8V2P", page="moon/c"))
    assert [thread.number for thread in s.threads.for_note(NOTE)] == [first.number, second.number]
    assert s.forge.calls.count("threads") == 1  # one project, one listing


@pytest.mark.parametrize("note", ["orbit/01JF3K8V2Q", "orbit", "", "../x"])
def test_a_note_not_on_the_site_has_no_threads(s: Setup, note: str) -> None:
    with pytest.raises(threads.NoSuchNoteError, match="reload the page"):
        s.threads.for_note(note)
    assert s.forge.calls == []


def test_before_the_first_build_no_note_has_threads(s: Setup) -> None:
    s.served = None
    with pytest.raises(threads.NoSuchNoteError, match="the site isn't built yet"):
        s.threads.for_note(NOTE)
    with pytest.raises(threads.NoSuchNoteError):
        s.threads.create(new())
    assert s.forge.calls == []


def test_a_projects_threads_are_kept_for_a_minute(s: Setup) -> None:
    s.threads.for_note(NOTE)
    s.clock.now += threads.CACHE_FOR - timedelta(seconds=1)
    s.threads.for_note(OTHER)  # the same project
    assert s.forge.calls == ["threads"]
    s.clock.now += timedelta(seconds=1)
    s.threads.for_note(NOTE)
    assert s.forge.calls == ["threads", "threads"]


def test_each_project_is_kept_on_its_own(s: Setup) -> None:
    s.threads.for_note(NOTE)
    s.threads.for_note("moon/01JF3K8V2P")
    assert s.forge.calls == ["threads", "threads"]


@pytest.mark.parametrize("write", ["create", "add_message", "close"])
def test_a_write_makes_its_projects_threads_due(s: Setup, write: str) -> None:
    number = s.threads.create(new()).number
    assert s.threads.for_note(NOTE)[0].open
    if write == "create":
        s.threads.create(new())
    elif write == "add_message":
        s.threads.add_message(number, "more")
    else:
        s.threads.close(number)
    s.forge.calls.clear()
    s.threads.for_note(NOTE)
    assert s.forge.calls == ["threads"]


def test_a_write_to_another_project_keeps_this_ones(s: Setup) -> None:
    s.threads.for_note(NOTE)
    s.threads.create(new(note="moon/01JF3K8V2P", page="moon/c"))
    s.forge.calls.clear()
    s.threads.for_note(NOTE)
    assert s.forge.calls == []


def test_a_listing_a_write_overtook_isnt_kept(s: Setup) -> None:
    s.forge.while_listing = lambda: s.threads.create(new())
    assert s.threads.for_note(NOTE) == []  # listed before the write
    s.forge.while_listing = None
    assert len(s.threads.for_note(NOTE)) == 1  # asked again, not the stale listing


# ── starting a thread ────────────────────────────────────────────────────────


def test_a_new_thread_records_the_passage_and_the_served_commit(s: Setup) -> None:
    thread = s.threads.create(new())
    assert thread.meta.note == NOTE
    assert thread.meta.page == "orbit/a"
    assert thread.meta.commit == COMMIT
    assert (thread.meta.heading, thread.meta.quote, thread.meta.prefix, thread.meta.suffix) == (
        "Heading",
        "the passage",
        "before ",
        " after",
    )
    assert [(message.author, message.body) for message in thread.messages] == [(READER, "Why?")]
    assert thread.open


def test_a_new_thread_needs_the_notes_own_page(s: Setup) -> None:
    with pytest.raises(
        threads.InvalidRequestError, match=r"page orbit/b isn't note orbit/01JF3K8V2M's page: that is orbit/\S+"
    ):
        s.threads.create(new(page="orbit/b"))
    assert s.forge.calls == []


@pytest.mark.parametrize("quote", ["", " \n"])
def test_a_new_thread_needs_a_quote(s: Setup, quote: str) -> None:
    with pytest.raises(threads.InvalidRequestError, match="the quote is empty: select a passage"):
        s.threads.create(new(quote=quote))


def test_prefix_suffix_and_heading_may_be_empty(s: Setup) -> None:
    assert s.threads.create(new(prefix="", suffix="", heading="")).meta.heading == ""


@pytest.mark.parametrize("field", ["quote", "prefix", "suffix", "heading"])
def test_passage_fields_have_a_length_limit(s: Setup, field: str) -> None:
    s.threads.create(new(**{field: "é" * threads.PASSAGE_CHARS}))  # characters, not bytes
    with pytest.raises(threads.InvalidRequestError, match=rf"the {field} is over 500 characters: shorten it"):
        s.threads.create(new(**{field: "x" * (threads.PASSAGE_CHARS + 1)}))


@pytest.mark.parametrize("write", ["create", "add_message"])
def test_a_message_has_a_size_limit_in_bytes(s: Setup, write: str) -> None:
    number = s.threads.create(new()).number

    def send(body: str) -> None:
        if write == "create":
            s.threads.create(new(body=body))
        else:
            s.threads.add_message(number, body)

    send("x" * threads.BODY_BYTES)
    with pytest.raises(threads.InvalidRequestError, match="the message is over 10 KB: shorten it"):
        send("é" * (threads.BODY_BYTES // 2 + 1))
    for empty in ["", "  \n"]:
        with pytest.raises(threads.InvalidRequestError, match="the message is empty: write something"):
            send(empty)


# ── writing in a thread and closing it ───────────────────────────────────────


def test_writing_in_an_open_thread_adds_the_readers_message(s: Setup) -> None:
    number = s.threads.create(new()).number
    message = s.threads.add_message(number, "And then?")
    assert (message.author, message.body) == (READER, "And then?")
    assert "reopen" not in s.forge.calls
    assert [m.body for m in s.forge.stored[number].messages] == ["Why?", "And then?"]


def test_writing_in_a_closed_thread_reopens_it(s: Setup) -> None:
    number = s.threads.create(new()).number
    s.threads.close(number)
    s.threads.add_message(number, "Not done yet")
    assert s.forge.stored[number].open


def test_a_closed_thread_is_reopened_before_the_message_is_written(s: Setup) -> None:
    number = s.threads.create(new()).number
    s.threads.close(number)
    s.forge.fail, s.forge.failing = ForgeError("timed out"), "add_message"
    with pytest.raises(threads.UnavailableError):
        s.threads.add_message(number, "Not done yet")
    assert s.forge.stored[number].open
    s.forge.fail = None
    s.threads.add_message(number, "Not done yet")  # the retry writes it once
    assert [m.body for m in s.forge.stored[number].messages] == ["Why?", "Not done yet"]


@pytest.mark.parametrize("failing", ["reopen", "add_message"])
def test_a_write_that_fails_halfway_still_makes_its_projects_threads_due(s: Setup, failing: str) -> None:
    number = s.threads.create(new()).number
    s.threads.close(number)
    s.threads.for_note(NOTE)
    s.forge.fail, s.forge.failing = ForgeError("timed out"), failing
    with pytest.raises(threads.UnavailableError):
        s.threads.add_message(number, "Not done yet")
    s.forge.fail = None
    s.forge.calls.clear()
    s.threads.for_note(NOTE)
    assert s.forge.calls == ["threads"]


def test_closing_marks_the_thread_done(s: Setup) -> None:
    number = s.threads.create(new()).number
    closed = s.threads.close(number)
    assert closed.closure == Closure(how="done")
    assert not closed.open


def test_closing_a_closed_thread_changes_nothing(s: Setup) -> None:
    number = s.threads.create(new()).number
    s.forge.stored[number] = s.forge.close(number, Closure(how="resolved", commit="abc"))
    s.forge.calls.clear()
    assert s.threads.close(number).closure == Closure(how="resolved", commit="abc")
    assert s.forge.calls == ["thread"]


@pytest.mark.parametrize("write", ["add_message", "close"])
def test_a_thread_the_forge_doesnt_have_is_not_found(s: Setup, write: str) -> None:
    with pytest.raises(threads.NoSuchThreadError, match="no Lantern thread #7"):
        s.threads.add_message(7, "hi") if write == "add_message" else s.threads.close(7)


# ── write limits ─────────────────────────────────────────────────────────────


def test_writes_are_limited_per_minute(s: Setup) -> None:
    for _ in range(20):
        s.threads.create(new())
        s.clock.now += timedelta(seconds=1)
    with pytest.raises(threads.TooManyWritesError, match="20 writes in a minute") as refused:
        s.threads.create(new())
    first = s.clock.now - timedelta(seconds=20)
    s.clock.now = first + timedelta(minutes=1)
    assert refused.value.retry_at == s.clock.now
    assert s.forge.calls.count("create") == 20
    s.threads.create(new())


def test_writes_are_limited_per_day(s: Setup) -> None:
    start = s.clock.now
    for _ in range(200):
        s.threads.create(new())
        s.clock.now += timedelta(minutes=5)
    with pytest.raises(threads.TooManyWritesError, match="200 writes in a day") as refused:
        s.threads.create(new())
    s.clock.now = start + timedelta(days=1)
    assert refused.value.retry_at == s.clock.now
    s.threads.create(new())


def test_a_refused_write_says_when_every_limit_allows_one(s: Setup) -> None:
    start = s.clock.now
    for _ in range(180):
        s.threads.create(new())
        s.clock.now += timedelta(minutes=5)
    for _ in range(20):
        s.threads.create(new())
    with pytest.raises(threads.TooManyWritesError, match="200 writes in a day") as refused:
        s.threads.create(new())
    assert refused.value.retry_at == start + timedelta(days=1)  # not when the minute's limit lifts
    assert "try again at 09:00 UTC" in str(refused.value)  # the next day


def test_a_retry_time_is_rounded_up_to_the_minute(s: Setup) -> None:
    s.clock.now = SERVICE_START + timedelta(seconds=30)
    for _ in range(20):
        s.threads.create(new())
    with pytest.raises(threads.TooManyWritesError, match="try again at 09:02 UTC"):  # the limit lifts at 09:01:30
        s.threads.create(new())
    s.forge.fail = RateLimitedError("slow down", SERVICE_START + timedelta(minutes=10, seconds=1))
    with pytest.raises(threads.UnavailableError, match="threads are back at 09:11 UTC"):
        s.threads.for_note(NOTE)
    s.forge.fail = RateLimitedError("slow down", SERVICE_START + timedelta(minutes=20, microseconds=500000))
    s.clock.now = SERVICE_START + timedelta(minutes=11)
    with pytest.raises(threads.UnavailableError, match="threads are back at 09:21 UTC"):  # half a second past 09:20
        s.threads.for_note(NOTE)


@pytest.mark.parametrize("write", ["create", "add_message"])
def test_a_write_the_forge_fails_still_counts(s: Setup, write: str) -> None:
    number = s.threads.create(new()).number
    s.forge.fail, s.forge.failing = ForgeError("down"), write
    for _ in range(19):
        with pytest.raises(threads.UnavailableError):
            s.threads.create(new()) if write == "create" else s.threads.add_message(number, "hi")
    s.forge.fail = None
    with pytest.raises(threads.TooManyWritesError):
        s.threads.create(new())


def test_refused_requests_dont_count_as_writes(s: Setup) -> None:
    for _ in range(25):
        with pytest.raises(threads.InvalidRequestError):
            s.threads.create(new(body=""))
    number = s.threads.create(new()).number
    s.threads.close(number)
    for _ in range(25):
        s.threads.close(number)  # already closed: nothing written
    for _ in range(18):
        s.threads.create(new())
    with pytest.raises(threads.TooManyWritesError):
        s.threads.create(new())


# ── the forge's problems ─────────────────────────────────────────────────────


def test_a_rate_limited_forge_isnt_called_until_it_allows_calls(s: Setup) -> None:
    retry_at = s.clock.now + timedelta(minutes=10)
    s.forge.fail = RateLimitedError("slow down", retry_at)
    with pytest.raises(threads.UnavailableError, match="GitHub's rate limit is reached: threads are back at") as out:
        s.threads.for_note(NOTE)
    assert out.value.retry_at == retry_at
    s.forge.fail = None
    s.forge.calls.clear()
    s.clock.now += timedelta(minutes=1)
    with pytest.raises(threads.UnavailableError):
        s.threads.for_note(NOTE)
    with pytest.raises(threads.UnavailableError) as blocked:
        s.threads.create(new())
    assert blocked.value.retry_at == retry_at  # so the API still sends Retry-After
    assert not s.threads.health().ok
    assert s.forge.calls == []
    s.clock.now = retry_at
    s.threads.create(new())
    assert s.forge.calls == ["create"]


def test_while_the_forge_is_out_pages_read_what_is_cached(s: Setup) -> None:
    s.threads.create(new())
    assert len(s.threads.for_note(NOTE)) == 1
    s.clock.now += threads.CACHE_FOR
    s.forge.fail = ForgeError("connection refused")
    assert len(s.threads.for_note(NOTE)) == 1
    s.forge.fail = None
    s.forge.calls.clear()
    s.threads.for_note(NOTE)
    assert s.forge.calls == ["threads"]  # the old listing wasn't kept as new


def test_while_the_forge_is_rate_limited_pages_read_what_is_cached(s: Setup) -> None:
    s.threads.create(new())
    s.threads.for_note(NOTE)
    s.clock.now += threads.CACHE_FOR
    retry_at = s.clock.now + timedelta(minutes=10)
    s.forge.fail = RateLimitedError("slow down", retry_at)
    assert len(s.threads.for_note(NOTE)) == 1
    s.forge.fail = None
    s.forge.calls.clear()
    assert len(s.threads.for_note(NOTE)) == 1
    assert s.forge.calls == []  # blocked until retry_at
    s.clock.now = retry_at
    s.threads.for_note(NOTE)
    assert s.forge.calls == ["threads"]


@pytest.mark.parametrize("write", ["create", "add_message", "close"])
def test_a_write_the_forge_refuses_keeps_what_pages_read(s: Setup, write: str) -> None:
    number = s.threads.create(new()).number
    s.threads.for_note(NOTE)
    s.forge.fail, s.forge.failing = RateLimitedError("slow down", s.clock.now + timedelta(hours=1)), write
    calls = {
        "create": lambda: s.threads.create(new()),
        "add_message": lambda: s.threads.add_message(number, "And then?"),
        "close": lambda: s.threads.close(number),
    }
    with pytest.raises(threads.UnavailableError):
        calls[write]()
    assert [thread.number for thread in s.threads.for_note(NOTE)] == [number]


def test_a_refused_token_says_where_to_put_a_new_one(s: Setup) -> None:
    s.forge.fail = AuthFailedError("Bad credentials")
    with pytest.raises(
        threads.UnavailableError,
        match=r"GitHub refused the service's token \(expired, or lacking a permission\): .*/run/lantern/token",
    ):
        s.threads.create(new())


def test_an_unreachable_forge_says_so(s: Setup) -> None:
    s.forge.fail = ForgeError("connection refused")
    with pytest.raises(threads.UnavailableError, match="GitHub can't be reached: connection refused") as out:
        s.threads.add_message(1, "hi")
    assert out.value.retry_at is None


# ── health ───────────────────────────────────────────────────────────────────


def test_health_asks_the_forge_once_a_minute(s: Setup) -> None:
    s.forge.token_expires_at = s.clock.now + timedelta(days=90)
    health = s.threads.health()
    assert health == threads.Health(ok=True, token_expires_at=s.forge.token_expires_at, token_expires_soon=False)
    s.clock.now += threads.CACHE_FOR - timedelta(seconds=1)
    s.threads.health()
    assert s.forge.calls == ["health"]
    s.clock.now += timedelta(seconds=1)
    s.threads.health()
    assert s.forge.calls == ["health", "health"]


def test_health_flags_a_token_expiring_within_30_days(s: Setup) -> None:
    s.forge.token_expires_at = s.clock.now + threads.TOKEN_WARNING + timedelta(seconds=1)
    assert not s.threads.health().token_expires_soon
    s.clock.now += timedelta(seconds=1)
    s.forge.calls.clear()
    assert s.threads.health().token_expires_soon  # known already: no new call
    assert s.forge.calls == []


@pytest.mark.parametrize(
    "problem",
    [
        AuthFailedError("Bad credentials"),
        RateLimitedError("slow down", datetime(2026, 1, 1, tzinfo=UTC)),
        ForgeError("down"),
    ],
)
def test_health_reports_a_failing_forge(s: Setup, problem: ForgeError) -> None:
    s.forge.fail = problem
    assert s.threads.health() == threads.Health(ok=False, token_expires_at=None, token_expires_soon=False)


def test_health_survives_a_forge_breaking_its_protocol(s: Setup) -> None:
    s.forge.fail = NotFoundError("no such thread")  # health never names a thread, so no forge should say this
    assert s.threads.health().token_expires_at is None


def test_a_token_that_doesnt_expire_is_never_flagged(s: Setup) -> None:
    assert s.threads.health() == threads.Health(ok=True, token_expires_at=None, token_expires_soon=False)


def test_health_follows_the_last_forge_call(s: Setup) -> None:
    s.forge.fail = AuthFailedError("Bad credentials")
    assert not s.threads.health().ok
    s.forge.fail = None
    s.threads.create(new())
    assert s.threads.health().ok  # a call worked since, though health isn't asked again yet
    s.forge.fail = ForgeError("down")
    with pytest.raises(threads.UnavailableError):
        s.threads.create(new())
    assert not s.threads.health().ok


def test_a_missing_thread_isnt_a_forge_problem(s: Setup) -> None:
    s.forge.fail = ForgeError("down")
    s.threads.health()  # fails, so the health below shows that failure unless close(9) cleared it
    s.forge.fail = None
    with pytest.raises(threads.NoSuchThreadError):
        s.threads.close(9)
    assert s.threads.health().ok


def test_health_reports_a_rate_limit_that_a_slower_call_ended_after(s: Setup) -> None:
    def rate_limited_write() -> None:
        s.forge.fail = RateLimitedError("slow down", s.clock.now + timedelta(hours=1))
        with pytest.raises(threads.UnavailableError):
            s.threads.create(new())
        s.forge.fail = None

    s.forge.while_listing = rate_limited_write
    s.threads.for_note(NOTE)  # started before the limit, finishes after it, and worked
    s.clock.now += timedelta(minutes=5)
    assert s.threads.health().ok is False


# ── the daily export ─────────────────────────────────────────────────────────


def test_the_export_holds_every_thread_with_its_raw_messages(s: Setup, tmp_path: Path) -> None:
    first = s.threads.create(new(body="**Why?**"))
    s.forge.add_message(first.number, "Because.", "claude")
    s.forge.close(first.number, Closure(how="resolved", commit="abc1234"))
    s.threads.create(new(note="moon/01JF3K8V2P", page="moon/c"))
    written = threads.backup(s.forge, tmp_path / "backup", s.clock())
    assert written == tmp_path / "backup" / f"threads-{s.clock().date().isoformat()}.json"
    document = json.loads(written.read_text(encoding="utf-8"))
    assert document["v"] == threads.BACKUP_VERSION
    assert document["exported_at"] == s.clock().isoformat(timespec="seconds")
    assert [thread["note"] for thread in document["threads"]] == [NOTE, "moon/01JF3K8V2P"]
    resolved = document["threads"][0]
    assert resolved["open"] is False
    assert resolved["closure"] == {"how": "resolved", "commit": "abc1234", "note": None}
    assert [(m["author"], m["body"]) for m in resolved["messages"]] == [(READER, "**Why?**"), ("claude", "Because.")]
    assert resolved["quote"] == "the passage"
    assert resolved["v"] == 1
    assert list((tmp_path / "backup").iterdir()) == [written]  # no partial file left


def test_an_export_is_made_once_a_day(s: Setup, tmp_path: Path) -> None:
    folder = tmp_path / "backup"
    assert threads.backup(s.forge, folder, s.clock()) is not None
    assert threads.backup(s.forge, folder, s.clock() + timedelta(hours=1)) is None
    assert s.forge.calls == ["threads"]
    assert threads.backup(s.forge, folder, s.clock() + timedelta(days=1)) is not None


def test_exports_older_than_the_kept_days_are_deleted(s: Setup, tmp_path: Path) -> None:
    folder = tmp_path / "backup"
    folder.mkdir()
    today = s.clock().date()
    kept = [today - timedelta(days=days) for days in (1, threads.BACKUP_DAYS - 1)]
    gone = [today - timedelta(days=days) for days in (threads.BACKUP_DAYS, threads.BACKUP_DAYS + 5)]
    for day in kept + gone:
        (folder / f"threads-{day.isoformat()}.json").write_text("{}")
    (folder / "threads-notes.json").write_text("{}")  # not an export: left alone
    (folder / "threads-2026-13-45.json").write_text("{}")  # no such day: left alone
    (folder / "threads-20200101.json").write_text("{}")  # a date, but not as an export names it: left alone
    threads.backup(s.forge, folder, s.clock())
    left = sorted(path.name for path in folder.iterdir())
    expected = [f"threads-{day.isoformat()}.json" for day in [*kept, today]]
    expected += ["threads-notes.json", "threads-2026-13-45.json", "threads-20200101.json"]
    assert left == sorted(expected)


def test_a_failed_listing_writes_no_export(s: Setup, tmp_path: Path) -> None:
    s.forge.fail = ForgeError("down")
    with pytest.raises(ForgeError):
        threads.backup(s.forge, tmp_path / "backup", s.clock())
    assert not (tmp_path / "backup").exists()


class _Stop(threading.Event):
    """Ends ``maintain`` after the given number of waits."""

    def __init__(self, rounds: int) -> None:
        super().__init__()
        self.rounds = rounds
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        if len(self.waits) >= self.rounds:
            self.set()
        return self.is_set()


def test_upkeep_sets_the_forge_up_once_then_exports_each_round(s: Setup, tmp_path: Path) -> None:
    stop = _Stop(rounds=2)
    threads.maintain(s.forge, tmp_path / "backup", s.clock, stop)
    assert s.forge.calls == ["setup", "threads"]  # the second round finds today's export
    assert stop.waits == [threads.UPKEEP_SECONDS, threads.UPKEEP_SECONDS]


@pytest.mark.parametrize("failure", [ForgeError("GitHub is down"), PermissionError("GitHub is down")])
def test_upkeep_that_fails_is_logged_and_tried_again(
    s: Setup, tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: Exception
) -> None:
    s.forge.fail = failure
    s.forge.failing = "setup"
    stop = _Stop(rounds=1)
    threads.maintain(s.forge, tmp_path / "backup", s.clock, stop)
    assert "threads upkeep failed, tried again in an hour: GitHub is down" in caplog.text
    assert "Traceback" not in caplog.text  # an expected failure is one line
    s.forge.fail = None
    stop = _Stop(rounds=1)
    threads.maintain(s.forge, tmp_path / "backup", s.clock, stop)
    assert s.forge.calls == ["setup", "setup", "threads"]


def test_upkeep_survives_an_unexpected_error(
    s: Setup, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise KeyError("number")

    monkeypatch.setattr(threads, "backup", broken)
    stop = _Stop(rounds=2)
    threads.maintain(s.forge, tmp_path / "backup", s.clock, stop)
    assert stop.waits == [threads.UPKEEP_SECONDS, threads.UPKEEP_SECONDS]
    assert caplog.text.count("threads upkeep failed unexpectedly") == 2
    assert "KeyError" in caplog.text


# ── files attached to threads ────────────────────────────────────────────────


def test_a_file_is_kept_by_the_forge_and_copied(s: Setup) -> None:
    assert s.threads.add_file(KIND["png"], PNG) == PNG_NAME
    assert s.forge.files == {PNG_NAME: PNG}
    assert (s.files / PNG_NAME).read_bytes() == PNG
    assert [path.name for path in s.files.iterdir()] == [PNG_NAME]  # no partial file left


@pytest.mark.parametrize(
    ("data", "said"),
    [
        pytest.param(b"GIF89a", "the file isn't image/png, as it was sent", id="not its kind"),
        pytest.param(b"", "the file is empty", id="empty"),
    ],
)
def test_a_file_not_taken_is_refused_before_it_counts(s: Setup, data: bytes, said: str) -> None:
    with pytest.raises(threads.InvalidRequestError, match=said):
        s.threads.add_file(KIND["png"], data)
    assert s.forge.calls == []
    assert len(s.threads._writes) == 0


def test_a_file_counts_as_a_write(s: Setup) -> None:
    for _ in range(20):
        s.threads.add_file(KIND["txt"], b"log")
    with pytest.raises(threads.TooManyWritesError):
        s.threads.add_file(KIND["png"], PNG)


def test_a_token_that_cant_keep_files_is_told_what_it_needs(s: Setup) -> None:
    s.forge.fail = AuthFailedError("Resource not accessible")
    with pytest.raises(threads.UnavailableError, match=r"for files \(expired, or lacking Contents read and write\): "):
        s.threads.add_file(KIND["png"], PNG)
    assert not (s.files / PNG_NAME).exists()


def test_a_file_is_read_from_its_copy_without_the_forge(s: Setup) -> None:
    s.threads.add_file(KIND["png"], PNG)
    s.forge.calls.clear()
    kind, data = s.threads.file(PNG_NAME)
    assert (kind.media_type, data) == ("image/png", PNG)
    assert s.forge.calls == []


def test_a_file_without_a_copy_is_read_from_the_forge_and_copied(s: Setup) -> None:
    s.forge.files[PNG_NAME] = PNG
    assert s.threads.file(PNG_NAME)[1] == PNG
    assert s.threads.file(PNG_NAME)[1] == PNG
    assert s.forge.calls == ["file"]
    assert (s.files / PNG_NAME).read_bytes() == PNG


@pytest.mark.parametrize("name", [PNG_NAME, "../secret.png", f"{'a' * 64}.svg"])
def test_a_file_no_one_kept_is_not_found(s: Setup, name: str) -> None:
    with pytest.raises(threads.NoSuchFileError):
        s.threads.file(name)


def test_a_copy_that_cant_be_read_or_isnt_the_file_is_read_again_from_the_forge(s: Setup) -> None:
    s.forge.files[PNG_NAME] = PNG
    s.files.mkdir()
    (s.files / PNG_NAME).write_bytes(PNG + b"cut")
    assert s.threads.file(PNG_NAME)[1] == PNG
    assert (s.files / PNG_NAME).read_bytes() == PNG  # the copy mended
    (s.files / PNG_NAME).unlink()
    (s.files / PNG_NAME).mkdir()  # a copy that can't be read
    assert s.threads.file(PNG_NAME)[1] == PNG
    assert s.forge.calls == ["file", "file"]


def test_a_file_kept_by_the_forge_is_taken_though_its_copy_cant_be_written(
    s: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    s.files.parent.mkdir(parents=True, exist_ok=True)
    s.files.write_text("not a folder")
    assert s.threads.add_file(KIND["png"], PNG) == PNG_NAME
    assert s.forge.files == {PNG_NAME: PNG}
    assert f"couldn't keep a copy of the file {PNG_NAME}" in caplog.text


def test_a_file_whose_contents_dont_match_its_name_is_not_served_or_copied(s: Setup) -> None:
    s.forge.files[PNG_NAME] = PNG + b"changed"
    with pytest.raises(threads.UnavailableError, match="GitHub gave other contents for the file"):
        s.threads.file(PNG_NAME)
    assert not s.files.exists()
