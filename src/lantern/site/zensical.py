"""The renderer: turns the site model into HTML with Zensical (DESIGN.md §9, §14).

``render(model, out, island_class=...)`` writes a Zensical project into ``out`` (``zensical.toml``,
``docs/``, the theme overrides) and runs ``zensical build --strict``, which writes ``out/site``.

Zensical handles most of the neutral syntax itself: ``> [!note]`` callouts (``pymdownx.quotes``),
relative ``.md`` links and their anchors, and the heading anchors :func:`lantern.space.heading_anchors`
predicts. The renderer adds only what it can't:

- ``markdown`` on ``<details>``, so the Markdown inside a foldable section is rendered;
- ``data-search-exclude`` on islands, and code removed from the search index, so search covers
  the prose only;
- the pages Lantern makes: the home page and the tags page, both left out of search, and project
  pages for projects without an ``index.md``;
- theme overrides (``theme/``): the page contract's wrapper, the last-update date, and tag chips
  linking to the tags page.

Zensical puts titles into its HTML without escaping them (§14), so every title the renderer hands
it, in front matter or the menu, is HTML-escaped first, as is all text from notes in the pages
Lantern makes. The extension list is explicit and leaves out ``attr_list``, which would let a note
set attributes such as ``onclick`` without HTML.
"""

import html
import json
import posixpath
import re
import shutil
import subprocess
import sys
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path, PurePosixPath

import yaml

from lantern import notes_md, space
from lantern.site.model import Page, Project, Section, SiteModel

SITE_NAME = "Lantern"
HOME_PAGE = PurePosixPath(space.INDEX_NAME)
HOME_TITLE = "Home"
TAGS_TITLE = "Tags"
TAGS_PAGE = PurePosixPath(space.TAGS_DIR, space.INDEX_NAME)
DOCS_DIR = "docs"
OVERRIDES_DIR = "overrides"
SITE_DIR = "site"
SEARCH_INDEX = "search.json"

# Markdown extensions, in Zensical's TOML. The list replaces Zensical's defaults (§14); Zensical
# adds ``tables`` itself, and ``toc`` whether listed or not.
_EXTENSIONS = """\
[project.markdown_extensions]
admonition = {}
footnotes = {}
md_in_html = {}
toc.permalink = true
pymdownx.arithmatex.generic = true
pymdownx.highlight = {}
pymdownx.superfences = {}
pymdownx.quotes.callouts = true
"""

# The theme: no web fonts (they load from Google, which the CSP blocks), the light and dark toggle,
# and a sidebar pruned to the current section, which keeps pages small on a big site.
_THEME = f"""\
[project.theme]
custom_dir = "{OVERRIDES_DIR}"
font = false
features = ["navigation.sections", "navigation.indexes", "navigation.prune", "search.highlight"]

[[project.theme.palette]]
media = "(prefers-color-scheme)"
toggle.icon = "lucide/sun-moon"
toggle.name = "Switch to light mode"

[[project.theme.palette]]
media = "(prefers-color-scheme: light)"
scheme = "default"
toggle.icon = "lucide/sun"
toggle.name = "Switch to dark mode"

[[project.theme.palette]]
media = "(prefers-color-scheme: dark)"
scheme = "slate"
toggle.icon = "lucide/moon"
toggle.name = "Switch to system preference"
"""

# Front matter keeping a page out of search: the home and tags pages only repeat note titles. The
# project pages Lantern makes stay searchable, so a search for a project finds it.
_NOT_SEARCHED = {"exclude": True}

