"""``lantern init`` and ``lantern new``: a project's ``lantern.yaml``, and new notes (DESIGN.md §3.1, §3.2)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PurePosixPath

import yaml

from lantern import config, git_repo, notes_md, space

SKIPPED_STEMS = frozenset({"readme", "claude", "gemini", "agents", "changelog", "plan", "plans"})
"""Markdown files ``init`` leaves out, by lowercase name without ``.md``: they aren't learning notes."""
SKIPPED_FOLDERS = frozenset({"plan", "plans", "src"})
"""Folders ``init`` leaves out, by lowercase name: plans, and source code (its Markdown belongs to the code)."""
_PACKAGE_MARKER = "__init__.py"
"""A folder holding this is a Python package: ``init`` leaves out the Markdown in it, as package data."""


class ScaffoldError(Exception):
    """``init`` or ``new`` can't go ahead; the message says what to do."""


def _template() -> str:
    return resources.files("lantern").joinpath("templates", "note.md").read_text(encoding="utf-8")


def _yaml_text(value: str) -> str:
    """A string as one YAML scalar, quoted when it must be."""
    return yaml.safe_dump(value, allow_unicode=True, width=1_000_000).removesuffix("\n...\n").strip()


def new_note(project: config.ProjectConfig, title: str, *, folder: str | None, file: str | None) -> Path:
    """Create a note from the template, with a fresh id and an empty summary.

    Args:
        project: The project's config.
        title: The note's title.
        folder: A folder under ``root`` to put it in, or None for ``root`` itself.
        file: Its file name, or None to make one from the title.

    Returns:
        The new file.

    Raises:
        ScaffoldError: The title, folder or name isn't usable, the file exists, or it can't be written.
    """
    title = title.strip()
    if not title:
        raise ScaffoldError("the title is empty: give the note a title")
    if file is None and not space.file_slug(title):
        raise ScaffoldError("the title has no letters or digits to name the file: choose a name with --file")
    name = file if file is not None else f"{space.file_slug(title)}{space.NOTE_SUFFIX}"
    stem = name.removesuffix(space.NOTE_SUFFIX)
    if not name.endswith(space.NOTE_SUFFIX) or not space.SLUG_RE.fullmatch(stem):
        raise ScaffoldError(f"--file {name!r} must be lowercase words joined by hyphens, ending in .md")
    parts = PurePosixPath(folder).parts if folder else ()
    if not all(space.SLUG_RE.fullmatch(part) for part in parts):
        raise ScaffoldError(f"--dir {folder!r} must be folder names of lowercase words joined by hyphens")
    if space.is_asset(PurePosixPath(project.name, *parts, name)):
        raise ScaffoldError(f"notes can't live in {space.ASSETS_DIR}/: choose another --dir")
    path = project.root_dir.joinpath(*parts, name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except FileExistsError, NotADirectoryError:
        raise ScaffoldError(f"--dir {folder!r} is a file, not a folder: choose another --dir") from None
    except OSError as problem:
        raise _unwritable(path.parent, problem) from None
    try:
        with path.open("x", encoding="utf-8") as stream:  # "x": never overwrite
            stream.write(_template().format(id=space.new_id(), title=_yaml_text(title)))
    except FileExistsError:
        raise ScaffoldError(f"{path} already exists: choose another name with --file") from None
    except OSError as problem:
        raise _unwritable(path, problem) from None
    return path


def _unwritable(path: Path, problem: OSError) -> ScaffoldError:
    return ScaffoldError(f"{path} can't be written ({problem.strerror}): fix its permissions, then run it again")


@dataclass(frozen=True)
class NotePlan:
    """What ``init`` would do to one note.

    Attributes:
        path: The note, relative to the project folder.
        changes: Each change, in words, or why the note is left alone; empty when it needs none.
        text: The note's new text; None when nothing is written to it.
    """

    path: PurePosixPath
    changes: tuple[str, ...]
    text: str | None


@dataclass(frozen=True)
class InitPlan:
    """What ``init`` would write.

    Attributes:
        config_text: The proposed ``lantern.yaml``.
        notes: Each note found, with its changes.
    """

    config_text: str
    notes: tuple[NotePlan, ...]


def plan_init(project_dir: Path, *, island_class: str, only: Sequence[PurePosixPath] = ()) -> InitPlan:
    """Find a project's notes and propose its ``lantern.yaml`` and their front matter.

    Args:
        project_dir: The project folder (where ``lantern.yaml`` goes).
        island_class: The kit's island class, so a heading inside an island isn't taken for the title.
        only: Files and folders, relative to the project folder, to take the notes from; empty for all.

    Returns:
        The plan; nothing is written.

    Raises:
        ScaffoldError: ``lantern.yaml`` exists, no note was found, or a path in ``only`` holds none.
    """
    if (project_dir / config.CONFIG_NAME).exists():
        raise ScaffoldError(f"{project_dir / config.CONFIG_NAME} already exists: edit it instead")
    found = _find_notes(project_dir)
    if not found:
        raise ScaffoldError(
            f"no Markdown notes in {project_dir} (README, agent files, changelogs, plans, hidden folders and "
            "source code are left out): write one with `lantern new` after creating lantern.yaml by hand"
        )
    if only:
        if empty := [str(path) for path in only if not any(note.is_relative_to(path) for note in found)]:
            raise ScaffoldError(
                f"no notes in {', '.join(empty)}: name files or folders that hold notes (run `lantern init` "
                "to list them)"
            )
        found = [note for note in found if any(note.is_relative_to(path) for path in only)]
    root = PurePosixPath(*_common_parts([path.parent.parts for path in found]))
    include = [str(path.relative_to(root)) for path in found]
    if (project_dir / root / space.ASSETS_DIR).is_dir():
        include.append(f"{space.ASSETS_DIR}/**")
    notes = tuple(_plan_note(project_dir, path, island_class) for path in found)
    return InitPlan(_config_text(project_dir.name, root, include), notes)


def write_init(project_dir: Path, plan: InitPlan) -> None:
    """Write what :func:`plan_init` proposed.

    Args:
        project_dir: The project folder.
        plan: The plan.

    Raises:
        ScaffoldError: A note to change has uncommitted changes, or a file can't be written.
    """
    changed = [note.path for note in plan.notes if note.text is not None]
    if dirty := git_repo.uncommitted(project_dir, changed):
        raise ScaffoldError(
            "these notes have uncommitted changes; commit or stash them first, so init's edits are easy to review:\n"
            + "\n".join(f"  {path}" for path in dirty)
        )
    # the notes first: lantern.yaml makes init refuse to run again, so it is written only once they are
    writes = [(project_dir / note.path, note.text) for note in plan.notes if note.text is not None]
    for path, text in [*writes, (project_dir / config.CONFIG_NAME, plan.config_text)]:
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as problem:
            raise _unwritable(path, problem) from None


def _find_notes(project_dir: Path) -> list[PurePosixPath]:
    listed = git_repo.listed_files(project_dir)
    if listed is None:
        listed = space.list_files(project_dir)
    return sorted(
        path
        for path in listed
        if path.suffix == space.NOTE_SUFFIX
        and path.stem.lower() not in SKIPPED_STEMS
        and not any(part.startswith(".") for part in path.parts)  # .claude/, .github/: tooling, not notes
        and not any(part.lower() in SKIPPED_FOLDERS for part in path.parts[:-1])
        and not _in_package(project_dir, path)
        and (project_dir / path).is_file()
        and not (project_dir / path).is_symlink()
    )


def _in_package(project_dir: Path, path: PurePosixPath) -> bool:
    """Whether a file lies in a Python package: a folder on its way down holds ``__init__.py``."""
    return any((project_dir / folder / _PACKAGE_MARKER).is_file() for folder in path.parents if folder.parts)


def _common_parts(paths: list[tuple[str, ...]]) -> tuple[str, ...]:
    common = paths[0]
    for parts in paths[1:]:
        length = 0
        while length < min(len(common), len(parts)) and common[length] == parts[length]:
            length += 1
        common = common[:length]
    return common


def _usable_name(name: str) -> bool:
    try:
        loads_as = space.load_yaml(name or "''")  # a number, a date or a YAML word isn't a name
    except yaml.YAMLError:  # an impossible date, such as 2024-13-45
        return False
    return space.name_problem(loads_as) is None  # a reserved name is refused here too


def _name_for(folder_name: str) -> str:
    """The project's name, from its folder's: as it is, else with ``-notes`` (a reserved word), else ``notes``."""
    slug = space.file_slug(folder_name)
    return next((name for name in (slug, f"{slug}-notes") if slug and _usable_name(name)), "notes")


def _title_for(folder_name: str) -> str:
    """The project's title, from its folder's name: words split at hyphens and underscores, each capitalised."""
    return " ".join(word[:1].upper() + word[1:] for word in re.split(r"[-_\s]+", folder_name) if word)


def _config_text(folder_name: str, root: PurePosixPath, include: list[str]) -> str:
    name = _name_for(folder_name)
    lines = [
        f"version: {config.CONFIG_VERSION}",
        f"project_id: {space.new_id()}           # never change it: it proves which project owns its folder",
        f"name: {name}                     # its folder in the space: lowercase words joined by hyphens",
        f"title: {_yaml_text(_title_for(folder_name) or folder_name)}",
        'summary: ""                       # write one sentence for the home page',
        f"root: {_yaml_text(str(root))}",
        "include:",
        *(f"  - {_yaml_text(pattern)}" for pattern in include),
    ]
    return "\n".join(lines) + "\n"


def _left_alone(path: PurePosixPath, reason: str) -> NotePlan:
    return NotePlan(path, (f"left alone: {reason}; fix it by hand",), None)


def _plan_note(project_dir: Path, path: PurePosixPath, island_class: str) -> NotePlan:
    try:
        text = (project_dir / path).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return _left_alone(path, "it isn't UTF-8 text")
    block = space.split_front_matter(text)
    if block is None and space.opens_front_matter(text):
        return _left_alone(path, "its front matter is never closed")
    fields: dict[str, object] = {}
    if block is not None:
        try:
            loaded = space.load_yaml(block.text)
        except yaml.YAMLError:
            return _left_alone(path, "its front matter isn't valid YAML")
        loaded = {} if loaded is None else loaded  # an empty block: every field is missing
        if not isinstance(loaded, dict):
            return _left_alone(path, "its front matter isn't a YAML mapping")
        fields = loaded
    body = block.body if block is not None else text
    body_line = block.body_line if block is not None else 1
    front = block.text if block is not None else ""
    changes: list[str] = [] if block is not None else ["add front matter"]
    if not fields.get("id"):
        note_id = space.new_id()
        front = _set_field(front, "id", note_id)
        changes.append(f"add id {note_id}")
    if not fields.get("title"):
        title, without_heading = _title_from(body, body_line, path, island_class)
        front = _set_field(front, "title", _yaml_text(title))
        if without_heading is None:
            changes.append(f"title {title!r} from the file name")
        else:
            body = without_heading
            changes.append(f"title {title!r} from its heading, which is removed")
    if "summary" not in fields:  # an empty one is the writer's to fill, as `lantern new` leaves it
        front = _set_field(front, "summary", '""')
        changes.append("add an empty summary: write one")
    if not changes:
        return NotePlan(path, (), None)
    fence = space.FRONT_MATTER_FENCE
    return NotePlan(path, tuple(changes), f"{fence}\n{front}{fence}\n{body}")


def _set_field(front: str, key: str, value: str) -> str:
    """Set a top-level field in front matter text: replace its line if it has one, else add one."""
    line = f"{key}: {value}\n"
    existing = re.compile(rf"^{key}[ \t]*:.*\n?", re.MULTILINE)
    if existing.search(front):
        return existing.sub(lambda _: line, front, count=1)
    return f"{front}{line}"


def _title_from(body: str, body_line: int, path: PurePosixPath, island_class: str) -> tuple[str, str | None]:
    """The title: the first level-1 heading, removed from the body; else made from the file name.

    Returns:
        The title, and the body without the heading (None when there was no heading).
    """
    headings = [h for h in notes_md.scan(body, body_line, island_class=island_class).headings if h.level == 1]
    if not headings:
        return path.stem.replace("-", " ").replace("_", " ").capitalize(), None
    heading = headings[0]
    rows = space.lines(body)
    index = heading.line - body_line
    end = index + (1 if rows[index].lstrip().startswith("#") else 2)  # an underlined heading takes two lines
    while end < len(rows) and not rows[end].strip():
        end += 1
    kept = [*rows[:index], *rows[end:]]
    return heading.text, "".join(f"{row}\n" for row in kept)
