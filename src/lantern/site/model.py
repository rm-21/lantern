"""The site model: what the site shows, read from a checked tree of the notes repo (DESIGN.md §3.4, §6, §9).

It knows nothing about the renderer. ``build_model`` reads the tree once; the renderer turns the
model into pages. The model also writes and loads the note index, ``ids.json``, which the service
uses to check that a thread names a real note and its page.
:func:`note_chart` reads a note's chart block and its data file, for the page and the file to share alike.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from lantern import chart, notes_md, space

RECENT_PAGES = 10
"""How many recently updated pages the home page lists."""


@dataclass(frozen=True)
class Page:
    """A note, as the site shows it.

    Attributes:
        path: Its file in the space, e.g. ``orbit/fetching/rate-limits.md``.
        meta: Its front matter.
        body: Its Markdown after the front matter.
        updated: The newest commit that touched its file, in UTC.
    """

    path: PurePosixPath
    meta: space.NoteMeta
    body: str
    updated: datetime

    @property
    def project(self) -> str:
        """The project's name: the first folder of the path."""
        return self.path.parts[0]

    @property
    def page(self) -> str:
        """The page, ``orbit/fetching/rate-limits``, as the page contract and the API name it."""
        return space.page_of(self.path)

    @property
    def url(self) -> str:
        """The site-absolute URL, ``/orbit/fetching/rate-limits/``."""
        return space.url_of(self.path)

    @property
    def tags(self) -> tuple[str, ...]:
        """Its tags, each once, in the order the front matter gives them."""
        return tuple(dict.fromkeys(self.meta.tags))

    @property
    def key(self) -> str:
        """The note's key, ``orbit/<id>``, which threads attach to."""
        return space.note_key(self.project, self.meta.id)


@dataclass(frozen=True)
class Section:
    """A folder in the menu.

    Attributes:
        path: The folder in the space, e.g. ``orbit/fetching``.
        title: Its ``index.md``'s title; without one, its name. A project's root takes the
            project's title.
        index: Its ``index.md``, if it has one.
        entries: Its pages (other than the index) and subfolders, in menu order.
    """

    path: PurePosixPath
    title: str
    index: Page | None
    entries: tuple[Page | Section, ...]

    @property
    def order(self) -> int | None:
        """Where the folder goes among its siblings: its ``index.md``'s ``order``."""
        return None if self.index is None else self.index.meta.order


@dataclass(frozen=True)
class Project:
    """A project on the site.

    Attributes:
        name: Its folder in the space.
        title: Its title, from its ``.lantern.json``.
        summary: Its summary, from the same file.
        menu: Its folder as a menu section; ``menu.index`` is None when the site must make the
            project's index page.
        pages: Every page, in menu order.
        files: Every other file of the project (assets, which the checker keeps under ``assets/``),
            its ``.lantern.json`` left out.
    """

    name: str
    title: str
    summary: str
    menu: Section
    pages: tuple[Page, ...]
    files: tuple[PurePosixPath, ...]

    @property
    def index_path(self) -> PurePosixPath:
        """Its index page's file in the space, ``orbit/index.md``: its own, or the one the site makes."""
        return PurePosixPath(self.name, space.INDEX_NAME)

    @property
    def url(self) -> str:
        """The site-absolute URL of its index page, ``/orbit/``."""
        return space.url_of(self.index_path)

    @property
    def updated(self) -> datetime | None:
        """When its newest page last changed; None when it has no pages."""
        return max((page.updated for page in self.pages), default=None)


@dataclass(frozen=True)
class NoteEntry:
    """What the note index holds for one note.

    Attributes:
        page: The note's page (:attr:`Page.page`).
        path: Its file in the space.
    """

    page: str
    path: str


@dataclass(frozen=True)
class SiteModel:
    """Everything on the site, read from one tree.

    Attributes:
        root: The tree's folder, which the renderer copies assets from.
        projects: The projects, by title.
    """

    root: Path
    projects: tuple[Project, ...]

    @property
    def pages(self) -> tuple[Page, ...]:
        """Every page of every project."""
        return tuple(page for project in self.projects for page in project.pages)

    def tags(self) -> dict[str, tuple[Page, ...]]:
        """Each tag, in order, with its pages by title."""
        by_tag: dict[str, list[Page]] = {}
        for page in self.pages:
            for tag in page.tags:
                by_tag.setdefault(tag, []).append(page)
        return {tag: tuple(sorted(by_tag[tag], key=_title_key)) for tag in sorted(by_tag)}

    def recent(self) -> tuple[Page, ...]:
        """The most recently updated pages, newest first."""
        return tuple(sorted(self.pages, key=lambda page: (-page.updated.timestamp(), _title_key(page)))[:RECENT_PAGES])

    def note_index(self) -> dict[str, NoteEntry]:
        """Each note's key, with its page and path."""
        return {page.key: NoteEntry(page.page, str(page.path)) for page in self.pages}


