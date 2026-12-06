"""The notes repo's format (DESIGN.md §3, §6).

Ids, names, front matter, paths, URLs, heading anchors, ``.lantern.json``, ``meta.yaml`` and commit
trailers live here. Every other module asks here; none re-implements a rule from this file.
:func:`heading_anchors` gives the anchors Zensical makes, so a ``#heading`` link the checker accepts
is one the site really has.
"""

import json
import posixpath
import re
import secrets
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import yaml

# ── ids ──────────────────────────────────────────────────────────────────────

ID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
"""Crockford base32: digits and capitals without I, L, O and U."""
ID_LENGTH = 10
ID_RE = re.compile(rf"[{ID_ALPHABET}]{{{ID_LENGTH}}}")
"""An id's characters and length; ``is_id`` also refuses all digits, so validate with that."""


def new_id() -> str:
    """Make a fresh random id, used for notes and for projects.

    Returns:
        Ten random Crockford base32 characters, at least one of them a letter.
    """
    while True:
        value = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
        if not value.isdigit():  # YAML would read an all-digit id as a number
            return value


def is_id(value: object) -> bool:
    """Tell whether a value is a well-formed id.

    Args:
        value: Anything read from front matter or ``lantern.yaml``.

    Returns:
        True for a string of ten Crockford base32 characters, not all of them digits.
    """
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None and not value.isdigit()


# ── names ────────────────────────────────────────────────────────────────────

SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""Lowercase words joined by single hyphens: project names, tags, note and folder names.

Match it with ``fullmatch``: ``$`` would accept a final newline."""
ASSETS_DIR = "assets"
"""The folder, at the top of a project, holding its images and data files."""
TAGS_DIR = "tags"
"""The top-level folder of the site holding Lantern's tags page."""
LANTERN_DIR = "lantern"
"""The top-level folder of the site holding the kit and its gallery."""
RESERVED_NAMES = frozenset({ASSETS_DIR, TAGS_DIR, LANTERN_DIR, "search", "api"})
"""Top-level folders of the site that a project may not take as its name."""


def name_problem(name: object) -> str | None:
    """Say what is wrong with a project name, if anything.

    Args:
        name: The ``name`` from ``lantern.yaml``.

    Returns:
        A sentence naming the problem, or None when the name is usable.
    """
    if not isinstance(name, str) or not SLUG_RE.fullmatch(name):
        return "must be lowercase letters and digits joined by single hyphens, e.g. 'orbit' or 'trading-notes'"
    if name in RESERVED_NAMES:
        return f"'{name}' is reserved by the site; reserved names are {', '.join(sorted(RESERVED_NAMES))}"
    return None


MAX_FILE_STEM = 60
"""The longest name ``lantern new`` makes from a title, without ``.md``."""


def file_slug(title: str) -> str:
    """Turn a title into a note's file name, without ``.md``.

    Args:
        title: The note's title.

    Returns:
        ASCII lowercase words joined by hyphens, at most :data:`MAX_FILE_STEM` characters: cut
        after a whole word, or inside the first word when it alone is longer; empty when the title
        has no ASCII letters or digits.
    """
    ascii_text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[a-z0-9]+", ascii_text.lower())
    slug = ""
    for word in words:
        longer = f"{slug}-{word}" if slug else word
        if len(longer) > MAX_FILE_STEM:
            return slug or word[:MAX_FILE_STEM]
        slug = longer
    return slug


# ── the notes repo's layout ──────────────────────────────────────────────────

META_DIR = ".lantern"
"""The top-level folder holding the space's own files (``meta.yaml``)."""
META_FILE = PurePosixPath(META_DIR, "meta.yaml")
"""The space's own file, holding ``format: <SPACE_FORMAT>``."""
SPACE_FORMAT = 1
"""The newest space format this version of Lantern reads and writes."""
GIT_DIR = ".git"
"""Skipped at any depth when listing a project's or the space's files."""
PROJECT_FILE = ".lantern.json"
"""The file in each project folder naming the project that owns it."""
NOTE_SUFFIX = ".md"
INDEX_NAME = "index.md"
"""A note with this name introduces its folder and takes the folder's URL."""
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg"})
DATA_SUFFIXES = frozenset({".csv", ".json"})
ASSET_SUFFIXES = IMAGE_SUFFIXES | DATA_SUFFIXES
TEXT_SUFFIXES = frozenset({NOTE_SUFFIX, ".svg"}) | DATA_SUFFIXES
"""Files read as UTF-8 text (and scanned for secrets)."""
MAX_FILE_BYTES = 1_000_000
MAX_PROJECT_BYTES = 20_000_000


