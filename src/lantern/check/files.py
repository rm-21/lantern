"""File rules: allowed types and places, names, sizes, no symbolic links, and no clashing paths or URLs."""

from collections import defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath

from lantern import space
from lantern.check.context import Context
from lantern.check.findings import Finding, error, warning

_ASSET_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_.")


def check_file(path: PurePosixPath, context: Context) -> Iterator[Finding]:
    """Check one file's type, place, name, size and encoding.

    Args:
        path: A path in the tree.
        context: The tree.

    Yields:
        A finding per problem.
    """
    project = space.project_of(path)
    if project is None:
        if path.parts[0] != space.META_DIR:
            yield warning(
                path,
                None,
                "top-level",
                "files at the top of the space aren't part of any project and are ignored by the build",
                "move it into a project's folder, or remove it",
            )
        return
    if len(path.parts) == 2 and path.name == space.PROJECT_FILE:
        return
    if context.tree.is_symlink(path):
        yield error(path, None, "symlink", "symbolic links aren't allowed", "replace the link with the file itself")
        return
    if path.suffix != space.NOTE_SUFFIX and path.suffix not in space.ASSET_SUFFIXES:
        yield error(
            path,
            None,
            "file-type",
            f"'{path.suffix or path.name}' files aren't allowed",
            f"notes are .md; {space.ASSETS_DIR}/ holds {', '.join(sorted(space.ASSET_SUFFIXES))}",
        )
        return
    if space.is_asset(path) and path.suffix == space.NOTE_SUFFIX:
        yield error(
            path, None, "file-place", f"notes can't live in {space.ASSETS_DIR}/", "move it out of the assets folder"
        )
    elif not space.is_asset(path) and path.suffix != space.NOTE_SUFFIX:
        yield error(
            path,
            None,
            "file-place",
            f"images and data files go in the project's top-level {space.ASSETS_DIR}/ folder",
            f"move it to {project}/{space.ASSETS_DIR}/ and update the links to it",
        )
    yield from _check_name(path)
    if (size := context.tree.size(path)) > space.MAX_FILE_BYTES:
        yield error(
            path,
            None,
            "file-size",
            f"the file is {size:,} bytes; the limit is {space.MAX_FILE_BYTES:,}",
            "split the note, or make the image or data smaller",
        )
    if path.suffix not in space.TEXT_SUFFIXES:
        return
    text = context.text(path)
    if text is None:
        yield error(path, None, "file-encoding", "the file isn't valid UTF-8", "save it as UTF-8")
    elif text.startswith("\ufeff"):
        yield error(
            path,
            None,
            "file-encoding",
            "the file starts with a byte-order mark, which hides its front matter",
            "save it as UTF-8 without a BOM",
        )


def _check_name(path: PurePosixPath) -> Iterator[Finding]:
    names = path.parts[1:]
    if space.is_asset(path):
        if any(not set(name) <= _ASSET_NAME_CHARS for name in names):
            yield error(
                path,
                None,
                "file-name",
                "asset names use lowercase letters, digits, '-', '_' and '.' only",
                "rename it, e.g. rate-limits.png, and update the links to it",
            )
        return
    stems = [*names[:-1], PurePosixPath(names[-1]).stem]
    if not all(space.SLUG_RE.fullmatch(stem) for stem in stems):
        yield error(
            path,
            None,
            "file-name",
            "note and folder names are lowercase words joined by hyphens",
            "rename it, e.g. rate-limits.md, and update the links to it",
        )


def check_project(project: str, scope: frozenset[PurePosixPath], context: Context) -> Iterator[Finding]:
    """Check a whole project: its total size, and paths or URLs that would clash.

    Args:
        project: The project's name.
        scope: The paths being checked; clashes are reported on those among them.
        context: The tree.

    Yields:
        A finding per problem.
    """
    paths = context.project_paths(project)
    total = sum(context.tree.size(path) for path in paths)
    if total > space.MAX_PROJECT_BYTES:
        yield error(
            PurePosixPath(project),
            None,
            "project-size",
            f"the project's files add up to {total:,} bytes; the limit is {space.MAX_PROJECT_BYTES:,}",
            "make images and data smaller, or split the project",
        )

    by_lower: dict[str, list[PurePosixPath]] = defaultdict(list)
    for path in paths:
        by_lower[str(path).lower()].append(path)
    for same in by_lower.values():
        for path in same:
            if len(same) > 1 and path in scope:
                others = ", ".join(str(other) for other in same if other != path)
                yield error(
                    path,
                    None,
                    "case-clash",
                    f"differs only in letter case from {others}",
                    "rename one of them; names are lowercase",
                )

    notes = [path for path in paths if space.is_note(path)]
    by_url: dict[str, list[PurePosixPath]] = defaultdict(list)
    for path in notes:
        by_url[space.url_of(path)].append(path)
    folder_urls = {f"/{folder}/" for path in notes for folder in path.parents if len(folder.parts) >= 2}
    for path in notes:
        url = space.url_of(path)
        clash = [str(other) for other in by_url[url] if other != path]
        if path.name != space.INDEX_NAME and url in folder_urls:
            clash.append(f"the folder {url.strip('/')}/")
        if clash and path in scope:
            yield error(
                path,
                None,
                "url-clash",
                f"its URL {url} is also taken by {', '.join(clash)}",
                f"rename it, or move it into the folder as {space.INDEX_NAME}",
            )
