"""The files the checker reads: a folder laid out like the notes repo, or a project laid over one (DESIGN.md §6)."""

from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Protocol

from lantern import space


class Tree(Protocol):
    """Read-only access to a tree laid out like the notes repo, by path relative to its top."""

    @property
    def complete(self) -> bool:
        """True when every project of the space is present, so a missing link target is an error."""
        ...

    def paths(self) -> frozenset[PurePosixPath]:
        """Every file in the tree, symbolic links included."""
        ...

    def is_symlink(self, path: PurePosixPath) -> bool:
        """Tell whether a file is a symbolic link."""
        ...

    def size(self, path: PurePosixPath) -> int:
        """A file's size in bytes; 0 for a symbolic link."""
        ...

    def read_bytes(self, path: PurePosixPath) -> bytes:
        """A file's contents; empty for a symbolic link, which is never followed."""
        ...


def _walk(top: Path) -> dict[PurePosixPath, Path]:
    files: dict[PurePosixPath, Path] = {}
    for folder, dirs, names in top.walk():
        links = [entry for entry in dirs if (folder / entry).is_symlink()]
        dirs[:] = [entry for entry in dirs if entry not in links and entry != space.GIT_DIR]
        for entry in [*names, *links]:
            files[PurePosixPath((folder / entry).relative_to(top).as_posix())] = folder / entry
    return files


class _FileTree:
    def __init__(self, files: Mapping[PurePosixPath, Path], *, complete: bool) -> None:
        self._files = dict(files)
        self._complete = complete

    @property
    def complete(self) -> bool:
        return self._complete

    def paths(self) -> frozenset[PurePosixPath]:
        return frozenset(self._files)

    def is_symlink(self, path: PurePosixPath) -> bool:
        return self._files[path].is_symlink()

    def size(self, path: PurePosixPath) -> int:
        file = self._files[path]
        return 0 if file.is_symlink() else file.stat().st_size

    def read_bytes(self, path: PurePosixPath) -> bytes:
        file = self._files[path]
        return b"" if file.is_symlink() else file.read_bytes()


def folder_tree(top: Path) -> Tree:
    """A real folder laid out like the notes repo: a clone, or an exported commit.

    Args:
        top: The folder; ``.git`` folders are skipped.

    Returns:
        A complete tree.
    """
    return _FileTree(_walk(top), complete=True)


def overlay_tree(space_dir: Path | None, project: str, files: Mapping[PurePosixPath, Path]) -> Tree:
    """A project's files laid over the space, replacing that project's folder.

    Args:
        space_dir: A clone of the notes repo, or None when there is none yet.
        project: The project's name: its folder in the space.
        files: The project's files by their path in the space, as ``config.project_files`` lists them.

    Returns:
        A tree that is complete only when a clone was given.
    """
    base = {} if space_dir is None else _walk(space_dir)
    kept = {path: file for path, file in base.items() if path.parts[0] != project}
    return _FileTree({**kept, **files}, complete=space_dir is not None)