_DETAILS = re.compile(r"<details(?![\w-])", re.IGNORECASE)
_DIV = re.compile(r"^<div(?![\w-])", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")  # Zensical colours its output even when it isn't a terminal
_CODE = re.compile(r"<pre(?![\w-]).*?</pre>", re.IGNORECASE | re.DOTALL)


class RenderError(Exception):
    """Zensical failed.

    The message holds its report and its last error line. Line numbers count in the page the
    renderer wrote (front matter and summary added), not in the note.
    """


def render(model: SiteModel, out: Path, *, island_class: str, timeout: float | None = None) -> Path:
    """Render the site.

    Args:
        model: What the site shows.
        out: An empty or missing folder to build in.
        island_class: The class marking an island, from the kit manifest.
        timeout: Seconds ``zensical build`` may take; no limit when None.

    Returns:
        The folder holding the built site, ``out/site``.

    Raises:
        RenderError: When ``zensical build`` fails, warns or runs out of time.
    """
    docs = out / DOCS_DIR
    docs.mkdir(parents=True)
    _copy_theme(resources.files("lantern.site") / "theme", out / OVERRIDES_DIR)
    _write(docs / HOME_PAGE, _home_page(model))
    _write(docs / TAGS_PAGE, _tags_page(model))
    for project in model.projects:
        for path in project.files:
            target = docs / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(model.root / path, target)
        for page in project.pages:
            _write(docs / page.path, _note_page(page, island_class))
        if project.menu.index is None:
            _write(docs / project.index_path, _project_page(project))
    (out / "zensical.toml").write_text(_config(model), encoding="utf-8")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "zensical", "build", "--strict"],
            cwd=out,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RenderError(f"zensical build took over {timeout:.0f} s and was stopped") from None
    if result.returncode != 0:
        report, _, traceback = result.stderr.partition("Traceback (most recent call last):")
        last_error = traceback.strip().splitlines()[-1:]  # the rest of the traceback is Zensical's own
        output = _ANSI.sub("", result.stdout + report + "".join(f"{line}\n" for line in last_error))
        raise RenderError(f"zensical build failed:\n{output}")
    site = out / SITE_DIR
    _drop_code_from_search(site / SEARCH_INDEX)
    return site


