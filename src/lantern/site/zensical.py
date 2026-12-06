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
- theme overrides (``theme/``): the page contract's wrapper, the last-update date, tag chips
  linking to the tags page, the header (logo, search and the light and dark toggle), the lantern
  logo and the tab's icon and title, and the kit: ``lantern.css``, ``site.css`` and ``lantern.js``
  on every page, and the vendored Mermaid, KaTeX, Chart.js and rough.js only on the pages that use
  them;
- the kit's files under ``/lantern/kit/``, but for its service worker, which goes at the top so it
  answers for every page;
- ``offline.json`` at the top, written after the build: the list of the site's files that the
  worker keeps a copy of for reading offline (DESIGN.md §3.4);
- each note's Markdown to share, ``note.md`` in its page's folder, behind the page's Share button;
- each ``lantern-chart`` block as the chart's element, its data (from the block or its data file)
  inlined as JSON for ``lantern.js`` to draw, with a table of it for readers without scripts.

Zensical puts titles into its HTML without escaping them (§14), so every title the renderer hands
it, in front matter or the menu, is HTML-escaped first, as is all text from notes in the pages
Lantern makes. The extension list is explicit and leaves out ``attr_list``, which would let a note
set attributes such as ``onclick`` without HTML.
"""

import hashlib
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
from urllib.parse import quote

import yaml

from lantern import chart, notes_md, space
from lantern.site import share
from lantern.site.model import Page, Project, Section, SiteModel, note_chart

SITE_NAME = "Lantern"
HOME_PAGE = PurePosixPath(space.INDEX_NAME)
HOME_TITLE = "Home"
TAGS_TITLE = "Tags"
TAGS_PAGE = PurePosixPath(space.TAGS_DIR, space.INDEX_NAME)
DOCS_DIR = "docs"
OVERRIDES_DIR = "overrides"
SITE_DIR = "site"
SEARCH_INDEX = "search.json"
PAGE_FILE = "index.html"
"""The file Zensical writes each page to, in the page's own folder."""
KIT_DIR = PurePosixPath(space.LANTERN_DIR, "kit")
"""Where the kit's files are served from, under the site's own folder."""
KIT_SOURCES = frozenset({"manifest.json"})
"""The kit's files that the site doesn't serve: the checker's contract. It serves the rest."""
SHARE_FILE = "note.md"
"""Each note page's Markdown to share (:mod:`lantern.site.share`), in the page's own folder."""
OFFLINE_WORKER = "offline.js"
"""The kit's service worker, served at the top of the site, where it answers for every page."""
OFFLINE_LIST = "offline.json"
"""The list of the site's files the worker saves, at the top of the site."""
UNLISTED = frozenset({OFFLINE_WORKER, OFFLINE_LIST})
"""The site's files the offline list leaves out: the browser keeps the worker; the list changes every version."""
_URL_PATH_SAFE = "/!$&'()*+,;=:@[]~"
"""What a browser leaves as written in a URL's path; the list encodes the rest, so its URLs are the browser's."""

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
pymdownx.superfences.custom_fences = [
  { name = "mermaid", class = "mermaid", format = "pymdownx.superfences.fence_code_format" },
]
pymdownx.quotes.callouts = true
pymdownx.tasklist.custom_checkbox = true
"""

# The theme: no web fonts from Google (the CSP blocks them; the kit serves its own), the light and
# dark toggle, and a sidebar pruned to the current section, which keeps pages small on a big site:
# the left rail lists the home page, the projects (the current one open on its pages) and the tags page.
_THEME = f"""\
[project.theme]
custom_dir = "{OVERRIDES_DIR}"
favicon = "{KIT_DIR}/favicon.svg"
font = false
features = ["navigation.indexes", "navigation.prune", "search.highlight"]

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
# Inline code in search text, left as written, and the maths around it: \(…\) inline, \[…\] display.
_INLINE_CODE = re.compile(r"(<code(?![\w-]).*?</code>)", re.IGNORECASE | re.DOTALL)
_MATHS = re.compile(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", re.DOTALL)
_TEX_COMMAND = re.compile(r"\\([A-Za-z]+)")  # \min reads min
_TEX_SPACE = re.compile(r"\\.")  # spacing like \, and an escaped character read as a space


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
        ValueError: When a chart block can't be read (``lantern check`` reports it first), naming
            the note and line.
    """
    docs = out / DOCS_DIR
    docs.mkdir(parents=True)
    _copy_tree(resources.files("lantern.site") / "theme", out / OVERRIDES_DIR)
    kit = resources.files("lantern") / "kit"
    for entry in kit.iterdir():
        if entry.name in KIT_SOURCES:
            continue
        if entry.name == OFFLINE_WORKER:
            _write_bytes(docs / OFFLINE_WORKER, entry.read_bytes())
        elif entry.is_dir():
            _copy_tree(entry, docs / KIT_DIR / entry.name)
        else:
            _write_bytes(docs / KIT_DIR / entry.name, entry.read_bytes())
    _write(docs / HOME_PAGE, _home_page(model))
    _write(docs / TAGS_PAGE, _tags_page(model))
    for project in model.projects:
        for path in project.files:
            target = docs / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(model.root / path, target)
        for page in project.pages:
            _write(docs / page.path, _note_page(page, island_class, model.root))
        if project.menu.index is None:
            _write(docs / project.index_path, _project_page(project))
    (out / "zensical.toml").write_text(_config(model, island_class), encoding="utf-8")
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
    _clean_search(site / SEARCH_INDEX)
    for project in model.projects:
        for page in project.pages:
            target = site / page.url.strip("/") / SHARE_FILE
            target.write_text(share.note_markdown(page, island_class, model.root), encoding="utf-8")
    _list_for_offline(site)
    return site


def _list_for_offline(site: Path) -> None:
    """Write ``offline.json``: each of the site's files by its URL, with a hash of it, and a version of the whole.

    A page (``index.html``) is listed by its folder's URL, the one it is read at; a URL is
    percent-encoded, as a name may hold ``#`` or ``?``. The files in :data:`UNLISTED` aren't listed.
    """
    files = {}
    for path in sorted(site.rglob("*")):
        relative = path.relative_to(site).as_posix()
        if not path.is_file() or relative in UNLISTED:
            continue
        url = quote(relative.removesuffix(PAGE_FILE) if path.name == PAGE_FILE else relative, safe=_URL_PATH_SAFE)
        files[url] = hashlib.sha256(path.read_bytes()).hexdigest()[:32]
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:32]
    (site / OFFLINE_LIST).write_text(json.dumps({"version": version, "files": files}), encoding="utf-8")


def _copy_tree(source: Traversable, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        if entry.is_dir():
            _copy_tree(entry, target / entry.name)
        else:
            (target / entry.name).write_bytes(entry.read_bytes())


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _front_matter(title: str, **fields: object) -> str:
    """A page's front matter. Zensical puts titles into its HTML as they are, so the title is escaped."""
    data = {"title": html.escape(title), **fields}
    return "---\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True) + "---\n"


# ── note pages ───────────────────────────────────────────────────────────────


def _note_page(page: Page, island_class: str, root: Path) -> str:
    front = _front_matter(
        page.meta.title,
        tags=list(page.tags),
        lantern_note=page.key,
        lantern_page=page.page,
        lantern_updated=page.updated.isoformat(),
        lantern_share=f"{PurePosixPath(page.url).name}.md",  # the name it downloads as
    )
    summary = f'<p class="lt-summary">{html.escape(page.meta.summary)}</p>\n\n'
    return front + summary + _prepare_body(page.body, island_class, page.path, root)


def _prepare_body(body: str, island_class: str, path: PurePosixPath, root: Path) -> str:
    """Mark a body's foldable sections for Markdown and its islands for leaving out of search; draw its charts.

    Args:
        body: The note's Markdown, front matter removed.
        island_class: The class marking an island.
        path: The note's file in the space, which a chart's data file is relative to.
        root: The space's folder, holding the data files.
    """
    lines = space.lines(body)
    document = notes_md.scan(body, 1, island_class=island_class)
    for line in {tag.line for tag in document.tags if tag.name == "details" and not tag.closing}:
        lines[line - 1] = _DETAILS.sub("<details markdown", lines[line - 1])
    for island in document.islands:
        lines[island.line - 1] = _DIV.sub("<div data-search-exclude", lines[island.line - 1], count=1)
    for fence in reversed(document.fences):  # from the end, so earlier line numbers stay right
        if fence.lang == chart.BLOCK and fence.closed:
            first = fence.line - 1
            indent = lines[first][: len(lines[first]) - len(lines[first].lstrip())]
            lines[first : first + len(fence.content) + 2] = [indent + _chart_html(fence, path, root)]
    return "".join(f"{line}\n" for line in lines)


def _chart_html(fence: notes_md.Fence, path: PurePosixPath, root: Path) -> str:
    """A chart block as one line of HTML: the figure ``lantern.js`` draws in, its data, and a table of it."""
    drawn = note_chart(fence, path, root)
    data = json.dumps(drawn.document(), ensure_ascii=False)
    for char, escape in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e")):
        data = data.replace(char, escape)  # nothing in it can end the script element
    title = f"<figcaption>{html.escape(drawn.title)}</figcaption>" if drawn.title else ""
    return (
        f'<figure class="lt-chart" data-search-exclude>{title}'
        f'<script type="application/json">{data}</script>'
        f"<noscript>{_chart_table(drawn)}</noscript></figure>"
    )


def _chart_table(drawn: chart.Chart) -> str:
    """The chart's data as a table, for readers without scripts."""
    head, rows = drawn.table()
    header = "".join(f"<th>{html.escape(name)}</th>" for name in head)
    body = "".join(
        f"<tr><th>{html.escape(x)}</th>{''.join(f'<td>{html.escape(cell)}</td>' for cell in cells)}</tr>"
        for x, *cells in rows
    )
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def _clean_search(index_file: Path) -> None:
    """Clean the search index's text: search covers prose, not code, and maths as plain text (§3.4)."""
    data = json.loads(index_file.read_text(encoding="utf-8"))
    for item in data["items"]:
        item["text"] = _plain_maths(_CODE.sub(" ", item["text"]))
    index_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _plain_maths(text: str) -> str:
    r"""Maths as a reader would type it in a search, ``\(\min(c, 2^n)\)`` as ``min(c, 2^n)``; code kept."""

    def plain(maths: re.Match[str]) -> str:
        tex = maths.group(1) if maths.group(1) is not None else maths.group(2)
        words = _TEX_SPACE.sub(" ", _TEX_COMMAND.sub(r"\1", tex)).replace("{", "").replace("}", "")
        return " ".join(words.split())

    parts = _INLINE_CODE.split(text)  # the odd ones are inline code
    return "".join(part if i % 2 else _MATHS.sub(plain, part) for i, part in enumerate(parts))


# ── pages Lantern makes ──────────────────────────────────────────────────────


def _link(page_url: str, target_url: str, text: str) -> str:
    """An HTML link from one page to another, relative, so the site works under any prefix."""
    href = posixpath.relpath(target_url, page_url) + "/"
    return f'<a href="{html.escape(href)}">{html.escape(text)}</a>'


def _date(when: datetime) -> str:
    """A date as the page first shows it, in UTC; ``lantern.js`` shows it in the reader's time zone."""
    return f'<time class="lt-date" datetime="{when.isoformat()}">{when.date().isoformat()}</time>'


def _home_page(model: SiteModel) -> str:
    here = space.url_of(HOME_PAGE)
    parts = [_front_matter(HOME_TITLE, search=_NOT_SEARCHED)]
    if not model.projects:
        parts.append("<p>Nothing is published yet. Publish a project with <code>lantern publish</code>.</p>\n")
        return "".join(parts)
    parts.append('<h2 id="projects" class="lt-label">Projects</h2>\n<ul class="lt-projects">\n')
    for project in model.projects:
        count = len(project.pages)
        pages = "1 page" if count == 1 else f"{count} pages"
        updated = "" if project.updated is None else f", last update {_date(project.updated)}"
        link = _link(here, project.url, project.title)
        when = "" if project.updated is None else f' data-updated="{project.updated.isoformat()}"'
        parts.append(
            f'<li data-pages="{count}"{when}>{link}<span class="lt-about">{html.escape(project.summary)}</span>'
            f'<span class="lt-meta">{pages}{updated}</span></li>\n'
        )
    parts.append("</ul>\n")
    if recent := model.recent():
        titles = {project.name: project.title for project in model.projects}
        parts.append('\n<h2 id="recently-updated" class="lt-label">Recently updated</h2>\n<ul class="lt-recent">\n')
        for page in recent:
            link = _link(here, page.url, page.meta.title)
            parts.append(
                f'<li>{_date(page.updated)}{link}<span class="lt-in">{html.escape(titles[page.project])}</span></li>\n'
            )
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


def _config(model: SiteModel, island_class: str) -> str:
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
        f'lantern_kit = "{KIT_DIR}/"\n'
        f"lantern_island = {_toml_string(island_class)}\n"
        f"lantern_home = {_toml_string(space.url_of(HOME_PAGE).lstrip('/'))}\n"
        f'lantern_share_file = "{SHARE_FILE}"\n'
    )
    return f"{project}\n{_THEME}\n{_EXTENSIONS}"
