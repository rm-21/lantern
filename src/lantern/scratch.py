"""The scratch clone of the notes repo: a disposable copy, never a source (DESIGN.md §3.3)."""

from pathlib import Path


def clone_dir() -> Path:
    """Where the scratch clone lives: ``~/.cache/lantern/lantern-notes``."""
    return Path.home() / ".cache" / "lantern" / "lantern-notes"
