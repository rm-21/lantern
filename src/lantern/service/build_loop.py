"""The site build: fetch the notes repo, and build each new commit of its main branch into a site (DESIGN.md §9).

The data folder holds:

- ``repo/``: a full clone of the notes repo, so page dates come from the whole history;
- ``builds/<commit>-<random>/``: one build: ``notes/`` (the exported commit), ``render/`` (Zensical's
  project, with the HTML in ``render/site``), ``ids.json`` (the note index) and ``build.json``
  (the commit, when it was built, and the version of Lantern that built it);
- ``current``: a link to the build being served, replaced in one step.

A commit that fails to build keeps the last good site up and isn't tried again until the main
branch moves. A site another version of Lantern built is built again, so an upgrade shows at its first poll.
"""

import json
import logging
import shutil
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from lantern import VERSION, auth, space
from lantern.check import KitManifest, check, errors, folder_tree
from lantern.git_repo import Clone, GitError
from lantern.site import zensical
from lantern.site.model import NoteEntry, SiteModel, build_model, load_note_index, write_note_index

POLL_SECONDS = 120.0
"""How long to wait between fetches while they work."""
MAX_BACKOFF_SECONDS = 30 * 60.0
"""The longest wait between fetches while fetching keeps failing (a refused token is retried without waiting longer)."""
_MOST_DOUBLINGS = 16
"""Past the longest wait; counting failures no further keeps the doubling from overflowing."""
BUILD_LIMIT_SECONDS = 5 * 60.0
"""How long Zensical may take to render one build."""
STALE_AFTER = timedelta(minutes=15)
"""How old the last good fetch may be before the site counts as stale."""
SHOWN_FINDINGS = 5
"""How many of the checker's errors a failed build's message names."""

REPO_DIR = "repo"
BUILDS_DIR = "builds"
CURRENT = "current"
NOTES_DIR = "notes"
RENDER_DIR = "render"
NOTE_INDEX = "ids.json"
BUILD_FILE = "build.json"

_UNREADABLE_BUILD = (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError)
"""What reading a build's record or note index raises when a file is missing, damaged or of another shape."""

_log = logging.getLogger(__name__)

type Clock = Callable[[], datetime]


class Renderer(Protocol):
    """Renders a site model into HTML, as :func:`lantern.site.zensical.render` does."""

    def __call__(self, model: SiteModel, out: Path, *, island_class: str, timeout: float | None = None) -> Path:
        """Render the model into ``out``; return the folder holding the HTML."""
        ...


class BuildError(Exception):
    """A commit can't be built; the message says why."""


@dataclass(frozen=True)
class Status:
    """What the build loop knows, for ``/api/status`` and the page banner.

    Attributes:
        started_at: When the service started.
        commit: The commit the site was built from; None before the first good build.
        built_at: When that build finished.
        last_fetch_at: When the last fetch worked.
        fetch_error: Why the last fetch failed; None when it worked.
        build_error: Why the newest commit didn't build; None when the site is built from it.
        next_fetch_at: When the next fetch is due; None until the first poll ends.
    """

    started_at: datetime
    commit: str | None = None
    built_at: datetime | None = None
    last_fetch_at: datetime | None = None
    fetch_error: str | None = None
    build_error: str | None = None
    next_fetch_at: datetime | None = None

    @property
    def error(self) -> str | None:
        """What is wrong, the build first; None when nothing is."""
        return self.build_error or self.fetch_error

    @property
    def ok(self) -> bool:
        """True when there is a site, and the last fetch and build both worked."""
        return self.commit is not None and self.error is None

    def stale(self, now: datetime) -> bool:
        """Tell whether the last good fetch, or the start when there was none, is older than ``STALE_AFTER``."""
        return now - (self.last_fetch_at or self.started_at) > STALE_AFTER