def list_files(top: Path) -> dict[PurePosixPath, Path]:
    """Every file under a folder laid out like the notes repo, by its path in the space.

    Symbolic links are listed, as files, and never followed; ``.git`` folders are skipped.

    Args:
        top: The folder: a clone, an exported commit, or a project's own folder.

    Returns:
        Each file's path relative to ``top``, mapped to the file.
    """
    files: dict[PurePosixPath, Path] = {}
    for folder, dirs, names in top.walk():
        links = [entry for entry in dirs if (folder / entry).is_symlink()]
        dirs[:] = [entry for entry in dirs if entry not in links and entry != GIT_DIR]
        for entry in sorted([*names, *links]):
            files[PurePosixPath((folder / entry).relative_to(top).as_posix())] = folder / entry
    return files


def project_of(path: PurePosixPath) -> str | None:
    """Name the project a path in the space belongs to.

    Args:
        path: A path relative to the top of the notes repo.

    Returns:
        The first folder of the path, or None for a top-level file or the space's own folder.
    """
    if len(path.parts) < 2 or path.parts[0].startswith("."):
        return None
    return path.parts[0]


def is_outside_projects(path: PurePosixPath) -> bool:
    """Tell whether a path is outside every project: the space's own folder, or a file at its top.

    A project's folder itself (``orbit``) is inside.
    """
    return project_of(path) is None and (path.parts[0].startswith(".") or bool(path.suffix))


def is_asset(path: PurePosixPath) -> bool:
    """Tell whether a path is inside an ``assets/`` folder at the top of a project.

    It looks at the path's shape only; callers that need a real project also ask :func:`project_of`.
    """
    return len(path.parts) >= 3 and path.parts[1] == ASSETS_DIR


def is_project_asset(path: PurePosixPath, project: str | None, suffixes: frozenset[str]) -> bool:
    """Tell whether a path is in ``project``'s ``assets/`` folder and has one of ``suffixes``."""
    return project_of(path) == project and is_asset(path) and path.suffix in suffixes


def is_note(path: PurePosixPath) -> bool:
    """Tell whether a path in the space is a note: a ``.md`` file in a project, outside ``assets/``."""
    return project_of(path) is not None and path.suffix == NOTE_SUFFIX and not is_asset(path)


URL_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
"""A URL's scheme at the start of a link target (``https:``, ``mailto:``); use with ``match``."""


def resolve_link(note: PurePosixPath, target: str) -> PurePosixPath | None:
    """Resolve a relative path written in a note.

    Args:
        note: The note's path in the space.
        target: The relative path as written, percent-encoding allowed.

    Returns:
        The path in the space, or None when it climbs to the top of the space or above.
    """
    joined = posixpath.normpath(posixpath.join(str(note.parent), unquote(target)))
    if joined in {".", ".."} or joined.startswith("../"):
        return None
    return PurePosixPath(joined)


def page_of(path: PurePosixPath) -> str:
    """A note's page: its path without ``.md``, e.g. ``orbit/fetching/rate-limits``.

    The page names the note in the page contract and the thread API; an ``index.md`` keeps its
    ``index``, though its URL is its folder's (:func:`url_of`).
    """
    return str(path.with_suffix(""))


def note_key(project: str, note_id: str) -> str:
    """A note's full key, ``<project>/<id>``: what threads attach to."""
    return f"{project}/{note_id}"


def key_project(key: str) -> str:
    """The project of a note's full key (:func:`note_key`)."""
    return key.partition("/")[0]


