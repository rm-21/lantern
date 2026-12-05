"""A small Markdown scanner for notes, with line numbers: used by the checker and by the site's renderer.

It finds code fences, islands, headings, callouts, links and images, wiki links and
inline HTML. Code (fences, code spans), maths and HTML comments are skipped when looking for links
and HTML. It is not a renderer: it errs towards reporting, and the guide asks for the plain
Markdown it handles.
"""

import re
from dataclasses import dataclass, field

from lantern import space


@dataclass(frozen=True)
class Fence:
    """A fenced code block.

    Attributes:
        lang: The first word of the info string, lowercase; empty when there is none.
        line: The line of the opening fence.
        content: The lines between the fences.
        closed: False when the file ended before a closing fence.
    """

    lang: str
    line: int
    content: tuple[str, ...]
    closed: bool


@dataclass(frozen=True)
class Heading:
    """A heading.

    Attributes:
        level: 1 to 6.
        text: Its plain text, as the renderer turns it into an anchor.
        line: Its line.
    """

    level: int
    text: str
    line: int


@dataclass(frozen=True)
class Link:
    """A link or image.

    Attributes:
        target: The URL as written, without its title.
        text: The link text, or the image's alt text.
        line: The line it starts on.
        image: True for an image.
    """

    target: str
    text: str
    line: int
    image: bool


@dataclass(frozen=True)
class Tag:
    """An HTML tag written in the prose.

    Attributes:
        name: The tag name, lowercase.
        closing: True for ``</name>``.
        attributes: The attributes as written, names lowercase.
        line: Its line.
    """

    name: str
    closing: bool
    attributes: tuple[tuple[str, str | None], ...]
    line: int


@dataclass(frozen=True)
class Island:
    """A ``<div>`` block marked as an island, kept as raw HTML.

    Attributes:
        html: The block's text, from the opening ``<div`` to its matching ``</div>``.
        line: The line it starts on.
        closed: False when the file ended before the matching ``</div>``.
    """

    html: str
    line: int
    closed: bool


@dataclass(frozen=True)
class Callout:
    """A GitHub-style callout, ``> [!kind]``.

    Attributes:
        kind: The word in the brackets, as written.
        line: Its line.
    """

    kind: str
    line: int


@dataclass
class Document:
    """What the scanner found in a note's body. Every line number counts from the top of the file."""

    fences: list[Fence] = field(default_factory=list)
    headings: list[Heading] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    tags: list[Tag] = field(default_factory=list)
    islands: list[Island] = field(default_factory=list)
    callouts: list[Callout] = field(default_factory=list)
    wiki_links: list[Link] = field(default_factory=list)


# ── block level ──────────────────────────────────────────────────────────────

_QUOTE = re.compile(r"^\s*(?:>\s?)+")
_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
_CALLOUT = re.compile(r"^\s*\[!(\w+)\]")
_COMMENT_START = re.compile(r"^ {0,3}<!--")
# A label starting with ^ is a footnote definition, not a link definition.
_REFERENCE = re.compile(r"^ {0,3}\[(?!\^)([^\]]+)\]:\s*(<[^>]*>|\S+)")


_DIV_TOKENS = re.compile(r"<script(?![\w-])[^>]*>|</script\s*>|<div(?![\w-])|</div\s*>", re.IGNORECASE)


def _island_end(lines: list[str], start: int) -> int | None:
    """The index of the line holding the island's closing ``</div>``, or None if it never closes.

    ``div`` tags are counted outside scripts only, as a browser does.
    """
    depth = 0
    in_script = False
    for index in range(start, len(lines)):
        for token in _DIV_TOKENS.finditer(lines[index]):
            text = token.group(0).lower()
            if in_script:
                in_script = not text.startswith("</script")
            elif text.startswith("<script"):
                in_script = True
            elif text.startswith("<div"):
                depth += 1
            else:
                depth -= 1
                if depth == 0:
                    return index
    return None


