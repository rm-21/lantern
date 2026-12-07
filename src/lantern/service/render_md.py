"""Message text to safe HTML for the page's thread card (DESIGN.md §10.3).

Messages are Markdown written in a thread, by you on the page, by an agent, or by anyone with the
token on GitHub's own site, so their text is untrusted. Only a small subset renders: paragraphs,
emphasis, code, lists, links within the site or to an ``http(s)://`` address, and images attached to
the thread (an image from anywhere else keeps only its words). ``nh3`` then cleans the HTML against
a pinned allowlist, and invisible characters (every Unicode format character: bidi controls,
zero-width joiners and spaces) are removed from the result, including any an HTML entity such as
``&#8238;`` turned into one.
"""

import html
import unicodedata
from collections.abc import Sequence
from urllib.parse import urlsplit

import nh3
from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict

from lantern import attachments

_RULES = [
    "code",
    "fence",
    "list",
    "paragraph",
    "newline",
    "escape",
    "backticks",
    "emphasis",
    "link",
    "image",
    "entity",
]
"""The Markdown that renders; HTML, headings and tables stay text."""
_TAGS = {"p", "br", "em", "strong", "code", "pre", "ul", "ol", "li", "a", "img"}
"""The tags the cleaned HTML may hold."""
_ATTRIBUTES = {"a": {"href"}, "ol": {"start"}, "img": {"src", "alt"}}
"""The attributes each tag may keep."""
_DROPPED_BY_BROWSERS = str.maketrans("", "", "\t\n\r")
"""Characters a browser removes from anywhere in an address before reading it."""
_TRIMMED_BY_BROWSERS = "".join(map(chr, range(0x21)))
"""Characters a browser trims from either end of an address: control characters and the space."""
_WEB = {"http", "https"}
"""The schemes a link to another site may have."""
_INVISIBLE = "Cf"
"""The Unicode category of invisible formatting characters, bidi controls among them."""

_markdown = MarkdownIt("zero").enable(_RULES)


def _image(renderer: RendererHTML, tokens: Sequence[Token], index: int, options: OptionsDict, env: EnvType) -> str:
    """An attached image; any other image is only its words."""
    token = tokens[index]
    if _attached_image(str(token.attrGet("src") or "")):
        return RendererHTML.image(renderer, tokens, index, options, env)
    return html.escape(token.content)


_markdown.add_render_rule("image", _image)


def visible(text: str) -> str:
    """The text without invisible and bidi control characters, which could hide or reorder what it says."""
    return "".join(char for char in text if unicodedata.category(char) != _INVISIBLE)


def message_html(text: str) -> str:
    """Render a message's Markdown into HTML safe to insert into the page.

    Args:
        text: The message, as the forge returns it.

    Returns:
        HTML holding only the allowed tags, with links that stay on the site or go to a web address.
    """
    cleaned = nh3.clean(
        _markdown.render(text),
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=_kept,
        url_schemes=_WEB,
    )
    return visible(cleaned)


def _kept(tag: str, attribute: str, value: str) -> str | None:
    """Keep an attribute, unless it is a link :func:`_kept_link` refuses or an image other than an attached one."""
    if tag == "img" and attribute == "src":
        return value if _attached_image(value) else None
    if attribute != "href":
        return value
    return _kept_link(value)


def _attached_image(address: str) -> bool:
    """Whether an address is an image attached to a thread (:mod:`lantern.attachments`)."""
    kind = attachments.kind_named(address.removeprefix(attachments.URL_PREFIX))
    return address.startswith(attachments.URL_PREFIX) and kind is not None and kind.shown


def _kept_link(value: str) -> str | None:
    r"""The address, if it stays on the site or names a web address in full (``https://host/...``).

    nh3 counts ``//host`` as relative; browsers also read ``///host`` and ``/\host`` as another
    host, drop tabs and line breaks from addresses, and trim control characters and spaces from
    their ends, before reading them.
    """
    address = value.translate(_DROPPED_BY_BROWSERS).strip(_TRIMMED_BY_BROWSERS)
    parts = urlsplit(address)
    if parts.scheme:
        return value if parts.scheme.lower() in _WEB and parts.hostname else None
    return None if address.startswith("//") or "\\" in address else value