def url_of(path: PurePosixPath) -> str:
    """The URL of a note; an ``index.md`` takes its folder's URL (the top-level one, ``/``).

    Args:
        path: The note's path in the space.

    Returns:
        A site-absolute URL ending in ``/``, e.g. ``/orbit/fetching/rate-limits/``.
    """
    if path.name != INDEX_NAME:
        return f"/{page_of(path)}/"
    return "/" if path.parent == PurePosixPath() else f"/{path.parent}/"


# ── a project's own file ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class ProjectInfo:
    """What ``<project>/.lantern.json`` says about its project.

    Attributes:
        project_id: The id from the project's ``lantern.yaml``.
        title: The project's title.
        summary: One or two sentences about it.
    """

    project_id: str
    title: str
    summary: str


def read_project_file(text: str) -> ProjectInfo:
    """Parse a project's ``.lantern.json``, as ``publish`` writes it.

    Args:
        text: The file's contents.

    Returns:
        The project's id, title and summary, the last two stripped of surrounding space.

    Raises:
        ValueError: When it isn't JSON, or isn't an object with a valid ``project_id`` and non-empty
            ``title`` and ``summary``.
    """
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("must be a JSON object")
    project_id, title, summary = data.get("project_id"), data.get("title"), data.get("summary")
    if not is_id(project_id):
        raise ValueError(f"project_id {project_id!r} isn't an id")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("'title' must be non-empty text")
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("'summary' must be non-empty text")
    return ProjectInfo(str(project_id), title.strip(), summary.strip())


def write_project_file(info: ProjectInfo) -> str:
    """Write a project's ``.lantern.json``, as :func:`read_project_file` reads it.

    Args:
        info: The project's id, title and summary.

    Returns:
        The file's text: a JSON object, indented, ending in a newline.
    """
    fields = {"project_id": info.project_id, "title": info.title, "summary": info.summary}
    return json.dumps(fields, indent=2, ensure_ascii=False) + "\n"


# ── the space's meta.yaml ────────────────────────────────────────────────────


def read_space_format(text: str) -> int:
    """Read the format number from ``.lantern/meta.yaml``.

    Args:
        text: The file's contents.

    Returns:
        The format, a whole number of 1 or more.

    Raises:
        ValueError: When the file isn't YAML holding ``format: <number>``.
    """
    try:
        data = load_yaml(text)
    except yaml.YAMLError as error:
        raise ValueError(f"isn't valid YAML: {yaml_problem(error)}") from None
    number = data.get("format") if isinstance(data, Mapping) else None
    if type(number) is not int or number < 1:  # not True, which equals 1
        raise ValueError(f"must hold 'format: <number>', e.g. 'format: {SPACE_FORMAT}'")
    return number


