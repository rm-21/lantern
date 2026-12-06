"""A note as one Markdown file to share: what the Share button on its page gives (DESIGN.md §3.4).

The file stands alone, for a reader without Lantern or the site: the title and summary on top, then
the note as written, but for what only the site can show. A chart becomes a table of its data, under
its title; an island, which needs the kit, becomes a line naming it; an image in the space is
embedded as a ``data:`` URL. Diagrams and maths stay as written, as other Markdown readers draw them.
Links stay as written.
"""

import base64
import html
import mimetypes
import re
from pathlib import Path, PurePosixPath

from lantern import chart, notes_md, space
from lantern.site.model import Page, note_chart

_TITLE = re.compile(r"""data-title\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


def note_markdown(page: Page, island_class: str, root: Path) -> str:
    """The note as one Markdown file that stands alone.

    Args:
        page: The note.
        island_class: The class marking an island.
        root: The space's folder, holding the note's data files and images.

    Returns:
        The file's text.

    Raises:
        ValueError: When a chart block can't be read (``lantern check`` reports it first), naming the
            note and line.
    """
    lines = space.lines(page.body)
    document = notes_md.scan(page.body, 1, island_class=island_class)
    for link in document.links:
        if link.image and (data := _data_url(page.path, link.target, root)) is not None:
            lines[link.line - 1] = lines[link.line - 1].replace(f"({link.target}", f"({data}")
    blocks: list[tuple[int, int, list[str]]] = []  # first line, line count and what replaces them
    for fence in document.fences:
        if fence.lang == chart.BLOCK and fence.closed:
            blocks.append((fence.line, len(fence.content) + 2, _chart_markdown(fence, page.path, root)))
    for island in document.islands:
        if island.closed:
            blocks.append((island.line, island.html.count("\n") + 1, [_island_line(island.html)]))
    for first, count, replacement in sorted(blocks, reverse=True):  # from the end, so earlier lines stay put
        indent = lines[first - 1][: len(lines[first - 1]) - len(lines[first - 1].lstrip())]
        lines[first - 1 : first - 1 + count] = [indent + line if line else line for line in replacement]
    body = "\n".join(lines).strip("\n")
    return f"# {page.meta.title}\n\n{page.meta.summary}\n\n{body}\n"


def _chart_markdown(fence: notes_md.Fence, path: PurePosixPath, root: Path) -> list[str]:
    """A chart block as its title, in bold, over a Markdown table of its data."""
    drawn = note_chart(fence, path, root)
    head, rows = drawn.table()

    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    table = [
        "| " + " | ".join(cell(name) for name in head) + " |",
        "|" + "---|" * len(head),
        *("| " + " | ".join(cell(value) for value in row) + " |" for row in rows),
    ]
    return ["", f"**{drawn.name}**", "", *table]  # the blank line first ends a paragraph above it


def _island_line(island_html: str) -> str:
    """The line an island becomes: it needs the site's kit, so it is named, not carried."""
    found = _TITLE.search(island_html)
    title = "" if found is None else html.unescape(found.group(1) or found.group(2) or "")
    named = f": {title}" if title else ""
    return f"*Interactive{named} (open the note on its site to use it).*"


def _data_url(note: PurePosixPath, target: str, root: Path) -> str | None:
    """An image in the space as a ``data:`` URL; None for one elsewhere, or one that can't be read."""
    if space.URL_SCHEME.match(target) or target.startswith(("/", "#")):
        return None
    path = space.resolve_link(note, target)
    kind = None if path is None else mimetypes.guess_type(path.name)[0]
    if path is None or kind is None or not kind.startswith("image/"):
        return None
    try:
        data = (root / path).read_bytes()
    except OSError:
        return None
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
