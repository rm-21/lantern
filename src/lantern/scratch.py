"""The scratch clone of the notes repo: a disposable copy, never a source (DESIGN.md §3.3).

Publish locks it, then makes it exactly the remote's main branch; any state left behind by an
earlier run is thrown away, by re-cloning when a reset isn't enough. Agents' sandboxes can write the
clone, and the user's own publish uses it next, so a clone whose git setup isn't what cloning made (a
planted hook or setting) is never used: it is made again.
"""

import fcntl
import shutil
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from lantern import settings, space
from lantern.git_repo import BRANCH, Clone, GitError

LOCK_WAIT_SECONDS = 60.0
_LEFTOVERS = ("index.lock", "rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")
"""Entries in ``.git`` that an interrupted command leaves; with any of them, the clone is made again."""


class ScratchError(Exception):
    """The scratch clone can't be used; the message says what to do."""


def clone_dir() -> Path:
    """Where the scratch clone lives: ``~/.cache/lantern/lantern-notes``."""
    return settings.cache_dir() / "lantern-notes"


@contextmanager
def locked(folder: Path, wait: float = LOCK_WAIT_SECONDS) -> Generator[None]:
    """Hold the clone's lock, so two Lantern commands never use it at once.

    The lock is a file beside the clone, released when the process ends, even by a crash.

    Args:
        folder: The clone's folder.
        wait: How many seconds to wait for another command to finish.

    Yields:
        Nothing; the lock is held until the block ends.

    Raises:
        ScratchError: When another command still holds it after ``wait`` seconds.
    """
    folder.parent.mkdir(parents=True, exist_ok=True)
    with folder.with_name(f"{folder.name}.lock").open("w") as lock:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ScratchError(
                        f"another lantern command has been using {folder} for {wait:.0f} s: wait for it, then retry"
                    ) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def refresh(clone: Clone) -> None:
    """Make the clone exactly the remote's main branch, cloning it again if missing, broken or its git setup changed.

    Args:
        clone: The scratch clone; hold :func:`locked` around this and the work that follows.

    Raises:
        AuthError: GitHub refused the token.
        GitError: The repo can't be reached or cloned.
        ScratchError: The repo has no main branch yet, the space's format is newer than this Lantern, or its
            ``meta.yaml`` is bad.
    """
    git_dir = clone.path / space.GIT_DIR
    if clone.setup_problem() is None and not any((git_dir / name).exists() for name in _LEFTOVERS):
        try:
            clone.reset_to_remote()
        except GitError:  # AuthError isn't one: a refused token is never fixed by cloning again
            _make_again(clone)
    else:
        _make_again(clone)
    if problem := space.space_format_problem(clone.path):
        raise ScratchError(problem)


def _make_again(clone: Clone) -> None:
    if clone.path.is_symlink():  # rmtree refuses a link, and the clone would then fail on the path being taken
        clone.path.unlink()
    shutil.rmtree(clone.path, ignore_errors=True)
    try:
        clone.clone()
    except GitError as failed:
        try:
            empty = not clone.remote_has_branch()
        except GitError:
            raise failed from None  # not reached at all: the clone's own error says so
        if empty:  # reached, but empty: say how to start it, not that git failed
            raise ScratchError(
                f"the notes repo {clone.url} has no {BRANCH} branch yet (a new repo has none): give it a first "
                f"commit on {BRANCH} holding {space.META_FILE} with 'format: {space.SPACE_FORMAT}' (DESIGN.md §15.3)"
            ) from None
        raise
