"""The build loop, with a fake renderer and clock, against a local bare repo (DESIGN.md §9, §13)."""

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from helpers import SERVICE_START, Clock, git, good_space, head_of, note, push_from_elsewhere, service_builder

from lantern import VERSION, auth
from lantern.check import load_manifest
from lantern.git_repo import Clone, GitError
from lantern.service import build_loop
from lantern.service.build_loop import Builder
from lantern.site.model import SiteModel, load_note_index
from lantern.site.zensical import SITE_DIR, RenderError

BAD_NOTE = "---\ntitle: no id\n---\nText.\n"


class FakeRender:
    """Writes one page naming the model's notes; fails while ``fail`` is set."""

    def __init__(self) -> None:
        self.models: list[SiteModel] = []
        self.fail: Exception | None = None

    def __call__(self, model: SiteModel, out: Path, *, island_class: str, timeout: float | None = None) -> Path:
        assert island_class == load_manifest().island_class
        assert timeout == build_loop.BUILD_LIMIT_SECONDS
        self.models.append(model)
        if self.fail is not None:
            raise self.fail
        site = out / SITE_DIR
        site.mkdir(parents=True)
        keys = " ".join(page.key for page in model.pages)
        (site / "index.html").write_text(f"<html><body>{keys}</body></html>\n")
        return site


@pytest.fixture
def render() -> FakeRender:
    return FakeRender()


@pytest.fixture
def clock() -> Clock:
    return Clock()


def built_commits(builder: Builder) -> list[str]:
    """The commit each build folder holds, by its record, sorted."""
    folders = (builder.data / build_loop.BUILDS_DIR).iterdir()
    return sorted(json.loads((folder / build_loop.BUILD_FILE).read_text())["commit"] for folder in folders)


def served(builder: Builder) -> str:
    site = builder.site()
    assert site is not None
    return (site / "index.html").read_text()