def space_format_problem(top: Path) -> str | None:
    """Say why this Lantern can't use a copy of the notes repo, judged by its ``.lantern/meta.yaml``.

    Args:
        top: The copy's top folder: a clone, or an exported commit.

    Returns:
        What is wrong and how to fix it, or None when this Lantern knows the space's format.
    """
    meta = top / META_FILE
    try:
        found = read_space_format(meta.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"the notes repo has no {META_FILE}: create it holding 'format: {SPACE_FORMAT}' (DESIGN.md §15.3)"
    except UnicodeDecodeError:
        return f"the notes repo's {META_FILE} isn't UTF-8 text: save it as UTF-8, holding 'format: {SPACE_FORMAT}'"
    except OSError as problem:
        return f"the notes repo's {META_FILE} can't be read ({problem.strerror}): make it a readable file"
    except ValueError as problem:
        return f"the notes repo's {META_FILE} {problem}"
    if found > SPACE_FORMAT:
        return f"the notes repo is in format {found}; this lantern knows up to {SPACE_FORMAT}: upgrade lantern"
    return None


# ── commit messages ──────────────────────────────────────────────────────────

PROJECT_TRAILER = "Lantern-Project"
"""The commit trailer naming the project a publish changed."""
SOURCE_TRAILER = "Lantern-Source"
"""The commit trailer holding the project commit a publish came from."""
UNCOMMITTED_SOURCE = "uncommitted"
"""The ``Lantern-Source`` of a publish whose project files aren't all committed."""


def commit_message(subject: str, project: str, source: str) -> str:
    """Write a ``lantern-notes`` commit message: the subject, then the trailers (DESIGN.md §3.3).

    Args:
        subject: The first line, e.g. ``orbit: 2 changed, 1 added``.
        project: The project's name.
        source: The project's commit, or :data:`UNCOMMITTED_SOURCE`.

    Returns:
        The message, ending in a newline.
    """
    return f"{subject}\n\n{PROJECT_TRAILER}: {project}\n{SOURCE_TRAILER}: {source}\n"


# ── front matter ─────────────────────────────────────────────────────────────

FRONT_MATTER_FENCE = "---"
REQUIRED_FIELDS = ("id", "title", "summary")
OPTIONAL_FIELDS = ("tags", "order")


@dataclass(frozen=True)
class FrontMatterBlock:
    """The YAML between a note's ``---`` lines, as written.

    Attributes:
        text: The YAML text.
        first_line: The 1-based line number of the YAML's first line in the file.
        body: The text after the closing fence.
        body_line: The 1-based line number of the body's first line.
    """

    text: str
    first_line: int
    body: str
    body_line: int


def lines(text: str) -> list[str]:
    """Split text into lines where an editor and Markdown do: at LF, CRLF and CR only.

    ``str.splitlines`` also splits at form feeds and Unicode line separators, which would put line
    numbers out of step with what the author sees.

    Args:
        text: A file's text.

    Returns:
        Its lines, without line endings.
    """
    split = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return split[:-1] if split[-1] == "" else split


def opens_front_matter(text: str) -> bool:
    """Tell whether a note's first line opens a front matter block.

    Args:
        text: The whole note.

    Returns:
        True when the first line is ``---``, whether or not the block is closed.
    """
    rows = lines(text)
    return bool(rows) and rows[0].rstrip() == FRONT_MATTER_FENCE


def split_front_matter(text: str) -> FrontMatterBlock | None:
    """Separate a note's front matter from its body.

    Args:
        text: The whole note.

    Returns:
        The block, or None when the note doesn't start with a closed ``---`` block.
    """
    if not opens_front_matter(text):
        return None
    rows = lines(text)
    for index, row in enumerate(rows[1:], start=1):
        if row.rstrip() == FRONT_MATTER_FENCE:
            return FrontMatterBlock(
                text="".join(f"{row}\n" for row in rows[1:index]),
                first_line=2,
                body="".join(f"{row}\n" for row in rows[index + 1 :]),
                body_line=index + 2,
            )
    return None


@dataclass(frozen=True)
class NoteMeta:
    """A note's front matter, once it has been validated.

    Attributes:
        id: The note's id, unique within its project.
        title: The page title.
        summary: One or two sentences shown in lists and search.
        tags: Tags, each a lowercase hyphenated word.
        order: The note's position in its folder, if given.
    """

    id: str
    title: str
    summary: str
    tags: tuple[str, ...]
    order: int | None


@dataclass(frozen=True)
class FieldProblem:
    """One thing wrong with a front matter field.

    Attributes:
        field: The field's name, or None when the problem is with the block as a whole.
        message: What is wrong.
        fix: What to write instead.
    """

    field: str | None
    message: str
    fix: str


UNCLOSED_FRONT_MATTER = FieldProblem(
    None, "the front matter block is never closed", f"end it with a line holding only '{FRONT_MATTER_FENCE}'"
)


def load_yaml(text: str) -> object:
    """Parse YAML text with PyYAML's safe loader; every parse of Lantern's YAML goes through here.

    Args:
        text: The YAML.

    Returns:
        What it holds.

    Raises:
        yaml.YAMLError: When it isn't valid YAML, an impossible date (``2024-13-45``) included,
            which PyYAML reports as a ValueError, or when it is nested past Python's stack, which
            PyYAML reports as a RecursionError.
    """
    try:
        return yaml.safe_load(text)
    except ValueError as error:
        raise yaml.YAMLError(str(error)) from error
    except RecursionError as error:
        raise yaml.YAMLError("it is nested too deeply") from error


def yaml_problem(error: yaml.YAMLError) -> str:
    """Describe a YAML error in one line, e.g. "expected a ']' (line 3)".

    Args:
        error: What PyYAML raised.

    Returns:
        The problem and, when known, its line within the YAML text.
    """
    if isinstance(error, yaml.MarkedYAMLError) and error.problem:
        where = f" (line {error.problem_mark.line + 1})" if error.problem_mark is not None else ""
        return f"{error.problem}{where}"
    return " ".join(str(error).split())


def read_note_meta(text: str) -> tuple[NoteMeta | None, list[FieldProblem]]:
    """Parse and validate front matter YAML.

    Args:
        text: The YAML between the ``---`` lines.

    Returns:
        The meta (None if any problem was found) and every problem found.
    """
    try:
        data = load_yaml(text)
    except yaml.YAMLError as error:
        return None, [
            FieldProblem(None, f"front matter isn't valid YAML: {yaml_problem(error)}", "fix the YAML syntax")
        ]
    if not isinstance(data, Mapping):
        return None, [FieldProblem(None, "front matter must be a mapping of fields", "write 'field: value' lines")]
    problems: list[FieldProblem] = []
    known = (*REQUIRED_FIELDS, *OPTIONAL_FIELDS)
    for key in data:
        if key not in known:
            problems.append(
                FieldProblem(str(key), f"unknown field '{key}'", f"remove it; the fields are {', '.join(known)}")
            )
    for key in REQUIRED_FIELDS:
        value = data.get(key)
        if key == "id" and isinstance(value, int):
            continue  # a number (an all-digit id): reported with the other bad ids below
        if value is not None and not isinstance(value, str):
            problems.append(FieldProblem(key, f"'{key}' must be text", f"put it in quotes: {key}: '{value}'"))
        elif value is None or not value.strip():
            problems.append(FieldProblem(key, f"'{key}' is missing or empty", f"write a non-empty '{key}'"))
    note_id = data.get("id")
    if isinstance(note_id, int) or (isinstance(note_id, str) and note_id.strip() and not is_id(note_id)):
        problems.append(
            FieldProblem(
                "id",
                f"id '{note_id}' isn't 10 Crockford base32 characters with at least one letter",
                f"use a fresh id such as {new_id()} (made by `lantern new`)",
            )
        )
    tags = data.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) and SLUG_RE.fullmatch(tag) for tag in tags):
        problems.append(
            FieldProblem(
                "tags", "tags must be a list of lowercase hyphenated words", "write e.g. tags: [nse, fetching]"
            )
        )
    order = data.get("order")
    if order is not None and (not isinstance(order, int) or isinstance(order, bool)):
        problems.append(FieldProblem("order", "order must be a whole number", "write e.g. order: 3"))
    if problems:
        return None, problems
    meta = NoteMeta(
        id=str(data["id"]),
        title=str(data["title"]).strip(),
        summary=str(data["summary"]).strip(),
        tags=tuple(tags),
        order=order,
    )
    return meta, []