def scan(body: str, first_line: int, *, island_class: str) -> Document:
    """Scan a note's body.

    Args:
        body: The text after the front matter.
        first_line: The file's line number of the body's first line.
        island_class: The class marking an island's outer ``div``, from the kit manifest.

    Returns:
        What was found.
    """
    island_start = re.compile(
        rf"^<div(?![\w-])(?:\s+[^\s=>]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>\"']+))?)*?\s+class\s*=\s*([\"'])[^\"']*(?<![\w-]){re.escape(island_class)}(?![\w-])",
        re.IGNORECASE,
    )
    document = Document()
    lines = space.lines(body)
    paragraph: list[tuple[int, str]] = []

    def flush() -> None:
        if paragraph:
            _scan_inline(paragraph, document)
            paragraph.clear()

    index = 0
    while index < len(lines):
        number = first_line + index
        raw = lines[index]
        quote = _QUOTE.match(raw)
        content = raw[quote.end() :] if quote else raw

        if fence := _FENCE_OPEN.match(content):
            marker, info = fence.group(1), fence.group(2).strip()
            if not (marker[0] == "`" and "`" in info):
                flush()
                closing = re.compile(rf"^\s*{re.escape(marker[0])}{{{len(marker)},}}\s*$")
                unquote = _strip_quote if quote else str
                end = index + 1
                while end < len(lines) and not closing.match(unquote(lines[end])):
                    end += 1
                body_lines = tuple(unquote(line) for line in lines[index + 1 : end])
                lang = info.split()[0].lower() if info else ""
                document.fences.append(Fence(lang, number, body_lines, closed=end < len(lines)))
                index = end + 1
                continue

        if content.strip() == "$$" and sum(line.count("$$") for _, line in paragraph) % 2 == 0:
            end = index + 1
            while end < len(lines) and _strip_quote(lines[end]).strip() != "$$":
                end += 1
            if end < len(lines):  # an unclosed $$ renders as text, so the rest is scanned as usual
                flush()
                index = end + 1
                continue

        if not quote and (comment := _COMMENT_START.match(raw)) and "-->" not in raw[comment.end() :]:
            # A comment over several lines hides everything in it, blocks included.
            flush()
            end = index + 1
            while end < len(lines) and "-->" not in lines[end]:
                end += 1
            index = end + 1
            continue

        if not quote and island_start.match(raw):
            flush()
            end = _island_end(lines, index)
            stop = len(lines) - 1 if end is None else end
            document.islands.append(Island("\n".join(lines[index : stop + 1]), number, closed=end is not None))
            index = stop + 1
            continue

        if not content.strip():
            flush()
        elif atx := _ATX.match(content):
            flush()
            text = atx.group(2) or ""
            document.headings.append(Heading(len(atx.group(1)), plain_text(text), number))
            _scan_inline([(number, text)], document)
        elif paragraph and (setext := _SETEXT.match(content)) and not _LIST_ITEM.match(paragraph[0][1]):
            text = "\n".join(line for _, line in paragraph)
            level = 1 if setext.group(1).startswith("=") else 2
            document.headings.append(Heading(level, plain_text(text), paragraph[0][0]))
            flush()
        elif quote and (callout := _CALLOUT.match(content)) and not paragraph:
            document.callouts.append(Callout(callout.group(1), number))
            paragraph.append((number, content[callout.end() :]))
        elif reference := _REFERENCE.match(content):
            flush()
            document.links.append(Link(_unbracket(reference.group(2)), reference.group(1), number, image=False))
        else:
            paragraph.append((number, content))
        index += 1
    flush()
    return document


def _strip_quote(line: str) -> str:
    quote = _QUOTE.match(line)
    return line[quote.end() :] if quote else line


def _unbracket(target: str) -> str:
    return target[1:-1] if target.startswith("<") and target.endswith(">") else target


# ── inline ───────────────────────────────────────────────────────────────────