def _copy_theme(source: Traversable, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        if entry.is_dir():
            _copy_theme(entry, target / entry.name)
        else:
            (target / entry.name).write_bytes(entry.read_bytes())


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _front_matter(title: str, **fields: object) -> str:
    """A page's front matter. Zensical puts titles into its HTML as they are, so the title is escaped."""
    data = {"title": html.escape(title), **fields}
    return "---\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True) + "---\n"


# ── note pages ───────────────────────────────────────────────────────────────


def _note_page(page: Page, island_class: str) -> str:
    front = _front_matter(
        page.meta.title,
        tags=list(page.tags),
        lantern_note=page.key,
        lantern_page=page.page,
        lantern_updated=page.updated.isoformat(),
    )
    summary = f'<p class="lt-summary">{html.escape(page.meta.summary)}</p>\n\n'
    return front + summary + _prepare_body(page.body, island_class)


def _prepare_body(body: str, island_class: str) -> str:
    """Mark a body's foldable sections for Markdown and its islands for leaving out of search."""
    lines = space.lines(body)
    document = notes_md.scan(body, 1, island_class=island_class)
    for line in {tag.line for tag in document.tags if tag.name == "details" and not tag.closing}:
        lines[line - 1] = _DETAILS.sub("<details markdown", lines[line - 1])
    for island in document.islands:
        lines[island.line - 1] = _DIV.sub("<div data-search-exclude", lines[island.line - 1], count=1)
    return "".join(f"{line}\n" for line in lines)


def _drop_code_from_search(index_file: Path) -> None:
    """Remove code blocks from the search index's text: search covers prose, not code (§3.4)."""
    data = json.loads(index_file.read_text(encoding="utf-8"))
    for item in data["items"]:
        item["text"] = _CODE.sub(" ", item["text"])
    index_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ── pages Lantern makes ──────────────────────────────────────────────────────


def _link(page_url: str, target_url: str, text: str) -> str:
    """An HTML link from one page to another, relative, so the site works under any prefix."""
    href = posixpath.relpath(target_url, page_url) + "/"
    return f'<a href="{html.escape(href)}">{html.escape(text)}</a>'


def _date(when: datetime) -> str:
    return f'<time datetime="{when.isoformat()}">{when.date().isoformat()}</time>'


def _home_page(model: SiteModel) -> str:
    here = space.url_of(HOME_PAGE)
    parts = [_front_matter(HOME_TITLE, search=_NOT_SEARCHED)]
    if not model.projects:
        parts.append("<p>Nothing is published yet. Publish a project with <code>lantern publish</code>.</p>\n")
        return "".join(parts)
    parts.append('<h2 id="projects">Projects</h2>\n<ul class="lt-projects">\n')
    for project in model.projects:
        count = len(project.pages)
        pages = "1 page" if count == 1 else f"{count} pages"
        updated = "" if project.updated is None else f", last update {_date(project.updated)}"
        link = _link(here, project.url, project.title)
        parts.append(f"<li>{link}: {html.escape(project.summary)} ({pages}{updated})</li>\n")
    parts.append("</ul>\n")
    if recent := model.recent():
        titles = {project.name: project.title for project in model.projects}
        parts.append('\n<h2 id="recently-updated">Recently updated</h2>\n<ul class="lt-recent">\n')
        for page in recent:
            link = _link(here, page.url, page.meta.title)
            parts.append(f"<li>{link} in {html.escape(titles[page.project])}, {_date(page.updated)}</li>\n")
        parts.append("</ul>\n")
    return "".join(parts)


def _project_page(project: Project) -> str:
    here = project.url
    return (
        _front_matter(project.title)
        + f'<p class="lt-summary">{html.escape(project.summary)}</p>\n\n'
        + _menu_list(project.menu, here)
    )


def _menu_list(section: Section, here: str) -> str:
    items = []
    for entry in section.entries:
        if isinstance(entry, Page):
            items.append(f"<li>{_link(here, entry.url, entry.meta.title)}</li>\n")
            continue
        title = html.escape(entry.title) if entry.index is None else _link(here, entry.index.url, entry.title)
        items.append(f"<li>{title}\n{_menu_list(entry, here)}</li>\n")
    return "<ul>\n" + "".join(items) + "</ul>\n" if items else ""


def _tags_page(model: SiteModel) -> str:
    here = space.url_of(TAGS_PAGE)
    parts = [_front_matter(TAGS_TITLE, search=_NOT_SEARCHED)]
    tags = model.tags()
    if not tags:
        parts.append("<p>No page has tags yet.</p>\n")
    for tag, pages in tags.items():
        parts.append(f'<h2 id="{html.escape(tag)}">{html.escape(tag)}</h2>\n<ul>\n')
        parts += [f"<li>{_link(here, page.url, page.meta.title)}</li>\n" for page in pages]
        parts.append("</ul>\n\n")
    return "".join(parts)


# ── zensical.toml ────────────────────────────────────────────────────────────


def _toml_string(text: str) -> str:
    """A TOML basic string: quotes, backslashes and control characters escaped."""
    escaped = "".join(f"\\u{ord(char):04x}" if ord(char) < 0x20 or char in '"\\\x7f' else char for char in text)
    return f'"{escaped}"'


def _nav_entry(title: str, value: str) -> str:
    """One menu entry; Zensical puts menu titles into its HTML as they are, so the title is escaped."""
    return f"{{ {_toml_string(html.escape(title))} = {value} }}"


def _nav_section(section: Section, index: PurePosixPath | None) -> str:
    entries = [] if index is None else [_toml_string(str(index))]
    for entry in section.entries:
        if isinstance(entry, Page):
            entries.append(_nav_entry(entry.meta.title, _toml_string(str(entry.path))))
        else:
            entries.append(_nav_section(entry, None if entry.index is None else entry.index.path))
    return _nav_entry(section.title, "[" + ", ".join(entries) + "]")


def _config(model: SiteModel) -> str:
    nav = [_nav_entry(HOME_TITLE, _toml_string(str(HOME_PAGE)))]
    nav += [_nav_section(project.menu, project.index_path) for project in model.projects]
    nav.append(_nav_entry(TAGS_TITLE, _toml_string(str(TAGS_PAGE))))
    project = (
        "[project]\n"
        f"site_name = {_toml_string(SITE_NAME)}\n"
        f'docs_dir = "{DOCS_DIR}"\n'
        f'site_dir = "{SITE_DIR}"\n'
        "nav = [\n" + "".join(f"  {entry},\n" for entry in nav) + "]\n"
        "\n[project.extra]\n"
        f"lantern_tags = {_toml_string(space.url_of(TAGS_PAGE).lstrip('/'))}\n"
    )
    return f"{project}\n{_THEME}\n{_EXTENSIONS}"