@dataclass(frozen=True)
class Served:
    """The build being served, as the threads API reads it.

    Attributes:
        commit: The commit it was built from.
        notes: The note index: each note's key, with its page and path.
    """

    commit: str
    notes: Mapping[str, NoteEntry]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Builder:
    """Fetches the notes repo and builds each new commit; one poll at a time, from one thread."""

    def __init__(
        self,
        data: Path,
        clone: Clone,
        manifest: KitManifest,
        *,
        render: Renderer = zensical.render,
        clock: Clock = _utc_now,
    ) -> None:
        """Pick up the build already being served, if any; nothing is fetched yet.

        Args:
            data: The data folder.
            clone: The clone of the notes repo, in ``data/repo``.
            manifest: The kit's contract, for the checker and the renderer.
            render: The renderer.
            clock: Gives the time, in UTC.
        """
        self.data = data
        self.now = clock
        self._clone = clone
        self._manifest = manifest
        self._render = render
        self._failed: str | None = None
        self._fetch_failures = 0
        self._lock = threading.Lock()
        self._last_served: tuple[str, Served] | None = None
        commit, built_at, self._built_by = self._served_build()
        self._status = Status(started_at=clock(), commit=commit, built_at=built_at)

    def status(self) -> Status:
        """What the loop knows now."""
        with self._lock:
            return self._status

    def site(self) -> Path | None:
        """The folder of HTML being served, or None before the first good build.

        The link is followed now, so one request reads one build even if another is swapped in.
        """
        current = self.data / CURRENT
        if not current.is_dir():
            return None
        return current.resolve() / RENDER_DIR / zensical.SITE_DIR

    def served(self) -> Served | None:
        """The commit and note index of the build being served; None before the first good build or if unreadable.

        Both come from the build ``current`` links to now, and are read again only once another
        build is swapped in.
        """
        try:
            folder = (self.data / CURRENT).resolve(strict=True)
        except OSError:
            return None
        with self._lock:
            # each build gets a new folder name, so the name alone tells whether the cache is this build's
            if self._last_served is not None and self._last_served[0] == folder.name:
                return self._last_served[1]
        try:
            served = Served(_read_record(folder)[0], load_note_index(folder / NOTE_INDEX))
        except _UNREADABLE_BUILD as problem:
            _log.warning("the served build in %s can't be read (%s): threads wait for the next build", folder, problem)
            return None
        with self._lock:
            self._last_served = (folder.name, served)
        return served

    def poll(self) -> float:
        """Fetch, and build the main branch if it moved to a commit not yet tried.

        Returns:
            How many seconds to wait before the next poll: longer while fetching keeps failing, except
            when GitHub refuses the token, which a fix on GitHub's side mends without a restart.
        """
        wait = self._poll()
        self._update(next_fetch_at=self.now() + timedelta(seconds=wait))
        return wait

    def _poll(self) -> float:
        try:
            head = self._fetch()
        except Exception as problem:  # anything at all keeps the loop polling
            message = f"fetching the notes repo failed: {_for_the_service(problem)}"
            if isinstance(problem, GitError | auth.AuthError | OSError):
                _log.warning("%s", message)
            else:
                _log.exception("unexpected error fetching")
            self._update(fetch_error=message)
            if isinstance(problem, auth.AuthError):
                return POLL_SECONDS
            self._fetch_failures = min(self._fetch_failures + 1, _MOST_DOUBLINGS)
            return min(POLL_SECONDS * 2**self._fetch_failures, MAX_BACKOFF_SECONDS)
        self._fetch_failures = 0
        self._update(last_fetch_at=self.now(), fetch_error=None)
        unchanged = head == self.status().commit
        if unchanged and self._built_by == VERSION:  # also when the branch was moved back to it
            self._failed = None
            self._update(build_error=None)
            return POLL_SECONDS
        if head == self._failed:
            return POLL_SECONDS
        if unchanged:
            built_by = f"lantern {self._built_by}" if self._built_by else "a lantern before 0.1.2"
            _log.info("building commit %s again: %s built it, this is lantern %s", head[:12], built_by, VERSION)
        try:
            self._build(head)
        except Exception as problem:  # anything at all keeps the last good site up
            if not isinstance(problem, BuildError | GitError | zensical.RenderError | ValueError | OSError):
                _log.exception("unexpected error building %s", head)
            self._failed = head
            message = f"building commit {head[:12]} failed: {problem}"
            _log.warning("%s", message)
            self._update(build_error=message)
        return POLL_SECONDS

    def _update(self, **changes: str | datetime | None) -> None:
        with self._lock:
            self._status = replace(self._status, **changes)

    def _served_build(self) -> tuple[str | None, datetime | None, str | None]:
        """The commit, build time and Lantern version of the build ``current`` links to, if it can be read."""
        file = self.data / CURRENT / BUILD_FILE
        try:
            return _read_record(file.parent)
        except FileNotFoundError:
            return None, None, None
        except _UNREADABLE_BUILD as problem:
            _log.warning("%s can't be read (%s): the site counts as unbuilt until the next build", file, problem)
            return None, None, None

    def _fetch(self) -> str:
        """Fetch the main branch, cloning first when the clone is missing or has never fetched it."""
        if self._has_fetched():
            return self._clone.fetch()
        shutil.rmtree(self._clone.path, ignore_errors=True)  # what an interrupted clone left
        self._clone.clone()
        return self._clone.remote_head()

    def _has_fetched(self) -> bool:
        if not (self._clone.path / space.GIT_DIR).is_dir():
            return False
        try:
            self._clone.remote_head()
        except GitError:
            return False
        return True

    def _build(self, commit: str) -> None:
        started = self.now()
        builds = self.data / BUILDS_DIR
        builds.mkdir(parents=True, exist_ok=True)
        # A new folder each time, so building the served commit again never touches the live site.
        folder = Path(tempfile.mkdtemp(prefix=f"{commit}-", dir=builds))
        try:
            notes = folder / NOTES_DIR
            self._clone.export(commit, notes)
            if problem := space.space_format_problem(notes):
                raise BuildError(problem)
            tree = folder_tree(notes)
            findings = errors(check(tree, tree.paths(), self._manifest))
            if findings:
                shown = "".join(f"\n{finding.headline(str(finding.path))}" for finding in findings[:SHOWN_FINDINGS])
                more = len(findings) - SHOWN_FINDINGS
                raise BuildError(
                    f"the checker found {len(findings)} error(s):{shown}" + (f"\n…and {more} more" if more > 0 else "")
                )
            model = build_model(notes, self._clone.file_dates(commit))
            self._render(
                model, folder / RENDER_DIR, island_class=self._manifest.island_class, timeout=BUILD_LIMIT_SECONDS
            )
            write_note_index(model, folder / NOTE_INDEX)
            built_at = self.now()
            record = {"commit": commit, "built_at": built_at.isoformat(), "version": VERSION}
            (folder / BUILD_FILE).write_text(json.dumps(record) + "\n", encoding="utf-8")
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        self._swap(folder)
        self._failed = None
        self._built_by = VERSION
        self._update(commit=commit, built_at=built_at, build_error=None)
        _log.info("built commit %s in %.1f s", commit[:12], (built_at - started).total_seconds())

    def _swap(self, folder: Path) -> None:
        """Point ``current`` at a build folder in one step, then delete every build but it and the one it replaced.

        Deleting the rest also clears what a crash in an earlier build left.
        """
        current = self.data / CURRENT
        previous = current.resolve().name if current.is_symlink() else None
        link = self.data / f"{CURRENT}.new"
        link.unlink(missing_ok=True)
        link.symlink_to(Path(BUILDS_DIR, folder.name), target_is_directory=True)
        link.replace(current)
        for build in folder.parent.iterdir():
            if build.name not in {folder.name, previous}:
                shutil.rmtree(build, ignore_errors=True)


def _read_record(folder: Path) -> tuple[str, datetime, str | None]:
    """The commit, build time and Lantern version a build folder's record holds (no version before 0.1.2)."""
    record = json.loads((folder / BUILD_FILE).read_text(encoding="utf-8"))
    built_by = record.get("version")
    return str(record["commit"]), datetime.fromisoformat(record["built_at"]), str(built_by) if built_by else None


def _for_the_service(problem: Exception) -> str:
    """A fetch failure, worded for the service: a refused token is fixed where the service reads it."""
    if not isinstance(problem, auth.AuthError):
        return str(problem)
    return f"{auth.REFUSED}: {auth.service_token_fix()}" + (f"\n{problem.said}" if problem.said else "")


def run(builder: Builder, stop: threading.Event) -> None:
    """Poll until ``stop`` is set.

    Args:
        builder: The builder.
        stop: Set it to end the loop; it is checked between polls.
    """
    while not stop.is_set():
        stop.wait(builder.poll())