_ESCAPE = re.compile(r"\\[!-/:-@\[-`{-~]")
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
# One left-to-right pass: a backslash escapes a backtick outside a code span, but not inside one.
_ESCAPE_OR_CODE_SPAN = re.compile(f"{_ESCAPE.pattern}|{_CODE_SPAN.pattern}", re.DOTALL)
_DISPLAY_MATHS = re.compile(r"\$\$.+?\$\$", re.DOTALL)
_INLINE_MATHS = re.compile(r"(?<![\\$\w])\$(?![\s$])[^$\n]+?(?<!\s)\$(?![\w$])")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_AUTOLINK = re.compile(r"<(?:[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*|[^\s<>@]+@[^\s<>]+)>")
# No character class here can run past a bracket or parenthesis, so a line full of unmatched ones
# scans in linear time. A target may hold one level of balanced parentheses, as CommonMark allows.
_TARGET = r"\(\s*(<[^<>\n]*>|(?:[^\s()\[\]<]|\([^\s()]*\))*)(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
_IMAGE = re.compile(r"!\[([^\[\]]*)\]" + _TARGET)
_LINK = re.compile(r"\[([^\[\]]*)\]" + _TARGET)
_WIKI = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)((?:\s[^<>]*?)?)/?>")
_ATTRIBUTE = re.compile(r"([^\s=/>\"']+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+)))?")


def _blank(match: re.Match[str]) -> str:
    """Replace a match with spaces, keeping its newlines, so offsets and line numbers stay put."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _blank_target(match: re.Match[str]) -> str:
    """Blank a link but its text, which may still hold tags."""
    text_end = match.end(1) - match.start()
    return match.group(0)[:text_end] + _blank(match)[text_end:]


def _scan_inline(paragraph: list[tuple[int, str]], document: Document) -> None:
    """Find links, images, wiki links and tags in a paragraph's lines."""
    first = paragraph[0][0]
    text = "\n".join(line for _, line in paragraph)

    def line_of(offset: int) -> int:
        return first + text.count("\n", 0, offset)

    for pattern in (_ESCAPE_OR_CODE_SPAN, _DISPLAY_MATHS, _INLINE_MATHS, _COMMENT, _AUTOLINK):
        text = pattern.sub(_blank, text)
    for match in _IMAGE.finditer(text):
        document.links.append(Link(_unbracket(match.group(2)), match.group(1).strip(), line_of(match.start()), True))
    text = _IMAGE.sub(_blank, text)
    for match in _WIKI.finditer(text):
        document.wiki_links.append(Link(match.group(1), match.group(1), line_of(match.start()), image=False))
    text = _WIKI.sub(_blank, text)
    for match in _LINK.finditer(text):
        document.links.append(Link(_unbracket(match.group(2)), match.group(1), line_of(match.start()), False))
    text = _LINK.sub(_blank_target, text)
    for match in _TAG.finditer(text):
        attributes = tuple(
            (found.group(1).lower(), next((value for value in found.group(2, 3, 4) if value is not None), None))
            for found in _ATTRIBUTE.finditer(match.group(3))
        )
        document.tags.append(Tag(match.group(2).lower(), match.group(1) == "/", attributes, line_of(match.start())))


_EMPHASIS = re.compile(r"\*+|~~|(?<!\w)_+|_+(?!\w)")
_PLAIN_TAG = re.compile(r"</?[A-Za-z][^<>]*>")


def plain_text(text: str) -> str:
    """A heading's text with Markdown markup removed, as the renderer sees it.

    Args:
        text: The heading as written.

    Returns:
        Its plain text: code spans keep their content, links keep their text, images and tags go.
    """
    spans: list[str] = []

    def stash(match: re.Match[str]) -> str:
        if match.group(2) is None:  # an escaped character
            return f"\0e{ord(match.group(0)[1])}\0"
        spans.append(match.group(2).strip())
        return f"\0{len(spans) - 1}\0"

    text = _ESCAPE_OR_CODE_SPAN.sub(stash, text)
    text = _IMAGE.sub("", text)
    text = _LINK.sub(lambda match: match.group(1), text)
    text = _PLAIN_TAG.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = re.sub(r"\0e(\d+)\0", lambda match: chr(int(match.group(1))), text)
    text = re.sub(r"\0(\d+)\0", lambda match: spans[int(match.group(1))], text)
    return " ".join(text.split())
