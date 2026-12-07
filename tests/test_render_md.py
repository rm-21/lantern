"""Message text to safe HTML: the Markdown subset, the allowlist, and links that stay on the site (DESIGN.md §10.3)."""

import pytest

from lantern.service import render_md
from lantern.service.render_md import message_html, visible


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("plain", "<p>plain</p>\n"),
        ("*em* **strong** `code`", "<p><em>em</em> <strong>strong</strong> <code>code</code></p>\n"),
        ("- a\n- b", "<ul>\n<li>a</li>\n<li>b</li>\n</ul>\n"),
        ("3. c", '<ol start="3">\n<li>c</li>\n</ol>\n'),
        ("```py\nx = 1\n```", "<pre><code>x = 1\n</code></pre>\n"),
        ("    indented", "<pre><code>indented\n</code></pre>\n"),
        ("one\ntwo", "<p>one\ntwo</p>\n"),
        ("one  \ntwo", "<p>one<br>\ntwo</p>\n"),
        ("a\n\nb", "<p>a</p>\n<p>b</p>\n"),
        (r"\*not em\*", "<p>*not em*</p>\n"),
        ("&amp; &lt;", "<p>&amp; &lt;</p>\n"),
    ],
)
def test_the_subset_renders(text: str, html: str) -> None:
    assert message_html(text) == html


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("# Heading", "<p># Heading</p>\n"),
        ("> quoted", "<p>&gt; quoted</p>\n"),
        ("| a |\n|---|\n| b |", "<p>| a |\n|---|\n| b |</p>\n"),
        ("<b>bold</b>", "<p>&lt;b&gt;bold&lt;/b&gt;</p>\n"),
        ("<script>alert(1)</script>", "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>\n"),
        ('<img src=x onerror="alert(1)">', '<p>&lt;img src=x onerror="alert(1)"&gt;</p>\n'),
        ("https://example.com", "<p>https://example.com</p>\n"),
    ],
)
def test_everything_else_stays_text(text: str, html: str) -> None:
    assert message_html(text) == html


IMAGE = f"{'a' * 64}.png"


def test_an_attached_image_is_shown() -> None:
    assert (
        message_html(f"![the chart](/api/files/{IMAGE})") == f'<p><img src="/api/files/{IMAGE}" alt="the chart"></p>\n'
    )


@pytest.mark.parametrize(
    "address",
    [
        "/x.png",
        "https://example.com/a.png",
        f"//example.com/api/files/{IMAGE}",
        f"/api/files/{'a' * 64}.pdf",
        f"/api/files/{'a' * 64}.svg",
        f"/api/files/{'A' * 64}.png",
        f"/api/files/../{IMAGE}",
        "data:image/png;base64,AAAA",
    ],
)
def test_any_other_image_is_only_its_words(address: str) -> None:
    assert message_html(f"![the <chart>]({address})") == "<p>the &lt;chart&gt;</p>\n"


def test_an_attached_file_that_isnt_an_image_is_a_link() -> None:
    pdf = f"{'b' * 64}.pdf"
    assert (
        message_html(f"[report](/api/files/{pdf})")
        == f'<p><a href="/api/files/{pdf}" rel="noopener noreferrer">report</a></p>\n'
    )


@pytest.mark.parametrize("href", ["/orbit/a/", "/orbit/a/#heading", "../b/", "b/", "#heading", "/orbit/a/?q=1"])
def test_links_within_the_site_are_kept(href: str) -> None:
    assert message_html(f"[x]({href})") == f'<p><a href="{href}" rel="noopener noreferrer">x</a></p>\n'


@pytest.mark.parametrize(
    "href",
    ["https://example.com/", "http://example.com/a?b=1#c", "HTTPS://example.com/", "https://example.com/a%28b%29"],
)
def test_web_links_to_other_sites_are_kept(href: str) -> None:
    assert message_html(f"[x]({href})") == f'<p><a href="{href}" rel="noopener noreferrer">x</a></p>\n'


@pytest.mark.parametrize(
    "href",
    [
        "//example.com/",
        "///example.com/",
        "mailto:someone@example.com",
        "ftp://example.com/",
        "https:/example.com/",
        "https://",
    ],
)
def test_other_links_off_the_site_lose_their_address(href: str) -> None:
    assert message_html(f"[x](<{href}>)") == '<p><a rel="noopener noreferrer">x</a></p>\n'


@pytest.mark.parametrize("href", ["javascript:alert(1)", "vbscript:x", "JaVaScRiPt:alert(1)", "data:text/html,hi"])
def test_script_links_stay_text(href: str) -> None:
    assert "<a" not in message_html(f"[x]({href})")


def test_a_backslash_in_a_link_is_escaped_into_the_path() -> None:
    assert 'href="/%5Cexample.com"' in message_html("[x](/\\example.com)")


@pytest.mark.parametrize(
    "value",
    [
        "/\\example.com",
        "\\\\example.com",
        "/\t/example.com",
        "/\n/example.com",
        "/\r/example.com",
        " //example.com",
        "\x01//example.com",
        "ftp://x",
        "java\tscript:alert(1)",
        "https:x",
    ],
)
def test_the_link_filter_refuses_what_browsers_read_as_another_host(value: str) -> None:
    assert render_md._kept("a", "href", value) is None


def test_the_link_filter_keeps_other_attributes() -> None:
    assert render_md._kept("ol", "start", "//example.com") == "//example.com"  # only href is a link


@pytest.mark.parametrize(
    "char",
    ["\u202e", "\u2066", "\u200b", "\u200e", "\ufeff", "\u00ad"],
    ids=[
        "right-to-left override",
        "left-to-right isolate",
        "zero-width space",
        "left-to-right mark",
        "byte order mark",
        "soft hyphen",
    ],
)
def test_invisible_and_bidi_characters_are_removed(char: str) -> None:
    assert message_html(f"a{char}b") == "<p>ab</p>\n"
    assert message_html(f"&#{ord(char)};x") == "<p>x</p>\n"  # an entity can't bring one back
    assert char not in message_html(f"[x](/a{char}b/)")


def test_visible_keeps_ordinary_text() -> None:
    text = "Ünïcödé, 中文, emoji 🙂, tabs\tand\nnewlines"
    assert visible(text) == text