def test_the_first_poll_clones_builds_and_serves(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    assert builder.site() is None
    assert builder.poll() == build_loop.POLL_SECONDS
    status = builder.status()
    assert status.commit == head_of(remote)
    assert status.built_at == SERVICE_START
    assert status.last_fetch_at == SERVICE_START
    assert status.ok
    assert "orbit/01JF3K8V2M" in served(builder)
    current = builder.data / build_loop.CURRENT
    assert current.is_symlink()
    assert load_note_index(current / build_loop.NOTE_INDEX)["orbit/01JF3K8V2M"].page == "orbit/a"


def test_page_dates_come_from_the_notes_history(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-11-03T08:00:00Z")
    push_from_elsewhere(remote, tmp_path, good_space())
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    [page] = render.models[0].pages
    assert page.updated == datetime(2026, 11, 3, 8, tzinfo=UTC)


def test_an_unchanged_branch_isnt_built_again(tmp_path: Path, remote: Path, render: FakeRender, clock: Clock) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    clock.now += timedelta(minutes=2)
    builder.poll()
    assert len(render.models) == 1
    assert builder.status().last_fetch_at == clock.now


def test_a_commit_the_checker_rejects_keeps_the_last_site_until_a_good_one(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    good = head_of(remote)
    push_from_elsewhere(remote, tmp_path, {"orbit/b.md": BAD_NOTE})
    builder.poll()
    status = builder.status()
    assert status.commit == good
    assert status.build_error is not None
    assert status.build_error.startswith(f"building commit {head_of(remote)[:12]} failed: the checker found")
    assert "orbit/b.md:" in status.build_error
    assert not status.ok
    assert "orbit/01JF3K8V2M" in served(builder)
    assert built_commits(builder) == [good]  # the failed build left nothing behind
    push_from_elsewhere(remote, tmp_path, {"orbit/b.md": note(note_id="B000000001")})
    builder.poll()
    assert builder.status().commit == head_of(remote)
    assert builder.status().build_error is None


def test_a_failed_render_keeps_the_last_site_and_isnt_retried(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    good = head_of(remote)
    render.fail = RenderError("zensical build failed:\nboom")
    push_from_elsewhere(remote, tmp_path, {"orbit/c.md": note(note_id="C000000001")})
    builder.poll()
    assert builder.status().commit == good
    assert "zensical build failed:\nboom" in (builder.status().build_error or "")
    assert builder.site() is not None
    builder.poll()
    assert len(render.models) == 2  # the failed commit wasn't tried again


def test_an_unexpected_error_is_a_failed_build_not_a_crash(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    render.fail = KeyError("a bug")
    builder.poll()
    assert "failed: 'a bug'" in (builder.status().build_error or "")
    assert "unexpected error building" in caplog.text


@pytest.mark.parametrize(
    ("meta", "message"),
    [
        ("format: 99\n", "format 99; this lantern knows up to 1: upgrade lantern"),
        (None, "has no .lantern/meta.yaml"),
    ],
)
def test_a_space_this_lantern_cant_read_fails_the_build(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock, meta: str | None, message: str
) -> None:
    push_from_elsewhere(remote, tmp_path, {**good_space(), ".lantern/meta.yaml": meta})
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    assert message in (builder.status().build_error or "")
    assert not render.models


def test_a_build_with_too_many_errors_names_the_first_few(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    bad = {f"orbit/bad{number}.md": BAD_NOTE for number in range(build_loop.SHOWN_FINDINGS + 2)}
    push_from_elsewhere(remote, tmp_path, {**good_space(), **bad})
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    error = builder.status().build_error or ""
    assert error.count("\norbit/bad") == build_loop.SHOWN_FINDINGS
    assert error.endswith("more")


def test_fetch_failures_back_off_then_recover(tmp_path: Path, remote: Path, render: FakeRender, clock: Clock) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    moved = tmp_path / "moved.git"
    remote.rename(moved)
    waits = [builder.poll() for _ in range(6)]
    assert waits == [240.0, 480.0, 960.0, 1800.0, 1800.0, 1800.0]
    status = builder.status()
    assert (status.fetch_error or "").startswith("fetching the notes repo failed:")
    assert status.error == status.fetch_error
    assert builder.site() is not None  # the site stays up
    moved.rename(remote)
    assert builder.poll() == build_loop.POLL_SECONDS
    assert builder.status().fetch_error is None


def test_the_site_is_stale_fifteen_minutes_after_the_last_good_fetch(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    builder = service_builder(tmp_path, str(tmp_path / "missing.git"), render, clock)
    assert not builder.status().stale(SERVICE_START + build_loop.STALE_AFTER)
    assert builder.status().stale(SERVICE_START + build_loop.STALE_AFTER + timedelta(seconds=1))  # from the start
    builder = service_builder(tmp_path, str(remote), render, clock)
    clock.now = SERVICE_START + timedelta(hours=1)
    builder.poll()
    assert not builder.status().stale(clock.now + build_loop.STALE_AFTER)
    assert builder.status().stale(clock.now + build_loop.STALE_AFTER + timedelta(seconds=1))


def test_a_restarted_service_serves_and_reports_the_last_build(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    service_builder(tmp_path, str(remote), render, clock).poll()
    clock.now += timedelta(hours=1)
    again = service_builder(tmp_path, str(remote), render, clock)
    assert again.status().commit == head_of(remote)
    assert again.status().built_at == SERVICE_START
    assert "orbit/" in served(again)
    again.poll()
    assert len(render.models) == 1  # the served commit isn't built again


def record_version_as(builder: Builder, version: str | None) -> None:
    """Rewrite the served build's record as though another version of Lantern (or one before 0.1.2) built it."""
    file = builder.data / build_loop.CURRENT / build_loop.BUILD_FILE
    record = json.loads(file.read_text())
    record.pop("version")
    file.write_text(json.dumps(record if version is None else {**record, "version": version}))


@pytest.mark.parametrize("version", ["0.0.1", None])
def test_a_site_another_version_built_is_built_again_after_a_restart(
    tmp_path: Path,
    remote: Path,
    render: FakeRender,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
    version: str | None,
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    record_version_as(builder, version)
    again = service_builder(tmp_path, str(remote), render, clock)
    assert again.status().commit == head_of(remote)  # still served while it is built again
    caplog.set_level("INFO")
    again.poll()
    assert len(render.models) == 2
    built_by = f"lantern {version}" if version else "a lantern before 0.1.2"
    assert f"{built_by} built it, this is lantern {VERSION}" in caplog.text
    record = json.loads((again.data / build_loop.CURRENT / build_loop.BUILD_FILE).read_text())
    assert record["version"] == VERSION
    again.poll()
    assert len(render.models) == 2  # once


def test_a_site_another_version_built_stays_up_when_building_it_again_fails(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    record_version_as(builder, "0.0.1")
    again = service_builder(tmp_path, str(remote), render, clock)
    render.fail = RenderError("the new version can't build it")
    again.poll()
    assert "can't build it" in (again.status().build_error or "")
    assert "orbit/" in served(again)
    again.poll()
    assert len(render.models) == 2  # not tried again until the branch moves
    render.fail = None
    push_from_elsewhere(remote, tmp_path, {"orbit/c.md": note(note_id="C000000001")})
    again.poll()
    assert len(render.models) == 3
    assert again.status().build_error is None


@pytest.mark.parametrize("text", ["{not json", "[]", "null"])
def test_an_unreadable_build_record_counts_as_unbuilt(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock, caplog: pytest.LogCaptureFixture, text: str
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    (builder.data / build_loop.CURRENT / build_loop.BUILD_FILE).write_text(text)
    again = service_builder(tmp_path, str(remote), render, clock)
    assert again.status().commit is None
    assert "build.json can't be read" in caplog.text


def test_only_the_live_build_and_the_one_before_it_are_kept(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    builder = service_builder(tmp_path, str(remote), render, clock)
    commits = []
    for number in range(3):
        push_from_elsewhere(
            remote, tmp_path, {**good_space(), f"orbit/n{number}.md": note(note_id=f"N00000000{number}")}
        )
        builder.poll()
        commits.append(head_of(remote))
    assert built_commits(builder) == sorted(commits[1:])
    assert builder.status().commit == commits[2]


def test_a_clone_that_never_fetched_is_made_again(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    builder = service_builder(tmp_path, str(remote), render, clock)
    repo = builder.data / build_loop.REPO_DIR
    repo.mkdir(parents=True)
    git(repo, "init", "--quiet")  # as an interrupted clone leaves it
    builder.poll()
    assert builder.status().commit == head_of(remote)


def test_run_polls_until_stopped(tmp_path: Path, remote: Path, render: FakeRender, clock: Clock) -> None:
    builder = service_builder(tmp_path, str(remote), render, clock)
    stop = threading.Event()
    polls = []

    def poll() -> float:
        polls.append(1)
        if len(polls) == 3:
            stop.set()
        return 0.0

    builder.poll = poll  # counting polls, without fetching
    build_loop.run(builder, stop)
    assert len(polls) == 3


def test_an_empty_space_builds_and_its_record_holds_the_commit_and_time(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    record = json.loads((builder.data / build_loop.CURRENT / build_loop.BUILD_FILE).read_text())
    assert record == {"commit": head_of(remote), "built_at": SERVICE_START.isoformat(), "version": VERSION}


def test_a_branch_moved_back_to_the_served_commit_clears_the_failure(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    good = head_of(remote)
    push_from_elsewhere(remote, tmp_path, {"orbit/b.md": BAD_NOTE})
    builder.poll()
    assert builder.status().build_error is not None
    git(remote, "update-ref", "refs/heads/main", good)  # a force-push back
    builder.poll()
    assert builder.status().build_error is None
    assert builder.status().ok


def test_building_the_served_commit_again_keeps_the_site_up(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    service_builder(tmp_path, str(remote), render, clock).poll()
    (tmp_path / "data" / build_loop.CURRENT / build_loop.BUILD_FILE).write_text("{not json")
    again = service_builder(tmp_path, str(remote), render, clock)
    render.fail = RenderError("zensical build failed:\nboom")
    again.poll()  # builds the served commit, since its record can't be read, and fails
    assert "orbit/" in served(again)


def test_a_refused_token_says_where_the_service_reads_it_and_is_retried_without_backing_off(
    tmp_path: Path,
    remote: Path,
    render: FakeRender,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()

    def fetch(self: Clone) -> str:
        raise auth.AuthError(f"{auth.REFUSED}: run `lantern auth`\nfatal: 401", said="fatal: 401")

    monkeypatch.setattr(Clone, "fetch", fetch)
    waits = [builder.poll() for _ in range(4)]
    assert waits == [build_loop.POLL_SECONDS] * 4  # a fix on GitHub's side is picked up at the next poll
    assert builder.status().next_fetch_at == clock.now + timedelta(seconds=build_loop.POLL_SECONDS)
    assert "lantern auth" not in caplog.text
    assert auth.service_token_fix() in caplog.text
    error = builder.status().fetch_error or ""
    assert str(auth.SERVICE_TOKEN_FILE) in error
    assert auth.TOKEN_ENV in error
    assert "lantern auth" not in error
    assert "fatal: 401" in error


def test_an_unexpected_fetch_error_is_reported_and_retried_not_a_crash(
    tmp_path: Path,
    remote: Path,
    render: FakeRender,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()

    def fetch(self: Clone) -> str:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")  # git wrote bytes that aren't UTF-8

    working = Clone.fetch
    monkeypatch.setattr(Clone, "fetch", fetch)
    assert builder.poll() == 2 * build_loop.POLL_SECONDS
    assert "invalid start byte" in (builder.status().fetch_error or "")
    assert "unexpected error fetching" in caplog.text
    monkeypatch.setattr(Clone, "fetch", working)
    assert builder.poll() == build_loop.POLL_SECONDS
    assert builder.status().fetch_error is None


def test_weeks_of_failed_fetches_keep_the_wait_at_its_longest(
    tmp_path: Path, render: FakeRender, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = service_builder(tmp_path, str(tmp_path / "missing.git"), render, clock)

    def fetch(self: Builder) -> str:
        raise GitError("git fetch failed: unable to access the remote")

    monkeypatch.setattr(Builder, "_fetch", fetch)
    for _ in range(2000):  # 2000 failures at the longest wait is about six weeks
        assert builder.poll() <= build_loop.MAX_BACKOFF_SECONDS
    assert builder.poll() == build_loop.MAX_BACKOFF_SECONDS


def test_the_served_build_gives_the_threads_its_commit_and_note_index(
    tmp_path: Path, remote: Path, render: FakeRender, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    builder = service_builder(tmp_path, str(remote), render, clock)
    assert builder.served() is None
    assert "can't be read" not in caplog.text  # no build yet is no damage
    push_from_elsewhere(remote, tmp_path, good_space())
    builder.poll()
    served = builder.served()
    assert served is not None
    assert served.commit == head_of(remote)
    assert served.notes["orbit/01JF3K8V2M"].page == "orbit/a"
    (builder.data / build_loop.CURRENT / build_loop.NOTE_INDEX).unlink()
    assert builder.served() == served  # read once per build, not per request
    push_from_elsewhere(remote, tmp_path, {"orbit/b.md": note(note_id="01JF3K8V2N", title="B")})
    builder.poll()
    again = builder.served()
    assert again is not None
    assert again.commit == head_of(remote) != served.commit
    assert set(again.notes) == {"orbit/01JF3K8V2M", "orbit/01JF3K8V2N"}


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (build_loop.NOTE_INDEX, None),
        (build_loop.NOTE_INDEX, b'{"orbit/01JF3K8V2M": []}'),
        (build_loop.NOTE_INDEX, b"[]"),
        (build_loop.NOTE_INDEX, b"{not json"),
        (build_loop.NOTE_INDEX, b"\xff\xfe"),
        (build_loop.BUILD_FILE, None),
        (build_loop.BUILD_FILE, b"{not json"),
        (build_loop.BUILD_FILE, b"{}"),
        (build_loop.BUILD_FILE, b'{"commit": "c0ffee", "built_at": "not a time"}'),
    ],
    ids=[
        "no index",
        "bad index",
        "index not an object",
        "index not json",
        "index not utf-8",
        "no record",
        "record not json",
        "record without its fields",
        "record with a bad time",
    ],
)
def test_a_served_build_that_cant_be_read_gives_the_threads_nothing(
    tmp_path: Path,
    remote: Path,
    render: FakeRender,
    clock: Clock,
    name: str,
    content: bytes | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    push_from_elsewhere(remote, tmp_path, good_space())
    builder = service_builder(tmp_path, str(remote), render, clock)
    builder.poll()
    damaged = builder.data / build_loop.CURRENT / name
    if content is None:
        damaged.unlink()
    else:
        damaged.write_bytes(content)
    assert builder.served() is None
    assert "threads wait for the next build" in caplog.text
