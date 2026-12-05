"""Message text to safe HTML for the page's thread panel (DESIGN.md §10.3).

Messages are Markdown written in a thread, by you on the page, by an agent, or by anyone with the
token on GitHub's own site, so their text is untrusted. Only a small subset renders: paragraphs,
emphasis, code, lists and links within the site. ``nh3`` then cleans the HTML against a pinned
allowlist, and invisible characters (every Unicode format character: bidi controls, zero-width
joiners and spaces) are removed from the result, including any an HTML entity such as ``&#8238;``
turned into one.
"""

import unicodedata
from urllib.parse import urlsplit

import nh3
from markdown_it import MarkdownIt

_RULES = ["code", "fence", "list", "paragraph", "newline", "escape", "backticks", "emphasis", "link", "entity"]
"""The Markdown that renders; HTML, headings and tables stay text, and an image becomes a link after a ``!``."""
_TAGS = {"p", "br", "em", "strong", "code", "pre", "ul", "ol", "li", "a"}
"""The tags the cleaned HTML may hold."""
_ATTRIBUTES = {"a": {"href"}, "ol": {"start"}}
"""The attributes each tag may keep."""
_DROPPED_BY_BROWSERS = str.maketrans("", "", "\t\n\r")
"""Characters a browser removes from anywhere in an address before reading it."""
_TRIMMED_BY_BROWSERS = "".join(map(chr, range(0x21)))
"""Characters a browser trims from either end of an address: control characters and the space."""
_INVISIBLE = "Cf"
"""The Unicode category of invisible formatting characters, bidi controls among them."""

_markdown = MarkdownIt("zero").enable(_RULES)


def visible(text: str) -> str:
    """The text without invisible and bidi control characters, which could hide or reorder what it says."""
    return "".join(char for char in text if unicodedata.category(char) != _INVISIBLE)


def message_html(text: str) -> str:
    """Render a message's Markdown into HTML safe to insert into the page.

    Args:
        text: The message, as the forge returns it.

    Returns:
        HTML holding only the allowed tags, with links that stay on the site.
    """
    cleaned = nh3.clean(
        _markdown.render(text),
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=_same_site_link,
        url_schemes=set(),
    )
    return visible(cleaned)


def _same_site_link(tag: str, attribute: str, value: str) -> str | None:
    r"""Keep an attribute unless it is a link off the site.

    nh3 counts ``//host`` as relative; browsers also read ``///host`` and ``/\host`` as another
    host, drop tabs and line breaks from addresses, and trim control characters and spaces from
    their ends, before reading them.
    """
    if attribute != "href":
        return value
    address = value.translate(_DROPPED_BY_BROWSERS).strip(_TRIMMED_BY_BROWSERS)
    off_site = urlsplit(address).scheme or address.startswith("//") or "\\" in address
    return None if off_site else value