# ── heading anchors ──────────────────────────────────────────────────────────

_NOT_SLUG = re.compile(r"[^\w\s-]")
_SEPARATORS = re.compile(r"[-\s]+")
_NUMBERED = re.compile(r"^(.*)_([0-9]+)$")


def heading_slug(text: str) -> str:
    """Turn a heading's text into its anchor, the way Python-Markdown's ``toc`` does.

    Args:
        text: The heading's plain text, markup removed.

    Returns:
        ASCII, lowercase, hyphen-separated; possibly empty.
    """
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return _SEPARATORS.sub("-", _NOT_SLUG.sub("", ascii_text).strip().lower())


def heading_anchors(texts: Iterable[str]) -> list[str]:
    """Give each heading of a page its anchor, numbering repeats ``_1``, ``_2`` as the renderer does.

    Args:
        texts: The page's headings' plain texts, in order.

    Returns:
        One anchor per heading, all distinct.
    """
    seen: set[str] = set()
    anchors = []
    for text in texts:
        anchor = heading_slug(text)
        while anchor in seen or not anchor:
            numbered = _NUMBERED.match(anchor)
            anchor = f"{numbered.group(1)}_{int(numbered.group(2)) + 1}" if numbered else f"{anchor}_1"
        seen.add(anchor)
        anchors.append(anchor)
    return anchors