def build_model(root: Path, updated: Mapping[PurePosixPath, datetime]) -> SiteModel:
    """Read a tree that has passed the checker into a site model.

    Args:
        root: A folder laid out like the notes repo, e.g. an exported commit.
        updated: When each note's file last changed (its newest commit), time-zone aware.

    Returns:
        The model.

    Raises:
        ValueError: When a project folder's name isn't a usable project name, a project has no
            valid ``.lantern.json``, a note's front matter isn't valid (the tree wasn't checked), or
            a note has no date or a naive one.
    """
    files = space.list_files(root)
    names = sorted({name for path in files if (name := space.project_of(path)) is not None})
    projects = [_project(name, root, files, updated) for name in names]
    return SiteModel(root, tuple(sorted(projects, key=lambda project: (project.title.casefold(), project.name))))


def _project(
    name: str, root: Path, files: Mapping[PurePosixPath, Path], updated: Mapping[PurePosixPath, datetime]
) -> Project:
    if problem := space.name_problem(name):
        raise ValueError(f"project folder {name!r}: {problem}; rename the project in its lantern.yaml")
    project_file = PurePosixPath(name, space.PROJECT_FILE)
    if project_file not in files:
        raise ValueError(f"{project_file} is missing: publish the project with `lantern publish`")
    try:
        info = space.read_project_file(files[project_file].read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"{project_file}: {error}; publish the project again with `lantern publish`") from error
    mine = sorted(path for path in files if space.project_of(path) == name and path != project_file)
    pages = [_page(path, files[path], updated) for path in mine if space.is_note(path)]
    menu = _section(PurePosixPath(name), pages, info.title)
    return Project(
        name=name,
        title=info.title,
        summary=info.summary,
        menu=menu,
        pages=tuple(_flatten(menu)),
        files=tuple(path for path in mine if not space.is_note(path)),
    )


def _page(path: PurePosixPath, file: Path, updated: Mapping[PurePosixPath, datetime]) -> Page:
    front = space.split_front_matter(file.read_text(encoding="utf-8"))
    meta = None if front is None else space.read_note_meta(front.text)[0]
    if front is None or meta is None:
        raise ValueError(f"{path}: its front matter has problems; run `lantern check` on it")
    when = updated.get(path)
    if when is None or when.tzinfo is None:
        raise ValueError(f"{path}: no time-zone aware date for its last update; pass one in `updated`")
    return Page(path, meta, front.body, when.astimezone(UTC))


def _section(folder: PurePosixPath, pages: list[Page], title: str | None = None) -> Section:
    """The menu for one folder; ``title`` overrides the folder's own (a project's root)."""
    index = next((page for page in pages if page.path == folder / space.INDEX_NAME), None)
    direct = [page for page in pages if page.path.parent == folder and page is not index]
    subfolders = sorted(
        {page.path.parts[len(folder.parts)] for page in pages if len(page.path.parts) > len(folder.parts) + 1}
    )
    sections = [
        _section(folder / sub, [page for page in pages if page.path.parts[len(folder.parts)] == sub])
        for sub in subfolders
    ]
    own_title = title or (index.meta.title if index is not None else folder.name)
    entries: list[Page | Section] = [*direct, *sections]
    return Section(folder, own_title, index, tuple(sorted(entries, key=_menu_key)))


def _menu_key(entry: Page | Section) -> tuple[bool, int, str, str]:
    order = entry.meta.order if isinstance(entry, Page) else entry.order
    title = entry.meta.title if isinstance(entry, Page) else entry.title
    return (order is None, order or 0, title.casefold(), str(entry.path))


def _title_key(page: Page) -> tuple[str, str]:
    return (page.meta.title.casefold(), str(page.path))


def _flatten(section: Section) -> list[Page]:
    pages = [] if section.index is None else [section.index]
    for entry in section.entries:
        pages += _flatten(entry) if isinstance(entry, Section) else [entry]
    return pages


# ── the note index ───────────────────────────────────────────────────────────


def write_note_index(model: SiteModel, file: Path) -> None:
    """Write the note index, ``ids.json``: each note's key with its page and path.

    Args:
        model: The site the index describes.
        file: Where to write it.
    """
    index = {key: {"page": entry.page, "path": entry.path} for key, entry in sorted(model.note_index().items())}
    file.write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")


def load_note_index(file: Path) -> dict[str, NoteEntry]:
    """Load a note index written by :func:`write_note_index`.

    Args:
        file: The ``ids.json`` file.

    Returns:
        Each note's key, with its page and path.
    """
    data = json.loads(file.read_text(encoding="utf-8"))
    return {key: NoteEntry(entry["page"], entry["path"]) for key, entry in data.items()}


def _data_files(root: Path) -> Callable[[PurePosixPath], str | None]:
    """A reader of data files, for :func:`lantern.chart.read_block`, from a folder laid out like the space.

    Args:
        root: The folder.

    Returns:
        A function giving a file's text by its path in the space; None when it is missing or isn't UTF-8.
    """

    def read(path: PurePosixPath) -> str | None:
        try:
            return (root / path).read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            return None

    return read


def note_chart(fence: notes_md.Fence, path: PurePosixPath, root: Path) -> chart.Chart:
    """A note's chart block, read as the page and the file to share both show it.

    Args:
        fence: The block.
        path: The note's file in the space, which the chart's data file is relative to.
        root: The space's folder, holding the data files.

    Returns:
        The chart.

    Raises:
        ValueError: When the block can't be read (``lantern check`` reports it first), naming the note and line.
    """
    try:
        return chart.read_block("\n".join(fence.content), path, _data_files(root))
    except chart.ChartError as problem:
        raise ValueError(f"{path}, line {fence.line}: {problem}") from None
