"""The scratch clone of the notes repo: a disposable copy, never a source (DESIGN.md §3.3).

Publish locks it, then makes it exactly the remote's main branch; any state left behind by an
earlier run is thrown away, by re-cloning when a reset isn't enough.
"""

import fcntl
import shutil
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from lantern import settings, space
from lantern.git_repo import Clone, GitError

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
    """Make the clone exactly the remote's main branch, cloning it if missing or broken.

    Args:
        clone: The scratch clone; hold :func:`locked` around this and the work that follows.

    Raises:
        AuthError: GitHub refused the token.
        GitError: The repo can't be reached or cloned.
        ScratchError: The space's format is newer than this Lantern, or its ``meta.yaml`` is bad.
    """
    git_dir = clone.path / space.GIT_DIR
    if git_dir.is_dir() and not any((git_dir / name).exists() for name in _LEFTOVERS):
        try:
            clone.reset_to_remote()
        except GitError:  # AuthError isn't one: a refused token is never fixed by cloning again
            _make_again(clone)
    else:
        _make_again(clone)
    _check_format(clone.path)


def _make_again(clone: Clone) -> None:
    shutil.rmtree(clone.path, ignore_errors=True)
    clone.clone()


def _check_format(top: Path) -> None:
    meta = top / space.META_FILE
    try:
        found = space.read_space_format(meta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ScratchError(
            f"the notes repo has no {space.META_FILE}: create it holding 'format: {space.SPACE_FORMAT}' "
            "(DESIGN.md §15.3)"
        ) from None
    except UnicodeDecodeError:
        raise ScratchError(f"the notes repo's {space.META_FILE} isn't UTF-8 text") from None
    except OSError as problem:
        raise ScratchError(f"the notes repo's {space.META_FILE} can't be read ({problem.strerror})") from None
    except ValueError as problem:
        raise ScratchError(f"the notes repo's {space.META_FILE} {problem}") from None
    if found > space.SPACE_FORMAT:
        raise ScratchError(
            f"the notes repo is in format {found}; this lantern knows up to {space.SPACE_FORMAT}: upgrade lantern"
        )
